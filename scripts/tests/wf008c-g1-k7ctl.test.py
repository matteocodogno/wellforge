#!/usr/bin/env python3
"""K7 as amended by the operator (2026-12-20): besides the granted worker, ONLY the granted attempt's own trusted controller
may hold its granted slot (wf008c-g1-node.py `controller_binding`, used by `leaks --proc --exempt-controller-*`).

Deterministic, Docker-free: a FAKE /proc tree (cmdline, environ, status, stat, cgroup, ns/pid) and the controller's
request.json under a temp scratch root. The exemption must bind the exact controller: its argv shape and interpreter, the
service uid, the service main process as parent, session leader, the node service's cgroup, a non-dumpable /proc entry,
its request bound to the granted run and attempt and granting exactly the slot, an environment of exactly PATH=/usr/bin:/bin
and the slot, the value only under the slot and never in argv; exactly one such process; its children and session members
are searched like every other process.

NEGATIVE CONTROLS: each binding condition broken alone fails the search; a second qualifying controller fails; a child of
the controller holding the value fails; no controller at all fails the second positive control; the worker exemption alone
(the pre-amendment judge) fails on the controller.
Run: python3 scripts/tests/wf008c-g1-k7ctl.test.py
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("g1node", os.path.join(HERE, "wf008c-g1-node.py"))
node = importlib.util.module_from_spec(spec)
spec.loader.exec_module(node)

VALUE = "wf-synthetic-k7ctl-" + "q" * 24
SLOT = "WF008C_SYNTHETIC"
RUN, ATT = "2026-12-20T13-37-50Z-headless-0001-accept-97444637", "attempt-f77df462b11b45e088e27619fd1e1838"
UID, MAIN = 300, 4000
FAILS = []


def check(desc, ok):
    print("%s %s" % ("PASS" if ok else "FAIL", desc))
    if not ok:
        FAILS.append(desc)


class World:
    def __init__(self, tmp):
        self.tmp = tmp
        self.proc = os.path.join(tmp, "proc")
        self.py = os.path.join(tmp, "opt/wellforge/python/")
        self.rel = os.path.join(tmp, "opt/wellforge/releases/")
        self.scratch = os.path.join(tmp, "var/lib/wellforge/state/scratch/")
        os.makedirs(self.proc)

    def add(self, pid, *, ns="host", argv=(b"/bin/sh",), env=(b"PATH=/usr/bin",), uid=UID, ppid=1, sid=None,
            cgroup="0::/system.slice/wellforge-node.service"):
        d = os.path.join(self.proc, str(pid))
        os.makedirs(os.path.join(d, "ns"))
        os.symlink("pid:[%s]" % ns, os.path.join(d, "ns", "pid"))
        for name, data in (("cmdline", b"\0".join(argv) + b"\0"), ("environ", b"\0".join(env) + b"\0"),
                           ("status", ("Name:\tx\nPPid:\t%d\nUid:\t%d\t%d\t%d\t%d\n" % ((ppid,) + (uid,) * 4)).encode()),
                           ("stat", ("%d (x) S %d 1 %d 0\n" % (pid, ppid, sid if sid is not None else pid)).encode()),
                           ("cgroup", (cgroup + "\n").encode())):
            with open(os.path.join(d, name), "wb") as f:
                f.write(data)

    def controller(self, pid, *, run=RUN, att=ATT, grants=("WF008C_SYNTHETIC=env:" + SLOT,), env=None, argv=None, **kw):
        cdir = os.path.join(self.scratch, "ctl-%016x" % pid)
        os.makedirs(cdir)
        with open(os.path.join(cdir, "request.json"), "w") as f:
            json.dump({"run_id": run, "attempt_id": att, "grants": list(grants)}, f)
        py = (self.py + "cpython/bin/python3.13").encode()
        a = argv or [py, b"-I", b"-S", (self.rel + "2.83.0-x/wellforge/forge-worker.py").encode(), b"controller", b"--mode",
                     b"run", b"--request", os.path.join(cdir, "request.json").encode(), b"--result",
                     os.path.join(cdir, "result.json").encode(), b"--data-root", b"/var/lib/wellforge/home/docker"]
        e = env if env is not None else [b"PATH=/usr/bin:/bin", (SLOT + "=" + VALUE).encode()]
        kw.setdefault("ppid", MAIN)
        self.add(pid, argv=a, env=e, **kw)

    def ctl(self, **over):
        c = {"attempt": ATT, "run": RUN, "slot": SLOT, "uid": UID, "ppid": MAIN, "python": self.py, "releases": self.rel,
             "scratch": self.scratch, "proc_owner": os.getuid()}
        c.update(over)
        return c


def search(w, controller, exempt=(4100,)):
    out = io.StringIO()
    old = sys.stdin
    sys.stdin = io.StringIO(VALUE)
    try:
        with contextlib.redirect_stdout(out):
            rc = node.leaks("t", [], False, True, (), list(exempt), proc_root=w.proc, controller=controller)
    finally:
        sys.stdin = old
    return rc, out.getvalue()


def scene(tmp, ctl_kw=None, extra=None):
    w = World(tmp)
    w.add(MAIN, argv=[b"python3", b"forge-node.py", b"service"], env=[b"PATH=/usr/bin"], ppid=1)
    w.add(4100, ns="worker", env=[b"PATH=/usr/bin", (SLOT + "=" + VALUE).encode()])       # the granted worker
    w.add(4101, ns="worker", env=[b"PATH=/usr/bin"])
    w.add(4200, env=[b"PATH=/usr/bin"], ppid=MAIN)                                      # some other node process
    w.controller(4300, **(ctl_kw or {}))
    if extra:
        extra(w)
    return w


def fresh(tmp):
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)


def main():
    tmp = tempfile.mkdtemp(prefix="wf008c-k7ctl-")
    try:
        w = scene(tmp)
        rc, out = search(w, w.ctl())
        check("clean scene: rc 0, the controller exempted, both positive controls PASS (%s)" % out.count("FAIL"),
              rc == 0 and "FAIL" not in out and "trusted controller (pid 4300" in out and out.count("PASS") >= 3)
        check("the output never contains the value", VALUE not in out)

        fresh(tmp)
        w = scene(tmp)
        rc, out = search(w, None)
        check("NEGATIVE: the pre-amendment judge (worker exemption only) fails on the controller", rc != 0)

        cases = [
            ("wrong uid", {"uid": 0}, None, None),
            ("wrong parent", None, None, {"ppid": 1}),
            ("wrong cgroup", None, None, {"cgroup": "0::/user.slice/x.scope"}),
            ("not session leader", None, None, {"sid": 4000}),
            ("request for another attempt", None, {"att": "attempt-other"}, None),
            ("request for another run", None, {"run": "other-run"}, None),
            ("request grants another slot too", None, {"grants": ("A=env:" + SLOT, "B=env:OTHER")}, None),
            ("extra environment variable", None, {"env": [b"PATH=/usr/bin:/bin", (SLOT + "=" + VALUE).encode(), b"X=1"]}, None),
            ("value under another name", None, {"env": [b"PATH=/usr/bin:/bin", ("OTHER=" + VALUE).encode()]}, None),
            ("wrong PATH", None, {"env": [b"PATH=/usr/local/bin", (SLOT + "=" + VALUE).encode()]}, None),
            ("dumpable (proc entry owned by its uid)", {"proc_owner": os.getuid() + 1}, None, None),
            ("argv not the controller's", None, {"argv": [b"/usr/bin/python3", b"evil.py"]}, None),
        ]
        for name, ctl_over, ctl_kw, add_kw in cases:
            fresh(tmp)
            kw = dict(ctl_kw or {})
            kw.update(add_kw or {})
            w = scene(tmp, ctl_kw=kw)
            rc, out = search(w, w.ctl(**(ctl_over or {})))
            check("NEGATIVE: %s fails" % name, rc != 0 and "FAIL" in out)

        fresh(tmp)
        w = scene(tmp)
        cdir = [d for d in os.listdir(w.scratch)][0]
        a = open(os.path.join(w.proc, "4300", "cmdline"), "rb").read() + VALUE.encode() + b"\0"
        with open(os.path.join(w.proc, "4300", "cmdline"), "wb") as f:
            f.write(a)
        rc, out = search(w, w.ctl())
        check("NEGATIVE: the value in the controller's argv fails", rc != 0)

        fresh(tmp)
        w = scene(tmp, extra=lambda w: w.add(4301, env=[(SLOT + "=" + VALUE).encode()], ppid=4300, sid=4300))
        rc, out = search(w, w.ctl())
        check("NEGATIVE: a child of the controller holding the value fails (no propagation)", rc != 0)

        fresh(tmp)
        w = scene(tmp, extra=lambda w: w.add(4302, env=[b"PATH=/usr/bin"], ppid=4300, sid=4300))
        rc, out = search(w, w.ctl())
        check("a clean child is searched and counted, and passes", rc == 0 and "1 child or same-session" in out)

        fresh(tmp)
        w = scene(tmp, extra=lambda w: w.controller(4400))
        rc, out = search(w, w.ctl())
        check("NEGATIVE: two processes qualifying as the controller fail", rc != 0)

        fresh(tmp)
        w = World(tmp)
        w.add(MAIN, env=[b"PATH=/usr/bin"])
        w.add(4100, ns="worker", env=[(SLOT + "=" + VALUE).encode()])
        rc, out = search(w, w.ctl())
        check("NEGATIVE: no controller holding the value fails the second positive control", rc != 0)

        fresh(tmp)
        w = scene(tmp, extra=lambda w: w.add(4500, env=[(SLOT + "=" + VALUE).encode()], ppid=MAIN))
        rc, out = search(w, w.ctl())
        check("NEGATIVE: another node process holding the value fails", rc != 0 and "process 4500" in out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n%d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
