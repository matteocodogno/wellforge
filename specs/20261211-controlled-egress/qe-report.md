## QE verdict: FAIL        (measured at 4da6046; candidate code identical to CI-tested 43dfe3a)

Rigor `production`, risk critical, full profile, full mode (not advisory). One defect, narrow: AC-6.2 scenario K3 was never
evidenced on the installed node (D1 below). Everything else verified. No product code changed; no test added (no test gap
found that tests could close). Evidence read: `integration.md` §7.25, §7.39–§7.42, `g1/RUNBOOK.md`, host evidence files
`evidence-wfg1-197e4ecb.txt` (G1) and `evidence-wfg1-cbfb4154.txt` (D7 PASS), CI run 50471662234 (read with `gh run view`).

| Check | Threshold | Actual | Result |
|---|---|---|---|
| Open tasks T8, T9, T9a, T10 | complete from evidence | all four verified, ticked in tasks.md | ✓ |
| Open task T9c (AC-6.2 / I15) | K1–K8 in G1 | K3 not run on the installed node | ✗ |
| AC coverage | 24/24 | 23/24 proven; AC-6.2 incomplete (K3) | ✗ |
| Deterministic suites run here | all pass | 22 suites, 0 failed (list below) | ✓ |
| Real-daemon / guest evidence | G1 and D7 PASS | G1 PASS=190 FAIL=0 BLOCKED=0; D7 PASS=117 FAIL=0 BLOCKED=0 | ✓ |
| CI on the candidate | green | run 17 (50471662234) on 43dfe3a: success, 65 jobs, 3 skipped as usual | ✓ |
| Repo-local hygiene (diff vs main base 93e4945) | no secret shapes, no local paths, linear, Conventional Commits | 0 hits, 0 hits, 0 merges, 0 non-conforming of 123 commits | ✓ |
| Mutation (changed lines) | gate threshold at production | not run: no mutmut/uv/pytest setup (suites are bespoke harnesses). Feature's own targeted mutants run inside forgeworker-egress (4 mutant groups, all killed, suite green) and forgesched RP mutation checks (§7.39) | ADVISORY, not run |
| Security floor / SAST / commit-lint on PR (CI-only) | run on the judged commit | no PR exists yet; CI run 17 is the integration run, not the PR checks. Run 18 (the protected PR) is the evidence | BLOCKED until run 18 |
| Coverage / lint / typecheck gates | n/a for this repo | the repo's gate is `check-all.sh` (passed on 43dfe3a per §7.40) and CI 17 | ✓ (cited) |
| Design states / exploratory UI | n/a | no UI | n/a |

The BLOCKED row is a CI-only check with no run on this commit; it consumes nothing and is expected to be read from run 18.
It does not decide this verdict (the ✗ rows do).

### Defect

**D1 (AC-6.2, T9c): K3 never executed on the installed node.** Spec §2.3 step 6a K3 requires the synthetic value to be
probed `absent` from the relay, forwarder, the sandbox's other containers, the history verifier, gate attempts and an
ungranted concurrent worker, with the same digest probe, on the real node. `evidence-wfg1-197e4ecb.txt` has no K3 line
(phases present: K1, K2, K5, K7, K8, `run`); `g1-guest.sh` has no K3 step; `RUNBOOK.md` lists "6a K2–K6" under `run`, but
`run` records only the granted worker's `match`, the A1 consumption and the exposure. §7.25 reports "every phase passed",
which is true of the phases that exist. Evidence that does exist for K3: by construction and deterministic only
(`forgeworker-i15` K3: granted controller environment holds exactly its slot, ungranted gets nothing, worker without grant
`absent`; `forgeworker-backends:1528` relay/forwarder carry no credential; `forgesched-nativecontainer` H1: gate and
verifier attempts have no grants; K7 leak searches over state, logs, journald and 136–139 process snapshots found 0 hits,
but those snapshots were taken after the runs, not against live sibling containers). K4-negative (wrong expected digest ->
`mismatch`) is deterministic only (`forgeworker-i15`); K6 is covered on the node by N3 (a run without its record is refused,
no exposure), the K8 `credential_unavailable` refusal, the restart check "no credential-bearing success without its consumed
A1" and D7's review attempt receiving its own fresh copy after execute. This is a missing node probe, not a product
defect, and needs no product fix. **Closes by** either (a) an operator decision to accept the deterministic and
by-construction K3 evidence as recorded debt and tick T9c, or (b) a K3 probe in a future separately authorized window.
New since the fix? Not applicable (first QE pass for this feature). Missed earlier: yes, by G1's driver and by §7.25's summary.

### Per-task decisions

- **T8 verified, ticked.** I1: `/etc/wellforge/egress.json` root 0644, layout entry `egress_catalogue`, `forge-node verify` clean (G1 `I1 PASS` x2). I3: doctor `egress` check `ok` after provisioning, `artifact_unverified` before (G1 `3 PASS doctor egress`); forgenode-doctor 609/0. I4: `image pull --kind enforcement` by digest, Id equals pin (G1 `4 PASS`); forgenode-images 111/0. I7: B-1 is WF-009's (decisions.md D1 there; forgesched-request 699/0 includes its regression); WF-008C changes nothing, as the row states.
- **T9 verified, ticked.** I5 `NETWORK_POLICIES` + `egress_profile` + container-only refusal (`request.py:85,248-255`; forgesched-request 699/0). I6 `GATE_NETWORK = "none"` (forgesched-policy 546/0). I8 the A1 verifier is registered by the node (`attempt_auth.py:320`), nothing test-only in forgenode/forgesched (grep), G1 `authorizations ok`. I9/I10 bootstrap sets `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`/`DISABLE_AUTOUPDATER`, API-key mode (T9b), D7. I11 `egress_enforcement_lost` is a never-retried failure class (`policy.py:198`); G1 `enforcement` phase `I11 PASS`. I11a deterministic (forgeworker-run C3a/C3b, case (e)) and real daemon (X7). I12/I12a/I12c real daemon X8 and `g-crash` 23/0; I12b X5b on the fake daemon; restart-mid-attempt PASS on the installed service.
- **T9a verified, ticked** (its "Partial" text is historical). Supervisor wiring P2 §4.4; `NATIVE_HISTORY_BACKENDS = ("host", "container")` (`request.py:601`, round 3); images published; H1 and H7 on the real daemon (G1 23/0; CI 17 31/0); H2–H6 and H8 deterministic, with the secret-scan halves run by real betterleaks 1.9.0 in CI 17 (forgesched-historyverify 106/0 there; locally and in G1 supplementary those halves SKIP, stated); installed-node `run` shows `prepare#hv1`/`verify#hv1` accepted by the pinned verifier image, repeated in D7. Reservation: H2–H6/H8 are not repeated against the installed service individually, only H1/H7 and the delegated happy path; §4.3 says "repeated in G1" and §7.25 accepted that form.
- **T9c NOT verified, left unticked** (D1).
- **T10 verified, ticked.** G1: §7.25, guest wfg1-197e4ecb, install, enforcement, I12c, I13 (x-egress 108/0, g-crash 23/0, H1-H7 23/0, 9 supplementary suites, installed `run`/`restart`/`cancel`/`enforcement`/`tamper`/`wiring` phases, A20, host invariants unchanged, guest destroyed). G2/D7: §7.42, guest wfg1-cbfb4154, elements 1–6, N3, N5 (0 hits in 14 locations), revocation (`d7revoke`: 401 on the revoked key, slot absent, `credential_unavailable` after restart), wrapup 82 obligations released, 0 unreconciled. Spend USD 0.0084 for the run. Earlier failures §7.30, §7.32, §7.38, §7.41 are preserved in the record. N1 (profile without the provider host) and the labelled N6 were not run as such; N2/N4 and "proxy env unset and set" are covered by X1/X2/X7 in G1 and the per-run self-check denials in the D7 relay log.

### AC map (24 ACs)

| AC | Proof |
|---|---|
| 1.1 | forgeworker-policy (none/run-local/unrestricted unchanged, `allowlist` -> `network_policy_unsupported`, 16 refs), forgeworker-egress E16; no downgrade: forgeworker-run |
| 1.2 | forgeworker-egress E1 (42 checks: unknown/missing/unprotected/malformed catalogue), forgeworker-policy E2 (profile under another policy refused, 13) |
| 1.3 | forgeworker-egress E1 negatives (wildcard, IP, trailing dot, port, >16, duplicate) |
| 1.4 | forgeworker-egress E1 digests; forgeworker-backends labels; G1 `I1 PASS` policy digest bound in the A1 record (K2) |
| 1.5 | forgeworker-policy (12 `egress_not_authorized`, `register_egress` once, TD record); installed: G1 K2/K5, N3 in D7 |
| 2.1–2.3 | forgeworker-backends (pod, forwarder, relay specs; uid, caps, ro root, nnp, pids, image, `ttl_s`); real daemon X1–X4, E11 (G1 x-egress 108/0, CI 17 rootful and rootless) |
| 2.4 | forgeworker-egress/backends (only `HTTPS_PROXY`/`https_proxy`); X2 with proxy env unset and set |
| 3.1–3.6 | forgeworker-egress E5–E10 (385/0, targeted mutants killed) |
| 4.1, 4.4 | forgeworker-policy (21 self-test/verified-checks refs), forgeworker-backends |
| 4.2, 4.3 | forgeworker-backends, X1/X2 real daemon, per-run launch verification in G1 `run` and D7 relay logs |
| 5.1, 5.2 | forgeworker-run (I11, I11a, X4–X6), X5–X9 real daemon, G1 `enforcement`/`restart` |
| 5.3 | X (E14) real daemon, per-run pod/bridge/volume |
| 6.1 | D7 §7.42: execute + review each through the relay to `api.anthropic.com:443` only, pinned CLI, `claude-haiku-5-5` only, verified termination and cleanup; refusals from X1/X2 on the published image and the per-run self-check denials |
| 6.2 | K1, K2, K5, K7, K8 on the node (G1); K4/K6 as above; **K3 missing** (D1) |

### Suites run here (python 3.13 venv, sqlite 3.54.1, no Docker, no network)

forgesched-nativecontainer 89/0; forgesched-supervisor 217/0; forgeworker-run 382/0 (run 4 times, all green: the unreproduced C1 `TypeError` of decisions.md "Independent checkpoint" did not recur); claude-code-adapter 40/0; wf008c-node-diag 0 failed (57 PASS lines); wf008c-pinned-images exit 0 (3 images pinned); forgeworker-egress 385/0; forgeworker-backends 763/0; forgeworker-policy 247/0; forgeworker-i15 26/0; forgeworker-a1 107/0; forgerun-a1 76/0; forgenode-egress 77/0; forgenode-policy 100/0; forgenode-doctor 609/0; forgenode-wiring 91/0; forgenode-images 111/0; forgesched-request 699/0; forgesched-policy 546/0; forgesched-delivery 396/0; forgesched-gateway 161/0; forgesched-historyverify 98/0. Skipped here and stated: claude-code-apikey-limits (needs the pinned CLI; CI 17 job "API-key mode limits" passed), claude-code-settings-boundary (Linux only; CI 17 passed), historyverify H3/H6 secret-scan halves (no betterleaks; CI 17 ran them), forgeworker-credentials bootstrap exec (Linux), real-Docker suites (CI 17 and G1). The worktree was clean after the runs.

### Stale cells (judge by the later records)

`integration.md` §1: I1 ("no slot"), I3, I4, I5, I8 ("Nobody"; the A1 verifier now exists, a production-rollout decision remains), I9, I10 ("made at T9"), I11 ("T9: map"), I11a, I12a, I12c ("Open"), A1 ("Open: implement"), I13 ("keep D-NATCONT-1"; widened in §7.12), I15 ("T9 grants wiring plus probe"). Headings and prose: §2 "prepared; do not start", §2.3 "Runbook … not run", §3 "prepared, not authorized", §4 "design, not implemented", §4.4 "Prerequisites found at implementation" (D-NATCONT-1 and `NATIVE_HISTORY_BACKENDS` stay `("host",)`), "Integration CI (the single remaining iteration)". `tasks.md` T9a "Partial" note (annotated). `decisions.md` "The allowlist is not widened" is historical. `spec.md` frontmatter `status: approved` is lifecycle, set by the done step.

### Recorded debt, assessed (none blocks closure on its own; K3 is the only blocker)

- **AC-prose integrity gap (§7.39, RP-4 `KNOWN GAP`):** acceptable as recorded debt. It is pre-existing, asserted by a test that flips when fixed, guarded by the independent review (RP-3, never exempted), and fixing it needs the pinned gate runtime and verifier image (republication, unauthorized). It must stay in the security review's scope (the coordinator already requires that). It does weaken one control: a blind-PASS review plus a spec-prose rewrite is accepted. Real-model evidence for the review is one PASS (D7), not an adversarial test.
- **Plugin-version coupling (gate-runtime digest includes `plugin.json`, §7.18):** acceptable; every plugin release forces image republication and re-pin, which fails closed (CI pin check, node three-way check). Cost, not risk.
- **Durable workspace provisioning provenance (WF-013/WF-018, §7.36):** acceptable; the operator accepted the combined evidence explicitly, and the installed node cannot prove after the fact which history a worker held. Detection, not prevention.
- **Rehearsal A stopped (§7.35):** acceptable. It was a rehearsal-tooling defect, not a pass, and is superseded by the installed-node D7 PASS (`closed accepted`, review passed with the §7.39 provenance), CI-17 real-daemon `check_run`, and rehearsal B. Review-workspace depth on the node remains un-evidenced, which is the WF-013/WF-018 debt above.
- Also noted: D7 shows one real-model review PASS; model behaviour on adversarial specs is unexercised.

### Done-gate notes (forge-state `done_gate`, read with `forge-state.py --json`)

With the trace below it reports: 1 of 14 tasks unchecked (T9c), QE FAIL, security absent, no eval-report. **Evidence-v1 caveat for the re-run:** the task-text pointers added to `tasks.md` are an input change (only checkbox ticks and lifecycle frontmatter are bookkeeping), so a QE PASS must be recorded with its `revision` set to the commit that contains them, or the done gate reports "qe evidence no longer applies". The trace is `.forge/runs/2026-12-19T12-00-53Z-implement-20261211-controlled-egress.json` (gitignored in this repository; `verdicts.qe: FAIL`, `evidence.qe` revision `4da604694b294944adedd5129642aeee15e29666`, environment 2.83.0, policy evidence-v1, scope full).

### Blocked

- PR-level CI-only checks (security floor / betterleaks over history, SAST, commit-lint, linear-history) on the judged commit: no PR and no run exist; need CI run 18 on the protected PR. Locally substituted, not equal: secret-shape and local-path scan of the diff (0 hits), history linear, 123 commits all Conventional.
- Mutation pass: not run (no supported runner for these suites).

### Environment faults

None. (No `timeout` binary on macOS: my own wrapper error, rerun without it.)

### Recommendations

owasp-reviewer: yes, mandatory at production and critical risk: credential delivery, relay input parsing, A1 authorizations, protected paths, and the AC-prose gap in scope.
Tests added: none. Files changed by this pass: `specs/20261211-controlled-egress/tasks.md`, `specs/20261211-controlled-egress/qe-report.md`, `.forge/runs/2026-12-19T12-00-53Z-implement-20261211-controlled-egress.json` (ignored by git).
