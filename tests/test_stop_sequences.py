"""A request with stop_sequences must still go to the Responses API.

LiteLLM routes an Anthropic request that carries stop_sequences to chat
completions; the Codex endpoint answers that route with 404. Claude Code's own
client-side classifier sends stop_sequences ["</block>"].
"""

import pytest

from codextender import patch


@pytest.fixture
def route():
    assert patch.apply()
    from litellm.llms.anthropic.messages.native import handler

    return handler._should_route_to_responses_api


def test_stop_sequences_keep_the_responses_route(route):
    assert route("openai", "sol", "sol", None, stop_sequences=["</block>"]) is True


def test_no_stop_sequences_unchanged(route):
    assert route("openai", "sol", "sol", None) is True


def test_positional_stop_sequences_are_ignored_too(route):
    assert route("openai", "sol", "sol", None, ["</block>"]) is True
