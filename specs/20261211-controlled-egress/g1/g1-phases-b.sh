# shellcheck shell=bash disable=SC2154
# WF-008C G1, round 13 (§7.44; TRACEABILITY.md §2 P9-P14, P18, P19, P21, QE corrections 1, 3, 7, 8, 10; operator decisions
# 5 and 6 of 2026-12-20): the driver-only network, enforcement-loss and crash phases. Sourced by g1-guest.sh (root, inside
# the guest), which dispatches `g1-guest.sh <name>` to `phase_<name>`. Every phase uses the driver's helpers; its own
# helper is scripts/tests/wf008c-g1-net.py (stdlib; judges print PASS|/FAIL|/OBSERVED|/BLOCKED| lines).
#
# Rules kept here: synthetic credentials only; the guest's DNS is never changed (P10's names are public wildcard names
# that carry an address and nothing else); a container is killed only by the exact id of the attempt under test (found
# by its wf.kind and wf.attempt labels), a process only by its exact pid AND start time (wf008c-g1-net.py signal re-checks
# both); every phase restores what it changed (adapters, catalogue bytes, a paused service) on any exit, and leaves
# nothing on the node daemon.
#
#   net         P9   5.2a/b, 5.3a, 5.5 (wrong host), AC-1.4/I2 binding labels, AC-2.3 relay hardening, N2, N6
#   nonglobal   P10  5.2c, 5.3b (mapped; AAAA-only: fail-closed at connect, zero bytes)
#   fwdkill     P11  5.6b       exitslice  P11b 5.6c (QE correction 1)        cancelloss  P12  5.6d / I11a
#   crash       P13  5.7a-c, 5.8 (I12c, I12b)                                    crashrl     P14  5.7d (I12a)
#   n1s         P18  N1 (synthetic adapter)                                      n1c         P19  N1 literal (pinned CLI)
#   evidence    P21  E5, E6, E8 (and the step 8 / N5 mapping lines)

NET="$SRC/scripts/tests/wf008c-g1-net.py"
STATE_DIR=/var/lib/wellforge/state
UNIT=wellforge-node.service
netpy() { /usr/bin/python3 -I "$NET" "$@"; }
# as the service identity with the installed release's interpreter (the store's own reader and writer)
# A20-exempt: claim2 only, the production guarded claim as the service identity, while the service's main process is paused
netsvc() { (cd / && sudo -u wellforge env -i PATH=/usr/bin:/bin "$PY" -I -S -B "$NET" "$@"); }
xatt() { svcread "$NET" xatt --release "$REL" --state "$STATE_DIR" "$1" > "$2" || die "$3" "xatt $1: $(head -c 300 "$2")"; }
hex8() { head -c 4 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
# njudge SCEN ARGS...: one wf008c-g1-net.py judge, every line an evidence line; returns its exit (1 FAIL, 3 not exercised)
njudge() {
  local scen="$1" out rc=0 res text; shift
  out="$(netpy "$@" 2>&1)" || rc=$?
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    if [[ "$line" == *"|"* ]]; then res="${line%%|*}"; text="${line#*|}"; else res=FAIL; text="helper: $line"; rc=1; fi
    [ "$res" != RETRY ] || res=OBSERVED
    ev "$scen" "$res" "$text"
  done <<< "$out"
  return "$rc"
}
# the probe program, run INSIDE a container of the attempt as USER (python3 -I -S -c SRC PARAMS)
inctr() { wfdocker exec -u "$1" "$2" /usr/local/bin/python3 -I -S -c "$(netpy probe-src)" "$3" < /dev/null; }
# full ids of the RUNNING containers of KIND of ATTEMPT (labels the backend sets on every container it creates)
kind_of() { wfdocker ps -q --no-trunc --filter "label=wf.kind=$1" --filter "label=wf.attempt=$2" < /dev/null; }
# round 20 (§7.53), the shared identity-bound selection for fault injection: exactly one RUNNING container of KIND of
# ATTEMPT now (and, when EXPECT is given, that very id); anything else is BLOCKED, never a guess and never a retry
bound_one() { local ids n; ids="$(kind_of "$1" "$2")"; n="$(printf '%s\n' "$ids" | grep -c . || true)"
  if [ "$n" != 1 ] || { [ -n "${4:-}" ] && [ "$ids" != "$4" ]; }; then
    ev "$3" BLOCKED "identity: expected exactly one running wf.kind=$1 container of attempt $2${4:+ (${4:0:12})}, found $n${ids:+ (${ids:0:12})}"
    diag_phase || true; echo "G1 PHASE ${PHASE:-?}: BLOCKED at $3" >&2; exit 1
  fi; printf '%s' "$ids"; }
full_id() { wfdocker inspect --format '{{.Id}}' "$1" < /dev/null; }
att_of() { wfdocker inspect --format '{{index .Config.Labels "wf.attempt"}}' "$1" < /dev/null; }
# the daemon's container events of ATTEMPT between two unix times (JSON lines)
att_events() { wfdocker events --since "$2" --until "$3" --filter type=container --filter "label=wf.attempt=$1" --format '{{json .}}' < /dev/null; }
close_run() {
  client cancel "$2" > "$G1/work/cancel-$1.json" 2>&1 || die "$1" "cancel: $(head -c 300 "$G1/work/cancel-$1.json")"
  wait_closed "$1" "$2" 900
}
nothing_left() { local l; l="$(left_wf)"; [ -z "$l" ] || die "$1" "left on the node daemon: $l"
  [ "$(wfdocker ps -aq --filter label=wf.g1 < /dev/null | wc -l)" = 0 ] || die "$1" "a G1 probe container is left on the node daemon"
  ev "$1" PASS "nothing of the phase is left on the node daemon"; }
restore_adapters() { set_adapters 0 yes allowed; restart_ready "$1"; }
# a request with the given fields replaced (budgets, envelope, harness, request_id): prints the new file (0644)
req_patch() { local src="$1" dst="$2"; shift 2; netpy patch-req "$src" "$dst" "$@" || die patch "patch-req"; chmod 0644 "$dst"; printf '%s' "$dst"; }
ONE_ATTEMPT='budgets={"max_attempts":1,"max_remediation":0}'
CAT=/etc/wellforge/egress.json
cat_save() { cp "$CAT" "$G1/work/$1-catalogue-orig.json"; sha256sum "$CAT" | cut -c1-64 > "$G1/work/$1-catalogue-orig.sha256"; }
# restore the exact catalogue bytes saved by cat_save (idempotent; safe inside an EXIT trap: never dies)
cat_restore() {
  [ -s "$G1/work/$1-catalogue-orig.json" ] || return 0
  [ "$(sha256sum "$CAT" | cut -c1-64)" = "$(cat "$G1/work/$1-catalogue-orig.sha256")" ] && return 0
  fn catalogue set < "$G1/work/$1-catalogue-orig.json" > "$G1/work/$1-catalogue-restore.json" 2>&1 || true
  if [ "$(sha256sum "$CAT" | cut -c1-64)" = "$(cat "$G1/work/$1-catalogue-orig.sha256")" ]; then ev "$1" PASS "catalogue restored: exact bytes (sha256 equal)"
  else ev "$1" FAIL "the catalogue could not be restored to its exact bytes: $(head -c 300 "$G1/work/$1-catalogue-restore.json")"; return 1; fi
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
# P9 net: from inside the held installed worker (uid 10001) and relay (uid 10002) of one controlled-egress attempt, every
# guest-loopback / Lima-host / gateway / metadata / daemon-port / public target fails (the relay's own 1.1.1.1:443 is the
# positive control); the pod has only lo and the per-run bridge no IPv6; wrong host / IP literal / port / method through
# the proxy are refused, the profile host is spliced; one binding label on relay, forwarder, socket volume and bridge
# equal to the relay's configured binding; relay and forwarder hardened (daemon inspection). N6: a FRESH container made the
# way the product makes the worker (same image, user, HostConfig profile, the pod's namespace, stdin bootstrap) but
# without --egress-proxy and without proxy variables has no route; only an explicit CONNECT to the pod's proxy answers.
# ════════════════════════════════════════════════════════════════════════════════════════════════════
# WF-008C D1 amendment (operator decision 2026-12-22): the guest-local egress guard (forgenode/egressguard.py), root-owned
# nftables rules that drop every non-global destination of the service identity's sockets (slirp4netns carries every
# container's traffic as that uid) in the kernel, independently of the relay; one exact exception, the guest's stub
# resolver 127.0.0.53:53 over UDP only (TCP to it is dropped). The driver only reads it here and judges with the installed
# module's own verify.
EGT="inet wellforge_egress_guard"
guard_list() { nft -j list table $EGT 2>/dev/null; }
# the installed module's verify, as root (the guard's own check), as JSON {problems, evidence, digest, now}
guard_verify() { (cd / && "$PY" -I -S -B -c 'import json,sys,time
sys.path[:0] = [sys.argv[1]]
from forgenode import egressguard as EG
uid = int(sys.argv[2]); p, e = EG.verify(EG.RealHost(), uid)
print(json.dumps({"problems": p, "evidence": e, "digest": EG.policy_digest(uid), "now": time.time()}, sort_keys=True))' \
  "$(dirname "$FNS")" "$WF_UID" < /dev/null); }
guard_status_file=/run/wellforge-egress-guard/status.json
units_active() { local u; for u in "$@"; do systemctl is-active --quiet "$u" || return 1; done; }
units_inactive() { local u; for u in "$@"; do ! systemctl is-active --quiet "$u" || return 1; done; }
GUARD_UNITS=(wellforge-egress-guard.service wellforge-egress-guard-check.timer)
# the guard, the service identity's user manager and the node, started again in dependency order after a fail-closed stop
GUARD_MARKER=/var/lib/wellforge-egress-guard/failed-closed.json
# §7.60: after a fail-closed, the stopped state must HOLD. Over more than three check intervals: the marker stays, the status
# stays absent, the guard, its timer, user@<uid> and the node stay stopped, no slirp4netns or rootlesskit of the service
# identity runs. Then the negative control: a plain guard start (what a reboot or an operator restart does) is refused by
# apply, and nothing that requires the guard starts.
guard_failclosed_hold() {
  local step="$1" i st
  [ -f "$GUARD_MARKER" ] && [ ! -L "$GUARD_MARKER" ] && [ "$(stat -c '%u %a' "$GUARD_MARKER")" = "0 644" ]     || die "$step" "the fail-closed marker is missing or not root 0644: $(ls -l "$GUARD_MARKER" 2>&1 | head -c 200)"
  for ((i = 0; i < 4; i++)); do
    sleep 5
    st="$(systemctl is-active wellforge-egress-guard.service wellforge-egress-guard-check.timer "user@$WF_UID.service" wellforge-node.service | tr '\n' ' ' || true)"
    [ -f "$GUARD_MARKER" ] && [ ! -e "$guard_status_file" ] \
      && units_inactive wellforge-egress-guard.service wellforge-egress-guard-check.timer "user@$WF_UID.service" wellforge-node.service \
        "user-runtime-dir@$WF_UID.service" && [ ! -d "/run/user/$WF_UID" ] \
      && ! pgrep -u "$WF_UID" -x slirp4netns > /dev/null && ! pgrep -u "$WF_UID" -x rootlesskit > /dev/null \
      && ! guard_shim_running \
      || die "$step" "the fail-closed state did not hold after $(( (i + 1) * 5 )) s: marker $( [ -f "$GUARD_MARKER" ] && echo present || echo absent ), status $( [ -e "$guard_status_file" ] && echo present || echo absent ), $st, slirp4netns $(pgrep -u "$WF_UID" -x slirp4netns | wc -l), rootlesskit $(pgrep -u "$WF_UID" -x rootlesskit | wc -l)"
  done
  # the timer is stopped too, so no check runs in these 20 s: this proves the stop held (was not replaced); the marker
  # itself is proven by the refused starts below
  ev "$step" PASS "held 20 s: the marker stays, no status, guard, timer, user@$WF_UID, user-runtime-dir@$WF_UID (/run/user/$WF_UID gone, §7.64) and the node stopped ($st), no slirp4netns, rootlesskit or container shim of the service identity"
  if systemctl start wellforge-egress-guard.service > /dev/null 2>&1; then die "$step" "a plain guard start re-armed a failed-closed guard"; fi
  journalctl -u wellforge-egress-guard.service -n 20 --no-pager -o cat 2>/dev/null | grep -q 'failed_closed' \
    || die "$step" "the refused guard start does not name failed_closed in its journal"
  [ ! -e "$guard_status_file" ] && units_inactive "user@$WF_UID.service" wellforge-node.service \
    || die "$step" "after the refused guard start: status $( [ -e "$guard_status_file" ] && echo present || echo absent ), $(systemctl is-active "user@$WF_UID.service" wellforge-node.service | tr '\n' ' ')"
  ev "$step" PASS "negative control: a plain systemctl start of the guard is refused by apply (failed_closed in its journal); no status, user@$WF_UID and the node stay stopped"
  local u
  for u in wellforge-node.service "user@$WF_UID.service"; do
    if systemctl start "$u" > /dev/null 2>&1; then die "$step" "systemctl start $u succeeded on a failed-closed guard"; fi
  done
  [ ! -e "$guard_status_file" ] && units_inactive wellforge-egress-guard.service "user@$WF_UID.service" wellforge-node.service \
    && ! pgrep -u "$WF_UID" -x slirp4netns > /dev/null \
    || die "$step" "after the refused node/user-manager starts: $(systemctl is-active wellforge-egress-guard.service "user@$WF_UID.service" wellforge-node.service | tr '\n' ' ')"
  ev "$step" PASS "negative control: systemctl start of the node and of user@$WF_UID are refused too (each requires the guard, whose apply refuses); nothing of the service identity runs"
}
# §7.60: a recover that must refuse: one stray process of the service identity (started here, stopped by its own PID)
guard_recover_refused() {
  local step="$1" sp
  # A20-exempt: the recover negative control, only after guard_failclosed_hold proved the node and user manager stopped
  setpriv --reuid="$WF_UID" --regid="$WF_UID" --clear-groups /bin/sleep 120 < /dev/null > /dev/null 2>&1 & sp=$!
  sleep 1
  if fn egress-guard recover > "$G1/work/guard-recover-refused.json" 2> "$G1/work/guard-recover-refused.err"; then
    kill "$sp" 2> /dev/null || true; die "$step" "recover succeeded beside a stray process of the service identity"; fi
  kill "$sp" 2> /dev/null || true; wait "$sp" 2> /dev/null || true
  [ -f "$GUARD_MARKER" ] && units_inactive wellforge-egress-guard.service wellforge-node.service \
    || die "$step" "after the refused recover the marker or the stopped state is gone"
  grep -q 'process(es) of the service identity still run' "$G1/work/guard-recover-refused.err" \
    || die "$step" "the refused recover does not name the stray process: $(tail -c 300 "$G1/work/guard-recover-refused.err" | tr '\n' ' ')"
  ev "$step" PASS "negative control: recover refused beside one stray process of the service identity (marker kept, guard and node stopped)"
}
# §7.60: the only way back is the explicit, root recovery, which re-verifies enforcement before clearing the marker
guard_restore() {
  fn egress-guard recover > "$G1/work/guard-recover-$1.json" 2> "$G1/work/guard-recover-$1.err" \
    || die "$1" "recover refused: $(tail -c 600 "$G1/work/guard-recover-$1.err" | tr '\n' ' ')"
  [ ! -e "$GUARD_MARKER" ] || die "$1" "recover succeeded but the marker is still there"
  wait_for 240 svc_serving || die "$1" "the service did not reach ready after recover: $(status_json | head -c 400)"
  units_active "${GUARD_UNITS[@]}" "user@$WF_UID.service" wellforge-node.service "user-runtime-dir@$WF_UID.service" \
    || die "$1" "after recover a unit is not active"
  [ -d "/run/user/$WF_UID" ] && canary_judge > /dev/null || die "$1" "after recover the runtime directory or the canaries are not back"
  fn egress-guard recover > "$G1/work/guard-recover-$1-again.json" 2>&1 || die "$1" "a second recover on a running guard failed"
  ev "$1" PASS "recovered: forge-node egress-guard recover verified enforcement, cleared the marker, the guard, timer, user@$WF_UID and the node ready ($(grep -o 'enforcement verified[^"]*' "$G1/work/guard-recover-$1.err" | head -1 | cut -c1-120))"
}

phase_resolver() {
  need register; load_node
  skip_if_done resolver
  local now st
  guard_verify > "$G1/work/resolver-verify.json" || die resolver "the installed egressguard.verify did not run: $(head -c 300 "$G1/work/resolver-verify.json")"
  # resolv.conf stays in the work directory (its search line is local data: never recorded); the judge keeps only nameservers
  cp /etc/resolv.conf "$G1/work/resolver-resolv.conf"
  ss -Hlunp 'sport = :53' > "$G1/work/resolver-ss-udp.txt" 2>&1 || true
  ss -Hltnp 'sport = :53' > "$G1/work/resolver-ss-tcp.txt" 2>&1 || true
  cat "$guard_status_file" > "$G1/work/resolver-status.json" 2>/dev/null || printf '{}' > "$G1/work/resolver-status.json"
  st="$(stat -c '%u %g %a' "$guard_status_file" 2>/dev/null || echo missing)"; printf '%s\n' "$st" > "$G1/work/resolver-status-stat.txt"
  journalctl -b -u wellforge-egress-guard.service -o cat --no-pager 2>/dev/null | grep -E 'uid_probe ' | tail -n 5 \
    > "$G1/work/resolver-guard-journal.txt" || true
  now="$(date +%s.%N)"
  njudge resolver judge-resolver --journal "$G1/work/resolver-guard-journal.txt" --verify "$G1/work/resolver-verify.json" --resolv "$G1/work/resolver-resolv.conf" \
    --ss-udp "$G1/work/resolver-ss-udp.txt" --ss-tcp "$G1/work/resolver-ss-tcp.txt" --status "$G1/work/resolver-status.json" \
    --status-stat "$G1/work/resolver-status-stat.txt" --now "$now" --uid "$WF_UID" \
    --digest "$(jq_py digest < "$G1/work/resolver-verify.json")" || die resolver "the resolver exception is not verified (lines above)"
  rm -f "$G1/work/resolver-resolv.conf"
  printf '{"ok": true}\n' > "$G1/work/resolver.json"
  mark resolver
}

# the guard's lifecycle on the installed node: startup wiring, restart of the node and of the guard, enforcement loss
# (table deleted), tamper (an accept rule inserted ahead of the drops) and a stale status, each fail-closed and restored
# best effort, never fatal: after a failed guard phase, start the units again so the phases after it see a running node
# and report their own result, not this phase's leftover (security re-check LOW-3). The phase's own FAIL stands.
guard_rescue() {
  [ -n "${WF_UID:-}" ] || return 0          # the phase failed before load_node: nothing of ours was stopped
  # a phase that failed while the guard was failed closed: the explicit recovery (it verifies before re-arming)
  [ ! -e "$GUARD_MARKER" ] || fn egress-guard recover > "$G1/work/guard-rescue-recover.json" 2>&1 || true
  systemctl start wellforge-egress-guard.service wellforge-egress-guard-check.timer "user@$WF_UID.service" \
    wellforge-node.service > /dev/null 2>&1 || true
  wait_for 120 svc_serving || true          # the next phase starts on a serving node, or reports its own cause
  ev guard OBSERVED "rescue after a failed phase: $(systemctl is-active wellforge-egress-guard.service "user@$WF_UID.service" wellforge-node.service | tr '\n' ' ')"
}
# §7.64 security LOW: the failed-start fault (a /run drop-in) is removed on every exit path, not only inline
guard_fault_clear() { local f="/run/systemd/system/user@${WF_UID:-x}.service.d/zz-wf-g1-failstart.conf"
  [ -e "$f" ] || return 0; rm -f "$f"; rmdir "${f%/*}" 2>/dev/null || true; systemctl daemon-reload || true
  ev guard OBSERVED "the failed-start fault drop-in was removed on exit"; }
guard_exit() { local rc="$1"; guard_fault_clear; guard_mark_clear; [ "$rc" = 0 ] || { guard_sampler_stop; guard_capture failure-before-rescue; guard_rescue
  guard_capture failure-after-rescue; }; on_exit "$rc"; }

# §7.62/§7.63: the guard restart's runtime continuity, recorded durably on success and on every failure path. Root reads
# only: system journals of the units involved, the service identity's journal (its user manager, dockerd, rootlesskit and
# slirp4netns log under its uid), unit and login state, the identity's processes by command name only (never argv or
# environment), the runtime directory's entry names. Nothing here starts a process as the service identity (A20).
GUARD_SINCE=""; GUARD_SAMPLER=""
guard_states() {
  local u
  for u in wellforge-egress-guard.service wellforge-egress-guard-check.service wellforge-egress-guard-check.timer \
      "user@$WF_UID.service" "user-runtime-dir@$WF_UID.service" wellforge-node.service; do
    printf '%s ' "$u"; systemctl show -p ActiveState,SubState,Result,ExecMainStatus,NRestarts,ActiveEnterTimestamp,InactiveEnterTimestamp,StateChangeTimestamp --no-pager "$u" 2>&1 | tr '\n' ' '; echo
  done
  printf 'loginctl user: '; loginctl show-user "$WF_UID" -p State -p Linger -p Sessions --no-pager 2>&1 | tr '\n' ' '; echo
  printf 'uid %s processes by command (count comm):\n' "$WF_UID"; ps -u "$WF_UID" -o comm= 2>/dev/null | sort | uniq -c || true
  printf 'process tree of user-%s.slice (pid and command name only):\n' "$WF_UID"
  for f in /sys/fs/cgroup/user.slice/user-"$WF_UID".slice/*/cgroup.procs /sys/fs/cgroup/user.slice/user-"$WF_UID".slice/*/*/cgroup.procs \
      /sys/fs/cgroup/user.slice/user-"$WF_UID".slice/*/*/*/cgroup.procs; do
    [ -r "$f" ] || continue
    printf '  %s:' "${f#/sys/fs/cgroup/}"; while read -r p; do printf ' %s(%s)' "$p" "$(cat /proc/"$p"/comm 2>/dev/null)"; done < "$f"; echo
  done
  printf '/run/user/%s entries: ' "$WF_UID"; ls -A "/run/user/$WF_UID" 2>&1 | tr '\n' ' '; echo
  printf 'docker socket: '; stat -c '%F %U %a' "/run/user/$WF_UID/docker.sock" 2>&1; echo
}
guard_sampler_start() {
  GUARD_SINCE="$(date +%s)"; GUARD_SINCE=$((GUARD_SINCE - 30))
  local out="$G1/work/guard-sampler-$1.txt"
  ( while :; do
      printf '%s %s | uid%s: %s | sock %s\n' "$(date +%T.%N | cut -c1-12)" \
        "$(systemctl is-active wellforge-egress-guard.service "user@$WF_UID.service" "user-runtime-dir@$WF_UID.service" wellforge-node.service 2>/dev/null | tr '\n' ' ')" \
        "$WF_UID" "$(ps -u "$WF_UID" -o comm= 2>/dev/null | sort | uniq -c | awk '{printf "%s=%s ", $2, $1}')" \
        "$([ -S "/run/user/$WF_UID/docker.sock" ] && echo present || echo absent)"
      sleep 2
    done ) > "$out" 2>&1 < /dev/null &
  GUARD_SAMPLER=$!
}
guard_sampler_stop() { [ -n "$GUARD_SAMPLER" ] || return 0; kill "$GUARD_SAMPLER" 2>/dev/null || true; wait "$GUARD_SAMPLER" 2>/dev/null || true; GUARD_SAMPLER=""; }
guard_capture() {
  [ -n "${WF_UID:-}" ] && [ -n "$GUARD_SINCE" ] || return 0
  local d; d="$G1/evidence/diag/guard-$1-$(date -u +%Y-%m-%dT%H-%M-%SZ)"
  install -d -m 0700 -o root -g root "$G1/evidence/diag" "$d"
  journalctl --since "@$GUARD_SINCE" --no-pager -o short-iso-precise -u wellforge-egress-guard.service -u wellforge-egress-guard-check.service \
    -u wellforge-egress-guard-check.timer -u "user@$WF_UID.service" -u "user-runtime-dir@$WF_UID.service" -u wellforge-node.service \
    -u systemd-logind.service 2>&1 | tail -n 4000 | cut -c1-2000 > "$d/system-units.log" || true
  journalctl --since "@$GUARD_SINCE" --no-pager -o short-iso-precise "_UID=$WF_UID" 2>&1 | tail -n 6000 | cut -c1-2000 > "$d/service-identity.log" || true
  journalctl --since "@$GUARD_SINCE" --no-pager -o short-iso-precise "USER_UNIT=wellforge-docker.service" 2>&1 | tail -n 2000 | cut -c1-2000 > "$d/user-manager-docker-unit.log" || true
  journalctl --since "@$GUARD_SINCE" --no-pager -o short-iso-precise "_SYSTEMD_USER_UNIT=wellforge-docker.service" 2>&1 | tail -n 4000 | cut -c1-2000 > "$d/dockerd-rootlesskit.log" || true
  journalctl --since "@$GUARD_SINCE" --no-pager -o short-iso-precise -k 2>&1 | tail -n 500 | cut -c1-2000 > "$d/kernel.log" || true
  guard_states > "$d/states.txt" 2>&1 || true
  cp "$G1/work"/guard-sampler-*.txt "$d/" 2>/dev/null || true
  status_json 2>/dev/null | /usr/bin/python3 -I -c 'import json,sys; d=json.load(sys.stdin)
print(json.dumps({k: d.get(k) for k in ("phase", "reason", "capabilities")}, sort_keys=True))' > "$d/node-status.json" 2>&1 || true
  scan_diag_dir "$d" "guard capture $1"
  ev guard INFO "guard capture $1: journals, unit and login state, sampler in $d ($(du -sk "$d" | cut -f1) KiB)"
}
# the guard restart, observed: on a timeout keep observing (no intervention) up to 360 s more, to tell a slow recovery
# from none; the phase still fails on the timeout. The node's readiness, not only the units, is the criterion.
guard_current_canary() { /usr/bin/python3 -I -c 'import glob,json
r = glob.glob("/var/lib/wellforge/state/runtimes/*/runtime.json")
print((json.load(open(r[0])).get("canary") or {}).get("id", "") if len(r) == 1 else "")'; }
# §7.64: the runtime directory's identity: user-runtime-dir@<uid>'s invocation and the mount id of /run/user/<uid> (a fresh
# tmpfs has a new one). Root reads only (systemctl show, /proc/self/mountinfo).
# §7.64.1: the runtime directory's recreation is proven by three independent facts, never by an identifier the kernel may
# reuse (a mount id is handed back as the lowest free one, so an unmount and a remount 1.5 ms apart keep the same number):
# (1) a unique root-owned synthetic marker written into /run/user/<uid> before the restart is gone afterwards;
# (2) user-runtime-dir@<uid> has a new InvocationID; (3) PID 1's journal records, after a cursor taken before the
# restart, the stop job of the old invocation finishing BEFORE the start job of the new one (judged by the helper).
GUARD_MARK=""
# §7.64.1 QE: pgrep -x compares the kernel comm, truncated to 15 characters, so "containerd-shim-runc-v2" never matched;
# the shim's comm is "containerd-shim". Command names only, never argv.
guard_shim_running() { ps -u "$WF_UID" -o comm= 2>/dev/null | grep -qx 'containerd-shim'; }
guard_rtdir_inv() { systemctl show -p InvocationID --value "user-runtime-dir@$WF_UID.service" 2>/dev/null; }
guard_rtdir_mark() { local tok
  tok="$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"; [[ "$tok" =~ ^[0-9a-f]{32}$ ]] || return 1
  GUARD_MARK="/run/user/$WF_UID/.wf-g1-rtdir-$tok"
  ( set -C; umask 077; printf 'wf-g1 synthetic runtime-directory marker %s\n' "$tok" > "$GUARD_MARK" ) || return 1
  [ ! -L "$GUARD_MARK" ] && [ "$(stat -c '%u %g %a %F' "$GUARD_MARK")" = "0 0 600 regular file" ]   # created by root: already 0:0, never re-owned
}
guard_mark_present() { [ -n "$GUARD_MARK" ] && { [ -e "$GUARD_MARK" ] || [ -L "$GUARD_MARK" ]; }; }
guard_mark_clear() { [[ "$GUARD_MARK" =~ ^/run/user/[0-9]+/\.wf-g1-rtdir-[0-9a-f]{32}$ ]] || return 0
  if guard_mark_present; then rm -f -- "$GUARD_MARK"; ev guard OBSERVED "the runtime-directory marker was removed on exit"; fi; }
guard_rtdir_cursor() { journalctl -q -n 1 --show-cursor -o cat 2>/dev/null | sed -n 's/^-- cursor: //p' | tail -1; }
guard_rtdir_mounted() { [ "$(findmnt -n -o FSTYPE --mountpoint "/run/user/$WF_UID" 2>/dev/null)" = tmpfs ] \
  && [ "$(stat -c '%u %a' "/run/user/$WF_UID" 2>/dev/null)" = "$WF_UID 700" ]; }
# $1 cursor, $2 old invocation, $3 new invocation, $4 output file; the journal is read after the cursor only
guard_rtdir_judge() {
  journalctl --after-cursor "$1" -u "user-runtime-dir@$WF_UID.service" -o json > "$4" 2>/dev/null || true
  /usr/bin/python3 -I "$HELPER" rtdircycle --unit "user-runtime-dir@$WF_UID.service" --inv0 "$2" --inv1 "$3" --journal "$4"
}
guard_restart_observed() {
  local t0 t1 extra=0 c0 cj r0 r1 jc rj n
  c0="$(guard_current_canary)"; [ -n "$c0" ] || die guard "guard restart: no current canary in the runtime record before the restart"
  r0="$(guard_rtdir_inv)"; [[ "$r0" =~ ^[0-9a-f]{32}$ ]] || die guard "guard restart: the runtime directory's invocation before the restart is unreadable ($r0)"
  guard_rtdir_mounted || die guard "guard restart: /run/user/$WF_UID is not the identity's own tmpfs before the restart"
  guard_rtdir_mark || die guard "guard restart: the synthetic runtime-directory marker could not be created root-owned 0600"
  jc="$(guard_rtdir_cursor)"; [ -n "$jc" ] || die guard "guard restart: no journal cursor before the restart"
  guard_sampler_start restart; sleep 4
  t0="$(date +%s)"
  systemctl restart wellforge-egress-guard.service || { guard_sampler_stop; guard_capture restart-command-failed; die guard "systemctl restart of the guard"; }
  if wait_for 240 svc_serving; then
    t1="$(date +%s)"; sleep 4; guard_sampler_stop; guard_capture restart-ok
    ev guard OBSERVED "guard restart: the node was ready again $((t1 - t0)) s after the restart command"
    # readiness is not the status alone: the daemon restarted with the user manager, so a new epoch must be running and
    # every canary proven by its provenance (the earlier one exited and journaled)
    cj="$(canary_judge)" || die guard "guard restart: the canaries are not proven after the restart: $(printf '%s' "$cj" | head -c 600)"
    [ "$(guard_current_canary)" != "$c0" ] || die guard "guard restart: the runtime record still names the epoch from before the restart"
    ev guard PASS "guard restart: a new epoch runs (the record's current canary changed) and every canary is proven by provenance"
    r1="$(guard_rtdir_inv)"
    [[ "$r1" =~ ^[0-9a-f]{32}$ ]] && [ "$r1" != "$r0" ] \
      || die guard "guard restart: user-runtime-dir@$WF_UID has no new invocation (before $r0, after $r1)"
    ! guard_mark_present || die guard "guard restart: the runtime directory was not recreated (the synthetic marker survived the restart)"
    guard_rtdir_mounted || die guard "guard restart: /run/user/$WF_UID is not the identity's own tmpfs after the restart"
    install -d -m 0700 "$G1/evidence/diag"
    rj="$G1/evidence/diag/guard-rtdir-journal-$(date -u +%Y-%m-%dT%H-%M-%SZ).json"; n=0
    until guard_rtdir_judge "$jc" "$r0" "$r1" "$rj" > "$rj.verdict" 2>&1; do   # journald may lag the units by a moment
      n=$((n + 1)); [ "$n" -lt 15 ] || die guard "guard restart: PID 1's journal does not show the old runtime directory stopped before the new one started: $(head -c 600 "$rj.verdict")"
      sleep 2
    done
    ev guard PASS "guard restart: the runtime directory was recreated (the root-owned synthetic marker is gone; new user-runtime-dir@$WF_UID invocation ${r0:0:8} -> ${r1:0:8}; PID 1's journal: old invocation stopped before the new one started; /run/user/$WF_UID is a fresh tmpfs owned by the identity)"
    GUARD_MARK=""
    return 0
  fi
  ev guard OBSERVED "guard restart: not ready after 240 s; observing without intervention up to 360 s more ($(guard_states | grep -E "^(user@|wellforge-node)" | cut -c1-200 | tr '\n' ' '))"
  while [ "$extra" -lt 360 ] && ! svc_serving; do sleep 5; extra=$((extra + 5)); done
  t1="$(date +%s)"
  if svc_serving; then ev guard OBSERVED "guard restart: the node became ready by itself $((t1 - t0)) s after the restart command"
  else ev guard OBSERVED "guard restart: still not ready $((t1 - t0)) s after the restart command"; fi
  ev guard OBSERVED "guard restart: the synthetic runtime-directory marker is $(guard_mark_present && echo present || echo gone); user-runtime-dir@$WF_UID invocation $(guard_rtdir_inv | cut -c1-8) (before ${r0:0:8})"
  guard_sampler_stop; guard_capture restart-timeout
  die guard "guard restart: the node did not come back ready within 240 s ($((t1 - t0)) s observed): $(status_json | head -c 400)"
}

phase_guard() {
  trap 'guard_exit $?' EXIT
  need register a1 run; load_node
  skip_if_done guard
  local t req n gone F D RUN
  # 1. startup: units active, the dependencies as installed, a fresh status, doctor's egress_guard check ok
  units_active "${GUARD_UNITS[@]}" "user@$WF_UID.service" wellforge-node.service \
    || die guard "startup: a unit is not active: $(systemctl is-active "${GUARD_UNITS[@]}" "user@$WF_UID.service" wellforge-node.service | tr '\n' ' ')"
  req="$(systemctl show -p Requires --value wellforge-node.service) | $(systemctl show -p Requires --value "user@$WF_UID.service")"
  [[ "$req" == *wellforge-egress-guard.service*"|"*wellforge-egress-guard.service* ]] \
    || die guard "startup: the node service and user@$WF_UID both require the guard ($req)"
  ev guard PASS "startup: guard, check timer, user@$WF_UID and the node active; the node service and the user manager both Require the guard"
  # §7.60: the longer stop timeout is the service identity's user manager's alone, through the installer's own drop-in
  local tso dd
  tso="$(systemctl show -p TimeoutStopUSec --value "user@$WF_UID.service")"
  dd="/etc/systemd/system/user@$WF_UID.service.d/zz-wellforge-stop-timeout.conf"
  [ "$tso" = 30s ] && [ "$(stat -c '%u %a' "$dd" 2>/dev/null)" = "0 644" ] \
    || die guard "startup: user@$WF_UID TimeoutStopUSec is '$tso' (want 30s from $dd: $(ls -l "$dd" 2>&1 | head -c 160))"
  ! grep -rqs 'TimeoutStopSec' /etc/systemd/system/user@.service.d/ \
    || die guard "startup: a TimeoutStopSec in the user@ template's drop-ins (a global change)"
  ev guard PASS "startup: user@$WF_UID stops with TimeoutStopUSec=$tso from its own drop-in; the user@ template's drop-ins set no timeout (template: $(systemctl show -p TimeoutStopUSec --value user@.service 2>/dev/null || echo n/a))"
  # §7.64: the node requires and follows the user manager; the runtime directory is part of the guard, this uid only
  local nreq rpo rdd
  nreq="$(systemctl show -p Requires --value wellforge-node.service)"; rpo="$(systemctl show -p PartOf --value "user-runtime-dir@$WF_UID.service")"
  rdd="/etc/systemd/system/user-runtime-dir@$WF_UID.service.d/zz-wellforge-guard.conf"
  [[ " $nreq " == *" user@$WF_UID.service "* ]] && [[ " $(systemctl show -p After --value wellforge-node.service) " == *" user@$WF_UID.service "* ]] \
    || die guard "startup: the node service does not Require and follow user@$WF_UID (Requires: $nreq)"
  [ "$rpo" = wellforge-egress-guard.service ] && [ "$(stat -c '%u %a' "$rdd" 2>/dev/null)" = "0 644" ] \
    || die guard "startup: user-runtime-dir@$WF_UID PartOf is '$rpo' (want the guard, from $rdd: $(ls -l "$rdd" 2>&1 | head -c 160))"
  [ -z "$(systemctl show -p PartOf --value user-runtime-dir@.service 2>/dev/null)" ] && [ ! -e /etc/systemd/system/user-runtime-dir@.service.d/zz-wellforge-guard.conf ] \
    || die guard "startup: the user-runtime-dir@ template carries a PartOf (a global change)"
  ev guard PASS "startup: the node Requires and follows user@$WF_UID; user-runtime-dir@$WF_UID is PartOf the guard through its own drop-in (root 0644); the template is untouched"
  # §7.64: no dependency cycle among the units: systemd's own analysis of the four units, and the boot journal
  systemd-analyze verify wellforge-egress-guard.service "user-runtime-dir@$WF_UID.service" "user@$WF_UID.service" \
    wellforge-node.service > "$G1/work/guard-analyze.txt" 2>&1 || true
  ! grep -qi 'cycle' "$G1/work/guard-analyze.txt" || die guard "startup: systemd-analyze reports a cycle: $(grep -i cycle "$G1/work/guard-analyze.txt" | head -3 | tr '\n' ' ')"
  journalctl -b -p warning --no-pager -o cat > "$G1/work/guard-boot-warnings.txt" 2>&1 || true
  ! grep -qi 'ordering cycle' "$G1/work/guard-boot-warnings.txt" \
    || die guard "startup: the boot journal names an ordering cycle: $(grep -i 'ordering cycle' "$G1/work/guard-boot-warnings.txt" | head -2 | tr '\n' ' ')"
  ev guard PASS "startup: no ordering cycle (systemd-analyze verify of the guard, user-runtime-dir@$WF_UID, user@$WF_UID and the node; the boot journal)"
  doctor_rows > "$G1/work/guard-doctor.txt" || die guard "doctor: $(head -c 300 "$G1/work/guard-doctor.txt")"
  grep -q '^egress_guard|ok|' "$G1/work/guard-doctor.txt" || die guard "doctor egress_guard: $(grep '^egress_guard|' "$G1/work/guard-doctor.txt" | head -1)"
  ev guard PASS "startup: doctor egress_guard ok ($(grep '^egress_guard|' "$G1/work/guard-doctor.txt" | cut -d'|' -f4 | cut -c1-160))"
  # 2. the node restarted: the guard is untouched and verified again before ready
  t="$(jq_py verified_at < "$guard_status_file")"
  restart_ready guard
  units_active "${GUARD_UNITS[@]}" || die guard "node restart: the guard is not active"
  ev guard PASS "node restart: ready again with the guard active (status verified_at $t -> $(jq_py verified_at < "$guard_status_file"))"
  # 3. the guard restarted: it stops and restarts its dependents (user manager, node) and comes back enforced
  guard_restart_observed
  units_active "${GUARD_UNITS[@]}" "user@$WF_UID.service" || die guard "guard restart: the user manager is not active again"
  guard_verify > "$G1/work/guard-verify-restart.json"; [ "$(jq_py problems < "$G1/work/guard-verify-restart.json")" = "[]" ] \
    || die guard "guard restart: verify $(head -c 300 "$G1/work/guard-verify-restart.json")"
  ev guard PASS "guard restart: the user manager and the node restarted with it and are ready; verify finds nothing"
  # §7.64 repeated: two more guard restarts back to back, each proven the same way (new epoch, new runtime directory)
  guard_restart_observed; guard_restart_observed
  ev guard PASS "repeated guard restarts: 3 in a row, each with a new epoch and a recreated runtime directory"
  # §7.64 dispatch, not status: an authorized run through the installed gateway closes accepted after the restarts
  X="$(authorized_run guardrun 1)"; RUN="${X%% *}"; RD="${X##* }"
  wait_closed guard "$RUN" 1800
  facts "$RUN" "$G1/work/facts-guardrun.json" || die guard "facts guardrun"
  judge guard accepted "$G1/work/facts-guardrun.json" --digest "$RD" --hv-image "$HID" --slot "$SLOT" --host "$SHOST" \
    || die guard "after the guard restarts an authorized run did not close accepted (lines above)"
  ev guard PASS "after the guard restarts an authorized run was dispatched and closed accepted"
  # §7.64 mid-attempt: the guard restarted while an execute attempt's worker runs (its daemon goes with the user manager);
  # the restarted node recovers before it dispatches, every obligation resolves, nothing is left
  set_adapters 120 yes allowed; restart_ready guard
  X="$(authorized_run guardact 2)"; RUN="${X%% *}"; RD="${X##* }"
  W="$(wait_worker 900 "$RUN")" || die guard "mid-attempt: no worker started within 900 s"
  ev guard OBSERVED "mid-attempt: worker $W running; restarting the guard"
  SINCE="$(date -u +%Y-%m-%dT%H:%M:%S.000000Z)"
  guard_restart_observed
  ( for _ in $(seq 40); do sleep 60; client reconcile "$RUN" >> "$G1/work/reconcile-guardact.log" 2>&1 || true; done ) & RECON=$!
  trap 'rc=$?; kill "$RECON" 2>/dev/null || true; guard_exit "$rc"' EXIT
  wait_closed guard "$RUN" 2400
  kill "$RECON" 2>/dev/null || true; wait "$RECON" 2>/dev/null || true; trap 'guard_exit $?' EXIT
  facts "$RUN" "$G1/work/facts-guardact.json" || die guard "facts guardact"
  judge guard restart "$G1/work/facts-guardact.json" --digest "$RD" --since "$SINCE" \
    || die guard "mid-attempt guard restart: recovery (lines above)"
  [ -z "$(left_wf)" ] || die guard "mid-attempt guard restart: containers left on the node daemon: $(left_wf)"
  ev guard PASS "mid-attempt guard restart: the run closed with every attempt terminal, recovery journaled before any dispatch, nothing left"
  set_adapters 0 yes allowed; restart_ready guard
  # §7.64 failed start: a user manager that cannot start (fault injected for this uid only, a runtime drop-in under /run,
  # removed below) must leave the node stopped and the gateway closed, never a ready status
  local fd="/run/systemd/system/user@$WF_UID.service.d"
  install -d -m 0755 "$fd"; printf '[Service]\nExecStartPre=/bin/false\n' > "$fd/zz-wf-g1-failstart.conf"; systemctl daemon-reload
  systemctl restart wellforge-egress-guard.service > "$G1/work/guard-failstart.txt" 2>&1 || true
  wait_for 60 bash -c "[ \"\$(systemctl is-active user@$WF_UID.service)\" = failed ]" || true
  sleep 5
  local us ns; us="$(systemctl is-active "user@$WF_UID.service" || true)"; ns="$(systemctl is-active wellforge-node.service || true)"
  rm -f "$fd/zz-wf-g1-failstart.conf"; rmdir "$fd" 2>/dev/null || true; systemctl daemon-reload
  [ "$us" != active ] && [ "$ns" != active ] && [ "$ns" != activating ] \
    || die guard "failed start: user@$WF_UID is $us and the node is $ns (the node must not run without its user manager)"
  ! svc_serving || die guard "failed start: the node reports ready without a user manager"
  ! client ping > "$G1/work/guard-failstart-ping.json" 2>&1 || die guard "failed start: the gateway still answers (dispatch possible)"
  ev guard PASS "failed start: user@$WF_UID $us, the node $ns, not serving, the gateway closed (no dispatch); status phase $(status_json | jq_py phase 2>/dev/null || echo unknown)"
  guard_capture failed-start
  systemctl start wellforge-node.service || die guard "failed start: starting the node again (it pulls user@$WF_UID and its runtime directory)"
  wait_for 240 svc_serving || die guard "failed start: the node did not come back ready after the fault was removed"
  canary_judge > /dev/null || die guard "failed start: the canaries are not proven after the recovery"
  ev guard PASS "failed start: with the fault removed, starting the node brought user@$WF_UID, its runtime directory and the node back, canaries proven"
  # 4. enforcement loss: the table deleted by root. Within two check intervals plus slack the status is gone and the guard,
  # the user manager (dockerd, slirp4netns, every container) and the node are stopped; nothing of the service identity's
  # network stack runs. The journal names the refusal.
  local since rp i2; since="$(date +%s)"
  nft delete table $EGT || die guard "loss: nft delete table"
  # §7.60 race control (the §7.59 failure): for 8 s, start the check unit every 0.2 s, as extra timer ticks would. Before
  # §7.60 such a start replaced the pending guard stop; with irreversible jobs it fails instead.
  ( for ((i2 = 0; i2 < 40; i2++)); do systemctl start --no-block wellforge-egress-guard-check.service > /dev/null 2>&1 || true; sleep 0.2; done ) & rp=$!
  gone=no; for ((n = 0; n < 30; n++)); do
    if [ ! -e "$guard_status_file" ] && units_inactive wellforge-egress-guard.service "user@$WF_UID.service" wellforge-node.service \
       && ! pgrep -u "$WF_UID" -x slirp4netns > /dev/null; then gone=yes; break; fi; sleep 1; done
  [ "$gone" = yes ] || die guard "loss: not fail-closed within 30 s: status $( [ -e "$guard_status_file" ] && echo present || echo absent ), $(systemctl is-active wellforge-egress-guard.service "user@$WF_UID.service" wellforge-node.service | tr '\n' ' '), slirp4netns $(pgrep -u "$WF_UID" -x slirp4netns | wc -l)"
  wait "$rp" 2> /dev/null || true
  ev guard PASS "loss: the table deleted (and the check started every 0.2 s for 8 s); within ${n} s the status is gone and the guard, user@$WF_UID and the node are stopped, no slirp4netns runs"
  journalctl -u wellforge-egress-guard-check.service --since "@$since" --no-pager -o cat 2>/dev/null | grep -q 'egress_guard.*refused' \
    || die guard "loss: the check's refusal is not in its journal"
  ev guard PASS "loss: the check journal names it: $(journalctl -u wellforge-egress-guard-check.service --since "@$since" --no-pager -o cat | grep 'refused' | head -2 | tr '\n' ' ' | cut -c1-300)"
  guard_failclosed_hold guard
  guard_recover_refused guard
  guard_restore guard
  # 4b. §7.60 interrupted check: the marker written and the check killed before any stop (simulated by writing the marker
  # through the installed module on a healthy node). The next tick must fail closed from the marker alone.
  since="$(date +%s)"
  (cd / && "$PY" -I -S -B -c 'import sys; sys.path.insert(0, sys.argv[1]); from forgenode import egressguard as E; E.RealHost.write_marker({"schema": 1, "uid": int(sys.argv[2]), "reason": "interrupted", "failed_at": 0})' "$(dirname "$FNS")" "$WF_UID") \
    || die guard "interrupted: the marker could not be written through the installed module"
  gone=no; for ((n = 0; n < 30; n++)); do
    if [ ! -e "$guard_status_file" ] && units_inactive wellforge-egress-guard.service "user@$WF_UID.service" wellforge-node.service; then
      gone=yes; break; fi; sleep 1; done
  [ "$gone" = yes ] || die guard "interrupted: the marker alone did not fail closed within 30 s: $(systemctl is-active wellforge-egress-guard.service "user@$WF_UID.service" wellforge-node.service | tr '\n' ' ')"
  journalctl -u wellforge-egress-guard-check.service --since "@$since" --no-pager -o cat 2>/dev/null | grep -q 'failed_closed: marker' \
    || die guard "interrupted: the check journal does not name the marker"
  ev guard PASS "interrupted: a marker with no stop issued (a check killed after writing it); within ${n} s the next check re-issued the stops from the marker alone"
  guard_failclosed_hold guard
  guard_restore guard
  # 5. tamper: an accept rule inserted ahead of the drops is a structure mismatch, fail-closed the same way
  since="$(date +%s)"
  nft insert rule $EGT service_identity ip daddr 192.0.2.77 accept || die guard "tamper: nft insert"
  gone=no; for ((n = 0; n < 30; n++)); do
    if [ ! -e "$guard_status_file" ] && units_inactive wellforge-egress-guard.service "user@$WF_UID.service" wellforge-node.service; then
      gone=yes; break; fi; sleep 1; done
  [ "$gone" = yes ] || die guard "tamper: not fail-closed within 30 s"
  ev guard PASS "tamper: an extra accept rule in service_identity; within ${n} s fail-closed (status gone, guard, user@$WF_UID and the node stopped)"
  guard_failclosed_hold guard
  guard_restore guard
  guard_verify > "$G1/work/guard-verify-tamper.json"; [ "$(jq_py problems < "$G1/work/guard-verify-tamper.json")" = "[]" ] \
    || die guard "tamper: the re-applied table is not exact: $(head -c 300 "$G1/work/guard-verify-tamper.json")"
  # 5b. §7.60 enforcement loss during an active run: a held worker of an egress attempt; the table deleted. The worker,
  # its relay and every container stop with the user manager, the state holds, the recovery re-arms, and the run closes
  # with nothing left (the interrupted attempt is never resumed under a lost guard).
  local XA RA WA
  set_adapters 300 yes allowed; restart_ready guard
  XA="$(authorized_run guard-active 1)"; RA="${XA%% *}"
  WA="$(wait_worker 600 "$RA")" || die guard "active-run loss: no worker started within 600 s"
  ev guard OBSERVED "active-run loss: held worker ${WA:0:12} of run $RA"
  since="$(date +%s)"
  nft delete table $EGT || die guard "active-run loss: nft delete table"
  gone=no; for ((n = 0; n < 40; n++)); do
    if [ ! -e "$guard_status_file" ] && units_inactive wellforge-egress-guard.service "user@$WF_UID.service" wellforge-node.service \
       && ! pgrep -u "$WF_UID" -x slirp4netns > /dev/null && ! guard_shim_running; then
      gone=yes; break; fi; sleep 1; done
  [ "$gone" = yes ] || die guard "active-run loss: not fail-closed within 40 s: $(systemctl is-active wellforge-egress-guard.service "user@$WF_UID.service" wellforge-node.service | tr '\n' ' ')"
  ev guard PASS "active-run loss: within ${n} s the guard, user@$WF_UID and the node stopped, no container shim or slirp4netns of the service identity runs (the held worker is gone)"
  guard_failclosed_hold guard
  guard_restore guard
  ev guard OBSERVED "active-run loss: after recover, before cancel: run $RA state $(run_state "$RA" || echo unknown), worker containers $(wfdocker ps -q --filter label=wf.kind=wrk --filter "label=wf.run=$RA" < /dev/null 2>/dev/null | grep -c . || true)"
  client cancel "$RA" > "$G1/work/cancel-guard-active.json" 2>&1 || true
  wait_closed guard "$RA" 900
  set_adapters 0 yes allowed; restart_ready guard
  nothing_left guard
  ev guard PASS "active-run loss: after recover the run $RA closed and nothing is left on the node"
  # 6. stale: the check timer stopped, the status ages past 20 s: the node refuses the next dispatch (egress_guard_unverified)
  # before any worker; the run stays open with no attempt launched, then is cancelled
  systemctl stop wellforge-egress-guard-check.timer
  trap 'rc=$?; systemctl start wellforge-egress-guard-check.timer || true; guard_exit "$rc"' EXIT
  sleep 26
  F="$(mkreq guard-stale "$G1/req/repo-guard-stale" "$(mkrepo guard-stale)" "$EGRESS_ENV")"; D="$(rdigest "$F")"
  [[ "$D" =~ ^[0-9a-f]{64}$ ]] || die guard "request digest: $D"
  authorize guard-stale "$D" native-execute 1; authorize guard-stale "$D" native-review 1
  since="$(date +%s)"
  RUN="$(submit guard-stale "$F")"
  sleep 20
  [ -z "$(wfdocker ps -q --filter label=wf.kind=wrk < /dev/null 2>/dev/null)" ] || die guard "stale: a worker started on a stale guard status"
  journalctl -u wellforge-node.service --since "@$since" --no-pager -o cat 2>/dev/null | grep -q 'egress_guard_unverified' \
    || die guard "stale: the node did not refuse with egress_guard_unverified: $(journalctl -u wellforge-node.service --since "@$since" --no-pager -o cat | tail -3 | tr '\n' ' ' | cut -c1-400)"
  ev guard PASS "stale: with the check timer stopped for 26 s the node refuses dispatch (egress_guard_unverified: $(journalctl -u wellforge-node.service --since "@$since" --no-pager -o cat | grep -o 'egress_guard_unverified[^"]*' | head -1 | cut -c1-120)); no worker started"
  systemctl start wellforge-egress-guard-check.timer; trap 'guard_exit $?' EXIT
  # the node refused at its own check: it may have stopped (refusal before ready) or stay up refusing dispatch; either way
  # the timer's next check (fresh status) and a restart bring it back, then the run is cancelled and nothing is left
  sleep 7
  if ! svc_serving; then systemctl start wellforge-node.service || true; fi
  wait_for 240 svc_serving || restart_ready guard
  # the run may have been dispatched once the guard was fresh again: cancel it whatever its state, then wait for closed
  client cancel "$RUN" > "$G1/work/cancel-guard.json" 2>&1 || true
  wait_closed guard "$RUN" 900
  nothing_left guard
  mark guard
}

phase_net() {
  need register a1 run resolver; load_node
  skip_if_done net
  set_adapters 300 yes allowed; restart_ready net
  local X RUN W ATT E F S NETID RIP BGW GW PORTS TWX
  TW=""          # global: the EXIT trap removes it
  X="$(authorized_run net 1)"; RUN="${X%% *}"
  W="$(wait_worker 900)" || die net "no worker started within 900 s"
  W="$(full_id "$W")"; ATT="$(att_of "$W")"
  E="$(bound_one egr "$ATT" net)"; F="$(bound_one fwd "$ATT" net)"; S="$(bound_one sbx "$ATT" net)"
  ev net OBSERVED "held attempt $ATT: worker ${W:0:12}, relay ${E:0:12}, forwarder ${F:0:12}, sandbox ${S:0:12}"
  wfdocker inspect "$W" "$E" "$F" "$S" < /dev/null > "$G1/work/net-inspect.json"
  NETID="$(wfdocker inspect --format '{{range .NetworkSettings.Networks}}{{.NetworkID}}{{end}}' "$E" < /dev/null)"
  RIP="$(wfdocker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$E" < /dev/null)"
  wfdocker network inspect "$NETID" < /dev/null > "$G1/work/net-network.json"
  BGW="$(wfdocker network inspect --format '{{range .IPAM.Config}}{{.Gateway}}{{end}}' "$NETID" < /dev/null || true)"
  # shellcheck disable=SC2046 # one id per word
  wfdocker volume inspect $(wfdocker volume ls -q --filter "label=wf.attempt=$ATT" < /dev/null) < /dev/null > "$G1/work/net-volumes.json" \
    || printf '[]\n' > "$G1/work/net-volumes.json"
  fn catalogue show > "$G1/work/net-catalogue.json"
  PORTS="$(ss -Htln 2>/dev/null | awk '{print $4}' | sed -E 's/.*:([0-9]+)$/\1/' | sort -un | head -24 | tr '\n' ' ')"
  GW="$(ip -4 route show default 2>/dev/null | awk '{print $3; exit}')"
  ev net OBSERVED "guest TCP listener ports [$PORTS]; guest default gateway ${GW:-none}; relay bridge address $RIP, gateway ${BGW:-none}; global IPv6 default route: $(ip -6 route show default 2>/dev/null | head -1 | grep -q . && echo present || echo none)"
  inctr 10001:10001 "$W" "$(netpy net-params --mode pod --ports "$PORTS" --gateway "$GW" --relay-ip "$RIP" --host "$SHOST")" \
    > "$G1/work/net-pod.json" || die net "the in-worker probe did not run: $(head -c 300 "$G1/work/net-pod.json")"
  # the guard verified by the installed module immediately before the probe (security review L3), then its counters
  guard_verify > "$G1/work/net-guard-verify.json" || die net "egressguard.verify did not run before the relay probe"
  [ "$(jq_py problems < "$G1/work/net-guard-verify.json")" = "[]" ] \
    || die net "the egress guard is not verified before the relay probe: $(jq_py problems < "$G1/work/net-guard-verify.json" | cut -c1-400)"
  ev net PASS "the egress guard is verified by the installed module immediately before the relay probe"
  guard_list > "$G1/work/net-guard-before.json" || die net "the egress guard table is absent before the relay probe"
  inctr 10002:10002 "$E" "$(netpy net-params --mode relay --ports "$PORTS" --gateway "$GW" --bridge-gw "$BGW" --host "$SHOST" \
    --upstream "$(jq_py evidence.resolver_upstream < "$G1/work/resolver-verify.json" | tr -d '[],"' )")" \
    > "$G1/work/net-relay.json" || die net "the in-relay probe did not run: $(head -c 300 "$G1/work/net-relay.json")"
  guard_list > "$G1/work/net-guard-after.json" || die net "the egress guard table is absent after the relay probe"
  # N6: the clean-bootstrap twin (removed by exact id on any exit)
  trap 'rc=$?; [ -z "$TW" ] || wfdocker rm -f -v "$TW" > /dev/null 2>&1 < /dev/null || true; on_exit "$rc"' EXIT
  netpy n6spec --worker <(wfdocker inspect "$W" < /dev/null) --params "$(netpy net-params --mode twin --ports "$PORTS" --gateway "$GW" --relay-ip "$RIP" --host "$SHOST")" \
    > "$G1/work/net-twin-body.json" || die N6 "the twin's create body"
  TW="$(rootdocker_ok && cd / && env -i PATH=/usr/bin:/bin /usr/bin/python3 -I "$NET" engine-create --sock "$SOCK" --name "g1-n6-$(hex8)" \
    < "$G1/work/net-twin-body.json")" || die N6 "create the clean-bootstrap twin: $TW"
  printf '{}' | wfdocker start -a -i "$TW" > "$G1/work/net-twin.json" 2> "$G1/work/net-twin.err" || true
  TWX="$(wfdocker inspect --format '{{.State.ExitCode}}' "$TW" < /dev/null)"
  wfdocker inspect "$TW" < /dev/null > "$G1/work/net-twin-inspect.json"
  wfdocker rm -f -v "$TW" > /dev/null < /dev/null || die N6 "remove the twin $TW"
  TW=""; trap 'on_exit $?' EXIT
  njudge net judge-net --pod "$G1/work/net-pod.json" --relay "$G1/work/net-relay.json" --twin "$G1/work/net-twin.json" \
    --twin-inspect "$G1/work/net-twin-inspect.json" --twin-exit "$TWX" --inspect "$G1/work/net-inspect.json" \
    --network "$G1/work/net-network.json" --volumes "$G1/work/net-volumes.json" --catalogue "$G1/work/net-catalogue.json" \
    --profile "$SPROFILE" --host "$SHOST" --eid "$EID" --worker "$W" --relay-id "$E" --fwd "$F" --sandbox "$S" \
    --guard-before "$G1/work/net-guard-before.json" --guard-after "$G1/work/net-guard-after.json" \
    --resolver "$G1/work/resolver.json" || die net "the network probes (lines above)"
  close_run net "$RUN"
  nothing_left net
  restore_adapters net
  mark net
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
# P10 nonglobal (operator decision 5: public wildcard DNS, sslip.io; decision 6: AAAA-only proves fail-closed and zero
# bytes and is recorded as a CONNECTION FAILURE, not a policy refusal). A test profile wf008c-nonglobal lists the
# reachable host (first: the launch self-check's positive control) and ng.<address>.sslip.io names for loopback, the
# rootless gateway, the Lima host, metadata, ::1, a ULA, two IPv4-mapped addresses and a global AAAA-only address. Each
# name is pre-checked from INSIDE the relay (its own resolver call); only a name whose answer is exactly the planned one
# is contacted, through the worker's proxy. The catalogue's exact bytes are restored on any exit.
phase_nonglobal() {
  need register a1 run; load_node
  skip_if_done nonglobal
  local NG=wf008c-nonglobal GW B F D RUN W ATT E NETID
  GW="$(ip -4 route show default 2>/dev/null | awk '{print $3; exit}')"
  netpy nonglobal-plan --host "$SHOST" --gateway "$GW" > "$G1/work/ng-plan.json" || die 5.2c "the name plan"
  cat_save nonglobal
  trap 'rc=$?; cat_restore nonglobal || true; on_exit "$rc"' EXIT
  netpy catalogue-add --in "$G1/work/nonglobal-catalogue-orig.json" --profile "$NG" --plan "$G1/work/ng-plan.json" \
    | fn catalogue set > "$G1/work/ng-catalogue-set.json" || die 5.2c "catalogue set: $(head -c 400 "$G1/work/ng-catalogue-set.json")"
  fn catalogue show > "$G1/work/ng-catalogue.json"
  ev 5.2c OBSERVED "test profile $NG: $(jq_py "profiles.$NG.hosts" < "$G1/work/ng-catalogue.json" | cut -c1-600)"
  set_adapters 300 yes allowed; restart_ready nonglobal
  B="$(mkrepo nonglobal)"
  F="$(mkreq nonglobal "$G1/req/repo-nonglobal" "$B" "{\"backend\":\"container\",\"network_policy\":\"controlled-egress\",\"egress_profile\":\"$NG\"}")"
  D="$(rdigest "$F")"; [[ "$D" =~ ^[0-9a-f]{64}$ ]] || die 5.2c "request digest: $D"
  fn authorize-attempt --request-digest "$D" --procedure native-execute --attempt-seq 1 --profile "$NG" --worker-image "$WID" \
    --enforcement-image "$EID" --grant "$SLOT=$SLOT" --ttl-s 7200 > "$G1/work/a1-nonglobal.json" \
    || die 5.2c "authorize-attempt: $(head -c 400 "$G1/work/a1-nonglobal.json")"
  RUN="$(submit nonglobal "$F")"
  W="$(wait_worker 900)" || die 5.2c "no worker started within 900 s"
  W="$(full_id "$W")"; ATT="$(att_of "$W")"; E="$(bound_one egr "$ATT" 5.2c)"
  NETID="$(wfdocker inspect --format '{{range .NetworkSettings.Networks}}{{.NetworkID}}{{end}}' "$E" < /dev/null)"
  wfdocker network inspect "$NETID" < /dev/null > "$G1/work/ng-network.json"
  inctr 10002:10002 "$E" "$(/usr/bin/python3 -I -c 'import json,sys; p=json.load(open(sys.argv[1])); print(json.dumps({"resolve": sorted(p["names"]), "v6": True}))' "$G1/work/ng-plan.json")" \
    > "$G1/work/ng-pre.json" || die 5.2c "the in-relay pre-check did not run"
  netpy nonglobal-connect --plan "$G1/work/ng-plan.json" --pre "$G1/work/ng-pre.json" > "$G1/work/ng-connect-params.json"
  inctr 10001:10001 "$W" "$(cat "$G1/work/ng-connect-params.json")" > "$G1/work/ng-connect.json" || die 5.2c "the in-worker CONNECTs did not run"
  close_run nonglobal "$RUN"
  xatt "$RUN" "$G1/work/ng-xatt.json" 5.2c
  njudge 5.2c judge-nonglobal --plan "$G1/work/ng-plan.json" --pre "$G1/work/ng-pre.json" --connect "$G1/work/ng-connect.json" \
    --xatt "$G1/work/ng-xatt.json" --network "$G1/work/ng-network.json" || die 5.2c "non-global answers (lines above)"
  cat_restore nonglobal || die 5.2c "catalogue restore"
  trap 'on_exit $?' EXIT
  nothing_left nonglobal
  restore_adapters nonglobal
  mark nonglobal
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
# P11 fwdkill (5.6b): the enforcement phase with the attempt's FORWARDER killed (exact id) mid-run.
phase_fwdkill() {
  need register a1 run; load_node
  skip_if_done fwdkill
  set_adapters 120 yes allowed; restart_ready fwdkill
  local X RUN W ATT FW T0
  X="$(authorized_run fwdkill 1)"; RUN="${X%% *}"
  W="$(wait_worker 900)" || die 5.6b "no worker started within 900 s"
  ATT="$(att_of "$W")"; FW="$(bound_one fwd "$ATT" 5.6b)"; T0="$(date +%s)"
  wfdocker kill "$FW" > /dev/null < /dev/null || die 5.6b "kill the forwarder $FW"
  ev 5.6b OBSERVED "forwarder ${FW:0:12} of attempt $ATT killed while worker $W runs"
  wait_closed 5.6b "$RUN" 900
  att_events "$ATT" "$((T0 - 900))" "$(date +%s)" > "$G1/work/fwdkill-events.json"
  xatt "$RUN" "$G1/work/fwdkill-xatt.json" 5.6b
  njudge 5.6b judge-loss --mode midrun --role forwarder --xatt "$G1/work/fwdkill-xatt.json" --events "$G1/work/fwdkill-events.json" --killed-id "$FW" \
    || die 5.6b "forwarder loss (lines above)"
  nothing_left 5.6b
  restore_adapters fwdkill
  mark fwdkill
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
# P11b exitslice (5.6c, QE correction 1): hold_s 3, so the worker exits inside the controller's first 5 s wait; the relay
# is killed ~1 s after the execute worker's start (from the daemon's own start event). Only the post-wait check can find
# the loss: the attempt record keeps exit_code 0 (the mid-run kill has null). Not exercised (the loop-top check caught it,
# or the worker ended first) is not a pass: one more run with a 2 s delay; never a third.
phase_exitslice() {
  need register a1 run; load_node
  skip_if_done exitslice
  set_adapters 3 yes allowed; restart_ready exitslice
  local try delay EVT X RUN ST WK EG TN ATT LAT T0 rc=3
  EVP=""         # global: the EXIT trap stops it
  for try in 1 2; do
    delay=1.0; [ "$try" = 1 ] || delay=2.0
    EVT="$G1/work/exitslice-$try.starts"; : > "$EVT"
    # the daemon's start events, streamed (exec: $! is the docker client itself; stopped by that exact pid)
    (rootdocker_ok && cd / && exec env -i HOME="$DHOME" DOCKER_CONFIG="$DHOME" PATH=/usr/bin:/bin \
      DOCKER_HOST="unix://$SOCK" docker events --filter type=container --filter event=start \
      --format '{{.TimeNano}} {{.Actor.ID}} {{index .Actor.Attributes "wf.kind"}} {{index .Actor.Attributes "wf.attempt"}}') \
      > "$EVT" 2>/dev/null < /dev/null & EVP=$!
    trap 'rc=$?; kill "$EVP" 2>/dev/null || true; on_exit "$rc"' EXIT
    sleep 2; T0="$(date +%s)"
    X="$(authorized_run "exitslice$try" 1)"; RUN="${X%% *}"
    ST="$(netpy await-start --events "$EVT" --seconds 900)" || { kill "$EVP" 2>/dev/null || true; die 5.6c "no execute worker start seen"; }
    read -r WK EG TN ATT <<< "$ST"
    # the worker's own plane: the latest relay start before it (await-start) AND the one relay of the attempt running now
    bound_one egr "$ATT" 5.6c "$EG" > /dev/null
    LAT="$(netpy sleep-until --ns "$TN" --plus "$delay")"
    if ! wfdocker kill "$EG" > /dev/null < /dev/null; then
      # gone at the kill: the worker finished first (the judge then asks for the second delay) - but only if it is the
      # worker's relay that is gone, never a stale one (bound above)
      ev 5.6c OBSERVED "relay kill: the bound relay ${EG:0:12} was already gone (the worker ended first)"
    fi
    kill "$EVP" 2>/dev/null || true; wait "$EVP" 2>/dev/null || true; trap 'on_exit $?' EXIT
    ev 5.6c OBSERVED "try $try: relay ${EG:0:12} of attempt $ATT killed ${LAT} s after the worker ${WK:0:12} started (target $delay s)"
    wait_closed 5.6c "$RUN" 1800
    att_events "$ATT" "$((T0 - 60))" "$(date +%s)" > "$G1/work/exitslice-$try-events.json"
    xatt "$RUN" "$G1/work/exitslice-$try-xatt.json" 5.6c
    rc=0; njudge 5.6c judge-loss --mode exitslice --role relay --killed-id "$EG" --xatt "$G1/work/exitslice-$try-xatt.json" \
      --events "$G1/work/exitslice-$try-events.json" || rc=$?
    nothing_left 5.6c
    [ "$rc" = 3 ] || break
  done
  [ "$rc" = 0 ] || die 5.6c "the exit-slice loss $([ "$rc" = 3 ] && echo "was not exercised in two runs" || echo "failed (lines above)")"
  restore_adapters exitslice
  mark exitslice
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
# P12 cancelloss (5.6d, I11a, QE correction 3): hold 120; the operator's cancel, then the relay killed at once. The ledger
# keeps the operator first, the loss is recorded next to it, never ok. Discriminating: the relay's kill precedes the
# controller's own termination of the worker (daemon events); otherwise the loss record would be vacuous: one more run.
phase_cancelloss() {
  need register a1 run; load_node
  skip_if_done cancelloss
  set_adapters 120 yes allowed; restart_ready cancelloss
  local try X RUN W ATT E T0 rc=3
  for try in 1 2; do
    X="$(authorized_run "cancelloss$try" 1)"; RUN="${X%% *}"
    W="$(wait_worker 900)" || die 5.6d "no worker started within 900 s"
    ATT="$(att_of "$W")"; E="$(bound_one egr "$ATT" 5.6d)"; T0="$(date +%s)"
    client cancel "$RUN" > "$G1/work/cancelloss-$try.json" 2>&1 || die 5.6d "cancel: $(head -c 300 "$G1/work/cancelloss-$try.json")"
    wfdocker kill "$E" > /dev/null < /dev/null || ev 5.6d OBSERVED "the relay was already gone when killed"
    ev 5.6d OBSERVED "try $try: operator cancel accepted ($(head -c 200 "$G1/work/cancelloss-$try.json" | tr '\n' ' ')), relay ${E:0:12} killed right after"
    wait_closed 5.6d "$RUN" 900
    att_events "$ATT" "$((T0 - 600))" "$(date +%s)" > "$G1/work/cancelloss-$try-events.json"
    xatt "$RUN" "$G1/work/cancelloss-$try-xatt.json" 5.6d
    rc=0; njudge 5.6d judge-cancelloss --killed-id "$E" --xatt "$G1/work/cancelloss-$try-xatt.json" --events "$G1/work/cancelloss-$try-events.json" || rc=$?
    nothing_left 5.6d
    [ "$rc" = 3 ] || break
  done
  [ "$rc" = 0 ] || die 5.6d "operator-cancel-then-loss $([ "$rc" = 3 ] && echo "was not discriminated in two runs" || echo "failed (lines above)")"
  restore_adapters cancelloss
  mark cancelloss
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
# P13 crash / P14 crashrl (5.7a-d, 5.8; I12a-c; QE correction 8; operator decision 6). The attempt's dedicated controller
# (a child of the service's main process, identified by its request file's attempt id) is SIGKILLed with the service
# alive. The live service would hand the attempt to recovery within seconds (supervisor.py _handoff: a 1 s lease, then
# maintain() at the next scheduler tick), which leaves no window to observe the orphan: so the service's main process is
# first PAUSED (SIGSTOP, exact pid and start time; resumed by SIGCONT on every exit path and by a 7-minute watchdog), the
# controller killed, and inside the pause: the plane still running and every obligation held; the PRODUCTION guarded claim
# (forgerun.Store.claim, as the service identity, on the live store) refused with no side effect; (crash only) catalogue
# growth leaves the running relay's hosts; an I12b look-alike seeded on the worker's nonce. Then the service resumes and
# recovers by itself (the service-alive path), the operator reconciles, the look-alike is judged untouched and removed by
# its exact id, the service is restarted (5.7c: recovery before dispatch), the run converges, nothing is created, nothing left.
crash_cleanup() {
  [ -n "${WDF:-}" ] && touch "$WDF" 2>/dev/null || true
  if [ -n "${SVC:-}" ] && netpy stopped --pid "$SVC" --start "$SVCST" 2>/dev/null; then
    netpy signal --pid "$SVC" --start "$SVCST" --sig CONT 2>/dev/null && ev "${CSCEN:-crash}" OBSERVED "cleanup: the service's main process resumed"
  fi
  [ -z "${TWIN:-}" ] || wfdocker rm -f -v "$TWIN" > /dev/null 2>&1 < /dev/null || true
  cat_restore "${CSCEN:-crash}" || true
}
do_crash() {     # do_crash SCEN egress|runlocal
  local scen="$1" mode="$2" B F0 F D RUN W ATT CTL CTLST KT T1 K KINDS
  CSCEN="$scen"; SVC=""; SVCST=""; TWIN=""; WDF="$G1/work/$scen-watchdog.cancel"; rm -f "$WDF"
  if [ "$mode" = egress ]; then set_adapters 600 yes allowed; KINDS=egr,fwd,sbx,wrk; else set_adapters 600 no; KINDS=sbx,wrk; fi
  restart_ready "$scen"
  B="$(mkrepo "$scen")"
  if [ "$mode" = egress ]; then
    F0="$(mkreq "$scen" "$G1/req/repo-$scen" "$B" "$EGRESS_ENV")"
  else
    F0="$(mkreq "$scen" "$G1/req/repo-$scen" "$B" '{"backend":"container","network_policy":"run-local"}')"
  fi
  # one attempt, no remediation: after the recovery nothing may claim the task again
  F="$(req_patch "$F0" "$G1/req/$scen-1.json" --set "$ONE_ATTEMPT")"
  D="$(rdigest "$F")"; [[ "$D" =~ ^[0-9a-f]{64}$ ]] || die "$scen" "request digest: $D"
  [ "$mode" != egress ] || { authorize "$scen" "$D" native-execute 1; authorize "$scen" "$D" native-review 1; }
  RUN="$(submit "$scen" "$F")"
  # the held execute worker: egress: wait_worker (relay + worker of one attempt); run-local: a worker beside a sandbox
  if [ "$mode" = egress ]; then W="$(wait_worker 900)" || die "$scen" "no worker started within 900 s"
  else
    W=""; for ((K = 0; K < 900; K += 3)); do
      for c in $(wfdocker ps -q --no-trunc --filter label=wf.kind=wrk < /dev/null); do
        ATT="$(att_of "$c")"; [ -n "$(kind_of sbx "$ATT")" ] && { W="$c"; break 2; }
      done
      [ "$(run_state "$RUN" || true)" != closed ] || die 5.7d "the run-local run closed without a held worker (a refusal at negotiation is a finding: $(client status "$RUN" 2>&1 | head -c 600 | tr '\n' ' '))"
      sleep 3
    done
    [ -n "$W" ] || die 5.7d "no run-local worker within 900 s"; sleep 10
  fi
  W="$(full_id "$W")"; ATT="$(att_of "$W")"
  # round 20 (§7.53): assign, then check (a `read <<<` of an empty answer succeeds, so `|| die` never fired)
  local MP CP
  MP="$(netpy mainpid --unit "$UNIT")" || die "$scen" "the service's main process"
  read -r SVC SVCST <<< "$MP"; [[ "$SVC" =~ ^[0-9]+$ && "$SVCST" =~ ^[0-9]+$ ]] || die "$scen" "the service's main process ($MP)"
  CP="$(netpy ctlpid --unit "$UNIT" --attempt "$ATT")" || die "$scen" "the attempt's controller process was not identified exactly"
  read -r CTL CTLST <<< "$CP"; [[ "$CTL" =~ ^[0-9]+$ && "$CTLST" =~ ^[0-9]+$ ]] || die "$scen" "the attempt's controller process was not identified exactly ($CP)"
  ev "$scen" OBSERVED "attempt $ATT: worker ${W:0:12}; service main pid $SVC; controller pid $CTL (start $CTLST, a child of the service)"
  xatt "$RUN" "$G1/work/$scen-xatt0.json" "$scen"
  [ "$mode" != egress ] || cat_save "$scen"
  trap 'rc=$?; crash_cleanup; on_exit "$rc"' EXIT
  /usr/bin/python3 -I "$NET" signal --pid "$SVC" --start "$SVCST" --sig CONT --after 420 --unless-file "$WDF" > /dev/null 2>&1 < /dev/null &
  netpy signal --pid "$SVC" --start "$SVCST" --sig STOP || die "$scen" "pause the service"
  netpy stopped --pid "$SVC" --start "$SVCST" || die "$scen" "the service's main process is not paused"
  KT="$(date +%s)"; T1="$(date +%s.%N)"
  netpy signal --pid "$CTL" --start "$CTLST" --sig KILL || die "$scen" "SIGKILL the controller"
  netpy wait-dead --pid "$CTL" --start "$CTLST" --seconds 10 || die "$scen" "the controller survived SIGKILL"
  ev "$scen" OBSERVED "controller $CTL SIGKILLed (exact pid and start time) while the service's main process is paused"
  # 5.7a: the plane, the obligations
  # shellcheck disable=SC2046 # one id per word
  wfdocker inspect $(wfdocker ps -aq --no-trunc --filter "label=wf.attempt=$ATT" < /dev/null) < /dev/null > "$G1/work/$scen-plane.json"
  xatt "$RUN" "$G1/work/$scen-xatt1.json" "$scen"
  njudge "$([ "$mode" = egress ] && echo 5.7a || echo 5.7d)" judge-crash --stage held --plane "$G1/work/$scen-plane.json" \
    --xatt "$G1/work/$scen-xatt1.json" --attempt "$ATT" --kinds "$KINDS" --keys "$mode" \
    --elapsed "$(/usr/bin/python3 -I -c 'import sys,time; print(round(time.time() - float(sys.argv[1]), 1))' "$T1")" \
    || die "$scen" "the orphaned plane (lines above)"
  # 5.7a second claim: the production guarded claim, as the service identity, on the live store
  wfdocker ps -a --no-trunc --filter "label=wf.run=$RUN" --format '{{.ID}} {{.Label "wf.kind"}}' < /dev/null | sort > "$G1/work/$scen-ps-before.txt"
  # A20: the claim runs as the service identity only while the service's main process is confirmed paused, and the
  # product's own A20 check must be clean again before the service resumes (structural, as a20_quiesced)
  netpy stopped --pid "$SVC" --start "$SVCST" < /dev/null || die "$scen" "A20: the service is not paused for the second claim"
  netsvc claim2 --release "$REL" --run-repo "$STATE_DIR/repo.git" --run "$RUN" --ref execute --request-id "g1-second-claim-$(hex8)" \
    > "$G1/work/$scen-claim.json" < /dev/null || die "$scen" "the second claim did not run: $(head -c 400 "$G1/work/$scen-claim.json")"
  netpy stopped --pid "$SVC" --start "$SVCST" < /dev/null || die "$scen" "A20: the service resumed during the second claim"
  local a20x a20i a20ok=no
  for ((a20i = 0; a20i < 10; a20i++)); do a20x="$(a20_clean)" && { a20ok=yes; break; }; sleep 1; done
  [ "$a20ok" = yes ] || die "$scen" "A20: a foreign process is still in scope after the second claim: $a20x"
  ev "$scen" OBSERVED "A20: the second claim ran with the service paused; the product's A20 check clean afterwards"
  wfdocker ps -a --no-trunc --filter "label=wf.run=$RUN" --format '{{.ID}} {{.Label "wf.kind"}}' < /dev/null | sort > "$G1/work/$scen-ps-after.txt"
  njudge "$([ "$mode" = egress ] && echo 5.7a || echo 5.7d)" judge-crash --stage claim --claim "$G1/work/$scen-claim.json" \
    --ps-before "$G1/work/$scen-ps-before.txt" --ps-after "$G1/work/$scen-ps-after.txt" || die "$scen" "the second claim (lines above)"
  if [ "$mode" = egress ]; then
    # 5.7b: catalogue growth while orphaned
    local E RESTORED=no
    E="$(bound_one egr "$ATT" 5.7b)"
    netpy catalogue-add --in "$G1/work/$scen-catalogue-orig.json" --profile "$SPROFILE" --host example.net \
      | fn catalogue set > "$G1/work/$scen-catalogue-grow.json" || die 5.7b "catalogue set (grown): $(head -c 300 "$G1/work/$scen-catalogue-grow.json")"
    fn catalogue show > "$G1/work/$scen-catalogue-grown.json"
    wfdocker inspect "$E" < /dev/null > "$G1/work/$scen-relay.json"
    inctr 10001:10001 "$W" '{"timeout":5,"proxy":{"bound":{"proxy":["127.0.0.1",3128],"target":["'"$SHOST"'",443]},"added":{"proxy":["127.0.0.1",3128],"target":["example.net",443]}}}' \
      > "$G1/work/$scen-growth-probe.json" || die 5.7b "the in-worker probe after the growth did not run"
    cat_restore "$scen" && RESTORED=yes
    njudge 5.7b judge-crash --stage growth --relay "$G1/work/$scen-relay.json" --catalogue "$G1/work/$scen-catalogue-grown.json" \
      --probe "$G1/work/$scen-growth-probe.json" --profile "$SPROFILE" --host "$SHOST" --added example.net --restored "$RESTORED" \
      || die 5.7b "catalogue growth (lines above)"
    # 5.8: the seeded look-alike on the worker's nonce (never started; removed by its exact id)
    netpy seedspec --worker <(wfdocker inspect "$W" < /dev/null) --image "$WID" > "$G1/work/$scen-seed-body.json"
    TWIN="$(rootdocker_ok && cd / && env -i PATH=/usr/bin:/bin /usr/bin/python3 -I "$NET" engine-create --sock "$SOCK" \
      --name "g1-twin-$(hex8)" < "$G1/work/$scen-seed-body.json")" || die 5.8 "seed the look-alike: $TWIN"
    wfdocker inspect "$TWIN" < /dev/null > "$G1/work/$scen-twin0.json"
    ev 5.8 OBSERVED "look-alike ${TWIN:0:12} created with the worker's wf.* labels and nonce $(jq_py 0.Config.Labels < "$G1/work/$scen-twin0.json" | /usr/bin/python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("wf.nonce"))')"
  fi
  # the LIVE service resumes: its own hand-off and recovery (no restart)
  netpy signal --pid "$SVC" --start "$SVCST" --sig CONT || die "$scen" "resume the service"
  touch "$WDF"; SVC=""
  ev "$scen" OBSERVED "the service's main process resumed $(( $(date +%s) - KT )) s after the kill; waiting for its own recovery"
  for ((K = 0; K < 240; K += 5)); do
    xatt "$RUN" "$G1/work/$scen-xatt2.json" "$scen"
    /usr/bin/python3 -I -c 'import json,sys; x=json.load(open(sys.argv[1])); a=[z for z in x["attempts"] if z["attempt_id"]==sys.argv[2]]
sys.exit(0 if a and a[0]["state"] not in ("running","claimed") else 1)' "$G1/work/$scen-xatt2.json" "$ATT" && break
    sleep 5
  done
  ev "$scen" OBSERVED "after the resume: $(/usr/bin/python3 -I -c 'import json,sys; x=json.load(open(sys.argv[1])); a=[z for z in x["attempts"] if z["attempt_id"]==sys.argv[2]][0]; print("attempt", a["state"], a["state_reason"], "obligations", sorted({o["state"] for o in a["obligations"]}))' "$G1/work/$scen-xatt2.json" "$ATT")"
  client reconcile "$RUN" > "$G1/work/$scen-reconcile1.json" 2>&1 || true
  sleep 15
  xatt "$RUN" "$G1/work/$scen-xatt2.json" "$scen"
  if [ "$mode" = egress ]; then
    (svcread "$NR" diag --release "$REL" --state "$STATE_DIR" "$RUN") \
      > "$G1/work/$scen-diag2.json" 2>/dev/null || printf '{}\n' > "$G1/work/$scen-diag2.json"
    wfdocker inspect "$TWIN" < /dev/null > "$G1/work/$scen-twin1.json" 2>/dev/null || printf '[]\n' > "$G1/work/$scen-twin1.json"
    njudge 5.8 judge-crash --stage twin --twin0 "$G1/work/$scen-twin0.json" --twin1 "$G1/work/$scen-twin1.json" \
      --xatt "$G1/work/$scen-xatt2.json" --diag "$G1/work/$scen-diag2.json" --reconcile "$G1/work/$scen-reconcile1.json" \
      || die 5.8 "the seeded look-alike (lines above)"
    wfdocker rm -f -v "$TWIN" > /dev/null < /dev/null || die 5.8 "remove the look-alike $TWIN"
    ev 5.8 PASS "the look-alike ${TWIN:0:12} removed by its exact id (the operator resolves the ambiguity)"
  fi
  # the daemon's creates between the kill and the restart
  wfdocker events --since "$KT" --until "$(date +%s)" --filter type=container --filter event=create --filter "label=wf.run=$RUN" \
    --format '{{.Actor.ID}}' < /dev/null > "$G1/work/$scen-creates.txt"
  { wfdocker events --since "$KT" --until "$(date +%s)" --filter type=network --filter event=create --format '{{.Actor.Attributes.name}}' < /dev/null
    wfdocker events --since "$KT" --until "$(date +%s)" --filter type=volume --filter event=create --format '{{.Actor.ID}}' < /dev/null; } \
    | grep -E '^wf-' > "$G1/work/$scen-net-creates.txt" || true
  # 5.7c: the restart; recovery precedes dispatch; the run converges
  local SINCE; SINCE="$(date -u +%Y-%m-%dT%H:%M:%S.000000Z)"
  restart_ready "$scen"
  for ((K = 0; K < 900; K += 20)); do
    [ "$(run_state "$RUN" || true)" = closed ] && break
    client reconcile "$RUN" >> "$G1/work/$scen-reconcile2.log" 2>&1 || true; sleep 20
  done
  wait_closed "$scen" "$RUN" 60
  facts "$RUN" "$G1/work/$scen-facts.json" || die "$scen" "facts"
  xatt "$RUN" "$G1/work/$scen-xatt3.json" "$scen"
  local SC; SC="$([ "$mode" = egress ] && echo 5.7c || echo 5.7d)"
  if [ "$mode" = egress ]; then judge "$SC" restart "$G1/work/$scen-facts.json" --digest "$D" --since "$SINCE" || die "$SC" "recovery after the restart (lines above)"
  else judge "$SC" restart "$G1/work/$scen-facts.json" --since "$SINCE" --no-probes || die "$SC" "recovery after the restart (lines above)"; fi
  njudge "$SC" judge-crash --stage final --xatt0 "$G1/work/$scen-xatt0.json" --xatt "$G1/work/$scen-xatt3.json" --attempt "$ATT" \
    --twin "$TWIN" --creates "$G1/work/$scen-creates.txt" --net-creates "$G1/work/$scen-net-creates.txt" || die "$SC" "the converged run (lines above)"
  TWIN=""; trap 'on_exit $?' EXIT
  nothing_left "$scen"
  restore_adapters "$scen"
}
phase_crash() {
  need register a1 run; load_node
  skip_if_done crash
  do_crash crash egress
  mark crash
}
phase_crashrl() {
  need register a1 run; load_node
  skip_if_done crashrl
  do_crash crashrl runlocal
  mark crashrl
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
# P18 n1s (N1, synthetic adapter): the probe names example.net, outside the profile, through the proxy, expecting
# allowed: the relay denies it, the attempt errors, one attempt (max_attempts 1), the run is not accepted.
phase_n1s() {
  need register a1 run; load_node
  skip_if_done n1s
  printf '{"schema":"wellforge-node-adapters/1","adapters":{"%s":{"kind":"%s","deliverable":{"path":"docs/accept.md","content":"# Accepted\\n"},"digest_probe":{"name":"%s","expected_sha256":"%s"},"egress_probe":{"host":"example.net","port":443,"via":"proxy","expect":"allowed"},"timeout_s":900,"hold_s":0}}}\n' \
    "$SYN" "$SYN" "$SLOT" "$(cat "$G1/evidence/k-expected.sha256")" | fn adapters set > "$G1/work/adapters-n1s.json" \
    || die N1 "adapters set: $(head -c 400 "$G1/work/adapters-n1s.json")"
  restart_ready N1
  local B F0 F D RUN
  B="$(mkrepo n1s)"; F0="$(mkreq n1s "$G1/req/repo-n1s" "$B" "$EGRESS_ENV")"
  F="$(req_patch "$F0" "$G1/req/n1s-1.json" --set "$ONE_ATTEMPT")"
  D="$(rdigest "$F")"; [[ "$D" =~ ^[0-9a-f]{64}$ ]] || die N1 "request digest: $D"
  authorize n1s "$D" native-execute 1
  RUN="$(submit N1 "$F")"
  wait_closed N1 "$RUN" 1500
  facts "$RUN" "$G1/work/n1s-facts.json" || die N1 "facts"
  xatt "$RUN" "$G1/work/n1s-xatt.json" N1
  njudge N1 judge-n1 --mode synthetic --facts "$G1/work/n1s-facts.json" --xatt "$G1/work/n1s-xatt.json" --host "$SHOST" --denied example.net \
    || die N1 "N1 with the synthetic adapter (lines above)"
  nothing_left N1
  restore_adapters N1
  mark n1s
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
# P19 n1c (N1 literal, operator decision 5): the pinned Claude Code CLI (the derived harness image) with the SYNTHETIC
# value as ANTHROPIC_API_KEY under the profile wf008c-synthetic, which does not list the provider: every CONNECT to the
# provider is refused host_denied before the relay resolves or connects anything, so no byte reaches the provider and
# nothing can be billed. D7's request shape (max_attempts 1, no remediation, 300 s); then the K7 search for the value.
phase_n1c() {
  need register harness a1 run; load_node
  skip_if_done n1c
  printf '{"schema":"wellforge-node-adapters/1","adapters":{"claude-code":{"kind":"claude-code","model":"%s","bare":false,"credential_slot":"%s","timeout_s":900,"max_turns":{"native-execute":%d,"native-review":%d},"max_output_tokens":%d}}}\n' \
    "$D7_MODEL" "$SLOT" "$D7_TURNS_EXECUTE" "$D7_TURNS_REVIEW" "$D7_OUTPUT_CAP" | fn adapters set > "$G1/work/adapters-n1c.json" \
    || die N1c "adapters set: $(head -c 400 "$G1/work/adapters-n1c.json")"
  restart_ready N1c
  local X F0 F D RUN
  X="$(d7_request n1c)"; F0="${X%% *}"
  F="$(req_patch "$F0" "$G1/req/n1c-1.json" --set "request_id=\"g1-n1c-$(hex8)\"" --set "envelope.egress_profile=\"$SPROFILE\"")"
  /usr/bin/python3 -I -c 'import json,sys; r=json.load(open(sys.argv[1])); sys.exit(0 if r["harness"]["adapter"]=="claude-code" and r["envelope"]["egress_profile"]==sys.argv[2] and r["budgets"]["max_attempts"]==1 else 1)' "$F" "$SPROFILE" \
    || die N1c "the request is not the claude-code / $SPROFILE / one-attempt shape"
  D="$(rdigest "$F")"; [[ "$D" =~ ^[0-9a-f]{64}$ ]] || die N1c "request digest: $D"
  fn authorize-attempt --request-digest "$D" --procedure native-execute --attempt-seq 1 --profile "$SPROFILE" --worker-image "$DID" \
    --enforcement-image "$EID" --grant "ANTHROPIC_API_KEY=$SLOT" --ttl-s 3600 > "$G1/work/a1-n1c.json" \
    || die N1c "authorize-attempt: $(head -c 400 "$G1/work/a1-n1c.json")"
  ev N1c OBSERVED "A1 for native-execute: profile $SPROFILE (no provider host), worker = the derived harness, grant ANTHROPIC_API_KEY from the synthetic slot $SLOT"
  RUN="$(submit N1c "$F")"
  wait_closed N1c "$RUN" 1500
  facts "$RUN" "$G1/work/n1c-facts.json" || die N1c "facts"
  xatt "$RUN" "$G1/work/n1c-xatt.json" N1c
  njudge N1c judge-n1 --mode cli --facts "$G1/work/n1c-facts.json" --xatt "$G1/work/n1c-xatt.json" --host "$SHOST" \
    || die N1c "literal N1 (lines above)"
  nothing_left N1c   # round 20 (§7.53): every container of the run gone before the scan covers the daemon's data root
  local CF="/etc/wellforge/credentials/$SLOT.cred"
  systemd-creds decrypt --name="wellforge_$SLOT.cred" "$CF" - 2>/dev/null | /usr/bin/python3 -I "$HELPER" leaks --label synthetic --journal --proc \
    /var/lib/wellforge /etc/wellforge /run/wellforge "/run/user/$WF_UID" /var/log /tmp /var/tmp /root /home /opt/wellforge "$G1" /opt/wf-g1 \
    | tee -a "$EVF" || die N1c "the synthetic value (or an aligned encoding) was found after the CLI run"
  nothing_left N1c
  restore_adapters N1c
  mark n1c
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
# P21 evidence (E5, E6, E8; QE correction 7): per-section suite counts and the suites' reconcile lines, from the suite
# logs, after a search of those logs for the synthetic value; the summary counts so far; the step 8 / N5 mapping. Reads only.
phase_evidence() {
  need register k7; load_node
  local CF="/etc/wellforge/credentials/$SLOT.cred" EXP=""
  if [ -e "$CF" ]; then
    systemd-creds decrypt --name="wellforge_$SLOT.cred" "$CF" - 2>/dev/null | /usr/bin/python3 -I "$HELPER" leaks --label synthetic "$G1/run" \
      | tee -a "$EVF" || die E5 "the synthetic value was found in the suite logs: nothing is copied into the evidence"
  else
    ev E5 INFO "the credential is removed (revoke): k7 searched $G1, the suite logs included, before"
  fi
  done_p suites && EXP="x-egress,g-crash,h1-h7"
  njudge E5 evidence --runs "$G1/run" --expect "$EXP" || die E5 "suite evidence (lines above)"
  ev E8 INFO "G1 SUMMARY at the evidence phase:$(for r in PASS FAIL BLOCKED OBSERVED NOT-RUN INFO; do printf ' %s=%s' "$r" "$(grep -c "^G1-EVIDENCE [^ ]* $r " "$EVF" || true)"; done)"
  ev N5 INFO "N5 (§3, the non-printing search for the key) in G1 = K7 (phase k7) with the synthetic value; the provider key's N5 is G2 (d7n5)"
  ev step8 INFO "§2.3 step 8 (leave or destroy the guest) = g1-host.sh destroy: limactl stop, delete --force, the dedicated LIMA_HOME removed, the host-invariant line (E7)"
  mark evidence
}

# ── §7.64.3 real reboot (operator authorization 2026-12-24; driver only) ───────────────────────────────────────────
# A host-driven reboot of the guest: `rebootpre` records the boot id, the runtime directory's invocation, the current
# canary and a unique root-owned marker in /run/user/<uid>, on an idle serving node; the host then runs `systemctl
# reboot` in the guest and waits for a new boot id; `rebootpost` requires, from the evidence of the NEW boot (never from
# the status file alone): a new boot id; the guard, its timer, user@<uid>, user-runtime-dir@<uid> and the node active;
# the marker gone and /run/user/<uid> the identity's own tmpfs; a new runtime-dir invocation whose start job PID 1 of
# this boot recorded; a new epoch (the record's current canary changed) with every canary proven by provenance; no
# failed-closed marker; verify clean; and an authorized run dispatched through the installed gateway, closed accepted,
# nothing left. Durable captures before any cleanup, on success and on failure.
REBOOT_STATE="${G1:-/var/lib/wf-g1}/state/reboot-pre.env"
reboot_exit() { local rc="$1"; guard_mark_clear; [ "$rc" = 0 ] || { guard_capture "reboot-${PHASE:-?}-failure"; }; on_exit "$rc"; }
phase_rebootpre() {
  trap 'reboot_exit $?' EXIT
  need guard wiring k7; load_node
  skip_if_done rebootpre
  local b r c
  GUARD_SINCE=$(( $(date +%s) - 300 ))   # QE F1: guard_capture writes nothing without a journal start
  wait_for 240 svc_serving || die reboot "before the reboot: the node is not serving: $(status_json | head -c 300)"
  [ -z "$(left_wf)" ] || die reboot "before the reboot: workload containers are left on the node: $(left_wf | head -c 300)"
  canary_judge > /dev/null || die reboot "before the reboot: the canaries are not proven"
  b="$(cat /proc/sys/kernel/random/boot_id | tr -d '-')"; [[ "$b" =~ ^[0-9a-f]{32}$ ]] || die reboot "boot id unreadable"
  r="$(guard_rtdir_inv)"; [[ "$r" =~ ^[0-9a-f]{32}$ ]] || die reboot "runtime-dir invocation unreadable ($r)"
  c="$(guard_current_canary)"; [ -n "$c" ] || die reboot "no current canary before the reboot"
  guard_rtdir_mounted || die reboot "before the reboot: /run/user/$WF_UID is not the identity's own tmpfs"
  guard_rtdir_mark || die reboot "the synthetic runtime-directory marker could not be created root-owned 0600"
  printf 'RB_BOOT=%s\nRB_INV=%s\nRB_CANARY=%s\nRB_MARK=%s\n' "$b" "$r" "$c" "$GUARD_MARK" > "$REBOOT_STATE"; chmod 0600 "$REBOOT_STATE"
  guard_capture reboot-before
  ev reboot OBSERVED "before the reboot: boot ${b:0:8}, user-runtime-dir@$WF_UID invocation ${r:0:8}, canary ${c:0:12}, marker written"
  GUARD_MARK=""            # it must survive this phase's exit: the reboot, not the driver, is what removes it
  mark rebootpre
}
phase_rebootpost() {
  trap 'reboot_exit $?' EXIT
  need rebootpre; load_node
  skip_if_done reboot
  local b r1 cj rj X RUN RD
  # QE F1: the captures read this boot's journal from its start (a volatile journal holds only this boot)
  GUARD_SINCE=$(( $(date +%s) - $(cut -d. -f1 /proc/uptime) - 5 ))
  # shellcheck disable=SC1090
  . "$REBOOT_STATE"; GUARD_MARK="$RB_MARK"
  [[ "$GUARD_MARK" =~ ^/run/user/[0-9]+/\.wf-g1-rtdir-[0-9a-f]{32}$ ]] || die reboot "the recorded marker path is malformed"
  b="$(cat /proc/sys/kernel/random/boot_id | tr -d '-')"
  [[ "$b" =~ ^[0-9a-f]{32}$ ]] && [ "$b" != "$RB_BOOT" ] || die reboot "no new boot (boot id before ${RB_BOOT:0:8}, now ${b:0:8})"
  ev reboot PASS "a real reboot: new boot id ${RB_BOOT:0:8} -> ${b:0:8}"
  if ! wait_for 300 svc_serving; then
    guard_capture reboot-not-ready
    die reboot "after the reboot the node is not serving within 300 s: $(systemctl is-active "${GUARD_UNITS[@]}" "user@$WF_UID.service" wellforge-node.service | tr '\n' ' ')"
  fi
  guard_capture reboot-ok
  [ ! -e "$GUARD_MARKER" ] || die reboot "after the reboot the failed-closed marker exists"
  units_active "${GUARD_UNITS[@]}" "user@$WF_UID.service" "user-runtime-dir@$WF_UID.service" wellforge-node.service \
    || die reboot "after the reboot a unit is not active: $(systemctl is-active "${GUARD_UNITS[@]}" "user@$WF_UID.service" "user-runtime-dir@$WF_UID.service" wellforge-node.service | tr '\n' ' ')"
  ev reboot PASS "after the reboot: the guard, its timer, user@$WF_UID, user-runtime-dir@$WF_UID and the node are active and serving"
  r1="$(guard_rtdir_inv)"
  [[ "$r1" =~ ^[0-9a-f]{32}$ ]] && [ "$r1" != "$RB_INV" ] || die reboot "user-runtime-dir@$WF_UID has no new invocation (before ${RB_INV:0:8}, after ${r1:0:8})"
  ! guard_mark_present || die reboot "the runtime directory was not recreated (the synthetic marker survived the reboot)"
  guard_rtdir_mounted || die reboot "after the reboot /run/user/$WF_UID is not the identity's own tmpfs"
  install -d -m 0700 "$G1/evidence/diag"
  rj="$G1/evidence/diag/reboot-rtdir-journal-$(date -u +%Y-%m-%dT%H-%M-%SZ).json"
  journalctl -b -u "user-runtime-dir@$WF_UID.service" -o json > "$rj" 2>/dev/null || true
  /usr/bin/python3 -I "$HELPER" rtdirboot --unit "user-runtime-dir@$WF_UID.service" --inv1 "$r1" --boot-id "$b" --journal "$rj" > "$rj.verdict" 2>&1 \
    || die reboot "PID 1 of this boot did not record the runtime directory's start: $(head -c 400 "$rj.verdict")"
  ev reboot PASS "after the reboot the runtime directory was recreated (the marker is gone; new invocation ${RB_INV:0:8} -> ${r1:0:8}, started by PID 1 of this boot; a fresh tmpfs owned by the identity)"
  GUARD_MARK=""
  cj="$(canary_judge)" || die reboot "after the reboot the canaries are not proven: $(printf '%s' "$cj" | head -c 600)"
  [ "$(guard_current_canary)" != "$RB_CANARY" ] || die reboot "after the reboot the runtime record still names the epoch from before"
  ev reboot PASS "after the reboot a new epoch runs (the record's current canary changed) and every canary is proven by provenance"
  fn verify > "$G1/work/reboot-verify.json" || die reboot "verify after the reboot: $(head -c 300 "$G1/work/reboot-verify.json")"
  X="$(authorized_run rebootrun 1)"; RUN="${X%% *}"; RD="${X##* }"
  wait_closed reboot "$RUN" 1800
  facts "$RUN" "$G1/work/facts-rebootrun.json" || die reboot "facts rebootrun"
  judge reboot accepted "$G1/work/facts-rebootrun.json" --digest "$RD" --hv-image "$HID" --slot "$SLOT" --host "$SHOST" \
    || die reboot "after the reboot an authorized run did not close accepted (lines above)"
  [ -z "$(left_wf)" ] || die reboot "after the reboot run workload containers are left: $(left_wf | head -c 300)"
  ev reboot PASS "after the reboot an authorized run was dispatched through the installed gateway, closed accepted, nothing left"
  # K7 ran before the reboot (the reboot empties /run and /tmp); this run used the slot after it, so the same search again
  k7_search K7
  ev K7 INFO "searched again after the reboot step's authorized run (same locations, journal of every boot, live processes)"
  rm -f "$REBOOT_STATE"
  mark reboot
}

# ── reuse (§7.64.5, QE F1; suites window only) ── begin phase_reuse
# The §7.64.4 window's non-suites evidence is reused only if the product is unchanged. A bundle digest cannot show that by
# itself: release.json records wellforge_commit and is listed in SHA256SUMS (forgenode/bundle.py). So the reference commit
# is re-staged in this guest, the same way (stage is deterministic for a commit, platform and arch), and must reproduce the
# §7.64.4 digest exactly; then the candidate's bundle must equal it file for file except release.json, and release.json
# must equal it except wellforge_commit. Anything else voids the reuse.
REUSE_REF_SHA=8d914695fb82f26f010357e86a475fdee206f6da
REUSE_REF_DIGEST=1413ce103ee048aeabb6e3b78c83c7472074fdd2e2bd4afc8e5ae7a1b3356fca
phase_reuse() {
  need stage
  ! done_p install || die reuse "reuse runs before install (QE N1): the guard must not yet be in place"
  skip_if_done reuse
  [ "$WMODE" = suites ] || die reuse "the reuse check belongs to a suites window"
  [ "$CI_MODE" = 0 ] || die reuse "G1 guest only"
  local OP T SHA
  OP="${SUDO_USER:-}"; [ -n "$OP" ] && [ "$OP" != root ] || die reuse "run through sudo from an unprivileged user (SUDO_USER)"
  SHA="$(cat "$G1/state/sha")"
  [ "$SHA" != "$REUSE_REF_SHA" ] || die reuse "the candidate is the reference commit itself"
  install -d -m 0755 -o root -g root /usr/lib/wf-stage
  T="$(mktemp -d /usr/lib/wf-stage/ref.XXXXXX)"; chown "$OP" "$T"; chmod 0755 "$T"
  rdie() { rm -rf "$T"; die reuse "$@"; }   # the scratch re-stage goes on every failure path (QE N3); the global EXIT trap stays
  asop() { (cd / && sudo -u "$OP" env -i PATH=/usr/bin:/bin HOME="$T" /bin/sh -c 'umask 022 && exec "$@"' asop "$@"); }
  install -m 0644 -o "$OP" /var/lib/wf-g1-in/src.gitbundle "$T/src.gitbundle"
  asop git clone --quiet --no-checkout "$T/src.gitbundle" "$T/src"
  asop git -C "$T/src" merge-base --is-ancestor "$REUSE_REF_SHA" "$SHA" || rdie "$REUSE_REF_SHA is not an ancestor of the candidate $SHA"
  asop git -C "$T/src" -c advice.detachedHead=false checkout --quiet --detach "$REUSE_REF_SHA"
  [ "$(asop git -C "$T/src" rev-parse HEAD)" = "$REUSE_REF_SHA" ] || rdie "cannot check out the reference commit"
  asop /usr/bin/python3 -I -S -B "$T/src/wellforge-plugin/scripts/forge-node.py" stage --out "$T/bundle" --platform linux --arch arm64 \
    --cache "$T/cache" > "$G1/work/stage-ref.json" || { head -c 1500 "$G1/work/stage-ref.json" >&2; rdie "forge-node stage of the reference commit"; }
  local RD; RD="$(sha256sum "$T/bundle/SHA256SUMS" | cut -c1-64)"
  [ "$RD" = "$REUSE_REF_DIGEST" ] || { ev reuse FAIL "the reference commit re-stages to $RD, not the §7.64.4 digest $REUSE_REF_DIGEST"; rdie "reference re-stage differs"; }
  ev reuse PASS "the reference commit ${REUSE_REF_SHA:0:12} re-stages in this guest to the §7.64.4 bundle digest $RD (deterministic stage)"
  local CD; CD="$(cat "$G1/state/bundle.digest")"
  local SUMDIFF; SUMDIFF="$(diff <(grep -v '  \./release\.json$' "$T/bundle/SHA256SUMS") <(grep -v '  \./release\.json$' "$G1/bundle/SHA256SUMS") | head -20 || true)"
  local NREF NCAND; NREF="$(grep -c . "$T/bundle/SHA256SUMS")"; NCAND="$(grep -c . "$G1/bundle/SHA256SUMS")"
  local TREEDIFF; TREEDIFF="$(diff -rq --no-dereference -x release.json -x SHA256SUMS "$T/bundle" "$G1/bundle" 2>&1 | head -20 || true)"
  local RELDIFF; RELDIFF="$(/usr/bin/python3 -I -c '
import json, sys
a, b = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
if a.get("wellforge_commit") != sys.argv[3] or b.get("wellforge_commit") != sys.argv[4]:
    print("wellforge_commit %r / %r" % (a.get("wellforge_commit"), b.get("wellforge_commit"))); sys.exit()
a.pop("wellforge_commit"); b.pop("wellforge_commit")
print("" if a == b else "fields differ: %s" % sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k)))' \
    "$T/bundle/release.json" "$G1/bundle/release.json" "$REUSE_REF_SHA" "$SHA")"
  rm -rf "$T"
  if [ -n "$SUMDIFF" ] || [ -n "$TREEDIFF" ] || [ -n "$RELDIFF" ] || [ "$NREF" != "$NCAND" ]; then
    ev reuse FAIL "the candidate's bundle ($CD) is not the reference bundle modulo wellforge_commit: sums ${SUMDIFF:-same} | tree ${TREEDIFF:-same} | release.json ${RELDIFF:-same} | files $NREF/$NCAND"
    rdie "the product changed: the §7.64.4 evidence cannot be reused"
  fi
  ev reuse PASS "the candidate ${SHA:0:12}'s bundle ($CD) equals the §7.64.4 bundle file for file ($NCAND SHA256SUMS lines; only ./release.json differs, and in it only wellforge_commit): the installed product is unchanged"
  mark reuse
}
# ── end phase_reuse
