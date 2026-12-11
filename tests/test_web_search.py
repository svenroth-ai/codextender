"""Send an Anthropic web search through the configured LiteLLM route."""

import asyncio
import json
from uuid import uuid4

import httpx
import pytest
import yaml
from litellm.router import Router

from codextender import patch
from codextender.config import render_config_yaml


@pytest.mark.parametrize(
    ("search_options", "expected_options"),
    [({}, {}), ({"allowed_domains": ["iana.org"]}, {"filters": {"allowed_domains": ["iana.org"]}})],
)
def test_web_search_uses_codex_tool_without_max_tool_calls(monkeypatch, search_options, expected_options):
    api_base = "https://example.invalid/codex"
    config = yaml.safe_load(
        render_config_yaml(
            models=[("sol", "gpt-6.2-sol")],
            api_base=api_base,
            access_token=uuid4().hex,
            account_id=None,
        )
    )
    requests = []

    async def capture_request(_client, request, **_kwargs):
        requests.append(request)
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=b"", request=request
        )

    assert patch.apply()
    monkeypatch.setattr(httpx.AsyncClient, "send", capture_request)
    router = Router(model_list=config["model_list"], num_retries=0)
    asyncio.run(
        router.aanthropic_messages(
            model="sol",
            messages=[{"role": "user", "content": "Search the web."}],
            max_tokens=256,
            stream=True,
            tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 1, **search_options}],
        )
    )

    (request,) = requests
    assert request.url == httpx.URL(f"{api_base}/responses")
    body = json.loads(request.content)
    assert body["tools"] == [{"type": "web_search", **expected_options}]
    assert "max_tool_calls" not in body
