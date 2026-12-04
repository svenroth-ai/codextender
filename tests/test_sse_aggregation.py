"""Non-streaming callers must never receive a partial success."""

import asyncio
import json

import pytest

from codextender import patch

START = {"type": "message_start", "message": {"type": "message", "content": [], "stop_reason": None}}
TEXT = {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": "fixture"}}
BLOCK_STOP = {"type": "content_block_stop", "index": 0}
DELTA = {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}
STOP = {"type": "message_stop"}
ERROR = {"type": "error", "error": {"type": "api_error", "message": "upstream fixture"}}


def aggregate(*events):
    async def stream():
        for event in events:
            yield f"data: {json.dumps(event)}\n\n".encode()

    return asyncio.run(patch._aggregate_anthropic_sse_stream(stream()))


def test_complete_response():
    result = aggregate(START, TEXT, BLOCK_STOP, DELTA, STOP)
    assert result["content"] == [{"type": "text", "text": "fixture"}]
    assert result["stop_reason"] == "end_turn"


@pytest.mark.parametrize("events", [(ERROR,), (START, TEXT, ERROR), (START, TEXT, BLOCK_STOP, DELTA, ERROR, STOP)])
def test_explicit_upstream_error_is_not_a_message(events):
    with pytest.raises(ValueError, match="upstream error") as exc:
        aggregate(*events)
    assert "upstream fixture" not in str(exc.value)


@pytest.mark.parametrize("terminal", [(BLOCK_STOP, DELTA, STOP), (ERROR,)])
def test_drain_to_eof_after_terminal_event(terminal):
    drained = False

    async def stream():
        nonlocal drained
        for event in (START, TEXT, *terminal):
            yield f"data: {json.dumps(event)}\n\n".encode()
        drained = True

    if terminal == (ERROR,):
        with pytest.raises(ValueError, match="upstream error"):
            asyncio.run(patch._aggregate_anthropic_sse_stream(stream()))
    else:
        asyncio.run(patch._aggregate_anthropic_sse_stream(stream()))
    assert drained


@pytest.mark.parametrize("events", [(STOP,), (START, STOP)])
def test_stop_without_complete_message_is_not_a_message(events):
    with pytest.raises(ValueError, match="has no complete message"):
        aggregate(*events)


@pytest.mark.parametrize("events", [(), (START, TEXT), (START, TEXT, BLOCK_STOP, DELTA)])
def test_eof_without_message_stop_is_not_a_message(events):
    with pytest.raises(ValueError, match="ended before message_stop"):
        aggregate(*events)
