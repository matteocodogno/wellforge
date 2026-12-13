#!/usr/bin/env python3
"""Compatibility of the workflow definitions with what the repository actually does (WF-006).

The definitions (wellforge-plugin/config/workflows/) say what each tier's pipeline is. This suite
checks that claim against the things that really behave: CI workflows, the template CI, the hook
scripts, forge-state's done gate, the agent and command lists, the prose. Nothing here runs at
plugin run time (AC-6.5): these are migration and consistency safeguards living in the repository's
tests only.

Every assertion is shown to fail on a mutated COPY of its source: a check function takes its inputs
(a `Repo` reader that can overlay in-memory text, or a temp tree) so a case can break one input and
require the check to notice. Nothing mutates the working tree.

Part 1 - AC-3.4, the mode evidence (`fixtures/workflows/mode-evidence.json`):
  * every (check, tier) pair the definitions encode has exactly one entry and the same mode;
  * a blocking or advisory mode needs affirmative evidence that checks out (a CI step's structure,
    a template branch, an exact quote); absence of a source is never evidence of "advisory";
  * an unmodelled mode carries a gap id, and every gap id appears in the WF-010 item of
    docs/plans/PLAN.md.

Part 2 - rendering and the generated prose (AC-3.1, AC-3.3, AC-6.4): `workflow.py render` is
deterministic and equals its golden; `workflow-sync.py check` passes on the repository and fails,
naming the file, on a hand edit inside a generated block, on an edited golden, on a changed
GATE_CONDITIONS row and on a changed definition; the generated tables say what the definitions
encode (an unmodelled check is never printed as advisory).

Part 3 - the definitions against the commands and machine sources (AC-1.4, AC-2.4, AC-4.1, AC-4.2,
AC-6.5, AC-6.6): post-spec-guard.sh per tier (the task-creation gate and raise-only rigor, driven
through the real hook), forge-state's done_gate() per tier against every verdict policy and every
GATE_CONDITIONS row, the tier and status sets against the frontmatter schema, every role and
command against adapters/canonical.py, the human gate counts and limits against the prose that
states them, and that nothing in the plugin reads a definition or a compiled plan at run time (the one approved
read-only consumer, forgesched/request.py, aside: operator-approved 2026-12-11, checked never to write a plan).
Shipping: the files the adapters must ship exist, and adapters/deterministic.py lists each of them
in SCRIPTS/CONFIGS (membership, T12).

Run: python3 scripts/tests/workflow-compat.test.py     (needs pyyaml; no network)
"""
import ast
import copy
import fnmatch
import importlib.util
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types

try:
    import yaml
except ImportError:
    sys.exit("workflow-compat.test.py needs pyyaml (run it with: uv run --with pyyaml python <this file>)")

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
PLUGIN = os.path.join(ROOT, "wellforge-plugin")
DEFS = os.path.join(PLUGIN, "config", "workflows")
EVIDENCE = os.path.join(HERE, "fixtures", "workflows", "mode-evidence.json")
PLAN_MD = "docs/plans/PLAN.md"
TIERS = ("spike", "mvp", "production")

passed = failed = 0


def check(desc, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"  FAIL: {desc}\n        want {want!r}\n        got  {got!r}")


def check_true(desc, cond, detail=""):
    check(desc + (f" ({detail})" if detail and not cond else ""), bool(cond), True)


def fails(desc, problems, needle):
    """A mutated copy must be reported, and the report must name what was broken."""
    ok = any(needle in p for p in problems)
    check_true(desc, ok, f"want a problem mentioning {needle!r}, got {problems[:3]}")


class Repo:
    """Reads repository files, with in-memory overlays so a case can mutate a copy of any source."""

    def __init__(self, root=ROOT, overlay=None):
        self.root = root
        self.overlay = dict(overlay or {})

    def with_overlay(self, **kw):
        out = Repo(self.root, self.overlay)
        for k, v in kw.items():
            out.overlay[k.replace("__", "/")] = v
        return out

    def with_text(self, rel, text):
        out = Repo(self.root, self.overlay)
        out.overlay[rel] = text
        return out

    def text(self, rel):
        if rel in self.overlay:
            return self.overlay[rel]
        with open(os.path.join(self.root, rel), encoding="utf-8") as fh:
            return fh.read()

    def exists(self, rel):
        return rel in self.overlay or os.path.exists(os.path.join(self.root, rel))

    def glob(self, pattern):
        found = {os.path.relpath(p, self.root) for p in glob.glob(os.path.join(self.root, pattern))}
        found |= {k for k in self.overlay if fnmatch.fnmatch(k, pattern)}
        return sorted(found)

    def templates(self):
        """Every preset's quality workflow template: [(relative path, text)]."""
        out = []
        for d, _dirs, files in os.walk(os.path.join(self.root, "templates")):
            for f in files:
                if f.endswith(".jinja") and f.startswith("{% if repo_path == '.' %}quality.yml"):
                    rel = os.path.relpath(os.path.join(d, f), self.root)
                    out.append((rel, self.text(rel)))
        return sorted(out)


def load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def load_definitions(repo):
    """{tier: definition} and the catalogue, read from the repo reader."""
    defs = {t: json.loads(repo.text(f"wellforge-plugin/config/workflows/{t}.json")) for t in TIERS}
    catalogue = json.loads(repo.text("wellforge-plugin/config/workflows/catalogue.json"))
    return defs, catalogue


# ── part 1: mode evidence ────────────────────────────────────────────────────────────────────
_TAG = re.compile(r"\{%-?\s*(if|elif|else|endif)\b([^%]*)%\}")


def template_branches(text):
    """Split a quality.yml.jinja at its top-level `if rigor == 'spike'`: {shared, spike, other}.

    `shared` is everything outside the conditional (the tier-independent jobs and the header),
    `spike` its true branch, `other` the else branch. Nested ifs are skipped by depth.
    """
    depth = 0
    start = spike_end = end = body = None
    for m in _TAG.finditer(text):
        kind, cond = m.group(1), m.group(2).strip()
        if kind == "if":
            if depth == 0 and cond == "rigor == 'spike'":
                start, body = m.start(), m.end()
            depth += 1
        elif kind == "else" and depth == 1 and start is not None and spike_end is None:
            spike_end = m.start()
            other_start = m.end()
        elif kind == "endif":
            depth -= 1
            if depth == 0 and start is not None and end is None:
                end, end_tag = m.end(), m.start()
                break
    if start is None or spike_end is None or end is None:
        return None
    return {"shared": text[:start] + text[end:], "spike": text[body:spike_end], "other": text[other_start:end_tag]}


def find_steps(repo, source):
    """[(job id, job dict, step dict)] of every step of a workflow file."""
    doc = yaml.safe_load(repo.text(source))
    out = []
    for jid, job in (doc.get("jobs") or {}).items():
        for step in job.get("steps") or []:
            out.append((jid, job, step))
    return out


def step_text(step):
    """Everything a step can gate itself on: its run script, env, `if` and `with`."""
    return "\n".join(str(step.get(k, "")) for k in ("name", "if", "run", "env", "with"))


def _is_true(value):
    return value is True or str(value).strip().lower() == "true"


def check_item(repo, entry, item):
    """Problems with one evidence item of one entry (empty = the item checks out)."""
    where = f"{entry['check']}@{entry['tier']}"
    kind = item.get("kind")
    mode = entry["mode"]
    tier = entry["tier"]
    probs = []
    if kind == "quote":
        src, quote, line = item["source"], item["quote"], item.get("line")
        if not repo.exists(src):
            return [f"{where}: quote source {src} does not exist"]
        lines = repo.text(src).split("\n")
        hits = [i for i, text in enumerate(lines, 1) if quote in text]
        if not hits:
            probs.append(f"{where}: the quote {quote!r} is not in {src}")
        elif line is not None and min(abs(line - h) for h in hits) > LINE_SLACK:
            # The text is the evidence; the line is a pointer for the reader. Prose edits move
            # lines a little, so the pointer may be off by LINE_SLACK; further than that it is stale.
            probs.append(f"{where}: the quote {quote!r} is at line {hits[0]} of {src}, not {line}: refresh the line")
        if line is None:
            probs.append(f"{where}: a quote needs the line it was read from ({src})")
        return probs
    if kind == "ci-step":
        src, name = item["source"], item["step"]
        if not repo.exists(src):
            return [f"{where}: CI file {src} does not exist"]
        matches = [(j, job, st) for j, job, st in find_steps(repo, src) if str(st.get("name", "")).startswith(name)]
        if not matches:
            return [f"{where}: no step named {name!r} in {src}"]
        for _jid, job, st in matches:
            text = step_text(st)
            for needle in item.get("mentions", []):
                if needle not in text:
                    probs.append(f"{where}: step {name!r} in {src} does not mention {needle!r}")
            gated = "inputs.rigor" in text
            coe = _is_true(st.get("continue-on-error")) or _is_true(job.get("continue-on-error"))
            if mode == "blocking":
                if coe:
                    probs.append(f"{where}: encoded blocking, but step {name!r} in {src} has continue-on-error")
            if mode in ("blocking", "advisory"):
                cond = bool(item.get("rigor_conditional"))
                if cond and not gated:
                    probs.append(f"{where}: step {name!r} in {src} is claimed rigor-conditional but does not read inputs.rigor")
                if not cond and gated:
                    probs.append(f"{where}: step {name!r} in {src} reads inputs.rigor, so its mode depends on the tier; mark it rigor_conditional")
                if cond:
                    relaxed = tier in item.get("advisory_at", [])
                    if relaxed and mode != "advisory":
                        probs.append(f"{where}: the step relaxes at {tier} (advisory_at) but the entry says {mode}")
                    if not relaxed and mode == "advisory":
                        probs.append(f"{where}: encoded advisory, but the step is not relaxed at {tier} (advisory_at {item.get('advisory_at', [])})")
                elif mode == "advisory" and not coe:
                    probs.append(f"{where}: encoded advisory, but step {name!r} in {src} neither has continue-on-error nor reads inputs.rigor")
        return probs
    if kind == "template":
        branch, quote = item["branch"], item["quote"]
        templates = repo.templates()
        if not templates:
            return [f"{where}: no preset quality template found"]
        for rel, text in templates:
            parts = template_branches(text)
            if parts is None:
                probs.append(f"{where}: {rel} has no top-level `if rigor == 'spike'` / else")
                continue
            if quote not in parts[branch]:
                probs.append(f"{where}: {quote!r} is not in the {branch} part of {rel}")
        return probs
    if kind == "template-absent":
        for rel, text in repo.templates():
            parts = template_branches(text)
            if parts is None:
                probs.append(f"{where}: {rel} has no top-level `if rigor == 'spike'` / else")
                continue
            for pattern in item["patterns"]:
                if pattern.lower() in parts[item["branch"]].lower():
                    probs.append(f"{where}: the {item['branch']} part of {rel} mentions {pattern!r}, so the check IS exercised there")
        return probs
    if kind == "absent-step":
        rx = re.compile(item["step_regex"])
        for src in repo.glob(item["sources"]):
            for _j, _job, st in find_steps(repo, src):
                if rx.search(str(st.get("name", ""))):
                    probs.append(f"{where}: {src} has a step {st['name']!r}, so the check IS exercised there; the gap no longer holds")
        return probs
    if kind == "absent-text":
        src = item["source"]
        text = repo.text(src)
        a = text.find(item["section_start"])
        b = text.find(item["section_end"], a + 1)
        if a < 0 or b < 0:
            return [f"{where}: {src} has no section {item['section_start']!r} .. {item['section_end']!r}"]
        section = text[a:b].lower()
        for pattern in item["patterns"]:
            if pattern.lower() in section:
                probs.append(f"{where}: {src} section {item['section_start']!r} now mentions {pattern!r}; the gap no longer holds")
        return probs
    if kind == "catalogue-lacks":
        _defs, catalogue = load_definitions(repo)
        have = {c["id"] for c in catalogue["checks"]}
        return [f"{where}: the catalogue now has check {i!r}; the gap no longer holds" for i in item["ids"] if i in have]
    return [f"{where}: unknown evidence kind {kind!r}"]


POSITIVE = {"quote", "ci-step", "template"}
LINE_SLACK = 40


def plan_wf010_item(plan_text):
    """The text of the WF-010 item inside the Phase 54 section of PLAN.md ('' when missing)."""
    m = re.search(r"^## Phase 54\b.*?(?=^## Phase \d+|\Z)", plan_text, re.M | re.S)
    if not m:
        return ""
    section = m.group(0)
    item = re.search(r"^- \S+ \*\*WF-010\b.*?(?=^- |\Z)", section, re.M | re.S)
    return item.group(0) if item else ""


def evidence_problems(repo, evidence):
    """Every way the evidence file disagrees with the definitions, the sources and PLAN.md."""
    probs = []
    defs, catalogue = load_definitions(repo)
    checks = [c["id"] for c in catalogue["checks"]]
    gaps = {g["id"]: g for g in evidence.get("gaps", [])}

    seen = {}
    for e in evidence.get("entries", []):
        key = (e.get("check"), e.get("tier"))
        if key in seen:
            probs.append(f"{key[0]}@{key[1]}: more than one entry")
        seen[key] = e
    for c in checks:
        for t in TIERS:
            e = seen.get((c, t))
            policy = defs[t]["policy"].get(c)
            if e is None:
                probs.append(f"{c}@{t}: encoded as {policy!r} but has no evidence entry")
                continue
            if e["mode"] != policy:
                probs.append(f"{c}@{t}: the evidence says {e['mode']} but the definition encodes {policy}")
    for (c, t) in seen:
        if c not in checks or t not in TIERS:
            probs.append(f"{c}@{t}: an evidence entry for a pair the definitions do not encode")

    for e in evidence.get("entries", []):
        where = f"{e['check']}@{e['tier']}"
        mode = e["mode"]
        if mode not in ("blocking", "advisory", "unmodelled"):
            probs.append(f"{where}: mode {mode!r} is not blocking, advisory or unmodelled")
            continue
        items = e.get("evidence", [])
        for item in items:
            probs += check_item(repo, e, item)
        if mode == "unmodelled":
            if not e.get("gap"):
                probs.append(f"{where}: unmodelled needs a gap id")
            elif e["gap"] not in gaps:
                probs.append(f"{where}: gap {e['gap']} is not in the evidence file's gaps")
        else:
            if e.get("gap"):
                probs.append(f"{where}: a {mode} entry must not carry a gap id")
            if not any(i.get("kind") in POSITIVE for i in items):
                probs.append(f"{where}: {mode} needs affirmative evidence (a CI step, a template branch or a quote); absence of a source is not evidence of a mode")

    for g in gaps.values():
        for item in g.get("evidence", []):
            probs += check_item(repo, {"check": g["id"], "tier": "gap", "mode": "unmodelled"}, item)
    used = {e["gap"] for e in evidence.get("entries", []) if e.get("gap")}
    plan_item = plan_wf010_item(repo.text(PLAN_MD))
    if not plan_item:
        probs.append(f"{PLAN_MD}: no WF-010 item in the Phase 54 section")
    in_plan = set(re.findall(r"\bG\d+\b", plan_item))
    for gid in sorted(gaps):
        if gid not in in_plan:
            probs.append(f"{gid}: the gap id does not appear in the WF-010 item of {PLAN_MD}")
    for gid in sorted(in_plan - set(gaps)):
        probs.append(f"{gid}: appears in the WF-010 item of {PLAN_MD} but is not a gap in the evidence file")
    for gid in sorted(used - set(gaps)):
        probs.append(f"{gid}: used by an entry but not declared in gaps")
    return probs


def mode_evidence_tests():
    repo = Repo()
    evidence = load_json(EVIDENCE)
    defs, catalogue = load_definitions(repo)

    probs = evidence_problems(repo, evidence)
    check("the committed mode evidence checks out against the repository", probs, [])
    check("every catalogue check at every tier has one entry", len(evidence["entries"]), len(catalogue["checks"]) * 3)
    check_true("the gap ids are G1..G7", [g["id"] for g in evidence["gaps"]] == [f"G{i}" for i in range(1, 8)])

    # What the encoded modes ARE, pinned independently of the evidence file.
    by = {(e["check"], e["tier"]): e for e in evidence["entries"]}
    check("build at mvp is unmodelled (no source states it)", by[("build", "mvp")]["mode"], "unmodelled")
    check("build at production is unmodelled: no CI step exercises it", by[("build", "production")]["mode"], "unmodelled")
    check("build at production carries gap G7", by[("build", "production")]["gap"], "G7")
    check("no advisory mode rests on absence: every advisory entry has a positive item",
          [k for k, e in by.items() if e["mode"] == "advisory" and not any(i["kind"] in POSITIVE for i in e["evidence"])], [])
    check("every unmodelled entry has a gap", [k for k, e in by.items() if e["mode"] == "unmodelled" and not e.get("gap")], [])

    # The structural checks see real CI: the rigor-conditional steps really are conditional.
    check_true("coverage's CI step reads inputs.rigor",
               any("inputs.rigor" in step_text(s) for _j, _jb, s in find_steps(repo, ".github/workflows/quality-node.yml")
                   if str(s.get("name", "")).startswith("Tests + coverage")))

    # ── mutated copies: each assertion must fail ──
    def mutate(fn):
        ev = copy.deepcopy(evidence)
        fn(ev)
        return ev

    def entry(ev, check_id, tier):
        return next(e for e in ev["entries"] if e["check"] == check_id and e["tier"] == tier)

    fails("lint@mvp claimed advisory is rejected (the definition and the CI step both say blocking)",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "lint", "mvp").update(mode="advisory"))), "lint@mvp")
    fails("build@mvp claimed advisory is rejected: absence from a blocking list is not advisory",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "build", "mvp").update(mode="advisory"))), "build@mvp")
    fails("an advisory entry whose only evidence is an absence is rejected even when the definition agrees",
          evidence_problems(
              repo.with_text("wellforge-plugin/config/workflows/mvp.json",
                             repo.text("wellforge-plugin/config/workflows/mvp.json").replace('"build": "unmodelled"', '"build": "advisory"')),
              mutate(lambda ev: entry(ev, "build", "mvp").update(mode="advisory"))),
          "needs affirmative evidence")
    fails("an entry dropped from the file is reported",
          evidence_problems(repo, mutate(lambda ev: ev["entries"].remove(entry(ev, "coverage", "mvp")))), "coverage@mvp")
    fails("a duplicated entry is reported",
          evidence_problems(repo, mutate(lambda ev: ev["entries"].append(copy.deepcopy(entry(ev, "lint", "mvp"))))), "more than one entry")
    fails("an unmodelled entry without a gap id is rejected",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "build", "mvp").pop("gap"))), "needs a gap id")
    fails("an unmodelled entry pointing at a gap that does not exist is rejected",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "build", "mvp").update(gap="G99"))), "G99")
    fails("a blocking entry carrying a gap id is rejected",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "lint", "mvp").update(gap="G1"))), "must not carry a gap id")
    fails("an altered quote is rejected",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "lint", "mvp")["evidence"][1].update(quote="SAST-high, lint, typecheck, build"))), "is not in")
    fails("a quote without its line is rejected",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "lint", "mvp")["evidence"][1].pop("line"))), "needs the line")
    fails("a quote whose line pointer went stale is rejected",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "lint", "mvp")["evidence"][1].update(line=900))), "refresh the line")
    fails("a CI step that does not exist is rejected",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "lint", "mvp")["evidence"][0].update(step="Lint everything"))), "no step named")
    fails("an unknown evidence kind is rejected",
          evidence_problems(repo, mutate(lambda ev: entry(ev, "lint", "mvp")["evidence"][0].update(kind="vibes"))), "unknown evidence kind")

    # A gap id missing from PLAN.md's WF-010 item, and a stale one in PLAN.md.
    plan = repo.text(PLAN_MD)
    item = plan_wf010_item(plan)
    check_true("PLAN.md has a WF-010 item in Phase 54", item.startswith("- "), item[:40])
    fails("a gap id missing from the WF-010 item is reported",
          evidence_problems(repo.with_text(PLAN_MD, plan.replace(item, re.sub(r"\bG4\b", "g-four", item), 1)), evidence), "G4: the gap id does not appear")
    fails("a gap id in PLAN.md that is not a recorded gap is reported",
          evidence_problems(repo.with_text(PLAN_MD, plan.replace(item, item.rstrip("\n") + " Also G8.\n", 1)), evidence), "G8")
    fails("no Phase 54 section is reported",
          evidence_problems(repo.with_text(PLAN_MD, plan.replace("## Phase 54", "## Phase 5x")), evidence), "no WF-010 item")

    # CI structure mutated.
    node = ".github/workflows/quality-node.yml"
    node_text = repo.text(node)
    fails("lint made continue-on-error in CI breaks the blocking claim",
          evidence_problems(repo.with_text(node, node_text.replace("      - name: Lint\n", "      - name: Lint\n        continue-on-error: true\n", 1)), evidence),
          "has continue-on-error")
    fails("a coverage step no longer reading inputs.rigor breaks the advisory claim",
          evidence_problems(repo.with_text(node, node_text.replace('${{ inputs.rigor }}', "mvp")), evidence), "does not read inputs.rigor")
    fails("a lint step gated on inputs.rigor is no longer tier-independent",
          evidence_problems(repo.with_text(node, node_text.replace("run: pnpm run lint", 'run: |\n          [ "${{ inputs.rigor }}" = "mvp" ] || pnpm run lint', 1)), evidence),
          "mark it rigor_conditional")
    fails("a build step added to a quality workflow breaks the build gaps",
          evidence_problems(repo.with_text(node, node_text.replace("      - name: Lint\n", "      - name: Build\n        run: pnpm build\n      - name: Lint\n", 1)), evidence),
          "the gap no longer holds")
    mut = ".github/workflows/quality-mutation.yml"
    mut_text = repo.text(mut)
    fails("mutation's report step no longer reading the rigor breaks the advisory claim",
          evidence_problems(repo.with_text(mut, mut_text.replace("RIGOR: ${{ inputs.rigor }}", "RIGOR: production")), evidence), "does not read inputs.rigor")
    fails("a Semgrep step that stopped saying --severity ERROR is reported",
          evidence_problems(repo.with_text(node, node_text.replace("--severity ERROR", "--severity WARNING")), evidence), "does not mention '--severity ERROR'")

    # Template branches mutated.
    first_tpl, tpl_text = repo.templates()[0]
    fails("the spike build losing continue-on-error breaks the advisory claim",
          evidence_problems(repo.with_text(first_tpl, tpl_text.replace("continue-on-error: true", "")), evidence), "continue-on-error: true")
    fails("SAST appearing in the spike branch breaks the unmodelled-at-spike gap",
          evidence_problems(repo.with_text(first_tpl, tpl_text.replace("  build:\n", "  semgrep:\n    uses: semgrep\n  build:\n", 1)), evidence), "IS exercised there")
    fails("the tier-independent floor job leaving the shared part of the template is reported",
          evidence_problems(repo.with_text(first_tpl, tpl_text.replace("security-floor.yml@", "security-floor-x.yml@")), evidence), "security-floor.yml@")

    # G6: the spike -> mvp promotion gaining a security step.
    promote = "wellforge-plugin/commands/promote.md"
    ptext = repo.text(promote)
    fails("a security review added to promote's mvp section breaks G6",
          evidence_problems(repo.with_text(promote, ptext.replace("3. **QE (light)**", "2b. **Security review** — spawn owasp-reviewer.\n3. **QE (light)**", 1)), evidence),
          "the gap no longer holds")
    fails("a test-pass check added to the catalogue breaks G4",
          evidence_problems(repo.with_text("wellforge-plugin/config/workflows/catalogue.json",
                                           repo.text("wellforge-plugin/config/workflows/catalogue.json").replace('"id": "build"', '"id": "test-pass"', 1)), evidence),
          "the catalogue now has check 'test-pass'")

    # A definition changing without its evidence.
    mvp = "wellforge-plugin/config/workflows/mvp.json"
    mvp_text = repo.text(mvp)
    fails("raising coverage to blocking at mvp without evidence is reported",
          evidence_problems(repo.with_text(mvp, mvp_text.replace('"coverage": "advisory"', '"coverage": "blocking"')), evidence), "coverage@mvp")
    fails("lowering lint to advisory at mvp without evidence is reported",
          evidence_problems(repo.with_text(mvp, mvp_text.replace('"lint": "blocking"', '"lint": "advisory"')), evidence), "lint@mvp")

    # The template splitter itself.
    parts = template_branches("a{%- if rigor == 'spike' %}S{%- if x %}n{%- else %}m{%- endif %}{%- else %}O{%- endif %}z")
    check("template_branches splits the top-level conditional and skips nested ifs",
          (parts["shared"], parts["spike"], parts["other"]),
          ("az", "S{%- if x %}n{%- else %}m{%- endif %}", "O"))
    check("template_branches returns None without a spike conditional", template_branches("{%- if x %}a{%- else %}b{%- endif %}"), None)




# ── part 2: render, goldens, generated blocks ────────────────────────────────────────────────
WORKFLOW = os.path.join(PLUGIN, "scripts", "workflow.py")
SYNC = os.path.join(ROOT, "scripts", "workflow-sync.py")
GOLDEN_DIR = os.path.join(PLUGIN, "scripts", "tests", "fixtures", "workflows", "golden")
BLOCK_FILES = {
    "tier-table": "wellforge-plugin/skills/rigor-tiers/SKILL.md",
    "check-table": "wellforge-plugin/skills/quality-gates/SKILL.md",
    "done-gate": "wellforge-plugin/commands/done.md",
}


def run(*cmd, cwd=None):
    return subprocess.run(list(cmd), capture_output=True, text=True, cwd=cwd)


def render(tier, plugin=PLUGIN, definitions=None):
    args = [sys.executable, WORKFLOW, "render", tier, "--plugin", plugin]
    if definitions:
        args += ["--definitions", definitions]
    return run(*args)


def shuffled(value):
    """The same JSON with every object's keys in reverse order (list order is meaning)."""
    if isinstance(value, dict):
        return {k: shuffled(value[k]) for k in reversed(list(value))}
    if isinstance(value, list):
        return [shuffled(v) for v in value]
    return value


def work_tree():
    """A throwaway repository holding what `workflow-sync.py` reads: the plugin and the validator source."""
    tmp = tempfile.mkdtemp(prefix="wf-compat-")
    shutil.copytree(PLUGIN, os.path.join(tmp, "wellforge-plugin"), ignore=shutil.ignore_patterns("__pycache__"))
    src = os.path.join("adapters", "runtime", "wellforge_harness", "schema.py")
    os.makedirs(os.path.dirname(os.path.join(tmp, src)))
    shutil.copy(os.path.join(ROOT, src), os.path.join(tmp, src))
    for g in ("betterleaks.toml", os.path.join("semgrep", "wellforge.yml")):   # gates copies' sources (WF-024)
        dst = os.path.join(tmp, "gates", "configs", g)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy(os.path.join(ROOT, "gates", "configs", g), dst)
    return tmp


def sync_check(tree):
    return run(sys.executable, SYNC, "check", "--root", tree)


def edit(tree, rel, fn):
    path = os.path.join(tree, rel)
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    new = fn(text)
    assert new != text, f"edit of {rel} changed nothing"
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(new)


def render_tests():
    for tier in TIERS:
        p = render(tier)
        golden = os.path.join(GOLDEN_DIR, f"{tier}.md")
        check(f"render {tier} exits 0", p.returncode, 0)
        check_true(f"the {tier} golden exists", os.path.isfile(golden))
        with open(golden, encoding="utf-8") as fh:
            check(f"render {tier} equals its golden", p.stdout, fh.read())
        plan = load_json(os.path.join(DEFS, "compiled", f"{tier}.plan.json"))
        first = p.stdout.split("\n")[0]
        check(f"the {tier} render names its execution-ready plan and hash",
              first, f"validation: complete \u2014 execution-ready plan: compiled/{tier}.plan.json sha256:{plan['plan_sha256']}")
        check(f"render {tier} twice is byte-identical", render(tier).stdout, p.stdout)
    all_out = run(sys.executable, WORKFLOW, "render", "--all", "--plugin", PLUGIN).stdout
    check_true("render --all is the three tiers in order", all(f"# {t} pipeline" in all_out for t in TIERS)
               and all_out.index("# mvp pipeline") < all_out.index("# production pipeline"))
    check("render with neither a tier nor --all is a usage error", run(sys.executable, WORKFLOW, "render").returncode, 2)

    with tempfile.TemporaryDirectory() as tmp:
        defs = os.path.join(tmp, "defs")
        shutil.copytree(DEFS, defs)
        for f in os.listdir(defs):
            if f.endswith(".json") and f != "plan-0.1.schema.json" and f != "workflow-0.1.schema.json":
                path = os.path.join(defs, f)
                with open(path, encoding="utf-8") as fh:
                    doc = json.load(fh)
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(shuffled(doc), fh, indent=4)
        for tier in TIERS:
            check(f"render {tier} from shuffled key order and another indent is byte-identical",
                  render(tier, definitions=defs).stdout, render(tier).stdout)

        # A changed definition no longer equals its golden.
        mvp = os.path.join(defs, "mvp.json")
        with open(mvp, encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["retry"]["debug_attempt_limit"] = 2
        with open(mvp, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2)
        mutated = render("mvp", definitions=defs)
        with open(os.path.join(GOLDEN_DIR, "mvp.md"), encoding="utf-8") as fh:
            check_true("a mutated mvp definition renders differently from its golden (the golden pins the change)",
                       mutated.returncode == 0 and mutated.stdout != fh.read())
        # An invalid definition is refused, not rendered.
        doc["retry"]["fix_round_cap"] = 9
        with open(mvp, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2)
        bad = render("mvp", definitions=defs)
        check("render refuses an invalid set (exit 1)", bad.returncode, 1)
        check_true("a refused render prints no pipeline", "# mvp pipeline" not in bad.stdout)

    # An incompletely validated set (no agents/) still renders, and says it is not execution-ready.
    with tempfile.TemporaryDirectory() as tmp:
        plug = os.path.join(tmp, "plugin")
        shutil.copytree(PLUGIN, plug, ignore=shutil.ignore_patterns("__pycache__", "agents"))
        p = render("mvp", plugin=plug)
        check("render on an incompletely validated set exits 0", p.returncode, 0)
        first = p.stdout.split("\n")[0]
        check_true("its first line says NOT execution-ready", "NOT execution-ready" in first and first.startswith("validation: INCOMPLETE"), first)
        check_true("it names no compiled plan or hash", "sha256" not in first and "compiled/" not in first)
        check_true("the rest of the document is still the pipeline", "# mvp pipeline" in p.stdout)
        refused = run(sys.executable, WORKFLOW, "compile", "mvp", "--plugin", plug)
        check("compile refuses the same set (exit 3), so render is not a way round it", refused.returncode, 3)


def table_cells(block, row_label):
    """The cells of the Markdown row whose first cell is `row_label` inside a generated block."""
    for line in block.split("\n"):
        cells = [c.strip() for c in line.strip().strip("|").split(" | ")]
        if cells and cells[0] == row_label:
            return cells[1:]
    return None


def read_block(text, name):
    m = re.search(rf"<!-- wellforge-workflow:{name}:start[^>]*-->\n(.*?)\n<!-- wellforge-workflow:{name}:end -->", text, re.S)
    return m.group(1) if m else None


def block_tests():
    repo = Repo()
    defs, catalogue = load_definitions(repo)
    p = run(sys.executable, SYNC, "check")
    check("workflow-sync.py check passes on the repository", (p.returncode, p.stdout.count("DRIFT")), (0, 0))

    # The generated tables say what the definitions encode.
    tier_block = read_block(repo.text(BLOCK_FILES["tier-table"]), "tier-table")
    check_true("the tier table block exists", tier_block is not None)
    for mode, label in (("blocking", "Blocking checks"), ("advisory", "Advisory checks"), ("unmodelled", "Unmodelled checks")):
        cells = table_cells(tier_block, label)
        for tier, cell in zip(TIERS, cells):
            want = [c["id"] for c in catalogue["checks"] if defs[tier]["policy"][c["id"]] == mode]
            got = re.findall(r"`([^`]+)`", cell)
            check(f"tier table: {label} at {tier} are the definition's {mode} checks", got, want)
    adv = {t: set(re.findall(r"`([^`]+)`", c)) for t, c in zip(TIERS, table_cells(tier_block, "Advisory checks"))}
    unm = {t: set(re.findall(r"`([^`]+)`", c)) for t, c in zip(TIERS, table_cells(tier_block, "Unmodelled checks"))}
    check("an unmodelled check is never printed as advisory", [t for t in TIERS if adv[t] & unm[t]], [])
    gates = [c.split(":")[0].strip() for c in table_cells(tier_block, "Human gates")]
    check("tier table human gate counts are the catalogue's tier_human_gates counts",
          [g[0] for g in gates], [str(len(catalogue["tier_human_gates"][t])) for t in TIERS])
    check("tier table human gate counts are 0, 1, 2", [g[0] for g in gates], ["0", "1", "2"])
    check_true("production still blocks on the eval in the tier table", "eval" in table_cells(tier_block, "Eval (LM-judge)")[2])
    check_true("the levers table no longer carries the rows that moved into the generated table",
               not re.search(r"^\| (Pipeline depth|Spec ceremony|Quality gates|Eval \(LM-judge\)) \|",
                             repo.text(BLOCK_FILES["tier-table"]).replace(tier_block, ""), re.M))

    done_block = read_block(repo.text(BLOCK_FILES["done-gate"]), "done-gate")
    explain = run(sys.executable, os.path.join(PLUGIN, "scripts", "forge-state.py"), "--explain-gate").stdout
    check("the done.md gate table is the `|` lines of forge-state.py --explain-gate",
          done_block, "\n".join(l for l in explain.splitlines() if l.startswith("|")))

    # ── drift: each case on a throwaway copy ──
    tree = work_tree()
    try:
        check("the copy starts in sync", sync_check(tree).returncode, 0)
        for name, rel in BLOCK_FILES.items():
            fresh = work_tree()
            try:
                body = read_block(open(os.path.join(fresh, rel), encoding="utf-8").read(), name)
                edit(fresh, rel, lambda t, body=body: t.replace(body, body + "\n| hand-edited row | x |"))
                r = sync_check(fresh)
                check(f"an edit inside the {name} block fails check (exit 1)", r.returncode, 1)
                check_true(f"... and names {rel}", f"DRIFT {rel}" in r.stdout, r.stdout[:200])
                outside = work_tree()
                try:
                    edit(outside, rel, lambda t: t + "\nA line added outside every generated block.\n")
                    check(f"an edit outside the {name} block is not drift", sync_check(outside).returncode, 0)
                    edit(outside, rel, lambda t: t.replace(f"<!-- wellforge-workflow:{name}:end -->", ""))
                    check(f"a missing end marker in {rel} is a source error (exit 2), not a silent pass",
                          sync_check(outside).returncode, 2)
                finally:
                    shutil.rmtree(outside, ignore_errors=True)
                fix = run(sys.executable, SYNC, "sync", "--root", fresh)
                check(f"sync repairs the {name} block", (fix.returncode, sync_check(fresh).returncode), (0, 0))
                again = run(sys.executable, SYNC, "sync", "--root", fresh)
                check_true("a second sync changes nothing", "0 written" in again.stdout, again.stdout[-80:])
            finally:
                shutil.rmtree(fresh, ignore_errors=True)

        golden_rel = "wellforge-plugin/scripts/tests/fixtures/workflows/golden/mvp.md"
        edit(tree, golden_rel, lambda t: t.replace("# mvp pipeline", "# mvp pipeline (edited)"))
        r = sync_check(tree)
        check_true("an edited golden fails check and is named", r.returncode == 1 and f"DRIFT {golden_rel}" in r.stdout, r.stdout[:200])
        run(sys.executable, SYNC, "sync", "--root", tree)

        edit(tree, "wellforge-plugin/scripts/forge-state.py",
             lambda t: t.replace("every tier", "any tier", 1))
        r = sync_check(tree)
        check_true("a changed GATE_CONDITIONS row fails check on done.md",
                   r.returncode == 1 and "DRIFT wellforge-plugin/commands/done.md" in r.stdout, r.stdout[:300])
        shutil.copy(os.path.join(PLUGIN, "scripts", "forge-state.py"), os.path.join(tree, "wellforge-plugin", "scripts", "forge-state.py"))
        check("restoring forge-state.py puts it back in sync", sync_check(tree).returncode, 0)

        edit(tree, "wellforge-plugin/config/workflows/mvp.json",
             lambda t: t.replace("One human gate (the spec)", "One human gate (the specification)", 1))
        r = sync_check(tree)
        check_true("a changed definition fails check on its compiled plan and its golden",
                   r.returncode == 1 and "DRIFT wellforge-plugin/config/workflows/compiled/mvp.plan.json" in r.stdout
                   and f"DRIFT {golden_rel}" in r.stdout, r.stdout[:300])
        check("sync repairs it", (run(sys.executable, SYNC, "sync", "--root", tree).returncode, sync_check(tree).returncode), (0, 0))

        edit(tree, "wellforge-plugin/config/workflows/mvp.json",
             lambda t: t.replace('"coverage": "advisory"', '"coverage": "blocking"', 1))
        r = sync_check(tree)
        check_true("raising a full-profile mode alone is refused: the native mvp definition would now weaken it",
                   r.returncode == 2 and "profile-weakens" in (r.stdout + r.stderr), (r.stdout + r.stderr)[-300:])
        edit(tree, "wellforge-plugin/config/workflows/native/mvp.json",
             lambda t: t.replace('"coverage": "advisory"', '"coverage": "blocking"', 1))
        r = sync_check(tree)
        named = [f for f in ("compiled/mvp.plan.json", "golden/mvp.md", "compiled/native/mvp.plan.json", "golden/native/mvp.md",
                             "rigor-tiers/SKILL.md", "quality-gates/SKILL.md")
                 if any(line.startswith("DRIFT") and f in line for line in r.stdout.splitlines())]
        check("a definition mode change (mvp coverage to blocking, both profiles) drifts both plans, both goldens and both tables",
              (r.returncode, len(named)), (1, 6))
    finally:
        shutil.rmtree(tree, ignore_errors=True)



# ── part 3: the definitions against the hooks, the done gate, the schema, the registry, the prose ──

HOOKS = os.path.join(PLUGIN, "hooks", "scripts")
FORGE_STATE = os.path.join(PLUGIN, "scripts", "forge-state.py")
SCHEMA = os.path.join(PLUGIN, "config", "spec-frontmatter.schema.json")
MAIN_LOOP = "main-loop"


def module_from_text(text, path, name):
    mod = types.ModuleType(name)
    mod.__file__ = path
    sys.modules[name] = mod
    exec(compile(text, path, "exec"), mod.__dict__)
    return mod


def forge_state(text=None):
    with open(FORGE_STATE, encoding="utf-8") as fh:
        src = text if text is not None else fh.read()
    return module_from_text(src, FORGE_STATE, "forge_state_under_test")


def tiers_in_order(schema):
    return list(schema["$defs"]["rigor"]["enum"])


# -- the done gate: done_gate() per tier, against every policy -------------------------------------
def gate_inputs():
    return dict(tasks={"present": True, "checked": 3, "total": 3},
                verdicts={"qe": {"verdict": "PASS"}, "security": {"verdict": "PASS"}},
                has_eval_report=True, eval_fm={"verdict": "PASS"},
                drift={"drifted": False},
                eval_stale={"stale": False, "eval_at": "2026-01-02", "code_at": "2026-01-01"})


def _qe_fail(i):
    i["verdicts"]["qe"] = {"verdict": "FAIL"}


def _security_absent(i):
    i["verdicts"]["security"] = {"verdict": None}


def _tasks_missing(i):
    i["tasks"] = {"present": False, "checked": 0, "total": 0}


def _tasks_empty(i):
    i["tasks"] = {"present": True, "checked": 0, "total": 0}


def _eval_missing(i):
    i.update(has_eval_report=False, eval_fm=None, eval_stale=None)


def _eval_fail(i):
    i["eval_fm"] = {"verdict": "FAIL"}


def _eval_stale(i):
    i["eval_stale"] = {"stale": True, "eval_at": "2026-01-01", "code_at": "2026-01-02"}


def _drift(i):
    i["drift"] = {"drifted": True, "reason": "spec.md is newer than tasks.md"}


# One input that violates exactly one GATE_CONDITIONS row.
VIOLATIONS = {
    "tasks.md exists": _tasks_missing,
    "every task checked": lambda i: i["tasks"].update(checked=1),
    "tasks.md has >0 tasks": _tasks_empty,
    "verdicts.qe == PASS": _qe_fail,
    "verdicts.security == PASS": _security_absent,
    "eval-report.md exists": _eval_missing,
    "eval-report.md verdict PASS": _eval_fail,
    "eval is not stale": _eval_stale,
    "no drift": _drift,
    "no open pending decision": lambda i: i.update(sched={"gate": ["open pending decision Q1 — answer it"]}),
    "completes-after satisfied": lambda i: i.update(sched={"gate": ["T2 is checked but its completes-after T3 is not"]}),
}


# The native profile's rows (WF-024 US-6) are decided by native_done_gate(), not done_gate(): one
# input per row that violates exactly it. Evidence freshness is stubbed here (native-gate.test.py
# proves it on real repositories); this suite proves every row is enforced and none is extra.
NATIVE_MANDATORY = ["lint", "tests"]


def native_inputs():
    assessment = {"effective": "standard", "reasons": [], "footprint": ["api/**"], "footprint_assessed": True,
                  "diff": {"outside": [], "assessed": True}, "authorization": {"changed": []},
                  "acs": ["AC-1"], "security_surface": False, "policy": "risk-v2"}
    run = {"producer": "native-gate", "run_id": "r1", "finished": "2026-01-01T00:00:00Z",
           "verdicts": {"review": "PASS"}, "evidence": {"review": {"context": "agent-1"}},
           "review": {"acs": {"AC-1": "t.ts:1"}, "implementer": "main-loop"},
           "native": {"checks": {c: {"result": "pass", "evidence": {}} for c in NATIVE_MANDATORY}}}
    return assessment, [run]


NATIVE_VIOLATIONS = {
    "risk is low or standard": lambda a, r: a.update(effective="critical"),
    "footprint declared": lambda a, r: a.update(footprint=[]),
    "diff within footprint": lambda a, r: a["diff"].update(outside=["db/x.sql"]),
    "authorization unchanged": lambda a, r: a["authorization"].update(changed=["risk: 'standard' -> 'low'"]),
    "acceptance criteria present": lambda a, r: a.update(acs=[]),
    "verdicts.review == PASS": lambda a, r: r[0]["verdicts"].update(review="FAIL"),
    "mandatory checks PASS": lambda a, r: r[0]["native"]["checks"]["tests"].update(result="blocked"),
}


def native_gate_problems(fs):
    probs = []
    conds = {c for c, applies, _why in fs.GATE_CONDITIONS if applies == "native"}
    for c in sorted(conds - set(NATIVE_VIOLATIONS)):
        probs.append(f"native GATE_CONDITIONS row {c!r} has no violation in this suite: add one")
    for c in sorted(set(NATIVE_VIOLATIONS) - conds):
        probs.append(f"the suite violates {c!r}, which is not a native GATE_CONDITIONS row")
    saved = fs.evidence_applies, fs.check_record_holds
    fs.evidence_applies = lambda *a, **k: {"applies": True, "reason": "stub", "changed_inputs": []}
    fs.check_record_holds = lambda *a, **k: (True, "stub")
    try:
        obligations = {"mandatory": NATIVE_MANDATORY, "modes": {c: "blocking" for c in NATIVE_MANDATORY}}
        a, r = native_inputs()
        ok = fs.native_done_gate("mvp", a, r, "specs/x", ".", {"version": "evidence-v1"}, obligations)
        if ok["outcome"] != "accepted":
            probs.append(f"native_done_gate() fails an all-PASS native feature: {ok['failing']}")
        for cond, apply in NATIVE_VIOLATIONS.items():
            a, r = native_inputs()
            apply(a, r)
            got = fs.native_done_gate("mvp", a, r, "specs/x", ".", {"version": "evidence-v1"}, obligations)
            if got["passes"] is not False or got["outcome"] == "accepted":
                probs.append(f"native: violating {cond!r} does not fail native_done_gate()")
    finally:
        fs.evidence_applies, fs.check_record_holds = saved
    return probs


def gate_problems(fs, defs, catalogue, plans):
    """Where the definitions, the compiled plans and forge-state's done_gate() disagree."""
    probs = native_gate_problems(fs)
    conds = {c: applies for c, applies, _why in fs.GATE_CONDITIONS if applies != "native"}
    for missing in sorted(set(conds) - set(VIOLATIONS)):
        probs.append(f"GATE_CONDITIONS row {missing!r} has no violation in this suite: add one")
    for tier, d in defs.items():
        machine = d["done_gate"]["machine_checked"]
        kind = "spike" if tier == "spike" else "feature"
        ok = fs.done_gate(kind, tier, **gate_inputs())
        if not machine:
            if ok["passes"] is not None:
                probs.append(f"{tier}: the definition says the gate is not machine-checked but done_gate() returns passes={ok['passes']!r}")
            continue
        if ok["passes"] is not True:
            probs.append(f"{tier}: done_gate() fails an all-PASS feature: {ok['failing']}")
        failing_conditions = set()
        for cond, apply in VIOLATIONS.items():
            if cond not in conds:
                continue
            i = gate_inputs()
            apply(i)
            got = fs.done_gate(kind, tier, **i)["passes"] is False
            want = conds[cond] in ("every tier", tier)
            if got != want:
                probs.append(f"{tier}: violating {cond!r} makes done_gate() {'fail' if got else 'pass'} but GATE_CONDITIONS says it applies at {conds[cond]!r}")
            if got:
                failing_conditions.add(cond)
        plan = plans[tier]["done_gate"]
        if sorted(c["condition"] for c in plan["conditions"]) != sorted(failing_conditions):
            probs.append(f"{tier}: the compiled plan's done-gate conditions {sorted(c['condition'] for c in plan['conditions'])} "
                         f"differ from what done_gate() enforces {sorted(failing_conditions)}")
        # Each verdict's policy against behaviour: blocking <=> a non-PASS fails the gate; ignored <=> it passes.
        for v in d["verifications"]:
            if v["kind"] != "verdict":
                continue
            mode = d["policy"][v["id"]]
            cond = v["done_condition"]
            enforced = cond in failing_conditions
            if mode == "blocking" and not enforced:
                probs.append(f"{tier}: verdict {v['id']} is blocking but done_gate() does not fail on {cond!r}")
            if mode == "ignored" and enforced:
                probs.append(f"{tier}: verdict {v['id']} is ignored but done_gate() fails on {cond!r}")
            if mode == "advisory" and enforced:
                probs.append(f"{tier}: verdict {v['id']} is advisory but done_gate() fails on {cond!r}")
        # A condition done_gate() enforces for a verdict the definition does not model is an unmodelled block.
        modelled = {v["done_condition"] for v in d["verifications"] if v["kind"] == "verdict"}
        for cond in ("verdicts.qe == PASS", "verdicts.security == PASS", "eval-report.md verdict PASS"):
            if cond in failing_conditions and cond not in modelled:
                probs.append(f"{tier}: done_gate() enforces {cond!r} but the definition has no verdict for it")
        for v in d["verifications"]:
            if v["kind"] == "verdict" and v["done_condition"] not in conds:
                probs.append(f"{tier}: verdict {v['id']} names the done condition {v['done_condition']!r}, which GATE_CONDITIONS does not have")
    return probs


# -- post-spec-guard: the task-creation gate and raise-only rigor ---------------------------------
def guard_project():
    """A throwaway git project with an empty specs/001-x; returns its path."""
    repo = tempfile.mkdtemp(prefix="wf-guard-")
    for cmd in (["git", "init", "-q", "-b", "main"], ["git", "config", "user.email", "t@t"],
                ["git", "config", "user.name", "T"], ["git", "config", "commit.gpgsign", "false"]):
        subprocess.run(cmd, cwd=repo, capture_output=True, check=True)
    os.makedirs(os.path.join(repo, "specs", "001-x"))
    os.makedirs(os.path.join(repo, ".forge"))
    return repo


def write_artifact(repo, name, status, rigor=None):
    lines = ["---", "id: 001", "slug: x", f"status: {status}"] + ([f"rigor: {rigor}"] if rigor else []) + ["---", "", "# X", ""]
    with open(os.path.join(repo, "specs", "001-x", name), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def run_guard(hook_dir, repo, rel):
    payload = json.dumps({"tool_input": {"file_path": os.path.join(repo, rel)}})
    env = dict(os.environ, CLAUDE_PROJECT_DIR=repo)
    for k in ("CI", "WELLFORGE_UNATTENDED", "WELLFORGE_ALLOW_DEGRADED"):
        env.pop(k, None)
    return subprocess.run(["bash", os.path.join(hook_dir, "post-spec-guard.sh")], input=payload, capture_output=True,
                          text=True, env=env, cwd=repo).returncode


def tasks_gate(d):
    """(artifact, status the gate sets) the `tasks` stage waits behind, or None when it has no tasks stage."""
    tasks = next((s for s in d["stages"] if s["id"] == "tasks"), None)
    if tasks is None:
        return None
    gates = {g["id"]: g for g in d["human_gates"]}
    behind = [gates[n] for n in tasks["needs"] if n in gates]
    if not behind:
        return None
    return behind[-1]["artifact"], behind[-1]["sets"]["status"]


def guard_problems(hook_dir, defs, schema):
    probs = []
    order = tiers_in_order(schema)
    for tier, d in defs.items():
        gate = tasks_gate(d)
        cases = []   # (spec status, plan status, expected exit, label)
        if tier == "spike":
            cases = [(None, None, 2, "a spike refuses a new tasks.md")]
            if gate is not None:
                probs.append("spike: the definition has a tasks stage behind a human gate, but post-spec-guard refuses tasks.md at spike")
        elif gate is None:
            probs.append(f"{tier}: no tasks stage behind a human gate; post-spec-guard gates tasks.md creation on an approved upstream")
            continue
        else:
            artifact, status = gate
            if artifact == "spec.md":
                cases = [("draft", None, 2, "spec draft refuses"), (status, None, 0, f"spec {status} allows")]
            elif artifact == "plan.md":
                cases = [("approved", "draft", 2, "plan draft (spec approved) refuses"), ("approved", status, 0, f"plan {status} allows")]
            else:
                probs.append(f"{tier}: the gate before tasks approves {artifact}, which post-spec-guard does not read")
                continue
        for spec_status, plan_status, want, label in cases:
            repo = guard_project()
            try:
                write_artifact(repo, "spec.md", spec_status or "draft", tier)
                if plan_status:
                    write_artifact(repo, "plan.md", plan_status)
                with open(os.path.join(repo, "specs", "001-x", "tasks.md"), "w", encoding="utf-8") as fh:
                    fh.write("---\nspec: 001\n---\n\n- [ ] T1: x\n")
                got = run_guard(hook_dir, repo, "specs/001-x/tasks.md")
                if got != want:
                    probs.append(f"{tier}: {label}: post-spec-guard exited {got}, the definition implies {want}")
            finally:
                shutil.rmtree(repo, ignore_errors=True)
    # Raise-only rigor: for each pair a < b in enum order, b -> a is refused and a -> b allowed.
    for ia, a in enumerate(order):
        for b in order[ia + 1:]:
            for old, new, want in ((b, a, 2), (a, b, 0)):
                repo = guard_project()
                try:
                    write_artifact(repo, "spec.md", "approved", old)
                    subprocess.run(["git", "add", "-A"], cwd=repo, capture_output=True)
                    subprocess.run(["git", "commit", "-qm", "fixture"], cwd=repo, capture_output=True)
                    write_artifact(repo, "spec.md", "approved", new)
                    got = run_guard(hook_dir, repo, "specs/001-x/spec.md")
                    if got != want:
                        probs.append(f"rigor {old} -> {new}: post-spec-guard exited {got}; raise-only wants {want}")
                finally:
                    shutil.rmtree(repo, ignore_errors=True)
    # The definitions' own graduation chain is the guard's order.
    for tier, d in defs.items():
        i = order.index(tier)
        grad = d["graduation"]["to"] if d.get("graduation") else None
        want = order[i + 1] if i + 1 < len(order) else None
        if grad != want:
            probs.append(f"{tier}: graduates to {grad!r}, the tier order says {want!r}")
    return probs


def hook_copy(mutate):
    """A copy of hooks/scripts with post-spec-guard.sh edited by `mutate` (it sources lib/ beside it)."""
    tmp = tempfile.mkdtemp(prefix="wf-hook-")
    dst = os.path.join(tmp, "scripts")
    shutil.copytree(HOOKS, dst, ignore=shutil.ignore_patterns("tests", "__pycache__"))
    path = os.path.join(dst, "post-spec-guard.sh")
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    new = mutate(text)
    assert new != text, "the hook mutation changed nothing"
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(new)
    return tmp, dst


# -- schema enums, the registry, the human gate counts, the limits --------------------------------
def enum_problems(defs, catalogue, schema):
    probs = []
    order = tiers_in_order(schema)
    if sorted(d["tier"] for d in defs.values()) != sorted(order):
        probs.append(f"the definitions' tiers {sorted(d['tier'] for d in defs.values())} differ from the schema's rigor enum {order}")
    statuses = set(schema["$defs"]["status"]["enum"])
    used = set()
    for d in defs.values():
        for s in d["stages"]:
            if "sets" in s:
                used.add(s["sets"]["status"])
        for g in d["human_gates"]:
            used.add(g["sets"]["status"])
    exits = {e["status"] for e in catalogue["lifecycle_exits"]}
    if used - statuses:
        probs.append(f"the definitions set statuses {sorted(used - statuses)} the schema does not define")
    if (used | exits) != statuses:
        probs.append(f"statuses set by the definitions plus lifecycle exits {sorted(used | exits)} differ from the schema's status enum {sorted(statuses)}")
    return probs


def commands_of(defs, catalogue):
    out = set()
    for d in defs.values():
        out |= set(d["entry_commands"])
        out |= {s["command"] for s in d["stages"]}
        out.add(d["done_gate"]["command"])
        if d.get("graduation"):
            out.add(d["graduation"]["command"])
    out |= {e["command"] for e in catalogue["lifecycle_exits"]}
    return out


def roles_of(defs):
    return {r for d in defs.values() for s in d["stages"] for r in s["roles"]}


def registry_problems(defs, catalogue, agents, commands, validator_agents, profile_defs=()):
    """`profile_defs`: the non-default profiles' definitions (WF-024). An agent only such a profile
    uses (the native profile's reviewer) is part of the team; one no definition uses is not."""
    probs = []
    for c in sorted(commands_of(defs, catalogue) - set(commands)):
        probs.append(f"a definition names the command {c!r}, which canonical.commands() does not list")
    for r in sorted(roles_of(defs) - set(agents) - {MAIN_LOOP}):
        probs.append(f"a definition names the role {r!r}, which canonical.agents() does not list")
    prod = next(d for d in defs.values() if d["tier"] == "production")
    for a in sorted(set(agents) - {r for s in prod["stages"] for r in s["roles"]}
                    - {r for d in profile_defs for s in d["stages"] for r in s["roles"]}):
        probs.append(f"the agent {a!r} is in canonical.agents() but neither the production pipeline (the full team) "
                     "nor a profile definition uses it")
    if sorted(validator_agents) != sorted(agents):
        probs.append(f"the validator's agent list {sorted(validator_agents)} differs from canonical.agents() {sorted(agents)}")
    return probs


def gate_count_problems(defs, catalogue, texts):
    """The human gate counts against the prose that states them. `texts` maps a repo-relative path to text."""
    probs = []
    by_tier = {d["tier"]: d for d in defs.values()}
    canon = catalogue["tier_human_gates"]   # the canonical per-tier gates; workflow.py rejects a tier that omits one
    for tier, d in by_tier.items():
        have = [{"id": g["id"], "artifact": g["artifact"]} for g in d["human_gates"]]
        if have != canon.get(tier):
            probs.append(f"the {tier} definition has human gates {have}, catalogue.json tier_human_gates says {canon.get(tier)}")

    def section(text, heading):
        m = re.search(rf"^## {re.escape(heading)}\b.*?(?=^## |\Z)", text, re.M | re.S)
        return m.group(0) if m else None

    orch = texts["wellforge-plugin/commands/orchestrate.md"]
    for heading, tier_gates in (("Pipeline: feature", len(canon["production"])),
                                ("Pipeline: mvp", len(canon["mvp"]))):
        sec = section(orch, heading)
        if sec is None:
            probs.append(f"orchestrate.md has no '## {heading}' section")
            continue
        n = len(re.findall(r"\*\*HUMAN GATE", sec))
        if n != tier_gates:
            probs.append(f"orchestrate.md '{heading}' has {n} HUMAN GATE markers, the definition has {tier_gates}")
    for gt in catalogue["goal_types"]:
        if gt["id"] == "feature":
            continue   # the base pipeline: its two gates are the production tier's, counted above
        want = len(gt["extra_human_gates"])
        sec = section(orch, f"Pipeline: {gt['id']}")
        if sec is None:
            if want:
                probs.append(f"orchestrate.md has no '## Pipeline: {gt['id']}' section, but the catalogue gives it {want} extra human gate(s)")
            continue
        n = len(re.findall(r"\*\*HUMAN GATE", sec))
        if n != want:
            probs.append(f"orchestrate.md 'Pipeline: {gt['id']}' has {n} HUMAN GATE markers, the catalogue records {want} extra gate(s)")
    spike_gates = len(canon["spike"])
    spike = texts["wellforge-plugin/commands/spike.md"]
    if spike_gates == 0 and "No human approval gate" not in spike:
        probs.append("the spike definition has no human gate, but spike.md does not say 'No human approval gate'")
    if spike_gates != 0:
        probs.append(f"the spike definition has {spike_gates} human gate(s); spike.md says it has none")
    prod = len(canon["production"])
    words = {1: "one", 2: "two", 3: "three"}
    if f"{prod} approval gates" not in texts["wellforge-plugin/skills/rigor-tiers/SKILL.md"]:
        probs.append(f"rigor-tiers does not say '{prod} approval gates' (the production definition has {prod})")
    if f"{words.get(prod)} human approval gates" not in texts["wellforge-plugin/skills/spec-driven/SKILL.md"]:
        probs.append(f"spec-driven does not say '{words.get(prod)} human approval gates' (the production definition has {prod})")
    return probs


def limit_problems(defs, catalogue, rigor_text):
    probs = []
    lim = catalogue["limits"]
    m = re.search(r"\*\*Maximum (\d+) fix rounds\*\*", rigor_text)
    if not m or int(m.group(1)) != lim["fix_round_cap_max"]:
        probs.append(f"rigor-tiers says 'Maximum {m.group(1) if m else '?'} fix rounds'; the catalogue's fix_round_cap_max is {lim['fix_round_cap_max']}")
    m = re.search(r"(\d+)-attempts-on-one-symptom", rigor_text)
    if not m or int(m.group(1)) != lim["debug_attempt_limit_max"]:
        probs.append(f"rigor-tiers says '{m.group(1) if m else '?'}-attempts-on-one-symptom'; the catalogue's debug_attempt_limit_max is {lim['debug_attempt_limit_max']}")
    one = {1: "**one** further round"}
    if one.get(lim["rounds_per_extension_max"], "?") not in re.sub(r"\s+", " ", rigor_text):
        probs.append(f"rigor-tiers does not say a grant is '**one** further round' (rounds_per_extension_max {lim['rounds_per_extension_max']})")
    for d in defs.values():
        r = d["retry"]
        if r["debug_attempt_limit"] != lim["debug_attempt_limit_max"]:
            probs.append(f"{d['tier']}: debug_attempt_limit {r['debug_attempt_limit']} differs from the prose's {lim['debug_attempt_limit_max']}")
        if d["tier"] != "spike" and r["fix_round_cap"] != lim["fix_round_cap_max"]:
            probs.append(f"{d['tier']}: fix_round_cap {r['fix_round_cap']} differs from the prose's {lim['fix_round_cap_max']}")
        if r.get("extension") and r["extension"]["rounds_per_grant"] != lim["rounds_per_extension_max"]:
            probs.append(f"{d['tier']}: an extension grants {r['extension']['rounds_per_grant']} round(s), the prose says {lim['rounds_per_extension_max']}")
    return probs


# Policy amendment, operator-approved 2026-12-11 ("option A", WF-006 US-6 as amended; WF-009 plan A5): exactly ONE plugin script may
# read a compiled plan - the WF-009 run-request pipeline, which binds a run to a plan and builds its tasks from it. The exemption is
# an exact relative path (never a directory or a package: every other forgesched module, and every other script, stays flagged) and
# it is read-only: `plan_write_problems` below re-checks the exempted file on every run, so a write to a plan, or a reach for the
# code that writes one (workflow.py), makes the exemption itself a violation. Validation stays where it is: the store's create_run
# validates the plan (schema, plan_sha256 integrity, immutable plan identity) with workflow.py's own validators; nothing here, and
# nothing in request.py, restates it.
READ_ONLY_PLAN_CONSUMERS = frozenset({"scripts/forgesched/request.py"})

# what names a compiled plan inside a call that can write: the plans directory, the plan path, a plan file name
_PLAN_REF = re.compile(r"COMPILED_DIR|_plan_path|\bplan_path\b|(?<![.\w])path\b|\.plan\.json|compiled")
_WRITE_CALLS = {"replace", "rename", "remove", "unlink", "truncate", "chmod", "chown", "utime", "link", "symlink", "rmtree", "copy",
                "copy2", "copyfile", "copytree", "move", "write_text", "write_bytes", "open", "fdopen", "rmdir", "removedirs"}
# `plan_bytes(` is workflow.py's plan serializer, called; the store's `create_run(plan_bytes=...)` keyword is not a writer of a
# compiled plan (it persists the snapshot request.py read, WF-009 D1 / B-1), so only a call is the writer reference
_PLAN_WRITER_REF = re.compile(r"\bworkflow\.py\b|\bcompile_tier\b|\bplan_bytes\s*\(|\bimport workflow\b|\bfrom workflow\b")


def plan_write_problems(rel, text):
    """The read-only half of the exemption: `text` (the exempted file's source) must neither write or alter anything that names a
    compiled plan nor reach the code that writes one. Static, conservative: a mode it cannot read counts as a write."""
    try:
        tree = ast.parse(text)
    except SyntaxError as e:
        return [f"{rel}: a read-only plan consumer must parse ({e.msg})"]
    probs = []
    if _PLAN_WRITER_REF.search(text):
        probs.append(f"{rel}: a read-only plan consumer reaches workflow.py's plan writer")
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
        if name not in _WRITE_CALLS:
            continue
        seg = ast.get_source_segment(text, node) or ""
        if name in ("open", "fdopen"):
            mode = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "mode"), None)
            if mode is None and name == "open" and isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "os":
                writes = True                                    # os.open takes flags: judged by the plan reference alone
            elif mode is None:
                writes = False                                   # no mode: read
            elif isinstance(mode, ast.Constant) and isinstance(mode.value, str):
                writes = any(c in mode.value for c in "wax+")
            else:
                writes = True                                    # a mode it cannot read is a write
            if not writes:
                continue
        if _PLAN_REF.search(seg):
            probs.append(f"{rel}: a read-only plan consumer writes or alters a path that may be a compiled plan: {seg[:80]}")
    return probs


def run_time_problems(plugin_texts):
    """AC-4.1 and AC-6.6: no command, agent, hook or skill reads the definitions or a compiled plan - except the one read-only
    consumer the operator approved on 2026-12-11 (READ_ONLY_PLAN_CONSUMERS), itself checked never to write a plan.
    `plugin_texts` maps a plugin-relative path to its text."""
    probs = []
    for rel, text in sorted(plugin_texts.items()):
        if rel in READ_ONLY_PLAN_CONSUMERS:
            probs.extend(plan_write_problems(rel, text))
            continue
        top = rel.split("/")[0]
        if top in ("commands", "agents", "hooks") and re.search(r"\bworkflow\.py\b|compiled/|\.plan\.json|config/workflows", text):
            probs.append(f"{rel}: a {top[:-1] if top.endswith('s') else top} refers to workflow.py, the definitions or a compiled plan; commands keep running from their prose")
        if top == "skills" and re.search(r"compiled/|\.plan\.json", text):
            probs.append(f"{rel}: a skill refers to a compiled plan; nothing in prose may depend on one")
        if top == "scripts" and not rel.startswith("scripts/tests/") and rel != "scripts/workflow.py" and re.search(r"compiled/|\.plan\.json", text):
            probs.append(f"{rel}: a plugin script refers to a compiled plan; only workflow.py writes one")
    return probs


def plugin_texts(overlay=None):
    out = {}
    for top in ("commands", "agents", "hooks", "skills", "scripts"):
        for d, _dirs, files in os.walk(os.path.join(PLUGIN, top)):
            for f in files:
                if f.endswith((".md", ".py", ".sh", ".json", ".yml", ".js")):
                    path = os.path.join(d, f)
                    rel = os.path.relpath(path, PLUGIN)
                    try:
                        with open(path, encoding="utf-8") as fh:
                            out[rel] = fh.read()
                    except UnicodeDecodeError:
                        continue
    out.update(overlay or {})
    return out


def shipping_problems(repo, defs, scripts=None, configs=None):
    """What the adapters must ship exists in the plugin and, when the lists are given, is in them."""
    probs = []
    must = ["wellforge-plugin/scripts/workflow.py", "wellforge-plugin/scripts/schema_subset.py",
            "wellforge-plugin/config/workflows/catalogue.json",
            "wellforge-plugin/config/workflows/workflow-0.1.schema.json",
            "wellforge-plugin/config/workflows/plan-0.1.schema.json"]
    for d in defs.values():
        must.append(f"wellforge-plugin/config/workflows/{d['tier']}.json")
        must.append(f"wellforge-plugin/config/workflows/compiled/{d['tier']}.plan.json")
    for rel in must:
        if not repo.exists(rel):
            probs.append(f"{rel}: the adapters must ship this file (T12) and it does not exist")
        pre, _, name = rel.partition("wellforge-plugin/")[2].partition("/")
        if scripts is not None and pre == "scripts" and name not in scripts:
            probs.append(f"{rel}: adapters/deterministic.py SCRIPTS does not list '{name}'")
        if configs is not None and pre == "config" and name not in configs:
            probs.append(f"{rel}: adapters/deterministic.py CONFIGS does not list '{name}'")
    return probs


def harness_independence_problems(workflow_text, schemas):
    probs = []
    tree = ast.parse(workflow_text)
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        for n in names:
            if n.split(".")[0] in ("adapters", "wellforge_harness"):
                probs.append(f"workflow.py imports {n}: the workflow schema is independent of any harness")
    if re.search(r"adapters/contract|adapters/runtime", workflow_text):
        probs.append("workflow.py refers to adapters/contract or adapters/runtime")
    for name, doc in schemas.items():
        for ref in re.findall(r'"\$ref"\s*:\s*"([^"]*)"', json.dumps(doc)):
            if not ref.startswith("#"):
                probs.append(f"{name}: an external $ref {ref!r}")
    return probs


def compat_tests():
    repo = Repo()
    defs_by_tier, catalogue = load_definitions(repo)
    plans = {t: load_json(os.path.join(DEFS, "compiled", f"{t}.plan.json")) for t in TIERS}
    schema = load_json(SCHEMA)
    fs = forge_state()

    # ── the done gate ──
    check("the definitions, the compiled plans and done_gate() agree on every tier and verdict policy",
          gate_problems(fs, defs_by_tier, catalogue, plans), [])
    check_true("every tier is machine-checked except spike",
               {t: d["done_gate"]["machine_checked"] for t, d in defs_by_tier.items()} == {"spike": False, "mvp": True, "production": True})
    check_true("spike's done_gate() returns passes=None (never a false PASS)",
               fs.done_gate("spike", "spike", **gate_inputs())["passes"] is None)
    check("mvp: a FAIL security verdict does not fail the gate (K7 option A), a FAIL qe verdict does",
          (fs.done_gate("feature", "mvp", **{**gate_inputs(), "verdicts": {"qe": {"verdict": "PASS"}, "security": {"verdict": "FAIL"}}})["passes"],
           fs.done_gate("feature", "mvp", **{**gate_inputs(), "verdicts": {"qe": {"verdict": "FAIL"}, "security": {"verdict": "PASS"}}})["passes"]),
          (True, False))
    # K6, option A: the official eval's task precondition exempts only the identified closing task; the
    # done gate (this function, per tier) exempts nothing. The definition and its compiled plan say so.
    _eng = [{"id": f"T{n}", "title": f"build {n}", "checked": True, "refs": "AC-1", "touch": "`src/a.py`"} for n in (1, 2)]
    _close = {"id": "T3", "title": "All gates green, spec status \u2192 done", "checked": False, "refs": "all ACs",
              "touch": "`specs/001-x/*`"}
    _st = fs.official_eval_state(_eng + [_close], 3, 2, "specs/001-x")
    check("K6: every engineering task done + the closing task open -> the official eval may run, the done gate refuses (every tier it checks)",
          (_st["official_eval_ready"], _st["closing_status"],
           [fs.done_gate("feature", t, **{**gate_inputs(), "tasks": {"present": True, "checked": 2, "total": 3}})["passes"]
            for t in ("mvp", "production")]),
          (True, "single", [False, False]))
    check("K6: the same list with the closing task off its spec dir exempts nothing",
          fs.official_eval_state(_eng + [{**_close, "touch": "`src/x.py`"}], 3, 2, "specs/001-x")["official_eval_ready"], False)
    pre = {p["condition"]: p for p in next(s for s in plans["production"]["steps"] if s["id"] == "evaluate")["preconditions"]}
    check("K6: the compiled production plan exempts the closing task from 'every task checked' only",
          (pre["every task checked"].get("except"), "except" in pre["tasks.md has >0 tasks"]), ("closing-task", False))
    # mutated copies of each source
    with open(FORGE_STATE, encoding="utf-8") as fh:
        fs_text = fh.read()
    fails("done_gate() also gating mvp on the security verdict is reported",
          gate_problems(forge_state(fs_text.replace('if tier == "production":\n        # Every production batch', 'if tier in ("production", "mvp"):\n        # Every production batch', 1)),
                        defs_by_tier, catalogue, plans), "mvp")
    fails("a GATE_CONDITIONS row moved to another tier is reported",
          gate_problems(forge_state(fs_text.replace('("verdicts.qe == PASS",        "every tier"', '("verdicts.qe == PASS",        "production"', 1)),
                        defs_by_tier, catalogue, plans), "verdicts.qe == PASS")
    mutated = copy.deepcopy(defs_by_tier)
    mutated["mvp"]["policy"]["security"] = "blocking"
    fails("mvp security made blocking in a definition is reported",
          gate_problems(fs, mutated, catalogue, plans), "security is blocking but done_gate() does not fail")
    mutated = copy.deepcopy(defs_by_tier)
    mutated["production"]["policy"]["security"] = "ignored"
    fails("production security made ignored in a definition is reported",
          gate_problems(fs, mutated, catalogue, plans), "security is ignored but done_gate() fails")
    mutated = copy.deepcopy(defs_by_tier)
    mutated["mvp"]["done_gate"]["machine_checked"] = False
    fails("mvp declared not machine-checked is reported", gate_problems(fs, mutated, catalogue, plans), "not machine-checked")
    mutated = copy.deepcopy(plans)
    mutated["mvp"]["done_gate"]["conditions"].pop()
    fails("a compiled plan that drops a condition the gate enforces is reported", gate_problems(fs, defs_by_tier, catalogue, mutated), "compiled plan")
    fails("a GATE_CONDITIONS row this suite has no violation for is reported",
          gate_problems(forge_state(fs_text.replace('    ("no drift",', '    ("brand new condition", "every tier", "x"),\n    ("no drift",', 1)),
                        defs_by_tier, catalogue, plans), "brand new condition")

    # ── post-spec-guard ──
    check("post-spec-guard agrees on the task-creation gate of every tier and on raise-only rigor",
          guard_problems(HOOKS, defs_by_tier, schema), [])
    tmp, hook = hook_copy(lambda t: t.replace('upstream_ok "$ST" ||', 'true ||', 1))
    try:
        fails("a guard that lets mvp create tasks.md on a draft spec is reported",
              guard_problems(hook, defs_by_tier, schema), "mvp: spec draft refuses")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    tmp, hook = hook_copy(lambda t: t.replace('spike) echo 1 ;; mvp) echo 2 ;;', 'spike) echo 2 ;; mvp) echo 1 ;;', 1))
    try:
        fails("a guard whose tier ranks are swapped is reported by the raise-only pairs",
              guard_problems(hook, defs_by_tier, schema), "post-spec-guard exited")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    mutated = copy.deepcopy(defs_by_tier)
    mutated["mvp"]["stages"][next(i for i, s in enumerate(mutated["mvp"]["stages"]) if s["id"] == "tasks")]["needs"] = []
    fails("an mvp tasks stage with no human gate before it is reported",
          guard_problems(HOOKS, mutated, schema), "no tasks stage behind a human gate")
    mutated = copy.deepcopy(defs_by_tier)
    mutated["production"]["graduation"] = {"to": "spike", "command": "promote"}
    fails("a graduation that lowers rigor is reported", guard_problems(HOOKS, mutated, schema), "graduates to")

    # ── the schema enums ──
    check("the tier set and status set agree with the frontmatter schema", enum_problems(defs_by_tier, catalogue, schema), [])
    mutated = copy.deepcopy(schema)
    mutated["$defs"]["rigor"]["enum"].append("hardened")
    fails("a tier added to the schema's rigor enum is reported", enum_problems(defs_by_tier, catalogue, mutated), "rigor enum")
    mutated = copy.deepcopy(schema)
    mutated["$defs"]["status"]["enum"].append("paused")
    fails("a status added to the schema is reported", enum_problems(defs_by_tier, catalogue, mutated), "status enum")
    mutated = copy.deepcopy(catalogue)
    mutated["lifecycle_exits"] = mutated["lifecycle_exits"][:1]
    fails("a lifecycle exit dropped from the catalogue is reported", enum_problems(defs_by_tier, mutated, schema), "status enum")

    # ── the registry ──
    sys.path.insert(0, ROOT)
    try:
        from adapters import canonical
    finally:
        sys.path.pop(0)
    agents, commands = canonical.agents(PLUGIN), canonical.commands(PLUGIN)
    spec = importlib.util.spec_from_file_location("workflow_for_compat", os.path.join(PLUGIN, "scripts", "workflow.py"))
    wf = importlib.util.module_from_spec(spec)
    sys.modules["workflow_for_compat"] = wf
    spec.loader.exec_module(wf)
    validator_agents = list(wf.load_sources(PLUGIN).agents)
    native_defs = [load_json(os.path.join(PLUGIN, "config", "workflows", "native", f"{t}.json")) for t in ("mvp", "production")]
    check("the definitions' roles and commands are in canonical.agents()/commands() and production uses the whole team",
          registry_problems(defs_by_tier, catalogue, agents, commands, validator_agents, native_defs), [])
    fails("an agent only a profile uses is reported once that profile no longer uses it",
          registry_problems(defs_by_tier, catalogue, agents, commands, validator_agents), "'reviewer'")
    check("the plugin has 12 agents (11 + the native profile's reviewer; rigor-tiers' '7 agents' is a recorded, "
          "out-of-scope finding)", len(agents), 12)
    fails("a command that does not exist is reported",
          registry_problems(defs_by_tier, catalogue, agents, [c for c in commands if c != "promote"], validator_agents), "'promote'")
    fails("a role that is not an agent is reported",
          registry_problems(defs_by_tier, catalogue, [a for a in agents if a != "scout"], commands, validator_agents), "'scout'")
    fails("an agent the production pipeline never uses is reported",
          registry_problems(defs_by_tier, catalogue, agents + ["probe-agent"], commands, validator_agents + ["probe-agent"]), "probe-agent")
    fails("a validator agent list that differs from canonical.agents() is reported",
          registry_problems(defs_by_tier, catalogue, agents, commands, validator_agents[:-1]), "validator's agent list")
    missing = [c["source"] for c in catalogue["checks"] if not repo.exists(c["source"])]
    check("every catalogue source exists", missing, [])

    # ── the human gate counts ──
    texts = {rel: repo.text(rel) for rel in ("wellforge-plugin/commands/orchestrate.md", "wellforge-plugin/commands/spike.md",
                                              "wellforge-plugin/skills/rigor-tiers/SKILL.md", "wellforge-plugin/skills/spec-driven/SKILL.md")}
    check("the human gate counts agree with orchestrate, spike, rigor-tiers and spec-driven; goal types add one each",
          gate_count_problems(defs_by_tier, catalogue, texts), [])
    orch = "wellforge-plugin/commands/orchestrate.md"
    fails("a HUMAN GATE added to orchestrate's mvp pipeline is reported",
          gate_count_problems(defs_by_tier, catalogue, {**texts, orch: texts[orch].replace("**HUMAN GATE (the only one)**", "**HUMAN GATE (the only one)** **HUMAN GATE**", 1)}),
          "'Pipeline: mvp' has 2")
    fails("a HUMAN GATE removed from orchestrate's production pipeline is reported",
          gate_count_problems(defs_by_tier, catalogue, {**texts, orch: texts[orch].replace("**HUMAN GATE 2**", "gate 2", 1)}), "'Pipeline: feature' has 1")
    fails("a refactor pipeline with no HUMAN GATE is reported",
          gate_count_problems(defs_by_tier, catalogue, {**texts, orch: texts[orch].replace("**HUMAN GATE** on it", "on it", 1)}), "'Pipeline: refactor' has 0")
    fails("spike.md losing its 'No human approval gate' is reported",
          gate_count_problems(defs_by_tier, catalogue, {**texts, "wellforge-plugin/commands/spike.md": texts["wellforge-plugin/commands/spike.md"].replace("No human approval gate", "A human approval gate")}),
          "No human approval gate")
    fails("rigor-tiers saying 3 approval gates is reported",
          gate_count_problems(defs_by_tier, catalogue, {**texts, "wellforge-plugin/skills/rigor-tiers/SKILL.md": texts["wellforge-plugin/skills/rigor-tiers/SKILL.md"].replace("2 approval gates", "3 approval gates")}),
          "2 approval gates")
    mutated = copy.deepcopy(defs_by_tier)
    mutated["mvp"]["human_gates"].append(dict(mutated["production"]["human_gates"][1]))
    fails("a second mvp human gate in the definition is reported", gate_count_problems(mutated, catalogue, texts), "catalogue.json tier_human_gates says")
    cat_mut = copy.deepcopy(catalogue)
    cat_mut["tier_human_gates"]["mvp"] = []
    fails("a catalogue giving mvp no human gate is reported (prose and definition disagree with it)",
          gate_count_problems(defs_by_tier, cat_mut, texts), "the mvp definition has human gates")
    cat_mut = copy.deepcopy(catalogue)
    cat_mut["tier_human_gates"]["production"] = cat_mut["tier_human_gates"]["production"][:1]
    fails("a catalogue counting one production gate is reported against the prose",
          gate_count_problems(defs_by_tier, cat_mut, texts), "rigor-tiers does not say '1 approval gates'")

    # ── the limits ──
    rigor = texts["wellforge-plugin/skills/rigor-tiers/SKILL.md"]
    check("the fix-round cap, the extension and the debugging limit equal the prose", limit_problems(defs_by_tier, catalogue, rigor), [])
    fails("prose saying 3 fix rounds is reported", limit_problems(defs_by_tier, catalogue, rigor.replace("**Maximum 2 fix rounds**", "**Maximum 3 fix rounds**")), "Maximum 3")
    fails("a production cap of 3 in a definition is reported",
          limit_problems({**{k: v for k, v in defs_by_tier.items()}, "production": {**defs_by_tier["production"], "retry": {**defs_by_tier["production"]["retry"], "fix_round_cap": 3}}}, catalogue, rigor),
          "fix_round_cap 3")

    # ── no run-time dependency, no harness ──
    check("no command, agent, hook or skill reads the definitions or a compiled plan", run_time_problems(plugin_texts()), [])
    fails("a command that invokes workflow.py is reported",
          run_time_problems(plugin_texts({"commands/done.md": "run python3 scripts/workflow.py validate"})), "commands/done.md")
    fails("a hook that reads a compiled plan is reported",
          run_time_problems(plugin_texts({"hooks/scripts/x.sh": "cat config/workflows/compiled/mvp.plan.json"})), "hooks/scripts/x.sh")
    fails("a plugin script that reads a compiled plan is reported",
          run_time_problems(plugin_texts({"scripts/other.py": "open('compiled/mvp.plan.json')"})), "scripts/other.py")
    # the approved read-only consumer (operator, 2026-12-11): exactly request.py, and only while it never writes a plan
    REQ = "scripts/forgesched/request.py"
    req_text = plugin_texts()[REQ]
    check("the exemption names exactly one file, by exact path", sorted(READ_ONLY_PLAN_CONSUMERS), [REQ])
    check("the authorized consumer reads a compiled plan and passes the guard",
          (bool(re.search(r"compiled/|\.plan\.json|COMPILED_DIR", req_text)), run_time_problems({REQ: req_text})), (True, []))
    check("the real request.py has no plan write", plan_write_problems(REQ, req_text), [])
    fails("another forgesched module that reads a compiled plan is reported",
          run_time_problems(plugin_texts({"scripts/forgesched/scheduler.py": "open('compiled/mvp.plan.json', 'rb')"})), "scripts/forgesched/scheduler.py")
    fails("a sibling of the authorized file (same directory, other name) is reported",
          run_time_problems(plugin_texts({"scripts/forgesched/request2.py": "x = '.plan.json'"})), "scripts/forgesched/request2.py")
    fails("the same file name in another directory is reported",
          run_time_problems(plugin_texts({"scripts/other/request.py": "x = 'compiled/mvp.plan.json'"})), "scripts/other/request.py")
    fails("a skill, a hook and a command that read a compiled plan stay reported (the exemption is for scripts)",
          run_time_problems(plugin_texts({"skills/x/SKILL.md": "see compiled/mvp.plan.json"})), "skills/x/SKILL.md")
    fails("request.py opening a plan for writing is reported",
          run_time_problems(plugin_texts({REQ: req_text + "\n\ndef _tamper(path):\n    with open(path, 'wb') as f:\n        f.write(b'{}')\n"})), "writes or alters")
    fails("request.py replacing a file under the plans directory is reported",
          run_time_problems(plugin_texts({REQ: req_text + "\n\ndef _tamper():\n    os.replace('/tmp/x', os.path.join(COMPILED_DIR, 'mvp.plan.json'))\n"})), "writes or alters")
    fails("request.py opening a plan with a mode it cannot read is reported",
          run_time_problems(plugin_texts({REQ: req_text + "\n\ndef _tamper(path, m):\n    open(path, m)\n"})), "writes or alters")
    fails("request.py reaching for workflow.py's plan writer is reported",
          run_time_problems(plugin_texts({REQ: req_text + "\n\n# loads workflow.py and calls compile_tier\n"})), "plan writer")
    fails("request.py calling workflow.py's plan serializer plan_bytes() is reported",
          run_time_problems(plugin_texts({REQ: req_text + "\n\ndef _tamper(wf, plan):\n    return wf.plan_bytes(plan)\n"})), "plan writer")
    check("request.py passing its snapshot to the store as create_run(plan_bytes=...) stays allowed (B-1)",
          plan_write_problems(REQ, "def f(store, raw):\n    return store.create_run(plan_bytes=raw)\n"), [])
    check("request.py writing something that is not a plan (its own temp files) stays allowed",
          plan_write_problems(REQ, "def f(tmp):\n    with open(tmp, 'wb') as fh:\n        fh.write(b'x')\n"), [])
    with open(os.path.join(PLUGIN, "scripts", "workflow.py"), encoding="utf-8") as fh:
        wf_text = fh.read()
    schemas = {n: load_json(os.path.join(DEFS, n)) for n in ("workflow-0.1.schema.json", "plan-0.1.schema.json")}
    check("workflow.py and the schemas are independent of any harness", harness_independence_problems(wf_text, schemas), [])
    fails("workflow.py importing the harness runtime is reported",
          harness_independence_problems("import wellforge_harness.contract\n" + wf_text, schemas), "wellforge_harness")
    fails("an external $ref in a schema is reported",
          harness_independence_problems(wf_text, {"x.json": {"$ref": "https://example.com/s.json"}}), "external $ref")

    # ── shipping (T12 owns the adapter lists; what they must ship has to exist now) ──
    spec_d = importlib.util.spec_from_file_location("deterministic_for_compat", os.path.join(ROOT, "adapters", "deterministic.py"))
    det = importlib.util.module_from_spec(spec_d)
    spec_d.loader.exec_module(det)
    check("every file the adapters must ship exists and is listed in deterministic.SCRIPTS/CONFIGS",
          shipping_problems(repo, defs_by_tier, det.SCRIPTS, det.CONFIGS), [])
    fails("a shipped file missing from deterministic.CONFIGS is reported",
          shipping_problems(repo, defs_by_tier, det.SCRIPTS, tuple(c for c in det.CONFIGS if "compiled/mvp" not in c)),
          "CONFIGS does not list 'workflows/compiled/mvp.plan.json'")
    fails("a shipped script missing from deterministic.SCRIPTS is reported",
          shipping_problems(repo, defs_by_tier, tuple(s for s in det.SCRIPTS if s != "workflow.py"), det.CONFIGS),
          "SCRIPTS does not list 'workflow.py'")
    with tempfile.TemporaryDirectory() as empty:
        fails("a plugin without the files the adapters must ship is reported",
              shipping_problems(Repo(root=empty), defs_by_tier), "compiled/mvp.plan.json")



def main():
    mode_evidence_tests()
    render_tests()
    block_tests()
    compat_tests()
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
