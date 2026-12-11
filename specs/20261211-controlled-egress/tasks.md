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
- [ ] T6: real-daemon suite and CI wiring — refs: E4, E11, E12, E14; AC-4.2 — deps: T5
  - touch: `wellforge-plugin/scripts/tests/forgeworker-docker.test.py` (section X, decisions), `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: CI is green on rootful and rootless (≤ 3 iterations)
  - status: section X passed 29/0 in a development-only dry run on Docker Desktop (not evidence); CI pending
- [x] T7: docs, README and site; the worker-image definition for the real harness (prepared, not built) — deps: T5
  - touch: `docs/FEATURES.md`, `docs/plans/PLAN.md`, `README.md`, `site/index.html`, `AGENTS.md`, `adapters/worker-image-claude/*`
- [ ] T8: integration with WF-008B (catalogue location, doctor `egress`, `cloud_connected` pin) — after WF-008B merges
- [ ] T9: integration with WF-009 (envelope `egress_profile`, gates on `none`, verifier registration, container harness adapter) — after WF-009 merges
- [ ] T10: Lima window (`lima-rootless`) and the real-harness acceptance (US-6) — each needs a separate authorization
