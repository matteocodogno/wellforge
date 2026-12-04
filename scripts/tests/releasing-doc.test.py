#!/usr/bin/env python3
"""Pins docs/RELEASING.md against the repository (WF-003, AC-5.4).

A prose-only checklist rots: RELEASING-CLI.md records a step-7 command that did. So every
command, script, flag, workflow, job, link and anchor the page names is resolved here, and
the page's shape (one section per series, the three items in each, the cli formula rule) is
checked. check() is a function: the real file must pass, and six mutated copies must each
fail, which proves the checker can fail at all (same convention as check-docs-drift.test.py).

stdlib + tomllib only; no network. Run: python3 scripts/tests/releasing-doc.test.py
"""
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs" / "RELEASING.md"
SERIES = ("template", "gates", "plugin", "cli")


def slug(heading: str) -> str:
    """GitHub's anchor rule: lowercase, drop chars outside [\\w\\- ], spaces -> '-'."""
    s = re.sub(r"[^\w\- ]", "", heading.lower())
    return s.replace(" ", "-")


def headings(text: str):
    """(level, title) for each heading outside fenced code blocks."""
    out, fence = [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
        elif not fence:
            m = re.match(r"(#{1,6})\s+(.*?)\s*#*\s*$", line)
            if m:
                out.append((len(m.group(1)), m.group(2)))
    return out


def anchors(path: Path) -> set:
    seen, res = {}, set()
    for _, title in headings(path.read_text()):
        s = slug(title)
        n = seen.get(s, 0)
        seen[s] = n + 1
        res.add(s if n == 0 else f"{s}-{n}")
    return res


def sections(text: str) -> dict:
    """'## ' sections: title -> body, fences respected."""
    out, cur, fence = {}, None, False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
        if not fence and line.startswith("## "):
            cur = line[3:].strip()
            out[cur] = []
        elif cur is not None:
            out[cur].append(line)
    return {k: "\n".join(v) for k, v in out.items()}


def ci_jobs() -> set:
    jobs, inside = set(), False
    for line in (ROOT / ".github/workflows/ci.yml").read_text().splitlines():
        if re.match(r"^jobs:\s*$", line):
            inside = True
        elif inside and re.match(r"^\S", line):
            break
        elif inside:
            m = re.match(r"^  ([\w-]+):\s*$", line)
            if m:
                jobs.add(m.group(1))
    return jobs


def check(text: str) -> list:
    """Return the list of problems; empty means the page is consistent with the repo."""
    errs = []
    tasks = tomllib.loads((ROOT / "mise.toml").read_text()).get("tasks", {})
    jobs = ci_jobs()

    # -- references ------------------------------------------------------------------
    for m in re.finditer(r"scripts/[\w./-]*\w", text):
        if not (ROOT / m.group(0)).is_file():
            errs.append(f"unknown script: {m.group(0)}")
    for m in re.finditer(r"\.github/workflows/[\w.-]*\w\.yml", text):
        if not (ROOT / m.group(0)).is_file():
            errs.append(f"unknown workflow: {m.group(0)}")
    for m in re.finditer(r"`([\w-]+)` job\b", text):
        if m.group(1) not in jobs:
            errs.append(f"unknown ci.yml job: {m.group(1)}")

    # -- flags: a --flag on the same line as a repo script (or a mise task that runs one)
    #    must occur literally in that script ------------------------------------------
    for line in text.splitlines():
        flags = re.findall(r"(?<![\w-])--[a-z][\w-]*", line)
        scripts = [m.group(0) for m in re.finditer(r"scripts/[\w./-]*\w", line)]
        for t in re.findall(r"mise run ([\w:-]+)", line):
            if t not in tasks:
                errs.append(f"unknown mise task: {t}")
                continue
            m = re.search(r"scripts/[\w./-]*\w", str(tasks[t].get("run", "")))
            if m:
                scripts.append(m.group(0))
        for s in scripts:
            p = ROOT / s
            if not p.is_file():
                continue
            body = p.read_text()
            for f in flags:
                if f not in body:
                    errs.append(f"unknown flag {f} for {s}")

    # -- links and anchors ----------------------------------------------------------
    own = anchors(DOC) if DOC.exists() else set()
    own |= {slug(t) for _, t in headings(text)}
    for m in re.finditer(r"\[[^\]]*\]\(([^)\s]+)\)", text):
        target = m.group(1)
        if re.match(r"[a-z]+:", target):
            continue
        path, _, frag = target.partition("#")
        f = (DOC.parent / path) if path else DOC
        if path and not f.is_file():
            errs.append(f"broken link: {target}")
        elif frag:
            have = own if not path else anchors(f)
            if frag not in have:
                errs.append(f"broken anchor: {target}")

    # -- shape: exactly one section per series, each with the three items -----------------
    secs = sections(text)
    for s in SERIES:
        matching = [k for k in secs if re.match(rf"{s}\b", k)]
        if len(matching) != 1:
            errs.append(f"series '{s}': {len(matching)} sections, expected exactly 1")
            continue
        body = secs[matching[0]]
        if not re.search(r"\]\((VERSIONING|RELEASING-CLI)\.md[#)]", body):
            errs.append(f"series '{s}': no link into VERSIONING.md or RELEASING-CLI.md")
        tree = re.search(r"^- Tree:.*$", body, re.M)
        ci = re.search(r"^- CI:.*$", body, re.M)
        pilot = re.search(r"^- Pilot CI:.*", body, re.M | re.S)
        if not (tree and "check:full" in tree.group(0)):
            errs.append(f"series '{s}': no 'Tree:' item naming check:full")
        if not (ci and "HEAD" in ci.group(0) and "pilot-evidence.py runs" in ci.group(0)):
            errs.append(f"series '{s}': no 'CI:' item (green on HEAD, job level)")
        if not pilot or not (
            "not applicable" in pilot.group(0).lower()
            or "pilot-evidence.py runs --repo matteocodogno/wellforge-pilots" in body
        ):
            errs.append(f"series '{s}': no 'Pilot CI:' item (command or 'not applicable')")
        if s == "cli":
            for need in ("`formula` job", "success", "release-guard"):
                if need not in body:
                    errs.append(f"series 'cli': does not name {need}")
    return errs


def mutate(text: str, old: str, new: str) -> str:
    assert old in text, f"mutation target not in RELEASING.md: {old!r}"
    return text.replace(old, new)


def cut_section(text: str, title: str) -> str:
    out, skip = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            skip = line[3:].startswith(title)
        if not skip:
            out.append(line)
    return "\n".join(out) + "\n"


def cli_without_formula(text: str) -> str:
    head, _, tail = text.partition("## cli")
    return head + "## cli" + tail.replace("formula", "xyzzy")


MUTATIONS = [
    ("unknown script", lambda t: mutate(t, "scripts/check-evals-fresh.sh", "scripts/no-such-script.sh"), "unknown script"),
    ("unknown mise task", lambda t: mutate(t, "mise run release:gates", "mise run release:nope"), "unknown mise task"),
    ("unknown flag", lambda t: mutate(t, "release:plugin -- <bump> --execute --push", "release:plugin -- <bump> --execute --no-such-flag"), "unknown flag"),
    ("renamed --expected-skip flag (the wellforge CI check relies on it)", lambda t: mutate(t, "--expected-skip '^release guard", "--expected-skips '^release guard"), "unknown flag"),
    ("broken anchor", lambda t: mutate(t, "#before-any-tag-scriptscheck-allsh", "#no-such-heading"), "broken anchor"),
    ("removed series section", lambda t: cut_section(t, "gates"), "series 'gates'"),
    ("cli section without formula", cli_without_formula, "series 'cli'"),
]


def main() -> int:
    text = DOC.read_text()
    failed = 0
    real = check(text)
    print(f"{'ok  ' if not real else 'FAIL'} real docs/RELEASING.md passes")
    for e in real:
        print(f"       {e}")
    failed += bool(real)
    for name, fn, expect in MUTATIONS:
        errs = check(fn(text))
        good = any(expect in e for e in errs)
        print(f"{'ok  ' if good else 'FAIL'} mutant fails: {name}" + ("" if good else f"  (got {errs})"))
        failed += not good
    print(f"\n{len(MUTATIONS) + 1 - failed}/{len(MUTATIONS) + 1} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
