#!/usr/bin/env bash
# WF-008C window G1, the macOS host side (integration.md §2.1, §2.3; the ordered procedure is RUNBOOK.md next to this file).
#
# It drives ONE disposable guest under the dedicated LIMA_HOME and touches nothing else on the host: no default ~/.lima, no
# Docker context, no network/firewall/DNS setting, nothing of the paused macOS WellForge installation (only directory
# metadata is listed, for the before/after evidence). The repository enters the guest as a `git archive` of the pinned sha,
# over Lima's SSH channel (stdin), checked by sha256 in
# the guest. No mount, no port forward, no agent forwarding (lima-g1.yaml, pinned by sha256 below).
#
# Usage: G1_SHA=<full sha> [G1_AUTHORIZED_BY='...'] specs/20261211-controlled-egress/g1/g1-host.sh <command>
#   preflight   tool versions, template sha256 + validate, host resources, host-invariant snapshot "before"
#   testimage   SUITES WINDOW: check the CI run (gh), its TEST-IMAGE log line against G1_TEST_IMAGE_SHA256/_ID/_RUN,
#               download and verify the test-image artifact, and keep it for push (§7.64.5)
#   stage       the source archive of G1_SHA (the bundle itself is staged in the guest: a macOS host refuses the Linux one)
#   create      a fresh instance wfg1-<8 hex> from the template; starts the window clock (3 h bound)
#   push        the guest marker, the source archive, the sha and the authorization text (the guest stages the bundle)
#   guest PHASE one g1-guest.sh phase as guest root (see that file); refused once the window clock leaves no reserve
#   pre         create, push and every phase BEFORE the operator step (unattended)
#   operator    THE OPERATOR STEP: an interactive terminal into phase `images` (token typed in the guest, no echo)
#   post        every phase after the operator step, then summary
#   collect     the evidence file, logs and the per-run diagnostics (evidence/diag) into the host state dir (secret-safe:
#               the guest searched each for the synthetic value and token shapes)
#   redeploy    DIAGNOSTIC WINDOW: stage + push a NEW G1_SHA, then the guest's controlled `redeploy` phase (never an
#               in-place edit of the installed release)
#   watchdog    run in the background after create: at the window's end (less the reserve) it runs the guest's `wrapup`
#               (open runs cancelled, reconciliation reported), collect, then destroy - no guest outlives its window
# G1_WINDOW=diagnostic at `create` (operator authorization 2026-12-16, installed-node diagnostic closure): an 8-hour window
# for diagnosis and local synthetic acceptance on ONE guest; diagnostic evidence never substitutes for G1 acceptance evidence.
# G1_WINDOW=g2 at `create` (WF-008C G2/D7, integration.md §3; the operator's "option 1", 2026-12-16): a 3-hour window on a
# fresh guest; the operator step also takes the Anthropic key (a second no-echo prompt in the guest), post runs the D7
# phases, and the watchdog runs as in a diagnostic window.
#   d7revoke    G2 ONLY, interactive: after the operator revoked the key at the console, the guest's revocation sequence
#   destroy     limactl stop, delete --force, remove the dedicated LIMA_HOME only; snapshot "after" and compare
# State (instance name, window clock, tars, logs, evidence): $HOME/wellforge-development/wf008c.lnx7lJ/guest/g1-state.
set -euo pipefail
umask 022

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"
TEMPLATE="$HERE/lima-g1.yaml"
TEMPLATE_SHA256=ce72c2f71320a5e66353b9947716e2c1c363ce0adcdef579ef1cd40018ede7fb
BASE="$HOME/wellforge-development/wf008c.lnx7lJ/guest"
export LIMA_HOME="$BASE/lima"
STATE="$BASE/g1-state"
GUEST_DRIVER=/opt/wf-g1/src/specs/20261211-controlled-egress/g1/g1-guest.sh
WALL_S=28800                 # integration.md §2.3 bound 3 h; the round-13 G1 window: 8 h (operator decisions 2026-12-20, TRACEABILITY.md)
RESERVE_S=1200               # kept for collect + destroy: no new phase starts inside it
OPERATOR_LATEST_S=2700       # the operator step must start within 45 min of create, or the post phases (about 7 h since round 13) cannot fit
# the window kind is fixed at create (window.mode); diagnostic: at most 8 hours (operator authorization 2026-12-16)
WINDOW="$(cat "$STATE/window.mode" 2>/dev/null || printf '%s' "${G1_WINDOW:-acceptance}")"
case "$WINDOW" in
  acceptance) ;;
  diagnostic) WALL_S=28800; OPERATOR_LATEST_S=14400 ;;
  g2) WALL_S=10800; OPERATOR_LATEST_S=4200 ;;   # G2 keeps the 3-hour bound and the 70-minute operator limit
  # the UNPAID G2 rehearsal (operator request 2026-12-26): the paid window's D7 phases with a driver-generated synthetic key
  # and a profile without the provider host; the operator step is the GHCR token only. Never a D7 pass.
  g2r) WALL_S=10800; OPERATOR_LATEST_S=4200 ;;
  # §7.64.5 (operator authorization 2026-12-24): a short suites-only G1 window on the CI-built adapters/worker-image test
  # image; every other G1 check reuses the §7.64.4 window's evidence, subject to independent QE (bundle unchanged)
  suites) WALL_S=10800; OPERATOR_LATEST_S=4200 ;;
  *) printf 'g1-host: REFUSED: G1_WINDOW must be acceptance, diagnostic, g2, g2r or suites\n' >&2; exit 1 ;;
esac
PRE_PHASES=(stage prereq install k1 catalogue predoctor)
POST_PHASES=(register harness loopback suites a1 run k3 k3dual k4n k5d h2 h3 k5c h4 h6 h7i h5r k6 k8x restart cancel enforcement fwdkill exitslice cancelloss resolver net guard nonglobal crash crashrl n1s n1c tamper wiring k7 reboot evidence final revoke summary)
[ "$WINDOW" != g2 ] || POST_PHASES=(register harness d7config d7n3 d7run d7n5 final summary)
# the rehearsal: the same phases in the same order. The key step comes first, where the paid window's operator step sets
# the key (before register: doctor requires every declared slot loaded, §7.64.7); the revocation's non-provider steps last
[ "$WINDOW" != g2r ] || POST_PHASES=(d7key register harness d7config d7n3 d7run d7n5 d7revoke final summary)
# §7.64.5 (QE N1): reuse runs right after stage, before install puts the egress guard in place, and before the operator step
[ "$WINDOW" != suites ] || { PRE_PHASES=(stage reuse prereq install k1 catalogue predoctor); POST_PHASES=(register suites final summary); }

say() { printf 'g1-host: %s\n' "$*"; }
die() { printf 'g1-host: REFUSED: %s\n' "$*" >&2; exit 1; }
sha() { shasum -a 256 "$1" | cut -c1-64; }
inst() { [ -s "$STATE/instance" ] || die "no guest created (g1-host.sh create)"; cat "$STATE/instance"; }
lsh() { limactl shell --workdir / "$(inst)" "$@"; }
# ── diagnostic continuation (round 21, §7.54; operator decision 2026-12-21, option B) ── begin post_diagnostic
# NEVER a path to a PASS: a phase that fails is recorded and the window goes on, so every remaining check gets its live
# evidence in the same window; the open runs are reconciled after each failure (the guest's non-destructive wrapup) before
# the next phase starts; phases named in G1_SKIP_PHASES (an already-failed phase whose rerun would repeat a host-directed
# probe) are recorded NOT-RUN with the reason and never run. The command exits non-zero when anything failed or was skipped.
guest_phase() { if [ "$1" = reboot ]; then "$0" reboot; else "$0" guest "$1"; fi; }
guest_note() { printf '%s\n' "$1" | lsh sudo /usr/bin/tee -a /var/lib/wf-g1/evidence/evidence.txt > /dev/null; }
post_diagnostic() { local run="$1" p failed=() skipped=(); shift
  # QE condition A: a skip name that is not a phase (a typo) would silently let that phase run: refuse before anything runs
  for p in ${G1_SKIP_PHASES:-}; do [[ " $* " == *" $p "* ]] || die "G1_SKIP_PHASES names '$p', which is not a phase of this run"; done
  for p in "$@"; do
    if [[ " ${G1_SKIP_PHASES:-} " == *" $p "* ]]; then
      guest_note "G1-EVIDENCE $p NOT-RUN diagnostic continuation: not rerun (${G1_SKIP_REASON:-already failed; its rerun would repeat a host-directed probe})"
      skipped+=("$p"); continue
    fi
    if ! "$run" "$p"; then
      failed+=("$p")
      guest_note "G1-EVIDENCE $p FAIL diagnostic continuation: phase $p failed; the window goes on (G1 stays non-green)"
      "$0" guest wrapup > "$STATE/wrapup-after-$p.txt" 2>&1 || true
    fi
  done
  say "diagnostic continuation: failed [${failed[*]:-}] not run [${skipped[*]:-}]"
  [ "${#failed[@]}" = 0 ] && [ "${#skipped[@]}" = 0 ] || die "diagnostic continuation: G1 is not green (failed: ${failed[*]:-none}; not run: ${skipped[*]:-none})"
}
# ── end post_diagnostic
elapsed() { [ -s "$STATE/window.start" ] || { echo 0; return; }; echo $(( $(date +%s) - $(cat "$STATE/window.start") )); }
clock() { local e; e="$(elapsed)"; say "$WINDOW window clock: $((e / 60)) min elapsed of $((WALL_S / 60))"; [ "$e" -lt $((WALL_S - RESERVE_S)) ] \
  || die "the $((WALL_S / 3600))-hour bound leaves no time for another phase: run wrapup (guest), collect, then destroy"; }

need_sha() {
  [[ "${G1_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || die "G1_SHA must be the full 40-hex sha of the integrated candidate"
  git -C "$REPO" rev-parse --verify --quiet "$G1_SHA^{commit}" >/dev/null || die "G1_SHA $G1_SHA is not a commit of this repository"
}

# host invariants: listings and digests only, never a file's content (integration.md §2.3 evidence)
snapshot() {
  local out="$STATE/host-$1.txt"
  {
    # -lA, not -la: `..` is the home directory, whose metadata changes whenever anything is created in ~ (a false "differ"
    # in the pre-G1 rehearsal, with nothing under ~/.lima newer than the snapshot)
    printf 'default ~/.lima listing: %s\n' "$( (ls -lA "$HOME/.lima" 2>&1 || true) | shasum -a 256 | cut -c1-16)"
    printf 'docker client config: %s\n' "$( [ -f "$HOME/.docker/config.json" ] && shasum -a 256 < "$HOME/.docker/config.json" | cut -c1-16 || echo absent)"
    printf 'docker contexts: %s\n' "$( (ls -laR "$HOME/.docker/contexts" 2>/dev/null || echo none) | shasum -a 256 | cut -c1-16)"
    printf 'paused install root (metadata): %s\n' "$( (ls -lde /Library/WellForge 2>&1 || true) | shasum -a 256 | cut -c1-16)"
    printf 'paused install LaunchDaemons (metadata): %s\n' "$( (for f in /Library/LaunchDaemons/dev.wellforge.*; do [ -e "$f" ] && ls -le "$f"; done; echo end) | shasum -a 256 | cut -c1-16)"
    printf 'other LIMA_HOMEs: not read\n'
  } > "$out"
  say "host snapshot $1:"; sed 's/^/  /' "$out"
}

mkdir -p "$STATE"; chmod 0700 "$STATE"
CMD="${1:-}"; shift || true
case "$CMD" in
preflight)
  need_sha
  say "limactl $(limactl --version | awk '{print $3}'); host $(sw_vers -productVersion) $(uname -m); cpus $(sysctl -n hw.ncpu); mem $(( $(sysctl -n hw.memsize) / 1073741824 )) GiB; free $(df -h "$HOME" | awk 'NR==2{print $4}')"
  [ "$(sha "$TEMPLATE")" = "$TEMPLATE_SHA256" ] || die "lima-g1.yaml sha256 $(sha "$TEMPLATE") is not the recorded $TEMPLATE_SHA256"
  limactl template validate "$TEMPLATE"
  say "template sha256 $TEMPLATE_SHA256 (validated)"
  if [ -d "$LIMA_HOME" ] && [ -n "$(limactl list --quiet 2>/dev/null)" ]; then die "the dedicated LIMA_HOME already holds an instance: $(limactl list --quiet | tr '\n' ' ')"; fi
  [ ! -s "$STATE/instance" ] || die "a guest is already recorded ($(cat "$STATE/instance")): destroy it first"
  snapshot before
  ;;
stage)
  # only the source archive: the node bundle is staged INSIDE the guest (phase `stage`), because this macOS host refuses the
  # Linux interpreter archive (case_collision: names that differ only in case, manifest.py _check_fold; "stage Linux
  # bundles on Linux, as CI does"). Found by the pre-G1 rehearsal, 2026-12-14.
  # `forge-node stage` ships tracked files only, so the guest needs the commit itself: a git bundle of exactly G1_SHA (one
  # branch in a throwaway clone), cloned in the guest and checked against the sha; the archive is the driver's source copy
  need_sha
  T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
  git clone --quiet --no-checkout "$REPO" "$T/c"
  git -C "$T/c" branch g1 "$G1_SHA"
  git -C "$T/c" bundle create "$STATE/src.gitbundle" g1 2>/dev/null
  git -C "$REPO" -c tar.umask=0022 archive --format=tar "$G1_SHA" > "$STATE/src.tar"
  printf '%s\n' "$G1_SHA" > "$STATE/sha"
  say "src.tar and src.gitbundle of $G1_SHA, sha256 $(sha "$STATE/src.tar") / $(sha "$STATE/src.gitbundle") (the bundle is staged in the guest)"
  ;;

testimage)
  # §7.64.5: the CI-built adapters/worker-image test image, checked against INDEPENDENT values, never the artifact alone:
  # the run itself (gh: the test-image workflow, a push of a diagnostic/test-image-* branch, head sha = G1_SHA, success),
  # its TEST-IMAGE log line (read through gh, and equal to the values the operator passes), and the candidate's
  # definition.json in git; restricted files and credential shapes refused. The artifact is downloaded here into a fresh
  # private directory, verified, and only then kept for push (QE F2, 2026-12-24).
  need_sha
  for v in G1_TEST_IMAGE_SHA256 G1_TEST_IMAGE_ID G1_TEST_IMAGE_RUN; do [ -n "${!v:-}" ] || die "$v (from the CI job's TEST-IMAGE log line) is required"; done
  [[ "$G1_TEST_IMAGE_SHA256" =~ ^[0-9a-f]{64}$ && "$G1_TEST_IMAGE_ID" =~ ^sha256:[0-9a-f]{64}$ && "$G1_TEST_IMAGE_RUN" =~ ^[0-9]+$ ]] || die "malformed TEST-IMAGE values"
  GHR="$(git -C "$REPO" remote get-url origin)"
  RV="$(gh run view "$G1_TEST_IMAGE_RUN" -R "$GHR" --json headSha,workflowName,conclusion,event,headBranch \
    --jq '[.headSha, .workflowName, .conclusion, .event, .headBranch] | join(" ")')" || die "gh run view $G1_TEST_IMAGE_RUN"
  read -r R_SHA R_WF R_CONC R_EV R_BR <<< "$RV"
  [ "$R_SHA" = "$G1_SHA" ] && [ "$R_WF" = test-image ] && [ "$R_CONC" = success ] && [ "$R_EV" = push ] && [[ "$R_BR" == diagnostic/test-image-* ]] \
    || die "run $G1_TEST_IMAGE_RUN is not a successful test-image push run of $G1_SHA ($RV)"
  LOGL="$(gh run view "$G1_TEST_IMAGE_RUN" -R "$GHR" --log | grep -oE 'TEST-IMAGE git=[0-9a-f]{40} run=[0-9]+ image=sha256:[0-9a-f]{64} tar_sha256=[0-9a-f]{64}' | sort -u)"
  [ "$(printf '%s\n' "$LOGL" | grep -c .)" = 1 ] || die "the run's log has no single TEST-IMAGE line"
  [ "$LOGL" = "TEST-IMAGE git=$G1_SHA run=$G1_TEST_IMAGE_RUN image=$G1_TEST_IMAGE_ID tar_sha256=$G1_TEST_IMAGE_SHA256" ] \
    || die "the run's TEST-IMAGE line ($LOGL) differs from the values given"
  ART="$(mktemp -d)"; chmod 0700 "$ART"; trap 'rm -rf "$ART"' EXIT
  gh run download "$G1_TEST_IMAGE_RUN" -R "$GHR" -n worker-test-image -D "$ART" || die "gh run download"
  rc=0; /usr/bin/python3 -I "$REPO/scripts/tests/wf008c-g1-testimage.py" "$REPO" "$G1_SHA" "$ART" "$G1_TEST_IMAGE_SHA256" "$G1_TEST_IMAGE_ID" "$G1_TEST_IMAGE_RUN" > "$STATE/testimage-check.txt" || rc=$?
  cat "$STATE/testimage-check.txt"; [ "$rc" = 0 ] || die "the test image failed verification"
  printf 'TESTIMAGE PASS run: %s\n' "$RV" >> "$STATE/testimage-check.txt"
  install -m 0600 "$ART/worker-test-image.tar" "$STATE/test-image.tar"
  [ "$(sha "$STATE/test-image.tar")" = "$G1_TEST_IMAGE_SHA256" ] || die "the staged copy differs"
  printf '%s %s %s %s\n' "$G1_TEST_IMAGE_SHA256" "$G1_TEST_IMAGE_ID" "$G1_TEST_IMAGE_RUN" "$G1_SHA" > "$STATE/test-image.expect"
  say "test image verified and kept for push: tar $G1_TEST_IMAGE_SHA256, image $G1_TEST_IMAGE_ID (CI run $G1_TEST_IMAGE_RUN on $R_BR)"
  ;;

create)
  [ ! -s "$STATE/instance" ] || die "a guest is already recorded ($(cat "$STATE/instance"))"
  [ "$(sha "$TEMPLATE")" = "$TEMPLATE_SHA256" ] || die "template sha256 changed"
  [ -s "$STATE/sha" ] && [ -s "$STATE/src.tar" ] && [ -s "$STATE/src.gitbundle" ] || die "run stage first"
  # short: Lima's ssh socket is $LIMA_HOME/<name>/ssh.sock.<16 digits>, bounded by UNIX_PATH_MAX (104); `wf008c-g-<8 hex>`
  # made it exactly 104 under the dedicated LIMA_HOME and limactl refused it (pre-G1 rehearsal, 2026-12-14)
  NAME="wfg1-$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')"
  [ $(( ${#LIMA_HOME} + 1 + ${#NAME} + 26 )) -lt 104 ] || die "LIMA_HOME is too long for Lima's socket path"
  mkdir -p "$LIMA_HOME"; chmod 0700 "$LIMA_HOME"
  printf '%s\n' "$NAME" > "$STATE/instance"; date +%s > "$STATE/window.start"; printf '%s\n' "$WINDOW" > "$STATE/window.mode"
  say "creating $NAME under the dedicated LIMA_HOME ($WINDOW window, $((WALL_S / 3600)) h; clock started)"
  limactl create --tty=false --name="$NAME" "$TEMPLATE"
  limactl start --tty=false "$NAME"
  lsh uname -a
  ;;
push)
  [ -s "$STATE/sha" ] || die "run stage first"
  [ -n "${G1_AUTHORIZED_BY:-}" ] || die "G1_AUTHORIZED_BY must name the operator's G1 authorization (it is recorded in deployment.json)"
  lsh sudo /usr/bin/install -d -m 0700 /var/lib/wf-g1-in
  lsh sudo /usr/bin/install -d -m 0755 /var/lib/wf-g1 /var/lib/wf-g1/state /opt/wf-g1
  printf 'wf008c-g1 protected guest\n' | lsh sudo /usr/bin/dd of=/etc/wf-g1-guest status=none
  lsh sudo /usr/bin/chmod 0644 /etc/wf-g1-guest
  for f in src.tar src.gitbundle; do
    lsh sudo /usr/bin/dd of="/var/lib/wf-g1-in/$f" bs=1M status=none < "$STATE/$f"
    got="$(lsh sudo /usr/bin/sha256sum "/var/lib/wf-g1-in/$f" | cut -c1-64)"
    [ "$got" = "$(sha "$STATE/$f")" ] || die "$f arrived as $got"
    say "$f in the guest, sha256 $got"
  done
  if [ "$WINDOW" = suites ]; then
    # §7.64.5: the verified test image, re-checked on arrival; its expected values travel separately from the tar
    [ -s "$STATE/test-image.tar" ] && [ -s "$STATE/test-image.expect" ] || die "a suites window needs testimage first"
    read -r TI_SHA TI_ID TI_RUN TI_GIT < "$STATE/test-image.expect"
    [ "$TI_GIT" = "$(cat "$STATE/sha")" ] || die "the test image was verified for $TI_GIT, not the staged $(cat "$STATE/sha")"
    [ "$(sha "$STATE/test-image.tar")" = "$TI_SHA" ] || die "the kept test image changed since testimage"
    lsh sudo /usr/bin/dd of=/var/lib/wf-g1-in/test-image.tar bs=1M status=none < "$STATE/test-image.tar"
    got="$(lsh sudo /usr/bin/sha256sum /var/lib/wf-g1-in/test-image.tar | cut -c1-64)"
    [ "$got" = "$TI_SHA" ] || die "test-image.tar arrived as $got"
    # one line WITH its newline: the guest reads it with `read` under set -e, which fails at an unterminated line and ended
    # the suites phase silently in the first suites window (§7.64.5)
    printf '%s %s %s %s\n' "$TI_SHA" "$TI_ID" "$TI_RUN" "$TI_GIT" | lsh sudo /usr/bin/dd of=/var/lib/wf-g1/state/test-image.expect status=none
    lsh sudo /usr/bin/chmod 0644 /var/lib/wf-g1/state/test-image.expect
    say "test-image.tar in the guest, sha256 $got (CI run $TI_RUN)"
  fi
  lsh sudo /usr/bin/rm -rf /opt/wf-g1/src
  lsh sudo /usr/bin/install -d -m 0755 /opt/wf-g1/src
  lsh sudo /usr/bin/tar -C /opt/wf-g1/src --no-same-owner -xf /var/lib/wf-g1-in/src.tar
  lsh sudo /usr/bin/chmod -R go-w /opt/wf-g1/src
  tr -d '\n' < "$STATE/sha" | lsh sudo /usr/bin/dd of=/var/lib/wf-g1/state/sha status=none
  printf '%s' "$G1_AUTHORIZED_BY" | lsh sudo /usr/bin/dd of=/var/lib/wf-g1/state/authorized-by status=none
  printf '%s' "$WINDOW" | lsh sudo /usr/bin/dd of=/var/lib/wf-g1/state/window.mode status=none
  lsh sudo /usr/bin/chmod 0644 /var/lib/wf-g1/state/sha /var/lib/wf-g1/state/authorized-by /var/lib/wf-g1/state/window.mode
  say "pushed sha $(cat "$STATE/sha") (source archive); the guest stages the bundle"
  ;;
guest)
  P="${1:-}"; [ -n "$P" ] || die "guest PHASE"
  case "$P" in summary|wrapup|d7revoke) ;; *) clock ;; esac
  lsh sudo /bin/bash "$GUEST_DRIVER" "$P" 2>&1 | tee -a "$STATE/log-$P.txt"
  exit "${PIPESTATUS[0]}"
  ;;
pre)
  need_sha
  "$0" create
  # every window kind (round 13: the 8-hour acceptance window too): no guest outlives its window, even if this terminal closes
  nohup "$0" watchdog >> "$STATE/watchdog.log" 2>&1 < /dev/null &
  printf '%s\n' "$!" > "$STATE/watchdog.pid"; say "watchdog started (pid $!): wrapup, collect, destroy at the window's end"
  "$0" push
  for p in "${PRE_PHASES[@]}"; do "$0" guest "$p" || die "phase $p failed: stop here (collect, then destroy)"; done
  say "every phase before the operator step is done. PAUSED: the operator runs '$0 operator' within $((OPERATOR_LATEST_S / 60)) min of create, or destroys the guest"
  ;;
operator)
  [ -t 0 ] && [ -t 1 ] || die "the operator step needs an interactive terminal"
  e="$(elapsed)"; [ "$e" -lt "$OPERATOR_LATEST_S" ] || die "the operator step starts $((e / 60)) min after create: the post phases no longer fit the $((WALL_S / 3600))-hour bound; destroy and run pre again when the operator is ready"
  clock
  limactl shell --workdir / "$(inst)" sudo /bin/bash "$GUEST_DRIVER" images
  [ "$WINDOW" != g2 ] || limactl shell --workdir / "$(inst)" sudo /bin/bash "$GUEST_DRIVER" d7key
  ;;
d7revoke)
  [ "$WINDOW" = g2 ] || die "d7revoke is a G2-window command"
  [ -t 0 ] && [ -t 1 ] || die "the revocation needs an interactive terminal"
  # no pipe: the guest's own terminal check needs the operator's terminal on stdin AND stdout (§7.33: a `| tee` here made
  # stdout a pipe, the guest refused, and the revocation never ran); the guest records its evidence lines itself
  rc=0; limactl shell --workdir / "$(inst)" sudo /bin/bash "$GUEST_DRIVER" d7revoke || rc=$?
  printf '%s d7revoke exit %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$rc" >> "$STATE/log-d7revoke.txt"
  exit "$rc"
  ;;
post)
  if [ "${G1_DIAGNOSTIC_CONTINUE:-}" = 1 ]; then
    post_diagnostic guest_phase "${POST_PHASES[@]}"
  else
    for p in "${POST_PHASES[@]}"; do guest_phase "$p" || die "phase $p failed: stop here (collect, then destroy)"; done
  fi
  ;;
reboot)
  # §7.64.3: a real reboot of the guest, driven from the host. The guest records its pre-reboot facts, the guest itself
  # runs `systemctl reboot`, the host waits for a NEW boot id (never for a time alone), then the guest judges the new boot.
  clock
  "$0" guest rebootpre || die "rebootpre failed: stop here (collect, then destroy)"
  b0="$(lsh cat /proc/sys/kernel/random/boot_id | tr -d '-')"; [[ "$b0" =~ ^[0-9a-f]{32}$ ]] || die "the guest's boot id is unreadable"
  say "rebooting the guest (boot ${b0:0:8})"
  lsh sudo /usr/bin/systemctl reboot > "$STATE/log-reboot-cmd.txt" 2>&1 || true   # the connection drops with the reboot
  b1=""; t0="$(date +%s)"
  while [ $(( $(date +%s) - t0 )) -lt 600 ]; do
    sleep 10
    b1="$(lsh cat /proc/sys/kernel/random/boot_id 2>/dev/null | tr -d '-')" || b1=""
    [[ "$b1" =~ ^[0-9a-f]{32}$ ]] && [ "$b1" != "$b0" ] && break
    b1=""
  done
  [ -n "$b1" ] || die "the guest did not come back with a new boot id within 600 s (collect, then destroy)"
  say "the guest is back: boot ${b1:0:8}, $(( $(date +%s) - t0 )) s after the reboot command"
  "$0" guest rebootpost
  ;;
collect)
  N="$(inst)"
  lsh sudo /usr/bin/cat /var/lib/wf-g1/evidence/evidence.txt > "$STATE/evidence-$N.txt"
  { lsh uname -a; lsh cat /etc/os-release; } > "$STATE/guest-$N.txt" 2>&1 || true
  { printf 'instance %s\ntemplate sha256 %s\nsha %s\nbundle digest %s\n' "$N" "$TEMPLATE_SHA256" "$(cat "$STATE/sha")" "$(lsh sudo /usr/bin/cat /var/lib/wf-g1/state/bundle.digest 2>/dev/null || echo none)"; } >> "$STATE/guest-$N.txt"
  mkdir -p "$STATE/diag-$N"; chmod 0700 "$STATE/diag-$N"
  if lsh sudo /usr/bin/test -d /var/lib/wf-g1/evidence/diag; then
    lsh sudo /usr/bin/tar -C /var/lib/wf-g1/evidence -cf - diag | tar -C "$STATE/diag-$N" -xf -
  fi
  say "evidence: $(grep -c '^G1-EVIDENCE' "$STATE/evidence-$N.txt") line(s) in $STATE/evidence-$N.txt; diagnostics: $(find "$STATE/diag-$N" -mindepth 2 -maxdepth 2 -type d | wc -l | tr -d ' ') run(s) in $STATE/diag-$N"
  ;;
redeploy)
  [ "$WINDOW" = diagnostic ] || die "redeploy is a diagnostic-window command"
  need_sha
  inst > /dev/null; clock
  "$0" stage
  "$0" push
  "$0" guest redeploy
  ;;
watchdog)
  N="$(inst)"
  while :; do
    [ "$(cat "$STATE/instance" 2>/dev/null)" = "$N" ] || { say "watchdog: $N is gone, nothing to do"; exit 0; }
    [ "$(elapsed)" -lt $((WALL_S - RESERVE_S / 2)) ] || break
    sleep 60
  done
  say "watchdog: the $WINDOW window of $N ends: wrapup, collect, destroy"
  "$0" guest wrapup || true
  "$0" collect || true
  "$0" destroy
  ;;
destroy)
  N="$(inst)"
  [[ "$N" =~ ^wfg1-[0-9a-f]{8}$ ]] || die "unexpected instance name $N"
  limactl stop "$N" || limactl stop --force "$N" || true
  limactl delete --force "$N"
  case "$LIMA_HOME" in "$HOME/wellforge-development/wf008c.lnx7lJ/guest/lima") rm -rf "$LIMA_HOME" ;; *) die "LIMA_HOME is not the dedicated one" ;; esac
  mv "$STATE/instance" "$STATE/instance.destroyed-$N"
  [ ! -e "$STATE/window.mode" ] || mv "$STATE/window.mode" "$STATE/window.mode.destroyed-$N"
  say "destroyed $N after $(( $(elapsed) / 60 )) min; dedicated LIMA_HOME removed"
  snapshot after
  cp "$STATE/host-before.txt" "$STATE/host-before-$N.txt"; cp "$STATE/host-after.txt" "$STATE/host-after-$N.txt"
  hd="before $(shasum -a 256 < "$STATE/host-before-$N.txt" | cut -c1-16) after $(shasum -a 256 < "$STATE/host-after-$N.txt" | cut -c1-16)"
  if diff -u "$STATE/host-before.txt" "$STATE/host-after.txt"; then
    printf 'G1-EVIDENCE host PASS host invariants unchanged (%s)\n' "$hd" >> "$STATE/evidence-$N.txt"; say "host invariants unchanged"
  else
    printf 'G1-EVIDENCE host FAIL host invariants differ (%s)\n' "$hd" >> "$STATE/evidence-$N.txt"; say "HOST INVARIANTS DIFFER: investigate before anything else"; exit 1
  fi
  ;;
*)
  sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'
  exit 2
  ;;
esac
