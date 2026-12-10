#!/usr/bin/env python3
"""Post-hoc analysis of benchmark runs, from each run's stream.jsonl and scratch repo (read-only).

    analyze.py <run_id>...     -> results/<run_id>.analysis.json + a table on stdout

Token accounting (one number per run, no double counting):
  * `session_total` — the session's own cumulative counters (`modelUsage` of its LAST `result` event;
    the counters are cumulative across turns, background turns and --resume, which the harness's
    first version summed per invocation). Covers main loop and every subagent.
  * `after_last_result` — usage streamed after that result (a run killed mid-turn), deduplicated by
    message id. Added to the total and flagged: it is a floor, subagent usage is streamed late.
  * `streamed_check` — main + subagent messages summed by message id, a cross-check only.

Phases are INFERRED from tool calls (wall clock, each second counted once, priority
verify > implement > plan > admin when several things run at once; model time before an action is
attributed to that action):
  plan      reading/searching the code, product-owner/architect/scout/Plan/Explore agents
  implement edits to code or tests, backend/frontend/devops agents
  verify    running tests/checks, quality-engineer/owasp-reviewer/evaluator/review agents
  admin     workflow bookkeeping: specs/, .forge/, tasks/decisions/reports, skills, todos, git
            commits, monitors, waiting on background agents' results, approval round trips
Time to first correct implementation: the held-out test replayed on every commit (git archive into a
scratch dir; the run repo is not touched).
"""
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import importlib.util  # noqa: E402

_s = importlib.util.spec_from_file_location("harness", os.path.join(HERE, "harness.py"))
H = importlib.util.module_from_spec(_s)
_s.loader.exec_module(H)

PLAN_AGENTS = {"product-owner", "architect", "scout", "plan", "explore", "designer"}
IMPL_AGENTS = {"backend-dev", "frontend-dev", "devops"}
VERIFY_AGENTS = {"quality-engineer", "owasp-reviewer", "evaluator"}
ADMIN_PATH = re.compile(r"(^|/)(specs/|\.forge/)|(tasks|decisions|qe-report|eval-report|ledger|spec|plan|design)\.md$")
TEST_CMD = re.compile(r"\b(test|tests|pytest|vitest|check-all|mise run check|mutat|unittest|\.test\.py|tsc|biome|lint)\b")
PRIO = {"verify": 4, "implement": 3, "plan": 2, "admin": 1}


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() if s else None


def agent_cat(inp):
    t = (inp.get("subagent_type") or "").split(":")[-1].lower()
    if t in PLAN_AGENTS:
        return "plan"
    if t in IMPL_AGENTS:
        return "implement"
    if t in VERIFY_AGENTS:
        return "verify"
    text = ((inp.get("description") or "") + " " + (inp.get("prompt") or "")[:400]).lower()
    if re.search(r"review|verif|test|audit", text):
        return "verify"
    if re.search(r"implement|fix|edit|write the", text):
        return "implement"
    return "plan"


def tool_cat(name, inp):
    if name in ("Task", "Agent"):
        return agent_cat(inp)
    if name in ("Read", "Grep", "Glob", "LS", "NotebookRead"):
        return "plan"
    if name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        return "admin" if ADMIN_PATH.search(inp.get("file_path") or "") else "implement"
    if name == "Bash":
        c = inp.get("command") or ""
        if re.search(r"git (commit|add|tag)|forge-state|run-report|\.forge/runs", c):
            return "admin"
        if TEST_CMD.search(c):
            return "verify"
        return "plan"
    return "admin"   # Skill, TodoWrite, Monitor, ToolSearch, TaskOutput, ...


def load(rid):
    d = H.run_dir(rid)
    ev = []
    for line in open(f"{d}/stream.jsonl"):
        try:
            ev.append(json.loads(line))
        except ValueError:
            pass
    return d, ev


def tokens(ev):
    last_i, last = None, None
    for i, e in enumerate(ev):
        if e.get("type") == "result":
            last_i, last = i, e
    total, models = 0.0, {}
    if last:
        for k, v in (last.get("modelUsage") or {}).items():
            u = {"input_tokens": v.get("inputTokens", 0), "cache_creation_input_tokens": v.get("cacheCreationInputTokens", 0),
                 "cache_read_input_tokens": v.get("cacheReadInputTokens", 0), "output_tokens": v.get("outputTokens", 0)}
            models[k] = round(H.ieq(u))
            total += H.ieq(u)
    after, main, sub = {}, {}, {}
    for i, e in enumerate(ev):
        if e.get("type") != "assistant":
            continue
        m = e.get("message") or {}
        if not m.get("id") or not m.get("usage"):
            continue
        (sub if e.get("parent_tool_use_id") else main)[m["id"]] = H.ieq(m["usage"])
        if last_i is None or i > last_i:
            after[m["id"]] = H.ieq(m["usage"])
    results = [e for e in ev if e.get("type") == "result"]
    return {"session_total": round(total), "after_last_result": round(sum(after.values())),
            "total": round(total + sum(after.values())), "estimated": bool(after),
            "cost_usd_api_equivalent": round((last or {}).get("total_cost_usd") or 0, 2),
            "by_model": models, "streamed_check": {"main": round(sum(main.values())), "subagents": round(sum(sub.values()))},
            "result_events": len(results)}


def phases(ev):
    intervals = []        # (start, end, cat)
    open_tools = {}       # tool_use_id -> (start, cat)
    cats = {}             # every tool_use id (main and nested) -> category
    bg = {}               # tool_use id -> (start, cat) for tasks that run in the background
    pending_think = None  # start of model time awaiting its action
    times = [ts(e.get("timestamp") or e.get("written_at")) for e in ev]
    times = [t for t in times if t]
    t0, t1 = min(times), max(times)
    for e in ev:
        t = ts(e.get("timestamp") or e.get("written_at"))
        if t is None:
            continue
        typ = e.get("type")
        if typ == "assistant":
            for c in (e["message"].get("content") or []):
                if c.get("type") == "tool_use":
                    cats[c["id"]] = tool_cat(c["name"], c.get("input") or {})
        if typ == "assistant" and not e.get("parent_tool_use_id"):
            for c in (e["message"].get("content") or []):
                if c.get("type") == "tool_use":
                    cat = tool_cat(c["name"], c.get("input") or {})
                    if pending_think is not None:
                        intervals.append((pending_think, t, cat))
                        pending_think = None
                    open_tools[c["id"]] = (t, cat)
        elif typ == "user" and not e.get("parent_tool_use_id"):
            for c in (e["message"].get("content") or []) if isinstance(e["message"].get("content"), list) else []:
                if isinstance(c, dict) and c.get("type") == "tool_result" and c.get("tool_use_id") in open_tools:
                    s, cat = open_tools.pop(c["tool_use_id"])
                    intervals.append((s, t, cat))
            pending_think = t
        elif typ == "system" and e.get("subtype") == "task_started" and e.get("tool_use_id") in cats:
            bg[e["tool_use_id"]] = (t, cats[e["tool_use_id"]])
        elif typ == "system" and e.get("subtype") in ("task_notification", "task_updated") \
                and e.get("tool_use_id") in bg and (e.get("subtype") == "task_notification"
                                                     or (e.get("patch") or {}).get("end_time")):
            s, cat = bg.pop(e["tool_use_id"])
            intervals.append((s, t, cat))
        elif typ == "system" and e.get("subtype") == "init":
            pending_think = t
        elif typ == "result":
            pending_think = None
    for _tid, (s0, cat) in list(bg.items()):
        intervals.append((s0, t1, cat))
    secs = {"plan": 0, "implement": 0, "verify": 0, "admin": 0, "idle": 0}
    for sec in range(int(t0), int(t1)):
        best = None
        for s, e_, c in intervals:
            if s <= sec < e_ and (best is None or PRIO[c] > PRIO[best]):
                best = c
        secs[best or "idle"] += 1
    return t0, t1, {k: round(v / 60, 1) for k, v in secs.items()}


def first_correct(rid, d, t0):
    task = rid.split("-")[0]
    repo = f"{d}/repo"
    log = subprocess.run(["git", "-C", repo, "log", "--reverse", "--format=%H %ct %s"], capture_output=True,
                         text=True).stdout.splitlines()[1:]
    out = []
    for line in log:
        sha, ct, subj = line.split(" ", 2)
        if task != "t1":
            out.append({"commit": sha[:7], "at_min": round((int(ct) - t0) / 60, 1), "subject": subj, "accept": "n/a"})
            continue
        tmp = f"{H.BENCH}/_judge/{rid}-{sha[:7]}"
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp)
        os.rmdir(tmp)
        subprocess.run(["git", "clone", "-q", "--no-hardlinks", repo, tmp], check=True)
        subprocess.run(["git", "-C", tmp, "checkout", "-q", sha], check=True)
        tdir = f"{tmp}/wellforge-plugin/scripts/tests"
        shutil.copy(f"{HERE}/tasks/t1/forgerun-obligations-api.heldout.test.py", f"{tdir}/forgerun-obligations-api.test.py")
        p = subprocess.run("python3 forgerun-obligations-api.test.py", shell=True, cwd=tdir, capture_output=True,
                           text=True, env=dict(os.environ, PATH=H.PATH), timeout=900)
        out.append({"commit": sha[:7], "at_min": round((int(ct) - t0) / 60, 1), "subject": subj[:70],
                    "accept": "PASS" if p.returncode == 0 else "FAIL"})
        shutil.rmtree(tmp, ignore_errors=True)
    first = next((c for c in out if c["accept"] == "PASS"), None)
    return out, first


def analyze(rid):
    d, ev = load(rid)
    res = json.load(open(f"{HERE}/results/{rid}.json"))
    t0, t1, ph = phases(ev)
    tok = tokens(ev)
    commits, first = first_correct(rid, d, t0)
    agents = []
    for e in ev:
        if e.get("type") == "assistant":
            for c in (e["message"].get("content") or []):
                if c.get("type") == "tool_use" and c["name"] in ("Task", "Agent"):
                    agents.append(((c.get("input") or {}).get("subagent_type") or "general-purpose").split(":")[-1]
                                  + ("" if not e.get("parent_tool_use_id") else " (nested)"))
    out = {"run_id": rid, "arm": res["arm"], "plugin": res["plugin_version"], "status_harness": res["status"],
           "acceptance": res.get("acceptance"), "residual": res.get("residual"),
           "elapsed_min": round((t1 - t0) / 60, 1), "phases_min": ph, "tokens": tok,
           "token_cap": res["token_cap"], "over_cap": tok["total"] > res["token_cap"],
           "agents": agents, "agent_invocations": len(agents), "approval_requests": res["interventions"],
           "commits": commits, "first_correct_min": first["at_min"] if first else None,
           "first_correct_commit": first["commit"] if first else None}
    json.dump(out, open(f"{HERE}/results/{rid}.analysis.json", "w"), indent=1)
    return out


if __name__ == "__main__":
    for rid in sys.argv[1:]:
        a = analyze(rid)
        print(json.dumps({k: a[k] for k in ("run_id", "status_harness", "acceptance", "elapsed_min", "phases_min",
                                            "first_correct_min", "agent_invocations", "approval_requests",
                                            "over_cap")}))
        print("  tokens:", a["tokens"])
