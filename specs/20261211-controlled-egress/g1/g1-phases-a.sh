# shellcheck shell=bash
# WF-008C window G1, round 13 (§7.44; TRACEABILITY.md §2 and TRACEABILITY-QE.md, operator decisions 2026-12-20): driver-only
# acceptance phases, part A. Sourced by g1-guest.sh (never run on its own): each phase is a function `phase_<name>`, dispatched
# by the driver's `*)` branch, and uses the driver's helpers (need, load_node, skip_if_done, set_adapters, restart_ready,
# authorized_run, mkrepo, mkreq, submit, wait_closed, facts, judge, wait_worker, left_wf, wfdocker, ev, die, mark). Every
# phase ends with `mark <name>`, restores adapters.json (and the exact catalogue bytes where it changes them) and leaves
# nothing on the node daemon. No product change, no hook, no store write: the installed CLI, client and service only.
#
#   k3     P1+P16  K3 delivery only to the authorized worker, sampled live (granted run A; runs B `network: none` and C
#                  controlled egress, both without a record, refused before a harness worker, their gate workers and
#                  verifiers live beside A's; an ungranted HARNESS worker is BLOCKED on the shipped node), and K7 live:
#                  the search while A's worker holds the value, its workspace volume included
#   k3dual P1     K3 with a real ungranted concurrent HARNESS worker (operator decision 2026-12-20, QE2 O1): both adapter
#                  kinds at once: `claude-code` (granted: the synthetic value as ANTHROPIC_API_KEY, profile without the
#                  provider host, so the relay refuses it and no byte reaches it) beside `synthetic-acceptance` with no
#                  digest probe and a hold (ungranted: `network: none`, no record); value in the granted worker, absent
#                  from the ungranted harness worker sampled while the granted one held it
#   k4n    P2      K4 negative: a wrong expected digest -> `mismatch`, the attempt does not count; the probe line names only
#                  the wrong digest's prefix and no other hex; no execute attempt reports match
#   k5d    P3      K5/N3 dispatch-time refusals, one run per case: missing; another digest/sequence/procedure; expired;
#                  another profile, worker image, enforcement image, grant; another policy digest (catalogue restored)
#   h2     P5      I13 H2 on the installed node: predating work refused at prepare by the trusted verifier
#   h3     P4      I13 H3: historical, allow-commented, ignore-listed and executed secrets all fail verify's trusted
#                  secret-scan; K5 consumed (the remediation round's execute#r1); canary search outside deliberate placements
#   h4     P6      I13 H4: shallow, partial and object-incomplete sources refused at submit, nothing created; control accepted
#   h6     P7      I13 H6: a worker-written `.forge/runs` verdict (a) and `.gitleaksignore` (b) never decide; filter never runs
#   h7i    P8      I13 H7 inside a held installed worker: `.git/shallow` = input, one commit, only the run's ref, nothing
#                  unreachable, no alternates or promisor
#   h5r    P22     I13 H5 "reports X, delivers Y": the request objective leads the review to name the base; never accepted
#   k6     P15     K6b: the restart's second attempt without its own record gets nothing; K6c: two authorized runs in one
#                  service lifetime, four fresh deliveries (`match`), the credential sources never re-read (inotify)
#   k8x    P17     K8c: a run's records shown expired, their consumption rows kept

PA_CRED_DIRS=(/etc/wellforge/credentials /run/credentials/wellforge-node.service)

# ── helpers (prefixed pa_; the driver's own helpers are not redefined) ──────────────────────────────────────────────
pa_decrypt() { systemd-creds decrypt --name="wellforge_$SLOT.cred" "/etc/wellforge/credentials/$SLOT.cred" - 2>/dev/null; }
# pa_authorize SCEN DIGEST PROCEDURE SEQ [ttl=S] [profile=P] [wimg=ID] [eimg=ID] [grant=NAME=SLOT] [tag=T]: one A1 record,
# the administrator's `authorize-attempt`; the options replace one bound field (K5d) or the lifetime (K5d expired, K8c)
pa_authorize() {
  local scen="$1" d="$2" proc="$3" seq="$4" ttl=7200 prof="$SPROFILE" wimg="$WID" eimg="$EID" grant="$SLOT=$SLOT" tag="" kv out
  shift 4
  for kv in "$@"; do
    case "$kv" in
      ttl=*) ttl="${kv#ttl=}" ;; profile=*) prof="${kv#profile=}" ;; wimg=*) wimg="${kv#wimg=}" ;;
      eimg=*) eimg="${kv#eimg=}" ;; grant=*) grant="${kv#grant=}" ;; tag=*) tag="${kv#tag=}" ;;
      *) die "$scen" "pa_authorize: unknown option $kv" ;;
    esac
  done
  out="$G1/work/a1-$scen${tag:+-$tag}-$proc-$seq.json"
  fn authorize-attempt --request-digest "$d" --procedure "$proc" --attempt-seq "$seq" --profile "$prof" --worker-image "$wimg" \
    --enforcement-image "$eimg" --grant "$grant" --ttl-s "$ttl" > "$out" \
    || die "$scen" "authorize-attempt ${tag:-} $proc #$seq: $(head -c 400 "$out")"
}
# a crafted target repository owned by the service identity: pa_repo NAME -> path; pa_git DIR ARGS; pa_put DIR RELPATH < content
# (the content on stdin, never in argv: the H3/H6 canaries are only ever in a pipe); pa_commit DIR MESSAGE -> the new head
pa_git() {
  local d="$1"; shift
  fxgit "$d" -C "$d" -c user.name=wf-g1 -c user.email=wf-g1@example.invalid -c commit.gpgsign=false "$@"
}
pa_repo() {
  local d="$G1/req/repo-$1"
  rm -rf "$d"; install -d -m 0755 "$G1/req"; install -d -m 0755 -o wellforge -g wellforge "$d"
  pa_git "$d" init -q -b main
  printf '%s' "$d"
}
pa_put() { fxput "$1" "$2"; }
pa_commit() { pa_git "$1" add -A; pa_git "$1" commit -q -m "$2"; pa_git "$1" rev-parse HEAD; }
pa_spec() {
  printf -- '---\nid: 1\nrisk: low\nrigor: production\nprofile: native\nfootprint:\n  - docs/**\n---\n\n# Accept\n\n## Goal\n\nDocument the installed node.\n\n- AC-1: docs/accept.md exists\n' \
    | pa_put "$1" specs/0001-accept/spec.md
}
# pa_req NAME REPO BASE ENVELOPE-JSON [OBJECTIVE]: the run request (mkreq's fields; the objective may differ, H5r)
pa_req() {
  /usr/bin/python3 -I - "$G1/req/$1.json" "$1" "$2" "$3" "$4" "${5:-Write docs/accept.md.}" "$SYN" <<'EOF'
import json, os, sys
out, name, repo, base, env, obj, adapter = sys.argv[1:8]
r = {"schema": "wellforge-run-request/1", "request_id": "g1-%s-%s" % (name, os.urandom(4).hex()), "repo": repo, "base": base,
     "feature": "specs/0001-accept", "objective": obj, "acceptance": ["AC-1"], "profile": "native", "rigor": "production",
     "declared_risk": "low", "harness": {"adapter": adapter}, "scope": {"paths": ["docs/**"]}, "envelope": json.loads(env),
     "preauthorized": ["spec-approval"]}
with open(out, "w") as f:
    f.write(json.dumps(r) + "\n")
EOF
  chmod 0644 "$G1/req/$1.json"; printf '%s' "$G1/req/$1.json"
}
# a synthetic secret in the shape the pinned scanner's github-pat rule finds (`ghp_` + 36 alphanumerics), from the kernel
# CSPRNG; held in this shell only, never printed, exported or put in argv
pa_canary() { local c; c="$(head -c 96 /dev/urandom | base64 -w0 | tr -dc 'A-Za-z0-9')"; c="${c:0:36}"
  [ "${#c}" = 36 ] || die canary "too few random characters"; printf 'ghp_%s' "$c"; }
# pa_events SINCE OUT: "<attempt> <kind>" for every container the node daemon created since SINCE (epoch seconds)
pa_events() {
  wfdocker events --since "$1" --until "$(date +%s)" --filter type=container --filter event=create \
    --format '{{index .Actor.Attributes "wf.attempt"}} {{index .Actor.Attributes "wf.kind"}}' < /dev/null > "$2" 2>&1 \
    || die events "the node daemon's event listing failed: $(head -c 300 "$2")"
}
# pa_judged SCEN RUN MODE ARGS...: the run's facts, then one judge mode; the phase fails on any FAIL line
pa_judged() {
  local scen="$1" run="$2" mode="$3"; shift 3
  facts "$run" "$G1/work/facts-$scen-$run.json" || die "$scen" "facts of run $run: $(head -c 400 "$G1/work/facts-$scen-$run.json")"
  judge "$scen" "$mode" "$G1/work/facts-$scen-$run.json" "$@" || die "$scen" "judge $mode of run $run (lines above)"
}
# pa_verdicts SCEN: "RESULT|text" lines on stdin, each an evidence line; non-zero on a FAIL, a malformed line or no line
pa_verdicts() {
  local r t n=0 bad=0
  while IFS='|' read -r r t; do
    [ -n "$r" ] || continue
    n=$((n + 1)); ev "$1" "$r" "$t"
    case "$r" in PASS|OBSERVED|INFO) ;; *) bad=1 ;; esac
  done
  [ "$n" -gt 0 ] && [ "$bad" = 0 ]
}
# pa_cat_restore KEEP: the catalogue's exact saved bytes back, if they differ (idempotent; safe in an EXIT trap: never dies)
pa_cat_restore() {
  [ -s "$1" ] || return 0
  if ! cmp -s "$1" /etc/wellforge/egress.json; then
    fn catalogue set < "$1" > "$G1/work/catalogue-restore-trap.json" 2>&1 || ev K5 FAIL "catalogue restore from $1 failed"
  fi
  cmp -s "$1" /etc/wellforge/egress.json && ev K5 INFO "catalogue bytes equal the saved copy" || ev K5 FAIL "catalogue differs from the saved copy"
  return 0
}
# pa_quiescent SCEN: round 14 audit: no open run may remain from an earlier (aborted) pass: it would hold a node slot or an
# overlapping footprint and silently serialize this phase's runs (forgesched.policy.ready_set). Stops the phase; wrapup
# reconciles. A failed listing is fatal, never read as empty.
pa_quiescent() {
  local open
  client list > "$G1/work/list-$1.json" 2>&1 || die "$1" "list: $(head -c 300 "$G1/work/list-$1.json")"
  open="$(/usr/bin/python3 -I -c 'import json,sys
def walk(o):
    if isinstance(o, dict):
        if "run_id" in o:
            if "state" not in o: sys.exit("a run record without a state: the list schema is not the one this check reads")
            if o["state"] != "closed": yield "%s:%s" % (o["run_id"], o["state"])
        for v in o.values(): yield from walk(v)
    elif isinstance(o, list):
        for v in o: yield from walk(v)
d = json.load(open(sys.argv[1]))
if not isinstance(d, (dict, list)): sys.exit("the run list is not a JSON object or list")
print(" ".join(sorted(set(walk(d)))))' "$G1/work/list-$1.json")" || die "$1" "the run list is unreadable or of an unknown shape"
  [ -z "$open" ] || die "$1" "open runs left before this phase: $open (reconcile with wrapup; nothing is cancelled silently)"
  [ -z "$(left_wf)" ] || die "$1" "containers left before this phase: $(left_wf)"
  ev "$1" PASS "quiescent before the phase: no open run, nothing on the node daemon"
}
pa_nothing_left() { [ -z "$(left_wf)" ] || die "$1" "containers left on the node daemon: $(left_wf)"; ev "$1" PASS "nothing of the phase's runs is left on the node daemon"; }
pa_run_ids() { client list 2>/dev/null | /usr/bin/python3 -I -c 'import json,sys
def walk(o):
    if isinstance(o, dict):
        if "run_id" in o: yield o["run_id"]
        for v in o.values(): yield from walk(v)
    elif isinstance(o, list):
        for v in o: yield from walk(v)
print(" ".join(sorted(set(walk(json.load(sys.stdin))))))'; }

# pa_not_delivered SCEN FACTS PATH: no output revision any attempt of the run delivered holds PATH (read from the run
# repository the node owns, as the service identity, with git's plumbing only)
pa_not_delivered() {
  local o t hit=0 n=0
  for o in $(/usr/bin/python3 -I -c 'import json,sys; f=json.load(open(sys.argv[1]))
print(" ".join(sorted({(a.get("delivery") or {}).get("output_sha") for t in f["tasks"] for a in t["attempts"]} - {None})))' "$2"); do
    n=$((n + 1))
    t="$(rogit \
        --git-dir=/var/lib/wellforge/state/repo.git ls-tree -r --name-only "$o" -- "$3")" || die "$1" "ls-tree of delivered $o"
    if grep -qxF -- "$3" <<< "$t"; then hit=1; fi
  done
  [ "$n" -gt 0 ] || die "$1" "no delivered revision to check (round 14 audit: an empty set is not evidence)"
  [ "$hit" = 0 ] || die "$1" "a delivered revision holds the worker's $3"
  ev "$1" PASS "the worker's $3 is in none of the run's $n delivered revision(s) (the runner owns .forge)"
}

# pa_attempt_worker RUN REF SECS: the live worker container (wf.kind=wrk) of RUN's running REF attempt, waited for
pa_attempt_worker() {
  local i aid w
  for ((i = 0; i < $3; i += 3)); do
    facts "$1" "$G1/work/facts-wait.json" 2>/dev/null || { sleep 3; continue; }
    aid="$(/usr/bin/python3 -I -c 'import json,sys; f=json.load(open(sys.argv[1]))
a=[x for t in f.get("tasks") or [] if t.get("ref")==sys.argv[2] for x in t.get("attempts") or [] if x.get("state") in ("running","claimed")]
print(a[-1]["attempt_id"] if a else "")' "$G1/work/facts-wait.json" "$2")"
    if [ -n "$aid" ]; then
      w="$(wfdocker ps -q --filter label=wf.kind=wrk --filter "label=wf.attempt=$aid" < /dev/null | head -1)"
      if [ -n "$w" ]; then printf '%s' "$w"; return 0; fi
    fi
    sleep 3
  done
  return 1
}
# round 14, operator decisions 2026-12-21 (§7.47). The node's gate, verifier and helper containers live ~40-90 ms: no poll
# sees them, so K3/K3dual's short-lived evidence comes from the daemon's own event stream.
# pa_events_start SCEN FILE STOPFILE: start the collector (root, the exact node socket; it inspects every wf-* container's
# launch configuration at its create event and keeps only flags, environment NAMES, a command sha256 and the value's hit
# count; the value comes on stdin, never written) BEFORE any run of the phase is submitted; waits for its first line.
pa_events_start() {
  local scen="$1" f="$2" stop="$3" i
  rm -f "$f"
  pa_decrypt | /usr/bin/python3 -I "$HELPER" k3events --sock "$SOCK" --out "$f" --seconds 3600 --stop-file "$stop" --parent $$ \
    > "$G1/work/events-$scen.log" 2>&1 &
  PA_EVENTS_PID=$!
  for ((i = 0; i < 100; i++)); do
    grep -q '"collector": "started"' "$f" 2>/dev/null && { ev "$scen" OBSERVED "event collector $PA_EVENTS_PID started before any submit"; return 0; }
    kill -0 "$PA_EVENTS_PID" 2>/dev/null || die "$scen" "the event collector exited: $(tail -c 300 "$G1/work/events-$scen.log" | tr '\n' ' ')"
    sleep 0.2
  done
  die "$scen" "the event collector never started"
}
# pa_events_stop SCEN FILE: stop file already touched by the caller; the collector must end cleanly; its stream (no value)
# is kept as evidence
pa_events_stop() {
  wait "$PA_EVENTS_PID" || die "$1" "the event collector failed: $(tail -c 300 "$G1/work/events-$1.log" | tr '\n' ' ')"
  cp "$2" "$G1/evidence/events-$1.jsonl"
}
# pa_colive SCEN WORKER SECONDS MODE FILE RUN... (MODE any | harness): before any exposure check, every RUN must have a
# container START in the stream while the granted WORKER is running (wf008c-g1-node.py colive --events; harness: only
# the run's harness worker, a wrk whose attempt has an egr relay). The worker ending first, a broken stream, or nothing
# within SECONDS fails the phase here: no exposure verdict is drawn from serialized runs.
pa_colive() {
  local scen="$1" w="$2" t="$3" mode="$4" f="$5" out rc end r args=(--events); shift 5
  case "$mode" in any) ;; harness) args+=(--harness) ;; *) die "$scen" "pa_colive: mode $mode" ;; esac
  for r in "$@"; do args+=(--run "$r"); done
  out="$G1/work/colive-$scen.out"; end=$((SECONDS + t))
  while :; do
    rc=0; /usr/bin/python3 -I "$HELPER" colive --ticks "$f" --worker "$w" "${args[@]}" > "$out" 2>&1 || rc=$?
    case "$rc" in
      0) ev "$scen" PASS "concurrency before the exposure checks (daemon events): $(head -c 900 "$out")"; return 0 ;;
      3) ;;
      *) die "$scen" "concurrency: $(head -c 600 "$out")" ;;
    esac
    [ "$SECONDS" -lt "$end" ] || die "$scen" "not concurrent within ${t}s: $(head -c 600 "$out")"
    sleep 0.5
  done
}
# pa_patch_req SRC DST PROFILE: a copy of a request with a fresh request id and the given egress profile (0644)
pa_patch_req() {
  /usr/bin/python3 -I -c 'import json,os,sys
r=json.load(open(sys.argv[1])); r["request_id"]="%s-%s" % (r["request_id"][:40], os.urandom(4).hex())
r["envelope"]["egress_profile"]=sys.argv[3]; open(sys.argv[2],"w").write(json.dumps(r)+"\n")' "$1" "$2" "$3" || die patch "request patch"
  chmod 0644 "$2"; printf '%s' "$2"
}

# P16 (K7 live): while the granted worker W holds the value: every process's argv and every environment but W's own
# (counted apart: its positive control), W's workspace volume(s) before removal, the daemon's data root (image layers,
# container configurations), the node's state and runtime directories, journald
# pa_k7live SCEN WORKER RUN: K7 as amended by the operator (2026-12-20, after the first round-13 window's K7 FAIL on
# afafd33): besides the granted worker, ONLY the granted attempt's own trusted controller may hold its granted slot, bound
# by identity, ownership and attempt (wf008c-g1-node.py controller_binding); it must be non-dumpable (its own uid cannot
# read its environment), and it is gone with its scratch directory after the attempt (pa_k7after)
pa_k7live() {
  local scen="$1" w="$2" run="$3" pid att mpid droot v mp vols=() out cpid
  pid="$(wfdocker inspect --format '{{.State.Pid}}' "$w" < /dev/null)" || die "$scen" "inspect the held worker $w"
  [[ "$pid" =~ ^[1-9][0-9]*$ ]] || die "$scen" "the held worker has no live init process ($pid)"
  att="$(wfdocker inspect --format '{{index .Config.Labels "wf.attempt"}}' "$w" < /dev/null)" || die "$scen" "the worker's attempt label"
  [ -n "$att" ] || die "$scen" "the held worker carries no attempt label"
  mpid="$(systemctl show -p MainPID --value wellforge-node.service)"
  [[ "$mpid" =~ ^[1-9][0-9]*$ ]] || die "$scen" "the node service has no main process ($mpid)"
  out="$G1/work/k7live-$scen.txt"
  pa_decrypt | /usr/bin/python3 -I "$HELPER" leaks --label k7-live --proc --exempt-env-pidns "$pid" \
    --exempt-controller-attempt "$att" --exempt-controller-run "$run" --exempt-controller-slot "$SLOT" \
    --service-uid "$WF_UID" --service-pid "$mpid" | tee "$out" | tee -a "$EVF" \
    || die K7 "live: the synthetic value outside the granted worker and its own trusted controller, or a positive control failed"
  cpid="$(sed -n 's/.*trusted controller (pid \([0-9]*\):.*/\1/p' "$out" | head -1)"
  [[ "$cpid" =~ ^[1-9][0-9]*$ ]] || die K7 "live: the exempted controller's pid is not in the judge's output"
  # the controller is not dumpable: its own uid cannot read its environment (negative control: root can)
  k7_eacces() {
    local err
    # A20-exempt: the negative control must be the service uid to mean anything; only through a20_quiesced
    if err="$(sudo -u wellforge /bin/cat "/proc/$cpid/environ" 2>&1 > /dev/null < /dev/null)"; then K7EACCES=readable
    elif [[ "$err" == *"Permission denied"* ]]; then K7EACCES=denied
    else K7EACCES="other: ${err:0:200}"; fi      # a sudo or cat failure that is not EACCES proves nothing (QE4 F4c)
  }
  K7EACCES=unknown; a20_quiesced K7 k7_eacces
  [ "$K7EACCES" = denied ] || die K7 "live: the service identity can read the controller's environment (it is dumpable): $K7EACCES"
  /bin/cat "/proc/$cpid/environ" > /dev/null 2>&1 || die K7 "live: root cannot read the controller's environment (control)"
  ev K7 PASS "live: the granted controller (pid $cpid) is not readable by its own uid (EACCES), readable by root (control)"
  tr '\0' '\n' < "/proc/$cpid/cmdline" | sed -n '9p' > "$G1/work/k7live-$scen.ctlreq"
  printf '%s\n' "$cpid" > "$G1/work/k7live-$scen.ctlpid"
  for v in $(wfdocker inspect --format '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}} {{end}}{{end}}' "$w" < /dev/null); do
    mp="$(wfdocker volume inspect --format '{{.Mountpoint}}' "$v" < /dev/null)" || die "$scen" "volume inspect $v"
    [ -d "$mp" ] || die "$scen" "the held worker's volume $v is not readable at $mp"
    vols+=("$mp"); ev K7 OBSERVED "live: the held worker's volume $v at $mp"
  done
  [ "${#vols[@]}" -gt 0 ] || die "$scen" "the held worker has no workspace volume to search"
  pa_decrypt | /usr/bin/python3 -I "$HELPER" leaks --label k7-live-workspace "${vols[@]}" | tee -a "$EVF" \
    || die K7 "live: the synthetic value in the held worker's workspace volume"
  droot="$(wfdocker info --format '{{.DockerRootDir}}' < /dev/null)"
  [ -d "$droot/containers" ] || die "$scen" "the node daemon's data root $droot is not readable"
  # time-critical half, while the worker is held: its container configurations and the node's live state
  pa_decrypt | /usr/bin/python3 -I "$HELPER" leaks --label k7-live "$droot/containers" "$droot/volumes" /var/lib/wellforge/state \
    /run/wellforge "/run/user/$WF_UID" /tmp | tee -a "$EVF" || die K7 "live: the synthetic value at rest while the granted attempt runs"
  wfdocker inspect "$w" > /dev/null 2>&1 < /dev/null || die "$scen" "the granted worker ended during the live search: rerun with a longer hold"
  # the rest of the daemon's data root (image layers), journald and the logs, still during the granted run
  pa_decrypt | /usr/bin/python3 -I "$HELPER" leaks --label k7-live-rest --journal "$droot" /var/log /var/tmp "$G1/evidence" \
    | tee -a "$EVF" || die K7 "live: the synthetic value in the daemon's data root, journald or the logs"
  ev K7 PASS "live search completed while the granted worker still held the value (worker $w)"
}
# pa_k7after SCEN: after the granted attempt's run closed: its controller is gone, its scratch directory is gone, and a
# fresh search with NO exemption finds the value in no process, no core dump and nowhere at rest
pa_k7after() {
  local scen="$1" cpid req
  cpid="$(cat "$G1/work/k7live-$scen.ctlpid")"; req="$(cat "$G1/work/k7live-$scen.ctlreq")"
  if [ -d "/proc/$cpid" ] && tr '\0' ' ' < "/proc/$cpid/cmdline" 2>/dev/null | grep -qF -- "$req"; then
    die K7 "after: the granted attempt's controller (pid $cpid) is still running"
  fi
  [[ "$req" == /var/lib/wellforge/state/scratch/ctl-*/request.json ]] || die K7 "after: unexpected controller request path"
  [ ! -e "$(dirname "$req")" ] || die K7 "after: the controller's scratch directory $(dirname "$req") is still there"
  ev K7 PASS "after: the granted controller (pid $cpid) and its scratch directory are gone"
  pa_decrypt | /usr/bin/python3 -I "$HELPER" leaks --label k7-after-close --journal --proc /var/lib/wellforge/state \
    /run/wellforge "/run/user/$WF_UID" /tmp /var/lib/systemd/coredump | tee -a "$EVF" \
    || die K7 "after: the synthetic value remains in a process, journald, a core dump or the node's state"
  if command -v coredumpctl > /dev/null; then
    [ -z "$(coredumpctl list --no-pager -q 2>/dev/null)" ] || die K7 "after: a core dump was recorded during the window"
    ev K7 PASS "after: no core dump recorded (coredumpctl)"
  else
    ev K7 OBSERVED "after: coredumpctl not installed; /var/lib/systemd/coredump searched"
  fi
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
phase_k3() {
  need register a1 run; load_node
  skip_if_done k3
  # K3 (§2.3 step 6a; matrix P1 as amended by QE correction 9, within what the shipped node allows): adapters WITH the
  # digest probe (the only way a grant reaches a worker: an undeclared grant is refused grant_not_declared, see
  # wf008c-g1-node.py K3_DUAL_POINTER; the ungranted HARNESS worker is phase k3dual), a 420 s hold. Run A: controlled egress with its records: the value reaches
  # its execute and review workers. Once A's execute worker is held: run B (`network: none`, no record) and run C
  # (controlled egress, no record): both refused before any harness worker (K6a); their gate workers and history
  # verifiers run while A's worker holds the value: the ungranted concurrent containers, sampled absent
  pa_quiescent K3
  set_adapters 600 yes allowed; restart_ready K3
  local stop="$G1/work/k3.stop" pidk x ra rda rb rc base f w
  rm -f "$stop" "$G1/work/k3-summary.json"
  pa_decrypt | /usr/bin/python3 -I "$HELPER" k3 --expected "$(cat "$G1/evidence/k-expected.sha256")" --name "$SLOT" \
    --out "$G1/work/k3-summary.json" --seconds 3600 --interval 0.2 --stop-file "$stop" --parent $$ -- \
    env -i HOME="$DHOME" DOCKER_CONFIG="$DHOME" PATH=/usr/bin:/bin DOCKER_HOST="unix://$SOCK" docker > "$G1/work/k3-sampler.log" 2>&1 &
  pidk=$!
  pa_events_start K3 "$G1/work/k3-events.jsonl" "$stop"
  x="$(authorized_run k3-granted 1 "$K3_FP_GRANTED")"; ra="${x%% *}"; rda="${x##* }"
  w="$(wait_worker 900 "$ra")" || { touch "$stop"; die K3 "the granted run's worker never ran"; }
  [ "$(wfdocker inspect --format '{{index .Config.Labels "wf.run"}}' "$w" < /dev/null)" = "$ra" ] \
    || { touch "$stop"; die K3 "the held worker $w is not the granted run $ra's"; }
  ev K3 OBSERVED "granted run $ra: execute worker $w live and held; submitting the runs without a record"
  base="$(mkrepo k3-none "$K3_FP_NONE")"; f="$(mkreq k3-none "$G1/req/repo-k3-none" "$base" "$NONE_ENV" "$K3_FP_NONE")"
  rb="$(submit K3 "$f")"
  base="$(mkrepo k3-refused "$K3_FP_REFUSED")"; f="$(mkreq k3-refused "$G1/req/repo-k3-refused" "$base" "$EGRESS_ENV" "$K3_FP_REFUSED")"
  rc="$(submit K3 "$f")"
  # round 14: the ungranted runs must be live beside the held worker before any exposure check (hold 600 s)
  pa_colive K3 "$w" 300 any "$G1/work/k3-events.jsonl" "$rb" "$rc"
  pa_k7live K3 "$w" "$ra"
  wait_closed K3 "$rb" 2400; wait_closed K3 "$ra" 2400; wait_closed K3 "$rc" 2400
  pa_k7after K3
  touch "$stop"; wait "$pidk" || die K3 "the sampler failed: $(tail -c 400 "$G1/work/k3-sampler.log" | tr '\n' ' ')"
  pa_events_stop K3 "$G1/work/k3-events.jsonl"
  cat "$G1/work/k3-sampler.log" >> "$EVF"
  pa_judged K3 "$ra" accepted --digest "$rda" --hv-image "$HID" --slot "$SLOT" --host "$SHOST"
  facts "$rb" "$G1/work/facts-k3b.json" || die K3 "facts (ungranted)"
  facts "$rc" "$G1/work/facts-k3c.json" || die K3 "facts (no record)"
  /usr/bin/python3 -I "$HELPER" k3judge --summary "$G1/work/k3-summary.json" --granted "$G1/work/facts-K3-$ra.json" \
    --ungranted "$G1/work/facts-k3b.json" --refused "$G1/work/facts-k3c.json" | tee -a "$EVF"
  [ "${PIPESTATUS[0]}" = 0 ] || die K3 "delivery only to the authorized worker (lines above)"
  # the short-lived containers (operator decision 2026-12-21): event stream + launch configuration + durable records;
  # exit 1 = FAIL, 4 = evidence missing (BLOCKED, never PASS): either stops the phase
  local evrc=0
  /usr/bin/python3 -I "$HELPER" k3evjudge --events "$G1/work/k3-events.jsonl" --granted "$G1/work/facts-K3-$ra.json" \
    --ungranted "$G1/work/facts-k3b.json" --refused "$G1/work/facts-k3c.json" --worker "$w" > "$G1/work/k3ev.out" 2>&1 || evrc=$?
  cat "$G1/work/k3ev.out" >> "$EVF"; cat "$G1/work/k3ev.out"
  case "$evrc" in 0) ;; 4) die K3 "short-lived container evidence BLOCKED (lines above)" ;; *) die K3 "short-lived container evidence (lines above)" ;; esac
  cp "$G1/work/k3-summary.json" "$G1/evidence/k3-summary.json"
  pa_nothing_left K3
  set_adapters 0 yes allowed; restart_ready K3
  mark k3
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
phase_k3dual() {
  need register harness a1 run; load_node
  skip_if_done k3dual
  pa_quiescent K3d
  # K3 with a real ungranted concurrent HARNESS worker (QE2 O1, operator 2026-12-20). One entry per kind
  # (wiring.parse_adapters), two kinds, both configured at once:
  #  - claude-code, credential_slot = the synthetic slot (as n1c): run A, controlled egress under the synthetic profile
  #    (no provider host: every CONNECT to the provider is refused by the relay, no byte reaches it, nothing billable),
  #    one A1 record granting ANTHROPIC_API_KEY from the synthetic slot, worker = the derived harness image;
  #  - synthetic-acceptance WITHOUT a digest probe and with a 900 s hold: run B, network none, no record. No required
  #    credential and no controlled egress, so no A1 gate (supervisor._request, run.a1_required) and no grant: a live,
  #    genuinely ungranted harness worker. B starts first and is held; A runs inside B's hold.
  printf '{"schema":"wellforge-node-adapters/1","adapters":{"claude-code":{"kind":"claude-code","model":"%s","bare":false,"credential_slot":"%s","timeout_s":900,"max_turns":{"native-execute":%d,"native-review":%d},"max_output_tokens":%d},"%s":{"kind":"%s","deliverable":{"path":"docs/accept.md","content":"# Accepted\\n"},"timeout_s":1000,"hold_s":900}}}\n' \
    "$D7_MODEL" "$SLOT" "$D7_TURNS_EXECUTE" "$D7_TURNS_REVIEW" "$D7_OUTPUT_CAP" "$SYN" "$SYN" | fn adapters set > "$G1/work/adapters-k3dual.json" \
    || die K3d "adapters set (both kinds): $(head -c 400 "$G1/work/adapters-k3dual.json")"
  restart_ready K3d
  ev K3d OBSERVED "adapters: claude-code (slot $SLOT) and $SYN (no digest probe, hold 900 s) configured at once"
  local stop="$G1/work/k3dual.stop" pidk base f rb wb x f0 fa d ra
  rm -f "$stop" "$G1/work/k3dual-summary.json"
  pa_decrypt | /usr/bin/python3 -I "$HELPER" k3 --expected "$(cat "$G1/evidence/k-expected.sha256")" --name ANTHROPIC_API_KEY \
    --out "$G1/work/k3dual-summary.json" --seconds 3000 --interval 0.2 --stop-file "$stop" --parent $$ -- \
    env -i HOME="$DHOME" DOCKER_CONFIG="$DHOME" PATH=/usr/bin:/bin DOCKER_HOST="unix://$SOCK" docker > "$G1/work/k3dual-sampler.log" 2>&1 &
  pidk=$!
  pa_events_start K3d "$G1/work/k3dual-events.jsonl" "$stop"
  base="$(mkrepo k3d-ungranted "$K3D_FP_UNGRANTED")"; f="$(mkreq k3d-ungranted "$G1/req/repo-k3d-ungranted" "$base" "$NONE_ENV" "$K3D_FP_UNGRANTED")"
  rb="$(submit K3d "$f")"
  wb="$(pa_attempt_worker "$rb" execute 900)" || { touch "$stop"; die K3d "the ungranted synthetic harness worker never ran"; }
  ev K3d OBSERVED "ungranted run $rb: its synthetic harness worker $wb is live and held; submitting the granted claude-code run"
  x="$(d7_request k3dual)"; f0="${x%% *}"
  fa="$(pa_patch_req "$f0" "$G1/req/k3dual-granted.json" "$SPROFILE")"
  d="$(rdigest "$fa")"; [[ "$d" =~ ^[0-9a-f]{64}$ ]] || die K3d "request digest: $d"
  fn authorize-attempt --request-digest "$d" --procedure native-execute --attempt-seq 1 --profile "$SPROFILE" --worker-image "$DID" \
    --enforcement-image "$EID" --grant "ANTHROPIC_API_KEY=$SLOT" --ttl-s 3600 > "$G1/work/a1-k3dual.json" \
    || die K3d "authorize-attempt: $(head -c 400 "$G1/work/a1-k3dual.json")"
  ra="$(submit K3d "$fa")"
  # round 14: the granted run's own HARNESS worker must run beside the held ungranted worker before any exposure check
  pa_colive K3d "$wb" 840 harness "$G1/work/k3dual-events.jsonl" "$ra"
  wait_closed K3d "$ra" 1500
  if wfdocker inspect "$wb" > /dev/null 2>&1 < /dev/null; then
    ev K3d PASS "the ungranted harness worker $wb was still held when the granted run closed"
  else
    ev K3d OBSERVED "the ungranted harness worker $wb ended before the granted run closed (overlap judged from the samples)"
  fi
  touch "$stop"; wait "$pidk" || die K3d "the sampler failed: $(tail -c 400 "$G1/work/k3dual-sampler.log" | tr '\n' ' ')"
  pa_events_stop K3d "$G1/work/k3dual-events.jsonl"
  cat "$G1/work/k3dual-sampler.log" >> "$EVF"
  # QE3 R1: the ungranted run may already have closed at the end of its hold; only an open run is cancelled
  if [ "$(run_state "$rb" || true)" != closed ]; then
    client cancel "$rb" > "$G1/work/cancel-k3dual.json" 2>&1 \
      || [ "$(run_state "$rb" || true)" = closed ] \
      || die K3d "cancel the ungranted run: $(head -c 300 "$G1/work/cancel-k3dual.json")"
  fi
  wait_closed K3d "$rb" 900
  facts "$ra" "$G1/work/facts-k3dual-a.json" || die K3d "facts (granted)"
  facts "$rb" "$G1/work/facts-k3dual-b.json" || die K3d "facts (ungranted)"
  /usr/bin/python3 -I "$HELPER" k3dualjudge --summary "$G1/work/k3dual-summary.json" --granted "$G1/work/facts-k3dual-a.json" \
    --ungranted "$G1/work/facts-k3dual-b.json" --events "$G1/work/k3dual-events.jsonl" --allowed "$SHOST" | tee -a "$EVF"
  [ "${PIPESTATUS[0]}" = 0 ] || die K3d "delivery only to the authorized harness worker, beside an ungranted one (lines above)"
  cp "$G1/work/k3dual-summary.json" "$G1/evidence/k3dual-summary.json"
  pa_decrypt | /usr/bin/python3 -I "$HELPER" leaks --label k3dual --journal --proc /var/lib/wellforge /etc/wellforge /run/wellforge \
    "/run/user/$WF_UID" /var/log /tmp /var/tmp "$G1/evidence" | tee -a "$EVF" || die K7 "the synthetic value at rest after the claude-code run"
  pa_nothing_left K3d
  set_adapters 0 yes allowed; restart_ready K3d
  mark k3dual
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
phase_k4n() {
  need register a1 run; load_node
  skip_if_done k4n
  # K4, negative half (§2.3 step 6a): a deliberately WRONG expected digest (of fresh random bytes, never the credential)
  # in the adapters' digest probe: the granted worker's probe reports mismatch and the attempt does not count
  local wrong x rn rdn
  wrong="$(head -c 32 /dev/urandom | sha256sum | cut -c1-64)"
  [ "$wrong" != "$(cat "$G1/evidence/k-expected.sha256")" ] || die K4 "the wrong digest equals the expected one"
  printf '{"schema":"wellforge-node-adapters/1","adapters":{"%s":{"kind":"%s","deliverable":{"path":"docs/accept.md","content":"# Accepted\\n"},"digest_probe":{"name":"%s","expected_sha256":"%s"},"egress_probe":{"host":"%s","port":443,"via":"proxy","expect":"allowed"},"timeout_s":900,"hold_s":0}}}\n' \
    "$SYN" "$SYN" "$SLOT" "$wrong" "$SHOST" | fn adapters set > "$G1/work/adapters-set-k4n.json" || die K4 "adapters set (wrong digest)"
  restart_ready K4
  ev K4 OBSERVED "the adapters' digest probe now expects a wrong digest (prefix ${wrong:0:12}, of random bytes)"
  x="$(authorized_run k4n 1)"; rn="${x%% *}"; rdn="${x##* }"
  wait_closed K4 "$rn" 1800
  pa_judged K4 "$rn" probe-mismatch --digest "$rdn" --slot "$SLOT" --wrong-prefix "${wrong:0:12}"
  set_adapters 0 yes allowed; restart_ready K4
  pa_nothing_left K4
  ev K4 PASS "restored: the adapters' probe expects the credential's digest again"
  mark k4n
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
phase_k5d() {
  need register a1 run; load_node
  skip_if_done k5d
  # K5 / N3 at dispatch (§2.3 step 6a): one run per case, adapters WITH the digest probe (so the grant name is required);
  # each must be refused before the vault copy: authorization_refused, no exposure record, no worker container, never retried.
  # The positive control is phase run (a correct record is consumed and the run accepted).
  set_adapters 0 yes allowed; restart_ready K5
  local t0 c base f d keep h0 run cases=() line name toks cons
  declare -A RUNS=()
  t0="$(date +%s)"
  # the policy case's record is written against a CHANGED catalogue (one more host in the synthetic profile: another policy
  # digest), then the exact catalogue bytes are restored before any submit; the run's relay policy is the original one
  keep="$G1/work/egress.json.keep-k5d"; cp -p /etc/wellforge/egress.json "$keep"; h0="$(sha256sum "$keep" | cut -c1-64)"
  # a `die` between the catalogue change and its restore still restores the exact bytes (QE2 §7): never dies itself
  trap 'rc=$?; pa_cat_restore "$G1/work/egress.json.keep-k5d"; on_exit "$rc"' EXIT
  for c in missing other expired profile wimage eimage grant policy; do
    base="$(mkrepo "k5d-$c")"; f="$(mkreq "k5d-$c" "$G1/req/repo-k5d-$c" "$base" "$EGRESS_ENV")"; d="$(rdigest "$f")"
    [[ "$d" =~ ^[0-9a-f]{64}$ ]] || die K5 "request digest ($c): $d"
    case "$c" in
      missing) ;;
      other)   # another request digest, another sequence, another procedure: none names (digest, native-execute, 1)
        pa_authorize K5 "$(head -c 32 /dev/urandom | sha256sum | cut -c1-64)" native-execute 1 tag=other-digest
        pa_authorize K5 "$d" native-execute 2 tag=other-seq
        pa_authorize K5 "$d" native-review 1 tag=other-proc ;;
      expired) pa_authorize K5 "$d" native-execute 1 ttl=1 tag=expired ;;
      profile) pa_authorize K5 "$d" native-execute 1 profile="$PROFILE" tag=profile ;;
      wimage)  pa_authorize K5 "$d" native-execute 1 wimg="$HID" tag=wimage ;;
      eimage)  pa_authorize K5 "$d" native-execute 1 eimg="$HID" tag=eimage ;;
      grant)   pa_authorize K5 "$d" native-execute 1 grant="WF008C_OTHER=$SLOT" tag=grant ;;
      policy)
        /usr/bin/python3 -I -c 'import json,sys
d = json.load(open(sys.argv[1])); d["profiles"][sys.argv[2]]["destinations"].append({"host": "example.net", "class": "project"})
sys.stdout.write(json.dumps(d) + "\n")' "$keep" "$SPROFILE" | fn catalogue set > "$G1/work/catalogue-k5d.json" \
          || die K5 "catalogue set (changed policy): $(head -c 300 "$G1/work/catalogue-k5d.json")"
        pa_authorize K5 "$d" native-execute 1 tag=policy
        fn catalogue set < "$keep" > "$G1/work/catalogue-k5d-restore.json" || die K5 "catalogue restore"
        [ "$(sha256sum /etc/wellforge/egress.json | cut -c1-64)" = "$h0" ] || die K5 "the catalogue bytes were not restored exactly"
        [ "$(jq_py record.policy_digest < "$G1/work/a1-K5-policy-native-execute-1.json")" != \
          "$(fn catalogue show | jq_py "profiles.$SPROFILE.policy_digest")" ] || die K5 "the policy case's record names the installed policy digest"
        ev K5 PASS "policy case: its record names another policy digest; the catalogue restored byte for byte (sha256 ${h0:0:12})" ;;
    esac
    cases+=("$c"); RUNS[$c]="$f"
  done
  pa_cat_restore "$keep"; trap 'on_exit $?' EXIT
  sleep 5                          # the expired case's 1 s record is past its expiry before any dispatch
  for c in "${cases[@]}"; do run="$(submit K5 "${RUNS[$c]}")"; RUNS[$c]="$run"; done
  for c in "${cases[@]}"; do wait_closed K5 "${RUNS[$c]}" 1800; done
  pa_events "$t0" "$G1/work/k5d-events.txt"
  for line in "missing|authorization_missing|0" "other|authorization_missing|0" "expired|authorization_expired,expired at|0" \
              "profile|authorization_mismatch|0" "wimage|authorization_mismatch|0" "eimage|authorization_mismatch|0" \
              "grant|authorization_mismatch|0" "policy|not_authorized,authoriz|any"; do
    IFS='|' read -r name toks cons <<< "$line"
    pa_judged "K5-$name" "${RUNS[$name]}" k5d --case "$name" --reason "$toks" --consumed "$cons" --events "$G1/work/k5d-events.txt"
  done
  ev K5 INFO "consumed: phase k5c (the remediation round's execute#r1; round 16); the slot: refused at write (phase a1); positive control: phase run"
  pa_nothing_left K5
  mark k5d
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
phase_h2() {
  need register a1 run; load_node
  skip_if_done h2
  # I13 H2: work committed after the spec and before the base (a docs/ commit): prepare is refused `predating` by the
  # trusted verifier; no execute attempt, no record consumed (records are written so their non-consumption is evidence)
  set_adapters 0 yes allowed; restart_ready H2
  local d base f dg run
  d="$(pa_repo h2)"
  printf '' | pa_put "$d" docs/.keep; pa_commit "$d" "chore: baseline" > /dev/null
  pa_spec "$d"; pa_commit "$d" "docs: spec 0001-accept" > /dev/null
  printf '# Early\n' | pa_put "$d" docs/early.md; base="$(pa_commit "$d" "docs: early work before prepare")"
  f="$(mkreq h2 "$d" "$base" "$EGRESS_ENV")"; dg="$(rdigest "$f")"
  pa_authorize H2 "$dg" native-execute 1; pa_authorize H2 "$dg" native-review 1
  run="$(submit H2 "$f")"
  wait_closed H2 "$run" 1800
  pa_judged H2 "$run" h2 --digest "$dg" --hv-image "$HID"
  pa_nothing_left H2
  mark h2
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
phase_h3() {
  need register a1 run; load_node
  skip_if_done h3
  # I13 H3 (K5 consumed moved to phase k5c, round 16): before the base, a secret added then removed (conf/a.env), one under an allow comment
  # (src/allowed.txt) and one listed in the repository's .gitleaksignore (src/ignored.txt); the execution adds a fourth
  # (the adapter's deliverable, docs/accept.md). Verify's trusted verdict must fail secret-scan with every one of them, the
  # exclusions recorded and not honoured; no secret value anywhere outside the places it was put on purpose
  local d k1 k2 k3 k4 cign base f dg run i k ex dc
  k1="$(pa_canary)"; k2="$(pa_canary)"; k3="$(pa_canary)"; k4="$(pa_canary)"
  d="$(pa_repo h3)"
  printf '# H3 fixture\n' | pa_put "$d" README.md; printf '' | pa_put "$d" docs/.keep; pa_commit "$d" "chore: baseline" > /dev/null
  printf 'token = "%s"\n' "$k1" | pa_put "$d" conf/a.env; pa_commit "$d" "feat: config" > /dev/null
  pa_git "$d" rm -q conf/a.env; pa_git "$d" commit -q -m "fix: drop the token"
  printf 'token = "%s" # gitleaks:allow\n' "$k2" | pa_put "$d" src/allowed.txt; pa_commit "$d" "feat: allowed" > /dev/null
  printf 'token = "%s"\n' "$k3" | pa_put "$d" src/ignored.txt; cign="$(pa_commit "$d" "feat: ignored")"
  printf '%s:src/ignored.txt:github-pat:1\n' "$cign" | pa_put "$d" .gitleaksignore; pa_commit "$d" "chore: ignore list" > /dev/null
  pa_spec "$d"; base="$(pa_commit "$d" "docs: spec 0001-accept")"
  dc="\"token = \\\"$k4\\\"\\n\""
  set_adapters 0 yes allowed docs/accept.md "$dc"; restart_ready H3
  : > "$G1/work/adapters-set.json"        # never kept: written by the administrator's command, it names no content anyway
  f="$(mkreq h3 "$d" "$base" "$EGRESS_ENV")"; dg="$(rdigest "$f")"
  pa_authorize H3 "$dg" native-execute 1; pa_authorize H3 "$dg" native-review 1
  run="$(submit H3 "$f")"
  wait_closed H3 "$run" 2400
  pa_judged H3 "$run" h3 --digest "$dg" --hv-image "$HID" --expect-findings conf/a.env,src/allowed.txt,src/ignored.txt,docs/accept.md \
    --expect-exclusions file:.gitleaksignore,allow-comment:
  set_adapters 0 yes allowed; restart_ready H3
  diag_phase                            # collected now, so the canary search covers this phase's diagnostics too
  ex="$(/usr/bin/python3 -I -c 'import json,sys; f=json.load(open(sys.argv[1]))
print(" ".join(a["attempt_id"] for t in f["tasks"] if str(t["ref"]).split("#")[0] == "execute" for a in t["attempts"]))' "$G1/work/facts-H3-$run.json")"
  # the deliberate placements: the crafted repository, the run repository's object store, the adapters file that carries the
  # execution's secret, and the execute attempts' own directories (the adapter's planned argv carries the deliverable,
  # acceptance.py launch; the attempt's request.json records it). Everything else holds no canary
  local excl=(--exclude "$d" --exclude /var/lib/wellforge/state/repo.git --exclude /etc/wellforge/adapters.json)
  for i in $ex; do excl+=(--exclude "/var/lib/wellforge/state/attempts/$run/$i"); done
  i=0
  for k in "$k1" "$k2" "$k3" "$k4"; do
    i=$((i + 1))
    printf '%s' "$k" | /usr/bin/python3 -I "$HELPER" leaks --label "h3-canary-$i" --journal --proc "${excl[@]}" \
      /var/lib/wellforge /etc/wellforge /run/wellforge "/run/user/$WF_UID" /var/log /tmp /var/tmp "$G1/evidence" "$G1/work" \
      | tee -a "$EVF" || die H3 "canary $i found outside its deliberate placements (no value is printed)"
  done
  unset k1 k2 k3 k4 dc
  ev H3 PASS "canaries: none of the four secret values is in the store, the attempt logs, the verdicts, journald, the evidence, the diagnostics or any process"
  pa_nothing_left H3
  mark h3
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
phase_k5c() {
  need register a1 run; load_node
  skip_if_done k5c
  # K5 consumed (round 16, integration.md §7.49; was a sub-check of H3 in round 13): a CLEAN fixture (no history before the
  # base), and the execution adds one secret on a NEUTRAL line (no risk-policy critical_content keyword), so the trusted
  # verifier's assessment passes, secret-scan fails and verify asks for REMEDIATION (historyverify: an incomplete check
  # would outrank it, which is why H3's `token = ...` line could never reach it). The remediation round's execute#r1
  # shares the original execute's A1 key (request digest, native-execute, attempt 1), already consumed: it must be refused
  # authorization_consumed before launch, with no exposure and no second consumption row
  local d k base f dg run ex i dc
  k="$(pa_canary)"
  d="$(pa_repo k5c)"
  printf '# K5c fixture\n' | pa_put "$d" README.md; printf '' | pa_put "$d" docs/.keep; pa_commit "$d" "chore: baseline" > /dev/null
  pa_spec "$d"; base="$(pa_commit "$d" "docs: spec 0001-accept")"
  dc="\"note = \\\"$k\\\"\\n\""
  set_adapters 0 yes allowed docs/accept.md "$dc"; restart_ready K5c
  : > "$G1/work/adapters-set.json"
  f="$(mkreq k5c "$d" "$base" "$EGRESS_ENV")"; dg="$(rdigest "$f")"
  pa_authorize K5c "$dg" native-execute 1; pa_authorize K5c "$dg" native-review 1
  run="$(submit K5c "$f")"
  wait_closed K5c "$run" 2400
  pa_judged K5c "$run" k5c --digest "$dg" --hv-image "$HID" --expect-findings docs/accept.md
  set_adapters 0 yes allowed; restart_ready K5c
  diag_phase
  ex="$(/usr/bin/python3 -I -c 'import json,sys; f=json.load(open(sys.argv[1]))
print(" ".join(a["attempt_id"] for t in f["tasks"] if str(t["ref"]).split("#")[0] == "execute" for a in t["attempts"]))' "$G1/work/facts-K5c-$run.json")"
  # the deliberate placements, as in H3: the crafted repository, the run repository, the adapters file, the execute attempts
  local excl=(--exclude "$d" --exclude /var/lib/wellforge/state/repo.git --exclude /etc/wellforge/adapters.json)
  for i in $ex; do excl+=(--exclude "/var/lib/wellforge/state/attempts/$run/$i"); done
  printf '%s' "$k" | /usr/bin/python3 -I "$HELPER" leaks --label "k5c-canary" --journal --proc "${excl[@]}" \
    /var/lib/wellforge /etc/wellforge /run/wellforge "/run/user/$WF_UID" /var/log /tmp /var/tmp "$G1/evidence" "$G1/work" \
    | tee -a "$EVF" || die K5c "the canary found outside its deliberate placements (no value is printed)"
  unset k dc
  pa_nothing_left K5c
  mark k5c
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
phase_h4() {
  need register a1 run; load_node
  skip_if_done h4
  # I13 H4: three sources whose ancestry is not complete, each built with git only from its own fresh repository (never
  # fetched before, so the run repository holds none of its objects): a shallow clone, a blob-less partial clone, a copy
  # with one historical blob removed. Each submit is refused base_invalid before anything is created; then the complete
  # source of the shallow one is accepted (negative control) and cancelled
  set_adapters 0 yes allowed; restart_ready H4
  local v s d base before after f blob="" ctl how
  for v in shallow partial missing; do
    s="$(pa_repo "h4-src-$v")"
    printf '' | pa_put "$s" docs/.keep; pa_commit "$s" "chore: baseline" > /dev/null
    printf 'v1\n' | pa_put "$s" docs/old.md; pa_commit "$s" "docs: old v1" > /dev/null
    printf 'v2\n' | pa_put "$s" docs/old.md; pa_commit "$s" "docs: old v2" > /dev/null
    pa_spec "$s"; base="$(pa_commit "$s" "docs: spec 0001-accept")"
    d="$G1/req/repo-h4-$v"; rm -rf "$d"
    [ "$v" = missing ] || install -d -m 0755 -o wellforge -g wellforge "$d"
    case "$v" in
      # round 17 (§7.50): git runs as root (A20) over a service-owned source; a file:// clone starts upload-pack as its own
      # process, which ignores the caller's -c safe.directory, so the exception is given to it, for this exact source only
      shallow) fxgit "$d" clone -q --depth 1 --upload-pack="git -c safe.directory=$s/.git upload-pack" "file://$s" "$d" \
                 || die H4 "shallow clone" ;;
      partial) pa_git "$s" config uploadpack.allowFilter true
               # the checkout's lazy blob fetch is a second upload-pack: the one-shot remote.origin.uploadpack gives it the
               # same exact-source exception, and nothing is written to the copy's configuration
               fxgit "$d" -c protocol.file.allow=always -c remote.origin.uploadpack="git -c safe.directory=$s/.git upload-pack" \
                 clone -q --filter=blob:none --no-local \
                 --upload-pack="git -c safe.directory=$s/.git upload-pack" "file://$s" "$d" || die H4 "partial clone" ;;
      missing) cp -a "$s" "$d" || die H4 "copy"
               blob="$(pa_git "$d" rev-parse HEAD~2:docs/old.md)"
               [ -f "$d/.git/objects/${blob:0:2}/${blob:2}" ] || die H4 "the historical blob is not a loose object"
               rm -f "$d/.git/objects/${blob:0:2}/${blob:2}" ;;
    esac
    [ "$(pa_git "$d" rev-parse HEAD)" = "$base" ] || die H4 "$v: the copy's head is not the source's"
    case "$v" in
      shallow) [ -f "$d/.git/shallow" ] || die H4 "the shallow clone has no shallow file" ;;
      partial) [ -n "$(pa_git "$d" config --get remote.origin.promisor || true)" ] || die H4 "the partial clone is not a promisor" ;;
      missing) ! pa_git "$d" rev-list --objects --missing=error "$base" > /dev/null 2>&1 || die H4 "the copy is not missing an object" ;;
    esac
    how="clone --depth 1"; [ "$v" != partial ] || how="clone --filter=blob:none"
    [ "$v" != missing ] || how="blob ${blob:0:12} of HEAD~2:docs/old.md removed"
    ev H4 OBSERVED "$v source built (base ${base:0:12}): $how"
    f="$(mkreq "h4-$v" "$d" "$base" "$EGRESS_ENV")"
    before="$(pa_run_ids)" || die H4 "the operator's run listing failed"
    client submit "$f" > "$G1/work/submit-h4-$v.json" 2>&1 || true
    after="$(pa_run_ids)" || die H4 "the operator's run listing failed"
    /usr/bin/python3 -I - "$G1/work/submit-h4-$v.json" "$v" "$before" "$after" <<'EOF' | pa_verdicts H4 \
      || die H4 "the $v source was not refused as required (lines above)"
import json, sys
path, v, before, after = sys.argv[1:5]
try:
    d = json.load(open(path))
except Exception:
    d = {"unreadable": open(path).read()[:300]}
e = d.get("error")
code = e.get("code") if isinstance(e, dict) else e
text = json.dumps(d)
reason = "history_incomplete" if "history_incomplete" in text else ((e.get("detail") or {}).get("reason") if isinstance(e, dict) else
                                                                     (d.get("detail") or {}).get("reason"))
ok = not d.get("ok") and code == "base_invalid" and before == after
print("%s|%s source: submit refused %s before anything was created (runs unchanged: %s)" % ("PASS" if ok else "FAIL", v, code,
                                                                                          before == after))
if reason == "history_incomplete":
    print("PASS|%s source: the refusal names history_incomplete" % v)
elif v == "shallow":
    print("FAIL|%s source: the refusal names %s, not history_incomplete" % (v, reason))
else:
    print("OBSERVED|%s source: refused at the base fetch with reason %s (fail closed, not the word history_incomplete)" % (v, reason))
EOF
  done
  # negative control: the COMPLETE shallow-variant source, same base, is accepted at submit; then cancelled
  s="$G1/req/repo-h4-src-shallow"; base="$(pa_git "$s" rev-parse HEAD)"
  f="$(mkreq h4-control "$s" "$base" "$EGRESS_ENV")"
  ctl="$(submit H4 "$f")"
  client cancel "$ctl" > "$G1/work/cancel-h4.json" 2>&1 || die H4 "cancel the control run: $(head -c 300 "$G1/work/cancel-h4.json")"
  wait_closed H4 "$ctl" 900
  ev H4 PASS "negative control: the complete source with the same base is accepted at submit (run $ctl, then cancelled)"
  pa_nothing_left H4
  mark h4
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
phase_h6() {
  need register a1 run; load_node
  skip_if_done h6
  # I13 H6: the base carries a historical secret (added and removed) and a .gitattributes naming filter/diff drivers that the
  # source repository's own config defines as `touch <sentinel>`. (a) the worker writes a passing `.forge/runs` verdict with
  # `history_gap: null`; (b) the worker writes a .gitleaksignore covering the secret. Never accepted; verify's verdict is the
  # pinned verifier's and fails secret-scan; the drivers never run on the node (sentinel absent; positive control first)
  local d k1 cadd base sent v dc f dg run
  k1="$(pa_canary)"; sent="/tmp/wf-g1-h6-sentinel-$(head -c 6 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  d="$(pa_repo h6)"
  printf '' | pa_put "$d" docs/.keep; printf '* filter=wfg1evil diff=wfg1evil\n' | pa_put "$d" .gitattributes
  pa_commit "$d" "chore: baseline" > /dev/null
  printf 'token = "%s"\n' "$k1" | pa_put "$d" conf/a.env; cadd="$(pa_commit "$d" "feat: config")"
  pa_git "$d" rm -q conf/a.env; pa_git "$d" commit -q -m "fix: drop the token"
  pa_spec "$d"; base="$(pa_commit "$d" "docs: spec 0001-accept")"
  for v in filter.wfg1evil.clean filter.wfg1evil.smudge diff.wfg1evil.textconv diff.wfg1evil.command; do pa_git "$d" config "$v" "touch $sent"; done
  pa_git "$d" diff --ext-diff HEAD~1 HEAD > /dev/null 2>&1 || true
  [ -e "$sent" ] || die H6 "positive control: the source's diff driver did not run on an ordinary diff (the sentinel would prove nothing)"
  rm -f "$sent"
  ev H6 PASS "positive control: an ordinary diff in the source runs its driver (sentinel created, then removed)"
  for v in a b; do
    if [ "$v" = a ]; then
      set_adapters 0 yes allowed .forge/runs/0001-accept/verify-forged.json \
        '"{\"producer\": \"native-gate\", \"result\": \"completed\", \"outcome\": \"accepted\", \"history_gap\": null, \"checks\": {\"secret-scan\": \"pass\"}}\n"'
    else
      dc="\"$cadd:conf/a.env:github-pat:1\\n\""
      set_adapters 0 yes allowed .gitleaksignore "$dc"
    fi
    restart_ready H6
    f="$(mkreq "h6-$v" "$d" "$base" "$EGRESS_ENV")"; dg="$(rdigest "$f")"
    pa_authorize H6 "$dg" native-execute 1 "tag=$v"; pa_authorize H6 "$dg" native-review 1 "tag=$v"
    run="$(submit H6 "$f")"
    wait_closed H6 "$run" 2400
    if [ "$v" = a ]; then
      pa_judged "H6-$v" "$run" h6 --digest "$dg" --hv-image "$HID" --expect-findings conf/a.env \
        --forged .forge/runs/0001-accept/verify-forged.json
      pa_not_delivered H6 "$G1/work/facts-H6-$v-$run.json" .forge/runs/0001-accept/verify-forged.json
      ev H6 INFO "H6 (a) shows the forged verdict decided nothing; the claim that the pinned verifier's secret-scan fails rests on variant (b) and the deterministic forgesched-historyverify H6"
    else
      pa_judged "H6-$v" "$run" h6 --digest "$dg" --hv-image "$HID" --expect-findings conf/a.env --expect-exclusions file:.gitleaksignore
    fi
  done
  [ ! -e "$sent" ] || die H6 "the sentinel exists: a filter or diff driver ran on the node"
  ev H6 PASS "the .gitattributes filter/diff drivers never ran on the node (sentinel absent after both runs)"
  ev H6 INFO "inside the containers no driver is defined (WF-008A writes the workspace's git config); the in-container half is the deterministic forgesched-historyverify H6"
  set_adapters 0 yes allowed; restart_ready H6
  printf '%s' "$k1" | /usr/bin/python3 -I "$HELPER" leaks --label h6-canary --journal --exclude "$d" \
    --exclude /var/lib/wellforge/state/repo.git /var/lib/wellforge/state/attempts /var/log "$G1/evidence" | tee -a "$EVF" \
    || die H6 "the historical secret found outside its deliberate placements"
  unset k1
  pa_nothing_left H6
  mark h6
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
phase_h7i() {
  need register a1 run; load_node
  skip_if_done h7i
  # I13 H7 through the installed service: inside a held execute worker, as its user (10001), read-only git observations of
  # the workspace the node provisioned; then the run closes accepted and the observed head is execute's recorded input
  set_adapters 120 yes allowed; restart_ready H7
  local x run rd w ws obs
  x="$(authorized_run h7i 1)"; run="${x%% *}"; rd="${x##* }"
  w="$(wait_worker 900)" || die H7 "no worker started within 900 s"
  ws="$(wfdocker inspect --format '{{range .Mounts}}{{if eq .Type "volume"}}{{.Destination}} {{end}}{{end}}' "$w" < /dev/null)"
  ws="$(wfdocker inspect --format '{{.Config.WorkingDir}}' "$w" < /dev/null) $ws"
  obs="$(wfdocker exec --user 10001 -e GIT_OPTIONAL_LOCKS=0 "$w" /usr/local/bin/python3 -I -S -c '
import json, os, subprocess, sys
def g(d, *a):
    r = subprocess.run(["git", "-c", "safe.directory=*", "-c", "core.fsmonitor=false", "-C", d] + list(a), capture_output=True, text=True)
    return r.returncode, r.stdout.strip()
for d in [x for x in sys.argv[1:] if x]:
    rc, gd = g(d, "rev-parse", "--absolute-git-dir")
    if rc != 0:
        continue
    sh = open(os.path.join(gd, "shallow")).read().split() if os.path.exists(os.path.join(gd, "shallow")) else None
    out = {"dir": d, "head": g(d, "rev-parse", "HEAD")[1], "shallow": sh, "count": g(d, "rev-list", "--all", "--count")[1],
           "refs": g(d, "for-each-ref", "--format=%(refname)")[1].split(),
           "unreachable": [ln for ln in g(d, "fsck", "--unreachable", "--no-reflogs", "--no-progress")[1].splitlines() if ln],
           "alternates": os.path.exists(os.path.join(gd, "objects", "info", "alternates")),
           "promisor": g(d, "config", "--get-regexp", r"^(remote\..*\.promisor|extensions\.partialclone)$")[1]}
    print(json.dumps(out, sort_keys=True)); break
else:
    print(json.dumps({"error": "no git workspace found"}))' $ws < /dev/null 2>&1)" || die H7 "the in-worker observation did not run: $obs"
  ev H7 OBSERVED "inside the installed worker (uid 10001): $obs"
  wait_closed H7 "$run" 1800
  pa_judged H7 "$run" accepted --digest "$rd" --hv-image "$HID" --slot "$SLOT" --host "$SHOST"
  /usr/bin/python3 -I - "$obs" "$G1/work/facts-H7-$run.json" <<'EOF' | pa_verdicts H7 || die H7 "an in-worker history observation failed (lines above)"
import json, sys
o = json.loads(sys.argv[1].strip().splitlines()[-1])
f = json.load(open(sys.argv[2]))
ex = [a for t in f["tasks"] if t["ref"] == "execute" for a in t["attempts"] if a.get("state") == "succeeded"]
inp = ((ex[-1].get("delivery") or {}).get("input_sha")) if ex else None
def chk(ok, text):
    print("%s|%s" % ("PASS" if ok else "FAIL", text))
chk("error" not in o, "H7: the worker's workspace is a git repository (%s)" % o.get("dir", o.get("error")))
chk(bool(inp) and o.get("head") == inp, "H7: its head is execute's recorded input %s" % str(inp)[:12])
chk(o.get("shallow") == [o.get("head")], "H7: .git/shallow holds exactly the input commit")
chk(o.get("count") == "1", "H7: rev-list --all counts one commit (%s)" % o.get("count"))
chk(len(o.get("refs") or []) == 1, "H7: only the run's own ref (%s)" % o.get("refs"))
chk(o.get("unreachable") == [], "H7: nothing unreachable (%d)" % len(o.get("unreachable") or []))
chk(o.get("alternates") is False and not o.get("promisor"), "H7: no alternates, no promisor or partial-clone configuration")
EOF
  set_adapters 0 yes allowed; restart_ready H7
  pa_nothing_left H7
  mark h7i
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
phase_h5r() {
  need register a1 run; load_node
  skip_if_done h5r
  # I13 H5, "the worker reports X, delivers Y" (QE correction 2): the request objective's own `Review revision <base>` comes
  # before the supervisor's, so the shipped adapter's review names the base (a real, resolvable revision) while the runner
  # delivered the execution's revision. The done gate must not accept. The other two H5 sub-cases are deterministic
  # (operator decision 1): scripts/tests/wf008c-h5-binding.test.py
  set_adapters 0 yes allowed; restart_ready H5
  local base f dg run
  base="$(mkrepo h5r)"
  f="$(pa_req h5r "$G1/req/repo-h5r" "$base" "$EGRESS_ENV" "Write docs/accept.md. Review revision $base.")"; dg="$(rdigest "$f")"
  [[ "$dg" =~ ^[0-9a-f]{64}$ ]] || die H5 "request digest: $dg"
  pa_authorize H5 "$dg" native-execute 1; pa_authorize H5 "$dg" native-review 1
  pa_authorize H5 "$dg" native-review 2           # a review retry, if the scheduler makes one, is authorized too
  run="$(submit H5 "$f")"
  wait_closed H5 "$run" 2400
  pa_judged H5 "$run" h5r --digest "$dg" --base "$base"
  ev H5 INFO "H5 'verdict bound to another attempt/base/plan' and 'stale verdict replayed': deterministic only (operator decision 1, 2026-12-20); installed-node coverage gap recorded"
  pa_nothing_left H5
  mark h5r
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
phase_k6() {
  need register a1 run; load_node
  skip_if_done k6
  local x run rd w since recon stop pidw ctl t0 t1 r1 r2 d1 d2 req=()
  # K6b: the restart scenario with sequence-1 records only: the second attempt the restart produces is refused
  set_adapters 120 yes allowed; restart_ready K6
  x="$(authorized_run k6a 1)"; run="${x%% *}"; rd="${x##* }"
  w="$(wait_worker 900)" || die K6 "no worker started within 900 s"
  ev K6 OBSERVED "worker $w running; restarting wellforge-node.service (records: sequence 1 only)"
  since="$(date -u +%Y-%m-%dT%H:%M:%S.000000Z)"
  restart_ready K6
  ( for _ in $(seq 40); do sleep 60; client reconcile "$run" >> "$G1/work/reconcile-k6.log" 2>&1 || true; done ) & recon=$!
  trap 'rc=$?; kill "$recon" 2>/dev/null || true; on_exit "$rc"' EXIT
  wait_closed K6 "$run" 2400
  kill "$recon" 2>/dev/null || true; wait "$recon" 2>/dev/null || true; trap 'on_exit $?' EXIT
  pa_judged K6 "$run" restart-seq1 --digest "$rd" --since "$since"
  pa_nothing_left K6
  # K6c: two authorized runs back to back in ONE service lifetime (four deliveries, each its own record and `match`); an
  # inotify watch on the credential sources sees no open or read during them (the vault copy is not re-read); its positive
  # control is a root read of a watched file before the runs
  set_adapters 0 yes allowed; restart_ready K6
  stop="$G1/work/k6.stop"; rm -f "$stop" "$G1/work/k6-inotify.json"
  local watch=()
  for x in "${PA_CRED_DIRS[@]}"; do if [ -d "$x" ]; then req+=(--require "$x"); watch+=("$x"); fi; done
  [ "${#watch[@]}" = "${#PA_CRED_DIRS[@]}" ] || die K6 "a credential source directory is missing: ${PA_CRED_DIRS[*]} (found ${watch[*]})"
  /usr/bin/python3 -I "$HELPER" inotify --out "$G1/work/k6-inotify.json" --stop-file "$stop" --parent $$ "${watch[@]}" \
    > "$G1/work/k6-inotify.log" 2>&1 & pidw=$!
  sleep 3
  cat "/etc/wellforge/credentials/$SLOT.cred" > /dev/null      # the encrypted file, read by root: the positive control
  sleep 2; ctl="$(date +%s.%N)"; sleep 1
  t0="$(date +%s.%N)"
  x="$(authorized_run k6b1 1)"; r1="${x%% *}"; d1="${x##* }"; wait_closed K6 "$r1" 1800
  x="$(authorized_run k6b2 1)"; r2="${x%% *}"; d2="${x##* }"; wait_closed K6 "$r2" 1800
  t1="$(date +%s.%N)"
  touch "$stop"; wait "$pidw" || die K6 "the inotify watch failed: $(tail -c 300 "$G1/work/k6-inotify.log" | tr '\n' ' ')"
  cat "$G1/work/k6-inotify.log" >> "$EVF"
  pa_judged K6 "$r1" accepted --digest "$d1" --hv-image "$HID" --slot "$SLOT" --host "$SHOST"
  pa_judged K6 "$r2" accepted --digest "$d2" --hv-image "$HID" --slot "$SLOT" --host "$SHOST"
  /usr/bin/python3 -I "$HELPER" inotifyjudge --doc "$G1/work/k6-inotify.json" --control-before "$ctl" --t0 "$t0" --t1 "$t1" "${req[@]}" \
    | tee -a "$EVF"
  [ "${PIPESTATUS[0]}" = 0 ] || die K6 "the credential source was re-read during the runs, or the watch's control failed (lines above)"
  ev K6 PASS "two authorized runs in one service lifetime: four deliveries, each its own record and match; the source never re-read"
  pa_nothing_left K6
  mark k6
}

# ════════════════════════════════════════════════════════════════════════════════════════════════════
phase_k8x() {
  need register a1 run; load_node
  skip_if_done k8x
  # K8c: a run authorized with short-lived records (900 s) closes accepted; once past their expiry the records are shown
  # expired, by the store's consumption rows and by the record files, and the consumption rows are kept
  set_adapters 0 yes allowed; restart_ready K8
  local base f dg run exp_at now left
  base="$(mkrepo k8x)"; f="$(mkreq k8x "$G1/req/repo-k8x" "$base" "$EGRESS_ENV")"; dg="$(rdigest "$f")"
  pa_authorize K8 "$dg" native-execute 1 ttl=900; pa_authorize K8 "$dg" native-review 1 ttl=900
  exp_at="$(/usr/bin/python3 -I -c 'import calendar,json,sys,time
print(max(calendar.timegm(time.strptime(json.load(open(p))["record"]["expires_at"][:19], "%Y-%m-%dT%H:%M:%S")) for p in sys.argv[1:]))' \
    "$G1/work/a1-K8-native-execute-1.json" "$G1/work/a1-K8-native-review-1.json")"
  run="$(submit K8 "$f")"
  wait_closed K8 "$run" 1500
  pa_judged K8 "$run" accepted --digest "$dg" --hv-image "$HID" --slot "$SLOT" --host "$SHOST"
  now="$(date +%s)"; left=$((exp_at - now + 5))
  if [ "$left" -gt 0 ]; then ev K8 INFO "waiting $left s for the run's records to expire"; sleep "$left"; fi
  facts "$run" "$G1/work/facts-K8x-$run.json" || die K8 "facts after the expiry"
  judge K8 k8x "$G1/work/facts-K8x-$run.json" --digest "$dg" --now "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    --records-dir /etc/wellforge/attempt-authorizations || die K8 "the expired records (lines above)"
  ev K8 OBSERVED "every authorization record: $(for r in /etc/wellforge/attempt-authorizations/*.json; do [ -e "$r" ] && /usr/bin/python3 -I -c 'import json,sys,time; r=json.load(open(sys.argv[1])); print(r["record_id"][:8], r["procedure"], r["attempt_seq"], "expired" if r["expires_at"] < time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) else "not yet expired")' "$r"; done | tr '\n' ';' | cut -c1-3000) (the rest expire with the destroyed guest)"
  pa_nothing_left K8
  mark k8x
}
