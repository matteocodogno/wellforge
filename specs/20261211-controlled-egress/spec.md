---
id: 20261211
slug: controlled-egress
status: done
done: 2026-12-27
approved: 2026-12-11
approved_by: maintainer (WF-008C design approval, decisions D1-D7)
rigor: production
risk: critical
created: 2026-12-11
envelope:
  preauthorized:
    - local commits and pushes of branch wf008c-controlled-egress (after the secret and sensitive-artifact checks)
    - Linux CI verification on GitHub-hosted runners (rootful and rootless dockerd)
  budgets:
    fix_rounds: 3
    review_rounds: 1
    usd: 0
---

# WF-008C: Controlled Egress

## Problem

WF-008A gives an isolated worker one of `none`, `run-local` or, on trusted-development nodes, `unrestricted`. A
cloud-connected harness needs to reach its model API. It cannot do that under `none` or `run-local`, and `unrestricted`
is refused on autonomous nodes. Credentials are granted only under enforced `none`/`run-local`
(`docs/adr/20261209-autonomous-capability-gate.md`). As a result, no cloud-connected harness can run isolated.
`specs/20261207-workspace-isolation/spec.md` (Controlled egress, D-decomposition) makes controlled egress a mandatory
prerequisite for autonomous cloud-harness execution.

## Goal

Add one new network policy value, `controlled-egress`. A worker under it can open TLS connections only to the exact
hostnames of one named, trusted egress profile. Enforcement is preventive, sits outside the worker, and fails closed.
The pod, forwarder and relay use no privileged component. On an installed Linux node, one guest-local privileged control
backs them up independently of the relay: the Linux egress guard, installed and verified by the WellForge installer
(amendment A1).

## Threat model (delta to WF-008A plan §2)

- **Untrusted:** the worker, repository content, commands, dependencies, artifacts and the run's service containers.
  Any of them may deliberately try to bypass the policy.
- **Trusted:** the control plane, the relay and forwarder code (shipped as data by the control plane, exactly like
  `probe_script.py`), the egress catalogue in the root-owned node configuration directory (amendment A2), the Linux
  egress guard and the installer that manages it (amendment A1), the authorization verifier registered by WF-009/WF-010,
  and the node administrators.
- **Out of scope:**
  - data the worker intentionally sends to an authorized destination;
  - misuse of a credential the worker was granted;
  - application-level destinations inside TLS (domain fronting through the HTTP `Host` header on shared TLS front ends);
  - content-level DLP;
  - TLS interception;
  - a kernel, VM, hypervisor or rootlesskit escape (WF-008B D1);
  - AF_VSOCK from dockerd and slirp4netns, which run outside a container (accepted residual of D1 as amended; containers
    are kept from AF_VSOCK by Docker's default seccomp profile, and the node service is address-family restricted).

## Guarantee (the precise claim)

Under `controlled-egress`, every external TCP connection that originates in the run's pod is a TLS connection that
meets all of the following:
- it is relayed by the run's own relay;
- it goes to port 443;
- it goes to a hostname that exactly equals one destination of the run's bound policy snapshot;
- its ClientHello SNI equals that hostname;
- its address came from the relay's own resolution and is globally routable.

No other external path exists from the pod: there is no network interface besides `lo`. This is a claim about the
*connection target*. It is not a claim about the encrypted application-level destination or about the content.

**On an installed Linux node** (the `forge-node` service, the only autonomous deployment target, I14), and
independently of the relay, the Linux egress guard drops every non-global destination, and every local address of the
node, for the sockets of the service identity and its subordinate uids. The one exception is the guest's stub resolver
(`127.0.0.53:53`, UDP only), and it is verified (amendment A1). On such a node, whatever its profile, the service neither
reports ready nor dispatches while the guard is not proven, so a compromised relay there still cannot reach the node's
hypervisor gateways, private networks or metadata endpoints.

**Elsewhere** no guard runs, and the Guarantee rests on the pod, the forwarder and the relay alone, including the relay's
own address policy (AC-3.4). That covers the container backend used outside an installed node, such as the real-daemon
test suites, and a trusted-development use of it.

## User stories and acceptance criteria

### US-1: An explicit, versioned, trusted policy
- **AC-1.1:** `controlled-egress` is a new policy value. `none`, `run-local` and trusted-development `unrestricted` keep
  their semantics.
  - `allowlist` stays refused (`network_policy_unsupported`) and is never reinterpreted.
  - There is no downgrade path: an egress failure never yields another policy.
- **AC-1.2:** A request names an egress *profile*, never destinations. The effective policy is resolved from the
  protected node catalogue: `<etc>/egress.json` in the root-owned node configuration directory, root 0644, written only
  by root (`forge-node catalogue set`) and only read by the service, with every path component checked for root
  ownership. It is never in the service-writable state directory (amendment A2).
  - An unknown profile is refused, and so are a missing catalogue, a catalogue that is not protected, and a malformed
    catalogue.
  - A request that carries a profile under any other policy is refused.
- **AC-1.3:** v1 destinations have these properties:
  - each is an exact canonical FQDN: lowercase LDH labels, at least 2 labels, no trailing dot, no wildcard, not an IP
    literal, total length at most 253;
  - the port is 443 only;
  - at most 16 destinations, with no duplicates;
  - each has a class from `model_provider`, `registry`, `repository`, `project`.

  Anything else is refused at catalogue load.
- **AC-1.4:** The effective policy is an immutable snapshot with a `policy_digest`, which is the SHA-256 of its
  canonical JSON. A `binding_digest` covers the policy digest, run, attempt and runtime. Both are recorded in:
  - the negotiation result;
  - the relay's command and labels;
  - the relay's readiness report;
  - every managed egress resource label;
  - the evidence.
- **AC-1.5:** Authorization comes from a trusted component.
  - **Autonomous nodes:** an egress verifier registered in process (`authz.register_egress`, once, never replaced) must
    approve `(profile, policy_digest, run_id, attempt_id)`. Without one, the policy is refused.
  - **Trusted-development nodes:** the caller's authorization record is required. It is evidence, as for `unrestricted`.

### US-2: Preventive enforcement outside the worker
- **AC-2.1:** The worker and services run in the WF-008A pod: a sandbox with `NetworkMode=none`, joined by the other
  containers through `container:<sandbox id>`.
- **AC-2.2:** A trusted forwarder container joins the pod and listens on `127.0.0.1:3128`. Its only outbound path is a
  Unix socket in a run-owned tmpfs volume.
- **AC-2.3:** A trusted relay container is the only component with an external interface. It sits on its own run-owned
  bridge and serves that socket.
  - The relay and forwarder run as a uid distinct from the worker's, with no capabilities, a read-only root,
    `no_new_privs`, bounded pids and memory, and no published ports.
  - The worker and services mount neither the socket volume nor any runtime socket, host path or relay configuration.
  - The relay and forwarder run on a separate, verified enforcement image, never on the worker image (design review,
    finding 1).
  - They have a hard lifetime (`ttl_s`): they exit at the run's timeout plus a margin even if no controller is left
    (finding 2).
- **AC-2.4:** Proxy environment variables are a convenience. A worker that ignores or changes them still has no
  external path. Only `HTTPS_PROXY` and `https_proxy` are set (finding 11).

### US-3: The relay (D2)
- **AC-3.1:** Request parsing is CONNECT-only, strict and bounded:
  - the head is at most 8 KiB, ASCII, with `\r\n` line endings and at most 32 header fields;
  - the request line is exactly `CONNECT <fqdn>:443 HTTP/1.1`;
  - no body headers are allowed;
  - the head must be complete within 10 s.

  Anything else is answered with `400` or `405` and closed.
- **AC-3.2:** A host outside the snapshot or a port other than 443 gets `403`. An IP literal also gets `403`.
- **AC-3.3:** After `200`, the relay reads the TLS ClientHello across records and partial reads, within a total bound of
  16 KiB and 10 s. It requires exactly one `host_name` SNI equal to the CONNECT host.
  - It refuses: missing SNI, ECH (`0xfe0d`), duplicate extensions, a non-handshake record, a malformed length, and SSLv2
    or SSLv3.
  - It forwards the buffered bytes unchanged and never terminates TLS.
- **AC-3.4:** The relay resolves the host once, as an absolute name (`host.`), through the relay container's resolver
  (the run bridge's embedded DNS, which forwards to the node's resolver).
  - If **any** answer is forbidden, the connection is refused.
  - Forbidden means non-global, multicast, reserved or documentation space, plus every IPv6 form that embeds or
    translates IPv4 (`::ffff:0:0/96`, `::/96`, `64:ff9b::/96`, `64:ff9b:1::/48`, `2002::/16`, `2001::/32`). RFC 1918,
    CGNAT/Tailscale `100.64/10`, `fd7a:115c:a1e0::/48`, link-local and metadata are covered by the same rule.
  - The relay connects only to the vetted addresses, and never resolves a second time.
- **AC-3.5:** Bounds:
  - at most 32 concurrent connections, with `503` beyond that;
  - a fixed 64 KiB buffer per direction;
  - 300 s idle and 3600 s total per connection;
  - 10 s connect;
  - a bounded thread and pid count.
- **AC-3.6:** The log is one JSON line per connection: canonical host or `invalid`, port, decision, reason, byte counts
  and duration. It never contains credentials, request bodies, raw protocol bytes or header values.

### US-4: Verification and readiness
- **AC-4.1:** Negotiation: the matrix cell (`container`, `controlled-egress`) requires the WF-008A checks
  (`closure`, `continuity`, `selftest`, `pod_selftest`), then `egress_authorization`, then `egress_selftest`.
  - The egress self-test is run by the control plane. It builds a disposable pod, forwarder and relay with the run's
    snapshot.
  - It judges in-pod observations from a probe container. The worker is never involved.
  - Missing or crashing checks are `unverifiable`.
- **AC-4.2:** The self-test and the launch-time verification judge all of the following. Connectivity alone is never
  accepted.
  - the interfaces are `lo` only;
  - the direct forbidden destinations are unreachable: IPv4, IPv6, DNS, host/gateway/Lima/metadata;
  - the relay's readiness report matches the binding digest;
  - the proxied refusals: a host not in the policy, an IP literal, port 80, a non-CONNECT request, an SNI mismatch;
  - the positive control: CONNECT plus a full TLS handshake, verified against the image's CA store, to the snapshot's
    first destination.
- **AC-4.3:** Launch runs the same verification against the run's *actual* pod, forwarder and relay before any service
  or worker container is created. A failure aborts before credential delivery.
- **AC-4.4:** Grants are accepted under `controlled-egress` only when the negotiation result carries the egress
  authorization and egress self-test checks. A boolean from the caller is never sufficient.

### US-5: Lifecycle and failure
- **AC-5.1:** The relay container, forwarder container, egress bridge and socket volume are run-scoped. They are
  created through the fence and tracked as WF-007 obligations by the existing kinds and labels (no new store).
  Cleanup removes them like other resources. Unknown ownership blocks reuse (existing quarantine and
  `ownership_mismatch`).
- **AC-5.2:** Loss of the relay, forwarder or sandbox removes every external path by construction.
  - While waiting, the controller checks them each slice. A loss requests cancellation with reason
    `egress_enforcement_lost`, and cancel kills them with the worker.
  - The outcome (I11, reusing the WF-008A result): `status: cancelled`, never `ok`, error `egress_enforcement_lost`
    (lost roles in its detail), the reason in the durable cancel ledger. A loss found right after the worker exits is
    the same outcome. The first cancellation request stands, so an operator cancel stays an operator cancel. Cancel,
    termination verification, collection and cleanup are unchanged. Nothing retries.
  - A controller restart leaves the same bound relay in place. Reconciliation removes it.
    - Each container of the plane (sandbox, relay, forwarder, check) has its own nonce, so its obligation is held by
      identity and never ambiguous (I12).
  - No path creates a network with wider access.
- **AC-5.3:** Cross-run isolation holds: each run has its own pod, relay, bridge and volume. A pod cannot reach another
  run's services, relay or socket.
- **AC-5.4 (amendment A1):** On an installed Linux node, the egress guard is part of the boundary:
  - it drops what the Guarantee section lists, for the service identity and its subordinate uids, independently of the
    relay;
  - it is verified at start, every 5 s and after a restart, by refusals that its own rules count, including its own boot
    wiring (enabled, and required by the service user's manager and by the node);
  - if it cannot be established or verified, it fails closed: the node does not report ready and dispatches nothing, and
    a durable marker keeps it closed until an explicit recovery has re-verified it.

  It never replaces the relay's own address policy (AC-3.4), which is unchanged.

### US-6: Real harness (mandatory before done; separate authorization window)
- **AC-6.1:** A digest-identified worker image containing the supported harness (Claude Code) and the bootstrap
  completes all of the following under `controlled-egress`:
  - authenticated model execution through the relay with a protected non-interactive credential;
  - refusal of unauthorized direct and proxied connections from the same image;
  - verified termination and cleanup.

  Its definition may be prepared now. Build, credentials and paid calls need a separate authorization.
- **AC-6.2: Credential delivery to the authorized isolated worker.**
  - *Traceability:* this is the worker-delivery portion of WF-008B AC-7.2 ("Delivery to the authorized harness"), transferred to WF-008C by operator decision on 2026-12-13 (option B).
    - Provisioning (AC-7.1) and local readiness (AC-7.3) stay with WF-008B.
    - Authenticated model execution (AC-7.4) is AC-6.1.
  - *What must hold:* for each authorized attempt, the slot's value reaches **only** the granted isolated worker, through WF-008A grants. It stays available to later authorized attempts without re-reading the source (WF-008B plan §5.4).
  - *How it is verified:* by digest comparison inside the worker against trusted expected evidence, never by echoing the value.
  - *Where:* the protected provisioning and delivery path on an installed node, with a high-entropy synthetic non-provider value (G1). The details are in `integration.md` §2.3, scenarios K1–K8.
  - *What it does not cover:* passing AC-6.2 does not satisfy AC-6.1 or D7.

## Non-goals

- Wildcards, ports other than 443, plain HTTP, UDP or QUIC, SSH.
- TLS interception, content-level DLP.
- The WF-010 policy engine.
- Scheduler logic: WF-009 consumes negotiation.
- Host firewalls and privileged helpers. (Amended 2026-12-22, D1: a guest-local egress guard managed by the installer is in
  scope; the host's own firewall stays out of scope.)
- Any change to WF-008B's installer or credential broker beyond the operator-approved changes listed in amendment A3.
- Enabling autonomous cloud-connected rollout.

## Dependencies

- **WF-008A** (main): the pod, fence, obligations, images and authz. This feature also changes WF-008A's runtime
  continuity (amendment A4).
- **WF-008B:** the catalogue location in the deployment contract, the doctor check, and relaxing the `cloud_connected`
  pin, after it is integrated.
- **WF-009:** a `network_policy` value plus `egress_profile` in the envelope, gates on `none` (its D-NET-1), the
  verifier registration, and the container harness adapter, after it is integrated.

## Amendments (2026-12-27, approved by the operator on 2026-12-27; `decisions.md`)

These amendments align the spec with architectural decisions the operator had already approved during implementation.
None of them removes or weakens a guarantee or an acceptance criterion. Every decision is recorded in `decisions.md` and
`integration.md`, which hold the evidence.

- **A1: the Linux egress guard** (D1 as amended on 2026-12-22, after the G1 5.2b finding; `integration.md` §7.54-§7.56;
  the durable fail-closed in §7.60). It changes the Goal, the threat model, the Guarantee and the non-goals, and adds
  AC-5.4.
- **A2: the catalogue location** (I1, revised by the maintainer on 2026-12-12; `integration.md` §1, I1 row). It changes
  AC-1.2 and the threat model. The behaviour AC-1.2 requires is unchanged: an unknown profile, a missing, unprotected or
  malformed catalogue, and a profile under another policy are all refused.
- **A3: changes to WF-008B's installer and credential broker**, each approved by the operator:
  - the production wiring and the complete protected bundle, including the credential-removal behaviour (G-A, G-C:
    installed-node integration closure, 2026-12-14);
  - the classic Docker image store, enforced and verified (2026-12-14; it amends WF-008B's deployment contract);
  - installing and boot-wiring the egress guard, with its stop timeout scoped to the service user's manager (A1;
    2026-12-22, §7.56 and §7.60);
  - a fresh runtime directory on every guard restart, and a node that requires its user manager (2026-12-23, §7.64).
- **A4: WF-008A runtime continuity** (operator, 2026-12-22, §7.59-§7.61):
  - a new runtime epoch after a same-identity daemon restart;
  - one canary when epoch rotations race;
  - epoch canaries numbered by a persisted monotonic counter.

  Fencing, ownership, lease and isolation guarantees are unchanged.

Outside this feature's scope, and recorded separately: the Spring Boot 4.0.10 → 4.0.11 update for GHSA-hjgg-fgrg-v37h in
the `spring-kotlin-react` template (operator, 2026-12-22, a separate maintenance fix; `integration.md` §7.59 and §7.65).
It is carried on this branch, as the operator directed, so that the integration CI's dependency gate passes; it changes
nothing in this feature.

