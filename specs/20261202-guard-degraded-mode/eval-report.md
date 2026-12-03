---
spec: 20261202
evaluated: 2026-12-03
rubric: default-v4
score: 80.0
verdict: PASS
---
# Eval report: Guard prerequisites and degraded mode (WF-002)

Rubric: `gates/configs/eval-rubric.yml` (`version: default-v4`, pass_score 80). There is no
`eval.md` override in the spec dir. Conditional dimensions: `design_fidelity` is N/A (no
design.md, no UI). `ui_craft` is N/A (the only UI-set file in the feature diff is
`site/index.html`, one sentence of copy in an existing layer card; unchanged since round 1).
The weights of the five dimensions that apply sum to 100.

Evaluated at HEAD `36e06c0` (code at `06c3d9a`; base `8b1d806`), feat/wf-002-guard-prereqs
worktree, tree clean.

## History
- Round 1 · 2026-12-03 · **FAIL 62.0** at `30509ad`: ac_satisfaction 2 (< floor 4) for AC-1.2's
  missing-field clause; 30509ad unverified by QE/security. Must-fix M1 (AC-1.2) and M2 (re-verify).
- Round 2 · 2026-12-03 · **PASS 80.0** at `36e06c0` (this report).

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | All 18 ACs met. **AC-1.2 (M1) is now met.** `pre-bash-guard.sh:47-55` and `pre-file-guard.sh:72-81` degrade on a covered tool's missing/empty/non-string required field and on a payload naming no tool. My own matrix (`/tmp/eval-wf002/probe.py`): 2 guards × 13 tool names × 9 field shapes × {jq, python-only} × 5 modes (interactive, `WELLFORGE_UNATTENDED`, `CI=1`, `permission_mode: bypassPermissions`, Codex host), plus the Codex runner: **2376 cells, 0 mismatches**. Every degraded cell carries "could not be read" and "restart the session". The normal rules still fire (Read/Grep/NotebookEdit at a dotenv file → exit 2; a recursive delete of home with no tool_name → exit 2). Thin: AC-3.2 (doctor is a prompt; only the check-docs rule plus the preflight it calls are evidenced) and AC-3.1 in one exotic case (no `cat` on PATH: the guard fails closed but its reason says "install jq"; the preflight names `cat` correctly). |
| Spec fidelity | 20 | 4 | 3 | 16.0 | The round-1 drift is resolved. AC-1.2 is clarified per tool, plan item 2 and its test row are amended, and AC-2.1 (`CI=1`), AC-2.6, AC-3.3 (project-settings override ignored) and AC-3.5 record the fix-round scope (`3f49068`, `1239e18`). The trace logs this as a drift event with its resolution. What remains is small and documented. The no-tool-name degrade (`06c3d9a`) goes beyond AC-1.2's literal text but follows the ADR's "could not look ≠ nothing here" and is in SECURITY.md and decisions.md. The `(cd / && python3 -c "import yaml")` probe change in 8 command files is unspecced (decisions.md:80). |
| Test quality | 20 | 4 | 3 | 16.0 | Re-ran: guard-lib 334, **guard-degraded 6433**, pre-bash 119, pre-file 55, post-spec 151, session-start 69, preflight 108, codex-hooks 101; all 0 failed. The field-absent assertions that contradicted AC-1.2 were replaced by `missing_payloads` / `uncovered_payloads` (`guard-degraded.test.sh:99-155, 208-239`). No mutation.json exists (the code is shell). I ran my own mutation check on copies outside the repo, and all 4 mutants of the T9 lines were killed: drop the no-tool case in pre-bash (154 failures), drop the NotebookEdit line (360), drop the file_path check (2304), drop the no-tool case in pre-file (226). Gaps: no test for the NotebookEdit dual-field case, a lower-case tool name, or a missing `cat`; AC-3.2/3.4 are string-presence checks. |
| Code quality | 15 | 4 | 3 | 12.0 | The T9 change is minimal and idiomatic: a `case` on `tool_name` in each guard, with the library untouched (decision recorded). `wf_degraded` never returns, so `\|\| wf_degraded` is safe. The library is still careful work (fixed field allow-list, payload only on stdin). Unchanged nits: the override-declared check is copied inline 5 times; QE N4 (`INPUT=$(cat)` runs before `wf_require`, so the reason names jq; reproduced); QE N5 (brew hints with non-existent formulae); QE N6 (session-start's `dirname`). New security LOWs, reproduced: a NotebookEdit carrying a harmless `file_path` plus a secret `notebook_path` is checked on `file_path` and allowed (`pre-file-guard.sh:82-84`, behaviour inherited from base `8b1d806`); `pre-bash-guard` covers `Bash` exactly, so lower-case `bash` exits 0 (safe while the matcher is `Bash`). |
| Trajectory | 10 | 4 | 2 | 8.0 | The run trace `.forge/runs/2026-12-02T22-14-12Z-implement-…json` shows T1 → T2 (user live check) → T4/T5 → T3 → T6 → T7 → owasp/QE ×3 → eval FAIL → T9 (backend-dev) → main-loop follow-up 06c3d9a → owasp PASS WITH NOTES → QE round 4 PASS at 06c3d9a. M2 is closed: QE round 4 covers 30509ad and T9 with a 1152-cell AC-1.2 matrix. The drift event is recorded and resolved. Fix rounds 3/2 over the cap, user-approved on 2026-12-03 and logged. Gaps: the main loop, not a dev agent, wrote production code in 06c3d9a (verified afterwards). The post-T9 security review exists only in the gitignored trace; qe-report.md's owasp section still says "not run by QE". |
| **Total** | | | | **80.0/100** | |

**Verdict: PASS.** 80.0 meets pass_score 80 exactly, and every applicable dimension is at or
above its floor (ac_satisfaction 4/4, spec_fidelity 4/3, test_quality 4/3, code_quality 4/3,
trajectory 4/2). This is a pass with no margin: any one dimension a point lower would fail it.

## Findings

### Must fix
None. M1 and M2 from round 1 are closed (evidence in the table).

### Follow-ups (not floor-relevant; each keeps a dimension below 5)
- **ac_satisfaction / code_quality: QE N4 (missing `cat`).** I reproduced it with `/tmp/eval-wf002/probe3.py`: interactive ask and unattended exit 2, both with "the hook payload could not be read … Fix: brew install jq". The call still fails closed, but AC-3.1's "names the missing prerequisite" is not true here. Read stdin with `$(</dev/stdin)`, or check `cat` before reading.
- **code_quality: security LOW, NotebookEdit dual field.** `{"tool_name":"NotebookEdit","tool_input":{"file_path":"<harmless>","notebook_path":"<secret file>"}}` exits 0. For NotebookEdit, check `notebook_path`, i.e. check the tool's own required field first. Add the case to `guard-degraded.test.sh` or `pre-file-guard.test.sh`.
- **code_quality: security LOW, tool-name case.** `pre-bash-guard` degrades only for `Bash` or an empty name. This is safe while `hooks.json` matches `Bash` only. Note it next to the matcher so the two stay in sync.
- **code_quality: QE N5 and N6, and the five inline `wf_override_declared` copies.** These are unchanged from round 1. A drift test that compares the copies would be enough.
- **trajectory: record the post-T9 owasp verdict in a committed artifact** (qe-report.md's owasp section or decisions.md). Today it exists only in the gitignored run trace.
- **ac_satisfaction: AC-3.2.** Nothing executed shows the doctor's verdict line. A transcript of one `/wellforge:doctor` run on a machine without a parser would make this evidence observed, not static.

## Verification I ran (HEAD 36e06c0, code 06c3d9a)
- Hook suites (venv PATH): guard-lib 334/0, guard-degraded 6433/0, pre-bash-guard 119/0,
  pre-file-guard 55/0, post-spec-guard 151/0, session-start 69/0; guard-preflight 108/0;
  codex-hooks 101/0.
- `PATH=<wellforge-ts-migration venv>/bin:$PATH bash scripts/check-all.sh --quick`: rc 0, "all run
  checks passed, 3 skipped" (render/update/upgrade, prompt evals, generated-gates: by design
  under --quick). codex-plugin, adapter smokes, check-docs and shellcheck ok.
- AC-1.2 probe `/tmp/eval-wf002/probe.py`: 2376 cells, 0 mismatches. The expected values were fixed before
  the run: a covered tool with its required field absent, empty, null, a number, an array, an object, a lone newline
  or only a wrong field → ask (interactive) / exit 2 (unattended by env, CI=1 or
  permission_mode, and Codex); Grep without `path`, WebFetch, the other guard's tools and
  lower-case names → exit 0; no or non-string tool_name → degrade (pre-file) / degrade when no
  command (pre-bash). Both jq and python-only PATHs. Codex runner: missing command → exit 2 both modes.
- Spot probes `/tmp/eval-wf002/probe2.py`: normal rules intact; the NotebookEdit dual-field LOW reproduced.
- Missing-`cat` probe `/tmp/eval-wf002/probe3.py`: the guards fail closed with a jq hint, and the preflight
  FAILs on `cat` with verdict REFUSE (rc 1).
- Mutation check on copies under `/tmp/eval-wf002/mut/` (the repo was not touched): 4/4 mutants of
  the T9 lines killed by guard-degraded.

## Recommended next step
- **PASS.** The spec may move to `done` through T8 (`/wellforge:done`) after the remaining
  T8 gate (`check-all.sh` without `--quick`) is green. Push and release stay with the user.
- Put the follow-ups above in the backlog. The NotebookEdit dual-field LOW and QE N4 are the two worth taking first.
