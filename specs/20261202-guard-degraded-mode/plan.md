---
spec: 20261202
status: approved
approved: 2026-12-02
---

# Plan: Guard prerequisites and degraded mode (WF-002)

## Architecture

### What exists (read at `8b1d806`)

- `pre-bash-guard.sh:2-4` and `pre-file-guard.sh:27-30` read the payload with `jq`. An empty
  result means "nothing to check", so the hook exits 0. That covers both a missing `jq` and a
  payload `jq` cannot parse; both measured as exit 0 on a recursive delete of `~/` and a read of
  `.env` (spec, Problem).
- `post-spec-guard.sh:25-27` exits 0 without `jq`. `:209` and `:222` let `status: done` through
  as "not verified (advisory)" without forge-state or without pyyaml/uv.
- `session-start.sh:16-27` prints the B-03 warning; `commands/doctor.md:44,49` reports jq and
  pyyaml/uv as FAIL. Neither changes what the guards do.
- The Codex runner `adapters/codex/hooks/run-hook.sh:39-41` exits 0 without `jq` **before** it
  calls any guard: a second fail-open point. It ships the guard scripts unchanged
  (`adapters/codex/generate.py:383-393`, `HOOK_SCRIPTS` at `:70`).
- The OpenCode adapter ports the guards to JavaScript (`adapters/opencode/plugin/wellforge.js`,
  objects, no JSON parsing in shell) and Copilot uses lefthook: neither depends on `jq`. Out of
  scope, recorded in the README tables only.

### Claude Code facts the design rests on (hooks reference, code.claude.com/docs/en/hooks)

- PreToolUse stdin carries `permission_mode`, one of `default`, `plan`, `acceptEdits`, `auto`,
  `dontAsk`, `bypassPermissions`.
- PreToolUse may print `{"hookSpecificOutput":{"hookEventName":"PreToolUse",
  "permissionDecision":"ask"|"deny"|"allow","permissionDecisionReason":"…"}}` on exit 0; `ask`
  shows the reason to the user in the permission prompt. Exit 2 blocks, stderr is the reason.
- In a `-p` run, a prompt nobody can answer is denied and Claude reads the reason. So even an
  undetected unattended session never gets an "ask" approved: this is the safety net under
  the detection rule.
- A SessionStart hook cannot stop a session (exit 2 is shown, the session proceeds). An
  unattended launch can therefore only be refused **before** Claude starts: by a preflight the
  launcher runs. The SessionStart hook reports.

### The shape

1. **`wellforge-plugin/hooks/scripts/lib/guard-input.sh`** (new, sourced, POSIX-ish bash like
   the hooks). One place for reading the payload and deciding degraded behaviour:
   - `wf_parse <payload>`: picks the parser. `jq` first; else `python3 -I` with the standard
     `json` module. Sets `WF_PARSER=jq|python|none` and `WF_PAYLOAD_OK=1|0` (0 = not valid JSON
     or not an object).
   - `wf_get <field-path>`: prints one string field (`tool_input.command`, `tool_name`,
     `tool_input.file_path`, `tool_input.notebook_path`, `tool_input.path`, `permission_mode`)
     through the chosen parser, empty when absent. Field paths are a fixed list: no user text
     reaches a jq filter or a python expression.
   - `wf_unattended`: true when `WELLFORGE_UNATTENDED=1`, or `CI=true`, or the parsed
     `permission_mode` is `dontAsk` or `bypassPermissions`. `auto`, `default`, `plan` and
     `acceptEdits` keep a human who can be asked. Without a parser, `permission_mode` is
     unreadable and only the two environment signals count; the `-p` behaviour above covers the
     rest.
   - `wf_degraded <hook> <what is missing> <fix>`: the one degraded-mode exit.
     - `WELLFORGE_ALLOW_DEGRADED=1` → one stderr line naming the override, exit 0 (today's
       behaviour, made loud).
     - unattended → stderr message, **exit 2** (deny).
     - interactive → stdout `permissionDecision: "ask"` JSON with the reason, exit 0.
     - Codex (`WELLFORGE_HOST=codex`, exported by the runner): **exit 2** in both modes, because
       the Codex payload contract is only verified for "exit 2 + stderr blocks"
       (`run-hook.sh:9`), not for an ask decision.
   The JSON for "ask" is printed with `printf` and a fixed escaper for the reason, so it works on
   exactly the machine that has no `jq`.

2. **`pre-bash-guard.sh` and `pre-file-guard.sh`** source the library instead of calling `jq`
   directly:
   - parser available, payload valid, field present → the existing rules, unchanged;
   - parser available, payload valid, the tool's required field absent, empty or not a string
     (`command` for Bash; `file_path` for Read, Write, Edit, MultiEdit; `notebook_path` for
     NotebookEdit) → `wf_degraded` with "the hook payload could not be read", because "could not
     look" must not fold into "nothing here" (ADR 20261202). Grep's `path` is optional, so a Grep
     call without one, and a tool the guard does not cover, stay exit 0. *(Amended 2026-12-03:
     this line said "field absent → exit 0", which contradicted AC-1.2 and the plan's own test
     row; the eval caught it.)*
   - no parser, or payload invalid → `wf_degraded`.
   The `jq` filter-scrubbing logic (`pre-bash-guard.sh:45-61`) operates on the command text and
   is unaffected.

3. **`post-spec-guard.sh`** reads `file_path` through the library. When it cannot read the
   payload, or when the done gate cannot run (`:209`, `:222`), it stays advisory interactively,
   as today, and **refuses with exit 2 when unattended** (AC-2.3). The lifecycle rules
   themselves do not change. `post-test-silencer-guard.sh` and `subagent-decisions-guard.sh`
   stay advisory in every mode (user decision 2026-12-02); the preflight lists them.

4. **`wellforge-plugin/scripts/guard-preflight.sh`** (new):
   `guard-preflight.sh [--unattended] [--quiet]`. It checks:
   - the JSON parser (`jq`, else `python3`);
   - pyyaml or `uv`, in a WellForge project (`specs/` or `.forge/`);
   - the hook scripts are present and executable.
   It prints one line per check (`OK`/`WARN`/`FAIL` + fix) and a verdict. Exit codes:
   - 0: every security prerequisite met, or interactive (report only);
   - 1: unattended (flag or the env signals) and a security prerequisite is missing;
   - 1 is turned into 0 with a printed warning by `WELLFORGE_ALLOW_DEGRADED=1`.
   A launcher runs it before `claude -p`. CI templates are untouched in this feature: no
   generated project launches an agent today.

5. **`session-start.sh`** calls the preflight in report mode and prints its findings in place of
   the current hand-built notice. It keeps the B-03 rule (said in every repository for the parser,
   in WellForge projects for pyyaml/uv) and adds what happens now: guarded calls ask, and in
   unattended mode they are denied. The text that tells the model to warn the user stays.

6. **Codex runner** (`adapters/codex/hooks/run-hook.sh`, the source, not the generated package):
   without `jq` it no longer skips everything. It exports `WELLFORGE_HOST=codex` and passes the
   payload to `pre-bash-guard` (whose library falls back to python or denies). The `apply_patch`
   path split needs `jq` or python to read the patch, so without either it denies the patch
   instead of skipping it. Other hooks keep skipping. `generate.py` ships `lib/` with the scripts
   (`ship_hook_scripts`), and the package is regenerated by the generator, never by hand.

7. **`/wellforge:doctor`** runs the preflight twice: in report mode for its table, and with
   `--unattended` to print the verdict "an unattended launch on this machine would be
   allowed/refused, because …" (AC-3.2).

Rejected:
- **Block every guarded call when degraded, interactive too.** A missing `jq` would make the
  plugin unusable until fixed, and people turn off hooks that stop all work. Rejected for
  "ask": the user stays in control of each call and sees why.
- **Keep allowing interactively (the B-03 state).** That is the silent allow the task removes.
- **Vendor `jq`, or parse JSON in shell.** A binary per platform in the plugin, or a shell
  parser that would itself be the new fail-open point. `python3` is already a hard dependency
  of the plugin's scripts.
- **Refuse the launch from SessionStart.** Not possible: SessionStart cannot block.
- **Treat `auto` as unattended.** `auto` sessions are watched (this feature was planned in one);
  an "ask" there reaches the person.

Recorded as an ADR (production tier): `docs/adr/20261202-guard-degraded-mode.md`.

## Data model

None. No schema, no migration. One new environment contract (below) and one new file under
`hooks/scripts/lib/`.

## API contracts

**Hook stdin** (unchanged): Claude Code PreToolUse JSON; fields read: `tool_name`,
`tool_input.command|file_path|notebook_path|path`, `permission_mode`.

**Degraded, interactive** — stdout, exit 0:
```json
{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"ask",
 "permissionDecisionReason":"WellForge pre-bash-guard cannot check this call: no JSON parser (jq or python3). Approve only if you know it is safe. Fix: brew install jq, then restart the session."}}
```
For an unreadable payload the reason says "the hook payload could not be read" instead.

**Degraded, unattended** — stderr, exit 2:
```
BLOCKED (degraded, unattended): WellForge pre-file-guard cannot check this call: no JSON parser (jq or python3). An unattended session refuses what it cannot check. Fix: brew install jq, then restart. Override (unsafe): WELLFORGE_ALLOW_DEGRADED=1.
```

**Override** — stderr, exit 0:
`WARNING: WELLFORGE_ALLOW_DEGRADED=1 — pre-bash-guard did not check this call (no JSON parser).`

**Environment**:

| Variable | Meaning |
|---|---|
| `WELLFORGE_UNATTENDED=1` | this session has no human; degraded guards deny |
| `CI=true` | same (set by GitHub Actions and most CI) |
| `WELLFORGE_ALLOW_DEGRADED=1` | operator accepts unchecked calls; every one is announced |
| `WELLFORGE_HOST=codex` | set by the Codex runner; degraded guards deny (no ask contract) |

**Preflight** — `guard-preflight.sh [--unattended] [--quiet]`, output:
```
WellForge guard preflight (unattended)
  FAIL  JSON parser    neither jq nor python3 — guards cannot read their input   fix: brew install jq
  OK    pyyaml / uv    uv 0.9.4
  OK    hook scripts   10/10 executable
  advisory: post-test-silencer-guard, subagent-decisions-guard stay advisory without jq
verdict: REFUSE — an unattended session would run with degraded security
```
Exit 0 / 1 as above.

## Test strategy

Every hook test drives the **real** script (the existing convention, `tests/pre-bash-guard.test.sh:4-6`).
A missing tool is simulated with a PATH of symlinks to the tools that remain, as measured in the
spec. Payload cases are built with `printf`, not with `jq`.

| AC | Test | Level |
|---|---|---|
| AC-1.1 | no jq, no python3, interactive: Bash and each file tool → exit 0 + `permissionDecision: ask`, reason names the missing parser and the fix | integration (hook) |
| AC-1.2 | jq present, invalid JSON / non-object / missing `tool_input` / the covered tool's required field missing, empty or non-string → ask with "payload could not be read" (exit 2 unattended); Grep without `path` and uncovered tools → exit 0 *(amended 2026-12-03)* | integration |
| AC-1.3 | no jq, python3 present: the full existing BLOCK/ALLOW matrices re-run through the python parser (same results) | integration |
| AC-1.4 | session-start with no parser: warning names ask-per-call, unattended deny and the recovery | integration |
| AC-2.1 | `wf_unattended` with each signal on/off (`WELLFORGE_UNATTENDED`, `CI`, each `permission_mode` value, no parser) | unit (sourced lib) |
| AC-2.2 | unattended (each signal) + no parser / invalid payload → exit 2, stderr names prerequisite and recovery; never ask JSON | integration |
| AC-2.3 | unattended, WellForge fixture, no pyyaml and no uv, edit sets `status: done` → exit 2; interactive → advisory as today | integration |
| AC-2.4 | preflight: clean machine exit 0; unattended + missing parser exit 1 with FAIL line; interactive report exit 0; `--quiet` | integration (script) |
| AC-2.5 | existing matrices for pre-bash, pre-file, post-spec guards run unattended with all tools → identical results | integration |
| AC-2.6 *(added 2026-12-03)* | each guard with one base tool it runs removed from a PATH that keeps jq: ask interactive, exit 2 unattended/Codex; preflight FAIL line (guard-degraded, guard-lib, post-spec-guard, guard-preflight, codex-hooks) | integration |
| AC-3.1 | every degraded message (ask, deny, override, warning, preflight) contains the prerequisite, the install command and "restart" — asserted in each case above | integration |
| AC-3.2 | doctor: `check-docs.py` rule that doctor.md runs the preflight with `--unattended` and documents the verdict line | static (drift check) |
| AC-3.3 | override: unattended + no parser + `WELLFORGE_ALLOW_DEGRADED=1` → exit 0 and the warning line; without it → exit 2 | integration |
| AC-3.4 | `check-docs.py` rule: SECURITY.md, FEATURES.md, doctor.md and PLUGIN-MIGRATIONS name the detection rule, the override and the recovery | static |
| AC-3.5 *(added 2026-12-03)* | session-start with a project `.claude/settings.json` env setting each listed key → notice; look-alike keys (HOMEPAGE, MY_ENV) → none (session-start suite) | integration |
| AC-4.1 | the cases above, plus recovery: the same call with `jq` back on PATH decided by the normal rules | integration |
| AC-4.2 | unattended detection, preflight and post-spec cases above | unit + integration |
| AC-4.3 | `mise run check -- --quick`; `scripts/tests/codex-hooks.test.py` extended: no jq → `pre-bash-guard` still blocks via python, no parser → deny; codex-plugin package regenerated and its drift test green | integration (adapter) |

New suite: `hooks/scripts/tests/guard-degraded.test.sh` (matrix across both guards × parser ×
mode × payload), wired into `check-all.sh` and the CI job that runs the guard matrices
(`ci.yml:1279-1280`).

## Risks

| Risk | Mitigation / early check |
|---|---|
| python3 parsing adds latency to every Bash/file call on machines without `jq` | only on that path; measure in T1 (target < 100 ms per call), report it |
| "ask" JSON is not honoured by a Claude Code version | T1 checks it in a live interactive session before the rest is built; if not, fall back to exit 2 interactively too (spec amendment) |
| `CI=true` set on a developer's laptop | then degraded means deny, the safe side; documented, and the override exists |
| Codex host has no verified ask contract | Codex denies in degraded mode (stated above); the Codex README table says so |
| The lib becomes the single point of failure (missing file = guard error) | a guard that cannot source the lib treats it as degraded (deny unattended / ask interactive), tested |
| A field path reaches jq/python as code | field paths are a fixed allow-list in the lib; payload text is only ever data (stdin) |
| Existing test matrices depend on `jq` to build payloads | the new suite builds payloads with printf; the old ones keep `jq` on their own PATH |

## Security

**YES.** This feature changes the enforcement behaviour of the security guards (dangerous
commands, secret files) and the lifecycle guard, adds an override that disables checking, and
introduces environment-driven trust decisions. An owasp-reviewer pass runs in parallel with QE,
focused on: the override cannot be set by the model through the payload; parsing never
evaluates payload text; every degraded path denies or asks, never allows silently.

## ADR candidates

- Degraded guards ask interactively and deny unattended, with a python3 fallback parser and an
  explicit override — over blocking everything, allowing with a warning, vendoring `jq` or
  refusing from SessionStart. → `docs/adr/20261202-guard-degraded-mode.md`
