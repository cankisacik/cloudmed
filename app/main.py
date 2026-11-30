"""
CloudMed - FastAPI application entry point.

Builds the REST API, wires routers, middleware and error handlers, and opens
the Cloud SQL connection pool on start-up. The OpenAPI document is generated
dynamically from the code and served with an interactive Swagger UI at /docs.

Run locally:   uvicorn app.main:app --reload
On Cloud Run:  see Dockerfile (uvicorn on $PORT behind Google's HTTPS front end)
"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import db
from app.config import get_settings
from app.errors import register_exception_handlers
from app.middleware import security_middleware
from app.routers import auth, consultations, drugs, health, knowledge, users

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

DESCRIPTION = """
**CloudMed** answers medical questions with a large language model grounded
in a curated knowledge base, and stores every consultation in **Cloud SQL for
PostgreSQL**. It runs serverless on **Google Cloud Run**.

* External REST services: **RunPod** (Kimi K3.1 Pro LLM) and **openFDA** (drug labels)
* Security: HTTPS, PBKDF2 password hashing, HS256 JWT, roles, PostgreSQL row-level security

How to try it: `POST /api/v1/auth/register`, then click **Authorize** and log in.

> CloudMed is an educational project, **not** a substitute for professional medical advice.
"""

TAGS = [
    {"name": "Auth", "description": "Accounts, login (OAuth2 password flow) and JWT access tokens."},
    {"name": "Consultations", "description": "The caller's private question/answer threads (CRUD)."},
    {"name": "Knowledge base", "description": "Medical Q&A used to ground answers. Public read, admin write."},
    {"name": "Drugs (openFDA)", "description": "Drug label lookup through the public openFDA REST API."},
    {"name": "Users (admin)", "description": "Account and role administration."},
    {"name": "System", "description": "Health check."},
]


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Fail fast on a missing JWT secret, then manage the database pool."""
    if len(get_settings().jwt_secret) < 32:
        raise RuntimeError("JWT_SECRET must be set to a random value of at least 32 characters")
    db.open_pool()
    yield
    db.close_pool()


app = FastAPI(
    title="CloudMed API",
    version="1.0.0",
    description=DESCRIPTION,
    openapi_tags=TAGS,
    lifespan=lifespan,
    swagger_ui_parameters={"persistAuthorization": True},  # keep the token across page reloads
)
app.middleware("http")(security_middleware)
register_exception_handlers(app)
for module in (health, auth, consultations, knowledge, drugs, users):
    app.include_router(module.router)


@app.get("/", include_in_schema=False)
def index():
    """Service entry point with links to the documentation."""
    return {
        "service": "CloudMed API",
        "version": app.version,
        "docs": "/docs",
        "openapi": "/openapi.json",
        "health": "/health",
        "disclaimer": "Educational project - not a substitute for professional medical advice.",
    }
