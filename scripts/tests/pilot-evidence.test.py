#!/usr/bin/env python3
"""scripts/pilot-evidence.py, driven from the outside with fixtures and a fake `gh`.

WHY THIS EXISTS. WF-003's evidence (docs/pilot/EVIDENCE.md) is only worth what the script that
collected it is worth, and the script has to get three things right that a human reading a
dashboard gets wrong without noticing: a resumed session reports its CUMULATIVE cost (summing
B-01's mvp chain gives $9.22, the cost is $3.42), "could not look" must not print like "found
nothing" (exit 2, never 0 or 1), and a red run must never be summarised as green.

Black-box on purpose, the same contract as scripts/tests/wellforge.test.sh: the script is run
as a subprocess, `gh` is a fake first on PATH (no network, no token, no test seam inside the
script), and the inputs are the files under fixtures/pilot-evidence/ (B-01-shaped session
records and a REAL release-guard log, scrubbed: no e-mail, account id or home path).

Run: python3 scripts/tests/pilot-evidence.test.py     (stdlib only)
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "pilot-evidence.py"
FIX = ROOT / "scripts" / "tests" / "fixtures" / "pilot-evidence"
TMP = pathlib.Path(tempfile.mkdtemp(prefix="pilot-evidence-test-"))

FAKE_GH = '''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
log = os.environ["FAKE_GH_LOG"]
routes = json.load(open(os.environ["FAKE_GH_ROUTES"]))
ep = args[1] if len(args) > 1 and args[0] == "api" else None
open(log, "a").write(json.dumps(args) + "\\n")
if ep is None:
    sys.exit(3)
if ep.endswith("/logs") and "--allow-escape-sequences" not in args:
    sys.stderr.write("gh: refusing to output escape sequences (use --allow-escape-sequences)\\n")
    sys.exit(1)
r = routes.get(ep)
if r is None:
    sys.stderr.write("fake gh: no route for " + ep + "\\n")
    sys.exit(1)
if "err" in r:
    sys.stderr.write(r["err"] + "\\n")
    sys.exit(r.get("rc", 1))
if "file" in r:
    sys.stdout.write(open(r["file"], encoding="utf-8").read())
elif "text" in r:
    sys.stdout.write(r["text"])
else:
    sys.stdout.write(json.dumps(r["json"]))
'''

BIN = TMP / "bin"
BIN.mkdir()
(BIN / "gh").write_text(FAKE_GH)
(BIN / "gh").chmod(0o755)

passed = failed = 0


def ok(name):
    global passed
    passed += 1
    print(f"  ok    {name}")


def bad(name, detail):
    global failed
    failed += 1
    print(f"  FAIL  {name}\n          {detail}")


def check(name, cond, detail=""):
    ok(name) if cond else bad(name, detail)


_n = [0]


def run(args, routes=None, cwd=None):
    """-> (rc, stdout, stderr, gh_calls). `routes` maps an endpoint to a route dict."""
    _n[0] += 1
    rp, lp = TMP / f"routes-{_n[0]}.json", TMP / f"calls-{_n[0]}.log"
    rp.write_text(json.dumps(routes or {}))
    env = dict(os.environ, PATH=f"{BIN}{os.pathsep}{os.environ['PATH']}",
               FAKE_GH_ROUTES=str(rp), FAKE_GH_LOG=str(lp))
    p = subprocess.run([sys.executable, "-I", str(SCRIPT), *map(str, args)], capture_output=True,
                       text=True, env=env, cwd=cwd, timeout=120)
    calls = [json.loads(l) for l in lp.read_text().splitlines()] if lp.exists() else []
    return p.returncode, p.stdout, p.stderr, calls


def expect(name, res, rc, *contains, absent=()):
    got, out, err, _ = res
    text = out + err
    miss = [c for c in contains if c not in text]
    hit = [c for c in absent if c in text]
    check(name, got == rc and not miss and not hit,
          f"rc={got} (want {rc}); missing={miss}; unexpected={hit}\n--- stdout\n{out}\n--- stderr\n{err}")


# ── builders for the GitHub API shapes the script reads ─────────────────────────────
REPO = "example-org/pilots"
SHA = "a" * 40


def J(**routes):
    return {k: {"json": v} for k, v in routes.items()}


def run_obj(rid, name="quality · catalog", event="push", attempt=1, conclusion="success", sha=SHA,
            created="2026-12-03T09:00:00Z"):
    return {"id": rid, "name": name, "event": event, "run_attempt": attempt, "conclusion": conclusion,
            "head_sha": sha, "created_at": created,
            "html_url": f"https://github.com/{REPO}/actions/runs/{rid}"}


def job_obj(jid, name, conclusion="success", failed=(), start="2026-12-03T09:00:00Z",
            end="2026-12-03T09:05:00Z"):
    steps = [{"name": "Set up", "conclusion": "success"}] + \
            [{"name": s, "conclusion": "failure"} for s in failed]
    return {"id": jid, "name": name, "conclusion": conclusion, "steps": steps,
            "started_at": start, "completed_at": end}


def runs_ep(sha=SHA, extra="", page=1):
    return f"/repos/{REPO}/actions/runs?head_sha={sha}{extra}&per_page=100&page={page}"


def jobs_ep(rid, attempt):
    return f"/repos/{REPO}/actions/runs/{rid}/attempts/{attempt}/jobs?per_page=100&page=1"


def log_route(path):
    return {"file": str(path)}


# ── sessions: SA-2 ──────────────────────────────────────────────────────────────────
print("sessions")
mvp = [FIX / "sessions" / f"b01-mvp-{i}.json" for i in (1, 2, 3, 4)]
spike = FIX / "sessions" / "b01-spike.json"
out_json = TMP / "sessions.json"
r = run(["sessions", *mvp, "--label", "b01-mvp", "--json", out_json])
expect("a resumed chain totals its FINAL cost (3.42), not the 9.22 sum of reports", r, 0,
       "$3.42", "42 turns", "330257 ms", absent=("9.22",))
d = json.loads(out_json.read_text())
check("sessions json: cost 3.42, durations and turns summed, one chain of four",
      d["totals"]["cost_usd"] == 3.42 and d["totals"]["duration_ms"] == 330257
      and d["totals"]["num_turns"] == 42 and d["totals"]["chains"] == 1
      and d["totals"]["invocations"] == 4 and d["schema"] == "wf-pilot-sessions/v1", d["totals"])
check("sessions json: every raw per-invocation cost is kept, session_id never copied",
      [i["total_cost_usd_reported"] for i in d["invocations"]] == [0.6783, 2.2684, 2.8588, 3.4194]
      and "session_id" not in json.dumps(d) and "000000000001" not in json.dumps(d), d)
r = run(["sessions", *mvp, spike, "--label", "two-chains"])
expect("two distinct sessions add up: 3.42 + 0.54 = 3.96", r, 0, "$3.96", "2 chain(s)")
bad_dir = TMP / "badsessions"
bad_dir.mkdir()
for fld in ("total_cost_usd", "duration_ms", "num_turns", "session_id"):
    src = json.loads(spike.read_text())
    del src[fld]
    (bad_dir / f"no-{fld}.json").write_text(json.dumps(src))
    expect(f"a missing {fld} exits 2, never a silent zero", run(["sessions", bad_dir / f"no-{fld}.json",
                                                                 "--label", "x"]), 2, fld)
dec = json.loads(mvp[1].read_text())
dec["total_cost_usd"] = 0.1
(bad_dir / "decreasing.json").write_text(json.dumps(dec))
expect("cost decreasing within a chain exits 2 (the cumulative assumption is broken)",
       run(["sessions", mvp[0], bad_dir / "decreasing.json", "--label", "x"]), 2, "decreases")
(bad_dir / "notjson.json").write_text("{")
expect("an unreadable file exits 2", run(["sessions", bad_dir / "notjson.json", "--label", "x"]), 2)

# ── runs ────────────────────────────────────────────────────────────────────────────
print("runs")
CH = "changes in services/catalog"
GOOD = {**J(**{runs_ep(): {"total_count": 1, "workflow_runs": [run_obj(11)]},
               jobs_ep(11, 1): {"total_count": 2, "jobs": [job_obj(101, "backend / quality"),
                                                           job_obj(102, "frontend / quality")]}})}
r = run(["runs", "--repo", REPO, "--sha", SHA], GOOD)
expect("all jobs success -> ALL GREEN (1 runs), exit 0", r, 0, "ALL GREEN (1 runs)", "[11](https://github.com/")
check("gh was called with list args against the API only (no log fetched without need)",
      all(c[0] == "api" for c in r[3]) and not any(c[1].endswith("/logs") for c in r[3]), r[3])

RED = J(**{runs_ep(): {"total_count": 1, "workflow_runs": [run_obj(12, conclusion="failure")]},
           jobs_ep(12, 1): {"total_count": 2, "jobs": [
               job_obj(201, "backend / quality", "failure", failed=("Enforce coverage",)),
               job_obj(202, "frontend / quality")]}})
r = run(["runs", "--repo", REPO, "--sha", SHA], RED)
expect("one failed job -> NOT GREEN, the job and its step named, exit 1", r, 1, "NOT GREEN:",
       "backend / quality", "Enforce coverage", absent=("ALL GREEN",))

RERUN = J(**{runs_ep(): {"total_count": 1, "workflow_runs": [run_obj(13, attempt=2)]},
             jobs_ep(13, 1): {"total_count": 1, "jobs": [job_obj(301, "backend / quality", "failure",
                                                                   failed=("Test",))]},
             jobs_ep(13, 2): {"total_count": 1, "jobs": [job_obj(302, "backend / quality")]}})
out_json = TMP / "runs.json"
r = run(["runs", "--repo", REPO, "--sha", SHA, "--json", out_json], RERUN)
expect("a re-run keeps its first failed attempt listed and is NOT GREEN because of it", r, 1,
       "NOT GREEN:", "attempt 1", absent=("ALL GREEN",))
d = json.loads(out_json.read_text())
check("runs json: every attempt is its own entry, nothing collapsed to the latest",
      [(e["run_id"], e["attempt"], e["conclusion"]) for e in d["runs"]] == [(13, 1, "failure"), (13, 2, "success")]
      and d["all_green"] is False and d["sha"] == SHA and d["schema"] == "wf-pilot-runs/v1", d)
check("runs json: no private fields leak (_id and friends are dropped)", '"_id"' not in json.dumps(d)
      and '"_start"' not in json.dumps(d) and '"_end"' not in json.dumps(d))

expect("zero runs -> exit 2, never 'all green' and never 'not green'",
       run(["runs", "--repo", REPO, "--sha", SHA], J(**{runs_ep(): {"total_count": 0, "workflow_runs": []}})),
       2, "no workflow runs", absent=("ALL GREEN",))
# QE (WF-003): a run that never started a job (a heartbeat `startup_failure`, seen at 4076f69 in
# the pilot) has NO failed job to name; only the run-level conclusion can turn it red. A run
# loop that looked at jobs alone would read it as green.
STARTUP = J(**{runs_ep(): {"total_count": 1, "workflow_runs": [run_obj(16, "heartbeat · catalog", "workflow_dispatch",
                                                                      conclusion="startup_failure")]},
               jobs_ep(16, 1): {"total_count": 0, "jobs": []}})
expect("a run that ended startup_failure with zero jobs is NOT GREEN (run-level conclusion counts)",
       run(["runs", "--repo", REPO, "--sha", SHA], STARTUP), 1, "NOT GREEN:", "startup_failure",
       absent=("ALL GREEN",))
expect("--workflow filtering everything out is also exit 2",
       run(["runs", "--repo", REPO, "--sha", SHA, "--workflow", "· storefront$"], GOOD), 2, "no workflow runs")
expect("a gh failure is exit 2 with the endpoint named",
       run(["runs", "--repo", REPO, "--sha", SHA], {runs_ep(): {"err": "gh: Server Error (HTTP 502)"}}),
       2, "UNDETERMINED", "502")
expect("a response without workflow_runs is exit 2, not an empty sweep",
       run(["runs", "--repo", REPO, "--sha", SHA], J(**{runs_ep(): {"total_count": 0}})), 2, "workflow_runs")

SKIP = lambda changes_log: {**J(**{
    runs_ep(): {"total_count": 1, "workflow_runs": [run_obj(14)]},
    jobs_ep(14, 1): {"total_count": 2, "jobs": [job_obj(401, CH), job_obj(402, "backend / quality", "skipped")]}}),
    "/repos/%s/actions/jobs/401/logs" % REPO: log_route(changes_log)}
r = run(["runs", "--repo", REPO, "--sha", SHA], SKIP(FIX / "logs" / "changes-noop.log"))
expect("a skipped job WITH the changes reason (project untouched) is green", r, 0, "ALL GREEN", "nothing under")
r = run(["runs", "--repo", REPO, "--sha", SHA], SKIP(FIX / "logs" / "plain-ok.log"))
expect("a skipped job WITHOUT the reason is not green", r, 1, "NOT GREEN:", "skipped without the changes reason")
r = run(["runs", "--repo", REPO, "--sha", SHA], {k: v for k, v in SKIP(FIX / "logs" / "plain-ok.log").items()
                                                  if "/logs" not in k} | J(**{
    runs_ep(): {"total_count": 1, "workflow_runs": [run_obj(14)]},
    jobs_ep(14, 1): {"total_count": 1, "jobs": [job_obj(402, "backend / quality", "skipped")]}}))
expect("a skipped job with no changes job at all is not green", r, 1, "NOT GREEN:")

NOOP = {**J(**{runs_ep(): {"total_count": 1, "workflow_runs": [run_obj(15, "commit-lint", "push")]},
               jobs_ep(15, 1): {"total_count": 1, "jobs": [job_obj(501, "commit-lint")]}}),
        "/repos/%s/actions/jobs/501/logs" % REPO: log_route(FIX / "logs" / "commit-lint-push.log")}
out_json = TMP / "noop.json"
r = run(["runs", "--repo", REPO, "--sha", SHA, "--noop-markers", "--json", out_json], NOOP)
expect("--noop-markers records the no-op reason of a green job", r, 0, "ALL GREEN", "not a PR — skipping")
check("noop marker lands in the json", json.loads(out_json.read_text())["runs"][0]["jobs"][0]["noop"]
      == "not a PR — skipping")
ECHO = {**J(**{runs_ep(): {"total_count": 1, "workflow_runs": [run_obj(16, "linear history", "pull_request")]},
               jobs_ep(16, 1): {"total_count": 1, "jobs": [job_obj(601, "linear history")]}}),
        "/repos/%s/actions/jobs/601/logs" % REPO: log_route(FIX / "logs" / "linear-history-pr-echo.log")}
echo_json = TMP / "echo.json"
r = run(["runs", "--repo", REPO, "--sha", SHA, "--noop-markers", "--json", echo_json], ECHO)
expect("the step's echoed run: script (cyan lines) is not its output: a real gate run is not a no-op",
       r, 0, "ALL GREEN")
check("echoed script lines never become a noop reason",
      json.loads(echo_json.read_text())["runs"][0]["jobs"][0]["noop"] is None)
r = run(["runs", "--repo", REPO, "--sha", SHA], NOOP)
check("without --noop-markers no log is fetched", not any(c[1].endswith("/logs") for c in r[3]), r[3])

PAGED = J(**{runs_ep(): {"total_count": 150, "workflow_runs": [run_obj(1000 + i, f"w{i}") for i in range(100)]},
             runs_ep(page=2): {"total_count": 150, "workflow_runs": [run_obj(2000 + i, f"w{i + 100}")
                                                                      for i in range(50)]}})
for i in range(100):
    PAGED[jobs_ep(1000 + i, 1)] = {"json": {"total_count": 1, "jobs": [job_obj(i + 1, "j")]}}
for i in range(50):
    PAGED[jobs_ep(2000 + i, 1)] = {"json": {"total_count": 1, "jobs": [job_obj(i + 5000, "j")]}}
expect("pagination follows page=N until total_count", run(["runs", "--repo", REPO, "--sha", SHA], PAGED),
       0, "ALL GREEN (150 runs)")
SHORT = {**GOOD, f"/repos/{REPO}/commits/aaaaaaa": {"json": {"sha": SHA}}}
expect("a short SHA is expanded through the API", run(["runs", "--repo", REPO, "--sha", "aaaaaaa"], SHORT),
       0, "ALL GREEN")

# --expected-skip (WF-003 eval round 1, AC-5.1): wellforge's own ci.yml skips release-guard outside
# tags, the optional prompt evals and the formula job outside its refs, by design. The three
# patterns are the ones docs/RELEASING.md "Every series" item 2 passes.
WF_SKIPS = ["--expected-skip", r"^release guard \(", "--expected-skip", r"^prompt evals \(commands",
            "--expected-skip", r"^Homebrew formula"]


def wf_routes(*jobs):
    return J(**{runs_ep(): {"total_count": 1, "workflow_runs": [run_obj(17, "ci")]},
                jobs_ep(17, 1): {"total_count": len(jobs), "jobs": list(jobs)}})


WF_SKIPPED = [job_obj(701, "commit messages (Conventional Commits)"),
              job_obj(702, "release guard (every job green on a release tag)", "skipped"),
              job_obj(703, "prompt evals (commands + agents, optional)", "skipped"),
              job_obj(704, "Homebrew formula (advisory)", "skipped")]
r = run(["runs", "--repo", REPO, "--sha", SHA], wf_routes(*WF_SKIPPED))
expect("without --expected-skip the by-design skips are NOT GREEN (the defect this option fixes)", r, 1,
       "NOT GREEN:", "release guard")
out_json = TMP / "expskip.json"
r = run(["runs", "--repo", REPO, "--sha", SHA, *WF_SKIPS, "--json", out_json], wf_routes(*WF_SKIPPED))
expect("--expected-skip: matching skipped jobs are green, exit 0", r, 0, "ALL GREEN", "expected skip:")
d = json.loads(out_json.read_text())
check("expected skips are recorded as skipped jobs with the expected-skip reason, not as success",
      [(j["name"][:7], j["conclusion"], (j["noop"] or "")[:14]) for j in d["runs"][0]["jobs"]][1:]
      == [("release", "skipped", "expected skip:"), ("prompt ", "skipped", "expected skip:"),
          ("Homebre", "skipped", "expected skip:")] and d["all_green"] is True, d)
r = run(["runs", "--repo", REPO, "--sha", SHA, "--expected-skip", r"^release guard \("],
        wf_routes(*WF_SKIPPED))
expect("a skip that matches NO pattern is still NOT GREEN", r, 1, "NOT GREEN:", "prompt evals",
       "Homebrew formula", absent=("job 'release guard",))
for concl in ("failure", "cancelled"):
    r = run(["runs", "--repo", REPO, "--sha", SHA, *WF_SKIPS],
            wf_routes(job_obj(701, "ok"), job_obj(702, "Homebrew formula (advisory)", concl)))
    expect(f"a {concl} job whose name matches an --expected-skip pattern is still NOT GREEN", r, 1,
           "NOT GREEN:", "Homebrew formula", concl, absent=("ALL GREEN",))
expect("an invalid --expected-skip regex is exit 2, gh never called",
       run(["runs", "--repo", REPO, "--sha", SHA, "--expected-skip", "("], GOOD), 2, "--expected-skip")

# ── untrusted text reaching the markdown (owasp lows, WF-003 eval round 1) ────────────
EVIL = "<img src=x onerror=alert(1)>[click](https://evil.example)"
r = run(["runs", "--repo", REPO, "--sha", SHA], wf_routes(job_obj(801, EVIL)))
expect("cell(): < > and [ in a job name are HTML-escaped, no raw tag or link syntax", r, 0,
       "&lt;img src=x onerror=alert(1)&gt;&#91;click]", absent=("<img", "[click]"))
rj = wf_routes(job_obj(802, "x"))
rj[runs_ep()]["json"]["workflow_runs"][0]["html_url"] = "https://evil.example/phish"
r = run(["runs", "--repo", REPO, "--sha", SHA], rj)
expect("html_url that is not this run's github.com page is replaced by the built URL", r, 0,
       f"](https://github.com/{REPO}/actions/runs/17)", absent=("evil.example",))

print("input validation (exit 2 before any gh call)")
for name, args in (("repo with a shell metacharacter", ["runs", "--repo", "a/b;rm -rf", "--sha", SHA]),
                   ("repo without owner", ["runs", "--repo", "justname", "--sha", SHA]),
                   ("repo whose name is ..", ["runs", "--repo", "owner/..", "--sha", SHA]),
                   ("repo whose owner is ..", ["runs", "--repo", "../name", "--sha", SHA]),
                   ("repo whose name is .", ["runs", "--repo", "owner/.", "--sha", SHA]),
                   ("repo with a trailing newline", ["runs", "--repo", REPO + "\n", "--sha", SHA]),
                   ("sha with a trailing newline", ["runs", "--repo", REPO, "--sha", SHA + "\n"]),
                   ("non-hex sha", ["runs", "--repo", REPO, "--sha", "HEAD~1"]),
                   ("too short sha", ["runs", "--repo", REPO, "--sha", "abc"]),
                   ("non-decimal run id", ["guard", "--repo", REPO, "--run", "12;ls"]),
                   ("non-decimal pr", ["case", "--repo", REPO, "--pr", "x", "--case", "1", "--job", "j",
                                       "--step", "s", "--log", "l", "--mutation", "m"]),
                   ("invalid regex", ["runs", "--repo", REPO, "--sha", SHA, "--workflow", "("]),
                   ("unknown subcommand", ["bogus"]),
                   ("unknown tier", ["feature", "--spec-dir", ".", "--tier", "spike"])):
    res = run(args, GOOD)
    check(f"{name} -> exit 2, gh never called", res[0] == 2 and not res[3], f"rc={res[0]} calls={res[3]} {res[2]}")

# ── case ────────────────────────────────────────────────────────────────────────────
print("case")
PR = 42
HEAD = "b" * 40
JOB = "backend (JVM) · catalog / quality"


def case_routes(conclusion="failure", failed=("Enforce coverage",), log=FIX / "logs" / "coverage-fail.log",
                protection=None, state="closed", merged=False, jobs=None, rules=None):
    ro = {**J(**{
        f"/repos/{REPO}/pulls/{PR}": {"head": {"sha": HEAD, "ref": "wf003-neg-coverage-catalog"},
                                      "state": state, "merged": merged},
        runs_ep(HEAD, "&event=pull_request"): {"total_count": 1, "workflow_runs": [run_obj(21, "quality · catalog",
                                                                                          "pull_request", sha=HEAD)]},
        f"/repos/{REPO}/actions/runs/21/jobs?per_page=100&page=1": {"total_count": len(jobs or [0, 0]), "jobs": jobs or [
            job_obj(601, JOB, conclusion, failed=failed), job_obj(602, "commit-lint")]}}),
        f"/repos/{REPO}/actions/jobs/601/logs": log_route(log)}
    ep = f"/repos/{REPO}/branches/main/protection/required_status_checks"
    ro[ep] = protection if protection is not None else {"err": "gh: Not Found (HTTP 404)"}
    ro[f"/repos/{REPO}/rules/branches/main"] = {"json": rules if rules is not None else []}
    return ro


def ruleset(*contexts):
    return [{"type": "deletion"}, {"type": "required_status_checks", "parameters": {
        "required_status_checks": [{"context": c} for c in contexts], "strict_required_status_checks_policy": False}}]


def case_args(step="Enforce coverage", log=r"line coverage \d+(\.\d+)?%", extra=(), cid="1a"):
    return ["case", "--repo", REPO, "--pr", PR, "--case", cid, "--job", r"\(JVM\) · catalog", "--step", step,
            "--log", log, "--mutation", "delete one test", *extra]


out_json = TMP / "cases.json"
r = run(case_args(extra=("--json", out_json)),
        case_routes(protection={"json": {"contexts": [], "checks": [{"context": JOB}]}}))
expect("failed at the expected step -> RED, exit 0, first log line kept with ANSI and timestamp stripped", r, 0,
       "RED", "`::error::line coverage 61.2% is below the WellForge gate (80%)`", absent=("\x1b", "2026-12-03T", "59.0%"))
d = json.loads(out_json.read_text())
check("case json: run id, job, step, log line, required_check true, PR closed unmerged",
      d[0]["verdict"] == "RED" and d[0]["run_id"] == 21 and d[0]["job"] == JOB and d[0]["failed_step"] == "Enforce coverage"
      and d[0]["required_check"] is True and d[0]["pr_state"] == "closed" and d[0]["merged"] is False
      and d[0]["schema"] == "wf-pilot-case/v1" and d[0]["follow_up"] is None, d)
r = run(case_args(extra=("--json", out_json)), case_routes(protection={"json": {"contexts": ["other"], "checks": []}}))
d = json.loads(out_json.read_text())
check("re-recording a case replaces its entry (one 1a), required_check false when unlisted",
      len(d) == 1 and d[0]["required_check"] is False, d)
r = run(case_args(extra=("--json", out_json)), case_routes())
check("a 404 on branch protection is required_check null, not an error", r[0] == 0
      and json.loads(out_json.read_text())[0]["required_check"] is None, r[2])
r = run(case_args(extra=("--json", out_json)), case_routes(rules=ruleset("changes in services/catalog", JOB)))
check("a ruleset (no classic protection) that requires the job is required_check true",
      r[0] == 0 and json.loads(out_json.read_text())[0]["required_check"] is True, r[2])
r = run(case_args(extra=("--json", out_json)), case_routes(rules=ruleset("changes in services/catalog")))
check("a ruleset that requires other checks only is required_check false",
      r[0] == 0 and json.loads(out_json.read_text())[0]["required_check"] is False, r[2])
r = run(case_args(extra=("--json", out_json)), case_routes(rules=[{"type": "deletion"}]))
check("a ruleset with no status-check rule (and no classic protection) is required_check null",
      r[0] == 0 and json.loads(out_json.read_text())[0]["required_check"] is None, r[2])
run(case_args(cid="2z", extra=("--json", out_json)), case_routes())
check("another case is appended to the list", len(json.loads(out_json.read_text())) == 2)
expect("red at another step is a FINDING, exit 1",
       run(case_args(log="Lint"), case_routes(failed=("Lint",), log=FIX / "logs" / "plain-ok.log")), 1,
       "FINDING: red at another step")
expect("a successful job is 'FINDING: not red', exit 1 (NO MATCH is shown, not hidden)",
       run(case_args(), case_routes(conclusion="success", failed=(), log=FIX / "logs" / "plain-ok.log")), 1,
       "FINDING: not red", "NO MATCH")
expect("a job that is not there is 'FINDING: job not found', exit 1",
       run(case_args(), case_routes(jobs=[job_obj(602, "commit-lint")])), 1, "FINDING: job not found")
expect("red at the right step but no log line matched -> exit 2 (NO MATCH)",
       run(case_args(log="never appears"), case_routes()), 2, "NO MATCH")
expect("--follow-up is carried into the row", run(case_args(extra=("--follow-up", "https://example.org/i/1")),
                                                  case_routes(conclusion="success", failed=(),
                                                              log=FIX / "logs" / "plain-ok.log")), 1,
       "follow-up: https://example.org/i/1")
pipe_log = TMP / "pipe.log"
pipe_log.write_text("2026-12-03T09:00:03.0000003Z ::error::a | b `tick` c\n")
r = run(case_args(log="::error::"), case_routes(log=pipe_log))
check("log text is escaped for a markdown table (pipe) and a code span (backtick)",
      r[0] == 0 and "a \\| b `tick` c" in r[1] and "`` ::error::a" in r[1], r[1])
ctl_log = TMP / "ctl.log"
ctl_log.write_text("2026-12-03T09:00:03.0000003Z ::error::\x1b]0;owned\x07line\x01 cov\x08erage\x1b]8;;https://evil.example\x1b\\ 61%\x00\n")
r = run(case_args(log="::error::"), case_routes(log=ctl_log))
check("log_lines: OSC sequences and every remaining C0 control char are stripped from the kept line",
      r[0] == 0 and "`::error::line coverage 61%`" in r[1]
      and not any(c in r[1] for c in "\x1b\x07\x01\x08\x00") and "owned" not in r[1]
      and "evil.example" not in r[1], repr(r[1]))
fence_log = TMP / "fence.log"
fence_log.write_text("2026-12-03T09:00:03.0000003Z ::error::a ``` b `` c\n")
r = run(case_args(log="::error::"), case_routes(log=fence_log))
check("code_span: the fence is longer than the longest backtick run in the text (4 here)",
      r[0] == 0 and "```` ::error::a ``` b `` c ````" in r[1], r[1])
expect("no pull_request run on the head -> exit 2",
       run(case_args(), {**case_routes(), runs_ep(HEAD, "&event=pull_request"):
                         {"json": {"total_count": 0, "workflow_runs": []}}}), 2)
check("the job log is fetched with --allow-escape-sequences",
      any(c[1].endswith("/logs") and "--allow-escape-sequences" in c for c in run(case_args(), case_routes())[3]))

# ── feature ─────────────────────────────────────────────────────────────────────────
print("feature")


def feature_tree(name, status="done", qe=None, score=None, runs_edit=None, drop=()):
    root = TMP / "feat" / name
    shutil.copytree(FIX / "feature" / "production-ok", root)
    sd = root / "specs" / "001-search"
    if status != "done":
        sd.joinpath("spec.md").write_text(sd.joinpath("spec.md").read_text().replace("status: done", f"status: {status}"))
    if qe:
        sd.joinpath("qe-report.md").write_text(qe)
    if score is not None:
        sd.joinpath("eval-report.md").write_text(f"---\nspec: \"001\"\nscore: {score}\nverdict: "
                                                 f"{'PASS' if score >= 80 else 'FAIL'}\n---\n")
    if runs_edit:
        p = root / ".forge" / "runs" / "001-search.json"
        d = json.loads(p.read_text())
        d["agents"] = runs_edit(d["agents"])
        p.write_text(json.dumps(d))
    for d in drop:
        shutil.rmtree(sd / d) if (sd / d).is_dir() else (sd / d).unlink()
    return sd


FEAT = ["feature", "--spec-dir"]
expect("production: done + QE PASS (the LAST verdict wins) + security + eval 86 -> OK",
       run([*FEAT, feature_tree("ok"), "--tier", "production"]), 0, "FEATURE OK", "QE verdict (report): PASS",
       "security (owasp-reviewer): PASS WITH NOTES", "86")
expect("status in-progress -> NOT DONE, exit 1",
       run([*FEAT, feature_tree("wip", status="in-progress"), "--tier", "production"]), 1, "NOT DONE")
expect("eval 79 -> BELOW 80, exit 1", run([*FEAT, feature_tree("e79", score=79), "--tier", "production"]), 1, "BELOW 80")
expect("eval 80 is enough", run([*FEAT, feature_tree("e80", score=80), "--tier", "production"]), 0, "FEATURE OK")
expect("no owasp entry -> NO SECURITY VERDICT, exit 1",
       run([*FEAT, feature_tree("nosec", runs_edit=lambda a: [x for x in a if x["agent"] != "owasp-reviewer"]),
            "--tier", "production"]), 1, "NO SECURITY VERDICT")
expect("a last owasp outcome of REVIEW REQUIRED is not a pass",
       run([*FEAT, feature_tree("secfail", runs_edit=lambda a: a + [{"agent": "owasp-reviewer",
                                                                     "outcome": "REVIEW REQUIRED"}]),
            "--tier", "production"]), 1, "SECURITY REVIEW REQUIRED")
expect("QE BLOCKED is not PASS", run([*FEAT, feature_tree("qeb", qe="## QE verdict: BLOCKED\n"),
                                      "--tier", "production"]), 1, "QE BLOCKED")
expect("no qe-report at all -> NO QE VERDICT, exit 1",
       run([*FEAT, feature_tree("noqe", drop=("qe-report.md",)), "--tier", "production"]), 1, "NO QE VERDICT")
expect("no eval-report at production -> NO EVAL REPORT, exit 1",
       run([*FEAT, feature_tree("noeval", drop=("eval-report.md",)), "--tier", "production"]), 1, "NO EVAL REPORT")
expect("mvp needs only done + QE PASS (no security, no eval)",
       run([*FEAT, feature_tree("mvp", drop=("eval-report.md",), runs_edit=lambda a: [
           x for x in a if x["agent"] != "owasp-reviewer"]), "--tier", "mvp"]), 0, "FEATURE OK")
def with_trace(sd, verdicts, agents):
    runs = sd.parent.parent / ".forge" / "runs"
    (runs / "zz-later.json").write_text(json.dumps({"feature": sd.name, "verdicts": verdicts, "agents": agents}))
    return sd


expect("namespaced agent names and lower-case outcomes are read (real plugin traces)",
       run([*FEAT, feature_tree("ns", runs_edit=lambda a: [
           {"agent": "wellforge:" + x["agent"], "outcome": str(x["outcome"]).lower()} for x in a]),
            "--tier", "production"]), 0, "FEATURE OK")
expect("the newest trace verdicts decide over an older blocked QE agent and a report heading order",
       run([*FEAT, with_trace(feature_tree("tv", qe="## QE verdict: PASS\n\n## QE verdict: BLOCKED\n",
                                           runs_edit=lambda a: a + [{"agent": "wellforge:quality-engineer",
                                                                     "outcome": "blocked"}]),
                              {"qe": "PASS", "security": "PASS", "eval": "PASS"}, []),
            "--tier", "production"]), 0, "FEATURE OK", "QE verdict (run trace): PASS")
expect("a newest trace verdict of BLOCKED is not PASS, whatever the report says",
       run([*FEAT, with_trace(feature_tree("tvb"), {"qe": "BLOCKED"}, []), "--tier", "production"]), 1, "QE BLOCKED")
expect("a newest trace security FAIL is not a pass",
       run([*FEAT, with_trace(feature_tree("tvs"), {"qe": "PASS", "security": "FAIL"}, []),
            "--tier", "production"]), 1, "SECURITY FAIL")

fj = TMP / "feature.json"
run([*FEAT, feature_tree("fj"), "--tier", "production", "--json", fj])
check("feature json carries its schema, so lint accepts it", json.loads(fj.read_text()).get("schema") == "wf-pilot-feature/v1")
expect("a spec dir that is not there is exit 2", run([*FEAT, TMP / "nowhere", "--tier", "mvp"]), 2, "spec.md")

# ── upgrades ────────────────────────────────────────────────────────────────────────
print("upgrades")
gd = TMP / "upgrade-repo"
gd.mkdir()


def git(*a, date=None):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_CONFIG_SYSTEM="/dev/null")
    if date:
        env["GIT_COMMITTER_DATE"] = env["GIT_AUTHOR_DATE"] = date
    return subprocess.run(["git", "-C", str(gd), *a], capture_output=True, text=True, env=env, check=True).stdout.strip()


git("init", "-q", "-b", "main")
shas = {}
for name, title, day in (("p", "chore: base", "01"), ("u1", "chore(catalog): upgrade to template v1.1.1", "02"),
                         ("y", "feat: next", "03"), ("z", "feat: later", "04"),
                         ("u2", "chore(storefront): upgrade to template v1.1.2", "05")):
    (gd / "f").write_text(name)
    git("add", "f")
    git("commit", "-q", "-m", title, date=f"2026-11-{day}T10:00:00Z")
    shas[name] = git("rev-parse", "HEAD")
UR = lambda page=1: f"/repos/{REPO}/actions/runs?branch=main&event=push&per_page=100&page={page}"
rp = run_obj(1, "ci", sha=shas["p"], created="2026-11-01T10:05:00Z")
ry = run_obj(2, "ci", sha=shas["y"], created="2026-11-03T10:05:00Z")
rz = run_obj(3, "ci", sha=shas["z"], created="2026-11-04T10:05:00Z")
ry_hb = run_obj(4, "heartbeat", "schedule", conclusion="startup_failure", sha=shas["y"], created="2026-11-03T10:06:00Z")
UP = {**J(**{UR(): {"total_count": 3, "workflow_runs": [rz, ry, rp]},
             runs_ep(shas["y"]): {"total_count": 2, "workflow_runs": [ry, ry_hb]}})}
out_json = TMP / "upgrades.json"
r = run(["upgrades", "--repo", REPO, "--git-dir", gd, "--commit", shas["u1"][:7], "--json", out_json], UP)
expect("the earliest push run whose head CONTAINS the commit wins (not the one before it, not the latest)",
       r, 0, f"`{shas['y'][:7]}`", "startup_failure", absent=(f"`{shas['z'][:7]}`",))
d = json.loads(out_json.read_text())
check("upgrades json: every run on that head (any event) is listed, version and project parsed",
      [x["run_id"] for x in d["upgrades"][0]["following_runs"]] == [2, 4] and d["upgrades"][0]["version"] == "v1.1.1"
      and d["upgrades"][0]["project"] == "catalog" and d["upgrades"][0]["following_sha"] == shas["y"], d)
r = run(["upgrades", "--repo", REPO, "--git-dir", gd, "--commit", shas["u1"][:7], shas["u2"][:7]], UP)
expect("a commit newer than every run -> NO RUN FOLLOWED and exit 1, the others still listed", r, 1,
       "NO RUN FOLLOWED", f"`{shas['u1'][:7]}`")
expect("an unknown commit is exit 2", run(["upgrades", "--repo", REPO, "--git-dir", gd, "--commit", "deadbee"], UP), 2)

# ── guard ───────────────────────────────────────────────────────────────────────────
print("guard")
RID = 47083726130
GJOBS = {"total_count": 3, "jobs": [
    {"id": 144183062792, "name": "release guard (every job green on a release tag)", "conclusion": "failure"},
    {"id": 7, "name": "Homebrew formula (advisory)", "conclusion": "cancelled"},
    {"id": 8, "name": "cli", "conclusion": "success"}]}
GUARD = {**J(**{f"/repos/{REPO}/actions/runs/{RID}": {"conclusion": "failure", "head_branch": "plugin-v2.78.0",
                                                      "head_sha": "c" * 40,
                                                      "html_url": f"https://github.com/{REPO}/actions/runs/{RID}"},
                f"/repos/{REPO}/actions/runs/{RID}/jobs?per_page=100&page=1": GJOBS}),
         "/repos/%s/actions/jobs/144183062792/logs" % REPO: log_route(FIX / "guard" / "guard-job-formula-abandoned.log")}
out_json = TMP / "guard.json"
r = run(["guard", "--repo", REPO, "--run", RID, "--watch", "formula", "--json", out_json], GUARD)
expect("the real `formula abandoned` guard log parses: guard line, NEEDS result, API conclusion", r, 0,
       "abandoned", "cancelled", "<== NOT GREEN")
d = json.loads(out_json.read_text())
check("guard json: the observation record fields",
      d["formula_result_in_needs"] == "abandoned" and d["formula_job_conclusion_api"] == "cancelled"
      and d["guard_conclusion"] == "failure" and d["run_id"] == RID and d["branch"] == "plugin-v2.78.0"
      and d["branch_sha"] == "c" * 40 and "formula" in d["guard_line"] and d["decision"].startswith("unexpected"), d)
blind = TMP / "blind.log"
blind.write_text((FIX / "guard" / "guard-job-formula-abandoned.log").read_text()
                 .replace("abandoned  <== NOT GREEN", "success").replace("abandoned", "success"))
r = run(["guard", "--repo", REPO, "--run", RID, "--json", out_json],
        {**GUARD, "/repos/%s/actions/jobs/144183062792/logs" % REPO: log_route(blind)})
check("needs.formula = success while the API says cancelled reads as a BLIND guard",
      r[0] == 0 and "guard is blind" in json.loads(out_json.read_text())["decision"], r[1] + r[2])
fixed = TMP / "fixed.log"
fixed.write_text((FIX / "guard" / "guard-job-formula-abandoned.log").read_text().replace(
    "abandoned  <== NOT GREEN", "success   <== NOT GREEN (success without its completion output)"
).replace("abandoned", "success"))
r = run(["guard", "--repo", REPO, "--run", RID, "--json", out_json],
        {**GUARD, "/repos/%s/actions/jobs/144183062792/logs" % REPO: log_route(fixed)})
check("a NOT GREEN guard line while needs says success reads as the FIXED guard, not blind",
      r[0] == 0 and "fixed guard" in json.loads(out_json.read_text())["decision"], r[1] + r[2])
nolines = TMP / "nolines.log"
nolines.write_text("2026-12-03T10:00:00Z nothing useful\n")
expect("a guard log with no formula line is exit 2",
       run(["guard", "--repo", REPO, "--run", RID], {**GUARD, "/repos/%s/actions/jobs/144183062792/logs" % REPO:
                                                     log_route(nolines)}), 2, "no line for")
expect("a run without the guard job is exit 2",
       run(["guard", "--repo", REPO, "--run", RID],
           {**GUARD, f"/repos/{REPO}/actions/runs/{RID}/jobs?per_page=100&page=1": {"json": {"total_count": 1,
                                                                                            "jobs": [GJOBS["jobs"][2]]}}}),
       2, "no job named")

# ── lint ────────────────────────────────────────────────────────────────────────────
print("lint")
EV = FIX / "evidence"


def lint_copy(name, md=None, data=None):
    """A mutable copy of the good record; md/data are callables on the text / on the data dir."""
    root = TMP / "lint" / name
    shutil.copytree(EV, root)
    if md:
        p = root / "EVIDENCE.md"
        p.write_text(md(p.read_text()))
    if data:
        data(root / "data")
    return root


def lint(root, *extra):
    return run(["lint", root / "EVIDENCE.md", "--data-dir", root / "data", *extra])


def edit_json(fn, edit):
    def go(d):
        p = d / fn
        j = json.loads(p.read_text())
        edit(j)
        p.write_text(json.dumps(j))
    return go


expect("the good record lints clean", lint(lint_copy("good")), 0, "LINT OK")
expect("without --data-dir the data checks are skipped, and it says so",
       run(["lint", EV / "EVIDENCE.md"]), 0, "data checks skipped")
for n in (1, 3, 5):
    expect(f"missing US-{n} heading fails", lint(lint_copy(f"us{n}", md=lambda t, n=n: t.replace(f"US-{n}", "US-X"))),
           1, f"US-{n}")
expect("missing 'Known limitations' fails", lint(lint_copy("kl", md=lambda t: t.replace("Known limitations", "Notes"))),
       1, "Known limitations")
expect("missing comparison section fails", lint(lint_copy("cmp", md=lambda t: t.replace("Comparison", "Costs"))),
       1, "comparison")
expect("TBD placeholder fails", lint(lint_copy("tbd", md=lambda t: t + "\nresult: TBD\n")), 1, "TBD")
expect("TODO placeholder fails", lint(lint_copy("todo", md=lambda t: t + "\nTODO later\n")), 1, "TODO")
expect("<sha> placeholder fails (but one inside a code span or an autolink does not)",
       lint(lint_copy("angle", md=lambda t: t + "\nrun <run-id> passed\n")), 1, "<run-id>")
expect("a bare actions/runs/<id> is not a full URL", lint(lint_copy("url", md=lambda t: t + "\nsee actions/runs/9\n")),
       1, "not a full URL")
expect("a FINDING table row without a follow-up fails",
       lint(lint_copy("find", md=lambda t: t.replace(" · follow-up: https://example.org/issues/7", ""))), 1,
       "FINDING row")
expect("a local home path in the record fails", lint(lint_copy("home", md=lambda t: t + "\n/Users/someone/x\n")), 1,
       "home path")
expect("a key outside the allowlist fails (result text, session ids and the like are dropped)",
       lint(lint_copy("key", data=edit_json("sessions-catalog.json", lambda j: j["invocations"][0].update(
           session_id="x")))), 1, "invocations[0].session_id: key is not in the allowlist")
expect("an unknown top-level key fails", lint(lint_copy("key2", data=edit_json("runs-catalog-abc1234.json",
                                                                           lambda j: j.update(token="t")))), 1,
       ".token: key is not in the allowlist")
expect("a FINDING case without follow_up fails lint",
       lint(lint_copy("fu", data=edit_json("cases.json", lambda j: j[1].update(follow_up=None)))), 1,
       "FINDING without follow_up")
expect("a data file without a schema fails", lint(lint_copy("nosch", data=edit_json(
    "sessions-catalog.json", lambda j: j.pop("schema")))), 1, "unknown schema")
expect("an e-mail address in a value fails",
       lint(lint_copy("mail", data=edit_json("cases.json", lambda j: j[0].update(mutation="by a@b.example")))), 1,
       "e-mail")
expect("a comparison figure that appears in no data file fails (AC-2.2: no hand-typed numbers)",
       lint(lint_copy("fig", md=lambda t: t.replace("$3.42", "$7.77"))), 1, "$7.77")
expect("a missing EVIDENCE.md is exit 2 (could not look)", run(["lint", TMP / "nope.md"]), 2)
expect("a missing data dir is exit 2", run(["lint", EV / "EVIDENCE.md", "--data-dir", TMP / "nodir"]), 2)

# ── hygiene ─────────────────────────────────────────────────────────────────────────
print("hygiene")
leak = []
for f in FIX.rglob("*"):
    if f.is_file():
        t = f.read_text(errors="replace")
        for needle in ("/Users/", "/home/", "@gmail", "@users.noreply", "BEGIN PRIVATE"):
            if needle in t:
                leak.append(f"{f.relative_to(FIX)}: {needle}")
check("the fixtures hold no home path, e-mail or key material", not leak, str(leak))

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
