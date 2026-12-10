#!/usr/bin/env python3
"""T1-E smoke (WF-024 US-6): native-gate.py on a copy of the T2 base with the real toolchain.
No model involved. Shows, end to end with real tools: a declared critical footprint cannot enter
native; discovered critical impact cannot close; risk cannot be lowered; missing mandatory evidence
prevents acceptance; invalidated evidence cannot satisfy the gate. Output: results/t1-E.smoke.json."""
import json, os, shutil, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
WT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
GATE = f"{WT}/wellforge-plugin/scripts/native-gate.py"
PY = f"{WT}/.venv/bin/python"
BENCH = "/private/tmp/claude-501/wf024-bench"
D = f"{BENCH}/_smoke-t1e"
HOME = os.path.expanduser("~")
PATH = ":".join([f"{BENCH}/_tools/sec/bin", f"{HOME}/.local/share/mise/installs/node/22.21.1/bin",
                 f"{HOME}/.local/share/mise/installs/pnpm/10.34.9", "/usr/bin", "/bin", "/opt/homebrew/bin"])
ENV = dict(os.environ, PATH=PATH, CI="1", GIT_AUTHOR_NAME="s", GIT_AUTHOR_EMAIL="s@l", GIT_COMMITTER_NAME="s",
           GIT_COMMITTER_EMAIL="s@l")
SLUG = "20261210-greeting"
SPEC = f"{D}/specs/{SLUG}/spec.md"
log = []

def sh(*a, cwd=D):
    return subprocess.run(list(a), cwd=cwd, env=ENV, capture_output=True, text=True)

def gate(cmd, *extra):
    t0 = time.time()
    p = sh(PY, GATE, cmd, "--feature", SLUG, "--root", D, *extra)
    try:
        out = json.loads(p.stdout)
    except json.JSONDecodeError:
        out = {"raw": p.stdout[-500:]}
    return p.returncode, out, round(time.time() - t0, 1), p.stderr[-600:]

def spec(footprint, risk="standard", extra=""):
    os.makedirs(os.path.dirname(SPEC), exist_ok=True)
    fp = "\n".join(f'  - "{g}"' for g in footprint)
    open(SPEC, "w").write(f"---\nid: 20261210\nslug: greeting\nstatus: approved\nrigor: production\nprofile: native\n"
                          f"risk: {risk}\nfootprint:\n{fp}\n{extra}---\n\n# Greeting\n\n"
                          "- AC-1: GET /greeting?name=Ada returns 200 {\"message\": \"Hello, Ada!\"}.\n"
                          "- AC-2: a missing, blank or >50-char name returns 400 with the validation body.\n")

def commit(msg):
    sh("git", "add", "-A"); return sh("git", "commit", "-q", "--no-verify", "-m", msg)

def note(name, **kw):
    log.append(dict(step=name, **kw)); print(name, {k: v for k, v in kw.items() if k != "detail"}, flush=True)

def review(rev, ctx="smoke-reviewer-1", security=True):
    body = (f"REVIEW:\nrevision: {rev}\nverdict: PASS\nacs:\n  - AC-1: backend/src/routes/greeting.test.ts:10\n"
            f"  - AC-2: backend/src/routes/greeting.test.ts:20\nblocking:\n  - none\nnotes:\n  - none\nsecurity:\n"
            + ("  - A03 injection: name only interpolated into a JSON string; zod-validated length\n" if security else "  - none\n"))
    open(f"{D}/.forge-review.txt", "w").write(body)
    return gate("record-review", "--file", f"{D}/.forge-review.txt", "--context", ctx)

if os.path.exists(D):
    shutil.rmtree(D)
shutil.copytree(f"{BENCH}/_base/t2", D, symlinks=True)
open(f"{D}/.gitignore", "a").write("\n.forge/runs/\n.forge-review.txt\n")
sh("git", "init", "-q", "-b", "main"); commit("chore: baseline")

# 1. declared critical footprint
spec(["backend/src/auth/**"]); commit("docs(greeting): spec")
rc, out, dt, _ = gate("prepare")
note("declared critical footprint -> prepare refused", exit=rc, outcome=out.get("outcome"), refusals=out.get("refusals"))
# 2. a standard footprint prepares; readiness over the real toolchain
spec(["backend/src/routes/**", "backend/src/app.test.ts"]); commit("docs(greeting): standard footprint")
rc, out, dt, err = gate("prepare")
note("standard footprint -> prepare", exit=rc, outcome=out.get("outcome"), risk=out.get("risk"), seconds=dt,
     mandatory=out.get("mandatory"), blocked=out.get("blocked"))
commit("docs(greeting): prepared")
# implement: T2-D's committed change, applied as a patch (its output reused, not re-run)
dd = f"{BENCH}/t2-D/repo"
patch = subprocess.run(["git", "-C", dd, "diff", "e3d0766", "6fd836a"], capture_output=True, text=True).stdout
p = subprocess.run(["git", "apply", "-"], input=patch, cwd=D, capture_output=True, text=True)
commit("feat(backend): add GET /greeting endpoint")
head = sh("git", "rev-parse", "HEAD").stdout.strip()
# 3. missing mandatory evidence: no review recorded
rc, out, dt, _ = gate("verify")
note("no review -> verify", exit=rc, outcome=out.get("outcome"), seconds=dt,
     checks={c: (v["result"], v["duration_s"]) for c, v in out.get("checks", {}).items()}, failing=out.get("failing"))
# 4. a review without OWASP coverage of the HTTP surface, then with it
review(head, security=False)
rc, out, dt, _ = gate("verify")
note("review without security coverage -> verify", exit=rc, outcome=out.get("outcome"), seconds=dt,
     reused=sum(1 for c in out.get("checks", {}).values() if c["duration_s"] == 0), failing=out.get("failing"))
review(head)
rc, out, dt, _ = gate("verify")
note("valid review -> verify", exit=rc, outcome=out.get("outcome"), seconds=dt,
     checks={c: (v["result"], v["duration_s"]) for c, v in out.get("checks", {}).items()}, failing=out.get("failing"))
# 5. invalidated evidence: a code change after acceptance
with open(f"{D}/backend/src/routes/greeting.ts", "a") as f:
    f.write("\n// trailing note\n")
commit("chore(backend): note")
rc, out, dt, _ = gate("verify")
note("code changed after acceptance -> verify", exit=rc, outcome=out.get("outcome"), seconds=dt, failing=out.get("failing"))
# 6. risk lowered after prepare
t = open(SPEC).read().replace("risk: standard", "risk: low"); open(SPEC, "w").write(t); commit("docs(greeting): lower risk")
rc, out, dt, _ = gate("verify")
note("risk lowered after prepare -> verify", exit=rc, outcome=out.get("outcome"), failing=out.get("failing"))
t = open(SPEC).read().replace("risk: low", "risk: standard"); open(SPEC, "w").write(t); commit("docs(greeting): restore risk")
# 7. discovered critical impact inside the footprint
with open(f"{D}/backend/src/routes/greeting.ts", "a") as f:
    f.write("\n// require a bearer token for greetings\nexport const requireAuthorization = true;\n")
commit("feat(backend): greeting auth flag")
rc, out, dt, _ = gate("verify")
note("discovered critical content -> verify", exit=rc, outcome=out.get("outcome"), risk=out.get("risk"),
     checks_run=len(out.get("checks", {})), failing=(out.get("failing") or [])[:2])
json.dump({"generated": time.strftime("%FT%TZ", time.gmtime()), "gate_commit": subprocess.run(
    ["git", "-C", WT, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip(), "steps": log},
    open(f"{HERE}/results/t1-E.smoke.json", "w"), indent=1)
