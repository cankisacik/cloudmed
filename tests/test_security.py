"""Unit tests of password hashing and JWT handling (app/security.py)."""

import jwt
import pytest

from app.config import get_settings
from app.security import CurrentUser, create_access_token, hash_password, verify_password


def test_password_hash_is_salted_and_verifiable():
    first, second = hash_password("s3cret-pass"), hash_password("s3cret-pass")
    assert first.startswith("pbkdf2_sha256$") and first != second  # unique salt per hash
    assert "s3cret-pass" not in first
    assert verify_password("s3cret-pass", first)
    assert not verify_password("wrong-pass", first)


@pytest.mark.parametrize("stored", ["", "garbage", "md5$1$abc$def", "pbkdf2_sha256$x$y$z"])
def test_malformed_hashes_never_verify(stored):
    assert not verify_password("anything", stored)


def test_access_token_is_hmac_signed():
    token = create_access_token(CurrentUser(7, "alice", "user"))
    claims = jwt.decode(token, get_settings().jwt_secret, algorithms=["HS256"])
    assert claims["sub"] == "7" and claims["exp"] > claims["iat"]
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(token, "a-different-secret-that-is-long-enough-123", algorithms=["HS256"])
