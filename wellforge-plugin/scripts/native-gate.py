#!/usr/bin/env python3
"""The native profile's gate (WF-024 US-6): PREPARE before implementation, VERIFY after it.

    native-gate.py prepare        --feature <slug> [--root .]
    native-gate.py record-review  --feature <slug> --file <reviewer output> --context <id> [--root .]
    native-gate.py verify         --feature <slug> [--also <check>...] [--root .]

Harness-neutral and deterministic: the coding agent plans, implements, tests and obtains a
review on its own; this script decides whether the outcome can be accepted. It never trusts a
report of a check: it runs the check itself, or reuses a record it wrote earlier whose evidence
still applies (forge-state.py `evidence_applies`, kind `checks`, plus an unchanged toolchain).
The decision itself is forge-state.py `native_done_gate()` — the single definition `/wellforge:done`
and `/wellforge:status` read too.

prepare   refuses a profile other than native, an undeclared/unknown footprint, a tier the
          profile does not run, and a critical declared or footprint risk (exit 3, before any
          implementation). Records `base:` (HEAD) once — it never moves an existing base — then
          checks that every mandatory check can execute here: tools on PATH, required package
          scripts, network for checks that need it. Not ready = exit 4, reported once.
verify    recomputes risk from the diff (added, modified, deleted and renamed paths, and the
          changed lines), scope, authorization, the review; runs each mandatory check that has
          no valid record; writes one run trace; prints the outcome. Exit 0 accepted,
          1 remediation required, 2 incomplete.

What it does NOT do: install tools, change sandbox or network settings, or turn a check that
cannot run into a pass or "not applicable". Trust boundary: records live in .forge/runs/ like
every other trace. A narrative PASS (a report, or a record from another producer) is ignored:
only records marked as produced by this script count. That marker, the records and this script
are worker-writable, so a hand-typed record and other deliberate
modification of gate-owned evidence is NOT resisted. The guarantee holds under trusted
execution only; untrusted autonomous runs need a trusted CI or independent verifier
(protected provenance and attestation are WF-010/WF-011 requirements).
"""
import argparse
import datetime
import glob
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
EXIT = {"accepted": 0, "remediation-required": 1, "incomplete": 2, "refused": 3, "not-ready": 4, "usage": 5,
        # WF-008C I13-P1: a delegated (--delegate-history) gate that found nothing to stop on is NOT an acceptance: it
        # exits here, and only the runner's binding of the trusted history verifier's verdict can turn it into one
        "pending-verifier": 6}
CHECK_TIMEOUT = int(os.environ.get("WF_NATIVE_CHECK_TIMEOUT", "1200"))
DOC_PATH = re.compile(r"(\.md|\.rst|\.adoc)$|^(docs|specs)/|(^|/)(LICENSE|CHANGELOG)[^/]*$", re.I)
COMMIT_TYPES = ["feat", "fix", "docs", "style", "refactor", "perf", "test", "build", "ci", "chore", "revert"]
SUBJECT = re.compile(rf"^({'|'.join(COMMIT_TYPES)})(\([\w .,/-]+\))?(!)?: .+")
EXEMPT = re.compile(r"^(Merge |Revert |fixup!|squash!|amend!)")


def _load_fs():
    sp = importlib.util.spec_from_file_location("wf_forge_state", os.path.join(HERE, "forge-state.py"))
    mod = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(mod)
    return mod


FS = _load_fs()


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def git(root, *args):
    r = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def load_commands():
    import yaml
    return yaml.safe_load(open(os.path.join(PLUGIN, "config", "verification-commands.yml")))


# ── feature ─────────────────────────────────────────────────────────────────────────────────────
def spec_goal(spec_path):
    """The authorized goal (AC-6.2: prepare resolves the goal) is what the committed, operator-
    approved spec states it to be. Read from its `## Goal` section (first paragraph), else from
    the spec's heading, the goal line of the spec-driven format. Neither is required on its own;
    None only when the spec states no goal at all, which prepare cannot resolve and so refuses.
    An empty `## Goal` section states nothing; it never borrows the next section's text."""
    try:
        text = open(spec_path, encoding="utf-8").read()
    except OSError:
        return None
    body = FS._split_frontmatter(text)[1] if text.startswith("---") else text
    m = re.search(r"^##\s+Goal\s*$(.*?)(?=^#{1,6}\s|\Z)", body, re.M | re.S)
    if m:
        para = next((p for p in re.split(r"\n\s*\n", m.group(1)) if p.strip()), "")
        if para.strip():
            return {"text": " ".join(para.split()), "from": "## Goal"}
    t = re.search(r"^#\s+(.+?)\s*$", body, re.M)
    return {"text": t.group(1), "from": "title"} if t else None


def find_feature(root, token):
    hits = [d for d in sorted(glob.glob(os.path.join(root, "specs", "*", "spec.md")))
            if token in os.path.basename(os.path.dirname(d))]
    if len(hits) != 1:
        raise SystemExit(f"native-gate: feature '{token}' resolves to {len(hits)} spec(s); give the full id-slug")
    spec = hits[0]
    rel = os.path.relpath(os.path.dirname(spec), root)
    text = open(spec, encoding="utf-8").read()
    import yaml
    fm = yaml.safe_load(FS._split_frontmatter(text)[0]) or {}
    for k in ("created", "approved", "done"):
        if k in fm and not isinstance(fm[k], str):
            fm[k] = str(fm[k])
    return spec, rel, fm, text


def set_frontmatter_field(spec, key, value):
    text = open(spec, encoding="utf-8").read()
    fm, body = FS._split_frontmatter(text)
    if re.search(rf"^{re.escape(key)}:", fm, re.M):
        return False
    fm = fm.rstrip("\n") + f"\n{key}: {json.dumps(value)}\n"   # quoted: an all-digit sha must stay a string
    open(spec, "w", encoding="utf-8").write(f"---{fm}---{body}")
    return True


def runs_of(root, slug):
    rr_spec = importlib.util.spec_from_file_location("wf_run_report", os.path.join(HERE, "run-report.py"))
    rr = importlib.util.module_from_spec(rr_spec)
    rr_spec.loader.exec_module(rr)
    runs_dir = os.path.join(root, ".forge", "runs")
    runs = rr.load_runs(runs_dir, "", []) if os.path.isdir(runs_dir) else []
    return [r for r in runs if (r.get("feature") or "") == slug]


def new_run_id(cmd, slug):
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")  # sortable within a second
    return f"{stamp}-native-{cmd}-{slug}"


def write_trace(root, slug, cmd, payload, started, run_id=None):
    runs_dir = os.path.join(root, ".forge", "runs")
    os.makedirs(runs_dir, exist_ok=True)
    run_id = run_id or new_run_id(cmd, slug)
    path = os.path.join(runs_dir, f"{run_id}.json")
    n = 1
    while os.path.exists(path):
        n += 1
        path = os.path.join(runs_dir, f"{run_id}-{n}.json")
    trace = {"schema": "wellforge-run/v3", "run_id": os.path.basename(path)[:-5], "command": f"native-gate {cmd}",
             "feature": slug, "producer": "native-gate", "profile": FS.NATIVE, "started": started,
             "finished": now(), "plugin_version": FS.plugin_version(), "agents": [], "verdicts": {}}
    trace.update(payload)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(trace, fh, indent=2)
        fh.write("\n")
    return trace


# ── where checks run ────────────────────────────────────────────────────────────────────────────
def stack_dirs(root, cmds):
    """{dir (project-relative, '' = root): stack} for every directory holding a stack's detect files."""
    out = {}
    stacks = cmds.get("stacks") or {}
    for d, subdirs, files in os.walk(root):
        subdirs[:] = [s for s in subdirs if s not in ("node_modules", ".git", ".forge", "dist", "build", ".venv")]
        for name, st in stacks.items():
            if all(f in files for f in st["detect"]):
                rel = os.path.relpath(d, root)
                out["" if rel == "." else rel] = name
                break
    return out


def owner(path, dirs):
    best = None
    for d in dirs:
        if d == "" or path == d or path.startswith(d + "/"):
            if best is None or len(d) > len(best):
                best = d
    return best


def touched_dirs(paths, dirs):
    """(touched stack dirs, paths no stack owns that are not documentation)."""
    touched, orphans = set(), []
    for p in paths:
        o = owner(p, dirs)
        if o is None:
            if not DOC_PATH.search(p):
                orphans.append(p)
        elif not DOC_PATH.search(p):
            touched.add(o)
    return sorted(touched), orphans


def footprint_paths(root, footprint):
    """The footprint as paths for stack resolution: each glob's literal prefix plus its matches. A directory keeps its
    trailing '/' so it is classified as the tree it names: `docs/**` is the documentation tree `docs/`, never a path `docs`
    no stack owns (DOC_PATH matches `docs/`, not `docs`), which made a docs-only footprint block every stack check."""
    out = []
    for g in footprint:
        lit = re.split(r"[*?\[]", g, maxsplit=1)[0]
        prefix = lit.rstrip("/")
        if not prefix:
            out.append(".")
        elif lit.endswith("/") or os.path.isdir(os.path.join(root, prefix)):
            out.append(prefix + "/")
        else:
            out.append(prefix)
        for h in glob.glob(os.path.join(root, g), recursive=True):
            rel = os.path.relpath(h, root)
            out.append(rel + "/" if os.path.isdir(h) and rel != "." else rel)
    return [p for p in out if p and p != "."] or ["."]


_VERSIONS = {}


def tool_version(tool):
    if tool not in _VERSIONS:
        v = None
        for args in (["--version"], ["version"]):
            try:
                r = subprocess.run([tool, *args], capture_output=True, text=True, timeout=60)
            except Exception:  # noqa: BLE001
                continue
            if r.returncode == 0 and (r.stdout or r.stderr).strip():
                v = (r.stdout or r.stderr).strip().splitlines()[0][:80]
                break
        _VERSIONS[tool] = v
    return _VERSIONS[tool]


def resolve(cid, cmds, sdir, stack):
    """(spec, reason) for check `cid` in stack dir `sdir` (None = a repo check). spec is None when
    no command is known: BLOCKED, never not-applicable."""
    if sdir is None:
        spec = (cmds.get("repo") or {}).get(cid)
    else:
        spec = ((cmds.get("stacks") or {}).get(stack) or {}).get("checks", {}).get(cid)
    if spec is None:
        where = "the repository root" if sdir is None else f"{sdir or '.'} ({stack})"
        return None, f"no command is known for {cid} at {where} (config/verification-commands.yml)"
    return spec, None


def toolchain(spec, stack_tools, cmds):
    tools = list(dict.fromkeys(list(stack_tools or []) + list(spec.get("tools") or [])))
    gates = os.path.join(PLUGIN, "config", "gates")
    gsha = hashlib.sha256()
    if "{gates}" in (spec.get("run") or ""):
        for f in sorted(glob.glob(os.path.join(gates, "**", "*"), recursive=True)):
            if os.path.isfile(f):
                gsha.update(open(f, "rb").read())
    desc = {"commands_version": cmds.get("version"), "run": spec.get("run") or spec.get("builtin"),
            "tools": {t: tool_version(t) for t in tools},
            "gates_sha256": gsha.hexdigest() if "{gates}" in (spec.get("run") or "") else None}
    return hashlib.sha256(json.dumps(desc, sort_keys=True).encode()).hexdigest()[:16], desc


def readiness(cid, spec, sdir, stack, cmds, root):
    """(ready, reason) — can this check execute here? Lightweight: tool presence, package scripts,
    and one probe for network checks. Never installs or reconfigures anything."""
    if spec.get("builtin"):
        return (shutil.which("git") is not None), "git"
    tools = list(((cmds.get("stacks") or {}).get(stack) or {}).get("tools") or []) + list(spec.get("tools") or [])
    if spec.get("same_as"):
        return True, f"same run as {spec['same_as']}"
    missing = [t for t in dict.fromkeys(tools) if shutil.which(t) is None]
    if missing:
        return False, f"tool(s) not on PATH: {', '.join(missing)}"
    if spec.get("needs_script"):
        try:
            scripts = json.load(open(os.path.join(root, sdir or "", "package.json"))).get("scripts") or {}
        except Exception:  # noqa: BLE001
            scripts = {}
        if spec["needs_script"] not in scripts:
            return False, f"package.json in {sdir or '.'} has no '{spec['needs_script']}' script"
    if spec.get("network"):
        res = execute(spec, sdir, root, timeout=120)
        if res["result"] == "blocked":
            return False, res["summary"]
    return True, "ready"


def execute(spec, sdir, root, timeout=CHECK_TIMEOUT):
    """Run one check. pass / fail / blocked, with duration and the output tail."""
    cwd = os.path.join(root, sdir or "")
    if spec.get("builtin"):
        return builtin(spec["builtin"], root)
    cmd = spec["run"].replace("{gates}", shlex.quote(os.path.join(PLUGIN, "config", "gates")))
    env = dict(os.environ, SEMGREP_SEND_METRICS="off", SEMGREP_ENABLE_VERSION_CHECK="0", CI="1")
    t0 = time.time()
    try:
        r = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return {"result": "blocked", "summary": f"timed out after {timeout}s", "duration_s": round(time.time() - t0, 1),
                "command": cmd, "cwd": sdir or "."}
    out = (r.stdout or "") + (r.stderr or "")
    res = {"duration_s": round(time.time() - t0, 1), "command": cmd, "cwd": sdir or ".", "exit": r.returncode,
           "tail": out[-1500:]}
    if r.returncode == 0:
        res.update(result="pass", summary="exit 0")
    elif r.returncode in (126, 127):
        res.update(result="blocked", summary=f"command not runnable (exit {r.returncode})")
    elif spec.get("network") and re.search(spec.get("network_error") or "$^", out, re.I):
        res.update(result="blocked", summary="network unavailable: " + re.search(spec["network_error"], out, re.I).group(0))
    else:
        last = [ln for ln in out.strip().splitlines() if ln.strip()][-3:]
        res.update(result="fail", summary=" | ".join(last)[:300])
    return res


def builtin(name, root):
    t0 = time.time()
    fm_base = os.environ.get("WF_NATIVE_BASE") or ""
    if not re.fullmatch(r"[0-9a-f]{7,64}", fm_base):
        return {"result": "blocked", "summary": "base is not a commit sha", "duration_s": 0}
    rng = f"{fm_base}..HEAD"
    if name == "linear-history":
        merges = git(root, "rev-list", "--merges", rng)
        if merges is None:
            return {"result": "blocked", "summary": f"git cannot list {rng}", "duration_s": 0}
        bad = merges.split()
        return {"result": "fail" if bad else "pass", "summary": f"{len(bad)} merge commit(s) in {rng}",
                "duration_s": round(time.time() - t0, 1), "command": f"git rev-list --merges {rng}"}
    if name == "commit-lint":
        log = git(root, "log", "--format=%s", rng)
        if log is None:
            return {"result": "blocked", "summary": f"git cannot list {rng}", "duration_s": 0}
        bad = [s for s in log.splitlines() if s and not EXEMPT.match(s) and not SUBJECT.match(s)]
        return {"result": "fail" if bad else "pass",
                "summary": (f"{len(bad)} non-conventional subject(s): " + "; ".join(bad[:3])) if bad else
                f"{len(log.splitlines())} subject(s) conform", "duration_s": round(time.time() - t0, 1),
                "command": f"git log --format=%s {rng} (Conventional Commits)"}
    return {"result": "blocked", "summary": f"unknown builtin {name}", "duration_s": 0}


def plan_checks(cids, cmds, root, paths, mandatory):
    """[(cid, sdir, stack, spec|None, reason)] — one entry per place each check must run.
    A stack check with no changed code in any stack directory is not applicable; changed code that
    no stack owns makes it blocked."""
    dirs = stack_dirs(root, cmds)
    touched, orphans = touched_dirs(paths, dirs)
    out = []
    for cid in cids:
        if cid in (cmds.get("repo") or {}):
            spec, why = resolve(cid, cmds, None, None)
            out.append((cid, None, None, spec, why))
            continue
        if orphans:
            out.append((cid, None, None, None, f"changed code no known stack owns ({', '.join(orphans[:3])}): "
                        f"no command for {cid} — blocked, not skipped"))
        if not touched and not orphans:
            out.append((cid, None, None, {"not_applicable": True}, "no changed code in a service directory"))
        for d in touched:
            spec, why = resolve(cid, cmds, d, dirs[d])
            out.append((cid, d, dirs[d], spec, why))
    # a check that is the same run as another goes after it, so it reuses that run
    return sorted(out, key=lambda e: bool(e[3] and e[3].get("same_as")))


# ── prepare ─────────────────────────────────────────────────────────────────────────────────────
def cmd_prepare(args):
    root = os.path.abspath(args.root)
    started = now()
    spec, rel, fm, _text = find_feature(root, args.feature)
    slug = os.path.basename(rel)
    profile, _src = FS.resolve_profile(fm, root)
    tier, _ = FS.resolve_tier(fm, root)
    refusals = []
    if profile != FS.NATIVE:
        refusals.append(f"profile is {profile}, not native — the full workflow applies")
    nprof = FS.catalogue_profiles().get(FS.NATIVE) or {}
    if tier not in nprof.get("tiers", []):
        refusals.append(f"the native profile does not run tier {tier}")
    a = FS.native_assessment(spec, fm, root, rel)
    # before implementation there is no base yet: the diff half of the assessment is not a reason
    a["reasons"] = [r for r in a["reasons"] if "no resolvable base" not in r]
    if not a["footprint"] or not a["footprint_assessed"]:
        refusals.append("footprint missing, empty or unknown: unknown impact never earns reduced verification")
    risk_now = max(a["declared"], a["footprint_risk"], key=FS.RISK_RANK.get)
    if risk_now not in nprof.get("risks", []):
        refusals.append(f"risk is {risk_now} before implementation — escalate: the full profile, or an operator "
                        f"authorization outside native ({'; '.join(a['reasons'][:3])})")
    if not a["acs"]:
        refusals.append("spec.md lists no acceptance criteria (- AC-n: ...)")
    goal = spec_goal(spec)
    if not goal:
        refusals.append("spec.md states no goal: prepare cannot resolve the authorized goal (AC-6.2); state it in a `## Goal` section or the spec heading")
    if any(g.startswith("/") or ".." in g.split("/") for g in a["footprint"] or []):
        refusals.append("footprint must be repo-relative globs (no absolute paths, no '..')")
    head_now = git(root, "rev-parse", "HEAD")
    head_now = head_now.strip() if head_now else None
    delegated = bool(getattr(args, "delegate_history", False))
    if delegated:
        # WF-008C I13 (isolated backend, depth-1 checkout): truncated history and the predating-work check are the
        # trusted history verifier's; nothing here is judged on the shallow boundary, and nothing is accepted on it
        pass
    elif a.get("history"):
        # truncated history: no predating verdict is possible (it would date every file to the shallow boundary)
        refusals.append("history incomplete: " + a["history"])
    else:
        refusals += a.get("predates") or (FS._predating_work(spec, root, head_now) if head_now and not fm.get("base")
                                          else [])
    obligations = FS.native_obligations(tier, root)
    if obligations is None:
        refusals.append("the native workflow definition is unreadable")
    elif obligations.get("policy_error"):
        refusals.append("project verification policy: " + obligations["policy_error"])
    result = {"feature": slug, "goal": goal, "tier": tier, "profile": profile,
              **({"delegated": ["history-assessment"]} if delegated else {}),
              "risk": {"effective": risk_now, "declared": a["declared"], "footprint": a["footprint_risk"], "security_surface": a["security_surface"], "policy": a["policy"],
              "reasons": a["reasons"][:6]}, "acs": a["acs"], "footprint": a["footprint"]}
    if refusals:
        result.update(outcome="refused", refusals=refusals)
        write_trace(root, slug, "prepare", {"native": {"prepare": result}, "result": "refused"}, started)
        print(json.dumps(result, indent=2))
        return EXIT["refused"]
    if not fm.get("base"):
        head = git(root, "rev-parse", "HEAD")
        set_frontmatter_field(spec, "base", head)
        fm["base"] = head
    cmds = load_commands()
    paths = footprint_paths(root, a["footprint"])
    checks = []
    blocked = []
    for cid, sdir, stack, cspec, why in plan_checks(obligations["mandatory"], cmds, root, paths,
                                                     obligations["mandatory"]):
        if delegated and cid in FS.HISTORY_CHECKS:
            # WF-008C I13: run by the trusted history verifier in its own pinned image (verify reports them `delegated`,
            # never passed); whether the WORKER image carries their tools says nothing about whether they can run
            ready, reason = True, "delegated: judged by the trusted history verifier (WF-008C I13)"
        elif cspec is None:
            ready, reason = False, why
        elif cspec.get("not_applicable"):
            ready, reason = True, why
        else:
            ready, reason = readiness(cid, cspec, sdir, stack, cmds, root)
        checks.append({"check": cid, "where": sdir if sdir is not None else "(repo)", "ready": ready, "reason": reason})
        if not ready:
            blocked.append(f"{cid} @ {sdir if sdir is not None else 'repo'}: {reason}")
    result.update(base=fm["base"], mandatory=obligations["mandatory"], repo_required=obligations["repo_required"],
                  advisory=sorted(c for c, m in obligations["modes"].items() if m == "advisory"),
                  readiness=checks, envelope=fm.get("envelope"),
                  outcome="ready" if not blocked else "not-ready", blocked=blocked)
    write_trace(root, slug, "prepare", {"native": {"prepare": result},
                                        "result": "completed" if not blocked else "blocked"}, started)
    print(json.dumps(result, indent=2))
    if blocked:
        print("\nNOT READY — mandatory verification cannot run here; implementing now would produce work "
              "that cannot be accepted. Report this once; continue only with explicit implementation-only "
              "authorization:\n  " + "\n  ".join(blocked), file=sys.stderr)
        return EXIT["not-ready"]
    return EXIT["pending-verifier"] if delegated else 0


# ── record-review ───────────────────────────────────────────────────────────────────────────────
NONE = re.compile(r"^\(?(none|n/a|-)\)?\.?$", re.I)   # the whole item: "none — but X" is an item


def parse_review(text):
    i = text.rfind("REVIEW:")
    if i < 0:
        raise SystemExit("native-gate: no REVIEW: block in the reviewer output")
    rec, key = {"acs": {}, "blocking": [], "notes": [], "security": []}, None
    for line in text[i + len("REVIEW:"):].splitlines():
        ln = line.strip().strip("`")
        if not ln:
            continue
        m = re.match(r"^(revision|verdict|acs|blocking|notes|security):\s*(.*)$", ln)
        if m:
            key, val = m.group(1), m.group(2).strip()
            if key in ("revision", "verdict"):
                # an unedited template ("PASS | FAIL") is no verdict
                rec[key] = "" if "|" in val else (val.split()[0] if val else "")
            elif val and key != "acs" and not NONE.match(val):
                rec[key].append(val)
            continue
        if ln.startswith("- ") and key:
            item = ln[2:].strip()
            if key == "acs":
                m2 = re.match(r"^\**(AC-[A-Za-z0-9.\-]+)\**\s*:\s*(.+)$", item)
                if m2:
                    rec["acs"][m2.group(1)] = m2.group(2)
            elif not NONE.match(item):
                rec[key].append(item)
    if rec.get("verdict") not in ("PASS", "FAIL"):
        raise SystemExit(f"native-gate: review verdict {rec.get('verdict')!r} is not PASS or FAIL")
    if not re.fullmatch(r"[0-9a-f]{7,64}", rec.get("revision") or ""):
        raise SystemExit("native-gate: the review names no revision sha")
    if rec["verdict"] == "PASS" and rec["blocking"]:
        rec["verdict"] = "FAIL"           # a PASS with blocking findings is not a pass
    return rec


def cmd_record_review(args):
    root = os.path.abspath(args.root)
    started = now()
    spec, rel, fm, _ = find_feature(root, args.feature)
    slug = os.path.basename(rel)
    rec = parse_review(open(args.file, encoding="utf-8").read())
    full = git(root, "rev-parse", rec["revision"] + "^{commit}")
    if not full:
        raise SystemExit(f"native-gate: review revision {rec['revision']} does not resolve")
    if not args.context or args.context in ("main-loop",):
        raise SystemExit("native-gate: --context must identify the reviewer's separate context (agent or session id)")
    pol = FS.evidence_policy()
    trace = write_trace(root, slug, "review", {
        "verdicts": {"review": rec["verdict"]},
        "evidence": {"review": {"revision": full, "environment": FS.current_environment("review", root),
                                "policy": (pol or {}).get("version"), "scope": "full", "context": args.context}},
        "review": {"acs": rec["acs"], "blocking": rec["blocking"], "notes": rec["notes"],
                   "security": rec["security"], "implementer": "main-loop"},
        "agents": [{"agent": "reviewer", "outcome": rec["verdict"].lower(), "context": args.context,
                    "model": args.model or "unknown", "effort": args.effort or "unknown"}],
        "result": "completed"}, started)
    print(json.dumps({"run_id": trace["run_id"], "verdict": rec["verdict"], "revision": full,
                      "acs": sorted(rec["acs"]), "blocking": rec["blocking"]}, indent=2))
    return 0


# ── verify ──────────────────────────────────────────────────────────────────────────────────────
def cmd_verify(args):
    root = os.path.abspath(args.root)
    started = now()
    t_all = time.time()
    spec, rel, fm, _ = find_feature(root, args.feature)
    slug = os.path.basename(rel)
    tier, _ = FS.resolve_tier(fm, root)
    pol = FS.evidence_policy()
    a = FS.native_assessment(spec, fm, root, rel)
    obligations = FS.native_obligations(tier, root)
    runs = runs_of(root, slug)
    head = git(root, "rev-parse", "HEAD")
    dirty = [p for p in (git(root, "status", "--porcelain", "--untracked-files=all") or "").splitlines()
             if p[3:] and not FS._bookkeeping_path(p[3:], rel)]
    checks, stop = {}, []
    delegated = bool(getattr(args, "delegate_history", False))
    allowed = (FS.catalogue_profiles().get(FS.NATIVE) or {}).get("risks", [])
    # delegated (WF-008C I13): the diff half of the risk, the history and the authorization are the trusted verifier's;
    # what this checkout CAN judge (the declared and footprint risk) still stops the work here
    risk_here = max(a["declared"], a["footprint_risk"], key=FS.RISK_RANK.get) if delegated else a["effective"]
    if risk_here not in allowed:
        stop.append(f"risk {risk_here}: affected work stops here (escalation)")
    if a.get("history") and not delegated:
        stop.append("history incomplete: no check runs on truncated history (" + a["history"] + ")")
    if a["authorization"]["changed"] and not delegated:
        stop.append("authorization changed since prepare")
    if dirty:
        stop.append(f"uncommitted changes ({', '.join(p[3:] for p in dirty[:3])}): evidence binds to a commit")
    if obligations and not stop:
        os.environ["WF_NATIVE_BASE"] = a["base"]
        cmds = load_commands()
        prior = FS._check_records(runs)
        wanted = list(obligations["mandatory"]) + [c for c in (args.also or []) if c not in obligations["mandatory"]]
        stack_tools = {n: s.get("tools") for n, s in (cmds.get("stacks") or {}).items()}
        done = {}
        # delegated: the changed paths are not knowable at depth 1, so every stack the AUTHORIZED footprint touches is
        # checked (a superset: the trusted verifier refuses a diff outside the footprint)
        paths = footprint_paths(root, a["footprint"]) if delegated else a["diff"]["paths"]
        for cid, sdir, stack, cspec, why in plan_checks(wanted, cmds, root, paths, obligations["mandatory"]):
            mandatory = cid in obligations["mandatory"]
            key = cid if sdir is None else f"{cid}@{sdir or '.'}"
            if delegated and cid in FS.HISTORY_CHECKS:
                res = {"result": "delegated", "summary": "judged by the trusted history verifier (WF-008C I13)",
                       "duration_s": 0}
            elif cspec is None:
                res = {"result": "blocked", "summary": why, "duration_s": 0}
            elif cspec.get("not_applicable"):
                res = {"result": "not-applicable", "summary": why, "duration_s": 0}
            elif cspec.get("same_as") and f"{cspec['same_as']}@{sdir or '.'}" in done:
                src = done[f"{cspec['same_as']}@{sdir or '.'}"]
                res = dict(src, summary=f"same run as {cspec['same_as']}: {src.get('summary')}", duration_s=0)
            else:
                run_spec = cspec if not cspec.get("same_as") else resolve(cspec["same_as"], cmds, sdir, stack)[0]
                tc, tdesc = toolchain(run_spec, stack_tools.get(stack), cmds)
                prev = prior.get(cid) or {}
                old = (prev.get("places") or {}).get(key)
                reuse = None
                if old and old.get("result") in ("pass", "not-applicable") and old.get("toolchain") == tc:
                    # the place record is bound by its check record's evidence (revision, environment,
                    # policy): reused only while no input changed since that revision
                    holds, _why = FS.check_record_holds({"evidence": prev.get("evidence")}, rel, root, pol)
                    reuse = old if holds else None
                if reuse:
                    res = dict(reuse, reused_from=(prior.get(cid) or {}).get("run_id"), duration_s=0)
                else:
                    ready, rwhy = readiness(cid, run_spec, sdir, stack, cmds, root) if not run_spec.get("network") \
                        else (True, "")
                    res = execute(run_spec, sdir, root) if ready else {"result": "blocked", "summary": rwhy,
                                                                        "duration_s": 0}
                    res["toolchain"], res["toolchain_desc"] = tc, tdesc
                    if run_spec.get("ruleset"):
                        res["ruleset"] = run_spec["ruleset"]
            res["mandatory"] = mandatory
            done[key] = res
            entry = checks.setdefault(cid, {"mandatory": mandatory, "places": {}})
            entry["places"][key] = res
        for cid, entry in checks.items():
            results = [p["result"] for p in entry["places"].values()]
            entry["result"] = ("delegated" if results and all(r == "delegated" for r in results) else
                               "fail" if "fail" in results else "blocked" if "blocked" in results else
                               "pass" if "pass" in results else "not-applicable")
            entry["summary"] = "; ".join(f"{k}: {p.get('summary')}" for k, p in entry["places"].items())[:600]
            entry["duration_s"] = round(sum(p.get("duration_s") or 0 for p in entry["places"].values()), 1)
            entry["evidence"] = {"revision": head, "environment": FS.current_environment("checks", root),
                                 "policy": (pol or {}).get("version"), "scope": "full"}
            entry["discretionary"] = not entry["mandatory"]
    payload = {"native": {"revision": head, "assessment": a, "checks": checks, "stopped": stop,
                          "mandatory": (obligations or {}).get("mandatory")}}
    # The decision: forge-state's native_done_gate over every run, this one included.
    run_id = new_run_id("verify", slug)
    probe = dict(payload, producer="native-gate", run_id=run_id, finished=now(), feature=slug)
    gate = FS.native_done_gate(tier, a, runs + [probe], rel, root, pol, obligations,
                               **({"delegated": True} if delegated else {}))
    if delegated:
        payload["native"]["delegated"] = gate.get("delegated")
        if gate["outcome"] == "accepted":           # never an acceptance on its own (I13-P1 item 7)
            gate = dict(gate, outcome="pending-verifier")
    payload["native"].update(outcome=gate["outcome"], failing=gate["failing"], classes=gate["classes"],
                             duration_s=round(time.time() - t_all, 1))
    payload["result"] = {"accepted": "completed", "remediation-required": "escalated"}.get(gate["outcome"], "partial")
    trace = write_trace(root, slug, "verify", payload, started, run_id)
    print(json.dumps({"run_id": trace["run_id"], "outcome": gate["outcome"], "revision": head,
                      "risk": {"effective": a["effective"], "policy": a["policy"], "reasons": a["reasons"][:6]},
                      "checks": {c: {"result": e["result"], "mandatory": e["mandatory"], "duration_s": e["duration_s"],
                                     "summary": e["summary"][:200]} for c, e in checks.items()},
                      "stopped": stop, "failing": gate["failing"],
                      **({"delegated": gate.get("delegated")} if delegated else {})}, indent=2))
    return EXIT[gate["outcome"]]


def main(argv=None):
    ap = argparse.ArgumentParser(prog="native-gate.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("prepare", "verify", "record-review"):
        p = sub.add_parser(name)
        p.add_argument("--feature", required=True)
        p.add_argument("--root", default=".")
        if name == "verify":
            p.add_argument("--also", nargs="*", help="discretionary checks to run and record (e.g. mutation)")
        if name in ("prepare", "verify"):
            # WF-008C I13: set ONLY by the runner for a gate attempt on an isolated backend (a depth-1 checkout). The
            # history-dependent assessment and checks are then reported as delegated, never as passed: acceptance needs
            # the trusted history verifier's bound verdict as well (forgesched/historyverify.py).
            p.add_argument("--delegate-history", action="store_true", help=argparse.SUPPRESS)
        if name == "record-review":
            p.add_argument("--file", required=True, help="the reviewer's output, ending with its REVIEW: block")
            p.add_argument("--context", required=True, help="the reviewer's separate context id (agent or session id)")
            p.add_argument("--model", help="the reviewer's model as the harness reported it (else recorded as unknown)")
            p.add_argument("--effort", help="the reviewer's reasoning effort as reported (else recorded as unknown)")
    args = ap.parse_args(argv)
    try:
        import yaml  # noqa: F401
    except ImportError:
        print("native-gate: pyyaml is required (uv run --with pyyaml python native-gate.py ...)", file=sys.stderr)
        return EXIT["usage"]
    return {"prepare": cmd_prepare, "verify": cmd_verify, "record-review": cmd_record_review}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
