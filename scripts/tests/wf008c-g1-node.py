#!/usr/bin/env python3
"""WF-008C window G1: read-only observations on the INSTALLED protected guest node (integration.md §2.3; the runbook is
specs/20261211-controlled-egress/g1/RUNBOOK.md). Run by g1-guest.sh as guest root, with the guest's own `/usr/bin/python3
-I`. It changes nothing: it reads /proc, files and journald, and prints `G1-EVIDENCE <scenario> <result> <detail>` lines.

Subcommands:
  netdriver --uid N           5.1: the rootlesskit command line of the service identity's runtime (`--net`, `--port-driver`,
                              `--disable-host-loopback`, `--mtu`) and the slirp4netns / pasta command line. FAIL unless host
                              loopback is disabled.
  a20 --uid N --gid N         an independent /proc reader (the forgenode-linux-e2e reader, condensed): every process of the
                              node unit, the account's user manager, or holding one of the account's ids, classified host /
                              user namespace; FAIL on any process outside the rules or a missing node/user manager/runtime.
  leaks --label L PATH...     K7: reads ONE secret from stdin (never argv, never printed), derives its aligned encodings (raw,
                              base64, base64url without padding, lower hex) and counts occurrences in every regular file under
                              each PATH, in journald (`--journal`) and in every live process's argv and environment (`--proc`).
                              Prints counts only. FAIL on any hit. The value is dropped before the process exits.
  k3 --expected HEX --out FILE [--seconds N] [--interval S] [--stop-file F] [--parent PID] -- DOCKER...
                              K3 (round 13, §7.44): reads ONE secret from stdin like `leaks`. Until the stop file exists (or N
                              seconds), samples every live container of the node daemon (DOCKER... is the node's docker CLI):
                              each container's processes (those in its init's PID namespace), and in each process's environment
                              the probe's own test (an entry NAME=VALUE with sha256(VALUE) == the trusted expected digest, as
                              `forgeworker.digest_probe` does in-worker), plus the value's aligned encodings in its environment and
                              argv. Writes a per-container summary to FILE: labels, ticks, processes, present-by-digest and
                              encoding hit counts. Never the value, a digest of it, or any environment content. It also
                              stops when the driver's phase (--parent) is gone, so a failed phase never leaves it running.
  k3judge --summary FILE --granted FACTS --ungranted FACTS
                              K3 verdicts from that summary and both runs' facts (wf008c-node-run.py facts): the value present
                              in the granted run's execute (and, if sampled, review) worker; absent from every other container
                              (relay, forwarder, sandbox, gate attempts, history verifiers, the ungranted concurrent run); each
                              of those kinds sampled at least once; the ungranted run sampled while the granted worker was live.
  Round 13 (§7.44, QE corrections 9 and 12): `k3 --name SLOT` also records, per container, the probe's OWN verdict for
  that name (`probe_result`, the test `forgeworker.digest_probe.PROBE` runs in-worker, applied host-side; equivalence is
  a unit test); `k3judge --refused FACTS` adds the controlled-egress run without a record (C) to the `network: none`
  run without a record (B): both must be refused before any harness worker launches, and their gate workers and history
  verifiers, live while the granted worker holds the value, sampled absent. The ungranted concurrent HARNESS worker
  is `k3dualjudge --summary FILE --granted FACTS --ungranted FACTS` (phase k3dual): the value in the granted claude-code
  worker (named test match), absent from the ungranted probe-less synthetic harness worker sampled while the granted one
  was live, absent elsewhere; the granted relay allowed nothing; the ungranted run consumed nothing. `leaks --exclude PREFIX` (deliberate placements, reported) and `--exempt-env-pidns PID`
  (the granted worker's own environment, counted apart as the live search's positive control).
  inotify --out FILE [--stop-file F] [--parent PID] PATH...
                              K6c: records every open/read of the watched credential sources (names only) until stopped.
  inotifyjudge --doc FILE --control-before T --t0 T --t1 T [--require PATH]...
                              K6c verdicts: positive control seen before T, no event inside [t0, t1].
Exit status: 0 all PASS/OBSERVED, 1 any FAIL, 2 usage.
"""
import hashlib
import json
import time
import argparse
import base64
import os
import re
import subprocess
import sys

FAILS = []


def ev(scenario, result, detail):
    print("G1-EVIDENCE %s %s %s" % (scenario, result, " ".join(str(detail).split())), flush=True)
    if result == "FAIL":
        FAILS.append(scenario)


def _cmdline(pid):
    try:
        with open("/proc/%s/cmdline" % pid, "rb") as f:
            return [a.decode("utf-8", "replace") for a in f.read().split(b"\0") if a]
    except OSError:
        return None


def _status(pid):
    try:
        with open("/proc/%s/status" % pid) as f:
            return dict(line.partition(":")[::2] for line in f.read().splitlines())
    except OSError:
        return None


def _pids():
    return sorted((d for d in os.listdir("/proc") if d.isdigit()), key=int)


# ── 5.1 network driver ───────────────────────────────────────────────────────────────────────────
def netdriver(uid):
    found = False
    for pid in _pids():
        st, argv = _status(pid), _cmdline(pid)
        if not st or not argv or int(st.get("Uid", "-1 0").split()[0]) != uid:
            continue
        name = os.path.basename(argv[0])
        if name == "rootlesskit":
            found = True
            flags = {}
            for a in argv[1:]:
                if not a.startswith("--"):
                    break
                k, _, v = a.partition("=")
                flags[k] = v if v else True
            want = {k: flags.get(k) for k in ("--net", "--port-driver", "--disable-host-loopback", "--mtu", "--copy-up")}
            ev("5.1", "OBSERVED", "rootlesskit pid %s flags %s" % (pid, sorted("%s=%s" % kv for kv in want.items())))
            ev("5.1", "PASS" if flags.get("--disable-host-loopback") is True else "FAIL",
               "host loopback disabled in rootlesskit: %s" % (flags.get("--disable-host-loopback") is True))
        elif name in ("slirp4netns", "pasta", "pasta.avx2"):
            ev("5.1", "OBSERVED", "%s pid %s argv %s" % (name, pid, argv[1:]))
    if not found:
        ev("5.1", "FAIL", "no rootlesskit process of uid %d" % uid)


# ── A20 independent reader ───────────────────────────────────────────────────────────────────────
def _ranges(path, uid, reserved):
    out = []
    with open(path) as f:
        for line in f:
            p = line.strip().split(":")
            if len(p) == 3 and p[0] in ("wellforge", str(uid)):
                s, n = int(p[1]), int(p[2])
                if n < 1 or s < 100000 or s + n > 4294967295 or s <= reserved < s + n:
                    raise SystemExit("unsafe subordinate range in %s" % path)
                out.append((s, n))
    return out


def a20(uid, gid):
    su, sg = _ranges("/etc/subuid", uid, uid), _ranges("/etc/subgid", uid, gid)

    def inr(v, one, rs):
        return v == one or any(s <= v < s + n for s, n in rs)

    node, ucg = "/system.slice/wellforge-node.service", "/user.slice/user-%d.slice/user@%d.service" % (uid, uid)

    def under(cg, p):
        return cg == p or cg.startswith(p + "/")

    bad, names, n = [], set(), 0
    for pid in _pids():
        try:
            st = _status(pid)
            with open("/proc/%s/cgroup" % pid) as f:
                cg = [line[3:] for line in f.read().splitlines() if line.startswith("0::")][0]
            with open("/proc/%s/uid_map" % pid) as f:
                um = [tuple(map(int, x.split())) for x in f.read().splitlines() if x.strip()]
            with open("/proc/%s/gid_map" % pid) as f:
                gm = [tuple(map(int, x.split())) for x in f.read().splitlines() if x.strip()]
        except (OSError, IndexError):
            continue
        if not st:
            continue
        uids, gids = list(map(int, st["Uid"].split())), list(map(int, st["Gid"].split()))
        groups = sorted(map(int, st["Groups"].split()))
        capprm, capeff = int(st["CapPrm"].strip(), 16), int(st["CapEff"].strip(), 16)
        host = um == [(0, 0, 4294967295)] and gm == [(0, 0, 4294967295)]
        if not (under(cg, node) or under(cg, ucg) or any(inr(v, uid, su) for v in uids)
                or any(inr(v, gid, sg) for v in gids + groups)):
            continue
        n += 1
        name = st["Name"].strip()
        if host:
            ok = ((under(cg, node) or under(cg, ucg)) and uids == [uid] * 4 and gids == [gid] * 4 and set(groups) <= {gid}
                  and capprm == 0 and capeff == 0)
        else:
            maps = (all(c == 1 and o == uid or any(s <= o and o + c <= s + k for s, k in su) for _, o, c in um)
                    and all(c == 1 and o == gid or any(s <= o and o + c <= s + k for s, k in sg) for _, o, c in gm))
            ok = maps and under(cg, ucg) and all(inr(v, uid, su) for v in uids) and all(inr(v, gid, sg) for v in gids + groups)
        if ok:
            names.add("node" if under(cg, node) else "user_manager" if under(cg, ucg + "/init.scope") and name == "systemd"
                      else name)
        else:
            bad.append("%s:%s" % (pid, name))
    missing = [x for x in ("node", "user_manager", "rootlesskit", "dockerd", "containerd") if x not in names]
    ev("A20", "PASS" if not bad and not missing else "FAIL",
       "independent reader: %d in-scope process(es); not ok: %s; missing: %s" % (n, bad or "none", missing or "none"))


# ── K7 leak search ───────────────────────────────────────────────────────────────────────────────
MAX_FILE = 512 * 1024 * 1024


def _needles(value):
    raw = value.encode("utf-8")
    return {"raw": raw, "base64": base64.b64encode(raw), "base64url": base64.urlsafe_b64encode(raw).rstrip(b"="),
            "hex": raw.hex().encode()}


def _count_stream(stream, needles, counts):
    keep = max(len(v) for v in needles.values()) - 1
    tail = b""
    while True:
        chunk = stream.read(1 << 20)
        if not chunk:
            break
        buf = tail + chunk
        for k, v in needles.items():
            # a match fully inside `tail` was counted with the previous chunk
            counts[k] += buf.count(v) - tail.count(v)
        tail = buf[-keep:] if keep else b""


def _excluded(path, excludes):
    return any(path == x or path.startswith(x.rstrip("/") + "/") for x in excludes)


CTL_PYTHON = "/opt/wellforge/python/"
CTL_RELEASES = "/opt/wellforge/releases/"
CTL_SCRATCH = "/var/lib/wellforge/state/scratch/"
CTL_CGROUP = "0::/system.slice/wellforge-node.service"


def controller_binding(proc_root, pid, ctl, needles):
    """Round 13, K7 as amended by the operator (2026-12-20): the ONE process besides the granted worker that may hold the
    value is the granted attempt's own trusted controller, which the supervisor hands exactly that attempt's `env:` slots
    (forgesched/supervisor.py vault_environ). -> (ok, reasons). `ctl`: attempt, slot, uid, ppid, and the trusted roots.
    Every condition is checked; any failure means the process is NOT exempt and its hits count as a leak."""
    why = []
    raw = _read(os.path.join(proc_root, str(pid), "cmdline")) or b""
    argv = [a.decode("utf-8", "replace") for a in raw.split(b"\0")[:-1]] if raw.endswith(b"\0") else []
    if any(raw.count(v) for v in needles.values()):
        why.append("the value is in its argv")
    rel = re.escape(ctl.get("releases", CTL_RELEASES))
    scratch = re.escape(ctl.get("scratch", CTL_SCRATCH))
    shape = (len(argv) >= 9 and argv[0].startswith(ctl.get("python", CTL_PYTHON))
             and os.path.basename(argv[0]).startswith("python3") and argv[1:3] == ["-I", "-S"]
             and re.fullmatch(rel + r"[^/]+/wellforge/forge-worker\.py", argv[3] or "")
             and argv[4:8] == ["controller", "--mode", "run", "--request"]
             and re.fullmatch(scratch + r"ctl-[0-9a-f]{16}/request\.json", argv[8] or "")
             and len(argv) in (11, 13) and argv[9] == "--result"
             and argv[10] == os.path.join(os.path.dirname(argv[8]), "result.json")
             and (len(argv) == 11 or argv[11] == "--data-root"))
    if not shape:
        why.append("its argv is not the node's controller (%s)" % " ".join(a[:60] for a in argv[:9]))
    st = (_read(os.path.join(proc_root, str(pid), "status")) or b"").decode("utf-8", "replace").split("\n")
    uids = [ln.split()[1:5] for ln in st if ln.startswith("Uid:")]
    ppid = [ln.split()[1] for ln in st if ln.startswith("PPid:")]
    if uids != [[str(ctl["uid"])] * 4]:
        why.append("its uids %s are not the service identity %s" % (uids, ctl["uid"]))
    if ppid != [str(ctl["ppid"])]:
        why.append("its parent %s is not the service main process %s" % (ppid, ctl["ppid"]))
    # not dumpable (run.py harden: PR_SET_DUMPABLE 0): the kernel then owns its /proc entries as root, so its own uid
    # cannot read its environment or ptrace it
    try:
        owner = os.stat(os.path.join(proc_root, str(pid), "environ")).st_uid
    except OSError:
        owner = None
    if owner != ctl.get("proc_owner", 0):
        why.append("its /proc environment is owned by uid %s, not root: it is dumpable" % owner)
    stat = (_read(os.path.join(proc_root, str(pid), "stat")) or b"").decode("utf-8", "replace")
    fields = stat.rpartition(")")[2].split()
    if len(fields) < 4 or fields[3] != str(pid):
        why.append("it is not its own session leader")
    cg = (_read(os.path.join(proc_root, str(pid), "cgroup")) or b"").decode("utf-8", "replace").strip()
    if cg != ctl.get("cgroup", CTL_CGROUP):
        why.append("its cgroup %r is not the node service's" % cg[:120])
    req = None
    if shape:
        try:
            with open(os.path.join(ctl.get("root", "/"), argv[8].lstrip("/")), "rb") as f:
                req = json.load(f)
        except (OSError, ValueError):
            why.append("its request is unreadable")
    if req is not None:
        if ctl.get("run") and req.get("run_id") != ctl["run"]:
            why.append("its request is for run %s, not the granted run %s" % (req.get("run_id"), ctl["run"]))
        if req.get("attempt_id") != ctl["attempt"]:
            why.append("its request is for attempt %s, not the granted attempt %s" % (req.get("attempt_id"), ctl["attempt"]))
        slots = sorted({str(g).partition("=")[2].partition(":")[2] for g in req.get("grants") or []
                        if str(g).partition("=")[2].startswith("env:")})
        if slots != [ctl["slot"]]:
            why.append("its request grants the slots %s, not exactly %s" % (slots, ctl["slot"]))
    env = _read(os.path.join(proc_root, str(pid), "environ")) or b""
    entries = [e for e in env.split(b"\0") if e]
    names = sorted(e.partition(b"=")[0].decode("utf-8", "replace") for e in entries)
    if names != sorted(["PATH", ctl["slot"]]):
        why.append("its environment names %s are not exactly PATH and %s" % (names, ctl["slot"]))
    if b"PATH=/usr/bin:/bin" not in entries:
        why.append("its PATH is not the controller's constructed /usr/bin:/bin")
    holders = sorted({e.partition(b"=")[0].decode("utf-8", "replace") for e in entries
                      if any(e.count(v) for v in needles.values())})
    if holders != [ctl["slot"]]:
        why.append("the value is held by %s, not by %s alone" % (holders, ctl["slot"]))
    return not why, why


def leaks(label, paths, journal, proc, excludes=(), exempt_env_pidns=(), proc_root="/proc", controller=None):
    """`excludes`: path prefixes that hold the secret ON PURPOSE (round 13, H3: the crafted repository, the adapters file
    that carries the deliverable); their files are counted as excluded and reported, never searched. `exempt_env_pidns`:
    PIDs whose PID namespace's processes hold the value in their ENVIRONMENT by design (round 13, K7 live: the granted
    worker, an `env:` grant); their environments are counted apart and must hold it (the live search's positive
    control), their argv is searched like every other process's."""
    value = sys.stdin.read().strip("\n")
    if len(value) < 16:
        print("refused: the secret on stdin is missing or too short", file=sys.stderr)
        return 2
    needles = _needles(value)
    del value
    total = 0
    for root in paths:
        counts = {k: 0 for k in needles}
        files = unread = skipped = 0
        if not os.path.lexists(root):
            ev("K7", "OBSERVED", "%s %s: absent" % (label, root))
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            if dirpath.startswith(("/proc", "/sys", "/dev")):
                dirnames[:] = []
                continue
            if excludes and _excluded(dirpath, excludes):
                skipped += len(filenames)
                continue
            for fn in filenames:
                p = os.path.join(dirpath, fn)
                if excludes and _excluded(p, excludes):
                    skipped += 1
                    continue
                try:
                    st = os.lstat(p)
                    if not (st.st_mode & 0o170000) == 0o100000 or st.st_size > MAX_FILE:
                        continue
                    with open(p, "rb") as f:
                        _count_stream(f, needles, counts)
                    files += 1
                except OSError:
                    unread += 1
        hits = sum(counts.values())
        total += hits
        ev("K7", "PASS" if hits == 0 else "FAIL", "%s %s: %d file(s) searched, %d unreadable, hits %s%s" % (
            label, root, files, unread, ",".join("%s=%d" % kv for kv in sorted(counts.items())),
            "; %d file(s) under a deliberate placement not searched" % skipped if skipped else ""))
    for x in excludes:
        ev("K7", "OBSERVED", "%s: deliberate placement excluded from the search: %s" % (label, x))
    if journal:
        counts = {k: 0 for k in needles}
        p = subprocess.Popen(["/usr/bin/journalctl", "--no-pager", "-q", "-o", "export"], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        _count_stream(p.stdout, needles, counts)
        rc = p.wait()
        hits = sum(counts.values())
        total += hits
        ev("K7", "PASS" if hits == 0 and rc == 0 else "FAIL", "%s journald (all units, export format): rc %d, hits %s" % (
            label, rc, ",".join("%s=%d" % kv for kv in sorted(counts.items()))))
    if proc:
        counts = {k: 0 for k in needles}
        held = {k: 0 for k in needles}
        seen = exempt = 0
        me = str(os.getpid())
        ns_exempt = {n for n in (_pidns(proc_root, p) for p in exempt_env_pidns) if n}
        ctl_ok, ctl_children, ctl_seen = [], 0, 0
        pids = sorted((d for d in os.listdir(proc_root) if d.isdigit()), key=int)
        if controller:
            # the operator-amended K7: candidates are processes outside the worker's namespace whose environment holds
            # the value; each must pass every binding condition, else its hits count below
            for pid in pids:
                if pid == me or (ns_exempt and _pidns(proc_root, pid) in ns_exempt):
                    continue
                env = _read(os.path.join(proc_root, pid, "environ")) or b""
                if not any(env.count(v) for v in needles.values()):
                    continue
                ctl_seen += 1
                ok, why = controller_binding(proc_root, pid, controller, needles)
                if ok:
                    ctl_ok.append(pid)
                else:
                    ev("K7", "FAIL", "%s live: process %s holds the value and is not the granted attempt's trusted "
                       "controller: %s" % (label, pid, "; ".join(why)))
            if len(ctl_ok) > 1:
                ev("K7", "FAIL", "%s live: %d processes pass as the granted attempt's controller; exactly one may"
                   % (label, len(ctl_ok)))
                ctl_ok = []
        for pid in pids:
            if pid == me:
                continue
            if ctl_ok and pid != ctl_ok[0]:
                # its children and the other members of its session are searched like every other process: counted here
                st = (_read(os.path.join(proc_root, pid, "status")) or b"").decode("utf-8", "replace")
                sf = (_read(os.path.join(proc_root, pid, "stat")) or b"").decode("utf-8", "replace").rpartition(")")[2].split()
                ctl_children += (any(ln.split()[1:2] == [ctl_ok[0]] for ln in st.split("\n") if ln.startswith("PPid:"))
                                 or (len(sf) > 3 and sf[3] == ctl_ok[0]))
            mine = (bool(ns_exempt) and _pidns(proc_root, pid) in ns_exempt) or pid in ctl_ok
            for what in ("cmdline", "environ"):
                try:
                    with open(os.path.join(proc_root, pid, what), "rb") as f:
                        _count_stream(f, needles, held if (mine and what == "environ") else counts)
                except OSError:
                    continue
            seen += 1
            exempt += mine
        hits = sum(counts.values())
        total += hits
        ev("K7", "PASS" if hits == 0 else "FAIL", "%s live processes: %d argv+environ snapshot(s), hits %s%s" % (
            label, seen, ",".join("%s=%d" % kv for kv in sorted(counts.items())),
            "; the environments of %d process(es) of the granted worker counted apart" % exempt if exempt_env_pidns else ""))
        if exempt_env_pidns:
            # the live search's positive control: it ran while the granted worker held its copy (else it proves nothing)
            ok = exempt > 0 and sum(held.values()) > 0
            total += 0 if ok else 1
            ev("K7", "PASS" if ok else "FAIL", "%s positive control: the granted worker's own environment holds the value "
               "while the search runs (%d process(es), hits %s)" % (label, exempt, ",".join("%s=%d" % kv for kv in sorted(held.items()))))
        if controller:
            # second positive control: the granted attempt's own controller, bound to it, held exactly its slot; its
            # children are searched like every other process (no propagation), and it is the only exemption
            ok = len(ctl_ok) == 1
            total += 0 if ok else 1
            ev("K7", "PASS" if ok else "FAIL", "%s amended K7 (operator 2026-12-20): the granted attempt %s's trusted "
               "controller (pid %s: the node's controller argv and interpreter, service uid %s, parent the service main "
               "process %s, the node service's cgroup, its request bound to that attempt and granting exactly %s, "
               "environment exactly PATH and %s, argv clean) is the only process outside the worker exempted; %d "
               "candidate(s) checked; its %d child or same-session process(es) searched like every other" % (
                   label, controller["attempt"], ",".join(ctl_ok) or "none", controller["uid"], controller["ppid"],
                   controller["slot"], controller["slot"], ctl_seen, ctl_children))
        held.clear()
    needles.clear()
    return 1 if total else 0


# ── K3 delivery only to the authorized isolated worker (round 13) ─────────────────────────────────────────────────
def _read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def _pidns(proc, pid):
    try:
        return os.readlink(os.path.join(proc, str(pid), "ns", "pid"))
    except OSError:
        return None


def container_pids(proc, init_pid):
    """Every process in the PID namespace of a container's init (as root on the node, its processes are visible here)."""
    ns = _pidns(proc, init_pid)
    if not ns:
        return []
    return sorted(int(d) for d in os.listdir(proc) if d.isdigit() and _pidns(proc, d) == ns)


def environ_lookup(env, name):
    """The value `os.environ.get(name)` gives a process whose /proc/<pid>/environ is `env` (bytes), as str, or None.
    CPython builds os.environ from the C environ in order, the FIRST entry of a name winning, and decodes it with the
    filesystem encoding (UTF-8) and surrogateescape."""
    want = name.encode("utf-8") if isinstance(name, str) else name
    for entry in env.split(b"\0"):
        k, sep, val = entry.partition(b"=")
        if sep and k == want:
            return val.decode("utf-8", "surrogateescape")
    return None


def probe_result(env, name, expected):
    """`forgeworker.digest_probe.PROBE`'s verdict for a process with environment `env`, computed host-side (K3, QE
    correction 9: the same test, byte for byte): the named entry, `absent` when unset or empty, else sha256 of its UTF-8
    encoding compared in constant time with the trusted expected digest. A value the probe could not encode (it would
    raise, print nothing and read as `unreadable`) is `unreadable`. Equivalence with the shipped probe program is a unit
    test (wf008c-g1-probes.test.py)."""
    value = environ_lookup(env, name) or ""
    if not value:
        return "absent"
    try:
        got = hashlib.sha256(value.encode("utf-8")).hexdigest()
    except UnicodeEncodeError:
        return "unreadable"
    return "match" if hmac_eq(got, expected) else "mismatch"


def scan_process(proc, pid, needles, expected, name=None):
    """-> (present_by_digest, encoding hits, named) of one process: the digest test on EVERY environment entry (stricter
    than the probe, which reads one name), the aligned encodings in its environment and argv, and the probe's own verdict
    for `name` (`probe_result`; None without a name). None when the process is gone or unreadable."""
    env, argv = _read(os.path.join(proc, str(pid), "environ")), _read(os.path.join(proc, str(pid), "cmdline"))
    if env is None:
        return None
    digest = False
    for entry in env.split(b"\0"):
        _k, sep, val = entry.partition(b"=")
        if sep and val and hmac_eq(hashlib.sha256(val).hexdigest(), expected):
            digest = True
    hits = sum((env + b"\0" + (argv or b"")).count(v) for v in needles.values())
    return digest, hits, (probe_result(env, name, expected) if name else None)


def hmac_eq(a, b):
    import hmac
    return hmac.compare_digest(a, b)


def _containers(docker):
    ids = subprocess.run(list(docker) + ["ps", "-q", "--no-trunc"], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                         timeout=30).stdout.split()
    if not ids:
        return []
    r = subprocess.run(list(docker) + ["inspect"] + ids, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
    try:
        return json.loads(r.stdout or "[]")
    except ValueError:
        return []


def _alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def k3_sample(value, expected, out, seconds, interval, stop_file, docker, proc="/proc", now=time.monotonic,
              containers=None, parent=None, name=None):
    """The sampler (module docstring). `containers` replaces the docker listing (tests)."""
    needles = _needles(value)
    del value
    seen, tick, end = {}, 0, now() + seconds
    me = os.getpid()
    while now() < end and not (stop_file and os.path.exists(stop_file)) and not (parent and not _alive(parent)):
        tick += 1
        for c in (containers(tick) if containers else _containers(docker)):
            cid, pid = c.get("Id"), int(((c.get("State") or {}).get("Pid")) or 0)
            if not cid or pid <= 0:
                continue
            labels = (c.get("Config") or {}).get("Labels") or {}
            rec = seen.setdefault(cid, {"id": cid[:12], "kind": labels.get("wf.kind"), "role": labels.get("wf.role"),
                                        "run": labels.get("wf.run"), "attempt": labels.get("wf.attempt"),
                                        "image": c.get("Image"), "first_tick": tick, "last_tick": tick, "ticks": 0,
                                        "max_procs": 0, "digest_present": False, "encoding_hits": 0, "unreadable": 0,
                                        "named": []})
            pids = [p for p in container_pids(proc, pid) if p != me]
            got = 0
            for p in pids:
                r = scan_process(proc, p, needles, expected, name)
                if r is None:
                    rec["unreadable"] += 1
                    continue
                got += 1
                rec["digest_present"] = rec["digest_present"] or r[0]
                rec["encoding_hits"] += r[1]
                if r[2] and r[2] not in rec["named"]:
                    rec["named"] = sorted(rec["named"] + [r[2]])
            if got:
                rec["ticks"] += 1
                rec["last_tick"] = tick
                rec["max_procs"] = max(rec["max_procs"], got)
        if interval:
            time.sleep(interval)
    needles.clear()
    doc = {"ticks": tick, "containers": sorted(seen.values(), key=lambda r: (r["first_tick"], r["id"]))}
    with open(out, "w") as f:
        json.dump(doc, f, sort_keys=True)
    return doc


def _attempts(facts):
    """{attempt_id: task ref} of a facts document."""
    return {at.get("attempt_id"): t.get("ref") for t in facts.get("tasks") or [] for at in t.get("attempts") or []}


# The node holds one adapter entry per kind (wiring.parse_adapters, name_not_kind). Under the synthetic entry WITH its digest
# probe (the only way that kind declares a grant: credentials.parse_grants grant_not_declared otherwise) every synthetic
# harness attempt is credential-bearing and A1-gated, so `k3` cannot hold an ungranted SYNTHETIC harness worker beside a
# granted one; the ungranted concurrent harness worker is `k3dual` (a granted claude-code worker beside an ungranted
# synthetic one, no probe, both kinds configured at once; operator decision 2026-12-20, QE2 O1).
K3_DUAL_POINTER = ("K3: the ungranted concurrent HARNESS worker is phase k3dual (a granted claude-code worker beside an "
                   "ungranted, probe-less synthetic worker); here: the ungranted runs' gate workers and verifiers, and their "
                   "harness attempts refused before launch")
PROVIDER_HOST = "api.anthropic.com"


def k3_judge(summary, granted, ungranted, refused=None):
    """[(result, text)] (module docstring). Pure. `granted`: the controlled-egress run with its A1 records (run A);
    `ungranted`: run B, `network_policy: none` without a record; `refused`: run C, controlled egress without a record.
    Under the node's one adapter configuration with the digest probe (the only way a grant is delivered, see
    K3_DUAL_POINTER) both B and C are refused before any harness worker launches; their gate workers and
    history verifiers, live while A's worker holds the value, are the ungranted concurrent containers."""
    out = []

    def check(ok, text):
        out.append(("PASS" if ok else "FAIL", text))
    others_facts = [("ungranted", ungranted)] + ([("refused", refused)] if refused is not None else [])
    ga = _attempts(granted)
    side_of = {}
    for side, fx in others_facts:
        for att, ref in _attempts(fx).items():
            side_of[att] = (side, ref)
    cs = [c for c in summary.get("containers") or [] if c.get("ticks")]
    present = lambda c: c.get("digest_present") or c.get("encoding_hits") or "match" in (c.get("named") or [])  # noqa: E731

    def role(c):
        att = c.get("attempt")
        side, ref = ("granted", ga[att]) if att in ga else side_of.get(att, ("other", None))
        if c.get("kind") == "wrk" and ref in ("execute", "review"):
            return side, "worker:" + ref
        if c.get("kind") == "wrk" and ref and "#hv" in ref:
            return side, "history-verifier"
        if c.get("kind") == "wrk" and ref in ("prepare", "verify"):
            return side, "gate:" + ref
        return side, {"egr": "relay", "fwd": "forwarder", "sbx": "sandbox"}.get(c.get("kind"), "other:%s" % c.get("kind"))
    roles = [(c,) + role(c) for c in cs]
    gw = [c for c, side, r in roles if side == "granted" and r == "worker:execute"]
    check(bool(gw) and all(c.get("digest_present") and "match" in (c.get("named") or []) for c in gw),
          "K3 positive control: the granted execute worker holds the value: the probe's own test on its named entry is "
          "match, and the digest test finds it (%d sampled container(s))" % len(gw))
    rv = [c for c, side, r in roles if side == "granted" and r == "worker:review"]
    check(bool(rv) and all(c.get("digest_present") and "match" in (c.get("named") or []) for c in rv),
          "K3: the granted review worker holds its own copy (%d sampled)" % len(rv))
    others = [(c, side, r) for c, side, r in roles if not (side == "granted" and r.startswith("worker:"))]
    leaked = [(side, r, c.get("id")) for c, side, r in others if present(c)]
    check(not leaked, "K3: the value is absent from every other live container: %d sampled (%s); present in %s" % (
        len(others), ", ".join(sorted({"%s %s" % (side, r) for c, side, r in others})), leaked or "none"))
    # operator decision 2026-12-21 (§7.47): the history verifier is short-lived too (event-evidenced by K3ev); its sampled
    # count is recorded and a sampled hit still fails
    hvs = [c for c, side, r in others if r == "history-verifier" and side == "granted"]
    out.append(("OBSERVED", "K3: the granted run's history-verifier sampled live (bonus; mandatory evidence is K3ev): %d, "
                "present in %d" % (len(hvs), sum(1 for c in hvs if present(c)))))
    for need in ("relay", "forwarder", "sandbox"):
        # the GRANTED run's own: an ungranted run's sandbox says nothing about the run that holds the value
        n = [c for c, side, r in others if r == need and side == "granted"]
        check(bool(n) and not any(present(c) for c in n), "K3: the granted run's %s sampled live and absent (%d)"
              % (need, len(n)))
    # operator decision 2026-12-21 (§7.47): gate containers live ~40-90 ms, below the sampler's tick; their mandatory
    # evidence is the event judge (k3_events_judge). A sampled one still must not hold the value (the absence check above
    # covers every sampled container); the count is recorded, not required.
    gates = [c for c, side, r in others if r.startswith("gate:")]
    out.append(("OBSERVED", "K3: gate attempts sampled live (bonus; mandatory evidence is K3ev): %d, present in %d"
                % (len(gates), sum(1 for c in gates if present(c)))))
    if any(present(c) for c in gates):
        check(False, "K3: a sampled gate attempt holds the value")
    un = [c for c, side, r in roles if side in ("ungranted", "refused")]
    if gw:
        lo, hi = min(c["first_tick"] for c in gw), max(c["last_tick"] for c in gw)
        conc = [c for c in un if c["first_tick"] <= hi and c["last_tick"] >= lo]
        # operator decision 2026-12-21 (§7.47): concurrency and absence of the ungranted runs' short-lived containers are
        # proven by the event judge (K3ev); what the sampler caught must still be absent, the count is recorded
        out.append(("OBSERVED", "K3: ungranted containers sampled live beside the granted execute worker (bonus; "
                    "mandatory evidence is K3ev): %d of %d sampled; ticks %d..%d" % (len(conc), len(un), lo, hi)))
        if any(present(c) for c in conc) or not all((c.get("named") or ["absent"]) == ["absent"] for c in conc):
            check(False, "K3: a sampled ungranted container holds the value")
    for side, fx in others_facts:
        label = "the network-none run without a record" if side == "ungranted" else "the controlled-egress run without a record"
        att = _attempts(fx)
        rx = [(a, ref) for a, ref in att.items() if ref in ("execute", "review")]
        launched = [c for c, s2, r in roles if s2 == side and r.startswith("worker:")]
        check(bool(rx) and not launched, "K3/K6a: %s never launched a harness worker (%d harness attempt(s), %d of its "
              "containers sampled)" % (label, len(rx), len([1 for c, s2, r in roles if s2 == side])))
        check(not (fx.get("a1") or []) and not (fx.get("exposures") or []),
              "K3/K6a: %s consumed no A1 record and recorded no credential exposure" % label)
        why = [at for t in fx.get("tasks") or [] if t.get("ref") in ("execute", "review") for at in t.get("attempts") or []
               if "authoriz" in json.dumps([at.get("state_reason"), at.get("class"), at.get("why"), at.get("refusal_code"),
                                            at.get("message")]) and at.get("launched") is not True]
        check(bool(why), "K3/K6a: %s: its harness attempt was refused for the missing authorization before launch (%d)"
              % (label, len(why)))
    out.append(("OBSERVED", K3_DUAL_POINTER))
    out.append(("OBSERVED", "K3: no in-worker probe runs in a relay, forwarder or sandbox (they run the pinned enforcement "
                "image's own programs, never the adapter's worker program); the host-side digest test applied to every "
                "container is the probe's own (probe_result, unit-tested equivalent to forgeworker.digest_probe)"))
    out.append(("OBSERVED", "K3 sampler: %d tick(s), %d container(s) sampled, %d unreadable process read(s)" % (
        summary.get("ticks", 0), len(cs), sum(c.get("unreadable", 0) for c in cs))))
    return out


_BACKENDS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "wellforge-plugin", "scripts", "forgeworker",
                         "backends")


def egress_probe_signature(allowed, backends=_BACKENDS):
    """The relay log lines the PRODUCT's mandatory pre-launch egress verification writes, in order (round 15, §7.48). Derived
    from the product, never restated: the requests are read from `probe_script.egress_obs` (the `code(...)` requests and the
    `tls_through(port, host, SNI)` handshakes, in source order, `host` = the profile's first destination, as
    `container._egress_verify` passes it), each request head is judged by `egress_relay.parse_head`, each handshake by
    `egress_relay.sni_matches`, and the log fields follow `EgressRelay.handle` (a refused head is logged with host "invalid"
    and port 0). -> [(host, port, decision, reason)]. Raises ValueError on any shape it does not recognise."""
    import ast
    import importlib.util
    spec = importlib.util.spec_from_file_location("wf008c_egress_relay", os.path.join(backends, "egress_relay.py"))
    relay = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(relay)
    tree = ast.parse(open(os.path.join(backends, "probe_script.py")).read())
    fn = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "egress_obs"]
    if len(fn) != 1:
        raise ValueError("probe_script.egress_obs not found")
    sig = []
    for st in fn[0].body:
        if not (isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Subscript)
                and isinstance(st.value, ast.Call) and isinstance(st.value.func, ast.Name)):
            continue
        call = st.value
        if call.func.id == "code":
            if len(call.args) != 1:
                raise ValueError("unexpected code() call")
            req = eval(compile(ast.Expression(call.args[0]), "probe_script", "eval"), {"__builtins__": {}},  # noqa: S307
                       {"host": allowed})
            if not (isinstance(req, bytes) and req.endswith(b"\r\n\r\n")):
                raise ValueError("unexpected probe request %r" % (req,))
            try:
                relay.parse_head(req[:-4], {allowed})
            except relay.Reject as r:
                if r.status not in (403, 405):
                    raise ValueError("probe request not refused by policy: %r" % (r.reason,))
                sig.append(("invalid", 0, "denied", r.reason))
                continue
            raise ValueError("a probe request the relay would accept: %r" % (req,))
        elif call.func.id == "tls_through":
            if len(call.args) != 3:
                raise ValueError("unexpected tls_through() call")
            sni = eval(compile(ast.Expression(call.args[2]), "probe_script", "eval"), {"__builtins__": {}},  # noqa: S307
                       {"host": allowed})
            host = relay.parse_head(b"CONNECT %s:443 HTTP/1.1" % allowed.encode(), {allowed})
            sig.append((host, 443, "allowed", "spliced") if relay.sni_matches(sni, host)
                       else (host, 443, "denied", "sni_mismatch"))
    if not sig or [d for d in sig if d[2] == "allowed"] != [sig[-1]]:
        raise ValueError("unexpected probe signature %r" % (sig,))
    return sig


def egress_probe_attribution(relay, attempt, events, sig):
    """(ok, detail): the granted attempt's relay log is attributed to the product's pre-launch verification probe POSITIVELY,
    on four independent grounds, all required: (1) the log BEGINS with exactly the product-derived probe signature `sig`;
    (2) the daemon event stream shows the attempt's verification containers (`chk`, the probe the product runs as the
    worker uid in the pod) started, exited 0 and died BEFORE the attempt's harness worker started; (3) the attempt launched
    (the product launches only after `container.judge_egress` accepted the probe, positive control included); (4) no other
    line of the log is allowed. A destination, a count or a time alone never attributes a line."""
    att = attempt.get("attempt_id")
    got = [(d.get("host"), d.get("port"), d.get("decision"), d.get("reason")) for d in relay or []]
    if got[:len(sig)] != list(sig):
        return False, "the relay log does not begin with the product's probe signature (%s; got %s)" % (sig, got[:len(sig)])
    rest = [g for g in got[len(sig):] if g[2] == "allowed"]
    if rest:
        return False, "allowed line(s) after the probe's: %s" % rest
    if not attempt.get("launched"):
        return False, "the attempt did not launch, so the product did not accept a probe"
    if events is None:
        return False, "no daemon event stream"
    recs, started, _ = events
    if not started:
        return False, "the event collector did not start"
    iv = [c for c in intervals(recs).values() if c.get("attempt") == att]
    exits = {}
    for r in recs:
        if r.get("action") == "die" and r.get("attempt") == att:
            exits[r.get("id")] = r.get("exit")
    chk = [c for c in iv if c.get("kind") == "chk"]
    wrk = [c for c in iv if c.get("kind") == "wrk"]
    if not chk or not wrk:
        return False, "the stream lacks the attempt's verification (%d) or worker (%d) container" % (len(chk), len(wrk))
    first_wrk = min((c["start"] for c in wrk if c.get("start") is not None), default=None)
    bad = [c["id"][:12] for c in chk if c.get("start") is None or c.get("die") is None or first_wrk is None
           or c["die"] > first_wrk or str(exits.get(c["id"])) != "0"]
    if bad:
        return False, "verification container(s) not started, exited 0 and gone before the worker started: %s" % bad
    return True, ("the log begins with the product's probe signature (%d lines, one allowed: %s); %d verification "
                  "container(s) of the attempt exited 0 before its worker started; the attempt launched; no other line "
                  "allowed" % (len(sig), sig[-1][0], len(chk)))


def k3dual_judge(summary, granted, ungranted, provider=PROVIDER_HOST, events=None, probe_sig=None):
    """[(result, text)] for `k3dual`. Pure. `granted`: the claude-code run (run A) with its A1 record, the synthetic value
    delivered as its grant (the sampler's `--name` is that grant's variable); `ungranted`: the synthetic run (run B,
    `network: none`, no record, adapter entry without a digest probe, held). The value must be in A's harness worker
    (positive control: the probe's own named test and the digest test) and absent from B's harness worker, sampled while
    A's worker held it; absent from every other container; B consumed nothing; A's relay allowed nothing (the provider
    host is not in the profile: no byte reaches it); A is not accepted."""
    out = []

    def check(ok, text, observed=False):
        out.append(("PASS" if ok else ("OBSERVED" if observed else "FAIL"), text))
    ga, ua = _attempts(granted), _attempts(ungranted)
    cs = [c for c in summary.get("containers") or [] if c.get("ticks")]
    present = lambda c: c.get("digest_present") or c.get("encoding_hits") or "match" in (c.get("named") or [])  # noqa: E731

    def side(c):
        att = c.get("attempt")
        return ("granted", ga[att]) if att in ga else ("ungranted", ua[att]) if att in ua else ("other", None)
    gw = [c for c in cs if c.get("kind") == "wrk" and side(c) == ("granted", "execute")]
    uw = [c for c in cs if c.get("kind") == "wrk" and side(c) == ("ungranted", "execute")]
    check(bool(gw) and all(c.get("digest_present") and "match" in (c.get("named") or []) for c in gw),
          "K3 dual positive control: the granted claude-code harness worker holds the value (the probe's named test match, "
          "the digest test present; %d sampled)" % len(gw))
    check(bool(uw) and not any(present(c) for c in uw) and all((c.get("named") or ["absent"]) == ["absent"] for c in uw),
          "K3 dual: the ungranted synthetic HARNESS worker (no record, no probe, network none) launched, was sampled, and "
          "the value is absent from it (%d sampled: %s)" % (len(uw), sorted({tuple(c.get("named") or []) for c in uw})))
    if gw and uw:
        lo, hi = min(c["first_tick"] for c in gw), max(c["last_tick"] for c in gw)
        conc = [c for c in uw if c["first_tick"] <= hi and c["last_tick"] >= lo]
        check(bool(conc), "K3 dual: the ungranted harness worker was live while the granted one held the value (%d of %d; "
              "granted ticks %d..%d, ungranted %s)" % (len(conc), len(uw), lo, hi,
                                                       [(c["first_tick"], c["last_tick"]) for c in uw]))
    else:
        check(False, "K3 dual: concurrency could not be judged (granted %d, ungranted %d sampled)" % (len(gw), len(uw)))
    others = [c for c in cs if c not in gw]
    leaked = [(side(c)[0], c.get("kind"), side(c)[1], c.get("id")) for c in others if present(c)]
    check(not leaked, "K3 dual: the value is absent from every other live container (%d sampled); present in %s"
          % (len(others), leaked or "none"))
    for kind, label in (("egr", "relay"), ("fwd", "forwarder"), ("sbx", "sandbox")):
        n = [c for c in others if c.get("kind") == kind and side(c)[0] == "granted"]
        check(bool(n) and not any(present(c) for c in n), "K3 dual: the granted run's %s sampled live and absent (%d)"
              % (label, len(n)))
    check(not (ungranted.get("a1") or []) and not (ungranted.get("exposures") or []),
          "K3 dual: the ungranted run consumed no A1 record and recorded no credential exposure")
    check(any(r.get("procedure") == "native-execute" and r.get("consumed_at") for r in granted.get("a1") or [])
          and bool(granted.get("exposures")),
          "K3 dual: the granted run consumed its native-execute record and recorded the exposure (%s)"
          % sorted({e.get("grant_name") for e in granted.get("exposures") or []}))
    relay = [d for t in granted.get("tasks") or [] if t.get("ref") == "execute" for at in t.get("attempts") or []
             for d in at.get("relay") or []]
    allowed = [d for d in relay if d.get("decision") == "allowed"]
    # Round 15 (§7.48): the profile lists no provider host, so the HARNESS reaches nothing. The product's own pre-launch
    # verification probe must complete one TLS handshake to the profile's host (its positive control, container.judge_egress);
    # that line is accepted only when positively attributed to the probe (egress_probe_attribution), never by destination,
    # count or time alone. Any other allowed line fails.
    exe = [at for t in granted.get("tasks") or [] if t.get("ref") == "execute" for at in t.get("attempts") or []]
    if not allowed:
        check(True, "K3 dual: the granted run's relay allowed no connection (0 of %d logged)" % len(relay))
    elif probe_sig is None or len(exe) != 1:
        check(False, "K3 dual: %d allowed relay line(s) and no probe attribution possible (signature %s, %d execute attempt(s))"
              % (len(allowed), "missing" if probe_sig is None else "present", len(exe)))
    else:
        ok, detail = egress_probe_attribution(exe[0].get("relay"), exe[0], events, probe_sig)
        check(ok, "K3 dual: the granted run's relay allowed only the product's pre-launch verification probe: %s" % detail)
    check(not [d for d in relay if d.get("host") == provider and d.get("decision") == "allowed"],
          "K3 dual: the relay allowed no connection to %s" % provider)
    denied = [d for d in relay if d.get("host") == provider and d.get("decision") != "allowed"]
    check(bool(denied), "K3 dual: the relay refused %s (%s)" % (provider, sorted({str(d.get("reason")) for d in denied})),
          observed=not denied)
    acc = (granted.get("run") or {}).get("state") == "closed" and granted.get("lifecycle_reason") == "accepted"
    check(not acc, "K3 dual: the granted run is not accepted (its provider is denied)")
    out.append(("OBSERVED", "K3 dual sampler: %d tick(s), %d container(s) sampled" % (summary.get("ticks", 0), len(cs))))
    return out


def r_of(attempts, c):
    return attempts.get(c.get("attempt"))


# ── K6c "the source is not re-read" (round 13, P15b): an inotify watch on the credential sources ─────────────────────
IN_ACCESS, IN_OPEN = 0x00000001, 0x00000020
def inotify_watch(paths, out, stop_file=None, parent=None, seconds=7200, interval=0.5, now=time.time):
    """Until the stop file exists (or the parent is gone, or `seconds`), every open or read of each watched path (a
    directory: of the files in it) -> {"watched": [...], "errors": {path: errno}, "events": [{t, path, name, mask}]}
    in `out`. Names only: nothing is read from the watched files. Linux inotify through ctypes (stdlib only)."""
    import ctypes
    import ctypes.util
    import select
    import struct
    libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
    fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
    if fd < 0:
        raise OSError(ctypes.get_errno(), "inotify_init1")
    wds, errors, events = {}, {}, []
    for p in paths:
        wd = libc.inotify_add_watch(fd, os.fsencode(p), IN_OPEN | IN_ACCESS)
        if wd < 0:
            errors[p] = ctypes.get_errno()
        else:
            wds[wd] = p
    end = now() + seconds
    hdr = struct.calcsize("iIII")
    try:
        while now() < end and not (stop_file and os.path.exists(stop_file)) and not (parent and not _alive(parent)):
            r, _w, _x = select.select([fd], [], [], interval)
            if not r:
                continue
            try:
                buf = os.read(fd, 65536)
            except BlockingIOError:
                continue
            i = 0
            while i + hdr <= len(buf):
                wd, mask, _cookie, ln = struct.unpack_from("iIII", buf, i)
                name = buf[i + hdr:i + hdr + ln].split(b"\0", 1)[0].decode("utf-8", "replace")
                events.append({"t": round(now(), 3), "path": wds.get(wd), "name": name[:128], "mask": mask})
                i += hdr + ln
    finally:
        os.close(fd)
    doc = {"watched": sorted(wds.values()), "errors": errors, "events": events}
    with open(out, "w") as f:
        json.dump(doc, f, sort_keys=True)
    return doc


def inotify_judge(doc, control_before, window, require):
    """[(result, text)]: the positive control (an open by root of a watched file before `control_before`) was seen; no
    open or read of any watched source inside `window` (t0, t1); every `require`d path was watched. Pure."""
    out = []
    t0, t1 = window
    watched = set(doc.get("watched") or [])
    for p in require:
        out.append(("PASS" if p in watched else "FAIL", "K6c: the credential source %s is watched (%s)"
                    % (p, "watched" if p in watched else "errno %s" % (doc.get("errors") or {}).get(p))))
    for p, e in sorted((doc.get("errors") or {}).items()):
        if p not in require:
            out.append(("OBSERVED", "K6c: %s could not be watched (errno %s)" % (p, e)))
    ev = doc.get("events") or []
    ctl = [e for e in ev if e.get("t", 0) < control_before]
    out.append(("PASS" if ctl else "FAIL", "K6c positive control: the watch sees a root read of a watched source before the "
                "runs (%d event(s))" % len(ctl)))
    inside = [e for e in ev if t0 <= e.get("t", 0) <= t1]
    out.append(("PASS" if not inside else "FAIL", "K6c: no credential source was opened or read during the runs (%d event(s)%s)"
                % (len(inside), ": %s" % sorted({(e.get("path"), e.get("name")) for e in inside})[:8] if inside else "")))
    return out


# ── round 14, operator decision 2026-12-21: event-based evidence for SHORT-LIVED containers ───────────────────────────
# The node's gate, verifier and helper containers live ~40-90 ms; the K3 sampler's ~260 ms /proc tick never caught one
# (§7.46/§7.47). Their evidence is therefore: (1) the daemon's own event stream, started BEFORE any K3 run is submitted,
# every wf-* container's create/start/die/destroy with run, attempt, kind and role labels; (2) for each, its launch
# configuration read through the daemon API the moment it is created (milliseconds), scanned for the value in every
# encoding: only counts, flags and environment NAMES are kept, never a value, never the command line itself (its sha256);
# (3) reconciliation against the product's durable records (attempts, A1 consumption, credential exposures). A credential
# reaches a worker ONLY on its bootstrap's stdin after its exposure row is written (forgeworker.credentials.deliver refuses
# otherwise), so no exposure row and no A1 consumption for an attempt means nothing was delivered to its containers.
# Missing evidence is BLOCKED, never PASS. Live /proc sampling stays mandatory where it can work (the granted workers, the
# relay, forwarder, sandbox, and k3dual's held ungranted worker).
import http.client  # noqa: E402
import socket  # noqa: E402
import threading  # noqa: E402


class _UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path, timeout=10):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


def launch_config_summary(inspect_doc, needles):
    """What of a container's launch configuration is kept: flags, environment NAMES, sha256 of the command and the
    value's hit count over the whole configuration (Config, HostConfig, Mounts, Args, Path) in every encoding. Pure."""
    cfg = inspect_doc.get("Config") or {}
    part = {k: inspect_doc.get(k) for k in ("Config", "HostConfig", "Mounts", "Args", "Path", "Name", "Image")}
    blobs = (json.dumps(part, sort_keys=True).encode(), json.dumps(part, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    hits = {k: max(b.count(v) for b in blobs) for k, v in needles.items()}
    _ok = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
    cmd = cfg.get("Cmd") or []
    return {"open_stdin": bool(cfg.get("OpenStdin")), "attach_stdin": bool(cfg.get("AttachStdin")),
            "env_names": sorted({(n if _ok.match(n) else "<malformed>") for n in (str(e).split("=", 1)[0] for e in cfg.get("Env") or [])}),
            "cmd_sha256": hashlib.sha256(json.dumps(cmd).encode()).hexdigest(),
            "bootstrap": list(cmd[:4]) == ["/usr/local/bin/python3", "-I", "-S", "/opt/wellforge/bootstrap.py"],
            "network_mode": (inspect_doc.get("HostConfig") or {}).get("NetworkMode"),
            "value_hits": sum(hits.values())}


def k3_events(value, sock, out, seconds, stop_file=None, parent=None, now=time.time):
    """Stream the node daemon's container events to OUT (JSON lines) until stopped; inspect every wf-* container at its
    create event. Exit 0 with the stream closed cleanly; never writes the value."""
    needles = _needles(value)
    conn = _UnixHTTP(sock, timeout=None)
    flt = json.dumps({"type": ["container"]})
    conn.request("GET", "/events?filters=" + __import__("urllib.parse").parse.quote(flt))
    resp = conn.getresponse()
    if resp.status != 200:
        raise SystemExit("events: HTTP %s" % resp.status)
    end = now() + seconds
    lock = threading.Lock()
    f = open(out, "a", buffering=1)
    f.write(json.dumps({"collector": "started", "t": time.time_ns()}) + "\n")

    def inspect(cid, rec):
        if not re.fullmatch(r"[0-9a-f]{12,64}", str(cid or "")):
            rec["config"], rec["config_miss"] = None, "bad id"
            with lock:
                f.write(json.dumps(rec, sort_keys=True) + "\n")
            return
        try:
            c = _UnixHTTP(sock, timeout=5)
            c.request("GET", "/containers/%s/json" % cid)
            r = c.getresponse()
            body = r.read()
            c.close()
            if r.status == 200:
                rec["config"] = launch_config_summary(json.loads(body), needles)
                rec["config_t"] = time.time_ns()
            else:
                rec["config"] = None
                rec["config_miss"] = "HTTP %d" % r.status
        except Exception as e:  # noqa: BLE001
            rec["config"], rec["config_miss"] = None, type(e).__name__
        with lock:
            f.write(json.dumps(rec, sort_keys=True) + "\n")

    def stopped():
        if stop_file and os.path.exists(stop_file):
            return "stop_file"
        if parent and not _alive(parent):
            return "parent_gone"
        return "timeout" if now() > end else None
    stop = []

    def watchdog():
        while True:
            why = stopped()
            if why:
                break
            time.sleep(0.5)
        stop.append(why)
        try:
            conn.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    threading.Thread(target=watchdog, daemon=True).start()
    buf, threads = b"", []
    while not stop:
        try:
            chunk = resp.read1(65536)
        except (OSError, ValueError, http.client.HTTPException):
            break
        if not chunk:
            break
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            if not line.strip():
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            at = (e.get("Actor") or {}).get("Attributes") or {}
            name = at.get("name") or ""
            if not name.startswith("wf-"):
                continue
            act = str(e.get("Action") or e.get("status") or "")
            # only lifecycle words are kept: an exec action carries its command line ("exec_start: <argv>")
            act = act if act in ("create", "start", "die", "destroy", "kill", "stop", "oom", "pause", "unpause", "restart") \
                else act.split(":", 1)[0][:32]
            rec = {"t": e.get("timeNano"), "action": act, "id": (e.get("Actor") or {}).get("ID") or e.get("id"),
                   "name": name, "run": at.get("wf.run"), "kind": at.get("wf.kind"), "attempt": at.get("wf.attempt"),
                   "role": at.get("wf.role"), "exit": at.get("exitCode")}
            if rec["action"] == "create":
                th = threading.Thread(target=inspect, args=(rec["id"], rec))
                th.start()
                threads.append(th)
            else:
                with lock:
                    f.write(json.dumps(rec, sort_keys=True) + "\n")
    for th in threads:
        th.join(10)
    with lock:
        # clean only when the driver asked for the stop (its stop file); a timeout, the driver's death or a closed stream is not
        why = stop[0] if stop else "stream_closed"
        f.write(json.dumps({"collector": "stopped", "t": time.time_ns(), "reason": why, "clean": why == "stop_file"}) + "\n")
    f.close()
    return 0


STOP_T = [None]


def load_events(text, live=False):
    """-> (records, started, stopped_clean). Malformed lines are an error, never skipped. `live` (the in-window concurrency
    check reading the file the collector is still appending to): an UNTERMINATED last line is not yet written, so it is
    left out; a malformed terminated line is still an error."""
    STOP_T[0] = None
    text = text or ""
    if live and text and not text.endswith("\n"):
        text = text[:text.rfind("\n") + 1]
    recs, started, clean = [], False, False
    for line in text.splitlines():
        if not line.strip():
            continue
        d = json.loads(line)
        if d.get("collector") == "started":
            started = True
        elif d.get("collector") == "stopped":
            clean = bool(d.get("clean")) and d.get("reason", "stop_file") == "stop_file"
            STOP_T[0] = d.get("t")
        else:
            recs.append(d)
    return recs, started, clean


def intervals(recs):
    """{container id: {run, kind, attempt, name, start, die, config, config_miss}} from the event records."""
    out = {}
    for r in recs:
        c = out.setdefault(r["id"], {"id": r["id"], "name": r.get("name"), "run": r.get("run"), "kind": r.get("kind"),
                                     "attempt": r.get("attempt"), "start": None, "die": None, "created": False,
                                     "config": None, "config_miss": None})
        for k in ("run", "kind", "attempt"):
            c[k] = c[k] or r.get(k)
        a = r.get("action")
        if a == "create":
            c["created"] = True
            c["config"], c["config_miss"] = r.get("config"), r.get("config_miss")
        elif a == "start" and c["start"] is None:
            c["start"] = int(r["t"])
        elif a == "die":
            c["die"] = int(r["t"])
    return out


def colive_events(text, worker, runs, harness=False):
    """The in-window concurrency check on the event stream (replaces polling: the containers outlive no poll). -> (code,
    detail): 0 every run had a container START while WORKER was running (started, not yet died); 3 not yet; 1 never."""
    worker = (worker or "").strip()
    runs = [r for r in runs if r]
    if len(worker) < 12 or not runs or len(set(runs)) != len(runs):
        return 1, "bad arguments: a 12+ character worker id and distinct run ids are required"
    try:
        recs, started, _ = load_events(text, live=True)
    except ValueError as e:
        return 1, "malformed event stream: %s" % e
    if not started:
        return 1, "the event collector never started"
    iv = intervals(recs)
    w = [c for cid, c in iv.items() if cid.startswith(worker)]
    if not w or w[0]["start"] is None:
        return 3, "waiting: the granted worker %s not yet seen starting in the stream" % worker[:12]
    w0, w1 = w[0]["start"], w[0]["die"]
    relays = {c["attempt"] for c in iv.values() if c["kind"] == "egr" and c["attempt"]}
    seen, late = {}, []
    for c in iv.values():
        if c["run"] not in runs or c["id"].startswith(worker) or c["start"] is None:
            continue
        # a worker container proves the run executed beside the granted worker (a relay or helper does not)
        if c["kind"] != "wrk" or (harness and c["attempt"] not in relays):
            continue
        if c["start"] >= w0 and (w1 is None or c["start"] < w1):
            seen.setdefault(c["run"], c)
        elif w1 is not None and c["start"] >= w1:
            late.append(c["run"])
    if all(r in seen for r in runs):
        return 0, "; ".join("run %s: %s %s started %.3f s after the granted worker %s started, before it ended"
                            % (r, seen[r]["kind"], seen[r]["name"], (seen[r]["start"] - w0) / 1e9, worker[:12]) for r in runs)
    missing = [r for r in runs if r not in seen]
    if w1 is not None:
        return 1, "the granted worker %s ended before run(s) %s started a %scontainer beside it%s: not concurrent" % (
            worker[:12], ",".join(missing), "harness " if harness else "", " (they started after it)" if late else "")
    return 3, "waiting: run(s) %s not yet started beside the granted worker" % ",".join(missing)


def k3_events_judge(text, granted, ungranted, refused, worker):
    """[(result, text)] for K3's short-lived containers (the granted run's gates and verifiers; the ungranted runs' every
    container). Pure. BLOCKED where evidence is missing, never PASS."""
    out = []

    def res(kind, ok, text, blocked=False):
        out.append(("BLOCKED" if blocked else ("PASS" if ok else "FAIL"), text))
    try:
        recs, started, clean = load_events(text)
    except ValueError as e:
        return [("BLOCKED", "K3ev: the event stream is malformed (%s)" % e)]
    res("collector", started and clean, "K3ev: the event collector started before the first K3 submit and stopped cleanly",
        blocked=not (started and clean))
    iv = intervals(recs)
    sides = {"granted": granted, "ungranted": ungranted, "refused": refused}
    durable = {}
    for side, fx in sides.items():
        for t in fx.get("tasks") or []:
            for at in t.get("attempts") or []:
                durable[at.get("attempt_id")] = (side, t.get("ref"), at)
    exposed = {e.get("attempt_id") for fx in sides.values() for e in fx.get("exposures") or []}
    consumed = {a.get("attempt_id") for fx in sides.values() for a in fx.get("a1") or []}
    runs = {side: (fx.get("run") or {}).get("run_id") for side, fx in sides.items()}
    ours = [c for c in iv.values() if c["run"] in set(runs.values())]
    # every wf-* container in the stream is correlated: one of the three runs with an attempt label, or the runtime's canary
    foreign = sorted(c["name"] or c["id"][:12] for c in iv.values()
                     if not (str(c["name"] or "").startswith("wf-canary-"))
                     and (c["run"] not in set(runs.values()) or not c["attempt"]))
    res("labels", not foreign, "K3ev: every wf-* container in the stream carries a run of this phase and an attempt "
        "(uncorrelated: %s)" % (foreign or "none"), blocked=bool(foreign))
    alive = sorted(c["name"] for c in ours if c["start"] is not None and c["die"] is None)
    late = STOP_T[0] is not None and any(int(r["t"]) > int(STOP_T[0]) for r in recs if r.get("t") is not None)
    res("complete", not alive and not late, "K3ev: the stream holds every container's end before the collector stopped "
        "(still running at the stop: %s)" % (alive or "none"), blocked=bool(alive or late))
    # reconciliation, both ways
    orphan = [c["name"] for c in ours if c["attempt"] and c["attempt"] not in durable]
    res("reconcile", not orphan, "K3ev: every container of the three runs in the stream belongs to a durable attempt "
        "(%d containers; orphans %s)" % (len(ours), orphan or "none"), blocked=bool(orphan))
    launched_att = {c["attempt"] for c in ours if c["kind"] == "wrk"}
    # the attempts that launch a short-lived worker: the gates and their history verifiers (approval and close tasks run
    # no container; the ungranted runs' harness attempts are refused before launch, launched false, judged by k3judge)
    want = [(aid, side, ref) for aid, (side, ref, at) in durable.items()
            if (ref in ("prepare", "verify") or "#hv" in str(ref)) and at.get("launched") is not False]
    nowrk = [(side, ref) for aid, side, ref in want if aid not in launched_att]
    res("coverage", not nowrk, "K3ev: every launched short-lived attempt of the durable records has its worker container "
        "in the stream (%d attempts; without a container: %s)" % (len(want), nowrk or "none"), blocked=bool(nowrk))
    # the short-lived containers judged here
    short = [c for c in ours if not (durable.get(c["attempt"], ("", "", {}))[0] == "granted"
                                     and durable.get(c["attempt"], ("", "", {}))[1] in ("execute", "review"))]
    miss = [c["name"] for c in short if not c["created"] or c["config"] is None]
    res("config", not miss, "K3ev: the launch configuration of every short-lived container was read at its create event "
        "(%d; missed %s)" % (len(short), miss or "none"), blocked=bool(miss))
    # the launch path, independently of the product's records: grants are read only by the bootstrap, on stdin, and the
    # product launches the bootstrap protocol if and only if an attempt carries grants (forgeworker/backends/base.py
    # check_launch). A short-lived worker without the bootstrap command and with stdin closed cannot receive a value.
    boot = sorted(c["name"] for c in short if c["config"] and (c["config"].get("bootstrap")
                                                                 or (c["kind"] == "wrk" and (c["config"].get("open_stdin")
                                                                                            or c["config"].get("attach_stdin")))))
    res("launch-path", not boot, "K3ev: no short-lived container is launched with the bootstrap, and no short-lived "
        "worker with stdin open (%d read; violating: %s)" % (len([c for c in short if c["config"]]), boot or "none"))
    gwk = [c for c in ours if c["kind"] == "wrk" and durable.get(c["attempt"], ("", "", {}))[0] == "granted"
           and durable.get(c["attempt"], ("", "", {}))[1] in ("execute", "review")]
    gok = bool(gwk) and all(c["config"] and c["config"].get("bootstrap") and c["config"].get("open_stdin") for c in gwk)
    res("launch-positive", gok, "K3ev positive control: the granted execute and review workers are launched with the "
        "bootstrap and stdin open, as read the same way (%d)" % len(gwk),
        blocked=not gwk or any(c["config"] is None for c in gwk))
    hit = [c["name"] for c in short if c["config"] and c["config"]["value_hits"]]
    res("absent-config", not hit, "K3ev: the value is absent from every short-lived container's launch configuration, "
        "in every encoding (%d read; present in %s)" % (len([c for c in short if c["config"]]), hit or "none"))
    # the delivery path: exposure row and A1 consumption exactly for the granted harness attempts
    granted_h = {aid for aid, (side, ref, at) in durable.items() if side == "granted" and ref in ("execute", "review")
                 and at.get("launched") is not False}
    res("delivery-positive", bool(granted_h) and granted_h <= exposed and granted_h <= consumed,
        "K3ev positive control: each granted harness attempt has its exposure row and its consumed A1 record (%d)"
        % len(granted_h), blocked=not granted_h)
    bad = sorted({(durable[c["attempt"]][0], durable[c["attempt"]][1]) for c in short
                  if c["attempt"] in durable and (c["attempt"] in exposed or c["attempt"] in consumed)})
    res("delivery-absent", not bad, "K3ev: no short-lived container's attempt has an exposure row or a consumed A1 record, "
        "so the product delivered nothing to it (forgeworker.credentials.deliver refuses without an exposure receipt) "
        "(%s)" % (bad or "none"))
    gates = [c for c in short if durable.get(c["attempt"], ("", "", {}))[1] in ("prepare", "verify") and c["kind"] == "wrk"]
    res("gates", bool(gates), "K3ev: gate attempts' containers evidenced (%d, of runs %s)" % (
        len(gates), sorted({durable[c["attempt"]][0] for c in gates})), blocked=not gates)
    # concurrency against the granted execute worker, from the stream itself
    w = [c for cid, c in iv.items() if worker and cid.startswith(worker)]
    if not w or w[0]["start"] is None or w[0]["die"] is None:
        res("conc", False, "K3ev: the granted execute worker's start and end are in the stream", blocked=True)
    else:
        w0, w1 = w[0]["start"], w[0]["die"]
        for side in ("ungranted", "refused"):
            cs = [c for c in short if c["run"] == runs[side] and c["start"] is not None and c["kind"] == "wrk"]
            co = [c for c in cs if w0 <= c["start"] < w1]
            res("conc-" + side, bool(co), "K3ev: run %s (%s): %d of its %d worker containers started while the granted execute "
                "worker was running (%s)" % (runs[side], side, len(co), len(cs),
                                              ", ".join(sorted({c["kind"] or "?" for c in co})) or "none"))
    return out


# ── §7.62: the runtime's canaries, judged by ownership provenance (not by names or counts alone) ──────────────────

# §7.64.1: PID 1's own journal records of one runtime-directory cycle. Only entries whose trusted _PID is 1 and whose
# UNIT is the given unit count; the stop job of the OLD invocation must be recorded done strictly before the start job
# of the NEW one (journal sequence number when the entries share a sequence id, else the order journalctl returned).
# A job record is recognised by systemd's message id or by its JOB_TYPE/JOB_RESULT fields (both written by PID 1).
UNIT_STOPPED, UNIT_STARTED = "9d1aaa27d60140bd96365438aad20286", "39f53479d3a045ac8e11786248231fbf"


def rtdir_cycle(unit, inv0, inv1, journal_lines):
    hexid = re.compile(r"^[0-9a-f]{32}$")
    if not (hexid.match(inv0 or "") and hexid.match(inv1 or "")):
        return ["an invocation id is not 32 hex characters (%r, %r)" % (inv0, inv1)]
    if inv0 == inv1:
        return ["the invocation did not change (%s)" % inv0[:8]]
    stops, starts, ids = [], [], set()
    for pos, line in enumerate(journal_lines):
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            return ["an unreadable journal line at %d" % pos]
        if str(e.get("_PID")) != "1" or e.get("UNIT") != unit:
            continue
        mid, jt, jr = e.get("MESSAGE_ID"), e.get("JOB_TYPE"), e.get("JOB_RESULT")
        seq = (e.get("__SEQNUM_ID"), int(e["__SEQNUM"])) if str(e.get("__SEQNUM", "")).isdigit() else None
        ids.add(seq[0] if seq else None)
        rec = (seq[1] if seq else None, pos, e.get("INVOCATION_ID"))
        if mid == UNIT_STOPPED or (jt == "stop" and jr == "done"):
            stops.append(rec)
        elif mid == UNIT_STARTED or (jt == "start" and jr == "done"):
            starts.append(rec)
    stop = [r for r in stops if r[2] == inv0]
    start = [r for r in starts if r[2] == inv1]
    if len(stop) != 1:
        return ["PID 1 recorded %d completed stop job(s) of the old invocation %s (one expected)" % (len(stop), inv0[:8])]
    if len(start) != 1:
        return ["PID 1 recorded %d completed start job(s) of the new invocation %s (one expected)" % (len(start), inv1[:8])]
    order = 0 if (len(ids) == 1 and None not in ids) else 1
    if not stop[0][order] < start[0][order]:
        return ["the old invocation's stop is not recorded before the new invocation's start"]
    return []


# §7.64.3 reboot: after a real reboot only the new boot's start record exists (the old boot's stop may never reach the
# journal). Required: exactly one completed start job of the new invocation, written by PID 1 of the CURRENT boot.
def rtdir_boot_start(unit, inv1, boot_id, journal_lines):
    hexid = re.compile(r"^[0-9a-f]{32}$")
    if not (hexid.match(inv1 or "") and hexid.match(boot_id or "")):
        return ["the invocation or boot id is not 32 hex characters (%r, %r)" % (inv1, boot_id)]
    starts = 0
    for pos, line in enumerate(journal_lines):
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            return ["an unreadable journal line at %d" % pos]
        if str(e.get("_PID")) != "1" or e.get("UNIT") != unit or e.get("INVOCATION_ID") != inv1:
            continue
        if e.get("MESSAGE_ID") == UNIT_STARTED or (e.get("JOB_TYPE") == "start" and e.get("JOB_RESULT") == "done"):
            if e.get("_BOOT_ID") != boot_id:
                return ["the start record of %s belongs to another boot" % inv1[:8]]
            starts += 1
    if starts != 1:
        return ["PID 1 of this boot recorded %d completed start job(s) of %s (one expected)" % (starts, inv1[:8])]
    return []

def canary_provenance(record, journal_lines, containers):
    """`record` is the runtime's runtime.json, `journal_lines` its rt.journal lines, `containers` the daemon's inspect of
    every container carrying the canary role or a canary name. Exactly one canary runs, and it is the record's current
    canary (id, runtime label, nonce). Every other one has exited, carries this runtime's label and the canary role, and
    its id was journaled by this runtime as a canary it created (`registered.canary`, `epoch.changed.to`) or is in the
    record's retained history. Anything else is unproven. Returns (problems, {"current", "historical", "unproven"})."""
    problems = []
    rid = record.get("runtime_id")
    cur = record.get("canary") or {}
    made = set()
    for line in journal_lines:
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            problems.append("rt.journal holds a line that is not JSON")
            continue
        if e.get("runtime") not in (None, rid):
            continue
        if e.get("ev") == "registered" and isinstance(e.get("canary"), str):
            made.add(e["canary"])
        if e.get("ev") == "epoch.changed" and isinstance(e.get("to"), str):
            made.add(e["to"])
    made |= {x.get("id") for x in record.get("epochs") or [] if isinstance(x, dict)}
    running, historical, unproven = [], [], []
    for c in containers:
        cid, name = c.get("Id"), (c.get("Name") or "").lstrip("/")
        labels = (c.get("Config") or {}).get("Labels") or {}
        ours = labels.get("wf.role") == "canary" and labels.get("wf.runtime") == rid
        if (c.get("State") or {}).get("Running"):
            running.append(c)
            if not (cid == cur.get("id") and ours and labels.get("wf.nonce") == cur.get("nonce")):
                unproven.append(name or cid)
                problems.append("a running canary-like container is not the record's current canary: %s" % (name or cid))
        elif ours and cid in made:
            historical.append(cid)
        else:
            unproven.append(name or cid)
            problems.append("an exited canary-like container has no provenance from this runtime: %s" % (name or cid))
    if len(running) != 1:
        problems.append("%d running canaries, not exactly one" % len(running))
    if not any(c.get("Id") == cur.get("id") for c in running):
        problems.append("the record's current canary does not run")
    return problems, {"current": cur.get("id"), "historical": sorted(historical), "unproven": sorted(unproven)}


def main(argv):
    ap = argparse.ArgumentParser(prog="wf008c-g1-node.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("netdriver")
    s.add_argument("--uid", type=int, required=True)
    s = sub.add_parser("a20")
    s.add_argument("--uid", type=int, required=True)
    s.add_argument("--gid", type=int, required=True)
    s = sub.add_parser("k3")
    s.add_argument("--expected", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--seconds", type=float, default=1800)
    s.add_argument("--interval", type=float, default=0.25)
    s.add_argument("--stop-file", dest="stop_file")
    s.add_argument("--parent", type=int, help="stop when this process (the driver's phase) is gone")
    s.add_argument("--name", help="the granted slot's variable: the probe's own named test, per process")
    s.add_argument("docker", nargs="+")
    s = sub.add_parser("k3judge")
    s.add_argument("--summary", required=True)
    s.add_argument("--granted", required=True)
    s.add_argument("--ungranted", required=True)
    s.add_argument("--refused")
    s = sub.add_parser("k3dualjudge")
    s.add_argument("--summary", required=True)
    s.add_argument("--granted", required=True)
    s.add_argument("--ungranted", required=True)
    s.add_argument("--events")
    s.add_argument("--allowed")
    s = sub.add_parser("k3events")
    s.add_argument("--sock", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--seconds", type=float, default=3600)
    s.add_argument("--stop-file", dest="stop_file")
    s.add_argument("--parent", type=int)
    s = sub.add_parser("k3evjudge")
    s.add_argument("--events", required=True)
    s.add_argument("--granted", required=True)
    s.add_argument("--ungranted", required=True)
    s.add_argument("--refused", required=True)
    s.add_argument("--worker", required=True)
    s = sub.add_parser("colive")
    s.add_argument("--ticks", required=True)
    s.add_argument("--worker", required=True)
    s.add_argument("--run", action="append", default=[], dest="runs")
    s.add_argument("--harness", action="store_true", help="count a run only through its harness worker (wrk + egr relay)")
    s.add_argument("--events", action="store_true", help="TICKS is the k3events stream")
    s = sub.add_parser("leaks")
    s.add_argument("--label", required=True)
    s.add_argument("--journal", action="store_true")
    s.add_argument("--proc", action="store_true")
    s.add_argument("--exclude", action="append", default=[])
    s.add_argument("--exempt-env-pidns", dest="exempt", action="append", default=[], type=int)
    s.add_argument("--exempt-controller-attempt", dest="ctl_attempt")
    s.add_argument("--exempt-controller-run", dest="ctl_run")
    s.add_argument("--exempt-controller-slot", dest="ctl_slot")
    s.add_argument("--service-uid", dest="ctl_uid", type=int)
    s.add_argument("--service-pid", dest="ctl_ppid", type=int)
    s.add_argument("paths", nargs="*")
    s = sub.add_parser("inotify")
    s.add_argument("--out", required=True)
    s.add_argument("--stop-file", dest="stop_file")
    s.add_argument("--parent", type=int)
    s.add_argument("--seconds", type=float, default=7200)
    s.add_argument("paths", nargs="+")
    s = sub.add_parser("rtdircycle")
    s.add_argument("--unit", required=True)
    s.add_argument("--inv0", required=True)
    s.add_argument("--inv1", required=True)
    s.add_argument("--journal", required=True)
    s = sub.add_parser("rtdirboot")
    s.add_argument("--unit", required=True)
    s.add_argument("--inv1", required=True)
    s.add_argument("--boot-id", dest="boot_id", required=True)
    s.add_argument("--journal", required=True)
    s = sub.add_parser("canaries")
    s.add_argument("--record", required=True)
    s.add_argument("--journal", required=True)
    s.add_argument("--inspect", required=True)
    s = sub.add_parser("inotifyjudge")
    s.add_argument("--doc", required=True)
    s.add_argument("--control-before", dest="control_before", type=float, required=True)
    s.add_argument("--t0", type=float, required=True)
    s.add_argument("--t1", type=float, required=True)
    s.add_argument("--require", action="append", default=[])
    a = ap.parse_args(argv)
    if a.cmd == "rtdircycle":
        problems = rtdir_cycle(a.unit, a.inv0, a.inv1, open(a.journal).read().splitlines())
        print(json.dumps({"problems": problems}))
        return 1 if problems else 0
    if a.cmd == "rtdirboot":
        problems = rtdir_boot_start(a.unit, a.inv1, a.boot_id, open(a.journal).read().splitlines())
        print(json.dumps({"problems": problems}))
        return 1 if problems else 0
    if a.cmd == "canaries":
        with open(a.inspect) as f:
            raw = f.read().strip()
        problems, out = canary_provenance(json.load(open(a.record)), open(a.journal).read().splitlines(),
                                          json.loads(raw) if raw else [])
        out["problems"] = problems
        print(json.dumps(out, sort_keys=True))
        return 1 if problems else 0
    if a.cmd == "k3judge":
        res = k3_judge(json.load(open(a.summary)), json.load(open(a.granted)), json.load(open(a.ungranted)),
                       json.load(open(a.refused)) if a.refused else None)
        for r, t in res:
            ev("K3", r, t)
        return 1 if FAILS else 0
    if a.cmd == "k3dualjudge":
        evs = load_events(open(a.events).read()) if a.events else None
        sig = egress_probe_signature(a.allowed) if a.allowed else None
        for r, t in k3dual_judge(json.load(open(a.summary)), json.load(open(a.granted)), json.load(open(a.ungranted)),
                                 events=evs, probe_sig=sig):
            ev("K3", r, t)
        return 1 if FAILS else 0
    if a.cmd == "colive":
        if not a.events:
            print("refused: only the daemon event stream is judged (--events); a poll cannot see 40-90 ms containers")
            return 1
        code, detail = colive_events(open(a.ticks).read(), a.worker, a.runs, harness=a.harness)
        print(detail)
        return code
    if a.cmd == "k3evjudge":
        res = k3_events_judge(open(a.events).read(), json.load(open(a.granted)), json.load(open(a.ungranted)),
                              json.load(open(a.refused)), a.worker)
        for r, t in res:
            ev("K3", r, t)
        return 1 if any(r == "FAIL" for r, _ in res) else (4 if any(r == "BLOCKED" for r, _ in res) else 0)
    if a.cmd == "inotifyjudge":
        for r, t in inotify_judge(json.load(open(a.doc)), a.control_before, (a.t0, a.t1), a.require):
            ev("K6", r, t)
        return 1 if FAILS else 0
    if os.geteuid() != 0:
        print("refused: run as guest root (it reads every process and the service's state)", file=sys.stderr)
        return 2
    if a.cmd == "netdriver":
        netdriver(a.uid)
    elif a.cmd == "a20":
        a20(a.uid, a.gid)
    elif a.cmd == "k3events":
        value = sys.stdin.read().strip("\n")
        if len(value) < 16:
            print("refused: the secret on stdin is missing or too short", file=sys.stderr)
            return 2
        return k3_events(value, a.sock, a.out, a.seconds, a.stop_file, a.parent)
    elif a.cmd == "k3":
        value = sys.stdin.read().strip("\n")
        if len(value) < 16 or not re.fullmatch(r"[0-9a-f]{64}", a.expected):
            print("refused: the secret on stdin is missing or too short, or --expected is not 64 lowercase hex", file=sys.stderr)
            return 2
        doc = k3_sample(value, a.expected, a.out, a.seconds, a.interval, a.stop_file, a.docker, parent=a.parent, name=a.name)
        del value
        ev("K3", "OBSERVED", "sampler finished: %d tick(s), %d container(s)" % (doc["ticks"], len(doc["containers"])))
    elif a.cmd == "inotify":
        doc = inotify_watch(a.paths, a.out, a.stop_file, a.parent, a.seconds)
        ev("K6", "OBSERVED", "inotify watch finished: %d event(s) on %s" % (len(doc["events"]), doc["watched"]))
    else:
        ctl = None
        if a.ctl_attempt:
            if not (a.ctl_slot and a.ctl_uid is not None and a.ctl_ppid and a.ctl_run):
                print("refused: --exempt-controller-attempt needs --exempt-controller-run, --exempt-controller-slot, "
                      "--service-uid and --service-pid", file=sys.stderr)
                return 2
            ctl = {"attempt": a.ctl_attempt, "run": a.ctl_run, "slot": a.ctl_slot, "uid": a.ctl_uid, "ppid": a.ctl_ppid}
        rc = leaks(a.label, a.paths, a.journal, a.proc, a.exclude, a.exempt, controller=ctl)
        if rc == 2:
            return 2
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
