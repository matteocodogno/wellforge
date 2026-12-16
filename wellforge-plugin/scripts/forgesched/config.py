"""The runner's configuration: `runner.json` and `operators.json`, read from the owner-only state dir.

Both files are read through `forgeworker.fs` (descriptor walk, no symlink, the directory 0700 and the
file with no group/other bit, owned by the euid or root, bounded size). Nothing here reads the
environment: a setting that is not in `runner.json` has its documented default.

`runner.json` (`wellforge-runner/1`):

    {"schema": "wellforge-runner/1",
     "adapters": {"<name>": {"import_dir": "/abs/dir", "module": "pkg.module", "class": "ClassName",
                             "settings": {...constructor keyword arguments...},
                             "contract_module": "pkg.contract_module", "grants": ["NAME=env:SRC"], "test_double": false}},
     "node": {"concurrency": 2, "run_concurrency": 2, "backends": ["host"], "node_state": "/abs"},
     "verification": ["native-gate"],
     "operators_file": "<state>/operators.json"}

An adapter is declared, never named by this code: `load_adapters` imports `module` from `import_dir` (a trusted
directory chain), builds `class(**settings)` and imports `contract_module` (the execution-adapter contract: `LaunchContext` and the
accounting function `usage_delta`) when one is named; without it the adapter's own module must provide them. **Test doubles are never offered to users**: an adapter named
`fake`, declared `test_double: true`, whose class says `test_double = True`, or whose `declaration()` reports
`test_double`, is refused `harness_unavailable` and nothing of it runs (a submit naming it is refused). Tests inject
their adapters in-process instead.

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
TEST_DOUBLE_NAMES = ("fake",)
TEST_DOUBLE_REFUSAL = "test doubles are never offered to users"
BACKENDS = ("host", "container")
CREDENTIAL_MODES = ("login", "api-key", "api-key-container")
DEFAULT_CONCURRENCY = 2
MAX_CONCURRENCY = 64
_VERIFY_NAME = __import__("re").compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_ADAPTER_NAME = __import__("re").compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_MODULE = __import__("re").compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*){0,15}$")
_IDENT = __import__("re").compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_GRANT = __import__("re").compile(r"^[A-Z_][A-Z0-9_]*=[a-z]+:[^\s]{1,512}$")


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
    session: str = "runner"                               # "scheduler" on an autonomous node (WF-008B T12)
    ipc_dir: str = ""                                     # autonomous: the gateway's directory (`<ipc>`), else unused
    socket_gid: object = None                             # autonomous: the ops gid (transport), else None (0600)
    # WF-008C, injected by the node service (never read from a file the service identity could write; forgesched never
    # imports forgenode, AC-9): the container execution config {"runtime_id", "image", "egress_image"?}; the controlled-egress
    # capability probe `() -> {available, reason, profiles, enforcement_image_id}` (nothing injected: controlled-egress is
    # refused); the vault reader `(slots) -> {slot: value}` for an attempt's `env:` grants; the A1 record reader
    # `(request_digest=, procedure=, attempt_seq=) -> ([(record, record_digest)], [(bad_id, reason)])`.
    container: object = field(default=None, compare=False, repr=False)
    egress: object = field(default=None, compare=False, repr=False)
    credentials: object = field(default=None, compare=False, repr=False)
    authorizations: object = field(default=None, compare=False, repr=False)

    @property
    def socket_dir(self):
        """Where the gateway binds: the state dir (0600, trusted development) or the IPC dir (0660 ops, autonomous)."""
        return self.ipc_dir or self.state_dir

    @property
    def socket_path(self):
        return os.path.join(self.socket_dir, SOCKET_NAME)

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
    """One adapter declaration: where its class is, how it is built, and whether it is a test double."""
    if not _ADAPTER_NAME.match(name):
        raise _bad("adapter name %r must match [a-z0-9][a-z0-9-]*" % name, field="adapters")
    where = "adapters.%s" % name
    _only(s, ("import_dir", "module", "class", "settings", "contract_module", "grants", "test_double"), where)
    out = {"import_dir": _abs(where + ".import_dir", s.get("import_dir"))}
    for key, pat in (("module", _MODULE), ("class", _IDENT)):
        v = s.get(key)
        if not isinstance(v, str) or not pat.match(v):
            raise _bad("%s.%s must be a Python %s name" % (where, key, "module" if key == "module" else "class"),
                       field="%s.%s" % (where, key))
        out[key] = v
    cm = s.get("contract_module")
    if cm is not None and (not isinstance(cm, str) or not _MODULE.match(cm)):
        raise _bad("%s.contract_module must be a Python module name" % where, field=where + ".contract_module")
    out["contract_module"] = cm
    settings = s.get("settings", {})
    if not isinstance(settings, dict) or not all(isinstance(k, str) and _IDENT.match(k) for k in settings):
        raise _bad("%s.settings must be an object of keyword arguments" % where, field=where + ".settings")
    out["settings"] = dict(settings)
    grants = s.get("grants", [])
    if not isinstance(grants, list) or not all(isinstance(g, str) and _GRANT.match(g) for g in grants):
        raise _bad("%s.grants must be a list of NAME=source:ref grant specs" % where, field=where + ".grants")
    out["grants"] = list(grants)
    td = s.get("test_double", False)
    if not isinstance(td, bool):
        raise _bad("%s.test_double must be a boolean" % where, field=where + ".test_double")
    out["test_double"] = td
    return out


def validate_runner(data, state_dir):
    """`runner.json` -> the fields of `Config` (without operators)."""
    _only(data, ("schema", "adapters", "node", "verification", "operators_file"), "runner.json")
    if data.get("schema") != SCHEMA:
        raise _bad("runner.json schema must be %s" % SCHEMA, field="schema")
    adapters = data.get("adapters", {})
    if not isinstance(adapters, dict):
        raise _bad("adapters must be a JSON object", field="adapters")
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


AUTONOMOUS_BACKENDS = ("container",)


_IMAGE_ID = __import__("re").compile(r"\Asha256:[0-9a-f]{64}\Z")
_RUNTIME_ID = __import__("re").compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")


def container_config(c):
    """The injected container execution config: `{"runtime_id", "image": {"image_id", ...}, "egress_image"?: {"image_id", ...},
    "history_verifier_image"?: {"image_id", ...}, "harness_image"?: {"image_id", "definition"}}` (the WF-008A RunRequest's own
    shapes; the history verifier is WF-008C I13's trusted image, absent = native gates on this backend are incomplete; the
    harness image is the node-derived Claude Code worker of integration.md §7.7, the api-key-container mode's ONLY image,
    absent = that mode cannot run; `data_root`, the registered runtime's data-root path, whose identity every controller and verifier
    process re-reads for daemon continuity: absent = continuity is `unknown`, every container attempt refused). None stays None (no
    container execution)."""
    if c is None:
        return None
    _only(c, ("runtime_id", "image", "egress_image", "history_verifier_image", "harness_image", "data_root"), "container")
    if not isinstance(c.get("runtime_id"), str) or not _RUNTIME_ID.match(c["runtime_id"]):
        raise _bad("container.runtime_id must be a runtime id", field="container.runtime_id")
    out = {"runtime_id": c["runtime_id"]}
    for k in ("image", "egress_image", "history_verifier_image", "harness_image"):
        if k not in c:
            continue
        v = c[k]
        if not isinstance(v, dict) or not isinstance(v.get("image_id"), str) or not _IMAGE_ID.match(v["image_id"]):
            raise _bad("container.%s must be an object with image_id sha256:<64 hex>" % k, field="container." + k)
        out[k] = dict(v)
    if "image" not in out:
        raise _bad("container.image is required", field="container.image")
    if out.get("egress_image", {}).get("image_id") == out["image"]["image_id"]:
        raise _bad("the enforcement image is never the worker image", field="container.egress_image")
    if "history_verifier_image" in out and out["history_verifier_image"]["image_id"] in (
            out["image"]["image_id"], out.get("egress_image", {}).get("image_id")):
        raise _bad("the history verifier is its own image", field="container.history_verifier_image")
    if "harness_image" in out:
        if not isinstance(out["harness_image"].get("definition"), str) or not out["harness_image"]["definition"]:
            raise _bad("container.harness_image names its definition (worker-image-claude/definition.json)",
                       field="container.harness_image")
        if out["harness_image"]["image_id"] in (out["image"]["image_id"], out.get("egress_image", {}).get("image_id"),
                                                out.get("history_verifier_image", {}).get("image_id")):
            raise _bad("the harness image is its own, node-derived image", field="container.harness_image")
    if "data_root" in c:          # the runtime's data-root path: its identity is the continuity evidence `register` recorded
        out["data_root"] = _abs("container.data_root", c["data_root"])
    return out


def _callable(name, f):
    if f is not None and not callable(f):
        raise _bad("%s must be callable" % name, field=name)
    return f


def autonomous(state_dir, *, ipc_dir, ops_gid, operators_raw, operators_file, node_state, service_uid, container=None,
               egress=None, credentials=None, authorizations=None, adapters=None):
    """The scheduler's configuration on an autonomous node (WF-008B T12, plan §10), from the root-owned deployment, never
    from a file the service identity could write:
    * `operators_raw`: the bytes of the root-owned `operators.json` (root 0644, read by the caller through
      `forgenode.config.read_protected`), validated here like a runner's; authorization stays the kernel peer uid;
    * the gateway in `ipc_dir` (service-owned, group `ops_gid`), socket 0660: the ops group is transport only;
    * the container backend only; the execution adapters are exactly the declarations the node service built from its
      root-owned adapter configuration (WF-008C, `adapters`: {name: declaration}, validated like `runner.json`'s and loaded
      by `autonomous.serve` through `load_adapters`, so a test double is refused here exactly as on a runner); none
      declared = no adapter: a submit naming one is refused `harness_unavailable` and nothing dispatches; recovery,
      status, cancel and reconcile work;
    * `service_uid` (the node's service identity) is never an operator: a process that runs as the service identity, such
      as a rootless container's root, would otherwise pass the gateway's peer-uid check (security review S-1).
    * WF-008C (all injected by the node service, each optional, each absent = that capability refused): `container` the
      execution config, `egress` the controlled-egress capability probe, `credentials` the vault reader, `authorizations`
      the A1 record reader (see `Config`).
    Everything else keeps its documented default."""
    _abs("state_dir", state_dir)
    _abs("ipc_dir", ipc_dir)
    _abs("operators_file", operators_file)
    _abs("node_state", node_state)
    if not isinstance(ops_gid, int) or isinstance(ops_gid, bool) or not 0 < ops_gid < 2 ** 31:
        raise _bad("the ops gid must be a positive integer", field="ops_gid")
    try:
        data = json.loads(operators_raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, AttributeError) as e:
        raise _bad("%s is not valid JSON: %s" % (operators_file, e), path=operators_file) from None
    if not isinstance(service_uid, int) or isinstance(service_uid, bool) or not 0 < service_uid < 2 ** 32 - 1:
        raise _bad("the service uid must be a positive integer", field="service_uid")
    operators = validate_operators(data)
    if service_uid in operators:
        raise _bad("uid %d is the node's service identity and can never be an operator" % service_uid,
                   field="operators", reason="service_uid_is_operator")
    if adapters is not None and not isinstance(adapters, dict):
        raise _bad("the node's adapter declarations must be an object", field="adapters")
    decls = {n: _adapter_settings(n, d) for n, d in sorted((adapters or {}).items())}
    return Config(state_dir=state_dir, adapters=decls, backends=AUTONOMOUS_BACKENDS, operators=operators,
                  operators_file=operators_file, node_state=node_state, session="scheduler", ipc_dir=ipc_dir,
                  socket_gid=ops_gid, container=container_config(container), egress=_callable("egress", egress),
                  credentials=_callable("credentials", credentials), authorizations=_callable("authorizations", authorizations))


def load(state_dir, *, allow_sticky=False):
    """Verify the state dir, then read and validate `runner.json` and the operators file."""
    check_state_dir(state_dir, allow_sticky=allow_sticky)
    fields = validate_runner(read_private_json(os.path.join(state_dir, RUNNER_FILE), allow_sticky=allow_sticky),
                             state_dir)
    ops_path = fields["operators_file"]
    ops = validate_operators(read_private_json(ops_path, allow_sticky=allow_sticky,
                                               private_parent=os.path.dirname(ops_path) == state_dir))
    return Config(state_dir=state_dir, operators=ops, allow_sticky=allow_sticky, **fields)


class _Refused(Exception):
    def __init__(self, code, action):
        super().__init__(action)
        self.code, self.action = code, action


def _is_test_double(obj):
    if getattr(obj, "test_double", False) is True:
        return True
    decl = getattr(obj, "declaration", None)
    if callable(decl):
        try:
            d = decl()
        except Exception:  # noqa: BLE001 - a declaration that cannot be read is not evidence either way
            return False
        if getattr(d, "test_double", False) is True or (isinstance(d, dict) and d.get("test_double") is True):
            return True
    return False


def _import(import_dir, module, allow_sticky):
    """Import `module` with `import_dir` first on sys.path (a trusted directory chain: no group/other-writable link)."""
    import importlib
    try:
        os.close(_fs.open_dir_chain(import_dir, allow_sticky=allow_sticky))
    except WorkerError as e:
        raise _Refused("harness_unavailable", "the adapter import dir %s cannot be trusted: %s" % (import_dir, e.message))
    if import_dir not in sys.path:
        sys.path.insert(0, import_dir)
    try:
        return importlib.import_module(module)
    except Exception as e:  # noqa: BLE001 - any import failure is the adapter being unavailable
        raise _Refused("harness_unavailable", "import %s failed: %s: %s" % (module, type(e).__name__, str(e)[:200]))


def load_adapter(name, decl, *, allow_sticky=False):
    """-> (adapter, contract module or None: its `LaunchContext` and `usage_delta`). Raises `_Refused` (harness_unavailable) for a test double or a failure."""
    if name in TEST_DOUBLE_NAMES or decl.get("test_double"):
        raise _Refused("harness_unavailable", TEST_DOUBLE_REFUSAL)
    mod = _import(decl["import_dir"], decl["module"], allow_sticky)
    cls = getattr(mod, decl["class"], None)
    if not isinstance(cls, type):
        raise _Refused("harness_unavailable", "%s has no class %s" % (decl["module"], decl["class"]))
    if getattr(cls, "test_double", False) is True:
        raise _Refused("harness_unavailable", TEST_DOUBLE_REFUSAL)
    try:
        adapter = cls(**decl["settings"])
    except Exception as e:  # noqa: BLE001
        raise _Refused("harness_unavailable", "%s(**settings) failed: %s: %s" % (decl["class"], type(e).__name__, str(e)[:200]))
    if _is_test_double(adapter):
        raise _Refused("harness_unavailable", TEST_DOUBLE_REFUSAL)
    contract = None
    if decl.get("contract_module"):
        contract = _import(decl["import_dir"], decl["contract_module"], allow_sticky)
        if not callable(getattr(contract, "usage_delta", None)) or not callable(getattr(contract, "LaunchContext", None)):
            raise _Refused("harness_unavailable", "%s has no LaunchContext / usage_delta" % decl["contract_module"])
    return adapter, contract


def load_adapters(cfg):
    """Build every adapter `runner.json` declares. -> (adapters {name: adapter}, contracts {name: contract module},
    problems {name: {"code", "action"}}). A refused adapter is a problem, never a fallback."""
    adapters, contracts, problems = {}, {}, {}
    for name, decl in sorted(cfg.adapters.items()):
        try:
            adapters[name], contracts[name] = load_adapter(name, decl, allow_sticky=cfg.allow_sticky)
        except _Refused as e:
            problems[name] = {"code": e.code, "action": e.action}
    return adapters, contracts, problems


class RefusedAdapter:
    """What an autonomous node offers under the name of an adapter it refused (a test double, a declaration that does not
    load, the synthetic acceptance adapter on a production node): nothing runs, and a submit naming it is refused
    `harness_unavailable` by its readiness, with the action that fixes it, before anything is written. Never a fallback:
    `launch` and `decode` refuse too."""
    refused = True
    test_double = False

    def __init__(self, name, code, action):
        self.name, self.code, self.action = name, code if code in ("harness_unavailable", "credential_unavailable") \
            else "harness_unavailable", str(action)[:500] or "see forge-node doctor"

    def capabilities(self):
        # the native procedures, so a native request reaches readiness and its actionable refusal (instead of plan_not_executable)
        return {"procedures": {"native-execute": "emulated", "native-review": "emulated"}, "cap_kind": "soft"}

    def readiness(self, ctx=None):
        from types import SimpleNamespace
        return SimpleNamespace(ready=False, code=self.code, action=self.action)

    def launch(self, ctx):
        raise RuntimeError("adapter %s is refused on this node: %s" % (self.name, self.action))

    def decode(self, chunks, *, complete, resume_session=None):
        raise RuntimeError("adapter %s is refused on this node" % self.name)


def adapter_wiring_problems(cfg):
    """{name: why} for every configured adapter that cannot be offered (a test double, an import that fails)."""
    return {name: p["action"] for name, p in load_adapters(cfg)[2].items()}
