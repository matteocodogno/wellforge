# 20261203 — The Release-Candidate Checklist Is Pinned to the Code by a Regression Test

**Date:** 2026-12-03  
**Status:** Accepted (WF-003 plan approved 2026-12-03)  
**Deciders:** WellForge maintainers (owners of the release process for the template, gates, plugin and CLI series)  
**Project:** WellForge (`docs/RELEASING.md`, `scripts/tests/releasing-doc.test.py`)

---

## Context

The four release series (template, gates, plugin, CLI) follow rules that are spread over `docs/VERSIONING.md`, which states three of the series as prose, and `docs/RELEASING-CLI.md`, which covers only the CLI. A prose checklist drifts silently. `RELEASING-CLI.md` step 7 carried a `brew install Formula/…` command that cannot work, and it stood for months. Nothing ran it, and reading it did not reveal the fault. Each release now also has to name the pilot's CI evidence before tagging, so the commands and their referents must be right at release time, not only when someone last looked.

## Decision

We will keep `docs/RELEASING.md` as the single release-candidate checklist, with one `##` section per series. Every item in it names a command, script, mise task, workflow file, job or anchor. `scripts/tests/releasing-doc.test.py` (stdlib and `tomllib` only) resolves each named referent against the repository, and checks that every series section exists and carries its required items. The test runs on the real file, which must pass, and on six mutated copies, each of which must fail. The rules themselves stay in `VERSIONING.md` and `RELEASING-CLI.md`, and the checklist links to them rather than restating them. The test is wired into `scripts/check-all.sh` and into `ci.yml`'s `hook-fixtures` job, with no new CI job.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** an instruction and the thing it names are maintained in different places, and the instruction is verified by a reader instead of by resolving its names. When the named thing changes (a script renamed, a flag dropped, a job renamed, a section deleted), the instruction still reads correctly, so review passes it. The fault shows up only when someone acts on the instruction, at the moment the cost of finding it is highest. Any document, config or skill that names a path, command, flag, job or anchor it does not own has this shape.

This shape is symmetric. It appears in **both directions**: the usual case is a referent renamed in code while the document still names the old one; the mirror is a document section removed while code still depends on it being there. It appears on the **read side** and the **write side** alike: a skill that tells an agent to run a command, and a README that tells a user to run one, are the same as the release checklist. It appears in **enumerations**: a list that should cover every series, gate or preset is shaped the same way, so the check has to count the entries, not sample them, or a deleted entry passes unnoticed. Recognise it by picking any name in the document and asking what would stop it resolving after a rename, and whether a check, rather than a reader, would notice. If no check would, the shape is present.

## Options considered

### Option A — Checklist in `docs/RELEASING.md`, pinned by `releasing-doc.test.py` (chosen)

**Pros:**
- Fails in CI when a named referent disappears, and when a series section is missing.
- Each of the six mutations (an unknown script, an unknown mise task, an unknown flag, a broken anchor, a removed series section, a CLI section without `formula`) is shown to fail, so the test is known to bite.
- One section per series makes a gap visible on reading as well as in CI.
- Adds no release behaviour.

**Cons:**
- Resolves names; it does not prove a checklist is sufficient. A checklist can resolve completely and still omit a needed step.
- The test must be maintained whenever the checklist's syntax changes.
- A flag is checked by a literal occurrence on the same line as a repository script, so a flag that appears only in a comment would pass.

### Option B — Prose-only checklist (rejected)

**Pros:** no tooling; easy to read and to edit.

**Cons:** it rots without any signal. The `RELEASING-CLI.md` step 7 command shows that it can stay wrong for months.

**Rejected** because the failure it causes is silent and the repository has already shown it.

### Option C — Enforce the checklist inside `scripts/release.sh` (rejected)

**Pros:** a step cannot be skipped, because the release tool runs it.

**Cons:** it changes release behaviour, which is a non-goal of WF-003. Checklist steps become code that the release tool must execute at tag time, with new failure modes at the worst moment.

**Rejected** because it changes release behaviour, which this work is not meant to do.

## Consequences

**Positive:**
- Every named command, script, task, workflow and anchor in the checklist is verified in CI at pull-request time.
- Every series is required to have a section, so a series cannot drop out quietly.
- The plugin and CLI sections state "Pilot CI: not applicable — <reason>" explicitly, so the absence is recorded rather than implied.

**Negative / trade-offs:**
- Two `run:` lines added to `ci.yml` and a required-name entry in `check-all.sh`; the test must be kept in step with the checklist format.
- Resolution is not sufficiency. Content review of the checklist remains a human task.

**Risks:**
- A literal match can pass on the wrong target, such as a flag mentioned in a comment. Mitigation: the flag rule is limited to the same code line as a repository script, and the residual risk is accepted and stated.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
