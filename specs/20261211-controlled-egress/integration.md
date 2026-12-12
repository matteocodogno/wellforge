# WF-008C integration readiness, Lima window and real-harness plan

Prepared 2026-12-12 from read-only inspection of:
- `origin/wf008b-autonomous-deployment` at 8b08c8c;
- `origin/wf009-headless-runner` at 6145da9.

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
| I12 | Reconciliation after a controller crash | **Done, deterministically** (a shared-nonce defect was fixed; run X5). | A real-daemon crash recovery runs in the integration CI or the Lima window. The relay's `ttl_s` stays the backstop. |

**Requirements recorded at the accepted checkpoint `6323277` (maintainer, 2026-12-12):**

| # | Requirement | State |
|---|---|---|
| I11a | **Outcome precedence.** The first (operator) cancel request is preserved. But if enforcement is lost while execution is still active or termination is uncertain, the loss stays **independently visible in durable evidence** and is never hidden behind a successful cancel result. Today, with an operator cancel first, `_wait` returns before any health check, so a later loss is not recorded (run X4(e) only shows the operator request is kept). | Open: integration. Record the loss next to (not instead of) the first request, e.g. a health observation in the cancel ledger's progress, and set `ok: false` when it happens before termination is verified. Cover the operator-cancel / enforcement-loss race in integration verification. |
| I12a | **Cross-feature regression.** The shared-nonce defect also affects WF-008A `run-local` pods (sandbox and worker). The WF-008B and WF-009 sessions were notified on 2026-12-12 (code, mechanism, correction 511a6ab). WF-008C owns the correction unless decided otherwise. | Open: add a dedicated `run-local` crash-recovery regression (a real controller killed after launch; reconcile converges; nothing left). |
| I12b | **Fail closed on ambiguous or legacy ownership.** Resources created before the fix (several containers on one nonce) must still resolve to `ownership_mismatch` and block, never be adopted. `quiesce.adopt` is unchanged. | Keep a regression that seeds two containers on one nonce and expects `mismatch` and blocking. |
| I12c | **Real-daemon crash recovery** is mandatory before WF-008C is done. | Open: the integration CI and/or the Lima window. |
| A1 | **One-shot acceptance authorization** (accepted in principle). | Open: implement at integration, within these bounds. |
| I13 | **Git history given to an isolated worker under the native profile** (raised by WF-009, D-SHALLOW-1, a10d5fb). The native profile needs the base's whole ancestry, for prepare's predating check and verify's full-history secret scan. The container backend gets WF-008A's depth-1 bundle, so native + container (and so native + controlled-egress) is refused today as `history_incomplete`. | **Open: a maintainer decision; nothing changed.** Options: (a) refuse native + container at submit; (b) widen the worker's source bundle to the complete ancestry under an explicit authorization contract; (c) keep the worker at depth 1 and run the history-dependent checks runner-side on `repo.git`, outside the worker. **WF-008C recommends (c).** Under controlled-egress, anything a worker holds can be sent to an allowed host (accepted residual D6), so widening its history widens what could be exfiltrated. WF-009 also records that a worker-side `history_gap` cannot defend against a hostile worker, so the boundary is already runner-side. (a) is the fallback until (c) exists. **Update (2026-12-12):** WF-009 implemented the fallback (a) as D-NATCONT-1 (wf009-headless-runner 7cafce1, not merged). Submit refuses `native` on any backend but host (`verification_unavailable` / `native_history_unavailable`, allowlist `NATIVE_HISTORY_BACKENDS = ("host",)`, before any row, fetch or credential lookup). Worker history is not widened. Adopting (c) later means widening that allowlist, plus updating WF-009's s16 scenario and its forgesched-policy D-NATCONT-1 tests. Owner to be decided (WF-009 owns the gates, WF-008A/C the bundle). |
| I14 | **Topology change (WF-008B A19/A20, accepted 2026-12-12).** Linux is the only autonomous target. Native macOS autonomous deployment is deferred, and every autonomous entry point refuses off Linux. On Linux, A20 checks the kernel credentials of the node, the user manager, rootlesskit, dockerd, containerd and the userns processes before `ready`. | **Open: a maintainer decision on where WF-008C's runtime acceptance runs.** §2 assumed the macOS-plus-Lima reference template, which is no longer the protected target. D7 must run against a `forge-node install`ed **Linux** node, not a fixture: for example a disposable Linux VM on this Mac with `forge-node install` inside it, or a dedicated Linux host. §2 and §3 are re-planned once this is decided. What WF-008C needs from the Linux node: no new unit, process, namespace hook or relaxation of A20. The relay, forwarder and sandbox are ordinary containers of the rootless dockerd, at container uids 10001 and 10002, which must fall inside the bounded subordinate range. **WF-008B confirmed (2026-12-12):** A20 admits both as `userns_runtime`. The map is `0 -> service uid`, `1 -> subid base`, so they appear on the host as base + 10000 and base + 10001, inside the 65536 ids install allocates. It checked this read-only with synthetic records; a running container also passed in rootless CI. Two things must not happen: a container outside the account's user-manager cgroup, or a nested or extra user namespace mapping outside the range. Both fail closed (`unknown` / `foreign_mapping`). WF-008B has recorded the T8 additions on its T12 checklist. Egress goes through rootlesskit's existing network driver; host loopback must stay disabled (the `dockerd-rootless.sh` default), and the relay refuses non-global addresses anyway. The run-owned tmpfs socket volume already passed on rootless dockerd in CI. T8 adds `controlled-egress` to the capability gate, with the catalogue (I1), the enforcement image (I4), the doctor check (I3) and the pin amendment, explicitly. |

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

**Integration CI (the single remaining iteration):**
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

## 2. Lima verification procedure (prepared; do not start)

Preconditions, each to be confirmed just before the window opens:
1. The WF-008B provisioning window is closed.
2. The reference template `config/node/lima/wellforge-node.yaml` is final on the WF-008B branch.
3. Host resources and restart conditions have been checked again.
4. No privileged operation is running.
5. The operator has authorized this window explicitly.

**Isolation:**
- Own `LIMA_HOME=$HOME/wellforge-development/wf008c.lnx7lJ/lima` and instance `wf008c-v-<8 hex>`, under the operator's own user.
- WF-008B's instance runs as the service uid under its own `lima_home`. It is never listed, started or stopped.
- No `sudo`, no socket_vmnet, the default vz NAT.
- No change to the host firewall, routing, DNS or Tailscale.

**Budget:**
- The reference template's 4 vCPU, 6 GiB and 20 GiB disk. The host has 24 CPUs, 64 GiB and about 326 GiB free (2026-12-12).
- Wall time at most 2 hours. Downloads: Ubuntu 24.04 by digest, Docker 29.10.2 packages and the base image.

**Template:**
- `git show origin/wf008b-autonomous-deployment:wellforge-plugin/config/node/lima/wellforge-node.yaml`, byte for byte.
- Its sha256 is recorded in the evidence. If anything must change, it is listed in the evidence too.

**Commands:**
```
export LIMA_HOME=$HOME/wellforge-development/wf008c.lnx7lJ/lima; I=wf008c-v-$(openssl rand -hex 4)
limactl create --name=$I --tty=false $LIMA_HOME/../wellforge-node.yaml && limactl start --tty=false $I
git -C repo archive --format=tar <sha> | limactl shell $I -- sh -c 'mkdir -p ~/wf && tar -x -C ~/wf'
limactl shell $I -- sh -c 'docker info --format "{{.SecurityOptions}} {{.Driver}}"; \
  cat /proc/$(pgrep -f "rootlesskit")/cmdline | tr "\0" " "; ip -br addr; ip -6 route; cat /etc/resolv.conf'
limactl shell $I -- sh -c 'cd ~/wf && WF_REQUIRE_DOCKER=1 WF_REQUIRE_STORE=1 <python> wellforge-plugin/scripts/tests/forgeworker-docker.test.py'
```

**Python:** the guest needs a Python with SQLite 3.51.3 or later, the same as CI. It is copied in by digest, not installed system-wide.

**Verification and evidence:**
1. **Actual network driver.** rootlesskit `--net` (slirp4netns, pasta or vpnkit), `--port-driver`, `--disable-host-loopback`, the MTU and the slirp/pasta command line. Recorded as observed, never assumed.
2. **Host loopback.** From the worker pod and from the relay:
   - `10.0.2.2` (the slirp host loopback), `host.lima.internal` / `192.168.5.2` and the guest's own `127.0.0.1` daemon ports must fail;
   - the relay must refuse them as non-global, even if a test profile names one.
3. **IPv4 and IPv6.**
   - The relay bridge has no IPv6. The pod has only `lo`.
   - Direct IPv6 targets are unreachable, and AAAA-only or mapped answers are refused.
   - Record whether the guest has a global IPv6 route at all.
4. **Positive connectivity.** The X1 and X2 positive TLS check to the profile host is `ok` through the proxy.
5. **Bypass prevention.**
   - Direct IPv4 and IPv6, DNS and UDP fail.
   - Wrong host, IP literal, port and method fail, as does an SNI mismatch.
   - The gateway and metadata addresses fail.
6. **Enforcement loss (I11).**
   - X3: kill the relay, then the forwarder, in turn. `health` names each, and nothing reaches out afterwards.
   - The same through a real controller:
     - a loss mid-run, and a loss in the exit slice, end `cancelled`, `ok: false`, `egress_enforcement_lost`;
     - the cancel ledger names the loss;
     - cleanup is complete and there is no second attempt.
7. **Crash recovery (I12).**
   - Kill the controller with SIGKILL after launch. The relay, forwarder, sandbox and worker keep running: nothing is
     assumed dead.
   - Every plane obligation is `held`. A second claim is refused.
   - Grow the catalogue: the running relay keeps its bound hosts.
   - `forge-worker reconcile` completes, creates nothing, and leaves no `wf-egr`/`wf-fwd`/`wf-sbx`/`wf-egv` or bridge.
   - This scenario needs a section-X addition to the real-daemon suite, written at integration and run here and in
     the integration CI.
8. **Cleanup.**
   - The suite's teardown leaves nothing behind.
   - Then:
     ```
     limactl stop $I
     limactl delete --force $I
     rm -rf "$LIMA_HOME"
     ```
   - The default `~/.lima` is unchanged, and `docker context` and Docker Desktop are untouched.
   - Evidence: the instance name, the template sha, the driver lines and the suite counts.

**What this evidence is, and is not.** It is disposable, operator-owned evidence for the enforcement plane on the
reference Lima and rootless-Docker topology, run as the operator's user with its own `LIMA_HOME`. It is **not**
verification of the protected WF-008B service deployment:
- not of the service account, the root bootstrap or the keychain credential vault;
- not of the protected configuration, launchd, or the service's Lima home.

Those are verified only by the integrated acceptance (§3) on the provisioned node.

## 3. Real-harness acceptance plan (revised 2026-12-12; prepared, not authorized)

**What satisfies D7.** Only the **integrated protected path** on the provisioned WF-008B node, after T8 and T9:
- WF-008B's credential provisioning;
- non-interactive resolution by the service;
- the operator authorization (§1 proposal);
- delivery over the bootstrap's stdin;
- controlled egress;
- an actual model execution;
- cleanup.

A manually exported controller API key in the disposable Lima instance is at most a **development smoke test**. It
needs its own explicit authorization and does not satisfy D7.

- **Credential provisioning and delivery** (WF-008B, `docs/NODE-DEPLOYMENT.md` on its branch):
  1. The administrator runs `forge-node credential set ANTHROPIC_API_KEY` as root, with the value on stdin (never argv
     or the conversation). It is stored in the System keychain (service `dev.wellforge.node`) or `systemd-creds`.
  2. The root bootstrap reads the declared slot once at service start into the in-memory vault, then drops privileges.
  3. Each authorized run gets a fresh copy, which the WF-008A bootstrap delivers on stdin inside the hold, only after
     negotiation, the egress authorization and the in-pod self-test.
  4. The key is a dedicated provider key in a dedicated workspace. Personal OAuth tokens are refused by WF-008B.
- **Authentication.** Claude Code's API-key mode: `ANTHROPIC_API_KEY` with `--bare`, as the WF-009 adapter's `api-key`
  mode does.
- **Profile.** `claude-code-anthropic`, which allows `api.anthropic.com:443` only. It lives in the administrator-managed
  catalogue (I1).
- **Image pinning, before anything runs:**
  - **Base:** `python:3.12-slim@sha256:5b5fe805…` (Debian 13). The Debian packages `ca-certificates`, `git`, `nodejs`
    and `npm` are pinned to exact versions from a fixed `snapshot.debian.org` timestamp.
  - **Harness:** `@anthropic-ai/claude-code` at an exact version, with the tarball sha512 checked against the registry's
    `dist.integrity`.
  - **Transitive closure:** today's `npm install -g ./tarball` would resolve dependencies, including optional platform
    packages, from the registry without pins. This **image-definition change is required at T10 preparation and is not
    made yet.** The change:
    - generate a lockfile in an isolated build (`npm-shrinkwrap.json`, every package with its version and `integrity`);
    - review it, and commit it next to the Dockerfile;
    - install only from it, with `--ignore-scripts`;
    - check the installed tree against it (`npm ls --all --json`), and record the closure (an SBOM) in the provenance
      evidence.
  - **Stop conditions:** stop and re-plan if the pinned version needs install scripts or a network download at first
    run, or is no longer distributed on npm.
  - **Provenance:** both images are provisioned by `forge-node image pull`, by digest, with provenance records (I4). The
    enforcement image is verified against the library pin.
- **Build-time network** (the builder's own network, outside any run policy): `registry-1.docker.io`, `auth.docker.io`
  and the Docker CDN; `snapshot.debian.org`; `registry.npmjs.org`. Images are built off the node, or by WF-008B
  provisioning, and pulled by digest. Nothing is built on the run path.
- **Container-adapter changes (T9):**
  - I9: container execution in `api-key` mode, `serve` image configuration, and `--plugin-dir` present in the image.
  - I10: fixed `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` and `DISABLE_AUTOUPDATER=1` in the bootstrap under
    `--egress-proxy`.
  - I11: scheduler mapping.
- **Positive tests** (paid):
  - **P1:** `claude -p "Reply with exactly WF008C-OK" --bare --model <cheapest current model> --max-turns 1
    --output-format json`, with `CLAUDE_CODE_MAX_OUTPUT_TOKENS` set low. Expected:
    - exit 0 and the marker in the output;
    - `egress.log` holds only `allowed api.anthropic.com:443` records, with SNI equal to the host.
  - **P2:** one tool call inside `/ws`, `--max-turns 2`. The artifact is collected into quarantine.
- **Negative tests** (none paid, all on the same integrated path):
  - **N1:** a profile without `api.anthropic.com`. The connection is denied before any request reaches the provider.
  - **N2:** other hosts through the proxy get 403. Direct IPv4, direct IPv6 and DNS fail.
  - **N3:** no operator authorization record (or an expired, mismatched or consumed one). The run is refused before
    the vault copy is delivered, and no exposure record exists.
  - **N4:** relay loss mid-run, and a controller crash followed by reconcile (I11, I12).
  - **N5:** a non-printing search of every log, store row, journal, result, egress log and image layer for the key
    finds nothing.
  - **N6:** the harness without the proxy variables (a test bootstrap) has no route.
- **Budget, with no estimate treated as a cap:**
  - **The bound comes from structure.** Requests ≤ Σ over invocations of `max_turns × (1 + retries)`, where retries
    are measured. Each request costs at most `input_max × input price + CLAUDE_CODE_MAX_OUTPUT_TOKENS × output price`,
    from the pinned model's published prices.
  - **Turns include extra requests.** Tool execution and multi-turn sessions are inside `max_turns`. Retries and any
    background requests are measured through the provider's per-key usage, not assumed.
  - **Ceiling.** The resulting ceiling is a planning figure, not a guaranteed hard bound: retries and provider-side
    usage are measured, not bounded. The maximum the operator approves is a separate decision. The workspace spend
    limit is a **backstop only**.
  - **Overrun rule.** After P1, usage is compared with the bound. Any overrun stops the window.
  - **Count:** at most 3 paid invocations (P1, P2, one retry).
- **Revocation and cleanup:**
  - Right after the window, or on any failure, the administrator revokes the key at the provider and runs
    `forge-node credential remove ANTHROPIC_API_KEY`.
  - Restart the service once it is quiescent, so the in-memory vault is dropped.
  - A request with the revoked key must return 401, which is not billed.
  - Delete the authorization records. Reconcile and clean the attempt resources, and record the provider usage.
  - Nothing is published.
- **Scope.** A successful run closes US-6 only. It changes neither `cloud_connected` nor the availability of
  autonomous cloud-connected execution.
