"""The synthetic acceptance adapter (WF-008C, decisions.md "Installed-node integration closure"; integration.md §2.3 G1).

A deterministic execution adapter SHIPPED in the release, for the installed-node acceptance window (G1) and the installed-
artifact CI job. It replaces only the model interaction: a run that names it goes through the same submit, the same A1
authorization, the same credential grants, the same WF-008A container backend, the same controlled egress, the same native
gates, the same trusted history verifier and the same durable state as a run of the real Claude Code harness. G1 and G2
differ only in the adapter the node's configuration selects.

**Not the test double.** The in-process test double (`fake`, `test_double: true`) stays refused by every autonomous node
(`config.load_adapter`). This adapter declares no test double, and is selectable ONLY on a node whose root-owned deployment
configuration declares the synthetic acceptance profile (`forge-node install --acceptance-profile synthetic`): the node
service (forgenode) builds its declaration only then, passes the profile it read as `profile`, and a `profile_check` that
re-reads it; the constructor refuses any other profile, and `readiness` (asked at every submit) refuses once the
deployment says anything else. A production node never builds it: a submit naming it is refused `harness_unavailable` with
the action (forgesched.config.RefusedAdapter).

**What it does, inside the worker container** (`/usr/local/bin/python3 -I -S -c <WORKER> <json>`, the worker image's own
interpreter; no file in the image changes):
* `native-execute`: writes the configured deliverable (one relative file, exact bytes) into the run's workspace; the
  supervisor delivers the workspace exactly as it delivers the real harness's;
* `native-review`: answers the `REVIEW:` block `native-gate.py parse_review` reads, naming the revision the supervisor asked
  about (from the objective) and PASS;
* optionally the in-worker credential digest probe (`forgeworker.digest_probe`, K2-K4): the fixed probe program runs as a
  child with the attempt's environment; the credential reaches the worker only as an A1-authorized `env:` grant, because the
  adapter declares the probed name in `required_credential_names` (the supervisor then requires exactly one A1 record and the
  controller consumes it); the probe prints only match / mismatch / absent and the expected digest's prefix; anything but
  `match` ends the attempt in `error` (K4: a wrong expected digest never counts as passed);
* optionally a hold (`hold_s`, at most MAX_HOLD_S): the turn then lasts that long after the probes, as a long model turn
  does, so the installed-node acceptance can restart the service, kill the relay or cancel WHILE an attempt runs (the
  worker sleeps; it starts nothing and reaches nothing more);
* optionally one egress probe for the enforcement scenarios: a `CONNECT host:port` through the attempt's proxy
  (`HTTPS_PROXY`, set by the WF-008A bootstrap only under controlled egress) or a direct TCP connect, recording the status
  line or the error; no TLS handshake, no request, no credential ever goes out. Provider API hosts are refused at
  construction: this adapter never reaches a provider.

It can neither skip authorization nor widen anything: it plans an argv, like every adapter; whether an attempt needs an A1
record, which network it gets and which credential reaches it stay the supervisor's and WF-008A's decisions.

Standard library only (plus `forgeworker.digest_probe`). Its contract (`LaunchContext`, `usage_delta`) is this module's own.
"""
from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass, field
from typing import Optional

NAME = "synthetic-acceptance"
PROFILE = "synthetic-acceptance"           # forgenode.config.SYNTHETIC_PROFILE (forgesched never imports forgenode, AC-9)
PROCEDURES = ("native-execute", "native-review")
MODEL = "synthetic-acceptance"             # what usage and the session report: never a provider model
WORKER_PYTHON = "/usr/local/bin/python3"   # the worker image's interpreter (forgeworker.digest_probe.WORKER_PYTHON)
MAX_DELIVERABLE = 64 * 1024
MAX_OUTPUT_LINES = 64
DEFAULT_TIMEOUT_S = 600
MAX_HOLD_S = 3600
SESSION_NAMESPACE = uuid.UUID("0b8d8f6e-9c1e-4c55-8f0f-73796e746865")
# Provider API hosts (and their subdomains): an egress probe may never name one. The probe proves enforcement, not access.
REFUSED_PROBE_DOMAINS = ("anthropic.com", "claude.ai", "claude.com", "openai.com", "googleapis.com", "azure.com",
                         "amazonaws.com", "mistral.ai", "cohere.ai", "cohere.com", "x.ai")
READINESS_CODES = ("harness_unavailable", "credential_unavailable")
_HOST = re.compile(r"\A(?=.{1,253}\Z)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+\Z")
_ENV_NAME = re.compile(r"\A[A-Z_][A-Z0-9_]{0,63}\Z")
_HEX64 = re.compile(r"\A[0-9a-f]{64}\Z")
_REVISION = re.compile(r"Review revision ([0-9a-f]{40,64})\b")
_AC_ID = re.compile(r"^\**(AC-[A-Za-z0-9.\-]+)\**\s*:\s*(.+)$", re.S)

# The worker program. One JSON argument; prints JSON lines only; never prints an environment value.
WORKER = r'''import json, os, socket, subprocess, sys, time
a = json.loads(sys.argv[1])
def emit(o):
    sys.stdout.write(json.dumps(o, sort_keys=True) + "\n")
    sys.stdout.flush()
emit({"type": "init", "session_id": a["session_id"], "model": a["model"]})
ok, text = True, a.get("text") or "done"
d = a.get("deliverable")
if d:
    p = d["path"]
    parent = os.path.dirname(p)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(p, "wb") as f:
        f.write(d["content"].encode("utf-8"))
    emit({"type": "log", "text": "deliverable written: %s (%d bytes)" % (p, len(d["content"].encode("utf-8")))})
dp = a.get("digest_probe")
if dp:
    try:
        r = subprocess.run([sys.executable, "-I", "-S", "-c", dp["code"], dp["name"], dp["expected"]], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=30)
        line = r.stdout.strip()
    except Exception:
        line = ""
    emit({"type": "probe", "line": line[:512]})
    try:
        res = json.loads(line).get("result")
    except Exception:
        res = None
    if res != "match":
        ok, text = False, "digest probe: %s" % (res or "unreadable")
ep = a.get("egress_probe")
if ep:
    host, port, via = ep["host"], int(ep["port"]), ep["via"]
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or ""
    out = {"type": "egress", "host": host, "port": port, "via": via}
    try:
        if via == "proxy":
            if not proxy.startswith("http://"):
                raise OSError("no_proxy")
            ph, _, pp = proxy[len("http://"):].rstrip("/").rpartition(":")
            s = socket.create_connection((ph, int(pp)), timeout=10)
            try:
                s.sendall(("CONNECT %s:%d HTTP/1.1\r\nHost: %s:%d\r\n\r\n" % (host, port, host, port)).encode("ascii"))
                status = s.recv(256).split(b"\r\n", 1)[0].decode("ascii", "replace")
            finally:
                s.close()
            parts = status.split(" ")
            code = parts[1] if len(parts) > 1 else ""
            out["result"] = "allowed" if code == "200" else "denied"
            out["status"] = code[:3]
        else:
            s = socket.create_connection((host, port), timeout=10)
            s.close()
            out["result"] = "allowed"
    except Exception as e:
        out["result"] = "denied"
        out["error"] = type(e).__name__ if not str(e) == "no_proxy" else "no_proxy"
    emit(out)
    if ep.get("expect") and out["result"] != ep["expect"]:
        ok, text = False, "egress probe: %s, expected %s" % (out["result"], ep["expect"])
if a.get("hold_s"):
    emit({"type": "log", "text": "holding %d s (a long model turn)" % a["hold_s"]})
    time.sleep(a["hold_s"])
emit({"type": "usage", "session_id": a["session_id"], "model": a["model"]})
emit({"type": "message", "text": text, "final": True})
emit({"type": "result", "status": "success" if ok else "error"})
'''


# ── the contract (this module's own; the supervisor takes `LaunchContext` and `usage_delta` from it) ─────────────────────
@dataclass(frozen=True)
class LaunchContext:
    """What the supervisor tells an adapter about one attempt (the shape of the execution contract's, no secret)."""
    run_id: str
    task_id: str
    attempt_seq: int
    procedure: str
    objective: str
    acceptance: tuple = ()
    workdir: str = "/"
    resume_session: Optional[str] = None
    model: Optional[str] = None
    effort: Optional[str] = None
    tools: tuple = ()
    budget_usd: Optional[float] = None

    def __post_init__(self):
        for n in ("run_id", "task_id", "procedure"):
            if not isinstance(getattr(self, n), str) or not getattr(self, n):
                raise ValueError("%s must be a non-empty str" % n)
        if not isinstance(self.objective, str):
            raise TypeError("objective must be a str")
        if isinstance(self.attempt_seq, bool) or not isinstance(self.attempt_seq, int) or self.attempt_seq < 1:
            raise ValueError("attempt_seq must be an int >= 1")
        object.__setattr__(self, "acceptance", tuple(self.acceptance or ()))
        object.__setattr__(self, "tools", tuple(self.tools or ()))


@dataclass(frozen=True)
class LaunchPlan:
    argv: tuple
    timeout_s: float
    required_credential_names: tuple = ()
    harness_config_dir: Optional[tuple] = None
    session_id: Optional[str] = None


@dataclass(frozen=True)
class Readiness:
    ready: bool
    code: Optional[str] = None
    action: Optional[str] = None

    @classmethod
    def ok(cls):
        return cls(True)

    @classmethod
    def fail(cls, code, action):
        if code not in READINESS_CODES or not action:
            raise ValueError("a failed readiness names a readiness code and the operator's action")
        return cls(False, code, action)


@dataclass(frozen=True)
class Decoded:
    events: tuple
    session_id: Optional[str]
    outcome: str
    terminal_seen: bool
    usage: tuple
    model: str = MODEL
    effort: str = "unknown"
    final_text: Optional[str] = None
    effects: tuple = ()
    probes: tuple = field(default=())        # the digest probe's verdicts ("match" | "mismatch" | "absent" | "unreadable")
    egress: tuple = field(default=())        # the egress probe's records


USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "cost_usd")


def usage_delta(prev, cur, *, resumed=False):
    """The per-turn amount between two cumulative snapshots of one (session, model): this adapter reports zero usage once per
    attempt, so each snapshot is its own delta (a figure that went down is None, never negative)."""
    if prev is not None and (prev.get("session_id"), prev.get("model")) != (cur.get("session_id"), cur.get("model")):
        raise ValueError("usage_delta needs two snapshots of one (session, model)")
    out = {"session_id": cur.get("session_id"), "model": cur.get("model"), "scope": cur.get("scope", "unknown"),
           "cost_kind": cur.get("cost_kind"), "notes": []}
    for f in USAGE_FIELDS:
        c = cur.get(f)
        p = None if prev is None or (resumed and not cur.get("cumulative_across_resume", False)) else prev.get(f)
        out[f] = c if p is None or c is None else (None if c < p else c - p)
    return out


# ── settings ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
def _refuse(message):
    raise ValueError("synthetic acceptance adapter: " + message)


def _deliverable(d):
    if d is None:
        return None
    if not isinstance(d, dict) or set(d) != {"path", "content"}:
        _refuse("deliverable is exactly {path, content}")
    p, c = d["path"], d["content"]
    parts = p.split("/") if isinstance(p, str) else []
    if (not parts or os.path.isabs(p) or os.path.normpath(p) != p or any(x in ("", ".", "..") for x in parts)
            or parts[0] in (".git", ".claude", ".wellforge") or any(ord(ch) < 32 for ch in p) or len(p) > 255):
        _refuse("deliverable.path is a normalized relative path outside .git, .claude and .wellforge")
    if not isinstance(c, str) or len(c.encode("utf-8")) > MAX_DELIVERABLE:
        _refuse("deliverable.content is text of at most %d bytes" % MAX_DELIVERABLE)
    return {"path": p, "content": c}


def _digest_probe(d):
    if d is None:
        return None
    if not isinstance(d, dict) or set(d) != {"name", "expected_sha256"}:
        _refuse("digest_probe is exactly {name, expected_sha256}")
    from forgeworker import credentials as CR
    if not isinstance(d["name"], str) or not _ENV_NAME.match(d["name"]) or CR.name_problem(d["name"]):
        _refuse("digest_probe.name is a grantable credential name")
    if not isinstance(d["expected_sha256"], str) or not _HEX64.match(d["expected_sha256"]):
        _refuse("digest_probe.expected_sha256 is 64 lowercase hex characters")
    return dict(d)


def provider_host(host):
    """True when `host` is a provider API domain or one of its subdomains (REFUSED_PROBE_DOMAINS)."""
    return any(host == d or host.endswith("." + d) for d in REFUSED_PROBE_DOMAINS)


def _egress_probe(d):
    if d is None:
        return None
    if not isinstance(d, dict) or not {"host", "port", "via"} <= set(d) <= {"host", "port", "via", "expect"}:
        _refuse("egress_probe is {host, port, via, expect?}")
    host, port, via, expect = d["host"], d["port"], d["via"], d.get("expect")
    if not isinstance(host, str) or not _HOST.match(host) or host.rsplit(".", 1)[-1].isdigit():
        _refuse("egress_probe.host is a DNS name (never an address literal)")
    if provider_host(host):
        _refuse("egress_probe.host %s is a provider API host: this adapter never reaches a provider" % host)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        _refuse("egress_probe.port is 1..65535")
    if via not in ("proxy", "direct"):
        _refuse("egress_probe.via is proxy or direct")
    if expect not in (None, "allowed", "denied"):
        _refuse("egress_probe.expect is allowed or denied")
    return {"host": host, "port": port, "via": via, "expect": expect}


def criteria(acceptance):
    """The acceptance criteria's ids (`AC-1.2: ...` keeps its id; anything else is `AC-<n>` by position)."""
    out = []
    for i, item in enumerate(acceptance or (), 1):
        m = _AC_ID.match(" ".join(str(item).split()))
        out.append(m.group(1) if m else "AC-%d" % i)
    return out or ["AC-1"]


class SyntheticAcceptanceAdapter:
    """See the module docstring. `profile` is the node's deployment profile (the node service passes the one it read);
    `profile_check() -> str` re-reads it (asked by `readiness`, i.e. at every submit). Both must say `synthetic-acceptance`."""

    name = NAME
    test_double = False                         # a shipped acceptance adapter, never the in-process test double

    def __init__(self, *, profile, profile_check=None, deliverable=None, digest_probe=None, egress_probe=None,
                 timeout_s=DEFAULT_TIMEOUT_S, hold_s=0, python=WORKER_PYTHON):
        if profile != PROFILE:
            _refuse("selectable only on a node whose deployment declares the synthetic acceptance profile "
                    "(forge-node install --acceptance-profile synthetic); this node's profile is %r" % (profile,))
        if profile_check is not None and not callable(profile_check):
            _refuse("profile_check must be callable")
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or not 1 <= timeout_s <= 14400:
            _refuse("timeout_s is 1..14400")
        if not isinstance(python, str) or not os.path.isabs(python):
            _refuse("python is an absolute path inside the worker image")
        if isinstance(hold_s, bool) or not isinstance(hold_s, int) or not 0 <= hold_s <= MAX_HOLD_S or (
                hold_s and hold_s >= timeout_s):
            _refuse("hold_s is 0..%d and shorter than timeout_s" % MAX_HOLD_S)
        self.profile, self.profile_check = profile, profile_check
        self.deliverable = _deliverable(deliverable)
        self.digest_probe = _digest_probe(digest_probe)
        self.egress_probe = _egress_probe(egress_probe)
        self.timeout_s, self.python, self.hold_s = timeout_s, python, hold_s

    def declaration(self):
        return {"name": NAME, "test_double": False, "profile": PROFILE, "procedures": list(PROCEDURES)}

    def capabilities(self):
        return {"procedures": {p: "emulated" for p in PROCEDURES}, "resume": "unsupported", "usage": "native",
                "cap_kind": "strict"}

    def readiness(self, ctx=None):
        try:
            now = self.profile_check() if self.profile_check is not None else self.profile
        except Exception as e:  # noqa: BLE001 - a deployment that cannot be read is not the synthetic profile
            now = "unreadable:%s" % type(e).__name__
        if now != PROFILE:
            return Readiness.fail("harness_unavailable",
                                  "the synthetic acceptance adapter runs only on a node whose deployment declares the "
                                  "synthetic acceptance profile (now: %s); reinstall with `forge-node install "
                                  "--acceptance-profile synthetic`, or name a production adapter" % (now,))
        return Readiness.ok()

    def session_for(self, ctx):
        return str(uuid.uuid5(SESSION_NAMESPACE, "%s\0%s\0%s" % (ctx.run_id, ctx.task_id, ctx.attempt_seq)))

    def launch(self, ctx):
        if not isinstance(ctx, LaunchContext):
            raise TypeError("launch needs this adapter's LaunchContext")
        if ctx.procedure not in PROCEDURES:
            raise ValueError("the synthetic acceptance adapter runs %s only, not %s" % ("/".join(PROCEDURES), ctx.procedure))
        if ctx.resume_session is not None:
            raise ValueError("the synthetic acceptance adapter never resumes a session")
        session = self.session_for(ctx)
        arg = {"session_id": session, "model": MODEL}
        if ctx.procedure == "native-execute":
            arg["deliverable"] = self.deliverable
            arg["text"] = "synthetic acceptance: deliverable %s" % (self.deliverable["path"] if self.deliverable else "none")
        else:
            m = _REVISION.search(ctx.objective)
            if not m:
                raise ValueError("the review objective names no revision")
            lines = ["Synthetic acceptance review (no model).", "", "REVIEW:", "revision: %s" % m.group(1), "verdict: PASS",
                     "acs:"] + ["  - %s: met (synthetic acceptance adapter)" % ac for ac in criteria(ctx.acceptance)] + [
                     "blocking:", "  - none", "notes:", "  - none", "security:", "  - none"]
            arg["text"] = "\n".join(lines)
        names = ()
        if self.digest_probe:
            from forgeworker import digest_probe as DP
            arg["digest_probe"] = {"code": DP.PROBE, "name": self.digest_probe["name"],
                                   "expected": self.digest_probe["expected_sha256"]}
            names = (self.digest_probe["name"],)
        if self.egress_probe:
            arg["egress_probe"] = dict(self.egress_probe)
        if self.hold_s:
            arg["hold_s"] = self.hold_s
        argv = (self.python, "-I", "-S", "-c", WORKER, json.dumps(arg, sort_keys=True, separators=(",", ":")))
        return LaunchPlan(argv=argv, timeout_s=float(self.timeout_s), required_credential_names=names,
                          harness_config_dir=None, session_id=session)

    def decode(self, chunks, *, complete, resume_session=None):
        data = b"".join(bytes(c) for c in chunks)
        events, probes, egress, usage = [], [], [], []
        session = final = None
        terminal, malformed = None, False
        lines = [ln for ln in data.decode("utf-8", "replace").split("\n") if ln.strip()]
        for i, ln in enumerate(lines):
            if ln.startswith("[wellforge: output truncated:"):
                events.append({"type": "log", "data": {"kind": "truncated"}})
                continue
            try:
                obj = json.loads(ln)
            except ValueError:
                malformed = True
                events.append({"type": "decode_error", "data": {"line": i + 1}})
                continue
            t = obj.get("type") if isinstance(obj, dict) else None
            if terminal is not None or t not in ("init", "log", "probe", "egress", "usage", "message", "result"):
                malformed = True
                events.append({"type": "decode_error", "data": {"line": i + 1}})
                continue
            if t == "init":
                session = obj.get("session_id") if isinstance(obj.get("session_id"), str) else None
                events.append({"type": "session_init", "data": {"session_id": session, "model": MODEL}})
            elif t == "probe":
                probes.append(self._probe_result(obj.get("line")))
                events.append({"type": "log", "data": {"kind": "digest_probe", "result": probes[-1]}})
            elif t == "egress":
                rec = {k: obj.get(k) for k in ("host", "port", "via", "result", "status", "error") if k in obj}
                egress.append(rec)
                events.append({"type": "log", "data": dict(rec, kind="egress_probe")})
            elif t == "usage":
                u = {"session_id": obj.get("session_id"), "model": MODEL, "scope": "main", "cumulative_across_resume": False,
                     "cost_kind": "actual", "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0,
                     "cache_write_tokens": 0, "cost_usd": 0.0}
                usage.append(u)
                events.append({"type": "usage", "data": dict(u)})
            elif t == "message":
                final = obj.get("text") if isinstance(obj.get("text"), str) else None
                events.append({"type": "message", "data": {"text": final, "final": True}})
            elif t == "log":
                events.append({"type": "log", "data": {"text": str(obj.get("text"))[:512]}})
            else:
                terminal = obj.get("status")
                events.append({"type": "terminal", "data": {"status": terminal}})
        if malformed or len(lines) > MAX_OUTPUT_LINES:
            outcome = "malformed"
        elif not complete or terminal is None:
            outcome = "interrupted"
        else:
            outcome = terminal if terminal in ("success", "error") else "malformed"
        seq = tuple(dict(e, seq=i, source="harness") for i, e in enumerate(events))
        return Decoded(events=seq, session_id=session, outcome=outcome, terminal_seen=terminal is not None,
                       usage=tuple(usage), final_text=final, probes=tuple(probes), egress=tuple(egress))

    def _probe_result(self, line):
        """The probe's verdict, read strictly by `forgeworker.digest_probe.parse` (secret-safe: anything else is unreadable)."""
        if not self.digest_probe or not isinstance(line, str):
            return "unreadable"
        from forgeworker import digest_probe as DP
        try:
            return DP.parse(line, name=self.digest_probe["name"], expected_sha256=self.digest_probe["expected_sha256"])
        except (ValueError, UnicodeDecodeError):
            return "unreadable"
