---
spec: 20261211
generated: 2026-12-11
synced: 2026-12-27
---

# Tasks: controlled egress (WF-008C)

The main loop executes T1–T7 sequentially, as independent work. One design review (risk critical) runs on plan.md
during T2. T8–T10 depend on integration or need a separate authorization.

Re-synced 2026-12-27 with the approved spec amendments A1–A4 and AC-5.4 (`decisions.md`) and the synchronized
`plan.md` (§2, E17, §14): AC-5.4 is covered by T11; AC-5.3 and AC-6.1 evidence by T12. No task was added or reopened. Re-checked after plan.md recorded the approval (22e5584).

- [x] T1: spec, plan, ADR, decisions, and the code amendment to WF-008A §5.4 — refs: all — deps: none
  - touch: `specs/20261211-controlled-egress/*`, `docs/adr/20261211-controlled-egress-relay.md`, `specs/20261207-workspace-isolation/plan.md` (§5.4 codes), `AGENTS.md` (ADR index)
- [x] T2: policy contract `egress.py` (catalogue, canonical host, snapshot, digests) — refs: AC-1.2–1.4 — deps: T1
  - touch: `wellforge-plugin/scripts/forgeworker/egress.py`, `wellforge-plugin/scripts/tests/forgeworker-egress.test.py`
  - done when: E1 passes, positive and negative
- [x] T3: relay and forwarder `egress_relay.py` — refs: AC-3.x — deps: T2
  - touch: `wellforge-plugin/scripts/forgeworker/backends/egress_relay.py`, `forgeworker-egress.test.py`
  - done when: E5–E10 pass with deterministic fixtures, and the targeted mutants are all killed
- [x] T4: container backend (stack, verification, launch, cancel, health), probe `egress` mode, bootstrap `--egress-proxy` — refs: AC-2.x, AC-4.2, AC-4.3, AC-5.x — deps: T3
  - touch: `backends/container.py`, `backends/probe_script.py`, `adapters/worker-image/bootstrap.py`, `credentials.py`, `forgeworker-backends.test.py`
- [x] T5: negotiation, authz and grants, plus request plumbing — refs: AC-1.1, AC-1.5, AC-4.1, AC-4.4 — deps: T4
  - touch: `policy.py`, `authz.py`, `errors.py`, `run.py`, `forge-worker.py`, `forgeworker-policy.test.py`, `forgeworker-run.test.py`, `forgeworker-base.test.py`
- [x] T6: real-daemon suite and CI wiring — refs: E4, E11, E12, E14; AC-4.2 — deps: T5
  - touch: `wellforge-plugin/scripts/tests/forgeworker-docker.test.py` (section X, decisions), `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: CI is green on rootful and rootless (≤ 3 iterations)
  - status: done in CI iteration 2 (workflow_dispatch run 48897597400, commit 1753a5e): forgeworker-docker 227/0 on rootful
    (Docker, overlay2, AppArmor) and on rootless dockerd, section X included; forgeworker-egress 359/0 in plugin hooks.
    Iteration 1 (run 48896285723) was green on both real-daemon jobs; it failed only on an E1 fixture under Linux `/tmp` (mode 1777).
    The Docker Desktop dry run (29/0) is development-only, not evidence.
- [x] T7: docs, README and site; the worker-image definition for the real harness (prepared, not built) — deps: T5
  - touch: `docs/FEATURES.md`, `docs/plans/PLAN.md`, `README.md`, `site/index.html`, `AGENTS.md`, `adapters/worker-image-claude/*`
- [x] T7a: acceptance corrections (2026-12-12, authorized)
  - The enforcement image is bound to the library pin.
  - I11: the enforcement-loss outcome.
  - I12: per-container nonces, plus crash-recovery coverage.
  - Touch: `egress.py`, `run.py`, `backends/container.py`, `forgeworker-run.test.py` (X4–X6), `tests/forgeworker_kernel.py`.
  - Status: deterministic suites green locally. Not Linux-CI-verified; this goes into the integrated candidate.
- [x] T8: integration with WF-008B (I1, I3, I4, I7 in integration.md) — after WF-008B merges — **QE-verified 2026-12-19** (candidate code 43dfe3a, CI run 17 = 50471662234 green): I1 catalogue slot + I3 doctor `egress` check + I4 `image pull --kind enforcement` on the installed node (G1 `I1 PASS`, `3 PASS doctor egress`, `4 PASS`, integration.md §7.25); I7 is WF-009 B-1, delivered there (forgesched-request B-1 regression, 699/0); see qe-report.md
- [x] T9: integration with WF-009 (I5, I6, I8–I12 in integration.md) — after WF-009 merges — **QE-verified 2026-12-19**: I5, I6, I8–I12, I11a, I12a–c implemented and tested (forgesched-request 699/0, forgesched-policy 546/0, forgeworker-run 382/0, forgeworker-backends 763/0, forgeworker-egress 385/0) and exercised on the installed node (G1 §7.25: x-egress 108/0 incl. X7 I11a and X8 I12c, g-crash 23/0, `I11 PASS`, restart/cancel phases); I9/I10 and the API-key mode by T9b and D7 §7.42; see qe-report.md
- [x] T9a: I13 trusted runner-side history verification (integration.md §4; H1–H8; mandatory before D7) — after WF-009 and WF-008B merge; D-NATCONT-1 stays until H1–H8 pass end to end. **Partial (2026-12-13, §4.4):** image definition, pin (unpublished, fails closed), verifier, runner half and done-gate binding implemented; H2–H6 and H8 tested. I13-P1 implemented (§4.4): gate runtime closure in both gate-runtime images, three-way digest provenance (`forgeworker.images`, `forge-node image pull`, `publish.py`), delegated gate mode (never accepts alone). Open: supervisor wiring (P2), H1 and H7 (integration CI), publication, the prepared `NATIVE_HISTORY_BACKENDS` widening — **Completed and QE-verified 2026-12-19** (the "Partial" note above is historical): supervisor wiring (P2) §4.4, `NATIVE_HISTORY_BACKENDS` widened in round 3 (§7.12), images published (§7.8, §7.10, §7.19); H1/H7 on the real daemon (G1 `6-H1-H7 PASS` 23/0; CI 17 `forgesched-nativecontainer-docker` 31/0), H2–H6/H8 deterministic (forgesched-nativecontainer 89/0; forgesched-historyverify 106/0 with real betterleaks in CI 17) and the delegated gates plus pinned verifier on the installed node (G1 `run PASS` prepare#hv1/verify#hv1; D7 §7.42); see qe-report.md
- [x] T9b: distinct container API-key adapter mode (integration.md §3.1), verified on the pinned CLI with synthetic credentials and a fake API before G2 (done 2026-12-16: limits wired, measured M1–M6 on the pinned binary, integration.md §3.1, §7.26)
- [x] T9c: AC-6.2 / I15 credential delivery to the authorized isolated worker (transferred from WF-008B AC-7.2): A1-gated grant wiring, the in-worker digest probe, and K1–K8 in G1 with a synthetic value — **QE-verified 2026-12-27 (98a3075):** K1–K8 evidenced on the installed node, K3 included (G1 window A §7.64.4: the synthetic value absent from the ungranted concurrent worker, the relay, the forwarder and the other live containers; short-lived containers by the event-stream method); the 2026-12-19 'NOT verified' finding (K3 missing) is kept in qe-report.md History
- [x] T10: protected Linux guest windows G1 (install, enforcement, I12c, I13) and G2 (D7 integrated acceptance, US-6), integration.md §2–3; critical path §5.6 — each window needs a separate authorization — **QE-verified 2026-12-19**: G1 official PASS (§7.25, guest wfg1-197e4ecb, PASS=190 FAIL=0 BLOCKED=0; install, enforcement, I12c, I13) and G2/D7 PASS (§7.42, replacement attempt, guest wfg1-cbfb4154, PASS=117 FAIL=0; elements 1-6, N3, N5, revocation); earlier failed attempts §7.30/§7.32/§7.38/§7.41 preserved; see qe-report.md. **Re-verified 2026-12-27 on the final bundle:** G1 windows A (§7.64.4) + B suites-only (§7.64.6, reuse proof) and the D7 rerun PASS (§7.64.9, guest wfg1-9ceff098, PASS=114 FAIL=0; revocation by operator console only), after the unpaid rehearsal (§7.64.7)
- [x] T11: the Linux egress guard (D1 as amended 2026-12-22; spec amendment A1) — refs: AC-5.4 — deps: T8. Implemented in
  the operator-authorized product rounds of integration.md §7.56 (guard), §7.60 (durable fail-closed) and §7.64 (fresh
  runtime directory, the node requires its user manager). It is evidenced by G1 window A's `net` (5.2b), `guard` and
  `reboot` phases (§7.64.4) and by CI run 51396241879. Recorded as a task on 2026-12-27, when the spec was aligned; its
  verification is this round's QE.
  - touch: `wellforge-plugin/scripts/forgenode/egressguard.py`, `install.py`, `service.py`, `doctor.py`, `layout.py`, `wellforge-plugin/scripts/tests/forgenode-egressguard.test.py`, `docs/NODE-DEPLOYMENT.md`
- [x] T12: evaluation remediation (operator 2026-12-27, integration.md §7.65) — refs: AC-5.3, AC-6.1 — deps: T10. X10,
  the real-daemon cross-run case (targeted run 52144391912: success on rootful, rootless and arm64); the explicit AC-6.1
  judge over the preserved D7 diagnostics; the spec amendments A1-A4; `ledger.md`; the PASS-count correction.
  - touch: `wellforge-plugin/scripts/tests/forgeworker-docker.test.py`, `scripts/tests/wf008c-ac61.py`, `scripts/tests/wf008c-ac61.test.py`, `.github/workflows/ci.yml`, `specs/20261211-controlled-egress/*`
