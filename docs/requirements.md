# Requirements

## What this is

codextender lets you use an existing Codex subscription (ChatGPT Plus/Pro's Codex access) as the model behind Claude Code. It runs as a small local proxy built on top of LiteLLM that speaks the same API Claude Code already expects on one side, and Codex's own API on the other. So Claude Code works normally once it's pointed at `127.0.0.1` instead of Anthropic. The goal is simple: reuse a subscription you already have, with no separate login, billing relationship, or change to how Claude Code is used day to day.

For the exact CLI flags, environment variables, and HTTP contract this
implies, see `docs/spec.md`.

---

Lightweight requirements list (FR/AC format). Each requirement has an ID, a one-line statement, and acceptance criteria that describe observable behavior, not implementation.

| ID | Title |
|----|-------|
| [FR-01](#fr-01-anthropic-to-codex-translation) | Anthropic-to-Codex request/response translation |
| [FR-02](#fr-02-reuse-codex-cli-credentials) | Reuse Codex CLI credentials |
| [FR-03](#fr-03-correct-tool-use-stop_reason) | Correct tool-use `stop_reason` |
| [FR-04](#fr-04-fold-system-prompt-into-instructions) | Fold system prompt into `instructions` |
| [FR-05](#fr-05-serve-non-streaming-callers) | Serve non-streaming callers |
| [FR-06](#fr-06-declare-the-real-context-window) | Declare the real context window |
| [FR-07](#fr-07-serve-multiple-models-from-one-proxy) | Serve multiple models from one proxy |
| [FR-08](#fr-08-background-oauth-token-refresh) | Background OAuth token refresh |
| [FR-09](#fr-09-windows-autostart) | Windows autostart |
| [FR-10](#fr-10-manual-restart) | Manual restart |
| [FR-11](#fr-11-npx-distribution) | npx distribution |
| [FR-12](#fr-12-liveness-and-model-discovery-for-external-tooling) | Liveness + model discovery for external tooling |
| [FR-13](#fr-13-stable-prompt-cache-key-per-conversation) | Stable prompt-cache key per conversation |
| [FR-14](#fr-14-web-search-through-codex) | Web search through Codex |
| [FR-15](#fr-15-choose-the-auto-mode-judge) | Choose the auto mode judge |
| [FR-16](#fr-16-the-judge-follows-the-operators-auto-mode-rules) | The judge follows the operator's auto mode rules |

---

## FR-01: Anthropic-to-Codex translation

Claude Code should be usable with an existing Codex subscription after
pointing it at the proxy. Codextender translates supported Messages API
requests and responses to and from Codex's backend. It does not guarantee
parity with every Anthropic API feature.

**Acceptance criteria**
- Given `ANTHROPIC_BASE_URL` points at a running codextender instance, a
  normal Claude Code turn (text only, no tools) completes successfully.
- A Messages API request with a server-side web search tool can complete a
  search on the Codex endpoint and return an answer with source links.
- Requests to Codex use `chatgpt.com/backend-api/codex/responses`, not
  `api.openai.com/v1`.

## FR-02: Reuse Codex CLI credentials

Users shouldn't need a separate login or a second billing relationship just
to use their Codex subscription this way. codextender reuses the same login
the Codex CLI has already established on the machine.

**Acceptance criteria**
- Startup fails with a clear, actionable error if `auth.json` is missing or
  not in `chatgpt`-OAuth mode (not a stack trace).
- No separate API key or billing relationship is ever created.

## FR-03: Correct tool-use `stop_reason`

Claude Code needs to know when a turn ended because it should keep working
(e.g. a file edit or command is still in progress) versus when it's truly
done, so multi-step tasks complete correctly instead of stopping early.

**Acceptance criteria**
- After a function call that Claude Code needs to execute, the response
  carries `stop_reason: tool_use`, not `end_turn`.
- A turn with no tool call is unaffected (`stop_reason` unchanged).

## FR-04: Fold system prompt into `instructions`

A standard Claude Code session, with its default settings, including
prompt caching, must work out of the box, without the user needing to
change any configuration to accommodate this proxy.

**Acceptance criteria**
- A session with prompt caching enabled (the default) does not 400 on the
  first turn.
- The system prompt's content still reaches the model (folded into
  `instructions`), not silently dropped.
- Claude Code's `x-anthropic-billing-header:` line, whose content changes
  on every request, is stripped out of the folded text rather than passed
  through, so repeated turns present a stable prefix instead of one that
  changes every time and defeats prefix-based prompt caching on Codex's
  backend.
- A `role: system` item that Claude Code inserts mid-conversation stays at
  its position (sent as a `user` item) and is not folded into
  `instructions`, so a one-turn notice cannot turn into a standing rule.

## FR-05: Serve non-streaming callers

Not every request Claude Code itself sends is streamed — its own auto-mode
classifier request, for one, asks for a single, complete answer instead.
Both styles of caller need to keep working.

**Acceptance criteria**
- A non-streaming `/v1/messages` call against codextender returns a normal,
  complete `AnthropicMessagesResponse` JSON object (not a 400, not a raw SSE
  stream).
- A streaming call is unaffected — still returns SSE, unchanged shape.
- Both text and tool-use responses aggregate correctly for a non-streaming
  caller (text content and `tool_use` blocks with parsed `input`).
- An upstream error or a stream that ends without a complete message is
  reported as an error, not as a successful partial response.

## FR-06: Declare the real context window

Codex models support a much larger conversation history than Claude Code
assumes by default. Without correcting that assumption, Claude Code
compacts and summarizes conversations far earlier than necessary, losing
context the model could actually still use.

**Acceptance criteria**
- `GET /v1/models` reports the configured `max_input_tokens` and
  `max_output_tokens` for each deployment rather than inferring them
  from the upstream model slug.
- The declared numbers are a named constant in one place (`config.py`), not
  duplicated elsewhere in this repo.

## FR-07: Serve multiple models from one proxy

A user may want access to more than one Codex model variant without running
several proxies side by side, and switching between them should be
effortless.

**Acceptance criteria**
- `--model slug[:alias]` is repeatable on the CLI; each becomes its own
  `model_list` entry.
- Switching which model a session uses is a client-side `ANTHROPIC_MODEL`
  choice — it never requires restarting the proxy.
- The proxy serves only the aliases passed with `--model`; it has no
  entries for `claude-*` names. Claude's tier aliases are mapped client-side
  with `ANTHROPIC_DEFAULT_OPUS_MODEL`, `ANTHROPIC_DEFAULT_SONNET_MODEL` and
  `ANTHROPIC_DEFAULT_HAIKU_MODEL`, each set to an exposed alias. Left
  unmapped, a subagent with `model: opus` or the auto-mode classifier
  sends a `claude-*` name and gets a 400; for the classifier that blocks
  every tool call gated by auto mode.
- At startup the proxy logs the aliases it serves and which variables a
  caller must point at them.
- A request for a model the proxy does not serve returns a 400 whose message
  lists the served aliases and names the env var to set (for a Claude tier
  name such as `claude-opus-*`, the matching `ANTHROPIC_DEFAULT_*_MODEL`), so
  the fix is readable in the Claude Code session itself.

## FR-08: Background OAuth token refresh

A proxy that's left running for a long time — for instance, started
automatically at login — must keep working past the point where its
original credentials would normally expire, with no manual restart and no
interruption to the user.

**Acceptance criteria**
- A proxy left running past its baked-in token's expiry continues serving
  requests successfully (refresh happens transparently).
- A refresh failure (codex not on PATH, app-server unreachable) logs a
  warning and keeps using the existing token — it never crashes the proxy.
- Enabled by default; `--no-token-refresh` turns it off.

## FR-09: Windows autostart

For everyday use, the proxy should simply be available whenever the user
logs into Windows, with no manual step and nothing cluttering the desktop —
and it should be just as easy to remove again.

**Acceptance criteria**
- `install-windows-autostart.ps1` installs a Startup-folder entry (not a
  Scheduled Task — see `docs/architecture.md` for why).
- The proxy is reachable at `/health/liveliness` shortly after logon, with
  no console window left open.
- `-Uninstall` removes it cleanly.

## FR-10: Manual restart

After pulling or editing the source, restarting the proxy should be one
simple, reliable command — not something that requires knowing how it was
originally launched.

**Acceptance criteria**
- `start-codextender.ps1` stops any already-running instance, starts a
  fresh one, and confirms it's up via `/health/liveliness` before exiting.
- Requires no separate rebuild step (editable install).
- Requires `install-windows-autostart.ps1` (FR-09) to have been run at
  least once beforehand — it generates the launcher this script reuses, so
  the launch command/port/model flags stay in exactly one place.

## FR-11: npx distribution

Getting started shouldn't require cloning a repository or manually managing
a Python environment. Anyone with the right Node and Python versions should
be able to just run codextender.

**Acceptance criteria**
- `npx @svenroth-ai/codextender@latest <args>` finds/validates a Python
  3.11+ interpreter, creates an isolated venv at `~/.codextender/venv` if
  missing, installs/upgrades codextender into it from GitHub, and execs the
  real `codextender` binary with all arguments passed through unchanged.
- `--no-upgrade` skips the update check on a run where the venv already has
  an install.
- No PyPI package exists or is required — GitHub is the only source.

## FR-12: Liveness and model discovery for external tooling

Other tools that want to use this proxy — for example an internal launcher
— need a simple, reliable way to check that it's running and see which
models it currently offers, without having to talk to Codex directly.

**Acceptance criteria**
- The proxy accepts connections only on `127.0.0.1`, even if the process
  inherits a different `HOST` value.
- `GET /health/liveliness` requires no auth and returns 200 when the proxy
  is up.
- `GET /v1/models` returns the standard OpenAI list shape with the
  master-key bearer token and HTTP 401 without it. The list contains each
  session alias and, when enabled, the classifier deployment. Each entry
  includes `max_input_tokens` and `max_output_tokens` (see FR-06).

## FR-13: Stable prompt-cache key per conversation

Long Claude Code sessions resend a large, mostly unchanged prompt on every
call. Codex serves the unchanged part from cache only when calls of one
conversation are routed together, which it does by a `session_id` header.

**Acceptance criteria**
- Calls of one Claude Code session and agent carry the same key; another
  session or another agent type (different system prompt) carries a different one.
- The key is a hash. The session id is not sent in plain text.
- A request without a session id is sent unchanged, without a key, and does
  not fail.
- `store: false`, `stream: true` and the deployment's own headers are kept.

## FR-14: Web search through Codex

When WebSearch is permitted in Claude Code, a session backed by Codex can
search the web and use the results in its answer without configuring a
separate search provider.

**Acceptance criteria**
- A Claude Code session can invoke WebSearch through codextender and return
  an answer with source links from a completed Codex search.
- A `/v1/messages` request with the server-side web search tool works for
  both streaming and non-streaming callers.
- A source URL supplied only as a citation is included in the response
  text for both streaming and non-streaming callers.
- If Codex rejects an allowed or blocked domain filter, the request fails.
  The proxy does not retry the search without the filter.
- WebSearch uses the existing Codex subscription. No separate search API
  key or endpoint is required.

**Limitation:** The proxy does not forward the caller's `max_uses` limit to
Codex. See [the Messages API spec](spec.md#post-v1messages--anthropic-messages-api).

## FR-15: Choose the auto mode judge

The judge decides how often an unattended session is stopped. A user can pick
one outside the Codex backend without changing anything else in the session.

**Acceptance criteria**
- `--classifier-model` and `CODEXTENDER_CLASSIFIER_MODEL` accept a Codex slug,
  `openrouter/<slug>`, `claude-cli/<model alias>` and `off`. The flag wins. The
  default is `codex-auto-review`. The variable also reaches a proxy started by
  the Windows scripts.
- The startup output names the judge and its route.
- A missing OpenRouter key or a missing or logged-out `claude` CLI stops the
  start with a clear message. The key is never logged.
- The `claude` judge uses the user's login, cannot call this proxy, has no
  tools, hooks, MCP servers or instructions, and saves no session.
- For the two non-Codex routes, a call without a verdict is blocked. No other
  judge or provider is asked.

## FR-16: The judge follows the operator's auto mode rules

A judge that does not know the operator's standing rules blocks normal work.
One that takes rules from a repository lets the repository permit itself
anything.

**Acceptance criteria**
- The judge's instructions hold the `hard_deny`, `soft_deny`, `allow` and
  `environment` lists that `claude auto-mode config` prints, with the
  precedence of the auto mode documentation. No rule text is kept in this
  repository.
- A changed settings file or an updated Claude Code takes effect without a
  proxy restart.
- If the rules cannot be read, codextender does not start, and a running proxy
  blocks every rated call without asking the judge. Both say why.
- Permission allow rules and additional directories from a repository's
  settings files do not reach the judge. Its deny and ask rules do.
- `CLAUDE.md` files, tool results and other text the user did not type can
  restrict, never permit.
