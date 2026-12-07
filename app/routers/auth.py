"""
/api/v1/auth - user accounts: registration, e-mail confirmation, login and "who am I".

    POST /api/v1/auth/register         201 + Location  create an account (role "user"), e-mail a confirmation code
    POST /api/v1/auth/verify-email     200 / 400 / 429 confirm the address with the 6-digit code
    POST /api/v1/auth/resend-code      202 / 429       e-mail a new code (at most one per minute)
    POST /api/v1/auth/login            200 / 401 / 403 OAuth2 password flow -> JWT access token
    GET  /api/v1/auth/me               200             the account behind the token
    GET  /api/v1/auth/providers        200             which sign-in options this server offers
    GET  /api/v1/auth/google/start     307 / 503       redirect to Google's sign-in page
    GET  /api/v1/auth/google/callback  303             Google redirects back here; ends on the web page

Login uses the standard OAuth2 password form (username, password fields), so
the "Authorize" button of the Swagger UI at /docs works out of the box. The
username field also accepts the account's e-mail address.

E-mail confirmation is the second step of signing up with a password: the
account exists after /register but cannot log in (403) until /verify-email
succeeds. A server without a mail service (SMTP_HOST unset, e.g. in the tests)
cannot deliver codes, so there new accounts are confirmed immediately. Accounts
that sign in with Google skip the step: Google has already verified the address.
"""

import hmac
import re
import secrets
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from fastapi.security import OAuth2PasswordRequestForm
from psycopg import Connection

from app import db, security
from app.errors import UpstreamError
from app.schemas import AuthProviders, Detail, EmailCode, EmailVerified, LoginName, Token, UserCreate, UserOut, errors
from app.services import google, mail

router = APIRouter(prefix="/api/v1/auth", tags=["Auth"])

STATE_COOKIE = "cloudmed_oauth_state"
ACCOUNT_COLUMNS = "id, username, role, created_at, email, (email IS NULL OR email_verified_at IS NOT NULL) AS email_verified"


@router.post("/register", status_code=status.HTTP_201_CREATED, response_model=UserOut, responses=errors(409, 422, 502))
def register(body: UserCreate, response: Response):
    """Create a patient account and e-mail its confirmation code. Only a salted PBKDF2 hash of the password is stored."""
    password_hash = security.hash_password(body.password)  # deliberately slow: computed outside the transaction
    needs_code = mail.is_configured()
    # The account and its e-mail share one transaction: if the mail server refuses the message,
    # the account is rolled back instead of blocking the username with a code nobody received.
    with db.transaction() as conn:
        # SECURITY DEFINER function: always creates role "user", so nobody can self-register as admin.
        user = conn.execute(
            "SELECT id, username, role, created_at, email, email_verified FROM auth_register_user(%s, %s, %s, %s)",
            (body.username, password_hash, body.email, not needs_code),
        ).fetchone()
        if needs_code:
            _send_code(conn, user["id"], user["username"], user["email"])
    response.headers["Location"] = f"/api/v1/users/{user['id']}"
    return user


@router.post("/verify-email", response_model=EmailVerified, responses=errors(400, 422, 429))
def verify_email(body: EmailCode):
    """Confirm an account's e-mail address with the code that was sent to it; the account can log in afterwards."""
    with db.transaction() as conn:
        account = conn.execute("SELECT id FROM auth_find_login(%s)", (body.username,)).fetchone()
        result = "invalid"
        if account:
            result = conn.execute(
                "SELECT auth_confirm_email(%s, %s) AS result",
                (account["id"], security.hash_email_code(account["id"], body.code)),
            ).fetchone()["result"]
    # Raised after the transaction has committed, so a wrong guess stays counted.
    if result == "locked":
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many wrong codes. Request a new code.")
    if result != "verified":  # same answer for a wrong code, an expired code and an unknown account
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The code is wrong or has expired")
    return {"email_verified": True}


@router.post("/resend-code", status_code=status.HTTP_202_ACCEPTED, response_model=Detail, responses=errors(422, 429, 502, 503))
def resend_code(body: LoginName):
    """E-mail a new confirmation code. Answers 202 for unknown or already confirmed accounts too."""
    with db.transaction() as conn:
        account = conn.execute("SELECT id, username, email, verified FROM auth_find_login(%s)", (body.username,)).fetchone()
        if account and not account["verified"] and not _send_code(conn, account["id"], account["username"], account["email"]):
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "A code was sent less than a minute ago. Check your inbox and spam folder.",
                headers={"Retry-After": "60"},
            )
    return {"detail": "If the account is waiting for confirmation, a new code is on its way"}


@router.post("/login", response_model=Token, responses=errors(401, 403, 422))
def login(form: Annotated[OAuth2PasswordRequestForm, Depends()]):
    """Exchange username (or e-mail address) + password (form fields) for a 1-hour HS256 JWT access token."""
    user = security.authenticate(form.username, form.password)
    if user is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user.email_verified:  # only told to somebody who knows the password
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Confirm your e-mail address first: enter the code we sent you")
    return _token(user)


@router.get("/me", response_model=UserOut, responses=errors(401))
def me(user: security.UserDep):
    """Return the account of the caller."""
    with db.transaction(user) as conn:
        return conn.execute(f"SELECT {ACCOUNT_COLUMNS} FROM users WHERE id = %s", (user.id,)).fetchone()


@router.get("/providers", response_model=AuthProviders)
def providers():
    """Tell the web page which sign-in options are switched on for this deployment."""
    return {"google": google.is_configured(), "email_verification": mail.is_configured()}


@router.get("/google/start", status_code=status.HTTP_307_TEMPORARY_REDIRECT, response_class=RedirectResponse, responses=errors(503))
def google_start(request: Request):
    """Send the browser to Google's sign-in page (OAuth 2.0 authorization-code flow)."""
    if not google.is_configured():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Sign-in with Google is not configured")
    state = secrets.token_urlsafe(32)
    response = RedirectResponse(google.authorization_url(_callback_url(request), state))
    # The random state travels to Google and back in the URL and stays in this cookie; the callback
    # accepts the answer only if both match, so another site cannot plant its own Google login here.
    response.set_cookie(
        STATE_COOKIE, state, max_age=600, httponly=True, samesite="lax",
        secure=_scheme(request) == "https", path=f"{router.prefix}/google",
    )
    return response


@router.get("/google/callback", status_code=status.HTTP_303_SEE_OTHER, response_class=RedirectResponse)
def google_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    expected_state: Annotated[str | None, Cookie(alias=STATE_COOKIE)] = None,
):
    """Finish the Google sign-in and hand the access token to the web page in the URL fragment.

    A fragment (`#/oauth?token=...`) is never sent to a server and the page removes
    it from the address bar immediately. Failures go back to the sign-in page.
    """
    target = "/#/login?error=google"  # cancelled at Google, forged state, rejected code, ...
    if code and state and expected_state and hmac.compare_digest(state, expected_state) and google.is_configured():
        try:
            profile = google.fetch_profile(code, _callback_url(request))
            with db.transaction() as conn:
                account = conn.execute(
                    "SELECT id, username, role FROM auth_google_login(%s, %s, %s)",
                    (profile["sub"], profile["email"], _username_from(profile["email"])),
                ).fetchone()
            token = _token(security.CurrentUser(**account))
            target = f"/#/oauth?token={token.access_token}"
        except UpstreamError:
            pass  # already logged by app/services/google.py
    response = RedirectResponse(target, status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(STATE_COOKIE, path=f"{router.prefix}/google")
    return response


def _send_code(conn: Connection, user_id: int, username: str, email: str) -> bool:
    """Store a fresh confirmation code and e-mail it; False if one was sent under a minute ago."""
    code = security.new_email_code()
    stored = conn.execute(
        "SELECT auth_set_email_code(%s, %s) AS stored", (user_id, security.hash_email_code(user_id, code))
    ).fetchone()["stored"]
    if stored:
        mail.send_confirmation_code(email, username, code)
    return stored


def _token(user: security.CurrentUser) -> Token:
    return Token(
        access_token=security.create_access_token(user),
        expires_in=int(security.TOKEN_TTL.total_seconds()),
    )


def _scheme(request: Request) -> str:
    """http or https as the browser sees it: Google's load balancer terminates TLS and tells us in a header."""
    return request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip()


def _callback_url(request: Request) -> str:
    """Our callback URL on the host the browser used. Google only accepts URLs registered for the OAuth client."""
    return f"{_scheme(request)}://{request.headers['host']}{router.prefix}/google/callback"


def _username_from(email: str) -> str:
    """A valid username suggestion from the part of an e-mail address before the @."""
    name = re.sub(r"[^a-z0-9_.-]", "", email.split("@")[0].lower())[:27]
    return name if len(name) >= 3 else f"user{name}"
