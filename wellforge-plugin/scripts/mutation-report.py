#!/usr/bin/env python3
"""Read a mutation-testing report and say which wrong lines the tests would NOT catch.

  mutation-report.py REPORT.json [REPORT.json …] [--prefix DIR/] [--format text|json|github|markdown]
                     [--min-score N] [--max-list N]

REPORT is the mutation-testing-elements JSON that Stryker writes (`reporters: ["json"]`);
the schema is tool-neutral, so a PIT report converted to it reads the same. --prefix is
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

ADVISORY by default: exit 0 whatever the score, because no threshold is calibrated yet.
--min-score makes it exit 1 below N (for a caller that has calibrated one). Exit 2 means
a report could not be read — a missing report is not a perfect score.

Pure stdlib.
"""
import argparse
import json
import sys

DETECTED = {"Killed", "Timeout"}
UNDETECTED = {"Survived", "NoCoverage"}
GITHUB_ANNOTATIONS = 10   # GitHub's own per-step cap on warning annotations


def load(path):
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    if not isinstance(doc, dict) or not isinstance(doc.get("files"), dict):
        raise ValueError(f"{path}: not a mutation-testing report (no `files` object)")
    return doc


def collect(docs, prefixes):
    """Flatten reports into mutant records with repo-relative paths."""
    out = []
    for doc, prefix in zip(docs, prefixes):
        for path, entry in sorted(doc["files"].items()):
            for m in entry.get("mutants") or []:
                loc = (m.get("location") or {}).get("start") or {}
                out.append({
                    "path": prefix + path.replace("\\", "/").lstrip("./"),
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
        f = files.setdefault(m["path"], {"detected": 0, "survived": 0, "no_coverage": 0, "other": 0})
        if m["status"] in DETECTED:
            f["detected"] += 1
        elif m["status"] == "Survived":
            f["survived"] += 1
        elif m["status"] == "NoCoverage":
            f["no_coverage"] += 1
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
    return (f"mutation: score {_pct(s['score'])} (covered {_pct(s['covered_score'])}) — "
            f"{s['detected']} detected, {s['survived']} survived, {s['no_coverage']} without "
            f"coverage, of {s['mutants']} mutants in {len(s['files'])} file(s)")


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
        out.append(f"  {m['path']}:{m['line']}:{m['col']}  [{m['status']}] {m['mutator']} → "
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
    args = ap.parse_args(argv)

    prefixes = args.prefix or [""]
    if len(prefixes) == 1:
        prefixes = prefixes * len(args.reports)
    if len(prefixes) != len(args.reports):
        print("mutation-report: give one --prefix per report, or one for all", file=sys.stderr)
        return 2
    prefixes = [p if not p or p.endswith("/") else p + "/" for p in prefixes]

    docs = []
    for r in args.reports:
        try:
            docs.append(load(r))
        except (OSError, ValueError, json.JSONDecodeError) as e:
            print(f"mutation-report: cannot read {r}: {e}", file=sys.stderr)
            return 2

    mutants = collect(docs, prefixes)
    s = summarize(mutants)
    surv = survivors(mutants)
    print(render(s, surv, args.format, args.max_list))
    if args.min_score is not None and s["score"] is not None and s["score"] < args.min_score:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
