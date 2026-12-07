"""
External REST service #1: the LLM chat-completions API.

CloudMed generates its answers with Qwen3.8 Flash, served through
OpenRouter, which speaks the OpenAI-compatible REST protocol:

    POST https://openrouter.ai/api/v1/chat/completions
    Authorization: Bearer <OpenRouter API key>
    {"model": "qwen/qwen3.8-flash", "messages": [...], "max_tokens": 1024}

and reads `choices[0].message.content` from the JSON response. URL, model and
key come from LLM_API_URL / LLM_MODEL / LLM_API_KEY, so any OpenAI-compatible
provider works without code changes. A message may carry an image as an
`image_url` content part (the model accepts vision input), see app/services/assistant.py.

Qwen3.8 Flash costs about USD 0.0001 per answer (365 input + ~120 output tokens);
max_tokens caps the cost of a single call. If a model returns inline
<think> reasoning, only the final answer is kept. The model's reasoning
tokens count against max_tokens too, so structured tasks (the doctor
referral) switch reasoning off with OpenRouter's `reasoning` parameter;
providers that do not know the parameter ignore it.
Failures are translated into REST-conformant errors for our own clients:
missing API key -> 503, timeout -> 504, network/HTTP/format errors -> 502.
"""

import logging
import re

import httpx

from app.config import get_settings
from app.errors import UpstreamError

TIMEOUT = httpx.Timeout(60.0, connect=10.0)
MAX_TOKENS = 1024  # an answer is ~200 words; caps the cost of one call
THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL)  # inline reasoning, if a provider returns it

logger = logging.getLogger(__name__)


def chat(
    messages: list[dict],
    transport: httpx.BaseTransport | None = None,
    *,
    max_tokens: int = MAX_TOKENS,
    reasoning: bool = True,
) -> str:
    """Send chat `messages` to the configured model and return the answer text.

    `transport` lets the tests plug in httpx.MockTransport instead of the network.
    `reasoning=False` asks the provider to answer without a thinking phase.
    """
    settings = get_settings()
    if not settings.llm_api_key:
        raise UpstreamError(503, "LLM service is not configured (LLM_API_KEY is missing)")

    try:
        with httpx.Client(timeout=TIMEOUT, transport=transport) as client:
            response = client.post(
                settings.llm_api_url,
                headers={"Authorization": f"Bearer {settings.llm_api_key}"},
                json={
                    "model": settings.llm_model,
                    "messages": messages,
                    "max_tokens": max_tokens,
                    **({} if reasoning else {"reasoning": {"enabled": False}}),
                },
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
