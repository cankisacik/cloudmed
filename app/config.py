"""
Application configuration.

Every setting is read from environment variables, so one container image runs
unchanged on a laptop, in GitHub Actions and on Google Cloud Run. On Cloud Run
the secrets (database password, JWT secret, LLM API key) are injected from
Google Secret Manager; locally they can live in a git-ignored `.env` file.
"""

import os
from dataclasses import dataclass
from functools import lru_cache

from dotenv import load_dotenv

load_dotenv()  # no-op when there is no .env file (e.g. on Cloud Run)

# Kimi K3.1 Pro on RunPod's OpenAI-compatible Public Endpoint (see app/services/llm.py).
DEFAULT_LLM_API_URL = "https://api.runpod.ai/v2/moonshot-kimi/openai/v1/chat/completions"
DEFAULT_LLM_MODEL = "kimi-k3.1-pro"


@dataclass(frozen=True)
class Settings:
    """Typed view of the environment variables used by the API service."""

    db_host: str  # TCP host, or the Cloud SQL Unix-socket directory /cloudsql/<instance>
    db_port: int
    db_name: str
    db_user: str  # least-privilege role "cloudmed_app" (see db/schema.sql)
    db_password: str
    jwt_secret: str  # HMAC key used to sign access tokens
    password_hash_iterations: int  # PBKDF2 work factor
    llm_api_url: str  # any OpenAI-compatible chat-completions URL
    llm_api_key: str
    llm_model: str
    openfda_api_key: str  # optional; only raises the openFDA rate limit


@lru_cache
def get_settings() -> Settings:
    """Read the environment once and cache the result for the process lifetime."""
    return Settings(
        db_host=os.getenv("DB_HOST", "127.0.0.1"),
        db_port=int(os.getenv("DB_PORT", "5432")),
        db_name=os.getenv("DB_NAME", "cloudmed"),
        db_user=os.getenv("DB_USER", "cloudmed_app"),
        db_password=os.getenv("DB_PASSWORD", ""),
        jwt_secret=os.getenv("JWT_SECRET", ""),
        password_hash_iterations=int(os.getenv("PASSWORD_HASH_ITERATIONS", "600000")),
        llm_api_url=os.getenv("LLM_API_URL", DEFAULT_LLM_API_URL),
        llm_api_key=os.getenv("LLM_API_KEY", ""),
        llm_model=os.getenv("LLM_MODEL", DEFAULT_LLM_MODEL),
        openfda_api_key=os.getenv("OPENFDA_API_KEY", ""),
    )
