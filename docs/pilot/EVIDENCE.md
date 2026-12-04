# Pilot evidence (WF-003): what Phase 7 proved, and what it did not

The record behind Phase 7's closure and the release-readiness claim. It extends the B-01 pilot
(Phase 51, `matteocodogno/wellforge-pilots`, seven projects) with feature flows on the two
presets that had none, negative gate tests in real CI, upgrade proofs and a release-candidate
checklist. Spec: `specs/20261203-pilot-release-readiness/` (WF-003). Release checklist:
[`docs/RELEASING.md`](../RELEASING.md).

How to read it:

- Every number comes from a file in [`docs/pilot/data/`](data/), produced by
  [`scripts/pilot-evidence.py`](../../scripts/pilot-evidence.py) from the GitHub API or from
  the headless sessions' own JSON output. The lint command
  `pilot-evidence.py lint docs/pilot/EVIDENCE.md --data-dir docs/pilot/data` rejects a
  dollar figure in the comparison that no data file holds.
  Where a fact comes from the spec's `decisions.md` instead (it has no data file), the text
  says so.
- Nothing is rounded up to green. A run that failed is listed as failed, with its job, and
  stays listed after a re-run passed. A run attempt is its own row.
- Raw session JSON, job logs and transcripts are not committed: they carry local paths and
  account data ([ADR](../adr/20261203-pilot-evidence-in-repo.md)). Quoted log lines are kept
  inline because GitHub expires Actions logs after 90 days.
- The planted credential-shaped value of the secret-scan case is never written anywhere in
  this record. Only its shape is described.

## Summary

| Story | Result |
|---|---|
| US-1 catalog, production tier | Feature done: QE PASS, security PASS, eval 81.6. CI green on the pushed commit, but only on attempt 2: attempt 1 was red (a deps.dev outage). |
| US-2 storefront, mvp tier | Feature done: QE PASS. CI was red twice before it was green, and one of the reds was a genuine gate result (mutation 43.3% against 60%). |
| US-3 negative gates | 9 draft PRs, 10 case records, all red at the expected step, every one a required check on `main`. No case failed to go red. |
| US-4 upgrades | Both presets upgraded v1.1.0 to v1.1.2 in scratch with 0 conflicts and every local gate rc 0. The four pilot upgrade commits are listed with their following runs, including six `startup_failure` heartbeat runs after v1.1.1. |
| US-5 release checklist | `docs/RELEASING.md` exists and is pinned by a test. The formula doubt was settled by observation: the guard was blind (run 47167993493), then fixed and shown red (run 47175310794). |

What did not go to plan, in one place: the catalog flow cost 3.99 times B-01's production
figure and the budget was raised by the maintainer from $15 to $35 mid-flow; one invocation was
killed and its duration is lost; the first storefront PRs were red; the secret scan has a log
line with a count only; seven findings are routed to follow-ups and none is closed yet except
the guard. See [Findings and follow-ups](#findings-and-follow-ups) and
[Known limitations](#known-limitations).

## US-1: the representative stack through a real feature flow

Project `services/catalog` (spring-kotlin-react, rigor production) in
`matteocodogno/wellforge-pilots`. Feature `20261203-product-name-prefix-search`
("product search by name prefix", backend and frontend). Plugin 2.78.1, pilot base `d00ae5c`.
The flow ran headless through spec, plan, tasks, implement, QE, security, eval and done, with
WF-003's parameterised `run.sh` (B-01's method; what changed is in
[Measurement harness](#measurement-harness)).

### AC-1.1: gate evidence

From [`feature-catalog.json`](data/feature-catalog.json) (`pilot-evidence.py feature`, tier
production):

| Field | Value |
|---|---|
| status | `done` |
| QE | PASS |
| security | PASS |
| eval | 81.6, verdict PASS (threshold 80) |
| `ok` / problems | true / none |

The QE did not pass first time: the run went through QE BLOCKED rounds before the final PASS.
The data file keeps only the final verdict, so the number of rounds is not part of this
record (see [Known limitations](#known-limitations)).

### AC-1.2: CI on the pushed commit

The feature reached pilots `main` by fast-forward (H3, `d00ae5c` to `f0685da`). Before that, a
draft PR (#1) carried it so CI ran on the same SHA that reached `main`. GitHub later marked
PRs #1 and #2 as merged because their heads landed in `main`. Per interpretation I-1, the
workflows counted are those a push triggers whose name ends in `catalog`; the scheduled
heartbeat workflow is not dispatched.

| Run | SHA | Event | Attempt | Conclusion | Wall time |
|---|---|---|---|---|---|
| [47218318348](https://github.com/matteocodogno/wellforge-pilots/actions/runs/47218318348) | `8757558` | pull_request (draft PR #1) | 1 | success | 696 s |
| [47225091072](https://github.com/matteocodogno/wellforge-pilots/actions/runs/47225091072) | `f0685da` | pull_request | 1 | **failure** | 536 s |
| [47225091072](https://github.com/matteocodogno/wellforge-pilots/actions/runs/47225091072) | `f0685da` | pull_request | 2 (re-run of the failed job) | success | 2066 s |
| [47282726219](https://github.com/matteocodogno/wellforge-pilots/actions/runs/47282726219) | `f0685da` | push to `main` | 1 | success | 696 s |

**Not green on the first attempt.** Attempt 1 of run 47225091072 failed in job
`backend (JVM) · catalog / quality`, step `Dependency audit (osv-scanner)`: deps.dev returned
`rpc error: code = Unavailable` while the Maven dependency graph was resolved, and the scanner
exited 127. The gate failed closed, which is the correct behaviour for an audit that could not
look. The code was identical to the green `8757558`. One re-run of the failed job passed
(attempt 2). Both attempts are kept in
[`runs-catalog-pr-final.json`](data/runs-catalog-pr-final.json), and `pilot-evidence.py runs`
reads that SHA as NOT GREEN by design: a flaky pass after a red attempt does not erase the
red. The `main` collection ([`runs-catalog-main.json`](data/runs-catalog-main.json)) holds the
same two attempts plus the push run, and therefore also reads NOT GREEN.

The push run on `main` is green. Two of its jobs (`commit-lint` and `linear history`)
concluded `success` without doing anything: on a push they print "not a PR - skipping". They
are recorded as no-ops (`noop` in the data), not as proof that commits were linted.

### AC-1.3: sessions, cost, time

From [`sessions-catalog.json`](data/sessions-catalog.json). Cost is the final cumulative
`total_cost_usd` of the one session chain (SA-2:
[ADR](../adr/20261203-headless-session-cost-accounting.md)); duration and turns are sums over
invocations.

| Invocation | Chain | Cumulative cost after it | Duration | Turns |
|---|---|---|---|---|
| catalog-1 | S1 | $0.87 | 180,636 ms | 18 |
| catalog-3 | S1 | $6.99 | 1,002,910 ms | 6 |
| catalog-4 | S1 | $13.51 | 1,998,160 ms | 18 |
| catalog-5 | S1 | $18.72 | 252,088 ms | 8 |
| catalog-6 | S1 | $24.84 | 1,068,559 ms | 73 |
| **Total** | 1 chain | **$24.84** | **4,502,353 ms** | **123** |

Invocation `catalog-2` is not in the table. The harness killed it at its 600 s background
limit (a timeout of the driver, not of the session), so its JSON is empty. Its cost is inside
the chain's final cumulative value, but its duration, about 600 s of wall time, is in no
record. The catalog wall time above is therefore a lower bound, and its turns are too
(`decisions.md`, T7).

## US-2: a second, contrasting preset

Project `services/storefront` (hono-react: all-TypeScript, pnpm, Vitest and Stryker, project
rigor production). Feature `20261204-cart-item-count-badge` at rigor mvp (spec, tasks,
implement, QE-light, done). Pilot base `f0685da`, plugin 2.78.1.

### AC-2.1: gate evidence

From [`feature-storefront.json`](data/feature-storefront.json) (tier mvp): status `done`, QE
PASS, `ok` true. The mvp tier has no security review and no eval, so those fields are empty
by design, not missing.

### CI runs (AC-1.2 applied to storefront)

The feature reached `main` by fast-forward (H5, `f0685da` to `e73acf8`).

| Run | SHA | Event | Conclusion | Failing job and step |
|---|---|---|---|---|
| [47285388888](https://github.com/matteocodogno/wellforge-pilots/actions/runs/47285388888) | `47c7d42` | pull_request | **failure** | `backend mutation testing · storefront / mutation`, step `Report, and the threshold at production` |
| [47287161694](https://github.com/matteocodogno/wellforge-pilots/actions/runs/47287161694) | `1c53e0d` | pull_request | **failure** (610 s) | job `Backend quality · storefront / quality`, step `Tests + coverage`: a test that inherited `NODE_ENV` failed in CI only (cause from `decisions.md`); collected in [`runs-storefront-pr-1c53e0d.json`](data/runs-storefront-pr-1c53e0d.json) |
| [47299523579](https://github.com/matteocodogno/wellforge-pilots/actions/runs/47299523579) | `e73acf8` | pull_request | success (561 s) | none |
| [47300941507](https://github.com/matteocodogno/wellforge-pilots/actions/runs/47300941507) | `e73acf8` | push to `main` | success (812 s) | none |

What the two reds were:

- **Run 47285388888, the mutation gate (not a flake).** Backend mutation on changed lines was
  43.3%, against the 60% threshold. The pilot's CI enforces the project's rigor (production),
  not the feature's (mvp), so a feature the spec ran at mvp was gated at production. It was
  fixed by writing tests (PGlite-backed, no gate change: 94.5% locally), which is the
  intended response to a mutation failure. See the finding below: the template applies
  project rigor to mvp features.
- **Run 47287161694, an environment-dependent test.** After the mutation fix, a new test that
  inherited `NODE_ENV` from the runner passed locally and failed in CI. It was fixed in fix
  round 3, which the maintainer approved.

The push run's `commit-lint` and `linear history` jobs are no-ops on a push, as for catalog
([`runs-storefront-main.json`](data/runs-storefront-main.json)).

### Sessions

From [`sessions-storefront.json`](data/sessions-storefront.json): one chain, three
invocations.

| Invocation | Chain | Cumulative cost after it | Duration | Turns |
|---|---|---|---|---|
| storefront-1 | S1 | $0.99 | 136,606 ms | 21 |
| storefront-2 | S1 | $6.05 | 936,421 ms | 89 |
| storefront-3 | S1 | $8.10 | 532,727 ms | 35 |
| **Total** | 1 chain | **$8.10** | **1,605,754 ms** | **145** |

## US-3: each blocking gate goes red for the defect it claims to catch

Method: one throwaway branch per defect on `matteocodogno/wellforge-pilots`, opened as a
draft PR against `main`, pre-flighted locally with the gate's own tool, then frozen. Each PR was
closed unmerged and its branch deleted. `main` was `e73acf8` before and after (`decisions.md`,
T10 and T11). No gate threshold, allowlist or workflow was changed (AC-3.4): case branches
touch only the planned source or manifest files.

### Pilot branch policy (SA-1)

On 2026-12-03 and 2026-12-04, before the change
([`pilot-protection-before.json`](data/pilot-protection-before.json)): `main` was not
protected (branch protection read 404, rulesets read empty) and `allow_merge_commit` was true.
A failing check blocked nothing, and a draft cannot be merged whether red or green, so "the PR
cannot merge" would have proved nothing.

After ([`pilot-protection-after.json`](data/pilot-protection-after.json)), applied by the
maintainer by hand in the GitHub UI as ruleset `main-policy`: enforcement active on the
default branch; deletion restricted, force pushes blocked, linear history required, and 16
required status checks (the catalog and storefront gate jobs plus the floor jobs; the UI-slop
check is excluded); `allow_merge_commit` false. The repository admin role keeps bypass, so the
owner's fast-forward pushes still go in, and no review is required. AC-3.1 was reworded to
"the failing check is a required status check on `main`" (SA-1,
[ADR](../adr/20261203-pilot-branch-policy.md)).

### The cases

From [`cases.json`](data/cases.json). Every row: job concluded `failure` at the expected
step; the check is required; PR closed, not merged.

| Case | Defect | Project | PR | Run | Job | Failed step | Required | Verdict |
|---|---|---|---|---|---|---|---|---|
| 1a | four catalog test classes removed: line coverage 95.8% to 74.5% | catalog | #3 | [47315640677](https://github.com/matteocodogno/wellforge-pilots/actions/runs/47315640677) | `backend (JVM) · catalog / quality` | Enforce coverage | yes | RED |
| 1b | two storefront backend test files removed: lines 98.9% to 58.4% | storefront | #4 | [47315654607](https://github.com/matteocodogno/wellforge-pilots/actions/runs/47315654607) | `Backend quality · storefront / quality` | Tests + coverage | yes | RED |
| 2 | random 40-character base62 value in an `api_key` assignment, generic-api-key shape, not allowlisted | catalog (all 7 workflows went red) | #11 | [47317479542](https://github.com/matteocodogno/wellforge-pilots/actions/runs/47317479542) | `security floor (secrets) · catalog / secret scan (betterleaks)` | Secret scan (betterleaks) | yes | RED |
| 3a | `commons-collections` 3.2.1 added (GHSA-fjq5-5j5f-mvxh, critical) | catalog (Maven) | #5 | [47315666994](https://github.com/matteocodogno/wellforge-pilots/actions/runs/47315666994) | `backend (JVM) · catalog / quality` | Dependency audit (osv-scanner) | yes | RED |
| 3b | `minimist` 1.2.5 pinned (GHSA-xvch-5gv4-984h, critical) with its lockfile | storefront (pnpm) | #6 | [47315677125](https://github.com/matteocodogno/wellforge-pilots/actions/runs/47315677125) | `Backend quality · storefront / quality` | Dependency audit (fail on high+) | yes | RED |
| 4a | wildcard import added | catalog | #7 | [47315689203](https://github.com/matteocodogno/wellforge-pilots/actions/runs/47315689203) | `backend (JVM) · catalog / quality` | Lint (ktlint) | yes | RED |
| 4b | `debugger` statement added | storefront | #8 | [47315700156](https://github.com/matteocodogno/wellforge-pilots/actions/runs/47315700156) | `Backend quality · storefront / quality` | Lint | yes | RED |
| 5 | one commit with the message `updated readme` | catalog | #9 | [47315715955](https://github.com/matteocodogno/wellforge-pilots/actions/runs/47315715955) | `commit messages (Conventional Commits) · catalog / commit-lint` | Lint commit messages in the PR | yes | RED |
| 5 (storefront record) | same commit, storefront workflow | storefront | #9 | [47315715677](https://github.com/matteocodogno/wellforge-pilots/actions/runs/47315715677) | `commit messages (Conventional Commits) · storefront / commit-lint` | Lint commit messages in the PR | yes | RED |
| 6 | PR branch of 3 commits ending in a `--no-ff` merge commit | catalog | #10 | [47315727973](https://github.com/matteocodogno/wellforge-pilots/actions/runs/47315727973) | `linear history (no merge commits) · catalog / linear history (no merge commits)` | Assert no merge commits in the PR range | yes | RED |

The log line that names each defect (ANSI and timestamps stripped, first match kept):

```
1a  ##[error]line coverage 74.5% is below the WellForge gate (80.0%)
1b  ERROR: Coverage for lines (58.42%) does not meet global threshold (80%)
2   10:36AM WRN leaks found: 1
3a  | https://osv.dev/GHSA-fjq5-5j5f-mvxh | 9.8  | Maven     | commons-collections:commons-collections | 3.2.1   | 3.2.2         | pom.xml |
3b  │ critical            │ Prototype Pollution in minimist                        │
4a  [ERROR] src/main/kotlin/com/example/catalog/common/web/GlobalExceptionHandler.kt:9:1: Wildcard import
4b  src/app.ts:8:3 lint/suspicious/noDebugger  FIXABLE
5   ##[error]0e32813 updated readme
5-st ##[error]0e32813 updated readme
6   ##[error]merge commit 14a4ebc chore(pilot): merge side branch (WF-003 linear-history case)
```

Notes on what the table does and does not show:

- **Case 2's log line carries a count only.** CI runs betterleaks with `--redact` and without
  `-v`, so the job log says `leaks found: 1` and not which rule fired. The rule
  (`generic-api-key`, file and line, value redacted) comes from the local pre-flight with the
  same pinned betterleaks v1.9.0 and the gates-v23 configuration. The CI evidence is that the
  job went red at the secret-scan step; the rule attribution is local.
- **Case 2 turned all seven workflows red**, not one, because the scan walks the whole
  history of the shared repository. It is recorded on the catalog job. GitHub push protection
  did not trigger.
- **The planted value still exists in two places.** It survives only in a local commit
  (`fd84bb3`, on a local branch the guard hook refused to force-delete, left for the
  maintainer) and in GitHub's `refs/pull/11/head`, which a closed PR keeps. It was a random
  fake and never a real credential. Zero hits were found in the WF-003 worktree, the audit
  logs and `/tmp`.
- Case 5 is one commit on one PR and is recorded twice, because the commit-lint check exists
  per project. It is one defect, two records.
- **Every one of the 10 records was red at the expected step.** No record is a finding. A case
  that had not gone red would have been kept as a finding, never rewritten until it passed
  (AC-3.3).

## US-4: upgrades proven, not inferred from commit titles

### AC-4.1: scratch upgrades

From [`upgrade-scratch.json`](data/upgrade-scratch.json): a fresh generation of each preset at
template v1.1.0 (`copier 9.19.1`), then `copier update` to v1.1.2, the current template tag.
The scratch directories are kept in the audit logs for inspection.

```
copier copy --defaults --trust --vcs-ref v1.1.0 --data preset=spring-kotlin-react --data repo_path=services/catalog --data project_slug=catalog --data rigor=production ...
copier update --defaults --trust --skip-answered --vcs-ref v1.1.2 --answers-file services/catalog/.copier-answers.yml

copier copy --defaults --trust --vcs-ref v1.1.0 --data preset=hono-react --data repo_path=services/storefront --data project_slug=storefront --data rigor=production ...
copier update --defaults --trust --skip-answered --vcs-ref v1.1.2 --answers-file services/storefront/.copier-answers.yml
```

| Preset | Files changed | Conflict markers | `.rej` files | Local gate tasks (all rc 0) |
|---|---|---|---|---|
| spring-kotlin-react | 6: `.copier-answers.yml`, `.forge/manifest.json`, `.gitignore`, `.wellforge/worktree-id.sh`, `README.md`, `mise.toml` | 0 | 0 | frontend install, lint, test, build; backend install, lint, test, build (8 of 8) |
| hono-react | the same 6 files | 0 | 0 | install, lint, test, build (4 of 4) |

The data shows `gates_ref` unchanged (`gates-v22`) before and after in both scratches: the
update was run with `--skip-answered`, which keeps recorded answers, so this proves the
template step, not a move to a newer gates tag. The gates tag moves in the pilot's own
upgrade commits below.

### AC-4.2: the pilot's own upgrade commits and the run that followed each

From [`upgrades.json`](data/upgrades.json) (`pilot-evidence.py upgrades`, read-only API): the
earliest push run containing each commit, with every run on that SHA.

| Commit | Title | Following SHA | Project's quality run | Other runs on that SHA |
|---|---|---|---|---|
| `f134597` | chore(catalog): update to template v1.1.1, gates-v22 | `4076f69` | [46608802521](https://github.com/matteocodogno/wellforge-pilots/actions/runs/46608802521), success | 6 other quality runs, success; **6 heartbeat runs `startup_failure`** |
| `7eb51f7` | chore(storefront): update to template v1.1.1, gates-v22 | `4076f69` | [46608802158](https://github.com/matteocodogno/wellforge-pilots/actions/runs/46608802158), success | as above |
| `2189a61` | chore(catalog): update to template v1.1.2, gates-v23 | `d00ae5c` | [46627418668](https://github.com/matteocodogno/wellforge-pilots/actions/runs/46627418668), success | 6 other quality runs, success; 6 heartbeat runs, success |
| `5fdd760` | chore(storefront): update to template v1.1.2, gates-v23 | `d00ae5c` | [46627418593](https://github.com/matteocodogno/wellforge-pilots/actions/runs/46627418593), success | as above |

**Not green at v1.1.1.** At `4076f69` every manual heartbeat dispatch ended in
`startup_failure` (catalog [46610431565](https://github.com/matteocodogno/wellforge-pilots/actions/runs/46610431565),
inventory [46610438168](https://github.com/matteocodogno/wellforge-pilots/actions/runs/46610438168),
pricing [46610444452](https://github.com/matteocodogno/wellforge-pilots/actions/runs/46610444452),
shipping [46610450832](https://github.com/matteocodogno/wellforge-pilots/actions/runs/46610450832),
storefront [46610456105](https://github.com/matteocodogno/wellforge-pilots/actions/runs/46610456105),
platform [46610462173](https://github.com/matteocodogno/wellforge-pilots/actions/runs/46610462173)),
while the quality runs on the same SHA were green. After the v1.1.2 upgrades the same six
dispatches succeeded (catalog [46628393760](https://github.com/matteocodogno/wellforge-pilots/actions/runs/46628393760),
storefront [46628416156](https://github.com/matteocodogno/wellforge-pilots/actions/runs/46628416156)
and the four others in the data file). This record does not establish the cause of the
`startup_failure`; it establishes that the quality gates were green and the heartbeat
workflows were not, at that SHA, and that v1.1.2 was followed by green heartbeats.

## US-5: a release candidate has a checklist, and the formula doubt is settled

### AC-5.1, AC-5.2, AC-5.4: the checklist and its pin

[`docs/RELEASING.md`](../RELEASING.md) has `Every series` plus one section each for template,
gates, plugin and cli. Each section links the existing rule in `VERSIONING.md` or
`RELEASING-CLI.md` instead of restating it, and lists the tree check (`mise run check:full`),
CI on HEAD and the pilot's CI on the candidate ref (template and gates) or an explicit
"not applicable" with its reason (plugin and cli). The cli section requires the `formula`
job to conclude `success` on the candidate SHA, plus RELEASING-CLI's sha and package smoke
steps. [`scripts/tests/releasing-doc.test.py`](../../scripts/tests/releasing-doc.test.py)
pins the page to the code: every command, script, flag and anchor it names must resolve, and
six mutated copies each fail, including "cli section without formula"
([ADR](../adr/20261203-release-checklist-pinned-by-test.md)). It runs in
`scripts/check-all.sh` and in CI's `hook-fixtures` job.

### AC-5.3: how a failed `continue-on-error` job reaches `release-guard`

Observed on throwaway branches of `matteocodogno/wellforge` using an ubuntu stand-in for the
formula job (`continue-on-error`, a step that exits 1) fed to the same guard, dispatched via
`workflow_dispatch`. Data: [`guard-observation.json`](data/guard-observation.json) and
[`guard-observation-fix.json`](data/guard-observation-fix.json).

| | H1: the guard as it was | H1b: the guard after the fix |
|---|---|---|
| Run | [47167993493](https://github.com/matteocodogno/wellforge/actions/runs/47167993493) | [47175310794](https://github.com/matteocodogno/wellforge/actions/runs/47175310794) |
| Branch and SHA | `wf003-guard-observe`, `f1a5fbc` | `wf003-guard-fix-observe`, `530664c` |
| `formula` job, per the API | failure | failure |
| `formula` result, in the guard's `needs` | **success** | **success** |
| Guard line | `formula                success` | `formula                success   <== NOT GREEN (success without its completion output)` |
| Guard job | **success** | failure |
| Decision | the guard is blind | the guard catches it through the completion output |

`continue-on-error` rewrites the job's result to `success` for anything that reads `needs`, so
the guard would have let a `cli-v*` tag through over a failed formula job. The fix (ADR
[guard reads the formula's completion output](../adr/20261203-guard-reads-formula-completion-output.md)):
the formula job's last step sets an output `completed`, and the guard requires it. A
`success` without `completed == true` fails on every ref, with regression cases in
`scripts/tests/release-guard.test.py`. The first observed run is a red finding about the
repository itself: until WF-003 the guard did not do what `VERSIONING.md` said it did, and
`VERSIONING.md` had two sentences claiming it read the real result, now rewritten. Both
throwaway branches were deleted on the remote; the local branches were left in place because
the guard hook refuses a force delete.

## Comparison (AC-2.2): cost, duration and turns per tier

From [`sessions-catalog.json`](data/sessions-catalog.json),
[`sessions-storefront.json`](data/sessions-storefront.json) and
[`sessions-b01.json`](data/sessions-b01.json), all computed with one command
(`pilot-evidence.py sessions`): cost is the final cumulative value of each session chain;
duration and turns are summed over invocations. B-01's rows are the per-tier invocation
groups of its single combined record (spike: one chain, mvp: chain S2, production: chain S3);
B-01 ran plugin 2.74.1, WF-003 plugin 2.78.1.

| Run | Stack | Tier | Chains | Invocations | Cost | Duration (sum) | Turns |
|---|---|---|---|---|---|---|---|
| WF-003 catalog | spring-kotlin-react | production | 1 | 5 (plus one killed, uncounted) | $24.84 | 4,502,353 ms (75.0 min, lower bound) | 123 |
| WF-003 storefront | hono-react | mvp | 1 | 3 | $8.10 | 1,605,754 ms (26.8 min) | 145 |
| B-01 spike (shipping) | go-service | spike | 1 | 1 | $0.54 | 71,830 ms (1.2 min) | 18 |
| B-01 mvp (inventory) | python-django | mvp | 1 | 4 | $3.42 | 330,257 ms (5.5 min) | 42 |
| B-01 production (notes) | adopted Express | production | 1 | 4 | $6.23 | 1,124,073 ms (18.7 min) | 47 |
| B-01 all tiers | mixed | spike, mvp, production | 3 | 9 | $10.19 | 1,526,160 ms (25.4 min) | 107 |

What the numbers say, and what they do not:

- **Production on the representative stack cost 3.99 times B-01's production feature** ($24.84
  against $6.23) and took 4.0 times as long in summed wall time (4,502,353 ms against
  1,124,073 ms), for 123 turns against 47. Those two flows differ in more than the stack: the
  catalog feature spans backend and frontend and went through QE BLOCKED rounds; the B-01
  production feature ran on a different, adopted stack and was a different feature.
- **The mvp storefront flow cost 2.37 times B-01's mvp feature** ($8.10 against $3.42), with
  145 turns against 42. Its CI-driven fix rounds (mutation and `NODE_ENV`, see US-2) are in
  those figures.
- **The mvp flow on storefront took 26.8 minutes, the production flow on catalog 75.0**, so
  across the two WF-003 flows production cost 3.07 times mvp. That ratio mixes the stack and
  the feature size with the tier and is not a measurement of rigor alone.
- Sessions ran across pilots with different plugin versions and different features. These are
  one-off observations (n = 1 per row), not averages, and no confidence is claimed.
- Totals with the budget are below under cost accounting, outside this section.

## Cost accounting and budget

`total_cost_usd` is cumulative across `--resume`: B-01's own files show it rising 0.68 to
2.27 to 2.86 to 3.42 inside one session. Summing the per-invocation values would count the
same dollars repeatedly (B-01 mvp would read $9.22), so the evidence takes each chain's final
value (SA-2). Every raw per-invocation value stays in the data files, so either reading can be
recomputed.

The plan capped the flows at $6 per invocation and $15 in total. At the catalog checkpoint G2
the maintainer raised the budget to $35 in total and $10 per invocation (option A). Actual
spend: $24.84 for catalog and $8.10 for storefront, $32.94 as the sum of the two rounded
figures (the unrounded finals, 24.8385 and 8.0959, add to 32.9344, which is 32.93 to the
cent). It stayed under the raised cap and over the original one by a factor of 2.2. The
spec's original estimate of $8 to $15 for both flows was too low.

## Measurement harness

Every flow was run by `audit-logs/WF-003/run.sh`, a parameterised copy of `audit-logs/B-01/run.sh`
kept outside any repository (it holds workstation paths and a permission list; the plan
rejected committing it). Its final state has the sha256

`229471d91c08b39daff91f5f120505eacf192d69607a47de6e721d8998bc02c2`

The claude flags are: `-p <prompt>`, `--resume <session>` on resumed invocations only,
`--plugin-dir` (the 2.78.1 plugin), `--settings '{"enabledPlugins":{"wellforge@synced":false}}'`
(so the synced copy of the plugin does not also load), `--permission-mode acceptEdits`,
`--add-dir` for the pilots worktree and the plugin, `--max-budget-usd`, `--allowedTools <list>`
and `--output-format json`. OTel telemetry is exported to a local sink.

What differs from B-01's `run.sh`:

- **Paths are variables** (`WF_PILOTS`, `WF_PLUGIN`, `WF_VENV`, `WF_LOG`) instead of the stale
  hard-coded checkout and plugin 2.74.1 that B-01 used.
- **`--max-budget-usd "$WF_BUDGET_USD"`** is added, per invocation (the cap was raised, see
  [Cost accounting and budget](#cost-accounting-and-budget)).
- **A preflight** refuses to run unless the pilots worktree descends from `origin/main` and the
  plugin version is the expected one (`--preflight-only` runs it alone).
- **Permissions added mid-flow on 2026-12-03, with the maintainer's approval**, after
  headless sessions were refused them: `gh pr view` and `gh pr checks`, `curl` to
  `http://localhost` only, the Playwright MCP server, and `run-mutation.sh` by path
  (`sh`, `bash` and direct) next to B-01's `mutation-report.py`. The plan had said the
  permission list would stay as B-01's; it did not, so the two measurements differ in what the
  sessions were allowed to do, not only in budget and paths.

The sha256 is the file at the end of the flows. Invocations made before the permission edit ran
the earlier, narrower list.

## Findings and follow-ups

Each row is a defect or a gap this work surfaced, with the action that routes it. None of
the follow-ups below has been filed as an issue yet: the work ran without external side
effects on the wellforge repository, so the maintainer opens them. The guard row is the one
that was fixed inside WF-003.

| Finding | Where | Evidence | Routing |
|---|---|---|---|
| FINDING F1: in the spring-kotlin-react template, `package-info.java` under `src/main/java` is never compiled, so Spring Modulith module boundaries are not enforced | `templates/spring-kotlin-react` | observed on the catalog flow | follow-up: a spec against the template to declare modules in a compiled location and add a `ModularityTest` case that fails on a boundary violation |
| FINDING F2: the template's pom pins `mockk` 1.13.14 as a Maven stub; the Maven artifact must be `mockk-jvm` | `templates/spring-kotlin-react/template/{{ repo_path }}/backend/pom.xml.jinja` line 174 | observed on the catalog flow | follow-up: change the artifact to `mockk-jvm` in the template and cut the next template release |
| FINDING F3: a headless session renamed a dated spec directory to `001-`, breaking the `YYYYMMDD-slug` convention | plugin (spec-driven commands) | observed in a pilot flow | follow-up: a plugin fix and a guard rule that rejects non-dated spec directory names |
| FINDING F4: the template's CI applies the project rigor (production) to an mvp feature, so storefront's mvp feature failed the production mutation threshold | templates (quality workflow wiring) | run 47285388888, 43.3% against 60% | follow-up: decide in a spec whether the gate reads the feature's rigor or the project's; no threshold changes in the meantime |
| FINDING F5: with per-project path filtering, a project's required checks get a different name when they are skipped on a PR that does not touch it (`backend (JVM) · catalog` instead of `... / quality`), so they stay "expected" on unrelated PRs | templates, quality workflow | T9 policy rollout (`decisions.md`) | follow-up: an always-running aggregate gate job per project, required instead of the per-job names; the pilot owner bypasses as admin meanwhile |
| FINDING F6: osv-scanner fails closed on deps.dev outages: correct for an audit that could not look, but transient and indistinguishable from a real finding in the check list | gates (security floor, dependency audit) | run 47225091072 attempt 1 | follow-up: document the re-run rule in RELEASING.md and consider a bounded retry in the gate, by PR to the central `gates/` repo |
| FINDING F7: the mutation gate cannot see DB-backed tests, so a feature whose tests use a real database scores low while being tested | gates (mutation) | storefront run 47285388888 | follow-up: a note in the template's test guidance and a spec on in-memory or PGlite-style test doubles; no gate change here |
| FINDING F8 (fixed in WF-003): `release-guard` read `success` for a failed `continue-on-error` formula job and would have let a `cli-v*` tag through | `.github/workflows/ci.yml` | run 47167993493 | follow-up: none open; fixed and observed red in run 47175310794, see the ADR on the completion output |

## Known limitations

- **n = 1 per figure.** One flow per stack and tier, one CI run per negative case. This shows
  the path works and what it cost once, not a distribution.
- **Headless sessions had no `.claude/` project glossary**, so the domain-modeling step ran
  without the glossary an interactive project would have. The domain terms in the pilot
  features were not stress-tested against one.
- **The curl permission prompt.** The QE re-run's `curl` form still raised a permission
  prompt in a headless session even with narrow `curl` permissions to `localhost` in
  `run.sh`; the session used the browser tools for its smoke requests instead. Smoke
  coverage there is the browser's, not `curl`'s.
- **A killed invocation.** `catalog-2`'s duration is lost (see US-1). Wall time and turns for
  catalog are lower bounds; its cost is included in the chain's final figure.
- **The budget was raised mid-flow**, from $15 to $35, by the maintainer. The figures are what
  the flows cost with that room, not what they cost under the original cap.
- **The QE BLOCKED rounds are not in the data.** The feature data records the final verdict
  only. The rounds, their reasons and the fix rounds are in each feature's
  `qe-report.md` in the pilots repository, which is not copied here.
- **Not every blocking gate was shown red.** The negative cases (US-3) exercised six
  categories: coverage, secret scan, dependency audit, lint, commit-lint and linear history.
  These blocking gates had **no negative case**: the type check, the Semgrep SAST scan
  (`--error --severity ERROR`), a failing test as a gate in its own right, and mutation. The
  mutation gate went red once, by accident, on storefront (run 47285388888, F7), which shows
  it can fail but is not a planted-defect case. Run 47287161694 failed on a test, but it was
  an environment-dependent test found by CI, not a planted one. "Gate X blocks" is a claim
  about the other categories only where this page shows it red.
- **Case 2's rule is attributed locally**, and its planted value persists in a local commit and
  in `refs/pull/11/head` on GitHub (see US-3).
- **The pilot `main` is protected by a ruleset the maintainer can bypass.** That is
  deliberate (fast-forward pushes by the single maintainer; no review required, as B-08
  decided for wellforge). It also means required checks that stay "expected" on unrelated PRs
  (F5) are bypassed by the owner rather than satisfied.
- **Scratch upgrades prove the template step, not the gates bump** (US-4), and the heartbeat
  `startup_failure` at `4076f69` has no recorded cause.
- **The formula doubt was observed on an ubuntu stand-in**, not on a real macOS formula run.
  How GitHub reports a failed `continue-on-error` job's result does not depend on the runner
  OS, but a macOS run was not made.
- **Both features are small.** Neither exercises the larger paths (multi-service features,
  migrations on an existing schema, a long-running refactor).
- **Nothing here is a release.** A release follows [`docs/RELEASING.md`](../RELEASING.md)
  with its own named approval.
