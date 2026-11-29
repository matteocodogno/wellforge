#!/usr/bin/env python3
"""Fixture matrix for mutation-report.py — reading a mutation-testing report honestly.

The fixture is a REAL Stryker 10.1.1 report from a freshly scaffolded hono-react backend
(the scaffold's one test checks only the HTTP status): 108 mutants, 11 killed, 25 survived,
71 without coverage, 1 runtime error. Those numbers are pinned below, so a change to how
scores are counted shows up here rather than as a quietly different number in CI.

What matters most: errors are excluded (not counted as detected), NoCoverage counts against
the score (it is the most undetected a mutant can be), a missing report is exit 2 and never
"no survivors", and the exit stays 0 without --min-score — the gate is advisory.

Run: python3 wellforge-plugin/scripts/tests/mutation-report.test.py
"""
import importlib.util
import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("mr", os.path.join(HERE, "..", "mutation-report.py"))
mr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mr)
FIX = os.path.join(HERE, "fixtures", "mutation", "hono-backend.json")

passed = failed = 0


def check(desc, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"  FAIL: {desc}\n        want {want!r}\n        got  {got!r}")


def run(argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = mr.main(argv)
    return rc, buf.getvalue()


def report(mutants_by_file):
    """A minimal report: {path: [status, …]} → mutation-testing-elements JSON."""
    files = {}
    for path, statuses in mutants_by_file.items():
        files[path] = {"language": "typescript", "source": "", "mutants": [
            {"id": str(i), "mutatorName": "M", "replacement": "x", "status": st,
             "location": {"start": {"line": i + 1, "column": 1}, "end": {"line": i + 1, "column": 2}}}
            for i, st in enumerate(statuses)]}
    return {"schemaVersion": "1.0", "thresholds": {"high": 80, "low": 60}, "files": files}


print("mutation-report matrix")

# ── the real report: numbers pinned ─────────────────────────────────────────────────
mutants = mr.collect([mr.load(FIX)], ["backend/"])
s = mr.summarize(mutants)
check("108 mutants", s["mutants"], 108)
check("11 detected (Killed + Timeout)", s["detected"], 11)
check("25 survived", s["survived"], 25)
check("71 without coverage", s["no_coverage"], 71)
check("1 excluded (RuntimeError)", s["excluded"], 1)
check("score counts NoCoverage against it", s["score"], round(100 * 11 / (11 + 25 + 71), 1))
check("covered score counts only Survived", s["covered_score"], round(100 * 11 / (11 + 25), 1))
check("paths carry the prefix", all(m["path"].startswith("backend/src/") for m in mutants), True)
check("health.ts score", s["files"]["backend/src/routes/health.ts"]["score"], round(100 * 11 / 37, 1))

surv = mr.survivors(mutants)
check("undetected = survived + no coverage", len(surv), 96)
check("Survived are listed before NoCoverage",
      [m["status"] for m in surv][:25], ["Survived"] * 25)

# ── PIT (JVM): a REAL mutations.xml from the spring-kotlin-react scaffold plus a small
#    pricing feature with three tests that miss the `>= 100_00` boundary ───────────────
PIT = os.path.join(HERE, "fixtures", "mutation", "kotlin-pit.xml")
pm = mr.collect([mr.load(PIT)], ["backend/"])
ps = mr.summarize(pm)
check("PIT: 87 mutants read", ps["mutants"], 87)
check("PIT: KILLED → detected", ps["detected"], 11)
check("PIT: Kotlin Intrinsics null checks are compiler-generated, not survivors", ps["compiler_generated"], 11)
check("PIT: …so only the real boundary survives", ps["survived"], 1)
check("PIT: NO_COVERAGE counts against the score", ps["no_coverage"], 64)
check("PIT: generated mutants are not in the score", ps["score"], round(100 * 11 / (11 + 1 + 64), 1))
survivor = [m for m in mr.survivors(pm) if m["status"] == "Survived"]
check("PIT: the survivor is the boundary in Pricing.kt:24",
      [(m["path"], m["line"], m["mutator"]) for m in survivor],
      [("backend/src/main/kotlin/com/example/myservice/pricing/Pricing.kt", 24, "ConditionalsBoundary")])
check("PIT: package + source file → the Kotlin source path",
      "backend/src/main/kotlin/com/example/myservice/common/model/Result.kt" in ps["files"], True)
rc, out = run([PIT, "--prefix", "backend"])
check("PIT: the headline names the uncounted compiler-generated mutants",
      "11 compiler-generated (Kotlin null checks) not counted" in out, True)
check("PIT: no column printed (PIT reports none)", "Pricing.kt:24:" in out, False)

# ── cargo-mutants (Rust): a REAL outcomes.json from the rust-axum prototype plus an untested
#    /orders route, main.rs excluded as run-mutation.sh excludes it ─────────────────────────
CM = os.path.join(HERE, "fixtures", "mutation", "rust-cargo-mutants.json")
cm = mr.collect([mr.load(CM)], ["service/"])
cs = mr.summarize(cm)
check("cargo-mutants: the Baseline scenario is not a mutant", cs["mutants"], 29)
check("cargo-mutants: CaughtMutant → detected", cs["detected"], 6)
check("cargo-mutants: MissedMutant → survived", cs["survived"], 3)
check("cargo-mutants: Unviable (does not compile) is excluded, not scored", cs["excluded"], 20)
check("cargo-mutants: no 'no coverage' notion", cs["no_coverage"], 0)
check("cargo-mutants: score over caught + missed", cs["score"], round(100 * 6 / 9, 1))
check("cargo-mutants: survivors name the function and the replacement",
      sorted((m["path"], m["line"], m["replacement"]) for m in mr.survivors(cm)),
      [("service/src/routes/orders.rs", 18, "router: OpenApiRouter::new()"),
       ("service/src/routes/orders.rs", 22, "find: Ok(None)"),
       ("service/src/telemetry.rs", 6, "init: ()")])
check("cargo-mutants: main.rs was excluded from the run", any("main.rs" in m["path"] for m in cm), False)

# ── --changed-lines: the threshold judges the change, not the file's history ──────────
with tempfile.TemporaryDirectory() as d:
    cl = os.path.join(d, "cl.json")
    json.dump({"src/routes/health.ts": [[43, 43]]}, open(cl, "w"))
    only = mr.collect([mr.load(FIX)], ["backend/"], [mr.load_lines(cl)])
    check("changed lines: only mutants on those lines are kept", {m["line"] for m in only}, {43})
    check("…from that file only", {m["path"] for m in only}, {"backend/src/routes/health.ts"})
    rc, out = run([FIX, "--prefix", "backend", "--changed-lines", cl])
    check("the headline says the score is on changed lines", out.startswith("mutation on changed lines"), True)
    # The whole file fails 60; the changed line passes or fails on its own merits.
    whole = mr.summarize(mr.collect([mr.load(FIX)], ["backend/"]))["score"]
    on_line = mr.summarize(only)["score"]
    check("whole-file and changed-line scores differ (the point of the filter)", whole != on_line, True)
    empty = os.path.join(d, "empty-cl.json")
    json.dump({}, open(empty, "w"))
    rc, out = run([FIX, "--changed-lines", empty, "--min-score", "60"])
    check("no changed lines in the report → nothing to judge → exit 0", rc, 0)
    check("…and says nothing was mutated", "nothing was mutated" in out, True)
    rc, _ = run([FIX, "--changed-lines", os.path.join(d, "missing.json")])
    check("a missing changed-lines file → exit 2", rc, 2)
    bad = os.path.join(d, "bad-cl.json")
    open(bad, "w").write("[1, 2]")
    rc, _ = run([FIX, "--changed-lines", bad])
    check("changed-lines that is not an object → exit 2", rc, 2)
    rc, _ = run([FIX, FIX, "--changed-lines", cl, "--changed-lines", cl, "--changed-lines", cl])
    check("changed-lines count mismatch → exit 2", rc, 2)
    pitcl = os.path.join(d, "pit-cl.json")
    json.dump({"src/main/kotlin/com/example/myservice/pricing/Pricing.kt": [[20, 30]]}, open(pitcl, "w"))
    pk = mr.collect([mr.load(os.path.join(HERE, "fixtures", "mutation", "kotlin-pit.xml"))], [""],
                    [mr.load_lines(pitcl)])
    check("changed lines filter PIT reports too", {m["path"] for m in pk},
          {"src/main/kotlin/com/example/myservice/pricing/Pricing.kt"})

# ── status accounting on a synthetic report ─────────────────────────────────────────
with tempfile.TemporaryDirectory() as d:
    def write(name, doc):
        p = os.path.join(d, name)
        json.dump(doc, open(p, "w"))
        return p

    mixed = write("mixed.json", report({"src/a.ts": ["Killed", "Timeout", "Survived", "NoCoverage",
                                                     "CompileError", "RuntimeError", "Ignored", "Pending"]}))
    s = mr.summarize(mr.collect([mr.load(mixed)], [""]))
    check("Timeout counts as detected", s["detected"], 2)
    check("errors, ignored and pending are excluded", s["excluded"], 4)
    check("score over detected + undetected only", s["score"], 50.0)

    allkilled = write("killed.json", report({"src/a.ts": ["Killed", "Killed"]}))
    s = mr.summarize(mr.collect([mr.load(allkilled)], [""]))
    check("all killed → 100", (s["score"], s["covered_score"]), (100.0, 100.0))

    onlyerr = write("err.json", report({"src/a.ts": ["CompileError"]}))
    s = mr.summarize(mr.collect([mr.load(onlyerr)], [""]))
    check("nothing countable → score n/a, not 0 or 100", s["score"], None)

    empty = write("empty.json", report({}))
    rc, out = run([empty])
    check("an empty report says nothing was mutated", "nothing was mutated" in out, True)

    # two packages in one run (backend + frontend), each with its own prefix
    fe = write("fe.json", report({"src/App.tsx": ["Survived"]}))
    rc, out = run([FIX, fe, "--prefix", "backend", "--prefix", "frontend", "--json"])
    doc = json.loads(out)
    check("two reports merge", doc["summary"]["mutants"], 109)
    check("…each with its own prefix", "frontend/src/App.tsx" in doc["summary"]["files"], True)
    rc, _ = run([FIX, fe, "--prefix", "a", "--prefix", "b", "--prefix", "c"])
    check("prefix count mismatch → exit 2", rc, 2)

    # ── the advisory exit contract ──────────────────────────────────────────────────
    rc, out = run([FIX])
    check("advisory: a 10% score still exits 0", rc, 0)
    rc, _ = run([FIX, "--min-score", "50"])
    check("--min-score below → exit 1", rc, 1)
    rc, _ = run([allkilled, "--min-score", "90"])
    check("--min-score met → exit 0", rc, 0)
    rc, _ = run([onlyerr, "--min-score", "90"])
    check("--min-score with no countable mutant → exit 0 (nothing to judge)", rc, 0)

    # ── unreadable input is exit 2, never a clean report ────────────────────────────
    rc, _ = run([os.path.join(d, "missing.json")])
    check("missing report → exit 2", rc, 2)
    bad = os.path.join(d, "bad.json")
    open(bad, "w").write("{not json")
    rc, _ = run([bad])
    check("invalid JSON → exit 2", rc, 2)
    nofiles = write("nofiles.json", {"schemaVersion": "1.0"})
    rc, _ = run([nofiles])
    check("JSON without `files` → exit 2", rc, 2)
    notpit = os.path.join(d, "other.xml")
    open(notpit, "w").write("<report/>")
    rc, _ = run([notpit])
    check("an XML that is not PIT's → exit 2", rc, 2)
    brokenxml = os.path.join(d, "broken.xml")
    open(brokenxml, "w").write("<mutations><mutation")
    rc, _ = run([brokenxml])
    check("unparseable XML → exit 2", rc, 2)
    java = os.path.join(d, "java.xml")
    open(java, "w").write('<mutations><mutation status="SURVIVED"><sourceFile>Svc.java</sourceFile>'
                          '<mutatedClass>com.acme.Svc</mutatedClass><lineNumber>7</lineNumber>'
                          '<mutator>org.pitest.X.MathMutator</mutator><description>d</description>'
                          '</mutation></mutations>')
    jm = mr.collect([mr.load(java)], [""])
    check("PIT: a .java source maps to src/main/java", jm[0]["path"], "src/main/java/com/acme/Svc.java")
    check("PIT: the mutator class name is shortened", jm[0]["mutator"], "Math")

    # ── output formats ──────────────────────────────────────────────────────────────
    many = write("many.json", report({f"src/f{i:02}.ts": ["Survived"] * (i + 1) for i in range(14)}))
    rc, out = run([many, "--format", "github"])
    warns = [l for l in out.splitlines() if l.startswith("::warning ")]
    check("github: at most 10 annotations (GitHub's per-step cap)", len(warns), 10)
    check("…the worst files first", "src/f13.ts" in warns[0], True)
    check("…and the overflow is said, not dropped", "4 more file(s)" in out, True)
    check("github: never ::error (advisory)", "::error" in out, False)

    rc, out = run([FIX, "--prefix", "backend", "--format", "markdown", "--max-list", "5"])
    check("markdown: a row per file", out.count("| `backend/src/"), 10 + 5)
    check("markdown: the list is capped and says so", "(first 5)" in out, True)

    pipe = write("pipe.json", {"files": {"src/a.ts": {"mutants": [
        {"mutatorName": "M", "replacement": "a || b", "status": "Survived",
         "location": {"start": {"line": 1, "column": 1}}}]}}})
    rc, out = run([pipe, "--format", "markdown"])
    check("markdown: a `|` in a replacement does not break the table", "a \\|\\| b" in out, True)

    rc, out = run([FIX, "--max-list", "3"])
    check("text: capped list names how many more", "… 93 more" in out, True)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
