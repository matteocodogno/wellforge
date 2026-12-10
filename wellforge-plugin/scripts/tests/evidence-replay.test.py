#!/usr/bin/env python3
"""WF-024 T5 — the evidence-freshness migration, proven against the rule it replaces.

The legacy gate: an eval is stale when anything outside specs/ and .forge/ changed after
eval-report.md. The new rule (forge-state.py `evidence_applies`): stale unless every path changed
since the judged revision is a declared non-input of the kind. The migration may only be enabled
if the new rule is NEVER laxer than the legacy one except on paths the policy declares
non-inputs. This test checks that on

  1. synthetic repositories, calling BOTH real gate functions (`_eval_staleness` and
     `evidence_applies`) on the same tree;
  2. this repository's history: every commit that wrote a feature's eval-report.md, replayed
     against each later commit up to the feature's last one (legacy modelled on the path list:
     the rule is "any changed path outside specs/ or .forge/").

It prints the cases where the new rule is STRICTER (expected: spec, plan, task-text and
decisions edits after an eval). History is skipped, with a printed reason, in a shallow clone.
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", "..", ".."))
spec = importlib.util.spec_from_file_location("forge_state", os.path.join(HERE, "..", "forge-state.py"))
fs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fs)

passed = failed = 0


def check(desc, ok):
    global passed, failed
    if ok:
        passed += 1
    else:
        failed += 1
        print(f"  FAIL: {desc}")


POL = fs.evidence_policy()
NON_INPUT = set(((POL.get("kinds") or {}).get("eval") or {}).get("not_inputs") or {})


def legacy_stale(paths):
    return any(p.split("/", 1)[0] not in ("specs", ".forge") for p in paths)


def declared_exempt(paths, feature_rel):
    """Every path the legacy rule counts is in a declared non-input class."""
    return all(fs.classify_path(p, feature_rel, POL) in NON_INPUT
               for p in paths if p.split("/", 1)[0] not in ("specs", ".forge"))


# ── 1. synthetic: both real functions on one tree ──────────────────────────────
def git(r, *a):
    return subprocess.run(["git", "-C", r, *a], check=True, capture_output=True, text=True).stdout.strip()


def synthetic(edit_rel, text, label):
    r = tempfile.mkdtemp()
    try:
        git(r, "init", "-q", "-b", "main")
        git(r, "config", "user.email", "t@t"); git(r, "config", "user.name", "t")
        for rel, body in (("src/app.py", "x=1\n"), ("README.md", "r\n"), ("docs/plans/PLAN.md", "p\n"),
                          ("specs/010-ev/spec.md", "---\nid: 010\nslug: ev\nstatus: in-progress\n---\n# x\n"),
                          ("specs/010-ev/tasks.md", "---\nspec: 010\n---\n- [ ] T1: a — refs: AC-1\n"),
                          ("specs/011-o/spec.md", "---\nid: 011\nslug: o\nstatus: draft\n---\n# o\n")):
            os.makedirs(os.path.dirname(os.path.join(r, rel)), exist_ok=True)
            open(os.path.join(r, rel), "w").write(body)
        git(r, "add", "-A"); git(r, "commit", "-qm", "base")
        open(os.path.join(r, "specs/010-ev/eval-report.md"), "w").write("---\nverdict: PASS\n---\n")
        git(r, "add", "-A"); git(r, "commit", "-qm", "eval")
        rev = git(r, "rev-parse", "HEAD")
        time.sleep(1.05)                                   # legacy compares 1-second commit times
        p = os.path.join(r, edit_rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "a").write(text)
        git(r, "add", "-A"); git(r, "commit", "-qm", "after")
        fs._DIRTY_CACHE.clear(); fs._CLASS_CACHE.clear(); fs._CONTENT_COMMIT_CACHE.clear()
        old = fs._eval_staleness(os.path.join(r, "specs/010-ev"), r, os.path.join(r, "specs"), True)["stale"]
        new = not fs.evidence_applies("eval", {"revision": rev, "environment": fs.current_environment("eval", r),
                                               "policy": POL["version"]}, "specs/010-ev", r, POL)["applies"]
        changed = fs._changed_since(r, rev)
        ok = (not old) or new or declared_exempt(changed, "specs/010-ev")
        check(f"synthetic {label}: legacy stale={old} → new stale={new}", ok)
        return old, new
    finally:
        shutil.rmtree(r, ignore_errors=True)


stricter, relaxed = [], []
for rel, text, label in (("src/app.py", "y=2\n", "code"), ("README.md", "more\n", "README"),
                         ("tests/t.py", "t\n", "a test"), ("docs/plans/PLAN.md", "line\n", "roadmap"),
                         ("specs/010-ev/spec.md", "new requirement\n", "own spec body"),
                         ("specs/010-ev/decisions.md", "- default: x\n", "own decisions"),
                         ("specs/011-o/spec.md", "x\n", "other spec"), (".forge/runs/r.json", "{}\n", "trace")):
    old, new = synthetic(rel, text, label)
    if new and not old:
        stricter.append(f"synthetic: {label}")
    if old and not new:
        relaxed.append(f"synthetic: {label}")

# ── 2. this repository's history ───────────────────────────────────────────────
shallow = subprocess.run(["git", "-C", ROOT, "rev-parse", "--is-shallow-repository"],
                         capture_output=True, text=True).stdout.strip()
replayed = 0
if shallow != "false":
    print("  SKIP history replay: shallow clone (run locally on a full clone before enabling)")
else:
    for d in sorted(os.listdir(os.path.join(ROOT, "specs"))):
        rel = f"specs/{d}"
        evals = fs._git(ROOT, "log", "--format=%H", "--", f"{rel}/eval-report.md")
        last = (fs._git(ROOT, "log", "-1", "--format=%H", "--", rel) or "").strip()
        if not evals or not last:
            continue
        for ev in evals.split()[:6]:
            later = (fs._git(ROOT, "rev-list", "--reverse", f"{ev}..{last}") or "").split()[:40]
            for c in later:
                changed = fs._changed_since(ROOT, ev, c) or []
                old = legacy_stale(changed)
                res = fs.evidence_applies("eval", {"revision": ev, "environment": fs.current_environment("eval", ROOT),
                                                   "policy": POL["version"]}, rel, ROOT, POL, at=c)
                new = not res["applies"]
                replayed += 1
                ok = (not old) or new or declared_exempt(changed, rel)
                check(f"history {d} eval@{ev[:8]} vs {c[:8]}: legacy stale={old}, new stale={new}", ok)
                if new and not old:
                    stricter.append(f"{d} eval@{ev[:8]} vs {c[:8]}: {', '.join(res['changed_inputs'][:3])}")
                if old and not new:
                    relaxed.append(f"{d} eval@{ev[:8]} vs {c[:8]} (declared non-inputs only)")

print(f"  replayed {replayed} historical (eval, later commit) pairs")
print(f"  new rule STRICTER in {len(stricter)} case(s), e.g.:")
for x in stricter[:8]:
    print(f"    + {x}")
print(f"  new rule laxer ONLY on declared non-inputs in {len(relaxed)} case(s), e.g.:")
for x in relaxed[:8]:
    print(f"    - {x}")
print(f"\nevidence-replay: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
