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
import ast
import copy
import glob
import hashlib
import importlib.util
import json
import os
import re
import shutil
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
    for tier in ("mvp", "production"):      # the native profile (WF-024), target "native/<tier>"
        docs[f"native/{tier}"] = json.load(open(os.path.join(DEFS, "native", f"{tier}.json"), encoding="utf-8"))
    return docs


def write_set(dest, docs):
    """Write a definitions directory: the real schema plus these documents."""
    os.makedirs(dest, exist_ok=True)
    for name in (W.SCHEMA_FILE, "plan-0.1.schema.json"):
        shutil.copy(os.path.join(DEFS, name), os.path.join(dest, name))
    for name, doc in docs.items():
        if doc is None:
            continue
        fname = "catalogue.json" if name == "catalogue" else f"{name}.json"
        os.makedirs(os.path.dirname(os.path.join(dest, fname)), exist_ok=True)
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
        prof = fx["target"].split("/")[0] if "/" in fx["target"] else None
        code, out, err = run_cli("validate", "--definitions", tmp, *(("--profile", prof) if prof else ()))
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
    check("there are 36 plan rules", len(rules), 36)
    check("rules are unique", len(set(rules)), len(rules))
    check("invalid fixture stems == rule ids (exactly one per rule)", sorted(invalid), sorted(rules))
    check("the rules command lists every rule",
          sorted(l.split()[0] for l in run_cli("rules")[1].splitlines() if l and l.split()[0] in rules), sorted(rules))
    check_true("at least the three planned valid fixtures exist",
               {"production-build-raised-to-blocking", "production-fix-round-cap-1", "spike-without-notes"} <= set(valid),
               sorted(valid))
    check_true("the negative cases exist: sequential verdicts on different revisions, a token inside a longer word, a value inside a longer number",
               {"sequential-verdicts-on-different-revisions", "harness-token-inside-a-longer-word",
                "numbers-and-words-that-only-contain-a-canonical-value"} <= set(valid), sorted(valid))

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

    print("plan rules: extra rejection cases (invalid-more/<rule>--<case>.json): the done-gate verdicts and the human gates")
    more = load_fixtures("invalid-more")
    check_true("the extra cases cover the branches of these rules that the one-per-rule fixture does not reach",
               {n.split("--")[0] for n in more} == {"policy-vs-done-gate", "tier-drops", "agent-passes-human-gate", "self-review",
                                                    "mode-below-rule", "restated-value", "fix-round-cap", "floor-missing",
                                                    "unknown-gate-condition", "rigor-lowering"}, sorted(more))
    check_true("two extra cases modify the catalogue itself (the security invariants)",
               sorted(n for n in more if more[n]["target"] == "catalogue" and ("secret-scan" in n or "cve-audit" in n))
               == ["floor-missing--catalogue-secret-scan-not-in-the-floor",
                   "mode-below-rule--catalogue-cve-audit-blocks-only-from-production"], sorted(more))
    check("twenty-four extra cases exist", len(more), 24)
    for name in sorted(more):
        fx = more[name]
        rule = name.split("--")[0]
        check(f"{name}: names its own rule", fx.get("rule"), rule)
        code, lines, text = validate_fixture(fx)
        check(f"{name}: exit 1", code, 1)
        check(f"{name}: exact rejection lines", lines, fx["expect"])
        check_true(f"{name}: own rule among the rejections", any(f": {rule} at " in l for l in lines), lines)

    # The stage `sets` branch, evaluate-stage self-review, the goal-type gate recorder, the unmodelled branch of
    # mode-below-rule, rounds_per_grant: each is one rule branch the one-per-rule fixture does not take.
    print("plan rules: AC-2.3 / AC-2.4 branches (the second reading of each rule)")
    for name, rule_text in (("agent-passes-human-gate--stage-sets-approved", "stage 'specify' sets 'spec.md' to approved"),
                            ("agent-passes-human-gate--goal-type-gate-recorded-by-agent", "human gate 'mini-plan-approval' is recorded by agent 'architect'"),
                            ("self-review--evaluate-stage-run-by-the-implementer", "evaluate stage 'evaluate' is run by 'backend-dev'"),
                            ("mode-below-rule--blocking-check-unmodelled", "'sast-high' is unmodelled at mvp"),
                            ("fix-round-cap--rounds-per-grant", "rounds_per_grant 2 is above the rule"),
                            ("rigor-lowering--graduation-to-the-same-tier", "graduation to 'mvp' is not above 'mvp'"),
                            ("unknown-gate-condition--precondition", "'every task finished' is not a done-gate condition"),
                            ("floor-missing--blocking-policy-without-a-verification", "has no blocking security-floor check 'secret-scan'")):
        check_true(f"{name}: the rejection says which branch it took", any(rule_text in l for l in more[name]["expect"]), more[name]["expect"])
    check("the stage-sets case is the only rejection (a stage that sets approved is not also a gate error)",
          len(more["agent-passes-human-gate--stage-sets-approved"]["expect"]), 1)
    check_true("a catalogue goal-type gate case modifies the catalogue itself",
               more["agent-passes-human-gate--goal-type-gate-recorded-by-agent"]["target"] == "catalogue")
    print("plan rules: restated values - minutes, trigger globs, trigger words, gate-condition reasons (AC-1.3)")
    for name, frag in (("restated-value--wallclock-minutes", "'30 minutes' restates rigor-budgets.yml"),
                       ("restated-value--trigger-glob", "'**/security/**' restates security-triggers.yml"),
                       ("restated-value--gate-condition-reason", "restates forge-state.py GATE_CONDITIONS"),
                       ("restated-value--trigger-words-listed", "'token, session, password' restates security-triggers.yml"),
                       ("restated-value--quoted-trigger-word", "'payment' restates security-triggers.yml")):
        check_true(f"{name}: names what was restated", any(frag in l for l in more[name]["expect"]), more[name]["expect"])

    print("plan rules: the catalogue's human gates are the definitions' (the canonical source of the gate count)")
    docs = real_documents()
    for tier in ("spike", "mvp", "production"):
        check(f"{tier}: definition human gates == catalogue tier_human_gates",
              [{"id": g["id"], "artifact": g["artifact"]} for g in docs[tier]["human_gates"]],
              docs["catalogue"]["tier_human_gates"][tier])

    print("load: a definition file that cannot be read is a clean LoadError (exit 2), never a traceback")
    with tempfile.TemporaryDirectory() as tmp:
        deep = os.path.join(tmp, "deep")
        write_set(deep, real_documents())
        with open(os.path.join(deep, "mvp.json"), "w", encoding="utf-8") as fh:
            fh.write("[" * 100000 + "]" * 100000)
        # Whether a 100k-deep array raises RecursionError depends on the Python build: the C
        # decoder on CI (ubuntu) parses it, and the set is then rejected as a non-definition
        # (exit 1); macOS recurses and the loader refuses it (exit 2). Either way: refused,
        # never a traceback. The RecursionError path itself is forced below, on every build.
        code, o, e = run_cli("validate", "--definitions", deep)
        check_true("deeply nested JSON: refused (exit 1 or 2)", code in (1, 2), (code, o + e))
        check_true("deeply nested JSON: no traceback", "Traceback" not in o + e, o + e)
        big = os.path.join(tmp, "big")
        write_set(big, real_documents())
        with open(os.path.join(big, "mvp.json"), "w", encoding="utf-8") as fh:
            fh.write('{"x": "' + "a" * (W.MAX_JSON_BYTES + 1) + '"}')
        code, o, e = run_cli("validate", "--definitions", big)
        check("an oversized file: exit 2", code, 2)
        check_true("an oversized file: says so, no traceback", "not read" in o + e and "Traceback" not in o + e, o + e)
        code, o, e = run_cli("compile", "mvp", "--definitions", deep)
        # exit 2 (loader refused it): the message is on stderr, stdout stays empty.
        # exit 1 (parsed, then rejected): the rejection report is on stdout by design, no plan.
        refused = (code == 2 and o == "") or (code == 1 and "refusing to compile" in o and '"plan_sha256"' not in o)
        check_true("compile on deeply nested JSON: refused, no plan written, no traceback",
                   refused and "Traceback" not in o + e, (code, o, e))

        def deep_raises(*a, **kw):
            raise RecursionError("maximum recursion depth exceeded")

        real_load = W.json.load
        W.json.load = deep_raises
        try:
            W._read_json(os.path.join(deep, "catalogue.json"))
            check_true("forced RecursionError: a LoadError", False, "no exception")
        except RecursionError:
            check_true("forced RecursionError: did not escape the loader", False, "RecursionError escaped")
        except W.LoadError as exc:
            check_true("forced RecursionError: LoadError says nested too deeply", "nested too deeply" in str(exc), str(exc))
        finally:
            W.json.load = real_load


# ══ security invariants (T19): a catalogue edit cannot drop the secret scan or relax the CVE audit ════════
def _drop_check(docs, cid):
    docs["catalogue"]["checks"] = [c for c in docs["catalogue"]["checks"] if c["id"] != cid]
    for tier in ("spike", "mvp", "production"):
        docs[tier]["policy"].pop(cid, None)
        docs[tier]["verifications"] = [v for v in docs[tier]["verifications"] if v["id"] != cid]


def _check(docs, cid):
    return next(c for c in docs["catalogue"]["checks"] if c["id"] == cid)


def _run_docs(docs, *args):
    with tempfile.TemporaryDirectory() as tmp:
        write_set(tmp, docs)
        code, out, err = run_cli(*args, "--definitions", tmp)
    return code, [l for l in out.splitlines() if l.strip() and MESSAGE.match(l)], out + err


def security_invariant_tests():
    print("security invariants: the catalogue and the definitions edited TOGETHER (a coordinated edit passes every other rule)")
    FLOOR = "'secret-scan' is not in the security floor (expected true \u2014 the secret scan is the global floor)"
    def secret_gone(d):
        _drop_check(d, "secret-scan")

    def secret_not_floor_from_production(d):
        _check(d, "secret-scan").update(floor=False, blocking_from="production")
        d["spike"]["policy"]["secret-scan"] = "advisory"
        d["mvp"]["policy"]["secret-scan"] = "advisory"

    def secret_not_floor(d):
        _check(d, "secret-scan")["floor"] = False

    def secret_from_mvp(d):
        _check(d, "secret-scan")["blocking_from"] = "mvp"

    def secret_from_null(d):
        _check(d, "secret-scan")["blocking_from"] = None

    def cve_gone(d):
        _drop_check(d, "cve-audit")

    def cve_from_production(d):
        _check(d, "cve-audit")["blocking_from"] = "production"
        d["spike"]["policy"]["cve-audit"] = "advisory"
        d["mvp"]["policy"]["cve-audit"] = "advisory"

    def cve_from_mvp(d):
        _check(d, "cve-audit")["blocking_from"] = "mvp"
        d["spike"]["policy"]["cve-audit"] = "advisory"

    def cve_never(d):
        _check(d, "cve-audit")["blocking_from"] = None
        for tier in ("spike", "mvp", "production"):
            d[tier]["policy"]["cve-audit"] = "unmodelled"

    cases = (
        ("the secret scan removed from the catalogue and every definition", secret_gone,
         ["catalogue.json: floor-missing at $.checks: catalogue.json has no check 'secret-scan' (expected a check 'secret-scan' blocking from 'spike')"]),
        ("the secret scan taken out of the floor, blocking only from production, advisory at spike and mvp", secret_not_floor_from_production,
         [f"catalogue.json: floor-missing at $.checks[0].blocking_from: 'secret-scan' blocking_from is 'production', not 'spike' (expected 'spike' \u2014 secret-scan is not relaxed at any tier)",
          f"catalogue.json: floor-missing at $.checks[0].floor: {FLOOR}"]),
        ("the secret scan taken out of the floor (still blocking everywhere)", secret_not_floor,
         [f"catalogue.json: floor-missing at $.checks[0].floor: {FLOOR}"]),
        ("the secret scan blocking from mvp only (definitions untouched)", secret_from_mvp,
         ["catalogue.json: floor-missing at $.checks[0].blocking_from: 'secret-scan' blocking_from is 'mvp', not 'spike' (expected 'spike' \u2014 secret-scan is not relaxed at any tier)"]),
        ("the secret scan that never blocks", secret_from_null,
         ["catalogue.json: floor-missing at $.checks[0].blocking_from: 'secret-scan' blocking_from is None, not 'spike' (expected 'spike' \u2014 secret-scan is not relaxed at any tier)"]),
        ("the CVE audit removed from the catalogue and every definition", cve_gone,
         ["catalogue.json: mode-below-rule at $.checks: catalogue.json has no check 'cve-audit' (expected a check 'cve-audit' blocking from 'spike')"]),
        ("the CVE audit blocking only from production, advisory at spike and mvp", cve_from_production,
         ["catalogue.json: mode-below-rule at $.checks[1].blocking_from: 'cve-audit' blocking_from is 'production', not 'spike' (expected 'spike' \u2014 cve-audit is not relaxed at any tier)"]),
        ("the CVE audit blocking from mvp, advisory at spike", cve_from_mvp,
         ["catalogue.json: mode-below-rule at $.checks[1].blocking_from: 'cve-audit' blocking_from is 'mvp', not 'spike' (expected 'spike' \u2014 cve-audit is not relaxed at any tier)"]),
        ("the CVE audit that never blocks, unmodelled everywhere", cve_never,
         ["catalogue.json: mode-below-rule at $.checks[1].blocking_from: 'cve-audit' blocking_from is None, not 'spike' (expected 'spike' \u2014 cve-audit is not relaxed at any tier)"]),
    )
    for what, edit, want in cases:
        docs = real_documents()
        edit(docs)
        code, lines, text = _run_docs(docs, "validate")
        check(f"{what}: validate exits 1", code, 1)
        check(f"{what}: exact rejection lines", lines, want)
        check_true(f"{what}: never reported as ok", "ok:" not in text, text)
        check(f"{what}: compile refuses too", _run_docs(docs, "compile", "mvp")[0], 1)

    docs = real_documents()
    weak = dict(_check(docs, "secret-scan"), floor=False, blocking_from="production")
    docs["catalogue"]["checks"].append(weak)
    code, lines, text = _run_docs(docs, "validate")
    n = len(docs["catalogue"]["checks"]) - 1
    check("a second, weaker 'secret-scan' entry is held to the invariant too (not only the first)",
          [l for l in lines if f"$.checks[{n}].floor" in l or f"$.checks[{n}].blocking_from" in l],
          [f"catalogue.json: floor-missing at $.checks[{n}].blocking_from: 'secret-scan' blocking_from is 'production', not 'spike' (expected 'spike' \u2014 secret-scan is not relaxed at any tier)",
           f"catalogue.json: floor-missing at $.checks[{n}].floor: {FLOOR}"])
    print("security invariants: nothing else is rejected, and the CVE audit is not made a universal requirement")
    docs = real_documents()
    check("the real catalogue: the floor is the secret scan, and only the secret scan",
          [c["id"] for c in docs["catalogue"]["checks"] if c["floor"]], ["secret-scan"])
    check("the real catalogue: the CVE audit is a workflow check blocking from spike, not a floor check",
          (_check(docs, "cve-audit")["floor"], _check(docs, "cve-audit")["blocking_from"]), (False, "spike"))
    check("the real catalogue validates", run_cli("validate")[0], 0)
    docs = real_documents()
    _check(docs, "linear-history")["floor"] = True
    check("raising another check into the floor is allowed (the invariant is a minimum)", _run_docs(docs, "validate")[0], 0)
    docs = real_documents()
    _check(docs, "cve-audit")["floor"] = True
    check("the invariant does not forbid or require the CVE audit in the floor (its wording is pinned elsewhere)", _run_docs(docs, "validate")[0], 0)
    docs = real_documents()
    _check(docs, "lint")["blocking_from"] = "production"
    docs["mvp"]["policy"]["lint"] = "advisory"
    check("another check may still move to a later blocking tier (no universal requirement beyond secret scan and CVE audit)",
          _run_docs(docs, "validate")[0], 0)
    docs = real_documents()
    _check(docs, "sast")["blocking_from"] = None
    for tier in ("spike", "mvp", "production"):
        docs[tier]["policy"]["sast"] = "advisory"
    check("another security check may be advisory everywhere", _run_docs(docs, "validate")[0], 0)

    print("security invariants: a definition edit is still caught by the definitions' own rules")
    for tier, cid, mode, rule in (("mvp", "secret-scan", "advisory", "floor-missing"), ("spike", "secret-scan", "unmodelled", "floor-missing"),
                                  ("production", "secret-scan", "advisory", "floor-missing"), ("spike", "cve-audit", "advisory", "mode-below-rule"),
                                  ("mvp", "cve-audit", "advisory", "mode-below-rule"), ("production", "cve-audit", "unmodelled", "mode-below-rule")):
        docs = real_documents()
        docs[tier]["policy"][cid] = mode
        code, lines, _ = _run_docs(docs, "validate")
        check_true(f"{tier}: {cid} {mode} is rejected by {rule}", code == 1 and any(f": {rule} at $.policy.{cid}:" in l for l in lines), lines)
    for tier in ("spike", "mvp", "production"):
        for cid, rule in (("secret-scan", "floor-missing"), ("cve-audit", "policy-missing")):
            docs = real_documents()
            docs[tier]["policy"].pop(cid)
            code, lines, _ = _run_docs(docs, "validate")
            check_true(f"{tier}: {cid} without a policy is rejected", code == 1 and lines, lines)
            docs = real_documents()
            docs[tier]["policy"].pop(cid)
            docs[tier]["verifications"] = [v for v in docs[tier]["verifications"] if v["id"] != cid]
            code, lines, _ = _run_docs(docs, "validate")
            check_true(f"{tier}: {cid} removed from the definition is rejected", code == 1 and lines, lines)


# ══ the full profile's `tests` check (eval remediation 4): kept only because the catalogue requires it ══
def full_profile_tests_check_tests():
    print("full profile: `tests` is unmodelled, required by the catalogue, and changes no full-profile behaviour")
    for tier in ("spike", "mvp", "production"):
        check(f"{tier}: the full definition leaves `tests` unmodelled", real_documents()[tier]["policy"].get("tests"), "unmodelled")
        docs = real_documents()
        docs[tier]["policy"].pop("tests")
        code, lines, _ = _run_docs(docs, "validate")
        check_true(f"{tier}: dropping the `tests` policy is rejected (policy-missing: a catalogue check)",
                   code == 1 and any(": policy-missing at " in l and "'tests'" in l for l in lines), lines)
        docs = real_documents()
        docs[tier]["policy"].pop("tests")
        docs[tier]["verifications"] = [v for v in docs[tier]["verifications"] if v["id"] != "tests"]
        code, lines, _ = _run_docs(docs, "validate")
        check_true(f"{tier}: removing `tests` from the definition entirely is still rejected", code == 1 and lines, lines)
        gate = next(g for g in plan_of(tier)["gates"] if g["id"] == "tests")
        check(f"{tier}: the compiled `tests` gate blocks nothing and is never advisory",
              (gate["enforcement"], gate["effect"]["blocks"], gate["effect"]["fix_loop"], gate["effect"]["pass_only"]),
              ("unmodelled", [], False, False))
    check("native/production: the native gate makes `tests` blocking (unchanged)",
          real_documents()["native/production"]["policy"].get("tests"), "blocking")


# ══ capability derivation (AC-2.3: the one mapping from an agent file to capabilities) ═════════════════
def capability_tests():
    print("capability derivation: agent_capabilities() and the tool map")
    caps = W.agent_capabilities
    check("TOOL_CAPS maps each tool to exactly one capability",
          {t: W.TOOL_CAPS[t] for t in sorted(W.TOOL_CAPS)},
          {"Bash": "execute", "Edit": "write", "Glob": "search", "Grep": "search", "MultiEdit": "write", "NotebookEdit": "write",
           "Read": "read", "WebFetch": "web", "WebSearch": "web", "Write": "write"})
    check("ALL_CAPS is the five capabilities", W.ALL_CAPS, ("read", "search", "write", "execute", "web"))
    check("no `tools` key inherits every capability", caps({}), frozenset(W.ALL_CAPS))
    check("an empty `tools` list also inherits every capability", caps({"tools": []}), frozenset(W.ALL_CAPS))
    check("an explicit list grants only what it names", caps({"tools": ["Read", "Grep"]}), frozenset({"read", "search"}))
    check("Grep and Glob both grant search; one of them is enough", (caps({"tools": ["Glob"]}), caps({"tools": ["Grep"]})),
          (frozenset({"search"}), frozenset({"search"})))
    check("a tool the map does not know grants nothing", caps({"tools": ["Read", "TodoWrite", "Task"]}), frozenset({"read"}))
    check("every write tool grants write", [caps({"tools": [t]}) for t in ("Write", "Edit", "MultiEdit", "NotebookEdit")],
          [frozenset({"write"})] * 4)
    check("disallowedTools removes a capability from the inherited set",
          caps({"disallowedTools": ["Write", "Edit", "MultiEdit", "NotebookEdit"]}), frozenset({"read", "search", "execute", "web"}))
    check("disallowedTools removes a capability from an explicit list",
          caps({"tools": ["Read", "Write", "Bash"], "disallowedTools": ["Write"]}), frozenset({"read", "execute"}))
    check("removing one of two tools of a capability keeps the capability",
          caps({"tools": ["Grep", "Glob"], "disallowedTools": ["Grep"]}), frozenset({"search"}))
    check("a null disallowedTools removes nothing", caps({"tools": ["Read"], "disallowedTools": None}), frozenset({"read"}))
    check("a disallowed tool that was never granted changes nothing",
          caps({"tools": ["Read"], "disallowedTools": ["Bash"]}), frozenset({"read"}))
    print("capability derivation: the real agents, derived from their own files")
    src = W.load_sources(PLUGIN)
    for path in sorted(glob.glob(os.path.join(PLUGIN, "agents", "*.md"))):
        name = os.path.splitext(os.path.basename(path))[0]
        fm = W._frontmatter(path)
        check(f"{name}: sources derive the capabilities its frontmatter grants", src.agents[name], caps(fm))
    check("scout is read-only (read, search)", src.agents["scout"], frozenset({"read", "search"}))
    check("owasp-reviewer cannot write", "write" in src.agents["owasp-reviewer"], False)
    check("every agent file is a role", sorted(src.agents), sorted(os.path.splitext(os.path.basename(p))[0]
                                                                    for p in glob.glob(os.path.join(PLUGIN, "agents", "*.md"))))
    print("harness tokens: names of fewer than three characters are not tokens (a 2-letter tool name would flag ordinary words)")
    with tempfile.TemporaryDirectory() as tmp:
        plug = make_plugin(os.path.join(tmp, "plugin"))
        mt = os.path.join(plug, "config", "model-tiers.yml")
        text = open(mt, encoding="utf-8").read()
        check_true("the model-tiers file has a tools: mapping to extend", "\ntools:\n" in text, text[:200])
        open(mt, "w", encoding="utf-8").write(text.replace("\ntools:\n", "\ntools:\n  ai:\n    go:\n      cheap: ab\n      mid: abcdef\n", 1))
        toks = W.load_sources(plug).harness_tokens
        check_true("a 2-character tool, provider and model name are not tokens", not {"ai", "go", "ab"} & set(toks), toks)
        check_true("a 6-character model name is a token", "abcdef" in toks, toks)
        check_true("the real tokens are still there", {"claude", "codex", "AskUserQuestion"} <= set(toks), toks)

    print("capability derivation: a synthetic agent whose disallowedTools removes a capability")
    with tempfile.TemporaryDirectory() as tmp:
        plug = make_plugin(os.path.join(tmp, "plugin"))
        agent = os.path.join(plug, "agents", "backend-dev.md")
        text = open(agent, encoding="utf-8").read()
        check_true("the real backend-dev inherits every tool (no `tools` key)", "\ntools:" not in text.split("\n---", 1)[0], text[:200])
        before = run_cli("validate", "--plugin", plug)
        check("unchanged copy: validates", before[0], 0)
        stripped = text.replace("\n---\n", "\ndisallowedTools: [Write, Edit, MultiEdit, NotebookEdit]\n---\n", 1)
        check_true("the synthetic edit applied", stripped != text)
        open(agent, "w", encoding="utf-8").write(stripped)
        code, out, err = run_cli("validate", "--plugin", plug)
        check("the stage that writes code is rejected: exit 1", code, 1)
        lines = [l for l in out.splitlines() if l.strip()]
        check_true("role-cannot-write names the role and what it still can do",
                   any("role-cannot-write at $.stages[" in l and "role 'backend-dev' cannot write (capabilities: execute, read, search, web)" in l
                       for l in lines), lines)
        check_true("every stage that gives backend-dev a write capability is also rejected (capability-beyond-agent)",
                   any("capability-beyond-agent" in l and "gives role 'backend-dev' capability 'write' that agents/backend-dev.md does not grant" in l
                       for l in lines), lines)
        check_true("nothing else is rejected", all(("role-cannot-write" in l or "capability-beyond-agent" in l) for l in lines
                                                   if re.match(r"^[a-z]+\.json: ", l)), lines)
        # the compiled plan reads the same derivation: the role's capabilities lose `write`
        code, out, err = compile_cli(plug, "mvp")
        check_true("compile refuses the same input (exit 1) and says so", code == 1 and "refusing to compile" in out and "role-cannot-write" in out, out)
        # an agent that disallows a tool no stage needs is still accepted
        open(agent, "w", encoding="utf-8").write(text.replace("\n---\n", "\ndisallowedTools: [WebFetch, WebSearch]\n---\n", 1))
        check("an agent that loses only `web` still validates", run_cli("validate", "--plugin", plug)[0], 0)


# ══ compile (AC-6.1 .. AC-6.6) ═══════════════════════════════════════════════════════════════
PLAN_SCHEMA = os.path.join(DEFS, "plan-0.1.schema.json")
COMPILED = os.path.join(DEFS, "compiled")
TIERS = ("spike", "mvp", "production")


def read_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


def make_plugin(dest, with_prose=False, empty_agent_bodies=False):
    """A temp copy of the plugin holding only the DATA sources (and, on request, the prose)."""
    os.makedirs(os.path.join(dest, "scripts"))
    shutil.copytree(os.path.join(PLUGIN, "config"), os.path.join(dest, "config"),
                    ignore=shutil.ignore_patterns("compiled"))
    for name in ("forge-state.py", "run-report.py"):
        shutil.copy(os.path.join(PLUGIN, "scripts", name), os.path.join(dest, "scripts", name))
    shutil.copytree(os.path.join(PLUGIN, "agents"), os.path.join(dest, "agents"))
    if with_prose:
        for sub in ("commands", "skills"):
            shutil.copytree(os.path.join(PLUGIN, sub), os.path.join(dest, sub))
    if empty_agent_bodies:
        for path in glob.glob(os.path.join(dest, "agents", "*.md")):
            text = open(path, encoding="utf-8").read()
            end = text.index("\n---", 4) + len("\n---\n")
            open(path, "w", encoding="utf-8").write(text[:end])
    return dest


def compile_cli(plugin, *args):
    return run_cli("compile", "--plugin", plugin, *args)


def compile_all(plugin, out):
    code, o, e = compile_cli(plugin, "--all", "--out", out)
    return code, o + e


def tree(path):
    found = []
    for root, _, files in os.walk(path):
        found += [os.path.relpath(os.path.join(root, f), path) for f in files]
    return sorted(found)


def canon(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha(obj):
    return hashlib.sha256(canon(obj)).hexdigest()


def plan_of(tier, base=COMPILED):
    return json.load(open(os.path.join(base, f"{tier}.plan.json"), encoding="utf-8"))


def fresh_source_hash(entry, plugin=PLUGIN):
    """Re-derive a sources[] hash from its path, independently of workflow.py's own code."""
    path = os.path.join(plugin, entry["path"])
    if entry["path"].endswith(".json"):
        return sha(json.load(open(path, encoding="utf-8")))
    if entry["path"].endswith(".yml"):
        return sha(yaml.safe_load(open(path, encoding="utf-8")))
    if entry["path"].endswith("forge-state.py"):
        sp = importlib.util.spec_from_file_location("fs_probe", path)
        mod = importlib.util.module_from_spec(sp)
        sp.loader.exec_module(mod)
        return sha([list(r) for r in mod.GATE_CONDITIONS])
    text = open(path, encoding="utf-8").read()
    fm = yaml.safe_load(text[4:text.index("\n---", 4)]) or {}
    return sha({"tools": fm.get("tools"), "disallowedTools": fm.get("disallowedTools")})


def toposorted(order, after):
    seen = set()
    for step in order:
        if not set(after[step]) <= seen:
            return False
        seen.add(step)
    return True


def compile_tests():
    S = W.S
    plan_schema = json.load(open(PLAN_SCHEMA, encoding="utf-8"))
    def_schema = json.load(open(os.path.join(DEFS, W.SCHEMA_FILE), encoding="utf-8"))
    defs = {t: json.load(open(os.path.join(DEFS, f"{t}.json"), encoding="utf-8")) for t in TIERS}
    plans = {t: plan_of(t) for t in TIERS}

    print("compile: the committed plans (AC-6.1)")
    check("the plan schema has its own version", plan_schema["properties"]["plan"]["const"], "workflow-plan/0.1")
    check_true("the plan schema id differs from the definition schema id", plan_schema["$id"] != def_schema["$id"])
    check("the schema keywords are all supported by the validator", sorted(S.unknown_keywords(plan_schema)), [])
    check_true("the plan schema has no external $ref",
               not [r for r in re.findall(r'"\$ref":\s*"([^"]*)"', json.dumps(plan_schema)) if not r.startswith("#")])
    check("validation.complete is const true", plan_schema["properties"]["validation"]["properties"]["complete"],
          {"const": True})
    for t in TIERS:
        plan = plans[t]
        check(f"{t}: validates against plan-0.1.schema.json", S.validate(plan, plan_schema), [])
        check(f"{t}: plan version", plan["plan"], "workflow-plan/0.1")
        check(f"{t}: complete validation recorded", plan["validation"]["complete"], True)
        bad = copy.deepcopy(plan)
        bad["plan"] = "workflow/0.1"
        check_true(f"{t}: a plan claiming the definition version is rejected", S.validate(bad, plan_schema))
        bad = copy.deepcopy(plan)
        bad["validation"]["complete"] = False
        check_true(f"{t}: a plan from an incomplete check is rejected", S.validate(bad, plan_schema))
        bad = copy.deepcopy(plan)
        bad["surprise"] = 1
        check_true(f"{t}: the plan schema is closed", S.validate(bad, plan_schema))

    print("compile: determinism, hash, committed equals regenerated (AC-6.3)")
    with tempfile.TemporaryDirectory() as tmp:
        a, b = os.path.join(tmp, "a"), os.path.join(tmp, "b")
        code, text = compile_all(PLUGIN, a)
        check(f"compile --all exits 0 {text}", code, 0)
        check("one plan per tier", tree(a), [f"{t}.plan.json" for t in sorted(TIERS)])
        compile_all(PLUGIN, b)
        for t in TIERS:
            check(f"{t}: byte-identical recompilation", read_bytes(os.path.join(a, f"{t}.plan.json")),
                  read_bytes(os.path.join(b, f"{t}.plan.json")))
            check(f"{t}: the committed plan equals the compile", read_bytes(os.path.join(COMPILED, f"{t}.plan.json")),
                  read_bytes(os.path.join(a, f"{t}.plan.json")))
        code, out, err = compile_cli(PLUGIN, "mvp")
        check("compile <tier> prints the plan on stdout (exit 0)", (code, out.encode()),
              (0, read_bytes(os.path.join(COMPILED, "mvp.plan.json"))))
    for t in TIERS:
        plan = copy.deepcopy(plans[t])
        want = plan.pop("plan_sha256")
        check(f"{t}: plan_sha256 recomputes from the canonical form", sha(plan), want)
        check(f"{t}: the written form is pretty, sorted, LF, one trailing newline",
              read_bytes(os.path.join(COMPILED, f"{t}.plan.json")),
              (json.dumps(plans[t], indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode())
    check("the helper hash is workflow.py's own", W.plan_hash({k: v for k, v in plans["mvp"].items()
                                                              if k != "plan_sha256"}), plans["mvp"]["plan_sha256"])

    print("compile: source references are identified by path + hash of parsed content (AC-6.2)")
    for t in TIERS:
        plan = plans[t]
        ids = [s["id"] for s in plan["sources"]]
        check(f"{t}: sources sorted by id, unique", ids, sorted(set(ids)))
        for src in plan["sources"]:
            check(f"{t}: source {src['id']} hash equals a fresh canonical hash", src["sha256"], fresh_source_hash(src))
        check(f"{t}: definition hash", plan["definition"]["sha256"], sha(defs[t]))
        check(f"{t}: definition path", plan["definition"]["path"], f"config/workflows/{t}.json")
        check_true(f"{t}: catalogue and gate conditions are sources", {"catalogue", "gate-conditions"} <= set(ids))
    check_true("an agent source hashes frontmatter only",
               {"agent:owasp-reviewer"} <= {s["id"] for s in plans["mvp"]["sources"]}
               and all(s["part"] == "frontmatter.tools,disallowedTools" for s in plans["mvp"]["sources"]
                       if s["id"].startswith("agent:")))
    check_true("spike runs no agent: no agent source", not [s for s in plans["spike"]["sources"] if s["id"].startswith("agent:")])

    print("compile: the validated DAG (AC-6.2)")
    for t in TIERS:
        plan, d = plans[t], defs[t]
        steps = {s["id"]: s for s in plan["steps"]}
        want_after = {s["id"]: list(s["needs"]) for s in d["stages"]}
        want_after.update({g["id"]: [g["after"]] for g in d["human_gates"]})
        check(f"{t}: steps[].after equals the definition graph", {k: v["after"] for k, v in steps.items()}, want_after)
        check(f"{t}: dag.order lists every step once", sorted(plan["dag"]["order"]), sorted(want_after))
        check(f"{t}: steps are in dag.order", [s["id"] for s in plan["steps"]], plan["dag"]["order"])
        check_true(f"{t}: dag.order is a topological order", toposorted(plan["dag"]["order"], want_after))
        for group in plan["dag"]["parallel_groups"]:
            check_true(f"{t}: {group} has more than one step and no path inside", len(group) > 1)
    check("mvp: security review runs in parallel with QE (K4)", plans["mvp"]["dag"]["parallel_groups"],
          [["security-review", "verify"]])
    check("production parallel groups", plans["production"]["dag"]["parallel_groups"],
          [["adr", "design"], ["security-review", "verify"]])
    check("spike has nothing in parallel", plans["spike"]["dag"]["parallel_groups"], [])
    for t in ("mvp", "production"):
        steps = {s["id"]: s for s in plans[t]["steps"]}
        check(f"{t}: security-review and verify both need only implement (K4)",
              (steps["security-review"]["after"], steps["verify"]["after"]), (["implement"], ["implement"]))
    steps = {s["id"]: s for s in plans["production"]["steps"]}
    check("production: the eval needs both (K4)", steps["evaluate"]["after"], ["verify", "security-review"])

    print("compile: roles, capabilities, dispatch, preconditions (AC-6.2, K6)")
    for t in TIERS:
        for step in plans[t]["steps"]:
            if step["type"] != "stage":
                continue
            needs = set(step["requires_capabilities"])
            if step["writes"]:
                check_true(f"{t}/{step['id']}: writing requires write", "write" in needs)
            if step["reads"]:
                check_true(f"{t}/{step['id']}: reading requires read", "read" in needs)
            for role in step["roles"]:
                check_true(f"{t}/{step['id']}/{role['role']}: requires within granted",
                           needs <= set(role["capabilities"]), (needs, role))
                if role["role"] != "main-loop":
                    check_true(f"{t}/{role['role']}: carries a resolved model tier", role.get("model_tier"))
    steps = {s["id"]: s for s in plans["production"]["steps"]}
    check("scout is granted read and search only", steps["scout"]["roles"],
          [{"role": "scout", "model_tier": "cheap", "capabilities": ["read", "search"]}])
    check("designer keeps write (Edit denied, Write kept)",
          "write" in steps["design"]["roles"][0]["capabilities"], True)
    check("production dispatches the security review on every batch",
          steps["security-review"]["dispatch"], {"rule": "every-batch", "always_at_tier": True, "source": "security-triggers"})
    mvp_steps = {s["id"]: s for s in plans["mvp"]["steps"]}
    check("mvp dispatches it on a trigger match",
          mvp_steps["security-review"]["dispatch"], {"rule": "on-match", "always_at_tier": False, "source": "security-triggers"})
    check("K6: the official eval requires every task checked and more than zero tasks",
          [(p["condition"], p["for"]) for p in steps["evaluate"]["preconditions"]],
          [("every task checked", "official"), ("tasks.md has >0 tasks", "official")])
    check_true("K6: preconditions are resolved against GATE_CONDITIONS",
               all(p["applies_at"] == "every tier" for p in steps["evaluate"]["preconditions"]))
    check("human gates are recorded by the main loop and ask the user",
          [(s["approver"], s["recorded_by"]) for s in plans["production"]["steps"] if s["type"] == "human-gate"],
          [("user", "main-loop")] * 2)
    check("mvp excludes the frontier model tier", plans["mvp"]["excluded_model_tiers"], ["frontier"])

    print("compile: gates, enforcement and effect (AC-6.2, AC-3.4, K4, K7)")
    for t in TIERS:
        gates = {g["id"]: g for g in plans[t]["gates"]}
        check(f"{t}: every verification has a gate", sorted(gates), sorted(v["id"] for v in defs[t]["verifications"]))
        for gid, g in gates.items():
            check(f"{t}/{gid}: enforcement is the policy", g["enforcement"], defs[t]["policy"][gid])
            check_true(f"{t}/{gid}: effect is an object, not a sentence", isinstance(g["effect"], dict))
    mg = {g["id"]: g for g in plans["mvp"]["gates"]}
    check("K7 A: the mvp security verdict is ignored", mg["security"]["enforcement"], "ignored")
    check("K7 A: ...so it blocks nothing but still routes into the fix loop",
          (mg["security"]["effect"]["blocks"], mg["security"]["effect"]["fix_loop"]), ([], True))
    check("K7: the done gate does not read it",
          "verdicts.security == PASS" in plans["mvp"]["done_gate"]["not_read"], True)
    check("QE blocks the close and only a pass satisfies it",
          (mg["qe"]["effect"]["blocks"], mg["qe"]["effect"]["pass_only"]), (["close"], True))
    check("K4: QE and the security verdict name one revision",
          (mg["qe"]["evidence"], mg["security"]["evidence"]),
          ({"revision_from": "implement", "same_revision_as": ["security"], "invalidated_by": ["revision-change"]},
           {"revision_from": "implement", "same_revision_as": ["qe"], "invalidated_by": ["revision-change"]}))
    check("unmodelled build assumes nothing and is never advisory",
          (mg["build"]["enforcement"], mg["build"]["effect"]["assume"]), ("unmodelled", "nothing"))
    check("a blocking security check is not weakened by compile (cve-audit)", mg["cve-audit"]["enforcement"], "blocking")
    check("production: the security verdict blocks the close", plans["production"]["gates"][-2]["effect"]["blocks"], ["close"])
    check("production done gate reads the official eval",
          [c["condition"] for c in plans["production"]["done_gate"]["conditions"] if c["condition"].startswith("eval")],
          ["eval-report.md exists", "eval-report.md verdict PASS", "eval is not stale"])
    check("spike is not machine checked and says what it closes on",
          (plans["spike"]["done_gate"]["machine_checked"], plans["spike"]["done_gate"]["closes_on"]),
          (False, "brief.md ## Findings"))
    for t in TIERS:
        r = defs[t]["retry"]
        check(f"{t}: limits equal the definition", (plans[t]["limits"]["fix_round_cap"], plans[t]["limits"]["debug_attempt_limit"],
                                                    plans[t]["limits"]["shared_by"]),
              (r["fix_round_cap"], r["debug_attempt_limit"], r.get("shared_by", [])))
        check(f"{t}: the budget is resolved from rigor-budgets.yml", plans[t]["budget"]["key"], defs[t]["budget"])
    check("mvp budget values", plans["mvp"]["budget"]["values"],
          {"cost_per_feature_usd": "10.00", "cost_per_run_usd": "4.00", "wallclock_per_batch_minutes": 60})
    check("graduation", (plans["spike"]["graduation"], plans["production"]["graduation"]),
          ({"to": "mvp", "procedure": {"command": "promote"}}, None))

    print("compile: no harness, provider or model names (AC-1.6)")
    sources = W.load_sources(PLUGIN)
    for t in TIERS:
        found = sorted({tok for _, text in W._walk_strings(plans[t]) for tok in W.harness_tokens_in(text, sources)})
        check(f"{t}: no harness token in the plan", found, [])
    check("no harness token in the plan schema",
          sorted({tok for _, text in W._walk_strings(plan_schema) for tok in W.harness_tokens_in(text, sources)}), [])

    print("compile: hash is insensitive to comments and whitespace, sensitive to meaning (AC-6.3)")
    with tempfile.TemporaryDirectory() as tmp:
        base = make_plugin(os.path.join(tmp, "base"))
        code, text = compile_all(base, os.path.join(tmp, "base-out"))
        check(f"baseline compiles {text}", code, 0)
        want = {t: read_bytes(os.path.join(tmp, "base-out", f"{t}.plan.json")) for t in TIERS}

        def variant(name, edit):
            plugin = make_plugin(os.path.join(tmp, name))
            edit(plugin)
            code, text = compile_all(plugin, os.path.join(tmp, name + "-out"))
            return code, text, {t: read_bytes(os.path.join(tmp, name + "-out", f"{t}.plan.json")) for t in TIERS} \
                if code == 0 else None

        def budgets_comment(plugin):
            p = os.path.join(plugin, "config", "rigor-budgets.yml")
            text = open(p, encoding="utf-8").read()
            open(p, "w", encoding="utf-8").write("# an added comment\n" + text.replace("tiers:\n", "tiers:\n  # another\n", 1)
                                                  + "\n\n# trailing\n")

        def reindent_defs(plugin):
            for t in TIERS:
                p = os.path.join(plugin, "config", "workflows", f"{t}.json")
                doc = json.load(open(p, encoding="utf-8"))
                doc = {k: doc[k] for k in reversed(list(doc))}  # shuffled key order
                json.dump(doc, open(p, "w", encoding="utf-8"), indent=7)

        def triggers_comment(plugin):
            p = os.path.join(plugin, "config", "security-triggers.yml")
            open(p, "a", encoding="utf-8").write("\n# a comment only\n")

        def agent_body(plugin):
            p = os.path.join(plugin, "agents", "owasp-reviewer.md")
            open(p, "a", encoding="utf-8").write("\nA new paragraph of instructions.\n")

        for name, edit in (("budgets-comment", budgets_comment), ("reindent-and-shuffle", reindent_defs),
                           ("triggers-comment", triggers_comment), ("agent-body", agent_body)):
            code, text, got = variant(name, edit)
            check(f"{name}: compiles {text}", code, 0)
            check(f"{name}: plans byte-identical", got, want)

        def cap_one(plugin):
            p = os.path.join(plugin, "config", "workflows", "mvp.json")
            doc = json.load(open(p, encoding="utf-8"))
            doc["retry"]["fix_round_cap"] = 1
            json.dump(doc, open(p, "w", encoding="utf-8"), indent=2)

        def trigger_added(plugin):
            p = os.path.join(plugin, "config", "security-triggers.yml")
            text = open(p, encoding="utf-8").read().replace("patterns:\n", 'patterns:\n  - "**/payments/**"\n', 1)
            open(p, "w", encoding="utf-8").write(text)

        def agent_tools(plugin):
            p = os.path.join(plugin, "agents", "owasp-reviewer.md")
            text = open(p, encoding="utf-8").read()
            open(p, "w", encoding="utf-8").write(text.replace("tools:\n", "tools:\n  - WebSearch\n", 1))

        def budget_value(plugin):
            p = os.path.join(plugin, "config", "rigor-budgets.yml")
            text = open(p, encoding="utf-8").read().replace("cost_per_feature_usd: 10.00", "cost_per_feature_usd: 11.00")
            open(p, "w", encoding="utf-8").write(text)

        for name, edit, tier in (("cap-one", cap_one, "mvp"), ("trigger-added", trigger_added, "mvp"),
                                 ("agent-tools", agent_tools, "mvp"), ("budget-value", budget_value, "mvp")):
            code, text, got = variant(name, edit)
            check(f"{name}: compiles (exit {code}) {text[:200]}", code, 0)
            if got:
                changed = json.loads(got[tier])["plan_sha256"] != json.loads(want[tier])["plan_sha256"]
                check(f"{name}: plan_sha256 of {tier} changes", changed, True)
                if name in ("trigger-added", "agent-tools"):
                    check(f"{name}: a tier that does not use the source is unchanged", got["spike"], want["spike"])

    print("compile: refusal (AC-6.4)")
    invalid = load_fixtures("invalid")
    for name, fx in sorted(invalid.items()):
        with tempfile.TemporaryDirectory() as tmp:
            defs_dir, out = os.path.join(tmp, "defs"), os.path.join(tmp, "out")
            write_set(defs_dir, apply_fixture(fx))
            prof = fx["target"].split("/")[0] if "/" in fx["target"] else None
            code, o, e = run_cli("compile", "--all", "--definitions", defs_dir, "--out", out,
                                 *(("--profile", prof) if prof else ()))
            check(f"{name}: compile exits 1", code, 1)
            check(f"{name}: nothing written", os.path.exists(out), False)
            check(f"{name}: no plan on stdout", "workflow-plan/0.1" in o, False)
            check_true(f"{name}: the rejection is printed", f": {name} at " in o, o)
    with tempfile.TemporaryDirectory() as tmp:
        write_set(os.path.join(tmp, "defs"), apply_fixture(invalid["cycle"]))
        code, o, e = run_cli("compile", "mvp", "--definitions", os.path.join(tmp, "defs"))
        check("an invalid set prints no plan to stdout either", (code, "workflow-plan/0.1" in o), (1, False))

    with tempfile.TemporaryDirectory() as tmp:
        for name, hide in (("no-agents", "agents"), ("no-routing", "config/model-routing.yml")):
            plugin = make_plugin(os.path.join(tmp, name))
            target = os.path.join(plugin, hide)
            shutil.rmtree(target) if os.path.isdir(target) else os.remove(target)
            vcode, _, _ = run_cli("validate", "--plugin", plugin)
            check(f"{name}: validate is incomplete (exit 3)", vcode, 3)
            out = os.path.join(tmp, name + "-out")
            code, o, e = compile_cli(plugin, "--all", "--out", out)
            check(f"{name}: compile refuses with exit 3", code, 3)
            check_true(f"{name}: the refusal says why", "refusing to compile: validation incomplete (not checked:" in o + e, o + e)
            check(f"{name}: nothing written", os.path.exists(out), False)
            code, o, e = compile_cli(plugin, "mvp")
            check(f"{name}: no plan on stdout", (code, "workflow-plan/0.1" in o), (3, False))
        code, o, e = compile_cli(os.path.join(tmp, "no-agents"), "--all")
        check("--all without --out is a usage error (exit 2)", code, 2)

    print("compile: no Markdown is read, nothing executes (AC-6.5, AC-6.6)")
    with tempfile.TemporaryDirectory() as tmp:
        plugin = make_plugin(os.path.join(tmp, "bare"), with_prose=False, empty_agent_bodies=True)
        check("no commands/ and no skills/ in the copy", [os.path.isdir(os.path.join(plugin, d)) for d in ("commands", "skills")],
              [False, False])
        code, text = compile_all(plugin, os.path.join(tmp, "bare-out"))
        check(f"compiles without commands/ and skills/ and with empty agent bodies {text}", code, 0)
        for t in TIERS:
            check(f"{t}: plan identical to the committed one", read_bytes(os.path.join(tmp, "bare-out", f"{t}.plan.json")),
                  read_bytes(os.path.join(COMPILED, f"{t}.plan.json")))
        out = os.path.join(tmp, "only-out")
        compile_all(PLUGIN, out)
        check("compile writes only the plans under --out", tree(out), [f"{t}.plan.json" for t in sorted(TIERS)])
    for t in TIERS:
        text = json.dumps(plans[t])
        check_true(f"{t}: no skills/ or commands/ path in the plan", "skills/" not in text and "commands/" not in text)
        paths = [s["path"] for s in plans[t]["sources"]]
        check_true(f"{t}: every Markdown source is an agent file read for frontmatter only",
                   all(p.startswith("agents/") for p in paths if p.endswith(".md")))
    tree_ast = ast.parse(open(SCRIPT, encoding="utf-8").read())
    imported = set()
    for node in ast.walk(tree_ast):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    check("workflow.py imports no subprocess, threading, socket or multiprocessing",
          sorted(imported & {"subprocess", "threading", "socket", "multiprocessing", "sched", "asyncio"}), [])
    write_calls = [n for n in ast.walk(tree_ast) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "open"
                   and len(n.args) > 1 and isinstance(n.args[1], ast.Constant) and "w" in str(n.args[1].value)]
    check("workflow.py opens a file for writing in exactly one place (the plan under --out)", len(write_calls), 1)
    with tempfile.TemporaryDirectory() as tmp:
        p = subprocess.run([sys.executable, SCRIPT, "compile", "mvp"], capture_output=True, text=True, cwd=tmp)
        check("compile to stdout leaves the working directory empty", (p.returncode, tree(tmp)), (0, []))


def main():
    plan_rule_tests()
    security_invariant_tests()
    full_profile_tests_check_tests()
    capability_tests()
    compile_tests()
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
