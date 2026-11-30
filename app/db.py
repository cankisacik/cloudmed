"""
Cloud SQL for PostgreSQL access layer.

* One psycopg connection pool per container instance, opened at start-up.
  On Cloud Run, DB_HOST is the Unix-socket directory /cloudsql/<instance>
  mounted by the built-in Cloud SQL connector (IAM-authorised, encrypted);
  locally it is an ordinary TCP host.
* `transaction(user)` is the only way the API touches the database. It opens
  a transaction and stores the caller's identity in transaction-local
  settings (`app.user_id`, `app.role`). The row-level-security policies in
  db/schema.sql read those settings, so PostgreSQL itself decides which rows
  a request may see or change - a buggy query cannot leak another user's data.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Iterator

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import get_settings

if TYPE_CHECKING:
    from app.security import CurrentUser

_pool: ConnectionPool | None = None


def open_pool() -> None:
    """Create the connection pool (called once from the FastAPI lifespan)."""
    global _pool
    settings = get_settings()
    _pool = ConnectionPool(
        kwargs={
            "host": settings.db_host,
            "port": settings.db_port,
            "dbname": settings.db_name,
            "user": settings.db_user,
            "password": settings.db_password,
            "autocommit": True,  # transactions are opened explicitly in transaction()
            "row_factory": dict_row,  # rows come back as dicts -> JSON friendly
            "connect_timeout": 10,
        },
        min_size=1,
        max_size=5,  # 3 Cloud Run instances x 5 stays below the db-f1-micro connection limit
        timeout=10,  # wait at most 10 s for a free connection, then answer 503
        check=ConnectionPool.check_connection,  # discard connections Cloud SQL closed while idle
        open=False,
        name="cloudmed",
    )
    _pool.open(wait=False)  # start even if the database is down; /health reports it


def close_pool() -> None:
    """Close all pooled connections (called on shutdown)."""
    if _pool is not None:
        _pool.close()


@contextmanager
def transaction(user: CurrentUser | None = None) -> Iterator[Connection]:
    """Yield a connection inside a transaction that runs on behalf of `user`.

    `user=None` means an anonymous caller: row-level security then only
    exposes public rows (the knowledge base). The settings are LOCAL to the
    transaction, so nothing leaks to the next request that reuses the
    pooled connection. Commits on success, rolls back on any exception.
    """
    with _pool.connection() as conn, conn.transaction():
        conn.execute(
            "SELECT set_config('app.user_id', %s, true), set_config('app.role', %s, true)",
            (str(user.id) if user else "", user.role if user else "anonymous"),
        )
        yield conn
