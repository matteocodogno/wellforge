# Decisions — Guard follow-ups after WF-002

Choices the agents made that the spec and tasks did not dictate. Disagree with one?
It is drift: amend the spec and re-sync tasks — do not quietly edit the code.

## T1 · backend-dev · 2026-12-03
- reinterpretation: "any other tool name → exit 0" applies only to the no-command branch; a non-Bash tool carrying a `command` is still checked by the command rules (stricter; no existing behaviour changes) — where: `pre-bash-guard.sh`
- default: an unlisted tool in `pre-file-guard` keeps the first-non-empty-of-three path fallback — why: stricter, never looser — where: `pre-file-guard.sh`
- scope: the matcher pins (hooks.json `Bash`, Codex `^Bash$`) live in `guard-degraded.test.sh`, not the pre-bash matrix — why: that matrix is re-run there without jq from a temp copy — where: `tests/guard-degraded.test.sh`

## T2 · backend-dev · 2026-12-03
- default: the `what` text stays "required tool not on PATH: <tools>"; only the fix changed to "restore the system directories (/usr/bin, /bin) on PATH, then restart the session" — why: keeps the tool wording existing tests pin and satisfies AC-2.2 — where: `lib/guard-input.sh`, `post-spec-guard.sh`, `run-hook.sh`, `guard-preflight.sh`
- scope: `INPUT=$(</dev/stdin)` only in the files of T2's touch list; `notify`, `post-lint`, `stop-verify`, `trace-subagent` and the other advisory hooks still read with `cat` — why: not in scope — where: n/a
- default: removed the now-unused `wf_install_pkg_hint` — why: no callers left — where: `lib/guard-input.sh`
- default: `post-spec-guard` still requires `cat` and `dirname` on PATH — why: it uses them for file contents and spec paths, not for `$0` — where: `post-spec-guard.sh`

## T3 · backend-dev · 2026-12-03
- reinterpretation: "the copies" are six (library, pre-bash fallback, pre-file fallback, post-spec inline, Codex runner, preflight), as T3's done-when lists, not the "five" in the spec's Problem text — where: `override-copies.test.sh`
- default: a built-in mutation self-check (strip each copy's `\u` rule, require a disagreement) and a `WF_COPIES_ROOT` override make "changing one copy fails the test" reproducible — where: `override-copies.test.sh`
- scope: `override-copies` is also named in `check-all.sh`'s required suites, so a deleted file fails the run — where: `scripts/check-all.sh`

## T4 · backend-dev · 2026-12-03
- reinterpretation: the preflight is shipped as a byte copy into `.codex/wellforge/scripts/`, where `scripts/../hooks/scripts` is the Codex hook dir; no `--hooks-dir` option — why: least invasive, the script and its tests unchanged — where: `adapters/deterministic.py`, `adapters/codex/generate.py`
- scope: the Codex preflight is meaningful only with project hooks (`$wf-setup --hooks`); in a plugin-only install the doctor is told to explain that the hooks come from the plugin, not to report a broken guard (that path is untested) — where: `adapt_doctor` in `adapters/deterministic.py`
- default: the doctor text is rewritten per adapter at generation time (`deterministic.adapt_doctor`, a regex on the preflight section; each generator raises SystemExit if the section is not found) — why: the Claude doctor must not change — where: `adapters/deterministic.py`
- default: the not-applicable adapters get the exact line from the task and drop the "what unattended means" paragraph — where: `adapt_doctor`
- scope: one line in each adapter README — where: `adapters/*/README.md`

## T5 · devops · 2026-12-03
- assumption: a `workflow_dispatch` simulation of the guard counts as a non-cli tag, so formula SKIPPED passes there — why: the simulation has no tag name and only adds a check run — where: release-guard script in `ci.yml`
- default: the cli tag is detected with `cli-v[0-9]*`, like the guard's existing series regex — where: `ci.yml`
- scope: `formula` is not in OPTIONAL_JOBS; it has its own inline rule (SKIPPED allowed only off cli-v tags) — why: OPTIONAL_JOBS has no per-tag condition — where: `ci.yml`
- scope: the guard's stale comment ("no job carries an `if:`") was left by T5 and corrected in T6 by the main loop — where: `ci.yml`

## Security fix · main loop · 2026-12-03
- fix: the payload is read with the builtin `IFS= read -r -d '' INPUT || true` (fd 0) instead of `INPUT=$(</dev/stdin)` (T2), which re-opens /dev/stdin by path and fails with ENXIO on Linux when fd 0 is a socket — how Node (libuv) hands a child its piped stdin — so every guarded call would have degraded on a Linux host (security review, MEDIUM, availability) — where: pre-bash-guard, pre-file-guard, post-spec-guard, session-start, the Codex runner, the lib's comment. New `tests/stdin-socket.test.sh` feeds each guard over a real socketpair; it can only fail on Linux, so it runs in the CI hook-fixtures job (ubuntu). Every hook suite passes with and without CI=true on macOS.
- open (pre-existing, LOW, unverified): whether a FAILED `continue-on-error` formula job reaches the release guard as `failure` or `success`; no failed formula run exists in the last 60 CI runs to check against. Recorded for a follow-up.
- observed (2026-12-03, WF-003 T6): the open item above is settled by run 47167993493 (`wf003-guard-observe`, deleted): a failing `continue-on-error` job reaches the guard as `success` (API conclusion `failure`; guard line `formula                success`) — the guard was blind. Fixed in WF-003 T6 (`formula` outputs `completed`, the guard requires it); closed once the H1b re-dispatch shows the guard failing. See docs/adr/20261203-guard-reads-formula-completion-output.md.
- closed (2026-12-03, WF-003 T6 H1b): the fixed guard fails a failed `continue-on-error` formula. Run 47175310794 (`wf003-guard-fix-observe`, deleted): API conclusion `failure`, `needs.formula.result` `success`, guard line `formula                success   <== NOT GREEN (success without its completion output)`, guard job `failure`. Before the fix: run 47167993493, same stand-in, guard `success`. Record: docs/pilot/data/guard-observation-fix.json.
