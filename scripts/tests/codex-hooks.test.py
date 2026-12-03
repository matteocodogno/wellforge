#!/usr/bin/env python3
"""The Codex adapter's hooks: the plugin's own scripts, driven by Codex-shaped payloads.

The Codex adapter does not reimplement a single rule — `adapters/codex/hooks/run-hook.sh`
translates a Codex payload and runs the unchanged plugin script. That is only true if the
translation is right, and the translation has exactly two jobs a mistake in which is silent:

  1. apply_patch. Codex edits files with one tool whose `tool_input.command` is patch text;
     the file hooks read `tool_input.file_path`. Miss a path and the guard sees nothing —
     which is indistinguishable from the guard finding nothing to refuse.
  2. The root. Codex runs hooks in the session cwd, which may be a subdirectory, and patch
     paths are relative to THAT. Resolve them against the root instead and every guard keyed
     on `specs/*/spec.md` misses from inside `specs/`.

So this suite generates the real adapter into a throwaway git repo and runs the COMMAND
STRINGS out of the generated `.codex/hooks.json` — the wiring, not just the runner — from
the root and from a subdirectory.

Run: python3 scripts/tests/codex-hooks.test.py   (needs pyyaml + jq; skips without jq)
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
GENERATOR = os.path.join(ROOT, "adapters", "codex", "generate.py")

ENV = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
ENV.pop("CLAUDE_PROJECT_DIR", None)     # Codex does not set it; the runner must
# Every case states its own mode. A CI runner exports CI=true, which makes every session
# unattended, so an "interactive" case would silently test the unattended path there.
for _k in ("CI", "WELLFORGE_UNATTENDED", "WELLFORGE_HOST", "WELLFORGE_ALLOW_DEGRADED"):
    ENV.pop(_k, None)
passed = failed = 0

SPEC = "---\nid: 001\ntitle: X\nstatus: in-progress\nrigor: production\n---\n# Spec\n- AC-1: a thing\n"


def case(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  ok    {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}")
        for line in str(detail).strip().splitlines()[-10:]:
            print(f"          {line}")


def git(repo, *args):
    subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t",
                    "-c", "commit.gpgsign=false", *args],
                   check=True, capture_output=True, text=True, env=ENV)


def write(repo, rel, text):
    path = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)


def new_repo(tmp):
    repo = os.path.join(tmp, "proj")
    os.makedirs(os.path.join(repo, "src"))
    git(repo, "init", "-q", "-b", "main", ".")
    write(repo, "specs/001-x/spec.md", SPEC)
    write(repo, "specs/001-x/tasks.md", "# Tasks\n- [ ] T1\n")
    write(repo, "src/a.ts", "export const a = 1\n")
    r = subprocess.run([sys.executable, GENERATOR, "--out", repo],
                       capture_output=True, text=True, env=ENV)
    if r.returncode != 0:
        sys.exit(f"generator failed:\n{r.stdout}\n{r.stderr}")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "chore: base")
    return repo


def commands(repo):
    """{hook-name: command string} exactly as the generated hooks.json wires them."""
    doc = json.load(open(os.path.join(repo, ".codex", "hooks.json")))
    out = {}
    for groups in doc["hooks"].values():
        for g in groups:
            for h in g["hooks"]:
                out[h["command"].rsplit(" ", 1)[1]] = h["command"]
    return out


def fire(repo, cmd, payload, cwd=None, env=None, raw=None):
    cwd = cwd or repo
    payload = {"session_id": "s1", "cwd": cwd, "model": "gpt-5.4", **payload}
    data = raw if raw is not None else json.dumps(payload)
    return subprocess.run(["/bin/bash", "-c", cmd], input=data, cwd=cwd,
                          capture_output=True, text=True, env=env or ENV)


def path_env(tmp, name, *extra, **vars):
    """ENV whose PATH holds symlinks to a fixed tool set: no jq, and python3 only if asked."""
    d = os.path.join(tmp, f"path-{name}")
    os.makedirs(d, exist_ok=True)
    for t in ("bash sh git cat sed grep awk tr head cut sort dirname basename env mktemp rm "
              "date wc uname printf " + " ".join(extra)).split():
        src = shutil.which(t)
        if src and not os.path.exists(os.path.join(d, t)):
            os.symlink(src, os.path.join(d, t))
    return dict(ENV, PATH=d, **vars)


def patch(*lines):
    return {"hook_event_name": "PreToolUse", "tool_name": "apply_patch",
            "tool_input": {"command": "\n".join(["*** Begin Patch", *lines, "*** End Patch"])}}


def bash(command):
    return {"hook_event_name": "PreToolUse", "tool_name": "Bash",
            "tool_input": {"command": command}}


def main():
    if not shutil.which("jq"):
        print("  SKIP: jq not on PATH — the hooks need it (and so does Claude Code's)")
        return 0
    tmp = tempfile.mkdtemp(prefix="wf-codex-hooks-")
    try:
        repo = new_repo(tmp)
        cmd = commands(repo)
        sub = os.path.join(repo, "specs")

        case("hooks.json wires the nine ported hooks",
             sorted(cmd) == sorted(["session-start", "pre-bash-guard", "pre-file-guard",
                                    "post-lint", "post-spec-guard", "post-test-silencer-guard",
                                    "stop-verify", "trace-subagent", "subagent-decisions-guard"]),
             sorted(cmd))

        # ── pre-bash-guard: unchanged script, Codex payload ──────────────────────────
        r = fire(repo, cmd["pre-bash-guard"], bash("rm -rf ~"))
        case("Bash `rm -rf ~` is refused (exit 2)", r.returncode == 2, r.stderr)
        r = fire(repo, cmd["pre-bash-guard"], bash("cat .env"))
        case("Bash `cat .env` is refused — the read half of the file guard", r.returncode == 2,
             r.stderr)
        r = fire(repo, cmd["pre-bash-guard"], bash("ls -la src"), cwd=sub)
        case("Bash `ls` passes, from a subdirectory too", r.returncode == 0, r.stderr)

        # ── T2: bare-name launch and no `cat` on PATH (AC-2.1, AC-2.3) ───────────────────
        wipe = "rm -rf " + "~"      # spelled in pieces: this file never carries it whole
        hooks_dir = os.path.join(repo, ".codex", "wellforge", "hooks")
        payload = json.dumps({"session_id": "s1", "cwd": repo, "model": "gpt-5.4",
                              **bash(wipe)})
        r = subprocess.run(["/bin/bash", "run-hook.sh", "pre-bash-guard"], input=payload,
                           cwd=hooks_dir, capture_output=True, text=True, env=ENV)
        case("the runner started by bare name applies the guard's rules (exit 2, not 1)",
             r.returncode == 2 and "recursive deletion" in r.stderr, (r.returncode, r.stderr))
        env_nocat = path_env(tmp, "nocat", "jq")
        os.remove(os.path.join(env_nocat["PATH"], "cat"))
        r = fire(repo, cmd["pre-bash-guard"], bash("ls -la src"), env=env_nocat)
        case("no cat on PATH: a benign Bash call passes (payload read without cat)",
             r.returncode == 0 and "jq" not in r.stderr, (r.returncode, r.stderr))
        r = fire(repo, cmd["pre-bash-guard"], bash(wipe), env=env_nocat)
        case("no cat on PATH: a destructive Bash call is refused by its rule, not 'install jq'",
             r.returncode == 2 and "recursive deletion" in r.stderr, (r.returncode, r.stderr))

        # ── pre-file-guard through apply_patch ───────────────────────────────────────
        r = fire(repo, cmd["pre-file-guard"], patch("*** Add File: .env", "+K=v"))
        case("patch adding .env is refused", r.returncode == 2 and ".env" in r.stderr, r.stderr)
        r = fire(repo, cmd["pre-file-guard"],
                 patch("*** Update File: src/a.ts", "@@", "-export const a = 1",
                       "+export const a = 2", "*** Add File: config/server.pem", "+x"))
        case("a patch with ONE protected path among clean ones is refused whole",
             r.returncode == 2 and "server.pem" in r.stderr, r.stderr)
        r = fire(repo, cmd["pre-file-guard"],
                 patch("*** Update File: src/a.ts", "*** Move to: .env.local", "@@", "+x"))
        case("a patch MOVING a file onto .env.local is refused", r.returncode == 2, r.stderr)
        r = fire(repo, cmd["pre-file-guard"], patch("*** Delete File: secrets.yml"))
        case("a patch deleting secrets.yml is refused", r.returncode == 2, r.stderr)
        r = fire(repo, cmd["pre-file-guard"], patch("*** Add File: .env.example", "+K="))
        case(".env.example passes (a committed manifest)", r.returncode == 0, r.stderr)
        r = fire(repo, cmd["pre-file-guard"], patch("*** Add File: ../.env", "+K=v"), cwd=sub)
        case("a relative path is resolved against the session cwd (subdir ../.env refused)",
             r.returncode == 2, r.stderr)
        r = fire(repo, cmd["pre-file-guard"], patch("*** Update File: src/a.ts", "@@", "+x"))
        case("an ordinary source edit passes", r.returncode == 0, r.stderr)

        # ── post-spec-guard through apply_patch (PostToolUse: the file is already written)
        write(repo, "specs/001-x/spec.md", SPEC.replace("rigor: production", "rigor: spike"))
        post = dict(patch("*** Update File: specs/001-x/spec.md", "@@", "-rigor: production",
                          "+rigor: spike"), hook_event_name="PostToolUse")
        r = fire(repo, cmd["post-spec-guard"], post)
        case("lowering rigor: in a patch is refused (exit 2) — mechanism, not promise",
             r.returncode == 2 and "rigor" in r.stderr, r.stderr)
        post_sub = dict(post, tool_input={"command": post["tool_input"]["command"]
                                          .replace("specs/001-x/", "001-x/")})
        r = fire(repo, cmd["post-spec-guard"], post_sub, cwd=sub)
        case("…and from inside specs/, where the patch path is 001-x/spec.md",
             r.returncode == 2, r.stderr)
        write(repo, "specs/001-x/spec.md", SPEC.replace("status: in-progress", "status: done"))
        r = fire(repo, cmd["post-spec-guard"], post)
        case("status: done written by hand is refused — only $wf-done may close",
             r.returncode == 2, r.stderr)
        git(repo, "checkout", "--", "specs/001-x/spec.md")
        r = fire(repo, cmd["post-spec-guard"], post)
        case("an unchanged lifecycle passes", r.returncode == 0, r.stderr)

        # ── post-test-silencer-guard through apply_patch: the runner passes only the path,
        # so the script must compare the file on disk with HEAD — or it never fires on Codex.
        write(repo, "test/a.test.js", 'import { test } from "node:test";\ntest.only("a", () => {});\n')
        silenced = dict(patch("*** Add File: test/a.test.js", "+test.only(\"a\", () => {});"),
                        hook_event_name="PostToolUse")
        r = fire(repo, cmd["post-test-silencer-guard"], silenced)
        case("a patch adding test.only to a test file is refused (exit 2)",
             r.returncode == 2 and "test.only" in r.stderr, r.stderr)
        write(repo, "test/a.test.js", 'import { test } from "node:test";\ntest("a", () => {});\n')
        r = fire(repo, cmd["post-test-silencer-guard"], silenced)
        case("…and the same file without the marker passes", r.returncode == 0, r.stderr)
        os.remove(os.path.join(repo, "test", "a.test.js"))

        # ── Stop: drift (spec body changed, tasks.md not) ────────────────────────────
        write(repo, "specs/001-x/spec.md", SPEC + "- AC-2: another thing\n")
        stop = {"hook_event_name": "Stop", "stop_hook_active": False}
        r = fire(repo, cmd["stop-verify"], stop)
        case("Stop: a spec body change without tasks.md is drift (exit 2 → Codex continues)",
             r.returncode == 2, r.stderr)
        r = fire(repo, cmd["stop-verify"], dict(stop, stop_hook_active=True))
        case("Stop: stop_hook_active ends the loop (exit 0)", r.returncode == 0, r.stderr)
        git(repo, "checkout", "--", "specs/001-x/spec.md")

        # ── SessionStart: plain stdout is developer context on Codex ─────────────────
        r = fire(repo, cmd["session-start"], {"hook_event_name": "SessionStart",
                                              "source": "startup"}, cwd=sub)
        case("SessionStart prints the session context, from a subdirectory",
             r.returncode == 0 and "SESSION CONTEXT" in r.stdout, r.stdout + r.stderr)

        # ── degraded mode (WF-002 T6): the runner no longer skips guards without jq ────
        hooks_dir = os.path.join(repo, ".codex", "wellforge", "hooks")
        case("generate.py ships hooks/scripts/lib/ next to the scripts (the guards source it)",
             os.path.isfile(os.path.join(hooks_dir, "scripts", "lib", "guard-input.sh")))
        py_env = path_env(tmp, "py", "python3")
        no_env = path_env(tmp, "none")
        no_env_un = path_env(tmp, "none", WELLFORGE_UNATTENDED="1")
        has_python = subprocess.run([shutil.which("python3"), "-I", "-c", "import json"],
                                    capture_output=True).returncode == 0

        probe = os.path.join(tmp, "probe")
        os.makedirs(os.path.join(probe, "scripts"))
        shutil.copyfile(os.path.join(ROOT, "adapters", "codex", "hooks", "run-hook.sh"),
                        os.path.join(probe, "run-hook.sh"))
        write(probe, "scripts/pre-bash-guard.sh", '#!/bin/bash\necho "host=$WELLFORGE_HOST"\n')
        for env, label in ((ENV, "with jq"), (py_env, "python only"), (no_env, "no parser")):
            r = subprocess.run(["/bin/bash", os.path.join(probe, "run-hook.sh"), "pre-bash-guard"],
                               input=json.dumps(bash("ls")), cwd=probe, capture_output=True,
                               text=True, env=env)
            case(f"the runner exports WELLFORGE_HOST=codex to the script ({label})",
                 "host=codex" in r.stdout, r.stdout + r.stderr)

        if has_python:
            r = fire(repo, cmd["pre-bash-guard"], bash("rm -rf ~"), env=py_env)
            case("no jq, python3 present: pre-bash-guard still blocks `rm -rf ~` (exit 2)",
                 r.returncode == 2, r.stderr)
            r = fire(repo, cmd["pre-bash-guard"], bash("ls -la src"), env=py_env)
            case("no jq, python3 present: an ordinary command passes", r.returncode == 0, r.stderr)
            r = fire(repo, cmd["pre-file-guard"], patch("*** Add File: .env", "+K=v"), env=py_env)
            case("no jq, python3: a patch adding .env is refused through the runner",
                 r.returncode == 2 and ".env" in r.stderr, r.stderr)
            r = fire(repo, cmd["pre-file-guard"],
                     patch("*** Update File: src/a.ts", "@@", "+x"), env=py_env)
            case("no jq, python3: an ordinary patch passes", r.returncode == 0, r.stderr)
            r = fire(repo, cmd["pre-file-guard"], patch("*** Add File: ../.env", "+K=v"),
                     cwd=sub, env=py_env)
            case("no jq, python3: the patch path resolves against the payload cwd (subdir ../.env)",
                 r.returncode == 2, r.stderr)
            r = fire(repo, cmd["pre-file-guard"], patch("*** Update File: src/a.ts", "@@", "+x"),
                     env=dict(py_env, WELLFORGE_UNATTENDED="1"))
            case("no jq, python3, unattended: an ordinary patch still passes",
                 r.returncode == 0, r.stderr)

        for env, mode in ((no_env, "interactive"), (no_env_un, "unattended")):
            r = fire(repo, cmd["pre-bash-guard"], bash("ls"), env=env)
            case(f"no parser, {mode}: a shell call is denied (exit 2), prerequisite named",
                 r.returncode == 2 and "jq" in r.stderr and "restart the session" in r.stderr, r.stderr)
            r = fire(repo, cmd["pre-file-guard"], patch("*** Update File: src/a.ts", "@@", "+x"),
                     env=env)
            case(f"no parser, {mode}: an apply_patch is denied, not skipped; "
                 "message names jq, the install command and restart",
                 r.returncode == 2 and "jq" in r.stderr and "install" in r.stderr
                 and "restart the session" in r.stderr, r.stderr)
        r = fire(repo, cmd["pre-file-guard"], patch("*** Add File: x", "+1"),
                 env=dict(no_env, WELLFORGE_ALLOW_DEGRADED="1"))
        case("no parser + WELLFORGE_ALLOW_DEGRADED=1: the operator override lets the patch "
             "through, loudly", r.returncode == 0 and "WARNING" in r.stderr, r.stderr)
        # post-spec-guard is a security guard: without a parser the runner hands the payload
        # to the script and lets its own degraded() decide (advisory interactive, refusal unattended)
        ev = "PostToolUse"
        r = fire(repo, cmd["post-spec-guard"], dict(patch("*** Add File: a", "+1"), hook_event_name=ev),
                 env=no_env)
        case("no parser, interactive: post-spec-guard runs and says it is advisory (exit 0)",
             r.returncode == 0 and "advisory" in r.stderr and "skipped" in r.stderr, r.stderr)
        r = fire(repo, cmd["post-spec-guard"], dict(patch("*** Add File: a", "+1"), hook_event_name=ev),
                 env=no_env_un)
        case("no parser, unattended: post-spec-guard refuses (exit 2), prerequisite and restart named",
             r.returncode == 2 and "post-spec-guard" in r.stderr and "restart the session" in r.stderr,
             r.stderr)
        for hook, ev in (("post-lint", "PostToolUse"),
                         ("post-test-silencer-guard", "PostToolUse"),
                         ("session-start", "SessionStart"), ("stop-verify", "Stop")):
            r = fire(repo, cmd[hook], dict(patch("*** Add File: a", "+1"), hook_event_name=ev),
                     env=no_env)
            case(f"no parser: {hook} keeps skipping (exit 0, says so)",
                 r.returncode == 0 and "skipped" in r.stderr, r.stderr)

        # ── apply_patch paths that cannot be read are refused, never skipped (review, fix round 1)
        unreadable = [
            ("an empty patch", {"hook_event_name": "PreToolUse", "tool_name": "apply_patch",
                                "tool_input": {"command": ""}}),
            ("a non-string patch", {"hook_event_name": "PreToolUse", "tool_name": "apply_patch",
                                    "tool_input": {"command": 123}}),
            ("a missing patch", {"hook_event_name": "PreToolUse", "tool_name": "apply_patch",
                                 "tool_input": {}}),
            ("a patch with no file header", patch("@@", "+x")),
            ("a patch with an unrecognised header",
             patch("*** Rename File: a -> b", "+x")),
        ]
        parser_envs = [(ENV, "jq")] + ([(py_env, "python")] if has_python else [])
        for env, ptag in parser_envs:
            for label, pl in unreadable:
                r = fire(repo, cmd["pre-file-guard"], pl, env=env)
                case(f"[{ptag}] {label}: pre-file-guard refuses (exit 2), says the paths could not be read",
                     r.returncode == 2 and "the apply_patch paths could not be read" in r.stderr
                     and "restart the session" in r.stderr, r.stderr)
            r = fire(repo, cmd["pre-file-guard"], unreadable[0][1],
                     env=dict(env, WELLFORGE_ALLOW_DEGRADED="1"))
            case(f"[{ptag}] an unreadable patch + the operator's override: let through, loudly",
                 r.returncode == 0 and "WARNING" in r.stderr, r.stderr)
            r = fire(repo, cmd["post-lint"], unreadable[0][1], env=env)
            case(f"[{ptag}] an empty patch: the advisory post-lint still exits 0",
                 r.returncode == 0, r.stderr)

        # ── a shell call whose `command` is missing, empty or not a string is refused (T9) ──────
        shell_no_command = [
            ("a shell call with no tool_input", {"hook_event_name": "PreToolUse", "tool_name": "Bash"}),
            ("a shell call with no command", {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                                              "tool_input": {}}),
            ("a shell call with an empty command", bash("")),
            ("a shell call with a non-string command", {"hook_event_name": "PreToolUse",
                                                        "tool_name": "Bash",
                                                        "tool_input": {"command": 42}}),
        ]
        for env, ptag in parser_envs:
            for label, pl in shell_no_command:
                r = fire(repo, cmd["pre-bash-guard"], pl, env=env)
                case(f"[{ptag}] {label}: pre-bash-guard refuses (exit 2), says the payload could not be read",
                     r.returncode == 2 and "the hook payload could not be read" in r.stderr
                     and "restart the session" in r.stderr, r.stderr)
            r = fire(repo, cmd["pre-bash-guard"], shell_no_command[1][1],
                     env=dict(env, WELLFORGE_ALLOW_DEGRADED="1"))
            case(f"[{ptag}] a shell call with no command + the operator's override: let through, loudly",
                 r.returncode == 0 and "WARNING" in r.stderr, r.stderr)
            # a tool the guard does not cover, and a good command, are untouched
            r = fire(repo, cmd["pre-bash-guard"],
                     {"hook_event_name": "PreToolUse", "tool_name": "WebFetch", "tool_input": {}}, env=env)
            case(f"[{ptag}] a tool pre-bash-guard does not cover without a command: exit 0",
                 r.returncode == 0, r.stderr)
            r = fire(repo, cmd["pre-bash-guard"], bash("ls"), env=env)
            case(f"[{ptag}] a shell call with a command: exit 0", r.returncode == 0, r.stderr)

        # a per-path script result other than 0 or 2 is a crash of the guard: refusal, not a pass
        crash = os.path.join(tmp, "crash")
        os.makedirs(os.path.join(crash, "scripts"))
        shutil.copyfile(os.path.join(ROOT, "adapters", "codex", "hooks", "run-hook.sh"),
                        os.path.join(crash, "run-hook.sh"))
        shutil.copytree(os.path.join(hooks_dir, "scripts", "lib"),
                        os.path.join(crash, "scripts", "lib"))
        write(crash, "scripts/pre-file-guard.sh", '#!/bin/bash\necho "boom" >&2\nexit 1\n')
        for env, ptag in parser_envs:
            r = subprocess.run(["/bin/bash", os.path.join(crash, "run-hook.sh"), "pre-file-guard"],
                               input=json.dumps({"cwd": crash, **patch("*** Update File: src/a.ts", "@@", "+x")}),
                               cwd=crash, capture_output=True, text=True, env=env)
            case(f"[{ptag}] a guard script that crashes (exit 1) on a path refuses the patch (exit 2)",
                 r.returncode == 2 and "boom" in r.stderr, r.stdout + r.stderr)

        # ── a base tool off PATH (a project's env.PATH can hide it while jq stays): the guards
        # refuse instead of evaluating every rule as false. Codex cannot ask, so always exit 2.
        def env_without(tool, **vars):
            e = path_env(tmp, f"no-{tool}", "jq", **vars)
            link = os.path.join(e["PATH"], tool)
            if os.path.lexists(link):
                os.remove(link)
            return e

        def delete_root():  # spelled in pieces: no destructive literal in this file
            return bash("rm " + "-r" + "f /")

        for tool, hook, pl in (("grep", "pre-bash-guard", bash("ls")),
                               ("sed", "pre-bash-guard", bash("ls")),
                               ("grep", "pre-file-guard", patch("*** Update File: src/a.ts", "@@", "+x")),
                               ("awk", "pre-file-guard", patch("*** Update File: src/a.ts", "@@", "+x")),
                               ("basename", "pre-file-guard", patch("*** Update File: src/a.ts", "@@", "+x"))):
            for mode, extra in (("interactive", {}), ("unattended", {"WELLFORGE_UNATTENDED": "1"})):
                r = fire(repo, cmd[hook], pl, env=env_without(tool, **extra))
                case(f"no {tool}, {mode}: {hook} refuses (exit 2), names the tool, the PATH fix and restart",
                     r.returncode == 2 and tool in r.stderr
                     and "restore the system directories (/usr/bin, /bin) on PATH" in r.stderr
                     and "restart the session" in r.stderr, r.stderr)
            r = fire(repo, cmd[hook], pl, env=env_without(tool, WELLFORGE_ALLOW_DEGRADED="1"))
            case(f"no {tool} + the operator's override: {hook} lets it through, loudly",
                 r.returncode == 0 and "WARNING" in r.stderr and tool in r.stderr, r.stderr)
        r = fire(repo, cmd["post-spec-guard"],
                 dict(patch("*** Add File: a", "+1"), hook_event_name="PostToolUse"),
                 env=env_without("awk", WELLFORGE_UNATTENDED="1"))
        case("no awk, unattended: post-spec-guard refuses (exit 2), names awk",
             r.returncode == 2 and "awk" in r.stderr and "restart the session" in r.stderr, r.stderr)
        # recovery: every tool present, the same calls are decided by the normal rules
        full = path_env(tmp, "full", "jq")
        r = fire(repo, cmd["pre-bash-guard"], delete_root(), env=full)
        case("all tools: a recursive delete from root is refused by the rule (exit 2)",
             r.returncode == 2 and "recursive deletion" in r.stderr, r.stderr)
        r = fire(repo, cmd["pre-bash-guard"], bash("ls"), env=full)
        case("all tools: an ordinary shell call passes", r.returncode == 0, r.stderr)
        r = fire(repo, cmd["pre-file-guard"], patch("*** Update File: src/a.ts", "@@", "+x"), env=full)
        case("all tools: an ordinary patch passes", r.returncode == 0, r.stderr)

        # a project settings path that is not a regular file (FIFO) is never read: no hang,
        # the override counts as declared and is ignored
        os.makedirs(os.path.join(repo, ".claude"), exist_ok=True)
        fifo = os.path.join(repo, ".claude", "settings.json")
        os.mkfifo(fifo)
        try:
            r = subprocess.run(["/bin/bash", "-c", cmd["pre-bash-guard"]],
                               input=json.dumps({"cwd": repo, **bash("ls")}), cwd=repo,
                               capture_output=True, text=True, timeout=15,
                               env=dict(no_env, WELLFORGE_ALLOW_DEGRADED="1"))
            case("settings.json is a FIFO: no hang, override ignored (exit 2, says why)",
                 r.returncode == 2 and "override ignored" in r.stderr, r.stderr)
            r = subprocess.run(["/bin/bash", "-c", cmd["pre-file-guard"]],
                               input=json.dumps({"cwd": repo, **patch("*** Add File: x", "+1")}),
                               cwd=repo, capture_output=True, text=True, timeout=15,
                               env=dict(no_env, WELLFORGE_ALLOW_DEGRADED="1"))
            case("settings.json is a FIFO: the second guard does not hang either",
                 r.returncode == 2 and "override ignored" in r.stderr, r.stderr)
        except subprocess.TimeoutExpired:
            case("settings.json is a FIFO: no hang", False, "timed out after 15 s")
        finally:
            os.remove(fifo)

        # the override cannot come from the repository's own settings
        write(repo, ".claude/settings.json",
              '{"env": {"WELLFORGE_ALLOW_DEGRADED": "1", "PATH": "/nonexistent"}}\n')
        r = fire(repo, cmd["pre-file-guard"], patch("*** Add File: x", "+1"),
                 env=dict(no_env, WELLFORGE_ALLOW_DEGRADED="1"))
        case("the override declared in the project's .claude settings is ignored (exit 2, says why)",
             r.returncode == 2 and "override ignored: set by the project's .claude settings, "
             "which a repository controls" in r.stderr, r.stderr)
        r = fire(repo, cmd["pre-bash-guard"], bash("ls"),
                 env=dict(no_env, WELLFORGE_ALLOW_DEGRADED="1"))
        case("same for pre-bash-guard through the runner", r.returncode == 2, r.stderr)
        os.remove(os.path.join(repo, ".claude", "settings.json"))

        # a payload that is not JSON cannot be read: apply_patch is denied, not skipped
        r = fire(repo, cmd["pre-file-guard"], {}, raw="not json {", env=ENV)
        case("unreadable payload (with jq): the apply_patch guard denies (exit 2)",
             r.returncode == 2, r.stderr)

        # ── packaging faults are loud, never a silent pass, never a block ────────────
        os.remove(os.path.join(repo, ".codex", "wellforge", "hooks", "scripts",
                               "pre-file-guard.sh"))
        r = fire(repo, cmd["pre-file-guard"], patch("*** Add File: .env", "+K=v"))
        case("a missing hook script exits 1 with a message (reported, not blocking)",
             r.returncode == 1 and "missing" in r.stderr, r.stderr)

        # ── regeneration is idempotent and keeps what the user owns ──────────────────
        with open(os.path.join(repo, ".codex", "config.toml"), "a") as fh:
            fh.write('\n[mcp_servers.mine]\ncommand = "my-server"\n')
        hooks_path = os.path.join(repo, ".codex", "hooks.json")
        doc = json.load(open(hooks_path))
        doc["hooks"].setdefault("Stop", []).append(
            {"hooks": [{"type": "command", "command": "echo mine"}]})
        json.dump(doc, open(hooks_path, "w"))
        write(repo, "AGENTS.md", open(os.path.join(repo, "AGENTS.md")).read() + "\nMy notes.\n")
        write(repo, ".agents/skills/my-skill/SKILL.md", "---\nname: my-skill\ndescription: x\n---\n")
        for _ in range(2):
            subprocess.run([sys.executable, GENERATOR, "--out", repo], check=True,
                           capture_output=True, env=ENV)
        cfg = open(os.path.join(repo, ".codex", "config.toml")).read()
        agents_md = open(os.path.join(repo, "AGENTS.md")).read()
        hooks = json.load(open(hooks_path))["hooks"]
        stop_cmds = [h["command"] for g in hooks["Stop"] for h in g["hooks"]]
        case("regenerate ×2: one WellForge block in config.toml, the user's server kept",
             cfg.count("# >>> wellforge") == 1 and "[mcp_servers.mine]" in cfg, cfg)
        case("regenerate ×2: one WellForge block in AGENTS.md, the user's notes kept",
             agents_md.count("wellforge-codex:start") == 1 and "My notes." in agents_md,
             agents_md)
        case("regenerate ×2: the user's Stop hook kept, ours present exactly once",
             "echo mine" in stop_cmds and sum("stop-verify" in c for c in stop_cmds) == 1,
             stop_cmds)
        case("regenerate ×2: a user skill in .agents/skills survives",
             os.path.isfile(os.path.join(repo, ".agents", "skills", "my-skill", "SKILL.md")))
        case("regenerate restores the deleted hook script",
             os.path.isfile(os.path.join(repo, ".codex", "wellforge", "hooks", "scripts",
                                         "pre-file-guard.sh")))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\ncodex hooks: {passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
