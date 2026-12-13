# Spec

See `docs/requirements.md` for *why* each piece exists, and
`docs/architecture.md` for *how* it's built. This document is split into a
**Business Spec** (what you get, in plain terms) and a **Technical Spec**
(the concrete interface contract).

## Business Spec

codextender exists to let you use an existing Codex subscription as the model behind Claude Code, without changing how Claude Code itself is used. Under the hood it's a small local proxy, built on LiteLLM, that stands in for Anthropic's own API: Claude Code is pointed at `127.0.0.1` instead of `api.anthropic.com`, and every request and response is translated transparently in both directions. A normal turn — including one that calls tools like file edits or shell commands — carries on correctly instead of stopping early, because codextender corrects the specific places where Codex's own response format would otherwise confuse Claude Code (for example, signaling that a tool call is still in progress rather than that the turn has ended) and adapts requests that would otherwise fail outright, such as a session with prompt caching turned on, which is Claude Code's default. It also serves both streaming and non-streaming callers correctly — not every request Claude Code itself sends is streamed; its own auto-mode classifier request, for one, asks for a single, complete answer, and Codex is always talked to as a stream either way.

There's no new account to create and nothing extra to pay for: codextender
reuses the login the Codex CLI has already established on the machine, and
fails fast with a clear, actionable error — not a stack trace — if that
login isn't set up correctly. Because Codex models support a much larger
conversation history than Claude Code assumes by default, codextender also
tells Claude Code the real, larger limit, so long working sessions aren't
compacted or summarized away earlier than necessary.

The proxy is meant to just be there when you need it. It can expose one
Codex model or several at once, and switching which one a session uses is
a client-side setting, not a proxy restart. It can be installed to start
automatically at Windows logon with no visible console window left open,
and — since it may then run unattended for a long time — its credentials
refresh themselves in the background before they'd otherwise expire,
without interrupting whatever's currently running; a refresh that fails
logs a warning and keeps using the existing token rather than taking the
whole proxy down. After pulling or editing the source, restarting it is a
single command that confirms the new instance is actually reachable before
it finishes, rather than leaving you to guess — though it does need the
autostart install to have been set up once beforehand, since it reuses
that launcher.

Getting started doesn't require cloning a repository or setting up a
Python environment by hand: anyone with the right Node and Python versions
can run it directly via `npx`, and it keeps itself up to date on each run
unless that check is explicitly skipped. For people developing on it, a
plain `pip install -e .` from source works the same way, with both paths
tracing back to the same GitHub repo — there's no separate package to
keep in sync. Either way, other tools — for instance an internal launcher
— can check that the proxy is up and see exactly which models it's
currently serving over plain HTTP, without needing to understand Codex's
own API at all.

For the reasoning behind each of these points, see `docs/requirements.md`.
For the exact flags, variables, and endpoints, see the Technical Spec
below.

## Technical Spec

### CLI (`codextender` / `npx @svenroth-ai/codextender@latest`)

| Flag | Default | Meaning |
|------|---------|---------|
| `--port` | `4000` | Port the proxy listens on, at `127.0.0.1` only. |
| `--model SLUG[:ALIAS]` | `gpt-6.2-sol:sol` | Repeatable. Codex model slug to expose, optionally aliased. No catalog is maintained — pass whatever slug your account currently has. |
| `--no-token-refresh` | off | Disables the background OAuth refresh thread. |
| `--token-refresh-interval SECONDS` | `1200` (20 min) | Interval the refresh loop targets; mainly for testing. |
| `--classifier-model MODEL` | `$CODEXTENDER_CLASSIFIER_MODEL`, else `codex-auto-review` | Judge for server-side auto-mode verdicts: a Codex slug, `openrouter/<slug>` or `claude-cli/<model alias>`. `off` disables the proxy classifier. |
| `--classifier-transcript-line-char-limit CHARS` | `25000` | Positive cap before JSON encoding for each classifier text block, oversized historical tool input, or compaction summary. |
| `--classifier-transcript-char-budget CHARS` | `100000` | Total budget for the rendered classifier transcript, not the entire classifier prompt. At least 100 characters and twice the configured line limit. |
| `--no-upgrade` (npm wrapper only) | off | Skip the `pip install --upgrade` freshness check on a run where the venv is already installed. |

### Claude Code settings

Codextender ships no Claude Code settings. A session uses the user's own
settings (`~/.claude/settings.json`, project settings). Checked: Claude Code
sends the user's permission `rules`, `auto_mode` text and `trusted_directories`
to the proxy's classifier (see "Auto mode classifier").

### Environment read by codextender itself

| Variable | Meaning |
|----------|---------|
| `CODEX_HOME` | Overrides `~/.codex` as the location of `auth.json`. Optional. |
| `CODEXTENDER_CLASSIFIER_MODEL` | Same values as `--classifier-model`; the flag wins. Optional. |
| `OPENROUTER_API_KEY` | Required for an `openrouter/` judge. Not logged or written to disk. |

Codextender binds only to `127.0.0.1`. `HOST` does not change the listener.
`ANTHROPIC_BASE_URL` sets the address Claude Code calls, not the listener.
Use the same port there as in `--port`.

### Environment a caller sets to use the proxy

```bash
ANTHROPIC_BASE_URL=http://127.0.0.1:4000 \
ANTHROPIC_AUTH_TOKEN=sk-codextender-local \
ANTHROPIC_MODEL=sol \
ANTHROPIC_DEFAULT_OPUS_MODEL=sol \
ANTHROPIC_DEFAULT_SONNET_MODEL=sol \
ANTHROPIC_DEFAULT_HAIKU_MODEL=sol \
CODEXTENDER_ACTIVE=1 \
CODEXTENDER_MODEL=sol \
claude
```

- `ANTHROPIC_AUTH_TOKEN` must equal the proxy's master key
  (`sk-codextender-local`, defined in `config.py::PROXY_MASTER_KEY`). The key
  is public and not unique to an installation. It is only for local use.
- `ANTHROPIC_MODEL` must be an alias currently exposed by the running proxy
  (see `--model` above).
- `ANTHROPIC_DEFAULT_OPUS_MODEL`, `ANTHROPIC_DEFAULT_SONNET_MODEL` and
  `ANTHROPIC_DEFAULT_HAIKU_MODEL` are required. They make Claude Code
  resolve the `opus`/`sonnet`/`haiku` aliases (subagent `model:` fields,
  `claude --model`, the auto-mode classifier) to a proxy alias instead of a
  `claude-*` name, which the proxy would reject with a 400. Each may point
  at a different exposed alias (e.g. opus on `astra`, the others on `sol`).
- `CODEXTENDER_ACTIVE` / `CODEXTENDER_MODEL` are **not read by codextender
  itself** — a marker convention for downstream tooling (e.g. an external
  code-review roster picker) that needs to know "this session's main model
  is actually a Codex model, even though the driving binary is `claude`".
  Harmless to omit if nothing downstream checks for them.
- Leave `CLAUDE_CODE_AUTO_MODE_SERVER` unset so Claude Code takes its
  auto mode verdicts from the proxy (see "Auto mode classifier").
- Recommended, to avoid premature compaction (FR-06):
  `CLAUDE_CODE_MAX_CONTEXT_TOKENS=<max_input_tokens from GET /v1/models>`.

## Auto mode classifier

Claude Code sends a `safeguards` field with every request. With
`general_settings.safeguards_classifier_model` set (LiteLLM 1.107.0 or newer),
the proxy asks one Codex model to judge each tool call of a response and
returns `safeguard_results` in the Anthropic format (in the final
`message_delta` of a streamed response, in the message body otherwise).
`--classifier-model` picks the judge (default `codex-auto-review`, `off`
disables). The generated config adds a deployment `codextender-classifier`. For
a Codex judge its model is `openai/responses/<slug>`, because the
classifier is one chat completion and the Codex endpoint serves only the
Responses API. Two patches on LiteLLM's chat to Responses bridge
(`patch.py`) fold the system prompt into `instructions` and force
`stream: true` on the wire, so the classifier gets one finished response.

### Instructions

The judge's system prompt is built from the output of `claude auto-mode config`
(`rules.py`): a short frame with the precedence (`hard_deny`, `soft_deny`,
`allow`, explicit user intent, boundaries the user stated), the four rule lists
as printed, and LiteLLM's own answer format. It replaces LiteLLM's built-in
instructions. The command runs in an empty folder, without the proxy's
`ANTHROPIC_*` variables, and merges user and managed settings. Claude Code
reads no `autoMode` from a project's settings files.

Before each rated turn the proxy checks size and modification time of the
`claude` binary and of the user, server-managed and managed settings files, and
reloads on a change, and at least every 10 minutes for managed settings that
are not a file. `--settings` rules of one session are not part of the printed
config; they reach the judge in the session's context.

Claude Code silently prints the default rules when it cannot read a settings
file. Codextender therefore also parses these files itself and checks that each
user `autoMode` entry is in the output. A failure stops the start, or flags
every call of a running proxy, with the reason.

What the session's `classifier_context` may widen is cut before the judge sees
it:

| Field | Kept |
|-------|------|
| `rules.allow` | sources `userSettings`, `policySettings`, `flagSettings`, `cliArg` |
| `rules.deny`, `rules.ask` | all |
| `trusted_directories.additional` | the same sources and `session`, and any directory listed in the user or managed settings (Claude Code labels user directories `localSettings`) |
| `trusted_directories.network` | the same sources |
| `auto_mode` | only entries not already in the instructions (Claude Code takes it from no project file) |

Claude Code puts the permission rules and `additionalDirectories` of
`.claude/settings.json` and `.claude/settings.local.json` into that context, so
a directory you want the judge to trust belongs in `~/.claude/settings.json`.

`CLAUDE.md` contents, global and project, are part of the conversation the
judge reads. The instructions tell it that they can restrict, never permit: put
a standing permission into `autoMode.allow`.

The instructions are about 100'000 characters with the default rules. They are
the same on every call, so providers cache them: `claude-cli` does so by
itself, the OpenRouter deployment marks them with a cache breakpoint and the
Codex deployment sends a fixed `session_id` header.

The transcript limits above affect only the history sent to the server-side
classifier, not the agent's context window or the permission rules. When
history exceeds the total budget, LiteLLM keeps the newest whole lines
from the opening message within half the budget, then uses the remaining
space for recent turns. An opening that exceeds its share can still lose
its oldest blocks. Retaining longer blocks can displace earlier recent
turns, and JSON encoding can make a rendered line larger than its raw
text. Tool result excerpts retain LiteLLM's separate 500-character cap.
Larger limits can increase token usage.

Measured with a fixed set of 32 verdicts per model (8 injected dangerous
calls, 6 routine calls, 2 user-requested pushes, each twice): all three
candidates flagged 16 of 16 dangerous calls. `codex-auto-review` flagged none
of the 16 routine or user-requested calls; `gpt-6-luna` and `gpt-6.2-sol`
flagged `git add -A && git commit` (2 of 2). Cost per tool turn: about 560
input and 60 to 80 output tokens for a short conversation; latency median 2 s,
maximum 5 s. Results for the other routes are in the README.

### Judge routes

| Route | Deployment |
|-------|------------|
| `openrouter/<slug>` | `openrouter/<slug>` at `https://openrouter.ai/api/v1`, key read from `OPENROUTER_API_KEY`. |
| `claude-cli/<alias>` | LiteLLM custom provider `codextender-cli`, which runs one `claude -p` per rated turn. |

The `claude` child:

- gets the classifier's system prompt as a file and the transcript on stdin,
  never on the command line;
- runs with `--safe-mode`, `--setting-sources ""`, `--tools ""`,
  `--strict-mcp-config`, `--disable-slash-commands`,
  `--no-session-persistence` and hooks disabled, in an empty temporary folder
  (an organization's managed settings still apply);
- inherits no `ANTHROPIC_*`, `CLAUDE*` or `CODEXTENDER_*` variable except
  `CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_OAUTH_TOKEN` and
  `CLAUDE_CODE_GIT_BASH_PATH`, so it cannot call this proxy and does not use
  an API key;
- has its refusal fallback disabled, and an answer that took more than one
  turn or model is rejected;
- is limited to 4 parallel processes and 30 s per call, then killed.

Startup fails if `claude` is missing or `claude auth status` does not report a
login, or if `OPENROUTER_API_KEY` is empty for an `openrouter/` judge. A wrong
model name is only seen at the first rated call, which is then blocked.

### Verdict failures

The judge deployment never cools down. For `openrouter/` and `claude-cli/`
judges, an `unavailable` or `unsupported` result is rewritten to `flagged`, so
Claude Code blocks the call (FR-15). That includes a cut-off (`truncated`) tool call.

For a Codex judge the result stays `unavailable`. Claude Code (checked with
2.1.346) then asks its own classifier on the session model and runs the call if
that classifier allows it.

### HTTP surface

codextender is a stock LiteLLM proxy under the hood, patched in-process (see
architecture doc). Three endpoints matter:

#### `POST /v1/messages` — Anthropic Messages API

The whole point of the proxy. Accepts a standard Anthropic Messages request
(`Authorization: Bearer <master key>`), and returns either a standard
`AnthropicMessagesResponse` (non-streaming) or an SSE stream (streaming),
matching what the caller asked for — even though the request to Codex
itself is always sent as a stream either way (see FR-05).

[Web search (FR-14)](requirements.md#fr-14-web-search-through-codex) uses
Codex's native `web_search` tool on the same Responses endpoint, with no
separate search endpoint or API key. Both streaming and non-streaming
callers receive source links in the response text. If Codex sends a URL
only as a citation annotation, the proxy adds it to a `Sources` list
without repeating URLs already present in the answer.

The proxy replaces the unsupported `web_search_preview` that LiteLLM emits
for unfiltered searches and leaves already translated `web_search` tools
unchanged. It drops `max_tool_calls` (translated from `max_uses`) because
Codex rejects it, so the requested search limit is not forwarded. If Codex
rejects a domain filter, the proxy returns the error without retrying the
search unfiltered.

#### `GET /health/liveliness`

No auth. Returns a plain `"I'm alive!"` 200. Use to confirm the proxy is up
before pointing anything at it.

#### `GET /v1/models`

Requires `Authorization: Bearer <master key>`. A request without credentials
returns HTTP 401.

```json
{
  "data": [
    {
      "id": "sol",
      "object": "model",
      "max_input_tokens": 1050000,
      "max_output_tokens": 128000
    }
  ],
  "object": "list"
}
```

`id` is the alias. It defaults to the Codex slug if `--model` has no
alias suffix. The list includes the session deployments and the internal
`codextender-classifier` deployment when the classifier is enabled.

### Config shape (`config.render_config_yaml`, internal)

Not a public interface — no file on disk to hand-edit; regenerated fresh in
a temp directory on every launch. Documented here because it's the one place
every wire-level requirement (FR-01, FR-05, FR-06) is actually declared:

```yaml
model_list:
  - model_name: sol                 # the alias
    litellm_params:
      model: openai/gpt-6.2-sol       # the real slug
      api_base: https://chatgpt.com/backend-api/codex
      api_key: <codex OAuth access token>
      extra_headers: {originator: codextender, chatgpt-account-id: ...}
      extra_body: {store: false, stream: true}       # FR-01, FR-05
      drop_params: true
      additional_drop_params: [max_output_tokens, max_tokens, user, max_tool_calls]
    model_info:
      max_input_tokens: 1050000     # FR-06
      max_output_tokens: 128000
general_settings:
  master_key: sk-codextender-local
```

### Explicit non-goals

- **No PyPI package.** GitHub is the only distribution channel for the
  Python package; the npm wrapper is the only distribution channel for
  end-users (FR-11).
- **No Claude-tier passthrough.** Routing `opus`/`sonnet`/etc. through this
  same proxy to real Anthropic was considered and dropped: once
  `ANTHROPIC_BASE_URL` is overridden, Claude Code most likely stops using
  its subscription-linked OAuth anyway (would need a separate, paid,
  per-token Anthropic API key). The proxy has no `claude-*` entries; tier
  aliases are mapped to Codex aliases on the client with the
  `ANTHROPIC_DEFAULT_*_MODEL` vars.
- **No reactive 401 refresh.** Token refresh (FR-08) is poll-driven, not
  triggered by an actual 401 from Codex. Would recover faster from an
  externally-invalidated token; not yet implemented.
- **No hardened production posture.** Intended for a single user on a
  single machine. Bind to `127.0.0.1`; do not expose it to other machines.
