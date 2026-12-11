# WF-008C decisions

## Maintainer decisions (2026-12-11, design approval)

- **D1:** use option A: a loopback-only pod, a trusted forwarder, a private Unix socket, and a per-run relay that is the
  only component with external connectivity.
  - No host firewall and no privileged enforcement.
  - Proxy variables are never the boundary.
- **D2:** a minimal stdlib CONNECT relay. Its requirements:
  - strict, bounded parsing;
  - port 443 only;
  - the ClientHello SNI must equal the host, and missing SNI or ECH is refused;
  - every resource bounded;
  - one resolution, and the connection goes only to a validated address;
  - IPv6 translation forms refused;
  - no TLS interception;
  - no secrets in logs.

  It needs adversarial, resource-exhaustion and targeted mutation tests. **Stop rule:** if substantial protocol
  machinery becomes necessary, reconsider a mature component.
- **D3:** controlled-egress v1. `allowlist` stays fail-closed and is never reinterpreted. Destinations are exact FQDNs,
  port 443, a bounded count, no wildcards and no IP literals. There is no downgrade path.
- **D4:** a protected node catalogue with named profiles. The snapshot and its digest are bound to the request, run,
  attempt, relay configuration, resources and evidence.
  - The verifier is trusted. An untrusted boolean or a self-test the worker produced is never enough.
  - Credentials are refused before delivery when enforcement is not established.
  - The autonomous gate stays fail-closed.
- **D5:** Linux CI on rootful and rootless dockerd is approved. The disposable Lima instance is approved in principle,
  but the window is separate: no instance now, and no change to the WF-008B node. Do not reuse evidence across
  topologies.
- **D6:** accepted residuals:
  - data sent to an authorized destination;
  - misuse of a granted credential;
  - CONNECT plus SNI cannot establish the application-level destination.

  Domain fronting is a documented limitation. The narrowest model-provider set is used, and there are no broad CDN
  profiles for convenience.
- **D7:** a real isolated harness run is mandatory before done, in a separate authorization window. The image
  definition may be prepared now, but not built or published. No credentials and no paid calls.

## Implementation decisions

- **Two new error codes** (`egress_not_authorized`, `egress_enforcement_lost`), added to WF-008A plan §5.4. Everything
  else reuses existing codes.
  - Why: the closed set is pinned, and the egress failures map onto existing classes.
  - Where: errors.py, and specs/20261207-workspace-isolation/plan.md §5.4.
- **The catalogue is `egress.json` in the node state directory**, read under the same `fs` owner checks as `node.json`.
  - Why: it is the protected, node-owned location WF-008A already trusts. The WF-008B deployment-contract location is
    an integration decision (T8).
  - Where: egress.py.
- **The relay and forwarder use a separate verified ENFORCEMENT image (`adapters/egress-image`), at uid 10002.**
  Superseded: the first plan used the worker image's Python (design review, finding 1).
  - Why: a worker image carries untrusted build-time dependencies that could replace the standard library the relay
    runs on. The enforcement image is verified with `images.verify` exactly like the worker image and is refused if it
    is the worker image. The relay code is still shipped as data. A distinct uid keeps both out of the worker uid's reach.
  - Where: container.py, run.py (`egress_image` in the request), adapters/egress-image.
- **The socket volume is a tmpfs-backed local volume** with `uid=10002,mode=0700`.
  - Why: no root chown helper is needed, and nothing reaches disk.
  - Where: container.py.
- **The relay refuses when ANY resolved address is forbidden**, not only the one it would pick.
  - Why: a mixed answer is a rebinding signal, and the stricter rule is simpler to verify.
  - Where: egress_relay.py.
- **The autonomous cell is ENFORCED but has no production verifier**, so it is unavailable in practice.
  - Why: it reuses the "verifier necessary, not sufficient" gate. Rollout stays off without a special flag.
  - Where: policy.py, authz.py.
- **The real-daemon tests are a section of `forgeworker-docker.test.py` (X1–X4)**, not a second suite.
  - Why: both CI jobs already run that suite with `WF_REQUIRE_DOCKER=1`; the section reuses its node, runtime, rigs,
    label sweep and teardown, so no CI wiring changes and nothing can be skipped.
  - Where: wellforge-plugin/scripts/tests/forgeworker-docker.test.py.
- **The run-level real test (X4) registers a TEST egress verifier** through the production API in the controller child.
  - Why: no production verifier exists (the autonomous rollout stays off); the same case first shows the refusal
    without one. The test double proves the plumbing, not an authorization policy.
  - Where: forgeworker-docker.test.py `child_env`.

## Design review (1 round, independent reviewer, 2026-12-11)

All 13 findings were adopted:

| # | Finding | Disposition |
|---|---|---|
| 1 | Relay on the worker image: untrusted dependencies under trusted code | Separate verified enforcement image `adapters/egress-image` |
| 2 | No lifetime after controller loss | `ttl_s` in the relay configuration; both processes `os._exit` at expiry |
| 3 | The trusted-development grant gate skipped the egress check | The egress gate runs before the trusted-development branch of `check_grants` |
| 4 | Launch could take a snapshot not produced by negotiation | `run.py` passes only `neg.egress`; the backend refuses an unbound snapshot |
| 5 | Readiness and log share one stream | Readiness is the first line; the rest (including bytes read past it) goes to the log pump |
| 6 | Resolver claim too strong | Absolute name `host.`, nameservers in the readiness line, wording narrowed |
| 7 | The grant verifier could not see the egress policy | It receives `egress_profile` and `policy_digest` under controlled-egress |
| 8 | ADR and plan overstated prior evidence | "Already proven" removed; the real-daemon section X carries the new primitives |
| 9 | Missing IPv6 prefixes | `3fff::/20`, `5f00::/16`, `::ffff:0:0:0/96`, with table-only tests |
| 10 | Canonicalization edge cases | ASCII-first, `\Z` anchors; tests added |
| 11 | Plain HTTP proxy variables and service uid collision | `HTTPS_PROXY`/`https_proxy` only; services at uid or gid 10002 refused |
| 12 | Volume options unchecked | `Options` verified, `nocopy` mount; a mismatched volume of ours is recorded then refused |
| 13 | Missing tests | Added in the egress, policy, backends, run and real-daemon suites |

Found during implementation: bytes that arrived in the same frame as the relay's readiness line were dropped from
the log (C35 caught it). The backend now hands them to the log pump first.
