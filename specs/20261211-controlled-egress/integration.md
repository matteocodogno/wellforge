# WF-008C integration plan, protected Linux guest and D7 acceptance

Prepared 2026-12-12 from read-only inspection of:
- `origin/wf008b-autonomous-deployment` at 8b08c8c, re-checked at 7eaa314;
- `origin/wf009-headless-runner` at 6145da9, re-checked at 7cafce1;
- `main` at c71351d.

§2 and §3 were rewritten, and §4 and §5 added, for the maintainer's I13 and I14 decisions (2026-12-12).

Nothing here is authorized to run. Each window needs its own explicit go-ahead from the operator.

## 1. Integration checklist

| # | Item | Owner and state | WF-008C requirement |
|---|---|---|---|
| I1 | Protected catalogue location | WF-008B: no slot. `Layout.entries()` has no `egress.json`. The `etc` directory is root 0755, and `deployment.json` is root 0644 and refuses unknown keys. | **Revised (maintainer, 2026-12-12):** the authoritative catalogue is administrator-managed configuration in the WF-008B configuration tree, for example `<etc>/egress.json`, root 0644 (the service reads it, never writes it), managed like `deployment.json`. It is never in the service-writable `state`. `egress.read_catalogue` takes that path and root ownership at T8. Kept separate: the policy configuration (etc); the immutable per-attempt snapshot and its digests (negotiation result, relay command, labels); mutable operational state (state); derived evidence (attempt directory, `egress.log`). A catalogue change never touches a running attempt: its snapshot is bound at negotiation (run X5 shows the relay keeps its hosts after the catalogue grows). |
| I2 | Immutable policy identity | WF-008C: done per attempt (`policy_digest`, `binding_digest`) | The digest is recorded in the negotiation result, the relay, its labels and the evidence. Once the compiled plan exists, the snapshot is read once per attempt and bound alongside the plan snapshot (I7). |
| I3 | Deployment readiness and doctor | WF-008B: checks are `config` … `boot_recovery`. `cloud_connected` is a constant pin, `"unavailable (WF-008C)"`. | Add an `egress` doctor check: the catalogue parses, the enforcement image verifies against the library pin, and a self-test runs. The `cloud_connected` pin changes only with a separate rollout decision, not at integration. The forgenode policy pin test refuses any `egress` name: amend it deliberately, in the same change. |
| I4 | Enforcement image provisioning | WF-008B: `forge-node image pull` has its definition path fixed to the worker image | Add a selector (e.g. `--enforcement`) that pulls by digest and records provenance against `adapters/egress-image/definition.json`, plus a bundle entry. The library pin (`egress.ENFORCEMENT_IMAGE`) is authoritative. |
| I5 | Request-envelope authorization | WF-009: `NETWORK_POLICIES` has no `controlled-egress`. The envelope has exactly `backend`, `network_policy`, `effect_scope`. Identity is the peer uid; nothing is signed. | Add `controlled-egress` and `egress_profile` to the envelope. `scope_digest` and the post-submit freeze then cover them. The enforcement image comes from runner and node configuration, never the request. Refuse `controlled-egress` with the host backend at submit (an open WF-009 item). |
| I6 | Gate networking fixed to `none` | WF-009: fixed in caf250a (`GATE_NETWORK = "none"`). It is tested, including the `controlled-egress` rows. | None. Keep the test rows pinned when `controlled-egress` enters the envelope. |
| I7 | Compiled-plan single snapshot | WF-008B T12 (pending, deferred until WF-009 merges); WF-009 blocker B-1 (plan read twice) | The egress policy snapshot must not be a second read of the plan. It is taken once per attempt from the catalogue and recorded with the plan hash. WF-008C changes nothing here; it depends on T12 landing first. |
| I8 | Trusted verifier registration | Nobody: no production egress verifier exists. WF-009 registers no authz verifier; its `runner` session is attended and trusted-development only. | The autonomous cell stays unavailable. Registering a production verifier is a rollout decision. The test verifier stays in the tests (X4, `child_env`) and must never ship in forgenode or forgesched. |
| I9 | Container harness execution | WF-009: claude-code is host only. The container backend refuses `harness_config` (`login` mode); `serve` passes no container configuration. | Container plus `api-key` mode only: `ANTHROPIC_API_KEY` as an `env:` grant over bootstrap stdin, `--bare`. `serve` gets the worker and enforcement image configuration. `--plugin-dir` must exist in the image or the workspace. The fixed non-secret variables (I10) go into the bootstrap. |
| I10 | Harness non-essential traffic | WF-008C plus WF-009 adapter | Under `--egress-proxy`, the bootstrap must set fixed values `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` and `DISABLE_AUTOUPDATER=1`. They are not grants. This is a product change, made at T9. |
| I11 | Outcome of an enforcement loss | Library side: **done** (`cancelled`, never `ok`, error `egress_enforcement_lost`, reason in the durable cancel ledger; run X4). WF-009 `_map`: a cancel other than a timeout becomes `cancelled`, hard-coded `"cancel": "operator"` | T9: map `error.code == egress_enforcement_lost` (or the ledger reason) to its own non-retried failure, never an operator cancel. |
| I12 | Reconciliation after a controller crash | **Done, deterministically** (a shared-nonce defect was fixed; run X5). | A real-daemon crash recovery runs in the integration CI and in guest window G1 (§2.3). The relay's `ttl_s` stays the backstop. |

**Requirements recorded at the accepted checkpoint `6323277` (maintainer, 2026-12-12):**

| # | Requirement | State |
|---|---|---|
| I11a | **Outcome precedence.** The first (operator) cancel request is preserved. But if enforcement is lost while execution is still active or termination is uncertain, the loss stays **independently visible in durable evidence** and is never hidden behind a successful cancel result. Today, with an operator cancel first, `_wait` returns before any health check, so a later loss is not recorded (run X4(e) only shows the operator request is kept). | Open: integration. Record the loss next to (not instead of) the first request, e.g. a health observation in the cancel ledger's progress, and set `ok: false` when it happens before termination is verified. Cover the operator-cancel / enforcement-loss race in integration verification. |
| I12a | **Cross-feature regression.** The shared-nonce defect also affects WF-008A `run-local` pods (sandbox and worker). The WF-008B and WF-009 sessions were notified on 2026-12-12 (code, mechanism, correction 511a6ab). WF-008C owns the correction unless decided otherwise. | Open: add a dedicated `run-local` crash-recovery regression (a real controller killed after launch; reconcile converges; nothing left). |
| I12b | **Fail closed on ambiguous or legacy ownership.** Resources created before the fix (several containers on one nonce) must still resolve to `ownership_mismatch` and block, never be adopted. `quiesce.adopt` is unchanged. | Keep a regression that seeds two containers on one nonce and expects `mismatch` and blocking. |
| I12c | **Real-daemon crash recovery** is mandatory before WF-008C is done. | Open: the integration CI (§5.4) and guest window G1 (§2.3, step 5.7). Mandatory. |
| A1 | **One-shot acceptance authorization** (accepted in principle). | Open: implement at integration, within these bounds. |
| I13 | **Git history given to an isolated worker under the native profile** (raised by WF-009, D-SHALLOW-1, a10d5fb). The native profile needs the base's whole ancestry, for prepare's predating check and verify's full-history secret scan. The container backend gets WF-008A's depth-1 bundle, so native + container (and so native + controlled-egress) is refused today as `history_incomplete`. | **Decided 2026-12-12: option (c)**, designed in §4. Keep D-NATCONT-1 until the replacement is verified end to end. Do not simply widen `NATIVE_HISTORY_BACKENDS`. WF-008C owns the integration design, coordinating with WF-009 on scheduler and gate semantics. I13 must land before D7 (§3). *History of the decision:* options were (a) refuse native + container at submit; (b) widen the worker's source bundle to the complete ancestry under an explicit authorization contract; (c) keep the worker at depth 1 and run the history-dependent checks runner-side on `repo.git`, outside the worker. **WF-008C recommends (c).** Under controlled-egress, anything a worker holds can be sent to an allowed host (accepted residual D6), so widening its history widens what could be exfiltrated. WF-009 also records that a worker-side `history_gap` cannot defend against a hostile worker, so the boundary is already runner-side. (a) is the fallback until (c) exists. **Update (2026-12-12):** WF-009 implemented the fallback (a) as D-NATCONT-1 (wf009-headless-runner 7cafce1, not merged). Submit refuses `native` on any backend but host (`verification_unavailable` / `native_history_unavailable`, allowlist `NATIVE_HISTORY_BACKENDS = ("host",)`, before any row, fetch or credential lookup). Worker history is not widened. Adopting (c) later means widening that allowlist, plus updating WF-009's s16 scenario and its forgesched-policy D-NATCONT-1 tests. Owner to be decided (WF-009 owns the gates, WF-008A/C the bundle). |
| I14 | **Topology change (WF-008B A19/A20, accepted 2026-12-12).** Linux is the only autonomous target. Native macOS autonomous deployment is deferred, and every autonomous entry point refuses off Linux. On Linux, A20 checks the kernel credentials of the node, the user manager, rootlesskit, dockerd, containerd and the userns processes before `ready`. | **Decided 2026-12-12: a protected Linux guest**, a dedicated disposable Linux VM on the Mac Studio (§2). The host and hypervisor are trusted, and the WellForge boundary lies entirely inside Linux. *History of the decision:* the earlier §2 assumed the macOS-plus-Lima reference template, which is no longer the protected target. D7 must run against a `forge-node install`ed **Linux** node, not a fixture: for example a disposable Linux VM on this Mac with `forge-node install` inside it, or a dedicated Linux host. §2 and §3 were re-planned on 2026-12-12. What WF-008C needs from the Linux node: no new unit, process, namespace hook or relaxation of A20. The relay, forwarder and sandbox are ordinary containers of the rootless dockerd, at container uids 10001 and 10002, which must fall inside the bounded subordinate range. **WF-008B confirmed (2026-12-12):** A20 admits both as `userns_runtime`. The map is `0 -> service uid`, `1 -> subid base`, so they appear on the host as base + 10000 and base + 10001, inside the 65536 ids install allocates. It checked this read-only with synthetic records; a running container also passed in rootless CI. Two things must not happen: a container outside the account's user-manager cgroup, or a nested or extra user namespace mapping outside the range. Both fail closed (`unknown` / `foreign_mapping`). WF-008B has recorded the T8 additions on its T12 checklist. Egress goes through rootlesskit's existing network driver; host loopback must stay disabled (the `dockerd-rootless.sh` default), and the relay refuses non-global addresses anyway. The run-owned tmpfs socket volume already passed on rootless dockerd in CI. T8 adds `controlled-egress` to the capability gate, with the catalogue (I1), the enforcement image (I4), the doctor check (I3) and the pin amendment, explicitly. |

**A1 bounds:**
- **The record.** The approval record is administrator-controlled and immutable to the service (root-owned configuration).
- **The binding.** It is bound to the exact run, attempt, policy snapshot (`policy_digest`), worker and enforcement
  image Ids, credential grants (names and slots) and expiry.
- **Consumption** is durable, transactional and replay-safe across controller crashes and restarts. It reuses
  WF-007's store and ownership mechanisms: for example, a consumption row written in the same transaction that binds
  it to the attempt, so the first committed binding wins, a replay is refused, and a crashed attempt's consumption
  stays visible to reconcile.
- **Limits.** No separate authorization database, and no WF-010 engine.
- **Spend.** No hard spending bound is inferred from measured retries or estimated provider usage. The structural
  bound in §3 is a planning figure; the approved ceiling is a separate decision, and the provider limit is only a
  backstop.

**Integration CI (the single remaining iteration):** the full scope is in §5.4. The minimum:
- Run it only once I1–I10 are wired.
- It must include the real-daemon X1–X4 and the run suite's X4–X6 (I11, I12, pin binding).
- It must include the changes no CI has run yet: the enforcement pin, the I11 outcome, and per-container nonces.

**Production authorization proposal** (for the real-harness acceptance only; not WF-010, not implemented, not registered):
- **The record.** A one-shot operator authorization: a root-owned JSON record in the WF-008B configuration tree, for
  example `<etc>/egress-authorizations/<run_id>.<attempt_id>.json`, written by an administrator command. It names:
  - the run and attempt;
  - the `policy_digest` (computable in advance from the catalogue and profile);
  - the enforcement and worker image Ids;
  - the grant names and their credential slots;
  - a short expiry and a nonce.
- **The verifier.** The node service registers it only when such a record exists. It returns True only if:
  - every field matches exactly;
  - the record has not expired;
  - the record has not been consumed. It is consumed atomically on first use and never reused.
- **The change it needs.** `authz.check_egress` and its verifier signature must also receive the two image Ids and the
  grant names and slots, which they do not today.
- **Boundaries.** There is no unconditional callback, no registration in tests' production paths, and no change to
  `cloud_connected`.

## 2. Protected Linux guest for integrated acceptance (I14; prepared, do not start)

**Decision (maintainer, 2026-12-12).** Integrated protected acceptance runs in a dedicated, disposable Linux VM on the
Mac Studio:
- The macOS host and the hypervisor are trusted infrastructure.
- The WellForge protected deployment boundary lies entirely inside Linux. This is the "separately provisioned Linux
  guest operated as an externally managed node" that WF-008B's NODE-DEPLOYMENT lists as a follow-up. It is **not**
  native macOS autonomous deployment.
- It supersedes the earlier macOS-plus-Lima-template procedure. That template is not the protected target, and its
  disposable evidence never counted as protected-deployment evidence.

### 2.1 Topology and trust boundaries

| Layer | What it is | Trust |
|---|---|---|
| macOS host, the operator's account | runs the hypervisor front end (`limactl` 2.3.0, `vz`) under its own `LIMA_HOME`; holds the guest's SSH key | trusted infrastructure; it never holds a WellForge credential, a WellForge configuration or a run |
| Hypervisor and VM | `vz`, default user-mode NAT, no `socket_vmnet`, no `sudo` | trusted infrastructure |
| Guest root | the WF-008B **administrator**: runs the prerequisites, `forge-node install`, `credential set`, `register-runtime` and the authorization command | inside the boundary, like any Linux node's administrator |
| Guest `wellforge` service identity | the control plane plus rootless `dockerd` (a lingering user unit), A20-checked | the node TCB (WF-008B D1) |
| Containers on rootless dockerd | sandbox, worker, forwarder, relay, gate and history-verifier containers, at container uids 10001 and 10002, which map to base + 10000 and base + 10001 | workers untrusted; enforcement and verifier images are pinned trusted code |
| Provider | `api.anthropic.com:443` through the per-run relay only | external |

**Guest configuration (requirements, each checked in the evidence):**
- **No host mounts.** Lima `plain: true` and `mounts: []`. The repository goes in as a `git archive` of a pinned sha over the SSH channel.
- **No agent forwarding.** `ssh.forwardAgent: false` and `ssh.loadDotSSHPubKeys: false`: only the instance's own key, inside the instance's `LIMA_HOME`.
- **No port forwards, no containerd.** No port forwards beyond Lima's SSH, and no Lima-managed containerd (`containerd.system: false`, `containerd.user: false`).
- **No host credentials.** No host environment, keychain, `~/.ssh`, `~/.docker`, `~/.claude`, git credential helper or Tailscale identity enters the guest.
- **The guest's SSH session is the administrator's console**, never the service's. The service account has no SSH key.
- **No host changes.** Nothing on the host's networking, firewall, DNS, Tailscale, Docker Desktop or default `~/.lima`, and nothing on the paused macOS WellForge installation (`/Library/WellForge…`, its LaunchDaemons and its Lima home are never read, started or stopped).
- **No reuse of another session's VM.** Use a unique instance `wf008c-g-<8 hex>` under `LIMA_HOME=$HOME/wellforge-development/wf008c.lnx7lJ/guest/lima`. Nothing else is listed, started, stopped or deleted. Other `LIMA_HOME`s are never set.
- **A20 runs unrelaxed:**
  - the subordinate-id range comes from install (65536 ids);
  - `Delegate=` is set via the WF-008B drop-in;
  - host loopback stays disabled in rootlesskit;
  - no nested or extra user namespace is created by WellForge code.

  The guest kernel is not the macOS kernel, so A20's process-identity checks run in the guest as on any Linux node.

**Accepted residuals of this topology (recorded, not mitigated here):**
- The host account and the hypervisor can read guest memory, and so the vault copy. This is the "trusted infrastructure" premise.
- The guest's outbound traffic leaves through the host's NAT. The relay is still the only component with external connectivity inside the guest.
- Lima's SSH channel is an administrator path into the guest. It is used only for the steps listed, and its commands are recorded.

### 2.2 Preconditions (each confirmed immediately before a window)

1. WF-009 and WF-008B are merged to `main`, and WF-008B T12 has landed (§5.2).
2. The integrated candidate is on the WF-008C branch. Its integration CI run (§5.4) is green on that exact sha.
3. Every image the guest needs has a digest, a provenance record and an authorized distribution path (§5.3, open decision P-DIST).
4. Host resources have been checked again, with no other session's privileged operation or VM window running:
   - Planned VM: 4 vCPU, 8 GiB, 40 GiB disk.
   - Host on 2026-12-12: 24 CPUs, 64 GiB, about 326 GiB free.
5. The operator has authorized the window explicitly. **G1** and **G2** are separate authorizations.

### 2.3 Window G1: install, enforcement, crash recovery, I13 (no credentials, no paid calls)

Wall time: at most 3 hours.

**Downloads, each pinned:**
- the Ubuntu 24.04 LTS cloud image, by sha256;
- the Docker apt packages `docker-ce 5:29.10.2` and `containerd.io 2.4.3`, with `docker-ce-rootless-extras`, `uidmap`, `slirp4netns` and `dbus-user-session`, from the Docker repository with key fingerprint `9DC858229FC7DD38854AE2D88D81803C0EBFCD88`. These are exactly WF-008B CI's "forge-node real Linux install" prerequisites;
- the WF-008B bundle, staged on the host by `forge-node stage` from the merged sha and copied in by digest.

**Procedure** (commands are fixed at window preparation from the merged branches; none are run before then):
1. **Create the guest.**
   - Create and start the instance from a WF-008C-owned template: Ubuntu 24.04, `vz`, `plain: true`, the settings in §2.1.
   - Validate the template read-only first (`limactl template validate`). Record its sha256.
2. **Administrator prerequisites, as guest root.**
   - The Docker apt source with the fingerprint check; packages at the pinned versions.
   - `/etc/systemd/system/user@.service.d/delegate.conf` with `Delegate=cpu cpuset io memory pids`.
   - Nothing else on the guest's network or firewall.
3. **Install.**
   - `forge-node plan`, then `forge-node install --bundle … --expect-digest … --operator … --authorized-by …`. Use the actual WF-008B installation procedure, not a fixture or a script of our own.
   - `forge-node verify` and `forge-node doctor --json`: every check, including A20 `runtime_identity` and the new `egress` check (I3).
4. **Images.**
   - `forge-node image pull` for the worker image, the enforcement image (I4 selector) and the history-verifier image (§4), each by digest, each with provenance.
   - Then `register-runtime --canary-image <worker Id>`.
   - The catalogue `/etc/wellforge/egress.json` is written by root at 0644 (I1). The service only reads it.
5. **Enforcement plane through the installed service** (the earlier procedure's checks, now on the protected node). Each check records what it observed and never assumes:
   1. **Network driver:** the rootlesskit `--net` driver, `--port-driver`, `--disable-host-loopback`, the MTU, and the slirp/pasta command line.
   2. **Host loopback:**
      - From the pod and from the relay, `10.0.2.2`, the guest's gateway and Lima's host address, and the guest's `127.0.0.1` daemon ports all fail.
      - The relay refuses them as non-global, even when a test profile names one.
   3. **IPv4 and IPv6:**
      - the relay bridge has no IPv6, and the pod has only `lo`;
      - direct IPv6 targets fail, and AAAA-only or mapped answers are refused;
      - whether the guest has a global IPv6 route is recorded.
   4. **Positive path:** the X1/X2 TLS check to the profile host is `ok` through the proxy. It is unauthenticated; no credential is used.
   5. **Bypass:** these all fail:
      - direct IPv4, direct IPv6, DNS and UDP;
      - a wrong host, an IP literal, a wrong port or a wrong method;
      - an SNI mismatch;
      - the gateway and metadata addresses.
   6. **I11 / I11a:**
      - Kill the relay, then the forwarder. `health` names each one.
      - A loss mid-run, and a loss in the exit slice, both end `cancelled`, `ok: false`, `egress_enforcement_lost`, with the ledger naming the loss.
      - The operator-cancel-then-loss race keeps the operator request **and** records the loss.
      - There is no second attempt.
   7. **I12c, real-daemon crash recovery.** Run it for both a controlled-egress run and a `run-local` run (I12a):
      - SIGKILL the service's controller after launch. The plane keeps running and nothing is assumed dead.
      - Every obligation is `held`, and a second claim is refused.
      - Grow the catalogue: the running relay keeps its hosts.
      - Restart the service. Recovery precedes dispatch.
      - Reconcile completes, creates nothing, and leaves no `wf-egr`/`wf-fwd`/`wf-sbx`/`wf-egv` container or bridge.
   8. **I12b:** two containers seeded on one nonce resolve to `ownership_mismatch` and block. They are never adopted.
6. **I13 scenarios §4.3 H1–H7** on the installed node, with the fixture repositories copied in as `git bundle`s. No model call: the execute step is the fake harness.
7. **Negative authorization checks** that need no credential:
   - N3: no record, or an expired, mismatched or consumed record. The run is refused before any vault access.
   - N6: a test bootstrap without the proxy variables has no route.
8. **Leave the guest for G2, or destroy it.**
   - If G2 is not authorized within the same day, destroy it: `limactl stop`, `limactl delete --force`, then remove that `LIMA_HOME` only.
   - G2 then starts from a fresh guest.

**Evidence from G1:**
- the instance name and template sha;
- the guest kernel and distribution;
- the A20 doctor record;
- the driver lines;
- per-scenario results with suite counts;
- the reconcile records;
- the confirmation that the host's `~/.lima`, the Docker context and the paused macOS installation are unchanged.

**What G1 evidence is:** protected-node evidence for enforcement, recovery and I13. **What it is not:** D7, because no credential and no model execution are involved.

### 2.4 Window G2: D7 (credential, paid)

G2 is §3, run on the G1 guest or on a fresh guest installed the same way. If the guest is fresh, steps 1–4 and 5.1 are repeated and recorded.

## 3. D7 integrated acceptance (revised 2026-12-12 for I13/I14; prepared, not authorized)

**What satisfies D7.** A WF-009 native-profile run submitted to the scheduler on the installed guest node. It dispatches through WF-008B T12 to the container backend under `controlled-egress` and the `claude-code-anthropic` profile, and it exercises every one of these:
1. **Real credential provisioning:** `forge-node credential set ANTHROPIC_API_KEY` as guest root, with the value on stdin from the administrator's console. It is never argv, a file, the conversation or a host variable. It is stored with `systemd-creds`, `LoadCredentialEncrypted=`, in the service's in-memory vault.
2. **The one-shot authorization (A1):** a root-owned record bound to the run, attempt, `policy_digest`, worker and enforcement image Ids, grants and slots, and expiry. It is consumed transactionally in the WF-007 store.
3. **Controlled egress (D1–D4):** the negotiated snapshot, the in-pod self-test and the relay evidence.
4. **Actual harness execution:** Claude Code in the pinned worker image, `api-key` mode, `--bare`, the fixed non-essential-traffic variables (I10). The key is delivered over the bootstrap's stdin, inside the hold, only after negotiation, authorization and the self-test.
5. **Trusted history verification (I13, §4):** prepare's predating check and verify's history checks run in the history-verifier container, bound to the run.
6. **Reconciliation and cleanup:** the attempt's resources are reconciled to nothing, and the run closes with a gate-decided verdict.

A manually exported key, a standalone `claude -p`, a provider smoke test, or any run that bypasses the scheduler, the service vault or the authorization record **does not satisfy D7**. A run whose verdict is `rejected` or `remediation` still satisfies D7 if every element above ran and is evidenced. D7 is about the protected path, not the model's output quality. That follows the reading WF-009 recorded for AC-12.1.

**Why native, and why I13 first** (from the specifications, not assumed):
- AC-6.1 (`spec.md` US-6) names no profile. It requires the harness image under controlled egress with a protected non-interactive credential, refusal, and termination and cleanup.
- The integrated path is the WF-009 scheduler, dispatched by WF-008B T12.
- WF-009's Claude Code adapter executes only `native-execute`/`native-review`. Its spec says "a full-profile run is refused with `plan_not_executable`", and real full-profile execution is a WF-009 non-goal.
- `controlled-egress` is container-only: the policy matrix makes host × controlled-egress unsupported.
- Native on any backend but host is refused at submit (D-NATCONT-1, `NATIVE_HISTORY_BACKENDS = ("host",)`) until I13's replacement path is implemented and verified end to end.

**So I13 must land before D7.** The full profile cannot satisfy D7 independently without new WF-009 adapter work (full-profile procedures for Claude Code), which is outside WF-008C and would need its own authorization. D7's acceptance requirements are not relaxed to fit the full profile instead.

**Run definition:**
- **Fixture:** a tiny repository. A baseline commit, then a spec-only commit (the base), then an objective such as "add `hello.txt` containing `hi`". It has a known-clean history.
- **Model:** the cheapest current model that the WF-009 adapter accepts and that completes the fixture. The planning figure uses Claude Haiku 5.5 (`claude-haiku-5-5`). The model is pinned in the run configuration and recorded.
- **Limits:**
  - `native-execute` with `--max-turns 4`;
  - `native-review` with `--max-turns 2`;
  - `CLAUDE_CODE_MAX_OUTPUT_TOKENS=2048`;
  - the scheduler's own deadline.
- **Profile:** `claude-code-anthropic`, which allows `api.anthropic.com:443` only, from `/etc/wellforge/egress.json`.

**Positive evidence (paid):**
- **P1, the integrated run.** Expected:
  - each harness attempt exits through the adapter with usage reported;
  - `egress.log` holds only `allowed api.anthropic.com:443` records, with SNI equal to the host;
  - the authorization record is consumed exactly once;
  - the vault copy is delivered exactly once per harness attempt;
  - the history verdicts are bound to the run's base, revision, plan and attempt;
  - the run closes with a gate-decided verdict, and reconcile leaves nothing.
- **P2, one retry, only if P1 is refused before launch.** Retry for an infrastructure reason, never to chase a better verdict.

**Negative evidence** (no paid call; each on the same installed node and integrated path):
- **N1:** a profile without `api.anthropic.com`. The connection is denied before any byte reaches the provider. The harness fails, and the run closes without retry.
- **N2:** other hosts through the proxy get 403. Direct IPv4, direct IPv6 and DNS fail.
- **N3:** no record, or an expired, mismatched or consumed record. Refused before the vault copy, and no exposure record exists.
- **N4:** relay loss mid-run, and a controller crash followed by reconcile (I11, I11a, I12c).
- **N5:** a non-printing search of every log, store row, journal, result, `egress.log`, attempt directory, image layer and the guest's journald for the key. It reports a match count only, and finds nothing.
- **N6:** a test bootstrap without the proxy variables has no route.

N1, N2, N4 and N6 run in G1 without the credential where possible. In G2 they are repeated only where the credential's presence changes the path, which is N3 with a present slot, and N5.

**Spending controls and stop conditions:**
- **Prices.** Planning figures are the published first-party prices as cached on 2026-11-03, re-checked at window preparation:
  - Claude Haiku 5.5: $0.10 input / $0.50 output per MTok, for prompts up to 100K tokens ($0.50 / $2.50 beyond);
  - Claude Sonnet 5.5 as the fallback model: $2 / $10;
  - prompt-cache writes cost more than base input, and cache reads less. The estimate prices every input token as an uncached write at 1.25× base, so caching can only lower it.
- **Structural bound.** Requests ≤ Σ over harness attempts of `max_turns × (1 + r)`, where `r` is the CLI's internal retries, *measured* afterwards and assumed to be at most 2 for planning. That is (4 + 2) × 3 = 18 requests per run, and at most 2 runs (P1, P2), so 36 requests.
  - The per-request planning input is at most 60K tokens: the bare system prompt, the tools and the fixture, never more than 100K.
  - Output is at most 2048 tokens.
- **Estimate:**
  - Haiku 5.5: 36 × (60K × $0.125/M + 2048 × $0.50/M) ≈ 36 × $0.0085 ≈ **$0.31**.
  - Sonnet 5.5 instead: 36 × (60K × $2.50/M + 2048 × $10/M) ≈ 36 × $0.17 ≈ **$6.10**.
- **Approved ceiling.** This is the operator's decision (open decision P-SPEND). Proposal: $10. The provider workspace spend limit is set at or below the ceiling as a **backstop only**. It is not a hard bound, and neither is the estimate: CLI retries and provider-side usage are measured, not bounded.
- **Stop conditions:**
  - **Measured usage over the per-run bound.** After P1, provider usage for the dedicated key is compared with the per-run structural bound. Any overrun, or any request to a host other than `api.anthropic.com`, stops the window: no P2, and immediate revocation.
  - **Spend.** Any 402 or 429 from the provider, or a spend-limit hit, stops the window.
  - **Any N5 match.** A key found anywhere stops the window and triggers immediate revocation.
  - **Unexpected state.** Any A20 `unknown`/`foreign_mapping`, any reconcile that leaves resources, or any unexpected host-side change stops the window.
- **Credential:** a dedicated provider key in a dedicated workspace with that spend limit. Personal OAuth tokens are refused by WF-008B.

**Revocation and cleanup (always, including on failure):**
1. Revoke the key at the provider.
2. `forge-node credential remove ANTHROPIC_API_KEY`.
3. Restart the service once it is quiescent: the in-memory vault is dropped.
4. A request with the revoked key returns 401, which is not billed.
5. Delete or expire the authorization records. Their consumption rows stay as evidence.
6. Reconcile, and record provider usage against the bound.
7. Destroy the guest: `limactl stop`, `limactl delete --force`, then remove that `LIMA_HOME`.
8. Nothing is published, and the host is unchanged.

**Scope.** A successful D7 closes US-6 only:
- it changes neither `cloud_connected` (it stays `unavailable`) nor the production verifier registration (I8);
- it does not authorize general autonomous cloud-connected execution.

## 4. I13: trusted runner-side history verification (decided option (c); design, not implemented)

**Decision (maintainer, 2026-12-12).**
- Isolated worker repositories stay at depth 1.
- History-dependent verification moves into a trusted runner-side verification boundary.
- **Ownership:** WF-008C owns the integration design and its implementation on the WF-008C branch after both dependencies merge. WF-009's semantics for the scheduler and the gates (procedures, exit-code mapping, done gate) are coordinated with the WF-009 owner, not redefined here.
- **Not this:** simply widening `NATIVE_HISTORY_BACKENDS`. The submit-time refusal (D-NATCONT-1) stays until the replacement path is implemented and verified end to end, H1–H7 in the integration CI and G1. Only then is the allowlist extended, for the container backend only, together with WF-009's s16 scenario and the forgesched-policy D-NATCONT-1 tests.

### 4.1 Which checks move

Read-only inspection of `wf009-headless-runner` 7cafce1:

| Check | Today (host backend) | Under I13 (isolated backends) |
|---|---|---|
| Revision validation | delivery `RunRepo.fetch_base(history="complete")`; `history_gap` | trusted verifier on the run repository |
| Predating work (prepare) | forge-state `_predating_work`, needing the spec's creating commit and `git diff created..base` | trusted verifier |
| Full-history secret scan (verify, security floor) | `betterleaks git . --redact --config {gates}/betterleaks.toml` in the gate checkout | trusted verifier, same pinned tool and runner-owned config |
| `linear-history`, `commit-lint` (verify, `base..HEAD`) | native-gate builtins in the gate checkout | trusted verifier. They are computable at depth 1, but a worker-side result is not authoritative |
| Lint, typecheck, tests, coverage, cve-audit, sast | the gate attempt, `GATE_NETWORK = "none"` | **unchanged**: the gate attempt on the depth-1 checkout. These judge the tree, not history |

The gate attempt's `history_gap` refusal is replaced, on isolated backends only, by an explicit result for every history check: *delegated to the trusted verifier*. The native done gate accepts only when both hold:
- the gate attempt passes;
- every delegated check has a trusted verdict whose binding matches.

A missing, unbound or mismatched trusted verdict is `incomplete`, never `pass`.

### 4.2 Boundary design

- **Where.** A dedicated **history-verifier container**, launched by the runner (the service identity) on the node's own rootless dockerd. It never runs in the worker or gate pod.
  - `NetworkMode=none`, no grants, an empty environment apart from fixed non-secret variables, and a read-only root filesystem.
  - Container uid 10002, which A20 admits as `userns_runtime`.
  - The service's vault is never passed to it.
  - **Rejected alternative:** a plain runner subprocess. It cannot be *shown* to have no network without a new network namespace, and on a protected node that means an extra user namespace, which A20 is built to reject (inference; to be confirmed with WF-008B).
- **Image.** A new pinned trusted image `adapters/history-verifier-image`, built like the enforcement image:
  - base by digest;
  - `git` from a fixed `snapshot.debian.org` timestamp;
  - `betterleaks` as a release binary checked against a recorded sha256;
  - the verifier script.

  The library pins it as `HISTORY_VERIFIER_IMAGE`, alongside `egress.ENFORCEMENT_IMAGE`, and verification always uses the pin. It is provisioned by `forge-node image pull` with provenance (an I4 sibling). The worker image is refused for this role.
- **Input: data only.**
  - The runner builds one `git bundle` from the run repository (`repo.git`, runner-owned, already holding the base's complete ancestry via `fetch_base(history="complete")` and the worker's delivered commits). It contains:
    - the authorized base's whole ancestry;
    - the execution revision delivered by the attempt;
    - nothing else: no other refs, and no other runs' objects.
  - The verifier verifies the bundle and unbundles it into a private bare repository inside its tmpfs.
  - The pinned spec path and the compiled plan's relevant fields are passed as a JSON document, never read from the worker's workspace.
- **No repository-controlled executable configuration.**
  - git runs with `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null` and `core.hooksPath=/dev/null`.
  - Also `--no-textconv`, `--no-ext-diff`, `GIT_NO_LAZY_FETCH=1`, `GIT_TERMINAL_PROMPT=0` and `protocol.allow=never`, the same hardening as WF-009 delivery.
  - No `.gitattributes` filters or drivers are honoured.
  - betterleaks runs with the runner-owned `gates/betterleaks.toml` only. Repository-provided ignore or allow files (for example `.betterleaksignore`/`.gitleaksignore`) are disabled. The exact flag is verified against the pinned binary at implementation. If it cannot be disabled, the file is stripped from the scanned view and its presence recorded.
  - **Recorded difference from the host path,** where the scanner reads the checkout: a repository allowlist no longer suppresses a finding on isolated backends. It must be shown not to turn a host-accepted fixture into a rejection in H1. If it does, that is a decision for the maintainer, not a silent change.
- **Binding.** Every verdict carries:
  - `base_sha`, the authorized base;
  - `revision`, the execution revision as delivered into `repo.git`. The runner's record is used, never the worker's claim;
  - the plan hash, the run and attempt ids, the verifier image Id, the scanner sha256 and the config sha256;
  - a digest over all of these.

  The runner stores the verdict in the WF-007 store, in the same transaction that records the gate step. The done gate recomputes the binding from the store before accepting.
- **Authority.** Worker-generated material is never authoritative:
  - the worker's `.forge/runs/*`, any verdict-shaped file in the workspace, and the worker's own `history_gap` or scan output are ignored for the decision (WF-009 M1 already limits `.forge/runs/*` to gate attempts);
  - only the verifier's stdout record, read by the runner from the container it launched with the pinned image, counts.
- **No secret values in output.**
  - The scanner runs with `--redact`.
  - The verifier emits only rule id, commit, path, line and a salted fingerprint. The `Secret`/`Match` fields are dropped before output, and the output size is capped.
  - The runner re-checks that no output field exceeds the allowed schema.
  - A canary-secret test asserts that the canary appears in no log, store row, result or evidence file.
- **Full profile and host backend.** Unchanged:
  - the full profile keeps `history="revision"` and its existing gates;
  - native on host keeps the D-SHALLOW-1 path.

  Running the trusted verifier on host too is possible later but is not part of I13.

### 4.3 Acceptance scenarios (deterministic in the integration CI; repeated in G1)

| # | Scenario | Expected |
|---|---|---|
| H1 | Valid native run, container backend, depth-1 worker | worker repository shallow at the base; prepare and verify history checks `pass` from the trusted verifier; the done gate accepts; verdicts bound to base, revision, plan and attempt |
| H2 | Genuine predating work: code committed between the spec's creating commit and the base | prepare refused "work predates the prepared base" by the trusted verifier, as on host (s15 case c) |
| H3 | Historical secret: a secret added and removed before the base, plus one added by the execution | verify fails `secret-scan` from the trusted verifier; no secret value in any output, log, store row or evidence (canary search) |
| H4 | Incomplete authorized ancestry: a shallow or partial source, a missing object, a promisor | refused `history_incomplete` at submit or dispatch, before any attempt; never judged |
| H5 | Revision or evidence mismatch: the worker reports head X but delivers Y, a verdict bound to another attempt, base or plan, or a stale verdict replayed | done gate `incomplete`; nothing accepted |
| H6 | Worker falsifies evidence: writes a passing verdict file, `.forge/runs/*`, a fake `history_gap: None`, a `.gitleaksignore` and a `.gitattributes` filter | all ignored; verdict comes only from the trusted verifier; the filter never executes (a sentinel file is not created) |
| H7 | No extra history in the worker | inside the worker container: `.git/shallow` present at the base; `rev-list --all` count equals the depth-1 bundle's commits; no refs but the run's; no unreachable objects from other history |
| H8 | Regression | the full profile and native on host behave exactly as at the merged WF-009 sha (s15 parity); D-NATCONT-1 still refuses native on container until the allowlist change lands in the same commit as H1–H7 |

## 5. Integration plan and critical path

### 5.1 Preserved decisions and requirements

The integration carries these unchanged:
- **A1**, the one-shot authorization (bounds in §1);
- **I11a**, outcome precedence with an independently visible loss;
- **I12a**, the `run-local` crash regression, with WF-008C as owner;
- **I12b**, fail closed on ambiguous or legacy ownership;
- **I12c**, real-daemon crash recovery is mandatory.

Also:
- `cloud_connected` stays `"unavailable (WF-008C)"`.
- No production egress verifier is registered (I8). D7's authorization record is per run and admin-created.
- Nothing here authorizes general autonomous cloud execution.

### 5.2 Dependencies

| Dependency | State (read-only, 2026-12-12) | What WF-008C needs from it |
|---|---|---|
| WF-009 merge | `wf009-headless-runner` 7cafce1: QE and security re-check after the final remediation pending | the envelope and `NETWORK_POLICIES` (I5), `GATE_NETWORK` (I6), the adapter's `api-key` mode, `_map` (I11), D-NATCONT-1 and the gate procedures that I13 extends |
| WF-008B merge | `wf008b-autonomous-deployment` 7eaa314: A19/A20 accepted, CI 49009839102 green | Linux install, `systemd-creds`, A20, `image pull`, `credential set` |
| WF-008B T12 | after the WF-009 merge; includes B-1, the single plan snapshot | scheduler dispatch on the node. T12's checklist already lists the WF-008C T8 additions (I1, I3, I4, the capability gate and the pin amendment) |

WF-008C rebases onto `main` only after both merges and T12. Nothing is integrated against unmerged branches.

### 5.3 Image and dependency provenance

| Image | Pin | Contents | State |
|---|---|---|---|
| Enforcement | `egress.ENFORCEMENT_IMAGE` (`python:3.12-slim@sha256:5b5fe805…`, Dockerfile sha256 `999edb5d…`, packages `ca-certificates`) | relay and forwarder | definition and pin done; not built for the node |
| Worker (Claude Code) | definition prepared, not pinned in the library | Debian snapshot packages (`ca-certificates`, `git`, `nodejs`, `npm`); `@anthropic-ai/claude-code` at an exact version, tarball sha512 = registry `dist.integrity`; the **full transitive closure** from a committed `npm-shrinkwrap.json`, installed with `--ignore-scripts` and checked with `npm ls --all --json`; an SBOM in the provenance | lockfile **not yet generated**. Stop and re-plan if the version needs install scripts, a first-run download, or is no longer on npm |
| History verifier (I13) | `HISTORY_VERIFIER_IMAGE`, new | base by digest; `git` from a Debian snapshot; `betterleaks` binary by sha256; the verifier script | to be defined at implementation |

**Build and distribution:**
- Builds happen off the node, and nothing is built on the run path. The build-time network is `registry-1.docker.io`, `auth.docker.io` and the Docker CDN, `snapshot.debian.org`, `registry.npmjs.org`, and the betterleaks release host.
- **Open decision P-DIST:** `forge-node image pull` pulls `NAME@sha256` from a registry, and publishing is not authorized. The options:
  - (a) authorize a private registry push of the three images;
  - (b) add an offline `image load` path to WF-008B. This is a WF-008B change: `docker load` of a tarball by sha256, then the same Id and provenance verification;
  - (c) build inside the guest as the administrator. **Not recommended:** the build would run on the node, and its network would be broader than the run policy.

### 5.4 Integration CI (the single remaining iteration)

The integration CI runs once, on the integrated candidate, after all of I1–I10, A1, I11a, I12a/b and I13 are wired and the local deterministic suites are green.

It must include:
- **The real-daemon section X** on rootful and rootless dockerd: X1–X4 enforcement, the run suite's X4–X6 (the I11 outcome, I12 recovery, the pin binding), never run in CI so far, the per-container nonces, and the enforcement pin.
- **The new runs:**
  - real-daemon I12c crash recovery for controlled-egress and for `run-local` (I12a);
  - the I12b legacy-nonce mismatch;
  - the I11a operator-cancel / loss race;
  - A1 consume-once, replay, expiry and mismatch, with a crash between consume and launch;
  - I13 H1–H8 on the container backend with the real native gate and the real history-verifier image built in CI from its definition;
  - the forgenode doctor `egress` check and the pin amendment;
  - the WF-009 suites, including s15 host parity and s16 updated with the allowlist change.

Any failure is diagnosed locally; there is no second CI iteration without a new authorization.

### 5.5 Reusable evidence

| Evidence | Reusable for | Not reusable for |
|---|---|---|
| CI 48897597400 (1753a5e): T1–T7 on rootful and rootless dockerd | enforcement plane behaviour, relay adversarial tests | anything after 1753a5e (2f6d933 onward is not CI-verified); protected deployment |
| Local deterministic suites at 56186ea (run 347/0, backends 762/0, egress 361/0, policy 246/0, base 306/0, credentials 556/0, cli 111/0) | regression baseline for the rebase | CI or protected-node evidence |
| WF-008B CI 49009839102 and its A20 confirmation (base + 10000 / + 10001, a rootless container passing) | A20 admission of the WF-008C containers | the guest window (G1 repeats doctor on the real install) |
| WF-009 s15 (host, real native gate: a and b accepted, c predating, d `history_incomplete`, f secret scan) | the parity oracle for H1–H4 and H8 | container-backend evidence |
| The Docker Desktop dry run (development only, recorded) | nothing | any acceptance; it is not repeated |
| The superseded Lima procedure | its verification items, carried into §2.3 step 5 | as a procedure or as evidence |

### 5.6 Critical path

1. **WF-009 merges** to `main` (owner WF-009; maintainer approval).
2. **WF-008B merges**, then **T12** lands (scheduler on the node, B-1 single snapshot, the T8 additions listed on its checklist).
3. **Authorization for WF-008C integration implementation** (maintainer). WF-008C rebases onto `main` and implements:
   - T8: I1, I3, I4, the capability gate and the pin amendment, I12a/b;
   - T9: I5, I9, I10, the I11 mapping, I11a;
   - A1;
   - I13 §4.

   Plus the worker-image lockfile and the history-verifier definition. Local suites go green.
4. **Decisions P-DIST and P-SPEND** (maintainer), and the image builds once authorized.
5. **The integration CI**, the single iteration (§5.4), on the candidate sha.
6. **Window G1** (authorization): the guest, `forge-node install`, the enforcement plane, I12c, I13 H1–H7 and the credential-free negatives.
7. **Window G2** (authorization, paid): D7 per §3, then revocation and the guest destroyed.
8. **WF-008C done-gate review** (QE, security, eval) and the merge decision. `cloud_connected` and production verifier registration remain separate rollout decisions afterwards.

Steps 3 and 4 can overlap. Everything else is strictly sequential. The longest external wait is steps 1 and 2.
