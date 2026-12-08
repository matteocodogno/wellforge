# QE report - WF-008 workspace and worker isolation, CHECKPOINT 1

Scope: tasks T1, T2, T4, T5, T6, T7 only (T3 and T8-T17 not started; their absence is not a defect).
Branch `wf008-workspace-isolation`, base `main` 303562b. Production tier, full mode (nothing advisory).
Environment: macOS arm64, mise Python 3.13.18, SQLite 3.54.1, `PYTHONDONTWRITEBYTECODE` unset, `WF_REQUIRE_STORE=1`.
No tests were added: every done-when was already proven by an executed check (see below).

## QE verdict: PASS        (measured at 15642d6; this report is the only commit after it)

| Check | Threshold | Actual | Result |
|---|---|---|---|
| forgeworker suites, host 3.13 | all pass | base 243, dockerapi 272 (275 with real-daemon smoke), fence 326, runtime 295, quiesce 188, reconcile 189; 0 failed | ok |
| forgeworker repeat stability | no flake | fence/runtime/dockerapi/obligations x3 identical | ok |
| forgerun suites (WF-007 regression), host | all pass | cli 195, concurrency 51, crash 317, db 93, effects 407, export 95 (needs pyyaml, run via uv), idempotency 257, import 191, leases 217, lifecycle 113, location 150, migrations 41, obligations-api 282, obligations 261, recovery 487, replay 85, store 170, v1client 51; 0 failed | ok |
| Linux container (`ghcr.io/astral-sh/uv:debian`, managed Python 3.13.18 / SQLite 3.54.1 on tmpfs, `--user 0` and `--user 1000`) | all pass | every forgeworker suite and every forgerun suite green at both uids (base 241, dockerapi 272, fence 326, runtime 295, quiesce 188, reconcile 189, recovery 487, import 191, idempotency 257, obligations 261, obligations-api 282, v1client 51, crash 317, effects 407, concurrency 51, cli 193/195, db 92, location 148/150, export 95). Counts below host (base 241 vs 243, db 92 vs 93, cli/location root-only skips) are platform/uid-conditional assertions, not failures | ok |
| `mise run check -- --quick` (PATH with copier venv) | exit 0 | rc=0, "all run checks passed, 3 skipped" (root-render etc, prompt evals, generated-gates: --quick/off by default) | ok |
| Real-daemon smoke (T4 done-when) | read-only endpoints pass | `WF_DOCKER_SMOKE_SOCKET=~/.docker/run/docker.sock`: Docker Desktop API 1.51 (min 1.24), Docker 28.5.1, 275/0. Linux-CI step is wired in ci.yml but has not run (no push) | ok (local); CI run pending |
| AC-13.7 (WF-007 suites unmodified on v2) | only version literals, plan-mandated closed-set additions, synthetic-v2 scaffolding replaced | diff of the 9 edited WF-007 suites + driver matches decisions.md line for line; no recovery/lease/effect/replay/historical assertion edited; forgerun-{cli,concurrency,effects,idempotency,recovery,replay} untouched | ok |
| v1 released client (`plugin-v2.80.0` fixture) + direct SQL | cannot violate any obligation invariant | v1client 51/0, obligations 261/0 | ok |
| T2 mutation harness (`forgerun-obligations-mutants.py -j 4`, re-run by QE) | all killed or documented equivalent | 232 mutants, 222 killed, 10 survivors all in the documented-equivalent list, 0 invalid | ok |
| Spot mutants by QE (scratch copy in /tmp, original restored) | each killed | 14/14 killed by the primary suite: G1-ignores-retired, G5 off, G4 off, volume never_created without barrier (trigger), insert on sealed attempt, controller mutates after seal, attested_loss accepted while answering, barrier accepts exit != 255, JSON depth cap off, fs O_NOFOLLOW dropped, tombstone released before barrier, volume never_created without barrier (quiesce), barrier (b) without controller dead, credential write after seal | ok |
| Codex package regenerated, not hand-edited | byte-identical to generator | `adapters/codex/generate.py --package` into /tmp: `diff -rq` against `wellforge-codex-plugin` empty; forgerun copy byte-identical to the plugin's | ok |
| No change to existing CLI/plugin or central gates | none | files outside forgerun/forgeworker/tests/specs/docs-adr/codex copy: `.github/workflows/ci.yml` (new steps only), `scripts/check-all.sh` (new runner + suite names), `tests/fakedocker.py`; `forge-run.py` and `gates/**` untouched | ok |
| Wiring | each suite in check-all and CI | all 6 forgeworker + 3 new forgerun suites named in check-all and in ci.yml; CI sets `WF_REQUIRE_STORE=1` and `WF_DOCKER_SMOKE_SOCKET` | ok |
| Determinism (no sleeps for sync) | none | one poll-with-deadline for process death in forgeworker-base (line 730); no other `time.sleep` in forgeworker tests, driver or fake | ok |

## Done-when, task by task

- T1: base suite green host and Linux (root, uid 1000), bytecode on; symlink/ownership, PID-reuse, clock-injection covered; M9 (drop O_NOFOLLOW) killed; quick check green. Met.
- T2: every existing WF-007 suite passes on v2 (AC-13.7 as amended); v1 client and direct SQL cannot violate invariants; recovery scans waiting and closed native runs; mutants killed (232/222/10 equivalent). Met.
- T4: every plan section 6 endpoint is exercised against the fake server (checked method by method, including system df, networks, volumes, archive, attach); distinct errors for oversize/malformed/unsupported version; no env/context/config consulted; real-daemon smoke passed locally. Met (see drift D2).
- T5: no mutating request or credential byte after the seal (M5, M14 killed), lock replacement detected, registration gap explicit, verifier never targets verifier/scheduler/multi-role process, failed lease read refuses with zero requests. Met.
- T6: replacement, missing sentinel, changed endpoint, restored data root all `unknown`; graceful restart is not a barrier; retirement never authorizes a new attempt or discharges exposures; cleanup acts only on recorded obligations' objects; M6 killed. Met.
- T7: delayed create/start, withheld responses, crash after 201, restart between check and send, sleep/wake, foreign/look-alike objects, 0/1/20/21/100+ converge; tombstone retained until a proven barrier (M11, M13 killed); no `never_created` from timeout or absence (M12 killed). Met.

## Defects

None (no failing check, no unproven done-when).

## Drift findings (decisions.md against plan text)

Not drift (reinterpretations inside the plan text or stricter in the safe direction): T2 recover `recovery_required` vs `needs_human` (plan 7.5 says "or"); T2 `schema_contract` covering v2 objects only; T2 36 triggers (plan 7.3 minimum, adds `ever_held`, `barrier_ref`, live-match rules); T5 verifier mutates only after sealing (plan 8.2 literal reading would allow an unsealed verifier; stricter and consistent with 8.10); T5 one-way error mappings; T7 SIGTERM only, never SIGKILL (consistent with 8.7 "a frozen controller is not dead"); T7 deterministic tombstone nonce; T1 `TimeoutsInvalid`, lease default = lower bound.

Actual drift, needs a plan amendment or a follow-up task, owner: main loop / architect:
- D1 (T1, `procid.py`): macOS `node_boot_session` = `kern.bootsessionuuid` only; plan 8.9 table and 5.2 say `kern.boottime` + boot session UUID. The rationale (a stepped wall clock moves boottime and would fake a barrier) is sound and safe-direction, but the normative text is contradicted. Amend plan 8.9 or re-verify in T3 (which is already tasked to verify these UNVERIFIED sources).
- D2 (T4, `dockerapi.py`): the plan 6 start-up probe "a duplicate network name returns 409, else `backend_unavailable`" is opt-in (`negotiate(probe_network_name=)`); the default negotiation does not enforce it. A caller that forgets the flag silently skips a plan-mandated refusal. T8/T13 must pass it, or the plan must say it is opt-in. Add a task note now so it is not lost.

Loose ends (not drift, no owner decision needed yet):
- L1 (T6): `attested_loss` is accepted when the endpoint answers with the recorded daemon ID but without (or with another) sentinel; this is the plan's literal condition and is pinned by tests (runtime test lines 889, 893), but it means a live daemon whose sentinel was deleted can be retired by attestation. Maintainer should confirm this edge is intended (plan 7.7 vs "a live runtime is reconciled").
- L2 (T7): when a 409 identifies the original, the opened tombstone obligation stays `open` forever (non-blocking, as approved) and will appear in every `doctor --obligations` listing; plan 7.2 has no transition for it. Needs a rule (e.g. closing it with the guarded obligation) before T14/T16 output is user-facing.
- L3 (T7): `adopted` and `barrier.canary` journal lines use `Fence._append` (private API) because fence.py was outside T7's touch; give the fence a public event writer in a later task.
- L4 (T2): `doctor --obligations` is library-only (`list_obligations`); no CLI yet (plan 7.5, AC-13.5 `doctor` never mutates). Owned by T3/T14-T16.
- L5 (local gate): `check-all.sh`'s forgeworker runner accepts any Python >= 3.9; on a system Python with SQLite < 3.51.3 the store-bound sections print "SKIPPED: not a verification" and the suite still reports ok (observed claim in decisions, not re-measured on 3.9 here). CI sets `WF_REQUIRE_STORE=1`, so CI cannot skip, but a local green on an old Python proves less. Consider failing the local runner when the interpreter's SQLite is too old.

## ACs claimed by T1-T7 that are not (fully) proven by this slice

- AC-5.4 (T4): "closure-checked chain" part needs T3 (`closure.py`); endpoint/no-env/no-context part proven.
- AC-7.1 (T2): cancellation recorded through fenced journal and obligations, after-lease-expiry rule: the store/gate half is proven; the cancellation flow is T13.
- AC-17.1 (T2): exposure records are store-side only (insert-only, never discharged by retirement: proven); "written before delivery" belongs to T9.
- AC-14.5, 15.2, 2.8, 7.6, 10.8-10.11: proven at level F (fake daemon). Their D (real Docker, rootless and rootful Linux CI) and L (macOS Lima) levels are not part of checkpoint 1; real-daemon canary exit-code mapping 255/137 is UNVERIFIED (fake only, as T6/T7 state). The Linux CI smoke step has not run yet.
- AC-13.5 (`doctor` never mutates): library-level only, see L4.
- AC-14.3 verifier terminating a controller: real-process tests exist; macOS pid-reuse residual is stated, not eliminated.

## Environment faults

None. (uv is not on PATH on this host; it lives under `~/.local/share/mise/installs/uv/0.13.10/`, used for the pyyaml-dependent export suite and the container runs.)

## Evidence

Logs are in `/tmp/qe-wf008-x1/` (per-suite logs, `check-quick.log`, `t2-mutants.log`, mutation scripts). Scratch mutation tree `/tmp/qe-wf008-x1/mut` (the worktree was never mutated). `__pycache__` removed from the worktree after the runs.

## Recommendations

- owasp-reviewer pass: recommended before T3/T8 start (this slice has Unix-socket HTTP client, file-lock/identity handling, process signalling by identity, tar/archive path handling in dockerapi, SQL triggers; credential paths arrive in T9 but the bootstrap hold in fence.py already writes credential bytes).
- Commands re-run by QE: `cd wellforge-plugin/scripts/tests && WF_REQUIRE_STORE=1 $(mise which python) <suite>.test.py`; `PATH=<main>/.venv/bin:$PATH mise run check -- --quick`; `docker run --rm --user {0,1000}:{0,1000} --tmpfs /tmp:exec,mode=1777,size=2g -v <worktree>:/src:ro ghcr.io/astral-sh/uv:debian bash <script>` (copies the tree to /tmp, `uv python install 3.13` into tmpfs); `forgerun-obligations-mutants.py -j 4`.
