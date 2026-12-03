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
  4. creates or updates the bootstrap administrator (ADMIN_USERNAME / ADMIN_PASSWORD).

The API service itself never holds these administrator credentials.
"""

import json
import logging
import os
from pathlib import Path

import psycopg
from psycopg import sql

from app.security import hash_password

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_FILE = ROOT / "db" / "schema.sql"
SEED_FILE = ROOT / "data" / "chest-xray.jsonl"
SEED_SOURCE = "CheXpert-QnA for MedLLM"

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

        username, password = os.getenv("ADMIN_USERNAME"), os.getenv("ADMIN_PASSWORD")
        if username and password:
            conn.execute(
                "INSERT INTO users (username, password_hash, role) VALUES (lower(%s), %s, 'admin') "
                "ON CONFLICT (username) DO UPDATE SET password_hash = EXCLUDED.password_hash, role = 'admin'",
                (username, hash_password(password)),
            )
            logger.info("Administrator account '%s' is ready", username.lower())


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    main()
