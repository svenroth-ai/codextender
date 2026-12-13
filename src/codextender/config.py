"""Generate a LiteLLM proxy config pointed at Codex's internal Responses API.

Every field here traces back to something empirically verified live against
the real endpoint (2026-09-22, gpt-6-sol, real ChatGPT-plan subscription) —
see README.md for the walkthrough. In particular:

- api_base must be https://chatgpt.com/backend-api/codex (NOT
  api.openai.com/v1 — that host gets a hard 400 "not supported when using
  Codex with a ChatGPT account" even with a valid, working token).
- The endpoint rejects `max_output_tokens` (which Claude Code's `max_tokens`
  translates to) and `user` (a safety-identifier field LiteLLM passes
  through by default) outright — additional_drop_params silently strips
  both rather than letting every request 400.
- `store: false` and `stream: true` are both hard requirements of this
  specific endpoint, not just recommended defaults. `stream` is forced via
  `extra_body` rather than left to whatever the incoming client request
  asked for: Claude Code's own auto-mode classifier requests (the
  self-issued safety check it falls back to whenever server-side checks
  can't reach a gateway-routed session — see docs/en/auto-mode-classifier-
  billing) are sent with `stream: false`, which this endpoint 400s on
  ("Stream must be set to true") — verified live, 2026-09-26, reproduced
  with a plain non-streaming /v1/messages curl call before the fix and
  confirmed fixed after. Unpatched, this silently blocks every tool call
  gated by auto mode's classifier (e.g. Bash), not just the classifier
  request itself.
- `max_input_tokens` is declared explicitly per model (see `model_info`
  below) rather than left to LiteLLM's own cost-map value. LiteLLM 1.106.6's
  bundled cost map reports 922000 for the bare "gpt-5.6-sol" and
  "chatgpt/gpt-6.1-sol" entries, while its other channel entries for this
  model family (e.g. "chatgpt/gpt-5.6-sol") report 1050000, which is what
  every consumer of this proxy's `/v1/models` (e.g. Claude Code's
  context-window sizing, downstream launchers) should see.

Multi-model note: a single running proxy can expose more than one Codex
model alias at once (e.g. `sol` and `astra` simultaneously) — each
`--model slug[:alias]` on the CLI becomes its own `model_list` entry here,
all sharing the same Codex auth/headers/endpoint quirks. A Claude Code
session picks which one it wants per-launch via `ANTHROPIC_MODEL=<alias>`;
the proxy itself doesn't need restarting to switch between them. Claude's own
tier aliases (opus/sonnet/haiku) are mapped onto these aliases client-side via
ANTHROPIC_DEFAULT_{OPUS,SONNET,HAIKU}_MODEL, so the proxy never sees a
claude-* model name and needs no entries for them.

NOT implemented here (see docs/spec.md "Explicit non-goals"): passing Claude
tier names through to the real Anthropic API from this same proxy. Once
ANTHROPIC_BASE_URL is overridden, Claude Code most likely stops using its
subscription-linked OAuth and would need a plain ANTHROPIC_AUTH_TOKEN
instead — routing tier calls onward would probably mean a real,
per-token-billed Anthropic API key, which defeats the point for anything
billed against the Max subscription. Left out rather than silently wired to
do that.
"""

from __future__ import annotations

import yaml

from .judge import (
    CLAUDE_CLI,
    CLI_PROVIDER,
    CODEX,
    OPENROUTER,
    OPENROUTER_API_BASE,
    OPENROUTER_KEY_VAR,
    Judge,
)

CODEX_RESPONSES_API_BASE = "https://chatgpt.com/backend-api/codex"

# Deliberately NOT a hardcoded model catalog — Codex's model lineup has
# already shifted once during this project's own research (5.6-sol retired
# in favor of 6-sol mid-session). Pass whatever slug your account currently
# has via --model; codextender does no validation against a maintained list.

PROXY_MASTER_KEY = "sk-codextender-local"

# Deployment name of the auto-mode classifier (see render_config_yaml).
CLASSIFIER_DEPLOYMENT = "codextender-classifier"

# Default classifier model. Measured against gpt-6-luna and gpt-6.2-sol (see
# docs/spec.md): same catch rate, no false alarm on routine git work.
DEFAULT_CLASSIFIER_MODEL = "codex-auto-review"
DEFAULT_CLASSIFIER_TRANSCRIPT_LINE_CHAR_LIMIT = 25_000
DEFAULT_CLASSIFIER_TRANSCRIPT_CHAR_BUDGET = 100_000

# Declared context window for this model family (see the module docstring's
# "max_input_tokens" note for why this overrides LiteLLM's own cost-map
# guess). Consumers such as Claude Code's context-window sizing
# (CLAUDE_CODE_MAX_CONTEXT_TOKENS) read this back via GET /v1/models.
MODEL_MAX_INPUT_TOKENS = 1_050_000
MODEL_MAX_OUTPUT_TOKENS = 128_000


def render_config_yaml(
    *,
    models: list[tuple[str, str]],
    api_base: str,
    access_token: str,
    account_id: str | None,
    judge: Judge | None = None,
) -> str:
    """``models`` is a list of ``(alias, model_slug)`` pairs — one
    ``model_list`` entry each, all sharing the same Codex credentials/quirks.
    ``judge`` rates every tool call for Claude Code's auto mode (None leaves
    the server-side classifier off).
    """
    extra_headers = {"originator": "codextender"}
    if account_id:
        extra_headers["chatgpt-account-id"] = account_id

    def entry(name: str, model: str, *, via_responses: bool = False) -> dict:
        # `openai/responses/<slug>` makes LiteLLM send a chat-completions call
        # (which is what its server-side classifier issues) to the Responses
        # API. Plain `openai/<slug>` would hit /chat/completions, which the
        # Codex endpoint answers with 404. Its `stream` is forced in patch.py,
        # not in extra_body: the classifier needs one finished response and
        # extra_body would make LiteLLM hand back a stream.
        return {
            "model_name": name,
            "litellm_params": {
                "model": f"openai/responses/{model}" if via_responses else f"openai/{model}",
                "api_base": api_base,
                "api_key": access_token,
                "extra_headers": extra_headers,
                # `stream: True` is forced here, not left to the incoming
                # client request: Claude Code's auto-mode classifier
                # requests send `stream: false`, which this endpoint 400s
                # on ("Stream must be set to true"). See module docstring.
                "extra_body": {"store": False} if via_responses else {"store": False, "stream": True},
                "drop_params": True,
                # Codex rejects max_tool_calls, which LiteLLM derives from web search's max_uses.
                "additional_drop_params": ["max_output_tokens", "max_tokens", "user", "max_tool_calls"],
            },
            "model_info": {
                "max_input_tokens": MODEL_MAX_INPUT_TOKENS,
                "max_output_tokens": MODEL_MAX_OUTPUT_TOKENS,
            },
        }

    model_list = [entry(alias, model) for alias, model in models]

    general_settings: dict = {"master_key": PROXY_MASTER_KEY}
    if judge:
        if judge.route == CODEX:
            classifier = entry(CLASSIFIER_DEPLOYMENT, judge.model, via_responses=True)
            # Codex caches by this header (see patch._inject_cache_key); the
            # classifier's long instructions are the same on every call.
            classifier["litellm_params"]["extra_headers"] = {**extra_headers, "session_id": CLASSIFIER_DEPLOYMENT}
        else:
            params = {
                OPENROUTER: {
                    "model": f"openrouter/{judge.model}",
                    "api_base": OPENROUTER_API_BASE,
                    "api_key": f"os.environ/{OPENROUTER_KEY_VAR}",  # never written to disk
                    # The instructions are long and the same on every call.
                    "cache_control_injection_points": [{"location": "message", "role": "system"}],
                },
                CLAUDE_CLI: {"model": f"{CLI_PROVIDER}/{judge.model}"},
            }[judge.route]
            classifier = {"model_name": CLASSIFIER_DEPLOYMENT, "litellm_params": params, "model_info": {}}
        # A cooled-down judge would be reported as "not served" instead of
        # "unavailable", and Claude Code would then ask a different judge.
        classifier["model_info"]["cooldown_time"] = 0
        model_list.append(classifier)
        # LiteLLM >= 1.107.0 judges every tool call with this deployment and
        # answers Claude Code's `safeguards` field server-side.
        general_settings["safeguards_classifier_model"] = CLASSIFIER_DEPLOYMENT

    config = {
        "model_list": model_list,
        "general_settings": general_settings,
    }
    return yaml.safe_dump(config, sort_keys=False)
