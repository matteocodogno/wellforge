"""A compiled plan -> the run's tasks, edges and task specs (plan §6, §17 R6), with the executability check.

`build_tasks` is pure: it reads the plan, the profile, the validated request and the adapter's
`capabilities()`, and either returns what submit writes or raises `plan_not_executable` listing every
missing item. Submit calls it before any row exists, so a plan the adapter cannot run leaves nothing.

* **full** - one task per `steps[]`. A `human-gate` step is an `approval` task; a `stage` step is a
  `harness` task with `procedure = procedure.command` (the step whose `kind` is `close` is the `close`
  task). Every `after` entry is a `start` edge. Every `gates[].produced_by` that names no step becomes
  one synthetic gate task `gate:<producer>` (procedure `<producer>`), started after the steps `close`
  starts after, with a `completion` edge into `close` (R6). Executable only when every stage command
  and every synthetic producer is an adapter procedure at level `native` or `emulated`.
* **native** - the native plan's step ids are mapped one by one (`NATIVE_STEPS`); an id the table does
  not know is not executable. `execute` and `review` are harness procedures (`native-execute`,
  `native-review`) and must be adapter procedures; `prepare` and `verify` are gate attempts that run
  `native-gate.py` itself (not adapter procedures); `spec-approval` is an approval; `close` the runner's.
"""
from __future__ import annotations

from collections import namedtuple

from . import SchedError

EXECUTABLE_LEVELS = ("native", "emulated")
HARNESS_RETRY = ["harness_transient", "worker_failed_verified", "timeout_verified"]
GATE_RETRY = ["worker_failed_verified", "timeout_verified"]
SYNTHETIC_PREFIX = "gate:"

# native plan step id -> (task kind, procedure, needs an adapter procedure)
NATIVE_STEPS = {
    "prepare": ("gate", "prepare", False),
    "spec-approval": ("approval", None, False),
    "execute": ("harness", "native-execute", True),
    "review": ("harness", "native-review", True),
    "verify": ("gate", "verify", False),
    "close": ("close", None, False),
}

Built = namedtuple("Built", "tasks edges specs approvals order")
# tasks: [(ref, ref_kind)] in plan order; edges: [(task_ref, prereq_ref, kind)];
# specs: {ref: {kind, procedure, footprint, retry_class, max_attempts}}; approvals: [ref];
# order: {ref: dispatch-order index} (plan dag.order; a synthetic gate sorts with close)


def _executable(caps, procedure):
    procs = (caps or {}).get("procedures") or {}
    return isinstance(procs, dict) and procs.get(procedure) in EXECUTABLE_LEVELS


def footprint_of(request):
    scope = request.get("scope") or {}
    return {"paths": list(scope.get("paths") or []), "resources": list(scope.get("resources") or [])}


def _spec(kind, procedure, request):
    attempts = request["budgets"]["max_attempts"] if kind in ("harness", "gate") else 1
    retry = HARNESS_RETRY if kind == "harness" else GATE_RETRY if kind == "gate" else []
    return {"kind": kind, "procedure": procedure, "footprint": footprint_of(request),
            "retry_class": list(retry), "max_attempts": attempts}


def order_index(plan, ref):
    """The dispatch-order index of a task ref in the plan's `dag.order` (a synthetic gate sorts with close)."""
    order = list(((plan or {}).get("dag") or {}).get("order") or [])
    if ref in order:
        return order.index(ref)
    if ref.startswith(SYNTHETIC_PREFIX) and "close" in order:
        return order.index("close")
    return len(order)


def build_tasks(plan, profile, request, adapter_caps):
    """-> `Built`, or `SchedError("plan_not_executable", ..., {"missing": [...]})` naming every missing item."""
    if profile not in ("full", "native"):
        raise ValueError("profile must be full or native")
    steps = plan.get("steps") or []
    ids = [s["id"] for s in steps]
    tasks, edges, specs, approvals, missing = [], [], {}, [], []
    for s in steps:
        sid = s["id"]
        if profile == "native":
            entry = NATIVE_STEPS.get(sid)
            if entry is None:
                missing.append({"step": sid, "reason": "native step unknown to the runner"})
                continue
            kind, proc, needs = entry
            if needs and not _executable(adapter_caps, proc):
                missing.append({"step": sid, "procedure": proc, "reason": "adapter procedure unavailable"})
        else:
            stype = s.get("type")
            if stype == "human-gate":
                kind, proc = "approval", None
            elif stype == "stage":
                proc = ((s.get("procedure") or {}).get("command"))
                kind = "close" if s.get("kind") == "close" else "harness"
                if not isinstance(proc, str) or not _executable(adapter_caps, proc):
                    missing.append({"step": sid, "procedure": proc, "reason": "adapter procedure unavailable"})
            else:
                missing.append({"step": sid, "reason": "step type %r is not executable" % (stype,)})
                continue
        tasks.append((sid, "step"))
        specs[sid] = _spec(kind, proc, request)
        if kind == "approval":
            approvals.append(sid)
        for prereq in s.get("after") or []:
            edges.append((sid, prereq, "start"))
    if profile == "full":
        producers = []
        for g in plan.get("gates") or []:
            p = g.get("produced_by")
            if isinstance(p, str) and p not in ids and p not in producers:
                producers.append(p)
            elif not isinstance(p, str):
                missing.append({"gate": g.get("id"), "reason": "gate producer cannot be resolved"})
        close_after = next((list(s.get("after") or []) for s in steps if s["id"] == "close"), None)
        for p in producers:
            ref = SYNTHETIC_PREFIX + p
            if not _executable(adapter_caps, p):
                missing.append({"gate_producer": p, "task": ref, "reason": "adapter procedure unavailable"})
            if close_after is None:
                missing.append({"gate_producer": p, "task": ref, "reason": "the plan has no close step to gate"})
                continue
            tasks.append((ref, "task"))
            specs[ref] = _spec("gate", p, request)
            for prereq in close_after:
                edges.append((ref, prereq, "start"))
            edges.append(("close", ref, "completion"))
    if missing:
        raise SchedError("plan_not_executable", "%d plan item(s) cannot be executed by adapter %s"
                         % (len(missing), request["harness"]["adapter"]),
                         {"missing": missing, "profile": profile, "adapter": request["harness"]["adapter"]})
    known = {r for r, _ in tasks}
    for t, p, _k in edges:
        if t not in known or p not in known:
            raise SchedError("plan_not_executable", "edge %s <- %s names an unknown task" % (t, p),
                             {"missing": [{"edge": [t, p], "reason": "unknown task"}]})
    return Built(tasks, edges, specs, approvals, {r: order_index(plan, r) for r, _ in tasks})
