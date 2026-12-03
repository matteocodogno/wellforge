---
spec: 20261202
evaluated: 2026-12-03
rubric: default-v4
score: 62.0
verdict: FAIL
---
# Eval report: Guard prerequisites and degraded mode (WF-002)

Rubric: `gates/configs/eval-rubric.yml` (`version: default-v4`, pass_score 80). There is no
`eval.md` override in the spec dir. Conditional dimensions: `design_fidelity` is N/A (no
design.md, no UI). `ui_craft` is N/A (the only UI-set file in the diff is `site/index.html`,
one sentence of copy in an existing layer card with no styling). The weights of the five
dimensions that apply sum to 100.

Evaluated at HEAD `30509ad` (base `8b1d806`) in the feat/wf-002-guard-prereqs worktree.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 2 | 4 | 14.0 | 17 of 18 ACs are met, each with a test and observed behaviour. **AC-1.2 is only partly met.** Its "lacks the field the guard reads, for a tool the guard covers → ask" clause is not implemented. I ran the probes at HEAD: `{"tool_name":"Bash"}`, `{"tool_name":"Bash","tool_input":{}}`, `{"tool_name":"Read","tool_input":{}}` and `{"tool_name":"Write","tool_input":{"file_path":7}}` all exit 0 with no output, and `WELLFORGE_UNATTENDED=1` gives the same result. `guard-degraded.test.sh:149-162` asserts that exit 0. |
| Spec fidelity | 20 | 3 | 3 | 12.0 | The design follows the plan and ADR (lib/guard-input.sh, ask/deny/override order, preflight, Codex deny). There is drift. The AC-1.2 narrowing is recorded as a T3 "default" in decisions.md, but spec.md was never amended. Fix rounds added scope: `wf_require` base-tool checks, the project-settings override is ignored (this narrows the AC-3.3 contract), session-start scans settings for env keys, the `import yaml` probe moved to `/` in 8 command files, and `CI=1` became a signal. All of it is security-motivated and logged in decisions.md, and none of it is in the spec. |
| Test quality | 20 | 4 | 3 | 16.0 | I re-ran every suite: guard-lib 334, guard-degraded 1581, pre-bash 119, pre-file 55, post-spec 151, session-start 69, preflight 108, codex-hooks 87, all 0 failed. Both parsers are covered, plus each env signal, override, override-ignored, library-missing fallback and recovery. QE round 2 saw a wording mutation go red (1452 → 104 failed). Against that: there is no mutation.json (the code is shell). The field-absent cases pin behaviour that contradicts AC-1.2. AC-3.2 and AC-3.4 are string-presence checks only. Nothing covers a missing `cat` (QE N4). |
| Code quality | 15 | 4 | 3 | 12.0 | `lib/guard-input.sh` is careful work: a fixed field allow-list, the payload passed only on stdin, one python call with `%b`-safe framing, Bash 3.2 compatible, shellcheck clean. Nits: the override-declared check is copied inline 5 times and the degraded-decision fallback twice (`pre-bash-guard.sh:17-46`, `pre-file-guard.sh:42-71`), all security-critical. `INPUT=$(cat)` runs before `wf_require`, so a missing `cat` gives a misleading "payload could not be read … install jq" message (QE N4). The `brew install grep/sed/awk/basename` hints name no real formulae (QE N5). Security left 2 LOW notes. |
| Trajectory | 10 | 4 | 2 | 8.0 | The run trace `.forge/runs/2026-12-02T22-14-12Z-implement-…json` shows T1 → T2 (user live check) → T4/T5 → T3 → T6 → T7 in dependency order. owasp and QE each ran three rounds, ending security PASS (2 LOW) and QE PASS at 0f0e07e. Fix rounds hit the cap (2/2). There are no drift events. Commit 30509ad changes code after the final QE. It was not re-run through QE or security and is not in the trace. |
| **Total** | | | | **62.0/100** | |

**Verdict: FAIL.** 62.0 is below pass_score 80, and `ac_satisfaction` (2) is below its floor of 4 because of AC-1.2's field-absent clause.

## Findings

### Must fix (ac_satisfaction, spec_fidelity)

**M1: AC-1.2, the field-absent clause is unmet.**

The spec says: "a payload that is not valid JSON (or lacks the field the guard reads, for a tool the guard covers), then the guard returns ask … it never treats an unreadable payload as 'nothing to check'."

The plan contradicts itself on this point:
- Architecture item 2 says "payload valid, field absent → exit 0".
- Its own AC-1.2 test row says "missing `tool_input` for a covered tool → ask".

The implementation follows item 2 even for a payload with no `tool_input` at all, so it breaks the plan's test row as well as the spec. decisions.md (T3) records the choice and cites "plan AC-1.3 / the task text", but spec.md was never amended. QE marked AC-1.2 as met in all three rounds without probing this case.

The effect: if the payload schema ever changes (a renamed field, a missing `tool_input`), `pre-bash-guard` and `pre-file-guard` exit 0 silently, unattended included. That is the fold that the ADR's own "Failure shape" section names: "nothing here" and "could not look" give the same result.

Two ways to fix it:
- **(a) Implement the clause tool-aware.** A missing or non-string required field asks when interactive and denies when unattended. The required fields are `command` for Bash, `file_path` for Read/Write/Edit/MultiEdit and `notebook_path` for NotebookEdit. Grep's `path` is optional in Claude Code, so a missing `path` stays exit 0. Flip the field-absent cases in `guard-degraded.test.sh:149-162` and the Codex equivalents.
- **(b) Get the user to approve narrowing AC-1.2 in spec.md** to the plan's item 2.

After either, AC-1.2 rises to 4–5 and the total to about 83 with no floor missed. With (a), the plan inconsistency goes too, and spec_fidelity can reach 4.

**M2: re-verify the post-QE code.**

30509ad (the session-start `WELLFORGE NOTICE`, AC-1.4 option b) is small and was written test-first. I re-ran it: session-start 69/69, `check-all --quick` green on the venv PATH, and the notice prints with no jq and python3 present. It still changed shipped hook code after the final QE and security pass. The M1 fix will change the guards again. Route both through QE, and through owasp for M1, before T8.

### Should fix (not floor-relevant)
- **ADR status is stale.** `docs/adr/20261202-guard-degraded-mode.md` still says "the ask path is still gated by the live-session check" and lists the ask contract as unverified under Cons. T2 passed on Claude Code 2.1.334.
- **spec.md has an open question that was already answered.** The `permission_mode` question is still unchecked `[ ]`, although the plan answered it from the hooks reference.
- **QE N4: missing `cat` gives a misleading hint.** Read stdin with `$(</dev/stdin)`, or put `cat` in the early check, so the hint names the right tool.
- **QE N5: the base-tool hints name formulae Homebrew does not have.** Name the real formulae (coreutils/gawk/gnu-sed) or drop the brew hint.
- **Five inline copies of `wf_override_declared`.** Consider a single small `lib/override.sh` that the fallbacks can still source, or a drift test that compares the copies.
- **The spec does not record the security-driven additions.** These are the override ignored when a project declares it, `wf_require`, and the settings env-key scan. A one-line amendment per item would turn this documented-but-unspecced scope into spec.

### Dimension notes
- **ac_satisfaction.** Everything else is well evidenced. AC-1.1 has the T2 live prompt plus the matrix. AC-1.3 re-runs the full matrices through python. AC-2.x are covered by the suites and QE probes. AC-3.1 was tightened to "restart the session" in fix rounds 1 and 2. AC-1.4 is now implemented as the user chose. AC-3.2 and AC-3.4 have only static evidence: doctor is a prompt, and check-docs checks string presence.
- **test_quality.** This score has no mutation evidence behind it (shell code, no mutation.json). It rests on reading the tests plus QE's one recorded mutation probe.
- **trajectory.** Not 5, because verification was skipped for 30509ad. Not lower, because the change is a user-decided, notice-only edit to a non-blocking hook. It came with tests, and I reproduced the green result independently.

## Verification I ran (HEAD 30509ad)
- Hook suites: guard-lib 334/0, guard-degraded 1581/0, pre-bash-guard 119/0, pre-file-guard 55/0, post-spec-guard 151/0, session-start 69/0.
- `guard-preflight.test.sh` 108/0.
- `codex-hooks.test.py` (venv python) 87/0.
- `PATH=<venv>/bin:$PATH bash scripts/check-all.sh --quick`: rc 0, "all run checks passed, 3 skipped" (the skips are the --quick render checks, evals and generated-gates).
- Field-absent probes for M1, results as in the table.
- session-start with no jq on PATH: prints the `WELLFORGE NOTICE` with the fix and "restart the session".

## Recommended next step
- **FAIL.** Do not move the spec to `done`. Fix M1 through `/wellforge:implement`, either option (a) as a T3 follow-up in `pre-bash-guard.sh`, `pre-file-guard.sh`, `guard-degraded.test.sh` and `adapters/codex/hooks/run-hook.sh` followed by a codex package regeneration, or option (b) as a spec amendment the user approves.
- Then re-run QE and owasp-reviewer over 30509ad plus the fix, and re-run the eval.
