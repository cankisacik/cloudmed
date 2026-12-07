"""
/api/v1/doctors - the doctor directory behind CloudMed's referrals (public, read-only).

    GET /api/v1/doctors?specialty&title&hospital_id   200        doctor cards, filterable
    GET /api/v1/doctors/{id}                          200 / 404  one doctor with CV (education, experience)
    GET /api/v1/doctors/{id}/slots                    200 / 404  free 30-minute appointment times, next 14 days

The directory is demo data (data/doctors.json): real hospitals, fictional doctors
with stock-photo portraits (app/static/doctors/).
Nobody can change it through the API; the database role has no write grant on
these tables.
"""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status

from app import db
from app.schemas import DoctorOut, DoctorSlots, DoctorSummary, Title, errors
from app.services import directory

router = APIRouter(prefix="/api/v1/doctors", tags=["Doctors"])


@router.get("", response_model=list[DoctorSummary])
def list_doctors(
    specialty: Annotated[list[str] | None, Query(description="Repeat to accept several specialties")] = None,
    title: Title | None = None,
    hospital_id: int | None = None,
):
    """List doctors, most senior title first. Filters combine with AND; several specialties with OR."""
    with db.transaction() as conn:
        return conn.execute(
            f"""
            SELECT {directory.DOCTOR_SUMMARY} {directory.DOCTORS_FROM}
            WHERE (cardinality(%(specialty)s::text[]) = 0 OR d.specialty = ANY(%(specialty)s))
              AND (%(title)s::text IS NULL OR d.title = %(title)s)
              AND (%(hospital_id)s::bigint IS NULL OR d.hospital_id = %(hospital_id)s)
            ORDER BY array_position(ARRAY['professor', 'specialist', 'surgeon', 'general_practitioner'], d.title),
                     d.full_name
            """,
            {"specialty": specialty or [], "title": title, "hospital_id": hospital_id},
        ).fetchall()


@router.get("/{doctor_id}", response_model=DoctorOut, responses=errors(404))
def get_doctor(doctor_id: int):
    """Return one doctor with the CV: biography, education and experience."""
    with db.transaction() as conn:
        return _doctor(conn, doctor_id)


@router.get("/{doctor_id}/slots", response_model=DoctorSlots, responses=errors(404))
def list_slots(doctor_id: int):
    """Return the doctor's free appointment times from tomorrow on (taken times are left out)."""
    with db.transaction() as conn:
        return {"doctor_id": doctor_id, "slots": directory.free_slots(conn, _doctor(conn, doctor_id))}


def _doctor(conn, doctor_id: int) -> dict:
    """Load a doctor or raise 404."""
    doctor = directory.get_doctor(conn, doctor_id)
    if doctor is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Doctor not found")
    return doctor
