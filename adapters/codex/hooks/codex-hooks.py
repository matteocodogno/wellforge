#!/usr/bin/env python3
"""codex-hooks.py — which WellForge hooks the Codex RUNTIME will run in a project.

    codex-hooks.py effective --root R [--cwd C]   one line per hook: hook <name> <source> <dir>
    codex-hooks.py record    --root R             verify, then write (or remove) the handoff record
    codex-hooks.py check     --root R --hook H    may the PROJECT copy of H step aside? (0 = yes)
    codex-hooks.py fingerprint --root R --plugin-root P

WHY
The same runner ships in the Codex plugin (<pkg>/hooks/) and, with `$wf-setup --hooks`, in a
project (.codex/wellforge/hooks/). Up to 2.84.0 the PLUGIN copy stepped aside whenever the
project's .codex/hooks.json merely MENTIONED the project runner. Codex does not load an
untrusted project's hooks at all, so in exactly that case nothing ran: a file's presence had
been taken for an active, trusted registration.

THE RULE NOW
  * The plugin's copy never steps aside, for any hook.
  * The MANDATORY guards (MANDATORY below) never step aside in the project copy either. Which
    hooks a session really runs depends on layers no record can see: a .codex/config.toml in a
    subdirectory of the project, launch flags (`--disable plugins`), managed and system
    configuration. A cached answer about the plugin's guards could therefore be true for the
    root and false for the session, and a guard would run zero times. Run twice, a guard
    refuses twice — harmless — so both copies always run them.
  * stop-verify blocks a turn (spec drift, code that does not compile), so it is MANDATORY too.
  * The informational hooks (HANDOFF: session start, lint, the subagent trace)
    may step aside in the project copy, because running them twice is noise (two traces of one
    subagent, two lint reports), not protection. They do so only on a handoff record that
    `record` wrote after the runtime reported the plugin's copy enabled and trusted, and whose
    fingerprint still matches.

The answer comes from the runtime, not from files: `codex app-server` answers `hooks/list`
with every hook it would run for a directory, its source (plugin / project / user ...), the
command, whether it is enabled and its trust status. It changes no configuration, but it is a
Codex process: it opens Codex's state files in CODEX_HOME while it runs.

THE HANDOFF RECORD
${XDG_STATE_HOME:-~/.local/state}/wellforge/codex-handoff/<sha256(root, codex home)>.json,
outside every repository, 0600, written only by `record`. It names the project, the Codex home,
the plugin root the runtime reported, the HANDOFF hooks verified there, and a fingerprint over
the Codex config, the project's .codex/config.toml and the plugin's hook files, taken before
and after the query (a change in between writes no record). It caches a runtime answer: it is
not a credential (a process running as the user can write it, as it can the Codex config).

WHICH codex
WELLFORGE_CODEX_BIN when set, and then only it. Otherwise the first `codex` on PATH that is an
ABSOLUTE entry outside the project (a relative entry such as node_modules/.bin, or a binary
inside the repository, would let the repository answer for the runtime), else the Codex app's.

stdlib only. Exit codes: 0 yes / done, 1 no, 3 the Codex runtime could not be asked, 64 usage.
"""
import argparse
import datetime
import hashlib
import json
import os
import select
import stat
import subprocess
import sys
import time

SCHEMA = "wellforge-codex-handoff/v1"

# (eventName as hooks/list reports it, matcher, hook) — the table adapters/codex/generate.py
# wf_hooks() writes into both hooks.json files. scripts/tests/codex-handoff.test.py pins the
# two against each other.
EXPECTED = (
    ("sessionStart", None, "session-start"),
    ("preToolUse", "^Bash$", "pre-bash-guard"),
    ("preToolUse", "^apply_patch$", "pre-file-guard"),
    ("postToolUse", "^apply_patch$", "post-lint"),
    ("postToolUse", "^apply_patch$", "post-spec-guard"),
    ("postToolUse", "^apply_patch$", "post-test-silencer-guard"),
    ("stop", None, "stop-verify"),
    ("subagentStop", "^wf-", "trace-subagent"),
    ("subagentStop", "^wf-", "subagent-decisions-guard"),
)
NAMES = tuple(n for _, _, n in EXPECTED)
# Never handed off, in either copy: the guards. Everything else is HANDOFF.
MANDATORY = ("pre-bash-guard", "pre-file-guard", "post-spec-guard", "post-test-silencer-guard",
             "subagent-decisions-guard", "stop-verify")
HANDOFF = tuple(n for n in NAMES if n not in MANDATORY)
TRUSTED = ("trusted", "managed")
# The plugin runner must say it never steps aside (run-hook.sh). 2.84.0's runner stepped aside
# whenever the project's hooks.json mentioned the project runner; a project copy stepping
# aside for THAT runner would leave neither running. The fingerprint covers run-hook.sh, so a
# record made for a runner with this line stops counting the moment the runner changes.
PROTOCOL = "# wellforge-codex-handoff: plugin-never-steps-aside v1"
PROJECT_CMD = 'bash "$(git rev-parse --show-toplevel 2>/dev/null || pwd)/.codex/wellforge/hooks/run-hook.sh" {}'
APP_BUNDLE = "/Applications/Codex.app/Contents/Resources/codex-cli/bin/codex"


class Unavailable(Exception):
    """The Codex runtime could not be asked (no binary, no answer, an error answer)."""


def real(p):
    return os.path.realpath(p)


def inside(path, root):
    path, root = real(path), real(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def codex_home():
    return real(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"))


def _executable(p):
    return bool(p) and os.path.isfile(p) and os.access(p, os.X_OK)


def codex_bin(root):
    """See WHICH codex in the module docstring."""
    pinned = os.environ.get("WELLFORGE_CODEX_BIN")
    if pinned:
        if _executable(pinned):
            return pinned
        raise Unavailable(f"WELLFORGE_CODEX_BIN={pinned} is not an executable")
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d or not os.path.isabs(d):
            continue
        c = os.path.join(d, "codex")
        if _executable(c) and not inside(c, root):
            return c
    for c in (APP_BUNDLE, os.path.expanduser("~" + APP_BUNDLE)):
        if _executable(c) and not inside(c, root):
            return c
    raise Unavailable("no codex binary (an absolute PATH entry outside the project, the Codex "
                      "app, or WELLFORGE_CODEX_BIN)")


class _Lines:
    """Newline-delimited reads from a pipe with a deadline. select() on the raw fd plus our
    own buffer: a buffered readline() can hold a second message select() never reports."""

    def __init__(self, fd):
        self.fd, self.buf = fd, b""

    def next(self, deadline):
        while b"\n" not in self.buf:
            left = deadline - time.monotonic()
            if left <= 0:
                raise Unavailable("codex app-server did not answer in time")
            ready, _, _ = select.select([self.fd], [], [], min(left, 0.5))
            if not ready:
                continue
            chunk = os.read(self.fd, 65536)
            if not chunk:
                raise Unavailable("codex app-server closed its output")
            self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        return line


def hooks_list(root, cwd, timeout=10.0):
    """The runtime's hooks for `cwd` (inside `root`), via `codex app-server` (JSON-RPC, stdio)."""
    try:
        p = subprocess.Popen([codex_bin(root), "app-server"], cwd=cwd, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError as e:
        raise Unavailable(f"codex app-server did not start: {e}")
    lines = _Lines(p.stdout.fileno())
    deadline = time.monotonic() + timeout
    try:
        def send(msg):
            p.stdin.write((json.dumps(msg) + "\n").encode())
            p.stdin.flush()

        def recv(want):
            while True:
                try:
                    msg = json.loads(lines.next(deadline))
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("id") == want:
                    if "error" in msg:
                        raise Unavailable(f"codex app-server: {msg['error']}")
                    return msg.get("result") or {}

        send({"id": 1, "method": "initialize",
              "params": {"clientInfo": {"name": "wellforge-codex-hooks", "version": "1"}}})
        recv(1)
        send({"method": "initialized"})
        send({"id": 2, "method": "hooks/list", "params": {"cwds": [cwd]}})
        result = recv(2)
    except OSError as e:
        raise Unavailable(f"codex app-server: {e}")
    finally:
        try:
            p.stdin.close()          # EOF first: the server can exit on its own
            p.wait(timeout=2)
        except Exception:  # noqa: BLE001 — then make sure it is gone
            p.terminate()
            try:
                p.wait(timeout=2)
            except Exception:  # noqa: BLE001
                p.kill()
    data = result.get("data")
    if not isinstance(data, list):
        raise Unavailable("hooks/list answered without data")
    for entry in data:
        if isinstance(entry, dict) and entry.get("cwd") in (cwd, real(cwd)):
            if entry.get("errors"):
                raise Unavailable(f"hooks/list reported errors: {entry['errors']}")
            return [h for h in entry.get("hooks") or [] if isinstance(h, dict)]
    raise Unavailable("hooks/list did not answer for this directory")


def classify(root, hooks):
    """{source: {name: hooks-dir}} for every hook that is enabled, trusted and EXACTLY ours.

    A plugin hook counts as delivered only when its runner speaks PROTOCOL: a 2.84.0 plugin
    runner exits 0 whenever the project's hooks.json mentions the project runner, so the
    runtime listing it trusted would say nothing about whether its guard runs."""
    want = {}
    for e, m, n in EXPECTED:
        want.setdefault((e, m), []).append(n)
    out = {"native": {}, "project": {}, "old_runner": False}
    project_src = real(os.path.join(root, ".codex", "hooks.json"))
    for h in hooks:
        if h.get("enabled") is not True or h.get("trustStatus") not in TRUSTED:
            continue
        if h.get("handlerType", "command") != "command":
            continue
        names = want.get((h.get("eventName"), h.get("matcher")), [])
        cmd, src = h.get("command"), h.get("sourcePath")
        if not isinstance(cmd, str) or not isinstance(src, str) or "\n" in src:
            continue
        if h.get("source") == "plugin" and str(h.get("pluginId", "")).startswith("wellforge@"):
            if os.path.basename(src) != "hooks.json":
                continue
            proot = os.path.dirname(os.path.dirname(src))
            if not speaks_protocol(proot):
                out["old_runner"] = True
                continue
            for n in names:
                if cmd == f'bash "{proot}/hooks/run-hook.sh" {n}':
                    out["native"][n] = os.path.join(real(proot), "hooks")
        elif h.get("source") == "project" and real(src) == project_src:
            for n in names:
                if cmd == PROJECT_CMD.format(n):
                    out["project"][n] = os.path.join(real(root), ".codex", "wellforge", "hooks")
    return out


def native_root(classes):
    roots = {os.path.dirname(d) for d in classes["native"].values()}
    return roots.pop() if len(roots) == 1 else None


def speaks_protocol(plugin_root):
    try:
        with open(os.path.join(plugin_root, "hooks", "run-hook.sh")) as f:
            return any(line.rstrip("\n") == PROTOCOL for line in f)
    except OSError:
        return False


def _file_part(h, label, path):
    h.update(label.encode() + b"\0")
    try:
        with open(path, "rb") as f:
            h.update(hashlib.sha256(f.read()).digest())
    except OSError:
        h.update(b"<absent>")
    h.update(b"\0")


def fingerprint(root, plugin_root, home=None):
    """sha256 over the config and hook files the handoff decision rested on."""
    h = hashlib.sha256(SCHEMA.encode() + b"\0")
    home = home or codex_home()
    _file_part(h, "codex-config", os.path.join(home, "config.toml"))
    _file_part(h, "project-config", os.path.join(root, ".codex", "config.toml"))
    hooks = os.path.join(plugin_root, "hooks")
    for top in ("hooks.json", "run-hook.sh", "codex-hooks.py"):
        _file_part(h, top, os.path.join(hooks, top))
    files = []
    for dp, dns, fns in os.walk(os.path.join(hooks, "scripts")):
        dns[:] = sorted(d for d in dns if d != "__pycache__")
        files += [os.path.join(dp, f) for f in fns if not f.endswith(".pyc")]
    for f in sorted(files, key=lambda p: os.path.relpath(p, hooks).encode()):
        _file_part(h, os.path.relpath(f, hooks), f)
    return h.hexdigest()


def record_path(root, home=None):
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    key = hashlib.sha256((real(root) + "\0" + (home or codex_home())).encode()).hexdigest()
    return os.path.join(base, "wellforge", "codex-handoff", key + ".json")


def read_record(path):
    """The record, or None when it is absent, unsafe or unreadable."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
        return None
    try:
        with open(path) as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) and rec.get("schema") == SCHEMA else None


def _remove(path):
    try:
        if os.path.lexists(path):
            os.unlink(path)
    except OSError:
        pass


def cmd_effective(a):
    root = real(a.root)
    cwd = real(a.cwd) if a.cwd else root
    if not inside(cwd, root):
        cwd = root
    classes = classify(root, hooks_list(root, cwd))
    for n in NAMES:
        if n in classes["native"]:
            print(f"hook {n} native {classes['native'][n]}")
        elif n in classes["project"]:
            print(f"hook {n} project {classes['project'][n]}")
        else:
            print(f"hook {n} none -")
    return 0


def cmd_record(a):
    root, home = real(a.root), codex_home()
    path = record_path(root, home)

    def say(msg):
        if not a.quiet:
            print(msg)

    try:
        classes = classify(root, hooks_list(root, root))
    except Unavailable:
        _remove(path)
        raise
    proot = native_root(classes)
    handed = sorted(n for n in classes["native"] if n in HANDOFF)
    if classes["old_runner"]:
        _remove(path)
        say("handoff: not recorded — the installed WellForge plugin's runner predates the "
            "handoff (it steps aside for project hooks), so the project's hooks keep running")
        return 1
    if not proot or not handed:
        _remove(path)
        say("handoff: not recorded — the Codex runtime runs none of the WellForge plugin's "
            "informational hooks here, enabled and trusted, so the project's copies keep running")
        return 1
    before = fingerprint(root, proot, home)
    try:
        again = classify(root, hooks_list(root, root))
    except Unavailable:
        _remove(path)
        raise
    if again != classes or fingerprint(root, proot, home) != before:
        _remove(path)
        say("handoff: not recorded — the configuration changed while it was being checked; "
            "run it again")
        return 1
    rec = {"schema": SCHEMA, "root": root, "codex_home": home, "plugin_root": proot,
           "hooks": handed, "fingerprint": before,
           "recorded": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(rec, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)
    say(f"handoff: recorded — the plugin runs {', '.join(handed)}, enabled and trusted, so the "
        f"project's copies of those step aside; the guards always run in both")
    return 0


def cmd_check(a):
    if a.hook not in HANDOFF:
        return 1                     # MANDATORY (or unknown): never steps aside
    root, home = real(a.root), codex_home()
    rec = read_record(record_path(root, home))
    if rec is None or rec.get("root") != root or rec.get("codex_home") != home:
        return 1
    hooks, proot = rec.get("hooks"), rec.get("plugin_root")
    if not isinstance(hooks, list) or a.hook not in hooks:
        return 1
    if not isinstance(proot, str) or not speaks_protocol(proot):
        return 1
    return 0 if rec.get("fingerprint") == fingerprint(root, proot, home) else 1


def cmd_fingerprint(a):
    print(fingerprint(real(a.root), real(a.plugin_root)))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="codex-hooks.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("effective", "record", "check", "fingerprint"):
        s = sub.add_parser(name)
        s.add_argument("--root", required=True)
        if name == "effective":
            s.add_argument("--cwd")
        if name == "check":
            s.add_argument("--hook", required=True)
        if name == "record":
            s.add_argument("--quiet", action="store_true")
        if name == "fingerprint":
            s.add_argument("--plugin-root", required=True)
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 64 if e.code else 0
    if not os.path.isdir(a.root):
        print(f"codex-hooks: no such directory: {a.root}", file=sys.stderr)
        return 64
    try:
        return {"effective": cmd_effective, "record": cmd_record, "check": cmd_check,
                "fingerprint": cmd_fingerprint}[a.cmd](a)
    except Unavailable as e:
        print(f"codex-hooks: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
