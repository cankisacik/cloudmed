"""
Authentication and authorisation.

Implements two of the "Option 2" security features of the mini project.

Hash-based authentication
  * Passwords are never stored. We keep PBKDF2-HMAC-SHA256 hashes
    (600 000 iterations, unique 16-byte random salt per password) in the
    format ``pbkdf2_sha256$<iterations>$<salt_b64>$<hash_b64>``.
  * Verification recomputes the hash and compares it in constant time.
  * After login the client receives a JWT access token signed with
    HMAC-SHA256 (HS256) and a server-side secret kept in Secret Manager.
    Changing any byte of the token invalidates the signature (401).
  * A new account must confirm its e-mail address with a 6-digit code before
    it can log in. Only an HMAC of the code is stored; it expires after 15
    minutes and after five wrong guesses (see db/schema.sql, section 6).

User accounts and access management
  * `get_current_user` turns a Bearer token into the caller (401 otherwise).
    The account and its role are re-read from the database on every request,
    so a promotion, demotion or deletion takes effect immediately.
  * `require_admin` restricts an endpoint to administrators (403 otherwise).
  * The caller is forwarded to PostgreSQL (app/db.py), where row-level
    security enforces data ownership as a second line of defence.
"""

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer

from app import db
from app.config import get_settings

HASH_ALGORITHM = "pbkdf2_sha256"
TOKEN_ALGORITHM = "HS256"
TOKEN_TTL = timedelta(hours=1)

# auto_error=False: we raise our own 401 with the WWW-Authenticate header (RFC 6750).
# tokenUrl makes the "Authorize" button of the Swagger UI log in through our API.
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login", auto_error=False)


@dataclass(frozen=True)
class CurrentUser:
    """The authenticated caller, as stored in the database."""

    id: int
    username: str
    role: str  # "user" or "admin"
    email_verified: bool = True  # False only between registration and entering the confirmation code


def hash_password(password: str) -> str:
    """Return a salted PBKDF2-HMAC-SHA256 hash string for `password`."""
    iterations = get_settings().password_hash_iterations
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{HASH_ALGORITHM}${iterations}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Check `password` against a hash produced by `hash_password`."""
    try:
        algorithm, iterations, salt, expected = stored_hash.split("$")
        if algorithm != HASH_ALGORITHM:
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), base64.b64decode(salt), int(iterations)
        )
        return hmac.compare_digest(digest, base64.b64decode(expected))  # constant-time comparison
    except ValueError:  # malformed hash string (binascii.Error is a ValueError)
        return False


def authenticate(username: str, password: str) -> CurrentUser | None:
    """Return the user if the credentials are valid, otherwise None.

    `username` may also be the account's e-mail address. The lookup goes
    through the SECURITY DEFINER function auth_find_login(), because the API's
    database role is not allowed to read password hashes.
    """
    with db.transaction() as conn:
        row = conn.execute(
            "SELECT id, username, password_hash, role, verified FROM auth_find_login(%s)", (username,)
        ).fetchone()
    if row is None:
        # Spend the same time as a real check so response times don't reveal valid usernames.
        verify_password(password, _dummy_hash())
        return None
    if not verify_password(password, row["password_hash"]):
        return None
    return CurrentUser(row["id"], row["username"], row["role"], row["verified"])


def new_email_code() -> str:
    """A random 6-digit confirmation code from the operating system's CSPRNG."""
    return f"{secrets.randbelow(10**6):06d}"


def hash_email_code(user_id: int, code: str) -> str:
    """HMAC-SHA256 of a confirmation code, keyed with the server secret and bound to the account.

    The database stores only this value, so reading the table does not reveal a usable code.
    """
    key = get_settings().jwt_secret.encode("utf-8")
    return hmac.new(key, f"email-code:{user_id}:{code}".encode("utf-8"), hashlib.sha256).hexdigest()


def create_access_token(user: CurrentUser) -> str:
    """Issue a JWT for `user`, signed with HMAC-SHA256 and valid for TOKEN_TTL."""
    now = datetime.now(timezone.utc)
    claims = {"sub": str(user.id), "iat": now, "exp": now + TOKEN_TTL}
    return jwt.encode(claims, get_settings().jwt_secret, algorithm=TOKEN_ALGORITHM)


def get_current_user(token: Annotated[str | None, Depends(oauth2_scheme)]) -> CurrentUser:
    """FastAPI dependency: resolve the Bearer token to the calling user or raise 401."""
    unauthorized = HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "Missing, invalid or expired access token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if not token:
        raise unauthorized
    try:
        # Verifies the HS256 signature and the expiry; algorithms is pinned so
        # forged tokens using "alg": "none" or another algorithm are rejected.
        claims = jwt.decode(
            token,
            get_settings().jwt_secret,
            algorithms=[TOKEN_ALGORITHM],
            options={"require": ["sub", "exp"]},
        )
        user_id = int(claims["sub"])
    except (jwt.PyJWTError, ValueError):
        raise unauthorized from None
    with db.transaction() as conn:
        row = conn.execute(
            "SELECT id, username, role FROM auth_get_user_by_id(%s)", (user_id,)
        ).fetchone()
    if row is None:  # the account was deleted after the token was issued
        raise unauthorized
    return CurrentUser(**row)


def require_admin(user: Annotated[CurrentUser, Depends(get_current_user)]) -> CurrentUser:
    """FastAPI dependency: allow administrators only, otherwise raise 403."""
    if user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Administrator role required")
    return user


# Shorthands used in endpoint signatures.
UserDep = Annotated[CurrentUser, Depends(get_current_user)]
AdminDep = Annotated[CurrentUser, Depends(require_admin)]


@lru_cache
def _dummy_hash() -> str:
    """A throw-away hash used to equalise timing for unknown usernames."""
    return hash_password(secrets.token_urlsafe(16))


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")
