"""
Shared test fixtures.

Unit tests run anywhere. API and database tests need a PostgreSQL server and
use the same DB_* variables as the application (GitHub Actions provides a
postgres:16 service, see .github/workflows/ci.yml). They are skipped
automatically when no database is reachable. The external REST services are
replaced by fakes so the tests are deterministic and work offline.
"""

import os
import uuid

import psycopg
import pytest
from dotenv import load_dotenv

# A developer's .env wins, so running the tests never changes the role/admin passwords
# configured there; the defaults below are only used when a variable is missing (e.g. in CI).
load_dotenv()
os.environ.setdefault("JWT_SECRET", "test-jwt-secret-" + "x" * 40)
os.environ.setdefault("PASSWORD_HASH_ITERATIONS", "1000")  # fast hashing in tests
os.environ.setdefault("LLM_API_KEY", "test-llm-key")
os.environ.setdefault("DB_ADMIN_USER", "postgres")
os.environ.setdefault("DB_ADMIN_PASSWORD", "postgres")
os.environ.setdefault("DB_PASSWORD", "app-test-password")
os.environ.setdefault("DB_READONLY_PASSWORD", "readonly-test-password")
os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "admin-test-password")

FAKE_ANSWER = "Pleural effusion is a build-up of fluid around the lungs [KB#1]. Please consult a healthcare professional."


@pytest.fixture(scope="session")
def database():
    """Apply schema, roles, policies and seed data once; skip if PostgreSQL is unavailable."""
    from app import db_init

    try:
        db_init.main()
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL is not available: {exc}")


@pytest.fixture(scope="session")
def client(database):
    """A TestClient running the real app (lifespan included) against the test database."""
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def new_user(client):
    """Factory: register + log in a fresh user and return its Authorization header."""

    def make() -> dict:
        username = f"user_{uuid.uuid4().hex[:10]}"
        assert client.post("/api/v1/auth/register", json={"username": username, "password": "password123"}).status_code == 201
        token = client.post("/api/v1/auth/login", data={"username": username, "password": "password123"}).json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    return make


@pytest.fixture(scope="session")
def admin_headers(client):
    """Authorization header of the bootstrap administrator created by db_init."""
    response = client.post(
        "/api/v1/auth/login",
        data={"username": os.environ["ADMIN_USERNAME"], "password": os.environ["ADMIN_PASSWORD"]},
    )
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
def fake_llm(monkeypatch):
    """Replace the LLM call with a canned answer; returns the list of prompts it received."""
    calls: list[list[dict]] = []

    def fake_chat(messages, transport=None):
        calls.append(messages)
        return FAKE_ANSWER

    monkeypatch.setattr("app.services.llm.chat", fake_chat)
    return calls


def connect_as(role: str, password: str) -> psycopg.Connection:
    """Open a direct database connection as one of the login roles (autocommit)."""
    return psycopg.connect(
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "5432")),
        dbname=os.getenv("DB_NAME", "cloudmed"),
        user=role,
        password=password,
        autocommit=True,
    )
