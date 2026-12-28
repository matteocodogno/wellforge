"""The run request (`wellforge-run-request/1`), roles, the submit pipeline and approval decisions (plan §4, §17).

Every function here returns a reply dict: `{"ok": True, ...}` or `{"ok": False, "error": code, "detail": ...}`.
Every refusal is journaled in the store's node journal (`journal_node(kind="refusal")`) before it is
returned, and leaves every run unchanged. The caller's uid is an argument the gateway takes from the
kernel; any `uid` / `user` / `caller` field in a body is dropped unread (`IDENTITY_FIELDS`).

**Submit** (`submit`), each step passes or refuses with a code, and nothing is written before step 9:

1. schema (`request_invalid`); role `operator`, plus `approver` when `preauthorized` is non-empty (R12)
   (`caller_unknown`, `role_refused`); a replayed `request_id` returns the original reply when its digest
   is identical and is `request_conflict` otherwise; then `profile: native` on a backend whose workers do not
   receive the base's whole history (container) is `verification_unavailable`, reason `native_history_unavailable`
   (D-NATCONT-1, `check_native_history`), before the base is fetched;
2. `base` is a full sha, fetched from `repo` into the run repository when a `fetch_base` is wired (`base_invalid`);
   a native request fetches the base's WHOLE ancestry, verified complete: a shallow source is `base_invalid` with reason
   `history_incomplete` (D-SHALLOW-1: the native gate judges history, and truncated history is never judged as complete);
3. the spec frontmatter at `base`, read through `spec_reader(sha, path)` - never a working tree
   (`spec_unavailable`, `spec_unreadable`);
4. effective risk = max(declared, spec `risk:`) by forge-state's `RISK_RANK`; `native` only when
   forge-state's `native_assessment` allows it and the risk is not critical (`profile_not_permitted`);
   the profile is never changed;
5. the plan `compiled/[native/]<rigor>.plan.json`: one bounded snapshot, validated once (B-1);
6. `dispatch.build_tasks` - the executability check (`plan_not_executable`);
7. adapter, backend, the **execution envelope** and `readiness()` and `verification.required` against this node
   (`harness_unavailable`, `node_unavailable`, `credential_unavailable`, `verification_unavailable`). The envelope check (`check_envelope`, AC-5.1) asks
   WF-008A's own matrix (`forgeworker.policy.cell`) about every network policy an attempt of this run would
   request (`supervisor.attempt_network`, per launching task kind of the built plan), on the node's profile.
   An unavailable cell refuses the submit with `harness_unavailable` (reason `envelope_unsupported`, WF-008A's
   code in `detail.refusal_code`) before any row, readiness probe or credential lookup. Dispatch still negotiates every attempt with WF-008A (defense in depth);
8. the budget cap kind from the adapter (`soft` unless it declares `strict`);
9. the writes, each under a request id derived from `request_id`, so a crash part-way is finished by a
   replay: run (`create_run(plan_bytes=...)`, the step-5 snapshot), `run_request` (fingerprint = `canonical.fingerprint`), tasks,
   specs, edges, budget (`run_deadline_utc = now + run_wall_s`), the `granted` approval rows of the
   preauthorized gates, and last the run head = base, which marks the submit complete.

**Approval binding.** A gate's approval binds (run, task, request digest, gate, scope digest, revision).
- A gate that is NOT preauthorized gets no approval row at submit: its approval task alone. The scheduler opens
  the pending approval (`open_reachable_approvals`) when the gate becomes reachable - every `start`
  prerequisite of its task succeeded - at the run head of that moment. Binding it at submit (revision = base)
  made it unanswerable once native `prepare` moved the head. `status` shows the pending binding, which is what
  `approve` / `reject` pass back. A head that moves after the approval opened still makes it `stale` (the
  store refuses a decision at another revision); it is not reopened by itself.
- A preauthorized gate is written `granted` at submit, bound to (run, task, request digest, gate, scope
  digest) and the base as its recorded revision, and is never asked again, whatever the head does later. The
  revision is not part of a preauthorization by design: the request digest already pins the base the
  approver authorized, and the work between base and the gate is the plan that digest covers.
"""
from __future__ import annotations

import datetime
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid

from . import SchedError, dispatch

_SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from forgerun import canonical  # noqa: E402
from forgerun.clock import format_ts, parse_ts  # noqa: E402
from forgerun.errors import StoreError  # noqa: E402
from forgerun import store as rstore  # noqa: E402

SCHEMA = "wellforge-run-request/1"
PLUGIN_DIR = os.path.dirname(_SCRIPTS)
COMPILED_DIR = os.path.join(PLUGIN_DIR, "config", "workflows", "compiled")
MAX_REQUEST_BYTES = 64 * 1024
IDENTITY_FIELDS = ("uid", "user", "caller")

PROFILES = ("full", "native")
RIGORS = ("mvp", "production")
RISKS = ("low", "standard", "critical")
ADAPTERS = ("fake", "claude-code", "synthetic-acceptance")   # forgesched.acceptance.NAME: offered only on a synthetic node
BACKENDS = ("host", "container")
NETWORK_POLICIES = ("unrestricted", "none", "run-local", "controlled-egress")
EGRESS_POLICY = "controlled-egress"      # WF-008C: names a protected-catalogue profile (envelope.egress_profile); container only
EFFECT_SCOPES = ("workspace", "external")
DEFAULT_TOOLS = ("Read", "Glob", "Grep", "Edit", "Write")
BUDGET_DEFAULTS = {"run_wall_s": 3600, "attempt_timeout_s": 1200, "max_attempts": 2, "max_remediation": 1,
                   "cost_ceiling_usd": None, "token_ceiling": None}
MAX_RUN_WALL_S = 7 * 86400
MAX_ATTEMPT_S = 86400

# the closed command set and who may run each one (plan §4 "Roles")
COMMANDS = ("submit", "status", "list", "cancel", "approve", "reject", "reconcile", "ping")
ROLE_OF = {"submit": "operator", "cancel": "operator", "reconcile": "operator",
           "approve": "approver", "reject": "approver", "status": None, "list": None, "ping": None}
# what a command other than submit may carry; anything run-shaping is `scope_change_refused` (AC-8.2)
COMMAND_FIELDS = {
    "status": ("run_id",), "list": (), "ping": (), "cancel": ("run_id", "request_id"),
    "reconcile": ("run_id", "request_id"),
    "approve": ("run_id", "task_id", "request_sha256", "gate", "scope_sha256", "revision", "request_id"),
    "reject": ("run_id", "task_id", "request_sha256", "gate", "scope_sha256", "revision", "request_id"),
}
SCOPE_FIELDS = ("scope", "envelope", "budgets", "profile", "objective", "harness", "verification", "preauthorized",
                "acceptance", "rigor", "declared_risk", "base", "feature", "repo", "schema")

_RID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")      # \Z: `$` would let a trailing newline through
_FEATURE = re.compile(r"^specs/[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_AC = re.compile(r"^AC-[A-Za-z0-9.\-]{1,32}$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$")
_VERIFY = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,99}$")
_FULL_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_EGRESS_PROFILE = re.compile(r"\A[a-z][a-z0-9-]{0,47}\Z")   # the WF-008A catalogue's profile grammar
_STEP = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


# ── forge-state, imported the way native-gate.py does ──────────────────────────────────────────
_FS = None


def forge_state():
    """forge-state.py next to this package. Missing or unloadable (a broken install): `plan_not_executable`, reason
    `forge_state_unavailable`, structured and journaled like every refusal, never an unhandled error that drops the
    operator's connection without a reply (WF-008C track D: found by the installed-bundle acceptance)."""
    global _FS
    if _FS is None:
        path = os.path.join(_SCRIPTS, "forge-state.py")
        try:
            sp = importlib.util.spec_from_file_location("wf_forge_state", path)
            mod = importlib.util.module_from_spec(sp)
            sp.loader.exec_module(mod)
        except Exception as e:  # noqa: BLE001 - an install without its workflow state engine admits nothing
            raise SchedError("plan_not_executable", "the workflow state engine %s cannot be loaded (%s): the installed "
                             "release is incomplete; run `forge-node verify`, then reinstall the release" % (path, type(e).__name__),
                             {"reason": "forge_state_unavailable", "path": path}) from None
        _FS = mod
    return _FS


# ── schema ─────────────────────────────────────────────────────────────────────────────────────
def _invalid(field, reason, **more):
    return SchedError("request_invalid", "%s: %s" % (field, reason), dict(more, field=field, reason=reason))


def _obj(value, field, allowed, required=()):
    if not isinstance(value, dict):
        raise _invalid(field, "must be a JSON object")
    unknown = sorted(set(value) - set(allowed))
    if unknown:
        raise _invalid(field, "unknown field(s) %s" % ", ".join(unknown), unknown=unknown)
    absent = [k for k in required if k not in value]
    if absent:
        raise _invalid(field, "missing field(s) %s" % ", ".join(absent), missing=absent)
    return value


def _str(value, field, *, pattern=None, max_len=200, enum=None):
    if not isinstance(value, str) or not value or len(value) > max_len or "\0" in value:
        raise _invalid(field, "must be a non-empty string of at most %d characters" % max_len)
    if enum is not None and value not in enum:
        raise _invalid(field, "must be one of %s" % ", ".join(enum), allowed=list(enum))
    if pattern is not None and not pattern.match(value):
        raise _invalid(field, "has an invalid format")
    return value


def _int(value, field, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise _invalid(field, "must be an integer in %d..%d" % (low, high))
    return value


def _list(value, field, item, *, max_items=200, unique=True):
    if not isinstance(value, list) or len(value) > max_items:
        raise _invalid(field, "must be a list of at most %d items" % max_items)
    out = [item(v, "%s[%d]" % (field, i)) for i, v in enumerate(value)]
    if unique and len(set(out)) != len(out):
        raise _invalid(field, "has duplicates")
    return out


def _glob(value, field):
    _str(value, field, max_len=512)
    if value.startswith("/") or "\n" in value or ".." in value.split("/") or "\\" in value:
        raise _invalid(field, "must be a repo-relative glob (no leading '/', no '..', no backslash)")
    return value


def _tool(value, field):
    _str(value, field, max_len=200)
    if "\n" in value or "\r" in value:
        raise _invalid(field, "must be one line")
    return value


def strip_identity(obj):
    """A copy of `obj` without `uid` / `user` / `caller`: identity comes from the kernel, never the body."""
    return {k: v for k, v in obj.items() if k not in IDENTITY_FIELDS} if isinstance(obj, dict) else obj


def parse_request(raw):
    """Validate a `wellforge-run-request/1` object strictly; return it normalized (defaults filled in).
    Raises `SchedError("request_invalid")` naming the field."""
    r = strip_identity(raw)
    _obj(r, "request", ("schema", "request_id", "repo", "base", "feature", "objective", "acceptance", "profile",
                        "rigor", "declared_risk", "harness", "scope", "envelope", "budgets", "verification",
                        "preauthorized"),
         ("schema", "request_id", "repo", "base", "feature", "objective", "rigor", "declared_risk", "harness",
          "scope", "envelope"))
    if r["schema"] != SCHEMA:
        raise _invalid("schema", "must be %s" % SCHEMA)
    out = {"schema": SCHEMA, "request_id": _str(r["request_id"], "request_id", pattern=_RID, max_len=128)}
    repo = _str(r["repo"], "repo", max_len=4096)
    if not os.path.isabs(repo) or os.path.normpath(repo) != repo:
        raise _invalid("repo", "must be a normalized absolute path")
    out["repo"] = repo
    out["base"] = _str(r["base"], "base", max_len=64)
    out["feature"] = _str(r["feature"], "feature", pattern=_FEATURE, max_len=134)
    out["objective"] = _str(r["objective"], "objective", max_len=16384)
    out["acceptance"] = _list(r.get("acceptance", []), "acceptance",
                              lambda v, f: _str(v, f, pattern=_AC, max_len=36))
    out["profile"] = _str(r.get("profile", "full"), "profile", enum=PROFILES)
    out["rigor"] = _str(r["rigor"], "rigor", enum=RIGORS)
    out["declared_risk"] = _str(r["declared_risk"], "declared_risk", enum=RISKS)
    h = _obj(r["harness"], "harness", ("adapter", "model", "effort", "tools"), ("adapter",))
    harness = {"adapter": _str(h["adapter"], "harness.adapter", enum=ADAPTERS)}
    for k in ("model", "effort"):
        v = h.get(k)
        harness[k] = None if v is None else _str(v, "harness.%s" % k, pattern=_MODEL, max_len=100)
    harness["tools"] = _list(h.get("tools", list(DEFAULT_TOOLS)), "harness.tools", _tool, max_items=64)
    if not harness["tools"]:
        # an empty list is not "no tools": the adapter treats it as "not named" and would fall back to its default
        raise _invalid("harness.tools", "must name at least one tool (omit it for the default)")
    out["harness"] = harness
    s = _obj(r["scope"], "scope", ("paths", "resources"))
    out["scope"] = {"paths": _list(s.get("paths", []), "scope.paths", _glob),
                    "resources": _list(s.get("resources", []), "scope.resources",
                                       lambda v, f: _str(v, f, pattern=_NAME, max_len=100))}
    e = _obj(r["envelope"], "envelope", ("backend", "network_policy", "effect_scope", "egress_profile"), ("backend",))
    out["envelope"] = {"backend": _str(e["backend"], "envelope.backend", enum=BACKENDS),
                       "network_policy": _str(e.get("network_policy", "none"), "envelope.network_policy",
                                              enum=NETWORK_POLICIES),
                       "effect_scope": _str(e.get("effect_scope", "workspace"), "envelope.effect_scope",
                                            enum=EFFECT_SCOPES)}
    # WF-008C: controlled-egress names ONE catalogue profile (never a destination list), and only it carries one; the profile is
    # part of the envelope, so the approval scope digest (scope_digest) covers it. The host backend cannot enforce it.
    if out["envelope"]["network_policy"] == EGRESS_POLICY:
        if "egress_profile" not in e:
            raise _invalid("envelope.egress_profile", "controlled-egress names a catalogue profile")
        out["envelope"]["egress_profile"] = _str(e["egress_profile"], "envelope.egress_profile", pattern=_EGRESS_PROFILE, max_len=48)
        if out["envelope"]["backend"] != "container":
            raise _invalid("envelope.backend", "controlled-egress is enforced only by the container backend",
                           reason_code="egress_needs_container")
    elif "egress_profile" in e:
        raise _invalid("envelope.egress_profile", "only a controlled-egress envelope names an egress profile")
    b = _obj(r.get("budgets", {}), "budgets", tuple(BUDGET_DEFAULTS))
    budgets = dict(BUDGET_DEFAULTS, **b)
    _int(budgets["run_wall_s"], "budgets.run_wall_s", 1, MAX_RUN_WALL_S)
    _int(budgets["attempt_timeout_s"], "budgets.attempt_timeout_s", 1, min(MAX_ATTEMPT_S, budgets["run_wall_s"]))
    _int(budgets["max_attempts"], "budgets.max_attempts", 1, 3)
    _int(budgets["max_remediation"], "budgets.max_remediation", 0, 2)
    c = budgets["cost_ceiling_usd"]
    if c is not None and (isinstance(c, bool) or not isinstance(c, (int, float)) or not math.isfinite(c) or c < 0):
        raise _invalid("budgets.cost_ceiling_usd", "must be null or a finite number >= 0")
    if budgets["token_ceiling"] is not None:
        _int(budgets["token_ceiling"], "budgets.token_ceiling", 0, 2 ** 62)
    out["budgets"] = budgets
    v = _obj(r.get("verification", {}), "verification", ("required",))
    out["verification"] = {"required": _list(v.get("required", []), "verification.required",
                                             lambda x, f: _str(x, f, pattern=_VERIFY, max_len=64))}
    out["preauthorized"] = _list(r.get("preauthorized", []), "preauthorized",
                                 lambda x, f: _str(x, f, pattern=_STEP, max_len=64))
    if len(canonical.dumps_bytes(out)) > MAX_REQUEST_BYTES:
        raise _invalid("request", "is larger than %d bytes" % MAX_REQUEST_BYTES)
    return out


def request_digest(req):
    return canonical.fingerprint(req)


def scope_digest(req):
    """The authorized scope an approval is bound to: the request's scope and envelope."""
    return canonical.fingerprint({"scope": req["scope"], "envelope": req["envelope"]})


def check_command_args(command, args):
    """A command other than submit: run-shaping fields are `scope_change_refused` (AC-8.2), anything else
    unknown is `request_invalid`. Returns the args without identity fields."""
    if command not in COMMANDS:
        raise SchedError("command_unknown", "%r is not a gateway command" % (command,),
                         {"command": command, "allowed": list(COMMANDS)})
    args = strip_identity(args if args is not None else {})
    if not isinstance(args, dict):
        raise _invalid("args", "must be a JSON object")
    if command == "submit":
        return args
    shaping = sorted(k for k in args if k in SCOPE_FIELDS)
    if shaping:
        raise SchedError("scope_change_refused", "%s cannot change %s: a run's scope, envelope, budget, profile and "
                         "objective are fixed at submit; a new objective needs a new run"
                         % (command, ", ".join(shaping)), {"command": command, "fields": shaping})
    unknown = sorted(set(args) - set(COMMAND_FIELDS[command]))
    if unknown:
        raise _invalid("args", "unknown field(s) %s for %s" % (", ".join(unknown), command), unknown=unknown)
    if "request_id" in args:          # a journal key: the submit pattern, for every command that carries one
        _str(args["request_id"], "request_id", pattern=_RID, max_len=128)
    return args


# ── roles and refusals ─────────────────────────────────────────────────────────────────────────
def check_role(cfg, uid, command, *, extra=()):
    roles = cfg.roles_of(uid)
    if roles is None:
        raise SchedError("caller_unknown", "uid %s is not listed in the operators file" % uid, {"uid": uid})
    need = [r for r in ((ROLE_OF.get(command),) + tuple(extra)) if r]
    lacking = [r for r in need if r not in roles]
    if lacking:
        raise SchedError("role_refused", "uid %s lacks the role(s) %s for %s" % (uid, ", ".join(lacking), command),
                         {"uid": uid, "command": command, "needs": need, "lacking": lacking})
    return roles


def refuse(store, err, *, command, caller_uid, request_id=None, run_id=None, request_sha256=None):
    """Journal the refusal in the node journal, then return its reply. A journal write that fails is
    reported in the reply (`journaled: false`), never swallowed into a different answer."""
    reply = err.to_reply()
    data = {"command": command, "code": err.code, "caller_uid": caller_uid,
            "detail": _jsonable(err.detail), "request_id": request_id, "run_id": run_id,
            "request_sha256": request_sha256}
    journaled = False
    if store is not None:
        try:
            store.journal_node(request_id="refusal:" + uuid.uuid4().hex, kind="refusal", data=data)
            journaled = True
        except (StoreError, ValueError, TypeError) as e:
            reply["detail"]["journal_error"] = str(e)[:300]
    reply["journaled"] = journaled
    return reply


def _jsonable(value):
    try:
        return json.loads(canonical.dumps(value))
    except (TypeError, ValueError):
        return {"repr": repr(value)[:500]}


# ── reading the spec at base ───────────────────────────────────────────────────────────────────
def _git_env():
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "HOME": os.devnull, "GIT_TERMINAL_PROMPT": "0"}
    return env


def git_blob_reader(git_dir, *, git="git", max_bytes=1024 * 1024):
    """`spec_reader(sha, path) -> bytes | None` over a git dir, with no global/system config and no
    working tree: `git cat-file blob <sha>:<path>`. T7's `RunRepo.read_blob` is the production reader."""
    def read(sha, path):
        if not _FULL_SHA.match(sha or "") or not isinstance(path, str) or path.startswith(("/", "-")) \
                or ".." in path.split("/"):
            return None
        r = subprocess.run([git, "--git-dir", git_dir, "-c", "core.fsmonitor=false", "cat-file", "blob",
                            "%s:%s" % (sha, path)], capture_output=True, env=_git_env(), timeout=30)
        if r.returncode != 0 or len(r.stdout) > max_bytes:
            return None
        return r.stdout
    return read


def _spec_facts(spec_reader, req):
    """(frontmatter, assessment-or-None) of the feature's spec at `base`, never a working tree. The spec (and
    the project's `.forge/risk-policy.yml` at base, when there is one) are materialized in a private temp
    dir for forge-state, then removed."""
    rel = req["feature"]
    raw = spec_reader(req["base"], rel + "/spec.md")
    if raw is None:
        raise SchedError("spec_unavailable", "%s/spec.md is not readable at base %s" % (rel, req["base"]),
                         {"feature": rel, "base": req["base"]})
    FS = forge_state()
    tmp = tempfile.mkdtemp(prefix="forgesched-spec-")
    try:
        os.chmod(tmp, 0o700)
        d = os.path.join(tmp, *rel.split("/"))
        os.makedirs(d, mode=0o700)
        spec_path = os.path.join(d, "spec.md")
        with open(spec_path, "wb") as f:
            f.write(raw)
        policy = spec_reader(req["base"], ".forge/risk-policy.yml")
        if policy is not None:
            os.makedirs(os.path.join(tmp, ".forge"), mode=0o700)
            with open(os.path.join(tmp, ".forge", "risk-policy.yml"), "wb") as f:
                f.write(policy)
        fm, err = FS.read_frontmatter(spec_path)
        if err or not isinstance(fm, dict):
            raise SchedError("spec_unreadable", "the spec frontmatter at base cannot be read: %s" % (err or "empty"),
                             {"feature": rel, "base": req["base"]})
        assessment = None
        if req["profile"] == "native":
            assessment = FS.native_assessment(spec_path, fm, tmp, rel)
        return fm, assessment
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def native_verdict(req, effective, fm, a):
    """(allowed, reasons): native only when the risk is not critical and the assessment allows it the way
    `native-gate.py prepare` decides before implementation (footprint assessed, risk within the profile)."""
    FS = forge_state()
    nprof = FS.catalogue_profiles().get(FS.NATIVE) or {}
    reasons = []
    if effective == "critical":
        reasons.append("effective risk is critical: the native profile is not permitted")
    if req["rigor"] not in (nprof.get("tiers") or []):
        reasons.append("the native profile does not run tier %s" % req["rigor"])
    if a is None:
        reasons.append("no native assessment")
    else:
        if not a.get("footprint") or not a.get("footprint_assessed"):
            reasons.append("footprint missing, empty or unknown: unknown impact never earns reduced verification")
        risk_now = max(effective, a.get("footprint_risk") or "critical", key=FS.RISK_RANK.get)
        if risk_now not in (nprof.get("risks") or []):
            reasons.append("risk before implementation is %s" % risk_now)
        if not a.get("acs"):
            reasons.append("spec.md lists no acceptance criteria")
    return not reasons, reasons


# ── store helpers ──────────────────────────────────────────────────────────────────────────────
def _query(store, sql, args=()):
    """A read-only query in the store's own read snapshot (the v3 API has no lookup by request id)."""
    with store._read() as c:  # noqa: SLF001 - same package family; read-only
        cur = c.execute(sql, args)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


def find_run_by_request(store, request_id):
    rows = _query(store, "SELECT run_id, request_sha256 FROM run_requests "
                         "WHERE json_extract(request_json, '$.request_id') = ? ORDER BY created_at LIMIT 1",
                  (request_id,))
    return rows[0] if rows else None


def submit_reply(store, run_id):
    """The submit reply, built only from stored rows, so a replay returns exactly the original: its approvals are
    the preauthorized grants submit wrote (the first row of a preauthorized gate), never one opened later."""
    v = store.run_view(run_id)
    req = v["request"] or {}
    budget = v["budget"] or {}
    pre = set(((req.get("request") or {}).get("preauthorized")) or ())
    tasks, approvals = {}, {}
    for t in v["tasks"]:
        tasks[t["ref"]] = {"task_id": t["task_id"], "kind": (t["spec"] or {}).get("kind")}
        if t["approvals"] and t["ref"] in pre:
            a = t["approvals"][0]
            approvals[t["ref"]] = {"approval_id": a["approval_id"], "task_id": t["task_id"], "gate": a["gate"],
                                   "state": a["state"], "request_sha256": a["request_sha256"],
                                   "scope_sha256": a["scope_sha256"], "revision": a["revision"]}
    return {"ok": True, "command": "submit", "run_id": run_id, "request_id": (req.get("request") or {}).get("request_id"),
            "request_sha256": req.get("request_sha256"), "profile": req.get("profile"),
            "effective_risk": req.get("effective_risk"), "plan_sha256": v["plan_sha256"],
            "cap_kind": budget.get("cap_kind"), "run_deadline_utc": budget.get("run_deadline_utc"),
            "head": (v["head"] or {}).get("head_sha"), "tasks": tasks, "approvals": approvals}


def _plan_path(req):
    sub = ("native",) if req["profile"] == "native" else ()
    return os.path.join(COMPILED_DIR, *sub, "%s.plan.json" % req["rigor"])


def _now(store, clock):
    return (clock or store.clock).now()


# ── submit ─────────────────────────────────────────────────────────────────────────────────────
def submit(store, cfg, request, caller_uid, adapters, *, spec_reader=None, clock=None, fetch_base=None,
           node_profile=None):
    """The submit pipeline (module docstring). Returns the reply; refusals are journaled. `fetch_base(repo, sha)`
    (serve: `RunRepo.fetch_base`, the hardened fetch) brings `base` from the request's repository into the run
    repository before the spec is read there (step 2). `node_profile` is the WF-008A node profile the envelope is
    checked against (step 7); None reads it from the node record (`cfg.node_state`), failing closed."""
    rid = request.get("request_id") if isinstance(request, dict) and isinstance(request.get("request_id"), str) else None
    digest = None
    try:
        req = parse_request(request)
        rid = req["request_id"]
        check_role(cfg, caller_uid, "submit", extra=("approver",) if req["preauthorized"] else ())
        digest = request_digest(req)
        have = find_run_by_request(store, rid)
        if have is not None:
            if have["request_sha256"] != digest:
                raise SchedError("request_conflict", "request %s was already submitted with another digest" % rid,
                                 {"request_id": rid, "run_id": have["run_id"]})
            v = store.run_view(have["run_id"])
            if v["head"] is not None:  # the submit completed: the original reply
                return submit_reply(store, have["run_id"])
        return _submit_checked(store, cfg, req, digest, caller_uid, adapters, spec_reader, clock, fetch_base,
                               node_profile)
    except SchedError as e:
        return refuse(store, e, command="submit", caller_uid=caller_uid, request_id=rid, request_sha256=digest)
    except StoreError as e:
        code = "request_conflict" if e.code == "conflict" else e.code
        return refuse(store, SchedError(code, e.message, e.detail), command="submit", caller_uid=caller_uid,
                      request_id=rid, request_sha256=digest)
    except (ValueError, TypeError) as e:
        return refuse(store, SchedError("request_invalid", str(e)[:300], {}), command="submit",
                      caller_uid=caller_uid, request_id=rid, request_sha256=digest)


ENVELOPE_REFUSAL = "harness_unavailable"   # AC-5.1: the code of an envelope this node cannot run
LAUNCHING_KINDS = ("harness", "gate")   # task kinds that start a WF-008A attempt (approval and close do not)


def _node_profile(cfg):
    """The node's WF-008A profile, read from its record; an unreadable node refuses (fail closed)."""
    try:
        from forgeworker import node as N
        return N.load(cfg.node_state, allow_sticky=getattr(cfg, "allow_sticky", False)).profile
    except Exception as e:  # noqa: BLE001 - no readable node: nothing can be checked, so nothing is accepted
        raise SchedError("node_unavailable", "the node record cannot be read: %s"
                         % (getattr(e, "message", None) or type(e).__name__), {"node_state": cfg.node_state}) from None


def check_envelope(node_profile, envelope, kinds):
    """AC-5.1: refuse an execution envelope WF-008A cannot run, before anything is written.

    For each launching task kind of the run, the network its attempts would request is `supervisor.attempt_network`
    (the dispatch-time decision, reused, not re-derived), and that (profile, backend, policy) is looked up in WF-008A's
    `policy.cell` (the one matrix; nothing here restates it). An unavailable cell, an unknown backend or policy, or an
    unknown profile refuses with `harness_unavailable` (AC-5.1's code for an unavailable envelope), reason
    `envelope_unsupported`, WF-008A's own code in `detail.refusal_code`. Prerequisites of an available cell (continuity, pod self-test,
    preflight, authorization) stay negotiation's: a valid combination such as container + run-local is accepted here."""
    from forgeworker import policy as wp
    from forgeworker.errors import WorkerError
    from .supervisor import attempt_network
    backend, policy = envelope["backend"], envelope["network_policy"]
    base = {"stage": "submit", "node_profile": node_profile, "backend": backend, "network_policy": policy}
    for kind in sorted(set(k for k in kinds if k in LAUNCHING_KINDS)):
        requested = attempt_network(kind, backend, policy)["requested"]
        try:
            c = wp.cell(node_profile, backend, requested)
        except WorkerError as e:
            code = e.code
        except ValueError:
            code = "capability_unavailable"       # an unknown node profile is never permissive
        else:
            if c.status != wp.UNAVAILABLE:
                continue
            code = c.code
        raise SchedError(ENVELOPE_REFUSAL, "the envelope %s + %s cannot run on a %s node: a %s attempt would request "
                         "network policy %s, which WF-008A refuses (%s)" % (backend, policy, node_profile, kind, requested,
                                                                           code),
                         dict(base, reason="envelope_unsupported", refusal_code=code, task_kind=kind, requested=requested))


def egress_capability(cfg):
    """The node's controlled-egress capability `{available, reason, profiles, enforcement_image_id}`, from the probe the node
    service injects (`Config.egress`; forgenode.egress.check). No probe, a probe that fails or answers anything else: unavailable
    - never assumed."""
    probe = getattr(cfg, "egress", None)
    if probe is None:
        return {"available": False, "reason": "egress_not_configured", "profiles": [], "enforcement_image_id": None}
    try:
        cap = probe()
    except Exception as e:  # noqa: BLE001 - a probe that cannot answer is an unavailable capability
        return {"available": False, "reason": "egress_probe_failed:%s" % type(e).__name__, "profiles": [],
                "enforcement_image_id": None}
    if not isinstance(cap, dict) or cap.get("available") is not True or not isinstance(cap.get("profiles"), (list, tuple)) \
            or not isinstance(cap.get("enforcement_image_id"), str):
        why = cap.get("reason") if isinstance(cap, dict) else None
        return {"available": False, "reason": why[:200] if isinstance(why, str) and why else "egress_unavailable", "profiles": [],
                "enforcement_image_id": None}
    return {"available": True, "reason": None, "profiles": [p for p in cap["profiles"] if isinstance(p, str)],
            "enforcement_image_id": cap["enforcement_image_id"]}


def check_egress_capability(cfg, envelope):
    """WF-008C (T8/T9): a controlled-egress envelope is accepted only when the node says the capability is available, the profile
    is in its protected catalogue, and the enforcement image the node verified is the one this scheduler launches. Refused
    `harness_unavailable` (AC-5.1's code for an envelope this node cannot run), before anything is written."""
    cap = egress_capability(cfg)
    base = {"stage": "submit", "network_policy": EGRESS_POLICY, "egress_profile": envelope.get("egress_profile")}
    if not cap["available"]:
        raise SchedError(ENVELOPE_REFUSAL, "controlled egress is not available on this node (%s)" % cap["reason"],
                         dict(base, reason="egress_unavailable", capability_reason=cap["reason"]))
    if envelope.get("egress_profile") not in cap["profiles"]:
        raise SchedError(ENVELOPE_REFUSAL, "egress profile %s is not in this node's catalogue" % envelope.get("egress_profile"),
                         dict(base, reason="egress_profile_unknown", profiles=sorted(cap["profiles"])))
    eimg = ((getattr(cfg, "container", None) or {}).get("egress_image") or {}).get("image_id")
    if eimg != cap["enforcement_image_id"]:
        raise SchedError(ENVELOPE_REFUSAL, "the configured enforcement image is not the one the node verified",
                         dict(base, reason="egress_image_mismatch"))


# D-NATCONT-1, replaced by I13 (WF-008C amendment I13-P1): host gates judge the base's whole history; container gates delegate
# it to the trusted history verifier, so native on container is accepted only where that verifier is usable (below)
NATIVE_HISTORY_BACKENDS = ("host", "container")
VERIFIED_HISTORY_BACKENDS = ("container",)


def native_history_verifier(cfg):
    """None when this node can run the trusted history verifier (the library pin is published and the node's container config
    names exactly that image), else why not. Read at submit; the supervisor re-checks it, three-way, before every gate."""
    from . import historyverify as HV
    try:
        pub = HV.require_published()
    except SchedError:
        return "history_verifier_unpublished"
    img = ((getattr(cfg, "container", None) or {}).get("history_verifier_image") or {})
    if img.get("image_id") != pub["image_id"]:
        return "history_verifier_not_configured"
    return None


def check_native_history(req, cfg=None):
    """D-NATCONT-1 (AC-5.1): refuse `profile: native` on a backend whose workers never receive the authorized base's whole
    history. The native gate judges that history (the spec's first commit, work before base, the full-history secret scan);
    WF-008A gives an isolated (container) worker a depth-1 source bundle, and that is deliberately not widened here. Checked
    first, from the request alone: before the base is fetched, before any row, readiness or credential. Dispatch keeps its
    own layers, unchanged: WF-008A refuses a harness config directory on the container backend (harness_config_host_only,
    so the Claude Code adapter never starts there) and the shipped native gate refuses incomplete history
    (history_incomplete). WF-008C I13 replaces the refusal on the container backend where the trusted history verifier is
    usable (`native_history_verifier`): there the gates delegate every history-dependent check to it; elsewhere, and on any
    other backend, native stays refused (`verifier` names why)."""
    backend = req["envelope"]["backend"]
    why = None
    if req["profile"] == "native" and backend in VERIFIED_HISTORY_BACKENDS:
        why = native_history_verifier(cfg)
    if req["profile"] == "native" and (backend not in NATIVE_HISTORY_BACKENDS or why):
        raise SchedError("verification_unavailable",
                         "the native profile cannot be verified on the %s backend: its workers receive a depth-1 history, "
                         "and the native gate needs the authorized base's whole history. Submit with envelope.backend "
                         "host, or use the full profile" % backend,
                         {"stage": "submit", "reason": "native_history_unavailable", "profile": "native",
                          "backend": backend, "supported_backends": list(NATIVE_HISTORY_BACKENDS),
                          **({"verifier": why} if why else {})})


def _submit_checked(store, cfg, req, digest, caller_uid, adapters, spec_reader, clock, fetch_base=None,
                    node_profile=None):
    # 1b. D-NATCONT-1: a native request the envelope's backend cannot verify, before anything else is touched
    check_native_history(req, cfg)
    # 2. base, present in `repo` and fetched into the run repository (hardened)
    if not _FULL_SHA.match(req["base"]):
        raise SchedError("base_invalid", "base must be a full lowercase commit sha (40 or 64 hex)", {"base": req["base"]})
    if fetch_base is not None:
        try:
            if req["profile"] == "native":
                # D-SHALLOW-1: the native gate judges the base's whole ancestry; truncated history is refused here, never judged
                fetch_base(req["repo"], req["base"], history="complete")
            else:
                fetch_base(req["repo"], req["base"])
        except Exception as e:  # noqa: BLE001 - a base that cannot be fetched is not a base of this repository
            raise SchedError("base_invalid", "base %s cannot be fetched from %s: %s"
                             % (req["base"], req["repo"], getattr(e, "message", type(e).__name__)),
                             {"base": req["base"], "reason": getattr(e, "reason", "fetch_failed")}) from None
    # 3-4. spec at base, effective risk, profile permission (the profile is never changed)
    if spec_reader is None:
        raise SchedError("spec_unavailable", "no spec reader is configured: the spec cannot be read at base", {})
    fm, assessment = _spec_facts(spec_reader, req)
    FS = forge_state()
    spec_risk = fm.get("risk") or "standard"
    if spec_risk not in FS.RISK_RANK:
        spec_risk = "critical"                      # an unknown value never relaxes anything
    effective = max(req["declared_risk"], spec_risk, key=FS.RISK_RANK.get)
    if req["profile"] == "native":
        ok, reasons = native_verdict(req, effective, fm, assessment)
        if not ok:
            raise SchedError("profile_not_permitted", "the native profile is not permitted for this request",
                             {"profile": "native", "effective_risk": effective, "reasons": reasons[:8]})
    # 5. the plan: ONE bounded snapshot, validated by the store's authoritative validator (B-1, WF-009 D1). Tasks,
    # edges, footprints, gates and approval bindings are derived from this plan only, and these exact bytes are
    # what create_run persists (plan_bytes): a compiled-plan file replaced after this read cannot split them.
    path = _plan_path(req)
    try:
        plan_raw, plan = rstore.read_plan_snapshot(path)
    except StoreError as e:
        reason = e.detail.get("reason", "unreadable")
        raise SchedError("plan_not_executable", "the compiled plan %s cannot be used: %s" % (path, e.message),
                         {"plan": path, "missing": [{"plan": path, "reason": reason}]}) from None
    except RuntimeError as e:      # a broken install (the plan schema unreadable): fail closed, structured, before any row
        raise SchedError("plan_not_executable", "the compiled plan %s cannot be validated: %s" % (path, str(e)[:200]),
                         {"plan": path, "missing": [{"plan": path, "reason": "validator_unavailable"}]}) from None
    # 6. executability (before any row)
    name = req["harness"]["adapter"]
    adapter = (adapters or {}).get(name)
    if adapter is None:
        raise SchedError("harness_unavailable", "adapter %s is not configured on this node" % name,
                         {"adapter": name, "action": "configure adapters.%s in runner.json" % name})
    try:
        caps = adapter.capabilities() or {}
    except Exception as e:  # noqa: BLE001 - an adapter that cannot say what it does runs nothing
        raise SchedError("harness_unavailable", "adapter %s capabilities failed: %s" % (name, type(e).__name__),
                         {"adapter": name}) from None
    if (getattr(adapter, "__dict__", None) or {}).get("credential_mode") == "api-key-container" and (
            req["envelope"]["backend"] != "container" or req["envelope"]["network_policy"] != EGRESS_POLICY
            or getattr(cfg, "session", "runner") != "scheduler"):
        # WF-008C §3.1: never reached by fallback; only isolated, under controlled egress, on an autonomous node (A1)
        raise SchedError("harness_unavailable", "adapter %s runs its container API-key mode only on an autonomous node's "
                         "container backend under controlled-egress" % name,
                         {"adapter": name, "reason": "api_key_container_not_isolated"})
    built = dispatch.build_tasks(plan, req["profile"], req, caps)
    approval_refs = set(built.approvals)
    unknown = [g for g in req["preauthorized"] if g not in approval_refs]
    if unknown:
        raise SchedError("request_invalid", "preauthorized names gate(s) the plan does not have: %s" % ", ".join(unknown),
                         {"field": "preauthorized", "unknown": unknown, "gates": sorted(approval_refs)})
    # 7. readiness on this node
    if req["envelope"]["backend"] not in cfg.backends:
        raise SchedError("harness_unavailable", "backend %s is not available on this node" % req["envelope"]["backend"],
                         {"backend": req["envelope"]["backend"], "available": list(cfg.backends)})
    check_envelope(node_profile if node_profile is not None else _node_profile(cfg), req["envelope"],
                   [s["kind"] for s in built.specs.values()])
    if req["envelope"]["network_policy"] == EGRESS_POLICY:
        check_egress_capability(cfg, req["envelope"])
    try:
        ready = adapter.readiness(None)
    except Exception as e:  # noqa: BLE001
        raise SchedError("harness_unavailable", "adapter %s readiness failed: %s" % (name, type(e).__name__),
                         {"adapter": name}) from None
    if not ready.ready:
        raise SchedError(ready.code, "adapter %s is not ready" % name, {"adapter": name, "action": ready.action})
    lacking = [c for c in req["verification"]["required"] if c not in cfg.verification]
    if lacking:
        raise SchedError("verification_unavailable", "required verification is unavailable on this node: %s"
                         % ", ".join(lacking), {"missing": lacking, "available": sorted(cfg.verification)})
    # 8. cap kind
    cap_kind = "strict" if caps.get("cap_kind") == "strict" else "soft"
    # 9. writes
    return _write(store, req, digest, caller_uid, plan, plan_raw, path, built, effective, cap_kind, clock)


def _write(store, req, digest, caller_uid, plan, plan_raw, path, built, effective, cap_kind, clock):
    rid = req["request_id"]

    def sub(*parts):
        return "submit:%s:%s" % (rid, ":".join(parts))
    created = store.create_run(request_id=sub("run"), feature=req["feature"].split("/", 1)[1], command="headless",
                               plan_bytes=plan_raw, plan_source=path)
    # defense in depth: create_run validated these same bytes, so the digests agree unless the store itself is defective
    if created["plan_sha256"] != plan["plan_sha256"]:
        raise SchedError("plan_not_executable", "the persisted plan differs from the authorized one",
                         {"plan": path, "authorized": plan["plan_sha256"], "persisted": created["plan_sha256"]})
    run_id = created["run_id"]
    store.record_run_request(request_id=sub("request"), run_id=run_id, request=req, request_sha256=digest,
                             caller_uid=caller_uid, profile=req["profile"], base_sha=req["base"],
                             effective_risk=effective)
    ids = {}
    for ref, ref_kind in built.tasks:
        ids[ref] = store.add_task(request_id=sub("task", ref), run_id=run_id, ref=ref, ref_kind=ref_kind)["task_id"]
    for ref, _k in built.tasks:
        s = built.specs[ref]
        store.add_task_spec(request_id=sub("spec", ref), task_id=ids[ref], kind=s["kind"], procedure=s["procedure"],
                            footprint=s["footprint"], retry_class=s["retry_class"], max_attempts=s["max_attempts"])
    for t, p, kind in built.edges:
        store.add_edge(request_id=sub("edge", t, p), run_id=run_id, task_id=ids[t], prereq_task_id=ids[p], kind=kind)
    if store.run_view(run_id)["budget"] is None:
        b = req["budgets"]
        deadline = format_ts(parse_ts(_now(store, clock)) + datetime.timedelta(seconds=b["run_wall_s"]))
        store.set_budget(request_id=sub("budget"), run_id=run_id, cap_kind=cap_kind, run_deadline_utc=deadline,
                         attempt_timeout_s=b["attempt_timeout_s"], max_remediation=b["max_remediation"],
                         cost_ceiling_usd=b["cost_ceiling_usd"], token_ceiling=b["token_ceiling"])
    scope = scope_digest(req)
    for ref in built.approvals:
        if ref not in req["preauthorized"]:
            continue   # opened when the gate becomes reachable, at the head of that moment (module docstring)
        store.open_approval(request_id=sub("approval", ref), run_id=run_id, task_id=ids[ref], request_sha256=digest,
                            gate=ref, scope_sha256=scope, revision=req["base"], granted_by_uid=caller_uid)
    store.cas_run_head(request_id=sub("head"), run_id=run_id, expected_sha=None, new_sha=req["base"])
    return submit_reply(store, run_id)


# ── approval decisions ─────────────────────────────────────────────────────────────────────────
def open_reachable_approvals(store, view):
    """Open the pending approval of every approval task of an open run that became reachable: it is pending or
    ready, has no approval row yet, and every `start` prerequisite succeeded. Bound to the run head now (module
    docstring). Idempotent: the request id names (run, task, head). Returns the approval ids opened."""
    from . import policy
    if view.get("state") != "open":
        return []
    head = (view.get("head") or {}).get("head_sha")
    req = view.get("request") or {}
    if not head or not req.get("request_sha256") or not req.get("request"):
        return []    # a submit not finished yet (the head is written last)
    by_id = {t["task_id"]: t for t in view.get("tasks") or []}
    opened = []
    for t in view.get("tasks") or []:
        if (t.get("spec") or {}).get("kind") != "approval" or t.get("approvals") \
                or t.get("state") not in policy.RUNNABLE or not policy.start_clear(t, by_id):
            continue
        try:
            r = store.open_approval(request_id="approval-open:%s:%s:%s" % (view["run_id"], t["task_id"], head),
                                    run_id=view["run_id"], task_id=t["task_id"], request_sha256=req["request_sha256"],
                                    gate=t["ref"], scope_sha256=scope_digest(req["request"]), revision=head)
            opened.append(r["approval_id"])
        except StoreError:
            pass     # the run closed or moved under us: the next tick looks again
    return opened


def decide(store, cfg, args, caller_uid, decision):
    """`approve` / `reject` with the full binding (run, task, request digest, gate, scope digest, revision).
    The store refuses a mismatch, a stale revision, a second decision and a reused request id."""
    command = "approve" if decision == "granted" else "reject"
    a = args if isinstance(args, dict) else {}
    rid, run_id = a.get("request_id"), a.get("run_id")
    try:
        a = check_command_args(command, args)
        check_role(cfg, caller_uid, command)
        missing = [k for k in COMMAND_FIELDS[command] if k not in a]
        if missing:
            raise _invalid("args", "missing field(s) %s" % ", ".join(missing), missing=missing)
        for k in ("run_id", "task_id", "gate"):
            _str(a[k], k, max_len=200)
        for k in ("request_sha256", "scope_sha256"):
            _str(a[k], k, pattern=_HEX64, max_len=64)
        _str(a["revision"], "revision", pattern=_FULL_SHA, max_len=64)
        r = store.decide_approval(request_id="decide:" + a["request_id"], run_id=a["run_id"], task_id=a["task_id"],
                                  request_sha256=a["request_sha256"], gate=a["gate"], scope_sha256=a["scope_sha256"],
                                  revision=a["revision"], decision=decision, decided_by_uid=caller_uid)
        return {"ok": True, "command": command, "run_id": a["run_id"], "task_id": a["task_id"],
                "approval_id": r["approval_id"], "state": r["state"], "decided_at": r["decided_at"]}
    except SchedError as e:
        return refuse(store, e, command=command, caller_uid=caller_uid, request_id=rid, run_id=run_id)
    except StoreError as e:
        return refuse(store, SchedError(e.code, e.message, e.detail), command=command, caller_uid=caller_uid,
                      request_id=rid, run_id=run_id)
    except ValueError as e:
        return refuse(store, SchedError("request_invalid", str(e), {}), command=command, caller_uid=caller_uid,
                      request_id=rid, run_id=run_id)
