---
spec: 20261211
generated: 2026-12-11
synced: 2026-12-12
---

# Tasks: autonomous deployment (WF-008B)

T2–T7 touch disjoint files, so they run in parallel after T1. There is one design review (critical risk), on `plan.md`.
T11 and T12 are deferred: each needs its own authorization or the WF-009 merge. T13 runs only after both.

- [x] T1: package skeleton, errors, layout (the single source of paths and modes) — refs: AC-1, AC-2, AC-3 — deps: none
  - touch: `wellforge-plugin/scripts/forgenode/__init__.py`, `wellforge-plugin/scripts/forgenode/errors.py`, `wellforge-plugin/scripts/forgenode/layout.py`, `wellforge-plugin/scripts/forgenode/config.py`, `wellforge-plugin/scripts/tests/forgenode_testlib.py`, `wellforge-plugin/scripts/tests/forgenode-layout.test.py`
  - done when: the layout test pins every row of plan §2 for both platforms under a staging prefix
- [x] T2: artifact manifest, safe extraction, deterministic bundle — refs: AC-1, AC-3 — deps: T1
  - touch: `wellforge-plugin/config/node/artifacts.json`, `wellforge-plugin/config/node/lima/wellforge-node.yaml`, `wellforge-plugin/scripts/forgenode/manifest.py`, `wellforge-plugin/scripts/forgenode/bundle.py`, `wellforge-plugin/scripts/tests/forgenode-bundle.test.py`
  - done when: the determinism, tamper, unsafe-tar and dirty-source tests pass; the Lima template passes `check_lima`
- [x] T3: identities, install/verify/uninstall engine, upgrade/rollback — refs: AC-1, AC-2, AC-3, AC-6 — deps: T1
  - touch: `wellforge-plugin/scripts/forgenode/identity.py`, `wellforge-plugin/scripts/forgenode/install.py`, `wellforge-plugin/scripts/forgenode/lifecycle.py`, `wellforge-plugin/scripts/tests/forgenode-identity.test.py`, `wellforge-plugin/scripts/tests/forgenode-install.test.py`
  - done when: a staging install is idempotent; verify catches each tamper class; `not_quiescent` and `schema_incompatible` are refused on a real WF-007 store fixture
- [x] T4: service definitions — refs: AC-4 — deps: T1
  - touch: `wellforge-plugin/scripts/forgenode/services.py`, `wellforge-plugin/scripts/tests/forgenode-services.test.py`
  - done when: golden renderings pass; `plutil -lint` passes on macOS; the refusal/transient exit mapping appears in every definition
- [x] T5: credential slots, Vault, sources, macOS bootstrap, credential CLI, D2 proof tooling — refs: AC-6, AC-7.1, AC-7.2 — deps: T1
  - touch: `wellforge-plugin/scripts/forgenode/secrets.py`, `wellforge-plugin/scripts/forgenode/bootstrap.py`, `wellforge-plugin/scripts/forgenode/proof.py`, `wellforge-plugin/scripts/tests/forgenode-secrets.test.py`, `wellforge-plugin/scripts/tests/forgenode-bootstrap.test.py`
  - done when: the Vault serves N attempts; the fake `security` covers each failure class within its bound; payload framing is bounded; the drop sequence is verified (as root in CI); leak scans find nothing
- [x] T6: service entrypoint, status, exit codes, image pull + provenance — refs: AC-4, AC-6, AC-8, AC-10 — deps: T1
  - touch: `wellforge-plugin/scripts/forgenode/service.py`, `wellforge-plugin/scripts/forgenode/images.py`, `wellforge-plugin/scripts/tests/forgenode-service.test.py`, `wellforge-plugin/scripts/tests/forgenode-images.test.py`
  - done when: the exit-code table holds under fault injection; the runtime wait is bounded; no dispatch or recovery happens in target `none`; a pull writes provenance that WF-008A `images.verify` accepts (fake engine)
- [x] T7: deployment doctor and the cloud-execution pin — refs: AC-6, AC-10, AC-12 — deps: T1
  - touch: `wellforge-plugin/scripts/forgenode/doctor.py`, `wellforge-plugin/scripts/tests/forgenode-doctor.test.py`, `wellforge-plugin/scripts/tests/forgenode-policy.test.py`
  - done when: every check reports ok/fail/unverifiable on staging fixtures; the policy pin fails on an injected `unrestricted`
- [x] T8: CLI, first stage, suite registration, Codex regeneration — refs: AC-1, AC-9 — deps: T2, T3, T4, T5, T6, T7
  - touch: `wellforge-plugin/scripts/forge-node.py`, `wellforge-plugin/scripts/forgenode/cli.py`, `wellforge-plugin/scripts/forgenode/config.py` (`build`), `wellforge-plugin/scripts/tests/forgenode-cli.test.py`, `wellforge-plugin/scripts/tests/forgenode-layout.test.py`, `scripts/check-all.sh`, `wellforge-codex-plugin/**`
  - done when: `mise run check -- --quick` is green; the first stage refuses `-I`/`-S` absence and `DYLD_*`/`LD_*`/`PYTHON*` variables
- [x] T9: Linux real-install CI job — refs: AC-1, AC-2, AC-3, AC-4, AC-5, AC-7.1, AC-7.2 — deps: T8
  - touch: `.github/workflows/ci.yml`, `scripts/tests/forgenode-linux-e2e.sh`
  - done when: the job is green on the branch: install, doctor ok, restart and refusal behaviour observed, session-end survival, `systemd-creds` round trip, leak scan, uninstall
- [x] T10: docs, ADR, provisioning plan for the window — refs: AC-12 — deps: T8
  - touch: `docs/NODE-DEPLOYMENT.md`, `docs/NODE-PROVISIONING.md`, `docs/adr/20261211-node-deployment-and-credential-bootstrap.md`, `docs/FEATURES.md`, `docs/plans/PLAN.md`, `README.md`, `site/index.html`, `AGENTS.md`, `wellforge-plugin/PLUGIN-MIGRATIONS.md`, `wellforge-plugin/scripts/tests/forgenode-docs.test.py`, `specs/20261211-autonomous-deployment/evidence.md`
  - done when: the docs test pins the limitation statements and the provisioning commands to the code
- [x] T11: [descoped 2026-12-12, A19: native macOS autonomous deployment deferred; its real-host boundary acceptance FAILED and stays recorded as FAIL] macOS real-host provisioning and proofs — refs: AC-1, AC-2, AC-3, AC-4, AC-5, AC-7.1, AC-7.2, AC-12 — deps: T10
  - touch: `specs/20261211-autonomous-deployment/evidence.md`
  - done when: the plan §5.3 and §11 outcomes are recorded with commands and results
  - resolved by descoping (A19): outcomes 1, 3, 4 and 6 of plan §11 are not pursued (plan §11); the attempt-2 FAIL is
    recorded in evidence.md and is not a pass (QE observation O6)
- [x] T11b: platform scope gate and Linux kernel-credential runtime identity (A19, A20) — refs: AC-13, AC-14 — deps: T8
  - touch: `wellforge-plugin/scripts/forgeworker/support.py`, `wellforge-plugin/scripts/forgeworker/node.py`, `wellforge-plugin/scripts/forgenode/{scope,runtimeid,cli,bootstrap,limalaunch,service,doctor}.py`, their suites, `wellforge-plugin/scripts/tests/forgenode-runtimeid.test.py`, `scripts/tests/forgenode-linux-e2e.sh`, `.github/workflows/ci.yml`, `scripts/check-all.sh`, the spec docs, `docs/`, `README.md`, `site/index.html`
  - done when: local suites green; the one authorized CI iteration is green including e2e step 9b (met: CI 49009839102 on 2fc511b, after the failed runs 49001130116 and 49006257884 recorded in evidence.md)
- [x] T12: scheduler session, gateway across uids, end-to-end scenario (WF-009 merged at 161a856; decision A21) — refs: AC-8, AC-11 — deps: T8
  - touch: `wellforge-plugin/scripts/forgesched/{serve,autonomous,config,gateway,__init__}.py`, `wellforge-plugin/scripts/forge-sched.py`, `wellforge-plugin/scripts/forgenode/{service,config,install,bundle,doctor}.py`, `wellforge-plugin/scripts/tests/forgesched-autonomous.test.py`, `wellforge-plugin/scripts/tests/forgenode-{service,bundle}.test.py`, `scripts/tests/forgenode-linux-e2e.sh` (step 13b), `.github/workflows/ci.yml`, `scripts/check-all.sh`, the spec docs, `docs/`, `README.md`, `site/index.html`
  - B-1 ownership (operator decision D1, 2026-12-13): fixed in WF-009; T12 VERIFIES it (V1-V4 in decisions.md A21) instead of implementing a competing fix
  - done when: the operator-uid submit reaches the service-uid scheduler and an unlisted uid is refused, on the real socket; AND the compiled-plan single-snapshot invariant holds (mandatory before protected autonomous scheduling is enabled): the scheduler submit reads the compiled plan ONCE, validates that immutable snapshot with the existing WF-006/WF-007 validation (`create_run`'s `_validate_plan`/`plan_hash`), and derives task construction (`dispatch.build_tasks`), the preauthorization binding, the plan hash and the persisted plan content from those same bytes (`create_run(plan_bytes=...)`), no second plan representation; a deterministic regression test replaces the source plan between the read and the persistence boundary and shows that the run's plan identity and its tasks/authorization cannot diverge. Confirmed 2026-12-11 on WF-009 `b81e808` (read-only): `forgesched/request.py` `_submit_checked` reads the plan at line 508 (json only, unvalidated: tasks + gates) and again via `create_run(plan_path=path)` at line 557 (validated, persisted)
- [ ] T13: close: QE, security review, eval, done gate: all gates green, spec status → done — refs: all ACs — deps: T11b, T12
  - touch: `specs/20261211-autonomous-deployment/*`
  - done when: the done gate passes
