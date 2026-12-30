#!/usr/bin/env python3
"""Codex: a blocking hook that runs in BOTH copies decides the same and changes nothing (2.84.1).

With the Codex plugin's hooks and a project's own hooks both installed, every blocking hook
(pre-bash-guard, pre-file-guard, post-spec-guard, post-test-silencer-guard,
subagent-decisions-guard, stop-verify) runs twice per event: once from the plugin and once from
the project, because neither copy may hand a guard off to the other. That is only acceptable if
running a guard a second time is harmless. For each hook, on a refused and on an allowed event,
this fires the plugin's runner and then the project's runner with the same payload and checks:
  * the two copies return the same exit code (the same decision);
  * the second run changes nothing: worktree contents, git index, refs, HEAD and status are
    byte-for-byte what the first run left (and, for a refusal, what was there before it).

The project and plugin copies are the generated package's own files, from a throwaway copy, in
throwaway repositories (codex-handoff.test.py's World). Needs jq and pyyaml (the done gate);
CI runs it with `uv run --with pyyaml`. No network.
Run: uv run --with pyyaml python scripts/tests/codex-duplicate-guards.test.py
"""
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("codex_handoff", os.path.join(HERE, "codex-handoff.test.py"))
H = importlib.util.module_from_spec(spec)
spec.loader.exec_module(H)
codex_fake = H.codex_fake
FAILS = 0
PASSES = 0


def case(name, ok, detail=""):
    global FAILS, PASSES
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else f"  -- {str(detail)[-500:]}"))
    PASSES += ok
    FAILS += not ok


def git(w, repo, *args):
    return subprocess.run(["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t",
                           "-c", "commit.gpgsign=false", *args], cwd=repo, env=w.env,
                          capture_output=True, text=True)


def snapshot(w, repo):
    """Everything a hook could change: file contents (outside .git), index, refs, HEAD, status."""
    files = {}
    for dp, dns, fns in os.walk(repo):
        dns[:] = sorted(d for d in dns if d != ".git")
        for f in fns:
            p = os.path.join(dp, f)
            with open(p, "rb") as fh:
                files[os.path.relpath(p, repo)] = hashlib.sha256(fh.read()).hexdigest()
    idx = os.path.join(repo, ".git", "index")
    return {"files": files,
            "index": hashlib.sha256(open(idx, "rb").read()).hexdigest() if os.path.exists(idx) else None,
            "refs": git(w, repo, "for-each-ref", "--format=%(refname) %(objectname)").stdout,
            "head": git(w, repo, "rev-parse", "HEAD").stdout,
            "status": git(w, repo, "status", "--porcelain=v1", "--untracked-files=all").stdout}


def runners(w, repo):
    return ((os.path.join(w.native, "hooks", "run-hook.sh"), w.native),
            (os.path.join(repo, ".codex", "wellforge", "hooks", "run-hook.sh"), None))


def fire(w, runner, plugin_root, repo, hook, payload):
    env = dict(w.env, CLAUDE_PROJECT_DIR=repo)
    if plugin_root:
        env["PLUGIN_ROOT"] = plugin_root
    payload = {"session_id": "s", "cwd": repo, **payload}
    r = subprocess.run(["bash", runner, hook], input=json.dumps(payload), capture_output=True,
                       text=True, cwd=repo, env=env, timeout=300)
    return r.returncode


def twice(w, repo, label, hook, payload, want):
    before = snapshot(w, repo)
    (nat, nroot), (proj, _) = runners(w, repo)
    rc1 = fire(w, nat, nroot, repo, hook, payload)
    after1 = snapshot(w, repo)
    rc2 = fire(w, proj, None, repo, hook, payload)
    after2 = snapshot(w, repo)
    case(f"{hook}, {label}: both copies decide {want}", rc1 == want and rc2 == want, f"plugin={rc1} project={rc2}")
    diff = sorted(k for k in after1 if after1[k] != after2[k])
    case(f"{hook}, {label}: the second run changes nothing", after1 == after2, diff)
    if want == 2:
        case(f"{hook}, {label}: a refusal changes nothing at all", before == after1,
             sorted(k for k in before if before[k] != after1[k]))


def patch(kind, path, body="+x\n"):
    return f"*** Begin Patch\n*** {kind} File: {path}\n{body}*** End Patch"


def done_project(w, name, checked, total):
    repo, _ = w.project(name, hooks=True)
    os.makedirs(os.path.join(repo, "specs", "001-x"), exist_ok=True)
    os.makedirs(os.path.join(repo, ".forge", "runs"), exist_ok=True)
    spec_md = os.path.join(repo, "specs", "001-x", "spec.md")

    def spec_at(status):
        open(spec_md, "w").write(f"---\nid: 001\nslug: x\nstatus: {status}\nrigor: production\n"
                                 + ("done: 2026-09-20\n" if status == "done" else "") + "---\n\n# X\n")
    spec_at("in-progress")
    open(os.path.join(repo, "specs", "001-x", "tasks.md"), "w").write(
        "---\nspec: 001\n---\n\n" + "".join(f"- [x] T{i + 1}: done\n" for i in range(checked))
        + "".join(f"- [ ] T{i + 1}: todo\n" for i in range(checked, total)))
    open(os.path.join(repo, ".forge", "runs", "r1.json"), "w").write(json.dumps({
        "schema": "wellforge-run/v1", "run_id": "r1", "command": "implement", "feature": "001-x",
        "rigor": "production", "started": "2026-09-01T10:00:00Z", "finished": "2026-09-01T10:30:00Z",
        "agents": [], "drift_events": [], "verdicts": {"qe": "PASS", "security": "PASS", "eval": "PASS"}}))
    open(os.path.join(repo, "specs", "001-x", "eval-report.md"), "w").write(
        "---\nspec: 001\nverdict: PASS\nscore: 90\n---\n")
    os.makedirs(os.path.join(repo, "src"), exist_ok=True)
    open(os.path.join(repo, "src", "a.test.ts"), "w").write("it('a', () => {})\n")
    git(w, repo, "add", "-A")
    git(w, repo, "commit", "-qm", "fixture")
    spec_at("done")
    return repo


def main():
    if not shutil.which("jq") or not shutil.which("git"):
        print("SKIP: jq or git missing (the guards degrade without jq; see guard-degraded tests)")
        return 0
    try:
        import yaml  # noqa: F401
    except ImportError:
        print("FAIL: pyyaml is required (run with `uv run --with pyyaml`)")
        return 1
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="wf-dup-"))
    try:
        w = H.World(tmp)
        good = done_project(w, "good", 2, 2)
        bad = done_project(w, "bad", 1, 3)
        # Both copies are delivered: the runtime lists the plugin's and the project's hooks.
        w.runtime(codex_fake.plugin_hooks(w.native) + codex_fake.project_hooks(good)
                  + codex_fake.project_hooks(bad))
        for repo in (good, bad):
            w.helper(repo, "record", "--root", repo)
        dotenv = "." + "env"

        print("duplicate blocking hooks — same decision, no second-run effect:")
        twice(w, good, "secret read", "pre-bash-guard",
              {"hook_event_name": "PreToolUse", "tool_name": "Bash",
               "tool_input": {"command": "cat " + dotenv}}, 2)
        twice(w, good, "harmless command", "pre-bash-guard",
              {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}}, 0)
        twice(w, good, "secret-file patch", "pre-file-guard",
              {"hook_event_name": "PreToolUse", "tool_name": "apply_patch",
               "tool_input": {"command": patch("Add", dotenv, "+FOO=1\n")}}, 2)
        twice(w, good, "ordinary patch", "pre-file-guard",
              {"hook_event_name": "PreToolUse", "tool_name": "apply_patch",
               "tool_input": {"command": patch("Add", "src/b.txt")}}, 0)
        spec_patch = {"hook_event_name": "PostToolUse", "tool_name": "apply_patch",
                      "tool_input": {"command": patch("Update", "specs/001-x/spec.md", "@@\n-status: in-progress\n+status: done\n")}}
        twice(w, good, "done with the gate met", "post-spec-guard", spec_patch, 0)
        twice(w, bad, "done with the gate unmet", "post-spec-guard", spec_patch, 2)
        open(os.path.join(good, "src", "a.test.ts"), "w").write("it.skip('a', () => {})\n")
        twice(w, good, "a test silenced", "post-test-silencer-guard",
              {"hook_event_name": "PostToolUse", "tool_name": "apply_patch",
               "tool_input": {"command": patch("Update", "src/a.test.ts", "@@\n-it('a'\n+it.skip('a'\n")}}, 2)
        open(os.path.join(good, "src", "a.test.ts"), "w").write("it('a', () => { /* changed */ })\n")
        twice(w, good, "a test edited, not silenced", "post-test-silencer-guard",
              {"hook_event_name": "PostToolUse", "tool_name": "apply_patch",
               "tool_input": {"command": patch("Update", "src/a.test.ts", "@@\n-x\n+y\n")}}, 0)
        git(w, good, "checkout", "--", "src/a.test.ts")
        twice(w, good, "no DECISIONS block", "subagent-decisions-guard",
              {"hook_event_name": "SubagentStop", "agent_type": "wf-backend-dev",
               "last_assistant_message": "Implemented T1."}, 2)
        twice(w, good, "with a DECISIONS block", "subagent-decisions-guard",
              {"hook_event_name": "SubagentStop", "agent_type": "wf-backend-dev",
               "last_assistant_message": "Implemented T1.\n\nDECISIONS: none — nothing was left open"}, 0)
        twice(w, good, "a clean tree", "stop-verify",
              {"hook_event_name": "Stop", "stop_hook_active": False}, 0)
        with open(os.path.join(good, "specs", "001-x", "spec.md"), "a") as f:
            f.write("\nA new requirement the tasks do not cover.\n")
        twice(w, good, "spec drift", "stop-verify", {"hook_event_name": "Stop", "stop_hook_active": False}, 2)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\ncodex duplicate guards: {PASSES} passed, {FAILS} failed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
