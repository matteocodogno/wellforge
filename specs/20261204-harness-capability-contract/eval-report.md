---
spec: 20261204
evaluated: 2026-12-05
rubric: default-v4
score: 81.8
verdict: PASS
---
# Eval report: Harness capability contract (WF-005), third evaluation (after fix round 3)

Rubric: `gates/configs/eval-rubric.yml` (`version: default-v4`), found at step 1 in the
worktree. There is no `specs/20261204-harness-capability-contract/eval.md`, so no overrides apply.
Change set: `git diff origin/main..HEAD`, 31 commits from b32413e to 7fbc701. This includes fix
round 3 (48a4936 for the code, 8407e13 for the ADR addendum and decisions) and the QE re-check
(7fbc701). The maintainer approved round 3 beyond the two-round cap (decisions.md, "T10 fix
round 3").

This is a fresh, independent evaluation of the current tree. I read the second report (the
previous content of this file) only to check which of its deductions still hold.

Conditional dimensions:
- `design_fidelity` is N/A: there is no `design.md`.
- `ui_craft` applies: the diff touches `site/index.html`.

## Checks I re-ran (read-only; the tree is clean apart from this report)

- Test suites, all passing:
  - `harness-contract` 51/0
  - `harness-runtime` 90/0
  - `harness-conformance` 57/0
  - `harness-matrix` 19/0
  - `adapter-agents` 15/0
  - `codex-plugin` 25/0
  - `adapters-drift` 18/0
- `harness-contract.py`:
  - `validate`: 5 valid, 0 invalid.
  - `refs`: exit 0.
  - `matrix --check`: exit 0.
- Adapter smoke tests (`adapters/smoke-test.py --adapter`): copilot 6/6, opencode 6/6, codex 7/7.
- `check-docs.py`: consistent (23 commands, 27 skills, 2 MCP servers, 2.78.1).
- `slop-check.py --diff-base origin/main`: "no signs in 1 file(s)".
- `groma/`, `wellforge-codex-plugin/` and `gates/` have no diff against origin/main.
- Matrix: 0 of 23 values `verified` for every harness.
- I re-ran the second eval's two surviving mutants. **Both are now killed**:
  - Artifacts dropped from `result()`: `mutant_an_adapter_that_drops_its_artifacts_is_caught`.
  - Isolation ignored while declared native:
    `r9_an_adapter_that_ignores_isolation_fails_and_is_not_covered`.
- I ran 11 code mutants of my own on a scratch copy of HEAD, outside the repo. The copy is now
  deleted. Each mutant ran against the four `harness-*` suites. **4 survived**:

| # | Mutant | Result |
|---|---|---|
| A | R9 loops only `("worktree",)`, so `sandbox` is never checked | **survived** |
| B | Fake always reports `isolation: "none"` | killed (`r9_isolation_runs_when_declared…`) |
| C | R11 compares only `len(got) == len(want)` | **survived** |
| D | R11 compares as a subset | killed (`mutant_an_adapter_that_drops…`) |
| E | `check_stability` rejects only an explicit `complete: false` | killed (`stability_gate`) |
| F | `_provided` ignores guarantees | killed (4 matrix cases) |
| G | R9 accepts any reported isolation | killed (2 R9 cases) |
| H | `row_problems` allows `~` over `native` | **survived** |
| I | `runtime.schema.json` `isolation` accepts any string instead of the enum | **survived** |
| J | R11 passes when no artifacts are declared | killed (2 cases) |
| K | `check_stability` checks only codex for a conformance record | killed (`stability_gate`) |

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | See "AC evidence" below the table: every AC is met, AC-2.3 is still thin, and AC-5.3 is much stronger. |
| Spec fidelity / no drift | 20 | 4 | 3 | 16.0 | Every maintainer constraint holds. The Copilot roles glosses are still dropped (decisions T6), 0.1.0 was extended in place (ADR addendum), and the README `~` rule was relaxed (decisions round 3). |
| Test quality | 20 | 4 | 3 | 16.0 | The eval-2 survivors are killed, and so are QE's 2 mutants and 7 of my 11. Survivors A and C sit on the new R9 and R11 checks themselves. No `mutation.json`. |
| Code quality & conventions | 15 | 4 | 3 | 12.0 | Stdlib only, a closed record schema, `SuiteReport` invariants and a minimal `check_stability`. Nits are listed under Findings. |
| UI craft (applies: the diff touches UI files) | 10 | 5 | 2 | 10.0 | slop-check found no signs. The only UI change is one sentence in `site/index.html:546`, which is scoped and links the matrix. |
| Design fidelity (conditional) | 15 | N/A | 3 | — | No `design.md`; this is not a UI feature. |
| Trajectory | 10 | 4 | 2 | 8.0 | The trace shows the right order, QE after every round and two evals. The trace stops before round 3, which is evidenced only in git and decisions.md. |
| **Total** | 110 (applicable) | | | **90.0 / 110 = 81.8/100** | Without `ui_craft`: 72/90 = 80.0 |

**AC evidence.**
- AC-1.1 and AC-1.4: catalogue cases.
- AC-1.2: schema allOf for level, limitation, fallback and settle; `provided_by` is bound to the
  level.
- AC-1.3: version enum, ledger and `stability_gate`. `check_stability` now also requires the
  conformance record (`contract.py:209-227`).
- AC-1.5: `provided_by`, plus the new "WellForge fallback (no guarantee)" label
  (`scripts/harness-contract.py:104-112`).
- AC-2.1, AC-2.2 and AC-2.2b: interface, closed `ErrorCode`, `Result` without a verdict.
- AC-3.x: 17 scenarios.
- AC-4.1, AC-4.2 and AC-4.5: R0 to R11, U and S cases, and EchoAdapter.
- AC-4.4: `check-all` and `ci.yml`.
- AC-5.1: `matrix --check`.
- AC-5.2: `row_problems`.
- AC-5.3: refs, plus the new `a_stated_level_is_not_backed_by_a_bare_key_or_file_name`.
- AC-6: `canonical.py` and `adapter-agents` 15/0.
- Thin: AC-2.3, as explained in Findings.

## What changed since the second eval (each checked in code)

- **`complete` over-credit, fixed.**
  - R10 no longer has `also=("artifacts",)` (`runtime_suite.py:392`).
  - The new R11 (`runtime_suite.py:405-416`) compares `result().artifacts` with the fixture's
    `expected_artifacts`. When none are declared it is `not_exercised`, and `artifacts` stays in
    `lacking_coverage` (pinned by `artifacts_are_covered_only_by_a_check_of_the_artifacts`).
  - R9 (`runtime_suite.py:378-389`) now requests `worktree` and `sandbox` and requires
    `session_started.data.isolation` to equal each request.
  - The residual is stated honestly: the suite trusts the adapter's own report
    (`CONTRACT.md:125-131`; ADR addendum).
- **Provenance label, fixed in the renderer.** `_provided` renders `provided_by: wellforge`
  with no guarantee as "WellForge fallback (no guarantee)".
  - Copilot `skills`: `docs/HARNESS-CAPABILITIES.md:150` and `adapters/copilot/README.md:67`.
  - Pinned by `a_wellforge_row_without_guarantees_is_never_labelled_a_guarantee`, which also
    checks that a row that names guarantees keeps the "WellForge guarantee" label.
- **Codex `usage`, fixed.** It is now `unknown / none`, with a concrete `settle`, and is pinned in
  `no_declaration_overclaims_hooks_or_tool_permissions`.
- **Placeholder quotes, fixed.** Claude Code `mcp`, `hooks.block`, `context_injection` and
  `checkpoint` now quote text that states the claim. A new test fails any non-`unknown` file
  reference whose quote is a single token or a heading. I listed every remaining quote of four
  words or fewer: each is a phrase that carries the claim (for example "Copilot can't deny" or
  "`--permission-mode acceptEdits`"), not a bare key.
- **`check_stability`, mechanised.** 1.0 now needs a `conformance` record with
  `complete: true` on both real runtime declarations (`contract.py:209-227`).
  - The record has a closed schema shape (`harness-declaration.schema.json`).
  - `stability_gate` covers four cases: the record missing, `complete: false`, a test double's
    record, and a malformed record.
  - It is honestly described as "a record of a run, not a proof of it" (`CONTRACT.md:563-567`).

## Findings

- **AC satisfaction (4): every AC is met. One is thin and one has an inconsistency.**
  - **AC-2.3**, "the generator emits no file that claims more", is still proven only for the
    generator report (P2) and the declared notices (P3). Free prose in the generated files is
    unchecked. This is stated as a residual (CONTRACT.md "What the prompt checks do not cover";
    PLAN.md Phase 53), but stating it does not prove it.
  - **AC-5.3 / AC-2.1 consistency (new finding).** Both CONTRACT.md:40-42 and
    `docs/HARNESS-CAPABILITIES.md:21` define a prompt adapter's row as the host "as reached
    through those files, not what the host could do if driven headlessly".
    - The Claude Code `kind: prompt` declaration breaks that definition. It declares `start`,
      `structured_output`, `resume`, `usage`, `budget`, `result` and `approval_modes` as
      `native`, with headless evidence. For example, `claude-code.prompt.json:17` says
      "Headless `claude -p` runs a session from a prompt". The plugin's files provide none of
      these.
    - Codex's prompt row declares the same capabilities `unknown`, to be settled by a runtime
      adapter.
    - Each Claude Code value is honestly referenced, since the pilots really did drive
      `claude -p`. But the summary table compares the two columns cell by cell under a definition
      only one of them follows. A reader choosing a harness sees Claude Code start/resume/usage
      as "native" and Codex as "unknown" for reasons unrelated to the hosts.
    - **To fix:** either move these values to the WF-005B runtime declaration (and mark them
      `unknown` here, to be settled by WF-005B), or amend the definition to allow a prompt
      declaration to cite recorded headless use of its host.
  - **To reach 5:** a check on generated prose (or the maintainer's explicit waiver of it), and
    the Claude Code headless rows made consistent with the prompt-kind definition.

- **Spec fidelity (4): every maintainer constraint holds, with small, documented drift.**
  The constraints that hold:
  - Five levels, kept separate from declared or verified.
  - 0 values are `verified`.
  - The contract stays 0.x until WF-005B and WF-005C reach `complete: true`, and this is now
    enforced in code.
  - Harness capability and WellForge guarantee are kept apart, and the renderer now gets this
    right.
  - The result reports process success only (R10).
  - No scheduler, persistence or policy was added.

  Remaining drift:
  - The Copilot guide's roles paragraph lost its per-role glosses
    (`adapters/copilot/generate.py` `root_instructions`; decisions T6). This changes emitted
    content beyond "deriving agent lists", which the spec's non-goals exclude.
  - Contract 0.1.0 gained two wire and declaration additions without a version entry:
    `session_started.data.isolation` and the `conformance` record. Both are additive and
    recorded in the ADR addendum, with the rejected alternatives. This is acceptable for an
    unreleased 0.x, but it is beyond the approved plan.
  - `row_problems` was relaxed to allow `~` over `unknown` (`scripts/harness-contract.py:386`).
    This loosens an AC-5.2 honesty rule so that one re-levelled value (Codex `trace-subagent` →
    `usage: unknown`) still passes. The reason is recorded and plausible, since the hook is
    ported and the capability it feeds is unknown.
  - The earlier open item "✓ over `partial` is allowed" is unchanged. Example: Codex
    `post-spec-guard` is ✓ while `hooks.block` is `partial`.
  - PLAN.md:997 still says "a test refuses 1.0 without a real runtime declaration for each". The
    test now also requires the `complete` record, so this line is a stale understatement.

- **Test quality (4): the fixes are pinned to the reported mutants, not to the whole check.**
  - Strong:
    - Every survivor the second eval named is killed. Both of QE's round-3 mutants are killed.
    - `artifacts_are_covered_only_by_a_check_of_the_artifacts` covers both the `None` and `()`
      cases and asserts the exact `lacking_coverage`.
    - `stability_gate` is thorough.
    - The new quote-shape test makes the placeholder pattern a regression test rather than a
      one-off fix.
  - **Survivor A:** no test needs R9 to check `sandbox`. Removing it from the loop passes all 57
    cases. An adapter that applies `worktree` but reports `worktree` for a `sandbox` request
    would then be credited with `isolation`, which is exactly the over-credit round 3 set out to
    remove. Every isolating test double echoes the request, so no fake distinguishes the two
    values.
  - **Survivor C:** R11 compares the full tuple, but only an empty-artifacts adapter is tested.
    Weakening the comparison to a count passes everything, so an adapter that returns the wrong
    artifact path would still pass.
  - **Survivor H:** `row_problems` has no negative case for `~` over `native`. This dates from
    T8, and the rule was edited in this round without adding one.
  - **Survivor I:** the new `isolation` enum in `runtime.schema.json` is not exercised by any
    schema-validation case.
  - Unchanged from before: R11's oracle (`expected_artifacts`) and the resume history check are
    both supplied by the adapter's own fixture. For a real adapter the recorded session must be
    the source. Today that is documented, not enforced.
  - There is no `mutation.json` (Python, not Vitest). This score rests on reading the tests plus
    the spot mutants above: QE's, the second eval's, and my 11.
  - **To reach 5:** add an isolating double that honours `worktree` only (R9 must fail it), and
    an adapter that returns a different artifact of the same count (R11 must fail it).

- **Code quality (4): clean and conventional, with minor nits.**
  - `fake/fixture.py:75` hard-codes `expected_artifacts=(Artifact("plan.md","file"),)` with the
    comment "what scenarios/success.json lists". It should be read from the scenario file it
    mirrors. Today a scenario edit breaks R11 loudly rather than silently, which is acceptable.
  - The fake emits `isolation` with `source: "harness"`. Its comment (`fake/adapter.py:446`)
    says "reported honestly (the full fake can only run 'none')". When isolation is enabled by
    override, the fake reports whatever was requested and applies nothing. That is fine for a
    double, but the comment overstates it.
  - Carried over from before:
    - the private `_inside` alias is still there
    - the Codex guide's magic textwrap widths remain
    - the global `socket` monkeypatch remains (documented)
  - No hallucinated API, and no ignored realistic failure. `check_stability` treats a missing
    record and a non-dict record the same way, which is correct.

- **Trajectory (4): correct order, with a manual record for round 3.**
  - The run trace (`.forge/runs/2026-12-04T1700Z-implement-20261204.json`, v3, gitignored) shows
    maintainer gates for the spec and the plan, then this order:
    - scout → architect → adr-writer
    - backend-dev → devops
    - owasp, then QE
    - fix round, owasp re-review, QE
    - evaluator, fix round, QE, evaluator
  - It records `fix_rounds: 2` and eval 81.8.
  - Round 3, which went beyond the cap, appears only in git (48a4936, 8407e13, 7fbc701) and in
    decisions.md, which states the maintainer approved it on 2026-12-05. The trace's `finished`
    time (2026-12-04T20:25Z) and its `fix_rounds` do not cover it.
  - QE re-verified at 8407e13 (qe-report.md, top section). Round 3 changed a wire schema and the
    declaration schema. The decision to skip an owasp re-review was made by QE, not by the
    security reviewer.
  - The trace was assembled by hand ("per-agent times not captured").

**Verdict: PASS.** The total of 81.8 is at least `pass_score` 80, and every applicable dimension
is at or above its floor (AC satisfaction 4 meets its floor of 4). The total is unchanged from
the second eval. Round 3 closed every deduction that report named, but each dimension still has
a residual that keeps it at 4: AC-2.3, the Claude Code prompt/headless inconsistency, the
survivors on R9 and R11, and the Copilot roles drift. Without the one-line HTML change the total
is exactly 80.0.

## Recommended next step

- **PASS:** the spec may move to `done` through `/wellforge:done`. T10's eval criterion of at
  least 80 is met.
- Before or while closing, extend the run trace with round 3: the backend-dev fix,
  `fix_rounds: 3`, the maintainer's approval beyond the cap, the QE re-check, and this eval.
  Also fix PLAN.md:997 so it mentions the `complete` record.
- **Worth doing with WF-005B, through `/wellforge:implement`.** None of these blocks the PASS.
  1. Pin the round-3 checks fully:
     - a double that honours `worktree` but not `sandbox` (R9 must fail it)
     - a same-count wrong-artifact double (R11 must fail it)
     - a `~`-over-`native` README row (`row_problems` must flag it)
     - a schema case that rejects an unknown `isolation` value
  2. Make the Claude Code prompt declaration consistent with the prompt-kind definition. Either
     move the headless `claude -p` values to the WF-005B runtime declaration, or amend the
     definition and the matrix legend to say a prompt declaration may cite recorded headless use
     of its host.
  3. Derive `expected_artifacts` in `fake/fixture.py` from `scenarios/success.json`.
  4. Decide whether ✓ over `partial` in the README per-hook rows is acceptable (open since T8).
