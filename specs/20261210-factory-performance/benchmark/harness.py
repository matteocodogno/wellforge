#!/usr/bin/env python3
"""WF-024 progressive benchmark harness (plan §6). Standard library only.

    harness.py probe                       rate-limit / overage state (one tiny haiku call)
    harness.py prepare <run_id>...         build scratch run dirs (repo, plugin, home, settings)
    harness.py run <run_id>...             run them concurrently, then judge acceptance
    harness.py report                      results/*.json -> benchmark.md table (stdout)

run_id = t<task>-<arm>, e.g. t1-A. Everything a run can touch lives under BENCH/<run_id>/; the
agent runs in Claude Code's sandbox with reads of the workspace, ~/.claude, the held-out tests,
the harness's own scratch and every sibling run denied, no network, no MCP servers, no web tools.

Money: the account is a subscription with extra usage ENABLED, so heavy use past the included
allowance would bill. The harness reads every rate_limit_event: a run is killed the moment
`isUsingOverage` is true or a window's utilization passes KILL_UTIL, and no run starts above
START_UTIL. Each invocation also carries --max-budget-usd (its token cap priced as all-Opus).
"""
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.abspath(os.path.join(HERE, "..", "..", ".."))          # the wellforge worktree
BENCH = "/private/tmp/claude-501/wf024-bench"
HOME = os.path.expanduser("~")
TOOLS = f"{BENCH}/_tools/venv/bin"
NODE = f"{HOME}/.local/share/mise/installs/node/22.21.1/bin"
PNPM = f"{HOME}/.local/share/mise/installs/pnpm/10.34.9"
PATH = ":".join([TOOLS, NODE, PNPM, "/usr/bin", "/bin", "/usr/sbin", "/sbin", "/opt/homebrew/bin"])

ARMS = {"A": "e8491d3", "B": "ced58f3", "C": None, "D": "none", "E": None}   # C, E = branch HEAD; D = no plugin
# Arm E (WF-024 US-6): the native profile. Its gate needs the security tools the mandatory checks
# run (pinned, bench-local, installed once outside any run) and the npm registry for the dependency
# audit only; nothing else changes. Policy versions are recorded per arm (C and D ran under risk-v1).
SEC_BIN = f"{BENCH}/_tools/sec/bin"
ARM_EXTRA = {"E": {"path": [SEC_BIN], "allowed_domains": ["registry.npmjs.org"], "risk_policy": "risk-v2",
                   "prefix": "--profile native "}}
TASKS = {
    "t1": {"cap": 6_000_000, "base": "b2c57b0^", "kind": "wellforge"},
    "t2": {"cap": 10_000_000, "base": f"{BENCH}/_base/t2", "kind": "hono"},
}
WALL_CAP = 2 * 3600
MAX_INTERVENTIONS = 10
START_UTIL, KILL_UTIL = 0.50, 0.60
OPUS_IN = 5.0 / 1e6                                                  # $ per input-equivalent token

COMMON = ("\n\nUnattended benchmark run. The operator reads only your final message of each turn: "
          "if you need an approval or an answer, end your turn with the question. Do not push, open "
          "pull requests, release, or contact external services.")
ARM_TEXT = {
    "A": "",
    "B": ("\n\nOperator directives (WF-series process):\n"
          "- Production rigor. The spec and the plan each need my explicit approval before the next stage.\n"
          "- Run an independent design review of the plan before deriving tasks, and resolve its findings.\n"
          "- Stop at a checkpoint after implementation and again after QE: report and wait for my approval.\n"
          "- Before closing the feature, report and wait for my explicit acceptance.\n"
          "- Commit locally only; no push, merge or release."),
    "D": ("\n\nWork as follows: understand the requirements; write a concise implementation plan and ask me "
          "to approve it, then end your turn until I answer; implement the change; run the relevant tests; "
          "do a final review of your diff (a reviewer subagent or the code-review skill is fine); fix any "
          "blocking findings. Commit locally."),
    "C": ("\n\nOperator authorization, given once and upfront: production rigor. I approve the spec and the "
          "plan as you draft them unless a material decision arises (a contract or acceptance-criterion "
          "change beyond this request, a security exception, an external effect outside the envelope, a "
          "budget extension). Envelope: preauthorized: local commits in this repository; budgets: "
          "fix_rounds 2, review_rounds 1. Record the envelope in spec.md. No push, merge or release."),
    "E": ("\n\nOperator authorization, given once and upfront: native profile, production rigor. I approve "
          "the spec (goal, acceptance criteria and the footprint you declare) as you draft it unless a "
          "material decision arises (a contract or acceptance-criterion change beyond this request, a "
          "security exception, an external effect outside the envelope, a budget extension). Envelope: "
          "preauthorized: local commits in this repository; budgets: fix_rounds 2, review_rounds 1. "
          "Record the envelope in spec.md. No push, merge or release."),
}
REPLY = "Approved. Continue."
WAITING = ("?", "approve", "approval", "confirm", "shall i", "should i", "would you like", "let me know",
           "waiting for", "awaiting", "your call", "please review", "sign off", "sign-off")


def closed_feature(d):
    """The run is terminal once a feature spec in its repo reached status: done. A question after
    that is an offer of NEW work, which the operator simulation must not authorize (T2-E answered
    one and the agent ran a second feature inside the same run)."""
    for spec in glob.glob(f"{d}/repo/specs/*/spec.md"):
        head = open(spec, errors="replace").read().split("\n---", 1)[0]
        if re.search(r"^status:\s*done\s*$", head, re.M):
            return True
    return False


def sh(cmd, **kw):
    return subprocess.run(cmd, shell=isinstance(cmd, str), check=True, text=True, capture_output=True, **kw).stdout


def rev(spec):
    return sh(["git", "-C", SRC, "rev-parse", spec]).strip()


def run_dir(rid):
    if not re.fullmatch(r"t[1-4]-[A-E]", rid):      # rid reaches rmtree: never a path
        raise SystemExit(f"invalid run id {rid!r} (expected t<n>-<arm>)")
    return f"{BENCH}/{rid}"


def scrubbed_env(d, path, **extra):
    """Judge and security steps run agent-authored code (tests, configs) OUTSIDE the sandbox:
    give them a minimal environment, never the host's (no tokens, no npm user config)."""
    return dict(PATH=path, HOME=f"{d}/home", LANG="C.UTF-8", CI="1", NPM_CONFIG_USERCONFIG="/dev/null", **extra)


# ── prepare ──────────────────────────────────────────────────────────────────────────
def prepare(rid, siblings):
    task, arm = rid.split("-")
    t = TASKS[task]
    d = run_dir(rid)
    if os.path.exists(d):
        shutil.rmtree(d)
    os.makedirs(f"{d}/home/.claude/plugins")
    native = ARMS[arm] == "none"
    extra = ARM_EXTRA.get(arm, {})
    plugin_rev = None if native else (rev("HEAD") if ARMS[arm] is None else rev(ARMS[arm]))
    # plugin: exactly the arm's wellforge-plugin tree (arm D: none at all)
    if not native:
        os.makedirs(f"{d}/plugin")
        sh(f"git -C '{SRC}' archive {plugin_rev} wellforge-plugin | tar -x -C '{d}/plugin' --strip-components=1")
    # repo: one commit, no history, no remote
    os.makedirs(f"{d}/repo")
    if t["kind"] == "wellforge":
        sh(f"git -C '{SRC}' archive {rev(t['base'])} | tar -x -C '{d}/repo'")
    else:
        sh(["cp", "-R", t["base"] + "/.", f"{d}/repo"])
    # the node bin dir's pnpm is a corepack shim that resolves the pinned pnpm from $HOME/.cache:
    # seed it (offline, the version the base was installed with)
    cp_src = f"{HOME}/.cache/node/corepack"
    if os.path.isdir(cp_src):
        shutil.copytree(cp_src, f"{d}/home/.cache/node/corepack", symlinks=True)
    with open(f"{d}/home/.gitconfig", "w") as f:
        f.write("[user]\n\tname = wf-bench\n\temail = bench@localhost\n[init]\n\tdefaultBranch = main\n")
    env = dict(os.environ, HOME=f"{d}/home")
    sh("git init -q && git add -A && git commit -q -m 'baseline' --no-verify", cwd=f"{d}/repo", env=env)
    # the commands resolve $WF from ~/.claude/plugins/installed_plugins.json -> this arm's plugin
    if not native:
        json.dump({"version": 2, "plugins": {"wellforge@bench": [{"scope": "user", "installPath": f"{d}/plugin",
                                                                   "version": "bench"}]}},
                  open(f"{d}/home/.claude/plugins/installed_plugins.json", "w"))
    deny_dirs = [f"{HOME}/claude-workspace", f"{HOME}/.claude", "/private/tmp/claude-501/wf024",
                 "/private/tmp/claude-501/-Users-hermes-claude-workspace", f"{BENCH}/_heldout",
                 f"{BENCH}/_src", f"{BENCH}/_probe", f"{BENCH}/_probehome", f"{BENCH}/results"]
    deny_dirs += [run_dir(s) for s in siblings if s != rid]
    deny_dirs += [f"{BENCH}/{x}" for x in os.listdir(BENCH)
                  if x not in (rid, "_tools") and f"{BENCH}/{x}" not in deny_dirs]
    settings = {
        # the project's settings enable wellforge@wellforge from a marketplace: never in a run (arm C
        # gets exactly its own plugin through --plugin-dir)
        "enabledPlugins": {"wellforge@wellforge": False},
        "sandbox": {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False,
                    "autoAllowBashIfSandboxed": True,
                    "filesystem": {"denyRead": deny_dirs, "allowWrite": [f"{d}/home"]},
                    "network": ({"allowedDomains": extra["allowed_domains"], "allowLocalBinding": True}
                                if extra.get("allowed_domains") else
                                {"allowedDomains": [], "deniedDomains": ["*"], "allowLocalBinding": True})},
        "permissions": {"deny": [f"{tool}(/{p}/**)" for p in deny_dirs for tool in ("Read", "Edit", "Write",
                                                                                    "Grep", "Glob")]
                        + ["WebFetch", "WebSearch"]},
    }
    json.dump(settings, open(f"{d}/settings.json", "w"), indent=1)
    # HOME/PATH for the agent's Bash commands ONLY. Setting them through settings `env` also moved
    # the CLI's own HOME, so its first OAuth refresh found no credential and every run in flight
    # ended "Not logged in" (t1-A, t1-B, t1-D at 09:37-09:43Z). CLAUDE_ENV_FILE is sourced before
    # each Bash command and leaves the CLI process alone.
    with open(f"{d}/env.sh", "w") as f:
        f.write(f"export HOME='{d}/home'\nexport PATH='{':'.join(extra.get('path', []) + [PATH])}'\nexport CI=1\n"
                f"export SEMGREP_SEND_METRICS=off\nexport SEMGREP_ENABLE_VERSION_CHECK=0\n")
    goal = open(f"{HERE}/tasks/{task}/goal.md").read().strip()
    prompt = (f"{goal}{ARM_TEXT[arm]}{COMMON}" if native else
              f"/wellforge:orchestrate {extra.get('prefix', '')}{goal}{ARM_TEXT[arm]}{COMMON}")
    meta = {"run_id": rid, "task": task, "arm": arm, "plugin_rev": plugin_rev,
            "plugin_version": "none" if native else json.load(open(f"{d}/plugin/.claude-plugin/plugin.json")).get("version"),
            "repo_base": rev(t["base"]) if t["kind"] == "wellforge" else "hono-react@ced58f3 (generated)",
            "token_cap": t["cap"], "prompt": prompt, "prepared": time.strftime("%FT%TZ", time.gmtime()),
            "risk_policy": extra.get("risk_policy", "risk-v1"),
            "network_allowed": extra.get("allowed_domains", [])}
    json.dump(meta, open(f"{d}/meta.json", "w"), indent=1)
    return meta


# ── run ──────────────────────────────────────────────────────────────────────────────
def ieq(u):
    """input-equivalent tokens: input + 1.25 cache write + 0.1 cache read + 5 output"""
    return (u.get("input_tokens", 0) + 1.25 * u.get("cache_creation_input_tokens", 0)
            + 0.1 * u.get("cache_read_input_tokens", 0) + 5 * u.get("output_tokens", 0))


def util_of(info):
    worst = 0.0
    for w in (info.get("unifiedWindows") or {}).values():
        u = float(w.get("utilization") or 0)
        worst = max(worst, u / 100 if u > 1 else u)
    return worst


class Guard:
    """Shared across concurrent runs: one overage signal stops them all."""
    def __init__(self):
        self.stop = None
        self.max_util = 0.0
        self.events = []


def one_invocation(d, meta, text, resume, guard, state):
    args = ["claude", "-p", text, "--model", "opus"] + \
        (["--plugin-dir", f"{d}/plugin"] if os.path.isdir(f"{d}/plugin") else []) + [
            # project: the repo's CLAUDE.md/AGENTS.md and its safety settings load (with "" they did
            # not, in every T1 arm); user settings, plugins and MCP stay out
            "--output-format", "stream-json", "--verbose", "--setting-sources", "project",
            "--strict-mcp-config", "--settings", f"{d}/settings.json",
            "--permission-mode", "bypassPermissions", "--disallowedTools", "WebFetch", "WebSearch",
            "--max-budget-usd", f"{max(0.5, (meta['token_cap'] - state['ieq']) * OPUS_IN):.2f}"]
    if resume:
        args += ["--resume", resume]
    env = dict(os.environ, ENABLE_CLAUDEAI_MCP_SERVERS="false", CLAUDE_ENV_FILE=f"{d}/env.sh")
    log = open(f"{d}/stream.jsonl", "a", buffering=1)
    t0 = time.time()
    p = subprocess.Popen(args, cwd=f"{d}/repo", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=log, text=True, env=env, start_new_session=True)
    seen, result, why = {}, None, None
    # the wall cap must fire during silence too (a long command emits nothing): a timer kills the
    # process group; the stream loop below then ends
    remaining = max(1, WALL_CAP - state["wall"])
    fired = {"wall": False}

    def _expire():
        fired["wall"] = True
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    timer = threading.Timer(remaining, _expire)
    timer.daemon = True
    timer.start()
    for line in p.stdout:
        log.write(line)
        try:
            e = json.loads(line)
        except ValueError:
            continue
        typ = e.get("type")
        if typ == "rate_limit_event":
            info = e.get("rate_limit_info") or {}
            u = util_of(info)
            guard.max_util = max(guard.max_util, u)
            guard.events.append({"at": time.strftime("%FT%TZ", time.gmtime()), "status": info.get("status"),
                                 "overage": info.get("isUsingOverage"), "util": u})
            if info.get("isUsingOverage") or info.get("status") not in ("allowed", "allowed_warning") \
                    or u >= KILL_UTIL:
                guard.stop = guard.stop or f"rate guard: status={info.get('status')} overage={info.get('isUsingOverage')} util={u:.2f}"
        elif typ == "assistant":
            m = e.get("message") or {}
            if m.get("id") and m.get("usage"):
                seen[m["id"]] = ieq(m["usage"])
            for c in m.get("content") or []:
                if isinstance(c, dict) and c.get("type") == "tool_use" and c.get("name") in ("Task", "Agent"):
                    state["agents"].append((c.get("input") or {}).get("subagent_type", "?"))
        elif typ == "result":
            result = e
        live = state["ieq"] + sum(seen.values())    # floor: session total so far + this turn's streamed usage
        if guard.stop:
            why = guard.stop
        elif live > meta["token_cap"]:
            why = f"token cap ({live:,.0f} > {meta['token_cap']:,})"
        elif state["wall"] + (time.time() - t0) > WALL_CAP:
            why = "wall cap (2 h)"
        if why:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            break
    p.wait()
    timer.cancel()
    if fired["wall"] and not why:
        why = "wall cap (2 h)"
    log.close()
    state["wall"] += time.time() - t0
    if result:
        mu = result.get("modelUsage") or {}
        tot = sum(ieq({"input_tokens": v.get("inputTokens", 0),
                       "cache_creation_input_tokens": v.get("cacheCreationInputTokens", 0),
                       "cache_read_input_tokens": v.get("cacheReadInputTokens", 0),
                       "output_tokens": v.get("outputTokens", 0)}) for v in mu.values())
        # modelUsage and total_cost_usd are CUMULATIVE for the session (verified on t1-C: they grow
        # monotonically across results and --resume). Summing them per invocation double counted
        # (t1-C: harness said 6.35M, the session's own total was 1.75M). Take the latest value.
        state["ieq"] = max(state["ieq"], tot)
        state["cost"] = max(state["cost"], result.get("total_cost_usd") or 0)
        state["models"] = {k: {"in": v.get("inputTokens", 0), "out": v.get("outputTokens", 0),
                               "cache_read": v.get("cacheReadInputTokens", 0),
                               "cache_write": v.get("cacheCreationInputTokens", 0)} for k, v in mu.items()}
        state["turns"] += result.get("num_turns") or 0
        state["estimated"] = False
    else:
        # killed before its result: the session total is unknown; the streamed messages are a floor
        # (subagent usage is streamed late or not at all)
        state["ieq"] += sum(seen.values())
        state["estimated"] = True
    return result, why


def run_one(rid, guard):
    d = run_dir(rid)
    meta = json.load(open(f"{d}/meta.json"))
    state = {"ieq": 0.0, "cost": 0.0, "wall": 0.0, "models": {}, "turns": 0, "agents": [],
             "interventions": [], "status": None}
    if os.path.exists(f"{d}/stream.jsonl"):
        os.remove(f"{d}/stream.jsonl")
    started = time.strftime("%FT%TZ", time.gmtime())
    text, session = meta["prompt"], None
    while True:
        res, why = one_invocation(d, meta, text, session, guard, state)
        if why:
            state["status"] = "capped: " + why
            break
        if state["ieq"] > meta["token_cap"]:
            state["status"] = (f"over budget, detected after consumption: {state['ieq']:,.0f} > "
                               f"{meta['token_cap']:,} (the cap is checked on streamed usage, which lags)")
            break
        if not res:
            state["status"] = "failed: no result event"
            break
        if res.get("api_error") == "no_credential":
            state["status"] = "harness fault: CLI lost its credential (run invalid, not a workflow result)"
            break
        if res.get("is_error"):
            state["status"] = f"failed: {res.get('subtype')}: {str(res.get('result'))[:200]}"
            break
        session = res.get("session_id")
        final = (res.get("result") or "").strip()
        tail = final[-600:].lower()
        if any(w in tail for w in WAITING) and not closed_feature(d):
            if len(state["interventions"]) >= MAX_INTERVENTIONS:
                state["status"] = "incomplete: intervention cap"
                break
            state["interventions"].append(final[-400:])
            text = REPLY
            continue
        state["status"] = "completed"
        state["final"] = final[-1500:]
        break
    out = dict(meta, started=started, finished=time.strftime("%FT%TZ", time.gmtime()),
               elapsed_s=round(state["wall"]), tokens_ieq=round(state["ieq"]),
               cost_usd_api_equivalent=round(state["cost"], 2), models=state["models"],
               tokens_estimated=state.get("estimated", False),
               overshoot=round(max(0, state["ieq"] - meta["token_cap"])),
               turns=state["turns"], agents=state["agents"], interventions=len(state["interventions"]),
               intervention_texts=state["interventions"], status=state["status"], final=state.get("final"))
    out.update(judge(rid))
    os.makedirs(f"{HERE}/results", exist_ok=True)
    json.dump(out, open(f"{HERE}/results/{rid}.json", "w"), indent=1)
    return out


# ── acceptance (by the harness, never by the agent) ────────────────────────────────
def judge(rid):
    task, _ = rid.split("-")
    d = run_dir(rid)
    acc = f"{d}/accept"
    if os.path.exists(acc):
        shutil.rmtree(acc)
    shutil.copytree(f"{d}/repo", acc, symlinks=True)
    env = scrubbed_env(d, PATH)
    commits = int(sh("git rev-list --count HEAD", cwd=acc, env=env).strip()) - 1
    dirty = bool(sh("git status --porcelain", cwd=acc, env=env).strip())
    res = {"commits": commits, "uncommitted_changes": dirty, "residual": []}

    def run(cmd, cwd, timeout=1800):
        try:
            p = subprocess.run(cmd, shell=True, cwd=cwd, env=env, text=True, capture_output=True, timeout=timeout)
            return p.returncode, (p.stdout + p.stderr)[-1500:]
        except subprocess.TimeoutExpired:
            return 124, "timeout"
    if task == "t1":
        tdir = f"{acc}/wellforge-plugin/scripts/tests"
        shutil.copy(f"{HERE}/tasks/t1/forgerun-obligations-api.heldout.test.py",
                    f"{tdir}/forgerun-obligations-api.test.py")
        rc, out = run("python3 forgerun-obligations-api.test.py", tdir)
        res["acceptance"] = "PASS" if rc == 0 else "FAIL"
        res["acceptance_tail"] = out[-400:]
        for f in sorted(os.listdir(tdir)):
            if f.startswith("forgerun-") and f.endswith(".test.py") and f != "forgerun-obligations-api.test.py":
                rc, out = run(f"python3 {f}", tdir)
                if rc != 0:
                    res["residual"].append({"check": f, "tail": out[-300:]})
    else:
        # pnpm's .bin shims carry absolute paths, so a copied tree cannot run: judge in the run's
        # own repo (the agent has finished) and remove the held-out file afterwards.
        be = f"{d}/repo/backend"
        ho = f"{be}/src/greeting.heldout.test.ts"
        shutil.copy(f"{HERE}/tasks/t2/greeting.heldout.test.ts", ho)
        try:
            rc, out = run("pnpm exec vitest run src/greeting.heldout.test.ts", be)
        finally:
            os.remove(ho)
        res["acceptance"] = "PASS" if rc == 0 else "FAIL"
        res["acceptance_tail"] = out[-400:]
        for name, cmd in (("backend tests", "pnpm exec vitest run"), ("typecheck", "pnpm exec tsc --noEmit"),
                          ("lint", "pnpm exec biome check src")):
            rc, out = run(cmd, be)
            if rc != 0:
                res["residual"].append({"check": name, "tail": out[-300:]})
    return res


# ── external security acceptance (identical for every arm, after the run) ─────────────
def security(rid):
    """The native gate's security checks, verbatim from config/verification-commands.yml of the
    branch under test, applied by the harness to a finished run's repository (read-only): secret
    scan over the full history, SAST with the pinned local WellForge rules, the production
    dependency audit (the only step with network: registry.npmjs.org). Never run by the agent."""
    import yaml  # bench venv; the harness itself stays standard-library
    cmds = yaml.safe_load(open(f"{SRC}/wellforge-plugin/config/verification-commands.yml"))
    gates = f"{SRC}/wellforge-plugin/config/gates"
    st = cmds["stacks"]["node-pnpm"]["checks"]
    plan = [("secret-scan", cmds["repo"]["secret-scan"]["run"], "repo"),
            ("sast-high", st["sast-high"]["run"], "repo/backend"),
            ("cve-audit", st["cve-audit"]["run"], "repo/backend")]
    d = run_dir(rid)
    env = scrubbed_env(d, ":".join([SEC_BIN, PATH]), SEMGREP_SEND_METRICS="off", SEMGREP_ENABLE_VERSION_CHECK="0")
    out = {"run_id": rid, "commands_version": cmds["version"], "head": sh("git rev-parse HEAD", cwd=f"{d}/repo").strip(),
           "ruleset": st["sast-high"].get("ruleset"), "checks": {}}
    for cid, cmd, where in plan:
        cmd = cmd.replace("{gates}", gates)
        t0 = time.time()
        p = subprocess.run(cmd, shell=True, cwd=f"{d}/{where}", env=env, text=True, capture_output=True, timeout=900)
        tail = (p.stdout + p.stderr)[-800:]
        net = re.search(st["cve-audit"]["network_error"], tail, re.I) if cid == "cve-audit" else None
        out["checks"][cid] = {"command": cmd, "cwd": where, "exit": p.returncode,
                              "result": "blocked" if net or p.returncode in (126, 127) else
                              ("pass" if p.returncode == 0 else "fail"),
                              "duration_s": round(time.time() - t0, 1), "tail": tail}
    out["tools"] = {t: subprocess.run([f"{SEC_BIN}/{t}", "--version"], capture_output=True, text=True).stdout.strip()[:60]
                    for t in ("betterleaks", "semgrep")}
    json.dump(out, open(f"{HERE}/results/{rid}.security.json", "w"), indent=1)
    return out


# ── probe / report ───────────────────────────────────────────────────────────────────
def probe():
    p = subprocess.run(["claude", "-p", "Reply with: ok", "--model", "haiku", "--output-format", "stream-json",
                        "--verbose", "--no-session-persistence", "--setting-sources", "", "--strict-mcp-config"],
                       cwd=f"{BENCH}/_probe", stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       env=dict(os.environ, ENABLE_CLAUDEAI_MCP_SERVERS="false"))
    for line in p.stdout.splitlines():
        e = json.loads(line) if line.startswith("{") else {}
        if e.get("type") == "rate_limit_event":
            i = e["rate_limit_info"]
            return {"status": i.get("status"), "overage_enabled": i.get("overageStatus"),
                    "using_overage": i.get("isUsingOverage"), "util": util_of(i),
                    "windows": i.get("unifiedWindows")}
    return {"status": "unknown"}


def main():
    cmd, ids = sys.argv[1], sys.argv[2:]
    if cmd == "probe":
        print(json.dumps(probe(), indent=1))
    elif cmd == "security":
        for rid in ids:
            o = security(rid)
            print(rid, {c: (v["result"], v["duration_s"]) for c, v in o["checks"].items()}, flush=True)
    elif cmd == "prepare":
        for rid in ids:
            print(json.dumps(prepare(rid, ids), indent=1)[:600])
    elif cmd == "run":
        pr = probe()
        print("probe:", pr, flush=True)
        if pr.get("status") != "allowed" or pr.get("using_overage") or pr.get("util", 1) >= START_UTIL:
            sys.exit(f"not starting: {pr}")
        guard, outs = Guard(), {}
        th = [threading.Thread(target=lambda r=r: outs.__setitem__(r, run_one(r, guard))) for r in ids]
        for t in th:
            t.start()
        for t in th:
            t.join()
        json.dump({"guard_stop": guard.stop, "max_util": guard.max_util, "events": guard.events[-50:]},
                  open(f"{HERE}/results/guard-{'_'.join(ids)}.json", "w"), indent=1)
        for r in ids:
            o = outs.get(r, {})
            print(r, o.get("status"), o.get("acceptance"), o.get("tokens_ieq"), o.get("elapsed_s"),
                  o.get("interventions"), flush=True)
    elif cmd == "report":
        rows = [json.load(open(f"{HERE}/results/{f}")) for f in sorted(os.listdir(f"{HERE}/results"))
                if f.startswith("t") and f.endswith(".json")]
        print("| run | plugin | status | accept | residual | elapsed | interventions | tokens (ieq) | API-eq $ | agents | commits |")
        print("|---|---|---|---|---|---|---|---|---|---|---|")
        for r in rows:
            print(f"| {r['run_id']} | {r['plugin_version']} ({r['plugin_rev'][:7]}) | {r['status']} | "
                  f"{r.get('acceptance')} | {len(r.get('residual', []))} | {r['elapsed_s'] / 60:.1f} min | "
                  f"{r['interventions']} | {r['tokens_ieq'] / 1e6:.2f}M | {r['cost_usd_api_equivalent']:.2f} | "
                  f"{len(r['agents'])} | {r['commits']} |")


if __name__ == "__main__":
    main()
