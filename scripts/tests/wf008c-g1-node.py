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
Exit status: 0 all PASS/OBSERVED, 1 any FAIL, 2 usage.
"""
import argparse
import base64
import os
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


def leaks(label, paths, journal, proc):
    value = sys.stdin.read().strip("\n")
    if len(value) < 16:
        print("refused: the secret on stdin is missing or too short", file=sys.stderr)
        return 2
    needles = _needles(value)
    del value
    total = 0
    for root in paths:
        counts = {k: 0 for k in needles}
        files = unread = 0
        if not os.path.lexists(root):
            ev("K7", "OBSERVED", "%s %s: absent" % (label, root))
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            if dirpath.startswith(("/proc", "/sys", "/dev")):
                dirnames[:] = []
                continue
            for fn in filenames:
                p = os.path.join(dirpath, fn)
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
        ev("K7", "PASS" if hits == 0 else "FAIL", "%s %s: %d file(s) searched, %d unreadable, hits %s" % (
            label, root, files, unread, ",".join("%s=%d" % kv for kv in sorted(counts.items()))))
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
        seen = 0
        me = str(os.getpid())
        for pid in _pids():
            if pid == me:
                continue
            for what in ("cmdline", "environ"):
                try:
                    with open("/proc/%s/%s" % (pid, what), "rb") as f:
                        _count_stream(f, needles, counts)
                except OSError:
                    continue
            seen += 1
        hits = sum(counts.values())
        total += hits
        ev("K7", "PASS" if hits == 0 else "FAIL", "%s live processes: %d argv+environ snapshot(s), hits %s" % (
            label, seen, ",".join("%s=%d" % kv for kv in sorted(counts.items()))))
    needles.clear()
    return 1 if total else 0


def main(argv):
    ap = argparse.ArgumentParser(prog="wf008c-g1-node.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("netdriver")
    s.add_argument("--uid", type=int, required=True)
    s = sub.add_parser("a20")
    s.add_argument("--uid", type=int, required=True)
    s.add_argument("--gid", type=int, required=True)
    s = sub.add_parser("leaks")
    s.add_argument("--label", required=True)
    s.add_argument("--journal", action="store_true")
    s.add_argument("--proc", action="store_true")
    s.add_argument("paths", nargs="*")
    a = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("refused: run as guest root (it reads every process and the service's state)", file=sys.stderr)
        return 2
    if a.cmd == "netdriver":
        netdriver(a.uid)
    elif a.cmd == "a20":
        a20(a.uid, a.gid)
    else:
        rc = leaks(a.label, a.paths, a.journal, a.proc)
        if rc == 2:
            return 2
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
