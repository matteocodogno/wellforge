# 20261203 — Pilot Evidence Is a Curated Record Plus Allowlisted Data; Raw Logs Stay Out of the Repo

**Date:** 2026-12-03  
**Status:** Accepted (WF-003 spec and plan approved 2026-12-03)  
**Deciders:** WellForge maintainers (WF-003 owner, who approves what the pilot commits)  
**Project:** WellForge (`docs/pilot/`, `scripts/pilot-evidence.py`); raw measurements in `audit-logs/` outside the repository

---

## Context

Phase 7's evidence is scattered. Session cost and duration sit in `audit-logs/B-01/run-*.json`, outside the repository, and CI wall time is only available from GitHub's API. GitHub expires Actions **logs** after 90 days on this repository's default, so any log line the record quotes has to be copied into it. The raw local artifacts cannot be published as they are: the `result` text quotes workstation paths, the `.err` files name local config files, and Claude Code's OpenTelemetry stream carries e-mail and account identifiers. The repository is public and MIT licensed, so anything committed stays.

## Decision

We will keep the release-readiness evidence in the repository as two things: a human-readable record, `docs/pilot/EVIDENCE.md`, and machine-readable JSON in `docs/pilot/data/`. The JSON is the `--json` output of `scripts/pilot-evidence.py`, and its `lint` subcommand enforces a key allowlist and rejects local paths and e-mail-shaped values. Raw run JSON, stderr files, the OpenTelemetry spool, job logs and transcripts stay in `audit-logs/WF-003/`, outside the repository, and are never committed.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a record that has to outlive its source is made in one of two bad ways. Either the whole source is copied across a boundary, so everything the source held (personal data, local paths, volume) crosses with the claim; or the record points at something that expires, or that only one workstation holds, so the proof dies on the source's own schedule while the claim stays in the repository. Either way the claim survives the move and its evidence does not. The fix is to carry across only what the claim needs, through an explicit allowlist, and to name in the record where the rest was measured and kept.

This shape is symmetric. It appears **inbound** as well as outbound: a script that fetches remote data into a tracked path is the same copy, with the API as the source. It appears on the **write** side of a data file, where one new field outside the allowlist leaks what copying a raw file would. It appears on the **outbound side channels**: quoting run output into a PR body, commit message or issue is a copy too. And it appears on **delete**: a derived record whose only source has been removed can no longer be recomputed, so its figures become claims nobody can check. Recognise it by asking, of any artifact entering a committed path: does it carry more than the claim needs, and will its reference still resolve when someone reads it a year from now? If either answer is no, this shape is present.

## Options considered

### Option A — Curated record and allowlisted data in the repo; raw logs stay local (chosen)

`docs/pilot/EVIDENCE.md` (AC-6.1) holds run IDs with URLs, measured costs and durations, the negative-test table, the upgrade records and known limitations. The tables are re-renderable from `docs/pilot/data/*.json`. Quoted log lines are inline, because they are then the only durable copy. B-01's figures enter the comparison as numbers that `pilot-evidence.py sessions` computes from `audit-logs/B-01/run-*.json`, so one method produces both sides of the comparison.

**Pros:**
- The claim stays verifiable after GitHub's 90-day log expiry.
- No personal data or local paths reach the public repository.
- Derived data is enough to recompute the comparison, and the lint runs before a commit.
- Both sides of the B-01 comparison come from the same method.

**Cons:**
- Raw data is not in the repository, so re-deriving a figure needs the local `audit-logs/WF-003/` tree.
- The lint is a pattern check. It is a guard, not proof that no personal data is present.
- Adds tooling to maintain (`pilot-evidence.py` and its fixture tests).

### Option B — Commit `audit-logs/` into the repository (rejected)

**Pros:** complete; anyone with a clone can re-derive every figure.

**Cons:** the raw files hold workstation paths, the `.err` files name local configuration, and the telemetry stream carries account identifiers. In a public repository that is permanent, and removing it from history is not a reliable remedy. The files are also large.

**Rejected** because the privacy exposure is permanent and the size is out of proportion.

### Option C — Link to GitHub Actions runs only (rejected)

**Pros:** nothing is copied, so there is no privacy surface; run IDs and URLs are stable.

**Cons:** Actions logs expire after 90 days on this repository's default, so the failure lines the record quotes disappear. The B-01 measurements are not on GitHub at all, so the cost comparison cannot be linked to anything.

**Rejected** because the evidence would be lost within 90 days, and the B-01 side would have no source.

## Consequences

**Positive:**
- A reader on any clone sees the record, the numbers and the quoted failure lines.
- No personal data is committed, and the lint refuses local paths and e-mail-shaped values.
- The comparison uses one measurement method on both sides.

**Negative / trade-offs:**
- Re-deriving a raw figure needs the local `audit-logs/WF-003/` tree, which exists only on the workstation that ran the measurements.
- `EVIDENCE.md` tables should be re-rendered from the data, not edited by hand, so the two stay in step.
- Quoted lines are chosen by hand and must be checked for personal data before the commit.

**Risks:**
- The lint is a deny-list of known shapes, so an identifier that matches none of them passes. Mitigation: the key allowlist admits no free-form field, and `EVIDENCE.md` is reviewed before it is committed.
- If the local raw tree is lost, the derived data is the only evidence. Mitigation: the derived data keeps every raw value it was computed from (see ADR `20261203-headless-session-cost-accounting`).

## Compliance notes

- GDPR / data-protection impact: low. The repository holds no transcripts, telemetry streams or local paths. The personal data that the raw files contain stays on the workstation and is not transferred.
- Data residency: not applicable to the repository. The raw files never leave the machine.
- Audit trail: required. The raw `audit-logs/WF-003/` tree is the audit trail for the measurements, and `EVIDENCE.md` cites it by path. The repository does not hold it.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
