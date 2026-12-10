#!/usr/bin/env python3
"""WellForge run-report — summarize agent run traces (.forge/runs/) with cost estimates.

  run-report.py [--runs-dir .forge/runs] [--feature NNN-slug] [--pricing <model-pricing.yml>]
                [--json]

Reads the semantic run traces (wellforge-run/v1..v3) the workflow commands write, joins the
best-effort token events (.events.jsonl) by each run's [started, finished] window, and
prints per-run agents/verdicts/drift + an estimated cost. Token/cost are ESTIMATES (see
skills/observability "Honest limits"); the who/what/verdict/drift parts are exact.

Pure-stdlib except pyyaml for pricing (optional — degrades to no cost if absent).
"""
import argparse
import glob
import json
import os
import sys
from datetime import datetime

# Every trace schema this tool understands. Add, never replace: a reader that stops
# accepting an old version turns an archive into a gap.
ACCEPTED_SCHEMAS = ("wellforge-run/v1", "wellforge-run/v2", "wellforge-run/v3")


# There is exactly ONE pricing table: config/model-pricing.yml. This script used to carry
# an embedded copy "kept in sync" by comment — both drifted years stale (opus 15/75, haiku
# 0.80/4.00) and nothing caught it, because a wrong cost estimate still prints a number.
# A duplicated constant with a sync comment is a drift trap; if the table can't be read we
# report no cost, which is honest, instead of a confident wrong one.
def load_pricing(path):
    if not path or not os.path.exists(path):
        print(f"note: pricing table not found at {path} — cost not estimated", file=sys.stderr)
        return None
    try:
        import yaml
    except ImportError:
        # stderr, never stdout — --json output must stay pure JSON
        print("note: pyyaml unavailable — cost not estimated (pip install pyyaml)", file=sys.stderr)
        return None
    try:
        return yaml.safe_load(open(path))
    except Exception as e:  # noqa: BLE001
        print(f"note: pricing table unreadable ({e}) — cost not estimated", file=sys.stderr)
        return None


def price_for(model, pricing):
    """Longest key first, so `claude-sonnet-5` beats `sonnet` — the generations differ."""
    if not pricing:
        return None, False
    models = pricing.get("models", {})
    m = (model or "").lower()
    for key in sorted(models, key=len, reverse=True):
        if key.lower() in m:
            return models[key], True
    return pricing.get("default"), False


def _event_lines(runs_dir):
    path = os.path.join(runs_dir, ".events.jsonl")
    if not os.path.exists(path):
        return
    for line in open(path):
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(e, dict):
            yield e


# `.events.jsonl` carries two kinds of line: token events from the SubagentStop hook (no
# `event` key on the oldest ones, `subagent_stop` since) and `session_start` markers from the
# SessionStart hook. Only the first kind is a token event; counting a session marker as one
# would turn a run with no token data into a "measured" run that cost $0.
TOKEN_EVENTS = (None, "subagent_stop")


def load_events(runs_dir):
    return [e for e in _event_lines(runs_dir) if e.get("event") in TOKEN_EVENTS]


def load_sessions(runs_dir):
    """Every Claude Code session id this project has seen: the SessionStart markers, plus
    the session ids the SubagentStop hook recorded (older traces have only those)."""
    return sorted({e["session_id"] for e in _event_lines(runs_dir)
                   if isinstance(e.get("session_id"), str) and e["session_id"]})


# ── Measured cost: Claude Code's own per-request cost, exported over OpenTelemetry ──────
# otel-sink.py writes one file per session; run-report reads only the sessions this project
# recorded, so another project's spend on the same machine never lands here.
def otel_spool():
    if os.environ.get("WF_OTEL_SPOOL"):
        return os.environ["WF_OTEL_SPOOL"]
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "wellforge", "otel")


def load_otel(spool, session_ids):
    """`api_request` records for the given sessions, de-duplicated by request id (an
    exporter retry re-sends a batch, and a doubled request is a doubled cost)."""
    out, seen = [], set()
    if not spool or not os.path.isdir(spool):
        return out
    for sid in session_ids:
        safe = "".join(c for c in sid if c.isalnum() or c in "-_")[:80]
        path = os.path.join(spool, f"{safe}.jsonl")
        if not safe or not os.path.exists(path):
            continue
        for line in open(path):
            try:
                q = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(q, dict) or q.get("event.name") != "api_request":
                continue
            key = q.get("request_id") or (q.get("session.id"), q.get("event.timestamp"), q.get("cost_usd"))
            if key in seen:
                continue
            seen.add(key)
            # OTel stamps milliseconds ("…:37.150Z"); traces stamp seconds ("…:37Z"). As strings
            # "…37.150Z" sorts BEFORE "…37Z", so compare on the same resolution.
            ts = q.get("event.timestamp") or ""
            q["ts"] = (ts[:19] + "Z") if len(ts) >= 19 else ts
            out.append(q)
    return out


def attribute_otel(reqs, runs, attributed):
    """Assign each measured request to at most ONE run → ({run_id: [reqs]}, outside, ambiguous).

    A subagent's request carries the `agent_id` the SubagentStop hook also recorded, and that
    hook event is already attributed to a run — so the join is exact, even across parallel
    runs whose windows overlap. Everything else (the main loop, or a subagent whose stop event
    was lost) falls back to the run window, narrowed by agent name, and is left unattributed
    when that still matches several runs. Same rule as `attribute`: an honest gap, never a
    request counted in two runs.

    `outside` are requests in no run's window — work done outside any workflow command, which
    is real spend but nobody's run. `ambiguous` matched several runs and could not be split.
    """
    by_run = {r.get("run_id"): [] for r in runs}
    agent_run = {}
    for run_id, evts in (attributed or {}).items():
        for e in evts:
            if e.get("agent_id"):
                agent_run[e["agent_id"]] = run_id
    outside, ambiguous = [], []
    for q in reqs:
        aid = q.get("agent_id")
        if aid and agent_run.get(aid) in by_run:
            by_run[agent_run[aid]].append(q)
            continue
        cands = [r for r in runs if _in_window(q, r)]
        if len(cands) > 1 and aid:
            name = _agent_name(q.get("agent.name") or q.get("agent_type"))
            narrowed = [r for r in cands if name and name in _agents_of(r)]
            if len(narrowed) == 1:
                cands = narrowed
        if len(cands) == 1:
            by_run[cands[0].get("run_id")].append(q)
        elif cands:
            ambiguous.append(q)
        else:
            outside.append(q)
    return by_run, outside, ambiguous


def measured(reqs):
    """Sum measured requests → {cost_usd, main_usd, subagent_usd, requests, tokens…}."""
    def num(v):
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0
    t = {"cost_usd": 0.0, "main_usd": 0.0, "subagent_usd": 0.0, "requests": len(reqs),
         "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_creation_tokens": 0}
    for q in reqs:
        c = num(q.get("cost_usd"))
        t["cost_usd"] += c
        t["subagent_usd" if q.get("agent_id") else "main_usd"] += c
        for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens"):
            t[k] += num(q.get(k))
    for k in ("cost_usd", "main_usd", "subagent_usd"):
        t[k] = round(t[k], 4)
    return t


def _in_window(e, run):
    started, finished = run.get("started", ""), run.get("finished", "")
    ts = e.get("ts", "")
    if not (started and finished):
        return False
    return started <= ts <= finished


def _agents_of(run):
    return {(a.get("agent") or "").lower() for a in run.get("agents", []) if a.get("agent")}


def attribute(events, runs):
    """Assign each token event to at most ONE run. Returns {run_id: [events]}, plus the
    events that could not be attributed.

    Time alone is not an attribution key. Two runs execute concurrently on every parallel
    batch `/wellforge:implement` dispatches, their [started, finished] windows overlap, and
    a per-run window sum then counts *both* runs' tokens in *each* run's total — inflating
    both, silently, exactly when a run is most expensive.

    So: window first, then `agent_type` (recorded by the SubagentStop hook where the harness
    exposes it) to break a tie. An event whose window matches several runs and whose agent
    matches none of them, or more than one, is left UNATTRIBUTED and reported separately.
    An honest gap beats a number that is wrong in the direction of looking cheap.
    """
    by_run = {r.get("run_id"): [] for r in runs}
    unattributed = []
    for e in events:
        cands = [r for r in runs if _in_window(e, r)]
        if not cands:
            unattributed.append(e)
            continue
        if len(cands) > 1:
            at = (e.get("agent_type") or "").lower()
            if at:
                narrowed = [r for r in cands if at in _agents_of(r)]
                if len(narrowed) == 1:
                    cands = narrowed
        if len(cands) == 1:
            by_run[cands[0].get("run_id")].append(e)
        else:
            unattributed.append(e)
    return by_run, unattributed


def totals(evts, pricing):
    """Sum an already-attributed list of events → (in, out, cost|None, n, exact_rates).

    `in`/`out` are the EXECUTOR's tokens (the agent's own model). The cost also includes
    advisor sub-inferences, priced at the ADVISOR's model: the API keeps them out of the
    executor's usage because they bill at a different rate, and leaving them out of the cost
    is how "mid agent + frontier advisor" would read as cheaper than it is.
    """
    tok_in = tok_out = 0
    cost = 0.0
    all_exact = True
    unit = (pricing or {}).get("unit_tokens", 1_000_000)
    for e in evts:
        ti = e.get("input_tokens") or 0
        to = e.get("output_tokens") or 0
        tok_in += ti
        tok_out += to
        rate, exact = price_for(e.get("model"), pricing)
        all_exact = all_exact and exact
        if rate and pricing:
            cost += ti / unit * rate["input"] + to / unit * rate["output"]
        ai = e.get("advisor_input_tokens") or 0
        ao = e.get("advisor_output_tokens") or 0
        if ai or ao:
            arate, aexact = price_for(e.get("advisor_model"), pricing)
            all_exact = all_exact and aexact
            if arate and pricing:
                cost += ai / unit * arate["input"] + ao / unit * arate["output"]
    return tok_in, tok_out, (round(cost, 4) if pricing else None), len(evts), all_exact


def advisor_totals(evts):
    """Advisor consultations in an attributed list of events → {calls, input_tokens,
    output_tokens, tokens_known}. `tokens_known` is False when some call carried no token
    data (an older harness): the tokens are then a floor, not a total."""
    calls = ti = to = 0
    known = True
    for e in evts:
        n = e.get("advisor_calls") or 0
        if not n:
            continue
        calls += n
        if e.get("advisor_input_tokens") is None and e.get("advisor_output_tokens") is None:
            known = False
        ti += e.get("advisor_input_tokens") or 0
        to += e.get("advisor_output_tokens") or 0
    return {"calls": calls, "input_tokens": ti, "output_tokens": to, "tokens_known": known}


def load_budgets(path=None):
    p = path or os.path.join(os.path.dirname(__file__), "..", "config", "rigor-budgets.yml")
    if not os.path.exists(p):
        return None
    try:
        import yaml
        return yaml.safe_load(open(p))
    except Exception:  # noqa: BLE001
        return None


def _agent_name(agent_type):
    """`wellforge:backend-dev` (a plugin agent's type) → `backend-dev` (the trace's name)."""
    return (agent_type or "").split(":")[-1].lower()


def agent_profiles(run):
    """[{agent, model, effort}] for a trace's agents (AC-4.5). What the trace did not record is
    the string "unknown": never inferred from an agent's definition, never left out."""
    def val(v):
        return v if isinstance(v, str) and v.strip() else "unknown"
    return [{"agent": a.get("agent"), "model": val(a.get("model")), "effort": val(a.get("effort"))}
            for a in (run.get("agents") or []) if isinstance(a, dict) and a.get("agent")]


def rework(runs, attributed=None):
    """Rework rounds per feature and per agent — the evidence model-routing.yml asks for.

    A REWORK ROUND is a run whose `qe` or `security` verdict is FAIL: work that had to be
    redone. It is attributed to every agent that participated in that run, because the
    question this metric answers is "does this agent's work keep coming back", which is the
    question that decides whether a tier is too cheap.

    Also counted: REPEAT DISPATCHES — the same agent appearing twice in one run's `agents`,
    which is the in-run fix loop that never produced a second trace.

    Deliberately NOT inferred: whether the rework was the agent's fault. A failing AC and a
    failing implementation both land here, and separating them is judgement, not counting.

    Also reported, when token events are given: ADVISOR CALLS per agent. An agent that was
    advised ran at "its tier + a frontier advisor", so its rework rate is not evidence about
    its tier alone — a low rate there does not justify moving it down, and its advisor cost
    belongs in the comparison (model-routing.yml).
    """
    by_feature, by_agent, repeats = {}, {}, {}
    for r in runs:
        feat = r.get("feature") or "(none)"
        v = r.get("verdicts") or {}
        failed = v.get("qe") == "FAIL" or v.get("security") == "FAIL"
        agents = [a.get("agent") for a in (r.get("agents") or []) if a.get("agent")]
        f = by_feature.setdefault(feat, {"rounds": 0, "runs": 0, "agents": {}})
        f["runs"] += 1
        if failed:
            f["rounds"] += 1
            for a in set(agents):
                f["agents"][a] = f["agents"].get(a, 0) + 1
                by_agent[a] = by_agent.get(a, 0) + 1
        seen = {}
        for a in agents:
            seen[a] = seen.get(a, 0) + 1
        for a, n in seen.items():
            if n > 1:
                repeats[a] = repeats.get(a, 0) + (n - 1)
    advised = {}
    for r in runs:
        for e in (attributed or {}).get(r.get("run_id"), []):
            n = e.get("advisor_calls") or 0
            if n:
                a = _agent_name(e.get("agent_type")) or "(unknown agent)"
                advised[a] = advised.get(a, 0) + n
    return {"by_feature": by_feature, "by_agent": by_agent, "repeat_dispatches": repeats,
            "advisor_calls_by_agent": advised}


def budget_report(report, runs, budgets, attributed=None):
    """Spend vs ceiling per run and per feature. Three states, never two.

    `unknown` is not `within`: est_cost_usd is null when the pricing table is unreadable and
    0.0 when no token events were captured at all — the state of every trace in this repo.
    Reporting "under budget" for a feature nobody measured turns missing data into
    reassurance, which is the failure this file exists downstream of.
    """
    if not budgets:
        return None
    tiers = budgets.get("tiers", {})
    attributed = attributed or {}

    tier_of = {}
    for r in runs:
        if r.get("feature"):
            tier_of.setdefault(r["feature"], r.get("rigor") or "production")

    def state(spent, ceiling, measured):
        if not measured or ceiling is None:
            return "unknown", None
        pct = round(spent / ceiling * 100)
        return ("over" if pct > 100 else "within"), pct

    # A run's spend is its MEASURED cost when Claude Code exported one (cost_source "otel"),
    # else the trace estimate. `basis` says which, so a ceiling compared against an
    # undercount is never read as a ceiling compared against the bill.
    def spend(x):
        if x.get("cost_source") == "otel":
            return x.get("cost_usd") or 0.0, True, "otel"
        has = bool(x.get("events")) and x.get("est_cost_usd") is not None
        return (x.get("est_cost_usd") or 0.0), has, ("estimate" if has else None)

    per_run = []
    for x in report:
        tier = x.get("rigor") or "production"
        ceiling = (tiers.get(tier) or {}).get("cost_per_run_usd")
        spent, has, basis = spend(x)
        st, pct = state(spent, ceiling, has)
        per_run.append({"run_id": x["run_id"], "feature": x.get("feature"), "tier": tier,
                        "spent_usd": round(spent, 4) if has else x.get("est_cost_usd"),
                        "ceiling_usd": ceiling, "pct": pct, "state": st, "basis": basis})

    # Per feature: spend, and the agent that consumed the most. OUTPUT tokens are the honest
    # proxy for consumption — input is mostly context the agent did not choose, output is
    # what it actually produced.
    feats = {}
    run_feature = {x["run_id"]: (x.get("feature") or "(none)") for x in report}
    for x in report:
        f = x.get("feature") or "(none)"
        e = feats.setdefault(f, {"spent": 0.0, "events": 0, "runs": 0, "by_agent": {}, "bases": set()})
        spent, has, basis = spend(x)
        e["spent"] += spent
        e["events"] += 1 if has else 0
        e["runs"] += 1
        if basis:
            e["bases"].add(basis)
    for run_id, evts in attributed.items():
        f = run_feature.get(run_id)
        if f is None or f not in feats:
            continue
        for ev in evts:
            agent = ev.get("agent_type")
            if agent:
                feats[f]["by_agent"][agent] = feats[f]["by_agent"].get(agent, 0) + (ev.get("output_tokens") or 0)

    per_feature = []
    for f, e in feats.items():
        tier = tier_of.get(f, "production")
        ceiling = (tiers.get(tier) or {}).get("cost_per_feature_usd")
        st, pct = state(e["spent"], ceiling, bool(e["events"]))
        top = max(e["by_agent"].items(), key=lambda kv: kv[1], default=(None, 0))
        basis = (None if not e["bases"] else
                 e["bases"].pop() if len(e["bases"]) == 1 else "mixed")
        per_feature.append({
            "feature": f, "tier": tier, "spent_usd": round(e["spent"], 4),
            "ceiling_usd": ceiling, "pct": pct, "state": st, "runs": e["runs"],
            "token_events": e["events"], "basis": basis,
            "top_agent": top[0], "top_agent_output_tokens": top[1] or None,
        })
    return {"advisory_only": budgets.get("advisory_only", True),
            "per_run": per_run,
            "per_feature": sorted(per_feature, key=lambda x: x["feature"])}


def load_runs(runs_dir, feature, rejected=None):
    """Load the well-formed traces. `rejected` (a list) collects "<file>: <why>" for each
    one skipped, so a caller can surface it instead of it vanishing.

    EVERY trace here is untrusted input. A trace is a file on disk that a command, a hook,
    a merge, or a person wrote; one bad file used to take down every consumer with an
    AttributeError — `[1]` and a bare string and `null` all reach `.get`, and
    `{"agents":"x"}` / `{"agents":[null]}` / `{"verdicts":"PASS"}` blow up later in the
    aggregation instead. Measured before this changed: forge-state.py exited 1 on the
    non-dict shapes and run-report.py exited 1 on all of them, both contradicting their own
    "Exit 0 always" docstring — and, worse, post-spec-guard.sh reads an empty result as
    "could not evaluate" and lets a `status: done` edit through UNVERIFIED. So one unparseable
    file in .forge/runs/ silently disabled the done gate.

    Hence: shape-check at the boundary, coerce the two container fields, and let a bad file
    cost exactly itself.
    """
    runs = []
    for fp in sorted(glob.glob(os.path.join(runs_dir, "*.json"))):
        name = os.path.basename(fp)
        try:
            r = json.load(open(fp))
        except (json.JSONDecodeError, OSError, UnicodeDecodeError) as e:
            if rejected is not None:
                rejected.append(f"{name}: not readable JSON ({type(e).__name__})")
            continue
        # A trace is an OBJECT. A list, a string, a number and null are all valid JSON and
        # none of them is a trace.
        if not isinstance(r, dict):
            if rejected is not None:
                rejected.append(f"{name}: not a JSON object (got {type(r).__name__})")
            continue
        # Accept every known trace schema. v2 added `plugin_version`; nothing else moved,
        # so a v1 trace is read unchanged. Dropping old traces on a schema bump would
        # discard the history the traces exist to preserve — and silently, since a filtered
        # run just looks like a project with fewer runs.
        if r.get("schema") not in ACCEPTED_SCHEMAS:
            if rejected is not None:
                rejected.append(f"{name}: unknown schema {r.get('schema')!r} "
                                f"(accepted: {', '.join(ACCEPTED_SCHEMAS)})")
            continue
        # Coerce the two fields every consumer iterates. Keeping the trace with an empty
        # container loses only the malformed part; dropping the trace would lose the
        # verdicts and timings that ARE well-formed beside it.
        agents = r.get("agents")
        if not isinstance(agents, list):
            if agents is not None and rejected is not None:
                rejected.append(f"{name}: `agents` is {type(agents).__name__}, not a list — ignored")
            r["agents"] = []
        else:
            clean = [a for a in agents if isinstance(a, dict)]
            if len(clean) != len(agents) and rejected is not None:
                rejected.append(f"{name}: {len(agents) - len(clean)} non-object entr"
                                f"{'y' if len(agents) - len(clean) == 1 else 'ies'} in `agents` — ignored")
            r["agents"] = clean
        verdicts = r.get("verdicts")
        if not isinstance(verdicts, dict):
            if verdicts is not None and rejected is not None:
                rejected.append(f"{name}: `verdicts` is {type(verdicts).__name__}, not an object — ignored")
            r["verdicts"] = {}
        feat = r.get("feature")
        if not isinstance(feat, str):
            feat = ""
            r["feature"] = ""
        if feature and feat != feature and feature not in feat:
            continue
        runs.append(r)
    return runs


def _parse_ts(ts):
    """Parse a 'date -u +%FT%TZ' timestamp → datetime, or None if unparseable/absent."""
    if not ts:
        return None
    try:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None


def find_control(run, all_runs):
    """Pair a terse run to its non-terse control (US-5 / AC-5.1 compute half).

    Pairing heuristic, in order:
    1. **Explicit `control_run_id`** on the terse run — if it resolves to a known run in
       `all_runs`, use it. This is the producer/author's own pairing and always wins.
    2. **Fallback — nearest-in-time same feature+command.** Among all OTHER runs that share
       this run's `feature` and `command` and are NOT themselves terse, pick the one whose
       `started` timestamp is closest (absolute delta) to this run's `started`. Rationale:
       runs of the same feature+command close together in time are the most comparable —
       they're most likely to cover the same rough task set / codebase state, so the
       output-token delta between them is attributable to terseness rather than to the
       work itself having grown or shrunk. Ties are broken by `run_id` (stable, deterministic).
       If the explicit id was set but does not resolve, we still fall back to this heuristic
       rather than silently reporting no pairing.

    Returns the control run dict, or None if no candidate exists either way.
    """
    control_id = run.get("control_run_id")
    if control_id:
        for cand in all_runs:
            if cand.get("run_id") == control_id:
                return cand
        # explicit id set but not found in this runs dir — fall through to the heuristic

    feature = run.get("feature")
    command = run.get("command")
    this_ts = _parse_ts(run.get("started"))

    candidates = [
        c for c in all_runs
        if c is not run
        and c.get("run_id") != run.get("run_id")
        and not c.get("terse", False)
        and c.get("feature") == feature
        and c.get("command") == command
    ]
    if not candidates:
        return None
    if this_ts is None:
        # No usable timestamp on the terse run itself — degrade to "most recent control"
        # (still deterministic: sorted by run_id, which is timestamp-prefixed).
        return sorted(candidates, key=lambda c: c.get("run_id", ""))[-1]

    def delta(cand):
        cand_ts = _parse_ts(cand.get("started"))
        if cand_ts is None:
            return float("inf")
        return abs((cand_ts - this_ts).total_seconds())

    candidates.sort(key=lambda c: (delta(c), c.get("run_id", "")))
    return candidates[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs-dir", default=".forge/runs")
    ap.add_argument("--feature", default="")
    ap.add_argument("--pricing", default=os.path.join(os.path.dirname(__file__), "..", "config", "model-pricing.yml"))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--budget", action="store_true",
                    help="spend vs the per-tier ceilings in config/rigor-budgets.yml (advisory)")
    ap.add_argument("--rework", action="store_true",
                    help="QE/security fail rounds per feature and per agent — the re-tiering evidence")
    ap.add_argument("--budgets", default=None, help="path to rigor-budgets.yml")
    ap.add_argument("--otel-spool", default=otel_spool(),
                    help="where otel-sink.py writes measured cost (default: the sink's own default)")
    ap.add_argument("--no-otel", action="store_true", help="ignore measured cost; estimate only")
    args = ap.parse_args()

    if not os.path.isdir(args.runs_dir):
        print(f"no runs yet ({args.runs_dir} not found)")
        return 0

    pricing = load_pricing(args.pricing)
    events = load_events(args.runs_dir)
    # A rejected trace is reported, never swallowed: a run that silently does not load looks
    # exactly like a run that never happened, and the verdicts it carried read as absent.
    rejected = []
    runs = load_runs(args.runs_dir, args.feature, rejected)
    for why in rejected:
        print(f"note: skipped trace — {why}", file=sys.stderr)
    if not runs:
        print("no run traces found")
        return 0

    # Pairing (control lookup) must search the FULL runs dir, not just the --feature-filtered
    # subset, so a control run is never missed because of an unrelated CLI filter.
    all_runs = runs if not args.feature else load_runs(args.runs_dir, "")

    # Attribute once, over ALL runs (not just the filtered view) — a run excluded by
    # --feature still competes for an event, and ignoring it would re-create the
    # double-count the attribution exists to prevent.
    attributed, unattributed = attribute(events, all_runs)

    # Measured cost, when the developer turned on the OTel export (skills/observability).
    # Read only this project's sessions, attributed over ALL runs for the same reason as above.
    reqs = [] if args.no_otel else load_otel(args.otel_spool, load_sessions(args.runs_dir))
    otel_by_run, otel_outside, otel_ambiguous = attribute_otel(reqs, all_runs, attributed)

    report = []
    for r in runs:
        ti, to, cost, n, exact = totals(attributed.get(r.get("run_id"), []), pricing)
        adv = advisor_totals(attributed.get(r.get("run_id"), []))
        m = measured(otel_by_run.get(r.get("run_id"), []))
        drift_open = [d for d in r.get("drift_events", []) if not d.get("resolved")]
        entry = {
            "run_id": r.get("run_id"), "command": r.get("command"), "feature": r.get("feature"),
            "rigor": r.get("rigor"), "rigor_recorded": r.get("rigor_recorded"),
            "result": r.get("result"), "agents": [a.get("agent") for a in r.get("agents", [])],
            "agent_profiles": agent_profiles(r),
            "verdicts": r.get("verdicts", {}), "drift_open": len(drift_open),
            "input_tokens": ti, "output_tokens": to, "est_cost_usd": cost, "events": n,
            "cost_rates_exact": exact,
            "advisor_calls": adv["calls"], "advisor_input_tokens": adv["input_tokens"],
            "advisor_output_tokens": adv["output_tokens"],
            "advisor_tokens_known": adv["tokens_known"],
            "terse": bool(r.get("terse", False)),
            # Measured (OTel) beside the estimate, never instead of it: est_cost_usd keeps its
            # meaning for every consumer that already reads it.
            "cost_source": "otel" if m["requests"] else ("estimate" if n else "none"),
            "cost_usd": m["cost_usd"] if m["requests"] else None,
            "cost_main_usd": m["main_usd"] if m["requests"] else None,
            "cost_subagent_usd": m["subagent_usd"] if m["requests"] else None,
            "otel_requests": m["requests"],
            "cache_read_tokens": m["cache_read_tokens"],
            "cache_creation_tokens": m["cache_creation_tokens"],
        }

        # US-5 / AC-5.1 (compute half): a terse run gets paired with a non-terse control and
        # the output-token delta is surfaced. Subagent output only (Risk R1) — never implies
        # main-loop coverage. Only emitted when a control resolves AND the control window has
        # a positive output-token total (dividing by a zero/undiscovered baseline is
        # meaningless, so we omit rather than emit a bogus/undefined pct).
        if entry["terse"]:
            control = find_control(r, all_runs)
            if control is not None:
                _, c_to, _, _, _ = totals(attributed.get(control.get("run_id"), []), pricing)
                if c_to > 0:
                    entry["control_run_id"] = control.get("run_id")
                    entry["output_tokens_saved"] = c_to - to
                    entry["pct_saved"] = round((c_to - to) / c_to * 100, 1)

        report.append(entry)

    envelope = {"runs": report,
                "unattributed_events": len(unattributed),
                "cost_estimated": pricing is not None,
                # True when ANY measured request was found for this project's sessions.
                "cost_measured": bool(reqs),
                # Measured spend no run owns: work outside every workflow command, and
                # requests whose window matched several runs (never split, never doubled).
                "otel_outside_runs_usd": measured(otel_outside)["cost_usd"],
                "otel_ambiguous_usd": measured(otel_ambiguous)["cost_usd"]}
    if args.budget:
        envelope["budget"] = budget_report(report, runs, load_budgets(args.budgets), attributed)
    if args.rework:
        envelope["rework"] = rework(runs, attributed)

    if args.json:
        print(json.dumps(envelope, indent=2))
        return 0

    for x in report:
        toks = f"{x['input_tokens']}/{x['output_tokens']} tok (partial)" if x["events"] else "no token data"
        v = " ".join(f"{k}={vv}" for k, vv in x["verdicts"].items()) or "-"
        drift = f" ⚠{x['drift_open']} open drift" if x["drift_open"] else ""
        # A run that executed BELOW the feature's recorded tier produced less verification
        # than the spec's standard. Surfacing it is the point of recording it.
        rec = x.get("rigor_recorded")
        downgrade = (f"  ⚠ ran at {x['rigor']} — feature is recorded {rec}"
                     if rec and rec != x.get("rigor") else "")
        print(f"{x['run_id']}")
        print(f"    {x['command']} · {x['result']} · agents: {', '.join(x['agents'])}")
        print(f"    verdicts: {v} · {toks}{drift}")
        if x["cost_source"] == "otel":
            print(f"    measured: ${x['cost_usd']:.4f} over {x['otel_requests']} request(s) — "
                  f"main ${x['cost_main_usd']:.4f} · subagents ${x['cost_subagent_usd']:.4f}")
        if downgrade:
            print(downgrade)
        if x["advisor_calls"]:
            atok = (f"{x['advisor_input_tokens']}/{x['advisor_output_tokens']} tok"
                    + ("" if x["advisor_tokens_known"] else ", some calls without token data"))
            print(f"    advisor: {x['advisor_calls']} call(s) · {atok} — in the est. cost, "
                  f"at the advisor's rate")
        if "output_tokens_saved" in x:
            print(
                f"    terse: saved ~{x['output_tokens_saved']} output tok "
                f"(~{x['pct_saved']}%) vs control {x['control_run_id']} (subagent output only)"
            )
    if unattributed:
        print(f"\n⚠ {len(unattributed)} token event(s) could not be attributed to a single run")
        print("  (overlapping run windows and no distinguishing agent_type). They are counted")
        print("  in NO run's total rather than in several — see the observability skill.")
    if pricing is None:
        print("\nCost not estimated: config/model-pricing.yml unreadable (see note above).")
    elif any(not x.get("cost_rates_exact", True) for x in report):
        print("\nSome runs used the DEFAULT rate — their model id matched no pricing key.")
    if args.budget:
        b = envelope.get("budget")
        if not b:
            print("\nbudget: config/rigor-budgets.yml not found — nothing to compare against")
        else:
            print("\nBUDGET (advisory — never blocks; BASIS otel = Claude Code's own measured cost,"
                  "\n        estimate = the trace estimate, which undercounts: subagent-only, no"
                  "\n        main loop, no cache)")
            print(f"  {'FEATURE':28} {'TIER':11} {'SPENT':>8} {'CEIL':>7} {'USE':>6}  {'BASIS':8} TOP CONSUMER")
            for f in b["per_feature"]:
                pct = f"{f['pct']}%" if f["pct"] is not None else "—"
                mark = " ⚠ OVER" if f["state"] == "over" else ("  (no token data)" if f["state"] == "unknown" else "")
                top = f["top_agent"] or "—"
                print(f"  {f['feature'][:28]:28} {f['tier']:11} "
                      f"{(f['spent_usd'] if f['spent_usd'] is not None else 0):>8.4f} "
                      f"{(f['ceiling_usd'] or 0):>7.2f} {pct:>6}  {(f.get('basis') or '—'):8} {top}{mark}")
            over = [f for f in b["per_feature"] if f["state"] == "over"]
            unknown = [f for f in b["per_feature"] if f["state"] == "unknown"]
            if unknown:
                print(f"  {len(unknown)} feature(s) have NO token data — that is unknown, not under budget.")
            if over:
                print(f"  {len(over)} feature(s) over their tier ceiling — surface, do not block.")

    if args.rework:
        rw = envelope["rework"]
        print("\nREWORK (a round = a run whose qe or security verdict FAILED)")
        if not any(v["rounds"] for v in rw["by_feature"].values()):
            print("  none recorded")
        for feat, v in sorted(rw["by_feature"].items()):
            if v["rounds"]:
                print(f"  {feat:28} {v['rounds']} round(s) over {v['runs']} run(s)")
        if rw["by_agent"]:
            print("  by agent: " + ", ".join(f"{a}={n}" for a, n in
                                             sorted(rw["by_agent"].items(), key=lambda kv: -kv[1])))
        if rw.get("advisor_calls_by_agent"):
            print("  advised (rework there reflects tier + advisor, not the tier alone): " +
                  ", ".join(f"{a}×{n}" for a, n in sorted(rw["advisor_calls_by_agent"].items())))
        if rw["repeat_dispatches"]:
            print("  re-dispatched within one run: " +
                  ", ".join(f"{a}×{n}" for a, n in sorted(rw["repeat_dispatches"].items())))
        print("  This is the evidence config/model-routing.yml asks for before re-tiering an agent.")

    print(f"\n{len(report)} runs. Trajectory/verdicts/drift above are exact.")
    if envelope["cost_measured"]:
        print("`measured` is Claude Code's own per-request cost (OpenTelemetry): main loop and")
        print("cache included. Runs without it fall back to the PARTIAL trace estimate.")
        if envelope["otel_outside_runs_usd"] or envelope["otel_ambiguous_usd"]:
            print(f"Measured but in no run: ${envelope['otel_outside_runs_usd']:.4f} outside every "
                  f"run window, ${envelope['otel_ambiguous_usd']:.4f} matching several runs (not split).")
    else:
        print("Tokens are PARTIAL — captured from subagent stops only; the main orchestrating")
        print("loop and cache tokens (which dominate cost) are NOT visible to WellForge.")
        print("For measured cost, turn on the OTel export (skills/observability, \"Measured")
        print("cost\"); until then, real session cost is  /usage  in Claude Code.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
