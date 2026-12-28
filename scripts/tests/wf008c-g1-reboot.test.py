#!/usr/bin/env python3
"""The G1 driver's real-reboot step (WF-008C integration.md §7.64.3, driver only).

Judge (`rtdir_boot_start`): after a reboot only the new boot's start record of user-runtime-dir@<uid> is required,
written by PID 1 of the CURRENT boot. Functional (stubbed bash): `phase_rebootpost` passes on a good new boot and fails
when the boot id did not change, the marker survived, the invocation did not change, PID 1's start record is missing,
the epoch did not rotate, the canaries are unproven, the run did not close accepted, or the repeated K7 search finds
the value. Static: the host waits for a NEW boot id (not a time), K7 runs before the reboot, the reboot before evidence.
NEGATIVE CONTROLS: mutants of the judge and of the driver text, each must be caught.
Run: python3 scripts/tests/wf008c-g1-reboot.test.py
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
G1 = os.path.join(HERE, "..", "..", "specs", "20261211-controlled-egress", "g1")
spec = importlib.util.spec_from_file_location("g1node", os.path.join(HERE, "wf008c-g1-node.py"))
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)
FAILS = []
U = "user-runtime-dir@300.service"
I1, B1, B0 = "b" * 32, "1" * 32, "0" * 32


def check(desc, ok):
    print("%s %s" % ("PASS" if ok else "FAIL", desc))
    if not ok:
        FAILS.append(desc)


def rec(inv=I1, boot=B1, pid=1, unit=U, how="mid", result="done"):
    e = {"_PID": str(pid), "UNIT": unit, "INVOCATION_ID": inv, "_BOOT_ID": boot}
    if how == "mid":
        e["MESSAGE_ID"] = M.UNIT_STARTED
    else:
        e["JOB_TYPE"], e["JOB_RESULT"] = "start", result
    return json.dumps(e)


def judge_cases(fn):
    ok = lambda lines, inv=I1, boot=B1: fn(U, inv, boot, lines) == []
    return {
        "good": ok([rec()]), "good_job": ok([rec(how="job")]),
        "none": not ok([]), "other_boot": not ok([rec(boot=B0)]), "not_pid1": not ok([rec(pid=77)]),
        "other_unit": not ok([rec(unit="user@300.service")]), "other_inv": not ok([rec(inv="c" * 32)]),
        "two": not ok([rec(), rec()]), "bad_ids": not ok([rec()], inv="zz"), "failed_job": not ok([rec(how="job", result="failed")]),
        "garbage": not ok([rec(), "{nope"]),
    }


STUBS = r'''
set -uo pipefail
SRC=/nonexistent; G1="$TMP"; WF_UID=300; HELPER="$TMP/helper.py"; SLOT=s; SHOST=h; HID=x
source "$PB"
LOG="$TMP/log"; : > "$LOG"; mkdir -p "$TMP/state" "$TMP/work" "$TMP/evidence"
REBOOT_STATE="$TMP/state/reboot-pre.env"
printf 'RB_BOOT=%s\nRB_INV=%s\nRB_CANARY=%s\nRB_MARK=%s\n' 00000000000000000000000000000000 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa can-old /run/user/300/.wf-g1-rtdir-0123456789abcdef0123456789abcdef > "$REBOOT_STATE"
cat() { if [ "${1:-}" = /proc/sys/kernel/random/boot_id ]; then echo "${BOOT:-11111111-1111-1111-1111-111111111111}"; else command cat "$@"; fi; }
need() { :; }; load_node() { :; }; skip_if_done() { :; }; sleep() { :; }
wait_for() { shift; "$@"; }
svc_serving() { [ "${SERVING:-1}" = 1 ]; }
guard_capture() { echo "capture $1" >> "$LOG"; }
units_active() { true; }
systemctl() { echo active; }
guard_rtdir_inv() { echo "${INV1:-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb}"; }
guard_mark_present() { [ "${MARK_KEPT:-0}" = 1 ]; }
guard_mark_clear() { :; }
guard_rtdir_mounted() { true; }
journalctl() { echo '{}'; }
canary_judge() { echo '{"problems": []}'; [ "${CJ_RC:-0}" = 0 ]; }
guard_current_canary() { echo "${NEWCAN:-can-new}"; }
fn() { echo '{}'; }
authorized_run() { echo "run1 digest1"; }
wait_closed() { :; }; facts() { :; }
judge() { echo "judge $*" >> "$LOG"; [ "${JUDGE_RC:-0}" = 0 ]; }
left_wf() { :; }
k7_search() { echo "k7_search $1" >> "$LOG"; [ "${K7_RC:-0}" = 0 ] || die "$1" "found"; }
mark() { echo "mark $1" >> "$LOG"; }
on_exit() { :; }
ev() { echo "ev $*" >> "$LOG"; }
die() { echo "die $*" >> "$LOG"; exit 1; }
status_json() { echo '{}'; }
'''
HELPER = 'import sys, os\nprint("{}")\nsys.exit(int(os.environ.get("RTB_RC", "0")))\n'


def run(pb_text, env=None):
    with tempfile.TemporaryDirectory() as tmp:
        pb = os.path.join(tmp, "pb.sh")
        open(pb, "w").write(pb_text)
        open(os.path.join(tmp, "helper.py"), "w").write(HELPER)
        # the phase calls /usr/bin/python3 -I "$HELPER": run it through the caller's python instead when absent
        text = pb_text.replace("/usr/bin/python3 -I \"$HELPER\" rtdirboot", "%s -I \"$HELPER\" rtdirboot" % sys.executable)
        open(pb, "w").write(text)
        p = subprocess.run(["bash", "-c", STUBS + "phase_rebootpost"],
                           env={"PATH": os.environ["PATH"], "TMP": tmp, "PB": pb, **(env or {})}, capture_output=True, text=True)
        log = open(os.path.join(tmp, "log")).read() if os.path.exists(os.path.join(tmp, "log")) else ""
        return p.returncode, log


def scen(pb_text):
    r = {}
    rc, log = run(pb_text)
    r["ok"] = rc == 0 and "mark reboot" in log and "a real reboot: new boot id" in log and "runtime directory was recreated" in log \
        and "a new epoch runs" in log and "judge reboot accepted" in log and "k7_search K7" in log \
        and log.index("judge reboot accepted") < log.index("k7_search K7") and "capture reboot-ok" in log
    rc, log = run(pb_text, {"BOOT": "00000000-0000-0000-0000-000000000000"}); r["same_boot"] = rc == 1 and "no new boot" in log
    rc, log = run(pb_text, {"MARK_KEPT": "1"}); r["mark"] = rc == 1 and "marker survived the reboot" in log
    rc, log = run(pb_text, {"INV1": "a" * 32}); r["inv"] = rc == 1 and "has no new invocation" in log
    rc, log = run(pb_text, {"RTB_RC": "1"}); r["journal"] = rc == 1 and "did not record the runtime directory's start" in log
    rc, log = run(pb_text, {"NEWCAN": "can-old"}); r["epoch"] = rc == 1 and "still names the epoch" in log
    rc, log = run(pb_text, {"CJ_RC": "1"}); r["canaries"] = rc == 1 and "canaries are not proven" in log
    rc, log = run(pb_text, {"JUDGE_RC": "1"}); r["run"] = rc == 1 and "did not close accepted" in log
    rc, log = run(pb_text, {"K7_RC": "1"}); r["k7"] = rc == 1 and "die K7" in log and "mark reboot" not in log
    rc, log = run(pb_text, {"SERVING": "0"}); r["ready"] = rc == 1 and "not serving within 300 s" in log and "capture reboot-not-ready" in log
    return r


def main():
    jc = judge_cases(M.rtdir_boot_start)
    for k, d in (("good", "a start record of the new invocation by PID 1 of this boot: accepted"),
                 ("good_job", "JOB_TYPE/JOB_RESULT encoding: accepted"), ("none", "no start record: refused"),
                 ("other_boot", "a record from another boot: refused"), ("not_pid1", "not written by PID 1: refused"),
                 ("other_unit", "another unit's record: refused"), ("other_inv", "another invocation's record: refused"),
                 ("two", "two start records: refused"), ("bad_ids", "malformed ids: refused"),
                 ("failed_job", "a start job that did not finish: refused"), ("garbage", "an unreadable line: refused")):
        check("judge: " + d, jc[k])
    src = open(os.path.join(HERE, "wf008c-g1-node.py")).read()
    fsrc = src[src.index("def rtdir_boot_start("):src.index("\ndef canary_provenance(")]

    def jmut(desc, old, new, key):
        assert old in fsrc, desc
        ns = {"json": json, "re": re, "UNIT_STARTED": M.UNIT_STARTED}
        exec(fsrc.replace(old, new, 1), ns)
        check("NEGATIVE judge mutant caught: %s" % desc, not judge_cases(ns["rtdir_boot_start"])[key])
    jmut("boot not bound", 'if e.get("_BOOT_ID") != boot_id:', "if False:", "other_boot")
    jmut("PID 1 not required", 'str(e.get("_PID")) != "1" or ', "", "not_pid1")
    jmut("count not exact", "if starts != 1:", "if starts < 1:", "two")

    pb = open(os.path.join(G1, "g1-phases-b.sh")).read()
    r = scen(pb)
    for k, d in (("ok", "a good new boot: every fact proven, the run accepted, then K7 searched again, marked done"),
                 ("same_boot", "the boot id did not change: fails"), ("mark", "the marker survived: fails"),
                 ("inv", "the runtime-dir invocation did not change: fails"), ("journal", "PID 1's start record missing: fails"),
                 ("epoch", "the epoch did not rotate: fails"), ("canaries", "a canary unproven: fails"),
                 ("run", "the authorized run not accepted: fails"), ("k7", "the repeated K7 search finds the value: fails"),
                 ("ready", "not serving after the reboot: captured, then fails")):
        check("rebootpost: " + d, r[k])

    def mut(desc, old, new, key):
        assert old in pb, desc
        check("NEGATIVE driver mutant caught: %s" % desc, not scen(pb.replace(old, new, 1))[key])
    mut("boot id not compared", '&& [ "$b" != "$RB_BOOT" ] ||', "||", "same_boot")
    mut("marker not checked", '! guard_mark_present || die reboot', 'true || die reboot', "mark")
    mut("epoch not checked", '[ "$(guard_current_canary)" != "$RB_CANARY" ] ||', 'true ||', "epoch")
    mut("no repeated K7", "  k7_search K7\n  ev K7 INFO \"searched again", "  ev K7 INFO \"searched again", "ok")

    # QE F1: the REAL guard_capture, not a stub, must write a diag directory in both reboot phases
    cap_stubs = STUBS.replace('guard_capture() { echo "capture $1" >> "$LOG"; }\n', "")
    cap_stubs += (r'install() { local a; for a in "$@"; do case "$a" in /*) command mkdir -p "$a";; esac; done; }' "\n"
                  r"journalctl() { echo j; }; loginctl() { :; }; ps() { :; }; stat() { :; }; du() { echo '1 x'; }" "\n"
                  r'scan_diag_dir() { echo "scan $2" >> "$LOG"; }' "\n")

    def capture_runs(pb_text, phase):
        with tempfile.TemporaryDirectory() as tmp:
            pbp = os.path.join(tmp, "pb.sh")
            open(pbp, "w").write(pb_text.replace("/usr/bin/python3 -I \"$HELPER\" rtdirboot", "%s -I \"$HELPER\" rtdirboot" % sys.executable))
            open(os.path.join(tmp, "helper.py"), "w").write(HELPER)
            extra = 'guard_rtdir_mark() { GUARD_MARK=/run/user/300/.wf-g1-rtdir-0123456789abcdef0123456789abcdef; }\n'
            subprocess.run(["bash", "-c", cap_stubs + extra + phase], env={"PATH": os.environ["PATH"], "TMP": tmp, "PB": pbp},
                           capture_output=True, text=True)
            d = os.path.join(tmp, "evidence", "diag")
            return sorted(os.listdir(d)) if os.path.isdir(d) else []
    pre_dirs, post_dirs = capture_runs(pb, "phase_rebootpre"), capture_runs(pb, "phase_rebootpost")
    check("rebootpre writes a real diagnostic capture (guard-reboot-before-*)", any(x.startswith("guard-reboot-before-") for x in pre_dirs))
    check("rebootpost writes a real diagnostic capture (guard-reboot-ok-*)", any(x.startswith("guard-reboot-ok-") for x in post_dirs))
    nopre = pb.replace("  GUARD_SINCE=$(( $(date +%s) - 300 ))", "  :", 1)
    check("NEGATIVE mutant caught: without a journal start the capture writes nothing",
          not any(x.startswith("guard-reboot-before-") for x in capture_runs(nopre, "phase_rebootpre")))

    host = open(os.path.join(G1, "g1-host.sh")).read()
    phases = re.search(r"^POST_PHASES=\(([^)]*)\)", host, re.M).group(1).split()
    check("POST_PHASES: wiring and k7 before reboot, reboot before evidence/final/revoke",
          phases.index("wiring") < phases.index("k7") < phases.index("reboot") < phases.index("evidence") < phases.index("final")
          < phases.index("revoke"))
    rb = host[host.index("\nreboot)\n"):host.index("\ncollect)\n")]
    check("host step: rebootpre, then the guest's own systemctl reboot, then a wait for a NEW boot id, then rebootpost",
          rb.index('"$0" guest rebootpre') < rb.index("lsh sudo /usr/bin/systemctl reboot") < rb.index('[ "$b1" != "$b0" ]')
          < rb.index('"$0" guest rebootpost') and "-lt 600" in rb and "die \"the guest did not come back" in rb)
    check("host step: the reboot runs inside the guest (no limactl stop/start, no host change)",
          "limactl stop" not in rb and "limactl start" not in rb and "lsh sudo /usr/bin/systemctl reboot" in rb)
    check("both post loops dispatch the host-driven reboot", 'if [ "$1" = reboot ]; then "$0" reboot' in host
          and 'guest_phase "$p" ||' in host and "post_diagnostic guest_phase" in host)
    pre = pb[pb.index("phase_rebootpre() {"):pb.index("phase_rebootpost() {")]
    check("rebootpre: needs guard, wiring and k7; idle serving node; marker kept for the reboot (cleared from the trap's view)",
          "need guard wiring k7" in pre and "svc_serving" in pre and "left_wf" in pre and 'GUARD_MARK=""' in pre
          and pre.index("guard_rtdir_mark") < pre.index('GUARD_MARK=""') and "guard_capture reboot-before" in pre)
    print("wf008c-g1-reboot: %d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
