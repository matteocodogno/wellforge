"""The result of a conformance run.

Three outcomes, counted separately and never merged: a case that could not be exercised is
`not_exercised`, which is NOT a pass. `SuiteReport.ok` says "no case failed", which means the
adapter conforms where it was exercised: it does not say verified, and `format_report` never
prints a not-exercised case as passed (CONTRACT.md, "Representability, level, verification,
outcome").
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

# The per-case VERIFICATION OUTCOME: distinct from a declaration's `verification`
# (declared | verified) and from its `level`.
Outcome = Literal["pass", "fail", "not_exercised"]
OUTCOMES = ("pass", "fail", "not_exercised")
MAX_DETAIL = 500  # chars: a detail can quote adapter output (paths, tokens); the report stays short


@dataclass(frozen=True)
class CaseResult:
    case: str
    capability: str | None
    outcome: Outcome
    detail: str
    # The capabilities this case's behaviour speaks for (empty for the U/S/N/K declaration cases,
    # which only check the declaration against the operation's error path). Used for completeness.
    covers: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.outcome not in OUTCOMES:
            raise ValueError(f"outcome must be one of {OUTCOMES}, got {self.outcome!r}")
        if len(self.detail) > MAX_DETAIL:
            object.__setattr__(self, "detail", self.detail[:MAX_DETAIL - 1] + "…")


@dataclass(frozen=True)
class SuiteReport:
    results: tuple[CaseResult, ...]
    passed: int
    failed: int
    not_exercised: int  # never merged into `passed`
    ok: bool  # failed == 0: "conforms where exercised", never "verified"
    # Completeness is separate from `ok` and never a pass: True when every capability declared
    # native/emulated/partial that has an operation in this contract version has a PASSING
    # behaviour case and no failing one; False otherwise; None when the suite does not assess it
    # (the prompt suite).
    complete: bool | None = None
    lacking_coverage: tuple[str, ...] = ()  # the capabilities with no passing behaviour case

    def __post_init__(self) -> None:
        counts = {o: sum(1 for r in self.results if r.outcome == o) for o in OUTCOMES}
        if (self.passed, self.failed, self.not_exercised) != (
                counts["pass"], counts["fail"], counts["not_exercised"]):
            raise ValueError("the counts of a SuiteReport must equal its results")
        if self.ok != (self.failed == 0):
            raise ValueError("ok is exactly failed == 0")
        if self.complete is not None and self.complete != (not self.lacking_coverage):
            raise ValueError("complete is exactly: no capability lacks coverage")


def make_report(results, expected_coverage: tuple[str, ...] | None = None) -> SuiteReport:
    """`expected_coverage`: the capabilities that need a passing behaviour case, or None when the
    suite does not assess completeness."""
    results = tuple(results)
    n = {o: sum(1 for r in results if r.outcome == o) for o in OUTCOMES}
    complete, lacking = None, ()
    if expected_coverage is not None:
        failing = {cap for r in results if r.outcome == "fail" for cap in r.covers}
        covered = {cap for r in results if r.outcome == "pass" for cap in r.covers} - failing
        lacking = tuple(cap for cap in expected_coverage if cap not in covered)
        complete = not lacking
    return SuiteReport(results, n["pass"], n["fail"], n["not_exercised"], n["fail"] == 0,
                       complete, lacking)


def format_report(report: SuiteReport) -> str:
    """The three counts on their own, then every failure and every not-exercised case by name."""
    lines = [f"passed: {report.passed}   failed: {report.failed}   "
             f"not exercised: {report.not_exercised}"]
    verdict = ("conforms where exercised (this is not a claim of verification)" if report.ok
               else "DOES NOT CONFORM")
    lines.append(verdict)
    if report.complete is True:
        lines.append("coverage: complete (every supported capability has a passing behaviour case)")
    elif report.complete is False:
        lines.append("coverage: INCOMPLETE, no passing behaviour case for: "
                     + ", ".join(report.lacking_coverage)
                     + " (a real runtime adapter must reach complete: true)")
    for r in report.results:
        if r.outcome == "fail":
            lines.append(f"  FAIL           {r.case}: {r.detail}")
    for r in report.results:
        if r.outcome == "not_exercised":
            lines.append(f"  NOT EXERCISED  {r.case}: {r.detail}")
    passes = [r.case.split(" ")[0] for r in report.results if r.outcome == "pass"]
    if passes:
        lines.append("  passed cases: " + ", ".join(passes))
    return "\n".join(lines)
