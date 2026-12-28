#!/usr/bin/env python3
"""WellForge feature state — deterministic, machine-readable, one pass over specs/.

  forge-state.py [--specs-dir specs] [--runs-dir .forge/runs] [--feature NNN-slug] [--json]

WHY THIS EXISTS
/wellforge:status, :triage, :done and :promote each used to have the MODEL read every
spec's frontmatter, count checkboxes in tasks.md, and call run-report.py to find verdicts —
four re-derivations of the same state, on every heartbeat. That is slow, costs tokens for
work a loop does better, cannot be unit-tested, and silently tolerates `status: doen`
(a typo the model reads as "done-ish" and a schema rejects outright). The heartbeat skill
already draws the line this script implements: discovery is deterministic, only judgment
is agentic.

Everything here is mechanical. Nothing in this file decides whether work is GOOD — it
reports what is on disk: statuses, counts, dates, verdicts, and whether the tier's done
gate is met. The prose, the triage narrative and every judgment stay with the model.

Pure stdlib except pyyaml for frontmatter (optional, like run-report.py — without it the
script still runs and says which features it could not parse, rather than guessing).
Run-trace loading is imported from run-report.py, never reimplemented.
"""
import argparse
import datetime
import glob
import hashlib
import importlib.util
import json
import os
import posixpath
import re
import subprocess
import sys

SCHEMA_VERSION = "forge-state/v1"
HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)


# ── loaders shared with run-report.py (one implementation, not two) ──────────────
def _run_report():
    spec = importlib.util.spec_from_file_location("run_report", os.path.join(HERE, "run-report.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def load_schema():
    p = os.path.join(PLUGIN, "config", "spec-frontmatter.schema.json")
    try:
        return json.load(open(p))
    except Exception:  # noqa: BLE001 — a missing schema disables validation, never the report
        return None


# ── frontmatter ──────────────────────────────────────────────────────────────────
def read_frontmatter(path):
    """Return (dict, error). Missing file → (None, None): absence is not an error here."""
    if not os.path.exists(path):
        return None, None
    text = open(path, encoding="utf-8", errors="replace").read()
    if not text.startswith("---"):
        return {}, "no frontmatter block"
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, "unterminated frontmatter block"
    try:
        import yaml
    except ImportError:
        return {}, "pyyaml unavailable — frontmatter not parsed"
    try:
        data = yaml.safe_load(parts[1]) or {}
    except Exception as e:  # noqa: BLE001
        return {}, f"unparseable YAML ({e})"
    if not isinstance(data, dict):
        return {}, "frontmatter is not a mapping"
    # YAML turns 2026-06-04 into a date and 003 into an int; normalise for comparison.
    return {k: (v.isoformat() if isinstance(v, (datetime.date, datetime.datetime)) else v)
            for k, v in data.items()}, None


def validate(fm, artifact, schema):
    """Minimal JSON-Schema subset — enums, required, patterns, the three conditionals.

    Deliberately not a full validator and deliberately not a dependency: the schema file is
    small and fixed, and a `pip install jsonschema` between an agent and its own status
    command is a worse trade than 40 lines.
    """
    problems = []
    if not schema or fm is None:
        return problems
    spec = schema.get("artifacts", {}).get(artifact)
    if not spec:
        return problems
    defs = schema.get("$defs", {})

    def resolve(node):
        ref = node.get("$ref")
        if ref and ref.startswith("#/$defs/"):
            return defs.get(ref.split("/")[-1], {})
        return node

    for key in spec.get("required", []):
        if key not in fm:
            problems.append(f"{artifact}: missing required `{key}`")
    for key, raw in spec.get("properties", {}).items():
        if key not in fm:
            continue
        rule = resolve(raw)
        val = fm[key]
        if "enum" in rule and val not in rule["enum"]:
            problems.append(f"{artifact}: `{key}: {val}` is not one of {rule['enum']}")
        if "const" in rule and val != rule["const"]:
            problems.append(f"{artifact}: `{key}` must be `{rule['const']}`, got `{val}`")
        if "pattern" in rule and isinstance(val, str) and not re.match(rule["pattern"], val):
            problems.append(f"{artifact}: `{key}: {val}` does not match {rule['pattern']}")
        if rule.get("minLength") and isinstance(val, str) and len(val) < rule["minLength"]:
            problems.append(f"{artifact}: `{key}` is empty")
    for cond in spec.get("allOf", []):
        want = cond.get("if", {}).get("properties", {})
        if all(fm.get(k) == v.get("const") for k, v in want.items()):
            for key in cond.get("then", {}).get("required", []):
                if key not in fm:
                    problems.append(f"{artifact}: `status: {list(want.values())[0]['const']}` "
                                    f"requires `{key}` ({cond.get('description','')})".rstrip())
    return problems


# ── tasks ────────────────────────────────────────────────────────────────────────
TASK_LINE = re.compile(r"^\s*-\s*\[( |x|X)\]\s")


def count_tasks(path):
    if not os.path.exists(path):
        return {"total": 0, "checked": 0, "present": False}
    total = checked = 0
    body = open(path, encoding="utf-8", errors="replace").read()
    # Skip the frontmatter so an `- [ ]` inside it is never a task.
    if body.startswith("---"):
        body = body.split("---", 2)[-1]
    for line in body.splitlines():
        m = TASK_LINE.match(line)
        if m:
            total += 1
            if m.group(1).lower() == "x":
                checked += 1
    return {"total": total, "checked": checked, "present": True}


# ── the canonical closing task (WF-006 K6, option A) ─────────────────────────────
# `/wellforge:tasks` always appends one task: "all gates green, spec status → done". It can only be
# ticked after the official eval passes, so the official eval's precondition ("every task
# checked") excludes THAT task and no other. It is identified by structure, never by position:
#   1. the task TITLE (the text before ` — refs:`) carries the canonical phrase
#      `all gates green` ... `→ done` (or `-> done`), case-insensitive;
#   2. its `refs:` field is exactly `all ACs` (anchored: "AC-3, not all ACs" does not qualify);
#   3. every path of ALL its `touch:` lines (backticked or not) is normalised, relative, `..`-free,
#      symlink-safe and lies inside the feature's own spec directory
#      (`specs/<slug>/...`), at least one path.
# EXACTLY ONE task may carry the phrase, and it must meet 2 and 3. Zero, two or more phrase
# carriers, or one that fails 2/3, exempt NOTHING: every task must then be checked, as for the
# done gate. The done gate itself never reads this: it always needs every task, closing included.
CLOSING_PHRASE = re.compile(r"\ball gates green\b.*?(?:→|->)\s*done\b", re.I)
_TASK_ID = re.compile(r"^\*{0,2}(T?\d+[a-z]?)\*{0,2}\s*[:.]", re.I)
_FIELD = re.compile(r"^\s*(?:-\s*)?(touch|refs|deps|completes-after|done when)\s*:\s*(.*)$", re.I)


def parse_tasks(path):
    """tasks.md → [{id, title, checked, refs, touch}] in file order; [] when absent."""
    if not os.path.exists(path):
        return []
    body = open(path, encoding="utf-8", errors="replace").read()
    if body.startswith("---"):
        body = body.split("---", 2)[-1]
    tasks = []
    for line in body.splitlines():
        m = TASK_LINE.match(line)
        if m:
            text = line[m.end():].strip()
            head, sep, tail = text.partition(" — refs:")
            ref_text = re.split(r" — (?:deps|completes-after):", tail)[0].strip() if sep else ""
            idm = _TASK_ID.match(head)
            tasks.append({"id": idm.group(1) if idm else None,
                          "title": head[idm.end():].strip() if idm else head.strip(),
                          "checked": m.group(1).lower() == "x", "refs": ref_text, "touch": None,
                          "deps": _edge_ids(_inline_field(text, "deps")),
                          "completes_after": _edge_ids(_inline_field(text, "completes-after"))})
            continue
        fm = _FIELD.match(line) if tasks and line[:1] in (" ", "\t") else None
        if fm and fm.group(1).lower() in ("deps", "completes-after"):
            key = "deps" if fm.group(1).lower() == "deps" else "completes_after"
            tasks[-1][key] = tasks[-1][key] + _edge_ids(fm.group(2))
            continue
        if fm and fm.group(1).lower() == "touch":
            # every `touch:` line counts, never just the last one
            prev = tasks[-1]["touch"]
            tasks[-1]["touch"] = fm.group(2) if prev is None else f"{prev}, {fm.group(2)}"
    return tasks


# ── start vs completion dependencies, pending decisions (WF-024 P1) ──────────────
# `deps:` blocks the START of a task (unchanged meaning). `completes-after:` lets a task be
# worked on but not ticked until its blockers are done. An id is a task (`T3`) or a pending
# decision (`Q1`) from the `## Pending decisions` section; an open question therefore blocks
# exactly the tasks that name it, and independent work continues.
_QUESTION = re.compile(r"^\s*-\s*(Q\d+)\s*\((open|answered[^)]*)\)\s*:\s*(.*)$", re.I)


def _inline_field(text, name):
    m = re.search(r" — " + re.escape(name) + r":\s*(.*?)(?= — [a-z-]+:|$)", text, re.I)
    return m.group(1) if m else ""


def _edge_ids(value):
    """The task/decision ids a `deps:`/`completes-after:` value names, in order.

    Older task lists wrote prose here ("T1–T5", "T3 (shared check-all.sh)", "fix round 2"),
    so only id-shaped tokens are edges: `T3`, `3`, `T13a`, `Q1`, and ranges `T1–T5` /
    `T1-T5`, which expand. Prose is ignored, exactly as it always was."""
    out = []
    text = value or ""
    for m in re.finditer(r"\b(T?)(\d+)\s*[–-]\s*T?(\d+)\b|\b(T\d+[a-z]?|Q\d+)\b", text, re.I):
        if m.group(2):
            lo, hi = int(m.group(2)), int(m.group(3))
            if 0 < hi - lo <= 200:
                out += [f"T{i}" for i in range(lo, hi + 1)]
            continue
        out.append(m.group(4).upper())
    return [i[0].upper() + i[1:] for i in out]


def parse_questions(path):
    """`## Pending decisions` → [{id, open, text, blocks, malformed}]. Not checkbox lines, so they
    are never counted as tasks.

    Fails closed: any `- Qn …` line that is not exactly `(open)` or `(answered …)` under that
    heading — a typo'd state, a misspelled heading, a question written elsewhere — is read as
    OPEN and reported, so a malformed line can never satisfy "no open question"."""
    if not os.path.exists(path):
        return []
    out, inside = [], False
    body = open(path, encoding="utf-8", errors="replace").read()
    if body.startswith("---"):
        body = body.split("---", 2)[-1]
    for line in body.splitlines():
        if line.startswith("## "):
            inside = line[3:].strip().lower() == "pending decisions"
            continue
        if not re.match(r"^\s*-\s*Q\d+\b", line):
            continue
        m = _QUESTION.match(line)
        state = m.group(2).lower() if m else ""
        ok = inside and m is not None and (state == "open" or re.match(r"answered\b", state))
        if not ok:
            qid = re.match(r"^\s*-\s*(Q\d+)", line).group(1).upper()
            out.append({"id": qid, "open": True, "text": line.strip()[:80], "blocks": [],
                        "malformed": "not under `## Pending decisions`" if not inside
                        else "state is not `(open)` or `(answered <date>)`"})
            continue
        blocks = _inline_field(" — " + m.group(3), "blocks")
        out.append({"id": m.group(1).upper(), "open": state == "open",
                    "text": re.split(r" — [a-z-]+:", m.group(3))[0].strip(),
                    "blocks": _edge_ids(blocks), "malformed": None})
    return out


def schedule(tasks, questions):
    """What may start, what may only finish later, and what the done gate must refuse."""
    tids = {t["id"].upper() for t in tasks if t.get("id")}
    qids = {q["id"] for q in questions}
    done = {t["id"].upper() for t in tasks if t.get("id") and t["checked"]}
    done |= {q["id"] for q in questions if not q["open"]}
    problems, gate = [], []
    startable, waiting_start, waiting_completion = [], {}, {}

    def unmet(ids, who, field):
        bad = []
        for i in ids:
            if i not in tids and i not in qids:
                problems.append(f"{who}: {field} names {i!r}, which is neither a task nor a pending decision")
                bad.append(i)
                if i.startswith("Q"):
                    gate.append(f"{who} depends on {i}, which is not defined under `## Pending decisions` "
                                f"(an undefined decision counts as open)")
            elif i not in done:
                bad.append(i)
        return bad

    for t in tasks:
        tid = (t.get("id") or "").upper()
        if not tid:
            continue
        start = unmet(t.get("deps", []), tid, "deps")
        finish = unmet(t.get("completes_after", []), tid, "completes-after")
        if t["checked"]:
            if finish:
                gate.append(f"{tid} is checked but completes-after {', '.join(finish)} is not done")
            open_q = [i for i in t.get("deps", []) if i in qids and i not in done]
            if open_q:
                gate.append(f"{tid} is checked but depends on open decision {', '.join(open_q)}")
            continue
        if start:
            waiting_start[tid] = start
        else:
            startable.append(tid)
        if finish:
            waiting_completion[tid] = finish
    for q in questions:
        if q.get("malformed"):
            problems.append(f"{q['id']}: {q['malformed']} — read as open")
        edges = {(t.get("id") or "").upper() for t in tasks
                 if q["id"] in t.get("deps", []) or q["id"] in t.get("completes_after", [])}
        for b in q["blocks"]:
            if b not in edges:
                problems.append(f"{q['id']} says it blocks {b}, but {b} has no deps/completes-after edge to it")
        if q["open"]:
            gate.append(f"pending decision {q['id']} is open: {q['text'][:80]}")
    return {"startable": startable, "waiting_start": waiting_start,
            "waiting_completion": waiting_completion,
            "open_questions": [q["id"] for q in questions if q["open"]],
            "problems": problems, "gate": gate}


def _touch_paths(touch):
    """Every path of a `touch:` value: the backticked spans PLUS whatever un-backticked text is left
    (split on commas). Nothing is ignored, so nothing can hide outside the confinement check."""
    if touch is None:
        return []
    ticked = [t.strip() for t in re.findall(r"`([^`]*)`", touch)]
    rest = re.sub(r"`[^`]*`", ",", touch)
    return [p for p in ticked + [t.strip() for t in rest.split(",")] if p]


def _confined(path, spec_dir, root):
    """True when `path` is a relative, `..`-free path inside `spec_dir` (a repo-relative POSIX dir),
    and, with a repo root, no symlink under it leads out of that directory."""
    if "\\" in path or "\x00" in path or path.startswith(("/", "~")) or ".." in path.split("/"):
        return False
    norm = posixpath.normpath(path)
    if not norm.startswith(spec_dir + "/"):
        return False
    if root:
        base = os.path.realpath(os.path.join(root, spec_dir))
        for cand in (glob.glob(os.path.join(root, norm)) or [os.path.join(root, norm)]):
            real = os.path.realpath(cand)
            if real != base and not real.startswith(base + os.sep):
                return False
    return True


_ALL_ACS = re.compile(r"^[\s,;.—-]*all\s+ACs[\s,;.—-]*$", re.I)


def closing_task(tasks, feature_dir_rel, root=None):
    """Identify the canonical closing task. → (closing task | None, status, reason).

    status: "single" (identified, exempt), "none", "duplicate", "malformed". Only "single"
    exempts anything. `root` (the repo root) enables the symlink-escape check."""
    carriers = [t for t in tasks if CLOSING_PHRASE.search(t["title"])]
    if not carriers:
        return None, "none", "no task carries the closing phrase 'all gates green … → done'"
    if len(carriers) > 1:
        return None, "duplicate", f"{len(carriers)} tasks carry the closing phrase; none is exempt"
    t = carriers[0]
    tid = t["id"] or "the closing task"
    fix = (f"canonical closing task: `refs: all ACs`, `touch:` `{feature_dir_rel.rstrip('/')}/*`"
           " (see /wellforge:tasks)")
    if not _ALL_ACS.match(t["refs"]):
        return None, "malformed", (f"{tid}: `refs:` is {t['refs']!r}, not exactly `all ACs`; none is exempt. "
                                   f"Fix to the {fix}")
    paths = _touch_paths(t["touch"])
    spec_dir = feature_dir_rel.rstrip("/")
    if not paths:
        return None, "malformed", (f"{tid}: it has no `touch:` path; none is exempt. Fix to the {fix}")
    bad = [p for p in paths if not _confined(p, spec_dir, root)]
    if bad:
        return None, "malformed", (f"{tid}: `touch:` path {', '.join(repr(p) for p in bad)} is not confined to "
                                   f"{spec_dir}/; none is exempt. Fix to the {fix}")
    return t, "single", None


def official_eval_state(tasks, total, checked, feature_dir_rel, root=None):
    """The official eval's task precondition (eval.md Step 2): every ENGINEERING task checked.

    Adds to the tasks block: `closing`, `closing_status`, `closing_reason`, `engineering_total`,
    `engineering_checked`, `engineering_unchecked`, `official_eval_ready`."""
    closing, status, reason = closing_task(tasks, feature_dir_rel, root)
    ex_total = total - (1 if closing else 0)
    ex_checked = checked - (1 if closing and closing["checked"] else 0)
    return {
        "closing": ({"id": closing["id"], "title": closing["title"], "checked": closing["checked"]}
                    if closing else None),
        "closing_status": status, "closing_reason": reason,
        "engineering_total": ex_total, "engineering_checked": ex_checked,
        "engineering_unchecked": ex_total - ex_checked,
        # at least one engineering task: a list that holds only the closing task has built nothing
        "official_eval_ready": ex_total > 0 and ex_total == ex_checked,
    }


# ── drift ────────────────────────────────────────────────────────────────────────
def _utc(dt):
    """A timezone-aware datetime → `YYYY-MM-DDTHH:MM:SSZ`. One format, one zone.

    Timestamps used to be emitted in whatever zone the machine happened to be in, with no
    marker saying which — so two people comparing the same feature's `last_activity` could
    read times an hour apart and neither could tell. Everything this script prints is UTC
    and says so.
    """
    return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _mtime_utc(path):
    return _utc(datetime.datetime.fromtimestamp(os.path.getmtime(path), datetime.timezone.utc))


_DIRTY_CACHE = {}


def dirty_paths(repo):
    """Repo-relative paths git reports as modified/untracked.

    Cached for the duration of ONE build() — `git status` is called for every path
    comparison otherwise. The cache is cleared at the start of each build rather than
    living for the process, because this module is imported and called repeatedly by the
    test suite and by other tools: a process-lifetime cache answered the second call with
    the first call's working tree, which is exactly the staleness this function exists to
    detect.

    This is the fix for a drift check that could not see the thing most likely to have
    changed: the working tree. `_newer` compared LAST-COMMIT times, so an uncommitted edit
    to spec.md reported no drift (its commit is old), and an uncommitted re-sync of tasks.md
    still reported drift (same reason, other direction). Both wrong, and wrong in the
    direction that says "nothing to do".
    """
    if repo in _DIRTY_CACHE:
        return _DIRTY_CACHE[repo]
    out = set()
    try:
        r = subprocess.run(["git", "-C", repo, "status", "--porcelain", "-z", "--untracked-files=all",
                            # a rename entry carries its source path WITHOUT a status prefix, so
                            # slicing [3:] mangled it; without rename detection every path of a
                            # move is listed as itself (WF-024 design review B6)
                            "--no-renames"],
                           capture_output=True, text=True, timeout=10)
        # Porcelain paths are relative to the REPOSITORY ROOT; every caller asks about a path
        # relative to `repo`, the project. They differ when the project is a subdirectory of
        # its repository (one of several): strip the project's prefix, or nothing is dirty.
        p = subprocess.run(["git", "-C", repo, "rev-parse", "--show-prefix"],
                           capture_output=True, text=True, timeout=10)
        prefix = p.stdout.strip() if p.returncode == 0 else ""
        if r.returncode == 0:
            for entry in r.stdout.split("\0"):
                if len(entry) > 3 and entry[3:].startswith(prefix):
                    out.add(entry[3 + len(prefix):])
    except Exception:  # noqa: BLE001
        pass
    _DIRTY_CACHE[repo] = out
    return out


def _rel(path, repo):
    """Repo-relative, slash-separated, symlink-resolved on BOTH sides.

    `compute_drift` passes a RELATIVE path (`specs/001-x/spec.md`), so `os.path.abspath`
    resolved it against the process cwd — which the OS reports symlink-resolved — while
    `repo` was whatever string the caller passed, unresolved. On macOS `mktemp -d` returns
    `/var/folders/...`, a symlink to `/private/var/folders/...`, so the two never matched,
    `_is_dirty` returned False for every file, and the entire dirty-drift path was dead.
    Its own test suite passed for that reason, which is why the regression below shipped
    and only the first Linux CI run found it.
    """
    try:
        return os.path.relpath(os.path.realpath(path), os.path.realpath(repo)).replace(os.sep, "/")
    except Exception:  # noqa: BLE001
        return None


def _is_dirty(path, repo):
    """Does git consider this path modified or untracked?"""
    rel = _rel(path, repo)
    return bool(rel) and rel in dirty_paths(repo)


# Frontmatter fields that record where a feature IS in its lifecycle, not what it asks for.
# Editing one of these is bookkeeping — /wellforge:done writes `status` + `done`,
# /wellforge:promote writes `rigor` — and bookkeeping is not a requirement change, so it
# must not read as drift. Anything else in the frontmatter (a changed `title`, say) is a
# change to the spec and is treated exactly like a body change.
LIFECYCLE_FIELDS = frozenset({"status", "done", "approved", "superseded_by",
                              "archive_reason", "rigor", "risk", "plugin"})


def _split_frontmatter(text):
    """(frontmatter, body). No frontmatter block → ("", whole text)."""
    if not text.startswith("---"):
        return "", text
    parts = text.split("---", 2)
    return (parts[1], parts[2]) if len(parts) >= 3 else ("", text)


def _fm_fields(fm_text):
    """Top-level `key: value` pairs. Line-based on purpose: this runs without pyyaml (the
    script degrades to a warning when pyyaml is missing) and must not start needing it."""
    out, last = {}, None
    for line in fm_text.splitlines():
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*):(.*)$", line)
        if m:
            last = m.group(1)
            out[last] = m.group(2).strip()
        elif last and line[:1] in (" ", "\t", "-") and line.strip():
            # a nested block (`envelope:` → preauthorized/budgets) belongs to its key; without
            # this a change inside it compared equal and read as no change at all (WF-024)
            out[last] += "\n" + line.rstrip()
    return out


def _head_text(path, repo):
    """The committed version of a path, or None when there is no HEAD version."""
    rel = _rel(path, repo)
    if not rel:
        return None
    try:
        # `./`: the path is relative to the project, which may be a subdirectory of the
        # repository; a bare `HEAD:<path>` is read from the repository root.
        out = subprocess.run(["git", "-C", repo, "show", f"HEAD:./{rel}"],
                             capture_output=True, text=True, timeout=10)
    except Exception:  # noqa: BLE001
        return None
    return out.stdout if out.returncode == 0 else None


_CLASS_CACHE = {}


def change_class(path, repo):
    """How has this file changed against HEAD? One of:

      clean       — git sees no change (or only changes that mean nothing here)
      lifecycle   — body identical, and ONLY lifecycle frontmatter fields differ
      content     — the body differs, or a non-lifecycle frontmatter field differs
      untracked   — dirty with no HEAD version to compare against

    Only `content` and `untracked` are drift. `lifecycle` is the fix for the regression
    this function exists for: writing `status: done` into spec.md is the LAST thing
    /wellforge:done does, so under a plain mtime rule spec.md was always newer than
    tasks.md and every close reported drift — the done gate refused the transition it had
    just performed, and post-spec-guard.sh blocked it.
    """
    key = (os.path.realpath(path) if os.path.exists(path) else path, repo)
    if key in _CLASS_CACHE:
        return _CLASS_CACHE[key]
    res = _change_class(path, repo)
    _CLASS_CACHE[key] = res
    return res


def _change_class(path, repo):
    if not _is_dirty(path, repo):
        return "clean"
    head = _head_text(path, repo)
    if head is None:
        # No baseline exists, so "newer than tasks.md" is the only honest answer.
        return "untracked"
    try:
        now = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return "content"
    return _classify(head, now)


def _classify(old, new):
    """clean | lifecycle | content, for two versions of the same artifact."""
    fm_old, body_old = _split_frontmatter(old)
    fm_new, body_new = _split_frontmatter(new)
    if body_old != body_new:
        return "content"
    a, b = _fm_fields(fm_old), _fm_fields(fm_new)
    changed = {k for k in set(a) | set(b) if a.get(k) != b.get(k)}
    if not changed:
        return "clean"
    return "lifecycle" if changed <= LIFECYCLE_FIELDS else "content"


def _show(repo, rev, rel):
    """A path's text at a revision, or None when it does not exist there."""
    try:
        out = subprocess.run(["git", "-C", repo, "show", f"{rev}:./{rel}"],   # see _head_text
                             capture_output=True, text=True, timeout=10)
    except Exception:  # noqa: BLE001
        return None
    return out.stdout if out.returncode == 0 else None


_CONTENT_COMMIT_CACHE = {}
# How far back to look for a commit that changed more than lifecycle fields. A spec with
# more consecutive bookkeeping-only commits than this is treated as changed at the oldest
# one examined — the conservative answer (it can report drift, never hide it).
_CONTENT_COMMIT_DEPTH = 50


def _last_content_commit(path, repo):
    """The newest commit that changed what this artifact ASKS FOR, skipping commits that
    only touched lifecycle frontmatter.

    The committed half of change_class. `/wellforge:done` writes `status: done` into
    spec.md and the user commits it: from then on `git log -1 -- spec.md` is the closing
    commit, newer than tasks.md, and every closed feature read as drifted — in /status,
    /triage and the done gate — although the exemption held while the edit was uncommitted.
    A commit that adds or deletes the file, or has no parent, always counts as content.
    """
    key = (path, repo)
    if key in _CONTENT_COMMIT_CACHE:
        return _CONTENT_COMMIT_CACHE[key]
    rel = _rel(path, repo)
    res = None
    if rel:
        try:
            out = subprocess.run(["git", "-C", repo, "log", f"-{_CONTENT_COMMIT_DEPTH}",
                                  "--format=%H", "--", rel],
                                 capture_output=True, text=True, timeout=10)
            shas = out.stdout.split()
        except Exception:  # noqa: BLE001
            shas = []
        for sha in shas:
            res = sha
            new, old = _show(repo, sha, rel), _show(repo, f"{sha}^", rel)
            if new is None or old is None or _classify(old, new) == "content":
                break
    _CONTENT_COMMIT_CACHE[key] = res
    return res


def last_change(path, repo):
    """(UTC timestamp, clock) for the last change to a path. git first, mtime as fallback.

    git is the honest clock for COMMITTED files: a fresh checkout gives every file the same
    mtime, so mtime alone reports either everything drifted or nothing. A file with
    uncommitted CONTENT changes is younger than its last commit, and for that one mtime is
    the only clock that knows.

    A `lifecycle` change deliberately reads from git, not mtime: the committed change time
    is still the last time the spec's requirements moved, which is the question drift asks.
    The clock says which rule answered — `mtime-dirty`, `mtime-untracked` or `git`.
    """
    cls = change_class(path, repo)
    if cls in ("content", "untracked") and os.path.exists(path):
        return _mtime_utc(path), ("mtime-untracked" if cls == "untracked" else "mtime-dirty")
    # The committed clock reads the last CONTENT commit — the same rule _newer applies — so
    # the date reported beside a drift verdict is the date the requirements moved.
    sha = _last_content_commit(path, repo)
    try:
        out = subprocess.run(["git", "-C", repo, "log", "-1", "--format=%cI",
                              *([sha] if sha else []), "--", path],
                             capture_output=True, text=True, timeout=10)
        stamp = out.stdout.strip()
        if stamp:
            try:
                return _utc(datetime.datetime.fromisoformat(stamp)), "git"
            except ValueError:
                return stamp[:19] + "Z", "git"
    except Exception:  # noqa: BLE001
        pass
    if os.path.exists(path):
        return _mtime_utc(path), "mtime"
    return None, None


# Directories never worth walking for a "last change" answer.
_SKIP_DIRS = {".git", "node_modules", "target", "dist", "build", ".venv", "venv",
              "__pycache__", ".mypy_cache", ".pytest_cache", ".gradle", ".idea", "coverage"}


def _max_mtime(root, skip_rel=()):  # noqa: C901
    """Newest mtime under `root`, skipping build output and the given relative subtrees.

    A DIRECTORY's mtime only moves when an entry is added or removed, so `getmtime(dir)`
    answers "when was a file last created here", not "when was this feature last touched" —
    editing spec.md in place left last_activity frozen at the day the directory was made.
    """
    newest = None
    skip_abs = {os.path.abspath(os.path.join(root, p)) for p in skip_rel}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in _SKIP_DIRS
                       and os.path.abspath(os.path.join(dirpath, d)) not in skip_abs]
        for fn in filenames:
            try:
                m = os.path.getmtime(os.path.join(dirpath, fn))
            except OSError:
                continue
            if newest is None or m > newest:
                newest = m
    return newest


def last_activity(path, repo):
    """When was this feature last touched? Falls back to the newest FILE mtime, not the
    directory's own — see _max_mtime."""
    when, clock = last_change(path, repo)
    # In a git repo an uncommitted edit inside the directory is not visible from the
    # directory's own log, so take the newer of (directory log, newest dirty file inside).
    newest_dirty = None
    for rel in dirty_paths(repo):
        ap = os.path.abspath(os.path.join(repo, rel))
        if ap.startswith(os.path.abspath(path) + os.sep) and os.path.exists(ap):
            m = os.path.getmtime(ap)
            newest_dirty = m if newest_dirty is None or m > newest_dirty else newest_dirty
    if newest_dirty is not None:
        cand = _utc(datetime.datetime.fromtimestamp(newest_dirty, datetime.timezone.utc))
        if when is None or cand > when:
            return cand, "mtime-dirty"
    if when is not None:
        return when, clock
    m = _max_mtime(path)
    if m is not None:
        return _utc(datetime.datetime.fromtimestamp(m, datetime.timezone.utc)), "mtime"
    return None, None


def last_code_change(repo, specs_dir):
    """(UTC timestamp, clock) of the newest change to CODE — everything outside specs/ and
    .forge/. This is what makes an eval verdict stale: the report judged a tree that has
    since moved on.

    Nothing computed this before, although /wellforge:done listed "eval not stale" as a
    condition — so the condition was documentation only, and an eval-report.md from before
    a rewrite still counted as a PASS.
    """
    rel_specs = os.path.basename(specs_dir.rstrip("/")) or "specs"
    # Dirty files win: an uncommitted code change is the newest thing there is.
    newest_dirty = None
    for rel in dirty_paths(repo):
        top = rel.split("/", 1)[0]
        if top in (rel_specs, ".forge") or top in _SKIP_DIRS:
            continue
        ap = os.path.join(repo, rel)
        if os.path.exists(ap):
            m = os.path.getmtime(ap)
            newest_dirty = m if newest_dirty is None or m > newest_dirty else newest_dirty
    if newest_dirty is not None:
        return _utc(datetime.datetime.fromtimestamp(newest_dirty, datetime.timezone.utc)), "mtime-dirty"
    try:
        out = subprocess.run(
            ["git", "-C", repo, "log", "-1", "--format=%cI", "--",
             ".", f":(exclude){rel_specs}", ":(exclude).forge"],
            capture_output=True, text=True, timeout=10)
        stamp = out.stdout.strip()
        if stamp:
            try:
                return _utc(datetime.datetime.fromisoformat(stamp)), "git"
            except ValueError:
                return stamp[:19] + "Z", "git"
    except Exception:  # noqa: BLE001
        pass
    m = _max_mtime(repo, skip_rel=(rel_specs, ".forge"))
    if m is not None:
        return _utc(datetime.datetime.fromtimestamp(m, datetime.timezone.utc)), "mtime"
    return None, None


def _commit_order(repo):
    """{commit sha: index}, 0 = newest. Commit ORDER, not commit date, decides recency.

    Dates are second-granular, so two commits made in the same second tie — and a tie reads
    as "not drifted", which is the wrong way to be wrong. Order is exact and is what the
    history actually means. Same-commit changes still tie, correctly: amending a spec and
    re-syncing its tasks together is not drift.
    """
    try:
        out = subprocess.run(["git", "-C", repo, "rev-list", "HEAD"],
                             capture_output=True, text=True, timeout=10)
        return {sha: i for i, sha in enumerate(out.stdout.split())}
    except Exception:  # noqa: BLE001
        return {}


def _last_commit(path, repo):
    try:
        out = subprocess.run(["git", "-C", repo, "log", "-1", "--format=%H", "--", path],
                             capture_output=True, text=True, timeout=10)
        return out.stdout.strip() or None
    except Exception:  # noqa: BLE001
        return None


def _newer(a_path, b_path, repo, order):
    """Is a_path's last change strictly newer than b_path's? None when undecidable.

    If EITHER file has uncommitted changes, commit order cannot answer the question — the
    dirty file's real age is its mtime and its commit is stale — so both sides fall back to
    mtime. Without this, an uncommitted spec edit reported no drift and an uncommitted
    tasks re-sync still reported drift.
    """
    # Only a REAL change (new content, or a file with no committed baseline) makes mtime
    # the better clock. A lifecycle-only edit leaves commit order in charge, which is what
    # keeps closing a feature from counting as drift against its own task list.
    a_dirty = change_class(a_path, repo) in ("content", "untracked")
    b_dirty = change_class(b_path, repo) in ("content", "untracked")
    if a_dirty or b_dirty:
        # a_path (spec/plan) has no uncommitted REQUIREMENTS change: its last one is
        # committed, and b_path (tasks.md) changed after it — it is uncommitted. Not newer.
        # Comparing mtimes here was wrong: /wellforge:done ticks the closing task, then
        # writes `status: done`, so the spec's mtime is seconds later and the close read as
        # drift (B-01 pilot). A lifecycle-only edit must not move the spec's clock.
        if not a_dirty:
            return False
        if os.path.exists(a_path) and os.path.exists(b_path):
            return os.path.getmtime(a_path) > os.path.getmtime(b_path)
        return None
    # a_path is spec.md / plan.md: its last commit that changed REQUIREMENTS, so a committed
    # close (`status: done`) is not drift either. b_path is tasks.md, whose every commit counts.
    a, b = _last_content_commit(a_path, repo), _last_commit(b_path, repo)
    if a and b and a in order and b in order:
        if a == b:
            return False                      # same commit → changed together, not drift
        return order[a] < order[b]            # smaller index = newer
    # Uncommitted or non-git: fall back to mtime, which is all there is.
    if os.path.exists(a_path) and os.path.exists(b_path):
        return os.path.getmtime(a_path) > os.path.getmtime(b_path)
    return None


def compute_drift(d, repo):
    """spec.md or plan.md newer than tasks.md → the task list no longer reflects the spec."""
    tasks = os.path.join(d, "tasks.md")
    if not os.path.exists(tasks):
        return {"drifted": False, "reason": None, "sources": []}
    t_when, t_src = last_change(tasks, repo)
    order = _commit_order(repo)
    sources = []
    for name in ("spec.md", "plan.md"):
        p = os.path.join(d, name)
        if not os.path.exists(p):
            continue
        if _newer(p, tasks, repo, order):
            w, src = last_change(p, repo)
            sources.append({"artifact": name, "changed": w, "clock": src})
    return {
        "drifted": bool(sources),
        "reason": ("newer than tasks.md: " + ", ".join(s["artifact"] for s in sources)) if sources else None,
        "tasks_synced": t_when, "clock": t_src, "sources": sources,
    }


# ── verdicts ─────────────────────────────────────────────────────────────────────
# The only two values a verdict may hold. The comparison in done_gate is `!= "PASS"`, so
# ANY other string fails the gate — including `"pass"` and the owasp-reviewer's own
# `"PASS WITH NOTES"`, which is a pass in the agent's vocabulary and a blocked close here.
# The mapping belongs to the producer (agents/owasp-reviewer.md); this script's job is to
# make a violation legible instead of letting it surface as an unexplained refusal.
VERDICT_VALUES = ("PASS", "FAIL")


def verdict_problems(verdicts):
    """Verdict values that are neither PASS, FAIL, nor absent."""
    out = []
    for name, v in verdicts.items():
        got = v.get("verdict")
        if got is None or got in VERDICT_VALUES:
            continue
        out.append(f"verdicts.{name} is {got!r} in run {v.get('run_id')} — the trace field "
                   f"holds {' or '.join(VERDICT_VALUES)} (case-sensitive) and anything else "
                   f"fails the gate. See agents/owasp-reviewer.md for the mapping.")
    return out


def latest_verdicts(runs, rr):
    """Newest QE and eval verdict for a feature, from its run traces.

    `null` and an absent key are treated identically on purpose: `implement.md` used to
    prescribe `null` for "not dispatched" while the observability skill prescribed absence,
    and this falsy test is why nobody noticed for so long. Absence is now the documented
    rule; this keeps reading old traces that wrote `null`.
    """
    out = {"qe": {"verdict": None, "at": None, "run_id": None},
           "security": {"verdict": None, "at": None, "run_id": None},
           "eval": {"verdict": None, "at": None, "run_id": None, "score": None}}
    history = []
    for r in sorted(runs, key=_run_order):
        v = r.get("verdicts") or {}
        ev = r.get("evidence") if isinstance(r.get("evidence"), dict) else {}
        when = r.get("finished") or r.get("started")
        for kind in ("qe", "security"):
            if v.get(kind):
                out[kind] = {"verdict": v[kind], "at": when, "run_id": r.get("run_id"),
                             "started": r.get("started"),
                             "evidence": ev.get(kind) if isinstance(ev.get(kind), dict) else None}
        if v.get("eval"):
            # the LAST evaluator entry's score: a run that re-evaluated after a FAIL carries
            # both, and the first one is the superseded score (PERF-11)
            scores = [a.get("score") for a in r.get("agents", []) or [] if isinstance(a, dict)
                      and a.get("score") is not None]
            entry = {"verdict": v["eval"], "at": when, "run_id": r.get("run_id"),
                     "score": scores[-1] if scores else None,
                     "revision": (ev.get("eval") if isinstance(ev.get("eval"), dict) else {}).get("revision")}
            history.append(entry)
            out["eval"] = dict(entry)
    out["eval"]["history"] = history
    return out


# ── revision-bound verification evidence (WF-024 P2) ─────────────────────────────
# Evidence (a QE, security or eval verdict) records the revision it judged, its environment
# id and the policy version. It still applies at HEAD only if every path changed since that
# revision is a declared non-input of its kind (config/evidence-policy.yml). Unmatched paths
# are inputs; anything undecidable is stale. With `enabled: false` the gate keeps the legacy
# rule and reports this one as a shadow.
_PLUGIN_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
EVIDENCE_KINDS = ("qe", "security", "eval")


def evidence_policy():
    try:
        import yaml
        pol = yaml.safe_load(open(os.path.join(_PLUGIN_DIR, "config", "evidence-policy.yml"))) or {}
    except Exception:  # noqa: BLE001
        return None
    return pol if pol.get("version") else None


def _glob_re(pattern):
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out += "(?:.*/)?"; i += 3
        elif pattern.startswith("**", i):
            out += ".*"; i += 2
        elif pattern[i] == "*":
            out += "[^/]*"; i += 1
        elif pattern[i] == "?":
            out += "[^/]"; i += 1
        else:
            out += re.escape(pattern[i]); i += 1
    return re.compile(out + r"\Z")


def plugin_version():
    try:
        return json.load(open(os.path.join(_PLUGIN_DIR, ".claude-plugin", "plugin.json"))).get("version")
    except Exception:  # noqa: BLE001
        return None


def rubric_version(root):
    """The rubric the evaluator resolves (agents/evaluator.md order): project gates/, then CI's
    .wellforge-gates/ checkout, then the plugin's bundled copy."""
    for p in (os.path.join(root, "gates", "configs", "eval-rubric.yml"),
              os.path.join(root, ".wellforge-gates", "gates", "configs", "eval-rubric.yml"),
              os.path.join(_PLUGIN_DIR, "config", "eval-rubric.yml")):
        if os.path.exists(p):
            m = re.search(r"^version:\s*['\"]?([^'\"\s#]+)", open(p, encoding="utf-8").read(), re.M)
            return m.group(1) if m else None
    return None


def current_environment(kind, root):
    """The environment id a NEW record of this kind would carry; None when not computable."""
    pv = plugin_version()
    if not pv:
        return None
    if kind == "eval":
        rv = rubric_version(root)
        return f"{pv}/{rv}" if rv else None
    return pv


def _git(root, *args):
    try:
        r = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, timeout=20)
    except Exception:  # noqa: BLE001
        return None
    return r.stdout if r.returncode == 0 else None


HISTORY_ACTION = ("the native gate judges the whole ancestry of the revision (the spec's first commit, the work "
                  "between it and base, and secret-scan runs over every commit): use a checkout with complete "
                  "history, e.g. `git fetch --unshallow` in the repository it came from (a CI checkout needs "
                  "fetch-depth: 0)")


def history_gap(root, rev="HEAD"):
    """None when the ancestry of `rev` is complete in the repository at `root`; else why it is not.

    Truncated history is never judged as if it were complete: in a shallow clone the boundary commit
    has no parents, so `git log --diff-filter=A` dates a file to the boundary and `git show` lists
    the whole tree as added by it, and a secret scan sees only the commits that are there. The
    history is incomplete when a shallow boundary is reachable from `rev`, when an object of its
    ancestry is missing, or when the repository is a partial clone (objects fetched on demand). A
    root that is not a git work tree is not judged here (no base resolves there either)."""
    if _git(root, "rev-parse", "--is-inside-work-tree") is None:
        return None
    promisors = (_git(root, "config", "--get-regexp", r"^remote\..*\.promisor$") or "").splitlines()
    promisor = bool((_git(root, "config", "--get", "extensions.partialclone") or "").strip()) or any(
        ln.rsplit(" ", 1)[-1].strip().lower() in ("true", "yes", "on", "1") for ln in promisors)
    pack_dir = (_git(root, "rev-parse", "--path-format=absolute", "--git-path", "objects/pack") or "").strip()
    if promisor or (pack_dir and os.path.isdir(pack_dir) and any(n.endswith(".promisor") for n in os.listdir(pack_dir))):
        return f"the repository is a partial clone: objects of its history may be missing — {HISTORY_ACTION}"
    commits = _git(root, "rev-list", rev, "--")
    if commits is None:
        return f"git cannot walk the ancestry of {rev} (missing objects) — {HISTORY_ACTION}"
    if (_git(root, "rev-parse", "--is-shallow-repository") or "").strip() == "true":
        shallow_file = (_git(root, "rev-parse", "--path-format=absolute", "--git-path", "shallow") or "").strip()
        try:
            with open(shallow_file) as f:
                bounds = {ln.strip() for ln in f if ln.strip()}
        except OSError:
            return f"the repository is shallow and its boundary cannot be read — {HISTORY_ACTION}"
        cut = bounds.intersection(commits.split())
        if cut:
            return (f"the history of {rev} is truncated (shallow clone, {len(cut)} boundary commit(s) "
                    f"in its ancestry) — {HISTORY_ACTION}")
    return None


def _changed_since(root, rev, at=None):
    """Every path changed since `rev` (committed or not), relative to the PROJECT root; a path
    outside the project (subdirectory projects) keeps a `../` prefix so it matches no class.
    `at` replays a historical commit instead of HEAD + working tree (the T5 replay).
    None when git cannot answer."""
    top = (_git(root, "rev-parse", "--show-toplevel") or "").strip()
    committed = _git(top or root, "diff", "-z", "--no-renames", "--name-only", rev, at or "HEAD", "--")
    status = "" if at else _git(top or root, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all")
    if not top or committed is None or status is None:
        return None
    paths = {p for p in committed.split("\0") if p}
    for entry in status.split("\0"):
        if len(entry) > 3:
            paths.add(entry[3:])
    prefix = os.path.relpath(os.path.realpath(root), os.path.realpath(top))
    prefix = "" if prefix == "." else prefix.rstrip("/") + "/"
    return sorted((p[len(prefix):] if p.startswith(prefix) else "../" + p) for p in paths if p)


_BOOKKEEPING_FIELDS = LIFECYCLE_FIELDS | {"synced"}


def _bookkeeping_only(old, new):
    """True when two versions of a spec-dir artifact differ only in lifecycle frontmatter or in
    task checkboxes (ticking T10 after the eval must not stale the eval, design review B1)."""
    if old is None or new is None:
        return False
    fo, bo = _split_frontmatter(old)
    fn, bn = _split_frontmatter(new)
    tick = re.compile(r"^(\s*-\s*\[)[xX ](\])", re.M)
    if tick.sub(r"\1 \2", bo) != tick.sub(r"\1 \2", bn):
        return False
    a, b = _fm_fields(fo), _fm_fields(fn)
    return {k for k in set(a) | set(b) if a.get(k) != b.get(k)} <= _BOOKKEEPING_FIELDS


def classify_path(path, feature_rel, pol):
    """The policy class of a project-relative path, or None (= an input to every kind)."""
    own = feature_rel.rstrip("/") + "/"
    for name, spec in (pol.get("classes") or {}).items():
        for pat in spec.get("paths") or []:
            pat = pat.replace("{feature}", feature_rel.rstrip("/"))
            if _glob_re(pat).match(path):
                if name == "other-specs" and path.startswith(own):
                    continue                       # the feature's own directory is never "other"
                return name
    return None


def evidence_applies(kind, rec, feature_rel, root, pol=None, at=None):
    """{applies, reason, changed_inputs}. Conservative: any doubt is `applies: False`.
    `at`: judge against a historical commit instead of HEAD + working tree (replay only)."""
    pol = pol if pol is not None else evidence_policy()
    def no(reason, changed=()):
        return {"applies": False, "reason": reason, "changed_inputs": list(changed)[:20]}
    if not pol:
        return no("evidence-policy.yml unreadable")
    if not rec or not rec.get("revision"):
        return no("no revision recorded")
    if not isinstance(rec["revision"], str) or not re.fullmatch(r"[0-9a-f]{7,64}", rec["revision"]):
        return no("revision is not a quoted hex sha (an unquoted YAML sha can load as a number)")
    rev = rec["revision"]
    if _git(root, "cat-file", "-e", rev + "^{commit}") is None:
        return no(f"revision {rev[:12]} does not resolve")
    if rec.get("policy") != pol.get("version"):
        return no(f"policy {rec.get('policy')!r} is not the current {pol.get('version')!r}")
    env_now = current_environment(kind, root)
    if not rec.get("environment") or rec.get("environment") == "unknown" or env_now is None:
        return no("environment unknown or not computable")
    if str(rec["environment"]) != env_now:
        return no(f"environment changed: {rec['environment']} → {env_now}")
    changed = _changed_since(root, rev, at)
    if changed is None:
        return no("git could not list the changes since the revision")
    not_inputs = ((pol.get("kinds") or {}).get(kind) or {}).get("not_inputs") or {}
    own = feature_rel.rstrip("/") + "/"
    inputs = []
    for p in changed:
        cls = classify_path(p, feature_rel, pol)
        if cls in not_inputs:
            continue
        if p.startswith(own):
            ap = os.path.join(root, p)
            if at:
                now = _show(root, at, p)
            else:
                now = open(ap, encoding="utf-8", errors="replace").read() if os.path.exists(ap) else None
            if _bookkeeping_only(_show(root, rev, p), now):
                continue
        inputs.append(p)
    if inputs:
        return no(f"{len(inputs)} input path(s) changed since {rev[:12]}", inputs)
    return {"applies": True, "reason": f"no input changed since {rev[:12]}", "changed_inputs": []}


def _is_ancestor(root, a, b):
    try:
        r = subprocess.run(["git", "-C", root, "merge-base", "--is-ancestor", a, b],
                           capture_output=True, timeout=10)
        return r.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def evidence_state(feature_rel, root, verdicts, eval_fm, eval_changed_at, pol):
    """The WF-024 evidence checks for one feature → {enabled, policy, failing[], shadow{}}.

    `failing` is enforced only when the policy is enabled; `shadow` always carries what the
    new rule would decide, so the migration can be compared against the legacy gate first."""
    enabled = bool(pol and pol.get("enabled"))
    since = str((pol or {}).get("enabled_since") or "")
    failing, shadow = [], {}
    for kind in ("qe", "security"):
        v = verdicts.get(kind) or {}
        if not v.get("verdict"):
            continue
        rec = v.get("evidence")
        if rec:
            scope = rec.get("scope")
            if scope is None and not (since and (v.get("started") or "") < since):
                # R-B2: a missing scope counts as full only in a trace started before enabled_since
                failing.append(f"{kind} verdict (run {v.get('run_id')}) records no scope; a missing scope "
                               f"counts as full only for runs started before {since or 'the policy'}")
            elif (scope or "full") != "full":
                failing.append(f"{kind} verdict (run {v.get('run_id')}) is targeted, not a full run")
            ea = evidence_applies(kind, rec, feature_rel, root, pol)
            shadow[kind] = ea
            if not ea["applies"]:
                failing.append(f"{kind} evidence no longer applies: {ea['reason']}"
                               + (f" ({', '.join(ea['changed_inputs'][:5])})" if ea["changed_inputs"] else ""))
        else:
            shadow[kind] = {"applies": None, "reason": "no evidence record (legacy trace)"}
            if since and (v.get("started") or "") >= since:
                failing.append(f"{kind} verdict (run {v.get('run_id')}) has no evidence record, required "
                               f"for runs since {since} — treat it as targeted")
    if eval_fm and eval_fm.get("revision"):
        rec = {"revision": eval_fm.get("revision"), "environment": eval_fm.get("environment"),
               "policy": eval_fm.get("policy")}
        ea = evidence_applies("eval", rec, feature_rel, root, pol)
        shadow["eval"] = ea
    else:
        shadow["eval"] = {"applies": None, "reason": "eval-report.md has no revision (legacy rule applies)"}
    # A newer trace eval FAIL is never hidden behind an older report PASS (always enforced).
    newest_fail = next((h for h in reversed(verdicts.get("eval", {}).get("history", []))
                        if h.get("verdict") == "FAIL"), None)
    trace_fail = None
    if newest_fail and eval_fm and eval_fm.get("verdict") == "PASS":
        rep_rev, fail_rev = eval_fm.get("revision"), newest_fail.get("revision")
        if rep_rev and fail_rev:
            if rep_rev == fail_rev or not _is_ancestor(root, fail_rev, rep_rev):
                trace_fail = newest_fail
        elif not eval_changed_at or (newest_fail.get("at") or "") > eval_changed_at:
            trace_fail = newest_fail
    if trace_fail:
        failing.append(f"a newer eval FAIL (run {trace_fail.get('run_id')}) is not superseded by "
                       f"eval-report.md's PASS — re-run /wellforge:eval")
    return {"enabled": enabled, "policy": (pol or {}).get("version"), "failing": failing,
            "trace_fail": bool(trace_fail), "shadow": shadow}


# ── change risk (WF-024) ─────────────────────────────────────────────────────────
RISK_RANK = {"low": 1, "standard": 2, "critical": 3}


def _risk_policy(root):
    here = os.path.dirname(os.path.abspath(__file__))
    pol = {"version": None, "security_triggers": True, "critical_paths": [],
           "standard_surface_rules": [], "critical_content": []}
    try:
        import yaml
        base = yaml.safe_load(open(os.path.join(here, "..", "config", "risk-policy.yml"))) or {}
        pol.update({k: base.get(k, pol[k]) for k in pol})
        extra = os.path.join(root, ".forge", "risk-policy.yml")
        if os.path.exists(extra):
            proj = yaml.safe_load(open(extra)) or {}
            # a project may only ADD critical entries; a standard surface cannot be added there
            for key in ("critical_paths", "critical_content"):
                pol[key] = list(pol[key] or []) + list(proj.get(key) or [])
        for rx in pol["critical_content"] or []:
            re.compile(rx, re.I)
    except Exception:  # noqa: BLE001
        pol["version"] = None
    return pol


def _security_triggers():
    here = os.path.dirname(os.path.abspath(__file__))
    try:
        sp = importlib.util.spec_from_file_location("wf_security_triggers", os.path.join(here, "security-triggers.py"))
        mod = importlib.util.module_from_spec(sp)
        sp.loader.exec_module(mod)
        return mod
    except Exception:  # noqa: BLE001
        return None


def compute_risk(fm, tasks, root):
    """{declared, derived, effective, assessed, reasons, policy}. Effective = the higher of the
    two; an incomplete assessment floors it at standard; nothing here can lower a declaration."""
    declared = (fm or {}).get("risk") or "standard"
    if declared not in RISK_RANK:
        declared = "critical"                      # an unknown value never relaxes anything
    pol = _risk_policy(root)
    st = _security_triggers() if pol.get("security_triggers") else None
    cfg = st.load_config() if st else None
    reasons, assessed, critical, surface = [], pol["version"] is not None, False, False
    if pol["version"] is None:
        reasons.append("risk-policy.yml unreadable — assessment incomplete")
    if pol.get("security_triggers") and cfg is None:
        assessed = False
        reasons.append("security-triggers.yml unreadable — assessment incomplete")
    if not tasks:
        assessed = False
        reasons.append("no tasks — footprint unknown")
    for t in tasks:
        tid = t.get("id") or "?"
        paths = _touch_paths(t.get("touch"))
        if not paths or any(p.strip().lower().startswith("unknown") for p in paths):
            assessed = False
            reasons.append(f"{tid}: touch: missing, empty or unknown — assessment incomplete")
            continue
        for p in paths:
            cands = [p] + (st.expand_touch(p, root) if st else [])
            for c in cands:
                level, why = classify_path_risk(c, pol, cfg, st)
                if level == "critical":
                    critical = True
                    reasons.append(f"{tid}: {why}")
                    break
                if level == "surface":
                    surface = True
                    reasons.append(f"{tid}: {why}")
            else:
                continue
            break
    derived = "critical" if critical else ("low" if assessed and not surface else "standard")
    effective = max(declared, derived, key=RISK_RANK.get)
    return {"declared": declared, "declared_from": "frontmatter" if (fm or {}).get("risk") else "default",
            "derived": derived, "effective": effective, "assessed": assessed, "security_surface": surface,
            "reasons": reasons[:12], "policy": pol["version"]}


def classify_path_risk(path, pol, cfg, st):
    """(level, reason) of one path under the risk policy: critical | surface | none.
    Critical wins: a critical path, or any security trigger that is not a standard surface."""
    if st is None:
        return "critical", f"{path}: security-triggers.py unavailable — treated as critical"
    crit = st.match_all(path, {"patterns": list(pol.get("critical_paths") or [])})
    if crit:
        return "critical", f"{path} matches critical path {crit[0]['rule']}"
    hits = st.match_all(path, cfg) if cfg else []
    surface = set(pol.get("standard_surface_rules") or [])
    hard = [h for h in hits if h["rule"] not in surface]
    if hard:
        return "critical", f"{path} matches security trigger {hard[0]['rule']}"
    if hits:
        return "surface", f"{path} matches {hits[0]['rule']} (HTTP surface: standard, security obligations)"
    return "none", ""


# ── the native profile (WF-024 US-6) ─────────────────────────────────────────────
# Profile: how the work is performed — a third axis beside rigor and risk. Native = the coding
# agent works on its own between PREPARE and a deterministic VERIFY. Everything below is
# computed from the repository at HEAD: a recorded outcome is never trusted, only recomputed.
NATIVE = "native"
_AC_LINE = re.compile(r"^\s*[-*]\s*\**(AC-[A-Za-z0-9.\-]+)\**\s*[:.]", re.M)
AUTH_FIELDS = ("profile", "base", "footprint", "envelope", "risk", "rigor")


def catalogue_profiles():
    try:
        cat = json.load(open(os.path.join(_PLUGIN_DIR, "config", "workflows", "catalogue.json")))
        return cat.get("profiles") or {"default": "full"}
    except Exception:  # noqa: BLE001
        return {"default": "full"}


def resolve_profile(fm, root):
    """Precedence: the feature's `profile:` > .forge/manifest.json `profile` > the catalogue default."""
    if fm and fm.get("profile"):
        return fm["profile"], "frontmatter"
    for name in ("manifest.json", "adoption.json"):
        p = os.path.join(root, ".forge", name)
        if os.path.exists(p):
            try:
                v = json.load(open(p)).get("profile")
                if v:
                    return v, f".forge/{name}"
            except Exception:  # noqa: BLE001
                pass
    return catalogue_profiles().get("default", "full"), "default"


def native_obligations(tier, root):
    """{check: mode} from the native workflow definition of `tier` (config/workflows/native/,
    validated against the full profile by workflow.py and kept in sync by workflow-sync.py), plus
    the repository's own explicit requirements (a CI that calls the mutation gate makes mutation
    mandatory). None when the definition cannot be read: no definition, no reduced verification."""
    path = os.path.join(_PLUGIN_DIR, "config", "workflows", NATIVE, f"{tier}.json")
    try:
        raw = open(path, "rb").read()
        definition = json.loads(raw)
        checks = {c["id"] for c in json.load(open(os.path.join(_PLUGIN_DIR, "config", "workflows",
                                                                "catalogue.json")))["checks"]}
        modes = {c: m for c, m in (definition.get("policy") or {}).items() if c in checks}
    except Exception:  # noqa: BLE001
        return None
    if definition.get("profile") != NATIVE or not modes:
        return None
    repo_required = []
    for wf in glob.glob(os.path.join(root, ".github", "workflows", "*.y*ml")):
        try:
            if "quality-mutation.yml" in open(wf, encoding="utf-8", errors="replace").read():
                repo_required.append("mutation")
                break
        except OSError:
            continue
    # project policy: an explicit, committed requirement binds like CI does, and can only ADD checks
    policy_error = None
    pp = os.path.join(root, ".forge", "verification-policy.yml")
    if os.path.exists(pp):
        try:
            import yaml
            req = (yaml.safe_load(open(pp)) or {}).get("required") or []
            unknown = [c for c in req if c not in checks]
            if not isinstance(req, list) or unknown:
                raise ValueError(f"unknown check id(s): {', '.join(map(str, unknown))}")
            repo_required += [c for c in req if c not in repo_required]
        except Exception as e:  # noqa: BLE001
            policy_error = f".forge/verification-policy.yml unreadable or invalid ({e})"
    for cid in repo_required:
        modes[cid] = "blocking"
    return {"modes": modes, "mandatory": sorted(c for c, m in modes.items() if m == "blocking"),
            "repo_required": repo_required, "policy_error": policy_error, "definition": os.path.relpath(path, _PLUGIN_DIR),
            "definition_sha256": hashlib.sha256(raw).hexdigest()}


def acceptance_criteria(spec_path):
    try:
        body = open(spec_path, encoding="utf-8").read()
    except OSError:
        return []
    _fm, rest = _split_frontmatter(body) if body.startswith("---") else ("", body)
    return list(dict.fromkeys(_AC_LINE.findall(rest)))


def _footprint(fm):
    fp = (fm or {}).get("footprint")
    if isinstance(fp, str):
        fp = [fp]
    if not isinstance(fp, list):
        return None
    return [str(x).strip() for x in fp if str(x).strip()]


def _in_footprint(path, footprint):
    return any(_glob_re(g.rstrip("/") + ("/**" if g.endswith("/") else "")).match(path) for g in footprint)


def _bookkeeping_path(path, feature_rel):
    own = feature_rel.rstrip("/") + "/"
    if path.startswith(own):
        return "/" not in path[len(own):] and path.endswith(".md")   # the feature's own artefacts
    return path.startswith(".forge/runs/")


def _hunk_lines(out):
    """Added and removed lines of a unified diff, read only inside hunks: a changed line that
    itself starts with `++` or `--` is content, not a file header."""
    lines, in_hunk = [], False
    for ln in out.splitlines():
        if ln.startswith("diff --git "):
            in_hunk = False
        elif ln.startswith("@@"):
            in_hunk = True
        elif in_hunk and ln[:1] in "+-":
            lines.append(ln[1:])
    return lines


def _diff_lines(root, base, path, at=None):
    """(changed lines, assessable). Added and removed lines of `path` since `base`, working tree
    included; an untracked file counts whole. Binary or unreadable content is not assessable.
    `at`: the diff base..at instead (a closed feature is judged at its close commit)."""
    if at:
        out = _git(root, "diff", "--no-color", "--no-ext-diff", base, at, "--", path)
        if out is None or re.search(r"^Binary files ", out, re.M):
            return [], False
        return _hunk_lines(out), True
    tracked = _git(root, "ls-files", "--error-unmatch", "--", path) is not None
    in_base = _git(root, "cat-file", "-e", f"{base}:{path}") is not None
    if tracked or in_base:
        out = _git(root, "diff", "--no-color", "--no-ext-diff", base, "--", path)
        if out is None:
            return [], False
        if re.search(r"^Binary files ", out, re.M):
            return [], False
        return _hunk_lines(out), True
    fp = os.path.join(root, path)
    try:
        data = open(fp, "rb").read()
    except OSError:
        return [], False                    # unresolvable path: never "assessed, nothing found"
    if b"\0" in data[:8192]:
        return [], False
    return data.decode("utf-8", "replace").splitlines(), True


def native_assessment(spec_path, fm, root, feature_rel, at=None):
    """The machine-checked facts the native gate decides on, recomputed at HEAD + working tree, or
    at `at` (the close commit of a closed feature: later work is not this feature's change)."""
    pol = _risk_policy(root)
    st = _security_triggers() if pol.get("security_triggers") else None
    cfg = st.load_config() if st else None
    declared = (fm or {}).get("risk") or "standard"
    if declared not in RISK_RANK:
        declared = "critical"
    footprint = _footprint(fm)
    base = (fm or {}).get("base")
    out = {"policy": pol["version"], "declared": declared, "footprint": footprint, "base": base,
           "acs": acceptance_criteria(spec_path), "reasons": [], "security_surface": False}
    # footprint risk (before implementation)
    fp_level, fp_assessed = "low", bool(footprint) and pol["version"] is not None and cfg is not None
    if not footprint or any(f.lower().startswith("unknown") for f in footprint):
        fp_assessed = False
        out["reasons"].append("footprint missing, empty or unknown — impact not assessed")
    for g in footprint or []:
        for c in [g] + (st.expand_touch(g, root) if st else []):
            level, why = classify_path_risk(c, pol, cfg, st)
            if level == "critical":
                fp_level = "critical"
                out["reasons"].append(f"footprint: {why}")
                break
            if level == "surface" and fp_level == "low":
                fp_level = "standard"
                out["security_surface"] = True
                out["reasons"].append(f"footprint: {why}")
    if not fp_assessed and fp_level != "critical":
        fp_level = "standard"
    out["footprint_risk"], out["footprint_assessed"] = fp_level, fp_assessed
    # diff risk (after implementation)
    diff = {"paths": [], "outside": [], "level": "low", "assessed": True, "content_hits": [], "unassessed": []}
    base_ok = bool(base and isinstance(base, str) and re.fullmatch(r"[0-9a-f]{7,64}", base)
                   and _git(root, "cat-file", "-e", base + "^{commit}") is not None)
    if base_ok:
        changed = _changed_since(root, base, at)
        if changed is None:
            diff["assessed"] = False
            out["reasons"].append("git could not list the changes since base")
            changed = []
        regs = [re.compile(r, re.I) for r in pol.get("critical_content") or []]
        for pth in changed:
            if _bookkeeping_path(pth, feature_rel):
                continue
            diff["paths"].append(pth)
            if footprint and not _in_footprint(pth, footprint):
                diff["outside"].append(pth)
            level, why = classify_path_risk(pth, pol, cfg, st)
            if level == "critical":
                diff["level"] = "critical"
                out["reasons"].append(f"diff: {why}")
            elif level == "surface":
                out["security_surface"] = True
                if diff["level"] == "low":
                    diff["level"] = "standard"
            lines, ok = _diff_lines(root, base, pth, at)
            if not ok:
                diff["unassessed"].append(pth)
                continue
            for ln in lines:
                m = next((r.search(ln) for r in regs if r.search(ln)), None)
                if m:
                    diff["content_hits"].append(f"{pth}: '{m.group(0)}'")
                    diff["level"] = "critical"
                    break
        if diff["content_hits"]:
            out["reasons"].append(f"diff content: {', '.join(diff['content_hits'][:5])}")
        if diff["unassessed"]:
            diff["assessed"] = False
            out["reasons"].append(f"diff: {len(diff['unassessed'])} binary/unreadable path(s) not assessed")
            if diff["level"] == "low":
                diff["level"] = "standard"
    else:
        diff["assessed"] = False
        out["reasons"].append("no resolvable base: the diff cannot be assessed")
    if pol["version"] is None or (pol.get("security_triggers") and cfg is None):
        # no policy means no critical patterns were applied: an empty hit list proves nothing
        diff["assessed"] = False
        out["reasons"].append("risk policy or security-triggers config unreadable: critical impact not assessed")
        if diff["level"] == "low":
            diff["level"] = "standard"
    # truncated history is never judged as complete: no predating verdict is computed on it (it would
    # date every file to the shallow boundary), and the gate reports the gap itself
    out["history"] = history_gap(root, at or "HEAD")
    if out["history"]:
        out["reasons"].append(out["history"])
    out["predates"] = _predating_work(spec_path, root, base, at) if base_ok and not out["history"] else []
    out["diff"] = diff
    out["effective"] = max(declared, fp_level, diff["level"], key=RISK_RANK.get)
    out["authorization"] = _authorization_changes(spec_path, fm, root)
    out["at"] = at
    return out


_TIER_RANK = {"spike": 1, "mvp": 2, "production": 3}


def _predating_work(spec_path, root, base, at=None):
    """H1: work the prepared base hides. The base must be an ancestor of the judged revision, and
    nothing but bookkeeping may change between the spec's first commit and the base — work
    committed after the spec was written but before `prepare` recorded the base would otherwise be
    invisible to risk, scope and checks."""
    if _git(root, "merge-base", "--is-ancestor", base, at or "HEAD") is None:
        return ["base is not an ancestor of the judged revision"]
    rel = _rel(spec_path, root)
    order = ("commit the spec on its own first, then run prepare: work before the spec's commit "
             "is the baseline, work after it is assessed")
    created = (_git(root, "log", "--diff-filter=A", "--format=%H", "--", rel) or "").split()
    if not created or _git(root, "merge-base", "--is-ancestor", created[-1], base) is None:
        return [f"spec.md was not committed before base — {order}"]
    feature_rel = os.path.dirname(rel)
    own = _git(root, "show", "-z", "--relative", "--no-renames", "--name-only", "--format=", created[-1])
    out = _git(root, "diff", "-z", "--relative", "--no-renames", "--name-only", created[-1], base, "--")
    if own is None or out is None:
        return ["git could not list the work between the spec's first commit and base"]
    early = [p for p in dict.fromkeys((own + "\0" + out).split("\0")) if p and not _bookkeeping_path(p, feature_rel)]
    return [f"work predates the prepared base: {', '.join(early[:5])} — {order}"] if early else []


def _authorization_changes(spec_path, fm, root):
    """Fields of the operator's authorization changed since the prepared spec was committed: the
    first commit whose spec.md carries the current `base:`. Narrowing the footprint and raising the
    declared risk are allowed; anything else is a change of authorization."""
    base = (fm or {}).get("base")
    if not base:
        return {"baseline": None, "changed": ["base: missing — the spec was never prepared"]}
    rel = _rel(spec_path, root)
    log = _git(root, "log", "--reverse", "--format=%H", "-S", str(base), "--", rel)
    commit = (log or "").split()[:1]
    if not commit:
        return {"baseline": None, "changed": ["the prepared spec (with this base) is not committed"]}
    old_text = _show(root, commit[0], rel)
    if old_text is None:
        return {"baseline": commit[0], "changed": ["the prepared spec cannot be read from git"]}
    try:
        import yaml
        old = yaml.safe_load(_split_frontmatter(old_text)[0]) or {}
    except Exception:  # noqa: BLE001
        return {"baseline": commit[0], "changed": ["the prepared spec's frontmatter does not parse"]}
    changed = []
    for key in AUTH_FIELDS:
        a, b = old.get(key), (fm or {}).get(key)
        if a == b:
            continue
        if key == "footprint" and isinstance(a, list) and isinstance(b, list) and set(b) <= set(a):
            continue
        if key == "risk" and RISK_RANK.get(b or "standard", 3) >= RISK_RANK.get(a or "standard", 3):
            continue                                   # raising the declared risk is always allowed
        if key == "rigor" and _TIER_RANK.get(b or "production", 0) >= _TIER_RANK.get(a or "production", 9):
            continue                                   # raising the tier is always allowed
        changed.append(f"{key}: {a!r} -> {b!r}")
    return {"baseline": commit[0], "changed": changed}


def close_commit(spec_path, root):
    """The commit that closed a native feature: the first one whose spec.md says `status: done`.
    None while the close is not committed (it is being judged now, at HEAD + working tree)."""
    rel = _rel(spec_path, root)
    log = _git(root, "log", "--reverse", "--format=%H", "-G", r"^status:[[:space:]]*done", "--", rel)
    for sha in (log or "").split():
        text = _show(root, sha, rel) or ""
        if re.search(r"^status:\s*done\s*$", _split_frontmatter(text)[0], re.M):
            return sha
    return None


def _run_order(r):
    """Newest last. Traces carry whole-second times; the run_id (a sortable stamp) breaks ties."""
    return (r.get("finished") or r.get("started") or "", str(r.get("run_id") or ""))


def _review_record(runs, acs, assessment, feature_rel, root, pol, at=None):
    """The newest independent-review record and whether it holds (failing, kind)."""
    rec = None
    for r in sorted(runs, key=_run_order):
        v = (r.get("verdicts") or {}).get("review")
        if v:
            rec = r
    if rec is None:
        return None, [("incomplete", "no independent review recorded (native-gate.py record-review)")]
    fails = []
    ev = ((rec.get("evidence") or {}).get("review")) or {}
    rv = rec.get("review") or {}
    ctx = ev.get("context")
    if not ctx or ctx in ("main-loop", rv.get("implementer")):
        fails.append(("incomplete", f"review (run {rec.get('run_id')}) has no separate context recorded"))
    ea = evidence_applies("review", ev, feature_rel, root, pol, at)
    if not ea["applies"]:
        fails.append(("incomplete", f"review no longer applies: {ea['reason']}"
                      + (f" ({', '.join(ea['changed_inputs'][:5])})" if ea["changed_inputs"] else "")))
    if rec["verdicts"]["review"] != "PASS":
        fails.append(("remediation", f"review verdict is {rec['verdicts']['review']}: "
                      + "; ".join(rv.get("blocking") or [])[:300]))
    mapped = set((rv.get("acs") or {}).keys())
    missing = [a for a in acs if a not in mapped]
    if missing:
        fails.append(("remediation", f"review maps no evidence for {', '.join(missing)}"))
    if assessment.get("security_surface") and not rv.get("security"):
        fails.append(("incomplete", "the change touches an HTTP surface: the review must state the OWASP risks it covered"))
    return rec, fails


def _check_records(runs):
    """Newest gate-produced record per check id. Only native-gate writes these: a record from any
    other producer (an agent's report) is ignored, never trusted."""
    out = {}
    for r in sorted(runs, key=_run_order):
        if r.get("producer") != "native-gate":
            continue
        for cid, c in ((r.get("native") or {}).get("checks") or {}).items():
            if isinstance(c, dict):
                out[cid] = dict(c, run_id=r.get("run_id"))
    return out


def check_record_holds(c, feature_rel, root, pol, toolchain=None, at=None):
    """(holds, reason). A gate record satisfies a check only while its evidence still applies."""
    ev = c.get("evidence") or {}
    ea = evidence_applies("checks", ev, feature_rel, root, pol, at)
    if not ea["applies"]:
        return False, ea["reason"]
    if toolchain is not None and c.get("toolchain") != toolchain:
        return False, "the toolchain or command changed"
    return True, ea["reason"]


# The mandatory checks that judge history, not the tree: on an isolated backend the trusted history verifier runs
# them (WF-008C I13, amendment I13-P1), and the gate in the depth-1 checkout reports them as delegated.
HISTORY_CHECKS = ("secret-scan", "linear-history", "commit-lint")


def native_history_rows(assessment):
    """The native done gate's rows that read history (the base..HEAD risk, scope and diff assessment, the predating
    work, truncated history and the authorization recorded at prepare): (class, message) pairs. ONE definition, used by
    `native_done_gate` and by the trusted history verifier (WF-008C I13), so both judge them identically."""
    lead, rest = _history_rows(assessment)
    return lead + rest


def _history_rows(assessment):
    """(the risk row, the other history rows): `native_done_gate` keeps its row order (risk before policy and footprint)."""
    lead, fails = [], []
    allowed = (catalogue_profiles().get(NATIVE) or {}).get("risks", ["low", "standard"])
    if assessment["effective"] not in allowed:
        lead.append(("incomplete", f"risk is {assessment['effective']} — escalation required: native delivers "
                     f"only {'/'.join(allowed)}; the work is preserved and needs the operator's authorization "
                     "and the full profile's obligations (no pre-implementation approval or design review is "
                     "claimed for it). " + "; ".join(assessment["reasons"][:4])))
    if assessment["diff"]["outside"]:
        fails.append(("remediation", f"{len(assessment['diff']['outside'])} changed path(s) outside the authorized "
                      f"footprint: {', '.join(assessment['diff']['outside'][:5])}"))
    if not assessment["diff"]["assessed"]:
        fails.append(("incomplete", "the diff could not be fully assessed"))
    if assessment.get("history"):
        fails.append(("incomplete", f"history incomplete: {assessment['history']}"))
    for p in assessment.get("predates") or []:
        fails.append(("incomplete", p))
    for ch in assessment["authorization"]["changed"]:
        fails.append(("incomplete", f"authorization changed since prepare: {ch}"))
    return lead, fails


def native_done_gate(tier, assessment, runs, feature_rel, root, pol, obligations=None, delegated=False):
    """THE native done gate: the GATE_CONDITIONS rows that apply at `native`. Each failing line is
    classed incomplete (mandatory evidence or authorization missing) or remediation (the work is
    wrong); the outcome is accepted only with no failing line.

    `delegated` (WF-008C I13, isolated backends only): the history rows (`native_history_rows`) and the
    HISTORY_CHECKS are not judged here - the depth-1 checkout cannot - and are listed in `delegated`; the
    runner accepts only with the trusted verifier's bound verdict for each of them. An `accepted` from a
    delegated gate is therefore never acceptance on its own."""
    fails = []
    if tier not in (catalogue_profiles().get(NATIVE) or {}).get("tiers", []):
        fails.append(("incomplete", f"the native profile does not run tier {tier}"))
    lead, hist = _history_rows(assessment) if not delegated else ([], [])
    fails += lead
    if assessment["policy"] is None:
        fails.append(("incomplete", "the risk policy is unreadable: critical impact cannot be ruled out, and a "
                      "non-low classification alone does not admit the work to the native policy"))
    if not assessment["footprint"] or not assessment["footprint_assessed"]:
        fails.append(("incomplete", "footprint not declared or not assessable"))
    fails += hist
    if not assessment["acs"]:
        fails.append(("incomplete", "spec.md lists no acceptance criteria (- AC-n: ...)"))
    at = assessment.get("at")
    _rec, rfails = _review_record(runs, assessment["acs"], assessment, feature_rel, root, pol, at)
    fails += rfails
    obligations = obligations if obligations is not None else native_obligations(tier, root)
    if obligations is None:
        fails.append(("incomplete", "the native workflow definition is unreadable: mandatory checks unknown"))
    elif obligations.get("policy_error"):
        fails.append(("incomplete", f"project verification policy: {obligations['policy_error']} — mandatory "
                      "checks unknown"))
    if obligations is not None:
        recs = _check_records(runs)
        for cid in obligations["mandatory"]:
            if delegated and cid in HISTORY_CHECKS:
                continue
            c = recs.get(cid)
            if not c:
                fails.append(("incomplete", f"mandatory check {cid}: no gate record (run native-gate.py verify)"))
                continue
            res = c.get("result")
            holds, why = check_record_holds(c, feature_rel, root, pol, at=at)
            if not holds:
                fails.append(("incomplete", f"mandatory check {cid}: evidence no longer applies ({why})"))
            elif res == "fail":
                fails.append(("remediation", f"mandatory check {cid} FAILED: {(c.get('summary') or '')[:200]}"))
            elif res == "blocked":
                fails.append(("incomplete", f"mandatory check {cid} could not run: {(c.get('summary') or '')[:200]}"))
            elif res not in ("pass", "not-applicable"):
                fails.append(("incomplete", f"mandatory check {cid}: result {res!r} is not a pass"))
    kinds = {k for k, _ in fails}
    outcome = "accepted" if not fails else ("incomplete" if "incomplete" in kinds else "remediation-required")
    out = {"profile": NATIVE, "tier": tier, "passes": not fails, "outcome": outcome,
           "failing": [m for _k, m in fails], "classes": [k for k, _m in fails],
           "mandatory": (obligations or {}).get("mandatory"), "risk_policy": assessment["policy"]}
    if delegated:
        out["delegated"] = ["history-assessment"] + [c for c in (obligations or {}).get("mandatory") or []
                                                     if c in HISTORY_CHECKS]
    return out


# ── tier + gate ──────────────────────────────────────────────────────────────────
def project_default_tier(root):
    for name in ("manifest.json", "adoption.json"):
        p = os.path.join(root, ".forge", name)
        if os.path.exists(p):
            try:
                t = json.load(open(p)).get("rigor")
                if t:
                    return t, f".forge/{name}"
            except Exception:  # noqa: BLE001
                pass
    return "production", "default"


def resolve_tier(fm, root):
    """Precedence per the rigor-tiers skill, minus --mode (a per-run flag, not state)."""
    if fm and fm.get("rigor"):
        return fm["rigor"], "frontmatter"
    return project_default_tier(root)


# THE done gate. Four documents used to state it and no two agreed: this function checked
# tasks + QE + security + eval + drift; commands/done.md added "eval not stale" that nothing
# computed; the spec-driven skill listed tasks + QE + fresh eval with no security and no
# drift; rigor-tiers never mentioned security at all; and commands/status.md omitted
# verdicts.security from its envelope, so status printed "→ /wellforge:done" for a feature
# that /wellforge:done then refused on "security review is absent".
#
# This function is now the single definition, and `--explain-gate` prints it so the prose can
# quote the implementation instead of paraphrasing it. If you change a condition here, re-run
# `--explain-gate` and paste the table into the docs that reference it.
GATE_CONDITIONS = [
    ("tasks.md exists",            "every tier", "a feature with no task list has nothing to have finished"),
    ("every task checked",         "every tier", "unchecked tasks are unfinished work, not optimism"),
    ("tasks.md has >0 tasks",      "every tier", "an empty list passes 'all checked' vacuously"),
    ("verdicts.qe == PASS",        "every tier", "from the run trace — independent verification, not self-report"),
    ("verdicts.security == PASS",  "production", "every production batch is reviewed, so ABSENT means it never ran"),
    ("eval-report.md exists",      "production", "the LM-judge half of verification"),
    ("eval-report.md verdict PASS", "production", "a FAIL or absent verdict is not a pass"),
    ("eval is not stale",          "production", "an eval that predates the last code change judged a different tree"),
    ("no drift",                   "every tier", "spec/plan BODY newer than tasks.md; lifecycle frontmatter edits are not drift"),
    ("no open pending decision",   "every tier", "an open operator question in tasks.md means a material decision is still unmade"),
    ("completes-after satisfied",  "every tier", "a task may start before its completes-after blockers finish, never be ticked before them"),
    # The native profile (WF-024 US-6) closes on these instead: no tasks.md, QE, security review or eval.
    ("risk is low or standard",    "native",     "declared, footprint and actual-diff risk; critical work belongs to the full profile"),
    ("footprint declared",         "native",     "unknown impact, or an unreadable risk policy, never earns reduced verification"),
    ("diff within footprint",      "native",     "every added, modified, deleted or renamed path is inside the authorized footprint"),
    ("authorization unchanged",    "native",     "base, footprint, profile, envelope, declared risk and rigor as prepared, with no work committed between the spec and base; widening them or lowering risk or rigor is the operator's call"),
    ("acceptance criteria present", "native",    "verification needs criteria it can check"),
    ("verdicts.review == PASS",    "native",     "one review from a separate agent context (asserted by its id, not verified), bound to the delivered revision, every AC mapped"),
    ("mandatory checks PASS",      "native",     "run or validly reused by the gate itself; blocked or missing is never a pass"),
]


def explain_gate():
    """Print the gate's conditions. The docs quote THIS, verbatim."""
    print("The /wellforge:done gate — the single definition, from "
          "wellforge-plugin/scripts/forge-state.py `done_gate()`.")
    print()
    print(f"| {'Condition':30} | {'Applies at':11} | Why |")
    print(f"|{'-' * 32}|{'-' * 13}|{'-' * 60}|")
    for cond, tier, why in GATE_CONDITIONS:
        print(f"| {cond:30} | {tier:11} | {why} |")
    print()
    print("`spike` is exempt: a spike closes on prose in brief.md `## Findings`, which no")
    print("script can judge. The gate reports passes=null there, never a false PASS.")
    return 0


def done_gate(kind, tier, tasks, verdicts, has_eval_report, eval_fm, drift, eval_stale=None, sched=None,
              evidence=None):
    """The tier-aware gate from /wellforge:done, computed once so four commands agree."""
    failing = []
    if kind == "spike":
        # A spike closes on its brief's findings; nothing here can verify prose, so the
        # gate reports what it CAN check and leaves the judgement to the human.
        return {"tier": "spike", "passes": None, "failing": [],
                "note": "spike closes on brief.md `## Findings` — not machine-checkable"}
    if not tasks["present"]:
        failing.append("no tasks.md")
    elif tasks["checked"] < tasks["total"]:
        failing.append(f"{tasks['total'] - tasks['checked']} of {tasks['total']} tasks unchecked")
    if tasks["present"] and tasks["total"] == 0:
        failing.append("tasks.md has no tasks")
    if verdicts["qe"]["verdict"] != "PASS":
        failing.append(f"QE verdict is {verdicts['qe']['verdict'] or 'absent'} (needs PASS)")
    if tier == "production":
        # Every production batch is reviewed (config/security-triggers.yml always_at_tier),
        # so an ABSENT security verdict here means the review never ran — not that it was
        # unnecessary. A feature can pass every test and still ship an unreviewed auth change.
        if verdicts["security"]["verdict"] != "PASS":
            failing.append(f"security review is "
                           f"{verdicts['security']['verdict'] or 'absent'} (needs PASS at production)")
        if not has_eval_report:
            failing.append("no eval-report.md (needs a PASS)")
        elif (eval_fm or {}).get("verdict") != "PASS":
            failing.append(f"eval-report.md verdict is {(eval_fm or {}).get('verdict') or 'absent'} (needs PASS)")
        elif (evidence or {}).get("enabled") and eval_fm.get("revision"):
            ea = (evidence.get("shadow") or {}).get("eval") or {}
            if not ea.get("applies"):
                failing.append(f"eval is stale: {ea.get('reason')}"
                               + (f" ({', '.join(ea.get('changed_inputs', [])[:5])})" if ea.get("changed_inputs") else "")
                               + " — re-run /wellforge:eval")
        elif eval_stale and eval_stale.get("stale"):
            # done.md has listed this condition for as long as it has existed, and nothing
            # computed it — so a PASS from before a rewrite counted as a PASS.
            failing.append(
                f"eval is stale: eval-report.md ({eval_stale.get('eval_at')}) predates the last "
                f"code change ({eval_stale.get('code_at')}) — re-run /wellforge:eval")
    if drift.get("drifted"):
        failing.append(f"drift: {drift['reason']} — re-sync with /wellforge:tasks")
    failing += (sched or {}).get("gate", [])
    ev = evidence or {}
    if ev.get("trace_fail") or ev.get("enabled"):
        # a newer trace FAIL always blocks; the rest of the evidence rule only once enabled
        failing += [f for f in ev.get("failing", []) if ev.get("enabled") or "newer eval FAIL" in f]
    return {"tier": tier, "passes": not failing, "failing": failing,
            "eval_stale": eval_stale,
            "evidence": {"enabled": ev.get("enabled", False), "policy": ev.get("policy"),
                         "shadow": ev.get("shadow", {}),
                         "shadow_failing": [] if ev.get("enabled") else ev.get("failing", [])}}


# ── main ─────────────────────────────────────────────────────────────────────────
def _eval_staleness(d, root, specs_dir, has_eval_report):
    """Is eval-report.md older than the newest code change?"""
    if not has_eval_report:
        return None
    eval_at, eval_clock = last_change(os.path.join(d, "eval-report.md"), root)
    code_at, code_clock = last_code_change(root, specs_dir)
    if not eval_at or not code_at:
        return {"stale": None, "eval_at": eval_at, "code_at": code_at,
                "clock": eval_clock or code_clock,
                "note": "undecidable — no clock for one side"}
    return {"stale": code_at > eval_at, "eval_at": eval_at, "code_at": code_at,
            "clock": f"{eval_clock}/{code_clock}"}


def build(specs_dir, runs_dir, feature_filter, root):
    _DIRTY_CACHE.clear()          # see dirty_paths: cached per build, never per process
    _CLASS_CACHE.clear()
    _CONTENT_COMMIT_CACHE.clear()
    rr = _run_report()
    schema = load_schema()
    # A trace that will not load is reported ONCE, at the top level, not silently dropped:
    # a run that does not load looks exactly like a run that never happened, and its
    # verdicts then read as absent — which is how one malformed file turned into "QE
    # verdict is absent" on a feature that had passed QE.
    rejected = []
    all_runs = rr.load_runs(runs_dir, "", rejected) if os.path.isdir(runs_dir) else []
    problems_global = [f".forge/runs/{w}" for w in rejected]

    # pyyaml is an ENVIRONMENT fact, not a property of any feature. Reported per-feature it
    # put a problem on every one of them, and promote.md refuses on a non-empty problems[] —
    # so a machine without system pyyaml could never promote anything. It is a warning.
    warnings = []
    try:
        import yaml  # noqa: F401
        have_yaml = True
    except ImportError:
        have_yaml = False
        warnings.append("pyyaml unavailable — frontmatter not parsed, so status/rigor/verdict "
                        "fields are unknown (not absent). Re-run with: "
                        "uv run --with pyyaml python <this script>")
    features = []
    ev_policy = evidence_policy()

    for d in sorted(glob.glob(os.path.join(specs_dir, "*/"))):
        slug = os.path.basename(d.rstrip("/"))
        if feature_filter and feature_filter not in slug:
            continue
        spec_fm, spec_err = read_frontmatter(os.path.join(d, "spec.md"))
        brief_fm, brief_err = read_frontmatter(os.path.join(d, "brief.md"))
        if spec_fm is None and brief_fm is None:
            continue                                  # not a feature directory; ignore silently
        kind = "feature" if spec_fm is not None else "spike"
        fm = spec_fm if kind == "feature" else brief_fm
        artifact = "spec.md" if kind == "feature" else "brief.md"

        problems = [f"{artifact}: {e}" for e in ([spec_err] if spec_err else []) + ([brief_err] if brief_err else [])]
        problems += validate(fm, artifact, schema)

        plan_fm, plan_err = read_frontmatter(os.path.join(d, "plan.md"))
        design_fm, design_err = read_frontmatter(os.path.join(d, "design.md"))
        tasks_fm, tasks_err = read_frontmatter(os.path.join(d, "tasks.md"))
        eval_fm, eval_err = read_frontmatter(os.path.join(d, "eval-report.md"))
        for name, sub_fm, err in (("plan.md", plan_fm, plan_err), ("design.md", design_fm, design_err),
                                  ("tasks.md", tasks_fm, tasks_err), ("eval-report.md", eval_fm, eval_err)):
            if err:
                problems.append(f"{name}: {err}")
            problems += validate(sub_fm, name, schema)
        # See `warnings` above: the absence of a parser is not a defect in these files.
        if not have_yaml:
            problems = [p for p in problems if "pyyaml unavailable" not in p]

        tier, tier_from = resolve_tier(fm, root)
        tasks = count_tasks(os.path.join(d, "tasks.md"))
        parsed = parse_tasks(os.path.join(d, "tasks.md"))
        sched = schedule(parsed, parse_questions(os.path.join(d, "tasks.md")))
        drift = compute_drift(d, root)
        runs = [r for r in all_runs if (r.get("feature") or "") == slug]
        verdicts = latest_verdicts(runs, rr)
        if eval_fm is not None:
            # The done gate judges eval-report.md; status reports the same thing (PERF-11).
            # Trace entries stay available as history.
            verdicts["eval"] = {**verdicts["eval"], "verdict": eval_fm.get("verdict"),
                                "score": eval_fm.get("score"), "revision": eval_fm.get("revision"),
                                "source": "eval-report.md"}
        ev_state = evidence_state(_rel(d, root) or "", root, verdicts, eval_fm,
                                  last_change(os.path.join(d, "eval-report.md"), root)[0] if eval_fm else None,
                                  ev_policy)
        status = (fm or {}).get("status")
        profile, profile_from = resolve_profile(fm, root) if kind == "feature" else (None, None)
        native = None
        if profile == NATIVE:
            assessment = native_assessment(os.path.join(d, "spec.md"), fm, root, _rel(d, root) or "",
                                           close_commit(os.path.join(d, "spec.md"), root) if status == "done" else None)
            native = {"assessment": assessment,
                      "gate": native_done_gate(tier, assessment, runs, _rel(d, root) or "", root, ev_policy)}

        features.append({
            "slug": slug, "kind": kind, "status": status,
            "rigor": tier, "rigor_from": tier_from,
            "profile": profile, "profile_from": profile_from,
            "risk": (compute_risk(fm, parsed, root) if kind == "feature" and native is None else
                     ({"declared": native["assessment"]["declared"], "effective": native["assessment"]["effective"],
                       "derived": max(native["assessment"]["footprint_risk"], native["assessment"]["diff"]["level"],
                                      key=RISK_RANK.get),
                       "assessed": native["assessment"]["footprint_assessed"] and native["assessment"]["diff"]["assessed"],
                       "security_surface": native["assessment"]["security_surface"],
                       "reasons": native["assessment"]["reasons"][:12], "policy": native["assessment"]["policy"]}
                      if native else None)),
            "terminal": status in ("done", "superseded", "archived"),
            "artifacts": {
                "spec": spec_fm is not None, "brief": brief_fm is not None,
                "plan": plan_fm is not None, "plan_status": (plan_fm or {}).get("status"),
                "design": design_fm is not None, "tasks": tasks["present"],
                "eval_report": eval_fm is not None,
            },
            "tasks": {"total": tasks["total"], "checked": tasks["checked"],
                      **official_eval_state(parsed, tasks["total"],
                                            tasks["checked"], _rel(d, root) or "", root)},
            "drift": drift,
            "schedule": {k: v for k, v in sched.items() if k != "gate"},
            "verdicts": verdicts,
            "done_gate": (native["gate"] if native else
                          done_gate(kind, tier, tasks, verdicts, eval_fm is not None, eval_fm, drift,
                                    _eval_staleness(d, root, specs_dir, eval_fm is not None), sched,
                                    ev_state)),
            "native": native["assessment"] if native else None,
            "superseded_by": (fm or {}).get("superseded_by"),
            "archive_reason": (fm or {}).get("archive_reason"),
            "created": (fm or {}).get("created"),
            "last_activity": last_activity(d, root)[0],
            "runs": len(runs),
            "problems": problems + verdict_problems(verdicts) + sched["problems"],
        })
    return {"version": SCHEMA_VERSION,
            "generated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "specs_dir": specs_dir, "runs_dir": runs_dir,
            "runs_available": os.path.isdir(runs_dir),
            "problems": problems_global,
            "warnings": warnings,
            "features": features}


def render(env):
    feats = env["features"]
    if not feats:
        print(f"No features found in {env['specs_dir']}/")
        return
    print(f"{'FEATURE':30} {'KIND':8} {'STATUS':12} {'TIER':11} {'TASKS':>8}  {'QE':6} {'EVAL':6} GATE")
    for f in feats:
        t = f["tasks"]
        tasks = f"{t['checked']}/{t['total']}" if t["total"] else "—"
        g = f["done_gate"]
        gate = "n/a" if g["passes"] is None else ("PASS" if g["passes"] else "blocked")
        print(f"{f['slug']:30} {f['kind']:8} {str(f['status']):12} {f['rigor']:11} {tasks:>8}  "
              f"{str(f['verdicts']['qe']['verdict'] or '—'):6} {str(f['verdicts']['eval']['verdict'] or '—'):6} {gate}")
        if f["drift"]["drifted"]:
            print(f"{'':30} ⚠ drift: {f['drift']['reason']}")
        for p in f["problems"]:
            print(f"{'':30} ✗ {p}")
        if not g["passes"] and g["passes"] is not None and f["status"] not in ("done", "superseded", "archived"):
            for reason in g["failing"]:
                print(f"{'':30} · gate: {reason}")
    if not env["runs_available"]:
        print(f"\nnote: {env['runs_dir']} not found — QE/eval verdicts unavailable (not the same as FAIL)")
    for p in env.get("problems", []):
        print(f"\n✗ unreadable run trace: {p}")
        print("  Its verdicts are NOT counted, so a gate may read PASS as absent. Fix or delete it.")
    for w in env.get("warnings", []):
        print(f"\n⚠ {w}")
    bad = sum(len(f["problems"]) for f in feats)
    if bad:
        print(f"\n{bad} schema problem(s) — frontmatter does not match "
              f"config/spec-frontmatter.schema.json (the spec-driven skill is the authority)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--specs-dir", default="specs")
    ap.add_argument("--runs-dir", default=os.path.join(".forge", "runs"))
    ap.add_argument("--feature", default=None)
    ap.add_argument("--root", default=".", help="project root (for .forge/ and git dates)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--explain-gate", action="store_true",
                    help="print the done-gate conditions (the docs quote this verbatim)")
    args = ap.parse_args()
    if args.explain_gate:
        return explain_gate()
    env = build(args.specs_dir, args.runs_dir, args.feature, args.root)
    if args.json:
        print(json.dumps(env, indent=2))
    else:
        render(env)
    # Exit 0 always: this reports state, it does not gate. A non-zero here would make every
    # consumer treat "a spec has a typo" as "the tool failed".
    return 0


if __name__ == "__main__":
    sys.exit(main())
