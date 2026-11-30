"""
External REST service #1: the LLM chat-completions API.

CloudMed generates its answers with Moonshot's Kimi K3.1 Pro, served by a
RunPod Public Endpoint that speaks the OpenAI-compatible REST protocol:

    POST https://api.runpod.ai/v2/moonshot-kimi/openai/v1/chat/completions
    Authorization: Bearer <RunPod API key>
    {"model": "kimi-k3.1-pro", "messages": [...], "max_tokens": 8192}

and reads `choices[0].message.content` from the JSON response. URL, model and
key come from LLM_API_URL / LLM_MODEL / LLM_API_KEY, so any OpenAI-compatible
provider (e.g. OpenRouter) works without code changes.

Kimi K3.1 Pro always reasons before it answers and the reasoning tokens count
towards max_tokens, hence the generous limit; only the final answer is kept.
Failures are translated into REST-conformant errors for our own clients:
missing API key -> 503, timeout -> 504, network/HTTP/format errors -> 502.
"""

import logging
import re

import httpx

from app.config import get_settings
from app.errors import UpstreamError

TIMEOUT = httpx.Timeout(120.0, connect=10.0)  # reasoning models can take a while
MAX_TOKENS = 8192  # reasoning + answer (RunPod recommends >= 8192 for Kimi K3.1 Pro)
THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL)  # inline reasoning, if a provider returns it

logger = logging.getLogger(__name__)


def chat(messages: list[dict], transport: httpx.BaseTransport | None = None) -> str:
    """Send chat `messages` to the configured model and return the answer text.

    `transport` lets the tests plug in httpx.MockTransport instead of the network.
    """
    settings = get_settings()
    if not settings.llm_api_key:
        raise UpstreamError(503, "LLM service is not configured (LLM_API_KEY is missing)")

    try:
        with httpx.Client(timeout=TIMEOUT, transport=transport) as client:
            response = client.post(
                settings.llm_api_url,
                headers={"Authorization": f"Bearer {settings.llm_api_key}"},
                json={"model": settings.llm_model, "messages": messages, "max_tokens": MAX_TOKENS},
            )
    except httpx.TimeoutException:
        raise UpstreamError(504, "LLM service timed out") from None
    except httpx.HTTPError as exc:
        logger.warning("LLM request failed: %s", exc)
        raise UpstreamError(502, "LLM service is unreachable") from None

    if response.status_code != 200:
        logger.warning("LLM service returned HTTP %s: %s", response.status_code, response.text[:300])
        raise UpstreamError(502, f"LLM service returned HTTP {response.status_code}")

    try:
        answer = response.json()["choices"][0]["message"]["content"]
    except (ValueError, LookupError, TypeError):
        raise UpstreamError(502, "LLM service returned an unexpected response") from None
    answer = THINK_BLOCK.sub("", answer).strip() if isinstance(answer, str) else ""
    if not answer:  # e.g. the whole token budget was spent on reasoning
        raise UpstreamError(502, "LLM service returned an empty answer")
    return answer
