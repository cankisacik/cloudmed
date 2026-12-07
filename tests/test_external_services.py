"""Unit tests of the external REST clients (LLM chat completions, openFDA) using httpx.MockTransport."""

import json

import httpx
import pytest

from app.config import get_settings
from app.errors import UpstreamError
from app.services import llm, openfda

MESSAGES = [{"role": "user", "content": "What is asthma?"}]


def test_llm_request_and_response():
    settings = get_settings()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url == settings.llm_api_url
        assert request.headers["authorization"] == f"Bearer {settings.llm_api_key}"
        body = json.loads(request.content)
        assert body == {"model": settings.llm_model, "messages": MESSAGES, "max_tokens": llm.MAX_TOKENS}
        # a provider may inline the model's reasoning: only the final answer must be kept
        return httpx.Response(200, json={"choices": [{"message": {"content": "<think>plan</think>  Asthma is ...  "}}]})

    assert llm.chat(MESSAGES, transport=httpx.MockTransport(handler)) == "Asthma is ..."

    def no_thinking(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["max_tokens"] == 2048 and body["reasoning"] == {"enabled": False}
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    assert llm.chat(MESSAGES, transport=httpx.MockTransport(no_thinking), max_tokens=2048, reasoning=False) == "{}"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(401, json={"error": {"message": "invalid key"}}),
        httpx.Response(200, json={"error": {"message": "provider down"}}),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"choices": [{"message": {"content": None}}]}),  # budget spent on reasoning
        httpx.Response(200, json={"choices": [{"message": {"content": "<think>only reasoning</think>"}}]}),
    ],
)
def test_llm_failures_map_to_bad_gateway(response):
    with pytest.raises(UpstreamError) as error:
        llm.chat(MESSAGES, transport=httpx.MockTransport(lambda request: response))
    assert error.value.status_code == 502


def test_llm_timeout_maps_to_gateway_timeout():
    def handler(request):
        raise httpx.ReadTimeout("too slow", request=request)

    with pytest.raises(UpstreamError) as error:
        llm.chat(MESSAGES, transport=httpx.MockTransport(handler))
    assert error.value.status_code == 504


def test_openfda_labels_are_summarised():
    label = {
        "openfda": {"brand_name": ["Advil"], "generic_name": ["IBUPROFEN"], "manufacturer_name": ["Pfizer"], "route": ["ORAL"]},
        "purpose": ["Pain reliever/fever reducer"],
        "warnings": ["x" * 2000],
        "effective_time": "20240115",
        "set_id": "abc",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.fda.gov"
        assert request.url.params["search"] == 'openfda.brand_name:"ibuprofen" OR openfda.generic_name:"ibuprofen"'
        return httpx.Response(200, json={"results": [label]})

    [summary] = openfda.search_drug_labels("ibuprofen", transport=httpx.MockTransport(handler))
    assert summary["brand_name"] == "Advil" and summary["route"] == ["ORAL"]
    assert summary["effective_date"] == "2024-01-15" and summary["indications"] is None
    assert len(summary["warnings"]) == openfda.MAX_FIELD_CHARS


def test_openfda_not_found_is_an_empty_list_and_errors_are_bad_gateway():
    not_found = httpx.MockTransport(lambda r: httpx.Response(404, json={"error": {"code": "NOT_FOUND"}}))
    assert openfda.search_drug_labels("unknownium", transport=not_found) == []
    with pytest.raises(UpstreamError) as error:
        openfda.search_drug_labels("ibuprofen", transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    assert error.value.status_code == 502
