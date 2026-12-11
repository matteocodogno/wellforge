#!/usr/bin/env python3
"""WF-009 live smoke: ONE real Claude Code `native-execute` attempt through the real WF-008A `run_attempt` (AC-12.1). NOT shipped, NEVER in CI.

Opt-in and paid. It is SKIPPED, with "This is not a verification", unless ALL of these hold:

* `WF009_LIVE=1`;
* `WF009_CLAUDE_CONFIG_DIR` names the runner's dedicated Claude Code config dir: an absolute, owner-only (0700) directory inside an
  owner-only parent (the parent is used as the WF-008A `harness_config_root`). There is no default: unset means skipped. The operator
  provisions it once through the official flow (`CLAUDE_CONFIG_DIR=<dir> claude auth login --claudeai`); WellForge never reads it;
* the `claude` binary is found (`WF009_CLAUDE`, an absolute path, or `claude` on PATH);
* `ClaudeCodeExecutionAdapter.readiness()` reports ready for that dir (a bounded, read-only `claude auth status`; no model call);
* the Python links SQLite >= 3.51.3 and a node interpreter passing `forge-worker.py check` exists.

When it runs, it performs exactly one attempt, with no retry:

1. a tiny fixture repository (one commit), a WF-007 store on a bare run repository, a `trusted_development` node record;
2. one task claimed and bound, like the runner's supervisor does (plan §11, R3);
3. the adapter plans `native-execute` with `--max-budget-usd 1` and the objective "create hello.txt containing hi";
4. WF-008A `run_attempt` on the HOST backend with the trusted envelope (`trusted_host`, the operator's authorization record,
   `network_policy=unrestricted`, `harness_config` = the config dir, A2; `lease_s`, A3), `wsinit.py` first as in the runner;
5. the captured output is decoded by the adapter.

It asserts and prints: readiness; that argv holds no secret; the decoded outcome (`success`); the session id (the one the launch
asked for); the model (actual or `unknown`); the usage snapshots; the cost, labelled `estimate`; and the attempt status. On macOS the
expected status is `termination_unverified` (plan §17 R2: WF-008A cannot prove that a host process group is gone there, so a runner
would hand the attempt to reconcile and a person); on Linux it is `completed`. A `termination_unverified` result still carries the
leader's exit and the full capture, so the decode treats the capture as complete only when the leader's exit was observed.

Evidence: when `WF009_LIVE_EVIDENCE` names a file, a short JSON record is written there. It holds no prompt, no transcript text and
no final text: ids, outcome, model, usage figures, the cost estimate, status and exit code only.

`--plumbing-check` runs the same path with a local stub in place of `claude` (it prints a recorded stream-json success and writes
hello.txt) and an injected readiness. It spends nothing and is NOT a verification of Claude Code: it only checks this file's wiring.

Run: WF009_LIVE=1 WF009_CLAUDE_CONFIG_DIR=<dir> [WF009_LIVE_EVIDENCE=<file>] python scripts/tests/forgesched-live.test.py
"""
import json
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(HERE))
SCRIPTS = os.path.join(REPO_ROOT, "wellforge-plugin", "scripts")
PLUGIN_DIR = os.path.join(REPO_ROOT, "wellforge-plugin")
RUNTIME = os.path.join(REPO_ROOT, "adapters", "runtime")
NATIVE_PLAN = os.path.join(PLUGIN_DIR, "config", "workflows", "compiled", "native", "production.plan.json")
WSINIT = os.path.join(SCRIPTS, "forgesched", "wsinit.py")
FIXTURE = os.path.join(HERE, "fixtures", "claude-code", "success.jsonl")
for _p in (SCRIPTS, os.path.join(SCRIPTS, "tests"), RUNTIME, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

PLUMBING = "--plumbing-check" in sys.argv[1:]
BUDGET_USD = 1.0
TIMEOUT_S = 900
LEASE_MARGIN_S = 120
OBJECTIVE = "Create a file named hello.txt at the repository root containing exactly the text hi. Change nothing else."
ACCEPTANCE = ("AC-1: hello.txt exists at the repository root and its content is hi",)
TOOLS = ("Read", "Write", "Edit", "Glob")
SECRET_SHAPES = (re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}"), re.compile(r"\bey[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}"),
                 re.compile(r"(?i)\b(api[_-]?key|token|secret|password)=\S+"))
SECRET_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")
GITENV = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)


def skip(why):
    print("# SKIPPED forgesched-live: %s. This is not a verification of the Claude Code adapter." % why)
    sys.exit(0)


def fail(msg):
    print("FAIL: %s" % msg)
    sys.exit(1)


def check(label, cond, shown=None):
    print("%s %s%s" % ("ok  " if cond else "FAIL", label, "" if shown is None else ": %s" % shown))
    if not cond:
        CHECKS["failed"] += 1


CHECKS = {"failed": 0}


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, check=True, env=GITENV).stdout.strip()


def owner_only_dir(path):
    try:
        st = os.lstat(path)
    except OSError:
        return False
    import stat
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == 0o700


def preconditions():
    """-> (claude, config_dir, adapter_kwargs, probe) or skip()."""
    if PLUMBING:
        return None
    if os.environ.get("WF009_LIVE") != "1":
        skip("WF009_LIVE=1 is not set (opt-in: one paid Claude Code attempt)")
    cfg = os.environ.get("WF009_CLAUDE_CONFIG_DIR")
    if not cfg:
        skip("WF009_CLAUDE_CONFIG_DIR is not set (the runner's dedicated config dir; there is no default)")
    if not os.path.isabs(cfg) or os.path.normpath(cfg) != cfg:
        skip("WF009_CLAUDE_CONFIG_DIR must be a normalized absolute path")
    if not owner_only_dir(cfg) or not owner_only_dir(os.path.dirname(cfg)):
        skip("WF009_CLAUDE_CONFIG_DIR and its parent must be owner-only (0700) directories of this user")
    claude = os.environ.get("WF009_CLAUDE") or shutil.which("claude")
    if not claude or not os.path.isabs(claude):
        skip("no claude binary (set WF009_CLAUDE to its absolute path)")
    return os.path.realpath(claude), cfg


def main():
    pre = preconditions()
    if sqlite3.sqlite_version_info < (3, 51, 3):
        skip("this Python links SQLite %s (< 3.51.3, the run store's floor)" % sqlite3.sqlite_version)
    import forgesched_scenlib as SL
    from forgerun import Store
    from forgeworker import node as N
    from forgeworker import run as RUN
    from wellforge_harness.claude_code import ClaudeCodeExecutionAdapter
    from wellforge_harness.execution import LaunchContext

    py = SL.protected_interpreter()
    if py is None:
        skip("no node interpreter passes `forge-worker.py check` and links SQLite >= 3.51.3")
    root = os.path.realpath(tempfile.mkdtemp(prefix="wf9live-"))
    os.chmod(root, 0o700)
    allow_sticky = SL.sticky(root)

    if PLUMBING:
        print("# PLUMBING CHECK: a local stub stands in for claude. This is NOT a verification of Claude Code.")
        harness_root = os.path.join(root, "harness")
        cfg = os.path.join(harness_root, "claude-code")
        os.makedirs(cfg, 0o700)
        os.chmod(harness_root, 0o700)
        claude = os.path.join(root, "bin", "claude")
        os.makedirs(os.path.dirname(claude), 0o700)
        with open(claude, "w") as f:
            f.write(STUB % {"python": py, "fixture": FIXTURE})
        os.chmod(claude, 0o700)
        from wellforge_harness.claude_code.probe import AuthStatus
        adapter = ClaudeCodeExecutionAdapter(claude=claude, plugin_dir=PLUGIN_DIR, config_dir=cfg, timeout_s=TIMEOUT_S,
                                             probe=lambda *_a: AuthStatus("ok", True, "stub"))
    else:
        claude, cfg = pre
        harness_root = os.path.dirname(cfg)
        adapter = ClaudeCodeExecutionAdapter(claude=claude, plugin_dir=PLUGIN_DIR, config_dir=cfg, timeout_s=TIMEOUT_S)

    # ── readiness (a bounded, read-only `claude auth status`; no model call) ─────────────────────────────────
    ready = adapter.readiness()
    if not ready.ready:
        shutil.rmtree(root, ignore_errors=True)
        skip("readiness is not ready (%s; action: %s)" % (ready.code, ready.action))
    check("readiness: ready", ready.ready)

    # ── node, fixture repository, run repository and store ──────────────────────────────────────────────────
    node_dir = os.path.join(root, "node")
    os.makedirs(node_dir, 0o700)
    N.provision(node_dir, profile="trusted_development", service_uid=os.geteuid(), interpreter=py, allow_sticky=allow_sticky)
    src = os.path.join(root, "src")
    os.makedirs(src)
    git(src, "init", "-q", "-b", "main")
    git(src, "config", "user.email", "live@localhost")
    git(src, "config", "user.name", "live")
    with open(os.path.join(src, "README.md"), "w") as f:
        f.write("WF-009 live smoke fixture.\n")
    git(src, "add", "-A")
    git(src, "commit", "-q", "-m", "chore: fixture")
    sha = git(src, "rev-parse", "HEAD")
    run_repo = os.path.join(root, "repo.git")
    subprocess.run(["git", "clone", "-q", "--bare", src, run_repo], check=True, capture_output=True, env=GITENV)
    os.chmod(run_repo, 0o700)
    runs_root, scratch_root = os.path.join(root, "attempts"), os.path.join(root, "scratch")
    for d in (runs_root, scratch_root):
        os.makedirs(d, 0o700)
    store = Store.open(run_repo)
    holder = "runner:%d:%d:live" % (os.geteuid(), os.getpid())
    run_id = store.create_run(request_id="live-run", feature="wf009-live", command="implement",
                              plan_path=NATIVE_PLAN)["run_id"]
    task_id = store.add_task(request_id="live-task", run_id=run_id, ref="live-execute", ref_kind="task")["task_id"]
    claim = store.claim(request_id="live-claim", task_id=task_id, holder=holder, duration_s=TIMEOUT_S + 2 * LEASE_MARGIN_S)
    attempt_id, token = claim["attempt_id"], claim["token"]
    store.bind_execution(request_id="live-bind", task_id=task_id, holder=holder, token=token, execution_id=attempt_id)

    # ── the launch plan ───────────────────────────────────────────────────────────────────────────────────
    ctx = LaunchContext(run_id=run_id, task_id=task_id, attempt_seq=claim["seq"], procedure="native-execute",
                        objective=OBJECTIVE, acceptance=ACCEPTANCE, workdir="/", tools=TOOLS, budget_usd=BUDGET_USD)
    plan = adapter.launch(ctx)
    argv = list(plan.argv)
    check("argv[0] is the absolute claude binary", argv[0] == claude)
    check("argv carries --max-budget-usd 1", "--max-budget-usd" in argv and argv[argv.index("--max-budget-usd") + 1] == "1")
    check("login mode: no credential name is required (no grant, no API key)", plan.required_credential_names == ())
    check("the config dir is a typed harness_config (A2), not an argv or env wrapper",
          plan.harness_config_dir == ("CLAUDE_CONFIG_DIR", cfg) and not any(a.startswith("CLAUDE_CONFIG_DIR=") for a in argv))
    leaked = [n for n in SECRET_ENV if os.environ.get(n) and any(os.environ[n] in a for a in argv)]
    shaped = [p.pattern for p in SECRET_SHAPES if any(p.search(a) for a in argv)]
    check("argv holds no secret (no secret-shaped value, no value of %s)" % "/".join(SECRET_ENV), not leaked and not shaped,
          {"env_values_found": leaked, "shapes_found": shaped})

    # ── one attempt through WF-008A run_attempt, host backend, trusted envelope ───────────────────────────
    lease_s = TIMEOUT_S + LEASE_MARGIN_S
    data = {"run_id": run_id, "task_id": task_id, "attempt_id": attempt_id, "holder": holder, "token": token,
            "repo": run_repo, "sha": sha, "state_dir": node_dir, "runs_root": runs_root, "scratch_root": scratch_root,
            "spec": {"argv": [py, "-I", "-S", WSINIT, "--repo", run_repo, "--sha", sha, "--"] + argv,
                     "timeout_s": TIMEOUT_S, "required_credential_names": [], "harness_config": list(plan.harness_config_dir)},
            "backend": "host", "network_policy": "unrestricted", "trusted_host": True,
            "authorization": {"authorized_by": "uid:%d" % os.geteuid(), "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "scope": "WF-009 live smoke, one attempt"},
            "authorized_by": "uid:%d" % os.geteuid(), "grants": [], "lease_s": lease_s, "harness_config_root": harness_root,
            "unattended": False}
    req = RUN.RunRequest.from_data(data)
    started = time.monotonic()
    res = RUN.run_attempt(req, timeout=lease_s + LEASE_MARGIN_S, env=RUN.Env(allow_sticky=allow_sticky), interpreter=py)
    elapsed = round(time.monotonic() - started, 1)
    status = (res or {}).get("status")
    exit_info = (res or {}).get("exit") or {}
    print("attempt: status=%s exit=%s elapsed_s=%s" % (status, exit_info.get("exit_code"), elapsed))
    if status in ("refused", "failed") and not exit_info:
        print("  error: %s" % json.dumps((res or {}).get("error"), sort_keys=True)[:600])

    # ── decode ──────────────────────────────────────────────────────────────────────────────────────────
    out_path = os.path.join(runs_root, run_id, attempt_id, "output.log")
    try:
        with open(out_path, "rb") as f:
            captured = f.read()
    except OSError:
        captured = None
    complete = status in ("completed", "termination_unverified") and exit_info.get("exit_code") is not None
    d = adapter.decode([captured], complete=complete) if captured is not None else None
    outcome = d.outcome if d else None
    check("decoded outcome", outcome == "success", outcome)
    check("session id is the one the launch asked for", d is not None and d.session_id == plan.session_id,
          d.session_id if d else None)
    model = d.model if d else "unknown"
    check("model (actual or unknown)", isinstance(model, str) and bool(model), model)
    usage = [dict(u) for u in (d.usage if d else ())]
    fig = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
    snapshots = [{k: u.get(k) for k in ("session_id", "model", "scope", "cost_kind", "cost_usd", "cumulative_across_resume") + fig}
                 for u in usage]
    check("usage snapshots (cumulative, per session and model)", len(snapshots) >= 1, json.dumps(snapshots, sort_keys=True))
    est = [u["cost_usd"] for u in usage if u.get("cost_kind") == "estimate" and u.get("cost_usd") is not None]
    cost_estimate = round(sum(est), 6) if est else None
    print("cost (estimate, list price as the CLI reports it; NOT actual spend): %s USD" % cost_estimate)
    check("no cost is labelled actual", all(u.get("cost_kind") in ("estimate", None) for u in usage))

    # ── status: platform-dependent (R2) ─────────────────────────────────────────────────────────────────
    if sys.platform == "darwin":
        expected = "termination_unverified"
        print("note (R2): on macOS WF-008A cannot prove a host process group is gone; a runner hands this attempt to "
              "reconcile, which cannot settle it, so the task goes to needs_human and the run's native verdict is unverified")
    else:
        expected = "completed"
    check("attempt status on %s" % sys.platform, status == expected, status)

    ws = (res or {}).get("workspace")
    hello = None
    if ws and os.path.isfile(os.path.join(ws, "hello.txt")):
        with open(os.path.join(ws, "hello.txt"), encoding="utf-8", errors="replace") as f:
            hello = f.read().strip() == "hi"
    print("objective (hello.txt == hi in the workspace): %s" % ("met" if hello else "not met" if hello is False else
                                                                  "not checked (no workspace left)"))

    evidence = {"schema": "wellforge-wf009-live/1", "kind": "plumbing-check (NOT a verification)" if PLUMBING else "live",
                "observed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "platform": "%s %s" % (platform.system(),
                                                                                                          platform.machine()),
                "readiness": {"ready": ready.ready}, "argv_secret_free": not leaked and not shaped,
                "budget_usd": BUDGET_USD, "procedure": "native-execute", "backend": "host",
                "run_id": run_id, "attempt_id": attempt_id, "session_id": d.session_id if d else None,
                "requested_session_id": plan.session_id, "outcome": outcome, "terminal_seen": d.terminal_seen if d else None,
                "model": model, "effort": d.effort if d else "unknown", "usage_snapshots": snapshots,
                "cost_estimate_usd": cost_estimate, "cost_kind": "estimate", "attempt_status": status,
                "expected_status": expected, "exit_code": exit_info.get("exit_code"), "elapsed_s": elapsed,
                "objective_met": hello, "checks_failed": CHECKS["failed"]}
    target = os.environ.get("WF009_LIVE_EVIDENCE")
    if target:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(evidence, f, indent=1, sort_keys=True)
            f.write("\n")
        print("evidence: %s" % target)
    store.close()
    print("state kept for inspection: %s" % root)
    print("\n%s" % ("PASS (plumbing only - NOT a verification of Claude Code)" if PLUMBING and not CHECKS["failed"] else
                    "PASS" if not CHECKS["failed"] else "%d check(s) failed" % CHECKS["failed"]))
    return 0 if not CHECKS["failed"] else 1


# The --plumbing-check stand-in for `claude`: prints the recorded success stream under the requested session id and writes hello.txt.
STUB = r'''#!%(python)s -I
import sys
argv = sys.argv[1:]
sid = argv[argv.index("--session-id") + 1]
with open("hello.txt", "w") as f:
    f.write("hi\n")
with open(%(fixture)r) as f:
    sys.stdout.write(f.read().replace("11111111-1111-4111-8111-111111111111", sid))
'''


if __name__ == "__main__":
    sys.exit(main())
