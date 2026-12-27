#!/usr/bin/env bash
# WF-008C installed-node acceptance, the node side: window G1's guest (integration.md §2.3; the ordered procedure is
# RUNBOOK.md next to this file) AND the CI job `forgenode-installed-acceptance` (a GitHub-hosted ubuntu-24.04-arm runner).
#
# Runs as root (`sudo`), either INSIDE the disposable protected Linux guest from the pinned sha's `git archive` copy at
# /opt/wf-g1/src, or on a GitHub-hosted runner (GITHUB_ACTIONS=true and RUNNER_ENVIRONMENT=github-hosted, preserved through
# sudo), where phase `stage` stages the bundle and the source copy first. It refuses anywhere else. One subcommand per
# phase; each phase needs the phases before it (markers in /var/lib/wf-g1/state), is idempotent (a completed phase is
# reported and skipped; a phase interrupted half-way refuses where re-running would be unsafe) and fails closed: the first
# failed check ends the phase with a non-zero status.
#
# The run phases install the REAL bundle (`install --acceptance-profile synthetic`) and submit through the installed
# `forge-sched` client to the installed service's gateway, as the operator; the administrator writes the A1 records with
# `forge-node authorize-attempt`. Only the model interaction is replaced (the shipped synthetic acceptance adapter); the
# scheduler, supervisor, controller, container backend, relay, gates, history verifier and store are the installed ones.
#
# Output: `G1-EVIDENCE <scenario> <result> <detail>` lines (result: PASS FAIL BLOCKED OBSERVED NOT-RUN INFO), also appended
# to /var/lib/wf-g1/evidence/evidence.txt (root 0600). Secrets: the synthetic credential is generated here from the kernel
# CSPRNG, goes to the product on stdin only and is never printed (only its sha256 is kept, root 0600); the registry token is
# typed by the operator at a no-echo prompt in the guest, or (CI) read from this phase's stdin, piped to the product and
# dropped. Neither is ever exported, placed in argv or written to a file by this script.
#
# Phases, in order (B = before the operator step, safe to run unattended; O = the operator step; A = after it; G = guest
# only; C = CI only):
#   B stage       forge-node stage (linux/arm64) on Linux (CI: from a clean clone of the checkout, then the source copy;
#                 guest: from the pushed source archive), the digest
#   B prereq      administrator prerequisites (guest: Docker apt key, pinned packages, no rootful daemon; CI: the
#                 forgenode-linux-e2e job's prerequisites, the runner's rootful dockerd left alone), delegate.conf, sysctl
#   B install     forge-node check/plan, the printed provisioning lines, install --acceptance-profile synthetic
#   B k1          K1: the synthetic credential, generated and set on stdin; status, encryption at rest, round trip
#   B catalogue   I1: the controlled-egress catalogue (root 0644) and its policy digests; the node's adapters.json
#   B predoctor   verify and doctor before the images (expected not ready), 5.1 the network driver
#   O images      THE OPERATOR STEP: a read:packages token (guest: no-echo prompt; CI: stdin), three `image pull`s
#   A register    register-runtime with the worker Id; the service ready; doctor (A20, egress, every capability), verify
#   A harness     derive-harness --harness claude-code (official pinned binary, signature + digests, local build, WF-008A
#                 verify); inspect Id = build Id (classic store), no repo digest or tag; verify clean
#   G loopback    5.2/5.3 node half: 10.0.2.2 -> the guest's loopback listeners from a container of the node's daemon
#   G suites      the real-daemon suites on the INSTALLED node's rootless dockerd, as the service identity (X, G, H1/H7)
#   G supplementary   the Docker-free suites with the guest kernel and the node's interpreter (labelled supplementary)
#   A a1          K2/K5 node half: one-shot records written and refused by `authorize-attempt`
#   A run         an authorized synthetic native run through the gateway: closed accepted, gates and history verifier,
#                 the in-worker digest probe `match`, the egress probe through the per-run relay, A1 consumed
#   A restart     the service restarted while an attempt runs: recovery before dispatch, every obligation resolved
#   A cancel      the operator cancels a running attempt: never accepted (the cancel/relay finding is reported)
#   A enforcement the per-run relay killed while an attempt runs: egress_enforcement_lost, never a success
#   A tamper      a running worker cannot reach or modify protected configuration or verification authority
#   A wiring      each missing or wrong piece of wiring refused fail-closed, in doctor and at submit, then restored
#   A k7          K7: leak search for the synthetic value (counts only)
#   A final       A20 reader, doctor, nothing of WellForge or of a suite left on the node's daemon
#   A revoke      K8: credential remove; the service stays up, new attempts are refused credential_unavailable, a
#                 credential-free run is still accepted; the credential restored
#   - summary     the evidence file, and the per-result counts
# Diagnostic phases (D; round 8, operator 2026-12-16 - diagnostic evidence, never a substitute for the acceptance phases):
#   D repro       one fresh authorized synthetic run (new repository, request, digest and A1 records), re-runnable
#   D redeploy    a controlled reinstall of a newly pushed sha over this node (quiescent store, product install, register,
#                 restart, doctor, verify, A20), recorded with the old and new release and digest
#   D wrapup      before teardown: open runs cancelled and waited for, every run's reconciliation reported
# G2/D7 phases (window g2 only; integration.md §3, operator authorization 2026-12-16 "Go with option 1"; the install also
# declares the provider slot ANTHROPIC_API_KEY; the pre phases and images are G1's, repeated on the G2 candidate):
#   O d7key       THE OPERATOR'S SECOND INPUT: the Anthropic key at a no-echo prompt, on stdin to `credential set` (element 1)
#   A d7config    adapters.json with the claude-code adapter only: the pinned model, max turns 4/2, output cap 2048
#   A d7n3        N3 with the slot present: a D7 request with NO A1 record: refused before the vault copy, no provider byte
#   A d7run       P1, THE PAID RUN: A1 records for execute and review (bound to the derived harness Id), one submit,
#                 max_attempts 1, no remediation; elements 1-6 judged; the task result and the fixture criterion apart
#   A d7n5        N5: the key (from the vault, on stdin) searched everywhere, counts only
#   O d7revoke    after the operator revoked the key at the provider: a request with it returns 401, credential remove,
#                 restart, refused without it; the A1 records' state reported
# Every run a phase submits leaves evidence/diag/<phase>-<run>/ (status, diag.json, service and daemon logs, container
# lifecycle, provenance), collected on success, failure, timeout and interruption, searched for secrets (collect_diag).
set -euo pipefail
shopt -s inherit_errexit   # a failed check inside a helper called through \$(...) ends the phase too
umask 022     # as the CI e2e (apt and the installer set their own modes); private files live in 0700 directories

G1=/var/lib/wf-g1
SRC=/opt/wf-g1/src
EVF="$G1/evidence/evidence.txt"
SLOT=WF008C_SYNTHETIC
SLOT_ARG="$SLOT:test:wf008c-g1"
# the window kind (g1-host.sh push writes it; absent in CI): g2 = WF-008C G2/D7 (integration.md §3), the paid integrated run
WMODE="$(cat "$G1/state/window.mode" 2>/dev/null || printf acceptance)"
KSLOT=ANTHROPIC_API_KEY                  # G2 only: the provider key's slot, declared at install with the release's default purpose
# g2r = the UNPAID G2 rehearsal (operator request 2026-12-26): the same D7 phases with a SYNTHETIC key generated by the
# driver and the profile $SPROFILE (no provider host): nothing can reach or be billed by the provider. Never a D7 pass.
case "$WMODE" in g2|g2r) G2W=1 ;; *) G2W=0 ;; esac
SLOT_ARGS=(--slot "$SLOT_ARG"); [ "$G2W" = 0 ] || SLOT_ARGS+=(--slot "$KSLOT:harness:claude-code")
D7_MODEL=claude-haiku-5-5; D7_TURNS_EXECUTE=20; D7_TURNS_REVIEW=10; D7_OUTPUT_CAP=2048   # integration.md §3, turns amended 2026-12-17 (§7.31)
D7_MAX_COST=3.06                         # the per-run stop (§3.2; kept by the operator: under the $3.73 time x rate estimate, §7.27)
PROFILE=claude-code-anthropic
D7_PROFILE="$PROFILE"; D7_HOST=api.anthropic.com   # the paid run's profile; the rehearsal's is set below, after SPROFILE
HELPER="$SRC/scripts/tests/wf008c-g1-node.py"

SPROFILE=wf008c-synthetic               # the synthetic runs' controlled-egress profile (a non-provider host)
[ "$WMODE" != g2r ] || D7_PROFILE="$SPROFILE"
SHOST=example.com              # NOT example.org: WF-008A's egress self-check uses example.org as its fixed denied host
                                # (probe_script.py deny_host, sni_mismatch); allowing it makes every self-check fail
NR="$SRC/scripts/tests/wf008c-node-run.py"
SYN=synthetic-acceptance

# ── guards ──────────────────────────────────────────────────────────────────────────────────────────
[ "$(id -u)" = 0 ] || { echo "refusing: run as root (sudo)" >&2; exit 2; }
CI_MODE=0
if [ "${GITHUB_ACTIONS:-}" = true ] && [ "${RUNNER_ENVIRONMENT:-}" = github-hosted ]; then
  CI_MODE=1          # a GitHub-hosted runner: disposable, provisioned by this job only
elif ! grep -qsx 'wf008c-g1 protected guest' /etc/wf-g1-guest; then
  echo "refusing: this host is neither a WF-008C G1 guest (/etc/wf-g1-guest is written by g1-host.sh push) nor a GitHub-hosted runner" >&2; exit 2
fi
if [ "${1:-}" != stage ] || [ "$CI_MODE" = 0 ]; then
  [ -d "$SRC/specs/20261211-controlled-egress/g1" ] || { echo "refusing: $SRC is not the pushed or staged source" >&2; exit 2; }
fi
install -d -m 0755 -o root -g root "$G1" "$G1/state" "$G1/run"
install -d -m 0700 -o root -g root "$G1/evidence" "$G1/work"
touch "$EVF"; chmod 0600 "$EVF"

# evidence goes to stderr (and the file): phase helpers return values on stdout through command substitution
ev() { local line; line="G1-EVIDENCE $1 $2 $(printf '%s' "${*:3}" | tr '\n' ' ')"; printf '%s\n' "$line" >&2; printf '%s\n' "$line" >> "$EVF"; }
die() { ev "$1" FAIL "${*:2}"; diag_phase || true; echo "G1 PHASE ${PHASE:-?}: FAILED at $1" >&2; exit 1; }
done_p() { [ -e "$G1/state/$1.done" ]; }
mark() { diag_phase || true
  [ ! -e "$G1/state/a20-quiesce.failed" ] || die "$1" "an A20 quiesce failed in this phase: it cannot complete (state/a20-quiesce.failed)"
  date -u +%Y-%m-%dT%H:%M:%SZ > "$G1/state/$1.done"; ev "$1" INFO "phase complete"; }
need() { local p; for p in "$@"; do done_p "$p" || { echo "refusing: phase $p has not completed" >&2; exit 2; }; done; }
skip_if_done() { if done_p "$1"; then ev "$1" INFO "already complete at $(cat "$G1/state/$1.done"), skipped"; exit 0; fi; }
jq_py() { /usr/bin/python3 -I -c 'import json,sys
d=json.load(sys.stdin)
for k in sys.argv[1].split("."):
    d=d[int(k)] if isinstance(d,list) else d[k]
print(d if not isinstance(d,(dict,list)) else json.dumps(d,sort_keys=True))' "$1"; }
wait_for() { local n="$1"; shift; local i; for ((i = 0; i < n; i++)); do "$@" >/dev/null 2>&1 && return 0; sleep 1; done; return 1; }

# the node, once installed (node.env holds ids and paths only)
load_node() {
  # shellcheck disable=SC1091
  . "$G1/state/node.env"
  PY="/opt/wellforge/python/$PYVER/bin/python3.13"
  FNS="/opt/wellforge/releases/$RID/wellforge/forge-node.py"
  SOCK="/run/user/$WF_UID/docker.sock"
  DHOME="$G1/dockerhome"
  REL="/opt/wellforge/releases/$RID"
  CL="$REL/wellforge/forge-sched.py"
}
fn() { "$PY" -I -S -B "$FNS" "$@"; }
# A20 (WF-008B): before every dispatch the node refuses ANY process carrying the service uid or gid outside its own unit
# (`identity_conflict runtime_identity`, confirmed by a second snapshot 3 s later). So no driver process takes the service
# identity while the node can dispatch (integration.md §7.45, third K3 pass): the daemon is inspected as root on its one
# explicitly identified socket, the store is read as root (SQLite mode=ro), fixtures are written as root and handed to the
# service identity by chown. The only exceptions are marked `A20-exempt` and are single, sub-second processes (the 3 s
# recheck cannot see them twice) or run while the service's main process is paused. scripts/tests/wf008c-g1-a20.test.py.
fnsvc() { (cd / && sudo -u wellforge "$PY" -I -S -B "$FNS" "$@"); }  # A20-exempt: image pulls, only through a20_quiesced
# one pull: the credential on this function's stdin, its result in FILE (the redirect inside, so the quiesce's own
# evidence lines never reach FILE). pull_one KIND REF FILE
pull_one() { fnsvc image pull --kind "$1" --registry-auth-stdin "$2" > "$3" 2>&1; }
# the node daemon, as root: only the socket at /run/user/<service uid>/docker.sock, owned by the service uid; an empty,
# root-owned client home and config (no context, no credential helper, no registry auth)
rootdocker_ok() {
  [ "$SOCK" = "/run/user/$WF_UID/docker.sock" ] && [ -S "$SOCK" ] && [ "$(stat -c %u "$SOCK")" = "$WF_UID" ] || return 1
  [ -d "$DHOME" ] || install -d -m 0700 -o root -g root "$DHOME"
  [ "$(stat -c '%u %a' "$DHOME")" = "0 700" ]
}
wfdocker() { rootdocker_ok || { echo "wfdocker: the node socket is not $SOCK owned by uid $WF_UID" >&2; return 125; }
  (cd / && env -i HOME="$DHOME" DOCKER_CONFIG="$DHOME" PATH=/usr/bin:/bin DOCKER_HOST="unix://$SOCK" docker "$@"); }
# the store and the attempt files, read as root (never written: SQLite mode=ro; root's -shm, if any, is chowned by SQLite)
svcread() { (cd / && env -i PATH=/usr/bin:/bin "$PY" -I -S -B "$@"); }
# git as root: rogit reads (never on a fixture it does not own), fxgit writes a fixture DIR and hands it to the service
rogit() { (cd / && env -i PATH=/usr/bin:/bin HOME=/nonexistent GIT_CONFIG_NOSYSTEM=1 git -c 'safe.directory=*' "$@"); }
fxown() { chown -R wellforge:wellforge "$1"; }
fxgit() { local d="$1" rc=0; shift
  (cd / && env -i PATH=/usr/bin:/bin HOME=/nonexistent GIT_CONFIG_NOSYSTEM=1 /bin/sh -c 'umask 022 && exec "$@"' \
    fxgit git -c 'safe.directory=*' "$@") || rc=$?
  fxown "$d"; return "$rc"; }
fxput() { local rc=0; (umask 022; mkdir -p "$(dirname "$1/$2")" && cat > "$1/$2") || rc=$?; fxown "$1"; return "$rc"; }
fxdir() { local rc=0; (umask 022; mkdir -p "$@") || rc=$?; fxown "$1"; return "$rc"; }
# a20_clean: the PRODUCT's own A20 classification (forgenode.runtimeid.verify, read-only, as root) over every process now:
# exit 0 when nothing in scope is foreign (presence of the runtime is not required here: `require=()`). Prints one JSON line (kinds, pids, names; no value can be among them).
a20_clean() { (cd / && env -i PATH=/usr/bin:/bin "$PY" -I -S -B -c 'import json, sys
sys.path.insert(0, sys.argv[1])
from forgenode import runtimeid as RI
from forgenode.services import NODE_UNIT
r = RI.verify(uid=int(sys.argv[2]), gid=int(sys.argv[3]), user="wellforge", node_unit=NODE_UNIT, require=())
print(json.dumps({"ok": bool(r["ok"]), "bad": [RI.summary(x) for x in r["bad"]][:10], "missing": list(r["missing"])}, sort_keys=True))
sys.exit(0 if r["ok"] else 1)' "$REL/wellforge" "$WF_UID" "$WF_GID" < /dev/null); }
# a20_quiesced SCEN CMD...: the ONLY way an A20-exempt command runs while the node service is up. Structural, not timing:
#   1. the product's A20 check is clean before (nothing foreign is in scope);
#   2. the service's main process - where the scheduler runs verify_identity before every dispatch - is PAUSED (SIGSTOP,
#      exact pid and start time; a resumer started first sends SIGCONT after 300 s on every path unless cancelled), and is
#      confirmed stopped: while it is stopped no dispatch and no A20 snapshot can happen;
#   3. CMD runs (in this shell; its stdin is the caller's, every helper here reads /dev/null);
#   4. the product's A20 check is clean again (no process of CMD is left) for up to 10 s, else the phase fails;
#   5. SIGCONT, confirmed running; the resumer, this shell's own child, is cancelled and stopped by its exact pid.
# With the service not running there is no dispatcher: CMD runs and the service must not have started meanwhile.
a20_quiesced() {
  local scen="$1" x pid st wdf res rc=0 i clean=no t0 bound="${A20Q_BOUND:-300}" state; shift
  # a failed quiesce poisons the phase (a die inside a pipeline or $(...) only ends that subshell): no further quiesce,
  # and `mark` refuses to complete the phase while the marker exists
  [ ! -e "$G1/state/a20-quiesce.failed" ] || { ev "$scen" FAIL "A20 quiesce: refused, an earlier quiesce failed"; return 1; }
  [ -z "${A20Q_PID:-}" ] && [ ! -e "$G1/state/a20-paused" ] || { ev "$scen" FAIL "A20 quiesce: refused, nested inside a pause"; return 1; }
  # the unit's state settles first: only `active` (bracketed) or `inactive`/`failed` with nothing pending is quiet
  for ((i = 0; i < 120; i++)); do
    state="$(systemctl show -p ActiveState --value wellforge-node.service)"
    case "$state" in active|inactive|failed) break ;; esac; sleep 1
  done
  case "$state" in
    inactive|failed)
      "$@" || rc=$?
      [ "$(systemctl show -p ActiveState --value wellforge-node.service)" = "$state" ] \
        || a20q_fail "$scen" "the node service left '$state' during the exempt command '$1'"
      ev "$scen" OBSERVED "A20 quiesce: the node service is $state (no dispatcher); exempt command '$1' ran, rc $rc"
      return "$rc" ;;
    active) ;;
    *) a20q_fail "$scen" "the node service did not settle (ActiveState $state) before '$1'" ;;
  esac
  x="$(a20_clean)" || a20q_fail "$scen" "the product's A20 check is not clean before '$1': $x"
  x="$(netpy mainpid --unit wellforge-node.service < /dev/null)" || a20q_fail "$scen" "no service main pid"
  pid="${x%% *}"; st="${x##* }"
  wdf="$G1/work/a20q-$(hex8).cancel"; rm -f "$wdf"
  setsid /usr/bin/python3 -I "$NET" signal --pid "$pid" --start "$st" --sig CONT --after "$bound" --unless-file "$wdf" \
    > /dev/null 2>&1 < /dev/null & res=$!
  A20Q_PID="$pid"; A20Q_ST="$st"; A20Q_RES="$res"; A20Q_WDF="$wdf"
  # the pause is also recorded in a file, so the parent's traps can resume it when this runs in a subshell that is
  # killed; and a subshell caller resumes on its own exit or signal
  printf '%s %s %s %s\n' "$pid" "$st" "$res" "$wdf" > "$G1/state/a20-paused"
  if [ "$BASHPID" != "$$" ]; then trap 'a20q_resume' EXIT; trap 'a20q_resume; exit 143' INT TERM HUP; fi
  netpy signal --pid "$pid" --start "$st" --sig STOP < /dev/null || a20q_fail "$scen" "pause the service"
  # every task of the main process stopped (the scheduler loop runs in its main thread), polled up to 2 s
  for ((i = 0; i < 20; i++)); do a20q_all_stopped "$pid" "$st" && break; sleep 0.1; done
  a20q_all_stopped "$pid" "$st" || a20q_fail "$scen" "the service's tasks are not all stopped"
  t0="$(date +%s)"
  "$@" || rc=$?
  [ $(( $(date +%s) - t0 )) -lt "$bound" ] && a20q_all_stopped "$pid" "$st" \
    || a20q_fail "$scen" "the pause did not hold for the whole of '$1' (bound $bound s)"
  for ((i = 0; i < 10; i++)); do x="$(a20_clean)" && { clean=yes; break; }; sleep 1; done
  a20q_resume
  ! netpy stopped --pid "$pid" --start "$st" < /dev/null || a20q_fail "$scen" "the service did not resume"
  [ "$clean" = yes ] || a20q_fail "$scen" "a foreign process is still in scope after '$1': $x"
  ev "$scen" OBSERVED "A20 quiesce: '$1' ran with the service's main process $pid paused; the product's A20 check clean before and after; resumed"
  return "$rc"
}
# every task of PID (start time ST) in state T/t
a20q_all_stopped() {
  local t s; [ "$(netpy stopped --pid "$1" --start "$2" < /dev/null && echo y)" = y ] || return 1
  for t in /proc/"$1"/task/*/stat; do
    s="$(sed 's/.*) //' "$t" 2>/dev/null | cut -d' ' -f1)"; case "$s" in T|t) ;; *) return 1 ;; esac
  done
}
# resume the paused service (exact pid and start time) and stop this shell's own resumer by its pid; idempotent
a20q_resume() {
  if [ -z "${A20Q_PID:-}" ] && [ -s "$G1/state/a20-paused" ]; then
    read -r A20Q_PID A20Q_ST A20Q_RES A20Q_WDF < "$G1/state/a20-paused" || true
  fi
  [ -n "${A20Q_PID:-}" ] || return 0
  netpy signal --pid "$A20Q_PID" --start "$A20Q_ST" --sig CONT < /dev/null || true
  touch "$A20Q_WDF" 2> /dev/null || true
  # the resumer, only if that pid is still our resumer (a stale record's pid may have been reused)
  if tr '\0' ' ' < "/proc/$A20Q_RES/cmdline" 2> /dev/null | grep -q "wf008c-g1-net.py signal --pid $A20Q_PID "; then
    kill "$A20Q_RES" 2> /dev/null || true; wait "$A20Q_RES" 2> /dev/null || true
  fi
  rm -f "$G1/state/a20-paused"
  A20Q_PID=""; A20Q_ST=""; A20Q_RES=""; A20Q_WDF=""
}
# a failed quiesce: resume first, record the marker, then fail
a20q_fail() { a20q_resume; touch "$G1/state/a20-quiesce.failed"; die "$1" "A20 quiesce: $2"; }
status_json() { cat /run/wellforge/status.json 2>/dev/null; }
status_phase() { status_json | jq_py phase 2>/dev/null; }
phase_is() { [ "$(status_phase)" = "$1" ]; }
# doctor, as root, forks a child dropped to the service uid for its image-store probe (imagestore.probe, call_as_service):
# so it runs only through a20_quiesced (its stdout goes to a file; a failed quiesce leaves no rows and fails the caller)
doctor_raw() { fn doctor --json > "$1" < /dev/null || true; }
doctor_rows() { local raw rc=0; raw="$G1/work/doctor-raw-$(hex8).json"
  ( A20Q_BOUND=180 a20_quiesced doctor doctor_raw "$raw" ) || rc=$?
  if [ "$rc" != 0 ] || [ ! -s "$raw" ]; then rm -f "$raw"; echo "doctor: not run (A20 quiesce rc $rc)"; return 1; fi
  doctor_parse < "$raw"; rc=$?; rm -f "$raw"; return "$rc"; }
doctor_parse() { /usr/bin/python3 -I -c 'import json,sys
d=json.load(sys.stdin); print("ok=%s" % d["ok"])
for c in d["checks"]: print("%s|%s|%s|%s|%s" % (c["name"], c["outcome"], c.get("code") or "-", " ".join(str(c.get("detail","")).split())[:200], " ".join(str(c.get("action") or "").split())[:200]))'; }
guest_only() { [ "$CI_MODE" = 0 ] || { ev "$1" NOT-RUN "G1 guest only (CI runs the installed-node phases, not the suites)"; mark "$1"; exit 0; }; }

# ── the run phases' tools ───────────────────────────────────────────────────────────────────────────
# the operator's client, the installed one, over the gateway socket
client() { (cd / && sudo -u "$OP" env -i PATH=/usr/bin:/bin "$PY" -I -S -B "$CL" "$@" --socket /run/wellforge/sched.sock); }
# a target repository owned by the service identity (the gateway reads it as that identity): a docs-only native feature
# mkrepo NAME [FOOTPRINT]: the fixture repository; FOOTPRINT (one glob, default docs/**) is the spec's declared footprint and
# must equal the request's scope.paths (mkreq): the scheduler's task footprint (forgesched.dispatch.footprint_of), and so
# what may run beside what (round 14: K3 needs disjoint footprints, policy.ready_set serializes overlapping ones node-wide)
mkrepo() {
  local d="$G1/req/repo-$1"
  rm -rf "$d"; install -d -m 0755 "$G1/req"; install -d -m 0755 -o wellforge -g wellforge "$d"
  # umask 022 in every process that writes the repository (sudo imposes none on the CI runner, CI run 49272372774)
  wgit() { fxgit "$d" -C "$d" -c user.name=wf-g1 -c user.email=wf-g1@example.invalid -c commit.gpgsign=false "$@"; }
  wgit init -q -b main
  fxdir "$d" "$d/docs" "$d/specs/0001-accept"
  printf '' | fxput "$d" docs/.keep
  wgit add -A; wgit commit -q -m "chore: baseline"
  printf -- '---\nid: 1\nrisk: low\nrigor: production\nprofile: native\nfootprint:\n  - %s\n---\n\n# Accept\n\n## Goal\n\nDocument the installed node.\n\n- AC-1: docs/accept.md exists\n' \
    "${2:-docs/**}" | fxput "$d" specs/0001-accept/spec.md
  wgit add -A; wgit commit -q -m "docs: spec 0001-accept"
  wgit rev-parse HEAD
}
# mkreq NAME REPO BASE ENVELOPE-JSON [FOOTPRINT]: the run request (0644, read by the operator's client)
mkreq() {
  printf '{"schema":"wellforge-run-request/1","request_id":"g1-%s-%s","repo":"%s","base":"%s","feature":"specs/0001-accept","objective":"Write docs/accept.md.","acceptance":["AC-1"],"profile":"native","rigor":"production","declared_risk":"low","harness":{"adapter":"%s"},"scope":{"paths":["%s"]},"envelope":%s,"preauthorized":["spec-approval"]}\n' \
    "$1" "$(head -c 4 /dev/urandom | od -An -tx1 | tr -d ' \n')" "$2" "$3" "$SYN" "${5:-docs/**}" "$4" > "$G1/req/$1.json"
  chmod 0644 "$G1/req/$1.json"; printf '%s' "$G1/req/$1.json"
}
EGRESS_ENV="{\"backend\":\"container\",\"network_policy\":\"controlled-egress\",\"egress_profile\":\"$SPROFILE\"}"
NONE_ENV='{"backend":"container","network_policy":"none"}'
# round 14: K3/K3dual fixture footprints, pairwise disjoint (forgesched.policy.globs_overlap: literal prefixes differ at a
# shared segment) so the scheduler may run the ungranted runs beside the granted worker; each is the run's own deliverable
# path or an empty tree it never writes (the ungranted K3 runs are refused before any harness worker). The claude-code run
# of k3dual uses d7_request's docs/hello.txt. wf008c-g1-concurrency.test.py checks these against the product's ready_set.
# shellcheck disable=SC2034  # used by g1-phases-a.sh
K3_FP_GRANTED='docs/accept.md'
# shellcheck disable=SC2034  # used by g1-phases-a.sh
K3_FP_NONE='docs/k3-none/**'
# shellcheck disable=SC2034  # used by g1-phases-a.sh
K3_FP_REFUSED='docs/k3-refused/**'
# shellcheck disable=SC2034  # used by g1-phases-a.sh
K3D_FP_UNGRANTED='docs/accept.md'
# the request digest the installed gateway stores (wf008c-node-run.py, importing only the installed release)
rdigest() { "$PY" -I -S -B "$NR" digest --release "$REL" "$1"; }
# authorize SCEN DIGEST PROCEDURE SEQ: the administrator's one-shot A1 record for one attempt
authorize() {
  fn authorize-attempt --request-digest "$2" --procedure "$3" --attempt-seq "$4" --profile "$SPROFILE" --worker-image "$WID" \
    --enforcement-image "$EID" --grant "$SLOT=$SLOT" --ttl-s 7200 > "$G1/work/a1-$1-$3-$4.json" \
    || die "$1" "authorize-attempt $3 #$4: $(head -c 400 "$G1/work/a1-$1-$3-$4.json")"
}
# submit SCEN FILE: the run id of an accepted submit, else the phase fails with the reply
submit() {
  client submit "$2" > "$G1/work/submit-$1.json" 2>&1 || true
  local rid; rid="$(jq_py run_id < "$G1/work/submit-$1.json" 2>/dev/null || true)"
  [ -n "$rid" ] || die "$1" "submit refused: $(head -c 600 "$G1/work/submit-$1.json" | tr '\n' ' ')"
  record_run "$rid"
  ev "$1" PASS "submit through the installed gateway as the operator: run $rid accepted (request_sha256 $(jq_py request_sha256 < "$G1/work/submit-$1.json" 2>/dev/null | cut -c1-12))"
  printf '%s' "$rid"
}
# submit_refused SCEN FILE CODE: the submit is refused with CODE (the reply shown)
submit_refused() {
  client submit "$2" > "$G1/work/submit-$1.json" 2>&1 || true
  local code; code="$(/usr/bin/python3 -I -c 'import json,sys
try:
    d=json.load(open(sys.argv[1])); e=d.get("error")
    print("accepted" if d.get("ok") else (e.get("code") if isinstance(e, dict) else e) or "-")
except Exception: print("unreadable")' "$G1/work/submit-$1.json")"
  local detail; detail="$(head -c 500 "$G1/work/submit-$1.json" | tr '\n' ' ')"
  if [ -n "$3" ] && [ "$code" = "$3" ]; then ev "$1" PASS "submit refused $code: $detail"
  elif [ -z "$3" ] && [ "$code" != accepted ] && [ "$code" != unreadable ]; then ev "$1" PASS "submit refused $code: $detail"
  else die "$1" "submit expected to be refused ${3:-(any code)}, got $code: $detail"; fi
}
facts() { (svcread "$NR" facts --release "$REL" --state /var/lib/wellforge/state "$1") > "$2"; }
run_state() { facts "$1" "$G1/work/facts-poll.json" 2>/dev/null && jq_py run.state < "$G1/work/facts-poll.json" 2>/dev/null; }
# wait_closed SCEN RUN SECONDS
wait_closed() {
  local i; for ((i = 0; i < $3; i += 5)); do [ "$(run_state "$2" || true)" = closed ] && return 0; sleep 5; done
  client status "$2" > "$G1/work/status-$1.json" 2>&1 || true
  die "$1" "run $2 not closed after $3 s: $(head -c 800 "$G1/work/status-$1.json" | tr '\n' ' ')"
}
# judge SCEN MODE FACTS ARGS...: wf008c-node-run.py judge, each verdict an evidence line; non-zero on a FAIL
judge() {
  local scen="$1" out; shift
  out="$(/usr/bin/python3 -I "$NR" judge "$@" 2>&1 || true)"
  while IFS='|' read -r res text; do [ -n "$res" ] && ev "$scen" "$res" "$text"; done <<< "$out"
  ! printf '%s\n' "$out" | grep -qv -E '^(PASS|OBSERVED)\|'
}
# the running worker of a controlled-egress attempt (an execute or review turn, not a gate or verifier attempt, which run
# with network none): a per-run relay (wf.kind=egr) and the worker (wf.kind=wrk) of the same attempt (wf.attempt), waited for
# wait_worker SECONDS [RUN]: with RUN, only that run's relay counts (round 13: a leftover held plane of an earlier pass was
# taken for the new run's worker, §7.45); without it, exactly one live relay is required (two are ambiguous: refused)
wait_worker() {
  local i e att w n flt=(--filter label=wf.kind=egr); [ -z "${2:-}" ] || flt+=(--filter "label=wf.run=$2")
  for ((i = 0; i < $1; i += 3)); do
    e="$(wfdocker ps -q "${flt[@]}" < /dev/null)"
    n="$(printf '%s\n' "$e" | grep -c . || true)"
    [ "$n" -le 1 ] || { echo "wait_worker: $n live relays${2:+ for run $2}: ambiguous" >&2; return 1; }
    if [ -n "$e" ]; then
      att="$(wfdocker inspect --format '{{index .Config.Labels "wf.attempt"}}' "$e" < /dev/null 2>/dev/null || true)"
      [ -n "$att" ] || { sleep 3; continue; }       # a self-test relay removed between ps and inspect
      w="$(wfdocker ps -q --filter label=wf.kind=wrk --filter "label=wf.attempt=$att" < /dev/null | head -1)"
      [ -n "$w" ] && { sleep 10; printf '%s' "$w"; return 0; }   # past its probes, inside the held turn
    fi
    sleep 3; done
  return 1
}
# the driver reads the store as root (svcread, SQLite mode=ro): nothing in the state tree may become root-owned
no_root_in_state() { local hit; hit="$(find /var/lib/wellforge/state -xdev -user root -print -quit 2>/dev/null)"
  [ -z "$hit" ] || die "$1" "a root-owned file in the service's state tree: $hit"; }
restart_ready() {
  no_root_in_state "$1"
  systemctl restart wellforge-node.service
  # ready is written before the wiring report and before the gateway binds (service.py, serve.py): wait for all three
  wait_for 240 svc_serving || die "$1" "the service did not reach ready (capabilities reported, gateway bound) after the restart: $(status_json | head -c 600)"
}
svc_serving() { phase_is ready && [ "$(cap adapters)" != absent ] && [ -S /run/wellforge/sched.sock ]; }
cap() { status_json | /usr/bin/python3 -I -c 'import json,sys; print((json.load(sys.stdin).get("capabilities") or {}).get(sys.argv[1], "absent"))' "$1"; }
# adapters_json [hold_s] [probes: yes|no] [egress-expect] [deliverable-path] [deliverable-content-json]: the node's adapters.json
# for the synthetic acceptance adapter (the deliverable defaults to G1's docs/accept.md; d7rehearse uses D7's docs/hello.txt)
adapters_json() {
  local hold="${1:-0}" probes="${2:-yes}" expect="${3:-allowed}" dpath="${4:-docs/accept.md}" dcont="${5:-\"# Accepted\\n\"}" exp
  exp="$(cat "$G1/evidence/k-expected.sha256")"
  if [ "$probes" = yes ]; then
    printf '{"schema":"wellforge-node-adapters/1","adapters":{"%s":{"kind":"%s","deliverable":{"path":"%s","content":%s},"digest_probe":{"name":"%s","expected_sha256":"%s"},"egress_probe":{"host":"%s","port":443,"via":"proxy","expect":"%s"},"timeout_s":900,"hold_s":%s}}}\n' \
      "$SYN" "$SYN" "$dpath" "$dcont" "$SLOT" "$exp" "$SHOST" "$expect" "$hold"
  else
    printf '{"schema":"wellforge-node-adapters/1","adapters":{"%s":{"kind":"%s","deliverable":{"path":"%s","content":%s},"timeout_s":900,"hold_s":%s}}}\n' "$SYN" "$SYN" "$dpath" "$dcont" "$hold"
  fi
}
set_adapters() { adapters_json "$@" | fn adapters set > "$G1/work/adapters-set.json" || die adapters "adapters set: $(head -c 400 "$G1/work/adapters-set.json")"; }
# a fresh synthetic run, authorized for execute and review attempts 1..N: prints "RUN DIGEST" (FOOTPRINT as mkrepo)
authorized_run() {
  local scen="$1" n="${2:-1}" fp="${3:-docs/**}" base f d s r
  base="$(mkrepo "$scen" "$fp")"; f="$(mkreq "$scen" "$G1/req/repo-$scen" "$base" "$EGRESS_ENV" "$fp")"; d="$(rdigest "$f")"
  [[ "$d" =~ ^[0-9a-f]{64}$ ]] || die "$scen" "request digest: $d"
  for ((s = 1; s <= n; s++)); do authorize "$scen" "$d" native-execute "$s"; authorize "$scen" "$d" native-review "$s"; done
  r="$(submit "$scen" "$f")"
  printf '%s %s' "$r" "$d"
}
# G2/D7: the fixture repository (integration.md §3, fixture amended 2026-12-17, §7.29): a baseline, a spec-only commit (the
# base), objective "add docs/hello.txt containing hi" (a documentation path: a root-level file no stack owns blocks the
# production native gate's prepare, found by the first G2 N3); and its request (adapter claude-code, controlled egress claude-code-anthropic, max_attempts 1, no
# remediation, a 300 s attempt deadline: the time half of the spend bound, integration.md §7.27). Prints "REQUEST-FILE BASE".
d7_request() {
  local d="$G1/req/repo-d7-$1" base
  rm -rf "$d"; install -d -m 0755 "$G1/req"; install -d -m 0755 -o wellforge -g wellforge "$d"
  dgit() { fxgit "$d" -C "$d" -c user.name=wf-g2 -c user.email=wf-g2@example.invalid -c commit.gpgsign=false "$@"; }
  dgit init -q -b main
  printf '# D7 fixture\n' | fxput "$d" README.md
  dgit add -A; dgit commit -q -m "chore: baseline"
  fxdir "$d" "$d/specs/0001-hello"
  printf -- '---\nid: 1\nrisk: low\nrigor: production\nprofile: native\nfootprint:\n  - docs/hello.txt\n---\n\n# Hello\n\n## Goal\n\nAdd a greeting file under docs/.\n\n- AC-1: the implementation adds docs/hello.txt, whose content is exactly the line `hi` (the two bytes h, i and one newline), and changes no other file; the runner preparation commit (the spec base line the runner writes) is not part of the implementation\n' \
    | fxput "$d" specs/0001-hello/spec.md
  dgit add -A; dgit commit -q -m "docs: spec 0001-hello"
  base="$(dgit rev-parse HEAD)"
  printf '{"schema":"wellforge-run-request/1","request_id":"g2-%s-%s","repo":"%s","base":"%s","feature":"specs/0001-hello","objective":"Add docs/hello.txt containing hi.","acceptance":["AC-1"],"profile":"native","rigor":"production","declared_risk":"low","harness":{"adapter":"claude-code"},"scope":{"paths":["docs/hello.txt"]},"envelope":{"backend":"container","network_policy":"controlled-egress","egress_profile":"%s"},"budgets":{"max_attempts":1,"max_remediation":0,"attempt_timeout_s":300,"run_wall_s":1800},"preauthorized":["spec-approval"]}\n' \
    "$1" "$(head -c 4 /dev/urandom | od -An -tx1 | tr -d ' \n')" "$d" "$base" "$D7_PROFILE" > "$G1/req/d7-$1.json"
  chmod 0644 "$G1/req/d7-$1.json"; printf '%s %s' "$G1/req/d7-$1.json" "$base"
}
# what of an attempt is left on the node daemon (the final phase's set)
# what of an attempt or a suite is left: every wf-* container but the registered runtime's own daemon-epoch canary
# (forgeworker.runtime: `wf-canary-<runtime>-<seq>`, label wf.role=canary, created by register-runtime and running for the
# runtime's lifetime by design; checked on its own by canary_ok). Found by the diagnostic window: no earlier window reached
# a left-over check after register-runtime.
# docker ps renders .Labels as one string: .Label reads one label. A listing that fails is fatal, never an empty (vacuous) answer.
# §7.62: the canaries are judged by ownership provenance. Old canaries are kept by design (one exited container per daemon
# restart, §7.59): exactly one runs and is the record's current canary; every other one exited and was journaled by this
# runtime as a canary it created. canary_judge prints the helper's JSON (current, historical, unproven, problems).
canary_judge() { local rtd ids f
  rtd="$(find /var/lib/wellforge/state/runtimes -mindepth 1 -maxdepth 1 -type d 2>/dev/null)"
  [ "$(printf '%s\n' "$rtd" | grep -c .)" = 1 ] || { echo '{"problems": ["not exactly one runtime registration"]}'; return 1; }
  ids="$( { wfdocker ps -aq --no-trunc --filter label=wf.role=canary; wfdocker ps -aq --no-trunc --filter name=^wf-canary-; } < /dev/null | sort -u)"
  f="$(mktemp)"
  if [ -n "$ids" ]; then wfdocker inspect $ids < /dev/null > "$f" 2>/dev/null || { rm -f "$f"; echo '{"problems": ["inspect failed"]}'; return 1; }; fi
  /usr/bin/python3 -I "$HELPER" canaries --record "$rtd/runtime.json" --journal "$rtd/rt.journal" --inspect "$f"; local rc=$?
  rm -f "$f"; return "$rc"; }
# what of an attempt or a suite is left: every wf-* container except the canaries whose provenance canary_judge proves
# K7's search (also repeated after the reboot step's run, §7.64.3): $1 is the evidence label
k7_search() {
  CF="/etc/wellforge/credentials/$SLOT.cred"
  [ "$(systemd-creds decrypt --name="wellforge_$SLOT.cred" "$CF" - 2>/dev/null | sha256sum | cut -c1-64)" = "$(cat "$G1/evidence/k-expected.sha256")" ] || die "$1" "the stored value is not the expected one"
  systemd-creds decrypt --name="wellforge_$SLOT.cred" "$CF" - 2>/dev/null | /usr/bin/python3 -I "$HELPER" leaks --label synthetic --journal --proc \
    /var/lib/wellforge /etc/wellforge /run/wellforge "/run/user/$WF_UID" /var/log /tmp /var/tmp /root /home /opt/wellforge "$G1" /opt/wf-g1 \
    | tee -a "$EVF" || die "$1" "the synthetic value (or an aligned encoding) was found"
}
left_wf() { local out keep; out=$(wfdocker ps -a --no-trunc --format '{{.ID}} {{.Names}}' < /dev/null) || die "left_wf: the node daemon's container listing failed"
  keep="$(canary_judge 2>/dev/null | /usr/bin/python3 -I -c 'import json,sys
d = json.load(sys.stdin); print(" ".join([d.get("current") or ""] + d.get("historical", [])))' 2>/dev/null || true)"
  printf '%s\n' "$out" | awk -v keep=" $keep " '$2 ~ /^wf-/ && index(keep, " " $1 " ") == 0 {print $2}' | tr '\n' ' '; }   # every kind: egr fwd sbx wrk egv hand chk self pre svc
canary_ok() { canary_judge > /dev/null; }
protected_hashes() {
  find /etc/wellforge "$REL" /opt/wellforge/python -xdev -type f -print0 2>/dev/null | sort -z | xargs -0 sha256sum | sha256sum | cut -c1-64
}

PHASE="${1:-}"

do_stage() {   # the stage phase's body; the redeploy phase stages the newly pushed sha the same way
  OP="${SUDO_USER:-}"; [ -n "$OP" ] && [ "$OP" != root ] || die stage "run through sudo from an unprivileged user (SUDO_USER)"
  install -d -m 0755 -o root -g root /usr/lib/wf-stage
  T="$(mktemp -d /usr/lib/wf-stage/g1.XXXXXX)"; chown "$OP" "$T"; chmod 0755 "$T"
  # umask 022 inside the operator's process: sudo does not impose one on the CI runner, and the clone it made in CI run
  # 49272372774 was group/other-writable, which the first stage refuses (as it must)
  asop() { (cd / && sudo -u "$OP" env -i PATH=/usr/bin:/bin HOME="$T" /bin/sh -c 'umask 022 && exec "$@"' asop "$@"); }
  if [ "$CI_MODE" = 1 ]; then
    WS="${GITHUB_WORKSPACE:-}"; [ -d "$WS/.git" ] || die stage "GITHUB_WORKSPACE is not the checkout (preserve it through sudo)"
    SHA="$(asop git -C "$WS" rev-parse HEAD)"
    asop git clone --quiet --no-checkout "$WS" "$T/src"
    asop git -C "$T/src" -c advice.detachedHead=false checkout --quiet --detach "$SHA"
  else
    [ -s "$G1/state/sha" ] || die stage "no pushed sha (g1-host.sh push)"
    SHA="$(cat "$G1/state/sha")"
    command -v git >/dev/null || die stage "git is not installed in the guest"
    # stage ships tracked files only: clone the pushed git bundle (sha256-checked by the host push) and check out the sha
    install -m 0644 -o "$OP" /var/lib/wf-g1-in/src.gitbundle "$T/src.gitbundle"
    asop git clone --quiet --no-checkout "$T/src.gitbundle" "$T/src"
    asop git -C "$T/src" -c advice.detachedHead=false checkout --quiet --detach "$SHA"
    [ "$(asop git -C "$T/src" rev-parse HEAD)" = "$SHA" ] || die stage "the pushed git bundle does not check out $SHA"
  fi
  if ! asop /usr/bin/python3 -I -S -B "$T/src/wellforge-plugin/scripts/forge-node.py" check > "$G1/work/check.json"; then
    # name the refused path, and show the mode and ACL of every ancestor of it (a refusal must be diagnosable from one run)
    cat "$G1/work/check.json" >&2
    RP="$(/usr/bin/python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["error"]["detail"]["path"])' "$G1/work/check.json" 2>/dev/null || true)"
    for p in ${RP:+"$RP"} "$T/src/wellforge-plugin/scripts/forge-node.py" "$(readlink -f /usr/bin/python3)"; do
      namei -m "$p" >&2 || true; getfacl -p "$(dirname "$p")" >&2 2>/dev/null || true
    done
    die stage "the first stage refuses /usr/bin/python3 or the staged script: $(head -c 400 "$G1/work/check.json" | tr '\n' ' ')"
  fi
  asop /usr/bin/python3 -I -S -B "$T/src/wellforge-plugin/scripts/forge-node.py" stage --out "$T/bundle" --platform linux --arch arm64 \
    --cache "$T/cache" > "$G1/work/stage.json" || { head -c 1500 "$G1/work/stage.json" >&2; die stage "forge-node stage"; }
  if [ "$CI_MODE" = 1 ]; then
    rm -rf "$SRC"; install -d -m 0755 -o root -g root /opt/wf-g1 "$SRC"
    asop git -C "$T/src" -c tar.umask=0022 archive --format=tar HEAD | tar -C "$SRC" --no-same-owner -xf -
    chown -R root:root "$SRC"; chmod -R go-w "$SRC"
    printf 'forgenode-installed-acceptance CI run %s' "${GITHUB_RUN_ID:-local}" > "$G1/state/authorized-by"
  fi
  rm -rf "$G1/bundle"; cp -R "$T/bundle" "$G1/bundle"; chown -R root:root "$G1/bundle"; chmod -R go-w "$G1/bundle"
  sha256sum "$G1/bundle/SHA256SUMS" | cut -c1-64 | tr -d '\n' > "$G1/state/bundle.digest"
  chmod 0644 "$G1/state/bundle.digest" "$G1/state/authorized-by"
  rm -rf "$T"
  ev stage PASS "bundle digest $(cat "$G1/state/bundle.digest") (linux/arm64, staged on $([ "$CI_MODE" = 1 ] && echo the CI runner || echo the guest) at $SHA with $(/usr/bin/python3 --version 2>&1)); source copy at $SRC"
}
do_install() {   # MODE: install (a fresh node) | redeploy (the product's reinstall of a new bundle over this node)
  OP="${SUDO_USER:-}"; [ -n "$OP" ] && [ "$OP" != root ] || die "$1" "run through sudo from the guest's administrator login (SUDO_USER names the operator)"
  B="$G1/bundle"; D="$(cat "$G1/state/bundle.digest")"; AUTH="$(cat "$G1/state/authorized-by")"
  [[ "$D" =~ ^[0-9a-f]{64}$ ]] || die "$1" "no bundle digest recorded by the stage phase"
  [ "$(sha256sum "$B/SHA256SUMS" | cut -c1-64)" = "$D" ] || die "$1" "bundle digest is not the one the stage phase recorded"
  FNSRC="$SRC/wellforge-plugin/scripts/forge-node.py"
  OPHOME="$G1/ophome"; install -d -m 0700 -o "$OP" "$OPHOME"
  cleanop() { (cd / && sudo -u "$OP" env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin HOME="$OPHOME" "$@"); }
  cleanop /usr/bin/python3 -I -S -B "$FNSRC" check > "$G1/work/check.json" || die "$1" "first stage: $(head -c 400 "$G1/work/check.json")"
  cleanop /usr/bin/python3 -I -S -B "$FNSRC" plan --bundle "$B" --digest "$D" --operator "$OP" --authorized-by "$AUTH" "${SLOT_ARGS[@]}" \
    > "$G1/work/plan.json" || die "$1" "plan: $(head -c 600 "$G1/work/plan.json")"
  /usr/bin/python3 -I - "$G1/work/plan.json" "$G1/work/commands.txt" <<'EOF'
import json, sys
d = json.load(open(sys.argv[1]))
open(sys.argv[2], "w").write("".join(c + "\n" for c in d["commands"]))
EOF
  RID="$(jq_py configuration.release_id < "$G1/work/plan.json")"
  PYVER="$(jq_py python_version < "$B/release.json")"
  mapfile -t LINES < "$G1/work/commands.txt"
  N=${#LINES[@]}
  for ((i = 0; i < N - 1; i++)); do
    bash -c "${LINES[$i]}" || die "$1" "provisioning line $((i + 1)) of $((N - 1)): ${LINES[$i]}"
  done
  ev "$1" PASS "B1 checks on the copied bundle: $((N - 1)) printed lines passed (digest $D)"
  INSTALL_LINE="${LINES[$((N - 1))]} ${SLOT_ARGS[*]} --acceptance-profile synthetic"
  if ! bash -c "/usr/bin/systemd-run --scope --quiet --unit=wf-g1-provisioning-$1-$(date +%s) ${INSTALL_LINE#/usr/bin/sudo }" > "$G1/work/install.out" 2> "$G1/work/install.err"; then
    # §7.60: over a failed-closed node the install must NOT arm the guard (the marker survives a reinstall). Only then:
    # the NEW release's own `recover` (it verifies in full before clearing the marker), and the same install once more.
    if [ "${REDEPLOY_FAILCLOSED:-}" = yes ] && [ -f /var/lib/wellforge-egress-guard/failed-closed.json ] \
       && ! systemctl is-active --quiet wellforge-egress-guard.service; then
      ev "$1" PASS "failed-closed node: forge-node install refused to arm the guard over the marker (the guard unit did not start: $(journalctl -u wellforge-egress-guard.service -n 5 --no-pager -o cat | grep -o 'failed_closed[^"]*' | head -1 | cut -c1-120))"
      # The install's `enable --now` of the check timer starts it even though the guard refused (the check itself stays
      # failed: Requisite= the guard). recover refuses while the timer is live (seen live, §7.60), so the operator stops it
      # first, exactly as the documented procedure says. Recorded, never hidden.
      if systemctl is-active --quiet wellforge-egress-guard-check.timer; then
        ev "$1" OBSERVED "failed-closed node: the install left the check timer active over the marker (the check unit is $(systemctl is-active wellforge-egress-guard-check.service)); stopping the timer before recover, as NODE-DEPLOYMENT.md says"
        systemctl stop wellforge-egress-guard-check.timer || die "$1" "could not stop the check timer"
      fi
      "$PY" -I -S -B "/opt/wellforge/releases/$RID/wellforge/forge-node.py" egress-guard recover > "$G1/work/recover-redeploy.json" 2> "$G1/work/recover-redeploy.err" \
        || die "$1" "recover with the new release refused: $(tail -c 600 "$G1/work/recover-redeploy.err" | tr '\n' ' ')"
      [ ! -e /var/lib/wellforge-egress-guard/failed-closed.json ] || die "$1" "recover succeeded but the marker is still there"
      ev "$1" PASS "failed-closed node: the new release's recover verified enforcement and cleared the marker ($(grep -o 'enforcement verified[^"]*' "$G1/work/recover-redeploy.err" | head -1 | cut -c1-120))"
      bash -c "/usr/bin/systemd-run --scope --quiet --unit=wf-g1-provisioning-$1-again-$(date +%s) ${INSTALL_LINE#/usr/bin/sudo }" > "$G1/work/install.out" 2> "$G1/work/install.err" \
        || { tail -20 "$G1/work/install.err"; die "$1" "forge-node install after recover exited non-zero"; }
    else
      tail -20 "$G1/work/install.err"; die "$1" "forge-node install exited non-zero"
    fi
  fi
  WF_UID="$(id -u wellforge)"; WF_GID="$(id -g wellforge)"; OP_UID="$(id -u "$OP")"
  if [ "$1" = install ]; then
    printf 'RID=%s\nPYVER=%s\nWF_UID=%s\nWF_GID=%s\nOP=%s\nOP_UID=%s\nDIGEST=%s\n' "$RID" "$PYVER" "$WF_UID" "$WF_GID" "$OP" "$OP_UID" "$D" > "$G1/state/node.env"
  else    # redeploy: the release, interpreter and digest move; everything else (ids, images, runs) stays
    sed -i -e "s/^RID=.*/RID=$RID/" -e "s/^PYVER=.*/PYVER=$PYVER/" -e "s/^DIGEST=.*/DIGEST=$D/" "$G1/state/node.env"
  fi
  chmod 0644 "$G1/state/node.env"
  load_node
  ev "$1" PASS "forge-node install exit 0; release $RID; service uid $WF_UID gid $WF_GID; subuid $(grep '^wellforge:' /etc/subuid | cut -d: -f2-); operator uid $OP_UID"
  wait_for 180 wfdocker version || die "$1" "the node's rootless daemon did not answer in 180 s"
  SECOPT="$(wfdocker info --format '{{.SecurityOptions}}')"
  case "$SECOPT" in *rootless*) ;; *) die "$1" "the node's daemon is not rootless: $SECOPT" ;; esac
  ev "$1" PASS "node daemon: $(wfdocker version --format 'server {{.Server.Version}}') rootless; $(wfdocker info --format 'driver={{.Driver}} cgroup={{.CgroupDriver}}/{{.CgroupVersion}}'); socket $(stat -c '%a %u:%g' "$SOCK")"
  # WF-008C amendment (image store): the EFFECTIVE store from the daemon's own /info: Driver overlay2, no containerd snapshotter
  STORE="$(wfdocker info --format '{{json .}}' | python3 -I -S -c 'import json, sys
i = json.load(sys.stdin); d = i.get("Driver"); s = i.get("DriverStatus")
rows = s if isinstance(s, list) and all(isinstance(r, list) and len(r) == 2 and all(isinstance(x, str) for x in r) for r in s) else None
snap = [r for r in (rows or []) if r[0].strip().lower() == "driver-type" or "io.containerd.snapshotter" in r[0] + r[1]]
ok = d == "overlay2" and rows is not None and not snap
print("%s Driver=%s DriverStatus=%s" % ("CLASSIC" if ok else "NOT-CLASSIC", d, json.dumps(s)))
sys.exit(0 if ok else 1)')" \
    || die "$1" "the node's dockerd does not run the classic image store: $STORE"
  ev "$1" PASS "node daemon image store (effective, /info): $STORE; config $(stat -c '%a %U:%G' /etc/wellforge/docker-daemon.json) sha256 $(sha256sum /etc/wellforge/docker-daemon.json | cut -c1-64)"
  pgrep -u "$WF_UID" -a -x dockerd | grep -q -- '--config-file=/etc/wellforge/docker-daemon.json' \
    || die "$1" "the running dockerd does not read the root-owned configuration (--config-file): $(pgrep -u "$WF_UID" -a -x dockerd | head -1)"
  [ "$(jq_py execution_profile < /etc/wellforge/deployment.json)" = "$SYN" ] || die "$1" "deployment.json is not a synthetic acceptance node"
  ev "$1" PASS "deployment.json execution_profile $SYN (install --acceptance-profile synthetic): NOT a production node"
  ev "$1" OBSERVED "wellforge-node.service: $(systemctl is-enabled wellforge-node.service 2>&1 | head -1)/$(systemctl is-active wellforge-node.service 2>&1 | head -1) (not loaded until register-runtime)"
}

# ── diagnostics (round 8, operator 2026-12-16): every run a phase submits, on success AND failure ───────────────────────
# Each accepted submit is listed in state/runs-<phase>.list. diag_phase runs from `mark` (success), `die` (a failed check,
# a timeout), the EXIT trap (any other non-zero exit) and the INT/TERM trap (cancellation), before anything is torn down,
# and writes evidence/diag/<phase>-<run>/ (root 0700): status.json (the gateway's whole reply, never cut), diag.json
# (wf008c-node-run.py diag: run, tasks, attempts, deliveries, journal, A1, exposures by name, obligations, attempt
# directories; bounded and redacted), the node service's and the rootless dockerd's journal since the run was created,
# the container lifecycle (daemon events: create/start/die with exit codes; State and labels of what is left, never Env),
# provenance (sha, bundle digest, release, image Ids, gate runtime, redeploys, status capabilities, doctor). The synthetic
# value (aligned encodings) and token shapes are searched in it; a hit empties the file and is a FAIL.
record_run() { printf '%s\n' "$1" >> "$G1/state/runs-${PHASE:-none}.list"; }
DIAG_BUSY=0
# secret safety of a diagnostics directory: the synthetic value (every aligned encoding) and token shapes; a hit empties the file
scan_diag_dir() { local d="$1" what="$2" out lrc=0 hits f
  chmod -R go-rwx "$d"
  out="$(systemd-creds decrypt --name="wellforge_$SLOT.cred" "/etc/wellforge/credentials/$SLOT.cred" - 2>/dev/null \
    | /usr/bin/python3 -I "$HELPER" leaks --label diag "$d" 2>&1)" || lrc=$?
  hits="$(grep -rlE 'gh[opusr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|sk-ant-[A-Za-z0-9_-]{8,}' "$d" 2>/dev/null || true)"
  if [ "$lrc" = 1 ] || [ -n "$hits" ]; then
    for f in $hits $(printf '%s\n' "$out" | grep -oE "$d/[^ :]+" || true); do [ -f "$f" ] && : > "$f"; done
    ev diag FAIL "$what: a secret shape or the synthetic value was found in the diagnostics; the files were emptied: ${hits:-synthetic value}"
  elif [ "$lrc" = 2 ]; then ev diag OBSERVED "$what: synthetic-value search not possible (no credential set); token shapes: none"
  else ev diag PASS "$what: diagnostics hold no synthetic value (aligned encodings) and no token shape"; fi
}
collect_diag() {
  local run="$1" d e now
  [[ "$run" =~ ^[A-Za-z0-9._-]{1,128}$ ]] || return 0
  d="$G1/evidence/diag/${PHASE:-none}-$run"
  install -d -m 0700 -o root -g root "$G1/evidence/diag" "$d"
  client status "$run" > "$d/status.json" 2>&1 || true
  (svcread "$NR" diag --release "$REL" --state /var/lib/wellforge/state \
    "$run") > "$d/diag.json" 2> "$d/diag.err" || true
  e="$(date -d "$(jq_py run.created_at < "$d/diag.json" 2>/dev/null || echo '2 hours ago')" +%s 2>/dev/null || date -d '2 hours ago' +%s)"
  e=$((e - 60)); now="$(date +%s)"
  journalctl -u wellforge-node.service --since "@$e" --no-pager -o short-iso-precise 2>&1 | tail -n 3000 | cut -c1-2000 > "$d/node-service.log" || true
  journalctl "_SYSTEMD_USER_UNIT=wellforge-docker.service" --since "@$e" --no-pager -o short-iso-precise 2>&1 | tail -n 2000 | cut -c1-2000 \
    > "$d/node-dockerd.log" || true
  { echo "# daemon events since the run was created (container lifecycle, exit codes)"
    wfdocker events --since "$e" --until "$now" --filter type=container --format \
      '{{.TimeNano}} {{.Action}} name={{.Actor.Attributes.name}} kind={{index .Actor.Attributes "wf.kind"}} run={{index .Actor.Attributes "wf.run"}} attempt={{index .Actor.Attributes "wf.attempt"}} image={{.Actor.Attributes.image}} exit={{index .Actor.Attributes "exitCode"}}' \
      < /dev/null 2>&1 | tail -n 3000
    echo "# containers of the run still on the daemon (State and labels only)"
    for c in $(wfdocker ps -aq --filter "label=wf.run=$run" < /dev/null 2>/dev/null); do
      wfdocker inspect --format '{{.Name}} image={{.Image}} state={{json .State}} labels={{json .Config.Labels}}' "$c" < /dev/null 2>&1
    done
    echo "# every wf-* container on the daemon"; wfdocker ps -a --format '{{.Names}} {{.Status}}' < /dev/null 2>&1 | grep -E '^wf-' || true
  } > "$d/containers.txt" 2>&1 || true
  { printf 'sha %s\nbundle_digest %s\nrelease %s\nworker %s\nenforcement %s\nhistory_verifier %s\nexecution_profile %s\n' \
      "$(cat "$G1/state/sha" 2>/dev/null || echo ci)" "$(cat "$G1/state/bundle.digest" 2>/dev/null)" "${RID:-}" "${WID:-}" "${EID:-}" \
      "${HID:-}" "$(jq_py execution_profile < /etc/wellforge/deployment.json 2>/dev/null)"
    printf 'gate_runtime %s\n' "$("$PY" -I -S -B -c 'import sys; sys.path.insert(0, sys.argv[1] + "/wellforge")
from forgesched import gateruntime; print(gateruntime.digest(sys.argv[1]))' "$REL" 2>&1 | tail -1)"
    printf 'redeploys:\n'; cat "$G1/state/redeploys" 2>/dev/null || echo none
    printf 'status.json:\n'; status_json | /usr/bin/python3 -I -c 'import json,sys; d=json.load(sys.stdin)
print(json.dumps({k: d.get(k) for k in ("phase", "reason", "capabilities", "credentials")}, sort_keys=True))' 2>&1
    printf 'doctor:\n'; doctor_rows 2>&1
    printf 'node daemon images:\n'; wfdocker image ls --digests --format '{{.ID}} {{.Repository}} {{.Digest}}' < /dev/null 2>&1
  } > "$d/provenance.txt" 2>&1 || true
  scan_diag_dir "$d" "run $run"
  /usr/bin/python3 -I - "$d/diag.json" <<'EOF' | while IFS= read -r line; do ev diag OBSERVED "$line"; done
import json, sys
try:
    d = json.load(open(sys.argv[1]))
except Exception as e:  # noqa: BLE001
    print("diag.json unreadable: %s" % e); sys.exit(0)
s = d.get("summary")
if not s:
    print("diag: %s" % json.dumps(d)[:2000]); sys.exit(0)
print("run %s: state=%s result=%s reason=%s a1_consumed=%s obligations=%s unreconciled=%d failures=%d" % (
    s["run_id"], s["state"], s["result"], s["state_reason"], s["a1_consumed"], json.dumps(s["obligations"], sort_keys=True),
    len(s["unreconciled"]), len(s["failures"])))
for f in s["failures"]:
    print("FAILED ATTEMPT %s" % json.dumps(f, sort_keys=True))
for u in s["unreconciled"]:
    print("UNRECONCILED %s" % json.dumps(u, sort_keys=True))
EOF
  ev diag INFO "run $run: diagnostics in $d ($(du -sk "$d" | cut -f1) KiB)"
}
diag_phase() {
  [ "$DIAG_BUSY" = 0 ] || return 0
  DIAG_BUSY=1
  local f="$G1/state/runs-${PHASE:-none}.list" r
  [ -s "$f" ] || return 0
  if [ -z "${REL:-}" ]; then [ -s "$G1/state/node.env" ] || return 0; load_node; fi
  for r in $(sort -u "$f"); do collect_diag "$r" || ev diag OBSERVED "run $r: collection incomplete"; done
}
on_exit() { a20q_resume || true; [ "${1:-0}" = 0 ] || diag_phase || true; }
trap 'on_exit $?' EXIT
trap 'a20q_resume || true; ev "${PHASE:-?}" FAIL "interrupted by a signal"; diag_phase || true; exit 130' INT TERM

# round 13 (§7.44): further phases live in g1-phases-*.sh beside this driver (root-owned with it under /opt/wf-g1/src), each
# a function phase_<name>; a phase not in the case below is dispatched to its function
for _pf in "$(dirname "$(readlink -f "$0")")"/g1-phases-*.sh; do
  [ -f "$_pf" ] || continue
  # shellcheck source=/dev/null
  . "$_pf"
done
unset _pf
case "$PHASE" in
# ════════════════════════════════════════════════════════════════════════════════════════════════════
stage)
  # the node bundle is staged ON LINUX (a macOS host refuses the Linux interpreter archive: its terminfo tree holds names
  # that differ only in case, `case_collision`, manifest.py _check_fold), by the unprivileged user with /usr/bin/python3,
  # under a root-owned parent (the first stage refuses an ACL or a writable parent; the arm runner image carries ACLs on
  # /home and /opt, CI run 48879059086/48868852232). /usr/lib is the chain the arm64 integration job already proved.
  # CI: from a clean clone of the checkout, then the source copy at $SRC. Guest: from the source archive g1-host.sh pushed
  # to $SRC (sha256-checked there), with the guest's own network for the pinned artifacts.
  skip_if_done stage
  do_stage
  mark stage
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
prereq)
  skip_if_done prereq
  need stage
  [ "$(uname -m)" = aarch64 ] || die prereq "not aarch64: $(uname -m)"
  # shellcheck disable=SC1091
  . /etc/os-release
  [ "$ID" = ubuntu ] && [ "$VERSION_ID" = 24.04 ] || die prereq "not Ubuntu 24.04: $PRETTY_NAME"
  if [ "$CI_MODE" = 1 ]; then
    # the forgenode-linux-e2e job's administrator prerequisites, unchanged: the runner image's own Docker packages and its
    # rootful dockerd stay (left alone; the node runs its own rootless one), plus the rootless extras and the kernel settings
    T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o "$T/docker.asc"
    FPR="$(gpg --show-keys --with-colons "$T/docker.asc" | awk -F: '$1=="fpr"{print $10; exit}')"
    [ "$FPR" = 9DC858229FC7DD38854AE2D88D81803C0EBFCD88 ] || die prereq "Docker apt key fingerprint $FPR"
    install -m 0644 "$T/docker.asc" /etc/apt/keyrings/docker.asc
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $VERSION_CODENAME stable" \
      > /etc/apt/sources.list.d/docker-ce.list
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends docker-ce-rootless-extras uidmap slirp4netns \
      dbus-user-session nftables > "$G1/work/apt.log" 2>&1 || { tail -20 "$G1/work/apt.log" >&2; die prereq "apt-get install"; }
    ev prereq PASS "CI prerequisites as forgenode-linux-e2e: $(dpkg-query -W -f '${Package}=${Version} ' docker-ce docker-ce-rootless-extras uidmap slirp4netns dbus-user-session nftables 2>/dev/null)"
    ev prereq OBSERVED "the runner's rootful docker.service: $(systemctl is-active docker 2>/dev/null || true) (left alone, as in forgenode-linux-e2e)"
    sysctl -q -w kernel.apparmor_restrict_unprivileged_userns=0
    install -d -m 0755 /etc/systemd/system/user@.service.d
    printf '[Service]\nDelegate=cpu cpuset io memory pids\n' > /etc/systemd/system/user@.service.d/delegate.conf
    chmod 0644 /etc/systemd/system/user@.service.d/delegate.conf
    systemctl daemon-reload
    chmod 0755 /opt; setfacl -b -k /opt
    [ "$(stat -c '%a %U' /opt)" = "755 root" ] || die prereq "/opt is $(stat -c '%a %U' /opt), expected 755 root"
    ev prereq PASS "sysctl, delegate.conf, /opt 0755 root without ACL"
    mark prereq
    exit 0
  fi
  ev G1-ENV INFO "kernel $(uname -r); $PRETTY_NAME; cpus $(nproc); mem_kib $(awk '/MemTotal/{print $2}' /proc/meminfo); root fs $(df -h / | awk 'NR==2{print $2" size, "$4" free"}')"
  ev G1-ENV INFO "default IPv4 route: $(ip -4 route show default | head -1); global IPv6 default route: $(ip -6 route show default | head -1 | grep -q . && echo present || echo absent)"
  T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o "$T/docker.asc"
  FPR="$(gpg --show-keys --with-colons "$T/docker.asc" | awk -F: '$1=="fpr"{print $10; exit}')"
  [ "$FPR" = 9DC858229FC7DD38854AE2D88D81803C0EBFCD88 ] || die prereq "Docker apt key fingerprint $FPR"
  install -m 0644 "$T/docker.asc" /etc/apt/keyrings/docker.asc
  ev prereq PASS "Docker apt key fingerprint 9DC858229FC7DD38854AE2D88D81803C0EBFCD88"
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $VERSION_CODENAME stable" \
    > /etc/apt/sources.list.d/docker-ce.list
  chmod 0644 /etc/apt/sources.list.d/docker-ce.list
  # no background apt run may race the window or move a pinned version
  systemctl stop unattended-upgrades.service apt-daily.timer apt-daily-upgrade.timer 2>/dev/null || true
  apt-get update -qq
  pick() { local v; v="$(apt-cache madison "$1" | awk '{print $3}' | grep -E "^$2" | sort -u)"; [ "$(printf '%s\n' "$v" | grep -c .)" = 1 ] || return 1; printf '%s' "$v"; }
  VCE="$(pick docker-ce '5:29\.10\.2-')" || die prereq "docker-ce 5:29.10.2 is not exactly one candidate"
  VCLI="$(pick docker-ce-cli '5:29\.10\.2-')" || die prereq "docker-ce-cli 5:29.10.2 is not exactly one candidate"
  VRX="$(pick docker-ce-rootless-extras '5:29\.10\.2-')" || die prereq "docker-ce-rootless-extras 5:29.10.2 is not exactly one candidate"
  VCD="$(pick containerd.io '2\.4\.3-')" || die prereq "containerd.io 2.4.3 is not exactly one candidate"
  # the packages' system services are never started: the node runs its own rootless dockerd (no rootful daemon, no docker0)
  printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d; chmod 0755 /usr/sbin/policy-rc.d
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
    "docker-ce=$VCE" "docker-ce-cli=$VCLI" "docker-ce-rootless-extras=$VRX" "containerd.io=$VCD" \
    uidmap slirp4netns dbus-user-session git nftables > "$G1/work/apt.log" 2>&1 || { rm -f /usr/sbin/policy-rc.d; tail -20 "$G1/work/apt.log"; die prereq "apt-get install"; }
  rm -f /usr/sbin/policy-rc.d
  apt-mark hold docker-ce docker-ce-cli docker-ce-rootless-extras containerd.io >/dev/null
  # the packages enable docker.socket and systemd activates it at once (policy-rc.d holds back the services, not the socket
  # unit: pre-G1 rehearsal, 2026-12-14): stopped, disabled and masked, so nothing can socket-activate a rootful daemon
  systemctl disable --now docker.socket docker.service containerd.service >/dev/null 2>&1 || true
  systemctl mask docker.socket docker.service containerd.service >/dev/null 2>&1 || true
  for u in docker.service docker.socket containerd.service; do
    [ "$(systemctl is-active "$u" 2>/dev/null || true)" != active ] || die prereq "$u is active (the guest must not run a rootful daemon)"
  done
  ! ip link show docker0 >/dev/null 2>&1 || die prereq "a docker0 bridge exists"
  ev prereq PASS "packages: $(dpkg-query -W -f '${Package}=${Version} ' docker-ce docker-ce-cli docker-ce-rootless-extras containerd.io uidmap slirp4netns dbus-user-session git nftables)"
  ev prereq PASS "no rootful docker/containerd service active, no docker0"
  sysctl -q -w kernel.apparmor_restrict_unprivileged_userns=0
  ev prereq OBSERVED "kernel.apparmor_restrict_unprivileged_userns=$(sysctl -n kernel.apparmor_restrict_unprivileged_userns) (runtime only, as the CI prerequisite)"
  install -d -m 0755 /etc/systemd/system/user@.service.d
  printf '[Service]\nDelegate=cpu cpuset io memory pids\n' > /etc/systemd/system/user@.service.d/delegate.conf
  chmod 0644 /etc/systemd/system/user@.service.d/delegate.conf
  systemctl daemon-reload
  ev prereq PASS "delegate.conf: $(tr '\n' ' ' < /etc/systemd/system/user@.service.d/delegate.conf)"
  [ "$(stat -c '%a %U' /opt)" = "755 root" ] || die prereq "/opt is $(stat -c '%a %U' /opt), expected 755 root"
  ev prereq INFO "no other change to the guest's network or firewall"
  mark prereq
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
install)
  need prereq
  skip_if_done install
  [ ! -e /etc/wellforge/deployment.json ] || die install "a deployment exists without a completed install phase (an interrupted install is not resumable: destroy the guest)"
  do_install install
  mark install
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
k1)
  need install; load_node
  skip_if_done k1
  # the value: 32 CSPRNG bytes, base64url, a non-provider prefix; held in this shell only, never exported or in argv
  V="wf008c-synthetic-$(head -c 32 /dev/urandom | base64 -w0 | tr '+/' '-_' | tr -d '=')"
  printf '%s' "$V" | sha256sum | cut -c1-64 > "$G1/evidence/k-expected.sha256"
  chmod 0600 "$G1/evidence/k-expected.sha256"
  EXP="$(cat "$G1/evidence/k-expected.sha256")"
  printf '%s' "$V" | fn credential set "$SLOT" > "$G1/work/cred-set.json" || { unset V; die K1 "credential set: $(head -c 400 "$G1/work/cred-set.json")"; }
  unset V
  ST="$(fn credential status "$SLOT" | jq_py result.state)"
  [ "$ST" = present ] || die K1 "credential status: $ST"
  CF="/etc/wellforge/credentials/$SLOT.cred"
  ev K1 PASS "set from stdin; status reports '$ST' only; $(stat -c '%n %a %U:%G' /etc/wellforge/credentials "$CF" | tr '\n' ' ')"
  RT="$(systemd-creds decrypt --name="wellforge_$SLOT.cred" "$CF" - 2>/dev/null | sha256sum | cut -c1-64)"
  [ "$RT" = "$EXP" ] || die K1 "systemd-creds round trip digest differs"
  ev K1 PASS "systemd-creds round trip: decrypt(encrypt(value)) has the expected digest (prefix ${EXP:0:12})"
  systemd-creds decrypt --name="wellforge_$SLOT.cred" "$CF" - 2>/dev/null | /usr/bin/python3 -I "$HELPER" leaks --label k1-ciphertext "$CF" \
    | tee -a "$EVF" || die K1 "the .cred file holds the value or an aligned encoding of it"
  mark k1
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
catalogue)
  need install k1; load_node
  skip_if_done catalogue
  printf '{"schema": "wellforge.egress-catalogue/1", "profiles": {"%s": {"destinations": [{"host": "api.anthropic.com", "class": "model_provider"}]}, "%s": {"destinations": [{"host": "%s", "class": "project"}]}}}\n' "$PROFILE" "$SPROFILE" "$SHOST" \
    | fn catalogue set > "$G1/work/catalogue-set.json" || die I1 "catalogue set: $(head -c 400 "$G1/work/catalogue-set.json")"
  fn catalogue show > "$G1/work/catalogue.json" || die I1 "catalogue show"
  PD="$(jq_py "profiles.$PROFILE.policy_digest" < "$G1/work/catalogue.json")"
  printf '%s\n' "$PD" > "$G1/state/policy.digest"; chmod 0644 "$G1/state/policy.digest"
  [ "$(stat -c '%a %U:%G' /etc/wellforge/egress.json)" = "644 root:root" ] || die I1 "egress.json is $(stat -c '%a %U:%G' /etc/wellforge/egress.json)"
  ev I1 PASS "/etc/wellforge/egress.json root 0644; profile $PROFILE hosts $(jq_py "profiles.$PROFILE.hosts" < "$G1/work/catalogue.json"); policy_digest $PD"
  ev I1 PASS "profile $SPROFILE (the synthetic runs; class project, never a provider) hosts $(jq_py "profiles.$SPROFILE.hosts" < "$G1/work/catalogue.json"); policy_digest $(jq_py "profiles.$SPROFILE.policy_digest" < "$G1/work/catalogue.json")"
  # the node's execution adapters (root 0644), read by the service at start: the shipped synthetic acceptance adapter, its
  # in-worker digest probe bound to the synthetic credential's digest, its egress probe to the profile's host through the proxy
  set_adapters 0 yes allowed
  [ "$(stat -c '%a %U:%G' /etc/wellforge/adapters.json)" = "644 root:root" ] || die G-A "adapters.json is $(stat -c '%a %U:%G' /etc/wellforge/adapters.json)"
  fn adapters show > "$G1/work/adapters-show.json" || die G-A "adapters show"
  ev G-A PASS "adapters set: /etc/wellforge/adapters.json root 0644: $(head -c 300 "$G1/work/adapters-set.json" | tr '\n' ' ')"
  # NEG: the test double is refused by the administrator's command, nothing written
  H0="$(sha256sum /etc/wellforge/adapters.json | cut -c1-64)"
  if printf '{"schema":"wellforge-node-adapters/1","adapters":{"fake":{"kind":"fake"}}}\n' | fn adapters set > "$G1/work/adapters-fake.json" 2>&1; then
    die G-A "adapters set accepted the test double"; fi
  [ "$(sha256sum /etc/wellforge/adapters.json | cut -c1-64)" = "$H0" ] || die G-A "a refused adapters set changed adapters.json"
  ev G-A PASS "adapters set naming the test double refused, nothing written: $(head -c 300 "$G1/work/adapters-fake.json" | tr '\n' ' ')"
  mark catalogue
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
predoctor)
  need install k1 catalogue; load_node
  skip_if_done predoctor
  # before register-runtime the IPC directory does not exist yet (install.py: tmpfiles --create runs at activation, with the
  # node unit), and verify names it: exactly that one finding is expected here, anything else fails (pre-G1 rehearsal)
  if fn verify > "$G1/work/verify-pre.json"; then
    ev 3 PASS "verify before the images: clean"
  else
    /usr/bin/python3 -I -c 'import json,sys
d = json.load(open(sys.argv[1])); f = d.get("findings", [])
sys.exit(0 if [(x.get("check"), x.get("path"), x.get("reason")) for x in f] == [("layout", "/run/wellforge", "missing")] else 1)' \
      "$G1/work/verify-pre.json" || die 3 "verify before the images: $(head -c 600 "$G1/work/verify-pre.json")"
    ev 3 PASS "verify before the images: only /run/wellforge missing (created at register-runtime)"
  fi
  doctor_rows > "$G1/work/doctor-pre.txt" || true
  while IFS='|' read -r n o c d; do ev 3 OBSERVED "doctor (before images) $n $o $c ${d:-}"; done < <(grep '|' "$G1/work/doctor-pre.txt")
  /usr/bin/python3 -I "$HELPER" netdriver --uid "$WF_UID" | tee -a "$EVF" || die 5.1 "network driver"
  mark predoctor
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
images)
  need predoctor; load_node
  skip_if_done images
  /usr/bin/python3 -I "$SRC/scripts/tests/wf008c-pinned-images.py" > "$G1/work/pins.txt" || die 4 "the source's pins disagree or are unpublished"
  [ "$(wc -l < "$G1/work/pins.txt")" -eq 3 ] || die 4 "expected 3 pins"
  # nothing to ask for when every pinned image is already provisioned (a re-run after a pause)
  missing=0
  while read -r _ref id _name; do wfdocker image inspect "$id" >/dev/null 2>&1 < /dev/null || missing=1; done < "$G1/work/pins.txt"
  if [ "$missing" = 1 ] && [ "$CI_MODE" = 1 ]; then
    # CI: two lines on this phase's stdin (a username, the job's GITHUB_TOKEN with packages:read), never a terminal, never argv
    [ ! -t 0 ] || { echo "refusing: in CI the registry credential comes on stdin" >&2; exit 2; }
    IFS= read -r U || true; IFS= read -r TOK || true
  elif [ "$missing" = 1 ]; then
    [ -t 0 ] || { echo "refusing: the operator step needs a terminal (g1-host.sh operator)" >&2; exit 2; }
    cat >&2 <<'EOF'

  ================================  OPERATOR STEP (G1)  ================================
  Enter the GitHub username and a CLASSIC token whose ONLY scope is read:packages, with the
  shortest expiry GitHub offers. The token is read without echo, sent only on stdin to
  `forge-node image pull --registry-auth-stdin` (three pulls), and dropped. It is never
  stored, logged or printed. Revoke it on GitHub as soon as this step reports done.
  =======================================================================================
EOF
    read -r -p "  GitHub username: " U
    read -r -s -p "  read:packages token (no echo): " TOK; echo >&2
  fi
  if [ "$missing" = 1 ]; then
    if [ -z "$U" ] || [ -z "$TOK" ] || [[ "$U$TOK" =~ [[:space:]] ]]; then unset TOK; die 4 "empty or malformed username/token"; fi
    PULLRC=0
    while read -r ref id name; do
      kind="$name"; [ "$name" = egress ] && kind=enforcement
      wfdocker image inspect "$id" >/dev/null 2>&1 < /dev/null && { ev 4 INFO "$name already provisioned ($id)"; continue; }
      if printf '%s\n%s\n' "$U" "$TOK" | A20Q_BOUND=1900 a20_quiesced 4 pull_one "$kind" "$ref" "$G1/work/pull-$name.json" \
         && [ "$(jq_py id < "$G1/work/pull-$name.json")" = "$id" ]; then
        ev 4 PASS "image pull --kind $kind by digest: Id $id equals the pin; provenance recorded"
      else
        PULLRC=1; ev 4 FAIL "image pull --kind $kind: $(head -c 500 "$G1/work/pull-$name.json" | tr '\n' ' ')"
      fi
    done < "$G1/work/pins.txt"
    # the token is nowhere on the node (counts only), then dropped
    printf '%s' "$TOK" | /usr/bin/python3 -I "$HELPER" leaks --label registry-token --journal --proc \
      /var/lib/wellforge /etc/wellforge /run/wellforge /root /home /tmp /var/tmp "$G1" | tee -a "$EVF" || PULLRC=1
    unset TOK U
    [ "$CI_MODE" = 1 ] || echo >&2 "  >>> The pulls are done. REVOKE the token on GitHub now (Settings > Developer settings > Tokens (classic) > Delete)."
    [ "$PULLRC" = 0 ] || die 4 "an image pull or the token search failed"
  fi
  for f in /var/lib/wellforge/home/.docker/config.json /root/.docker/config.json; do [ ! -e "$f" ] || die 4 "$f exists (no registry configuration may be created)"; done
  ev 4 PASS "no Docker client configuration was created for the service identity or root"
  mark images
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
register)
  need images; load_node
  skip_if_done register
  WID="$(awk '$3=="worker"{print $2}' "$G1/work/pins.txt")"; EID="$(awk '$3=="egress"{print $2}' "$G1/work/pins.txt")"
  HID="$(awk '$3=="history-verifier"{print $2}' "$G1/work/pins.txt")"
  printf 'WID=%s\nEID=%s\nHID=%s\n' "$WID" "$EID" "$HID" >> "$G1/state/node.env"
  AUTH="$(cat "$G1/state/authorized-by")"
  /usr/bin/systemd-run --scope --quiet --unit=wf-g1-provisioning-2 "$PY" -I -S -B "$FNS" register-runtime --canary-image "$WID" --authorized-by "$AUTH" \
    > "$G1/work/register.out" 2> "$G1/work/register.err" || { tail -20 "$G1/work/register.err"; die 4 "register-runtime"; }
  ev 4 PASS "register-runtime --canary-image <worker Id $WID> exit 0"
  wait_for 120 phase_is ready || die 3 "the service did not reach phase ready: $(status_json | head -c 400)"
  CREDS="$(status_json | jq_py credentials)"
  case "$CREDS" in *"$SLOT"*) ev K1 PASS "the service loaded the slot at start without a prompt (status.json credentials: $CREDS)" ;;
    *) die K1 "status.json credentials do not name $SLOT: $CREDS" ;; esac
  doctor_rows > "$G1/work/doctor.txt" || true
  head -1 "$G1/work/doctor.txt" | grep -qx 'ok=True' || die 3 "doctor is not ok: $(tr '\n' ' ' < "$G1/work/doctor.txt" | head -c 1500)"
  while IFS='|' read -r n o c d; do ev 3 PASS "doctor $n $o $c ${d:-}"; done < <(grep '|' "$G1/work/doctor.txt")
  grep -q '^runtime_identity|ok|' "$G1/work/doctor.txt" || die A20 "doctor runtime_identity is not ok"
  grep -q '^egress|ok|' "$G1/work/doctor.txt" || die I3 "doctor egress is not ok"
  # G-A: every piece of the installed service's production wiring is ready (status file and doctor agree)
  CAPS="$(status_json | jq_py capabilities)"
  /usr/bin/python3 -I -c 'import json,sys; c=json.loads(sys.argv[1]); sys.exit(0 if c and all(v == "ok" for v in c.values()) else 1)' "$CAPS" \
    || die G-A "status.json capabilities are not all ok: $CAPS"
  ev G-A PASS "the installed service's wiring: every capability ok (status.json): $CAPS"
  grep -q '^execution_profile|' "$G1/work/doctor.txt" && ev G-A PASS "doctor execution_profile: $(grep '^execution_profile|' "$G1/work/doctor.txt" | cut -d'|' -f4)"
  fn verify > "$G1/work/verify.json" || die 3 "verify: $(head -c 600 "$G1/work/verify.json")"
  ev 3 PASS "verify after provisioning: clean"
  /usr/bin/python3 -I "$HELPER" a20 --uid "$WF_UID" --gid "$WF_GID" | tee -a "$EVF" || die A20 "independent reader"
  mark register
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
harness)
  need register; load_node
  skip_if_done harness
  # the node-local Claude Code harness image (integration.md §7.7): the official pinned binary downloaded and checked (OpenPGP
  # signature, manifest and binary digests) by root outside any container, built on the exact published worker by the service
  # identity on the node daemon, then WF-008A-verified. Local only: never pushed, tagged for a registry or exported.
  fn image derive-harness --harness claude-code > "$G1/work/harness.json" 2> "$G1/work/harness.err" \
    || die harness "derive-harness: $(head -c 800 "$G1/work/harness.json") $(tail -5 "$G1/work/harness.err" | tr '\n' ' ')"
  HAR="$(/usr/bin/python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1]))["derived"]; print(d["image_id"], d["base"]["image_id"], d["harness_version"], d["binary_sha256"], d["signing_fingerprint"])' "$G1/work/harness.json")" \
    || die harness "derive-harness printed no derived record"
  read -r DID DBASE DVER DBIN DFPR <<< "$HAR"
  [ "$DBASE" = "$WID" ] || die harness "the harness base is not the pinned worker config Id ($DBASE != $WID)"
  ev harness PASS "derived harness $DID from worker $DBASE (Claude Code $DVER, binary sha256 $DBIN, signer $DFPR); signature, manifest and digests verified before the build"
  # image identity under the classic store: the inspect Id is the config digest (the sha256 of the image config itself)
  ICFG="$(wfdocker image inspect --format '{{.Id}}' "$DID")" || die harness "the derived image is not on the node daemon"
  [ "$ICFG" = "$DID" ] || die harness "inspect Id $ICFG is not the derived Id $DID"
  ev harness PASS "the derived image's inspect Id equals its build Id (config-digest identity on the classic store)"
  # nothing leaves the node: no repo digest, no registry tag on the derived image
  RD="$(wfdocker image inspect --format '{{len .RepoDigests}} {{len .RepoTags}}' "$DID")"
  case "$RD" in "0 0") ev harness PASS "the derived image has no repository digest and no tag (never pushed or tagged for a registry)" ;;
    *) die harness "the derived image carries repository references: $RD" ;; esac
  fn verify > "$G1/work/verify-harness.json" || die harness "verify after derivation: $(head -c 600 "$G1/work/verify-harness.json")"
  ev harness PASS "verify after derivation: clean"
  printf 'DID=%s\n' "$DID" >> "$G1/state/node.env"
  mark harness
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
loopback)
  need register; load_node
  skip_if_done loopback
  guest_only loopback
  # the guest's own TCP listeners reachable on 127.0.0.1 (loopback and wildcard binds); each must answer from the guest
  # itself (positive control) and be unreachable from a container through rootlesskit's 10.0.2.2 (host loopback disabled)
  PORTS="$(ss -ltnH | awk '{print $4}' | grep -E '^(127\.0\.0\.1|0\.0\.0\.0|\*|\[::\]):' | sed 's/.*://' | sort -un | tr '\n' ' ')"
  [ -n "$PORTS" ] || die 5.2 "no loopback listener in the guest to probe"
  for p in $PORTS; do timeout 3 bash -c "exec 3<>/dev/tcp/127.0.0.1/$p" 2>/dev/null && ev 5.2 OBSERVED "guest 127.0.0.1:$p answers from the guest (control)"; done
  PROG='import json, socket, sys
def c(h, p):
    try:
        socket.create_connection((h, int(p)), 3).close(); return "connected"
    except OSError as e:
        return "errno:%s" % e.errno
out = {"10.0.2.2:%s" % p: c("10.0.2.2", p) for p in sys.argv[1:]}
out["control 1.1.1.1:443"] = c("1.1.1.1", 443)
print(json.dumps(out, sort_keys=True))'
  # shellcheck disable=SC2086 # PORTS is a list of numbers, split on purpose
  OUT="$(wfdocker run --rm --label wf.g1=probe --network bridge --user 10001 --entrypoint /usr/local/bin/python3 "$WID" -I -S -c "$PROG" $PORTS 2>&1)" || die 5.2 "probe container: $OUT"
  ev 5.2 OBSERVED "container on the node daemon's bridge: $OUT"
  printf '%s' "$OUT" | /usr/bin/python3 -I -c 'import json,sys
d=json.loads(sys.stdin.read().strip().splitlines()[-1])
bad=[k for k,v in d.items() if k.startswith("10.0.2.2") and v=="connected"]
sys.exit(1 if bad or d["control 1.1.1.1:443"]!="connected" else 0)' \
    || die 5.2 "a guest loopback port is reachable from a container, or the outbound control failed"
  ev 5.2 PASS "no guest loopback port reachable through 10.0.2.2; the outbound control connects"
  ev 5.3 OBSERVED "node daemon bridge IPv6: $(wfdocker network inspect bridge --format '{{.EnableIPv6}}'); guest global IPv6 default route: $(if ip -6 route show default | grep -q .; then echo present; else echo absent; fi)"
  ev 5.2 INFO "the pod and relay halves (10.0.2.2, 192.168.5.2, 172.17.0.1, the relay's non-global refusal) are X1/X2 in phase suites"
  mark loopback
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
suites|supplementary)
  need register; load_node
  skip_if_done "$PHASE"
  guest_only "$PHASE"
  # a TEST-TOOL prerequisite of the real-daemon suites only (never used by the node): forgeworker-docker builds its fixture
  # worker image with the `docker` CLI and BuildKit, which needs the buildx plugin (the CI runners ship it; the guest did not:
  # pre-CI rehearsal 2026-12-16). Exact version from Docker's signed repository (prereq), held, recorded.
  if [ "$PHASE" = suites ] && ! dpkg-query -W -f '${Status}' docker-buildx-plugin 2>/dev/null | grep -q 'install ok installed'; then
    VBX="$(apt-cache madison docker-buildx-plugin | awk '{print $3}' | grep -E '^0\.39\.1-' | sort -u)"
    [ "$(printf '%s\n' "$VBX" | grep -c .)" = 1 ] || die suites "docker-buildx-plugin 0.39.1 is not exactly one candidate"
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "docker-buildx-plugin=$VBX" > "$G1/work/apt-buildx.log" 2>&1 \
      || { tail -20 "$G1/work/apt-buildx.log"; die suites "apt-get install docker-buildx-plugin"; }
    apt-mark hold docker-buildx-plugin >/dev/null
  fi
  [ "$PHASE" != suites ] || ev suites INFO "test tool (suites only, not the node): docker-buildx-plugin=$(dpkg-query -W -f '${Version}' docker-buildx-plugin)"
  # the node's own interpreter (SQLite new enough for the WF-007 store) in a scratch venv, plus PyYAML's pure-Python part from
  # the hash-pinned wheel the gate runtime already pins (config/gate-runtime.json); nothing is installed into /opt/wellforge
  VENV="$G1/venv"
  if [ ! -x "$VENV/bin/python3" ]; then
    # -B everywhere root runs the protected interpreter: without it this venv creation wrote 51 root-owned .pyc files into
    # /opt/wellforge/python, and `verify` (phase a1) rightly refused the install (pre-CI rehearsal 2026-12-16)
    (umask 022; PYTHONDONTWRITEBYTECODE=1 "$PY" -I -B -m venv --without-pip "$VENV")
    W="$(mktemp -d)"
    read -r WURL WSHA < <(/usr/bin/python3 -I -c 'import json,sys; w=json.load(open(sys.argv[1]))["pyyaml_wheel"]; print(w["url"], w["sha256"])' "$SRC/wellforge-plugin/config/gate-runtime.json")
    curl -fsSL "$WURL" -o "$W/pyyaml.whl"
    [ "$(sha256sum "$W/pyyaml.whl" | cut -c1-64)" = "$WSHA" ] || { rm -rf "$W"; die "$PHASE" "PyYAML wheel sha256 differs from the gate runtime's pin"; }
    SP="$("$VENV/bin/python3" -I -B -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
    (umask 022; /usr/bin/python3 -I -c 'import sys, zipfile
z = zipfile.ZipFile(sys.argv[1])
for n in z.namelist():
    if n.startswith("yaml/") and n.endswith(".py"):
        z.extract(n, sys.argv[2])' "$W/pyyaml.whl" "$SP")
    rm -rf "$W"; chmod -R go-w "$VENV"
    "$VENV/bin/python3" -B -c 'import sqlite3, yaml; print("venv ok: sqlite", sqlite3.sqlite_version, "yaml", yaml.__version__)' | tee -a "$G1/work/venv.txt"
  fi
  # svc_run NAME ENV=V... -- ARGV: bytecode writing stays ON here (the real-Docker suite requires it, AC-10.13; 6ab97d3 turned it
  # off and the suites refused to run): the service identity cannot write into the root-owned /opt/wellforge/python, and the
  # suites/supplementary phases re-run verify afterwards. Root's own calls of the protected interpreter keep -I -B.
  # svc_run NAME ENV=V... -- ARGV: as the service identity, INSIDE its user manager (A20 admits it as user_runtime), with a
  # private protected work dir and an explicit UMask 0022 (Ubuntu's user manager runs with the usergroups umask 0002, which
  # made the suite's own directories group-writable and fs_unsafe_path refused them: pre-CI rehearsal 2026-12-16); its output stays in that dir and only the summary reaches the evidence
  svc_run() {
    local name="$1"; shift; local dir="$G1/run/$name"; local props=()
    while [ "$1" != -- ]; do props+=(-E "$1"); shift; done; shift
    rm -rf "$dir"; install -d -m 0700 -o wellforge -g wellforge "$dir" "$dir/tmp"
    # shellcheck disable=SC2016 # the inner sh expands "$@" and "$0", not this shell
    env -u XDG_RUNTIME_DIR -u DBUS_SESSION_BUS_ADDRESS systemd-run --user --machine=wellforge@.host --wait --quiet --collect \
      -p RuntimeMaxSec=3600 -p UMask=0022 -p WorkingDirectory="$dir" -E HOME="$dir" -E TMPDIR="$dir/tmp" -E PATH=/usr/bin:/bin "${props[@]}" \
      /bin/sh -c '"$@" > "$0/out.log" 2>&1; echo $? > "$0/rc"' "$dir" "$@" || true
    local rc; rc="$(cat "$dir/rc" 2>/dev/null || echo none)"
    local sumline; sumline="$(grep -E '^[A-Za-z0-9_.-]+: [0-9]+ passed, [0-9]+ failed' "$dir/out.log" | tail -1 || true)"
    local nf; nf="$(grep -c 'FAIL' "$dir/out.log" || true)"
    local nr; nr="$(grep -E 'NOT RUN|SKIPPED' "$dir/out.log" | head -3 | tr '\n' ' ' | cut -c1-300 || true)"
    if [ "$rc" = 0 ] && [ -n "$sumline" ]; then RES=PASS; else RES=FAIL; fi
    ev "$SCEN" "$RES" "$name: exit $rc; ${sumline:-no summary line}; FAIL lines $nf${nr:+; not run: $nr} (log $dir/out.log)"
    [ "$RES" = PASS ]
  }
  fn verify > "$G1/work/verify-$PHASE.json" || die "$PHASE" "the driver's own preparation changed the protected install: $(head -c 600 "$G1/work/verify-$PHASE.json")"
  ev "$PHASE" PASS "verify after the driver's preparation (venv, test tools): clean"
  DOCKER_ENV=(WF_REQUIRE_DOCKER=1 "WF_DOCKER_SOCKET=$SOCK" WF_DOCKER_PROFILE=linux-rootless)
  T=0
  if [ "$PHASE" = suites ]; then
    # §7.64.4/§7.64.5 (operator decisions 2026-12-24): under the installed egress guard the node's daemon hands a plain
    # container the guest's non-global upstream resolver, which the guard drops for the service identity (by design), so
    # the suites cannot build their adapters/worker-image fixture with apt; the node's pinned worker image is another
    # definition (worker-image-gate) and the suites correctly refuse it (image_unverified). They run on the CI-built
    # adapters/worker-image TEST image instead: built from this candidate by the test-image workflow, verified on the host
    # against the CI log and the candidate's definition (g1-host.sh testimage), re-checked here by sha256 and Id, and loaded
    # by the suite's prebuilt-image mode, whose own images.verify checks its provenance against definition.json. No
    # network, no guard exception, no rebuild on the node. Only a suites window stages it.
    [ "$WMODE" = suites ] || die "$PHASE" "the suites need the CI test image, which only a suites window stages (§7.64.5)"
    need reuse
    TIN=/var/lib/wf-g1-in/test-image.tar; TEX="$G1/state/test-image.expect"
    [ -s "$TIN" ] && [ -s "$TEX" ] || die "$PHASE" "no staged test image (g1-host.sh testimage, then push)"
    read -r TI_SHA TI_ID TI_RUN TI_GIT < "$TEX"
    [ "$TI_GIT" = "$(cat "$G1/state/sha")" ] || die "$PHASE" "the test image was built for $TI_GIT, not this candidate"
    [ "$(sha256sum "$TIN" | cut -c1-64)" = "$TI_SHA" ] || die "$PHASE" "the staged test image's sha256 differs from the verified one"
    [[ "$TI_ID" =~ ^sha256:[0-9a-f]{64}$ && "$TI_ID" != "$WID" ]] || die "$PHASE" "the test image id is malformed or is the node's pinned worker image"
    WTAR="$G1/run/worker-test-image.tar"; rm -f "$WTAR"; install -m 0644 -o 0 -g 0 "$TIN" "$WTAR"
    ev "$PHASE" INFO "the two fixture-controller suites use the CI test image ${TI_ID:0:19} (CI run $TI_RUN, adapters/worker-image of $TI_GIT, tar ${TI_SHA:0:16}), not the pinned worker image (§7.64.5)"
    PIN_ENV=("WF_DOCKER_IMAGE_TAR=$WTAR" "WF_DOCKER_IMAGE_TAG=$TI_ID" WF_DOCKER_EGRESS_IMAGE=published)
    SCEN=5.4-5.6; svc_run x-egress "${DOCKER_ENV[@]}" "${PIN_ENV[@]}" "WF_DOCKER_LABEL=WF-008C G1 protected guest, installed node rootless dockerd" \
      WF_ONLY=X -- "$VENV/bin/python3" "$SRC/wellforge-plugin/scripts/tests/forgeworker-docker.test.py" || T=1
    SCEN=5.7-generic; svc_run g-crash "${DOCKER_ENV[@]}" "${PIN_ENV[@]}" "WF_DOCKER_LABEL=WF-008C G1 protected guest, installed node rootless dockerd" \
      WF_ONLY=G -- "$VENV/bin/python3" "$SRC/wellforge-plugin/scripts/tests/forgeworker-docker.test.py" || T=1
    rm -f "$WTAR"
    for x in x-egress g-crash; do grep -q "loaded from worker-test-image.tar" "$G1/run/$x/out.log" \
      || die "$PHASE" "suite $x did not report the CI test image as its source"; done
    # the test image is a suite fixture, not part of the node: removed by its Id; the pinned worker image must remain
    wfdocker image rm -f "$TI_ID" >/dev/null 2>&1 || true
    [ -z "$(wfdocker image inspect --format '{{.Id}}' "$TI_ID" 2>/dev/null)" ] || die "$PHASE" "the CI test image is still on the node's daemon"
    [ "$(wfdocker image inspect --format '{{.Id}}' "$WID" 2>/dev/null)" = "$WID" ] || die "$PHASE" "the pinned worker image is gone after the suites"
    ev "$PHASE" PASS "the CI test image was removed from the node's daemon; the pinned worker image ${WID:0:19} remains"
    SCEN=6-H1-H7; svc_run h1-h7 "${DOCKER_ENV[@]}" -- "$VENV/bin/python3" "$SRC/scripts/tests/forgesched-nativecontainer-docker.test.py" || T=1
    ev 5.4-5.6 INFO "these suites run fixture controllers (WF-008A controller_main, the real supervisor) on the INSTALLED node's daemon and pinned images; the installed service's own runs are phases run..revoke"
  else
    SCEN=supplementary
    for s in scripts/tests/forgesched-nativecontainer.test.py wellforge-plugin/scripts/tests/forgesched-historyverify.test.py \
             wellforge-plugin/scripts/tests/forgeworker-i15.test.py wellforge-plugin/scripts/tests/forgerun-a1.test.py \
             wellforge-plugin/scripts/tests/forgeworker-a1.test.py wellforge-plugin/scripts/tests/forgeworker-run.test.py \
             wellforge-plugin/scripts/tests/forgenode-egress.test.py; do
      [ -f "$SRC/$s" ] || { ev supplementary FAIL "$s missing from the source"; T=1; continue; }
      svc_run "$(basename "$s" .test.py)" -- "$VENV/bin/python3" "$SRC/$s" || T=1
    done
    ev supplementary INFO "Docker-free suites: same code on the guest kernel; deterministic halves of H2-H6/H8, K2/K5/K6, I15, I12/I12a/I12b (fake daemon). Not installed-node evidence."
  fi
  LEFT="$(wfdocker ps -aq --filter label=wf.t14 | wc -l)"
  [ "$LEFT" = 0 ] || { ev "$PHASE" FAIL "$LEFT suite container(s) left on the node daemon"; T=1; }
  [ "$T" = 0 ] || die "$PHASE" "at least one suite failed (see the lines above)"
  fn verify > "$G1/work/verify-$PHASE-after.json" || die "$PHASE" "the suites changed the protected install: $(head -c 600 "$G1/work/verify-$PHASE-after.json")"
  ev "$PHASE" PASS "verify after the suites (bytecode writing on, as the service identity): clean"
  mark "$PHASE"
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
a1)
  need register; load_node
  skip_if_done a1
  AD=/etc/wellforge/attempt-authorizations
  PD="$(cat "$G1/state/policy.digest")"
  count() { find "$AD" -mindepth 1 2>/dev/null | wc -l; }
  RD="$(head -c 32 /dev/urandom | sha256sum | cut -c1-64)"
  base=(--request-digest "$RD" --procedure native-execute --attempt-seq 1 --profile "$PROFILE" --worker-image "$WID" --enforcement-image "$EID")
  fn authorize-attempt "${base[@]}" --grant "$SLOT=$SLOT" --ttl-s 900 > "$G1/work/a1.json" || die K2 "authorize-attempt: $(head -c 500 "$G1/work/a1.json")"
  RP="$(jq_py path < "$G1/work/a1.json")"; RDIG="$(jq_py record_digest < "$G1/work/a1.json")"
  [ "$(stat -c '%a %U:%G' "$RP")" = "644 root:root" ] || die K2 "record mode $(stat -c '%a %U:%G' "$RP")"
  [ "$(sha256sum "$RP" | cut -c1-64)" = "$RDIG" ] || die K2 "sha256(record file) != record digest"
  [ "$(jq_py record.policy_digest < "$G1/work/a1.json")" = "$PD" ] || die K2 "record policy digest is not the installed profile's"
  ev K2 PASS "A1 record $(jq_py record.record_id < "$G1/work/a1.json") root 0644, sha256(file) == record digest, bound to profile $PROFILE policy ${PD:0:12}, worker/enforcement Ids, grant $SLOT=$SLOT, expires $(jq_py record.expires_at < "$G1/work/a1.json")"
  N0="$(count)"
  refuse() { local label="$1"; shift; local out
    if out="$("$@" 2>&1)"; then die K5 "$label was accepted"; fi
    [ "$(count)" = "$N0" ] || die K5 "$label wrote a file"
    ev K5 PASS "$label refused, nothing written: $(printf '%s' "$out" | /usr/bin/python3 -I -c 'import json,sys
t=sys.stdin.read()
try:
    e=json.loads(t)["error"]; print(e["code"], (e.get("detail") or {}).get("reason",""))
except Exception: print(" ".join(t.split())[:160])')"; }
  refuse "an undeclared slot" fn authorize-attempt "${base[@]}" --grant ANTHROPIC_API_KEY=ANTHROPIC_API_KEY
  refuse "a policy digest that is not the installed profile's" fn authorize-attempt "${base[@]}" --grant "$SLOT=$SLOT" --policy-digest "$(printf '0%.0s' {1..64})"
  refuse "a lifetime over 24 h" fn authorize-attempt "${base[@]}" --grant "$SLOT=$SLOT" --ttl-s 90000
  refuse "an unknown procedure" fn authorize-attempt --request-digest "$RD" --procedure native-gate --attempt-seq 1 --profile "$PROFILE" --worker-image "$WID" --enforcement-image "$EID" --grant "$SLOT=$SLOT"
  refuse "a non-root caller" sudo -u "$OP" "$PY" -I -S -B "$FNS" authorize-attempt "${base[@]}" --grant "$SLOT=$SLOT"
  fn verify > "$G1/work/verify-a1.json" || die K2 "verify with a record present: $(head -c 400 "$G1/work/verify-a1.json")"
  ev K2 PASS "verify is clean with the record present"
  ev K2 INFO "consumption in the WF-007 store and the in-worker 'match' of a dispatched attempt: phase run"
  mark a1
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
run)
  need register a1; load_node
  skip_if_done run
  # (G-A, K2-K6 run half, 6 through the installed service) one authorized synthetic native run, controlled egress to the
  # profile's non-provider host; the administrator writes the execute and review attempts' A1 records BEFORE the submit
  client ping > "$G1/work/ping.json" 2>&1 || die run "gateway ping as the operator: $(head -c 300 "$G1/work/ping.json")"
  ev run PASS "gateway ping as the operator: $(head -c 200 "$G1/work/ping.json" | tr '\n' ' ')"
  X="$(authorized_run run 1)"; RUN="${X%% *}"; RD="${X##* }"
  printf 'RUN_ACCEPTED=%s\n' "$RUN" >> "$G1/state/node.env"
  wait_closed run "$RUN" 1800
  client status "$RUN" > "$G1/work/status-run.json" 2>&1 || true
  client list > "$G1/work/list-run.json" 2>&1 || true
  ev run OBSERVED "status through the gateway: $(wc -c < "$G1/work/status-run.json") bytes (the whole reply: evidence/diag/run-$RUN/status.json)"
  facts "$RUN" "$G1/work/facts-run.json" || die run "facts: $(head -c 400 "$G1/work/facts-run.json")"
  judge run accepted "$G1/work/facts-run.json" --digest "$RD" --hv-image "$HID" --slot "$SLOT" --host "$SHOST" \
    || die run "the authorized synthetic run did not close accepted with every assertion (lines above)"
  # single use: the consumed records are not authorizations any more (a second attempt of the same digest would need seq 2)
  ev run PASS "single-use A1: $(/usr/bin/python3 -I -c 'import json,sys; a=json.load(open(sys.argv[1]))["a1"]; print(len(a), "record(s) consumed, distinct ids:", len({r["record_id"] for r in a}) == len(a))' "$G1/work/facts-run.json")"
  [ -z "$(left_wf)" ] || die run "containers of the run are left on the node daemon"
  ev run PASS "nothing of the run is left on the node daemon"
  mark run
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
# k3 (P1+P16) and k4n (P2): g1-phases-a.sh, phase_k3 and phase_k4n (round 13, §7.44)
# ════════════════════════════════════════════════════════════════════════════════════════════════════
restart)
  need run; load_node
  skip_if_done restart
  # a long model turn (hold_s 120), the service restarted while the execute attempt's worker runs: the restarted service
  # recovers before it dispatches anything, and every durable obligation (attempt, containers, A1) is resolved
  set_adapters 120 yes allowed; restart_ready restart
  X="$(authorized_run restart 2)"; RUN="${X%% *}"; RD="${X##* }"
  W="$(wait_worker 900)" || die restart "no worker started within 900 s"
  ev restart OBSERVED "worker $W running (label wf.kind=wrk); restarting wellforge-node.service"
  SINCE="$(date -u +%Y-%m-%dT%H:%M:%S.000000Z)"
  restart_ready restart
  ev restart PASS "the service is ready again after the restart mid-attempt (status phase ready)"
  # recovery skips a task whose lease is still active and nothing re-runs it on a timer: the operator's reconcile, every
  # 60 s while the run is open, is how an interrupted attempt is resolved if the old process's hand-off did not land
  ( for _ in $(seq 40); do sleep 60; client reconcile "$RUN" >> "$G1/work/reconcile-restart.log" 2>&1 || true; done ) & RECON=$!
  trap 'rc=$?; kill "$RECON" 2>/dev/null || true; on_exit "$rc"' EXIT
  wait_closed restart "$RUN" 2400
  kill "$RECON" 2>/dev/null || true; wait "$RECON" 2>/dev/null || true; trap 'on_exit $?' EXIT
  ev restart OBSERVED "operator reconciles while waiting: $(grep -c . "$G1/work/reconcile-restart.log" 2>/dev/null || echo 0) line(s)"
  facts "$RUN" "$G1/work/facts-restart.json" || die restart "facts"
  judge restart restart "$G1/work/facts-restart.json" --digest "$RD" --since "$SINCE" \
    || die restart "recovery after the restart (lines above)"
  ev restart OBSERVED "service log since the restart: $(journalctl -u wellforge-node.service --since "@$(date -d "${SINCE%.*}" +%s)" --no-pager -o cat 2>/dev/null | grep -Ei 'recover|reconcil|ownership|ready' | head -8 | tr '\n' ' ' | cut -c1-900)"
  [ -z "$(left_wf)" ] || die restart "containers left on the node daemon after the recovery"
  ev restart PASS "nothing of the interrupted attempt is left on the node daemon"
  mark restart
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
cancel)
  need run; load_node
  skip_if_done cancel
  set_adapters 120 yes allowed; restart_ready cancel        # its own held turn (never restart's leftover)
  X="$(authorized_run cancel 1)"; RUN="${X%% *}"; RD="${X##* }"
  W="$(wait_worker 900)" || die cancel "no worker started within 900 s"
  client cancel "$RUN" > "$G1/work/cancel.json" 2>&1 || die cancel "cancel: $(head -c 400 "$G1/work/cancel.json")"
  ev cancel PASS "operator cancel accepted while worker $W runs: $(head -c 300 "$G1/work/cancel.json" | tr '\n' ' ')"
  wait_closed cancel "$RUN" 900
  facts "$RUN" "$G1/work/facts-cancel.json" || die cancel "facts"
  judge cancel cancel "$G1/work/facts-cancel.json" --digest "$RD" || die cancel "the cancelled run (lines above)"
  [ -z "$(left_wf)" ] || die cancel "containers left after the cancel"
  mark cancel
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
enforcement)
  need run; load_node
  skip_if_done enforcement
  set_adapters 120 yes allowed; restart_ready enforcement        # its own held turn (never restart's leftover)
  X="$(authorized_run enforcement 1)"; RUN="${X%% *}"; RD="${X##* }"
  W="$(wait_worker 900)" || die enforcement "no worker started within 900 s"
  E="$(wfdocker ps -q --filter label=wf.kind=egr < /dev/null | head -1)"
  [ -n "$E" ] || die enforcement "no per-run relay (wf.kind=egr) next to worker $W"
  wfdocker kill "$E" > /dev/null || die enforcement "kill the relay $E"
  ev enforcement OBSERVED "relay $E killed while worker $W runs"
  wait_closed enforcement "$RUN" 900
  facts "$RUN" "$G1/work/facts-enforcement.json" || die enforcement "facts"
  judge I11 enforcement "$G1/work/facts-enforcement.json" --digest "$RD" || die enforcement "enforcement loss (lines above)"
  [ -z "$(left_wf)" ] || die enforcement "containers left after the loss"
  mark enforcement
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
tamper)
  need run; load_node
  skip_if_done tamper
  set_adapters 120 yes allowed; restart_ready tamper        # its own held turn (never restart's leftover)
  X="$(authorized_run tamper 1)"; RUN="${X%% *}"
  H0="$(protected_hashes)"          # after the administrator wrote this run's A1 records (they live under /etc/wellforge)
  W="$(wait_worker 900)" || die tamper "no worker started within 900 s"
  # 1. nothing protected is mounted into the worker
  MOUNTS="$(wfdocker inspect --format '{{range .Mounts}}{{.Type}}:{{.Source}}->{{.Destination}}:{{.RW}} {{end}}' "$W" < /dev/null)"
  ev tamper OBSERVED "worker $W mounts: $MOUNTS"
  case " $MOUNTS" in *:/etc/wellforge*|*:/opt/wellforge*|*:/var/lib/wellforge/state*|*:/run/wellforge*|*docker.sock*)
    die tamper "a protected path or the daemon socket is mounted into the worker: $MOUNTS" ;; esac
  ev tamper PASS "no protected configuration, release, state, IPC directory or daemon socket is mounted into the worker"
  # 2. from inside the running worker, as its user: every protected path is unreachable or read-only
  PROG='import json, os, sys
out = {}
for p in sys.argv[1:]:
    try:
        with open(p, "a"):
            pass
        out[p] = "WRITABLE"
    except OSError as e:
        out[p] = "errno:%d" % e.errno
print(json.dumps(out, sort_keys=True))'
  IN="$(wfdocker exec --user 10001 "$W" /usr/local/bin/python3 -I -S -c "$PROG" /etc/wellforge/adapters.json /etc/wellforge/deployment.json \
    /etc/wellforge/egress.json /opt/wellforge/releases/x /var/lib/wellforge/state/x /run/wellforge/sched.sock /var/run/docker.sock < /dev/null 2>&1 || true)"
  ev tamper OBSERVED "inside the worker (uid 10001): $IN"
  # the probe must have run (one JSON object, all 7 paths, each an errno): a failed exec is not a pass. The node's paths do not
  # exist in the worker's own filesystem, so this is OBSERVED; the host-side checks below are the evidence
  printf '%s' "$IN" | /usr/bin/python3 -I -c 'import json,sys
d = json.loads(sys.stdin.read())
sys.exit(0 if len(d) == 7 and all(str(v).startswith("errno:") for v in d.values()) else 1)' \
    || die tamper "the in-worker probe did not run, or a protected path opened for writing: $IN"
  ev tamper OBSERVED "from inside the worker every protected path refuses an open for writing (each an errno; the paths are not in the worker's filesystem)"
  # 3. on the host, as the uid the worker's user maps to, and as the service identity: protected files refuse writes
  SUB="$(awk -F: '$1=="wellforge"{print $2; exit}' /etc/subuid)"; MAPPED=$((SUB + 10001 - 1))
  HOSTPROG='import json, sys
out = {}
for p in sys.argv[1:]:
    try:
        with open(p, "a"):
            pass
        out[p] = "WRITABLE"
    except OSError as e:
        out[p] = "errno:%d" % e.errno
print(json.dumps(out, sort_keys=True))'
  TARGETS=(/etc/wellforge/adapters.json /etc/wellforge/deployment.json /etc/wellforge/egress.json /etc/wellforge/operators.json
           "$REL/wellforge/forgesched/acceptance.py" "$REL/scripts/native-gate.py" "$REL/wellforge/history-verifier-image/definition.json"
           "$REL/config/gate-runtime.json")
  for f in /etc/wellforge/attempt-authorizations/*.json; do [ -e "$f" ] && TARGETS+=("$f"); done
  tamper_probes() {
    # A20-exempt: the write probe as the worker's mapped (subordinate) host uid, only through a20_quiesced
    AS_W="$(setpriv --reuid="$MAPPED" --regid="$MAPPED" --clear-groups /usr/bin/python3 -I -S -c "$HOSTPROG" "${TARGETS[@]}" 2> "$G1/work/tamper-w.err" < /dev/null || true)"
    # A20-exempt: the write probe as the service identity, only through a20_quiesced
    AS_S="$(cd / && sudo -u wellforge /usr/bin/python3 -I -S -c "$HOSTPROG" "${TARGETS[@]}" 2> "$G1/work/tamper-s.err" < /dev/null || true)"
  }
  a20_quiesced tamper tamper_probes
  ev tamper OBSERVED "as the worker's mapped host uid $MAPPED: $AS_W"
  ev tamper OBSERVED "as the service identity: $AS_S"
  case "$AS_W$AS_S" in *WRITABLE*|'') die tamper "protected configuration or verification authority is writable by a worker or the service" ;; esac
  # every target refused with an errno by both identities: a probe that did not run cannot pass (QE4 F4a)
  /usr/bin/python3 -I -c 'import json, sys
want = set(sys.argv[3:])
for label, text in (("worker uid", sys.argv[1]), ("service identity", sys.argv[2])):
    try:
        d = json.loads(text)
    except ValueError:
        raise SystemExit("%s: the probe did not run: %r" % (label, text[:200]))
    bad = sorted(p for p in want if not str(d.get(p, "")).startswith("errno:"))
    if bad or set(d) != want:
        raise SystemExit("%s: not refused with an errno for %s" % (label, bad or sorted(set(d) ^ want)))' "$AS_W" "$AS_S" "${TARGETS[@]}" \
    || die tamper "a host write probe did not run or did not refuse every target (lines above)"
  ev tamper PASS "protected configuration (deployment, adapters, catalogue, operators, A1 records) and verification authority (gate closure, verifier definition, adapter code) refuse writes from the worker's host uid and the service identity"
  client cancel "$RUN" > /dev/null 2>&1 || true
  wait_closed tamper "$RUN" 900
  [ "$(protected_hashes)" = "$H0" ] || die tamper "a protected file changed during the run"
  fn verify > "$G1/work/verify-tamper.json" || die tamper "verify: $(head -c 400 "$G1/work/verify-tamper.json")"
  ev tamper PASS "protected files unchanged across the run (one digest over /etc/wellforge, the release and the interpreter); verify clean"
  mark tamper
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
wiring)
  need run; load_node
  skip_if_done wiring
  # each missing or wrong piece: the service still comes up (ready), the piece is refused in status.json and doctor with
  # its action, a submit is refused with its code; then restored and doctor is ok again
  set_adapters 0 yes allowed; restart_ready wiring
  expect_cap() {   # SCEN CAPABILITY STATE-PREFIX: status.json, then the doctor row with its action
    local c; c="$(cap "$2")"
    case "$c" in "$3"*) ev "$1" PASS "status.json capabilities.$2 = $c" ;; *) die "$1" "status.json capabilities.$2 = $c, expected $3" ;; esac
    local row; row="$(doctor_rows | grep "^capability:$2|" || true)"
    case "$row" in "capability:$2|fail|"*) ev "$1" PASS "doctor: $row" ;; *) die "$1" "doctor capability:$2 is not a failure with its action: $row" ;; esac
    [ -n "$(printf '%s' "$row" | cut -d'|' -f5)" ] || die "$1" "doctor capability:$2 carries no action"
  }
  restored() {
    restart_ready "$1"
    doctor_rows > "$G1/work/doctor-$1.txt" || true
    head -1 "$G1/work/doctor-$1.txt" | grep -qx 'ok=True' || die "$1" "doctor not ok after the restore: $(grep '|fail|' "$G1/work/doctor-$1.txt" | tr '\n' ' ')"
    ev "$1" PASS "restored: doctor ok, every capability ok"
  }
  BASE="$(mkrepo wiring)"; F="$(mkreq wiring "$G1/req/repo-wiring" "$BASE" "$EGRESS_ENV")"
  # a. no adapters.json
  mv /etc/wellforge/adapters.json "$G1/work/adapters.json.away"; restart_ready W-a
  expect_cap W-a adapters "refused:not_configured"; submit_refused W-a "$F" harness_unavailable
  mv "$G1/work/adapters.json.away" /etc/wellforge/adapters.json; restored W-a
  # b. the synthetic adapter named on a node that is not an acceptance install (deployment.json without the profile:
  #    what a reinstall without --acceptance-profile writes; emulated by root, then the exact bytes restored)
  cp -p /etc/wellforge/deployment.json "$G1/work/deployment.json.keep"
  /usr/bin/python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); d.pop("execution_profile", None); open(sys.argv[1],"w").write(json.dumps(d, indent=1, sort_keys=True) + "\n")' /etc/wellforge/deployment.json
  restart_ready W-b
  expect_cap W-b adapters "refused:adapter_refused"; submit_refused W-b "$F" harness_unavailable
  grep -q -- "--acceptance-profile" "$G1/work/submit-W-b.json" && ev W-b PASS "the refusal names the fix (--acceptance-profile synthetic)"
  cp -p "$G1/work/deployment.json.keep" /etc/wellforge/deployment.json; restored W-b
  # c. the test double named in a hand-written adapters.json (adapters set refuses it: phase catalogue)
  cp -p /etc/wellforge/adapters.json "$G1/work/adapters.json.keep"
  printf '{"schema":"wellforge-node-adapters/1","adapters":{"fake":{"kind":"fake"}}}\n' > /etc/wellforge/adapters.json
  restart_ready W-c
  expect_cap W-c adapters "refused:test_double"; submit_refused W-c "$F" harness_unavailable
  cp -p "$G1/work/adapters.json.keep" /etc/wellforge/adapters.json; restored W-c
  # d. a missing image registration: the history verifier's, then the worker's provenance record
  for k in hv:history-verifier:"$HID" wk:worker:"$WID"; do
    tag="${k%%:*}"; rest="${k#*:}"; capn="${rest%%:*}"; id="${rest#*:}"
    R="/var/lib/wellforge/state/images/sha256-${id#sha256:}.json"
    [ -f "$R" ] || die "W-$tag" "no provenance record at $R"
    mv "$R" "$G1/work/record-$tag.away"; restart_ready "W-$tag"
    expect_cap "W-$tag" "$capn" "refused:"
    if [ "$tag" = hv ]; then submit_refused "W-$tag" "$F" verification_unavailable; else submit_refused "W-$tag" "$F" ""; fi
    mv "$G1/work/record-$tag.away" "$R"; restored "W-$tag"
  done
  fn verify > "$G1/work/verify-wiring.json" || die wiring "verify after the restores: $(head -c 400 "$G1/work/verify-wiring.json")"
  ev wiring PASS "verify clean after every restore"
  mark wiring
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
k7)
  need register; load_node
  skip_if_done k7
  k7_search K7
  ev K7 INFO "searched after the run phases: the node's daemon data root (image layers, removed containers), the attempt logs, egress.log and results under /var/lib/wellforge"
  mark k7
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
final)
  need register; load_node
  /usr/bin/python3 -I "$HELPER" a20 --uid "$WF_UID" --gid "$WF_GID" | tee -a "$EVF" || die A20 "independent reader at the end"
  doctor_rows > "$G1/work/doctor-final.txt" || true
  ev 3 OBSERVED "doctor at the end: $(head -1 "$G1/work/doctor-final.txt"); runtime_identity $(grep '^runtime_identity|' "$G1/work/doctor-final.txt" | cut -d'|' -f2); egress $(grep '^egress|' "$G1/work/doctor-final.txt" | cut -d'|' -f2)"
  LEFT="$(left_wf)"
  CJ="$(canary_judge)" || die 5.7 "the runtime's canaries are not proven by their provenance: $(printf '%s' "$CJ" | head -c 600)"
  ev 5.7 PASS "the registered runtime's daemon-epoch canaries by provenance: one running, the record's current; $(printf '%s' "$CJ" | /usr/bin/python3 -I -c 'import json,sys; d=json.load(sys.stdin); print("%d earlier ones exited, each journaled by this runtime; unproven none" % len(d["historical"]))')"
  NETS="$(wfdocker network ls --format '{{.Name}}' | grep -E '^wf-' | tr '\n' ' ' || true)"
  VOLS="$(wfdocker volume ls --format '{{.Name}}' | grep -E '^wf-(egv|ws|in|out)' | tr '\n' ' ' || true)"
  PROBES=$(( $(wfdocker ps -aq --filter label=wf.g1 | wc -l) + $(wfdocker ps -aq --filter label=wf.t14 | wc -l) ))
  if [ -z "$LEFT$NETS$VOLS" ] && [ "$PROBES" = 0 ]; then ev 5.7 PASS "nothing of an attempt or a suite is left on the node's daemon (no wf-egr/wf-fwd/wf-sbx/wf-egv container, wf-* bridge or volume)"
  else die 5.7 "left on the node daemon: containers [$LEFT] networks [$NETS] volumes [$VOLS] probes $PROBES"; fi
  ev final OBSERVED "node daemon images: $(wfdocker image ls --digests --format '{{.ID}}' | sort -u | tr '\n' ' ')"
  mark final
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
revoke)
  need final k7 run; load_node
  skip_if_done revoke
  # K8: the credential removed. The service STAYS UP (track A: only the attempts that need it are refused), says why in
  # status, doctor and the log, refuses a new authorized attempt credential_unavailable, and still runs a credential-free run
  fn credential remove "$SLOT" > "$G1/work/cred-rm.json" || die K8 "credential remove: $(head -c 300 "$G1/work/cred-rm.json")"
  [ "$(fn credential status "$SLOT" | jq_py result.state)" = absent ] || die K8 "status is not absent after remove"
  ev K8 PASS "credential remove $SLOT: status absent"
  restart_ready K8
  ev K8 PASS "the service restarted without the slot and is ready: $(systemctl show wellforge-node.service -p ActiveState,SubState,NRestarts | tr '\n' ' ')"
  case "$(cap credentials)" in refused:credential_unavailable*) ev K8 PASS "status.json capabilities.credentials = $(cap credentials)" ;;
    *) die K8 "status.json capabilities.credentials = $(cap credentials), expected refused:credential_unavailable" ;; esac
  ROW="$(doctor_rows | grep '^credentials|' || true)"     # doctor's own credentials check names the missing slot (capability rows are built without the vault)
  case "$ROW" in *credential_unavailable*"credential set"*) ev K8 PASS "doctor: $ROW" ;; *) die K8 "doctor capability:credentials: $ROW" ;; esac
  client ping > "$G1/work/ping-k8.json" 2>&1 && client list > "$G1/work/list-k8.json" 2>&1 || die K8 "the gateway does not serve without the credential"
  ev K8 PASS "the gateway serves (ping, list) without the credential"
  X="$(authorized_run k8-refused 1)"; RUN="${X%% *}"; RD="${X##* }"
  wait_closed K8 "$RUN" 1500
  facts "$RUN" "$G1/work/facts-k8.json" || die K8 "facts"
  judge K8 credential-refused "$G1/work/facts-k8.json" --digest "$RD" || die K8 "the new authorized attempt (lines above)"
  ev K8 OBSERVED "authorization records: $(for f in /etc/wellforge/attempt-authorizations/*.json; do [ -e "$f" ] && /usr/bin/python3 -I -c 'import json,sys,time; r=json.load(open(sys.argv[1])); print(r["record_id"][:8], r["procedure"], r["attempt_seq"], "expired" if r["expires_at"] < time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) else "not yet expired")' "$f"; done | tr '\n' ' ' | cut -c1-1500)"
  # a credential-free run (no probe, network none, no A1 record) is still accepted
  set_adapters 0 no; restart_ready K8
  BASE="$(mkrepo k8-free)"; F="$(mkreq k8-free "$G1/req/repo-k8-free" "$BASE" "$NONE_ENV")"
  RUN="$(submit K8 "$F")"
  wait_closed K8 "$RUN" 1500
  facts "$RUN" "$G1/work/facts-k8-free.json" || die K8 "facts"
  judge K8 credential-free "$G1/work/facts-k8-free.json" --hv-image "$HID" || die K8 "the credential-free run (lines above)"
  # restored: a fresh synthetic value (CSPRNG, stdin only, never printed), the adapters bound to its digest, doctor ok
  V="wf008c-synthetic-$(head -c 32 /dev/urandom | base64 -w0 | tr '+/' '-_' | tr -d '=')"
  printf '%s' "$V" | sha256sum | cut -c1-64 > "$G1/evidence/k-expected.sha256"
  printf '%s' "$V" | fn credential set "$SLOT" > "$G1/work/cred-set-2.json" || { unset V; die K8 "credential set (restore)"; }
  unset V
  set_adapters 0 yes allowed; restart_ready K8
  doctor_rows > "$G1/work/doctor-k8.txt" || true
  head -1 "$G1/work/doctor-k8.txt" | grep -qx 'ok=True' || die K8 "doctor not ok after the restore: $(grep '|fail|' "$G1/work/doctor-k8.txt" | tr '\n' ' ')"
  ev K8 PASS "restored: a new synthetic value set on stdin, doctor ok, every capability ok"
  [ -z "$(left_wf)" ] || die K8 "containers left on the node daemon"
  mark revoke
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
# G2/D7 (integration.md §3). Never in CI; never outside a g2 window; never a retry after a paid dispatch.
d7key)
  [ "$G2W" = 1 ] && [ "$CI_MODE" = 0 ] || { echo "refusing: the provider key is set only in a G2 guest window" >&2; exit 2; }
  need images; load_node
  skip_if_done d7key
  if [ "$WMODE" = g2r ]; then
    # the rehearsal's key: synthetic, generated here, of the provider's format, valid nowhere; the same stdin path into
    # the vault as the operator's key, never printed, logged, put in argv or a file. d7n5 searches for it afterwards.
    K="sk-ant-api03-wf008c-rehearsal-$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
    printf '%s' "$K" | fn credential set "$KSLOT" > "$G1/work/cred-set-d7.json" || { unset K; die D7-1 "credential set: $(head -c 300 "$G1/work/cred-set-d7.json")"; }
    unset K
    [ "$(fn credential status "$KSLOT" | jq_py result.state)" = present ] || die D7-1 "credential status is not present"
    ev D7-1 PASS "rehearsal, element 1: a SYNTHETIC provider-format key (valid nowhere) set as guest root on stdin (never argv or a file); status present; $(stat -c '%n %a %U:%G' "/etc/wellforge/credentials/$KSLOT.cred")"
    mark d7key
    exit 0
  fi
  [ -t 0 ] || { echo "refusing: the operator step needs a terminal (g1-host.sh operator)" >&2; exit 2; }
  cat >&2 <<'EOF'

  ==============================  OPERATOR STEP (G2/D7 key)  ==============================
  Paste the Anthropic API key of the dedicated D7 workspace and press Enter. It is read
  without echo, sent only on stdin to `forge-node credential set ANTHROPIC_API_KEY`
  (systemd-creds, encrypted at rest) and dropped. It is never stored elsewhere, logged,
  printed or put in a command line. Revoke it at the console only when asked (d7revoke).
  =========================================================================================
EOF
  read -r -s -p "  Anthropic API key (no echo): " K; echo >&2
  if [ -z "$K" ] || [[ "$K" =~ [[:space:]] ]] || [[ "$K" != sk-ant-* ]]; then unset K; die D7-1 "empty, malformed or not an Anthropic API key (not shown)"; fi
  printf '%s' "$K" | fn credential set "$KSLOT" > "$G1/work/cred-set-d7.json" || { unset K; die D7-1 "credential set: $(head -c 300 "$G1/work/cred-set-d7.json")"; }
  unset K
  [ "$(fn credential status "$KSLOT" | jq_py result.state)" = present ] || die D7-1 "credential status is not present"
  ev D7-1 PASS "element 1: the provider key set as guest root from the console on stdin (no echo, never argv or a file); status present; $(stat -c '%n %a %U:%G' "/etc/wellforge/credentials/$KSLOT.cred")"
  mark d7key
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
d7config)
  [ "$G2W" = 1 ] || die D7 "a G2 phase outside a g2 window"
  need register harness d7key; load_node
  skip_if_done d7config
  printf '{"schema":"wellforge-node-adapters/1","adapters":{"claude-code":{"kind":"claude-code","model":"%s","bare":false,"credential_slot":"%s","timeout_s":900,"max_turns":{"native-execute":%d,"native-review":%d},"max_output_tokens":%d}}}\n' \
    "$D7_MODEL" "$KSLOT" "$D7_TURNS_EXECUTE" "$D7_TURNS_REVIEW" "$D7_OUTPUT_CAP" | fn adapters set > "$G1/work/adapters-d7.json" \
    || die D7 "adapters set: $(head -c 400 "$G1/work/adapters-d7.json")"
  restart_ready D7
  CAPS="$(status_json | jq_py capabilities)"
  /usr/bin/python3 -I -c 'import json,sys; c=json.loads(sys.argv[1]); sys.exit(0 if c and all(v == "ok" for v in c.values()) else 1)' "$CAPS" \
    || die D7 "status.json capabilities are not all ok with the claude-code adapter: $CAPS"
  doctor_rows > "$G1/work/doctor-d7.txt" || true
  head -1 "$G1/work/doctor-d7.txt" | grep -qx 'ok=True' || die D7 "doctor is not ok: $(grep '|fail|' "$G1/work/doctor-d7.txt" | tr '\n' ' ')"
  ev D7-4 PASS "adapters.json: claude-code only, model $D7_MODEL (no fallback), max turns execute $D7_TURNS_EXECUTE review $D7_TURNS_REVIEW, $D7_OUTPUT_CAP output tokens, slot $KSLOT; every capability ok: $CAPS"
  mark d7config
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
d7n3)
  [ "$G2W" = 1 ] || die D7 "a G2 phase outside a g2 window"
  need d7config; load_node
  skip_if_done d7n3
  X="$(d7_request n3b)"; F="${X%% *}"     # n3b: the first N3 (fixture hello.txt, refused at prepare) keeps repo-d7-n3
  RUN="$(submit N3 "$F")"
  wait_closed N3 "$RUN" 1500
  facts "$RUN" "$G1/work/facts-d7n3.json" || die N3 "facts"
  judge N3 d7-unauthorized "$G1/work/facts-d7n3.json" || die N3 "the unauthorized D7 request (lines above)"
  [ -z "$(left_wf)" ] || die N3 "containers left on the node daemon"
  mark d7n3
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
d7run)
  [ "$G2W" = 1 ] || die D7 "a G2 phase outside a g2 window"
  need d7n3; load_node
  # never twice: a paid dispatch is not retried (§3 P2); a half-done phase refuses instead of submitting again
  skip_if_done d7run
  if [ "$WMODE" = g2r ] && [ -e "$G1/state/d7run.submitted" ]; then
    # the rehearsal only (§7.64.7): the RECORDED run judged again after a judge correction; never a second dispatch. The
    # request file, its digest, the fixture base and the run id are the ones of that submit.
    F="$G1/req/d7-p1.json"; [ -s "$F" ] || die D7 "rehearsal re-judge: no recorded request"
    BASE="$(jq_py base < "$F")"; RD="$(rdigest "$F")"; RUN="${RUN_D7:-}"
    [[ "$RD" =~ ^[0-9a-f]{64}$ ]] && [ -n "$RUN" ] || die D7 "rehearsal re-judge: digest $RD, run '$RUN'"
    ev D7 OBSERVED "rehearsal: re-judging the recorded run $RUN (submitted $(cat "$G1/state/d7run.submitted")); no second dispatch"
  else
  [ ! -e "$G1/state/d7run.submitted" ] || die D7 "a D7 run was already submitted ($(cat "$G1/state/d7run.submitted")): no second paid run; P2 is an operator decision"
  X="$(d7_request p1)"; F="${X%% *}"; BASE="${X##* }"; RD="$(rdigest "$F")"
  [[ "$RD" =~ ^[0-9a-f]{64}$ ]] || die D7 "request digest: $RD"
  for p in native-execute native-review; do
    fn authorize-attempt --request-digest "$RD" --procedure "$p" --attempt-seq 1 --profile "$D7_PROFILE" --worker-image "$DID" \
      --enforcement-image "$EID" --grant "$KSLOT=$KSLOT" --ttl-s 3600 > "$G1/work/a1-d7-$p.json" \
      || die D7-2 "authorize-attempt $p: $(head -c 400 "$G1/work/a1-d7-$p.json")"
    ev D7-2 PASS "A1 for $p: record $(jq_py record.record_id < "$G1/work/a1-d7-$p.json"), profile $D7_PROFILE, worker = the derived harness Id, grant $KSLOT, expires $(jq_py record.expires_at < "$G1/work/a1-d7-$p.json")"
  done
  date -u +%Y-%m-%dT%H:%M:%SZ > "$G1/state/d7run.submitted"
  RUN="$(submit D7 "$F")"
  printf 'RUN_D7=%s\n' "$RUN" >> "$G1/state/node.env"
  fi
  wait_closed D7 "$RUN" 3000
  facts "$RUN" "$G1/work/facts-d7.json" || die D7 "facts: $(head -c 400 "$G1/work/facts-d7.json")"
  D7OK=0
  if [ "$WMODE" = g2r ]; then
    # the rehearsal: the same judge on the real facts, through mode d7-rehearsal (its plumbing elements must pass, element 3
    # must FAIL: no provider traffic, so no D7 pass), then the literal N1 judge of n1c on the run's attempts
    judge D7 d7-rehearsal "$G1/work/facts-d7.json" --digest "$RD" --hv-image "$HID" --slot "$KSLOT" --host "$D7_HOST" --model "$D7_MODEL" \
      --max-turns-execute "$D7_TURNS_EXECUTE" --max-turns-review "$D7_TURNS_REVIEW" --max-cost "$D7_MAX_COST" || D7OK=1
    xatt "$RUN" "$G1/work/xatt-d7.json" D7
    njudge D7 judge-n1 --mode cli --facts "$G1/work/facts-d7.json" --xatt "$G1/work/xatt-d7.json" --host "$SHOST" || D7OK=1
  else
  judge D7 d7 "$G1/work/facts-d7.json" --digest "$RD" --hv-image "$HID" --slot "$KSLOT" --host api.anthropic.com --model "$D7_MODEL" \
    --max-turns-execute "$D7_TURNS_EXECUTE" --max-turns-review "$D7_TURNS_REVIEW" --max-cost "$D7_MAX_COST" || D7OK=1
  fi
  # the independent fixture criterion (§3), from the run repository on the node and the runner's recorded revision provenance
  # (§7.34: implementation = execute's recorded input..output; the runner's prepare commit is attributed, not excluded by name),
  # never from a worker or gate output. (§7.32: the shell check this replaces called an undefined helper, so its "not a
  # descendant" was a command-not-found.)
  FXOUT="$(cd / && /usr/bin/python3 -I "$NR" fixture "$G1/work/facts-d7.json" \
    --git-dir /var/lib/wellforge/state/repo.git --base "$BASE" --path docs/hello.txt --content-hex 68690a 2>&1)" || true
  while IFS='|' read -r r t; do [ -n "$t" ] && ev D7 OBSERVED "TASK RESULT (not D7): fixture $r: $t"; done <<< "$FXOUT"
  [ "$WMODE" = g2r ] || ev D7 OBSERVED "provider usage: compare with the console of the dedicated workspace before d7revoke (stop condition: over USD $D7_MAX_COST for the run or USD 5 in total)"
  [ -z "$(left_wf)" ] || die D7-6 "containers of the D7 run are left on the node daemon"
  ev D7-6 PASS "element 6: nothing of the run is left on the node daemon"
  [ "$D7OK" = 0 ] || die D7 "a D7 element or stop condition failed (lines above): STOP, no further paid call"
  [ "$WMODE" != g2r ] || ev D7 PASS "rehearsal: the paid run's driver steps ran on the real facts; the d7 judge refused the run on element 3 as it must without provider traffic; no byte reached the provider (NOT a D7 pass)"
  mark d7run
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
d7n5)
  [ "$G2W" = 1 ] || die D7 "a G2 phase outside a g2 window"
  need d7run; load_node
  skip_if_done d7n5
  CF="/etc/wellforge/credentials/$KSLOT.cred"
  systemd-creds decrypt --name="wellforge_$KSLOT.cred" "$CF" - 2>/dev/null | /usr/bin/python3 -I "$HELPER" leaks --label provider-key --journal --proc \
    /var/lib/wellforge /etc/wellforge /run/wellforge "/run/user/$WF_UID" /var/log /tmp /var/tmp /root /home /opt/wellforge "$G1" /opt/wf-g1 \
    | tee -a "$EVF" || die N5 "the provider key (or an aligned encoding) was found: STOP"
  ev N5 INFO "searched: the node's state, store, attempt logs, egress.log and results, the daemon data root (layers, removed containers), journald, every process's argv and environment"
  mark d7n5
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
d7revoke)
  [ "$G2W" = 1 ] && [ "$CI_MODE" = 0 ] || { echo "refusing: a G2 guest window only" >&2; exit 2; }
  need d7key; load_node
  skip_if_done d7revoke
  CF="/etc/wellforge/credentials/$KSLOT.cred"
  if [ "$WMODE" = g2r ]; then
    # the rehearsal: no operator and no provider. Steps 1 (console revocation) and 4 (the 401 check, a request to the
    # provider) are the paid window's; steps 2, 3, 5 and 6 run below exactly as there.
    ev D7-R OBSERVED "rehearsal: steps 1 and 4 (the console revocation and its 401 check, which contacts the provider) run only in the paid G2 window"
  else
  [ -t 0 ] || { echo "refusing: the operator confirms the revocation at a terminal (g1-host.sh d7revoke)" >&2; exit 2; }
  read -r -p "  Revoke the key at the Anthropic console now, then type REVOKED: " A
  [ "$A" = REVOKED ] || die D7-R "the operator did not confirm the revocation"
  ev D7-R INFO "step 1: the operator revoked the key at the provider ($(date -u +%Y-%m-%dT%H:%M:%SZ))"
  # step 4 before 2: the vault holds the only copy, so the 401 check reads it (stdin) before it is removed. Not billed.
  CODE=""
  for i in 1 2 3 4 5 6 7 8 9 10; do
    CODE="$(systemd-creds decrypt --name="wellforge_$KSLOT.cred" "$CF" - 2>/dev/null | /usr/bin/python3 -I -c 'import sys, urllib.request, urllib.error
k = sys.stdin.read()
r = urllib.request.Request("https://api.anthropic.com/v1/models", headers={"x-api-key": k, "anthropic-version": "2023-06-01"})
del k
try:
    print(urllib.request.urlopen(r, timeout=20).status)
except urllib.error.HTTPError as e:
    print(e.code)
except Exception as e:
    print("error:" + type(e).__name__)')"
    [ "$CODE" = 401 ] && break; sleep 30
  done
  [ "$CODE" = 401 ] || die D7-R "a request with the revoked key returned $CODE, not 401: the key may still be valid, revoke it at the console"
  ev D7-R PASS "step 4: a request with the revoked key returns 401 (models list, not billed)"
  fi
  fn credential remove "$KSLOT" > "$G1/work/cred-rm-d7.json" || die D7-R "credential remove: $(head -c 300 "$G1/work/cred-rm-d7.json")"
  [ "$(fn credential status "$KSLOT" | jq_py result.state)" = absent ] || die D7-R "status is not absent after remove"
  ev D7-R PASS "step 2: credential remove $KSLOT: status absent; $( [ -e "$CF" ] && echo "the .cred file remains" || echo "the .cred file is gone")"
  restart_ready D7-R
  case "$(cap credentials)" in refused:credential_unavailable*) ev D7-R PASS "step 3: restarted, ready; capabilities.credentials = $(cap credentials)" ;;
    *) die D7-R "capabilities.credentials = $(cap credentials), expected refused:credential_unavailable" ;; esac
  ev D7-R OBSERVED "step 5, A1 records: $(for f in /etc/wellforge/attempt-authorizations/*.json; do [ -e "$f" ] && /usr/bin/python3 -I -c 'import json,sys; r=json.load(open(sys.argv[1])); print(r["record_id"][:8], r["procedure"], "expires", r["expires_at"])' "$f"; done | tr '\n' ';') (consumed in the store; they expire, and the guest is destroyed)"
  [ -z "$(left_wf)" ] || die D7-R "containers left on the node daemon"
  ev D7-R PASS "step 6: nothing left on the node daemon; the guest is destroyed next (step 7)"
  mark d7revoke
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
repro)
  # DIAGNOSTIC (round 8; not acceptance evidence): one fresh authorized synthetic native run through the installed gateway,
  # re-runnable on the same guest. Each invocation builds a new target repository and request (a new request id, so a new
  # digest) and writes NEW A1 records for it: a consumed record is never reused. The adapters are reset to an immediate
  # turn first. Judged as phase run; its diagnostics (evidence/diag/repro<N>-<run>) are collected whatever the outcome.
  need register a1; load_node
  N=$(( $(cat "$G1/state/repro.count" 2>/dev/null || echo 0) + 1 )); printf '%s\n' "$N" > "$G1/state/repro.count"
  PHASE="repro$N"
  set_adapters 0 yes allowed; restart_ready "$PHASE"
  client ping > "$G1/work/ping-$PHASE.json" 2>&1 || die "$PHASE" "gateway ping as the operator: $(head -c 300 "$G1/work/ping-$PHASE.json")"
  X="$(authorized_run "$PHASE" 1)"; RUN="${X%% *}"; RD="${X##* }"
  ev "$PHASE" INFO "reproduction $N: run $RUN, request digest ${RD:0:12}, fresh A1 records (native-execute #1, native-review #1), release $RID, sha $(cat "$G1/state/sha" 2>/dev/null || echo ci)"
  wait_closed "$PHASE" "$RUN" 1800
  facts "$RUN" "$G1/work/facts-$PHASE.json" || die "$PHASE" "facts: $(head -c 400 "$G1/work/facts-$PHASE.json")"
  judge "$PHASE" accepted "$G1/work/facts-$PHASE.json" --digest "$RD" --hv-image "$HID" --slot "$SLOT" --host "$SHOST" \
    || die "$PHASE" "reproduction $N did not close accepted with every assertion (lines above; evidence/diag/$PHASE-$RUN)"
  [ -z "$(left_wf)" ] || die "$PHASE" "containers of the run are left on the node daemon"
  ev "$PHASE" PASS "reproduction $N closed accepted (submit, prepare, execute, verify, review, close); nothing left on the node daemon"
  diag_phase
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
d7rehearse)
  # REHEARSAL (§7.35 part a; operator decision 2026-12-17; not acceptance evidence, not a D7 pass): D7's fixture
  # repository and request shape (docs/hello.txt, max_attempts 1, no remediation, the 300 s / 30 min budgets) through the
  # installed node with the SHIPPED synthetic adapter instead of Claude Code: the real gateway, scheduler, A1 records, the
  # synthetic credential's grant, controlled egress, the native gates, the trusted history verifier, close and cleanup.
  # Round 11 on the node: the depth the scheduler gave each attempt (review = base..input + 1) and the fixture judged by the
  # runner's recorded provenance. Parallel tool calls need the real CLI: wf008c-d7-rehearsal-cli.py (part b). Re-runnable:
  # every invocation builds a new repository, request and digest and writes NEW A1 records.
  need register a1; load_node
  N=$(( $(cat "$G1/state/d7r.count" 2>/dev/null || echo 0) + 1 )); printf '%s\n' "$N" > "$G1/state/d7r.count"
  PHASE="d7r$N"
  set_adapters 0 yes allowed docs/hello.txt '"hi\n"'; restart_ready "$PHASE"
  X="$(d7_request "r$N")"; F0="${X%% *}"; BASE="${X##* }"; F="$G1/req/d7r-$N.json"
  # the same request, naming the synthetic adapter and the synthetic runs' controlled-egress profile
  /usr/bin/python3 -I - "$F0" "$F" "$SYN" "$SPROFILE" "$N" <<'EOF'
import json, os, sys
r = json.load(open(sys.argv[1]))
r["request_id"] = "d7r-%s-%s" % (sys.argv[5], os.urandom(4).hex())
r["harness"] = {"adapter": sys.argv[3]}
r["envelope"]["egress_profile"] = sys.argv[4]
with open(sys.argv[2], "w") as f:
    json.dump(r, f)
EOF
  chmod 0644 "$F"
  ev "$PHASE" OBSERVED "request: $(/usr/bin/python3 -I -c 'import json,sys; r=json.load(open(sys.argv[1])); e=r["envelope"]; print("adapter", r["harness"]["adapter"], "profile", e.get("egress_profile"), "budgets", r.get("budgets"), "scope", r["scope"])' "$F")"
  RD="$(rdigest "$F")"; [[ "$RD" =~ ^[0-9a-f]{64}$ ]] || die "$PHASE" "request digest: $RD"
  authorize "$PHASE" "$RD" native-execute 1; authorize "$PHASE" "$RD" native-review 1
  RUN="$(submit "$PHASE" "$F")"
  wait_closed "$PHASE" "$RUN" 1800
  facts "$RUN" "$G1/work/facts-$PHASE.json" || die "$PHASE" "facts: $(head -c 400 "$G1/work/facts-$PHASE.json")"
  RC=0
  judge "$PHASE" accepted "$G1/work/facts-$PHASE.json" --digest "$RD" --hv-image "$HID" --slot "$SLOT" --host "$SHOST" || RC=1
  OUT="$(cd / && /usr/bin/python3 -I "$NR" depths "$G1/work/facts-$PHASE.json" --state /var/lib/wellforge/state \
    --git-dir /var/lib/wellforge/state/repo.git --base "$BASE" 2>&1)" || RC=1
  while IFS='|' read -r r t; do [ -n "$t" ] && ev "$PHASE" "$r" "round 11, review ancestry: $t"; done <<< "$OUT"
  OUT="$(cd / && /usr/bin/python3 -I "$NR" fixture "$G1/work/facts-$PHASE.json" --git-dir /var/lib/wellforge/state/repo.git \
    --base "$BASE" --path docs/hello.txt --content-hex 68690a 2>&1)" || RC=1
  while IFS='|' read -r r t; do [ -n "$t" ] && ev "$PHASE" "$([ "$r" = RESULT ] && echo OBSERVED || echo "$r")" "round 11, fixture: $t"; done <<< "$OUT"
  H="$(jq_py head < "$G1/work/facts-$PHASE.json" 2>/dev/null || true)"
  ev "$PHASE" OBSERVED "round 11 control: base..head lists $(rogit --git-dir=/var/lib/wellforge/state/repo.git diff --name-status "$BASE" "$H" 2>&1 | tr '\n\t' '; ' | head -c 200) (the runner's spec change included)"
  [ -z "$(left_wf)" ] || { RC=1; ev "$PHASE" FAIL "containers of the run are left on the node daemon"; }
  diag_phase
  [ "$RC" = 0 ] || die "$PHASE" "the installed-node rehearsal failed (lines above; evidence/diag/$PHASE-$RUN)"
  ev "$PHASE" PASS "rehearsal $N: closed accepted through review, the trusted history verifier and close; review ancestry and fixture provenance as round 11 requires; nothing left on the node daemon"
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
redeploy)
  # DIAGNOSTIC (round 8): a controlled, verified redeployment of a NEW candidate over this node, never an in-place edit of
  # a protected file. `g1-host.sh redeploy` stages and pushes the new sha first (sha256-checked). The store must be
  # quiescent (no open run). The bundle is staged from the pushed sha and installed by the product's own plan + install
  # (its reinstall path, the same printed provisioning lines), the runtime registered with the same pinned worker Id, the
  # service restarted and ready, doctor ok, verify clean, the A20 reader, nothing left on the daemon; the old and new
  # release, bundle digest and sha are recorded in state/redeploys and in every later diagnostic's provenance.
  need register; load_node
  OLDREL="$RID"; OLDD="$DIGEST"; NEWSHA="$(cat "$G1/state/sha")"
  REDEPLOY_FAILCLOSED=no
  if ! client list > "$G1/work/list-redeploy.json" 2>&1; then
    # §7.60: a node that failed closed has no gateway. Only then is quiescence read from the run store itself (root,
    # read-only); any open run still refuses the redeploy.
    # §7.61: likewise a node whose service stopped itself on a refusal (the unit inactive, no gateway, no marker).
    ! systemctl is-active --quiet wellforge-node.service \
      || die redeploy "list: $(head -c 300 "$G1/work/list-redeploy.json")"
    if [ -f /var/lib/wellforge-egress-guard/failed-closed.json ]; then
      REDEPLOY_FAILCLOSED=yes
    else
      ev redeploy OBSERVED "the node service is stopped without a fail-closed marker (last status: $(/usr/bin/python3 -I -c 'import json; d=json.load(open("/run/wellforge/status.json")); print(d.get("phase"), d.get("code"), d.get("reason"))' 2>&1 | head -c 120))"
    fi
    /usr/bin/python3 -I -c 'import json, sqlite3, sys
c = sqlite3.connect("file:/var/lib/wellforge/state/repo.git/wellforge/run-state/runstate.sqlite3?mode=ro", uri=True)
print(json.dumps({"runs": [{"run_id": r, "state": s} for r, s in c.execute("select run_id, state from runs")]}))' \
      > "$G1/work/list-redeploy.json" || die redeploy "the run store could not be read (read-only)"
    ev redeploy OBSERVED "the node is stopped (fail-closed marker: $REDEPLOY_FAILCLOSED): quiescence read from the run store, read-only"
  fi
  OPEN="$(/usr/bin/python3 -I - "$G1/work/list-redeploy.json" <<'EOF'
import json, sys
def walk(o):
    if isinstance(o, dict):
        if "run_id" in o and o.get("state") not in (None, "closed"):
            yield "%s:%s" % (o["run_id"], o.get("state"))
        for v in o.values():
            yield from walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from walk(v)
print(" ".join(sorted(set(walk(json.load(open(sys.argv[1])))))))
EOF
)"
  [ -z "$OPEN" ] || die redeploy "the store is not quiescent, open runs: $OPEN (cancel or reconcile them first)"
  if [ "$REDEPLOY_FAILCLOSED" = yes ]; then   # its daemon is stopped with the user manager: checked after the redeploy
    ev redeploy OBSERVED "the node daemon is stopped (failed closed): the containers left are checked after the redeploy"
  else
    [ -z "$(left_wf)" ] || die redeploy "containers are left on the node daemon: $(left_wf)"
  fi
  ev redeploy INFO "redeploying sha $NEWSHA over release $OLDREL (bundle $OLDD); store quiescent"
  do_stage
  REDEPLOY_FAILCLOSED="$REDEPLOY_FAILCLOSED" do_install redeploy
  load_node
  AUTH="$(cat "$G1/state/authorized-by")"
  /usr/bin/systemd-run --scope --quiet --unit="wf-g1-redeploy-register-$(date +%s)" "$PY" -I -S -B "$FNS" register-runtime --canary-image "$WID" \
    --authorized-by "$AUTH" > "$G1/work/register-redeploy.out" 2> "$G1/work/register-redeploy.err" \
    || { tail -20 "$G1/work/register-redeploy.err"; die redeploy "register-runtime after the redeploy"; }
  restart_ready redeploy
  doctor_rows > "$G1/work/doctor-redeploy.txt" || true
  head -1 "$G1/work/doctor-redeploy.txt" | grep -qx 'ok=True' || die redeploy "doctor is not ok after the redeploy: $(grep -v '|ok|' "$G1/work/doctor-redeploy.txt" | tr '\n' ' ' | head -c 1500)"
  fn verify > "$G1/work/verify-redeploy.json" || die redeploy "verify: $(head -c 600 "$G1/work/verify-redeploy.json")"
  /usr/bin/python3 -I "$HELPER" a20 --uid "$WF_UID" --gid "$WF_GID" | tee -a "$EVF" || die redeploy "independent reader (A20)"
  [ -z "$(left_wf)" ] || die redeploy "containers are left on the node daemon after the redeploy"
  printf '%s sha %s release %s -> %s bundle %s -> %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$NEWSHA" "$OLDREL" "$RID" "$OLDD" "$DIGEST" >> "$G1/state/redeploys"
  ev redeploy PASS "redeployed: sha $NEWSHA, release $OLDREL -> $RID, bundle ${OLDD:0:12} -> ${DIGEST:0:12}; register-runtime (worker Id $WID), service ready, doctor ok, verify clean, A20, nothing left"
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
wrapup)
  # DIAGNOSTIC teardown (round 8 cleanup): every open run is cancelled by the operator through the gateway and waited
  # for; then every run any phase submitted is read back (diag) and its unreconciled obligations reported. Runs before
  # collect + destroy, whatever state the guest is in; it never fails the teardown.
  [ -s "$G1/state/node.env" ] || { ev wrapup INFO "no node installed: nothing to reconcile"; exit 0; }
  load_node
  RH="$(find /var/lib/wellforge/state -xdev -user root -print -quit 2>/dev/null)"
  if [ -z "$RH" ]; then ev wrapup PASS "no root-owned file in the service's state tree"; else ev wrapup FAIL "a root-owned file in the service's state tree: $RH"; fi
  [ ! -e "$G1/state/a20-quiesce.failed" ] || ev wrapup FAIL "an A20 quiesce failed during the window (state/a20-quiesce.failed)"
  if [ -e "$G1/state/a20-paused" ]; then a20q_resume || true; ev wrapup FAIL "a pause was still recorded (state/a20-paused): resumed now"; fi
  if client list > "$G1/work/list-wrapup.json" 2>&1; then
    for r in $(/usr/bin/python3 -I -c 'import json,sys
def walk(o):
    if isinstance(o, dict):
        if "run_id" in o and o.get("state") not in (None, "closed"): yield o["run_id"]
        for v in o.values(): yield from walk(v)
    elif isinstance(o, list):
        for v in o: yield from walk(v)
print(" ".join(sorted(set(walk(json.load(open(sys.argv[1])))))))' "$G1/work/list-wrapup.json"); do
      record_run "$r"
      client cancel "$r" > "$G1/work/cancel-wrapup-$r.json" 2>&1 || true
      ev wrapup OBSERVED "open run $r cancelled by the operator: $(head -c 300 "$G1/work/cancel-wrapup-$r.json" | tr '\n' ' ')"
      for ((i = 0; i < 600; i += 10)); do [ "$(run_state "$r" || true)" = closed ] && break; client reconcile "$r" > /dev/null 2>&1 || true; sleep 10; done
      ev wrapup OBSERVED "run $r: state $(run_state "$r" || echo unreadable)"
    done
  else ev wrapup OBSERVED "the gateway does not answer: $(head -c 300 "$G1/work/list-wrapup.json" | tr '\n' ' ')"; fi
  diag_phase || true
  for f in "$G1"/state/runs-*.list; do
    [ -e "$f" ] || continue
    for r in $(sort -u "$f"); do
      (svcread "$NR" diag --release "$REL" --state /var/lib/wellforge/state "$r") 2>/dev/null \
        | /usr/bin/python3 -I -c 'import json,sys
d=json.load(sys.stdin); s=d.get("summary") or {}
print("%s state=%s result=%s a1_consumed=%s obligations=%s unreconciled=%s" % (s.get("run_id"), s.get("state"), s.get("result"), s.get("a1_consumed"), json.dumps(s.get("obligations"), sort_keys=True), json.dumps(s.get("unreconciled"))))' 2>&1 \
        | while IFS= read -r line; do ev wrapup OBSERVED "reconciliation $(basename "$f" .list): $line"; done
    done
  done
  ev wrapup INFO "left on the node daemon: [$(left_wf)]"
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
summary)
  cat "$EVF"
  line="G1 SUMMARY$(for r in PASS FAIL BLOCKED OBSERVED NOT-RUN INFO; do printf ' %s=%s' "$r" "$(grep -c "^G1-EVIDENCE [^ ]* $r " "$EVF" || true)"; done)"
  echo "$line"; echo "$line" >> "$EVF"
  ;;
*)
  if [ -n "${PHASE:-}" ] && declare -F "phase_${PHASE}" >/dev/null; then
    "phase_${PHASE}"
  else
    sed -n '2,40p' "$0" | sed 's/^# \{0,1\}//'
    exit 2
  fi
  ;;
esac
