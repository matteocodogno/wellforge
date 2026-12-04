---
id: 20261203
slug: pilot-release-readiness
status: done
approved: 2026-12-03
done: 2026-12-04
rigor: production
created: 2026-12-03
---

# Pilot and release readiness (WF-003): finish Phase 7 with evidence

## Problem

Phase 7 (the pilot, `docs/plans/PLAN.md`) is mostly ticked. The work behind it is B-01 (Phase 51):
seven projects in `matteocodogno/wellforge-pilots`, all now on template v1.1.2 / gates-v23 with
green CI. The evidence it left does not yet support a release-readiness claim:

- **The representative stack never ran a feature flow.** B-01's measured flows ran on
  `inventory` (python-django, mvp), `notes` (adopted Express, production) and `shipping`
  (go-service, spike). `catalog` (spring-kotlin-react) was only generated, upgraded and gated.
- **No gate was ever made red on purpose.** Every red gate in the pilot was an accident found on
  the first run. Nothing shows that each blocking gate goes red in real CI for the defect it
  claims to catch.
- **Durations and costs are scattered.** Session cost and duration sit in
  `audit-logs/B-01/run-*.json` outside the repository. CI wall time is only in GitHub's API.
- **The upgrade evidence is commit history.** The `chore(<p>): update to template v1.1.x`
  commits exist, but nothing records the conflicts, the command or the CI run that followed.
- **No release-candidate checklist exists outside the CLI.** `docs/RELEASING-CLI.md` covers the
  CLI only. `docs/VERSIONING.md` states the rules for the other three series as prose.
- **A doubt about the formula job is still open.** It is `continue-on-error`. Whether a FAILED
  formula job reaches `release-guard` as `failure` or as `success` has never been observed
  (open in `specs/20261203-guard-followups/decisions.md`).
- **Two pieces of bookkeeping are stale.** AGENTS.md "Open work" still lists Phase 7 as open.
  Phase 7's last ☐ (ownership) was decided by B-08 but is not ticked.

This extends the existing pilot (same repository, same projects, same `run.sh` measurement). It
is not a new initiative.

## User stories

### US-1: The representative stack goes through a real feature flow
As the maintainer, I want a production-tier feature built end to end on the spring-kotlin-react
preset. That is the stack most WellForge projects will use, so readiness has to be shown there.

**Acceptance criteria:**
- AC-1.1: Given `services/catalog` in wellforge-pilots, when a small production-tier feature runs
  through spec → plan → tasks → implement → QE → security → eval → done (headless, measured with
  B-01's `run.sh` method), then the feature's spec is `status: done` and the gate evidence is
  recorded: QE PASS, security PASS, eval ≥ 80.
- AC-1.2: Given that feature's final commit is pushed, then every workflow of `catalog` on that
  SHA concludes `success`. The run IDs and URLs are recorded. A run that is not green is
  recorded as not green, with its failing job; it is never summarised as green.
- AC-1.3: Each headless invocation records `total_cost_usd`, `duration_ms` and `num_turns` from
  its own JSON output. The feature's total cost is the sum, over distinct sessions, of each
  session's final `total_cost_usd`. That value is cumulative across `--resume`, so summing
  per-invocation values would double-count. Wall time and turns are the sums over invocations
  of `duration_ms` and `num_turns`. Every raw value is kept. (Amended 2026-12-03, SA-2.)

### US-2: A second, contrasting preset goes through the same flow
As the maintainer, I want the same evidence on a stack that shares nothing with the JVM one,
so that a result is not an artefact of one toolchain.

**Acceptance criteria:**
- AC-2.1: Given `services/storefront` (hono-react: all-TypeScript, pnpm, Vitest/Stryker), when a
  small mvp-tier feature runs through spec → tasks → implement → QE-light → done, then AC-1.2
  and AC-1.3 hold for it.
- AC-2.2: The evidence states how the two flows differ in measured cost and duration per tier,
  using the recorded numbers, next to B-01's existing figures.

### US-3: Each blocking gate is shown to go red for the defect it claims to catch
As the maintainer, I want negative gate tests in real CI, so that a green gate means something.

**Acceptance criteria:**
- AC-3.1: Given a throwaway branch per defect in wellforge-pilots, opened as a draft PR against
  `main`, when each of these is pushed, then the named job concludes `failure` and the PR
  the failing check is a required status check on `main` (amended 2026-12-03, SA-1):
  1. coverage below the central threshold (a test removed): coverage gate; catalog and storefront;
  2. a planted credential-shaped string that is not allowlisted: secret scan; one project;
  3. a dependency pinned to a version with a known critical CVE: dependency audit; one project
     per ecosystem touched (Maven, pnpm);
  4. a lint violation: lint; catalog and storefront;
  5. a non-Conventional commit message: commit-lint;
  6. a merge commit: linear-history.
- AC-3.2: For each case, the run ID, the failing job name and the line of its log that names the
  defect are recorded. The PR is then closed unmerged and the branch deleted. `main` of
  wellforge-pilots is unchanged by US-3.
- AC-3.3: A case that does NOT go red is a finding. It is recorded as such and routed to a fix
  or a follow-up. It is never rewritten until it passes.
- AC-3.4: No central threshold, allowlist or gate configuration is changed to make a case behave.

### US-4: Upgrades are proven, not inferred from commit titles
As the maintainer, I want the template upgrade path evidenced on both presets.

**Acceptance criteria:**
- AC-4.1: Given a fresh scratch generation of each of the two presets at template v1.1.0, when
  `copier update` runs to the current template tag, then the command, the files changed and the
  conflict count are recorded. The upgraded project's local gates pass.
- AC-4.2: The pilot's own v1.1.1 and v1.1.2 upgrade commits are listed with the CI run that
  followed each, for catalog and storefront, from the GitHub API.

### US-5: A release candidate has a checklist, and the CLI's checks are part of it
As the maintainer, I want one checklist that a release candidate in any series must satisfy, so
that a release does not depend on remembering.

**Acceptance criteria:**
- AC-5.1: `docs/RELEASING.md` exists. It has one section per series (template, gates, plugin,
  cli). Each section links the existing rule in VERSIONING.md / RELEASING-CLI.md rather than
  restating it. Each lists the commands to run and the evidence to keep: `check-all.sh` full,
  CI green on HEAD, and the pilot's CI green on the candidate gates/template ref before tagging.
- AC-5.2: For a cli candidate, the checklist requires the `formula` job to conclude `success` on
  the candidate SHA, plus RELEASING-CLI's sha and package smoke steps. `release-guard` already
  refuses a SKIPPED formula on a `cli-v*` tag.
- AC-5.3: The open formula doubt is settled by observation. A deliberately failing formula run
  (an ubuntu stand-in job with the formula job's `continue-on-error`, on a branch via `workflow_dispatch`) shows how a FAILED `continue-on-error` job reaches the
  guard. If it reads as `success`, the guard is fixed so that a failure blocks a `cli-v*` tag,
  with a regression case in `release-guard.test.py`. If it reads as `failure`, the observation
  and its run ID are recorded and the decisions.md item is closed.
- AC-5.4: A focused regression test pins the checklist against the code. Every command and
  script the checklist names exists in the repository, and every series has a section.

### US-6: Phase 7 is closed, and the record says what it proved
**Acceptance criteria:**
- AC-6.1: `docs/pilot/EVIDENCE.md` holds US-1..US-5's records: run IDs with URLs, measured
  costs and durations, the negative-test table, the upgrade records, and known limitations.
- AC-6.2: The last ☐ of PLAN.md Phase 7 is ticked, citing B-08. A Phase entry for WF-003
  summarises the evidence. AGENTS.md "Open work" no longer lists Phase 7.
- AC-6.3: README.md and `site/index.html` reflect the pilot evidence and the release checklist
  (house rule: every change ships its docs).

## Non-goals
- Changing any gate threshold, the security floor, CLI or plugin behaviour. If US-3 finds a gate
  that does not catch its defect, the fix is a separate, approved change.
- Releasing anything. This spec produces evidence and a checklist. A release follows the
  checklist, with its own named approval.
- New presets, or flows on the other four pilot projects.
- Paid CI. The pilot repository is public, so standard GitHub-hosted runners are free.

## Approvals this work needs (each before the step, none implied by approving this spec)
1. **Paid headless sessions (US-1, US-2).** About $8–15 in total, judging by B-01
   ($3.42 mvp, $6.23 production).
2. **Pushes to wellforge-pilots.** The two features to `main` (US-1, US-2). The throwaway draft
   PRs (US-3), closed unmerged.
   2b. **Pilot branch policy (SA-1).** Before US-3, apply the connections-skill policy to
   wellforge-pilots `main`: `allow_merge_commit=false`, linear history required, the catalog,
   storefront and floor gate jobs as required status checks, `enforce_admins` off, no
   required review. The settings are recorded before and after the change.
3. **A `workflow_dispatch` on a wellforge branch** to observe a failing `continue-on-error` job (AC-5.3),
   on an ubuntu stand-in (see Open questions).
4. **Pushing WF-003's own commits** to wellforge `main` (rebase + fast-forward).

## Open questions
- [x] Features: catalog "product search by name prefix" (backend + frontend, production);
  storefront "cart item count badge" (mvp) — accepted with the spec approval (2026-12-03).
- [x] AC-5.3 runner: an ubuntu stand-in job with `continue-on-error`, fed to the same guard
  path; no macOS run. How GitHub reports a failed continue-on-error job's conclusion does not
  depend on the runner OS. Default taken at approval; the maintainer may still ask for a real
  macOS run.
