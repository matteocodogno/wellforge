#!/usr/bin/env python3
"""A failed execute attempt yields actionable, bounded, secret-safe diagnostic evidence (WF-008C round 8, the operator's
installed-node diagnostic closure: "Add regression coverage proving that a failed execute attempt produces actionable
diagnostic evidence").

Docker-free. A run-state store is created with the REAL schema (`forgerun.migrations.ensure_schema`) and filled with what
CI run 13's installed node left: prepare succeeded, the execute attempt consumed its A1 record and failed, the run closed
partial. Its attempt directory holds a worker traceback, a model-output line, a token-shaped string and a synthetic
credential value. `wf008c-node-run.py diag` (the driver's collector, the same command and flags the guest and CI run) must
name the failed attempt, keep its whole failure reason (the 600-byte status cut of run 13 lost it), carry the traceback,
the A1 consumption and the obligations, and drop the secrets and the model output.

NEGATIVE CONTROL: `facts` (what run 13 collected) on the same store cuts the reason at 200 characters: the root-cause
marker at its end is lost there, and found by `diag`.
Run: python3 scripts/tests/wf008c-node-diag.test.py
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
SCRIPTS = os.path.join(REPO, "wellforge-plugin", "scripts")
HELPER = os.path.join(HERE, "wf008c-node-run.py")
sys.path.insert(0, SCRIPTS)
from forgerun import migrations  # noqa: E402

FAILS = []


def check(desc, got, want):
    ok = got == want
    print("%s %s" % ("PASS" if ok else "FAIL", desc))
    if not ok:
        print("   got:  %r\n   want: %r" % (got, want))
        FAILS.append(desc)


def true(desc, cond):
    check(desc, bool(cond), True)


tmp = tempfile.mkdtemp(prefix="wf-diag-")
try:
    state = os.path.join(tmp, "state")
    os.makedirs(state)
    os.environ.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")    # no personal git configuration
    subprocess.run(["git", "init", "-q", "--bare", "--template=", os.path.join(state, "repo.git")], check=True)   # the node's store repo
    db_dir = os.path.join(state, "repo.git", "wellforge", "run-state")
    os.makedirs(db_dir)
    rel = os.path.join(tmp, "release")
    os.makedirs(rel)
    os.symlink(SCRIPTS, os.path.join(rel, "wellforge"))      # the helper imports only <release>/wellforge

    c = sqlite3.connect(os.path.join(db_dir, "runstate.sqlite3"), isolation_level=None)
    migrations.ensure_schema(c, {"common_dir": os.path.join(state, "repo.git"), "now": "2026-12-16T10:00:00Z",
                                 "created_by": "test", "store_kind": "shared"})
    R, T0 = "run-diag-1", "2026-12-16T10:00:00Z"
    TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"
    SYNV = "wf008c-synthetic-" + "q" * 40
    MARKER = "ROOT-CAUSE-MARKER: controller could not open the attempt's data root"
    REASON = "worker exited before its result: " + "x" * 5800 + " " + MARKER
    c.execute("INSERT INTO plans (plan_sha256, plan_schema, tier, content, provenance, stored_at) VALUES (?, 'p/1', "
              "'production', x'7b7d', '{}', ?)", ("p" * 64, T0))
    c.execute("INSERT INTO runs (run_id, kind, feature, command, plan_sha256, state, state_reason, result, repository_id, "
              "created_at, closed_at) VALUES (?, 'native', 'specs/0001-accept', 'native', ?, 'closed', 'partial', 'partial', "
              "'repo', ?, ?)", (R, "p" * 64, T0, "2026-12-16T10:05:00Z"))
    for tid, ref, st in (("t-prep", "prepare", "succeeded"), ("t-exec", "execute", "failed")):
        c.execute("INSERT INTO tasks (task_id, run_id, ref, ref_kind, state, state_reason) VALUES (?, ?, ?, 'step', ?, ?)",
                  (tid, R, ref, st, None if st == "succeeded" else "attempt_failed"))
    c.execute("INSERT INTO attempts (attempt_id, task_id, seq, fence_token, state, state_reason, created_at, ended_at) "
              "VALUES ('a-prep', 't-prep', 1, 1, 'succeeded', NULL, ?, ?)", (T0, T0))
    c.execute("INSERT INTO attempts (attempt_id, task_id, seq, fence_token, state, state_reason, created_at, ended_at) "
              "VALUES ('a-exec', 't-exec', 1, 1, 'failed', 'worker_failed', ?, ?)", (T0, "2026-12-16T10:04:00Z"))
    detail = {"class": "failed", "refusal_code": "worker_exit", "message": REASON, "api_key": "not-a-real-key-but-named-so"}
    c.execute("INSERT INTO deliveries (delivery_id, task_id, attempt_id, input_sha, harness_outcome, delivery_outcome, detail, "
              "recorded_at) VALUES ('d-exec', 't-exec', 'a-exec', 'in', 'error', 'rejected', ?, ?)", (json.dumps(detail), T0))
    # a succeeded verifier-style attempt delivers nothing (`discarded`): never reported as a failure
    c.execute("INSERT INTO deliveries (delivery_id, task_id, attempt_id, input_sha, harness_outcome, delivery_outcome, detail, "
              "recorded_at) VALUES ('d-prep', 't-prep', 'a-prep', 'in', 'verifier:0', 'discarded', NULL, ?)", (T0,))
    j = "INSERT INTO journal (at, type, run_id, task_id, attempt_id, data) VALUES (?, ?, ?, ?, ?, ?)"
    c.execute(j, (T0, "task.completed", R, "t-exec", "a-exec", json.dumps({"detail": {"class": "failed", "why": REASON}})))
    c.execute(j, (T0, "execution.event", R, "t-exec", "a-exec", json.dumps({"type": "assistant",
                                                                             "text": "MODEL-OUTPUT-SENTINEL"})))
    c.execute("INSERT INTO attempt_authorizations (attempt_id, run_id, record_id, record_digest, request_sha256, procedure, "
              "attempt_seq, expires_at, consumed_at) VALUES ('a-exec', ?, ?, ?, ?, 'native-execute', 1, "
              "'2026-12-16T12:00:00Z', ?)", (R, "r" * 32, "d" * 64, "s" * 64, T0))
    c.execute("INSERT INTO credential_exposures (exposure_id, attempt_id, grant_name, source_kind, declared_lifetime, "
              "declared_revocation, scope_note, profile, recorded_at) VALUES ('e1', 'a-exec', 'WF008C_SYNTHETIC', 'vault', "
              "'static', 'manual', 'synthetic', 'wf008c-synthetic', ?)", (T0,))
    c.close()
    adir = os.path.join(state, "attempts", R, "a-exec")
    os.makedirs(adir)
    with open(os.path.join(adir, "output.log"), "w") as f:
        f.write('{"type":"probe","line":"{\\"result\\":\\"match\\"}"}\n')
        f.write("MODEL-OUTPUT-SENTINEL a model line, never collected\n")
        f.write("Traceback (most recent call last):\n")
        f.write("ValueError: boom in the controller (token %s, value %s)\n" % (TOKEN, SYNV))
    with open(os.path.join(adir, "result.json"), "w") as f:
        json.dump({"status": "error", "error": {"code": "controller_failed", "message": "see output"}}, f)

    def run(cmd):
        p = subprocess.run([sys.executable, "-I", "-S", "-B", HELPER, cmd, "--release", rel, "--state", state, R],
                           capture_output=True, text=True, timeout=60)
        return p.returncode, p.stdout, p.stderr

    rc, out, err = run("diag")
    check("diag exits 0", (rc, err), (0, ""))
    d = json.loads(out)
    s = d["summary"]
    check("summary: the run's state, result and reason", (s["state"], s["result"], s["state_reason"]),
          ("closed", "partial", "partial"))
    check("exactly the execute attempt is named as failed", [(f["task"], f["attempt_state"], f["delivery_outcome"])
                                                             for f in s["failures"]], [("execute", "failed", "rejected")])
    f0 = s["failures"][0]
    check("its delivery reason is kept WHOLE (the 600-byte status cut of CI run 13 lost it)",
          (f0["delivery_reason"]["message"] == REASON, f0["delivery_reason"]["refusal_code"]), (True, "worker_exit"))
    check("... and the completion's own reason too", f0["completion_reason"].get("why") == REASON, True)
    true("the worker's traceback reaches the failure entry", any("ValueError: boom" in ln for ln in f0["error_lines"] or []))
    check("the worker's result.json", (f0["result"] or {}).get("error", {}).get("code"), "controller_failed")
    check("A1 consumption is part of it", (s["a1_consumed"], d["a1"][0]["procedure"]), (1, "native-execute"))
    check("credential exposures: names only", sorted(d["exposures"][0]), sorted(
        ["attempt_id", "grant_name", "source_kind", "declared_lifetime", "profile", "recorded_at"]))
    true("the run's journal is included", any(e["type"] == "task.completed" for e in d["journal"]))
    true("the adapter's closed-word events are included",
         any(e.get("type") == "probe" for t in d["tasks"] for a in t["attempts"] for e in (a["dir"].get("adapter_events") or [])))
    check("NO token-shaped value anywhere", TOKEN in out, False)
    check("NO synthetic credential value anywhere", SYNV in out, False)
    check("NO model output (execution event payload, non-error output lines)", "MODEL-OUTPUT-SENTINEL" in out, False)
    check("a secret-named key is redacted", f0["delivery_reason"].get("api_key"), None)
    true("... and so is its delivery detail copy", '"api_key": "[redacted]"' in out)
    true("bounded: the whole record stays small", len(out) < 512 * 1024)

    # negative control: what CI run 13 had (facts) does not carry the reason
    rc, out, err = run("facts")
    check("facts exits 0", rc, 0)
    true("NEGATIVE CONTROL: facts loses the root-cause marker (its reason is cut at 200 characters)", MARKER not in out)

    # an unknown run is a clean refusal, never a traceback
    p = subprocess.run([sys.executable, "-I", "-S", "-B", HELPER, "diag", "--release", rel, "--state", state, "nope"],
                       capture_output=True, text=True, timeout=60)
    check("unknown run: exit 1, a JSON refusal", (p.returncode, json.loads(p.stdout).get("error")), (1, "run_not_found"))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

# ── WF-008C D7: the judge's d7 and d7-unauthorized modes on facts documents (pure; `judge`, the guest's own command) ──
def _judge(mode, facts, *extra):
    d = tempfile.mkdtemp(prefix="wf-d7j-")
    try:
        fp = os.path.join(d, "facts.json")
        with open(fp, "w") as fh:
            json.dump(facts, fh)
        r = subprocess.run([sys.executable, "-I", HELPER, "judge", mode, fp, "--slot", "ANTHROPIC_API_KEY",
                            "--host", "api.anthropic.com", "--hv-image", "sha256:hv", *extra], capture_output=True, text=True)
        rows = [ln.split("|", 1) for ln in r.stdout.splitlines() if "|" in ln]
        return r.returncode, rows
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _harness_att(aid, turns, cost, relay=None, models=("claude-haiku-5-5",)):
    return {"attempt_id": aid, "state": "succeeded",
            "relay": relay if relay is not None else [{"host": "api.anthropic.com", "port": 443, "decision": "allowed"},
                                                      {"host": "example.org", "port": 443, "decision": "denied"}],
            "claude": {"subtype": "success", "num_turns": turns, "total_cost_usd": cost, "models": list(models),
                       "usage": {"input_tokens": 100, "output_tokens": 20}}}


def _d7_facts(**over):
    f = {"ok": True, "run": {"run_id": "r1", "state": "closed", "result": "completed"}, "lifecycle_reason": "accepted",
         "head": "a" * 40, "request": {"request_sha256": "d" * 64},
         "tasks": [{"ref": "execute", "state": "succeeded", "attempts": [_harness_att("ae", 3, 0.01)]},
                   {"ref": "review", "state": "succeeded", "attempts": [_harness_att("ar", 2, 0.005)]},
                   {"ref": "prepare", "attempts": [{"attempt_id": "p", "state": "succeeded", "history_checks": ["c"],
                                                    "history_image": "sha256:hv"}]},
                   {"ref": "verify", "attempts": [{"attempt_id": "v", "state": "succeeded", "history_checks": ["c"],
                                                   "history_image": "sha256:hv"}]}],
         "a1": [{"attempt_id": "ae", "record_id": "r-e", "procedure": "native-execute", "consumed_at": "t"},
                {"attempt_id": "ar", "record_id": "r-r", "procedure": "native-review", "consumed_at": "t"}],
         "exposures": [{"attempt_id": "ae", "grant_name": "ANTHROPIC_API_KEY"}, {"attempt_id": "ar", "grant_name": "ANTHROPIC_API_KEY"}]}
    f.update(over)
    return f


rc, rows = _judge("d7", _d7_facts())
check("d7: a complete run passes every infrastructure element (exit 0, no FAIL)", (rc, [t for r, t in rows if r == "FAIL"]), (0, []))
true("d7: the gate verdict is reported as the TASK result, apart from D7",
     any(r == "OBSERVED" and t.startswith("TASK RESULT (not D7)") for r, t in rows))
rc, rows = _judge("d7", _d7_facts(lifecycle_reason="remediation", run={"run_id": "r1", "state": "closed", "result": "partial"}))
check("d7: a remediation verdict is a task result, never a D7 failure", rc, 0)
bad = _d7_facts()
bad["tasks"][0]["attempts"][0]["relay"].append({"host": "telemetry.example", "port": 443, "decision": "allowed"})
check("d7: an allowed connection to another host fails element 3", _judge("d7", bad)[0], 1)
bad = _d7_facts(a1=[_d7_facts()["a1"][0], dict(_d7_facts()["a1"][1], record_id="r-e")])
check("d7: the review consuming the execute's record id fails element 2", _judge("d7", bad)[0], 1)
bad = _d7_facts()
bad["tasks"][0]["attempts"][0]["claude"]["num_turns"] = 6
check("d7: more turns than max_turns + 1 is a stop condition", _judge("d7", bad)[0], 1)
bad = _d7_facts()
bad["tasks"][0]["attempts"][0]["claude"]["total_cost_usd"] = 3.5
check("d7: a CLI-reported cost above the per-run figure is a stop condition", _judge("d7", bad)[0], 1)
bad = _d7_facts()
bad["tasks"][0]["attempts"][0]["claude"]["models"] = ["claude-haiku-5-5", "claude-opus-5-5"]
check("d7: usage for another model fails element 4 (no escalation)", _judge("d7", bad)[0], 1)
bad = _d7_facts(exposures=[])
check("d7: no exposure record fails element 1", _judge("d7", bad)[0], 1)
bad = _d7_facts()
bad["tasks"][0]["attempts"].append(_harness_att("ae2", 1, 0.0))
check("d7: a second harness attempt (a retry) fails", _judge("d7", bad)[0], 1)
n3 = _d7_facts(lifecycle_reason="incomplete", a1=[], exposures=[],
               tasks=[{"ref": "execute", "state": "failed", "attempts": [
                   {"attempt_id": "ae", "state": "failed", "class": "authorization_refused", "relay": [], "claude": None}]}])
check("d7-unauthorized (N3): refused for its authorization, nothing exposed, no provider byte (exit 0)",
      _judge("d7-unauthorized", n3)[0], 0)
bad = dict(n3, exposures=[{"attempt_id": "ae", "grant_name": "ANTHROPIC_API_KEY"}])
check("d7-unauthorized (N3): an exposure without a record fails", _judge("d7-unauthorized", bad)[0], 1)

import importlib.util as _ilu  # noqa: E402
_spec = _ilu.spec_from_file_location("wf008c_node_run_t", HELPER)
_NR = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(_NR)
_log = "\n".join([json.dumps({"type": "system", "subtype": "init", "model": "claude-haiku-5-5"}),
                  json.dumps({"type": "result", "subtype": "error_max_turns", "is_error": True, "num_turns": 5,
                              "result": "MODEL-TEXT-MARKER", "total_cost_usd": 0.0123,
                              "usage": {"input_tokens": 1200, "output_tokens": 80, "service_tier": "standard"},
                              "modelUsage": {"claude-haiku-5-5": {"inputTokens": 1200}}})])
cr = _NR._claude_result(_log)
check("facts: the CLI result line keeps closed fields and numbers (subtype, turns, cost, token counts, models)",
      cr, {"subtype": "error_max_turns", "is_error": True, "num_turns": 5, "total_cost_usd": 0.0123,
           "usage": {"input_tokens": 1200, "output_tokens": 80}, "models": ["claude-haiku-5-5"]})
true("facts: the model's result text is never kept", "MODEL-TEXT-MARKER" not in json.dumps(cr))
check("facts: an attempt without a CLI result line has none", _NR._claude_result("not json\n{}"), None)

print("wf008c-node-diag: %d failed" % len(FAILS))
sys.exit(1 if FAILS else 0)
