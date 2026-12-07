"""
Doctor directory: specialties, shared SQL and free appointment times.

The directory is demo data (data/doctors.json, loaded into Cloud SQL by
app/db_init.py): the hospitals are real, the doctors are fictional and their
portraits are stock photos. A doctor has clinic days and hours; appointment slots are
derived from them on request and are not stored. Only booked slots exist as rows
(table `appointments`), so there is nothing to keep in sync.
"""

from datetime import datetime, timedelta, timezone

from psycopg import Connection

# code -> (English name, Turkish name). The LLM chooses one of these codes (app/services/referral.py).
SPECIALTIES = {
    "pulmonology": ("Chest diseases (pulmonology)", "Göğüs Hastalıkları"),
    "cardiology": ("Cardiology", "Kardiyoloji"),
    "thoracic_surgery": ("Thoracic surgery", "Göğüs Cerrahisi"),
    "cardiovascular_surgery": ("Cardiovascular surgery", "Kalp ve Damar Cerrahisi"),
    "orthopedics": ("Orthopaedics and traumatology", "Ortopedi ve Travmatoloji"),
    "internal_medicine": ("Internal medicine", "İç Hastalıkları"),
    "neurology": ("Neurology", "Nöroloji"),
    "family_medicine": ("General practice", "Aile Hekimliği"),
}
GENERAL_PRACTICE = "family_medicine"
# The surgical or medical counterpart of a specialty, offered next to it.
RELATED = {
    "pulmonology": "thoracic_surgery",
    "thoracic_surgery": "pulmonology",
    "cardiology": "cardiovascular_surgery",
    "cardiovascular_surgery": "cardiology",
}

# shortcut: fixed UTC+3, correct since Turkey dropped daylight saving time in 2016; use zoneinfo if that changes.
CLINIC_TZ = timezone(timedelta(hours=3), "TRT")
SLOT = timedelta(minutes=30)
BOOKING_DAYS = 14  # appointments can be booked from tomorrow up to this many days ahead

DISPLAY_NAME = (
    "CASE d.title WHEN 'professor' THEN 'Prof. Dr. ' WHEN 'specialist' THEN 'Uzm. Dr. ' "
    "WHEN 'surgeon' THEN 'Op. Dr. ' ELSE 'Dr. ' END || d.full_name"
)
HOSPITAL_JSON = (
    "json_build_object('id', h.id, 'name', h.name, 'city', h.city, 'address', h.address, "
    "'latitude', h.latitude, 'longitude', h.longitude, "
    "'maps_url', 'https://www.google.com/maps/search/?api=1&query=' || h.latitude || ',' || h.longitude)"
)
# Columns of a doctor card; the queries below alias doctors as d and hospitals as h.
# The portrait is a static file named after the doctor's code (app/static/doctors/), so it needs no column.
DOCTOR_SUMMARY = (
    f"d.id, d.full_name, {DISPLAY_NAME} AS display_name, d.title, d.specialty, d.languages, "
    f"'/static/doctors/' || d.code || '.jpg' AS photo_url, {HOSPITAL_JSON} AS hospital"
)
DOCTORS_FROM = "FROM doctors d JOIN hospitals h ON h.id = d.hospital_id"


def specialty_name(code: str, language: str = "en") -> str:
    """Human-readable name of a specialty code in English or Turkish."""
    names = SPECIALTIES.get(code)
    return names[language == "tr"] if names else code.replace("_", " ").capitalize()


def referral_specialties(primary: str) -> list[str]:
    """Specialties shown for a referral: the recommended one, its counterpart and general practice."""
    related = [RELATED[primary]] if primary in RELATED else []
    return list(dict.fromkeys([primary, *related, GENERAL_PRACTICE]))  # dict.fromkeys: no duplicates, order kept


def get_doctor(conn: Connection, doctor_id: int) -> dict | None:
    """Load one doctor with CV, clinic hours and hospital, or None."""
    return conn.execute(
        f"SELECT {DOCTOR_SUMMARY}, d.bio, d.education, d.experience, d.weekdays, d.day_start, d.day_end "
        f"{DOCTORS_FROM} WHERE d.id = %s",
        (doctor_id,),
    ).fetchone()


def clinic_slots(doctor: dict, booked: frozenset[datetime] = frozenset(), now: datetime | None = None) -> list[datetime]:
    """Start times of the doctor's 30-minute slots in the booking window, without the `booked` ones.

    The times are in Turkey time; `booked` may be in any time zone because aware
    datetimes compare by instant.
    """
    today = (now or datetime.now(CLINIC_TZ)).astimezone(CLINIC_TZ).date()
    slots = []
    for offset in range(1, BOOKING_DAYS + 1):
        day = today + timedelta(days=offset)
        if day.isoweekday() not in doctor["weekdays"]:
            continue
        start = datetime.combine(day, doctor["day_start"], CLINIC_TZ)
        end = datetime.combine(day, doctor["day_end"], CLINIC_TZ)
        while start + SLOT <= end:
            if start not in booked:
                slots.append(start)
            start += SLOT
    return slots


def free_slots(conn: Connection, doctor: dict) -> list[datetime]:
    """Slots nobody has booked yet. Other patients' bookings are read through doctor_booked_slots()."""
    booked = conn.execute("SELECT doctor_booked_slots(%s) AS starts_at", (doctor["id"],)).fetchall()
    return clinic_slots(doctor, frozenset(row["starts_at"] for row in booked))
