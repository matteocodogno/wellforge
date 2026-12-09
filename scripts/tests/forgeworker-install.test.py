#!/usr/bin/env python3
"""The worker-isolation layer as it is installed: `forgeworker` + `forge-worker.py` (WF-008 T16, AC-11.3).

adapters/deterministic.py ships the layer the way it ships forgerun / forge-run.py: SCRIPTS names the CLI,
PACKAGES the package. A package can be present in the source tree and still not work where it is installed
(a missed module, a lost exec bit, an import resolving back to the source tree). So this renders the layer
three ways - the Codex generator (the real per-project layout), and the OpenCode and Copilot roots through
`deterministic.ship` - into temp directories and checks each one:

  file set    the shipped .py set equals the source set (nothing missing, nothing extra), including backends/
              and helpers/; no __pycache__, no test, no fixture, no non-.py file; byte-identical, exec bit kept
  library     with only the shipped scripts directory on sys.path, `forgeworker` and every submodule import,
              and resolve to the shipped copy, not the source tree
  CLI         `forge-worker.py check` and `--help` run from the shipped copy (the protected-installation first
              stage runs first: on a host whose interpreter or directories are not root-owned and not
              group/other-writable it refuses with exit 3 and a `closure_unverified` JSON naming the path -
              that refusal is the CLI working; a traceback, an ImportError or any other exit is the failure)
  README      the generated README lists the CLI and the package

Standard library plus pyyaml for the Codex generator (this falls back to `uv run --with pyyaml` for it).
Run: python scripts/tests/forgeworker-install.test.py
"""
import importlib
import json
import os
import pkgutil
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
PLUGIN = os.path.join(ROOT, "wellforge-plugin")
GENERATOR = os.path.join(ROOT, "adapters", "codex", "generate.py")
SRC_SCRIPTS = os.path.join(PLUGIN, "scripts")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(ROOT, "adapters"))
import deterministic  # noqa: E402

ENV = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null", PYTHONDONTWRITEBYTECODE="1")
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
        raise SystemExit("forgeworker-install: the Codex generator needs pyyaml (or uv to fetch it)")


def files(root):
    """Every file under root as relative path -> absolute path, ignoring __pycache__ directories."""
    out = {}
    for d, dirs, names in os.walk(root):
        dirs[:] = [x for x in dirs if x != "__pycache__"]
        for f in names:
            p = os.path.join(d, f)
            out[os.path.relpath(p, root)] = p
    return out


def read(p):
    with open(p, "rb") as f:
        return f.read()


def check_layout(label, scripts, readme):
    """scripts: the shipped scripts/ directory; readme: the generated README (or None)."""
    src = {k: v for k, v in files(os.path.join(SRC_SCRIPTS, "forgeworker")).items() if k.endswith(".py")}
    case(f"[{label}] the source package has the expected shape (backends/ and helpers/ included)",
         {"__init__.py", os.path.join("backends", "base.py"), os.path.join("helpers", "provision.py")} <= set(src),
         sorted(src))
    shipped_dir = os.path.join(scripts, "forgeworker")
    raw = []
    for d, dirs, names in os.walk(shipped_dir):
        raw += [os.path.relpath(os.path.join(d, n), shipped_dir) for n in names]
        raw += [os.path.relpath(os.path.join(d, x), shipped_dir) for x in dirs if x in ("__pycache__", "tests", "fixtures")]
    shipped = files(shipped_dir)
    case(f"[{label}] the shipped file set equals the source set",
         set(shipped) == set(src),
         f"missing: {sorted(set(src) - set(shipped))}\nextra: {sorted(set(shipped) - set(src))}")
    case(f"[{label}] no __pycache__, non-.py file, test or fixture in the shipped package",
         not any("__pycache__" in p or "fixture" in p.lower() or "test" in os.path.basename(p).lower()
                 or not p.endswith(".py") for p in raw),
         sorted(raw))
    same = [k for k in src if k in shipped and read(src[k]) == read(shipped[k])]
    case(f"[{label}] the shipped modules are byte-identical to the plugin sources", set(same) == set(src),
         sorted(set(src) - set(same)))
    case(f"[{label}] the shipped modules are executable like the shipped scripts",
         bool(shipped) and all(os.access(p, os.X_OK) for p in shipped.values()))
    cli = os.path.join(scripts, "forge-worker.py")
    case(f"[{label}] forge-worker.py is byte-identical and executable",
         os.path.isfile(cli) and read(cli) == read(os.path.join(SRC_SCRIPTS, "forge-worker.py"))
         and os.access(cli, os.X_OK))
    if readme is not None:
        text = open(readme, encoding="utf-8").read()
        case(f"[{label}] the generated README lists forge-worker.py and the package",
             "scripts/forge-worker.py`" in text and "scripts/forgeworker/`" in text, text[-400:])
        case(f"[{label}] the README lists the package as one row, not one row per module",
             "forgeworker/authz.py" not in text and text.count("scripts/forgeworker/`") == 1)
    return cli, src


def check_library(label, scripts, src):
    """Import every submodule with only the shipped scripts/ directory on the path (isolated interpreter)."""
    probe = (
        "import importlib, os, pkgutil, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "import forgeworker\n"
        "bad = []\n"
        "for m in pkgutil.walk_packages(forgeworker.__path__, 'forgeworker.'):\n"
        "    if m.name in sys.argv[3:]:\n"
        "        continue\n"
        "    try:\n"
        "        mod = importlib.import_module(m.name)\n"
        "    except Exception as e:\n"
        "        bad.append(m.name + ': ' + repr(e)); continue\n"
        "    if not os.path.realpath(mod.__file__).startswith(os.path.realpath(sys.argv[1]) + os.sep):\n"
        "        bad.append(m.name + ' resolves outside the shipped copy: ' + mod.__file__)\n"
        "print(os.path.realpath(forgeworker.__file__)); print('\\n'.join(bad))\n")
    # probe_script.py is not a library module: it is the program the container backend sends INTO a worker
    # container and reads sys.argv at import time, so importing it here would be wrong, not informative.
    r = subprocess.run([sys.executable, "-I", "-c", probe, scripts, "-", "forgeworker.backends.probe_script"],
                       capture_output=True, text=True, env=ENV, cwd=tempfile.gettempdir())
    lines = r.stdout.splitlines()
    got = lines[0] if lines else ""
    bad = [ln for ln in lines[1:] if ln]
    case(f"[{label}] `import forgeworker` resolves to the shipped copy, not the source tree",
         r.returncode == 0 and got == os.path.realpath(os.path.join(scripts, "forgeworker", "__init__.py"))
         and not got.startswith(os.path.realpath(SRC_SCRIPTS) + os.sep), r.stdout + r.stderr)
    case(f"[{label}] every shipped submodule (backends/, helpers/ included) imports from the shipped copy",
         r.returncode == 0 and not bad, "\n".join(bad) + r.stderr)


def check_cli(label, cli):
    def go(*args):
        # The CLI's contract: an absolute interpreter, -I -S, an empty constructed environment.
        r = subprocess.run([sys.executable, "-I", "-S", cli, *args], capture_output=True, text=True,
                           env={}, cwd=tempfile.gettempdir())
        return r

    for args in (("check",), ("--help",)):
        r = go(*args)
        out = r.stdout.strip()
        try:
            doc = json.loads(out.splitlines()[-1]) if out else {}
        except ValueError:
            doc = {}
        ok_run = r.returncode == 0 and ("forge-worker" in out or doc.get("ok") is True)
        refused = (r.returncode == 3 and doc.get("ok") is False
                   and doc.get("error", {}).get("code") == "closure_unverified"
                   and doc["error"].get("detail", {}).get("check") == "first_stage"
                   and doc["error"]["detail"].get("path") and doc["error"]["detail"].get("reason"))
        case(f"[{label}] forge-worker.py {' '.join(args)} runs from the shipped copy "
             "(ok, or the first stage's own refusal, never a crash)",
             (ok_run or refused) and "Traceback" not in r.stderr,
             f"rc={r.returncode}\n{r.stdout}\n{r.stderr}")


def main():
    case("deterministic.py ships forge-worker.py and the forgeworker package",
         "forge-worker.py" in deterministic.SCRIPTS and "forgeworker" in deterministic.PACKAGES)
    tmp = tempfile.mkdtemp(prefix="forgeworker-install-")
    try:
        # Codex: the real generator, the per-project layout.
        proj = os.path.join(tmp, "codex")
        g = subprocess.run(generator_cmd() + ["--out", proj, "--plugin", PLUGIN], capture_output=True, text=True,
                           env=ENV, cwd=tmp)
        case("the Codex generator runs", g.returncode == 0, g.stdout + g.stderr)
        wf = os.path.join(proj, ".codex", "wellforge")
        scripts = os.path.join(wf, "scripts")
        cli, src = check_layout("codex", scripts, os.path.join(wf, "README.md"))
        check_library("codex", scripts, src)
        check_cli("codex", cli)

        # OpenCode and Copilot call the same ship(); their roots are rendered through it directly.
        for label, rel in (("opencode", os.path.join(".opencode", "wellforge")),
                           ("copilot", os.path.join(".github", "wf-skills"))):
            out = os.path.join(tmp, label)
            deterministic.ship(PLUGIN, out, rel)
            root = os.path.join(out, rel)
            cli, src = check_layout(label, os.path.join(root, "scripts"), os.path.join(root, "README.md"))
            check_library(label, os.path.join(root, "scripts"), src)
            check_cli(label, cli)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\nforgeworker-install: {passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
