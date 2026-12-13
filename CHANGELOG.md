# Changelog

All notable changes are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project
uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- The auto-mode judge follows your `autoMode` rules. Its instructions are built
  from `claude auto-mode config` (`hard_deny`, `soft_deny`, `allow`,
  `environment`) and replace LiteLLM's built-in ones. If the rules cannot be
  read, codextender does not start, and a running proxy blocks every rated call.

### Fixed

- Allow rules and additional directories from a repository's settings files no
  longer reach the judge. Trusted directories belong in
  `~/.claude/settings.json`.

## [0.10.0] - 2026-12-12

### Added

- The auto-mode judge can run outside Codex: `--classifier-model` also accepts
  `openrouter/<slug>` and `claude-cli/<model alias>`, and the same value can be
  set in `CODEXTENDER_CLASSIFIER_MODEL`. With these two routes a call without a
  verdict is blocked.

### Fixed

- Non-streamed responses keep the classifier's verdicts.
- A failing classifier deployment no longer cools down.

## [0.9.2] - 2026-12-11

### Fixed

- The server-side auto-mode classifier retains more of the session's opening
  instructions and recent conversation. Its transcript defaults to 25'000
  characters per text block and 100'000 overall. Both limits are configurable
  via the CLI. Historical tool results still use 500-character excerpts.
- The proxy stays in one process even if `NUM_WORKERS` is set, so requests
  cannot be handled by a worker without the compatibility patches.

## [0.9.1] - 2026-12-11

### Fixed

- WebSearch uses Codex's native search tool and returns source links even
  when Codex supplies them only as citation annotations. If Codex rejects a
  domain filter, the proxy returns the error without retrying unfiltered.
  The `max_uses` limit is not forwarded because Codex rejects it.

### Security

- The proxy listens only on `127.0.0.1`, even if `HOST` is set to a different
  address. The port remains configurable. Restart an existing proxy to
  apply the change.

## [0.9.0] - 2026-12-11

### Fixed

- A request with `stop_sequences` failed with HTTP 404 and put the deployment
  into cooldown: LiteLLM sends such a request to chat completions, which the
  Codex endpoint does not serve. Claude Code's own client-side auto mode
  classifier sends `stop_sequences`, so every session started with
  `CLAUDE_CODE_AUTO_MODE_SERVER=0` could not judge any command. The request now
  stays on the Responses API.

### Removed

- The permission hook engine (`python -m codextender.hook`), the bundled
  `claude-settings.json`, `--print-settings-path` (released in 0.7.0) and
  `--hook-summary`. Codextender ships no Claude Code settings; sessions use
  the user's own settings, which Claude Code passes to the proxy's classifier.

## [0.8.0] - 2026-12-11

### Added

- Server-side auto mode classifier: `--classifier-model <slug>` (default
  `codex-auto-review`, `off` disables) sets LiteLLM's
  `safeguards_classifier_model`, so Claude Code's auto mode works behind the
  proxy without its own classifier.

### Changed

- LiteLLM pin 1.106.6 to 1.113.1. The system role patch forwards all
  arguments, because newer releases add parameters to `translate_request`.

## [0.7.0] - 2026-12-10

### Added

- A permission hook (`python -m codextender.hook`) for sessions in `dontAsk`
  mode. It is a control and a guardrail, not protection. It parses each Bash and
  PowerShell command (PowerShell with its own parser) and decides by an allow
  list of exact forms; anything else is denied and logged. Merge, force and
  `main` pushes, recursive deletes, publish commands and secret files are
  denied with a reason. Every deny and unknown call goes to
  `~/.codextender/hook-log.jsonl`; `codextender --hook-summary` prints the
  review. An optional project policy (`.codextender/policy.json`) adds trusted
  script directories outside the worktree. `--check` and `--check-file` test
  commands without a session. See `docs/hook-policy.md`.

### Changed

- `claude-settings.json` is now a template: the allow list shrinks to a small
  fixed set, all `ask` rules are gone (they beat a hook allow), and the hook
  is registered. `--print-settings-path` renders it to
  `~/.codextender/claude-settings.json` and prints that path. Launch with
  `--permission-mode dontAsk`.

## [0.6.0] - 2026-12-10

### Added

- A Claude Code settings file, `claude-settings.json`, so a session can run
  with few permission prompts without auto mode. Auto mode needs Claude
  Code's own classifier, which cannot run behind the proxy. The file sets
  `acceptEdits`, an allow list for the usual git, `gh pr`, test and build
  commands, and ask rules for force-pushes, pushes to `main`, admin merges,
  hard resets and recursive deletes. Every rule is a `Bash` and, where case
  does not change its meaning, a `PowerShell` rule.
- `codextender --print-settings-path` prints the file's path. Launch with
  `claude --settings "$(codextender --print-settings-path)"`, and add
  `--permission-mode dontAsk` for unattended runs (what would ask is denied).
- A test table that maps commands to allow, ask or none, per shell.

## [0.5.0] - 2026-12-02

### Added

- A stable cache key per conversation. Codex only reuses a cached prompt
  prefix when the request carries a `session_id` header; the body field
  `prompt_cache_key` alone does nothing. codextender now sends one hashed
  key as both, derived from Claude Code's session id and system prompt, so
  each agent type gets its own key and the session id never leaves the
  machine in plain text. In a live test with a 23'000-token prefix, 5 of 5
  follow-up requests were served from cache (22'912 tokens each) with the
  key, and 0 of 6 without it.
- A pytest suite for the key derivation (`pip install -e ".[dev]"`).

## [0.4.0] - 2026-11-24

### Changed

- The default model is `gpt-6.2-sol`. Pass `--model gpt-6.1-sol:sol` to keep
  using the previous one.
- The README and installer examples use `gpt-6.2-astra`.

## [0.3.0] - 2026-10-29

### Changed

- LiteLLM is updated from 1.102.0 to 1.106.6, which fixes CVE-2026-114612.
  LiteLLM moved the Anthropic Responses adapters to a new module path; the
  patches follow it. Behavior is unchanged, checked against the real Codex
  endpoint with `gpt-6.1-sol` and `gpt-6.1-terra`.
- The README links to the contributing guide, the security policy and the
  changelog.

### Security

- The dependency audit ignores 13 `filelock` advisories that cannot be fixed
  while LiteLLM caps `filelock` below 4.0. The list is removed once LiteLLM
  lifts the cap.

## [0.2.0] - 2026-10-08

### Added

- Claude tier aliases (`opus`, `sonnet`, `haiku`) are mapped to Codex
  models on the client side, so each tier can use a different model.
- A clear error that names the environment variable to set when a request
  uses an unknown model.
- CI: lint, a smoke test that checks the LiteLLM patches still apply
  (Ubuntu and Windows), dependency audit, Semgrep, Gitleaks and CodeQL.
- Dependabot version updates, a model-based review of Dependabot PRs, and
  auto-merge for Dependabot patch and minor updates once all checks pass.
- `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, issue and PR
  templates.

### Changed

- The default model is `gpt-6.1-sol`.

### Fixed

- A header line Claude Code changes on every request no longer breaks
  Codex's prompt cache.

## [0.1.0] - 2026-09-28

First release.

### Added

- Local Anthropic-compatible proxy on top of LiteLLM that sends Claude
  Code's requests to the Codex backend using the OAuth credentials of the
  local Codex CLI.
- Several Codex models behind one proxy.
- Background OAuth token refresh, including after resume from suspend.
- Support for Claude Code's non-streaming auto-mode classifier request.
- Real 1'050'000-token context window reported to Claude Code.
- Windows autostart (Startup folder) and manual restart scripts.
- `@svenroth-ai/codextender` npm wrapper.

### Fixed

- System and developer role items are folded into `instructions`.
- UTF-8 output is forced to avoid a crash on Windows consoles.
