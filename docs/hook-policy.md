# Permission hook: project policy format

Status: draft v1. The project policy is inactive: the shipped settings pass no `--policy` argument until the trust model below is agreed.

The permission hook (`python -m codextender.hook`) decides every Bash and
PowerShell tool call of a Codextender session in `dontAsk` mode. A fixed
default policy is built in. A project can widen it with one JSON file.

## Location

`.codextender/policy.json`, relative to the session's working directory
(hook input field `cwd`). The path is the `--policy` argument of the hook
command in the shipped settings file. A missing file means the default
policy only. A file that does not parse, has an unknown key, or has a wrong
type is an error: the hook denies every command and says why.

## Keys (all optional, `version` required)

```json
{
  "version": 1,
  "script_roots": ["${ENV:SHIPWRIGHT_PLUGIN_ROOT}/.."],
  "root_variables": ["SHIPWRIGHT_PLUGIN_ROOT"],
  "assignments": ["s"],
  "env_names": ["SHIPWRIGHT_RUN_ID", "PYTHONUTF8"]
}
```

| Key | Meaning |
|---|---|
| `script_roots` | Directories below which `uv run <script>`, `python <script>` and `bash <script>` may run a script. Prefix match on path segments, case-insensitive on Windows, `..` resolved before matching. No globs. Default: none. |
| `root_variables` | Names of **environment** variables allowed as the first part of a script path (`"${NAME}/x.py"`, `"$env:NAME\x.py"`). The real value is read from the hook's environment and must lie below a root. A local variable is never trusted as a path prefix: write literal paths. |
| `assignments` | Local variable names a command may assign, to a constant only. |
| `env_names` | Exact environment variable names a command may set (`$env:NAME = 'const'`, `NAME=const cmd`), constant values only. No wildcards. |

Placeholders (only in `script_roots`): `${CWD}`, `${HOME}`, and `${ENV:NAME}`
(value of an environment variable of the hook process; a root whose variable
is unset is dropped).

## Assignment grammar

An assignment is allowed when its name is listed and its value is a constant
string or number. Everything else is unknown: variable references, commands,
parentheses, `$( )`, arithmetic, method calls.

## Trust model (open)

The default denies are checked on the command line only. A permitted script
may do anything itself (for example call `gh pr merge --auto`); the hook does
not inspect that. A script root is therefore trusted code. A root inside the
working tree is writable by the agent, so a session could edit a script and
then run it. Until a model for this is agreed, the policy stays inactive.
Candidates: roots only outside the working tree (the plugin cache), or roots
pinned by a content hash.

## What a policy cannot do

A policy only adds roots and names. It cannot allow a default deny: merge,
force or `+` pushes, pushes to `main`, `master` or `refs/*`, recursive
delete, `gh repo delete`, publish commands, secret paths, and any write to
the policy file or to `.claude/settings*.json`.

## Decisions

Per sub-command: allow, deny with a reason, or unknown. Unknown is denied and
appended to the log (`~/.codextender/hook-unknown.log`, override with
`CODEXTENDER_HOOK_LOG`), one JSON line per call, for the weekly review.
A command is allowed only if every sub-command is allowed.

## Scope

In scope: `;`, `&&`, `||`, `|`, newlines, redirections, `$( )` and backtick
substitutions (inner commands must be allowed; `$(cat <<'EOF' ... EOF)` is a
literal), PowerShell parentheses and subexpressions, variable assignments.
Out of scope, always unknown: Bash `if`/`for`/`while`/`case`/functions,
PowerShell control flow and scriptblocks, `Invoke-Expression`, `-c` and
`-EncodedCommand` interpreters, background `&`. What a permitted script does
internally (its own subprocesses) is not inspected.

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
