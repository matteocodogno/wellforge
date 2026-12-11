#!/usr/bin/env python3
"""Check the harness capability declarations (adapters/contract/declarations/).

    python3 scripts/harness-contract.py validate [--root DIR]
    python3 scripts/harness-contract.py refs [--fix] [--root DIR]
    python3 scripts/harness-contract.py matrix --write|--check [--root DIR]
    python3 scripts/harness-contract.py sync [--root DIR]

validate  every declaration against the schema, its file name, every `file` reference (the quote
          must occur in the cited lines) and every `test`/`recorded_session` evidence path.
refs      only the references. With --fix, a reference whose lines moved is relocated when its
          quote occurs exactly once in the file; a second run changes nothing.
matrix    docs/HARNESS-CAPABILITIES.md and the capability block in each adapter README, both
          rendered from the declarations. --write rewrites them, --check fails on any drift and
          on a README per-hook row that contradicts the declaration (a README cannot upgrade a
          row, a declaration cannot claim `native` over a row the README marks as missing).
sync      refs --fix, then matrix --write, until nothing changes (at most 3 rounds): the one
          command to run after editing a declaration or a README line a declaration quotes.

A reference to a README line breaks when someone edits above it. That is the point of checking
it: a claim whose source cannot be found is a claim nobody can check. `refs --fix` is the cheap
way back to green.

Exit 0 = all good, 1 = a problem (printed), 2 = bad usage. Stdlib only.
"""
import argparse
import difflib
import os
import re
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


# ── the capability matrix ─────────────────────────────────────────────────────────────
# Everything below is a pure function of the declarations (and the schema's catalogue): no clock,
# no environment, no file order. Rendering twice, or from a shuffled list, gives the same bytes.
MATRIX_PATH = os.path.join("docs", "HARNESS-CAPABILITIES.md")
BLOCK_START = "<!-- wellforge-capabilities:start"
BLOCK_END = "<!-- wellforge-capabilities:end -->"
BLOCK_ANCHOR = "## Support tier (honest)"
GENERATED_BY = "python3 scripts/harness-contract.py sync"

LEVEL_LABEL = {
    "native": "native",
    "emulated": "emulated (by WellForge)",
    "partial": "partial",
    "unsupported": "unsupported",
    "unknown": "unknown",
}
PROVIDED_LABEL = {"harness": "harness capability", "wellforge": "WellForge guarantee", "none": "-"}
# `provided_by: wellforge` is only a guarantee when the entry names the guarantees it relies on;
# otherwise WellForge supplies a fallback it does not enforce (copying skills into a folder).
NO_GUARANTEE_LABEL = "WellForge fallback (no guarantee)"


def _provided(entry):
    if entry["provided_by"] == "wellforge" and not entry.get("guarantees"):
        return NO_GUARANTEE_LABEL
    return PROVIDED_LABEL[entry["provided_by"]]

# README per-hook row -> the capability it is evidence for (AC-5.2).
HOOK_CAPABILITY = {
    "pre-bash-guard": "hooks.block",
    "pre-file-guard": "hooks.block",
    "post-spec-guard": "hooks.block",
    "post-test-silencer-guard": "hooks.block",
    "stop-verify": "hooks.block",
    "trace-subagent": "usage",
}


class Model:
    """The declarations of one root, ready to render."""

    def __init__(self, root):
        self.root = root
        self.contract_dir = os.path.join(root, "adapters", "contract")
        self.schema = C.declaration_schema(self.contract_dir)
        self.versions = C.load_versions(self.contract_dir)
        self.version = self.versions["versions"][-1]["version"]
        self.ids = C.capability_ids(self.schema)
        self.categories = C.categories(self.schema)
        self.decls = []
        for path in C.declaration_paths(self.contract_dir):
            data = C._load_json(path)
            problems = C.validate_declaration(data, source=path, contract_dir=self.contract_dir)
            if problems:
                raise C.DeclarationError(os.path.relpath(path, root), problems)
            self.decls.append(C.Declaration(data))

    def offered(self, kind):
        """User-facing declarations of a kind. A test double is never one of them (AC-3.3)."""
        return sorted((d for d in self.decls if d.kind == kind and not d.test_double),
                      key=lambda d: d.harness)

    def category_of(self, cap):
        return self.categories[C.category_of(cap, self.schema)]


def _cell(text):
    return " ".join(str(text).split()).replace("|", "\\|")


def _note(entry):
    """Limitation and fallback for a gap, what would settle an unknown, the summary otherwise."""
    level = entry["level"]
    if level == "unknown":
        return f"Not established. What would settle it: {entry['settle']}"
    if level in ("emulated", "partial", "unsupported"):
        return f"{entry['limitation']} Fallback: {entry['fallback']}"
    return entry.get("summary", "")


def _evidence(entry):
    out = []
    for ref in entry["references"]:
        if ref["kind"] == "file":
            out.append(f"[`{ref['path']}:{ref['lines']}`](../{ref['path']}"
                       f"#L{ref['lines'].replace('-', '-L')})")
        else:
            out.append(f"[{ref['url']}]({ref['url']}) (read {ref['as_of']})")
    for ev in entry.get("evidence", []):
        if ev["kind"] == "live_pass":
            out.append(f"live pass {ev['date']}, {ev['harness_version']}")
        else:
            out.append(f"{ev['kind'].replace('_', ' ')}: `{ev['path']}`")
    return "<br>".join(out)


def _guarantees(entry):
    return ", ".join(f"[`{g}`](../adapters/contract/CONTRACT.md#{g})"
                     for g in entry.get("guarantees", [])) or "-"


def _counts(decl):
    caps = decl.capabilities.values()
    return (sum(1 for c in caps if c["verification"] == "verified"), len(decl.capabilities))


def render_matrix(model, decls=None):
    """docs/HARNESS-CAPABILITIES.md. `decls` overrides the declarations (tests shuffle them)."""
    if decls is not None:
        model = _with(model, decls)
    prompt, runtime = model.offered("prompt"), model.offered("runtime")
    out = [
        f"<!-- Generated by `{GENERATED_BY}` from adapters/contract/declarations/. "
        "Do not edit by hand: change a declaration and run the command. -->",
        "",
        "# Harness capability matrix",
        "",
        f"**Contract version {model.version}.** It is `0.x`: not stable, and any change may be "
        "incompatible until it is declared `1.0`, which happens only after two real runtime "
        "adapters (Claude Code, WF-005B, and Codex, WF-005C) pass the same conformance suite. "
        "The definitions, the support levels and the rules are in "
        "[`CONTRACT.md`](../adapters/contract/CONTRACT.md).",
        "",
        "This page is generated from one declaration per harness. Every value carries a "
        "reference to the file and line it came from, and a value is `verified` only when a "
        "test, a recorded session or a dated live pass backs it. Where nobody has established "
        "a capability the level is `unknown`, never a guess.",
        "",
        "## How to read it",
        "",
        "| Level | Meaning |",
        "|---|---|",
        "| native | The harness provides it. |",
        "| emulated (by WellForge) | WellForge provides it on top of the harness. |",
        "| partial | Provided, with a stated gap. |",
        "| unsupported | Not available; a fallback is applied. |",
        "| unknown | Nobody has established it; the table says what would settle it. |",
        "",
        "- **Declared or verified.** `declared` comes from documentation or from reading code. "
        "`verified` is backed by evidence (a test, a recorded session, a dated live pass). "
        "Host documentation is a reference, never evidence.",
        "- **Harness capability or WellForge guarantee.** A *harness capability* is what the host "
        "tool does itself. A *WellForge guarantee* is what WellForge enforces on top of it "
        "(a guard hook, sequential dispatch, the CI gates). The column *Provided by* says which, "
        "and the *Guarantees* column names the guarantees a row relies on. A row WellForge "
        "provides with no guarantee listed is labelled *WellForge fallback (no guarantee)*: "
        "WellForge supplies it but enforces nothing.",
        "- **Prompt or runtime adapter.** A *prompt adapter* generates the files a host tool "
        "reads and never runs a session: its row describes the host *as reached through those "
        "files*, not what the host could do if driven headlessly. A *runtime adapter* drives a "
        "session and is checked by the runtime conformance suite. The two are listed apart "
        "and are not comparable cell by cell.",
        "",
        "## Summary",
        "",
        "Prompt adapters. A cell reads `level · verification`.",
        "",
    ]
    head = ["Category", "Capability"] + [d.data["display_name"] for d in prompt]
    out.append("| " + " | ".join(head) + " |")
    out.append("|" + "---|" * len(head))
    for cap in model.ids:
        cells = [_cell(model.category_of(cap)), f"`{cap}`"]
        for d in prompt:
            e = d.capabilities[cap]
            cells.append(f"{e['level']} · {e['verification']}")
        out.append("| " + " | ".join(cells) + " |")
    out.append("")
    out.append("Verified values: " + "; ".join(
        f"{d.data['display_name']} {_counts(d)[0]} of {_counts(d)[1]}" for d in prompt) + ".")
    for d in prompt:
        out += _section(model, d)
    out += ["", "## Runtime adapters", ""]
    if not runtime:
        out.append("None yet. A runtime adapter for Claude Code (WF-005B) and one for Codex "
                   "(WF-005C) are planned; the interface and the conformance suite they must "
                   "pass are in [`adapters/runtime/`](../adapters/runtime/).")
    else:
        out.append("Declared by runtime adapters, each checked by the runtime conformance suite.")
        for d in runtime:
            out += _section(model, d)
    out += _execution_section(model)
    out += ["", "## WellForge guarantees", "",
            "What WellForge enforces on top of a harness. Each is defined in "
            "[`CONTRACT.md`](../adapters/contract/CONTRACT.md#wellforge-guarantees):", ""]
    out += [f"- [`{g}`](../adapters/contract/CONTRACT.md#{g})" for g in C.guarantee_ids(model.schema)]
    return "\n".join(out) + "\n"


def _execution_section(model):
    """Contract 0.2: every user-facing declaration that carries an `execution` block, whatever
    its kind (a prompt declaration may state its harness's execution status)."""
    decls = sorted((d for d in model.decls if d.execution and not d.test_double),
                   key=lambda d: (d.harness, d.kind))
    out = ["", "## Execution adapters (worker-launched)", "",
           "An execution adapter plans the argv of one task attempt, which the WF-008A worker "
           "runs, and decodes the attempt's captured output; it never starts, signals or waits "
           "on a process. A procedure it does not list cannot be dispatched to it: a run that "
           "needs one is refused, never skipped. Definitions and decode rules: "
           "[`CONTRACT.md`](../adapters/contract/CONTRACT.md#execution-adapters-worker-launched).",
           ""]
    if not decls:
        out.append("None yet.")
        return out
    out += ["| Harness | Declaration | Procedures | Resume | Usage | Cost cap | Verification | "
            "Note, or what would settle it | Evidence |",
            "|---|---|---|---|---|---|---|---|---|"]
    for d in decls:
        e = d.execution
        procs = ", ".join(f"`{p}` {lvl}" for p, lvl in sorted(e["procedures"].items())) or "none"
        note = e["note"] + (f" What would settle it: {e['settle']}" if e.get("settle") else "")
        name = f"{d.harness}.{d.kind}.json"
        out.append("| " + " | ".join([
            _cell(d.data["display_name"]),
            f"[`{name}`](../adapters/contract/declarations/{name})",
            procs, e["resume"], e["usage"], e["cap_kind"], e["verification"], _cell(note),
            _evidence(e)]) + " |")
    return out


def _with(model, decls):
    clone = Model.__new__(Model)
    clone.__dict__.update(model.__dict__)
    clone.decls = list(decls)
    return clone


def _section(model, d):
    verified, total = _counts(d)
    impl = d.data["implementation"]
    if d.kind == "runtime":
        kind = "runtime adapter: drives a session"
    elif d.data["implementation"]["kind"] == "plugin":
        kind = "prompt adapter: the plugin is the source the other adapters translate; it never runs a session"
    else:
        kind = "prompt adapter: generates files, never runs a session"
    out = ["", f"## {d.data['display_name']}", "",
           f"- Kind: {kind}.",
           f"- Implementation: [`{impl['path']}`](../{impl['path']}) ({impl['kind']}).",
           f"- Declaration: [`{d.harness}.{d.kind}.json`]"
           f"(../adapters/contract/declarations/{d.harness}.{d.kind}.json), "
           f"contract {d.data['contract_version']}.",
           f"- Harness version: {d.data['harness_version']}.",
           f"- Verified values: {verified} of {total}.", "",
           "| Capability | Level | Verification | Provided by | Guarantees | "
           "Limitation, fallback or what would settle it | Evidence |",
           "|---|---|---|---|---|---|---|"]
    for cap in model.ids:
        e = d.capabilities[cap]
        out.append("| " + " | ".join([
            f"`{cap}`", LEVEL_LABEL[e["level"]], e["verification"],
            _provided(e), _guarantees(e), _cell(_note(e)), _evidence(e),
        ]) + " |")
    return out


def render_block(model, d, readme_dir):
    """The generated capability block of one adapter README (no references: no line numbers)."""
    up = os.path.relpath(model.root, readme_dir).replace(os.sep, "/")
    verified, total = _counts(d)
    out = [
        f"{BLOCK_START} {d.harness} - generated by `{GENERATED_BY}`; do not edit by hand -->",
        f"What {d.data['display_name']} can do as reached through this adapter, from "
        f"[`{d.harness}.prompt.json`]({up}/adapters/contract/declarations/{d.harness}.prompt.json) "
        f"(contract {model.version}, {verified} of {total} values verified; the rest are "
        "declared). A *harness capability* is what the host tool does itself; a *WellForge "
        "guarantee* is what WellForge enforces on top of it.",
        "",
        "| Capability | Level | Provided by | Limitation, fallback or what would settle it |",
        "|---|---|---|---|",
    ]
    for cap in model.ids:
        e = d.capabilities[cap]
        out.append(f"| `{cap}` | {LEVEL_LABEL[e['level']]}, {e['verification']} | "
                   f"{_provided(e)} | "
                   f"{_cell(_note(e)) if e['level'] != 'native' else '-'} |")
    out += ["", f"References, evidence and the other harnesses: "
            f"[docs/HARNESS-CAPABILITIES.md]({up}/docs/HARNESS-CAPABILITIES.md).", BLOCK_END]
    return "\n".join(out)


def readme_path(model, d):
    return os.path.join(model.root, "adapters", d.harness, "README.md")


def apply_block(text, block):
    """`text` with the capability block replaced, or inserted under the support heading.
    Returns (new_text, error)."""
    a = text.find(BLOCK_START)
    if a != -1:
        b = text.find(BLOCK_END, a)
        if b == -1:
            return text, "capability block has a start marker and no end marker"
        return text[:a] + block + text[b + len(BLOCK_END):], None
    heading = f"\n{BLOCK_ANCHOR}\n"
    i = text.find(heading)
    if i == -1:
        return text, f"no {BLOCK_ANCHOR!r} heading to put the capability block under"
    j = i + len(heading)
    return text[:j] + "\n" + block + "\n" + text[j:], None


def readme_rows(text):
    """[(hook, mark)] for each per-hook table row: the hook is the first word of the first
    cell, the mark the first of ✓ ~ ✗ in the last cell."""
    rows = []
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        hook = cells[0].split(" ")[0]
        mark = cells[-1][:1]
        if hook in HOOK_CAPABILITY and mark in ("✓", "~", "✗"):
            rows.append((hook, mark))
    return rows


def row_problems(decl, text, name):
    """AC-5.2: a README per-hook row and the declaration must not contradict each other."""
    problems = []
    for hook, mark in readme_rows(text):
        cap = HOOK_CAPABILITY[hook]
        level = decl.level_of(cap)
        if mark == "✓" and level in ("unsupported", "unknown"):
            problems.append(f"{name}: {hook} is marked ported (✓) but {decl.harness} declares "
                            f"{cap} {level}")
        elif mark == "✗" and level == "native":
            problems.append(f"{name}: {hook} is marked not ported (✗) but {decl.harness} declares "
                            f"{cap} native")
        elif mark == "~" and level not in ("partial", "emulated", "unknown"):
            # `unknown` is allowed: the hook is ported and runs, and the capability it feeds is
            # not established (Codex trace-subagent: events are recorded, token usage is unknown)
            problems.append(f"{name}: {hook} is marked partial (~) but {decl.harness} declares "
                            f"{cap} {level}")
    return problems


def planned(model):
    """{absolute path: wanted text} for the matrix and every adapter README, plus problems."""
    want, problems = {}, []
    want[os.path.join(model.root, MATRIX_PATH)] = render_matrix(model)
    for d in model.offered("prompt"):
        path = readme_path(model, d)
        if not os.path.isfile(path):
            continue                      # the Claude Code plugin has no adapter README
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        name = os.path.relpath(path, model.root)
        problems += row_problems(d, text, name)
        new, err = apply_block(text, render_block(model, d, os.path.dirname(path)))
        if err:
            problems.append(f"{name}: {err}")
        else:
            want[path] = new
    return want, problems


def _read(path):
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read()


def cmd_matrix(root, write, check):
    try:
        model = Model(root)
    except C.DeclarationError as exc:
        print(f"FAIL {exc.source}")
        for p in exc.problems:
            print(f"  - {p}")
        return 1
    want, problems = planned(model)
    drift = 0
    for path in sorted(want):
        name = os.path.relpath(path, root)
        have = _read(path)
        if have == want[path]:
            print(f"ok   {name}" if check else f"unchanged {name}")
            continue
        if write:
            with open(path, "w", encoding="utf-8", newline="") as fh:
                fh.write(want[path])
            print(f"wrote {name}")
        else:
            drift += 1
            print(f"DRIFT {name}: not what the declarations render")
            diff = list(difflib.unified_diff((have or "").splitlines(), want[path].splitlines(),
                                             "committed", "rendered", lineterm="", n=0))
            for line in diff[:12]:
                print(f"    {line}")
            if len(diff) > 12:
                print(f"    ... {len(diff) - 12} more diff lines")
    for p in problems:
        print(f"FAIL {p}")
    if drift:
        print(f"run: {GENERATED_BY}")
    return 1 if (drift or problems) else 0


def cmd_sync(root):
    """matrix --write and refs --fix until a round changes nothing. The render goes first: a
    README block that was already written can shift a quoted line, and refs --fix then follows it."""
    for rnd in range(1, 4):
        changed = 0
        model = Model(root)
        want, problems = planned(model)
        for path in sorted(want):
            if _read(path) != want[path]:
                with open(path, "w", encoding="utf-8", newline="") as fh:
                    fh.write(want[path])
                print(f"round {rnd}: wrote {os.path.relpath(path, root)}")
                changed += 1
        if problems:
            for p in problems:
                print(f"FAIL {p}")
            return 1
        for path in C.declaration_paths(os.path.join(root, "adapters", "contract")):
            fixed, unfixable, n = C.fix_references(C._load_json(path), root)
            if unfixable:
                for p in unfixable:
                    print(f"FAIL {os.path.relpath(path, root)}: {p}")
                return 1
            if n:
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(C.dump_declaration(fixed))
                print(f"round {rnd}: {os.path.relpath(path, root)}: {n} reference(s) relocated")
                changed += n
        if not changed:
            print(f"stable after {rnd} round(s)")
            return cmd_validate(root)
    print("not stable after 3 rounds: a reference and a rendered line keep moving each other",
          file=sys.stderr)
    return 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=C.ROOT, help="repository root (default: this repository)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate")
    r = sub.add_parser("refs")
    r.add_argument("--fix", action="store_true")
    m = sub.add_parser("matrix")
    mode = m.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    sub.add_parser("sync")
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    root = os.path.abspath(args.root)
    if args.cmd == "validate":
        return cmd_validate(root)
    if args.cmd == "matrix":
        return cmd_matrix(root, args.write, args.check)
    if args.cmd == "sync":
        return cmd_sync(root)
    return cmd_refs(root, args.fix)


if __name__ == "__main__":
    sys.exit(main())
