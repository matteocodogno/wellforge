#!/usr/bin/env python3
"""context-pack.py — the context a dev agent needs for ONE task (WF-024 P3).

    context-pack.py <feature> <task-id> [--root DIR]

Prints markdown with, in order:
  Task                  the task's own lines from tasks.md (title, refs, deps, touch, done when)
  Acceptance criteria   the FULL text of every AC the task's refs name (continuation lines too)
  Plan sections         every plan.md section whose heading names one of those ACs, plus every
                        section the task cites as `§n` / `§n.m`
  Dependencies          deps / completes-after with their state, open pending decisions
  Security invariants   spec sections headed Security / Invariant(s), plan `## Security`
  Authorized scope      the task's touch: paths (the files it may change)
  Retrieve on demand    every other spec/plan heading, ADRs the plan names, other files in the
                        spec directory — `normative: false` ones marked as non-normative

Nothing the task references is dropped: an AC id or `§` reference that cannot be found is listed
under "Unresolved references" (exit 0 — the agent then reads the full document). The pack is a
starting point, never a ceiling: the agent may read anything else it needs and must not skip an
AC. Standard library only; reuses forge-state.py's tasks parser.
"""
import argparse
import importlib.util
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("forge_state", os.path.join(HERE, "forge-state.py"))
fs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fs)

AC_ID = re.compile(r"\bAC-\d+(?:\.\d+)*\b")
SECTION_REF = re.compile(r"§\s*(\d+(?:\.\d+)*)")
HEADING = re.compile(r"^(#{2,6})\s+(.*)$")


def read(path):
    try:
        return open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return None


def body_lines(text):
    if text is None:
        return []
    if text.startswith("---"):
        parts = text.split("---", 2)
        text = parts[2] if len(parts) == 3 else text
    return text.splitlines()


def frontmatter(text):
    if not text or not text.startswith("---"):
        return {}
    parts = text.split("---", 2)
    return fs._fm_fields(parts[1]) if len(parts) == 3 else {}


def resolve_feature(root, token):
    specs = os.path.join(root, "specs")
    hits = sorted(d for d in os.listdir(specs) if os.path.isdir(os.path.join(specs, d))
                  and (d == token or token in d)) if os.path.isdir(specs) else []
    exact = [d for d in hits if d == token]
    if exact:
        return exact[0]
    if len(hits) != 1:
        raise SystemExit(f"context-pack: feature {token!r} matches {len(hits)} spec directories: {hits}")
    return hits[0]


def task_block(lines, tid):
    """The task line and its indented field lines."""
    out, on = [], False
    for line in lines:
        m = fs.TASK_LINE.match(line)
        if m:
            idm = fs._TASK_ID.match(line[m.end():].strip())
            on = bool(idm) and idm.group(1).upper() == tid.upper()
            if on:
                out.append(line)
            continue
        if on:
            if line.strip() == "" or line[:1] in (" ", "\t"):
                if line.strip():
                    out.append(line)
                continue
            on = False
    return out


def ac_text(lines, ac):
    """Full text of one AC bullet, continuation lines included."""
    pat = re.compile(r"^(\s*)-\s*\**" + re.escape(ac) + r"\b")
    for i, line in enumerate(lines):
        m = pat.match(line)
        if not m:
            continue
        indent = len(m.group(1))
        out = [line]
        for nxt in lines[i + 1:]:
            if not nxt.strip() or HEADING.match(nxt):
                break
            lead = len(nxt) - len(nxt.lstrip())
            if lead <= indent and nxt.lstrip().startswith("-"):
                break
            if lead <= indent and not nxt.lstrip().startswith("-") and lead == 0:
                break
            out.append(nxt)
        return out
    return None


def us_row(lines, ac):
    """An AC added by amendment lives in a table row as `**n.m** …` (WF-008: `| US-1 | **1.1** …`,
    `| M8 | **17.1 (new)** …`); the whole row is quoted."""
    m = re.match(r"AC-(\d+)\.(\d+(?:\.\d+)*)$", ac)
    if not m:
        return None
    for line in lines:
        if line.lstrip().startswith("|") and \
                re.search(r"\*\*" + re.escape(m.group(1) + "." + m.group(2)) + r"(?![\d.])", line):
            return line
    return None


def sections(lines):
    """[(level, title, start, end)] for every ## … ###### heading."""
    heads = [(i, len(m.group(1)), m.group(2).strip()) for i, l in enumerate(lines) if (m := HEADING.match(l))]
    out = []
    for k, (i, lvl, title) in enumerate(heads):
        end = len(lines)
        for j, l2, _ in heads[k + 1:]:
            if l2 <= lvl:
                end = j
                break
        out.append((lvl, title, i, end))
    return out


def number_of(title):
    m = re.match(r"(\d+(?:\.\d+)*)[.)]?\s", title)
    return m.group(1) if m else None


def build(root, feature, tid):
    d = os.path.join(root, "specs", feature)
    rel = f"specs/{feature}"
    tasks_text = read(os.path.join(d, "tasks.md"))
    if tasks_text is None:
        raise SystemExit(f"context-pack: {rel}/tasks.md not found")
    t_lines = body_lines(tasks_text)
    block = task_block(t_lines, tid)
    if not block:
        raise SystemExit(f"context-pack: task {tid} not found in {rel}/tasks.md")
    task_text = "\n".join(block)
    parsed = {t["id"].upper(): t for t in fs.parse_tasks(os.path.join(d, "tasks.md")) if t.get("id")}
    task = parsed.get(tid.upper(), {})
    questions = fs.parse_questions(os.path.join(d, "tasks.md"))

    spec_lines = body_lines(read(os.path.join(d, "spec.md")))
    plan_text = read(os.path.join(d, "plan.md"))
    plan_lines = body_lines(plan_text)

    refs = list(dict.fromkeys(AC_ID.findall(task.get("refs") or "") or AC_ID.findall(block[0])))
    sec_refs = list(dict.fromkeys(SECTION_REF.findall(task_text)))
    unresolved, out = [], []
    out.append(f"# Context pack: {rel} {tid.upper()}\n")
    out.append("Starting point, not a ceiling: read anything else you need; never skip an AC.\n")
    out.append("## Task\n")
    out += block
    out.append("\n## Acceptance criteria\n")
    for ac in refs:
        txt = ac_text(spec_lines, ac)
        if txt:
            out += txt
            continue
        row = us_row(plan_lines, ac) or us_row(spec_lines, ac)
        if row:
            out.append(f"_({ac} is defined in an amendment table row, quoted whole:)_")
            out.append(row)
        else:
            unresolved.append(f"{ac} (not found in spec.md or an amendment table row)")
    if not refs:
        out.append("_(the task's refs name no AC id)_")

    used = set()
    out.append("\n## Plan sections\n")
    plan_secs = sections(plan_lines)
    for lvl, title, s, e in plan_secs:
        num = number_of(title)
        if any(re.search(re.escape(ac) + r"\b", title) for ac in refs) or (num is not None and num in sec_refs):
            if any(s >= us and e <= ue for us, ue in used):
                continue
            used.add((s, e))
            out += plan_lines[s:e]
            out.append("")
    for r in sec_refs:
        if not any(number_of(t) == r for _, t, _, _ in plan_secs):
            unresolved.append(f"§{r} (no plan.md heading numbered {r})")
    if not used:
        out.append("_(no plan section names this task's ACs or is cited by it — see Retrieve on demand)_"
                   if plan_text is not None else "_(no plan.md: mvp tier — read tasks.md `## Architecture notes`)_")
    if plan_text is None:
        arch = [x for x in sections(t_lines) if x[1].lower().startswith("architecture notes")]
        for _, _, s, e in arch:
            out += t_lines[s:e]

    out.append("\n## Dependencies\n")
    state = {k: v["checked"] for k, v in parsed.items()}
    qstate = {q["id"]: q for q in questions}
    for key, label in (("deps", "deps (start)"), ("completes_after", "completes-after (completion)")):
        ids = task.get(key) or []
        if not ids:
            continue
        parts = []
        for i in ids:
            if i in qstate:
                parts.append(f"{i} ({'OPEN — ' + qstate[i]['text'] if qstate[i]['open'] else 'answered'})")
            elif i in state:
                parts.append(f"{i} ({'done' if state[i] else 'not done'})")
            else:
                parts.append(f"{i} (unknown)")
                unresolved.append(f"{i} in {key} (no such task or decision)")
        out.append(f"- {label}: " + ", ".join(parts))
    if not (task.get("deps") or task.get("completes_after")):
        out.append("- none")

    out.append("\n## Security invariants\n")
    found = False
    for lines, name, pat in ((spec_lines, "spec.md", r"security|invariant"), (plan_lines, "plan.md", r"^(?:\d+(?:\.\d+)*\.?\s+)?security\b")):
        for lvl, title, s, e in sections(lines):
            if lvl == 2 and re.search(pat, title, re.I):
                out.append(f"_(from {name})_")
                out += lines[s:e]
                out.append("")
                found = True
    if not found:
        out.append("_(no Security / Invariants section in spec.md or plan.md)_")

    out.append("\n## Authorized scope (touch:)\n")
    paths = fs._touch_paths(task.get("touch"))
    out += [f"- `{p}`" for p in paths] or ["- unknown — the task declares no footprint; ask before widening it"]

    out.append("\n## Retrieve on demand\n")
    for name, lines in (("spec.md", spec_lines), ("plan.md", plan_lines)):
        heads = [f"{'  ' * (lvl - 2)}- {title}" for lvl, title, s, e in sections(lines)
                 if not (name == "plan.md" and (s, e) in used)]
        if heads:
            out.append(f"{rel}/{name}:")
            out += heads
    adrs = sorted(set(re.findall(r"docs/adr/[\w.-]+\.md", plan_text or "")))
    if adrs:
        out.append("ADRs named by the plan:")
        out += [f"- {a}" for a in adrs]
    others = []
    for f in sorted(os.listdir(d)):
        if f in ("spec.md", "plan.md", "tasks.md") or not f.endswith(".md"):
            continue
        fm = frontmatter(read(os.path.join(d, f)))
        mark = " (normative: false — history/background, not loaded by default)" \
            if str(fm.get("normative", "")).lower() == "false" else ""
        others.append(f"- {rel}/{f}{mark}")
    if others:
        out.append("Other files in the spec directory:")
        out += others

    if unresolved:
        out.append("\n## Unresolved references\n")
        out += [f"- {u} — read the full document" for u in unresolved]
    return "\n".join(out) + "\n", unresolved


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("feature")
    ap.add_argument("task")
    ap.add_argument("--root", default=".")
    a = ap.parse_args()
    root = os.path.abspath(a.root)
    text, _ = build(root, resolve_feature(root, a.feature), a.task)
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
