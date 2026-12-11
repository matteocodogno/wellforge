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
         "plan_not_executable", "resume_failed"]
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


ADAPTERS = {"fake": StubAdapter()}
_n = [0]


def submit():
    _n[0] += 1
    rep = R.submit(STORE, CFG, {"schema": R.SCHEMA, "request_id": "s-%d" % _n[0], "repo": SRC, "base": BASE_SHA,
                                "feature": "specs/0001-demo", "objective": "x", "acceptance": ["AC-1"],
                                "profile": "native", "rigor": "production", "declared_risk": "low",
                                "harness": {"adapter": "fake"}, "scope": {"paths": ["src/**"]},
                                "envelope": {"backend": "host"}},
                   ME, ADAPTERS, spec_reader=R.git_blob_reader(os.path.join(SRC, ".git")))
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

STORE.close()
shutil.rmtree(ROOT, ignore_errors=True)
C.done()
