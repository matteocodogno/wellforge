#!/usr/bin/env python3
"""The guard-restart diagnostics of the G1 driver (WF-008C integration.md §7.62/§7.63): the restart is observed, and its
journals are captured durably on success, on the timeout and on every failure path, without touching what it observes.

Functional, with stubs: g1-phases-b.sh is sourced in bash with systemctl, the readiness probe, sleep, the sampler and the
capture replaced by recorders, and `guard_restart_observed` is run on three paths (ready in time; not ready in 240 s but
ready during the extra observation; never ready) and `guard_exit` on a failure. Static: what the capture runs.
NEGATIVE CONTROLS (mutants of the driver text, each must fail a check): the timeout path that dies without capturing;
the extra observation removed; a capture that reads argv (`ps -o args`); a capture that queries the user manager as the
service identity (`systemctl --user -M`); a sampler stopped by name (pkill) instead of its PID.
Run: python3 scripts/tests/wf008c-g1-guardcapture.test.py
"""
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
G1 = os.path.join(HERE, "..", "..", "specs", "20261211-controlled-egress", "g1")
FAILS = []


def check(desc, ok):
    print("%s %s" % ("PASS" if ok else "FAIL", desc))
    if not ok:
        FAILS.append(desc)


STUBS = r'''
set -euo pipefail
SRC=/nonexistent; G1="$TMP"; WF_UID=300
source "$PB"
LOG="$TMP/log"; : > "$LOG"
systemctl() { echo "systemctl $*" >> "$LOG"; return 0; }
sleep() { :; }
guard_sampler_start() { echo "sampler-start $1" >> "$LOG"; GUARD_SINCE=1; }
guard_sampler_stop() { echo "sampler-stop" >> "$LOG"; }
guard_capture() { echo "capture $1" >> "$LOG"; }
guard_states() { echo "user@300.service ActiveState=inactive"; }
guard_rescue() { echo "rescue" >> "$LOG"; }
on_exit() { echo "on_exit $1" >> "$LOG"; }
ev() { echo "ev $*" >> "$LOG"; }
die() { echo "die $*" >> "$LOG"; exit 1; }
status_json() { echo '{}'; }
guard_current_canary() { if [ ! -e "$TMP/can" ]; then : > "$TMP/can"; echo old; else echo "${NEWCAN:-new}"; fi; }
canary_judge() { echo '{"problems": []}'; [ "${CJ_RC:-0}" = 0 ]; }
guard_rtdir_inv() { local n=0; [ -e "$TMP/rt" ] && n=$(cat "$TMP/rt"); echo $((n + 1)) > "$TMP/rt"
  if [ "${SAME_RT:-0}" = 1 ]; then echo "0123456789abcdef0123456789abcdef"; else printf '%032x\n' "$((n + 1))"; fi; }
guard_rtdir_mounted() { true; }
guard_rtdir_mark() { GUARD_MARK="$TMP/mark"; : > "$GUARD_MARK"; echo "mark" >> "$LOG"; }
guard_rtdir_cursor() { echo "s=cursor"; }
guard_rtdir_judge() { echo "rtjudge $1 $2 $3" >> "$LOG"; [ "${RTJ_RC:-0}" = 0 ]; }
# the restart removes the marker with the runtime directory, unless the test keeps it
systemctl() { echo "systemctl $*" >> "$LOG"; [ "$*" = "restart wellforge-egress-guard.service" ] && [ "${KEEP_MARK:-0}" != 1 ] && rm -f "$TMP/mark"; return 0; }
N=0
svc_serving() { N=$((N + 1)); [ "$N" -ge "$READY_AFTER" ]; }
wait_for() { local i; for i in 1 2 3; do svc_serving && return 0; done; return 1; }
'''


def run(pb_text, body, ready_after, extra_env=None):
    with tempfile.TemporaryDirectory() as tmp:
        pb = os.path.join(tmp, "pb.sh")
        open(pb, "w").write(pb_text)
        p = subprocess.run(["bash", "-c", STUBS + body], env={"PATH": os.environ["PATH"], "TMP": tmp, "PB": pb,
                                                               "READY_AFTER": str(ready_after), **(extra_env or {})},
                           capture_output=True, text=True)
        log = open(os.path.join(tmp, "log")).read() if os.path.exists(os.path.join(tmp, "log")) else ""
        return p.returncode, log, p.stderr


def scenarios(pb_text, label=""):
    res = {}
    rc, log, err = run(pb_text, "guard_restart_observed", 2)
    res["ok"] = rc == 0 and "a new epoch runs" in log and "runtime directory was recreated" in log and "capture restart-ok" in log and "die" not in log and "sampler-stop" in log \
        and "systemctl restart wellforge-egress-guard.service" in log
    rc, log, err = run(pb_text, "guard_restart_observed", 2, {"NEWCAN": "old"})
    res["same_epoch"] = rc == 1 and "still names the epoch" in log
    rc, log, err = run(pb_text, "guard_restart_observed", 2, {"SAME_RT": "1"})
    res["same_rtdir"] = rc == 1 and "has no new invocation" in log
    rc, log, err = run(pb_text, "guard_restart_observed", 2, {"KEEP_MARK": "1"})
    res["mark_kept"] = rc == 1 and "the synthetic marker survived" in log
    rc, log, err = run(pb_text, "guard_restart_observed", 2, {"RTJ_RC": "1"})
    res["journal_bad"] = rc == 1 and "does not show the old runtime directory stopped" in log and log.count("rtjudge") == 15
    rc, log, err = run(pb_text, "guard_restart_observed", 2)
    res["order"] = "mark" in log and log.index("mark") < log.index("systemctl restart wellforge-egress-guard.service") \
        and "rtjudge s=cursor" in log
    rc, log, err = run(pb_text, "guard_restart_observed", 2, {"CJ_RC": "1"})
    res["unproven"] = rc == 1 and "not proven after the restart" in log
    rc, log, err = run(pb_text, "guard_restart_observed", 6)
    res["late"] = rc == 1 and "became ready by itself" in log and "capture restart-timeout" in log \
        and log.index("capture restart-timeout") < log.index("die ")
    rc, log, err = run(pb_text, "guard_restart_observed", 10 ** 6)
    res["never"] = rc == 1 and "still not ready" in log and "capture restart-timeout" in log \
        and log.index("capture restart-timeout") < log.index("die ") and "rescue" not in log
    rc, log, err = run(pb_text, "guard_exit 1", 1)
    order = [x.split()[0] + " " + (x.split()[1] if len(x.split()) > 1 else "") for x in log.splitlines()]
    res["exit"] = ("capture failure-before-rescue" in log and "capture failure-after-rescue" in log
                   and log.index("failure-before-rescue") < log.index("rescue\n") < log.index("failure-after-rescue")
                   and "on_exit 1" in log)
    rc, log, err = run(pb_text, "guard_exit 0", 1)
    res["exit0"] = "capture" not in log and "on_exit 0" in log
    return res


def static(pb_text):
    cap = pb_text[pb_text.index("GUARD_SINCE=\"\"; GUARD_SAMPLER=\"\""):pb_text.index("guard_restart_observed() {")]
    return {
        "no_argv": "-o args" not in cap and "-o cmd" not in cap and "/cmdline" not in cap and "/environ" not in cap,
        "no_identity": "--user" not in cap and " -M " not in cap and "sudo" not in cap and "runuser" not in cap
                       and "setpriv" not in cap,
        "pid_stop": 'kill "$GUARD_SAMPLER"' in cap and "pkill" not in cap and "killall" not in cap,
        "journals": all(x in cap for x in ('"_UID=$WF_UID"', '"USER_UNIT=wellforge-docker.service"',
                                           '"_SYSTEMD_USER_UNIT=wellforge-docker.service"', '-u "user@$WF_UID.service"',
                                           '-u "user-runtime-dir@$WF_UID.service"', "-u systemd-logind.service")),
        "bounded": cap.count("tail -n") >= 5 and "scan_diag_dir" in cap,
    }


def main():
    pb = open(os.path.join(G1, "g1-phases-b.sh")).read()
    res = scenarios(pb)
    check("ready in time: restart issued, capture restart-ok, sampler stopped, no die", res["ok"])
    check("ready but the record still names the old epoch: the phase fails", res["same_epoch"])
    check("ready but a canary unproven by provenance: the phase fails", res["unproven"])
    check("ready but user-runtime-dir has the same invocation: the phase fails", res["same_rtdir"])
    check("ready but the synthetic marker survived the restart: the phase fails", res["mark_kept"])
    check("ready but PID 1's journal never shows stop-before-start: retried 15 times, then the phase fails", res["journal_bad"])
    check("the marker is written and the journal cursor taken before the restart command", res["order"])
    check("timeout then ready during the extra observation: recorded as a late recovery, captured, then the phase dies",
          res["late"])
    check("never ready: recorded, captured before die, no intervention (no rescue) inside the observation", res["never"])
    check("guard_exit on failure: capture before the rescue and after it, then on_exit", res["exit"])
    check("guard_exit on success: no capture", res["exit0"])
    st = static(pb)
    check("capture reads command names only (no argv, no environment)", st["no_argv"])
    check("capture never acts as the service identity (no systemctl --user/-M, sudo, runuser, setpriv)", st["no_identity"])
    check("sampler stopped by its own PID, never by name", st["pid_stop"])
    check("capture includes the system units, the identity's journal, the user manager's and dockerd/rootlesskit's",
          st["journals"])
    check("capture is bounded and secret-scanned", st["bounded"])
    phases = open(os.path.join(G1, "g1-phases-b.sh")).read()
    check("the guard phase restarts the guard only through guard_restart_observed (and the failed-start fault injection)",
          "  guard_restart_observed\n" in phases
          and len(re.findall(r"systemctl restart wellforge-egress-guard\.service", phases)) == 2
          and "systemctl restart wellforge-egress-guard.service > \"$G1/work/guard-failstart.txt\"" in phases
          and "systemctl restart wellforge-egress-guard.service" in phases[phases.index("guard_restart_observed() {"):])

    fs = phases[phases.index("# §7.64 failed start"):phases.index('ev guard PASS "failed start: with the fault removed')]
    check("failed start: the fault is a runtime drop-in under /run for user@<service uid> only, removed before judging",
          'fd="/run/systemd/system/user@$WF_UID.service.d"' in fs and 'rm -f "$fd/zz-wf-g1-failstart.conf"' in fs
          and fs.index('rm -f "$fd/zz-wf-g1-failstart.conf"') < fs.index("die guard \"failed start: user@")
          and "/etc/systemd" not in fs and "user@.service.d" not in fs)
    check("failed start: judged by the units, the readiness probe AND a closed gateway (no dispatch), not the status alone",
          "! svc_serving" in fs and "! client ping" in fs and '[ "$ns" != active ]' in fs)
    mc = phases[phases.index("guard_mark_clear() {"):phases.index("guard_rtdir_cursor() {")]
    check("the marker is removed on every exit path, only at its exact unique path (no glob, no other file)",
          "guard_exit() { local rc=\"$1\"; guard_fault_clear; guard_mark_clear;" in phases
          and "^/run/user/[0-9]+/\\.wf-g1-rtdir-[0-9a-f]{32}$" in mc and 'rm -f -- "$GUARD_MARK"' in mc and "*" not in mc)
    mk = phases[phases.index("guard_rtdir_mark() {"):phases.index("guard_mark_present() {")]
    check("the marker is unique (128 random bits), created exclusively (noclobber), root-owned 0600, synthetic content",
          "/dev/urandom" in mk and "set -C" in mk and "umask 077" in mk and '"0 0 600 regular file"' in mk
          and "synthetic" in mk)
    def long_pgrep(texts):
        return [m for t in texts for m in re.findall(r"pgrep[^|;&\n]*?-x\s+'?\"?([A-Za-z0-9_.@-]+)", t) if len(m) > 15]
    drv = [open(os.path.join(G1, f)).read() for f in ("g1-guest.sh", "g1-phases-a.sh", "g1-phases-b.sh")]
    check("no pgrep -x pattern longer than the kernel's 15-character comm anywhere in the driver (it could never match)",
          long_pgrep(drv) == [])
    check("NEGATIVE mutant caught: a 23-character pgrep -x pattern is reported",
          long_pgrep(['! pgrep -u "$WF_UID" -x containerd-shim-runc-v2 > /dev/null']) == ["containerd-shim-runc-v2"])
    check("the shim is matched by its truncated comm, command names only",
          "guard_shim_running() { ps -u \"$WF_UID\" -o comm= 2>/dev/null | grep -qx 'containerd-shim'; }" in phases
          and phases.count("! guard_shim_running") == 2)
    mk2 = phases[phases.index("guard_rtdir_mark() {"):phases.index("guard_mark_present() {")]
    check("the marker is never chowned (a symlink swap cannot redirect a chown) and must not be a symlink",
          "chown" not in mk2 and '[ ! -L "$GUARD_MARK" ]' in mk2)
    check("dispatch after the restarts and recovery after a mid-attempt guard restart are judged by the run's facts",
          "judge guard accepted" in phases and "judge guard restart" in phases)

    def mutant(desc, old, new, key, kind="scen"):
        assert old in pb, desc
        m = pb.replace(old, new, 1)
        r = scenarios(m) if kind == "scen" else static(m)
        check("NEGATIVE mutant caught: %s" % desc, not r[key])
    mutant("timeout dies without capture", "  guard_sampler_stop; guard_capture restart-timeout\n", "  guard_sampler_stop\n", "never")
    mutant("no extra observation", '  while [ "$extra" -lt 360 ] && ! svc_serving; do', '  while false; do', "late")
    mutant("capture reads argv", "ps -u \"$WF_UID\" -o comm= 2>/dev/null | sort | uniq -c || true",
           "ps -u \"$WF_UID\" -o args= 2>/dev/null || true", "no_argv", "static")
    mutant("capture as the service identity", "  guard_states > \"$d/states.txt\" 2>&1 || true",
           "  guard_states > \"$d/states.txt\" 2>&1 || true\n  systemctl --user -M wellforge@ status > \"$d/u.txt\" || true",
           "no_identity", "static")
    mutant("sampler stopped by name", 'kill "$GUARD_SAMPLER" 2>/dev/null || true', "pkill -f guard-sampler || true",
           "pid_stop", "static")
    mutant("epoch rotation not required", '[ "$(guard_current_canary)" != "$c0" ] ||', 'true ||', "same_epoch")
    mutant("new invocation not required", '[ "$r1" != "$r0" ] \\\n', 'true \\\n', "same_rtdir")
    mutant("marker survival not checked", '! guard_mark_present || die guard', 'true || die guard', "mark_kept")
    mutant("journal order not judged", 'until guard_rtdir_judge "$jc" "$r0" "$r1" "$rj"', 'until true', "journal_bad")
    mutant("marker written after the restart", '  guard_rtdir_mark || die guard', '  true || die guard', "order")
    mutant("exit path without capture", "guard_capture failure-before-rescue; guard_rescue", "guard_rescue", "exit")
    print("\n%d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
