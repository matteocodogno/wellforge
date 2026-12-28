# WF-008C window G1: runbook (protected Linux guest, synthetic acceptance)

The ordered procedure for window G1 of `integration.md` §2.3: the installed protected node, enforcement, crash recovery,
I13 and the synthetic credential (AC-6.2). It is prepared, not authorized. G1 needs the operator's explicit go-ahead,
and every precondition of §2.2 confirmed immediately before. G2 (D7, §2.4) is a separate window and is not covered here.

Files next to this runbook (and the CI job `forgenode-installed-acceptance`, which runs the same guest driver):

| File | Runs on | What it does |
|---|---|---|
| `lima-g1.yaml` | host | the guest template, sha256 `ce72c2f71320a5e66353b9947716e2c1c363ce0adcdef579ef1cd40018ede7fb`, validated with `limactl template validate` (limactl 2.3.0) |
| `g1-host.sh` | macOS host | preflight, stage, create, push, one guest phase, the operator step, collect, destroy; enforces the 3-hour clock |
| `g1-guest.sh` | guest, as root | one subcommand per phase; prints `G1-EVIDENCE <scenario> <result> <detail>` |
| `../../../scripts/tests/wf008c-g1-node.py` | guest, as root | read-only observations: network driver (5.1), an independent A20 `/proc` reader, the leak search (K7, counts only) |
| `../../../scripts/tests/wf008c-node-run.py` | guest | from the installed release only: the request digest the gateway stores (`digest`), the run's durable state read-only as the service identity (`facts`), and the scenario verdicts (`judge`) |

Results are `PASS`, `FAIL`, `BLOCKED` (cannot be driven at this sha; the gap is named), `OBSERVED` (recorded, judged by
the reviewer), `NOT-RUN` and `INFO`. Every phase fails closed: its first failed check ends it with a non-zero status, and
the host driver stops there. A completed phase is skipped on a re-run. A phase interrupted half-way refuses where a re-run
would be unsafe (for example `install`: destroy the guest instead).

## 0. Readiness at this sha: read before asking for the window

The three gaps found when this runbook was first prepared, and where they stand:

- **G-A (product): resolved by WF-008C track A.** The installed service wires the scheduler from root-owned state
  (`forgenode/wiring.py`): container, images, controlled egress, the credential vault, the A1 record reader and the
  node's execution adapters (`forge-node adapters set`). Each missing piece refuses only its own capability, with its
  fix in the status file, the service log and doctor. The synthetic acceptance adapter (no model, no provider) is
  offered only on a node installed with `--acceptance-profile synthetic`, which phase `install` now passes.
- **G-B (test coverage): unchanged.** The controlled-egress crash and loss cases beyond X1–X4 are fake-daemon suites,
  run in phase `supplementary` and labelled as not installed-node evidence. Phases `restart` and `enforcement` now
  drive a service restart and a relay kill on the installed node itself.
- **G-C (product): resolved by WF-008C track C.** The bundle ships `forge-state.py`, the compiled plans, the gate-runtime
  closure and PyYAML's pure-Python part.

The run phases (track D) replace `gapprobe`: an authorized synthetic run through the installed gateway, then a restart,
an operator cancel, a relay kill, a worker tamper probe, each wiring piece removed and restored, and the credential
revoked with the service up. Before any window or CI run they are guarded by `forgenode-installed-acceptance.test.py`
(check-all): it stages and installs the real bundle and drives the installed service up to its first dispatch, without
Docker. The same driver runs, without the window clock, in the CI job `forgenode-installed-acceptance` on a
GitHub-hosted arm64 runner (phase `ci-stage` stages the bundle there; `loopback`, `suites` and `supplementary` are
guest-only).

Also recorded:
- **K8 now matches the product.** Since track A, a removed credential no longer stops the node: after `credential
  remove` and a restart the service is ready, `capability:credentials` is refused `credential_unavailable` with its
  action, a new authorized attempt is refused `credential_unavailable`, and a credential-free run is still accepted.
  Phase `revoke` asserts exactly that, then restores a fresh synthetic value.
- **Known finding, recorded not fixed: an operator cancel also stops the relay.** A worker that ignores TERM can then
  end a plain cancel as `egress_enforcement_lost`. That is fail-closed but ambiguous. Phase `cancel` passes on
  `cancelled`, reports `egress_enforcement_lost` as `OBSERVED` with this finding, and fails on anything that succeeds.
- **The window clock no longer fits every phase.** The run phases add about 90 minutes. With `suites` and
  `supplementary` the post phases take about 3 h 05 min, over the 3 h bound, and the host driver's 70-minute limit
  for the operator step was computed for the old 95 minutes. The clock is a guard and is not changed here. Before the
  window the operator chooses one of two options. The first is to skip `suites` and `supplementary`, which run in CI
  (`forgeworker-docker-rootless`, `forgesched-scenarios`), and run `g1-host.sh guest <phase>` for the rest. The second
  is to authorize a longer bound in writing.
- **Staging deviation risk.** §2.3 stages the bundle on the host. `g1-host.sh stage` does that with
  `--platform linux --arch arm64`, from a clean clone at the pinned sha, with the host's `/usr/bin/python3`, which
  passes the first stage. The guest's B1 checks (inventory equal to `SHA256SUMS`, `sha256sum -c`, digest) catch any
  difference, and the install refuses it.

## 1. Preconditions (confirm immediately before; §2.2)

1. WF-009 and WF-008B are merged. The integrated candidate's integration CI is green on the exact sha, named `G1_SHA`
   (the full 40 hex).
2. The three private GHCR packages hold the §7.10 publication. Their pins are committed at `G1_SHA`, and
   `python3 -I scripts/tests/wf008c-pinned-images.py` prints exactly three lines.
3. The host has 4 vCPU, 8 GiB and 40 GiB free for the guest. No other session's VM window or privileged operation is
   running.
4. The operator has authorized G1 explicitly. The text goes in `G1_AUTHORIZED_BY` and is recorded in `deployment.json`.
5. The operator will be present for the token step within 45 minutes of `create` (70 for G2) (§3).

## 2. Window clock and the pause

- The bound runs from `create` to `destroy`: 8 hours for the round-13 G1 window (operator decisions 2026-12-20), 3 hours for G2. A watchdog started by `pre` runs `wrapup`, `collect` and `destroy` at the end of every window. `g1-host.sh` stores the start and refuses a new phase once less
  than 20 minutes remain, the reserve kept for `collect` and `destroy`.
- `stage` and `preflight` run before `create`, so they are not on the clock.
- **The pause.** Everything before the operator step is unattended and takes about 20 minutes. The guest then waits
  at a safe point: the runtime is up, the control plane is not loaded, no image has been pulled and no token has been
  requested. Nothing needs to be stopped while it waits.
- **The cleanest arrangement.** Start `pre` only when the operator can be at the keyboard within the next hour. The
  host driver refuses the operator step later than 45 minutes after `create` (70 for G2), because the post phases
  (about 7 hours since round 13) would no longer fit. Then `destroy` and run `pre` again later. Redoing the pre phases costs about 20
  minutes, which is cleaner than stopping and restarting a half-provisioned VM.

| Phase | Who | Expected wall time |
|---|---|---|
| `preflight`, `stage` (before the clock) | autonomous | 5 min (one ~27 MB interpreter download) |
| `create` (boot, cloud-init) | autonomous | 4 min |
| `push` | autonomous | 1 min |
| `prereq` (apt, pinned Docker) | autonomous | 5 min |
| `install`, `k1`, `catalogue`, `predoctor` | autonomous | 8 min |
| **`operator` (`images`)** | **operator** | 5–10 min (three pulls by digest) |
| `register` | autonomous | 3 min |
| `loopback` | autonomous | 2 min |
| `suites` (X1–X4, G1–G3, H1/H7 on the node's daemon) | autonomous | 40 min |
| `supplementary` (Docker-free suites) | not run since round 13 (QE2 §5: no mandatory coverage lost; integration CI runs them) | — |
| `a1` | autonomous | 2 min |
| `run` (one authorized synthetic native run) | autonomous | 15 min |
| `restart`, `cancel`, `enforcement`, `tamper` (held turns of 120 s) | autonomous | 40 min |
| `wiring` (five pieces, two restarts each) | autonomous | 15 min |
| `k7` (leak search over state, image layers, journald, /proc) | autonomous | 10 min |
| `reboot` (§7.64.3: a real guest reboot driven from the host, the new boot judged, an authorized run, K7 again) | autonomous | 15 min |
| round 13: `k3`, `k3dual`, `k4n`, `k5d`, `h2`–`h7i`, `h5r`, `k6`, `k8x` | autonomous | about 2 h 30 min |
| round 13: `fwdkill`, `exitslice`, `cancelloss`, `net`, `nonglobal`, `crash`, `crashrl`, `n1s`, `n1c`, `evidence` | autonomous | about 1 h 10 min |
| round 22: `resolver` (before `net`), `guard` (after `net`: restarts, loss, tamper, stale) | autonomous | about 15 min |
| `final`, `revoke`, `summary` | autonomous | 20 min |
| `collect`, `destroy` | autonomous | 5 min |
| **Total on the clock** | | **about 7 h** with `suites`, without `supplementary` (round 13; bound 8 h, operator decision 2026-12-20). Before round 13: about 3 h 15 min |

## 3. The single operator step: a read-only registry token

The guest pulls the three private images itself, by digest, with `forge-node image pull --registry-auth-stdin`
(§7.7). This is the only step that needs a person.

**Before (GitHub, in the operator's browser):**
1. Settings, Developer settings, Personal access tokens, **Tokens (classic)**, Generate new token (classic). A
   fine-grained token cannot read packages.
2. Note: `wf008c-g1 read packages <date>`. Expiration: the shortest the page offers, a custom date of tomorrow.
3. Scopes: tick **only `read:packages`**. No `repo`, no `write:packages`, nothing else.
4. Generate, and keep the page open. The token goes nowhere but the guest prompt: not chat, not a file, not the host
   shell, not the repository.

**During (host terminal, interactive):**
```sh
G1_SHA=<sha> specs/20261211-controlled-egress/g1/g1-host.sh operator
```
The guest prints the banner and asks for the GitHub username, then for the token without echo. The product's CLI
refuses a terminal on stdin by design, so the guest driver reads the token itself (`read -s`). It pipes the two lines
to the three `image pull --kind worker|enforcement|history-verifier --registry-auth-stdin <pinned ref>` calls, run as the
service identity. The token is never exported, never in argv and never written. Right after the pulls, while the token
is still in the driver's memory, the driver counts occurrences of it in the node's state, configuration, journald,
every live process's argv and environment, `/root`, `/home` and the temp directories. It expects 0 everywhere, then
drops the token.

**After:** delete the token on GitHub as soon as the guest prints `REVOKE the token now`. Clear the clipboard. Record
the revocation time in the window notes. A re-run of `operator` after a successful pull asks for nothing: the images
are already provisioned.

### 3.1 The registry token in the integration CI job (separate from the product's guarantees)

The CI job `forgenode-installed-acceptance` pulls with the job's own `GITHUB_TOKEN` (packages:read). That is not the
operator procedure above, and it is not a product credential path. What the product guarantees is unchanged: the token
reaches `forge-node image pull` only on stdin, no registry configuration is stored, and the driver's leak search over
files, journald and every live process's argv and environment must find nothing.

GitHub Actions can hand a secret to a step only through that step's environment. CI run 49280151093 found the token raw
in two live processes during the search: the step's shell and the `sudo` of a `printf | sudo` pipeline (sudo keeps the
environment it started with). The step now `exec`s `env -u TOKEN -u ACTOR` into sudo, with the token on stdin through a
process substitution. The remaining CI-only exposure is transient and precedes every product process: the step's shell,
`env`, and that `printf`, for milliseconds. Actions masks the value in logs. The leak search is unchanged and still
covers every live process.

## 4. Procedure

All host commands run from the worktree root with `G1_SHA` set.

### 4.1 Before the operator step (unattended)

| # | Command | Expected observation | Evidence |
|---|---|---|---|
| H0 | `g1-host.sh preflight` | limactl ≥ 2.0; the template sha256 equals the recorded one and validates; no instance in the dedicated `LIMA_HOME`; host resources | `g1-state/host-before.txt`: digests of the default `~/.lima` listing, the Docker client configuration and contexts, and the paused install's directory metadata |
| H1 | `g1-host.sh stage` | clean clone at `G1_SHA`; first stage passes; `forge-node stage --platform linux --arch arm64` | bundle digest, `src.tar` and `bundle.tar` sha256 |
| 1 | `g1-host.sh pre` (runs `create`, `push`, then the guest phases below) | instance `wfg1-<8 hex>` under `$HOME/wellforge-development/wf008c.lnx7lJ/guest/lima`; tars arrive with the host's sha256 | the instance name, the sha and the digest in `g1-state/` |
| 2 | `prereq` | Docker key fingerprint `9DC858229FC7DD38854AE2D88D81803C0EBFCD88`; `docker-ce`/`-cli`/`-rootless-extras 5:29.10.2`, `containerd.io 2.4.3`, held; no rootful daemon, no `docker0`; `delegate.conf`; the userns sysctl; `/opt` 0755 root | `prereq PASS` lines with every package version |
| 3 | `install` | the operator runs `check` and `plan` (`--slot WF008C_SYNTHETIC:test:wf008c-g1`); root runs every printed provisioning line (B1 checks), then the printed `install` line in a transient scope; the node's rootless dockerd answers | `install PASS`: release id, service uid/gid, subordinate range, daemon version, socket mode |
| 6a K1 | `k1` | value `wf008c-synthetic-<base64url of 32 CSPRNG bytes>`, set on stdin; `credential status` = `present`; `.cred` root-only; the `systemd-creds` round-trip digest equals the expected one; ciphertext hits 0 | `K1 PASS` ×3 (expected-digest prefix only; the digest itself is root 0600 in `evidence/k-expected.sha256`) |
| 4 (I1) | `catalogue` | `catalogue set` of profile `claude-code-anthropic` → `api.anthropic.com`; `/etc/wellforge/egress.json` root 0644 | `I1 PASS` with the policy digest |
| 3/5.1 | `predoctor` | `verify` clean; doctor before the images (not ready is expected: no registered runtime, egress image not provisioned); rootlesskit `--net`, `--port-driver`, `--disable-host-loopback`, `--mtu`, and the slirp4netns/pasta argv | `3 OBSERVED` per doctor check; `5.1 OBSERVED`, `5.1 PASS host loopback disabled` |

The guest now waits at a safe point (§2).

### 4.2 The operator step

| # | Command | Expected observation | Evidence |
|---|---|---|---|
| 4 | `g1-host.sh operator` (phase `images`) | three pulls by `repository@platform-manifest-digest`, each Id equal to the pin, provenance recorded by the product; no Docker client configuration created; registry-token hits 0 everywhere | `4 PASS` ×3, `K7 PASS registry-token …` lines, `4 PASS no Docker client configuration` |

### 4.3 After the operator step (unattended): `g1-host.sh post`

| # | Phase | Command and expected observation | Evidence | Where it runs |
|---|---|---|---|---|
| 4 | `register` | `register-runtime --canary-image <worker Id>`; `status.json` phase `ready`; `credentials` names `WF008C_SYNTHETIC` (K1: loaded at start, no prompt); doctor `ok`, with `runtime_identity` ok (A20) and `egress` ok (I3); `verify` clean; the independent `/proc` reader passes | `4 PASS`, `K1 PASS`, `3 PASS doctor …`, `A20 PASS` | installed node |
| 7.7 harness | `harness` | `forge-node image derive-harness --harness claude-code` as root: the official pinned Claude Code binary downloaded and checked (OpenPGP signature by the pinned signer, manifest and binary digests) outside any container, built by the service identity on the exact published worker (base = the pinned worker config Id, exactly one added layer), then WF-008A-verified; the derived image's inspect Id equals its build Id (config-digest identity on the classic image store); no repository digest and no tag (never pushed, tagged or exported); `verify` clean | `harness PASS` | installed node |
| 5.2, 5.3 | `loopback` | every guest TCP listener reachable on 127.0.0.1 answers from the guest (control) and is **unreachable** from a container of the node's daemon through `10.0.2.2`; the outbound control connects; bridge IPv6 and the guest's global IPv6 default route recorded | `5.2 PASS`, `5.3 OBSERVED` | installed node's daemon |
| 5.2–5.6 | `suites`: `forgeworker-docker` `WF_ONLY=X`, `WF_DOCKER_EGRESS_IMAGE=published` | X1 self-test: positive TLS to `api.anthropic.com` (unauthenticated), host/IP/port/method refused, SNI mismatch refused, only `lo` in the pod, no UDP route. X2: direct IPv4/IPv6/DNS/metadata/`10.0.2.2`/`192.168.5.2`/`172.17.0.1` all fail, the relay log has closed keys only. X3: relay killed, `health` names `relay`, no later success. X4: no verifier → `egress_not_authorized`; with the test verifier, end to end | `5.4-5.6 PASS x-egress: exit 0; N passed, 0 failed` | node's daemon and pinned enforcement image, fixture controllers (not the installed service) |
| 5.7 (generic) | `suites`: `forgeworker-docker` `WF_ONLY=G` | G1 lost kill keeps the worker held; G2 controller death at named points (SIGKILL after launch), reconcile converges, foreign look-alikes untouched; G3 disk monitor | `5.7-generic PASS g-crash …` | same |
| 6 (H1, H7) | `suites`: `forgesched-nativecontainer-docker` | H1: the shipped delegated gates in the pinned worker image (network `none`, uid 10001, no bind), the verifier in the pinned verifier image, bound verdicts, done gate accepts. H7: `.git/shallow` is the input, `rev-list --all` = 1, no other ref, nothing unreachable | `6-H1-H7 PASS h1-h7 …` | same (the real supervisor and scheduler, not the installed service) |
| supp. (not run since round 13) | `supplementary` | Docker-free suites on the guest kernel with the node's interpreter: `forgesched-nativecontainer` (H2, H5, H6, H8, RG), `forgesched-historyverify` (H2–H6; the betterleaks halves skip without the scanner), `forgeworker-i15`, `forgerun-a1`, `forgeworker-a1`, `forgeworker-run` (X5, X5b, I12b on the fake daemon), `forgenode-egress` | `supplementary PASS <suite> …` | not installed-node evidence |
| 6a K2, K5 | `a1` | `authorize-attempt` writes one record: root 0644, `sha256(file)` = record digest, the installed profile's policy digest, both image Ids, grant `WF008C_SYNTHETIC=WF008C_SYNTHETIC`, 15 min expiry. Refused with nothing written: an undeclared slot, a foreign policy digest, a lifetime over 24 h, an unknown procedure, a non-root caller. `verify` stays clean | `K2 PASS` ×2, `K5 PASS` ×5 | installed node |
| G-A, 6, 6a K2–K6 | `run` | a target repository owned by the service identity; the request's digest computed from the installed release (`wf008c-node-run.py digest`); the administrator's A1 records for the execute and review attempts; `submit` through `/run/wellforge/sched.sock` as the operator with the installed client, naming `synthetic-acceptance`, native, container, controlled egress to profile `wf008c-synthetic` (`example.com`, class project; never `example.org`, the fixed denied host of WF-008A's egress self-check). From the run's durable state (`wf008c-node-run.py facts`, then `judge accepted`): closed accepted; every task of the native plan succeeded, `prepare#hv1` and `verify#hv1` included; both gates delegated and the trusted verdict accepted, the verifier's checks recorded with the pinned verifier image; the in-worker digest probe `match`; the egress probe's CONNECT answered 200 through the attempt's proxy and the relay allowed that host on 443 only (its other entries are the self-check's denials); the A1 records consumed once each; the credential exposure recorded by name; nothing left on the daemon | `run PASS` lines | installed service |
| 6a K3, K7-live (P1+P16) | `k3` | run A authorized with the digest probe and `hold_s` 600; footprints pairwise disjoint (round 14, §7.47: A `docs/accept.md`, B `docs/k3-none/**`, C `docs/k3-refused/**`); while A's execute worker holds, B (`network: none`, no record) and C (controlled egress, no record) are submitted; `pa_quiescent` first (no open run, nothing on the daemon); the daemon event collector (`k3events`, root, exact socket, launch configuration read at create, no value kept) starts before the first submit; **before any exposure check** `pa_colive` proves from the event stream that B and C each started a container while A's worker ran (bound 300 s); after close, `k3evjudge` (operator decision 2026-12-21, §7.47): reconciliation with the durable attempts both ways, every short-lived container's launch configuration read and value-free, exposure rows and A1 consumption only on the granted harness attempts, concurrency from the stream; missing evidence BLOCKED (stops the phase); `evidence/events-K3.jsonl`; a 0.2 s root sampler: the value only in A's execute and review workers (named test and digest test); A's relay, forwarder, sandbox, verifier and gates and B's/C's gate and verifier containers: sampled where caught (recorded), evidenced by `k3evjudge`; B and C never launch a harness worker, consume no record, record no exposure, refused before launch; live K7 search with the worker's own environ as positive control, and (K7 as amended 2026-12-20, §7.45) the granted attempt's own trusted controller as the only other exemption, bound by identity, ownership and attempt, non-dumpable, gone with its scratch directory after the run (`k7-after-close` search). This is additional evidence; the ungranted concurrent harness worker is `k3dual` | `K3`/`K7` lines, `evidence/k3-summary.json` | installed service |
| 6a K3 (P1, operator decision O1 2026-12-20) | `k3dual` | both adapter kinds configured at once; footprints disjoint (§7.47: ungranted `docs/accept.md`, claude-code `docs/hello.txt`); `pa_quiescent` first; the event collector starts before the ungranted run's submit; **before any exposure check** `pa_colive` (harness mode, event stream) proves the granted run's harness worker (a `wrk` with an `egr` relay of its attempt) started while the held ungranted worker ran (bound 840 s; `evidence/events-K3d.jsonl`); live sampling of the ungranted worker stays mandatory; the value (`ANTHROPIC_API_KEY` from the synthetic slot) in the granted `claude-code` harness worker (named match), absent from the ungranted probe-less `synthetic-acceptance` harness worker (`network: none`, no record) sampled while the granted one held it, and absent elsewhere; the granted relay allowed nothing (the provider host is not in the profile; no byte reaches it); the granted run not accepted; the ungranted run no row, no exposure; K7 at rest clean; adapters restored | `K3d`/`K3` lines, `evidence/k3dual-summary.json` | installed service |
| 6a K4− (P2) | `k4n` | a wrong expected digest: the probe reports only `mismatch`, its line carries exactly the schema's keys and the wrong digest's prefix, no execute attempt reports match, the run is not accepted | `K4` lines | installed service |
| 6a K5, N3 (P3) | `k5d` | eight runs, one per refusal: missing, other digest/seq/procedure, expired (`--ttl-s 1`), profile, worker image, enforcement image, grant, policy digest (catalogue changed then restored byte for byte): each `authorization_refused` with its reason, `launched=false`, no worker created, no exposure, no consumption row (policy: `OBSERVED`), never retried; the catalogue restored by an EXIT trap on any failure | `K5-<case>` lines | installed service |
| 6 H2 (P5) | `h2` | a predating docs commit: prepare refused `predating` by the pinned verifier image; no execute, no record consumed, no exposure | `H2` lines | installed service |
| 6 H3, K5 consumed (P4) | `h3` | four CSPRNG canaries (removed file, `# gitleaks:allow`, `.gitleaksignore`, the deliverable): verify's trusted verdict fails secret-scan naming all four; exclusions recorded, not honoured; `execute#r1` refused `authorization_consumed` before launch; canaries absent outside their deliberate placements | `H3` lines, `K7 h3-canary-*` lines | installed service |
| 6 H4 (P6) | `h4` | shallow, partial-clone and missing-blob sources refused `base_invalid`, nothing created; the complete source with the same base accepted, then cancelled (control) | `H4` lines | installed service |
| 6 H6 (P7) | `h6` | `.gitattributes` filter/diff drivers set to a sentinel (positive control: an ordinary `git diff` runs it); a forged `.forge/runs` verdict and a worker-written `.gitleaksignore` never decide; the sentinel is never created on the node; (a) decided nothing, the secret-scan claim rests on (b) and the deterministic `forgesched-historyverify` H6 | `H6-a`/`H6-b` lines | installed service |
| 6 H7 (P8) | `h7i` | inside the held worker, as uid 10001, read-only git: head = the attempt's input, `.git/shallow` = it, one commit, one ref, nothing unreachable, no alternates or promisor | `H7` lines | installed service |
| 6 H5 (P22) | `h5r` | the objective leads the review to name the base as its revision while execute delivers another head: review succeeded naming the base, the verify gate refused, never accepted. The other two H5 sub-cases are deterministic (`wf008c-h5-binding.test.py`, operator decision 2026-12-20) | `H5` lines | installed service |
| 6a K6 (P15) | `k6` | seq-1 records only: the seq-2 attempt refused `authorization_missing` before launch, only seq-1 rows; two authorized runs in one service lifetime both accepted (four `match`); inotify on the credential sources: the control `cat` is seen, zero opens during the runs | `K6` lines | installed service |
| 6a K8 (P17) | `k8x` | records with TTL 900, the run accepted, then past expiry: consumption rows kept with `consumed_at`, the stored expiry and each record file read expired | `K8` lines | installed service |
| 5.7-service | `restart` | `adapters.json` with `hold_s` 120; a run authorized for two attempts of each turn; `wellforge-node.service` restarted while the execute worker holds; ready again; the run reaches a terminal state; the restarted service journaled its ownership and no attempt was created before it; no credential-bearing success without its consumed A1 record | `restart PASS`, the outcome `OBSERVED` | installed service |
| 7 (operator cancel) | `cancel` | the operator cancels while the worker holds: the run is not accepted, the attempt ends `cancelled` (or `egress_enforcement_lost`, reported as the known finding in §0), nothing left | `cancel PASS` / `OBSERVED` | installed service |
| 5.6-service, I11 | `enforcement` | the attempt's relay (`wf.kind=egr`) killed while the worker holds: an attempt ends `egress_enforcement_lost`, the run never succeeds, nothing left | `I11 PASS` | installed service |
| 5.6b (P11) | `fwdkill` | the forwarder killed by id mid-run: `egress_lost`, cancel ledger `egress-health`, `lost == [forwarder]`, `exit_code` null, one attempt, not accepted | `fwdkill` lines | installed service |
| 5.6c (P11b) | `exitslice` | the worker exits inside the controller's first wait; the relay killed by id ~1 s in: `exit_code` 0 shows the after-wait check found the loss (null = retry, at most two) | `exitslice` lines | installed service |
| 5.6d, I11a (P12) | `cancelloss` | operator cancel, then the relay killed before the controller's own termination (daemon event order checked): the first request is the operator's, the progress records `egress_lost [relay]`, one attempt, not accepted | `cancelloss` lines | installed service |
| 5.2a/b, 5.3a, 5.5, N2, AC-1.4, N6 (P9) | `net` | from the pod and from the relay: no route to gateway, host, relay bridge or DNS; relay user, limits, read-only mount, only its port listening, IPv6 off; the egress label on every plane object. N6: a fresh container created through the product's bootstrap prefix and allowlisted environment, without proxy variables, has no route (removed by id) | `net-*`, `N6` lines | installed service |
| 5.2c, 5.3b (P10) | `nonglobal` | a profile naming `*.sslip.io` hosts that resolve to non-global and mapped addresses: each 403 with `denied/forbidden_address`, nothing spliced; example.com works (control). AAAA-only: `failed/connect_failed`, 0/0 bytes, recorded as a connection failure, not a policy refusal. A class whose answer does not match the pre-check is `BLOCKED` and never contacted; the catalogue restored byte for byte | `nonglobal` lines | installed service |
| 5.7a–c, 5.8, I12a–c (P13) | `crash` | service paused, controller SIGKILLed: the plane held, obligations held, attempt still claimed; the production `Store.claim` from the installed bundle as the service user refused, store tables and containers unchanged; catalogue growth not applied to the running plane; a seeded twin never adopted or removed (literal I12b `ownership_mismatch` `BLOCKED`, see TRACEABILITY.md); resumed: recovery, reconcile, restart judged | `crash` lines | installed service |
| 5.7d (P14) | `crashrl` | the same in run-local mode | `crashrl` lines | installed service |
| N1 (P18) | `n1s` | the synthetic probe to a host outside the profile: denied, zero non-profile bytes | `N1` lines | installed service |
| N1 literal (P19) | `n1c` | the pinned Claude Code CLI with the synthetic value under a profile without the provider host: the relay denies, no byte reaches the provider, no leak | `N1c` lines | installed service |
| I13, I15 | `tamper` | while a worker holds: no protected path or daemon socket mounted into it; from inside it (uid 10001) no protected path opens for writing; on the host, as the uid the worker maps to and as the service identity, `deployment.json`, `adapters.json`, `egress.json`, `operators.json`, the A1 records, the gate closure, the verifier definition and the adapter code refuse writes; one digest over `/etc/wellforge`, the release and the interpreter is unchanged; `verify` clean | `tamper PASS` | installed node |
| G-A wiring | `wiring` | one at a time, then restored: no `adapters.json` (`refused:not_configured`, submit `harness_unavailable`); a deployment without the acceptance profile (emulating a production reinstall: `refused:adapter_refused`, the refusal names `--acceptance-profile synthetic`); a hand-written `adapters.json` naming the test double (`refused:test_double`); no history-verifier record (`refused:image_missing`, submit `verification_unavailable`); no worker record (refused, submit refused). Each time the service is ready, `status.json` and the doctor row (with its action) agree, and after the restore doctor is `ok` | `W-* PASS` | installed service |
| 6a K7 | `k7` | the value, decrypted from the store into a pipe, is searched (raw, base64, base64url, hex) across `/var/lib/wellforge` (state and the daemon's image layers), `/etc/wellforge`, `/run/wellforge`, the runtime dir, `/var/log`, `/tmp`, `/var/tmp`, `/root`, `/home`, `/opt/wellforge`, the G1 evidence and source, journald, and every live process's argv and environment: 0 hits | `K7 PASS` per location, counts only | installed node |
| E5–E8, N5, step 8 (P21) | `evidence` | a leak search over the run directories while the credential is present; per-section suite FAIL counts, totals, rc files and reconcile records; the N5 and step-8 mapping lines (`destroy` adds the host-invariant `host` line, `summary` writes the `G1 SUMMARY` line into the evidence file) | `evidence` lines | installed node |
| 5.7 (end) | `final` | the A20 reader again; doctor; no `wf-egr`/`wf-fwd`/`wf-sbx`/`wf-wrk`/`wf-egv`/`wf-hand` container, `wf-*` network or volume, and no suite or probe container left on the node's daemon | `A20 PASS`, `5.7 PASS nothing … is left` | installed node |
| 6a K8 | `revoke` | `credential remove WF008C_SYNTHETIC` → `absent`; restart → the service is ready; `capability:credentials` refused `credential_unavailable` with the action `credential set`; ping and list served; a new authorized run's attempt is refused `credential_unavailable` with nothing exposed; a credential-free run (no probe, network `none`, no A1 record) closes accepted; a fresh synthetic value set on stdin and doctor `ok` again | `K8 PASS` | installed service |
| — | `summary` | the evidence file and the per-result counts | `G1 SUMMARY PASS=… FAIL=… BLOCKED=…` | — |

### 4.4 Evidence and destruction (§2.3 step 8)

Before `collect`, run `g1-host.sh guest wrapup`. It cancels any open run and reports every run's reconciliation, any
root-owned file in the state tree, and any failed A20 quiesce. G1 closes only if the `G1 SUMMARY` shows FAIL=0 and
NOT-RUN=0, and its BLOCKED lines are exactly the operator-accepted ones. Today that is the single 5.8 literal I12b
`ownership_mismatch` line. Any other BLOCKED stops closure (QE4 C5, C6).

When an A20 quiesce fails it writes `state/a20-quiesce.failed`. From then on no later quiesce runs and no phase can
complete, which is the stop on a mandatory failure. Wrapup only reports it. Resuming afterwards means the operator
deliberately deletes the marker after reading the failure. A pause in progress is recorded in `state/a20-paused`, and
the EXIT/INT/TERM traps resume it. If the whole process group is killed, the `setsid` resumer resumes the service after
the bound (180 s for doctor, 300 s for the probes, 1900 s for an image pull).

```sh
g1-host.sh collect     # g1-state/evidence-<instance>.txt and guest-<instance>.txt (kernel, distribution, sha, digest, template sha)
g1-host.sh destroy     # limactl stop, limactl delete --force, the dedicated LIMA_HOME removed; host snapshot "after" == "before"
```

- **G2 is a separate window.** Destroy the guest at the end of G1 unless the operator says otherwise in writing for a
  same-day G2. G2 then repeats steps 1–4 and 5.1 on a fresh guest (§2.4).
- **The evidence is secret-safe by construction.** It holds digest prefixes, codes, record ids, counts and Ids. The
  suite logs stay in the guest and are destroyed with it. Review them in the guest before `destroy` if a line needs
  context.
- **The evidence §2.3 asks for, and where it is:**
  - the instance name and template sha: `guest-<instance>.txt`;
  - the kernel and distribution: `G1-ENV`;
  - the A20 doctor record: `3 PASS doctor runtime_identity …` and `A20 PASS`;
  - the driver lines: `5.1`;
  - per-scenario results with suite counts: the `suites` and `supplementary` lines;
  - the reconcile records: X4, the G2 section of the `suites` log, and `5.7 PASS`;
  - the host unchanged: the `destroy` comparison.

## 5. Stop conditions

Stop at any of these, then `collect` and `destroy`:
- a `FAIL` in a phase (the driver stops by itself);
- any credential or token hit in K7 or the registry-token search;
- a host invariant that differs;
- the clock reserve reached.

Never retry an image pull with a new token in the same window without the operator. Never relax a check to get past
one. A `FAIL` in a suite is reported with its log tail. Fixing it is new authorized work, not part of the window.

## 6. Diagnostic window (round 8, operator authorization 2026-12-16)

CI run 13 failed the installed node's `execute` attempt and kept no reason: the run phase cut the gateway status at 600
bytes and collected nothing else. The operator then changed strategy: diagnose on ONE disposable guest, never with
integration CI. This window is **diagnostic**. Its evidence never substitutes for G1 acceptance evidence, and a passing
reproduction is not G1.

- **Window.** `G1_WINDOW=diagnostic` at `create` fixes an 8-hour window (`window.mode`); every later command reads it.
  The operator step must start within 4 hours of `create`. Start `g1-host.sh watchdog` in the background right after
  `create`. At the window's end, less 10 minutes, it runs the guest's `wrapup`, then `collect` and `destroy`, so no guest
  outlives its window unattended.
- **Diagnostics on every run, success or failure.** Each accepted submit is listed per phase. `mark` (success), `die`
  (a failed check or a timeout), the EXIT trap and the INT/TERM trap collect `evidence/diag/<phase>-<run>/` before
  anything is torn down:
  - `status.json`: the gateway's whole reply;
  - `diag.json` (`wf008c-node-run.py diag`): the run, every task and attempt with its delivery `detail`, completion,
    binding, seal, deadline, effects and usage, the journal (execution events reduced to their keys), A1 consumption,
    exposures by name, obligations, and per attempt the result, the handoff ledger, the ops journal tail, the
    adapter's closed-word events, output.log's error lines and the relay's decisions. `summary.failures` keeps each
    reason whole, up to 16000 characters;
  - `node-service.log` and `node-dockerd.log`: journals since the run was created;
  - `containers.txt`: daemon events with exit codes, and the State and labels of what is left, never Env;
  - `provenance.txt`: sha, bundle digest, release, image Ids, gate runtime, redeploys, status capabilities, doctor.

  The synthetic value, in every aligned encoding, and token shapes are searched for in each collection. A hit empties
  the file and is a `FAIL`.
- **Reproductions.** `g1-host.sh guest repro` is re-runnable. Each run gets a new repository, request, digest and A1
  records. A consumed record is never reused.
- **D7 rehearsal on the node** (§7.35 part a; after `register` and `a1`): `g1-host.sh guest d7rehearse` runs D7's
  fixture repository and request shape with the shipped synthetic adapter (deliverable `docs/hello.txt` = `hi\n`), fresh
  A1 records and the synthetic credential under controlled egress. It must close `accepted` through review, the trusted
  history verifier and close. It then checks the depth the scheduler gave each attempt (`wf008c-node-run.py depths`: the
  review gets base..input + 1) and the fixture by the runner's recorded provenance (`fixture`). It is re-runnable, is not
  acceptance evidence, and does not exercise the real CLI: part b is `scripts/tests/wf008c-d7-rehearsal-cli.py` with the
  pinned binary against a simulated provider.
- **A new candidate.** `G1_SHA=<new> g1-host.sh redeploy` stages and pushes the sha, then runs the guest's `redeploy`:
  1. It refuses a store with an open run or containers left.
  2. It runs the product's own `plan` and `install` with the printed provisioning lines.
  3. It runs `register-runtime` with the same worker Id, restarts the service, and checks that doctor is ok, verify is
     clean and A20 passes, with nothing left on the daemon.
  4. It records the old and new release and digest.

  Protected files are never edited in place.
- **Teardown.** Run `g1-host.sh guest wrapup` (it cancels open runs, waits for them and reports each run's
  reconciliation), then `collect` (which also copies `diag-<instance>/`), then `destroy`. CI runs `wrapup` and uploads
  the diagnostics with the evidence, under `if: always()`.

## 7. G2/D7 window (integration.md §3, §7.26; operator decision 2026-12-16, "option 1")

The paid integrated run. It is never started before all of these hold:
- the G2 candidate's integration CI is green;
- the operator has confirmed the provider controls (§3.2): a dedicated workspace whose spend limit is at or below the
  remaining envelope, low rate limits, a dedicated revocable key, and the price recheck.

- **Window.** `G1_WINDOW=g2` at `create`: 3 hours, a fresh guest, and the watchdog as in §6. The pre phases, `images`,
  `register` and `harness` are G1's, repeated on the G2 candidate. The install also declares `ANTHROPIC_API_KEY`
  (purpose `harness:claude-code`).
- **The operator step** (`g1-host.sh operator`) has two no-echo prompts in the guest:
  1. The GitHub username and the read-only GHCR token. Revoke the token when asked.
  2. The Anthropic key (`d7key`). It goes on stdin to `forge-node credential set ANTHROPIC_API_KEY` and is dropped.
     Never paste it into chat, a command line or a file.
- **`g1-host.sh post`** runs `register harness d7config d7n3 d7run d7n5 final summary`:
  - `d7config`: adapters.json with `claude-code` only (`claude-haiku-5-5`, max turns 20/10 since §7.31, output cap 2048).
  - `d7n3`: N3 with the slot present. A D7 request with no A1 record must be refused before the vault copy, with no
    exposure and no provider connection.
  - `d7run`: P1.
    - Two A1 records (execute, review), bound to the derived harness image Id. One submit, `max_attempts 1`, no
      remediation. It never submits twice.
    - The judge decides elements 1–6 and the stop conditions: model responses (distinct message ids in the CLI's stream)
      at most max turns + 1, at most $3.06 CLI-reported, only `api.anthropic.com:443`. The CLI's `num_turns` counts tool
      rounds and is reported, not judged (§7.34).
    - The gate verdict and the fixture criterion are reported apart, as the TASK RESULT. The fixture judge
      (`wf008c-node-run.py fixture`) reads the runner's recorded provenance: prepare starts from the base, execute starts
      from prepare's delivery, the run head is execute's delivery, and execute's own diff is exactly `A docs/hello.txt`
      containing `hi\n`. The runner's preparation commit is reported and attributed to prepare, never counted (§7.34).
    - The review objective names the same preparation commit, verified by the runner from its delivery records
      (`review_preparation verified` in the supervisor events); the review judges the implementation from it (§7.39).
  - `d7n5`: the key, read from the vault on stdin, searched everywhere. Counts only.
- **Stop.** A failed phase stops the window, and nothing is re-submitted. Revoke the key at the console at once.
- **Usage.** Compare the provider console's usage for the workspace with the per-run figure ($3.06) and the $5 total
  before revoking.
- **Revocation** (`g1-host.sh d7revoke`, interactive, always, including after a failure; run it in a terminal with nothing
  piped, since the guest refuses without a terminal on stdin and stdout, §7.33):
  1. Revoke the key at the console, then type `REVOKED`.
  2. The guest checks that a request with the key returns 401. This runs before `credential remove`, because the vault
     holds the only copy.
  3. It runs `credential remove`, restarts the service, checks the slot is refused, and reports the A1 records.
- **Teardown.** Then `collect` and `destroy`, as in §4.4.

## The driver never takes the service identity while the node dispatches (A20, 2026-12-20)

Before every dispatch, the node's A20 guard refuses any process with the service uid or gid outside its own unit
(`identity_conflict runtime_identity`), and that refusal is permanent. The third round-13 K3 pass was refused this way,
by the driver's own `sudo -u wellforge ... docker ps` sampler (integration.md §7.45). Since then:
- the driver inspects the daemon as root, and only on `/run/user/<service uid>/docker.sock` (`rootdocker_ok`);
- it reads the store as root (`svcread`, SQLite `mode=ro`);
- it writes fixtures as root and hands them over with `chown` (`fxgit`, `fxput`, `fxdir`).

Only the five commands marked `A20-exempt` switch identity, and only inside `a20_quiesced`: the product's A20 check clean, the
service's main process paused and confirmed, the command, the check clean again, resumed (claim2: inside the crash phase's pause). `scripts/tests/wf008c-g1-a20.test.py` enforces this. Never
add a `sudo -u wellforge` without a reviewed exemption.

## 8. Suites-only window (integration.md §7.64.5, operator authorization 2026-12-24)

The two fixture-controller suites (5.4-5.6 x-egress, 5.7 g-crash) cannot build their adapters/worker-image fixture under
the installed egress guard, and correctly refuse the node's pinned (worker-image-gate) image. They run on a TEST image
built from the exact candidate by `.github/workflows/test-image.yml` (a push to a `diagnostic/test-image-*` branch;
linux/arm64; a 1-day private workflow artifact, never a registry push). Every other G1 check reuses the §7.64.4 window's
evidence, only if independent QE confirms the installed bundle is unchanged and the driver changes do not invalidate it.

1. The CI job prints `TEST-IMAGE git=<sha> run=<id> image=<sha256:...> tar_sha256=<hex> ...`.
2. `G1_SHA=<sha> G1_TEST_IMAGE_SHA256=<hex> G1_TEST_IMAGE_ID=<sha256:...> G1_TEST_IMAGE_RUN=<id> g1-host.sh testimage`
   checks the run through gh (the test-image workflow, a push of a `diagnostic/test-image-*` branch, head sha = G1_SHA,
   success) and that its own TEST-IMAGE line equals the given values, downloads the artifact into a fresh private
   directory, then checks the tar against those values and the candidate's definition.json in git: config digest,
   labels, linux/arm64, user, no command of its own, no credential-like Env, the Dockerfile's two added layers, no
   restricted file (harness binaries, credential configuration) and no credential-shaped value in any layer. Only then
   is it kept for push.
3. `G1_WINDOW=suites`: 3 h, operator step within 70 min; `pre` as usual (push re-checks the kept tar, its candidate and
   its arrival digest); the operator step pulls the pinned images; `pre` runs `reuse` right after `stage` (before `install` puts the guard in place) and `post` runs `register suites final summary`; `reuse` re-stages 8d91469 in the guest, requires the §7.64.4 digest, and requires the candidate's bundle to equal it except `wellforge_commit` in release.json.
4. In the guest the suites phase re-checks the staged tar's sha256, Id and candidate, uses it through the suite's
   prebuilt mode (images.verify against definition.json), then removes it from the node's daemon by its Id and checks the
   pinned worker image remains. H1-H7 run again in the same phase.

## 9. Unpaid G2 rehearsal window (operator request 2026-12-26)

Before the paid D7 run, the paid window's driver steps run once without the provider: `G1_WINDOW=g2r`, 3 h, operator
step within 70 min, and the operator step is the GHCR token only (no provider key, no second prompt). `post` runs
`d7key register harness d7config d7n3 d7run d7n5 d7revoke final summary`, the same D7 phases as `g2` in the same order
(the key first, where the paid operator step sets it),
with three differences, each confined to a `g2r` branch:

1. `d7key`: the key is SYNTHETIC, generated by the driver in the provider's format and valid nowhere; it takes the same
   stdin path into the vault and is never printed, logged, put in argv or a file.
2. `d7run`: the request and both A1 records name `wf008c-synthetic` (no provider host), so every CONNECT to the
   provider is refused `host_denied` before the relay resolves or connects anything; nothing can reach or be billed by
   the provider. The paid d7 judge runs on the real facts through mode `d7-rehearsal`: its plumbing elements (one
   attempt, A1 consumed once, exposure before delivery, the cost stop, prepare's trusted verifier, closed) must pass,
   element 3 must FAIL (negative control: no D7 pass without provider traffic), and no relay may have allowed the
   provider host; then the literal N1 judge of `n1c`.
3. `d7revoke`: steps 1 (console revocation) and 4 (the 401 check, the driver's only request to the provider) are the
   paid window's; steps 2, 3, 5 and 6 (credential remove, restart with `credential_unavailable`, the A1 records,
   nothing left) run as there. `d7n5` searches for the synthetic key exactly as for the real one.

What a rehearsal does NOT exercise, and could still fail in the paid run after the paid call: the operator's key prompt
(`read -s`, the `sk-ant-` check, the terminal); a successful CLI session (element 4, the model list, `api_messages`,
the CLI-reported cost parsing behind the USD 3.06 stop, which passes trivially at cost 0 here); the review attempt and
its A1 record (execute fails, so review never runs); the verify task, its trusted verifier (element 5, verify) and the
gate verdict on a real delivery; the fixture criterion on a real delivery; the console revocation and the 401 check.
The paid judge's handling of those is covered only by the deterministic judge tests and by the earlier paid runs
(§7.42 on 87ae3d3).

A rehearsal is never a D7 pass. `wf008c-g1-g2rehearsal.test.py` judges the rehearsal mode with negative controls and
checks statically that the paid window's phase list, key prompt, judge line and 401 check are unchanged.
