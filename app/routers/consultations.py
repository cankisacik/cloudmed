"""
/api/v1/consultations - CRUD of the caller's medical consultations.

A consultation is a question/answer thread with CloudMed, persisted in Cloud SQL
(the capstone kept chat history only in the browser's sessionStorage).

    POST   /api/v1/consultations                  201 + Location  ask a question (optionally with an image) -> new consultation
    GET    /api/v1/consultations?limit&offset     200             list own consultations
    GET    /api/v1/consultations/{id}             200 / 404       consultation with all messages
    POST   /api/v1/consultations/{id}/messages    201 / 404       follow-up question (uses history)
    PATCH  /api/v1/consultations/{id}             200 / 404       rename
    DELETE /api/v1/consultations/{id}             204 / 404       delete with its messages
    POST   /api/v1/consultations/{id}/referral    201 / 404       LLM: which doctor to see + triage summary
    GET    /api/v1/consultations/{id}/referral    200 / 404       the stored referral

Ownership is enforced by PostgreSQL row-level security: the queries below have
no "WHERE user_id = ..." because the consultations_owner policy only exposes
the caller's rows. Another user's consultation therefore looks exactly like a
missing one (404), which also avoids revealing that it exists.
"""

from fastapi import APIRouter, HTTPException, Query, Response, status
from psycopg import Connection
from psycopg.types.json import Jsonb

from app import db
from app.schemas import (
    ConsultationCreate,
    ConsultationOut,
    ConsultationSummary,
    ConsultationUpdate,
    FollowUpCreate,
    MessageOut,
    Page,
    ReferralOut,
    errors,
)
from app.security import UserDep
from app.services import assistant, directory, referral

router = APIRouter(prefix="/api/v1/consultations", tags=["Consultations"])

INSERT_MESSAGE = """
    INSERT INTO messages (consultation_id, role, content, sources, safety)
    VALUES (%s, %s, %s, %s, %s)
    RETURNING id, role, content, sources, safety, created_at
"""


@router.post("", status_code=status.HTTP_201_CREATED, response_model=ConsultationOut,
             responses=errors(401, 422, 502, 503, 504))
def create_consultation(body: ConsultationCreate, response: Response, user: UserDep):
    """Ask CloudMed a question, optionally about an X-ray or a photo of a skin problem.

    The question and the generated answer are stored as a new consultation; the image is not stored.
    """
    answer = assistant.answer_question(body.question, image=body.image)  # no DB connection held during the LLM call
    with db.transaction(user) as conn:
        consultation = conn.execute(
            "INSERT INTO consultations (user_id, title, language) VALUES (%s, %s, %s) "
            "RETURNING id, title, language, created_at, updated_at",
            (user.id, body.title or body.question[:80], body.language),
        ).fetchone()
        consultation["messages"] = _insert_exchange(conn, consultation["id"], body.question, answer)
    response.headers["Location"] = f"{router.prefix}/{consultation['id']}"
    return consultation


@router.get("", response_model=Page[ConsultationSummary], responses=errors(401))
def list_consultations(user: UserDep, limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)):
    """List the caller's consultations, most recently active first."""
    with db.transaction(user) as conn:
        total = conn.execute("SELECT count(*) AS total FROM consultations").fetchone()["total"]
        items = conn.execute(
            """
            SELECT c.id, c.title, c.language, c.created_at, c.updated_at,
                   (SELECT count(*) FROM messages m WHERE m.consultation_id = c.id) AS message_count
            FROM consultations c
            ORDER BY c.updated_at DESC, c.id DESC
            LIMIT %s OFFSET %s
            """,
            (limit, offset),
        ).fetchall()
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/{consultation_id}", response_model=ConsultationOut, responses=errors(401, 404))
def get_consultation(consultation_id: int, user: UserDep):
    """Return one consultation with its full message history."""
    with db.transaction(user) as conn:
        return _load(conn, consultation_id)


@router.post("/{consultation_id}/messages", status_code=status.HTTP_201_CREATED, response_model=list[MessageOut],
             responses=errors(401, 404, 422, 502, 503, 504))
def ask_follow_up(consultation_id: int, body: FollowUpCreate, response: Response, user: UserDep):
    """Ask a follow-up question; earlier messages of the consultation are sent to the LLM as context."""
    with db.transaction(user) as conn:
        consultation = _load(conn, consultation_id)
    history = [{"role": m["role"], "content": m["content"]} for m in consultation["messages"]]
    answer = assistant.answer_question(body.question, history, body.image)
    with db.transaction(user) as conn:
        exchange = _insert_exchange(conn, consultation_id, body.question, answer)
        conn.execute("UPDATE consultations SET updated_at = now() WHERE id = %s", (consultation_id,))
    response.headers["Location"] = f"{router.prefix}/{consultation_id}"
    return exchange


@router.patch("/{consultation_id}", response_model=ConsultationOut, responses=errors(401, 404, 422))
def rename_consultation(consultation_id: int, body: ConsultationUpdate, user: UserDep):
    """Change the title of a consultation (messages are immutable)."""
    with db.transaction(user) as conn:
        updated = conn.execute(
            "UPDATE consultations SET title = %s, updated_at = now() WHERE id = %s",
            (body.title, consultation_id),
        ).rowcount
        if not updated:
            raise _not_found()
        return _load(conn, consultation_id)


@router.delete("/{consultation_id}", status_code=status.HTTP_204_NO_CONTENT, responses=errors(401, 404))
def delete_consultation(consultation_id: int, user: UserDep):
    """Delete a consultation; its messages are removed by ON DELETE CASCADE."""
    with db.transaction(user) as conn:
        deleted = conn.execute("DELETE FROM consultations WHERE id = %s", (consultation_id,)).rowcount
    if not deleted:
        raise _not_found()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{consultation_id}/referral", status_code=status.HTTP_201_CREATED, response_model=ReferralOut,
             responses=errors(401, 404, 502, 503, 504))
def create_referral(consultation_id: int, response: Response, user: UserDep):
    """Let the LLM recommend a specialty for this consultation, with a triage summary and questions for the doctor.

    The result replaces an earlier referral of the consultation and is what a
    booked appointment e-mails to the patient (POST /api/v1/appointments).
    """
    with db.transaction(user) as conn:
        consultation = _load(conn, consultation_id)
    emergency = any(
        ((m["safety"] or {}).get("input") or {}).get("route") == "emergency_triage" for m in consultation["messages"]
    )
    generated = referral.recommend(consultation["messages"], emergency)  # no DB connection held
    with db.transaction(user) as conn:
        conn.execute("UPDATE consultations SET referral = %s WHERE id = %s", (Jsonb(generated), consultation_id))
        result = _referral_out(conn, generated)
    response.headers["Location"] = f"{router.prefix}/{consultation_id}/referral"
    return result


@router.get("/{consultation_id}/referral", response_model=ReferralOut, responses=errors(401, 404))
def get_referral(consultation_id: int, user: UserDep):
    """Return the referral that was generated for this consultation."""
    with db.transaction(user) as conn:
        row = conn.execute("SELECT referral FROM consultations WHERE id = %s", (consultation_id,)).fetchone()
        if row is None:
            raise _not_found()
        if row["referral"] is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "This consultation has no referral yet")
        return _referral_out(conn, row["referral"])


def _referral_out(conn: Connection, stored: dict) -> dict:
    """Add what the directory knows to a stored referral: names, related specialties, the best-staffed hospital."""
    hospital = conn.execute(
        f"SELECT {directory.HOSPITAL_JSON} AS hospital {directory.DOCTORS_FROM} "
        "WHERE d.specialty = %s GROUP BY h.id ORDER BY count(*) DESC, h.id LIMIT 1",
        (stored["specialty"],),
    ).fetchone()
    return {
        **stored,
        "specialty_name": directory.specialty_name(stored["specialty"]),
        "specialties": directory.referral_specialties(stored["specialty"]),
        "hospital": hospital and hospital["hospital"],
    }


def _load(conn: Connection, consultation_id: int) -> dict:
    """Fetch a consultation and its messages, or raise 404."""
    consultation = conn.execute(
        "SELECT id, title, language, created_at, updated_at FROM consultations WHERE id = %s",
        (consultation_id,),
    ).fetchone()
    if consultation is None:
        raise _not_found()
    consultation["messages"] = conn.execute(
        "SELECT id, role, content, sources, safety, created_at FROM messages WHERE consultation_id = %s ORDER BY id",
        (consultation_id,),
    ).fetchall()
    return consultation


def _insert_exchange(conn: Connection, consultation_id: int, question: str, answer: assistant.Answer) -> list[dict]:
    """Store the user's question and CloudMed's answer as two messages (an image itself is never stored)."""
    attached = Jsonb({"image": {"kind": answer.image}}) if answer.image else None  # lets the page label the question
    return [
        conn.execute(INSERT_MESSAGE, (consultation_id, "user", question, [], attached)).fetchone(),
        conn.execute(
            INSERT_MESSAGE,
            (consultation_id, "assistant", answer.content, answer.sources, Jsonb(answer.safety)),
        ).fetchone(),
    ]


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "Consultation not found")
