# Permission hook: policy, log and limits

## What the hook is

The permission hook (`python -m codextender.hook`) decides every Bash and
PowerShell tool call of a Codextender session in `dontAsk` mode, and guards
Read, Edit and Write on a few files. It is a **control and a guardrail, not
protection**. It catches model mistakes and unwanted actions and logs them for
review. It does not stop code that sets out to run its own code: tests
(`uv run pytest`, `conftest.py`), a `Makefile`, `package.json` scripts and a
git pre-commit hook all run agent-written code as the user, unsandboxed. Real
protection needs isolation (a sandbox, WSL2 with a sandbox, a container); that
is a separate track.

How it decides: an **allow list of exact command forms**. A form that is not on
the list is **unknown**: denied and logged. A short list of known-bad forms is
**denied with a reason** (merge, force push, push to `main`, recursive delete,
publish, secret files). A command is allowed only if every part of it is.

## The log

Every denied and every unknown call is appended to one fixed file,
`~/.codextender/hook-log.jsonl`, one JSON line each: time, verdict (`deny`,
`unknown` or `error`), tool, directory, command, reasons. The command is logged
as sent, so a command that contains a secret is logged with it.

Weekly review:

```
codextender --hook-summary          # last 7 days
python -m codextender.hook --summary --days 30
```

It prints the counts, the unknown forms grouped by first words and reason (the
ones to review: add a form to the engine or policy, or leave them denied), the
denied forms grouped the same way, and the last five entries.

## Project policy (optional)

A JSON file, `.codextender/policy.json`, relative to the **session directory**:
the environment variable `CLAUDE_PROJECT_DIR` Claude Code sets for hooks (it
does not move with `cd`; the hook input field `cwd` does and is only the
starting point for relative paths). The path is the `--policy` argument of the hook
command in the shipped settings. A missing file means the default policy. A
file that does not parse, has an unknown key or a wrong type is an error: the
hook denies every command and says why.

```json
{
  "version": 1,
  "script_roots": ["${ENV:SHIPWRIGHT_PLUGIN_ROOT}/.."],
  "worktree_scripts": ["${ENV:SHIPWRIGHT_MAIN_CHECKOUT}/scripts/f0.py"],
  "root_variables": ["SHIPWRIGHT_PLUGIN_ROOT"],
  "assignments": ["s"],
  "env_names": ["SHIPWRIGHT_RUN_ID", "PYTHONUTF8"]
}
```

| Key | Meaning |
|---|---|
| `script_roots` | Trusted directories **outside the worktree** (installed plugin cache, main checkout). `uv run <script>`, `python <script>` and `bash <script>` may run a script below one. Prefix match on path segments, `..` resolved first, no wildcards. A root inside the session directory is an error. A script inside the session directory (the worktree) is never allowed through a root, even if the root contains it. Default: none. |
| `worktree_scripts` | Exact files that may run although they lie inside the session directory (for example F0). An entry is enough on its own, it needs no root. No wildcards. |
| `root_variables` | Names of **environment** variables allowed as the first part of a script path (`"${NAME}/x.py"`, `"$env:NAME\x.py"`). The value is read from the hook's environment and must lie below a root. A local variable is never trusted as a path prefix: write literal paths. |
| `assignments` | Local variable names a command may assign, to a constant only. |
| `env_names` | Exact environment variable names a command may set (`$env:NAME = 'const'`, `NAME=const cmd`), constant values only. No wildcards. |

Placeholders (only in `script_roots` and `worktree_scripts`): `${CWD}`, `${HOME}`
and `${ENV:NAME}` (value of an environment variable of the hook process; an
entry whose variable is unset is dropped).

An assignment is allowed when its name is listed and its value is a constant
string or number. Variable references, commands, parentheses, `$( )`,
arithmetic and method calls are unknown.

The roots are a mistake guard: they keep the model from running scripts it just
wrote in the worktree. They are not a boundary, see the first section. No hash
pinning.

A policy only adds roots and names. It cannot allow a default deny.

## Default policy

Denied with a reason (a policy cannot change this): `gh pr merge` and any
`--admin`; force pushes (`--force`, `-f`, `--force-with-lease`, `+refspec`, also
abbreviated), `--all`, `--mirror`, `--tags`, `--delete`, pushes to `main`,
`master`, `refs/*` or a version tag, and a bare push from a checkout on `main`
or `master`; recursive deletes; `gh repo delete`, `gh release`, `gh workflow
run`, `npm publish`, `twine upload`, `uv publish` and similar; `git reset
--hard`, `git clean`, forced `branch`/`checkout`/`switch`/`worktree`, `git -c`,
`commit --no-verify`; secret files and secret-looking variables; `printenv`;
`gh auth status --show-token`; every write to `.codextender/`,
`.claude/settings*.json` and `.git/hooks`.

Allowed: read-only commands and read-only git, add/commit, switch and
worktree add, pushes to other branches, `gh pr` view/checks/list/create/edit,
GET `gh api`, `uv run pytest` and similar tools, `uvx ruff`, `npm run
test|build|lint`, `npx vitest|tsc|playwright`, file commands inside the
session directory, `find` with a short list of predicates, `curl` to
localhost. Not allowed by default (unknown): `sed`, `sort`, `awk`, `xargs`, `grep -r`
(it reads `.env`; use `rg`, or add `--exclude=.env*`), `cp -t`,
inline interpreters (`python -c`, `bash -c`), `npm install <pkg>`, `uv run
--with`, `make -f`, scripts outside a trusted root.

Flags inside an allowed form are checked against a short list of known-bad
options (those that run a program or write a file, such as `--output`,
`--upload-pack`, `--exec`), also when abbreviated. They are not an exhaustive
allow list yet.

## Scope

In scope: `;`, `&&`, `||`, `|`, newlines, redirections, `$( )` and backtick
substitutions (inner commands must be allowed; `$(cat <<'EOF' ... EOF)` is a
literal), PowerShell parentheses and subexpressions, variable assignments,
`cd` / `Set-Location` inside one command (later relative paths and `git push`
use the new directory; an untracked `cd` makes dependent commands unknown).
Always unknown: Bash `if`/`for`/`while`/`case`/functions, PowerShell control
flow, `trap` and scriptblocks, `Invoke-Expression`, `-c` and
`-EncodedCommand` interpreters, background `&`. What a permitted script does
internally is not inspected.

## Test interface

```
python -m codextender.hook --check --shell powershell --cwd . --policy .codextender/policy.json --command "git status"
python -m codextender.hook --check-file cases.json --policy .codextender/policy.json
```

`--check` prints `{"decision": "allow|deny|unknown", "reasons": [...]}`; exit
0 for allow, 2 otherwise. `--check-file` takes
`[{"shell": "bash|powershell", "command": "...", "expect": "allow|deny"}]`
(`unknown` counts as `deny`), prints each mismatch, exit 1 if any.
Python: `codextender.hook.evaluate(command, shell, cwd, policy) -> Decision`.
