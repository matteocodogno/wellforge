#!/usr/bin/env python3
"""Regression matrix for check-commit-msg.py — the Conventional Commits validator.

It blocks commits in every generated project twice over: the local commit-msg hook
(gates/hooks/commit-msg) and the commit-lint gate (.github/workflows/commit-lint.yml). Until
this file, CI only ever fed it real commit messages (ci.yml), i.e. the accepting half: nothing
proved it REJECTS anything, and a regex loosened by accident would have passed every check.

Each case runs the script as the hook and the gate do — as a process, on a file or on stdin —
and asserts the exit code; the rejections also assert the explanation is printed.

Run: python3 gates/scripts/tests/check-commit-msg.test.py
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "check-commit-msg.py")

passed = failed = 0


def check(desc, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
    else:
        failed += 1
        print(f"  FAIL  {desc}" + (f"\n        {detail}" if detail else ""))


def run(message, via="stdin"):
    if via == "stdin":
        p = subprocess.run([sys.executable, SCRIPT, "-"], input=message,
                           capture_output=True, text=True)
    else:
        with tempfile.NamedTemporaryFile("w", suffix="COMMIT_EDITMSG", delete=False) as f:
            f.write(message)
        try:
            p = subprocess.run([sys.executable, SCRIPT, f.name], capture_output=True, text=True)
        finally:
            os.unlink(f.name)
    return p.returncode, p.stdout + p.stderr


ACCEPTED = [
    "feat: add a thing",
    "fix(cli): doctor mislabeled gh auth",
    "refactor(commands)!: rename dispatch refs",
    "feat!: drop the old flag",
    "chore(release): v1.2.3",
    "docs(adr, site): two scopes",
    "test(gates/scripts): a path as scope",
    "build: bump",
    "ci: one more job",
    "perf: faster",
    "style: format",
    "revert: undo the thing",
    "feat: subject\n\nA body with: colons, and lines.\n\nCo-Authored-By: x <x@example.invalid>",
]
# git-generated subjects are exempt — the gate must never fight git itself.
EXEMPT = [
    "Merge branch 'main' into feature",
    'Revert "feat: add a thing"',
    "fixup! feat: add a thing",
    "squash! feat: add a thing",
    "amend! feat: add a thing",
]
REJECTED = [
    ("no type", "add a thing"),
    ("an unknown type", "feature: add a thing"),
    ("a capitalised type", "Feat: add a thing"),
    ("no space after the colon", "feat:add a thing"),
    ("no colon", "feat add a thing"),
    ("an empty description", "feat: "),
    ("an empty description after a scope", "fix(cli): "),
    ("an empty scope", "feat(): add a thing"),
    ("the ! after the colon", "feat:! add a thing"),
    ("a scope with a disallowed character", "feat(a:b): add a thing"),
    ("a leading space", " feat: add a thing"),
    ("a lowercase 'merge' is not git's subject", "merge branch 'x' into y"),
    ("a lowercase 'revert' is not git's subject", 'revert "feat: x"'),
    ("an empty message", ""),
    ("only comments", "# Please enter the commit message\n# Lines starting with '#' are ignored\n"),
]

for msg in ACCEPTED:
    rc, out = run(msg)
    check(f"accepts {msg.splitlines()[0]!r}", rc == 0, out.strip())
for msg in EXEMPT:
    rc, out = run(msg)
    check(f"exempts {msg!r}", rc == 0, out.strip())
for desc, msg in REJECTED:
    rc, out = run(msg)
    check(f"rejects {desc}: {msg!r}", rc == 1, f"rc={rc}")
    check(f"explains the rejection of {desc}", "expected:" in out and "types:" in out, out.strip())

# The subject is the first non-blank, non-comment line — git's editor template puts comments
# and blank lines around it, and the hook receives the file before git strips them.
rc, _ = run("\n# a comment first\n\nfeat: the real subject\n# trailing comment\n", via="file")
check("skips leading comments and blank lines (file mode)", rc == 0)
rc, _ = run("# a comment first\nnot conventional\n", via="file")
check("…and judges the first real line, not a later one", rc == 1)
rc, _ = run("feat: a thing\n", via="file")
check("reads a COMMIT_EDITMSG path, as the commit-msg hook passes it", rc == 0)
rc, _ = run("nope\n", via="file")
check("rejects from a file too", rc == 1)

# A message that only names a valid type later in the line is still rejected: the match is
# anchored at the start of the subject.
rc, _ = run("update docs; feat: sneaky")
check("the type must open the subject", rc == 1)

# No argument: a usage error, never a silent pass.
p = subprocess.run([sys.executable, SCRIPT], capture_output=True, text=True)
check("no argument → non-zero with a usage line", p.returncode != 0 and "usage" in p.stderr.lower(),
      f"rc={p.returncode} {p.stderr!r}")

print(f"\ncheck-commit-msg: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
