---
spec: 20261205
evaluated: 2026-12-05
rubric: default-v4
revision: 88ae1e33c2b4a509a217ef1bb2b3f3780f77c490
code_revision: 03148adf636297d6131816a6ca09877a001c67c0
score: 86.4
verdict: PASS
---
# Eval report: Workflow as Code (WF-006). Official evaluation, attempt 4 (after the post-close CI correction)

**Rubric.** `gates/configs/eval-rubric.yml`, `version: default-v4` (first path in the resolution order). No `eval.md` override in the spec dir. No `mutation.json` (Python, not Vitest): the mutation evidence below is QE's, eval 3's, and my own.

**Revision.** HEAD `88ae1e3`. `git diff e0cc1e1 03148ad` outside `specs/` is only `wellforge-plugin/scripts/tests/workflow.test.py` (+26/-3), and `03148ad..88ae1e3` touches only `specs/`. The code judged is `03148ad`, the revision QE and the security review judged (`revisions.qe` / `revisions.security` = `03148ad` in the trace).

**Precondition.** `forge-state.py --json --feature 20261205-workflow-as-code`: `closing_status: single` (T16), engineering 20/20, `official_eval_ready: true`. The done gate fails only on "no eval-report.md (needs a PASS)", which is expected because the attempt-3 report was renamed.

**Conditional dimensions.** `design_fidelity` is N/A (no `design.md`). `ui_craft` applies: `site/index.html` is in the feature diff `06e2dc7..03148ad`, where `06e2dc7` is the WF-005 close and the parent of WF-006's first commit. The total is normalised over 110 weight points.

**Evidence I ran myself.** All read-only, with `PYTHONDONTWRITEBYTECODE=1`. Nothing was written to the host except this file. The Linux runs used throwaway containers with the worktree mounted read-only; mutants and the old test were applied to a copy inside the container.

| Check | Result |
|---|---|
| `workflow.test.py`, macOS, Python 3.13 | 993 passed, 0 failed |
| `forge-state.test.py` / `workflow-compat.test.py` / `workflow-prose.test.py` | 303 / 164 / 92 passed, 0 failed |
| `workflow.py validate` | rc 0, "3 definition(s) and the catalogue satisfy all 35 plan rules" |
| `workflow-sync.py check` | rc 0 |
| `workflow.py compile spike\|mvp\|production` vs committed `compiled/*.plan.json` | byte-identical (all 3) |
| Full check log `/tmp/wf006-check3.log`, run alone (not re-run, as instructed) | `rc=0 rev=03148ad`, 2 skipped (paid evals; generated-gates without preset); workflow, forge-state, codex-plugin, compat, prose, 3 adapter smokes, "workflow definitions", "workflow derived artifacts" all ok |
| `slop-check.py --diff-base 06e2dc7 site/index.html` | "no signs in 1 file(s)" |
| **Linux, `python:3.14-slim`, 8 MB stack** (the 100k-deep array raises RecursionError, i.e. the loader path) | 03148ad: 993/0 |
| **Linux, `python:3.14-slim`, 64 MB stack** (the C decoder parses the 100k-deep array, i.e. the CI/exit-1 path) | 03148ad: 993/0. The **6b7fcaf** test: 992/1 ("compile … nothing on stdout"), which reproduces QE's FAIL |
| Linux, `python:3.12-slim`, 8 MB and 64 MB | 993/0 (RecursionError path on both) |
| Mutant: `except RecursionError` removed from `_read_json`, 3.14 / 8 MB | 990/3 (validate traceback, compile traceback, forced-spy case) |
| Same mutant, 3.14 / 64 MB (CI path) | 992/1 (the spy case "forced RecursionError: did not escape the loader") |

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 5 | 4 | 35.0 | All 27 ACs are backed by passing suites and by behaviour I observed: `validate` rc 0 with 35 rules (AC-2.x); `compile` byte-identical to the committed plans, plan carries `plan_sha256`, `dag`, `limits`, `sources` (AC-6.1–6.3); `rules` maps each rule to its AC (AC-2.5); refusal paths pinned on both decoder paths (AC-6.4); sync check covers the generated blocks and goldens (AC-3.1/3.3); full check green including the adapter smokes and codex-plugin (AC-4.3). The post-close change touched no product code. |
| Spec fidelity | 20 | 4 | 3 | 16.0 | Matches intent. The post-close correction is test-only and adds nothing. Residuals carried over and still present: round-5 touch lists widened by the main loop (`a842725`); `plan.md:916-919` amendment blockquote still splits the test-strategy table (the K7 row is orphaned); floor ADR line 80 still says "one trusted invariant" while `workflow.py:991` also hard-codes `HUMAN_GATE_FLOOR`; 16 uncurated Groma components (deferred, recorded). |
| Test quality | 20 | 4 | 3 | 16.0 | No mutation.json. The corrected deep-nesting test (`workflow.test.py:287-324`) passes on both decoder paths and kills the handler mutant on both (table above). The CLI-level "nested too deeply" message is no longer asserted, but the spy case pins the message and the oversized-file case pins LoadError → exit 2, so the loader contract is still pinned, only less directly. Against: the build-dependent test (added in `cf892e9`, 12:38) reached main and turned CI red, ten hours after `88c7348` fixed the same defect class in WF-005 with the same spy remedy. Eval-3 survivors M20/M5/M21 (`forge-state.test.py:516` takes the dir from the example's own touch line) and the eval-2 `workflow.py` edge-case survivors remain, and are recorded as deferred. |
| Code quality | 15 | 4 | 3 | 12.0 | `workflow.py` unchanged since eval 3: clean, fails closed, the loader maps OSError, RecursionError and ValueError to LoadError (`workflow.py:417-428`). Nits: private `S._type_name` (`:473`); `tools: []` grants every capability; `cmd_compile` maps `KeyError` to exit 2 "usage" (`:1695`), so an internal bug would surface as a user error. Test nit: the new comment attributes the split to "ubuntu vs macOS", but it depends on stack size and build (3.14 on Linux with 8 MB takes the macOS path). |
| UI craft | 10 | 5 | 2 | 10.0 | The `site/index.html` diff is copy only; slop-check `--diff-base 06e2dc7`: no signs. |
| Trajectory | 10 | 3 | 2 | 6.0 | The trace (`.forge/runs/2026-12-05T1200Z-implement-20261205.json`) is complete and honest about the sequence: revert `44ea5bf` restores the frontmatter exactly; QE FAIL at 6b7fcaf → fix → QE PASS and owasp PASS at 03148ad; check-all run alone; all prior reports preserved. Against: the first fix was committed without Linux evidence (a `python:3.14-slim` image was on the host) and its commit message claims "compile writes nothing to stdout", which was false on the target platform; the 03148ad remediation of a **QE verdict's defect** is recorded `counts_as_fix_round: false`, contrary to rigor-tiers' own definition (`SKILL.md:245`), with the cap already at 5/2 and "no further rounds authorized"; no dev agent was dispatched (the main loop wrote both test fixes, although QE named a dev agent as owner); T16 stayed ticked while the feature was reopened and QE was FAIL; the trace's `finished`/verdict timestamps (18:02:53Z) and `notes` are stale. |
| Design fidelity | 15 | N/A | 3 | — | No `design.md`. |
| **Total** | | | | **95.0 / 110 = 86.4/100** | |

**Verdict: PASS.** 86.4 is at or above `pass_score` 80, and every applicable dimension is at or above its floor. Trajectory scores 3 against a floor of 2.

## Findings

### The post-close cycle

**What went right**
- **Reopen through the supported exit.** `44ea5bf` is a true `git revert` of `30d52d0` (frontmatter `status: in-progress`, `done:` removed), made before any code change. Maintainer authorization is recorded (decisions.md "Post-close CI correction").
- **QE caught the first fix's defect before it was pushed.** `6b7fcaf` is only on the local branch, not on `origin/main`. QE did not stop at "green on macOS": it simulated the C-decoder path and found that `cmd_compile` prints the rejection report to stdout on exit 1 (`workflow.py:1685-1689`), so "nothing on stdout" could not hold there.
- **Root cause reproduced and verified independently.** The decisions log reports a Docker reproduction (6b7fcaf 992/1, 03148ad 993/0). I reproduced both numbers independently on `python:3.14-slim` with a 64 MB stack. The explanation (Python's recursion guard depends on the C stack available) matches what I observed: 3.14 with an 8 MB stack raises, with 64 MB it parses, and 3.12 raises at both sizes.

**What went wrong**
- **The defect class was already known.** `88c7348` (WF-005, 02:33) fixed exactly this build-dependent deep-nesting test with a forced-RecursionError spy. WF-006's `cf892e9` (12:38) then introduced the same pattern in `workflow.test.py`. It passed four QE passes and three evals, including my predecessors', because all of them ran only on macOS.
- **The first fix was committed on macOS evidence alone.** `6b7fcaf` was committed 68 seconds after the revert. Its message asserts a property ("compile writes nothing to stdout") that the very platform under repair contradicts. Linux reproduction came only after the QE FAIL.
- **The fix-round accounting is self-classified.** rigor-tiers defines a fix round as "one dispatch of the owning agents for a QE verdict's defects, followed by one QE re-run", counted per feature while `in-progress`. `03148ad` is exactly that: a fix for a QE FAIL's defect, then a QE re-run. The feature was `in-progress` after the revert. The trace nonetheless records the whole correction as `counts_as_fix_round: false`. A maintainer "Procedi" covered the CI correction, but no escalation or authorization is recorded for the remediation after the QE FAIL. The skill warns about exactly this: "a cap that an ordinary reply clears is not a cap". The correction is small, verified and test-only, so this is a governance finding, not a quality one. It is still the third time the main loop has classified or scoped its own remediation (after `e72cc19` and `a842725`).
- **Role and bookkeeping gaps.**
  - The main loop authored both test commits. The trace lists no dev agent for the post-close commits, although QE wrote "owned by a dev agent".
  - T16 ("all gates green … QE PASS") stayed `[x]` through the reopen and the QE FAIL. In round 5, T16 was unticked on reopen (`eb4dba0`).
  - The trace's `finished` and the forge-state verdict times (`18:02:53Z`) predate `03148ad` (20:24Z), and `notes` still says "security was NOT re-run on the final revision".
  - decisions.md records the security pass at 6b7fcaf but not at 03148ad, which only the trace and commit `88ae1e3` state.

### Does the corrected test still pin the loader behaviour? Yes, on every build

`workflow.test.py:287-324` now asserts the following:
- **`validate`, both paths:** exits 1 or 2, with no traceback.
- **`compile`, by exit code:**
  - Exit 2 (the loader refused the file): stdout must be empty.
  - Exit 1 (the file parsed, then validation rejected it): stdout must contain "refusing to compile" and no `"plan_sha256"`.
  - Either way, no traceback.
- **A forced `RecursionError` from `json.load`, all builds:** `_read_json` must turn it into a `LoadError` whose message says "nested too deeply".

The handler-removal mutant is killed on both paths: 3 failures on the RecursionError path, and 1 on the C-decoder path (only the spy catches it there). That means the handler cannot silently regress on CI.

What was lost: the old CLI-level assertions (exit exactly 2, the message "nested too deeply"). The behaviour is still pinned by composition: the spy pins the message, and "an oversized file: exit 2 … not read" pins the CLI's LoadError → exit 2 mapping. Asserting `code == 2 → "nested too deeply" in e` would restore the direct check at no cost.

The spy patches the global `json.load` and restores it in `finally`. That is acceptable in this single-threaded custom runner.

### Spec fidelity (4)
The post-close correction adds no scope and changes no contract. The residuals noted in eval 3 are unchanged and still visible:
- the `plan.md` table broken at 917;
- the ADR's "one trusted invariant" wording;
- self-widened round-5 touch lists;
- the Groma curation deferral.

All of them are recorded in decisions.md under "Eval 3" and "Deferred follow-ups".

### Test quality (4)
The suites are large and behavioural:
- one invalid fixture per rule (35), plus variants;
- compile determinism;
- refusal paths;
- the producer-consumer contract extracted from the docs;
- mutation-checked by QE and earlier evals.

Two things hold it at 4. First, the known survivors (M20/M5/M21; multi-role self-review, duplicate verification id, revision-mismatch in the other order, unknown artifact on a human gate) are deferred, not fixed. Second, the suite shipped a platform-dependent test to main despite an in-repo precedent.

*What would raise it:* tie the contract example's directory to the doc placeholder, scan all fences, and add a CI matrix or a Linux leg to the local check so build-dependent assertions are caught before a push.

### Code quality (4)
No product code changed since eval 3. The carried-over nits are recorded as deferred. I add one new nit: `except (LoadError, S.SchemaError, KeyError)` in `cmd_compile` (`workflow.py:1695`) reports an unexpected `KeyError` as a usage error (exit 2) instead of failing loudly.

## Recommended next step
PASS. The spec may move to `done`: run `/wellforge:done`, which should pass now that this report postdates the last code change and T16 is checked. Push, and confirm CI is green on ubuntu; that is the one leg no one has observed for `03148ad`.

Before or with the close, record attempt 4 in `eval_history`, and correct the trace's `finished`, `notes` and the 03148ad security entry in decisions.md.

Non-blocking follow-ups:
1. Decide, as the maintainer, whether the 03148ad remediation counts as a fix round, and record it as an extension or a ratification rather than as the author's own classification.
2. Restore the direct CLI message assertion on the exit-2 path.
3. Add a Linux leg to local verification for build-sensitive tests (the WF-005 and WF-006 recurrence).
4. Keep the existing deferred list.
