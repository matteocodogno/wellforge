---
spec: 20261203
status: approved
approved: 2026-12-03
---

# Plan: Pilot and release readiness (WF-003): finish Phase 7 with evidence

> **Spec amendments SA-1 (Option A) and SA-2 were applied to spec.md on 2026-12-03, with the
> plan's approval. I-1 and I-2 are accepted as written.**

## Spec amendments proposed (drift rule)

**SA-1: "the PR cannot merge" (AC-3.1) cannot be observed on today's pilot repository.**
Checked read-only on 2026-12-03:
`gh api repos/matteocodogno/wellforge-pilots/branches/main/protection` returns `404 Branch not
protected`, and `…/rulesets` returns `[]`. The repo has `allow_merge_commit: true`. A failing
check therefore blocks nothing. The case PRs are also drafts, and GitHub refuses to merge any
draft, so "cannot merge" would hold for every PR whether its gate was red or green. The pilot
is also missing the policy that `wellforge-plugin/skills/connections/references/github.md`
§2–3 prescribes for every WellForge repo (`allow_merge_commit=false`,
`required_linear_history`, required status checks).
- **Option A (recommended):** add approval **2b**: "apply the connections-skill policy to
  wellforge-pilots `main` before US-3". That means `allow_merge_commit=false`,
  `required_linear_history: true`, and required status checks covering the catalog and
  storefront gate jobs plus the three floor jobs. Keep `enforce_admins: false` and require
  no review, as B-08 decided for wellforge, so the owner's fast-forward pushes in US-1 and
  US-2 still go in. Reword AC-3.1's "cannot merge" as: *the failing check is a required
  status check on `main`*. That is observable on a draft PR. It does not touch any central
  gate configuration, so AC-3.4 still holds.
- **Option B:** reword "cannot merge" as *the PR's check rollup is failing*. Record "pilot
  `main` is unprotected" under known limitations, and file it as a pilot finding.

**SA-2: AC-1.3's "the sums of those values" double-counts cost across `--resume`.**
B-01's own files show it. `run-mvp-1..4.json` share one `session_id`, and `total_cost_usd`
rises 0.68 → 2.27 → 2.86 → 3.42; `run-prod-1..4` rise 0.91 → 6.23. Each resumed invocation
reports the cumulative cost of the session, and `modelUsage` is cumulative too. `duration_ms`
and `num_turns` are per invocation (69940, 53824, 106662, 99831 ms). The spec's own B-01
figures ($3.42, $6.23) are the final values, not sums. Summing would give $9.22 and $13.72.
- **Proposed wording:** *cost = the sum, over distinct sessions, of each session's final
  `total_cost_usd`; wall time and turns = the sums over invocations of `duration_ms` and
  `num_turns`.* The evidence keeps every raw value, so either reading can be recomputed.

**Interpretations (no amendment needed; please confirm):**
- **I-1 (AC-1.2, "every workflow of catalog on that SHA"):** this means the workflows that a
  push triggers on that SHA whose name ends in `· catalog`, which today is `quality-catalog`.
  `heartbeat-catalog.yml` runs only on `schedule` and `workflow_dispatch`, so it is not
  dispatched. Dispatching it would be another external step.
- **I-2 (AC-5.1, "each lists … the pilot's CI green on the candidate gates/template ref"):**
  the template and gates sections carry the pilot step. The plugin and cli sections each
  carry an explicit line, "Pilot CI: not applicable — <reason>". The pilot's CI consumes
  only the template output and `gates-vN`, never the plugin or the CLI.

## Architecture

The work produces evidence and a checklist. It has three parts:

1. **Two new repository artefacts, each with a test.**
   - `scripts/pilot-evidence.py` turns GitHub API data, session JSONs and pilot spec folders
     into markdown, plus allowlisted JSON.
   - `docs/RELEASING.md` is pinned by `scripts/tests/releasing-doc.test.py`.
2. **A measured campaign** that runs outside this repo:
   - two headless feature flows in the pilot;
   - nine negative-test draft PRs plus one secret case;
   - two scratch upgrades;
   - one dispatched CI run on a wellforge branch.
3. **One record and the bookkeeping updates** (`docs/pilot/EVIDENCE.md` + `docs/pilot/data/`).

The only path where behaviour might change is a release-guard fix in `ci.yml`. It happens
only if AC-5.3 observes `success`.

**Components touched (groma ids, checked against source):**
- `self-ci-workflow` (`.github/workflows/ci.yml`): two `run:` lines in the `hook-fixtures`
  job, plus the conditional guard fix.
- `check-all-script` (`scripts/check-all.sh`): one required-suite name.
- `release-cli-script`: no change, only referenced.
- New and unmapped: `scripts/pilot-evidence.py`, `docs/RELEASING.md`, `docs/pilot/`.

Groma finding (not edited): `scripts/release.sh`, the `mise run release:<series>` entry
point, has no component in group `repo-release-and-ci-release-path`. Only `release-cli-script`
is there, and `release-guard` exists only as part of `self-ci-workflow`.

No change to:
- `wellforge-plugin/` or `wellforge-codex-plugin/`;
- `gates/` or any reusable `quality-*` / `security-floor` / `commit-lint` / `linear-history`
  workflow;
- `scripts/wellforge` or the Formula.

### Working copies (CLAUDE.md: one worktree per activity, never the main checkout)

| Path | From | Purpose |
|---|---|---|
| `repos/wellforge-wf003` | branch `wf003-pilot-readiness` | all wellforge commits of WF-003 |
| `repos/wellforge-plugin-v2781` | `git -C repos/wellforge worktree add --detach ../wellforge-plugin-v2781 plugin-v2.78.1` | the plugin under test, pinned |
| `repos/wellforge-pilots-wf003` | `git -C repos/wellforge-pilots worktree add -b wf003-features ../wellforge-pilots-wf003 origin/main` | US-1 and US-2 flows |
| `repos/wellforge-pilots-wf003-neg` | same, `-b wf003-neg-base` | US-3 case branches |
| `audit-logs/WF-003/` | new (workspace, **not** in any repo) | run.sh, raw session JSON, OTel spool, pre-flight and upgrade transcripts |

`repos/wellforge-pilots-v111` stays read-only.

### The measurement harness: B-01's `run.sh`, parameterised and not reinvented

B-01's `audit-logs/B-01/run.sh` cannot be reused as it is. **It is stale in three places:**
- It `cd`s into `repos/wellforge-pilots/$1`. That is the main checkout, at `ecdcf34`, 14
  commits behind `origin/main` (`d00ae5c`) and still on template v0.19.
- It loads `--plugin-dir repos/wellforge-monorepo/wellforge-plugin`, which is plugin
  **2.74.1** on branch `spec/monorepo-subdir`. The current release is 2.78.1.
- It takes the venv from `wellforge-monorepo/.venv`.

`audit-logs/WF-003/run.sh` is a copy of B-01's with only these changes:

```bash
# run.sh <project-dir> <name> <prompt> [resume-session-id]
: "${WF_PILOTS:=<workspace>/repos/wellforge-pilots-wf003}"
: "${WF_PLUGIN:=<workspace>/repos/wellforge-plugin-v2781/wellforge-plugin}"
: "${WF_VENV:=<workspace>/repos/wellforge-wf003/.venv}"
: "${WF_LOG:=<workspace>/audit-logs/WF-003}"
: "${WF_EXPECT_PLUGIN:=2.78.1}"
: "${WF_BUDGET_USD:=6}"            # per invocation; --max-budget-usd (print mode only)
# preflight: refuse to measure the wrong thing
git -C "$WF_PILOTS" merge-base --is-ancestor origin/main HEAD || { echo "pilot worktree not on origin/main"; exit 2; }
jq -e --arg v "$WF_EXPECT_PLUGIN" '.version==$v' "$WF_PLUGIN/.claude-plugin/plugin.json" >/dev/null || exit 2
# ...then B-01's body verbatim, with the four paths replaced by the variables above and
#    `--max-budget-usd "$WF_BUDGET_USD"` added. Same OTel env, same --settings, same
#    --permission-mode acceptEdits, same --allowedTools list, same --output-format json.
```

- Before the first session: `python3 $WF_PLUGIN/scripts/otel-sink.py ensure --spool
  $WF_LOG/otel`. B-01 used the same sink, and its allowlist already drops e-mail and account
  ids.
- EVIDENCE.md records run.sh's `sha256`, its flag set and a three-line diff summary against
  B-01's.
- **Rejected:** committing a parameterised `scripts/pilot-run.sh`. It is an operator harness
  that runs `claude -p --permission-mode acceptEdits` with a workstation-specific
  `--allowedTools`. In a public repo it would be a maintained security surface and would
  need tests, all for a measurement that runs twice.
- **Rejected:** a new harness. The spec says to reuse B-01's method.

**How the flows are split.** Each flow is split into invocations at the approval gates,
exactly as B-01 did:
- **catalog (production):** spec → [G1] → plan → [G2] → tasks, implement, QE, security,
  eval → done. Expect 3–5 invocations.
- **storefront (mvp):** spec → [G1] → tasks, implement, QE-light → done.

Every invocation is `--resume`d onto the flow's session, so each flow is **one session
chain** (SA-2). G1 and G2 are the pilot feature's own spec and plan approvals. They are
human checkpoints: the maintainer approves each one in the resume prompt, or delegates them
explicitly, as B-01 recorded (`approved_by: pilot operator (B-01; the owner delegated the
pilot features' gates)`). An agent never approves them.

The features (accepted at spec approval):
- catalog: "product search by name prefix", backend + frontend;
- storefront: "cart item count badge".

### Evidence collection: `scripts/pilot-evidence.py`

The script is one stdlib-only Python file, with pure functions (parse → rows → markdown)
kept separate from I/O. All GitHub access goes through `gh api`, called with list arguments
and never through a shell. `gh` owns authentication; the script never sees a token. The
subcommands are defined under *API contracts*.

**Rejected alternatives:**
- A bash + `jq` script. Seven subcommands with pagination, re-run attempts and log parsing
  are past what bash can test with fixtures.
- Calling the REST API with `urllib` and a token. That makes the script handle credentials
  for no gain.
- A test seam inside the script (an env var that swaps in fixtures). Tests put a fake `gh`
  first on `PATH` instead, the same black-box contract as `scripts/tests/wellforge.test.sh`.

### Where evidence lives (decision)

| What | Where | Why |
|---|---|---|
| The record (AC-6.1) | `docs/pilot/EVIDENCE.md` | human-readable, linked from PLAN.md, README and the site |
| Machine-readable data | `docs/pilot/data/*.json` (≈ tens of KB in total) | `--json` output of pilot-evidence.py; EVIDENCE.md tables can be re-rendered from it; `lint` enforces a key allowlist |
| Quoted log lines | inline in EVIDENCE.md and in the case JSON | GitHub expires Actions **logs** after 90 days on this repo's default; run metadata and URLs persist, the lines do not |
| Raw `run-*.json`, `.err`, OTel spool, job logs, transcripts | `audit-logs/WF-003/` only, never committed | `result` text quotes local paths (`/Users/<name>/…`); `.err` names the workstation's config files; Claude Code's OTel stream carries e-mail/account ids; size |

- **Rejected:** copying `audit-logs/B-01` and `audit-logs/WF-003` into the repo. They hold
  personal data, the public repo would carry it permanently, and they are large.
- **Rejected:** linking to GitHub only. The log lines would disappear within 90 days.
- B-01's figures enter the comparison (AC-2.2) as numbers that
  `pilot-evidence.py sessions` computes from `audit-logs/B-01/run-*.json`. One method
  produces both sides of the comparison.

### Negative-test matrix (US-3)

**Base.** Every case branch starts at `M0 = origin/main`, recorded *after* the US-1 and
US-2 pushes have finished their runs. Only `refs/heads/wf003-neg-*` are pushed. The
merge-case side branch is never pushed.

**Each case commit is Conventional,** for example
`test(catalog): drop GlobalExceptionHandlerTest (WF-003 negative case 1a)`. That way only
the target gate goes red. Exceptions: case 5, whose message is the defect, and case 6, which
adds a merge commit.

**Root-only cases.** Cases 2, 5 and 6 touch only files at the repo root. Each project's
`changes` job then reports `project=false`, and only the three floor jobs run in each of the
seven `quality-*.yml` workflows.

**Pre-flight (local, free, before any push).** Each mutation is run through the same tool
the CI step uses, on the case branch:
- `mise run backend:lint`, `mise run lint`;
- the JaCoCo/Vitest coverage commands;
- `osv-scanner scan source -r` at v2.5.1;
- `pnpm audit --prod --audit-level high`;
- `betterleaks git` with `gates/configs/betterleaks.toml` at `gates-v23`.

The pre-flight shows two things: the defect is present (as the gate's own tool measures it),
and every step *before* the target step still passes, so the job reaches it. Choosing the
mutation in pre-flight is legitimate. **Once a branch is pushed, the case is frozen** (AC-3.3):
no force-push and no new commit. A case whose pushed run is not red at the expected step
gets a FINDING row and a follow-up.

| # | Case | Project | Branch | Exact mutation (final form fixed by pre-flight) | Must fail: check-run name / step | Defect line expected in log |
|---|---|---|---|---|---|---|
| 1a | coverage | catalog | `wf003-neg-coverage-catalog` | `git rm services/catalog/backend/src/test/kotlin/com/example/catalog/common/web/GlobalExceptionHandlerTest.kt`; further test files from a pre-flight-ordered list until local JaCoCo line coverage is < 80 % | `backend (JVM) · catalog / quality`, step `Enforce coverage` | `::error::line coverage NN.N% is below the WellForge gate (80%)` |
| 1b | coverage | storefront | `wf003-neg-coverage-storefront` | `git rm services/storefront/backend/src/middleware/error-handler.test.ts`, same rule | `Backend quality · storefront / quality`, step `Tests + coverage` | Vitest `Coverage for lines (NN%) does not meet global threshold (80%)` |
| 2 | secret scan | (root; checked in catalog's workflow) | `wf003-neg-secret` | new root file `wf003-planted.txt` containing `api_key = "<40-char base62 random, generated at pre-flight, never a real key>"` | `security floor (secrets) · catalog / secret scan (betterleaks)` | betterleaks finding `RuleID: generic-api-key` (value redacted by `--redact`) |
| 3a | dependency audit (Maven) | catalog | `wf003-neg-audit-maven` | `services/catalog/backend/pom.xml`: add `commons-collections:commons-collections:3.2.1`, compile scope, unused (GHSA-fjq5-5j5f-mvxh / CVE-2015-7501). Pre-flight must show OSV severity CRITICAL, or it picks another known-critical artefact that does not clash with Spring Boot's managed versions | `backend (JVM) · catalog / quality`, step `Dependency audit (osv-scanner)` | osv-scanner row naming `commons-collections` and the GHSA id |
| 3b | dependency audit (pnpm) | storefront | `wf003-neg-audit-pnpm` | `services/storefront/backend/package.json` `dependencies`: `"minimist": "1.2.5"` (GHSA-xvch-5gv4-984h, critical; `--prod` audits only `dependencies`), then `pnpm install --lockfile-only` so `--frozen-lockfile` passes | `Backend quality · storefront / quality`, step `Dependency audit (fail on high+)` | `pnpm audit` row `critical … minimist` |
| 4a | lint | catalog | `wf003-neg-lint-catalog` | add an unused `import java.util.*` to the main source file declaring `GlobalExceptionHandler`. If pre-flight ktlint 3.2.0 does not flag it, use a stray `;` statement terminator (`standard:no-semi`) | `backend (JVM) · catalog / quality`, step `Lint (ktlint)` | ktlint `(standard:no-wildcard-imports)` or `(standard:no-semi)` |
| 4b | lint | storefront | `wf003-neg-lint-storefront` | add a `debugger;` statement inside an existing handler in `services/storefront/backend/src/app.ts` | `Backend quality · storefront / quality`, step `Lint` | Biome `lint/suspicious/noDebugger` |
| 5 | commit-lint | (root) | `wf003-neg-commitlint` | one commit appending a line to root `README.md`, message exactly `updated readme` | `commit messages (Conventional Commits) · catalog / commit-lint`, step `Lint commit messages in the PR` (fails in all 7 workflows; catalog and storefront recorded) | `::error::<sha7> updated readme` |
| 6 | linear-history | (root) | `wf003-neg-merge` | `git switch -c wf003-neg-merge M0`; commit A `docs(pilot): negative-test base (WF-003)` (root README line). `git switch -c wf003-neg-merge-side M0`; commit B `docs(pilot): negative-test side (WF-003)` (new root file `wf003-side.txt`). `git switch wf003-neg-merge && git merge --no-ff wf003-neg-merge-side -m "chore(pilot): merge side branch (WF-003 linear-history case)"` (`--no-ff` overrides any `merge.ff=only`). Push only `wf003-neg-merge` | `linear history (no merge commits) · catalog / linear history (no merge commits)` | `::error::merge commit <sha7> chore(pilot): merge side branch …` |

Pilots clone hooks: none are installed (`.git/hooks` does not exist), so case 5's message
reaches CI without `--no-verify`. The command still carries `--no-verify` as a guard.

**Step names.** The check-run names in the table are taken from the callers' job `name:`
fields (`quality-catalog.yml`, `quality-storefront.yml` at `d00ae5c`) and from the reusable
workflows' job names. pilot-evidence.py matches them by regex, so a rename shows up as a
FINDING (`job not found`). It never shows up as a pass.

**Opening and closing the PRs.**
- Open: `gh pr create --draft --repo matteocodogno/wellforge-pilots --base main --head <branch>
  --title "test(pilot): WF-003 negative case <#> — do not merge" --body "<case, expected job>"`.
- When the case's runs have completed:
  1. `scripts/pilot-evidence.py case …`;
  2. `gh pr close <n> --delete-branch`;
  3. `gh pr view <n> --json state,mergedAt` must show `CLOSED` and `null`.

**`main` stays untouched (AC-3.2).** Before the first case push and after the last close:
- `git ls-remote origin refs/heads/main` must equal `M0` both times;
- `git ls-remote origin 'refs/heads/wf003-neg-*'` must be empty.

**Order and isolation:**
1. Cases 1a, 1b, 3a, 3b, 4a, 4b, 5 and 6 run in parallel.
2. **Case 2 runs last and alone.** `betterleaks git .` walks the history of a
   `fetch-depth: 0` checkout. A pushed `wf003-neg-secret` branch is then a remote-tracking
   ref in every other run's checkout. If the scan covers all refs, every concurrent pilot
   run would go red. Pre-flight checks this locally (a scratch clone where the planted branch
   exists only as `origin/wf003-neg-secret`), and the answer is recorded either way.
3. The case 2 branch is deleted as soon as its run concludes.
4. `refs/pull/N/head` survives on GitHub but is not fetched by `actions/checkout`. The value
   is fake and stays fake. EVIDENCE.md describes its shape and never quotes it, because
   wellforge's own CI must not scan a credential-shaped string.

If GitHub push protection rejects the case 2 push, that is recorded as an observation. The
push-protection bypass is **not** used without a separate human decision.

### Upgrade evidence (US-4)

**AC-4.1, scratch upgrade.** The procedure follows `scripts/tests/upgrade.test.sh`. The
template source is a clone of wellforge with its tags. Run once per preset, in `mktemp -d`:

```bash
P=spring-kotlin-react   # then hono-react
A=<workspace>/repos/wellforge-pilots-v111/services/catalog/.copier-answers.yml  # storefront for hono-react
SRC=$(mktemp -d)/tpl && git clone -q https://github.com/matteocodogno/wellforge.git "$SRC"
W=$(mktemp -d) && git -C "$W" init -q -b main
copier copy --defaults --trust --vcs-ref v1.1.0 --data preset=$P \
  --data repo_path=services/<slug> --data project_slug=<slug> --data rigor=production \
  --answers-file services/<slug>/.copier-answers.yml "$SRC" "$W"
(cd "$W" && git add -A && git commit -qm "chore: scaffold at v1.1.0")
(cd "$W" && copier update --defaults --trust --skip-answered --vcs-ref v1.1.2 \
  --answers-file services/<slug>/.copier-answers.yml) 2>&1 | tee update.log
git -C "$W" status --porcelain                  # files changed
grep -rIl --exclude-dir=.git '^<<<<<<< ' "$W"   # conflict markers
find "$W" -name '*.rej' -not -path '*/.git/*'   # rejected hunks  → conflicts = markers + .rej
# local gates: the exact task list check-all.sh's generated-gates runs for the preset
```

- **Recorded per preset:**
  - the `copier --version`;
  - both commands verbatim;
  - `_commit` and `gates_ref` before and after (`--skip-answered` keeps the recorded
    `gates_ref`, which is stated, not hidden);
  - the porcelain list;
  - the conflict count;
  - each gate task's exit code and duration.
- **Local gates:**
  - spring-kotlin-react: `frontend:install frontend:lint frontend:test frontend:build
    backend:install backend:lint backend:test backend:build`;
  - hono-react: `install lint test build`.
  These come from `scripts/check-all.sh` §6, the same definition CI's `generated-gates`
  uses. The plan does not invent a new one.
- `v1.1.2` is the current template tag: `git log v1.1.2..HEAD -- templates copier.yml` is
  empty.
- **Rejected:** extending `upgrade.test.sh` with gate execution. Its contract is "identical
  to a fresh render, no toolchain", which keeps the CI job fast. Gates there would make the
  job depend on JDK, pnpm and Docker.

**AC-4.2, the pilot's own upgrade commits.** `scripts/pilot-evidence.py upgrades --repo
matteocodogno/wellforge-pilots --git-dir repos/wellforge-pilots-v111 --commit f134597
7eb51f7 2189a61 5fdd760` (v1.1.1 and v1.1.2, catalog and storefront).
- The upgrade commits have **no runs of their own**, because they were pushed in batches
  (checked: `actions/runs?head_sha=` is empty for all four). "The run that followed" is
  therefore the earliest `push` run on `main` whose head contains the commit:
  - `4076f69` for the v1.1.1 batch;
  - `d00ae5c` for the v1.1.2 batch.
- At `4076f69` the six `heartbeat · *` dispatches concluded **`startup_failure`**. They are
  listed as not green, per AC-1.2's honesty rule, and raised as a finding.

### AC-5.3: observe how a failed `continue-on-error` job reaches the guard

**The guard does not call the API.** It reads `toJSON(needs)` (`ci.yml` `release-guard`
step env `NEEDS`), and its log prints each job's result
(`printf '  %-22s %s'`). So the observation is the `needs` value itself, as the unchanged
guard script sees it.

**Design: dispatch `ci.yml` at a throwaway branch.** `workflow_dispatch` runs only workflow
files that exist on the default branch. `ci.yml` does, and its dispatch input
`simulate_release_tag` exists for this kind of proof (VERSIONING.md, the `guard-proof`
precedent, runs 35739924614 and 35740358933). A dispatched run uses the *branch's* copy of
the file. Branch `wf003-guard-observe` is taken from wellforge `main` and carries one commit,
`ci(guard): WF-003 AC-5.3 stand-in — failing continue-on-error formula (never merged)`, which
changes only the `formula` job:

```yaml
  formula:
    if: >-
      github.event_name == 'pull_request'
      || github.ref == 'refs/heads/main'
      || startsWith(github.ref, 'refs/tags/cli-v')
      || github.event_name == 'workflow_dispatch'   # stand-in only
    timeout-minutes: 30
    runs-on: ubuntu-latest                          # stand-in for macos-latest
    continue-on-error: true                         # unchanged — the property under test
    steps:
      - name: Deliberate failure (WF-003 AC-5.3 stand-in)
        run: |
          echo "::error::deliberate failure: how a FAILED continue-on-error job reaches release-guard"
          exit 1
      # ...the existing steps follow unchanged (never reached)
```

The `release-guard` job and its step script stay byte-identical to `main`. A branch push
triggers nothing, since `ci.yml` pushes only on `main` and tags.

**Commands:**
1. `gh workflow run ci.yml --repo matteocodogno/wellforge --ref wf003-guard-observe -f
   simulate_release_tag=true`
2. Wait for the run.
3. `scripts/pilot-evidence.py guard --repo matteocodogno/wellforge --run <id>`
4. `git push origin --delete wf003-guard-observe`

**Recorded:**
- the guard log's `formula <result>` line, plus `"formula": {"result": …}` from the `NEEDS`
  dump that the step's env group prints;
- the jobs API `conclusion` of `Homebrew formula (advisory)`;
- the run conclusion.

Related evidence, already found: `plugin-v2.78.0`, run 47083726130 attempt 1. There, a
formula job the API reports as `cancelled` reached the guard as **`abandoned`**, which is not
a documented `needs` result, and the guard rightly failed it. That shows `needs` carries more
than `success` for this job. It does not settle the FAILED case.

**Branches on the outcome:**
- **Reads `failure`:**
  - record the run ID and the line;
  - append a closing entry to `specs/20261203-guard-followups/decisions.md`
    (`closed by WF-003: run <id>, needs.formula.result = failure`);
  - change VERSIONING.md's sentence to cite the run.
  - No code change.
- **Reads `success` (the guard is blind):** fix it by making a completed formula
  *observable* through `needs`, without the API:
  - `formula` gains `outputs: { completed: ${{ steps.completed.outputs.ok }} }`;
  - a final step `id: completed` (`if: success()` by default, so it runs only when every
    earlier step succeeded or was skipped) writes `ok=true`;
  - the guard's jq line becomes `"\(.key) \(.value.result) \(.value.outputs.completed // "-")"`;
  - for `formula`, `result == success` without `completed == true` counts as FAILED, which
    the guard already fails on every tag;
  - SKIPPED on non-cli tags is unchanged.
  - Regression cases are added to `release-guard.test.py`.
  - The branch is then re-dispatched (checkpoint H1b) to show the guard now fails.
  - **Rejected:** a jobs-API lookup from inside the guard. It needs `actions: read`, `gh` and
    the network in the step, and adds a new way to fail.
  - **Rejected:** dropping `continue-on-error`. Every push would then wait on a 10× macOS
    runner, which VERSIONING.md rejects.

**Rejected for the observation itself:**
- A separate minimal `guard-observe.yml`. Dispatch needs it on `main`, which means a
  permanent workflow for a one-off.
- A `push`-triggered stand-in. The guard's simulated path is reachable only by dispatch, and
  approval 3 names dispatch.
- A macOS run. The spec's default is ubuntu.

The cost is one full `ci.yml` run, about 27 min (plugin-v2.78.0 took 10:12→10:39), on free
public-repo runners.

### docs/RELEASING.md (AC-5.1, 5.2)

```
# Releasing — the release-candidate checklist
  (3 lines: the list, not the reasons; reasons → VERSIONING.md; CLI procedure → RELEASING-CLI.md)
## Every series
### 1. The tree is green        `mise run check:full`  → link VERSIONING.md#before-any-tag-scriptscheck-allsh
### 2. CI is green on HEAD      `gh run list --repo matteocodogno/wellforge --workflow ci.yml --commit "$(git rev-parse HEAD)"`
                                and JOB level: `scripts/pilot-evidence.py runs --repo matteocodogno/wellforge --sha "$(git rev-parse HEAD)"`
                                (a continue-on-error job can be red inside a green run)
### 3. After the tag            release-guard green on the tag run; red → delete and re-cut → link VERSIONING.md#a-tag-whose-ci-is-red-is-deleted-and-re-cut--never-left
## template (`vX.Y.Z`)
   Rule → VERSIONING.md anchors. Commands: `mise run release:template -- <bump>` (plan),
   Pilot CI on the candidate: pilot branch, `copier update --vcs-ref <candidate-sha>` per project,
   draft PR, `scripts/pilot-evidence.py runs --repo matteocodogno/wellforge-pilots --sha <pilot-head>`,
   close; then `mise run release:template -- <bump> --execute --push`.  Evidence to keep: table.
## gates (`gates-vN`)
   Same shape; pilot branch rewrites `@gates-vN` and `gates-ref:` to the candidate SHA in
   `.github/workflows/quality-*.yml`; `mise run release:gates -- --execute --push`.
## plugin (`plugin-vX.Y.Z`)
   `scripts/check-evals-fresh.sh`; `mise run release:plugin -- <bump> --execute --push`.
   Pilot CI: not applicable — <reason> (I-2).
## cli (`cli-vX.Y.Z`)
   → RELEASING-CLI.md (the procedure). Required: the `formula` job concludes `success` on the
   candidate SHA (job level, not run level), and on the formula commit that follows; RELEASING-CLI
   steps 6b (sha right) and 7 (package smoke) → anchors. `release-guard` refuses a SKIPPED formula
   on `cli-v*`.  Pilot CI: not applicable — <reason>.
```

- One link line is added near the top of VERSIONING.md and of RELEASING-CLI.md: "The
  checklist: RELEASING.md".
- `scripts/README.md` gets a short `pilot-evidence.py` section.

**AC-5.4, the pin: `scripts/tests/releasing-doc.test.py`** (stdlib + `tomllib`). It extracts
from RELEASING.md and checks each item:
- a `scripts/<path>` → the file exists;
- `mise run <task>` → `[tasks."<task>"]` or `[tasks.<task>]` exists in `mise.toml`;
- a `--flag` on the same code line as a repo script → the flag occurs literally in that
  script;
- `.github/workflows/<f>.yml` → the file exists;
- `` `<name>` job `` → `<name>` is a key under `jobs:` in `ci.yml`;
- every relative link and `#anchor` → resolves, using GitHub's heading-slug rule
  (lowercase, drop characters outside `[\w\- ]`, spaces → `-`; an em dash leaves `--`);
- exactly one `##` section per series (template, gates, plugin, cli);
- each series section has one link into VERSIONING.md or RELEASING-CLI.md, plus the
  check-all, CI-green-on-HEAD and pilot (or explicit not-applicable) items;
- the cli section names `formula`, `success` and `release-guard`.

The checker is a function. The test runs it on the real file (must pass) and on six mutated
copies (must each fail): an unknown script, an unknown mise task, an unknown flag, a broken
anchor, a removed series section, and a cli section without `formula`. This follows the repo
convention "each seen to fail on a copy" (`check-docs-drift.test.py`).

**Wiring:**
- `scripts/check-all.sh` §3 globs `scripts/tests/*.test.py` already. `releasing-doc` and
  `pilot-evidence` are added to a required-name check, following the `guard-lib
  guard-degraded override-copies` pattern, so a deleted file is a failure and not a smaller
  sweep.
- `ci.yml` `hook-fixtures` gets two `run:` lines (`uv run --with pyyaml python
  scripts/tests/<name>.test.py`). check-docs.py fails if a `*.test.*` file is not named in
  a `run:`. No new job is added, so release-guard's `needs` and its ≥ 18 count are
  untouched.

**Rejected:**
- A prose-only checklist. It rots the way the CLI step 7 command did, as RELEASING-CLI.md
  records.
- Making `release.sh` enforce the checklist. That changes release behaviour, which is a
  non-goal.

### Order of work and human checkpoints

1. **Local, free, no external side effects:**
   - L1: the worktrees.
   - L2: `pilot-evidence.py` and its tests.
   - L3: RELEASING.md, its test and the wiring.
   - L4: AC-4.2 (read-only `gh`).
   - L5: AC-4.1 scratch upgrades.
2. **H0:** the maintainer approves this plan and decides SA-1 and SA-2.
3. **H1 (approval 3):** push `wf003-guard-observe` to wellforge and dispatch once. Observe,
   delete the branch. If the result is `success`: implement the fix (L6), then **H1b**,
   re-dispatch on a branch carrying the fix, observe, delete. This comes first because a
   guard fix changes `ci.yml`, and it is cheap.
4. **H2 (approval 1, US-1):** the budget for the catalog flow. Cap: `--max-budget-usd 6` per
   invocation; stop and ask if the cumulative cost across both flows would pass **$15**.
   Inside the flow: **G1/G2**, the pilot spec and plan approvals, by the maintainer or by
   explicit delegation.
5. **H3 (approval 2):** fast-forward push of the catalog feature to pilots `main`
   (`git push origin HEAD:main` from `wellforge-pilots-wf003`, after a rebase onto
   `origin/main`). Then collect `runs` and `feature`.
6. **H4 (approval 1, US-2):** the storefront flow, with **G1** inside. Then **H5
   (approval 2):** its push, then collect.
7. **H6 (SA-1 Option A only, approval 2b):** apply the branch policy to pilots `main`.
   Record `gh api …/protection` before and after.
8. **Pre-flight** for all cases (local). Record `M0`.
9. **H7 (approval 2):** push cases 1a–6 except 2, open the draft PRs, collect, close and
   delete.
10. **H8 (approval 2):** case 2 alone. Push, open the PR, collect, close and delete. Verify
    `main == M0`.
11. **Local:** write EVIDENCE.md and `data/`, update PLAN.md, AGENTS.md, README, the site,
    VERSIONING.md, RELEASING-CLI.md and `scripts/README.md`. Run
    `mise run check -- --preset spring-kotlin-react`.
12. **H9 (approval 4):** rebase and fast-forward push of WF-003 to wellforge `main`.

## Data model

No database and no migration. The data is files:

```
docs/pilot/
  EVIDENCE.md
  data/
    sessions-catalog.json      sessions-storefront.json      sessions-b01.json
    runs-catalog-<sha7>.json   runs-storefront-<sha7>.json
    cases.json                 upgrades.json                 upgrade-scratch.json
    guard-observation.json
```

Every JSON file has a `"schema"` key. `pilot-evidence.py lint` rejects any key outside the
allowlist of its schema (an allowlist, never a denylist: a new field is dropped until someone
decides it belongs).

```jsonc
// wf-pilot-sessions/v1   (example values: B-01 prod chain shape)
{ "schema": "wf-pilot-sessions/v1", "label": "catalog-production",
  "plugin_version": "2.78.1", "pilot_base_sha": "d00ae5c…",
  "invocations": [ { "name": "prod-1", "chain": "S1", "total_cost_usd_reported": 0.91,
                     "duration_ms": 155476, "num_turns": 15, "is_error": false,
                     "models": ["claude-opus-5-5", "claude-sonnet-5-5"] } ],
  "totals": { "cost_usd": 6.23, "duration_ms": 1124073, "num_turns": 47,
              "chains": 1, "invocations": 4, "cost_rule": "sum of each chain's final total_cost_usd" } }
// session_id is replaced by a chain label (S1, S2…); result text, paths, permission_denials are never copied.

// wf-pilot-runs/v1
{ "schema": "wf-pilot-runs/v1", "repo": "matteocodogno/wellforge-pilots", "sha": "<40>",
  "collected_at": "<ISO-8601>", "all_green": false,
  "runs": [ { "workflow": "quality · catalog", "run_id": 123, "url": "https://github.com/…/actions/runs/123",
              "event": "push", "attempt": 1, "conclusion": "success|failure|cancelled|skipped|startup_failure|null",
              "duration_s": 812,
              "jobs": [ { "name": "backend (JVM) · catalog / quality", "conclusion": "success",
                          "duration_s": 401, "failed_steps": [], "noop": null | "not a PR — skipping" } ] } ] }
// every attempt of a re-run is its own entry; nothing is collapsed to the latest.

// wf-pilot-case/v1 (cases.json holds a list)
{ "schema": "wf-pilot-case/v1", "case": "1a", "repo": "…", "pr": 42, "branch": "wf003-neg-coverage-catalog",
  "head_sha": "<40>", "mutation": "<one line, exact>", "run_id": 123, "url": "…",
  "job": "backend (JVM) · catalog / quality", "job_conclusion": "failure",
  "expected_step": "Enforce coverage", "failed_step": "Enforce coverage",
  "log_line": "::error::line coverage 61.2% is below the WellForge gate (80%)",
  "required_check": true | false | null,          // null = branch not protected (SA-1 B)
  "pr_state": "closed", "merged": false,
  "verdict": "RED" | "FINDING: not red" | "FINDING: red at another step" | "FINDING: job not found",
  "follow_up": null | "<issue/spec link>" }
```

`upgrades.json` holds a list of `{commit, title, project, version, following_runs: [wf-pilot-runs
entry subset]}`. `upgrade-scratch.json` holds a list of `{preset, copier_version, commands[],
answers_before{_commit,gates_ref}, answers_after{…}, files_changed[], conflict_markers,
rej_files, gates: [{task, rc, duration_s}]}`. `guard-observation.json` holds
`{run_id, url, branch, branch_sha, formula_job_conclusion_api, formula_result_in_needs,
guard_line, guard_conclusion, decision}`.

## API contracts

### `scripts/pilot-evidence.py`: CLI

All subcommands print markdown on stdout. `--json PATH` also writes the allowlisted data.

**Input validation, done before any call:**
- `--repo` must match `^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$`;
- a SHA must match `^[0-9a-f]{7,40}$` and is expanded through the API;
- run, PR and job ids must be decimal.

On a failed validation the script exits 2.

**Exit codes, three distinct outcomes:**
- `0`: everything was determined and meets expectation.
- `1`: everything was determined and at least one item does not (a red run, a FINDING, a
  feature below its gate). The output is still complete.
- `2`: something could not be determined (`gh` failed, no runs found, a missing field, a log
  line not matched, an expired log). "Could not look" never prints like "found nothing"
  (ADR 20261202-guard-degraded-mode, *Failure shape*).

| Subcommand | Arguments | GitHub endpoints (via `gh api`) | Output |
|---|---|---|---|
| `runs` | `--repo R --sha S [--workflow REGEX] [--noop-markers]` | `GET /repos/R/actions/runs?head_sha=S&per_page=100&page=N`; per run and per attempt `GET …/runs/{id}/attempts/{n}/jobs?per_page=100`; for `--noop-markers` and failed jobs `GET …/actions/jobs/{id}/logs` | Table: workflow · run (link) · event · attempt · conclusion · duration; per job: name · conclusion · duration · failed steps · no-op note. Final line `ALL GREEN (n runs)` **only** if every run and every job is `success` (or `skipped` *with* reason `changes: project=false`); otherwise `NOT GREEN: <list>` and exit 1. No runs: exit 2 |
| `case` | `--repo R --pr N --case ID --job REGEX --step NAME --log REGEX --mutation TEXT` | `GET /repos/R/pulls/N`; runs on `head.sha` with `event=pull_request`; jobs; the matched job's log; `GET /repos/R/branches/main/protection/required_status_checks` (`404` → `required_check: null`) | One matrix row with a verdict. Log not matched: `log_line: "NO MATCH"` and exit 2 |
| `sessions` | `FILE… --label L` | none | Per-invocation table and totals under the SA-2 rule. A missing `total_cost_usd`, `duration_ms` or `num_turns`: exit 2. Within a chain, cost must not decrease, else exit 2 (the assumption is broken) |
| `feature` | `--spec-dir D --tier production\|mvp` | none | From `spec.md` frontmatter: `status`. From `qe-report.md`: `## QE verdict: (\w+)`. From `eval-report.md` frontmatter: `score` and `verdict`. From the last `owasp-reviewer` and `quality-engineer` entries of `<project>/.forge/runs/*.json` (schema `wellforge-run/v3`): the outcomes. Production needs done + QE PASS + security PASS + eval ≥ 80; mvp needs done + QE PASS |
| `upgrades` | `--repo R --git-dir D --commit C…` | `GET /repos/R/actions/runs?branch=main&event=push&per_page=100&page=N` until older than C | Per commit: the earliest push run(s) whose head `H` satisfies `git -C D merge-base --is-ancestor C H`, plus every run on that head SHA (any event). None found: `NO RUN FOLLOWED` and exit 1 |
| `guard` | `--repo R --run ID [--watch formula]` | run jobs; the `release guard (every job green on a release tag)` job log | The watched job's result as printed by the guard and as found in the `NEEDS` dump, the API conclusion of the watched job, and the guard conclusion |
| `lint` | `EVIDENCE.md [--data-dir D]` | none | Required headings present; no `TBD`/`TODO`/`<…>` placeholders; every `actions/runs/<id>` is a full URL; every FINDING row has a `follow_up`; data JSON keys within their allowlist. Exit 1 on any violation |

**Log handling:**
- Logs are fetched with `gh api … --allow-escape-sequences` (without it, `gh` refuses
  outright: measured on job 144183062792).
- ANSI sequences and the leading timestamp are stripped.
- The first line matching the regex is kept, truncated to 300 characters, and rendered in a
  code span with backticks and `|` escaped. Log text is treated as untrusted input to
  markdown.

**Allowed `noop` markers (fixed list):**
- `not a PR — skipping` (commit-lint and linear-history on a push);
- `nothing under .* changed — the project's gates are skipped`.

### Release-guard contract (only if AC-5.3 reads `success`)

```
NEEDS.formula = {"result": "success"|"failure"|"cancelled"|"skipped"|<other>, "outputs": {"completed": "true"}?}
formula verdict:
  skipped  & not cli tag          → accepted (unchanged)
  success  & completed == "true"  → green
  success  & completed missing    → FAILED  (every tag, incl. simulated)
  anything else                   → FAILED  (unchanged)
```

### `docs/RELEASING.md`: heading contract

The test pins this:
- exactly four `## ` series headings, matching `/^## (template|gates|plugin|cli) \(`/`;
- an `## Every series` section before them.

## Test strategy

| AC | Level | What proves it | Fails when |
|---|---|---|---|
| AC-1.1 | E2E evidence (paid) + unit | `pilot-evidence.py feature --spec-dir <pilot>/services/catalog/specs/<id> --tier production` at the pushed SHA → done, QE PASS, owasp-reviewer PASS, eval ≥ 80; flow measured by WF-003 `run.sh`. Unit (`pilot-evidence.test.py`, fixtures): status `in-progress` → exit 1 "NOT DONE"; eval 79 → "BELOW 80"; no owasp entry → "NO SECURITY VERDICT"; QE BLOCKED → not PASS | any gate missing or below |
| AC-1.2 | E2E evidence + unit | `runs --repo …pilots --sha <head> --workflow '· catalog$' --noop-markers` → `docs/pilot/data/runs-catalog-*.json` + EVIDENCE table. Unit: a fixture run with one failed job renders `NOT GREEN` + the job + exit 1; a re-run's first failed attempt stays listed; zero runs → exit 2; a `skipped` job without the changes reason is not green | a red run is summarised as green |
| AC-1.3 | unit + evidence | `sessions` over `audit-logs/WF-003/run-catalog-*.json`. Unit: a resumed chain (fixture from B-01's shape, 0.68→3.42) totals 3.42, not 9.22 (SA-2); durations and turns summed; a missing field → exit 2; decreasing cost in a chain → exit 2 | cost double-counted or a field silently zero |
| AC-2.1 | E2E evidence + unit | as AC-1.1 with `--tier mvp` (done + QE PASS) on storefront, then AC-1.2's and AC-1.3's commands for storefront | as above |
| AC-2.2 | evidence + lint | EVIDENCE.md §comparison table. All three rows (catalog prod, storefront mvp, B-01 mvp/prod/spike) come from `sessions` JSON; `sessions-b01.json` is computed from `audit-logs/B-01/run-*.json` by the same command; `lint` requires the section and that each figure appears in a data file | a figure typed by hand |
| AC-3.1 | E2E in real CI | 9 draft PRs + case 2; `case` per case → `job_conclusion: failure` at `expected_step`, and (SA-1 A) `required_check: true`. Unit: a fixture where the job failed at `Lint` but `Enforce coverage` was expected → "FINDING: red at another step"; a success job → "FINDING: not red" | the named job is not red, or is red for another reason |
| AC-3.2 | E2E evidence + unit | `case` row: run ID + URL + job + log line; `gh pr view N --json state,mergedAt` = CLOSED/null; `git ls-remote origin refs/heads/main` == `M0` before and after; `git ls-remote origin 'refs/heads/wf003-neg-*'` empty. Unit: ANSI + timestamp stripped; first match kept; no match → exit 2 | a missing record, a merged PR, a moved `main` |
| AC-3.3 | procedure + unit + lint | Frozen-case rule: `gh api repos/…/pulls/N/commits` count equals the planned count (1, or 3 for case 6). Unit: a FINDING row renders with its verdict, and `lint` fails a FINDING without `follow_up` | a case is rewritten after its push, or a finding is unrouted |
| AC-3.4 | mechanical diff | wellforge: `git diff <WF-003 base>..HEAD -- gates/ .github/workflows/{quality-*,security-floor,commit-lint,linear-history,ui-slop,template-drift,heartbeat-report}.yml` is empty. Pilots: for each case `git diff --name-only M0..<case head>` ⊆ the case's planned files (none under `.github/`). Pilot protection (SA-1 A) is listed separately as repo settings, not gate config | any gate or allowlist file differs |
| AC-4.1 | local E2E | the scratch procedure × 2 presets; transcript in `audit-logs/WF-003/upgrade/`, data in `upgrade-scratch.json`: commands, files changed, conflicts (markers + `.rej`), every gate task rc = 0 | an update or gate task fails, or the conflict count is not recorded |
| AC-4.2 | read-only API + unit | `upgrades --commit f134597 7eb51f7 2189a61 5fdd760` → runs at `4076f69` / `d00ae5c` (incl. heartbeat `startup_failure`). Unit: the earliest containing push run wins; a commit newer than every run → "NO RUN FOLLOWED" + exit 1 | a commit is listed without its following run |
| AC-5.1 | doc-pinning test | `releasing-doc.test.py`: four series sections + `Every series`; each links VERSIONING/RELEASING-CLI with resolving anchors; each has the check-all, CI-on-HEAD and pilot (or n/a) items | a section or link is missing or broken |
| AC-5.2 | doc-pinning test | cli section must name `formula`, `success`, `release-guard` and link RELEASING-CLI `#6b--the-sha-must-be-right-not-merely-present` and `#7--smoke-the-package-not-just-the-script`; mutation case "cli section without formula" must fail | the cli requirement is dropped |
| AC-5.3 | E2E observation + regression (conditional) | Dispatch run on `wf003-guard-observe` → `guard --watch formula` → `guard-observation.json`. If `failure`: decisions.md closing entry with the run ID, and VERSIONING.md cites it. If `success`: new `release-guard.test.py` cases (cli tag: formula success without `completed` → fail; with it → pass; plugin tag: success without `completed` → fail; plugin tag: skipped → pass) plus a structural assertion that `formula` declares `outputs.completed` and its last step has `id: completed`; then a re-dispatch shows the guard fails. Unit: `guard` parses a fixture copied from run 47083726130's guard log (`formula abandoned`) | the observation is missing, or a blind guard is not fixed |
| AC-5.4 | test of the test | `releasing-doc.test.py` on the real file passes; six mutated copies each fail; it runs in `check-all.sh` (glob + required name) and in `ci.yml` `hook-fixtures` (check-docs.py enforces the `run:` line) | the pin no longer detects drift |
| AC-6.1 | lint on the real file | `pilot-evidence.test.py` runs `lint docs/pilot/EVIDENCE.md --data-dir docs/pilot/data` (added in the same task that writes the file): sections US-1…US-5 + Known limitations, no placeholders, full run URLs, FINDING rows routed, data keys allowlisted | the record is incomplete or leaks a field |
| AC-6.2 | review (grep, QE) | `sed -n '/^## Phase 7/,/^## Phase 8/p' docs/plans/PLAN.md \| grep -c '☐'` = 0 and the ticked line cites B-08; `grep -n '^## Phase 52' docs/plans/PLAN.md` links `docs/pilot/EVIDENCE.md`; `grep -n 'Phase 7' AGENTS.md` returns nothing under "Open work" | stale bookkeeping |
| AC-6.3 | review + existing guard | `check-docs.py` green; README docs table has RELEASING.md and pilot-evidence rows; README:137 ("provisional, until the pilot calibrates it") and README:206 ("Before v1.0.0: the Phase 7 pilot…") corrected; README:175 "two tag series" → four; `site/index.html` docs list (≈ line 853) links both pages, and the pilot is stated | docs left behind |

**Mapping result:** 18 of 18 ACs are mapped. Two carry an amendment: AC-3.1 (SA-1) and
AC-1.3 (SA-2). Two carry an interpretation: AC-1.2 (I-1) and AC-5.1 (I-2). AC-6.2 and AC-6.3
are verified by review, using grep commands, not by a committed test. Pinning bookkeeping
lines with a permanent test would be a test about one commit.

## Risks

| Risk | Early signal / check | Mitigation |
|---|---|---|
| "cannot merge" unprovable (pilot unprotected) | already measured (404, `[]`) | SA-1 |
| Cost double-counted across `--resume` | already measured in B-01 JSON | SA-2; `sessions` exits 2 if a chain's cost decreases |
| run.sh measures the wrong pilot or plugin (stale paths) | run.sh preflight: pilot HEAD descends from `origin/main`, `plugin.json` = 2.78.1 | dedicated worktrees; exit 2 otherwise |
| Paid overrun (spec: ~$8–15) | run.sh prints the cumulative cost after each invocation | `--max-budget-usd 6` per invocation; stop and ask before passing $15 in total |
| Headless QE BLOCKED (B-01 prod-3: Bash denied to a background agent; Docker) | the session result says BLOCKED | run.sh already allows `docker`/`mise`; resume in the foreground as B-01 did; record BLOCKED honestly and never as PASS |
| The secret branch poisons other runs' history scan | pre-flight: local betterleaks on a clone where the branch is only a remote ref | case 2 last and alone; branch deleted on conclusion; never concurrent with H3/H5/H7 |
| GitHub push protection blocks case 2 | the push is rejected | generic-api-key shape (not a GitHub partner pattern); if blocked, record it; bypass only by a new human decision |
| Coverage case cannot go red: `check-jacoco.py --floor-lines 50` skips enforcement on a module under 50 lines | pre-flight JaCoCo `line_total` | US-3 runs after US-1 (more code); if still under 50, it is a FINDING by design, recorded and not rewritten |
| An earlier step fails before the target (e.g. a new dependency breaks tests) | pre-flight runs every preceding step | `failed_step` is recorded; a wrong-step red is a FINDING |
| Critical-CVE candidate is not rated CRITICAL by OSV today | pre-flight `osv-scanner` output | pick another known-critical artefact before the push |
| Actions logs expire (90 days) | n/a | quote lines at collection time; data JSON is committed |
| Undocumented `needs` results (`abandoned` seen) | the guard prints the raw value | record it verbatim; the guard already treats non-`success` as red |
| Floor jobs on push are no-ops (commit-lint/linear-history "not a PR — skipping") and would read as green proof | `--noop-markers` | annotated in the table and listed under limitations |
| Another session pushes to pilots `main` during US-3 | `M0` check before and after | if it moved, record by whom, re-base pending cases, never rewrite pushed ones |
| Scratch upgrade needs JDK/Maven/pnpm/Docker and network | the first gate task fails on the toolchain | `mise install` per project as in B-01's `verify.sh`; record environment faults separately from gate failures |
| A pilot spec is approved by an agent | the pilot spec's `approved_by` field | G1/G2 are human checkpoints or explicit delegation, recorded in `approved_by` |

## Security

**Security-sensitive: YES.** The work makes outbound calls (the GitHub API, headless Claude
sessions with `acceptEdits`). It plants a credential-shaped string in a public repository.
It handles files that contain personal data (session JSON, `.err`, the OTel stream: e-mail,
account ids, local paths). It may change the release-integrity check (`release-guard`) and
the pilot's branch protection. Nothing is regulated, so the `owasp-reviewer` pass runs at the
standard tier, in parallel with QE.

**Surfaces to review:**
- `scripts/pilot-evidence.py`:
  - `gh` is called with list arguments only, and inputs are validated (repo, SHA, numeric
    ids) before they reach an API path;
  - log text is untrusted and goes into markdown (escaping, truncation);
  - no token is handled;
  - the JSON key allowlist, and `lint` enforcing it.
- `docs/pilot/EVIDENCE.md` and `docs/pilot/data/`:
  - no session ids, result text, local paths, e-mail or account ids;
  - the planted value never appears; it is described by shape only.
- The case 2 procedure:
  - the value is generated locally at pre-flight, is random, and is never a real
    credential;
  - the branch is deleted on conclusion;
  - the `refs/pull/N/head` residue is accepted as harmless and stated;
  - no push-protection bypass without a decision.
- `audit-logs/WF-003/run.sh`:
  - the `--allowedTools` scope is unchanged from B-01;
  - `--max-budget-usd` is added;
  - it runs only in dedicated pilot worktrees.
- `.github/workflows/ci.yml`, conditional guard change:
  - it must stay at least as strict on every path (`release-guard.test.py`);
  - `permissions: contents: read` is unchanged;
  - no API access is added to the guard.
- The `wf003-guard-observe` branch: never merged, deleted after the run, `ci.yml` changed
  only in `formula`.
- Pilot branch protection (SA-1 A): settings recorded before and after; `enforce_admins:
  false` is stated as a deliberate gap, as B-08 did for wellforge.

## ADR candidates

1. **Pilot evidence is kept in the repo as a curated record plus allowlisted data. Raw logs
   stay out.**
   - Rejected: committing `audit-logs/` (personal data, size, a public repo).
   - Rejected: linking to GitHub only (Actions logs expire after 90 days).
   - ADR (written, T4): `docs/adr/20261203-pilot-evidence-in-repo.md`.
2. **The release-candidate checklist is pinned to the code by a regression test.**
   - Rejected: a prose-only checklist (RELEASING-CLI step 7's impossible `brew install
     Formula/…` stood for months).
   - Rejected: enforcing the checklist inside `release.sh` (release behaviour change,
     non-goal).
   - ADR (written, T4): `docs/adr/20261203-release-checklist-pinned-by-test.md`.
3. **Headless session cost is the per-session final `total_cost_usd`, not the sum over
   invocations (SA-2).** It constrains every future pilot and any tool that totals
   `claude -p` runs.
   - Rejected: summing invocations (double-counts on `--resume`, measured on B-01).
   - Rejected: OTel `api_request` sums as the primary figure (the sink must be running, and
     the spec names the JSON fields).
   - ADR (written, T4): `docs/adr/20261203-headless-session-cost-accounting.md`. Correction
     to SA-2 above, now applied there: the four `run-prod-*.json` values sum to $13.72, not $14.31 (checked
     against `audit-logs/B-01`).
4. **(Conditional: AC-5.3 reads `success`.) The release guard learns that a
   `continue-on-error` job completed from a job output, not from `needs.<job>.result`.**
   - Rejected: a jobs-API lookup inside the guard (new permission, network, new way to
     fail).
   - Rejected: removing `continue-on-error` (every push waits on a 10× macOS runner).
   - Path: `docs/adr/20261203-guard-reads-formula-completion-output.md`.
5. **(Conditional: SA-1 Option A.) The pilot repository carries the same branch policy as
   any WellForge repo.**
   - Rejected: leaving the pilot unprotected and calling it a limitation (a "green gate
     means something" claim cannot then include "and it blocks").
   - ADR (written, T4): `docs/adr/20261203-pilot-branch-policy.md`.

## Glossary candidates

There is no `.claude/context/glossary.md` in this repo.
- *negative gate test*: a deliberate defect pushed to prove that a gate goes red.
- *release candidate*: the SHA about to be tagged in one series.
- *session chain*: the `claude -p` invocations sharing one `session_id` via `--resume`.
- *stand-in job*: an ubuntu job that keeps the property under test (`continue-on-error`) of
  a job it replaces.
- *no-op pass*: a job that concludes `success` because it did not apply.
