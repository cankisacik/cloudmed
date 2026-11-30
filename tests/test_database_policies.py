"""
Proves the role-based database policies directly in PostgreSQL, bypassing the API:
what the API role (cloudmed_app) and the analytics role (cloudmed_readonly) can and cannot do.
"""

import os

import psycopg
import pytest

from tests.conftest import connect_as

pytestmark = pytest.mark.usefixtures("database")
DENIED = psycopg.errors.InsufficientPrivilege


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT password_hash FROM users",  # hashes only reachable through auth_get_user()
        "CREATE TABLE stolen (data text)",  # no DDL
        "DROP TABLE consultations",
        "TRUNCATE knowledge_entries",
        "UPDATE messages SET content = 'tampered'",  # conversation history is append-only
        "DELETE FROM messages",
    ],
)
def test_api_role_is_least_privilege(statement):
    with connect_as("cloudmed_app", os.environ["DB_PASSWORD"]) as conn:
        with pytest.raises(DENIED):
            conn.execute(statement)


def test_row_level_security_isolates_users(client, new_user, fake_llm):
    headers = new_user()
    client.post("/api/v1/consultations", json={"question": "What is cardiomegaly?"}, headers=headers)
    owner_id = client.get("/api/v1/auth/me", headers=headers).json()["id"]

    with connect_as("cloudmed_app", os.environ["DB_PASSWORD"]) as conn:
        assert conn.execute("SELECT count(*) FROM consultations").fetchone()[0] == 0  # no identity -> no rows
        conn.execute("SELECT set_config('app.user_id', %s, false), set_config('app.role', 'user', false)", (str(owner_id),))
        assert conn.execute("SELECT count(*) FROM consultations").fetchone()[0] == 1  # only the owner's row
        assert conn.execute("SELECT count(*) FROM messages").fetchone()[0] == 2
        with pytest.raises(DENIED):  # a non-admin cannot write to the knowledge base
            conn.execute("INSERT INTO knowledge_entries (question, answer) VALUES ('Injected question?', 'x')")
        with pytest.raises(DENIED):  # nor create a consultation for somebody else
            conn.execute("INSERT INTO consultations (user_id, title) VALUES (%s, 'x')", (owner_id + 1_000_000,))
        conn.execute("SELECT set_config('app.role', 'admin', false), set_config('app.user_id', '', false)")
        assert conn.execute("SELECT count(*) FROM consultations").fetchone()[0] == 0  # admins can't read them either


def test_readonly_role_sees_metadata_only():
    with connect_as("cloudmed_readonly", os.environ["DB_READONLY_PASSWORD"]) as conn:
        assert conn.execute("SELECT count(*) FROM knowledge_entries").fetchone()[0] >= 94
        conn.execute("SELECT language, count(*) FROM consultations GROUP BY language").fetchall()
        for statement in ("SELECT content FROM messages", "SELECT title FROM consultations",
                          "SELECT username FROM users", "INSERT INTO knowledge_entries (question, answer) VALUES ('q?', 'a')"):
            with pytest.raises(DENIED):
                conn.execute(statement)
