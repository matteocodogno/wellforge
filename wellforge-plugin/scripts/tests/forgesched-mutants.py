#!/usr/bin/env python3
"""Mutation check for WF-009 T8 (specs/20261211-headless-runner plan §11, §17 R4a, R9): the retry policy
(`policy.retry_eligible`, `policy.budget_allows`), the approval-binding checks in `request.decide`, the gateway's role
check (`request.check_role`), the footprint glob check (`policy.globs_overlap`) and the delivery's security checks (the
`.claude` guard, the `.forge` case refusal, `scan_tree`, wsinit's URL quoting; suite forgesched-delivery) must be load-bearing -
break one and a suite fails.

Not a `*.test.py` (the CI/check-all globs do not run it: it re-runs the suites per mutant). Run it by hand when one
of those guards changes:

    uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgesched-mutants.py [-j N] [-k substring[,substring...]]

Same protocol as forgerun-v3-mutants.py: a copy of `scripts/` and `config/` per mutant, ONE source mutation,
the covering suite run (forgesched-policy). KILLED when it exits non-zero (or times out), SURVIVED when it passes,
INVALID when the mutation no longer applies or the file no longer compiles. A survivor must be listed in EQUIVALENT
with the reason; any other survivor, or any invalid mutant, makes the run exit 1.
"""
import concurrent.futures
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
PLUGIN = os.path.dirname(SCRIPTS)

MAIN = ["forgesched-policy.test.py"]
BASELINE = MAIN + ["forgesched-delivery.test.py", "native-gate-history.test.py"]   # every suite a mutant below runs
TIMEOUT = 240

# survivors that change no observable behavior, with the reason
EQUIVALENT = {
    "hist:complete-stays-depth-1": "a complete-history fetch made at depth 1 is then deepened from the same source (the boundary "
                                   "it leaves is a gap): same refs, same complete history, one more round trip",
}


class Mutant:
    def __init__(self, mid, rel, fn, suites=None):
        self.id, self.rel, self.fn, self.suites = mid, rel, fn, suites or MAIN


MUTANTS = []


def add(mid, rel, old, new, nth=None, suites=None):
    """Replace `old` by `new` in `rel`: the only occurrence, or the `nth` (0-based)."""
    def fn(text):
        n = text.count(old)
        if n == 0 or (nth is not None and nth >= n):
            raise AssertionError("mutant %s: %r not found (%d occurrence(s))" % (mid, old[:70], n))
        if nth is None:
            if n != 1:
                raise AssertionError("mutant %s: %r occurs %d times; pass nth" % (mid, old[:70], n))
            return text.replace(old, new)
        parts = text.split(old)
        return old.join(parts[:nth + 1]) + new + old.join(parts[nth + 1:])
    MUTANTS.append(Mutant(mid, rel, fn, suites))


POL, REQ, SUP = "forgesched/policy.py", "forgesched/request.py", "forgesched/supervisor.py"


def build():
    # ── retry_eligible: every condition, the class sets, the order ────────────────────────────────
    add("retry:never-class-dropped", POL, "    if retry_class in NEVER_RETRY_CLASSES:\n        return False, \"class_never_retried:%s\" % retry_class\n", "")
    add("retry:never-class-set-missing-policy", POL, '"harness_unavailable",\n                                 "policy_violation", ', '"harness_unavailable",\n                                 ')
    add("retry:retryable-check-dropped", POL, "    if retry_class not in RETRYABLE_CLASSES:\n", "    if False:\n")
    add("retry:retryable-set-missing-timeout", POL, 'RETRYABLE_CLASSES = frozenset({"harness_transient", "worker_failed_verified", "timeout_verified"})',
        'RETRYABLE_CLASSES = frozenset({"harness_transient", "worker_failed_verified"})')
    add("retry:retryable-set-plus-resume", POL, 'RETRYABLE_CLASSES = frozenset({"harness_transient", ', 'RETRYABLE_CLASSES = frozenset({"resume_failed", "harness_transient", ')
    add("retry:allowed-classes-ignored", POL, "    if allowed_classes is not None and retry_class not in allowed_classes:\n", "    if False:\n")
    add("retry:allowed-empty-means-all", POL, "    if allowed_classes is not None and retry_class not in allowed_classes:\n",
        "    if allowed_classes and retry_class not in allowed_classes:\n")
    add("retry:terminal-check-dropped", POL, "    if attempt_state not in TERMINAL_ATTEMPTS:\n", "    if False:\n")
    add("retry:running-counts-terminal", POL, 'TERMINAL_ATTEMPTS = frozenset({"succeeded", ', 'TERMINAL_ATTEMPTS = frozenset({"running", "succeeded", ')
    add("retry:reconcile-record-ignored", POL, "    if attempt_state in LOST_ATTEMPTS and not reconciled:\n", "    if False:\n")
    add("retry:abandoned-needs-no-record", POL, 'LOST_ATTEMPTS = frozenset({"lost", "abandoned"})', 'LOST_ATTEMPTS = frozenset({"lost"})')
    add("retry:unsettled-effect-ignored", POL, "        if state in UNSETTLED_EFFECTS:\n", "        if False:\n")
    add("retry:unknown-effect-settled", POL, 'UNSETTLED_EFFECTS = frozenset({"intended", "unknown"})', 'UNSETTLED_EFFECTS = frozenset({"intended"})')
    add("retry:repeatable-ignored", POL, "        if state == \"done\" and (e or {}).get(\"repeatable\") is not True:\n", "        if False:\n")
    add("retry:repeatable-truthy", POL, "(e or {}).get(\"repeatable\") is not True:", "not (e or {}).get(\"repeatable\"):")
    add("retry:repeatable-missing-ok", POL, "(e or {}).get(\"repeatable\") is not True:", "(e or {}).get(\"repeatable\") is False:")
    add("retry:scope-ignored", POL, "    if effect_scope != \"workspace\" and reached_running:\n", "    if False:\n")
    add("retry:scope-running-ignored", POL, "    if effect_scope != \"workspace\" and reached_running:\n", "    if effect_scope != \"workspace\":\n")
    add("retry:scope-or", POL, "    if effect_scope != \"workspace\" and reached_running:\n", "    if effect_scope != \"workspace\" or not reached_running:\n")
    add("retry:attempts-off-by-one", POL, "or not isinstance(max_attempts, int) or attempts >= max_attempts:", "or not isinstance(max_attempts, int) or attempts > max_attempts:")
    add("retry:attempts-bool-accepted", POL, "    if isinstance(attempts, bool) or not isinstance(attempts, int) or isinstance(max_attempts, bool) \\\n",
        "    if not isinstance(attempts, int) or isinstance(max_attempts, bool) \\\n")
    add("retry:budget-ignored", POL, "    if not budget_allows(remaining_budget, min_attempt_budget):\n", "    if False:\n")
    add("retry:effects-before-class", POL, "    if retry_class in NEVER_RETRY_CLASSES:\n",
        "    if any((e or {}).get(\"state\") in UNSETTLED_EFFECTS for e in effects or ()):\n        return False, \"effect_unsettled:%s\" % [e for e in effects if e.get(\"state\") in UNSETTLED_EFFECTS][0].get(\"effect_id\")\n    if retry_class in NEVER_RETRY_CLASSES:\n")
    add("retry:default-hook-says-yes", POL, '    return False, "retry_context_unavailable"', '    return True, "retry_context_unavailable"')
    # ── D-RETRY-1: a pre-launch failure is a refusal of any class, never retried; the refusal evidence is kept ──
    PRE = '    return "cleanup" in (res or {}) and not (res or {}).get("exit")\n'
    add("prelaunch:policy-excluded-again", SUP, PRE,
        '    return ("cleanup" in (res or {}) and not (res or {}).get("exit")\n            and refusal_class(((res or {}).get("error") or {}).get("code")) != "policy_violation")\n')
    add("prelaunch:code-required", SUP, PRE,
        '    return "cleanup" in (res or {}) and not (res or {}).get("exit") and bool(((res or {}).get("error") or {}).get("code"))\n')
    add("prelaunch:never-a-refusal", SUP, PRE, '    return False\n')
    add("prelaunch:cleanup-not-required", SUP, PRE, '    return not (res or {}).get("exit")\n')
    add("prelaunch:blocking-ignored", SUP, 'if status == "failed" and (res or {}).get("blocking") == [] and _pre_launch_refusal(res):',
        'if status == "failed" and _pre_launch_refusal(res):')
    add("prelaunch:unknown-code-is-harness-transient", SUP, '        return "harness_unavailable"\n    return "policy_violation"\n',
        '        return "harness_unavailable"\n    return "harness_transient"\n')
    add("prelaunch:unknown-code-is-worker-failure", SUP, '        return "harness_unavailable"\n    return "policy_violation"\n',
        '        return "harness_unavailable"\n    return "worker_failed_verified"\n')
    add("prelaunch:refusal-code-dropped-from-evidence", SUP, 'extra={"refusal_code": code, "message": (message or "")[:300]}',
        'extra={"message": (message or "")[:300]}')
    add("prelaunch:refusal-message-dropped-from-evidence", SUP, 'extra={"refusal_code": code, "message": (message or "")[:300]}',
        'extra={"refusal_code": code}')
    add("prelaunch:refused-marked-launched", SUP, 'harness="refused", delivery="discarded", launched=False,', 'harness="refused", delivery="discarded", launched=True,')
    add("prelaunch:policy-class-name-passthrough-dropped", SUP, '"authorization_refused",\n                               "policy_violation") else refusal_class(code)',
        '"authorization_refused") else "worker_failed_verified"')
    # ── AC-5.1: the submit-time envelope check against WF-008A's matrix ─────────────────────────────
    CALL = '    check_envelope(node_profile if node_profile is not None else _node_profile(cfg), req["envelope"],\n                   [s["kind"] for s in built.specs.values()])\n'
    add("envelope:check-not-called", REQ, CALL, "")
    EGATE = '    if req["envelope"]["network_policy"] == EGRESS_POLICY:\n        check_egress_capability(cfg, req["envelope"])\n'
    add("envelope:after-readiness", REQ, CALL + EGATE + "    try:\n        ready = adapter.readiness(None)\n",
        EGATE + "    try:\n        ready = adapter.readiness(None)\n" )
    add("envelope:unavailable-accepted", REQ, "            if c.status != wp.UNAVAILABLE:\n                continue\n",
        "            continue\n")
    add("envelope:no-attempt-network", REQ, '        requested = attempt_network(kind, backend, policy)["requested"]',
        '        requested = "none" if kind == "gate" else policy')
    add("envelope:workload-only", REQ, '        requested = attempt_network(kind, backend, policy)["requested"]',
        '        requested = attempt_network("gate", backend, policy)["requested"]')
    add("envelope:all-kinds-launch", REQ, "for k in kinds if k in LAUNCHING_KINDS", "for k in kinds")
    add("envelope:unknown-profile-accepted", REQ, '        except ValueError:\n            code = "capability_unavailable"       # an unknown node profile is never permissive\n',
        '        except ValueError:\n            continue\n')
    add("envelope:own-code", REQ, "        raise SchedError(ENVELOPE_REFUSAL, ", "        raise SchedError(code, ", nth=0)
    add("envelope:wf008a-code-dropped", REQ, 'reason="envelope_unsupported", refusal_code=code,', 'reason="envelope_unsupported",')
    add("envelope:node-profile-assumed", REQ, '    except Exception as e:  # noqa: BLE001 - no readable node: nothing can be checked, so nothing is accepted\n        raise SchedError(',
        '    except Exception as e:  # noqa: BLE001 - no readable node: nothing can be checked, so nothing is accepted\n        return "trusted_development"\n        raise SchedError(')
    # ── D-NATCONT-1: native on the container backend refused at submit, first ──────────────────────
    NC = "    # 1b. D-NATCONT-1: a native request the envelope's backend cannot verify, before anything else is touched\n    check_native_history(req, cfg)\n"
    add("natcont:check-not-called", REQ, NC, "")
    def _after_fetch(text):     # the same check, moved after the base fetch and the spec read (late: resources touched)
        assert text.count(NC) == 1 and text.count("    # 5. the plan: ") == 1
        return text.replace(NC, "").replace("    # 5. the plan: ", "    check_native_history(req, cfg)\n    # 5. the plan: ")
    MUTANTS.append(Mutant("natcont:after-base-fetch", REQ, _after_fetch))
    add("natcont:container-unsupported", REQ, 'NATIVE_HISTORY_BACKENDS = ("host", "container")', 'NATIVE_HISTORY_BACKENDS = ("host",)')
    add("natcont:verifier-not-required", REQ, '        why = native_history_verifier(cfg)\n', '        why = None\n')
    add("natcont:verifier-any-image", REQ, '    if img.get("image_id") != pub["image_id"]:\n', '    if not img.get("image_id"):\n')
    add("natcont:unpublished-accepted", REQ, '        return "history_verifier_unpublished"\n', '        return None\n')
    add("natcont:own-code", REQ, '        raise SchedError("verification_unavailable",\n                         "the native profile cannot',
        '        raise SchedError("harness_unavailable",\n                         "the native profile cannot')
    add("natcont:reason-dropped", REQ, '{"stage": "submit", "reason": "native_history_unavailable", "profile": "native",',
        '{"stage": "submit", "profile": "native",')
    # with both backends supported, "full refused too" means refusing full on container
    add("natcont:full-refused-too", REQ, '    if req["profile"] == "native" and (backend not in NATIVE_HISTORY_BACKENDS or why):',
        '    if backend not in ("host",) or why:')
    # ── budget_allows ─────────────────────────────────────────────────────────────────────────────
    add("budget:boundary", POL, "        if left < (minimum.get(dim) or 0):\n", "        if left <= (minimum.get(dim) or 0):\n")
    add("budget:bool-accepted", POL, "        if isinstance(left, bool) or not isinstance(left, (int, float)):\n", "        if not isinstance(left, (int, float)):\n")
    add("budget:malformed-ignored", POL, "        if isinstance(left, bool) or not isinstance(left, (int, float)):\n            return False\n",
        "        if isinstance(left, bool) or not isinstance(left, (int, float)):\n            continue\n")
    add("budget:seconds-ignored", POL, 'BUDGET_DIMENSIONS = ("cost_usd", "tokens", "seconds")', 'BUDGET_DIMENSIONS = ("cost_usd", "tokens")')
    # ── request.decide: the approval binding ─────────────────────────────────────────────────────
    add("decide:role-check-dropped", REQ, "        check_role(cfg, caller_uid, command)\n        missing = ", "        missing = ")
    add("decide:missing-fields-ignored", REQ, "        if missing:\n            raise _invalid(\"args\", \"missing field(s) %s\" % \", \".join(missing), missing=missing)\n", "", nth=None)
    add("decide:digest-pattern-dropped", REQ, '            _str(a[k], k, pattern=_HEX64, max_len=64)', '            _str(a[k], k, max_len=64)')
    add("decide:scope-digest-unchecked", REQ, '        for k in ("request_sha256", "scope_sha256"):\n            _str(a[k], k, pattern=_HEX64',
        '        for k in ("request_sha256",):\n            _str(a[k], k, pattern=_HEX64')
    add("decide:revision-pattern-dropped", REQ, '        _str(a["revision"], "revision", pattern=_FULL_SHA, max_len=64)', '        _str(a["revision"], "revision", max_len=64)')
    add("args:request-id-pattern-dropped", REQ, '        _str(args["request_id"], "request_id", pattern=_RID, max_len=128)', '        _str(args["request_id"], "request_id", max_len=128)')
    add("args:request-id-not-checked", REQ, '    if "request_id" in args:          # a journal key', '    if False:          # a journal key')
    add("decide:command-inverted", REQ, '    command = "approve" if decision == "granted" else "reject"', '    command = "reject" if decision == "granted" else "approve"')
    add("decide:decider-not-caller", REQ, "revision=a[\"revision\"], decision=decision, decided_by_uid=caller_uid)", "revision=a[\"revision\"], decision=decision, decided_by_uid=0)")
    add("decide:gate-not-bound", REQ, "request_sha256=a[\"request_sha256\"], gate=a[\"gate\"], scope_sha256=a[\"scope_sha256\"],\n                                  revision=a[\"revision\"], decision=decision",
        "request_sha256=a[\"request_sha256\"], gate=\"spec-approval\", scope_sha256=a[\"scope_sha256\"],\n                                  revision=a[\"revision\"], decision=decision")
    add("decide:shaping-fields-allowed", REQ, "    shaping = sorted(k for k in args if k in SCOPE_FIELDS)\n", "    shaping = []\n")
    add("decide:unknown-fields-allowed", REQ, "    unknown = sorted(set(args) - set(COMMAND_FIELDS[command]))\n", "    unknown = []\n")
    # ── check_role ────────────────────────────────────────────────────────────────────────────────
    add("role:unknown-uid-allowed", REQ, "    roles = cfg.roles_of(uid)\n    if roles is None:\n", "    roles = cfg.roles_of(uid) or ()\n    if False:\n")
    add("role:extra-ignored", REQ, "    need = [r for r in ((ROLE_OF.get(command),) + tuple(extra)) if r]", "    need = [r for r in (ROLE_OF.get(command),) if r]")
    add("role:lacking-ignored", REQ, "    if lacking:\n        raise SchedError(\"role_refused\"", "    if False:\n        raise SchedError(\"role_refused\"")
    add("role:approve-by-operator", REQ, '"approve": "approver", "reject": "approver"', '"approve": "operator", "reject": "approver"')
    add("role:reject-by-operator", REQ, '"approve": "approver", "reject": "approver"', '"approve": "approver", "reject": "operator"')
    add("role:cancel-by-anyone", REQ, '"cancel": "operator", "reconcile"', '"cancel": None, "reconcile"')
    add("role:any-role-enough", REQ, "    lacking = [r for r in need if r not in roles]", "    lacking = [r for r in need if not roles]")
    # ── the delivery's security checks (security fix round 1: .claude, .forge case, scan_tree, wsinit's URL) ──
    DEL, DELS = "forgesched/delivery.py", ["forgesched-delivery.test.py"]
    add("delivery:claude-check-skipped", DEL, "        self._check_claude(scratch, g, tree, input_sha)\n", "", suites=DELS)
    add("delivery:claude-compare-case-sensitive", DEL, 'if n.decode("utf-8", "surrogateescape").casefold() == ".claude"',
        'if n.decode("utf-8", "surrogateescape") == ".claude"', suites=DELS)
    add("delivery:claude-only-added", DEL, "        changed = claude(tree) ^ claude(input_sha + \"^{tree}\")", "        changed = claude(tree) - claude(input_sha + \"^{tree}\")", suites=DELS)
    add("delivery:scan-skipped-at-finish", DEL, "        self._scan(scratch, g, tree)\n", "", suites=DELS)
    add("delivery:scan-skipped-at-publish", DEL, "            self._scan(s, self.path, sha)", "            pass", suites=DELS)
    add("delivery:forge-case-walk-dropped", DEL, 'if not rel and name.casefold() == ".forge":', "if False:", suites=DELS)
    add("delivery:forge-case-import-dropped", DEL, 'e[3].decode("utf-8", "surrogateescape").casefold() == ".forge":', "False:", suites=DELS)
    add("wsinit:url-unquoted", "forgesched/wsinit.py", '    return "file://" + "".join(out)', '    return "file://" + path', suites=DELS)
    # ── globs_overlap ─────────────────────────────────────────────────────────────────────────────
    add("glob:all-to-any", POL, "    return all(x == y for x, y in zip(pa, pb))", "    return any(x == y for x, y in zip(pa, pb))")
    add("glob:unusable-is-disjoint", POL, "    if pa is None or pb is None:\n        return True\n    return all", "    if pa is None or pb is None:\n        return False\n    return all")
    add("glob:no-casefold", POL, "        out.append(s.casefold())", "        out.append(s)")
    add("glob:dotdot-usable", POL, "    if not segs or \"..\" in segs:\n", "    if not segs:\n")
    add("glob:absolute-usable", POL, "    if g.startswith(\"/\"):\n        return None\n", "")
    add("glob:question-not-meta", POL, 'GLOB_META = frozenset("*?[]{}")', 'GLOB_META = frozenset("*[]{}")')
    add("glob:brace-not-meta", POL, 'GLOB_META = frozenset("*?[]{}")', 'GLOB_META = frozenset("*?[]")')
    add("glob:no-dot-strip", POL, "    while g.startswith(\"./\"):\n        g = g[2:]\n", "")
    add("glob:empty-segments-kept", POL, "    segs = [s for s in g.split(\"/\") if s not in (\"\", \".\")]", "    segs = g.split(\"/\")")
    add("glob:backslash-kept", POL, "    g = glob.replace(\"\\\\\", \"/\")", "    g = glob")
    add("glob:nul-usable", POL, "    if not isinstance(glob, str) or not glob or \"\\0\" in glob:", "    if not isinstance(glob, str) or not glob:")
    # ── the network of a gate attempt (D-NET-1, plan §6): decided from the task kind, never inherited, never over-claimed ──
    add("net:gate-inherits-workload-policy", SUP, '"network_policy": net["requested"],',
        '"network_policy": info.get("network_policy") or env.get("network_policy", "none"),')
    add("net:gate-treated-as-workload", SUP, '    if kind != "gate":\n        policy = adapter_policy or envelope_policy', '    if True:\n        policy = adapter_policy or envelope_policy')
    add("net:adapter-may-widen-gate", SUP, "    if network_isolated(backend, GATE_NETWORK):\n        policy = GATE_NETWORK",
        "    if network_isolated(backend, GATE_NETWORK):\n        policy = adapter_policy or GATE_NETWORK")
    add("net:gate-wants-envelope-policy", SUP, 'GATE_NETWORK = "none"      #', 'GATE_NETWORK = "unrestricted"      #')
    add("net:non-enforcing-backend-always-unrestricted", SUP, '        policy = "unrestricted" if envelope_policy == "unrestricted" else GATE_NETWORK',
        '        policy = "unrestricted"')
    add("net:isolation-claimed-without-enforcement", SUP, '.get("no_outbound_network", "N")).startswith("E"))',
        '.get("no_outbound_network", "N")).startswith(("E", "N")))')
    add("net:isolation-claimed-for-unknown-column", SUP, '.get("no_outbound_network", "N")).startswith("E"))',
        '.get("no_outbound_network", "E")).startswith("E"))')
    # ── D-UMASK-1: runner-owned state owner-only whatever the operator's umask; unsafe state refused, never repaired ──
    PS, PSS, FS = "forgesched/privstate.py", ["forgesched-privstate.test.py"], "forge-sched.py"
    add("umask:repo-init-inherits", FS, ', env=env, umask=PS.PRIVATE_UMASK)', ', env=env)', suites=PSS)
    add("umask:wellforge-dir-not-precreated", FS, '    PS.mkdir_private(os.path.join(path, "wellforge"))\n', "", suites=PSS)
    add("umask:runrepo-git-inherits", DEL, "start_new_session=True, umask=privstate.PRIVATE_UMASK)", "start_new_session=True)", suites=PSS)
    add("umask:private-umask-permissive", PS, "PRIVATE_UMASK = 0o077", "PRIVATE_UMASK = 0o002", suites=PSS)
    add("umask:mkdir-mode-open", PS, "        os.mkdir(path, 0o700)", "        os.mkdir(path, 0o777)", suites=PSS)
    add("umask:gate-runner-inherits", SUP, "timeout=1800, umask=privstate.PRIVATE_UMASK,", "timeout=1800,", suites=PSS)
    add("state:group-write-allowed", PS, "UNSAFE_BITS = 0o022", "UNSAFE_BITS = 0o002", suites=PSS)
    add("state:other-write-allowed", PS, "UNSAFE_BITS = 0o022", "UNSAFE_BITS = 0o020", suites=PSS)
    add("state:owner-unchecked", PS, "    if st.st_uid != euid:\n", "    if False:\n", suites=PSS)
    add("state:repo-not-walked", PS, 'WALKED = ("repo.git", "tmp", "runs")', 'WALKED = ("tmp", "runs")', suites=PSS)
    add("state:walk-bound-ignored", PS, "                if seen > max_entries:\n", "                if False:\n", suites=PSS)
    add("state:harness-dirs-unjudged", PS, "                    one(os.path.join(p, sub))\n", "                    pass\n", suites=PSS)
    add("state:serve-check-dropped", FS, "        check_private_state(state)        #", "        pass        #", suites=PSS)
    add("state:doctor-check-dropped", FS, "          lambda: check_private_state(state) or \"ok\")", "          lambda: \"ok\")", suites=PSS)
    add("state:repaired-not-refused", FS, '    if count:\n        raise SchedError("state_unsafe"',
        '    for f in findings:\n        os.chmod(os.path.join(state, f["path"]), 0o700)\n    if False:\n        raise SchedError("state_unsafe"', suites=PSS)
    # ── D-SHALLOW-1: the native profile's base carries its whole ancestry; truncated history is refused, never judged ──
    NG, FST, HIS = "native-gate.py", "forge-state.py", ["native-gate-history.test.py"]
    add("hist:complete-stays-depth-1", DEL, '            depth = None\n        elif depth is not None and',
        '            depth = 1\n        elif depth is not None and', suites=DELS)
    add("hist:boundary-not-deepened", DEL, '                if gap and os.path.lexists(os.path.join(self.path, "shallow")):',
        '                if False:', suites=DELS)
    add("hist:depth-refetches-present", DEL, "depth=None if present else depth, reason=\"base_unreachable\"",
        "depth=depth, reason=\"base_unreachable\"", suites=DELS)
    add("hist:present-trusts-repo-git", DEL, "            if rc != 0:\n                raise _refuse(\"base_unreachable\", \"the repository does not",
        "            if False:\n                raise _refuse(\"base_unreachable\", \"the repository does not", suites=DELS)
    add("hist:source-boundary-ignored", DEL, "                if self._source_cut(s, common, sha):", "                if False:", suites=DELS)
    add("hist:runrepo-gap-ignores-shallow", DEL, '        return "%d shallow boundary commit(s) in its ancestry" % len(cut) if cut else None',
        "        return None", suites=DELS)
    add("hist:runrepo-gap-ignores-missing", DEL, '            return "an object of its ancestry is missing"', "            listed = b\"\"", suites=DELS)
    add("hist:gap-not-refused", DEL, "                if gap:\n                    shallow_src", "                if False:\n                    shallow_src",
        suites=DELS)
    add("hist:rejected-shallow-ref-unreachable", DEL, '                if history == "complete" and os.path.lexists(os.path.join(common, "shallow")):\n'
        '                    # git rejects', '                if False:\n                    # git rejects', suites=DELS)
    add("hist:assessment-ignores-gap", FST, '    out["history"] = history_gap(root, at or "HEAD")', '    out["history"] = None', suites=HIS)
    add("hist:gap-ignores-shallow", FST, '    if (_git(root, "rev-parse", "--is-shallow-repository") or "").strip() == "true":',
        "    if False:", suites=HIS)
    add("hist:gap-ignores-partial-clone", FST, "    if promisor or (pack_dir and", "    if False and (pack_dir and", suites=HIS)
    add("hist:predates-on-truncated-history", FST, "if base_ok and not out[\"history\"] else []", "if base_ok else []", suites=HIS)
    add("hist:done-gate-ignores-gap", FST, '    if assessment.get("history"):\n        fails.append', '    if False:\n        fails.append',
        suites=HIS)
    add("hist:prepare-ignores-gap", NG, '    if a.get("history"):\n        # truncated history', '    if False:\n        # truncated history',
        suites=HIS)
    add("hist:verify-runs-checks-on-gap", NG, '    if a.get("history"):\n        stop.append', '    if False:\n        stop.append', suites=HIS)


def run_suite(tree, suite):
    env = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
    env["PYTHONDONTWRITEBYTECODE"] = "1"  # mutants must not leave bytecode behind or reuse another's
    try:
        r = subprocess.run([sys.executable, os.path.join(tree, "scripts", "tests", suite)], cwd=tree,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, timeout=TIMEOUT)
        return r.returncode, r.stdout
    except subprocess.TimeoutExpired:
        return 124, "timeout"


def run_one(template, tmp, idx, mutant):
    tree = os.path.join(tmp, "m%d" % idx)
    shutil.copytree(template, tree)
    path = os.path.join(tree, "scripts", mutant.rel)
    with open(path, encoding="utf-8") as f:
        text = f.read()
    try:
        mutated = mutant.fn(text)
    except AssertionError as exc:  # a stale mutation spec is reported, never silently skipped
        shutil.rmtree(tree, ignore_errors=True)
        return mutant, "invalid", str(exc)
    if mutated == text:
        return mutant, "invalid", "mutation changed nothing"
    with open(path, "w", encoding="utf-8") as f:
        f.write(mutated)
    try:
        compile(mutated, path, "exec")
    except SyntaxError as exc:
        shutil.rmtree(tree, ignore_errors=True)
        return mutant, "invalid", str(exc)[:200]
    verdict, why = "survived", ""
    for suite in mutant.suites:
        rc, out = run_suite(tree, suite)
        if rc != 0:
            verdict, why = "killed", "%s (exit %d)" % (suite, rc)
            break
    shutil.rmtree(tree, ignore_errors=True)
    return mutant, verdict, why


def main(argv):
    jobs, only = 4, None
    if "-j" in argv:
        jobs = int(argv[argv.index("-j") + 1])
    if "-k" in argv:
        only = argv[argv.index("-k") + 1]
    build()
    muts = [m for m in MUTANTS if only is None or any(k in m.id for k in only.split(","))]
    tmp = tempfile.mkdtemp(prefix="forgesched-mutants-")
    template = os.path.join(tmp, "template")
    shutil.copytree(SCRIPTS, os.path.join(template, "scripts"), ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(os.path.join(PLUGIN, "config"), os.path.join(template, "config"))      # forge-state reads several
    if os.path.isdir(os.path.join(PLUGIN, ".claude-plugin")):
        shutil.copytree(os.path.join(PLUGIN, ".claude-plugin"), os.path.join(template, ".claude-plugin"))
    # forgesched-delivery's S1 compares the subject regex with gates/scripts/check-commit-msg.py at the repository root, which is
    # the trees' parent here: without it every delivery mutant was "killed" by S1's FileNotFoundError, whatever it mutated
    os.makedirs(os.path.join(tmp, "gates", "scripts"))
    shutil.copy2(os.path.join(os.path.dirname(PLUGIN), "gates", "scripts", "check-commit-msg.py"), os.path.join(tmp, "gates", "scripts"))
    base = [run_suite(template, s) for s in BASELINE]
    if any(rc != 0 for rc, _ in base):
        print("the unmutated tree fails its own suites:\n" + "\n".join(out[-600:] for rc, out in base if rc))
        shutil.rmtree(tmp, ignore_errors=True)
        return 2
    print("baseline green; %d mutants, %d workers" % (len(muts), jobs))
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        futs = [pool.submit(run_one, template, tmp, i, m) for i, m in enumerate(muts)]
        for f in concurrent.futures.as_completed(futs):
            m, verdict, why = f.result()
            results.append((m, verdict, why))
            print("%-9s %s%s" % (verdict.upper(), m.id, "  <- %s" % why if verdict != "killed" else ""), flush=True)
    shutil.rmtree(tmp, ignore_errors=True)
    killed = [r for r in results if r[1] == "killed"]
    survived = [r for r in results if r[1] == "survived"]
    invalid = [r for r in results if r[1] == "invalid"]
    unexplained = [r for r in survived if r[0].id not in EQUIVALENT]
    print("\nmutants: %d  killed: %d  survived: %d (documented equivalent: %d)  invalid: %d"
          % (len(results), len(killed), len(survived), len(survived) - len(unexplained), len(invalid)))
    for m, _, _ in survived:
        print("  %s %s" % ("EQUIVALENT" if m.id in EQUIVALENT else "SURVIVOR  ", m.id), EQUIVALENT.get(m.id, ""))
    for m, _, why in invalid:
        print("  INVALID    %s: %s" % (m.id, why))
    return 1 if unexplained or invalid else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
