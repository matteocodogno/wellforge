# Third independent review — F1–F5 and the WF-007 obligations amendment (2026-12-07)

Read-only; only `otool -L` / `ls -ld` run. Labels: PROVEN / PLAUSIBLE / SPECULATIVE.

| Item | Verdict | Key remaining counterexamples |
|---|---|---|
| F1 closure | PARTIALLY RESOLVED (CLI/plugins removed; closure incomplete) | (PROVEN) native library dependencies outside the closure: Homebrew Python's `_sqlite3`/`_ssl` and git load dylibs from operator-writable `/opt/homebrew/opt` → code execution as the service uid inside the WF-007 store engine; (PLAUSIBLE) process environment (`PYTHONPATH`, `.pth`, env via sudo/launchd) unchecked — require `python -I -S`; no negative test for the closure |
| F2 unrestricted | NOT RESOLVED in WF-008 by design (WF-008C) | "autonomous production profile unavailable" is a statement, not code; (PLAUSIBLE) Lima usernet exposes every Mac loopback service, denylist probes miss unlisted ones; (PROVEN, text) AC-4.5 still names WF-009 instead of WF-008C |
| F3 stale controller | PARTIALLY RESOLVED (lock-then-seal sound for locked paths) | (PLAUSIBLE) verifier kills verifier (verifier hold bounded by 300 s not T_v; "terminate holder pid" may hit a scheduler process or the verifier itself); stale holder record before re-journaling; children survive a pid kill (use process groups); sleep/wake makes wall-clock `T_settle` elapse with no daemon progress → false `never_created` and an untracked orphan; worker external actions with granted credentials outlive the container (no revocation) |
| F4 obligations | PARTIALLY RESOLVED (API-level reversed-`done` and human fabrication closed) | (PROVEN, code) a long-lived v1 client opened before migration bypasses every gate (version checked only at open); (PROVEN) tasks of non-open runs are never verified (`recovery.py:460-470`) → a `plan_corrupted` run keeps a live worker indefinitely; (PROVEN) `verify()` takes inspection results as data — forgeable by any process with the control-plane uid; lifecycle/recovery hooks unspecified (reason sets, `_decide`/`_view`, per-effect verifier interface) |
| F5 continuity | PARTIALLY RESOLVED (largely) | (PLAUSIBLE) cloned node via Migration Assistant / Time Machine / `limactl clone` copies node id + store + VM + sentinel → both nodes see "legitimate restart"; (PROVEN, design) lost continuity (VM recreated, factory reset) is a permanent dead end; daemon restart without VM reboot keeps `boot_id` (low impact) |
| WF-007 amendment | PARTIALLY RESOLVED | enforcement depends on all writers running v2 and on trusted `verify()` callers; `held → unknown → never_created` legal (should require `released` for anything ever held) |

New issues: Q1 lacks the archive endpoints that `docker cp`-style provisioning/handoff need;
the `boot_id` negotiation helper creates a container with no obligation; `T_boot` not validated
against the lease margin. Inconsistencies: fencing ADR stale (dangling `may_execute`, numeric
timeouts, network endpoints, effects wording); obligations ADR vs plan transition table;
superseded plan text still present (risk for `/wellforge:tasks`); spec label collisions (no D8
label in the D1–D9 section; D5 means two things).

Decisions for the maintainer (reviewer's list): SQLite-trigger gates vs API-only; control-plane
uid in the TCB for evidence; exit for a lost/replaced daemon; hardware-bound node identity and
clone handling; holder process model; transitive native libraries / self-contained
interpreter; code-level refusal of `unrestricted`+grants in the autonomous profile; credential
revocation on reassignment; recover policy for non-open runs.
