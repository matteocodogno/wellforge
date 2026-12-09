# Worker isolation: macOS Lima rootless verification checklist

WF-008 (`specs/20261207-workspace-isolation`, T14; plan §4, §14 row L; AC-10.13, AC-12.5). The autonomous reference runtime on a Mac
(Apple Silicon: Mac Studio, Mac mini) is a **Lima** VM (`vz`) running a **rootless** Docker daemon, with **no host mounts** and **only the Docker
socket forwarded**. CI cannot run a macOS VM, so this checklist is the macOS half of the real-Docker verification: it is run **per release** on a
Mac, and its result is recorded in the section "Recorded runs" below. Linux (rootful and rootless) is the mandatory CI job pair
(`forgeworker-docker-rootful`, `forgeworker-docker-rootless` in `.github/workflows/ci.yml`), both 193 passed / 0 failed in CI run 48285329759 (rootless Docker 29.10.1, rootful Docker 28.0.4). No CI run exists for macOS.

Docker Desktop is a **development-only** runtime (plan §4): it is never an autonomous profile and a Desktop run proves nothing about the reference.

## What the checklist runs

The same real-daemon suite as CI, `wellforge-plugin/scripts/tests/forgeworker-docker.test.py`, against the instance's forwarded socket, plus the
Lima-only items the suite cannot see (static instance configuration, absence of host mounts inside the guest, VM stop/start barriers). The suite
builds the test worker image itself (setup only: provisioning is WF-008B; WellForge's product code never builds or pulls), prints its
provenance, and fails (never skips) with `WF_REQUIRE_DOCKER=1` when anything it needs is missing.

## Preconditions

- Apple Silicon Mac, macOS 26 or later; Lima >= 2.2 (`limactl --version`); the `docker` CLI with the `buildx` plugin on `PATH` (client only: the
  daemon is the VM's); `git`; a Python >= 3.13 whose SQLite is >= 3.51.3 (`python3 -c 'import sqlite3; print(sqlite3.sqlite_version)'`).
- No other Lima instance is touched: this checklist creates one dedicated instance and deletes it at the end. Use the instance name below.
- The repository at the release commit; the venv or `uv run --managed-python --python 3.13` as the CI jobs use. Bytecode writing stays **on**
  (`PYTHONDONTWRITEBYTECODE` unset; the suite fails if it is set).

## Procedure

```sh
export WF_LIMA=wf-checklist                       # a dedicated instance
# 1. create: rootless Docker (template docker), vz, NO host mounts, the socket is the only forward (every other guest port is ignored)
limactl create --name "$WF_LIMA" --vm-type vz --mount-none --tty=false --cpus 4 --memory 6 --disk 40 \
  --set '.portForwards += [{"guestPortRange":[1,65535],"ignore":true}]' template:docker
limactl start "$WF_LIMA" --tty=false
export WF_SOCK="$HOME/.lima/$WF_LIMA/sock/docker.sock"
```

**L1 static configuration (AC-5.8).** Read the instance configuration, do not trust the flags you typed:

```sh
limactl list --format json "$WF_LIMA" | python3 -c '
import json,sys; c=json.loads(sys.stdin.readline())["config"]
assert c["vmType"]=="vz" and not c.get("mounts"), (c["vmType"], c.get("mounts"))
pf=c["portForwards"]; assert pf[0].get("guestSocket") and pf[0].get("hostSocket","").endswith("/sock/docker.sock")
assert pf[-1].get("ignore") is True and pf[-1]["guestPortRange"]==[1,65535]
print("ok: vz, no mounts, socket forward first, every other port ignored")'
```

**L2 no host filesystem inside the guest (plan §14 I3 "Lima home bind attempt").**

```sh
limactl shell "$WF_LIMA" -- sh -c 'mount | grep -cE "virtiofs|9p|sshfs|reverse-sshfs"; ls /Users 2>&1; id -u'
# expected: 0 (no host mount of any kind), "No such file or directory" for /Users, a non-root uid (rootless)
```

**L3 the suite, mandatory, against the forwarded socket.** The Lima forwarded socket is mode `0600` (owner only), which the library's endpoint
check accepts; its peer is the Lima host agent (`limactl`), recorded by the suite exactly as the kernel reports it.

```sh
WF_REQUIRE_DOCKER=1 WF_DOCKER_SOCKET="$WF_SOCK" WF_DOCKER_PROFILE=lima-rootless \
WF_DOCKER_LABEL="macOS Lima rootless, $(sw_vers -productVersion)" WF_DOCKER_BARRIERS=1 \
WF_DOCKER_RESTART_CMD="limactl shell $WF_LIMA -- systemctl --user restart docker" \
WF_DOCKER_KILL_CMD="limactl stop --force $WF_LIMA; limactl start $WF_LIMA --tty=false" \
  .venv/bin/python wellforge-plugin/scripts/tests/forgeworker-docker.test.py
```

The restart commands are the barrier section (plan §8.7): a graceful stop must leave the epoch canary exited with code **137**, a VM stop with
**255**, the daemon id unchanged, `daemon_epoch` changed (the plan's assumption "UNVERIFIED until T14").

**L4 cleanup.**

```sh
limactl stop "$WF_LIMA"; limactl delete --force "$WF_LIMA"; limactl list           # the instance is gone
docker --host "unix://$WF_SOCK" ps -a 2>&1 | head -1                               # the socket is gone with it
```

## Provenance to record (one row per run)

| Field | Where it comes from |
|---|---|
| Date, release commit, who ran it | `git rev-parse HEAD` |
| macOS version, arch | `sw_vers`, `uname -m` |
| Lima version, vmType, guest OS and kernel | `limactl --version`, instance config, `uname -r` in the guest |
| Docker version, API version, rootless, storage driver, cgroup version, daemon id | printed by the suite (`# provenance`) |
| Socket peer identity (uid, exe) as the kernel reports it | printed by the suite (`socket peer (kernel)`) |
| Worker image id and provenance (base digest, package pins) | printed by the suite |
| Python, SQLite, `PYTHONDONTWRITEBYTECODE` | printed by the suite |
| L1, L2, L3 (passed/failed counts), L4 | this procedure |

## Pass criteria

L1 and L2 as expected; the suite exits 0 with `WF_REQUIRE_DOCKER=1`, **including** the barrier section (a section that did not run is a failure of
the checklist); the instance is deleted and `limactl list` shows no instance of the checklist. A pass is recorded below with the provenance row; a
failure is recorded with the output and blocks the release.

## Recorded runs

### 2026-12-09, development Mac (first execution, T14)

Executed on the maintainer's Mac Studio with the instance named `wf-t14` (the procedure above with that name) at repository revision `cd1ffc8` plus the
T14 working tree; the instance was stopped and deleted afterwards (L4 below).

| Field | Value |
|---|---|
| Host | macOS 26.3, arm64 (Darwin 25.3.0); Python 3.13.18; SQLite 3.54.1; `PYTHONDONTWRITEBYTECODE` unset, `sys.dont_write_bytecode=False` |
| Lima / VM | Lima 2.3.0, `vmType: vz`, 4 CPUs, 6 GiB, 40 GiB disk, `mounts: null` (`--mount-none`), template `docker` (rootless Docker) |
| Guest | Ubuntu 26.04.1 LTS, kernel 7.0.0-38-generic, cgroup v2 with the `systemd` driver (delegated), guest user uid 501 (rootless) |
| Docker | 29.10.1, API 1.57 (min 1.40), runc 1.5.3, containerd v2.4.2, storage driver `overlayfs` (containerd snapshotter), security `seccomp,rootless,cgroupns`, daemon id `17da95af-a2ad-4e2f-8e5f-17dc06075fbb` |
| Socket peer (kernel) | uid 501, exe `/opt/homebrew/Cellar/lima/2.3.0/bin/limactl` (the Lima host agent), socket owner uid 501, mode `0600`; the recorded allowlist is `[{uid: 501, exe: .../limactl}]` and held across a VM stop/start (the pid changed, the executable did not) |
| Worker image | `sha256:35930035eb7360b83682c9003fc06928cb881150d8cf6b66e9fd18e6c41152eb`, `Config.User` 10001:10001, base `sha256:5b5fe805...ec15016`, packages `ca-certificates=20250419+deb13u1`, `git=1:2.47.3-0+deb13u1` (built by the suite with BuildKit) |
| L1 static configuration | passed: `vz`, no mounts, socket forward first, every other guest port ignored |
| L2 no host filesystem in the guest | passed: 0 virtiofs/9p/sshfs mounts, `/Users` absent, non-root uid |
| L3 the suite (`WF_REQUIRE_DOCKER=1`, barriers on) | **193 passed, 0 failed**; barrier section ran: graceful `systemctl --user restart docker` left the epoch canary `Exited (137)`, `limactl stop --force` + `start` left it `Exited (255)`; daemon id unchanged, `daemon_epoch` changed, starts from the old epoch refused (`epoch_changed`) |
| L4 cleanup | `limactl stop wf-t14` and `limactl delete --force wf-t14`; `limactl list` showed no instance afterwards |

What the real runtime changed in the library (three judge facts, a volume ownership check and a stuck output reader) is recorded in the T14 report and decisions of
`specs/20261207-workspace-isolation`. Nothing in this run relaxed an OS security setting.
