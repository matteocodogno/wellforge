#!/usr/bin/env python3
"""Tests for workflow.py (WF-006): the plan rules and, in the second half, `compile`.

Plan rules (AC-2.1 .. AC-2.5, AC-3.2). Every rule has EXACTLY ONE invalid fixture under
fixtures/workflows/invalid/<rule>.json and the suite compares the fixture set with
`workflow.py rules`, so a rule with no fixture, or a fixture for no rule, fails. A fixture is a
small patch applied to the REAL committed definitions (never a copy of them): it names the rule
it exercises, the file it patches and the exact lines `workflow.py validate` must print. Valid
fixtures (fixtures/workflows/valid/) are patches that must validate with exit 0; a valid fixture
that is rejected fails the suite too.

Fixture format:
  {"rule": "cycle", "target": "mvp",
   "patch": [{"op": "add", "path": "/stages[id=tasks]/needs/-", "value": "verify"}],
   "expect": ["mvp.json: cycle at $.stages[1].needs: ... (expected ...)"]}
Ops are add ("-" appends), replace and remove. A path segment is a key, an index or a
`[id=<x>]` selector; `remove` with path "" drops the target definition. `target` is a tier or
"catalogue". `expect` is the exact stdout rejection list.

Run: wellforge-plugin/scripts/tests/workflow.test.py   (needs pyyaml; stdlib otherwise)
"""
import copy
import glob
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile

try:
    import yaml  # noqa: F401
except ImportError:
    sys.exit("workflow.test.py needs pyyaml (run it with: uv run --with pyyaml python <this file>)")

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(os.path.dirname(HERE))
SCRIPT = os.path.join(PLUGIN, "scripts", "workflow.py")
DEFS = os.path.join(PLUGIN, "config", "workflows")
FIXTURES = os.path.join(HERE, "fixtures", "workflows")

spec = importlib.util.spec_from_file_location("workflow_under_test", SCRIPT)
W = importlib.util.module_from_spec(spec)
sys.modules["workflow_under_test"] = W
spec.loader.exec_module(W)

passed = failed = 0


def check(desc, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"  FAIL: {desc}\n        want {want!r}\n        got  {got!r}")


def check_true(desc, cond, detail=""):
    check(desc + (f" ({detail})" if detail and not cond else ""), bool(cond), True)


# ── the patch language ───────────────────────────────────────────────────────────────────────
_SEG = re.compile(r"^([^\[\]]*)((?:\[[^\]]*\])*)$")


def _tokens(path):
    """'/stages[id=tasks]/needs/-' -> ['stages', ('id', 'tasks'), 'needs', '-']"""
    out = []
    for seg in path.split("/")[1:]:
        m = _SEG.match(seg)
        if not m:
            raise ValueError(f"bad path segment {seg!r}")
        if m.group(1) != "":
            out.append(m.group(1))
        for sel in re.findall(r"\[([^\]]*)\]", m.group(2)):
            out.append(("id", sel[3:]) if sel.startswith("id=") else int(sel))
    return out


def _slot(container, token):
    """The dict key or list index `token` names inside `container`."""
    if isinstance(container, list):
        if token == "-":
            return len(container)
        if isinstance(token, tuple):
            for i, item in enumerate(container):
                if item.get("id") == token[1]:
                    return i
            raise KeyError(f"no element with id {token[1]!r}")
        return int(token)
    return token


def apply_patch(doc, ops):
    """A patched deep copy of `doc`; `doc` itself is never touched."""
    doc = copy.deepcopy(doc)
    for op in ops:
        toks = _tokens(op["path"])
        parent = doc
        for t in toks[:-1]:
            parent = parent[_slot(parent, t)]
        slot = _slot(parent, toks[-1])
        kind = op["op"]
        if kind == "add":
            if isinstance(parent, list):
                parent.insert(slot, copy.deepcopy(op["value"]))
            else:
                parent[slot] = copy.deepcopy(op["value"])
        elif kind == "replace":
            parent[slot]  # must exist: a replace of nothing is a broken fixture
            parent[slot] = copy.deepcopy(op["value"])
        elif kind == "remove":
            del parent[slot]
        else:
            raise ValueError(f"unknown op {kind!r}")
    return doc


def real_documents():
    docs = {"catalogue": json.load(open(os.path.join(DEFS, "catalogue.json"), encoding="utf-8"))}
    for tier in ("spike", "mvp", "production"):
        docs[tier] = json.load(open(os.path.join(DEFS, f"{tier}.json"), encoding="utf-8"))
    return docs


def write_set(dest, docs):
    """Write a definitions directory: the real schema plus these documents."""
    os.makedirs(dest, exist_ok=True)
    with open(os.path.join(DEFS, W.SCHEMA_FILE), "rb") as fh:
        schema = fh.read()
    with open(os.path.join(dest, W.SCHEMA_FILE), "wb") as fh:
        fh.write(schema)
    for name, doc in docs.items():
        if doc is None:
            continue
        fname = "catalogue.json" if name == "catalogue" else f"{name}.json"
        with open(os.path.join(dest, fname), "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2)
            fh.write("\n")


def run_cli(*args):
    p = subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


def apply_fixture(fx):
    docs = real_documents()
    target = fx["target"]
    ops = []
    for op in fx["patch"]:
        if op["op"] == "remove" and op["path"] == "":
            docs[target] = None  # drop the whole target definition
        else:
            ops.append(op)
    if docs[target] is not None:
        docs[target] = apply_patch(docs[target], ops)
    return docs


def validate_fixture(fx):
    """(exit code, rejection lines, stdout) of `workflow.py validate` over the patched set."""
    with tempfile.TemporaryDirectory() as tmp:
        write_set(tmp, apply_fixture(fx))
        code, out, err = run_cli("validate", "--definitions", tmp)
    lines = []
    for line in out.splitlines():
        if not line.strip():
            break
        lines.append(line)
    return code, lines, out + err


def load_fixtures(kind):
    found = {}
    for path in sorted(glob.glob(os.path.join(FIXTURES, kind, "*.json"))):
        with open(path, encoding="utf-8") as fh:
            found[os.path.splitext(os.path.basename(path))[0]] = json.load(fh)
    return found


MESSAGE = re.compile(r"^(?P<file>[A-Za-z0-9_.-]+): (?P<rule>[a-z-]+) at (?P<loc>\S+): .+ \(expected .+\)$")


def plan_rule_tests():
    print("plan rules: the real definitions")
    code, out, err = run_cli("validate")
    check("the committed definitions validate (exit 0)", code, 0)
    check_true("success is only reported when every rule was checked", "ok:" in out and "INCOMPLETE" not in out, out)

    print("plan rules: the fixture set equals `workflow.py rules`")
    invalid, valid = load_fixtures("invalid"), load_fixtures("valid")
    rules = [r for r, _ in W.RULES]
    check("there are 35 plan rules", len(rules), 35)
    check("rules are unique", len(set(rules)), len(rules))
    check("invalid fixture stems == rule ids (exactly one per rule)", sorted(invalid), sorted(rules))
    check("the rules command lists every rule",
          sorted(l.split()[0] for l in run_cli("rules")[1].splitlines() if l and l.split()[0] in rules), sorted(rules))
    check_true("at least the three planned valid fixtures exist",
               {"production-build-raised-to-blocking", "production-fix-round-cap-1", "spike-without-notes"} <= set(valid),
               sorted(valid))

    print("plan rules: every invalid fixture is rejected with its exact message")
    for name in sorted(invalid):
        fx = invalid[name]
        check(f"{name}: names its own rule", fx.get("rule"), name)
        check_true(f"{name}: has an expected list", fx.get("expect"))
        code, lines, text = validate_fixture(fx)
        check(f"{name}: exit 1", code, 1)
        check(f"{name}: exact rejection lines", lines, fx["expect"])
        check_true(f"{name}: own rule among the rejections", any(f": {name} at " in l for l in lines), lines)
        for line in lines:
            m = MESSAGE.match(line)
            check_true(f"{name}: message has the AC-2.5 shape", m, line)
            if m:
                check_true(f"{name}: rule {m['rule']} is in RULES", m["rule"] in rules, line)

    print("plan rules: valid fixtures are accepted (a rejected valid fixture fails the suite)")
    for name in sorted(valid):
        fx = valid[name]
        check(f"{name}: expects nothing", fx.get("expect"), [])
        code, lines, text = validate_fixture(fx)
        check(f"{name}: exit 0", code, 0)
        check(f"{name}: no rejection lines", [l for l in lines if MESSAGE.match(l)], [])
        check_true(f"{name}: complete", "INCOMPLETE" not in text and "ok:" in text, text)


def main():
    plan_rule_tests()
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
