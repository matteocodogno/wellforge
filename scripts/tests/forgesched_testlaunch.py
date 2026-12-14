"""Test-only launcher for the forgesched supervisor suites (WF-009 T8/T10). NOT shipped.

Lives in scripts/tests because it drives the execution adapters in adapters/runtime, which the shipped plugin never
names (harness-runtime.test.py): `serve` loads adapters from runner.json and refuses every test double; tests inject
the fake adapter in-process through `World.supervisor(...)` instead.

* `World`: a source repository with a spec, a private state dir (runner.json with NO adapter, operators.json),
  the real `RunRepo` (`<state>/repo.git`), the real store on it, a `FakeClock`, the real submit pipeline.
* `HostDouble`: a `run_attempt` DOUBLE for result mapping. It does what WF-008A's host backend does to a workspace
  (checks the input tree out of repo.git into a fresh directory under the scratch root, runs the request's argv -
  `wsinit.py` first, then the fake worker - in it, captures stdout+stderr into `<runs_root>/<run>/<attempt>/output.log`)
  and returns a WF-008A result dict (`status`, `exit`, `workspace`, `blocking`). It is NOT a controller: no lease,
  no fence, no process-group verification. `script(req) -> dict | None` overrides the result per attempt (a refusal,
  a timeout, `termination_unverified`, ...) so every status of the mapping table can be produced.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPTS = os.path.join(REPO_ROOT, "wellforge-plugin", "scripts")
PLUGIN_TESTS = os.path.join(SCRIPTS, "tests")
RUNTIME = os.path.join(REPO_ROOT, "adapters", "runtime")
for p in (SCRIPTS, PLUGIN_TESTS, RUNTIME):
    if p not in sys.path:
        sys.path.insert(0, p)

from forgerun import FakeClock, Store  # noqa: E402
from forgesched import config as CF  # noqa: E402
from forgesched import delivery as DL  # noqa: E402
from forgesched import request as R  # noqa: E402
from forgesched import supervisor as SV  # noqa: E402
from forgeworker import cancel as CN  # noqa: E402
from wellforge_harness import execution as EXEC  # noqa: E402
from wellforge_harness.fake import FakeExecutionAdapter  # noqa: E402

GITENV = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_AUTHOR_DATE="1700000000 +0000",
              GIT_COMMITTER_DATE="1700000000 +0000")
SPEC = ("---\nid: 1\nrisk: low\nrigor: production\nprofile: native\nfootprint:\n  - src/**\n  - docs/**\n---\n\n# Demo\n\n"
        "## Goal\n\nDo it.\n\n- AC-1: done\n")


def git(cwd, *args, check=True):
    return subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, check=check,
                          env=GITENV).stdout.strip()


def sticky(path):
    while True:
        if os.stat(path).st_mode & 0o1000:
            return True
        if os.path.dirname(path) == path:
            return False
        path = os.path.dirname(path)


def write_private(path, obj):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, json.dumps(obj).encode())
    os.close(fd)


def fake_adapters(script=None, **kw):
    """The fake adapter injected in-process, with its contract module (LaunchContext, usage_delta)."""
    a = FakeExecutionAdapter(python=sys.executable, script=script or EXEC_DEFAULT, **kw)
    return {"fake": a}, {"fake": EXEC}


EXEC_DEFAULT = ({"do": "init"}, {"do": "final", "text": "done"}, {"do": "result", "status": "success"})


class World:
    def __init__(self, root=None, *, files=None, baseline=None, clock="2026-12-11T10:00:00.000000Z", concurrency=4):
        """`baseline`: files committed FIRST, on their own, before the spec's commit (the plugin's documented order: work
        before the spec's commit is the baseline; a real gate's predating check refuses work committed with the spec)."""
        self.root = os.path.realpath(root or tempfile.mkdtemp(prefix="fsup"))
        self.src = os.path.join(self.root, "src-repo")
        os.makedirs(os.path.join(self.src, "specs", "0001-demo"))
        git(self.src, "init", "-q", "-b", "main")
        git(self.src, "config", "user.email", "t@t")
        git(self.src, "config", "user.name", "T")
        if baseline:
            for rel, text in baseline.items():
                p = os.path.join(self.src, rel)
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w") as f:
                    f.write(text)
            git(self.src, "add", "-A")
            git(self.src, "commit", "-q", "-m", "chore: baseline")
        with open(os.path.join(self.src, "specs", "0001-demo", "spec.md"), "w") as f:
            f.write(SPEC)
        for rel, text in (files or {}).items():
            p = os.path.join(self.src, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write(text)
        git(self.src, "add", "-A")
        git(self.src, "commit", "-q", "-m", "init")
        self.base = git(self.src, "rev-parse", "HEAD")
        self.state = os.path.join(self.root, "st")
        os.makedirs(self.state, 0o700)
        os.chmod(self.state, 0o700)
        self.allow_sticky = sticky(self.root)
        write_private(os.path.join(self.state, "runner.json"),
                      {"schema": CF.SCHEMA, "adapters": {}, "verification": ["native-gate"],
                       "node": {"concurrency": concurrency, "run_concurrency": concurrency}})
        write_private(os.path.join(self.state, "operators.json"),
                      {"operators": [{"uid": os.geteuid(), "roles": ["operator", "approver"]}]})
        self.run_repo = DL.RunRepo(self.state, allow_sticky=self.allow_sticky)
        self.cfg = CF.load(self.state, allow_sticky=self.allow_sticky)
        self.clock = FakeClock(clock) if clock else None       # None: the real clock (a real controller reads it)
        self.store = Store.open(self.run_repo.path, clock=self.clock)
        self._n = 0

    def commit_src(self, files, message="more"):
        for rel, text in files.items():
            p = os.path.join(self.src, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write(text)
        git(self.src, "add", "-A")
        git(self.src, "commit", "-q", "-m", message)
        self.base = git(self.src, "rev-parse", "HEAD")
        return self.base

    def submit(self, adapters, *, profile="native", paths=("src/**",), preauth=("spec-approval",), budgets=None,
               envelope=None, rigor="production", verification=None, harness=None):
        self._n += 1
        req = {"schema": R.SCHEMA, "request_id": "s-%d" % self._n, "repo": self.src, "base": self.base,
               "feature": "specs/0001-demo", "objective": "make it so", "acceptance": ["AC-1"], "profile": profile,
               "rigor": rigor, "declared_risk": "low", "harness": harness or {"adapter": "fake"},
               "scope": {"paths": list(paths)},
               "envelope": envelope or {"backend": "host", "network_policy": "unrestricted"},
               "preauthorized": list(preauth)}
        if budgets:
            req["budgets"] = budgets
        if verification is not None:
            req["verification"] = verification
        rep = R.submit(self.store, self.cfg, req, os.geteuid(), adapters,
                       spec_reader=R.git_blob_reader(os.path.join(self.src, ".git")),
                       node_profile="trusted_development")
        assert rep["ok"], rep
        if self.clock is not None:
            self.clock.advance(1)
        return rep

    def supervisor(self, adapters, contracts, **kw):
        kw.setdefault("node_state", os.path.join(self.root, "node"))
        kw.setdefault("verifier", lambda run_id, attempt_id: {"complete": False, "controller": None, "blocking": ["x"]})
        return SV.Supervisor(self.store, self.cfg, adapters, contracts=contracts, run_repo=self.run_repo, **kw)

    def close(self):
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.root, ignore_errors=True)


class HostDouble:
    """A `run_attempt` double (module docstring): mapping only, never a controller."""

    def __init__(self, world, script=None):
        self.w = world
        self.script = script
        self.calls = []
        self.workspaces = []

    def __call__(self, req, *, timeout=None, popen=None):
        self.calls.append(req)
        adir = os.path.join(req.runs_root, req.run_id, req.attempt_id)
        os.makedirs(adir, 0o700, exist_ok=True)
        os.chmod(os.path.join(req.runs_root, req.run_id), 0o700)
        if self.script is not None:
            res = self.script(req)
            if res is not None:
                if res.pop("_ledger_timeout", False):
                    CN.CancelLedger(adir, allow_sticky=self.w.allow_sticky).request("controller", "timeout")
                led = res.pop("_ledger", None)
                if led is not None:                  # (by, reason): the first cancellation request, as the controller records it
                    CN.CancelLedger(adir, allow_sticky=self.w.allow_sticky).request(*led)
                out = res.pop("_output", None)
                if out is not None:
                    with open(os.path.join(adir, "output.log"), "wb") as f:
                        f.write(out)
                argv = res.pop("_argv", None)
                if argv is not None:                 # run this stand-in instead of the planned command (after wsinit)
                    full = list(req.spec["argv"])
                    real = self._run(req, adir, popen, argv=full[:full.index("--") + 1] + list(argv))
                    for k, v in real.items():
                        res.setdefault(k, v)
                    if res.get("status") != "completed" and real.get("workspace"):
                        shutil.rmtree(real["workspace"], ignore_errors=True)
                        res.pop("workspace", None)
                if res.pop("_run", False):
                    real = self._run(req, adir, popen)
                    res.setdefault("exit", real.get("exit"))
                    if res.get("status") == "completed":
                        res.setdefault("workspace", real.get("workspace"))
                    elif real.get("workspace"):
                        shutil.rmtree(real["workspace"], ignore_errors=True)
                res.setdefault("run_id", req.run_id)
                res.setdefault("attempt_id", req.attempt_id)
                return res
        return self._run(req, adir, popen)

    def _run(self, req, adir, popen, argv=None):
        os.makedirs(req.scratch_root, 0o700, exist_ok=True)
        ws = tempfile.mkdtemp(prefix="ws-", dir=req.scratch_root)
        self.workspaces.append(ws)
        arch = subprocess.run(["git", "--git-dir", req.repo, "archive", "--format=tar", req.sha], capture_output=True,
                              check=True, env=GITENV)
        subprocess.run(["tar", "-x", "-C", ws], input=arch.stdout, check=True)
        argv = list(argv or req.spec["argv"])
        with open(os.path.join(adir, "output.log"), "ab") as out:
            p = (popen or subprocess.Popen)(argv, cwd=ws, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")})
            rc = p.wait(req.spec["timeout_s"] + 30)
        return {"ok": rc == 0, "status": "completed", "exit": {"exit_code": rc}, "workspace": ws, "blocking": [],
                "run_id": req.run_id, "attempt_id": req.attempt_id}


__all__ = ["World", "HostDouble", "fake_adapters", "git", "SV", "R", "CF", "DL", "EXEC", "FakeExecutionAdapter"]
