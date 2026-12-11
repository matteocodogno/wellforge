"""Accounting (plan §12, AC-11.1-11.4): per-turn deltas from cumulative usage snapshots, run totals and the budget.

The store keeps what the harness reported: one cumulative snapshot per (attempt, session, model) report, append-only
(`usage_snapshots`). Everything here is derived from those rows and is pure: no store, no clock.

* **Per-turn deltas.** A snapshot's delta is it minus the previous snapshot of the same (session, model), across
  attempts (a resumed session continues in a later attempt). The arithmetic is the execution-adapter contract's
  `usage_delta` (injected: the shipped plugin names no adapter package), which knows `cumulative_across_resume`, so a
  resumed turn is counted once. A run total is the sum of deltas, never the sum of cumulative values.
* **Scopes apart.** Main session, subagents and `unknown` are totalled separately.
* **Cost kinds apart.** `estimate` (list price) and `actual` (billed) are never added together. Included personal
  usage (`billing="included"`, a login credential) has `actual = null` with the reason `included_usage_unmetered`.
* **Missing telemetry** stays null with its reason; a missing figure is never 0.
* **Budget.** What remains of a run's ceilings is the ceiling minus the larger of the estimate and actual spend (they
  are compared, never summed) and minus the input+output tokens of the deltas. With a ceiling but no way to compute
  deltas (no `usage_delta`), the spend is unknown and the remaining budget is reported as 0: dispatch is refused
  rather than run blind (AC-11.3).
"""
from __future__ import annotations

FIGURES = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
STORE_FIGURES = {"input_tokens": "input", "output_tokens": "output", "cache_read_tokens": "cache_read",
                 "cache_write_tokens": "cache_write"}
SCOPES = ("main", "subagent", "unknown")
INCLUDED_REASON = "included_usage_unmetered"
NO_DELTA_REASON = "usage_delta_unavailable"


def snapshot_of_row(row):
    """A `usage_snapshots` row as the contract's snapshot dict (`input_tokens`, ..., `cost_usd`, `cost_kind`)."""
    snap = {"session_id": row.get("session_id"), "model": row.get("model"), "scope": row.get("scope") or "unknown",
            "cost_kind": row.get("cost_kind"), "cost_usd": row.get("cost_usd"),
            "cumulative_across_resume": bool(row.get("cumulative_across_resume"))}
    for f, col in STORE_FIGURES.items():
        snap[f] = row.get(col)
    return snap


def run_rows(view):
    """Every usage row of a run view in the order it was observed: attempt creation order, then row order. Attempts
    created at the same instant keep the run's task order and, within a task, their `seq` (a resumed session's later
    attempt must come after the earlier one, or its delta is taken backwards); never a random id."""
    out = []
    attempts = []
    for ti, t in enumerate(view.get("tasks") or []):
        for a in t.get("attempts") or []:
            attempts.append(((a.get("created_at") or "", ti, a.get("seq") or 0), a))
    attempts.sort(key=lambda x: x[0])
    for _k, a in attempts:
        for r in a.get("usage") or []:
            out.append(dict(r, attempt_id=a.get("attempt_id")))
    return out


def per_turn_deltas(rows, usage_delta):
    """[(row, delta or None, note)] in order. A row with no session or model (missing telemetry) has no delta and
    keeps its `missing_reason`; `usage_delta` None means no delta can be computed."""
    out, last = [], {}
    for row in rows:
        if usage_delta is None:
            out.append((row, None, NO_DELTA_REASON))
            continue
        key = (row.get("session_id"), row.get("model"))
        if key[0] is None or key[1] is None:
            out.append((row, None, row.get("missing_reason") or "not_reported"))
            continue
        prev = last.get(key)
        cur = snapshot_of_row(row)
        resumed = prev is not None and prev[0].get("attempt_id") != row.get("attempt_id")
        delta = usage_delta(None if prev is None else prev[1], cur, resumed=resumed)
        last[key] = (row, cur)
        out.append((row, delta, row.get("missing_reason")))
    return out


def _add(a, b):
    if b is None:
        return a
    return b if a is None else a + b


def totals(deltas, *, billing="metered"):
    """{"scopes": {scope: {figure: sum or None, "cost": {"estimate": x, "actual": y}, "missing": [...]}},
        "tokens": input+output over every scope (None when nothing was reported), "cost": {"estimate", "actual"},
        "actual_reason": None | "included_usage_unmetered"}. Estimate and actual are never added together."""
    scopes = {s: {f: None for f in FIGURES} for s in SCOPES}
    for s in SCOPES:
        scopes[s]["cost"] = {"estimate": None, "actual": None}
        scopes[s]["missing"] = []
    for row, d, note in deltas:
        scope = (d or {}).get("scope") or row.get("scope") or "unknown"
        if scope not in scopes:
            scope = "unknown"
        bucket = scopes[scope]
        if d is None:
            if note and note not in bucket["missing"]:
                bucket["missing"].append(note)
            continue
        for f in FIGURES:
            bucket[f] = _add(bucket[f], d.get(f))
        kind = d.get("cost_kind")
        if kind in ("estimate", "actual") and d.get("cost_usd") is not None:
            bucket["cost"][kind] = _add(bucket["cost"][kind], d["cost_usd"])
        for n in d.get("notes") or ():
            if n not in bucket["missing"]:
                bucket["missing"].append(n)
    tokens = None
    cost = {"estimate": None, "actual": None}
    for s in SCOPES:
        for f in ("input_tokens", "output_tokens"):
            tokens = _add(tokens, scopes[s][f])
        for k in cost:
            cost[k] = _add(cost[k], scopes[s]["cost"][k])
    reason = None
    if billing == "included":
        cost["actual"] = None
        for s in SCOPES:
            scopes[s]["cost"]["actual"] = None
        reason = INCLUDED_REASON
    return {"scopes": scopes, "tokens": tokens, "cost": cost, "actual_reason": reason}


def spent_cost(tot):
    """The larger of the estimate and actual spend (compared, never summed); None when neither is known."""
    vals = [v for v in (tot["cost"]["estimate"], tot["cost"]["actual"]) if v is not None]
    return max(vals) if vals else None


def remaining(budget, tot, *, now_s=None, deadline_s=None, deltas_available=True):
    """{"cost_usd", "tokens", "seconds"}: what remains of each ceiling (None where there is no ceiling)."""
    budget = budget or {}
    out = {"cost_usd": None, "tokens": None, "seconds": None}
    ceiling = budget.get("cost_ceiling_usd")
    if ceiling is not None:
        spent = spent_cost(tot) if deltas_available else None
        out["cost_usd"] = 0.0 if not deltas_available else ceiling - (spent or 0.0)
    tceil = budget.get("token_ceiling")
    if tceil is not None:
        out["tokens"] = 0 if not deltas_available else tceil - (tot["tokens"] or 0)
    if deadline_s is not None and now_s is not None:
        out["seconds"] = deadline_s - now_s
    return out
