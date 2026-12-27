# WF-008C decisions

## Maintainer decisions (2026-12-11, design approval)

- **D1:** use option A: a loopback-only pod, a trusted forwarder, a private Unix socket, and a per-run relay that is the
  only component with external connectivity.
  - No host firewall and no privileged enforcement.
  - **Amended 2026-12-22 (operator decision, after the G1 5.2b finding, integration.md §7.54-§7.56):** a dedicated,
    guest-local network enforcement control managed by the WellForge installer is permitted: the Linux egress guard
    (`forgenode/egressguard.py`, nftables table `inet wellforge_egress_guard`, root). It drops every non-global
    destination of the service identity's sockets (its uid and subordinate uids) and every local address of the node,
    independently of the relay, with one verified exception (the guest's stub resolver 127.0.0.53:53, UDP only, with
    LLMNR and mDNS off through the guard's own systemd-resolved drop-in). It is verified at start, every 5 s and after
    restart, by refusals each counted by its own rule (and at apply by probes sent as the service uid and its
    subordinate range), including its own boot wiring (enabled, required by the user manager and the node), and fails
    closed. The non-global set is the relay's tables plus a guard-only remainder of IANA's `2001::/23` (what the relay
    refuses through `is_global`). AF_VSOCK is outside IP: containers are kept from it by Docker's default seccomp
    profile, probed in G1; the node service is address-family restricted, and dockerd and slirp4netns (outside a
    container) are an accepted residual. The
    host firewall (the Mac's) is still never modified. Lima `networkOpts.hostLoopback: false` is defense in depth only,
    not the fix. The relay's own address policy is unchanged, and every original finding is kept.
  - Proxy variables are never the boundary.
- **D2:** a minimal stdlib CONNECT relay. Its requirements:
  - strict, bounded parsing;
  - port 443 only;
  - the ClientHello SNI must equal the host, and missing SNI or ECH is refused;
  - every resource bounded;
  - one resolution, and the connection goes only to a validated address;
  - IPv6 translation forms refused;
  - no TLS interception;
  - no secrets in logs.

  It needs adversarial, resource-exhaustion and targeted mutation tests. **Stop rule:** if substantial protocol
  machinery becomes necessary, reconsider a mature component.
- **D3:** controlled-egress v1. `allowlist` stays fail-closed and is never reinterpreted. Destinations are exact FQDNs,
  port 443, a bounded count, no wildcards and no IP literals. There is no downgrade path.
- **D4:** a protected node catalogue with named profiles. The snapshot and its digest are bound to the request, run,
  attempt, relay configuration, resources and evidence.
  - The verifier is trusted. An untrusted boolean or a self-test the worker produced is never enough.
  - Credentials are refused before delivery when enforcement is not established.
  - The autonomous gate stays fail-closed.
- **D5:** Linux CI on rootful and rootless dockerd is approved. The disposable Lima instance is approved in principle,
  but the window is separate: no instance now, and no change to the WF-008B node. Do not reuse evidence across
  topologies.
- **D6:** accepted residuals:
  - data sent to an authorized destination;
  - misuse of a granted credential;
  - CONNECT plus SNI cannot establish the application-level destination.

  Domain fronting is a documented limitation. The narrowest model-provider set is used, and there are no broad CDN
  profiles for convenience.
- **D7:** a real isolated harness run is mandatory before done, in a separate authorization window. The image
  definition may be prepared now, but not built or published. No credentials and no paid calls.

## Implementation decisions

- **Two new error codes** (`egress_not_authorized`, `egress_enforcement_lost`), added to WF-008A plan §5.4. Everything
  else reuses existing codes.
  - Why: the closed set is pinned, and the egress failures map onto existing classes.
  - Where: errors.py, and specs/20261207-workspace-isolation/plan.md §5.4.
- **The catalogue is `egress.json` in the node state directory**, read under the same `fs` owner checks as `node.json`.
  *Superseded* by I1 as revised by the maintainer on 2026-12-12 (`integration.md` §1): the catalogue is `<etc>/egress.json`,
  root 0644, in the root-owned configuration tree, never in service state (spec amendment A2).
  - Why: it is the protected, node-owned location WF-008A already trusts. The WF-008B deployment-contract location is
    an integration decision (T8).
  - Where: egress.py.
- **The relay and forwarder use a separate verified ENFORCEMENT image (`adapters/egress-image`), at uid 10002.**
  Superseded: the first plan used the worker image's Python (design review, finding 1).
  - Why: a worker image carries untrusted build-time dependencies that could replace the standard library the relay
    runs on. The enforcement image is verified with `images.verify` exactly like the worker image and is refused if it
    is the worker image. The relay code is still shipped as data. A distinct uid keeps both out of the worker uid's reach.
  - Where: container.py, run.py (`egress_image` in the request), adapters/egress-image.
- **The socket volume is a tmpfs-backed local volume** with `uid=10002,mode=0700`.
  - Why: no root chown helper is needed, and nothing reaches disk.
  - Where: container.py.
- **The relay refuses when ANY resolved address is forbidden**, not only the one it would pick.
  - Why: a mixed answer is a rebinding signal, and the stricter rule is simpler to verify.
  - Where: egress_relay.py.
- **The autonomous cell is ENFORCED but has no production verifier**, so it is unavailable in practice.
  - Why: it reuses the "verifier necessary, not sufficient" gate. Rollout stays off without a special flag.
  - Where: policy.py, authz.py.
- **The real-daemon tests are a section of `forgeworker-docker.test.py` (X1–X4)**, not a second suite.
  - Why: both CI jobs already run that suite with `WF_REQUIRE_DOCKER=1`; the section reuses its node, runtime, rigs,
    label sweep and teardown, so no CI wiring changes and nothing can be skipped.
  - Where: wellforge-plugin/scripts/tests/forgeworker-docker.test.py.
- **The run-level real test (X4) registers a TEST egress verifier** through the production API in the controller child.
  - Why: no production verifier exists (the autonomous rollout stays off); the same case first shows the refusal
    without one. The test double proves the plumbing, not an authorization policy.
  - Where: forgeworker-docker.test.py `child_env`.

## Design review (1 round, independent reviewer, 2026-12-11)

All 13 findings were adopted:

| # | Finding | Disposition |
|---|---|---|
| 1 | Relay on the worker image: untrusted dependencies under trusted code | Separate verified enforcement image `adapters/egress-image` |
| 2 | No lifetime after controller loss | `ttl_s` in the relay configuration; both processes `os._exit` at expiry |
| 3 | The trusted-development grant gate skipped the egress check | The egress gate runs before the trusted-development branch of `check_grants` |
| 4 | Launch could take a snapshot not produced by negotiation | `run.py` passes only `neg.egress`; the backend refuses an unbound snapshot |
| 5 | Readiness and log share one stream | Readiness is the first line; the rest (including bytes read past it) goes to the log pump |
| 6 | Resolver claim too strong | Absolute name `host.`, nameservers in the readiness line, wording narrowed |
| 7 | The grant verifier could not see the egress policy | It receives `egress_profile` and `policy_digest` under controlled-egress |
| 8 | ADR and plan overstated prior evidence | "Already proven" removed; the real-daemon section X carries the new primitives |
| 9 | Missing IPv6 prefixes | `3fff::/20`, `5f00::/16`, `::ffff:0:0:0/96`, with table-only tests |
| 10 | Canonicalization edge cases | ASCII-first, `\Z` anchors; tests added |
| 11 | Plain HTTP proxy variables and service uid collision | `HTTPS_PROXY`/`https_proxy` only; services at uid or gid 10002 refused |
| 12 | Volume options unchecked | `Options` verified, `nocopy` mount; a mismatched volume of ours is recorded then refused |
| 13 | Missing tests | Added in the egress, policy, backends, run and real-daemon suites |

Found during implementation: bytes that arrived in the same frame as the relay's readiness line were dropped from
the log (C35 caught it). The backend now hands them to the log pump first.

## Independent implementation acceptance (2026-12-12)

The maintainer accepted T1–T7 and the Linux evidence of CI run 48897597400 (commit 1753a5e). WF-008C stays incomplete
until T8, T9 and the real-harness acceptance (T10).

- **CI provenance.** 1753a5e..af49932 changes `tasks.md` only. Anything after af49932 is NOT CI-verified until the next
  (integration) iteration runs it.
- **Defect found by the acceptance check, fixed:** the request named the enforcement image's definition, so a node-built
  image of ANY pinned definition (a worker image above all) could become the relay's image, as long as it was not this
  run's worker image. The library now pins the enforcement identity (`egress.ENFORCEMENT_IMAGE`) and `run.py` refuses
  any other provenance (`unverifiable`, `egress_image_not_enforcement`).
  - Tested deterministically: the run suite (5 negatives) and the egress suite (the pin equals
    `adapters/egress-image/definition.json`; the `worker-image-claude` provenance is refused).
  - A mutant that removes the check fails the run suite.
  - The real-daemon X4 builds from that definition, so it should still pass. It is not CI-verified yet.
- **Sandbox on the worker image.** The pod sandbox (the network-namespace anchor) runs the worker image, as in WF-008A.
  - It is no more privileged than the worker: `NetworkMode=none`, the worker profile, and no egress volume.
  - A hostile sandbox can at most occupy port 3128 first; the forwarder then cannot bind and the stack is refused (fail
    closed).
  - It never reaches the socket.
- **Development dry run.** A Docker Desktop run of section X (29/0) exceeded the initial local verification authorization.
  - It used only its own `wf-t14-*` resources, and none remain (checked read-only on 2026-12-12).
  - The `wf-t11-*` objects present belong to another session's runtime and were not touched.
  - It will not be repeated.
- **Enforcement loss, what is and is not proven:**
  - Proven: a loss requests cancellation `egress_enforcement_lost` (run X2); health names the lost role and cancel is
    verified on both Linux daemons (X3); every egress resource is tracked through the existing obligation kinds (C30).
  - The attempt then ends `status: cancelled` with `cancel.request.reason = egress_enforcement_lost`. `ok` follows
    cleanup, so it can be `true`, and outputs are still collected into quarantine, as for any cancel.
  - Not proven: a run-level test of that outcome, and reconciliation of a live relay after a controller crash
    (AC-5.2, last bullet). Both are integration items (see the integration checklist).

## Acceptance follow-up (2026-12-12, second checkpoint)

- **Enforcement image binding.** The maintainer approved the correction (2f6d933) and the regenerated Codex package.
  The binding is now:
  - verification always uses the library pin `egress.ENFORCEMENT_IMAGE`. A `definition` in the request is ignored; the
    request only selects which provisioned build (its Id) to use;
  - the provenance record is read from the protected state directory, keyed by that Id, and must equal the pin;
  - the container is created with that Id, and `_verify_created` refuses another image;
  - the evidence records `negotiated.egress.enforcement_image` (Id and pinned Dockerfile sha).
  - Tests: run X3 and X6, egress pin tests, run X4(a). Not Linux-CI-verified until the integrated candidate passes.
- **I11 outcome.** A loss detected while waiting, or right after the worker exits, records the cancel request
  `egress-health` / `egress_enforcement_lost`. The attempt ends:
  - `status: cancelled` (the WF-008A status);
  - `ok: false`;
  - `error.code: egress_enforcement_lost`, with the lost roles and any other error in its detail.

  Cancellation, termination verification, collection into quarantine and cleanup are unchanged. The first request
  stands, so an operator cancel stays `cancelled` and `ok`. A harness failure is `completed` with its exit code.
  Nothing retries. Scheduler mapping (WF-009 `_map`) is T9. Tests: run X4 (a)–(f); three mutants killed.
- **I12: confirmed defect, fixed narrowly.** Every container of one launch shared the set's nonce: sandbox, relay,
  forwarder, egress check and worker.
  - Nonce adoption therefore found several "ours". Each obligation went `unknown` (`ownership_mismatch`) at creation,
    and reconcile after a crash could never converge. It failed safe: everything stayed blocking.
  - Fix: the sandbox, relay, forwarder and check get their own nonce, as services already did (`container.py`, 3 call
    sites).
  - This also corrects the WF-008A `run-local` pod, where the sandbox and worker shared a nonce. No separate
    `run-local` crash test exists yet.
  - Tests: run X5, a real controller killed (SIGKILL or exit) after launch and before the wait. Results:
    - relay, forwarder and sandbox are still running, and nothing is assumed dead;
    - every plane obligation is `held`;
    - a second claim of the task is refused;
    - the relay's configuration is the bound snapshot, even after the catalogue grows;
    - reconcile completes and creates nothing;
    - no egress resource is left, and a foreign container is untouched.

  The shared-nonce mutant fails X5. Runtime crash-recovery on a real daemon is reserved for the integration CI or the
  Lima window.
- **Test harness.** The in-container kernel model moved, unchanged, from `forgeworker-backends.test.py` to
  `tests/forgeworker_kernel.py` (test-only), so the run suite drives controlled-egress through real controller
  processes. The backends suite is unchanged at 762/0.

## Independent checkpoint accepted (2026-12-12, `6323277`)

The maintainer accepted the enforcement-image binding, the I11 outcome correction and the I12 ownership correction.
The independent phase is complete. WF-008C stays incomplete until integration and the mandatory real-runtime
acceptance. The new requirements I11a, I12a–c and A1 are in `integration.md` §1.

- **Unresolved observation (not reproduced): run suite case C1.**
  - What happened: one full run of `forgeworker-run.test.py` during I11 development failed in the existing
    operator-cancel case C1 with `TypeError: 'NoneType' object is not subscriptable`. No traceback was captured.
  - Reproduction attempts, none of which failed: 5 isolated C-section runs, 6 parallel C1 stress runs, and 5 further
    full runs (2 traced, 3 at 347/0).
  - Status: not explained and not shown to be pre-existing or new. It stays open in the evidence; it is not a pass.
- **Cross-session notice.** The WF-008B and WF-009 sessions were told about the shared-nonce defect (`run-local`
  included) and its correction 511a6ab. WF-008C remains the owner.

## I13 and I14 architecture decisions (maintainer, 2026-12-12, at `56186ea`)

The maintainer accepted checkpoint 56186ea and WF-009's D-NATCONT-1 fallback.

- **I13: option (c).**
  - Isolated workers stay at depth 1.
  - History-dependent verification moves into a trusted runner-side boundary: revision validation, predating work, the full-history secret scan, `linear-history` and `commit-lint`.
  - WF-008C owns the integration design, coordinating with WF-009 on scheduler and gate semantics.
  - `NATIVE_HISTORY_BACKENDS` is not simply widened. D-NATCONT-1 stays until the replacement is verified end to end.
  - Design and scenarios H1–H8 are in `integration.md` §4. The proposed boundary is a pinned history-verifier container with no network, launched by the runner over a data-only git bundle.
- **I14: protected Linux guest.**
  - A dedicated disposable Linux VM on the Mac Studio. The host and hypervisor are trusted, and the boundary lies entirely inside Linux.
  - Requirements: a real `forge-node install`, systemd, systemd-creds, rootless Docker and A20; no host mounts, agent forwarding or host credentials; no host changes; no reuse of another session's VM.
  - Procedure: `integration.md` §2, windows G1 and G2.
- **D7.** It is the integrated protected path only. A manually exported key or a standalone provider smoke test does not satisfy it.
- **Sequencing, checked against the specifications.**
  - AC-6.1 is profile-agnostic.
  - The integrated path is the WF-009 scheduler, via WF-008B T12.
  - WF-009's Claude Code adapter runs only the native procedures (a full profile → `plan_not_executable`; real full-profile execution is a WF-009 non-goal).
  - `controlled-egress` is container-only.
  - **Therefore I13 must land before D7.** The full profile cannot satisfy D7 without new WF-009 adapter work.
- **Open decisions raised for the maintainer:**
  - **P-DIST:** how images reach the guest without publishing.
  - **P-SPEND:** the approved D7 ceiling. Proposal: $10. Planning estimate: about $0.31 on Haiku 5.5, about $6.10 on Sonnet 5.5.
- **Unchanged:** A1, I11a and I12a–c. `cloud_connected` stays unavailable. Nothing authorizes general autonomous cloud execution.
- **This round** is documentation and read-only design only.

## Integration plan accepted at `8a616ad` (maintainer, 2026-12-12)

- **I13 is a mandatory dependency of D7.** The Claude Code adapter is not extended to the full profile as a workaround.
- **P-DIST: private GHCR packages** for the worker, enforcement and history-verifier images. Requirements:
  - built off-node from the exact candidate;
  - `linux/arm64`;
  - platform-manifest digests, Ids and provenance pinned;
  - the CI-tested images equal the images provisioned in the guest;
  - packages private;
  - provisioning-only scoped credentials, never reaching any container and removed afterwards;
  - no mutable tag as a trust anchor.

  No offline load mechanism. No build or push is authorized yet.
- **P-SPEND: USD 10 total envelope**, Haiku 5.5, no automatic escalation. Pre-G2 obligations:
  - recheck prices;
  - a dedicated workspace and a revocable key;
  - spend and rate limits as backstops;
  - verify the effective limits on the pinned CLI;
  - stop conditions that account for in-flight requests;
  - estimated, observed and enforceable spending kept distinct;
  - no claim that `--max-turns` bounds requests, or that the relay sees usage;
  - stop and ask if the controls are inadequate.

  No paid execution is authorized.
- **I13** design and H1–H8 accepted. Repository scanner exclusions never silently suppress findings. The complete ancestry, the immutable revision binding and the depth-1 worker are preserved.
- **Adapter:** a distinct container API-key mode that keeps WF-009's D-SETTINGS-1 boundary and its Linux subscription-only readiness unchanged. It is verified with a fake API and synthetic credentials before G2.
- **A1:** one durably consumed authorization per credential-bearing attempt. Execute and review never share one.
- **D7:** infrastructure acceptance is kept separate from the task result. The fixture has an explicit, independently verifiable criterion. No retry after a genuine paid dispatch.
- **Critical path:**
  1. WF-009 merge;
  2. WF-008B T12 with integrated acceptance;
  3. WF-008B merge;
  4. WF-008C integration;
  5. image builds;
  6. integration CI;
  7. G1;
  8. G2;
  9. final gates and merge decision.

  WF-008B does not merge before T12 is complete.
- Recorded in `integration.md`. This round is documentation and read-only planning only.

## Runtime provenance and plugin drift (read-only investigation, 2026-12-13)

**Facts, as observed:**
- **Session runtime.** This WF-008C session runs Claude Code 2.1.334 (session process started 2026-12-11 21:52).
- **Loaded plugin.** Its WellForge plugin is the account-synced `wellforge` **2.66.0**. The synced copy's in-use markers name this session's process, and also the WF-009 and WF-008B processes. 2.66.0 is tag `plugin-v2.66.0` at b7e4a07 (2026-11-25).
- **Development checkout.** It is not loaded as a plugin: no local marketplace, no WellForge CLI on PATH. Its `plugin.json` says 2.80.0 (branch and `main` c71351d).
- **Published 2.80.0.** It is tag `plugin-v2.80.0` at 303562b (2026-12-07), **before** WF-024 landed (WF-024 closed at 184e67f, 2026-12-11).
  - The WF-024 changes on `main` (context packs, compact decisions, targeted vs full verification, the native profile and gate, the post-spec-guard native rule, the reviewer agent) are **unreleased**.
  - They are therefore in neither the synced 2.66.0 nor the published 2.80.0.
- **Drift, synced 2.66.0 against the checkout.** These differ: `pre-bash-guard`, `pre-file-guard`, `post-lint`, `post-spec-guard`, `post-test-silencer-guard`, `session-start`, `stop-verify` and `eval-rubric.yml`. The checkout adds the hook `lib`, the `reviewer` agent and three skills.

**What this feature actually used** (from this session's transcript):
- **Orchestration.** None by the plugin. No `/wellforge:*` command or WellForge skill was invoked. The only Skill call was `claude-api`, for a pricing lookup.
  - Subagents were built-in only: 4 `Explore` and 1 `general-purpose`, the latter for the one focused design review. No WellForge agent ran: no QE, owasp-reviewer or evaluator.
  - The spec, plan, tasks and decisions were written by the main loop, following the conventions by hand.
- **Hooks.** The 2.66.0 hooks were registered for this session: PreToolUse guards, PostToolUse lint/spec/test-silencer, Stop `stop-verify`, SubagentStop, PreCompact.
  - The transcript records only one hook execution, a non-WellForge SessionStart hook. Silent PreToolUse and PostToolUse passes are not recorded.
  - So per-call execution of the 2.66.0 guards is **likely but not confirmed**. No guard denial or warning appears in the transcript.
- **Gate scripts and tests.** All verification ran from the **development checkout**: the deterministic suites, `check-all`, the Codex regeneration, and the real-Docker section. CI run 48897597400 ran the branch's own code and workflows. None of it ran from the synced plugin.
- **Evaluator.** None has run for WF-008C yet.

**WF-024 optimizations.** Not available through the loaded plugin, and not applied. This feature used neither context packs, the native profile and gate, compact decisions, nor targeted verification. Its gates are the checkout's own test suites, which do contain the WF-024 code, since the branch is based on c71351d.

**Impact assessment:**
- **Acceptance evidence.** Not invalidated. The test and CI evidence comes from the checkout at recorded shas, independent of the session plugin.
- **Guards were older.** Guard behaviour during development (what the 2.66.0 hooks would ask about or deny) was older than the checkout's. In particular, the WF-024 `post-spec-guard` native-authorization rule was absent. Development was therefore guarded by older rules, not unguarded, and edits were never checked against that newer spec rule.
- **Performance.** WF-024's efficiency features did not shape this session's token use or flow. No measurement exists to quantify the difference, and none is claimed.
- **Future gates.** The QE, security and eval gates for WF-008C must run with the checkout's agents, rubric and gate scripts at the candidate sha, and record that version, never the synced 2.66.0 ones. The integration CI already uses the checkout.
- **No action taken.** Nothing was updated, installed, reloaded or restarted.

## AC-7.2 transfer and G1 synthetic credential (operator, 2026-12-13)

- **Decision.** Option B approved: WF-008C owns the worker-delivery portion of WF-008B AC-7.2. It is WF-008C AC-6.2 / I15, traced to the original text in `spec.md` and `integration.md`.
- **G1 synthetic credential.** A high-entropy synthetic non-provider value is authorized in G1, through the real protected provisioning and delivery path, not a mock. "Credential-free" means no real provider credential, production secret, reusable access token or paid model call.
- **Scenarios** K1–K8 are in `integration.md` §2.3 step 6a.
- **Scope limits.** G1 success replaces neither D7 nor AC-6.1, and does not authorize production cloud-connected execution.
- **Unchanged:** the 18:00 CET deadline, and the dependency on WF-008B's verified protected merge.

## A1 binding identity (implementation refinement, 2026-12-13)

- **Problem.** The A1 proposal named records `<run_id>.<attempt_id>`. Both ids are assigned by the system (at submit
  and at claim), so no administrator can write the record before the attempt exists.
- **Refinement, within the accepted bounds.** The record names the exact request (`request_digest`), the procedure
  and the attempt sequence. Its first consumption binds the concrete run and attempt in a WF-007 store row. The
  unique keys on the record and on the attempt make "first committed binding wins" and replay refusal structural.
- **Consequences.**
  - Execute and review still need separate records, because the procedure is part of the binding.
  - A retried attempt still needs a new record, because the sequence is part of the binding.
  - A resubmission of an identical request cannot reuse a consumed record.
- **Unchanged:** the policy, the trust boundary (root writes, the service reads), and the number of authorizations. Full contract: `integration.md` §7.3.

## I13 implementation findings (2026-12-13, completion round)

- **Repository exclusions.** Verified against the betterleaks 1.9.0 binary (darwin/arm64, checked against the release `checksums.txt`):
  - `--ignore-gitleaks-allow` disables allow comments;
  - an explicit `--config` takes precedence over a repository `.betterleaks.toml` / `.gitleaks.toml`;
  - the ignore files are read from `--gitleaks-ignore-path`, which the verifier points at an empty private directory, and a bare repository has no working tree from which they could be read.

  So the verifier scans *without* the mechanisms; it does not merely detect them. A negative control in the tests shows the host-path command honouring the same fixture's exclusions.
- **Verifier uid 10001.** The verifier uses uid 10001, not the 10002 of §4.2, because it runs as an ordinary WF-008A container attempt whose workspace is provisioned for uid 10001. Both uids are A20-admitted, and isolation from workers comes from separate containers and volumes, not the uid. This needs confirmation with P2 (integration.md §4.4).
- **The allowlist is not widened.** `NATIVE_HISTORY_BACKENDS` stays `("host",)`. The native gate attempt itself has no runtime on the container backend (P1), so H1 and H7 cannot pass, and §4 forbids the widening until they do in the integration CI and G1. This is an open architecture prerequisite, not an implementation shortcut.
## Harness lock: native platform package (implementation refinement, 2026-12-13)

- **Finding.** `@anthropic-ai/claude-code` 2.1.334, the CLI pinned and validated by WF-009, is a wrapper.
  - It has no `dependencies`, eight platform `optionalDependencies`, and a `postinstall` (`install.cjs`) that copies the matching native binary over a placeholder.
  - The plan (integration.md §5.3) says to stop and re-plan if the version needs install scripts.
- **Refinement.** Install the native package `@anthropic-ai/claude-code-linux-arm64@2.1.334` directly.
  - It is one tarball, with no dependencies, no optional dependencies and no scripts. Its files are LICENSE.md, README.md, `claude` and package.json.
  - Its registry sha512 integrity is checked before unpacking.
  - The binary is installed root-owned 0755 at `/usr/local/bin/claude`.
  - The wrapper is recorded in `harness.lock.json` but not installed.
  - The image no longer needs Node.js or npm, so its packages are `ca-certificates` and `git`.
- **Why this is not a weakening.**
  - The full transitive closure is that one locked tarball, which is a stronger lock than a shrinkwrap of a wrapper whose script picks a binary at install time.
  - No install script runs.
  - The version is the one validated for D-SETTINGS-1.
- **Unchanged:** the worker contract (uid 10001, no ENTRYPOINT/CMD/VOLUME, the bootstrap), the base image and the `claude-code-anthropic` profile.

## I13-P1: native gate runtime in the worker image (operator, 2026-12-13)

- **Context.** On the container backend, a native-profile gate attempt cannot run.
  - Its argv names `native-gate.py` at a host path, with the runner's Python and pyyaml.
  - Its risk, scope and authorization assessment reads `base..HEAD` and the spec from history, which a depth-1 worker
    checkout lacks.
  - D7 (the Claude adapter is native-only), H1 and H7 all need it.
- **Decision (operator, selecting the recommended option).** The gate runtime goes into the worker image:
  - **The copy.** The worker image carries a pinned, root-owned, read-only copy of `native-gate.py` and the plugin files it loads, plus a hash-pinned pyyaml.
  - **The digest check.** The runner refuses a gate attempt unless the image's gate-runtime digest equals its own plugin's.
  - **Network.** The gate attempt keeps network `none`.
  - **Delegation.** The history-based assessment (the `base..HEAD` diff, the spec from history) moves to the trusted history verifier. This widens the §4.1 table.
  - **No new image.**
- **Rejected:** a separate fourth gate image, and descoping native-on-container (D7 could not run).
- **Unchanged:** depth-1 workers, the verifier boundary (§4.2), D-NATCONT-1 until H1–H7 pass end to end, and `GATE_NETWORK = "none"`.

**Operator confirmation and requirements (2026-12-13, after selection).** Option 1 is approved, with §4.1 extended
(integration.md, amendment I13-P1).
- **The gate container.** It reuses the same pinned worker image, in a fresh, separately controlled container, never the mutable implementation container.
- **The runtime closure.** Pin the complete gate runtime closure: Python, PyYAML, the scripts, their imports and the policy files.
- **Verifying the runtime.** Verify the runtime digest against trusted build provenance and the protected control-plane revision. Never trust the image's self-reported digest alone.
- **Isolation.** The gate runs network-none and credential-free.
- **Delegation.** Delegate all history-dependent risk, scope, authorization and specification checks to the trusted history verifier.
- **Binding.** Bind verifier results to the exact plan, base commit, delivered revision, run, attempt and policy version.
- **Authority.** The trusted control plane keeps final acceptance authority. Worker-generated reports cannot independently authorize promotion.
- **Preserved:** host-native behaviour and all existing mandatory gate semantics.
- **Fail-closed.** Native-on-container stays refused until H1–H8 and the required integration scenarios pass.
- **Excluded:** a fourth image, host-path mounts, full-history exposure to the implementation worker, and any security-policy downgrade.
- **Budget:** within the existing authorization and CI budgets.

## I13-P1 implementation refinements (2026-12-13, completion round)

- **Gate path.** The closure keeps the plugin's layout under `/opt/wellforge/gate`, so the gate is `/opt/wellforge/gate/scripts/native-gate.py`: `native-gate.py` locates its plugin as the parent of its own directory.
- **Delegated gate exit.** A delegated gate that finds nothing to stop on exits `pending-verifier` (6), not `accepted` (0). The supervisor's current mapping treats 6 as a failure, so an unwired path fails closed; acceptance is only the runner's binding of the trusted verdict (amendment item 7).
- **Package pins.** The history verifier's packages are resolved by `publish.py` in the pinned base like the other images (the fixed Debian snapshot is dropped: one resolution path per definition).
- **Scanner configuration.** One copy: the closure's `config/gates/betterleaks.toml`, verified with the closure; the image directory's copy is removed.
- **Verifier uid 10001**, confirmed by P2's WF-008A attempt model; `publish.py` checks 10001 for the history verifier.
- **Publication pin.** A gate-runtime image's publication pin carries `gate_runtime_sha256`; `forge-node image pull` refuses an image whose label differs from it, and refuses the field on an image without the gate runtime.
- **Gate interpreter.** The gate argv names the closure's pinned interpreter (`/usr/local/bin/python3.12`, whose binary sha256 is pinned), not `/usr/local/bin/python3`, the base's symlink to it.
- **The verifier's attempt.** WF-008A fences an attempt against the run store, so the verifier is an attempt of its own task (`<gate ref>#hv<seq>`, a start edge on its gate task, claimed by the gate's supervisor), and its workspace is a parentless data commit imported into `repo.git` (`RunRepo.import_input`), not a separate repository.
- **Image verification at launch.** `forgeworker.run` passes the request image's `gate_runtime_sha256` (set by the runner from its own plugin) to `images.verify`; without it a gate-runtime image cannot be verified at all.
- **Verifier fix.** `verify.py` makes `--input` and `--plugin` absolute: with the image's `--input .` the bundle path was resolved inside the private repository and every verdict would have been `bundle_invalid`.


## G2 harness provisioning: official distribution, node-local derivation (implementation, 2026-12-13)

Implements the operator's §7.7 decision. It supersedes "Harness lock: native platform package" above: npm is no longer an
install source.

**Official sources (retrieved 2026-12-13, about 21:54Z, GET only):**
- Documentation: `https://code.claude.com/docs/en/setup`, section "Verify the manifest signature":
  - "Each release publishes a `manifest.json` containing SHA256 checksums for every platform binary. The manifest is
    signed with an Anthropic GPG key, so verifying the signature on the manifest transitively verifies every binary it
    lists."
  - "Confirm the output includes this fingerprint: 31DD DE24 DDFA B679 F42D  7BD2 BAA9 29FF 1A7E CACE".
  - The apt section of the same page repeats it: "The only fingerprint gpg prints should be
    `31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE`".
  - Manifest signatures exist "for releases from `2.1.89` onward"; Linux binaries are not code-signed individually.
- Public key: `https://downloads.claude.ai/keys/claude-code.asc`.
- Release base: `https://downloads.claude.ai/claude-code-releases` (the official `install.sh` uses the same
  `DOWNLOAD_BASE_URL`), so for 2.1.334: `<base>/2.1.334/manifest.json`, `<base>/2.1.334/manifest.json.sig` and
  `<base>/2.1.334/linux-arm64/claude`.
- Update controls, same page, "Disable auto-updates": `DISABLE_AUTOUPDATER` "only stops the background check";
  `DISABLE_UPDATES` blocks "all update paths, including manual updates", for distributing Claude Code "through your own
  channels". The derived image sets both.

**Fingerprint confirmed: equal to the pin.**
- The downloaded key is RSA-4096, v4; its primary-key fingerprint is `31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE`.
- The signature is a v4 binary-document signature, SHA-512, whose issuer fingerprint is that primary key.
- **Verification method.** gpg is not installed on the development host, and was not installed (no host toolchain
  changes). The signature was checked with a throwaway standard-library OpenPGP verifier (v4 packet parsing, the v4
  fingerprint, RSA PKCS#1 v1.5 over SHA-512): valid for the published manifest, invalid for a one-byte-tampered copy.
- **Not committed.** That verifier and the downloads were deleted afterwards. The node always uses gpg/gpgv and refuses
  without them.

**Lock (adapters/worker-image-claude/harness.lock.json, schema 2):**
- version `2.1.334`, platform `linux-arm64`;
- `manifest.json` sha256 `e0e8e25329cdaa069a9cc0663cc7e7d25ba4ff0c817f000b3afd862f9fd0a722`;
- binary sha256 `a15c00ae43f61525d9820ba3b7c723093228dcb5ed26c1285ca9760f7c95adf9`, size 400025168: the manifest's
  `platforms.linux-arm64` entry, and the sha256 of the official binary downloaded once to a temporary directory (never
  executed, deleted);
- **npm cross-reference.** The previous lock's npm tarball (`sha512-usyL…`, unchanged) contains a `package/claude`
  with the same sha256, so all three channels agree. It is recorded as a cross-reference and never used.
- `definition.json` `harness` carries the enforced subset (name, version, platform, binary sha256 and size, manifest
  sha256, fingerprint); the suites pin it to the lock.

**Implementation refinements:**
- **Two identities, one command.** `forge-node image derive-harness` is root-only.
  - Download and verification run as root, outside any container, in a root-owned 0700 directory under `/var/tmp`
    with size caps and a deadline.
  - The build runs in a forked child dropped to the service identity, because the rootless daemon and the protected
    state are the service's. The verified binary crosses the drop as an open read-only descriptor and is re-hashed
    before and while it is sent.
- **gpg split.** `gpg --show-keys` checks that the key file holds exactly one primary key, the pinned one. `gpg --dearmor`
  converts it, and `gpgv --status-fd` with that keyring verifies the signature: one GOODSIG and one VALIDSIG whose
  primary-key field is the pin, and no BADSIG, ERRSIG, EXPKEYSIG, REVKEYSIG or NO_PUBKEY.
  - A throwaway GNUPGHOME is used, stopped with `gpgconf --kill all` when available.
  - The binaries are taken from fixed root-owned paths. Missing gpg or gpgv is `gpg_missing`, before any download.
- **The binary is downloaded only after** the signature, the manifest sha256 and the manifest's linux-arm64 entry pass.
- **The build.**
  - It is a classic Engine API build with no tag, network none and no cache. The Dockerfile has no RUN step.
  - `FROM ${WF_BASE_REF}`, set to the pinned `<repository>@<platform digest>`, keeps the Dockerfile's sha256 stable
    across worker publications.
  - Mode 0755 and owner 0 are set in the context, because classic COPY keeps the mode and makes root the owner.
  - The result must be the worker's layers plus exactly one, on the same platform, with both update variables and
    exactly the expected provenance labels.
- **WF-008A provenance.** A harness definition adds five record and label fields: `harness_name`, `harness_version`,
  `harness_binary_sha256`, `harness_manifest_sha256` and `harness_signing_fingerprint`.
  - They are required for a harness definition and forbidden otherwise, like `gate_runtime_sha256`, and verified
    against the definition's pin.
  - The base digest is the existing `base_image_digest`, which for this image is the published worker's
    platform-manifest digest.
- **The harness definition's base.** Its `base_image`/`base_image_digest` are the published worker's repository and
  platform-manifest digest. They are null until the worker is pinned, so the command refuses (`unpublished` /
  `definition_mismatch`) until both pins land together; `scripts/tests/wf008c-pinned-images.py` checks the pair.
- **What the release carries.** It ships `worker-image-claude/Dockerfile`, never the binary. That image's `bootstrap.py`
  copy is removed, because the bootstrap is inherited from the published worker.
- **Scheduler side.** The `api-key-container` mode runs only `container.harness_image`. It is admitted when:
  - its definition pins a harness;
  - the node's protected record of its Id is a harness record equal to that pin;
  - the record's base is the pinned one.

  WF-008A verifies the image again at launch, with the control plane's gate runtime digest. The A1 record names the
  derived Id as its worker image.
- **Engine API surface:** `/_ping`, `/version`, image inspects and one `/build`. A test asserts that no other endpoint
  is used: no push, save, get, export, load, commit, tag, pull or delete.

**Not covered here (needs the operator):**
- the real build on a Linux node's rootless daemon (classic builder availability, real gpg);
- the derived-image Id recorded in G2;
- G2/D7 itself, real credentials and paid calls.

## Installed-node integration closure (operator, 2026-12-14)

The operator accepted the green integration CI (run 7) and the G-A/G-C findings (integration.md §7.13). The operator
authorized one focused implementation round and raised the budgets to 11 workflow runs and 5 remediation rounds in
total, with one run kept for the final PR. Binding requirements:

- **G-A (one production wiring).** The node service (`forgenode/service.py` `target_scheduler`) passes the real
  `container`, `egress`, `credentials` and `authorizations` capabilities and the node's execution adapters to
  `forgesched.autonomous.configure`. Each is built from root-owned deployment state only:
  - `node.json`, the release's definitions and the protected image records, for the container config;
  - the catalogue, for egress;
  - the vault, for credentials;
  - `<etc>/attempt-authorizations`, for authorizations.

  Missing or invalid wiring fails closed with an actionable diagnostic, in doctor and in the refusal. There is no
  second orchestration framework and no G1-only path. G1 and G2 differ only in the adapter the node config selects.
- **G-C (complete bundle).** The protected deployment bundle ships everything the installed scheduler, supervisor and
  verification read at runtime:
  - `forge-state.py`;
  - the compiled workflow plans;
  - the full gate-runtime closure (`config/gate-runtime.json` files);
  - the execution-adapter modules and their contracts.

  The bundle's own manifest digests all of it, and install and verify check it.
- **Synthetic acceptance adapter (G1).** The model interaction alone is replaced, by a deterministic adapter shipped in
  the release. It is distinct from the in-process test double, which every autonomous node keeps refusing.
  - It is selectable only when the root-owned node configuration declares the synthetic acceptance profile, set
    explicitly by root (install or a root-only command). Doctor reports that state prominently, and a production
    profile refuses it.
  - It runs through the same submit, A1 authorization, credential grant, container backend, controlled egress, native
    gates, trusted verifier and durable state as the real harness. It can neither skip authorization nor reach a
    provider.
  - G2/D7 uses the same wiring with the real pinned Claude Code harness (api-key-container, the node-derived harness
    image).
- **Credential removal.** A missing or removed credential makes the attempts that need it refuse
  `credential_unavailable`. The service stays up, and every other capability keeps working.
- **Coverage.**
  - Real-daemon sections for I11a and I12a–c.
  - An installed-artifact acceptance job: stage and install the real bundle on a Linux arm64 runner with systemd
    and rootless dockerd, pull the published images, then submit through the real gateway with the `forge-sched`
    client, under the synthetic profile. It checks delivery and revocation, restart, enforcement loss, cancel and
    recovery, and that a worker cannot reach protected config. Its negative controls fail against the incomplete
    implementation at 3534161.

## Docker image-store compatibility (operator, 2026-12-14; amends WF-008B's deployment contract)

Context: CI run 10 (49280151093, integration.md §7.16). The node's rootless Docker 29.10.2 used the containerd image
store (`Driver: overlayfs`), whose image Ids are manifest digests; every pin and WF-008A's image identity are
config-digest Ids, so `forge-node image pull` refused all three images (`image_id_mismatch`, fail-closed).

Decision (option A, approved by the operator):
- **Classic image store, explicitly.** The node's dedicated rootless dockerd runs with the containerd snapshotter
  disabled, through the supported mechanism of the pinned Docker version, from a root-owned daemon configuration that
  the service identity cannot change and that no user configuration can override. The config-digest image identity
  model, provenance, pinning and A1 image comparisons are unchanged.
- **Effective, not declared.** The image-store backend is verified through the actual daemon (`/info`), not the
  configuration file. Install, verify, doctor and service readiness enforce it; an unsupported or unexpected backend is
  refused before any dispatch, with an actionable diagnostic. No silent fallback, no conflicting configuration.
- **Existing nodes.** A node whose runtime already holds resources under another image store is never switched
  automatically: install refuses with an explicit migration and reconciliation procedure.
- **Scope.** Docker Desktop, the Mac host and every other Docker daemon are untouched.
- **Bounded.** This is a compatibility decision for the current supported runtime generation, not a portability
  assumption. Supporting containerd-aware image identity is a recorded future requirement.

Implementation (2026-12-14, branch wf008c-int-store): `forgenode/imagestore.py` holds the daemon configuration
(`/etc/wellforge/docker-daemon.json`: `features.containerd-snapshotter` false, `storage-driver` overlay2) and the one
effective check of `GET /info`. The user unit runs `dockerd-rootless.sh --config-file=/etc/wellforge/docker-daemon.json`.
The check is enforced by install (`image_store_preflight` before any change, `require_image_store` after the start),
`verify`, doctor (`runtime_image_store`) and the service (before `ready` and before every dispatch). The new codes are
`image_store_unsupported` and `image_store_migration_required`, and the WF-008B plan §11b carries the amendment.
Operations: `docs/NODE-DEPLOYMENT.md` "Image store". Not yet run against a real Docker 29.10.2 daemon.

CI registry token: the integration CI's registry token must not be inherited by unrelated or long-lived processes. It
enters through the narrowest trusted boundary (the job's step), reaches the product on stdin only, leaves no stored
authentication state, and is cleaned up deterministically; leak detection stays meaningful (no process exclusion), and
the run-10 failure stays on record. Any unavoidable transient CI exposure is documented apart from the product's
credential-delivery guarantees.

Doctor regression: the WF-008B e2e verifies doctor's expected exit status and its structured findings independently.

Order: a pre-CI rehearsal on the disposable guest reproduces the installed runtime contract (effective classic store,
image identity, pull and inspect of the three pinned images with the operator's read-only token through the secure
prompt, container creation and post-create identity, A1 comparisons, native verification and the history verifier,
local harness derivation) before any further CI run. Budget: 14 workflow executions (10 used, one reserved for the final
PR candidate), 7 remediation rounds (5 used); provider spend unchanged (D7 at most USD 10).

## Gate-runtime pins after the 2.83.0 release: republish as-is (operator, 2026-12-16)

CI run 11 (49767044270) refused the published worker and history-verifier images before any test: they carry gate
runtime `b2db6a89…`, the candidate rebased onto main `93e4945` computes `6333a51b…`. The closure (`config/gate-runtime.json`)
includes `.claude-plugin/plugin.json`, and main's 2.83.0 release changed its version; native-gate stamps that version as
`plugin_version` and forge-state derives the evidence-environment id from it.

Decision: republish the three images from the exact rebased candidate, closure unchanged.
- Preserved: the gate-runtime closure, the evidence-environment identity and the evidence-reuse semantics. `plugin.json`
  is not removed from the closure and evidence reuse is not disabled.
- Before publication: the complete runtime digest is recomputed at the exact candidate revision, and every affected
  provenance record is checked against it. The private-GHCR pre-flight and the anonymous-access negative checks stay.
- Before integration CI: the published provenance, the protected node configuration (pins, `HISTORY_VERIFIER_IMAGE`) and
  the candidate's runtime digest must agree.
- Earlier rehearsal evidence is reassessed against the new image identities; evidence whose inputs changed is not reused.
- Budgets unchanged: this publication is workflow run 12 of 14 and part of remediation round 7 of 7.

**Technical debt (WF-016 / WF-017): plugin-version coupling.** Every plugin version bump changes the gate-runtime digest,
so the published worker and history-verifier images become stale on each release. Main's integration job then refuses
them until they are republished and re-pinned. A release that includes WF-008C (2.84.0 or later) must republish the
images before its pull request's integration job can pass. To be resolved in WF-016/WF-017 without weakening the pinned
closure: for example a version-neutral closure input, or a release step that republishes and re-pins in the same PR.

## Installed-node diagnostic closure (operator, 2026-12-16)

After CI run 13 stopped at the installed node's `execute` attempt with no recorded reason (integration.md §7.20), the
operator approved a diagnostic run, a remediation round and a verifying CI run, and changed the strategy: integration CI
is no longer the debugging environment.

- **Diagnostics first (one remediation round).** On success and failure: complete run and attempt status, task-level
  failure reasons, the journal and run facts, the scheduler and node service logs, container lifecycle and exit status,
  A1 consumption and reconciliation, gate and verifier results, egress decisions and enforcement status, runtime and
  image provenance.
  - Collected before teardown, including on timeout or cancellation.
  - Bounded, structured and secret-safe: no credentials, no process environments, no sensitive worker output.
  - The only available failure reason is never truncated.
  - A regression test proves that a failed execute attempt yields actionable evidence.
- **One disposable diagnostic guest, at most 8 hours.** Same host isolation, protected deployment, credential and network
  restrictions as G1.
  - Not recreated between routine iterations.
  - Every reproduction gets fresh runs, attempts, A1 records and execution resources. A consumed A1 record is never
    reused.
  - A new candidate is installed by a controlled, verified redeployment with reconciliation and exact revision
    provenance. Protected runtime files are never edited in place.
- **Diagnose before fixing.** Reproduce through the actual installed node and authenticated gateway, and identify the
  root cause from the collected evidence. Never speculate, weaken an authorization check or bypass the failing
  component.
- **Local acceptance before CI.** One complete synthetic execution through the installed node: submit, prepare, execute,
  verify, review, close, durable terminal state and resource reconciliation, with the real protected runtime, published
  images, scheduler, A1, controlled egress, history verifier and gates. Only the model interaction is synthetic. The
  remaining negative scenarios are exercised locally where feasible. This is not G1 acceptance, and diagnostic evidence
  never substitutes for acceptance evidence.
- **Budgets.**
  - Workflow runs: 17 cumulative, 13 used, at least one reserved for the final protected PR.
  - Remediation rounds: 10 cumulative, 7 used.
  - No republication unless the images' verified input footprint changes.
  - No integration CI before the local installed-node execution succeeds.
  - Provider spend unchanged: USD 10 for D7, no new spending.
- **Then:** integration CI, full G1 on the final runtime and candidate, G2/D7 under its existing conditional
  authorization, the independent QE, security, eval and done gates, a normal protected PR and main CI. No release,
  installed-plugin update or unrelated host change.
- **Mandatory cleanup** at the window's end or on a stop: secret-safe evidence preserved, run and attempt obligations
  reconciled, temporary resources and the guest destroyed, host invariants and credential cleanup verified, blockers
  reported. No expired guest is left running unattended.

## Spec amendments A1-A4 and AC-5.4 approved (operator, 2026-12-27)

- **Decision:** the operator approved spec amendments A1, A2, A3, A4 and AC-5.4 exactly as presented in the final diff
  (`git diff 0b0907f^ ccf035d -- specs/20261211-controlled-egress/spec.md`), including the two documented
  architectural trade-offs:
  - the Goal's "no privileged component" now applies to the pod, forwarder and relay only; the Linux egress guard and
    the installer that manages it join the trusted set (A1);
  - AF_VSOCK from dockerd and slirp4netns, outside any container, is listed as out of scope (the accepted residual of
    D1 as amended).
- **Scope of the guard guarantee:** installed Linux nodes only (the `forge-node` service); elsewhere the Guarantee rests
  on the pod, forwarder and relay alone.
- **Unchanged:** every acceptance criterion AC-1.x-AC-6.x, the relay's own address policy (AC-3.4), all historical
  failures, the unverifiable authorizations listed in `ledger.md` §8, and the documented limitations.
- **After the approval** the only edit to `spec.md` is the amendment heading, which now says approved instead of pending.
- **Not authorized by this decision:** product changes, paid runs, CI executions beyond the reserved final run, merge or
  release.

