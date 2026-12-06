# 20261206 — History Is Imported as Recorded, Never Reconstructed

**Date:** 2026-12-06  
**Status:** Accepted (WF-007 spec, plan and this ADR approved by the maintainer 2026-12-06)  
**Deciders:** WellForge maintainers (WF-007 owner; the maintainer approved the spec on 2026-12-06 and its decisions D2 and D7)  
**Project:** wellforge (`wellforge-plugin/scripts/forgerun/` `importer.py` and `export.py`, `wellforge-plugin/scripts/forge-run.py`; existing readers `wellforge-plugin/scripts/run-report.py` and `forge-state.py`)

---

## Context

Run traces (`.forge/runs/<run_id>.json`, schemas `wellforge-run/v1`, `v2`, `v3`) are the only record of past runs. They are written once, at the end of a run, by a model following prose, with no schema file, no atomic write and no record of a run still in progress (`wellforge-plugin/skills/observability/SKILL.md:42-89`; the write rule "one file per run; never overwrite a prior run" is at `SKILL.md:210-211`). WF-007 moves operational state into a local SQLite store, so old traces must be brought in without becoming a second, invented history, and the same store must produce deterministic exports that the existing readers accept. The WF-006 workflow history (five fix rounds against a cap of two, with human-authorized extensions, and an eval that went FAIL 72.7 → PASS 84.5 → PASS 88.2 → PASS 86.4 after a reopen by revert) must survive as evidence, not be cleaned up.

## Decision

We will make SQLite the sole canonical operational state, so every file view (JSONL journal, v3 trace, historical export) is derived and never read back as state. We will import historical v1/v2/v3 traces as explicitly historical, read-only runs that keep their original bytes, their sha256, schema, source path and `imported_at`, and that have no execution events, approvals, timestamps or transitions the trace does not contain.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a record is made to look more complete, or more current, than the source it came from. Something fills a gap with a plausible value: a timestamp, a state, an approval, a terminal result for a run that never closed, or a field a newer format expects. Or a derived view is edited or re-read and treated as the fact it was generated from. In both cases the output reads as authoritative and nothing in it marks the gap or the origin. The defect is not in any one field; it is in letting the shape of a record say more than its source established.

The symmetric cases are where this is missed. **Inbound and outbound:** the importer fabricates facts on the way in; the exporter fabricates a `finished` or `verdicts` field on the way out for a run that is still open. **Read and write:** a reader that finds a field missing infers its value from a neighbouring one, and a writer that fills an absent field "to keep the schema valid" is doing the same. **Create, update and delete:** a second import with different bytes under an existing id quietly replaces the earlier record; an export is hand-edited and then treated as the record; an original file is rewritten during normalisation so that its hash no longer checks out. **Round trip:** re-serialising arbitrary historical input into a new canonical form destroys the bytes that a later reader would need to verify. **Claims:** an authorization recorded in a trace ("human-authorized extension") is stored as if it were verified; it is a recorded claim with a who and a when, not an authenticated approval.

Recognise it anywhere: a record gains a field, state, timestamp or approval that its source does not contain; a file that is a view of the store is edited or read back as input; an incomplete source produces the same output as a complete one; or a re-import or re-export changes bytes without changing the recorded hash. Ask: "what in this output was not in the source, and would the reader be able to tell?"

## Options considered

### Option A — SQLite canonical; historical import read-only with provenance; original bytes kept; exports derived (chosen)

Historical traces are stored with their original bytes, sha256, schema, source path and import time, as a `runs` row with `kind='historical'` and `state='closed'`. Facts are copied only as recorded facts flagged `historical`. No tasks, attempts, executions or events are created. Native runs replay deterministically from the journal. Exports (JSONL from one read snapshot; v3 trace; historical export that writes the stored original back, checked against its hash) are published atomically and can be regenerated. Open native runs are refused for v3 export (`run_open`). Missing fields stay absent. Recorded authorizations are stored as claims.

**Pros:**
- The history is queryable without anyone having to believe that a field was ever recorded when it was not.
- The original bytes and hash let a later reader verify any historical record against its source.
- Exports cannot become a second source of truth, so they can be regenerated or discarded.
- Existing readers keep their behaviour on v1–v3, and the WF-006 record is kept as evidence.

**Cons:**
- Historical runs carry fewer facts than native runs, and every query has to distinguish the two (`kind`).
- The store keeps original bytes, which are larger than the copied facts.
- Exports of historical runs do not have the canonical key order of native exports, so two export formats must be documented.

### Option B — Rewrite old traces into the new model (rejected)

**Pros:** one shape for every run; simple queries.

**Cons:** the rewrite would have to choose values for fields the old traces never recorded (for example per-task attempts, execution ids, or transition times), and the original would be gone.

**Rejected** because a rewrite turns absent facts into invented ones, and it discards the only copy of the source bytes.

### Option C — Reconstruct the missing events from the trace (rejected)

**Pros:** native-looking history for every run; uniform replay.

**Cons:** the trace holds the outcome, not the sequence. Any reconstructed event is a guess presented as a record, and a replay of it would reproduce the guess exactly.

**Rejected** because reconstruction is fabrication with a valid-looking audit trail.

### Option D — Require byte-identical round trips for arbitrary historical input (rejected)

**Pros:** every export could be diffed against its input.

**Cons:** a canonicalising writer would have to normalise arbitrary input, which changes the record; the normalisation rules would become part of the history.

**Rejected** because the original hash is kept instead, which proves the same thing about the source without rewriting it. Round trips are not required to be byte-identical.

### Option E — Exports as an editable second source (rejected)

**Pros:** a maintainer can fix a run by editing a file that is committed to the repository.

**Cons:** an edit to an export is an edit that the store does not see, so two sources disagree and the one that wins is arbitrary.

**Rejected** because the store must not read exports back as state; a correction is a recorded change in the store, or nothing.

### Option F — Append-only JSONL with file locks as the source of truth (rejected, spec D2)

**Pros:** no database dependency; the file is human-readable.

**Cons:** uniqueness, transactions and constraints would be re-implemented in application code, and concurrent writers depend on lock discipline that the repository does not have today.

**Rejected** in favour of SQLite (stdlib) with JSONL kept as a deterministic export.

## Consequences

**Positive:**
- Old history is queryable and verifiable against its original bytes, and it cannot be mistaken for a native run.
- A native run's export and replay are deterministic: identical state gives identical bytes, and a corrupted materialised table is repaired by replay.
- The WF-006 record (five fix rounds against a cap of two; eval reports FAIL 72.7, PASS 84.5, PASS 88.2, PASS 86.4; a reopen by revert) is a regression fixture, imported and exported without normalisation. The source is `specs/20261205-workflow-as-code/` (`eval-report-1-FAIL-72.7.md`, `eval-report-2-PASS-84.5.md`, `eval-report-3-PASS-88.2.md`, `eval-report.md`, and `decisions.md`).
- Fix-round extensions are recorded with who, when and scope, so the cap history can be read without the cap being enforced by the store.

**Negative / trade-offs:**
- Every consumer must branch on `kind` (historical vs native). A query that ignores it will present a historical run as if it had transitions.
- v3 export must refuse open runs, so a live run cannot be inspected through the v3 path until it closes; the JSONL journal is the way to see it.
- Historical exports carry the original content, so their key order and whitespace are those of the source.

**Risks:**
- *A reader treats a historical run's absent fields as "not applicable" rather than "not recorded".* Mitigation: absent fields stay absent in the store and in exports, and historical facts are flagged, so a query can tell the two apart.
- *A recorded authorization is read as a verified approval.* The store stores who and when as claims; nothing in the store authenticates them. Mitigation: the export and the schema name them as claims; enforcement of the cap is WF-010, not WF-007.
- *Exports published into the repository expose local data.* Run records include the worktree path (the `worktree` column), so an export of a run may contain a local path. The store and its original bytes are outside the repository (under the git common directory); an export that is committed is a copy. Mitigation: review exports before committing them, as with the pilot evidence rules in ADR `20261203-pilot-evidence-in-repo`. This is not yet enforced by a lint.
- *The importer accepts a trace that the existing readers reject, or the reverse.* Mitigation: the importer takes `ACCEPTED_SCHEMAS` and the `load_runs` shape rules from `run-report.py` by path, not restated (`run-report.py:23`, `load_runs` at `run-report.py:436-503`); a malformed trace is refused with nothing written.
- *A second import with the same run id and different bytes is silently accepted.* Mitigation: same run id with a different sha256 is `conflict`; the source is never modified.

## Compliance notes

- GDPR / data-protection impact: low. The store and the original bytes stay on the workstation and outside the repository. Exports may contain worktree paths and agent identifiers, so exports must be reviewed before any commit (see Risks).
- Data residency: not applicable to the store, which is local. Exports that are committed need review as above.
- Audit trail: required. Historical runs keep the original bytes and sha256 so the source can be checked; recorded authorizations are kept as claims, not as verified approvals.

## Amended 2026-12-06 (implementation)

What the built importer (`importer.py`, `export.py`; tests `forgerun-import.test.py`, `forgerun-export.test.py`) does where the plan was silent. The decision (import as recorded, never reconstruct) is unchanged.

- **Identity.** A trace with no `run_id` (the repository's own v3 fixtures have none) is named by its file stem, following the `.forge/runs/<run_id>.json` rule, and the provenance records `run_id_from = "filename"`. The same bytes are recognised by sha256 across any historical run id; a clash with a native run id is `conflict`; the same run id with other bytes is `conflict`.
- **Time and absent fields.** A historical run's `created_at` is the import time and `closed_at` is empty: nothing may be invented, and the trace's own `started` and `finished` stay in the original bytes. `feature` and `command` are `''` when the trace has none.
- **Original bytes are journal-stored.** The original text (strict UTF-8) is kept in the append-only `history.imported` journal event, with its sha256, schema, source path (repository-relative inside the work tree, otherwise absolute) and import time. No column and no schema step were added. A historical export writes those bytes back after checking them against the stored hash; a mismatch is `store_corrupted` and nothing is published. An export onto the source file itself is refused.
- **Amended 2026-12-06 (fix round 1, AC-7.2 "no host data").** The store keeps the source path exactly as recorded, but an export never carries a path outside the work tree: for an absolute source the JSONL header, the `history.imported` event and the recorded import result show only the basename plus `source_outside_worktree: true`; a repository-relative source is exported unchanged. The hash, schema and original bytes are untouched.
- **A repeat import is a no-op.** The same bytes under the same run id write nothing at all, not even a `requests` row. The consequence, stated rather than hidden: a reused `request_id` carrying other bytes after such a no-op is not detected as a request conflict; the run-id and bytes conflict still is.
- **Input limits.** Nesting deeper than 64 levels is `trace_invalid(reason=too_deep)`, decided by a bracket scan before parsing, with the interpreter's `RecursionError` kept as a backstop (the C decoder's behaviour on deep input varies by build and stack). `NaN` and `Infinity` are `not_json`. A trace is valid when `run-report.py`'s `load_runs` would keep it; parts that reader ignores are carried as warnings, with the original kept.
- **Facts are copied only when dict-shaped.** Other entries (a string in `env_faults`, say) are listed as skipped, and fields with no fact kind (`gates`, `notes`, `post_close_corrections`, `eval`, `worktree`, `tokens`) live only in the original bytes. Nothing is derived: no `agents` without agent facts, no tokens, cost, `plan_sha256` or rigor.
- **No fabrication in exports either.** The v3 export refuses a run that is not `closed` (`run_open`; `recovery_required` and `needs_human` runs count as not closed), and an absent fact stays absent in the trace. Unusable facts are omitted from the trace, listed as `skipped`, and kept in the JSONL.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
