#!/usr/bin/env python3
"""Collect the WF-003 pilot evidence: CI runs, negative cases, session cost, upgrades.

Stdlib only. Everything that reaches GitHub goes through `gh api` with list arguments (never a
shell) and `gh` owns authentication: this script never sees a token. Parsing and rendering
are pure functions; the I/O is the thin layer around them, so the tests drive both with
fixtures and a fake `gh` first on PATH.

Exit codes - three outcomes that must never be confused ("could not look" is not "found
nothing"; ADR 20261202-guard-degraded-mode):
  0  everything was determined and meets expectation
  1  everything was determined and at least one item does not (a red run, a FINDING, a
     feature below its gate); the output is still complete
  2  something could not be determined (gh failed, no runs, a missing field, a log line not
     matched, an expired log, invalid input)

Subcommands (see specs/20261203-pilot-release-readiness/plan.md, "scripts/pilot-evidence.py: CLI"):
  runs      --repo R --sha S [--workflow REGEX] [--noop-markers] [--expected-skip REGEX]...
  case      --repo R --pr N --case ID --job REGEX --step NAME --log REGEX --mutation TEXT
            [--follow-up TEXT]
  sessions  FILE... --label L [--plugin-version V] [--pilot-base-sha S]
  feature   --spec-dir D --tier production|mvp
  upgrades  --repo R --git-dir D --commit C...
  guard     --repo R --run ID [--watch formula]
  lint      EVIDENCE.md [--data-dir D]

Every subcommand but `lint` prints markdown on stdout; `--json PATH` also writes the data.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")  # used with fullmatch: `$` accepts "\n"
SHA_RE = re.compile(r"[0-9a-f]{7,40}")
ID_RE = re.compile(r"[0-9]+")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?")  # ESC ] ... BEL | ESC \
C0_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")  # every control char left; tab survives
TS_RE = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ?")
NOOP_MARKERS = (
    re.compile(r"not a PR — skipping"),
    re.compile(r"nothing under .* changed — the project's gates are skipped"),
)
SKIP_REASON = NOOP_MARKERS[1]  # the only marker that explains a *skipped* job
LOG_MAX = 300
EVAL_PASS = 80
GUARD_JOB_PREFIX = "release guard"


class Undetermined(Exception):
    """Something could not be determined -> exit 2."""


class GhError(Undetermined):
    def __init__(self, endpoint, detail):
        super().__init__(f"gh api {endpoint} failed: {detail}")
        self.detail = detail

    @property
    def not_found(self):
        return "404" in self.detail or "Not Found" in self.detail


# ── validation ──────────────────────────────────────────────────────────────────────
def v_repo(v):
    if not REPO_RE.fullmatch(v) or any(seg in (".", "..") for seg in v.split("/")):
        raise Undetermined(f"invalid --repo {v!r}: expected owner/name")
    return v


def v_sha(v):
    if not SHA_RE.fullmatch(v):
        raise Undetermined(f"invalid sha {v!r}: expected 7-40 lowercase hex")
    return v


def v_id(v, what):
    if not ID_RE.fullmatch(str(v)):
        raise Undetermined(f"invalid {what} {v!r}: expected a decimal id")
    return str(v)


def v_regex(v, what):
    try:
        return re.compile(v)
    except re.error as e:
        raise Undetermined(f"invalid {what} regex {v!r}: {e}")


# ── gh ──────────────────────────────────────────────────────────────────────────────
def gh_raw(endpoint, logs=False):
    cmd = ["gh", "api", endpoint]
    if logs:
        # Without it gh refuses to print a log that contains escape sequences.
        cmd.append("--allow-escape-sequences")
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.SubprocessError) as e:
        raise GhError(endpoint, f"could not run gh: {e}")
    if p.returncode != 0:
        raise GhError(endpoint, (p.stderr.strip() + " " + p.stdout.strip()).strip()[:300])
    return p.stdout


def gh_json(endpoint):
    out = gh_raw(endpoint)
    try:
        return json.loads(out)
    except ValueError:
        raise Undetermined(f"gh api {endpoint}: response is not JSON")


def need(d, key, where):
    if not isinstance(d, dict) or key not in d:
        raise Undetermined(f"{where}: field {key!r} missing from the API response")
    return d[key]


def gh_paged(base, key):
    """base already carries `?...per_page=100`. Follows page=N until total_count is reached."""
    items, page = [], 1
    while True:
        d = gh_json(f"{base}&page={page}")
        got = need(d, key, base)
        items += got
        total = d.get("total_count") if isinstance(d, dict) else None
        if not got or (total is not None and len(items) >= total) or (total is None and len(got) < 100):
            return items
        page += 1
        if page > 50:
            raise Undetermined(f"{base}: more than 50 pages")


def expand_sha(repo, sha):
    if len(sha) == 40:
        return sha
    full = need(gh_json(f"/repos/{repo}/commits/{sha}"), "sha", f"commit {sha}")
    return v_sha(full)


# ── pure helpers ────────────────────────────────────────────────────────────────────
SCRIPT_ECHO = "\x1b[36;1m"


def log_lines(text):
    """ANSI sequences and the leading timestamp stripped, one entry per line.

    Lines GitHub prints in cyan (ESC[36;1m) are the step's own `run:` script echoed
    before it runs, not its output. They are dropped: matching against them reads the
    script's source ("echo 'not a PR — skipping'") as if the script had said it.
    """
    out = []
    for l in text.splitlines():
        l = TS_RE.sub("", l.lstrip("\ufeff"))
        if l.startswith(SCRIPT_ECHO):
            continue
        out.append(C0_RE.sub("", ANSI_RE.sub("", OSC_RE.sub("", l))))
    return out


def first_match(lines, rx):
    for l in lines:
        if rx.search(l):
            return l.strip()[:LOG_MAX]
    return None


def code_span(text):
    """A markdown code span that survives table cells and backticks in untrusted log text."""
    t = text.replace("|", "\\|").replace("\n", " ")
    runs = re.findall(r"`+", t)
    if runs:
        fence = "`" * (max(map(len, runs)) + 1)  # longer than any backtick run inside
        return f"{fence} {t} {fence}"
    return f"`{t}`"


def cell(text):
    """A table cell from untrusted text: no raw HTML, no link/image syntax, no row break."""
    return (str(text).replace("<", "&lt;").replace(">", "&gt;").replace("[", "&#91;")
            .replace("|", "\\|").replace("\n", " "))


def run_url(repo, rid, url):
    """The API's html_url only when it is exactly this run's page on github.com; else built."""
    want = f"https://github.com/{repo}/actions/runs/{rid}"
    return url if isinstance(url, str) and url == want else want


def parse_iso(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def span_s(starts, ends):
    starts = [parse_iso(s) for s in starts if s]
    ends = [parse_iso(e) for e in ends if e]
    if not starts or not ends:
        return None
    return max(0, int((max(ends) - min(starts)).total_seconds()))


def parse_frontmatter(text):
    m = re.match(r"^---\n(.*?)\n---", text, re.S)
    out = {}
    if m:
        for line in m.group(1).splitlines():
            k, sep, v = line.partition(":")
            if sep:
                out[k.strip()] = v.strip().strip("'\"")
    return out


def write_json(path, data):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


# ── runs ────────────────────────────────────────────────────────────────────────────
def job_entry(job):
    steps = job.get("steps") or []
    return {
        "name": need(job, "name", "job"),
        "conclusion": job.get("conclusion"),
        "duration_s": span_s([job.get("started_at")], [job.get("completed_at")]),
        "failed_steps": [s.get("name") for s in steps if s.get("conclusion") == "failure"],
        "noop": None,
        "_id": job.get("id"),
        "_start": job.get("started_at"),
        "_end": job.get("completed_at"),
    }


def attempt_conclusion(jobs):
    """An earlier attempt's own conclusion is not in the run list; derive it from its jobs."""
    cs = [j["conclusion"] for j in jobs]
    if any(c in ("failure", "startup_failure") for c in cs):
        return "failure"
    if any(c == "cancelled" for c in cs):
        return "cancelled"
    if any(c is None for c in cs):
        return None
    return "success"


def collect_runs(repo, sha, workflow_rx, noop_markers, expected_skips=()):
    sha = expand_sha(repo, sha)
    runs = gh_paged(f"/repos/{repo}/actions/runs?head_sha={sha}&per_page=100", "workflow_runs")
    runs = [r for r in runs if not workflow_rx or workflow_rx.search(r.get("name", ""))]
    if not runs:
        raise Undetermined(f"no workflow runs found for {repo}@{sha[:7]}"
                           + (f" matching {workflow_rx.pattern!r}" if workflow_rx else ""))
    entries = []
    for r in sorted(runs, key=lambda r: need(r, "id", "run")):
        rid = v_id(r["id"], "run id")
        last = int(r.get("run_attempt") or 1)
        for n in range(1, last + 1):
            jobs = [job_entry(j) for j in gh_paged(
                f"/repos/{repo}/actions/runs/{rid}/attempts/{n}/jobs?per_page=100", "jobs")]
            # A skipped job is green only with its reason: a successful `changes` job in the
            # same attempt whose log says the project was untouched.
            skip_reason = None
            if any(j["conclusion"] == "skipped" for j in jobs):
                ch = next((j for j in jobs if re.match(r"changes\b", j["name"], re.I)
                           and j["conclusion"] == "success"), None)
                if ch and ch["_id"]:
                    skip_reason = first_match(log_lines(gh_raw(
                        f"/repos/{repo}/actions/jobs/{v_id(ch['_id'], 'job id')}/logs", logs=True)),
                        SKIP_REASON)
            for j in jobs:
                # --expected-skip: a SKIPPED job whose name matches is green by declaration. Only
                # `skipped` qualifies: a failed or cancelled job of the same name stays red.
                exp = next((rx for rx in expected_skips if j["conclusion"] == "skipped"
                            and rx.search(j["name"])), None)
                if exp:
                    j["noop"] = f"expected skip: {exp.pattern}"
                elif j["conclusion"] == "skipped" and skip_reason:
                    j["noop"] = skip_reason
                elif noop_markers and j["conclusion"] == "success" and j["_id"]:
                    text = log_lines(gh_raw(
                        f"/repos/{repo}/actions/jobs/{v_id(j['_id'], 'job id')}/logs", logs=True))
                    for rx in NOOP_MARKERS:
                        hit = first_match(text, rx)
                        if hit:
                            j["noop"] = rx.search(hit).group(0)
                            break
            entries.append({
                "workflow": r.get("name", ""),
                "run_id": int(rid),
                "url": run_url(repo, rid, r.get("html_url")),
                "event": r.get("event"),
                "attempt": n,
                "conclusion": r.get("conclusion") if n == last else attempt_conclusion(jobs),
                "duration_s": span_s([j["_start"] for j in jobs], [j["_end"] for j in jobs]),
                "jobs": jobs,
            })
    return sha, entries


def run_problems(entries):
    bad = []
    for e in entries:
        tag = f"{e['workflow']} #{e['run_id']} attempt {e['attempt']}"
        if e["conclusion"] != "success":
            bad.append(f"{tag}: run {e['conclusion'] or 'not finished'}")
        for j in e["jobs"]:
            if j["conclusion"] == "success":
                continue
            if j["conclusion"] == "skipped" and j["noop"]:
                continue
            why = j["conclusion"] or "not finished"
            if j["conclusion"] == "skipped":
                why = "skipped without the changes reason"
            bad.append(f"{tag}: job '{j['name']}' {why}")
    return bad


def render_runs(repo, sha, entries):
    out = [f"## CI runs of {repo} at {sha[:7]}", "",
           "| workflow | run | event | attempt | conclusion | duration |", "|---|---|---|---|---|---|"]
    for e in entries:
        d = "-" if e["duration_s"] is None else f"{e['duration_s']}s"
        out.append(f"| {cell(e['workflow'])} | [{e['run_id']}]({e['url']}) | {e['event']} | "
                   f"{e['attempt']} | {e['conclusion']} | {d} |")
    out += ["", "| run | job | conclusion | duration | failed steps | no-op |", "|---|---|---|---|---|---|"]
    for e in entries:
        for j in e["jobs"]:
            d = "-" if j["duration_s"] is None else f"{j['duration_s']}s"
            out.append(f"| {e['run_id']}/{e['attempt']} | {cell(j['name'])} | {j['conclusion']} | {d} | "
                       f"{cell(', '.join(j['failed_steps']) or '-')} | {cell(j['noop'] or '-')} |")
    bad = run_problems(entries)
    out.append("")
    out.append(f"ALL GREEN ({len(entries)} runs)" if not bad else "NOT GREEN: " + "; ".join(bad))
    return "\n".join(out), bad


def cmd_runs(a):
    repo = v_repo(a.repo)
    rx = v_regex(a.workflow, "--workflow") if a.workflow else None
    skips = [v_regex(x, "--expected-skip") for x in a.expected_skip]
    sha, entries = collect_runs(repo, v_sha(a.sha), rx, a.noop_markers, skips)
    text, bad = render_runs(repo, sha, entries)
    for e in entries:
        for j in e["jobs"]:
            for k in ("_id", "_start", "_end"):
                j.pop(k, None)
    data = {"schema": "wf-pilot-runs/v1", "repo": repo, "sha": sha,
            "collected_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "all_green": not bad, "runs": entries}
    return text, (1 if bad else 0), data


# ── case ────────────────────────────────────────────────────────────────────────────
def required_check(repo, name):
    """Is `name` a required status check on main? Rulesets first (the effective rules of the
    branch, as GitHub applies them), then classic branch protection. None when neither
    requires any check at all (an unprotected branch, SA-1 option B)."""
    ctx, any_rule = [], False
    rules = gh_json(f"/repos/{repo}/rules/branches/main")
    for r in rules if isinstance(rules, list) else []:
        if r.get("type") == "required_status_checks":
            any_rule = True
            ctx += [c.get("context") for c in (r.get("parameters") or {}).get("required_status_checks") or []]
    try:
        rs = gh_json(f"/repos/{repo}/branches/main/protection/required_status_checks")
        any_rule = True
        ctx += list(rs.get("contexts") or []) + [c.get("context") for c in rs.get("checks") or []]
    except GhError as e:
        if not e.not_found:
            raise
    return (name in ctx) if any_rule else None


def cmd_case(a):
    repo = v_repo(a.repo)
    pr = v_id(a.pr, "--pr")
    job_rx = v_regex(a.job, "--job")
    log_rx = v_regex(a.log, "--log")
    p = gh_json(f"/repos/{repo}/pulls/{pr}")
    head = need(need(p, "head", "pull"), "sha", "pull.head")
    branch = need(p, "head", "pull").get("ref")
    v_sha(head)
    runs = gh_paged(f"/repos/{repo}/actions/runs?head_sha={head}&event=pull_request&per_page=100",
                    "workflow_runs")
    if not runs:
        raise Undetermined(f"no pull_request runs on {head[:7]} of PR #{pr}")
    found = None
    for r in sorted(runs, key=lambda r: need(r, "id", "run")):
        rid = v_id(r["id"], "run id")
        for j in gh_paged(f"/repos/{repo}/actions/runs/{rid}/jobs?per_page=100", "jobs"):
            if job_rx.search(need(j, "name", "job")):
                found = (r, j)  # the latest run's match wins
    rec = {"schema": "wf-pilot-case/v1", "case": a.case, "repo": repo, "pr": int(pr),
           "branch": branch, "head_sha": head, "mutation": a.mutation, "run_id": None, "url": None,
           "job": None, "job_conclusion": None, "expected_step": a.step, "failed_step": None,
           "log_line": "NO MATCH", "required_check": None,
           "pr_state": p.get("state"), "merged": bool(p.get("merged") or p.get("merged_at")),
           "verdict": None, "follow_up": a.follow_up}
    rc = 0
    if not found:
        rec["verdict"] = "FINDING: job not found"
        rc = 1
    else:
        r, j = found
        je = job_entry(j)
        rec.update(run_id=r["id"], url=run_url(repo, r["id"], r.get("html_url")),
                   job=je["name"], job_conclusion=je["conclusion"],
                   failed_step=je["failed_steps"][0] if je["failed_steps"] else None)
        if je["conclusion"] != "failure":
            rec["verdict"] = "FINDING: not red"
        elif a.step in je["failed_steps"]:
            rec["verdict"] = "RED"
        else:
            rec["verdict"] = "FINDING: red at another step"
        hit = first_match(log_lines(gh_raw(
            f"/repos/{repo}/actions/jobs/{v_id(j.get('id'), 'job id')}/logs", logs=True)), log_rx)
        if hit:
            rec["log_line"] = hit
        elif rec["verdict"] == "RED":
            raise Undetermined(f"case {a.case}: red at {a.step!r} but no log line matches "
                               f"{log_rx.pattern!r} (NO MATCH)")
        if rec["verdict"] != "RED":
            rc = 1
        rec["required_check"] = required_check(repo, je["name"])
    text = "\n".join([
        f"## Case {a.case}: {rec['verdict']}", "",
        "| case | PR | run | job | conclusion | step | log line | required check | verdict |",
        "|---|---|---|---|---|---|---|---|---|",
        f"| {cell(a.case)} | #{pr} | {('[%s](%s)' % (rec['run_id'], rec['url'])) if rec['run_id'] else '-'} | "
        f"{cell(rec['job'] or '-')} | {rec['job_conclusion']} | {cell(rec['failed_step'] or '-')} | "
        f"{code_span(rec['log_line'])} | {rec['required_check']} | {cell(rec['verdict'])} |"
        + (f" follow-up: {cell(a.follow_up)}" if a.follow_up else "")])
    return text, rc, rec


def merge_case(path, rec):
    cur = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            cur = json.load(f)
        if not isinstance(cur, list):
            raise Undetermined(f"{path} does not hold a list of cases")
    cur = [c for c in cur if c.get("case") != rec["case"]] + [rec]
    return cur


# ── sessions ────────────────────────────────────────────────────────────────────────
def load_invocation(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError) as e:
        raise Undetermined(f"{path}: cannot read as JSON ({e})")
    for k in ("session_id", "total_cost_usd", "duration_ms", "num_turns"):
        if k not in d or d[k] is None:
            raise Undetermined(f"{path}: field {k!r} is missing")
    for k in ("total_cost_usd", "duration_ms", "num_turns"):
        if isinstance(d[k], bool) or not isinstance(d[k], (int, float)):
            raise Undetermined(f"{path}: field {k!r} is not a number")
    name = re.sub(r"^run-", "", os.path.splitext(os.path.basename(path))[0])
    return {"name": name, "session": str(d["session_id"]), "cost": d["total_cost_usd"],
            "duration_ms": d["duration_ms"], "turns": d["num_turns"],
            "is_error": bool(d.get("is_error")), "models": sorted((d.get("modelUsage") or {}).keys())}


def compute_sessions(invs, label, plugin_version=None, base_sha=None):
    """SA-2: each --resume reports the session's CUMULATIVE cost, so cost is the sum over
    distinct sessions of each session's final total_cost_usd; time and turns are per
    invocation and are summed."""
    chains, labels = {}, {}
    for i in invs:
        labels.setdefault(i["session"], f"S{len(labels) + 1}")
        i["chain"] = labels[i["session"]]
        prev = chains.get(i["chain"])
        if prev is not None and i["cost"] < prev:
            raise Undetermined(f"chain {i['chain']}: cost decreases at {i['name']} "
                               f"({prev} -> {i['cost']}); the cumulative-cost assumption is broken")
        chains[i["chain"]] = i["cost"]
    data = {"schema": "wf-pilot-sessions/v1", "label": label}
    if plugin_version:
        data["plugin_version"] = plugin_version
    if base_sha:
        data["pilot_base_sha"] = base_sha
    data["invocations"] = [{"name": i["name"], "chain": i["chain"],
                            "total_cost_usd_reported": round(i["cost"], 4),
                            "duration_ms": i["duration_ms"], "num_turns": i["turns"],
                            "is_error": i["is_error"], "models": i["models"]} for i in invs]
    data["totals"] = {"cost_usd": round(sum(chains.values()), 2),
                      "duration_ms": sum(i["duration_ms"] for i in invs),
                      "num_turns": sum(i["turns"] for i in invs),
                      "chains": len(chains), "invocations": len(invs),
                      "cost_rule": "sum of each chain's final total_cost_usd"}
    return data


def render_sessions(d):
    out = [f"## Sessions: {d['label']}", "",
           "| invocation | chain | cost reported (cumulative) | duration | turns | error |",
           "|---|---|---|---|---|---|"]
    for i in d["invocations"]:
        out.append(f"| {cell(i['name'])} | {i['chain']} | ${i['total_cost_usd_reported']:.2f} | "
                   f"{i['duration_ms']} ms | {i['num_turns']} | {i['is_error']} |")
    t = d["totals"]
    out += ["", f"Totals: cost ${t['cost_usd']:.2f} ({t['chains']} chain(s); {t['cost_rule']}) · "
                f"{t['duration_ms']} ms · {t['num_turns']} turns · {t['invocations']} invocations"]
    errs = [i["name"] for i in d["invocations"] if i["is_error"]]
    if errs:
        out.append("Invocations reporting is_error: " + ", ".join(errs))
    return "\n".join(out)


def cmd_sessions(a):
    if not a.files:
        raise Undetermined("sessions: no input files")
    d = compute_sessions([load_invocation(f) for f in a.files], a.label,
                         a.plugin_version, a.pilot_base_sha)
    return render_sessions(d), 0, d


# ── feature ─────────────────────────────────────────────────────────────────────────
def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def _traces(runs_dir, feature):
    """The feature's run traces, oldest first (trace file names sort by start time)."""
    if not os.path.isdir(runs_dir):
        return []
    out = []
    for fn in sorted(os.listdir(runs_dir)):
        if not fn.endswith(".json"):
            continue
        try:
            d = json.loads(read(os.path.join(runs_dir, fn)) or "")
        except ValueError:
            raise Undetermined(f"{runs_dir}/{fn}: not valid JSON")
        if isinstance(d, dict) and d.get("feature") in (None, feature):
            out.append(d)
    return out


def _agent_is(name, agent):
    # Traces written by the plugin name agents with their namespace ("wellforge:owasp-reviewer").
    return isinstance(name, str) and (name == agent or name.endswith(":" + agent))


def last_agent_outcome(runs_dir, feature, agent):
    out = None
    for d in _traces(runs_dir, feature):
        for entry in d.get("agents") or []:
            if isinstance(entry, dict) and _agent_is(entry.get("agent"), agent) and "outcome" in entry:
                out = str(entry["outcome"]).upper()
    return out


def last_trace_verdict(runs_dir, feature, key):
    """verdicts.<key> of the newest trace that records one: the field the done gate reads.
    A trace that omits the key (or holds null) says nothing, so an older verdict stands."""
    out = None
    for d in _traces(runs_dir, feature):
        v = (d.get("verdicts") or {}).get(key)
        if isinstance(v, str) and v:
            out = v.upper()
    return out


def cmd_feature(a):
    sd = a.spec_dir.rstrip("/")
    spec = read(os.path.join(sd, "spec.md"))
    if spec is None:
        raise Undetermined(f"{sd}/spec.md not found")
    feature = os.path.basename(sd)
    project = os.path.dirname(os.path.dirname(sd))
    runs_dir = os.path.join(project, ".forge", "runs")
    status = parse_frontmatter(spec).get("status", "")
    qe_text = read(os.path.join(sd, "qe-report.md"))
    qe = None
    if qe_text:
        m = re.findall(r"^## QE verdict: (\w+)", qe_text, re.M)
        qe = m[-1] if m else None
    # The run trace's verdicts.qe is what the done gate reads. A report that keeps earlier
    # passes as history has no fixed order (the agent overwrites; a main-loop re-run may
    # prepend), so when a trace verdict exists it decides, and the report is context.
    qe_trace = last_trace_verdict(runs_dir, feature, "qe")
    if qe_trace is not None:
        qe = qe_trace
    problems = []
    if status != "done":
        problems.append(f"NOT DONE (status: {status or 'unknown'})")
    if qe != "PASS":
        problems.append("NO QE VERDICT" if qe is None else f"QE {qe}")
    if qe_trace is None:
        qe_run = last_agent_outcome(runs_dir, feature, "quality-engineer")
        if qe_run is not None and qe_run != "PASS":
            problems.append(f"QE RUN OUTCOME {qe_run}")
    sec = score = None
    verdict = None
    if a.tier == "production":
        sec = last_trace_verdict(runs_dir, feature, "security") or last_agent_outcome(runs_dir, feature, "owasp-reviewer")
        if sec is None:
            problems.append("NO SECURITY VERDICT")
        elif sec not in ("PASS", "PASS WITH NOTES"):
            problems.append(f"SECURITY {sec}")
        ev = read(os.path.join(sd, "eval-report.md"))
        if ev is None:
            problems.append("NO EVAL REPORT")
        else:
            fm = parse_frontmatter(ev)
            try:
                score = float(fm.get("score", ""))
            except ValueError:
                raise Undetermined(f"{sd}/eval-report.md: frontmatter 'score' is missing or not a number")
            verdict = fm.get("verdict")
            if score < EVAL_PASS:
                problems.append(f"BELOW {EVAL_PASS} (eval {score:g})")
            elif verdict != "PASS":
                problems.append(f"EVAL VERDICT {verdict or 'missing'}")
    lines = [f"## Feature {feature} ({a.tier})", "", f"- status: {status or 'unknown'}",
             f"- QE verdict ({'run trace' if qe_trace else 'report'}): {qe or 'none'}"]
    if a.tier == "production":
        lines += [f"- security (owasp-reviewer): {sec or 'none'}",
                  f"- eval: {'none' if score is None else '%g' % score} ({verdict or 'none'})"]
    lines += ["", "FEATURE OK" if not problems else "FEATURE NOT OK: " + "; ".join(problems)]
    data = {"schema": "wf-pilot-feature/v1", "feature": feature, "tier": a.tier, "status": status, "qe": qe, "security": sec,
            "eval_score": score, "eval_verdict": verdict, "ok": not problems, "problems": problems}
    return "\n".join(lines), (1 if problems else 0), data


# ── upgrades ────────────────────────────────────────────────────────────────────────
def git(gitdir, *args):
    try:
        return subprocess.run(["git", "-C", gitdir, *args], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        raise Undetermined(f"git could not run: {e}")


def cmd_upgrades(a):
    repo = v_repo(a.repo)
    commits = [v_sha(c) for c in a.commit]
    info = {}
    for c in commits:
        p = git(a.git_dir, "show", "-s", "--format=%H%x00%cI%x00%s", c)
        if p.returncode != 0:
            raise Undetermined(f"commit {c} not found in {a.git_dir}")
        full, date, title = p.stdout.rstrip("\n").split("\x00", 2)
        info[c] = (full, parse_iso(date), title)
    oldest = min(v[1] for v in info.values())
    runs, page = [], 1
    while True:
        d = gh_json(f"/repos/{repo}/actions/runs?branch=main&event=push&per_page=100&page={page}")
        got = need(d, "workflow_runs", "runs")
        runs += got
        total = d.get("total_count")
        older = got and parse_iso(got[-1]["created_at"]) < oldest
        if not got or older or (total is not None and len(runs) >= total) or \
                (total is None and len(got) < 100):
            break
        page += 1
        if page > 50:
            raise Undetermined("more than 50 pages of runs")
    results, rc, out = [], 0, ["## Upgrade commits and the run that followed", ""]
    for c in commits:
        full, _, title = info[c]
        cands = []
        for r in runs:
            h = v_sha(need(r, "head_sha", "run"))
            q = git(a.git_dir, "merge-base", "--is-ancestor", full, h)
            if q.returncode == 0:
                cands.append(r)
            elif q.returncode != 1:
                raise Undetermined(f"git merge-base failed for {c}..{h[:7]}: {q.stderr.strip()[:200]}")
        scope = re.match(r"^\w+\(([^)]+)\)", title)
        ver = re.search(r"v\d+\.\d+\.\d+", title)
        rec = {"commit": full[:7], "title": title, "project": scope.group(1) if scope else None,
               "version": ver.group(0) if ver else None, "following_sha": None, "following_runs": []}
        if not cands:
            out.append(f"- `{full[:7]}` {cell(title)}: NO RUN FOLLOWED")
            rc = 1
        else:
            first = min(cands, key=lambda r: (r["created_at"], r["id"]))
            h = first["head_sha"]
            rec["following_sha"] = h
            same = gh_paged(f"/repos/{repo}/actions/runs?head_sha={h}&per_page=100", "workflow_runs")
            rec["following_runs"] = [{"workflow": r.get("name"), "run_id": r["id"], "event": r.get("event"),
                                      "url": run_url(repo, r["id"], r.get("html_url")),
                                      "attempt": r.get("run_attempt") or 1, "conclusion": r.get("conclusion")}
                                     for r in sorted(same, key=lambda r: r["id"])]
            out.append(f"- `{full[:7]}` {cell(title)}: first pushed run on `{h[:7]}`")
            for fr in rec["following_runs"]:
                out.append(f"  - {cell(fr['workflow'])} [{fr['run_id']}]({fr['url']}) "
                           f"{fr['event']} -> {fr['conclusion']}")
        results.append(rec)
    return "\n".join(out), rc, {"schema": "wf-pilot-upgrades/v1", "repo": repo, "upgrades": results}


# ── guard ───────────────────────────────────────────────────────────────────────────
def parse_guard_log(lines, key):
    """-> (the guard's own line for `key`, the result `needs` carried for it)."""
    line = first_match(lines, re.compile(rf"^\s+{re.escape(key)}\s+\S+"))
    text = "\n".join(lines)
    i = text.find("NEEDS:")
    needs = None
    if i >= 0:
        try:
            needs, _ = json.JSONDecoder().raw_decode(text[i + len("NEEDS:"):].lstrip())
        except ValueError:
            needs = None
    res = None
    if isinstance(needs, dict) and isinstance(needs.get(key), dict):
        res = needs[key].get("result")
    return line, res


def cmd_guard(a):
    repo = v_repo(a.repo)
    rid = v_id(a.run, "--run")
    run = gh_json(f"/repos/{repo}/actions/runs/{rid}")
    jobs = gh_paged(f"/repos/{repo}/actions/runs/{rid}/jobs?per_page=100", "jobs")
    watch = re.compile(re.escape(a.watch), re.I)
    guard = next((j for j in jobs if j.get("name", "").lower().startswith(GUARD_JOB_PREFIX)), None)
    watched = next((j for j in jobs if watch.search(j.get("name", ""))
                    and not j.get("name", "").lower().startswith(GUARD_JOB_PREFIX)), None)
    if not guard:
        raise Undetermined(f"run {rid}: no job named '{GUARD_JOB_PREFIX} …'")
    if not watched:
        raise Undetermined(f"run {rid}: no job matching {a.watch!r}")
    lines = log_lines(gh_raw(f"/repos/{repo}/actions/jobs/{v_id(guard.get('id'), 'job id')}/logs", logs=True))
    gline, needs_res = parse_guard_log(lines, a.watch)
    if gline is None:
        raise Undetermined(f"run {rid}: the guard log has no line for {a.watch!r}")
    if needs_res is None:
        raise Undetermined(f"run {rid}: the guard log has no NEEDS dump entry for {a.watch!r}")
    api = watched.get("conclusion")
    decision = ("failure: needs carries a failed formula; no code change" if needs_res == "failure" else
                "success: needs reports success for a job the API shows as %s; the guard catches it "
                "through the completion output (fixed guard)" % api
                if needs_res == "success" and api != "success" and "NOT GREEN" in gline else
                "success: needs reports success for a job the API shows as %s; the guard is blind" % api
                if needs_res == "success" and api != "success" else
                f"unexpected: needs.{a.watch}.result = {needs_res}")
    data = {"schema": "wf-pilot-guard/v1", "run_id": int(rid),
            "url": run_url(repo, rid, run.get("html_url")),
            "branch": run.get("head_branch"), "branch_sha": run.get("head_sha"),
            "formula_job_conclusion_api": api, "formula_result_in_needs": needs_res,
            "guard_line": gline, "guard_conclusion": guard.get("conclusion"), "decision": decision}
    text = "\n".join([f"## Guard observation: run {rid}", "",
                      f"- watched job `{watched.get('name')}`: API conclusion {api}",
                      f"- `needs.{a.watch}.result` as dumped in the guard log: {needs_res}",
                      f"- guard line: {code_span(gline)}",
                      f"- guard job conclusion: {guard.get('conclusion')}; run conclusion: {run.get('conclusion')}",
                      f"- decision: {decision}"])
    return text, 0, data


# ── lint ────────────────────────────────────────────────────────────────────────────
RUN_KEYS = {"workflow": None, "run_id": None, "url": None, "event": None, "attempt": None,
            "conclusion": None, "duration_s": None,
            "jobs": [{"name": None, "conclusion": None, "duration_s": None,
                      "failed_steps": None, "noop": None}]}
CASE_KEYS = {k: None for k in (
    "schema", "case", "repo", "pr", "branch", "head_sha", "mutation", "run_id", "url", "job",
    "job_conclusion", "expected_step", "failed_step", "log_line", "required_check", "pr_state",
    "merged", "verdict", "follow_up")}
ALLOWLISTS = {
    "wf-pilot-sessions/v1": {
        "schema": None, "label": None, "plugin_version": None, "pilot_base_sha": None,
        "invocations": [{"name": None, "chain": None, "total_cost_usd_reported": None,
                         "duration_ms": None, "num_turns": None, "is_error": None, "models": None}],
        "totals": {"cost_usd": None, "duration_ms": None, "num_turns": None, "chains": None,
                   "invocations": None, "cost_rule": None}},
    "wf-pilot-runs/v1": {"schema": None, "repo": None, "sha": None, "collected_at": None,
                         "all_green": None, "runs": [RUN_KEYS]},
    "wf-pilot-case/v1": CASE_KEYS,
    "wf-pilot-upgrades/v1": {"schema": None, "repo": None, "upgrades": [{
        "commit": None, "title": None, "project": None, "version": None, "following_sha": None,
        "following_runs": [{"workflow": None, "run_id": None, "event": None, "url": None,
                            "attempt": None, "conclusion": None}]}]},
    "wf-pilot-upgrade-scratch/v1": {"schema": None, "scratches": [{
        "preset": None, "copier_version": None, "commands": None,
        "answers_before": {"_commit": None, "gates_ref": None},
        "answers_after": {"_commit": None, "gates_ref": None},
        "files_changed": None, "conflict_markers": None, "rej_files": None,
        "gates": [{"task": None, "rc": None, "duration_s": None}]}]},
    "wf-pilot-feature/v1": {k: None for k in (
        "schema", "feature", "tier", "status", "qe", "security", "eval_score", "eval_verdict", "ok", "problems")},
    "wf-pilot-protection/v1": {
        "schema": None, "repo": None, "observed": None, "note": None, "classic_protection": None,
        "merge_settings": {"allow_merge_commit": None, "allow_squash_merge": None, "allow_rebase_merge": None},
        "ruleset": {"name": None, "enforcement": None, "target": None, "include": None, "rules": None,
                    "required_status_checks": None,
                    "bypass": [{"actor_type": None, "actor_id": None, "bypass_mode": None}]}},
    "wf-pilot-guard/v1": {k: None for k in (
        "schema", "run_id", "url", "branch", "branch_sha", "formula_job_conclusion_api",
        "formula_result_in_needs", "guard_line", "guard_conclusion", "decision")},
}
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def check_keys(obj, spec, path, out):
    if isinstance(spec, dict):
        if not isinstance(obj, dict):
            out.append(f"{path}: expected an object")
            return
        for k, v in obj.items():
            if k not in spec:
                out.append(f"{path}.{k}: key is not in the allowlist")
            else:
                check_keys(v, spec[k], f"{path}.{k}", out)
    elif isinstance(spec, list):
        if not isinstance(obj, list):
            out.append(f"{path}: expected a list")
            return
        for i, it in enumerate(obj):
            check_keys(it, spec[0], f"{path}[{i}]", out)
    elif isinstance(obj, dict) or (isinstance(obj, list) and any(isinstance(x, (dict, list)) for x in obj)):
        out.append(f"{path}: unexpected nested structure")


def leak_scan(obj, path, out):
    if isinstance(obj, dict):
        for k, v in obj.items():
            leak_scan(v, f"{path}.{k}", out)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            leak_scan(v, f"{path}[{i}]", out)
    elif isinstance(obj, str) and ("/Users/" in obj or "/home/" in obj or EMAIL_RE.search(obj)):
        out.append(f"{path}: value looks like a local path or an e-mail address")


def lint_data(data_dir):
    out, costs = [], set()
    files = sorted(fn for fn in os.listdir(data_dir) if fn.endswith(".json"))
    if not files:
        out.append(f"{data_dir}: no JSON data files")
    for fn in files:
        path = os.path.join(data_dir, fn)
        try:
            d = json.loads(read(path) or "")
        except ValueError:
            out.append(f"{fn}: not valid JSON")
            continue
        items = d if isinstance(d, list) else [d]  # cases.json is a list of schema'd records
        for n, it in enumerate(items):
            where = fn if not isinstance(d, list) else f"{fn}[{n}]"
            schema = it.get("schema") if isinstance(it, dict) else None
            if schema not in ALLOWLISTS:
                out.append(f"{where}: missing or unknown schema {schema!r}")
                continue
            check_keys(it, ALLOWLISTS[schema], where, out)
            leak_scan(it, where, out)
            if schema == "wf-pilot-case/v1" and str(it.get("verdict", "")).startswith("FINDING") \
                    and not it.get("follow_up"):
                out.append(f"{where}: FINDING without follow_up")
            if schema == "wf-pilot-sessions/v1" and isinstance(it.get("totals"), dict):
                for v in [it["totals"].get("cost_usd")] + [i.get("total_cost_usd_reported")
                                                           for i in it.get("invocations") or []
                                                           if isinstance(i, dict)]:
                    if isinstance(v, (int, float)):
                        costs.add(f"{v:.2f}")
    return out, costs


def strip_code(text):
    text = re.sub(r"^(```|~~~).*?^\1[ \t]*$", "", text, flags=re.M | re.S)
    return re.sub(r"`[^`\n]*`", "", text)


def cmd_lint(a):
    text = read(a.file)
    if text is None:
        raise Undetermined(f"{a.file} not found")
    out = []
    for n in range(1, 6):
        if not re.search(rf"^#{{1,6}}\s+.*\bUS-{n}\b", text, re.M):
            out.append(f"missing heading for US-{n}")
    if not re.search(r"^#{1,6}\s+Known limitations\b", text, re.M | re.I):
        out.append("missing heading 'Known limitations'")
    cmp_m = re.search(r"^(#{1,6})\s+.*comparison.*$", text, re.M | re.I)
    if not cmp_m:
        out.append("missing the comparison section (AC-2.2)")
    prose = strip_code(text)
    for m in re.finditer(r"\b(TBD|TODO)\b", prose):
        out.append(f"placeholder {m.group(1)}")
    for m in re.finditer(r"<([^<>\n]+)>", prose):
        inner = m.group(1)
        if re.match(r"https?://", inner) or re.match(r"/?(br|details|summary|kbd|sub|sup)\b", inner, re.I):
            continue
        out.append(f"placeholder <{inner}>")
    for m in re.finditer(r"actions/runs/\d+", text):
        if not re.search(r"https://github\.com/[\w.-]+/[\w.-]+/$", text[:m.start()]):
            out.append(f"run reference {m.group(0)} is not a full URL")
    for line in text.splitlines():
        if line.lstrip().startswith("|") and "FINDING" in line and \
                not re.search(r"follow[-_ ]up:\s*[^\s|]", line, re.I):
            out.append("FINDING row without 'follow-up: <link>': " + line.strip()[:80])
    if "/Users/" in text:
        out.append("the record contains a local home path")
    if a.data_dir:
        if not os.path.isdir(a.data_dir):
            raise Undetermined(f"{a.data_dir} is not a directory")
        dv, costs = lint_data(a.data_dir)
        out += dv
        if cmp_m:
            level = len(cmp_m.group(1))
            rest = text[cmp_m.end():]
            nxt = re.search(rf"^#{{1,{level}}}\s", rest, re.M)
            section = rest[:nxt.start()] if nxt else rest
            for fig in sorted(set(re.findall(r"\$(\d+\.\d{2})", section))):
                if fig not in costs:
                    out.append(f"comparison figure ${fig} appears in no data file")
    if out:
        return "LINT FAILED\n" + "\n".join(f"- {v}" for v in out), 1, None
    return "LINT OK" + ("" if a.data_dir else " (data checks skipped: no --data-dir)"), 0, None


# ── entry point ─────────────────────────────────────────────────────────────────────
def build_parser():
    p = argparse.ArgumentParser(prog="pilot-evidence.py", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, json_out=True):
        s = sub.add_parser(name)
        s.set_defaults(fn=fn)
        if json_out:
            s.add_argument("--json", metavar="PATH", help="also write the allowlisted data here")
        return s
    s = add("runs", cmd_runs)
    s.add_argument("--repo", required=True)
    s.add_argument("--sha", required=True)
    s.add_argument("--workflow")
    s.add_argument("--noop-markers", action="store_true")
    s.add_argument("--expected-skip", action="append", default=[], metavar="REGEX",
                   help="a SKIPPED job whose name matches counts as green and is recorded as an "
                        "expected skip; repeatable; never applies to a failed or cancelled job")
    s = add("case", cmd_case)
    for k in ("repo", "pr", "case", "job", "step", "log", "mutation"):
        s.add_argument(f"--{k}", required=True)
    s.add_argument("--follow-up", dest="follow_up")
    s = add("sessions", cmd_sessions)
    s.add_argument("files", nargs="+")
    s.add_argument("--label", required=True)
    s.add_argument("--plugin-version")
    s.add_argument("--pilot-base-sha")
    s = add("feature", cmd_feature)
    s.add_argument("--spec-dir", required=True)
    s.add_argument("--tier", required=True, choices=("production", "mvp"))
    s = add("upgrades", cmd_upgrades)
    s.add_argument("--repo", required=True)
    s.add_argument("--git-dir", required=True)
    s.add_argument("--commit", required=True, nargs="+")
    s = add("guard", cmd_guard)
    s.add_argument("--repo", required=True)
    s.add_argument("--run", required=True)
    s.add_argument("--watch", default="formula")
    s = add("lint", cmd_lint, json_out=False)
    s.add_argument("file")
    s.add_argument("--data-dir")
    return p


def main(argv=None):
    a = build_parser().parse_args(argv)  # argparse exits 2 on a usage error
    try:
        text, rc, data = a.fn(a)
        if getattr(a, "json", None) and data is not None:
            if a.cmd == "case":
                data = merge_case(a.json, data)
            write_json(a.json, data)
    except Undetermined as e:
        print(f"UNDETERMINED: {e}", file=sys.stderr)
        return 2
    print(text)
    return rc


if __name__ == "__main__":
    sys.exit(main())
