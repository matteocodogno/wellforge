"""Pure scheduling functions (plan §6, §11, §17 R4/R9). No I/O, no clock, no store: every input is an argument.

* `globs_overlap(a, b)` / `footprints_overlap(a, b)` - conservative footprint conflicts (R9, AC-3.3);
* `eligible(task, run, now, budget_ok)` - a task's own eligibility, bounds and footprints aside;
* `ready_set(views, live, bounds, ...)` - the ordered dispatch list, bounds and footprints applied (AC-3.1, 3.4);
* `completion_state(task, tasks_by_id)` / `completion_blocked` - the `completion` edge rule (AC-3.2);
* `retry_eligible(...)` - the retry predicate (plan §11, AC-6.2/6.3), pure and mutation-tested: every condition
  must hold, and the first that does not is the reason;
* `budget_allows(remaining, minimum)` - the pre-dispatch budget rule (AC-11.3): a soft ceiling refuses dispatch once
  what remains is below the minimum one attempt needs.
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
    `stale` one is history once a newer one is granted). An approval task with no approval row yet is not
    granted: its approval opens when it becomes reachable (request.open_reachable_approvals)."""
    aps = task.get("approvals") or []
    if not aps:
        return (task.get("spec") or {}).get("kind") != "approval"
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
    if (task.get("spec") or {}).get("kind") == "close" and completion_blocked(task, by_id):
        # the close task has no work of its own to overlap with: it is offered only once every completion
        # prerequisite (a `gate:<producer>`, R6) succeeded - otherwise it would hold the run's footprint and starve
        # the very gate it waits for
        return False, "completion_prerequisite"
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


# ── retry (R4a; plan §11; AC-6.1-6.3) ─────────────────────────────────────────────────────────
RETRYABLE_CLASSES = frozenset({"harness_transient", "worker_failed_verified", "timeout_verified"})
# never retried, whatever else holds (AC-6.3, plan §11): listed so a reason names them explicitly
NEVER_RETRY_CLASSES = frozenset({"authorization_refused", "credential_unavailable", "harness_unavailable",
                                 "policy_violation", "plan_not_executable", "resume_failed",
                                 "egress_enforcement_lost"})       # WF-008C I11: a lost enforcement plane is never retried
TERMINAL_ATTEMPTS = frozenset({"succeeded", "failed", "cancelled", "abandoned", "lost"})
LOST_ATTEMPTS = frozenset({"lost", "abandoned"})
UNSETTLED_EFFECTS = frozenset({"intended", "unknown"})
BUDGET_DIMENSIONS = ("cost_usd", "tokens", "seconds")


def budget_allows(remaining, minimum):
    """True when, for every dimension that has a ceiling (`remaining[d]` not None), what remains is at least the
    minimum one attempt needs (`minimum[d]`, default 0). No ceiling at all is True; a malformed figure is False."""
    remaining = remaining or {}
    minimum = minimum or {}
    for dim in BUDGET_DIMENSIONS:
        left = remaining.get(dim)
        if left is None:
            continue
        if isinstance(left, bool) or not isinstance(left, (int, float)):
            return False
        if left < (minimum.get(dim) or 0):
            return False
    return True


def retry_eligible(*, retry_class, attempt_state, reconciled, effects, effect_scope, reached_running, attempts,
                   max_attempts, remaining_budget, min_attempt_budget, allowed_classes=None):
    """(eligible, reason) for one more attempt of a task whose last attempt ended (plan §11). Pure: every input is
    an argument. ALL of these must hold; the first that does not is the reason:

    1. `retry_class` is one of `RETRYABLE_CLASSES` (and of the task's own `allowed_classes`, when given);
    2. the last attempt is terminal, and a `lost` / `abandoned` one has a reconcile record (`reconciled`);
    3. no effect (of any attempt of the task) is `intended` or `unknown`, and every `done` one is `repeatable`;
    4. `effect_scope == "workspace"`, or the attempt never reached `running`;
    5. `attempts < max_attempts`;
    6. the remaining budget covers one attempt (`budget_allows`)."""
    if retry_class in NEVER_RETRY_CLASSES:
        return False, "class_never_retried:%s" % retry_class
    if retry_class not in RETRYABLE_CLASSES:
        return False, "class_not_retryable:%s" % (retry_class,)
    if allowed_classes is not None and retry_class not in allowed_classes:
        return False, "class_not_allowed_for_task:%s" % retry_class
    if attempt_state not in TERMINAL_ATTEMPTS:
        return False, "attempt_not_terminal:%s" % (attempt_state,)
    if attempt_state in LOST_ATTEMPTS and not reconciled:
        return False, "reconcile_record_missing"
    for e in effects or ():
        state = (e or {}).get("state")
        if state in UNSETTLED_EFFECTS:
            return False, "effect_unsettled:%s" % ((e or {}).get("effect_id"),)
        if state == "done" and (e or {}).get("repeatable") is not True:
            return False, "effect_not_repeatable:%s" % ((e or {}).get("effect_id"),)
    if effect_scope != "workspace" and reached_running:
        return False, "effect_scope_external"
    if isinstance(attempts, bool) or not isinstance(attempts, int) or isinstance(max_attempts, bool) \
            or not isinstance(max_attempts, int) or attempts >= max_attempts:
        return False, "attempts_exhausted"
    if not budget_allows(remaining_budget, min_attempt_budget):
        return False, "budget_exhausted"
    return True, "retry:%s" % retry_class


def no_retry_context(**_kw):
    """The scheduler's default prior-attempt hook when nothing gathered the retry inputs: never re-dispatch (R4a).
    The runner wires `Supervisor.retry_verdict`, which reads the inputs from the store and calls `retry_eligible`."""
    return False, "retry_context_unavailable"
