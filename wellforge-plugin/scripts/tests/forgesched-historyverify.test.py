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
SPEC_TEXT = "---\nprofile: native\n---\n# Demo\n\n- AC-1: works\n"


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
    r = subprocess.run([sys.executable, "-I", VERIFY, "--input", work, "--betterleaks", scanner or STUB, "--config", CONFIG],
                       capture_output=True, env=env, timeout=600)
    return r.returncode, r.stdout, plan


# ═══ a valid run: spec committed, base = the spec commit, execution adds conventional commits ════════════════════════
A = new_repo("a")
commit(A, "chore: init", {"README.md": "demo\n"})
A_BASE = commit(A, "docs: spec 0001", {SPEC: SPEC_TEXT})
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
      {"history": "pass", "predating": "pass", "secret-scan": "pass", "linear-history": "pass", "commit-lint": "pass"})
IMAGE_ID = "sha256:" + "ab" * 32
rec = HV.verdict_record(v, image_id=IMAGE_ID, gate_attempt_id="att-1", verifier_attempt_id="att-v1")
EXP = {"procedure": "verify", "base": A_BASE, "revision": A_REV, "plan_hash": plan["plan_hash"], "run_id": "run-1",
       "attempt_id": "att-1", "image_id": IMAGE_ID}
check("H1 the done gate accepts a bound, passing trusted verdict", HV.delegated_outcome(rec, EXP)[0], "accepted")

# ═══ H2: genuine predating work ═══════════════════════════════════════════════════════════════════════════════════
B = new_repo("b")
commit(B, "chore: init", {"README.md": "demo\n"})
commit(B, "docs: spec 0001", {SPEC: SPEC_TEXT})
B_BASE = commit(B, "feat: early work before prepare", {"src/early.txt": "early\n"})
rc, out, plan = run_verifier(B, B_BASE, B_BASE, "prepare")
v = HV.parse_output(out, plan)
want = FS._predating_work(os.path.join(B, SPEC), B, B_BASE, B_BASE)
check("H2 the host oracle (forge-state _predating_work) refuses", bool(want) and "work predates the prepared base" in want[0], True)
check("H2 prepare: the trusted verifier refuses predating work", v and v["checks"]["predating"]["result"], "fail")
check("H8 parity: the verifier's predating refusal is forge-state's, word for word", v and v["checks"]["predating"]["summary"],
      "; ".join(want)[:300])
rec = HV.verdict_record(v, image_id=IMAGE_ID, gate_attempt_id="att-1", verifier_attempt_id="att-v1")
check("H2 the done gate refuses (prepare semantics), never accepts",
      HV.delegated_outcome(rec, dict(EXP, procedure="prepare", base=B_BASE, revision=B_BASE, plan_hash=plan["plan_hash"]))[0],
      "refused")

# spec not committed before base (the other predating case), parity again
P = new_repo("p")
P_BASE = commit(P, "chore: init", {"README.md": "x\n"})
P_REV = commit(P, "docs: spec late", {SPEC: SPEC_TEXT})
rc, out, plan = run_verifier(P, P_BASE, P_REV, "verify")
v = HV.parse_output(out, plan)
want = FS._predating_work(os.path.join(P, SPEC), P, P_BASE, P_REV)
check("H8 parity: spec committed after base -> the same refusal as forge-state", v and v["checks"]["predating"]["summary"],
      "; ".join(want)[:300])
for repo, base, rev in ((A, A_BASE, A_REV), (B, B_BASE, B_BASE)):
    rc, out, plan = run_verifier(repo, base, rev, "verify" if base != rev else "prepare")
    v = HV.parse_output(out, plan)
    want = FS._predating_work(os.path.join(repo, SPEC), repo, base, rev)
    check("H8 parity on %s: pass/fail agrees with forge-state" % os.path.basename(repo),
          v and v["checks"]["predating"]["result"], "fail" if want else "pass")

# ═══ H8: the history builtins are native-gate.py's ═══════════════════════════════════════════════════════════════════
check("H8 commit-lint: the verifier's Conventional Commits rule is native-gate.py's",
      (VF.COMMIT_TYPES, VF.SUBJECT.pattern, VF.EXEMPT.pattern), (NG.COMMIT_TYPES, NG.SUBJECT.pattern, NG.EXEMPT.pattern))
check("H8 bookkeeping paths are forge-state's", [VF.bookkeeping(p, "specs/0001-demo") for p in
      ("specs/0001-demo/spec.md", "specs/0001-demo/x/y.md", ".forge/runs/r.json", "src/a.txt", "specs/0001-demo/a.txt")],
      [FS._bookkeeping_path(p, "specs/0001-demo") for p in
       ("specs/0001-demo/spec.md", "specs/0001-demo/x/y.md", ".forge/runs/r.json", "src/a.txt", "specs/0001-demo/a.txt")])
L = new_repo("l")
commit(L, "chore: init", {"README.md": "x\n"})
L_BASE = commit(L, "docs: spec 0001", {SPEC: SPEC_TEXT})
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
check("H8 D-NATCONT-1 unchanged: native stays host-only until the container gate runtime (P1) and H1/H7 exist",
      RQ.NATIVE_HISTORY_BACKENDS, ("host",))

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
          HV.delegated_outcome(rec, dict(EXP, base=H_BASE, revision=H_REV, plan_hash=plan["plan_hash"]))[0], "remediation")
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
with open(os.path.join(IMG_DIR, "betterleaks.toml"), "rb") as f:
    IMG_CFG = f.read()
with open(CONFIG, "rb") as f:
    check("the image's scanner configuration is the gates' configuration, byte for byte", IMG_CFG, f.read())
check("the Dockerfile checks the scanner configuration's sha256", hashlib.sha256(IMG_CFG).hexdigest().encode() in DF, True)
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
try:
    HV.require_published()
    check("an unpublished pin fails closed", "usable", "verification_unavailable")
except SchedError as e:
    check("an unpublished pin fails closed", (e.code, e.detail.get("reason")), ("verification_unavailable", "history_verifier_unpublished"))
for bad in ({"repository": "ghcr.io/o/hv", "manifest_digest": "sha256:" + "1" * 64, "image_id": None},
            {"repository": "ghcr.io/o/hv:latest", "manifest_digest": "sha256:" + "1" * 64, "image_id": "sha256:" + "2" * 64},
            {"repository": "docker.io/o/hv", "manifest_digest": "sha256:" + "1" * 64, "image_id": "sha256:" + "2" * 64}):
    try:
        HV.require_published(dict(pin, **bad))
        check("a pin without digest + Id, with a tag, or off GHCR fails closed: %r" % bad, "usable", "refused")
    except SchedError:
        check("a pin without digest + Id, with a tag, or off GHCR fails closed", True, True)
ok = HV.require_published(dict(pin, repository="ghcr.io/o/hv", manifest_digest="sha256:" + "1" * 64, image_id="sha256:" + "2" * 64))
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
