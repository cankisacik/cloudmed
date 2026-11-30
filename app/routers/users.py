"""
/api/v1/users - account administration (access management).

    GET    /api/v1/users           200 / 403        admin: list all accounts
    GET    /api/v1/users/{id}      200 / 404        admin: any account; user: only their own (RLS)
    PATCH  /api/v1/users/{id}      200 / 400 / 404  admin: change a role (user <-> admin)
    DELETE /api/v1/users/{id}      204 / 400 / 404  admin: delete an account and all its data

Administrators can manage accounts but cannot read anybody's consultations:
the consultations_owner RLS policy has no admin exception (privacy by design).
"""

from fastapi import APIRouter, HTTPException, Query, Response, status

from app import db
from app.schemas import Page, RoleUpdate, UserOut, errors
from app.security import AdminDep, UserDep

router = APIRouter(prefix="/api/v1/users", tags=["Users (admin)"])

COLUMNS = "id, username, role, created_at"


@router.get("", response_model=Page[UserOut], responses=errors(401, 403))
def list_users(admin: AdminDep, limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)):
    """List all accounts (admin)."""
    with db.transaction(admin) as conn:
        total = conn.execute("SELECT count(*) AS total FROM users").fetchone()["total"]
        items = conn.execute(f"SELECT {COLUMNS} FROM users ORDER BY id LIMIT %s OFFSET %s", (limit, offset)).fetchall()
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/{user_id}", response_model=UserOut, responses=errors(401, 404))
def get_user(user_id: int, user: UserDep):
    """Return one account. Row-level security limits non-admins to their own account."""
    with db.transaction(user) as conn:
        account = conn.execute(f"SELECT {COLUMNS} FROM users WHERE id = %s", (user_id,)).fetchone()
    if account is None:
        raise _not_found()
    return account


@router.patch("/{user_id}", response_model=UserOut, responses=errors(400, 401, 403, 404, 422))
def change_role(user_id: int, body: RoleUpdate, admin: AdminDep):
    """Promote or demote an account (admin). Admins cannot change their own role."""
    if user_id == admin.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Administrators cannot change their own role")
    with db.transaction(admin) as conn:
        account = conn.execute(
            f"UPDATE users SET role = %s WHERE id = %s RETURNING {COLUMNS}", (body.role, user_id)
        ).fetchone()
    if account is None:
        raise _not_found()
    return account


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT, responses=errors(400, 401, 403, 404))
def delete_user(user_id: int, admin: AdminDep):
    """Delete an account (admin); its consultations and messages are removed by cascade."""
    if user_id == admin.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Administrators cannot delete their own account")
    with db.transaction(admin) as conn:
        deleted = conn.execute("DELETE FROM users WHERE id = %s", (user_id,)).rowcount
    if not deleted:
        raise _not_found()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
