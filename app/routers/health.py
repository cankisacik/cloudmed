"""
GET /health - liveness/readiness probe.

Returns 200 when the API can reach Cloud SQL and 503 Service Unavailable
otherwise, so monitoring (and the deploy script's smoke test) can tell a
healthy instance from one whose database is down.
"""

import psycopg
from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app import db

router = APIRouter(tags=["System"])


@router.get("/health", responses={503: {"description": "Database unreachable"}})
def health():
    """Check that the service is up and the database answers `SELECT 1`."""
    try:
        with db.transaction() as conn:
            conn.execute("SELECT 1")
    except psycopg.Error:  # includes psycopg_pool.PoolTimeout
        return JSONResponse(status_code=503, content={"status": "degraded", "database": "unavailable"})
    return {"status": "ok", "database": "ok"}
