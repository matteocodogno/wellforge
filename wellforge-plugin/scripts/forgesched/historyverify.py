"""Trusted runner-side history verification (WF-008C I13; specs/20261211-controlled-egress/integration.md §4).

Isolated (container) workers receive a depth-1 source bundle, so the native gate's HISTORY checks cannot be judged inside
them. I13 moves them to a trusted boundary the runner owns: a dedicated history-verifier container, launched by the runner from
the pinned image `HISTORY_VERIFIER_IMAGE` (adapters/history-verifier-image), NetworkMode none, no grants, read-only root, given
DATA only (one git bundle of the authorized ancestry plus the revision, and the runner's plan). This module is the runner's
half:

* `require_published()` - the pin. Until the image is published (manifest digest and Id recorded from the authorized
  publication workflow) every use fails closed with `verification_unavailable` / `history_verifier_unpublished`.
* `ancestry_gap(repo, revs)` - H4 before anything is judged: a shallow, partial (promisor) or object-incomplete run
  repository is refused `history_incomplete`.
* `make_bundle(repo, base, revision, dest)` - the bundle holds the base's whole ancestry and the revision and nothing else
  (no other refs, no other runs' objects), built in a private scratch repository that borrows the run repository's objects
  read-only; the run repository is never written.
* `make_plan(...)` / `plan_hash(...)` - the plan document the verifier reads (never the worker's workspace).
* `input_repository(dir, bundle, plan)` - one private repository whose single commit holds `history.bundle` and `plan.json`:
  the DATA the verifier attempt receives as its workspace, through WF-008A's ordinary depth-1 provisioning (no new WF-008A
  input path). See OPEN below.
* `parse_output(stdout, plan)` - the verifier's stdout, strictly: schema, size, keys, value shapes, the digest, and the
  binding against the plan. Anything else is `None` (the caller records `incomplete`).
* `verdict_record(parsed, image_id=...)` / `binding_digest(record)` - the record the runner stores beside the gate step, bound
  to base, revision, plan hash, run, attempt, the verifier image Id, the scanner and configuration digests, the bundle.
* `delegated_outcome(record, expected)` - the done gate's half: `accepted` only when the record's binding recomputes, every
  field equals what the STORE says (never the worker's claim), and every delegated check is `pass`; a missing, unbound,
  stale or mismatched verdict is `incomplete`; a failing history check is `remediation` (`secret-scan`, `linear-history`,
  `commit-lint`) or `refused` (`predating`).

Worker-written material (`.forge/runs/*`, a verdict-shaped file, a worker's own scan or `history_gap`) never reaches any of
these functions: the only input is what the runner built and what the verifier container printed.

OPEN (recorded in integration.md §4.4, not decided here):
* P1 - the native gate attempt itself has no runtime on the container backend (its argv is a host path to native-gate.py and
  the worker images carry neither the plugin nor its dependencies), and its risk/scope assessment diffs base..HEAD, which a
  depth-1 checkout does not hold. Until that is designed, D-NATCONT-1 stays and `request.NATIVE_HISTORY_BACKENDS` is
  `("host",)`.
* P2 - the verifier container is meant to run as an ordinary fenced WF-008A attempt (`verifier_request`), whose workspace
  is `input_repository`'s data commit; WF-008A's worker uid is 10001, so the image runs as 10001, not the 10002 of the
  first design. Wiring that attempt into the supervisor follows P1.

Standard library only.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile

from . import SchedError

PLAN_SCHEMA = "wellforge.history-plan/v1"
VERDICT_SCHEMA = "wellforge.history-verdict/v1"
RECORD_SCHEMA = "wellforge.history-verdict-record/v1"
MAX_OUTPUT = 64 * 1024
MAX_FINDINGS = 200
DELEGATED = {"prepare": ("history", "predating"),
             "verify": ("history", "predating", "assessment", "secret-scan", "linear-history", "commit-lint")}
REFUSING = ("predating",)              # a failing check that refuses (prepare's semantics); the others ask for remediation
# `assessment` is forge-state's `native_history_rows` at the revision (risk from base..revision, scope, diff, truncated
# history, predating work, authorization since prepare): `incomplete` when any row is, `fail` when only remediation rows

# The pinned trusted image (adapters/history-verifier-image/definition.json; forgesched-historyverify.test.py asserts the equality).
# `manifest_digest` and `image_id` are recorded from the authorized publication workflow; None = unpublished = unusable.
HISTORY_VERIFIER_IMAGE = {"base_image": "python:3.12-slim",
                          "base_image_digest": "sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016",
                          "dockerfile_sha256": "f1fbae987aca68627931075aa284b51b925cb4cae5022bcd11c8e02770281029",
                          "packages": ("ca-certificates", "git"),
                          "betterleaks": {"version": "1.9.0",
                                          "linux_arm64_sha256": "1d39116e0a58dc94574715e2aa12a2dbd5062f193eee3fec011fef6ba06bd13b",
                                          "linux_x64_sha256": "f8b185a39ffcece2a1ca82bf3a4e7435cd81963ffd16b7a9128daf75f35f6de7"},
                          "verifier_path": "/opt/wellforge/verify.py",
                          "interpreter": "/usr/local/bin/python3.12",   # the gate runtime closure's pinned interpreter
                          "plugin_path": "/opt/wellforge/gate",          # the closure; the scanner config is its gates/betterleaks.toml
                          "user": "10001:10001",
                          "platform": "linux/arm64",
                          "repository": "ghcr.io/matteocodogno/wellforge-wf008c-history-verifier",
                          "manifest_digest": "sha256:7f35cb4addf777c41dab04529a8feaa4fe2668d123bf64e17cfdb34bbc6dd9da",
                          "image_id": "sha256:15ba49f3c62cf816aa7f28af4a166649f50304fc56c1c1a4d5c4d510de68162e",
                          "gate_runtime_sha256": "6333a51b496e0ac5cea0ef093857708277445e4c8ea01378209488be6dcf888a"}   # the publication record's closure digest (I13-P1), with the Id

_SHA = re.compile(r"^[0-9a-f]{40}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_SPEC = re.compile(r"^[A-Za-z0-9._/-]{1,256}$")
_RULE = re.compile(r"^([A-Za-z0-9._:-]{1,96}|<withheld>)$")
RESULTS = ("pass", "fail", "incomplete")
_GIT_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_ATTR_NOSYSTEM": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_REPLACE_OBJECTS": "1"}
_GIT_FLAGS = ["-c", "core.hooksPath=/dev/null", "-c", "protocol.allow=never", "-c", "core.fsmonitor=false",
              "-c", "core.attributesFile=/dev/null", "-c", "gc.auto=0", "-c", "maintenance.auto=false"]


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _unavailable(reason, message, **detail):
    return SchedError("verification_unavailable", message, dict(detail, reason=reason))


def require_published(pin=None):
    """The pinned image reference `ghcr...@sha256:<manifest>` and its Id, or `verification_unavailable`."""
    pin = HISTORY_VERIFIER_IMAGE if pin is None else pin
    md, iid, ref, grt = pin.get("manifest_digest"), pin.get("image_id"), pin.get("repository"), pin.get("gate_runtime_sha256")
    if not (isinstance(md, str) and _IMAGE_ID.match(md) and isinstance(iid, str) and _IMAGE_ID.match(iid)
            and isinstance(ref, str) and ref.startswith("ghcr.io/") and "@" not in ref and ":" not in ref.rsplit("/", 1)[-1]
            and isinstance(grt, str) and _HEX64.match(grt)):
        raise _unavailable("history_verifier_unpublished",
                           "the trusted history-verifier image is not published: no pinned manifest digest and Id "
                           "(integration.md §5.3); history-dependent native verification is unavailable on isolated backends")
    return {"reference": "%s@%s" % (ref, md), "manifest_digest": md, "image_id": iid, "gate_runtime_sha256": grt}


def _git(repo, *args, check=True, env=None, timeout=600):
    r = subprocess.run(["git"] + _GIT_FLAGS + ["-C", repo] + list(args), capture_output=True, text=True,
                       env=dict(_GIT_ENV, HOME=os.devnull, **(env or {})), timeout=timeout, stdin=subprocess.DEVNULL)
    if check and r.returncode != 0:
        return None
    return r.stdout


def ancestry_gap(repo, revs):
    """None when every object reachable from `revs` is present in `repo` and it is neither shallow nor a partial clone; else
    why not (H4: never judged, refused `history_incomplete` by the caller)."""
    for r in revs:
        if not isinstance(r, str) or not _SHA.match(r):
            return "a revision is not a full commit sha"
    gitdir = (_git(repo, "rev-parse", "--path-format=absolute", "--git-dir") or "").strip()
    if not gitdir:
        return "not a git repository"
    if os.path.exists(os.path.join(gitdir, "shallow")):
        return "the run repository is shallow"
    cfg = _git(repo, "config", "--get-regexp", r"^(remote\..*\.promisor|extensions\.partialclone)$", check=False) or ""
    if cfg.strip():
        return "the run repository is a partial clone"
    pack = os.path.join(gitdir, "objects", "pack")
    if os.path.isdir(pack) and any(n.endswith(".promisor") for n in os.listdir(pack)):
        return "the run repository holds promisor packs"
    if _git(repo, "rev-list", "--objects", "--missing=error", *revs, "--") is None:
        return "an object of the authorized ancestry is missing"
    return None


def make_bundle(repo, base, revision, dest):
    """`dest` <- a bundle with exactly two heads, refs/wf/base and refs/wf/revision, and every object reachable from them.
    Built in a private scratch repository that borrows `repo`'s objects through `objects/info/alternates` (read-only; `repo`
    is never written). Returns the bundle's sha256. Raises `history_incomplete` when the ancestry is not complete."""
    gap = ancestry_gap(repo, (base, revision))
    if gap:
        raise SchedError("history_incomplete", "the authorized ancestry is not complete: " + gap, {"reason": "history_incomplete"})
    gitdir = (_git(repo, "rev-parse", "--path-format=absolute", "--git-dir") or "").strip()
    scratch = tempfile.mkdtemp(prefix="hv-bundle-")
    try:
        if _git(scratch, "init", "--bare", "--quiet", "--template=", ".") is None:
            raise SchedError("internal", "git init failed", {})
        with open(os.path.join(scratch, "objects", "info", "alternates"), "w") as f:
            f.write(os.path.join(gitdir, "objects") + "\n")
        for ref, sha in (("refs/wf/base", base), ("refs/wf/revision", revision)):
            if _git(scratch, "update-ref", ref, sha) is None:
                raise SchedError("history_incomplete", "%s is not in the run repository" % sha[:12], {"reason": "history_incomplete"})
        if _git(scratch, "bundle", "create", "--quiet", dest, "refs/wf/base", "refs/wf/revision") is None:
            raise SchedError("internal", "git bundle create failed", {})
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    h = hashlib.sha256()
    with open(dest, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def plan_hash(plan_fields):
    """The digest of what the run authorized for this gate (the compiled plan's relevant fields), given by the caller."""
    return hashlib.sha256(canonical(plan_fields)).hexdigest()


def make_plan(*, procedure, base, revision, spec_path, run_id, attempt_id, plan_digest, bundle_sha256, salt=None):
    plan = {"schema": PLAN_SCHEMA, "procedure": procedure, "base": base, "revision": revision, "spec_path": spec_path,
            "run_id": run_id, "attempt_id": attempt_id, "plan_hash": plan_digest, "salt": salt or secrets.token_hex(16),
            "bundle_sha256": bundle_sha256}
    if procedure not in DELEGATED:
        raise ValueError("procedure is prepare or verify")
    for k, rx in (("base", _SHA), ("revision", _SHA), ("plan_hash", _HEX64), ("salt", _HEX32), ("bundle_sha256", _HEX64),
                  ("run_id", _ID), ("attempt_id", _ID), ("spec_path", _SPEC)):
        if not isinstance(plan[k], str) or not rx.match(plan[k]):
            raise ValueError("plan field %s is malformed" % k)
    if spec_path.startswith("/") or ".." in spec_path.split("/"):
        raise ValueError("spec_path is repository-relative")
    if procedure == "prepare" and base != revision:
        raise ValueError("prepare judges the base itself")
    return plan


def input_repository(parent, bundle_path, plan):
    """A private repository whose one commit holds `history.bundle` and `plan.json`: the verifier attempt's workspace (data
    only; nothing in it is executed). Returns (repo path, commit sha)."""
    repo = tempfile.mkdtemp(prefix="hv-input-", dir=parent)
    env = {"GIT_AUTHOR_NAME": "wellforge-runner", "GIT_AUTHOR_EMAIL": "runner@wellforge.invalid",
           "GIT_COMMITTER_NAME": "wellforge-runner", "GIT_COMMITTER_EMAIL": "runner@wellforge.invalid",
           "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"}
    if _git(repo, "init", "--quiet", "--template=", ".") is None:
        raise SchedError("internal", "git init failed", {})
    shutil.copyfile(bundle_path, os.path.join(repo, "history.bundle"))
    with open(os.path.join(repo, "plan.json"), "wb") as f:
        f.write(canonical(plan))
    if (_git(repo, "add", "--", "history.bundle", "plan.json", env=env) is None
            or _git(repo, "commit", "--quiet", "--no-verify", "-m", "history verifier input", env=env) is None):
        raise SchedError("internal", "could not commit the verifier input", {})
    return repo, _git(repo, "rev-parse", "HEAD").strip()


def verifier_argv(pin=None):
    pin = HISTORY_VERIFIER_IMAGE if pin is None else pin
    return [pin["interpreter"], "-I", pin["verifier_path"], "--input", ".", "--plugin", pin["plugin_path"]]


# ── the verifier's output ────────────────────────────────────────────────────────────────────────────
_BINDING_KEYS = {"procedure", "base", "revision", "spec_path", "plan_hash", "run_id", "attempt_id", "bundle_sha256",
                 "scanner_sha256", "config_sha256", "verifier_sha256", "policy_version"}
_TOP = {"schema", "binding", "checks", "findings", "findings_total", "repository_exclusions", "digest"}


def _summary_ok(s):
    return isinstance(s, str) and len(s) <= 300 and s.isprintable()


def parse_output(stdout, plan):
    """The verifier's verdict, or None. Strict: one JSON object, at most MAX_OUTPUT bytes, exactly the schema's keys, every
    value shaped, the digest recomputed, and the binding equal to `plan` (procedure, base, revision, spec, plan hash, run,
    attempt, bundle). The runner re-checks what the verifier promised: no field can carry more than its schema allows."""
    if isinstance(stdout, str):
        stdout = stdout.encode("utf-8", "replace")
    if not isinstance(stdout, (bytes, bytearray)) or len(stdout) > MAX_OUTPUT + 1:
        return None
    text = bytes(stdout).strip()
    if b"\n" in text:
        return None
    try:
        v = json.loads(text.decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(v, dict) or set(v) != _TOP or v["schema"] != VERDICT_SCHEMA:
        return None
    b = v["binding"]
    if not isinstance(b, dict) or set(b) != _BINDING_KEYS:
        return None
    for k in ("procedure", "base", "revision", "spec_path", "plan_hash", "run_id", "attempt_id", "bundle_sha256"):
        if b[k] != plan[k if k != "plan_hash" else "plan_hash"]:
            return None
    if not isinstance(b["verifier_sha256"], str) or not _HEX64.match(b["verifier_sha256"]):
        return None
    pv = b["policy_version"]
    if not (pv is None or (isinstance(pv, (str, int)) and not isinstance(pv, bool) and len(str(pv)) <= 64
                           and str(pv).isprintable())):
        return None
    for k in ("scanner_sha256", "config_sha256"):
        if not (b[k] is None and plan["procedure"] == "prepare") and not (isinstance(b[k], str) and _HEX64.match(b[k])):
            return None
    checks = v["checks"]
    if not isinstance(checks, dict) or not checks or not set(checks) <= set(DELEGATED[plan["procedure"]]):
        return None
    for name, c in checks.items():
        if not isinstance(c, dict) or set(c) != {"result", "summary"} or c["result"] not in RESULTS or not _summary_ok(c["summary"]):
            return None
    f = v["findings"]
    if (not isinstance(f, list) or len(f) > MAX_FINDINGS or not isinstance(v["findings_total"], int)
            or isinstance(v["findings_total"], bool) or v["findings_total"] < len(f)):
        return None
    for x in f:
        if (not isinstance(x, dict) or set(x) != {"rule", "commit", "path", "line", "fingerprint"}
                or not (isinstance(x["rule"], str) and _RULE.match(x["rule"]))
                or not (isinstance(x["commit"], str) and (_SHA.match(x["commit"]) or x["commit"] == "unknown"))
                or not (isinstance(x["path"], str) and len(x["path"]) <= 256 and x["path"].isprintable())
                or not (isinstance(x["line"], int) and not isinstance(x["line"], bool) and 0 <= x["line"] < 10 ** 9)
                or not (isinstance(x["fingerprint"], str) and _HEX32.match(x["fingerprint"]))):
            return None
    ex = v["repository_exclusions"]
    if not isinstance(ex, list) or len(ex) > 100:
        return None
    for x in ex:
        if (not isinstance(x, dict) or set(x) != {"kind", "commit", "path"} or x["kind"] not in ("file", "allow-comment")
                or not (isinstance(x["commit"], str) and _SHA.match(x["commit"]))
                or not (x["path"] is None or (isinstance(x["path"], str) and len(x["path"]) <= 256 and x["path"].isprintable()))):
            return None
    if hashlib.sha256(canonical({k: val for k, val in v.items() if k != "digest"})).hexdigest() != v["digest"]:
        return None
    if "secret-scan" in checks and checks["secret-scan"]["result"] == "pass" and v["findings_total"]:
        return None
    return v


def binding_digest(record):
    return hashlib.sha256(canonical({k: val for k, val in record.items() if k != "binding_digest"})).hexdigest()


def verdict_record(parsed, *, image_id, gate_attempt_id, verifier_attempt_id):
    """What the runner stores beside the gate step (WF-007 store, same transaction): the verdict, plus who ran it."""
    if not isinstance(image_id, str) or not _IMAGE_ID.match(image_id):
        raise ValueError("the verifier image Id is sha256:<64 hex>")
    b = parsed["binding"]
    rec = {"schema": RECORD_SCHEMA, "procedure": b["procedure"], "base": b["base"], "revision": b["revision"],
           "spec_path": b["spec_path"], "plan_hash": b["plan_hash"], "run_id": b["run_id"], "attempt_id": b["attempt_id"],
           "gate_attempt_id": gate_attempt_id, "verifier_attempt_id": verifier_attempt_id, "image_id": image_id,
           "bundle_sha256": b["bundle_sha256"], "scanner_sha256": b["scanner_sha256"], "config_sha256": b["config_sha256"],
           "verifier_sha256": b["verifier_sha256"], "policy_version": b["policy_version"], "verdict_digest": parsed["digest"],
           "checks": {k: c["result"] for k, c in sorted(parsed["checks"].items())},
           "findings_total": parsed["findings_total"], "exclusions_total": len(parsed["repository_exclusions"])}
    rec["binding_digest"] = binding_digest(rec)
    return rec


def delegated_outcome(record, expected):
    """The done gate's decision on the delegated history checks of one gate step: (outcome, why).
    `expected` comes from the STORE and the runner's own plugin (procedure, base, revision, plan_hash, run_id, attempt_id = the
    gate attempt, image_id = the pin's, policy_version = the runner's risk policy version, and optionally scanner/config
    digests). accepted | remediation | refused | incomplete."""
    if not isinstance(record, dict) or record.get("schema") != RECORD_SCHEMA:
        return "incomplete", "no trusted verdict"
    if record.get("binding_digest") != binding_digest(record):
        return "incomplete", "the verdict's binding does not recompute"
    for k in ("procedure", "base", "revision", "plan_hash", "run_id", "policy_version"):
        if record.get(k) != expected.get(k):
            return "incomplete", "the verdict is bound to another %s" % k
    if record.get("gate_attempt_id") != expected.get("attempt_id") or record.get("attempt_id") != expected.get("attempt_id"):
        return "incomplete", "the verdict is bound to another attempt"
    if record.get("image_id") != expected.get("image_id"):
        return "incomplete", "the verdict was not produced by the pinned verifier image"
    for k in ("scanner_sha256", "config_sha256", "verifier_sha256"):
        if expected.get(k) is not None and record.get(k) != expected[k]:
            return "incomplete", "the verdict's %s is not the pinned one" % k
    want = DELEGATED.get(record.get("procedure"), ())
    checks = record.get("checks") or {}
    missing = [c for c in want if c not in checks]
    if missing:
        return "incomplete", "no trusted result for %s" % ", ".join(missing)
    if any(checks[c] == "incomplete" for c in want):
        return "incomplete", "a delegated check is incomplete: %s" % ", ".join(c for c in want if checks[c] == "incomplete")
    failing = [c for c in want if checks[c] == "fail"]
    if any(c in REFUSING for c in failing):
        return "refused", "the trusted verifier refused: %s" % ", ".join(failing)
    if failing:
        return "remediation", "the trusted verifier failed: %s" % ", ".join(failing)
    return "accepted", "every delegated history check passed"


def salted(salt_hex, text):
    return hmac.new(bytes.fromhex(salt_hex), text.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
