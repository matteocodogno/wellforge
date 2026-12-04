#!/usr/bin/env python3
"""Check the harness capability declarations (adapters/contract/declarations/).

    python3 scripts/harness-contract.py validate [--root DIR]
    python3 scripts/harness-contract.py refs [--fix] [--root DIR]

validate  every declaration against the schema, its file name, every `file` reference (the quote
          must occur in the cited lines) and every `test`/`recorded_session` evidence path.
refs      only the references. With --fix, a reference whose lines moved is relocated when its
          quote occurs exactly once in the file; a second run changes nothing.

A reference to a README line breaks when someone edits above it. That is the point of checking
it: a claim whose source cannot be found is a claim nobody can check. `refs --fix` is the cheap
way back to green.

Exit 0 = all good, 1 = a problem (printed), 2 = bad usage. Stdlib only.
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "adapters", "runtime"))

from wellforge_harness import contract as C  # noqa: E402


def cmd_validate(root):
    results = C.check_all(root)
    if not results:
        print("no declarations found under adapters/contract/declarations/", file=sys.stderr)
        return 1
    bad = 0
    for path, problems in results.items():
        name = os.path.relpath(path, root)
        if problems:
            bad += 1
            print(f"FAIL {name}")
            for p in problems:
                print(f"  - {p}")
        else:
            print(f"ok   {name}")
    print(f"\n{len(results) - bad} valid, {bad} invalid")
    return 1 if bad else 0


def cmd_refs(root, fix):
    contract_dir = os.path.join(root, "adapters", "contract")
    paths = C.declaration_paths(contract_dir)
    if not paths:
        print("no declarations found under adapters/contract/declarations/", file=sys.stderr)
        return 1
    bad = 0
    for path in paths:
        name = os.path.relpath(path, root)
        data = C._load_json(path)
        problems = C.check_references(data, root)
        if problems and fix:
            data, unfixable, changed = C.fix_references(data, root)
            if changed:
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(C.dump_declaration(data))
                print(f"fixed {name}: {changed} reference(s) relocated")
            problems = unfixable + C.check_references(data, root)
        if problems:
            bad += 1
            print(f"FAIL {name}")
            for p in problems:
                print(f"  - {p}")
            if not fix:
                print("  run: python3 scripts/harness-contract.py refs --fix")
        else:
            print(f"ok   {name}")
    return 1 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=C.ROOT, help="repository root (default: this repository)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate")
    r = sub.add_parser("refs")
    r.add_argument("--fix", action="store_true")
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    root = os.path.abspath(args.root)
    if args.cmd == "validate":
        return cmd_validate(root)
    return cmd_refs(root, args.fix)


if __name__ == "__main__":
    sys.exit(main())
