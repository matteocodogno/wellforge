---
spec: 20261211
generated: 2026-12-11
status: approved
---

# Plan: autonomous deployment (WF-008B)

The ACs are normative in `spec.md`. This plan is normative for the design, and the decisions are recorded in
`decisions.md`. WF-008A ADRs are cited by date-slug. Nothing here changes a WF-008A, WF-007 or WF-009 contract except
where §10 says so, and those changes wait for WF-009's merge.

## 1. Components

New package `wellforge-plugin/scripts/forgenode/` (standard library only, Python ≥ 3.9) and the CLI
`wellforge-plugin/scripts/forge-node.py`. Its first stage runs before any import, using only `sys` and `posix`, with the
same rule as `forge-worker.py`.

| Module | Responsibility |
|---|---|
| `errors.py` | `NodeError(code, message, detail)`, closed code set (§8) |
| `layout.py` | **Single source** for every path, owner, group and mode per platform, parametrised by a `root` prefix (staging) |
| `manifest.py` | the pinned artifact manifest `config/node/artifacts.json`: validation, download, sha256 check, safe extraction |
| `bundle.py` | `stage`: deterministic release bundle, `SHA256SUMS`, bundle digest, `release.json` |
| `identity.py` | service and ops identities: macOS `dscl`/`dseditgroup` and Linux `useradd`/`groupadd` command plans, plus read-only verification |
| `services.py` | rendering of the launchd plists, systemd units and tmpfiles entry; parsing back for `doctor` |
| `install.py` | privileged operations as data (`Step`s), executors (real, staging), `plan`/`install`/`verify`/`uninstall` |
| `lifecycle.py` | upgrade and rollback: quiescence, store-schema compatibility, keep-two releases |
| `secrets.py` | credential slots, payload framing, `Vault`, sources (`KeychainSource`, `SystemdCredsSource`) |
| `bootstrap.py` | macOS privileged credential bootstrap: read slots, hand off, drop privileges, exec the service |
| `service.py` | the service entrypoint as the service identity: checks, bounded runtime wait, status, target hand-off |
| `doctor.py` | deployment readiness (read-only, any user) |
| `images.py` | pull a worker image by authorized digest and write the WF-008A provenance record |
| `proof.py` | D2 Keychain proof and leak scans for the real-host window (§5.3) |

Supporting files:
- configuration: `wellforge-plugin/config/node/{artifacts.json, lima/wellforge-node.yaml}`;
- tests: `wellforge-plugin/scripts/tests/forgenode-*.test.py`, registered by name in `scripts/check-all.sh`.

## 2. Layout (`layout.py`)

`R` is the staging prefix: empty in production, a temporary directory in tests. `<rel>` is
`<install>/releases/<release_id>`, where `release_id` = `<wellforge version>-<first 12 hex of the bundle digest>`.

| Item | macOS | Linux | owner:group mode |
|---|---|---|---|
| install root | `/Library/WellForge` | `/opt/wellforge` | root:wheel/root 0755 |
| releases (WellForge sources only) | `<install>/releases/<id>/` | same | root 0755 dirs, 0644 files, 0755 executables |
| interpreter (stable across releases, B6) | `<install>/python/<pbs version>/bin/python3.13` | same | root, as releases |
| Lima (stable across releases) | `<install>/lima/<version>/` | — | root, as releases |
| incoming (verified copies) | `<install>/incoming/` | same | root 0700 |
| deployment config (not WF-008A's `node.json`) | `/Library/WellForge/etc/deployment.json` | `/etc/wellforge/deployment.json` | root 0644 |
| operator config | `…/etc/operators.json` | `/etc/wellforge/operators.json` | root 0644 |
| Linux credentials | — | `/etc/wellforge/credentials/<NAME>.cred` (encrypted) | root 0600, dir 0700 |
| DMI uuid copy | — | `/etc/wellforge/product_uuid` (WF-008A constant) | root 0444 |
| data root | `/Library/Application Support/WellForge` | `/var/lib/wellforge` | root 0755 |
| state (`node.json`, store, runs, `images/`) | `<data>/state` | same | svc:svc 0700 |
| service HOME (Lima cache, keys) | `<data>/home` | `<data>/home` | svc:svc 0700 |
| Lima home | `<data>/lima` | — | svc:svc 0700 |
| service logs | `<data>/logs` | journald | svc:svc 0700 |
| bootstrap log | `/Library/Logs/WellForge/bootstrap.log` | — | root 0600, dir root 0700 |
| IPC | `<data>/ipc` (BSD: files take the dir's group) | `/run/wellforge` (tmpfiles.d, mode 2750 so files inherit the ops group: N5) | svc:ops 0750/2750; status file 0640 |
| service definitions | `/Library/LaunchDaemons/dev.wellforge.{node,lima}.plist` | `/etc/systemd/system/wellforge-node.service`, `/etc/systemd/user/wellforge-docker.service`, `/etc/tmpfiles.d/wellforge.conf` | root 0644 |

Identities:
- macOS: `_wellforge` and `_wellforge_ops`, each with the first uid/gid free in 300–499. The account is hidden, has
  shell `/usr/bin/false`, password `*`, and home `<data>/home`.
- Linux: `wellforge` (`useradd --system`, shell `/usr/sbin/nologin`, subordinate id range allocated, linger enabled)
  and `wellforge-ops`.
- Operators are added to the ops group only. The service identity is in no supplementary group.

## 3. Artifacts and the bundle

**Manifest.** `artifacts.json` (`schema: wellforge-node-artifacts/1`) lists each artifact with these fields: `name`,
`platform`, `arch`, `url` (https, fixed host allowlist `github.com` / `objects.githubusercontent.com`), `size`, `sha256`,
`sha256_sources` (two independent upstream statements: the release's `SHA256SUMS` and the GitHub asset digest, both
recorded at pin time), `extract_to`, `strip_components`. Pinned now:
- python-build-standalone `cpython-3.13.18+20261208` `install_only_stripped` for `aarch64-apple-darwin`,
  `x86_64-unknown-linux-gnu` and `aarch64-unknown-linux-gnu`;
- Lima `2.3.0` `Darwin-arm64`.

Git is not bundled:
- macOS uses `/Library/Developer/CommandLineTools/usr/bin/git`, which is root-owned. Its closure is checked, and
  `/usr/bin/git` (the `xcrun` shim) is refused.
- Linux uses `/usr/bin/git` from the distro.

Docker on Linux is the distro or Docker apt packages the administrator installs. The installer checks for them and does
not install them (D5: no general provisioning).

**Extraction** refuses any of these: an absolute path, `..`, a device or FIFO, a hard link, a symlink whose target leaves
the tree, or a size over the cap. It strips setuid, setgid and sticky bits. A sha256 mismatch deletes the download and
fails `artifact_unverified`.

**Bundle** (`forge-node stage --out DIR [--platform P --arch A] [--cache DIR]`, non-privileged):

```
<bundle>/release.json   {schema, wellforge_version, wellforge_commit, platform, arch, artifacts[], sources[],
                         executables[], python_version, lima_version, store_schema_version}
<bundle>/python/  <bundle>/lima/ (macOS)  <bundle>/wellforge/{forge-node.py, forge-worker.py, forge-run.py,
                         forgenode/, forgeworker/, forgerun/, config/node/, worker-image/definition.json}
<bundle>/SHA256SUMS     "<hex>  ./<path>" for every regular file except itself, sorted bytewise
```

- The bundle digest is `sha256(SHA256SUMS)`.
- The bundle is deterministic: the same commit, the same artifacts and the same platform give the same digest
  (pinned by a test).
- No `__pycache__`, `.pyc`, `.pth` or `pyvenv.cfg` is included. `stage` refuses a dirty or untracked source file.
- **No symlinks and no special files (review B1).** `stage` resolves every in-tree symlink of an artifact into a regular
  file copy and refuses one whose target leaves the tree. The bundle contains only regular files and directories, and
  `SHA256SUMS` lists exactly the regular files. Executables are invoked by their real names (`python3.13`).
- **Stage on the target OS.** The Linux python-build-standalone tree has paths that differ only by case (terminfo), so
  `stage` refuses them on a case-insensitive filesystem: Linux bundles are staged on Linux (CI or the node). Upstream
  executable bits are kept (Lima helpers, guest agents), and directory symlinks inside an artifact are copied.
- **Provenance limit (N7).** Both `sha256_sources` are hosted on GitHub, so they are independent of transport and
  storage corruption, not of a compromise of the upstream account. Lima's `SHA256SUMS.asc` signature is not verified.
- **Independent digest (review B2).** CI stages the bundle for each pushed commit (job `forgenode-bundle-digest`, macOS
  arm64 and Linux x86_64) and publishes the digests in its log and as an artifact. `--expect-digest` must equal the CI
  digest for the same commit. A digest computed only on the operator's machine is not accepted by the provisioning plan.

## 4. Install, verify, uninstall, upgrade

**The privileged path** (D5, "never from the development clone"):

1. The operator stages the bundle and compares its digest with the CI digest for the same commit (§3, B2).
2. As root, create `<install>` (0755) and `<install>/incoming` (0700) if absent, then copy:
   `ditto --noacl --noextattr --noqtn <bundle> <install>/incoming/<digest>` (Linux: `cp -r --no-preserve=ownership,timestamps,xattr,context`, which keeps the mode: `--no-preserve=all` strips the executable bits), then
   `chown -R root:wheel`, `chmod -R -N` (macOS), `chflags -R 0` (macOS), `chmod -R go-w,ugo-s`.
3. With system binaries only (sealed/system volume), inside `<incoming>/<digest>`:
   - `find . -type l` and `find . ! -type f ! -type d` print nothing;
   - the sorted `find . -type f ! -name SHA256SUMS` list equals the path column of `SHA256SUMS`;
   - `shasum -a 256 -c SHA256SUMS` passes (Linux `sha256sum -c`);
   - `shasum -a 256 SHA256SUMS` equals the CI digest.
4. Only then: `sudo <incoming>/<digest>/python/bin/python3.13 -I -S -B <incoming>/<digest>/wellforge/forge-node.py install
   --bundle <incoming>/<digest> --expect-digest <digest> --operator <name> --authorized-by <text>`.

`forge-node plan` prints exactly these commands; `docs/NODE-PROVISIONING.md` is generated from it and pinned by a test.

The installer re-runs the hash check in-process. It is defence in depth, not the root of trust: step 3 is the root of
trust.

**Steps as data.** `install.plan(layout, bundle, config)` returns an ordered list of `Step(kind, args)`. The order is
pinned (review B8), because WF-008A's node record needs every identity layer at provisioning: identities → directories
→ `install_python`/`install_lima`/`install_release` → configuration and definitions written (not loaded) →
`copy_dmi` (Linux) → `create_lima_instance` (macOS) → `provision_node` (records the VM disk layer) → load the runtime
(Lima daemon / lingering user unit) → `register_runtime` → load the control-plane service. The last two are the
activation steps (A13): `install` runs them only with `--canary-image`; otherwise it stops once the runtime is up, and
the operator runs `credential set`, `image pull` (as the service identity, into the node's own daemon) and
`register-runtime`. The kinds are
`ensure_group`, `ensure_user`, `add_member`, `mkdir`, `install_release` (copy plus canonical modes and atomic rename),
`write_file` (owner, mode, atomic), `provision_node` (in a child process dropped to the service uid: WF-008A
`node.provision(profile="autonomous_isolated", authorized_by=…)` writes `node.json`), `enable_linger`, `copy_dmi`,
`load_service`, `create_lima_instance` (as the service uid, `limactl create --tty=false`), `register_runtime` (as the
service uid, WF-008A `forge-worker runtime register`).
- `plan` prints the steps and performs nothing.
- `install` executes them through an executor:
  - `RealExecutor` runs only fixed absolute binaries with an empty environment, and refuses unless euid is 0.
  - `StagingExecutor` does file operations under `R`, records the identity and service-manager commands instead of
    running them, and maps ownership to the test uid.
- `RealExecutor` gives `limactl` a fixed environment (`HOME`, `LIMA_HOME`, `PATH` of the Lima dir and system dirs),
  never the caller's (N8).
- Service uid and gid come from the account database and the deployment config, never from the service-owned
  WF-008A `node.json` (B3).
- An identity that already exists is reused only if its uid/gid equal the deployment config's (kept state across a
  reinstall: N12); "first free id" applies only to a fresh install.
- Every step is idempotent: it checks, then acts, then re-checks. A pre-existing identity with the wrong attributes
  (admin, shell, wrong ids) is refused (`identity_conflict`) and never "fixed" silently.
  On macOS the re-check after an account mutation reads through a fresh process, bounded (A15).
  Both privilege drops share one proven drop that reads the process credential's groups (A16).

**`verify`** (root or any user, read-only):
- `SHA256SUMS` of the installed release;
- the layout table (§2) owner, group and mode, with the full parent chain through WF-008A `closure.check_path`;
- the native closure of the bundled python, `lib-dynload`, `limactl` and git through WF-008A `closure.verify_image`,
  `check_git` and `check_lima`;
- the service definitions, byte-equal to their rendering from the node config;
- the identities (§2).

**`uninstall`** unloads the services, removes the definitions and releases, and removes the identities. It keeps
`<data>/state` unless `--purge-state`, which refuses while the store holds a non-terminal attempt or an open obligation
(`not_quiescent`). `limactl delete` runs as the service uid.

**Upgrade and rollback** (`lifecycle.py`), never automatic:
1. Verify the incoming bundle (step 3 above). A bundle whose `python_version` differs from the installed one is refused
   (`schema_incompatible`, reason `interpreter_change`): WF-008A's node record pins the interpreter path, and changing it
   needs a WF-008A operation that does not exist yet (recorded debt; B6).
2. Drain: after WF-009 integration, ask the scheduler through the gateway to stop dispatching and wait until idle
   (bounded); before integration there is no dispatcher. Then stop the control-plane service and wait for it to exit.
   A SIGTERM mid-attempt is never used to make a node quiescent (N12).
3. In a child dropped to the service uid, take WF-009's `<state>/sched.lock` (non-blocking `flock`; held → `not_quiescent`)
   and keep it until step 5 ends. Open each WF-007 store under the state directory WITHOUT migrating it (read-only URI)
   and require quiescence with WF-007's own predicates: every task/attempt terminal, every obligation
   `forgerun.lifecycle.is_terminal` (which includes `never_created` and `unused`), no `lease_active`. Otherwise restart
   the old service and refuse with `not_quiescent`. The store location is WF-009's run repository
   (`<state>/repo.git/wellforge/run-state/`, WF-009 R11), resolved through `forgerun.location`.
4. Store schema: the target release records one `store_schema_version` (WF-007 `SCHEMA_VERSION`); it must be ≥ the
   store's `user_version`, else `schema_incompatible`. The first open by a newer release migrates the store forward
   irreversibly: that open is the point of no return, and rollback past it is refused by this same rule (B7).
5. Rewrite the definitions to the new release, load them, and keep the previous release (at most two kept).

The Lima instance is not recreated by an upgrade.

## 5. Credentials

### 5.1 Slots

`deployment.json` has `credentials: [{"name": "ANTHROPIC_API_KEY", "purpose":
"harness:claude-code"}]`.
- A name must pass WF-008A `credentials.name_problem`.
- `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_AUTH_TOKEN` are refused (`slot_refused`, reason `personal_oauth`).
- Slots are names only. No value and no hash is stored in configuration.
- macOS Keychain item: service `dev.wellforge.node`, account `<NAME>`, in `/Library/Keychains/System.keychain`.
- Linux: `/etc/wellforge/credentials/<NAME>.cred`, via `systemd-creds encrypt --name=<NAME>`.

### 5.2 macOS bootstrap (`forge-node.py bootstrap`, root, launched by `dev.wellforge.node.plist`)

1. **First stage.** `-I -S`, an empty environment except what launchd sets, and the path rule with owners {root} for
   the release. It never imports from a path below the operator's home or from `incoming/`. A first-stage refusal in
   `bootstrap` and `service` modes writes one classified stderr line and exits 0 (B4): it is deterministic, so a restart
   could only repeat it.
2. **Configuration.** Read `deployment.json` (`config.read_protected`, owners {root}). Only the declared slots are
   read. Then pre-check the drop (B4): resolve the service uid/gid from the account database, require them equal to the
   config's, require the account non-admin. If that fails, nothing else happens: one stderr line, exit 0.
   **Root never writes under a service-owned path (B3).** A refusal after the pre-check (missing slot, configuration)
   still drops privileges, without a payload, and execs `service --refused <code>`; the service identity writes the
   `phase: refused` status itself and exits 0.
3. **Retrieval.** For each slot, spawn `/usr/bin/security find-generic-password -s dev.wellforge.node -a <NAME> -w
   /Library/Keychains/System.keychain`.
   - Everything is fixed absolute: the binary, the keychain path and the argv. The secret never appears in argv.
   - `env={}`, stdin `/dev/null`, `start_new_session=True` (no controlling TTY), `close_fds=True`.
   - Bounded: a 10 s timeout and 16 KiB per value, 64 KiB in total.
   - A non-zero exit, a timeout, an empty or oversized value: `credential_unavailable` with the slot name only. stderr is
     classified (`not_found`, `interaction_not_allowed`, `other`) and never echoed. `not_found` and
     `interaction_not_allowed` are permanent (the `service --refused` path); `other` and a timeout are transient
     (exit 75, throttled), because securityd may not be ready early in a boot (N3).
4. **Hand-off without a persistent root process and without a one-shot hazard.**
   - Create a pipe. The read end is inheritable; the write end is close-on-exec.
   - Double-fork the writer: the parent forks child A; A forks grandchild B and exits at once; the parent reaps A with
     `waitpid`, so no zombie is left. B first closes its inherited read end (so a dead reader gives EPIPE, N1), then
     (root) writes the framed payload, closes the write end and calls `_exit(0)`;
     `alarm(30)` bounds it. Launchd adopts and reaps B.
   - The parent closes its copy of the write end before it drops privileges and execs the service.

   There is no root process after the payload is written, and no file.
5. **Privilege drop.** In order: `setgroups([])`, then `setgid(svc_gid)`, then `setuid(svc_uid)`. Then verify that
   `getuid`, `geteuid`, `getgid` and `getegid` match, that the process credential's groups are a subset of `{svc_gid}`, and
   that `setuid(0)` fails with `EPERM`. On macOS the credential's list comes from libSystem's plain `getgroups`, not
   `os.getgroups()` (the directory list), and no group is tolerated (A16, superseding A7). Any deviation: one stderr line, exit 0, no exec (B4).
6. **Descriptors.** Close every descriptor except 0, 1, 2 and the payload read end (`os.closerange`, which on macOS needs
   the `getrlimit` bound). stdin becomes `/dev/null`. The service reopens stdout/stderr onto `<data>/logs/service.log`
   (service-owned) as its first act after the first stage, so it neither writes into nor can truncate the root-only
   bootstrap log (N2).
7. `execve` the fixed service argv (`<install>/python/<version>/bin/python3.13 -I -S -B <rel>/wellforge/forge-node.py service --config …
   --credentials-fd N`) with the environment `{}`.

Exits of the root bootstrap: 0 for a refusal it cannot hand to the service (first stage, drop pre-check), 75 for a
transient retrieval failure. Every other outcome is the service's. It always writes one classified line to
`bootstrap.log`, and never a value.

### 5.3 D2 proof (`forge-node proof keychain`, real host only, synthetic slot `WELLFORGE_PROOF_TOKEN`)

| D2 requirement | Demonstration | Pass condition |
|---|---|---|
| No GUI, TTY or authorization | the bootstrap path run by launchd (`launchctl kickstart`) with a synthetic slot, writing the payload's sha256 to the status file | sha256 matches the value set; no prompt; bounded |
| Unauthorized caller denied, same binary | `/usr/bin/security … -w` run as `_wellforge` and as the operator, through `sudo -u` with no TTY and a 10 s bound; also through `launchctl asuser` for the operator | non-zero exit, no value on stdout, no prompt pending |
| No leak | during the proof: `ps -axww -o pid,command`, `ps -E`/`eww` snapshots, the logs, the status file, the state dir, `/tmp`, `/private/var/folders` of both identities, and the release tree scanned for the value and its base64/hex forms | zero matches |
| Explicit failure | slot missing; an ACL that excludes `security`; a value over 16 KiB | `credential_unavailable`, exit 0 with `phase: refused`, within 15 s |
| No redirection | bootstrap run with a hostile `HOME`, `TMPDIR` and `PATH`, a planted user keychain and a `DYLD_*` variable | first stage refuses `DYLD_*`; otherwise the System-keychain value or a refusal, never the planted one |

"Locked" is exercised through the classified-stderr fault path with a fake `security` binary in tests. It is not
exercised on the host, because locking the System keychain would change system security state.

**If the caller-isolation row fails,** the macOS reference mechanism stops (no fallback to a plaintext file). The next
brief presents the smallest viable alternative: a dedicated file keychain in a root-only 0700 directory, opened by the
bootstrap. Its isolation would rest on file permissions, and it would be proved by the same table.

### 5.4 Availability across runs (the one-shot pipe question)

The service reads the payload from `--credentials-fd` once, at start, into a `Vault`, and closes the descriptor.
- The `Vault` holds values in memory only: it refuses `repr`, pickling and iteration of values, like WF-008A `Prepared`.
- It is never consumed. Per attempt it provides either a mapping for WF-008A `credentials.prepare(environ=…)` with `env:`
  grants (same process), or a fresh pipe per grant with a bounded writer thread, giving `fd:` grants (separate controller
  process).
- On Linux the `Vault` is filled from `$CREDENTIALS_DIRECTORY/<NAME>` at start, with the same bounds.
- Rotation: `credential set` then `forge-node restart`, which needs quiescence or `--when-idle`. A running service never
  re-reads its source.

### 5.5 Credential CLI (administrator)

`forge-node credential set|remove|status <NAME>` (root):
- `set` reads from stdin when it is not a TTY. Otherwise it uses `getpass` (no echo). It refuses argv values and refuses
  an undeclared slot.
- On macOS it calls `security add-generic-password -U -s … -a … -T /usr/bin/security -w` in a new session (no
  controlling TTY, so `security` reads its prompt from stdin), feeds the value twice (prompt and confirmation), then reads
  the item's attributes back to confirm it exists. The value is never put in argv, not even as a fallback (N6). On Linux it calls `systemd-creds encrypt --name=<NAME> - <file>`.
- `remove` deletes the item or the file.
- `status` reports present or absent only.
- Revocation at the provider is the administrator's, and the docs say so.

## 6. Service entrypoint (`forge-node.py service`, as the service identity)

0. `--refused <code>` (from the bootstrap): write `phase: refused` with the code and exit 0. Nothing else runs.
1. First stage, then reopen stdout/stderr onto the service log (N2). Then the second-stage closure (`closure.second_stage`) with the paths recorded in the root config.
2. Read the `Vault` (§5.4). Close the fd.
3. `node.load(state)` and `check_invocation(session="scheduler", unattended=True)`. `profile` must be
   `autonomous_isolated`; otherwise refuse with `profile_mismatch`, permanent. Then check the node binding.
4. **Runtime wait** (bounded, default 300 s; macOS: the Lima VM boots under its own daemon): poll the recorded socket
   with WF-008A endpoint verification and continuity (`runtime`). Before the wait, write `phase: waiting_runtime`; on
   timeout, write `phase: runtime_unavailable` with a consecutive-failure count (kept in the status file), then exit 75,
   so the endless throttled retry is visible to `doctor` (N4).
5. Write `<ipc>/status.json` (`wellforge-node-status/1`: `phase`, `code`, `reason`, `since`, `release_id`, `pid`,
   `credentials` as names only, `cloud_connected: "unavailable (WF-008C)"`) with an atomic replace, mode 0640.
6. **Target.**
   - Before WF-009 integration the target is `none`: phase `ready`, and no dispatch, no recovery and no scheduling.
     It stays up and handles SIGTERM.
   - After integration the target is WF-009's scheduler, which performs WF-007 `recover` plus WF-008A reconciliation
     before its first dispatch (its plan §8, step 1). WF-008B never dispatches and never recovers on its own.

**Exit codes** (both platforms):

| Exit | Meaning | Service manager |
|---|---|---|
| 0 | stopped deliberately, including a permanent refusal (`phase: refused`) | no restart |
| 75 | transient | restart after ≥ 30 s |
| 70 | internal | restart after ≥ 30 s |
| 3 | first stage of the other CLI modes (`doctor`, `install`, …) | — (in `bootstrap`/`service` modes a first-stage refusal exits 0, B4) |
| 243 | systemd could not load a credential (missing or undecryptable `.cred`), before our code runs | `RestartPreventExitStatus=3 243`; `doctor` maps unit result 243 to `credential_unavailable` (B5) |

## 7. Service definitions (`services.py`)

**macOS `dev.wellforge.node.plist`** (root job, the bootstrap):
- `ProgramArguments` absolute into `<rel>`;
- no `EnvironmentVariables`;
- `RunAtLoad`; `KeepAlive={SuccessfulExit:false}`; `ThrottleInterval=30`; `Umask=63`;
- `StandardOutPath` and `StandardErrorPath` = the bootstrap log;
- `ProcessType=Standard`.

**macOS `dev.wellforge.lima.plist`** (root job, the Lima launcher, decision A18):
- `ProgramArguments` absolute into `<rel>`: `forge-node.py lima-launch --config <etc>/deployment.json`;
- no `UserName`, `GroupName`, `InitGroups` or `EnvironmentVariables`: launchd cannot give the credential a
  setgroups(), so the launcher drops through `forgenode.privdrop` itself (A16), then execs
  `[<install>/lima/<version>/bin/limactl, start, --foreground, --tty=false, wellforge-node]` with
  `{LIMA_HOME, HOME, PATH=<install>/lima/<version>/bin:/usr/bin:/bin:/usr/sbin:/sbin}` (the version from the release
  record);
- the same `KeepAlive` and throttle; `Umask=63`; `ProcessType=Standard`;
- `StandardOutPath`/`StandardErrorPath` = the root-only `/Library/Logs/WellForge/lima-launch.log`; Lima's own output
  goes to `<data>/logs/lima.log`, which the launcher opens only after the verified drop.

`limactl autostart` is not used, because it would point at the operator-writable Homebrew `limactl`.

**Linux `wellforge-node.service`:**
- `User=wellforge`, `Group=wellforge`, `SupplementaryGroups=`;
- `ExecStart` absolute;
- `LoadCredentialEncrypted=<NAME>:/etc/wellforge/credentials/<NAME>.cred` per slot;
- `Restart=on-failure`, `RestartSec=30`, `RestartPreventExitStatus=3 243`;
- `NoNewPrivileges=yes`, `ProtectSystem=strict`, `ReadWritePaths=/var/lib/wellforge /run/wellforge`, `PrivateTmp=yes`,
  `RestrictSUIDSGID=yes`, `LockPersonality=yes`, `ProtectKernelTunables=yes`, `ProtectControlGroups=yes`;
- `After` and `Wants` the service user's `user@<uid>.service`.

**Linux `wellforge-docker.service`** (user unit, `ConditionUser=wellforge`): `ExecStart=/usr/bin/dockerd-rootless.sh --config-file=/etc/wellforge/docker-daemon.json` (WF-008C amendment, below), `Environment=` `HOME=%h`, `XDG_RUNTIME_DIR=%t`, `XDG_CONFIG_HOME=%h/.config`, `XDG_DATA_HOME=%h/.local/share`, `ExecStartPost=/usr/bin/chmod 0600 %t/docker.sock` (dockerd creates the socket 0660, which WF-008A refuses),
`Restart=on-failure`, `RestartSec=30`.

**Linux tmpfiles:** `d /run/wellforge 2750 wellforge wellforge-ops -` (setgid: new files take the ops group, N5).

Rendering is deterministic and byte-compared by `verify`. Validation uses `plutil -lint` (macOS) and
`systemd-analyze verify` (CI).

**Lima template** `config/node/lima/wellforge-node.yaml`:
- `vmType: vz`, 4 CPU, 6 GiB, 20 GiB;
- images pinned by digest (taken from the Lima 2.3.0 bundled template at pin time);
- `mounts: []`, `containerd: {system: false, user: false}`;
- a provision script that installs rootless Docker from Docker's apt repository with the key fingerprint and package
  versions pinned;
- `portForwards`: the Docker socket only (`guestSocket` → `{{.Dir}}/sock/docker.sock`), then `ignore: true` rules for
  every guest IP;
- it must pass WF-008A `closure.check_lima`.

## 8. Doctor and error codes

`forge-node doctor [--json]` is read-only, and the result is `ok` only when every applicable check passes. A check the
caller's uid cannot read is `unverifiable` (never ok) and names the user who can run it. The checks are:
- release hashes;
- the layout chain;
- the closure;
- definitions equal to their rendering and loaded (`launchctl print system/<label>`, `systemctl show`); a unit result
  of exit 243 is reported as `credential_unavailable` (B5);
- the release inventory: the installed tree's regular files equal `SHA256SUMS` exactly (no extra module or `.so`), and
  it has no symlink or special file;
- identities (§2);
- operator membership of the ops group, and the operator's admin status (reported);
- the IPC directory and the status file;
- the Lima config (`check_lima`);
- credential slots (declared names; loaded names from the status file);
- the FileVault status and the boot-recovery class (§11);
- `cloud_connected: unavailable (WF-008C)`.

`NodeError` codes (closed set): `artifact_unverified`, `bundle_unverified`, `install_unsafe`, `identity_conflict`,
`identity_unverifiable`, `not_root`, `not_quiescent`, `schema_incompatible`, `credential_unavailable`, `slot_refused`,
`profile_mismatch`, `runtime_unavailable`, `closure_unverified`, `service_definition_mismatch`, `unsupported_platform`,
`config_invalid`, `image_store_unsupported`, `image_store_migration_required`, `egress_guard_unverified`,
`egress_guard_failed_closed`. Each carries an
operator action string. (`image_store_*`: WF-008C amendment of 2026-12-14, see "Amendment: the runtime's image store"
below. `egress_guard_unverified`: WF-008C amendment of 2026-12-22, the guest-local egress guard, see
specs/20261211-controlled-egress/decisions.md D1 amendment; `egress_guard_failed_closed`: the durable fail-closed marker,
WF-008C integration.md §7.60.)

## 9. AC → evidence

| AC | Executable evidence | Required environment |
|---|---|---|
| 1 | the CI `forgenode-bundle-digest` job equals a local stage of the same commit (B2); `forgenode-bundle.test.py` (determinism, tamper, hash path), `forgenode-install.test.py` (staging plan, idempotence, uninstall) | local + CI; **real**: CI Linux install job, macOS window |
| 2 | `forgenode-identity.test.py` (command plans, conflict refusal); real `check_invocation` against the created identity; an ops-group member is refused reading state, logs and credentials (permission probe as that user) | **real**: CI Linux job, macOS window |
| 3 | `forgenode-install.test.py` verify-after-tamper (operator-writable file, extra `.pth`, extra `.so`/module not in `SHA256SUMS`, symlink, writable parent); the B1 inventory commands on a tampered bundle; closure on the installed tree | **real**: CI Linux job, macOS window |
| 4 | `forgenode-service.test.py` (exit-code mapping, bounded wait, status); systemd restart/refusal observed in CI; launchd in the window | **real**: CI, macOS window |
| 5 | CI: the system unit and the lingering user manager (rootless dockerd) stay active after the provisioning session ends; stated limit: a GitHub runner cannot end a real SSH login, so the macOS SSH disconnect is the real proof | **real** |
| 6 | `forgenode-secrets.test.py`, `forgenode-service.test.py` (missing, oversized, timeout, fake `security` stderr classes) | local + real |
| 7.1 | `forgenode-secrets.test.py`; CI `systemd-creds` round trip with a synthetic value; macOS §5.3 proof | **real** |
| 7.2 | `forgenode-secrets.test.py` (Vault reused across N attempts, fd grants); real container delivery digest check | CI (rootless dockerd) + macOS window |
| 7.3 | readiness probe test with a fake harness; real: `not_exercised` while the verified image has no harness | stated |
| 7.4 | not in WF-008B (WF-008C) | — |
| 8 | existing WF-007/WF-008A recovery suites (reused, unchanged) + `forgenode-service.test.py` (no dispatch before target) + WF-009 scenario after integration | after WF-009 |
| 9 | the existing suites green on the branch (`mise run check`); `forgenode-policy.test.py` import-graph check: no forgeworker/forgerun/hook module imports forgenode | local + CI |
| 10 | `forgenode-policy.test.py`: no code path writes or accepts `unrestricted`/egress; doctor line | local |
| 11 | WF-009 integration scenario (gateway across uids) | after WF-009 |
| 12 | `docs/NODE-DEPLOYMENT.md`, `specs/…/evidence.md`, pinned by `forgenode-docs.test.py` | local |
| 13 | `forgenode-cli`, `-bootstrap`, `-limalaunch`, `-service`, `-doctor` and `forgeworker-node` suites: the production table refuses every autonomous entry point on macOS before any read, environment variables cannot re-enable it, `check`/`stage`/`verify`/`doctor`/`uninstall` stay available; trusted-development suites unchanged | local (macOS) + CI (Linux: the gate admits) |
| 14 | `forgenode-runtimeid.test.py` (fake `/proc` topologies: each class, foreign group, capability, foreign mapping, unknown process, missing component, unreadable `/proc`, unsafe subid file); `forgenode-service` A20 cases; **real**: CI Linux e2e step 9b (independent reader, access probes with negative and positive controls, fail-closed group add/remove, recovery to `ready`) | local + **real**: CI Linux job |

**Scope amendment (A19, 2026-12-12).** The "macOS window" cells above are historical: native macOS autonomous
deployment is deferred, its real-host acceptance stays recorded as FAIL in `evidence.md`, and this milestone passes on
the Linux cells only.

Evidence reuse:
- WF-008A's real-Docker results (CI run 48285329759) are reused only for the unchanged `forgeworker` code paths.
- WF-008B evidence is new.
- A fake-root or rendering test never stands in for a "real" cell.

## 10. WF-009 integration contract (after merge; nothing here is implemented before)

> Resolved at T12 on the merged code (WF-009 `161a856`): decisions.md A21. Every item below was kept; N10 was decided as
> follows: the root-owned operators file replaces WF-009's owner-only one on the node; the socket is 0660 in `<ipc>`; the
> autonomous mode is the `scheduler` session.

1. **Scheduler session.** `forge-sched serve` gets an autonomous mode: `check_session(session="scheduler",
   unattended=True)` on an `autonomous_isolated` node. WF-008B's `service.py` calls it as the target, passing a
   `NodeContext(node, vault, ipc_dir, status, runtime)`. Credentials reach the adapter from the `Vault`, never from
   `CLAUDE_CONFIG_DIR` / `claude auth login`.
2. **Gateway.** The socket is `<ipc>/sched.sock`, owner the service identity, group ops, mode 0660; the directory is
   0750 and operators cannot write it. Owner, group and mode are verified at bind and at every accept. The peer uid comes
   from the kernel and is checked against the root-owned `operators.json`. Group membership grants transport only.
   Disconnected peers are handled by WF-009's existing fix, which is kept.
3. **Store and state** stay in `<state>` (0700). Operators never get them.
4. **Known differences to reconcile at T12 (N10):** WF-009 validates `operators.json` as owner-only, while WF-008B
   writes it root 0644 (readable by the service, writable only by root); WF-009 binds `sched.sock` 0600 in `<state>`,
   WF-008B needs it 0660 in `<ipc>`; WF-009's `runner` session refuses autonomous nodes, so autonomous mode is the
   `scheduler` session. Each is decided on the merged code, recorded in the ADR, and never pre-empted here.

## 11. Boot recovery classes and the real-host window

| Class | When | Human |
|---|---|---|
| A: no intervention | FileVault off, or a planned `fdesetup authrestart`; Linux without interactive disk unlock; power restore with `autorestart` | none |
| B: remote human authentication | FileVault on, macOS 26 Apple silicon with Remote Login enabled: unlock over SSH in preboot (operator-stated platform capability, UNVERIFIED on this host, where FileVault is off). Preboot has no Tailscale: a LAN path or a LAN jump host is needed | remote |
| C: physical presence | FileVault on and no network path in preboot | on site |

`doctor` reports the class. WF-008B never changes FileVault.

**Outcomes decided only on the real host** (provisioning window, `docs/NODE-PROVISIONING.md`):
1. the D2 proof (§5.3);
2. whether `limactl start --foreground`, exec'd by the root launcher after the verified drop (A18) with no GUI
   session, can start a `vz` VM, and the kernel credential of every Lima process and OS-launched helper;
3. the host socket's mode and owner as Lima creates it (it must pass WF-008A `check_socket_path`);
4. whether the release `limactl` keeps its virtualization entitlement;
5. `getgroups()` after the drop (observed in the window: credential `[309]`; A16);
6. a cold boot (only in a separately authorized window): securityd readiness for the bootstrap (N3), Lima autostart,
   recovery hand-off.

Each outcome is recorded in `evidence.md`. A failure stops that part and goes to the next brief.

Outcome 2 failed for the OS-launched Virtualization XPC service (directory groups, 2026-12-12), which led to the A19
scope amendment. The window is closed; outcomes 1, 3, 4 and 6 are not pursued in this milestone.

## 11a. Platform scope and Linux runtime identity (A19, A20)

- `forgeworker/support.py` is the one table (`AUTONOMOUS_PLATFORMS`, `DEFERRED`). `forgenode/scope.py` loads it for the
  root entry points without the forgeworker package. Gates: CLI `require_autonomous` (plan, install, register-runtime,
  image, credential, proof), `bootstrap`, `lima-launch`, `service._main`, `node.check_invocation`. `doctor` reports
  `platform` first.
- `forgenode/runtimeid.py` reads kernel credentials from `/proc` (plan of classes in decisions A20). The service calls
  `check_self` before `_release` and `verify` after the runtime wait, before `ready`; `NodeContext.verify_identity` is
  the hook T12 calls before each dispatch. `doctor` reports `runtime_identity`.
- Real evidence: `scripts/tests/forgenode-linux-e2e.sh` step 9b.

## 11b. Amendment: the runtime's image store (operator, 2026-12-14; WF-008C)

Amends §2 (layout), §4 (install, verify), §7 (the rootless user unit) and §8 (doctor, codes) for Linux; the decision and
its context are WF-008C's (`specs/20261211-controlled-egress/decisions.md`, "Docker image-store compatibility";
integration.md §7.16). The node's dockerd runs the classic image store, because every image Id, pin and A1 comparison
is a config digest:
- layout: `/etc/wellforge/docker-daemon.json`, root 0644 (`{"features": {"containerd-snapshotter": false},
  "storage-driver": "overlay2"}`), passed by the user unit with `--config-file` so dockerd reads no other daemon
  configuration; kept by `uninstall`, removed by `--purge-state`;
- one check, `forgenode/imagestore.py`, of the daemon's own `/info`: `Driver` `overlay2` and no containerd snapshotter in
  `DriverStatus`, else `image_store_unsupported` (closed reason, action). `install` runs it after the runtime starts
  (`require_image_store`), `doctor` reports `runtime_image_store`, the service runs it before `ready` and before every
  dispatch (with A20, through `verify_identity`); `verify` byte-compares the file and checks the unit's argument;
- the first install step (`image_store_preflight`) judges an existing runtime data root before anything changes: a node
  whose daemon runs another store and holds any image, container, volume or non-default network, or cannot be inspected,
  is refused `image_store_migration_required` with the explicit procedure (`docs/NODE-DEPLOYMENT.md`, "Migrating an
  existing node"); only an empty runtime is switched.
Bounded: containerd-aware image identity is a recorded future requirement. macOS (Lima guest), Docker Desktop and other
daemons are unchanged.

## 12. Risks

- **Same-uid runtime (D1).** A VM, hypervisor or rootlesskit escape is a control-plane compromise. This is stated in
  the docs and in `doctor`'s notes.
- **macOS Keychain caller isolation** is unproven until §5.3 runs.
- **Worker image.** There is no published worker image to pull by digest yet; publishing one is an external operation
  that needs authorization. AC-7.2 real delivery uses the WF-008A test image procedure in CI. *(Superseded 2026-12-13:
  worker delivery and its in-worker check moved to WF-008C AC-6.2 / I15, D3 amendment.)*
- **Shared `check-all.sh` and `ci.yml`:** WF-009 edits them too, so these edits are kept additive and rebased after it merges.
