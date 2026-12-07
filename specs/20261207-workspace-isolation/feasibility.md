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
