#!/usr/bin/env python3
"""The G1 driver never takes the node's service identity while the node can dispatch (WF-008C §7.45, third K3 pass).

The node's A20 guard (forgenode/runtimeid.py, unchanged) refuses before every dispatch ANY process that carries the
service uid or gid (or a subordinate id) outside the node's own unit, once a second snapshot 3 s later still finds one.
The third K3 pass was refused (`identity_conflict runtime_identity`, a `sudo` with gids=300) because the driver's K3
sampler ran `sudo -u wellforge ... docker ps` every 0.2 s. The guard was right; the driver was wrong.

Static audit of the three driver files (g1-guest.sh, g1-phases-a.sh, g1-phases-b.sh), backslash continuations joined:
  1. every command that switches to the service identity or a subordinate id (`sudo -u wellforge`, `setpriv --reuid`,
     `runuser`, `su wellforge`) carries an `A20-exempt:` marker on its line or the comment line just above, and the
     exemptions are exactly the five reviewed ones (fnsvc: images phase; the tamper probes AS_W and AS_S; the K7
     EACCES control; netsvc: claim2 while the service is paused);
  2. no Docker client runs as the service identity anywhere;
  3. `wfdocker` is root on the one identified socket: `rootdocker_ok` first, `env -i`, DOCKER_HOST=unix://$SOCK,
     HOME and DOCKER_CONFIG the root-owned $DHOME; `rootdocker_ok` checks the exact path /run/user/$WF_UID/docker.sock,
     that it is a socket and that the service uid owns it, and that $DHOME is root's, mode 700;
  4. the K3/K3d samplers and the exit-slice event stream use that same root client form;
  5. `netsvc` (the service-identity helper) is used by claim2 only; facts, diag and xatt read through `svcread` (root);
  6. fixture writes go through fxgit/fxput/fxdir (root, then chown to the service identity);
  7. structural, not timing: every exempt command runs only inside `a20_quiesced` (the product's own A20 check clean
     before; the service's main process paused by exact pid and confirmed stopped, a resumer armed first; the command;
     the product's A20 check clean again; resumed and confirmed), and claim2 only inside the crash phase's pause,
     checked paused before and A20-clean after.

NEGATIVE CONTROLS: mutants of the real files - wfdocker back to sudo, an unmarked `sudo -u wellforge` line, the sampler
back to sudo, the socket ownership check removed, facts back to sudo, a second netsvc use, a sixth exemption - must each
be reported.
Run: python3 scripts/tests/wf008c-g1-a20.test.py
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
G1 = os.path.join(os.path.dirname(os.path.dirname(HERE)), "specs", "20261211-controlled-egress", "g1")
NAMES = ("g1-guest.sh", "g1-phases-a.sh", "g1-phases-b.sh")
FAILS = []

SWITCH = re.compile(r"\bsudo\b[^|;&\n]*?(\s-[A-Za-z]*u\s*[\"']?(wellforge|#)|\s--user[= ][\"']?(wellforge|#))"
                    r"|\bsetpriv\b[^\n]*--reuid|\brunuser\b|\bsu\s+(-\S*\s+)*wellforge\b|\bnsenter\b[^\n]*(-S|--setuid)"
                    r"|\bchroot\b[^\n]*--userspec|\bsystemd-run\b[^\n]*--uid")
EXEMPT = {
    "fnsvc() {": "fnsvc: images phase only",
    'AS_W="$(setpriv': "tamper probe as the mapped host uid",
    'AS_S="$(cd / && sudo -u wellforge': "tamper probe as the service identity",
    'err="$(sudo -u wellforge /bin/cat "/proc/$cpid/environ"': "K7 EACCES negative control",
    "netsvc() {": "netsvc: claim2 while paused",
    # §7.60: one stray process of the service identity, only inside guard_recover_refused, after guard_failclosed_hold has
    # proven the node and the user manager stopped (A20 guards a RUNNING node; nothing dispatches here)
    "/bin/sleep 120 < /dev/null": "recover negative control: a stray identity process, node stopped",
}
ROOT_CLIENT = 'env -i HOME="$DHOME" DOCKER_CONFIG="$DHOME" PATH=/usr/bin:/bin'


def joined(text):
    """Logical lines: backslash continuations joined; each keeps the physical line number it starts on and the comment
    line just above it."""
    out, buf, start, prev_comment = [], [], None, ""
    phys = text.split("\n")
    for i, line in enumerate(phys, 1):
        if start is None:
            start = i
            above = phys[i - 2] if i >= 2 else ""
            prev_comment = above if above.lstrip().startswith("#") else ""
        if line.endswith("\\"):
            buf.append(line[:-1])
            continue
        buf.append(line)
        out.append((start, " ".join(buf), prev_comment))
        buf, start = [], None
    return out


def code_part(line):
    s = line.lstrip()
    return "" if s.startswith("#") else line


def audit(texts):
    problems, exempt_seen = [], []
    for name, text in texts.items():
        for no, line, above in joined(text):
            code = code_part(line)
            if not code:
                continue
            if SWITCH.search(code):
                if "A20-exempt:" not in line and "A20-exempt:" not in above:
                    problems.append("%s:%d switches identity without an A20-exempt marker" % (name, no))
                else:
                    key = next((k for k in EXEMPT if k in code), None)
                    if key is None:
                        problems.append("%s:%d is marked A20-exempt but is not a reviewed exemption" % (name, no))
                    else:
                        exempt_seen.append(key)
                if re.search(r"\bdocker\b(?!\.sock)", code.split("sudo -u wellforge", 1)[-1]) and "docker.sock" not in code:
                    problems.append("%s:%d runs a Docker client as the service identity" % (name, no))
            if re.search(r"\bnetsvc\s+\S", code) and not code.lstrip().startswith("netsvc()"):
                if not re.search(r"\bnetsvc\s+claim2\b", code):
                    problems.append("%s:%d uses netsvc (service identity) for something other than claim2" % (name, no))
    for k in EXEMPT:
        n = exempt_seen.count(k)
        if n != 1:
            problems.append("reviewed exemption %r seen %d time(s), expected once" % (EXEMPT[k], n))
    g = texts.get("g1-guest.sh", "")
    m = re.search(r"^wfdocker\(\) \{(.*?\"\$@\"\); )\}$", g, re.S | re.M)
    if not m:
        problems.append("wfdocker not found")
    else:
        body = m.group(1)
        for need in ("rootdocker_ok ||", ROOT_CLIENT, 'DOCKER_HOST="unix://$SOCK" docker "$@"'):
            if need not in body:
                problems.append("wfdocker lacks %r" % need)
        if "sudo" in body:
            problems.append("wfdocker uses sudo")
    m = re.search(r"^rootdocker_ok\(\) \{\n(.*?)^\}$", g, re.S | re.M)
    if not m:
        problems.append("rootdocker_ok not found")
    else:
        body = m.group(1)
        for need in ('[ "$SOCK" = "/run/user/$WF_UID/docker.sock" ]', '[ -S "$SOCK" ]', '[ "$(stat -c %u "$SOCK")" = "$WF_UID" ]',
                     'install -d -m 0700 -o root -g root "$DHOME"', '[ "$(stat -c \'%u %a\' "$DHOME")" = "0 700" ]'):
            if need not in body:
                problems.append("rootdocker_ok lacks %r" % need)
    if re.search(r"^facts\(\) \{ \(svcread \"\$NR\" facts", g, re.M) is None:
        problems.append("facts does not read through svcread")
    if re.search(r'^svcread\(\) \{ \(cd / && env -i PATH=/usr/bin:/bin "\$PY" -I -S -B "\$@"\); \}$', g, re.M) is None:
        problems.append("svcread is not the root env -i form")
    a = texts.get("g1-phases-a.sh", "")
    for tag in ("k3-sampler.log", "k3dual-sampler.log"):
        line = next((l for _, l, _ in joined(a) if tag in l), "")
        if ROOT_CLIENT not in line or 'DOCKER_HOST="unix://$SOCK" docker' not in line:
            problems.append("the %s sampler is not the root client on $SOCK" % tag)
    b = texts.get("g1-phases-b.sh", "")
    line = next((l for _, l, _ in joined(b) if "docker events --filter type=container --filter event=start" in l), "")
    if "rootdocker_ok" not in line or 'env -i HOME="$DHOME" DOCKER_CONFIG="$DHOME"' not in line:
        problems.append("the exit-slice event stream is not the root client")
    if re.search(r'^xatt\(\) \{ svcread "\$NET" xatt', b, re.M) is None:
        problems.append("xatt does not read through svcread")
    for name, text in texts.items():
        for no, line, _ in joined(text):
            code = code_part(line)
            if re.search(r"\bsudo\s+-u\s+wellforge\b[^|]*\b(git|install -d|cat >)", code):
                problems.append("%s:%d writes a fixture as the service identity" % (name, no))
    problems += quiesce_audit(texts)
    return problems


def _func(text, name):
    m = re.search(r"^\s*%s\(\) \{\n(.*?)^\s*\}$" % re.escape(name), text, re.S | re.M)
    return m.group(1) if m else None


def quiesce_audit(texts):
    """Structural, not timing: every exempt command runs only while the service's main process is paused."""
    problems = []
    g, a, b = texts.get("g1-guest.sh", ""), texts.get("g1-phases-a.sh", ""), texts.get("g1-phases-b.sh", "")
    body = _func(g, "a20_quiesced")
    if body is None:
        problems.append("a20_quiesced not found")
    else:
        order = ['[ ! -e "$G1/state/a20-quiesce.failed" ]', '[ -z "${A20Q_PID:-}" ]', 'systemctl show -p ActiveState',
                 'x="$(a20_clean)" || a20q_fail', 'setsid /usr/bin/python3 -I "$NET" signal', '--sig CONT --after "$bound"',
                 'A20Q_PID="$pid"', "--sig STOP", 'a20q_all_stopped "$pid" "$st" || a20q_fail', '"$@" || rc=$?',
                 '-lt "$bound" ] && a20q_all_stopped', 'x="$(a20_clean)" && { clean=yes; break; }', "a20q_resume",
                 '[ "$clean" = yes ] || a20q_fail']
        pos = -1
        for need in order:
            i = body.find(need, pos + 1)
            if i < 0:
                problems.append("a20_quiesced lacks, or has out of order, %r" % need)
            else:
                pos = i
    if _func(g, "a20_clean") is None and "a20_clean() {" not in g:
        problems.append("a20_clean not found")
    elif "RI.verify(" not in g or "from forgenode import runtimeid as RI" not in g:
        problems.append("a20_clean does not use the product's own A20 check")
    for name, text in texts.items():
        for no, line, _ in joined(text):
            code = code_part(line)
            if re.search(r"(^|[|;&{]\s*|\$\(\s*)fnsvc\s", code) and not code.lstrip().startswith("pull_one()"):
                problems.append("%s:%d runs fnsvc outside pull_one" % (name, no))
            if re.search(r"(^|[|;&]\s*)pull_one\s", code) and "a20_quiesced 4 pull_one" not in code:
                problems.append("%s:%d runs pull_one outside a20_quiesced" % (name, no))
            for m in re.finditer(r"\ba20_quiesced\s+\S+\s+[^;&|)]*", code):
                if re.search(r"[0-9&]?>", m.group(0)):
                    problems.append("%s:%d redirects an a20_quiesced call (its evidence lines would join the output)" % (name, no))
            if re.search(r"(^|[;&|]\s*)(tamper_probes|k7_eacces)\s*$", code.strip()) and "a20_quiesced" not in code:
                problems.append("%s:%d runs an exempt probe outside a20_quiesced" % (name, no))
    tp = _func(g, "tamper_probes")
    if tp is None or 'AS_W="$(setpriv' not in tp or 'AS_S="$(cd / && sudo -u wellforge' not in tp:
        problems.append("the tamper probes are not inside tamper_probes")
    if "a20_quiesced tamper tamper_probes" not in g:
        problems.append("tamper_probes does not run through a20_quiesced")
    ke = _func(a, "k7_eacces")
    if ke is None or 'sudo -u wellforge /bin/cat "/proc/$cpid/environ"' not in ke:
        problems.append("the EACCES control is not inside k7_eacces")
    if "a20_quiesced K7 k7_eacces" not in a:
        problems.append("k7_eacces does not run through a20_quiesced")
    if body is not None:
        if 'printf \'%s %s %s %s\\n\' "$pid" "$st" "$res" "$wdf" > "$G1/state/a20-paused"' not in body:
            problems.append("a20_quiesced does not record the pause in state/a20-paused")
        if "trap 'a20q_resume; exit 143' INT TERM HUP" not in body or "trap 'a20q_resume' EXIT" not in body:
            problems.append("a20_quiesced does not resume (and exit) on a subshell's signal or exit")
    rs = _func(g, "a20q_resume") or ""
    for need in ('read -r A20Q_PID A20Q_ST A20Q_RES A20Q_WDF < "$G1/state/a20-paused"', '--sig CONT', 'touch "$A20Q_WDF"',
                 'kill "$A20Q_RES"', 'rm -f "$G1/state/a20-paused"', 'A20Q_PID=""'):
        if need not in rs:
            problems.append("a20q_resume lacks %r" % need)
    if "a20q_fail() { a20q_resume; touch \"$G1/state/a20-quiesce.failed\"; die" not in g:
        problems.append("a20q_fail does not resume, then mark, then die")
    if 'on_exit() { a20q_resume || true;' not in g or "trap 'a20q_resume || true;" not in g:
        problems.append("the EXIT/INT/TERM traps do not resume a paused service")
    if not re.search(r'^mark\(\) \{[^\n]*\n\s*\[ ! -e "\$G1/state/a20-quiesce.failed" \] \|\| die', g, re.M):
        problems.append("mark does not refuse after a failed quiesce")
    if "( A20Q_BOUND=180 a20_quiesced doctor doctor_raw" not in g:
        problems.append("doctor does not run through a20_quiesced")
    for name, text in texts.items():
        for no, line, _ in joined(text):
            code = code_part(line)
            if re.search(r"\bfn\s+doctor\b", code) and not code.lstrip().startswith("doctor_raw()"):
                problems.append("%s:%d runs doctor outside doctor_raw" % (name, no))
    if 'no_root_in_state "$1"' not in (_func(g, "restart_ready") or ""):
        problems.append("restart_ready does not check the state tree for root-owned files")
    i = b.find("netsvc claim2")
    pre, post = b[max(0, i - 400):i], b[i:i + 1100]
    if i < 0 or 'netpy stopped --pid "$SVC" --start "$SVCST"' not in pre or "a20_clean" not in post \
            or post.find('netpy stopped --pid "$SVC" --start "$SVCST"') < 0 \
            or post.find('netpy stopped --pid "$SVC" --start "$SVCST"') > post.find("a20_clean"):
        problems.append("claim2 is not bracketed by the paused check and the product's A20 check")
    return problems


def check(what, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + what + ((" - " + detail) if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


real = {}
for n in NAMES:
    with open(os.path.join(G1, n)) as f:
        real[n] = f.read()

found = audit(real)
check("the real driver files pass the A20 audit", found == [], "; ".join(found))


def mutant(what, name, old, new, count=1):
    t = dict(real)
    if t[name].count(old) < 1:
        check("mutant '%s' applies" % what, False, "pattern not found")
        return
    t[name] = t[name].replace(old, new, count)
    got = audit(t)
    check("negative control: %s is reported" % what, got != [], "audit found nothing")


mutant("wfdocker back to sudo as the service identity", "g1-guest.sh",
       '(cd / && env -i HOME="$DHOME" DOCKER_CONFIG="$DHOME" PATH=/usr/bin:/bin DOCKER_HOST="unix://$SOCK" docker "$@"); }',
       '(cd / && sudo -u wellforge env -i HOME=/var/lib/wellforge/home PATH=/usr/bin:/bin DOCKER_HOST="unix://$SOCK" docker "$@"); }')
mutant("an unmarked sudo -u wellforge command", "g1-phases-a.sh",
       'pa_put() { fxput "$1" "$2"; }', 'pa_put() { (cd / && sudo -u wellforge /bin/sh -c \'cat > "$1/$2"\' sh "$1" "$2"); }')
mutant("the K3 sampler back to sudo", "g1-phases-a.sh",
       'env -i HOME="$DHOME" DOCKER_CONFIG="$DHOME" PATH=/usr/bin:/bin DOCKER_HOST="unix://$SOCK" docker > "$G1/work/k3-sampler.log"',
       'sudo -u wellforge env -i HOME=/var/lib/wellforge/home PATH=/usr/bin:/bin DOCKER_HOST="unix://$SOCK" docker > "$G1/work/k3-sampler.log"')
mutant("the socket ownership check removed", "g1-guest.sh", ' && [ "$(stat -c %u "$SOCK")" = "$WF_UID" ]', "")
mutant("the exact socket path check removed", "g1-guest.sh", '[ "$SOCK" = "/run/user/$WF_UID/docker.sock" ] && ', "")
mutant("facts back to sudo", "g1-guest.sh", 'facts() { (svcread "$NR" facts',
       'facts() { (cd / && sudo -u wellforge env -i PATH=/usr/bin:/bin "$PY" -I -S -B "$NR" facts')
mutant("a second netsvc use", "g1-phases-b.sh", 'xatt() { svcread "$NET" xatt', 'xatt() { netsvc xatt')
mutant("a sixth, unreviewed exemption", "g1-phases-a.sh", 'pa_put() { fxput "$1" "$2"; }',
       'pa_put() { (cd / && sudo -u wellforge /bin/sh -c \'cat\'); }  # A20-exempt: convenience')
mutant("a reviewed exemption marker removed", "g1-phases-a.sh",
       "    # A20-exempt: the negative control must be the service uid to mean anything; only through a20_quiesced\n", "")
mutant("the exit-slice stream back to sudo", "g1-phases-b.sh",
       '(rootdocker_ok && cd / && exec env -i HOME="$DHOME" DOCKER_CONFIG="$DHOME" PATH=/usr/bin:/bin',
       '(cd / && exec sudo -u wellforge env -i HOME=/var/lib/wellforge/home PATH=/usr/bin:/bin')
mutant("a fixture write as the service identity", "g1-guest.sh", '  fxdir "$d" "$d/specs/0001-hello"',
       '  sudo -u wellforge install -d -m 0755 "$d/specs/0001-hello"  # A20-exempt: x')

mutant("pull outside the quiesce", "g1-guest.sh", "| A20Q_BOUND=1900 a20_quiesced 4 pull_one", "| pull_one")
mutant("a redirected a20_quiesced call (security F1)", "g1-guest.sh",
       'a20_quiesced 4 pull_one "$kind" "$ref" "$G1/work/pull-$name.json"',
       'a20_quiesced 4 pull_one "$kind" "$ref" "$G1/work/pull-$name.json" > "$G1/work/pull-$name.json" 2>&1')
mutant("the pause record no longer written", "g1-guest.sh",
       "  printf '%s %s %s %s\\n' \"$pid\" \"$st\" \"$res\" \"$wdf\" > \"$G1/state/a20-paused\"\n", "")
mutant("the subshell trap removed", "g1-guest.sh",
       "  if [ \"$BASHPID\" != \"$$\" ]; then trap 'a20q_resume' EXIT; trap 'a20q_resume; exit 143' INT TERM HUP; fi\n", "")
mutant("doctor run directly", "g1-guest.sh", "( A20Q_BOUND=180 a20_quiesced doctor doctor_raw \"$raw\" )", "( doctor_raw \"$raw\" )")
mutant("a second doctor call outside doctor_raw", "g1-guest.sh", 'doctor_rows > "$G1/work/doctor-final.txt" || true',
       'fn doctor --json > "$G1/work/doctor-final.txt" || true')
mutant("the traps no longer resume", "g1-guest.sh", "on_exit() { a20q_resume || true; ", "on_exit() { ")
mutant("mark ignores a failed quiesce", "g1-guest.sh",
       '  [ ! -e "$G1/state/a20-quiesce.failed" ] || die "$1" "an A20 quiesce failed in this phase: it cannot complete (state/a20-quiesce.failed)"\n', "")
mutant("a20q_fail without resume", "g1-guest.sh", 'a20q_fail() { a20q_resume; touch', 'a20q_fail() { touch')
mutant("the resumer no longer under setsid", "g1-guest.sh", 'setsid /usr/bin/python3 -I "$NET" signal', '/usr/bin/python3 -I "$NET" signal')
mutant("the all-tasks check removed", "g1-guest.sh", 'a20q_all_stopped "$pid" "$st" || a20q_fail', ':')
mutant("the hold check after the command removed", "g1-guest.sh", '-lt "$bound" ] && a20q_all_stopped "$pid" "$st"', '-lt 999999 ]')
mutant("the state-tree root check removed", "g1-guest.sh", '  no_root_in_state "$1"\n  systemctl restart', '  systemctl restart')
mutant("claim2 without the after-claim paused check", "g1-phases-b.sh",
       'netpy stopped --pid "$SVC" --start "$SVCST" < /dev/null || die "$scen" "A20: the service resumed during the second claim"', ":")
mutant("sudo -Hu wellforge spelled differently", "g1-phases-a.sh", 'pa_put() { fxput "$1" "$2"; }', 'pa_put() { sudo -Hu wellforge cat; }')
mutant("sudo --user=wellforge", "g1-phases-a.sh", 'pa_put() { fxput "$1" "$2"; }', 'pa_put() { sudo --user=wellforge cat; }')
mutant("sudo -u \"#uid\"", "g1-phases-a.sh", 'pa_put() { fxput "$1" "$2"; }', 'pa_put() { sudo -u "#$WF_UID" cat; }')
mutant("tamper probes run directly", "g1-guest.sh", "  a20_quiesced tamper tamper_probes", "  tamper_probes")
mutant("the EACCES control run directly", "g1-phases-a.sh", "a20_quiesced K7 k7_eacces", "k7_eacces")
mutant("the pause removed from a20_quiesced", "g1-guest.sh",
       'netpy signal --pid "$pid" --start "$st" --sig STOP < /dev/null || a20q_fail "$scen" "pause the service"', ":")
mutant("the after-check removed from a20_quiesced", "g1-guest.sh",
       'for ((i = 0; i < 10; i++)); do x="$(a20_clean)" && { clean=yes; break; }; sleep 1; done', "clean=yes")
mutant("the resumer removed from a20_quiesced", "g1-guest.sh",
       '--sig CONT --after "$bound" --unless-file "$wdf" \\\n    > /dev/null 2>&1 < /dev/null & res=$!', '--sig CONT\n res=0')
mutant("claim2 without the paused check", "g1-phases-b.sh",
       'netpy stopped --pid "$SVC" --start "$SVCST" < /dev/null || die "$scen" "A20: the service is not paused for the second claim"', ":")
mutant("a20_clean not the product's check", "g1-guest.sh", "r = RI.verify(", "r = dict(ok=True, bad=[], missing=[]) or (")

# behaviour: the real a20_quiesced under bash, with stubs that log every step
import subprocess
import tempfile

FN = ""
for _n in ("a20_quiesced", "a20q_resume", "a20q_fail"):
    _m = re.search(r"^%s\(\) \{.*?^\}\n" % _n, real["g1-guest.sh"], re.S | re.M) if _n != "a20q_fail" else \
        re.search(r"^a20q_fail\(\) \{[^\n]*\}\n", real["g1-guest.sh"], re.M)
    assert _m, _n
    FN += _m.group(0)
STUBS = r"""
LOG="$T/log"; : > "$LOG"
die() { echo "DIE $*" >> "$LOG"; exit 9; }
ev() { :; }
sleep() { :; }
hex8() { echo 0badc0de; }
systemctl() { [ "$1" = show ] && echo "${ACTIVE_STATE:-active}"; return 0; }
setsid() { echo "resumer-armed" >> "$LOG"; }
a20q_all_stopped() { [ "${NOT_STOPPED:-0}" = 0 ] && [ "$(cat "$T/pstate" 2>/dev/null)" = T ]; }
a20_clean() { local n; n=$(cat "$T/cleans" 2>/dev/null || echo 0); echo $((n + 1)) > "$T/cleans"
  if [ "$n" = 0 ]; then echo "clean-before" >> "$LOG"; [ "${DIRTY_BEFORE:-0}" = 0 ]; return; fi
  echo "clean-after" >> "$LOG"; [ "${DIRTY_AFTER:-0}" = 0 ]; }
netpy() { case "$1" in
  mainpid) echo "123 456" ;;
  signal) case " $* " in
          *" STOP "*) echo STOP >> "$LOG"; echo T > "$T/pstate" ;;
          *" CONT "*) echo CONT >> "$LOG"; echo R > "$T/pstate" ;; esac ;;
  stopped) [ "$(cat "$T/pstate" 2>/dev/null)" = T ] ;;
  esac; }
probe() { echo "CMD state=$(cat "$T/pstate" 2>/dev/null)" >> "$LOG"; }
"""


def quiesce(env):
    with tempfile.TemporaryDirectory() as t:
        pre = "touch $T/state/a20-quiesce.failed\n" if env.get("PRE_MARKER") else ""
        script = ("T=%s; G1=$T; NET=/nonexistent; mkdir -p $T/work $T/state\n%s\n%s\n%s"
                  "( a20_quiesced SC probe ); echo \"RC $?\" >> \"$LOG\"\n"
                  "[ -e $T/state/a20-quiesce.failed ] && echo MARKER >> \"$LOG\"\n") % (t, STUBS, FN, pre)
        e = dict(os.environ); e.update(env)
        subprocess.run(["bash", "-c", script], env=e, capture_output=True, text=True, timeout=60)
        with open(os.path.join(t, "log")) as f:
            return [ln for ln in f.read().split("\n") if ln]


def dies(got):
    return any(x.startswith("DIE") for x in got)


got = quiesce({})
check("quiesce: clean check, resumer armed, STOP, the command while stopped, clean check, CONT, rc 0",
      [x for x in got if x != "resumer-armed"] == ["clean-before", "STOP", "CMD state=T", "clean-after", "CONT", "RC 0"]
      and "resumer-armed" in got, repr(got))  # the resumer is a background job: its place before STOP is checked statically
got = quiesce({"DIRTY_BEFORE": "1"})
check("negative control: a foreign process before -> refused before any pause, the command never runs, marker set",
      "STOP" not in got and not any(x.startswith("CMD") for x in got) and dies(got) and "MARKER" in got, repr(got))
got = quiesce({"DIRTY_AFTER": "1"})
check("negative control: a foreign process left after -> resumed first, then the phase fails, marker set",
      "CONT" in got and dies(got) and got.index("CONT") < [i for i, x in enumerate(got) if x.startswith("DIE")][0]
      and "MARKER" in got, repr(got))
got = quiesce({"NOT_STOPPED": "1"})
check("negative control: the service's tasks not all stopped -> resumed, the command never runs",
      "CONT" in got and not any(x.startswith("CMD") for x in got) and dies(got), repr(got))
got = quiesce({"ACTIVE_STATE": "inactive"})
check("inactive service: the command runs without a pause (no dispatcher), rc 0",
      "STOP" not in got and "CMD state=" in got and "RC 0" in got, repr(got))
got = quiesce({"ACTIVE_STATE": "activating"})
check("negative control: a service that never settles -> refused, the command never runs, marker set",
      not any(x.startswith("CMD") for x in got) and "MARKER" in got and "STOP" not in got, repr(got))
# a killed subshell: its own trap resumes (TERM); after a SIGKILL the parent resumes from the pause record
KILL_SCRIPT = (
    "T=%s; G1=$T; NET=/nonexistent; mkdir -p $T/work $T/state\n%s\n%s\n"
    "hang() { echo \"CMD state=$(cat \"$T/pstate\")\" >> \"$LOG\"; while :; do command sleep 0.05; done; }\n"
    "( a20_quiesced SC hang ) & sp=$!\n"
    "for i in $(seq 1 200); do grep -q '^CMD' \"$LOG\" && break; command sleep 0.05; done\n"
    "kill -%s $sp; wait $sp 2>/dev/null\n"
    "echo PARENT >> \"$LOG\"; a20q_resume\n"
    "[ -e $T/state/a20-paused ] && echo RECORD-LEFT >> \"$LOG\"\n")
for sig in ("TERM", "KILL"):
    with tempfile.TemporaryDirectory() as t:
        with open(os.path.join(t, "s.sh"), "w") as f:
            f.write(KILL_SCRIPT % (t, STUBS, FN, sig))
        subprocess.run(["bash", os.path.join(t, "s.sh")], capture_output=True, text=True, timeout=60)
        with open(os.path.join(t, "log")) as f:
            got = [ln for ln in f.read().split("\n") if ln]
    where = got.index("CONT") if "CONT" in got else -1
    ok = "CMD state=T" in got and where >= 0 and "RECORD-LEFT" not in got and "PARENT" in got
    if ok and sig == "TERM":
        ok = where < got.index("PARENT")      # the subshell's own trap resumed
    elif ok:
        ok = where > got.index("PARENT")      # SIGKILL: only the parent, from the pause record
    check("a subshell killed with SIG%s while paused: the service is resumed and the record removed" % sig, ok, repr(got))
got = quiesce({"PRE_MARKER": "1"})
check("negative control: after a failed quiesce, a new one is refused without pausing",
      "STOP" not in got and not any(x.startswith("CMD") for x in got) and "RC 1" in got, repr(got))


# round 17 (§7.50): git runs as root (A20) over service-owned fixtures. A file:// clone starts upload-pack as its own process,
# which ignores the caller's -c safe.directory: every file:// clone must give upload-pack the exception for its exact source
# (never a wildcard), and no driver file may write git configuration outside a command line
def clone_audit(texts):
    import re
    bad = []
    for n, t in texts.items():
        for _n, ln, _c in joined(t):
            code = code_part(ln)
            if "clone" in code and "file://" in code:
                m = re.search(r'--upload-pack="git -c safe\.directory=(\$\w+)/\.git upload-pack" "file://(\$\w+)"', code)
                if not m or m.group(1) != m.group(2):
                    bad.append("%s: a file:// clone without its exact-source upload-pack exception: %s" % (n, code.strip()[:160]))
            if "clone" in code and "--filter=" in code and "file://" in code:
                m2 = re.search(r'-c remote\.origin\.uploadpack="git -c safe\.directory=(\$\w+)/\.git upload-pack"', code)
                m3 = re.search(r'"file://(\$\w+)"', code)
                if not m2 or not m3 or m2.group(1) != m3.group(1):
                    bad.append("%s: a partial clone whose lazy blob fetch lacks the exact-source exception: %s" % (n, code.strip()[:160]))
            if re.search(r"git[^|;&]*config\s+--(global|system)", code) or "safe.directory=*\" upload-pack" in code:
                bad.append("%s: git configuration outside a command line, or a wildcard for upload-pack: %s" % (n, code.strip()[:160]))
    return bad


got = clone_audit(real)
check("every file:// clone in the driver gives upload-pack its exact-source safe.directory exception (%d problem(s))"
      % len(got), got == [], "; ".join(got))
n_clone = sum(code_part(ln).count("file://") for t in real.values() for _n, ln, _c in joined(t) if "clone" in code_part(ln))
check("the clone audit is not vacuous (%d file:// clone(s) seen)" % n_clone, n_clone >= 2)
for desc, old_, new_ in (
        ("the exception dropped from the shallow clone",
         ' --upload-pack="git -c safe.directory=$s/.git upload-pack" "file://$s" "$d" \\\n                 || die H4 "shallow clone"',
         ' "file://$s" "$d" \\\n                 || die H4 "shallow clone"'),
        ("a wildcard given to upload-pack", 'safe.directory=$s/.git upload-pack" "file://$s" "$d" \\\n                 || die H4 "shallow',
         'safe.directory=*" upload-pack" "file://$s" "$d" \\\n                 || die H4 "shallow'),
        ("the lazy-fetch exception dropped from the partial clone",
         ' -c remote.origin.uploadpack="git -c safe.directory=$s/.git upload-pack" \\\n                 clone -q --filter',
         ' \\\n                 clone -q --filter'),
        ("the lazy-fetch exception naming another repository",
         '-c remote.origin.uploadpack="git -c safe.directory=$s/.git upload-pack" \\\n',
         '-c remote.origin.uploadpack="git -c safe.directory=$d/.git upload-pack" \\\n'),
        ("the exception naming another repository", '--upload-pack="git -c safe.directory=$s/.git upload-pack" "file://$s" "$d" || die H4 "partial',
         '--upload-pack="git -c safe.directory=$d/.git upload-pack" "file://$s" "$d" || die H4 "partial')):
    m = dict(real)
    src = m["g1-phases-a.sh"]
    hit = src.count(old_)
    m["g1-phases-a.sh"] = src.replace(old_, new_)
    check("negative control: %s is reported (fixture found %d)" % (desc, hit), hit == 1 and clone_audit(m) != [])


# §7.60: the driver runs under set -euo pipefail. `systemctl is-active` exits 3 for an inactive unit, so an assignment
# from it without `|| true` ends the phase silently (rc 3, no FAIL line) exactly when the units are stopped as required.
import re as _re
def isactive_audit(texts):
    bad = []
    for n, t in sorted(texts.items()):
        for ln in t.splitlines():
            code = ln.split("#", 1)[0] if not ln.lstrip().startswith("#") else ""
            if _re.search(r'[A-Za-z_]+="?\$\(systemctl is-active', code) and "|| true" not in code:
                bad.append("%s: %s" % (n, code.strip()[:160]))
    return bad
got = isactive_audit(real)
check("no assignment from systemctl is-active can end a set -e phase (%d problem(s))" % len(got), got == [], "; ".join(got))
m = dict(real)
m["g1-phases-b.sh"] = m["g1-phases-b.sh"] + '\n    st="$(systemctl is-active wellforge-node.service | tr \'\\n\' \' \')"\n'
check("negative control: an unguarded is-active assignment is reported", isactive_audit(m) != [])

print("%d failure(s)" % len(FAILS))
sys.exit(1 if FAILS else 0)
