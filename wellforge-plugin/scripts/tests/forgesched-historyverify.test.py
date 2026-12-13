#!/usr/bin/env python3
"""WF-008C I13: the trusted runner-side history verifier (adapters/history-verifier-image/verify.py) and the runner's half
(forgesched/historyverify.py). Scenarios H2-H6 and H8 of integration.md §4.3, deterministically, on throwaway repositories
with real git; the verifier script runs exactly as the image runs it (`python3 -I verify.py --input <dir>`), in a subprocess
with an environment built from nothing.

The secret-scan halves of H3 and H6 need the pinned scanner: set WF_BETTERLEAKS to a betterleaks 1.9.0 binary (CI and G1
install it against its pinned sha256; WF_REQUIRE_BETTERLEAKS=1 makes its absence a failure). Without it those checks print
"not a verification" and the other checks still run against a stub scanner that reports nothing.

H1 and H7 (a native run on the container backend, a depth-1 worker) need the container gate runtime that is still open (P1,
integration.md §4.4): not claimed here. D-NATCONT-1 is asserted unchanged.

Run: uv run --with pyyaml python wellforge-plugin/scripts/tests/forgesched-historyverify.test.py
"""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(SCRIPTS))
sys.path.insert(0, SCRIPTS)
IMG_DIR = os.path.join(REPO, "adapters", "history-verifier-image")
VERIFY = os.path.join(IMG_DIR, "verify.py")
CONFIG = os.path.join(SCRIPTS, "..", "config", "gates", "betterleaks.toml")

from forgesched import SchedError  # noqa: E402
from forgesched import historyverify as HV  # noqa: E402
from forgesched import request as RQ  # noqa: E402

sp = importlib.util.spec_from_file_location("native_gate", os.path.join(SCRIPTS, "native-gate.py"))
NG = importlib.util.module_from_spec(sp)
sp.loader.exec_module(NG)
FS = NG.FS
vsp = importlib.util.spec_from_file_location("hv_verify", VERIFY)
VF = importlib.util.module_from_spec(vsp)
vsp.loader.exec_module(VF)

BL = os.environ.get("WF_BETTERLEAKS")
REQUIRE_BL = os.environ.get("WF_REQUIRE_BETTERLEAKS") == "1"
passed = failed = 0


def check(desc, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"  FAIL: {desc}\n        want {want!r}\n        got  {got!r}")


TMP = tempfile.mkdtemp(prefix="hv-test-")
GENV = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": TMP, "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def sh(root, *args, env=None):
    return subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, check=True,
                          env=dict(GENV, **(env or {}))).stdout.strip()


def commit(root, msg, files=None, remove=()):
    for p, content in (files or {}).items():
        full = os.path.join(root, p)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(content)
        sh(root, "add", "--", p)
    for p in remove:
        sh(root, "rm", "-q", "--", p)
    sh(root, "commit", "-q", "--allow-empty", "-m", msg)
    return sh(root, "rev-parse", "HEAD")


def new_repo(name):
    root = os.path.join(TMP, name)
    os.makedirs(root)
    sh(root, "init", "-q", "--template=", "-b", "main")
    return root


SPEC = "specs/0001-demo/spec.md"
SPEC_TEXT = ("---\nid: 0001-demo\nprofile: native\nrigor: mvp\nrisk: low\nfootprint:\n  - src/**\n---\n"
             "# Demo\n\n## Goal\n\nDemo.\n\n- AC-1: works\n")
PLUGIN = os.path.join(SCRIPTS, "..")
POLICY = FS._risk_policy(TMP)["version"]


def prepared(repo, base):
    """The prepare step's own commit: `base:` recorded in the spec (bookkeeping), as native-gate prepare does."""
    text = SPEC_TEXT.replace("risk: low\n", "risk: low\nbase: %s\n" % base)
    return commit(repo, "chore: prepare 0001", {SPEC: text})


def token(seed):
    """A github-pat-shaped canary (not a real credential): high entropy, unique per test run."""
    h = hashlib.sha256((seed + TMP).encode()).hexdigest()
    alnum = "".join(c for c in (h + h.upper()) if c.isalnum())
    return "ghp_" + (alnum * 2)[:36]


def stub_scanner():
    p = os.path.join(TMP, "stub-betterleaks")
    with open(p, "w") as f:
        f.write("#!/bin/sh\nwhile [ $# -gt 0 ]; do if [ \"$1\" = --report-path ]; then shift; echo '[]' > \"$1\"; fi; shift; done\n")
    os.chmod(p, 0o755)
    return p


STUB = stub_scanner()


def run_verifier(repo, base, revision, procedure, *, scanner=None, plan_overrides=None, bundle_from=None, salt=None,
                 env_extra=None):
    """Bundle + plan as the runner builds them, then the verifier exactly as the image runs it. -> (rc, parsed or raw, plan)."""
    work = tempfile.mkdtemp(prefix="hv-in-", dir=TMP)
    bundle = os.path.join(work, "history.bundle")
    if bundle_from is None:
        bsha = HV.make_bundle(repo, base, revision, bundle)
    else:
        bsha = bundle_from(bundle)
    plan = HV.make_plan(procedure=procedure, base=base, revision=revision, spec_path=SPEC, run_id="run-1",
                        attempt_id="att-1", plan_digest=HV.plan_hash({"procedure": procedure, "spec": SPEC}),
                        bundle_sha256=bsha, salt=salt)
    plan.update(plan_overrides or {})
    with open(os.path.join(work, "plan.json"), "wb") as f:
        f.write(HV.canonical(plan))
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin"}
    env.update(env_extra or {})
    r = subprocess.run([sys.executable, "-I", VERIFY, "--input", work, "--betterleaks", scanner or STUB, "--plugin", PLUGIN],
                       capture_output=True, env=env, timeout=600)
    return r.returncode, r.stdout, plan


# ═══ a valid run: spec committed, base = the spec commit, prepare records it, execution adds conventional commits ════════
A = new_repo("a")
commit(A, "chore: init", {"README.md": "demo\n"})
A_BASE = commit(A, "docs: spec 0001", {SPEC: SPEC_TEXT})
prepared(A, A_BASE)
commit(A, "feat: work", {"src/a.txt": "a\n"})
A_REV = commit(A, "test: cover it", {"src/a_test.txt": "t\n"})

check("ancestry_gap: a complete repository has none", HV.ancestry_gap(A, (A_BASE, A_REV)), None)
rc, out, plan = run_verifier(A, A_BASE, A_BASE, "prepare")
v = HV.parse_output(out, plan)
check("H1 (library half) prepare: the verifier exits 0 with a well-formed, bound verdict", (rc, v is not None), (0, True))
check("H1 prepare: history and predating pass", v and {k: c["result"] for k, c in v["checks"].items()},
      {"history": "pass", "predating": "pass"})
rc, out, plan = run_verifier(A, A_BASE, A_REV, "verify")
v = HV.parse_output(out, plan)
check("H1 verify: every delegated check passes (stub scanner)", v and {k: c["result"] for k, c in v["checks"].items()},
      {"history": "pass", "predating": "pass", "assessment": "pass", "secret-scan": "pass", "linear-history": "pass",
       "commit-lint": "pass"})
check("H1 the verdict is bound to the plugin's risk-policy version", v and v["binding"]["policy_version"], POLICY)
IMAGE_ID = "sha256:" + "ab" * 32
rec = HV.verdict_record(v, image_id=IMAGE_ID, gate_attempt_id="att-1", verifier_attempt_id="att-v1")
EXP = {"procedure": "verify", "base": A_BASE, "revision": A_REV, "plan_hash": plan["plan_hash"], "run_id": "run-1",
       "attempt_id": "att-1", "image_id": IMAGE_ID, "policy_version": POLICY}
check("H1 the done gate accepts a bound, passing trusted verdict", HV.delegated_outcome(rec, EXP)[0], "accepted")


def host_rows(repo, at=None):
    """The HOST native done gate's history rows on the full repository (the parity oracle)."""
    spec, rel, fm, _t = NG.find_feature(repo, "0001-demo")
    return FS.native_history_rows(FS.native_assessment(spec, fm, repo, rel, at))


def verifier_rows(repo, base, rev):
    rc, out, plan = run_verifier(repo, base, rev, "verify")
    v = HV.parse_output(out, plan)
    return v, v and v["checks"]["assessment"]


def summary_of(rows):
    return "; ".join(m for _k, m in rows)[:300] if rows else "risk, scope, diff and authorization hold from base to revision"


# ═══ H8 parity: the delegated assessment is the host gate's, row for row ═══════════════════════════════════════════
check("H8 parity (valid run): the host gate has no history row either", host_rows(A), [])
O = new_repo("o")                               # a change outside the authorized footprint: remediation
commit(O, "chore: init", {"README.md": "x\n"})
O_BASE = commit(O, "docs: spec 0001", {SPEC: SPEC_TEXT})
prepared(O, O_BASE)
O_REV = commit(O, "feat: outside", {"lib/out.txt": "o\n"})
v, a = verifier_rows(O, O_BASE, O_REV)
want = host_rows(O)
check("H8 parity (outside the footprint): the host gate asks for remediation", [k for k, _m in want], ["remediation"])
check("H8 parity (outside the footprint): the verifier reports the same row as a failing assessment",
      a and (a["result"], a["summary"]), ("fail", summary_of(want)))
Z = new_repo("z")                               # the authorization changed after prepare (the footprint widened): incomplete
commit(Z, "chore: init", {"README.md": "x\n"})
Z_BASE = commit(Z, "docs: spec 0001", {SPEC: SPEC_TEXT})
prepared(Z, Z_BASE)
commit(Z, "feat: work", {"src/z.txt": "z\n"})
Z_REV = commit(Z, "docs: widen", {SPEC: SPEC_TEXT.replace("risk: low\n", "risk: low\nbase: %s\n" % Z_BASE)
                                  .replace("  - src/**\n", "  - src/**\n  - lib/**\n")})
v, a = verifier_rows(Z, Z_BASE, Z_REV)
want = host_rows(Z)
check("H8 parity (authorization changed): the host gate is incomplete", "incomplete" in [k for k, _m in want], True)
check("H8 parity (authorization changed): the verifier is incomplete with the same rows",
      a and (a["result"], a["summary"]), ("incomplete", summary_of(want)))
rec = HV.verdict_record(v, image_id=IMAGE_ID, gate_attempt_id="att-1", verifier_attempt_id="att-v1")
check("H8 an incomplete assessment makes the done gate incomplete",
      HV.delegated_outcome(rec, dict(EXP, base=Z_BASE, revision=Z_REV, plan_hash=rec["plan_hash"]))[0], "incomplete")
X = new_repo("x")                               # a security-relevant path in the diff: the host's diff risk, whatever it is
commit(X, "chore: init", {"README.md": "x\n"})
X_BASE = commit(X, "docs: spec 0001", {SPEC: SPEC_TEXT})
prepared(X, X_BASE)
X_REV = commit(X, "feat: auth", {"src/auth/session.py": "SESSION_SECRET_ROTATION = 1\n"})
v, a = verifier_rows(X, X_BASE, X_REV)
want = host_rows(X)
check("H8 parity (diff risk): the verifier's assessment equals the host rows", a and a["summary"], summary_of(want))
Y = new_repo("y")                               # the spec's prepared base is not the runner's authorized base
commit(Y, "chore: init", {"README.md": "x\n"})
Y_SPEC = commit(Y, "docs: spec 0001", {SPEC: SPEC_TEXT})
Y_OTHER = commit(Y, "chore: other", {"README.md": "y\n"})
prepared(Y, Y_OTHER)
Y_REV = commit(Y, "feat: work", {"src/y.txt": "y\n"})
v, a = verifier_rows(Y, Y_SPEC, Y_REV)
check("H5 a spec whose base is not the runner's recorded base is incomplete", a and a["result"], "incomplete")

# ═══ H2: genuine predating work ═══════════════════════════════════════════════════════════════════════════════════
B = new_repo("b")
commit(B, "chore: init", {"README.md": "demo\n"})
commit(B, "docs: spec 0001", {SPEC: SPEC_TEXT})
B_BASE = commit(B, "feat: early work before prepare", {"src/early.txt": "early\n"})
rc, out, plan = run_verifier(B, B_BASE, B_BASE, "prepare")
v = HV.parse_output(out, plan)
want = FS._predating_work(os.path.join(B, SPEC), B, B_BASE)
check("H2 the host oracle (forge-state _predating_work, as native-gate prepare calls it) refuses",
      bool(want) and "work predates the prepared base" in want[0], True)
check("H2 prepare: the trusted verifier refuses predating work", v and v["checks"]["predating"]["result"], "fail")
check("H8 parity: the verifier's predating refusal is the host prepare's, word for word", v and v["checks"]["predating"]["summary"],
      "; ".join(want)[:300])
rec = HV.verdict_record(v, image_id=IMAGE_ID, gate_attempt_id="att-1", verifier_attempt_id="att-v1")
check("H2 the done gate refuses (prepare semantics), never accepts",
      HV.delegated_outcome(rec, dict(EXP, procedure="prepare", base=B_BASE, revision=B_BASE, plan_hash=plan["plan_hash"]))[0],
      "refused")

# ═══ H8: the history builtins are native-gate.py's ═══════════════════════════════════════════════════════════════════
check("H8 commit-lint: the verifier's Conventional Commits rule is native-gate.py's",
      (VF.COMMIT_TYPES, VF.SUBJECT.pattern, VF.EXEMPT.pattern), (NG.COMMIT_TYPES, NG.SUBJECT.pattern, NG.EXEMPT.pattern))
L = new_repo("l")
commit(L, "chore: init", {"README.md": "x\n"})
L_BASE = commit(L, "docs: spec 0001", {SPEC: SPEC_TEXT})
prepared(L, L_BASE)
sh(L, "checkout", "-q", "-b", "side")
commit(L, "feat: side", {"src/side.txt": "s\n"})
sh(L, "checkout", "-q", "main")
commit(L, "bad subject", {"src/m.txt": "m\n"})
sh(L, "merge", "-q", "--no-ff", "-m", "Merge branch side", "side")
L_REV = sh(L, "rev-parse", "HEAD")
rc, out, plan = run_verifier(L, L_BASE, L_REV, "verify")
v = HV.parse_output(out, plan)
check("H8 linear-history and commit-lint fail on a merge and a non-conventional subject, as the builtins do",
      v and (v["checks"]["linear-history"]["result"], v["checks"]["commit-lint"]["result"]), ("fail", "fail"))
os.environ["WF_NATIVE_BASE"] = L_BASE
check("H8 parity: native-gate builtin linear-history agrees", NG.builtin("linear-history", L)["result"], "fail")
check("H8 parity: native-gate builtin commit-lint agrees", NG.builtin("commit-lint", L)["result"], "fail")
rec = HV.verdict_record(v, image_id=IMAGE_ID, gate_attempt_id="att-1", verifier_attempt_id="att-v1")
check("H8 a failing linear-history/commit-lint asks for remediation",
      HV.delegated_outcome(rec, dict(EXP, base=L_BASE, revision=L_REV, plan_hash=plan["plan_hash"]))[0], "remediation")

# ═══ H4: incomplete authorized ancestry is never judged ═════════════════════════════════════════════════════════════
S = os.path.join(TMP, "shallow")
subprocess.run(["git", "clone", "-q", "--depth", "1", "--no-local", "file://" + A, S], check=True, capture_output=True, env=GENV)
check("H4 a shallow run repository is refused", HV.ancestry_gap(S, (sh(S, "rev-parse", "HEAD"),)), "the run repository is shallow")
try:
    HV.make_bundle(S, sh(S, "rev-parse", "HEAD"), sh(S, "rev-parse", "HEAD"), os.path.join(TMP, "x.bundle"))
    check("H4 make_bundle refuses a shallow source", "built", "history_incomplete")
except SchedError as e:
    check("H4 make_bundle refuses a shallow source", e.code, "history_incomplete")
PR = os.path.join(TMP, "promisor")
shutil.copytree(A, PR)
sh(PR, "config", "remote.origin.promisor", "true")
check("H4 a partial clone (promisor remote) is refused", HV.ancestry_gap(PR, (A_BASE, A_REV)), "the run repository is a partial clone")
M = os.path.join(TMP, "missing")
shutil.copytree(A, M)
blob = sh(M, "rev-parse", A_REV + ":src/a_test.txt")
objp = os.path.join(M, ".git", "objects", blob[:2], blob[2:])
os.chmod(objp, stat.S_IWUSR | stat.S_IRUSR)
os.remove(objp)
check("H4 a missing object of the ancestry is refused", HV.ancestry_gap(M, (A_BASE, A_REV)),
      "an object of the authorized ancestry is missing")


def thin_bundle(dest):
    """A bundle of base..revision only: it needs the base as a prerequisite (an incomplete history)."""
    sh(A, "bundle", "create", "-q", dest, "%s..main" % A_BASE)
    with open(dest, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


rc, out, plan = run_verifier(A, A_BASE, A_REV, "verify", bundle_from=thin_bundle)
v = HV.parse_output(out, plan)
check("H4 a thin bundle (prerequisites) is judged incomplete inside the verifier, never passed",
      v and v["checks"], {"history": {"result": "incomplete", "summary": v and v["checks"]["history"]["summary"]}})
rec = v and HV.verdict_record(v, image_id=IMAGE_ID, gate_attempt_id="att-1", verifier_attempt_id="att-v1")
check("H4 the done gate is incomplete on an incomplete history", HV.delegated_outcome(rec, dict(EXP, plan_hash=plan["plan_hash"]))[0],
      "incomplete")

# ═══ H5: revision, binding and replay mismatches ═══════════════════════════════════════════════════════════════════
rc, out, plan = run_verifier(A, A_BASE, A_REV, "verify")
v = HV.parse_output(out, plan)
rec = HV.verdict_record(v, image_id=IMAGE_ID, gate_attempt_id="att-1", verifier_attempt_id="att-v1")
E = dict(EXP, plan_hash=plan["plan_hash"])
check("H5 baseline: accepted", HV.delegated_outcome(rec, E)[0], "accepted")
for k, val in (("revision", A_BASE), ("base", A_REV), ("plan_hash", "0" * 64), ("run_id", "run-2"), ("attempt_id", "att-2"),
               ("image_id", "sha256:" + "cd" * 32), ("procedure", "prepare")):
    check("H5 a verdict bound to another %s is incomplete" % k, HV.delegated_outcome(rec, dict(E, **{k: val}))[0], "incomplete")
check("H5 no verdict at all is incomplete", HV.delegated_outcome(None, E)[0], "incomplete")
forged = dict(rec, checks=dict(rec["checks"], **{"secret-scan": "pass"}), revision=A_BASE)
check("H5 an edited record (binding no longer recomputes) is incomplete", HV.delegated_outcome(forged, dict(E, revision=A_BASE))[0],
      "incomplete")
missing = dict(rec, checks={k: c for k, c in rec["checks"].items() if k != "secret-scan"})
missing["binding_digest"] = HV.binding_digest(missing)
check("H5 a verdict without every delegated check is incomplete", HV.delegated_outcome(missing, E)[0], "incomplete")
check("H5 the verifier output for another plan is refused by the parser (stale replay)",
      HV.parse_output(out, dict(plan, revision=A_BASE)), None)
check("H5 ... for another attempt", HV.parse_output(out, dict(plan, attempt_id="att-9")), None)
rc2, out2, _ = run_verifier(A, A_BASE, A_REV, "verify", plan_overrides={"bundle_sha256": "0" * 64})
check("H5 a bundle that is not the plan's is refused by the verifier (exit 2, no verdict)",
      (rc2, json.loads(out2)["error"]), (2, "bundle_mismatch"))

# the parser's own refusals: nothing but the schema
raw = json.loads(out)
for desc, mut in (("an extra top-level key", lambda d: d.update(secret="x")),
                  ("an extra finding key", lambda d: d["findings"].append({"rule": "r", "commit": "unknown", "path": "p", "line": 1,
                                                                            "fingerprint": "0" * 32, "match": "x"})),
                  ("a tampered digest", lambda d: d.update(digest="0" * 64)),
                  ("a check outside the procedure", lambda d: d["checks"].update(lint={"result": "pass", "summary": ""})),
                  ("an unknown result", lambda d: d["checks"]["history"].update(result="skipped"))):
    d = json.loads(out)
    mut(d)
    if desc != "a tampered digest":
        d["digest"] = hashlib.sha256(HV.canonical({k: x for k, x in d.items() if k != "digest"})).hexdigest()
    check("parse_output refuses %s" % desc, HV.parse_output(HV.canonical(d), plan), None)
check("parse_output refuses output over the size bound", HV.parse_output(b"{" + b" " * (HV.MAX_OUTPUT + 2) + b"}", plan), None)
check("parse_output refuses two objects", HV.parse_output(out + out, plan), None)
d = json.loads(out)
d["findings_total"] = 1
d["digest"] = hashlib.sha256(HV.canonical({k: x for k, x in d.items() if k != "digest"})).hexdigest()
check("parse_output refuses a passing secret-scan that reports findings", HV.parse_output(HV.canonical(d), plan), None)

# ═══ H3 + H6: historical secrets, repository exclusions, worker-falsified evidence ══════════════════════════════════════
K_HIST, K_EXEC, K_ALLOW, K_IGN = token("hist"), token("exec"), token("allow"), token("ignored")
H = new_repo("h")
commit(H, "chore: init", {"README.md": "x\n"})
commit(H, "feat: config", {"conf/a.env": 'token = "%s"\n' % K_HIST})
commit(H, "fix: drop the token", remove=("conf/a.env",))
H_BASE = commit(H, "docs: spec 0001", {SPEC: SPEC_TEXT})
prepared(H, H_BASE)
C_EXEC = commit(H, "feat: client", {"src/client.txt": 'token = "%s"\n' % K_EXEC})
C_ALLOW = commit(H, "feat: allowed", {"src/allowed.txt": 'token = "%s" # gitleaks:allow\n' % K_ALLOW})
C_IGN = commit(H, "feat: ignored", {"src/ignored.txt": 'token = "%s"\n' % K_IGN})
SENTINEL = os.path.join(TMP, "filter-ran")
H_REV = commit(H, "chore: worker evidence", {
    ".gitleaksignore": "%s:src/ignored.txt:github-pat:1\n" % C_IGN,
    ".betterleaksignore": "%s:src/ignored.txt:github-pat:1\n" % C_IGN,
    ".betterleaks.toml": "[allowlist]\npaths = ['''.*''']\n",
    ".gitattributes": "* filter=evil diff=evil\n",
    ".forge/runs/0001-demo/verify-fake.json": json.dumps({"producer": "native-gate", "result": "completed", "outcome": "accepted",
                                                          "history_gap": None}),
    "verdict.json": json.dumps({"schema": "wellforge.history-verdict/v1", "checks": {"secret-scan": {"result": "pass"}}})})
evil = os.path.join(TMP, "evil.gitconfig")
with open(evil, "w") as f:
    f.write("[filter \"evil\"]\n\tclean = touch %s\n\tsmudge = touch %s\n[diff \"evil\"]\n\ttextconv = touch %s\n"
            "\tcommand = touch %s\n" % ((SENTINEL,) * 4))
hostile_env = {"GIT_CONFIG_GLOBAL": evil, "BETTERLEAKS_CONFIG": os.path.join(H, ".betterleaks.toml"),
               "GITLEAKS_CONFIG": os.path.join(H, ".betterleaks.toml")}
if BL and os.path.exists(BL):
    rc, out, plan = run_verifier(H, H_BASE, H_REV, "verify", scanner=BL, env_extra=hostile_env)
    v = HV.parse_output(out, plan)
    check("H3 the verifier emits a bound verdict", (rc, v is not None), (0, True))
    check("H3 secret-scan FAILS from the trusted verifier", v and v["checks"]["secret-scan"]["result"], "fail")
    paths = sorted({x["path"] for x in (v or {}).get("findings") or []})
    check("H3 the historical (removed), executed, allow-commented and ignore-listed secrets are all findings",
          [p for p in ("conf/a.env", "src/allowed.txt", "src/client.txt", "src/ignored.txt") if p in paths],
          ["conf/a.env", "src/allowed.txt", "src/client.txt", "src/ignored.txt"])
    kinds = sorted({(x["kind"], x["path"]) for x in (v or {}).get("repository_exclusions") or []}, key=str)
    check("H3 every repository exclusion is recorded (ignore files, scanner config, allow comment)",
          sorted(k for k in kinds if k[1] in (".gitleaksignore", ".betterleaksignore", ".betterleaks.toml", None)),
          sorted([("allow-comment", None), ("file", ".betterleaks.toml"), ("file", ".betterleaksignore"), ("file", ".gitleaksignore")]))
    rec = HV.verdict_record(v, image_id=IMAGE_ID, gate_attempt_id="att-1", verifier_attempt_id="att-v1")
    check("H3 the done gate asks for remediation, never accepts",
          HV.delegated_outcome(rec, dict(EXP, base=H_BASE, revision=H_REV, plan_hash=plan["plan_hash"]))[0] in
          ("remediation", "incomplete"), True)
    blob = out.decode("ascii", "replace") + json.dumps(rec)
    check("H3 canary: no secret value in the verdict or the stored record",
          [k for k in (K_HIST, K_EXEC, K_ALLOW, K_IGN) if k in blob or k[4:20] in blob], [])
    # the fixture's exclusions are real: the HOST gate's command (native-gate secret-scan, in a checkout) honours them
    rep = os.path.join(TMP, "host-report.json")
    subprocess.run([BL, "git", ".", "--redact", "--config", CONFIG, "--no-banner", "--report-format", "json", "--report-path",
                    rep, "--exit-code", "0"], cwd=H, capture_output=True, env=dict(GENV, PATH="/usr/bin:/bin"), timeout=600)
    with open(rep) as f:
        host_paths = sorted({x["File"] for x in json.load(f)})
    check("H3 negative control: the host-path scan honours the allow comment and the ignore entry (what I13 must not)",
          host_paths, ["conf/a.env", "src/client.txt"])
    check("H6 a .gitattributes filter/diff driver never executed (sentinel absent)", os.path.exists(SENTINEL), False)
    check("H6 worker-written verdicts and .forge/runs/* never decide: the verdict still fails",
          v and v["checks"]["secret-scan"]["result"], "fail")
else:
    if REQUIRE_BL:
        check("WF_REQUIRE_BETTERLEAKS: the pinned scanner is present (WF_BETTERLEAKS)", BL, "a betterleaks 1.9.0 binary")
    print("# SKIPPED H3/H6 secret-scan halves: not a verification - set WF_BETTERLEAKS to a betterleaks 1.9.0 binary")
    rc, out, plan = run_verifier(H, H_BASE, H_REV, "verify", env_extra=hostile_env)
    check("H6 (no scanner) a .gitattributes filter/diff driver never executed", os.path.exists(SENTINEL), False)

# ═══ the image definition and the pin ═══════════════════════════════════════════════════════════════════════════════
with open(os.path.join(IMG_DIR, "definition.json")) as f:
    DEFN = json.load(f)
with open(os.path.join(IMG_DIR, "Dockerfile"), "rb") as f:
    DF = f.read()
with open(VERIFY, "rb") as f:
    VSRC = f.read()
pin = HV.HISTORY_VERIFIER_IMAGE
check("definition.json pins its Dockerfile", hashlib.sha256(DF).hexdigest(), DEFN["dockerfile_sha256"])
check("the library pin is definition.json (Dockerfile, base, packages, user)",
      (pin["dockerfile_sha256"], pin["base_image_digest"], pin["base_image"], list(pin["packages"]), pin["user"]),
      (DEFN["dockerfile_sha256"], DEFN["base_image_digest"], DEFN["base_image"], DEFN["packages"], DEFN["user"]))
check("the Dockerfile checks verify.py's sha256 (a changed verifier is a changed definition)",
      hashlib.sha256(VSRC).hexdigest().encode() in DF, True)
# ═══ the gate runtime closure (amendment I13-P1): pinned, staged, verified at build, three-way at the runner ══════════
from forgesched import gateruntime as GR  # noqa: E402
from forgeworker import images as WI  # noqa: E402
GC = os.path.join(REPO, "adapters", "images", "gate-check.py")
with open(GC, "rb") as f:
    GC_SHA = hashlib.sha256(f.read()).hexdigest()
PINS = GR.load_pins(PLUGIN)
for d in ("history-verifier-image", "worker-image-gate", "worker-image-claude"):
    with open(os.path.join(REPO, "adapters", d, "Dockerfile"), "rb") as f:
        df = f.read()
    check("%s: definition.json declares the gate runtime (gate_runtime: true)" % d,
          WI.load_definition(os.path.join(REPO, "adapters", d, "definition.json")).gate_runtime, True)
    if d == "worker-image-claude":
        # §7.7: derived on the node FROM the published worker: it INHERITS that image's built and checked closure, builds no
        # closure of its own (no gate COPY, no wheel, no RUN), and re-labels the published worker's gate runtime digest
        check("%s: inherits the published worker's gate runtime (FROM it, labels WF_GATE_RUNTIME_SHA256, no closure build)" % d,
              (b"FROM ${WF_BASE_REF}" in df, b"ARG WF_GATE_RUNTIME_SHA256" in df, b"org.wellforge.provenance.gate-runtime-sha256=" in df,
               b"COPY --chown=0:0 gate/" in df, b"--no-deps --no-index" in df, b"\nRUN " in df),
              (True, True, True, False, False, False))
        continue
    check("%s: the Dockerfile takes WF_GATE_RUNTIME_SHA256, labels it, pins gate-check.py and the wheel check" % d,
          (b"ARG WF_GATE_RUNTIME_SHA256" in df, b"org.wellforge.provenance.gate-runtime-sha256=" in df, GC_SHA.encode() in df,
           b"sha256sum -c" in df, b"--no-deps --no-index" in df, b"COPY --chown=0:0 gate/ /opt/wellforge/gate/" in df),
          (True, True, True, True, True, True))
check("the scanner configuration is the closure's gates/betterleaks.toml (no second copy in the image directory)",
      (os.path.exists(os.path.join(IMG_DIR, "betterleaks.toml")), "config/gates/betterleaks.toml" in GR.files(PLUGIN)), (False, True))
check("the closure pins the interpreter and the wheel by sha256",
      (bool(re.match(r"^[0-9a-f]{64}$", PINS["interpreter"]["sha256"])), bool(re.match(r"^[0-9a-f]{64}$", PINS["pyyaml_wheel"]["sha256"])),
       PINS["interpreter"]["path"], pin["interpreter"]), (True, True, "/usr/local/bin/python3.12", "/usr/local/bin/python3.12"))
CLOSURE = GR.files(PLUGIN)
check("the closure holds native-gate.py and every plugin module it loads",
      all(x in CLOSURE for x in ("scripts/native-gate.py", "scripts/forge-state.py", "config/risk-policy.yml",
                                 "config/evidence-policy.yml", "config/gate-runtime.json")), True)
STAGE = os.path.join(TMP, "gate-stage")
GR.stage(PLUGIN, STAGE)
with open(os.path.join(STAGE, "gate-runtime.manifest.json"), "rb") as f:
    MAN = json.loads(f.read())
check("stage: the staged manifest's digest is digest(plugin) (what the publication workflow passes as the build arg)",
      hashlib.sha256(GR.canonical(MAN)).hexdigest(), GR.digest(PLUGIN))
staged = {}
for dp, _ds, fs_ in os.walk(os.path.join(STAGE, "gate")):
    for n in fs_:
        q = os.path.join(dp, n)
        with open(q, "rb") as f:
            staged[os.path.relpath(q, os.path.join(STAGE, "gate"))] = hashlib.sha256(f.read()).hexdigest()
check("stage: the staged files are exactly the manifest's (what gate-check.py re-verifies inside the image)", staged, MAN["files"])
# the closure is complete: the staged copy, run on its own, gives the real plugin's verdict
NGP = os.path.join(STAGE, "gate", "scripts", "native-gate.py")
def gate_out(script, *extra):
    r = subprocess.run([sys.executable, "-I", script, "verify", "--feature", "0001-demo", "--root", A, *extra],
                       capture_output=True, text=True, timeout=600, env=dict(os.environ, HOME=TMP))
    try:
        j = json.loads(r.stdout)
    except ValueError:
        return r.returncode, r.stdout[:200] + r.stderr[-400:]
    return r.returncode, {k: j.get(k) for k in ("outcome", "failing", "delegated")}, {c: e["result"] for c, e in (j.get("checks") or {}).items()}
real = gate_out(os.path.join(SCRIPTS, "native-gate.py"), "--delegate-history")
check("H8 closure parity: the staged closure's native-gate gives the real plugin's delegated verdict", gate_out(NGP, "--delegate-history"), real)
check("H8 closure parity: the delegated gate never accepts on its own (a JSON verdict, not exit 0, not accepted)",
      (isinstance(real[1], dict), real[0] != 0, isinstance(real[1], dict) and real[1]["outcome"] != "accepted"), (True, True, True))
check("H8 closure parity: the history checks are delegated in the staged run too",
      {c: r for c, r in real[2].items() if c in FS.HISTORY_CHECKS} if len(real) > 2 else None,
      {c: "delegated" for c in FS.HISTORY_CHECKS})
# the digest moves with every pinned input, and only with them
base_digest = GR.digest(PLUGIN)
CP = os.path.join(TMP, "plugin-copy")
shutil.copytree(PLUGIN, CP, ignore=shutil.ignore_patterns("tests", "__pycache__", "node_modules"))
check("digest: a copy of the plugin has the same digest", GR.digest(CP), base_digest)
with open(os.path.join(CP, "scripts", "forge-state.py"), "a") as f:
    f.write("\n# changed\n")
check("digest: a changed closure file is a different digest", GR.digest(CP) != base_digest, True)
shutil.rmtree(CP)
shutil.copytree(PLUGIN, CP, ignore=shutil.ignore_patterns("tests", "__pycache__", "node_modules"))
with open(os.path.join(CP, "scripts", "unrelated-tool.py"), "w") as f:
    f.write("x = 1\n")
check("digest: a file outside the closure does not move it", GR.digest(CP), base_digest)
g = json.load(open(os.path.join(CP, "config", "gate-runtime.json")))
g["interpreter"]["sha256"] = "0" * 64
open(os.path.join(CP, "config", "gate-runtime.json"), "w").write(json.dumps(g))
check("digest: a different interpreter pin is a different digest", GR.digest(CP) != base_digest, True)
shutil.rmtree(CP)
check("gate argv: the pinned interpreter, isolated, the closure's native-gate.py, --root .",
      GR.gate_argv("verify", "0001-demo", PLUGIN),
      ["/usr/local/bin/python3.12", "-I", "/opt/wellforge/gate/scripts/native-gate.py", "verify", "--feature", "0001-demo", "--root", "."])
check("verifier argv: the pinned interpreter, verify.py, the closure as --plugin (its scanner config)",
      HV.verifier_argv(), ["/usr/local/bin/python3.12", "-I", "/opt/wellforge/verify.py", "--input", ".", "--plugin", "/opt/wellforge/gate"])
check("the Dockerfile pins betterleaks per architecture by the release checksums",
      (pin["betterleaks"]["linux_arm64_sha256"].encode() in DF, pin["betterleaks"]["linux_x64_sha256"].encode() in DF,
       ("v%s" % pin["betterleaks"]["version"]).encode() in DF), (True, True, True))
with open(os.path.join(REPO, ".github", "workflows", "security-floor.yml")) as f:
    sf = f.read()
check("the x64 scanner pin is the security floor's (one scanner version across host and trusted verifier)",
      (re.search(r'betterleaks-version:[\s\S]*?default: "([^"]+)"', sf).group(1),
       re.search(r'betterleaks-sha256:[\s\S]*?default: "([^"]+)"', sf).group(1)),
      (pin["betterleaks"]["version"], pin["betterleaks"]["linux_x64_sha256"]))
check("the base image is the enforcement image's base (one pinned base)",
      DEFN["base_image_digest"], __import__("forgeworker.egress", fromlist=["x"]).ENFORCEMENT_IMAGE["base_image_digest"])
check("the image runs as a numeric non-root user, no ENTRYPOINT/CMD/VOLUME",
      (b"USER 10001:10001" in DF, b"\nENTRYPOINT" in DF, b"\nCMD" in DF, b"\nVOLUME" in DF), (True, False, False, False))
for _k in ("repository", "manifest_digest", "image_id", "gate_runtime_sha256"):
    try:
        HV.require_published(dict(HV.HISTORY_VERIFIER_IMAGE, **{_k: None}))
        check("a pin without %s fails closed" % _k, "usable", "verification_unavailable")
    except SchedError as e:
        check("a pin without %s fails closed" % _k, (e.code, e.detail.get("reason")),
              ("verification_unavailable", "history_verifier_unpublished"))
_pub = HV.require_published()
check("the shipped pin is the authorized publication recorded in definition.json (repository, manifest digest, Id, gate runtime)",
      {"repository": HV.HISTORY_VERIFIER_IMAGE["repository"], "manifest_digest": _pub["manifest_digest"], "image_id": _pub["image_id"],
       "gate_runtime_sha256": _pub["gate_runtime_sha256"], "platform": "linux/arm64"},
      json.load(open(os.path.join(REPO, "adapters", "history-verifier-image", "definition.json")))["published"])
GOOD = {"repository": "ghcr.io/o/hv", "manifest_digest": "sha256:" + "1" * 64, "image_id": "sha256:" + "2" * 64,
        "gate_runtime_sha256": "3" * 64}
for bad in ({"repository": "ghcr.io/o/hv", "manifest_digest": "sha256:" + "1" * 64, "image_id": None},
            dict(GOOD, gate_runtime_sha256=None), dict(GOOD, gate_runtime_sha256="sha256:" + "3" * 64),
            dict(GOOD, repository="ghcr.io/o/hv:latest"), dict(GOOD, repository="docker.io/o/hv")):
    try:
        HV.require_published(dict(pin, **bad))
        check("a pin without digest + Id + gate runtime digest, with a tag, or off GHCR fails closed: %r" % bad, "usable", "refused")
    except SchedError:
        check("a pin without digest + Id + gate runtime digest, with a tag, or off GHCR fails closed", True, True)
ok = HV.require_published(dict(pin, **GOOD))
check("a published pin carries the publication record's gate runtime digest", ok["gate_runtime_sha256"], "3" * 64)
check("a published pin is referenced by manifest digest only, never a tag", ok["reference"], "ghcr.io/o/hv@sha256:" + "1" * 64)

# the verifier's input repository: data only, one commit
plan = HV.make_plan(procedure="prepare", base=A_BASE, revision=A_BASE, spec_path=SPEC, run_id="r", attempt_id="a",
                    plan_digest="0" * 64, bundle_sha256=HV.make_bundle(A, A_BASE, A_BASE, os.path.join(TMP, "p.bundle")))
irepo, isha = HV.input_repository(TMP, os.path.join(TMP, "p.bundle"), plan)
check("the verifier input repository holds exactly history.bundle and plan.json in one commit",
      (sh(irepo, "ls-tree", "--name-only", isha).split(), sh(irepo, "rev-list", "--count", isha)),
      (["history.bundle", "plan.json"], "1"))
check("the bundle holds exactly two heads (refs/wf/base, refs/wf/revision)",
      sorted(ln.split()[1] for ln in sh(A, "bundle", "list-heads", os.path.join(TMP, "p.bundle")).splitlines()),
      ["refs/wf/base", "refs/wf/revision"])
check("the run repository was not written (no refs/wf/*)", sh(A, "for-each-ref", "refs/wf/"), "")
for bad in ({"procedure": "execute"}, {"base": "x"}, {"spec_path": "../x"}, {"revision": A_REV}):
    kw = dict(procedure="prepare", base=A_BASE, revision=A_BASE, spec_path=SPEC, run_id="r", attempt_id="a",
              plan_digest="0" * 64, bundle_sha256="0" * 64)
    kw.update(bad)
    try:
        HV.make_plan(**kw)
        check("make_plan refuses %r" % bad, "made", "refused")
    except ValueError:
        check("make_plan refuses a malformed plan", True, True)

shutil.rmtree(TMP, ignore_errors=True)
print(f"forgesched-historyverify: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
