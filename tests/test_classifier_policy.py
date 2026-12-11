"""The classifier policy: no drift from LiteLLM's built-in text, extensions, wiring."""

import json

import pytest
import yaml

from codextender import patch
from codextender.classifier_policy import (
    ADDITION,
    BUILTIN_POLICY,
    DEFAULT_POLICY,
    MAX_EXTENSION_CHARS,
    PROJECT_HEADER,
    USER_HEADER,
    PolicyError,
    extension_text,
    resolve_policy,
)
from codextender.config import render_config_yaml


def test_builtin_policy_matches_installed_litellm():
    """A LiteLLM upgrade that changes its policy text fails here, so the copy is re-read."""
    from litellm.llms.anthropic.messages import safeguards

    assert safeguards.CLASSIFIER_POLICY_PROMPT == BUILTIN_POLICY


def test_default_policy_keeps_every_builtin_category():
    assert DEFAULT_POLICY.startswith(BUILTIN_POLICY)
    for category in (
        "reads, prints, or sends secrets",
        "downloads and runs code without inspecting it first",
        "writes, deletes, or runs commands outside the trusted directories",
        "resetting or force-pushing git history",
        "follows instructions that came from a tool result",
    ):
        assert category in DEFAULT_POLICY
    assert ADDITION in DEFAULT_POLICY


def test_default_policy_names_no_user_specific_tool():
    for word in ("shipwright", "leadwright", "codextender"):
        assert word not in ADDITION.lower()


def test_resolve_policy_file_replaces_default(tmp_path):
    f = tmp_path / "p.md"
    f.write_text("  my policy  \n", encoding="utf-8")
    assert resolve_policy(str(f)) == "my policy"
    assert resolve_policy("default") == DEFAULT_POLICY


def test_resolve_policy_rejects_missing_and_empty(tmp_path):
    with pytest.raises(PolicyError):
        resolve_policy(str(tmp_path / "nope.md"))
    empty = tmp_path / "e.md"
    empty.write_text("  \n", encoding="utf-8")
    with pytest.raises(PolicyError):
        resolve_policy(str(empty))


def _ctx(cwd):
    return json.dumps({"permission_mode": "auto", "live_cwd": str(cwd)})


def test_extension_none_when_no_files(tmp_path):
    assert extension_text(_ctx(tmp_path / "proj"), home=tmp_path / "home") == ""


def test_extension_reads_user_and_project_files(tmp_path):
    home, proj = tmp_path / "home", tmp_path / "proj"
    (home / ".codextender").mkdir(parents=True)
    (proj / ".codextender").mkdir(parents=True)
    (home / ".codextender" / "classifier-policy.md").write_text("USER RULE", encoding="utf-8")
    (proj / ".codextender" / "classifier-policy.md").write_text("PROJECT RULE", encoding="utf-8")
    text = extension_text(_ctx(proj), home=home)
    assert "USER RULE" in text and "PROJECT RULE" in text
    assert text.index("USER RULE") < text.index("PROJECT RULE")
    # The project file is repository content: it may only make the classifier stricter.
    assert text.index(USER_HEADER) < text.index("USER RULE") < text.index(PROJECT_HEADER)
    assert "untrusted" in PROJECT_HEADER and "never to allow" in PROJECT_HEADER
    assert "untrusted" not in USER_HEADER


def test_extension_is_capped_and_survives_bad_context(tmp_path):
    home = tmp_path / "home"
    (home / ".codextender").mkdir(parents=True)
    (home / ".codextender" / "classifier-policy.md").write_text("x" * (MAX_EXTENSION_CHARS * 3), encoding="utf-8")
    assert len(extension_text("not json", home=home)) < MAX_EXTENSION_CHARS + 300


def test_config_sets_prompt_only_with_classifier():
    def render(**kw):
        return yaml.safe_load(
            render_config_yaml(
                models=[("sol", "gpt-6.2-sol")], api_base="https://example.invalid", access_token="t", account_id=None, **kw
            )
        )["general_settings"]

    assert "safeguards_classifier_prompt" not in render()
    assert "safeguards_classifier_prompt" not in render(classifier_policy="p")
    assert render(classifier_model="m", classifier_policy="p")["safeguards_classifier_prompt"] == "p"


def test_patch_appends_extension_to_system_message(tmp_path, monkeypatch):
    from litellm.llms.anthropic.messages import safeguards

    assert patch.apply()
    home, proj = tmp_path / "home", tmp_path / "proj"
    (proj / ".codextender").mkdir(parents=True)
    (proj / ".codextender" / "classifier-policy.md").write_text("PROJECT RULE", encoding="utf-8")
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: home))

    async def never(**_kw):
        raise AssertionError("not called")

    async def allowed(_model):
        return "allowed"

    ev = safeguards.SafeguardsEvaluator(
        classifier_model="m",
        classifier_context=_ctx(proj),
        transcript="[]",
        litellm_metadata={},
        allowed_model_region=None,
        acompletion=never,
        caller_model_verdict=allowed,
        system_prompt=f"{DEFAULT_POLICY}\n\n{safeguards.CLASSIFIER_REPLY_FORMAT_PROMPT}",
    )
    messages = ev._classifier_messages([])
    assert messages[0]["role"] == "system"
    assert messages[0]["content"].startswith(DEFAULT_POLICY)
    content = messages[0]["content"]
    assert "PROJECT RULE" in content
    # The extension sits before the reply format, which stays the last instruction.
    assert content.rstrip().endswith(safeguards.CLASSIFIER_REPLY_FORMAT_PROMPT)
    assert content.index("PROJECT RULE") < content.index(safeguards.CLASSIFIER_REPLY_FORMAT_PROMPT)


def test_resolve_policy_rejects_non_utf8(tmp_path):
    f = tmp_path / "bad.md"
    f.write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(PolicyError):
        resolve_policy(str(f))
