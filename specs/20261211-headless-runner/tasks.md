---
spec: 20261211
generated: 2026-12-11
synced: 2026-12-13
---

# Tasks: headless runner and minimal scheduler (WF-009)

**How these are run:**
- The main loop dispatches dev agents **sequentially** in worktree `wellforge-wf009`. Shared files (`forgerun/*`, `forgesched/*`, `check-all.sh`) make the graph mostly serial.
- One design review on plan.md, because the risk is critical. It runs before T1.
- One owasp pass and one QE pass after T11, then eval.
- All paths are repo-relative. `S` is `wellforge-plugin/scripts`.

- [x] T1: store v3, covering the tables, the transitions requeue / queued-cancel / reopen_run, the read queries, the v2-client refusal and the v3 digest — refs: AC-4.6, AC-6.1, AC-10.1 (D2) — deps: none
  - touch: `S/forgerun/migrations.py`, `S/forgerun/lifecycle.py`, `S/forgerun/store.py`, `S/forgerun/__init__.py`, `S/tests/forgerun-v3.test.py`, `S/tests/forgerun-migrations.test.py`, `S/tests/forgerun-v3-mutants.py`, `scripts/check-all.sh`
  - done when:
    - `forgerun-v3.test.py` passes, as do all existing `forgerun-*` suites;
    - the mutants script kills every listed mutant of `requeue`, `reopen_run` and the transition table.
- [x] T2: WF-008A amendments: A1 `runner` session, A2 `LaunchSpec.harness_config_dir` (host only), A3 `RunRequest.lease_s`, A4 head+tail output retention (plan §9, §17) — refs: AC-9.1, AC-12.1 (D1, D4) — deps: none
  - touch: `S/forgeworker/node.py`, `S/forgeworker/authz.py`, `S/forgeworker/backends/base.py`, `S/forgeworker/backends/host.py`, `S/forgeworker/backends/container.py`, `S/forgeworker/run.py`, `S/tests/forgeworker-runner-session.test.py`, `specs/20261207-workspace-isolation/spec.md`, `specs/20261207-workspace-isolation/plan.md`
  - done when:
    - the new test passes and every `forgeworker-*` suite stays green;
    - WF-008A spec and plan carry an amendment note pointing to this feature.
- [x] T3: execution-adapter contract 0.x extension and fake execution adapter (scripted success, error, crash, silent hang, effect, usage, resume) — refs: AC-1.1, AC-11.1 (D3) — deps: none
  - touch: `adapters/runtime/wellforge_harness/execution.py`, `adapters/runtime/wellforge_harness/fake/*`, `adapters/runtime/wellforge_harness/__init__.py`, `adapters/contract/CONTRACT.md`, `adapters/contract/runtime.schema.json`, `adapters/contract/versions.json`, `adapters/contract/declarations/*.json`, `docs/HARNESS-CAPABILITIES.md`, `scripts/harness-contract.py`, `scripts/tests/harness-*.test.py`, `adapters/runtime/wellforge_harness/conformance/*`
  - done when:
    - `harness-contract.py matrix --check` passes;
    - the existing conformance suite passes;
    - the new `execution` tests pass: terminal-event-only outcome, malformed, interrupted, resume_failed.
- [x] T4: run request, validation, submit pipeline, executability check and authorization bindings — refs: AC-2.1, AC-2.3, AC-5.1, AC-7.2, AC-7.3, AC-8.2 — deps: T1, T3
  - touch: `S/forgesched/__init__.py`, `S/forgesched/request.py`, `S/forgesched/config.py`, `S/forgesched/dispatch.py`, `S/tests/forgesched-request.test.py`
  - done when `forgesched-request.test.py` passes.
- [x] T5: gateway (Unix socket, peer uid on macOS and Linux, roles, closed command set, idempotency) plus the `forge-sched.py` client — refs: AC-8.1, AC-8.3, AC-8.4, AC-7.2 — deps: T4
  - touch: `S/forgesched/gateway.py`, `S/forge-sched.py`, `S/tests/forgesched-gateway.test.py`
  - done when the gateway tests pass on macOS. Linux runs in CI under T11.
- [x] T6: scheduler core (ownership lock, ready set, edges, footprint conflicts, bounds, approvals, deterministic order) — refs: AC-3.1–3.4, AC-4.5, AC-7.1 — deps: T4
  - touch: `S/forgesched/scheduler.py`, `S/forgesched/policy.py`, `S/tests/forgesched-scheduler.test.py`, `S/tests/forgesched-ownership.test.py`
  - done when both tests pass.
- [x] T7: workspace init, delivery snapshot, evidence carry and the run head — refs: AC-1.2, AC-1.3 — deps: T1, T2
  - touch: `S/forgesched/wsinit.py`, `S/forgesched/delivery.py`, `S/tests/forgesched-delivery.test.py`
  - done when the delivery tests pass against hostile workspace fixtures:
    - a symlinked `.forge`;
    - a planted `.git/config` fsmonitor, which must not execute;
    - oversized evidence;
    - a filter in `.gitattributes`.
- [x] T8: attempt supervisor, recovery, cancel, retry policy and budgets/deadlines — refs: AC-4.1–4.4, AC-4.6, AC-6.1–6.3, AC-10.1, AC-11.3 — deps: T2, T3, T6, T7
  - touch: `S/forgesched/supervisor.py`, `S/forgesched/recovery.py`, `S/forgesched/policy.py`, `S/tests/forgesched-policy.test.py`, `S/tests/forgesched-mutants.py`
  - done when:
    - the policy tests pass;
    - the mutants script kills every listed mutant: retry eligibility, approval binding, peer-role check, footprint overlap.
- [x] T9: Claude Code execution adapter (argv, `login`/`api-key` readiness, stream-json decode, session/resume, usage, model/effort) and its runtime declaration — refs: AC-9.1, AC-11.1, AC-11.2, AC-12.1 (D4) — deps: T2, T3
  - touch: `adapters/runtime/wellforge_harness/claude_code/*`, `adapters/contract/declarations/claude-code.runtime.json`, `adapters/contract/declarations/codex.*.json`, `docs/HARNESS-CAPABILITIES.md`, `scripts/tests/claude-code-adapter.test.py`, `scripts/tests/fixtures/claude-code/*`
  - done when the adapter tests pass on recorded stream fixtures (resume, multi-model, missing usage, truncated, error) and `matrix --check` passes.
- [x] T10: native and full dispatch pipelines, remediation bound, terminal enforcement, accounting and attempt summaries — refs: AC-1.1, AC-1.2, AC-2.2, AC-10.1, AC-11.1–11.4 — deps: T8, T9
  - touch: `S/forgesched/dispatch.py`, `S/forgesched/accounting.py`, `S/forgesched/supervisor.py`, `S/tests/forgesched-accounting.test.py`
  - done when the accounting tests pass and the export scan finds no secret or transcript text.
- [x] T11: scenario suite s01–s10 on the real components (fake adapter), CI Linux job, `check-all.sh` registration, `doctor` — refs: AC-1.1–AC-10.1, AC-12.2 — deps: T5, T10 (macOS: container backend on Docker Desktop plus the host-unverified scenario; Linux CI: host + rootful container)
  - touch: `S/tests/forgesched-scenarios.test.py`, `S/tests/forgesched_testlib.py`, `.github/workflows/*.yml`, `scripts/check-all.sh`, `S/forge-sched.py`
  - done when:
    - the suite passes locally on macOS arm64;
    - the CI job passes on Linux;
    - `scripts/check-all.sh --quick` passes.
- [x] T12: live Claude Code native smoke run (authorized, at most 3), docs, ADRs, README, site, AGENTS.md, PLAN.md, architecture map; all gates green, status done — refs: AC-12.1, AC-12.2 — deps: T11
  - touch: `S/tests/forgesched-live.test.py`, `docs/**`, `docs/adr/20261211-*.md`, `README.md`, `site/index.html`, `AGENTS.md`, `docs/plans/PLAN.md`, `specs/20261211-headless-runner/*`
  - done when:
    - the live run reaches a native-gate verdict, **or** it is reported unverified with the prerequisite it lacked;
    - docs drift checks pass;
    - QE, security and eval pass, followed by the done gate.
  - remediation round 2026-12-12 (D-SETTINGS-1, D-NATCONT-1, D-AUTH-1): AC-2.2, AC-5.1, AC-9.1, AC-12.1 and AC-12.2 amended; the live run must be repeated with the changed launch configuration before T12 can close (decisions.md)
  - live acceptance repeated 2026-12-12 at 7cafce1 (window 3): closed `accepted`, 2 of 3 attempts, review PASS, 10 real checks; evidence in linux-acceptance.md §11
  - final QE re-check 2026-12-12 at 1d5ce6e: FAIL on one defect only: mutant `delivery:forge-case-walk-dropped` survives on macOS and Linux (a redundant second-layer check; T8's done-when does not hold). T12 stays open: the fix needs an authorized round; eval and done gate not run
  - test-only closure 2026-12-13 (option B): regression X2b kills the mutant on macOS and Linux for the intended reason; full mutation suite 131 mutants, 130 killed, 1 documented equivalent, exit 0; production code identical to 7cafce1 (decisions.md)
  - final QE 2026-12-13 at fc2c473: PASS (all 35 ACs; CI 49047470108 green). Official eval at 6bb3046: FAIL 78.2/100 (pass 80; no dimension below floor; spec fidelity 3). T12 stays open; done gate not run; not merged
  - final evaluation remediation 2026-12-13 (operator D1-D6, one round, one CI): B-1 fixed in WF-009 (ownership transferred from WF-008B T12), spec and plan re-approved (D2), api-key mode reconciled as reserved and refused at readiness (D3), e2e scenarios s17 (AC-3.4) and s18 (AC-4.6) added (D4); live evidence assessed still valid (linux-acceptance.md §12). T12 closes only if CI, QE, eval and the done gate pass

## Coverage

| AC | Tasks |
|---|---|
| 1.x | T3, T7, T10, T11 |
| 2.x | T4, T10, T11 |
| 3.x | T6, T11 |
| 4.x | T1, T6, T8, T11 |
| 5.1 | T4, T11 |
| 6.x | T1, T8, T11 |
| 7.x | T4, T5, T6, T11 |
| 8.x | T4, T5, T11 |
| 9.1 | T2, T9, T11 |
| 10.1 | T1, T8, T10, T11 |
| 11.x | T3, T8, T9, T10 |
| 12.x | T2, T9, T11, T12 |

## Overlaps

- **`dispatch.py`** (T4, T10) and **`policy.py`** (T6, T8) are already ordered by their deps.
- **`check-all.sh`** (T1, T11): T11 depends on T1 through T10, so the order is already settled.
