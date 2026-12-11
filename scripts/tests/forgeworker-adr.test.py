#!/usr/bin/env python3
"""The WF-008 ADRs and the documents' honesty statements, pinned.

WHY THIS EXISTS. The fifteen WF-008 ADRs carry the claims a reader of the worker-isolation layer most needs and
is least able to check against the code: what is enforced and what is not, what the real-runtime evidence is
and is not, what WF-008B/C still owe, why the Docker group is root-equivalent. A prose edit that quietly drops
one of those - or a README that starts to say "isolated" without the node profile - leaves a document that
still reads well and says more than the code does. So the topics and the limitation statements are listed
here, and a mutated copy of each text with one item removed must fail (the suite proves its own check can fail).

  adrs        the seven rewritten ADRs (20261207-*) and the eight new ones (20261209-*) exist, are Accepted,
              keep a failure-shape and an options section, and the new ones name a rejected alternative
  topics      each ADR names what plan.md section 18, 19, 19.1 and 19.2 require it to name
  index       AGENTS.md has one index line per ADR path
  codes       every code in forgeworker/errors.py is documented in the ADRs; no code is invented
  honesty     FEATURES, README, PLAN, the site, the worktree-isolation skill and PLUGIN-MIGRATIONS state the
              limits (autonomous-node only, Docker Desktop development-only, macOS host run unverified,
              no cloud-connected harness before WF-008C) and state the T14 CI evidence (run 48285329759, both results with
              their Docker versions) without overclaiming: no macOS CI run, no CI for WF-008B provisioning,
              Docker Desktop and Docker-in-Docker as stand-ins
  wired       check-all.sh and ci.yml run this suite
  mutants     removing any one item from a copy of its text makes the check fail

Stdlib only, no SQLite: errors.py is loaded by path, so this runs on any Python 3.9+.

Run: python3 scripts/tests/forgeworker-adr.test.py
"""
import importlib.util
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
ADR_DIR = os.path.join(ROOT, "docs", "adr")

OLD = {
    "backend": "20261207-container-backend-profile.md",
    "abstraction": "20261207-execution-backend-abstraction.md",
    "fencing": "20261207-external-operation-fencing.md",
    "obligations": "20261207-managed-resource-obligations.md",
    "workspace": "20261207-private-checkout-workspace.md",
    "credentials": "20261207-credential-delivery-and-resolver.md",
    "deployment": "20261207-reference-deployment.md",
}
NEW = {
    "gates": "20261209-obligation-gates-in-sqlite.md",
    "inspector": "20261209-inspector-callback-verification.md",
    "tombstones": "20261209-tombstone-quiescence-and-barriers.md",
    "retirement": "20261209-runtime-retirement.md",
    "identity": "20261209-node-identity-layers.md",
    "gate": "20261209-autonomous-capability-gate.md",
    "python": "20261209-protected-standalone-python.md",
    "endpoint": "20261209-docker-endpoint-verification.md",
}
# WF-008C (controlled egress): pinned like the others, but dated 2026-12-11 and with its own status rule (its CI evidence
# is a later run; the status must say what is still pending until the real-harness acceptance, US-6).
EGRESS = {
    "egress": "20261211-controlled-egress-relay.md",
}
ADRS = dict(OLD)
ADRS.update(NEW)
ADRS.update(EGRESS)

# (label, regex) - case-insensitive, searched in the text. Each pattern is specific enough that the removal of the
# sentence it pins removes the match (the mutant check proves that).
TOPICS = {
    "backend": [
        ("endpoint policy is mandatory", r"requires an `EndpointPolicy`[\s\S]*no_endpoint_policy"),
        ("duplicate-name probe", r"mandatory duplicate-network-name probe"),
        ("profile verified from inside", r"verified from inside the container"),
        ("images verified never built", r"Images are verified, never built"),
        ("Docker Desktop development-only", r"Docker Desktop is development-only"),
        ("unrestricted preflight: connection-only hit, real-bridge run", r"successful connection only[\s\S]*ran against a real bridge on Docker Desktop[\s\S]*CI evidence is pending"),
        ("T14 CI evidence", r"run 48285329759 \(commit a6bb2fb\)[\s\S]{0,260}Docker 29\.10\.1, 193 passed / 0 failed[\s\S]{0,260}Docker 28\.0\.4, 193 passed / 0 failed"),
        ("canary exits on both", r"canary exits 137 on a graceful stop and 255 on a hard stop on both"),
        ("stand-ins are not CI", r"Docker-in-Docker runs are local stand-ins; neither is CI"),
        ("no macOS CI nor WF-008B CI", r"no macOS CI run[\s\S]{0,160}no CI run covers WF-008B provisioning"),
    ],
    "abstraction": [
        ("one controller process per attempt", r"dedicated controller[\s\S]*one attempt|One attempt, one controller process"),
        ("real command line", r"`check`, `doctor`, `run --request FILE`, `cleanup --request FILE`, `cancel`, `reconcile`, `inspect`, the administrative `runtime register\|retire\|cleanup`, `image verify`, `node provision` and `node reprovision`"),
        ("runtime and image operations are commands (AC-1.4)", r"Runtime registration, retirement and cleanup, image verification and node reprovisioning are commands too"),
        ("inspect and dev node provision are commands (AC-1.4)", r"`inspect` is the read-only `inspector` role[\s\S]*`node provision` is `node\.provision` for a `trusted_development` node[\s\S]*`autonomous_provisioning_is_wf008b`"),
        ("observer classes are not CLI-reachable", r"only `attested_loss` is reachable[\s\S]*`evidence_unverifiable`"),
        ("host has no handoff", r"host_handoff_unsupported"),
        ("macOS host run unverified", r"on macOS a host run ends `termination_unverified`"),
        ("a host run needs no Docker runtime", r"A host run needs no Docker runtime, socket or image[\s\S]*`host:local`[\s\S]*`no_continuity_hook`[\s\S]*Container attempts are unchanged"),
    ],
    "fencing": [
        ("one sealing protocol", r"`reconcile\.reconcile_attempt`[\s\S]*requires_worker_reconciliation"),
        ("recover never seals", r"never seals an attempt that has managed-resource obligations"),
        ("boot session is kern.bootsessionuuid only", r"`kern\.bootsessionuuid` only"),
        ("active lease is refused unless taken over", r"`lease_active`[\s\S]*`take_over_active_lease`"),
        ("unreadable journal blocks", r"unreadable journal always blocks"),
        ("host group verification residual", r"undetected `setsid` escape"),
        ("volume delete residual", r"volume DELETE has no conditional form"),
    ],
    "obligations": [
        ("unused tombstone state", r"terminal state `unused`[\s\S]*never from `held`"),
        ("replacement guards", r"`INSERT OR REPLACE`, `UPDATE OR REPLACE` and UPSERT"),
        ("plans are not guarded", r"\*\*Not guarded:\*\* `plans`"),
        ("host_process_group kind", r"`host_process_group`"),
        ("development v2 databases", r"\*\*not\*\* silently treated as upgraded and \*\*not\*\* destroyed"),
        ("attested loss is stricter", r"while the recorded daemon is reachable with the same identity"),
        ("recover only reports", r"requires_worker_reconciliation"),
    ],
    "workspace": [
        ("source from common dir only by reading files", r"reading files only"),
        ("tar policy both directions", r"Client tar policy, both directions"),
        ("bytes-only helper", r"bytes-only helper"),
        ("quarantine seeded from the source", r"seeded from the source's authorized base, never from the worker volume"),
        ("consumer hardening is WF-009", r"hardened git environment, which is WF-009's obligation"),
        ("volumes monitored not capped", r"Volumes are monitored, not capped"),
        ("name check is not proof", r"A name check is not proof of the absence of secrets"),
    ],
    "credentials": [
        ("name regex", r"\^\[A-Z\]\[A-Z0-9_\]\{0,63\}\$"),
        ("only env and fd", r"keychain and command sources are `credential_source_unsupported`"),
        ("dumpable before resolution", r"`PR_SET_DUMPABLE=0`[\s\S]*before any credential is resolved"),
        ("no values in the request file", r"carries no credential values"),
        ("cloud harness unavailable", r"cloud-connected harness cannot receive its API credential in WF-008"),
        ("nothing revoked", r"WF-008 revokes no credential"),
        ("redaction best effort", r"best effort and not a guarantee"),
    ],
    "deployment": [
        ("WF-008B provisions, WF-008 checks", r"WF-008 does not install anything"),
        ("docker group is root-equivalent", r"Docker group membership is root-equivalent"),
        ("socket provisioning is WF-008B", r"socket provisioning for them[\s\S]*is WF-008B's responsibility"),
        ("rootful only on a dedicated host", r"accepted only on a dedicated host"),
        ("macOS limits", r"macOS boot-before-login[\s\S]*UNVERIFIED until WF-008B"),
        ("Docker Desktop development-only", r"Docker Desktop is development-only"),
        ("T14 CI evidence", r"run 48285329759 \(commit a6bb2fb\)[\s\S]{0,260}Docker 29\.10\.1, 193 passed / 0 failed[\s\S]{0,260}Docker 28\.0\.4, 193 passed / 0 failed"),
        ("canary exits on both", r"canary exits 137 on a graceful stop and 255 on a hard stop on both"),
        ("stand-ins are not CI", r"Docker-in-Docker runs are local stand-ins; neither is CI"),
        ("no macOS CI nor WF-008B CI", r"no macOS CI run[\s\S]{0,160}no CI run covers WF-008B provisioning"),
        ("block clones undetected", r"Block-level clones of a node or daemon data root[\s\S]*undetected"),
    ],
    "gates": [
        ("triggers not the API alone", r"enforced by \*\*triggers in the database\*\*"),
        ("released v1 client is the adversary", r"\*\*released v1 client\*\*"),
        ("API-only gates rejected", r"Option B - API-only gates \(rejected\)"),
        ("not tamper-proof", r"\*\*not\*\* protection against a principal with unrestricted database"),
    ],
    "inspector": [
        ("no caller-supplied outcome", r"no API that accepts a caller-supplied outcome"),
        ("store maps findings", r"inspector never names a state"),
        ("commit revalidation", r"observation_stale"),
        ("caller outcomes rejected", r"Option B - Caller-supplied outcomes \(rejected\)"),
    ],
    "tombstones": [
        ("nonce adoption first", r"Nonce adoption first"),
        ("barrier a and b", r"the `node_boot_session` changed[\s\S]*exited with code \*\*255\*\*"),
        ("137 is not a barrier", r"137 after a graceful stop\) is not a barrier"),
        ("elapsed time rejected", r"Option B - Elapsed-time settle window \(rejected\)"),
        ("graceful-stop codes rejected", r"Option C - Graceful-stop exit codes as barriers \(rejected\)"),
        ("frozen controller residual", r"frozen controller\*\* keeps its tombstones"),
        ("255 verified on exactly two Docker versions", r"Docker 29\.10\.1 and 28\.0\.4 only"),
    ],
    "retirement": [
        ("three evidence classes", r"`decommissioned_by_control_plane`[\s\S]*`state_destroyed_observed`[\s\S]*`attested_loss`"),
        ("attested loss refused while reachable", r"`attested_loss` is refused"),
        ("discharges only the release obligation", r"Retirement \*\*discharges only\*\*"),
        ("human or time release rejected", r"Option B - Human or time-based release \(rejected\)"),
        ("retirement revokes nothing", r"does not revoke credentials"),
    ],
    "identity": [
        ("layers", r"identified by \*\*layers\*\*"),
        ("boot session is a barrier input", r"`node_boot_session` is \*\*not\*\* a binding layer"),
        ("reprovision never transfers", r"never transfers\*\* attempts or obligations"),
        ("machine-id-only rejected", r"Option B - Machine-id-only identity \(rejected\)"),
        ("central identity rejected", r"Option C - A central identity service or TPM attestation \(rejected\)"),
        ("block clones undetected", r"block-level clone[\s\S]*is not distinguishable"),
    ],
    "gate": [
        ("profile from node.json", r"profile is a property of the node"),
        ("verifier necessary not sufficient", r"necessary, not sufficient"),
        ("unrestricted refused", r"`unrestricted` is refused on autonomous nodes"),
        ("no bypass", r"No bypass"),
        ("cloud harness consequence", r"cannot be run isolated in WF-008"),
        ("caller flag rejected", r"Option B - Caller authorization flag as sufficient \(rejected\)"),
        ("grants under unrestricted rejected", r"Option C - Allow grants under `unrestricted`[\s\S]*\(rejected\)"),
    ],
    "python": [
        ("protected installation is the root of trust", r"Root of trust:\*\* a protected installation"),
        ("first stage uses sys and posix only", r"using only `sys` and `posix`"),
        ("never executes an inspected binary", r"never executes an inspected binary"),
        ("detection not proof", r"misconfiguration detection, not proof"),
        ("self-verification rejected", r"Option B - Self-verification presented as proof \(rejected\)"),
        ("Homebrew prefix rejected", r"Option C - Homebrew Python in an operator-writable prefix \(rejected\)"),
        ("otool or ldd rejected", r"Option D - Running `otool` or `ldd` on unverified binaries \(rejected\)"),
    ],
    "endpoint": [
        ("verified on the connection used", r"before any byte is sent"),
        ("recorded allowlist", r"explicit, recorded allowlist"),
        ("trusted group in the endpoint policy", r"trusted group recorded in the protected node endpoint policy"),
        ("every member in the TCB", r"every principal with effective access belongs to the trusted computing base"),
        ("docker group is root-equivalent", r"Docker group membership is root-equivalent"),
        ("macOS group path unavailable", r"on macOS the trusted-group path is simply unavailable"),
        ("socket provisioning is WF-008B", r"Persistent, non-interactive socket provisioning for rootless Linux and Lima is WF-008B's responsibility"),
        ("socket activation: peer is the socket's creator", r"`SO_PEERCRED` on the connection names the creator of the listening socket \(systemd, uid 0, pid 1\)[\s\S]{0,120}authenticates who created the socket, not which process serves it"),
        ("socket activation: root already in the TCB", r"root is already in the trusted computing base"),
        ("root-or-daemon rejected", r"Option B - Accept a socket owned by \"root or the daemon\" \(rejected\)"),
        ("relaxing the rule rejected", r"Option C - Relax the owner-only rule for any 0660 socket \(rejected\)"),
        ("chmod rejected", r"Option D - chmod the socket from the control plane \(rejected\)"),
    ],
    "egress": [
        ("allowlist never reinterpreted", r"`allowlist` stays refused[\s\S]{0,80}never reinterpreted"),
        ("relay is the only external interface", r"The relay is the only component with an external interface"),
        ("proxy variables are not the boundary", r"Proxy variables are a convenience, never the boundary"),
        ("SNI bound, ECH refused", r"SNI must equal the CONNECT host, and missing SNI or ECH is refused"),
        ("domain fronting residual", r"Domain fronting through the HTTP `Host` header"),
        ("data to authorized destinations residual", r"Data sent to an authorized destination\*\* is not prevented"),
        ("separate enforcement image and lifetime", r"separate, verified enforcement image[\s\S]{0,200}`ttl_s`"),
        ("first ClientHello only", r"Only the first ClientHello is inspected"),
        ("firewall rejected", r"Option B - Firewall rules with DNS-pinned IP sets \(rejected\)"),
        ("real harness mandatory", r"real-harness run \(US-6\) is mandatory before WF-008C is done"),
    ],
}

# Documents that must state the limits. (label, regex) per file; the same mutant check applies.
DOCS = {
    "docs/FEATURES.md": [
        ("autonomous node only", r"hold\s+only on an \*autonomous\* node profile"),
        ("Docker Desktop development-only", r"Docker Desktop is development-only"),
        ("macOS host run unverified", r"On macOS a `host` run ends\s+`termination_unverified`"),
        ("a host run needs no Docker runtime", r"`host`\*\*, for trusted\s+development only with no isolation claim, which needs no Docker runtime, socket or image"),
        ("no cloud-connected harness", r"cloud-connected harness \(model-API egress\) is unavailable\s+until WF-008C"),
        ("nothing revoked", r"WF-008 revokes no credential"),
        ("docker group root-equivalent", r"members are root-equivalent"),
        ("socket provisioning is WF-008B", r"persistent socket provisioning for rootless and Lima is WF-008B"),
        ("T14 CI evidence", r"CI run 48285329759:\s+rootless dockerd on Docker 29\.10\.1, rootful dockerd on Docker 28\.0\.4"),
        ("stand-ins are not CI", r"Docker-in-Docker runs are stand-ins, not CI|Docker-in-Docker runs are stand-ins"),
        ("no macOS or WF-008B CI", r"there is no macOS CI run and none covers WF-008B provisioning"),
        ("nothing existing changes", r"\*\*Nothing existing changes:\*\* no command,\s+hook or trace uses it"),
    ],
    "README.md": [
        ("autonomous node only", r"guarantees hold only on an autonomous node"),
        ("Docker Desktop development-only", r"Docker Desktop is development-only"),
        ("macOS host run unverified", r"`host` run ends `termination_unverified` except across a reboot"),
        ("a host run needs no Docker runtime", r"no isolation claim; it needs no Docker runtime, socket or image"),
        ("no cloud-connected harness", r"cloud-connected harness is\s+unavailable until WF-008C"),
        ("T14 CI evidence", r"CI run 48285329759: rootless on Docker 29\.10\.1, rootful on Docker 28\.0\.4"),
        ("no macOS or WF-008B CI", r"no CI run covers WF-008B provisioning or macOS"),
    ],
    "docs/plans/PLAN.md": [
        ("T14 CI evidence", r"CI run 48285329759 on a6bb2fb: rootless dockerd on Docker 29\.10\.1, rootful dockerd on Docker 28\.0\.4"),
        ("stand-ins are not CI", r"stand-ins, not CI; no CI run covers macOS or WF-008B"),
        ("255 mapping on both versions", r"verified on Docker 29\.10\.1 and 28\.0\.4 only"),
        ("Docker Desktop development-only", r"Docker Desktop is development-only"),
        ("closure rooted in a missing install", r"rooted in a protected installation WF-008B has not built"),
        ("no cloud-connected harness", r"A cloud-connected harness is unavailable"),
        ("accepted residuals", r"Accepted residuals: block-level clones"),
        ("WF-008B and C deferred", r"WF-008B: autonomous deployment[\s\S]*WF-008C: controlled egress"),
    ],
    "site/index.html": [
        ("development-only", r"Docker Desktop is development-only"),
        ("macOS host run unverified", r"macOS host run cannot be verified terminated except across a reboot"),
        ("no cloud-connected harness", r"cloud-connected harness stays unavailable until controlled egress exists"),
        ("autonomous node", r"autonomous node that a later feature provisions"),
    ],
    "wellforge-plugin/skills/worktree-isolation/SKILL.md": [
        ("not a sandbox", r"It is \*\*not a sandbox\*\*"),
        ("interactive vs unattended table", r"Interactive \(worktree, `host` backend\)[\s\S]*Unattended \(autonomous node, `container` backend\)"),
        ("never call a worktree batch isolated from the host", r"Never describe a worktree batch as isolated from the host"),
        ("never run untrusted work through host", r"Never run an unattended or untrusted worker through the\s+`host` backend"),
        ("guarantee only on an autonomous node", r"only on a node provisioned as autonomous"),
    ],
    "wellforge-plugin/PLUGIN-MIGRATIONS.md": [
        ("entry exists", r"^## 2\.81\.0 .{1,3} worker and workspace isolation \(WF-008\)"),
        ("v1 to v2 migration", r"WF-007 run-state store moves from schema v1 to \*\*v2\*\*"),
        ("nothing existing changes", r"\*\*No existing behaviour changes\.\*\*"),
        ("dev v2 DBs not silently upgraded nor destroyed", r"is \*\*not\*\* silently treated as upgraded\s+and is \*\*not\*\* destroyed"),
        ("no project-side action", r"\*\*Project-side action:\*\* none\."),
    ],
    "AGENTS.md": [
        ("worker isolation command", r"\*\*Worker isolation \(WF-008\):\*\*"),
        ("docker suite is opt-in and never a pass", r"never a pass"),
        ("WF-008B and C are open work", r"WF-008B: autonomous deployment[\s\S]*WF-008C: controlled egress"),
        ("T14 CI evidence", r"Linux rootful \(Docker 28\.0\.4\) and rootless \(Docker 29\.10\.1\), both 193/0 in run 48285329759"),
        ("stand-ins are not CI", r"Docker-in-Docker runs are stand-ins, not CI"),
    ],
    "docs/WORKER-ISOLATION-MACOS-CHECKLIST.md": [
        ("T14 CI evidence", r"both 193 passed / 0 failed in CI run 48285329759 \(rootless Docker 29\.10\.1, rootful Docker 28\.0\.4\)"),
        ("no macOS CI", r"No CI run exists for macOS"),
    ],
}

# Phrases no document may contain: they would claim a result nobody has (a macOS CI run, CI evidence for WF-008B
# provisioning, a Docker Desktop or Docker-in-Docker CI pass) or an isolation the matrix marks N or U. The real CI
# result (run 48285329759, rootful and rootless) is pinned positively above, not forbidden.
FORBIDDEN = [
    ("a macOS CI run", r"macOS (CI|GitHub)[^.\n]{0,40}\b(passed|green|succeeded)\b"),
    ("CI evidence for WF-008B provisioning", r"(CI|job)[^.\n]{0,60}WF-008B provisioning[^.\n]{0,30}\b(passed|green|succeeded|verified)\b|WF-008B[^.\n]{0,60}\b(CI|job)[^.\n]{0,30}\b(passed|green|succeeded)\b"),
    ("Docker Desktop or Docker-in-Docker as CI evidence", r"(Docker Desktop|Docker-in-Docker)[^.\n]{0,60}\b(CI|job)[^.\n]{0,30}\b(passed|green|succeeded)\b"),
    ("Docker Desktop as an autonomous runtime", r"Docker Desktop[^.\n]{0,40}\bis (an? )?autonomous"),
    ("a host run that needs a Docker runtime", r"host run (?:still )?(?:needs|requires) (?!no\b)[^.\n]{0,40}runtime"),
    ("the host backend as isolated", r"`host` backend (?:is|provides|gives|offers) (?!no )[^.\n]{0,30}\b(?:isolated|isolation|sandboxed)\b"),
]

passed = failed = 0


def check(cond, label, detail=""):
    global passed, failed
    if cond:
        passed += 1
    else:
        failed += 1
        print("FAIL: %s%s" % (label, (" - " + detail) if detail else ""))


def read(rel):
    p = rel if os.path.isabs(rel) else os.path.join(ROOT, rel)
    with open(p, encoding="utf-8") as f:
        return f.read()


def missing(items, text, flags=re.I | re.M):
    return [label for label, rx in items if not re.search(rx, text, flags)]


texts = {}
for key, name in ADRS.items():
    path = os.path.join(ADR_DIR, name)
    check(os.path.isfile(path), "%s ADR exists" % key, name)
    texts[key] = read(path) if os.path.isfile(path) else ""
docs = {rel: (read(rel) if os.path.isfile(os.path.join(ROOT, rel)) else "") for rel in DOCS}
for rel, text in docs.items():
    check(text != "", "%s exists" % rel)

# -- every ADR file with the WF-008 dates is in the pin (a new ADR cannot slip in unpinned) -------------------------
on_disk = sorted(n for n in os.listdir(ADR_DIR) if n.startswith("20261209-") or n in OLD.values() or n in EGRESS.values())
check(on_disk == sorted(ADRS.values()), "the ADR set on disk equals the pinned set",
      "only on disk: %s; only pinned: %s" % (sorted(set(on_disk) - set(ADRS.values())),
                                             sorted(set(ADRS.values()) - set(on_disk))))

# -- structure ------------------------------------------------------------------------------------------------
for key, text in texts.items():
    check(re.search(r"^\*\*Status:\*\* Accepted", text, re.M) is not None, "%s ADR is Accepted" % key)
    status = text.split("**Status:**", 1)[-1].split("\n", 1)[0]
    if key in EGRESS:
        check("pending" in status.lower() and "WF-008C" in status, "%s ADR status says what is still pending (WF-008C is not done)" % key, status)
    else:
        check("pending" not in status.lower() and "T14 real-Docker CI green, run 48285329759" in status,
              "%s ADR status cites the T14 CI run and no longer says pending" % key, status)
    check(re.search(r"^## Failure shape$", text, re.M) is not None, "%s ADR keeps its failure-shape section" % key)
    if key == "abstraction":
        continue  # this ADR predates the options section: it states the contract and its open questions instead
    check(re.search(r"^## Options considered$", text, re.M) is not None, "%s ADR has an options section" % key)
    check(re.search(r"^### Option [A-Z][^\n]*\((rejected|not chosen|not required|out of scope|refused)", text, re.M | re.I) is not None,
          "%s ADR names a rejected alternative" % key)
for key in OLD:
    check(re.search(r"^## Amended 2026-12-09 \(final implementation\)$", texts[key], re.M) is not None,
          "%s ADR carries the dated final-implementation section" % key)
for key in NEW:
    check(re.search(r"^### Option B - [^\n]*\(rejected\)$", texts[key], re.M) is not None,
          "%s ADR names Option B as its rejected alternative" % key)
    check(re.search(r"^\*\*Date:\*\* 2026-12-09", texts[key], re.M) is not None, "%s ADR is dated 2026-12-09" % key)

# -- topics -----------------------------------------------------------------------------------------------------
for key in ADRS:
    miss = missing(TOPICS[key], texts[key])
    check(not miss, "%s ADR names every required topic" % key, "missing: %s" % ", ".join(miss))

# -- AGENTS.md index ---------------------------------------------------------------------------------------------
agents = docs["AGENTS.md"]
for key, name in ADRS.items():
    check(re.search(r"^- \[%s\] .*\(see docs/adr/%s\)$" % (name[:8], re.escape(name)), agents, re.M) is not None,
          "AGENTS.md has an index line for %s" % name)

# -- error codes ---------------------------------------------------------------------------------------------------
spec = importlib.util.spec_from_file_location("forgeworker_errors_under_test",
                                              os.path.join(ROOT, "wellforge-plugin", "scripts", "forgeworker", "errors.py"))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
codes = sorted(mod.CODES)
check(len(codes) >= 40, "errors.py declares the closed code set", "found %d" % len(codes))
corpus = "\n".join(texts.values())
for code in codes:
    check(re.search(r"(?<![A-Za-z_])%s(?![A-Za-z_])" % re.escape(code), corpus) is not None,
          "error code %r is documented in an ADR" % code)

# -- documents' honesty ------------------------------------------------------------------------------------------------
for rel, items in DOCS.items():
    miss = missing(items, docs[rel])
    check(not miss, "%s states every required limit" % rel, "missing: %s" % ", ".join(miss))
for rel, text in list(docs.items()) + [("ADR:" + k, v) for k, v in texts.items()]:
    for label, rx in FORBIDDEN:
        m = re.search(rx, text, re.I)
        check(m is None, "%s makes no claim of %s" % (rel, label), m.group(0) if m else "")

# -- wiring -----------------------------------------------------------------------------------------------------------
for rel in ("scripts/check-all.sh", ".github/workflows/ci.yml"):
    check("forgeworker-adr.test.py" in read(rel), "%s runs forgeworker-adr.test.py" % rel)
check(os.path.isfile(os.path.join(ROOT, "docs", "WORKER-ISOLATION-MACOS-CHECKLIST.md")), "the macOS Lima checklist exists")


# -- mutants: the check must be able to fail --------------------------------------------------------------------------
def without(text, rx, flags=re.I | re.M):
    """`text` with every line a match of `rx` touches removed, until none is left - a topic stated in several
    places is gone only when all of them are."""
    for _ in range(200):
        m = re.search(rx, text, flags)
        if m is None:
            return text
        start = text.rfind("\n", 0, m.start()) + 1
        end = text.find("\n", m.end())
        text = text[:start] + (text[end + 1:] if end >= 0 else "")
    raise AssertionError("could not remove %r" % rx)


for key in ADRS:
    for label, rx in TOPICS[key]:
        if re.search(rx, texts[key], re.I | re.M) is None:
            continue  # already reported above
        check(label in missing(TOPICS[key], without(texts[key], rx)),
              "mutant: removing %r from the %s ADR is detected" % (label, key))
for rel, items in DOCS.items():
    for label, rx in items:
        if re.search(rx, docs[rel], re.I | re.M) is None:
            continue
        check(label in missing(items, without(docs[rel], rx)),
              "mutant: removing %r from %s is detected" % (label, rel))
for label, rx in FORBIDDEN:
    planted = ("Planted: the macOS CI run passed. The CI job proved WF-008B provisioning passed. The Docker Desktop CI job passed. "
               "The `host` backend is isolated. Docker Desktop is an autonomous runtime. A host run still needs the node's registered Docker runtime.\n")
    check(re.search(rx, planted, re.I) is not None, "mutant: the forbidden-phrase check %r can fire" % label)

if failed:
    print("\n%d passed, %d failed" % (passed, failed))
    sys.exit(1)
print("forgeworker-adr: %d passed, 0 failed" % passed)
