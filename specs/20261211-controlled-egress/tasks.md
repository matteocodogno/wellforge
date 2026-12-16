---
spec: 20261211
generated: 2026-12-11
synced: 2026-12-11
---

# Tasks: controlled egress (WF-008C)

The main loop executes T1–T7 sequentially, as independent work. One design review (risk critical) runs on plan.md
during T2. T8–T10 depend on integration or need a separate authorization.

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
- [ ] T8: integration with WF-008B (I1, I3, I4, I7 in integration.md) — after WF-008B merges
- [ ] T9: integration with WF-009 (I5, I6, I8–I12 in integration.md) — after WF-009 merges
- [ ] T9a: I13 trusted runner-side history verification (integration.md §4; H1–H8; mandatory before D7) — after WF-009 and WF-008B merge; D-NATCONT-1 stays until H1–H8 pass end to end. **Partial (2026-12-13, §4.4):** image definition, pin (unpublished, fails closed), verifier, runner half and done-gate binding implemented; H2–H6 and H8 tested. I13-P1 implemented (§4.4): gate runtime closure in both gate-runtime images, three-way digest provenance (`forgeworker.images`, `forge-node image pull`, `publish.py`), delegated gate mode (never accepts alone). Open: supervisor wiring (P2), H1 and H7 (integration CI), publication, the prepared `NATIVE_HISTORY_BACKENDS` widening
- [x] T9b: distinct container API-key adapter mode (integration.md §3.1), verified on the pinned CLI with synthetic credentials and a fake API before G2 (done 2026-12-16: limits wired, measured M1–M6 on the pinned binary, integration.md §3.1, §7.26)
- [ ] T9c: AC-6.2 / I15 credential delivery to the authorized isolated worker (transferred from WF-008B AC-7.2): A1-gated grant wiring, the in-worker digest probe, and K1–K8 in G1 with a synthetic value
- [ ] T10: protected Linux guest windows G1 (install, enforcement, I12c, I13) and G2 (D7 integrated acceptance, US-6), integration.md §2–3; critical path §5.6 — each window needs a separate authorization
