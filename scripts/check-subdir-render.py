#!/usr/bin/env python3
"""Render presets into subdirectories of ONE repository and check what a monorepo needs
(specs/20261130-monorepo-subdir: AC-1.1, AC-1.3, AC-1.5, AC-4.1).

  python3 scripts/check-subdir-render.py [--keep] [preset…]     (needs copier + pyyaml)

For each preset P (default: all, plus a spike variant of the first), render it at
`services/P` of a single temp repository, then assert:
  - every project file is under services/P/, nothing of it at the root except its workflows;
  - .github/workflows/quality-P.yml (and heartbeat-P.yml) exist, are valid YAML, have
    distinct `name:` values across projects;
  - every working-directory / compose-file / env-file / manifest-path resolves to an existing
    path under services/P/;
  - the floor jobs (linear-history, commits, security-floor) and `changes` have no
    `needs: changes`; every other job has it and the matching `if:`;
  - the `changes` job looks at services/P and its own workflow file;
  - every mise-action step points at the project;
  - no two quality jobs in the repository share a `name:` — a check is named after its job,
    not its workflow, so a shared name lets one project's result satisfy another's required
    check (AC-1.6).
Exit 0 = all hold, 1 = a failure (listed), 2 = could not run.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

try:
    import yaml
except ImportError:
    sys.exit("check-subdir-render: needs pyyaml (uv run --with pyyaml python …)")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class NoDupLoader(yaml.SafeLoader):
    """PyYAML keeps the LAST of two equal keys; GitHub refuses the file. A second `with:` on a
    step once made a mise-action lose its working_directory silently — this loader fails it."""


def _no_dup(loader, node, deep=False):
    keys = [loader.construct_object(k, deep=deep) for k, _ in node.value]
    for k in {k for k in keys if keys.count(k) > 1}:
        raise yaml.constructor.ConstructorError(None, None, f"duplicate key {k!r}", node.start_mark)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


NoDupLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_dup)
FLOOR = {"linear-history", "commits", "security-floor", "changes"}
GATES_REF = "gates-v23"   # subdirectories need >= v20; v22 adds template-drift's issue-label

args = [a for a in sys.argv[1:] if not a.startswith("--")]
keep = "--keep" in sys.argv
copier = shutil.which("copier") or None
cmd = [copier] if copier else (["uvx", "copier"] if shutil.which("uvx") else None)
if not cmd:
    sys.exit("check-subdir-render: neither copier nor uvx on PATH")

def preset_choices():
    """The `choices:` list directly under `preset:` in copier.yml, read by indentation."""
    out, in_preset, in_choices = [], False, False
    for line in open(os.path.join(ROOT, "copier.yml")):
        line = line.rstrip("\n")
        if line == "preset:":
            in_preset = True
            continue
        if in_preset and line and not line.startswith(" "):
            break
        if in_preset and line == "  choices:":
            in_choices = True
            continue
        if in_choices:
            if line.startswith("    - "):
                out.append(line[6:].strip())
            else:
                in_choices = False
    return out


presets = args or preset_choices()

failures = []


def fail(msg):
    failures.append(msg)
    print(f"  FAIL  {msg}")


repo = tempfile.mkdtemp(prefix="wf-subdir-")
subprocess.run(["git", "init", "-q", repo], check=True)
renders = [(p, {}) for p in presets]
renders.append((presets[0] + "-spike", {"preset": presets[0], "rigor": "spike"}))
# A slug long enough to push `template-drift-<slug>` past GitHub's 50-character label limit:
# the label is capped, and must stay distinct from every other project's.
renders.append(("go-service-with-a-slug-longer-than-thirty-five", {"preset": "go-service"}))

names = {}
job_names = {}
issue_labels = {}
for slug, extra in renders:
    preset = extra.get("preset", slug)
    path = f"services/{slug}"
    data = {"preset": preset, "repo_path": path, "project_slug": slug, "gates_ref": GATES_REF,
            **{k: v for k, v in extra.items() if k != "preset"}}
    argv = cmd + ["copy", "--defaults", "--trust", "--quiet", "--vcs-ref", "HEAD",
                  "--answers-file", f"{path}/.copier-answers.yml"]
    for k, v in data.items():
        argv += ["--data", f"{k}={v}"]
    r = subprocess.run(argv + [ROOT, repo], capture_output=True, text=True)
    if r.returncode != 0:
        fail(f"{slug}: render failed: {r.stderr.strip().splitlines()[-1:]}")
        continue
    print(f"  ok    {slug}: rendered at {path}")

# Nothing of any project at the root but .github/ (and .git/).
top = sorted(e for e in os.listdir(repo) if e not in (".git", ".github", "services"))
if top:
    fail(f"files at the repository root that belong to a project: {top}")

for slug, extra in renders:
    path = f"services/{slug}"
    if not os.path.isdir(os.path.join(repo, path)):
        continue
    for kind in ("quality", "heartbeat"):
        wf = os.path.join(repo, ".github", "workflows", f"{kind}-{slug}.yml")
        if not os.path.exists(wf):
            if kind == "quality" or extra.get("rigor") != "spike":
                fail(f"{slug}: {kind}-{slug}.yml missing")
            continue
        try:
            doc = yaml.load(open(wf), Loader=NoDupLoader)
        except yaml.YAMLError as e:
            fail(f"{slug}: {kind}-{slug}.yml is not valid YAML: {e}")
            continue
        name = doc.get("name")
        if name in names:
            fail(f"{slug}: workflow name {name!r} also used by {names[name]}")
        names[name] = f"{kind}-{slug}.yml"
        jobs = doc.get("jobs") or {}
        for jid, job in jobs.items():
            if kind == "quality":
                jn = str(job.get("name", jid))
                if jn in job_names:
                    fail(f"{slug}: quality job {jid} is named {jn!r}, as is {job_names[jn]} — one check name, two projects")
                else:
                    job_names[jn] = f"{slug}/{jid}"
            w = job.get("with") or {}
            for key in ("working-directory", "compose-file", "env-file", "manifest-path"):
                if key in w:
                    v = str(w[key])
                    if not (v == path or v.startswith(path + "/")):
                        fail(f"{slug}: {kind} job {jid} {key}={v!r} is not under {path}")
                    elif not os.path.exists(os.path.join(repo, v)) and key != "env-file":
                        fail(f"{slug}: {kind} job {jid} {key}={v!r} does not exist")
            if kind == "quality":
                needs = job.get("needs")
                if jid in FLOOR:
                    if needs:
                        fail(f"{slug}: floor job {jid} must not depend on changes")
                else:
                    if needs != "changes" or "needs.changes.outputs.project" not in str(job.get("if")):
                        fail(f"{slug}: gate job {jid} is not scoped by the changes job")
            for step in job.get("steps") or []:
                if str(step.get("uses", "")).startswith("jdx/mise-action"):
                    wd = (step.get("with") or {}).get("working_directory")
                    if wd != path:
                        fail(f"{slug}: {kind} job {jid} mise-action working_directory={wd!r}")
            if "runs-on" in job and jid not in FLOOR:
                d = ((job.get("defaults") or {}).get("run") or {}).get("working-directory")
                if d != path:
                    fail(f"{slug}: {kind} job {jid} runs steps outside {path} (defaults={d!r})")
        if kind == "heartbeat":
            # AC-1.7: each project's scheduled issues are its own. A shared label is one
            # deduplicated issue for every project: one green run closes another's finding.
            for jid, want in (("report", "heartbeat"), ("template-drift", "template-drift")):
                w = (jobs.get(jid) or {}).get("with") or {}
                label = w.get("issue-label")
                if label is None:
                    fail(f"{slug}: heartbeat job {jid} passes no issue-label — it would share '{want}' with every project")
                elif len(label) > 50:
                    fail(f"{slug}: heartbeat issue label {label!r} is {len(label)} characters — GitHub refuses labels over 50")
                elif label in issue_labels:
                    fail(f"{slug}: heartbeat issue label {label!r} also used by {issue_labels[label]}")
                else:
                    issue_labels[label] = f"{slug}/{jid}"
        if kind == "quality":
            ch = jobs.get("changes")
            if not ch:
                fail(f"{slug}: no changes job")
            else:
                env = ch["steps"][1].get("env", {})
                if env.get("PROJECT") != path or env.get("WORKFLOW") != f".github/workflows/quality-{slug}.yml":
                    fail(f"{slug}: changes job looks at {env.get('PROJECT')!r}, {env.get('WORKFLOW')!r}")

# What must be REFUSED at generation: a repo_path that leaves the project directory, lands in
# git's or GitHub's own directories, or carries characters that break the unquoted YAML it
# is written into; and a subdirectory project on a gates tag older than v20.
# Refused FOR THE RIGHT REASON: the validator's own message must be in the output. A
# validator that errors out (a Jinja test copier does not have) refuses everything, and a
# test that only checked the exit code passed on it — measured, while this was written.
BY_PATH, BY_GATES = 'repo_path is "." or a relative path', "needs gates-v20"
refusals = [
    ({"repo_path": ".git"}, "repo_path .git", BY_PATH),
    ({"repo_path": ".github/x"}, "repo_path .github/x", BY_PATH),
    ({"repo_path": "services/.hidden"}, "repo_path services/.hidden", BY_PATH),
    ({"repo_path": "../x"}, "repo_path ../x", BY_PATH),
    ({"repo_path": 'services/a"b'}, "repo_path with a quote", BY_PATH),
    ({"repo_path": "services/Orders"}, "repo_path with uppercase", BY_PATH),
    ({"repo_path": "services/x", "gates_ref": "gates-v19"}, "a subdirectory on gates-v19", BY_GATES),
]
for data, what, because in refusals:
    tmp = tempfile.mkdtemp(prefix="wf-refuse-")
    argv = cmd + ["copy", "--defaults", "--trust", "--quiet", "--vcs-ref", "HEAD",
                  "--answers-file", "p/.copier-answers.yml", "--data", f"preset={presets[0]}"]
    for k, v in {"gates_ref": GATES_REF, **data}.items():
        argv += ["--data", f"{k}={v}"]
    r = subprocess.run(argv + [ROOT, tmp], capture_output=True, text=True)
    shutil.rmtree(tmp, ignore_errors=True)
    if r.returncode == 0:
        fail(f"refusal: {what} was accepted")
    elif because not in r.stdout + r.stderr:
        fail(f"refusal: {what} failed, but not with the validator's message: {(r.stderr.strip().splitlines() or ['?'])[-1]}")
    else:
        print(f"  ok    refused: {what}")

if keep:
    print(f"kept: {repo}")
else:
    shutil.rmtree(repo)
print(f"\nsubdir-render: {len(renders)} renders, {len(failures)} failure(s)")
sys.exit(1 if failures else 0)
