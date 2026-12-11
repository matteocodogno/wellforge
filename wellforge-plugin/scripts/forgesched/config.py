"""The runner's configuration: `runner.json` and `operators.json`, read from the owner-only state dir.

Both files are read through `forgeworker.fs` (descriptor walk, no symlink, the directory 0700 and the
file with no group/other bit, owned by the euid or root, bounded size). Nothing here reads the
environment: a setting that is not in `runner.json` has its documented default.

`runner.json` (`wellforge-runner/1`):

    {"schema": "wellforge-runner/1",
     "adapters": {"fake": {"python": "/abs/python3", "worker": "/abs/exec_worker.py"},
                  "claude-code": {"claude": "/abs/claude", "plugin_dir": "/abs/wellforge-plugin",
                                  "config_dir": "<state>/harness/claude-code", "credential_mode": "login"}},
     "node": {"concurrency": 2, "run_concurrency": 2, "backends": ["host"], "node_state": "/abs"},
     "verification": ["native-gate"],
     "operators_file": "<state>/operators.json"}

`operators.json`: `{"operators": [{"uid": 501, "roles": ["operator", "approver"]}]}`.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field

from . import SchedError

_SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from forgeworker import fs as _fs  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

SCHEMA = "wellforge-runner/1"
RUNNER_FILE = "runner.json"
OPERATORS_FILE = "operators.json"
SOCKET_NAME = "sched.sock"
LOCK_NAME = "sched.lock"
RUN_REPO = "repo.git"
MAX_FILE = 64 * 1024
ROLES = ("operator", "approver")
ADAPTERS = ("fake", "claude-code")
BACKENDS = ("host", "container")
CREDENTIAL_MODES = ("login", "api-key")
DEFAULT_CONCURRENCY = 2
MAX_CONCURRENCY = 64
_VERIFY_NAME = __import__("re").compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def _bad(message, **detail):
    return SchedError("config_invalid", message, detail)


@dataclass(frozen=True)
class Config:
    state_dir: str
    adapters: dict = field(default_factory=dict)          # name -> settings (validated)
    concurrency: int = DEFAULT_CONCURRENCY
    run_concurrency: int = DEFAULT_CONCURRENCY
    backends: tuple = ("host",)
    verification: frozenset = frozenset()
    operators: dict = field(default_factory=dict)         # uid -> frozenset(roles)
    operators_file: str = ""
    node_state: str = ""
    allow_sticky: bool = False

    @property
    def socket_path(self):
        return os.path.join(self.state_dir, SOCKET_NAME)

    @property
    def lock_path(self):
        return os.path.join(self.state_dir, LOCK_NAME)

    @property
    def run_repo(self):
        return os.path.join(self.state_dir, RUN_REPO)

    def roles_of(self, uid):
        """The roles of `uid`, or None when the uid is not listed (unknown)."""
        return self.operators.get(uid)


def _abs(name, value):
    if not isinstance(value, str) or not value or "\0" in value or not os.path.isabs(value) \
            or os.path.normpath(value) != value:
        raise _bad("%s must be a normalized absolute path" % name, field=name)
    return value


def _int(name, value, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise _bad("%s must be an integer in %d..%d" % (name, low, high), field=name)
    return value


def _only(obj, allowed, where):
    if not isinstance(obj, dict):
        raise _bad("%s must be a JSON object" % where, field=where)
    extra = sorted(set(obj) - set(allowed))
    if extra:
        raise _bad("%s has unknown field(s) %s" % (where, ", ".join(extra)), field=where, unknown=extra)
    return obj


def check_state_dir(state_dir, *, allow_sticky=False):
    """The state dir is an absolute path whose chain is trusted and whose leaf is owner-only (0700)."""
    _abs("state_dir", state_dir)
    try:
        os.close(_fs.open_dir_chain(state_dir, private_leaf=True, allow_sticky=allow_sticky))
    except WorkerError as e:
        raise SchedError("state_unsafe", "the state dir %s is not owner-only and trusted: %s" % (state_dir, e.message),
                         dict(e.detail, path=state_dir)) from None
    return state_dir


def read_private_json(path, *, allow_sticky=False, private_parent=True):
    """Parse an owner-only JSON file (no group/other bit, one link, no symlink, bounded)."""
    _abs("path", path)
    parent, name = os.path.split(path)
    try:
        dfd = _fs.open_dir_chain(parent, private_leaf=private_parent, allow_sticky=allow_sticky)
        try:
            raw = _fs.read_file_at(dfd, name, MAX_FILE)
        finally:
            os.close(dfd)
    except WorkerError as e:
        code = "config_missing" if e.detail.get("reason") == "missing" else "state_unsafe"
        raise SchedError(code, "%s cannot be trusted or read: %s" % (path, e.message), dict(e.detail, path=path)) from None
    except FileNotFoundError:
        raise SchedError("config_missing", "%s does not exist" % path, {"path": path}) from None
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise _bad("%s is not valid JSON: %s" % (path, e), path=path) from None


def validate_operators(data):
    """`{"operators": [{"uid": int, "roles": [...]}]}` -> {uid: frozenset(roles)}. Root is never an operator."""
    _only(data, ("operators",), "operators.json")
    ops = data.get("operators")
    if not isinstance(ops, list) or not ops:
        raise _bad("operators.json must list at least one operator", field="operators")
    out = {}
    for i, entry in enumerate(ops):
        _only(entry, ("uid", "roles"), "operators[%d]" % i)
        uid = _int("operators[%d].uid" % i, entry.get("uid"), 1, 2 ** 32 - 2)
        roles = entry.get("roles")
        if not isinstance(roles, list) or not roles or any(r not in ROLES for r in roles) \
                or len(set(roles)) != len(roles):
            raise _bad("operators[%d].roles must be a non-empty list of distinct %s" % (i, "/".join(ROLES)),
                       field="operators[%d].roles" % i)
        if uid in out:
            raise _bad("uid %d is listed twice" % uid, field="operators[%d].uid" % i)
        out[uid] = frozenset(roles)
    return out


def _adapter_settings(name, s):
    if name == "fake":
        _only(s, ("python", "worker", "timeout_s"), "adapters.fake")
        out = {"python": _abs("adapters.fake.python", s.get("python"))}
        if "worker" in s:
            out["worker"] = _abs("adapters.fake.worker", s["worker"])
        if "timeout_s" in s:
            out["timeout_s"] = _int("adapters.fake.timeout_s", s["timeout_s"], 1, 86400)
        return out
    _only(s, ("claude", "plugin_dir", "config_dir", "credential_mode", "grants", "timeout_s"), "adapters.claude-code")
    out = {k: _abs("adapters.claude-code.%s" % k, s.get(k)) for k in ("claude", "plugin_dir", "config_dir")}
    mode = s.get("credential_mode", "login")
    if mode not in CREDENTIAL_MODES:
        raise _bad("adapters.claude-code.credential_mode must be one of %s" % ", ".join(CREDENTIAL_MODES),
                   field="adapters.claude-code.credential_mode")
    out["credential_mode"] = mode
    grants = s.get("grants", [])
    if not isinstance(grants, list) or not all(isinstance(g, str) and g for g in grants):
        raise _bad("adapters.claude-code.grants must be a list of grant specs", field="adapters.claude-code.grants")
    out["grants"] = list(grants)
    if "timeout_s" in s:
        out["timeout_s"] = _int("adapters.claude-code.timeout_s", s["timeout_s"], 1, 86400)
    return out


def validate_runner(data, state_dir):
    """`runner.json` -> the fields of `Config` (without operators)."""
    _only(data, ("schema", "adapters", "node", "verification", "operators_file"), "runner.json")
    if data.get("schema") != SCHEMA:
        raise _bad("runner.json schema must be %s" % SCHEMA, field="schema")
    adapters = data.get("adapters", {})
    _only(adapters, ADAPTERS, "adapters")
    node = _only(data.get("node", {}), ("concurrency", "run_concurrency", "backends", "node_state"), "node")
    conc = _int("node.concurrency", node.get("concurrency", DEFAULT_CONCURRENCY), 1, MAX_CONCURRENCY)
    run_conc = _int("node.run_concurrency", node.get("run_concurrency", conc), 1, MAX_CONCURRENCY)
    backends = node.get("backends", ["host"])
    if not isinstance(backends, list) or not backends or any(b not in BACKENDS for b in backends):
        raise _bad("node.backends must be a non-empty list of %s" % "/".join(BACKENDS), field="node.backends")
    ver = data.get("verification", [])
    if not isinstance(ver, list) or not all(isinstance(v, str) and _VERIFY_NAME.match(v) for v in ver):
        raise _bad("verification must be a list of capability names", field="verification")
    return {"adapters": {n: _adapter_settings(n, s) for n, s in sorted(adapters.items())},
            "concurrency": conc, "run_concurrency": min(run_conc, conc), "backends": tuple(sorted(set(backends))),
            "verification": frozenset(ver),
            "operators_file": _abs("operators_file", data.get("operators_file", os.path.join(state_dir, OPERATORS_FILE))),
            "node_state": _abs("node.node_state", node.get("node_state", state_dir))}


def load(state_dir, *, allow_sticky=False):
    """Verify the state dir, then read and validate `runner.json` and the operators file."""
    check_state_dir(state_dir, allow_sticky=allow_sticky)
    fields = validate_runner(read_private_json(os.path.join(state_dir, RUNNER_FILE), allow_sticky=allow_sticky),
                             state_dir)
    ops_path = fields["operators_file"]
    ops = validate_operators(read_private_json(ops_path, allow_sticky=allow_sticky,
                                               private_parent=os.path.dirname(ops_path) == state_dir))
    return Config(state_dir=state_dir, operators=ops, allow_sticky=allow_sticky, **fields)


def build_adapters(cfg):
    """{name: execution adapter} for the adapters `runner.json` configures. One that cannot be built is
    absent, which a submit naming it reports as `harness_unavailable` (never a fallback to another)."""
    out, problems = {}, {}
    runtime = os.path.join(os.path.dirname(os.path.dirname(_SCRIPTS)), "adapters", "runtime")
    if os.path.isdir(runtime) and runtime not in sys.path:
        sys.path.insert(0, runtime)
    for name, s in cfg.adapters.items():
        try:
            if name == "fake":
                from wellforge_harness.fake import FakeExecutionAdapter
                kw = {"python": s["python"]}
                if "worker" in s:
                    kw["worker"] = s["worker"]
                if "timeout_s" in s:
                    kw["timeout_s"] = s["timeout_s"]
                out[name] = FakeExecutionAdapter(**kw)
            else:
                from wellforge_harness.claude_code import ClaudeCodeExecutionAdapter
                kw = {k: s[k] for k in ("claude", "plugin_dir", "config_dir", "credential_mode", "grants")}
                if "timeout_s" in s:
                    kw["timeout_s"] = s["timeout_s"]
                out[name] = ClaudeCodeExecutionAdapter(**kw)
        except Exception as e:  # noqa: BLE001 - an adapter that cannot be built is unavailable, never a pass
            problems[name] = "%s: %s" % (type(e).__name__, e)
    return out, problems
