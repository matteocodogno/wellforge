# Node provisioning window: the Mac Studio plan (WF-008B)

> **Historical (scope amendment 2026-12-12, decision A19).** Native macOS autonomous deployment is deferred: this
> window ran, the A18 launcher held, but the Virtualization XPC service kept the account's directory groups, so the
> identity-boundary acceptance failed (`specs/20261211-autonomous-deployment/evidence.md`). The window is closed and
> the autonomous `forge-node` commands refuse on macOS. The plan is kept as the record and as the starting point for any
> future macOS attempt, which needs new authorization and new evidence; §7 (uninstall) and §7.1 still apply.

This is the plan for the **privileged real-host provisioning window** of WF-008B
(`specs/20261211-autonomous-deployment/`, decision D4). Nothing in it has run. It runs only after the maintainer
explicitly approves a window, and each step is executed by the operator, in order, at a terminal.

What this window does NOT include, each needing its own separate authorization:
- reboot or logout tests (boot class A/B/C, plan §11 outcome 6), which wait until WF-009 has finished;
- any real model credential (only the synthetic `WELLFORGE_PROOF_TOKEN`);
- any paid model call, any network or capability-gate change;
- FileVault changes (never: the existing configuration is preserved);
- publishing a worker image.

The command blocks between `generated` markers are rendered from the code (`forgenode.install.provisioning_commands`,
`forgenode.identity.*_commands`) and pinned by `wellforge-plugin/scripts/tests/forgenode-docs.test.py`: if the code
changes, the test fails until this file is regenerated. `forge-node plan` prints the same lines for a real bundle.

## 0. Host facts (read-only survey, 2026-12-11)

| Fact | Value | Consequence |
|---|---|---|
| Hardware | Apple M2 Ultra, 24 cores, 64 GiB | the Lima VM (4 vCPU, 6 GiB) is ≈ 17 % of cores and 9 % of memory |
| macOS | 26.3 (25D125) | `vz` VM type available |
| Free disk (`/System/Volumes/Data`) | 339 GiB | VM disk 20 GiB (sparse) + image ≈ 0.6 GiB + releases ≈ 0.2 GiB |
| FileVault | off | boot class A today; WF-008B never changes it |
| Other VMs | Docker Desktop (the operator's own user, its own `com.docker.virtualization` VM) | independent of Lima; not touched |
| Lima | none running; no `/Library/WellForge`, no `/Library/Application Support/WellForge` | fresh install |
| uids/gids 300–499 | used: 300–308, 395–400, 441 | `install` picks the first id free as both uid and gid (expected 309, 310); `plan` prints the exact values before anything is applied |

## 1. Preconditions (all must hold, else the window does not start)

1. The maintainer's written approval of this window, naming the operator (`--operator`) and the `--authorized-by` text.
2. The bundle: staged from the approved commit on this Mac (`forge-node stage`), its digest **equal** to the digest the CI
   `forgenode-bundle-digest` job published for the same commit (plan §3, B2). Different digest: stop.
3. The canary image: the worker image, pulled by its authorized digest into the node's own daemon (D5) after
   `install` has started that daemon (§4.2, decision A13). **Open decision**: no worker image is published yet;
   publishing one is an external operation that needs its own authorization (plan §12). Without it, the window stops
   after the runtime is up (§4.2 step 7): `register-runtime` and the node service wait.
4. WF-009 is not in a state where it must not be disturbed (CPU and memory headroom, §6). The other session is told
   the window is opening.
5. `forge-node doctor` (unprivileged, from the staged bundle) runs clean of errors except "not installed".

## 2. Artifact provenance and integrity (root of trust)

| Artifact | Pin | Verified by |
|---|---|---|
| CPython 3.13.18 (python-build-standalone 20261208, `aarch64-apple-darwin`, install_only_stripped) | sha256 `84822e19…b45a`, two upstream sources recorded in `config/node/artifacts.json` | `stage` (download + hash), the bundle `SHA256SUMS`, the B1 checks below, `verify` (native closure via WF-008A `closure.verify_image`) |
| Lima 2.3.0 (`lima-2.3.0-Darwin-arm64.tar.gz`) | sha256 `b7af444b…` in `artifacts.json` | as above, plus WF-008A `closure.check_lima` |
| Ubuntu 24.04 cloud image (guest) | `release-20261017`, sha256 `50e24e1f…348e` in the Lima template | Lima's own digest check at `limactl create` |
| Docker Engine in the guest | `docker-ce 5:29.10.2`, `containerd.io 2.4.3`, apt key fingerprint `9DC85822…CD88` | the Lima provision script refuses a different key fingerprint; versions pinned and held |
| WellForge code | the approved commit | the bundle digest = CI digest |

Never copied from operator-writable locations (Homebrew, mise, the development clone): the privileged installer runs
only from the root-owned `incoming/<digest>` copy, after the checks below (D5: "never from the development clone").

## 3. Identities and permissions created

| Identity | Kind | Attributes | Purpose |
|---|---|---|---|
| `_wellforge` | system user + primary group | hidden, shell `/usr/bin/false`, password `*`, home `/Library/Application Support/WellForge/home` (0700), not admin, no supplementary groups | runs the control plane, Lima, and the rootless Docker in the guest (D1) |
| `_wellforge_ops` | group | members: the operator only | transport access to the gateway socket directory; NOT application authorization (D6) |

<!-- BEGIN generated:identities:darwin -->
```sh
/usr/bin/sudo /usr/sbin/dseditgroup -o create -r 'WellForge service' -i 309 _wellforge
/usr/bin/sudo /usr/sbin/dseditgroup -o create -r 'WellForge operators' -i 310 _wellforge_ops
/usr/bin/sudo /usr/bin/dscl . -create /Users/_wellforge UniqueID 309
/usr/bin/sudo /usr/bin/dscl . -create /Users/_wellforge PrimaryGroupID 309
/usr/bin/sudo /usr/bin/dscl . -create /Users/_wellforge UserShell /usr/bin/false
/usr/bin/sudo /usr/bin/dscl . -create /Users/_wellforge NFSHomeDirectory '/Library/Application Support/WellForge/home'
/usr/bin/sudo /usr/bin/dscl . -create /Users/_wellforge RealName 'WellForge service'
/usr/bin/sudo /usr/bin/dscl . -create /Users/_wellforge Password '*'
/usr/bin/sudo /usr/bin/dscl . -create /Users/_wellforge IsHidden 1
/usr/bin/sudo /usr/sbin/dseditgroup -o edit -a OPERATOR -t user _wellforge_ops
```
<!-- END generated:identities:darwin -->

The operator's new group membership applies to **new** login sessions only; running processes (including the other
Claude session) keep their groups.

## 4. The privileged operations, in order

### 4.1 Copy and verify the bundle (system tools only)

<!-- BEGIN generated:provisioning:darwin -->
```sh
/usr/bin/sudo /bin/mkdir -p -m 0755 /Library/WellForge
/usr/bin/sudo /bin/mkdir -p -m 0700 /Library/WellForge/incoming
/usr/bin/sudo /usr/sbin/chown root:wheel /Library/WellForge /Library/WellForge/incoming
/usr/bin/sudo /bin/chmod 0755 /Library/WellForge
/usr/bin/sudo /bin/chmod 0700 /Library/WellForge/incoming
/usr/bin/sudo /bin/sh -c 'test ! -e /Library/WellForge/incoming/<DIGEST>'
/usr/bin/sudo /usr/bin/ditto --noacl --noextattr --noqtn /Users/OPERATOR/wellforge-bundle /Library/WellForge/incoming/<DIGEST>
/usr/bin/sudo /usr/sbin/chown -R root:wheel /Library/WellForge/incoming/<DIGEST>
/usr/bin/sudo /bin/chmod -R -N /Library/WellForge/incoming/<DIGEST>
/usr/bin/sudo /usr/bin/chflags -R 0 /Library/WellForge/incoming/<DIGEST>
/usr/bin/sudo /bin/chmod -R go-w,ugo-s /Library/WellForge/incoming/<DIGEST>
/usr/bin/sudo /bin/sh -c 'cd /Library/WellForge/incoming/<DIGEST> && test -z "$(/usr/bin/find . -type l)"'
/usr/bin/sudo /bin/sh -c 'cd /Library/WellForge/incoming/<DIGEST> && test -z "$(/usr/bin/find . ! -type f ! -type d)"'
/usr/bin/sudo /bin/sh -c 'cd /Library/WellForge/incoming/<DIGEST> && test "$(/usr/bin/find . -type f ! -path ./SHA256SUMS | LC_ALL=C /usr/bin/sort)" = "$(/usr/bin/cut -c 67- SHA256SUMS)"'
/usr/bin/sudo /bin/sh -c 'cd /Library/WellForge/incoming/<DIGEST> && /usr/bin/shasum -a 256 -c SHA256SUMS'
/usr/bin/sudo /bin/sh -c 'cd /Library/WellForge/incoming/<DIGEST> && test "$(/usr/bin/shasum -a 256 SHA256SUMS | /usr/bin/cut -c 1-64)" = <DIGEST>'
/usr/bin/sudo /Library/WellForge/incoming/<DIGEST>/python/bin/python3.13 -I -S -B /Library/WellForge/incoming/<DIGEST>/wellforge/forge-node.py install --bundle /Library/WellForge/incoming/<DIGEST> --expect-digest <DIGEST> --operator OPERATOR --authorized-by AUTHORIZED_BY
```
<!-- END generated:provisioning:darwin -->

Any failing line stops the window. The last line is the only one that runs WellForge code as root, from the verified
root-owned copy.

### 4.2 What `install` does (steps as data, plan §4; `forge-node plan` prints them first)

1. identities (§3), reusing an existing one only if every attribute matches (`identity_conflict` otherwise);
2. directories (§5) with owner, group and mode;
3. `install_python` → `/Library/WellForge/python/<version>/`, `install_lima` → `/Library/WellForge/lima/<version>/`,
   `install_release` → `/Library/WellForge/releases/<release-id>/` (copy, canonical modes, atomic rename);
4. `deployment.json`, `operators.json` and both LaunchDaemon plists **written, not loaded**;
5. `create_lima_instance` as `_wellforge` (`limactl create --tty=false`, fixed environment, N8);
6. `provision_node` as `_wellforge` (WF-008A `node.json`, profile `autonomous_isolated`);
7. `load_service dev.wellforge.lima` (`launchctl bootstrap system …`): launchd starts the root launcher
   `forge-node lima-launch`, which drops to `_wellforge` through the shared verified drop (A16/A18) and execs `limactl`;
   the VM starts, the guest provisions rootless Docker;
`install` stops here (A13): the node's daemon now exists, and the control-plane service is not loaded yet. Then, in
order:

8. `forge-node credential set WELLFORGE_PROOF_TOKEN` (root; §4.3), so the first bootstrap finds its slot;
9. `sudo -u _wellforge … forge-node.py image pull <name>@sha256:<digest>`: the authorized worker image into the node's
   daemon, its provenance verified (WF-008A `images.verify`) — **waits for precondition 3**;
10. `sudo … forge-node.py register-runtime --canary-image sha256:<Id>`: WF-008A `runtime register` as `_wellforge`
    (canary = the pulled image Id), then `load_service dev.wellforge.node`: the root bootstrap reads the declared slots
    from the System keychain, drops to `_wellforge` and execs the service (plan §5.2).

### 4.3 The synthetic credential and the D2 proof (plan §5.3)

The window installs with **only** the synthetic slot: `--slot WELLFORGE_PROOF_TOKEN:proof:d2`. The value is generated
for the proof, held in memory by the proof driver, written with `forge-node credential set` (stdin, never argv) and
removed at the end. The five rows of plan §5.3 are evaluated by `forgenode.proof.keychain_report` through the host
driver `forgenode/proofhost.py`, run from the installed release as root:

```sh
/usr/bin/sudo /Library/WellForge/python/<version>/bin/python3.13 -I -S -B \
  /Library/WellForge/releases/<release-id>/wellforge/forge-node.py proof keychain --operator OPERATOR
```

It refuses unless run as root on an installation whose `deployment.json` declares `WELLFORGE_PROOF_TOKEN`, so it can
never touch a real credential. Its report (JSON, leak-checked before it is printed) and every row's evidence go to
`specs/20261211-autonomous-deployment/evidence.md`. Cleanup (the proof item, the planted keychain, the job's plist
re-bootstrapped) runs in `finally`, and a failed cleanup step fails the report.

Host behaviour the driver assumes and the window must confirm (each recorded, none worked around):
1. `security`'s prompt without a TTY accepts `-T ""` and reads a 17 KiB value unchanged (a truncation fails row 4,
   never passes it);
2. `launchctl bootout` returns after the job exited (the driver also checks `launchctl print`);
3. an unknown `DYLD_` variable reaches the installed interpreter (if the hardened runtime strips it, row 5 reports a
   fail, and the next brief decides);
4. `security create-keychain` with a temporary `HOME` stays out of root's keychain search list;
5. `security -i` reads its commands from stdin without echo;
6. `getconf DARWIN_USER_TEMP_DIR` as each identity resolves its temporary folder (else row 3 reports it unscanned and
   fails);
7. the direct hostile bootstrap's service is bounded to 30 s and killed with its process group.

The failure cases of row 4 (slot missing, an ACL that excludes `/usr/bin/security`, a value over 16 KiB) and the
hostile-environment case of row 5 modify **only the WellForge proof item** in the System keychain, never another item
and never the keychain's lock state. **If row 2 (caller isolation) fails, the macOS reference mechanism stops** (D2):
no plaintext fallback; the next brief proposes the dedicated root-only file keychain (plan §5.3).

### 4.4 Real-host outcomes recorded (plan §11)

1. the D2 proof;
2. whether `limactl start --foreground`, exec'd by the root launcher `forge-node lima-launch` after the verified drop
   (A18) with no GUI session, starts a `vz` VM; and the kernel credential of the host agent, its descendants and the
   helpers macOS launches for it (the Virtualization XPC service, `distnoted`): `doctor`'s `lima_identity` and a
   process scan;
3. the host Docker socket's owner and mode as Lima creates it (must pass WF-008A `check_socket_path`);
4. whether the installed `limactl` keeps its virtualization entitlement;
5. the groups after the drop: the process credential holds only `_wellforge` (observed `[309]`; `os.getgroups()` shows
   the directory list instead, A16);
6. the Lima UNVERIFIED items: ssh over vsock, no guest port forwarded except the Docker socket, `_wellforge` as the guest
   user, the provision script;
7. restart behaviour: a transient exit (75) is retried every 30 s; a refusal (exit 0) is not restarted; the service
   survives the end of the operator's SSH session (AC-5).

A failing outcome stops that part and goes into the next brief; nothing is worked around on the host.

## 5. Files and directories affected

| Path | Owner:group | Mode | Removed by uninstall |
|---|---|---|---|
| `/Library/WellForge` (`releases/`, `python/`, `lima/`, `incoming/` 0700, `etc/`) | root:wheel | 0755 | yes |
| `/Library/WellForge/etc/deployment.json`, `operators.json` | root:wheel | 0644 | yes |
| `/Library/Application Support/WellForge` | root:wheel | 0755 | yes |
| `/Library/Application Support/WellForge/state`, `…/home`, `…/lima`, `…/logs` | _wellforge:_wellforge | 0700 | `state` only with `--purge-state` (refused unless quiescent) |
| `/Library/Application Support/WellForge/ipc` | _wellforge:_wellforge_ops | 0750 | yes |
| `/Library/Logs/WellForge` (`bootstrap.log`, `lima-launch.log`: the two root jobs' own lines) | root:wheel | 0700 | yes |
| `/Library/LaunchDaemons/dev.wellforge.node.plist`, `dev.wellforge.lima.plist` | root:wheel | 0644 | yes |
| System keychain item service `dev.wellforge.node`, account `WELLFORGE_PROOF_TOKEN` | — | — | removed at the end of the proof |
| Local directory records `/Users/_wellforge`, `/Groups/_wellforge`, `/Groups/_wellforge_ops` | — | — | yes |

Nothing else on the host is written: no global Git, Claude Code, MCP, Docker Desktop, Tailscale or security-setting
change, no existing service restarted, no reboot or logout.

## 6. Resource usage and effects on the other Claude session (WF-009)

- **CPU/memory:** while the VM runs, up to 4 vCPU and 6 GiB are committed to it. WF-009's test runs share the host and
  may run slower; nothing of theirs is stopped.
- **Disk:** ≈ 21 GiB at most (VM disk sparse; grows with images pulled into the guest).
- **Network:** the guest downloads the Ubuntu image and the Docker packages during provisioning (outbound HTTPS from
  the VM). Worker containers stay under WF-008A's capability gate (`none`/`run-local`): no network is granted to them.
- **Isolation from WF-009:** a separate identity (`_wellforge`), separate `LIMA_HOME`, separate LaunchDaemon labels
  (`dev.wellforge.*`), separate state root. WF-009's checkout, worktrees, branch, Docker Desktop contexts and its
  foreground `forge-sched serve` are never read or modified. The gateway socket of WF-008B lives in its own `ipc/`
  directory and is not WF-009's `<state>/sched.sock`.
- **Group change:** only the operator's account gains `_wellforge_ops`, effective at the next login.

## 7. Rollback and cleanup

From the installed release (never from the development clone):

```sh
/usr/bin/sudo /Library/WellForge/python/<version>/bin/python3.13 -I -S -B \
  /Library/WellForge/releases/<release-id>/wellforge/forge-node.py uninstall
```

It unloads both LaunchDaemons (`launchctl bootout system/dev.wellforge.node`, `system/dev.wellforge.lima`), deletes the
Lima instance as `_wellforge` (`limactl delete --force wellforge-node`), removes the definitions, releases, configuration
and identities, and keeps `state/` unless `--purge-state` (refused while the store holds a non-terminal attempt or an
open obligation). The proof item is removed with `forge-node credential remove WELLFORGE_PROOF_TOKEN`.

If `uninstall` itself cannot run (for example the release tree is damaged), the manual equivalent, in this order:

```sh
/usr/bin/sudo /bin/launchctl bootout system/dev.wellforge.node
/usr/bin/sudo /bin/launchctl bootout system/dev.wellforge.lima
/usr/bin/sudo -u _wellforge /usr/bin/env -i HOME='/Library/Application Support/WellForge/home' LIMA_HOME='/Library/Application Support/WellForge/lima' /Library/WellForge/lima/<version>/bin/limactl delete --force wellforge-node
/usr/bin/sudo /usr/bin/security delete-generic-password -s dev.wellforge.node -a WELLFORGE_PROOF_TOKEN /Library/Keychains/System.keychain
/usr/bin/sudo /bin/rm -f /Library/LaunchDaemons/dev.wellforge.node.plist /Library/LaunchDaemons/dev.wellforge.lima.plist
/usr/bin/sudo /bin/rm -rf /Library/WellForge '/Library/Application Support/WellForge' /Library/Logs/WellForge
/usr/bin/sudo /usr/bin/dscl . -delete /Users/_wellforge
/usr/bin/sudo /usr/sbin/dseditgroup -o delete _wellforge
/usr/bin/sudo /usr/sbin/dseditgroup -o delete _wellforge_ops
```

After either path, `forge-node doctor` from the staged bundle must report "not installed" and nothing else.

### 7.1 Recovery from an install interrupted during identity provisioning

If `install` stops after creating `_wellforge`, `_wellforge` (group) or `_wellforge_ops` but before writing
`/Library/WellForge/etc/deployment.json`, neither path above applies:
- a rerun refuses the accounts (`identity_conflict`, because no configuration names them);
- `uninstall` needs the configuration it never wrote.

The node is non-ready: nothing is loaded and nothing dispatches. Recovery is manual and guarded (recorded debt in
`specs/20261211-autonomous-deployment/decisions.md`).

1. Read-only guards against the live host. The run stops at the first guard that fails and prints a read-only
   inventory. The guards check:
   - each record by its `GeneratedUID` and exact attributes: uid/gid, shell, home, real name, password `*`, hidden;
   - the members of both groups: the service group has none, the ops group has only the operator;
   - that no other user or group holds the ids or nests the groups;
   - that no process runs as the service uid, and no file is owned by the new ids;
   - that no service is loaded, and no configuration or credential exists;
   - that no account tool or `forge-node` process is running;
   - that the installation log is unchanged.
2. Then, in this order, only for records the guards matched:

```sh
/usr/bin/sudo /usr/sbin/dseditgroup -o edit -d OPERATOR -t user _wellforge_ops
/usr/bin/sudo /usr/sbin/dseditgroup -o delete _wellforge_ops
/usr/bin/sudo /usr/bin/dscl . -delete /Users/_wellforge
/usr/bin/sudo /usr/sbin/dseditgroup -o delete _wellforge
```

3. A post-check: the records and ids are gone, the operator record is intact, the log is unchanged.

The window's first attempt is recovered with exactly this procedure (`evidence.md`, "macOS real host"). A root-only copy of a bundle
in `/Library/WellForge/incoming/<digest>` is inert and may stay: a new bundle stages under its own digest.

## 8. Stop conditions

Stop the window, keep the host as it is at that point (or roll back, at the maintainer's choice), and report when:
- any §4.1 line fails, or `install` refuses;
- a D2 proof row fails (row 2 stops the macOS reference mechanism, D2);
- the VM cannot start under the LaunchDaemon, or its socket fails `check_socket_path`;
- WF-009 reports interference;
- anything would require a step not listed here.
