#!/usr/bin/env python3
"""Driver processes and barriers for the fence suite (WF-008 T5; plan §5.2, §8.1-8.3, §14).

Used two ways:

* imported by `forgeworker-fence.test.py` for `Barrier` (a pair of FIFOs: no sleeps, no polling)
  and `spawn()`;
* run as a child: `python forgeworker_driver.py '<json config>'` - a real OS process that plays a
  controller, a verifier or an idle bystander against the SAME runs root and the fake Docker
  daemon, so the fence's lock, journal, registration and signalling are exercised across processes
  (the process-role registry is per process, so role conflicts need real processes).

A scenario is deterministic: the child stops at named points (`pause`) until the test lets it go,
the clock is injected (`fake_clock`: a wait advances it by `step` instead of sleeping), and the
only way a child "crashes" is `kill_at`/`exit_at` (SIGKILL / `os._exit` at a named point).
Crash hooks live here, in a test process, never in production code.

Config keys (all optional unless noted):
  runs_root, run, attempt, sock, bar (barrier dir), result (result file), scenario
  role: controller | verifier        steps: [...]        timeouts: {t_op, t_boot, t_v, d_v, ...}
  fake_clock, step                   lease: {mode: ok|stale|expired|raise|short, remaining}
  node: {bound, current}             epoch: {current}    verifier_deadline: seconds
  pause: {point: barrier}            kill_at / exit_at: point
  replace: {point, name, times, how: rename|symlink}
  sigterm_marker: path               image: image id for container_create
"""
import json
import os
import signal
import subprocess
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402


# ── barriers (test side and child side) ───────────────────────────────────────────────────
class Barrier:
    """Two FIFOs. The child `arrive()`s (blocks until the test reads) then `wait_go()`s (blocks until
    the test writes). The test `wait_arrived()`s and `release()`s. Nothing sleeps: each side blocks
    in open(2)."""

    def __init__(self, directory, name, create=False):
        self.proc = None            # the child this barrier belongs to: a dead child fails the wait fast
        self.a = os.path.join(directory, name + ".a")
        self.g = os.path.join(directory, name + ".g")
        if create:
            os.mkfifo(self.a)
            os.mkfifo(self.g)

    # child side
    def arrive(self):
        fd = os.open(self.a, os.O_WRONLY)
        try:
            os.write(fd, b"x")
        finally:
            os.close(fd)

    def wait_go(self):
        fd = os.open(self.g, os.O_RDONLY)
        try:
            os.read(fd, 1)
        finally:
            os.close(fd)

    # test side
    def _join(self, t, timeout):
        """Join a blocked rendezvous thread; give up early when the child it waits for has died."""
        waited = 0.0
        while t.is_alive() and waited < timeout:
            t.join(0.1)
            waited += 0.1
            if self.proc is not None and self.proc.poll() is not None and t.is_alive():
                t.join(0.2)
                return

    def wait_arrived(self, timeout=60):
        out = []

        def reader():
            fd = os.open(self.a, os.O_RDONLY)
            try:
                out.append(os.read(fd, 1))
            finally:
                os.close(fd)

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        self._join(t, timeout)
        if t.is_alive():  # unstick the reader, then report
            try:
                fd = os.open(self.a, os.O_WRONLY | os.O_NONBLOCK)
                os.write(fd, b"!")
                os.close(fd)
            except OSError:
                pass
            raise TimeoutError("barrier %s: nobody arrived" % self.a)
        return out == [b"x"]

    def release(self, timeout=60):
        done = []

        def writer():
            fd = os.open(self.g, os.O_WRONLY)
            try:
                os.write(fd, b"g")
            finally:
                os.close(fd)
            done.append(1)

        t = threading.Thread(target=writer, daemon=True)
        t.start()
        self._join(t, timeout)
        if t.is_alive():
            try:
                fd = os.open(self.g, os.O_RDONLY | os.O_NONBLOCK)
                os.close(fd)
            except OSError:
                pass
            raise TimeoutError("barrier %s: nobody is waiting" % self.g)


def spawn(cfg, new_session=False):
    """Start a driver child with a JSON config; returns the Popen. stdout/stderr are inherited so
    a crash in the child is visible in the suite output."""
    return subprocess.Popen([sys.executable, os.path.abspath(__file__), json.dumps(cfg)],
                            start_new_session=new_session, close_fds=True)


def read_result(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# ── child side ────────────────────────────────────────────────────────────────────────────
class DriverHooks:
    def __init__(self, cfg, fence_dir_fn):
        self.cfg = cfg
        self.dir_fn = fence_dir_fn
        self.replaced = 0
        self.counts = {}

    def point(self, name):
        self.counts[name] = self.counts.get(name, 0) + 1
        cfg = self.cfg
        rep = cfg.get("replace")
        if rep and rep["point"] == name and self.replaced < rep.get("times", 1):
            self.replaced += 1
            self._replace(rep)
        if cfg.get("pause", {}).get(name):
            b = Barrier(cfg["bar"], cfg["pause"][name])
            b.arrive()
            b.wait_go()
        if cfg.get("exit_at") == name:
            os._exit(77)
        if cfg.get("kill_at") == name:
            os.kill(os.getpid(), signal.SIGKILL)

    def _replace(self, rep):
        base = self.dir_fn()
        target = os.path.join(base, rep["name"])
        if rep.get("how") == "symlink":
            os.rename(target, target + ".moved%d" % self.replaced)
            os.symlink(target + ".moved%d" % self.replaced, target)
        else:  # rename the file away and put a fresh one in its place (a new inode)
            os.rename(target, target + ".moved%d" % self.replaced)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)


def _result(cfg, data):
    if not cfg.get("result"):
        return
    tmp = cfg["result"] + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.rename(tmp, cfg["result"])


def _err(e):
    code = getattr(e, "code", None)
    return {"error": code or type(e).__name__, "type": type(e).__name__, "msg": str(e)[:300],
            "detail": getattr(e, "detail", None)}


def _build(cfg):
    from forgeworker import dockerapi as D
    from forgeworker import fence as F
    from forgeworker.clock import FakeClock, MonotonicClock, Timeouts

    clock = FakeClock() if cfg.get("fake_clock") else MonotonicClock()
    step = float(cfg.get("step", 1.0))

    def sleeper(_s):
        if cfg.get("fake_clock"):
            clock.advance(step)
        else:  # real clock: block briefly in poll(2) rather than sleep
            import select
            select.select([], [], [], 0.005)

    timeouts = Timeouts(**cfg["timeouts"]) if cfg.get("timeouts") else Timeouts()
    lease_cfg = cfg.get("lease") or {"mode": "ok"}

    def lease_reader():
        m = lease_cfg["mode"]
        if m == "raise":
            raise RuntimeError("lease read failed (injected)")
        if m == "stale":
            return F.LeaseStatus(held=False, remaining=0.0)
        if m == "expired":
            return F.LeaseStatus(held=True, remaining=0.0)
        if m == "short":
            return F.LeaseStatus(held=True, remaining=float(lease_cfg["remaining"]))
        return F.LeaseStatus(held=True, remaining=float(lease_cfg.get("remaining", 10 ** 6)))

    node = cfg.get("node") or {"bound": "D1", "current": "D1"}
    recorded = os.path.join(cfg["bar"], "recorded.jsonl")

    def recorder(attempt_id, seal_id, sealed_by, request_id):
        if cfg.get("fail_record"):
            raise RuntimeError("seal record failed (injected)")
        with open(recorded, "a", encoding="utf-8") as f:
            f.write(json.dumps({"attempt": attempt_id, "seal_id": seal_id, "sealed_by": sealed_by,
                                "request_id": request_id}) + "\n")

    holder = {}
    hooks = DriverHooks(cfg, lambda: holder["fence"].path)
    vd = None
    if cfg.get("verifier_deadline") is not None:
        from forgeworker.clock import Deadline
        vd = Deadline(clock, cfg["verifier_deadline"])
    epoch = cfg.get("epoch") or {"current": "e1"}
    fence = F.Fence(
        cfg["runs_root"], cfg["run"], cfg["attempt"], clock=clock, timeouts=timeouts, sleeper=sleeper,
        lease_reader=lease_reader, binding_reader=lambda: node["bound"], node_digest=node["current"],
        seal_recorder=recorder, daemon_epoch=lambda: epoch["current"], verifier_deadline=vd, continuity=lambda: None,
        hooks=hooks, allow_sticky=True)
    holder["fence"] = fence
    client = None
    if cfg.get("sock"):
        client = T.docker_client(cfg["sock"], clock=clock, timeouts=timeouts, **fence.hooks())
        client.negotiate()
    return fence, client, clock


def _run_steps(cfg, fence, client, clock, out):
    from forgeworker import dockerapi as D
    for i, st in enumerate(cfg.get("steps", [])):
        do = st["do"]
        r = {"step": i, "do": do}
        try:
            if do == "pause":
                b = Barrier(cfg["bar"], st["name"])
                b.arrive()
                b.wait_go()
            elif do == "advance":
                clock.advance(st["seconds"])
            elif do == "create":
                v = fence.guarded_call(
                    "containers.create",
                    lambda h: client.container_create(st["name"], {"Image": cfg["image"]}, deadline=h.deadline),
                    meta={"name": st["name"], "nonce": st.get("nonce", "n1")})
                r["id"] = v["Id"]
            elif do in ("start", "kill", "remove"):
                fn = {"start": client.container_start, "kill": client.container_kill,
                      "remove": client.container_remove}[do]
                fence.guarded_call("containers." + do, lambda h: fn(st["cid"], deadline=h.deadline),
                                   meta={"object_id": st["cid"]})
            elif do == "bootstrap":
                with fence.bootstrap_hold(meta={"object_id": st["cid"]},
                                          creation_daemon_epoch=st.get("epoch", "e1")) as bh:
                    from forgeworker.clock import Deadline
                    adl = Deadline(clock, 10 ** 6) if st.get("attach_deadline_long") else bh.deadline
                    sess = bh.guard(client.container_attach(st["cid"], deadline=adl))
                    if st.get("pause_after_attach"):
                        b = Barrier(cfg["bar"], st["pause_after_attach"])
                        b.arrive()
                        b.wait_go()
                    client.container_start(st["cid"], deadline=bh.deadline)
                    if st.get("pause_after_start"):
                        b = Barrier(cfg["bar"], st["pause_after_start"])
                        b.arrive()
                        b.wait_go()
                    if st.get("advance_after_start"):
                        clock.advance(st["advance_after_start"])
                    bh.write_grants(sess, st["payload"].encode(), st.get("names", ["TOKEN_A"]))
                if st.get("pause_before_read"):
                    b = Barrier(cfg["bar"], st["pause_before_read"])
                    b.arrive()
                    b.wait_go()
                frames = []
                if st.get("read_after"):
                    for fr in sess.iter_frames():
                        frames.append([fr[0], fr[1].decode("latin-1")])
                    r["frames"] = frames
                if st.get("write_after"):
                    try:
                        sess.write(b"late")
                        r["late_write"] = "sent"
                    except Exception as e:  # noqa: BLE001
                        r["late_write"] = getattr(e, "code", type(e).__name__)
            elif do == "seal":
                r["seal"] = fence.seal(sealed_by=st.get("sealed_by", "verifier-test"))
            elif do == "terminate":
                sig = {"TERM": signal.SIGTERM, "KILL": signal.SIGKILL}[st.get("sig", "TERM")]
                r["terminate"] = fence.terminate_controller(sig, wait=st.get("wait", True))
            elif do == "hold":
                with fence.acquire("verifier", st.get("wait")) as h:
                    b = Barrier(cfg["bar"], st["name"])
                    b.arrive()
                    b.wait_go()
            elif do == "acquire":
                with fence.acquire(cfg["role"], st.get("wait")):
                    pass
            else:
                raise ValueError("unknown step %r" % do)
            r["ok"] = True
        except D.DockerApiError as e:
            r.update({"error": "DockerApiError", "status": e.status})
        except Exception as e:  # noqa: BLE001
            r.update(_err(e))
        out.append(r)


def main(cfg):
    from forgeworker import fence as F
    if cfg.get("sigterm_marker"):
        def on_term(_s, _f):
            with open(cfg["sigterm_marker"], "w") as f:
                f.write("signalled")
            os._exit(0)
        signal.signal(signal.SIGTERM, on_term)
    scenario = cfg.get("scenario", "steps")
    out = []
    try:
        fence, client, clock = _build(cfg)
    except Exception as e:  # noqa: BLE001
        _result(cfg, {"setup": _err(e)})
        return
    info = {"pid": os.getpid(), "steps": out}
    info["points"] = fence._hooks.counts
    try:
        if scenario == "roles":      # the process-global registry, as production uses it
            rr = []
            for role, attempt in cfg["sequence"]:
                f2 = F.Fence(cfg["runs_root"], cfg["run"], attempt, allow_sticky=True,
                             sleeper=lambda s: None)
                try:
                    if role in ("controller", "verifier"):
                        with f2.acquire(role, 1):
                            pass
                    else:
                        f2.register_process(role)
                    rr.append("ok")
                except Exception as e:  # noqa: BLE001
                    rr.append(getattr(e, "code", type(e).__name__))
            info["roles"] = rr
        elif scenario == "controller":
            fence.become_controller()
            info["identity"] = F._identity_dict(fence)
            _result(cfg, info)  # identity is readable before any step runs
            _run_steps(cfg, fence, client, clock, out)
        elif scenario == "idle":     # registers, announces itself, waits to be told to exit
            role = cfg["role"]
            if role == "controller":
                fence.become_controller()
            elif role == "verifier":
                with fence.acquire("verifier", 5):
                    pass
            else:
                fence.register_process(role)
            info["identity"] = F._identity_dict(fence)
            _result(cfg, info)
            b = Barrier(cfg["bar"], "idle")
            b.arrive()
            b.wait_go()
        else:
            _run_steps(cfg, fence, client, clock, out)
        info["journal_ev"] = [e.get("ev") for e in fence.read_journal()]
    except Exception as e:  # noqa: BLE001
        info["fatal"] = _err(e)
    _result(cfg, info)
    fence.close()


if __name__ == "__main__":
    main(json.loads(sys.argv[1]))
