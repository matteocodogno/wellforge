# WF-008 feasibility experiments (E1-E10)

Status: findings for the plan stage. Experiment code lived in `/tmp/wf008-feas/` and was deleted after the run; the
load-bearing scripts are summarised here, not committed. All secrets were synthetic
(`WF_SYNTH_SECRET=synth-1f3a9c2e77d04b6a8e51c0d3f2a49b17`). No paid API calls; no real credentials, `~/.ssh`,
`~/.claude`, `~/.config` or dotenv files were read. External network attempts (1.1.1.1:443, example.com) were made
only to prove they FAIL (and once as a positive control on the default bridge).

## Environment provenance

| Item | Value |
|---|---|
| Host OS | macOS 26.3 (build 25D125), Darwin 25.3.0, arm64 |
| Docker Desktop | 4.49.0; Docker client/engine 28.5.1; daemon `linux/arm64`, kernel 6.10.14-linuxkit, cgroup v2, runc, containerd image store |
| Docker context | `desktop-linux` -> `unix://$HOME/.docker/run/docker.sock` (a second `default` context points at `/var/run/docker.sock`) |
| Worker image | `python:3.13-slim` pinned `python@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7` (Debian 13 trixie, aarch64, Python 3.13.18) |
| Git image | `alpine/git@sha256:e4b3f90659bd0bb4f68a3ebbefe976ec5d7b65e9299ec7f11448ecb876b719ec` (git 2.56.1) |
| Other digests seen | `alpine:3.20@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc` (pulled, unused); `postgres:16-alpine@sha256:f2f98726820d0342055351c6e9d36e705f5bfffb3dd53ff556325114b08afb6d` (already present, unused: a python `http.server` served as the service container) |
| Host git / Python | git 2.56.1; Python 3.14.0 (host sqlite 3.51.1) |
| SQLite linked in worker image | **3.46.1** (< 3.51.3: the WF-007 store must never live inside the worker, as the spec already requires) |
| Docker Desktop VM | 24 CPUs, 8 GB RAM, 1 GB swap file in the VM (see E3) |

This is Docker Desktop (a LinuxKit VM, virtiofs bind mounts, `fakeowner` ownership mapping). A Linux CI runner with a
native dockerd behaves differently where noted.

Note on zsh: several first attempts failed because an unquoted `$common` option string is not word-split in zsh. The
backend must build argv as a list, never a shell string (this also removes injection risk, AC-5.5).

---

## E1 Private git checkout - FEASIBLE

Source repo: linked worktree, `pre-commit` hook, `credential.helper`, `url.<synthetic-token-url>.insteadOf`,
`include.path`, `remote origin`, `core.hooksPath`, an alternates file (created, then removed), an extra branch
`secret-branch`, and a dirty working tree (`.M a.txt` + untracked `u.txt`).

Private checkout recipe A (preferred: exactly one explicit sha, no branch names trusted):
```
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null
git init --template=<empty-dir> -b main priv
git -C priv fetch --no-tags --no-write-fetch-head [--depth=1] <source> <BASE_SHA>   # rc=0 (protocol v2 allows by-sha)
git -C priv update-ref refs/heads/wf/run1 <BASE_SHA>; git -C priv symbolic-ref HEAD refs/heads/wf/run1; git -C priv reset --hard
git -C priv config --local core.hooksPath <path-to-empty-dir>     # + core.fsmonitor=false
```
Recipe B also works: `git -c init.templateDir= clone --no-local --no-hardlinks --no-checkout --single-branch --branch main --no-tags <src> priv2 && git -C priv2 remote remove origin`.

Observed (recipe A):
- `.git/config` holds only core keys + `hooksPath` + `fsmonitor=false`; no credential, url, include, remote or branch sections. Recipe B after `remote remove`: nothing but core.* either.
- `.git/hooks` does not exist (empty template); `objects/info/` has no `alternates`.
- Inode overlap of all object files with the source repo: **0** (`comm -12` of sorted inode lists); a fetch over the local transport copies through the pack protocol, never hardlinks. (`clone --no-local --no-hardlinks` gives the same.)
- Refs: only `refs/heads/wf/run1`; `secret-branch` absent (`rev-parse` fails); dirty `a.txt`/`u.txt` content absent (checkout shows the committed `base\ntwo`).
- The source hook never fired (marker file absent).
- `--depth=1` writes `.git/shallow` (log shows `(grafted)`). It narrows history to the authorized commit but is optional; without it the checkout holds all history reachable from the base, which is information the sha holder already has.
- Fetching from the source runs only `git upload-pack` in the source under the controller's protected config; the controller must still never run porcelain (`git status`, `git log` with fsmonitor/textconv) inside the source or the private checkout.

Dirty source worktree, options and detection:
- Detect: `git status --porcelain=v2 --untracked-files=all --ignored=no` (non-empty means dirty; here `1 .M ... a.txt` and `? u.txt`), `git diff --quiet HEAD` rc=1, per linked worktree `git -C <wt> status --porcelain`, plus `git stash list`.
- Option 1, refuse (default, fail-closed): the private checkout is made from an explicit sha, so dirt is simply *not copied*; the caller is told, or the request is refused with `require_clean=True`.
- Option 2, explicit snapshot: the controller (not the worker) makes a commit from the dirty tree with a throwaway index (`GIT_INDEX_FILE=<tmp> git add -A && git write-tree && git commit-tree`) and passes that sha; the snapshot needs the secret-file and symlink scanning of AC-3.4..3.6 because `add -A` would pull in dotenv files.
Both are feasible; refusing is cheaper and keeps the "authorized revision" contract single-sourced.

Container mount (only `priv/` bind-mounted at `/workspace`; `--user 501:20`, `--cap-drop ALL`, `no-new-privileges`, `--read-only`, uid-owned tmpfs for `/tmp` and HOME, `--network none`, `GIT_CONFIG_GLOBAL=/dev/null` etc.):
```
uid=501 gid=20(dialout)
## wf/run1
dabe077 (HEAD -> wf/run1, feature-x) worker commit 1      # status, add, commit, branch, log, diff --stat all worked
```
- Inside: the source's host path and `/Users` do not exist; `/proc/mounts` shows only `/workspace`; `git rev-parse --git-common-dir` is `.git` (the private one); no `wellforge/` directory inside it. `docker inspect .Mounts` showed the one bind mount plus one anonymous volume `/git` that the `alpine/git` image declares via `VOLUME`: **the backend must remove containers with `-v`, or choose images without `VOLUME`**.
- The worker can edit its own `.git/config` and plant hooks, so nothing in the control plane may run git inside it (E2 uses a bundle).

Docker Desktop vs Linux: on Linux the bind-mounted directory must be owned by the container uid (`chown`, or `--user $(id -u):$(id -g)`); Docker Desktop's `fakeowner` hides mismatches, so tests that pass on macOS can fail on Linux. Rootless/userns-remap daemons change the mapping again.

## E2 Artifact handoff - FEASIBLE

Control plane (`validate.py`, git run with `-c core.hooksPath=/dev/null -c transfer.fsckObjects=true -c core.fsmonitor=false`, `GIT_CONFIG_GLOBAL/SYSTEM=/dev/null`, `HOME=/nonexistent`):
`git bundle create out.bundle wf/out ^<BASE>` (worker side) -> `git bundle verify` (needs the BASE prerequisite in the scratch repo; on a repo lacking it: `error: Repository lacks these prerequisite commits`) -> `git bundle list-heads` (only `refs/heads/wf/*` accepted) -> `git fetch <bundle> 'refs/heads/wf/*:refs/wf-quarantine/<run>/*'` into a **separate bare scratch repo** -> checks: `merge-base --is-ancestor BASE tip`, `rev-list --count` cap (50), no merge commits, `diff-tree -r -z --raw` per path: path confinement; mode only 100644/100755; 120000 symlink target read via `cat-file blob` and rejected if absolute or normalising outside the tree; 160000 gitlink rejected; blob size cap (1 MB); file-count cap; bundle size cap (5 MB, before fetch).

| Case | Outcome |
|---|---|
| good bundle (1 commit) | `accepted: true`; `refs/wf-quarantine/run1/out` created |
| malicious: `leak -> /etc/passwd`, `d/up -> ../../../etc/shadow`, `.gitattributes` (`* filter=evil`), `.gitmodules` | rejected: `leak: symlink escapes -> '/etc/passwd'`, `d/up: symlink escapes -> '../../../etc/shadow'`, `.gitattributes: forbidden path`, `.gitmodules: forbidden path` |
| bundle of an unrelated root | `base is not an ancestor` (the fetch still stored it under the quarantine namespace: **delete `refs/wf-quarantine/<run>` on any rejection**) |
| 2 MB random blob | `big.bin: blob too large` |
| tree entry `.git/config` | cannot be built: `git update-index --cacheinfo` -> `error: Invalid path '.git/config'`; `git fast-import` -> `fatal: invalid path '.git/config'`; `transfer.fsckObjects` also rejects `.git` components on receipt |

Why a `.git/config` or hooks change cannot ride a bundle: a bundle carries refs plus a packfile of commits, trees and blobs. Config, hooks, `info/`, alternates and the index are not objects, so they are never transferred; the only route into `.git` is a tree path component named `.git` (and case/NTFS variants), which git refuses to create and fsck rejects. `.gitattributes`/`.gitmodules` are legitimate paths, dangerous only when a receiver checks out with filters or recurses submodules; the control plane never checks out (bare scratch repo, `diff-tree` only) and flags them anyway. Residual risk: any later step that checks out accepted commits must use hooks off, `core.symlinks=false`, `submodule.recurse=false`, no configured `filter.*`.

Report-file collection (`collect.py`: root opened `O_DIRECTORY|O_NOFOLLOW`, each component by `openat` with `O_DIRECTORY|O_NOFOLLOW`, final `O_NOFOLLOW|O_NONBLOCK`, `fstat` must be a regular file, size cap 1 MB, `..`/absolute/empty components refused, output created with `O_EXCL`):
```
reports/qe.md          COLLECTED 3B
reports/link.md        REFUSED Too many levels of symbolic links
reports/dirlink/x      REFUSED Not a directory          (symlinked dir)
reports/real/etc/hosts REFUSED Not a directory          (nested symlinked dir)
reports/pipe.md        REFUSED not regular              (FIFO; O_NONBLOCK keeps the open from hanging)
reports/huge.md        REFUSED size 3000000
../../etc/passwd       REFUSED path
reports/missing.md     REFUSED No such file or directory
```
Collect only after the container is verified dead (`fstat` on the opened fd closes the TOCTOU for type/size, not for a worker still writing). No auto-merge or push exists in this flow: the output is a quarantined ref plus a report for a human gate.

## E3 Credential delivery via stdin bootstrap - FEASIBLE WITH CAVEATS

Bootstrap (`bootstrap.py`, run as `python3 -I /opt/bootstrap.py <child argv>`): reads JSON `{name: value}` from stdin (bounded), closes fd 0, validates names (`^[A-Z][A-Z0-9_]{0,63}$`; denies PATH, HOME, LD_*, DYLD_*, PYTHON*, GIT_*, DOCKER_*, *_PROXY, SSH_AUTH_SOCK, SSL_CERT_*, NODE_OPTIONS, IFS, BASH_ENV, ... and values containing NUL), builds env = fixed allowlist (PATH, HOME, LANG, TMPDIR) + grants, then `execvpe`s the child. Invocation: `printf '{"WF_SYNTH_SECRET":"..."}' | docker run -i --name ... --read-only --user 501:20 --cap-drop ALL --security-opt no-new-privileges --network none ... python3 -I /opt/bootstrap.py python3 /opt/child.py 40` (no `-t`, no `-e`, no `--env-file`).

Observed while the container ran:
```
docker inspect | grep <full secret> -> 0 hits ; grep 1f3a9c2e -> 0
Env=[PATH=...,LANG=C.UTF-8,GPG_KEY=<public python key id>,PYTHON_VERSION=3.13.18,PYTHON_SHA256=...]   # image defaults only
Args=["-I","/opt/bootstrap.py","python3","/opt/child.py","40"]  OpenStdin=true StdinOnce=true
docker top: PID 91242  python3 /opt/child.py 40
docker diff: C /home, A /home/w, C /opt, A /opt/bootstrap.py, A /opt/child.py      # mount points only; no secret file
grep -rl <full secret> /usr /opt /home /tmp /etc /var inside the container -> none
docker logs: 0 occurrences; after exit: exited, exit=0, inspect: 0 occurrences
child: WF_SYNTH_SECRET present=True; env names = [HOME, LANG, PATH, TMPDIR, WF_SYNTH_SECRET]
/proc/1/cmdline = "python3 /opt/child.py 40" (no secret)
```
Refusals (exit 78; stderr names the grant, never a value): `{"PATH":..}`, `{"LD_PRELOAD":..}`, `{"HTTP_PROXY":..}`, `{"DOCKER_HOST":..}` -> `refused (reserved-name) grant=<NAME>`; `{"lower":"x"}` -> `bad-name`; `not json` -> `malformed-grants` (payload not echoed).

Caveats and limits (belong in the ADR; they map to AC-3.7/3.8):
1. The child's env is readable by the same uid: `/proc/1/environ` of the exec'd child contains the secret (`pid1 environ has secret: True`). Inherent to env delivery; protected only against other uids/containers and against `inspect`, `logs`, `ps` and argv. A worker, or a prompt-injected agent, can print its own env; scrub logs of granted values and treat env credentials as exposed to whatever the worker runs.
2. The bootstrap `exec`s, so PID 1 *is* the child: no init, no zombie reaping, and signals without handlers are ignored by the kernel for PID 1. Consider `--init` before the bootstrap if the child spawns processes.
3. If the writer never closes the stdin pipe the bootstrap blocks (E8 A3): give it a deadline. (Also a nit in the prototype: `read(1 << 20 + 1)` parses as `1 << 21`.)
4. The secret transits the `docker` CLI process and the daemon's attach stream; same-uid host processes and Docker admins can see it (AC-3.8). It never touches disk on Linux; on Docker Desktop the attach stream was not observed to persist.
5. Image `Config.Env` carries the image's own defaults (GPG_KEY, PYTHON_*); harmless, but the backend should compare `Config.Env` to the image's declared env and refuse extras.

tmpfs-file alternative (`--tmpfs /run/secrets:rw,mode=0700,uid=501,gid=20,noexec,nosuid,size=64k`, read then unlink): the mount shows in `/proc/mounts` as `tmpfs ... mode=700,uid=501,gid=20` and `docker diff` shows only `A /run/secrets`. **There is no clean way to put the file there.** `docker cp` failed on a read-only rootfs (`container rootfs is marked read-only`) and is not expected to write into tmpfs mounts; the only other writer is code inside the container reading stdin, i.e. the same bootstrap plus an extra copy. So tmpfs adds a file (readable by the uid, visible via `/proc/<pid>/root`, alive until unlink) with no benefit over stdin-to-env, except for secrets that must be a *file*. Swap and persistence: tmpfs pages and process memory can be swapped (the Docker Desktop VM has a 1 GB swap file; `/proc/swaps` showed `/var/lib/swap` with ~324 MB used during the test). Mitigate with `--memory X --memory-swap X` (accepted by the daemon, E5), encrypted/disabled swap on Linux hosts, and `--ulimit core=0`.

Harness auth compatibility (analysis, UNVERIFIED: no web access in this run, and nothing was run against the API):
- From my knowledge of the Claude Code CLI docs: `ANTHROPIC_API_KEY` (sent as `X-Api-Key`), `ANTHROPIC_AUTH_TOKEN` (bearer), `CLAUDE_CODE_OAUTH_TOKEN` (long-lived token from `claude setup-token` for subscription auth), provider modes via `CLAUDE_CODE_USE_BEDROCK`/`CLAUDE_CODE_USE_VERTEX` plus the provider's own credential env, and an `apiKeyHelper` setting (runs a command; must not be permitted in an unattended worker). Env delivery is therefore compatible with the bootstrap, provided those names are in the caller's explicit grant list and not in the denylist. `ANTHROPIC_BASE_URL` redirects traffic and should be treated like `HTTP_PROXY` (caller-set only).
- The CLI writes state under `$HOME/.claude` and `~/.claude.json`; a run-owned, empty, uid-owned HOME (tmpfs or per-run dir) is required with a read-only rootfs, and `CLAUDE_CONFIG_DIR` can relocate it. To be verified by the WF-009/adapter spike: headless mode must not prompt for onboarding, and OAuth refresh state written to HOME must be wiped with the run.
- A cloud-connected harness needs egress to its API, so `none` and `run-local` cannot host it; AC-4.8 should say such a harness needs `allowlist` (deferred) or `unrestricted`, and the strong network guarantees apply to offline/tool workloads.

## E4 Network: `none` FEASIBLE; `run-local` FEASIBLE WITH CAVEATS

`--network none` (python probe, 3 s timeouts):
```
1.1.1.1:443                 FAIL(OSError:101)  ENETUNREACH
example.com:443             FAIL(gaierror:-3)  no resolver
host.docker.internal:18082  FAIL(gaierror:-3)
10.0.0.1:18082              FAIL(OSError:101)
172.17.0.3:8000 (another container on the default bridge)  FAIL(OSError:101)
interfaces: lo + unconfigured tunnel devices only
```
Positive control (default bridge, same image, host python listener on 0.0.0.0:18082): `host.docker.internal:18082 CONNECTED`, `1.1.1.1:443 CONNECTED`, so the failures above come from `none`, not from the probe.

`run-local`: `docker network create --internal --label wf008-feas=1 wf008-feas-r1` (`internal=true driver=bridge subnet=172.25.0.0/16`), a second run `wf008-feas-r2` (`172.26.0.0/16`), each with a `python3 -m http.server` service aliased `svc`. Worker on r1:
```
svc:8000                 CONNECTED   (resolves to 172.25.0.2 = r1's service, not r2's)
172.25.0.2:8000          CONNECTED
172.26.0.2:8000 (r2 svc) FAIL(OSError:101)
wf008-feas-svc2:8000     FAIL(gaierror)   (embedded DNS scopes names to the network)
1.1.1.1:443              FAIL(OSError:101)
example.com:443          FAIL(gaierror:-3)   (resolver does not forward upstream)
host.docker.internal     FAIL(gaierror:-3)
172.17.0.3:8000 (default-bridge svc) FAIL(OSError:101)
```
From the default bridge: `172.17.0.3:8000 CONNECTED` (control) but `172.25.0.2:8000 FAIL(TimeoutError)`: the internal network is not reachable from outside. Publishing: `docker run -p 18090:8000 --network <internal>` started, `docker port` returned nothing and `curl 127.0.0.1:18090` failed (rc 7), so no host port is published; the backend must still assert empty `HostConfig.PortBindings` rather than rely on this.

Caveats and Docker Desktop vs Linux:
- A run-local worker reaches *any* container on the same network and the embedded DNS (127.0.0.11): the worker must be the only non-service member (check via `docker network inspect` + labels).
- `--internal` is only as strong as the container's lack of `NET_ADMIN`: pair with `--cap-drop ALL`.
- Host cannot reach internal-only services (no published ports): health-check via `docker exec` or a probe container on the same network.
- `host.docker.internal` is a Docker Desktop feature (Linux: `--add-host=host.docker.internal:host-gateway`); on Linux's default bridge host listeners are reachable at the gateway (e.g. 172.17.0.1) without that name. "unreachable" must therefore be asserted by test on the Linux runner, not assumed from this Mac. iptables/nftables, `DOCKER-USER` chain and firewalld policy differ by distro; Docker Desktop implements it inside the VM. IPv6 was not exercised.
- Network names are daemon-global: derive `wf008-<run-id>` deterministically, label them, never reuse (AC-2.7).
- `allowlist` stays refused (AC-4.4); `--internal` plus a filtering proxy sidecar would be the follow-up design (not tested).

## E5 Minimum security profile - FEASIBLE

Run: `docker run --rm --user 501:20 --cap-drop ALL --security-opt no-new-privileges --pids-limit 64 --memory 256m --memory-swap 256m --cpus 1 --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m --tmpfs /home/w:rw,uid=501,gid=20,mode=0700,size=16m -e HOME=/home/w --network none -v <ws>:/workspace:rw -w /workspace python@sha256:168d...82a7 python3 /inside.py`. From inside:
```
id: 501 20 euid 501
CapInh/CapPrm/CapEff/CapBnd/CapAmb = 0000000000000000   NoNewPrivs: 1   Seccomp: 2
write /etc, /usr, /opt, /wf-test, /var/tmp, /proc/sys/kernel/hostname -> denied (Read-only file system); /root -> denied (Permission denied)
write /workspace, /tmp, /home/w -> WRITABLE (the only three)
docker.sock: absent ; mounts with sock: none ; DOCKER_* env: none
setuid binaries present: chfn chsh gpasswd mount newgrp passwd ...
  su -c id root -> Authentication failure ; mount -t tmpfs tmpfs /mnt -> "must be superuser" (rc 32)
fork bomb (2 s loop): 63 children forked, then "Resource temporarily unavailable"   (pids-limit 64)
```
Setuid escalation was attempted (`su`, `mount`) and failed; with no capabilities and `NoNewPrivs:1` a setuid-root exec cannot gain privilege. (Not run: a deliberately vulnerable setuid binary; none ships in the image.) `docker inspect` of the same profile: `User=501:20 Privileged=false CapDrop=[ALL] CapAdd=null SecurityOpt=[no-new-privileges] PidsLimit=64 Memory=268435456 MemorySwap=268435456 NanoCpus=1000000000 ReadonlyRootfs=true NetworkMode=none Binds=null Devices=[] IpcMode=private Mounts=0`. The backend should assert exactly these fields from `docker inspect` after create and before start (AC-5.6) and fail closed on any extra bind, device, cap or port.

Image digest: `docker pull python:3.13-slim`, then `docker image inspect --format '{{index .RepoDigests 0}}'` gives `python@sha256:168d3a5d...82a7`; run by that digest ref and at run time compare `docker inspect -f '{{.Image}}' <container>` with `docker image inspect <ref>`: both `sha256:168d...82a7` here. **Docker Desktop with the containerd image store reports image ID == manifest digest; the classic overlay2 graph-driver store reports `Id` = config digest, different from the RepoDigest**. A Linux runner check must therefore compare `RepoDigests` membership (and per-platform manifest digest for multi-arch indexes), not `Id == digest`. SQLite in the image is 3.46.1: the WF-007 store (needs >= 3.51.3) stays on the host.

Daemon trust (`daemon_trust.py`, using `docker context inspect` + environment):
```
clean                               -> ACCEPT: context desktop-linux endpoint unix://$HOME/.docker/run/docker.sock
DOCKER_HOST=tcp://203.0.113.9:2375  -> REFUSE: env DOCKER_HOST set; endpoint not a local unix socket
DOCKER_HOST=unix:///tmp/evil.sock   -> REFUSE: env DOCKER_HOST set; endpoint not on allowlist
DOCKER_CONTEXT=default              -> REFUSE: env DOCKER_CONTEXT set
```
Rule prototyped: refuse if any of `DOCKER_HOST/CONTEXT/TLS_VERIFY/CERT_PATH/CONFIG` is set in the caller env (the backend passes its own explicit context instead); the effective context endpoint must be `unix://` on an allowlist (`/var/run/docker.sock`, `$HOME/.docker/run/docker.sock`); socket owned by root or the current uid; no `SkipTLSVerify`; then verify the server (`docker info`: OS, `SecurityOptions` includes seccomp, rootless flag). A unix socket path does not prove the daemon behind it is local (SSH-forwarded or `socat`-bridged sockets look identical), which is why AC-3.8 names Docker administrators as trusted. `ssh://` and `tcp://` contexts are refused by construction.

## E6 Cancellation - container FEASIBLE; host FEASIBLE WITH CAVEATS

Container: `python3 /w.py` as PID 1 spawns a child, a `setsid()`-ing child and a double-forked `setsid()` detached grandchild (reparented to PID 1). `docker top` showed 4 processes; `docker kill <name>` returned in 0.13 s; then `State.Status=exited exit=137 OOMKilled=false`, `docker top` -> `container ... is not running`, `docker ps -a` -> `Exited (137)`. The PID namespace dies with its init, so no process in it survives regardless of setsid/double-fork (verified through the daemon's view; I did not enter the VM's host PID namespace). Sequence for AC-7.1: record intent, `docker kill`, poll `docker inspect` until `State.Running=false`, `docker rm -f -v` of the *recorded id* only, verify gone. A client-side timeout that kills the `docker run` CLI does **not** stop the container (E8 A3): cancel by container id, never by signalling the CLI.

Host analogue (`host.py`: `Popen(start_new_session=True)` worker with a same-group child, a child calling `os.setsid()`, and a double-forked setsid grandchild; marker `WF_RUN_ID=...` in the env):
```
before kill, by env marker (pid pgid): worker 70643/70643, child 70644/70643, setsid child 70645/70645, grandchild 70647/70646
os.killpg(70643, SIGKILL) -> survivors in process group 70643: []   (group is clean)
survivors by env marker: [70645, 70647]  <- ESCAPED the group kill (own pgid/session)
after marker sweep (kill by pid): []
```
Detection options: (1) env-marker scan (`ps eww -ax` on macOS, same uid; `/proc/*/environ` on Linux), which misses processes that scrub their env; (2) Linux: run the host worker in a dedicated cgroup (systemd scope / cgroup v2 `cgroup.kill`), the strong option; macOS has no cgroup equivalent; (3) Linux `PR_SET_CHILD_SUBREAPER` makes orphans re-parent to the controller so they can be enumerated; (4) walk the ppid tree *before* the kill (orphans reparent to 1); (5) record start-time+pid pairs (AC-7.3) so only run-owned processes are killed. A worker that scrubs env, setsids and double-forks can still evade on macOS, so AC-7.2 should say the host backend verifies what it can see and reports an "unverified remainder"; only the container backend can claim verified termination.

## E7 WF-005 launch path (analysis only)

Read `adapters/runtime/wellforge_harness/interface.py` and `fake/adapter.py`. `RuntimeAdapter.start(StartRequest) -> Execution` is the only launch entry; the request carries `prompt, cwd, agent|command, permissions, isolation ("none"|"worktree"|"sandbox"), timeout_s, metadata`, and the docstring says the adapter "launches the harness and returns once session creation is observed". Therefore:
- An adapter, through its supported `start()`/`resume()` path, owns argv, environment, cwd and (implicitly) network. Nothing in the interface lets a caller supply an environment or a backend, and `metadata` is an adapter-specific, unaudited knob bag. A real adapter could launch on the host with the controller's inherited environment: it **can bypass a backend by construction**. The fake adapter spawns nothing (scenario replay on a virtual clock); the only `subprocess` user in the package is `conformance/prompt_suite.py`, by documented convention. `isolation` is a declared capability, not an enforcement hook: the fake only echoes it in `session_started` ("the full fake can only run none").
- `cwd` is a plain path string, and `resume()` reuses the session's recorded cwd, so a resumed session could escape a per-run private workspace unless the backend rebinds it.
- Minimal abstraction, without changing the seven observable operations: split "what to launch" from "how". The adapter exposes a pure `plan_launch(request) -> LaunchSpec {argv, required_env_names, workdir (relative to the workspace), stdin_protocol, expected_artifacts}` and consumes a started process via `attach(handles)` (stdin/stdout streams) for parsing, events, usage and result. An `ExecutionBackend` (host|container) does the actual start with the allowlisted env + grants, the network policy, the private workspace and cancellation, and hands the adapter pipes plus a `terminate()` handle. `start()` becomes `backend.launch(adapter.plan_launch(req))` followed by observed session creation; `cancel()` routes to `backend.terminate(id)` with verification. Required env *names* (not values) go in the declaration so grants can be checked before launch (AC-3.1/3.2). A conformance test can forbid `subprocess` and `os.environ` in adapter modules (generalising the existing convention). No contract change was made or proposed in this task.

## E8 Unattended execution (no TTY, no GUI, no interactive auth)

### (a) No TTY - FEASIBLE
Every command ran under a hard timeout (`perl -e 'use POSIX; POSIX::setsid(); alarm N; exec @ARGV'`; stdin from a pipe or `/dev/null`; `docker run` without `-t`):
| Case | Result |
|---|---|
| A1 E3 bootstrap, new session, payload on stdin pipe, `docker run -i` | exit 0 in 0.3 s; child saw the secret; nothing waited |
| A2 same, stdin `/dev/null` | exit 78 in 0.2 s, `refused (malformed-grants)` |
| A3 stdin held open, never closed | **blocks**: the bootstrap waits for EOF. The `alarm` (SIGALRM) did not end it (the `docker run` CLI proxies signals to PID 1, which ignores handler-less signals) and a Python `Popen.kill()` of the CLI at 6 s left `wf008-feas-hang Up 5 seconds`; only `docker kill <name>` ended it |
| A4 `docker run` without `-i`/`-t` | exit 0; `isatty [False, False, False]` in the container |
| A5 host-backend process in a fresh session, stdin `/dev/null` | `isatty [False,False,False]`; opening `/dev/tty` -> `OSError 6 Device not configured` (immediate, no prompt) |
| A6 `ps -o tty` of such a process | `??`; `exec 3</dev/tty` -> `Device not configured` |
Findings: (1) the bootstrap needs its own read deadline and size bound, and the backend writes the payload and closes the pipe itself; (2) hard timeouts must be enforced with `docker kill <id>` / `docker rm -f -v <id>`, never by signalling the CLI; (3) use `--sig-proxy=false` or `docker create` + `docker start -ai` so stray signals to the client do not reach PID 1; (4) never allocate a TTY. Nothing needed a TTY or waited for input except the self-inflicted A3, which is fixable.

### (b) Non-interactive credential resolver prototype - FEASIBLE for env and fd; keychain NOT RUN against a real locked keychain
`resolver.py`: grants are `{NAME: "<type>:<ref>"}` with exactly one explicit source per grant. Sources: `env:<VAR>` (from the *caller-supplied mapping*, never `os.environ`), `fd:<N>` (JSON `{name: value}` read with `select` under a deadline; refuses a TTY; bounded), `keychain:<service>[@<keychain file>]` (account = grant name; absolute `/usr/bin/security`, `stdin=DEVNULL`, `start_new_session=True`, hard timeout, stderr dropped). Any failure aborts the whole resolution (no partial env). Test matrix output (stdin `/dev/null`, 60 s alarm, `python3 -I`):
```
env ok                              -> OK
env missing                         -> E_SOURCE_MISSING: grant=WF_SYNTH_SECRET source=env:WF_SRC (variable not set in the caller environment)
env missing while os.environ holds the value under another name -> E_SOURCE_MISSING   [no fallback, no host-env inheritance]
env empty                           -> E_SOURCE_EMPTY
fd ok                               -> OK
fd name absent / descriptor not open / /dev/null payload -> E_SOURCE_MISSING (distinct details)
fd writer never closes              -> E_SOURCE_TIMEOUT after 1.01 s
fd malformed                        -> E_SOURCE_MALFORMED
keychain, mock `security`: ok / exit 44 / exit 36 / hang / binary missing
                                    -> OK / E_KEYCHAIN_NOT_FOUND / E_KEYCHAIN_LOCKED / E_KEYCHAIN_TIMEOUT after 1.51 s / E_KEYCHAIN_UNAVAILABLE
real /usr/bin/security, NONEXISTENT keychain file -> E_KEYCHAIN_NOT_FOUND (exit 44) in 0.03 s, no dialog
unknown source type                 -> E_SOURCE_UNKNOWN
two grants, second fails            -> E_SOURCE_MISSING: grant=B ... (whole resolution aborted)
```
Occurrences of any secret string in the complete output (including a mock stderr marker `SYNTH-STDERR-LEAK-CHECK`): **0**. Every error names the grant and the source, never a value; there is no fallback to another source and the child env comes only from the bootstrap allowlist plus resolved grants.

Keychain: I deliberately did **not** run the requested "temporary keychain, lock it, query" step. Reasons: (1) `security find-generic-password` against a *locked* keychain in a logged-in GUI session raises the system unlock dialog on the user's screen, which is exactly the failure under test, and killing `security` on timeout does not guarantee the dialog is dismissed; (2) `security create-keychain` historically adds the new keychain to the user's search list, a persistent change in the user's preferences outside the sandbox. Instead: the resolver's mapping of exit codes and timeout was tested with mock `security` executables (this proves the resolver, **not** macOS), plus one real-binary call on a nonexistent keychain file. Finding: a missing keychain *file* returns exit 44, the same as a missing *item*, so the two cannot be told apart by code (pre-check the file, or accept one `E_KEYCHAIN_NOT_FOUND`). The only known non-interactive route for a locked keychain is Security.framework with `SecKeychainSetUserInteractionAllowed(false)` (expected `errSecInteractionNotAllowed`, -25308), unverified here. **Recommendation:** WF-008 v1 supports `env` and `fd` sources only; a keychain is resolved by the interactive operator *before* launch, never on the unattended path.

### (c) What cannot be tested here
- A macOS session with no GUI at all (no console user, launchd daemon, SSH-only, after reboot before login): the whole run was in a logged-in GUI session, so keychain behaviour, Docker Desktop availability and WindowServer-less behaviour are untested. Docker Desktop is a per-user GUI app: with nobody logged in its VM and socket may not exist, so the backend must fail with an explicit "Docker daemon unreachable" within a timeout, never wait.
- launchd/service context (different env, no Aqua session, no keychain access), host restart/sleep/wake effects on containers, leases and orphaned process groups, and unattended Docker Desktop updates or first-run helper/EULA dialogs.
- Linux CI runners (GitHub-hosted ubuntu) are headless by nature: no GUI, no keychain, no TTY unless allocated. Running these same scripts there covers the no-GUI case for everything except macOS-specific behaviour (keychain, Docker Desktop), so the container-backend acceptance tests should run in Linux CI and be marked "needs Docker" locally; macOS unattended use should be documented best-effort (user logged in, Docker Desktop running).

### (d) Docker non-interactive authorization
- Observed on Docker Desktop 4.49.0: with the app already running and the user logged in, `docker` (client 28.5.1) ran every command here with no TTY, no `-t`, stdin `/dev/null`, inside a new session, with no dialog, token or sign-in prompt; the context is a user-owned unix socket (no TLS/auth). Pulls of public images by digest needed no credentials.
- Not tested: Docker Desktop cold start (privileged-helper, license or org-enforced sign-in prompts); registry login via a credential helper (`osxkeychain` would carry the same GUI-prompt risk; I did not read `~/.docker/config.json`); private-registry pulls. Linux dockerd: authorization is file permission on `/var/run/docker.sock` (root or `docker` group), fully non-interactive; `sudo docker` with a password prompt is not acceptable (fail with an explicit permission error). Rootless Docker (`$XDG_RUNTIME_DIR/docker.sock`, needs the user's systemd session/lingering) untested.
- Required backend behaviour: probe with `docker version` under a short timeout with `stdin=DEVNULL`; any hang, auth/permission error or unexpected context fails explicitly naming the check (AC-5.4), never `sudo`, never a silent fallback to the `host` backend (AC-1.2).

---

## Verdict summary

| # | Experiment | Verdict |
|---|---|---|
| E1 | Private git checkout from an explicit sha; container mount | FEASIBLE |
| E2 | Bundle handoff, quarantine, validation, O_NOFOLLOW collection | FEASIBLE |
| E3 | Stdin-bootstrap credential delivery | FEASIBLE WITH CAVEATS (env readable by same uid; no clean tmpfs path; stdin deadline needed) |
| E4 | `none` network | FEASIBLE |
| E4 | `run-local` (`--internal`) | FEASIBLE WITH CAVEATS (re-prove on Linux; DNS/host-gateway differences; cap-drop required) |
| E5 | Minimum security profile, digest pin, daemon-trust check | FEASIBLE (image ID vs digest differs between image stores) |
| E6 | Cancellation, container | FEASIBLE |
| E6 | Cancellation, host | FEASIBLE WITH CAVEATS (setsid escapes the group kill; no cgroup on macOS) |
| E7 | Adapter launch path | Analysis: adapters own launch today; LaunchSpec + ExecutionBackend split proposed, no contract change |
| E8a | No TTY | FEASIBLE (self-inflicted stdin hang found, fixable) |
| E8b | Non-interactive resolver | FEASIBLE for env/fd; keychain NOT TESTED on a real locked keychain (GUI-prompt and search-list risk) |
| E8c/d | No-GUI session, launchd, restart, Docker authorization | Partly untestable here; Linux CI covers headless |

## Recommendations
1. Build the private workspace with `git init` + `fetch <sha>` (recipe A) under protected config and `core.hooksPath` pointing at an empty dir; refuse dirty sources by default, offer a controller-made snapshot commit as an explicit option.
2. Hand work back only as a bundle verified in a separate bare scratch repo (hooks off, fsck on, quarantine namespace, caps, symlink/gitlink/path checks); delete the quarantine ref on rejection; never check out or run porcelain in the worker's repo; collect report files only via `openat` + `O_NOFOLLOW` after the container is verified dead.
3. Deliver credentials by stdin bootstrap with a deadline and size bound; deny-list reserved names; document that env credentials are readable by the worker uid. Skip a tmpfs-file path unless a harness needs a credential *file*.
4. The backend builds argv lists (no shell strings), asserts the full `docker inspect` profile before start, verifies the image by `RepoDigests` (per platform), refuses env-selected daemons, and always removes by recorded id with `-v`.
5. Cancel by `docker kill <id>`, never by signalling the CLI; use `--sig-proxy=false` or `create` + `start -ai`; consider `--init`.
6. Host backend: process group + env-marker scan + report an "unverified remainder"; on Linux prefer a cgroup scope. Only the container backend claims verified termination.
7. Enforce `none` and `run-local`; run the E4/E5/E6 checks as a CI job on a Linux runner before accepting the ADR, since Docker Desktop is not representative for ownership, host-gateway reachability and image IDs.
8. Unattended: env/fd credential sources only (no keychain, no `apiKeyHelper`), every external call under a hard timeout with `stdin=DEVNULL`, explicit error codes naming source and grant, no fallback to another source or the host env; document that macOS unattended runs need a logged-in user with Docker Desktop running.
9. WF-005: introduce `LaunchSpec` + `ExecutionBackend` (E7) before WF-009 consumes adapters, otherwise isolation can be bypassed by an adapter's own launch; add a conformance check that adapter modules never read `os.environ` or spawn processes.

## Clean-up record
All containers carried label `wf008-feas=1` and were removed with `-v`; networks `wf008-feas-r1`/`-r2` removed; the host python listener (port 18082) and the `nc` listener were killed. Checked before cleanup of the temp dir: 0 containers and 0 networks with the label, volume count unchanged at 21 (same as before the run). `/tmp/wf008-feas/` and the images pulled for this run (`alpine/git`, `alpine:3.20`, and `python:3.13-slim` if it was not present before) were removed at the end.

---

## E9 Linux dockerd parity (docker:dind, overlay2)

Goal: re-run the security-relevant checks (E4, E5, E6, digest verification, anonymous volumes, bind-mount ownership)
against a classic Linux dockerd, as on a GitHub Actions ubuntu runner, with no external side effect. Synthetic data
only; no credentials, no registry login, no push. Anonymous image pulls (`docker:dind`, `docker:cli`, `alpine:3.20`)
were the only external traffic.

### Provenance

| Item | Value |
|---|---|
| Daemon image | `docker:dind` pinned `docker@sha256:788c403e819858c41171119a6fa32ac79431d3ea5b50596a9712a5a7db5a1679` (pulled, then referenced by digest) |
| CLI image | `docker:cli` `docker@sha256:4e60c31615e83523afbb59773b25d055c0da9edcd5f80a4c6a6eebad49de1a25` |
| dockerd | 29.10.1 (`commit=54cd494`), runc 1.5.3, `containerd-snapshotter=false` |
| Storage driver | `overlay2` (backing extfs, d_type true, native overlay diff); classic image store |
| Cgroup | v2, driver `cgroupfs` |
| Kernel | 6.10.14-linuxkit aarch64 (the Docker Desktop VM kernel: dind shares it; see caveat) |
| Guest image | `alpine:3.20` `alpine@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc`, image Id `sha256:ab3fe4de...b35c4` (classic store) |

Caveat on representativeness: this proves the **daemon and storage-driver behaviour** (overlay2, classic store, its
own bridge/iptables, `/var/lib/docker` on a native extfs volume, ownership without virtiofs `fakeowner`). The kernel is
still LinuxKit, not an Ubuntu runner kernel, and the dind daemon is itself nested in a container. Kernel-specific
behaviour (AppArmor, which is absent here; cgroup `cgroup.kill`) remains for the CI job.

Setup (throwaway; `--privileged` is acceptable only because the dind container is the experiment's sandbox):
```
docker network create --label wf008-feas=1 wf008-feas-ctl
docker run -d --name wf008-feas-dind --label wf008-feas=1 --privileged --network wf008-feas-ctl --network-alias dind \
  -e DOCKER_TLS_CERTDIR= -v wf008-feas-dind-data:/var/lib/docker docker@sha256:788c...a1679 --storage-driver=overlay2
# every probe: docker run --rm --network wf008-feas-ctl -e DOCKER_HOST=tcp://dind:2375 docker@sha256:4e60...1a25 <args>
docker info --format 'ver={{.ServerVersion}} driver={{.Driver}} cgroup={{.CgroupVersion}} kernel={{.KernelVersion}}'
  -> 29.10.1 / overlay2 / 2 / 6.10.14-linuxkit      (docker info: no "driver-type: io.containerd.snapshotter.v1")
```
**This is exactly the kind of remote daemon the real runner must refuse**: an unauthenticated `tcp://...:2375` endpoint
selected by `DOCKER_HOST` is root on the daemon host. The E5 daemon-trust rule (refuse `DOCKER_HOST`, non-unix endpoints,
non-allowlisted sockets) must reject this setup, and the dind daemon logged the same deprecation warning. It is used
here only because a nested daemon is the only way to get overlay2 on this Mac.

### E9-4 Network (re-run of E4) - FEASIBLE, NEW CAVEAT (host-gateway reachability)

Services: two `nc`-loop services aliased `svc` on `--internal` networks `wf008-feas-r1` (172.18.0.0/16) and `-r2`
(172.19.0.0/16), plus one on the default bridge (172.17.0.2). Probe = `nc -w3` under `timeout 4`, `--cap-drop ALL`.
(Alpine 3.20 has no `httpd` applet; `nc -l` loops were used.)

```
--network none:   1.1.1.1:443 FAIL(rc1)  example.com:443 FAIL(DNS hang, killed by timeout)  172.17.0.2:8000 FAIL
                  172.17.0.1:2375 FAIL   host.docker.internal FAIL   dind:2375 FAIL        interfaces: lo only
--internal r1:    svc:8000 -> "r1" (own run's service)   172.18.0.2:8000 -> "r1"
                  wf008-feas-svc2 (r2 service by name) FAIL(bad address)   172.19.0.2:8000 (r2 IP) FAIL
                  172.17.0.2:8000 (default-bridge svc) FAIL   1.1.1.1:443 FAIL   example.com:443 FAIL(DNS hang)
                  host.docker.internal FAIL   dind (control-network name) FAIL(bad address)
                  172.18.0.1:2375 (the network's own bridge gateway IP)  ->  CONNECTED   <== NEW
default bridge:   172.17.0.2:8000 "def" OK, 172.18.0.2:8000 FAIL, 1.1.1.1:443 OK, example.com:443 OK, 172.17.0.1:2375 OK
```
Published ports: `docker run -d --network wf008-feas-r1 -p 18090:8000 ...` started; `docker port` printed nothing,
`.NetworkSettings.Ports={"8000/tcp":null}`, and `127.0.0.1:18090` on the daemon host was refused. Same as Desktop:
the publish request is silently ineffective, so the backend must assert `HostConfig.PortBindings` is empty rather than
rely on it.

**New finding vs Docker Desktop.** A worker on an `--internal` network can reach services listening on the daemon
host at the network's **gateway IP** (172.18.0.1), not only its peers:
```
daemon host listeners: nc on 0.0.0.0:18095 and nc on 127.0.0.1:18096
worker on r1:  172.18.0.1:18095 -> "ALL" (reached)     172.18.0.1:18096 -> (empty; loopback-only is not reachable)
worker on r1:  GET http://172.18.0.1:2375/version -> {"Platform":...,"Version":"29.10.1",...}   (the dind API itself)
worker on --network none: the same gateway -> "Network unreachable"
```
`iptables -S DOCKER-USER` was empty and `-P FORWARD ACCEPT`: nothing stops `INPUT` to the bridge address. On a real
runner dockerd listens on a unix socket, so the daemon API is not exposed this way, but **any host service bound to
0.0.0.0 (or to the bridge address) is reachable from an `--internal` worker**; Docker Desktop hid this because the
host is behind the VM boundary. Consequences: (a) `--internal` alone does NOT satisfy "no host reachability"; (b) `none`
does; (c) the backend must either use `none` unless services are needed, or add a host firewall rule on the bridge
(`iptables -I INPUT -i br-<id> -j DROP` in a root helper) and the Linux CI job must assert it with a listener probe like
the above. Verdict: `none` FEASIBLE; `run-local` FEASIBLE WITH CAVEATS, with this caveat now a requirement.

### E9-5 Minimum security profile (re-run of E5) - FEASIBLE (identical to Desktop)

Run: `--user 501:20 --cap-drop ALL --security-opt no-new-privileges --pids-limit 64 --memory 256m --memory-swap 256m
--cpus 1 --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m --tmpfs /home/w:rw,uid=501,gid=20,mode=0700,size=16m
-e HOME=/home/w --network none -v /ws/a:/workspace:rw` (argv as a zsh array; unquoted strings are not word-split).
```
uid=501 gid=20     CapInh/Prm/Eff/Bnd/Amb = 0000000000000000   NoNewPrivs: 1   Seccomp: 2 (1 filter)
write /etc /usr /opt /var/tmp /proc/sys/kernel/hostname -> Read-only file system; /root -> Permission denied
WRITABLE: /workspace /tmp /home/w only          docker.sock: absent; 0 sock mounts; 0 DOCKER_* env
su -c id root -> "must be suid to work properly"; mount -t tmpfs -> "permission denied"
cgroup: pids.max=64  memory.max=268435456  memory.swap.max=0  cpu.max="100000 100000"
fork loop of 200 background sleeps -> "can't fork: Resource temporarily unavailable"
memory hog:  exit=137 OOMKilled=true
cpu, 2 busy loops, 3 s window: usage delta 3.02 s (one CPU), nr_throttled=40
/tmp: copy of busybox then exec -> Permission denied (noexec enforced); dd 100 MB into /tmp capped at 64 MB
docker inspect: User=501:20 Privileged=false CapDrop=[ALL] SecOpt=[no-new-privileges] Pids=64 Mem=Swap=268435456
                Nano=1000000000 RO=true Net=none Binds=<none, none given> Mounts=0
```
Note `memory.swap.max=0` for `--memory-swap == --memory`: the intended "no swap" is real on cgroup v2.

### E9-6 Cancellation (re-run of E6) - FEASIBLE

PID 1 shell spawning a child and `setsid` double-forked descendants; `docker top` showed 3 sleepers, dind-level `ps` 4:
```
docker kill <id>  -> 0.295 s ; State: exited, ExitCode=137, OOMKilled=false
processes left in the daemon's PID namespace after kill: 0       docker top <id> -> "is not running"
docker rm -v <id> -> container list empty
```
The PID namespace is destroyed with the container, so setsid escapes do not survive a container kill (unlike the host
backend, E6). Kill-by-id verified.

### E9-D Digest verification - classic store vs containerd store

On overlay2 (classic store) for `alpine:3.20`:
```
Id          = sha256:ab3fe4de...b35c4    (the image CONFIG digest)
RepoDigests = [alpine@sha256:d9e853e8...b6bc]   (the INDEX/manifest digest from the registry)
Id != RepoDigests digest.   docker run alpine@sha256:d9e8...   -> container .Image = sha256:ab3fe4de... , Config.Image = alpine@sha256:d9e8...
docker run alpine@sha256:ab3fe4de... (Id used as a digest ref) -> "manifest schema unsupported" (not a manifest)
docker commit / local build -> RepoDigests=[]  (never carries a registry digest)
docker tag alpine:3.20 other:1 -> same Id, same RepoDigests (a tag alias; identical content)
```
On Docker Desktop (containerd image store), `docker:dind` showed `Id == RepoDigests digest` (the index digest), which is
what E5 observed; the two stores differ. **Correct check for both**: (1) require the pinned `repo@sha256:<digest>`
to appear in `RepoDigests` of `docker image inspect <ref>` (per platform for index digests: pin the index digest, then
treat a match as proof of the registry content); (2) record the image `Id` that the digest resolves to; (3) after
create, require `docker inspect -f '{{.Image}}'` of the container to equal that recorded Id. Never compare `Id` to the
pinned digest (classic store) and never accept an image whose `RepoDigests` is empty (locally committed/loaded).

### E9-V Anonymous volumes and `rm -v` - FEASIBLE WITH CAVEAT (same on both stores/daemons)

`-v /anon` ×3 containers + one named volume `wf008-feas-named` (labelled):
```
docker rm (after kill)  WITHOUT -v   -> anonymous volume LEAKED (vols 4 -> 4)
docker rm -v                          -> anonymous volume removed (4 -> 3)
docker rm -fv (named + anonymous)     -> anonymous removed, NAMED volume survives (3 -> 2)
docker run --rm -v /anon              -> anonymous removed implicitly
anonymous volumes carry NO container label: `docker volume ls --filter label=wf008-feas=1` lists only the named one
```
So cleanup must always be `docker rm -fv <id>`, must remove named volumes explicitly by recorded name, and must never
look for orphans by label (anonymous volumes are unlabelled): record the volume names from `.Mounts` before removal.
The hardened profile has no `-v` volumes at all (only bind and tmpfs), so this applies to images that declare `VOLUME`
(e.g. databases) used as services.

### E9-B Bind-mount ownership semantics on a Linux daemon

Directories created in the daemon host (the dind container) `/ws/{a: 501:20, b: 0:0, c: 1000:1000}` mode 755, mounted
`:rw` into the 501:20 worker:
```
/ws/a (owner 501:20): shows 501 20, touch OK      file on host side: 501:20 mode 644
/ws/b (owner root)  : shows 0 0,     touch -> Permission denied
/ws/c (owner 1000)  : shows 1000 1000, touch -> Permission denied
```
Ownership is **numeric and verbatim** (no userns remap, no `fakeowner`): the worker uid/gid must equal the owner of the
workspace directory (or the directory must be group/world-writable, which would also expose it to other local users),
so the backend must create the workspace dir and `--user` from the same uid/gid (e.g. the invoking runner uid), and
files written by the worker are owned by that uid on the host (good: no root-owned files to clean up). Further:
`-v /nonexistent:/w` silently creates the source as **root:root** (observed `0 0`), whereas `--mount type=bind,...`
fails with `bind source path does not exist`: the backend must use `--mount` (or pre-create) and never `-v` for the
workspace. `:ro` is enforced even for root (`Read-only file system`), and a root worker with `--cap-drop ALL`
cannot read a 0700 directory owned by another uid (`Permission denied`; no `CAP_DAC_OVERRIDE`).
Docker Desktop difference: virtiofs `fakeowner` presents files as the caller's uid, which masked all three cases.

### E9 Verdicts and differences from Docker Desktop

| Check | Linux dockerd (overlay2) | Difference |
|---|---|---|
| E4 `none` | FEASIBLE; no route, no DNS, lo only | none |
| E4 `--internal` | FEASIBLE WITH CAVEATS; per-run isolation and no internet confirmed | **host/bridge-gateway services reachable** (not seen on Desktop); needs a firewall rule or `none`; names/DNS scoped per network as before |
| E4 publish | silently ineffective; assert `PortBindings` empty | same |
| E5 profile | FEASIBLE; caps/NNP/seccomp/ro/noexec/limits all enforced | none (cgroup v2 on both) |
| E6 kill | FEASIBLE; 0.3 s, descendants die | none |
| Digest | `Id` (config) != `RepoDigests` (manifest); check = RepoDigests + container `.Image` == recorded Id | **differs from containerd store**, where `Id == RepoDigest` |
| Anonymous volumes | leak without `-v`; unlabelled | none |
| Bind mounts | numeric ownership; `-v` creates root-owned source | **differs** (virtiofs masked ownership) |

Plan consequences: add the gateway-reachability assertion (and a firewall rule if `run-local` is kept) to the Linux CI
job; make the digest check store-agnostic as above; create workspace directories with the worker's uid/gid and mount via
`--mount`; always `rm -fv` and record volume names; the daemon-trust check must reject exactly the setup used here.

### E9 Clean-up record

Recorded ids: dind container `6c6f0eb66916`, control network `wf008-feas-ctl`, dind data volume `wf008-feas-dind-data`,
inside-daemon networks `wf008-feas-r1`/`-r2`, anonymous volume `fd6bb190...3655` and named `wf008-feas-named`, pulled
images `docker:dind`, `docker:cli` (neither existed before). Inside the daemon all containers (`rm -fv`), both networks,
volumes and `alpine:3.20` were removed; then on the host the dind container (`rm -fv`), `wf008-feas-dind-data`,
`wf008-feas-ctl` and both `docker:*` images. Verified after: 0 containers and 0 networks with label `wf008-feas`,
0 volumes named `wf008*`, volume count unchanged at 21, no `docker` images; the temp scripts in `/tmp` were deleted.
Other users' containers and networks on the shared Docker Desktop were not touched.

---

## E10 Pod network namespace for run-local - FEASIBLE (both platforms), with caveats

Hypothesis: a run-owned **sandbox** container (`--network none`, non-root, cap-drop ALL, read-only, `sleep infinity`) owns an
empty network namespace; the run's service container(s) and the worker join it with `--network container:<sandbox-id>`.
Result: **run-local access over 127.0.0.1 with no interface other than `lo`, no route, no DNS, no published ports, and no
path to the daemon host, the internet or another pod.** This closes the E9 gateway-reachability gap without a host
firewall rule, because there is no bridge, veth or gateway in the pod at all.

### Provenance

| Item | Value |
|---|---|
| Date / host | 2026-12-07, same Docker Desktop 4.49.0 (engine 28.5.1, linuxkit 6.10.14, containerd image store) and E9's dind setup |
| Linux daemon | `docker:dind` `docker@sha256:788c403e...a1679` (dockerd 29.10.1, overlay2, classic store, cgroup v2), privileged, plain tcp:2375 on a control network, throwaway only; CLI `docker@sha256:4e60c316...1a25` |
| Image for sandbox/service/worker | `alpine@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc` (busybox 1.36.1; `nc -l` loops as service, `nc -w3` as probe) |
| Hygiene | synthetic data only; every object labelled `wf008-feas=1`, names `wf008-feas-*`; anonymous pulls only; no registry login, no push; nothing committed |
| Scripts | `/tmp/wf008-e10/` (deleted afterwards). The probe `p()` = `echo | timeout 4 nc -w3 HOST PORT`; "FAIL" = rc != 0 or empty output *and* the matching positive control succeeded |
| Not covered | the Linux kernel is still LinuxKit (dind); AppArmor, a real Ubuntu runner kernel and rootless dockerd were not exercised |

Commands (argv as a list; zsh does not split strings):
```
SB=$(docker run -d --label wf008-feas=1 --name wf008-feas-sb1 --network none --user 65534:65534 --cap-drop ALL \
      --security-opt no-new-privileges --read-only --pids-limit 16 --memory 16m --memory-swap 16m $IMG sleep infinity)
docker run -d --label wf008-feas=1 --name wf008-feas-svc1 --network container:$SB $HARD $IMG sh -c 'while true; do echo SVC1|nc -l -p 8000; done'
docker run --rm --label wf008-feas=1 --network container:$SB $HARD $IMG <probe>
# HARD = --cap-drop ALL --security-opt no-new-privileges --read-only --user 65534:65534 --pids-limit 32 --memory 64m --memory-swap 64m
```
`docker inspect` of the pod members: sandbox `NetworkMode=none Networks=none`; service `NetworkMode=container:<sandbox full id> Networks=(none)
Ports={} PortBindings={}`. All three share one netns (`readlink /proc/<pid>/ns/net` equal: sandbox, service, worker), a second pod had a different inode.

### Controls (so the failures mean something)

Desktop, worker on the default bridge, host listener `nc` on 0.0.0.0:18095 in the VM's host netns (`--network host` container):
`172.17.0.1:18095 -> HOSTLISTEN`, `1.1.1.1:443` connected, `example.com:443` connected, other default-bridge svc reachable. A
Docker-published port (0.0.0.0:18083, the Mac side) was reachable via `host.docker.internal:18083 -> MACPUB` from the default bridge.
(A Python listener started directly on the Mac could not be created under the tool sandbox, so the Mac-side control is a Docker-published port.)

Linux (dind), non-pod workers (this reproduces E9):
```
internal network worker:  172.19.0.1:18095 -> HOSTLISTEN    172.19.0.1:2375 -> "HTTP/1.1 400 Bad Request" (the dind API answers)   1.1.1.1:443 FAIL
user-bridge worker:       172.18.0.2:8000 -> BRSVC   172.18.0.1:18095 -> HOSTLISTEN   172.18.0.1:2375 -> dind API
default-bridge worker:    172.17.0.1:18095 -> HOSTLISTEN   1.1.1.1:443, example.com:443 connected
```

### Check 1 - worker -> service on 127.0.0.1 (both platforms identical)
```
worker in pod1: 127.0.0.1:8000 -> SVC1      localhost:8000 -> SVC1
worker in pod2: 127.0.0.1:8000 -> SVC2      (same port, no clash: separate netns)
```

### Check 2 - everything else fails (both platforms identical; Desktop gateways 172.17/172.25/172.26.0.1, Linux 172.17/172.18/172.19.0.1)
```
1.1.1.1:443 FAIL(rc1)   example.com:443 FAIL(DNS: "punt!", killed by timeout)   host.docker.internal:18095 FAIL (name does not resolve)
172.17.0.1:18095 (default-bridge gw + host listener on 0.0.0.0) FAIL    <user-bridge gw>:18095 FAIL    <internal gw>:18095 FAIL
<user-bridge gw>:2375 FAIL (on Linux this is the dind API that the internal-network control reached)
<brsvc ip>:8000 FAIL    <default-bridge svc ip>:8000 FAIL    wf008-feas-svc1/svc2/sb1 by NAME FAIL    127.0.0.11:53 FAIL
Desktop extra: 192.168.65.254:18083 / 192.168.65.1:18083 / host.docker.internal:18083 (Docker-published Mac port) FAIL; 192.168.65.7:53 FAIL
/proc/net/route: header line only (no routes).   `ip route`, `ip -6 route`: empty.
interfaces: lo (+ the always-present unconfigured kernel tunnel devices tunl0 gre0 gretap0 erspan0 ip_vti0 ip6_vti0 sit0 ip6tnl0 ip6gre0, no addresses, as in E4)
/proc/net/if_inet6: ::1 on lo only;  /proc/net/ipv6_route: lo only
```
`/etc/resolv.conf` is still generated (Desktop `192.168.65.7`, Linux `8.8.8.8, 8.8.4.4`) but nothing is routable, so lookups hang until the client times out
(`example.com` probes took the full `timeout 4`). Not a leak, but DNS failure is a **timeout, not an immediate error**.
Escape attempts as uid 65534 with CapEff 0: `ip link add ... type dummy`, `ip route add default via 127.0.0.1`, `ip addr add ... dev lo`,
`ip link set lo down` -> all "Operation not permitted". Published ports: `-p`, `-P`, `--expose` are **refused by the daemon**
(below), `PortBindings={}`.

### Check 3 - pods cannot see each other
No pod has an address other than loopback, so there is nothing to route to: from pod2, `wf008-feas-svc1:8000` and `wf008-feas-sb1:8000`
(names) FAIL; the two pods hold different netns inodes; each pod's `127.0.0.1:8000` answers with its **own** service only (Check 1).
Shared fate to remember: the members of one pod **do** share loopback, abstract unix sockets and the port space, so a service on `:8000`
is reachable by every member including a compromised worker (intended), and two services in a pod cannot bind the same port.

### Check 4 - profile of the joined containers; sandbox lifecycle

Profile (service and worker, `--network container:`) = E5 profile, both platforms:
```
uid=65534 gid=65534   CapInh/Prm/Eff/Bnd/Amb = 0000000000000000   NoNewPrivs: 1   Seccomp: 2
touch /etc/x, /tmp/x -> Read-only file system      /var/run/docker.sock absent
inspect: User=65534:65534 Privileged=false CapDrop=[ALL] CapAdd=[] SecurityOpt=[no-new-privileges] ReadonlyRootfs=true Pids=32 Binds=[] PortBindings={}
```
Sandbox lifecycle (identical on Desktop and Linux):

| Action | Observed |
|---|---|
| `docker run --network container:<id>` / `docker start` of a created joiner while the sandbox is **stopped** | **refused**: `cannot join network namespace of a non running container: container <name> is exited` (fail-closed) |
| `docker stop`/`kill` sandbox while service + worker run | joiners **keep running**, keep the old netns (same inode), `127.0.0.1:8000` still works, still `lo` only. They are **not** killed and not re-networked |
| `docker start` the stopped sandbox | sandbox gets a **new** netns (new inode); the old joiners stay in the old one. A *fresh* worker joining the new netns **cannot** reach the old service (`127.0.0.1:8000` rc=1): silent split-brain, though still no external reach |
| `docker restart` the joiners after the sandbox restarted | they rejoin the sandbox's *current* netns and reconnect to each other |
| `docker rm -fv` the sandbox while joiners run | allowed; joiners keep running on the orphaned netns (lo only). `docker restart <svc>` then fails: `joining network namespace of container: No such container` and the service stays down |
| `docker run --network container:<name>` | works by name; inspect stores the **full id** in `HostConfig.NetworkMode` regardless |

So a dead/restarted sandbox never grants network; it can only strand running joiners on an orphaned loopback. The backend should treat
"sandbox not running" as run failure, never restart a sandbox, and must not use `--restart` on any pod member.

### Check 5 - cancellation and teardown order
Both platforms: `rm -fv` of a container takes ~0.05-0.1 s; whichever order, nothing is left behind as long as **every member is removed by recorded id**:
```
worker -> service -> sandbox (rm -fv each): 0 pod containers left, 0.1 s
sandbox FIRST (rm -fv), then service + worker: sandbox removal succeeds with joiners still running (no "in use" error);
   joiners stay Up until removed; after `rm -fv` of both: 0 left
kill sandbox only: service and worker survive (above)
```
Leftovers: none beyond containers (the pod has no network object, no volume, no veth). Cancel = record ids of sandbox/service(s)/worker,
`docker rm -fv` joiners first (workers, then services), sandbox last, then verify all ids gone; if the sandbox disappears first, the same
ids still need killing (a joiner is not cleaned up by its sandbox's death). This is **simpler than the `--internal` network design**
(no `docker network rm` that fails while endpoints exist, no network name collisions); the sandbox id is the only pod handle.

### Check 6 - flags and capabilities
`--cap-drop ALL`, `--user`, `--read-only`, `--security-opt no-new-privileges`, `--pids-limit`, memory/cpu limits are all accepted on
joiners (E5 profile reproduced exactly). Flags **refused** by the daemon with `--network container:` (good: this is enforcement, not just convention):
```
-p / -P       conflicting options: port publishing and the container type network mode
--expose      conflicting options: port exposing and the container type network mode
--hostname    conflicting options: hostname and the network mode        --dns   conflicting options: dns and the network mode
--add-host    conflicting options: custom host-to-IP mapping and the network mode
--ip          invalid endpoint settings: user specified IP address is supported on user defined networks only
--network-alias  network-scoped aliases are only supported for user-defined networks
--mac-address silently accepted (no effect; no interface exists)
```
Binding: a non-root, CapEff=0 service bound **`:8000` and also `:80`** and the worker connected to both. Reason: Docker sets
`net.ipv4.ip_unprivileged_port_start=0` in the namespace (observed `0` in sandbox and joiners; sandbox is created with a private netns,
and the joiners inherit it), so **no capability and no port >= 1024 restriction is needed** (NET_BIND_SERVICE not required). The service
listener appears in `/proc/net/tcp6` (busybox `nc` binds `[::]`); services must bind IPv4/6 any or loopback.

### Verdicts

| Platform | Verdict |
|---|---|
| Docker Desktop (Mac) | **FEASIBLE**: all six checks pass; no host, gateway, `host.docker.internal`, internet or cross-pod path |
| Linux dockerd (overlay2, via dind) | **FEASIBLE**: same results, and the E9 gateway/host-listener/dind-API reach is **absent** in the pod (it is present for `--internal` workers in the same daemon, control above). No iptables rule needed |

Recommendation: for `run-local`, replace the per-run `--internal` bridge with the pod (sandbox + `container:` joiners). Keep `--internal`
only if services must be reached by name/DNS across more than one container with distinct ports (the pod covers that with ports on `127.0.0.1`).
A service that needs the **internet or a host service** is out of scope (neither design offers it; `allowlist` stays refused).

### Caveats
- Everything is one shared netns: the worker can reach every port of every service in the pod and can see/bind the same loopback; a service
  that must be shielded from the worker cannot live in the pod. Services are configured with `127.0.0.1:<port>` instead of a name.
- Sandbox `--pids-limit` must leave room for `docker exec`: 4 worked on Desktop but `docker exec` into the sandbox failed on Linux
  (`procReady not received`); 16 worked on both. The sandbox itself needs no exec; the backend should not rely on it.
- `sleep infinity` as PID 1 ignores SIGTERM, so `docker stop` waits the whole timeout: use `rm -fv` / `kill`, or add `--init`.
- DNS failure is a timeout (resolv.conf is still populated); tests must set client timeouts. IPv6 is loopback only.
- `docker inspect` of a joiner shows no network of its own: network assertions (AC-5.6) must be done on the **sandbox** (`NetworkMode=none`, no
  `PortBindings`) plus "joiner `NetworkMode == container:<recorded sandbox id>`", and must reject a joiner whose target is not the recorded sandbox
  (an attacker-chosen `container:<other>` would join another netns, e.g. a bridge container).
- Rootless dockerd, userns-remap, gVisor/other runtimes, and Podman were not exercised; the Linux kernel was the LinuxKit one inside dind.
- dind with privileged + plain tcp is experiment scaffolding only (the same setup the daemon-trust rule must refuse).

### E10 Clean-up record
Recorded ids (host, Desktop): containers `wf008-feas-{sb1..sb6,svc1..svc5,wk1,wk3,late,pub,hl,brsvc,defsvc}`, networks `wf008-feas-b`, `wf008-feas-i`; (dind
daemon, inside) the same names plus `wf008-feas-b`/`-i`; control network `wf008-feas-ctl`, dind container `wf008-feas-dind`, volume `wf008-feas-dind-data`;
pulled images `alpine@sha256:d9e853e8...`, `docker:dind`, `docker:cli` (none existed before). Removed all with `rm -fv`/`network rm`/`volume rm`/`rmi`. Verified after: 0
containers and 0 networks with label `wf008-feas`, 0 `wf008*` volumes, volume count unchanged at 21, 0 docker/alpine images, `/tmp/wf008-e10/` deleted. Initial cleanup missed the
Desktop-side `hl`/`brsvc`/`defsvc` + two networks from the first script run; found by the post-check and removed. No other users' objects touched.

---

## E11 (part A) Volumes, helpers, run-local PostgreSQL, ownership, disk, non-interactive

Hypothesis: the workspace can be a **run-owned Docker named volume** filled by a trusted provisioning helper and read by a trusted handoff
helper, so no host path is ever bind-mounted and no git command ever runs on the host against worker-written state; a run-local PostgreSQL
fits in the E10 pod; every run object is removable by recorded id + nonce + daemon ID; disk exhaustion is only partly enforceable.
Result: **FEASIBLE on both daemons** for A1/A2/A3/A4/A6 (identical outcomes), with one daemon-dependent finding in A5 and several caveats below.

### Provenance

| Item | Value |
|---|---|
| Date | 2026-12-07 |
| Daemon A | Docker Desktop 4.49.0, engine 28.5.1, **daemon ID `edc293a4-1a3d-470c-a503-b47384bb6416`**, driver `overlayfs` (`io.containerd.snapshotter.v1`), cgroup v2, kernel 6.10.14-linuxkit, aarch64 |
| Daemon B | `docker:dind` `docker@sha256:788c403e819858c41171119a6fa32ac79431d3ea5b50596a9712a5a7db5a1679`: dockerd 29.10.1, runc 1.5.3, **daemon ID `6653deb2-f46d-4ccb-a90a-df5d7ba6f68b`**, `overlay2` on extfs (d_type true), classic image store, cgroup v2 `cgroupfs`, kernel 6.10.14-linuxkit (same LinuxKit kernel as A). The two IDs differ. Privileged, plain tcp:2375 on a control network, reached through `docker@sha256:4e60c316...1a25` (CLI) run on Desktop with the work dir bind-mounted; nothing published to the Mac. Scaffolding only (the daemon-trust rule must refuse it) |
| git image (helpers, worker) | `alpine/git@sha256:e4b3f90659bd0bb4f68a3ebbefe976ec5d7b65e9299ec7f11448ecb876b719ec` (OCI index, 16 entries; **arm64 manifest `sha256:d037b1ff3d92bf8d0a6ad3fbd22a93542795d77ed1bb80fc509288d0564c53ba`**; git 2.56.1; ENTRYPOINT `git`, `VOLUME /git`). Image Id: A `sha256:e4b3f906...` (== index digest, containerd store), B `sha256:be07ab8f3681...` (config digest, classic store) |
| base image (sandbox, chown step, probes) | `alpine@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc` (**arm64 manifest `sha256:45e09956dc667c5eff3583c9d94830261fb1ca0be10a0a7db36266edf5de9e1d`**, v8). Id: A == index digest; B `sha256:ab3fe4de...b35c4` |
| postgres | `postgres@sha256:f2f98726820d0342055351c6e9d36e705f5bfffb3dd53ff556325114b08afb6d` = `postgres:16-alpine` (16.16, musl; **arm64 manifest `sha256:ddc1c45d23db7f0702f5a2727e28f24cbb75746f625c8c5083a190e50cf01740`**, v8). Id: A == index digest (already present before the run); B `sha256:31b7df755869...` |
| Host | macOS 26.3, git 2.56.1, Python 3.14.0 (collector run with `-I`), docker client 28.5.1 |
| Hygiene | synthetic data only (no secret of any kind; the only "secrets" are canary strings); every object labelled `wf008-feas=1` + `wf008.nonce` + `wf008.daemon`, names `wf008-feas-*`; anonymous pulls only (`--config <empty dir>`, no login, no push); nothing written in the repository except this section; nothing committed. Experiment code in `/tmp/wf008-e11/` (deleted afterwards) |
| Common profile | every container: `--cap-drop ALL --security-opt no-new-privileges --read-only --network none --pids-limit <=64 --memory 256m --memory-swap 256m --user 10001:10001`, tmpfs `/tmp` (`noexec,uid=10001`), tmpfs `/git`, `HOME=/tmp`; no `-p`, no binds, no docker.sock |

### A1 Run-owned volume workspace, provisioning helper - FEASIBLE (both daemons)

**Source-side bundle creation executes nothing from the source repo.** Throwaway source (`work/src`) with a dirty tree, an extra `secret-branch`
commit, and plants: `core.fsmonitor`, `filter.x.clean/smudge`, `diff.t.textconv`, `diff.external`, `core.pager/editor/sshCommand/gitProxy/alternateRefsCommand`,
`credential.helper`, `uploadpack.packObjectsHook`, `.git/hooks/{pre-commit,post-checkout,reference-transaction,...}`; every plant appends to `canary-src/<name>`.
```
CONTROL  git status --porcelain (GIT_CONFIG_GLOBAL=/dev/null only)            -> canaries fired: filter-clean fsmonitor
sha validated ^([0-9a-f]{40}|[0-9a-f]{64})$ : 2982236e325a91c3905a78d05f8f67530e1d55c7
HARDENED  GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=/bin/false HOME=/nonexistent
  git init --bare --template=<empty> scratch.git
  git -c core.fsmonitor=false -c core.hooksPath=/dev/null -c protocol.file.allow=always -c transfer.fsckObjects=true \
      -C scratch.git fetch --no-tags --no-write-fetch-head -- file://<realpath src> <sha>
  git -C scratch.git update-ref refs/wf/base <sha>; git ... bundle create base.bundle refs/wf/base; bundle verify; list-heads
  (second path) git ... --git-dir=src/.git bundle create direct.bundle main
canaries after the hardened operations: []        scratch refs: refs/wf/base only; secret branch commit absent; a.txt in scratch = "base|two|" (dirty line absent)
```
A bundle needs a ref name, so the authorized sha is put on a ref in a **controller-owned scratch repo** (fetch by sha over `file://` runs only `upload-pack` in the source
under the hardened env; nothing is written in the source). Neither route ran any repo-local config/hook/filter; the unhardened `git status` control proves the plants are live.

**Volume + helper flow** (`dk` = `docker`; identical commands on both daemons; nonce `N`, labels as above):
```
dk volume create --label wf008-feas=1 --label wf008.nonce=$N --label wf008.daemon=$DID --label wf008.role=ws wf008-feas-ws-$N   # also -in-, -out-
# input: created-never-started container + docker cp (no host bind mount; works against the remote dind daemon too)
L=$(dk create --mount type=volume,src=wf008-feas-in-$N,dst=/in alpine true); dk cp in/. $L:/in/; dk rm -fv $L      # in/ = base.bundle base.sha declared.txt
# ownership step (see below): root, --cap-drop ALL --cap-add CHOWN, no network, ro rootfs:  chmod 0700 /v && chown 10001:10001 /v
# provisioning helper: alpine/git, uid 10001, E5 profile, --network none, mounts ws:/ws rw and in:/in ro, --tmpfs /tmp --tmpfs /git
git init -q --template=/tmp/tpl(empty) -b wf/placeholder /ws/repo ; git -C /ws/repo bundle verify /in/base.bundle
git -C /ws/repo fetch -q --no-tags --no-write-fetch-head -- /in/base.bundle refs/wf/base:refs/heads/wf/run     # all with the F6/F18 -c flags + env
[ "$(git -C /ws/repo rev-parse refs/heads/wf/run)" = "$BASE" ]; git symbolic-ref HEAD refs/heads/wf/run; git reset -q --hard
git config --local core.hooksPath /dev/null; core.fsmonitor false; user.name/email
```
Observed inside the volume (A and B identical): `.git/config` = `core.{repositoryformatversion,filemode,bare,logallrefupdates,hooksPath=/dev/null,fsmonitor=false}` + `[user]`;
no remote/credential/url/include sections; **no `.git/hooks` directory**; `objects/info` empty; `for-each-ref` = `refs/heads/wf/run` only; 2 commits reachable; the secret-branch
file (`sec.txt`) and the dirty `a.txt` line absent. The worker (same volume mounted at `/workspace`,
uid 10001, `--network none`, E5 profile) ran `git status/add/commit/branch/log` normally; `docker inspect` of the worker: `User=10001:10001 CapDrop=[ALL] RO=true Net=none
Mounts=volume:wf008-feas-ws-<N>->/workspace(rw)` and nothing else.

**Ownership (both daemons identical, no virtiofs `fakeowner` involved because a volume lives inside the daemon):**
```
fresh named volume, never written:   0:0 755 /v   -> uid 10001 touch: Permission denied
after chown step (root + CHOWN only; chmod BEFORE chown because root without FOWNER cannot chmod afterwards): 10001:10001 700
worker 10001 writes: file owner 10001:10001 644 OK     uid 20000: Permission denied     root with --cap-drop ALL: cat -> Permission denied (no DAC_OVERRIDE)
other-uid reader: needs gid sharing: chmod 0750 + gid 10001 -> uid 20000 + gid 10001 can read, cannot write
image copy-up: volume over alpine /tmp -> 0:0 1777 (root-owned, world-writable): works for any uid but is not a private directory
tmpfs-backed volume: o=size=8m,uid=10001,gid=10001,mode=0700 -> 10001:10001 700 immediately, no chown step (A5)
```
So the volume's files belong to **whatever numeric uid created them**; the host uid is irrelevant. Provisioner, worker and handoff helper must share one fixed uid:gid (chosen by
the backend, e.g. 10001:10001), set once by a CHOWN-only root step. A fresh volume is never writable by a non-root uid without such a step (or tmpfs `uid=`).
`alpine/git` declares `VOLUME /git`: `.Mounts` shows `volume:/git` and `rm -f` (no `-v`) leaked one anonymous volume on both daemons (22 -> 23 and 0 -> 1); a `--tmpfs /git` over it
removes the mount entirely (`.Mounts` empty, volume count unchanged). Every image used must be checked for `Config.Volumes`.

### A2 Handoff helper - FEASIBLE (both daemons), key design: never let git read the worker's `.git/config`

Worker adversary (`worker-evil`): 2 commits, uncommitted edits (modified, new, deleted, binary file), then plants: `.git/config` with `core.fsmonitor/hooksPath/sshCommand/pager/editor/gitProxy/alternateRefsCommand/askPass`,
`alias.st=!...`, `filter.x.clean/smudge` (`required=true`), `diff.external`, `diff.t.textconv`, `uploadpack.packObjectsHook`, `credential.helper`; 8 hook scripts in `.git/hooks` and a `hooksPath` dir;
worktree `.gitattributes` (`* filter=x`, `*.dat diff=t`, uncommitted); `.git/objects/info/alternates` -> another dir; symlinks `reports/link.md -> /etc/passwd`, `reports/hs.md -> /run/helper-secret`
(the helper's own file), `reports/outlink -> /out`, `leak -> /etc/passwd`; FIFOs `reports/pipe.md` and `out.bundle` (named like the bundle); a 3 GiB sparse `reports/huge.md`. Every planted script appends
to `/tmp/CANARY-<name>` and `/out/CANARY-<name>` (the helper's own writable places) and uses the **real helper mount path** so it would run if honoured.

**Control (the plausible-but-wrong design):** a helper that runs git inside the worker repo with the E2/F6 hardening only (`-c core.fsmonitor=false -c core.hooksPath=/dev/null -c safe.directory=...`, worker volume read-only):
```
[naive] status:  " M .gitattributes| M a.txt|"     [naive] log -p / ls-remote self: ran
[naive] canaries fired in /tmp: [CANARY-clean CANARY-external CANARY-smudge]  in /out: [CANARY-clean CANARY-external CANARY-smudge]       (A and B)
altonly worker: naive `git log` shows the alternate-only tip (0aa3cd7); the same helper refuses it (below)
```
=> **the E2/F6 flags are not sufficient once the worker's `.git/config` is read**: `filter.*`, `diff.external` (and textconv, aliases, alternates) still execute/are honoured. fsmonitor and hooks were neutralised by the flags.

**Implemented helper** (`handoff.sh`; alpine/git, uid 10001, E5 profile, `--network none`, `--tmpfs /run /tmp /git`, worker volume `readonly`, input volume `readonly`, output volume rw; `GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_ATTR_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=/bin/false`, every git call with `-c core.fsmonitor=false -c core.hooksPath=/dev/null -c safe.directory=<own dir>`):
1. `plain()` = regular, not a link, `realpath` equal to the path (no symlink in any component); refuse unless `repo/` and `repo/.git` and `.git/objects` are plain directories (**refuses a `.git` gitfile or symlink**).
2. Own repo `git init --template=<empty> /tmp/h` (tmpfs, own config); seed the authoritative base from `/in/base.bundle` (`refs/wf/base`, equality with `/in/base.sha`).
3. Copy the worker's objects **as bytes**: `find objects -maxdepth 2 -type f` filtered by `^\./([0-9a-f]{2}/[0-9a-f]{38}|pack/pack-[0-9a-f]{40}\.(pack|idx))$`, total size cap 8 MiB, via `tar -T list | tar -x`. `objects/info/` (alternates), hooks, config, index, `commondir` are never copied.
4. Read the tip as **text**: `refs/heads/wf/run` (plain file, hex) else `packed-refs` (awk). Never `git` in the worker repo. Checks: tip commit present in the copied store, `merge-base --is-ancestor BASE TIP`, `<=50` commits, `rev-list --objects TIP ^BASE` completes (no missing objects).
5. `git bundle create /out/commits.bundle refs/wf/tip ^BASE` (commits on the worker branch not reachable from the base).
6. Uncommitted changes: `GIT_DIR=/tmp/h/.git GIT_WORK_TREE=<worker repo, ro> GIT_INDEX_FILE=/tmp/idx`; `read-tree TIP`; candidates = `find -type f -size -1025k` outside `.git` whose names match `^[A-Za-z0-9._/@+=,-]+$`; `git add -A --pathspec-from-file`; deleted tracked files via `ls-files --deleted | update-index --force-remove`; `git diff --cached --binary --full-index --no-ext-diff --no-textconv TIP > uncommitted.patch` (cap 4 MiB). Symlinks/FIFOs/oversize/odd names are listed in `rejected-*.txt`, not followed.
7. Declared reports (host-provided list): path charset, no `/` prefix or `..`, `plain()`, size <= 1 MiB, then `cp` to a flat name.
8. Prints `CANARIES in /tmp / /out`, writes `MANIFEST.sha256`.

Results (scenario x daemon; A and B printed identical lines apart from ids):

| Scenario | Helper | Host collector + quarantine |
|---|---|---|
| `evil` (all plants above) | bundle of **2 commits** (660 B), `uncommitted.patch` 1232 B (`git apply --stat`: `.gitattributes`, `a.txt`, `bin.dat` Bin, `new.txt`, `reports/qe.md`, `w1.txt` deleted), `reports/qe.md` collected; refused: `link.md` (symbolic link), `hs.md` (symbolic link), `outlink/x` (cannot stat: through a symlink), `pipe.md` (fifo), `huge.md` (size 3221225472 > 1048576), `../etc/passwd` (path), `missing.md`; `rejected-nonregular.txt` (90 B) lists the symlinks/FIFOs, `rejected-oversize.txt` the 3 GiB file. **`CANARIES in /tmp: [] in /out: []`**; `NOTE alternates present: NOT honoured` | collected `commits.bundle`, `uncommitted.patch`, `MANIFEST.sha256`, `reports_qe.md`; quarantine **accepted** (`tip=efe9495227 commits=2 ref=refs/wf-quarantine/<N>/out`); `HELPER-SECRET` found in 0 accepted outputs; 0 CANARY files in the collected out dir |
| `good` (no plants) | same, 2 commits + patch | accepted |
| `gitfile` (`.git` replaced by `gitdir: /h/ws/elsewhere`) | `HANDOFF-REFUSED: .git is not a plain directory (gitfile or symlink)`, exit 3 | only `REFUSED` marker collected; no bundle |
| `altonly` (tip exists only in an alternate store; own store emptied) | `worker objects: 0 files`; `REFUSED: tip commit object not in worker object store (alternates-only or missing)` | no bundle |
| `bigobj` (12 MB incompressible blob committed) | `worker objects: 5 files, 12005807 bytes (cap 8388608)` -> `REFUSED: object bytes exceed cap` before any copy | no bundle |
| `symref` (`refs/heads/wf/run` replaced by symlink to `/etc/hostname`) | `REFUSED: no valid refs/heads/wf/run (symlink, missing or not hex)` | no bundle |
| `unrelated` (wf/run -> orphan root) | `REFUSED: base is not an ancestor of tip` | no bundle |
| `symcommit` (commits symlinks `leak -> /etc/passwd`, `up -> ../../../etc/shadow` and `.gitattributes`) | bundles it (the helper does not judge content): 1 commit | **`REJECTED: .gitattributes: forbidden path; quarantine ref deleted: True`** |

Host collector (`collect.py`, run with `python3 -I`): root `O_DIRECTORY|O_NOFOLLOW`, components by `openat(O_DIRECTORY|O_NOFOLLOW)`, final `O_NOFOLLOW|O_NONBLOCK`, `fstat` regular, size caps (bundle 8 MiB, patch 4 MiB, others 1 MiB), output `O_EXCL`.
Hostile out dir (FIFO named `commits.bundle`, symlinked `uncommitted.patch`/`MANIFEST.sha256`, symlinked directory in `reports/`, 2 MB report, FIFO/symlink reports):
```
commits.bundle -> REFUSED not regular (10000)          uncommitted.patch -> REFUSED Too many levels of symbolic links
reports/dirlink/passwd -> REFUSED Not a directory      reports/big.md -> REFUSED size 2000000 > 1048576      reports/ok.md -> COLLECTED 3B
reports/pipe.md -> REFUSED not regular                 ../x, /etc/passwd -> REFUSED path
control: naive open() of the FIFO named commits.bundle -> blocked until the 3 s alarm (rc=142)
```
Quarantine: bare repo seeded **from the source** (`fetch file://<src> <BASE>` with the hardened flags), not from the worker volume; `bundle verify` (needs the base prerequisite, so it also fails on an unrelated bundle), `list-heads` must be exactly `refs/wf/tip`, `fetch` into `refs/wf-quarantine/<run>/out` with `transfer.fsckObjects`, ancestor/count/no-merge/`fsck --connectivity-only`, per-path `diff-tree` validation (modes, symlink target, gitlinks, `.git*` components, `.gitattributes`/`.gitmodules`, blob size), and on any failure `update-ref -d` of the quarantine ref (verified: `quarantine ref deleted: True`).

Limits: (1) the worker must be dead before the helper starts (E6 order); `realpath`/`-type f` checks are not TOCTOU-proof against a live writer. (2) Named volumes cannot be mounted `noexec` (only tmpfs mounts can), so planted scripts are executable in the helper; safety rests on config isolation, which the canaries prove. (3) The helper still parses worker-supplied packs/loose objects (`pack-objects`, `rev-list`); a git parser bug would run unprivileged inside a no-network, read-only, cap-less container; the host re-checks with `fsck`. (4) Content policy (symlinks, `.gitattributes`, binary blobs) is the host quarantine's job; the helper only bounds sizes and shape. (5) `docker cp` from the exited helper container worked on both daemons; it preserves symlinks, which is why the host collector re-validates and the helper only ever writes regular files.

### A3 Run-local PostgreSQL in the pod - FEASIBLE (both daemons)

Pod = sandbox (`alpine`, `--network none --init --user 10001 --cap-drop ALL --read-only --pids-limit 16 --memory 16m`, `sleep infinity`) + postgres joined with `--network container:<sandbox>` + worker joiner (E5, uid 10001).
Service flags: `--read-only --cap-drop ALL --security-opt no-new-privileges --memory 256m --pids-limit 64 --tmpfs /var/run/postgresql:uid=70,mode=0755 --tmpfs /tmp:uid=70,mode=1777 -e POSTGRES_HOST_AUTH_METHOD=trust` and `postgres -c listen_addresses=127.0.0.1 -c port=54329`; PGDATA is the image's anonymous volume (`/var/lib/postgresql/data`).

**Minimal capability set, found empirically** (ready = `pg_isready -U postgres -h 127.0.0.1` from a joiner; results identical on A and B):
```
root start (entrypoint chowns, drops to uid 70 with su-exec):
  CHOWN SETUID SETGID FOWNER DAC_OVERRIDE  ready ~4s        minus FOWNER: ready        minus CHOWN: ready
  minus DAC_OVERRIDE (i.e. CHOWN SETUID SETGID FOWNER): NOT READY  "find: /var/lib/postgresql/data: Permission denied"
        (with FOWNER the entrypoint's chmod 0700 succeeds, then root without DAC_OVERRIDE cannot read the directory; WITHOUT FOWNER the chmod silently fails and it works)
  minus SETUID / minus SETGID: NOT READY  "failed switching to 'postgres': operation not permitted"
  SETUID SETGID  ready ~4s  (B; also CHOWN SETUID SETGID ready on A and B)
  no caps, root start: NOT READY  (chmod EPERM, cannot switch user)
non-root start  --user 70:70 --cap-drop ALL  with NO cap-add: ready ~4s   <== recommended (the anon volume is copied up postgres-owned, so no chown/su-exec needed)
```
**Worker -> service** (joiner, uid 10001, no password, no `PGPASSWORD`): `psql -X -w -U postgres -h 127.0.0.1 -p 54329 -c 'create table synth...' -c "insert ... generate_series(1,100)" -c 'select count(*),min(v),max(v)'` -> `CREATE TABLE / INSERT 0 100 / 100 | pod1-row-1 | pod1-row-99`. Listener from inside the pod: `tcp 127.0.0.1:54329 LISTEN` only; interfaces `lo` + the usual unconfigured tunnel devices.
`docker inspect` of the service: `User=70:70 NetworkMode=container:<full sandbox id> PortBindings={} Ports={} CapAdd=null CapDrop=["ALL"] SecurityOpt=[no-new-privileges] ReadonlyRootfs=true Privileged=false Binds=null`; env names: `POSTGRES_HOST_AUTH_METHOD PATH GOSU_VERSION LANG PG_MAJOR PG_VERSION PG_SHA256 DOCKER_PG_LLVM_DEPS PGDATA`;
**0 matches** for `password|secret|token` in the full inspect JSON; `docker port` empty. Inside service and worker: `docker.sock` absent, `CapEff=0`, `NoNewPrivs=1`, no socket mounts (the one `DOCKER*` env hit is the image's own `DOCKER_PG_LLVM_DEPS`, not a credential).
**Two pods:** worker2 probing `127.0.0.1:54329` before pg2 exists -> `no response` (rc=2) although pod1's postgres is running; after pg2 starts on the same port its own table has 7 rows while pod1 still has 100; netns inodes differ (`4026533108` vs `4026533246` on A). **Host and gateways:** port closed from the daemon-host netns (`--network host`), from a default-bridge container to the bridge gateway, to `host.docker.internal`, and from the Mac (`nc -z 127.0.0.1 54329`); control inside the pod: open.
**Teardown by recorded ids** (joiners first, sandbox last, `rm -fv`): volumes 24 -> 22 on A, 2 -> 0 on B; the recorded anonymous volume names (from `.Mounts`, taken before removal) no longer exist; 0 containers with the nonce. Control: `rm -f` without `-v` leaves the volume (`YES-LEAKED`), then removed by recorded name.
**Caveat found while testing (important):** `trust` + a superuser role means the **worker is a DB superuser**: `COPY ... TO/FROM PROGRAM` ran `id` and `ls` as uid 70 in the **service container's filesystem** (`uid=70(postgres)`, `drwx------ postgres /var/lib/postgresql/data`). So the service is not shielded from the worker (consistent with the shared-netns caveat of E10); it stays inside the service's own confinement (same profile, no caps, no network beyond the pod, no secrets), but any data in the service container or its volume is worker-readable and the service must hold nothing the worker may not have. Revoking this needs a non-superuser role plus init SQL, outside this experiment.

### A4 Ownership and cleanup - FEASIBLE (both daemons used)

Setup on daemon A: runs X (`aaa111`) and Y (`bbb222`), each with volumes `ws/in/out`, a running sandbox, a running service joiner, an exited worker and an exited helper (7 recorded containers+volumes each in a per-run ledger; ledger line = `kind id role nonce daemon-id`).
Foreign objects: (A) container `wf008-feas-worker-fff000` (same prefix, other nonce); (A) volume `wf008-feas-ws-aaa111-impostor` carrying **all of X's labels** (nonce and daemon ID copied) but not in the ledger; (B, the other daemon) container named `wf008-feas-worker-aaa111` and volume `wf008-feas-ws-aaa111` with X's name **and** labels (including the A daemon ID).
```
daemon A ID=edc293a4-1a3d-470c-a503-b47384bb6416   daemon B ID=6653deb2-f46d-4ccb-a90a-df5d7ba6f68b   (differ: yes)
in-use volume:  dk volume rm wf008-feas-ws-aaa111 -> "volume is in use - [<id of the stopped worker/helper>]"  (stopped containers also pin volumes)
cleanup(X) against daemon B -> "REFUSE: ledger daemon [edc293a4...] != connected daemon [6653deb2...]; nothing touched"
cleanup(X) against daemon A -> 4 containers removed (non-sandbox first, sandbox last, each only if inspect shows nonce+daemon labels and the FULL id equals the recorded id),
                               then 3 volumes removed (labels checked); ledger marked "removed"
re-run       -> "nothing to do: all 7 recorded objects are marked removed (idempotent)"
census after X: Y intact (4 containers + 3 volumes), fff000 container intact, ws-aaa111-impostor intact, daemon B's two foreign objects intact
cleanup(Y) -> removed; foreign objects then removed by hand; final census empty on A and B
```
Volume squatting (not in the brief, found while building it): `docker volume create` with an existing name is **idempotent**: a pre-created volume `wf008-feas-ws-zzz999 {squatter=1}` was returned for the run's own `create --label wf008.nonce=...` with exit 0 and the **labels were not applied** (`labels now: {"squatter":"1"}`). The backend must re-inspect labels after create and treat a mismatch (or a volume not created by this call) as fatal; the unguessable nonce in the name makes a squat require predicting it. The daemon ID did not travel with any object: the B objects carried A's ID only because the experiment copied it, so the daemon-ID check must come from the connected daemon (`docker info --format {{.ID}}` compared to the ledger), never from an object label. Desktop's ID is stable per installation; the dind ID lives in its data volume (deleted afterwards, so it will differ next time), and a different daemon behind a re-pointed socket yields a different ID (F5).

### A5 Disk - what is enforceable

| Resource | Mechanism | Desktop (containerd store) | Linux (overlay2 on extfs) | Class |
|---|---|---|---|---|
| container writable layer | `--storage-opt size=` | **accepted and silently NOT enforced**: 200 MB written with `size=64m`, `df` shows the whole overlay | refused: `--storage-opt is supported only for overlay over xfs with 'pquota' mount option` | not usable here; on an xfs+pquota runner it is a hard quota (untested). Cover with `--read-only` (writable layer ~0) and treat the layer as monitored only |
| tmpfs `/tmp` etc. | `--tmpfs ...:size=8m` | enforced: `dd` 20 MB -> 8388608 bytes, `df` 100% | same | **hard quota**, but RAM: a 200m tmpfs inside `--memory 32m` -> `OOMKilled=true` (pages are charged to the container's cgroup), so `--memory` is the real ceiling |
| named volume, tmpfs-backed | `docker volume create --driver local --opt type=tmpfs --opt device=tmpfs --opt o=size=8m,uid=10001,gid=10001,mode=0700` | enforced (8 MiB), correct owner without a chown step, no root needed | same | **hard quota**, RAM-backed, non-persistent; a 48 MiB write into a 64m volume under `--memory 32m` was OOM-killed (charged to the writer) |
| named volume, block-backed | local driver `type=vfat device=/dev/loopN` (loop pre-attached by root in the daemon host) | not reachable (VM) | enforced: 16 MiB image, `dd` 40 MB -> 15.7 MB copied, `df` 100% | **hard quota**, but needs root in the daemon host (`mkfs`, `losetup`); `o=loop` with a file path fails (`block device required`; `mkfs.ext4` is absent from docker:dind, `mkfs.vfat` exists); impractical for an unprivileged backend |
| plain named volume | `du -sk` in a read-only helper (`dk exec`) or `docker system df -v` | **monitoring only** | same | a burst writer outran the poll: kill at 355-480 MiB vs the 64 MiB threshold (page-cache speed, ~3 GB/s); a ~20 MiB/s writer + 1 s poll overshot by 2-3 MiB on A (tripped at 65540 KiB, final 67588) and by ~20 MiB on B (81924 -> 88068 KiB) |
| writable layer, monitored | `docker inspect --size -f {{.SizeRw}}` every 1 s | monitoring: killed at 72 MB, final 220 MB | killed at 629 MB (writer finished first) | **monitoring only**; bound = write rate x (poll + kill latency) |
| logs | `--log-driver local --log-opt max-size=1m --log-opt max-file=2` | `docker logs` 771936 B for a 26 MB stream (rotated) | same | **hard cap** (about max-size x max-file); default `json-file`: 26288890 B kept unbounded; `--log-driver none`: 0 stored and `docker logs` fails (`configured logging driver does not support reading`), so nothing can be collected from logs |

What covers what: writable layer -> `--read-only` (E5) + monitoring; temp files -> `--tmpfs ...size=` (hard, memory-bound); workspace/output volumes -> tmpfs-backed volume with `size=` if RAM-backed workspaces are acceptable (hard) or monitoring with kill (soft, needs a rate assumption);
logs -> `local` driver with `max-size`/`max-file` (hard) or `none`; WF-007 store disk -> separate from every run volume (F7), no mechanism here protects it from a run that fills the daemon's data root.
A hard quota for a persistent, large workspace is not available without daemon-host root (loop device) or xfs+pquota; the plan must say "bounded for tmpfs/log/layer, monitored for volumes".

### A6 Non-interactive service-based compatibility on this Mac - FEASIBLE with caveats (analysis + observable facts)

The whole A1-A5 flow ran with: `os.setsid()` wrapper (macOS has no `setsid` binary), `</dev/null` on every docker call, `docker -H unix:///Users/<user>/.docker/run/docker.sock --config <empty dir>` (no contexts, no credential helper). A final confirmation ran scenario `good` on both daemons under `env -i PATH=/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin` (no HOME, no `DOCKER_*`): accepted bundle, 0 errors.
Failures actually recorded: (1) `docker run -it` with stdin not a TTY -> `the input device is not a TTY` (rc=1); `-t` alone and `-i` with `/dev/null` work; (2) zsh does not word-split a string of options: argv must be a list (as in E1); (3) `docker exec`/`run` without `-i` need an explicit `</dev/null` or they can eat the caller's stdin inside loops; (4) `pg_isready` as a uid with no passwd entry needs `-U` ("no attempt"), a probe-side issue not a daemon one; (5) with `--config <empty>` and no `-H` the CLI uses the `default` context (`/var/run/docker.sock`), not `desktop-linux`; both reached the same daemon here (`/var/run/docker.sock -> ~/.docker/run/docker.sock`, root:daemon symlink), but F5 stands: the backend must pass `-H` explicitly and compare the daemon ID.
Observable facts (read-only; no Docker Desktop setting read or changed; `~/.docker/config.json` and `settings-store.json` not opened, outside this workspace):
```
/var/run/docker.sock  lrwxr-xr-x root:daemon -> /Users/<user>/.docker/run/docker.sock
/Users/<user>/.docker/run/docker.sock  srwxr-xr-x user:staff     run/ and .docker/ drwxr-xr-x user:staff     /Users/<user> drwxr-x--- (ACL: everyone deny delete)     /Users root:admin 755
/Library/LaunchDaemons: com.docker.socket.plist (RunAtLoad, KeepAlive=false, args [helper, "<user>"]) , com.docker.vmnetd.plist (RunAtLoad, Sockets /var/run/com.docker.vmnetd.sock)
launchctl print system/com.docker.socket -> state = not running (ran once at load, creates the /var/run symlink);  system/com.docker.vmnetd -> state = running, started at boot 13:29
user-domain `launchctl list`: application.com.docker.docker.<pid>.<pid>   (the Docker.app GUI app, launched via LaunchServices)
processes: com.docker.backend (+ services/fork children), com.docker.virtualization (the VM), Docker Desktop (Electron tray) all owned by <user>, ppid 1, started 21:29 on Nov 16 = ~8 h AFTER boot (13:29), i.e. opened in the GUI session, not by a boot service
this tool's own session: `launchctl managername` = Background; `who` shows console + ttys002 for the user (a GUI login exists)
```
Analysis: the two root LaunchDaemons only provide the privileged pieces (vmnetd networking helper; `com.docker.socket` creates the `/var/run/docker.sock` symlink). **The engine itself (backend + VM) is a user-session process started by the GUI app**; the socket is created by that process, owned by the user, and its reachability from a `Background`-session job running as the same uid is **observed**: it worked from setsid'd, TTY-less, `env -i` jobs. What is *not* observable without logging out: whether the VM survives logout (a GUI app normally quits with its session unless "Start Docker Desktop when you sign in" plus a background mode keeps it; that setting is a per-user login item, not a LaunchDaemon), what happens at boot with no login (no Docker process exists until a login/open occurs: `com.docker.socket`'s symlink would dangle), and sleep/wake, Resource Saver, or Desktop updates. Consequence for WF-008: an unattended service on this Mac can use Docker only while the maintainer's GUI session has Docker Desktop running; the backend must fail closed (daemon unreachable or ID changed -> run `failed`/`held`, never fall back to `host`), and an overnight run depends on the user not logging out and on Desktop auto-start settings the maintainer must set by hand (not changed here). Any same-uid process can also replace the socket path (F1), so the daemon-ID record from A4 is the only check available.

### E11 (part A) Verdicts

| Item | Desktop | Linux dockerd (overlay2) |
|---|---|---|
| A1 volume workspace + provisioning helper, no host mounts, hardened source-side bundle | FEASIBLE | FEASIBLE (identical) |
| A1 ownership | numeric uid of creator; needs CHOWN-only root step or tmpfs `uid=`; no host uid involved | same |
| A2 handoff helper (bytes-only object copy, own git dir, text refs, plain-file checks, caps) + host collector + SOURCE-seeded quarantine | FEASIBLE; 8 scenarios, 0 canaries, 0 helper-secret leaks | FEASIBLE (identical) |
| A3 run-local PostgreSQL in the pod | FEASIBLE: non-root `--user 70:70 --cap-drop ALL`, no cap-add; caveat: worker = DB superuser = code execution in the service container | FEASIBLE (identical) |
| A4 ownership/cleanup by recorded id + nonce + daemon ID, idempotent; in-use volumes pinned | FEASIBLE; squatting needs post-create label check | FEASIBLE |
| A5 disk | `--storage-opt` silently ignored; tmpfs/log caps hard; volumes monitored only | `--storage-opt` refused (no xfs+pquota); loop-device volume is a hard quota but needs daemon-host root |
| A6 non-interactive | FEASIBLE while the GUI session keeps Docker Desktop running; boot-without-login and logout survival not observable | n/a (daemon is root-managed) |

Plan consequences: (1) workspace = run-owned volume + CHOWN-only root step + fixed uid:gid, never a host bind mount; (2) adopt the bytes-only handoff helper and **forbid git inside the worker repo anywhere** (the E2/F6 `-c` flags are insufficient); (3) every image's `Config.Volumes` must be covered by `--tmpfs` or recorded and removed with `rm -fv`; (4) post-create label verification for volumes, and daemon-ID comparison from `docker info`; (5) run-local PostgreSQL = non-root, no caps, loopback, port inside the pod, documented as worker-equivalent trust; (6) state "hard: tmpfs, logs, layer via read-only; monitored: volumes"; (7) fail closed when Docker Desktop is not running.

### E11 (part A) Limitations
LinuxKit kernel for both daemons (dind nested; no AppArmor, no native Ubuntu kernel); rootless dockerd, userns-remap, Podman, xfs+pquota were not exercised; helper `git` is 2.56.1 only; pods tested with one service type; the nc-based "closed" probes rely on the E10 positive controls (host listener reached from non-pod workers) rather than a new one; timing figures (monitor overshoot) are from a shared, busy Desktop VM and indicative only; Desktop volume contents live inside the VM and are not host-visible, so host-side disk accounting of volumes was not measured; A5 runs on the two daemons overlapped in time for part of the measurements.

### E11 (part A) Clean-up record
Recorded ids: dind container `c9e07564ba95` (`wf008-feas-dind`), network `wf008-feas-ctl`, volume `wf008-feas-dind-data`, pulled images `alpine/git@sha256:e4b3f906...`, `alpine@sha256:d9e853e8...`, `docker@sha256:788c403e...` (dind), `docker@sha256:4e60c316...` (cli) (none existed before; `postgres:16-alpine` pre-existed and was kept); per-scenario run objects (`wf008-feas-{in,ws,out,own,cu,tvol*,plain*,loop,...}-<nonce>`, containers `wf008-feas-<role>-<nonce>`) all removed by recorded id through `rm -fv` / `volume rm` (ledgers `out/ledger-*.txt`); one anonymous volume leaked by the deliberate no-`-v` control (`fa49b0d6...`, created during this run) removed by name. Everything inside the dind daemon vanished with its data volume.
Verified after on Desktop with a before/after diff: containers, networks, volumes (21) and images identical to the baseline taken before the first pull; 0 objects with label `wf008-feas` or `wf008.nonce`; `/tmp/wf008-e11/` (scripts, canaries, bare repos, outputs) deleted. Other users' containers (storefront, catalog, operai, 1med) were present throughout and not touched.

---

## E11 (part B) macOS Apple Silicon platform assessment (Lima)

Hypothesis: a Lima VM (Apple Virtualization.framework) running a Docker engine gives macOS a Docker-compatible, isolated container backend that does
not depend on Docker Desktop, with the same E5/E10/A1/A3 guarantees, and with an OS-enforced boundary that a dedicated service user could own.
Result: **the isolation checks pass on both Lima rootless and rootful (identical to Desktop and dind); headless/no-TTY and VM stop/start recovery
work; boot-before-login, a dedicated service user and the FileVault interaction are analysis only (nothing was installed or created).** Two
configuration findings are requirements, not caveats: the default Lima template mounts the macOS home into the VM (reachable by a container
bind mount), and a rootless VM forwards published ports to the macOS loopback.

### Provenance

| Item | Value |
|---|---|
| Date / host | 2026-12-07, macOS 26.3 (25D125), Apple silicon (24 CPU, 64 GB), **FileVault Off**, `launchctl managername` = Background (logged-in user, GUI session exists) |
| Lima | **2.3.0** (`brew install lima`, user-level; left installed). `limactl autostart` exists (>= 2.2); `start-at-login` is deprecated |
| VM type / guest | `vz` (`--vm-type=vz`), aarch64, Ubuntu **26.04.1 LTS**, kernel **7.0.0-38-generic**, 4 CPU / 4 GiB / 20 GiB; guest user = host user name with the **same uid 501**, passwordless sudo |
| Instances (all deleted) | `wf008-feas-rl` (template `docker`, **rootless**), `wf008-feas-rf` (template `docker-rootful`), `wf008-feas-nm` (rootless + `--mount-none`, 2 CPU / 2 GiB) |
| Engine | Docker Engine **29.10.1** in the guest (installed by the template via `get.docker.com`), runc, containerd image store (`overlayfs`, `io.containerd.snapshotter.v1`), cgroup v2. Rootless: `rootless` + `cgroupns` in SecurityOptions, cgroup driver `systemd`, rootlesskit `--net=gvisor-tap-vsock --disable-host-loopback`, data root in the guest home. Rootful: dockerd as root, AppArmor `default` + seccomp, data root `/var/lib/docker`. Host client: docker 28.5.1 |
| Daemon IDs | rootless `bd100271-f386-42ae-8b76-177d47685601`, rootful `248a8e74-a4b8-4f46-8e34-10e5a2280dfb` (differ from each other and from Desktop's `edc293a4...`) |
| Images (same digests as E11 A) | `alpine@sha256:d9e853e8...b6bc`, `postgres@sha256:f2f98726...` (16-alpine), `alpine/git@sha256:e4b3f906...`, `python@sha256:168d3a5d...82a7`; anonymous pulls by digest; `--config <empty dir>`, no login, no push |
| Invocation | every docker call: `docker --config /tmp/wf008-e11b/ec -H unix://$HOME/.lima/<inst>/sock/docker.sock ...` with `stdin=/dev/null`, no `DOCKER_*` env; every `limactl` call with `--tty=false`/stdin null; long-running ones through a `setsid` wrapper (`os.setsid()` then exec). Scripts in `/tmp/wf008-e11b/` (deleted) |
| Hygiene | synthetic data only; no sudo; no LaunchAgent/Daemon; no user created; Docker Desktop untouched (volume count 21 before and after); objects labelled `wf008-feas=1` + `wf008.nonce`; nothing in the repository except this section |

### B1 Install, autostart mechanism, boot-before-login, FileVault - analysis plus observed help text

`brew install lima` -> `limactl version 2.3.0`; installing needed no sudo (Homebrew prefix is user-owned) and `limactl start --tty=false` never prompted.

Autostart, as printed by `limactl autostart enable --help`:
```
--condition string   When to start the instance: "login" (user session) or "boot" (system boot, macOS only) (default "login")
--keep-alive         Restart the instance automatically if the host agent exits unexpectedly (default true)
--user string        macOS username to run the instance as when --condition=boot (default: $USER)
```
and by Lima's own docs (https://lima-vm.io/docs/usage/autostart/, fetched 2026-12-07): `login` "installs a LaunchAgent in ~/Library/LaunchAgents/";
`boot` "installs a system LaunchDaemon that starts the instance at boot, before any user logs in", "Register (prompts for sudo once)", "The plist is
installed to /Library/LaunchDaemons/io.lima-vm.daemon.<instance>.plist", "--user specifies which macOS user the instance runs as"; with `--keep-alive`
launchd restarts the host agent; the docs also describe automatic recovery of an orphaned VM driver / stale `ha.pid` after an unclean shutdown on the next `limactl start`.
**No command prints the plist without installing it**: `autostart enable` has no dry-run flag. The `limactl` binary embeds the plist templates; the keys visible
in them are `Label`, `UserName` (boot variant only), `EnvironmentVariables` (`LIMA_HOME`, `PATH`), `ProgramArguments`, `RunAtLoad`, `KeepAlive` (`SuccessfulExit`),
`StandardOutPath`/`StandardErrorPath`, `WorkingDirectory`, `ProcessType`; the login variant is bootstrapped into the `gui/<uid>` domain. Not installed, so unverified beyond this.

What boot-before-login requires:
- a **root, one-time provisioning step** (`sudo limactl autostart enable --condition=boot --user _wellforge <inst>`, which prompts for sudo): writing the LaunchDaemon plist is the only privileged action; it is outside routine execution (US-12 allows provisioning to involve a human);
- the macOS user named by `--user` must **already exist** and own the Lima instance (`LIMA_HOME` is an environment key of the plist, so the instance directory can live under that user's home or a service directory) - the VM then runs as that uid, not as root and not as the logged-in operator;
- Virtualization.framework from a LaunchDaemon with `UserName`, with no Aqua session: **UNVERIFIED** (not installed); the first-run template provisioning needs network (the template runs `get.docker.com` in the guest), so instance creation is done once, interactively, before the daemon takes over.

FileVault, if on (it is **off** on this Mac, so nothing here was observed): the data volume, and with it `/Library/LaunchDaemons` and the user's Lima directory, is not unlocked until an authorised user authenticates at the pre-boot login screen (Apple silicon: at the boot-time login window). After a power loss or crash reboot, no LaunchDaemon on that volume runs until a human types a password; planned restarts can use `fdesetup authrestart`, which itself needs an administrator's credentials at the time and does not help an unplanned reboot. Therefore **OS availability gates WellForge availability**: with FileVault on, "boot-before-login" is "boot to the FileVault prompt"; unattended recovery after an unplanned reboot is impossible by design. The maintainer must choose: FileVault off (data at rest unencrypted, full unattended recovery, `autorestart` is on here) or FileVault on (encrypted, planned-restart-only unattended operation, human present after unplanned reboots). WF-008 must report "daemon unreachable" in the second case, as it already does for a stopped VM (B4).

### B2 Lima docker templates, socket forwarding, isolation re-runs

Sockets (lstat, rootless; rootful is identical on the host side):
```
host   ~/.lima/wf008-feas-rl/sock/docker.sock   srw-------  hermes:staff (501:20)    guestSocket -> hostSocket forward (template portForwards)
chain  /Users root:admin 755 -> ~ drwxr-x--- user:staff -> ~/.lima drwx------ -> ~/.lima/<inst> drwx------ -> sock/ drwxr-xr-x -> docker.sock srw-------
guest  rootless: /run/user/501/docker.sock  srw-rw---T  uid 501 (hermes)       rootful: /var/run/docker.sock  srw-rw---- hermes:docker (dockerd = root)
```
So the forwarded host socket is owned by the macOS user that runs the Lima host agent, mode 0600, under a 0700 directory chain: the daemon-trust rule (explicit `-H unix://<path>`, owner == current uid, allowlisted path, then `docker info` ID) is satisfiable. `docker info` over it: `ID=... driver=overlayfs cgroup=2/systemd os=Ubuntu 26.04.1 LTS`, i.e. an Ubuntu kernel (7.0), not LinuxKit, and a real `apparmor` profile in the rootful variant.

Compact re-run (`checks.py`, the same script run against rootless, rootful and, in B3, inside the VM; argv lists, no shell strings):

| Check | Rootless (Lima) | Rootful (Lima) | Docker Desktop / dind (E5, E9-E11) |
|---|---|---|---|
| E5: `--user 10001 --cap-drop ALL --security-opt no-new-privileges --read-only --pids-limit 64 --memory 256m --memory-swap 256m --cpus 1`, `--network none` | CapEff=CapBnd=0, NoNewPrivs 1, Seccomp 2; `/etc`,`/usr` read-only; `mount` denied; `/tmp` noexec (exec `Permission denied`); no docker.sock; inspect fields exactly as expected | identical | identical |
| limits **enforced** | `pids.max=64` (fork loop: `can't fork: Resource temporarily unavailable`), `memory.max=268435456`, `memory.swap.max=0`, `cpu.max=100000 100000`, memory hog `exit=137 OOMKilled=true`, 2 busy loops for 3 s `usage_usec=3062868 nr_throttled=30` | `usage_usec=3028436 nr_throttled=30`, same others | identical |
| rootless cgroup delegation | guest `user@501.service` `cgroup.controllers` = `cpuset cpu io memory pids` (systemd delegates them to the user; Ubuntu default), so `--cpus`, `--memory`, `--pids-limit` work without extra setup | n/a | n/a |
| E10 pod (`--network none` sandbox + `container:` joiners) | worker `127.0.0.1:8000` CONNECTED (service in the pod); 1.1.1.1:443, example.com, `host.docker.internal`, `host.lima.internal`, the VM gateway `192.168.5.2` (= macOS host), the Mac's LAN address, `172.17.0.1`: all FAIL; interfaces `lo` only, `/proc/net/route` header only; `ip_unprivileged_port_start=0`; `PortBindings={}`, joiner `NetworkMode=container:<full sandbox id>` | identical | identical |
| **positive control** (default bridge, same image, a listener on the **macOS host** 0.0.0.0:18195) | `192.168.5.2:18195`, `<Mac LAN ip>:18195`, `host.docker.internal:18195` CONNECTED, 1.1.1.1:443 CONNECTED | identical | (Desktop: `host.docker.internal`) |
| `--internal` network worker (E9 gateway finding) | Mac listener unreachable; a listener in the **VM** (`0.0.0.0:18196`) **not** reachable at the network gateway 172.18.0.1 (`nc` rc=1; the rootless daemon's bridge lives in rootlesskit's own netns) | **reachable** (`nc` rc=0): same as E9 on dind, and `--network none` rc=1 | rootful = E9 |
| A3 PostgreSQL in the pod, `--user 70:70 --cap-drop ALL`, no cap-add, no published port | ready in 2.2 s, `create table`/`insert 100`/`count=100` from a uid 10001 worker; inspect: `User=70:70 CapAdd=[] PortBindings={}`; `docker port` empty; anonymous PGDATA volume removed by `rm -fv` (volume count 0 after) | identical | identical |
| A1 volume workspace (compact): fresh volume `0:0 755`, worker write denied; CHOWN-only root step -> `10001:10001 700`; worker writes `10001:10001 644` | identical | identical | identical |
| leftovers by label after the run | 0 containers, 0 volumes | 0 / 0 (after removing the leftovers of one botched first run, see Limitations) | |

Differences vs Docker Desktop and dind that matter:
1. **Mounts (requirement).** The unmodified `docker`/`docker-rootful` templates include `_default/mounts` = `location: "~"`: the macOS home is mounted **read-only** into the VM (`lima-... on /Users/<user> type virtiofs (ro)`). Observed: `docker run --network none -v /Users/<user>:/h:ro alpine ls /h` listed the Mac home, **including `~/.ssh` and `~/.lima/_config` (the Lima SSH key)**. Anyone able to start a container with a bind mount through the socket (the trusted control plane, a bug in it, or a compromised same-uid process) reads the operator's home. With `limactl start --mount-none` the same command fails: `error while creating mount source path '/Users/<user>': mkdir /Users: permission denied`, and `mount | grep -c virtiofs` = 0. **A WF-008 VM must be created with no mounts** (`mounts: []` / `--mount-none`), and the backend never uses host bind mounts anyway (F7: volumes + `docker cp`).
2. **Published ports leak to the macOS loopback (rootless, default).** `docker run -d -p 127.0.0.1:18081:8000 ...` made `127.0.0.1:18081` reachable **on the Mac** (Lima forwards guest listeners to the host). The pod design cannot publish (`-p` is refused with `container:` networking, E10), but the backend must still assert `PortBindings` empty, and the template's `portForwards` should contain only the socket.
3. **Rootless vs rootful network reach.** Rootless: the daemon's bridge networks live in rootlesskit's netns, so VM-host listeners are not reachable from `--internal` workers (better than E9); rootful: reachable (as E9) so `none`/pod stays the rule. In both, the Mac is reachable from a default-bridge container (positive control), so `unrestricted` remains "no I3 guarantee" and F2's gateway/`host.lima.internal` probes apply to Lima too.
4. **cgroup/limits:** no rootless limitation observed for `--cpus`, `--memory`, `--memory-swap`, `--pids-limit` on this Ubuntu guest because systemd delegates `cpu memory pids` (and `cpuset io`); a guest distro that delegates fewer controllers (e.g. cgroup v1, or without `user@.service` delegation) would silently ignore them (Docker prints a warning): the backend must verify enforcement from `docker inspect` plus the container's own `cgroup` files in a start-up self-test, not trust the flags.
5. **Ports below 1024:** inside the pod no restriction (`ip_unprivileged_port_start=0` in the namespace, as E10). Host-side publishing of a port < 1024 was **not** tested (rootless binds in rootlesskit; the Lima forward would need privileges on macOS); irrelevant for the pod design.
6. **Networking implementation:** rootless uses `gvisor-tap-vsock` here (not slirp4netns/pasta; the template installs rootlesskit with `--net=gvisor-tap-vsock`); throughput/latency not measured.
7. **Image store / digests:** containerd store as Desktop: `Id == RepoDigest` index digest (matches E5's note; the classic-store rule in E9 still applies if a guest uses overlay2 classic).
8. Rootless daemon runs as the guest user (uid 501) with `sudo` available to that user; the rootful daemon is root in the guest. The template's `docker` group/socket exposes it to the guest user either way.

### B3 Architecture (2): control plane inside the VM

A Python 3.14.4 stand-in (`checks.py`, guest `python3 -I`) was copied into the rootless VM with `limactl cp` and run via `limactl shell` against the VM-local socket (`docker -H unix:///run/user/501/docker.sock`; daemon ID `bd100271...`, same daemon). No host path, no forwarded socket, no macOS involvement beyond starting the shell. Results identical to B2: E5 profile and limits enforced, OOMKilled, `nr_throttled=30`, pod loopback-only (the macOS gateway `192.168.5.2:18195` FAIL), PostgreSQL ready in 2.2 s with 100 rows, volume chown step, 0 leftovers.

Trust-boundary comparison:

| | (1) macOS control plane -> Lima docker | (2) control plane + workers inside the VM |
|---|---|---|
| Who can use the daemon | any process of the macOS uid that owns the Lima instance can open `~/.lima/<inst>/sock/docker.sock` (0600, 0700 chain). A same-uid process is root-equivalent in the VM (rootful) or the daemon user (rootless) and, with the default mounts, can read the macOS home through a bind mount (B2 item 1) | the socket exists only in the guest (`/run/user/501/docker.sock`, user-owned, sticky 0770-ish) and nothing is forwarded; but any macOS process of the **same uid** can still `limactl shell`/ssh (key `~/.lima/_config/user` 0600, same uid) as the guest user with **passwordless sudo**, i.e. root in the VM - so (2) does not isolate from the Lima-owning macOS uid either |
| Compromised macOS process of another uid | cannot reach the socket (0600, 0700 `~/.lima`, `~` is 0750); cannot reach the VM | same |
| Compromised macOS process of the Lima-owning uid | full control of control plane **and** workers' daemon, plus the macOS files that uid can read (the control plane itself runs as that uid) | control plane and state are on the VM disk, not on macOS; with `--mount-none` the macOS home is unreachable from the VM, and the macOS process reaches the VM only through ssh as root-equivalent. The operator's repositories and credentials are not visible to the VM unless delivered |
| Worker escape (kernel/runtime bug) | lands in the VM (and, rootless, as the unprivileged daemon uid); the macOS host is behind Virtualization.framework; WF-007 store and credentials resolver live on macOS, outside | lands in the VM where the control plane, WF-007 store and the resolver also live: the escape reaches them |
| Data movement | `docker cp`/volumes through the forwarded socket (works, E11 A) | repositories and credentials must be copied into the VM first (no mounts); another channel to design, and the WF-007 store is on a VM disk |
| Dedicated identity | macOS service uid owns `LIMA_HOME`; OS-enforced separation from the operator | same uid-based separation plus the VM boundary around the control plane; but VM ssh key/`limactl` access is still the owning uid |

Assessment: (1) is the simpler design and keeps the control plane and credentials on macOS; it **requires** `--mount-none` and a dedicated owning uid to be meaningful. (2) moves the WF-007 store and the resolver into the same blast radius as the workers' daemon (a runtime escape reaches them) in exchange for hiding them from other macOS processes; it adds data-shipping work. Neither architecture is isolated from the macOS uid that owns the VM; only a **different macOS uid** (B6) is an OS-enforced boundary.

### B4 Headless / non-interactive operation, restart and recovery

- No TTY: all `limactl create/start/stop/shell/list/cp/delete` ran with stdin `/dev/null`, `--tty=false` (or stdout a pipe) and, for start/stop, under a `setsid` wrapper; **nothing prompted** (the only documented prompt is `sudo` for `autostart --condition=boot`, not run). `limactl start` of a template instance: ~80-90 s to a usable Docker socket on this machine (first boot also provisions Docker from `get.docker.com`; later start 25-45 s).
- `limactl stop`: 6.1 s, exit 0, no prompt. The host socket file is **removed** (`sock/` empty). A docker call against it, timed from Python (timeout 15 s): `rc=1 in 0.01 s: Cannot connect to the Docker daemon at unix:///.../docker.sock. Is the docker daemon running?` - explicit, immediate, no hang.
- After `limactl start`: **daemon ID unchanged** (`bd100271...` before and after; it persists in the data root), guest `boot_id` changed (`7cf37c5f...` -> `671b336d...`), `docker info` `SystemTime` jumps. Named volume **survived** with its file (`data`). Containers: the two containers started without a restart policy are `Exited (255)`; the one with `--restart unless-stopped` was **restarted automatically** by the daemon (`State.StartedAt` after the stop time, `RestartCount=0`, `Up`). `LiveRestoreEnabled=false`; `docker info` still reported `ContainersRunning=3` right after start (stale counter).
- Therefore the **daemon ID alone does not detect a VM/daemon restart** on Lima (it does detect a recreated VM, A4/F5). A WellForge backend should detect "restarted / resources uncertain" from: (a) recorded containers that are `Exited (255)`/not running with `FinishedAt` near the VM stop, (b) any recorded container whose `State.StartedAt` is later than its recorded start (auto-restarted - hence **never use `--restart`** on any pod member, E10), (c) a run-owned sentinel container/volume recorded at run start and re-checked (missing/exited = restart), optionally (d) the guest `boot_id` read through a read-only helper; and then mark the run `failed`/`held` and reconcile by recorded id, never resume.
- Pod members after a VM restart: sandbox and joiners without a restart policy are all `Exited (255)` (E10: a stopped sandbox is never restarted by the backend).
- Not tested: macOS reboot, sleep/wake (Lima stops the VM only if asked; `caffeinate` was holding this Mac awake), `stop --force`, power loss (Lima docs describe recovery of stale `ha.pid`/orphaned driver on the next `start`), `launchd` restart via KeepAlive.

### B5 ARM64 images

All four digest-pinned images pulled by digest into the Lima daemon resolve to **`linux/arm64` (v8)** and `uname -m` inside each (run with `--cap-drop ALL --network none`) printed `aarch64`: `alpine@sha256:d9e853e8...`, `postgres@sha256:f2f98726...`, `alpine/git@sha256:e4b3f906...` (`linux/arm64` manifest), `python@sha256:168d3a5d...`. They run natively in the vz guest (no emulation layer is present: `binfmt_misc` has no qemu/rosetta handler by default). An amd64 variant forced with `--platform linux/amd64 alpine@sha256:d9e853e8...` pulled and failed closed: `exec /bin/uname: exec format error` (twice). Rosetta (`--rosetta`) exists as a Lima option and the docker template documents a CDI device for it; **not tested**. An image with only an amd64 manifest and no `--platform` makes Docker refuse or warn about the platform mismatch; the backend must pin the digest and verify per-platform arm64 (E5: pin the index digest, check the platform manifest) and never ask for amd64 emulation implicitly.

### B6 Dedicated service identity (analysis only; no user created)

What an admin would provision (`_wellforge` style, hidden service account, no login shell/GUI, not in `admin`):
- **Lima ownership:** the user owns `LIMA_HOME` (e.g. `/var/wellforge/lima`, 0700) holding the instance, its SSH key (`_config/user`) and `sock/docker.sock`; `limactl` runs only as that user (via the LaunchDaemon `UserName`, or `sudo -u _wellforge` from a root-owned wrapper). The forwarded socket is then 0600 `_wellforge`; the operator's uid cannot open it. The operator needs no `limactl shell` access to the VM, which removes B3's "same uid can sudo in the VM" path for the operator's processes.
- **Control plane install dir:** root-owned, read-only to the service user (e.g. `/usr/local/libexec/wellforge`, 0755 root:wheel) so a compromised control plane cannot rewrite its own code; **state dir** owned by `_wellforge` 0700 (WF-007 store, run ledgers, per-run dirs); the CLI the operator uses talks to the service over an authenticated local channel (unix socket with `SO_PEERCRED`-style `LOCAL_PEERCRED` check, or file-based request spool) - not designed here.
- **LaunchDaemon:** `UserName=_wellforge`, `RunAtLoad`, `KeepAlive`, `EnvironmentVariables` with an explicit `LIMA_HOME`/`PATH`, no `SessionCreate`/Aqua dependency; Lima's own `autostart --condition=boot --user _wellforge` produces the VM daemon; a second daemon (or the same user's launchd job) runs the control plane after the VM socket exists. Whether Virtualization.framework works for a hidden non-GUI user in a LaunchDaemon: **UNVERIFIED**.
- **No Keychain:** a hidden user has no login keychain unlocked; the credential path must not touch it.
- **Credentials vs "no plaintext credentials persisted" (I2):** compliant options, none tested here: (a) **operator-delivered per run** over the authenticated local channel (value lives only in the service's memory and the stdin hand-off to the container; requires a human or the trusted caller at launch, so it fits "caller supplies grants" but not a credential nobody supplies); (b) a **system keychain item** (`/Library/Keychains/System.keychain` or a service-owned keychain file) readable by `_wellforge` with `SecKeychainSetUserInteractionAllowed(false)`/ACL granting that uid, unlocked by a key stored on the machine - encrypted at rest but the unlock secret is on the same disk, so the protection is access control, not secrecy from root; (c) a **root-owned or service-owned 0600 file** consumed through `fd:`/`env:` sources (plaintext at rest: violates the spirit of I2's non-persistence for the *control plane*, acceptable only if I2 is scoped to "never in repo, store, logs, argv"; maintainer decision); (d) a secret manager command resolver run by the service with a machine credential (moves the persistent secret one level up). The tension is real: any credential available with no human present is stored somewhere the service can read; the choice is between storing it (b/c/d) and requiring a delivering human or trusted caller (a). E8's recommendation (env and fd sources only on the unattended path) stays valid; whatever provisions the `env/fd` value is the open item.
- Other admin provisioning: `sysadminctl`/`dscl` user creation, `/Library/LaunchDaemons` plists, `pmset autorestart`, FileVault decision (B1).

### B7 Docker Desktop compatibility - observed facts only

Re-observed read-only on this Mac: `/var/run/docker.sock -> /Users/<user>/.docker/run/docker.sock` (`lrwxr-xr-x root:daemon`, created 16 Nov 13:29 at boot by the `com.docker.socket` LaunchDaemon); `/Library/LaunchDaemons` holds `com.docker.socket.plist` and `com.docker.vmnetd.plist` only; `com.docker.backend` started `Nov 16 21:29` against boot `13:29:28`, i.e. launched in the GUI session ~8 h after boot, owned by the user. The symlink exists at boot but its target (a socket created by the user-session backend) does not until a login opens Docker Desktop, so before login the path dangles. The engine and VM are user-session processes (A6); survival after logout and cold-start prompts remain unobserved. Docker Desktop therefore cannot be assumed available before login, and the backend must neither depend on it nor on its `desktop-linux` context; Lima exposes the same Docker API over an explicit socket, so the same client code and daemon-trust rule apply to both.

### Compatibility matrix (macOS Apple silicon)

| Capability | Result | Evidence |
|---|---|---|
| Native trusted macOS execution (`host` backend, no container) | **VERIFIED** (runs, no TTY needed; no isolation by design; termination "unverified remainder") | E6 host, E8a A5/A6 |
| Docker-compatible isolated execution: **Docker Desktop** | **VERIFIED** in a logged-in session; **NOT SUPPORTED** as a pre-login/unattended dependency (user-session engine) | E5, E10, E11 A1-A5, A6; B7 |
| Docker-compatible isolated execution: **Lima rootless** (vz, Ubuntu 26.04, Docker 29.10.1) | **VERIFIED** (E5 profile + enforced limits, E10 pod, A3 PostgreSQL, A1 volume) with `--mount-none`; **PARTIAL** as shipped (default template mounts `~`, forwards published ports to macOS loopback) | B2 tables, `b2-rl` |
| Docker-compatible isolated execution: **Lima rootful** | **VERIFIED** (same checks); `--internal` networks reach VM-host listeners (use `none`/pod) | B2, gateway probe |
| Architecture (1) native control plane + Lima workers | **VERIFIED** technically (socket 0600, `-H` explicit, empty `--config`); isolation from the operator uid needs a service uid (UNVERIFIED) | B2, B3 |
| Architecture (2) control plane + workers in the VM | **VERIFIED** technically (in-VM Python stand-in, same results); trust gain over (1) is limited (B3); data shipping not designed | B3 |
| Headless: no TTY | **VERIFIED** (setsid, stdin null, `--tty=false`, nothing prompted, explicit error when VM stopped, 0.01 s) | B4 |
| Headless: no GUI session / before login | **UNVERIFIED** (LaunchDaemon not installed by constraint; run was inside a GUI session, `launchctl managername=Background`) | B1 |
| Dedicated service identity | **UNVERIFIED** (analysis only; mechanism `--user` + `LIMA_HOME` documented by Lima) | B1, B6 |
| Container-runtime restart and recovery | **PARTIAL**: VM stop/start, volumes and daemon ID persist, non-restart containers `Exited (255)`, `--restart` containers come back, socket missing = immediate error; macOS reboot, sleep/wake, power loss, `stop --force` not tested; restart is **not** detectable by daemon ID | B4 |
| Boot-before-login | **UNVERIFIED**; FileVault on makes it moot after unplanned reboot (OS availability gates WellForge) | B1 |
| Non-interactive credential provisioning | **PARTIAL**: `env`/`fd` resolver sources verified on the host (E8b), stdin hand-off verified on Desktop and dind (E3); the same through the Lima forwarded socket not re-run; system keychain / service keychain / `launchd` context **UNVERIFIED**; Keychain unlock is interactive | E3, E8b, B6 |
| ARM64 worker images (digest-pinned) | **VERIFIED** native `aarch64`, no emulation | B5 |
| amd64-only images | **NOT SUPPORTED** by default (`exec format error`, fails closed); Rosetta via `--rosetta` UNVERIFIED | B5 |
| No dependence on Docker Desktop or a specific virtualization product | **PARTIAL**: Docker API is identical on Desktop, Lima and dind; Lima `vz` verified, `qemu` and other drivers not tested | B2, B7 |

### Plan consequences (macOS)

1. macOS isolated execution = Lima (or any Docker-compatible daemon) behind an explicit `unix://` socket owned by the service uid; the existing daemon-trust rule applies unchanged (ID recorded; ownership chain `0600`/`0700`).
2. The VM profile is part of the backend's contract: **no host mounts** (`--mount-none`), no `portForwards` except the docker socket, rootless preferred (no VM-host listener reach from `--internal`, daemon is not root in the guest), `--restart` forbidden, and a start-up self-test (profile, limits enforced from cgroup files, pod loopback-only, `mount` has no virtiofs) before accepting the VM as a backend.
3. "Daemon restarted / resources uncertain" must be derived from recorded-container state (`Exited (255)`, `StartedAt` > recorded start, sentinel), not from the daemon ID.
4. Document honestly: unattended operation before login needs a root-provisioned LaunchDaemon plus a service uid (UNVERIFIED), and is incompatible with FileVault after an unplanned reboot. The shipped fallback is "a logged-in user session with Lima (or Desktop) running".
5. Architecture choice: (1) with a dedicated service uid unless the maintainer wants the store inside the VM (2); neither protects against the uid that owns the VM.

### E11 (part B) Limitations
Rootless networking throughput, host-side ports < 1024, second-pod unreachability (inherited from E10; structurally there is no non-loopback address, not re-run), the E3 stdin bootstrap and the E2 handoff through the Lima socket, Rosetta, `qemu`/`krunkit` VM types, other guest distros, multi-VM concurrency, LaunchAgent/LaunchDaemon behaviour, sleep/wake, reboot, FileVault-on behaviour and macOS user creation were not exercised. One first rootful run was started with an unquoted zsh option string (not split), pulled images on demand and left one container and one volume, which were removed by recorded id; the rerun (`rf2`) is the reported one. Timing figures are from a lightly loaded 24-core machine, indicative only. The guest uid equals the host uid (501) by Lima design.

### E11 (part B) Clean-up record
Instances `wf008-feas-rl`, `wf008-feas-rf`, `wf008-feas-nm` deleted with `limactl delete -f` (disks under `~/.lima/<inst>` gone; `~/.lima` now holds only Lima's `_config` with its SSH key, created by Lima on first use); the macOS test listener (port 18195) killed; `limactl list` empty; Docker Desktop containers/volumes/networks with label `wf008-feas` = 0, volume count 21 as before; `/tmp/wf008-e11b/` deleted. **Left behind, by design or by Lima:** Lima 2.3.0 (`brew`), `~/.lima/_config`, and Lima's image cache `~/Library/Caches/lima` (3.4 GB: the Ubuntu cloud image; remove with `limactl prune` if wanted). No sudo, LaunchAgent, LaunchDaemon, user or Docker Desktop setting was touched.

## E12 Quiescence by name tombstone; archive endpoints

Hypothesis (design-review-3 F3: "no elapsed-time window may establish that a previous Docker mutation has completed"): when a controller's `create` has an
unknown outcome, a verifier establishes that the earlier request can never succeed afterwards by creating a **tombstone** with the same unique nonce name.
Name uniqueness is enforced by the daemon, so a delayed original fails with 409, and a 409 on the tombstone proves the original already won (then inspect it).
After removal by id, delayed start/kill/attach/exec/archive on that id fail with 404.
Result: **the mechanism holds on both daemons for containers (and networks), with four constraints that are requirements, not caveats** (see "Verdict"):
volumes cannot be tombstoned; the tombstone needs the image present locally; a graceful daemon stop is *not* a barrier (SIGKILL / VM stop is); and what is
not proven is a request still unsent/buffered in a frozen client.

### Provenance

| Item | Value |
|---|---|
| Date / host | 2026-12-07, macOS 26.3 Apple silicon; synthetic data; anonymous pulls only (`docker@sha256:788c...a1679` dind, `alpine@sha256:d9e853e8...b6bc`); no login, no push; `--config` empty dir; objects labelled `wf008-feas=1` + `wf008.nonce` |
| Client | Python 3.12 (`python@sha256:5b5fe805...5016`, run with `-I`) `http.client` over `AF_UNIX` **inside a helper container** sharing the dind socket volume; for Lima the host `python3 -I` on `~/.lima/<inst>/sock/docker.sock`. **No docker CLI for any test call** (CLI only to start/restart/kill the dind container) |
| Daemon D1 (classic Linux) | `docker:dind` 29.10.1 (`commit=54cd494`), API **1.57** (min 1.40), `overlay2` classic store, cgroup v2, kernel 6.10.14-linuxkit aarch64 (shared Docker Desktop VM kernel, as E9). Daemon ID `ac763154-24f6-4178-b76f-8d97e3762274` (T1-T6, restart tests); a second, freshly created dind `e2b57bb6-0fa4-435c-b2fa-7c040cdb28ca` for the close-timing sweep. dind listens on a unix socket inside the sandbox container and, by the image's default, also on unpublished tcp 2375 (not used, not published) |
| Daemon D2 (Lima rootless) | instance `wf008-feas-e12-rl`: `limactl create --vm-type=vz --mount-none --cpus 2 --memory 2 template:docker` (rootless), Ubuntu 26.04.1, kernel 7.0.0-38-generic aarch64; Docker Engine 29.10.1, API **1.57** (min 1.40), `overlayfs`/containerd snapshotter, `name=rootless`; daemon ID `a8285245-d9b2-4f03-8f28-0b0e7ed7f0d8` (unchanged across `limactl stop`/`start`) |
| Image | `alpine@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc`, never started except canaries (`sleep`); container config for every test object: `Cmd [true]`, `NetworkMode none`, labels |
| Not touched | Docker Desktop daemon (volume count 21 before and after), the repository, sudo, LaunchDaemons |

### T1 Containers - name tombstone: VERIFIED on D1 and D2

Core sequence (identical on both; ids shortened):
```
POST /containers/create?name=N         -> 201 {"Id":"1313a587..."}
POST /containers/create?name=N         -> 409 {"message":"Conflict. The container name \"/N\" is already in use by container \"1313a587...\". You have to remove (or rename) that container to be able to reuse that name."}
DELETE /containers/1313a587...?force=1&v=1 -> 204 ;  GET /containers/N/json -> 404
POST /containers/create?name=N         -> 201 {"Id":"149fa5a0..."}     # tombstone, different id
POST /containers/create?name=N         -> 409 (".. already in use by container \"149fa5a0...\"")   # the "delayed original"
```
- **Stalled request** (headers + half the JSON body written, name N): while the body is stalled the name is **not reserved** (`GET /containers/N/json` -> 404). Tombstone create -> 201. Completing the original body afterwards -> **`HTTP/1.1 409 Conflict`** (both D1, D2). Control: original completed first -> tombstone 409, inspect 200.
- **Concurrent** original + tombstone, same name, 30 rounds each: exactly one 201 and one 409 every time, never two successes (D1: original won 21, tombstone 9; D2: 18/12).
- **Withheld response** (raw `AF_UNIX` client sends the *complete* request, closes without reading; `close` and `SO_LINGER`-RST variants, 8 trials per daemon): **D1 the daemon still creates the object in 8/8** (visible after <=50 ms; tombstone -> 409). **D2 it does not, in 8/8** (not visible after 2 s; tombstone -> 201), consistent with the disconnect cancelling the request context while the (slower, ~16 ms measured) create is still in flight; the daemon-side cause was not inspected. A finer sweep, client closes after d ms (full request already written), 8 trials per d, tombstone after 0 or 0.3 s, then wait 3 s and list by the nonce label:

| close after | D1 dind (fresh daemon `e2b57bb6`) | D2 Lima rootless |
|---|---|---|
| 0, 2, 5 ms | original created in 8/8 (tombstone 409; in 4/8 not yet visible to inspect when the tombstone arrived, yet still 409: the name is claimed before the object is visible) | original **not** created 8/8 (tombstone 201) |
| 10 ms | 8/8 created (3 still invisible to inspect at tombstone time) | 2 not created (tombstone 201), 6 created (tombstone 409; 2 already visible, 4 still invisible at tombstone time) |
| 20 ms | 8/8 created | 8/8 created (tombstone 409; 6 visible, 2 still invisible at tombstone time) |
| >= 50 ms | 8/8 created | 8/8 created |
In **every** one of the 112 trials exactly one object carried the nonce after 3 s, and **no original ever appeared after a successful tombstone (0/112)**. A 409 on the tombstone while inspect still said 404 (D1 4/8 at 0-5 ms; D2 a few at 10-20 ms) means *inspect-by-name is not a safe existence check; the tombstone create itself is the check* (201 = original is dead, 409 = original exists, take the id from the 409 body or list by the nonce label).

### T2 Volumes - NOT tombstone-able (as E11-A4); a container tombstone still blocks the worker

```
POST /volumes/create {Name:N, Labels:{who:first}}                    -> 201
POST /volumes/create {Name:N, Labels:{who:second-tombstone}}         -> 201  (same volume returned, original CreatedAt/labels)
POST /volumes/create {Name:N, Driver:local, DriverOpts:{type:tmpfs,device:tmpfs}} -> 201  (same volume; options ignored, labels after 3 creates: who=first, Options=None)
```
Both daemons identical. A second `volume create` never 409s, so a volume name cannot be tombstoned and a delayed original volume create can always succeed. Containment: container M (the worker's name) tombstoned first; a worker create naming M and `Binds:[N:/v]` -> **409**; a worker with another name binding N -> 201 and `DELETE /volumes/N` -> **409** while any container (even `created`) references it, 204 after removal. Delayed `volume create` after the volume was removed -> 201 with a fresh **empty** volume named N (`CreatedAt` new) which nobody uses: at most an empty orphan with our nonce name, removed by label at clean-up. Consequence: the worker volume name must carry the run nonce, labels must be re-checked after any "create", and a volume is never trusted because it exists (it may be someone else's with our labels ignored).

### T3 Networks - names are unique on 29.10.1 (API min 1.40): tombstone-able

`POST /networks/create` twice with the same name: 201 then **409 `network with name N already exists`**, also with `"CheckDuplicate": false` and on `/v1.43/`; `/v1.30/` is rejected outright (`400 client version 1.30 is too old. Minimum supported API version is 1.40`). Same on D1 and D2. Pre-25 daemons that honour `CheckDuplicate=false` (allowing duplicate names) are out of reach here (min API 1.40 and 29.10.1 only): not tested, so the rule is "require the daemon's `MinAPIVersion >= 1.40` / duplicate rejection observed by a probe at start" and prefer container-only designs (run-local pod networks are `--network none` + `container:` joiners per E10, no named networks).

### T4 Container-scoped delayed operations after verified removal: 404 everywhere

After `DELETE ?force=1&v=1` and `inspect -> 404`, on D1 and D2 (running container with a created exec instance before removal): `start`, `kill` (`cannot kill container: <id>: No such container`), `stop`, `restart`, `pause`, `unpause`, `attach` (plain-text 404), `exec` create, `PUT /archive`, `GET /archive`, `HEAD /archive`, `wait`, `rename`, `update`, `logs`, `export`, `resize`, `top`, `DELETE`, `POST /exec/<old exec id>/start` and `GET /exec/<old id>/json` -> **404 in all 21 cases** (`{"message":"No such container: <id>"}`, 12-char prefix also 404). Race: 25 rounds of concurrent start + kill + exec + forced DELETE on a created container, then a late `start`: the container was gone after every round and every late op was 404 (0/25 survivors, 0 leftovers) on both daemons. Re-creating the same *name* gives a **different id** (64 hex random; `tombstone id != original id` in every case); an id is not reusable, so "ops by id after removal" are inert. Caveat: a delayed request addressed by **name** (not by id) resolves to whatever holds the name, i.e. to the tombstone; it is therefore created with `Cmd [true]`, `--network none`, no mounts, no caps, so a stray `start` by name runs `true` and nothing else (name-addressed start not separately tested; Engine name resolution). The controller must always address by id after the first response (or the 409 body).

### T5 Tombstone footprint and daemon restart

Footprint of a `created` (never started) container: `State {Status:created, Pid:0, StartedAt/FinishedAt:0001-01-01}`, no process (`top -> 409 not running`); `SizeRw 0` (D1 overlay2) / `4096` (D2 containerd); `/info` `Containers +1, ContainersStopped +1, ContainersRunning +0`. Cost: create **10.9 ms** (D1) / **15.7 ms** (D2) each, 200 containers 2.2 s / 3.1 s; `system/df`: 0 B / 823 kB for 201 (D2); removal 1.3 ms / 4.5 ms each. A dozen tombstones per run is negligible; hundreds are cheap but visible in `docker ps -a`.

Restart experiments: helper `pre` creates A (created, never started, volume bound), B and C (running `sleep 1000`, PID 1 ignores SIGTERM), starts an in-flight `POST /containers/C/stop?t=120` and a **stalled create** (headers + half body, name S), then the daemon is restarted:

| | D1 graceful `docker restart -t 60` (dockerd SIGTERM) | D1 `docker kill` (SIGKILL) + start | D2 `limactl stop` + `start` |
|---|---|---|---|
| in-flight `stop?t=120` | **completed `204` after 10 s** (daemon stopped the containers during its drain) | `RemoteDisconnected('Remote end closed connection without response')` | same RemoteDisconnected (~1 s after stop began) |
| stalled create, rest of body sent after the restart began | **`HTTP/1.1 201 Created`** received at +10.1 s, i.e. the old daemon process finished the request during shutdown; the object **persisted** (name S exists after restart -> 200; tombstone -> 409) | `BrokenPipe`; **no object**; name S tombstone -> 201 | `BrokenPipe`; no object; tombstone -> 201 |
| A (created, never started) | survives, same id, `created`, name still reserved (tombstone -> 409), `start` -> 204 and archive GET -> 200 afterwards | same | same |
| B, C (running) | `Exited (137)` (SIGKILL after the stop timeout) | `Exited (255)` | `Exited (255)` |
| daemon ID | unchanged | unchanged | unchanged |
| `/info` change | `SystemTime`, `NGoroutines`, `NFd`, `Containers` count; **no restart counter** | same | same |

Findings: (1) **a graceful daemon stop is not a barrier**: requests already connected (even half-sent) can still execute until the process exits; only the **process death** (SIGKILL, VM stop) kills connections, and then an in-flight/stalled create does not happen. So "after the daemon restarted" is not by itself proof; the proof is the tombstone, or the observed end of the old process. (2) A restart is observable only indirectly: a running **canary** container (B/C) turns `Exited (137|255)` with `FinishedAt` after its recorded start; the daemon ID does not change on either daemon. (3) After a restart, no delayed execution of an *old connection's* request was observable (D1 SIGKILL, D2): the old sockets are dead, the new daemon accepts only new connections. Whether a client that was frozen before sending (or a library that reconnects and replays) can still issue the request is exactly what the tombstone covers and is not otherwise bounded.
Retention options: (a) keep each tombstone until the owning run's reconciliation ends, i.e. until the originating controller is proven dead (fenced) AND its pending request is either tombstone-resolved or older than a boot-epoch change; (b) epoch policy: record a canary id per daemon boot (label `wf008.epoch`); when the canary shows `Exited` with `FinishedAt` > recorded start, the epoch changed, all old **connections** are dead, and tombstones whose issuing controller is also fenced can be removed (cost of keeping is ~0, so "remove only after the run is terminal" is the safe default). An epoch change alone does **not** retire tombstones that guard a client which was frozen and may still send (not covered by anything the daemon can tell).

### T6 Archive endpoints for provisioning/handoff: FEASIBLE with a mandatory client-side tar policy

On a **created, never started** container with a named volume at `/v` (state stayed `created`), D1 and D2:
- `PUT /containers/{id}/archive?path=/v` (tar body) -> 200 and files land in the volume; `GET /containers/{id}/archive?path=/v` -> tar stream (`v/`, `v/in/file.txt`, ...) plus `X-Docker-Container-Path-Stat` (base64 JSON `{name,size,mode,mtime,linkTarget}`); `HEAD` returns the stat only. 20 MiB tar PUT in 20 ms (D1) / 70 ms (D2): **no daemon-side size limit observed**, so the client must bound size and entry count itself (E11-A already uses this path for input; the named volume survives the container).
- Read-only controls: `ReadonlyRootfs` container: `PUT /etc` -> 400 `container rootfs is marked read-only`, `PUT` into the rw volume -> 200; `:ro` volume mount -> 400 `mounted volume is marked read-only`; target path a file -> 400 `extraction point is not a directory`; missing path -> 404.
- **GET returns symlinks and hardlinks as such**, never followed: `in/link-abs -> /etc/passwd` (type SYMTYPE, linkname `/etc/passwd`, size 0), `link-dir -> /etc`, `link-rel -> ../../../../etc/shadow`, hardlink `v/in/hard` (LNKTYPE, linkname `v/in/file.txt`). `GET ...?path=/v/in/link-abs` returns the **link itself** (one SYMTYPE member; the stat header carries `linkTarget`), not the target.
- **PUT with hostile entries** (one tar per case; probe by GET afterwards):

| tar entry | D1 dind | D2 Lima rootless |
|---|---|---|
| `../escape1.txt`, `a/../../escape2.txt` | **500 `invalid entry name "../escape1.txt"`**; nothing outside `/v` | same |
| earlier good entry + later `../bad.txt` in the same tar | 500, but the good entry **is already extracted** (`/v/good1.txt` exists): the PUT is **not atomic** | same |
| absolute name `/abs1.txt` | 200, **rebased inside the target**: lands at `/v/abs1.txt`, not at `/abs1.txt` | same |
| `sl -> /etc` then `sl/pwn.txt` in one tar | 200; file lands at **`/v/etc/pwn.txt`** (symlink target resolved relative to the extraction root), nothing in the container's `/etc` | same |
| `sl2 -> ../..` then `sl2/pwn2.txt` | 500 `statat sl2: path escapes from parent`; nothing written outside | same |
| hardlink to `/etc/passwd` / to a missing name | 404 `Could not find the file /v in container ...` (**misleading message**, nothing created, `/v` unchanged) | same |
| hardlink to `../../etc/passwd` | 500 `invalid hardlink target` | same |
| setuid file (0o4755), uid/gid 12345:54321 | accepted; **mode 4755 and arbitrary uid/gid preserved** | accepted, preserved |
| char device `1:3`, fifo | accepted (D1; the volume then holds a device node) | **500 `operation not permitted`** (rootless cannot mknod) |
| PUT whose **`path` is itself a symlink inside the volume** (`path=/v/in/link-dir`, link -> `/etc`) | 200; resolved in the **container root**: file written to the container's **`/etc`** (read back with GET `/etc/e12-through-symlink.txt`), i.e. out of the volume, inside the container rw layer | same |

  Consequences for the plan: the controller must (1) pass a `path` it chose and that is the exact mount point (never worker-derived, and `HEAD` it first: `linkTarget` must be empty) - a symlink component in `path` redirects the extraction to the container root; (2) build the tar itself and reject, on the way out and on the way back in (own `tarfile` reader, `filter='data'`-style), every entry that is not a regular file or directory, absolute or `..` names, links, special files, setuid/setgid bits, and ownership other than the intended uid; (3) enforce byte/entry/depth caps (the daemon has none); (4) treat a non-2xx PUT as **partial** (not atomic): re-provision into a fresh volume, never retry in place; (5) the symlink handling of `GET` means the host-side consumer must never extract a handed-off tar with a naive extractor (E2's handoff already requires this). The daemon's own extraction is confined to the volume for `..`, absolute names, symlink chains and hardlinks in all 8 hostile cases; the only escape found is the `path` parameter itself.

### Verdict per daemon

| Claim | D1 classic dind (overlay2, 29.10.1) | D2 Lima rootless (containerd, 29.10.1) |
|---|---|---|
| Container name tombstone: unknown-outcome create is resolved by tombstone (201 = original dead forever, 409 = original won) | **VERIFIED** (8 withheld variants, 56 close-timing trials, 30 races, stalled body) | **VERIFIED** (same; plus the client-cancel behaviour is a second reason the original may die) |
| Same-name delayed original after tombstone removal: 409 | **VERIFIED** (the tombstone must exist at that moment; a *removed* tombstone no longer blocks a still-pending original) | **VERIFIED** (same) |
| After removal by id: delayed start/kill/attach/exec/archive/... -> 404 | **VERIFIED** (21 ops + 25 race rounds) | **VERIFIED** |
| Volume create tombstone | **NOT POSSIBLE** (idempotent create), contained by container tombstone + nonce name + label check | same |
| Network name tombstone | **VERIFIED** (409 on duplicates, API >= 1.40) | **VERIFIED** |
| Created-not-started tombstone survives restart | **VERIFIED** (graceful, SIGKILL) | **VERIFIED** (VM stop/start) |
| Daemon restart is a barrier | **PARTIAL**: graceful stop is *not* (request completed in the drain window); SIGKILL **is** for connected requests | **PARTIAL**: VM stop kills connections (barrier for connected requests) |
| Archive PUT/GET on created container with volume | **VERIFIED**, hostile-entry handling as tabulated; special files accepted | **VERIFIED**; special files rejected (rootless) |

### What this does NOT prove (limitations)
- A request that is still **unsent or buffered in the kernel socket buffer of a frozen client** (SIGSTOPped, suspended VM, or a library that reconnects and replays after resume). The experiment shows the name tombstone defeats it **if the tombstone still exists when it finally arrives**, but nothing here bounds *when* that is; the tombstone therefore must live until the issuing controller is fenced/proven dead (a lease/kill protocol is outside Docker). Not tested: SIGSTOP of a client with a half-written request.
- **Daemon-internal queues**: no way to observe them; the experiments only show the effect (unique name -> 409), not that no internal goroutine is mid-way. Only the 56+56 timing trials and 30 races bound this empirically; not a proof.
- **A removed tombstone** re-opens the name: removal is only safe once no pending original can exist (fenced controller); a tombstone with a nonce that is never reused makes this moot; the controller must never reuse a nonce.
- Name-addressed delayed ops reach the tombstone (inert by construction, not separately tested). Docker Desktop's daemon, Lima rootful, Docker < 29, older API versions (< 1.40 unsupported by these daemons), the containerd store under dind, Swarm, user namespace remapping, multiple clients sharing the daemon: not tested. D1 shares the Docker Desktop VM kernel (E9 caveat).
- Tombstone create requires the **image to be present locally**: on a fresh dind the tombstone create returned **404** (`No such image`) and therefore reserved nothing (an earlier sweep run in this experiment recorded 56 "tombstone_404" results until the image was pulled). A verifier must treat anything other than 201/409 on the tombstone as "NOT established", and use an image the controller has just pinned/inspected.
- Close-timing results depend on the daemon's create latency (D2 10-20 ms, D1 sub-millisecond-to-few ms); thresholds are not portable and must not be encoded.
- Lima VM stop was ACPI; power-loss/`stop --force` and macOS sleep/wake not run (inherited from E11-B).

### E12 Clean-up record
dind containers (`wf008-feas-e12-dind` x2 incarnations, helper `wf008-feas-e12-pre`) removed; volumes `wf008-feas-e12-sock/-data/-state` removed (and their ids: all other test objects lived inside the throw-away daemons and were also removed by label before teardown: leftover counts 0/0/0 at each clean-up); Lima instance `wf008-feas-e12-rl` deleted (`limactl delete -f`; `~/.lima` holds only `_config`); `docker volume ls | wc -l` = 21 (same as before); no containers/networks with `wf008-feas=1`; no process of the experiment left; host scratch directory `/tmp/wf008-e12` (scripts and raw logs) deleted after this section was written. Nothing written in the repository except this section; nothing committed.
