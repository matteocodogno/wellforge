#!/usr/bin/env python3
"""Mutation check for WF-008 T2: every trigger, every gate and every revalidation rule of schema v2
must be load-bearing - break it and a suite fails (plan.md 13/14, "mutants of each trigger and gate
are killed").

Not a `*.test.py` (the CI/check-all globs do not run it: it re-runs three suites per mutant and takes
minutes). Run it by hand when the guards change:

    uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-obligations-mutants.py [-j N] [-k substring[,substring...]]

It copies `scripts/` and `config/workflows/` to a temp tree, applies ONE source mutation per run,
and runs the suites that cover it (default: forgerun-obligations, -obligations-api, -v1client). A
mutant is KILLED when any suite exits non-zero (or times out), SURVIVED when all pass, INVALID when
the mutated file no longer compiles (reported, never counted as a kill). A survivor must be listed in
EQUIVALENT with the reason it changes no behavior; any other survivor is a hole in the tests and the
run exits 1.
"""
import concurrent.futures
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
PLUGIN = os.path.dirname(SCRIPTS)
sys.path.insert(0, SCRIPTS)

MAIN = ["forgerun-obligations.test.py", "forgerun-obligations-api.test.py", "forgerun-v1client.test.py"]
TIMEOUT = 240

# survivors that change no observable behavior, with the reason
EQUIVALENT = {
    "ob_ever_held:object_id-half": "'object_id set => ever_held = 1' is implied by ob_object_id (an id is only set towards "
                                   "held, or released with ever_held = 1) and ob_held_ever_held; kept as stated in plan 7.3",
    "ob_object_id:released-without-ever-held": "an id set towards released with ever_held 0 is also refused by ob_ever_held",
    "graph:held->quarantined": "a held row always has ever_held 1 (ob_held_ever_held) and quarantined needs 0 (ob_quarantined): "
                               "the pair is unreachable whatever the graph says",
    "observe:ob_check-removed": "lifecycle.ob_check duplicates the schema's graph trigger; _target only names legal targets, so "
                                "the API-side check can never fire (defense in depth, plan 7.3)",
    "retire:ob_check-removed": "same: retire_runtime only moves non-terminal rows to retired, always a legal pair",
    "api-gate:recover-removed": "behind recover's compare-and-set, which refuses any obligation that appeared since the scan "
                                "(its mutant recover:cas-obligations-dropped is killed); the trigger is the last backstop",
    "recover:ready-defense-removed": "same: unreachable behind the compare-and-set",
    "stale:finding_inapplicable#1": "dead branch: after held/open/unknown/quarantined every non-terminal state of `removed` "
                                    "is handled and terminal rows are rejected earlier (obligation_terminal)",
    "stale:finding_unknown#1": "dead branch: _finding rejects every name outside FINDINGS before _target runs",
    "stale:revision_changed#1": "unreachable under BEGIN IMMEDIATE: the row cannot change between the read and the UPDATE",
    "stale:guard_mismatch#1": "the guarded row of a tombstone is always in the tombstone's own attempt (ob_insert_tombstone) and "
                              "cannot be deleted: reachable only by a schema tamper the contract check already refuses; kept so a "
                              "forged row cannot turn into a TypeError",
}


class Mutant:
    def __init__(self, mid, rel, fn, suites=None):
        self.id, self.rel, self.fn, self.suites = mid, rel, fn, suites or MAIN


MUTANTS = []


def add(mid, rel, old, new, nth=None, suites=None):
    """Replace `old` by `new` in `rel`: every occurrence, or only the `nth` (0-based)."""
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


def add_fn(mid, rel, fn, suites=None):
    MUTANTS.append(Mutant(mid, rel, fn, suites))


MIG, OBL, STO, REC, REP, LIF = ("forgerun/migrations.py", "forgerun/obligations.py", "forgerun/store.py",
                                "forgerun/recovery.py", "forgerun/replay.py", "forgerun/lifecycle.py")


def build():
    from forgerun import migrations
    # 1. every trigger switched off (its WHEN becomes false)
    for typ, name in migrations.V2_OBJECTS:
        if typ == "trigger":
            add("trigger-off:" + name, MIG,
                '    return Guard("CREATE TRIGGER %s BEFORE %s ON %s WHEN %s BEGIN SELECT RAISE(ABORT, \'%s/%s\'); END"',
                '    if name == "%s":\n        when = "0"\n' % name +
                '    return Guard("CREATE TRIGGER %s BEFORE %s ON %s WHEN %s BEGIN SELECT RAISE(ABORT, \'%s/%s\'); END"')
    # 2. weakened conditions
    add("ob_revision:skip-ahead", MIG, '"NEW.revision IS NOT OLD.revision + 1"', '"NEW.revision < OLD.revision + 1"')
    for col in ("obligation_id", "run_id", "task_id", "attempt_id", "node_id", "runtime_id", "daemon_id",
                "endpoint", "kind", "role", "name", "nonce", "guards", "opened_at"):
        def drop_col(text, col=col):
            m = re.search(r"_IDENTITY = \((.*?)\)\n", text, re.S)
            assert m and ('"%s"' % col) in m.group(1)
            body = m.group(1).replace('"%s", ' % col, "").replace(', "%s"' % col, "")
            return text[:m.start(1)] + body + text[m.end(1):]
        add_fn("ob_identity:%s-mutable" % col, MIG, drop_col)
    add("ob_object_id:change-allowed", MIG, "AND NOT (OLD.object_id IS NULL AND NEW.object_id IS NOT NULL ",
        "AND NOT (NEW.object_id IS NOT NULL ")
    add("ob_object_id:any-target", MIG, "NEW.state = 'held' OR (NEW.state = 'released' AND NEW.ever_held = 1)",
        "NEW.state IN ('held','released','unknown')")
    add("ob_object_id:released-without-ever-held", MIG, "(NEW.state = 'released' AND NEW.ever_held = 1)",
        "(NEW.state = 'released')")
    add("ob_ever_held:decrease-allowed", MIG,
        '"NEW.ever_held < OLD.ever_held OR (NEW.object_id IS NOT NULL AND NEW.ever_held <> 1)"',
        '"(NEW.object_id IS NOT NULL AND NEW.ever_held <> 1)"')
    add("ob_ever_held:object_id-half", MIG,
        '"NEW.ever_held < OLD.ever_held OR (NEW.object_id IS NOT NULL AND NEW.ever_held <> 1)"',
        '"NEW.ever_held < OLD.ever_held"')
    add("ob_never_created:barrier-only-from-open", MIG,
        "NEW.state = 'never_created' AND NEW.kind = 'volume' AND NEW.barrier_ref IS NULL",
        "NEW.state = 'never_created' AND OLD.state = 'open' AND NEW.kind = 'volume' AND NEW.barrier_ref IS NULL")
    add("ob_never_created_barrier:containers-too", MIG,
        "NEW.state = 'never_created' AND NEW.kind = 'volume' AND NEW.barrier_ref IS NULL",
        "NEW.state = 'never_created' AND NEW.kind <> 'volume' AND NEW.barrier_ref IS NULL")
    add("ob_quarantined:volume-only-dropped", MIG, "NEW.ever_held <> 0 OR NEW.kind <> 'volume'", "NEW.ever_held <> 0")
    add("ob_quarantined:ever_held-dropped", MIG, "NEW.ever_held <> 0 OR NEW.kind <> 'volume'", "NEW.kind <> 'volume'")
    add("ob_barrier_target:any-target", MIG, "NEW.state NOT IN ('never_created','released')", "NEW.state NOT IN ('never_created','released','unknown')")
    for i, (old, new) in enumerate((("NEW.state <> 'open'", "0"), ("NEW.revision <> 0", "0"),
                                    ("OR NEW.object_id IS NOT NULL OR NEW.ever_held <> 0 ", "OR NEW.ever_held <> 0 "),
                                    ("OR NEW.object_id IS NOT NULL OR NEW.ever_held <> 0 ", "OR NEW.object_id IS NOT NULL "),
                                    ("OR NEW.barrier_ref IS NOT NULL", "OR 0"))):
        add("ob_insert_initial:clause%d-dropped" % i, MIG, old, new)
    add("ob_insert_binding:node-dropped", MIG, "AND b.node_id = NEW.node_id ", "")
    add("ob_insert_binding:runtime-dropped", MIG, "AND b.runtime_id = NEW.runtime_id)", ")")
    add("ob_insert_live:task-link-dropped", MIG, "AND a.task_id = NEW.task_id ", "")
    add("ob_insert_live:run-link-dropped", MIG, "AND t.run_id = NEW.run_id ", "")
    add("ob_insert_live:attempt-state-dropped", MIG, "a.state IN ('claimed','running')", "a.state IS NOT NULL")
    add("ob_insert_live:task-state-dropped", MIG, "t.state IN ('claimed','running')", "t.state IS NOT NULL")
    add("ob_insert_live:run-open-dropped", MIG, "AND r.state = 'open')", "AND r.state IS NOT NULL)")
    add("ob_insert_sealed:wrong-code", MIG, '''             "attempt_sealed"),
    _trigger("ob_insert_tombstone"''', '''             _INV),
    _trigger("ob_insert_tombstone"''')
    add("ob_insert_tombstone:seal-dropped", MIG, 'NEW.kind = \'tombstone\' AND (NOT EXISTS (SELECT 1 FROM attempt_seals s "\n             "WHERE s.attempt_id = NEW.attempt_id) OR NOT EXISTS',
        'NEW.kind = \'tombstone\' AND (NOT EXISTS')
    add("ob_insert_tombstone:guard-attempt-dropped", MIG, " AND g.attempt_id = NEW.attempt_id", "")
    # gates
    add("blocking:tombstone-counts", MIG, " AND o.kind <> 'tombstone'\"\n", "\"\n")
    for st in ("open", "held", "unknown"):
        add("blocking:%s-not-blocking" % st, MIG, "o.state IN ('open','held','unknown') AND o.kind", "o.state IN (%s) AND o.kind" %
            ",".join("'%s'" % x for x in ("open", "held", "unknown") if x != st))
    add("retired:never-refuses", MIG, "o.state = 'retired'))", "0))")
    for nth, name in enumerate(("g1_claim_attempt", "g1_claim_task", "g4_ready")):
        add("%s:retired-ignored" % name, MIG, '_blocking_or_retired("task_id", "NEW.task_id")',
            '_blocking("task_id", "NEW.task_id")', nth=nth)
    add("g1_claim_task:noop-transition", MIG, "NEW.state = 'claimed' AND OLD.state IS NOT 'claimed' AND ", "NEW.state = 'claimed' AND ")
    add("g4_ready:noop-transition", MIG, "NEW.state = 'ready' AND OLD.state IS NOT 'ready' AND ", "NEW.state = 'ready' AND ")
    add("g5_close:noop-transition", MIG, "NEW.state = 'closed' AND OLD.state IS NOT 'closed' AND ", "NEW.state = 'closed' AND ")
    add("g2_attempt_end:noop-transition", MIG, "NEW.state IN ('succeeded','failed','cancelled') AND OLD.state IS NOT NEW.state AND \"\n             + _blocking(\"attempt_id\"",
        "NEW.state IN ('succeeded','failed','cancelled') AND \"\n             + _blocking(\"attempt_id\"")
    add("g2_task_end:noop-transition", MIG, "NEW.state IN ('succeeded','failed','cancelled') AND OLD.state IS NOT NEW.state AND \"\n             + _blocking(\"task_id\"",
        "NEW.state IN ('succeeded','failed','cancelled') AND \"\n             + _blocking(\"task_id\"")
    for nth, name in enumerate(("g2_attempt_end", "g2_task_end")):
        for out in ("succeeded", "failed", "cancelled"):
            add("%s:%s-ungated" % (name, out), MIG, "NEW.state IN ('succeeded','failed','cancelled')",
                "NEW.state IN (%s)" % ",".join("'%s'" % x for x in ("succeeded", "failed", "cancelled") if x != out), nth=nth)
    add("g2_attempt_end:task-scope", MIG, '_blocking("attempt_id", "NEW.attempt_id")', '_blocking("task_id", "NEW.task_id")')
    add("g3_lease:token-ungated", MIG, "OLD.lease_holder IS NOT NEW.lease_holder OR OLD.lease_token IS NOT NEW.lease_token",
        "OLD.lease_holder IS NOT NEW.lease_holder")
    add("g3_lease:holder-ungated", MIG, "OLD.lease_holder IS NOT NEW.lease_holder OR OLD.lease_token IS NOT NEW.lease_token",
        "OLD.lease_token IS NOT NEW.lease_token")
    add("g3_lease:event-narrowed", MIG, '"UPDATE OF lease_holder, lease_token"', '"UPDATE OF lease_holder"')
    add("g5_close:task-scope", MIG, '_blocking("run_id", "NEW.run_id")', '_blocking("task_id", "NEW.run_id")')
    # the transition table (single source: lifecycle.OB_TRANSITIONS, used by the triggers and the API)
    add("graph:held->quarantined", LIF, '"held": ("unknown", "released", "retired"),', '"held": ("unknown", "released", "retired", "quarantined"),')
    add("graph:open->released-removed", LIF, '"open": ("held", "unknown", "quarantined", "released", "never_created", "retired", "unused"),',
        '"open": ("held", "unknown", "quarantined", "never_created", "retired", "unused"),')
    add("graph:quarantined->held", LIF, '"quarantined": ("unknown", "released", "never_created", "retired"),',
        '"quarantined": ("held", "unknown", "released", "never_created", "retired"),')
    add("graph:unknown->quarantined-removed", LIF, '"unknown": ("held", "quarantined", "released", "never_created", "retired", "unused"),',
        '"unknown": ("held", "released", "never_created", "retired", "unused"),')
    add("graph:held->retired-removed", LIF, '"held": ("unknown", "released", "retired"),', '"held": ("unknown", "released"),')
    add("graph:released-leaves", LIF, '"quarantined": ("unknown", "released", "never_created", "retired"),',
        '"quarantined": ("unknown", "released", "never_created", "retired"),\n    "released": ("held",),')
    add("lifecycle:blocking-without-held", LIF, 'OB_BLOCKING = frozenset({"open", "held", "unknown"})',
        'OB_BLOCKING = frozenset({"open", "unknown"})', suites=MAIN)
    # contract and per-write revalidation
    add("contract:never-detected", MIG, "if row is None or row[0] != now:", "if False:")
    add("contract:not-recorded", MIG, "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_contract', ?)\", (contract(conn),))",
        "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_contract', ?)\", ('x',))")
    add("store:user_version-unchecked", STO, "if have != migrations.SCHEMA_VERSION:\n            raise StoreError(\"schema_unsupported\",\n                             \"the store is at schema version %d; this client writes",
        "if False:\n            raise StoreError(\"schema_unsupported\",\n                             \"the store is at schema version %d; this client writes")
    add("store:schema_version-never-reverified", STO, "if cookie != self._verified_cookie:", "if self._verified_cookie is None and cookie != 0 and False:")
    add("store:revalidate-skipped", STO, "                self._revalidate(conn)\n", "")
    add("store:doctor-contract-skipped", STO, "    if ok_version:\n        try:\n            migrations.verify_contract(conn)",
        "    if False:\n        try:\n            migrations.verify_contract(conn)")
    add("store:trigger-code-attempt_sealed-lost", STO, "(invalid_transition|resource_obligation_open|attempt_sealed|conflict)/", "(invalid_transition|resource_obligation_open|conflict)/")
    add("store:trigger-code-open-lost", STO, "(invalid_transition|resource_obligation_open|attempt_sealed|conflict)/", "(invalid_transition|attempt_sealed|conflict)/")
    # the API gates
    for nth, op in enumerate(("claim", "complete", "close_run")):
        add("api-gate:%s-removed" % op, STO, '_obligation_gate(c, "%s",' % op, '(lambda *a, **k: None)(c, "%s",' % op)
    add("api-gate:claim-ignores-retired", STO, '_obligation_gate(c, "claim", task_id=task_id, retired=True)',
        '_obligation_gate(c, "claim", task_id=task_id, retired=False)')
    add("api-gate:resolve-task-removed", REC, 'store_mod._obligation_gate(c, "resolve", task_id=task_id, retired=decision == "ready")',
        "None")
    add("api-gate:resolve-ready-ignores-retired", REC, 'retired=decision == "ready")', "retired=False)")
    add("api-gate:resolve-run-removed", REC, 'store_mod._obligation_gate(c, "resolve", run_id=run_id)  # G5', "None")
    add("api-gate:recover-removed", REC, 'store_mod._obligation_gate(c, "recover", task_id=t["task_id"], retired=True)  # G4, API side', "None")
    add("api-gate:bounded-total", STO, '"truncated": truncated})\n\n\ndef _unreconciled', '"truncated": False})\n\n\ndef _unreconciled')
    # recovery decisions and the obligation phase
    add("recover:retired-branch", REC, 'elif any(state == "retired" for _, state in obligations):', "elif False:")
    add("recover:blocking-branch", REC, "    elif obligations:\n", "    elif False:\n")
    add("recover:blocking-target-ready", REC, 'target = ("recovery_required", "resource_unreconciled")\n    else:',
        'target = ("ready", None)\n    else:')
    add("recover:tombstone-blocks", REC, "o.state IN ('open','held','unknown') AND o.kind <> 'tombstone') OR o.state = 'retired')",
        "o.state IN ('open','held','unknown')) OR o.state = 'retired')")
    add("recover:retired-ignored", REC, "AND o.kind <> 'tombstone') OR o.state = 'retired')", "AND o.kind <> 'tombstone') OR 0)")
    add("recover:cas-obligations-dropped", REC, '    out["obligations"] = [list(o) for o in obligations]\n', "")
    add("recover:ready-defense-removed", REC, 'store_mod._obligation_gate(c, "recover"', '(lambda *a, **k: None)(c, "recover"')
    add("recover-phase:historical-reconciled", REC, 'if r["run_kind"] != "native":', "if False:")
    add("recover-phase:native-only-open-runs", REC, '"LEFT JOIN tasks t ON t.task_id = o.task_id WHERE " + _OB_NON_TERMINAL',
        '"LEFT JOIN tasks t ON t.task_id = o.task_id WHERE r.state = \'open\' AND " + _OB_NON_TERMINAL')
    add("recover-phase:authorization-not-required", REC, 'if reconcile_resources and not (isinstance(authorized_by, str) and authorized_by.strip()):',
        "if False:")
    add("recover-phase:never-identifies", REC, 'obligations._worker_report(c, attempt_id, authorized_by=who, now=now)', '{"requires_worker_reconciliation": False}')
    add("recover-phase:authorizer-always-echoed", REC, "who = authorized_by if reconcile_resources else None", "who = authorized_by")
    # obligations.py: every staleness reason and every precondition
    src = open(os.path.join(SCRIPTS, OBL), encoding="utf-8").read()
    for m in re.finditer(r'raise _Stale\("(\w+)"\)', src):
        n = len(re.findall(r'raise _Stale\("%s"\)' % m.group(1), src[:m.start()]))
        add("stale:%s#%d" % (m.group(1), n), OBL, 'raise _Stale("%s")' % m.group(1), "pass", nth=n)
    for i, (old, new) in enumerate((
            ('task["lease_holder"] == authority.holder', "True"), ('task["lease_token"] == authority.token', "True"),
            ('a["fence_token"] == authority.token', "True"), ('task["state"] in ("claimed", "running")', "True"),
            ('lifecycle.lease_active(task, now)', "True"))):
        add("controller-live:conjunct%d" % i, OBL, old, new, nth=0 if i == 4 else None)  # 4: the commit-time rule, not the report's
    add("controller-live:lease-rule-dropped", OBL, "and lifecycle.lease_active(task, now))", ")")
    add("revalidate:current-digest-ignored", OBL, "{binding[\"node_binding_digest\"], current_digest}", "{binding[\"node_binding_digest\"]}")
    add("authority:controller-findings-unrestricted", OBL, "    if controller and name not in CONTROLLER_FINDINGS:", "    if False:")
    add("holder-check:removed", OBL, 'store._holder_check(c, a["task_id"], holder, token, operation, now, request_id)', "None")
    add("holder-check:fence-token", OBL, 'if a["fence_token"] != token:', "if False:")
    add("open:binding-required", OBL, "        if binding is None:\n            raise StoreError(\"invalid_transition\", \"attempt %s has no binding",
        "        if False:\n            raise StoreError(\"invalid_transition\", \"attempt %s has no binding", nth=0)
    add("open:runtime-vs-binding", OBL, 'if binding["runtime_id"] != runtime_id:', "if False:")
    add("open:sealed-attempt", OBL, "        elif seal is not None:\n            raise StoreError(\"attempt_sealed\"", "        elif False:\n            raise StoreError(\"attempt_sealed\"")
    add("open:tombstone-seal", OBL, 'if seal is None or seal["seal_id"] != authority.seal_id:\n                raise StoreError("invalid_transition", "a tombstone',
        'if False:\n                raise StoreError("invalid_transition", "a tombstone')
    add("open:node-from-binding", OBL, '"node_id": binding["node_id"]', '"node_id": "node-x"')
    add("open:kind-validated", OBL, "    if kind not in lifecycle.OB_KINDS:", "    if False:")
    add("open:tombstone-needs-verifier", OBL, "if not isinstance(authority, Verifier) or guards is None or holder is not None or token is not None:", "if False:")
    add("bind:holder-checked", OBL, '"bind_attempt", now, request_id)', '"bind_attempt", now, request_id) if False else _attempt(c, attempt_id)')
    add("register:once", OBL, "    if _INSPECTOR[0] is not None:\n        raise StoreError(\"conflict\"", "    if False:\n        raise StoreError(\"conflict\"")
    add("register:observe-required", OBL, 'if not callable(getattr(inspector, "observe", None)):', "if False:")
    add("observe:unregistered", OBL, "    if inspector is None:\n        raise StoreError(\"inspector_unregistered\"", "    if False:\n        raise StoreError(\"inspector_unregistered\"")
    add("observe:authority-type", OBL, 'if not isinstance(authority, Controller if mode == "confirm" else Verifier):', "if False:")
    add("observe:mode-validated", OBL, "    if mode not in MODES:\n        raise ValueError", "    if False:\n        raise ValueError")
    add("observe:not-recorded", OBL, 'return store._remember(c, request_id, "observe", fp, report)', "return report")
    add("observe:idempotent-read", OBL, "        fp, seen = store._seen(c, request_id, \"observe\", payload)\n        if seen is not None:\n            return seen\n        snap = _snapshot", "        fp, seen = store._seen(c, request_id, \"observe\", payload)\n        snap = _snapshot")
    add("observe:error-recorded-nothing", OBL, "    if error is not None:\n        report[\"inspector\"] = error", "    if False:\n        report[\"inspector\"] = error")
    add("observe:answer-type", OBL, "elif not (isinstance(value, (list, tuple)) and all(isinstance(x, Observation) for x in value)):", "elif False:")
    add("observe:optimistic-update", OBL, "AND state = ? \"\n                        \"AND revision = ?\"", "AND state = ? \"\n                        \"AND revision >= 0\"")
    add("observe:timeout-ignored", OBL, '    if how == "timeout":\n        error', '    if False:\n        error')
    add("target:ever-held-on-create", OBL, 'return "held", {"object_id": arg, "ever_held": 1}', 'return "held", {"object_id": arg}')
    add("target:settling-needs-never-held", OBL, "    if held or st not in (\"open\", \"unknown\", \"quarantined\"):", "    if st not in (\"open\", \"unknown\", \"quarantined\"):")
    add("target:tombstone-state-proof", OBL, 'if t is None or t["state"] not in ("held", "released"):', "if t is None:")
    add("target:inconclusive-from-unknown", OBL, '        if st in ("open", "held", "quarantined"):\n            return "unknown", {}\n        return None, {}',
        '        return "unknown", {}')
    add("target:removed-quarantined-id", OBL, "        if st == \"quarantined\":  # present", "        if False:  # present")
    # retirement and exposures
    add("retire:class-validated", OBL, "    if evidence_class not in EVIDENCE_CLASSES:", "    if False:")
    add("retire:obligations-retired", OBL, "WHERE runtime_id = ? AND state NOT IN \"\n                            \"('released','never_created','retired','unused') ORDER BY rowid", "WHERE runtime_id = ? AND 0 AND state NOT IN \"\n                            \"('released','never_created','retired','unused') ORDER BY rowid")
    add("observe:ob_check-removed", OBL, '                    lifecycle.ob_check(row["state"], to)\n', "")
    add("retire:ob_check-removed", OBL, '            lifecycle.ob_check(r["state"], "retired")\n', "")
    add("exposure:grant-name", OBL, "if not isinstance(grant_name, str) or not _GRANT.match(grant_name):", "if False:")
    add("exposure:lifetime", OBL, "    if declared_lifetime not in LIFETIMES:", "    if False:")
    add("exposure:scope-bound", OBL, "or len(scope_note) > MAX_SCOPE_NOTE:", "or False:")
    add("exposure:profile-from-binding", OBL, '"profile": binding["profile"], "recorded_at": now}', '"profile": "autonomous", "recorded_at": now}')
    add("exposure:binding-required", OBL, "        if binding is None:\n            raise StoreError(\"invalid_transition\", \"attempt %s has no binding",
        "        if False:\n            raise StoreError(\"invalid_transition\", \"attempt %s has no binding", nth=1)
    add("exposure:obligation-of-attempt", OBL, "if worker_obligation_id is not None and store_mod._one(", "if False and store_mod._one(")
    add("exposure:holder-checked", OBL, '"record_credential_exposure", now, request_id)\n        binding', '"record_credential_exposure", now, request_id) if False else _attempt(c, attempt_id)\n        binding')
    # reconcile_attempt and the read-only operations
    add("reconcile:historical", OBL, '    if run["kind"] == "historical":', "    if False:")
    add("reconcile:attempt-in-run", OBL, 'if a is None or a["run_id"] != run_id:', "if a is None:")
    add("list:terminal-filter", OBL, 'where = "" if include_terminal else " WHERE state NOT IN (\'released\',\'never_created\',\'retired\',\'unused\')"', 'where = ""')
    add("list:unused-listed", OBL, "\'retired\',\'unused\')\"", "\'retired\')\"")
    add("recover-phase:unused-scanned", REC, "o.state NOT IN ('released','never_created','retired','unused')", "o.state NOT IN ('released','never_created','retired')")
    # replay
    for h in ("obligation.opened", "obligation.observed", "attempt.bound", "attempt.sealed", "runtime.retired", "credential.exposed"):
        fn = {"obligation.opened": "_obligation_opened", "obligation.observed": "_obligation_observed",
              "attempt.bound": "_attempt_bound", "attempt.sealed": "_attempt_sealed", "runtime.retired": "_runtime_retired",
              "credential.exposed": "_credential_exposed"}[h]
        add("replay-handler:%s-noop" % h, REP, '"%s": %s,' % (h, fn), '"%s": _nothing,' % h)
    add("replay:guards-installed", REP, "if isinstance(step, str) and not isinstance(step, migrations.Guard):", "if isinstance(step, str):")
    add("replay:scoped-retirements", REP, '"SELECT * FROM runtime_retirements WHERE ? IS NULL ORDER BY runtime_id"', '"SELECT * FROM runtime_retirements WHERE ? IS NOT NULL ORDER BY runtime_id"')
    add("replay:v1-shape-kept", REP, "if rows or t in V1_MATERIALIZED:\n            tables[t] = rows", "tables[t] = rows", suites=["forgerun-replay.test.py"])
    add("replay:v1-shape-kept-stored", REP, "if rows or t in V1_MATERIALIZED:\n            out[t] = rows", "out[t] = rows", suites=MAIN[1:2])
    add("replay:v2-events-need-handlers", REP, ' or V2_HANDLERS.get(ev["type"])', "", suites=MAIN)
    # lifecycle reasons
    add("reason:recovery-set", LIF, '    "resource_unreconciled",\n})\nNEEDS_HUMAN_REASONS', "})\nNEEDS_HUMAN_REASONS", suites=["forgerun-lifecycle.test.py"] + MAIN[1:2])
    add("reason:needs-human-set", LIF, '"execution_status_unknown", "resource_unreconciled",', '"execution_status_unknown",', suites=["forgerun-lifecycle.test.py"] + MAIN[1:2])
    add("errors:code-set", "forgerun/errors.py", '"resource_obligation_open", "observation_stale", "inspector_unregistered", "attempt_sealed",', '"resource_obligation_open", "observation_stale", "inspector_unregistered",', suites=MAIN[1:2])

    # ── remediation round 1 (plan 19): replacement guards, `unused`, the lease rule, A2, #6, #14 ──────────────
    add("replace:ob-id-clause", MIG, '"EXISTS (SELECT 1 FROM resource_obligations x WHERE x.obligation_id = NEW.obligation_id "',
        '"EXISTS (SELECT 1 FROM resource_obligations x WHERE 0 "')
    add("replace:ob-name-clause", MIG, "AND x.name = NEW.name)", "AND 0)")
    add("replace:ob-tombstone-guard-clause", MIG, "OR (NEW.kind = 'tombstone' AND x.kind = 'tombstone' AND x.guards = NEW.guards))", "OR 0)")
    add("replace:tasks-id-clause", MIG, "WHERE (t.task_id = NEW.task_id OR (t.run_id = NEW.run_id AND t.ref = NEW.ref)) \"",
        "WHERE ((t.run_id = NEW.run_id AND t.ref = NEW.ref)) \"")
    add("replace:tasks-ref-clause", MIG, "WHERE (t.task_id = NEW.task_id OR (t.run_id = NEW.run_id AND t.ref = NEW.ref)) \"",
        "WHERE (t.task_id = NEW.task_id) \"")
    add("replace:attempts-seq-clause", MIG, "(a.task_id = NEW.task_id AND a.seq = NEW.seq)) AND %s)\" % _any_obligation(\"attempt_id\", \"a.attempt_id\"),\n             _CONFLICT),\n    _trigger(\"runs_no_replace_ob\"",
        "0) AND %s)\" % _any_obligation(\"attempt_id\", \"a.attempt_id\"),\n             _CONFLICT),\n    _trigger(\"runs_no_replace_ob\"")
    add("replace:tasks-upd-ref-clause", MIG, "\"(t.run_id = NEW.run_id AND t.ref = NEW.ref)) AND %s)\" % _any_obligation(\"task_id\", \"t.task_id\"),\n             _CONFLICT),\n    _trigger(\"attempts_no_replace_ob_upd\"",
        "\"0) AND %s)\" % _any_obligation(\"task_id\", \"t.task_id\"),\n             _CONFLICT),\n    _trigger(\"attempts_no_replace_ob_upd\"")
    add("replace:conflict-code-lost", STO, '        if m.group(1) == "conflict":', "        if False:")
    # `unused` (C2)
    add("graph:open->unused-removed", LIF, '"open": ("held", "unknown", "quarantined", "released", "never_created", "retired", "unused"),',
        '"open": ("held", "unknown", "quarantined", "released", "never_created", "retired"),')
    add("graph:unknown->unused-removed", LIF, '"unknown": ("held", "quarantined", "released", "never_created", "retired", "unused"),',
        '"unknown": ("held", "quarantined", "released", "never_created", "retired"),')
    add("lifecycle:unused-not-terminal", LIF, 'OB_TERMINAL = frozenset({"released", "never_created", "retired", "unused"})',
        'OB_TERMINAL = frozenset({"released", "never_created", "retired"})')
    add("unused:finding-branch-removed", OBL, '    if name == "tombstone_unused":', "    if False:")
    add("unused:kind-state-applicability", OBL, '        if kind != "tombstone" or st not in ("open", "unknown"):', "        if False:")
    add("unused:basis-not-checked", OBL, '    if arg.get("basis") not in UNUSED_BASES:', "    if False:")
    add("unused:extra-fields-allowed", OBL, '    if set(arg) != keys | ({"conflicting_id"} if arg["basis"] == "create_refused_name_taken" else set()):',
        "    if False:")
    add("unused:operations-concluded-not-true", OBL, '    if arg["operations_concluded"] is not True:', "    if False:")
    add("unused:journal-pos-bool-ok", OBL, "if isinstance(pos, bool) or not isinstance(pos, int) or pos < 0:", "if not isinstance(pos, int) or pos < 0:")
    add("unused:journal-pos-negative-ok", OBL, "if isinstance(pos, bool) or not isinstance(pos, int) or pos < 0:", "if isinstance(pos, bool) or not isinstance(pos, int):")
    add("unused:guard-settled-held-only", OBL, '        if g["state"] not in ("held", "released"):', '        if g["state"] not in ("held",):')
    add("unused:never-sent-guard-state", OBL, '    elif g["state"] not in ("never_created", "released"):', "    elif False:")
    add("unused:finding-allowed-for-controller", OBL, 'CONTROLLER_FINDINGS = frozenset({"created", "present", "removed", "inconclusive"})',
        'CONTROLLER_FINDINGS = frozenset({"created", "present", "removed", "inconclusive", "tombstone_unused"})')
    # the lease rule (A3), exercised through recovery and resolve as well as the observation commit
    LEASE = MAIN + ["forgerun-leases.test.py", "forgerun-recovery.test.py"]
    add("lease:claimed-without-evidence-inactive", LIF, '        return task["state"] in ("claimed", "running")', "        return False", suites=LEASE)
    add("lease:incomplete-evidence-inactive", LIF, "    if holder is None or token is None or expires is None:\n        return True",
        "    if holder is None or token is None or expires is None:\n        return False", suites=LEASE)
    add("lease:no-expiry-lapses", LIF, "    if holder is None or token is None or expires is None:\n        return True",
        "    if holder is None or token is None:\n        return True", suites=LEASE)
    add("lease:never-active", LIF, "    return now < expires", "    return False", suites=LEASE)
    add("lease:boundary-inclusive", LIF, "    return now < expires", "    return now <= expires", suites=LEASE)
    add("lease:scan-ignores-rule", REC, 'if t["state"] in ("claimed", "running") and lifecycle.lease_active(t, now):',
        'if t["state"] in ("claimed", "running") and (t["lease_expires_at"] is None or now < t["lease_expires_at"]):', suites=LEASE)
    add("lease:record-reread-dropped", REC, 'if live["state"] in ("claimed", "running") and lifecycle.lease_active(live, now):', "if False:")
    add("lease:resolve-ignores-rule", REC, "    if lifecycle.lease_active(task, now):\n        _refuse(task, decision,",
        "    if task[\"lease_expires_at\"] is not None and now < task[\"lease_expires_at\"]:\n        _refuse(task, decision,", suites=LEASE)
    # A2: nothing on the database side seals
    add("a2:reconcile-attempt-seals", OBL, "        return _worker_report(c, attempt_id, authorized_by=authorized_by, now=store.clock.now())\n",
        "        _r = _worker_report(c, attempt_id, authorized_by=authorized_by, now=store.clock.now())\n"
        "    seal_attempt(store, attempt_id=attempt_id, seal_id=\"seal-x\", sealed_by=authorized_by, request_id=request_id + \":seal\")\n"
        "    return _r\n")
    add("a2:recover-seals", REC, "    now = store.clock.now()\n    seen = _scan(store, now, requested)",
        "    from . import obligations as _o\n    for _e in obligations_report[\"requires_worker_reconciliation\"]:\n"
        "        _o.seal_attempt(store, attempt_id=_e[\"attempt_id\"], seal_id=\"seal-x\", sealed_by=\"recovery\", request_id=\"r-\" + _e[\"attempt_id\"])\n"
        "    now = store.clock.now()\n    seen = _scan(store, now, requested)")
    add("a2:report-never-requires", OBL, '"requires_worker_reconciliation": bool(rows)', '"requires_worker_reconciliation": False')
    add("a2:report-outcome-constant", OBL, '"outcome": "worker_reconciliation_required" if rows else "nothing_to_reconcile",', '"outcome": "worker_reconciliation_required",')
    add("a2:report-terminal-listed", OBL, 'if r["state"] not in lifecycle.OB_TERMINAL]\n    evidence', "if True]\n    evidence")
    add("a2:report-lease-always-lapsed", OBL, 'lease = "active" if lifecycle.lease_active(task, now) else ("lapsed" if evidence else "none")', 'lease = "lapsed"')
    add("a2:report-seal-hidden", OBL, '"seal": None if seal is None else {"seal_id"', '"seal": None if True else {"seal_id"')
    # security #6: digests; inspector failures
    add("digest:empty-accepted", OBL, "        if not isinstance(digest, str) or not digest:", "        if False:")
    add("error:message-unredacted", OBL, '        text = p.sub("[redacted]", text)', "        pass")
    add("error:message-unbounded", OBL, '    return text if len(text) <= limit else text[:limit] + "..."', "    return text")
    add("error:message-nonprintable", OBL, '"".join(ch if ch.isprintable() else " " for ch in text)', "text")
    add("error:message-raw", OBL, '        error = {"error": _type_name(value), "message": _bounded_message(text)}', '        error = {"error": _type_name(value), "message": text}')
    add("error:answer-content", OBL, '"got": _type_name(value)}', '"got": repr(value)[:200]}')
    # security #14: what an exposure may record
    add("exposure:source-kind-open", OBL, "    if source_kind not in SOURCE_KINDS:", "    if False:")
    add("exposure:revocation-open", OBL, '    if kind_ not in REVOCATION_PATHS or (":" in declared_revocation\n', "    if False and (\":\" in declared_revocation\n")
    add("exposure:revocation-ref-open", OBL, 'not _REVOCATION_REF.match(ref) or ', "")
    add("exposure:revocation-ref-secret-open", OBL, ' or _has_secret_shape(ref))', ")")
    add("exposure:secret-screen-off", OBL, "    if _has_secret_shape(scope_note):", "    if False:")

    def drop_shape(text, i):
        m = re.search(r"_SECRET_SHAPES = tuple\(re\.compile\(p\) for p in \(\n(.*?)\n\)\)", text, re.S)
        lines = m.group(1).split("\n")
        assert len(lines) > i
        del lines[i]
        return text[:m.start(1)] + "\n".join(lines) + text[m.end(1):]
    for i in range(10):
        add_fn("exposure:secret-shape-%d-dropped" % i, OBL, lambda text, i=i: drop_shape(text, i))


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
    tmp = tempfile.mkdtemp(prefix="forgerun-mutants-")
    template = os.path.join(tmp, "template")
    shutil.copytree(SCRIPTS, os.path.join(template, "scripts"), ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(os.path.join(PLUGIN, "config", "workflows"), os.path.join(template, "config", "workflows"))
    base = [run_suite(template, s) for s in MAIN + ["forgerun-replay.test.py", "forgerun-lifecycle.test.py"]]
    if any(rc != 0 for rc, _ in base):
        print("the unmutated tree fails its own suites:\n" + "\n".join(out[-600:] for rc, out in base if rc))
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
