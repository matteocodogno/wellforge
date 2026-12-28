"""The node's production wiring of the scheduler (WF-008C, decisions.md "Installed-node integration closure", G-A).

The node service (`service.target_scheduler`) builds, with `build`, what WF-009's scheduler needs to dispatch a run and hands
it to `forgesched.autonomous.configure`. forgesched never imports forgenode (AC-9): every capability is injected, as data or
as a callable, and each is built from ROOT-OWNED deployment state or from the service's own protected records, never from a
file an operator or a worker could write:

| capability | source of truth | absent or invalid |
|---|---|---|
| `container` | `node.json`'s runtime for the configured socket (WF-008A, written by `register-runtime`); the release's image definitions (`<rel>/wellforge/*/definition.json`, root) and their publication pins; the protected provenance records `<state>/images/` (owner-only, written by `image pull` / `derive-harness`, verified again by WF-008A at every launch) | no worker image: no container execution at all; no history verifier: native on the container backend refused at submit; no derived harness image: the Claude Code API-key mode refused |
| controlled-egress probe | the root catalogue `<etc>/egress.json` and the WF-008A enforcement pin, re-read at every call (forgenode.egress) | the capability is unavailable, with the reason and the fix |
| `credentials` | the service's in-memory `Vault`, loaded once at start by systemd (`LoadCredentialEncrypted=`) | a missing slot yields nothing: an attempt that needs it is refused `credential_unavailable` by WF-008A; the service stays up |
| `authorizations` | `<etc>/attempt-authorizations/` (root 0755, records root 0644: forgenode.authorizations), read at every dispatch | no record: the attempt is refused `authorization_refused` |
| adapters | `<etc>/adapters.json` (root 0644, `forge-node adapters set`), plus the deployment's `execution_profile` | no file: no adapter; a refused entry is offered as a refusal with its action (forgesched.config.RefusedAdapter) |

The adapter's NAME is its kind: a run request names its adapter from a closed list (`forgesched.request.ADAPTERS`), so any
other name could never be selected, and a run recorded under one kind could not have run another (`name_not_kind`).

Every piece is reported (`Wiring.report`): the service logs each one that is not ready and writes the closed summary into its
status file, and `doctor` runs the same `build` (as root) to print the fix. Nothing falls back to a default.

**Adapters** (`<etc>/adapters.json`, schema `wellforge-node-adapters/1`). Root declares WHICH adapter a name selects and its
few settings; WHERE its code is is fixed by the release (never a path from the file):

    {"schema": "wellforge-node-adapters/1",
     "adapters": {"claude-code": {"kind": "claude-code", "model": "claude-haiku-5-5", "bare": false,
                                  "credential_slot": "ANTHROPIC_API_KEY", "timeout_s": 3600,
                                  "max_turns": {"native-execute": 4, "native-review": 2}, "max_output_tokens": 2048},
                  "synthetic-acceptance": {"kind": "synthetic-acceptance",
                                           "deliverable": {"path": "hello.txt", "content": "hi\\n"},
                                           "digest_probe": {"name": "WF008C_SYNTHETIC", "expected_sha256": "<64 hex>"},
                                           "egress_probe": {"host": "example.com", "port": 443, "via": "proxy",
                                                            "expect": "allowed"},
                                           "timeout_s": 600, "hold_s": 0}}}

* `claude-code`: the WF-009 Claude Code adapter in its `api-key-container` mode only (integration.md §3.1), imported from
  `<rel>/wellforge/adapters/runtime` (the harness runtime package, shipped by the bundle with `adapters/contract`); the CLI and the
  plugin are the derived harness image's (`/usr/local/bin/claude`, `/opt/wellforge/gate`); the key is the declared slot,
  granted only through an A1 record. The model is pinned here; a request naming another is refused.
* `synthetic-acceptance`: `forgesched.acceptance` (shipped in `<rel>/wellforge/forgesched`), offered ONLY when the
  deployment declares `execution_profile: synthetic-acceptance` (root, `install --acceptance-profile synthetic`). On a
  production node the entry is refused here (configuration load) and, should it ever be built, by the adapter's own
  constructor and its readiness at every submit (it re-reads the deployment through `profile_check`).
* The test double (`fake`) is never a kind; the name `fake` is refused as well (forgesched refuses it again at load).
"""
from __future__ import annotations

import json
import os
import re
import stat

from . import config as CF
from .errors import NodeError

SCHEMA = "wellforge-node-adapters/1"
MAX_ADAPTERS_FILE = 64 * 1024
MAX_ADAPTERS = 16
KIND_CLAUDE = "claude-code"
CLAUDE_PROCEDURES = ("native-execute", "native-review")     # the adapter's PROCEDURES (not imported: forgenode stays apart)
KIND_SYNTHETIC = "synthetic-acceptance"
KINDS = (KIND_CLAUDE, KIND_SYNTHETIC)
TEST_DOUBLE_NAMES = ("fake",)                       # forgesched.config.TEST_DOUBLE_NAMES (checked again there)
HARNESS_RUNTIME = "adapters/runtime"                # <rel>/wellforge/adapters/runtime/<the harness package> (bundle)
CLAUDE_MODULE, CLAUDE_CLASS, CLAUDE_CONTRACT = ("wellforge_harness.claude_code.adapter", "ClaudeCodeExecutionAdapter",
                                                "wellforge_harness.execution")
CLAUDE_BIN = "/usr/local/bin/claude"                # the derived harness image (adapters/worker-image-claude)
CLAUDE_PLUGIN_DIR = "/opt/wellforge/gate"           # the published worker's plugin closure, inside the image
CLAUDE_KEY = "ANTHROPIC_API_KEY"
SYNTHETIC_MODULE, SYNTHETIC_CLASS = "forgesched.acceptance", "SyntheticAcceptanceAdapter"
WORKER_DEF, HISTORY_DEF, HARNESS_DEF = ("worker-image-gate/definition.json", "history-verifier-image/definition.json",
                                        "worker-image-claude/definition.json")
GATE_FIELD = "gate_runtime_sha256"
_NAME = re.compile(r"\A[a-z0-9][a-z0-9-]{0,63}\Z")
_MODEL = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_ACTION_SET = "write the adapters as root: forge-node adapters set < adapters.json"
_IMAGE_FILE = re.compile(r"\Asha256-([0-9a-f]{64})\.json\Z")


def _bad(message, **detail):
    return NodeError("config_invalid", message, _ACTION_SET, dict(detail, reason=detail.get("reason", "adapters_invalid")))


def release_root(layout, cfg):
    """`<rel>/wellforge`: the installed release's code and definitions (root-owned, verified by `forge-node verify`)."""
    return os.path.join(layout.release_dir(cfg["release_id"]), "wellforge")


# ── the adapters file ────────────────────────────────────────────────────────────────────────────────────────────────────
def _ints(v, lo, hi):
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def validate_entry(name, e, cfg):
    """One entry -> its normalized spec, or `config_invalid` naming the entry. The deployment's profile is NOT checked
    here (a synthetic entry on a production node is valid syntax, refused by `declarations`)."""
    where = "adapters.%s" % name
    if not isinstance(e, dict) or e.get("kind") not in KINDS:
        raise _bad("%s.kind is one of %s" % (where, ", ".join(KINDS)), adapter=name)
    kind = e["kind"]
    if kind == KIND_CLAUDE:
        allowed = {"kind", "model", "bare", "credential_slot", "timeout_s", "max_turns", "max_output_tokens"}
        required = {"kind", "model", "max_turns", "max_output_tokens"}
    else:
        allowed, required = {"kind", "deliverable", "digest_probe", "egress_probe", "timeout_s", "hold_s"}, {"kind"}
    extra, missing = sorted(set(e) - allowed), sorted(required - set(e))
    if extra or missing:
        raise _bad("%s has unknown or missing keys" % where, adapter=name, unknown=extra, missing=missing)
    out = dict(e)
    if "timeout_s" in e and not _ints(e["timeout_s"], 1, 14400):
        raise _bad("%s.timeout_s is an integer in 1..14400" % where, adapter=name)
    if "hold_s" in e and not _ints(e["hold_s"], 0, 3600):
        raise _bad("%s.hold_s is an integer in 0..3600" % where, adapter=name)
    if kind == KIND_CLAUDE:
        if not isinstance(e["model"], str) or not _MODEL.match(e["model"]):
            raise _bad("%s.model is the pinned model name" % where, adapter=name)
        if not isinstance(e.get("bare", False), bool):
            raise _bad("%s.bare is a boolean" % where, adapter=name)
        # WF-008C D7 limits (integration.md §3): explicit, never defaulted; the adapter refuses them again
        mt = e["max_turns"]
        if not isinstance(mt, dict) or set(mt) != set(CLAUDE_PROCEDURES) or not all(_ints(v, 1, 50) for v in mt.values()):
            raise _bad("%s.max_turns is {%s} with integers in 1..50" % (where, ", ".join(CLAUDE_PROCEDURES)), adapter=name)
        if not _ints(e["max_output_tokens"], 256, 64000):
            raise _bad("%s.max_output_tokens is an integer in 256..64000" % where, adapter=name)
        slot = e.get("credential_slot", CLAUDE_KEY)
        if not isinstance(slot, str) or slot not in CF.slot_names(cfg):
            raise _bad("%s.credential_slot %r is not a declared credential slot" % (where, slot), adapter=name,
                       reason="slot_undeclared")
        out.update(bare=e.get("bare", False), credential_slot=slot)
    return out


def parse_adapters(data, cfg):
    """{name: spec} of the file's bytes, or `config_invalid`. Unknown keys are refused at every level."""
    try:
        rec = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _bad("the adapters file is not JSON") from None
    if not isinstance(rec, dict) or set(rec) != {"schema", "adapters"} or rec["schema"] != SCHEMA:
        raise _bad("the adapters file is exactly {schema: %s, adapters: {...}}" % SCHEMA)
    ads = rec["adapters"]
    if not isinstance(ads, dict) or len(ads) > MAX_ADAPTERS:
        raise _bad("adapters is an object of at most %d entries" % MAX_ADAPTERS)
    out = {}
    for name, e in sorted(ads.items()):
        if not isinstance(name, str) or not _NAME.match(name):
            raise _bad("adapter name %r must match [a-z0-9][a-z0-9-]*" % (name,))
        if name in TEST_DOUBLE_NAMES:
            raise _bad("the name %s is the in-process test double's: test doubles are never offered to users" % name,
                       adapter=name, reason="test_double")
        if name not in KINDS or not isinstance(e, dict) or e.get("kind") != name:
            # a run request names its adapter from a closed list (forgesched.request.ADAPTERS): a name that is not the
            # entry's kind could never be selected (and a run recorded under one kind would have run another)
            raise _bad("adapter name %r must be its kind (one of %s): a run request names the adapter by its kind"
                       % (name, ", ".join(KINDS)), adapter=name, reason="name_not_kind")
        out[name] = validate_entry(name, e, cfg)
    return out


def read_adapters(layout, cfg, *, owners=(0,), allow_sticky=False, read_protected=None):
    """{name: spec}, or None when there is no adapters file. Unsafe: `install_unsafe`; invalid: `config_invalid`."""
    rp = read_protected or CF.read_protected
    try:
        data = rp(layout.adapters_config, owners=owners, max_bytes=MAX_ADAPTERS_FILE, allow_sticky=allow_sticky)
    except NodeError as e:
        if e.detail.get("reason") == "missing":
            return None
        raise
    return parse_adapters(data, cfg)


def install_adapters(layout, cfg, data, *, euid=None, root_ids=(0, 0)):
    """`forge-node adapters set`: validate `data` against the deployment, then replace `<etc>/adapters.json` atomically
    (a temporary file in `<etc>`, owner root, 0644, fsynced, renamed, the directory fsynced). Root only. -> summary."""
    if (os.geteuid() if euid is None else euid) != 0:
        raise NodeError("not_root", "the adapters file is written by root only", "run as root (sudo forge-node ...)")
    if not isinstance(data, (bytes, bytearray)) or len(data) > MAX_ADAPTERS_FILE:
        raise NodeError("config_invalid", "the adapters file is at most %d bytes" % MAX_ADAPTERS_FILE,
                        "pass the adapters file on stdin")
    specs = parse_adapters(bytes(data), cfg)
    etc, name = os.path.split(layout.adapters_config)
    tmp = "." + name + ".tmp"
    dfd = os.open(etc, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        st = os.fstat(dfd)
        if (st.st_uid, st.st_gid) != tuple(root_ids) or stat.S_IMODE(st.st_mode) & 0o022:
            raise NodeError("install_unsafe", "%s is not root-owned and protected" % etc, "run as root: forge-node verify",
                            {"reason": "etc_unsafe"})
        try:
            os.unlink(tmp, dir_fd=dfd)
        except FileNotFoundError:
            pass
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dfd)
        try:
            os.fchown(fd, root_ids[0], root_ids[1])
            os.fchmod(fd, 0o644)
            view = memoryview(bytes(data))
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.rename(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        os.fsync(dfd)
    finally:
        os.close(dfd)
    return summary(specs, cfg)


def summary(specs, cfg):
    profile = CF.execution_profile(cfg)
    return {n: {"kind": s["kind"], "offered": s["kind"] != KIND_SYNTHETIC or profile == CF.SYNTHETIC_PROFILE}
            for n, s in sorted((specs or {}).items())}


def _synthetic_refusal():
    return ("the synthetic acceptance adapter is refused on a production node: it is offered only when root installs the "
            "node with `forge-node install --acceptance-profile synthetic`; name a production adapter instead")


def declarations(layout, cfg, specs, *, profile_check=None):
    """The forgesched declarations of `specs` -> (declarations {name: decl}, refused {name: action})."""
    rr = release_root(layout, cfg)
    profile = CF.execution_profile(cfg)
    decls, refused = {}, {}
    for name, s in sorted((specs or {}).items()):
        if s["kind"] == KIND_CLAUDE:
            grant = "%s=env:%s" % (CLAUDE_KEY, s["credential_slot"])
            settings = {"claude": CLAUDE_BIN, "plugin_dir": CLAUDE_PLUGIN_DIR, "credential_mode": "api-key-container",
                        "grants": [grant], "model": s["model"], "bare": s["bare"],
                        "max_turns": dict(s["max_turns"]), "max_output_tokens": s["max_output_tokens"]}
            if "timeout_s" in s:
                settings["timeout_s"] = s["timeout_s"]
            decls[name] = {"import_dir": os.path.join(rr, HARNESS_RUNTIME), "module": CLAUDE_MODULE, "class": CLAUDE_CLASS,
                           "contract_module": CLAUDE_CONTRACT, "settings": settings, "grants": [grant],
                           "test_double": False}
        elif profile != CF.SYNTHETIC_PROFILE:
            refused[name] = _synthetic_refusal()
        else:
            settings = {k: s[k] for k in ("deliverable", "digest_probe", "egress_probe", "timeout_s", "hold_s") if k in s}
            settings.update(profile=profile, profile_check=profile_check)
            decls[name] = {"import_dir": rr, "module": SYNTHETIC_MODULE, "class": SYNTHETIC_CLASS, "contract_module": None,
                           "settings": settings, "grants": [], "test_double": False}
    return decls, refused


# ── the container execution config ───────────────────────────────────────────────────────────────────────────────────────
def _platform(pin):
    return str(pin.get("platform", "")).split("/")


def _published(path):
    from . import images as IM
    try:
        return IM.definition_published(path), None
    except FileNotFoundError:
        return None, "definition_missing"
    except (OSError, ValueError, NodeError):
        return None, "definition_invalid"


def _record(state_dir, image_id, *, owners, allow_sticky, harness=False):
    """The protected provenance record of `image_id`, or (None, reason). PermissionError propagates (doctor: unverifiable)."""
    from forgeworker import images as WI
    from forgeworker.errors import WorkerError
    try:
        return WI.recorded_provenance(state_dir, image_id, gate_runtime=True, harness=harness, owners=owners,
                                      allow_sticky=allow_sticky), None
    except WorkerError as e:
        return None, e.detail.get("reason", "provenance_unusable")


def _pull_action(kind, pin, user):
    return "as the service identity: sudo -u %s forge-node image pull --kind %s --registry-auth-stdin %s@%s" % (
        user, kind, pin.get("repository"), pin.get("manifest_digest"))


def _published_image(rr, rel, kind, state_dir, *, owners, allow_sticky, user):
    """(image data or None, piece) for a published gate-runtime image (the worker, the history verifier)."""
    path = os.path.join(rr, rel)
    pin, why = _published(path)
    if pin is None:
        return None, _piece(kind, "refused", why or "unpublished", "install a release that ships and pins the %s image" % kind)
    rec, why = _record(state_dir, pin["image_id"], owners=owners, allow_sticky=allow_sticky)
    if rec is None:
        return None, _piece(kind, "refused", "image_missing" if why == "provenance_missing" else why,
                            _pull_action(kind, pin, user))
    if rec.get(GATE_FIELD) != pin.get(GATE_FIELD):
        return None, _piece(kind, "refused", "record_differs_from_pin", _pull_action(kind, pin, user))
    data = {"image_id": pin["image_id"], "definition": path, "platform": _platform(pin),
            "repo_digest": pin["manifest_digest"]}
    return data, _piece(kind, "ok", "provisioned", detail=pin["image_id"])


def _harness_image(rr, state_dir, worker_pin, *, owners, allow_sticky):
    """The node-derived Claude Code image (integration.md §7.7): the protected records naming the definition's harness pin and
    the published worker as their base; the latest build wins (an older derivation is never preferred)."""
    from forgeworker import images as WI
    path = os.path.join(rr, HARNESS_DEF)
    try:
        defn = WI.load_definition(path)
    except FileNotFoundError:
        return None, _piece("harness_image", "refused", "definition_missing", "install a release that ships it")
    except (OSError, ValueError, KeyError):
        return None, _piece("harness_image", "refused", "definition_invalid", "install a verified release")
    pin = WI.harness_pin(defn)
    action = "run as root: forge-node image derive-harness --harness claude-code"
    if pin is None:
        return None, _piece("harness_image", "refused", "harness_unpinned", "install a release that pins the harness")
    want = WI.harness_provenance(pin)
    best = None
    try:
        names = sorted(os.listdir(os.path.join(state_dir, "images")))
    except FileNotFoundError:
        names = []
    for n in names:
        m = _IMAGE_FILE.match(n)
        if not m:
            continue
        rec, _why = _record(state_dir, "sha256:" + m.group(1), owners=owners, allow_sticky=allow_sticky, harness=True)
        if rec is None or {k: rec[k] for k in WI.HARNESS_FIELDS} != want or rec["base_image_digest"] != defn.base_image_digest:
            continue
        if rec.get(GATE_FIELD) != worker_pin.get(GATE_FIELD):
            continue
        if best is None or rec["build_time"] > best["build_time"]:
            best = rec
    if best is None:
        return None, _piece("harness_image", "refused", "not_derived", action)
    return ({"image_id": best["image_id"], "definition": path, "platform": _platform(worker_pin)},
            _piece("harness_image", "ok", "derived", detail=best["image_id"]))


def _piece(name, state, reason, action=None, detail=None):
    p = {"name": name, "state": state, "reason": reason}
    if action:
        p["action"] = action
    if detail:
        p["detail"] = detail
    return p


class Wiring:
    """What `build` produced: the injections, the node-refused adapter names and one report piece per capability."""

    def __init__(self):
        self.container = None
        self.probe = None
        self.credentials = None
        self.authorizations = None
        self.adapters = {}
        self.refused = {}
        self.report = []

    def configure_kwargs(self):
        """The keyword arguments of `forgesched.autonomous.configure`."""
        return {"container": self.container, "egress": self.probe, "credentials": self.credentials,
                "authorizations": self.authorizations, "adapters": self.adapters}

    def summary(self):
        """{capability: "ok" | "<state>:<reason>"} - closed words for the status file."""
        return {p["name"]: "ok" if p["state"] == "ok" else "%s:%s" % (p["state"], p["reason"]) for p in self.report}

    def problems(self):
        return [p for p in self.report if p["state"] != "ok"]


def registered_runtime(record, cfg):
    """The runtime id `node.json` (`record`) registers for the configured socket, or None (none, or ambiguous)."""
    want = "unix://" + cfg["runtime"]["socket"]
    matches = [r.get("runtime_id") for r in (record or {}).get("runtimes", ()) if isinstance(r, dict)
               and r.get("endpoint") == want]
    return matches[0] if len(matches) == 1 and isinstance(matches[0], str) else None


def vault_reader(vault):
    """The scheduler's credential reader over the service's Vault: exactly the loaded slots asked for (a missing one is
    simply absent: WF-008A then refuses the attempt `credential_unavailable`). Values go straight to the controller."""
    def read(slots):
        if vault is None:
            return {}
        want = [s for s in slots if isinstance(s, str) and s in vault]
        if not want:
            return {}
        env = vault.environ(want)
        return {s: env[s] for s in want}
    return read


def authorization_reader(layout, *, owners=(0,), allow_sticky=False, read_protected=None):
    """The scheduler's A1 record reader over `<etc>/attempt-authorizations` (forgenode.authorizations.find)."""
    from . import authorizations as AZ

    def read(*, request_digest, procedure, attempt_seq):
        return AZ.find(layout.authorizations_dir, request_digest=request_digest, procedure=procedure,
                       attempt_seq=attempt_seq, owners=owners, allow_sticky=allow_sticky, read_protected=read_protected)
    return read


def profile_reader(layout, *, owners=(0,), allow_sticky=False, read_protected=None):
    """() -> the deployment's execution profile, re-read from the root-owned `deployment.json` at every call."""
    def read():
        rp = read_protected or CF.read_protected
        rec = CF.validate(json.loads(rp(layout.node_config, owners=owners, allow_sticky=allow_sticky).decode("utf-8")))
        return CF.execution_profile(rec)
    return read


def build(layout, cfg, *, runtime_id, vault, owners=(0,), state_owners=None, allow_sticky=False, read_protected=None,
          enforcement_pin=None):
    """The production wiring (module docstring). `owners` are the trusted owners of root-owned files (tests: their own uid
    too), `state_owners` those of the service's state (None: WF-008A's default, root and this euid). Never raises for a
    missing or invalid piece: that piece is refused and reported. A PermissionError on the service's state propagates
    (only `doctor` meets one, and reports it unverifiable)."""
    from . import egress as egress_mod
    w = Wiring()
    rr = release_root(layout, cfg)
    user = cfg["service"]["user"]
    so = dict(owners=state_owners, allow_sticky=allow_sticky)

    # adapters first: whether the Claude Code mode needs the harness image depends on them
    specs = None
    try:
        specs = read_adapters(layout, cfg, owners=owners, allow_sticky=allow_sticky, read_protected=read_protected)
    except NodeError as e:
        w.report.append(_piece("adapters", "refused", e.detail.get("reason") or e.code, e.action or _ACTION_SET))
    if specs is not None:
        w.adapters, w.refused = declarations(layout, cfg, specs, profile_check=profile_reader(
            layout, owners=owners, allow_sticky=allow_sticky, read_protected=read_protected))
        if w.refused:
            name = sorted(w.refused)[0]
            w.report.append(_piece("adapters", "refused", "adapter_refused", "%s: %s" % (name, w.refused[name]),
                                   detail=",".join(sorted(w.adapters)) or None))
        elif not w.adapters:
            w.report.append(_piece("adapters", "refused", "none_declared", _ACTION_SET))
        else:
            w.report.append(_piece("adapters", "ok", "declared", detail=",".join(sorted(w.adapters))))
    elif not any(p["name"] == "adapters" for p in w.report):
        w.report.append(_piece("adapters", "refused", "not_configured", _ACTION_SET))
    w.report.append(_piece("execution_profile", "ok", CF.execution_profile(cfg)))

    # the container execution config
    worker, piece = _published_image(rr, WORKER_DEF, "worker", layout.state_dir, user=user, **so)
    w.report.append(piece)
    hv, piece = _published_image(rr, HISTORY_DEF, "history-verifier", layout.state_dir, user=user, **so)
    w.report.append(piece)
    if runtime_id is None:
        w.report.append(_piece("runtime", "refused", "not_registered",
                               "run as root: forge-node register-runtime --canary-image <worker image Id>"))
    else:
        w.report.append(_piece("runtime", "ok", "registered", detail=runtime_id))
    cap = None
    if worker is not None and runtime_id is not None:
        # the runtime's data-root path (the one install registered, layout.runtime_data_root): every controller and verifier
        # re-reads its identity for daemon continuity (pre-CI rehearsal 2026-12-16)
        c = {"runtime_id": runtime_id, "image": worker, "data_root": layout.runtime_data_root}
        if hv is not None:
            c["history_verifier_image"] = hv
        w.probe = egress_mod.capability_probe(layout, owners=owners, allow_sticky=allow_sticky,
                                              read_protected=read_protected, pin=enforcement_pin, lstat=os.lstat)
        cap = w.probe()
        fragment, why = egress_mod.container_image(rr, cap, pin=enforcement_pin)
        c.update(fragment)
        w.report.append(_piece("controlled_network", "ok" if fragment else "refused", "ready" if fragment else
                               str(why).split(":", 1)[0], None if fragment else str(why).partition(": ")[2] or None))
        wants_harness = any(d["module"] == CLAUDE_MODULE for d in w.adapters.values())
        if wants_harness:
            pin, _why = _published(os.path.join(rr, WORKER_DEF))
            himg, piece = _harness_image(rr, layout.state_dir, pin or {}, **so)
            w.report.append(piece)
            if himg is not None:
                c["harness_image"] = himg
        w.container = c
        w.report.append(_piece("container", "ok", "configured", detail=runtime_id))
    else:
        w.report.append(_piece("container", "refused", "worker_image_missing" if worker is None else "runtime_not_registered",
                               "see the worker and runtime pieces"))

    # credentials and A1 authorizations: always injected (a missing slot or record refuses only the attempt that needs it)
    w.credentials = vault_reader(vault)
    loaded = set(vault.names()) if vault is not None else set()
    missing = [n for n in CF.slot_names(cfg) if n not in loaded]
    if vault is None:
        w.report.append(_piece("credentials", "ok", "reader", detail="vault read by the service"))
    elif missing:
        w.report.append(_piece("credentials", "refused", "credential_unavailable",
                               "run as root: forge-node credential set %s, then systemctl restart wellforge-node" % missing[0],
                               detail=",".join(missing)))
    else:
        w.report.append(_piece("credentials", "ok", "loaded", detail=",".join(sorted(loaded)) or None))
    w.authorizations = authorization_reader(layout, owners=owners, allow_sticky=allow_sticky, read_protected=read_protected)
    w.report.append(_piece("authorizations", "ok", "reader", detail=layout.authorizations_dir))
    return w
