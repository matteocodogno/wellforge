#!/usr/bin/env python3
"""check-docs.py's drift rules added by WF-001, each proven in both directions.

WF-001 found the docs stating things the code no longer did, and three test suites CI never
ran. Each finding became a rule in check-docs.py; a rule nobody has seen fail is a comment.
This copies the repository to a temp dir, runs check-docs.py on the untouched copy (must
pass), then breaks one thing per case and asserts the rule names it:

  - FEATURES.md's agent count word vs the files in agents/;
  - every mutation tool quality-mutation.yml pins is named in FEATURES.md and README.md, and
    a new pin the rule does not know is a failure, not a silent pass;
  - an adapter README's Status section states no counts (the smoke test measures them);
  - every *.test.* suite is named on a non-comment line of ci.yml;
  - no workflow file carries a duplicate key (PyYAML keeps the last, GitHub refuses the file);
  - hono-ts-backend's example package.json pins what the hono-react preset pins, and the
    "a major behind" note does not come back;
  - degraded-mode docs (WF-002): doctor.md runs the preflight with --unattended and says the
    verdict line; SECURITY.md, FEATURES.md, doctor.md and PLUGIN-MIGRATIONS.md each name
    WELLFORGE_UNATTENDED, WELLFORGE_ALLOW_DEGRADED and "restart the session".

Run: uv run --with pyyaml python wellforge-plugin/scripts/tests/check-docs-drift.test.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
IGNORE = shutil.ignore_patterns(".git", ".venv", "node_modules", "__pycache__", ".forge")

passed = failed = 0


def case(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  ok    {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}")
        for line in detail.strip().splitlines()[-8:]:
            print(f"        {line}")


def check_docs(repo):
    r = subprocess.run([sys.executable, os.path.join("scripts", "check-docs.py")],
                       cwd=os.path.join(repo, "wellforge-plugin"), capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def edit(repo, rel, old, new):
    p = os.path.join(repo, rel)
    s = open(p, encoding="utf-8").read()
    if old not in s:
        raise SystemExit(f"fixture drift: {old!r} not found in {rel} — update this test")
    open(p, "w", encoding="utf-8").write(s.replace(old, new, 1))


def expect_failure(name, repo, needle, mutate):
    """Apply `mutate` to a fresh copy and assert check-docs fails naming `needle`."""
    work = tempfile.mkdtemp()
    try:
        copy = os.path.join(work, "r")
        shutil.copytree(repo, copy, ignore=IGNORE)
        mutate(copy)
        rc, out = check_docs(copy)
        case(name, rc != 0 and needle in out, f"rc={rc}\n{out}")
    finally:
        shutil.rmtree(work)


with tempfile.TemporaryDirectory() as tmp:
    base = os.path.join(tmp, "base")
    shutil.copytree(ROOT, base, ignore=IGNORE)

    rc, out = check_docs(base)
    case("the repository as it is passes", rc == 0, out)
    if rc != 0:
        print("\ncheck-docs fails on the untouched copy — every case below would be meaningless")
        sys.exit(1)

    # FEATURES.md agent count.
    expect_failure("'Eleven agents' with twelve in agents/ fails", base, "says 'Eleven agents'",
                   lambda r: edit(r, "docs/FEATURES.md", "Twelve agents with crisp",
                                  "Eleven agents with crisp"))
    expect_failure("a new agent file without the count raised fails", base, "agents/ has 13",
                   lambda r: shutil.copy(os.path.join(r, "wellforge-plugin", "agents", "scout.md"),
                                         os.path.join(r, "wellforge-plugin", "agents", "extra.md")))

    # Mutation tools named in the docs.
    expect_failure("FEATURES.md not naming gremlins fails", base,
                   "docs/FEATURES.md (Mutation testing) does not name gremlins",
                   lambda r: edit(r, "docs/FEATURES.md", "; Go modules run gremlins.", "."))
    expect_failure("README.md not naming mutmut fails", base, "README.md does not name mutmut",
                   lambda r: edit(r, "README.md", "mutmut for Python, ", ""))
    expect_failure("a new pinned mutation tool the rule does not know fails", base,
                   "pins NEWTOOL_VERSION",
                   lambda r: edit(r, ".github/workflows/quality-mutation.yml",
                                  "  GREMLINS_VERSION: 0.6.0\n",
                                  "  GREMLINS_VERSION: 0.6.0\n  NEWTOOL_VERSION: 1.0.0\n"))

    # Adapter README counts.
    expect_failure("a count in an adapter README Status fails", base,
                   "adapters/copilot/README.md Status states a count ('23 prompts')",
                   lambda r: edit(r, "adapters/copilot/README.md",
                                  "Generator complete: prompts,", "Generator complete: 23 prompts,"))

    # Every suite run by CI.
    def orphan_suite(r):
        p = os.path.join(r, "gates", "scripts", "tests", "orphan.test.py")
        open(p, "w").write("print('never run')\n")
    expect_failure("a suite ci.yml never names fails", base,
                   "gates/scripts/tests/orphan.test.py is never run", orphan_suite)

    def comment_only(r):
        orphan_suite(r)
        edit(r, ".github/workflows/ci.yml", "  hook-fixtures:\n",
             "  # gates/scripts/tests/orphan.test.py is mentioned only here\n  hook-fixtures:\n")
    expect_failure("a suite named only in a comment still fails", base,
                   "gates/scripts/tests/orphan.test.py is never run", comment_only)

    # hono-ts-backend's example pins = the hono-react preset's (TS stack migration, AC-2.3/3.1).
    setup = "wellforge-plugin/skills/hono-ts-backend/references/project-setup.md"
    expect_failure("a skill pin that differs from the preset's fails", base,
                   "pins zod ^3.24.1 but the hono-react preset pins ^4.6.7",
                   lambda r: edit(r, setup, '"zod": "^4.6.7"', '"zod": "^3.24.1"'))
    expect_failure("the 'a major behind' note coming back fails", base, "says its pins are a major behind",
                   lambda r: edit(r, setup, "## Package.json Scripts",
                                  "> Version pins below are a major behind.\n\n## Package.json Scripts"))

    # Degraded-mode docs (WF-002, AC-3.2 / AC-3.4): each plants one removal.
    doctor = "wellforge-plugin/commands/doctor.md"
    expect_failure("doctor.md not running the preflight with --unattended fails", base,
                   "does not run `guard-preflight.sh --unattended`",
                   lambda r: edit(r, doctor, 'guard-preflight.sh" --unattended; echo',
                                  'guard-preflight.sh"; echo'))
    expect_failure("doctor.md losing the verdict line fails", base,
                   "no longer says the verdict line",
                   lambda r: edit(r, doctor, "an unattended launch on this machine\nwould be allowed",
                                  "a launch would be allowed"))
    for rel, label in (("SECURITY.md", "SECURITY.md"), ("docs/FEATURES.md", "docs/FEATURES.md"),
                       (doctor, "wellforge-plugin/commands/doctor.md"),
                       ("wellforge-plugin/PLUGIN-MIGRATIONS.md",
                        "wellforge-plugin/PLUGIN-MIGRATIONS.md")):
        for token in ("WELLFORGE_UNATTENDED", "WELLFORGE_ALLOW_DEGRADED", "restart the session"):
            def remove(r, rel=rel, token=token):
                p = os.path.join(r, rel)
                s = open(p, encoding="utf-8").read()
                if token not in s:
                    raise SystemExit(f"fixture drift: {token!r} not in {rel}")
                open(p, "w", encoding="utf-8").write(s.replace(token, "REDACTED"))
            expect_failure(f"{label} not naming {token} fails", base,
                           f"{label} does not name `{token}`", remove)

    # Duplicate keys in a workflow file.
    expect_failure("a duplicate key in a workflow fails", base, "duplicate key 'name'",
                   lambda r: open(os.path.join(r, ".github", "workflows", "ui-slop.yml"), "a")
                   .write("name: duplicate\n"))

print(f"\ncheck-docs-drift: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
