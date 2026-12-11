"""Keep long opening context without replacing LiteLLM's transcript renderer."""

import pytest
from litellm.llms.anthropic.messages import safeguards

from codextender import patch


@pytest.fixture(autouse=True)
def upstream_limits(monkeypatch):
    # Restore the process-wide constants after every test, even on failure.
    monkeypatch.setattr(safeguards, "TRANSCRIPT_LINE_CHAR_LIMIT", 2_000)
    monkeypatch.setattr(safeguards, "TRANSCRIPT_CHAR_BUDGET", 24_000)


def test_default_limits_keep_opening_blocks_and_recent_turns():
    def block(text):
        return {"type": "text", "text": text}

    messages = [
        {"role": "user", "content": [
            block("Global guidance\n" + "g" * 18_000 + "\nStanding authorization\nAutonomous Runs"),
            block("Project guidance\n" + "p" * 13_000 + "\nEnd of project guidance"),
            block("Memory index\n" + "m" * 14_000 + "\nEnd of memory index"),
            block("Update documentation."),
        ]},
        {"role": "assistant", "content": "old turn " + "a" * 22_000},
        {"role": "user", "content": "b" * 22_000},
        {"role": "assistant", "content": "c" * 22_000},
        {"role": "user", "content": "latest turn " + "d" * 22_000},
    ]
    markers = ("Standing authorization", "Autonomous Runs", "End of project guidance", "End of memory index")
    before = safeguards.render_transcript(messages)
    assert all(marker not in before for marker in markers)

    assert patch.apply()
    after = safeguards.render_transcript(messages)
    assert all(marker in after for marker in markers)
    assert "latest turn" in after
    assert "old turn" not in after
    assert "earlier turns omitted" in after
    assert len(after) <= 100_000


def test_custom_limits_apply_to_litellm_renderer():
    assert patch.apply(classifier_transcript_line_char_limit=60, classifier_transcript_char_budget=120)
    messages = [
        {"role": "user", "content": "x" * 60 + "clipped"},
        {"role": "assistant", "content": "older " + "y" * 60},
        {"role": "user", "content": "latest"},
    ]
    before_budget = safeguards.render_transcript(messages[:1])
    assert "x" * 60 + " [truncated]" in before_budget
    assert "clipped" not in before_budget

    after_budget = safeguards.render_transcript(messages)
    assert "earlier turns omitted" in after_budget
    assert "latest" in after_budget
    assert "older" not in after_budget
    assert len(after_budget) <= 120
