#!/usr/bin/env python3
"""The Codex NATIVE package's post-spec-guard runs a verified done gate (stabilization 2.84.1).

Up to 2.84.0 the guard looked for <hooks>/../../scripts/forge-state.py. In the native package
the hooks are at <pkg>/hooks/scripts and the deterministic layer ships inside the $wf-setup
payload, so nothing was there: every `status: done` edit degraded, which interactively is
advisory, so a feature with unchecked tasks could be closed by edit.

Now lib/guard-input.sh wf_state_script resolves the payload copy and accepts it only when it
matches lib/forge-state.sha256 (written by adapters/codex/generate.py). Cases, all through the
REAL native hook on fixture projects:
  * a met gate -> allowed; an unmet gate -> refused (interactive AND unattended);
  * tampered, symlinked, path-escaping or manifest-less runtimes -> refused, never advisory;
  * the Claude plugin's hook answers the same two transitions the same way (unchanged).

stdlib only; no network. Run: python3 scripts/tests/codex-native-done-gate.test.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "wellforge-codex-plugin"
RUNTIME_REL = Path("skills/wf-setup/project/.codex/wellforge")
NATIVE_HOOK_REL = Path("hooks/scripts/post-spec-guard.sh")
CLAUDE_HOOK = ROOT / "wellforge-plugin/hooks/scripts/post-spec-guard.sh"
FAILS = 0


def case(name, ok, detail=""):
    global FAILS
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else f"  -- {detail}"))
    FAILS += 0 if ok else 1


def env(**extra):
    e = {k: v for k, v in os.environ.items()
         if not k.startswith("GIT_") and k not in ("CI", "WELLFORGE_UNATTENDED", "WELLFORGE_ALLOW_DEGRADED")}
    # No bytecode: forge-state runs from the committed package tree, which must stay as generated.
    e.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", PYTHONDONTWRITEBYTECODE="1")
    e.update(extra)
    return e


def git(repo, *args):
    subprocess.run(["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t",
                    "-c", "commit.gpgsign=false", *args], cwd=repo, env=env(),
                   check=True, capture_output=True)


def project(tmp: Path, name: str, checked: int, total: int) -> Path:
    repo = tmp / name
    (repo / "specs/001-x").mkdir(parents=True)
    (repo / ".forge/runs").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main", ".")

    def spec(status):
        (repo / "specs/001-x/spec.md").write_text(
            f"---\nid: 001\nslug: x\nstatus: {status}\nrigor: production\n"
            + ("done: 2026-09-20\n" if status == "done" else "") + "---\n\n# X\n")
    spec("in-progress")
    (repo / "specs/001-x/tasks.md").write_text(
        "---\nspec: 001\n---\n\n"
        + "".join(f"- [x] T{i + 1}: done\n" for i in range(checked))
        + "".join(f"- [ ] T{i + 1}: todo\n" for i in range(checked, total)))
    (repo / ".forge/runs/r1.json").write_text(json.dumps({
        "schema": "wellforge-run/v1", "run_id": "r1", "command": "implement", "feature": "001-x",
        "rigor": "production", "started": "2026-09-01T10:00:00Z",
        "finished": "2026-09-01T10:30:00Z", "agents": [], "drift_events": [],
        "verdicts": {"qe": "PASS", "security": "PASS", "eval": "PASS"}}))
    (repo / "specs/001-x/eval-report.md").write_text("---\nspec: 001\nverdict: PASS\nscore: 90\n---\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "fixture")
    spec("done")
    return repo


def fire(hook: Path, repo: Path, **extra):
    payload = json.dumps({"tool_input": {"file_path": str(repo / "specs/001-x/spec.md")}})
    r = subprocess.run(["bash", str(hook)], input=payload, text=True, capture_output=True,
                       cwd=repo, env=env(CLAUDE_PROJECT_DIR=str(repo), **extra))
    return r.returncode, (r.stderr or "").strip()


def copy_pkg(tmp: Path, name: str) -> Path:
    """Just the two trees the guard touches, laid out as the package has them."""
    dst = tmp / name
    shutil.copytree(PKG / "hooks", dst / "hooks", symlinks=True)
    shutil.copytree(PKG / RUNTIME_REL, dst / RUNTIME_REL, symlinks=True)
    return dst


def main():
    if shutil.which("git") is None or not (PKG / NATIVE_HOOK_REL).is_file():
        print("SKIP: git or the generated Codex package is missing")
        return 0
    with tempfile.TemporaryDirectory(prefix="wf-native-gate-") as t:
        tmp = Path(t).resolve()
        good = project(tmp, "good", 2, 2)
        bad = project(tmp, "bad", 1, 3)
        native = PKG / NATIVE_HOOK_REL

        print("native package, as generated:")
        man = PKG / "hooks/scripts/lib/forge-state.sha256"
        case("the package ships a digest manifest covering forge-state.py",
             man.is_file() and "  scripts/forge-state.py\n" in man.read_text(), str(man))
        for mode, extra in (("interactive", {}), ("unattended", {"WELLFORGE_UNATTENDED": "1"}),
                            ("codex host", {"WELLFORGE_HOST": "codex"})):
            rc, err = fire(native, good, **extra)
            case(f"{mode}: a met gate is allowed", rc == 0 and "not verified" not in err, f"rc={rc} {err[-300:]}")
            rc, err = fire(native, bad, **extra)
            case(f"{mode}: an unmet gate is refused", rc == 2 and "unchecked" in err, f"rc={rc} {err[-300:]}")

        print("native package, damaged runtimes (each refused in every mode):")

        def damaged(name, mutate, expect):
            p = copy_pkg(tmp, name)
            mutate(p)
            for mode, extra in (("interactive", {}), ("unattended", {"WELLFORGE_UNATTENDED": "1"})):
                rc, err = fire(p / NATIVE_HOOK_REL, good, **extra)
                case(f"{name} ({mode}): refused", rc == 2 and expect in err, f"rc={rc} {err[-300:]}")

        def tamper(p):
            f = p / RUNTIME_REL / "scripts/forge-state.py"
            f.write_text(f.read_text() + "\n# tampered\n")

        def tamper_config(p):
            f = p / RUNTIME_REL / "config/risk-policy.yml"
            f.write_text(f.read_text() + "\n# tampered\n")

        def symlink(p):
            f = p / RUNTIME_REL / "scripts/forge-state.py"
            real = p / "elsewhere.py"
            shutil.move(f, real)
            f.symlink_to(real)

        def no_manifest(p):
            (p / "hooks/scripts/lib/forge-state.sha256").unlink()

        def escape(p):
            m = p / "hooks/scripts/lib/forge-state.sha256"
            (p / "skills/x.py").write_text("x\n")
            m.write_text(m.read_text() + "0" * 64 + "  ../../../x.py\n")

        def drop_state(p):
            m = p / "hooks/scripts/lib/forge-state.sha256"
            m.write_text("".join(l for l in m.read_text().splitlines(True)
                                 if not l.endswith("  scripts/forge-state.py\n")))

        damaged("tampered forge-state.py", tamper, "digest mismatch")
        damaged("tampered config", tamper_config, "digest mismatch")
        damaged("symlinked forge-state.py", symlink, "not a regular file")
        damaged("manifest missing", no_manifest, "no digest manifest")
        damaged("manifest path escape", escape, "escapes the runtime root")
        damaged("manifest without forge-state.py", drop_state, "does not cover")

        print("Claude plugin hook (unchanged):")
        rc, err = fire(CLAUDE_HOOK, good)
        case("claude: a met gate is allowed", rc == 0, f"rc={rc} {err[-300:]}")
        rc, err = fire(CLAUDE_HOOK, bad)
        case("claude: an unmet gate is refused", rc == 2 and "unchecked" in err, f"rc={rc} {err[-300:]}")
    print(f"\n{'FAIL' if FAILS else 'OK'}: codex-native-done-gate ({FAILS} failure(s))")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
