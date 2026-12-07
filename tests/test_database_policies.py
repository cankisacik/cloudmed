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
        "SELECT verify_code_hash FROM users",  # confirmation codes only through auth_confirm_email()
        "UPDATE users SET email_verified_at = now()",  # nobody confirms an address by SQL
        "UPDATE doctors SET full_name = 'Dr. Evil'",  # the directory is read-only
        "INSERT INTO hospitals (code, name, city, address, latitude, longitude) VALUES ('x', 'x', 'x', 'x', 0, 0)",
        "DELETE FROM doctors",
        "UPDATE appointments SET starts_at = now()",  # booked or cancelled, never moved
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


def test_appointments_are_private_but_taken_times_are_not(client, new_user):
    headers = new_user()
    owner_id = client.get("/api/v1/auth/me", headers=headers).json()["id"]
    doctor_id = client.get("/api/v1/doctors").json()[0]["id"]
    slot = client.get(f"/api/v1/doctors/{doctor_id}/slots").json()["slots"][-1]
    booked = client.post("/api/v1/appointments", json={"doctor_id": doctor_id, "starts_at": slot}, headers=headers)
    assert booked.status_code == 201

    with connect_as("cloudmed_app", os.environ["DB_PASSWORD"]) as conn:
        assert conn.execute("SELECT count(*) FROM appointments").fetchone()[0] == 0  # no identity -> no rows
        # ... but the SECURITY DEFINER function tells everybody that the time is taken (and nothing else)
        taken = [row[0] for row in conn.execute("SELECT doctor_booked_slots(%s)", (doctor_id,))]
        assert booked.json()["starts_at"] in [moment.isoformat().replace("+00:00", "Z") for moment in taken]
        conn.execute("SELECT set_config('app.user_id', %s, false), set_config('app.role', 'user', false)", (str(owner_id),))
        assert conn.execute("SELECT count(*) FROM appointments").fetchone()[0] == 1  # only the owner's row
        with pytest.raises(DENIED):  # nor book in somebody else's name
            conn.execute(
                "INSERT INTO appointments (user_id, doctor_id, starts_at) VALUES (%s, %s, now() + interval '1 day')",
                (owner_id + 1_000_000, doctor_id),
            )
        conn.execute("SELECT set_config('app.role', 'admin', false), set_config('app.user_id', '', false)")
        assert conn.execute("SELECT count(*) FROM appointments").fetchone()[0] == 0  # admins can't read them either
    assert client.delete(f"/api/v1/appointments/{booked.json()['id']}", headers=headers).status_code == 204


def test_readonly_role_sees_metadata_only():
    with connect_as("cloudmed_readonly", os.environ["DB_READONLY_PASSWORD"]) as conn:
        assert conn.execute("SELECT count(*) FROM knowledge_entries").fetchone()[0] >= 94
        assert conn.execute("SELECT count(*) FROM doctors").fetchone()[0] >= 21
        conn.execute("SELECT language, count(*) FROM consultations GROUP BY language").fetchall()
        conn.execute("SELECT doctor_id, count(*) FROM appointments GROUP BY doctor_id").fetchall()
        for statement in ("SELECT content FROM messages", "SELECT title FROM consultations",
                          "SELECT referral FROM consultations", "SELECT triage FROM appointments",
                          "SELECT user_id FROM appointments", "SELECT auth_find_login('admin')",
                          "SELECT username FROM users", "INSERT INTO knowledge_entries (question, answer) VALUES ('q?', 'a')"):
            with pytest.raises(DENIED):
                conn.execute(statement)
