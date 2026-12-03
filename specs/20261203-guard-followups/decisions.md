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
