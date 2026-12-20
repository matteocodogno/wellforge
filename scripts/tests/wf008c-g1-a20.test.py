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
  6. fixture writes go through fxgit/fxput/fxdir (root, then chown to the service identity).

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

SWITCH = re.compile(r"\bsudo\s+-u\s+wellforge\b|\bsetpriv\b[^\n]*--reuid|\brunuser\b|\bsu\s+(-\s+)?wellforge\b")
EXEMPT = {
    "fnsvc() {": "fnsvc: images phase only",
    'AS_W="$(setpriv': "tamper probe as the mapped host uid",
    'AS_S="$(cd / && sudo -u wellforge': "tamper probe as the service identity",
    'if sudo -u wellforge /bin/cat "/proc/$cpid/environ"': "K7 EACCES negative control",
    "netsvc() {": "netsvc: claim2 while paused",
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
       "  # A20-exempt: one sub-second negative control, which must be the service uid to mean anything\n", "")
mutant("the exit-slice stream back to sudo", "g1-phases-b.sh",
       '(rootdocker_ok && cd / && exec env -i HOME="$DHOME" DOCKER_CONFIG="$DHOME" PATH=/usr/bin:/bin',
       '(cd / && exec sudo -u wellforge env -i HOME=/var/lib/wellforge/home PATH=/usr/bin:/bin')
mutant("a fixture write as the service identity", "g1-guest.sh", '  fxdir "$d" "$d/specs/0001-hello"',
       '  sudo -u wellforge install -d -m 0755 "$d/specs/0001-hello"  # A20-exempt: x')

print("%d failure(s)" % len(FAILS))
sys.exit(1 if FAILS else 0)
