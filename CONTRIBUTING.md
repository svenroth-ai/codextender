# Contributing to codextender

Thanks for your interest. codextender is a small project; contributions
are welcome, but please keep them focused.

## Before you start

- Typos and docs fixes: open a PR directly.
- Bug fixes: open an issue first, or link an existing one.
- New features or new LiteLLM patches: open an issue first to agree on the
  approach.
- Security problems: do not open an issue, see [SECURITY.md](SECURITY.md).

Please follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## Setup

```bash
git clone https://github.com/svenroth-ai/codextender.git
cd codextender
pip install -e '.[dev]'
codextender --port 4000
```

Requires Python 3.11+ and a working Codex CLI login (`~/.codex/auth.json`).

## Verifying a change

Run `pytest -q` and `uvx ruff check .`. The tests cover request translation,
configuration and response handling without live Codex credentials. For
behavior changes, also start a separate proxy on a free port, send a real
request, and verify the response. Use Claude Code
itself if the change affects how the client invokes a tool. If you touch a
`*.ps1` script, check it against the Startup-folder constraint in
[docs/architecture.md](docs/architecture.md).

## Rules that matter

- **LiteLLM stays pinned** to an exact version in `pyproject.toml`. A
  version bump is its own change and must re-verify every patch in
  `src/codextender/patch.py`.
- **New patches** call LiteLLM's real code unmodified, then correct one
  thing at a public method boundary. No forking of LiteLLM internals.
- **Docs are part of the change.** If behavior, defaults, endpoints or
  install steps change, update `docs/` and the README in the same PR.
  Docs describe current behavior, not history.
- **Style:** English in code and docs, no em dashes, Swiss number notation
  (1'050'000 for thousands, a period for decimals).

## Commits and PRs

- Use [Conventional Commits](https://www.conventionalcommits.org/)
  (`feat:`, `fix:`, `docs:`, `chore:`).
- One logical change per PR. Describe what you ran to verify it and what
  the response looked like.

## CI and PR review

Every PR runs lint, automated tests and a patch smoke test (Ubuntu and Windows), a
dependency audit, Semgrep, Gitleaks and CodeQL. All of them, plus the
`PR Review` status, must pass before a PR can merge into `master`.

`PR Review` is set by a workflow: Dependabot PRs are reviewed by a model
(`.github/scripts/pr_review.py`), PRs from the maintainer pass without a
model review, and PRs from anyone else are held for a manual review.
Dependabot patch and minor updates merge on their own once all checks are
green; major updates wait for the maintainer.

## Releases

1. Bump the version in `pyproject.toml`, `npm/package.json` and
   `src/codextender/__init__.py`, and add a section to `CHANGELOG.md`.
2. Merge that change, then push a tag `vX.Y.Z` that matches the version.
3. The tag runs `publish-npm.yml`, which publishes the npm wrapper with
   Trusted Publishing. It refuses a tag that does not match
   `npm/package.json`, a prerelease, or an already published version.

The npm version identifies the wrapper, not a pinned Python revision. The
wrapper checks GitHub's default branch on launch. With an existing install,
`--no-upgrade` skips the check and a failed update leaves that install in
use. A merge can make Python changes available without an npm publish.
If you cut a release tag, keep all three version fields in sync.
