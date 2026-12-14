#!/usr/bin/env bash
# WF-008C window G1, the guest side (integration.md §2.3; the ordered procedure is RUNBOOK.md next to this file).
#
# Runs INSIDE the disposable protected Linux guest only, as guest root (`sudo`), from the pinned sha's `git archive` copy at
# /opt/wf-g1/src. It refuses anywhere else. One subcommand per phase; each phase needs the phases before it (markers in
# /var/lib/wf-g1/state), is idempotent (a completed phase is reported and skipped; a phase interrupted half-way refuses
# where re-running would be unsafe) and fails closed: the first failed check ends the phase with a non-zero status.
#
# Output: `G1-EVIDENCE <scenario> <result> <detail>` lines (result: PASS FAIL BLOCKED OBSERVED NOT-RUN INFO), also appended
# to /var/lib/wf-g1/evidence/evidence.txt (root 0600). Secrets: the synthetic credential is generated here from the kernel
# CSPRNG, goes to the product on stdin only and is never printed (only its sha256 is kept, root 0600); the registry token is
# typed by the operator at a no-echo prompt (phase `images`), piped to the product and dropped. Neither is ever exported,
# placed in argv or written to a file by this script.
#
# Phases, in order (B = before the operator step, safe to run unattended; O = the operator step; A = after it):
#   B prereq      administrator prerequisites (Docker apt key fingerprint, pinned packages, delegate.conf, userns sysctl)
#   B install     forge-node check/plan, the printed provisioning lines, install (runtime up; control plane not loaded)
#   B k1          K1: the synthetic credential, generated and set on stdin; status, encryption at rest, round trip
#   B catalogue   I1: the controlled-egress catalogue (root 0644) and its policy digest
#   B predoctor   verify and doctor before the images (expected not ready), 5.1 the network driver
#   O images      THE OPERATOR STEP: a read:packages token at a no-echo prompt, three `image pull --registry-auth-stdin`
#   A register    register-runtime with the worker Id; the service ready; doctor (A20, egress ready), verify, K1 vault load
#   A loopback    5.2/5.3 node half: 10.0.2.2 -> the guest's loopback listeners from a container of the node's daemon
#   A suites      the real-daemon suites on the INSTALLED node's rootless dockerd, as the service identity (X, G, H1/H7)
#   A supplementary   the Docker-free suites with the guest kernel and the node's interpreter (labelled supplementary)
#   A a1          K2/K5 node half: one-shot records written and refused by `authorize-attempt`
#   A gapprobe    what the INSTALLED scheduler does with a controlled-egress / native submit (records the refusal)
#   A k7          K7: leak search for the synthetic value (counts only)
#   A final       A20 reader, doctor, nothing of WellForge or of a suite left on the node's daemon
#   A k8          K8 node half: credential remove, restart, the service refuses to start without the slot
#   - summary     the evidence file, and the per-result counts
set -euo pipefail
umask 022     # as the CI e2e (apt and the installer set their own modes); private files live in 0700 directories

G1=/var/lib/wf-g1
SRC=/opt/wf-g1/src
EVF="$G1/evidence/evidence.txt"
SLOT=WF008C_SYNTHETIC
SLOT_ARG="$SLOT:test:wf008c-g1"
PROFILE=claude-code-anthropic
HELPER="$SRC/scripts/tests/wf008c-g1-node.py"

# ── guards ──────────────────────────────────────────────────────────────────────────────────────────
[ "$(id -u)" = 0 ] || { echo "refusing: run as guest root (sudo)" >&2; exit 2; }
if ! grep -qsx 'wf008c-g1 protected guest' /etc/wf-g1-guest; then
  echo "refusing: this host is not a WF-008C G1 guest (/etc/wf-g1-guest is written by g1-host.sh push)" >&2; exit 2
fi
[ -d "$SRC/specs/20261211-controlled-egress/g1" ] || { echo "refusing: $SRC is not the pushed source" >&2; exit 2; }
install -d -m 0755 -o root -g root "$G1" "$G1/state" "$G1/run"
install -d -m 0700 -o root -g root "$G1/evidence" "$G1/work"
touch "$EVF"; chmod 0600 "$EVF"

ev() { local line; line="G1-EVIDENCE $1 $2 $(printf '%s' "${*:3}" | tr '\n' ' ')"; printf '%s\n' "$line"; printf '%s\n' "$line" >> "$EVF"; }
die() { ev "$1" FAIL "${*:2}"; echo "G1 PHASE ${PHASE:-?}: FAILED at $1" >&2; exit 1; }
done_p() { [ -e "$G1/state/$1.done" ]; }
mark() { date -u +%Y-%m-%dT%H:%M:%SZ > "$G1/state/$1.done"; ev "$1" INFO "phase complete"; }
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
}
fn() { "$PY" -I -S -B "$FNS" "$@"; }
fnsvc() { (cd / && sudo -u wellforge "$PY" -I -S -B "$FNS" "$@"); }
wfdocker() { (cd / && sudo -u wellforge env -i HOME=/var/lib/wellforge/home PATH=/usr/bin:/bin XDG_RUNTIME_DIR="/run/user/$WF_UID" \
  DOCKER_HOST="unix://$SOCK" docker "$@"); }
status_json() { cat /run/wellforge/status.json 2>/dev/null; }
status_phase() { status_json | jq_py phase 2>/dev/null; }
phase_is() { [ "$(status_phase)" = "$1" ]; }
doctor_rows() { fn doctor --json | /usr/bin/python3 -I -c 'import json,sys
d=json.load(sys.stdin); print("ok=%s" % d["ok"])
for c in d["checks"]: print("%s|%s|%s|%s" % (c["name"], c["outcome"], c.get("code") or "-", " ".join(str(c.get("detail","")).split())[:200]))'; }

PHASE="${1:-}"
case "$PHASE" in
# ════════════════════════════════════════════════════════════════════════════════════════════════════
prereq)
  skip_if_done prereq
  [ "$(uname -m)" = aarch64 ] || die prereq "not aarch64: $(uname -m)"
  # shellcheck disable=SC1091
  . /etc/os-release
  [ "$ID" = ubuntu ] && [ "$VERSION_ID" = 24.04 ] || die prereq "not Ubuntu 24.04: $PRETTY_NAME"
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
    uidmap slirp4netns dbus-user-session git > "$G1/work/apt.log" 2>&1 || { rm -f /usr/sbin/policy-rc.d; tail -20 "$G1/work/apt.log"; die prereq "apt-get install"; }
  rm -f /usr/sbin/policy-rc.d
  apt-mark hold docker-ce docker-ce-cli docker-ce-rootless-extras containerd.io >/dev/null
  systemctl disable docker.service docker.socket containerd.service >/dev/null 2>&1 || true
  for u in docker.service docker.socket containerd.service; do
    [ "$(systemctl is-active "$u" 2>/dev/null || true)" != active ] || die prereq "$u is active (the guest must not run a rootful daemon)"
  done
  ! ip link show docker0 >/dev/null 2>&1 || die prereq "a docker0 bridge exists"
  ev prereq PASS "packages: $(dpkg-query -W -f '${Package}=${Version} ' docker-ce docker-ce-cli docker-ce-rootless-extras containerd.io uidmap slirp4netns dbus-user-session git)"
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
  OP="${SUDO_USER:-}"; [ -n "$OP" ] && [ "$OP" != root ] || die install "run through sudo from the guest's administrator login (SUDO_USER names the operator)"
  B="$G1/bundle"; D="$(cat "$G1/state/bundle.digest")"; AUTH="$(cat "$G1/state/authorized-by")"
  [[ "$D" =~ ^[0-9a-f]{64}$ ]] || die install "no bundle digest recorded by the host push"
  [ "$(sha256sum "$B/SHA256SUMS" | cut -c1-64)" = "$D" ] || die install "bundle digest is not the host's"
  FNSRC="$SRC/wellforge-plugin/scripts/forge-node.py"
  OPHOME="$G1/ophome"; install -d -m 0700 -o "$OP" "$OPHOME"
  cleanop() { (cd / && sudo -u "$OP" env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin HOME="$OPHOME" "$@"); }
  cleanop /usr/bin/python3 -I -S -B "$FNSRC" check > "$G1/work/check.json" || die install "first stage: $(head -c 400 "$G1/work/check.json")"
  cleanop /usr/bin/python3 -I -S -B "$FNSRC" plan --bundle "$B" --digest "$D" --operator "$OP" --authorized-by "$AUTH" --slot "$SLOT_ARG" \
    > "$G1/work/plan.json" || die install "plan: $(head -c 600 "$G1/work/plan.json")"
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
    bash -c "${LINES[$i]}" || die install "provisioning line $((i + 1)) of $((N - 1)): ${LINES[$i]}"
  done
  ev install PASS "B1 checks on the copied bundle: $((N - 1)) printed lines passed (digest $D)"
  INSTALL_LINE="${LINES[$((N - 1))]} --slot $SLOT_ARG"
  bash -c "/usr/bin/systemd-run --scope --quiet --unit=wf-g1-provisioning ${INSTALL_LINE#/usr/bin/sudo }" > "$G1/work/install.out" 2> "$G1/work/install.err" \
    || { tail -20 "$G1/work/install.err"; die install "forge-node install exited non-zero"; }
  WF_UID="$(id -u wellforge)"; WF_GID="$(id -g wellforge)"; OP_UID="$(id -u "$OP")"
  printf 'RID=%s\nPYVER=%s\nWF_UID=%s\nWF_GID=%s\nOP=%s\nOP_UID=%s\nDIGEST=%s\n' "$RID" "$PYVER" "$WF_UID" "$WF_GID" "$OP" "$OP_UID" "$D" > "$G1/state/node.env"
  chmod 0644 "$G1/state/node.env"
  load_node
  ev install PASS "forge-node install exit 0; release $RID; service uid $WF_UID gid $WF_GID; subuid $(grep '^wellforge:' /etc/subuid | cut -d: -f2-); operator uid $OP_UID"
  wait_for 180 wfdocker version || die install "the node's rootless daemon did not answer in 180 s"
  SECOPT="$(wfdocker info --format '{{.SecurityOptions}}')"
  case "$SECOPT" in *rootless*) ;; *) die install "the node's daemon is not rootless: $SECOPT" ;; esac
  ev install PASS "node daemon: $(wfdocker version --format 'server {{.Server.Version}}') rootless; $(wfdocker info --format 'driver={{.Driver}} cgroup={{.CgroupDriver}}/{{.CgroupVersion}}'); socket $(stat -c '%a %u:%g' "$SOCK")"
  ev install OBSERVED "wellforge-node.service: $(systemctl is-enabled wellforge-node.service 2>&1 | head -1)/$(systemctl is-active wellforge-node.service 2>&1 | head -1) (not loaded until register-runtime)"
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
  need install; load_node
  skip_if_done catalogue
  printf '{"schema": "wellforge.egress-catalogue/1", "profiles": {"%s": {"destinations": [{"host": "api.anthropic.com", "class": "model_provider"}]}}}\n' "$PROFILE" \
    | fn catalogue set > "$G1/work/catalogue-set.json" || die I1 "catalogue set: $(head -c 400 "$G1/work/catalogue-set.json")"
  fn catalogue show > "$G1/work/catalogue.json" || die I1 "catalogue show"
  PD="$(jq_py "profiles.$PROFILE.policy_digest" < "$G1/work/catalogue.json")"
  printf '%s\n' "$PD" > "$G1/state/policy.digest"; chmod 0644 "$G1/state/policy.digest"
  [ "$(stat -c '%a %U:%G' /etc/wellforge/egress.json)" = "644 root:root" ] || die I1 "egress.json is $(stat -c '%a %U:%G' /etc/wellforge/egress.json)"
  ev I1 PASS "/etc/wellforge/egress.json root 0644; profile $PROFILE hosts $(jq_py "profiles.$PROFILE.hosts" < "$G1/work/catalogue.json"); policy_digest $PD"
  mark catalogue
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
predoctor)
  need install k1 catalogue; load_node
  skip_if_done predoctor
  fn verify > "$G1/work/verify-pre.json" || die 3 "verify before the images: $(head -c 600 "$G1/work/verify-pre.json")"
  ev 3 PASS "verify before the images: clean"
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
  if [ "$missing" = 1 ]; then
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
    if [ -z "$U" ] || [ -z "$TOK" ] || [[ "$U$TOK" =~ [[:space:]] ]]; then unset TOK; die 4 "empty or malformed username/token"; fi
    PULLRC=0
    while read -r ref id name; do
      kind="$name"; [ "$name" = egress ] && kind=enforcement
      wfdocker image inspect "$id" >/dev/null 2>&1 < /dev/null && { ev 4 INFO "$name already provisioned ($id)"; continue; }
      if printf '%s\n%s\n' "$U" "$TOK" | fnsvc image pull --kind "$kind" --registry-auth-stdin "$ref" > "$G1/work/pull-$name.json" 2>&1 \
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
    echo >&2 "  >>> The pulls are done. REVOKE the token on GitHub now (Settings > Developer settings > Tokens (classic) > Delete)."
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
  fn verify > "$G1/work/verify.json" || die 3 "verify: $(head -c 600 "$G1/work/verify.json")"
  ev 3 PASS "verify after provisioning: clean"
  /usr/bin/python3 -I "$HELPER" a20 --uid "$WF_UID" --gid "$WF_GID" | tee -a "$EVF" || die A20 "independent reader"
  mark register
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
loopback)
  need register; load_node
  skip_if_done loopback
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
  # the node's own interpreter (SQLite new enough for the WF-007 store) in a scratch venv, plus PyYAML's pure-Python part from
  # the hash-pinned wheel the gate runtime already pins (config/gate-runtime.json); nothing is installed into /opt/wellforge
  VENV="$G1/venv"
  if [ ! -x "$VENV/bin/python3" ]; then
    (umask 022; "$PY" -m venv --without-pip "$VENV")
    W="$(mktemp -d)"
    read -r WURL WSHA < <(/usr/bin/python3 -I -c 'import json,sys; w=json.load(open(sys.argv[1]))["pyyaml_wheel"]; print(w["url"], w["sha256"])' "$SRC/wellforge-plugin/config/gate-runtime.json")
    curl -fsSL "$WURL" -o "$W/pyyaml.whl"
    [ "$(sha256sum "$W/pyyaml.whl" | cut -c1-64)" = "$WSHA" ] || { rm -rf "$W"; die "$PHASE" "PyYAML wheel sha256 differs from the gate runtime's pin"; }
    SP="$("$VENV/bin/python3" -I -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
    (umask 022; /usr/bin/python3 -I -c 'import sys, zipfile
z = zipfile.ZipFile(sys.argv[1])
for n in z.namelist():
    if n.startswith("yaml/") and n.endswith(".py"):
        z.extract(n, sys.argv[2])' "$W/pyyaml.whl" "$SP")
    rm -rf "$W"; chmod -R go-w "$VENV"
    "$VENV/bin/python3" -c 'import sqlite3, yaml; print("venv ok: sqlite", sqlite3.sqlite_version, "yaml", yaml.__version__)' | tee -a "$G1/work/venv.txt"
  fi
  # svc_run NAME ENV=V... -- ARGV: as the service identity, INSIDE its user manager (A20 admits it as user_runtime), with a
  # private protected work dir; its output stays in that dir and only the summary reaches the evidence
  svc_run() {
    local name="$1"; shift; local dir="$G1/run/$name"; local props=()
    while [ "$1" != -- ]; do props+=(-E "$1"); shift; done; shift
    rm -rf "$dir"; install -d -m 0700 -o wellforge -g wellforge "$dir" "$dir/tmp"
    # shellcheck disable=SC2016 # the inner sh expands "$@" and "$0", not this shell
    env -u XDG_RUNTIME_DIR -u DBUS_SESSION_BUS_ADDRESS systemd-run --user --machine=wellforge@.host --wait --quiet --collect \
      -p RuntimeMaxSec=3600 -p WorkingDirectory="$dir" -E HOME="$dir" -E TMPDIR="$dir/tmp" -E PATH=/usr/bin:/bin "${props[@]}" \
      /bin/sh -c '"$@" > "$0/out.log" 2>&1; echo $? > "$0/rc"' "$dir" "$@" || true
    local rc; rc="$(cat "$dir/rc" 2>/dev/null || echo none)"
    local sumline; sumline="$(grep -E '^[A-Za-z0-9_.-]+: [0-9]+ passed, [0-9]+ failed' "$dir/out.log" | tail -1 || true)"
    local nf; nf="$(grep -c 'FAIL' "$dir/out.log" || true)"
    local nr; nr="$(grep -E 'NOT RUN|SKIPPED' "$dir/out.log" | head -3 | tr '\n' ' ' | cut -c1-300 || true)"
    if [ "$rc" = 0 ] && [ -n "$sumline" ]; then RES=PASS; else RES=FAIL; fi
    ev "$SCEN" "$RES" "$name: exit $rc; ${sumline:-no summary line}; FAIL lines $nf${nr:+; not run: $nr} (log $dir/out.log)"
    [ "$RES" = PASS ]
  }
  DOCKER_ENV=(WF_REQUIRE_DOCKER=1 "WF_DOCKER_SOCKET=$SOCK" WF_DOCKER_PROFILE=linux-rootless)
  T=0
  if [ "$PHASE" = suites ]; then
    SCEN=5.4-5.6; svc_run x-egress "${DOCKER_ENV[@]}" "WF_DOCKER_LABEL=WF-008C G1 protected guest, installed node rootless dockerd" \
      WF_DOCKER_EGRESS_IMAGE=published WF_ONLY=X -- "$VENV/bin/python3" "$SRC/wellforge-plugin/scripts/tests/forgeworker-docker.test.py" || T=1
    SCEN=5.7-generic; svc_run g-crash "${DOCKER_ENV[@]}" "WF_DOCKER_LABEL=WF-008C G1 protected guest, installed node rootless dockerd" \
      WF_ONLY=G -- "$VENV/bin/python3" "$SRC/wellforge-plugin/scripts/tests/forgeworker-docker.test.py" || T=1
    SCEN=6-H1-H7; svc_run h1-h7 "${DOCKER_ENV[@]}" -- "$VENV/bin/python3" "$SRC/scripts/tests/forgesched-nativecontainer-docker.test.py" || T=1
    ev 5.4-5.6 INFO "these suites run fixture controllers (WF-008A controller_main, the real supervisor) on the INSTALLED node's daemon and pinned images, not the installed service: see the runbook's gap G-A"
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
  ev K2 BLOCKED "consumption in the WF-007 store and the in-worker 'match' need a dispatched attempt on the installed node (gap G-A)"
  mark a1
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
gapprobe)
  need register; load_node
  skip_if_done gapprobe
  CL="/opt/wellforge/releases/$RID/wellforge/forge-sched.py"
  RQ="$G1/req"; install -d -m 0755 "$RQ"
  mk() { printf '{"schema":"wellforge-run-request/1","request_id":"g1-%s-%s","repo":"/var/lib/wf-g1/req/none","base":"%s","feature":"specs/g1-probe","objective":"G1 probe: what the installed scheduler does","rigor":"mvp","declared_risk":"low","profile":"%s","harness":{"adapter":"fake"},"scope":{"paths":["docs/**"]},"envelope":%s}\n' \
    "$1" "$(head -c 4 /dev/urandom | od -An -tx1 | tr -d ' \n')" "$(printf '0%.0s' {1..40})" "$2" "$3" > "$RQ/$1.json"; chmod 0644 "$RQ/$1.json"; }
  mk native-egress native "{\"backend\":\"container\",\"network_policy\":\"controlled-egress\",\"egress_profile\":\"$PROFILE\"}"
  mk full-egress full "{\"backend\":\"container\",\"network_policy\":\"controlled-egress\",\"egress_profile\":\"$PROFILE\"}"
  mk full-none full '{"backend":"container","network_policy":"none"}'
  client() { (cd / && sudo -u "$OP" env -i PATH=/usr/bin:/bin "$PY" -I -S -B "$CL" "$@" --socket /run/wellforge/sched.sock); }
  if client ping > "$G1/work/ping.json" 2>&1; then ev G-A OBSERVED "gateway ping as the operator: $(head -c 200 "$G1/work/ping.json" | tr '\n' ' ')"
  else ev G-A FAIL "gateway ping: $(head -c 300 "$G1/work/ping.json" | tr '\n' ' ')"; fi
  for r in native-egress full-egress full-none; do
    client submit "$RQ/$r.json" > "$G1/work/submit-$r.json" 2>&1 || true
    ev G-A OBSERVED "submit $r to the installed scheduler: $(head -c 400 "$G1/work/submit-$r.json" | tr '\n' ' ')"
  done
  client list > "$G1/work/list.json" 2>&1 || true
  ev G-A OBSERVED "runs on the installed node after the probes: $(head -c 300 "$G1/work/list.json" | tr '\n' ' ')"
  for s in 5.6-service 5.7-service 5.8 6-installed 6a-K2-K6 7-N3 7-N6; do
    ev "$s" BLOCKED "the installed node's scheduler is configured with no container, egress, credential or authorization wiring and no execution adapter (forgenode/service.py target_scheduler -> forgesched.autonomous.configure), so no attempt can be dispatched through the installed service (gap G-A)"
  done
  mark gapprobe
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
k7)
  need register; load_node
  skip_if_done k7
  CF="/etc/wellforge/credentials/$SLOT.cred"
  [ "$(systemd-creds decrypt --name="wellforge_$SLOT.cred" "$CF" - 2>/dev/null | sha256sum | cut -c1-64)" = "$(cat "$G1/evidence/k-expected.sha256")" ] || die K7 "the stored value is not the expected one"
  systemd-creds decrypt --name="wellforge_$SLOT.cred" "$CF" - 2>/dev/null | /usr/bin/python3 -I "$HELPER" leaks --label synthetic --journal --proc \
    /var/lib/wellforge /etc/wellforge /run/wellforge "/run/user/$WF_UID" /var/log /tmp /var/tmp /root /home /opt/wellforge "$G1" /opt/wf-g1 \
    | tee -a "$EVF" || die K7 "the synthetic value (or an aligned encoding) was found"
  ev K7 INFO "the node's daemon data root (image layers) is under /var/lib/wellforge; no attempt ran (gap G-A), so there is no worker workspace, egress.log or result to search"
  mark k7
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
final)
  need register; load_node
  /usr/bin/python3 -I "$HELPER" a20 --uid "$WF_UID" --gid "$WF_GID" | tee -a "$EVF" || die A20 "independent reader at the end"
  doctor_rows > "$G1/work/doctor-final.txt" || true
  ev 3 OBSERVED "doctor at the end: $(head -1 "$G1/work/doctor-final.txt"); runtime_identity $(grep '^runtime_identity|' "$G1/work/doctor-final.txt" | cut -d'|' -f2); egress $(grep '^egress|' "$G1/work/doctor-final.txt" | cut -d'|' -f2)"
  LEFT="$(wfdocker ps -a --format '{{.Names}}' | grep -E '^wf-(egr|fwd|sbx|wrk|egv|hand)' | tr '\n' ' ' || true)"
  NETS="$(wfdocker network ls --format '{{.Name}}' | grep -E '^wf-' | tr '\n' ' ' || true)"
  VOLS="$(wfdocker volume ls --format '{{.Name}}' | grep -E '^wf-(egv|ws|in|out)' | tr '\n' ' ' || true)"
  PROBES=$(( $(wfdocker ps -aq --filter label=wf.g1 | wc -l) + $(wfdocker ps -aq --filter label=wf.t14 | wc -l) ))
  if [ -z "$LEFT$NETS$VOLS" ] && [ "$PROBES" = 0 ]; then ev 5.7 PASS "nothing of an attempt or a suite is left on the node's daemon (no wf-egr/wf-fwd/wf-sbx/wf-egv container, wf-* bridge or volume)"
  else die 5.7 "left on the node daemon: containers [$LEFT] networks [$NETS] volumes [$VOLS] probes $PROBES"; fi
  ev final OBSERVED "node daemon images: $(wfdocker image ls --digests --format '{{.ID}}' | sort -u | tr '\n' ' ')"
  mark final
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
k8)
  need final k7 a1; load_node
  skip_if_done k8
  fn credential remove "$SLOT" > "$G1/work/cred-rm.json" || die K8 "credential remove: $(head -c 300 "$G1/work/cred-rm.json")"
  [ "$(fn credential status "$SLOT" | jq_py result.state)" = absent ] || die K8 "status is not absent after remove"
  ev K8 PASS "credential remove $SLOT: status absent"
  systemctl restart wellforge-node.service || true
  sleep 40
  ev K8 OBSERVED "after a restart without the slot: $(systemctl show wellforge-node.service -p ActiveState,SubState,Result,ExecMainStatus,NRestarts | tr '\n' ' '); status phase $(status_phase || echo none)"
  DOC="$(doctor_rows | grep -E '^(service:wellforge-node|credential)' | tr '\n' ' ' || true)"
  ev K8 OBSERVED "doctor: $DOC"
  case "$DOC" in *credential_unavailable*) ev K8 PASS "the vault copy is gone: the service does not start without the slot (credential_unavailable), nothing can be delivered" ;;
    *) die K8 "doctor does not report credential_unavailable after the removal" ;; esac
  ev K8 OBSERVED "authorization records: $(for f in /etc/wellforge/attempt-authorizations/*.json; do [ -e "$f" ] && /usr/bin/python3 -I -c 'import json,sys,time; r=json.load(open(sys.argv[1])); print(r["record_id"][:8], r["expires_at"], "expired" if r["expires_at"] < time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) else "not yet expired")' "$f"; done | tr '\n' ' ')"
  ev K8 BLOCKED "'a new authorized attempt is refused credential_unavailable' and the kept consumption rows need a dispatched attempt (gap G-A)"
  mark k8
  ;;
# ════════════════════════════════════════════════════════════════════════════════════════════════════
summary)
  cat "$EVF"
  printf 'G1 SUMMARY'; for r in PASS FAIL BLOCKED OBSERVED NOT-RUN INFO; do printf ' %s=%s' "$r" "$(grep -c "^G1-EVIDENCE [^ ]* $r " "$EVF" || true)"; done; echo
  ;;
*)
  sed -n '2,40p' "$0" | sed 's/^# \{0,1\}//'
  exit 2
  ;;
esac
