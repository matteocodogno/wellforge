#!/usr/bin/env python3
"""forgesched run request and submit pipeline (WF-009 T4; specs/20261211-headless-runner plan §4, §6, §17 R6/R12).

Real store (`forgerun.Store` on a bare run repository), real git (the spec is read at `base` from a real
repository through a git blob reader), the real fake and Claude Code execution adapters. Covers: schema
refusals; native refused at critical risk with the profile never changed; a full run on the fake adapter;
the same plan on the Claude Code adapter's capabilities refused `plan_not_executable` with no row written;
the synthetic `gate:ci` task; `preauthorized` needing the approver role; approval bindings (stale,
conflict, mismatch); idempotency and `request_conflict`; `scope_change_refused`; every readiness refusal;
the configuration files' own checks. Every refusal is shown journaled and to leave every run row unchanged.
Run: .venv/bin/python wellforge-plugin/scripts/tests/forgesched-request.test.py
"""
import dataclasses
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import types

# Lives in scripts/tests (not shipped): it drives the execution adapters in adapters/runtime, which the
# shipped plugin never references (harness-runtime.test.py `fake_is_never_offered_to_users`).
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPTS = os.path.join(REPO_ROOT, "wellforge-plugin", "scripts")
HERE = os.path.join(SCRIPTS, "tests")
for p in (SCRIPTS, HERE, os.path.join(REPO_ROOT, "adapters", "runtime")):
    if p not in sys.path:
        sys.path.insert(0, p)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import FakeClock, Store, canonical  # noqa: E402
from forgesched import SchedError  # noqa: E402
from forgesched import config as CF  # noqa: E402
from forgesched import dispatch as D  # noqa: E402
from forgesched import policy  # noqa: E402
from forgesched import request as R  # noqa: E402
from forgesched import supervisor as SV  # noqa: E402
from wellforge_harness.claude_code import ClaudeCodeExecutionAdapter  # noqa: E402
from wellforge_harness.fake import FakeExecutionAdapter  # noqa: E402

C = T.Checker("forgesched-request")
ROOT = os.path.realpath(tempfile.mkdtemp(prefix="forgesched-req-"))
os.chmod(ROOT, 0o700)
ME, OP_ONLY, APPR_ONLY, STRANGER = os.geteuid(), 60001, 60002, 60099
def _sticky_ancestor(path):
    """Linux CI's temp root is under /tmp (mode 1777): the owner-only checks then need allow_sticky, as the
    forgeworker suites pass it. On macOS the per-user temp dir has no sticky ancestor and this is False."""
    import stat as _st
    d = path
    while True:
        if os.stat(d).st_mode & _st.S_ISVTX:
            return True
        parent = os.path.dirname(d)
        if parent == d:
            return False
        d = parent


STICKY = _sticky_ancestor(ROOT)
RUN_TABLES = ("runs", "tasks", "task_specs", "task_edges", "approvals", "budgets", "run_requests", "run_heads",
              "plans", "attempts")


def git(cwd, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    r = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, env=env)
    if r.returncode:
        raise RuntimeError("git %s: %s" % (args, r.stderr))
    return r.stdout.strip()


SPEC = """---
id: {id}
status: approved
rigor: production
risk: {risk}
{footprint}---

# Feature {id}

## Goal

Make the demo do one thing.

- AC-1: the demo does the thing
"""


def make_repo():
    repo = os.path.join(ROOT, "repo")
    os.makedirs(repo)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "T")
    for fid, risk, fp in (("0001-low", "low", "footprint:\n  - src/demo/**\n"),
                          ("0002-crit", "critical", "footprint:\n  - src/demo/**\n"),
                          ("0003-nofoot", "low", ""),
                          ("0004-weird", "spicy", "footprint:\n  - src/demo/**\n")):
        d = os.path.join(repo, "specs", fid)
        os.makedirs(d)
        with open(os.path.join(d, "spec.md"), "w") as f:
            f.write(SPEC.format(id=fid, risk=risk, footprint=fp))
    with open(os.path.join(repo, "specs", "0005-nofm.md"), "w") as f:
        f.write("x\n")
    os.makedirs(os.path.join(repo, "specs", "0005-nofm"))
    with open(os.path.join(repo, "specs", "0005-nofm", "spec.md"), "w") as f:
        f.write("no frontmatter here\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    return repo, git(repo, "rev-parse", "HEAD")


REPO, BASE = make_repo()
READER = R.git_blob_reader(os.path.join(REPO, ".git"))


def write_private(path, obj, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    os.write(fd, json.dumps(obj).encode())
    os.close(fd)
    os.chmod(path, mode)


def make_state(name="state", runner=None, operators=None):
    st = os.path.join(ROOT, name)
    os.makedirs(st, 0o700)
    os.chmod(st, 0o700)
    write_private(os.path.join(st, "runner.json"), runner or {
        "schema": CF.SCHEMA, "adapters": {"fake": {"import_dir": os.path.join(REPO_ROOT, "adapters", "runtime"), "module": "wellforge_harness.fake.exec_adapter", "class": "FakeExecutionAdapter", "settings": {"python": sys.executable}}},
        "node": {"concurrency": 2, "backends": ["host"]}, "verification": ["native-gate"]})
    write_private(os.path.join(st, "operators.json"), operators or {"operators": [
        {"uid": ME, "roles": ["operator", "approver"]}, {"uid": OP_ONLY, "roles": ["operator"]},
        {"uid": APPR_ONLY, "roles": ["approver"]}]})
    subprocess.run(["git", "init", "-q", "--bare", os.path.join(st, "repo.git")], check=True,
                   env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"))
    return st


STATE = make_state()
CFG = CF.load(STATE, allow_sticky=STICKY)
CLOCK = FakeClock("2026-12-11T10:00:00.000000Z")
STORE = Store.open(os.path.join(STATE, "repo.git"), clock=CLOCK)
FAKE = FakeExecutionAdapter(python=sys.executable)
ADAPTERS = {"fake": FAKE}
_n = [0]


def rid():
    _n[0] += 1
    return "req-%d" % _n[0]


def req(**over):
    r = {"schema": R.SCHEMA, "request_id": rid(), "repo": REPO, "base": BASE, "feature": "specs/0001-low",
         "objective": "make the demo do one thing", "acceptance": ["AC-1"], "profile": "full", "rigor": "production",
         "declared_risk": "low", "harness": {"adapter": "fake", "model": None, "effort": None},
         "scope": {"paths": ["src/demo/**"], "resources": []}, "envelope": {"backend": "host", "network_policy": "unrestricted"},
         "budgets": {"run_wall_s": 3600, "attempt_timeout_s": 1200}, "verification": {"required": ["native-gate"]},
         "preauthorized": []}
    r.update(over)
    return r


def raw():
    c = sqlite3.connect(STORE.location.path, isolation_level=None, timeout=10)
    return c


def rows():
    c = raw()
    try:
        return {t: c.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0] for t in RUN_TABLES}
    finally:
        c.close()


def refusals():
    c = raw()
    try:
        return [json.loads(d) for (d,) in c.execute("SELECT data FROM node_journal WHERE kind = 'refusal' ORDER BY rowid")]
    finally:
        c.close()


NODE_PROFILE = "trusted_development"


def submit(r, uid=ME, adapters=None, cfg=None, reader=READER, node_profile=NODE_PROFILE):
    return R.submit(STORE, cfg or CFG, r, uid, ADAPTERS if adapters is None else adapters, spec_reader=reader,
                    node_profile=node_profile)


def refused(desc, code, fn):
    """fn() returns a refusal with `code`, journaled, and no run row moved."""
    before, n = rows(), len(refusals())
    rep = fn()
    C.check("%s: refused %s" % (desc, code), (rep.get("ok"), rep.get("error")), (False, code))
    C.check("%s: journaled" % desc, (rep.get("journaled"), len(refusals()) - n), (True, 1))
    if len(refusals()) > n:
        C.check("%s: the journal entry carries the code" % desc, refusals()[-1]["code"], code)
    C.check("%s: no run row written" % desc, rows(), before)
    return rep


def view(run_id):
    return STORE.run_view(run_id)


def by_ref(v):
    return {t["ref"]: t for t in v["tasks"]}


# ══ 1. schema refusals ══════════════════════════════════════════════════════════════════════════
print("# 1. schema")
bad = [
    ("unknown top-level field", req(extra=1)),
    ("unknown nested field", req(harness={"adapter": "fake", "temperature": 1})),
    ("declared_risk high does not exist (R12)", req(declared_risk="high")),
    ("adapter codex is not supported", req(harness={"adapter": "codex"})),
    ("backend vm", req(envelope={"backend": "vm"})),
    ("network policy open", req(envelope={"backend": "host", "network_policy": "open"})),
    ("profile lite", req(profile="lite")),
    ("rigor spike", req(rigor="spike")),
    ("wrong schema", req(schema="wellforge-run-request/2")),
    ("max_attempts 4", req(budgets={"max_attempts": 4})),
    ("max_remediation 3", req(budgets={"max_remediation": 3})),
    ("attempt timeout above the run wall", req(budgets={"run_wall_s": 10, "attempt_timeout_s": 20})),
    ("negative cost ceiling", req(budgets={"cost_ceiling_usd": -1})),
    ("absolute scope path", req(scope={"paths": ["/etc/**"]})),
    ("dot-dot scope path", req(scope={"paths": ["src/../../x"]})),
    ("relative repo", req(repo="repo")),
    ("feature outside specs/", req(feature="docs/x")),
    ("bool as int", req(budgets={"run_wall_s": True})),
    ("duplicate preauthorized", req(preauthorized=["spec-approval", "spec-approval"])),
    ("acceptance not an AC id", req(acceptance=["make it nice"])),
    # M1: an empty tool list is refused, not silently replaced by a default that includes unrestricted Bash
    ("empty harness.tools", req(harness={"adapter": "fake", "tools": []})),
]
for desc, r in bad:
    refused(desc, "request_invalid", lambda r=r: submit(r))
e = None
try:
    R.parse_request(req(harness={"adapter": "fake", "tools": []}))
except SchedError as ex:
    e = ex
C.check("an empty tool list names the field", (e.code, e.detail.get("field")) if e else None, ("request_invalid", "harness.tools"))
C.check("omitted tools still take the default (read, search, edit: no Bash)",
        R.parse_request(req(harness={"adapter": "fake"}))["harness"]["tools"], list(R.DEFAULT_TOOLS))
C.check("a named list is kept as given",
        R.parse_request(req(harness={"adapter": "fake", "tools": ["Read", "Bash(git diff:*)"]}))["harness"]["tools"],
        ["Read", "Bash(git diff:*)"])
missing = req()
del missing["envelope"]
refused("missing envelope", "request_invalid", lambda: submit(missing))
refused("not an object", "request_invalid", lambda: submit(["x"]))
e = None
try:
    R.parse_request(req(declared_risk="high"))
except SchedError as ex:
    e = ex
C.check("the refusal names the field", (e.code, e.detail.get("field")), ("request_invalid", "declared_risk"))
C.check("the risk vocabulary is low/standard/critical (R12)", R.RISKS, ("low", "standard", "critical"))
norm = R.parse_request({k: v for k, v in req(request_id="n1", envelope={"backend": "host"}).items()
                        if k not in ("budgets", "verification", "preauthorized", "profile")})
C.check("defaults are filled in (profile full, budgets, no preauthorization)",
        (norm["profile"], norm["budgets"]["max_attempts"], norm["preauthorized"], norm["envelope"]["network_policy"]),
        ("full", 2, [], "none"))
C.check("identity fields in a body are dropped unread", "uid" in R.parse_request(dict(req(), uid=0, caller="root")),
        False)

# ══ 2. roles ════════════════════════════════════════════════════════════════════════════════════
print("# 2. roles")
refused("an unknown uid", "caller_unknown", lambda: submit(req(), uid=STRANGER))
refused("an approver-only uid cannot submit", "role_refused", lambda: submit(req(), uid=APPR_ONLY))
refused("preauthorized needs the approver role too (R12)", "role_refused",
        lambda: submit(req(preauthorized=["spec-approval"]), uid=OP_ONLY))
rep = submit(req(), uid=OP_ONLY)
C.check("an operator submits without preauthorization", rep.get("ok"), True)

# ══ 3. base and spec ═══════════════════════════════════════════════════════════════════════════
print("# 3. base and spec")
refused("an abbreviated base", "base_invalid", lambda: submit(req(base=BASE[:12])))
refused("an uppercase base", "base_invalid", lambda: submit(req(base=BASE.upper())))
refused("a base the repository does not have", "spec_unavailable", lambda: submit(req(base="f" * 40)))
refused("a feature with no spec at base", "spec_unavailable", lambda: submit(req(feature="specs/9999-none")))
refused("a spec without frontmatter", "spec_unreadable", lambda: submit(req(feature="specs/0005-nofm")))
refused("no spec reader", "spec_unavailable", lambda: submit(req(), reader=None))
# D-SHALLOW-1: a native request asks fetch_base for the base's WHOLE ancestry; the full profile keeps its one revision; a
# history_incomplete refusal is base_invalid with the reason and the actionable message, before any spec is read or run row written
_seen = []


def _fetch_double(repo, sha, **kw):
    from forgesched import delivery as DLX
    _seen.append(kw)
    raise DLX.DeliveryError("delivery_refused", "history_incomplete", DLX.SHALLOW_SOURCE)


for prof, want in (("native", {"history": "complete"}), ("full", {})):
    rep = refused("a %s request whose base history is incomplete" % prof, "base_invalid",
                  lambda prof=prof: R.submit(STORE, CFG, req(profile=prof), ME, ADAPTERS, spec_reader=READER,
                                             node_profile=NODE_PROFILE, fetch_base=_fetch_double))
    C.check("... %s asks fetch_base for %r" % (prof, want), _seen[-1] if _seen else None, want)
    C.check("... the reason is history_incomplete", (rep.get("detail") or {}).get("reason"), "history_incomplete")
    C.check("... the message says what to do", "--unshallow" in (rep.get("detail") or {}).get("message", ""), True)
# the spec is read at base, never from the working tree: change the working tree after the commit
with open(os.path.join(REPO, "specs", "0001-low", "spec.md"), "a") as f:
    f.write("\nrisk: critical\n")
with open(os.path.join(REPO, "specs", "0002-crit", "spec.md"), "w") as f:
    f.write(SPEC.format(id="0002-crit", risk="low", footprint="footprint:\n  - src/demo/**\n"))

# ══ 4. effective risk and the native profile ═══════════════════════════════════════════════════
print("# 4. profile")
rep = refused("native on a critical spec (effective = max(declared, spec))", "profile_not_permitted",
              lambda: submit(req(profile="native", feature="specs/0002-crit", preauthorized=[])))
C.check("... the reason names the critical risk", any("critical" in r for r in rep["detail"].get("reasons", [])), True)
C.check("... from the spec at base, not the edited working tree", rep["detail"].get("effective_risk"), "critical")
refused("native with a declared critical risk on a low spec", "profile_not_permitted",
        lambda: submit(req(profile="native", declared_risk="critical")))
refused("native with an unknown spec risk (treated as critical)", "profile_not_permitted",
        lambda: submit(req(profile="native", feature="specs/0004-weird")))
rep = refused("native with no footprint", "profile_not_permitted",
              lambda: submit(req(profile="native", feature="specs/0003-nofoot")))
C.check("... the reason names the footprint", any("footprint" in r for r in rep["detail"]["reasons"]), True)
r_crit = req(profile="native", feature="specs/0002-crit")
submit(r_crit)
C.check("a refused native request created no run under any profile (never downgraded to full)",
        R.find_run_by_request(STORE, r_crit["request_id"]), None)
rep = submit(req(feature="specs/0002-crit", declared_risk="standard"))
C.check("full on a critical spec is accepted, effective risk critical", (rep.get("ok"), rep.get("effective_risk"),
                                                                          rep.get("profile")), (True, "critical", "full"))
r_nat = req(profile="native")
rep = submit(r_nat)
C.check("native on a low spec with a footprint: accepted", (rep.get("ok"), rep.get("profile")), (True, "native"))
v = view(rep["run_id"])
t = by_ref(v)
C.check("native tasks: the native plan's step ids in order", [x["ref"] for x in v["tasks"]],
        ["prepare", "spec-approval", "execute", "review", "verify", "close"])
C.check("native task kinds and procedures", [(x["spec"]["kind"], x["spec"]["procedure"]) for x in v["tasks"]],
        [("gate", "prepare"), ("approval", None), ("harness", "native-execute"), ("harness", "native-review"),
         ("gate", "verify"), ("close", None)])
C.check("native edges: each step starts after its predecessor",
        [(x["ref"], [(by_id["ref"], e["kind"]) for e in x["edges"] for by_id in v["tasks"]
                     if by_id["task_id"] == e["prereq_task_id"]]) for x in v["tasks"]],
        [("prepare", []), ("spec-approval", [("prepare", "start")]), ("execute", [("spec-approval", "start")]),
         ("review", [("execute", "start")]), ("verify", [("review", "start")]), ("close", [("verify", "start")])])
C.check("the run is bound to the native plan", v["plan_sha256"],
        json.load(open(os.path.join(R.COMPILED_DIR, "native", "production.plan.json")))["plan_sha256"])
C.check("the stored request keeps profile native", v["request"]["profile"], "native")
C.check("spec-approval (not preauthorized) has no approval row at submit: it opens when the gate is reachable",
        (t["spec-approval"]["spec"]["kind"], t["spec-approval"]["approvals"]), ("approval", []))
NATIVE_RUN, NATIVE_REQ = rep["run_id"], r_nat

# ══ 5. full on the fake adapter, the synthetic ci gate ═════════════════════════════════════════
print("# 5. full")
CLOCK.set("2026-12-11T11:00:00.000000Z")
r_full = req(budgets={"run_wall_s": 7200, "attempt_timeout_s": 600, "max_attempts": 3, "cost_ceiling_usd": 1.5},
             preauthorized=["plan-approval"])
before = rows()
rep = submit(r_full)
C.check("full on the fake adapter: accepted", rep.get("ok"), True)
plan = json.load(open(os.path.join(R.COMPILED_DIR, "production.plan.json")))
v = view(rep["run_id"])
t = by_ref(v)
C.check("one task per plan step, plus gate:ci", [x["ref"] for x in v["tasks"]],
        [s["id"] for s in plan["steps"]] + ["gate:ci"])
C.check("stage steps are harness tasks with their procedure command",
        [(x["ref"], x["spec"]["kind"], x["spec"]["procedure"]) for x in v["tasks"] if x["ref"] in ("specify", "implement", "evaluate")],
        [("specify", "harness", "spec"), ("implement", "harness", "implement"), ("evaluate", "harness", "eval")])
C.check("human gates are approval tasks", [x["ref"] for x in v["tasks"] if x["spec"]["kind"] == "approval"],
        ["spec-approval", "plan-approval"])
C.check("the close step is the close task", (t["close"]["spec"]["kind"], t["close"]["spec"]["procedure"]), ("close", "done"))
ids = {x["task_id"]: x["ref"] for x in v["tasks"]}
edges = sorted((x["ref"], ids[e["prereq_task_id"]], e["kind"]) for x in v["tasks"] for e in x["edges"])
want = sorted([(s["id"], a, "start") for s in plan["steps"] for a in s["after"]]
              + [("gate:ci", a, "start") for a in next(s for s in plan["steps"] if s["id"] == "close")["after"]]
              + [("close", "gate:ci", "completion")])
C.check("edges: every `after` is a start edge; gate:ci starts with close and completes into it", edges, want)
C.check("gate:ci is a gate task with procedure ci (R6)",
        (t["gate:ci"]["spec"]["kind"], t["gate:ci"]["spec"]["procedure"], t["gate:ci"]["ref_kind"]), ("gate", "ci", "task"))
C.check("non-step producers become exactly one synthetic gate each", sorted({g["produced_by"] for g in plan["gates"]
                                                                              if g["produced_by"] not in t}), ["ci"])
C.check("footprint = the request scope", t["implement"]["spec"]["footprint"], {"paths": ["src/demo/**"], "resources": []})
C.check("max_attempts from the budget for harness and gate tasks; 1 for approval and close",
        (t["implement"]["spec"]["max_attempts"], t["gate:ci"]["spec"]["max_attempts"],
         t["spec-approval"]["spec"]["max_attempts"], t["close"]["spec"]["max_attempts"]), (3, 3, 1, 1))
C.check("budget: deadline = now + run_wall_s, cap_kind soft from the adapter",
        (v["budget"]["run_deadline_utc"], v["budget"]["attempt_timeout_s"], v["budget"]["cost_ceiling_usd"],
         v["budget"]["cap_kind"], rep["cap_kind"]),
        ("2026-12-11T13:00:00.000000Z", 600, 1.5, "soft", "soft"))
C.check("head = base", (v["head"]["head_sha"], rep["head"]), (BASE, BASE))
norm = R.parse_request(r_full)
C.check("run_request: fingerprint = canonical.fingerprint(request), caller and base recorded",
        (v["request"]["request_sha256"], v["request"]["caller_uid"], v["request"]["base_sha"], v["request"]["effective_risk"]),
        (canonical.fingerprint(norm), ME, BASE, "low"))
C.check("approvals at submit: only plan-approval, granted to the submitter (preauthorized); spec-approval waits",
        [(x["ref"], x["approvals"][0]["state"], x["approvals"][0]["decided_by_uid"]) for x in v["tasks"] if x["approvals"]],
        [("plan-approval", "granted", ME)])
C.check("the preauthorization is bound to (request digest, gate, scope digest), recorded at the base",
        [(a["request_sha256"], a["gate"], a["scope_sha256"], a["revision"]) for x in v["tasks"] for a in x["approvals"]],
        [(canonical.fingerprint(norm), "plan-approval", R.scope_digest(norm), BASE)])
after = rows()
C.check("rows written: 1 run, 15 tasks and specs, the edges, a budget, a head, 1 approval (the preauthorized one)",
        {k: after[k] - before[k] for k in ("runs", "tasks", "task_specs", "task_edges", "budgets", "run_heads", "approvals",
                                           "run_requests", "attempts")},
        {"runs": 1, "tasks": 15, "task_specs": 15, "task_edges": len(want), "budgets": 1, "run_heads": 1, "approvals": 1,
         "run_requests": 1, "attempts": 0})
FULL_RUN, FULL_REQ = rep["run_id"], r_full
rep = submit(req(rigor="mvp"))
C.check("full mvp on the fake adapter: accepted with gate:ci", (rep.get("ok"), "gate:ci" in rep.get("tasks", {})), (True, True))

# ══ 6. full on the Claude Code adapter's capabilities: plan_not_executable, before any row ════════
print("# 6. plan_not_executable")
CONF = os.path.join(ROOT, "harness", "claude-code")
os.makedirs(CONF, 0o700)
CLAUDE = ClaudeCodeExecutionAdapter(claude=sys.executable, plugin_dir=os.path.join(REPO_ROOT, "wellforge-plugin"),
                                    config_dir=CONF)
rep = refused("full on claude-code", "plan_not_executable",
              lambda: submit(req(harness={"adapter": "claude-code"}), adapters={"claude-code": CLAUDE}))
missing = rep["detail"]["missing"]
C.check("... every stage step is listed", sorted({m["step"] for m in missing if "step" in m}),
        sorted(s["id"] for s in plan["steps"] if s["type"] == "stage"))
C.check("... and the unresolved gate producer ci", [m for m in missing if "gate_producer" in m],
        [{"gate_producer": "ci", "task": "gate:ci", "reason": "adapter procedure unavailable"}])
refused("full mvp on claude-code", "plan_not_executable",
        lambda: submit(req(harness={"adapter": "claude-code"}, rigor="mvp"), adapters={"claude-code": CLAUDE}))
caps = FAKE.capabilities()
no_ci = {"procedures": {k: v for k, v in caps["procedures"].items() if k != "ci"}}
e = None
try:
    D.build_tasks(plan, "full", R.parse_request(req()), no_ci)
except SchedError as ex:
    e = ex
C.check("an adapter without ci: only the synthetic gate is missing (no silent skip)",
        (e.code, e.detail["missing"]), ("plan_not_executable", [{"gate_producer": "ci", "task": "gate:ci",
                                                                  "reason": "adapter procedure unavailable"}]))
declared = {"procedures": dict(caps["procedures"], implement="declared")}
try:
    D.build_tasks(plan, "full", R.parse_request(req()), declared)
    e = None
except SchedError as ex:
    e = ex
C.check("a procedure only `declared` is not executable", [m.get("step") for m in e.detail["missing"]],
        ["implement", "security-review", "verify", "record"])
nat_plan = json.load(open(os.path.join(R.COMPILED_DIR, "native", "production.plan.json")))
b = D.build_tasks(nat_plan, "native", R.parse_request(req(profile="native")), CLAUDE.capabilities())
C.check("native on claude-code's capabilities is executable", [r for r, _ in b.tasks],
        ["prepare", "spec-approval", "execute", "review", "verify", "close"])
odd = dict(nat_plan, steps=nat_plan["steps"] + [{"id": "lint", "type": "stage", "after": ["verify"]}])
try:
    D.build_tasks(odd, "native", R.parse_request(req(profile="native")), CLAUDE.capabilities())
    e = None
except SchedError as ex:
    e = ex
C.check("a native step the runner does not know is not executable", e and e.detail["missing"],
        [{"step": "lint", "reason": "native step unknown to the runner"}])

# ══ 7. readiness refusals (before any row) ═════════════════════════════════════════════════════
print("# 7. readiness")
rep = refused("no adapter configured", "harness_unavailable", lambda: submit(req(), adapters={}))
refused("backend container not on this node", "harness_unavailable",
        lambda: submit(req(envelope={"backend": "container"})))
rep = refused("fake harness interpreter missing", "harness_unavailable",
              lambda: submit(req(), adapters={"fake": FakeExecutionAdapter(python="/nonexistent/python3")}))
C.check("... with the operator's action", "/nonexistent/python3" in rep["detail"].get("action", ""), True)
gone = ClaudeCodeExecutionAdapter(claude="/nonexistent/claude", plugin_dir=os.path.join(REPO_ROOT, "wellforge-plugin"),
                                  config_dir=CONF)
refused("claude binary missing", "harness_unavailable",
        lambda: submit(req(profile="native", harness={"adapter": "claude-code"}), adapters={"claude-code": gone}))
# platform="linux" and an answering controls probe: these check the credential refusals themselves on every host (the
# D-AUTH-1 platform refusal and the D-SETTINGS-1 controls refusal are covered in claude-code-adapter.test.py)
CC_OK = dict(platform="linux", controls_probe=lambda claude, t: types.SimpleNamespace(state="ok", missing=()))
noconf = ClaudeCodeExecutionAdapter(claude=sys.executable, plugin_dir=os.path.join(REPO_ROOT, "wellforge-plugin"),
                                    config_dir=os.path.join(ROOT, "harness", "absent"), **CC_OK)
rep = refused("claude config dir not provisioned", "credential_unavailable",
              lambda: submit(req(profile="native", harness={"adapter": "claude-code"}), adapters={"claude-code": noconf}))
C.check("... the action names the official login", "auth login" in rep["detail"].get("action", ""), True)
apikey = ClaudeCodeExecutionAdapter(claude=sys.executable, plugin_dir=os.path.join(REPO_ROOT, "wellforge-plugin"),
                                    config_dir=CONF, credential_mode="api-key", **CC_OK)
refused("api-key mode without the grant", "credential_unavailable",
        lambda: submit(req(profile="native", harness={"adapter": "claude-code"}), adapters={"claude-code": apikey}))
rep = refused("a required verification capability this node lacks", "verification_unavailable",
              lambda: submit(req(verification={"required": ["native-gate", "mutation-gate"]})))
C.check("... naming it", rep["detail"]["missing"], ["mutation-gate"])


class Broken:
    name = "fake"

    def capabilities(self):
        raise RuntimeError("boom")


refused("an adapter whose capabilities fail", "harness_unavailable", lambda: submit(req(), adapters={"fake": Broken()}))
refused("preauthorizing a gate the plan does not have", "request_invalid",
        lambda: submit(req(preauthorized=["merge-approval"])))

# ══ 7b. AC-5.1: the execution envelope is checked against WF-008A's matrix at submit ═════════════════════════════
print("# 7b. execution envelope (AC-5.1)")
from forgeworker import policy as WP  # noqa: E402


class SpyAdapter:
    """Counts every call that would resolve a credential or launch: a refused envelope must make none of them."""

    def __init__(self, inner):
        self.inner, self.calls = inner, []

    def capabilities(self):
        return self.inner.capabilities()

    def readiness(self, ctx=None):
        self.calls.append("readiness")
        return self.inner.readiness(ctx)

    def __getattr__(self, name):          # launch, decode, ... : recorded, then delegated
        self.calls.append(name)
        return getattr(self.inner, name)


STATE_C = make_state("state-container", runner={
    "schema": CF.SCHEMA, "adapters": {"fake": {"import_dir": os.path.join(REPO_ROOT, "adapters", "runtime"), "module": "wellforge_harness.fake.exec_adapter", "class": "FakeExecutionAdapter", "settings": {"python": sys.executable}}},
    "node": {"concurrency": 2, "backends": ["host", "container"]}, "verification": ["native-gate"]})
CFG_C = CF.load(STATE_C, allow_sticky=STICKY)
TD, AUTO = "trusted_development", "autonomous_isolated"
NPU, CAP = "network_policy_unsupported", "capability_unavailable"
# the expected outcome per (node profile, backend, policy), written out here as the acceptance table of AC-5.1; it must
# agree with what WF-008A's own matrix says (checked below), so the two cannot drift apart silently
EXPECT = {
    (TD, "host", "unrestricted"): None, (TD, "host", "none"): NPU, (TD, "host", "run-local"): NPU,
    (TD, "container", "none"): None, (TD, "container", "run-local"): None, (TD, "container", "unrestricted"): None,
    (AUTO, "host", "unrestricted"): CAP, (AUTO, "host", "none"): NPU, (AUTO, "host", "run-local"): NPU,
    (AUTO, "container", "none"): None, (AUTO, "container", "run-local"): None, (AUTO, "container", "unrestricted"): CAP,
    # WF-008C: controlled-egress is a container policy (the host backend never enforces it)
    (TD, "host", "controlled-egress"): NPU, (TD, "container", "controlled-egress"): None,
    (AUTO, "host", "controlled-egress"): NPU, (AUTO, "container", "controlled-egress"): None,
}
C.check("the AC-5.1 table covers every node profile x backend x request network policy",
        sorted(EXPECT), sorted((p, b, n) for p in WP.PROFILES for b in R.BACKENDS for n in R.NETWORK_POLICIES))
for (prof, backend, pol), want in sorted(EXPECT.items()):
    for kinds, label in ((["approval", "gate", "harness", "close"], "native/full kinds"), (["harness"], "harness only"),
                         (["gate"], "gate only")):
        try:
            R.check_envelope(prof, {"backend": backend, "network_policy": pol}, kinds)
            got = None
        except SchedError as e:
            got = e.detail.get("refusal_code")
            C.check("check_envelope %s %s+%s (%s): code harness_unavailable, reason envelope_unsupported"
                    % (prof, backend, pol, label), (e.code, e.detail.get("reason")), ("harness_unavailable",
                                                                                     "envelope_unsupported"))
            C.check("check_envelope %s %s+%s (%s): the detail names the stage, the kind and what was requested"
                    % (prof, backend, pol, label), (e.detail["stage"], e.detail["task_kind"] in kinds,
                                                    e.detail["requested"] in WP.POLICIES), ("submit", True, True))
        # the gate-only run asks for `none` on container whatever the envelope, so its expectation is the gate's cell
        exp = want
        if kinds == ["gate"]:
            asked = SV.attempt_network("gate", backend, pol)["requested"]
            c = WP.cell(prof, backend, asked)
            exp = None if c.status != WP.UNAVAILABLE else c.code
        elif kinds == ["harness"]:
            c = WP.cell(prof, backend, pol)
            exp = None if c.status != WP.UNAVAILABLE else c.code
        C.check("check_envelope %s %s+%s (%s)" % (prof, backend, pol, label), got, exp)
    C.check("the table agrees with WF-008A's matrix for the workload: %s %s+%s" % (prof, backend, pol),
            want is None or WP.cell(prof, backend, pol).status == WP.UNAVAILABLE or
            WP.cell(prof, backend, SV.attempt_network("gate", backend, pol)["requested"]).status == WP.UNAVAILABLE, True)
C.check("approval/close tasks alone are never refused (they launch no attempt)",
        R.check_envelope(TD, {"backend": "host", "network_policy": "none"}, ["approval", "close"]), None)
for bad_prof in ("", "root", None):
    try:
        R.check_envelope(bad_prof, {"backend": "host", "network_policy": "unrestricted"}, ["harness"])
        got = None
    except SchedError as e:
        got = e.detail.get("refusal_code")
    C.check("an unknown node profile %r fails closed" % (bad_prof,), got, CAP)

# end to end through submit: rejected before any row, readiness (credential resolution) or launch, native and full
for profile in ("native", "full"):
    for backend, pol, prof, code in (("host", "none", TD, NPU), ("host", None, TD, NPU), ("host", "run-local", TD, NPU),
                                     ("container", "unrestricted", AUTO, CAP), ("host", "unrestricted", AUTO, CAP)):
        spy = SpyAdapter(FAKE)
        env = {"backend": backend} if pol is None else {"backend": backend, "network_policy": pol}
        label = "%s %s+%s on a %s node" % (profile, backend, pol or "(default none)", prof)
        if profile == "native" and backend == "container":
            continue    # refused earlier, verification_unavailable / native_history_unavailable (D-NATCONT-1, forgesched-policy)
        r = req(profile=profile, envelope=env)
        rep = refused(label, "harness_unavailable", lambda r=r, spy=spy, prof=prof: submit(
            r, cfg=CFG_C, adapters={"fake": spy}, node_profile=prof))
        C.check("%s: reason envelope_unsupported, WF-008A's code %s" % (label, code),
                (rep["detail"].get("reason"), rep["detail"].get("refusal_code")), ("envelope_unsupported", code))
        C.check("%s: no readiness probe, credential lookup or launch" % label, spy.calls, [])
        C.check("%s: structured detail" % label, (rep["detail"].get("stage"), rep["detail"].get("backend"),
                                                  rep["detail"].get("network_policy"), rep["detail"].get("node_profile")),
                ("submit", backend, pol or "none", prof))
        C.check("%s: no run exists for the request id" % label, R.find_run_by_request(STORE, r["request_id"]), None)
    # valid combinations stay accepted, including container + run-local on a trusted-development node (the native profile
    # only on the host backend: native + container is refused at submit, D-NATCONT-1, covered in forgesched-policy)
    for backend, pol in (("host", "unrestricted"), ("container", "none"), ("container", "run-local"),
                         ("container", "unrestricted")):
        if profile == "native" and backend == "container":
            continue
        r = req(profile=profile, envelope={"backend": backend, "network_policy": pol})
        rep = submit(r, cfg=CFG_C, node_profile=TD)
        C.check("%s %s+%s on a trusted-development node: accepted" % (profile, backend, pol), rep.get("ok"), True)
        C.check("... and the stored envelope is the one requested",
                view(rep["run_id"])["request"]["request"]["envelope"]["network_policy"] if rep.get("ok") else None, pol)
for backend, pol in (("container", "none"), ("container", "run-local")):
    rep = submit(req(envelope={"backend": backend, "network_policy": pol}), cfg=CFG_C, node_profile=AUTO)
    C.check("full %s+%s on an autonomous-isolated node: accepted" % (backend, pol), rep.get("ok"), True)

# ── WF-008C T9: controlled-egress in the envelope (parse), and the node's injected capability gate (submit) ──
EGP = "anthropic-api"
E_ID, W_ID = "sha256:" + "e" * 64, "sha256:" + "a" * 64


def egress_env(**over):
    return dict({"backend": "container", "network_policy": "controlled-egress", "egress_profile": EGP}, **over)


def parse_err(r):
    try:
        R.parse_request(r)
        return None
    except SchedError as e:
        return (e.code, e.detail.get("field"))


C.check("controlled-egress + container + a profile parses; the profile is kept in the envelope",
        R.parse_request(req(envelope=egress_env()))["envelope"], egress_env(effect_scope="workspace"))
for label, env, want in (
        ("no profile", {"backend": "container", "network_policy": "controlled-egress"}, ("request_invalid", "envelope.egress_profile")),
        ("the host backend", egress_env(backend="host"), ("request_invalid", "envelope.backend")),
        ("a profile with another policy", {"backend": "container", "network_policy": "none", "egress_profile": EGP},
         ("request_invalid", "envelope.egress_profile")),
        ("a destination list instead of a profile name", egress_env(egress_profile=["api.anthropic.com"]),
         ("request_invalid", "envelope.egress_profile")),
        ("a host name instead of a profile name", egress_env(egress_profile="api.anthropic.com"), ("request_invalid", "envelope.egress_profile")),
        ("an upper-case profile", egress_env(egress_profile="Anthropic"), ("request_invalid", "envelope.egress_profile")),
        ("a profile with a trailing newline", egress_env(egress_profile=EGP + "\n"), ("request_invalid", "envelope.egress_profile")),
        ("the allowlist placeholder (never reinterpreted)", {"backend": "container", "network_policy": "allowlist"},
         ("request_invalid", "envelope.network_policy"))):
    C.check("controlled-egress parse refuses %s" % label, parse_err(req(envelope=env)), want)
C.check("the approval scope digest covers the egress profile",
        R.scope_digest(R.parse_request(req(envelope=egress_env()))) != R.scope_digest(R.parse_request(req(envelope=egress_env(egress_profile="other")))),
        True)
C.check("the request digest covers the egress profile",
        R.request_digest(R.parse_request(req(request_id="same", envelope=egress_env()))) !=
        R.request_digest(R.parse_request(req(request_id="same", envelope=egress_env(egress_profile="other")))), True)
C.check("a gate attempt of a controlled-egress run stays on network none (container)",
        SV.attempt_network("gate", "container", "controlled-egress")["requested"], "none")
C.check("a workload attempt keeps controlled-egress", SV.attempt_network("harness", "container", "controlled-egress")["requested"],
        "controlled-egress")


def cap(**over):
    return dict({"available": True, "reason": None, "profiles": [EGP], "enforcement_image_id": E_ID}, **over)


def cfg_egress(probe, egress_image=E_ID):
    c = {"runtime_id": "rt-1", "image": {"image_id": W_ID}}
    if egress_image:
        c["egress_image"] = {"image_id": egress_image}
    return dataclasses.replace(CFG_C, egress=probe, container=c)


def boom():
    raise OSError("probe failed")


for label, cfg, reason in (("nothing injected", dataclasses.replace(CFG_C, egress=None), "egress_unavailable"),
                           ("a probe that fails", cfg_egress(boom), "egress_unavailable"),
                           ("a probe that answers garbage", cfg_egress(lambda: "yes"), "egress_unavailable"),
                           ("the capability unavailable", cfg_egress(lambda: cap(available=False, reason="relay_image_missing")),
                            "egress_unavailable"),
                           ("available as a truthy non-True", cfg_egress(lambda: cap(available=1)), "egress_unavailable"),
                           ("a profile not in the catalogue", cfg_egress(lambda: cap(profiles=["other"])), "egress_profile_unknown"),
                           ("another enforcement image", cfg_egress(lambda: cap(enforcement_image_id="sha256:" + "f" * 64)),
                            "egress_image_mismatch"),
                           ("no enforcement image configured", cfg_egress(lambda: cap(), egress_image=None), "egress_image_mismatch")):
    for prof in (TD, AUTO):
        spy = SpyAdapter(FAKE)
        r = req(envelope=egress_env())
        rep = refused("controlled-egress, %s (%s)" % (label, prof), "harness_unavailable",
                      lambda r=r, cfg=cfg, spy=spy, prof=prof: submit(r, cfg=cfg, adapters={"fake": spy}, node_profile=prof))
        C.check("controlled-egress, %s (%s): reason %s, no run" % (label, prof, reason),
                (rep["detail"].get("reason"), R.find_run_by_request(STORE, r["request_id"])), (reason, None))
C.check("an unavailable capability names the node's reason",
        refused("unavailable reason", "harness_unavailable", lambda: submit(
            req(envelope=egress_env()), cfg=cfg_egress(lambda: cap(available=False, reason="relay_image_missing")),
            node_profile=AUTO))["detail"]["capability_reason"], "relay_image_missing")
for prof in (TD, AUTO):
    rep = submit(req(envelope=egress_env()), cfg=cfg_egress(lambda: cap()), node_profile=prof)
    C.check("controlled-egress with the capability, profile and enforcement image (%s): accepted" % prof, rep.get("ok"), True)
    C.check("... the stored envelope names the profile", view(rep["run_id"])["request"]["request"]["envelope"].get("egress_profile")
            if rep.get("ok") else None, EGP)
# T9b: the container API-key mode is selectable only on an autonomous node (scheduler session), container + controlled-egress
for label, env, session in (("a runner session", egress_env(), "runner"), ("network none", {"backend": "container", "network_policy": "none"},
                                                                          "scheduler"),
                            ("the host backend", {"backend": "host", "network_policy": "unrestricted"}, "scheduler")):
    spy = SpyAdapter(FAKE)
    spy.credential_mode = "api-key-container"
    cfg = dataclasses.replace(cfg_egress(lambda: cap()), session=session)
    rep = refused("api-key-container, %s" % label, "harness_unavailable",
                  lambda env=env, cfg=cfg, spy=spy: submit(req(envelope=env), cfg=cfg, adapters={"fake": spy}, node_profile=AUTO))
    C.check("api-key-container, %s: reason api_key_container_not_isolated, no readiness probe" % label,
            (rep["detail"].get("reason"), spy.calls), ("api_key_container_not_isolated", []))
spy = SpyAdapter(FAKE)
spy.credential_mode = "api-key-container"
rep = submit(req(envelope=egress_env()), cfg=dataclasses.replace(cfg_egress(lambda: cap()), session="scheduler"),
             adapters={"fake": spy}, node_profile=AUTO)
C.check("api-key-container on an autonomous node, container + controlled-egress: accepted", rep.get("ok"), True)
rep = submit(req(profile="native", envelope=egress_env()), cfg=cfg_egress(lambda: cap()), node_profile=AUTO)
C.check("native + controlled-egress is refused while the trusted history verifier is unusable (D-NATCONT-1 / I13): "
        "the pin is published but this node's container config names no verifier image",
        (rep.get("error"), rep["detail"].get("reason"), rep["detail"].get("verifier")),
        ("verification_unavailable", "native_history_unavailable", "history_verifier_not_configured"))

# with no injected profile, submit reads the node record; a node that cannot be read is refused, never assumed
refused("no readable node record", "node_unavailable", lambda: submit(req(), node_profile=None))

# ══ 8. idempotency ═════════════════════════════════════════════════════════════════════════════
print("# 8. idempotency")
before = rows()
again = submit(dict(FULL_REQ))
C.check("a replayed request_id with an identical digest returns the original reply",
        again, R.submit_reply(STORE, FULL_RUN))
C.check("... and writes nothing", rows(), before)
CLOCK.advance(5000)
C.check("... even later (the deadline is the stored one)", submit(dict(FULL_REQ))["run_deadline_utc"],
        "2026-12-11T13:00:00.000000Z")
reordered = json.loads(json.dumps(FULL_REQ))
reordered["harness"] = dict(reversed(list(reordered["harness"].items())))
C.check("key order does not change the digest", submit(reordered).get("run_id"), FULL_RUN)
refused("the same request_id with another objective", "request_conflict",
        lambda: submit(dict(FULL_REQ, objective="something else")))
refused("the same request_id with another scope", "request_conflict",
        lambda: submit(dict(FULL_REQ, scope={"paths": ["**"], "resources": []})))
# a crash part-way through the writes: the replay finishes the same run, nothing duplicated
r_crash = req()
real = STORE.cas_run_head
calls = [0]


def flaky(**kw):
    calls[0] += 1
    if calls[0] == 1:
        from forgerun import StoreError
        raise StoreError("busy", "injected: the store was busy", {})
    return real(**kw)


STORE.cas_run_head = flaky
rep1 = submit(r_crash)
C.check("an interrupted submit is refused with the store's code", (rep1.get("ok"), rep1.get("error")), (False, "busy"))
mid = R.find_run_by_request(STORE, r_crash["request_id"])
C.check("... its run exists without a head", (mid is not None, view(mid["run_id"])["head"]), (True, None))
n_tasks = rows()["tasks"]
rep2 = submit(r_crash)
STORE.cas_run_head = real
C.check("the replay completes the same run", (rep2.get("ok"), rep2.get("run_id"), rep2.get("head")),
        (True, mid["run_id"], BASE))
C.check("... without a second task or run", (rows()["tasks"], len([1 for r in R._query(
    STORE, "SELECT run_id FROM run_requests WHERE json_extract(request_json,'$.request_id') = ?",
    (r_crash["request_id"],))])), (n_tasks, 1))

# ══ 9. approval bindings ═══════════════════════════════════════════════════════════════════════
print("# 9. approvals")


def finish(run_id, ref):
    """Drive one task to succeeded through the store (what a dispatched attempt would end in), after its own start
    prerequisites."""
    v = view(run_id)
    by_id = {x["task_id"]: x for x in v["tasks"]}
    t = next(x for x in v["tasks"] if x["ref"] == ref)
    if t["state"] == "succeeded":
        return
    for e in t["edges"]:
        if e["kind"] == "start":
            finish(run_id, by_id[e["prereq_task_id"]]["ref"])
    c = STORE.claim(request_id=rid(), task_id=t["task_id"], holder="t", duration_s=600)
    STORE.bind_execution(request_id=rid(), task_id=t["task_id"], holder="t", token=c["token"],
                         execution_id="x-" + c["attempt_id"])
    STORE.complete(request_id=rid(), task_id=t["task_id"], holder="t", token=c["token"], outcome="succeeded")


def reach(run_id, ref="spec-approval"):
    """The gate becomes reachable (every start prerequisite succeeded): the scheduler's opener runs."""
    v = view(run_id)
    t = next(x for x in v["tasks"] if x["ref"] == ref)
    by_id = {x["task_id"]: x for x in v["tasks"]}
    for e in t["edges"]:
        if e["kind"] == "start":
            finish(run_id, by_id[e["prereq_task_id"]]["ref"])
    return R.open_reachable_approvals(STORE, view(run_id))


def latest(run_id, ref):
    """The task's latest approval and its binding, as `status` shows it."""
    t = next(x for x in view(run_id)["tasks"] if x["ref"] == ref)
    return dict(t["approvals"][-1], task_id=t["task_id"]) if t["approvals"] else None


def binding(run_id, ref="spec-approval", **over):
    if latest(run_id, ref) is None:
        reach(run_id, ref)
    a = latest(run_id, ref)
    b = {"run_id": run_id, "task_id": a["task_id"], "request_sha256": a["request_sha256"], "gate": a["gate"],
         "scope_sha256": a["scope_sha256"], "revision": a["revision"], "request_id": rid()}
    b.update(over)
    return b


def decide(b, uid=ME, decision="granted"):
    return R.decide(STORE, CFG, b, uid, decision)


reach(NATIVE_RUN)          # prepare done: the pending approval opens (outside the no-write checks below)
refused("an operator-only uid cannot approve", "role_refused", lambda: decide(binding(NATIVE_RUN), uid=OP_ONLY))
refused("an unknown uid cannot approve", "caller_unknown", lambda: decide(binding(NATIVE_RUN), uid=STRANGER))
refused("a wrong scope digest", "approval_mismatch", lambda: decide(binding(NATIVE_RUN, scope_sha256="0" * 64)))
refused("a wrong request digest", "approval_mismatch", lambda: decide(binding(NATIVE_RUN, request_sha256="1" * 64)))
refused("a wrong gate", "approval_mismatch", lambda: decide(binding(NATIVE_RUN, gate="plan-approval")))
refused("a revision that is not the run head", "approval_stale", lambda: decide(binding(NATIVE_RUN, revision="e" * 40)))
refused("a missing binding field", "request_invalid",
        lambda: decide({k: v for k, v in binding(NATIVE_RUN).items() if k != "scope_sha256"}))
refused("a binding that carries a scope change", "scope_change_refused",
        lambda: decide(dict(binding(NATIVE_RUN), scope={"paths": ["**"]})))
b_ok = binding(NATIVE_RUN)
ok = decide(b_ok, uid=APPR_ONLY)
C.check("the exact binding by an approver: granted", (ok.get("ok"), ok.get("state")), (True, "granted"))
C.check("the same request again: the original result", decide(dict(b_ok), uid=APPR_ONLY), ok)
refused("the same request_id with another decision", "request_conflict",
        lambda: decide(dict(b_ok), uid=APPR_ONLY, decision="rejected"))
refused("a second decision under a new request id", "approval_conflict",
        lambda: decide(binding(NATIVE_RUN, revision=BASE), decision="rejected"))
# stale: the run head moves after the approval was asked
r_stale = req(profile="native")
st_run = submit(r_stale)["run_id"]
b_stale = binding(st_run)
STORE.cas_run_head(request_id=rid(), run_id=st_run, expected_sha=BASE, new_sha="d" * 40)
refused("an approval asked at an older head", "approval_stale", lambda: decide(b_stale))
C.check("... the approval is recorded stale", view(st_run)["tasks"][1]["approvals"][0]["state"], "stale")
refused("... and a decision naming the new head is still stale", "approval_stale",
        lambda: decide(dict(b_stale, revision="d" * 40, request_id=rid())))

# the gate becomes reachable only after prepare: an approval opened then binds the head of that moment, so a prepare
# that moved the head (the real native prepare writes `base:` into the spec) leaves an answerable approval
r_mv = req(profile="native")
mv_rep = submit(r_mv)
mv_run = mv_rep["run_id"]
C.check("before prepare: the gate is not reachable, nothing is opened, the approval task is not eligible",
        (R.open_reachable_approvals(STORE, view(mv_run)), view(mv_run)["tasks"][1]["approvals"],
         policy.eligible(view(mv_run)["tasks"][1], view(mv_run), CLOCK.now())), ([], [], (False, "start_prerequisite")))
finish(mv_run, "prepare")
MOVED = "c" * 40
STORE.cas_run_head(request_id=rid(), run_id=mv_run, expected_sha=BASE, new_sha=MOVED)   # prepare moved the head
opened = R.open_reachable_approvals(STORE, view(mv_run))
again = R.open_reachable_approvals(STORE, view(mv_run))
ap_mv = view(mv_run)["tasks"][1]["approvals"]
C.check("prepare done (head moved): exactly one pending approval opens, bound to the moved head; a second pass opens none",
        (len(opened), again, [(a["state"], a["revision"]) for a in ap_mv]), (1, [], [("pending", MOVED)]))
C.check("a replayed submit after the approval opened carries the original approvals (none opened later)",
        submit(r_mv)["approvals"], mv_rep["approvals"])
refused("approving at the old revision (the base) is stale", "approval_stale",
        lambda: decide(binding(mv_run, revision=BASE)))
ok_mv = decide(binding(mv_run))
C.check("approving at the revision the gate became reachable at: granted, and the task is then eligible",
        (ok_mv.get("ok"), ok_mv.get("state"), policy.eligible(view(mv_run)["tasks"][1], view(mv_run), CLOCK.now())[0]),
        (True, "granted", True))
r_pre = req(profile="native", preauthorized=["spec-approval"])
pre_run = submit(r_pre)["run_id"]
finish(pre_run, "prepare")
STORE.cas_run_head(request_id=rid(), run_id=pre_run, expected_sha=BASE, new_sha=MOVED)
C.check("a preauthorized gate is granted at submit and not asked again when the head moves: eligible, nothing opened",
        (R.open_reachable_approvals(STORE, view(pre_run)), [a["state"] for a in view(pre_run)["tasks"][1]["approvals"]],
         policy.eligible(view(pre_run)["tasks"][1], view(pre_run), CLOCK.now())[0]), ([], ["granted"], True))

# ══ 10. other commands: scope_change_refused, a closed set ═════════════════════════════════════
print("# 10. commands")
for cmd, args, field in (("cancel", {"run_id": FULL_RUN, "scope": {"paths": ["**"]}}, "scope"),
                         ("status", {"run_id": FULL_RUN, "profile": "native"}, "profile"),
                         ("reconcile", {"run_id": FULL_RUN, "budgets": {"run_wall_s": 99999}}, "budgets"),
                         ("cancel", {"run_id": FULL_RUN, "envelope": {"backend": "container"}}, "envelope"),
                         ("approve", dict(binding(FULL_RUN), objective="other"), "objective")):
    try:
        R.check_command_args(cmd, args)
        got = None
    except SchedError as ex:
        got = (ex.code, ex.detail.get("fields"))
    C.check("%s with %s: scope_change_refused" % (cmd, field), got, ("scope_change_refused", [field]))
for cmd in ("exec", "shell", "run", "update", ""):
    try:
        R.check_command_args(cmd, {})
        got = None
    except SchedError as ex:
        got = ex.code
    C.check("command %r is not in the closed set" % cmd, got, "command_unknown")
C.check("the closed command set", R.COMMANDS, ("submit", "status", "list", "cancel", "approve", "reject", "reconcile",
                                                 "ping"))
C.check("identity fields are stripped from command args",
        R.check_command_args("status", {"run_id": "x", "uid": 0, "user": "root", "caller": 0}), {"run_id": "x"})

# ══ 11. configuration files ═══════════════════════════════════════════════════════════════════
print("# 11. config")


def cfg_err(fn):
    try:
        fn()
        return None
    except SchedError as ex:
        return ex.code


st = make_state("cfg-loose")
os.chmod(os.path.join(st, "operators.json"), 0o640)
C.check("a group-readable operators.json is refused", cfg_err(lambda: CF.load(st, allow_sticky=STICKY)), "state_unsafe")
st = make_state("cfg-dir")
os.chmod(st, 0o750)
C.check("a state dir that is not 0700 is refused", cfg_err(lambda: CF.load(st, allow_sticky=STICKY)), "state_unsafe")
os.chmod(st, 0o700)
os.rename(os.path.join(st, "runner.json"), os.path.join(st, "r.json"))
os.symlink(os.path.join(st, "r.json"), os.path.join(st, "runner.json"))
C.check("a symlinked runner.json is refused", cfg_err(lambda: CF.load(st, allow_sticky=STICKY)), "state_unsafe")
st = make_state("cfg-unknown", runner={"schema": CF.SCHEMA, "adapters": {}, "debug": True})
C.check("runner.json with an unknown field", cfg_err(lambda: CF.load(st, allow_sticky=STICKY)), "config_invalid")
st = make_state("cfg-root", operators={"operators": [{"uid": 0, "roles": ["operator"]}]})
C.check("uid 0 is never an operator", cfg_err(lambda: CF.load(st, allow_sticky=STICKY)), "config_invalid")
st = make_state("cfg-role", operators={"operators": [{"uid": ME, "roles": ["admin"]}]})
C.check("an unknown role", cfg_err(lambda: CF.load(st, allow_sticky=STICKY)), "config_invalid")
st = make_state("cfg-dup", operators={"operators": [{"uid": ME, "roles": ["operator"]}, {"uid": ME, "roles": ["approver"]}]})
C.check("a uid listed twice", cfg_err(lambda: CF.load(st, allow_sticky=STICKY)), "config_invalid")
st = make_state("cfg-missing")
os.unlink(os.path.join(st, "operators.json"))
C.check("a missing operators file", cfg_err(lambda: CF.load(st, allow_sticky=STICKY)), "config_missing")
C.check("defaults: concurrency 2, run bound <= node bound, host backend", (CFG.concurrency, CFG.run_concurrency,
                                                                          CFG.backends), (2, 2, ("host",)))
C.check("a configured test double is refused by serve's adapter loader: harness_unavailable, never offered to users",
        CF.adapter_wiring_problems(CFG), {"fake": CF.TEST_DOUBLE_REFUSAL})

print("# B-1 (WF-009 D1): one bounded plan snapshot; a compiled-plan file replaced during submit cannot split the plans")
_REAL_COMPILED = R.COMPILED_DIR
PLAN_DIR = os.path.join(ROOT, "compiled-b1")
os.makedirs(PLAN_DIR, 0o700)
with open(os.path.join(_REAL_COMPILED, "production.plan.json"), "rb") as f:
    AUTH_BYTES = f.read()
with open(os.path.join(_REAL_COMPILED, "mvp.plan.json"), "rb") as f:
    SWAP_BYTES = f.read()
AUTH_SHA, SWAP_SHA = json.loads(AUTH_BYTES)["plan_sha256"], json.loads(SWAP_BYTES)["plan_sha256"]
C.check("the two compiled plans differ (a swap is observable)", AUTH_SHA != SWAP_SHA, True)
PLAN_FILE = os.path.join(PLAN_DIR, "production.plan.json")


class SwapAfterRead:
    """capabilities() runs after submit's plan read and before create_run: it replaces the plan file there, the window
    in which the old code read the file a second time."""

    def __init__(self, inner):
        self.inner, self.swapped = inner, 0

    def capabilities(self):
        tmp = PLAN_FILE + ".new"
        with open(tmp, "wb") as f:
            f.write(SWAP_BYTES)
        os.replace(tmp, PLAN_FILE)
        self.swapped += 1
        return self.inner.capabilities()

    def __getattr__(self, name):
        return getattr(self.inner, name)


def stored_plan(run_id):
    rows_ = R._query(STORE, "SELECT p.plan_sha256, p.content FROM runs r JOIN plans p USING (plan_sha256) WHERE r.run_id = ?",
                     (run_id,))
    return (rows_[0]["plan_sha256"], bytes(rows_[0]["content"])) if rows_ else (None, None)


R.COMPILED_DIR = PLAN_DIR
try:
    with open(PLAN_FILE, "wb") as f:
        f.write(AUTH_BYTES)
    swap = SwapAfterRead(FAKE)
    rb = req()
    rep = submit(rb, adapters={"fake": swap})
    C.check("B-1: submit succeeds while the plan file is replaced mid-submit", (rep.get("ok"), swap.swapped), (True, 1))
    C.check("B-1: the reply's plan digest is the authorized snapshot's", rep.get("plan_sha256"), AUTH_SHA)
    sha, content = stored_plan(rep["run_id"]) if rep.get("ok") else (None, None)
    C.check("B-1: the persisted plan is the authorized snapshot (same digest, same bytes), not the replacement",
            (sha, content == AUTH_BYTES, content == SWAP_BYTES), (AUTH_SHA, True, False))
    auth_steps = {s_["id"] for s_ in json.loads(AUTH_BYTES)["steps"]}
    step_refs = {t["ref"] for t in view(rep["run_id"])["tasks"] if t.get("ref_kind") == "step"} if rep.get("ok") else set()
    C.check("B-1: every step task comes from the authorized plan", step_refs <= auth_steps and bool(step_refs), True)
    prov = R._query(STORE, "SELECT provenance FROM plans WHERE plan_sha256 = ?", (AUTH_SHA,))
    C.check("B-1: the provenance names the compiled plan the snapshot was read from",
            bool(prov) and json.loads(prov[0]["provenance"]).get("source") in (PLAN_FILE, os.path.join(_REAL_COMPILED, "production.plan.json")), True)
    # the dangerous swap: a VALID plan with the same steps but different content (here, its budget). The old double read
    # accepted it silently: tasks from one plan, the run bound to another.
    from forgerun import store as _FS
    variant = json.loads(AUTH_BYTES)
    variant["budget"]["values"]["cost_per_run_usd"] = "99.00"
    variant.pop("plan_sha256")
    variant["plan_sha256"] = _FS._workflow().plan_hash(variant)
    SAME_STEPS_BYTES = json.dumps(variant, indent=2, sort_keys=True).encode()
    _FS._validate_plan(SAME_STEPS_BYTES)           # it is a valid plan in its own right
    SWAP_BYTES_SAVED, SWAP_BYTES = SWAP_BYTES, SAME_STEPS_BYTES
    with open(PLAN_FILE, "wb") as f:
        f.write(AUTH_BYTES)
    swap2 = SwapAfterRead(FAKE)
    rep_v = submit(req(), adapters={"fake": swap2})
    sha_v, content_v = stored_plan(rep_v["run_id"]) if rep_v.get("ok") else (None, None)
    C.check("B-1: a same-steps valid replacement cannot be bound silently: the run keeps the authorized plan",
            (rep_v.get("ok"), rep_v.get("plan_sha256"), sha_v, content_v == AUTH_BYTES), (True, AUTH_SHA, AUTH_SHA, True))
    SWAP_BYTES = SWAP_BYTES_SAVED
    # an invalid plan is refused at submit by the same validator create_run uses, before any row
    bad = json.loads(AUTH_BYTES)
    bad["tier"] = "mvp" if bad.get("tier") != "mvp" else "production"   # content changed, recorded hash kept
    with open(PLAN_FILE, "wb") as f:
        f.write(json.dumps(bad).encode())
    before = rows()
    rb2 = req()
    rep2 = refused("B-1: a compiled plan whose recorded hash does not match its content", "plan_not_executable",
                   lambda: submit(rb2))
    C.check("... the reason is the validator's", ((rep2 or {}).get("detail") or {}).get("missing", [{}])[0].get("reason"),
            "hash_mismatch")
    C.check("... no run row", (rows()["runs"], R.find_run_by_request(STORE, rb2["request_id"])), (before["runs"], None))
    with open(PLAN_FILE, "wb") as f:
        f.write(AUTH_BYTES + b" " * (1 << 22))      # over the bound: refused without reading past it
    rep3 = refused("B-1: a compiled plan over the size bound", "plan_not_executable", lambda: submit(req()))
    C.check("... reason too_large", ((rep3 or {}).get("detail") or {}).get("missing", [{}])[0].get("reason"), "too_large")
    # the snapshot never reads past the bound: an oversized file is refused after at most MAX_JSON_BYTES + 1 bytes
    from forgerun import store as _FS2
    asked = []

    class _Bounded:
        def __init__(self, path):
            self.f = open(path, "rb")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.f.close()

        def read(self, n=-1):
            asked.append(n)
            return self.f.read(n)
    _FS2.open = lambda path, mode="r", *a, **k: _Bounded(path)
    try:
        refused("B-1: an oversized plan read through the snapshot", "plan_not_executable", lambda: submit(req()))
    finally:
        del _FS2.open
    limit = _FS2._workflow().MAX_JSON_BYTES
    C.check("... the snapshot asked for at most MAX_JSON_BYTES + 1 bytes, once", asked, [limit + 1])
    # a broken install (the validator cannot load the plan schema) is a structured refusal, before any row
    with open(PLAN_FILE, "wb") as f:
        f.write(AUTH_BYTES)
    _real_validate = _FS2._validate_plan

    def _broken(raw):
        raise RuntimeError("plan schema unreadable")
    _FS2._validate_plan = _broken
    try:
        rep5 = refused("B-1: a validator that cannot run (broken install)", "plan_not_executable", lambda: submit(req()))
    finally:
        _FS2._validate_plan = _real_validate
    C.check("... reason validator_unavailable", ((rep5 or {}).get("detail") or {}).get("missing", [{}])[0].get("reason"),
            "validator_unavailable")
    # the persisted digest is checked against the authorized one: a store that bound a different plan is refused, no run
    with open(PLAN_FILE, "wb") as f:
        f.write(AUTH_BYTES)
    real_create = STORE.create_run

    def _lying_create(**kw):
        out = dict(real_create(**kw))
        out["plan_sha256"] = "0" * 64
        return out
    STORE.create_run = _lying_create
    try:
        before = rows()
        rb4 = req()
        rep4 = submit(rb4)
    finally:
        del STORE.create_run
    C.check("B-1: a persisted plan digest that differs from the authorized snapshot's is refused plan_not_executable, journaled",
            (rep4.get("ok"), rep4.get("error"), refusals()[-1]["code"]), (False, "plan_not_executable", "plan_not_executable"))
    C.check("... it names both digests", ((rep4.get("detail") or {}).get("authorized"),
                                         (rep4.get("detail") or {}).get("persisted")), (AUTH_SHA, "0" * 64))
    # submit's writes are idempotent journal steps (a crash between two is resumed by replaying the request), not one
    # transaction: the refusal stops before the request, tasks, edges and head are written, so nothing is submitted
    after = rows()
    C.check("... nothing is submitted: no request record, no task, no edge, no head",
            ({k: after[k] - before[k] for k in ("run_requests", "tasks", "task_edges", "run_heads", "budgets")},
             R.find_run_by_request(STORE, rb4["request_id"])),
            ({"run_requests": 0, "tasks": 0, "task_edges": 0, "run_heads": 0, "budgets": 0}, None))
finally:
    R.COMPILED_DIR = _REAL_COMPILED

STORE.close()
shutil.rmtree(ROOT, ignore_errors=True)
C.done()
