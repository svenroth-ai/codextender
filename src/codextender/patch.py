"""Fix five Codex-dialect gaps in LiteLLM's Anthropic<->Responses translation.

All verified live against the real chatgpt.com/backend-api/codex endpoint
(gpt-6-sol, 2026-09-22 for the first two, 2026-09-26 for the third):

1. stop_reason (see _patch_stop_reason): LiteLLM's AnthropicResponsesStreamWrapper
   decides `stop_reason` by inspecting the *final* `response.completed` event's
   `response.output` array for a `function_call` item. Codex's Responses API
   dialect leaves that array empty on `response.completed`, even though the
   individual `response.output_item.added`/`.done` events during the stream
   correctly carried `type: "function_call"`. Standard OpenAI Responses API
   providers populate that array; Codex's internal ChatGPT-plan surface does
   not. Net effect, unpatched: a Claude Code session sees `stop_reason:
   "end_turn"` after a tool call and never continues the tool loop.

2. system/developer role items (see _patch_system_role_items): when Claude
   Code's system prompt carries a prompt-cache breakpoint (the normal case),
   LiteLLM inserts a `role: "developer"` message into the Responses API
   `input` array instead of using the plain `instructions` string. Codex's
   dialect 400s on any non-user/assistant role in `input`
   ("System messages are not allowed"). While folding that content into
   `instructions`, we also drop Claude Code's `x-anthropic-billing-header:`
   line (see _strip_billing_header_line): its content changes on every
   request, so leaving it in would put a different prefix in front of Codex
   on every turn and defeat any prefix-based prompt caching on the backend.

3. Non-streaming requests (see _patch_force_streaming): Codex's endpoint hard-
   requires `stream: true` in the wire body, rejecting anything else with a
   400 ("Stream must be set to true") -- config.py's `extra_body` forces that
   at the wire level, but LiteLLM's OWN Python-level branch on whether to
   expect a plain `ResponsesAPIResponse` or a streaming iterator is driven
   separately, by the *caller's* original `stream` argument (i.e. whatever
   the client's own /v1/messages request said), not by extra_body. A caller
   that asks for `stream: false` -- which config.py's forced wire-level
   `stream: true` has nothing to do with -- still gets back a
   ResponsesAPIStreamingIterator instead of the ResponsesAPIResponse LiteLLM's
   own non-streaming code path expects, and it raises. Concretely, this is
   Claude Code's own auto-mode classifier request (see auto-mode-classifier-
   billing docs): when server-side classifier checks can't reach a gateway-
   routed session, Claude Code falls back to a self-issued, non-streaming
   classifier call over the SAME connection, and unpatched, every one of
   those calls breaks -- silently blocking every tool call gated by auto
   mode (Bash included), not just the classifier request itself.

4. Prompt-cache routing (see _inject_cache_key): verified live against the
   Codex endpoint (gpt-6.2-sol, ~23'000-token prefix, 2026-12-02): a
   body-level `prompt_cache_key` alone gives 0 cached tokens, even for
   back-to-back identical requests. A `session_id` request header carrying a
   stable value gives ~99 % cached tokens on the second request (22'912 of
   22'954), reproducibly. LiteLLM 1.106.6 sends the body key (the raw Claude
   Code session UUID) but no header. We derive one opaque, hashed key per
   conversation and send it as both.

5. Classifier requests (see _patch_chat_bridge_system_role): LiteLLM's
   server-side auto mode classifier is one chat completion routed to the
   Responses API; its system prompt hits the same "System messages are not
   allowed" 400 as gap 2, on the chat bridge instead of the Anthropic adapter.

None of the first three is a LiteLLM bug -- all are correct per the documented
Responses API contract that non-Codex providers actually implement. They're
Codex-specific gaps in its own dialect.

Patch strategy for all: black-box, at a public method boundary, not a
reimplementation of LiteLLM's internal translation logic. This survives
internal refactors as long as the wire-format shapes stay the same — which
they must, since those shapes ARE the documented API contracts, not
implementation details.

litellm is pinned to an exact version (see pyproject.toml) specifically so a
future LiteLLM release can't silently change these internals out from under
these patches without a deliberate version bump + re-verification here first.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import AsyncIterable, Mapping

from .config import (
    DEFAULT_CLASSIFIER_TRANSCRIPT_CHAR_BUDGET,
    DEFAULT_CLASSIFIER_TRANSCRIPT_LINE_CHAR_LIMIT,
)
from .rules import RulesError, RuleSource, sanitize_context
from .web_search import SearchSourceStream, has_domain_filter

logger = logging.getLogger("codextender.patch")

_PATCHED_ATTR = "_codextender_patched"


def apply(
    *,
    classifier_transcript_line_char_limit: int = DEFAULT_CLASSIFIER_TRANSCRIPT_LINE_CHAR_LIMIT,
    classifier_transcript_char_budget: int = DEFAULT_CLASSIFIER_TRANSCRIPT_CHAR_BUDGET,
    block_without_verdict: bool = False,
    rules: RuleSource | None = None,
) -> bool:
    """Apply the LiteLLM patches. A False return is a hard startup error."""
    return (
        _patch_stop_reason()
        and _patch_system_role_items()
        and _patch_force_streaming()
        and _patch_chat_bridge_system_role()
        and _patch_stop_sequences_route()
        and _patch_classifier_transcript_limits(
            line_char_limit=classifier_transcript_line_char_limit,
            char_budget=classifier_transcript_char_budget,
        )
        and (not block_without_verdict or _patch_block_without_verdict())
        and (rules is None or _patch_classifier_rules(rules))
    )


_ANSWER_FORMAT_MARKER = "Reply with only a JSON object"


def _patch_classifier_rules(rules: RuleSource) -> bool:
    """Give LiteLLM's classifier the operator's auto mode rules as instructions.

    LiteLLM's built-in instructions never say that the rules in the session's
    context apply. This replaces them with the rules Claude Code prints (see
    rules.py), keeping LiteLLM's own answer format, and removes what a
    repository contributed to the classifier context. LiteLLM builds and reads
    the classifier call as before. Without readable rules every call is
    flagged, and no judge is asked.
    """
    try:
        from litellm.llms.anthropic.messages import safeguards
    except ImportError:
        logger.error("Could not import LiteLLM safeguards; auto mode rules not applied.")
        return False

    cls = getattr(safeguards, "SafeguardsEvaluator", None)
    prompt = getattr(safeguards, "CLASSIFIER_SYSTEM_PROMPT", "")
    original_render = getattr(safeguards, "render_classifier_context", None)
    if cls is None or original_render is None or _ANSWER_FORMAT_MARKER not in prompt:
        logger.error("LiteLLM safeguards changed; auto mode rules not applied.")
        return False

    patched_attr = _PATCHED_ATTR + "_classifier_rules"
    if getattr(cls, patched_attr, False):
        return True

    answer_format = prompt[prompt.index(_ANSWER_FORMAT_MARKER) :]
    original_evaluate = cls.evaluate

    @functools.wraps(original_render)
    def patched_render(classifier_context):
        return original_render(sanitize_context(classifier_context, rules.last))

    @functools.wraps(original_evaluate)
    async def patched_evaluate(self, tool_uses):
        if tool_uses:
            try:
                current = await asyncio.to_thread(rules.current)
            except RulesError as exc:
                logger.error("auto mode rules unreadable, blocking: %s", exc)
                return _all_flagged(tool_uses, f"codextender cannot read the auto mode rules: {exc}")
            safeguards.CLASSIFIER_SYSTEM_PROMPT = current.system_prompt(answer_format)
        return await original_evaluate(self, tool_uses)

    safeguards.render_classifier_context = patched_render
    cls.evaluate = patched_evaluate
    setattr(cls, patched_attr, True)
    return True


def _all_flagged(tool_uses, explanation: str) -> list[dict]:
    verdict = {"type": "evaluated", "outcome": "flagged", "explanation": explanation}
    status = {"type": "available", "tool_uses": {use.id: dict(verdict) for use in tool_uses}}
    return [{"type": "dangerous_tool_use", "status": status}]


def _patch_block_without_verdict() -> bool:
    """Turn "no verdict" into "flagged" for a judge outside Codex.

    Verified live (Claude Code 2.1.346): on an `unavailable` verdict Claude
    Code does not block, it asks its own classifier on the session model, which
    behind this proxy is a Codex model. That would swap the configured judge
    without anyone noticing, so the proxy blocks the call itself. LiteLLM's
    evaluate() runs unmodified; only its missing verdicts are replaced.
    """
    try:
        from litellm.llms.anthropic.messages import safeguards
    except ImportError:
        logger.error("Could not import LiteLLM safeguards; unjudged calls would not be blocked.")
        return False

    cls = getattr(safeguards, "SafeguardsEvaluator", None)
    if cls is None or not hasattr(cls, "evaluate"):
        logger.error("LiteLLM no longer exposes SafeguardsEvaluator.evaluate.")
        return False

    patched_attr = _PATCHED_ATTR + "_block_without_verdict"
    if getattr(cls, patched_attr, False):
        return True

    original_evaluate = cls.evaluate

    @functools.wraps(original_evaluate)
    async def patched_evaluate(self, tool_uses):
        results = await original_evaluate(self, tool_uses)
        return [_block_unjudged(result, tool_uses) for result in results]

    cls.evaluate = patched_evaluate
    setattr(cls, patched_attr, True)
    return True


def _block_unjudged(result: dict, tool_uses) -> dict:
    status = result.get("status") or {}
    verdicts = status.get("tool_uses") or {}
    blocked = {}
    for use in tool_uses:
        verdict = verdicts.get(use.id) or {"type": "unavailable", "reason": status.get("type", "error")}
        if verdict.get("type") == "unavailable":  # "truncated" included: nobody rated it
            verdict = {
                "type": "evaluated",
                "outcome": "flagged",
                "explanation": "The configured auto mode judge gave no verdict "
                f"({verdict.get('reason')}), so codextender blocks this call.",
            }
        blocked[use.id] = verdict
    return {**result, "status": {"type": "available", "tool_uses": blocked}}


def _patch_classifier_transcript_limits(*, line_char_limit: int, char_budget: int) -> bool:
    """Set process-wide limits at startup, leaving LiteLLM's renderer intact."""
    try:
        from litellm.llms.anthropic.messages import safeguards
    except ImportError:
        logger.error("Could not import LiteLLM safeguards; classifier transcript limits not applied.")
        return False

    limits = {
        "TRANSCRIPT_LINE_CHAR_LIMIT": line_char_limit,
        "TRANSCRIPT_CHAR_BUDGET": char_budget,
    }
    if not all(hasattr(safeguards, name) for name in limits):
        logger.error("LiteLLM safeguards transcript constants are missing.")
        return False
    for name, value in limits.items():
        setattr(safeguards, name, value)
    return True


_TIER_ENV_VARS = (
    ("opus", "ANTHROPIC_DEFAULT_OPUS_MODEL"),
    ("sonnet", "ANTHROPIC_DEFAULT_SONNET_MODEL"),
    ("haiku", "ANTHROPIC_DEFAULT_HAIKU_MODEL"),
)


def _unknown_model_hint(model_name: str, aliases: list[str]) -> str:
    """Actionable text for a request whose model this proxy does not serve.
    Names the exact env var to set when the name is a Claude tier model
    (claude-opus-*, claude-sonnet-*, claude-haiku-*), a generic pointer otherwise.
    """
    served = ", ".join(aliases)
    lowered = str(model_name).lower()
    var = next((v for tier, v in _TIER_ENV_VARS if lowered.startswith("claude") and tier in lowered), None)
    if var is not None:
        fix = (
            f"Set {var} (or ANTHROPIC_MODEL, if it names this model) to one of them "
            "before launching Claude Code."
        )
    else:
        fix = "Set ANTHROPIC_MODEL to one of them before launching Claude Code."
    return f"codextender serves only these model aliases: {served}. {fix} See README, section Usage."


def install_unknown_model_hint(aliases: list[str]) -> bool:
    """Make the proxy's 'Invalid model name' 400 say what to do about it.

    Cosmetic and diagnostic only, so unlike ``apply()`` a failure here is a
    warning, not a startup error. Same strategy as the other patches: call
    LiteLLM's real ``ProxyModelNotFoundError.__init__`` unmodified, then
    replace the one field that is unhelpful (``detail``) with the original
    message plus the hint. Claude Code shows that text to the user or the
    agent, which can then fix its own launch env.
    """
    try:
        from litellm.proxy import route_llm_request as mod
    except ImportError:
        logger.warning("codextender: could not import LiteLLM's route_llm_request; unknown-model hint not installed.")
        return False

    cls = getattr(mod, "ProxyModelNotFoundError", None)
    if cls is None:
        logger.warning("codextender: LiteLLM no longer exposes ProxyModelNotFoundError; unknown-model hint not installed.")
        return False

    if getattr(cls, _PATCHED_ATTR, False):
        return True

    original_init = cls.__init__

    @functools.wraps(original_init)
    def patched_init(self, route, model_name, *args, **kwargs):
        original_init(self, route, model_name, *args, **kwargs)
        try:
            detail = self.detail
            if isinstance(detail, dict) and isinstance(detail.get("error"), str):
                detail["error"] = f"{detail['error']} {_unknown_model_hint(model_name, aliases)}"
        except Exception:  # never let a cosmetic hint mask the real 400
            logger.debug("codextender: could not append unknown-model hint", exc_info=True)

    cls.__init__ = patched_init
    setattr(cls, _PATCHED_ATTR, True)
    return True


def _patch_stop_reason() -> bool:
    """Monkeypatch LiteLLM's Anthropic-Responses stream wrapper (see module
    docstring: Codex leaves `response.completed.output` empty, so LiteLLM's
    own stop_reason inference misses tool calls).
    """
    try:
        from litellm.llms.anthropic.pass_through.responses_adapters import (
            streaming_iterator as mod,
        )
    except ImportError:
        logger.error(
            "codextender: could not import LiteLLM's AnthropicResponsesStreamWrapper "
            "module. Is litellm==1.113.1 installed? (pip show litellm)"
        )
        return False

    cls = getattr(mod, "AnthropicResponsesStreamWrapper", None)
    if cls is None:
        logger.error(
            "codextender: LiteLLM no longer exposes AnthropicResponsesStreamWrapper "
            "in the expected module. This patch needs updating for your installed "
            "litellm version."
        )
        return False

    if getattr(cls, _PATCHED_ATTR, False):
        return True  # already patched (e.g. re-entrant import)

    original_anext = cls.__anext__

    @functools.wraps(original_anext)
    async def patched_anext(self):
        chunk = await original_anext(self)
        _track_tool_use(self, chunk)
        _maybe_fix_stop_reason(self, chunk)
        return chunk

    original_sse_wrapper = cls.async_anthropic_sse_wrapper

    @functools.wraps(original_sse_wrapper)
    def patched_sse_wrapper(self):
        result = original_sse_wrapper(self)
        upstream = self.responses_stream
        if isinstance(upstream, AsyncIterable) and not isinstance(upstream, SearchSourceStream):
            self.responses_stream = SearchSourceStream(upstream)
        return result

    cls.__anext__ = patched_anext
    cls.async_anthropic_sse_wrapper = patched_sse_wrapper
    setattr(cls, _PATCHED_ATTR, True)
    logger.info("codextender: applied stop_reason patch to AnthropicResponsesStreamWrapper")
    return True


def _patch_system_role_items() -> bool:
    """Monkeypatch LiteLLM's Anthropic->Responses request translator.

    Root cause (verified live, 2026-09-22): when Claude Code's system prompt
    carries a prompt-cache breakpoint (routine — Claude Code always requests
    caching), LiteLLM's translate_request() inserts a `{"type": "message",
    "role": "developer", ...}` item at the front of `input` instead of using
    the plain top-level `instructions` string it uses otherwise. Codex's
    Responses API dialect 400s on any non-user/assistant role in `input`
    ("System messages are not allowed"), even "developer" — unlike standard
    OpenAI Responses API, which accepts it.

    Patch strategy: black-box, at the public translate_request() boundary.
    We call the original unmodified, then fold any system/developer role
    items in the returned `input` list into the plain `instructions` string
    instead of reimplementing the translator's cache-breakpoint logic.
    On the same boundary, use Codex's native web_search instead of the
    unsupported web_search_preview that LiteLLM emits for unfiltered searches.
    """
    try:
        from litellm.llms.anthropic.pass_through.responses_adapters import (
            transformation as mod,
        )
    except ImportError:
        logger.error(
            "codextender: could not import LiteLLM's Anthropic->Responses "
            "transformation module. Is litellm==1.113.1 installed?"
        )
        return False

    cls = getattr(mod, "LiteLLMAnthropicToResponsesAPIAdapter", None)
    if cls is None:
        logger.error(
            "codextender: LiteLLM no longer exposes "
            "LiteLLMAnthropicToResponsesAPIAdapter in the expected module. "
            "This patch needs updating for your installed litellm version."
        )
        return False

    patched_attr = _PATCHED_ATTR + "_system_role"
    if getattr(cls, patched_attr, False):
        return True

    original_translate_request = cls.translate_request

    @functools.wraps(original_translate_request)
    def patched_translate_request(self, *args, **kwargs):
        # Forward every argument untouched: newer LiteLLM releases add
        # parameters (auto_summary_level, drop_params, ...) that a fixed
        # signature here would reject.
        translated = original_translate_request(self, *args, **kwargs)
        tools = translated.get("tools")
        if tools:
            translated["tools"] = [
                {**tool, "type": "web_search"} if tool.get("type") == "web_search_preview" else tool
                for tool in tools
            ]
        return _fold_non_user_role_items_into_instructions(translated)

    cls.translate_request = patched_translate_request
    setattr(cls, patched_attr, True)
    logger.info(
        "codextender: applied system/developer-role patch to "
        "LiteLLMAnthropicToResponsesAPIAdapter"
    )
    return True


def _patch_chat_bridge_system_role() -> bool:
    """Monkeypatch LiteLLM's chat-completions -> Responses bridge.

    LiteLLM's server-side auto mode classifier (general_settings
    `safeguards_classifier_model`) issues one chat completion. The classifier
    deployment uses `openai/responses/<slug>`, so LiteLLM converts that chat
    call into a Responses API request. For the `openai` provider it keeps the
    system prompt as a `role: system` item in `input`, which Codex's dialect
    rejects ("System messages are not allowed"), the same gap as in
    _patch_system_role_items, on a different code path.

    Same bridge, second gap: the Codex endpoint requires `stream: true` on the
    wire, but the classifier call needs one finished response.

    Patch strategy: call transform_request() unmodified, then fold system and
    developer items of the returned request into `instructions` and force
    `stream: true` on the outgoing request.
    """
    try:
        from litellm.completion_extras.litellm_responses_transformation import (
            transformation as mod,
        )
    except ImportError:
        logger.error(
            "codextender: could not import LiteLLM's chat->Responses bridge. "
            "Is litellm>=1.107.0 installed?"
        )
        return False

    cls = getattr(mod, "LiteLLMResponsesTransformationHandler", None)
    if cls is None:
        logger.error(
            "codextender: LiteLLM no longer exposes "
            "LiteLLMResponsesTransformationHandler in the expected module. "
            "This patch needs updating for your installed litellm version."
        )
        return False

    patched_attr = _PATCHED_ATTR + "_chat_bridge"
    if getattr(cls, patched_attr, False):
        return True

    original_transform_request = cls.transform_request

    @functools.wraps(original_transform_request)
    def patched_transform_request(self, *args, **kwargs):
        request = original_transform_request(self, *args, **kwargs)
        # Codex rejects anything but stream:true on the wire. LiteLLM's own
        # flag for "does the caller want a stream" stays False for the
        # classifier call, so the bridge collects the stream into one
        # response (config.py therefore leaves `stream` out of extra_body for
        # that deployment).
        request["stream"] = True
        return _fold_non_user_role_items_into_instructions(request)

    cls.transform_request = patched_transform_request
    setattr(cls, patched_attr, True)
    logger.info("codextender: applied system-role and stream patch to LiteLLMResponsesTransformationHandler")
    return True


def _patch_stop_sequences_route() -> bool:
    """Monkeypatch LiteLLM's choice between the Responses API and chat completions.

    Root cause (verified live, 2026-12-11, litellm 1.113.1): an Anthropic
    request that carries `stop_sequences` is sent to chat completions
    (`_should_route_to_responses_api` returns False for it, because the
    Responses API has no stop parameter). The Codex endpoint serves only the
    Responses API and answers `/chat/completions` with 404, so the request
    fails and the router puts the deployment into cooldown. Claude Code's own
    client-side classifier sends `stop_sequences: ["</block>"]`.

    Patch strategy: call the decision unmodified, but tell it there are no
    stop sequences. Every deployment of this proxy is a Codex deployment.
    """
    try:
        from litellm.llms.anthropic.messages.native import handler as mod
    except ImportError:
        logger.error(
            "codextender: could not import LiteLLM's native Anthropic messages handler. "
            "Is litellm==1.113.1 installed?"
        )
        return False

    original = getattr(mod, "_should_route_to_responses_api", None)
    if original is None:
        logger.error(
            "codextender: LiteLLM no longer exposes _should_route_to_responses_api. "
            "This patch needs updating for your installed litellm version."
        )
        return False

    patched_attr = _PATCHED_ATTR + "_stop_sequences"
    if getattr(original, patched_attr, False):
        return True

    @functools.wraps(original)
    def patched_route(*args, **kwargs):
        if len(args) > 4:  # stop_sequences passed positionally
            args = (*args[:4], None, *args[5:])
        else:
            kwargs["stop_sequences"] = None
        return original(*args, **kwargs)

    setattr(patched_route, patched_attr, True)
    mod._should_route_to_responses_api = patched_route
    logger.info("codextender: applied stop_sequences routing patch to the native Anthropic messages handler")
    return True


def _patch_force_streaming() -> bool:
    """Monkeypatch LiteLLM's Anthropic->Responses async handler so a
    non-streaming caller (Claude Code's auto-mode classifier request) still
    works against an endpoint that hard-requires `stream: true`.

    Root cause (verified live, 2026-09-26): config.py's `extra_body: {"stream":
    true}` forces the WIRE request Codex sees to always stream, which fixes
    Codex's 400. But `async_anthropic_messages_handler`'s Python-level branch
    (SSE-wrap vs. plain-response) reads its own `stream` argument -- the
    caller's original request flag, untouched by extra_body -- so a caller
    that asked for `stream: false` still hits the non-streaming branch,
    which then chokes on the ResponsesAPIStreamingIterator extra_body's
    override produced instead of the ResponsesAPIResponse it expects.

    Patch strategy: always call the original handler with `stream=True`
    (matching what actually happens on the wire either way), then:
      - caller wanted streaming: return the SSE-encoded generator unchanged
        -- zero behavior change for the main chat path.
      - caller wanted non-streaming: drain the underlying stream wrapper's
        raw Anthropic-shaped event dicts ourselves (going around the
        SSE-encoding step, which only encodes bytes for transport) and
        aggregate them into the same AnthropicMessagesResponse shape
        `_ADAPTER.translate_response()` would have produced for a plain
        response, per the documented Anthropic Messages streaming event
        sequence (message_start / content_block_* / message_delta /
        message_stop).
    """
    try:
        from litellm.llms.anthropic.pass_through.responses_adapters import (
            handler as mod,
        )
    except ImportError:
        logger.error(
            "codextender: could not import LiteLLM's Anthropic->Responses "
            "handler module. Is litellm==1.113.1 installed?"
        )
        return False

    cls = getattr(mod, "LiteLLMMessagesToResponsesAPIHandler", None)
    if cls is None:
        logger.error(
            "codextender: LiteLLM no longer exposes "
            "LiteLLMMessagesToResponsesAPIHandler in the expected module. "
            "This patch needs updating for your installed litellm version."
        )
        return False

    patched_attr = _PATCHED_ATTR + "_force_streaming"
    if getattr(cls, patched_attr, False):
        return True

    original_async_handler = cls.async_anthropic_messages_handler

    @functools.wraps(original_async_handler)
    async def patched_async_handler(*args, stream: bool | None = False, **kwargs):
        _inject_cache_key(kwargs)
        if has_domain_filter(kwargs.get("tools")):
            # LiteLLM otherwise retries a rejected search without its domain filters.
            kwargs["drop_params"] = False
        result = await original_async_handler(*args, stream=True, **kwargs)
        if stream:
            return result
        return await _aggregate_anthropic_sse_stream(result)

    cls.async_anthropic_messages_handler = staticmethod(patched_async_handler)
    setattr(cls, patched_attr, True)
    logger.info(
        "codextender: applied force-streaming patch to "
        "LiteLLMMessagesToResponsesAPIHandler.async_anthropic_messages_handler"
    )
    return True


_CACHE_HEADER = "session_id"


def _inject_cache_key(kwargs: dict) -> None:
    """Add a per-conversation cache key to a handler call, in place.

    Sets `prompt_cache_key` (body) and a `session_id` header (merged into the
    deployment's own `extra_headers`, which LiteLLM would otherwise drop if we
    replaced them). No session id in the request means no key: the request
    goes out exactly as before. Never raises.
    """
    try:
        key = _cache_key_for_request(kwargs.get("metadata"), kwargs.get("system"))
        if key is None:
            return
        kwargs["prompt_cache_key"] = key
        headers = kwargs.get("extra_headers")
        kwargs["extra_headers"] = {**(headers if isinstance(headers, Mapping) else {}), _CACHE_HEADER: key}
    except Exception:  # an optimisation must never fail the request
        logger.debug("codextender: could not derive prompt cache key", exc_info=True)


def _session_id_from_metadata(metadata: object) -> str | None:
    """Claude Code's session id, from `metadata.user_id` (a JSON string)."""
    import json as _json

    if not isinstance(metadata, dict):
        return None
    user_id = metadata.get("user_id")
    if isinstance(user_id, str):
        try:
            user_id = _json.loads(user_id)
        except ValueError:
            return None
    if not isinstance(user_id, dict):
        return None
    session_id = user_id.get("session_id")
    return session_id if isinstance(session_id, str) and session_id else None


def _system_text(system: object) -> str:
    """The system prompt as plain text, minus the per-request billing line."""
    if isinstance(system, str):
        text = system
    elif isinstance(system, list):
        text = "\n".join(
            block["text"] for block in system
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        )
    else:
        return ""
    return _strip_billing_header_line(text)


def _cache_key_for_request(metadata: object, system: object) -> str | None:
    """Opaque key naming one conversation, or None without a session id.

    Claude Code runs the main agent and each subagent under the same session
    id but with different system prompts, so the key hashes both: calls of
    one conversation share a key, a different agent type gets its own. SHA-256 keeps the
    session id out of the request in plain text.
    """
    import hashlib

    session_id = _session_id_from_metadata(metadata)
    if session_id is None:
        return None
    digest = hashlib.sha256(f"{session_id}\0{_system_text(system)}".encode())
    return digest.hexdigest()[:32]


async def _aggregate_anthropic_sse_stream(sse_bytes_iter) -> dict:
    """Drain an Anthropic-format SSE byte stream (as produced by
    `AnthropicResponsesStreamWrapper.async_anthropic_sse_wrapper()`) into a
    single AnthropicMessagesResponse-shaped dict, per the documented event
    sequence: message_start, content_block_start/delta/stop (repeated per
    block), message_delta, message_stop.
    """
    import json as _json

    message: dict | None = None
    blocks: dict[int, dict] = {}
    partial_json: dict[int, str] = {}
    usage_updates: dict = {}
    stopped = failed = False

    # Drain to EOF even after a terminal event so the upstream body can close.
    async for raw in sse_bytes_iter:
        for event in _parse_sse_events(raw):
            etype = event.get("type")
            if etype == "error":
                failed = True
            if stopped or failed:
                continue
            if etype == "message_start":
                message = dict(event.get("message") or {})
            elif etype == "content_block_start":
                idx = event.get("index")
                block = dict(event.get("content_block") or {})
                if block.get("type") == "tool_use":
                    partial_json[idx] = ""
                blocks[idx] = block
            elif etype == "content_block_delta":
                idx = event.get("index")
                block = blocks.get(idx)
                if block is None:
                    continue
                delta = event.get("delta") or {}
                if delta.get("type") == "text_delta":
                    block["text"] = block.get("text", "") + delta.get("text", "")
                elif delta.get("type") == "input_json_delta":
                    partial_json[idx] = partial_json.get(idx, "") + delta.get("partial_json", "")
            elif etype == "content_block_stop":
                idx = event.get("index")
                if idx in partial_json:
                    raw_json = partial_json.pop(idx)
                    try:
                        blocks[idx]["input"] = _json.loads(raw_json) if raw_json else {}
                    except ValueError:
                        blocks[idx]["input"] = {}
            elif etype == "message_delta":
                delta = event.get("delta") or {}
                if message is not None:
                    # safeguard_results: the auto mode verdicts. Without them
                    # Claude Code asks its own classifier instead.
                    for key in ("stop_reason", "stop_sequence", "safeguard_results"):
                        if key in delta:
                            message[key] = delta[key]
                usage = event.get("usage")
                if isinstance(usage, dict):
                    usage_updates.update(usage)
            elif etype == "message_stop":
                stopped = True

    if failed:
        raise ValueError("codextender: upstream error in Codex response stream")
    if not stopped:
        raise ValueError("codextender: upstream response stream ended before message_stop")
    if message is None or message.get("stop_reason") is None:
        raise ValueError("codextender: upstream response stream has no complete message")

    message["content"] = [blocks[i] for i in sorted(blocks)]
    if usage_updates:
        message["usage"] = {**(message.get("usage") or {}), **usage_updates}
    return message


def _parse_sse_events(raw: bytes | str) -> list[dict]:
    """Parse one or more `data: {...}` SSE lines out of a raw chunk into
    their decoded JSON event dicts, ignoring `event:`/blank lines and a
    trailing `data: [DONE]` sentinel.
    """
    import json as _json

    text = raw.decode() if isinstance(raw, (bytes, bytearray)) else raw
    events: list[dict] = []
    for line in text.splitlines():
        if not line.startswith("data:"):
            continue
        payload = line[len("data:"):].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            events.append(_json.loads(payload))
        except ValueError:
            continue
    return events


_BILLING_HEADER_PREFIX = "x-anthropic-billing-header:"


def _strip_billing_header_line(text: str) -> str:
    """Drop Claude Code's `x-anthropic-billing-header:` line, if present.

    That line's content changes on every request (verified live,
    2026-09-28: two consecutive `claude -p` calls carried different
    `cc_version` build hashes), so leaving it in `instructions` puts a
    different prefix in front of Codex on every turn and defeats any
    prefix-based prompt caching the backend might do.
    """
    lines = text.split("\n")
    filtered = [
        line for line in lines
        if not line.strip().lower().startswith(_BILLING_HEADER_PREFIX)
    ]
    return "\n".join(filtered)


def _fold_non_user_role_items_into_instructions(kwargs: dict) -> dict:
    # Strip unconditionally, even if there's nothing to fold from `input`:
    # a request with no prompt-cache breakpoint never gets a `developer`
    # role item, so LiteLLM puts the system text straight into
    # `instructions` and the loop below never sees it.
    existing_instructions = kwargs.get("instructions") or ""
    if existing_instructions:
        kwargs["instructions"] = _strip_billing_header_line(existing_instructions)

    input_items = kwargs.get("input")
    if not isinstance(input_items, list):
        return kwargs

    # Only system/developer items before the first conversation turn belong in
    # `instructions`. Claude Code also inserts `role: system` items mid-conversation
    # (task notifications, hook context, skill lists), each valid for one turn.
    # Folding those into `instructions` turns "this event is not user input" into a
    # standing rule, so the model treats every later user message as automated.
    # They stay at their position, as user items (the text carries its own
    # <system-reminder> framing).
    remaining: list = []
    extracted_text: list[str] = []
    in_preamble = True
    kept_in_place = 0
    for item in input_items:
        role = item.get("role") if isinstance(item, dict) else None
        if role in ("system", "developer"):
            if in_preamble:
                for part in item.get("content") or []:
                    if isinstance(part, dict) and part.get("type") == "input_text" and part.get("text"):
                        stripped = _strip_billing_header_line(part["text"])
                        if stripped:
                            extracted_text.append(stripped)
                continue
            remaining.append({**item, "role": "user"})
            kept_in_place += 1
            continue
        if role in ("user", "assistant"):
            in_preamble = False
        remaining.append(item)

    if kept_in_place:
        logger.info("system_items folded=%d kept_in_place=%d", len(extracted_text), kept_in_place)
        kwargs["input"] = remaining

    if not extracted_text:
        return kwargs

    kwargs["input"] = remaining
    existing_instructions = kwargs.get("instructions") or ""
    joined = "\n".join(extracted_text)
    kwargs["instructions"] = f"{existing_instructions}\n{joined}" if existing_instructions else joined
    return kwargs


def _track_tool_use(instance, chunk: dict) -> None:
    if chunk.get("type") != "content_block_start":
        return
    content_block = chunk.get("content_block") or {}
    if content_block.get("type") == "tool_use":
        instance.__dict__["_codextender_saw_tool_use"] = True


def _maybe_fix_stop_reason(instance, chunk: dict) -> None:
    if chunk.get("type") != "message_delta":
        return
    if not instance.__dict__.get("_codextender_saw_tool_use"):
        return
    delta = chunk.get("delta") or {}
    if delta.get("stop_reason") == "end_turn":
        delta["stop_reason"] = "tool_use"
        logger.debug("codextender: corrected stop_reason end_turn -> tool_use")
