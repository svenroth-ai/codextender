"""Derivation of the per-conversation prompt cache key (patch.py)."""

import json

import pytest

from codextender import patch


def _meta(session_id: str) -> dict:
    return {"user_id": json.dumps({"device_id": "d", "account_uuid": "", "session_id": session_id})}


def test_same_session_same_key():
    a = patch._cache_key_for_request(_meta("s1"), "system prompt")
    b = patch._cache_key_for_request(_meta("s1"), "system prompt")
    assert a is not None and a == b


def test_different_session_different_key():
    assert patch._cache_key_for_request(_meta("s1"), "p") != patch._cache_key_for_request(_meta("s2"), "p")


def test_subagent_system_prompt_gets_own_key():
    assert patch._cache_key_for_request(_meta("s1"), "main") != patch._cache_key_for_request(_meta("s1"), "agent")


def test_billing_header_does_not_change_key():
    a = [{"type": "text", "text": "x-anthropic-billing-header: cc_version=1.aaa;\nSame prompt"}]
    b = [{"type": "text", "text": "x-anthropic-billing-header: cc_version=1.bbb;\nSame prompt"}]
    assert patch._cache_key_for_request(_meta("s1"), a) == patch._cache_key_for_request(_meta("s1"), b)


def test_string_and_block_system_agree():
    blocks = [{"type": "text", "text": "Same prompt"}]
    assert patch._cache_key_for_request(_meta("s1"), "Same prompt") == patch._cache_key_for_request(_meta("s1"), blocks)


def test_key_has_no_plaintext_session_id():
    key = patch._cache_key_for_request(_meta("my-secret-session"), "p")
    assert key is not None and "secret" not in key and len(key) == 32


@pytest.mark.parametrize(
    "metadata",
    [None, {}, {"user_id": None}, {"user_id": "plain-user"}, {"user_id": "{}"}, {"user_id": "[1]"},
     {"user_id": json.dumps({"session_id": ""})}, {"user_id": json.dumps({"session_id": 5})}, "oops"],
)
def test_missing_session_id_gives_no_key(metadata):
    assert patch._cache_key_for_request(metadata, "p") is None


def test_inject_sets_body_key_and_merges_headers():
    kwargs = {"metadata": _meta("s1"), "system": "p", "extra_headers": {"originator": "codextender"}}
    patch._inject_cache_key(kwargs)
    key = kwargs["prompt_cache_key"]
    assert kwargs["extra_headers"] == {"originator": "codextender", "session_id": key}


def test_inject_without_session_leaves_kwargs_untouched():
    kwargs = {"metadata": None, "system": "p", "extra_headers": {"a": "b"}}
    patch._inject_cache_key(kwargs)
    assert kwargs == {"metadata": None, "system": "p", "extra_headers": {"a": "b"}}


def test_inject_never_raises():
    patch._inject_cache_key({"metadata": _meta("s1"), "system": object(), "extra_headers": "bad"})
