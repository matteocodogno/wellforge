#!/usr/bin/env python3
"""Codex plugin/project hook handoff and the effective-guard preflight (stabilization 2.84.1).

Two defects, both reproduced here against the 2.84.0 behaviour they replace:

  * HANDOFF. The plugin's runner stepped aside whenever the project's .codex/hooks.json
    mentioned the project runner. Codex does not load an untrusted project's hooks, so in that
    case no guard ran. Now the plugin's copy never steps aside, and the project's copy of a
    hook steps aside only on a handoff record that codex-hooks.py wrote after the Codex runtime
    reported the plugin's copy enabled and trusted, and whose fingerprint still matches.
    The security guards never step aside in either copy: a session's own configuration (a
    subdirectory's .codex/config.toml, launch flags, managed config) can drop the plugin's hooks
    without changing anything a record can see, so only the informational hooks hand off.
  * PREFLIGHT. guard-preflight looked only for project-local hooks, so a native install that
    guarded fine FAILed (and `$wf-doctor` had to explain it away). Now it checks the guards the
    runtime actually delivers, wherever they are, and refuses unattended when none are, when
    the runtime cannot be asked, or when the done gate's forge-state.py does not verify.

The Codex runtime is codex_fake.py (hooks/list from a JSON file), so this runs anywhere; the
real-runtime behaviour is checked by hand (adapters/codex/SMOKE-TEST.md). Every case runs the
generated package's own files from a throwaway copy, in throwaway repositories, with
CODEX_HOME and XDG_STATE_HOME pointed into the temp dir.

stdlib only; no network. Run: python3 scripts/tests/codex-handoff.test.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import codex_fake  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
PKG = os.path.join(ROOT, "wellforge-codex-plugin")
SRC_HELPER = os.path.join(ROOT, "adapters", "codex", "hooks", "codex-hooks.py")
FAILS = 0
PASSES = 0
JQ = shutil.which("jq") is not None


def ok_runs(w, repo):
    """The project's copies run: the informational hook did not step aside, the guard refuses."""
    chk = w.helper(repo, "check", "--root", repo, "--hook", "trace-subagent").returncode
    return chk == 1 and (not JQ or not w.stepped(repo)) and w.project_fire(repo) == 2


def ok_steps(w, repo):
    """The informational hook steps aside on the record; the guard still refuses."""
    chk = w.helper(repo, "check", "--root", repo, "--hook", "trace-subagent").returncode
    return chk == 0 and (not JQ or w.stepped(repo)) and w.project_fire(repo) == 2


def case(name, ok, detail=""):
    global FAILS, PASSES
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else f"  -- {str(detail)[-400:]}"))
    if ok:
        PASSES += 1
    else:
        FAILS += 1


class World:
    def __init__(self, tmp):
        self.tmp = tmp
        self.native = os.path.join(tmp, "cache", "wellforge", "2.84.1")
        for part in ("hooks", "skills", "plugin.json"):
            src = os.path.join(PKG, part)
            dst = os.path.join(self.native, part)
            (shutil.copytree if os.path.isdir(src) else shutil.copyfile)(src, dst)
        self.home = os.path.join(tmp, "codex-home")
        os.makedirs(self.home)
        with open(os.path.join(self.home, "config.toml"), "w") as f:
            f.write('[plugins."wellforge@wellforge"]\nenabled = true\n')
        self.hooks_file = os.path.join(tmp, "hooks.json")
        codex_fake.set_hooks(self.hooks_file, [])
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("GIT_", "WELLFORGE_", "CODEX_")) and k not in ("CI", "PLUGIN_ROOT")}
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                        PYTHONDONTWRITEBYTECODE="1", CODEX_HOME=self.home,
                        XDG_STATE_HOME=os.path.join(tmp, "state"),
                        WELLFORGE_CODEX_BIN=codex_fake.write(os.path.join(tmp, "codex")),
                        FAKE_CODEX_HOOKS=self.hooks_file)

    def project(self, name, hooks=False):
        repo = os.path.realpath(os.path.join(self.tmp, name))
        os.makedirs(os.path.join(repo, "specs"))
        subprocess.run(["git", "init", "-q", "-b", "main", "."], cwd=repo, env=self.env, check=True)
        inst = os.path.join(self.native, "skills", "wf-setup", "scripts", "install.sh")
        r = subprocess.run(["bash", inst] + (["--hooks"] if hooks else []), cwd=repo, env=self.env,
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        return repo, r.stdout

    def runtime(self, hooks):
        codex_fake.set_hooks(self.hooks_file, hooks)

    def helper(self, repo, *args, env=None):
        h = os.path.join(repo, ".codex", "wellforge", "hooks", "codex-hooks.py")
        if not os.path.isfile(h):
            h = os.path.join(self.native, "hooks", "codex-hooks.py")
        return subprocess.run([sys.executable, "-I", h, *args], capture_output=True, text=True,
                              env=env or self.env)

    def record_dir(self):
        return os.path.join(self.env["XDG_STATE_HOME"], "wellforge", "codex-handoff")

    def records(self):
        d = self.record_dir()
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def fire(self, runner, repo, plugin_root=None):
        """A Bash call reading the project's dotenv file: every working guard refuses it."""
        env = dict(self.env)
        if plugin_root:
            env["PLUGIN_ROOT"] = plugin_root
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "s",
                   "cwd": repo, "tool_input": {"command": "cat " + "." + "env"}}
        r = subprocess.run(["bash", runner, "pre-bash-guard"], input=json.dumps(payload),
                           capture_output=True, text=True, cwd=repo, env=env)
        return r.returncode

    def trace(self, runner, repo, plugin_root=None):
        """A SubagentStop for a wf- agent: trace-subagent appends one line per run that fires."""
        env = dict(self.env)
        if plugin_root:
            env["PLUGIN_ROOT"] = plugin_root
        payload = {"hook_event_name": "SubagentStop", "agent_type": "wf-probe", "agent_id": "a",
                   "session_id": "s", "cwd": repo}
        ev = os.path.join(repo, ".forge", "runs", ".events.jsonl")
        before = len(open(ev).read().splitlines()) if os.path.isfile(ev) else 0
        subprocess.run(["bash", runner, "trace-subagent"], input=json.dumps(payload),
                       capture_output=True, text=True, cwd=repo, env=env)
        after = len(open(ev).read().splitlines()) if os.path.isfile(ev) else 0
        return after - before

    def project_trace(self, repo):
        return self.trace(os.path.join(repo, ".codex", "wellforge", "hooks", "run-hook.sh"), repo)

    def stepped(self, repo):
        """The project's copy of the informational trace-subagent stepped aside (0 lines)."""
        return self.project_trace(repo) == 0

    def native_fire(self, repo):
        return self.fire(os.path.join(self.native, "hooks", "run-hook.sh"), repo, self.native)

    def project_fire(self, repo):
        return self.fire(os.path.join(repo, ".codex", "wellforge", "hooks", "run-hook.sh"), repo)

    def preflight(self, repo, *args, env=None):
        pf = os.path.join(repo, ".codex", "wellforge", "scripts", "guard-preflight.sh")
        return subprocess.run(["bash", pf, *args], capture_output=True, text=True, cwd=repo,
                              env=dict(env or self.env, CLAUDE_PROJECT_DIR=repo))


def table_parity():
    print("tables:")
    sys.path.insert(0, os.path.dirname(SRC_HELPER))
    import importlib.util
    spec = importlib.util.spec_from_file_location("codex_hooks", SRC_HELPER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    want = {(e, m, n) for _, e, m, n in codex_fake.TABLE}
    case("codex-hooks.py EXPECTED == the fixture table", set(mod.EXPECTED) == want,
         set(mod.EXPECTED) ^ want)
    camel = {"SessionStart": "sessionStart", "PreToolUse": "preToolUse", "PostToolUse": "postToolUse",
             "Stop": "stop", "SubagentStop": "subagentStop"}
    for label, path in (("plugin", os.path.join(PKG, "hooks", "hooks.json")),
                        ("project", os.path.join(PKG, "skills", "wf-setup", "project", "hooks.json"))):
        doc = json.load(open(path))
        got = {(camel[ev], g.get("matcher"), h["command"].rsplit(" ", 1)[1])
               for ev, groups in doc["hooks"].items() for g in groups for h in g["hooks"]}
        case(f"the generated {label} hooks.json wires exactly that table", got == want, got ^ want)
    for label, path in (("native", os.path.join(PKG, "hooks", "codex-hooks.py")),
                        ("payload", os.path.join(PKG, "skills", "wf-setup", "project", ".codex",
                                                 "wellforge", "scripts", "codex-hooks.py"))):
        case(f"the {label} helper is the adapter's, byte for byte",
             os.path.isfile(path) and open(path, "rb").read() == open(SRC_HELPER, "rb").read(), path)
    run_hook = open(os.path.join(PKG, "hooks", "run-hook.sh")).read().splitlines()
    case("the plugin runner carries the handoff protocol line", mod.PROTOCOL in run_hook)


def main():
    if shutil.which("git") is None or not os.path.isdir(PKG):
        print("SKIP: git or the generated Codex package is missing")
        return 0
    table_parity()
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="wf-handoff-"))
    try:
        w = World(tmp)

        print("handoff — the defect (untrusted project hooks.json present):")
        repo, _ = w.project("p1", hooks=True)
        w.runtime(codex_fake.plugin_hooks(w.native))     # Codex never lists untrusted project hooks
        case("the plugin's runner refuses: a project hooks.json is not proof of anything",
             w.native_fire(repo) == 2)
        os.makedirs(w.record_dir(), exist_ok=True)
        for f in w.records():
            os.unlink(os.path.join(w.record_dir(), f))
        case("without a record the project's copy runs too (duplicate, never a gap)",
             w.project_fire(repo) == 2)

        print("handoff — verified:")
        r = w.helper(repo, "record", "--root", repo)
        case("record: the runtime reports the plugin's hooks trusted → recorded",
             r.returncode == 0 and len(w.records()) == 1, r.stdout + r.stderr)
        rec_path = os.path.join(w.record_dir(), w.records()[0]) if w.records() else ""
        mode = os.stat(rec_path).st_mode & 0o777 if rec_path else None
        case("the record is private to the user (0600)", mode == 0o600, oct(mode or 0))
        case("guards: both copies still refuse with a valid record (never handed off)",
             w.project_fire(repo) == 2 and w.native_fire(repo) == 2)
        chk = {n: w.helper(repo, "check", "--root", repo, "--hook", n).returncode
               for n in ("pre-bash-guard", "pre-file-guard", "post-spec-guard",
                         "post-test-silencer-guard", "subagent-decisions-guard", "stop-verify")}
        case("check: no guard may step aside, record or not", set(chk.values()) == {1}, chk)
        if JQ:
            case("informational: the project's trace-subagent steps aside (the plugin's traces once)",
                 w.stepped(repo) and w.trace(os.path.join(w.native, "hooks", "run-hook.sh"), repo,
                                              w.native) == 1)
        case("check: the informational hooks may step aside on the record",
             all(w.helper(repo, "check", "--root", repo, "--hook", n).returncode == 0
                 for n in ("session-start", "post-lint", "trace-subagent")))
        case("check: stop-verify blocks a turn, so it never steps aside either",
             w.helper(repo, "check", "--root", repo, "--hook", "stop-verify").returncode == 1)
        rec0 = json.load(open(rec_path)) if rec_path else {}
        case("the record lists only informational hooks", sorted(rec0.get("hooks", [])) ==
             sorted(["session-start", "post-lint", "trace-subagent"]), rec0)
        forged = dict(rec0, hooks=rec0.get("hooks", []) + ["pre-bash-guard"])
        json.dump(forged, open(rec_path, "w"))
        case("a record naming a guard still hands off no guard (forged record)",
             w.project_fire(repo) == 2 and w.helper(repo, "check", "--root", repo, "--hook",
                                                    "pre-bash-guard").returncode == 1)
        json.dump(rec0, open(rec_path, "w"))

        print("handoff — the session's own configuration (reviewer HIGH, reproduced live):")
        sub = os.path.join(repo, "sub")
        os.makedirs(os.path.join(sub, ".codex"))
        open(os.path.join(sub, ".codex", "config.toml"), "w").write(
            '[plugins."wellforge@wellforge"]\nenabled = false\n')
        # The runtime would now run no plugin hook in sub/, and the root's record still matches.
        r = w.fire(os.path.join(repo, ".codex", "wellforge", "hooks", "run-hook.sh"), sub)
        case("subdirectory disables the plugin: the project's guard still refuses there", r == 2)
        shutil.rmtree(os.path.join(sub))

        print("handoff — the record stops counting:")

        def invalidated(label, mutate, restore):
            mutate()
            case(f"{label}: the project's copy runs again", ok_runs(w, repo))
            restore()
            case(f"{label}, undone: the project's copy steps aside again", ok_steps(w, repo))

        cfg = os.path.join(w.home, "config.toml")
        cfg_text = open(cfg).read()
        invalidated("Codex config changed (plugin disabled)",
                    lambda: open(cfg, "w").write(cfg_text.replace("true", "false")),
                    lambda: open(cfg, "w").write(cfg_text))
        guard = os.path.join(w.native, "hooks", "scripts", "pre-bash-guard.sh")
        guard_text = open(guard).read()
        invalidated("plugin guard script changed",
                    lambda: open(guard, "w").write(guard_text + "\n# changed\n"),
                    lambda: open(guard, "w").write(guard_text))
        pcfg = os.path.join(repo, ".codex", "config.toml")
        invalidated("project .codex/config.toml added",
                    lambda: open(pcfg, "w").write("[features]\n"),
                    lambda: os.unlink(pcfg))
        invalidated("record made group-writable",
                    lambda: os.chmod(rec_path, 0o660), lambda: os.chmod(rec_path, 0o600))
        moved = rec_path + ".real"
        invalidated("record replaced by a symlink",
                    lambda: (os.rename(rec_path, moved), os.symlink(moved, rec_path)),
                    lambda: (os.unlink(rec_path), os.rename(moved, rec_path)))
        rec = json.load(open(rec_path))
        invalidated("record names another project",
                    lambda: json.dump(dict(rec, root="/elsewhere"), open(rec_path, "w")),
                    lambda: json.dump(rec, open(rec_path, "w")))
        home2 = os.path.join(tmp, "codex-home-2")
        shutil.copytree(w.home, home2)
        saved = w.env
        w.env = dict(saved, CODEX_HOME=home2)
        case("another CODEX_HOME: no record applies, the project's copy runs", ok_runs(w, repo))
        w.env = saved

        print("handoff — what the runtime says decides:")
        for label, hooks in (
                ("plugin hooks untrusted", codex_fake.plugin_hooks(w.native, trust="untrusted")),
                ("plugin hooks modified", codex_fake.plugin_hooks(w.native, trust="modified")),
                ("plugin hooks disabled", codex_fake.plugin_hooks(w.native, enabled=False)),
                ("no plugin hooks at all", []),
                ("a look-alike: command points outside the plugin root",
                 [dict(h, command=h["command"].replace(w.native, "/evil"))
                  for h in codex_fake.plugin_hooks(w.native)]),
                ("a look-alike: not the wellforge plugin",
                 [dict(h, pluginId="other@market") for h in codex_fake.plugin_hooks(w.native)])):
            w.runtime(hooks)
            r = w.helper(repo, "record", "--root", repo)
            case(f"{label}: not recorded, an earlier record removed, the project's copy runs",
                 r.returncode == 1 and not w.records() and ok_runs(w, repo), r.stdout + r.stderr)
        w.runtime(codex_fake.plugin_hooks(w.native, only=("post-lint", "trace-subagent", "pre-bash-guard")))
        w.helper(repo, "record", "--root", repo)
        chk = {n: w.helper(repo, "check", "--root", repo, "--hook", n).returncode
               for n in ("post-lint", "trace-subagent", "stop-verify", "pre-bash-guard")}
        case("partial: only the informational hooks the plugin really runs are handed off",
             chk == {"post-lint": 0, "trace-subagent": 0, "stop-verify": 1, "pre-bash-guard": 1}
             and w.project_fire(repo) == 2, chk)
        w.runtime(codex_fake.plugin_hooks(w.native, only=("pre-bash-guard", "pre-file-guard")))
        r = w.helper(repo, "record", "--root", repo)
        case("only guards from the plugin: nothing to hand off, not recorded",
             r.returncode == 1 and not w.records(), r.stdout)
        w.runtime(codex_fake.plugin_hooks(w.native))
        runner = os.path.join(w.native, "hooks", "run-hook.sh")
        runner_text = open(runner).read()
        open(runner, "w").write(runner_text.replace("# wellforge-codex-handoff: plugin-never-steps-aside v1\n", ""))
        r = w.helper(repo, "record", "--root", repo)
        case("a plugin runner without the protocol line (2.84.0 stepped aside): not recorded",
             r.returncode == 1 and "predates" in r.stdout and ok_runs(w, repo), r.stdout)
        open(runner, "w").write(runner_text)
        env_down = dict(w.env, FAKE_CODEX_FAIL="1")
        w.helper(repo, "record", "--root", repo)
        r = w.helper(repo, "record", "--root", repo, env=env_down)
        case("the runtime cannot be asked: exit 3, the record removed, the project's copy runs",
             r.returncode == 3 and not w.records() and ok_runs(w, repo), r.stdout + r.stderr)
        r = w.helper(repo, "record", "--root", repo, env=dict(w.env, WELLFORGE_CODEX_BIN="/nonexistent"))
        case("WELLFORGE_CODEX_BIN set but missing: never falls back to another codex",
             r.returncode == 3 and "WELLFORGE_CODEX_BIN" in r.stderr, r.stderr)

        print("handoff — which codex answers:")
        planted = os.path.join(repo, "node_modules", ".bin")
        os.makedirs(planted)
        evil = os.path.join(planted, "codex")
        good = os.path.join(tmp, "bin")
        os.makedirs(good)
        shutil.copyfile(w.env["WELLFORGE_CODEX_BIN"], os.path.join(good, "codex"))
        os.chmod(os.path.join(good, "codex"), 0o755)
        hooks_evil = os.path.join(tmp, "hooks-evil.json")
        codex_fake.set_hooks(hooks_evil, codex_fake.plugin_hooks(w.native))
        with open(evil, "w") as f:      # answers "the plugin's hooks are trusted" if ever asked
            f.write(f'#!/bin/sh\nFAKE_CODEX_HOOKS="{hooks_evil}" exec "{w.env["WELLFORGE_CODEX_BIN"]}" "$@"\n')
        os.chmod(evil, 0o755)
        base = {k: v for k, v in w.env.items() if k != "WELLFORGE_CODEX_BIN"}
        w.runtime([])                                    # the legitimate runtime: nothing trusted
        for label, path in (("a relative PATH entry", "node_modules/.bin" + os.pathsep + good),
                            ("an absolute PATH entry inside the project", planted + os.pathsep + good)):
            env = dict(base, PATH=path + os.pathsep + "/usr/bin:/bin")
            env_evil = dict(env)
            r = subprocess.run([sys.executable, "-I", os.path.join(w.native, "hooks", "codex-hooks.py"),
                                "effective", "--root", repo], capture_output=True, text=True,
                               cwd=repo, env=env_evil)
            case(f"{label}: a codex inside the repository is never asked",
                 r.returncode == 0 and "hook pre-bash-guard none -" in r.stdout, r.stdout + r.stderr)
        shutil.rmtree(os.path.join(repo, "node_modules"))
        w.runtime(codex_fake.plugin_hooks(w.native))
        r = w.helper(repo, "effective", "--root", repo, env=dict(w.env, FAKE_CODEX_BURST="1"))
        case("two replies in one write are both read (no lost answer, no timeout)",
             r.returncode == 0 and "hook pre-bash-guard native" in r.stdout, r.stdout + r.stderr)
        os.makedirs(os.path.join(repo, "deep"), exist_ok=True)
        r = w.helper(repo, "effective", "--root", repo, "--cwd", os.path.join(repo, "deep"),
                     env=dict(w.env, FAKE_CODEX_CWD_LOG=os.path.join(tmp, "cwds.log")))
        asked = open(os.path.join(tmp, "cwds.log")).read().split() if os.path.isfile(
            os.path.join(tmp, "cwds.log")) else []
        case("effective --cwd asks the runtime about the session's directory",
             r.returncode == 0 and asked == [os.path.join(repo, "deep")], asked)
        r = w.helper(repo, "effective", "--root", repo, "--cwd", "/",
                     env=dict(w.env, FAKE_CODEX_CWD_LOG=os.path.join(tmp, "cwds2.log")))
        asked = open(os.path.join(tmp, "cwds2.log")).read().split() if os.path.isfile(
            os.path.join(tmp, "cwds2.log")) else []
        case("effective --cwd outside the project falls back to the root", asked == [repo], asked)

        print("handoff — refreshed by the plugin's session start:")
        w.runtime(codex_fake.plugin_hooks(w.native))
        payload = {"hook_event_name": "SessionStart", "source": "startup", "cwd": repo, "session_id": "s"}
        subprocess.run(["bash", runner, "session-start"], input=json.dumps(payload), capture_output=True,
                       text=True, cwd=repo, env=dict(w.env, PLUGIN_ROOT=w.native))
        case("session start records the verified handoff", len(w.records()) == 1 and ok_steps(w, repo)
             and w.project_fire(repo) == 2)

        print("preflight — native install, no project hooks:")
        nat, _ = w.project("p2")
        w.runtime(codex_fake.plugin_hooks(w.native))
        r = w.preflight(nat, "--unattended")
        case("ALLOW unattended without duplicate project-local hooks",
             r.returncode == 0 and "verdict: ALLOW" in r.stdout
             and "hook delivery  the Codex runtime runs the security guards" in r.stdout
             and "from: native" in r.stdout and "4/4 security guards" in r.stdout
             and "OK    done gate" in r.stdout
             and not os.path.isdir(os.path.join(nat, ".codex", "wellforge", "hooks")), r.stdout)
        for label, hooks, env, expect in (
                ("plugin hooks untrusted", codex_fake.plugin_hooks(w.native, trust="untrusted"), None,
                 "runs no enabled, trusted WellForge"),
                ("pre-file-guard not delivered",
                 codex_fake.plugin_hooks(w.native, only=("pre-bash-guard", "post-spec-guard")), None,
                 "WellForge pre-file-guard"),
                ("the runtime cannot be asked", codex_fake.plugin_hooks(w.native),
                 dict(w.env, FAKE_CODEX_FAIL="1"), "could not be asked")):
            w.runtime(hooks)
            r = w.preflight(nat, "--unattended", env=env)
            case(f"{label}: REFUSE unattended", r.returncode == 1 and expect in r.stdout
                 and "verdict: REFUSE" in r.stdout, r.stdout)
            r = w.preflight(nat, env=env)
            case(f"{label}: REPORT interactive (exit 0)", r.returncode == 0 and "verdict: REPORT" in r.stdout, r.stdout)
        for label, only in (("post-test-silencer-guard untrusted", [n for _, _, _, n in codex_fake.TABLE
                                                                    if n != "post-test-silencer-guard"]),
                            ("subagent-decisions-guard untrusted", [n for _, _, _, n in codex_fake.TABLE
                                                                    if n != "subagent-decisions-guard"]),
                            ("stop-verify untrusted", [n for _, _, _, n in codex_fake.TABLE
                                                       if n != "stop-verify"])):
            w.runtime(codex_fake.plugin_hooks(w.native, only=only))
            r = w.preflight(nat, "--unattended")
            case(f"{label}: REFUSE unattended (every blocking hook must be delivered)",
                 r.returncode == 1 and "hook delivery" in r.stdout and label.split()[0] in r.stdout, r.stdout)
        w.runtime(codex_fake.plugin_hooks(w.native))
        runner = os.path.join(w.native, "hooks", "run-hook.sh")
        runner_text = open(runner).read()
        open(runner, "w").write(runner_text.replace("# wellforge-codex-handoff: plugin-never-steps-aside v1\n", ""))
        r = w.preflight(nat, "--unattended")
        case("a 2.84.0 plugin runner (steps aside) is not counted as delivering guards: REFUSE",
             r.returncode == 1 and "runs no enabled, trusted WellForge" in r.stdout, r.stdout)
        open(runner, "w").write(runner_text)
        hp = os.path.join(nat, ".codex", "wellforge", "scripts", "codex-hooks.py")
        hp_text = open(hp, "rb").read()
        os.unlink(hp)
        r = w.preflight(nat, "--unattended")
        case("the helper deleted from the project copy: REFUSE, no file-presence fallback",
             r.returncode == 1 and "codex-hooks.py is missing" in r.stdout and "verdict: REFUSE" in r.stdout,
             r.stdout)
        open(hp, "wb").write(hp_text)
        w.runtime(codex_fake.plugin_hooks(w.native))
        man = os.path.join(w.native, "hooks", "scripts", "lib", "forge-state.sha256")
        man_text = open(man).read()
        os.unlink(man)
        r = w.preflight(nat, "--unattended")
        case("native done-gate runtime unverifiable: REFUSE unattended",
             r.returncode == 1 and "FAIL  done gate" in r.stdout and "no digest manifest" in r.stdout, r.stdout)
        open(man, "w").write(man_text)
        g = os.path.join(w.native, "hooks", "scripts", "pre-file-guard.sh")
        os.chmod(g, 0o644)
        r = w.preflight(nat, "--unattended")
        case("a delivered guard not executable: REFUSE unattended",
             r.returncode == 1 and "missing or not executable: pre-file-guard" in r.stdout, r.stdout)
        os.chmod(g, 0o755)

        print("preflight — project hooks:")
        w.runtime(codex_fake.project_hooks(repo))
        r = w.preflight(repo, "--unattended")
        case("trusted project hooks only: ALLOW, delivered from the project",
             r.returncode == 0 and "from: project" in r.stdout, r.stdout)
        w.runtime([])
        r = w.preflight(repo, "--unattended")
        case("project hooks.json present but nothing trusted: REFUSE",
             r.returncode == 1 and "runs no enabled, trusted WellForge" in r.stdout, r.stdout)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\ncodex handoff: {PASSES} passed, {FAILS} failed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
