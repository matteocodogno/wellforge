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
* `ContainerReplay`: a Docker-free `run_attempt` double that REPLAYS what WF-008A's container backend does with an attempt
  (`forgeworker/run.py` `_run_container`), with WF-008A's own code wherever it does not need a daemon (module docstring of
  the class). Used by forgesched-nativecontainer.test.py's RG section to replay the real-daemon H1/H7 path locally.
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


class ContainerReplay:
    """A `run_attempt` double that replays WF-008A's container backend WITHOUT a daemon (forgeworker/run.py `_run_container`).

    Each step is the shipped code where it needs no daemon, run on the host instead of in a container:
      1. `workspace.acquire_source(req.repo, req.sha, depth=req.depth)`: the depth-1 fetch from the run repository, the tree scan
         and `base.bundle` (the real function);
      2. the provisioning helper (`forgeworker/helpers/provision.py`, `python3 -I -S -c <source> /in /ws`) builds the workspace
         repository from `base.bundle` / `base.sha` / `declared.txt`, exactly the files `workspace._attempt` uploads (the real
         helper, its `.git/shallow`, its `refs/heads/wf/run`);
      3. the attempt's argv runs in the workspace (cwd `/ws` = the workspace, or its `workdir`), stdout+stderr combined into
         `<runs_root>/<run>/<attempt>/output.log`, with the worker profile's environment (`container.WORKER_ENV`: `HOME` a
         directory that does not exist, `LANG=C.UTF-8`, `TZ=UTC`) and a PATH that holds only what the image's PATH would offer
         the run (git, the image interpreter); the in-image paths of the argv are mapped onto the host by `paths` - per image
         Id, so an argv that names a file the image does not carry is NOT mapped and fails, as it would in the container;
      4. the handoff helper (`handoff.HELPER_SOURCE`, `python3 -I -S -c <source> /ws /in /out /tmp "" <reports>`) builds
         `commits.bundle`, `uncommitted.patch` and `MANIFEST.sha256` (the real helper), and `handoff._finish` checks and records
         them in the attempt's handoff ledger (the real host half, minus the tar download);
      5. `quarantine.Quarantine.admit` imports the commits (the real quarantine);
    and the result has the shape of `run.py`'s (`status`, `exit`, `accepted`, `collected`, `blocking`).
    NOT replayed (only a real daemon shows them): the fence, the lease, image verification, the container profile itself
    (uid 10001, read-only root, no network, the daemon's own view), the tar policy of the uploads and downloads, the image's
    own interpreter and git versions. `paths`: {image_id: {in-image path: host path}}; `extra`: {image_id: [argv suffix]}
    (the verifier's stub scanner)."""

    def __init__(self, world, *, paths, bin_dir, extra=None):
        self.w = world
        self.paths = paths
        self.extra = extra or {}
        self.bin_dir = bin_dir
        self.requests = []
        self.results = {}

    def __call__(self, req, *, timeout=None, popen=None):
        self.requests.append(req)
        out = self._attempt(req)
        self.results[req.attempt_id] = out
        return out

    def _attempt(self, req):
        from forgeworker import fs as FS
        from forgeworker import handoff as HO
        from forgeworker import quarantine as Q
        from forgeworker import workspace as WS
        from forgeworker.errors import WorkerError
        import dataclasses
        import hashlib
        kw = {"allow_sticky": self.w.allow_sticky}
        base = {"run_id": req.run_id, "attempt_id": req.attempt_id, "blocking": []}
        if req.backend != "container":
            return dict(base, ok=False, status="refused", error={"code": "capability_unavailable",
                                                                  "message": "ContainerReplay replays the container backend only"})
        adir = os.path.join(req.runs(), req.run_id, req.attempt_id)
        os.close(FS.open_dir_chain(adir, create_missing=True, private_leaf=True, **kw))
        os.close(FS.open_dir_chain(req.scratch(), create_missing=True, private_leaf=True, **kw))
        git = shutil.which("git")
        source = WS.acquire_source(req.repo, req.sha, req.scratch(), depth=req.depth, **kw)
        vol = tempfile.mkdtemp(prefix="vol-", dir=req.scratch())
        try:
            inp, ws, outd, tmp = (os.path.join(vol, n) for n in ("in", "ws", "out", "tmp"))
            for d in (inp, ws, outd, tmp):
                os.mkdir(d, 0o700)
            shutil.copyfile(source.bundle, os.path.join(inp, "base.bundle"))
            with open(os.path.join(inp, "base.sha"), "w") as f:
                f.write(source.sha + "\n")
            with open(os.path.join(inp, "declared.txt"), "w") as f:
                f.write("object_format=%s\ndepth=%s\n" % (source.object_format, "full" if source.depth is None else source.depth))
        finally:
            source.close()
        try:
            p = subprocess.run([sys.executable, "-I", "-S", "-c", WS.helper_source(), inp, ws, git], capture_output=True)
            if p.returncode != 0:
                raise AssertionError("the provisioning helper exited %d: %s" % (p.returncode, p.stderr.decode()[-400:]))
            spec = req.launch_spec()
            mapping = self.paths.get((req.image or {}).get("image_id"), {})
            argv = [mapping.get(a, a) for a in spec.argv] + list(self.extra.get((req.image or {}).get("image_id"), ()))
            cwd = ws if spec.workdir == "." else os.path.join(ws, spec.workdir)
            env = {"PATH": self.bin_dir, "LANG": "C.UTF-8", "TZ": "UTC", "HOME": os.path.join(tmp, "wf-home"), "TMPDIR": tmp}
            with open(os.path.join(adir, "output.log"), "ab") as out:
                try:
                    proc = subprocess.Popen(argv, cwd=cwd, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env,
                                            start_new_session=True)
                    rc = proc.wait(spec.timeout_s + 30)
                except OSError as e:          # the image has no such executable: the container's exec fails (127)
                    out.write(("exec failed: %s\n" % e).encode())
                    rc = 127
            res = dict(base, ok=True, status="completed", exit={"exit_code": rc}, accepted=None, collected=[])
            reports = list(spec.expected_artifacts)
            h = subprocess.run([sys.executable, "-I", "-S", "-c", HO.HELPER_SOURCE, ws, inp, outd, tmp, git] + reports,
                               capture_output=True)
            ledger = HO.Ledger(adir, **kw)
            ledger.declare_required(list(req.required))
            dfd = ledger._dir()
            try:
                os.mkdir("files", 0o700, dir_fd=dfd)
                ffd = os.open("files", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dfd)
            finally:
                os.close(dfd)
            try:
                if h.returncode == HO.REFUSED_CODE:
                    raise WorkerError("handoff_rejected", "the handoff helper refused: %s" % h.stderr.decode()[-300:],
                                      {"reason": "helper_refused"})
                if h.returncode != 0:
                    raise AssertionError("the handoff helper exited %d: %s" % (h.returncode, h.stderr.decode()[-400:]))
                extracted, files_dir = {}, os.path.join(ledger.path, "files")
                for root, _dirs, names in os.walk(outd):
                    for n in names:
                        rel = os.path.relpath(os.path.join(root, n), outd)
                        with open(os.path.join(root, n), "rb") as f:
                            data = f.read()
                        dst = os.path.join(files_dir, rel)
                        os.makedirs(os.path.dirname(dst), 0o700, exist_ok=True)
                        fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                        os.write(fd, data)
                        os.close(fd)
                        extracted[rel] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
                collected = HO._finish(ledger, ffd, extracted, types_ns(sha=req.sha), reports, list(req.required), None)
                q = Q.Quarantine.open(req.runs(), req.repo, service_uid=os.geteuid(), **kw)
                acc = q.admit(collected, run_id=req.run_id, attempt_id=req.attempt_id, base_sha=req.sha, depth=req.depth or 1)
                res.update(accepted=None if acc is None else dataclasses.asdict(acc), collected=sorted(collected.files))
            except WorkerError as e:
                res.update(ok=False, status="failed", error={"code": e.code, "message": str(e.message)[:300], "detail": e.detail})
            finally:
                os.close(ffd)
            return res
        finally:
            shutil.rmtree(vol, ignore_errors=True)


def types_ns(**kw):
    import types
    return types.SimpleNamespace(**kw)


__all__ = ["World", "HostDouble", "ContainerReplay", "fake_adapters", "git", "SV", "R", "CF", "DL", "EXEC", "FakeExecutionAdapter"]
