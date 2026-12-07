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

URGENCIES = {"emergency": "Emergency: go to an emergency department or call 112 now",
             "urgent": "Urgent: see a doctor within a few days", "routine": "Routine"}
CALENDAR_NOTE = ("The attached invitation adds the appointment to your calendar. You can accept or decline it "
                 "(RSVP) in your mail or calendar app.")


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
    """Send the 6-digit code that confirms a new account's e-mail address."""
    name = html.escape(username)
    text = (
        f"Hello {username},\n\nYour CloudMed confirmation code is: {code}\n"
        f"It is valid for {CODE_MINUTES} minutes. If you did not create a CloudMed account, ignore this e-mail.\n"
    )
    body = (
        f"<p>Hello {name}, enter this code in CloudMed to confirm your e-mail address:</p>"
        f'<p style="font-size:32px;font-weight:700;letter-spacing:8px;margin:20px 0;color:#0a84ff">{code}</p>'
        f"<p>It is valid for {CODE_MINUTES} minutes. If you did not create a CloudMed account, ignore this e-mail.</p>"
    )
    send(to, f"CloudMed confirmation code: {code}", text, _page("Confirm your e-mail address", body))


def send_appointment(to: str, username: str, appointment: dict) -> None:
    """Send the appointment confirmation: triage summary, questions, location and calendar invitation."""
    doctor, triage = appointment["doctor"], appointment.get("triage") or {}
    hospital = doctor["hospital"]
    when = invite.format_when(appointment["starts_at"])
    clinic = specialty_name(doctor["specialty"])
    urgency = URGENCIES.get(triage.get("urgency"))
    questions = triage.get("questions") or []
    intro, duration = f"Hello {username}, here is everything you need for your visit.", "Türkiye time, 30 minutes"

    text = [
        intro, "",
        f"Doctor: {doctor['display_name']}",
        f"Clinic: {clinic}",
        f"When: {when} ({duration})",
        f"Where: {hospital['name']}, {hospital['address']}",
        f"Open in Google Maps: {hospital['maps_url']}",
    ]
    rows = "".join(
        f'<tr><td style="padding:6px 16px 6px 0;color:#6b7785;vertical-align:top;white-space:nowrap">{label}</td>'
        f'<td style="padding:6px 0">{value}</td></tr>'
        for label, value in (
            ("Doctor", f"<strong>{html.escape(doctor['display_name'])}</strong>"),
            ("Clinic", html.escape(clinic)),
            ("When", f"<strong>{html.escape(when)}</strong><br>{duration}"),
            ("Where", f"{html.escape(hospital['name'])}<br>{html.escape(hospital['address'])}<br>"
                      f'<a href="{html.escape(hospital["maps_url"])}" style="color:#0a84ff">Open in Google Maps</a>'),
        )
    )
    body = [f"<p>{html.escape(intro)}</p>", f'<table style="border-collapse:collapse">{rows}</table>']
    if triage.get("summary"):
        text += ["", "Triage summary:"]
        body.append('<h2 style="font-size:16px;margin:24px 0 8px">Triage summary</h2>')
        if urgency:
            text.append(f"Urgency: {urgency}")
            body.append(f"<p><strong>Urgency:</strong> {html.escape(urgency)}</p>")
        text.append(triage["summary"])
        body.append(f"<p>{html.escape(triage['summary'])}</p>")
        if triage.get("reason"):
            text.append(f"Why this clinic: {triage['reason']}")
            body.append(f"<p><strong>Why this clinic:</strong> {html.escape(triage['reason'])}</p>")
    if questions:
        text += ["", "Questions you can ask the doctor:", *(f"{n}. {question}" for n, question in enumerate(questions, 1))]
        body.append('<h2 style="font-size:16px;margin:24px 0 8px">Questions you can ask the doctor</h2>')
        body.append("<ol style=\"padding-left:20px;margin:0\">" + "".join(f"<li>{html.escape(q)}</li>" for q in questions) + "</ol>")
    text += ["", CALENDAR_NOTE, "", invite.DEMO_NOTE]
    body.append(f'<p style="margin-top:24px">{CALENDAR_NOTE}</p>')

    send(
        to,
        f"Appointment confirmed: {doctor['display_name']}, {when}",
        "\n".join(text) + "\n",
        _page("Your appointment is confirmed", "".join(body), invite.DEMO_NOTE),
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
