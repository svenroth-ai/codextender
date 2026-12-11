"""Send an Anthropic web search through the configured LiteLLM route."""

import asyncio
import json
from uuid import uuid4

import httpx
import pytest
import yaml
from litellm.exceptions import BadRequestError
from litellm.router import Router

from codextender import patch
from codextender.config import render_config_yaml

API_BASE = "https://example.invalid/codex"


@pytest.fixture
def search(monkeypatch):
    assert patch.apply()
    config = yaml.safe_load(
        render_config_yaml(
            models=[("sol", "gpt-6.2-sol")],
            api_base=API_BASE,
            access_token=uuid4().hex,
            account_id=None,
        )
    )
    router = Router(model_list=config["model_list"], num_retries=0)

    async def call(send, *, stream=True, **search_options):
        monkeypatch.setattr(httpx.AsyncClient, "send", send)
        return await router.aanthropic_messages(
            model="sol",
            messages=[{"role": "user", "content": "Search the web."}],
            max_tokens=256,
            stream=stream,
            tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 1, **search_options}],
        )

    return call


@pytest.mark.parametrize(
    ("search_options", "expected_options"),
    [({}, {}), ({"allowed_domains": ["iana.org"]}, {"filters": {"allowed_domains": ["iana.org"]}})],
)
def test_web_search_uses_codex_tool_without_max_tool_calls(search, search_options, expected_options):
    requests = []

    async def capture_request(_client, request, **_kwargs):
        requests.append(request)
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=b"", request=request
        )

    asyncio.run(search(capture_request, **search_options))

    (request,) = requests
    assert request.url == httpx.URL(f"{API_BASE}/responses")
    body = json.loads(request.content)
    assert body["tools"] == [{"type": "web_search", **expected_options}]
    assert "max_tool_calls" not in body


@pytest.mark.parametrize("domain_filter", ["allowed_domains", "blocked_domains"])
def test_rejected_domain_filter_is_not_removed_and_retried(search, domain_filter):
    requests = []
    domains = ["iana.org"]
    error = "Parameter 'filters' not supported with model"

    async def reject_filter(_client, request, **_kwargs):
        (tool,) = json.loads(request.content)["tools"]
        requests.append(tool)
        if "filters" not in tool:
            pytest.fail("Retried the search without the requested domain filter")
        return httpx.Response(400, json={"error": {"message": error}}, request=request)

    with pytest.raises(BadRequestError, match=error):
        asyncio.run(search(reject_filter, **{domain_filter: domains}))
    assert requests == [{"type": "web_search", "filters": {domain_filter: domains}}]


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("source", ["item", "event", "both", "inline"])
def test_search_sources_appear_once_in_answer_text(search, stream, source):
    url = "https://www.iana.org/help/example-domains"
    text = f"Official page: <{url}>" if source == "inline" else "I found the official page."
    citation = {"type": "url_citation", "url": url, "title": "Example Domains", "start_index": 0, "end_index": 5}
    message = {"id": "msg_1", "type": "message", "role": "assistant", "status": "completed", "content": []}
    position = {"item_id": "msg_1", "output_index": 0, "content_index": 0}
    complete = {"id": "resp_1", "object": "response", "created_at": 0, "status": "completed", "output": []}
    events = [
        {"type": "response.output_item.added", "output_index": 0, "item": {**message, "status": "in_progress"}},
        {"type": "response.output_text.delta", "delta": text, **position},
        {"type": "response.output_text.annotation.added", "annotation_index": 0, "annotation": citation, **position},
        {"type": "response.output_item.done", "output_index": 0, "item": {**message, "content": [
            {"type": "output_text", "text": text, "annotations": [citation] if source != "event" else []}
        ]}},
        {"type": "response.completed", "response": complete},
    ]
    if source == "item":
        del events[2]
    payload = "".join(f"data: {json.dumps(event)}\n\n" for event in events).encode()

    async def send(_client, request, **_kwargs):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=payload, request=request)

    async def answer():
        response = await search(send, stream=stream)
        if not stream:
            return "".join(block["text"] for block in response["content"] if block["type"] == "text")
        events = [
            json.loads(line[6:])
            async for chunk in response
            for line in chunk.splitlines()
            if line.startswith(b"data: {")
        ]
        assert events[-1]["type"] == "message_stop"
        return "".join(event.get("delta", {}).get("text", "") for event in events)

    result = asyncio.run(answer())
    assert text in result
    assert result.count(url) == 1
