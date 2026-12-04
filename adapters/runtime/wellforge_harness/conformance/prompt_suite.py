"""The prompt conformance suite (AC-2.3, AC-4.3).

A prompt adapter is a generator (or, for Claude Code, the plugin itself), so its declaration is
checked against what that generator actually does:

* P0  the declaration is valid, `kind: prompt`, and its implementation path exists;
* P1  the generator runs (`<python> <path> --out <tmp>`) and exits 0 (a plugin is read, not run);
* P2  the generator printed the derived capability report, and it lists every `partial`,
      `emulated` and `unsupported` capability at the level the declaration states;
* P3  every `notices[]` entry is present: in the report text, or in the file at `path` under the
      output root;
* P4  the coverage-block rule: a README that declares `intentionally_absent.skills` forbids
      `skills: native`.

What no case can check is free prose in translated commands that over-claims; CONTRACT.md says so
rather than hiding it. A case that cannot run (a plugin has no report; no README to read) is
`not_exercised`, never a pass.

Stdlib only. `subprocess` is allowed in this module and nowhere else in the package; the generator
needs pyyaml, so the caller runs the suite under an interpreter that has it. The README parser
(pyyaml) is injected as `declared_absent`, so this module imports nothing outside the standard
library.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from typing import Callable

from .. import contract as _contract
from .report import CaseResult, SuiteReport, make_report

GENERATOR_TIMEOUT = 600  # seconds; a generator copies the whole plugin


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _result(case, capability, outcome, detail):
    return CaseResult(case, capability, outcome, detail)


def run_prompt_suite(declaration_path: str, root: str = _contract.ROOT, *,
                     declared_absent: Callable[[str], dict | None] | None = None,
                     python: str | None = None) -> SuiteReport:
    """Run P0-P4 against one prompt declaration. `root` is the repository (the implementation path
    is relative to it). `declared_absent(harness)` returns the README's `intentionally_absent`
    sets or None (P4 is not_exercised without it). The scratch directory the generator writes to
    is removed on every exit path, an exception included."""
    with tempfile.TemporaryDirectory(prefix="wf-prompt-suite-") as workdir:
        return _run_prompt_suite(declaration_path, root, declared_absent,
                                 python or sys.executable, workdir)


def _run_prompt_suite(declaration_path, root, declared_absent, python, workdir) -> SuiteReport:
    results: list[CaseResult] = []
    add = results.append

    # P0 ------------------------------------------------------------------------------------
    try:
        decl = _contract.load_declaration(declaration_path)
    except (OSError, ValueError, _contract.DeclarationError) as exc:
        add(_result("P0 declaration valid", None, "fail", str(exc)))
        return make_report(results)
    impl = decl.data["implementation"]
    # contract._inside resolves symlinks: an implementation path that escapes the repository is
    # never run or read (the generator would execute it)
    impl_path = _contract._inside(root, impl["path"])
    problems = []
    if decl.kind != "prompt":
        problems.append(f"kind is {decl.kind!r}, not 'prompt'")
    if impl_path is None:
        problems.append(f"implementation path {impl['path']!r} is outside the repository root")
    elif not os.path.exists(impl_path):
        problems.append(f"implementation path {impl['path']!r} does not exist")
    add(_result("P0 declaration valid, implementation exists", None,
                "fail" if problems else "pass", "; ".join(problems) or impl["path"]))
    if problems:
        return make_report(results)

    reportable = [c for c in _contract.capability_ids()
                  if decl.level_of(c) in _contract.REPORTED_LEVELS]

    # P1 ------------------------------------------------------------------------------------
    report_text = None
    out_root = None
    if impl["kind"] == "generator":
        out_root = os.path.join(workdir, "out")
        try:
            proc = subprocess.run([python, impl_path, "--out", out_root], capture_output=True,
                                  text=True, timeout=GENERATOR_TIMEOUT, cwd=root)
        except (OSError, subprocess.TimeoutExpired) as exc:
            add(_result("P1 generator runs", None, "fail", f"{type(exc).__name__}: {exc}"))
        else:
            if proc.returncode != 0:
                add(_result("P1 generator runs", None, "fail",
                            f"exit {proc.returncode}: {(proc.stderr or proc.stdout).strip()[-300:]}"))
            else:
                add(_result("P1 generator runs", None, "pass", f"{impl['path']} exited 0"))
                report_text = proc.stdout
    else:  # a plugin is the reference implementation: it is read, not run
        out_root = impl_path
        manifest = os.path.join(out_root, ".claude-plugin", "plugin.json")
        try:
            with open(manifest, encoding="utf-8") as fh:
                json.load(fh)
            add(_result("P1 plugin readable", None, "pass", f"{impl['path']}/.claude-plugin/plugin.json"))
        except (OSError, ValueError) as exc:
            add(_result("P1 plugin readable", None, "fail", f"{manifest}: {exc}"))

    # P2 ------------------------------------------------------------------------------------
    if report_text is None:
        why = ("the plugin generates nothing, so there is no generator report"
               if impl["kind"] != "generator" else "the generator did not run")
        add(_result("P2 report derived from the declaration", None, "not_exercised", why))
    else:
        add(_p2_header(decl, report_text))
        listed = _contract.parse_report(report_text)
        for cap in reportable:
            want = decl.level_of(cap)
            got = listed.get(cap)
            add(_result(f"P2:{cap} listed in the report", cap,
                        "pass" if got == want else "fail",
                        f"report says {got!r}, declaration says {want!r}" if got != want
                        else f"{want}"))
        for cap, got in listed.items():
            if cap not in reportable:
                add(_result(f"P2:{cap} report claims no more than declared", cap, "fail",
                            f"the report lists it as {got!r}; the declaration says "
                            f"{decl.level_of(cap) if cap in decl.capabilities else 'nothing'!r}"))

    # P3 ------------------------------------------------------------------------------------
    n = 0
    for cap in _contract.capability_ids():
        for i, notice in enumerate(decl.capabilities[cap].get("notices", [])):
            n += 1
            case = f"P3:{cap}[{i}] notice present"
            text = _norm(notice["text"])
            if notice["in"] == "report":
                if report_text is None:
                    add(_result(case, cap, "not_exercised", "there is no report to look in"))
                else:
                    ok = text in _norm(report_text)
                    add(_result(case, cap, "pass" if ok else "fail",
                                "in the report" if ok else f"{notice['text']!r} is not in the report"))
                continue
            if out_root is None or (impl["kind"] == "generator" and report_text is None):
                add(_result(case, cap, "not_exercised", "the generator did not run"))
                continue
            full = os.path.realpath(os.path.join(out_root, notice["path"]))
            base = os.path.realpath(out_root)
            if not (full == base or full.startswith(base + os.sep)):
                add(_result(case, cap, "fail", f"{notice['path']!r} is outside the output root"))
            elif not os.path.isfile(full):
                add(_result(case, cap, "fail", f"{notice['path']!r} was not generated"))
            else:
                with open(full, encoding="utf-8", errors="replace") as fh:
                    ok = text in _norm(fh.read())
                add(_result(case, cap, "pass" if ok else "fail",
                            f"in {notice['path']}" if ok
                            else f"{notice['text']!r} is not in {notice['path']}"))
    if n == 0:
        add(_result("P3 notices present", None, "not_exercised", "the declaration states no notices"))

    # P4 ------------------------------------------------------------------------------------
    if impl["kind"] != "generator":
        add(_result("P4 coverage block vs skills level", "skills", "not_exercised",
                    "a plugin has no adapter README coverage block"))
    elif declared_absent is None:
        add(_result("P4 coverage block vs skills level", "skills", "not_exercised",
                    "no coverage-block reader was supplied"))
    else:
        absent = declared_absent(decl.harness)
        if absent is None:
            add(_result("P4 coverage block vs skills level", "skills", "not_exercised",
                        f"the {decl.harness} README has no wellforge-adapter-coverage block"))
        else:
            skills_absent = sorted(absent.get("skills") or [])
            bad = bool(skills_absent) and decl.level_of("skills") == "native"
            add(_result("P4 coverage block vs skills level", "skills", "fail" if bad else "pass",
                        f"skills are intentionally absent ({', '.join(skills_absent)}) "
                        f"but `skills` is declared native" if bad
                        else f"intentionally_absent.skills = {skills_absent or 'none'}"))
    return make_report(results)


def _p2_header(decl, report_text):
    """The report must open with the header that names the contract version and declaration, and
    state the unknown count when the declaration has unknowns."""
    problems = []
    header = re.search(r"capabilities \(contract (\S+) · ([^)]+)\):", report_text)
    if not header:
        problems.append("no 'capabilities (contract <version> · <declaration>):' header")
    else:
        if header.group(1) != decl.data["contract_version"]:
            problems.append(f"header names contract {header.group(1)}, "
                            f"declaration is {decl.data['contract_version']}")
    unknown = [c for c in _contract.capability_ids() if decl.level_of(c) == "unknown"]
    if unknown and not re.search(rf"\+ {len(unknown)} unknown", report_text):
        problems.append(f"the report does not state '+ {len(unknown)} unknown'")
    return _result("P2 report header", None, "fail" if problems else "pass",
                   "; ".join(problems) or "header present")
