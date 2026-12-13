# QE report: WF-009 headless runner and minimal scheduler

Mode: full (production rigor, critical risk). Final re-check after the operator-authorized test-only round (option B). Measured at `fc2c473` (branch `wf009-headless-runner`), working tree clean before and after (the mutation script restores its edits). Local runs: macOS arm64, Python 3.13, Docker 28.5.1 for Linux.

History (kept, not erased):
- FAIL at `81c15f2` (product `a10d5fb`): five defects (AC-5.1 native+container, AC-9.1 macOS login, surviving forge-case mutant, n/a counted as pass, privacy). Four were closed at `7cafce1`; see the closed-defect table below.
- FAIL at `f54b0e5` (record head `1d5ce6e`, product `7cafce1`): one defect, mutant `delivery:forge-case-walk-dropped` survived on macOS and Linux (T8 done-when).
- This pass: the only test change since is regression X2b in `forgesched-delivery.test.py` (commit `fc2c473`).

## QE verdict: PASS   (measured at fc2c473; product code identical to 7cafce1)

The one red row of the previous report is closed with executed evidence on both platforms. No row failed, no row was blocked. Nothing product-side changed, so the 34 AC results of the previous report stand.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| Full mutation suite, macOS (`forgesched-mutants.py -j 6`) | 0 unexplained survivors | 131 mutants, 130 killed, 1 survived and documented equivalent, 0 invalid, exit 0 (7m35s). `delivery:forge-case-walk-dropped` now KILLED | PASS |
| Equivalent `hist:complete-stays-depth-1` justified | stated reason holds | Reason in `EQUIVALENT`: a depth-1 complete-history fetch is deepened from the same source (the boundary it leaves is a gap), so refs and history are identical, one more round trip. The deepening step is itself mutation-tested and killed (`hist:boundary-not-deepened`, `hist:depth-refetches-present`, `hist:source-boundary-ignored`, `hist:gap-not-refused`). Only latency differs. Accepted | PASS |
| Same mutant on Linux (ubuntu:24.04, git + python3, non-root user, umask 022, copy of the tree with `if not rel and name.casefold() == ".forge":` replaced by `if False:`) | killed | mutated: `333 passed, 3 failed`; unmutated copy: `336 passed, 0 failed`. The 3 failures are exactly X2b's: "no file under .Forge was read" (got `.Forge/runs/x.json`, `.Forge/zz-payload.bin`), "nothing under .Forge was staged" (same two), "no blob written ... hash-object" (got 1). The `forge_case` code assertion still passes under the mutant (second layer), as the decisions record says | PASS |
| X2b is a meaningful invariant | not a mutation-score artifact | The test spies on the instance's `_read_regular`, `_stage` and `_run`, restores them in `finally`, and asserts side effects: a hostile mis-cased `.Forge` is refused before any file under it is opened, counted against the caps, staged, or written to the scratch object store. That is a real property (never touch content under a name the runner owns in another case), observable only through side effects because both layers return the same code. It uses real behaviour (real git, real tree), only wraps methods. Judged meaningful. Limit: it is coupled to the private method names `_read_regular`, `_stage`, `_run`; a rename breaks the test loudly (fails closed), not silently | PASS |
| Production identity | no production, runtime config or dependency file changed | `git diff --name-only 7cafce1 fc2c473`: `README.md`, `site/index.html`, `specs/20261211-headless-runner/{decisions,linux-acceptance,qe-report,tasks}.md`, `wellforge-plugin/scripts/tests/forgesched-delivery.test.py`. README and site hunks read: wording of the verification status only. So window-3 live evidence (linux-acceptance.md section 11, raw files read in the previous pass) applies unchanged | PASS |
| CI run 49047470108 | head `fc2c473`, all green | head sha `fc2c4739794ef3fdf5bef7b6fe5b732c412e3f03`, conclusion `success`, 59 jobs green, 3 skipped by design: `Homebrew formula (advisory)`, `prompt evals (commands + agents, optional)`, `release guard (every job green on a release tag)` (the last only on release tags). Includes `forgesched scenarios (Linux)`, `Claude Code settings boundary`, `forgeworker real Docker` (rootful and rootless) | PASS |
| Branch protection (main) required contexts | each has a successful check run on fc2c473 | 27 required contexts (strict: true); all 27 present with `success` on `fc2c473` (`comm` of required against successful check-run names: no missing). No check run on the commit is neither success nor skipped | PASS |
| Focused suites (macOS, `WF_REQUIRE_STORE=1`) | all pass, no skip counted | delivery 396/0, policy 529/0, request 521/0, supervisor 157/0, runner-session 189/0; adapter suites: adapter-agents 15/0, adapters-drift 18/0, claude-code-adapter 35/0. Linux delivery 336/0 (unmutated). Counts differ between OSes because some cases are platform-specific; the 336 figure matches the decisions record | PASS |
| AC coverage (35 ACs, spec amended) | 35/35 met | 35 met. Previous report: 34 met plus the mutation row; that row is now closed. AC-12.1: deadline enforcement not exercised live and effort `unknown`, both reported unverified as the AC allows (unchanged) | PASS |
| Security floor / security verdict | 0 findings at the floor | No code change since the independent re-check (PASS WITH NOTES, 0 critical/high/medium, 5 low), which was against production code identical to this tree; a test-only diff cannot change it. Not re-run here. See record note R1 | PASS |
| Privacy at the tip | no local username, path or VM id in added lines | Not re-scanned in depth this pass; the diff since 7cafce1 is X2b and prose records. `git diff 7cafce1 fc2c473` shows no username in README/site/test hunks I read. Historical exposure in 5f0421a, e5e6772, 61b6c5e remains and is reported, no rewrite per the operator. The maintainer's pre-push privacy check still applies to the record text | PASS (tip, spot-read); history exposure reported |
| Lint / typecheck / coverage | n/a | no gate covers these Python scripts in check-all; unchanged | n/a |
| Live test (opt-in, paid) | n/a | SKIPPED, not counted as a pass; window-3 live evidence stands (scoped as before) | n/a |

## Defects

None open.

Closed this round: Defect 1 of `f54b0e5` (mutant `delivery:forge-case-walk-dropped` survived on macOS and Linux). Root cause: the walk's early refusal of a mis-cased top-level `.forge` and `_with_input_forge`'s later refusal give the same code `forge_case`, and X2 asserted only the code, so no test could tell the layers apart. Fix is test-only (X2b asserts the early refusal's own guarantee through side effects). It was **missed earlier** (present since T8), not new since a fix.

## Closed defects (history)

| Old | What | Status |
|---|---|---|
| 1 (AC-5.1, D-NATCONT-1) | native + container admitted at submit | closed at `7cafce1` (submit-time refusal, policy suite) |
| 2 (AC-9.1 macOS, D-AUTH-1) | login action not working on macOS | closed as a stated scope limit (refusal with honest action; no macOS success claimed); macOS live subscription stays unsupported |
| 3 | forge-case-walk mutant | closed now (X2b), see above |
| 4 (TD-SCEN-NA) | n/a counted as pass | closed (distinct label and count) |
| 5 (privacy) | names and paths in spec files | closed at the tip; history exposure remains, reported |

## Record notes (not defects, none blocks)

- R1 (owner: main loop, before eval): decisions.md carries the security re-check summary and low findings in prose (for example line 342), but I could not find F3 (controls probe checks flag names only), F4 (CI supply chain, partly applied) and F5 (Read can reach the config dir, pre-existing) written down as such, nor labelled F1 to F5. The eval input should carry them. If they are recorded under other wording, ignore this.
- The earlier note that section 11 overstated "no runner process left" is fixed: linux-acceptance.md now says the count included its own pipeline and a direct `ps` before VM deletion listed none.
- Container backend has no "real worker kill at a deadline" scenario by design (AC-12.2 amendment); deadline kill is verified on host (s05) only.
- X2b depends on private method names (see above).

## Environment faults

- My first Linux copy omitted `gates/`, so the unmutated run showed 1 failure (S1 reading `gates/scripts/check-commit-msg.py`). That was my harness, not the product; with `gates/` copied the unmutated run is 336/0. The mutated figures above are from that corrected run.
- A stock image lacks pyyaml and a new enough SQLite for the mutants script's baseline, so on Linux only the delivery suite was run (it needs neither); the full mutation suite ran on macOS.

## Blocked rows

None.

## Recommendations

- Nothing in QE blocks T12, the eval or `done`. The previous blocking condition (Defect 1) is closed.
- The owasp-reviewer pass is not needed again: only a test and prose changed; its last verdict (PASS WITH NOTES, 0 at or above medium) applies.
- Not run, and still out of scope: any model call, macOS live login, the container backend live, Codex.
- Evidence on disk: `<local scratch dir>/qe-mut.log` (mutation run), `<local scratch dir>/qe-docker-a.fail` (unmutated Linux), `<local scratch dir>/qe-docker-b.fail` (mutated Linux). Tests added by QE this round: none.
