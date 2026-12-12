# WF-008C integration readiness, Lima window and real-harness plan

Prepared 2026-12-12 from read-only inspection of:
- `origin/wf008b-autonomous-deployment` at 8b08c8c;
- `origin/wf009-headless-runner` at 6145da9.

Nothing here is authorized to run. Each window needs its own explicit go-ahead from the operator.

## 1. Integration checklist

| # | Item | Owner and state | WF-008C requirement |
|---|---|---|---|
| I1 | Protected catalogue location | WF-008B: no slot. `Layout.entries()` has no `egress.json`; `deployment.json` refuses unknown keys. | Add `state/egress.json` (service uid, 0600; the directory is already service 0700) to the protected entries. Profiles come from a bundled, reviewed source, never from the request. |
| I2 | Immutable policy identity | WF-008C: done per attempt (`policy_digest`, `binding_digest`) | The digest is recorded in the negotiation result, the relay, its labels and the evidence. Once the compiled plan exists, the snapshot is read once per attempt and bound alongside the plan snapshot (I7). |
| I3 | Deployment readiness and doctor | WF-008B: checks are `config` … `boot_recovery`. `cloud_connected` is a constant pin, `"unavailable (WF-008C)"`. | Add an `egress` doctor check: the catalogue parses, the enforcement image verifies against the library pin, and a self-test runs. The `cloud_connected` pin changes only with a separate rollout decision, not at integration. The forgenode policy pin test refuses any `egress` name: amend it deliberately, in the same change. |
| I4 | Enforcement image provisioning | WF-008B: `forge-node image pull` has its definition path fixed to the worker image | Add a selector (e.g. `--enforcement`) that pulls by digest and records provenance against `adapters/egress-image/definition.json`, plus a bundle entry. The library pin (`egress.ENFORCEMENT_IMAGE`) is authoritative. |
| I5 | Request-envelope authorization | WF-009: `NETWORK_POLICIES` has no `controlled-egress`. The envelope has exactly `backend`, `network_policy`, `effect_scope`. Identity is the peer uid; nothing is signed. | Add `controlled-egress` and `egress_profile` to the envelope. `scope_digest` and the post-submit freeze then cover them. The enforcement image comes from runner and node configuration, never the request. Refuse `controlled-egress` with the host backend at submit (an open WF-009 item). |
| I6 | Gate networking fixed to `none` | WF-009: fixed in caf250a (`GATE_NETWORK = "none"`). It is tested, including the `controlled-egress` rows. | None. Keep the test rows pinned when `controlled-egress` enters the envelope. |
| I7 | Compiled-plan single snapshot | WF-008B T12 (pending, deferred until WF-009 merges); WF-009 blocker B-1 (plan read twice) | The egress policy snapshot must not be a second read of the plan. It is taken once per attempt from the catalogue and recorded with the plan hash. WF-008C changes nothing here; it depends on T12 landing first. |
| I8 | Trusted verifier registration | Nobody: no production egress verifier exists. WF-009 registers no authz verifier; its `runner` session is attended and trusted-development only. | The autonomous cell stays unavailable. Registering a production verifier is a rollout decision. The test verifier stays in the tests (X4, `child_env`) and must never ship in forgenode or forgesched. |
| I9 | Container harness execution | WF-009: claude-code is host only. The container backend refuses `harness_config` (`login` mode); `serve` passes no container configuration. | Container plus `api-key` mode only: `ANTHROPIC_API_KEY` as an `env:` grant over bootstrap stdin, `--bare`. `serve` gets the worker and enforcement image configuration. `--plugin-dir` must exist in the image or the workspace. The fixed non-secret variables (I10) go into the bootstrap. |
| I10 | Harness non-essential traffic | WF-008C plus WF-009 adapter | Under `--egress-proxy`, the bootstrap must set fixed values `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` and `DISABLE_AUTOUPDATER=1`. They are not grants. This is a product change, made at T9. |
| I11 | Outcome of an enforcement loss | WF-009 `_map`: a cancel other than a timeout becomes `cancelled`, hard-coded as `"cancel": "operator"`, verdict `incomplete` | Map the ledger reason `egress_enforcement_lost` to its own failure class: not retried as-is, never recorded as an operator cancel. WF-008C adds a run-level test of the result (`status`, `cancel.request.reason`, cleanup complete). |
| I12 | Reconciliation after a controller crash | WF-008C | Add a run-level crash test: the controller is killed with the relay alive, and `reconcile_attempt` removes the relay, forwarder, bridge and volume. The relay's `ttl_s` stays the backstop. |

**Integration CI (the single remaining iteration):** run it only once I1–I12 are wired. It must include X1–X4, I11 and I12, and the enforcement-pin change from 2f6d933, which no CI has run yet.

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
6. **Enforcement loss.** X3: kill the relay and then the forwarder in turn; `health` names each, and nothing reaches out afterwards. Then the I11 and I12 run-level outcome once integrated.
7. **Cleanup.**
   - The suite's teardown leaves nothing behind.
   - Then:
     ```
     limactl stop $I
     limactl delete --force $I
     rm -rf "$LIMA_HOME"
     ```
   - The default `~/.lima` is unchanged, and `docker context` and Docker Desktop are untouched.
   - Evidence: the instance name, the template sha, the driver lines and the suite counts.

## 3. Real-harness acceptance plan (prepared; not authorized)

- **Where.** In the Lima instance of section 2, after it has passed, in the same window (or a second one). Never on Docker Desktop and never in CI with a real credential.
- **Worker image.** `adapters/worker-image-claude`, whose Dockerfile sha256 `6abb76b3…` is already pinned.
  - Base: `python:3.12-slim@sha256:5b5fe805…`, Debian 13.
  - Debian packages at pinned versions, recorded in `WF_PACKAGES`: `ca-certificates`, `git`, `nodejs`, `npm`.
  - Harness: `@anthropic-ai/claude-code` at an exact version, with the tarball's sha512 compared against the npm registry `dist.integrity`. Both are pinned at the window and recorded. Installed with `npm pack` and then `npm install -g --ignore-scripts`.
  - At pin time, check that the chosen version still ships on npm and runs without install scripts. If it does not, stop and re-plan (for example, the native installer with its published checksum).
  - Provenance is recorded as for the worker image. The enforcement image is built from `adapters/egress-image`.
- **Build-time network** (the builder's own network, outside the run's policy):
  - `registry-1.docker.io`, `auth.docker.io` and the Docker CDN, for the base image by digest;
  - `deb.debian.org` and `security.debian.org`;
  - `registry.npmjs.org`.
- **Container-adapter changes,** made at T9 and none authorized yet: I9 (container plus `api-key` mode, `serve` image configuration, `--plugin-dir` available in the image) and I10 (fixed non-essential-traffic variables in the bootstrap).
- **Authentication.** Claude Code's supported API-key mechanism: the `ANTHROPIC_API_KEY` environment variable with `--bare`, as the WF-009 adapter's `api-key` mode does.
  - The key is a dedicated Console key, in a dedicated workspace with a spend limit.
  - Subscription and OAuth login are not used: `login` mode needs `harness_config`, which the container backend refuses.
- **Profile.** `claude-code-anthropic`: `api.anthropic.com:443`, class `model_provider`, nothing else.
- **Credential delivery.**
  - The operator exports the key in the controller's environment. It is never typed in the conversation and never written to a file.
  - The grant `ANTHROPIC_API_KEY=env:ANTHROPIC_API_KEY` delivers it inside the bootstrap hold over stdin. The value is never in argv, the store, the journal, logs or the image.
  - It is delivered only after the egress authorization and the in-pod self-test pass.
- **Positive tests:**
  - **P1:** `claude -p "Reply with exactly WF008C-OK" --bare --model <cheapest current Haiku> --max-turns 1 --max-budget-usd 0.50 --output-format json`. Expected: exit 0, the marker in the output, and in `egress.log` only `allowed api.anthropic.com:443` with SNI equal to the host.
  - **P2:** a 2-turn session with one tool call inside `/ws`. Its artifact is collected into quarantine.
- **Negative tests** (none of these makes a paid call):
  - **N1:** a profile without `api.anthropic.com`. The harness fails to connect; `egress.log` shows `denied`; the Console shows no usage.
  - **N2:** the same image and pod. `node` fetches another host through the proxy and gets 403. Direct `1.1.1.1:443`, IPv6 and DNS fail.
  - **N3:** an autonomous node without an egress verifier. The run is refused before any credential exposure record exists.
  - **N4:** relay loss during a non-paid loop worker. The result is `cancelled` with reason `egress_enforcement_lost`; cleanup is complete and nothing is left.
  - **N5:** credential hygiene. Every log, store row, journal, result and image layer is searched for the key with a non-printing matcher; zero hits.
  - **N6:** the harness with the proxy variables removed (test bootstrap) fails: there is no route, so the variables are not the boundary.
- **Spend.**
  - At most 3 paid invocations (P1, P2, one retry). Each is capped with `--max-budget-usd 0.50`.
  - Workspace spend limit: **5 USD maximum**. Expected below 1 USD.
- **Revocation and cleanup.**
  - Right after P2, or on any failure, the operator deletes the key in the Console and unsets the variable.
  - A request with the revoked key must return 401 (not billed).
  - Remove the run resources through the suite. Then delete the Lima instance and `LIMA_HOME` as in section 2.
  - Record the Console usage for the workspace.
  - The built images are discarded with the instance; nothing is published.
- **Scope.** A successful acceptance run closes WF-008C's US-6 only. It does not change `cloud_connected` or enable autonomous cloud-connected execution.
