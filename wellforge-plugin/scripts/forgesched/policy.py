"""Pure scheduling functions (plan §6, §11, §17 R4/R9). No I/O, no clock, no store: every input is an argument.

* `globs_overlap(a, b)` / `footprints_overlap(a, b)` - conservative footprint conflicts (R9, AC-3.3);
* `eligible(task, run, now, budget_ok)` - a task's own eligibility, bounds and footprints aside;
* `ready_set(views, live, bounds, ...)` - the ordered dispatch list, bounds and footprints applied (AC-3.1, 3.4);
* `completion_state(task, tasks_by_id)` / `completion_blocked` - the `completion` edge rule (AC-3.2);
* `retry_eligible(...)` - the retry predicate. **T8 implements it**; until then this stub answers no, so a
  task with a prior attempt is never re-dispatched by default (R4a).
"""
from __future__ import annotations

GLOB_META = frozenset("*?[]{}")
RUNNABLE = ("pending", "ready")
FAILED_PREREQ = ("failed", "cancelled")


# ── footprints (R9) ────────────────────────────────────────────────────────────────────────────
def _literal_prefix(glob):
    """The path segments before the first segment holding a glob metacharacter, case-folded (a
    case-insensitive file system makes `Src` and `src` one place), or None when the glob is unusable."""
    if not isinstance(glob, str) or not glob or "\0" in glob:
        return None
    g = glob.replace("\\", "/")
    while g.startswith("./"):
        g = g[2:]
    if g.startswith("/"):
        return None
    segs = [s for s in g.split("/") if s not in ("", ".")]
    if not segs or ".." in segs:
        return None
    out = []
    for s in segs:
        if any(ch in GLOB_META for ch in s):
            break
        out.append(s.casefold())
    return out


def globs_overlap(a, b):
    """True unless the two globs' literal prefixes (path segments up to the first glob metacharacter) are
    provably disjoint, i.e. differ at some segment both have. Conservative: an unusable glob overlaps all."""
    pa, pb = _literal_prefix(a), _literal_prefix(b)
    if pa is None or pb is None:
        return True
    return all(x == y for x, y in zip(pa, pb))


def _footprint_parts(fp):
    """(paths, resources) or None when the footprint is empty or unknown (then it is exclusive)."""
    if not isinstance(fp, dict):
        return None
    paths, res = fp.get("paths"), fp.get("resources", [])
    if not isinstance(paths, list) or not isinstance(res, list):
        return None
    if not all(isinstance(p, str) for p in paths) or not all(isinstance(r, str) for r in res):
        return None
    if not paths and not res:
        return None
    return paths, res


def footprints_overlap(a, b):
    """Two footprints conflict when either is empty or unknown, they share a resource name, or any pair of
    their path globs overlaps."""
    pa, pb = _footprint_parts(a), _footprint_parts(b)
    if pa is None or pb is None:
        return True
    if set(pa[1]) & set(pb[1]):
        return True
    return any(globs_overlap(x, y) for x in pa[0] for y in pb[0])


# ── completion edges (AC-3.2) ──────────────────────────────────────────────────────────────────
def completion_state(task, tasks_by_id):
    """`clear` (every completion prerequisite succeeded), `pending` (one has not finished yet) or
    `incomplete` (one failed or was cancelled: the dependent cannot be accepted)."""
    state = "clear"
    for e in task.get("edges") or []:
        if e.get("kind") != "completion":
            continue
        p = (tasks_by_id.get(e.get("prereq_task_id")) or {}).get("state")
        if p in FAILED_PREREQ:
            return "incomplete"
        if p != "succeeded":
            state = "pending"
    return state


def completion_blocked(task, tasks_by_id):
    """A dependent may start before its completion prerequisites; its delivery stays pending until they
    succeed. True while that is not yet so."""
    return completion_state(task, tasks_by_id) != "clear"


# ── eligibility ────────────────────────────────────────────────────────────────────────────────
def start_clear(task, tasks_by_id):
    return all((tasks_by_id.get(e.get("prereq_task_id")) or {}).get("state") == "succeeded"
               for e in task.get("edges") or [] if e.get("kind") == "start")


def approvals_granted(task):
    """Every approval on the task is granted: none is pending or rejected, and the latest is granted (a
    `stale` one is history once a newer one is granted)."""
    aps = task.get("approvals") or []
    if not aps:
        return True
    if any(a.get("state") in ("pending", "rejected") for a in aps):
        return False
    return aps[-1].get("state") == "granted"


def budget_remains(run, now, budget_ok=None):
    b = run.get("budget") or {}
    deadline = b.get("run_deadline_utc")
    if deadline is not None and not (isinstance(now, str) and now < deadline):
        return False
    return True if budget_ok is None else bool(budget_ok(run))


def eligible(task, run, now, budget_ok=None):
    """(ok, reason) for one task of a run view, bounds and footprints aside."""
    if run.get("state") != "open":
        return False, "run_not_open"
    if task.get("state") not in RUNNABLE:
        return False, "task_not_ready"
    by_id = {t["task_id"]: t for t in run.get("tasks") or []}
    if not start_clear(task, by_id):
        return False, "start_prerequisite"
    if not approvals_granted(task):
        return False, "approval"
    if not budget_remains(run, now, budget_ok):
        return False, "budget"
    return True, None


def _footprint(task):
    return (task.get("spec") or {}).get("footprint") if "spec" in task else task.get("footprint")


def order_key(run, task):
    order = run.get("dag_order") or []
    idx = order.index(task["ref"]) if task["ref"] in order else \
        (order.index("close") if task["ref"].startswith("gate:") and "close" in order else len(order))
    return (run.get("created_at") or "", run.get("run_id") or "", idx, task["ref"])


def ready_set(views, live, bounds, *, now=None, budget_ok=None, inflight=()):
    """The tasks to dispatch now, in order: run `created_at`, then plan `dag.order`, then task ref.

    `views`: run views (`Store.run_view` plus `dag_order`), one dict or a list. `live`: live attempts
    (`Store.live_attempts()`: `run_id`, `task_id`, `footprint`). `bounds`: `{"node": n, "run": m}`.
    `inflight`: tasks already handed to dispatch and not yet claimed (`run_id`, `task_id`, `footprint`).
    A task is taken only while the node and its run have slack and its footprint overlaps no live,
    in-flight or already-taken task's footprint (an empty footprint is exclusive)."""
    if isinstance(views, dict):
        views = [views]
    busy = [{"run_id": a.get("run_id"), "task_id": a.get("task_id"), "footprint": _footprint(a)}
            for a in list(live or []) + list(inflight or [])]
    busy_ids = {b["task_id"] for b in busy}
    node_cap = int(bounds.get("node", 2))
    run_cap = int(bounds.get("run", node_cap))
    cands = []
    for run in views:
        for t in run.get("tasks") or []:
            if t["task_id"] in busy_ids:
                continue
            ok, _why = eligible(t, run, now, budget_ok)
            if ok:
                cands.append((order_key(run, t), run, t))
    cands.sort(key=lambda c: c[0])
    out = []
    for _key, run, t in cands:
        if len(busy) >= node_cap:
            break
        if sum(1 for b in busy if b["run_id"] == run["run_id"]) >= run_cap:
            continue
        fp = _footprint(t)
        if any(footprints_overlap(fp, b["footprint"]) for b in busy):
            continue
        busy.append({"run_id": run["run_id"], "task_id": t["task_id"], "footprint": fp})
        out.append(dict(t, run_id=run["run_id"]))
    return out


# ── retry (R4a; T8) ────────────────────────────────────────────────────────────────────────────
def retry_eligible(*_args, **_kwargs):
    """STUB until T8: `(False, reason)` - a task with a prior attempt is not re-dispatched. T8 replaces this
    with the plan §11 predicate (failure class, reconcile record, effects known, effect scope, attempt
    count, remaining budget)."""
    return False, "retry_policy_not_implemented"
