#!/usr/bin/env python3
"""The runtime conformance suite (WF-005, AC-4.1 .. AC-4.5).

WHY THIS EXISTS. A conformance suite that has only ever passed proves nothing: it may be asserting
nothing. So this file runs the suite against the fake (full and reduced) AND against fakes that are
deliberately wrong, one defect each (the meta fakes), and requires the suite to fail on every one.
It also pins the rule that makes the result honest: a capability no operation can exercise is
`not_exercised`, which is never counted, printed or read as a pass; and that the suite is reusable
unchanged (it imports no adapter, and a second, unrelated adapter runs through it).

The prompt half (P0-P4) runs the real generators against their capability declarations and the
derived report they print; it needs pyyaml, as the generators do.

Run: uv run --with pyyaml python scripts/tests/harness-conformance.test.py [case ...]   (no network)
"""
import ast
import copy
import dataclasses
import pathlib
import socket
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
PKG = ROOT / "adapters" / "runtime" / "wellforge_harness"
sys.path.insert(0, str(ROOT / "adapters" / "runtime"))

from wellforge_harness import contract as C  # noqa: E402
from wellforge_harness import errors as E  # noqa: E402
from wellforge_harness import interface as I  # noqa: E402
from wellforge_harness.conformance import (CaseResult, RuntimeFixture, SuiteReport,  # noqa: E402
                                           format_report, make_report, run_runtime_suite)
from wellforge_harness.fake import FakeAdapter  # noqa: E402
from wellforge_harness.fake.fixture import fixture, full_fixture, reduced_fixture  # noqa: E402

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


def raises(exc, fn, *args, **kw):
    try:
        fn(*args, **kw)
    except exc as e:
        return e
    raise AssertionError(f"{getattr(exc, '__name__', exc)} was not raised")


def by_id(report, case_id):
    """The one result whose case starts with `case_id` (an id, then a space)."""
    hits = [r for r in report.results if r.case.split(" ")[0] == case_id]
    assert len(hits) <= 1, f"{case_id} appears {len(hits)} times"
    return hits[0] if hits else None


def failed_ids(report):
    return sorted(r.case.split(" ")[0] for r in report.results if r.outcome == "fail")


def outcome(report, case_id):
    r = by_id(report, case_id)
    return r.outcome if r else None


NO_OPERATION = [c for c in C.capability_ids() if C.exercised_in(c) is None]


# ── the fake passes, in both configurations ─────────────────────────────────────────────
@case
def fake_full_passes():
    rep = run_runtime_suite(full_fixture())
    assert rep.ok and rep.failed == 0, format_report(rep)
    assert (rep.passed, rep.not_exercised) == (36, 11), (rep.passed, rep.not_exercised)
    for cid in ["R0", "R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "R10", "T1", "T2", "T3",
                "T4", "T5a", "T5b", "T6", "T7", "L1", "L2", "L3", "L4", "L5"]:
        assert outcome(rep, cid) == "pass", (cid, by_id(rep, cid))
    assert by_id(rep, "R9") is None, "isolation is unsupported in the full fake: U:isolation speaks"
    assert outcome(rep, "U:isolation") == "pass"
    assert {r.case.split(" ")[0] for r in rep.results if r.outcome == "not_exercised"} == {
        f"N:{c}" for c in NO_OPERATION}


@case
def fake_reduced_passes():
    rep = run_runtime_suite(reduced_fixture())
    assert rep.ok and rep.failed == 0, format_report(rep)
    for cid in ("U:cancel", "U:resume", "U:usage", "U:isolation"):
        assert outcome(rep, cid) == "pass", cid
    for gone in ("R4", "R6", "R7", "R9", "L1", "L2", "L3", "L4", "S:cancel", "S:resume", "S:usage"):
        assert by_id(rep, gone) is None, f"{gone} is a behaviour of a capability this adapter lacks"
    for cid in ("R1", "R2", "R3", "R5", "R8", "R10", "T1", "T6", "T7", "L5"):
        assert outcome(rep, cid) == "pass", cid
    full = run_runtime_suite(full_fixture())
    assert rep.passed < full.passed and rep.not_exercised == full.not_exercised == 11


@case
def the_suite_follows_the_declaration_not_the_adapter_name():
    """Each configuration gets exactly the cases its declaration calls for."""
    for fx in (full_fixture(), reduced_fixture()):
        rep = run_runtime_suite(fx)
        for cap in C.capability_ids():
            level = fx.declaration.level_of(cap)
            if C.exercised_in(cap) is None:
                assert outcome(rep, f"N:{cap}") == "not_exercised", cap
            elif level == "unsupported":
                assert outcome(rep, f"U:{cap}") == "pass" and by_id(rep, f"S:{cap}") is None, cap
            else:
                assert outcome(rep, f"S:{cap}") == "pass" and by_id(rep, f"U:{cap}") is None, cap


@case
def a_missing_start_makes_dependent_cases_not_exercised():
    fx = fixture({"start": "unsupported"})
    rep = run_runtime_suite(fx)
    assert rep.ok, format_report(rep)
    assert outcome(rep, "U:start") == "pass" and by_id(rep, "R1") is None
    for cid in ("R2", "R10", "T1", "L5"):
        r = by_id(rep, cid)
        assert r.outcome == "not_exercised" and "start" in r.detail, (cid, r)


# ── not_exercised is never a pass (SI-2) ────────────────────────────────────────────────
def declaring(cap, level):
    """A fake whose declaration says `cap` is at `level` (with what the schema then requires)."""
    data = copy.deepcopy(dict(FakeAdapter().declaration().data))
    e = data["capabilities"][cap]
    e.pop("limitation", None), e.pop("fallback", None), e.pop("settle", None), e.pop("guarantees", None)
    e.update(level=level, verification="declared", summary=f"declared {level} in a test")
    e["provided_by"] = {"native": "harness", "partial": "harness", "emulated": "wellforge"}.get(level, "none")
    if level in ("partial", "emulated", "unsupported"):
        e.update(limitation="a limitation", fallback="a fallback")
    if level == "unknown":
        e["settle"] = "a conformance run"
    decl = C.from_data(data)

    class Declares(FakeAdapter):
        def declaration(self):
            return decl

    return Declares, decl


def fixture_for(cls, decl=None, **kw):
    base = full_fixture()
    return dataclasses.replace(
        base, factory=lambda: cls(**kw), declaration=decl or cls(**kw).declaration(),
        factory_with_pending_hook=lambda hook: cls(on_pending=hook, **kw))


@case
def not_exercised_never_passes():
    cls, decl = declaring("budget", "native")
    rep = run_runtime_suite(fixture_for(cls, decl))
    assert rep.ok, format_report(rep)
    r = by_id(rep, "N:budget")
    assert r.outcome == "not_exercised" and "budget" in r.detail
    # the counts are separate and add up; a not-exercised case is in none of the others
    assert rep.passed + rep.failed + rep.not_exercised == len(rep.results)
    assert rep.passed == sum(1 for x in rep.results if x.outcome == "pass")
    text = format_report(rep)
    assert "NOT EXERCISED  N:budget" in text and "not exercised: 11" in text
    passed_line = next(l for l in text.splitlines() if l.strip().startswith("passed cases:"))
    assert "N:budget" not in passed_line and "budget" not in passed_line
    assert f"passed: {rep.passed}" in text.splitlines()[0]
    # ok means "nothing failed", and the text says it is not a claim of verification
    assert "not a claim of verification" in text
    # the report type itself refuses to count one outcome as another
    raises(ValueError, SuiteReport, rep.results, rep.passed + 1, rep.failed, rep.not_exercised - 1, True)
    raises(ValueError, CaseResult, "x", None, "verified", "d")


@case
def representability_implies_nothing():
    """Whatever level is declared for a capability that has no operation, the suite can exercise
    nothing: not_exercised (and never pass); only `unknown` fails, as a runtime adapter must say."""
    for cap in ("budget", "mcp", "checkpoint"):
        for level in ("native", "emulated", "partial", "unsupported"):
            cls, decl = declaring(cap, level)
            rep = run_runtime_suite(fixture_for(cls, decl))
            assert outcome(rep, f"N:{cap}") == "not_exercised", (cap, level)
            assert rep.ok, (cap, level, format_report(rep))
            assert by_id(rep, f"S:{cap}") is None and by_id(rep, f"U:{cap}") is None
        cls, decl = declaring(cap, "unknown")
        rep = run_runtime_suite(fixture_for(cls, decl))
        assert outcome(rep, f"K:{cap}") == "fail" and not rep.ok, cap
        assert by_id(rep, f"N:{cap}") is None


@case
def unknown_on_an_operation_fails_and_skips_its_behaviour_cases():
    cls, decl = declaring("cancel", "unknown")
    rep = run_runtime_suite(fixture_for(cls, decl))
    assert outcome(rep, "K:cancel") == "fail" and not rep.ok
    assert by_id(rep, "R4") is None and by_id(rep, "L1") is None
    assert "must state its level" in by_id(rep, "K:cancel").detail


@case
def missing_probe_transcript_or_hook_is_not_exercised():
    fx = full_fixture()
    probes = {k: v for k, v in fx.probes.items() if k not in ("interrupted", "duplicate_terminal")}
    rep = run_runtime_suite(dataclasses.replace(fx, probes=probes, harness_transcript=None,
                                                factory_with_pending_hook=None))
    assert rep.ok, format_report(rep)
    for cid in ("T5a", "T7", "T4", "L4"):
        assert outcome(rep, cid) == "not_exercised", (cid, by_id(rep, cid))
    assert "no probe 'interrupted'" in by_id(rep, "T5a").detail
    assert "transcript" in by_id(rep, "T4").detail and "pending" in by_id(rep, "L4").detail
    assert outcome(rep, "T5b") == "pass", "the probe that is there is still checked"
    for cid in ("T1", "T3", "T6"):
        assert outcome(rep, cid) == "pass", cid


@case
def report_text_lists_every_not_exercised_case_by_name():
    rep = run_runtime_suite(full_fixture())
    text = format_report(rep)
    for cap in NO_OPERATION:
        assert f"NOT EXERCISED  N:{cap} " in text, cap
    assert text.count("NOT EXERCISED") == rep.not_exercised == 11
    assert text.splitlines()[0] == f"passed: {rep.passed}   failed: 0   not exercised: 11"
    broken = make_report([CaseResult("R1 start", "start", "fail", "no session"),
                          CaseResult("N:x y", "x", "not_exercised", "none")])
    out = format_report(broken)
    assert "DOES NOT CONFORM" in out and "FAIL           R1 start: no session" in out
    assert "passed cases" not in out, "nothing passed, so nothing is listed as passed"


# ── the meta fakes: one defect each; the suite must fail on every one ───────────────────
class Mutant(FakeAdapter):
    """A fake with one defect, applied to the stream (`mutate`) or to a call."""

    def events(self, execution_id):
        return iter(self.mutate(execution_id, list(super().events(execution_id))))

    def mutate(self, execution_id, events):
        return events


def end_of(events):
    return events[-1]


class OutOfOrder(Mutant):
    def mutate(self, eid, ev):
        if len(ev) >= 5:
            ev[2], ev[3] = ev[3], ev[2]  # seq 3 then seq 2
        return ev


class TwoTerminals(Mutant):
    def mutate(self, eid, ev):
        return ev + [dataclasses.replace(ev[-1], seq=ev[-1].seq + 1)]


class EventAfterTerminal(Mutant):
    def mutate(self, eid, ev):
        late = I.Event(ev[-1].seq + 1, I.EventType.MESSAGE, eid, ev[-1].session_id,
                       ev[-1].at, "harness", {"role": "assistant", "text": "late"})
        return ev + [late]


class MissingSource(Mutant):
    def mutate(self, eid, ev):
        return [dataclasses.replace(e, source="") if e.type is I.EventType.MESSAGE else e for e in ev]


class FabricatedTerminalOnEof(Mutant):
    def mutate(self, eid, ev):
        t = ev[-1]
        if t.data["state"] == "interrupted" and t.data["reason"]["code"] == "stream_closed":
            ev[-1] = dataclasses.replace(t, source="harness")  # the adapter speaks as the harness
        return ev


class EofReportedAsSuccess(Mutant):
    def mutate(self, eid, ev):
        t = ev[-1]
        if t.data["state"] == "interrupted":
            ev[-1] = dataclasses.replace(t, data=dict(t.data, state="succeeded"))
        return ev


class RelaunchAfterInterrupted(Mutant):
    def mutate(self, eid, ev):
        if ev[-1].data["state"] != "interrupted":
            return ev
        again = dataclasses.replace(ev[0], seq=0)
        out = ev[:-2] + [again] + ev[-2:]  # a second session_started before the error and the end
        return [dataclasses.replace(e, seq=i) for i, e in enumerate(out)]


class CancelEndsSucceeded(Mutant):
    def mutate(self, eid, ev):
        t = ev[-1]
        if (t.data.get("reason") or {}).get("code") == "cancel_requested":
            ev[-1] = dataclasses.replace(t, data=dict(t.data, state="succeeded"))
        return ev


class SecondCancelRaises(Mutant):
    def __init__(self, **kw):
        super().__init__(**kw)
        self._asked = set()

    def cancel(self, execution_id):
        if execution_id in self._asked:
            raise E.AdapterError.of(E.ErrorCode.INVALID_STATE, "already cancelled", retryable=False)
        self._asked.add(execution_id)
        return super().cancel(execution_id)


class ResumeWithNewId(Mutant):
    def __init__(self, **kw):
        super().__init__(**kw)
        self._renamed = set()

    def resume(self, session_id, prompt, **kw):
        ex = super().resume(session_id, prompt, **kw)
        self._renamed.add(ex.execution_id)
        return dataclasses.replace(ex, session_id="sess-other")

    def mutate(self, eid, ev):
        if eid not in self._renamed:
            return ev
        out = []
        for e in ev:
            data = dict(e.data, session_id="sess-other") if e.type is I.EventType.SESSION_STARTED else e.data
            out.append(dataclasses.replace(e, session_id="sess-other", data=data))
        return out


class UsageDecreases(Mutant):
    def __init__(self, **kw):
        super().__init__(**kw)
        self._resumed = set()

    def resume(self, session_id, prompt, **kw):
        ex = super().resume(session_id, prompt, **kw)
        self._resumed.add(ex.execution_id)
        return ex

    def mutate(self, eid, ev):
        if eid not in self._resumed:
            return ev
        return [dataclasses.replace(e, data={"usage": dict(e.data["usage"], input_tokens=1)})
                if e.type is I.EventType.USAGE else e for e in ev]


class DeniedToolAllowed(Mutant):
    def mutate(self, eid, ev):
        return [dataclasses.replace(e, data=dict(e.data, decision="allow"))
                if e.type is I.EventType.PERMISSION_DECISION else e for e in ev]


# mutant -> the cases that must fail (the one it breaks, plus what follows from it)
META = {
    "events out of order": (OutOfOrder, {"R2", "T4"}),
    "two terminal events yielded": (TwoTerminals, {"T1", "T4", "T7", "L1"}),
    "an event after the terminal": (EventAfterTerminal, {"T1", "T4", "T6", "T7"}),
    "a missing source": (MissingSource, {"R2", "T3", "T4"}),
    "a fabricated harness terminal on EOF": (FabricatedTerminalOnEof, {"T4", "T5a"}),
    "EOF reported as success": (EofReportedAsSuccess, {"T5a", "T5b"}),
    "an automatic relaunch after interrupted": (RelaunchAfterInterrupted, {"T4", "T6"}),
    "cancel ends succeeded": (CancelEndsSucceeded, {"R4"}),
    "the second cancel raises": (SecondCancelRaises, {"L1"}),
    "resume with a new id": (ResumeWithNewId, {"R6"}),
    "usage decreasing": (UsageDecreases, {"R7"}),
    "the denied tool allowed": (DeniedToolAllowed, {"R8"}),
}


class RaceRelabelled(Mutant):
    """cancel() racing a natural end: the natural terminal is relabelled cancelled (stream AND result)."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self._asked, self._relabelled = set(), set()

    def cancel(self, execution_id):
        self._asked.add(execution_id)
        return super().cancel(execution_id)

    def mutate(self, eid, ev):
        t = ev[-1]
        if eid in self._asked and t.source == "harness":
            self._relabelled.add(eid)
            reason = {"code": "cancel_requested", "detail": "relabelled"}
            ev[-1] = dataclasses.replace(t, source="adapter", data={"state": "cancelled",
                                                                    "exit_status": None, "reason": reason})
        return ev

    def result(self, execution_id):
        r = super().result(execution_id)
        if execution_id in self._relabelled:
            r = dataclasses.replace(r, state=I.State.CANCELLED, exit_status=None, process_succeeded=False)
        return r


@case
def meta_a_race_relabelled_as_cancelled_fails_l3():
    rep = run_runtime_suite(fixture_for(RaceRelabelled))
    assert "L3" in failed_ids(rep) and not rep.ok, format_report(rep)
    assert "replaced by an adapter-sourced" in by_id(rep, "L3").detail


@case
def meta_a_failing_behaviour_leaves_the_capability_uncovered():
    """Each defect that fails a capability's behaviour case leaves that capability uncovered:
    a defective adapter is never `complete`."""
    for cls, cap in ((CancelEndsSucceeded, "cancel"), (ResumeWithNewId, "resume"),
                     (UsageDecreases, "usage"), (DeniedToolAllowed, "tool_permissions")):
        rep = run_runtime_suite(fixture_for(cls))
        assert not rep.ok and rep.complete is False, cls.__name__
        assert cap in rep.lacking_coverage, (cls.__name__, rep.lacking_coverage)
        assert "start" not in rep.lacking_coverage


@case
def there_are_twelve_meta_fakes_and_two_lying_fakes():
    assert len(META) == 12


@case
def meta_fakes_each_make_their_case_fail():
    baseline = run_runtime_suite(full_fixture())
    assert baseline.ok
    for name, (cls, expect) in META.items():
        rep = run_runtime_suite(fixture_for(cls))
        got = set(failed_ids(rep))
        assert not rep.ok, f"{name}: the suite passed a defective adapter"
        assert got == expect, f"{name}: failed {sorted(got)}, expected {sorted(expect)}\n{format_report(rep)}"
        # what it did not break still passes: the failure is the defect's, not a side effect
        assert rep.passed > baseline.passed - 12, name


# ── R8 provenance: who enforced a denial must be stated and must match the declaration ──
class StampedWellforge(Mutant):
    """A harness-provided denial reported as WellForge's."""

    def mutate(self, eid, ev):
        return [dataclasses.replace(e, data=dict(e.data, enforced_by="wellforge"))
                if e.type is I.EventType.PERMISSION_DECISION else e for e in ev]


@case
def meta_a_harness_denial_stamped_wellforge_fails_r8():
    rep = run_runtime_suite(fixture_for(StampedWellforge))
    assert failed_ids(rep) == ["R8"], format_report(rep)
    assert "enforced_by" in by_id(rep, "R8").detail


@case
def meta_a_wellforge_denial_stamped_harness_fails_r8():
    """tool_permissions declared emulated (provided_by wellforge) but the denial says `harness`:
    a WellForge enforcement passed off as the harness's."""
    cls, decl = declaring("tool_permissions", "emulated")
    rep = run_runtime_suite(fixture_for(cls, decl))
    assert failed_ids(rep) == ["R8"], format_report(rep)
    assert "'wellforge'" in by_id(rep, "R8").detail and "harness" in by_id(rep, "R8").detail


@case
def r8_passes_when_the_stamp_matches_the_declaration():
    cls, decl = declaring("tool_permissions", "emulated")

    class Honest(cls):
        def events(self, eid):
            return iter([dataclasses.replace(e, data=dict(e.data, enforced_by="wellforge"))
                         if e.type is I.EventType.PERMISSION_DECISION else e
                         for e in super().events(eid)])

    rep = run_runtime_suite(fixture_for(Honest, decl))
    assert outcome(rep, "R8") == "pass", format_report(rep)
    assert "enforced_by wellforge" in by_id(rep, "R8").detail
    assert outcome(run_runtime_suite(full_fixture()), "R8") == "pass"


@case
def the_fake_declaration_says_its_denial_is_scripted_not_enforcement():
    cap = FakeAdapter().declaration().data["capabilities"]["tool_permissions"]
    assert "not harness enforcement" in cap["limitation"]


class DeclaredNativeButRaises(FakeAdapter):
    """Declares cancel (native) and raises Unsupported(cancel) anyway."""

    def cancel(self, execution_id):
        raise E.Unsupported("cancel", adapter="liar")


class DeclaredUnsupportedButWorks(FakeAdapter):
    """Declares cancel unsupported and supports it anyway."""

    def __init__(self, **kw):
        super().__init__(overrides={"cancel": "unsupported"}, **kw)

    def cancel(self, execution_id):
        saved, self._unsupported = self._unsupported, set()
        try:
            return super().cancel(execution_id)
        finally:
            self._unsupported = saved


@case
def meta_declared_native_raises_unsupported():
    rep = run_runtime_suite(fixture_for(DeclaredNativeButRaises))
    assert not rep.ok and outcome(rep, "S:cancel") == "fail", format_report(rep)
    assert "raised Unsupported(cancel)" in by_id(rep, "S:cancel").detail
    assert outcome(rep, "R4") == "fail", "the behaviour case fails too"


@case
def meta_declared_unsupported_works():
    rep = run_runtime_suite(fixture_for(DeclaredUnsupportedButWorks))
    assert not rep.ok and outcome(rep, "U:cancel") == "fail", format_report(rep)
    assert "the operation worked" in by_id(rep, "U:cancel").detail


@case
def unsupported_must_name_the_capability():
    class WrongName(FakeAdapter):
        def __init__(self, **kw):
            super().__init__(overrides={"cancel": "unsupported"}, **kw)

        def cancel(self, execution_id):
            raise E.Unsupported("resume", adapter="x")

    rep = run_runtime_suite(fixture_for(WrongName))
    assert outcome(rep, "U:cancel") == "fail" and "resume" in by_id(rep, "U:cancel").detail


@case
def a_declaration_that_differs_from_the_adapters_fails_r0():
    fx = dataclasses.replace(full_fixture(), declaration=FakeAdapter(
        overrides={"mcp": "unsupported"}).declaration())
    rep = run_runtime_suite(fx)
    assert outcome(rep, "R0") == "fail" and "differs" in by_id(rep, "R0").detail
    prompt = C.load_declaration(str(ROOT / "adapters/contract/declarations/codex.prompt.json"))
    rep = run_runtime_suite(dataclasses.replace(full_fixture(), declaration=prompt))
    assert outcome(rep, "R0") == "fail" and "runtime" in by_id(rep, "R0").detail


# ── R9: isolation, which the fake cannot do, with a double that declares it ──────────────
def isolating(refuses):
    cls, decl = declaring("isolation", "native")

    class Isolating(cls):
        def __init__(self, **kw):
            super().__init__(**kw)
            self._unsupported.discard("isolation")

        def start(self, request):
            if refuses and request.isolation != "none":
                raise E.AdapterError.of(E.ErrorCode.HARNESS_UNAVAILABLE, "no sandbox here")
            return super().start(request)

    return Isolating, decl


@case
def r9_isolation_runs_when_declared_and_fails_when_it_does_not():
    cls, decl = isolating(refuses=False)
    rep = run_runtime_suite(fixture_for(cls, decl))
    assert outcome(rep, "R9") == "pass" and outcome(rep, "S:isolation") == "pass", format_report(rep)
    assert rep.complete is True and "isolation" not in rep.lacking_coverage, format_report(rep)
    cls, decl = isolating(refuses=True)
    rep = run_runtime_suite(fixture_for(cls, decl))
    assert outcome(rep, "R9") == "fail", format_report(rep)


@case
def r9_an_adapter_that_ignores_isolation_fails_and_is_not_covered():
    """Mutant: declares isolation native, accepts the request, silently runs with none."""
    cls, decl = declaring("isolation", "native")

    class Ignoring(cls):
        def __init__(self, **kw):
            super().__init__(**kw)
            self._unsupported.discard("isolation")

        def start(self, request):
            return super().start(dataclasses.replace(request, isolation="none"))

    rep = run_runtime_suite(fixture_for(Ignoring, decl))
    assert outcome(rep, "R9") == "fail" and "reports 'none'" in by_id(rep, "R9").detail, format_report(rep)
    assert not rep.ok and rep.complete is False and "isolation" in rep.lacking_coverage


@case
def r9_the_adapter_must_report_the_isolation_it_applied():
    """Mutant: runs isolated but session_started says nothing about it."""
    cls, decl = isolating(refuses=False)

    class Silent(cls):
        def events(self, execution_id):
            for e in super().events(execution_id):
                if e.type is I.EventType.SESSION_STARTED:
                    e = dataclasses.replace(e, data={k: v for k, v in e.data.items() if k != "isolation"})
                yield e

    rep = run_runtime_suite(fixture_for(Silent, decl))
    assert outcome(rep, "R9") == "fail" and "None" in by_id(rep, "R9").detail, format_report(rep)


@case
def the_fake_reports_the_isolation_it_applied():
    a = FakeAdapter()
    ex = a.start(I.StartRequest(prompt="p", cwd="/tmp"))
    assert next(iter(a.events(ex.execution_id))).data["isolation"] == "none"


# ── the network is blocked; fresh adapters; no retries ──────────────────────────────────
class Dialling(FakeAdapter):
    def start(self, request):
        socket.create_connection(("127.0.0.1", 9), timeout=0.2)
        return super().start(request)


@case
def network_attempt_fails_case():
    before = (socket.socket.connect, socket.create_connection)
    rep = run_runtime_suite(fixture_for(Dialling))
    assert (socket.socket.connect, socket.create_connection) == before, "the block was not lifted"
    assert not rep.ok and outcome(rep, "R1") == "fail" and "network" in by_id(rep, "R1").detail
    assert "attempted a network connection" in by_id(rep, "R1").detail


class Swallowing(FakeAdapter):
    """Dials, catches whatever it raises, and carries on: the exception is gone, the attempt is not."""

    def start(self, request):
        try:
            socket.create_connection(("127.0.0.1", 9), timeout=0.2)
        except Exception:  # noqa: BLE001 - the defect under test
            pass
        return super().start(request)


@case
def a_swallowed_network_attempt_still_fails_the_case():
    rep = run_runtime_suite(fixture_for(Swallowing))
    assert not rep.ok and outcome(rep, "R1") == "fail", format_report(rep)
    assert "caught inside the adapter" in by_id(rep, "R1").detail


class Resolving(FakeAdapter):
    def start(self, request):
        try:
            socket.getaddrinfo("example.invalid", 80)
        except OSError:
            pass
        return super().start(request)


@case
def name_resolution_and_other_socket_calls_are_blocked_and_restored():
    originals = {n: socket.socket.__dict__.get(n) for n in ("connect", "connect_ex", "sendto")}
    gai = socket.getaddrinfo
    rep = run_runtime_suite(fixture_for(Resolving))
    assert outcome(rep, "R1") == "fail", format_report(rep)
    assert socket.getaddrinfo is gai
    assert {n: socket.socket.__dict__.get(n) for n in originals} == originals, "block not lifted"
    seen = []

    class Probing(FakeAdapter):
        def start(self, request):
            for call in (lambda: socket.socket().connect_ex(("127.0.0.1", 9)),
                         lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b"x", ("127.0.0.1", 9)),
                         lambda: socket.getaddrinfo("localhost", 80)):
                try:
                    call()
                except E.AdapterError:
                    raise
                except AssertionError as exc:
                    seen.append(type(exc).__name__)
            return super().start(request)

    run_runtime_suite(fixture_for(Probing))
    assert seen and set(seen) == {"NetworkBlocked"} and len(seen) >= 3, seen


# ── the report keeps a case detail short ────────────────────────────────────────────────
@case
def a_case_detail_is_capped_in_the_report():
    long = "x" * 5000
    r = CaseResult("R1 x", "start", "fail", long)
    assert len(r.detail) <= 500 and r.detail.endswith("…")
    assert CaseResult("R1 x", "start", "pass", "short").detail == "short"
    assert len(format_report(make_report([r]))) < 800


@case
def the_network_block_is_the_default_and_can_be_lifted_explicitly():
    seen = []

    class Probe(FakeAdapter):
        def start(self, request):
            seen.append(socket.create_connection is not before)
            return super().start(request)

    before = socket.create_connection
    run_runtime_suite(fixture_for(Probe))
    assert seen and all(seen), "create_connection was not blocked during the run"
    seen.clear()
    run_runtime_suite(fixture_for(Probe), allow_network=True)
    assert seen and not any(seen), "allow_network=True must leave the sockets alone"


@case
def every_case_gets_a_fresh_adapter_and_none_is_retried():
    made = []
    fx = full_fixture()

    def factory():
        a = fx.factory()
        made.append(a)
        return a

    rep = run_runtime_suite(dataclasses.replace(fx, factory=factory))
    assert len({id(a) for a in made}) == len(made) >= len(rep.results) - 11
    ids = [r.case.split(" ")[0] for r in rep.results]
    assert len(ids) == len(set(ids)), "a case appears twice"
    rep2 = run_runtime_suite(dataclasses.replace(fx, factory=lambda: made.append(1) or fx.factory()))
    assert [(r.case, r.outcome) for r in rep.results] == [(r.case, r.outcome) for r in rep2.results]


@case
def an_adapter_that_crashes_fails_the_case_not_the_suite():
    class Crashing(FakeAdapter):
        def result(self, execution_id):
            raise RuntimeError("boom")

    rep = run_runtime_suite(fixture_for(Crashing))
    assert not rep.ok and "RuntimeError: boom" in by_id(rep, "R10").detail
    assert outcome(rep, "R1") == "pass", "the other cases still ran"


# ── AC-4.5: reusable unchanged ──────────────────────────────────────────────────────────
@case
def suite_imports_no_adapter():
    pkg = PKG / "conformance"
    files = sorted(pkg.glob("*.py"))
    assert {f.name for f in files} >= {"__init__.py", "report.py", "runtime_suite.py"}
    for f in files:
        tree = ast.parse(f.read_text(encoding="utf-8"), filename=str(f))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                names = [node.module or ""] + [a.name for a in node.names]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            else:
                continue
            for n in names:
                assert "fake" not in n.lower(), f"{f.name} imports {n}"
        text = f.read_text(encoding="utf-8")
        assert "FakeAdapter" not in text and "fake.fixture" not in text, f.name


class EchoAdapter(I.RuntimeAdapter):
    """A second, unrelated adapter: no sessions to resume, nothing to cancel, no usage. It starts
    an execution that echoes its prompt. It exists to prove the suite is reusable unchanged."""

    ref = {"kind": "file", "path": "scripts/tests/harness-conformance.test.py", "lines": "1",
           "quote": "The runtime conformance suite"}
    SUPPORTED = ("start", "structured_output", "events", "errors", "result", "artifacts")

    def __init__(self):
        self._runs = {}
        self._n = 0

    def declaration(self):
        data = copy.deepcopy(dict(FakeAdapter().declaration().data))
        data.update(harness="echo", display_name="Echo (test)",
                    implementation={"kind": "module", "path": "scripts/tests/harness-conformance.test.py"})
        for cap, e in data["capabilities"].items():
            ok = cap in self.SUPPORTED
            for k in ("limitation", "fallback", "guarantees", "settle", "evidence"):
                e.pop(k, None)
            e.update(level="native" if ok else "unsupported", provided_by="harness" if ok else "none",
                     verification="declared", summary="echo", references=[self.ref])
            if not ok:
                e.update(limitation="Echo has no sessions.", fallback="None: a test double.")
        return C.from_data(data)

    def _get(self, eid):
        if eid not in self._runs:
            raise E.AdapterError.of(E.ErrorCode.EXECUTION_NOT_FOUND, f"no execution {eid!r}")
        return self._runs[eid]

    def start(self, request):
        if request.timeout_s is not None:
            raise E.Unsupported("timeout", adapter="echo")
        if request.isolation != "none":
            raise E.Unsupported("isolation", adapter="echo")
        if request.permissions is not None:
            raise E.Unsupported("tool_permissions", adapter="echo")
        self._n += 1
        eid, sid = f"echo-{self._n}", f"echo-session-{self._n}"
        ts = "2026-01-01T00:00:00Z"
        mk = lambda seq, t, data: I.Event(seq, t, eid, sid, ts, "harness", data)  # noqa: E731
        events = [mk(0, I.EventType.SESSION_STARTED, {"session_id": sid, "resumed": False}),
                  mk(1, I.EventType.MESSAGE, {"role": "assistant", "text": request.prompt}),
                  mk(2, I.EventType.SESSION_ENDED, {"state": "succeeded", "exit_status": 0, "reason": None})]
        self._runs[eid] = {"events": events, "taken": False, "drained": False, "sid": sid}
        return I.Execution(eid, sid, I.State.RUNNING)

    def events(self, execution_id):
        run = self._get(execution_id)
        if run["taken"]:
            raise E.AdapterError.of(E.ErrorCode.INVALID_STATE, "single consumer", retryable=False)
        run["taken"] = True

        def gen():
            yield from run["events"]
            run["drained"] = True
        return gen()

    def result(self, execution_id):
        run = self._get(execution_id)
        if not run["drained"]:
            raise E.AdapterError.of(E.ErrorCode.INVALID_STATE, "drain events() first", retryable=True)
        return I.Result(execution_id, run["sid"], I.State.SUCCEEDED, 0, True, False,
                        "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", 0.0, None, (), None)

    def cancel(self, execution_id):
        raise E.Unsupported("cancel", adapter="echo")

    def resume(self, session_id, prompt, *, permissions=None, timeout_s=None):
        raise E.Unsupported("resume", adapter="echo")

    def usage(self, execution_id):
        raise E.Unsupported("usage", adapter="echo")


def echo_fixture():
    return RuntimeFixture(
        factory=EchoAdapter, declaration=EchoAdapter().declaration(),
        probes={"basic": I.StartRequest(prompt="hello", cwd="/tmp")},
        resume_prompt="again", resume_kept_history=lambda seed, cont: False, denied_tool="Bash")


@case
def second_adapter_unchanged_suite():
    """The suite file is not touched for Echo: only the fixture is adapter-specific, and the
    results follow Echo's declared levels."""
    rep = run_runtime_suite(echo_fixture())
    assert rep.ok, format_report(rep)
    for cid in ("R0", "R1", "R2", "R3", "R10", "T1", "T2", "T3", "T6", "L5", "S:start", "S:events",
                "S:result", "S:structured_output", "S:errors", "S:artifacts"):
        assert outcome(rep, cid) == "pass", (cid, by_id(rep, cid))
    for cap in ("cancel", "resume", "usage", "timeout", "isolation", "tool_permissions"):
        assert outcome(rep, f"U:{cap}") == "pass", cap
    # behaviours of capabilities it does not have are not asked of it
    for gone in ("R4", "R5", "R6", "R7", "R8", "R9", "L1", "L2", "L3", "L4"):
        assert by_id(rep, gone) is None, gone
    # what the fixture cannot show is not_exercised, never a pass
    for cid in ("T4", "T5a", "T5b", "T7"):
        assert outcome(rep, cid) == "not_exercised", cid
    # R11 too: Echo declares artifacts but its fixture names no expected artifact
    assert outcome(rep, "R11") == "not_exercised", by_id(rep, "R11")
    assert rep.not_exercised == 5 + len(NO_OPERATION)
    assert rep.complete is False and "artifacts" in rep.lacking_coverage, rep.lacking_coverage


@case
def second_adapter_that_lies_is_caught_by_the_same_suite():
    class EchoNoEnd(EchoAdapter):
        def start(self, request):
            ex = super().start(request)
            run = self._runs[ex.execution_id]
            run["events"] = run["events"][:-1]  # the stream never ends
            return ex

    rep = run_runtime_suite(dataclasses.replace(echo_fixture(), factory=EchoNoEnd,
                                                declaration=EchoNoEnd().declaration()))
    assert not rep.ok and outcome(rep, "T1") == "fail"

    class EchoCancels(EchoAdapter):
        def cancel(self, execution_id):
            return I.CancelOutcome.REQUESTED  # declared unsupported, works anyway

    rep = run_runtime_suite(dataclasses.replace(echo_fixture(), factory=EchoCancels,
                                                declaration=EchoCancels().declaration()))
    assert outcome(rep, "U:cancel") == "fail"


@case
def the_fixture_is_the_only_adapter_specific_code():
    """fake/fixture.py builds a RuntimeFixture; nothing in the suite names the fake's scenarios."""
    text = (PKG / "conformance" / "runtime_suite.py").read_text(encoding="utf-8")
    for private in ("slow_start", "start_failure", "closed_before_session", "malformed_event",
                    "events_after_terminal", "usage_increment", "missing_usage", "resume_continue",
                    "sess-seed", "exec-0001", "/tmp/conformance"):
        assert private not in text, f"the suite names a detail of the fake: {private}"
    fx = fixture(only_probes=["basic"])
    assert set(fx.probes) == {"basic"} and fx.declaration.kind == "runtime"


# ── the prompt suite and the derived generator report (AC-2.3, AC-4.3) ────────────────────
# These run the real generators (they need pyyaml, which every generator needs) and never touch
# the network. A negative case works on a temp copy of a declaration, never on the tree.
import importlib.util  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import tempfile  # noqa: E402

from wellforge_harness.conformance import run_prompt_suite  # noqa: E402

DECLS = ROOT / "adapters" / "contract" / "declarations"
PROMPTS = ["claude-code", "codex", "copilot", "opencode"]
GENERATORS = {h: ROOT / "adapters" / h / "generate.py" for h in ("codex", "copilot", "opencode")}


def _load_smoke():
    spec = importlib.util.spec_from_file_location("smoke_for_prompt_suite", ROOT / "adapters" / "smoke-test.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_SMOKE = []
_RUNS = {}


def declared_absent(harness):
    if not _SMOKE:
        _SMOKE.append(_load_smoke())
    return _SMOKE[0].declared_absent(harness)


def prompt_run(harness):
    """The suite on the committed declaration, once per harness (a run launches the generator)."""
    if harness not in _RUNS:
        _RUNS[harness] = run_prompt_suite(str(DECLS / f"{harness}.prompt.json"), str(ROOT),
                                          declared_absent=declared_absent)
    return _RUNS[harness]


def temp_declaration(harness, edit):
    """A temp copy of a declaration, edited by `edit(data)`; returns its path (named as the
    file-name rule wants, so it still validates)."""
    data = json.loads((DECLS / f"{harness}.prompt.json").read_text(encoding="utf-8"))
    edit(data)
    d = tempfile.mkdtemp(prefix="wf-prompt-decl-")
    path = os.path.join(d, f"{harness}.prompt.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    return path


def run_stub(stub, harness="copilot"):
    """Run the prompt suite on `harness`'s declaration with the stub as its generator: the stub's
    directory is the root and its file name the (relative) implementation path, which is what the
    containment rule requires."""
    def edit(data):
        data["implementation"]["path"] = os.path.basename(stub)
    return run_prompt_suite(temp_declaration(harness, edit), os.path.dirname(stub),
                            declared_absent=declared_absent)


def stub_generator(body):
    d = tempfile.mkdtemp(prefix="wf-prompt-stub-")
    path = os.path.join(d, "generate.py")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("import argparse, os, sys\n"
                 "ap = argparse.ArgumentParser(); ap.add_argument('--out'); a = ap.parse_args()\n"
                 "os.makedirs(a.out, exist_ok=True)\n" + body)
    return path


@case
def report_is_derived_from_the_declaration():
    """Every emulated, partial and unsupported capability, in catalogue order, at its declared
    level; unknown ones are counted; nothing else is listed."""
    order = C.capability_ids()
    for h in PROMPTS:
        path = DECLS / f"{h}.prompt.json"
        decl = C.load_declaration(str(path))
        lines = C.report_for(h)
        want = [c for c in order if decl.level_of(c) in ("emulated", "partial", "unsupported")]
        got = C.parse_report("\n".join(lines))
        assert list(got) == want, (h, list(got), want)
        assert all(got[c] == decl.level_of(c) for c in want), h
        assert lines[0].startswith(f"  capabilities (contract {decl.data['contract_version']} · "
                                   f"adapters/contract/declarations/{h}.prompt.json):"), lines[0]
        unknown = [c for c in order if decl.level_of(c) == "unknown"]
        tail = [ln for ln in lines if ln.lstrip().startswith("+ ")]
        if unknown:
            assert len(tail) == 1 and f"+ {len(unknown)} unknown" in tail[0], tail
            assert all(c in tail[0] for c in unknown)
        else:
            assert not tail
        for c in want:
            line = next(ln for ln in lines if f" {c} " in ln)
            e = decl.capabilities[c]
            assert e["limitation"] in line and e["fallback"] in line, c
        assert C.report_for(h) == lines, "the report is not deterministic"


@case
def report_follows_an_edited_declaration():
    """The summary is computed, not typed: edit the declaration and the report changes."""
    data = json.loads((DECLS / "copilot.prompt.json").read_text(encoding="utf-8"))
    before = C.parse_report("\n".join(C.report_lines(C.from_data(data))))
    assert before["usage"] == "unsupported"
    data["capabilities"]["usage"].update(level="partial", provided_by="wellforge")
    after = C.parse_report("\n".join(C.report_lines(C.from_data(data))))
    assert after["usage"] == "partial" and {**before, "usage": "partial"} == after


@case
def generators_print_the_derived_report_not_prose():
    for h, path in GENERATORS.items():
        src = path.read_text(encoding="utf-8")
        assert "NOT ported" not in src, f"{h}/generate.py still prints a hand-written gap summary"
        assert f'report_for("{h}")' in src, f"{h}/generate.py does not print the derived report"


@case
def prompt_suite_passes_on_the_four_declarations():
    for h in PROMPTS:
        rep = prompt_run(h)
        assert rep.ok, f"{h}:\n{format_report(rep)}"
        assert outcome(rep, "P0") == "pass", h
        assert outcome(rep, "P1") == "pass", h
    for h in GENERATORS:
        rep = prompt_run(h)
        assert outcome(rep, "P2") == "pass", h
        assert outcome(rep, "P4") == "pass", h
        assert rep.not_exercised == 0, (h, format_report(rep))
    assert prompt_run("codex").passed > 8 and prompt_run("copilot").passed > 8


@case
def every_gap_has_a_matching_notice_in_the_report_or_the_output():
    """AC-2.3: a partial, emulated or unsupported capability is stated by the generator (its
    report line is checked per capability) and the declared output notices exist in the files."""
    for h in GENERATORS:
        decl = C.load_declaration(str(DECLS / f"{h}.prompt.json"))
        rep = prompt_run(h)
        gaps = [c for c in C.capability_ids() if decl.level_of(c) in ("emulated", "partial", "unsupported")]
        assert gaps, h
        for cap in gaps:
            r = [x for x in rep.results if x.case.startswith(f"P2:{cap} ")]
            assert len(r) == 1 and r[0].outcome == "pass", (h, cap, r)
        notices = [(c, i) for c in C.capability_ids()
                   for i, _ in enumerate(decl.capabilities[c].get("notices", []))]
        assert notices, f"{h} declares no output notice"
        for cap, i in notices:
            assert outcome(rep, f"P3:{cap}[{i}]") == "pass", (h, cap, i)
    for h in ("codex", "copilot", "opencode"):
        assert any(r.case.startswith("P3:") and r.outcome == "pass" for r in prompt_run(h).results), h


@case
def claude_code_has_no_report_and_that_is_not_a_pass():
    rep = prompt_run("claude-code")
    assert outcome(rep, "P2") == "not_exercised", format_report(rep)
    assert outcome(rep, "P4") is None or outcome(rep, "P4") == "not_exercised"
    assert rep.not_exercised >= 2 and rep.passed + rep.not_exercised + rep.failed == len(rep.results)
    text = format_report(rep)
    assert "NOT EXERCISED  P2" in text and "P2" not in text.split("passed cases:")[-1]


@case
def prompt_suite_catches_missing_notice():
    """A declaration that promises a sentence in a generated file the generator does not write."""
    def edit(data):
        data["capabilities"]["usage"]["notices"] = [
            {"in": "output", "path": ".opencode/agents/wf-architect.md",
             "text": "this sentence is in no generated file"}]
    rep = run_prompt_suite(temp_declaration("opencode", edit), str(ROOT), declared_absent=declared_absent)
    assert not rep.ok and failed_ids(rep) == ["P3:usage[0]"], format_report(rep)

    def missing_file(data):
        data["capabilities"]["usage"]["notices"] = [
            {"in": "output", "path": ".opencode/agents/wf-nobody.md", "text": "anything at all"}]
    rep = run_prompt_suite(temp_declaration("opencode", missing_file), str(ROOT), declared_absent=declared_absent)
    assert failed_ids(rep) == ["P3:usage[0]"], format_report(rep)

    def report_notice(data):
        data["capabilities"]["usage"]["notices"] = [{"in": "report", "text": "a line the report never prints"}]
    rep = run_prompt_suite(temp_declaration("opencode", report_notice), str(ROOT), declared_absent=declared_absent)
    assert failed_ids(rep) == ["P3:usage[0]"], format_report(rep)

    def escapes(data):
        data["capabilities"]["usage"]["notices"] = [{"in": "output", "path": "../../etc/hosts", "text": "localhost"}]
    rep = run_prompt_suite(temp_declaration("opencode", escapes), str(ROOT), declared_absent=declared_absent)
    assert failed_ids(rep) == ["P3:usage[0]"], format_report(rep)


@case
def prompt_suite_catches_missing_summary():
    """A generator that prints no capability report fails P2, for the header and for every gap."""
    stub = stub_generator("print('done')\n")

    rep = run_stub(stub)
    assert not rep.ok
    decl = C.load_declaration(str(DECLS / "copilot.prompt.json"))
    gaps = [c for c in C.capability_ids() if decl.level_of(c) in ("emulated", "partial", "unsupported")]
    assert failed_ids(rep)[0] == "P2" and set(failed_ids(rep)) >= {"P2"} | {f"P2:{c}" for c in gaps}, \
        format_report(rep)


@case
def prompt_suite_fails_a_report_that_claims_a_different_level():
    """The generator prints what the committed declaration says; a copy that says more fails."""
    def edit(data):
        data["capabilities"]["hooks.block"].update(level="partial", provided_by="wellforge")
    rep = run_prompt_suite(temp_declaration("copilot", edit), str(ROOT), declared_absent=declared_absent)
    assert failed_ids(rep) == ["P2:hooks.block"], format_report(rep)

    stub = stub_generator(
        "print('  capabilities (contract 0.1.0 · copilot.prompt.json):')\n"
        "print('    native       hooks.block  nothing')\n")

    rep = run_stub(stub)
    assert "P2:hooks.block" in failed_ids(rep), "a report with the wrong level for a capability must fail"


@case
def prompt_suite_fails_when_the_generator_fails():
    stub = stub_generator("sys.stderr.write('boom'); sys.exit(3)\n")

    rep = run_stub(stub)
    assert not rep.ok and outcome(rep, "P1") == "fail" and "boom" in by_id(rep, "P1").detail
    assert outcome(rep, "P2") == "not_exercised", "no report to check is not a pass"


@case
def prompt_suite_p0_rejects_an_invalid_or_missing_implementation():
    rep = run_prompt_suite(temp_declaration("codex", lambda d: d.update(kind="runtime")), str(ROOT))
    assert not rep.ok and outcome(rep, "P0") == "fail"
    rep = run_prompt_suite(temp_declaration("codex", lambda d: d["implementation"].update(path="adapters/codex/nope.py")),
                           str(ROOT))
    assert not rep.ok and outcome(rep, "P0") == "fail" and "nope.py" in by_id(rep, "P0").detail


@case
def p4_forbids_native_skills_when_the_readme_declares_skills_absent():
    path = str(DECLS / "codex.prompt.json")
    assert C.load_declaration(path).level_of("skills") == "native"
    rep = run_prompt_suite(path, str(ROOT), declared_absent=lambda h: {"skills": {"systematic-debugging"}})
    assert failed_ids(rep) == ["P4"], format_report(rep)
    rep = run_prompt_suite(path, str(ROOT), declared_absent=lambda h: {"skills": set()})
    assert outcome(rep, "P4") == "pass"
    rep = run_prompt_suite(path, str(ROOT))
    assert outcome(rep, "P4") == "not_exercised" and rep.ok, "no reader supplied is not a pass"
    rep = run_prompt_suite(path, str(ROOT), declared_absent=lambda h: None)
    assert outcome(rep, "P4") == "not_exercised"


@case
def p0_rejects_an_implementation_path_outside_the_root():
    rep = run_prompt_suite(temp_declaration("codex", lambda d: d["implementation"].update(path="../../../../bin/ls")),
                           str(ROOT))
    assert not rep.ok and outcome(rep, "P0") == "fail", format_report(rep)
    assert "outside the repository root" in by_id(rep, "P0").detail
    assert len(rep.results) == 1, "nothing ran after a failed P0"


@case
def the_scratch_directory_is_removed_even_when_a_reader_raises():
    made = []
    real = tempfile.TemporaryDirectory

    class Recording(real):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            made.append(self.name)

    def boom(harness):
        raise RuntimeError("reader blew up")

    tempfile.TemporaryDirectory = Recording
    try:
        raises(RuntimeError, run_prompt_suite, str(DECLS / "codex.prompt.json"), str(ROOT), declared_absent=boom)
    finally:
        tempfile.TemporaryDirectory = real
    assert made and not any(os.path.exists(m) for m in made), made


# ── completeness: a separate flag, never a pass (WF-005 eval round 2) ────────────────────
@case
def full_fake_is_complete():
    rep = run_runtime_suite(full_fixture())
    assert rep.ok and rep.complete is True and rep.lacking_coverage == (), rep.lacking_coverage
    assert "coverage: complete" in format_report(rep)
    red = run_runtime_suite(reduced_fixture())
    assert red.complete is True, "a capability declared unsupported needs no behaviour case"


@case
def basic_probe_only_is_ok_but_not_complete():
    fx = full_fixture()
    only_basic = dataclasses.replace(fx, probes={"basic": fx.probes["basic"]},
                                     harness_transcript=None, factory_with_pending_hook=None)
    rep = run_runtime_suite(only_basic)
    assert rep.ok, format_report(rep)  # ok keeps meaning "no failures"
    assert rep.complete is False
    for cap in ("cancel", "timeout", "resume", "tool_permissions"):
        assert cap in rep.lacking_coverage, (cap, rep.lacking_coverage)
    for cap in ("start", "events", "result"):
        assert cap not in rep.lacking_coverage, cap
    text = format_report(rep)
    assert "conforms where exercised" in text and "coverage: INCOMPLETE" in text
    assert "cancel" in text.split("coverage: INCOMPLETE")[1].splitlines()[0]
    assert "coverage: complete" not in text


@case
def the_declaration_cases_alone_never_make_a_capability_covered():
    """U/S/N/K speak for the declaration; only a passing behaviour case covers a capability."""
    covered = {c for r in run_runtime_suite(full_fixture()).results if r.outcome == "pass"
               for c in r.covers}
    assert all(r.covers == () for r in run_runtime_suite(full_fixture()).results
               if r.case.split(" ")[0][:2] in ("S:", "U:", "N:", "K:"))
    assert {"cancel", "timeout", "resume", "usage", "tool_permissions", "start", "events",
            "errors", "result", "structured_output", "artifacts"} <= covered


@case
def artifacts_are_covered_only_by_a_check_of_the_artifacts():
    full = run_runtime_suite(full_fixture())
    assert by_id(full, "R10").covers == ("result",), "R10 never inspects artifacts"
    assert by_id(full, "R11").covers == ("artifacts",) and outcome(full, "R11") == "pass"
    # no probe declares expected artifacts: nothing checks them, so they are lacking
    for none in (None, ()):
        rep = run_runtime_suite(dataclasses.replace(full_fixture(), expected_artifacts=none))
        assert outcome(rep, "R11") == "not_exercised" and rep.ok, format_report(rep)
        assert rep.complete is False and rep.lacking_coverage == ("artifacts",), rep.lacking_coverage


@case
def mutant_an_adapter_that_drops_its_artifacts_is_caught():
    class Dropping(FakeAdapter):
        def result(self, execution_id):
            return dataclasses.replace(super().result(execution_id), artifacts=())

    rep = run_runtime_suite(fixture_for(Dropping))
    assert outcome(rep, "R11") == "fail" and "plan.md" in by_id(rep, "R11").detail, format_report(rep)
    assert not rep.ok and rep.complete is False and "artifacts" in rep.lacking_coverage


@case
def a_failing_behaviour_case_does_not_cover_its_capability():
    rep = make_report([CaseResult("R4 cancel", "cancel", "fail", "x", ("cancel",)),
                       CaseResult("R1 start", "start", "pass", "x", ("start",)),
                       CaseResult("R5 timeout", "timeout", "not_exercised", "x", ("timeout",))],
                      ("start", "cancel", "timeout"))
    assert rep.complete is False and rep.lacking_coverage == ("cancel", "timeout")
    assert not rep.ok


@case
def completeness_is_not_assessed_by_the_prompt_suite():
    rep = run_prompt_suite(str(DECLS / "codex.prompt.json"), str(ROOT))
    assert rep.complete is None and "coverage:" not in format_report(rep)



if __name__ == "__main__":
    wanted = sys.argv[1:]
    todo = [c for c in CASES if not wanted or c.__name__ in wanted]
    if wanted and len(todo) != len(wanted):
        sys.exit(f"unknown case(s): {sorted(set(wanted) - {c.__name__ for c in CASES})}")
    failed = 0
    for fn in todo:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - a test reports every failure
            failed += 1
            print(f"FAIL {fn.__name__}: {type(exc).__name__}: {exc}")
        else:
            print(f"ok   {fn.__name__}")
    print(f"\n{len(todo) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
