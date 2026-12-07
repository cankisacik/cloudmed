"""
Pydantic models for request validation and response serialisation.

FastAPI uses them to (1) reject malformed input with 422 before any business
logic runs, (2) shape every JSON response, and (3) generate the OpenAPI
document behind the Swagger UI at /docs. Input models carry the validation
constraints; output models deliberately carry none.
"""

from datetime import datetime
from typing import Generic, Literal, TypeVar

from pydantic import AwareDatetime, BaseModel, Field, computed_field

from app.services.directory import specialty_name

T = TypeVar("T")
Language = Literal["en"]  # questions and answers are English only
Role = Literal["user", "admin"]

# Shared descriptions of error responses, shown per endpoint in the Swagger UI.
ERROR_DESCRIPTIONS = {
    400: "Bad request (operation not allowed in this state)",
    401: "Missing, invalid or expired access token",
    403: "Forbidden: admin role required, e-mail address not confirmed, or blocked by a database policy",
    404: "Resource not found (or not owned by the caller)",
    409: "Conflict with an existing resource",
    422: "Validation failed, or the question was rejected by the guardrails",
    429: "Too many attempts; wait and try again",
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
    email: str = Field(
        max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", examples=["alice@example.com"],
        description="Receives the confirmation code and appointment confirmations",
    )


class UserOut(BaseModel):
    id: int
    username: str
    role: Role
    created_at: datetime
    email: str | None = Field(default=None, description="Only present on the caller's own account views")
    email_verified: bool = Field(default=True, description="False until the confirmation code was entered")


class LoginName(BaseModel):
    username: str = Field(min_length=3, max_length=254, description="Username or e-mail address", examples=["alice"])


class EmailCode(LoginName):
    code: str = Field(pattern=r"^[0-9]{6}$", description="The 6-digit code from the confirmation e-mail", examples=["482913"])


class EmailVerified(BaseModel):
    email_verified: bool


class Detail(BaseModel):
    detail: str


class AuthProviders(BaseModel):
    google: bool = Field(description="\"Continue with Google\" is available")
    email_verification: bool = Field(description="New accounts must enter a code sent by e-mail")


class RoleUpdate(BaseModel):
    role: Role


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = Field(description="Token lifetime in seconds")


# ----------------------------------------------------------- consultations
MAX_IMAGE_CHARS = 6_000_000  # a 4 MB image as base64 plus the data-URL header
IMAGE_DESCRIPTION = (
    "Optional image to assess, as a data URL (`data:image/jpeg;base64,...`; JPEG, PNG or WebP, at most 4 MB). "
    "Only X-rays and photos of skin problems are accepted; the image is sent to the LLM and not stored."
)


class ConsultationCreate(BaseModel):
    question: str = Field(min_length=3, max_length=2000, examples=["What are the symptoms of pleural effusion?"])
    language: Language = Field(default="en", description="Only English (en) is supported")
    title: str | None = Field(default=None, min_length=1, max_length=200, description="Defaults to the question")
    image: str | None = Field(default=None, max_length=MAX_IMAGE_CHARS, description=IMAGE_DESCRIPTION, examples=[None])


class FollowUpCreate(BaseModel):
    question: str = Field(min_length=3, max_length=2000, examples=["How is it treated?"])
    image: str | None = Field(default=None, max_length=MAX_IMAGE_CHARS, description=IMAGE_DESCRIPTION, examples=[None])


class ConsultationUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=200, examples=["My chest X-ray questions"])


class MessageOut(BaseModel):
    id: int
    role: Literal["user", "assistant"]
    content: str
    sources: list[int] = Field(default_factory=list, description="Knowledge-base entry ids given to the LLM as evidence")
    safety: dict | None = Field(default=None, description="Guardrail verdicts for the question and the answer; `image.kind` is xray or skin if an image was assessed")
    created_at: datetime


class ConsultationSummary(BaseModel):
    id: int
    title: str
    language: str
    message_count: int
    created_at: datetime
    updated_at: datetime


class ConsultationOut(BaseModel):
    id: int
    title: str
    language: str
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


# ------------------------------------------------- doctor referral and appointments
Title = Literal["professor", "specialist", "surgeon", "general_practitioner"]
Urgency = Literal["emergency", "urgent", "routine"]


class HospitalOut(BaseModel):
    id: int
    name: str
    city: str
    address: str
    latitude: float
    longitude: float
    maps_url: str


class DoctorSummary(BaseModel):
    id: int
    full_name: str
    display_name: str = Field(description="Name with the title: Prof. or Dr.")
    title: Title
    specialty: str
    languages: list[str]
    photo_url: str = Field(description="Portrait (a stock photo), as a path on this server")
    hospital: HospitalOut

    @computed_field
    @property
    def specialty_name(self) -> str:
        """English name of the specialty."""
        return specialty_name(self.specialty)


class Education(BaseModel):
    degree: str
    school: str
    country: str
    year: int


class Experience(BaseModel):
    role: str
    place: str
    country: str
    years: str


class DoctorOut(DoctorSummary):
    bio: str
    education: list[Education]
    experience: list[Experience]


class DoctorSlots(BaseModel):
    doctor_id: int
    timezone: str = "Europe/Istanbul"
    slot_minutes: int = 30
    slots: list[datetime] = Field(description="Free start times, with the +03:00 offset of Turkey time")


class ReferralOut(BaseModel):
    specialty: str
    specialty_name: str = Field(description="Name of the specialty")
    specialties: list[str] = Field(description="Use as ?specialty= filters of GET /api/v1/doctors")
    urgency: Urgency
    reason: str
    summary: str = Field(description="Triage summary written by the LLM")
    questions: list[str] = Field(description="Questions the patient can ask the doctor")
    hospital: HospitalOut | None = Field(description="Hospital with the most doctors of that specialty")
    created_at: datetime


class AppointmentCreate(BaseModel):
    doctor_id: int
    starts_at: AwareDatetime = Field(description="One of the times returned by GET /api/v1/doctors/{id}/slots")
    consultation_id: int | None = Field(default=None, description="Its referral is copied into the confirmation")


class AppointmentOut(BaseModel):
    id: int
    starts_at: datetime
    ends_at: datetime
    consultation_id: int | None
    doctor: DoctorSummary
    triage: dict | None = Field(description="The referral the appointment was booked from")
    created_at: datetime
    email_sent: bool | None = Field(default=None, description="Only after booking: was the confirmation e-mailed?")
