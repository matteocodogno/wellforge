# Evidence: autonomous deployment (WF-008B)

Real-environment evidence only. Staging and fake-seam suites are listed in plan §9; none of them stands in for a
"real" cell (the maintainer's rule: no AC is claimed from an environment it was not exercised in).

## Linux real install (GitHub-hosted ubuntu-24.04, real sudo, systemd, rootless dockerd)

CI run 48874627793 at commit bfc2e68, job `forge-node real Linux install`: success (`E2E RESULT: all checks passed`).
The whole run finished `success` (60 jobs succeeded, 3 skipped). The job is driven by
`scripts/tests/forgenode-linux-e2e.sh`, which refuses to run outside a GitHub-hosted runner.

| AC | What the job showed |
|---|---|
| 1 | The B1 inventory and hash checks passed on the root-owned copy. `install` stops at the runtime (A13): the node unit is not loaded. `doctor` as root exits 0; `verify` reports 0 findings. `uninstall --purge-state` leaves no user, group, path, unit, user manager or process. `doctor` afterwards: "not installed" with named actions. |
| 2 | `wellforge`: uid 300, `nologin`, subordinate ids `1000000000:65536`. `wellforge-ops` holds the operator only. The service reached `ready` as `wellforge`, so `check_invocation` passed on the real identity. `image pull` as root is refused (`identity_conflict`). An ops-group probe user is refused state, `node.json`, home and credentials, and sees 0 journal lines; `status.json` is readable (the positive control). |
| 3 | A tampered bundle is caught (symlink, extra file). On the installed tree, `verify` refuses an extra `.pth` and an extra `.so` (`extra_file`), a symlink and a modified file (`hash_mismatch`). A group-writable release directory is refused by the first stage (exit 3, `group_other_writable`). |
| 4 | dockerd runs rootless as `wellforge`, socket mode 0600. Exit 75: `auto-restart`, `NRestarts=1`, then active. A refusal (exit 0): inactive, `NRestarts=0` after 40 s. Exit 243: failed, `NRestarts=0` after 40 s. |
| 5 | After the provisioning scopes ended: `wellforge-node.service`, `user@300.service` and the user unit `wellforge-docker.service` are active, and linger is on. Stated limit: a runner cannot end a real SSH login, so the macOS SSH disconnect remains the real proof. |
| 6 | `doctor` maps the unit's exit 243 to `credential_unavailable` with its action. |
| 7.1 | `systemd-creds` round trip of a synthetic value: the sha256 matches and the `.cred` file contains no value bytes. The service's status `proof.sha256` equals the value's sha256 (delivery into the service). |
| 7.1 leak | 0 matches (raw/base64/hex) across the journal, `ps`, `/proc/*/environ` and `cmdline`, state, IPC, `/etc/wellforge`, `/opt/wellforge`, `/tmp`, the units and the work dir. A planted positive control was found. |
| 7.2 | Partial. The canary is a CI-only fixture: the pinned `python@sha256:5b5f…`, pulled with the docker CLI as the service user, Id `sha256:5b5fe805…5016`. `forge-node image pull` of that image is refused (`artifact_unverified`, `label_mismatch`), which is real negative evidence. Delivery into a running worker container: `not_exercised` (no published worker image). |
| 7.3 | `not_exercised`: the verified image has no harness. |

Product bugs this job found, each fixed with a regression test:
- the copy mode;
- bytecode in the root-owned trees (A14);
- the dockerd socket mode;
- the leaked runner environment in the docker unit;
- the sysfs `product_uuid` size;
- runtime registration not recorded in `node.json`;
- the `image pull` peer policy;
- uninstall ordering (account database preload, the user manager, the IPC directory);
- the install/activation split (A13).

## Bundle determinism (B2)

Job `forge-node bundle digest`: each cell staged twice with separate caches and got equal digests. The digests change
with every commit. The window uses the digest CI publishes for the approved commit.

| Cell | Digest at bfc2e68 |
|---|---|
| macOS arm64 | `b96c6b422dd2a794d047627b667f0fffdba861645112670e346278f6db88f9df` |
| Linux x86_64 | `49a4b7c2d19e1709492b6da8c109b0a27feda74ab2a5dea191da4bca66723fff` |

## macOS real host (Mac Studio, T11 window): attempt 1, failed and rolled back

Bundle `da27c29ce8df…cb9598`, commit 9066596. Its digest equals the CI artifact digest for that commit, and the local
SHA256SUMS is byte-identical to CI's. Batch 1 ran on 2026-12-11 from 22:50:08Z.

- **Lines 01–17 passed.** The system-tool copy and verify ran first:
  - no symlink or special file;
  - the manifest digest checked before use;
  - the exact inventory;
  - 2167 hashes with `--strict`.
- **Line 18 (`install`) refused** with `identity_unverifiable` ("the identity is not visible after creation") at
  plan step 3, the operator's membership of `_wellforge_ops`.
  - Steps 0–2 had created `_wellforge` (gid 309), `_wellforge` (uid 309) and `_wellforge_ops` (gid 310), and each
    passed its re-check.
  - `dseditgroup` added the member successfully.
- **Root cause (installer defect).** The unified log shows:
  - the installer's last directory lookup of `_wellforge_ops` came 5 ms before `dseditgroup`;
  - after it, the step-3 re-check produced no directory lookup at all. libinfo answered it from the installer
    process's own cache, which held the group without the member;
  - every fresh process resolved the member correctly (`dscacheutil`, `id`, Python `grp`).
  - Steps 0–2 passed only because their earlier lookups had missed, and misses are not cached.
  - The staging executor skips the re-check, so no suite exercised this path, and glibc has no such cache, so the
    real Linux install could not hit it.
- **State left:** the three identities and the membership, complete and correct (verified attribute by attribute
  against the local directory), plus the root-only verified copy in `incoming/`. Nothing else existed:
  - no release, configuration, plist or Lima instance;
  - no keychain item;
  - no process under uid 309, and no file owned by 309/310;
  - nothing loaded and nothing dispatched. The node was non-ready (A13).
- **Not resumable with the same bundle.** A rerun refuses the unowned accounts (`identity_conflict`, kept by design),
  and `uninstall` needs the configuration (recorded debt, decisions.md).
- **Remediation (A15).** The macOS re-check now runs through a fresh process. Regression tests cover:
  - a cache that stays stale for the whole installer process;
  - a lagging directory, polled with bounds;
  - a membership that never appears, refused at the 15 s bound;
  - a conflict raised at once;
  - Linux unchanged;
  - the reader's argv, environment and strict parsing;
  - a real fresh process on the host.
  Both the original re-check and a polling-only variant fail the stale-cache test with the host's exact error. On the
  host, before rollback, the fresh reader returned `match` for all four identity steps.
- **Rollback (2026-12-12 07:36–07:39Z, operator-run, exit 0).** This used the guarded manual procedure in
  `docs/NODE-PROVISIONING.md` §7.1, as an attempt-specific window script. It ran in two passes.
  - **First pass, guards only.** A whole-tree ownership scan as root found no file owned by uid 309 or gid 309/310
    in the readable filesystem. 60 paths were unreadable to root without Full Disk Access (privacy protection).
    Some were under `/private/var/folders`, which the first rule classed as relevant, so the run stopped before any
    deletion. Full Disk Access was not granted.
  - **Second pass.** The rule was refined for this attempt, without another whole-tree scan:
    - every account guard re-checked: GUID-pinned records, exact attributes, members, no process, no service, no
      configuration, no concurrent tool;
    - the unified log since the attempt began holds no entry from any process running as uid 309 or 310 (control:
      the installer's own root entries are found);
    - no per-user temp tree exists for uid 309;
    - a strict root scan of the folders the attempt or the new ids could write found nothing;
    - each unreadable path and all its ancestors were stat'ed, and none carries a new id. 42 are data vaults that
      cannot be stat'ed at all.
  - **Classification.** The readable tree and the targeted folders are verified absent. The 60 unreadable paths are
    irrelevant by evidence. What remains is their contents, which no actor running as the new ids could have
    written.
  - **Removed:** the operator's membership, `_wellforge_ops`, `_wellforge` (user) and `_wellforge` (group). The
    post-check passed: the records and ids are gone, the operator record is intact and the failure log is unchanged.
    An unprivileged recheck agrees, including fresh `pwd`/`grp` lookups.
  - **Kept:** the empty root-owned `/Library/WellForge{,/incoming}` and the inert root-only copy of the old bundle.
- **Corrected bundle:** commit 8b08c8c, CI run 48900208854 green, digest `033986e8…9f38`. The local stage equals CI,
  with a byte-identical `SHA256SUMS`, 2167 files and every hash checked. `forge-node plan`, run from that bundle's own
  interpreter and code, gives service `_wellforge` 309/309, ops `_wellforge_ops` 310, operator uid 501, the
  single slot `WELLFORGE_PROOF_TOKEN` (`proof:d2`), target `none`, and 27 steps identical to the first attempt's
  except for the digest.

## macOS real host (Mac Studio, T11 window): attempt 2, stopped at step 25 (continuation pending)

Bundle `033986e8…9f38`, commit 8b08c8c. Batch 1 revision 3 ran on 2026-12-12 from 07:44Z. Line 00 (the rollback
precondition) and lines 01–17 passed; the copy was checked against the manifest and all 2167 hashes.

- **Line 18 (`install`) refused** at plan step 25 (`provision_node`) with `install_unsafe` "the service-identity
  child ended without a result", detail `{}`.
  - Steps 0–24 completed. The four identity steps passed A15's fresh-process re-check (A15 is confirmed on the host).
    Then came the folders, python, lima, the release, `deployment.json`, `operators.json`, both plists (written, not
    loaded) and `limactl create` (exit 0).
  - Step 26 (load the Lima service) was not reached.
- **Root cause (installer defect, A16).** Step 25 forks a child that drops to 309:309. `lifecycle.drop_to` then
  required `os.getgroups()` to be within `{309}`, and otherwise called `os._exit(70)` without writing a result.
  - On macOS that call returns the directory list. The unified log shows the dropped child (uid 309) asking the
    directory for its group list and exiting about a millisecond later.
  - A privileged read-only diagnostic (`04-diagnose.sh`, operator-run, 07:52Z) repeated the drop with the installed
    interpreter: ids `[309, 309, 309, 309]`, `os.getgroups()` `[12, 61, 100, 309, 701]`, the credential's list from
    libSystem `getgroups` `[309]`, and `setuid(0)` gave `EPERM`. The old check fails; the drop itself was correct.
  - A7's tolerance in the bootstrap would have refused 100 and 701 at the first service start.
  - Staging and Linux CI could not see it: there `os.getgroups()` is the credential's list.
- **Second finding (A17).** The same diagnostic showed that `limactl create` (Lima 2.3.0, `vz`) wrote
  `wellforge-node/disk` (20 GiB, 309) and no `diffdisk`, `basedisk` or `cidata.iso`. Lima 2.x's `filenames.Disk` is
  `disk`; `diffdisk` is a legacy name. Step 25 would have failed next on the missing `diffdisk`.
- **Authorization semantics, checked before relying on the credential's list.** The XNU source (`setgroups` uses
  `KAUTH_UID_NONE`, which sets `CRF_NOMEMBERD`; `setuid` keeps it; `kauth_cred_ismember_gid` is authoritative on
  `cr_groups` when opted out) is recorded in A16. Host control: the operator's login credential, which never called
  `setgroups()`, could `chgrp` to 310 although its kernel list lacks 310. The credential's list bounds access only
  after `setgroups()`, so the shared drop owns the whole sequence.
- **Remediation (A16, A17).** Regression tests cover:
  - the host's exact directory/credential discrepancy, through both the lifecycle and the bootstrap paths;
  - an unexpected group (admin, 701, 12), refused;
  - unreadable credential groups, refused;
  - ids not dropped, and `setuid(0)` regained or failing with another errno;
  - structured child failures: an exit status, a signal, a kept code, and malformed results;
  - the ABI declaration and the bounded buffer;
  - Linux unchanged.
  Against the pre-fix tree (d66b079), the same scenario reproduces the host's exact error through
  `call_as_service` (`install_unsafe`, "ended without a result", detail `{}`), and the bootstrap refuses with
  `groups_after_drop`. Against the fixed tree, both pass.
- **State left (verified read-only):** the identities (`_wellforge` 309:309, its own GUID; `_wellforge_ops` 310 with
  member: the operator), the root-owned python, lima and release `2.80.0-033986e80985` trees, the configuration, both
  plists unloaded, and the Lima instance (`lima.yaml`, `disk`, `cloud-config.yaml`, ssh key under `_config`). `state`
  and `logs` are empty, and no `node.json` exists. No uid-309 process, no VM, no keychain item, no dispatcher.
  `verify` from the installed release reports 0 findings; `doctor` reports non-ready.
- **Continuation:** `install` reruns with the corrected bundle over this installation (steps are idempotent; ids come
  from `deployment.json`), with no rollback.
- **Corrected bundle:** commit ee81894, CI run 48951595406 green, digest `3926b097…abc1bb` (2168 files). The local stage
  equals CI, with a byte-identical `SHA256SUMS`, and every hash checks. `forge-node plan` from that bundle gives the
  same 27 operations as attempt 2. Beyond the digest, only three things differ: `deployment.json` (the release id),
  the node plist (the entry path) and step 25's `vm_disk` (`…/disk`). The python and lima trees, `operators.json`
  and the Lima plist are identical.

## macOS real host (Mac Studio, T11 window): attempt 2 continuation, stopped at the A16 fixture

Bundle `3926b097…abc1bb` (commit ee81894, CI 48951595406). `05-continue.sh` ran on 2026-12-12. P1–P6 passed:
the attempt-2 identities, configuration and plists matched their pins; nothing was running; the installed release
verified with 0 findings; the Lima template was identical and `disk` was present. S07–S17 passed (2168 hashes).

- **The fixture refused before `install`.** Both children, the product's drop and the initgroups control, raised
  `Unverifiable` after becoming uid 309. The temporary directory was removed, and nothing was installed or loaded.
  Read-only afterwards: every pin unchanged, no uid-309 process, no service loaded.
- **Root cause (product defect in A16).** `privdrop` imported `ctypes` on its first group read, which came after the
  drop. The staged interpreter lives under root-only `incoming/`, so uid 309 could not load it:
  `ModuleNotFoundError` became `Unverifiable("libSystem getgroups unavailable: ModuleNotFoundError")`.
  - The diagnostic D4 had passed because it imported `ctypes` as root first, from the world-readable installed
    interpreter.
  - A trace of the real CLI path shows the installer parent holds `forgeworker.node` before step 25 but not
    `ctypes`. Step 25 would therefore have failed the same way.
  - Step 25's macOS layer readers also import lazily after the drop: `ctypes` on 3.13, plus `ctypes._layout` on
    3.14.
- **Remediation (A16 addendum).** The group binding is prepared before the drop, and step 25's child exercises its
  layer readers before the drop.
- **Regression.** A harness runs the real child paths in a fresh interpreter and blocks every import from the moment
  of `setuid(<service uid>)`.
  - Against ee81894, on 3.13.18 and 3.14: the lifecycle path ends `identity_conflict` / `groups_unverifiable`
    ("libSystem getgroups unavailable: ModuleNotFoundError"), and the bootstrap refuses.
  - Against the fix: the complete step-25 child provisions and writes `node.json`, using the real `DarwinLayers` on
    macOS, and the bootstrap reaches exec.
- **Fixture correction.** Both children prepare the binding as root; the complete `Unverifiable` message is printed;
  the negative assertions, the positive control and the cleanup are unchanged.
- **Corrected bundle:** commit dccdcc8, CI run 48956640105 green, digest `0579b8d4…f71c` (2168 files). The local
  stage equals CI, with a byte-identical `SHA256SUMS` and every hash checked. Its plan matches the `3926b097` plan
  except for the two files that carry the release id: `deployment.json` and the node plist. The earlier staged copy
  `incoming/3926b097…` stays in place, unused.

## macOS real host (Mac Studio, T11 window): attempt 2 second continuation, installed; Lima identity defect (A18)

- **Run.** `window/07-continue.sh` (sha `20a37453…`) exited 0 on 2026-12-12 at 10:21Z.
  - The fixture passed with its control. The dropped child's credential was `[309]` and it read only the g309 file.
    The control child had `[12,61,100,309,701]`.
  - Steps 19–26 ran: the release `2.80.0-0579b8d40c46` was installed, `node.json` was provisioned, and Lima loaded.
  - `verify` reported 0 findings. `doctor` showed the node service not loaded, which is expected before batch 2.
- **Finding.** All four uid-309 Lima processes carried kernel groups `[12,61,100,309,701]` (`sysctl kinfo_proc`,
  read-only):
  - the host agent `limactl` (the job's pid);
  - the Virtualization XPC service;
  - the ssh mux;
  - `distnoted`.

  launchd's `UserName` with `InitGroups=false` calls neither initgroups() nor setgroups(). The credential is
  therefore not opted out of the directory resolver.
- **Decision.** The maintainer refused to accept this as a residual, approved A18 (a root launcher) and asked for a
  controlled pause first. `window/08-pause.sh` (sha `6319fbbe…`) was prepared and handed to the operator; it was NOT run
  when the A18 commit `810d2a7` was pushed (that commit's wording said otherwise and is corrected here).
- **Pause, executed and verified.** The operator ran it 2026-12-12 12:40:15Z–12:40:22Z; log `window/logs/08-pause.log`,
  `PAUSE END rc=0`.
  - Preconditions: the job's pid was the host agent (`limactl`, 309); no dispatcher, worker or run process; no WF-007
    store, no status file; `node.json` profile `autonomous_isolated`, no runtime, `layers.vm` = the disk's dev/ino
    (16777233/186730031); `verify` 0 findings.
  - Both labels disabled; `limactl stop` through the verified drop (Lima: "Sending SIGINT to hostagent", "vm state
    change: stopped", "The instance wellforge-node has shut down"); the job then showed `not running`, `runs = 1`,
    `last exit code = 0` (no relaunch); bootout only after that. Nothing was killed or deleted.
  - Postconditions: both labels unloaded and disabled; identities, configuration, plists, releases, `incoming/`,
    `lima.yaml`, `node.json` and the disk identity byte-for-byte as before; `verify` 0 findings.
  - Re-checked independently afterwards (read-only): both labels not loaded and disabled; no Lima, VM, ssh or forge-*
    process; `verify` 0 findings. The one uid-309 process left is `distnoted` (pid 64455, below).
  - The window was declared paused and released after that check; WF-009 and WF-008C were notified.
- **Implementation and tests.**
  - The launcher contract is in decisions.md A18.
  - `forgenode-limalaunch` covers:
    - the order of operations;
    - every refusal: exit 0 and no exec, a prepare failure before any identity call, extra groups after the drop;
    - the service log, opened only as the service uid and refused if it is a symlink, a hard link or in a non-private
      directory;
    - fixed argv and environment whatever the caller's;
    - the import set, with no credential code;
    - the restart contract.
  - A forked child runs `drop_and_exec` with a faked drop and real descriptors. The exec'd program had only fds 0–2:
    `/dev/null`, then the service log twice. The leaked root descriptor was closed and the root log stayed empty.
  - The restricted-import harness gained a `lima` mode.
  - `doctor` gained `lima_identity`. The pre-A18 credential fails it with `identity_conflict`.
- **Targeted security review** (one independent agent): nothing blocking. Fixed:
  - `fd_bound` imported `resource` after the drop. It is a dynamic module in the pinned interpreter, and the harness
    faked `fd_bound`. Red/green, pinned 3.13.18 standalone: `ModuleNotFoundError: No module named 'resource'` →
    `exec`.
  - 0–2 are now made inheritable explicitly, and a log descriptor ≤ 2 is refused.
  - `O_NONBLOCK` is cleared on the log.
  - A transient exec failure (ENOMEM/EAGAIN/EINTR) exits 70.
  - The doctor detail now states that sysctl cannot show the opt-out.
  - An old root-owned `lima.log` would stop Lima with exit 0. The continuation's precondition P6 refuses to start
    unless the file is absent or `309:309 0600`, with one link.
- **`distnoted` (pid 64455).** Observed: ppid 1, uid/gid 309, kernel groups `[12,61,100,309,701]`, started
  2026-12-12 11:21:16 local, the second the Lima job first started, and still running after the pause.
  - Origin (read-only): Apple's `/System/Library/LaunchAgents/com.apple.distnoted.xpc.agent.plist`
    (`ProgramArguments=[/usr/sbin/distnoted, agent]`, `LimitLoadToSessionType=Background`, `KeepAlive=true`); the
    running pid satisfies `identifier "com.apple.distnoted" and anchor apple`. launchd starts it in the account's
    background session on first use of distributed notifications and keeps it alive; its credential is launchd's
    choice, not inherited from the Lima job, so A18 does not change it.
  - Not yet established (needs root): its open files and network endpoints. The continuation's A4b checks them.
  - Classification rule: see decisions.md A18. Residual: an Apple notification relay runs as the service uid with
    the directory groups; it holds no WellForge file or socket (A4b), takes no part in worker execution, credential
    delivery or runtime access, and the service identity cannot direct it beyond posting notifications.
- **CI for the A18 round.**
  - Run 48971642637 on `810d2a7` failed in `forgenode-limalaunch` alone. Its positive control expected `/usr/bin/true`
    to pass `check_exec`, and on the runner it got `limactl_missing`.
  - Test-only fix `e9e73b1`. The control is now chosen by an independent lstat walk (root-owned, no symlink and not
    group/other-writable along the chain; regular, one link, no setid, executable). Two negatives were added: the
    same file reached through a symlinked directory, and a root-owned symlink leaf.
  - Run 48975622417 on `e9e73b1`:
    - **Attempt 1** failed in `forgeworker-backends` B8 with `termination_unverified` (expected verified). That is
      WF-008A code, unchanged on this branch, and the same step passed in runs 48971642637 and 48956640105.
      `forgenode-limalaunch` was skipped after the failure. The log is kept in `window/ci-e9e73b1/`.
    - **Attempt 2** (`--failed` rerun, same commit, no change) passed every job: `forgeworker-backends` 571/0 and
      `forgenode-limalaunch` 172/0. One fewer check than macOS, because the `/etc`-symlink check exists on macOS only.
  - The observed cause of the first failure, on the ubuntu-latest runner:
    `/usr/bin/true: link->gnutrue uid 0 mode 0777 nlink 1`. It is a symlink, so `O_NOFOLLOW` refuses it, as the
    contract requires. The positive control chosen there was `/usr/bin/3cpio` (regular, root, 0755, one link).
  - **B8 is a suspected intermittent failure, not a confirmed flake** (Recorded debt).
- **Bundle.** Local stage of `e9e73b1` = CI darwin digest `320bc2a4…8987`: `SHA256SUMS` byte-identical, every one of
  the 2170 hashes checked. Its plan has 27 steps, like the `0579b8d4` plan. Only three written files differ:
  `deployment.json` and the node plist (they carry the release id), and the Lima plist (the A18 launcher).
- **Acceptance classifier dry run** (read-only, against the live pre-A18 processes): the host agent, the VM XPC
  service and the ssh mux are judged NOT CLEAN. `distnoted` is reported as OS-launched. The output is in
  `window/logs/09-a2-dryrun-pre-a18.txt`.

## macOS real host (Mac Studio, T11 window): A18 continuation (`10-continue`), FAIL - runtime identity boundary not met

**Result: FAIL. Recorded as failed and never re-marked; native macOS autonomous deployment is deferred (decision A19).**

- 2026-12-12 16:2x local. The A16 fixture (read access through a root-owned 0711 directory, fixed as a fixture-only
  correction) passed. `install` of bundle `320bc2a4…8987` wrote release `2.80.0-320bc2a4de00`, `ok: true`.
- **A1 PASS.** The Lima job ran, its pid was `limactl` (the launcher exec'd, no Python left), one root line
  `drop code=ok reason=lima_version=2.3.0`, no refusal.
- **A2-A4 FAIL.** Kernel credentials (sysctl `kinfo_proc`):

  | pid | process | ppid | ids (r/e/s uid, gid) | groups | verdict |
  |---|---|---|---|---|---|
  | 9353 | `limactl` host agent | 1 | 309 x6 | `[309]` | clean |
  | 9398 | `com.apple.Virtualization.VirtualMachine` (XPC service) | 1 | 309 x6 | `[12, 61, 100, 309, 701]` | **NOT CLEAN** |
  | 64455 | `distnoted` | 1 | 309 x6 | `[12, 61, 100, 309, 701]` | OS helper (A18 rule) |

- The fail-safe paused the node as designed: SIGINT to the host agent, graceful shutdown, both LaunchDaemons disabled
  and booted out (`window/logs/10-continue.log`).
- **Investigation (read-only, `window/logs/11-state-and-xpc-investigation.md`).** The XPC service's `Info.plist` has
  `ServiceType=Application`, so launchd spawns it in the user domain and builds its groups with `initgroups()` from the
  directory: 12 (everyone) and 61 (localaccounts) are implicit, 100 (`_lpoperator`) and 701
  (`com.apple.sharepoint.group.1`) are nested. Our privilege drop never touches that process. No supported mechanism
  changes its credential without altering system groups, Apple services or entitlements (all out of bounds).
- **State after the pause (verified unprivileged 15:38Z, root items pending the operator's read-only evidence).** Both
  labels disabled and unloaded; no uid-309 process except `distnoted` 64455; no WellForge VZ process; the release
  verifies with 0 findings. Kept installed by decision: the paused release, VM disk, identities and staged bundles.
- **Decision.** Option C, explicit scope amendment (A19). The A16 and A18 implementation and evidence are kept.

## Platform scope and Linux runtime identity (A19, A20)

| AC | Evidence | Status |
|---|---|---|
| 13 | local suites on macOS (production table refuses every autonomous entry point, including `forge-worker node reprovision --profile autonomous_isolated`; environment variables cannot re-enable it; non-autonomous commands stay available); the same suites on Linux in CI run 49009839102 (the gate admits Linux), and the real Linux install reached `ready` through `check_invocation` | **PASS**: local + CI 49009839102 |
| 14 | `forgenode-runtimeid.test.py` (fake `/proc`, subid bounds), `forgenode-service` A20 cases (second-snapshot confirmation), `forgenode-doctor` A20 cases | **PASS**: local + CI 49009839102 |
| 14 real, run 49001130116 on `4739653` | the run FAILED (Linux e2e only; 59 other jobs green). Its two failures were both in the test helper `restart_runtime`: `systemctl restart user@300` hit its start timeout (100 s: about 10 s stop + 90 s start) and `docker.sock` was absent for 180 s, with no journal kept. Assertions that passed but are NOT claimed (the run is red): the independent reader (11 processes clean), doctor ok, access probes (own ok; foreign, root and `adm` EACCES from the node unit, the user manager and a container), the positive control, `service_credential` and `runtime_identity` refusals naming gid 986, doctor `identity_conflict` on a stopped node, recovery. The harness was then rewritten (graceful stop, old processes verified gone, milestones timed, socket owner/mode asserted without chmod, refreshed groups verified in /proc, abort on failed prerequisites, cleanup on EXIT) | FAIL (harness) |
| 14 real, run 49006257884 on `237505e` | the run FAILED (Linux e2e only; 59 other jobs green), preserved. The rewritten `restart_runtime` worked: graceful stop in 11 s, no old process left, the user manager and the docker unit active and the socket present 1 s after start. That confirms the earlier timeout came from restarting the manager under a running runtime. The run aborted on the harness's own wrong expectation of the socket group (`wellforge:wellforge`). Rootless dockerd chowns its socket to a group inside its namespace (gid 117), which is subordinate gid 1000000116 on the host. The socket was `wellforge:1000000116` mode 0600 (also at install: `wellforge:UNKNOWN`), which WF-008A's `check_socket_path` accepts (owner uid, no group/other write). No product defect. Assertions before the abort passed but are not claimed | FAIL (harness expectation) |
| 14 real, run **49009839102** on `2fc511b` (whole run success: 60 jobs, 3 skipped; e2e `all checks passed`) | **Kernel credentials:** the independent `/proc` reader judged 11 in-scope processes, none bad or missing; doctor `runtime_identity` ok (node_service, user_manager, user_runtime, userns_runtime at uid/gid 300:300, no other group, no capability; user-namespace processes within the subordinate ranges). **Actual access** (mode-0040 files): the node-unit mechanism, the user manager and a container each read only the service group's file, with EACCES on the foreign, root and `adm` files; the positive control with the foreign group could read it. **Fail-closed** (gid 986 added in the account database): the service refused `identity_conflict service_credential`; the reader reported NOT-OK rows carrying 986; doctor `identity_conflict` with the node stopped; with the membership removed but the runtime not restarted, the service refused `runtime_identity` and its log named `pid 4573 user_manager ... groups=300,986`. **Restart prerequisites:** old processes gone (host uid, subordinate uids, empty `user@` cgroup) in 11 s and 2 s; new manager; the expected groups `[300 986]`, then `[300]`, in `/proc` of the manager and of rootlesskit, dockerd and containerd; the same engine ID; Docker API ok. **Recovery:** `ready`, reader clean, doctor ok. **Socket** (after install, after each restart, after the 13a daemon restart; never adjusted by the test): uid 300, mode 0600, no ACL, trusted chain, group subordinate gid 1000000116 = inside gid 117 via the account's dockerd `gid_map` row `1 1000000000 65536`. **Cleanup:** `CLEANUP 9b: OK`, probe group, membership and files removed, account groups `300`. Log: window `ci-2fc511b` | **PASS** |

## WF-009 integration (T12, decision A21)

WF-009 merged to main at `161a856` (fast-forward from `c71351d`). Verified independently before integrating: CI
49090185766 (workflow_dispatch on the candidate `161a856`) success; push CI 49093610399 on main `161a856` success; QE
re-check PASS at `161a856` (qe-report.md); evaluation PASS 81.8 (`default-v4`) at `38e7f9a`, whose product code is
`161a856`; done gate passed; spec status done. WF-009's record commits (`38e7f9a`, `576f965`) are on its branch and not
on main. WF-008B was integrated as one squashed commit on `161a856` (its 42-commit history stays on the branch
`wf008b-autonomous-deployment` at `7eaa314`, so every earlier evidence commit and CI run above stays reachable).

| # | check | result |
|---|---|---|
| B-1 V1 | static: the submit path reads the compiled plan once (`request.py:596`, `store.read_plan_snapshot`), after `check_native_history` (`:562`); `create_run(plan_bytes=...)` at `:649` re-validates the same bytes; no other plan read in `forgesched/` | **PASS** (inspection) |
| B-1 V2 | `create_run(plan_bytes)` validates and digests exactly the bytes given; `_write` refuses `plan_not_executable` when the persisted digest differs from the snapshot's; the store's `runs_binding_immutable` trigger keeps a run's `plan_sha256` fixed | **PASS** (inspection + WF-009 suite) |
| B-1 V3 | WF-009's B-1 regressions on merged main: `forgesched-request` 552/0; the same suite with 7cafce1's `request.py` and `store.py` swapped in (scratch copy, never committed) fails every B-1 check (14 failures, including the silent same-steps replacement) | **PASS** (fail before, pass after) |
| B-1 V4 | the gateway hands every submit to the same `request.submit`, whatever the session (no session-specific path). On the node a submit naming an adapter follows WF-009's order unchanged: the base is fetched into `<state>/repo.git` (as the service identity, from the path the listed operator names), the spec and the one plan snapshot are read (`request.py:596`), and only then is it refused `harness_unavailable` (`:606-609`), with no run persisted. (Corrected after QE D2: an earlier wording said the refusal came before any plan read.) | **PASS** (inspection) |
| L3 | approval scope digest without `plan_sha256`: an approval names its run, and the run's plan is immutable in the store (trigger), which on the node belongs to the service identity | no change needed (A21) |
| local | `forgesched-autonomous` (57 at the remediation round; 52 at 64f0cbd), `forgenode-service` (169; 168 at 64f0cbd), `forgenode-secrets` (190), `forgenode-bundle` (164), WF-009 suites unchanged (`forgesched-request` 552, `-gateway` 161, `-scheduler` 120, `-supervisor` 157, `-ownership` 29, `-privstate` 55), host scenarios 2/2 applicable on macOS | **PASS** (local, macOS) |
| local, integration finding | `check-all` on the merged tree: WF-009's `forgeworker-runner-session` autonomous cases ran on the host platform, where A19 refuses first on macOS (8 failures, Linux expectations); the suite now pins `platform="linux"` and a new case A1.4 asserts the macOS refusal (`authz.check_session` gained `check_invocation`'s `platform` test seam). `forgenode-layout`: 2 stale pre-T12 expectations updated (target `scheduler` valid, `build` default). Full `check-all`: all run checks pass, 8 standard skips | **PASS** (local) |
| CI run 1 | `49097659434` (workflow_dispatch, head `64f0cbd`): 60 jobs green, 3 skipped by design, 1 red: `forgesched-autonomous` on Linux, case "a replaced socket is refused": the test unlinked the bound socket before binding the replacement, and Linux reused the freed inode number, so (dev, ino) matched. A test defect (the product check is WF-009's own `expect` comparison); fixed by moving the bound socket aside so both inodes stay allocated, with an assertion that they differ | test fixed (remediation round) |
| AC-11 real | CI run 1, job "forge-node real Linux install", step 13b: socket `300 301 660 socket 1`, IPC dir `300 301 2750`; journal `ready ... target_scheduler`; listed operator: ping ok with roles approver+operator, list, reconcile requested; ops member not listed: `caller_unknown`; uid outside the group: `gateway_unavailable` (EACCES); inside a worker-plane container the socket is ABSENT | **PASS** (real Linux, CI run 1) |
| AC-8 real | CI run 1, same job: SIGKILL of the node service's main pid; systemd restarts it (NRestarts 0 -> 1); a new socket inode; the restarted scheduler took the lock over, recovered before serving and answers the operator again. A SIGKILL mid-attempt is WF-009 scenario s04 on the shared serving core (CI `forgesched scenarios (Linux)`, green in run 1) | **PASS** (real Linux, CI run 1) |
| security gate | repo `owasp-reviewer.md` (2.80.0) at `64f0cbd`, scope full: PASS WITH NOTES, 4 low (S-1..S-4); dispositions in decisions.md ("T12 security review and the one remediation round"): S-1, S-4 fixed with regressions, S-2 documented, S-3 recorded debt | dispositioned |

## Pending

- **macOS real host (T11):** not pursued in this milestone (A19). The remaining §4.4 rows (D2 proof, Lima socket,
  entitlement, launchd restart behaviour, SSH-session survival) stay unexercised; the boundary row is FAIL above.
- **Cold boot and logout (plan §11 outcome 6):** Linux only, a separate authorization, after WF-009 has finished.
- **Follow-ups (A19):** QEMU/HVF feasibility experiment (identity boundary only); Linux guest on a Mac as an externally
  managed node. Neither started.
- **AC-8, AC-11 (T12):** real Linux PASS in CI run 1 (see "WF-009 integration (T12)" above); re-run on every CI run.
- **AC-7.2:** the worker-delivery and in-worker verification part is WF-008C AC-6.2 / I15 (D3 amendment, 2026-12-13);
  WF-008B's retained part (vault availability for later attempts without re-reading the source, no value exposure) is
  covered by `forgenode-secrets`. **AC-7.3 readiness:** `not_exercised` until a published worker image carries a harness.
- **AC-7.4:** WF-008C.
