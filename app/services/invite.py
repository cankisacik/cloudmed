"""
Calendar invitations (iCalendar, RFC 5545) for appointments.

The same text is used twice: attached to the confirmation e-mail as an
invitation the patient can accept or decline (METHOD:REQUEST with an RSVP
attendee, RFC 5546), and as a plain download from the API (METHOD:PUBLISH).
Mail and calendar apps show an "add to calendar" card for either.
"""

from datetime import datetime, timezone

from app.services.directory import CLINIC_TZ, SLOT, specialty_name

WEEKDAYS = {
    "en": ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"),
    "tr": ("Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"),
}
MONTHS = {
    "en": ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"),
    "tr": ("Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım",
           "Aralık"),
}
TEXT = {
    "en": {"title": "Appointment: {doctor}", "triage": "Triage summary", "questions": "Questions for the doctor",
           "map": "Map", "demo": "CloudMed is a course project: the hospital is real, the doctor is demo data, and no real appointment exists."},
    "tr": {"title": "Randevu: {doctor}", "triage": "Triyaj özeti", "questions": "Doktora sorabileceğiniz sorular",
           "map": "Harita", "demo": "CloudMed bir ders projesidir: hastane gerçektir, doktor demo verisidir ve gerçek bir randevu oluşturulmamıştır."},
}


def language_of(appointment: dict) -> str:
    """Language of an appointment's texts: that of the consultation it was booked from."""
    language = (appointment.get("triage") or {}).get("language")
    return language if language in TEXT else "en"


def format_when(starts_at: datetime, language: str = "en") -> str:
    """Date and time of an appointment in Turkey time, e.g. 'Tuesday, 8 December 2026, 09:30'."""
    local = starts_at.astimezone(CLINIC_TZ)
    weekday, month = WEEKDAYS[language][local.weekday()], MONTHS[language][local.month - 1]
    if language == "tr":
        return f"{local.day} {month} {local.year} {weekday}, {local:%H:%M}"
    return f"{weekday}, {local.day} {month} {local.year}, {local:%H:%M}"


def appointment_invitation(appointment: dict, attendee: str | None = None, organizer: str | None = None) -> str:
    """Build the .ics text of an appointment (see app/routers/appointments.py for the dict).

    With `attendee` and `organizer` (e-mail addresses) it is an invitation that
    asks for a reply; without them a plain event to add to a calendar.
    """
    language = language_of(appointment)
    text, doctor, triage = TEXT[language], appointment["doctor"], appointment.get("triage") or {}
    hospital = doctor["hospital"]
    description = [f"{doctor['display_name']} - {specialty_name(doctor['specialty'], language)}", hospital["name"]]
    if triage.get("summary"):
        description += ["", f"{text['triage']}:", triage["summary"]]
    if triage.get("questions"):
        description += ["", f"{text['questions']}:", *(f"- {question}" for question in triage["questions"])]
    description += ["", f"{text['map']}: {hospital['maps_url']}", "", text["demo"]]

    starts_at = appointment["starts_at"]
    invitation = bool(attendee and organizer)
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//CloudMed//Appointments//EN",
        "CALSCALE:GREGORIAN",
        f"METHOD:{'REQUEST' if invitation else 'PUBLISH'}",
        "BEGIN:VEVENT",
        f"UID:appointment-{appointment['id']}@cloudmed",
        f"DTSTAMP:{_utc(datetime.now(timezone.utc))}",
        f"DTSTART:{_utc(starts_at)}",
        f"DTEND:{_utc(starts_at + SLOT)}",
        f"SUMMARY:{_escape(text['title'].format(doctor=doctor['display_name']))}",
        f"LOCATION:{_escape(hospital['name'] + ', ' + hospital['address'])}",
        f"GEO:{hospital['latitude']};{hospital['longitude']}",
        f"DESCRIPTION:{_escape(chr(10).join(description))}",
        "STATUS:CONFIRMED",
        "SEQUENCE:0",
        "TRANSP:OPAQUE",
    ]
    if invitation:
        lines += [
            f"ORGANIZER;CN=CloudMed:mailto:{organizer}",
            f"ATTENDEE;ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:{attendee}",
        ]
    lines += [
        "BEGIN:VALARM",  # reminder one hour before
        "ACTION:DISPLAY",
        f"DESCRIPTION:{_escape(text['title'].format(doctor=doctor['display_name']))}",
        "TRIGGER:-PT1H",
        "END:VALARM",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return "".join(_fold(line) + "\r\n" for line in lines)


def _utc(moment: datetime) -> str:
    """RFC 5545 date-time in UTC, e.g. 20261208T063000Z."""
    return moment.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _escape(text: str) -> str:
    """Escape a TEXT value (RFC 5545 section 3.3.11)."""
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def _fold(line: str) -> str:
    """Fold a content line to at most 75 octets per physical line (RFC 5545 section 3.1)."""
    parts, current = [], b""
    for char in line:
        encoded = char.encode("utf-8")  # never split inside a multi-byte character (ş, ğ, ...)
        if len(current) + len(encoded) > (75 if not parts else 74):  # continuation lines start with a space
            parts.append(current)
            current = b""
        current += encoded
    parts.append(current)
    return "\r\n ".join(part.decode("utf-8") for part in parts)
