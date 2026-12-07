"""
Database initialisation for CloudMed (Cloud SQL for PostgreSQL).

On GCP it runs as the Kubernetes Job `cloudmed-db-init` (deploy/gke/10-db-init-job.yaml);
locally or in CI:

    python -m app.db_init

It connects as the database administrator (DB_ADMIN_USER, normally
"postgres") and, idempotently:

  1. applies db/schema.sql - tables, indexes, login roles, column grants,
     row-level-security policies and the SECURITY DEFINER auth functions;
  2. sets the passwords of the cloudmed_app / cloudmed_readonly login roles
     (on GCP the values come from Secret Manager);
  3. seeds the knowledge base with the 94 CheXpert Q&A pairs of the MedLLM
     capstone (data/chest-xray.jsonl);
  4. loads the demo doctor directory (data/doctors.json: real hospitals, fictional
     doctors); edits to that file are applied on the next run;
  5. creates or updates the bootstrap administrator (ADMIN_USERNAME / ADMIN_PASSWORD).

The API service itself never holds these administrator credentials.
"""

import json
import logging
import os
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from app.security import hash_password

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_FILE = ROOT / "db" / "schema.sql"
SEED_FILE = ROOT / "data" / "chest-xray.jsonl"
SEED_SOURCE = "CheXpert-QnA for MedLLM"
DIRECTORY_FILE = ROOT / "data" / "doctors.json"

logger = logging.getLogger("db_init")


def main() -> None:
    """Apply schema, role passwords, seed data and the admin account."""
    with psycopg.connect(
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "5432")),
        dbname=os.getenv("DB_NAME", "cloudmed"),
        user=os.environ["DB_ADMIN_USER"],
        password=os.environ["DB_ADMIN_PASSWORD"],
        autocommit=True,
        connect_timeout=10,
    ) as conn:
        conn.execute(SCHEMA_FILE.read_text(encoding="utf-8"))
        logger.info("Schema, roles, grants and row-level-security policies applied")

        for role, env_var in (("cloudmed_app", "DB_PASSWORD"), ("cloudmed_readonly", "DB_READONLY_PASSWORD")):
            if os.getenv(env_var):
                conn.execute(
                    sql.SQL("ALTER ROLE {} WITH PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(os.environ[env_var])
                    )
                )
                logger.info("Password set for role %s", role)

        rows = [json.loads(line) for line in SEED_FILE.read_text(encoding="utf-8").splitlines() if line.strip()]
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO knowledge_entries (question, answer, label, source) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (question) DO NOTHING",
                [(r["question"], r["answer"], r.get("label"), SEED_SOURCE) for r in rows],
            )
        logger.info("Knowledge base seeded (%d entries in seed file)", len(rows))

        seed_directory(conn)

        username, password = os.getenv("ADMIN_USERNAME"), os.getenv("ADMIN_PASSWORD")
        if username and password:
            conn.execute(
                "INSERT INTO users (username, password_hash, role) VALUES (lower(%s), %s, 'admin') "
                "ON CONFLICT (username) DO UPDATE SET password_hash = EXCLUDED.password_hash, role = 'admin'",
                (username, hash_password(password)),
            )
            logger.info("Administrator account '%s' is ready", username.lower())


def seed_directory(conn: psycopg.Connection) -> None:
    """Insert or update the hospitals and doctors of data/doctors.json, matched by their `code`."""
    directory = json.loads(DIRECTORY_FILE.read_text(encoding="utf-8"))
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO hospitals (code, name, city, address, latitude, longitude) "
            "VALUES (%(code)s, %(name)s, %(city)s, %(address)s, %(latitude)s, %(longitude)s) "
            "ON CONFLICT (code) DO UPDATE SET name = EXCLUDED.name, city = EXCLUDED.city, address = EXCLUDED.address, "
            "latitude = EXCLUDED.latitude, longitude = EXCLUDED.longitude",
            directory["hospitals"],
        )
        cur.executemany(
            "INSERT INTO doctors (code, hospital_id, full_name, title, specialty, bio, languages, education, "
            "experience, weekdays, day_start, day_end) "
            "VALUES (%(code)s, (SELECT id FROM hospitals WHERE code = %(hospital)s), %(full_name)s, %(title)s, "
            "%(specialty)s, %(bio)s, %(languages)s, %(education)s, %(experience)s, %(weekdays)s, %(day_start)s, %(day_end)s) "
            "ON CONFLICT (code) DO UPDATE SET hospital_id = EXCLUDED.hospital_id, full_name = EXCLUDED.full_name, "
            "title = EXCLUDED.title, specialty = EXCLUDED.specialty, bio = EXCLUDED.bio, languages = EXCLUDED.languages, "
            "education = EXCLUDED.education, experience = EXCLUDED.experience, weekdays = EXCLUDED.weekdays, "
            "day_start = EXCLUDED.day_start, day_end = EXCLUDED.day_end",
            [
                {**doctor, "education": Jsonb(doctor["education"]), "experience": Jsonb(doctor["experience"])}
                for doctor in directory["doctors"]
            ],
        )
    logger.info(
        "Doctor directory loaded (%d hospitals, %d doctors)", len(directory["hospitals"]), len(directory["doctors"])
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    main()
