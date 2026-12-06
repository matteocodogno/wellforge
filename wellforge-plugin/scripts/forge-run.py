#!/usr/bin/env python3
"""forge-run: a thin command line over the forgerun package (WF-007, AC-9.1).

This file parses arguments, reads JSON inputs, calls the public `forgerun.Store` API and prints
the result as canonical JSON on stdout (a human message goes to stderr). It holds no SQL and no
state logic: every rule - leases, fencing, idempotency, recovery - lives in the package, so the
CLI and a Python caller get the same answer.

Exit codes: 0 ok | 1 refused (a StoreError, or a failed doctor / replay check) | 2 usage
(bad arguments or JSON input) | 3 store unavailable (store_inaccessible, store_corrupted,
schema_unsupported, settings_unverified, sqlite_unsupported, store_tracked).
"""
import argparse
import json
import os
import sys
import uuid

# The package sits next to this file, so it is found from the plugin cache and the Codex layout
# alike (the same way forge-state.py reaches run-report.py).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import forgerun  # noqa: E402
from forgerun import StoreError, canonical  # noqa: E402

UNAVAILABLE = ("store_inaccessible", "store_corrupted", "schema_unsupported", "settings_unverified",
               "sqlite_unsupported", "store_tracked", "store_relocated")

EPILOG = """\
Scope and limits
  Fencing protects the store, not the world. A lease token is checked on every mutation the
  store itself makes (claim, renew, bind, complete, effect intent/confirm); it cannot stop a
  stale worker from touching files, branches or services outside the store.
  The store schedules and retries nothing: it never dispatches, resumes, claims or retries on
  its own. `recover` only classifies and records what a crash left behind.
  `recover` is run from here with no session probe and no effect verifier, so whatever needs one
  is reported as unverifiable; applying it (without --dry-run) moves such tasks to needs_human.
  A person decides with `resolve`. From recovery_required a person can only END a task
  (failed|cancelled) or a run (closed): an administrative end that does not imply the worker
  stopped and leaves every attempt and unresolved effect as it was. A task becomes ready by
  `recover`, or from needs_human by a resolve that names every open attempt (--attempt lost)
  and decides every unresolved effect (--effects), and only while its run is open. A waiting
  run is closed (administratively, result escalated|partial, never completed) only over
  terminal, never-started (abandoned) or ready tasks.

Inputs: --request-id makes a mutation idempotent (repeat it to retry safely; without it a fresh
id is generated, so a retried command is NOT deduplicated). JSON options take a JSON text,
@file, or - for stdin.
"""


MAX_INPUT_DEPTH = 64          # as the importer's: an input is a shallow document
EVENT_CAP = 256 * 1024        # the library's caps (store.MAX_EVENT_BYTES / MAX_FACT_BYTES)
DEFAULT_CAP = 64 * 1024


def _json_input(text, what, cap=DEFAULT_CAP):
    """A JSON value from `text`: literal JSON, `@path`, or `-` (stdin). At most `cap` bytes are
    read (an endless file or pipe is cut, not slurped), NaN/Infinity and nesting beyond
    MAX_INPUT_DEPTH are refused. Bad input is usage (exit 2); over the cap is `payload_too_large`,
    the code the library gives the same document (exit 1). Never a traceback."""
    try:
        if text == "-":
            raw = sys.stdin.buffer.read(cap + 1)
        elif text.startswith("@"):
            with open(text[1:], "rb") as f:
                raw = f.read(cap + 1)
        else:
            raw = text.encode("utf-8", "surrogateescape")
        if len(raw) > cap:
            raise StoreError("payload_too_large", "%s is capped at %d bytes" % (what, cap),
                             {"input": what, "cap": cap})
        return canonical.loads_strict(raw.decode("utf-8"), MAX_INPUT_DEPTH)
    except (OSError, ValueError) as e:  # UnicodeDecodeError is a ValueError
        raise ValueError("%s: not valid JSON input (%s)" % (what, e))


def _opt_json(text, what):
    return None if text is None else _json_input(text, what)


def _rid(args):
    return args.request_id or uuid.uuid4().hex


def _open(args):
    return forgerun.Store.open(args.start_dir)


def _parser():
    p = argparse.ArgumentParser(prog="forge-run", description=__doc__.split("\n\n")[0],
                                epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--start-dir", default=os.getcwd(),
                   help="directory the store is located from (default: current directory)")
    sub = p.add_subparsers(dest="verb", required=True, metavar="VERB")

    def verb(name, help_, parent=sub, mutating=True):
        sp = parent.add_parser(name, help=help_, description=help_)
        if mutating:
            sp.add_argument("--request-id", help="idempotency key (default: a fresh one)")
        return sp

    verb("doctor", "check the store without creating or changing it", mutating=False)
    verb("info", "show the store's location, schema version and settings", mutating=False)

    run = sub.add_parser("run", help="runs").add_subparsers(dest="sub", required=True, metavar="SUB")
    sp = verb("create", "start a run on a compiled plan", run)
    sp.add_argument("--feature", required=True)
    sp.add_argument("--command", required=True, dest="run_command")
    sp.add_argument("--plan", required=True, help="path of the compiled plan file")
    sp.add_argument("--worktree")
    sp = verb("close", "close a run", run)
    sp.add_argument("run_id")
    sp.add_argument("--result", required=True)
    sp = verb("show", "show a run and its tasks", run, mutating=False)
    sp.add_argument("run_id")

    task = sub.add_parser("task", help="tasks").add_subparsers(dest="sub", required=True, metavar="SUB")
    sp = verb("add", "add a task for a plan step", task)
    sp.add_argument("run_id")
    sp.add_argument("--ref", required=True)
    sp.add_argument("--ref-kind", required=True)
    sp = verb("claim", "take a lease on a task", task)
    sp.add_argument("task_id")
    sp.add_argument("--holder", required=True)
    sp.add_argument("--duration", type=int, dest="duration_s", help="lease seconds (library default)")
    sp.add_argument("--worktree")
    sp = verb("renew", "extend a lease", task)
    sp.add_argument("task_id")
    sp.add_argument("--holder", required=True)
    sp.add_argument("--token", required=True, type=int)
    sp.add_argument("--duration", type=int, dest="duration_s")
    sp = verb("bind", "bind an execution to the claimed attempt", task)
    sp.add_argument("task_id")
    sp.add_argument("--holder", required=True)
    sp.add_argument("--token", required=True, type=int)
    sp.add_argument("--execution-id", required=True)
    sp.add_argument("--session-id")
    sp = verb("complete", "finish a task", task)
    sp.add_argument("task_id")
    sp.add_argument("--holder", required=True)
    sp.add_argument("--token", required=True, type=int)
    sp.add_argument("--outcome", required=True, help="succeeded | failed | cancelled")
    sp.add_argument("--detail", help="JSON object")
    sp = verb("resolve", "a person's decision on a task in needs_human / recovery_required", task)
    sp.add_argument("task_id")
    _resolve_args(sp)

    ev = sub.add_parser("event", help="runtime events").add_subparsers(dest="sub", required=True, metavar="SUB")
    sp = verb("ingest", "record one runtime event (JSON object on stdin, or --file)", ev, mutating=False)
    sp.add_argument("--file", help="read the event from this file instead of stdin")

    ef = sub.add_parser("effect", help="external effects").add_subparsers(dest="sub", required=True, metavar="SUB")
    sp = verb("intent", "record the intent to perform an external effect", ef)
    sp.add_argument("task_id")
    sp.add_argument("--holder", required=True)
    sp.add_argument("--token", required=True, type=int)
    sp.add_argument("--effect-id", required=True)
    sp.add_argument("--kind", required=True)
    sp.add_argument("--intent", required=True, help="JSON object")
    sp.add_argument("--verification", required=True, help="JSON object: how to verify afterwards")
    sp = verb("confirm", "record what became of an intended effect", ef)
    sp.add_argument("task_id")
    sp.add_argument("--holder", required=True)
    sp.add_argument("--token", required=True, type=int)
    sp.add_argument("--effect-id", required=True)
    sp.add_argument("--outcome", required=True, help="done | not_done")
    sp.add_argument("--evidence", required=True, help="JSON object")

    fact = sub.add_parser("fact", help="trace facts").add_subparsers(dest="sub", required=True, metavar="SUB")
    sp = verb("record", "record a trace fact on a run", fact)
    sp.add_argument("run_id")
    sp.add_argument("--kind", required=True)
    sp.add_argument("--data", required=True, help="JSON object")

    sp = verb("recover", "one reconciliation pass over what a crash or expired lease left (no probe, "
                         "no verifier: unverifiable is reported; applying moves it to needs_human)", sub)
    sp.add_argument("--dry-run", action="store_true", help="classify and report; write nothing")

    sp = verb("resolve", "a person's decision on a task or a run", sub)
    _resolve_args(sp, target=True)

    ex = sub.add_parser("export", help="exports").add_subparsers(dest="sub", required=True, metavar="SUB")
    for name, what in (("jsonl", "the run's journal as JSONL"), ("trace", "a closed run as a v3 trace")):
        sp = verb(name, what, ex, mutating=False)
        sp.add_argument("run_id")
        sp.add_argument("path")

    sp = verb("import", "import a v1-v3 run trace as a historical, read-only run", sub)
    sp.add_argument("path")

    sp = verb("replay", "replay the journal and compare with the stored rows", sub, mutating=False)
    sp.add_argument("--verify", action="store_true", required=True)
    sp.add_argument("--run-id")
    return p


def _resolve_args(sp, target=False):
    if target:
        g = sp.add_mutually_exclusive_group(required=True)
        g.add_argument("--task-id")
        g.add_argument("--run-id")
    sp.add_argument("--decision", required=True)
    sp.add_argument("--resolved-by", required=True)
    sp.add_argument("--note")
    sp.add_argument("--effects", help="JSON object: effect_id -> done | not_done")
    sp.add_argument("--attempt", choices=["lost"],
                    help="declare the task's open attempt lost on your word (needed to make a "
                         "needs_human task ready while an attempt is still open)")
    sp.add_argument("--result", help="run result when closing (an administrative close: escalated|partial)")


def _resolve(store, args, task_id=None, run_id=None):
    return store.resolve(request_id=_rid(args), resolved_by=args.resolved_by, decision=args.decision,
                         note=args.note, task_id=task_id, run_id=run_id,
                         effects=_opt_json(args.effects, "--effects"), result=args.result,
                         attempt=args.attempt)


def _dispatch(args):
    """Returns (result, ok). `ok` False is a refusal reported with a result (exit 1)."""
    v, s = args.verb, getattr(args, "sub", None)
    if v == "doctor":
        res = forgerun.doctor(args.start_dir)
        codes = [c.get("code") for c in res["checks"] if not c["ok"]]
        if any(c in UNAVAILABLE for c in codes):
            raise _Unavailable(res)
        return res, res["ok"]
    with _open(args) as st:
        if v == "info":
            return st.info(), True
        if (v, s) == ("run", "create"):
            return st.create_run(request_id=_rid(args), feature=args.feature, command=args.run_command,
                                 plan_path=args.plan, worktree=args.worktree), True
        if (v, s) == ("run", "close"):
            return st.close_run(request_id=_rid(args), run_id=args.run_id, result=args.result), True
        if (v, s) == ("run", "show"):
            return st.get_run(args.run_id), True
        if (v, s) == ("task", "add"):
            return st.add_task(request_id=_rid(args), run_id=args.run_id, ref=args.ref,
                               ref_kind=args.ref_kind), True
        if (v, s) == ("task", "claim"):
            kw = {} if args.duration_s is None else {"duration_s": args.duration_s}
            return st.claim(request_id=_rid(args), task_id=args.task_id, holder=args.holder,
                            worktree=args.worktree, **kw), True
        if (v, s) == ("task", "renew"):
            return st.renew(request_id=_rid(args), task_id=args.task_id, holder=args.holder,
                            token=args.token, duration_s=args.duration_s), True
        if (v, s) == ("task", "bind"):
            return st.bind_execution(request_id=_rid(args), task_id=args.task_id, holder=args.holder,
                                     token=args.token, execution_id=args.execution_id,
                                     session_id=args.session_id), True
        if (v, s) == ("task", "complete"):
            return st.complete(request_id=_rid(args), task_id=args.task_id, holder=args.holder,
                               token=args.token, outcome=args.outcome,
                               detail=_opt_json(args.detail, "--detail")), True
        if (v, s) == ("task", "resolve"):
            return _resolve(st, args, task_id=args.task_id), True
        if (v, s) == ("event", "ingest"):
            return st.ingest_event(event=_json_input("@" + args.file if args.file else "-", "event",
                                                     EVENT_CAP)), True
        if (v, s) == ("effect", "intent"):
            return st.record_effect_intent(
                request_id=_rid(args), task_id=args.task_id, holder=args.holder, token=args.token,
                effect_id=args.effect_id, kind=args.kind, intent=_json_input(args.intent, "--intent"),
                verification=_json_input(args.verification, "--verification")), True
        if (v, s) == ("effect", "confirm"):
            return st.confirm_effect(
                request_id=_rid(args), task_id=args.task_id, holder=args.holder, token=args.token,
                effect_id=args.effect_id, outcome=args.outcome,
                evidence=_json_input(args.evidence, "--evidence")), True
        if (v, s) == ("fact", "record"):
            return st.record_fact(request_id=_rid(args), run_id=args.run_id, kind=args.kind,
                                  data=_json_input(args.data, "--data")), True
        if v == "recover":
            return st.recover(request_id=_rid(args), apply=not args.dry_run), True
        if v == "resolve":
            return _resolve(st, args, task_id=args.task_id, run_id=args.run_id), True
        if (v, s) == ("export", "jsonl"):
            return st.export_jsonl(args.run_id, args.path), True
        if (v, s) == ("export", "trace"):
            return st.export_trace(args.run_id, args.path), True
        if v == "import":
            return st.import_trace(args.path, request_id=_rid(args)), True
        if v == "replay":
            res = st.replay(args.run_id)
            return res, bool(res["identical"])
    raise ValueError("unhandled verb %r" % v)  # unreachable: argparse knows the verbs


class _Unavailable(Exception):
    def __init__(self, result):
        super().__init__("store unavailable")
        self.result = result


def main(argv=None):
    args = _parser().parse_args(argv)  # argparse exits 2 on a usage error
    try:
        result, ok = _dispatch(args)
    except _Unavailable as e:
        print(canonical.dumps(e.result))
        sys.stderr.write("forge-run: the store is unavailable (see the failed check)\n")
        return 3
    except StoreError as e:
        print(canonical.dumps({"error": e.to_dict()}))
        sys.stderr.write("forge-run: refused (%s): %s\n" % (e.code, e.message))
        return 3 if e.code in UNAVAILABLE else 1
    except ValueError as e:
        sys.stderr.write("forge-run: usage: %s\n" % e)
        return 2
    print(canonical.dumps(result))
    if not ok:
        sys.stderr.write("forge-run: the check did not pass (see the result)\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
