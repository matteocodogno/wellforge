#!/usr/bin/env python3
"""The scripted process the fake execution adapter launches (a TEST DOUBLE, never a harness).

Standalone and standard library only: it runs under macOS /usr/bin/python3 (3.9) and inside the
python:3.12-slim worker image, where it is copied into the workspace repository. It imports
nothing from WellForge.

    exec_worker.py --script <json> [--procedure P] [--session-id ID | --resume ID]

The script is a JSON list of actions, run in order. Each writes JSON-lines events to stdout (the
format `FakeExecutionAdapter.decode` reads) or acts on the working directory:

    {"do": "init", "session_id"?, "model"?, "effort"?, "resume"?: "ok"|"fail"}
        an init event. Under --resume the session is the resumed one, unless "resume": "fail",
        which answers under a fresh session id (a resume that did not happen).
    {"do": "write", "path": <relative>, "text": <str>, "append"?: bool}
        write (or append to) a file inside the working directory.
    {"do": "commit", "message": <str>}
        `git add -A` + `git commit` when ./.git exists; otherwise a log event says it was skipped.
    {"do": "sleep", "seconds": <number>}      silent: no output at all.
    {"do": "crash", "code"?: <int>}           flush, then os._exit(code) (default 70).
    {"do": "exit", "code"?: <int>}            flush, then exit normally with code (default 0).
    {"do": "usage", "snapshots"?: [...]} | {"do": "usage", <snapshot fields>}
        cumulative usage snapshots, one event each (per model when several).
    {"do": "effect", "id": <str>, "repeatable": bool, "counter": <absolute path>, "confirm"?: bool}
        an intent event, one line appended to the counter file (the real execution a test
        counts), then a confirm event unless "confirm" is false.
    {"do": "message", "text": <str>}          a non-final assistant message.
    {"do": "final", "text": <str>}            the final assistant text.
    {"do": "log", "text": <str>}              a log event (its text never decides anything).
    {"do": "result", "status": "success"|"error", "text"?, "error"?}   the typed terminal event.
    {"do": "malformed", "text"?: <str>}       a line that is not valid JSON.
    {"do": "raw", "text": <str>}              any raw stdout line, verbatim.
    {"do": "stderr", "text": <str>}           a line on stderr.

No action emits a terminal on its own: a script without "result" ends with nothing terminal.
Exit codes: 0 done, 2 bad script or arguments, 3 git failed, else what "crash"/"exit" asked.
"""
import json
import os
import subprocess
import sys
import time
import uuid

USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
              "cost_usd")


class ScriptError(Exception):
    pass


def emit(obj):
    sys.stdout.write(json.dumps(obj, sort_keys=True) + "\n")
    sys.stdout.flush()


def raw(text):
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def parse_args(argv):
    opts = {"script": None, "procedure": None, "session_id": None, "resume": None}
    flags = {"--script": "script", "--procedure": "procedure", "--session-id": "session_id",
             "--resume": "resume"}
    i = 0
    while i < len(argv):
        key = flags.get(argv[i])
        if key is None or i + 1 >= len(argv):
            raise ScriptError(f"bad argument {argv[i]!r}")
        opts[key] = argv[i + 1]
        i += 2
    if opts["script"] is None:
        raise ScriptError("--script is required")
    if opts["session_id"] and opts["resume"]:
        raise ScriptError("--session-id and --resume are exclusive")
    try:
        script = json.loads(opts["script"])
    except ValueError as exc:
        raise ScriptError(f"--script is not JSON: {exc}")
    if not isinstance(script, list) or not all(isinstance(a, dict) and "do" in a for a in script):
        raise ScriptError("--script must be a JSON list of {\"do\": ...} actions")
    return opts, script


def inside_cwd(rel):
    if not isinstance(rel, str) or not rel or os.path.isabs(rel):
        raise ScriptError(f"path must be relative: {rel!r}")
    base = os.path.realpath(os.getcwd())
    full = os.path.realpath(os.path.join(base, rel))
    if full == base or not full.startswith(base + os.sep):
        raise ScriptError(f"path escapes the working directory: {rel!r}")
    parts = os.path.relpath(full, base).split(os.sep)
    if parts[0] == ".git":
        raise ScriptError("the script does not write inside .git")
    return full


class Worker:
    def __init__(self, opts):
        self.opts = opts
        self.session = opts["resume"] or opts["session_id"] or str(uuid.uuid4())
        self.model = "fake-model"

    def do_init(self, a):
        resumed = self.opts["resume"] is not None
        if resumed and a.get("resume") == "fail":
            self.session = str(uuid.uuid4())
            resumed = False
        if a.get("session_id"):
            self.session = a["session_id"]
        if a.get("model"):
            self.model = a["model"]
        emit({"type": "init", "session_id": self.session, "resumed": resumed,
              "model": self.model, "effort": a.get("effort")})

    def do_write(self, a):
        full = inside_cwd(a.get("path"))
        text = a.get("text", "")
        if not isinstance(text, str):
            raise ScriptError("write: text must be a string")
        parent = os.path.dirname(full)
        if not os.path.isdir(parent):
            os.makedirs(parent)
        with open(full, "a" if a.get("append") else "w", encoding="utf-8") as fh:
            fh.write(text)

    def do_commit(self, a):
        if not os.path.exists(".git"):
            emit({"type": "log", "text": "commit skipped: no .git in the working directory"})
            return
        git = ["git", "-c", "user.name=wellforge-fake", "-c", "user.email=fake@invalid",
               "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
        for args in (["add", "-A"],
                     ["commit", "-q", "--no-verify", "--allow-empty", "-m",
                      a.get("message") or "fake worker commit"]):
            try:
                r = subprocess.run(git + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            except OSError as exc:
                sys.stderr.write(f"git is not available: {exc}\n")
                sys.exit(3)
            if r.returncode != 0:
                sys.stderr.write(r.stderr.decode("utf-8", "replace"))
                sys.exit(3)

    def do_sleep(self, a):
        time.sleep(float(a.get("seconds", 0)))

    def do_crash(self, a):
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(int(a.get("code", 70)))

    def do_exit(self, a):
        sys.stdout.flush()
        sys.exit(int(a.get("code", 0)))

    def do_usage(self, a):
        snaps = a.get("snapshots")
        if snaps is None:
            snaps = [{k: v for k, v in a.items() if k != "do"}]
        for s in snaps:
            snap = {"type": "usage", "session_id": s.get("session_id", self.session),
                    "model": s.get("model", self.model), "scope": s.get("scope", "main"),
                    "cumulative_across_resume": bool(s.get("cumulative_across_resume", True)),
                    "cost_kind": s.get("cost_kind",
                                       "estimate" if s.get("cost_usd") is not None else None)}
            for k in USAGE_KEYS:
                snap[k] = s.get(k)
            emit(snap)

    def do_effect(self, a):
        eid, counter = a.get("id"), a.get("counter")
        if not isinstance(eid, str) or not eid:
            raise ScriptError("effect: id is required")
        if not isinstance(counter, str) or not os.path.isabs(counter):
            raise ScriptError("effect: counter must be an absolute path")
        repeatable = bool(a.get("repeatable", False))
        emit({"type": "effect", "effect_id": eid, "phase": "intent", "repeatable": repeatable})
        with open(counter, "a", encoding="utf-8") as fh:
            fh.write(f"{eid} pid={os.getpid()}\n")
        if a.get("confirm", True):
            emit({"type": "effect", "effect_id": eid, "phase": "confirm",
                  "repeatable": repeatable})

    def do_message(self, a):
        emit({"type": "message", "role": "assistant", "text": str(a.get("text", "")),
              "final": False})

    def do_final(self, a):
        emit({"type": "message", "role": "assistant", "text": str(a.get("text", "")),
              "final": True})

    def do_log(self, a):
        emit({"type": "log", "text": str(a.get("text", ""))})

    def do_result(self, a):
        status = a.get("status")
        if status not in ("success", "error"):
            raise ScriptError("result: status must be success or error")
        emit({"type": "result", "status": status, "text": a.get("text"),
              "error": a.get("error")})

    def do_malformed(self, a):
        raw(a.get("text", '{"type": "result", "status": "succ'))

    def do_raw(self, a):
        raw(str(a.get("text", "")))

    def do_stderr(self, a):
        sys.stderr.write(str(a.get("text", "")) + "\n")
        sys.stderr.flush()


def main(argv):
    try:
        opts, script = parse_args(argv)
        worker = Worker(opts)
        for action in script:
            fn = getattr(worker, "do_" + str(action["do"]), None)
            if fn is None:
                raise ScriptError(f"unknown action {action['do']!r}")
            fn(action)
    except ScriptError as exc:
        sys.stdout.flush()
        sys.stderr.write(f"exec_worker: {exc}\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
