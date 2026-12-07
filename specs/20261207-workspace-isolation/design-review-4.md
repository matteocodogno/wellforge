# Fourth focused independent review — consolidated plan (2026-12-07)

Read-only; one /tmp experiment (deleted): PROVEN on SQLite 3.51.1 that a v1 connection's cached
`UPDATE tasks` statement aborts with `resource_obligation_open` after another connection adds the
v2 obligations table + trigger + `user_version=2` (autocommit and inside `BEGIN IMMEDIATE`).

| Finding | Mechanism (plan §) | Verdict / residual | Required local amendment |
|---|---|---|---|
| F1 closure/same uid | §5.1, §5.3, §3 | detection only, root of trust WF-008B; (PLAUSIBLE) `service_uid` may be set to an admin/console/operator uid → every check green | refuse when `service_uid` is in an admin group, owns a console/GUI session, or equals the recorded operator; U fixture |
| F2 unrestricted | §3, §10.4, §11, §1 | enforced on autonomous nodes; (PLAUSIBLE) a scheduler pointed at a `trusted_development` node gets host/unrestricted/grants without isolation | refuse the `scheduler` role and unattended entry points on `trusted_development` nodes; record `profile` in `attempt_bindings` and exposure rows |
| F3 stale controller | §8.1–8.7, §5.2 | core ordering holds; (PLAUSIBLE) barrier (b) canary taken before send can be the pre-restart one; epoch TOCTOU (low); admin `prune` removes tombstones; one-controller-per-process not enforced | (a) barrier canary recorded running AFTER the controller is verified dead; (c) `tombstone_lost` detection, prune forbidden on runtimes; (d) registration refuses a second role/attempt per process, dedicated controller process; tests |
| F4 obligations | §7.1–7.5 | sound (trigger premise PROVEN); (PROVEN, text) crash after 201 before confirm leaves `open` with no `open→released` path → stuck or false `never_created`; (PLAUSIBLE) `attested_loss` usable while the runtime is alive, then cleanup impossible | allow `open|unknown → released` on `removed(id)` when the journal holds the 2xx id (set `object_id`, `ever_held=1`); crash-after-201 test; refuse `attested_loss` while the runtime answers with continuity; census + removal-by-label on retired runtimes; insert trigger checks no seal |
| F5 continuity | §8.9, §7.7 | adequate for file copies/daemon replacement; block clones and store rollback undetected (stated) | `doctor`/negotiation refuse when an `ops.journal` names attempts/obligations the store lacks (rollback), and block while WellForge-labelled running untracked containers exist |
| WF-007 amendment | §7, §13 | sound; items as in F4 | — |

Medium: §3 "no exfiltration path: E" for `none` should read "no network path; artifact channel N for
granted values" (handoff is a deliberate outbound channel; redaction best effort).

Recommendation: **(A)** — ready for the maintainer's approval decision once the six local
amendments are in plan.md and §14, without another review cycle. Residual risks to accept
explicitly: closure is detection rooted in a WF-008B install that does not exist yet; profile
labels are administrator-asserted; block clones and store rollbacks; a frozen controller keeps
tombstones until reboot; exit-255 mapping verified on Docker 29.10.1 only; no credential
revocation; worker-derived git packs parsed on the host; same-uid compromise on
trusted-development nodes; volumes monitored, not capped. Sequencing advice: build and verify
T2 (WF-007 v2 + v1-client and direct-SQL suites) and T4–T7 (Engine client, fence, runtime,
quiescence against the fake daemon) first as a separate checkpoint.
