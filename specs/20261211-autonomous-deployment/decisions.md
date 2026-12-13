# Decisions: WF-008B autonomous deployment

Maintainer decisions are binding. Agent decisions are routine choices that the 2026-12-11 approval authorized.

## Maintainer (2026-12-11, design approval)

- **D1. Runtime identity.** Lima runs under `_wellforge` (macOS) and rootless dockerd under `wellforge` (Linux). Both are
  trusted infrastructure inside the TCB. There is no separate VM identity and no change to the Docker socket trust policy.
  The residual is documented: a runtime escape is a control-plane compromise. Workers get no runtime socket, no host
  mount, no privileged capability and no control-plane state.
- **D2. macOS credential bootstrap.** Approved conditionally: a minimal privileged bootstrap that reads the System
  Keychain becomes the reference only after the five-part proof (plan §5.3) passes on the real host. Trusting
  `/usr/bin/security` in an ACL is not evidence of caller isolation. There is no persistent root broker and no plaintext
  fallback. If the proof fails, that part stops and the smallest viable alternative is presented. Linux: systemd
  encrypted credentials, subject to verified platform support.
- **D3. Credential type.** `ANTHROPIC_API_KEY` is the reference organizational credential, and the model stays
  provider-independent. No personal OAuth collection or persistence. AC-7 is split into 7.1–7.4; WF-008B verifies 7.1–7.3
  where supported; 7.4 is a mandatory WF-008C/cloud-rollout scenario. Synthetic credentials only, no paid calls, no
  weakening of the capability gate.
  - **D3 amended (maintainer, 2026-12-13): see "D3 amendment: AC-7.2 worker delivery transferred to WF-008C".** WF-008B
    verifies 7.1, the retained part of 7.2 and 7.3; the worker-delivery part of 7.2 is WF-008C AC-6.2 / I15. The text
    above is the original decision and stays as written.
- **D4. Host provisioning.** Independent implementation and non-disruptive verification are approved. Real privileged
  provisioning of the Mac Studio is a separate checkpoint (no users, system directories, LaunchDaemons, System Keychain,
  Lima instance, security settings, service restarts, reboot or logout until approved). Lima 4 vCPU / 6 GB / 20 GB is
  accepted for planning. FileVault is preserved and is never a prerequisite to disable; boot recovery classes A/B/C are
  documented.
- **D5. Scope.** One node per host. Images are pulled by authorized digest with provenance. No image build, no general
  toolchain provisioning, no automatic upgrade, no fleet. Upstream artifacts are pinned and verified, and Homebrew copies
  are never trusted. Install goes through an independently verified privileged path. Upgrade requires quiescence, and
  rollback never crosses an incompatible schema.
- **D6. Gateway.** The direction is a dedicated `_wellforge_ops` group and a group-accessible socket in a separate IPC
  directory. Group membership is transport only; authorization comes from the kernel peer uid checked against the
  protected operator configuration. It is implemented only after WF-009 merges.

## Agent (routine, authorized)

- **A1.** Permanent refusals exit 0 with `phase: refused` in the status file. Transient failures exit 75. This is the
  only mapping that stops launchd's `KeepAlive={SuccessfulExit:false}` from restarting a refusal, and it is used on Linux
  too, so there is one rule.
- **A2.** Our own LaunchDaemon for Lima, not `limactl autostart`. The generated plist would name the operator-writable
  Homebrew `limactl`.
- **A3.** Git is not bundled: macOS uses the root-owned CommandLineTools git (the `/usr/bin/git` xcrun shim is refused),
  Linux uses the distro git. Docker packages on Linux are an administrator prerequisite that `doctor` checks.
- **A4.** python-build-standalone `cpython-3.13.18+20261208` (two days old at pin time, the same 3.13.18 the repo's
  mise uses) and Lima 2.3.0. Each sha256 is recorded from two upstream statements: the release `SHA256SUMS` and the
  GitHub asset digest.
- **A5.** `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_AUTH_TOKEN` are refused as node slots (D3, no personal OAuth).
- **A6.** The writer of the credential hand-off is double-forked, so no root process outlives the payload write and no
  zombie stays under the service.

## Design review (2026-12-11, one independent review, APPROVE WITH CHANGES)

All eight blocking findings were folded into plan.md before implementation. B1: the bundle has no symlinks and the
system-tool step verifies the inventory, not only the hashes. B2: the expected digest comes from CI for the same commit.
B3: root never writes under a service-owned path; refusals go through `service --refused`. B4: deterministic refusals
exit 0. B5: systemd 243 is not restarted and is mapped to `credential_unavailable`. B6: the interpreter path is stable
across releases; an interpreter change is refused until WF-008A gains an update operation (recorded debt). B7: WF-007's
own terminal predicates, one schema version, the point of no return, the scheduler lock. B8: the pinned step order.
Non-blocking N1-N12 were applied, or recorded as T12 notes. N11 renamed the root configuration to `deployment.json`.
- **A7 (superseded by A16).** After the drop on macOS, `os.getgroups()` is the account's directory group list, and `setgroups()` does not
  change it. The drop check therefore tolerates exactly `everyone` (12) and `localaccounts` (61), and refuses any other
  membership. The real list is an outcome of the real-host window (plan §11 item 5).
- **A8 (non-blocking, recorded).** The root bootstrap reads its configuration through `forgeworker.fs`. Importing that
  module also imports every module that `forgeworker/__init__.py` imports, so the root process loads more modules than
  it uses. They all come from the same protected, verified release, so no untrusted code runs as root. Making the root
  import surface smaller would need a change to the WF-008A package `__init__`; it is deferred and not done here.
- **A9.** `credential set` on macOS cannot name the keychain in argv, because `security` only prompts for the value
  when `-w` is the last argument. The item goes to root's default keychain, then is looked up in
  `/Library/Keychains/System.keychain`, and the command fails (`not_in_system_keychain`) if it is not there. Root's default
  keychain is confirmed in the real-host window.
- **A10.** Linux identities also take explicit ids from 300-499, so `plan` prints them before anything runs. Subordinate
  id ranges start at 1000000000, above shadow's default allocation, so they cannot overlap a login user's range. A pending
  or ready task blocks quiescence (plan §4: "every task/attempt terminal"); WF-009 may prefer a drain-only rule at T12.
  `deployment.json` survives an uninstall unless `--purge-state`, so a reinstall reuses the same ids (N12).
- **A11.** `forge-node restart --when-idle` (plan §5.4) and the upgrade orchestration (plan §4 steps 2–5) need a drain
  through WF-009's gateway, so they move to T12. Until then rotation and upgrade are manual: confirm quiescence with the
  `lifecycle.py` rules, then stop and start the service through the service manager. `install` also takes the
  canary as a worker-image Id that is already present in the runtime. Pulling the authorized worker image
  (`images.pull`) before `register_runtime` waits on a published image (plan §12); without one, the window stops after
  the runtime is up.
- **A12 (T6).** Lost runtime continuity is a permanent refusal (`runtime_unavailable`, reason `continuity_lost`, exit 0),
  not a transient one. Continuity is lost when the daemon id, the sentinel, the data-root evidence or the endpoint
  changes. A restart cannot bring back a lost daemon identity, and retrying would hide a replaced runtime from the
  operator. Only the reasons meaning "daemon not up yet" keep the bounded wait. `images.py` reaches the Docker API
  through WF-008A's private `_Conn`, without editing it, because `DockerClient` deliberately has no pull. Its endpoint
  and peer checks still run. A WF-008A refactor of `_Conn` must keep `forgenode-images.test.py` green. The runtime's
  data-root evidence has exactly one definition, `Layout.runtime_data_root`, used by install and service.
- **A13 (T9 finding).** The canary of WF-008A's runtime registration must be an image Id already in the node's own
  daemon, and that daemon exists only once `install` has started it. So `install` without `--canary-image` stops once the
  runtime is up, and does not load the control-plane service. The operator then runs:
  1. `credential set`;
  2. `image pull` as the service identity;
  3. `forge-node register-runtime --canary-image sha256:<Id>`, which registers the runtime and then loads the service.

  This replaces the two-pass install the CI job needed. A fresh node never starts its control plane before its slots
  and its runtime exist. `install --canary-image` keeps the one-shot path for a daemon that already holds the image.
- **A14 (T9 finding).** Every launch of the bundled interpreter is `-I -S -B`. This covers the printed install
  line, the LaunchDaemon and systemd `ExecStart` argv, the bootstrap's exec of the service, the runtime registration
  and the proof driver's check of the installed plist. Under `-I -S` alone, Python writes `encodings/__pycache__` at
  start-up, before `forge-node.py` can set `sys.dont_write_bytecode`. As root that lands inside the root-owned tree,
  and the installer's re-check and `verify` then refuse the tree. The real Linux install found this.
- **A15 (T11 finding, first macOS window attempt; maintainer-approved remediation 2026-12-12).** After an account
  mutation, `install` re-checks the account on macOS through a fresh process. That process is the interpreter that
  passed the first stage, given by absolute path and started with `-I -S -B`, an empty environment, stdin `/dev/null`
  and cwd `/`. It reads the account through the same `pwd`/`grp` calls the service uses
  (`identity.FRESH_READER`), and malformed output fails closed.
  - Why: the installer process's own libinfo cache answered the ops-group lookup with the record as it was before
    `dseditgroup` ran, and a cache like that may stay stale for the whole life of the process.
  - Each mutation runs once. Only an absent observation is polled, every 0.25 s for at most 15 s, and the fresh
    process is never assumed to see the change at once. A conflict is raised immediately.
  - No global cache is flushed and no directory service is restarted.
  - Linux keeps its single in-process re-check.
- **A16 (T11 finding, second macOS window attempt; maintainer-approved remediation 2026-12-12). Supersedes A7.** Both
  privilege drops, `lifecycle.drop_to` (install's service-identity children) and the bootstrap's drop before exec, call
  one function, `forgenode.privdrop.drop`. It runs `setgroups([])`, `setgid`, `setuid`, then proves the result: real
  and effective ids exactly `uid:gid`, no group in the process credential but `gid`, and `setuid(0)` refused with
  `EPERM`. Any other outcome refuses, with no tolerated group.
  - Why: on macOS Python's `os.getgroups()` is `getgroups$DARWIN_EXTSN`, the account's directory list with nested
    groups. On the host, `_wellforge`'s list was `[12, 61, 100, 309, 701]` while its credential held `[309]`. The old
    lifecycle check read the directory list, so the dropped child exited silently (step 25, "ended without a result").
    A7's `{12, 61}` tolerance would have refused 100 and 701 at the first service start.
  - The credential is read through libSystem's plain `getgroups` symbol, the system call: loaded by absolute path,
    declared `(int, uint32 *) -> int`, a 16-entry buffer (XNU `NGROUPS`). An error, a negative count or a count above
    the buffer is `groups_unverifiable`, and the drop refuses. Linux reads `os.getgroups()`, as before.
  - Why the credential's list bounds group authorization (XNU `kern_prot.c`, `kern_credential.c`): `setgroups()`
    installs the list with `KAUTH_UID_NONE`, which sets `CRF_NOMEMBERD`, so the credential opts out of the directory
    resolver. `setgid()` writes the egid into `cr_groups[0]`, and `setuid()` keeps the opt-out.
    `kauth_cred_ismember_gid` serves mode bits, ACL entries (through the GUID-to-gid mapping) and `chown`. For an
    opted-out credential it answers from `cr_groups` alone. The well-known "everybody" GUID matches every credential,
    root and `nobody` included, so it grants no supplementary access.
  - The kernel list alone is not proof. A credential that never called `setgroups()` is resolved through the
    directory. On the host, the operator's login credential, whose kernel list has no 310, was allowed to `chgrp` a
    file to 310. The guarantee therefore rests on the sequence, and that is why the shared function performs the
    whole drop rather than only checking it.
  - A child that fails reports a structured error; it never exits silently. A drop that is not proven raises
    `identity_conflict`, naming the failing reason, the requested and observed ids, and the credential's groups. The
    parent adds the child's exit status or terminating signal. A missing, empty or malformed result is still
    `install_unsafe`, and so is a non-zero exit after a value. No environment or credential data is reported.
  - Account membership checks are unchanged: the identity checks that refuse an admin or shared membership, and the
    ops group, stay where they were.
  - **Nothing is loaded after the drop (A16 addendum, third window finding).** Install runs from the root-only
    staging directory (`incoming/`, 0700), so a child that has dropped to the service uid cannot load any module.
    The first A16 version imported `ctypes` lazily on its first group read, which came after the drop, and failed with
    `ModuleNotFoundError` (the real-host fixture caught this before any install). Now the drop prepares the group
    reading first: it loads `ctypes` and libSystem, declares `getgroups` and calls it once, while still root. A
    failure there refuses before any identity call (`groups_unverifiable`, stage `before_drop`). After the drop only
    the prepared binding is called; without one the read refuses, and nothing is imported.
  - Step 25 likewise runs its child with a `prepare` that, as root and before the drop, calls the macOS layer readers
    it uses (`physical_host`, `os_install`; read-only system calls). Their dependencies were established on the real
    path: with the pinned 3.13 interpreter it is exactly what the binding loads, but Python 3.14 also imports
    `ctypes._layout` lazily when a `Structure` is defined. Exercising the path itself, rather than listing imports,
    keeps the closure right across interpreter versions. Linux prepares nothing, as before.
- **A17 (T11 finding, second macOS window attempt).** The Lima instance disk is `<LIMA_HOME>/wellforge-node/disk`, not
  `diffdisk`. In Lima 2.x, `pkg/limatype/filenames` names it `Disk`, and `diffdisk` is only the legacy name kept for
  migrated instances. `limactl create` writes it: on the host, after step 24, the instance held `disk` (20 GiB, owner
  309) and no `diffdisk`. `layout.vm_disk`, and with it the registered runtime data root, follow that name. No VM is
  started to create it.

- **A18 (T11 finding, fourth macOS window run; maintainer-approved remediation 2026-12-12).** The Lima LaunchDaemon
  starts a protected root launcher, `forge-node.py lima-launch --config <deployment.json>` (`forgenode/limalaunch.py`),
  which performs the A16 drop and then execs `limactl`. launchd's `UserName`/`GroupName`/`InitGroups` are no longer used.
  - **Finding.** After the A16 continuation (exit 0, 2026-12-12 10:21Z), the job ran as 309:309 but every Lima process
    carried the kernel groups `[12, 61, 100, 309, 701]` (sysctl `kinfo_proc`, read-only). launchd with
    `InitGroups=false` calls neither initgroups() nor setgroups(), so the credential never opts out of the directory
    resolver (no `CRF_NOMEMBERD`, A16). That breaks the plan's "service identity in no supplementary group" invariant;
    the maintainer refused to accept it as a residual. A controlled pause was approved; it ran 2026-12-12 12:40Z
    (graceful stop, `launchctl disable`, bootout once stopped, no kill; evidence.md records the verified log).
  - **Launcher contract** (one process, nothing forked, no persistent root supervisor):
    1. refuse unless macOS and euid 0; `chdir("/")`; argv exactly `--config <layout deployment.json>`;
    2. root-owned configuration; the same identity pre-check as the node bootstrap (`forgenode/rootjob.py`, shared);
       the running interpreter is the layout's pinned one;
    3. the Lima version from the root-owned release record of the configured release; `limactl` of that version must be
       a root-owned, single-link, non-setid, not group/other-writable regular executable under a root-owned chain;
    4. `privdrop.drop` (prepare, setgroups([]) -> setgid -> setuid, verified);
    5. only then, as the service identity: stdin `/dev/null`; `<logs>/lima.log` opened through WF-008A `fs` (owner-only
       chain, `O_NOFOLLOW`, regular, one link, 0600, append) onto stdout and stderr, replacing launchd's root-only
       descriptors (`/Library/Logs/WellForge/lima-launch.log`); every other descriptor closed;
    6. execve with the fixed argv `[limactl, start, --foreground, --tty=false, wellforge-node]` and the fixed
       environment `{LIMA_HOME, HOME, PATH}`.
  - **Exits.** Every refusal is deterministic and exits 0 after one closed line, so `KeepAlive={SuccessfulExit:false}`
    never loops; an unexpected exception exits 70 (restart after the throttle); once Lima runs, its exit drives launchd
    as before. The launcher imports no credential code (`forgenode.secrets`, `bootstrap`, `forgeworker.credentials`).
  - **doctor** gains `lima_identity`: the running job's kernel credential (real, effective and saved uid/gid, groups a
    subset of {gid}), read with sysctl after checking the `kinfo_proc` layout against doctor's own process.
  - **What it does not cover, verified on the host only.** A forked or exec'd descendant inherits the dropped
    credential. Helpers the OS launches on Lima's behalf are not descendants: the Virtualization XPC service that runs
    the VM and `distnoted` (observed with ppid 1 and uid 309). Their credential is launchd's choice. The real-host
    acceptance reads every uid-309 process and classifies it; if the VM's XPC service still carries directory groups,
    the boundary is not established and the window stops for a decision.
  - **Process classification at acceptance.** Strict (exactly 309:309, kernel groups `[309]`): the host agent, its
    descendants, the Lima-path daemons (ssh mux) and the Virtualization XPC service (which must be present). Any
    other uid-309 process fails closed. The one exception is evidence-based, not name-based: `distnoted` passes only
    if the running pid satisfies Apple's code requirement for `com.apple.distnoted`, its parent is launchd, it is not
    a descendant of the job, and it holds no WellForge file, runtime socket or network endpoint (lsof). Its identity
    and groups are recorded. Residual: that Apple helper keeps the account's directory groups.
  - ~~Linux is unchanged (systemd `SupplementaryGroups=` already gives an empty list).~~ **Corrected 2026-12-12 (A20):**
    that line was wrong. An empty `SupplementaryGroups=` keeps the list `initgroups()` builds from the account database
    (systemd v255 `exec-invoke.c`), so it proves nothing about the boundary. Linux now verifies kernel credentials (A20).

## Platform scope amendment (maintainer, 2026-12-12)

- **A19 - Linux is the autonomous target for this milestone; native macOS autonomous deployment is deferred.**
  - **Why.** On the real host (`10-continue`, 2026-12-12) the A18 launcher held: Lima ran as 309:309 with kernel groups
    `[309]`. But the VM runs in `com.apple.Virtualization.VirtualMachine.xpc`, an Application-type XPC service that
    launchd spawns in the user domain with `initgroups()` from the directory: groups `[12, 61, 100, 309, 701]` (12 and 61
    implicit, 100 and 701 nested). No supported mechanism constrains that credential without changing system groups,
    Apple services or entitlements, which are out of bounds. The fail-safe paused the node. Options A (accept), B (another
    driver) and C (re-scope) were weighed; C was approved as an explicit scope revision.
  - **What it means.** Linux is the supported autonomous target. macOS stays a supported trusted-development platform.
    Native macOS autonomous deployment is an **outstanding capability, not a passed acceptance criterion**: the failed
    macOS acceptance evidence is retained as FAIL (evidence.md) and is never re-marked.
  - **One table.** `forgeworker/support.py`: `AUTONOMOUS_PLATFORMS = ("linux",)`, `DEFERRED = {"darwin": ...}`. Read by
    every entry point that can make a node autonomous or run it unattended:
    1. `forge-node` `plan`, `install`, `register-runtime`, `image`, `credential`, `proof` (before any bundle,
       configuration or account is read); `check`, `stage`, `verify`, `doctor`, `uninstall` stay available;
    2. the root LaunchDaemon entry points `bootstrap` and `lima-launch` (through `forgenode/scope.py`, which loads the one
       file without the forgeworker package, keeping their pinned import set);
    3. the node service, before anything else;
    4. WF-008A `node.check_invocation`, the backstop every library, CLI and scheduler path calls before it reaches an
       autonomous node.
  - **No alternate switch.** No flag, environment variable or configuration key can extend the table; re-enabling a
    platform is a code change with its own acceptance evidence. The suites exercise the deferred paths by patching the
    table in-process only, and assert that environment variables do not re-enable it.
  - **Codes.** The existing `unsupported_platform` (forgenode) with reason `autonomous_deferred` (known, deferred) or
    `autonomous_unsupported` (anything else); `capability_unavailable` with the same reasons in forgeworker. `doctor`
    reports a first `platform` check that FAILs on macOS with the scope amendment and the Linux action; its other checks
    still run, so an existing paused install remains inspectable.
  - **What stays.** The A16/A18 macOS code (bootstrap, launcher, privdrop, `lima_identity`) and all its evidence are kept
    unchanged behind the gate. The installed macOS release on the Mac Studio stays as it is (paused, both LaunchDaemons
    disabled and unloaded); no uninstall or rollback.

- **A20 - Linux runtime identity is verified from kernel credentials, not configuration.**
  - **Why.** systemd's `User=` calls `initgroups(user, gid)`; an empty `SupplementaryGroups=` keeps that list, and NSS or
    PAM can add more. Account metadata and unit settings therefore prove nothing.
  - **What.** `forgenode/runtimeid.py` reads `/proc/<pid>/status` (four uids and gids, `Groups`, `CapPrm`, `CapEff`),
    the cgroup v2 path and `uid_map`/`gid_map` of every in-scope process (cgroup under the node unit or the account's
    `user@<uid>.service`, or any id equal to the service ids or in its subordinate ranges). Classes:
    `node_service`, `user_manager`, `user_runtime` (initial namespace: exactly the service uid/gid x4, groups a subset
    of {gid}, no capabilities); `userns_runtime` (a namespace mapping only onto the service ids and the account's
    root-owned `/etc/subuid`/`/etc/subgid` ranges, every id inside them: the legitimate rootless mapping); anything else
    in scope is `unknown` and fails. `node_service`, `user_manager`, `rootlesskit`, `dockerd` and `containerd` must be
    present. Unreadable `/proc` or an unsafe subid file is `identity_unverifiable`; a subordinate range is unsafe when it
    starts below 100000 (`SUB_UID_MIN`), reaches `(uid_t)-1` or contains the service id, so a misconfigured line can never
    admit a mapping of host root or a system account. Each process's four files are read through one `/proc/<pid>`
    directory fd (no record mixes two processes after pid reuse). The service confirms a finding with a second snapshot
    3 s later before refusing (a transient setuid helper of the runtime is not a permanent refusal; anything still wrong,
    including a new finding, refuses). `doctor` judges the runtime even when the node unit is stopped after a refusal.
    `forge-worker node reprovision --profile autonomous_isolated` is gated by the same table (review finding).
  - **Where.** The node service checks its own credential before reading the release (`service_credential`) and the
    whole runtime before `ready` (`runtime_identity`); both refuse (`identity_conflict`) and the service never reaches
    dispatch. The check is passed to the target as `NodeContext.verify_identity` so T12 can re-run it before each
    dispatch. `doctor` reports `runtime_identity`.
  - **Real evidence (CI Linux e2e step 9b).** An independent `/proc` reader (root, not the product code) must agree with
    doctor; actual access is probed with files readable only by a foreign group, root's group and `adm`: the node-unit
    credential, a user-manager process and a container must each read only their own file (EACCES on the rest); a
    positive control with the foreign group added proves the probe can see access. Fail-closed: adding the service
    account to a foreign group makes the next start refuse (`service_credential`); removing it while the user manager
    still carries it makes the node refuse (`runtime_identity`); restarting both returns to `ready`.

- **Deferred capability and follow-ups (recorded, not implemented).**
  - **Native macOS autonomous deployment**: outstanding. It returns only with new real-host acceptance evidence showing
    every process that runs the VM inside the identity boundary.
  - **QEMU/HVF (evidence-gated).** First a minimal feasibility experiment that establishes only the host process
    identity boundary: QEMU launched by the A18 launcher, `-accel hvf`, and the kernel credential of every process it
    and the OS start (sysctl `kinfo_proc`), including whether HVF needs any OS-launched helper or entitlement. No
    packaging, installer or VM migration before that evidence; it needs its own authorization (installation, VM start).
  - **Linux guest on the Mac Studio as an externally managed node.** A separately provisioned Linux VM that runs the
    Linux autonomous node (A19/A20 apply inside it). It is NOT native macOS autonomous deployment: the host hypervisor and
    its operator are outside the node's boundary, so it needs its own trust boundary statement and acceptance evidence.
    Not started; no VM is created without authorization.

## WF-009 integration (T12, 2026-12-13): A21

Authorized by the maintainer's conditional integration authorization (2026-12-13, extended to 18:00 CET), after WF-009
merged at `161a856` and its gates were independently verified (evidence.md "WF-009 integration").
- **Integration method.** One squashed commit on `161a856`. The branch's 42 commits stay on
  `wf008b-autonomous-deployment` (`7eaa314`), and no branch was force-pushed.
- **Sessions.** The node target `scheduler` runs WF-009's scheduler in the `scheduler` session (unattended, service
  identity). WF-009's `runner` session stays refused on an autonomous node.
- **One serving sequence.** `forge-sched.py serve` and the node share `forgesched/serve.py`: lock, store, supervisor,
  recovery and reconcile, gateway, loop. `forgesched/autonomous.py` only configures and checks the session (AC-8: no
  second recovery path).
- **Identity before every dispatch.** The A20 check is `before_dispatch`. A refusal declines the task (no attempt), stops
  the loop and re-raises; the service writes `phase: refused`.
- **Gateway place (N10).** `<ipc>/sched.sock`: service uid, ops gid (inherited from the setgid directory, never chown'd),
  mode 0660, one name, bound inode. Checked at bind and before every accepted connection.
- **Operators (N10).** On the node the file is `/etc/wellforge/operators.json` (root 0644, `read_protected`), in WF-009's
  `{uid, roles}` shape. `install` lists the recorded operator with both roles. The kernel peer uid authorizes; the ops
  group is transport.
- **No execution adapter on the node.** Credentials may reach a harness only from the vault, and model execution is
  WF-008C's (AC-7.4). So the node dispatches nothing yet, and a SIGKILL mid-attempt is exercised on the shared core
  (scenario s04), not on a real node.
- **Refusal mapping.** A held `sched.lock` is transient (`scheduler_unavailable`, exit 75). The other scheduler
  refusals map to the node's closed codes.
- **Trust statement.** The autonomous session reports its own `AUTONOMOUS_TRUST_STATEMENT`.
- **B-1 (ownership moved to WF-009 by operator decision D1).** Not re-implemented. Verified V1-V4 (evidence.md).
- **L3** (WF-009 security note): no change needed, because the plan binding is immutable in the store.
- **Not in T12:** P-DIST image-pull additions, A1 authorization records, macOS, drain and `restart --when-idle`.
  These stay manual (A11) or are separately authorized.
- **Gate provenance.** The session's plugin is the account-synced 2.66.0, while the checkout is 2.80.0. T12's QE,
  security, evaluation and done gates follow the checkout's 2.80 definitions at the candidate revision.

### T12 security review and the one remediation round (2026-12-13)

The production security gate (repo `owasp-reviewer.md` 2.80.0, at candidate 64f0cbd, scope full) returned PASS WITH
NOTES: 0 critical, 0 high, 0 medium, 4 low. The one authorized remediation round dispositions them:

- **S-1 (low, A01) fixed.** The autonomous configuration accepted the service uid as an operator; a process running as
  that uid (a rootless container's root) would then pass the gateway's peer-uid check once WF-008C lets a workload reach
  the socket. `forgesched.config.autonomous` now takes the service uid (required) and refuses an operators file that
  lists it (`config_invalid`, reason `service_uid_is_operator`), so the node service refuses to start. Regression tests in
  `forgesched-autonomous` and `forgenode-service`; disabling the guard fails both (local mutant). Residual, not fixed:
  uids in the service's subordinate (subuid) ranges are not refused here; nothing lists them by default, only an
  administrator editing the root-owned file can, and WF-008C owns which workloads reach the socket.
- **S-2 (low, A01/A09) documented.** `operators.json` is read once at start; adding or revoking an operator takes effect
  on `systemctl restart wellforge-node.service`. Documented in docs/NODE-DEPLOYMENT.md and the code; live re-reading is
  not added (it would be a second trust path into a running scheduler).
- **S-3 (low, A05) recorded debt** below; not changed in this round, because new unit sandboxing directives can only be
  proved on the Linux CI e2e job and the CI budget is two runs.
- **QE (64f0cbd, FAIL) dispositions, same round.** D1 (the Linux inode-reuse test defect) fixed as above; D2 evidence row B-1 V4 corrected (a node submit reads the base, spec and plan snapshot before the `harness_unavailable` refusal, WF-009's order, nothing persisted); O2: the refusal helper of `forgesched-autonomous` section 4 now stops serving after 5 s, so a regression that lets the scheduler serve fails a named check instead of hanging (mutant M10 now a named FAIL). The operator-named base fetch runs as the service identity into its own state; operators are the root-listed uids, and WF-008C owns any widening of who reaches the gateway.
- **S-4 (low, A04) fixed.** On Linux, `credential status` / `remove` without root reported an existing slot `absent` /
  died with a PermissionError traceback. A permission error is now `credential_unavailable`, reason `permission_denied`,
  and the slot is untouched. Regression test in `forgenode-secrets` (non-root runs); a local mutant fails it.

## D3 amendment: AC-7.2 worker delivery transferred to WF-008C (maintainer, 2026-12-13)

- **Trigger.** The official evaluation at `c5b90fb` (rubric default-v4) returned **FAIL, 65.5/100**: AC satisfaction
  below its floor because AC-7.2 was unmet (no execution adapter on the node, no published worker image, so no value
  ever reached a worker). That FAIL stays recorded (`eval-report.md` history; commit `c5ad997`). The evaluator also
  noted that the earlier narrowing rested on agent decision A21 rather than on the maintainer: this amendment is the
  maintainer's decision that replaces it.
- **Decision (option B, approved by the maintainer and confirmed to this session directly).** D3 is amended: the
  **worker-delivery and in-worker verification** part of AC-7.2 ("for each authorized attempt, the slot's value reaches
  only the granted worker, through WF-008A grants (`fd`) ... verified by digest comparison inside a worker with a
  synthetic value") is transferred to **WF-008C AC-6.2 / integration item I15**, verified there in G1 (scenarios K1-K8,
  synthetic value through the real `forge-node credential set` -> systemd-creds -> vault path).
- **WF-008B retains** every protected credential obligation: provisioning (AC-7.1: pipe/no-echo input, never argv),
  storage at rest (systemd encrypted credentials, root-only directory), access (the service obtains the value at start
  with no prompt; missing, locked or inaccessible fails `credential_unavailable`; non-root `status`/`remove` refused
  `permission_denied`, S-4), integrity (the vault never exposes a value through repr, pickling, iteration, argv, the
  environment, logs or errors; values stay in the vault for later attempts without re-reading the source, tested in
  `forgenode-secrets`), and AC-7.3 (local readiness, `not_exercised` while the image carries no harness).
- **Unchanged:** the evaluation rubric and thresholds; AC-7.2's original text in `spec.md` (annotated, not rewritten);
  AC-7.4 stays WF-008C's.
- **Authorization:** one additional bounded remediation round; the remaining CI run; the protected PR workflow.

## Recorded debt

- **S-3 node unit sandboxing (security review, low, defense in depth).** `wellforge-node.service` does not yet set
  `ProtectHome`, `PrivateDevices`, `CapabilityBoundingSet=`, `RestrictNamespaces`, `RestrictAddressFamilies`,
  `SystemCallFilter`, `ProtectKernelModules`, `ProtectKernelLogs`. The A20 kernel-credential check already refuses any
  capability. Adding the directives the service tolerates needs a proof on the Linux CI e2e job; owner: the next node
  change (WF-008C touches this unit).

- **B8 host-backend cancel: suspected intermittent `termination_unverified` on Linux CI (unresolved reliability
  debt; WF-008A's code).** Seen once: run 48975622417 attempt 1. The `--failed` rerun of the same commit passed, and
  the step passed in the two runs before it.
  - The report gave only the code, not the detail's `reason`, so it is not known which check failed.
  - One hypothesis, unverified: `cancel` probes the process group once (`os.killpg(pgid, 0)`) right after reaping
    the leader. A SIGKILLed grandchild reparented to init can still be an unreaped zombie at that moment, and signal 0
    to a zombie succeeds on Linux, so the group reads as alive (`remainder_alive`). The test's own probe of the
    grandchild then polls for up to 5 s and passes.
  - Not changed in this round: no production, assertion, termination-verification or timeout change. It needs a
    focused, WF-008A-owned diagnosis that records the `reason`.

- **Recovery from interrupted identity provisioning (T11 finding, deferred).** An `install` that stops after creating
  identities but before writing `deployment.json` leaves accounts that nobody owns.
  - A rerun refuses them by design (`identity_conflict`: no configuration names them), and `uninstall` cannot run
    without the configuration. The node stays non-ready, with no service loaded, so A13 holds; recovery is manual.
  - The current manual procedure is `docs/NODE-PROVISIONING.md` §7.1: a read-only guard pinned to each record's
    `GeneratedUID` and exact attributes, then removal of exactly those records.
  - A future installer should record durable provisioning ownership (which identities this attempt created, written
    before the first mutation), so it can resume or roll back its own partial work safely. Not implemented in the
    remediation round.
- **Extra empty directories in the staged bundle** are not rejected by the §4.1 inventory check (accepted as
  non-blocking). The installer copies only manifest entries, so such a directory never reaches a release.
