"""
External REST service #2: the openFDA drug label API.

openFDA (https://open.fda.gov/apis/drug/label/) is a public REST API of the
U.S. Food and Drug Administration; no key is required (an optional key only
raises the rate limit). CloudMed queries it by brand or generic name:

    GET https://api.fda.gov/drug/label.json?search=openfda.brand_name:"x" OR openfda.generic_name:"x"&limit=3

and post-processes the very large label documents into a compact summary
(purpose, indications, warnings, dosage). openFDA reports "no matches" with
HTTP 404, which we turn into an empty result list.
"""

import logging

import httpx

from app.config import get_settings
from app.errors import UpstreamError

OPENFDA_URL = "https://api.fda.gov/drug/label.json"
TIMEOUT = httpx.Timeout(15.0, connect=5.0)
MAX_FIELD_CHARS = 600  # label sections can be several pages long

logger = logging.getLogger(__name__)


def search_drug_labels(name: str, limit: int = 3, transport: httpx.BaseTransport | None = None) -> list[dict]:
    """Return up to `limit` summarised FDA labels whose brand or generic name matches `name`.

    `name` must already be validated (letters, digits, spaces, hyphens) by the
    caller, so it cannot inject openFDA query syntax.
    """
    params: dict[str, str | int] = {
        "search": f'openfda.brand_name:"{name}" OR openfda.generic_name:"{name}"',
        "limit": limit,
    }
    api_key = get_settings().openfda_api_key
    if api_key:
        params["api_key"] = api_key

    try:
        with httpx.Client(timeout=TIMEOUT, transport=transport) as client:
            response = client.get(OPENFDA_URL, params=params)
    except httpx.TimeoutException:
        raise UpstreamError(504, "openFDA timed out") from None
    except httpx.HTTPError as exc:
        logger.warning("openFDA request failed: %s", exc)
        raise UpstreamError(502, "openFDA is unreachable") from None

    if response.status_code == 404:  # openFDA's way of saying "no matches"
        return []
    if response.status_code != 200:
        logger.warning("openFDA returned HTTP %s: %s", response.status_code, response.text[:300])
        raise UpstreamError(502, f"openFDA returned HTTP {response.status_code}")

    try:
        labels = response.json()["results"]
    except (ValueError, LookupError, TypeError):
        raise UpstreamError(502, "openFDA returned an unexpected response") from None
    return [_summarise(label) for label in labels]


def _summarise(label: dict) -> dict:
    """Keep the fields a patient cares about, each trimmed to MAX_FIELD_CHARS."""
    meta = label.get("openfda") or {}
    effective = label.get("effective_time") or ""
    return {
        "brand_name": _first(meta.get("brand_name")),
        "generic_name": _first(meta.get("generic_name")),
        "manufacturer": _first(meta.get("manufacturer_name")),
        "route": meta.get("route") or [],
        "purpose": _first(label.get("purpose")),
        "indications": _first(label.get("indications_and_usage")),
        "warnings": _first(label.get("warnings")),
        "dosage": _first(label.get("dosage_and_administration")),
        "set_id": label.get("set_id"),
        # openFDA dates look like 20240115 -> ISO 8601
        "effective_date": f"{effective[:4]}-{effective[4:6]}-{effective[6:8]}" if len(effective) == 8 else None,
    }


def _first(values: list | None) -> str | None:
    """openFDA wraps every field in a list: keep the first value, whitespace-normalised and trimmed."""
    if not values:
        return None
    text = " ".join(str(values[0]).split())
    return text if len(text) <= MAX_FIELD_CHARS else text[: MAX_FIELD_CHARS - 1] + "…"
