"""
Pydantic models for request validation and response serialisation.

FastAPI uses them to (1) reject malformed input with 422 before any business
logic runs, (2) shape every JSON response, and (3) generate the OpenAPI
document behind the Swagger UI at /docs. Input models carry the validation
constraints; output models deliberately carry none.
"""

from datetime import datetime
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")
Language = Literal["en", "tr"]
Role = Literal["user", "admin"]

# Shared descriptions of error responses, shown per endpoint in the Swagger UI.
ERROR_DESCRIPTIONS = {
    400: "Bad request (operation not allowed in this state)",
    401: "Missing, invalid or expired access token",
    403: "Forbidden: requires the admin role or blocked by a database policy",
    404: "Resource not found (or not owned by the caller)",
    409: "Conflict with an existing resource",
    422: "Validation failed, or the question was rejected by the guardrails",
    502: "An external REST service failed",
    503: "A dependency (database or LLM) is unavailable",
    504: "An external REST service timed out",
}


def errors(*codes: int) -> dict:
    """Build the `responses=` argument of a route from status codes."""
    return {code: {"description": ERROR_DESCRIPTIONS[code]} for code in codes}


class Page(BaseModel, Generic[T]):
    """One page of a collection (limit/offset pagination)."""

    items: list[T]
    total: int
    limit: int
    offset: int


# ---------------------------------------------------------------- accounts
class UserCreate(BaseModel):
    username: str = Field(pattern=r"^[A-Za-z0-9_.-]{3,32}$", description="Stored in lower case", examples=["alice"])
    password: str = Field(min_length=8, max_length=128, examples=["correct-horse-42"])


class UserOut(BaseModel):
    id: int
    username: str
    role: Role
    created_at: datetime


class RoleUpdate(BaseModel):
    role: Role


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = Field(description="Token lifetime in seconds")


# ----------------------------------------------------------- consultations
class ConsultationCreate(BaseModel):
    question: str = Field(min_length=3, max_length=2000, examples=["What are the symptoms of pleural effusion?"])
    language: Language = Field(default="en", description="Answer language: en or tr")
    title: str | None = Field(default=None, min_length=1, max_length=200, description="Defaults to the question")


class FollowUpCreate(BaseModel):
    question: str = Field(min_length=3, max_length=2000, examples=["How is it treated?"])


class ConsultationUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=200, examples=["My chest X-ray questions"])


class MessageOut(BaseModel):
    id: int
    role: Literal["user", "assistant"]
    content: str
    sources: list[int] = Field(default_factory=list, description="Knowledge-base entry ids given to the LLM as evidence")
    safety: dict | None = Field(default=None, description="Guardrail verdicts for the question and the answer")
    created_at: datetime


class ConsultationSummary(BaseModel):
    id: int
    title: str
    language: Language
    message_count: int
    created_at: datetime
    updated_at: datetime


class ConsultationOut(BaseModel):
    id: int
    title: str
    language: Language
    created_at: datetime
    updated_at: datetime
    messages: list[MessageOut]


# ---------------------------------------------------------- knowledge base
class KnowledgeIn(BaseModel):
    question: str = Field(min_length=5, max_length=500, examples=["What is a pulmonary embolism?"])
    answer: str = Field(min_length=5, max_length=5000, examples=["A blood clot that blocks an artery in the lungs."])
    label: str | None = Field(default=None, max_length=100, examples=["Pulmonary Embolism"])
    source: str = Field(default="manual", max_length=100)


class KnowledgeOut(BaseModel):
    id: int
    question: str
    answer: str
    label: str | None
    source: str
    created_at: datetime
    updated_at: datetime


# ------------------------------------------------------------------ drugs
class DrugLabel(BaseModel):
    brand_name: str | None
    generic_name: str | None
    manufacturer: str | None
    route: list[str]
    purpose: str | None
    indications: str | None
    warnings: str | None
    dosage: str | None
    set_id: str | None
    effective_date: str | None


class DrugSearchOut(BaseModel):
    query: str
    count: int
    source: str
    results: list[DrugLabel]
