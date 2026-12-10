#!/usr/bin/env python3
"""context-pack.py (WF-024 P3): a task's pack carries every referenced AC and plan section in
full, its dependency state, the security invariants and its file scope, and names anything it
cannot resolve instead of dropping it."""
import importlib.util
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", "..", ".."))
spec = importlib.util.spec_from_file_location("context_pack", os.path.join(HERE, "..", "context-pack.py"))
cp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cp)

passed = failed = 0


def check(desc, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"  FAIL: {desc}\n        got:  {got!r}\n        want: {want!r}")


# ── a real numbered heading: WF-024 T4 (plan `## 9. Security`) ─────────────────────────────
wf24 = "20261210-factory-performance"
if os.path.isdir(os.path.join(ROOT, "specs", wf24)):
    text, _u = cp.build(ROOT, wf24, "T4")
    check("WF-024 T4: plan §9 Security is in the pack (AC-4.1)", "## 9. Security" in text, True)
    check("WF-024 T4: no 'no Security section' placeholder", "no Security / Invariants section" in text, False)

# ── a real task: WF-008 T9 ─────────────────────────────────────────────────────
wf8 = "20261207-workspace-isolation"
if os.path.isdir(os.path.join(ROOT, "specs", wf8)):
    text, unresolved = cp.build(ROOT, wf8, "T9")
    spec_text = open(os.path.join(ROOT, "specs", wf8, "spec.md")).read()
    check("WF-008 T9: AC-3.1's full text (both lines) is in the pack",
          "constructed from an explicit allowlist of non-secret" in text and "nothing else from the host environment" in text, True)
    check("WF-008 T9: an amendment-table AC (17.1) is quoted from its row", "**17.1 (new)**" in text, True)
    check("WF-008 T9: nothing unresolved", unresolved, [])
    check("WF-008 T9: the security invariants section is included",
          "## Security and lifecycle invariants" in text, True)
    check("WF-008 T9: its touch scope is listed", "- `wellforge-plugin/scripts/forgeworker/credentials.py`" in text, True)
    full = sum(len(open(os.path.join(ROOT, "specs", wf8, f)).read().split()) for f in ("spec.md", "plan.md", "tasks.md"))
    check(f"WF-008 T9: the pack ({len(text.split())} words) is under a fifth of spec+plan+tasks ({full})",
          len(text.split()) * 5 < full, True)
else:
    print("  SKIP WF-008 fixture: specs directory not present")

# ── fixtures ───────────────────────────────────────────────────────────────────
r = tempfile.mkdtemp()
d = os.path.join(r, "specs", "020-x")
os.makedirs(d)
open(os.path.join(d, "spec.md"), "w").write("""---
id: 020
slug: x
status: in-progress
---
# X

## Security invariants
- I1: tokens never logged.

## User stories
### US-1: a
- AC-1.1: Given a, when b, then c
  and the second line of AC-1.1.
- AC-1.2: unrelated criterion.
""")
open(os.path.join(d, "plan.md"), "w").write("""---
spec: 020
status: approved
---
# Plan

## 1. Overview
overview text

## 2. Store (AC-1.1)
store design
### 2.1 Schema
schema text

## 3. Other
other text

## Security
YES — tokens.
""")
open(os.path.join(d, "tasks.md"), "w").write("""---
spec: 020
---
- [x] T1: base — refs: AC-1.2 — deps: none
  - touch: `src/base.py`
- [ ] T2: store per §3 — refs: AC-1.1, AC-9.9 — deps: T1, Q1 — completes-after: T3
  - touch: `src/store.py`
  - done when: tests pass
- [ ] T3: other — refs: AC-1.2 — deps: T1
  - touch: unknown — spike first

## Pending decisions
- Q1 (open): which store? — class: contract — blocks: T2
""")
open(os.path.join(d, "history.md"), "w").write("---\nnormative: false\n---\nold plans\n")
text, unresolved = cp.build(r, "020-x", "T2")
check("fixture: AC-1.1 continuation line included", "and the second line of AC-1.1." in text, True)
check("fixture: an AC the task does not reference is not loaded", "unrelated criterion" in text, False)
check("fixture: the plan section whose heading names AC-1.1 is included with its subsection",
      "store design" in text and "schema text" in text, True)
check("fixture: a section cited as §3 is included", "other text" in text, True)
check("fixture: an unrelated plan section stays out (retrievable)", "overview text" in text, False)
check("fixture: a missing AC is listed as unresolved, not dropped", any("AC-9.9" in u for u in unresolved), True)
check("fixture: deps show T1 done and Q1 open with its question", "T1 (done)" in text and "Q1 (OPEN — which store?)" in text, True)
check("fixture: completes-after is shown separately", "completes-after (completion): T3 (not done)" in text, True)
check("fixture: spec and plan security sections are both included", "tokens never logged" in text and "YES — tokens." in text, True)
_plan = os.path.join(d, "plan.md")
_orig = open(_plan).read()
open(_plan, "w").write(_orig.replace("\n## Security\n", "\n## 9. Security\n"))
_t9, _ = cp.build(r, "020-x", "T2")
check("AC-4.1: a numbered plan Security heading (## 9. Security) is included", "YES — tokens." in _t9, True)
open(_plan, "w").write(_orig.replace("\n## Security\n", "\n## 9 Securityless notes\n"))
_t9, _ = cp.build(r, "020-x", "T2")
check("AC-4.1: a heading that only starts with the word is not taken as Security", "YES — tokens." in _t9, False)
open(_plan, "w").write(_orig)
check("fixture: non-normative history is listed, marked, not loaded",
      ("history.md (normative: false" in text, "old plans" in text), (True, False))
check("fixture: the overview heading is offered for retrieval", "- 1. Overview" in text, True)
text, _ = cp.build(r, "020-x", "T3")
check("fixture: an unknown footprint is stated, never widened silently", "unknown" in text.split("## Authorized scope")[1].split("##")[0], True)
os.remove(os.path.join(d, "plan.md"))
open(os.path.join(d, "tasks.md"), "a").write("\n## Architecture notes\n- Contracts: POST /x → 201\n")
text, _ = cp.build(r, "020-x", "T2")
check("fixture: without plan.md (mvp) the Architecture notes are the plan", "POST /x → 201" in text, True)
try:
    cp.build(r, "020-x", "T9")
    check("fixture: an unknown task id exits", False, True)
except SystemExit:
    check("fixture: an unknown task id exits", True, True)
shutil.rmtree(r, ignore_errors=True)

print(f"\ncontext-pack: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
