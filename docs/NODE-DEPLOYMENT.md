# Autonomous node deployment (`forge-node`, WF-008B)

`forge-node` installs a WellForge node as a **persistent system service** under a dedicated service identity, so the
WF-008A worker-isolation layer can run unattended. The design and its decisions are in
`specs/20261211-autonomous-deployment/` (plan.md is normative) and
`docs/adr/20261211-node-deployment-and-credential-bootstrap.md`. The real-host Mac Studio window is planned in
`docs/NODE-PROVISIONING.md`.

> **Status.** Tested against staging roots and fake system seams, and on a real Linux host only by the CI job (those
> unit tests are **not real-host evidence**). The WF-009 scheduler is integrated (T12): a Linux node runs it as its
> `scheduler` target, behind the operator gateway described below.

## Platform support (scope amendment 2026-12-12, decision A19)

| Platform | Autonomous node (`forge-node`) | Trusted development |
|---|---|---|
| Linux (systemd, rootless Docker) | **supported**: the target for this milestone | supported |
| macOS (Apple silicon) | **deferred**: an outstanding capability, not a passed criterion | supported |
| anything else | not supported | as before |

Native macOS autonomous deployment is **deferred**. On the real host the Lima VM runs inside Apple's Virtualization
XPC service, which launchd starts outside the node's verified privilege drop with the directory groups every local
account has (`[12, 61, 100, 309, 701]`), so the service identity boundary does not hold. That acceptance failed and stays
recorded as failed (`specs/20261211-autonomous-deployment/evidence.md`).

The decision is enforced in one table (`forgeworker/support.py`), fail closed, at every entry point that could make a
node autonomous or run it unattended: `forge-node plan|install|register-runtime|image|credential|proof`, the root
LaunchDaemon entry points (`bootstrap`, `lima-launch`), the node service, and WF-008A `check_invocation`. They refuse with
`unsupported_platform` (forgeworker: `capability_unavailable`), reason `autonomous_deferred`, and the action "deploy the
autonomous node on Linux". No flag, environment variable or configuration key re-enables it. `check`, `stage`, `verify`,
`doctor` and `uninstall` stay available on macOS; `doctor` reports a failing `platform` check first and still runs the
rest, so an existing paused install can be inspected or removed. Trusted development never consults the table.

Recorded follow-ups, not implemented: a QEMU/HVF feasibility experiment that first establishes the host process identity
boundary, and a separately provisioned Linux guest on a Mac operated as an externally managed node (its own trust
boundary and evidence; it is not native macOS autonomous deployment).
The WF-008C acceptance window G1 installs a node this way, in a disposable Linux guest on the Mac. Its procedure is
`specs/20261211-controlled-egress/g1/RUNBOOK.md`. It uses only the commands documented here; the one manual step is
the operator's short-lived `read:packages` token for `image pull --registry-auth-stdin`. The CI job
`forgenode-installed-acceptance` runs the same node-side driver on a disposable GitHub-hosted arm64 runner, with the
job's own token (`packages: read`) piped to `image pull` on stdin. It installs the bundle with `--acceptance-profile
synthetic` and submits synthetic native runs through the installed gateway as the operator, with the administrator's A1
records. The runs check acceptance, a service restart, an operator cancel, a relay kill, a worker tamper probe, each
wiring piece removed and restored, and credential revocation with the service up. Only the model is replaced.

## What gets installed

| | macOS | Linux |
|---|---|---|
| Service identity | `_wellforge` (hidden system user, no shell, not admin) | `wellforge` (system user, `nologin`, subordinate ids for rootless Docker) |
| Operator group | `_wellforge_ops` | `wellforge-ops` |
| Code | `/Library/WellForge/releases/<release-id>/`, a pinned CPython under `python/<version>/`, Lima under `lima/<version>/` | `/opt/wellforge/…` |
| Configuration (root, 0644) | `/Library/WellForge/etc/deployment.json`, `operators.json`, and once set `adapters.json`, `egress.json` | `/etc/wellforge/…` |
| State (service, 0700) | `/Library/Application Support/WellForge/state` | `/var/lib/wellforge/state` |
| Gateway IPC (service:ops, 0750) | `/Library/Application Support/WellForge/ipc` | `/run/wellforge` (tmpfiles, setgid 2750) |
| Container runtime | Lima `vz` VM (4 vCPU, 6 GiB, 20 GiB) with rootless Docker in the guest, run as `_wellforge` | rootless `dockerd` as `wellforge`, a lingering user unit, classic image store from the root-owned `/etc/wellforge/docker-daemon.json` (see "Image store") |
| Service definitions | LaunchDaemons `dev.wellforge.lima`, `dev.wellforge.node` | `wellforge-node.service` (system), `wellforge-docker.service` (user), the egress guard `wellforge-egress-guard.service`, `wellforge-egress-guard-check.service` and `.timer` (system, root; see "Egress guard"); the user manager's stop-timeout drop-in `user@<uid>.service.d/zz-wellforge-stop-timeout.conf` and the runtime directory's `user-runtime-dir@<uid>.service.d/zz-wellforge-guard.conf` |
| Credentials | System keychain items, service `dev.wellforge.node`, read by a root bootstrap that drops privileges | `systemd-creds` encrypted files in `/etc/wellforge/credentials`, loaded as one directory (`LoadCredentialEncrypted=wellforge:/etc/wellforge/credentials`) |

The service identity runs the control plane **and** the container runtime: the runtime is the same identity, part of
the trusted computing base (D1). A VM, hypervisor or rootlesskit escape is therefore a control-plane compromise. Workers
never get the runtime socket, host mounts, privileged capabilities or the control-plane state.

## Bundle contents (WF-008C G-C)

`forge-node stage` ships everything the installed scheduler, supervisor and verification read at runtime, at the paths
the code computes on the node. The scripts directory is the release's `wellforge/`, so the plugin directory
(`dirname` of it) is the **release root**, not `wellforge/`:

| Release path | What reads it |
|---|---|
| `wellforge/forge-node.py`, `forge-worker.py`, `forge-run.py`, `forge-sched.py`, `forgenode/`, `forgeworker/`, `forgerun/`, `forgesched/` | the node commands and the control plane |
| `wellforge/yaml/` (PyYAML, pure Python) | everything that parses YAML: see below |
| `wellforge/forge-state.py`, `native-gate.py`, `run-report.py`, `security-triggers.py`, `workflow.py`, `schema_subset.py` | loaded by path from the scripts directory: the submit assessment, the runner-side gates and `record-review`, the run-trace importer, the compiled-plan validator |
| `config/workflows/` (the whole directory: `compiled/**`, `plan-0.1.schema.json`, the catalogue and the native definitions) | the compiled plans a submit dispatches, the store's plan validator, `forge-state.py`'s catalogue and native obligations |
| `config/gate-runtime.json` and every file it lists, at its plugin-relative path (`.claude-plugin/plugin.json`, `config/…`, `scripts/forge-state.py`, `scripts/native-gate.py`, `scripts/run-report.py`, `scripts/security-triggers.py`) | the supervisor's gate-runtime digest, which must equal the pinned worker image's; `forge-state.py` and `native-gate.py` read the same policy files |
| `wellforge/adapters/runtime/wellforge_harness/` (its top-level contract binding and the `claude_code` module directory, both derived from the declaration's `implementation.path`; never `fake/` or `conformance/`), `wellforge/adapters/contract/` (the two schemas, `versions.json`, `claude-code.execution.json`) | the claude-code execution adapter, imported with `import_dir` = `<release>/wellforge/adapters/runtime` (`forgenode/wiring.py`). They keep the repository layout under `wellforge/`, so the package's contract binding resolves its root (three levels above the package) to `wellforge/` and reads the shipped schemas and declaration |
| `wellforge/config/node/`, the image definitions, `worker-image-claude/Dockerfile` | install, `image pull`, `derive-harness` |

The four gate scripts are shipped twice, as the same bytes: under `wellforge/` (loaded by path) and under `scripts/`
(digested only). Every file is in the bundle's `SHA256SUMS`, so the provisioning checks, `install` and `verify` hash it like
any other. On top of that, `stage` refuses, `install` refuses before any step, and `verify` reports (`runtime_incomplete`)
a release that lacks a named runtime file (`forgenode/bundle.py` `RUNTIME_FILES`), a file of its own gate-runtime
closure, or the adapter package and module its own `claude-code.execution.json` names. The compiled plans are not named
one by one in that check: only `forgesched/request.py` may name a compiled plan in the plugin's code (AC-4.1/AC-6.6), so
the bundle ships the directory and the test below proves each plan loads from the release.
The inventory, with the file and line of each read, is in `forgenode/bundle.py`. `forgenode-bundle.test.py` stages the
real tree and runs it in an isolated interpreter with nothing of the repository on its path. Any read that the release
does not satisfy fails that test.

**PyYAML.** `forge-state.py` (spec frontmatter, the risk policy), `security-triggers.py` and `native-gate.py` import
`yaml`. The node runs the pinned python-build-standalone interpreter under `-I -S`, which reads no site-packages, so the
release carries PyYAML itself, at `wellforge/yaml/`:
- `stage` fetches the wheel `config/gate-runtime.json` pins (`pyyaml_wheel`: its URL and sha256 are read from there,
  never restated; the same wheel the gate-runtime image installs) from `files.pythonhosted.org` only, with the download
  bound, deadline and refusals of the other pinned artifacts. It verifies the sha256 and takes only the pure-Python
  `yaml/*.py`: no C extension, no `_yaml` shim, no data file or dist-info. `release.json` records the wheel.
- The scripts directory is on `sys.path` in the service process. The runner-side `native-gate.py record-review`, run in
  its own `-I` interpreter, gets it from `forgesched/supervisor.py` `gate_script_argv`, which puts the scripts directory
  first (never the worker-authored checkout it runs in).
- Like the rest of the inventory, the modules are digested in `SHA256SUMS`, and a release that lacks one is refused by
  `install` and reported by `verify`.

**Never shipped: the harness's test doubles.** Only the `claude_code` module directory and the package's contract binding
are staged. `fake/` and `conformance/` never are: a declaration pointing into them refuses the stage, and a bundle or
release carrying them is refused by `install` and reported by `verify` (`test_double_shipped`). `forgenode/bundle.py` is
the one shipped file that the `harness-runtime.test.py` guard lets name the harness package, and it does so only to ship
this adapter.

## Commands

All commands are `python3.13 -I -S -B forge-node.py <command>`, run with the bundled interpreter (`-B`: no bytecode is ever written into the root-owned trees, which `verify` would report as extra files). The first stage refuses
anything else: no `-I -S`, any `PYTHON*`/`DYLD_*`/`LD_*` variable, or an interpreter/code path that is not root- or
caller-owned and not group/other-writable.

| Command | Who | Does |
|---|---|---|
| `check` | anyone | the first stage only |
| `stage --out DIR` | operator, in a clone | builds the deterministic bundle (pinned, verified upstream artifacts; no image or toolchain build) |
| `plan --bundle B --digest D --operator U --authorized-by T` | anyone | prints the exact privileged shell lines and install steps; performs nothing |
| `install --bundle B --expect-digest D --operator U --authorized-by T [--canary-image ID] [--acceptance-profile synthetic]` | root, from `incoming/<digest>` only | identities, directories, release, configuration, definitions, node record, the runtime started; with `--canary-image` also the two activation steps below. `--acceptance-profile synthetic` makes a **synthetic acceptance node** (`deployment.json` `"execution_profile": "synthetic-acceptance"`, see "Execution adapters"); without it the node is a production node, also when it was a synthetic one before |
| `image pull [--kind K] [--registry-auth-stdin] NAME@sha256:HEX` | the service identity | pulls an authorized image into the node's daemon, records and verifies its provenance (WF-008A). `K` is `worker` (default: the published worker), `enforcement` or `history-verifier`; `worker-claude` is always refused (`not_published`); see "Images, publication pins and registry access" |
| `image derive-harness --harness claude-code` | root | derives the node-local Claude Code worker image from the exact published worker: downloads, as root and outside any container, the official release's signed manifest and binary, verifies them against the pinned key fingerprint and digests (gpg required), builds the image through the node's daemon as the service identity and writes its protected provenance record; never pushes, saves, exports or tags it; see "The harness image (derive-harness)" |
| `catalogue set\|show` | `set`: root; `show`: anyone | `set` installs the controlled-egress catalogue from stdin (validated first, atomic, root 0644); `show` prints each profile's hosts and policy digest |
| `adapters set\|show` | `set`: root; `show`: anyone who can read `/etc/wellforge` | `set` installs the node's execution adapters from stdin (`adapters.json`, validated against the deployment first, atomic, root 0644; read when the service starts); `show` prints each name, its kind and whether this node offers it |
| `authorize-attempt --request-digest D --procedure P --attempt-seq N --profile X --worker-image ID --enforcement-image ID --grant NAME=SLOT … [--ttl-s S] [--policy-digest D]` | root | writes one one-shot attempt authorization (WF-008C A1, below); prints the record and its digest, never a credential |
| `register-runtime --canary-image sha256:ID` | root | WF-008A runtime registration (as the service identity, canary = the pulled image Id), then loads the control-plane service |
| `proof keychain --operator U` | root, macOS, proof slot declared | the D2 Keychain proof (plan §5.3), only in the authorized window |
| `verify` | anyone | hashes, layout ownership/modes with parent chains, native closure, definitions, identities |
| `credential set\|remove\|status NAME` | root | value from stdin or a no-echo prompt, never argv; `status` says present/absent only |
| `doctor [--json]` | anyone | every check with a named action; the boot recovery class; the residual-risk notes |
| `uninstall [--purge-state]` | root | removes everything; state kept unless `--purge-state`, which requires a quiescent store |

Exit codes: 0 ok, 1 refused (a JSON `error` with a closed `code`, a message and an action), 2 usage. Credential values
never appear in output, logs, status or errors; errors name slots only.

## Credentials

The reference slot is `ANTHROPIC_API_KEY` (purpose `harness:claude-code`); the model is provider-independent, a slot
is a name plus a purpose. Personal OAuth tokens (`CLAUDE_CODE_OAUTH_TOKEN`, `ANTHROPIC_AUTH_TOKEN`) are refused. The
service reads the declared slots once at start into an in-memory vault that is never consumed: each authorized run
gets a fresh copy (an environment mapping or a fresh pipe), so a second run does not find an exhausted descriptor.
Rotation is `credential set` and then a restart of the service once it is quiescent; revocation at the provider is the
administrator's job.

**Removing a credential does not stop the node (WF-008C).** On Linux the unit loads the whole credentials directory with
one `LoadCredentialEncrypted=wellforge:/etc/wellforge/credentials` line (each file is the credential
`wellforge_<NAME>.cred`, the name `credential set` encrypts it under), so a slot that is not stored is simply not loaded.
After `credential remove NAME` and a restart, the service reaches `ready`; the status file names the slot in
`credentials_missing`, the service log says it once, `doctor`'s `credentials` check fails `credential_unavailable` with the
`credential set` action, and only the attempts that need the slot are refused `credential_unavailable` (by WF-008A, before
anything starts). Everything else (recovery, status, cancel, runs that need no credential) keeps working. A file that is
present but cannot be decrypted still fails the unit before our code runs (exit 243, not restarted; doctor maps it to
`credential_unavailable`). The vault is read once at start: a change takes effect at the next restart.

AC-7 is split: WF-008B covers protected provisioning, storage, access and integrity of a slot (7.1 and the retained part
of 7.2: the value stays in the vault for later attempts and is never exposed) and local harness readiness (7.3,
`not_exercised` while the verified image has no harness). Delivery of the value into a granted worker and its
in-worker digest check are WF-008C (its AC-6.2, transferred on 2026-12-13), as is authenticated model execution (7.4). A local "auth status" is not evidence that a model API accepted a credential.

## Service behaviour

- **Recovery precedes dispatch.** The service reuses WF-007 and WF-008A recovery (fencing, unknown-effect handling,
  managed-resource reconciliation); it adds no second recovery state machine. A changed boot id alone never proves that
  remote resources or external effects are reconciled.
- **No restart storm.** A deterministic refusal (configuration, missing prerequisite, first stage, identity) writes
  `phase: refused` and exits **exit 0**, which neither launchd (`KeepAlive.SuccessfulExit=false`) nor systemd
  (`Restart=on-failure`, `RestartPreventExitStatus=3 243`; 243 is now only an undecryptable credential file, never a
  missing one) restarts. A transient failure exits **75** and is retried every
  30 s (`ThrottleInterval` / `RestartSec`). An internal error exits 70.
- **A restarted runtime gets a new epoch (WF-008C, integration.md §7.58).** When the node's Docker daemon restarts with the
  same identity (a restart of the egress guard restarts the user manager and with it the rootless daemon; a host reboot),
  the WF-008A epoch canary has exited and no container may be created until a new epoch exists. The node starts it itself
  before `ready` and again before any dispatch that finds the canary gone, through the WF-008A primitive (under the
  runtime lock, with continuity verified, the old canary kept and the change journaled `epoch.changed`). Nothing created
  in an earlier epoch can start in the new one, and the recovery barriers are unchanged. A daemon that is not back yet, or
  an epoch that cannot be started yet, is exit 75 (`runtime_unavailable`); a definite failure (another daemon on the
  socket, a look-alike canary, a missing canary image, a retired runtime) refuses `runtime_unavailable`. While the node is
  idle its status can still say `ready` after the daemon restarted: the epoch is checked at the next dispatch, before any
  container is created.
- **Epoch canaries are numbered by a stored counter (WF-008C, integration.md §7.61).** Each canary is named
  `wf-canary-<runtime>-<n>`, with `n` taken from `canary_seq` in the runtime record. The counter only increases; it is
  written together with the pending allocation, before the create. The retained history (`epochs`, the last 16) no
  longer decides the number: a node rotated more than 16 times once reused a name and then refused every start
  (`epoch_ownership_mismatch`). A record from before this fix gets a counter above every sequence it names. A pending
  allocation whose name is held by a canary the record owns (by its recorded id) is discarded, journaled
  `canary.pending_discarded`, and replaced once; nothing is adopted, stopped or removed. A name held by any object the
  record does not own is still refused. The discard covers only holders still in the retained history: a node wedged
  before this fix on an older name needs the operator (retire the runtime registration and register it again). Old canaries are kept, as before: every daemon restart leaves one exited
  container.
- **Capability gate.** Only `none` and `run-local` are granted; `unrestricted` is never written or accepted by
  `forge-node`. Controlled egress (WF-008C) is available only when its catalogue is installed and valid and the pinned
  enforcement image is provisioned (doctor's `egress` check is ok, reason `ready`); `cloud_connected` stays
  `unavailable (WF-008C)` whatever that check says.

## Controlled egress on the node (WF-008C T8)

- **Catalogue (I1).** `/etc/wellforge/egress.json` is administrator-managed configuration, like `deployment.json`:
  root 0644, installed with `sudo forge-node catalogue set < catalogue.json`, validated with WF-008A's grammar before
  anything is written, replaced atomically. The service reads it under the protected-file rules and never writes it.
  It is optional: without it every controlled-egress run is refused. `verify` checks its owner and mode when present;
  `uninstall` keeps it (configuration) unless `--purge-state`. A catalogue change never alters a running attempt: the
  policy snapshot and its digest are bound at negotiation.
- **Doctor `egress` check (I3).** `ok` with reason `not_configured` when there is no catalogue; `fail` when the
  catalogue is unsafe or invalid, when the release pins no publication of the enforcement image, or when the pinned image
  is not provisioned (the action names the exact `image pull --kind enforcement` command); `unverifiable` for a caller who
  cannot read the service state; `ok`, reason `ready`, otherwise. The relay's self-test runs per attempt, not in doctor.
- **Attempt authorizations (A1).** One root-owned record per credential-bearing attempt, in
  `/etc/wellforge/attempt-authorizations/<record_id>.json` (directory root 0755, record root 0644). `authorize-attempt`
  writes it once (it never replaces a record) as canonical JSON, so `sha256(file)` is the record digest. It names the
  exact request (`request_digest`), the procedure (`native-execute` or `native-review`: never shared), the attempt
  sequence (a retry needs a new record), the catalogue profile and its policy digest (computed from the installed
  catalogue), the worker and enforcement image Ids, the grants as `NAME=SLOT` pairs over declared slots only, and an
  expiry of at most 24 h. The concrete run and attempt are bound when the record is consumed, exactly once, in the run
  store. `verify` reports any other file, a link, or a wrong owner or mode there; `uninstall` removes the directory (a
  reinstall never inherits an unconsumed authorization).
- **Exposure records of A1 grants.** Before a granted slot reaches the worker, the run store records one
  `credential_exposures` row per grant, names only. On a node the administrator is the declaring party, through the slot
  and the record: lifetime class `static` (the node cannot vouch for a provider-side expiry), revocation path
  `manual:<slot>` (only you can revoke the credential, at its provider; removing the slot or letting the record expire
  does not revoke it), and a scope note naming the slot, the delivered name, the procedure, the attempt sequence and the
  record id prefix. The rows are append-only: rotate or revoke the provider credential yourself when an exposure needs it.

## Egress guard (Linux, WF-008C D1 amendment of 2026-12-22)

The relay is the only container with an external interface, but on a rootless node its traffic leaves the guest as
`slirp4netns` sockets of the service identity. Without a guard, a compromised relay could open a connection to any
address the guest can reach: the hypervisor's gateway (on Lima, `192.168.5.2`, forwarded to the host's own loopback
services), private networks, link-local and metadata addresses. rootlesskit's `--disable-host-loopback` blocks only its
`10.0.2.2` alias. The G1 acceptance found this (5.2b). The relay's own address policy (global answers only) still
applies, but it cannot stop a compromised relay.

The guard is a root-owned nftables table, `inet wellforge_egress_guard`, that the installer loads on Linux and that
nothing else on the guest manages. The host firewall (on macOS, the Mac's) is never touched.

- **Rule.** In the `output` hook, every socket owned by the service uid or one of its subordinate uids (the installer's
  range, which rootless containers map to) jumps to `service_identity`. There, the guest's stub resolver
  `127.0.0.53:53` is accepted over **UDP only**, and then three groups are dropped:
  - every local address of the node itself (`fib daddr type local`, plus broadcast, anycast and multicast), so a global
    address of the node is unreachable too;
  - every non-global IPv4 destination;
  - every non-global IPv6 destination.

  The non-global lists are the relay's own `FORBIDDEN_V4`/`FORBIDDEN_V6` (one source): loopback, RFC 1918, CGNAT,
  link-local and metadata, the benchmark and documentation ranges, multicast, ULA, and the IPv4-mapped `::ffff:0:0/96`.
  The relay also refuses any answer Python does not call global; the guard cannot ask Python per packet, so it adds the
  one block the tables miss: IANA's `2001::/23`, except the parts IANA marks globally reachable (`2001:1::1`,
  `2001:1::2`, `2001:3::/32`, `2001:4:112::/48`, `2001:20::/28`, `2001:30::/28`). A test checks every special-purpose
  network of the running interpreter against the guard. The relay's own tables are unchanged.
  A dropped packet never leaves the node: a UDP send fails with `EPERM`, and a TCP connect times out (Linux 6.8 retries
  the dropped SYN). Global destinations stay open to the service identity, so its registry pulls work.
- **Resolver exception.** The exception is UDP only, because name resolution needs UDP; TCP to the resolver stays
  dropped. It is accepted only after verification, never as a blanket address:
  - `/etc/resolv.conf` must name exactly `127.0.0.53`;
  - the stub's UDP and TCP listeners must belong to `systemd-resolved`'s account;
  - the stub's upstream servers must be known addresses;
  - LLMNR and mDNS must be off, globally and on every link. `systemd-resolved` sends those itself, to the local link,
    where the guard does not see them. The guard installs the drop-in
    `/etc/systemd/resolved.conf.d/90-wellforge-egress-guard.conf` (`LLMNR=no`, `MulticastDNS=no`) and removes it on
    uninstall. It reads and writes it without following links, syncs the file and its directory around the rename,
    rewrites a file it cannot read or decode, and restarts `systemd-resolved` when the file changed or when resolved
    still reports LLMNR or mDNS on.

  A truncated UDP answer cannot fall back to TCP. The hosts in the egress profiles have short answers, so this is not a
  practical limit. The stub's upstreams are queried by `systemd-resolved`, not by the service identity, so the service identity never
  reaches them directly.
- **Units.**
  - `wellforge-egress-guard.service` (oneshot, root, `egress-guard apply`, ordered after `systemd-resolved.service`;
    not after `network-online.target`, which it does not need: an upstream still missing at boot is covered by the
    minute of retries below, and without one the guard fails closed)
    loads the table atomically and verifies it. At boot it retries the verification for up to a minute while the
    resolver starts. With the node stopped, it also sends one datagram as the service uid and as both ends of its
    subordinate range, which must be refused and counted by the real `service_identity` rules; the result is logged as
    `uid_probe` in the unit's journal. The probe runs only when systemd plainly reports both the node and the user
    manager `inactive` or `failed`; any other answer, or none, skips it (a probe beside a live container would trip the
    runtime-identity guard). It then writes `/run/wellforge-egress-guard/status.json` (root 0644, in the unit's
    RuntimeDirectory, so a stopped guard leaves no status; it holds no addresses beyond the policy's own).
  - `wellforge-egress-guard-check.timer` runs `egress-guard check` every 5 s. The check is `Requisite` on the guard, so
    it never runs while the guard is stopped or restarting.
  - The node service `Requires` the guard, and the guard is `RequiredBy` the service identity's user manager
    (`user@<uid>.service`, which runs dockerd, slirp4netns and every container). So stopping or restarting the guard
    stops or restarts both.
- **Verification**, at apply and at every check:
  - the listed table equals the rendered policy, rule for rule and element for element;
  - canary probes go through their own `canary` chain, an exact copy of the policy rules with its own counters, and
    every refusal must also be counted by the rule that should refuse it:
    - marked UDP datagrams to `192.0.2.1`, `::ffff:192.0.2.1`, `2001:db8::1`, `127.0.0.1` and `::1` are refused with
      `EPERM` (the IPv6 ones may instead find no IPv6 at all);
    - a marked UDP DNS query for `localhost` to the stub is answered;
    - a marked TCP connect to the stub does not connect;
  - the resolver's identity and upstreams are checked;
  - every subordinate uid range of the account is inside the guarded range;
  - every default gateway is inside the drop list;
  - the boot wiring: the guard unit is `enabled` (a runtime-only link would not survive a reboot); both the user
    manager and the node service list it in their loaded `Requires`; the guard is ordered `Before` both and the node
    `After` it (`Requires` alone would start them in parallel); and none of the three needs a daemon-reload, so the
    loaded wiring is the one on disk. That last rule is strict at apply, which runs at every boot (where the loaded
    configuration always is the one on disk); on the 5 s check a pending reload is only logged (`observed`), so an
    upgrade rewriting the unit files, or a distro update of the `user@` template, does not stop a healthy node before
    its reload. The ordering and dependency rules are strict on every check. An edited unit left unreloaded fails the
    next apply: run `sudo systemctl daemon-reload`, then restart the guard.

  Any unexpected error counts as a failure. One failed check is re-checked once, half a second later, before the guard
  acts: a passing hiccup (a resolver restart) does not stop the node.
- **Fail closed, durably** (WF-008C, integration.md §7.60).
  - A failed check first writes a marker, `/var/lib/wellforge-egress-guard/failed-closed.json` (root 0644, a reason word
    and a time, no addresses), and fsyncs it. It then re-loads the ruleset, so enforcement is back at once if the table
    was deleted or edited, and removes the status.
  - It then stops the check timer, the node service, the user manager and the guard in one `systemctl` request, with
    `--job-mode=replace-irreversibly`. The jobs are irreversible because the timer's next check start (which verifies
    the guard active through `Requisite=`) once replaced the pending guard stop, so the guard stayed active and the
    next check re-armed it. A refused request is logged and retried unit by unit. Each step runs on its own, and a
    failing log write (a broken journal pipe) never skips one.
  - While the marker exists, nothing re-arms the guard: a check does not verify or write a status and re-issues the
    stops instead; the guard's apply refuses, so a guard restart or a reboot (the marker is in `/var/lib`) leaves the
    guard failed and nothing that requires it starts; the node reads the marker first and refuses (`failed_closed`).
  - The node refuses to become ready, and refuses every dispatch, unless the status is present, root-owned, fresh (at
    most 20 s), for its uid and for the exact policy digest, and no marker exists. The refusal is
    `egress_guard_unverified`, with the fix in `forge-node doctor` (`egress_guard` check; a marker is its own finding,
    `egress_guard_failed_closed`).
  - A status that is missing or stale is read once more, 6 s later (a late timer tick). Then, as for every other
    reason, the dispatch is refused and the node stays in phase `refused` until it is restarted.
  - To recover, find the cause in the guard check's journal, then run
    `sudo forge-node egress-guard recover`. It refuses while the node, the user manager, the check or its timer is live,
    or while any process of the service identity (its uid or a subordinate uid) remains. It then re-loads the ruleset and
    verifies everything apply does (structure, canary, the uid probe, resolver, strict wiring). Only then does it clear
    the marker, restart the guard (whose apply verifies again and writes the status), and start the timer and the
    node. Any failure before the clear leaves the marker; a failed guard restart writes it again, so the next `recover`
    verifies everything again. Without a marker it succeeds only on a running guard and node. Then run
    `forge-node doctor`.
  - The marker survives an uninstall: a reinstall after a fail-closed stays failed closed until `recover`.
  - If the marker itself cannot be written (a full or read-only `/var`), the check still re-loads the ruleset and stops
    everything, and logs the failure; that stop then lasts only until the next start, which verifies in full at apply.
  - A guard that cannot be established at apply (for example the resolver not ready within its minute at boot)
    writes no marker: nothing ran unenforced, and a later restart may arm it. The marker is for a loss after
    enforcement.
- **Stop timeout.** The installer writes `/etc/systemd/system/user@<uid>.service.d/zz-wellforge-stop-timeout.conf`
  (`TimeoutStopSec=30s`) for the service identity's user manager only; it never changes the `user@` template. systemd
  applies a unit's drop-ins in filename order whatever their directory, so the name sorts after the distribution's
  `user@.service.d/timeout.conf`. With the
  distribution's 5 s, systemd killed dockerd and containerd mid-shutdown and left rootlesskit and slirp4netns running
  after the unit stopped. Uninstall removes that file, and its directory only if nothing else is in it.
- **Fresh runtime directory on every guard restart (WF-008C, integration.md §7.64).** The installer also writes
  `/etc/systemd/system/user-runtime-dir@<uid>.service.d/zz-wellforge-guard.conf` (`PartOf=wellforge-egress-guard.service`),
  again for the service identity only. A guard restart or stop (fail-closed included) then stops the node, the user
  manager and, last, `user-runtime-dir@<uid>`, which removes `/run/user/<uid>`; the next start creates it fresh before
  the user manager starts. On a CI runner a user manager restarted on its predecessor's runtime directory hung 90 s on the
  distribution's user socket units and failed (§7.63); nothing deletes the directory by hand. The node service now
  `Requires=` the user manager (it used to only `Wants=` it): a user manager that fails to start or stops takes the node
  with it, so the node never waits without a runtime while its status names an old phase, and the gateway is closed.
  After a failed start nothing restarts the node by itself: fix the cause, then `systemctl start wellforge-node.service`
  (it pulls the user manager and its runtime directory). The guard's wiring check requires both, so an edited or removed
  drop-in fails closed. As for `user@<uid>`, a pending daemon-reload of `user-runtime-dir@<uid>` (a distribution update of
  its template, or a drop-in written but not loaded) also fails closed at apply: run `systemctl daemon-reload`, then
  `forge-node egress-guard recover`. Uninstall removes the file, and its directory only if nothing else is in it.
- **Residual window.** After a root-level change to the table (including a `flush ruleset` by another tool), up to
  about 12 s pass before the check acts: the 5 s interval, timer accuracy and the check's own run. Only root can
  change the table, and root is trusted (D1). Nothing else on the node may manage nftables.
- **Residual risks.**
  - DNS through the stub remains a channel a compromised relay could use to tunnel data. The guard authorizes
    destinations, not content (D6).
  - The service identity cannot reach any private address, so a private registry mirror or a private collector is
    unreachable from the node. That includes the node service's own connections: it runs as the same uid.
  - A node whose default gateway is a global address fails the check and does not start.
  - The guard covers the output path only. The node does not forward packets (rootless, user-mode networking).
  - `AF_VSOCK`, the hypervisor's socket family, is not IP, so nftables cannot see it. Containers cannot open it: Docker's
    default seccomp profile refuses the family (checked on Linux 6.8 with Docker 29, and probed from the relay and the
    worker in G1). The node service cannot either (`RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6`, see S-3).
    The service identity's other processes outside a container (dockerd, slirp4netns) are not filtered; reaching them
    requires escaping a container first.
- **Prerequisite.** The `nftables` package (`/usr/sbin/nft`).
- **Defense in depth on Lima.** The node's Lima template sets `networkOpts.hostLoopback: false` (a field of Lima 2.3.0,
  default `true`, checked with `limactl template validate`), so the guest cannot reach the host's loopback through the
  gateway at all. That setting is not the fix: the guard is.

## Images, publication pins and registry access (WF-008C I4)

- `image pull --kind` selects the definition the image must match, shipped in the release under
  `wellforge/<image directory>/definition.json`:
  - `worker` uses `worker-image-gate`, the published worker: the worker contract plus the I13-P1 gate runtime, with no
    harness;
  - `enforcement` uses `egress-image`;
  - `history-verifier` uses `history-verifier-image`.

  The `enforcement` definition must equal WF-008A's library pin (`forgeworker.egress.ENFORCEMENT_IMAGE`), which is
  authoritative.
- **No harness from a registry.** The Claude Code binary is not redistributed. `--kind worker-claude` is refused
  (`not_published`), for a pull and for an adoption alike, whatever definition is given. The harness image is derived on
  the node from the published worker (below).
- The images are published only to the private packages `ghcr.io/<owner>/wellforge-wf008c-{worker,egress,history-verifier}`.
  The operator creates these beforehand; the publish workflow never creates them. The workflow's pre-flight refuses to
  build unless an authenticated read of each package succeeds and every anonymous read is refused.
- A **publication pin** (`repository`, `platform` = `linux/arm64`, the platform manifest's `manifest_digest`,
  `image_id`) is required for `enforcement` and `history-verifier`, and honoured for `worker` when its definition
  carries one. A gate-runtime image's pin also records `gate_runtime_sha256`. A `worker` pin without it, or a `worker`
  pin offered with a definition that has no gate runtime, is refused before any request. The trust anchors are checked in order, each before the next is consulted: the reference is
  exactly the pinned repository and platform-manifest digest (before any request); the daemon pulls that platform; the
  inspected image Id and platform are the pinned ones (before any record is written); then WF-008A provenance. A tag is
  never resolved or trusted.
- **Private packages.** `--registry-auth-stdin` reads exactly two lines from stdin (a terminal is refused): a username
  and a read-only registry token. The token is sent once, as the Engine API's `X-Registry-Auth` header of the single
  pull request, to the reference's own registry. No Docker configuration file, `credsStore` or helper is created, so
  there is nothing to remove afterwards; no later request, record, log, error or container ever carries it (a daemon
  message that echoes it is redacted). Revoke or let the token expire after provisioning.

## The harness image (derive-harness, WF-008C integration.md §7.7)

Published images stay harness-independent. The image the Claude Code `api-key-container` mode runs is built on the node,
from the exact published worker, by a provisioning step run once per release (and again after any worker publication):

```sh
sudo -u <service> forge-node image pull --kind worker --registry-auth-stdin <worker repository>@<platform digest>  # first
sudo forge-node image derive-harness --harness claude-code
```

- **Prerequisites.** The published worker is pulled and verified (`image pull --kind worker`), and the release's
  `worker-image-gate/definition.json` carries its publication pin. `gpg` and `gpgv` are installed at `/usr/bin`
  (root-owned; on Ubuntu, the `gnupg` and `gpgv` packages); without them the command refuses (`gpg_missing`) before any
  download. The node reaches `https://downloads.claude.ai` directly (no proxy is used).
- **What it pins.** `wellforge/worker-image-claude/definition.json` `harness` (mirrored with its sources in
  `adapters/worker-image-claude/harness.lock.json`): Claude Code `2.1.334`, `linux-arm64`, the binary's sha256 and size,
  the signed `manifest.json`'s sha256, and the Anthropic signing-key fingerprint
  `31DD DE24 DDFA B679 F42D 7BD2 BAA9 29FF 1A7E CACE`, as published in the Claude Code setup documentation. Its `base` is
  the published worker's repository and platform-manifest digest; a definition whose base differs from the worker's pin is
  refused before any download.
- **As root, outside any container.** Into a fresh root-owned 0700 directory under `/var/tmp`, with size caps and a
  deadline, over HTTPS from `downloads.claude.ai` only: the public key, `manifest.json`, `manifest.json.sig`. The key's
  only primary key must be the pinned fingerprint (`gpg --show-keys`); `gpgv` must report one good, valid signature
  whose primary key is that fingerprint (a throwaway GNUPGHOME, removed afterwards); the manifest's sha256 and its
  `linux-arm64` checksum and size must equal the pin. Only then is the binary downloaded (at most its pinned size) and
  its sha256 checked. Any mismatch refuses (`bad_signature`, `wrong_fingerprint`, `manifest_mismatch`,
  `binary_mismatch`, `download_too_large`, ...) and nothing is built.
- **As the service identity.** A forked child, dropped to the service user, re-verifies the published worker under the
  adoption rules (pinned Id, platform, provenance, gate runtime digest), then makes one classic build through the
  node's rootless daemon: the context is exactly the pinned Dockerfile and the verified binary (re-hashed as it is
  sent), `FROM <worker repository>@<platform digest>`, the binary unmodified at `/usr/local/bin/claude` (root 0755),
  `DISABLE_AUTOUPDATER=1` and `DISABLE_UPDATES=1`, no RUN step, no tag, network none. The built image must be the
  worker's layers plus exactly one, with updates disabled and exactly the expected provenance labels. Its protected
  record `<state>/images/sha256-<hex>.json` adds the harness name, version, binary and manifest digests and the
  fingerprint to the WF-008A fields and the gate runtime digest; WF-008A verification then runs on the new Id.
- **Never published.** The command makes only `/_ping`, `/version`, image inspects and the one `/build` request: no
  push, save, export, load, commit, tag, pull or delete. The image has no registry name.
- **Output.** The derived image Id, its base, the harness version, the binary and manifest digests, the fingerprint
  and the gate runtime digest. Configure the Id as the scheduler's `container.harness_image` (with
  `wellforge/worker-image-claude/definition.json`), and name it as `--worker-image` in each `authorize-attempt` of the
  API-key mode: the scheduler admits that mode only with this image, after checking its record against the definition's
  pin, and WF-008A verifies it again at launch.

## Service sandboxing (S-3)

`wellforge-node.service` sets, in addition to `NoNewPrivileges`, `ProtectSystem=strict`, `PrivateTmp` and the rest:
`ProtectHome=read-only`, `PrivateDevices=yes`, empty `CapabilityBoundingSet=` and `AmbientCapabilities=`,
`RestrictNamespaces=yes`, `RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6`, `SystemCallArchitectures=native`,
`SystemCallFilter=@system-service` (`EPERM`), `ProtectKernelModules`, `ProtectKernelLogs`, `ProtectClock`,
`ProtectHostname` and `RestrictRealtime`. `verify` byte-compares the unit. Deliberately not set:
- `ProtectHome=yes|tmpfs`, which hides `/run/user/<uid>`, where the rootless runtime socket lives;
- `ProtectProc=invisible` and `PrivateUsers`, which would hide or remap the runtime processes A20 must read;
- `PrivateNetwork` and `IPAddressDeny`, because the scheduler fetches the operator-named base;
- `MemoryDenyWriteExecute`, because the interpreter's libffi closures need it;
- `RemoveIPC`, because the rootless dockerd user unit runs as the same uid.

The unit renders and is byte-pinned locally; its proof on a real Linux install is the forgenode Linux end-to-end job of the WF-008C integration CI run (not yet run).

## The scheduler and the operator gateway (WF-009 integration, T12)

`install` configures the service's target as `scheduler` (`deployment.json` `"target"`; `none` is an idle node that
dispatches and recovers nothing). Once the node is `ready`, the service runs WF-009's scheduler in the **`scheduler`
session** (unattended, as the service identity; the WF-009 `runner` session stays refused on an autonomous node):

- **Recovery first.** WF-007/WF-008A recovery and reconcile run before the gateway opens and before any dispatch. The
  serving sequence is the one `forge-sched.py serve` uses (`forgesched/serve.py`), not a second one.
- **Identity before every dispatch.** The A20 kernel-credential check runs again before each dispatch. If it refuses,
  nothing more is dispatched, the scheduler stops and the service records `phase: refused`.
- **The gateway** is `/run/wellforge/sched.sock`: owned by the service identity, group `wellforge-ops`, mode **0660**, in
  the `2750` IPC directory. Owner, group, mode and the bound inode are checked at bind and again before every accepted
  connection; anything else is refused `gateway_unsafe`. The group only lets a process connect.
- **Who may speak** is the caller's kernel peer uid, looked up in the root-owned `/etc/wellforge/operators.json`
  (root 0644): `{"operators": [{"uid": N, "roles": ["operator", "approver"]}]}`. `install` lists the recorded operator
  with both roles; an administrator adds others by editing that file (`verify` then reports the change). An ops-group
  member that is not listed is refused `caller_unknown`; a uid outside the group cannot connect at all; root is never an
  operator, and neither is the service identity (a rootless container's root runs as that uid): a file listing it makes
  the service refuse to start (`config_invalid`). Workers never see the socket (it is not in a container's mount namespace).
- **Changing operators.** The file is read once, when the service starts. After adding or revoking an operator, restart
  the service (`sudo systemctl restart wellforge-node.service`): until then the running scheduler keeps the list it
  started with. Revocation is therefore not immediate; the restart is the revocation.
- **State** (`sched.lock`, the run repository and its store) stays in the service-owned `state` directory.
- **Client.** Operators use the release's client with `--socket`:
  `python3.13 -I -S -B /opt/wellforge/releases/<id>/wellforge/forge-sched.py ping --socket /run/wellforge/sched.sock`
  (also `list`, `status`, `cancel`, `reconcile`, `approve`, `reject`, `submit`).
- **What runs** is what the node's production wiring offers (next section): a submit naming an adapter the node does not
  offer, or one whose capability is not ready, is refused before anything is created, with the action that fixes it.
  Recovery, status, cancel and reconcile always work.
- A held `sched.lock` (an administrator's upgrade child) is transient: `phase: scheduler_unavailable`, exit 75, retried.

## Execution adapters and the production wiring (WF-008C, G-A)

When the scheduler starts, the service builds its **production wiring** (`forgenode/wiring.py`) from root-owned deployment
state and the service's own protected records, and injects it into WF-009's scheduler (forgesched never imports forgenode).
Nothing has a default: each piece that is missing or invalid refuses only its own capability, is logged once with its fix
(`capability <name> refused:<reason> -> <action>`), is summarised in the status file (`capabilities`), and is a
`capability:<name>` check of `sudo forge-node doctor` with the same action.

| Capability | Source of truth | Missing or invalid |
|---|---|---|
| container runtime | the runtime `node.json` registers for the configured socket (`register-runtime`), and the runtime's data-root path from the installed layout: every attempt's dedicated controller and every reconcile verifier receive it as `--data-root` and re-read its identity (the continuity evidence `register-runtime` recorded), never from a request | no container execution; without the data root every container attempt is refused `continuity_lost` (`data_root_unverifiable`) |
| worker image | the release's `worker-image-gate/definition.json` publication pin, and the protected record `image pull --kind worker` wrote (its gate-runtime digest must equal the pin's) | no container execution; doctor names the exact `image pull` command |
| history verifier | `history-verifier-image/definition.json`'s pin and its record (`image pull --kind history-verifier`) | native gates on this backend refused `verification_unavailable` |
| Claude Code harness image | the newest protected record whose harness fields equal `worker-image-claude/definition.json`'s pin and whose base is the published worker (`image derive-harness --harness claude-code`) | the Claude Code adapter refused `harness_unavailable` |
| controlled egress | `/etc/wellforge/egress.json` and the enforcement image, re-read at every submit and dispatch (see "Controlled egress on the node") | controlled-egress runs refused, with the reason |
| credentials | the service's vault (above) | the attempts that need a missing slot refused `credential_unavailable` |
| attempt authorizations | `/etc/wellforge/attempt-authorizations/`, read at every dispatch | the attempt refused `authorization_refused` |
| adapters | `/etc/wellforge/adapters.json` (`adapters set`) and `deployment.json`'s execution profile | no adapter offered; a refused one is offered as a refusal that carries its action |

**`adapters.json`** (`sudo forge-node adapters set < adapters.json`, then restart the service). Root chooses which adapter
a name selects and its few settings; where the code is, and which image and CLI it uses, are fixed by the release:

```json
{"schema": "wellforge-node-adapters/1",
 "adapters": {"claude-code": {"kind": "claude-code", "model": "claude-haiku-5-5", "credential_slot": "ANTHROPIC_API_KEY",
                              "max_turns": {"native-execute": 4, "native-review": 2}, "max_output_tokens": 2048},
              "synthetic-acceptance": {"kind": "synthetic-acceptance",
                                       "deliverable": {"path": "hello.txt", "content": "hello\n"},
                                       "digest_probe": {"name": "ANTHROPIC_API_KEY", "expected_sha256": "<sha256 of the stored value>"},
                                       "egress_probe": {"host": "example.com", "port": 443, "via": "proxy", "expect": "allowed"}}}}
```

- **The egress probe's host must not be `example.org`.** WF-008A's egress self-check, run through each attempt's relay before
  the worker starts, uses `example.org` as its fixed denied host; a profile that allows it fails that check on every attempt
  (`egress_unverified`). The acceptance window uses `example.com`.
- **The name is the kind.** A run request names its adapter (`harness.adapter`) from a closed list: `claude-code` or
  `synthetic-acceptance` (`fake` exists only for in-process tests and every node refuses it). So each entry's name must be
  its `kind`; anything else could never be selected and is refused by `adapters set` (`config_invalid`, reason
  `name_not_kind`), and by the service if the file is written by hand.

- **`claude-code`** (production): WF-009's Claude Code adapter in its `api-key-container` mode only, from the release
  (`<release>/wellforge/adapters/runtime`), run in the node-derived harness image under controlled egress. The key is the
  declared slot (`credential_slot`, default `ANTHROPIC_API_KEY`), granted per attempt only through an A1 record.
  Required limits:
  - `max_turns`: `--max-turns` per procedure, `native-execute` and `native-review`, each an integer in 1..50;
  - `max_output_tokens`: the per-request output cap (`CLAUDE_CODE_MAX_OUTPUT_TOKENS` in the CLI's hard settings), 256..64000.

  On the pinned CLI, one invocation makes exactly `max_turns` Messages requests, plus 7 configuration requests to the same
  host (measured: `scripts/tests/claude-code-apikey-limits.test.py`). `--max-turns` is not a request bound in general:
  the CLI's retries on provider errors were not measured. Optional: `bare`, `timeout_s`.
- **`synthetic-acceptance`**: a deterministic adapter shipped in the release for installed-node acceptance and the
  installed-artifact CI job. It replaces only the model: it writes the configured deliverable, answers the review, runs the
  in-worker credential digest probe (`forgeworker/digest_probe.py`: match, mismatch or absent, never a value) and
  optionally one egress probe (a `CONNECT` through the attempt's proxy). `hold_s` (0 to 3600, shorter than `timeout_s`)
  makes the turn last that long after the probes, as a long model turn would, so the installed-node acceptance can
  restart the service, kill the relay or cancel while an attempt runs. Submit, A1, grants, container, egress, gates,
  history verifier and state are the production ones. It never reaches a provider (provider API hosts are refused) and
  cannot skip authorization: naming `digest_probe` makes the probed slot a required credential, so the attempt needs its
  A1 record. It is offered **only on a synthetic acceptance node** (`install --acceptance-profile synthetic`); doctor
  then reports the profile first, as a banner. On a production node the entry is refused when the service starts and a
  submit naming it is refused `harness_unavailable` with the action; it also re-reads `deployment.json` at every submit.
- The in-process test double (`fake`) is never offered: the name and the kind are refused by `adapters set`, and the
  scheduler refuses a test double again when it loads adapters.

## Runtime identity on Linux (decision A20)

The service identity boundary is checked from **kernel credentials**, never from configuration. systemd's `User=` calls
`initgroups()`, so an empty `SupplementaryGroups=` keeps whatever groups the account database (and NSS or PAM) gives the
account; that is not proof of anything.

The node service reads `/proc` itself (all world-readable): its own credential before it reads the release
(`identity_conflict`, reason `service_credential`), and, after the runtime is up and before `ready`, every process under
the node unit or the account's user manager, or holding one of the account's ids (reason `runtime_identity`):

| Class | Rule |
|---|---|
| node service, user manager, host-namespace runtime (rootlesskit, slirp4netns, `dockerd-rootless.sh`) | real, effective, saved and filesystem uid and gid are exactly the service ids; supplementary groups at most the service group; no capabilities |
| user-namespace runtime (dockerd, containerd, shims, containers) | the namespace maps only onto the service ids and the account's root-owned `/etc/subuid`/`/etc/subgid` ranges, and every id is inside them |
| anything else in scope | fails closed (`unknown_process`, `foreign_mapping`) |

The node service, the user manager, rootlesskit, dockerd and containerd must all be present. Unreadable `/proc` or an
unsafe subid file is `identity_unverifiable`. `doctor` reports `runtime_identity` with the offending processes and the
action (fix the account's groups in the account database, NSS or PAM, then restart the user manager and the node). The
check is handed to the scheduler so it can be repeated before each dispatch once WF-009 is integrated. The CI Linux job
proves it with an independent `/proc` reader, real file-access probes (negative controls for a foreign group, root's
group and `adm`; a positive control) and a fail-closed run with a group added to the account.

## Image store (WF-008C amendment of 2026-12-14)

The node's identity model for images is the **config-digest image Id**: WF-008A anchor 2 (`forgenode/images.py`), every
publication pin (`published.image_id`), the canary and the A1 `--worker-image` / `--enforcement-image` comparisons. Docker
29 uses the containerd image store by default on a fresh install, and there `GET /images/<ref>/json` returns the manifest
digest as `Id`. `image pull` refuses that `image_id_mismatch`, and must (integration.md §7.16). This amendment to the WF-008B
deployment contract (decisions.md "Docker image-store compatibility") therefore pins the node's dedicated rootless dockerd
(Linux) to the **classic image store**:

- **Mechanism.** `forge-node install` writes `/etc/wellforge/docker-daemon.json` (root `0644`, a layout entry like
  `deployment.json`). It holds Docker's documented `"features": {"containerd-snapshotter": false}` and an explicit
  `"storage-driver": "overlay2"`, so the daemon can never fall back to another driver: if overlay2 cannot be used, dockerd
  fails to start. The user unit `wellforge-docker.service` runs
  `ExecStart=/usr/bin/dockerd-rootless.sh --config-file=/etc/wellforge/docker-daemon.json` (the script forwards its
  arguments to dockerd). With `--config-file`, dockerd reads only that file, so the service identity's own
  `~/.config/docker/daemon.json` is never read and can neither override nor conflict.
- **Effective, not declared.** `forgenode/imagestore.py` judges what the daemon itself answers on `GET /info`. Only
  `Driver` `overlay2`, with a well-formed `DriverStatus` that names no containerd snapshotter (no `driver-type` row, no
  `io.containerd.snapshotter` in any row), is accepted. Anything else is `image_store_unsupported` with a closed reason:
  `containerd_snapshotter`, `driver_unsupported`, `driver_missing`, `driver_status_missing`, `driver_status_malformed`,
  `info_malformed` or `daemon_unreachable`. A missing or malformed answer is never assumed to be classic.
- **Where it is enforced.**
  - `install`: right after it starts the runtime (bounded wait). A refusal fails the install before anything is
    registered or loaded.
  - `verify` (read-only, file level): the configuration file exists, is root-owned `0644` and byte-equal. A finding names
    both sha256 digests. The installed unit must carry `--config-file`, else the finding is `config_flag_missing`.
  - `doctor`: the row `runtime_image_store`, from the live `/info`, asked as the service identity. Run it as root.
  - The node service: before `ready` and again before every dispatch, next to the A20 check. A mismatch refuses
    (`phase: refused`, code `image_store_unsupported`, exit 0, not restarted). `status.json` names
    `capabilities.runtime_image_store` once the check passes. An unreachable daemon gets one re-check after 3 s.

  The action in every case: run `forge-node verify`, restart the runtime
  (`systemctl --user --machine=wellforge@.host restart wellforge-docker.service`), then re-check with `forge-node doctor`.
- **Existing nodes are never switched silently.** The first install step judges an existing runtime data root
  (`/var/lib/wellforge/home/.local/share/docker`) before anything changes.
  - An absent or empty data root is a fresh node.
  - A node whose root-owned configuration is already this release's is already switched.
  - A daemon that already runs the classic store is kept as it is: its resources stay, nothing is stopped.
  - A daemon that runs another store and holds nothing (no image, container or volume, no network beyond `bridge`, `host`
    and `none`) is stopped, then started with the new unit and configuration. It is the only node switched automatically.
  - Every other existing runtime is refused with `image_store_migration_required`: it holds resources under another store,
    they cannot be counted, or its daemon does not answer, so resources could be hidden. Nothing is changed or deleted.
- **Scope.** Linux only. Docker Desktop, the Mac host, the Lima guest's Docker, the CI runners' rootful daemons and
  every other Docker daemon are untouched. No image pin, image definition or identity check changed.

### Migrating an existing node

`image_store_migration_required` carries this procedure in its detail (`forgenode.imagestore.MIGRATION_PROCEDURE`; the
docs test pins the two together). Nothing in it is automatic:

1. Stop dispatch: stop wellforge-node.service and make sure no attempt or obligation is open (the quiescence `forge-node uninstall --purge-state` would require); reconcile open ones first with the scheduler and the WF-008A runtime tools.
2. Inventory the runtime as the service identity (docker image ls --all --digests, docker ps --all, docker volume ls, docker network ls) and keep that record with the node's evidence.
3. Reconcile every container, volume and network against the node's obligations (WF-008A `forge-worker runtime` retire and cleanup for the registered runtime); nothing of an open attempt may be removed.
4. Remove the remaining resources deliberately (docker rm, docker volume rm, docker network rm, docker image rm), or, as an administrator, retire the runtime and move its data root aside; forge-node never deletes them.
5. Re-run forge-node install: it writes the classic-store configuration, restarts the now empty runtime and verifies the effective store through the daemon.
6. Pull the pinned images again into the classic store (forge-node image pull as the service identity), then retire the old runtime registration if it is still active and run forge-node register-runtime with the classic-store canary Id.

### Operational consequences

- Images are pulled **into the classic store**. Pull them after the switch: a containerd-store copy is not visible to
  the classic store, and it was never accepted anyway.
- An upgrade or reinstall of a node that predates this amendment either switches its empty runtime or stops with the
  procedure above. A node that already holds pulled images needs the explicit migration.
- `uninstall` keeps `/etc/wellforge/docker-daemon.json` like the deployment configuration, and `--purge-state` removes it.
  A reinstall therefore recognises a node that was already switched.
- First real run, still to be checked on Docker 29.10.2: that dockerd accepts the configuration, and that rootless
  overlay2 works on the node's kernel (Ubuntu 24.04, kernel 6.8: supported). If not, the runtime fails to start and
  `install` stops with `image_store_unsupported` (`daemon_unreachable`). It never falls back.

### Future requirement: containerd-aware image identity

The classic store is a bounded compatibility decision for the current runtime generation, not a portability assumption.
Docker's direction is the containerd image store. Supporting it means making the image identity store-aware: resolve and
compare the config digest under the containerd store, or move pins and A1 to a store-independent identity. That touches
WF-008A anchor 2, the canary and the A1 grant comparison. It is a recorded future requirement (decisions.md), not part of
this amendment.

## Boot recovery classes

| Class | When | Human |
|---|---|---|
| A | FileVault off, a planned `fdesetup authrestart`, Linux without interactive disk unlock | none |
| B | FileVault on, macOS 26 Apple silicon with Remote Login: unlock over SSH in preboot (UNVERIFIED on the reference host; preboot has no Tailscale, so a LAN path is needed) | remote |
| C | FileVault on and no network path in preboot | on site |

`doctor` reports the class. WF-008B never changes FileVault and does not recommend disabling it.

## Limitations (current)

- **The egress guard is Linux only.** The macOS node path is deferred (A19), so it has no guard; its Lima template
  carries `networkOpts.hostLoopback: false` as defense in depth only. The guard has a detection window of up to about
  12 s after a root-level change to its table.
- **Native macOS autonomous deployment is deferred (A19)**; the history below is kept as the record. Its real-host
  identity-boundary acceptance **failed** (2026-12-12) and is not re-marked. Two window attempts stopped safely on installer defects, all fixed: a
  stale account cache (A15), and a privilege-drop check that read the directory group list (A16). The second attempt
  also corrected the Lima disk name (A17). Its continuation stopped at the real-host permission fixture: the drop
  imported `ctypes` after it, from the root-only staging tree (A16 addendum: everything is prepared before the drop).
  The next continuation installed and provisioned the node, then found the Lima processes carrying the service account's
  directory groups: launchd's `UserName` with `InitGroups=false` never calls setgroups(). The window was then paused
  (2026-12-12: Lima stopped gracefully, both jobs disabled, verified from the pause log); the Lima job now starts a root launcher that performs the same verified drop
  before exec'ing `limactl` (A18). On the host that launcher held (Lima ran with groups `[309]`), but the Virtualization
  XPC service that runs the VM did not, which ended the window and led to the scope amendment. The paused install stays
  on the reference host with both LaunchDaemons disabled.
- **System keychain caller isolation is unproven** until the D2 proof runs on the host. If it fails, the keychain
  mechanism is not adopted (no plaintext fallback); a root-only file keychain is the named alternative.
- **Lima items UNVERIFIED** on a running VM: ssh over vsock, that no guest port other than the Docker socket is
  forwarded, `_wellforge` as the guest user, the provision script, and `vz` start from the root launcher's verified drop
  without a GUI session.
- **Dispatch on a real node is not yet evidenced:** the production wiring and the synthetic acceptance adapter are tested
  in-process on an installed-like layout without Docker, and `forgenode-installed-acceptance.test.py` (check-all and CI)
  stages the real bundle with `forge-node stage`, installs it into a staging root and runs the **installed** release's
  own service: its wiring, gateway and scheduler admit a native controlled-egress submit from the installed
  `forge-sched` client naming `synthetic-acceptance`, the administrator's A1 record is found by the wired reader, and
  each missing piece (no `adapters.json`, a production deployment, the test double named, no history-verifier record, no
  credential, a release without `forge-state.py`, the native plan, the adapter module or the gate closure) is refused
  with its diagnostic. It stops at the first dispatch, before any container. A run on an installed node is the job of the
  installed-artifact CI job (`forgenode-installed-acceptance`, added and not yet run) and of the G1 window. A SIGKILL in the middle of an attempt was exercised only on the shared serving core (WF-009 scenario
  s04, host and container backends in CI), not on a real node.
- **Refusal wording:** a submit on a release without its workflow state engine (`forge-state.py`) is refused
  `plan_not_executable`, reason `forge_state_unavailable`, with the action (`forge-node verify`, then reinstall); before
  WF-008C track D it dropped the connection without a reply. A submit naming a node-refused adapter carries its action; a container piece that is not ready
  (worker, history verifier, harness image) is refused with WF-009's own code and reason, and its fix is in doctor, the
  status file and the service log, not in the refusal text. On the real node the e2e kills the service and shows it
  restarts, takes the lock over and serves again.
- **Draining** for upgrade and `restart --when-idle` stay manual (A11): the upgrade refuses a non-quiescent store and
  never uses SIGTERM to make a node quiescent.
- There is **no published worker image** yet, so a real host stops after `install` (runtime up, control plane not
  loaded): `image pull` and `register-runtime` wait for one. Publication (private GHCR, `linux/arm64`, pinned by
  digest) is WF-008C's, through a dedicated authorized workflow; until a release carries the pins, `image pull --kind
  enforcement|history-verifier` is refused (`unpublished`).
- **Upgrade** is manual and never automatic: it requires quiescence (WF-007 predicates, WF-009's `sched.lock`), refuses
  an interpreter change and any rollback across the store schema's point of no return.
- An `install` **interrupted during identity provisioning** (accounts created, `deployment.json` not yet written) is
  not resumable: a rerun refuses the unowned accounts and `uninstall` needs the configuration. The node stays
  non-ready; recovery is the guarded manual procedure in `docs/NODE-PROVISIONING.md` §7.1 (recorded debt).
- One node per host; no fleet management, no image building, no general toolchain provisioning.
- Linux bundles are staged on Linux (the CI job publishes the digest).
