#!/usr/bin/env bash
# WF-008B T9: the REAL Linux install, as a CI job (plan §9, rows AC-1..AC-5, AC-7.1, AC-7.2: the "real: CI Linux job" cells).
#
# This script PROVISIONS THE MACHINE IT RUNS ON: it creates users and groups, writes under /opt, /etc and /var/lib, enables
# lingering, installs systemd units and removes all of it again. It runs only inside a GitHub-hosted runner (an ephemeral VM)
# and refuses anywhere else. Never run it on a workstation.
#
# It drives the same commands an administrator would run (docs/NODE-PROVISIONING.md is generated from `forge-node plan`):
#   stage -> plan -> the privileged copy and the B1 checks (exactly the printed lines) -> install -> credential set ->
#   doctor/verify -> A20 kernel credentials and actual access (fail-closed on a real membership) -> verify after tamper ->
#   restart behaviour -> session survival -> permission probes -> leak scan -> uninstall.
# Every phase prints `E2E-EVIDENCE <AC> | <what> | <observed>` lines for specs/20261211-autonomous-deployment/evidence.md. A check that
# fails is recorded and the run continues (so one run shows every gap); the exit status is non-zero if ANY check failed. No check
# is weakened: an expected-to-fail step is asserted to fail for the stated reason, never skipped.
#
# Synthetic credentials only (`wf-synthetic-<random>`), held in shell variables that are never exported or placed in argv; they
# reach the product through stdin. Nothing here prints a value.
set -uo pipefail
umask 022

[ "${GITHUB_ACTIONS:-}" = "true" ] && [ "${RUNNER_ENVIRONMENT:-}" = "github-hosted" ] \
  || { echo "refusing: this script provisions the machine it runs on and runs only on a GitHub-hosted runner" >&2; exit 2; }
[ "$(id -u)" != 0 ] || { echo "refusing: run as the unprivileged runner user (the product is driven through sudo, as an operator would)" >&2; exit 2; }
sudo -n true || { echo "refusing: passwordless sudo is required" >&2; exit 2; }

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# The first stage judges the script's parent chain too (no ACL, nothing group/other-writable), and the runner's checkout sits under
# /home (which carries an ACL): stage from a copy of the checkout under a root-owned parent.
sudo install -d -m 0755 -o "$(id -u)" -g "$(id -g)" /usr/local/wf-stage
cp -a "$REPO" /usr/local/wf-stage/repo
FNSRC="/usr/local/wf-stage/repo/wellforge-plugin/scripts/forge-node.py"
WORK="$(mktemp -d "${RUNNER_TEMP:-/var/tmp}/forgenode-e2e.XXXXXX")"
mkdir -p "$WORK/home"
OP="$(id -un)"
FAILS=()

# ── output helpers ───────────────────────────────────────────────────────────────────────────────────
say() { printf '%s\n' "$*"; }
group() { printf '::group::%s\n' "$*"; }
endgroup() { printf '::endgroup::\n'; }
ev() { printf 'E2E-EVIDENCE %s | %s | %s\n' "$1" "$2" "$3"; }
fail() { FAILS+=("$1"); printf '::error::E2E FAIL: %s\n' "$1"; }
# die MSG: a failure after which nothing later can mean anything
die() { fail "$1"; printf 'E2E RESULT: aborted, %d check(s) FAILED\n' "${#FAILS[@]}"; exit 1; }
# assert DESC cmd...   (the command's output is shown; its status decides)
assert() { local d="$1"; shift; if "$@"; then say "PASS: $d"; else fail "$d"; return 1; fi; }
# cleanenv cmd...      (what a first-stage-clean caller looks like: nothing inherited)
cleanenv() { env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin HOME="$WORK/home" "$@"; }
# wait_for SECONDS DESC cmd...
wait_for() { local n="$1" d="$2"; shift 2; local i; for ((i = 0; i < n; i++)); do "$@" >/dev/null 2>&1 && return 0; sleep 1; done; say "timeout after ${n}s: $d"; return 1; }
jget() { python3 -c 'import json,sys; d=json.load(sys.stdin)
for k in sys.argv[1].split("."): d=d[k]
print(d)' "$1"; }

# systemctl in the service user's manager. sudo keeps the runner's XDG_RUNTIME_DIR, which the user's own bus then rejects ("owned by uid 1001").
uctl() { sudo env -u XDG_RUNTIME_DIR -u DBUS_SESSION_BUS_ADDRESS systemctl --user --machine=wellforge@.host "$@"; }

# On any failure, show what an engineer would look at first (no value can be in these: they never reach a journal, see step 14).
diag() {
  [ "${#FAILS[@]}" -ne 0 ] || return 0
  printf '::group::DIAGNOSTICS (some check failed)\n'
  for u in wellforge-node.service "user@${WF_UID:-0}.service"; do sudo systemctl status "$u" --no-pager -l 2>&1 | head -25; done
  uctl status wellforge-docker.service --no-pager -l 2>&1 | head -25
  sudo journalctl -u wellforge-node.service --no-pager -n 60 2>&1 | tail -60
  [ -n "${WF_UID:-}" ] && sudo journalctl "_UID=$WF_UID" --no-pager -n 120 2>&1 | tail -120
  sudo journalctl -u "user@${WF_UID:-0}.service" --no-pager -n 40 2>&1 | tail -40
  sudo cat /run/wellforge/status.json 2>&1 | head -30
  sudo ls -lA /run/wellforge /var/lib/wellforge /var/lib/wellforge/state /etc/wellforge /opt/wellforge 2>&1 | head -60
  printf '::endgroup::\n'
}
trap diag EXIT

# Synthetic values (random, never exported, never in argv or output).
PROOF_VALUE="wf-synthetic-$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
API_VALUE="wf-synthetic-$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
PROOF_SHA="$(printf '%s' "$PROOF_VALUE" | sha256sum | cut -c1-64)"
SLOT_API=ANTHROPIC_API_KEY
SLOT_PROOF=WELLFORGE_PROOF_TOKEN
SLOT_ARGS=(--slot "$SLOT_API:harness:claude-code" --slot "$SLOT_PROOF:proof:synthetic")

# ── 0. what this runs against ────────────────────────────────────────────────────────────────────────
group "0. environment"
uname -a; grep PRETTY_NAME /etc/os-release; id
systemctl --version | head -1
systemd-creds --version | head -1 || true
cleanenv /usr/bin/python3 --version
env | grep -E '^(PYTHON|LD_|DYLD_)' | sed 's/=.*/=<set>/' || say "no PYTHON*/LD_*/DYLD_* variable in this environment"
say "operator: $OP; work dir: $WORK"
endgroup

# ── 1. canary image Id (the runner's own daemon is only a source of the Id; the node's daemon is pulled separately) ───
group "1. the canary fixture (a CI-only test fixture, not a published worker image)"
BASE_DIGEST="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["base_image_digest"])' "$REPO/adapters/worker-image/definition.json")"
BASE_REF="python@${BASE_DIGEST}"
say "canary fixture: $BASE_REF (no published worker image exists; WF-008A's canary only needs an image with sleep)"
endgroup

# ── 2. stage (non-privileged, clean interpreter) ─────────────────────────────────────────────────────
group "2. stage a Linux bundle"
BUNDLE="$WORK/bundle"
assert "first stage passes with a clean environment" cleanenv /usr/bin/python3 -I -S -B "$FNSRC" check || die "first stage"
cleanenv /usr/bin/python3 -I -S -B "$FNSRC" stage --out "$BUNDLE" --cache "$WORK/cache" > "$WORK/stage.json" || { cat "$WORK/stage.json"; die "stage"; }
head -c 1500 "$WORK/stage.json"; echo
DIGEST="$(sha256sum "$BUNDLE/SHA256SUMS" | cut -c1-64)"
ev AC-1 "bundle digest (linux x86_64, staged in this job)" "$DIGEST"
endgroup

# ── 3. plan, and the exact privileged provisioning lines ─────────────────────────────────────────────
group "3. plan"
AUTH="forgenode-linux-e2e CI run ${GITHUB_RUN_ID:-local}"
cleanenv /usr/bin/python3 -I -S -B "$FNSRC" plan --bundle "$BUNDLE" --digest "$DIGEST" --operator "$OP" --authorized-by "$AUTH" \
  "${SLOT_ARGS[@]}" > "$WORK/plan.json" || { cat "$WORK/plan.json"; die "plan"; }
python3 - "$WORK/plan.json" "$WORK/commands.txt" <<'EOF'
import json, sys
d = json.load(open(sys.argv[1]))
open(sys.argv[2], "w").write("".join(c + "\n" for c in d["commands"]))
print("steps:")
for s in d["steps"]:
    print("  " + s.split(" path=")[0][:150])
EOF
RID="$(jget configuration.release_id < "$WORK/plan.json")"
PYVER="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["python_version"])' "$BUNDLE/release.json")"
say "release id: $RID; interpreter: $PYVER"
PY="/opt/wellforge/python/$PYVER/bin/python3.13"
FNS="/opt/wellforge/releases/$RID/wellforge/forge-node.py"
# DEVIATION from the printed lines and docs (reported as a finding): `-B` is added to every root invocation of the bundled python. With
# `-I -S` alone the interpreter writes encodings/__pycache__/*.pyc into the root-owned tree at start-up (before forge-node.py can set
# sys.dont_write_bytecode), and those files are then "extra" to the installer's re-check and to `verify`.
fn() { sudo "$PY" -I -S -B "$FNS" "$@"; }
endgroup

group "4. the provisioning lines (copy into incoming, B1 checks), exactly as printed by plan"
mapfile -t LINES < "$WORK/commands.txt"
N=${#LINES[@]}
for ((i = 0; i < N - 1; i++)); do
  say "+ ${LINES[$i]}"
  bash -c "${LINES[$i]}" || die "provisioning line $((i + 1)) of $((N - 1)) failed: ${LINES[$i]}"
done
INSTALL_LINE="${LINES[$((N - 1))]//python3.13 -I -S /python3.13 -I -S -B } ${SLOT_ARGS[*]}"
ev AC-1 "B1 checks on the copied bundle (no symlink or special file, inventory == SHA256SUMS, sha256sum -c, digest == CI digest)" "$((N - 1)) lines passed or recorded above"
# a tampered copy must fail the same checks (AC-3, the bundle half): plant a symlink and an extra file in a throwaway copy
TAMP="$WORK/tampered"; cp -r "$BUNDLE" "$TAMP"; ln -s /etc/passwd "$TAMP/wellforge/planted-link"; : > "$TAMP/wellforge/extra-module.py"
if [ -n "$(cd "$TAMP" && find . -type l)" ]; then ev AC-3 "tampered bundle: symlink check" "caught (find -type l printed a path)"; else fail "tampered bundle: symlink not caught"; fi
rm -f "$TAMP/wellforge/planted-link"
if [ "$(cd "$TAMP" && find . -type f ! -path ./SHA256SUMS | LC_ALL=C sort)" != "$(cut -c 67- "$TAMP/SHA256SUMS")" ]; then
  ev AC-3 "tampered bundle: inventory check" "caught (file list differs from SHA256SUMS)"; else fail "tampered bundle: extra file not caught"; fi
rm -rf "$TAMP"
endgroup

# ── 5. install (A13: stops once the runtime is up; the control-plane service is not loaded yet) ─────────
group "5. install, inside a transient scope standing for the provisioning session"
bash -c "/usr/bin/sudo /usr/bin/systemd-run --scope --quiet --unit=wf-e2e-provisioning-session ${INSTALL_LINE#/usr/bin/sudo }" > "$WORK/install.out" 2> "$WORK/install.err"; RC1=$?
head -c 6000 "$WORK/install.out"; sed 's/^/stderr: /' "$WORK/install.err" | tail -20
say "install exit status: $RC1"
WF_UID="$(id -u wellforge 2>/dev/null || echo)"
if [ -z "$WF_UID" ]; then tail -5 "$WORK/install.err"; die "install did not create the service identity"; fi
assert "install exit 0" test "$RC1" = 0
ev AC-2 "service identity created by install" "$(getent passwd wellforge | cut -d: -f1,3,4,6,7) | groups: $(id -nG wellforge) | ops group: $(getent group wellforge-ops)"
ev AC-2 "subordinate id range" "$(grep '^wellforge:' /etc/subuid /etc/subgid | tr '\n' ' ')"
ev AC-1 "install outcome (stops at the runtime, node service not loaded)" "exit $RC1; wellforge-node.service: $(sudo systemctl is-enabled wellforge-node.service 2>&1 | head -1)/$(sudo systemctl is-active wellforge-node.service 2>&1 | head -1)"
wfdocker() { (cd / && sudo -u wellforge env -i HOME=/var/lib/wellforge/home PATH=/usr/bin:/bin XDG_RUNTIME_DIR="/run/user/$WF_UID" \
  DOCKER_HOST="unix:///run/user/$WF_UID/docker.sock" docker "$@"); }
SOCK="/run/user/$WF_UID/docker.sock"
# sockcheck: the runtime socket against WF-008A's rootless-runtime contract (fs.check_socket_path: a trusted parent chain; a
# socket leaf, not a link; owner = the service uid; no group/other write), made exact for this node, NUMERIC ids only:
# mode exactly 0600, no POSIX ACL, and a group that is either the service gid or a subordinate gid that (a) lies in the
# account's validated /etc/subgid allocation (root-owned file, not group/other-writable, range >= 100000 and not containing
# the service gid: the product's runtimeid rule) and (b) is the image of a gid through the LIVE dockerd's gid_map (rootless
# dockerd chowns its socket to a group inside its namespace: on the runner that is gid 117 inside, 1000000116 outside).
# It only reads; it never changes ownership or mode. Prints one SOCKET: line; exit 0 = conforms.
sockcheck() { sudo python3 -I -S - "$SOCK" "$(id -u wellforge)" "$(id -g wellforge)" wellforge <<'PYSOCK'
import os, stat, sys
path, uid, gid, user = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
def bad(msg):
    print("SOCKET: %s NOT-OK: %s" % (path, msg)); sys.exit(1)
cur = "/"
for comp in [c for c in path.split("/") if c][:-1]:
    cur = os.path.join(cur, comp); st = os.lstat(cur)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        bad("parent %s is not a real directory" % cur)
    if st.st_uid not in (0, uid) or st.st_mode & 0o022:
        bad("parent %s uid %d mode %04o (must be root or the service uid, no group/other write)" % (cur, st.st_uid, st.st_mode & 0o7777))
try:
    st = os.lstat(path)
except FileNotFoundError:
    bad("missing")
if stat.S_ISLNK(st.st_mode):
    bad("symlink")
if not stat.S_ISSOCK(st.st_mode):
    bad("not a socket")
if st.st_uid != uid:
    bad("owner uid %d, expected the service uid %d" % (st.st_uid, uid))
if st.st_mode & 0o7777 != 0o600:
    bad("mode %04o, expected 0600" % (st.st_mode & 0o7777))
try:
    xa = os.listxattr(path, follow_symlinks=False)
except OSError as e:
    xa = [] if e.errno in (95, 61) else bad("xattrs unreadable: %s" % e)
if any(x.startswith("system.posix_acl") for x in xa):
    bad("POSIX ACL present %s" % xa)
g = st.st_gid
if g == gid:
    cls = "service gid %d" % g
else:
    try:
        fd = os.open("/etc/subgid", os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as e:
        bad("gid %d is not the service gid %d and /etc/subgid is unreadable: %s" % (g, gid, e))
    fs = os.fstat(fd)
    if not stat.S_ISREG(fs.st_mode) or fs.st_uid != 0 or fs.st_mode & 0o022:
        bad("/etc/subgid is not a root-owned file closed to group/other writes")
    alloc = []
    for line in os.read(fd, 1 << 16).decode().splitlines():
        p = line.strip().split(":")
        if len(p) == 3 and p[0] in (user, str(uid)) and p[1].isdigit() and p[2].isdigit():
            a, n = int(p[1]), int(p[2])
            if n < 1 or a < 100000 or a + n > 4294967295 or a <= gid < a + n:
                bad("unsafe subordinate range %d:%d" % (a, n))
            alloc.append((a, n))
    os.close(fd)
    if not any(a <= g < a + n for a, n in alloc):
        bad("gid %d is neither the service gid %d nor in its subordinate allocation %s" % (g, gid, alloc))
    ucg = "/user.slice/user-%d.slice/user@%d.service/" % (uid, uid)
    hits = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            if open("/proc/%s/comm" % d).read().strip() != "dockerd":
                continue
            cg = [l[3:] for l in open("/proc/%s/cgroup" % d).read().splitlines() if l.startswith("0::")]
            if not cg or not cg[0].startswith(ucg):
                continue
            rows = [tuple(map(int, l.split())) for l in open("/proc/%s/gid_map" % d).read().splitlines() if l.strip()]
        except (FileNotFoundError, ProcessLookupError):
            continue
        for inside, outside, cnt in rows:
            if outside <= g < outside + cnt and any(a <= outside and outside + cnt <= a + n for a, n in alloc):
                hits.append("dockerd pid %s maps inside gid %d -> %d (row %d %d %d)" % (d, inside + g - outside, g, inside, outside, cnt))
    if not hits:
        bad("gid %d is not mapped by the service account's live dockerd from its subordinate allocation" % g)
    cls = "subordinate gid %d: %s" % (g, "; ".join(hits))
print("SOCKET: %s OK: uid %d (service), mode 0600, no ACL, parent chain trusted, group = %s" % (path, st.st_uid, cls))
PYSOCK
}
# endpoint identity: the daemon's engine ID (persisted in its data root) must be the same daemon across every restart
daemon_id() { wfdocker info --format '{{.ID}}' 2>/dev/null; }
sudo systemctl status "user@$WF_UID.service" --no-pager -l | head -12 || true
uctl status wellforge-docker.service --no-pager -l 2>&1 | head -25 || true
wait_for 180 "the node's own daemon answers" wfdocker version || fail "the node's daemon did not come up"
sudo stat -c 'socket %n mode=%a owner=%U:%G' "$SOCK" || true
wfdocker info --format 'security={{.SecurityOptions}} driver={{.Driver}} cgroup={{.CgroupDriver}}/{{.CgroupVersion}} root={{.DockerRootDir}}' || fail "node daemon info"
if wfdocker info --format '{{.SecurityOptions}}' | grep -q rootless; then ev AC-4 "dockerd of the service identity is rootless" "$(wfdocker info --format 'security={{.SecurityOptions}}')"; else fail "dockerd is not rootless"; fi
# WF-008C amendment (image store): the EFFECTIVE store, from the daemon's own /info (not the file): Driver overlay2 and no
# containerd snapshotter; the root-owned configuration and the --config-file argument on the running dockerd as evidence
# store_of: one line `CLASSIC|NOT-CLASSIC Driver=<d> DriverStatus=<json>` from `docker info` JSON on stdin; exit 0 = classic
store_of() { python3 -I -S -c 'import json, sys
i = json.load(sys.stdin); d = i.get("Driver"); s = i.get("DriverStatus")
rows = s if isinstance(s, list) and all(isinstance(r, list) and len(r) == 2 and all(isinstance(x, str) for x in r) for r in s) else None
snap = [r for r in (rows or []) if r[0].strip().lower() == "driver-type" or "io.containerd.snapshotter" in r[0] + r[1]]
ok = d == "overlay2" and rows is not None and not snap
print("%s Driver=%s DriverStatus=%s" % ("CLASSIC" if ok else "NOT-CLASSIC", d, json.dumps(s)))
sys.exit(0 if ok else 1)'; }
STORE5="$(wfdocker info --format '{{json .}}' | store_of)"; STORE5RC=$?; say "image store: $STORE5"
assert "the node's dockerd runs the classic image store (Driver overlay2, no containerd snapshotter): $STORE5" test "$STORE5RC" = 0
ev AC-4 "node daemon image store (effective, /info)" "$STORE5"
ev AC-4 "node daemon configuration" "$(sudo stat -c '%n %a %U:%G' /etc/wellforge/docker-daemon.json 2>&1) sha256 $(sudo sha256sum /etc/wellforge/docker-daemon.json 2>&1 | cut -c1-64); dockerd argv: $(pgrep -u "$WF_UID" -a -x dockerd 2>&1 | cut -d' ' -f2- | head -1)"
assert "the running dockerd reads the root-owned configuration (--config-file)" bash -c "pgrep -u '$WF_UID' -a -x dockerd | grep -q -- '--config-file=/etc/wellforge/docker-daemon.json'"
SCK5="$(sockcheck 2>&1)"; SCK5RC=$?; say "$SCK5"
assert "the runtime socket conforms (numeric owner = service uid, 0600 set by the unit's ExecStartPost, no ACL, trusted chain, group = service gid or a mapped subordinate gid)" test "$SCK5RC" = 0
ev AC-4 "runtime socket after install" "$SCK5"
DAEMON_ID0="$(daemon_id)"
assert "the node's daemon reports an engine ID (endpoint identity): $DAEMON_ID0" test -n "$DAEMON_ID0"
endgroup

group "6. canary fixture into the node's own daemon, and the image-pull negatives"
wfdocker pull --quiet "$BASE_REF" >/dev/null || fail "pull the canary fixture as the service identity (docker CLI, test fixture)"
CANARY="$(wfdocker image inspect --format '{{.Id}}' "$BASE_REF")"
say "canary Id in the node's daemon: $CANARY"
if ! [[ "$CANARY" =~ ^sha256:[0-9a-f]{64}$ ]]; then die "canary Id is not sha256:<64 hex>: $CANARY"; fi
ev AC-7.2 "canary image in the node's daemon (TEST FIXTURE: the pinned python base pulled with the docker CLI as the service user; no worker image is published)" "$CANARY"
say "--- forge-node image pull as the service user: a plain base image has no WF-008A provenance labels, so it must be refused"
(cd / && sudo -u wellforge "$PY" -I -S -B "$FNS" image pull "$BASE_REF") 2>&1 | tee "$WORK/pull.out" > /dev/null; PRC=${PIPESTATUS[0]}
head -c 1200 "$WORK/pull.out"
if [ "$PRC" != 0 ] && grep -q '"code": "artifact_unverified"' "$WORK/pull.out"; then
  ev AC-7.2 "image pull of an image without provenance labels, as the service user" "refused: exit $PRC, $(python3 -c 'import json,sys; d=json.load(open(sys.argv[1]))["error"]; print(d["code"], d.get("detail",{}).get("reason"))' "$WORK/pull.out" 2>/dev/null)"
else fail "image pull of an unlabelled image was not refused with artifact_unverified (exit $PRC)"; fi
say "--- forge-node image pull as root: refused (the record belongs to the service identity)"
fn image pull "$BASE_REF" 2>&1 | tee "$WORK/pullroot.out" > /dev/null; PRC2=${PIPESTATUS[0]}
head -c 800 "$WORK/pullroot.out"
if [ "$PRC2" != 0 ] && grep -q '"code": "identity_conflict"' "$WORK/pullroot.out"; then
  ev AC-2 "image pull as root" "refused: exit $PRC2, identity_conflict (not_service_identity)"
else fail "image pull as root was not refused with identity_conflict (exit $PRC2)"; fi
endgroup

group "7. credentials: systemd-creds round trip with synthetic values (value on stdin only)"
printf '%s' "$PROOF_VALUE" | fn credential set "$SLOT_PROOF" || fail "credential set $SLOT_PROOF"
printf '%s' "$API_VALUE" | fn credential set "$SLOT_API" || fail "credential set $SLOT_API"
fn credential status "$SLOT_PROOF" || true
sudo ls -l /etc/wellforge/credentials/
sudo stat -c '%a %U:%G %n' /etc/wellforge/credentials /etc/wellforge/credentials/*.cred
# decrypt and compare by hash only: the value never reaches output
RT_SHA="$(sudo systemd-creds decrypt --name="wellforge_$SLOT_PROOF.cred" "/etc/wellforge/credentials/$SLOT_PROOF.cred" - 2>/dev/null | sha256sum | cut -c1-64)"
assert "systemd-creds round trip: decrypt(encrypt(value)) has the value's sha256" test "$RT_SHA" = "$PROOF_SHA"
CIPHER_HITS="$(printf '%s\n%s\n' "$PROOF_VALUE" "$(printf '%s' "$PROOF_VALUE" | base64 -w0)" | sudo grep -a -c -F -f - "/etc/wellforge/credentials/$SLOT_PROOF.cred" || true)"
assert "the .cred file holds neither the value nor its base64" test "${CIPHER_HITS:-0}" = 0
ev AC-7.1 "systemd-creds round trip (synthetic value)" "decrypt sha256 == value sha256: $([ "$RT_SHA" = "$PROOF_SHA" ] && echo yes || echo NO); ciphertext contains value: ${CIPHER_HITS:-0} hits"
endgroup

group "8. register-runtime (WF-008A registration with the canary Id as the service uid), then the node service is loaded"
bash -c "/usr/bin/sudo /usr/bin/systemd-run --scope --quiet --unit=wf-e2e-provisioning-session-2 $PY -I -S -B $FNS register-runtime --canary-image $CANARY --authorized-by '$AUTH'" > "$WORK/register.out" 2> "$WORK/register.err"; RC2=$?
head -c 4000 "$WORK/register.out"; sed 's/^/stderr: /' "$WORK/register.err" | tail -20
say "register-runtime exit status: $RC2"
assert "register-runtime completed (exit 0)" test "$RC2" = 0
endgroup

status_json() { sudo cat /run/wellforge/status.json 2>/dev/null; }
status_phase() { status_json | python3 -c 'import json,sys; print(json.load(sys.stdin)["phase"])' 2>/dev/null; }
unit_show() { sudo systemctl show wellforge-node.service -p ActiveState,SubState,Result,ExecMainStatus,NRestarts,MainPID,ActiveEnterTimestampMonotonic | tr '\n' ' '; echo; }
phase_is() { [ "$(status_phase)" = "$1" ]; }

group "9. the service is up: status, doctor, verify"
wait_for 120 "status phase ready" phase_is ready || { unit_show; sudo journalctl -u wellforge-node.service --no-pager -n 40; fail "service did not reach phase ready"; }
status_json
unit_show
PROOF_GOT="$(status_json | python3 -c 'import json,sys; print(json.load(sys.stdin).get("proof",{}).get("sha256",""))')"
assert "the service decrypted the credential systemd delivered (status proof.sha256 == sha256(value))" test "$PROOF_GOT" = "$PROOF_SHA"
ev AC-7.1 "LoadCredentialEncrypted delivers the decrypted value to the service" "status.proof.sha256 matches: $([ "$PROOF_GOT" = "$PROOF_SHA" ] && echo yes || echo NO); credentials loaded (names): $(status_json | python3 -c 'import json,sys; print(json.load(sys.stdin)["credentials"])')"
ev AC-2 "real check_invocation against the created identity" "service reached phase ready as $(sudo ps -o user= -p "$(sudo systemctl show -p MainPID --value wellforge-node.service)") (node.load + check_invocation(scheduler, unattended))"
say "--- doctor (root)"; fn doctor; DR=$?; ev AC-1 "doctor as root" "exit $DR"
say "--- doctor --json (root), summary"; fn doctor --json | python3 -c 'import json,sys; d=json.load(sys.stdin); print("ok=%s" % d["ok"]); [print("  %-28s %-12s %s" % (c["name"], c["outcome"], c["detail"][:110])) for c in d["checks"]]'
# This job installs a node with no WF-008C execution pieces (the private linux/arm64 images cannot run on this x86 runner, and
# it sets no adapters): since the installed-node wiring (WF-008C G-A) doctor rightly reports those capability rows as FAIL,
# each with its fix, so the overall exit is non-zero BY DESIGN here. Asserted exactly: every row that is not a capability is
# ok, and every capability row is ok or a FAIL that names its closed reason word (the detail's first word; a reason outside
# doctor's code registry is not repeated as `code`, CI run 49272372774) and an action. A capability that is wired and ok, and the
# whole doctor ok, are asserted by the forgenode-installed-acceptance job (linux/arm64, images pulled, adapters set).
# Two independent checks (CI run 49280151093: under pipefail a doctor | judge pipeline took doctor's own exit, which is
# rightly non-zero here). (1) doctor's exit status is exactly its contract for these findings: 1 (not ok), never 0 and
# never a crash (2+), and its JSON says ok=false. (2) the structured findings, judged from the saved JSON.
fn doctor --json > "$WORK/doctor.json"; DJX=$?
DOCROWS="$(python3 -c 'import json,sys
d = json.load(open(sys.argv[1]))
bad = [c["name"] for c in d["checks"] if not c["name"].startswith("capability:") and c["outcome"] != "ok"]
cap = [c for c in d["checks"] if c["name"].startswith("capability:")]
badcap = [c["name"] for c in cap if c["outcome"] != "ok" and not (c["outcome"] == "fail" and c.get("action") and c.get("detail", "").split(" ")[0].replace("_", "").isalpha())]
failing = [c["name"] for c in cap if c["outcome"] != "ok"]
print("ok=%s non-capability-not-ok=%s capability-without-action=%s capabilities=%s" % (d.get("ok"), bad, badcap, [(c["name"], c["outcome"], c.get("code")) for c in cap]))
sys.exit(0 if cap and failing and d.get("ok") is False and not bad and not badcap else 1)' "$WORK/doctor.json")"; DRC=$?
say "doctor exit $DJX; rows: $DOCROWS"
assert "doctor (root) exits 1 (not ok: the WF-008C capability rows fail on this node), never 0 and never a crash" test "$DJX" = 1
assert "doctor (root): ok=false, every non-capability row ok, every capability row ok or a FAIL with its reason and action" test "$DRC" = 0
ev AC-1 "doctor as root, by row (no WF-008C execution pieces on this node)" "exit $DJX; $DOCROWS"
say "--- doctor as the operator (not root): unreadable items must be 'unverifiable', never ok"
cleanenv "$PY" -I -S -B "$FNS" doctor | head -30 || true
say "--- verify (root)"; fn verify > "$WORK/verify.out"; VR=$?; head -c 3000 "$WORK/verify.out"
assert "verify (root) is clean" test "$VR" = 0
ev AC-1 "verify" "exit $VR; $(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print("findings:", len(d["findings"]))' "$WORK/verify.out" 2>/dev/null)"
endgroup

# ── 9b. A20: KERNEL credentials of the node and its rootless runtime; actual access, positive and negative controls ───
# systemd's User= runs initgroups() (the account database, NSS and PAM decide the supplementary groups) and an empty
# SupplementaryGroups= keeps that list: configuration is not evidence. (1) an independent reader (this script, not the
# product) reads /proc for every process in the node unit, the service account's user manager and anything running as the
# account elsewhere; (2) real reads of mode-0040 files through the three launch paths (the node unit's mechanism, the user
# manager that runs dockerd, a container of the node's own daemon), with a positive control that proves the files detect a
# membership; (3) fail-closed: a real membership change is refused by the service (own credential, then the runtime's) and
# by doctor, and the node comes back once it is removed.
group "9b. A20 kernel credentials (independent /proc reader), actual access controls, fail-closed on a membership"
WF_GID="$(id -g wellforge)"
idreader() { sudo python3 -I -S - "$WF_UID" "$WF_GID" <<'PYREADER'
import os, sys
uid, gid = int(sys.argv[1]), int(sys.argv[2])
def ranges(path, reserved):
    out = []
    for line in open(path):
        p = line.strip().split(":")
        if len(p) == 3 and p[0] in ("wellforge", str(uid)):
            s, n = int(p[1]), int(p[2])
            if n < 1 or s < 100000 or s + n > 4294967295 or s <= reserved < s + n:
                sys.exit("READER: unsafe subordinate range %s:%d:%d" % (path, s, n))
            out.append((s, n))
    return out
su, sg = ranges("/etc/subuid", uid), ranges("/etc/subgid", gid)
inr = lambda v, one, rs: v == one or any(s <= v < s + n for s, n in rs)
node, ucg = "/system.slice/wellforge-node.service", "/user.slice/user-%d.slice/user@%d.service" % (uid, uid)
under = lambda cg, p: cg == p or cg.startswith(p + "/")
bad, names, n = [], set(), 0
for d in sorted(os.listdir("/proc"), key=lambda x: (len(x), x)):
    if not d.isdigit():
        continue
    try:
        st = dict(l.partition(":")[::2] for l in open("/proc/%s/status" % d).read().splitlines())
        cg = [l[3:] for l in open("/proc/%s/cgroup" % d).read().splitlines() if l.startswith("0::")][0]
        um = [tuple(map(int, l.split())) for l in open("/proc/%s/uid_map" % d).read().splitlines() if l.strip()]
        gm = [tuple(map(int, l.split())) for l in open("/proc/%s/gid_map" % d).read().splitlines() if l.strip()]
    except (FileNotFoundError, ProcessLookupError):
        continue
    except IndexError:
        sys.exit("READER: pid %s has no cgroup v2 line: unverifiable" % d)
    uids, gids = list(map(int, st["Uid"].split())), list(map(int, st["Gid"].split()))
    groups = sorted(map(int, st["Groups"].split()))
    capprm, capeff = int(st["CapPrm"].strip(), 16), int(st["CapEff"].strip(), 16)
    host = um == [(0, 0, 4294967295)] and gm == [(0, 0, 4294967295)]
    mine = under(cg, node) or under(cg, ucg) or any(inr(v, uid, su) for v in uids) or any(inr(v, gid, sg) for v in gids + groups)
    if not mine:
        continue
    n += 1
    name = st["Name"].strip()
    if host:
        ok = (under(cg, node) or under(cg, ucg)) and uids == [uid] * 4 and gids == [gid] * 4 and set(groups) <= {gid} \
            and capprm == 0 and capeff == 0
    else:
        maps = all(c == 1 and o == uid or any(s <= o and o + c <= s + k for s, k in su) for _, o, c in um) and \
            all(c == 1 and o == gid or any(s <= o and o + c <= s + k for s, k in sg) for _, o, c in gm)
        ok = maps and under(cg, ucg) and all(inr(v, uid, su) for v in uids) and all(inr(v, gid, sg) for v in gids + groups)
    if ok:
        names.add("node" if under(cg, node) else "user_manager" if under(cg, ucg + "/init.scope") and name == "systemd" else name)
    print("%-7s %-16s %-6s uid=%s gid=%s groups=%s capprm=%x capeff=%x %s %s" % (
        d, name, "host" if host else "userns", ",".join(map(str, sorted(set(uids)))), ",".join(map(str, sorted(set(gids)))),
        ",".join(map(str, groups)) or "-", capprm, capeff, cg, "OK" if ok else "NOT-OK"))
    if not ok:
        bad.append(d)
missing = [x for x in ("node", "user_manager", "rootlesskit", "dockerd", "containerd") if x not in names]
print("READER: %d in-scope process(es); not ok: %s; missing: %s" % (n, bad or "none", missing or "none"))
sys.exit(1 if bad or missing else 0)
PYREADER
}
say "--- (1) independent /proc reader: every process of the node, its user manager and rootless runtime"
idreader > "$WORK/ids.txt" 2>&1; IDR=$?
cat "$WORK/ids.txt"
assert "A20 independent reader: every in-scope process is exactly the service identity (host namespace: uid/gid $WF_UID:$WF_GID, no other group, no capability; user namespace: within the subordinate ranges), and the node, user manager, rootlesskit, dockerd and containerd are present" test "$IDR" = 0
ev A20 "kernel credentials (independent /proc reader)" "$(tail -1 "$WORK/ids.txt"); groups seen: $(awk '{for(i=1;i<=NF;i++) if ($i ~ /^groups=/) print $i}' "$WORK/ids.txt" | sort -u | tr '\n' ' ')"
RIDOC="$(fn doctor --json | python3 -c 'import json,sys; d=json.load(sys.stdin); c=[c for c in d["checks"] if c["name"]=="runtime_identity"][0]; print(c["outcome"], "|", c["detail"])')"
say "doctor runtime_identity: $RIDOC"
assert "A20 doctor runtime_identity is ok" test "${RIDOC%% |*}" = ok
ev A20 "doctor runtime_identity (the product's classifier)" "$RIDOC"

say "--- (2) actual access: mode-0040 files of the service group, a foreign group, root and adm"
# Cleanup is guaranteed: registered on EXIT before anything is created (runs after diag, also after die), idempotent.
cleanup_9b() {
  [ -n "${CLEANED_9B:-}" ] && return 0; CLEANED_9B=1
  local before after ok=1
  before="group $(getent group wfprobe-foreign | cut -d: -f3 || true); member $(id -nG wellforge 2>/dev/null | tr ' ' '\n' | grep -cx wfprobe-foreign); files $([ -e /var/lib/wf-access ] && echo present || echo absent)"
  if id -nG wellforge 2>/dev/null | tr ' ' '\n' | grep -qx wfprobe-foreign; then sudo gpasswd -d wellforge wfprobe-foreign >/dev/null || ok=0; fi
  if getent group wfprobe-foreign >/dev/null; then sudo groupdel wfprobe-foreign || ok=0; fi
  sudo rm -rf /var/lib/wf-access || ok=0
  getent group wfprobe-foreign >/dev/null && ok=0
  id -nG wellforge 2>/dev/null | tr ' ' '\n' | grep -qx wfprobe-foreign && ok=0
  [ -e /var/lib/wf-access ] && ok=0
  after="probe group $(getent group wfprobe-foreign >/dev/null && echo present || echo removed); membership $(id -nG wellforge 2>/dev/null | tr ' ' '\n' | grep -qx wfprobe-foreign && echo present || echo removed); /var/lib/wf-access $([ -e /var/lib/wf-access ] && echo present || echo removed); account groups now: $(id -G wellforge 2>/dev/null)"
  if [ "$ok" = 1 ]; then
    say "CLEANUP 9b: OK ($before -> $after)"; ev A20 "probe cleanup (EXIT-guaranteed)" "OK: $after"
  else
    say "CLEANUP 9b: FAILED ($before -> $after)"; fail "cleanup of the A20 probe group, membership or files: $after"
  fi
  return 0
}
trap 'diag; cleanup_9b' EXIT
sudo groupadd --system wfprobe-foreign || die "create the probe group"
FG="$(getent group wfprobe-foreign | cut -d: -f3)"
ACC=/var/lib/wf-access
sudo install -d -m 0755 -o root -g root "$ACC" || die "create the probe directory"
for f in own:wellforge foreign:wfprobe-foreign rootgrp:root admgrp:adm; do
  sudo sh -c 'printf x > "$1/$2" && chown root:"$3" "$1/$2" && chmod 0040 "$1/$2"' _ "$ACC" "${f%%:*}" "${f#*:}" || die "create the probe file ${f%%:*}"
done
sudo ls -ln "$ACC"
PROBE='import json, os, sys
g = [l for l in open("/proc/self/status").read().splitlines() if l.startswith(("Uid:", "Gid:", "Groups:"))]
r = {}
for n in ("own", "foreign", "rootgrp", "admgrp"):
    try:
        open(os.path.join(sys.argv[1], n), "rb").read(); r[n] = "ok"
    except PermissionError:
        r[n] = "EACCES"
out = json.dumps({"status": [" ".join(x.split()) for x in g], "read": r}, sort_keys=True)
if len(sys.argv) > 2:
    open(sys.argv[2], "w").write(out + "\n")
else:
    print(out)'
WANT='{"admgrp": "EACCES", "foreign": "EACCES", "own": "ok", "rootgrp": "EACCES"}'
readof() { python3 -c 'import json,sys
for line in sys.stdin:
    line = line.strip()
    if line.startswith("{"):
        print(json.dumps(json.loads(line)["read"], sort_keys=True)); break' 2>/dev/null; }
P1="$(sudo systemd-run --wait --pipe --quiet -p User=wellforge -p Group=wellforge -p SupplementaryGroups= -p NoNewPrivileges=yes /usr/bin/python3 -I -S -c "$PROBE" "$ACC" 2>&1)"
say "node-unit mechanism (pid 1, User=, initgroups): $P1"
assert "A20 access via the node unit's mechanism: only the service group's file is readable" test "$(printf '%s\n' "$P1" | readof)" = "$WANT"
# user@.host reaches the user manager through a systemd-stdio-bridge (sd-bus), so no --pipe: the probe writes its result into
# a directory only the service account can write, and root reads it back
sudo install -d -m 0700 -o wellforge -g wellforge "$ACC/out"
# (the runner, not root, writes the error log: the group keeps the redirect outside sudo on purpose)
{ sudo env -u XDG_RUNTIME_DIR -u DBUS_SESSION_BUS_ADDRESS systemd-run --user --machine=wellforge@.host --wait --quiet \
  /usr/bin/python3 -I -S -c "$PROBE" "$ACC" "$ACC/out/p2.json"; } > "$WORK/p2.err" 2>&1 || { cat "$WORK/p2.err"; fail "run the probe through the user manager"; }
P2="$(sudo cat "$ACC/out/p2.json" 2>&1)"
say "user manager (the launcher of dockerd): $P2"
assert "A20 access via the user manager: only the service group's file is readable" test "$(printf '%s\n' "$P2" | readof)" = "$WANT"
P3="$(wfdocker run --rm --network none -v "$ACC:/p:ro" --entrypoint python3 "$BASE_REF" -I -S -c "$PROBE" /p 2>&1)"
say "container of the node's own daemon (execution plane, user namespace): $P3"
assert "A20 access from a container of the node's daemon: only the service group's file is readable (an unmapped owner gives no namespace capability)" test "$(printf '%s\n' "$P3" | readof)" = "$WANT"
PC="$(sudo systemd-run --wait --pipe --quiet -p User=wellforge -p Group=wellforge -p SupplementaryGroups=wfprobe-foreign -p NoNewPrivileges=yes /usr/bin/python3 -I -S -c "$PROBE" "$ACC" 2>&1)"
say "positive control (the same mechanism WITH the foreign group): $PC"
assert "A20 positive control: a membership makes the foreign file readable (the files detect group access)" test "$(printf '%s\n' "$PC" | readof)" = '{"admgrp": "EACCES", "foreign": "ok", "own": "ok", "rootgrp": "EACCES"}'
ev A20 "actual access (mode-0040 files: own, foreign, root, adm)" "node-unit mechanism: $(printf '%s\n' "$P1" | readof); user manager: $(printf '%s\n' "$P2" | readof); container: $(printf '%s\n' "$P3" | readof); positive control with the foreign group: $(printf '%s\n' "$PC" | readof)"

say "--- (3) fail-closed on a real membership (account database), then recovery"
refused_with() { [ "$(status_phase)" = refused ] && [ "$(status_json | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("code"), d.get("reason"))')" = "$1 $2" ]; }
# restart_runtime EXPECTED_GROUPS: a fresh user manager, so the runtime takes the account's CURRENT supplementary groups
# (initgroups runs when user@ starts; restarting only the docker unit would inherit the old manager's list). CI 49001130116
# showed `systemctl restart user@` failing on its start timeout and the socket absent for 180 s, with no journal kept. So:
# a graceful runtime stop first (dockerd stops its containers), the manager stopped, every old process verified gone, a
# non-blocking start, then each milestone checked and timed: the manager active, the docker unit active, the socket
# (owner, mode 0600 as the unit sets it: never fixed by hand here), a real API round trip, and the groups in /proc of the
# manager and of the runtime. Any unmet prerequisite dumps the journal since the mark and ABORTS the run (die): no
# acceptance assertion runs on an unverified runtime.
ucg() { printf '/sys/fs/cgroup/user.slice/user-%s.slice/user@%s.service' "$WF_UID" "$WF_UID"; }
cg_pids() { sudo find "$(ucg)" -name cgroup.procs -exec cat {} + 2>/dev/null | sort -un | tr '\n' ' '; }
groups_of() { sudo awk '/^Groups:/{ $1=""; print }' "/proc/$1/status" 2>/dev/null | xargs -n1 2>/dev/null | sort -n | xargs; }
rt_dump() {
  say "--- restart_runtime diagnostics (journal since $RT_MARK)"
  sudo systemctl status "user@$WF_UID.service" --no-pager -l 2>&1 | head -20
  uctl status wellforge-docker.service --no-pager -l 2>&1 | head -20
  sudo journalctl --since "$RT_MARK" -u "user@$WF_UID.service" --no-pager 2>&1 | tail -60
  sudo journalctl --since "$RT_MARK" "_UID=$WF_UID" --no-pager 2>&1 | tail -120
  sudo ls -la "/run/user/$WF_UID" 2>&1 | head -30
  ps -eo pid,ppid,uid,gid,lstart,comm,cgroup 2>/dev/null | awk -v u="$WF_UID" 'NR==1 || $3==u' | head -40
}
rt_fail() { rt_dump; die "restart_runtime prerequisite: $1"; }
docker_active() { [ "$(uctl is-active wellforge-docker.service 2>/dev/null)" = active ]; }
user_active() { [ "$(sudo systemctl is-active "user@$WF_UID.service")" = active ]; }
user_inactive() { case "$(sudo systemctl is-active "user@$WF_UID.service")" in inactive|failed) true ;; *) false ;; esac; }
# every process still holding the service uid or one of its subordinate uids (container processes run as subordinate uids,
# so `pgrep -u` alone would miss them), read numerically from /proc
acct_pids() { sudo python3 -I -S - "$WF_UID" <<'PYLEFT'
import os, sys
uid = int(sys.argv[1]); rs = []
for line in open("/etc/subuid"):
    p = line.strip().split(":")
    if len(p) == 3 and p[0] in ("wellforge", str(uid)):
        rs.append((int(p[1]), int(p[2])))
out = []
for d in os.listdir("/proc"):
    if d.isdigit():
        try:
            u = [int(x) for x in [l for l in open("/proc/%s/status" % d).read().splitlines() if l.startswith("Uid:")][0].split()[1:]]
        except (FileNotFoundError, ProcessLookupError, IndexError):
            continue
        if any(v == uid or any(a <= v < a + n for a, n in rs) for v in u):
            out.append(d)
print(" ".join(sorted(out, key=int)))
PYLEFT
}
old_gone() { local p; for p in $RT_OLD; do sudo kill -0 "$p" 2>/dev/null && return 1; done; [ -z "$(acct_pids)" ] && [ -z "$(cg_pids)" ]; }
sock_ready() { sudo test -S "$SOCK"; }
restart_runtime() {
  local want="$1" t0 t mpid sck rpid g n=0
  RT_MARK="$(date '+%Y-%m-%d %H:%M:%S')"; t0=$SECONDS
  RT_OLD="$(cg_pids)"
  say "restart_runtime: old user-manager processes: ${RT_OLD:-none}"
  [ -n "$RT_OLD" ] || rt_fail "no runtime process found before the restart"
  uctl stop wellforge-docker.service || rt_fail "graceful stop of wellforge-docker.service"
  sudo systemctl stop "user@$WF_UID.service" || rt_fail "stop user@$WF_UID.service"
  wait_for 120 "user@$WF_UID inactive" user_inactive || rt_fail "user@$WF_UID.service did not stop"
  wait_for 60 "every old runtime process gone" old_gone || rt_fail "processes survive the stop: old [$(for p in $RT_OLD; do sudo kill -0 "$p" 2>/dev/null && printf '%s ' "$p"; done)] account/subordinate ids [$(acct_pids)] cgroup [$(cg_pids)]"
  say "restart_runtime: stopped in $((SECONDS - t0))s; no process with the service uid or a subordinate uid remains; user@ cgroup empty; $SOCK $(sudo test -e "$SOCK" && echo 'still exists (stale)' || echo absent)"
  sudo systemctl reset-failed "user@$WF_UID.service" 2>/dev/null
  t=$SECONDS; sudo systemctl start --no-block "user@$WF_UID.service" || rt_fail "start user@$WF_UID.service"
  wait_for 180 "user@$WF_UID active" user_active || rt_fail "user@$WF_UID.service not active ($(sudo systemctl show -p Result,ActiveState,SubState --value "user@$WF_UID.service" | tr '\n' ' '))"
  say "restart_runtime: user manager active after $((SECONDS - t))s"
  wait_for 240 "wellforge-docker.service active" docker_active || rt_fail "wellforge-docker.service not active ($(uctl show -p Result,ActiveState,SubState,NRestarts --value wellforge-docker.service 2>&1 | tr '\n' ' '))"
  wait_for 60 "runtime socket present" sock_ready || rt_fail "$SOCK absent with the docker unit active"
  say "restart_runtime: docker unit active and socket present after $((SECONDS - t))s"
  wait_for 60 "the node's daemon answers on its socket" wfdocker version || rt_fail "no API round trip on $SOCK"
  sck="$(sockcheck 2>&1)" || rt_fail "socket contract: $sck"
  say "restart_runtime: $sck"
  [ "$(daemon_id)" = "$DAEMON_ID0" ] || rt_fail "endpoint identity: engine ID $(daemon_id), expected $DAEMON_ID0"
  mpid="$(sudo systemctl show -p MainPID --value "user@$WF_UID.service")"
  for p in $RT_OLD; do [ "$p" = "$mpid" ] && rt_fail "the user manager pid $mpid is an old process"; done
  g="$(groups_of "$mpid")"
  [ "$g" = "$want" ] || rt_fail "user manager $mpid groups [$g], expected [$want]: credentials not refreshed"
  for rpid in $(pgrep -u "$WF_UID" -x rootlesskit) $(pgrep -x dockerd) $(pgrep -x containerd); do
    case " $(cg_pids)" in *" $rpid "*) ;; *) continue ;; esac
    n=$((n + 1)); g="$(groups_of "$rpid")"
    [ "$g" = "$want" ] || rt_fail "runtime pid $rpid ($(cat "/proc/$rpid/comm" 2>/dev/null)) groups [$g], expected [$want]"
  done
  [ "$n" -ge 3 ] || rt_fail "only $n of rootlesskit/dockerd/containerd found in the new user manager"
  say "restart_runtime: ready after $((SECONDS - t0))s; manager $mpid and $n runtime process(es) carry groups [$want]"
  ev A20 "runtime restart prerequisite (groups [$want])" "old pids gone (host uid and subordinate ids); manager $mpid new; docker active; API ok; same engine ID; ${sck#SOCKET: }; $n runtime pids with [$want]; $((SECONDS - t0))s"
}
sudo systemctl stop wellforge-node.service
sudo gpasswd -a wellforge wfprobe-foreign >/dev/null || die "add the probe membership"
say "account database now: $(id wellforge)"
restart_runtime "$(printf '%s\n' "$WF_GID" "$FG" | sort -n | xargs)"
sudo systemctl reset-failed wellforge-node.service 2>/dev/null; sudo systemctl start wellforge-node.service
wait_for 120 "phase refused (service_credential)" refused_with identity_conflict service_credential \
  || fail "A20 fail-closed: the service did not refuse its own inherited group (status: $(status_json | tr -d '\n' | head -c 300))"
FC1="$(status_json | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["phase"], d.get("code"), d.get("reason"))')"
idreader > "$WORK/ids-member.txt" 2>&1; IDM=$?
grep -E "groups=[0-9,]*\b$FG\b" "$WORK/ids-member.txt" | head -8
assert "A20 fail-closed: the independent reader fails on a runtime process carrying the inherited group" \
  sh -c '[ "$1" != 0 ] && grep -Eq "groups=[0-9,]*\b$2\b.* NOT-OK$" "$3"' _ "$IDM" "$FG" "$WORK/ids-member.txt"
DOCM="$(fn doctor --json | python3 -c 'import json,sys; d=json.load(sys.stdin); c=[c for c in d["checks"] if c["name"]=="runtime_identity"][0]; print(c["outcome"], c.get("code"), "|", c["detail"][:400])')"
say "doctor runtime_identity with the membership (node refused and stopped; the runtime is still judged): $DOCM"
assert "A20 doctor: with the node refused, runtime_identity still fails identity_conflict on the inherited group" \
  sh -c 'case "$1" in "fail identity_conflict |"*) printf "%s" "$1" | grep -Eq "groups=[0-9,]*\b$2\b" ;; *) false ;; esac' _ "$DOCM" "$FG"
sudo gpasswd -d wellforge wfprobe-foreign >/dev/null || die "remove the probe membership"
say "account database restored: $(id wellforge); the runtime still carries the group until it restarts"
sudo systemctl reset-failed wellforge-node.service 2>/dev/null; sudo systemctl restart wellforge-node.service
wait_for 240 "phase refused (runtime_identity)" refused_with identity_conflict runtime_identity \
  || fail "A20 fail-closed: the service did not refuse the runtime's inherited group (status: $(status_json | tr -d '\n' | head -c 300))"
FC2="$(status_json | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["phase"], d.get("code"), d.get("reason"))')"
JLINE="$(sudo journalctl -u wellforge-node.service --no-pager -q -n 40 2>/dev/null | grep -m 3 'runtime_identity pid' | sed 's/^.*wellforge-node service: //')"
say "service log names: $JLINE"
assert "A20 fail-closed: the refusal names a runtime process and the foreign gid" sh -c 'printf "%s" "$1" | grep -Eq "groups=[0-9,]*\b$2\b"' _ "$JLINE" "$FG"
restart_runtime "$WF_GID"
sudo systemctl reset-failed wellforge-node.service 2>/dev/null; sudo systemctl restart wellforge-node.service
wait_for 240 "status phase ready" phase_is ready || fail "A20 recovery: the service did not come back to ready after the membership was removed"
idreader > "$WORK/ids-after.txt" 2>&1; IDA=$?
assert "A20 recovery: the independent reader is clean again" test "$IDA" = 0
RIDOC2="$(fn doctor --json | python3 -c 'import json,sys; d=json.load(sys.stdin); c=[c for c in d["checks"] if c["name"]=="runtime_identity"][0]; print(c["outcome"])')"
assert "A20 recovery: doctor runtime_identity ok again" test "$RIDOC2" = ok
ev A20 "fail-closed on a real membership (gpasswd -a wellforge wfprobe-foreign, gid $FG)" "own credential: $FC1; runtime only (membership removed, runtime not restarted): $FC2; log: $JLINE; doctor with the membership: ${DOCM%%|*}; after removal and restart: phase $(status_phase), reader exit $IDA, doctor $RIDOC2"
cleanup_9b
endgroup

# ── 10. AC-3: verify after tamper on the INSTALLED tree (each restored) ──────────────────────────────
group "10. verify after tamper (installed tree)"
REL="/opt/wellforge/releases/$RID"
tamper_case() { # DESC SETUP RESTORE EXPECTED-REASON-REGEX   (exit 1 with findings, or exit 3: the FIRST STAGE refused to even start)
  sudo bash -c "$2"; fn verify > "$WORK/verify.t"; local rc=$?
  local reasons; reasons="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1]))
print(sorted({f["reason"] for f in d["findings"]}) if "findings" in d else ["first_stage:" + d["error"]["detail"]["reason"]])' "$WORK/verify.t" 2>/dev/null)"
  sudo bash -c "$3"
  if [ "$rc" != 0 ] && printf '%s' "$reasons" | grep -Eq "$4"; then ev AC-3 "verify after tamper: $1" "refused (exit $rc, reasons $reasons)"; else fail "verify after tamper not detected: $1 (rc $rc, $reasons)"; fi
}
tamper_case "extra .pth file not in SHA256SUMS" "touch $REL/wellforge/zz-extra.pth" "rm -f $REL/wellforge/zz-extra.pth" extra_file
tamper_case "extra native module (.so)" "touch /opt/wellforge/python/$PYVER/lib/python3.13/lib-dynload/zz_extra.so" "rm -f /opt/wellforge/python/$PYVER/lib/python3.13/lib-dynload/zz_extra.so" extra_file
tamper_case "planted symlink" "ln -s /etc/passwd $REL/wellforge/zz-link" "rm -f $REL/wellforge/zz-link" symlink
tamper_case "group-writable release directory (writable parent)" "chmod g+w $REL/wellforge" "chmod g-w $REL/wellforge" "mode|group_other_writable"
tamper_case "modified file (hash)" "cp -p $REL/wellforge/forge-worker.py $WORK/fw.bak && echo '# x' >> $REL/wellforge/forge-worker.py" "cp -p $WORK/fw.bak $REL/wellforge/forge-worker.py" hash_mismatch
fn verify > "$WORK/verify.again"; assert "verify is clean again after the restores" test $? = 0
endgroup

# ── 11. restart behaviour (AC-4), observed with systemctl show ───────────────────────────────────────
group "11. restart behaviour"
CFG=/etc/wellforge/deployment.json
sudo cp -p "$CFG" "$WORK/deployment.json.orig"
edit_cfg() { sudo python3 - "$CFG" "$1" <<'EOF'
import json, os, sys
p, what = sys.argv[1], sys.argv[2]
d = json.load(open(p)); st = os.stat(p)
if what == "wait5": d["runtime"]["wait_s"] = 5
elif what == "operator_uid": d["operator"]["uid"] += 1
tmp = p + ".e2e"; open(tmp, "w").write(json.dumps(d, indent=2, sort_keys=True) + "\n")
os.chown(tmp, st.st_uid, st.st_gid); os.chmod(tmp, st.st_mode & 0o7777); os.replace(tmp, p)
EOF
}
restore_cfg() { sudo cp -p "$WORK/deployment.json.orig" "$CFG"; }
show() { sudo systemctl show wellforge-node.service -p ActiveState,SubState,Result,ExecMainStatus,NRestarts | tr '\n' ' '; }
prop() { sudo systemctl show wellforge-node.service -p "$1" --value; }
prop_is() { [ "$(prop "$1")" = "$2" ]; }
nrestarts_gt() { [ "$(prop NRestarts)" -gt "$1" ]; }

say "--- (a) transient failure: runtime unavailable -> exit 75 -> restarted by systemd after RestartSec=30"
uctl stop wellforge-docker.service
edit_cfg wait5
sudo systemctl restart wellforge-node.service
wait_for 60 "exit status 75" prop_is ExecMainStatus 75
A1="$(show)"; say "after the exit:   $A1"
N0="$(prop NRestarts)"
wait_for 90 "systemd restarted the service (NRestarts increased)" nrestarts_gt "$N0"
A2="$(show)"; say "after RestartSec: $A2 (status phase: $(status_phase))"
if printf '%s' "$A2" | grep -q "NRestarts=$N0 "; then fail "exit 75 was not restarted"; fi
ev AC-4 "transient exit 75 is retried" "first: [$A1]; later: [$A2]"
sudo systemctl stop wellforge-node.service; restore_cfg
uctl start wellforge-docker.service
wait_for 120 "node daemon answers again" wfdocker version
SCK13="$(sockcheck 2>&1)"; SCK13RC=$?; say "$SCK13"
assert "the runtime socket conforms after the daemon restart (the same rule as after install; never adjusted by this test)" test "$SCK13RC" = 0
assert "endpoint identity after the daemon restart: the same engine ID" test "$(daemon_id)" = "$DAEMON_ID0"

say "--- (b) permanent refusal: exit 0, phase refused, NOT restarted"
edit_cfg operator_uid
sudo systemctl restart wellforge-node.service
wait_for 60 "phase refused" phase_is refused
B1="$(show)"; say "after refusal:    $B1; status: $(status_json | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["phase"], d["code"], d["reason"])')"
sleep 40   # longer than RestartSec=30: a restart would show by now
B2="$(show)"; say "after 40 s:       $B2"
printf '%s' "$B2" | grep -q 'ExecMainStatus=0 ' || fail "refusal did not exit 0"
printf '%s' "$B2" | grep -q 'NRestarts=0 ' || fail "a refusal was restarted"
ev AC-4 "refusal exits 0 and is not restarted" "$B1 -> 40 s later: $B2"
sudo systemctl stop wellforge-node.service; restore_cfg

say "--- (c1) a removed credential (WF-008C): the service stays up, phase ready, the slot is named missing; doctor reports credential_unavailable"
sudo mv "/etc/wellforge/credentials/$SLOT_API.cred" "$WORK/api.cred.away"
sudo systemctl reset-failed wellforge-node.service 2>/dev/null; sudo systemctl restart wellforge-node.service 2>&1 | tail -3
wait_for 120 "status phase ready without the credential" phase_is ready || { show; fail "a removed credential stopped the service"; }
sleep 40; C1="$(show)"; say "after 40 s:       $C1"
printf '%s' "$C1" | grep -q 'ActiveState=active ' || fail "a removed credential terminated the unit ($C1)"
MISSING="$(status_json | python3 -c 'import json,sys; print(json.load(sys.stdin).get("credentials_missing"))')"
printf '%s' "$MISSING" | grep -q "$SLOT_API" || fail "status does not name the missing slot ($MISSING)"
DOCMISS="$(fn doctor --json | python3 -c 'import json,sys; d=json.load(sys.stdin); print([(c["name"], c["outcome"], c.get("code")) for c in d["checks"] if c["name"] == "credentials"])')"
say "doctor: $DOCMISS"
printf '%s' "$DOCMISS" | grep -q credential_unavailable || fail "doctor did not report the missing slot as credential_unavailable"
ev AC-4 "a removed credential leaves the service running (phase ready), attempts needing it are refused credential_unavailable" "$C1; credentials_missing: $MISSING; doctor: $DOCMISS"
sudo mv "$WORK/api.cred.away" "/etc/wellforge/credentials/$SLOT_API.cred"

say "--- (c2) systemd cannot decrypt a credential: exit 243, NOT restarted (B5), doctor maps it to credential_unavailable"
sudo systemctl stop wellforge-node.service
sudo cp -p "/etc/wellforge/credentials/$SLOT_API.cred" "$WORK/api.cred.keep"
printf 'not-a-credential' | sudo tee "/etc/wellforge/credentials/$SLOT_API.cred" >/dev/null
sudo systemctl reset-failed wellforge-node.service 2>/dev/null; sudo systemctl start wellforge-node.service 2>&1 | tail -3
sleep 3; C1="$(show)"; say "after start:      $C1"
sleep 40; C2="$(show)"; say "after 40 s:       $C2"
printf '%s' "$C2" | grep -q 'ExecMainStatus=243 ' || fail "an undecryptable credential did not end in exit status 243 ($C2)"
printf '%s' "$C2" | grep -q 'NRestarts=0 ' || fail "exit 243 was restarted"
ev AC-4 "exit status 243 (credential not decryptable) is not restarted" "$C1 -> 40 s later: $C2"
DOC243="$(fn doctor --json | python3 -c 'import json,sys; d=json.load(sys.stdin); print([ (c["name"], c["outcome"], c.get("code")) for c in d["checks"] if c["name"].startswith("service:wellforge-node")])')"
say "doctor: $DOC243"
printf '%s' "$DOC243" | grep -q credential_unavailable || fail "doctor did not map unit exit 243 to credential_unavailable"
ev AC-6 "doctor maps unit exit 243 to credential_unavailable" "$DOC243"
sudo cp -p "$WORK/api.cred.keep" "/etc/wellforge/credentials/$SLOT_API.cred"
sudo systemctl reset-failed wellforge-node.service; sudo systemctl start wellforge-node.service
wait_for 120 "status phase ready again" phase_is ready || { show; fail "service did not come back to ready"; }
ev AC-4 "service back to ready after the restores" "$(show)"
endgroup

# ── 12. AC-5: the system unit and the lingering user manager survive the end of the provisioning session ─────
group "12. session end"
say "the provisioning session was the transient scope wf-e2e-provisioning-session (install) and wf-e2e-provisioning-session-2 (register-runtime); both have ended:"
sudo systemctl is-active wf-e2e-provisioning-session.scope wf-e2e-provisioning-session-2.scope 2>&1 || true
loginctl list-sessions --no-legend | sed 's/^/session: /' || true
for u in wellforge-node.service "user@$WF_UID.service"; do say "$u: $(sudo systemctl is-active "$u")"; done
say "user unit: $(uctl is-active wellforge-docker.service 2>&1)"
say "linger: $(loginctl show-user wellforge -p Linger -p State 2>&1 | tr '\n' ' ')"
sudo systemctl is-active --quiet wellforge-node.service && sudo systemctl is-active --quiet "user@$WF_UID.service" \
  && [ "$(uctl is-active wellforge-docker.service)" = active ] \
  || fail "a service did not survive the end of the provisioning session"
# a stronger end of session: stop everything that belongs to the operator's own login and show the daemon and the unit stay
ev AC-5 "survival" "wellforge-node.service=$(sudo systemctl is-active wellforge-node.service); user@$WF_UID.service=$(sudo systemctl is-active "user@$WF_UID.service"); wellforge-docker.service(user)=$(uctl is-active wellforge-docker.service); linger=$(loginctl show-user wellforge -p Linger --value); provisioning scope=$(sudo systemctl is-active wf-e2e-provisioning-session.scope 2>&1 | head -1); limit: a GitHub runner cannot end a real SSH login"
endgroup

# ── 13. AC-2: an ops-group member is refused state, logs and credentials ─────────────────────────────
group "13. ops-group member probes"
sudo useradd --system --no-create-home --shell /usr/sbin/nologin wf-opsprobe
sudo usermod -aG wellforge-ops wf-opsprobe
say "probe user: $(id wf-opsprobe)"
probe() { sudo -u wf-opsprobe -- "$@"; }
say "positive control (the ops group CAN read the status file): $(probe cat /run/wellforge/status.json 2>&1 | python3 -c 'import json,sys; print("phase", json.load(sys.stdin)["phase"])' 2>&1)"
for target in /var/lib/wellforge/state /var/lib/wellforge/state/node.json /var/lib/wellforge/home /etc/wellforge/credentials "/etc/wellforge/credentials/$SLOT_API.cred"; do
  OUT="$(probe sh -c 'ls -A "$1" 2>&1 >/dev/null || true; cat "$1" 2>&1 >/dev/null || true' _ "$target" 2>&1 | head -2 | tr '\n' ' ')"
  if probe sh -c '[ -r "$1" ]' _ "$target" 2>/dev/null; then fail "ops member can read $target"; else say "refused: $target ($OUT)"; fi
done
JLINES="$(probe journalctl -u wellforge-node.service --no-pager -q 2>/dev/null | wc -l)"
say "journal lines of wellforge-node.service visible to the ops member: $JLINES"
[ "$JLINES" = 0 ] || fail "the ops member can read the service log (journal)"
PIDDIR="$(probe sh -c 'cat /proc/$1/environ 2>&1 | wc -c' _ "$(sudo systemctl show -p MainPID --value wellforge-node.service)")"
say "bytes of the service's /proc/<pid>/environ readable by the ops member: $PIDDIR"
ev AC-2 "ops-group member (wf-opsprobe, group wellforge-ops) is refused" "state dir: refused; node.json: refused; home: refused; credentials dir and .cred: refused; service journal lines readable: $JLINES; /proc/<pid>/environ bytes: $PIDDIR; positive control: status.json readable"
sudo userdel wf-opsprobe
endgroup

# ── 13b. T12: the scheduler session, its gateway across uids (AC-11) and restart recovery (AC-8) ───────────
group "13b. scheduler session and gateway across uids"
SCHED=/run/wellforge/sched.sock
FSCHED="/opt/wellforge/releases/$RID/wellforge/forge-sched.py"
OPS_GID="$(getent group wellforge-ops | cut -d: -f3)"
sched_as() { local u="$1"; shift; sudo -u "$u" -- env -i PATH=/usr/bin:/bin "$PY" -I -S -B "$FSCHED" "$@" --socket "$SCHED" 2>&1; }
jfield() { python3 -c 'import json,sys
try: d=json.load(sys.stdin)
except Exception: print("unparsable"); sys.exit(0)
print(" ".join(str(d.get(k)) for k in sys.argv[1:]))' "$@"; }
wait_for 60 "the scheduler's gateway socket exists" sudo test -S "$SCHED" || fail "no gateway socket at $SCHED"
SST="$(sudo stat -c '%u %g %a %F %h' "$SCHED")"; DST="$(sudo stat -c '%u %g %a' /run/wellforge)"
say "gateway socket: $SST; ipc dir: $DST (service uid $WF_UID, ops gid $OPS_GID)"
assert "AC-11: the socket is the service's, of the ops group, mode 0660, one name" test "$SST" = "$WF_UID $OPS_GID 660 socket 1"
assert "AC-11: the IPC directory is the service's, of the ops group, 2750" test "$DST" = "$WF_UID $OPS_GID 2750"
SLOG="$(sudo journalctl -u wellforge-node.service --no-pager -q -n 200 | grep -c 'ready code=ok reason=target_scheduler' || true)"
assert "the node service started the scheduler target (log line ready ... target_scheduler)" test "$SLOG" -ge 1
say "operators.json: $(sudo stat -c '%U:%G %a' /etc/wellforge/operators.json) $(sudo cat /etc/wellforge/operators.json | tr -d '\n ')"
# (1) the recorded operator, through the ops group (a fresh login gets the membership install added)
P1="$(sched_as "$OP" ping | jfield ok uid roles error)"; say "operator $OP ping: $P1"
assert "AC-11: the operator reaches the service-uid scheduler and is authorized by its kernel peer uid" test "$P1" = "True $(id -u "$OP") ['approver', 'operator'] None"
L1="$(sched_as "$OP" list | jfield ok runs)"; say "operator list: $L1"
assert "the operator's list is served (no run on a fresh node)" test "$L1" = "True []"
R1="$(sched_as "$OP" reconcile | jfield ok state scheduler)"; say "operator reconcile: $R1"
assert "a reconcile request is recorded and reaches the running scheduler" test "$R1" = "True reconcile_requested True"
# (2) an ops member that is not an operator: transport yes, authorization no
sudo useradd --system --no-create-home --shell /usr/sbin/nologin wf-schedprobe
sudo usermod -aG wellforge-ops wf-schedprobe
P2="$(sched_as wf-schedprobe ping | jfield ok error)"; say "ops member, not listed: $P2"
assert "AC-11: an ops member not listed in operators.json is refused caller_unknown" test "$P2" = "False caller_unknown"
# (3) a uid outside the ops group cannot even connect
sudo useradd --system --no-create-home --shell /usr/sbin/nologin wf-outsider
P3="$(sched_as wf-outsider ping | jfield ok error)"; P3M="$(sched_as wf-outsider ping | python3 -c 'import json,sys; print(json.load(sys.stdin)["detail"]["message"])' 2>&1)"
say "outsider: $P3 ($P3M)"
assert "AC-11: a uid outside the ops group cannot connect (the socket mode keeps it out)" test "$P3" = "False gateway_unavailable"
printf '%s' "$P3M" | grep -qi 'permission denied' || fail "the outsider's refusal is not a permission error: $P3M"
# (4) the execution plane: a container of the node's own daemon does not see the gateway
P4="$(wfdocker run --rm --network none "$CANARY" sh -c 'test -e /run/wellforge/sched.sock && echo VISIBLE || echo ABSENT' 2>&1 | tail -1)"
say "inside a worker-plane container: $P4"
assert "AC-11: a container of the node's daemon cannot reach the gateway (not in its mount namespace)" test "$P4" = "ABSENT"
ev AC-11 "scheduler session and gateway across uids" "socket [$SST], ipc [$DST]; operator ping [$P1]; list [$L1]; reconcile [$R1]; ops member not listed [$P2]; outsider [$P3: $P3M]; container [$P4]"
# (5) AC-8: a killed scheduler is restarted, takes the lock over and recovers before serving again
INO0="$(sudo stat -c %i "$SCHED")"; PID0="$(prop MainPID)"; NR0="$(prop NRestarts)"
sudo kill -9 "$PID0"
wait_for 90 "systemd restarted the killed service" nrestarts_gt "$NR0"
wait_for 120 "status phase ready after the kill" phase_is ready || fail "the service did not come back to ready after SIGKILL"
wait_for 60 "a new gateway socket" sh -c '[ "$(sudo stat -c %i '"$SCHED"' 2>/dev/null)" != "'"$INO0"'" ]' || fail "the gateway socket was not re-bound"
P5="$(sched_as "$OP" ping | jfield ok uid)"; say "after SIGKILL + restart: $(show); ping: $P5"
assert "AC-8: after SIGKILL the restarted scheduler took the lock over and serves the operator again" test "$P5" = "True $(id -u "$OP")"
OWN="$(sudo journalctl -u wellforge-node.service --no-pager -q -n 400 | grep -c 'ready code=ok reason=target_scheduler' || true)"
ev AC-8 "SIGKILL of the node service, restart, recovery before serving" "pid $PID0 killed; NRestarts $NR0 -> $(prop NRestarts); new socket inode (was $INO0); ready lines in the journal: $OWN; ping [$P5]; a SIGKILL mid-ATTEMPT needs an execution adapter on the node (WF-008C) and is covered by scenario s04 on the shared serving core"
sudo userdel wf-schedprobe; sudo userdel wf-outsider
endgroup

# ── 14. leak scan (raw, base64, hex) over every place a value could land ─────────────────────────────
group "14. leak scan"
mapfile -t PATTERNS < <(for v in "$PROOF_VALUE" "$API_VALUE"; do
  printf '%s\n' "$v"
  printf '%s' "$v" | base64 -w0; echo
  printf '%s' "$v" | od -An -tx1 | tr -d ' \n'; echo
  printf '%s' "$v" | od -An -tx1 | tr -d ' \n' | tr 'a-f' 'A-F'; echo
done)
scan_stdin() { # NAME: reads stdin, counts matches of any pattern
  local n; n="$(grep -c -F -f <(printf '%s\n' "${PATTERNS[@]}") 2>/dev/null)"; echo "${n:-0}"; }
# patterns go over stdin: sudo closes inherited descriptors (a <(...) would not survive it) and argv must never carry a value
scan_tree() { printf '%s\n' "${PATTERNS[@]}" | sudo grep -rIl -F -f - "$@" 2>/dev/null | wc -l; }
# positive control: the scanner must find a planted value, in each form, or its zeroes below mean nothing
CTRL="$(mktemp /tmp/wf-leakscan-control.XXXXXX)"
{ printf '%s\n' "$PROOF_VALUE"; printf '%s' "$API_VALUE" | base64 -w0; echo; } > "$CTRL"
CTRL_HITS="$(scan_tree /tmp)"; rm -f "$CTRL"
assert "leak scan positive control: a planted value is found in /tmp" test "$CTRL_HITS" -ge 1
ev AC-7.1 "leak scan positive control" "planted raw + base64 value in /tmp: $CTRL_HITS file(s) found"
SCAN_TOTAL=0
rec() { say "leak scan  $1: $2 match(es)"; SCAN_TOTAL=$((SCAN_TOTAL + $2)); }
rec "journal (whole boot, all units)" "$(sudo journalctl --no-pager -o export 2>/dev/null | LC_ALL=C grep -a -c -F -f <(printf '%s\n' "${PATTERNS[@]}") || true)"
rec "ps -eww (arguments)" "$(ps -eww -o pid,user,args | scan_stdin)"
rec "ps ewwax (arguments and environment, as root)" "$(sudo ps ewwax | scan_stdin)"
rec "/proc/*/environ (as root)" "$(sudo sh -c 'for f in /proc/[0-9]*/environ; do cat "$f" 2>/dev/null | tr "\0" "\n"; done' | scan_stdin)"
rec "/proc/*/cmdline (as root)" "$(sudo sh -c 'for f in /proc/[0-9]*/cmdline; do cat "$f" 2>/dev/null | tr "\0" "\n"; done' | scan_stdin)"
rec "service state /var/lib/wellforge" "$(scan_tree /var/lib/wellforge)"
rec "IPC /run/wellforge" "$(scan_tree /run/wellforge)"
rec "config and credentials /etc/wellforge" "$(scan_tree /etc/wellforge)"
rec "installed tree /opt/wellforge" "$(scan_tree /opt/wellforge)"
rec "/tmp and /var/tmp" "$(scan_tree /tmp /var/tmp)"
rec "systemd unit files" "$(scan_tree /etc/systemd /run/systemd)"
rec "this job's own work dir (bundle, outputs)" "$(scan_tree "$WORK")"
assert "no synthetic value (raw/base64/hex) found anywhere" test "$SCAN_TOTAL" = 0
ev AC-7.1 "leak scan of the synthetic values (raw, base64, hex lower/upper)" "$SCAN_TOTAL total matches across journal, ps -eww, ps ewwax, /proc/*/environ and cmdline, state, IPC, /etc/wellforge, /opt/wellforge, /tmp, /var/tmp, units, this job's work dir"
endgroup

# ── 15. the real privilege drop, as root (forgenode-bootstrap's one real-root test) ───────────────────
group "15. bootstrap drop sequence as root"
sudo /usr/bin/python3 -I -B "$REPO/wellforge-plugin/scripts/tests/forgenode-bootstrap.test.py" 2>&1 | tail -15
[ "${PIPESTATUS[0]}" = 0 ] || fail "forgenode-bootstrap.test.py as root"
endgroup

# ── 16. uninstall, then doctor ───────────────────────────────────────────────────────────────────────
group "16. uninstall"
TOOLS=/opt/wf-e2e-tools
sudo install -d -m 0755 -o root -g root "$TOOLS"
sudo cp -r --no-preserve=ownership,timestamps,xattr,context "$BUNDLE/wellforge" "$TOOLS/wellforge"
sudo chown -R root:root "$TOOLS"; sudo chmod -R go-w "$TOOLS"
say "--- uninstall (keeps state and the deployment configuration)"
fn uninstall > "$WORK/uninstall.out" 2> "$WORK/uninstall.err"; UR=$?
head -c 3000 "$WORK/uninstall.out"; sed 's/^/stderr: /' "$WORK/uninstall.err" | tail -10
assert "uninstall exit 0" test "$UR" = 0
say "--- purge the kept state (from the root-owned tools copy: the installed copy is gone)"
sudo /usr/bin/python3 -I -S -B "$TOOLS/wellforge/forge-node.py" uninstall --purge-state 2>&1 | tee "$WORK/purge.out" > /dev/null; PR=${PIPESTATUS[0]}
head -c 3000 "$WORK/purge.out"
assert "uninstall --purge-state exit 0" test "$PR" = 0
RES=""
getent passwd wellforge >/dev/null && RES="$RES user:wellforge"
for g in wellforge wellforge-ops; do getent group "$g" >/dev/null && RES="$RES group:$g"; done
for p in /opt/wellforge /etc/wellforge /var/lib/wellforge /etc/systemd/system/wellforge-node.service /etc/systemd/user/wellforge-docker.service /etc/tmpfiles.d/wellforge.conf /run/wellforge; do sudo test -e "$p" && RES="$RES path:$p"; done
systemctl list-unit-files 'wellforge*' --no-legend | grep -q . && RES="$RES unit-files"
# the egress guard (WF-008C D1 amendment): its units, runtime directory, nft table and resolved drop-in go with the node
for p in /etc/systemd/system/wellforge-egress-guard.service /etc/systemd/system/wellforge-egress-guard-check.service \
         /etc/systemd/system/wellforge-egress-guard-check.timer /run/wellforge-egress-guard \
         /etc/systemd/resolved.conf.d/90-wellforge-egress-guard.conf; do sudo test -e "$p" && RES="$RES path:$p"; done
sudo nft list table inet wellforge_egress_guard >/dev/null 2>&1 && RES="$RES nft-table:wellforge_egress_guard"
sudo systemctl is-active --quiet "user@$WF_UID.service" && RES="$RES user-manager-active"
pgrep -u "$WF_UID" >/dev/null 2>&1 && RES="$RES processes-of-uid-$WF_UID"
say "leftovers: ${RES:-none}"
ev AC-1 "uninstall --purge-state leaves" "${RES:-nothing (no user, group, path, unit file, user manager or process)}"
[ -z "$RES" ] || fail "uninstall left: $RES"
say "--- doctor after uninstall (from the tools copy): nothing installed, so it must say so and name the action, not crash"
sudo /usr/bin/python3 -I -S -B "$TOOLS/wellforge/forge-node.py" doctor 2>&1 | head -25; DUN=${PIPESTATUS[0]}
ev AC-1 "doctor after uninstall" "exit $DUN (1 = not installed, with named actions)"
sudo rm -rf "$TOOLS"
endgroup

# ── result ───────────────────────────────────────────────────────────────────────────────────────────
echo
if [ "${#FAILS[@]}" -ne 0 ]; then
  printf 'E2E RESULT: %d check(s) FAILED\n' "${#FAILS[@]}"; printf '  - %s\n' "${FAILS[@]}"
  exit 1
fi
echo "E2E RESULT: all checks passed"
