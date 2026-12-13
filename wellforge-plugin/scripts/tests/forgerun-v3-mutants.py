#!/usr/bin/env python3
"""Mutation check for WF-009 T1 (schema v3, specs/20261211-headless-runner plan 3 and 17): the requeue guards,
the reopen_run guards, the approval-binding checks, the new transition-table rows, the ready-set query, the
edge acyclicity check and every v3 trigger must be load-bearing - break one and a suite fails.

Not a `*.test.py` (the CI/check-all globs do not run it: it re-runs the suites per mutant). Run it by hand
when the v3 guards change:

    uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-v3-mutants.py [-j N] [-k substring[,substring...]]

Same protocol as forgerun-obligations-mutants.py: a copy of `scripts/` and `config/workflows/` per mutant, ONE
source mutation, the covering suites run (default: forgerun-v3, forgerun-lifecycle). KILLED when any suite
exits non-zero (or times out), SURVIVED when all pass, INVALID when the mutation no longer applies or the file
no longer compiles. A survivor must be listed in EQUIVALENT with the reason; any other survivor, or any
invalid mutant, makes the run exit 1.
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

MAIN = ["forgerun-v3.test.py", "forgerun-lifecycle.test.py", "forgerun-a1.test.py"]
BASELINE = MAIN + ["forgerun-v2client.test.py", "forgerun-replay.test.py"]
TIMEOUT = 240

# survivors that change no observable behavior, with the reason
EQUIVALENT = {}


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


def add_many(mid, rel, pairs, suites=None):
    """Several replacements in one file, each of which must match exactly once."""
    def fn(text):
        for old, new in pairs:
            if text.count(old) != 1:
                raise AssertionError("mutant %s: %r occurs %d times" % (mid, old[:70], text.count(old)))
            text = text.replace(old, new)
        return text
    MUTANTS.append(Mutant(mid, rel, fn, suites))


MIG, STO, REC, LIF, REP = ("forgerun/migrations.py", "forgerun/store.py", "forgerun/recovery.py",
                           "forgerun/lifecycle.py", "forgerun/replay.py")


def build():
    from forgerun import migrations
    # 1. every v3 trigger switched off (its WHEN becomes false)
    for typ, name in migrations.V3_OBJECTS + migrations.V4_OBJECTS:     # v4 (WF-008C A1): the same rule
        if typ == "trigger":
            add("trigger-off:" + name, MIG,
                '    return Guard("CREATE TRIGGER %s BEFORE %s ON %s WHEN %s BEGIN SELECT RAISE(ABORT, \'%s/%s\'); END"',
                '    if name == "%s":\n        when = "0"\n' % name +
                '    return Guard("CREATE TRIGGER %s BEFORE %s ON %s WHEN %s BEGIN SELECT RAISE(ABORT, \'%s/%s\'); END"')
    add("contract-v3:not-verified", MIG, '("schema_contract_v3", "v3", contract_v3),\n', '\n')
    add("contract-v3:objects-empty", MIG, "V3_OBJECTS = _objects(V3)", "V3_OBJECTS = ()")
    add("contract-v4:not-verified", MIG, ',\n              ("schema_contract_v4", "v4", contract_v4))', ")")
    add("contract-v4:objects-empty", MIG, "V4_OBJECTS = _objects(V4)", "V4_OBJECTS = ()")
    add("schema:version-not-bumped", MIG, "SCHEMA_VERSION = 4", "SCHEMA_VERSION = 3",
        suites=MAIN + ["forgerun-v2client.test.py"])
    # 1b. the A1 consumption guards (WF-008C, schema v4): each one load-bearing
    OBL = "forgerun/obligations.py"
    add("a1:mismatch-unchecked", OBL, "    if wrong:\n        raise StoreError(\"authorization_mismatch\"",
        "    if False:\n        raise StoreError(\"authorization_mismatch\"")
    add("a1:procedure-unchecked", OBL, '"procedure": row["procedure"], ', "")
    add("a1:seq-unchecked", OBL, ', "attempt_seq": row["seq"]}', "}")
    add("a1:expiry-unchecked", OBL, '    if not now < auth["expires_at"]:', "    if False:")
    add("a1:expiry-inclusive", OBL, '    if not now < auth["expires_at"]:', '    if not now <= auth["expires_at"]:')
    add("a1:replay-unchecked", OBL, "    if used is not None:\n        raise StoreError(\"authorization_consumed\"",
        "    if False:\n        raise StoreError(\"authorization_consumed\"")
    add("a1:digest-replay-unchecked", OBL, "WHERE record_id = ? OR record_digest = ? ", "WHERE record_id = ? OR '' = ? ")
    add("a1:consumed-after-binding", OBL, "        if auth is not None:\n            _consume_authorization(store, c, a, auth, now, request_id)\n", "")

    # 2. the transition table: rows, per-transition reasons
    add("table:requeue-row-removed", LIF, '        ("failed", "ready"): "requeue",\n', "")
    add("table:cancel-queued-row-removed", LIF, '        ("ready", "cancelled"): "cancel_queued",\n', "")
    add("table:reopen-row-removed", LIF, '        ("recovery_required", "open"): "reopen_run",\n', "")
    add("table:extra-succeeded-requeue", LIF, '        ("failed", "ready"): "requeue",\n',
        '        ("failed", "ready"): "requeue",\n        ("succeeded", "ready"): "requeue",\n')
    add("table:extra-failed-claimed", LIF, '        ("failed", "ready"): "requeue",\n',
        '        ("failed", "ready"): "requeue",\n        ("failed", "claimed"): "requeue",\n')
    add("reasons:retry-dropped", LIF, '    ("task", "failed", "ready"): frozenset({"retry"}),\n', "")
    add("reasons:retry-widened", LIF, 'frozenset({"retry"})', 'frozenset({"retry", "lease_expired"})')
    add("reasons:cancelled-queued-dropped", LIF, '    ("task", "ready", "cancelled"): frozenset({"cancelled_queued"}),\n', "")
    add("reasons:reconciled-dropped", LIF, '    ("run", "recovery_required", "open"): frozenset({"reconciled"}),\n', "")
    add("facts:new-kind-dropped", LIF, '"delivery", "approval", "refusal")', '"delivery", "approval")')

    # 3. requeue guards
    add("requeue:not-eligible-accepted", STO, "            if not eligible:\n", "            if False:\n")
    add("requeue:eligible-not-bool", STO, '        if not isinstance(eligible, bool):\n            raise ValueError("eligible must be a bool',
        '        if False:\n            raise ValueError("eligible must be a bool')
    add("requeue:last-attempt-not-checked", STO,
        '            if last is None or not lifecycle.is_terminal("attempt", last["state"]):', "            if False:")
    add("requeue:first-attempt-checked", STO, '"SELECT attempt_id, seq, state FROM attempts WHERE task_id = ? ORDER BY seq DESC LIMIT 1"',
        '"SELECT attempt_id, seq, state FROM attempts WHERE task_id = ? ORDER BY seq LIMIT 1"')
    add("requeue:effects-not-checked", STO,
        '            unresolved, total, truncated = _unresolved_of_task(c, task_id)\n            if total:\n                refuse(',
        '            unresolved, total, truncated = _unresolved_of_task(c, task_id)\n            if False:\n                refuse(')
    add("requeue:effects-last-attempt-only", STO,
        '            unresolved, total, truncated = _unresolved_of_task(c, task_id)\n            if total:\n                refuse(',
        '            unresolved, total, truncated = _bounded(c, "e.effect_id, e.state", "effects e WHERE e.attempt_id = ? '
        'AND e.state IN (\'intended\',\'unknown\')", (last["attempt_id"],), "e.rowid")\n            if total:\n                refuse(')
    add("requeue:unknown-effect-ignored", STO, "AND e.state IN ('intended','unknown')\", (task_id,), \"e.intended_at, e.rowid\")",
        "AND e.state IN ('intended')\", (task_id,), \"e.intended_at, e.rowid\")")
    add("requeue:obligations-not-checked", STO, '            _obligation_gate(c, "requeue", task_id=task_id, retired=True)\n', "")
    add("requeue:retired-ignored", STO, '_obligation_gate(c, "requeue", task_id=task_id, retired=True)',
        '_obligation_gate(c, "requeue", task_id=task_id, retired=False)')
    add("requeue:spec-not-required", STO, "            if spec is None:\n                refuse(\"task_spec_missing\"",
        "            if False:\n                refuse(\"task_spec_missing\"")
    add("requeue:bound-off-by-one", STO, '            if count >= spec["max_attempts"]:', '            if count > spec["max_attempts"]:')
    add("requeue:bound-ignored", STO, '            if count >= spec["max_attempts"]:', "            if False:")
    add("requeue:run-open-not-required", STO, 'self._v3_run(c, task["run_id"], "requeue", open_only=True)',
        'self._v3_run(c, task["run_id"], "requeue")')
    add("requeue:state-not-checked", STO, '            lifecycle.check("task", task["state"], "ready", "retry", ref=task_id)\n', "")
    add("requeue:reason-not-kept", STO, "UPDATE tasks SET state = 'ready', state_reason = 'retry' WHERE",
        "UPDATE tasks SET state = 'ready', state_reason = NULL WHERE")
    add("requeue:creates-attempt", STO,
        "            c.execute(\"UPDATE tasks SET state = 'ready', state_reason = 'retry' WHERE task_id = ? AND state = 'failed'\",\n"
        "                      (task_id,))\n",
        "            c.execute(\"UPDATE tasks SET state = 'ready', state_reason = 'retry' WHERE task_id = ? AND state = 'failed'\",\n"
        "                      (task_id,))\n            c.execute(\"INSERT INTO attempts (attempt_id, task_id, seq, fence_token, state, "
        "created_at) VALUES (?, ?, ?, ?, 'claimed', ?)\", (\"attempt-rq-\" + task_id, task_id, count + 1, count + 1, "
        "self.clock.now()))\n")

    # 4. cancel_queued
    add("cancel:closed-run-allowed", STO, '            self._v3_run(c, task["run_id"], "cancel_queued")\n', "")
    add("cancel:running-allowed", STO, '{"ready": "cancelled_queued", "pending": "abandoned_unstarted"}.get(task["state"])',
        '{"ready": "cancelled_queued", "pending": "abandoned_unstarted"}.get(task["state"], "cancelled_queued")')
    add("cancel:history-ignored", STO, "            if task[\"state\"] == \"pending\" and c.execute(\"SELECT 1 FROM attempts WHERE task_id = ? LIMIT 1\",",
        "            if False and c.execute(\"SELECT 1 FROM attempts WHERE task_id = ? LIMIT 1\",")

    # 5. reopen_run guards; resolve never reopens
    add("reopen:tasks-not-checked", STO,
        '            if total:\n                raise StoreError("invalid_transition", "run %r still has tasks waiting for reconciliation"',
        '            if False:\n                raise StoreError("invalid_transition", "run %r still has tasks waiting for reconciliation"')
    add("reopen:needs-human-blocks", STO, '"tasks WHERE run_id = ? AND state = \'recovery_required\'"',
        '"tasks WHERE run_id = ? AND state IN (\'recovery_required\', \'needs_human\')"')
    add("reopen:obligations-not-checked", STO, '            _obligation_gate(c, "reopen_run", run_id=run_id)\n', "")
    add("reopen:plan-not-checked", STO,
        '            if status != "ok":\n                raise StoreError("plan_invalid", "run %r cannot be reopened: its stored plan is unusable (%s)"\n'
        '                                 % (run_id, status), {"run_id": run_id, "status": status, "reason": status})\n            now',
        '            if False:\n                pass\n            now')
    add("reopen:state-not-checked", STO, '            lifecycle.check("run", run["state"], "open", "reconciled", ref=run_id)\n', "")
    add("reopen:reason-not-kept", STO, "UPDATE runs SET state = 'open', state_reason = 'reconciled' WHERE run_id = ? ",
        "UPDATE runs SET state = 'open', state_reason = NULL WHERE run_id = ? ")
    add("resolve:recovery-reopen-guard-removed", REC, '    if decision == "open" and run["state"] == "recovery_required":\n',
        '    if False:\n')
    add_many("resolve:reopen-both-guards-removed", REC, [
        ('    if decision == "open" and run["state"] == "recovery_required":\n', '    if False:\n'),
        ('    lifecycle.check("run", run["state"], decision, ref=run_id)\n',
         '    lifecycle.check("run", run["state"], decision, "reconciled" if (run["state"], decision) == '
         '("recovery_required", "open") else None, ref=run_id)\n')])

    # 6. approval binding
    for field in ("request_sha256", "gate", "scope_sha256"):
        add("approval:%s-not-bound" % field, STO, 'for k in ("request_sha256", "gate", "scope_sha256") if row[k] != binding[k]',
            'for k in %r if row[k] != binding[k]' % (tuple(f for f in ("request_sha256", "gate", "scope_sha256") if f != field),))
    add_many("approval:run-not-bound", STO, [
        ('"SELECT * FROM approvals WHERE run_id = ? AND task_id = ? ORDER BY opened_at DESC, "',
         '"SELECT * FROM approvals WHERE ? IS NOT NULL AND task_id = ? ORDER BY opened_at DESC, "'),
        ('            self._v3_run(c, run_id, "decide_approval")\n            self._task_of_run(c, task_id, run_id)\n',
         '            self._v3_run(c, run_id, "decide_approval")\n')])
    add("approval:task-not-bound", STO, '"SELECT * FROM approvals WHERE run_id = ? AND task_id = ? ORDER BY opened_at DESC, "',
        '"SELECT * FROM approvals WHERE run_id = ? AND ? IS NOT NULL ORDER BY opened_at DESC, "')
    add("approval:oldest-row", STO, '"SELECT * FROM approvals WHERE run_id = ? AND task_id = ? ORDER BY opened_at DESC, "\n'
        '                          "rowid DESC LIMIT 1"', '"SELECT * FROM approvals WHERE run_id = ? AND task_id = ? ORDER BY opened_at, "\n'
        '                          "rowid LIMIT 1"')
    add("approval:revision-head-ignored", STO, "            if revision != head:\n", "            if False:\n")
    add("approval:row-behind-head-ignored", STO, '            if row["revision"] != head:  # the run moved on', '            if False:  # the run moved on')
    add("approval:stale-not-recorded", STO, '                raise _CommitThenRaise(StoreError(\n                    "approval_stale"',
        '                raise (StoreError(\n                    "approval_stale"')
    add("approval:second-decision-allowed", STO, '            if row["state"] != "pending":\n                raise StoreError("approval_conflict"',
        '            if False:\n                raise StoreError("approval_conflict"')
    add("approval:stale-row-decidable", STO, '            if row["state"] == "stale":\n', '            if False:\n')
    add("approval:request-conflict-unmapped", STO, 'raise StoreError("request_conflict", "request %r was already used',
        'raise StoreError("conflict", "request %r was already used')
    add("approval:closed-run-decidable", STO, '            self._v3_run(c, run_id, "decide_approval")\n', "")
    add("approval:open-duplicate-allowed", STO, '                if pending["revision"] == head:\n', "                if False:\n")
    add("approval:open-old-not-staled", STO, '                self._approval_stale(c, pending, now, request_id, head)\n',
        "                pass\n")

    # 7. the ready set and the edges
    add("ready:approval-ignored", STO, "\"ORDER BY ap.opened_at DESC, ap.rowid DESC LIMIT 1), 'granted') = 'granted' \"",
        "\"ORDER BY ap.opened_at DESC, ap.rowid DESC LIMIT 1), 'granted') IS NOT NULL \"")
    add("ready:start-edge-ignored", STO, "\"WHERE e.task_id = t.task_id AND e.kind = 'start' AND p.state <> 'succeeded') \"",
        "\"WHERE e.task_id = t.task_id AND 0) \"")
    add("ready:completion-edge-gates", STO, "\"WHERE e.task_id = t.task_id AND e.kind = 'start' AND p.state <> 'succeeded') \"",
        "\"WHERE e.task_id = t.task_id AND p.state <> 'succeeded') \"")
    add("ready:run-state-ignored", STO, '            if run["state"] != "open":\n                return []\n', "")
    add("edges:cycle-not-checked", STO, "            if cycle:\n", "            if False:\n")
    add("edges:direct-only", STO, "\"UNION SELECT e.prereq_task_id FROM task_edges e JOIN up ON e.task_id = up.t) \"",
        "\"UNION SELECT e.prereq_task_id FROM task_edges e JOIN up ON 0) \"")
    add("edges:dependent-may-run", STO, '            if task["state"] != "pending":\n                raise StoreError("invalid_transition", "task %r is %s; edges',
        '            if False:\n                raise StoreError("invalid_transition", "task %r is %s; edges')
    add("head:cas-ignored", STO, "            if head != expected_sha:\n", "            if False:\n")
    add("deadline:run-bound-ignored", STO, '                    and deadline_utc > budget["run_deadline_utc"]:', "                    and False:")
    add("replay:reopen-unhandled", REP, '    "run.reopened": _run_state,\n', "")
    add("replay:requeue-unhandled", REP, '    "task.requeued": _task_moved,\n', "")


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
