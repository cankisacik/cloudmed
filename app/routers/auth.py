"""
/api/v1/auth - user accounts: registration, login and "who am I".

    POST /api/v1/auth/register  201 + Location   create an account (role "user")
    POST /api/v1/auth/login     200              OAuth2 password flow -> JWT access token
    GET  /api/v1/auth/me        200              the account behind the token

Login uses the standard OAuth2 password form (username, password fields), so
the "Authorize" button of the Swagger UI at /docs works out of the box.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.security import OAuth2PasswordRequestForm

from app import db, security
from app.schemas import Token, UserCreate, UserOut, errors

router = APIRouter(prefix="/api/v1/auth", tags=["Auth"])


@router.post("/register", status_code=status.HTTP_201_CREATED, response_model=UserOut, responses=errors(409, 422))
def register(body: UserCreate, response: Response):
    """Create a patient account. Only a salted PBKDF2 hash of the password is stored."""
    password_hash = security.hash_password(body.password)  # deliberately slow: computed outside the transaction
    with db.transaction() as conn:
        # SECURITY DEFINER function: always creates role "user", so nobody can self-register as admin.
        user = conn.execute(
            "SELECT id, username, role, created_at FROM auth_register_user(%s, %s)",
            (body.username, password_hash),
        ).fetchone()
    response.headers["Location"] = f"/api/v1/users/{user['id']}"
    return user


@router.post("/login", response_model=Token, responses=errors(401, 422))
def login(form: Annotated[OAuth2PasswordRequestForm, Depends()]):
    """Exchange username + password (form fields) for a 1-hour HS256 JWT access token."""
    user = security.authenticate(form.username, form.password)
    if user is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return Token(
        access_token=security.create_access_token(user),
        expires_in=int(security.TOKEN_TTL.total_seconds()),
    )


@router.get("/me", response_model=UserOut, responses=errors(401))
def me(user: security.UserDep):
    """Return the account of the caller."""
    with db.transaction(user) as conn:
        return conn.execute("SELECT id, username, role, created_at FROM users WHERE id = %s", (user.id,)).fetchone()
