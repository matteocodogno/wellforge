#!/usr/bin/env python3
"""WellForge trusted history verifier (WF-008C I13; specs/20261211-controlled-egress/integration.md §4).

Runs INSIDE the pinned history-verifier image, launched by the runner, never by a worker: NetworkMode none, no grants, a
read-only root filesystem and an environment built from nothing. It reads DATA only: a directory holding `plan.json` (the
runner's plan: procedure, base, revision, spec path, run and attempt ids, plan hash, salt, the bundle's sha256) and
`history.bundle` (one git bundle the runner built from the run repository: the authorized base's whole ancestry and the
revision, nothing else). It executes nothing from that data: the repository is unbundled into a private BARE repository (no
checkout, so no `.gitattributes` filter or driver can run), git runs with no system, global or repository-chosen executable
configuration, and the secret scanner runs with the image's own configuration only.

    python3 -I verify.py --input <dir> [--plugin /opt/wellforge/gate] [--git git] [--betterleaks /usr/local/bin/betterleaks]

Output: exactly one JSON object on stdout (at most MAX_OUTPUT bytes), schema `wellforge.history-verdict/v1`:
  binding   what the verdict is about (procedure, base, revision, plan hash, run, attempt, bundle, scanner, config, this script)
  checks    {name: {result: pass | fail | incomplete, summary}} - prepare: history, predating; verify: history, predating,
            assessment, secret-scan, linear-history, commit-lint. `predating` and `assessment` are computed by the PLUGIN'S
            OWN forge-state.py (`--plugin`: the pinned gate runtime closure in the image, amendment I13-P1) in a private
            checkout of the revision: `native_assessment` and `native_history_rows`, the very rows the host native done
            gate applies (risk from base..revision, scope, diff, truncated history, predating work, authorization)
  findings  secret-scan findings: rule id, commit, path, line and an HMAC fingerprint under the run's salt. Never the secret,
            the match or the line's content (the scanner runs with --redact; those fields are dropped before output).
  repository_exclusions  every repository-controlled exclusion present in the scanned history (ignore files, scanner
            configuration files, allow comments). None of them is honoured: the scan runs without them, so a finding they
            would have hidden is reported as a finding (maintainer decision 2026-12-12).
  digest    sha256 over the canonical JSON of everything above.
Exit 0 when a verdict was emitted (whatever it says); 2 when the input itself is refused (then the object carries `error`).
The runner treats anything but a well-formed, bound verdict as `incomplete`, never as a pass.

The verifier's own code is standard library only; the assessment is the plugin's (with its pinned PyYAML). The semantics of
`linear-history` and `commit-lint` are native-gate.py `builtin`; the parity is a test (forgesched-historyverify.test.py, H8).
"""
import argparse
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import tempfile

SCHEMA = "wellforge.history-verdict/v1"
PLAN_SCHEMA = "wellforge.history-plan/v1"
MAX_OUTPUT = 64 * 1024
MAX_FINDINGS = 200
MAX_EXCLUSIONS = 100
MAX_BUNDLE = 2 * 1024 ** 3
GIT_TIMEOUT = 600
SCAN_TIMEOUT = 1800
_SHA = re.compile(r"^[0-9a-f]{40}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_SPEC = re.compile(r"^[A-Za-z0-9._/-]{1,256}$")
# native-gate.py (Conventional Commits) - kept identical; forgesched-historyverify.test.py asserts the equality
COMMIT_TYPES = ["feat", "fix", "docs", "style", "refactor", "perf", "test", "build", "ci", "chore", "revert"]
SUBJECT = re.compile(rf"^({'|'.join(COMMIT_TYPES)})(\([\w .,/-]+\))?(!)?: .+")
EXEMPT = re.compile(r"^(Merge |Revert |fixup!|squash!|amend!)")
EXCLUSION_FILES = (".gitleaksignore", ".betterleaksignore", ".gitleaks.toml", ".betterleaks.toml")
ALLOW_COMMENT = r"(gitleaks|betterleaks):allow"
ORDER = ("commit the spec on its own first, then run prepare: work before the spec's commit "
         "is the baseline, work after it is assessed")
# git with nothing ambient: no system or global configuration, no hooks, no protocol, no lazy fetch, no prompt
# the same hardening for the plugin's own git calls (forge-state runs `git -C <checkout> ...` with the process environment)
GIT_ENV_CONFIG = {"GIT_CONFIG_COUNT": "5", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": "/dev/null",
                  "GIT_CONFIG_KEY_1": "protocol.allow", "GIT_CONFIG_VALUE_1": "never",
                  "GIT_CONFIG_KEY_2": "core.fsmonitor", "GIT_CONFIG_VALUE_2": "false",
                  "GIT_CONFIG_KEY_3": "core.attributesFile", "GIT_CONFIG_VALUE_3": "/dev/null",
                  "GIT_CONFIG_KEY_4": "diff.external", "GIT_CONFIG_VALUE_4": ""}
GIT_FLAGS = ["-c", "core.hooksPath=/dev/null", "-c", "protocol.allow=never", "-c", "core.fsmonitor=false",
             "-c", "core.attributesFile=/dev/null", "-c", "diff.external=", "-c", "core.pager=cat",
             "-c", "log.showSignature=false", "-c", "gc.auto=0", "-c", "maintenance.auto=false"]


class Refused(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Git:
    def __init__(self, git, home):
        self.git = git
        self.env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": home, "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_ATTR_NOSYSTEM": "1",
                    "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0",
                    "GIT_NO_REPLACE_OBJECTS": "1"}

    def run(self, repo, *args, check=True, timeout=GIT_TIMEOUT):
        argv = [self.git] + GIT_FLAGS + (["-C", repo] if repo else []) + list(args)
        r = subprocess.run(argv, capture_output=True, env=self.env, timeout=timeout, stdin=subprocess.DEVNULL)
        if check and r.returncode != 0:
            return None
        return r.stdout.decode("utf-8", "replace")


def load_plan(input_dir):
    with open(os.path.join(input_dir, "plan.json"), "rb") as f:
        raw = f.read(65536 + 1)
    if len(raw) > 65536:
        raise Refused("plan_invalid", "plan.json is too large")
    try:
        plan = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Refused("plan_invalid", "plan.json is not JSON") from None
    want = {"schema", "procedure", "base", "revision", "spec_path", "run_id", "attempt_id", "plan_hash", "salt",
            "bundle_sha256"}
    if not isinstance(plan, dict) or set(plan) != want:
        raise Refused("plan_invalid", "plan.json has other fields than %s" % sorted(want))
    if plan["schema"] != PLAN_SCHEMA or plan["procedure"] not in ("prepare", "verify"):
        raise Refused("plan_invalid", "unknown plan schema or procedure")
    for k, rx in (("base", _SHA), ("revision", _SHA), ("plan_hash", _HEX64), ("salt", _HEX32), ("bundle_sha256", _HEX64),
                  ("run_id", _ID), ("attempt_id", _ID), ("spec_path", _SPEC)):
        if not isinstance(plan[k], str) or not rx.match(plan[k]):
            raise Refused("plan_invalid", "plan field %s is malformed" % k)
    if plan["spec_path"].startswith("/") or ".." in plan["spec_path"].split("/"):
        raise Refused("plan_invalid", "spec_path is repository-relative")
    if plan["procedure"] == "prepare" and plan["base"] != plan["revision"]:
        raise Refused("plan_invalid", "prepare judges the base itself (revision == base)")
    return plan


def bundle_header(path):
    """(prerequisites, heads) from the bundle's text header, read without git."""
    prereq, heads = [], []
    with open(path, "rb") as f:
        sig = f.readline()
        if sig not in (b"# v2 git bundle\n", b"# v3 git bundle\n"):
            raise Refused("bundle_invalid", "not a git bundle (v2/v3)")
        while True:
            line = f.readline(4096)
            if not line:
                raise Refused("bundle_invalid", "truncated bundle header")
            if line == b"\n":
                break
            if line.startswith(b"@"):          # v3 capability
                continue
            if line.startswith(b"-"):
                prereq.append(line[1:41].decode("ascii", "replace"))
            else:
                heads.append(line.decode("ascii", "replace").strip())
    return prereq, heads


def unbundle(git, bundle, work):
    """A private bare repository holding the bundle's objects and its refs. Returns (repo, refs) or raises Refused."""
    prereq, _heads = bundle_header(bundle)
    if prereq:
        # a bundle that needs commits it does not carry is a thin, incomplete history: never judged (H4)
        raise Refused("history_incomplete", "the bundle has %d prerequisite commit(s): the ancestry is incomplete" % len(prereq))
    repo = os.path.join(work, "repo.git")
    if git.run(None, "init", "--bare", "--quiet", "--template=", repo) is None:
        raise Refused("internal", "git init failed")
    if git.run(repo, "bundle", "verify", "--quiet", bundle) is None:
        raise Refused("bundle_invalid", "git bundle verify refused the bundle")
    out = git.run(repo, "bundle", "unbundle", bundle)
    if out is None:
        raise Refused("bundle_invalid", "git bundle unbundle failed")
    refs = {}
    for line in out.splitlines():
        sha, _, ref = line.strip().partition(" ")
        if not _SHA.match(sha) or not ref.startswith("refs/"):
            raise Refused("bundle_invalid", "unexpected bundle head")
        refs[ref] = sha
        if git.run(repo, "update-ref", ref, sha) is None:
            raise Refused("internal", "update-ref failed")
    return repo, refs


def check_history(git, repo, plan, refs):
    """The authorized ancestry is complete: base and revision are commits, every object reachable from them is present, the
    repository is not shallow, and the bundle carries no other heads."""
    want = {plan["base"], plan["revision"]}
    if set(refs.values()) - want or not want <= set(refs.values()):
        return {"result": "incomplete", "summary": "the bundle's heads are not exactly the base and the revision"}
    if os.path.exists(os.path.join(repo, "shallow")):
        return {"result": "incomplete", "summary": "the repository is shallow"}
    for sha in sorted(want):
        if (git.run(repo, "cat-file", "-t", sha) or "").strip() != "commit":
            return {"result": "incomplete", "summary": "%s is not a commit in the bundle" % sha[:12]}
    if git.run(repo, "rev-list", "--objects", "--missing=error", plan["base"], plan["revision"], "--") is None:
        return {"result": "incomplete", "summary": "an object of the authorized ancestry is missing"}
    n = (git.run(repo, "rev-list", "--count", plan["revision"], "--") or "").strip()
    return {"result": "pass", "summary": "complete ancestry: %s commit(s) reachable from the revision" % (n or "?")}


def bookkeeping(path, feature_rel):
    own = feature_rel.rstrip("/") + "/"
    if path.startswith(own):
        return "/" not in path[len(own):] and path.endswith(".md")
    return path.startswith(".forge/runs/")


def load_plugin(plugin):
    """(forge-state, native-gate) from the pinned gate runtime closure, loaded by path (nothing from the bundle)."""
    import importlib.util
    sp = importlib.util.spec_from_file_location("wf_native_gate", os.path.join(plugin, "scripts", "native-gate.py"))
    ng = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(ng)
    return ng.FS, ng


def checkout(git, repo, plan, work):
    """A private checkout of the revision (a linked worktree of the private repository). No filter, driver or hook can
    run: git has no system, global or repository-chosen configuration besides the hardening, and core.hooksPath is
    /dev/null. Returns the worktree path or None."""
    wt = os.path.join(work, "wt")
    if git.run(repo, "worktree", "add", "--quiet", "--detach", wt, plan["revision"]) is None:
        return None
    return wt


def assessment(fs, ng, wt, plan, procedure):
    """(predating refusals, history rows, policy version) computed by the plugin's own forge-state at the revision."""
    feature = os.path.basename(os.path.dirname(plan["spec_path"]))
    spec, rel, fm, _text = ng.find_feature(wt, feature)
    if rel.replace(os.sep, "/") != os.path.dirname(plan["spec_path"]):
        return ["the plan's spec is not the feature's spec"], [("incomplete", "the plan's spec is not the feature's spec")], None
    a = fs.native_assessment(spec, fm, wt, rel)
    if procedure == "prepare":
        head = plan["revision"]
        pre = a.get("predates") or (fs._predating_work(spec, wt, head) if not fm.get("base") else [])
        if a.get("history"):
            pre = ["history incomplete: " + a["history"]]
        return pre, [], a.get("policy")
    rows = list(fs.native_history_rows(a))
    if fm.get("base") != plan["base"]:
        rows.append(("incomplete", "the spec's prepared base is not the authorized base the runner recorded"))
    return list(a.get("predates") or []), rows, a.get("policy")


def predating(git, repo, plan):
    """forge-state.py `_predating_work(spec, root, base, at=revision)`, on the bare repository (kept as the plugin-free
    cross-check; the verdict uses the plugin's own result)."""
    base, at, rel = plan["base"], plan["revision"], plan["spec_path"]
    if git.run(repo, "merge-base", "--is-ancestor", base, at) is None:
        return ["base is not an ancestor of the judged revision"]
    created = (git.run(repo, "log", "--diff-filter=A", "--format=%H", at, "--", rel) or "").split()
    if not created or git.run(repo, "merge-base", "--is-ancestor", created[-1], base) is None:
        return [f"spec.md was not committed before base — {ORDER}"]
    feature_rel = os.path.dirname(rel)
    own = git.run(repo, "show", "--no-textconv", "--no-ext-diff", "-z", "--no-renames", "--name-only", "--format=", created[-1])
    out = git.run(repo, "diff", "--no-textconv", "--no-ext-diff", "-z", "--no-renames", "--name-only", created[-1], base, "--")
    if own is None or out is None:
        return ["git could not list the work between the spec's first commit and base"]
    early = [p for p in dict.fromkeys((own + "\0" + out).split("\0")) if p and not bookkeeping(p, feature_rel)]
    return [f"work predates the prepared base: {', '.join(early[:5])} — {ORDER}"] if early else []


def linear_history(git, repo, plan):
    rng = "%s..%s" % (plan["base"], plan["revision"])
    merges = git.run(repo, "rev-list", "--merges", rng, "--")
    if merges is None:
        return {"result": "incomplete", "summary": "git cannot list %s" % rng}
    bad = merges.split()
    return {"result": "fail" if bad else "pass", "summary": "%d merge commit(s) in %s" % (len(bad), rng)}


def commit_lint(git, repo, plan):
    rng = "%s..%s" % (plan["base"], plan["revision"])
    log = git.run(repo, "log", "--format=%s", rng, "--")
    if log is None:
        return {"result": "incomplete", "summary": "git cannot list %s" % rng}
    bad = [s for s in log.splitlines() if s and not EXEMPT.match(s) and not SUBJECT.match(s)]
    if bad:
        return {"result": "fail", "summary": ("%d non-conventional subject(s)" % len(bad))}
    return {"result": "pass", "summary": "%d subject(s) conform" % len(log.splitlines())}


def exclusions(git, repo, plan):
    """Every repository-controlled exclusion in the scanned history: recorded, never honoured."""
    out = []
    specs = [":(glob)**/" + n for n in EXCLUSION_FILES]
    log = git.run(repo, "log", "--format=%x01%H", "--name-only", "--no-renames", plan["revision"], "--", *specs) or ""
    commit = None
    for line in log.splitlines():
        if line.startswith("\x01"):
            commit = line[1:]
        elif line.strip() and commit:
            out.append({"kind": "file", "commit": commit, "path": line.strip()[:256]})
    allow = git.run(repo, "log", "--format=%H", "--no-textconv", "--no-ext-diff", "-G", ALLOW_COMMENT, "-E",
                    plan["revision"], "--") or ""
    out += [{"kind": "allow-comment", "commit": c, "path": None} for c in allow.split() if _SHA.match(c)]
    return out


def secret_scan(git, repo, plan, betterleaks, config, work):
    """betterleaks over every commit reachable from the revision, with the image's configuration ONLY: an explicit --config
    (so no repository `.betterleaks.toml`/`.gitleaks.toml`), the ignore path pointed at an empty private directory (so no
    `.gitleaksignore`/`.betterleaksignore`), --ignore-gitleaks-allow (so no allow comment), no baseline, --redact. Returns
    (check, findings)."""
    empty = os.path.join(work, "empty")
    os.makedirs(empty, mode=0o700, exist_ok=True)
    report = os.path.join(work, "report.json")
    argv = [betterleaks, "git", repo, "--config", config, "--gitleaks-ignore-path", empty, "--ignore-gitleaks-allow",
            "--redact", "--no-banner", "--no-color", "--log-level", "error", "--report-format", "json",
            "--report-path", report, "--exit-code", "0", "--log-opts=--full-history %s" % plan["revision"]]
    env = dict(git.env)
    try:
        r = subprocess.run(argv, cwd=empty, capture_output=True, env=env, timeout=SCAN_TIMEOUT, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"result": "incomplete", "summary": "the scanner could not run (%s)" % type(e).__name__}, []
    if r.returncode != 0:
        return {"result": "incomplete", "summary": "the scanner exited %d" % r.returncode}, []
    try:
        with open(report, "rb") as f:
            raw = json.loads(f.read().decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {"result": "incomplete", "summary": "the scanner wrote no readable report"}, []
    if not isinstance(raw, list):
        return {"result": "incomplete", "summary": "the scanner report is not a list"}, []
    key = bytes.fromhex(plan["salt"])
    findings = []
    for f in raw:
        if not isinstance(f, dict):
            return {"result": "incomplete", "summary": "a scanner finding is malformed"}, []
        secret = f.get("Secret") if isinstance(f.get("Secret"), str) else ""
        commit = str(f.get("Commit") or "")
        path = str(f.get("File") or "")
        rule = str(f.get("RuleID") or "")
        line = f.get("StartLine") if isinstance(f.get("StartLine"), int) else 0
        if not _SHA.match(commit):
            commit = "unknown"
        if (secret and secret != "REDACTED" and secret in path) or not path.isprintable() or len(path) > 256:
            path = "<withheld>"
        if not re.match(r"^[A-Za-z0-9._:-]{1,96}$", rule):
            rule = "<withheld>"
        fp = hmac.new(key, ("%s:%s:%s:%d" % (commit, path, rule, line)).encode("utf-8"), hashlib.sha256).hexdigest()[:32]
        findings.append({"rule": rule, "commit": commit, "path": path, "line": line, "fingerprint": fp})
    findings.sort(key=lambda x: (x["commit"], x["path"], x["line"], x["rule"]))
    check = {"result": "fail" if findings else "pass",
             "summary": "%d finding(s) over the revision's whole history" % len(findings)}
    return check, findings


def emit(obj):
    body = dict(obj)
    body["digest"] = hashlib.sha256(canonical({k: v for k, v in body.items() if k != "digest"})).hexdigest()
    data = canonical(body)
    if len(data) > MAX_OUTPUT:
        raise Refused("output_too_large", "the verdict exceeds %d bytes" % MAX_OUTPUT)
    sys.stdout.write(data.decode("ascii") + "\n")
    sys.stdout.flush()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="verify.py")
    ap.add_argument("--input", required=True)
    ap.add_argument("--git", default="git")
    ap.add_argument("--betterleaks", default="/usr/local/bin/betterleaks")
    ap.add_argument("--plugin", default="/opt/wellforge/gate")
    ap.add_argument("--config", default=None, help="default: <plugin>/config/gates/betterleaks.toml")
    args = ap.parse_args(argv)
    # absolute: git runs with -C in private repositories, where a relative `--input .` (the image's argv) would not resolve
    args.input, args.plugin = os.path.abspath(args.input), os.path.abspath(args.plugin)
    if args.config is None:
        args.config = os.path.join(args.plugin, "config", "gates", "betterleaks.toml")
    try:
        plan = load_plan(args.input)
        bundle = os.path.join(args.input, "history.bundle")
        st = os.lstat(bundle)
        if not os.path.isfile(bundle) or os.path.islink(bundle) or st.st_size > MAX_BUNDLE:
            raise Refused("bundle_invalid", "history.bundle is not a regular file within the size bound")
        bundle_sha = sha256_file(bundle)
        if bundle_sha != plan["bundle_sha256"]:
            raise Refused("bundle_mismatch", "the bundle is not the one the plan names")
        scanner_sha = sha256_file(args.betterleaks) if plan["procedure"] == "verify" else None
        config_sha = sha256_file(args.config) if plan["procedure"] == "verify" else None
        work = tempfile.mkdtemp(prefix="hv-")
        git = Git(args.git, os.path.join(work, "home"))
        os.makedirs(git.env["HOME"], mode=0o700)
        binding = {"procedure": plan["procedure"], "base": plan["base"], "revision": plan["revision"],
                   "spec_path": plan["spec_path"], "plan_hash": plan["plan_hash"], "run_id": plan["run_id"],
                   "attempt_id": plan["attempt_id"], "bundle_sha256": bundle_sha, "scanner_sha256": scanner_sha,
                   "config_sha256": config_sha, "verifier_sha256": sha256_file(os.path.abspath(__file__)),
                   "policy_version": None}
        try:
            repo, refs = unbundle(git, bundle, work)
        except Refused as e:
            if e.code != "history_incomplete":
                raise
            emit({"schema": SCHEMA, "binding": binding, "checks": {"history": {"result": "incomplete", "summary": str(e)}},
                  "findings": [], "findings_total": 0, "repository_exclusions": []})
            return 0
        checks = {"history": check_history(git, repo, plan, refs)}
        findings, excl = [], []
        if checks["history"]["result"] == "pass":
            wt = checkout(git, repo, plan, work)
            if wt is None:
                checks["history"] = {"result": "incomplete", "summary": "the revision could not be checked out privately"}
            else:
                os.environ.clear()
                os.environ.update(git.env)
                os.environ.update(GIT_ENV_CONFIG)
                fs, ng = load_plugin(args.plugin)
                try:
                    refusals, rows, binding["policy_version"] = assessment(fs, ng, wt, plan, plan["procedure"])
                except SystemExit as e:          # find_feature: no or several specs for the feature
                    refusals, rows = [str(e)[:200]], [("incomplete", str(e)[:200])]
                checks["predating"] = {"result": "fail" if refusals else "pass",
                                       "summary": "; ".join(refusals)[:300] if refusals else "no work predates the base"}
                if plan["procedure"] == "verify":
                    kinds = {k for k, _m in rows}
                    checks["assessment"] = {"result": "incomplete" if "incomplete" in kinds else "fail" if rows else "pass",
                                            "summary": ("; ".join(m for _k, m in rows)[:300] if rows else
                                                        "risk, scope, diff and authorization hold from base to revision")}
        if checks["history"]["result"] == "pass":
            if plan["procedure"] == "verify":
                excl = exclusions(git, repo, plan)
                checks["secret-scan"], findings = secret_scan(git, repo, plan, args.betterleaks, args.config, work)
                checks["linear-history"] = linear_history(git, repo, plan)
                checks["commit-lint"] = commit_lint(git, repo, plan)
        emit({"schema": SCHEMA, "binding": binding, "checks": checks, "findings": findings[:MAX_FINDINGS],
              "findings_total": len(findings), "repository_exclusions": excl[:MAX_EXCLUSIONS]})
        return 0
    except Refused as e:
        sys.stdout.write(canonical({"schema": SCHEMA, "error": e.code, "message": str(e)[:300]}).decode("ascii") + "\n")
        return 2
    except (OSError, subprocess.SubprocessError) as e:
        sys.stdout.write(canonical({"schema": SCHEMA, "error": "internal", "message": type(e).__name__}).decode("ascii") + "\n")
        return 2


if __name__ == "__main__":
    sys.exit(main())
