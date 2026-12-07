"""
/api/v1/appointments - the caller's appointments with doctors of the directory.

    POST   /api/v1/appointments              201 + Location / 404 / 409 / 422  book a free slot
    GET    /api/v1/appointments              200                               own appointments, next first
    GET    /api/v1/appointments/{id}         200 / 404                         one appointment
    GET    /api/v1/appointments/{id}/invite  200 / 404                         calendar file (text/calendar)
    DELETE /api/v1/appointments/{id}         204 / 404                         cancel; the slot is free again

Booking copies the consultation's referral (triage summary, questions for the
doctor) into the appointment and e-mails it to the patient together with the
hospital's location and a calendar invitation (app/services/mail.py).

Ownership is enforced by the appointments_owner row-level-security policy, so
another patient's appointment looks like a missing one (404). Two patients
cannot hold the same slot: UNIQUE (doctor_id, starts_at) makes the second
INSERT fail, which the API reports as 409.
"""

from fastapi import APIRouter, HTTPException, Response, status
from psycopg import Connection
from psycopg.types.json import Jsonb

from app import db
from app.errors import UpstreamError
from app.schemas import AppointmentCreate, AppointmentOut, errors
from app.security import UserDep
from app.services import directory, invite, mail

router = APIRouter(prefix="/api/v1/appointments", tags=["Appointments"])

SELECT_APPOINTMENT = f"""
    SELECT a.id, a.starts_at, a.starts_at + interval '30 minutes' AS ends_at, a.consultation_id, a.triage, a.created_at,
           (SELECT row_to_json(card) FROM (SELECT {directory.DOCTOR_SUMMARY}) AS card) AS doctor
    FROM appointments a JOIN doctors d ON d.id = a.doctor_id JOIN hospitals h ON h.id = d.hospital_id
"""


@router.post("", status_code=status.HTTP_201_CREATED, response_model=AppointmentOut, responses=errors(401, 404, 409, 422))
def book_appointment(body: AppointmentCreate, response: Response, user: UserDep):
    """Book one of a doctor's free times and e-mail the confirmation with the calendar invitation."""
    with db.transaction(user) as conn:
        doctor = directory.get_doctor(conn, body.doctor_id)
        if doctor is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Doctor not found")
        if body.starts_at not in directory.clinic_slots(doctor):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "That is not one of the doctor's appointment times")
        triage = None
        if body.consultation_id is not None:
            consultation = conn.execute("SELECT referral FROM consultations WHERE id = %s", (body.consultation_id,)).fetchone()
            if consultation is None:  # missing or somebody else's (hidden by row-level security)
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Consultation not found")
            triage = consultation["referral"]
        # A slot that was taken in the meantime violates UNIQUE (doctor_id, starts_at) -> 409 (app/errors.py).
        created = conn.execute(
            "INSERT INTO appointments (user_id, doctor_id, consultation_id, starts_at, triage) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (user.id, body.doctor_id, body.consultation_id, body.starts_at, Jsonb(triage) if triage else None),
        ).fetchone()
        appointment = _load(conn, created["id"])
        email = conn.execute("SELECT email FROM users WHERE id = %s", (user.id,)).fetchone()["email"]

    # After the commit and without a database connection: the booking stands even if the mail server is down.
    appointment["email_sent"] = False
    if email and mail.is_configured():
        try:
            mail.send_appointment(email, user.username, appointment)
            appointment["email_sent"] = True
        except UpstreamError:
            pass  # logged by app/services/mail.py; the page offers the calendar file instead
    response.headers["Location"] = f"{router.prefix}/{appointment['id']}"
    return appointment


@router.get("", response_model=list[AppointmentOut], responses=errors(401))
def list_appointments(user: UserDep):
    """List the caller's appointments, the next one first."""
    with db.transaction(user) as conn:
        return conn.execute(f"{SELECT_APPOINTMENT} ORDER BY a.starts_at").fetchall()


@router.get("/{appointment_id}", response_model=AppointmentOut, responses=errors(401, 404))
def get_appointment(appointment_id: int, user: UserDep):
    """Return one appointment with its doctor, hospital and triage summary."""
    with db.transaction(user) as conn:
        return _load(conn, appointment_id)


@router.get("/{appointment_id}/invite", responses={200: {"content": {"text/calendar": {}}}, **errors(401, 404)})
def download_invite(appointment_id: int, user: UserDep):
    """Download the appointment as an iCalendar (.ics) file for any calendar app."""
    with db.transaction(user) as conn:
        appointment = _load(conn, appointment_id)
    return Response(
        invite.appointment_invitation(appointment),
        media_type="text/calendar",
        headers={"Content-Disposition": 'attachment; filename="cloudmed-appointment.ics"'},
    )


@router.delete("/{appointment_id}", status_code=status.HTTP_204_NO_CONTENT, responses=errors(401, 404))
def cancel_appointment(appointment_id: int, user: UserDep):
    """Cancel an appointment; its time becomes free for other patients."""
    with db.transaction(user) as conn:
        deleted = conn.execute("DELETE FROM appointments WHERE id = %s", (appointment_id,)).rowcount
    if not deleted:
        raise _not_found()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _load(conn: Connection, appointment_id: int) -> dict:
    """Fetch an appointment of the caller, or raise 404."""
    appointment = conn.execute(f"{SELECT_APPOINTMENT} WHERE a.id = %s", (appointment_id,)).fetchone()
    if appointment is None:
        raise _not_found()
    return appointment


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "Appointment not found")
