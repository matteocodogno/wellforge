# WF-008C window G1: traceability matrix and driver-only feasibility (round 13)

Prepared 2026-12-20, read-only, before any guest is provisioned. Its purpose is to map every mandatory G1 scenario to its
acceptance criterion, the evidence it requires, the evidence that exists, the gap, and how the gap is closed. Each gap
is closed in one of three ways: a driver-only phase, an alternative that a cited specification section or operator
decision explicitly permits, or BLOCKED with the reason. Nothing here weakens a criterion. Where evidence exists only
deterministically, or only from fixture controllers, it is labelled as such. It is never counted as installed-node
evidence unless a citation permits that.

**Sources.**
- Requirements: `integration.md` §2.1, §2.3 (steps 1–8, 6a K1–K8, 7, the evidence list), §3 (N1–N6; "N1, N2, N4 and N6
  run in G1 without the credential where possible", line 353), §4.3 (H1–H8) and §1 (I11, I11a, I12a–c);
  `spec.md` AC-1.x–AC-6.2; `RUNBOOK.md` §0 and §4; `decisions.md`.
- Driver: `g1-guest.sh` (round-13 working tree, phases `k3` line 944 and `k4n` line 983), `g1-host.sh` and
  `scripts/tests/wf008c-g1-node.py`, `wf008c-node-run.py`.
- Product: the shipped code at `87ae3d3`, cited by file and line below.

**Evidence keys.**
- **E197:n** is line *n* of the official G1 evidence file `evidence-wfg1-197e4ecb.txt` (window §7.25, candidate `733a556`,
  289 lines, recomputed counts PASS 190 / FAIL 0 / OBSERVED 61). The file is held with the window state, outside the
  repository.
- **D197** is that window's per-run diagnostics (`diag-wfg1-197e4ecb/diag/<phase>-<run>/diag.json`).
- **SUPP** marks the `supplementary` suites (E197:118–125). They are labelled "Not installed-node evidence" there and in
  RUNBOOK §4.3, and are never used to close a gap here.
- **FIX** marks the `suites` phase (E197:111–114). It runs fixture controllers (WF-008A `controller_main`, the real
  supervisor) on the installed node's daemon with the pinned images, not the installed service (E197:114).
- **CI17** is integration CI run 17 (§7.40).

## 0. Freshness of the existing G1 evidence (read first)

| ID | Finding | Consequence |
|---|---|---|
| F1 | The official G1 ran on `733a556`. Between `733a556` and `87ae3d3`, product code changed on the installed path: `forgesched/supervisor.py` (+81), `forgesched/delivery.py` (+30), `forgenode/wiring.py` (+16), and the Claude Code adapter, its declaration and prompts (`git diff --stat 733a556 87ae3d3`). | Every installed-service row marked "covered" below was covered **on `733a556`**. On `87ae3d3` only D7's paid window (`wfg1-cbfb4154`) exercised the installed path, with the real harness. The new window should therefore run the complete G1 post-phase list on the new candidate, not only the new phases. The added phases (§2) take about 90–120 min, on top of RUNBOOK §2's "about 2 h 20 min without suites". That exceeds the 3-hour bound (`g1-host.sh` `WALL_S=10800`). **Operator decision needed before the window** (RUNBOOK §0 already offers the two options: skip `suites`/`supplementary`, which ran in CI17, or authorize a longer bound in writing). |
| F2 | The round-13 driver changes (`k3`, `k4n`, `probe-mismatch`, `k3judge`) are uncommitted. The guest is installed from a git bundle of an exact sha (RUNBOOK §0, `stage`). | The window candidate is a new sha. Its product files must equal `87ae3d3`'s. Record the diff (driver and tests only) next to the candidate. |

## 1. Matrix

Each row gives the existing evidence, the gap, and the plan or disposition. "New phase Pn" refers to §2.

### 1.1 Guest, install, images (§2.1, §2.3 steps 1–4)

| ID | Requirement | AC | Required evidence | Existing evidence | Gap | Plan / disposition |
|---|---|---|---|---|---|---|
| S1 | Guest per §2.1: plain, no mounts, no forwards, unique instance, template validated (§2.3.1) | I14 | instance name, template sha | `guest-wfg1-197e4ecb.txt` (instance, template sha `ce72c2f7…`, sha, bundle digest); RUNBOOK H0 | none | Covered. Repeat (F1). |
| S2 | Administrator prerequisites, pinned Docker, `Delegate=` (§2.3.2) | I14 | package versions, key fingerprint | `prereq PASS` ×4 (E197, phase prereq) | none | Covered. Repeat. |
| S3 | Real install, verify, doctor incl. A20 `runtime_identity` and `egress` (I3) (§2.3.3) | AC-4.1 (I3) | install record, doctor rows, independent A20 reader | `install PASS` ×5; `3 PASS doctor …` ×24; `A20 PASS` ×2 | none | Covered. Repeat. |
| S4 | Images by digest with provenance; `register-runtime`; catalogue root 0644 (I1, I4) (§2.3.4) | AC-1.2–1.4, AC-2.3 (enforcement image) | pull lines, Id = pin, catalogue mode | `4 PASS` ×5; `I1 PASS` ×2; registry-token K7 lines | none | Covered. Repeat. |

### 1.2 Enforcement plane through the installed service (§2.3 step 5)

| ID | Requirement | AC | Required evidence | Existing evidence | Gap | Plan / disposition |
|---|---|---|---|---|---|---|
| 5.1 | rootlesskit `--net`, `--port-driver`, `--disable-host-loopback`, MTU, slirp argv | AC-2.3 | observed argv | E197:50–52 | none | Covered. |
| 5.2a | Guest loopback/gateway/Lima host/127.0.0.1 daemon ports fail **from the pod** | AC-2.1, AC-4.2 | per-target result from the installed attempt's pod | E197:103–105: a plain bridge container (not the pod) to 10.0.2.2. FIX X1/X2: fixture pod. The product's own launch-time pod check (`_egress_verify`, `container.py:829`; targets `DENYLIST_TARGETS`/`EGRESS_TARGETS`, `container.py:62–65,80`, with the gateway's daemon ports added) passed for every installed controlled-egress attempt. Its observations are not printed. | installed-pod observations not in evidence; 10.0.2.2 and the guest's listener ports are not in the product's list | **P9**: `docker exec --user 10001` into the held installed worker (precedent: `tamper`, `g1-guest.sh` "inside the worker"). Connect to 10.0.2.2:{guest listener ports}, 192.168.5.2:{22,2375,2376}, the guest default gateway, 169.254.169.254:80. All must fail. Positive control: CONNECT through the proxy gives 200. Plus a judge extension that prints the attempt's stored pod-check observations. |
| 5.2b | The same targets fail **from the relay** | AC-2.3 | per-target result from inside the installed relay | FIX X2 only (fixture relay) | not run from an installed relay | **P9**: `docker exec --user 10002` into the attempt's relay (`wf.kind=egr`). The enforcement image is `python:3.12-slim` (`adapters/egress-image/Dockerfile:14`), so `python3` and `/bin/sh` exist. Same targets. All must fail (rootlesskit host loopback disabled). Positive control: 1.1.1.1:443 connects (the relay is the only component with external connectivity). **Round 22 (product, D1 amendment 2026-12-22, `integration.md` §7.56):** the criterion is unchanged (all must fail, 10.0.2.3:53 over TCP included). Added targets: 10.0.2.3:{22,80,443}, 192.168.5.3:53 and the stub's upstreams on 53. The guard is verified by the installed module immediately before the probe, and its counters must show the service identity's drops (v4 set, local addresses) and DNS over UDP through the one exception. Guard evidence and phase `resolver` are mandatory: missing means FAIL. **Review round 2 (§7.56):** UDP DNS to every other resolver-shaped target (10.0.2.2, 192.168.5.2, 192.168.5.3, metadata, the gateway, the upstreams) must get no answer; `AF_VSOCK` (CID 2 and the local CID) must be refused at `socket()` from the relay and from the worker (security M1). **Review round 3 (§7.56):** the installed verify the probe relies on also requires the guard's boot wiring (enabled, required by `user@<uid>` and the node) and drops the non-global remainder of `2001::/23`; the uid-probe journal is read from the current boot only. |
| 5.2c | The relay refuses non-global answers **even when a test profile names one** | AC-3.4 | relay log `forbidden_address` for a catalogue host resolving to 10.0.2.2, the gateway or 127.0.0.1 | FIX X2 (fixture); deterministic relay tests | not on the installed relay | **P10 (conditional)**. The catalogue accepts only FQDNs, never IP literals (`forgeworker/egress.py:15–17,56–71`). The relay refuses at resolution time: any forbidden answer gives `403 forbidden_address` (`egress_relay.py:272–282,95–104`). A driver-only test therefore needs a DNS name that resolves to the address: a public wildcard resolver (e.g. `10-0-2-2.sslip.io`, `127-0-0-1.sslip.io`), pre-checked from inside the relay (`getaddrinfo`). Changing guest DNS is forbidden (§2.3 step 2). Needs the operator's OK for this external DNS dependency. If the pre-check does not return the expected answer, the row is BLOCKED by environment, never faked. |
| 5.3a | Relay bridge has no IPv6; the pod has only `lo`; whether the guest has a global IPv6 route is recorded | AC-2.1, AC-4.2 | per-run bridge `EnableIPv6`; pod interfaces | E197:106 (the daemon's default `bridge` network, not the per-run bridge; route absent); product pod check (`lo` only) passed per attempt, not printed | per-run bridge not inspected | **P9**: `docker network inspect` on the held attempt's `wf-net-*` bridge asserts `EnableIPv6=false`. In-worker `socket.if_nameindex()` asserts `lo` only. |
| 5.3b | Direct IPv6 fails; AAAA-only or mapped answers are refused | AC-3.4 | relay decisions for an AAAA-only name and a mapped (`::ffff:`) answer | deterministic relay tests; FIX X2 (direct v6) | not on the installed relay | Direct IPv6: product pod check (`2606:4700:4700::1111`, `container.py:80`) plus the P9 exec probe. **P10 (conditional)**: a mapped answer must give `forbidden_address` (`FORBIDDEN_V6 ::ffff:0:0/96`, `egress_relay.py:58–60`); it needs a public name with such an AAAA, pre-checked. **Finding to record:** a *global* AAAA-only answer is not refused by policy (`address_allowed` is true). It fails at connect because the bridge has no IPv6. P10 asserts "never allowed, no bytes" and records the reason OBSERVED. QE must judge whether that meets "refused". |
| 5.4 | Positive path: TLS check to the profile host is `ok` through the proxy, unauthenticated | AC-4.2, AC-4.3 | allowed + spliced entry with SNI = host | Each installed attempt's launch-time verification includes the positive control "CONNECT plus a full TLS handshake" (AC-4.2). D197 relay `egress_decisions`: `allowed example.com spliced`. E197:149–150: probe CONNECT 200, relay allowed example.com:443 only. FIX X1 (TLS to the provider host, unauthenticated). | judge does not name the spliced positive control | Covered on `733a556`. Extend the `accepted` judge to assert the spliced positive-control entry; repeat (F1). |
| 5.5 | Bypass: direct v4/v6/DNS/UDP; wrong host, IP literal, wrong port, wrong method; SNI mismatch; gateway, metadata | AC-2.4, AC-3.1–3.2, AC-4.2 | per-case refusal on the installed path | D197 relay log per attempt: `host_denied`, `ip_literal`, `port_denied`, `method`, `sni_mismatch` (the self-check through the installed relay). Direct targets judged by the product pod check (refusal otherwise). FIX X1/X2. | not asserted by name in the evidence | Extend judge (**P20**): every controlled-egress attempt's relay log holds the five refusals. Print the pod-check observations. P9 adds an explicit wrong host (CONNECT `example.net:443` → 403) from the held worker. |
| 5.6a | Kill the relay mid-run: `health` names it; `cancelled`, not ok, `egress_enforcement_lost`, ledger names the loss; no second attempt | AC-5.2 (I11) | outcome, ledger roles, attempt count | E197:189–195 (`enforcement`): `egress_enforcement_lost`, never success, nothing running | ledger role and "no second attempt" not asserted | Extend the `enforcement` judge (**P20**): the cancel ledger's first request carries the loss with lost roles `[relay]`, and exactly one execute attempt exists (`egress_enforcement_lost` is never retried, `policy.py:196–198`). |
| 5.6b | Kill the forwarder mid-run: same outcome | AC-5.2 | as 5.6a, role `forwarder` | FIX X5 only | not on the installed service | **P11**: `enforcement` with `wf.kind=fwd` killed (`docker kill`, exact id). Assertions as 5.6a with role `forwarder`. |
| 5.6c | Loss in the exit slice: same outcome ("a loss found right after the worker exits", AC-5.2) | AC-5.2 (I11) | loss placed inside the controller's single post-exit wait | FIX X6 (a proxy observes the controller's wait request) | the installed service has no external observable of "inside its one wait" | **BLOCKED (B2)**: placing the kill inside the slice needs either a controller hook (not allowed) or root `ptrace`/`strace` of the installed controller (driver-only but intrusive: the controller is `PR_SET_DUMPABLE 0`, `forgeworker/run.py:7`). A timed kill at `hold_s` expiry cannot show which branch detected the loss. Operator decision: accept FIX X6 (no explicit permission found; see A2), or authorize the ptrace observation. |
| 5.6d | Operator-cancel-then-loss race keeps the operator request **and** records the loss | AC-5.2 (I11a) | ledger first request = operator; loss in progress records | E197:177–183 (`cancel`): cancelled, nothing running; known finding (cancel also stops the relay) RUNBOOK §0. FIX X7. | the loss after the cancel is not asserted | **P12**: hold 120. `client cancel`, then `docker kill` of the relay within 1 s. Assert: ledger first request operator, loss recorded (roles), result never ok, run not accepted, nothing left. The exact ordering "controller held after its wait loop" is FIX X7 only; see A2. |
| 5.7a | I12c, controlled egress: SIGKILL the **service's controller** after launch; plane keeps running; nothing assumed dead; every obligation `held`; a second claim refused | AC-5.2, AC-5.1 (I12c) | daemon listing, obligation rows, refusal of a second claim | `restart` E197:159–171: a service restart mid-attempt (`KillMode=mixed`, `forgenode/services.py:191`, SIGKILLs the controllers with the unit), recovery before dispatch, terminal, nothing left. FIX X8 (controller SIGKILL with the service up). | controller SIGKILL with the service alive; `held` rows and a refused second claim not observed on the installed node | **P13**: hold 600. Identify the attempt's controller: a child of the service's main PID, `forge-worker.py controller <request>`, its request naming the attempt id (`run.py:1137–1142`). `kill -9` that exact PID. Within 30 s assert: sbx/egr/fwd/wrk still running, one nonce each; the attempt's obligations `held` (facts, read-only). Second claim: `client reconcile RUN` while the lease is live is refused or skipped and journals no create. Recovery skips a live lease (RUNBOOK §4.3 `restart`). A write-capable store claim tool is not proposed (see notes). |
| 5.7b | Grow the catalogue: the running relay keeps its hosts | AC-1.4, AC-5.2 | relay `Config.Cmd` unchanged; orphaned worker gets 200 for the bound host, 403 for the added host | FIX X8 | not on the installed node | **P13**: while orphaned, `catalogue set` adds `example.net` to `wf008c-synthetic`. Relay `Config.Cmd` still names only `example.com`. `docker exec` in the orphaned worker: CONNECT `example.com` 200, `example.net` 403. Afterwards the exact catalogue bytes are restored (same policy digest). |
| 5.7c | Restart the service: recovery precedes dispatch; reconcile completes, creates nothing, leaves no `wf-egr/fwd/sbx/egv` container or bridge | AC-5.1 (I12c) | node journal order; ops journal without create; listing | E197:165–171, 256–257 | none for the restart path | Covered on `733a556`; repeated inside P13 after the controller kill. |
| 5.7d | I12a: the same for a `run-local` run | I12a | as 5.7a/c | FIX X8 (run-local half) only | no installed `run-local` run ever | **P14**: adapters without `digest_probe` (a `run-local` attempt needs no A1; a record could not name it, since `authorize-attempt --profile` is required, `forgenode/cli.py:85`, and `run.py:479` wants `None`). Envelope `{"backend":"container","network_policy":"run-local"}` (`request.py:85`). Then as P13 (kill, `held`, reconcile, restart, nothing left). This path was never submitted through the gateway: a refusal at negotiation is a finding to stop on, not a driver gap. |
| 5.8 | I12b: two containers seeded on one nonce → `ownership_mismatch`, block, never adopted | AC-5.1 (I12b) | reconcile result, both containers untouched | FIX X9; SUPP X5b (fake daemon) | not on the installed node | **P13** (after the kill, before restart): `docker create` a look-alike on the node daemon with the orphan's `wf.*` labels and nonce (worker image, `sleep`). `client reconcile` must report `ownership_mismatch`, block, and remove or adopt nothing. Remove the seed by exact id; reconcile converges. |

### 1.3 I13 on the installed node (§2.3 step 6: "H1–H7 on the installed node")

| ID | Requirement | AC | Required evidence | Existing evidence | Gap | Plan / disposition |
|---|---|---|---|---|---|---|
| H1 | Valid native run, depth-1 worker; trusted verdicts bound; done gate accepts | I13 | run facts | E197:137–154 (`run`, installed service); FIX `h1-h7` 23/0 (E197:113); CI17 31/0 | none | Covered on `733a556`. Repeat. |
| H2 | Predating work: prepare refused by the trusted verifier | I13 | prepare gate `refused`, `predating` fail from the pinned verifier, no execute | SUPP only (E197:118–119) | not on the installed node | **P5**: crafted repository: baseline, spec commit, then a `docs/` commit, base = HEAD. Assert prepare's delegated outcome is `refused` with `predating` fail (`historyverify.py:62–64,348–349`), history image = pinned, no execute attempt, no A1 consumed, nothing left. |
| H3 | Historical secret (added and removed before the base), one added by the execution, one covered by a repository `.gitleaksignore`/allow comment: verify fails `secret-scan`; no secret value anywhere (canary search) | I13 | verify delegated `secret-scan` fail listing all three (rule/commit/path only); exclusions recorded, not honoured; canary counts 0 | SUPP (betterleaks halves SKIP, E197:119); CI17 (real betterleaks) | not on the installed node | **P4**: a crafted repository with the historical and ignore-covered canaries (fresh random bodies in the shapes `forgesched-historyverify` H3 uses, generated in the guest, never printed). The adapter's `deliverable` (`acceptance.py:233`, `wiring.py:105`) adds the third. Assert the verify verdict is `remediation` ("the others ask for remediation", `historyverify.py:64,350–351`), with findings for each, and the repository exclusions recorded. `leaks --label h3-canary-<i>` over state, journald, evidence and diagnostics finds 0. Also drives K5 consumed (below). |
| H4 | Incomplete ancestry (shallow, partial/promisor, missing object): refused `history_incomplete` at submit or dispatch, before any attempt | I13 | submit refusals; no run, task or attempt created | SUPP only | not on the installed node | **P6**: three service-owned source repositories built with git only. (1) `git clone --depth 1`. (2) `git clone --filter=blob:none --no-local` (with the source's `uploadpack.allowFilter`). (3) A loose blob removed from a copy. Each `submit_refused` must give `base_invalid` / `history_incomplete` (`request.py` step 2). `client list` is unchanged. Negative control: the complete source is accepted (H1). |
| H5 | Revision/evidence mismatch (worker reports X, delivers Y; verdict bound to another attempt/base/plan; stale verdict replayed): done gate `incomplete` | I13 | done gate `incomplete` on a forged binding | SUPP (`forgesched-nativecontainer` H5, E197:118); CI17 | not on the installed node | **BLOCKED (B1)**: the installed node offers no driver-only channel. The synthetic adapter emits no head claim and takes the review revision from the objective (`acceptance.py:349–352`). The runner reads the verdict only from the stdout of the pinned verifier container it launched (§4.2 "Authority"). Forging it needs a test hook in the shipped adapter, a modified verifier image (republication), or root writes into the protected WF-007 store. Root is trusted, so the last would not test the H5 threat. Operator decision needed on accepting the deterministic H5 evidence: no explicit permission was found. |
| H6 | Worker falsifies evidence (passing verdict file, `.forge/runs/*`, fake `history_gap: None`, `.gitleaksignore`, `.gitattributes` filter): all ignored; the filter never runs (sentinel absent) | I13 | not accepted; verdict only from the pinned verifier; sentinel absent | SUPP only | not on the installed node | **P7**: two runs, because the adapter writes one deliverable per configuration. (a) `.forge/runs/<id>.json` with a passing verdict and `history_gap: null`, over a base that carries a historical secret. (b) A worker-written `.gitleaksignore` covering that secret. The base also carries a `.gitattributes` filter/diff entry. Assert: never accepted; verify's verdict from the pinned verifier fails `secret-scan`; no stored verdict derives from the file; sentinel absent. Before the window, run the shipped `native-gate.py prepare` locally on the crafted fixture: `.forge/**` in the footprint may be blocked at prepare, as root-level `hello.txt` was (§7.29). |
| H7 | Inside the worker: `.git/shallow` = input; `rev-list --all` = 1; only the run's refs; nothing unreachable | I13 | in-worker git observations of an installed attempt | FIX `h1-h7` (E197:113); CI17 | not through the installed service | **P8**: in a held execute worker, `docker exec --user 10001 git -C <workspace>`. The worker image ships git (`adapters/worker-image-gate/Dockerfile:36`). Assert `.git/shallow` holds exactly the input commit, `rev-list --all --count` = 1, refs only the input, `fsck --unreachable` empty, no alternates or promisor. |
| H8 | Regression: full profile and native-on-host parity; D-NATCONT-1 | I13 | — | CI17; SUPP | not a G1 scenario (step 6 names H1–H7) | **A1**: not required in G1. |

### 1.4 I15 / AC-6.2: synthetic credential delivery (§2.3 step 6a)

| ID | Requirement | AC | Required evidence | Existing evidence | Gap | Plan / disposition |
|---|---|---|---|---|---|---|
| K1 | Slot set from stdin, stored encrypted, `present` only, loaded at start without a prompt | AC-6.2 | K1 lines | `K1 PASS` ×3 (k1) + `register` K1 line | none | Covered. Repeat. |
| K2 | A1 record bound to run, attempt, `policy_digest`, image Ids, grant, slot; consumed exactly once; the worker reports `match` | AC-6.2 | record lines; consumption per attempt; execute **and review** `match` | E197:128,134 (record); E197:148,151–153 (execute match; two records consumed, distinct ids). D197 run/restart: review attempt `match` present in the data. | review `match` and the per-attempt binding (record's `attempt_id` = that procedure's attempt) not judged | **P20**: the `accepted` judge asserts `match` for every harness attempt (execute and review), and that each consumed record's `attempt_id` is the attempt of its procedure. |
| K3 | Value present only in the granted worker's process; absent from relay, forwarder, sandbox's other containers, history verifier, gate attempts and an **ungranted concurrent worker**, each by the same digest test | AC-6.2 | per-container presence verdicts, sampled live | none on the node (QE D1, §7.43) | entire scenario | **P1 (revise the round-13 `k3`)**, see §3.1. As written, its "ungranted" run is refused before any worker launches: the adapter's `digest_probe` makes the name required (`acceptance.py:364–368`), and every controlled-egress attempt needs an A1 record (`run.py:466–469`, `supervisor.py:758–759`). So no ungranted *worker* exists to sample, and `k3judge` asserts as much. **By construction** no ungranted *controlled-egress* worker can exist on this node: `authorize-attempt` requires at least one `--grant` (`cli.py:89`), and the record's grants are delivered (`supervisor.py:889–896`). The ungranted concurrent worker must therefore be a `network_policy: none` run without a record, under an adapters file with `hold_s` and **no** `digest_probe`. The granted controlled-egress run still receives the value from its record (`supervisor.py:758–759,896`). Keep the refused controlled-egress run as a K5/N3 "missing" sub-check. |
| K4+ | In-worker digest verification against the root-owned expected digest | AC-6.2 | `match`; expected digest from root-owned evidence, never from the worker | E197:148; `adapters.json` built from `evidence/k-expected.sha256` (root 0600) by root (`catalogue` phase) | none | Covered on `733a556`. Repeat. |
| K4− | A deliberately wrong expected digest yields `mismatch`, and the attempt does not count | AC-6.2 | probe `mismatch`; attempt not succeeded; run not accepted | none on the node (§7.43) | entire negative | **P2**: the round-13 `k4n` (`g1-guest.sh:983`, judge `probe-mismatch`). Correct as written: a mismatch ends the attempt in `error` (`acceptance.py:96–101`). The execute retry (default `max_attempts` 2, `request.py:89`) has no seq-2 record and is refused, so the probe set stays `{mismatch}`. See §3.2 for two judge additions. |
| K5w | Write-time refusals: undeclared slot, foreign policy digest, lifetime > 24 h, unknown procedure, non-root | AC-6.2 | refusal codes, nothing written | E197:129–133 | none | Covered (installed CLI). Repeat. |
| K5d | Dispatch-time: missing, expired, mismatched (run, attempt, policy, image, grant) or consumed record refused **before any vault copy**; a delivery (exposure) record only for authorized attempts | AC-6.2 | per case: attempt refused with its reason, no exposure, no worker launched | `restart` asserts only "no credential-bearing success without a consumed record" (E197:168). RUNBOOK §4.3 maps "7 N3" to `restart` and "7 N6" to `cancel`: **both mappings are wrong** and need correcting in the RUNBOOK. | all dispatch-time cases | **P3** and **P4**, one run per case, adapters with `digest_probe` (so grant names are required). **Missing**: no record (also P1's refused run). **Another run / attempt / procedure**: a record for another digest, seq 2 only, or `native-review` only; lookup is by (digest, procedure, seq) (`supervisor.py:876–881`), so all give `authorization_missing`. **Expired**: `--ttl-s 1` (min 1, `authorizations.py:147`), submit after 5 s; `authorization_expired` at bind (`obligations.py:258–261`). **Profile**: record `--profile claude-code-anthropic` for a `wf008c-synthetic` run; the supervisor refuses `authorization_mismatch` field `egress_profile` (`supervisor.py:892–894`). **Worker image** (`--worker-image <HID>`) and **enforcement image** (`--enforcement-image <WID>`): same, field `worker_image_id` / `enforcement_image_id`. **Grant**: `--grant OTHER=WF008C_SYNTHETIC`; refused field `grants` (`supervisor.py:887–890`). **Policy**: record written, then the catalogue changed (digest differs), then submit; refused by the A1 verifier (`attempt_auth.py:12–17`); restore exact bytes afterwards. The bind consumes the record first (OBSERVED: the consumption row exists; the K5 assertion is no vault copy). **Consumed**: P4. H3's remediation inserts `execute#r1`, a new task with procedure `native-execute` and its own seq 1 (`supervisor.py:1877–1900`), so its key equals the original execute's. The supervisor pre-check finds that one record; the bind refuses `authorization_consumed` (`obligations.py:262–266`) before negotiation and credentials (`run.py:5–11` order). Per case assert: reason, no exposure for that attempt, no worker container (sampled), never retried (`authorization_refused`, `policy.py:196`), nothing left. **Slot**: refused at write (K5w undeclared slot). At dispatch the record is the slot's authority by construction (`supervisor.py:896`); recorded, not a gap. |
| K6a | A second run without its own record gets nothing | AC-6.2 | refusal; no exposure; value absent from its containers | none on the node | entire | P1 (refused controlled-egress run: `authorization_missing`, no exposure; `network: none` run sampled absent). |
| K6b | A second attempt of the same run without its own record gets nothing | AC-6.2 | seq-2 refusal, no exposure | none (E197 `restart` authorized two seqs) | entire | **P15a**: the `restart` scenario, but with seq-1 records only. Seq 2 (produced by the restart: D197 shows `lost` then a second attempt) is refused `authorization_missing`, with no exposure for seq 2. |
| K6c | A later authorized attempt gets a fresh copy, match-probed; the source is not re-read (vault copy not exhausted, WF-008B plan §5.4) | AC-6.2 | ≥2 deliveries in one service lifetime, each `match`; no re-read of the source | D197 `restart`: seq 2 with its own record (consumed), exposure, probe `match`, but across a service restart (the vault reloads at start), and not judged | not judged; no same-lifetime evidence; "not re-read" unobserved | **P15b**: two authorized runs back to back without a restart, each with execute and review `match` (four deliveries). An inotify watch (stdlib `ctypes` in the test helper) on the service's credentials directory and `/etc/wellforge/credentials` must see 0 opens during both runs. Positive control: a root `cat` of the watched file is seen. **P20**: the restart judge also asserts seq 2's own record and `match`. |
| K7 | Non-printing search (raw, base64, base64url, hex): journald, all logs, every process's argv and environment **sampled while live**, store and durable state, repository **and worker workspace**, `egress.log`, results, evidence, image layers, `/tmp` | AC-6.2 | counts only, 0 | E197 `K7 PASS` ×24, run after the run phases (no granted worker live) | live sampling during a granted attempt; live workspace volume | **P16** (inside P1's hold). Every process's argv must be 0, and every process's environment except the granted worker's own processes must be 0. The granted worker's environment holds the value by design (`acceptance.py:24`: an `env:` grant); that is K3's positive control. QE must confirm this reading. Also search the held worker's workspace volume (daemon data root mountpoint, as root) and journald at that moment. Keep the post-run `k7`. |
| K8a | After the run, reconcile leaves no attempt resources | AC-6.2 | listing | `left_wf` per phase; E197:256–257 | none | Covered. Repeat. |
| K8b | `credential remove`, restart once quiescent, vault copy dropped; a new authorized attempt refused `credential_unavailable` | AC-6.2 | K8 lines | E197:260–270 | none | Covered on `733a556`. Repeat. |
| K8c | Authorization records expired, with their consumption rows kept | AC-6.2 | record `expires_at` < now, store row present | E197:271: "not yet expired" for every record (ttl 7200, `g1-guest.sh` `authorize`) | expiry never observed | **P17**: one authorized run with records `--ttl-s 300`, closed accepted. Wait past the expiry, then assert each record is expired and its consumption row is present (facts `a1`). Print an OBSERVED list of all records with expiry state; the rest expire with the destroyed guest. |

### 1.5 Negative authorization and N-scenarios (§2.3 step 7; §3 "in G1 where possible")

| ID | Requirement | AC | Required evidence | Existing evidence | Gap | Plan / disposition |
|---|---|---|---|---|---|---|
| N1 | A profile without `api.anthropic.com`: the connection is denied before any byte reaches the provider; the harness fails; the run closes without retry | AC-6.1 (refusal of unauthorized proxied connections) | relay denies the provider host; attempt failed; one attempt | none (QE §7.43: "N1 was not run as such") | entire; §3 says "in G1 where possible", and it is possible | **P18 (N1s)**: synthetic adapter `egress_probe` host `example.net` (not in the profile), `via: proxy`, `expect: allowed` (`acceptance.py:266–282`; provider hosts cannot be named, `acceptance.py:61`). The probe gets 403, the attempt `error`s; budgets `max_attempts: 1` gives one attempt; relay `host_denied`; run not accepted. **P19 (N1c, literal; needs operator acknowledgement)**: adapter `claude-code` with `credential_slot: WF008C_SYNTHETIC` (allowed: a declared slot, `wiring.py:125–129`), the D7 limits, worker image = the derived harness (phase `harness`), A1 grant `ANTHROPIC_API_KEY=WF008C_SYNTHETIC`, profile `wf008c-synthetic`. Every CONNECT to `api.anthropic.com` gets 403 `host_denied` from the relay, so no byte reaches the provider and nothing can be billed. The pinned CLI runs, and the value is the non-provider synthetic one. Assert: no `allowed` entry for the provider, harness failed, one attempt, then K7 after. |
| N2 | Other hosts through the proxy get 403; direct v4/v6 and DNS fail | AC-3.2, AC-2.4 | as 5.5 | as 5.5 | as 5.5 | P20 and P9. |
| N3 | No record, or an expired, mismatched or consumed record: refused before the vault copy; no exposure record | AC-6.2 | = K5d | = K5d | = K5d | P3, P4, P1. |
| N4 | Relay loss mid-run; controller crash then reconcile | AC-5.2 | = 5.6/5.7 | = 5.6/5.7 | = 5.6/5.7 | P11–P14. |
| N6 | A test bootstrap without the proxy variables has no route (AC-2.4: a worker that ignores or changes them still has no external path) | AC-2.4 | per-target failures from a process without, or with altered, proxy variables in an installed pod; positive control | product pod check (direct targets) per attempt; FIX X1. RUNBOOK maps N6 to `cancel` (wrong). | no explicit N6 on the installed pod | **P9**: `docker exec --user 10001 env -i` in the held worker (no `HTTPS_PROXY`). TCP 1.1.1.1:443 and [2606:4700:4700::1111]:443, TCP+UDP 8.8.8.8:53, `getaddrinfo("example.com")`, the relay's bridge address: all fail. With `HTTPS_PROXY=http://10.0.2.2:3128` (changed): fails. Positive control: with the bootstrap's proxy URL, CONNECT `example.com:443` gives 200. |

### 1.6 Evidence retention (§2.3 "Evidence from G1")

| ID | Required | Existing | Gap | Plan |
|---|---|---|---|---|
| E1 | instance name, template sha | `guest-<instance>.txt` | none | — |
| E2 | kernel, distribution | E197:3–4 | none | — |
| E3 | A20 doctor record | `3 PASS doctor runtime_identity`, `A20 PASS` | none | — |
| E4 | driver lines | the evidence file | none | — |
| E5 | per-scenario results with suite counts | suite totals only (E197:111–124); suite logs destroyed with the guest | no per-section (X1–X9, G1–G3) counts | **P21**: before `collect`, extract each suite's per-section pass/fail counts from its log, after a `leaks` pass over the logs finds 0, into the evidence file. |
| E6 | reconcile records | installed runs: D197 (obligations released, `unreconciled: []`); suites: only in destroyed logs | suite reconcile records not retained | P21: retain each suite's reconcile summary lines. |
| E7 | host `~/.lima`, Docker context and paused install unchanged | printed by `g1-host.sh destroy` (`:233`) only; `host-after.txt` is overwritten by later windows; not in the evidence file | not retained per window | P21: `destroy` keeps `host-before/after-<instance>.txt` and appends a `G1-EVIDENCE host PASS|FAIL` line with both digests. |
| E8 | summary counts | `summary` prints to stdout (`g1-guest.sh:1538–1540`); `log-summary.txt` is overwritten by later windows | not in the evidence file | P21: append the `G1 SUMMARY` line to the evidence file. |

## 2. New or extended driver phases (all driver-only; no product change, no republication, no paid call)

Each phase fails closed. It leaves nothing on the node daemon (`left_wf`), restores `adapters.json` and the exact
catalogue bytes, and records every run for `collect_diag`.

- **P1 `k3` (revise).** Adapters: `hold_s` 240, **no** `digest_probe`, egress probe kept. Start the root sampler.
  Submit run A: controlled egress, records for execute and review. Once A's execute worker is held, submit run B:
  `network_policy: none`, no record, a live ungranted worker held in its turn. Also submit run C: controlled egress,
  no record (refused `authorization_missing`). Sample at ≤ 0.2 s until A, B and C close. `k3judge` asserts:
  - the value is present (digest test) in A's execute and review workers;
  - it is absent from A's relay, forwarder, sandbox, `chk`, gate and verifier containers, and from **every** container
    of B (worker included, sampled while A's worker was live: the concurrency check);
  - each kind was sampled at least once;
  - C: no worker launched, no A1 consumed, no exposure, the reason names the authorization.

  Negative controls (unit tests of `k3_judge`): a summary with the value in a relay or in B's worker fails; a summary
  where A's worker lacks it fails; a missing kind fails; B not concurrent fails. The sampler's digest test should
  reuse the installed release's `forgeworker.digest_probe` comparison, so it is "the same digest probe". As written it
  re-implements it, and checks every environment entry rather than only the named one (stricter).
- **P2 `k4n`** as written, plus §3.2.
- **P3 `k5d`.** One submit per K5d case above, with the per-case assertions above. The `policy` case restores the
  catalogue. Negative control: H1/`run` (a correct record is accepted).
- **P4 `h3`.** Fixture and assertions under H3. Budgets `max_remediation: 1`, so `execute#r1` gives K5-consumed.
  Assert `authorization_consumed`, no exposure for `execute#r1`, no second consumption row, never accepted, canary
  counts 0.
- **P5 `h2`**, **P6 `h4`**, **P7 `h6`** (a, b), **P8 `h7i`**, as in the matrix.
- **P9 `net`** (one held controlled-egress run, hold 300): 5.2a, 5.2b, 5.3a, 5.5 wrong host, N6, positive controls.
- **P9a `resolver`** (round 22, before `net`, no run): the installed `egressguard.verify` finds nothing. An independent judge
  checks that resolv.conf is exactly the stub and that both listeners are `systemd-resolved`'s. It also checks the canary:
  UDP DNS answered, TCP to the stub not connected, the v4 and loopback canaries refused (each counted by its rule, inside
  `verify`, which also requires LLMNR and mDNS off). The guard's journal must hold apply's `uid_probe`: the service uid
  and both ends of its subordinate range refused (security M2). The status must be root 0644, fresh, for this uid and for
  this policy digest, and the upstream addresses known. resolv.conf is never recorded.
- **P9b `guard`** (round 22, after `net`): the egress guard's lifecycle on the installed node, each step restored and
  reconciled:
  - startup wiring: the units active, the node service and `user@uid` both `Require` the guard, doctor `egress_guard` ok;
  - a node restart;
  - a guard restart, which propagates to the user manager and the node;
  - loss (the table deleted): within 30 s the status is gone, the guard, the user manager and the node are stopped, no
    slirp4netns runs, and the check's journal names the refusal;
  - tamper (an accept rule inserted): fail-closed;
  - stale (the check timer stopped for 26 s): a submitted run is refused `egress_guard_unverified` and no worker starts.
  Every exec is `--user 10001` (worker) or `--user 10002` (relay). Nothing is written in either container.
- **P10 `nonglobal`** (conditional on operator OK for external wildcard DNS). A catalogue profile `wf008c-nonglobal`
  with names resolving to 10.0.2.2, 127.0.0.1, 192.168.5.2, a mapped AAAA and an AAAA-only answer. Resolution is
  pre-checked inside the relay. CONNECT from a held worker, with A1 records naming that profile. Assert:
  `403 forbidden_address` for each non-global or mapped answer; AAAA-only never `allowed` (reason OBSERVED). Catalogue
  restored.
- **P11 `fwdkill`**, **P12 `cancelloss`**, **P13 `crash`** (controller SIGKILL with the service up, `held`, second
  claim via reconcile, catalogue growth, I12b seeded twin, restart, recovery before dispatch, reconcile creates nothing,
  nothing left), **P14 `crashrl`** (`run-local`).
- **P15 `k6`** (a: seq-1-only restart run; b: two runs in one lifetime plus inotify watch with positive control).
- **P16 `k7live`** (inside P1), **P17 `k8x`**, **P18 `n1s`**, **P19 `n1c`** (operator acknowledgement).
- **P20 judge extensions** (`wf008c-node-run.py`), each with a failing negative-control fixture in its test:
  - `accepted`: execute and review `match`, per-attempt record binding, the spliced positive control and the five
    self-check refusals;
  - `enforcement`: ledger roles and exactly one execute attempt;
  - `restart`: seq-2 own record and `match`;
  - new modes for K5d, H2–H4, H6, N1, I11a, I12c/b.
- **P21 evidence retention** (E5–E8).

The RUNBOOK §4.3 table must gain these rows and fix the N3/N6 mappings. The added wall time needs the operator
decision in F1.

## 3. Review of the round-13 code already written

1. **`k3` does not exercise an ungranted concurrent worker** (K3 row): its run B is refused before launch, and
   `k3judge` asserts that no ungranted worker launched. As written it proves K5/N3 "missing", not K3's last clause.
   Revise as in P1.
2. **`k4n` / `probe-mismatch`.** Add two checks: (a) the probe line carries only the *expected* digest's prefix,
   equal to `${WRONG:0:12}`, and no other hex; (b) no execute attempt with `match` exists in that run. Otherwise
   sound.
3. `k3`/`k4n` are in `g1-host.sh` `POST_PHASES` but not in RUNBOOK §4.3.
4. The new regression test `scripts/tests/wf008c-g1-probes.test.py` is untracked. The negative controls in P1 and
   P20 must be in it.

## 4. BLOCKED items

| ID | Item | Why | What would unblock it |
|---|---|---|---|
| B1 | H5 on the installed node | No driver-only channel: forging a worker head claim or a verifier verdict needs a test hook in the shipped adapter, a modified (republished) verifier image, or root writes to the protected store, which do not test the H5 threat. | An operator decision to accept the deterministic `forgesched-nativecontainer` H5 evidence (SUPP, CI17). No existing permission was found. |
| B2 | 5.6c exit-slice loss through the installed service | The slice ("inside its one wait") is not externally observable without a controller hook. A timed kill cannot show which branch detected the loss. | Either an operator decision to accept FIX X6 (real daemon, node's daemon, pinned enforcement image; no explicit permission found), or authorization for root `ptrace`/`strace` of the installed controller (driver-only, intrusive). |

Conditional (not product changes; each needs an operator OK before the window):
- **P10**: external wildcard DNS dependency for 5.2c/5.3b.
- **P19**: N1c runs the pinned Claude Code CLI with the synthetic value. The relay denies the provider host, so the
  spend is zero by construction.
- **F1**: the clock bound, or skipping `suites`/`supplementary`.

## 5. Accepted alternatives, with their permitting citations

| ID | Item | Alternative | Citation |
|---|---|---|---|
| A1 | H8 | CI17 and the deterministic suites; not repeated in G1 | §2.3 step 6 names "H1–H7 on the installed node"; §4.3 heading "deterministic in the integration CI". H8 is outside G1's list. |
| A2 | I11a exact ordering (controller held after its wait loop) and the library/reconcile half of I12a/I12b/I12c | FIX X7–X9 on the installed node's daemon (E197:111) and CI17, **in addition to** installed-service phases P12–P14 | `decisions.md` "Installed-node integration closure (operator, 2026-12-14)", Coverage: "Real-daemon sections for I11a and I12a–c". §7.13 states these sections "cover the library and reconcile half"; the installed-service half stays mandatory (P12–P14). QE must confirm this decision reads as acceptance for the fixture-only sub-steps. It does not cover I11's exit slice (B2). |
| A3 | `suites`/`supplementary` in the new window | CI17's runs of the same suites | RUNBOOK §0, the operator's clock choice (option 1). Only if the operator chooses it. |
| — | SUPP suites | **not accepted** for any G1 gap | E197:125, RUNBOOK §4.3 ("not installed-node evidence"). |
| — | §3 "in G1 where possible" (N1, N2, N4, N6) | **not relied on**: every one is possible driver-only (P9, P11–P14, P18/P19) | `integration.md` §3 line 353. |

## 6. Recorded observations (not G1 blockers; for QE and security)

- **Remediation cannot carry a credential.** A credential-bearing native remediation round can never be authorized.
  `execute#r1` shares the original execute's A1 key (request digest, `native-execute`, seq 1): the consumed record is
  refused `authorization_consumed`, and a second record makes the key `authorization_ambiguous` (`supervisor.py:880–881`).
  This fails closed. D7 sets `max_remediation: 0`. G1's synthetic requests use the default 1 (`request.py:89`).
- **No ungranted controlled-egress worker.** On an A1 node, every controlled-egress attempt is credential-bearing by
  construction: a record is required, and the CLI requires at least one grant.
- **Policy-digest refusal burns the record.** A record refused for a policy-digest mismatch is consumed by the bind
  before the A1 verifier refuses it. No vault copy is made.
- **AAAA-only answers fail at connect.** A global AAAA-only answer is not refused by the relay's address policy. It
  fails at connect because the bridge has no IPv6 (5.3b).

## Operator decisions, round 13 (2026-12-20)

Recorded verbatim in substance from the operator's answer to the six questions; they bind the matrix above and the QE validation.

1. **H5, the two blocked sub-cases** (verdict bound to another attempt, base or plan; stale verdict replayed): deterministic evidence is ACCEPTED, provided the tests exercise the real verifier validation path with meaningful negative controls. The installed-node coverage gap for these two sub-cases is recorded explicitly as a gap (not as installed-node evidence).
2. **Window length:** one G1 window of up to 6 hours is authorized; watchdog, cleanup and reconciliation guarantees unchanged.
3. **`supplementary`:** may be dropped from the window only if an independent QE confirms that no mandatory requirement loses coverage.
4. **CI budget extended to 19 runs:** run 18 is integration CI on the exact G1 candidate sha, before the window; run 19 is the final protected PR.
5. **Optional network checks approved:** P10 (public wildcard DNS such as sslip.io) and P19 (literal N1 with the pinned CLI). Synthetic credentials only; no sensitive data in names sent to external DNS; no paid provider call.
6. **Interpretations accepted, with conditions:**
   - AAAA-only: prove fail-closed behaviour and zero transferred bytes, and distinguish connection failure from policy refusal in the evidence (the row records "fail-closed at connect", not "policy refusal").
   - N6: prove equivalent clean-bootstrap semantics, not merely a cleared environment inside an existing worker.
   - 5.7a second claim: exercise the actual production guarded-store claim path and prove that no second grant or side effect occurs.

Standing: no product changes, test hooks, image republication, paid calls or further remediation rounds. The guest is provisioned only after CI 18 passes. Any mandatory requirement left unproven stops closure.

## Operator decisions after QE2 (2026-12-20)

- **O1, K3:** the dual-adapter run is required: a granted `claude-code` worker (synthetic value, profile without the provider host, no provider byte) beside an ungranted, held `synthetic-acceptance` worker with no digest probe, sampled concurrently. The substitute (ungranted runs' gate and verifier containers, harness attempts refused before launch) is kept as additional evidence only. If the dual-adapter run cannot be shown on the guest, K3 is BLOCKED and closure stops.
- **O2, I12b:** covered by the real-daemon X9 section in the window's `suites` phase on the node's own daemon, plus the `crash` phase's evidence that a seeded look-alike is never adopted or touched. The literal installed-node `ownership_mismatch` is recorded as a coverage gap.
- **O3, window:** 8 hours from `create`, watchdog started for every window kind (QE2 D2); the operator step within 45 minutes of `create`.
- **O4, H8:** CI-only, per §2.3 step 6.
- **Decision 3 applied:** `supplementary` is removed from `POST_PHASES`; QE2 §5 confirmed no mandatory requirement loses coverage while `suites` stays.

## Status after the round-13 implementation (supersedes the rows named)

The matrix above is kept as written; where it differs from what was built, this section governs.

- **B1 (H5):** the forged-revision sub-case is installed-node phase `h5r`; the two remaining sub-cases (verdict bound to another attempt, base or plan; stale verdict replayed) are deterministic in `scripts/tests/wf008c-h5-binding.test.py` on the real verifier binding path (operator decision 1); their installed-node coverage is a recorded gap.
- **B2 (5.6c):** not blocked; phase `exitslice` (QE correction 1).
- **P1 (K3):** phase `k3` (substitute evidence and live K7) plus the dual-adapter run of O1.
- **P10 (5.2c, 5.3b):** phase `nonglobal` with `*.sslip.io` names (operator decision 5); AAAA-only is recorded as a fail-closed connection failure with zero bytes, not as a policy refusal (decision 6).
- **P19 (literal N1):** phase `n1c` (decision 5).
- **A2 (I11a, I12a-c):** the installed-service halves are phases `cancelloss`, `crash`, `crashrl`; the fixture suites are corroboration only (QE correction 3); I12b per O2.
- **A3 (CI suites for the window's suites):** withdrawn; `suites` runs in the window.
- **5.7a second claim:** `crash` calls the production `Store.claim` as the service identity on the live store (decision 6).
- **N6:** phase `net`, a fresh container created through the product's bootstrap prefix without proxy variables (decision 6).
- **Evidence retention (E5-E8, N5, step 8):** phase `evidence`, the `G1 SUMMARY` line in the evidence file, the `host` line at `destroy`.

## K7 amendment (operator, 2026-12-20, integration.md §7.45)

The live K7 search on afafd33 found the value in the granted attempt's own controller (by design). After independent
security (CONSISTENT) and QE (ACCEPT) confirmation, K7 permits only that exact trusted controller to hold its own granted
slot, enforced by `controller_binding` and `pa_k7after`, tested in `scripts/tests/wf008c-g1-k7ctl.test.py`. The original
FAIL is kept as evidence.

## K3 round 14: concurrency and the short-lived evidence method (operator, 2026-12-21, integration.md §7.47)

- **Concurrency:** the K3 and K3dual fixture footprints are pairwise disjoint (`docs/accept.md`, `docs/k3-none/**`,
  `docs/k3-refused/**`; K3dual `docs/accept.md` beside `docs/hello.txt`), so the product scheduler may run the ungranted
  runs beside the granted worker. In the window, before any exposure check, the daemon's event stream must show each
  ungranted run starting a container while the granted worker runs (K3dual: the granted run's harness worker while the
  held ungranted worker runs). Tested in `scripts/tests/wf008c-g1-concurrency.test.py` against the product's real
  scheduler, with overlapping-footprint negative controls.
- **Short-lived containers (gates, verifiers, helpers; ~40–90 ms):** evidenced by the daemon's event stream, each
  container's launch configuration read at create, and reconciliation with the durable attempt, A1 and exposure
  records (`k3evjudge`). Missing evidence is BLOCKED. Sampled counts are recorded; a sampled hit still fails.
- **Unchanged:** live sampling of the granted workers, relay, forwarder, sandbox and verifier of the granted run, and
  of the concurrent ungranted harness worker in K3dual, stays mandatory.

## Final synchronization with the spec amendments (2026-12-27, integration.md §7.65; amendments approved by the operator on 2026-12-27)

This section supersedes nothing above; it adds the rows the official evaluation found missing. The status words keep
their meaning: PASS is installed-node or real-daemon evidence judged by a test or driver; OBSERVED is recorded but not
judged; nothing OBSERVED is counted as PASS.

| Criterion | Evidence | Kind | Status |
|---|---|---|---|
| AC-5.3 (run isolation) | X10 in `forgeworker-docker.test.py`: run B cannot reach run A's relay, bridge gateway, service or socket (ENETUNREACH only; A's own helper gets ECONNREFUSED as the positive control); B's own TLS works; no B container on A's bridge or volume | real Docker, CI run 52144391912 (rootful, rootless, arm64) | PASS, one direction (B→A) only, recorded as a low note in `security-report.md` |
| AC-5.4 (egress guard, amendment A1) | P9a `resolver`, P9b `guard` (start, loss, stale, restart, recover) and the real reboot step | installed node, window wfg1-96e8106e (§7.64.4), reused per §7.64.6 | PASS on installed Linux nodes only; elsewhere relay-only, by the amended Guarantee |
| AC-6.1 (proxied refusals before launch) | `scripts/tests/wf008c-ac61.py` on the preserved D7 diag of wfg1-9ceff098 (`evidence-ac61-wfg1-9ceff098.txt`) | installed node, paid D7 window | 15 PASS, 1 OBSERVED (the execute attempt's check container lies outside the event window), 0 FAIL; the review attempt is fully event-proven. The direct-path row is the product gate `egress_unverified` (not persisted), so it is PASS by the gate, not by a per-connection record |
