"""
/api/v1/knowledge - the medical knowledge base used to ground CloudMed's answers.

    GET    /api/v1/knowledge?q&label&limit&offset  200             public search / listing
    GET    /api/v1/knowledge/{id}                  200 / 404       public
    POST   /api/v1/knowledge                       201 + Location  admin only (409 on duplicate question)
    PUT    /api/v1/knowledge/{id}                  200 / 404       admin only, full replacement
    DELETE /api/v1/knowledge/{id}                  204 / 404       admin only

Seeded with the 94 CheXpert Q&A pairs of the MedLLM capstone. Searching uses
PostgreSQL full-text search (`websearch_to_tsquery`, so "quoted phrases" and
-exclusions work) over a stored tsvector column with a GIN index. Writes are
checked twice: by `require_admin` here and by the knowledge_admin_* RLS
policies in the database.
"""

from fastapi import APIRouter, HTTPException, Query, Response, status

from app import db
from app.schemas import KnowledgeIn, KnowledgeOut, Page, errors
from app.security import AdminDep

router = APIRouter(prefix="/api/v1/knowledge", tags=["Knowledge base"])

COLUMNS = "id, question, answer, label, source, created_at, updated_at"


@router.get("", response_model=Page[KnowledgeOut], responses=errors(422))
def list_entries(
    q: str | None = Query(None, max_length=200, description="Full-text search, e.g. pleural effusion"),
    label: str | None = Query(None, max_length=100, description="Exact label, e.g. Pneumonia"),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    """Search or list knowledge-base entries (most relevant first when `q` is given)."""
    conditions, params = [], []
    if q:
        conditions.append("search @@ websearch_to_tsquery('english', %s)")
        params.append(q)
    if label:
        conditions.append("label = %s")
        params.append(label)
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""  # only fixed SQL fragments; values are bound
    order = "ts_rank(search, websearch_to_tsquery('english', %s)) DESC, id" if q else "id"
    with db.transaction() as conn:
        total = conn.execute(f"SELECT count(*) AS total FROM knowledge_entries {where}", params).fetchone()["total"]
        items = conn.execute(
            f"SELECT {COLUMNS} FROM knowledge_entries {where} ORDER BY {order} LIMIT %s OFFSET %s",
            [*params, *([q] if q else []), limit, offset],
        ).fetchall()
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/{entry_id}", response_model=KnowledgeOut, responses=errors(404))
def get_entry(entry_id: int):
    """Return one knowledge-base entry."""
    with db.transaction() as conn:
        entry = conn.execute(f"SELECT {COLUMNS} FROM knowledge_entries WHERE id = %s", (entry_id,)).fetchone()
    if entry is None:
        raise _not_found()
    return entry


@router.post("", status_code=status.HTTP_201_CREATED, response_model=KnowledgeOut,
             responses=errors(401, 403, 409, 422))
def create_entry(body: KnowledgeIn, response: Response, admin: AdminDep):
    """Add an entry (admin). It is used as evidence by the very next consultation."""
    with db.transaction(admin) as conn:
        entry = conn.execute(
            f"INSERT INTO knowledge_entries (question, answer, label, source) VALUES (%s, %s, %s, %s) RETURNING {COLUMNS}",
            (body.question, body.answer, body.label, body.source),
        ).fetchone()
    response.headers["Location"] = f"{router.prefix}/{entry['id']}"
    return entry


@router.put("/{entry_id}", response_model=KnowledgeOut, responses=errors(401, 403, 404, 409, 422))
def replace_entry(entry_id: int, body: KnowledgeIn, admin: AdminDep):
    """Replace all fields of an entry (admin)."""
    with db.transaction(admin) as conn:
        entry = conn.execute(
            "UPDATE knowledge_entries SET question = %s, answer = %s, label = %s, source = %s, updated_at = now() "
            f"WHERE id = %s RETURNING {COLUMNS}",
            (body.question, body.answer, body.label, body.source, entry_id),
        ).fetchone()
    if entry is None:
        raise _not_found()
    return entry


@router.delete("/{entry_id}", status_code=status.HTTP_204_NO_CONTENT, responses=errors(401, 403, 404))
def delete_entry(entry_id: int, admin: AdminDep):
    """Delete an entry (admin)."""
    with db.transaction(admin) as conn:
        deleted = conn.execute("DELETE FROM knowledge_entries WHERE id = %s", (entry_id,)).rowcount
    if not deleted:
        raise _not_found()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "Knowledge entry not found")
