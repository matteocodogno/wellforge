# WF-008C window G1: runbook (protected Linux guest, synthetic acceptance)

The ordered procedure for window G1 of `integration.md` §2.3: the installed protected node, enforcement, crash recovery,
I13 and the synthetic credential (AC-6.2). It is prepared, not authorized. G1 needs the operator's explicit go-ahead,
and every precondition of §2.2 confirmed immediately before. G2 (D7, §2.4) is a separate window and is not covered here.

Files next to this runbook:

| File | Runs on | What it does |
|---|---|---|
| `lima-g1.yaml` | host | the guest template, sha256 `ce72c2f71320a5e66353b9947716e2c1c363ce0adcdef579ef1cd40018ede7fb`, validated with `limactl template validate` (limactl 2.3.0) |
| `g1-host.sh` | macOS host | preflight, stage, create, push, one guest phase, the operator step, collect, destroy; enforces the 3-hour clock |
| `g1-guest.sh` | guest, as root | one subcommand per phase; prints `G1-EVIDENCE <scenario> <result> <detail>` |
| `../../../scripts/tests/wf008c-g1-node.py` | guest, as root | read-only observations: network driver (5.1), an independent A20 `/proc` reader, the leak search (K7, counts only) |

Results are `PASS`, `FAIL`, `BLOCKED` (cannot be driven at this sha; the gap is named), `OBSERVED` (recorded, judged by
the reviewer), `NOT-RUN` and `INFO`. Every phase fails closed: its first failed check ends it with a non-zero status, and
the host driver stops there. A completed phase is skipped on a re-run. A phase interrupted half-way refuses where a re-run
would be unsafe (for example `install`: destroy the guest instead).

## 0. Readiness at this sha: read before asking for the window

G1, as §2.3 specifies it, cannot complete at this sha. Three gaps are found by reading the code. They are reported, not
fixed. Fixing them is product work outside this preparation.

- **G-A (product, blocking): the installed node dispatches nothing.** `forgenode/service.py` `target_scheduler` calls
  `forgesched.autonomous.configure` without `container`, `egress`, `credentials` or `authorizations`. `config.autonomous`
  also sets `adapters={}`. So the installed scheduler has no container execution configuration, no controlled-egress
  capability, no vault reader, no A1 record reader and no execution adapter. Every run submitted to the installed node
  is refused before anything is created: native on container by D-NATCONT-1 (no `container.history_verifier_image`),
  the rest at the envelope or adapter check. The fake harness that §2.3 step 6 names is a test double
  (`forgesched.config.TEST_DOUBLE_NAMES`) and is not available on an autonomous node either. These are therefore
  `BLOCKED` on the installed service:
  - 5.6–5.8 through the service;
  - 6 (H1–H7 through the installed scheduler);
  - 6a K2–K6 and the run halves of K7/K8;
  - 7 (N3, N6).

  Phase `gapprobe` records what the installed scheduler answers.
- **G-B (test coverage): no real-daemon suite drives the controlled-egress crash and loss cases.** The real-daemon
  suites cover X1–X4: the self-test, launch, a relay kill, and the controller with a test verifier. The forwarder
  kill, the loss in the exit slice, the operator-cancel-then-loss race (I11a), the controlled-egress and `run-local`
  controller SIGKILL with reconcile (I12c, I12a) and the seeded shared nonce (I12b) exist only against the fake daemon
  (`forgeworker-run.test.py` X5, X5b and the I12b case). G1 runs those in phase `supplementary`, labelled as not
  installed-node evidence. The generic real-daemon controller crashes (`forgeworker-docker` G1/G2, network `none`) run
  on the node's daemon in phase `suites`. A real-daemon controlled-egress crash section would be new test code. It is
  proposed, not written blind.
- **G-C (suspected, product): the release bundle carries no submit-time plugin data.** `forgenode/bundle.py` `SOURCES`
  ships no `forge-state.py`, no `config/workflows/compiled/` plans and no gate-runtime closure. `forgesched.request` and
  the supervisor read all three from beside the installed `forgesched`. So even with G-A wired, an installed node could
  not assess a native request or admit a native gate. Confirm this when G-A is designed.

Also recorded:
- **The K8 wording differs from the product.** After `credential remove` and a restart, the unit cannot load a
  declared slot. It exits 243, is not restarted, and doctor reports `credential_unavailable`. The service does not stay
  up to refuse a new attempt with `credential_unavailable`. Phase `k8` records the product's behaviour.
- **Staging deviation risk.** §2.3 stages the bundle on the host. `g1-host.sh stage` does that with
  `--platform linux --arch arm64`, from a clean clone at the pinned sha, with the host's `/usr/bin/python3`, which
  passes the first stage. A Linux bundle has been staged only on Linux so far (NODE-DEPLOYMENT). The guest's B1 checks
  (inventory equal to `SHA256SUMS`, `sha256sum -c`, digest) catch any difference, and the install refuses it. The
  fallback, staging in the guest from a pushed `git bundle`, needs the operator's approval.

**Recommendation.** Either resolve G-A (and G-C) under their own authorization before G1, or authorize a reduced G1 that
retires the infrastructure risk. A reduced G1 covers install, A20, images by digest with the operator token, the
catalogue, doctor and verify, 5.1–5.5, X1–X4, H1/H7 on the installed node's daemon, K1, the node halves of K2, K5, K7
and K8, and the recorded G-A probe. A second, short G1 would then follow on a fresh guest for the run-level scenarios.

## 1. Preconditions (confirm immediately before; §2.2)

1. WF-009 and WF-008B are merged. The integrated candidate's integration CI is green on the exact sha, named `G1_SHA`
   (the full 40 hex).
2. The three private GHCR packages hold the §7.10 publication. Their pins are committed at `G1_SHA`, and
   `python3 -I scripts/tests/wf008c-pinned-images.py` prints exactly three lines.
3. The host has 4 vCPU, 8 GiB and 40 GiB free for the guest. No other session's VM window or privileged operation is
   running.
4. The operator has authorized G1 explicitly. The text goes in `G1_AUTHORIZED_BY` and is recorded in `deployment.json`.
5. The operator will be present for the token step within 70 minutes of `create` (§3).

## 2. Window clock and the pause

- The 3-hour bound runs from `create` to `destroy`. `g1-host.sh` stores the start and refuses a new phase once less
  than 20 minutes remain, the reserve kept for `collect` and `destroy`.
- `stage` and `preflight` run before `create`, so they are not on the clock.
- **The pause.** Everything before the operator step is unattended and takes about 20 minutes. The guest then waits
  at a safe point: the runtime is up, the control plane is not loaded, no image has been pulled and no token has been
  requested. Nothing needs to be stopped while it waits.
- **The cleanest arrangement.** Start `pre` only when the operator can be at the keyboard within the next hour. The
  host driver refuses the operator step later than 70 minutes after `create`, because the post phases (about
  95 minutes) would no longer fit. Then `destroy` and run `pre` again later. Redoing the pre phases costs about 20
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
| `supplementary` (Docker-free suites) | autonomous | 15 min |
| `a1`, `gapprobe` | autonomous | 3 min |
| `k7` (leak search over state, image layers, journald, /proc) | autonomous | 10 min |
| `final`, `k8`, `summary` | autonomous | 4 min |
| `collect`, `destroy` | autonomous | 5 min |
| **Total on the clock** | | **about 1 h 50 min** (bound 3 h) |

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

## 4. Procedure

All host commands run from the worktree root with `G1_SHA` set.

### 4.1 Before the operator step (unattended)

| # | Command | Expected observation | Evidence |
|---|---|---|---|
| H0 | `g1-host.sh preflight` | limactl ≥ 2.0; the template sha256 equals the recorded one and validates; no instance in the dedicated `LIMA_HOME`; host resources | `g1-state/host-before.txt`: digests of the default `~/.lima` listing, the Docker client configuration and contexts, and the paused install's directory metadata |
| H1 | `g1-host.sh stage` | clean clone at `G1_SHA`; first stage passes; `forge-node stage --platform linux --arch arm64` | bundle digest, `src.tar` and `bundle.tar` sha256 |
| 1 | `g1-host.sh pre` (runs `create`, `push`, then the guest phases below) | instance `wf008c-g-<8 hex>` under `$HOME/wellforge-development/wf008c.lnx7lJ/guest/lima`; tars arrive with the host's sha256 | the instance name, the sha and the digest in `g1-state/` |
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
| 5.2, 5.3 | `loopback` | every guest TCP listener reachable on 127.0.0.1 answers from the guest (control) and is **unreachable** from a container of the node's daemon through `10.0.2.2`; the outbound control connects; bridge IPv6 and the guest's global IPv6 default route recorded | `5.2 PASS`, `5.3 OBSERVED` | installed node's daemon |
| 5.2–5.6 | `suites`: `forgeworker-docker` `WF_ONLY=X`, `WF_DOCKER_EGRESS_IMAGE=published` | X1 self-test: positive TLS to `api.anthropic.com` (unauthenticated), host/IP/port/method refused, SNI mismatch refused, only `lo` in the pod, no UDP route. X2: direct IPv4/IPv6/DNS/metadata/`10.0.2.2`/`192.168.5.2`/`172.17.0.1` all fail, the relay log has closed keys only. X3: relay killed, `health` names `relay`, no later success. X4: no verifier → `egress_not_authorized`; with the test verifier, end to end | `5.4-5.6 PASS x-egress: exit 0; N passed, 0 failed` | node's daemon and pinned enforcement image, fixture controllers (G-A) |
| 5.7 (generic) | `suites`: `forgeworker-docker` `WF_ONLY=G` | G1 lost kill keeps the worker held; G2 controller death at named points (SIGKILL after launch), reconcile converges, foreign look-alikes untouched; G3 disk monitor | `5.7-generic PASS g-crash …` | same |
| 6 (H1, H7) | `suites`: `forgesched-nativecontainer-docker` | H1: the shipped delegated gates in the pinned worker image (network `none`, uid 10001, no bind), the verifier in the pinned verifier image, bound verdicts, done gate accepts. H7: `.git/shallow` is the input, `rev-list --all` = 1, no other ref, nothing unreachable | `6-H1-H7 PASS h1-h7 …` | same (the real supervisor and scheduler, not the installed service) |
| supp. | `supplementary` | Docker-free suites on the guest kernel with the node's interpreter: `forgesched-nativecontainer` (H2, H5, H6, H8, RG), `forgesched-historyverify` (H2–H6; the betterleaks halves skip without the scanner), `forgeworker-i15`, `forgerun-a1`, `forgeworker-a1`, `forgeworker-run` (X5, X5b, I12b on the fake daemon), `forgenode-egress` | `supplementary PASS <suite> …` | not installed-node evidence |
| 6a K2, K5 | `a1` | `authorize-attempt` writes one record: root 0644, `sha256(file)` = record digest, the installed profile's policy digest, both image Ids, grant `WF008C_SYNTHETIC=WF008C_SYNTHETIC`, 15 min expiry. Refused with nothing written: an undeclared slot, a foreign policy digest, a lifetime over 24 h, an unknown procedure, a non-root caller. `verify` stays clean | `K2 PASS` ×2, `K5 PASS` ×5, `K2 BLOCKED` (consumption, in-worker `match`: G-A) | installed node |
| G-A | `gapprobe` | as the operator, through `/run/wellforge/sched.sock`: `ping`; then `submit` of native + controlled-egress, full + controlled-egress, and full + `none` requests; `list` | `G-A OBSERVED` with each refusal code; `BLOCKED` for 5.6-service, 5.7-service, 5.8, 6-installed, 6a K2–K6, 7 N3, 7 N6 | installed node |
| 6a K7 | `k7` | the value, decrypted from the store into a pipe, is searched (raw, base64, base64url, hex) across `/var/lib/wellforge` (state and the daemon's image layers), `/etc/wellforge`, `/run/wellforge`, the runtime dir, `/var/log`, `/tmp`, `/var/tmp`, `/root`, `/home`, `/opt/wellforge`, the G1 evidence and source, journald, and every live process's argv and environment: 0 hits | `K7 PASS` per location, counts only | installed node |
| 5.7 (end) | `final` | the A20 reader again; doctor; no `wf-egr`/`wf-fwd`/`wf-sbx`/`wf-wrk`/`wf-egv`/`wf-hand` container, `wf-*` network or volume, and no suite or probe container left on the node's daemon | `A20 PASS`, `5.7 PASS nothing … is left` | installed node |
| 6a K8 | `k8` | `credential remove WF008C_SYNTHETIC` → `absent`; restart → the unit does not start (exit 243, not restarted), doctor `credential_unavailable`; the records' expiry recorded | `K8 PASS` ×2, `K8 OBSERVED`, `K8 BLOCKED` (refusal of a new attempt, kept consumption rows: G-A) | installed node |
| — | `summary` | the evidence file and the per-result counts | `G1 SUMMARY PASS=… FAIL=… BLOCKED=…` | — |

### 4.4 Evidence and destruction (§2.3 step 8)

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
