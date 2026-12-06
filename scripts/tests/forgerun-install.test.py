#!/usr/bin/env python3
"""The run-state layer as it is installed: `forgerun` + `forge-run.py` in a generated Codex layout.

WF-007 ships a Python PACKAGE, not just flat scripts (adapters/deterministic.py PACKAGES). A
package can be present in the source tree and still not work where it is installed - a missed
file, a lost exec bit, an import that resolves to the source tree because the test ran from it.
So this generates the per-project Codex layout into a temp dir with the real generator and
exercises it from there, with the working directory in an unrelated git repository:

  copied      every .py of wellforge-plugin/scripts/forgerun/ and forge-run.py is in
              .codex/wellforge/scripts/, byte-identical and with the same exec bit; nothing else
              (no __pycache__, no stray file) is in the generated package
  resolved    the generated forge-run.py imports `forgerun` from the generated copy, not from
              the source tree
  works       from the generated layout `info`, `run create`, `run show` and `doctor` succeed
              against a throwaway git repository (the store lands under its .git)
  shipped     the compiled plan the CLI is given is the generated config copy

Run: python scripts/tests/forgerun-install.test.py   (a Python whose SQLite is >= 3.51.3; the
generator needs pyyaml - this falls back to `uv run --with pyyaml` for it)
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
PLUGIN = os.path.join(ROOT, "wellforge-plugin")
GENERATOR = os.path.join(ROOT, "adapters", "codex", "generate.py")
SRC_SCRIPTS = os.path.join(PLUGIN, "scripts")
ENV = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null",
           PYTHONDONTWRITEBYTECODE="1")
for k in ("PYTHONPATH", "CLAUDE_PROJECT_DIR", "PLUGIN_ROOT"):
    ENV.pop(k, None)

passed = failed = 0


def case(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  ok    {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}")
        for line in str(detail).strip().splitlines()[-12:]:
            print(f"          {line}")


def generator_cmd():
    try:
        import yaml  # noqa: F401
        return [sys.executable, GENERATOR]
    except ImportError:
        if shutil.which("uv"):
            return ["uv", "run", "--quiet", "--with", "pyyaml", "python", GENERATOR]
        raise SystemExit("forgerun-install: the Codex generator needs pyyaml (or uv to fetch it)")


def py_files(root):
    out = {}
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x != "__pycache__"]
        for f in files:
            p = os.path.join(d, f)
            out[os.path.relpath(p, root)] = p
    return out


def run(args, cwd, **kw):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, env=ENV, **kw)


def wiring():
    """D1 (WF-007 QE round 1): forgerun-export feeds its export to forge-state.py, which reads spec
    frontmatter with pyyaml. A uv-managed Python has none, so the CI step and check-all's uv
    fallback must add it, and the suite must refuse loudly - not fail an assertion - without it."""
    ci = open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8").read()
    step = [ln for ln in ci.splitlines() if "forgerun-export.test.py" in ln and "run:" in ln]
    case("the CI step for forgerun-export runs it with pyyaml",
         len(step) == 1 and "--with pyyaml" in step[0], step)
    case("ci.yml no longer says the run-state suites need no pyyaml",
         "no pyyaml" not in ci.lower().replace("without pyyaml", ""), "a stale 'no pyyaml' comment")
    sh = open(os.path.join(ROOT, "scripts", "check-all.sh"), encoding="utf-8").read()
    fn = sh[sh.index("forgerun_py() {"):sh.index("\n}\n", sh.index("forgerun_py() {"))]
    uv_lines = [ln for ln in fn.splitlines() if "uv run" in ln]
    case("check-all's uv fallback for the run-state suites adds pyyaml",
         len(uv_lines) == 1 and "--with pyyaml" in uv_lines[0], uv_lines)
    case("check-all's system-python branch also requires pyyaml (the export suite needs it)",
         "yaml" in fn.split("elif")[0].split("then")[0], fn)
    with tempfile.TemporaryDirectory(prefix="forgerun-noyaml-") as d:
        with open(os.path.join(d, "yaml.py"), "w") as f:
            f.write("raise ImportError('pyyaml blocked for this test')\n")
        r = subprocess.run([sys.executable, os.path.join(SRC_SCRIPTS, "tests", "forgerun-export.test.py")],
                           capture_output=True, text=True, env=dict(ENV, PYTHONPATH=d), cwd=d)
    case("forgerun-export without pyyaml refuses loudly: exit 2 naming pyyaml, no assertion output",
         r.returncode == 2 and "pyyaml" in r.stderr and "FAIL" not in r.stdout, r.stdout + r.stderr)


def main():
    wiring()
    if sqlite3.sqlite_version_info < (3, 51, 3):
        raise SystemExit(f"forgerun-install: this Python links SQLite {sqlite3.sqlite_version}; "
                         "the run-state layer needs >= 3.51.3 (use a uv-managed Python 3.13)")
    tmp = tempfile.mkdtemp(prefix="forgerun-install-")
    try:
        proj = os.path.join(tmp, "proj")
        g = run(generator_cmd() + ["--out", proj, "--plugin", PLUGIN], cwd=tmp)
        case("the Codex generator runs", g.returncode == 0, g.stdout + g.stderr)
        wf = os.path.join(proj, ".codex", "wellforge")
        scripts = os.path.join(wf, "scripts")
        cli = os.path.join(scripts, "forge-run.py")

        # copied: byte-identical, same exec bit, nothing extra
        src_pkg = py_files(os.path.join(SRC_SCRIPTS, "forgerun"))
        src_pkg = {k: v for k, v in src_pkg.items() if k.endswith(".py")}
        gen_pkg = py_files(os.path.join(scripts, "forgerun"))
        case("the package ships every .py of the source package",
             bool(src_pkg) and set(src_pkg) == set(gen_pkg),
             f"only in source: {sorted(set(src_pkg) - set(gen_pkg))}\n"
             f"only in generated: {sorted(set(gen_pkg) - set(src_pkg))}")
        same = [k for k in src_pkg if k in gen_pkg and
                open(src_pkg[k], "rb").read() == open(gen_pkg[k], "rb").read()]
        case("the package files are byte-identical to the plugin sources",
             set(same) == set(src_pkg), sorted(set(src_pkg) - set(same)))
        case("the package files are executable like the shipped scripts",
             all(os.access(p, os.X_OK) for p in gen_pkg.values()))
        case("forge-run.py is byte-identical and executable",
             os.path.isfile(cli)
             and open(cli, "rb").read() == open(os.path.join(SRC_SCRIPTS, "forge-run.py"), "rb").read()
             and os.access(cli, os.X_OK))
        case("no __pycache__ or non-.py file in the generated package",
             not any("__pycache__" in p or not p.endswith(".py") for p in gen_pkg),
             sorted(gen_pkg))
        readme = open(os.path.join(wf, "README.md"), encoding="utf-8").read()
        case("the generated README lists forge-run.py and the package",
             "scripts/forge-run.py`" in readme and "scripts/forgerun/`" in readme)

        # resolved: from an unrelated cwd, the CLI's import is the generated copy
        repo = os.path.join(tmp, "repo")
        os.makedirs(repo)
        run(["git", "init", "-q", "-b", "main", "."], cwd=repo, check=True)
        probe = ("import runpy,sys; runpy.run_path(sys.argv[1], run_name='probe'); "
                 "import forgerun; print(forgerun.__file__)")
        r = run([sys.executable, "-c", probe, cli], cwd=repo)
        got = os.path.realpath(r.stdout.strip()) if r.returncode == 0 else ""
        case("`import forgerun` resolves to the generated copy",
             got == os.path.realpath(os.path.join(scripts, "forgerun", "__init__.py")),
             r.stdout + r.stderr)
        case("it does not resolve to the source tree",
             bool(got) and not got.startswith(os.path.realpath(SRC_SCRIPTS) + os.sep), got)

        # works: the verbs, from the generated layout
        plan = os.path.join(wf, "config", "workflows", "compiled", "spike.plan.json")
        case("the compiled plan ships next to it", os.path.isfile(plan), plan)

        def cli_run(*a):
            return run([sys.executable, cli, "--start-dir", repo, *a], cwd=repo)

        r = cli_run("info")
        info = json.loads(r.stdout) if r.returncode == 0 else {}
        case("forge-run.py info works", r.returncode == 0 and info.get("path", "").endswith(os.path.join("run-state", "runstate.sqlite3")),
             r.stdout + r.stderr)
        r = cli_run("run", "create", "--feature", "install", "--command", "implement", "--plan", plan)
        created = json.loads(r.stdout) if r.returncode == 0 else {}
        case("forge-run.py run create works", r.returncode == 0 and created.get("state") == "open",
             r.stdout + r.stderr)
        r = cli_run("run", "show", created.get("run_id", "missing"))
        shown = json.loads(r.stdout) if r.returncode == 0 else {}
        case("forge-run.py run show returns the run",
             r.returncode == 0 and shown.get("run_id") == created.get("run_id"), r.stdout + r.stderr)
        r = cli_run("doctor")
        doc = json.loads(r.stdout) if r.returncode == 0 else {}
        case("forge-run.py doctor passes from the generated layout",
             r.returncode == 0 and doc.get("ok") is True, r.stdout + r.stderr)
        case("the store lives under the repository's .git, not in the work tree",
             os.path.isfile(os.path.join(repo, ".git", "wellforge", "run-state", "runstate.sqlite3"))
             and run(["git", "status", "--porcelain"], cwd=repo).stdout.strip() == "")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\nforgerun-install: {passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
