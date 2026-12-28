# 20261211 - Controlled Egress: a Loopback-Only Pod, a Trusted Forwarder and a Per-Run CONNECT Relay Behind a Unix Socket

**Date:** 2026-12-11  
**Status:** Accepted. The design was approved on 2026-12-11 (WF-008C, decisions D1–D7). T1–T7 are implemented on the WF-008C branch; Linux CI evidence, the Lima window and the real-harness acceptance (US-6) are pending.  
**Deciders:** the WellForge maintainer, owner of WF-008C (spec `specs/20261211-controlled-egress/spec.md`, plan `specs/20261211-controlled-egress/plan.md`)  
**Project:** wellforge (`wellforge-plugin/scripts/forgeworker/egress.py`, `backends/egress_relay.py`, `backends/container.py`, `policy.py`, `authz.py`)

---

## Context

A cloud-connected harness has to reach its model API. WF-008A allows grants only under enforced `none` or `run-local`, and refuses `unrestricted` on autonomous nodes. That leaves no isolated way to run such a harness. We need an outbound boundary with these properties:
- it is preventive and outside the worker's control;
- it works on rootless Docker inside a Lima VM on macOS, and on Linux;
- it needs no privileged component and changes no host firewall.

## Decision

- **A new policy value, `controlled-egress`.** `none`, `run-local` and trusted-development `unrestricted` keep their meaning. `allowlist` stays refused (`network_policy_unsupported`) and is never reinterpreted, and no failure downgrades a run to another policy.
- **Topology.** The worker and services run in the WF-008A pod, whose network namespace has only `lo`.
  - A trusted forwarder joins the pod. It listens on `127.0.0.1:3128` and relays bytes to a Unix socket in a run-owned tmpfs volume.
  - A trusted relay, in its own container on its own run-owned bridge, serves that socket. **The relay is the only component with an external interface.**
  - The worker and services mount neither the socket volume nor any runtime socket.
- **Proxy variables are a convenience, never the boundary.** A worker that ignores `HTTPS_PROXY` has no route at all. The kernel enforces this by giving it no interface.
- **The relay is minimal and CONNECT-only.** It is standard-library code, shipped as data like the probe:
  - an exact canonical FQDN from the run's snapshot;
  - port 443 only;
  - one resolution, which is refused if any answer is non-global or an IPv6 form that embeds or translates IPv4;
  - a connection only to a vetted address;
  - the ClientHello SNI must equal the CONNECT host, and missing SNI or ECH is refused;
  - TLS is never terminated;
  - every resource is bounded, and the log carries no secrets.
- **The policy comes from the node, not the request.** A request names an egress profile. The destinations come from `egress.json` in the protected node state directory. The resulting immutable snapshot carries a `policy_digest` and a `binding_digest`, the latter over policy, run, attempt and runtime. The binding digest is recorded on the relay, its labels, the negotiation result and the evidence.
- **Authorization is trusted.**
  - On autonomous nodes, an egress verifier registered in process must approve the `(profile, policy_digest, run, attempt)` tuple. Otherwise the request fails with `egress_not_authorized`.
  - On trusted-development nodes, the caller's authorization record is required. It is evidence, never proof.
  - Production code registers no verifier, so autonomous use stays unavailable until WF-009/WF-010 registers one.
- **Verification is by observation, never by flags.** The negotiation self-test (a disposable stack) and the launch verification (the run's own stack) both use a probe container at the worker's uid inside the pod. Both must show:
  - `lo` only;
  - every forbidden direct destination unreachable;
  - proxied refusals for a host not in the policy, an IP literal, the wrong port, a non-CONNECT request and a mismatched SNI;
  - a positive TLS handshake to an allowed destination.

  Launch verification runs before any worker exists, so credentials are delivered only after it passes. Under `controlled-egress`, grants need both egress checks in the negotiation result.
- **Failure means no connectivity.** If the relay, forwarder or sandbox dies, the pod has no path out. The controller then requests cancellation with `egress_enforcement_lost`. The resources are WF-007 obligations of existing kinds, removed by the existing cleanup and reconciliation; no new store is added.

## Failure shape

**Shape:** enforcement placed where the enforced party can reach it. Examples: a proxy variable the worker can unset, a firewall rule in a namespace the worker administers, a policy file in the worker's workspace, a self-test result the worker reports about itself.

**Recognising it elsewhere:** for each control, ask where the denial physically happens and who can change that place. If the answer is "a process or file the untrusted party can touch", the control is advisory.

## Options considered

### Option A - Loopback-only pod + Unix-socket relay (chosen)
**Pros:**
- The kernel provides the boundary: the worker has no interface.
- No privilege and no firewall.
- It builds on primitives WF-008A verified for `run-local` (the `none` pod, joiners by recorded id). What is new (the
  tmpfs socket volume, a Unix socket crossing namespaces through a volume, the relay's resolver on a run bridge) has its
  own real-daemon section (X) and is not assumed from that evidence.
- Destinations are matched by name, which keeps precision on CDNs.

**Cons:**
- Two more containers per run.
- The relay is new trusted code.

### Option B - Firewall rules with DNS-pinned IP sets (rejected)
- Needs CAP_NET_ADMIN in a namespace, or root on the host or guest.
- Matching by IP is imprecise behind CDNs and races with DNS.
- Behaviour differs per rootlesskit driver.

### Option C - `--internal` network with a dual-homed proxy (rejected)
- The worker would have an interface.
- WF-008A E9 showed `--internal` reaching host listeners through the gateway on rootful daemons.

### Option D - Squid or another mature proxy (not chosen for v1)
- Mature, but it puts a large parser in front of untrusted input and needs its own image provenance.
- The stop rule: if the relay ever needs more than the CONNECT head and a read-only ClientHello walk, this option is re-evaluated (D2).

## Error codes

| Code | Meaning |
|---|---|
| `egress_not_authorized` | No verifier is registered, the verifier did not return exactly `True`, or a trusted-development request has no authorization record |
| `egress_enforcement_lost` | The relay, forwarder or sandbox stopped while the worker ran; the attempt is cancelled and cleaned up |

Every other egress failure reuses an existing code:
- `network_policy_unsupported`, with reasons `egress_catalogue_missing`, `egress_catalogue_invalid`, `egress_profile_unknown` and `egress_unverified`;
- `unverifiable`, for a missing hook.

## Consequences

### Positive
- A cloud-connected harness can run isolated with its credential. The guarantee is narrow and stated precisely: only the *connection target* is authorized.
- No privileged component exists, so there is no host attack surface to add.

### Negative and limitations
- **Domain fronting through the HTTP `Host` header** inside TLS, on shared front ends, is not prevented. Only SNI is bound. A profile that needs an application-level destination guarantee is refused rather than overstated.
- **Data sent to an authorized destination** is not prevented, and neither is misuse of a granted credential. There is no content-level DLP and no TLS interception.
- **DNS resolution is the node's.** The relay resolves the absolute name through its bridge's embedded DNS. A hostile host resolver is outside the threat model. Private answers are refused anyway.
- **Only the first ClientHello is inspected.** After a TLS 1.3 HelloRetryRequest the second ClientHello is spliced unchecked; a different SNI there makes the server abort, so it is a residual, not a bypass.
- **Enforcement code needs its own image.** The relay and forwarder run on a separate, verified enforcement image (`adapters/egress-image`), never the worker image, and have a hard lifetime (`ttl_s`) so a lost controller cannot leave a relay running.
- **Real-daemon evidence:** Linux CI is pending. The Lima reference topology needs its own window, because WF-008A's `gvisor-tap-vsock` evidence does not cover WF-008B's driver. The real-harness run (US-6) is mandatory before WF-008C is done.

## Amendment note (2026-12-27)

The spec was amended, and the operator approved amendments A1-A4 and AC-5.4 on 2026-12-27
(`specs/20261211-controlled-egress/decisions.md`, last section). Where this ADR says otherwise, the amended spec and
`plan.md` govern:
- **Privileged component (A1):** the pod, forwarder and relay still use none. On an installed Linux node, the Linux
  egress guard (root, nftables, installed and verified by the installer) backs them up independently of the relay; it
  changes no host firewall. Elsewhere no guard runs.
- **Catalogue (A2):** `<etc>/egress.json` in the root-owned node configuration directory, not the state directory.
- **Evidence:** Linux CI, the Lima G1 windows and the US-6 harness runs are no longer pending; they are recorded in
  `integration.md` §7 and summarized in `g1/TRACEABILITY.md`. The attempt authorization used on the installed node is
  recorded there too.

## Links
- Spec: `specs/20261211-controlled-egress/spec.md`
- Plan: `specs/20261211-controlled-egress/plan.md`
- `docs/adr/20261209-autonomous-capability-gate.md` (grants and the verifier); `docs/adr/20261207-container-backend-profile.md` (the pod)
