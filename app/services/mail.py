"""
E-mail over SMTP: confirmation codes and appointment confirmations.

Google Cloud has no mail service of its own, so CloudMed talks plain SMTP to
whichever provider the team configures (SMTP_HOST, SMTP_PORT, SMTP_USERNAME,
SMTP_PASSWORD, MAIL_FROM). Whether a message lands in the inbox or in spam is
decided by the sender's domain, not by this code: use a provider that signs the
mail (DKIM) for the MAIL_FROM domain, see README "E-mail".

* Port 587 upgrades the connection with STARTTLS, port 465 uses TLS from the
  start. The password is never sent over an unencrypted connection.
* Without SMTP_HOST no mail is sent: registration then needs no confirmation
  code and a booking is confirmed on screen only.
* Every message has a plain-text and an HTML part. An appointment also carries
  the calendar invitation twice: as a `text/calendar; method=REQUEST` part,
  which mail apps turn into Yes/No buttons (RSVP), and as an .ics attachment.

Failures become UpstreamError 502/503 like those of the other external services.
"""

import html
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr

from app.config import get_settings
from app.errors import UpstreamError
from app.services import invite
from app.services.directory import specialty_name

TIMEOUT = 10  # seconds for connecting to and talking with the mail server
CODE_MINUTES = 15  # lifetime of a confirmation code, see auth_set_email_code() in db/schema.sql

logger = logging.getLogger(__name__)

APPOINTMENT_TEXT = {
    "en": {
        "subject": "Appointment confirmed: {doctor}, {when}",
        "heading": "Your appointment is confirmed",
        "intro": "Hello {username}, here is everything you need for your visit.",
        "doctor": "Doctor", "clinic": "Clinic", "when": "When", "where": "Where",
        "duration": "Türkiye time, 30 minutes",
        "map": "Open in Google Maps",
        "triage": "Triage summary", "urgency": "Urgency", "why": "Why this clinic",
        "questions": "Questions you can ask the doctor",
        "calendar": "The attached invitation adds the appointment to your calendar. You can accept or decline it "
                    "(RSVP) in your mail or calendar app.",
        "urgencies": {"emergency": "Emergency: go to an emergency department or call 112 now",
                      "urgent": "Urgent: see a doctor within a few days", "routine": "Routine"},
    },
    "tr": {
        "subject": "Randevunuz onaylandı: {doctor}, {when}",
        "heading": "Randevunuz onaylandı",
        "intro": "Merhaba {username}, muayeneniz için gereken her şey aşağıda.",
        "doctor": "Doktor", "clinic": "Bölüm", "when": "Tarih ve saat", "where": "Adres",
        "duration": "Türkiye saati, 30 dakika",
        "map": "Google Haritalar'da aç",
        "triage": "Triyaj özeti", "urgency": "Aciliyet", "why": "Neden bu bölüm",
        "questions": "Doktora sorabileceğiniz sorular",
        "calendar": "Ekteki davet randevuyu takviminize ekler. E-posta veya takvim uygulamanızdan kabul ya da "
                    "reddedebilirsiniz (LCV).",
        "urgencies": {"emergency": "Acil: hemen bir acil servise gidin veya 112'yi arayın",
                      "urgent": "Öncelikli: birkaç gün içinde bir doktora görünün", "routine": "Rutin"},
    },
}


def is_configured() -> bool:
    """True if a mail server is configured, i.e. confirmation codes can be delivered."""
    return bool(get_settings().smtp_host)


def sender() -> tuple[str, str]:
    """(display name, address) of the sender: MAIL_FROM, or the SMTP user as 'CloudMed'."""
    settings = get_settings()
    name, address = parseaddr(settings.mail_from or settings.smtp_username)
    return name or "CloudMed", address


def send(to: str, subject: str, text: str, html_body: str, invitation: str | None = None) -> None:
    """Send one message; `invitation` is the .ics text of a calendar invitation. Raises UpstreamError."""
    settings = get_settings()
    if not settings.smtp_host:
        raise UpstreamError(503, "E-mail service is not configured (SMTP_HOST is missing)")

    message = EmailMessage()
    message["From"] = formataddr(sender())
    message["To"] = to
    message["Subject"] = subject
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid(domain=sender()[1].rpartition("@")[2] or None)
    message.set_content(text)
    message.add_alternative(html_body, subtype="html")
    if invitation:
        message.add_alternative(invitation, subtype="calendar", params={"method": "REQUEST"})
        message.add_attachment(invitation.encode("utf-8"), maintype="application", subtype="ics", filename="cloudmed-appointment.ics")

    try:
        tls = ssl.create_default_context()  # verifies the mail server's certificate
        if settings.smtp_port == 465:
            server = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=TIMEOUT, context=tls)
        else:
            server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=TIMEOUT)
        with server:
            if settings.smtp_port != 465:
                server.ehlo()
                if server.has_extn("starttls"):
                    server.starttls(context=tls)
                    server.ehlo()
                elif settings.smtp_username:
                    raise smtplib.SMTPException("the server offers no STARTTLS; not sending the password unencrypted")
            if settings.smtp_username:
                server.login(settings.smtp_username, settings.smtp_password)
            server.send_message(message)
    except (smtplib.SMTPException, OSError) as exc:  # OSError: DNS, refused connection, timeout, TLS
        logger.warning("E-mail delivery failed: %s", exc)  # the recipient is personal data: not logged
        raise UpstreamError(502, "The e-mail could not be sent") from None


def send_confirmation_code(to: str, username: str, code: str) -> None:
    """Send the 6-digit code that confirms a new account's e-mail address (English and Turkish)."""
    name = html.escape(username)
    text = (
        f"Hello {username},\n\nYour CloudMed confirmation code is: {code}\n"
        f"It is valid for {CODE_MINUTES} minutes. If you did not create a CloudMed account, ignore this e-mail.\n\n"
        f"Merhaba {username},\n\nCloudMed onay kodunuz: {code}\n"
        f"Kod {CODE_MINUTES} dakika geçerlidir. CloudMed hesabı oluşturmadıysanız bu e-postayı yok sayabilirsiniz.\n"
    )
    body = (
        f"<p>Hello {name}, enter this code in CloudMed to confirm your e-mail address:</p>"
        f'<p style="font-size:32px;font-weight:700;letter-spacing:8px;margin:20px 0;color:#0a84ff">{code}</p>'
        f"<p>It is valid for {CODE_MINUTES} minutes. If you did not create a CloudMed account, ignore this e-mail.</p>"
        f'<p style="color:#6b7785">Merhaba {name}, e-posta adresinizi onaylamak için bu kodu CloudMed\'e girin. '
        f"Kod {CODE_MINUTES} dakika geçerlidir. CloudMed hesabı oluşturmadıysanız bu e-postayı yok sayabilirsiniz.</p>"
    )
    send(to, f"CloudMed confirmation code: {code}", text, _page("Confirm your e-mail address", body))


def send_appointment(to: str, username: str, appointment: dict) -> None:
    """Send the appointment confirmation: triage summary, questions, location and calendar invitation."""
    language = invite.language_of(appointment)
    labels, doctor, triage = APPOINTMENT_TEXT[language], appointment["doctor"], appointment.get("triage") or {}
    hospital = doctor["hospital"]
    when = invite.format_when(appointment["starts_at"], language)
    clinic = specialty_name(doctor["specialty"], language)
    urgency = labels["urgencies"].get(triage.get("urgency"))
    questions = triage.get("questions") or []

    text = [
        labels["intro"].format(username=username), "",
        f"{labels['doctor']}: {doctor['display_name']}",
        f"{labels['clinic']}: {clinic}",
        f"{labels['when']}: {when} ({labels['duration']})",
        f"{labels['where']}: {hospital['name']}, {hospital['address']}",
        f"{labels['map']}: {hospital['maps_url']}",
    ]
    rows = "".join(
        f'<tr><td style="padding:6px 16px 6px 0;color:#6b7785;vertical-align:top;white-space:nowrap">{label}</td>'
        f'<td style="padding:6px 0">{value}</td></tr>'
        for label, value in (
            (labels["doctor"], f"<strong>{html.escape(doctor['display_name'])}</strong>"),
            (labels["clinic"], html.escape(clinic)),
            (labels["when"], f"<strong>{html.escape(when)}</strong><br>{labels['duration']}"),
            (labels["where"], f"{html.escape(hospital['name'])}<br>{html.escape(hospital['address'])}<br>"
                              f'<a href="{html.escape(hospital["maps_url"])}" style="color:#0a84ff">{labels["map"]}</a>'),
        )
    )
    body = [f"<p>{html.escape(labels['intro'].format(username=username))}</p>", f'<table style="border-collapse:collapse">{rows}</table>']
    if triage.get("summary"):
        text += ["", f"{labels['triage']}:"]
        body.append(f'<h2 style="font-size:16px;margin:24px 0 8px">{labels["triage"]}</h2>')
        if urgency:
            text.append(f"{labels['urgency']}: {urgency}")
            body.append(f"<p><strong>{labels['urgency']}:</strong> {html.escape(urgency)}</p>")
        text.append(triage["summary"])
        body.append(f"<p>{html.escape(triage['summary'])}</p>")
        if triage.get("reason"):
            text.append(f"{labels['why']}: {triage['reason']}")
            body.append(f"<p><strong>{labels['why']}:</strong> {html.escape(triage['reason'])}</p>")
    if questions:
        text += ["", f"{labels['questions']}:", *(f"{n}. {question}" for n, question in enumerate(questions, 1))]
        body.append(f'<h2 style="font-size:16px;margin:24px 0 8px">{labels["questions"]}</h2>')
        body.append("<ol style=\"padding-left:20px;margin:0\">" + "".join(f"<li>{html.escape(q)}</li>" for q in questions) + "</ol>")
    demo = invite.TEXT[language]["demo"]
    text += ["", labels["calendar"], "", demo]
    body.append(f'<p style="margin-top:24px">{labels["calendar"]}</p>')

    send(
        to,
        labels["subject"].format(doctor=doctor["display_name"], when=when),
        "\n".join(text) + "\n",
        _page(labels["heading"], "".join(body), demo),
        invitation=invite.appointment_invitation(appointment, attendee=to, organizer=sender()[1]),
    )


def _page(heading: str, body: str, footer: str = "CloudMed is an educational project, not a substitute for professional medical advice.") -> str:
    """Wrap an HTML body in the CloudMed mail layout (inline styles: mail apps ignore style sheets)."""
    return (
        '<div style="background:#eef3f9;padding:24px;font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif">'
        '<div style="max-width:560px;margin:0 auto;background:#ffffff;border-radius:16px;padding:28px;color:#1c2733;'
        'font-size:15px;line-height:1.5">'
        '<div style="font-size:13px;font-weight:700;letter-spacing:1px;color:#0a84ff">CLOUDMED</div>'
        f'<h1 style="font-size:22px;margin:8px 0 16px">{html.escape(heading)}</h1>{body}'
        f'<p style="font-size:12px;color:#6b7785;border-top:1px solid #e3e9f0;padding-top:14px;margin:24px 0 0">'
        f"{html.escape(footer)}</p></div></div>"
    )
