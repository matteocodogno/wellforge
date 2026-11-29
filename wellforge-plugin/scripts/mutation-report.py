#!/usr/bin/env python3
"""Read a mutation-testing report and say which wrong lines the tests would NOT catch.

  mutation-report.py REPORT [REPORT …] [--prefix DIR/]… [--changed-lines FILE]…
                     [--format text|json|github|markdown] [--min-score N] [--max-list N]

REPORT is the mutation-testing-elements JSON that Stryker writes (`reporters: ["json"]`),
PIT's `mutations.xml` (JVM), or cargo-mutants' `mutants.out/outcomes.json` (Rust). PIT is read into the same records: its statuses
map onto Stryker's, and its class + source-file pair becomes `src/main/<kotlin|java>/<pkg>/<file>`.

Kotlin: the compiler inserts `kotlin.jvm.internal.Intrinsics` null checks on lines that also
hold real logic, and PIT mutates them ("removed call to …Intrinsics::checkNotNull…"). They
are not behavior anyone wrote, so they are counted as `CompilerGenerated` — excluded from the
score and shown as their own number, never silently dropped. (Measured on the
spring-kotlin-react scaffold: 11 of 87 mutants, one of them a false "survivor" in a `when`
on a nullable value. PIT's `avoidCallsTo` would instead skip the whole line, real mutants
with it.) --prefix is
prepended to the report's package-relative paths, so annotations land on repo paths
(`--prefix backend/`). One prefix per report, in order, or one for all.

Why this exists: coverage says a line RAN under a test; a mutant that survives says the
test would not have noticed that line being wrong. The surviving mutants are the
actionable output — each is a test someone has not written yet — so they are listed by
file and line, with the change that went unnoticed.

Scores, as Stryker defines them:
  score          = detected / (detected + undetected)   — the honest number
  covered score  = detected / (detected + survived)     — only over code some test ran
  detected = Killed + Timeout, undetected = Survived + NoCoverage. CompileError,
  RuntimeError, Ignored and Pending are excluded from both.

--changed-lines (one per report, in order, like --prefix) keeps only the mutants on lines
the change added or modified — the JSON `run-mutation.sh --diff-base` writes next to the
report, `{"src/a.ts": [[12, 18], [40, 40]]}`, paths relative to the package. A threshold is
a judgement on THIS change: a PR that edits one line of a file nobody ever tested must not
be failed for the rest of the file, and the preset's own scaffold code would otherwise fail
the first PR that touches it.

ADVISORY by default: exit 0 whatever the score, because no threshold is calibrated yet.
--min-score makes it exit 1 below N (for a caller that has calibrated one). Exit 2 means
a report could not be read — a missing report is not a perfect score.

Pure stdlib.
"""
import argparse
import json
import sys

DETECTED = {"Killed", "Timeout"}
# PIT status → the Stryker name the rest of this script counts with. Errors and runs that
# never finished are excluded, as Stryker excludes CompileError and RuntimeError.
PIT_STATUS = {"KILLED": "Killed", "TIMED_OUT": "Timeout", "SURVIVED": "Survived",
              "NO_COVERAGE": "NoCoverage", "MEMORY_ERROR": "RuntimeError",
              "RUN_ERROR": "RuntimeError", "NON_VIABLE": "CompileError",
              "NOT_STARTED": "Pending", "STARTED": "Pending"}
KOTLIN_INTRINSICS = "kotlin/jvm/internal/Intrinsics"
# cargo-mutants outcome → the Stryker name. "Unviable" is a mutant that does not compile —
# excluded, as Stryker excludes CompileError. The unmutated "Baseline" scenario is skipped.
CARGO_STATUS = {"CaughtMutant": "Killed", "MissedMutant": "Survived", "Timeout": "Timeout",
                "Unviable": "CompileError"}
UNDETECTED = {"Survived", "NoCoverage"}
GITHUB_ANNOTATIONS = 10   # GitHub's own per-step cap on warning annotations


def load_pit(path):
    """PIT's mutations.xml → the mutation-testing-elements shape (files → mutants)."""
    import xml.etree.ElementTree as ET
    root = ET.parse(path).getroot()
    if root.tag != "mutations":
        raise ValueError(f"{path}: not a PIT mutations.xml (root <{root.tag}>)")
    files = {}
    for m in root.findall("mutation"):
        src = m.findtext("sourceFile") or "?"
        cls = m.findtext("mutatedClass") or ""
        pkg = cls.rsplit(".", 1)[0].replace(".", "/") if "." in cls else ""
        lang = "kotlin" if src.endswith(".kt") else "java"
        rel = "/".join(p for p in ("src/main", lang, pkg, src) if p)
        desc = m.findtext("description") or ""
        status = PIT_STATUS.get(m.get("status", ""), "Pending")
        if KOTLIN_INTRINSICS in desc:
            status = "CompilerGenerated"
        mutator = (m.findtext("mutator") or "?").rsplit(".", 1)[-1].removesuffix("Mutator")
        line = int(m.findtext("lineNumber") or 0)
        files.setdefault(rel, {"language": lang, "mutants": []})["mutants"].append({
            "mutatorName": mutator, "replacement": desc, "status": status,
            "location": {"start": {"line": line, "column": 0}}})
    return {"schemaVersion": "pit", "files": files}


def from_cargo_mutants(doc):
    """cargo-mutants' outcomes.json → the mutation-testing-elements shape. It has no
    "no coverage" notion: an undetected mutant is Survived (MissedMutant)."""
    files = {}
    for o in doc.get("outcomes") or []:
        scen = o.get("scenario")
        if not isinstance(scen, dict) or "Mutant" not in scen:
            continue                                   # the "Baseline" run, not a mutant
        m = scen["Mutant"]
        line = ((m.get("span") or {}).get("start") or {}).get("line", 0)
        col = ((m.get("span") or {}).get("start") or {}).get("column", 0)
        fn = ((m.get("function") or {}).get("function_name")) or ""
        files.setdefault(m.get("file", "?"), {"language": "rust", "mutants": []})["mutants"].append({
            "mutatorName": m.get("genre", "?"),
            "replacement": (f"{fn}: " if fn else "") + (m.get("replacement") or ""),
            "status": CARGO_STATUS.get(o.get("summary", ""), "Pending"),
            "location": {"start": {"line": line, "column": col}}})
    return {"schemaVersion": "cargo-mutants", "files": files}


def load(path):
    if path.endswith(".xml"):
        return load_pit(path)
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    if isinstance(doc, dict) and "outcomes" in doc and "files" not in doc:
        return from_cargo_mutants(doc)
    if not isinstance(doc, dict) or not isinstance(doc.get("files"), dict):
        raise ValueError(f"{path}: not a mutation-testing report (no `files` object)")
    return doc


def load_lines(path):
    """{path: [[start, end], …]} → {path: [(start, end), …]}; raises on a malformed file."""
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: changed-lines must be an object of path → ranges")
    return {k.replace("\\", "/").lstrip("./"): [(int(a), int(b)) for a, b in v] for k, v in raw.items()}


def _on_changed_line(path, line, ranges):
    return any(a <= line <= b for a, b in ranges.get(path, ()))


def collect(docs, prefixes, lines=None):
    """Flatten reports into mutant records with repo-relative paths. `lines`, when given, is
    one changed-lines map (or None) per report: only mutants on those lines are kept."""
    out = []
    for i, (doc, prefix) in enumerate(zip(docs, prefixes)):
        keep = lines[i] if lines else None
        for path, entry in sorted(doc["files"].items()):
            rel = path.replace("\\", "/").lstrip("./")
            for m in entry.get("mutants") or []:
                loc = (m.get("location") or {}).get("start") or {}
                if keep is not None and not _on_changed_line(rel, loc.get("line", 0), keep):
                    continue
                out.append({
                    "path": prefix + rel,
                    "line": loc.get("line", 0),
                    "col": loc.get("column", 0),
                    "mutator": m.get("mutatorName", "?"),
                    "replacement": (m.get("replacement") or "").strip(),
                    "status": m.get("status", "?"),
                })
    return out


def _score(det, undet):
    return round(100.0 * det / (det + undet), 1) if det + undet else None


def summarize(mutants):
    files = {}
    for m in mutants:
        f = files.setdefault(m["path"], {"detected": 0, "survived": 0, "no_coverage": 0, "other": 0,
                                         "generated": 0})
        if m["status"] in DETECTED:
            f["detected"] += 1
        elif m["status"] == "Survived":
            f["survived"] += 1
        elif m["status"] == "NoCoverage":
            f["no_coverage"] += 1
        elif m["status"] == "CompilerGenerated":
            f["generated"] += 1
        else:
            f["other"] += 1
    for f in files.values():
        f["score"] = _score(f["detected"], f["survived"] + f["no_coverage"])
    det = sum(f["detected"] for f in files.values())
    surv = sum(f["survived"] for f in files.values())
    nocov = sum(f["no_coverage"] for f in files.values())
    return {
        "mutants": len(mutants),
        "detected": det, "survived": surv, "no_coverage": nocov,
        "excluded": sum(f["other"] for f in files.values()),
        "compiler_generated": sum(f["generated"] for f in files.values()),
        "score": _score(det, surv + nocov),
        "covered_score": _score(det, surv),
        "files": files,
    }


def survivors(mutants):
    """Undetected mutants, Survived first (a test ran and missed it — the sharper finding)."""
    rank = {"Survived": 0, "NoCoverage": 1}
    return sorted((m for m in mutants if m["status"] in UNDETECTED),
                  key=lambda m: (rank[m["status"]], m["path"], m["line"], m["col"]))


def _pct(v):
    return "n/a" if v is None else f"{v}%"


def _headline(s):
    if not s["mutants"]:
        return "mutation: no mutants — nothing was mutated"
    gen = (f"; {s['compiler_generated']} compiler-generated (Kotlin null checks) not counted"
           if s.get("compiler_generated") else "")
    scope = " on changed lines" if s.get("scope") == "changed lines" else ""
    return (f"mutation{scope}: score {_pct(s['score'])} (covered {_pct(s['covered_score'])}) — "
            f"{s['detected']} detected, {s['survived']} survived, {s['no_coverage']} without "
            f"coverage, of {s['mutants']} mutants in {len(s['files'])} file(s){gen}")


def _short(text, n=60):
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def render(s, surv, fmt, max_list):
    if fmt == "json":
        return json.dumps({"summary": s, "undetected": surv}, indent=2, ensure_ascii=False)
    if fmt == "github":
        # ONE annotation per file, not per mutant: GitHub shows at most 10 warning
        # annotations per step, and a per-mutant stream would show the first 10 and hide the
        # rest. The full list is in the markdown summary and the uploaded report.
        lines = []
        worst = sorted(((p, f) for p, f in s["files"].items() if f["survived"] + f["no_coverage"]),
                       key=lambda kv: (-(kv[1]["survived"] + kv[1]["no_coverage"]), kv[0]))
        for path, f in worst[:GITHUB_ANNOTATIONS]:
            first = next(m for m in surv if m["path"] == path)
            at = sorted({m["line"] for m in surv if m["path"] == path})
            where = ", ".join(map(str, at[:12])) + (" …" if len(at) > 12 else "")
            lines.append(f"::warning file={path},line={first['line']},title=mutation {_pct(f['score'])}::"
                         f"{f['survived']} mutant(s) survived and {f['no_coverage']} had no test — "
                         f"lines {where}. A test that fails on these changes is missing.")
        if len(worst) > GITHUB_ANNOTATIONS:
            lines.append(f"mutation: {len(worst) - GITHUB_ANNOTATIONS} more file(s) with undetected "
                         "mutants — see the job summary")
        lines.append(_headline(s))
        return "\n".join(lines)
    if fmt == "markdown":
        out = ["## Mutation testing (advisory)", "", _headline(s), ""]
        if s["files"]:
            out += ["| File | Score | Detected | Survived | No coverage |", "|---|---|---|---|---|"]
            for path, f in sorted(s["files"].items(), key=lambda kv: (kv[1]["score"] is None, kv[1]["score"] or 0)):
                out.append(f"| `{path}` | {_pct(f['score'])} | {f['detected']} | {f['survived']} | {f['no_coverage']} |")
        if surv:
            out += ["", f"### Undetected mutants{' (first ' + str(max_list) + ')' if len(surv) > max_list else ''}",
                    "", "Each line is a change to the code that no test noticed.", "",
                    "| Where | Status | Mutation |", "|---|---|---|"]
            for m in surv[:max_list]:
                # No backslash inside the f-string: that needs Python 3.12, and a runner's
                # system python3 may be older.
                rep = _short(m["replacement"]).replace("|", "\\|")
                out.append(f"| `{m['path']}:{m['line']}` | {m['status']} | {m['mutator']} → `{rep}` |")
        return "\n".join(out)
    out = [_headline(s)]
    for m in surv[:max_list]:
        where = f"{m['path']}:{m['line']}" + (f":{m['col']}" if m["col"] else "")  # PIT has no column
        out.append(f"  {where}  [{m['status']}] {m['mutator']} → "
                   f"{_short(m['replacement'])}")
    if len(surv) > max_list:
        out.append(f"  … {len(surv) - max_list} more (--max-list, or --format json)")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("reports", nargs="+")
    ap.add_argument("--prefix", action="append", default=[],
                    help="path prefix per report (repeat in order), or one for all")
    ap.add_argument("--format", choices=["text", "json", "github", "markdown"], default="text")
    ap.add_argument("--json", action="store_const", const="json", dest="format")
    ap.add_argument("--min-score", type=float, default=None,
                    help="exit 1 when the score is below this (no default: advisory)")
    ap.add_argument("--max-list", type=int, default=50, help="undetected mutants to list")
    ap.add_argument("--changed-lines", action="append", default=[],
                    help="changed-lines JSON per report (repeat in order), or one for all")
    args = ap.parse_args(argv)

    prefixes = args.prefix or [""]
    if len(prefixes) == 1:
        prefixes = prefixes * len(args.reports)
    if len(prefixes) != len(args.reports):
        print("mutation-report: give one --prefix per report, or one for all", file=sys.stderr)
        return 2
    prefixes = [p if not p or p.endswith("/") else p + "/" for p in prefixes]

    lines = None
    if args.changed_lines:
        cl = args.changed_lines * len(args.reports) if len(args.changed_lines) == 1 else args.changed_lines
        if len(cl) != len(args.reports):
            print("mutation-report: give one --changed-lines per report, or one for all", file=sys.stderr)
            return 2
        try:
            lines = [load_lines(p) for p in cl]
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as e:
            print(f"mutation-report: cannot read changed lines: {e}", file=sys.stderr)
            return 2

    docs = []
    for r in args.reports:
        try:
            docs.append(load(r))
        except (OSError, ValueError, json.JSONDecodeError, SyntaxError) as e:
            print(f"mutation-report: cannot read {r}: {e}", file=sys.stderr)
            return 2

    mutants = collect(docs, prefixes, lines)
    s = summarize(mutants)
    s["scope"] = "changed lines" if lines else "files"
    surv = survivors(mutants)
    print(render(s, surv, args.format, args.max_list))
    if args.min_score is not None and s["score"] is not None and s["score"] < args.min_score:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
