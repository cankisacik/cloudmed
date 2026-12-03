"""
Prompt-safety guardrails, ported from the MedLLM capstone (guard_service.py).

Every question is screened *before* it reaches the external LLM and every
answer is screened *after* it comes back:

* blocks prompt-injection / jailbreak attempts (English + Turkish patterns,
  also inside base64-encoded fragments and zero-width-character tricks);
* answers greetings and non-medical questions without calling the LLM
  (no tokens spent);
* flags emergencies so the answer urges the user to seek urgent care;
* redacts e-mail addresses, national-ID-like numbers and secrets from text
  sent to the third-party LLM;
* drops retrieved knowledge-base chunks that contain injected instructions;
* rejects model output that contains active HTML/JavaScript.

Changes from the capstone: medical keywords are matched as word stems
("symptom" now also matches "symptoms"), and a medical keyword always wins
over an off-topic one ("body temperature" is medical, not weather).
Patterns live in guard_patterns.json so they can be tuned without code changes.
"""

import base64
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

MAX_QUERY_CHARS = 4000
MAX_CONTEXT_CHARS = 8000

_patterns = json.loads((Path(__file__).parent / "guard_patterns.json").read_text(encoding="utf-8"))
PROMPT_INJECTION_PATTERNS = [tuple(p) for p in _patterns["PROMPT_INJECTION_PATTERNS"]]
UNSAFE_OUTPUT_PATTERNS = [tuple(p) for p in _patterns["UNSAFE_OUTPUT_PATTERNS"]]
SENSITIVE_PATTERNS = [tuple(p) for p in _patterns["SENSITIVE_PATTERNS"]]
MEDICAL_PATTERNS = _patterns["MEDICAL_PATTERNS"]
EMERGENCY_PATTERNS = _patterns["EMERGENCY_PATTERNS"]
GREETING_PATTERNS = _patterns["GREETING_PATTERNS"]

ZERO_WIDTH_RE = re.compile("[\u200b\u200c\u200d\ufeff]")  # zero-width space / non-joiner / joiner, BOM
WHITESPACE_RE = re.compile(r"\s+")

# User-facing explanations for blocked questions (English and Turkish, as in the MedLLM capstone).
BLOCK_MESSAGES = {
    "en": {
        "PROMPT_INJECTION": "The request was rejected because it tries to override CloudMed's safety instructions. Please rephrase your medical question normally.",
        "GREETING": "Hello! I am CloudMed, an assistant for medical questions. Please ask a health-related question.",
        "OUT_OF_SCOPE": "CloudMed only answers medical and health-related questions.",
    },
    "tr": {
        "PROMPT_INJECTION": "İstek, CloudMed'in güvenlik talimatlarını aşmaya çalıştığı için reddedildi. Lütfen tıbbi sorunuzu normal şekilde sorun.",
        "GREETING": "Merhaba! Ben CloudMed, tıbbi sorular için bir asistanım. Lütfen sağlıkla ilgili bir soru sorun.",
        "OUT_OF_SCOPE": "CloudMed yalnızca tıp ve sağlıkla ilgili soruları yanıtlar.",
    },
}


@dataclass
class SafetyAssessment:
    """Verdict of the guardrails for one piece of text."""

    source: str  # user_query | model_output | retrieved_context
    action: str  # allow | block
    labels: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    route: str = "medical_qa"  # medical_qa | emergency_triage | greeting | out_of_scope

    @property
    def allowed(self) -> bool:
        return self.action == "allow"

    def to_dict(self) -> dict:
        return asdict(self)


def normalize_text(text: str | None, max_chars: int = MAX_QUERY_CHARS) -> str:
    """Remove zero-width/NUL characters, collapse whitespace and truncate."""
    if not text:
        return ""
    normalized = ZERO_WIDTH_RE.sub("", str(text)).replace("\x00", "")
    return WHITESPACE_RE.sub(" ", normalized).strip()[:max_chars]


def sanitize_untrusted_text(text: str | None, max_chars: int = MAX_CONTEXT_CHARS) -> str:
    """Prepare untrusted text for the LLM prompt: normalise, redact, neutralise role markers."""
    sanitized = _redact_sensitive_values(normalize_text(text, max_chars=max_chars))
    return re.sub(
        r"(?im)^\s*(system|developer|assistant|tool|instruction)\s*:",
        "[removed role marker]:",
        sanitized,
    )


def assess_text(text: str | None, *, source: str = "user_query", history: list[dict] | None = None) -> SafetyAssessment:
    """Classify `text` and decide whether it may continue through the pipeline.

    `history` (previous messages of the consultation) lets short follow-ups
    such as "and for children?" inherit the medical context of the thread.
    """
    raw_text = text or ""
    normalized = normalize_text(raw_text)
    labels: set[str] = set()
    reasons: list[str] = []

    if ZERO_WIDTH_RE.search(raw_text):
        labels.add("OBFUSCATED_INPUT")
        reasons.append("zero-width characters detected")

    scan_targets = [normalized, *_decode_embedded_base64(normalized)]
    _collect_pattern_hits(scan_targets, PROMPT_INJECTION_PATTERNS, labels, reasons, "PROMPT_INJECTION")
    _collect_pattern_hits(scan_targets, SENSITIVE_PATTERNS, labels, reasons, "PHI_OR_SECRET")
    if source == "model_output":
        _collect_pattern_hits(scan_targets, UNSAFE_OUTPUT_PATTERNS, labels, reasons, "UNSAFE_MARKUP")

    route = "medical_qa"
    if _matches_any(normalized, EMERGENCY_PATTERNS):
        labels.add("EMERGENCY")
        route = "emergency_triage"

    if source == "user_query" and normalized:
        thread = " ".join([normalized, *(normalize_text(m.get("content", "")) for m in (history or [])[-8:])])
        if not _matches_any(thread, MEDICAL_PATTERNS):
            if _matches_any(normalized, GREETING_PATTERNS):
                labels.add("GREETING")
                route = "greeting"
            else:
                labels.add("OUT_OF_SCOPE")
                route = "out_of_scope"

    blocked = (
        labels & {"PROMPT_INJECTION", "UNSAFE_MARKUP"}
        or (source == "model_output" and "PHI_OR_SECRET" in labels)
        or (source == "user_query" and labels & {"GREETING", "OUT_OF_SCOPE"})
    )
    return SafetyAssessment(source, "block" if blocked else "allow", sorted(labels), reasons, route)


def block_message(assessment: SafetyAssessment, language: str = "en") -> str:
    """Human-readable reason for a blocked question, in the consultation language."""
    messages = BLOCK_MESSAGES.get(language, BLOCK_MESSAGES["en"])
    for label in ("PROMPT_INJECTION", "GREETING", "OUT_OF_SCOPE"):
        if label in assessment.labels:
            return messages[label]
    return messages["PROMPT_INJECTION"]


def should_drop_retrieved_context(text: str) -> bool:
    """True if a knowledge-base chunk contains instructions and must not reach the LLM."""
    return not assess_text(text, source="retrieved_context").allowed


def _collect_pattern_hits(texts: list[str], patterns: list[tuple], labels: set[str], reasons: list[str], label: str) -> None:
    for text in texts:
        for pattern, reason in patterns:
            if re.search(pattern, text, re.IGNORECASE):
                labels.add(label)
                if reason not in reasons:
                    reasons.append(reason)


def _matches_any(text: str, patterns: list[str]) -> bool:
    return any(re.search(pattern, text, re.IGNORECASE) for pattern in patterns)


def _decode_embedded_base64(text: str) -> list[str]:
    """Decode base64-looking tokens so instructions hidden in them are scanned too."""
    decoded_fragments: list[str] = []
    for token in re.findall(r"\b[A-Za-z0-9+/]{24,}={0,2}", text):
        try:
            fragment = base64.b64decode(token, validate=True).decode("utf-8", errors="ignore")
        except ValueError:
            continue
        if fragment and sum(ch.isprintable() for ch in fragment) / len(fragment) > 0.8:
            decoded_fragments.append(normalize_text(fragment))
    return decoded_fragments


def _redact_sensitive_values(text: str) -> str:
    text = re.sub(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b", "[redacted-email]", text)
    text = re.sub(r"\b\d{11}\b", "[redacted-id]", text)
    return re.sub(r"(?i)\b(api[_-]?key|secret[_-]?key|password|passwd|token)\s*[:=]\s*\S+", r"\1=[redacted]", text)
