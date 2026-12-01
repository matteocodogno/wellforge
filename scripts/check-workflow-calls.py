#!/usr/bin/env python3
"""Reusable workflows are called from OTHER repositories — check what that breaks.

  python3 scripts/check-workflow-calls.py        (needs pyyaml)

1. No reusable workflow (a `workflow_call` trigger) calls another one by `./…`. From a
   consumer, GitHub resolves `./` against the CALLER's repository, not this one, so the call
   fails at startup ("error parsing called workflow ... workflow was not found"). template-drift
   did this from gates-v7 to gates-v22 and every generated project's heartbeat failed at
   startup; this repo's CI never saw it, because here `./` happens to be this repository.
2. template-drift.yml carries heartbeat-report.yml's issue step instead of calling it, so the
   two scripts must stay byte-identical: a fix to one that misses the other is the drift this
   catches.

Exit 0 = both hold.
"""
import glob
import os
import sys

import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
WF = os.path.join(ROOT, ".github", "workflows")
fail = []


def load(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def triggers(doc):
    on = doc.get("on", doc.get(True))  # PyYAML reads a bare `on:` key as the boolean True
    if isinstance(on, dict):
        return set(on)
    if isinstance(on, list):
        return set(on)
    return {on} if on else set()


for path in sorted(glob.glob(os.path.join(WF, "*.yml"))):
    doc = load(path) or {}
    if "workflow_call" not in triggers(doc):
        continue
    for jid, job in (doc.get("jobs") or {}).items():
        uses = (job or {}).get("uses", "")
        if isinstance(uses, str) and uses.startswith("./"):
            fail.append(f"{os.path.basename(path)}: job {jid} calls {uses!r} — from a consumer "
                        "`./` is the CALLER's repository; carry the steps or fully qualify it")


def issue_script(name, job):
    doc = load(os.path.join(WF, name))
    for step in (doc["jobs"][job].get("steps") or []):
        if step.get("name") == "Open / update / close the tracking issue":
            return step.get("with", {}).get("script")
    return None


a = issue_script("heartbeat-report.yml", "report")
b = issue_script("template-drift.yml", "report")
if not a or not b:
    fail.append("the tracking-issue step is missing from heartbeat-report.yml or template-drift.yml")
elif a != b:
    fail.append("template-drift.yml's tracking-issue script differs from heartbeat-report.yml's — "
                "change both together")

for f in fail:
    print(f"  FAIL  {f}")
print(f"workflow calls: {len(fail)} problem(s)")
sys.exit(1 if fail else 0)
