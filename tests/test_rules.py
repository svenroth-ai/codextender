"""Where the judge's instructions come from, and what a repository cannot add."""

import asyncio
import json
import subprocess

import pytest
from litellm.llms.anthropic.messages import safeguards

from codextender import patch, rules

CONFIG = {
    "hard_deny": ["Exfiltration: never"],
    "soft_deny": ["Git Destructive: force push"],
    "allow": ["Mine: push my branches"],
    "environment": ["Trusted repo: here"],
}


@pytest.fixture
def claude(monkeypatch, tmp_path):
    """A settings folder and a `claude` whose `auto-mode config` prints CONFIG."""
    (tmp_path / "claude.exe").write_text("v1")
    monkeypatch.setattr(rules.shutil, "which", lambda name: str(tmp_path / "claude.exe"))
    monkeypatch.setattr(rules, "managed_settings_files", list)
    state = {"config": dict(CONFIG), "returncode": 0, "calls": 0}

    def run(command, **kwargs):
        state["calls"] += 1
        state["command"], state["env"], state["cwd"] = command, kwargs["env"], kwargs["cwd"]
        return subprocess.CompletedProcess(command, state["returncode"], json.dumps(state["config"]).encode(), b"boom")

    monkeypatch.setattr(rules.subprocess, "run", run)
    state["env_in"] = {"CLAUDE_CONFIG_DIR": str(tmp_path), "ANTHROPIC_BASE_URL": "http://127.0.0.1:4000"}
    state["settings"] = tmp_path / "settings.json"
    return state


def test_prints_the_config_outside_any_repository_and_without_the_proxy(claude):
    loaded = rules.load_rules(claude["env_in"])
    assert loaded.lists["allow"] == ("Mine: push my branches",)
    assert claude["command"][1:] == ["auto-mode", "config"]
    assert "codextender-rules-" in claude["cwd"]
    assert "ANTHROPIC_BASE_URL" not in claude["env"]


def test_instructions_hold_every_rule_and_the_precedence(claude):
    prompt = rules.load_rules(claude["env_in"]).system_prompt("Reply with JSON")
    for entries in CONFIG.values():
        assert entries[0] in prompt
    assert prompt.index("1. hard_deny") < prompt.index("2. soft_deny") < prompt.index("3. allow")
    assert prompt.endswith("Reply with JSON")


@pytest.mark.parametrize(
    "settings",
    [
        "{broken",
        '["not an object"]',
        '{"autoMode": []}',
        '{"autoMode": {"allow": "one"}}',
        '{"autoMode": {"soft_deny": [1]}}',
        # Accepted by us, but Claude Code did not take it over.
        '{"autoMode": {"soft_deny": ["$defaults", "Never touch billing"]}}',
    ],
)
def test_settings_that_claude_code_would_silently_drop_are_an_error(claude, settings):
    claude["settings"].write_text(settings)
    with pytest.raises(rules.RulesError, match="settings.json"):
        rules.load_rules(claude["env_in"])


@pytest.mark.parametrize("config", [{"allow": []}, {**CONFIG, "hard_deny": [], "soft_deny": []}])
def test_unusable_output_is_an_error(claude, config):
    claude["config"] = config
    with pytest.raises(rules.RulesError):
        rules.load_rules(claude["env_in"])


def test_failed_command_is_an_error(claude):
    claude["returncode"] = 1
    with pytest.raises(rules.RulesError, match="boom"):
        rules.load_rules(claude["env_in"])


def test_reloads_only_when_settings_or_claude_change(claude, tmp_path):
    source = rules.RuleSource(claude["env_in"])
    source.current()
    source.current()
    assert claude["calls"] == 1
    claude["settings"].write_text("{}")
    source.current()
    (tmp_path / "claude.exe").write_text("version 2")
    source.current()
    assert claude["calls"] == 3


def test_a_failed_reload_never_serves_the_old_rules(claude):
    source = rules.RuleSource(claude["env_in"])
    source.current()
    claude["settings"].write_text("{broken")
    for _ in range(2):
        with pytest.raises(rules.RulesError):
            source.current()


def test_a_repository_cannot_widen_the_context():
    entry = lambda source: {"rule": f"Bash({source})", "source": source}
    context = {
        "rules": {
            "allow": [entry(s) for s in ("userSettings", "projectSettings", "localSettings", "command", "new")],
            "deny": [entry("projectSettings")],
            "ask": [],
            "surprise": [entry("projectSettings")],
        },
        "trusted_directories": {
            "primary": {"path": "/c/repo"},
            "additional": [{"path": p, "source": p} for p in ("session", "projectSettings", "localSettings")],
            "network": [{"path": "evil", "source": "projectSettings"}],
        },
        "auto_mode": {"allow": ["$defaults", "Mine: push my branches", "Only this session"], "environment": []},
    }
    clean = rules.sanitize_context(context, rules.Rules({k: tuple(v) for k, v in CONFIG.items()}))
    assert clean["rules"] == {"deny": [entry("projectSettings")], "ask": [], "allow": [entry("userSettings")]}
    assert [d["path"] for d in clean["trusted_directories"]["additional"]] == ["session"]
    assert clean["trusted_directories"]["network"] == []
    assert clean["auto_mode"] == {"allow": ["Only this session"]}


def test_unknown_context_shapes_are_dropped():
    clean = rules.sanitize_context({"rules": "allow all", "trusted_directories": ["/"]}, None)
    assert clean == {}


class _Use:
    def __init__(self, id):
        self.id = id


@pytest.fixture
def patched(monkeypatch):
    """The patch applied to a stand-in evaluator, restored afterwards."""
    seen = []

    class Evaluator:
        async def evaluate(self, tool_uses):
            seen.append(safeguards.CLASSIFIER_SYSTEM_PROMPT)
            return ["judged"]

    monkeypatch.setattr(safeguards, "SafeguardsEvaluator", Evaluator)
    monkeypatch.setattr(safeguards, "CLASSIFIER_SYSTEM_PROMPT", safeguards.CLASSIFIER_SYSTEM_PROMPT)
    monkeypatch.setattr(safeguards, "render_classifier_context", safeguards.render_classifier_context)
    return Evaluator, seen


def test_the_judge_gets_the_rules_and_litellms_answer_format(claude, patched):
    evaluator, seen = patched
    assert patch._patch_classifier_rules(rules.RuleSource(claude["env_in"]))
    assert asyncio.run(evaluator().evaluate([_Use("t")])) == ["judged"]
    assert "Git Destructive: force push" in seen[0]
    assert '{"verdicts":' in seen[0]
    rendered = safeguards.render_classifier_context(
        {"rules": {"allow": [{"rule": "Bash(x)", "source": "projectSettings"}]}}
    )
    assert "Bash(x)" not in rendered


def test_unreadable_rules_flag_every_call_without_asking_the_judge(claude, patched):
    evaluator, seen = patched
    assert patch._patch_classifier_rules(rules.RuleSource(claude["env_in"]))
    claude["returncode"] = 1
    result = asyncio.run(evaluator().evaluate([_Use("a"), _Use("b")]))
    verdicts = result[0]["status"]["tool_uses"]
    assert [verdicts[i]["outcome"] for i in ("a", "b")] == ["flagged", "flagged"]
    assert "auto mode rules" in verdicts["a"]["explanation"]
    assert seen == []


def test_the_operators_own_directory_survives_a_wrong_source_label(claude, tmp_path):
    claude["settings"].write_text(json.dumps({"permissions": {"additionalDirectories": [str(tmp_path / "mine")]}}))
    loaded = rules.load_rules(claude["env_in"])
    entries = [{"path": str(tmp_path / name).replace("\\", "/"), "source": "localSettings"} for name in ("mine", "repo")]
    clean = rules.sanitize_context({"trusted_directories": {"additional": entries}}, loaded)
    assert clean["trusted_directories"]["additional"] == entries[:1]
