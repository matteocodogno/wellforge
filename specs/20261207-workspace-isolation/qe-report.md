# Re-verification at 660ca0c (0376deb) - 2026-12-09

## QE verdict: PASS (production mode, measured at 660ca0c)

D3 is closed. `git diff 6ed9321..660ca0c --stat` touches only `forgeworker-docker.test.py` (+10/-3 test code) and docs/spec files (PLAN.md, decisions.md, security-report.md, qe-report.md); no product code changed, so the 6ed9321 evidence for every other check (ACs 4.5, 4.6, 7.2, 1.4, all forgeworker/forgerun/adr/install/codex/docs-drift suites at 0 failed, `check-all --quick` rc 0, no orphans) is reused unchanged.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| Real-Docker suite on the fixed test | 0 failed | local Docker Desktop 28.5.1 (dev-only) at 0376deb: 202/0 (earlier this day); CI: rootless Docker 29.10.1 197/0, rootful Docker 28.0.4 197/0, including the U1 autonomous branch | OK |
| CI on the candidate code | success | run 48324160305, head 0376deb (660ca0c adds only this report), completed, success, 60 jobs, 0 failed, 3 by-design skips (Homebrew advisory, prompt evals, release guard) | OK |
| Diff scope 6ed9321..660ca0c | test + docs only | confirmed: 5 files, one test file, four spec/docs files | OK |

Defects: none open (D3 closed: root cause was the real-Docker suite still sending host requests with `runtime_id`/`image` and a wrong U1 reason assertion; the product was correct). Non-blocking items N1-N4 and the owasp-reviewer recommendation from the section below stand. Nothing pushed, T17 not ticked.

---

# Re-verification after T17 fix round 2 (6ed9321) - 2026-12-09

## QE verdict: FAIL (production mode, measured at 6ed9321)

All three round-2 fixes are verified against their ACs and every non-Docker suite is green, but the real-Docker suite `forgeworker-docker.test.py` fails at 6ed9321 and CI run 48321876580 (head 6ed9321, workflow_dispatch) concluded failure on exactly that. Both real-Docker jobs (rootful, rootless) are red: 183 passed, 3 failed each. A test-only fix, 0376deb, already exists after the candidate; it is not the candidate and was checked only as supplementary evidence (below).

Suites ran from `git archive 6ed9321` in a fresh /tmp dir with the repo `.venv` (Python 3.13.18, SQLite 3.54.1, `WF_REQUIRE_STORE=1`). `check-all.sh --quick` ran in the real worktree.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| AC-4.6 / AC-7.2 host run without Docker (659d1c0) | host attempt: no runtime, WF-007 binding, fence, `host_process_group` settlement; container paths unchanged | `forgeworker-run` 281/0: host request with neither field round-trips; a host request naming `runtime_id` or `image` refused; a container request lacking either refused; both sim platforms: attempt bound with the `host:local` marker, one `host_process_group` obligation `host:local/host:none/host:`, no runtime state anywhere on the node, cancel through the verified group kill, cleanup opens no runtime, reconcile of a dead host controller seals under the ops lock (K9); `forgeworker-reconcile` 299/0, `-quiesce` 282/0, `-fence` 408/0, `-backends` 571/0 unchanged for containers. Code read: `open_session` host branch passes `continuity=None, epoch=None`, so a Docker mutation fails `no_continuity_hook`; `Quiescer`/`Inspector` treat `runtime is None` as inconclusive for non-host rows | OK |
| AC-1.4 CLI `inspect` and dev `node provision` (a1ffa36) | CLI == library, same gate, read-only | `forgeworker-cli` 111/0: F15 inspect prints exactly what `reconcile.inspect_attempt` returns, exit 0, store/seal/journal/Docker requests unchanged; gate refusals (euid 0, no node.json, unknown attempt); host attempt inspected with no daemon; provision CLI == library, record on disk, second provision refused, euid 0 `identity_mismatch`, autonomous refused with a closed-set code, usage exit 2 with nothing created | OK |
| AC-4.5 `unrestricted` preflight, plan 19.5 (d237866, 9e6ea54, d26a259) | only a completed TCP connection is a hit; RST/timeout never a hit nor proof; probe failures explicit | `forgeworker-backends` 571/0 (C13 connected vs refused/timeout per target, C14 `error:N` -> `unverifiable`), `forgeworker-preflight` 24/0. Real daemon, Docker Desktop 28.5.1, dev-only (`WF_DOCKER_PROFILE=docker-desktop`, label "QE local Docker Desktop (dev only)"): U1 passes | OK |
| Real-Docker suite `forgeworker-docker.test.py` at 6ed9321 | 0 failed | local Docker Desktop: 189 passed, 2 failed (A3, M1). CI rootful and rootless jobs: 183 passed, 3 failed (A3, M1, U1 autonomous branch) | FAIL |
| forgeworker suites (backends 571, base 306, cli 111, closure 173, credentials 556, dockerapi 356, fence 408, handoff 280, images 118, node 154, policy 189, preflight 24, qe-invocation 35, quiesce 282, reconcile 299, run 281, runtime 356, tarpolicy 122, workspace 240) | 0 failed | all 0 failed (docker suite: see the row above; skipped without a socket) | OK |
| forgerun suites (cli 195, concurrency 51, crash 317, db 93, effects 407, export 95, idempotency 257, import 191, leases 217, lifecycle 113, location 150, migrations 41, obligations-api 386, obligations 350, recovery 487, replay 85, store 170, v1client 228) | 0 failed | all 0 failed | OK |
| adr / install / codex / docs-drift | 0 failed | forgeworker-adr 506/0, forgeworker-install 38/0, forgerun-adr 96/0, forgerun-install 20/0, codex-plugin 25/0, codex-hooks 104/0, check-docs-drift 26/0 | OK |
| `check-all.sh --quick` (worktree, 6ed9321 code, repo venv on PATH) | rc 0 | final run rc 0, "all run checks passed, 7 skipped". The first run failed `forgeworker-handoff` (279 passed, 1 failed) - see Non-blocking N3. The skips are the same 7 as the previous pass (copier/uvx subdir checks, `--quick` gates, prompt evals, real Docker with `WF_DOCKER_SOCKET` unset) and are not passes | OK (after one flake) |
| CI on the candidate | success | run 48321876580 on 6ed9321: completed, failure; jobs "forgeworker real Docker (Linux, rootful dockerd)" (148366327441) and "(Linux, rootless dockerd as the runner user)" (148366326646) failed, every other job success or skipped | FAIL |
| Orphan processes | none left | `ps` after the runs: only processes that were already running before I started (a codex-hooks guard shell, the remote-control tmux, VS Code helpers, an http.server on 8765, all older than this session); no `*.test.py`, `forge-worker` or `check-all` process. The first background `check-all` was killed by the tool timeout mid-suite (my error, not a product issue) and left nothing behind. Docker Desktop: no container, network or image of mine remains (the 9 existing containers and the bridge networks predate this run). `__pycache__` removed from the worktree | OK |

## Defects

D3 (new since the fix: introduced by 659d1c0 and a1ffa36, which changed behavior the real-Docker suite depends on, and the suite was last green before them). `forgeworker-docker.test.py` still builds host requests that carry `runtime_id` and `image`, which `RunRequest.from_data` now refuses by design (decisions.md round 2: "the host refuses both"). Root cause is in the test, not the product; the product behavior matches the decision and the spec.
- A3 "missing Docker is refused, distinctly... never a fallback to the host (AC-10.5, AC-12.5)" raised `ValueError: a host run carries no runtime_id and no image` (test line ~905, `rig2.request(backend="host", trusted_host=True)`).
- M1 "every unsupported policy, backend and image is refused with ITS OWN code" raised the same ValueError (test line ~1697, the "host backend without the host gates" row).
- U1 autonomous-node branch (CI only; the local Docker Desktop node is trusted_development so it does not run): wanted `('capability_unavailable', 'unrestricted_on_autonomous')` from negotiation, got `('capability_unavailable', None)`. The refusal comes from the guarantee matrix, which carries no reason; the test assertion was wrong.
- Repro: `WF_DOCKER_SOCKET=$HOME/.docker/run/docker.sock WF_DOCKER_PROFILE=docker-desktop WF_REQUIRE_STORE=1 .venv/bin/python wellforge-plugin/scripts/tests/forgeworker-docker.test.py` from `git archive 6ed9321` -> 189 passed, 2 failed.
- The earlier note in decisions.md that the full real-Docker suite was "202/0" on Docker Desktop was therefore measured before 659d1c0/a1ffa36 landed, or on a tree with the test already adjusted; it does not describe 6ed9321.

Supplementary, not the candidate: commit 0376deb ("test(forgeworker): host requests in the real-Docker suite carry no runtime; U1 autonomous asserts the matrix refusal") changes only `forgeworker-docker.test.py`, PLAN.md, decisions.md and security-report.md. From `git archive 0376deb`, same local Docker Desktop run: 202 passed, 0 failed, rc 0. Its CI result is not known to me; the autonomous U1 branch and the rootful/rootless profiles can only be confirmed by a CI run on that commit. A re-verification of 0376deb (or whatever the head is) is the next step; no product code needs to change for D3.

## Non-blocking

- N1 dockerapi fake-daemon hang under load: not reproduced (dockerapi 356/0 in this pass); deferred by the maintainer.
- N2 Security lows S-3..S-7 deferred per decisions.md.
- N3 `forgeworker-handoff` failed once inside the first `check-all --quick` (279 passed, 1 failed; the failing line is not in the summary output, which prints only the section comments). It passed 280/0 standalone from the archive, 6 more times in the worktree, and in the second full `check-all` (rc 0). `handoff.py` and its test are untouched by `ffc0372..6ed9321`. Treat as an intermittent under load, same class as N1; cannot be attributed further without the failing line. Recommend the next owner keep an eye on it and have check-all print failing lines.
- N4 `check-all.sh` does not show the failing check line of a suite in "Failing output" (only comment lines), which cost a diagnosis step here.
- A host run's `HOST_IDENTITY` markers (`host:local`, `host:none`, `host:`) are a documented node-local convention, not a schema change; fine, but an `owasp-reviewer` pass on `run.py`/`reconcile.py` host path is still recommended before release (the fix touches the node binding and attempt-binding boundary).

## Environment faults

None. D3 reproduces on the integrated tree locally and in CI.

Blocked: none. T17 is not ticked here; nothing pushed.

Tests added this pass: none (no test code of mine; the existing suites were used).

---

# Re-verification after T17 fix round 1 (ed9eed2) - 2026-12-09

## QE verdict: PASS (production mode, measured at ed9eed2)

D1 and D2 are fixed and no regression was found. Suites ran from `git archive ed9eed2` in a fresh /tmp dir with the repo `.venv` (Python 3.13.18, SQLite 3.54.1, `WF_REQUIRE_STORE=1`). `check-all.sh --quick` ran in the real worktree (the archive is not a git repo). Everything else in the original report below is reused unchanged. `git diff 28ee3b4..ed9eed2` touches product code only in `forge-worker.py`, `forgeworker/node.py` and `forgeworker/run.py` (plus their Codex mirrors), so the earlier evidence for the other modules stands.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| D1 reconcile/cancel trusted-invocation gate (AC-16.3) | euid 0 refused on every entry point | `forgeworker-qe-invocation.test.py` 35/0: cancel (euid 0 and non-service uid refused, service uid ok), reconcile plain and `--take-over-active-lease` refused with `identity_mismatch/euid_0` before anything is read or sealed. Code read: `node.gate` is the single helper used by CLI `_gate`, `run.reconcile` and `run.request_cancel` | ✓ |
| D2 no autonomous downgrade/identity change (AC-16.2, AC-1.3) | refused, `node.json` unchanged | same suite: autonomous -> `trusted_development` refused (`capability_unavailable/autonomous_profile_downgrade`); changed service/operator uid refused (`identity_mismatch/autonomous_identity_change`); same-identity reprovision ok with a new node uuid and the old one kept in history; dev node -> autonomous still allowed | ✓ |
| New test fails on the unfixed code | must fail when broken | the same test file against `git archive 28ee3b4` code stops at the first D1a check and never reaches a summary line (new `request_cancel` signature/gate absent). Not a vacuous test | ✓ |
| qe-invocation | 0 failed | 35 passed, 0 failed | ✓ |
| cli | 0 failed | 87 passed, 0 failed | ✓ |
| run | 0 failed | 254 passed, 0 failed | ✓ |
| reconcile | 0 failed | 290 passed, 0 failed | ✓ |
| node | 0 failed | 154 passed, 0 failed | ✓ |
| policy | 0 failed | 189 passed, 0 failed | ✓ |
| runtime | 0 failed | 356 passed, 0 failed | ✓ |
| install | 0 failed | 38 passed, 0 failed | ✓ |
| adr | 0 failed | 478 passed, 0 failed | ✓ |
| codex-plugin / codex-hooks | 0 failed | 25/0 and 104/0 | ✓ |
| docs-drift | 0 failed | 26 passed, 0 failed | ✓ |
| `check-all.sh --quick` (worktree, repo venv on PATH, ed9eed2) | rc 0 | rc 0, "all run checks passed, 7 skipped". Skips (not passes): subdir-changes, subdir-release, subdir-isolation (need copier/uvx), root-render etc. and generated-gates (`--quick`), prompt evals (cost), real Docker (`WF_DOCKER_SOCKET` unset). The `dockerapi` suite passed inside it (N1 hang did not recur). Full run takes about 14 min | ✓ |
| CI on the candidate | success | run 48300847398, head ed9eed29..., conclusion success, 60 jobs, 0 failed, only the 3 by-design skips (Homebrew advisory, prompt evals, release guard). Real Docker rootful and rootless jobs both success. Finished before this report was written | ✓ |

Defects: none open. D1 and D2 closed.

Non-blocking (carried, not new):
- N1 dockerapi fake-daemon hang under load: not reproduced (passed in check-all and in CI); deferred by the maintainer.
- Security lows S-3..S-7 deferred per decisions.md. Accepted residual from the fix: `cancel` checks only the trusted invocation, not the node binding, and a missing `node.json` falls back to the euid-0 refusal (decisions.md reinterpretation, S-3 class).
- CLI change: `cancel` now requires `--state-dir`. Docs and the CLI suite are updated (adr, cli, docs-drift green).

Environment faults: none in this pass. The worktree has an uncommitted modification to `security-report.md` that is not mine (14 added lines); I left it out of my commit.

Blocked: none. T17 is not ticked here (caller's decision). An `owasp-reviewer` re-pass on the node.py/run.py diff is recommended before release, since the fix touches an auth boundary; the original S-1/S-2 reviewer should confirm closure.

Tests added this pass: none (the fix's own `forgeworker-qe-invocation.test.py` was reviewed and used). Not pushed.

---

# QE report - WF-008 final (T17 gate), production tier

Candidate: **28ee3b4** on `wf008-workspace-isolation` (= f06156c + the checkpoint-1 r2 report rename). Suites were run from `git archive 28ee3b4` in /tmp (immutable copy) with the repo `.venv` (Python 3.13.18, SQLite 3.54.1, `WF_REQUIRE_STORE=1`, `PYTHONDONTWRITEBYTECODE` unset). Branch HEAD moved to 6d73782 during this pass (`security-report.md` only; `git diff 28ee3b4..6d73782` = that one file). Checks that need a real git repo were run in the worktree at 6d73782 and are labelled so. This report adds one file besides itself: `wellforge-plugin/scripts/tests/forgeworker-qe-invocation.repro.py`.

## QE verdict: FAIL (production mode, measured at 28ee3b4)

Two blocking defects (D1, D2), both reproduced by a test I wrote; both are the two medium findings of `security-report.md` (REVIEW REQUIRED), confirmed independently. Everything else passes or is accepted non-blocking debt.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| Candidate integrity | CI evidence applies to this code | `git diff --stat a6bb2fb..28ee3b4` outside `docs/` and `specs/`: only `AGENTS.md`, `README.md`, `scripts/tests/forgeworker-adr.test.py`. No product code after a6bb2fb | ok |
| Real-Docker CI (cited, not re-run) | both jobs mandatory, 0 failed | `gh run view 48285329759`: head a6bb2fb, conclusion success, 60 jobs, only 3 skipped by design (Homebrew advisory, prompt evals, release guard). Rootless (job 148238351004) and rootful (job 148238351549) logs each end `forgeworker-docker: 193 passed, 0 failed` | ok |
| Lima rootless | recorded | `docs/WORKER-ISOLATION-MACOS-CHECKLIST.md` "Recorded runs": Lima 2.3.0 vz, Docker 29.10.1, 193 passed / 0 failed, canary 137 graceful / 255 hard, daemon id unchanged, epoch changed | ok (cited) |
| Docker Desktop | dev-only | not run here (not needed: CI + Lima exist; Desktop proves nothing for the reference profile). No Docker objects created by this pass | n/a |
| forgeworker suites (host) | 0 failed | backends 539, base 306, cli 87, closure 173, credentials 556, dockerapi 356, fence 408, handoff 280, images 118, node 154, policy 189, quiesce 282, reconcile 290, run 254, runtime 356, tarpolicy 122, workspace 240 - all 0 failed (own run, sequential, rc=0 each) | ok |
| forgerun suites (host) | 0 failed | cli 195, concurrency 51, crash 317, db 93, effects 407, export 95, idempotency 257, import 191, leases 217, lifecycle 113, location 150, migrations 41, obligations-api 386, obligations 350, recovery 487, replay 85, store 170, v1client 228 - all 0 failed | ok |
| ADR / install / codex tests | 0 failed | forgeworker-adr 478/0, forgeworker-install 38/0, codex-plugin 25/0, codex-hooks 104/0; `check-docs-drift` 26/0 | ok |
| `check-all.sh --quick` (archive, repo venv on PATH) | rc 0 | RC!=0: see below. All guards, hooks, python suites, forgerun/forgeworker suites, adapter smokes, harness, workflow, mirrors green **except** the rows listed next | see rows |
| quick: `forgeworker-dockerapi.test.py` | ok | **FAILED rc=3** once (900 s watchdog, suite hung); 8 + 60 + 300 isolated reruns (1 to 16 parallel) all 0 failed, plus my own full-suite run 356/0 | non-blocking debt N1 (not reproduced) |
| quick: check-docs-formula, wellforge.test.sh, release.test.sh, shellcheck (via mise) | ok | FAILED in the archive only: an archive is not a git repo (`git clone` of it exits 128). **Environment fault**, re-run in the worktree (real git): formula 7/0, wellforge CLI 67/0, release 45/0, shellcheck (same file set and severity as check-all, via `mise x shellcheck@latest`) no findings | ok (env fault) |
| quick: skipped rows | n/a | subdir-changes (needs copier/uvx), subdir-release/isolation (mise+copier), root-render etc. (`--quick`), generated-gates (`--quick`), prompt evals (costs money, off by default), real Docker (`WF_DOCKER_SOCKET` unset: "not a verification") | not run locally; generated-gates, scaffold and CLI jobs are green in CI run 48285329759 |
| Full `mise run check` (non-quick) | feasible? | **not run**: its extra rows are the scaffolded-project gates, untouched by WF-008, green in CI on a6bb2fb | not run (CI-covered) |
| Lint / type-check / dependency audit / coverage | project config | this repo has no Python lint, type or coverage gate for the plugin scripts; `forgeworker`/`forgerun` are stdlib-only (no dependency to audit). `ast.parse` of every shipped module ok | n/a |
| Security floor (secret scan) | none | diff `303562b..28ee3b4` scanned for key shapes: 3 hits, all synthetic fixtures in `forgeworker-credentials.test.py` (AKIA...EXAMPLE, truncated PEM header, fake Slack token) | ok |
| T1, T2, T4-T7 reuse | unchanged code or re-run | `git diff a06eafb..28ee3b4` changed checkpoint-1 files: `dockerapi.py` (F-1 trusted group, attach close), `fs.py` (F-1), `procid.py` (poll-based pidfd), `quiesce.py`/`inspector.py`/`reconcile.py` (host process groups), `runtime.py` (`trusted_group`), `forgerun/obligations.py` (`_GRANT` `\Z`). Diffs read; every one of those suites was re-run above at 28ee3b4 and is green. r2 evidence (QE r2 PASS at d69f3e5) therefore stands for the rest | ok |
| Test-only unfenced tombstone path is not a production path | verify | `inspector.observe` in `reconcile` mode raises `attempt_sealed/seal_mismatch` when `ctx.fence is None`; the only other `Quiescer(fence=None)` is `reconcile.inspect_attempt`, whose `inspect()` never calls `_settle_tombstone` / `_unused_proof` and whose `_mutate`/`_journal_event` refuse. Production `reconcile_attempt` builds its Context with the live fence (`reconcile.py:257`) | ok |
| Pre-round-2 dev v2 databases refused | refused, untouched | `policy` negotiation raises `schema_unsupported/dev_schema_outdated` (policy suite green); not migrated, accepted | ok |
| Trusted-invocation gate on every CLI entry point (AC-16.3) | all entry points | `reconcile`, `reconcile --take-over-active-lease`, `cancel`: euid 0 accepted, no check (repro 1+2 below) | **FAIL (D1)** |
| Autonomous capability gate cannot be downgraded (AC-16.2, AC-1.3, ADR) | no production bypass | `node reprovision` by the service uid turns an autonomous node into `trusted_development` (repro 3 below) | **FAIL (D2)** |

## Defects (blocking)

**D1 - `reconcile` and `cancel` skip the trusted-invocation check (AC-16.3; plan 5.1 "the library and CLI refuse euid 0"; plan 19.1 takeover "only with explicit authorization from a trusted caller").** Confirms security S-1.
Root cause: `forge-worker.py` `dispatch` calls `_admin` (which runs `_gate` -> `node.check_invocation`) for `runtime`/`image`/`node` only. `run.reconcile` (`run.py` ~828) only loads the node and runs `check_binding`; `run.request_cancel` loads no node. `run`/`cleanup` reach `check_session` through `policy.negotiate`; these two do not.
Repro: `WF_REQUIRE_STORE=1 .venv/bin/python wellforge-plugin/scripts/tests/forgeworker-qe-invocation.repro.py`. At 28ee3b4: S-1a `cancel` as euid 0 -> `ok true`, request written (want `identity_mismatch/euid_0`); S-1b `reconcile` as euid 0 plain and with `--take-over-active-lease` -> rc 0, `ok true` (want rc 1 `identity_mismatch/euid_0`). Placements checked: `cancel`, `reconcile`, `reconcile --take-over-active-lease` all affected; `run`, `cleanup`, `runtime *`, `image verify`, `node reprovision` refuse euid 0 (CLI suite F8-F12, run via policy for run/cleanup). Not new since a fix: present since T13.

**D2 - the service identity of an autonomous node can reprovision it down to `trusted_development` (AC-16.2 "no production bypass", AC-1.3, ADR autonomous-capability-gate "no flag ... disables the gate").** Confirms security S-2.
Root cause: `node reprovision` is gated only by `check_invocation` (euid == recorded service uid on an autonomous node) and `node.provision(replace=True)` accepts any `profile`, `service_uid`, `operator_uid`; `--authorized-by` is free text.
Repro: same file, S-2: autonomous node (service uid = caller), `node reprovision --profile trusted_development` -> rc 0, `node.json` profile `trusted_development`, new node uuid (want refusal, file unchanged). The maintainer may reclassify D2 as WF-008B scope; strictly as written in AC-16.2 and the ADR it is a bypass inside the shipped CLI, so QE holds it blocking.

The repro file is deliberately not `*.test.py` (check-all globs `forgeworker-*.test.py`; `check-docs-drift` requires every `*.test.py` to be run by `ci.yml`). Result at 28ee3b4: **1 passed, 5 failed** (the 1 pass is a precondition). After the fix: rename to `forgeworker-qe-invocation.test.py`, add a `ci.yml` step next to `forgeworker-cli`. Both repros were seen to fail on the unfixed code; the passing precondition (S-2 setup) and the CLI suite's euid-0 refusals for the admin commands act as the positive control.

## Per-AC table

Legend: U/F suites = the host runs above (fake Engine API, real git, real processes); D = real Docker CI run 48285329759 (rootless 29.10.1 + rootful 28.0.4, 193/0 each); L = Lima; Doc = `forgeworker-adr` (478/0) plus document review. "ok" = executed check behind it.

| AC | Result | Evidence |
|---|---|---|
| 1.1 two backends, matrix as data | ok | policy 189/0 (matrix data), adr pin |
| 1.2 isolated -> container only if every capability; never falls back to host | ok | policy, backends, run; real: D A3, M1 (missing Docker and every unsupported policy refused, nothing launched) |
| 1.3 host needs `trusted_host`, trusted-development only, refused on autonomous | ok in the library; **see D2** for the CLI downgrade path | backends 539/0, policy |
| 1.4 library and CLI expose the same operations | ok, with note | cli 87/0 compares CLI vs library for check, doctor, cancel, reconcile, controller, run, cleanup, runtime register/retire/cleanup, image verify, node reprovision. Library-only: initial `node.provision` (WF-008B, documented) and read-only `inspect_attempt`. Noted, not an AC failure |
| 2.1-2.8 ownership, acquisition = reservation, no published ports, one active attempt, effect intents, lease, nonce-named objects with post-create verification | ok | fence 408, quiesce 282, reconcile 290, backends, obligations 350/386, workspace; D C1, D1, D2 (squat/collisions, PortBindings empty), L |
| 3.1-3.9 env allowlist, grants, no SSH/credential helpers, no `.worktreeinclude`, secret file names, symlinks, no value anywhere, limits documented, stand-in harness | ok | credentials 556/0 (incl. real `python3 -I -S bootstrap.py` where run), workspace 240, images 118, handoff 280; D B1, B2, E0. 3.9 verified with the stand-in only (real harness auth is the WF-008B gate, stated) |
| 4.1, 4.4, 4.5 (rev), 4.6 policies represented; allowlist refused; unrestricted only on dev nodes with authorization; host accepts only unrestricted | ok in the library | policy 189/0, backends; **D2 undermines the profile the gate reads** |
| 4.2, 4.3, 4.7 `none`, `run-local` by reachability with positive controls; pod; no cross-run reachability | ok | backends; D F1, F2, B3 (L for the same) |
| 4.8 docs for cloud-connected harnesses | ok | forgeworker-adr (honesty pins) |
| 5.1, 5.2, 5.6 profile verified from inside; no socket/HOME/common dir/store | ok | backends (judge), D B1, B2, C1, E0 |
| 5.3 image identity and provenance | ok | images 118/0; D B1 |
| 5.4, 5.5 trusted endpoint only; no Docker option from worker content | ok | dockerapi 356/0, runtime 356/0 (A1 peer allowlist, F-1 group rule: each of 5 conditions has its own refusal, per security "checked and found sound" and runtime/base/dockerapi tests); D A1, A2 |
| 5.7 project-image contract documented | ok | adr pin |
| 5.8 Lima: no host mounts, only the socket | ok | L recorded run (`mounts: null`, `--mount-none`) |
| 6.1-6.6 private workspace, handoff contract, required outputs, authorized revision only, no worker code executed, exact mount point + tar policy | ok | workspace 240, tarpolicy 122, handoff 280; D H1, H2, H3, E0 |
| 7.1 staged cancellation | ok | run 254, cli; D G1 |
| 7.2 host groups, (pid,start) pairs, macOS unverified remainder blocks | ok | run, reconcile, quiesce (host_process_group); macOS remainder is `unknown` by design |
| 7.3-7.5 owned-only, idempotent, complete cleanup; crash convergence | ok | quiesce, reconcile, run; D K1 (0/1/20/21/100), K2, G2 |
| 7.6 no restart policy; no start across epochs | ok | runtime, backends; D I1 (graceful 137, hard 255 on Docker 29.10.1 and 28.0.4; L) |
| 8.1, 8.2 owner-only dirs, descriptor-based checks | ok | base 306/0, fs checks in all suites |
| 9.1, 9.2, 9.3 per-property analysis, WF-009 contracts, adapter tripwire | ok | backends (tripwire), adr pin |
| 10.1-10.14 adversarial verification, real Docker suite mandatory in CI | ok | D 193/0 x2 (sections A-M list, each named in the job log), L; 10.13 jobs are mandatory (`WF_REQUIRE_DOCKER=1`), a missing daemon fails |
| 11.1-11.4 docs, packaging, Codex regenerated, Groma, disk monitoring | ok | adr 478/0, install 38/0, codex-plugin 25/0, docs-drift 26/0; D G3 (disk threshold cancels, `disk_quota_exceeded`) |
| 12.1-12.6 unattended path, resolver semantics, failure modes, harness credentials, Docker usable non-interactively | ok | credentials 556/0, cli (no TTY, stdin /dev/null, watchdog), D A3 |
| 13.1-13.7 schema v2, transitions, gates G1-G5, inspector-only changes, recovery scan, released-v1 client, WF-007 suites on v2 | ok | obligations 350, obligations-api 386, v1client 228, migrations 41, recovery 487, all 14 other forgerun suites; WF-007-era assertions unchanged except those listed in decisions (AC-13.7 amendment) |
| 14.1-14.7 fence, role model, clocks, quiescence, credential hold, scoped uncertainty | ok | fence 408, quiesce 282, reconcile 290; D G1, G2, I1 |
| 15.1 node identity layers, rollback detection | ok | node 154/0, doctor in cli; macOS sources verified on arm64 (Intel and real sleep/wake not) |
| 15.2 continuity | ok | runtime 356/0; D A2, I1; L |
| 15.3 retirement | ok, with note | runtime suite; CLI `runtime retire` reaches only `attested_loss` (see Notes) |
| 16.1 closure checks | ok, with note | closure 173/0 (planted writable components refused, exec spy), install 38/0; success path of the real first stage not tested on a protected install (see Notes) |
| 16.2 autonomous capability gate in code | **FAIL** | gate itself ok (policy 189/0, authz); bypass via D2 |
| 16.3 trusted invocation boundary | **FAIL** | D1 (reconcile, cancel); admin commands and run/cleanup ok |
| 17.1 exposure records before delivery, never discharged | ok | credentials, obligations-api, retirement tests |

## Notes you asked about

- **`runtime retire` from the CLI reaches only `attested_loss`** (no production Observers; classes 1 and 2 are refused as `evidence_unverifiable`). Does **not** fail an AC: AC-15.3 requires administrative authorization, an evidence class, a durable audit and a non-interactive command, all present; no AC requires a production observer. It is documented in the ADR (runtime-retirement 2026-12-09 entry) and decisions. Debt for WF-008B/WF-009. Note S-3 (a missing `node.json` weakens `retire`'s gate and writes an empty `node_binding` into the audit row) is the related low finding.
- **`forge-worker check` success path untested outside a protected installation.** The CLI suite calls `dispatch` by path (the first stage runs before it in production); the install test accepts "ok or the first stage's own refusal" on a dev host; the mise Python fails the first stage on this host by design (decisions T3). So no test shows `check` exiting 0 through the real `-I -S` entry on a protected interpreter, and `closure.py`'s passing-path process tests print SKIPPED where no clean interpreter exists (here they ran: closure 173/0). Does **not** fail AC-16.1 (the AC is detection of planted components, covered by planted fixtures); the success path belongs to the protected installation of WF-008B. Non-blocking debt.

## Non-blocking debt (accepted or recorded, none fails an AC)

- **N1 dockerapi suite hang, now with a stack.** Under `check-all --quick` the suite hit its 900 s watchdog once (rc 3). `faulthandler` dump from the check log: main thread in `AttachSession.iter_frames` -> `recv_into` (test line 576, the first attach case), and the fake daemon's server thread in `fakedocker._hijack` line 817, `conn.recv(65536)`, waiting for the client's stdin EOF. The product's attach read is unbounded in time by design (plan 6); the fake's `recv` has no timeout, so one missed EOF hangs the pair. Same signature as the residual recorded in plan 19.1 (r1, ~36 min, not reproduced). Not reproduced here in 368 isolated runs (up to 16 parallel) plus the 356/0 sequential run; an AF_UNIX `sendall` + `shutdown(SHUT_WR)` microbenchmark (20,000 iterations, 4 threads) lost no EOF. I did not establish whether the EOF was never delivered or `close_stdin` swallowed an `OSError` (it does `except OSError: pass`). Suggested follow-up for a dev agent: a bounded `recv` in the fake (turning a hang into a failure with a message) and have `close_stdin` record rather than swallow. No retry, skip or longer timeout was applied.
- **N2** decisions.md T14 says "no unit test pins `AttachSession.close`": the dockerapi suite now has one (the socketpair test after case E, "closing a session whose reader thread is blocked in recv"). The decisions line is stale.
- **N3** security lows S-3 .. S-7 (deferred by the maintainer's directive): node-less admin gate shortcut for retire/cleanup/image verify; CI apt key check reads the first `fpr` only; floating action tags; `images.py` `^...$` regex accepts a trailing newline (the same class as b2c57b0's `_GRANT` fix); `env:` grant refs not name-screened.
- **N4** unverified on real runtimes, as recorded: Intel macOS, real sleep/wake, macOS host process groups (always `unknown`, blocks release by design), Docker Desktop barrier section (never restarted by design), `unrestricted` preflight against a real bridge, run-local pods/services beyond F2/B3.
- **N5** library-only operations: initial `node.provision`, `inspect_attempt` (see AC-1.4).

## Environment faults (kept apart from defects)

- Running the repo's checks from `git archive` (not a git repo) makes `check-docs-formula`, `wellforge.test.sh`, `release.test.sh` and the mise shellcheck row fail; they pass in the worktree (see table). Nothing to fix in the product.
- Pre-existing leaked processes from earlier sessions (python children of the host-backend tests, about 11h50m old at the time of this pass, pids 5043..5818) and `forgeworker-test-*` directories in the user temp dir. They are not mine and were not touched (no pkill). They suggest some suite leaves children behind when a run is killed.

## Tests added

`wellforge-plugin/scripts/tests/forgeworker-qe-invocation.repro.py` (reproduction of D1 and D2, 1 passed / 5 failed at 28ee3b4). No product code changed. No other file modified apart from this report.

## Recommendations

- Dev agent: fix D1 (run the §5.1 check before `reconcile` and `cancel`; refuse `--take-over-active-lease` unless the gate passed against an existing `node.json`) and D2 (refuse CLI reprovision that changes `profile` away from `autonomous_isolated` or changes `service_uid`/`operator_uid` on an existing autonomous node, or require a distinct admin identity); then rename the repro to `.test.py` and wire it in `ci.yml` and `check-all.sh`; regenerate the Codex package (the shipped `forge-worker.py` is a copy); re-run QE for the two defects only (targeted), plus the security reviewer on that diff.
- owasp-reviewer: already run (security-report.md, REVIEW REQUIRED); a re-check of the D1/D2 fix is warranted (auth boundary).
- The maintainer decides whether D2 is WF-008 or WF-008B scope; QE holds it blocking against AC-16.2 as written.
- T17 stays unticked.
