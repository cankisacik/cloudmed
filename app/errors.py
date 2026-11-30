"""
Domain exceptions and their translation into REST-conformant HTTP responses.

Keeping the mapping in one place makes the status-code semantics explicit:

    GuardrailBlocked               -> 422 Unprocessable Content (not an acceptable medical question)
    UpstreamError                  -> 502 / 503 / 504 (an external REST service failed)
    UniqueViolation                -> 409 Conflict (duplicate username / knowledge question)
    other IntegrityError           -> 422 (violates a database constraint)
    InsufficientPrivilege          -> 403 Forbidden (blocked by a database role/RLS policy)
    OperationalError / PoolTimeout -> 503 Service Unavailable (Cloud SQL unreachable)
"""

import logging

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)


class UpstreamError(Exception):
    """An external REST service failed; `status_code` is what our API returns."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class GuardrailBlocked(Exception):
    """A question was rejected by the CloudMed guardrails before reaching the LLM."""

    def __init__(self, detail: str, safety: dict):
        super().__init__(detail)
        self.detail = detail
        self.safety = safety


def register_exception_handlers(app: FastAPI) -> None:
    """Attach the handlers above to the FastAPI application."""

    @app.exception_handler(GuardrailBlocked)
    async def guardrail_blocked(_: Request, exc: GuardrailBlocked) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": exc.detail, "safety": exc.safety})

    @app.exception_handler(UpstreamError)
    async def upstream_error(_: Request, exc: UpstreamError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    @app.exception_handler(psycopg.IntegrityError)
    async def integrity_error(_: Request, exc: psycopg.IntegrityError) -> JSONResponse:
        if isinstance(exc, psycopg.errors.UniqueViolation):
            return JSONResponse(status_code=409, content={"detail": "A resource with the same unique value already exists"})
        return JSONResponse(status_code=422, content={"detail": "The request violates a database constraint"})

    @app.exception_handler(psycopg.errors.InsufficientPrivilege)
    async def insufficient_privilege(_: Request, exc: Exception) -> JSONResponse:
        logger.warning("Database security policy denied a request: %s", exc)
        return JSONResponse(status_code=403, content={"detail": "Forbidden by database security policy"})

    @app.exception_handler(psycopg.OperationalError)  # also covers psycopg_pool.PoolTimeout
    async def database_unavailable(_: Request, exc: Exception) -> JSONResponse:
        logger.error("Database unavailable: %s", exc)
        return JSONResponse(status_code=503, content={"detail": "Database temporarily unavailable"})
