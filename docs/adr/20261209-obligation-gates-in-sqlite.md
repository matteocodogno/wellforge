# 20261209 - Obligation Gates and Lifecycle Live in SQLite Triggers, Not in the API Alone

**Date:** 2026-12-09  
**Status:** Accepted (implemented 2026-12-09 for WF-008; real-runtime CI verification of T14 is pending and is not claimed here)  
**Deciders:** WellForge maintainer (WF-008 owner; plan `specs/20261207-workspace-isolation/plan.md`, approved 2026-12-07, amended 2026-12-08 and 2026-12-09)  
**Project:** wellforge (`wellforge-plugin/scripts/forgerun/migrations.py`, `obligations.py`)

---

## Context

WF-008 adds managed-resource obligations to the WF-007 store (schema v2): a record that a Docker resource may exist and must be verified released before its task is reassigned or its run closed (`docs/adr/20261207-managed-resource-obligations.md`). A rule "no claim, completion, ready or close while an obligation blocks" can live in the store's API or in the database. The API is the only writer the new code controls: the **released v1 client** (`plugin-v2.80.0`), a connection opened before the migration with cached statements, and any direct SQL do not call it.

## Decision

The obligation graph and the gates are enforced by **triggers in the database**, created by the v2 migration in one `BEGIN IMMEDIATE`, and the API checks the same gates first only to return a useful `resource_obligation_open`. Concretely (plan 7.3):

- A `BEFORE UPDATE` trigger on `resource_obligations` aborts unless the transition is a row of the transition table, the revision increases by one, identity columns are unchanged, and the evidence columns (`object_id`, `ever_held`, `barrier_ref`, retirement and `unused` evidence) satisfy their rules. Inserts must match an attempt binding, an unsealed active attempt and a native open run; there are no deletes on the five new tables.
- Gates G1 claim, G2 complete, G3 lease release, G4 ready and G5 run close abort for every writer; G6 (attempt resolution by recovery) stays allowed because it is an observation about the session, not about resources.
- The gates hold against `INSERT OR REPLACE`, `UPDATE OR REPLACE` and UPSERT with `recursive_triggers` off, without relying on connection-local PRAGMAs: BEFORE INSERT/UPDATE replacement guards raise SQLite's own `UNIQUE constraint failed` text so a plain duplicate keeps its mapping (plan 19 A4, 19.1 N3).
- Every v2 write transaction reads `PRAGMA user_version` after `BEGIN IMMEDIATE` (not 2: `schema_unsupported`) and re-verifies the trigger and table set when `PRAGMA schema_version` changed (`store_corrupted` on mismatch). `doctor` verifies the set by name and SQL hash.
- Triggers are **not** protection against a principal with unrestricted database or schema access (M1): a compromised control-plane identity can forge everything. `plans` and non-obligation `tasks` are not replacement-guarded; that is an accepted residual.

## Failure shape

A safety rule enforced only in the code path its author wrote is bypassed by every writer that does not use that path: an older client, a held connection, a script. The rule must be checked where the data is, so the weakest writer is as safe as the strongest. Recognise it wherever a client-side check is cited as the reason a state "cannot" occur.

## Options considered

### Option A - Triggers plus per-transaction schema revalidation (chosen)

The backstop holds for the released v1 client, checked by a suite that replays claim, complete, `resolve(ready)`, administrative end, `close_run` and `resolve(run, closed)` through the v1 client (`forgerun-v1client.test.py`, with the released tree committed as a fixture) and by direct SQL.

### Option B - API-only gates (rejected)

**Rejected.** A pre-migration v1 client, opened before the migration and checking the schema version only at open, bypassed every gate (DR3 F4, proven). Direct SQL bypasses the API entirely. The simplicity of one schema change and no triggers does not buy a boundary.

## Consequences

**Positive:** the obligation invariant holds for any writer that is not the database's administrator; the test suite can attack it with real processes.

**Negative:** triggers cost write time on large stores (a plan-15 risk, checked by a T2 benchmark); a unreleased development v2 database created before remediation round 2 is refused (`schema_unsupported`, reason `dev_schema_outdated`), not silently upgraded and not destroyed.

**Limitations:** the store is not tamper-proof; the trigger set protects against mistakes and legacy clients, not against its own administrator.

## History

- **2026-12-09.** Written from plan.md section 7.3, 13, 19 A4, 19.1 N3 and the final code (T15). The released WF-007 v1 client is the adversary this decision is checked against.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
