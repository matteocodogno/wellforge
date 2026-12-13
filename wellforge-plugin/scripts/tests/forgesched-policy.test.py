#!/usr/bin/env python3
"""forgesched retry policy and the decision guards (WF-009 T8; specs/20261211-headless-runner plan §11, §17 R4a;
AC-6.1-6.3, AC-11.3).

1. `policy.retry_eligible`: the full truth table - every condition alone flips an eligible case to its named reason,
   every non-retryable class is refused whatever else holds, the order of the reasons, malformed inputs.
2. `policy.budget_allows`: per dimension, at the boundary, malformed figures.
3. The approval binding (`request.decide`) on a REAL store with runs created by the real submit pipeline (real git
   for the spec at base): every field of the binding is checked, a mismatch on any of them is refused, the decision
   is recorded with the caller's uid, a second decision and a reused request id are refused.
4. `request.check_role` (the gateway's role check) and `policy.globs_overlap` (the footprint truth table).

The adapter offered to submit here is an in-test stub (capabilities and readiness only: nothing runs); this suite is
shipped with the plugin and names no adapter package. It is also the suite `forgesched-mutants.py` runs.
Run: .venv/bin/python wellforge-plugin/scripts/tests/forgesched-policy.test.py
"""
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
for p in (SCRIPTS, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import FakeClock, Store  # noqa: E402
from forgesched import SchedError  # noqa: E402
from forgesched import config as CF  # noqa: E402
from forgesched import policy as P  # noqa: E402
from forgesched import request as R  # noqa: E402

C = T.Checker("forgesched-policy")

# ══ 1. retry_eligible ═════════════════════════════════════════════════════════════════════════
print("# 1. retry_eligible")
BASE = dict(retry_class="harness_transient", attempt_state="failed", reconciled=False, effects=[],
            effect_scope="workspace", reached_running=True, attempts=1, max_attempts=2,
            remaining_budget={"cost_usd": 5.0, "tokens": 10000, "seconds": 600},
            min_attempt_budget={"cost_usd": 0.01, "tokens": 1, "seconds": 10})


def elig(**kw):
    return P.retry_eligible(**dict(BASE, **kw))


C.check("the base case is eligible, reason names the class", elig(), (True, "retry:harness_transient"))
for cls in sorted(P.RETRYABLE_CLASSES):
    C.check("retryable class %s" % cls, elig(retry_class=cls), (True, "retry:%s" % cls))
C.check("exactly three retryable classes", sorted(P.RETRYABLE_CLASSES),
        ["harness_transient", "timeout_verified", "worker_failed_verified"])
NEVER = ["authorization_refused", "credential_unavailable", "harness_unavailable", "policy_violation",
         "plan_not_executable", "resume_failed", "egress_enforcement_lost"]   # WF-008C I11
C.check("the never-retried classes", sorted(P.NEVER_RETRY_CLASSES), sorted(NEVER))
for cls in NEVER:
    # whatever else holds - even every other condition met and budget plenty - a never-retry class is refused
    C.check("never retried: %s" % cls, elig(retry_class=cls), (False, "class_never_retried:%s" % cls))
    C.check("never retried even if the task allows it: %s" % cls, elig(retry_class=cls, allowed_classes=[cls]),
            (False, "class_never_retried:%s" % cls))
for cls in (None, "", "unknown", "succeeded", "Harness_Transient"):
    C.check("not retryable: %r" % (cls,), elig(retry_class=cls), (False, "class_not_retryable:%s" % (cls,)))
C.check("the task's own retry classes narrow the set", elig(retry_class="harness_transient",
                                                             allowed_classes=["worker_failed_verified"]),
        (False, "class_not_allowed_for_task:harness_transient"))
C.check("... and a class it lists passes", elig(retry_class="timeout_verified",
                                                  allowed_classes=["worker_failed_verified", "timeout_verified"]),
        (True, "retry:timeout_verified"))
C.check("an empty allowed list allows nothing", elig(allowed_classes=[]),
        (False, "class_not_allowed_for_task:harness_transient"))
for st in ("pending", "claimed", "running", None):
    C.check("attempt not terminal: %r" % (st,), elig(attempt_state=st), (False, "attempt_not_terminal:%s" % (st,)))
for st in ("succeeded", "failed", "cancelled"):
    C.check("terminal %s needs no reconcile record" % st, elig(attempt_state=st)[0], True)
for st in ("lost", "abandoned"):
    C.check("%s without a reconcile record" % st, elig(attempt_state=st), (False, "reconcile_record_missing"))
    C.check("%s with a reconcile record" % st, elig(attempt_state=st, reconciled=True), (True, "retry:harness_transient"))
EFF = [
    ([{"effect_id": "e1", "state": "intended", "repeatable": True}], (False, "effect_unsettled:e1")),
    ([{"effect_id": "e2", "state": "unknown", "repeatable": True}], (False, "effect_unsettled:e2")),
    ([{"effect_id": "e3", "state": "done", "repeatable": False}], (False, "effect_not_repeatable:e3")),
    ([{"effect_id": "e4", "state": "done"}], (False, "effect_not_repeatable:e4")),
    ([{"effect_id": "e5", "state": "done", "repeatable": "yes"}], (False, "effect_not_repeatable:e5")),
    ([{"effect_id": "e6", "state": "done", "repeatable": True}], (True, "retry:harness_transient")),
    ([{"effect_id": "e7", "state": "not_done", "repeatable": False}], (True, "retry:harness_transient")),
    ([{"effect_id": "a", "state": "done", "repeatable": True}, {"effect_id": "b", "state": "unknown"}],
     (False, "effect_unsettled:b")),
    ([{"effect_id": "a", "state": "not_done"}, {"effect_id": "b", "state": "done", "repeatable": False}],
     (False, "effect_not_repeatable:b")),
]
for effects, want in EFF:
    C.check("effects %s" % json.dumps(effects, sort_keys=True), elig(effects=effects), want)
for scope, running, want in (("workspace", True, True), ("workspace", False, True), ("external", True, False),
                             ("external", False, True), ("repository", True, False), (None, True, False)):
    got = elig(effect_scope=scope, reached_running=running)
    C.check("effect_scope %r reached_running %r" % (scope, running), got[0], want)
    if not want:
        C.check("... reason effect_scope_external", got[1], "effect_scope_external")
for att, mx, want in ((0, 1, True), (1, 1, False), (1, 2, True), (2, 2, False), (3, 2, False), (4, 5, True)):
    got = elig(attempts=att, max_attempts=mx)
    C.check("attempts %d of max %d" % (att, mx), got, (True, "retry:harness_transient") if want else
            (False, "attempts_exhausted"))
for att, mx in ((True, 2), (1, True), ("1", 2), (1, None), (None, 2), (1.0, 2)):
    C.check("malformed attempt counts %r/%r" % (att, mx), elig(attempts=att, max_attempts=mx), (False, "attempts_exhausted"))
for dim in ("cost_usd", "tokens", "seconds"):
    C.check("budget below the minimum (%s)" % dim, elig(remaining_budget=dict(BASE["remaining_budget"], **{dim: 0})),
            (False, "budget_exhausted"))
C.check("no ceiling at all: budget allows", elig(remaining_budget={}, min_attempt_budget={})[0], True)
# the order of the reasons: the first failing condition is reported
C.check("class before state", elig(retry_class="policy_violation", attempt_state="running"),
        (False, "class_never_retried:policy_violation"))
C.check("state before effects", elig(attempt_state="lost", effects=[{"effect_id": "x", "state": "unknown"}]),
        (False, "reconcile_record_missing"))
C.check("effects before scope", elig(effects=[{"effect_id": "x", "state": "intended"}], effect_scope="external"),
        (False, "effect_unsettled:x"))
C.check("scope before attempts", elig(effect_scope="external", attempts=9), (False, "effect_scope_external"))
C.check("attempts before budget", elig(attempts=9, remaining_budget={"cost_usd": 0}), (False, "attempts_exhausted"))
# exhaustive: every combination of the six conditions; eligible iff all hold
CONDS = {
    "class": ("harness_transient", "policy_violation"),
    "state": (("lost", True), ("lost", False)),
    "effects": ([{"effect_id": "x", "state": "done", "repeatable": True}], [{"effect_id": "x", "state": "intended"}]),
    "scope": (("workspace", True), ("external", True)),
    "attempts": ((1, 2), (2, 2)),
    "budget": ({"cost_usd": 1.0}, {"cost_usd": 0.0}),
}
n_ok = n = 0
for combo in itertools.product((0, 1), repeat=len(CONDS)):
    c = dict(zip(CONDS, combo))
    got = elig(retry_class=CONDS["class"][c["class"]], attempt_state=CONDS["state"][c["state"]][0],
               reconciled=CONDS["state"][c["state"]][1], effects=CONDS["effects"][c["effects"]],
               effect_scope=CONDS["scope"][c["scope"]][0], reached_running=CONDS["scope"][c["scope"]][1],
               attempts=CONDS["attempts"][c["attempts"]][0], max_attempts=CONDS["attempts"][c["attempts"]][1],
               remaining_budget=CONDS["budget"][c["budget"]], min_attempt_budget={"cost_usd": 0.01})
    n += 1
    n_ok += got[0] == (not any(combo))
C.check("all 64 combinations of the six conditions: eligible exactly when every one holds", (n_ok, n), (64, 64))
C.check("the default hook without the store's context never retries", P.no_retry_context(task={}, run={}),
        (False, "retry_context_unavailable"))

# ══ 2. budget_allows ═════════════════════════════════════════════════════════════════════════
print("# 2. budget_allows")
MIN = {"cost_usd": 0.5, "tokens": 100, "seconds": 10}
for rem, want in (({}, True), (None, True), ({"cost_usd": None, "tokens": None, "seconds": None}, True),
                  ({"cost_usd": 0.5}, True), ({"cost_usd": 0.49}, False), ({"tokens": 100}, True),
                  ({"tokens": 99}, False), ({"seconds": 10}, True), ({"seconds": 9.9}, False),
                  ({"cost_usd": 1, "tokens": 1000, "seconds": 5}, False), ({"cost_usd": True}, False),
                  ({"cost_usd": "1"}, False), ({"tokens": -1}, False), ({"seconds": 0}, False)):
    C.check("budget_allows(%r)" % (rem,), P.budget_allows(rem, MIN), want)
C.check("no minimum: anything not negative is enough", (P.budget_allows({"cost_usd": 0}, None),
                                                        P.budget_allows({"cost_usd": -0.01}, None)), (True, False))

# ══ 3. the approval binding on a real store ══════════════════════════════════════════════════
print("# 3. approval binding")
ROOT = os.path.realpath(tempfile.mkdtemp(prefix="fpol"))
GITENV = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, check=True,
                          env=GITENV).stdout.strip()


def sticky(path):
    while True:
        if os.stat(path).st_mode & 0o1000:
            return True
        if os.path.dirname(path) == path:
            return False
        path = os.path.dirname(path)


ME, OTHER, OPONLY, APONLY = os.geteuid(), os.geteuid() + 101, os.geteuid() + 102, os.geteuid() + 103
SRC = os.path.join(ROOT, "src")
os.makedirs(os.path.join(SRC, "specs", "0001-demo"))
git(SRC, "init", "-q", "-b", "main")
with open(os.path.join(SRC, "specs", "0001-demo", "spec.md"), "w") as f:
    f.write("---\nid: 1\nrisk: low\nrigor: production\nfootprint:\n  - src/**\n---\n\n# Demo\n\n- AC-1: done\n")
git(SRC, "add", "-A")
git(SRC, "-c", "user.email=t@t", "-c", "user.name=T", "commit", "-q", "-m", "init")
BASE_SHA = git(SRC, "rev-parse", "HEAD")
ST = os.path.join(ROOT, "st")
os.makedirs(ST, 0o700)
os.chmod(ST, 0o700)
for name, obj in (("runner.json", {"schema": CF.SCHEMA, "adapters": {}}),
                  ("operators.json", {"operators": [{"uid": ME, "roles": ["operator", "approver"]},
                                                    {"uid": OPONLY, "roles": ["operator"]},
                                                    {"uid": APONLY, "roles": ["approver"]}]})):
    fd = os.open(os.path.join(ST, name), os.O_WRONLY | os.O_CREAT, 0o600)
    os.write(fd, json.dumps(obj).encode())
    os.close(fd)
subprocess.run(["git", "init", "-q", "--bare", os.path.join(ST, "repo.git")], check=True, env=GITENV)
CFG = CF.load(ST, allow_sticky=sticky(ROOT))
CLOCK = FakeClock("2026-12-11T10:00:00.000000Z")
STORE = Store.open(os.path.join(ST, "repo.git"), clock=CLOCK)


class _Ready:
    ready, code, action = True, None, None


class StubAdapter:
    """Capabilities and readiness only: the submit pipeline's executability and readiness checks. Nothing runs."""
    name = "fake"

    def capabilities(self):
        procs = ("native-execute", "native-review", "spike", "spec", "plan", "design", "tasks", "implement", "eval",
                 "done", "orchestrate", "promote", "ci")
        return {"procedures": {p: "native" for p in procs}, "cap_kind": "soft"}

    def readiness(self, ctx=None):
        return _Ready()


NODE_PROFILE = "trusted_development"   # the WF-008A node profile submit checks the envelope against (AC-5.1)
ADAPTERS = {"fake": StubAdapter()}
_n = [0]


def submit():
    _n[0] += 1
    rep = R.submit(STORE, CFG, {"schema": R.SCHEMA, "request_id": "s-%d" % _n[0], "repo": SRC, "base": BASE_SHA,
                                "feature": "specs/0001-demo", "objective": "x", "acceptance": ["AC-1"],
                                "profile": "native", "rigor": "production", "declared_risk": "low",
                                "harness": {"adapter": "fake"}, "scope": {"paths": ["src/**"]},
                                "envelope": {"backend": "host", "network_policy": "unrestricted"}},
                   ME, ADAPTERS, spec_reader=R.git_blob_reader(os.path.join(SRC, ".git")), node_profile=NODE_PROFILE)
    assert rep["ok"], rep
    return rep


def reach(rep):
    """prepare succeeded: the gate is reachable and the scheduler's opener binds its approval to the head. Returns
    the submit reply with the pending approval's binding (as `status` shows it) added."""
    _n[0] += 1
    tid = rep["tasks"]["prepare"]["task_id"]
    c = STORE.claim(request_id="pc-%d" % _n[0], task_id=tid, holder="t", duration_s=600)
    STORE.bind_execution(request_id="pb-%d" % _n[0], task_id=tid, holder="t", token=c["token"],
                         execution_id="x-" + c["attempt_id"])
    STORE.complete(request_id="pd-%d" % _n[0], task_id=tid, holder="t", token=c["token"], outcome="succeeded")
    R.open_reachable_approvals(STORE, STORE.run_view(rep["run_id"]))
    t = next(x for x in STORE.run_view(rep["run_id"])["tasks"] if x["ref"] == "spec-approval")
    return dict(rep, approvals={"spec-approval": dict(t["approvals"][-1], task_id=t["task_id"])})


def binding(rep, **over):
    a = rep["approvals"]["spec-approval"]
    _n[0] += 1
    d = {"run_id": rep["run_id"], "task_id": a["task_id"], "request_sha256": a["request_sha256"], "gate": a["gate"],
         "scope_sha256": a["scope_sha256"], "revision": a["revision"], "request_id": "ap-%d" % _n[0]}
    d.update(over)
    return {k: v for k, v in d.items() if v is not None}


def state_of(rep):
    v = STORE.run_view(rep["run_id"])
    return [a["state"] for t in v["tasks"] for a in t["approvals"]]


R1 = reach(submit())
R2 = reach(submit())
FLIP = {"request_sha256": "0" * 64, "scope_sha256": "f" * 64, "revision": "1" * 40, "gate": "prepare",
        "task_id": R2["approvals"]["spec-approval"]["task_id"], "run_id": R2["run_id"]}
for field, value in sorted(FLIP.items()):
    got = R.decide(STORE, CFG, binding(R1, **{field: value}), ME, "granted")
    C.check("a wrong %s is refused" % field, got["ok"], False)
C.check("... and nothing was decided on either run", (state_of(R1), state_of(R2)), (["pending"], ["pending"]))
for field in ("request_sha256", "scope_sha256", "revision", "gate", "task_id", "run_id", "request_id"):
    got = R.decide(STORE, CFG, binding(R1, **{field: None}) if field != "request_id" else
                   {k: v for k, v in binding(R1).items() if k != "request_id"}, ME, "granted")
    C.check("a missing %s is refused request_invalid" % field, (got["ok"], got.get("error")), (False, "request_invalid"))
for field, value in (("request_sha256", "A" * 64), ("request_sha256", "0" * 63), ("scope_sha256", "z" * 64),
                     ("scope_sha256", "0" * 65), ("revision", "abc"), ("revision", "G" * 40), ("revision", "0" * 41),
                     ("request_id", "-bad"), ("request_id", "x" * 129)):
    got = R.decide(STORE, CFG, binding(R1, **{field: value}), ME, "granted")
    C.check("a malformed %s (%r...) is refused request_invalid by the binding check itself, naming the field"
            % (field, value[:8]), (got["ok"], got.get("error"), got.get("detail", {}).get("field")),
            (False, "request_invalid", field))
for field in ("objective", "scope", "envelope", "budgets", "profile"):
    got = R.decide(STORE, CFG, dict(binding(R1), **{field: {}}), ME, "granted")
    C.check("a run-shaping field (%s) is refused scope_change_refused" % field, got.get("error"), "scope_change_refused")
C.check("an unknown field is refused", R.decide(STORE, CFG, dict(binding(R1), note="x"), ME, "granted").get("error"),
        "request_invalid")
got = R.decide(STORE, CFG, binding(R1), OPONLY, "granted")
C.check("an operator without the approver role is refused role_refused", (got["ok"], got.get("error")),
        (False, "role_refused"))
got = R.decide(STORE, CFG, binding(R1), OTHER, "granted")
C.check("an unknown uid is refused caller_unknown", (got["ok"], got.get("error")), (False, "caller_unknown"))
C.check("still pending after every refusal", state_of(R1), ["pending"])
good = binding(R1)
got = R.decide(STORE, CFG, good, APONLY, "granted")
C.check("the exact binding by an approver is granted", (got["ok"], got["command"], got["state"]),
        (True, "approve", "granted"))
row = STORE.run_view(R1["run_id"])["tasks"]
ap = [a for t in row for a in t["approvals"]][0]
C.check("... recorded with the deciding uid", (ap["state"], ap["decided_by_uid"]), ("granted", APONLY))
C.check("the same request again is idempotent", R.decide(STORE, CFG, good, APONLY, "granted")["state"], "granted")
got = R.decide(STORE, CFG, binding(R1), ME, "rejected")
C.check("a second decision is refused", got["ok"], False)
got = R.decide(STORE, CFG, dict(good, task_id=R2["approvals"]["spec-approval"]["task_id"], run_id=R2["run_id"]), ME,
               "granted")
C.check("a reused request id with another binding is refused", got["ok"], False)
got = R.decide(STORE, CFG, binding(R2), ME, "rejected")
C.check("reject: command reject, state rejected", (got["ok"], got["command"], got["state"]), (True, "reject", "rejected"))
C.check("run 2's approval is rejected", state_of(R2), ["rejected"])

# ══ 4. check_role and globs_overlap ══════════════════════════════════════════════════════════
print("# 4. check_role, globs_overlap")


def role(uid, command, extra=()):
    try:
        return sorted(R.check_role(CFG, uid, command, extra=extra))
    except SchedError as e:
        return e.code


C.check("the role table", {c: R.ROLE_OF[c] for c in sorted(R.ROLE_OF)},
        {"approve": "approver", "cancel": "operator", "list": None, "ping": None, "reconcile": "operator",
         "reject": "approver", "status": None, "submit": "operator"})
for uid, command, want in ((ME, "submit", ["approver", "operator"]), (OPONLY, "submit", ["operator"]),
                           (APONLY, "submit", "role_refused"), (APONLY, "approve", ["approver"]),
                           (APONLY, "reject", ["approver"]), (OPONLY, "approve", "role_refused"),
                           (OPONLY, "reject", "role_refused"), (OPONLY, "cancel", ["operator"]),
                           (APONLY, "cancel", "role_refused"), (APONLY, "reconcile", "role_refused"),
                           (APONLY, "status", ["approver"]), (OPONLY, "ping", ["operator"]),
                           (OTHER, "status", "caller_unknown"), (OTHER, "submit", "caller_unknown")):
    C.check("check_role(uid %s, %s)" % ({ME: "both", OPONLY: "operator", APONLY: "approver"}.get(uid, "unknown"),
                                         command), role(uid, command), want)
C.check("a pre-authorizing submit needs both roles", (role(OPONLY, "submit", ("approver",)),
                                                      role(ME, "submit", ("approver",))),
        ("role_refused", ["approver", "operator"]))
try:
    R.check_role(CFG, OPONLY, "approve")
except SchedError as e:
    C.check("role_refused names what is lacking", (e.detail["needs"], e.detail["lacking"]), (["approver"], ["approver"]))
TRUTH = [("src/a/**", "src/*/x.py", True), ("src/a/*", "docs/*", False), ("src/**", "src/a.py", True),
         ("src/a.py", "src/b.py", False), ("src/a.py", "src/a.py", True), ("src/a", "src/a/b.py", True),
         ("docs/*.md", "src/*.md", False), ("**", "docs/x.md", True), ("*.md", "src/x.py", True),
         ("src/[ab]/x.py", "src/c/x.py", True), ("src/{a,b}/x", "src/c/x", True), ("src/a?/x", "src/b/x", True),
         ("src/?/x", "src/b/x", True), ("SRC/A/x", "src/a/x", True), ("src/a/x", "src/a/y", False),
         ("./src/a/x", "src/b/x", False), ("src//a/x", "src/b/x", False), ("src\\a\\x", "src/b/x", False), ("src\\a\\x", "src/a/x", True), ("src//a/**", "src/a/x", True), (".//etc/x", "docs/x", True),
         ("/etc/**", "docs/x", True), ("../x", "docs/x", True), ("a/../b", "c/x", True), ("", "docs/x", True),
         (None, "docs/x", True), ("a\0b", "c", True), ("a/b/c/d", "a/b/c/e", False), ("a/b/*/d", "a/b/c/e", True)]
for a, b, want in TRUTH:
    C.check("globs_overlap(%r, %r)" % (a, b), (P.globs_overlap(a, b), P.globs_overlap(b, a)), (want, want))

# ══ 5. the network policy of an attempt (WF-009 D-NET-1; plan §6: gate attempts run with network `none` where the
#       backend supports it) ═══════════════════════════════════════════════════════════════════════════════════════
print("# 5. attempt network policy")
import copy  # noqa: E402
import datetime  # noqa: E402

from forgesched import delivery as DL  # noqa: E402
from forgesched import supervisor as SV  # noqa: E402
from forgeworker import run as RUN  # noqa: E402

# 5a. the decision as a table: (kind, backend, workload policy) -> (policy sent to the backend, wanted, isolated)
NET = [
    # a gate on a backend that enforces `none`: always `none`, whatever the workload's policy (never inherited)
    ("gate", "container", "unrestricted", "none", "none", True),
    ("gate", "container", "none", "none", "none", True),
    ("gate", "container", "run-local", "none", "none", True),
    ("gate", "container", "allowlist", "none", "none", True),
    ("gate", "container", "controlled-egress", "none", "none", True),
    ("gate", "container", "no-such-policy", "none", "none", True),
    # a gate on the host backend, which enforces nothing (WF-008A ENFORCED["host"] is empty): it is wanted `none`, runs
    # `unrestricted` only when the envelope itself chose that, and is never recorded as isolated
    ("gate", "host", "unrestricted", "unrestricted", "none", False),
    ("gate", "host", "none", "none", "none", False),
    ("gate", "host", "controlled-egress", "none", "none", False),
    ("gate", "host", "run-local", "none", "none", False),
    # an unknown backend enforces nothing either
    ("gate", "elsewhere", "unrestricted", "unrestricted", "none", False),
    ("gate", "elsewhere", "none", "none", "none", False),
    # a workload attempt keeps the envelope's policy; isolated only where the backend enforces that policy
    ("harness", "container", "unrestricted", "unrestricted", "unrestricted", False),
    ("harness", "container", "none", "none", "none", True),
    ("harness", "container", "run-local", "run-local", "run-local", True),
    ("harness", "container", "controlled-egress", "controlled-egress", "controlled-egress", False),
    ("harness", "host", "unrestricted", "unrestricted", "unrestricted", False),
    ("harness", "host", "none", "none", "none", False),
]
for kind, backend, env_policy, want_policy, want_wanted, want_iso in NET:
    got = SV.attempt_network(kind, backend, env_policy)
    C.check("attempt_network(%s, %s, envelope %s)" % (kind, backend, env_policy),
            (got["requested"], got["wanted"], got["isolated"], got["envelope"], got["backend"]),
            (want_policy, want_wanted, want_iso, env_policy, backend))
C.check("an adapter's own network_policy never widens a gate (info is ignored for kind gate)",
        SV.attempt_network("gate", "container", "unrestricted", adapter_policy="unrestricted")["requested"], "none")
C.check("... and a workload keeps honouring it as before (unchanged behaviour outside the gates)",
        SV.attempt_network("harness", "container", "none", adapter_policy="run-local")["requested"], "run-local")
C.check("a gate's record says the backend could not isolate it, in words",
        "cannot isolate" in SV.attempt_network("gate", "host", "unrestricted")["why"], True)
C.check("a gate's record says nothing of the sort on a backend that does isolate",
        SV.attempt_network("gate", "container", "unrestricted").get("why"), None)

# 5b. the same decision through the supervisor's RunRequest, on real runs of both profiles
ST2 = os.path.join(ROOT, "st2")
os.makedirs(ST2, 0o700)
os.chmod(ST2, 0o700)
for name, obj in (("runner.json", {"schema": CF.SCHEMA, "adapters": {}, "node": {"backends": ["host", "container"]}}),
                  ("operators.json", {"operators": [{"uid": ME, "roles": ["operator", "approver"]}]})):
    fd = os.open(os.path.join(ST2, name), os.O_WRONLY | os.O_CREAT, 0o600)
    os.write(fd, json.dumps(obj).encode())
    os.close(fd)
CFG2 = CF.load(ST2, allow_sticky=sticky(ROOT))
REPO2 = DL.RunRepo(ST2, allow_sticky=sticky(ROOT))
STORE2 = Store.open(REPO2.path, clock=CLOCK)
IMAGE = {"image_id": "sha256:" + "a" * 64, "definition": "/nonexistent/definition.json", "platform": ["linux", "amd64"]}
SUP = SV.Supervisor(STORE2, CFG2, ADAPTERS, run_repo=REPO2, python=sys.executable, gate_python=sys.executable,
                    controller_python=sys.executable, node_state=os.path.join(ROOT, "node"),
                    verifier=lambda r, a: {}, container={"runtime_id": "rt-1", "image": IMAGE})


def submit2(profile, backend, policy):
    _n[0] += 1
    rep = R.submit(STORE2, CFG2, {"schema": R.SCHEMA, "request_id": "n-%d" % _n[0], "repo": SRC, "base": BASE_SHA,
                                  "feature": "specs/0001-demo", "objective": "x", "acceptance": ["AC-1"],
                                  "profile": profile, "rigor": "production" if profile == "native" else "mvp",
                                  "declared_risk": "low", "harness": {"adapter": "fake"}, "scope": {"paths": ["src/**"]},
                                  "envelope": {"backend": backend, "network_policy": policy}},
                   ME, ADAPTERS, spec_reader=R.git_blob_reader(os.path.join(SRC, ".git")), node_profile=NODE_PROFILE)
    assert rep["ok"], rep
    return rep


def request_for(rep, ref, *, info=None, envelope_policy=None, envelope_backend=None):
    """The RunRequest the supervisor would hand WF-008A for task `ref`, built by the real `_request` and then parsed by
    WF-008A's own strict `RunRequest.from_data` (so a field it would refuse is refused here too). `envelope_policy` /
    `envelope_backend` rewrite the stored request: what dispatch does with a value submit refuses (a request that
    bypassed submit), e.g. a native run on the container backend (D-NATCONT-1)."""
    view = copy.deepcopy(STORE2.run_view(rep["run_id"]))
    if envelope_policy is not None:                      # a value submit would refuse today (a future policy)
        view["request"]["request"]["envelope"]["network_policy"] = envelope_policy
    if envelope_backend is not None:
        view["request"]["request"]["envelope"]["backend"] = envelope_backend
    task = next(t for t in view["tasks"] if t["ref"] == ref)
    now = CLOCK.now()
    a = SV._Attempt(run_id=rep["run_id"], task_id=task["task_id"], ref=ref, spec=task["spec"], attempt_id="att-" + ref,
                    seq=1, token=1, view=view, task=task,
                    deadline=SV.format_ts(SV.parse_ts(now) + datetime.timedelta(seconds=600)))
    data = SUP._request(STORE2, a, BASE_SHA, ["/bin/true"], dict(info or {}))
    return RUN.RunRequest.from_data(data), a


for backend in ("container", "host"):
    for policy in ("unrestricted", "none"):
        # host + none is refused at submit since AC-5.1; its dispatch-time handling is still asserted, on a stored request
        # rewritten after submit (the defense-in-depth path: what dispatch does if a request ever bypassed submit)
        bypass = policy if (backend, policy) == ("host", "none") else None
        sub_policy = "unrestricted" if bypass else policy
        # D-NATCONT-1: submit refuses native on the container backend, so its dispatch-time mapping is asserted on a stored
        # host request rewritten to the container backend (the same defense-in-depth path)
        nb = "container" if backend == "container" else None
        nat = submit2("native", "host", "unrestricted")
        full = submit2("full", backend, sub_policy)
        nat_policy = policy if nb else bypass
        label = "%s, workload %s" % (backend, policy)
        for rep, ref, kind in ((nat, "prepare", "gate"), (nat, "verify", "gate"), (full, "gate:ci", "gate"),
                               (nat, "execute", "harness"), (full, "implement", "harness")):
            if rep is nat:
                req, a = request_for(rep, ref, envelope_policy=nat_policy, envelope_backend=nb)
            else:
                req, a = request_for(rep, ref, envelope_policy=bypass)
            want = SV.attempt_network(kind, backend, policy)["requested"]
            C.check("%s: %s -> RunRequest.network_policy" % (label, ref), (req.network_policy, a.network["requested"]),
                    (want, want))
            if kind == "gate":
                C.check("%s: %s is wanted `none` (the plan) whatever the envelope" % (label, ref), a.network["wanted"], "none")
                C.check("%s: %s is isolated exactly where the backend enforces it" % (label, ref),
                        (a.network["isolated"], a.network["backend"]), (backend == "container", backend))
            else:
                C.check("%s: %s keeps the envelope's policy and claims isolation only if enforced" % (label, ref),
                        (req.network_policy, a.network["isolated"]), (policy, backend == "container" and policy == "none"))
        # an adapter that says `unrestricted` in its launch info cannot widen a gate
        req, a = request_for(nat, "prepare", info={"network_policy": "unrestricted"}, envelope_policy=nat_policy,
                             envelope_backend=nb)
        C.check("%s: launch info naming `unrestricted` does not widen a gate" % label, req.network_policy,
                SV.attempt_network("gate", backend, policy)["requested"])
        req, a = request_for(full, "gate:ci", info={"network_policy": "unrestricted", "grants": []}, envelope_policy=bypass)
        C.check("%s: ... nor the gate:<producer> adapter path" % label, req.network_policy,
                SV.attempt_network("gate", backend, policy)["requested"])

# a policy submit would not accept today (WF-008C's controlled-egress) is never inherited by a gate
for backend in ("container", "host"):
    rep = submit2("native", "host", "unrestricted")           # D-NATCONT-1: container is the rewritten (bypass) path
    nb = backend if backend == "container" else None
    for ref in ("prepare", "verify"):
        req, a = request_for(rep, ref, envelope_policy="controlled-egress", envelope_backend=nb)
        C.check("%s: a controlled-egress envelope leaves %s on `none`" % (backend, ref), (req.network_policy, a.network["wanted"]),
                ("none", "none"))
    # WF-008C T9: a workload under controlled-egress carries its profile and enforcement image only when the node's capability
    # and the container config provide them; a request that bypassed submit (no profile, nothing configured) is refused -
    # by the scheduler on the container backend, by WF-008A's strict parse on the host - never a run without its snapshot inputs.
    try:
        request_for(rep, "execute", envelope_policy="controlled-egress", envelope_backend=nb)
        refused = None
    except (ValueError, SchedError) as e:
        refused = str(e)
    C.check("%s: ... and a workload under it without the egress profile and enforcement image is refused" % backend,
            refused is not None and ("controlled-egress" in refused or "controlled egress" in refused), True)

# ══ 6. D-RETRY-1: a pre-launch failure is a refusal, never retried (AC-6.3; plan §11, §17 R3/R4a) ═════════════════════
print("# 6. pre-launch refusals are never retried")
import types  # noqa: E402
from forgeworker.errors import CODES as WORKER_CODES  # noqa: E402


def mapped(res):
    """Run `Supervisor._map` on a controller result with the store-facing steps stubbed -> the calls it made."""
    calls = []
    sup = object.__new__(SV.Supervisor)
    sup.events = []
    sup._finish = lambda store, a, outcome, cls, **kw: calls.append(("finish", outcome, cls, kw)) or True
    sup._handoff = lambda store, a, status: calls.append(("handoff", status)) or True
    sup._decode_and_record = lambda *a, **k: None
    sup._completed = lambda *a, **k: calls.append(("completed",)) or True
    sup._map(None, types.SimpleNamespace(task_id="t", attempt_id="a", run_id="r", result=None, exit=None), res)
    return calls


def prelaunch(code, **kw):
    return dict({"ok": False, "status": "failed", "blocking": [], "cleanup": {"complete": True},
                 "error": {"code": code, "message": "m-%s" % code, "detail": {"hits": ["169.254.169.254:80"]}}}, **kw)


# (1) a policy refusal: ONE refused attempt, the worker never launched, no retry
for code in sorted(WORKER_CODES):
    calls = mapped(prelaunch(code))
    kind, outcome, cls, kw = calls[0] if len(calls) == 1 and calls[0][0] == "finish" else (None,) * 4
    C.check("pre-launch failed %s: refused (one finish, no handoff), never launched" % code,
            (kind, outcome, kw and kw.get("launched"), kw and kw.get("harness")), ("finish", "failed", False, "refused"))
    C.check("... %s: class %s is one of the never-retried classes, and retry_eligible agrees" % (code, cls),
            (cls in P.NEVER_RETRY_CLASSES, elig(retry_class=cls)[0]), (True, False))
    C.check("... %s: the original refusal code and message stay in the attempt evidence" % code,
            kw and (kw["extra"]["refusal_code"], kw["extra"]["message"]), (code, "m-%s" % code))
C.check("the observed case: unrestricted_unsafe_host is a policy_violation, refused",
        mapped(prelaunch("unrestricted_unsafe_host"))[0][2], "policy_violation")
# (2) an authorization refusal cannot be retried, as a `refused` result or as a pre-launch `failed`
for code in ("unrestricted_not_authorized", "host_not_trusted", "revision_unauthorized", "grant_not_authorized"):
    for res in (prelaunch(code), {"ok": False, "status": "refused", "error": {"code": code, "message": "m-%s" % code}}):
        calls = mapped(res)
        C.check("authorization refusal %s (%s): class authorization_refused, one finish" % (code, res["status"]),
                (len(calls), calls[0][2], elig(retry_class=calls[0][2])[0]), (1, "authorization_refused", False))
for code in ("credential_unavailable", "credential_locked"):
    cls = mapped(prelaunch(code))[0][2]
    C.check("missing credential %s: credential_unavailable, never retried" % code, (cls, elig(retry_class=cls)[0]),
            ("credential_unavailable", False))
# (4) unknown / ambiguous: fail closed - a code outside the catalogue, a non-string, a missing code, an exception name
for code in ("SomeNewError", "stale_lease", "RuntimeError", "", None, 7, ["x"]):
    calls = mapped(prelaunch(code))
    C.check("pre-launch failed with unrecognised code %r: refused as policy_violation, not retried" % (code,),
            (len(calls), calls[0][1:3], calls[0][3]["launched"], elig(retry_class=calls[0][2])[0]),
            (1, ("failed", "policy_violation"), False, False))
C.check("... a pre-launch failed result with no error object at all fails closed too",
        mapped({"ok": False, "status": "failed", "blocking": [], "cleanup": {"complete": True}})[0][2], "policy_violation")
C.check("... an unknown status is handed to reconcile, never retried", [c[0] for c in mapped({"status": "wat", "blocking": []})],
        ["handoff"])
# uncertainty about the worker or its effects is never a refusal and never a retry: reconcile / needs_human as before
for blocking in (["obl-1"], None):
    C.check("pre-launch-shaped failed with blocking=%r: handed to reconcile, not finished" % (blocking,),
            [c[0] for c in mapped(prelaunch("unrestricted_unsafe_host", blocking=blocking))], ["handoff"])
for st in ("termination_unverified", "controller_died", "controller_timeout", "cleanup_incomplete"):
    C.check("%s: handed to reconcile" % st, [c[0] for c in mapped({"status": st, "blocking": None})], ["handoff"])
# (3) approved recovery stays: a worker that ran and failed with every obligation settled is retried
for res in ({"ok": False, "status": "failed", "blocking": [], "exit": {"exit_code": 3}},
            {"ok": False, "status": "failed", "blocking": [], "exit": {"exit_code": 3}, "cleanup": {"complete": True},
             "error": {"code": "timeout", "message": "t"}},
            {"ok": False, "status": "failed", "blocking": []}):
    calls = mapped(res)
    C.check("a failed worker (settled obligations) %s keeps worker_failed_verified, retry on" % (sorted(res),),
            (calls[0][2], calls[0][3]["retry"], elig(retry_class=calls[0][2])[0]), ("worker_failed_verified", True, True))

# ══ 7. AC-5.1: submit checks the whole execution envelope against WF-008A's matrix, before any row ═══════════════════
print("# 7. execution envelope at submit (AC-5.1)")
import sqlite3  # noqa: E402
from forgeworker import policy as WP  # noqa: E402
from forgeworker.errors import WorkerError as _WE  # noqa: E402

TD, AUTO = "trusted_development", "autonomous_isolated"
NPU, CAP = "network_policy_unsupported", "capability_unavailable"
ENV_EXPECT = {   # the AC-5.1 acceptance table; checked below against WF-008A's own MATRIX so the two cannot drift
    (TD, "host", "unrestricted"): None, (TD, "host", "none"): NPU, (TD, "host", "run-local"): NPU,
    (TD, "container", "none"): None, (TD, "container", "run-local"): None, (TD, "container", "unrestricted"): None,
    (AUTO, "host", "unrestricted"): CAP, (AUTO, "host", "none"): NPU, (AUTO, "host", "run-local"): NPU,
    (AUTO, "container", "none"): None, (AUTO, "container", "run-local"): None, (AUTO, "container", "unrestricted"): CAP,
}


def env_code(prof, backend, pol, kinds=("approval", "gate", "harness", "close")):
    try:
        R.check_envelope(prof, {"backend": backend, "network_policy": pol}, list(kinds))
    except SchedError as e:
        assert (e.code, e.detail.get("reason")) == ("harness_unavailable", "envelope_unsupported"), (e.code, e.detail)
        return e.detail["refusal_code"], e.detail
    return None, None


for (prof, backend, pol), want in sorted(ENV_EXPECT.items()):
    got, detail = env_code(prof, backend, pol)
    C.check("envelope %s + %s on %s: %s" % (backend, pol, prof, want or "accepted"), got, want)
    if detail is not None:
        C.check("... structured detail (stage, profile, backend, policy, kind, requested)",
                (detail["stage"], detail["node_profile"], detail["backend"], detail["network_policy"],
                 detail["task_kind"], detail["requested"]),
                ("submit", prof, backend, pol, detail["task_kind"],
                 SV.attempt_network(detail["task_kind"], backend, pol)["requested"]))
    # oracle: the run is refusable iff some launching kind's requested cell is unavailable in WF-008A's MATRIX
    cells = [WP.MATRIX[(backend, SV.attempt_network(k, backend, pol)["requested"])][prof] for k in ("gate", "harness")]
    C.check("... agrees with WF-008A's MATRIX", want, next((c.code for c in cells if c.status == WP.UNAVAILABLE), None))
# a run of gates only is judged on the gate's request (container gates ask `none`, so they are accepted there)
C.check("gate-only container + unrestricted on an autonomous node: the gate asks `none`, accepted",
        env_code(AUTO, "container", "unrestricted", ("gate",))[0], None)
C.check("harness-only container + unrestricted on an autonomous node: refused", env_code(AUTO, "container", "unrestricted",
                                                                                          ("harness",))[0], CAP)
C.check("gate-only host + none: the host gate asks `none`, refused", env_code(TD, "host", "none", ("gate",))[0], NPU)
C.check("approval and close launch nothing, so they are never refused", env_code(TD, "host", "none", ("approval", "close"))[0],
        None)
for bad in ("", "root", None):
    C.check("unknown node profile %r fails closed" % (bad,), env_code(bad, "host", "unrestricted")[0], CAP)


class SpyStub(StubAdapter):
    def __init__(self):
        self.ready_calls = 0

    def readiness(self, ctx=None):
        self.ready_calls += 1
        return _Ready()


def run_rows():
    c = sqlite3.connect(STORE2.location.path, isolation_level=None, timeout=10)
    try:
        return {t: c.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0] for t in ("runs", "tasks", "attempts")}
    finally:
        c.close()


def submit_env(profile, backend, policy, node_profile, adapter):
    _n[0] += 1
    env = {"backend": backend} if policy is None else {"backend": backend, "network_policy": policy}
    return R.submit(STORE2, CFG2, {"schema": R.SCHEMA, "request_id": "e-%d" % _n[0], "repo": SRC, "base": BASE_SHA,
                                   "feature": "specs/0001-demo", "objective": "x", "acceptance": ["AC-1"],
                                   "profile": profile, "rigor": "production" if profile == "native" else "mvp",
                                   "declared_risk": "low", "harness": {"adapter": "fake"}, "scope": {"paths": ["src/**"]},
                                   "envelope": env}, ME, {"fake": adapter},
                    spec_reader=R.git_blob_reader(os.path.join(SRC, ".git")), node_profile=node_profile)


for profile in ("native", "full"):
    for backend, pol, prof, code in (("host", "none", TD, NPU), ("host", None, TD, NPU), ("host", "run-local", TD, NPU),
                                     ("container", "unrestricted", AUTO, CAP), ("host", "unrestricted", AUTO, CAP)):
        if profile == "native" and backend == "container":
            continue                                      # D-NATCONT-1 refuses it first (section below)
        spy, before = SpyStub(), run_rows()
        rep = submit_env(profile, backend, pol, prof, spy)
        label = "submit %s %s+%s on %s" % (profile, backend, pol or "(default none)", prof)
        C.check("%s: refused harness_unavailable / envelope_unsupported carrying WF-008A's code" % label,
                (rep.get("ok"), rep.get("error"), rep["detail"].get("reason"), rep["detail"].get("refusal_code")),
                (False, "harness_unavailable", "envelope_unsupported", code))
        C.check("%s: no run, task or attempt row" % label, run_rows(), before)
        C.check("%s: no readiness probe (credential resolution)" % label, spy.ready_calls, 0)
    for backend, pol in (("host", "unrestricted"), ("container", "none"), ("container", "run-local"),
                         ("container", "unrestricted")):
        if profile == "native" and backend == "container":
            continue
        spy = SpyStub()
        rep = submit_env(profile, backend, pol, TD, spy)
        C.check("submit %s %s+%s on a trusted-development node: accepted" % (profile, backend, pol), rep.get("ok"), True)
        C.check("... after its readiness check ran", spy.ready_calls, 1)

# ══ D-NATCONT-1 (AC-5.1, AC-2.2): native on the container backend is refused at submit, before anything is touched ═══════
fetches = []
for pol in ("none", "run-local", "unrestricted", None):
    for prof in (TD, AUTO, None):          # None: no node record - the check needs none, it runs from the request alone
        spy, before = SpyStub(), run_rows()
        _n[0] += 1
        rep = R.submit(STORE2, CFG2, {"schema": R.SCHEMA, "request_id": "nc-%d" % _n[0], "repo": SRC, "base": BASE_SHA,
                                      "feature": "specs/0001-demo", "objective": "x", "acceptance": ["AC-1"],
                                      "profile": "native", "rigor": "production", "declared_risk": "low",
                                      "harness": {"adapter": "fake"}, "scope": {"paths": ["src/**"]},
                                      "envelope": {"backend": "container"} if pol is None else
                                      {"backend": "container", "network_policy": pol}},
                       ME, {"fake": spy}, spec_reader=lambda *a: fetches.append(("spec", a)),
                       fetch_base=lambda *a, **k: fetches.append(("fetch", a, k)), node_profile=prof)
        label = "submit native container+%s on %s" % (pol or "(default)", prof)
        C.check("%s: refused verification_unavailable / native_history_unavailable, journaled" % label,
                (rep.get("ok"), rep.get("error"), (rep.get("detail") or {}).get("reason"),
                 (rep.get("detail") or {}).get("backend"), rep.get("journaled")),
                (False, "verification_unavailable", "native_history_unavailable", "container", True))
        C.check("%s: no run, task or attempt row; no readiness probe (credential resolution)" % label,
                (run_rows(), spy.ready_calls), (before, 0))
C.check("D-NATCONT-1: no base was fetched and no spec was read for a refused native container request (no resource)",
        fetches, [])
for prof in (TD,):
    spy = SpyStub()
    rep = submit_env("full", "container", "none", prof, spy)
    C.check("D-NATCONT-1 is native-only: full on container + none is still accepted", rep.get("ok"), True)
    spy = SpyStub()
    rep = submit_env("native", "host", "unrestricted", prof, spy)
    C.check("D-NATCONT-1 is container-only: native on host + unrestricted is still accepted", rep.get("ok"), True)
C.check("D-NATCONT-1/I13: the supported backends are named in one place; container only behind the trusted verifier",
        (R.NATIVE_HISTORY_BACKENDS, R.VERIFIED_HISTORY_BACKENDS), (("host", "container"), ("container",)))
# I13: native on container is accepted exactly where the trusted history verifier is usable (published pin, configured image)
import dataclasses  # noqa: E402
from forgesched import historyverify as HVM  # noqa: E402
_PIN = HVM.HISTORY_VERIFIER_IMAGE
_UNPUB = dict(_PIN, repository=None, manifest_digest=None, image_id=None, gate_runtime_sha256=None)   # the shipped pin is published
_PUB = dict(_PIN, repository="ghcr.io/example/wellforge-history-verifier", manifest_digest="sha256:" + "c3" * 32,
            image_id="sha256:" + "b2" * 32, gate_runtime_sha256="d4" * 32)
_HVC = {"runtime_id": "rt-1", "image": {"image_id": "sha256:" + "a1" * 32},
        "history_verifier_image": {"image_id": "sha256:" + "b2" * 32}}
for label, pin, container, want in (
        ("the pin unpublished, the verifier configured", _UNPUB, _HVC, "history_verifier_unpublished"),
        ("the pin published, no verifier configured", _PUB, dict(_HVC, history_verifier_image=None), "history_verifier_not_configured"),
        ("the pin published, another verifier image configured", _PUB,
         dict(_HVC, history_verifier_image={"image_id": "sha256:" + "e5" * 32}), "history_verifier_not_configured"),
        ("the pin published and the pinned verifier configured", _PUB, _HVC, None)):
    HVM.HISTORY_VERIFIER_IMAGE = pin
    try:
        cfg = dataclasses.replace(CFG2, container={k: v for k, v in container.items() if v is not None})
        C.check("I13: %s -> %s" % (label, want or "usable"), R.native_history_verifier(cfg), want)
        rq = {"profile": "native", "envelope": {"backend": "container"}}
        try:
            R.check_native_history(rq, cfg)
            got = None
        except Exception as e:  # noqa: BLE001
            got = (e.code, e.detail.get("reason"), e.detail.get("verifier"))
        C.check("I13: %s: submit's check %s" % (label, "refuses, naming why" if want else "accepts"), got,
                ("verification_unavailable", "native_history_unavailable", want) if want else None)
    finally:
        HVM.HISTORY_VERIFIER_IMAGE = _PIN
C.check("I13: the full profile on container never needs the verifier", R.check_native_history(
    {"profile": "full", "envelope": {"backend": "container"}}, CFG2), None)

# with no injected profile, submit reads the node record; this state has none, so it refuses rather than assume a profile
spy, before = SpyStub(), run_rows()
rep = submit_env("native", "host", "unrestricted", None, spy)
C.check("no readable node record: refused node_unavailable, nothing written, no readiness probe",
        (rep.get("error"), run_rows() == before, spy.ready_calls), ("node_unavailable", True, 0))

# defense in depth: a request that bypassed submit (stored request rewritten to host + none) is still refused by WF-008A
# at dispatch, at the matrix step that sends nothing (negotiate's first step)
nat = submit2("native", "host", "unrestricted")


class _Node:
    profile = TD


for ref in ("prepare", "execute"):
    req, a = request_for(nat, ref, envelope_policy="none")
    try:
        WP.negotiate(_Node(), WP.Request(backend=req.backend, network_policy=req.network_policy, trusted_host=True))
        got = None
    except _WE as e:
        got = e.code
    C.check("dispatch: a bypassed host + none %s attempt is refused by WF-008A negotiate" % ref, (req.network_policy, got),
            ("none", NPU))

STORE2.close()
STORE.close()
shutil.rmtree(ROOT, ignore_errors=True)
C.done()
