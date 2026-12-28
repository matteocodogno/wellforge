---
spec: 20261211
status: approved
approved: 2026-12-11
---

# Plan: controlled egress (WF-008C)

The spec holds the requirements; this file is the only design source. The ADR
`docs/adr/20261211-controlled-egress-relay.md` records the architecture decision and points here. Everything reuses the
WF-008A mechanisms: pod, fence, obligations, image verification, authz registry, probe-as-data and the real-daemon suite.

*Synchronized 2026-12-27 with spec amendments A1-A4 (approved by the operator on 2026-12-27, `decisions.md`):* the catalogue location
(§2, I1 as revised on 2026-12-12) and the Linux egress guard (§14, D1 as amended on 2026-12-22). The installer and
WF-008A runtime-continuity changes are designed in `integration.md` §7.14-§7.17 and §7.56-§7.64, which this file does not
repeat.

## 1. Topology (per run)

```
 pod netns (lo only)                                   relay netns (run-owned bridge wf-net-…)
 ┌───────────────────────────────────────────┐         ┌──────────────────────────────────────────┐
 │ sandbox (none; WF-008A anchor)            │         │ relay  uid 10002, cap-drop ALL, ro root  │
 │ forwarder  uid 10002  127.0.0.1:3128 ─────┼─unix──▶ │  /egress/relay.sock (tmpfs volume, 0700) │──▶ internet :443
 │ services, worker  uid 10001 (no /egress)  │  sock   │  CONNECT allowlist + SNI + resolve-once  │   (vetted global addrs)
 └───────────────────────────────────────────┘         └──────────────────────────────────────────┘
```

- **Socket volume:** `wf-egv-<run8>-<nonce>`, a local volume of type tmpfs: `o=size=1m,uid=10002,gid=10002,mode=0700`.
  - It is mounted at `/egress:nocopy` in the relay and the forwarder only.
  - No root helper is needed, and nothing reaches disk.
  - The daemon's answer is checked: name, labels, then the exact `Options`. A volume whose labels match (it is ours: the
    nonce) but whose options differ is recorded first, so cleanup removes it, then refused (`ownership_mismatch`,
    `volume_options`).
- **Containers:** relay `wf-egr-…` on bridge `wf-net-…`; forwarder `wf-fwd-…` with `NetworkMode=container:<sandbox>`.
  - Both use the separate verified ENFORCEMENT image `adapters/egress-image` (review finding 1: never the worker
    image, whose build-time dependencies are untrusted), verified with `images.verify` exactly as the worker image,
    refused if it is the worker image, and refused unless its provenance is the enforcement definition the LIBRARY pins
    (`egress.ENFORCEMENT_IMAGE`: Dockerfile, base and packages), whatever definition the request names. Configuration is library-defined (`profile_config`): `user=10002:10002`,
    `PidsLimit` 96, 256 MiB, 0.5 CPU, `Binds=[<vol>:/egress:nocopy]`, and empty `PortBindings`.
  - The command is `python3 -I -S -c <egress_relay.py source> relay|forward <challenge> <config json>`, shipped as data
    exactly like `probe_script.py`.
  - The configuration carries `ttl_s`, a hard lifetime (review finding 2): the run's timeout plus 600 s, or 600 s for a
    self-test. At `ttl_s` both processes exit, whether or not a controller is still alive, so a lost controller never
    leaves an open relay behind.
  - The relay's readiness line is its first stdout line. The attach session is then kept, and the bytes already read
    past that line are handed to the controller's log pump first (`egress.log` in the attempt directory, owner-only,
    capped).
- **Reused kinds:** the bridge is a `network`, the containers are `container`, the socket volume is a `volume`. All carry
  the run and attempt labels, the nonce, `wf.kind`, and `wf.egress.binding=<binding_digest>`.

## 2. Contract: `forgeworker/egress.py` (host side, pure)

- `CATALOGUE_FILE = "egress.json"` in the root-owned node configuration directory, `<etc>/egress.json` (I1 as revised
  on 2026-12-12; first planned in the node state directory, which the service itself could rewrite). Root writes it
  (`forge-node catalogue set`), at 0644; the service only reads it, through `fs.open_dir_chain` with every directory
  component owned by root and not group- or other-writable. The file must be regular, no symlink, one link, root-owned,
  not group- or other-writable, with a 64 KiB bound.
  - Schema: `{"schema": "wellforge.egress-catalogue/1", "profiles": {<name>: {"destinations": [{"host", "class"}]}}}`.
  - Profile names match `[a-z][a-z0-9-]{0,47}`, with at most 32 profiles.
  - Validation is strict: unknown keys anywhere are refused.
- `canonical_host(text)`:
  - lowercase first;
  - each label matches `[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?`;
  - at least 2 labels, total ≤ 253, no trailing dot;
  - the TLD is not all-numeric;
  - not an IP literal by `ipaddress`.

  The same function exists, byte-identical, in the relay. The suite pins equality.
- `Snapshot`: frozen, with `profile`, `destinations` (a sorted tuple of `(host, 443, class)`), `policy_digest`,
  `binding_digest`, `run_id`, `attempt_id` and `runtime_id`.
  - `policy_digest = sha256(canonical JSON {schema, profile, destinations})`.
  - `binding_digest = sha256(canonical JSON {policy_digest, run_id, attempt_id, runtime_id})`.
- `resolve(state_dir, profile, *, run_id, attempt_id, runtime_id, owners, allow_sticky) -> Snapshot`.
  - A missing or bad catalogue, an unknown profile, or invalid destinations raise `network_policy_unsupported`, with
    `reason` one of `egress_catalogue_missing`, `egress_catalogue_invalid` or `egress_profile_unknown`.
  - An unsafe path raises `fs_unsafe_path`.
- `relay_config(snapshot)` returns the JSON the relay receives: hosts, port, digests and limits. It never contains a
  credential.

## 3. Relay and forwarder: `forgeworker/backends/egress_relay.py` (in-container, stdlib, ≤ 40 KiB)

**Relay** (`relay` mode).
- On start:
  - it binds `/egress/relay.sock` with `umask 077`;
  - it prints one readiness line `{"challenge", "mode": "relay", "binding_digest", "policy_digest", "obs": {uid, gid, caps, no_new_privs, seccomp}}`;
  - after that it prints connection-log JSON lines on stdout.
- Per connection, through a bounded semaphore of 32 (`503` when full):
  1. **Head:** read the head into a `bytearray` (bounded to 8 KiB, deadline 10 s, partial reads handled). Then parse it:
     - the input must be ASCII and must not contain `\0`;
     - the request line is `CONNECT SP host:port SP HTTP/1.1`, with a single SP;
     - each header line matches `^[!#$%&'*+.^_`|~0-9A-Za-z-]+:[ \t]*[\x21-\x7e]?([\x20-\x7e]*[\x21-\x7e])?[ \t]*$`;
     - there are at most 32 header fields;
     - `Content-Length` and `Transfer-Encoding` are forbidden;
     - a method other than CONNECT gets `405`; a malformed head gets `400`.
  2. **Authorization:** the host must be canonical and equal to a snapshot host, and the port must be exactly `443`.
     Otherwise `403`.
  3. **Resolve:** `getaddrinfo(host, 443, AF_UNSPEC, SOCK_STREAM)` runs in a worker thread with a 5 s timeout.
     - If **any** answer is forbidden (§4), the reply is `403` with reason `forbidden_address`.
     - No answers gives `502` with reason `resolve_failed`.
  4. Send `200 Connection established`.
  5. **ClientHello:** read it into a buffer, starting from the bytes left over after the head (bound 16 KiB, deadline 10 s).
     - Records must be type 22, with legacy version `0x0301..0x0303` and length 1..16384.
     - The handshake fragments are concatenated until the 4-byte handshake header and the full body are present.
     - The message type must be 1. It is parsed strictly: version, random, session id ≤ 32, cipher suites (even, ≥ 2),
       compression (≥ 1), and extensions that exactly fill the body, each with its length checked.
     - Duplicate extension types are refused, ECH `0xfe0d` is refused, and `server_name` must be present with
       exactly one `host_name` entry.
     - `canonical_host(sni) == host`, or the connection is closed with no response bytes. The 200 has already been sent.
  6. **Connect:** try the vetted addresses in order (10 s each); the first success wins. Write the buffered bytes
     unchanged.
  7. **Splice** in both directions: 64 KiB reads, `select` with a 300 s idle timeout and a 3600 s total. Both sockets
     are closed when either direction ends.
- The log line contains `host` (canonical, or `invalid`), `port`, `decision`
  (`allowed|denied|malformed|failed|overloaded`), `reason`, `up`, `down` and `ms`. Nothing else is logged.

**Forwarder** (`forward` mode). It binds `127.0.0.1:3128` with a backlog of 32 and prints its readiness line. Per
accepted connection (bounded to 32), it connects to `/egress/relay.sock` and splices. It parses nothing. If the relay
socket is missing or refuses, it closes the client.

**Why this stays narrow (D2 stop rule).** There is no HTTP forwarding, no keep-alive reuse, no chunking, no
authentication, no caching, no TLS termination and no DNS server. The only protocol code is the CONNECT head and a
read-only ClientHello walk. If either grows beyond that, we stop and re-evaluate a mature proxy.

## 4. Forbidden addresses (relay, pure, pinned table)

An address is **allowed** only if both of these hold:
- `ipaddress.ip_address(a).is_global` is true;
- the address is in none of the following:
  - v4: `0/8`, `10/8`, `100.64/10`, `127/8`, `169.254/16`, `172.16/12`, `192.0.0/24`, `192.0.2/24`, `192.88.99/24`,
    `192.168/16`, `198.18/15`, `198.51.100/24`, `203.0.113/24`, `224/4`, `240/4`, `255.255.255.255/32`;
  - v6: `::/128`, `::1/128`, `::/96`, `::ffff:0:0/96`, `64:ff9b::/96`, `64:ff9b:1::/48`, `100::/64`, `2001::/32`,
    `2001:db8::/32`, `2002::/16`, `fc00::/7`, `fd7a:115c:a1e0::/48`, `fe80::/10`, `fec0::/10`, `ff00::/8`.

The explicit list makes the rule independent of the Python version's `is_global` table, and gives the mutation tests
something to kill. IPv4-mapped and translated forms are refused outright, never unwrapped and re-judged.

- Added after the design review (finding 9): `3fff::/20` (documentation, RFC 9637), `5f00::/16` (SRv6 SIDs) and
  `::ffff:0:0:0/96` (SIIT translated addresses). The table check is separate from `is_global`
  (`in_forbidden_ranges`), so each entry is tested on every Python version.

## 5. Negotiation, authorization and grants

- **`policy.py`:**
  - `POLICIES += ("controlled-egress",)`.
  - Matrix cells:
    - (`container`, `controlled-egress`), autonomous: `ENFORCED`, needs
      `closure, continuity, selftest, pod_selftest, egress_authorization, egress_selftest`;
    - (`container`, `controlled-egress`), trusted-development: `AVAILABLE`, needs
      `continuity, pod_selftest, egress_authorization, egress_selftest`;
    - (`host`, `controlled-egress`): `U network_policy_unsupported`.
  - Guarantee column: `container:controlled-egress`.
  - `Request` gains `egress_profile` (str or None). A value under any other policy is `network_policy_unsupported`.
  - `negotiate(…, egress_resolve=, egress_selftest=)`:
    1. `egress_resolve()` returns the snapshot.
    2. `authz.check_egress(profile, snapshot, …)` runs.
    3. `egress_selftest(snapshot)` runs.

    A missing hook is `unverifiable`.
  - `Negotiated.egress = snapshot`. The checks include `egress_authorization` and `egress_selftest`.
- **`authz.py`:**
  - `Registry.register_egress(fn)`: once, never replaced.
  - `check_egress`:
    - autonomous: the egress verifier must return exactly `True` for
      `(profile=, policy_digest=, run_id=, attempt_id=)`, else `egress_not_authorized`;
    - trusted-development: a valid authorization record is required, else `egress_not_authorized`.
  - `GRANT_POLICIES = ("none", "run-local", "controlled-egress")`.
  - `check_grants(…, egress_verified=False)`: under `controlled-egress` it additionally requires `egress_verified is True`.
  - `policy.egress_verified(neg)` holds only when both egress checks are in `neg.checks` and `neg.egress` is set.
  - `run.py` passes that to `credentials.prepare` as `egress_verified`.
- **Rollout gate (unchanged):** production code registers no egress verifier, so the autonomous cell is unavailable in
  practice until WF-009/WF-010 registers one. WF-008B's `cloud_connected: unavailable` pin stays as it is.

## 6. Container backend

- `POLICIES += ("controlled-egress",)`. Services are allowed under `run-local` and `controlled-egress`: both use the pod.
- `_egress_stack(res, snapshot)`:
  1. the sandbox (existing `_sandbox`);
  2. the volume;
  3. the network (existing `res.network`);
  4. the relay: create, verify the post-create state (existing `_verify_created`), then `attach_start` and read its
     readiness line. `binding_digest` must match, uid/gid must be 10002, caps zero, `NoNewPrivs` 1, seccomp 2;
  5. the forwarder: the same steps.
- `_egress_verify(res, sid, snapshot)`:
  - a probe container in the pod (worker profile, worker uid) runs `probe_script.py` mode `egress`;
  - `judge` gets `Expect(net="egress")`. That reuses the pod checks, adds the IPv6 and DNS targets to the forbidden list,
    and adds `egress` observations;
  - each of these must be `refused`: `deny_host` (example.org:443), `deny_ip` (1.1.1.1:443), `deny_port` (host:80),
    `deny_method` (a GET), `sni_mismatch` (CONNECT to the allowed host with a ClientHello for `example.org`);
  - `positive` must be `ok`: CONNECT plus `ssl.create_default_context()` handshake with `server_hostname`;
  - after the probe exits, the relay and forwarder must still be running.
- **`egress_selftest(snapshot)`** = `_egress_stack` + `_egress_verify` on a disposable resource set, then discard. The
  return value is True, or `network_policy_unsupported` with reason `egress_unverified` and the problems.
- **`launch(… policy_name="controlled-egress", egress=snapshot)`:** `_egress_stack` + `_egress_verify` on the run's own
  set, then services, then the worker.
  - The worker's `Env` and the bootstrap `--egress-proxy` flag set `HTTPS_PROXY` and `https_proxy` to
    `http://127.0.0.1:3128`, and nothing else (review finding 11: plain HTTP is never proxied, so no client is told to
    send cleartext requests through the relay).
  - `launch` accepts only the negotiated snapshot (`neg.egress`, review finding 4); a snapshot bound to another run or
    attempt is `egress_snapshot_unbound`.
  - The handle records `relay_id` and `forwarder_id`.
- `cancel` kills the worker, services, forwarder, relay and sandbox, and verifies each. `inspect` reports
  `egress_running`.
- `health(handle)` returns the roles of sandbox, forwarder and relay that are not running. `run._wait` calls it each slice:
  if any is missing, or health cannot be observed, `cancels.request("egress-health", "egress_enforcement_lost")`.
- **Bootstrap (image):** a new optional first argument `--egress-proxy` adds exactly those fixed proxy variables. No
  value is accepted, so the flag carries no input.

## 7. Request plumbing

- `RunRequest.egress_profile`: optional str. The controller resolves the snapshot from `req.state_dir`. The request
  digest of WF-009 already covers the envelope (integration: an `egress_profile` envelope field).
- `forge-worker.py run` accepts `--egress-profile` where it accepts `--network-policy`.

## 8. Error codes (WF-008A plan §5.4 amended)

| Code | When |
|---|---|
| `egress_not_authorized` | The verifier or authorization record refused or is missing |
| `egress_enforcement_lost` | The relay, forwarder or sandbox stopped mid-run |

Every other failure reuses an existing code: `network_policy_unsupported` (catalogue, profile, self-test),
`unverifiable` (a missing hook), `ownership_mismatch`, `cleanup_incomplete`, `fs_unsafe_path`.

## 9. Invariant → test map

Notation: "P" is the positive test, "N" the negative test. `relay` is `forgeworker-egress.test.py` (deterministic, no
Docker). `fake` is `forgeworker-backends/policy/run` on the fake daemon. `real` is `forgeworker-egress-docker.test.py`
on Linux CI, rootful and rootless.

| # | Invariant | P | N |
|---|---|---|---|
| E1 | Versioned trusted policy | relay: a valid catalogue gives a snapshot with stable digests | relay: wildcard, IP, trailing dot, port, >16, duplicate, unknown key or profile, unprotected file (group-writable, other owner, symlink), absent → refused |
| E2 | Profile only, no destinations from the request | fake: `egress_profile` resolves from the protected catalogue (`<etc>/egress.json`) | fake: a request with `egress_profile` under `none`, or `allowlist` → refused, nothing created |
| E3 | Trusted authorization | fake: the registered verifier approves | fake: no verifier, verifier False/raises/truthy-not-True, TD without record → `egress_not_authorized`; register twice refused |
| E4 | No direct path | real: lo only | real: 1.1.1.1:443, [2606:4700:4700::1111]:443, 8.8.8.8:53, gateway, `host.docker.internal`, `host.lima.internal`, 192.168.5.2, 169.254.169.254 unreachable from worker-uid probe, with proxy env unset and set |
| E5 | Exact host and port | relay + real: allowed host 200 | relay + real: other host, case/punycode tricks, trailing dot, `host:0443`, `:80`, IP literal, `[::1]`, userinfo → 403/400 |
| E6 | Strict parser | relay: fragmented head (1 byte at a time) accepted | relay: corpus (oversize, NUL, bare LF, obs-fold, double SP, lowercase method, HTTP/1.0, body headers, 33 headers, slowloris timeout) → 400/408-close |
| E7 | SNI = host, no ECH | relay: ClientHello split over records and reads | relay + real: mismatch, missing, two names, ECH, dup ext, bad lengths, SSLv3, non-handshake → closed, no upstream connect |
| E8 | Resolve once, global only | relay: public answer → connect to that exact IP | relay: any private/v6-embedded/metadata/CGNAT/Tailscale answer → 403; mixed answer → 403; resolver called once (counter); rebinding fixture changes the answer after the first call → not used |
| E9 | Bounds | relay: 32 concurrent ok | relay: 33rd → 503; idle and total timeouts close; head/CH size caps; memory constant under a flood (buffer sizes asserted) |
| E10 | Logs without secrets | relay: log fields exactly the schema | relay: a `Proxy-Authorization`/body/ClientHello bytes never appear in the log |
| E11 | Isolation of the enforcement plane | real: relay and forwarder readiness obs (uid 10002, caps 0, nnp, seccomp) | real: worker-uid probe sees no `/egress`, no docker socket, cannot connect to the relay socket path, cannot kill the forwarder (no pid visibility) |
| E12 | Fail closed on loss | real: kill relay → probe positive fails; kill forwarder → same; no new interface | fake: `_wait` turns a lost relay into `egress_enforcement_lost` cancellation; no code path creates a bridge for the worker |
| E13 | Lifecycle | fake + real: every egress resource tracked intend→created→removed; discard leaves nothing | fake: create fails mid-stack → discard of the partial set; foreign labels on the volume → `ownership_mismatch`; controller crash point → reconcile removes the relay |
| E14 | Cross-run | real: each pod reaches its own service; a container on run A's bridge reaches A's relay address; run B's own relay completes TLS (X10, F2) | real: run B's pod cannot reach run A's service, relay address, bridge gateway or socket, and no container of B is attached to A's bridge or mounts A's socket volume (X10, under controlled-egress; F2 under run-local) |
| E17 | Egress guard (§14, AC-5.4) | real nft (CI) and installed node (G1): the guard's counters count the probes it refuses; the stub resolver answers | the relay's address cannot reach loopback, host, gateway or metadata targets; a tampered rule set fails closed; a node without a proven guard neither reports ready nor dispatches |
| E15 | Grants gate | fake: grants under controlled-egress with egress checks | fake: `egress_verified` False/missing → refused before any credential read |
| E16 | Policy separation | fake: none/run-local/unrestricted cells and judge unchanged (existing suites green) | relay: `allowlist` still `network_policy_unsupported` |

**Targeted mutation** (no full campaign): `forgeworker-egress.test.py --mutants` applies about 12 single-line mutants
to the decision functions and requires every one to be killed:
- forbidden-net list entries;
- the any-vs-all rule;
- host equality;
- port check;
- SNI equality;
- the ECH check;
- duplicate extensions;
- the size bounds;
- the connection cap.

## 10. CI

- A new section X of `forgeworker-docker.test.py`, which both existing real-daemon jobs already run with
  `WF_REQUIRE_DOCKER=1` (implementation decision: no second suite, no new CI step; it reuses the suite's node, runtime,
  rigs, sweep and teardown).
  - It builds the enforcement image the same way as the worker image (the docker CLI with BuildKit) and removes it.
  - It writes a test catalogue that allows `api.anthropic.com` only. The positive control is an unauthenticated TLS
    handshake, which is free and sends no credential.
  - It records the IPv6 availability of the runner as provenance. A missing IPv6 route is recorded, never treated as a
    pass for the relay's IPv6 handling; that handling is covered deterministically.
- The deterministic suites join the `forgeworker` job and `scripts/check-all.sh`.
- Readiness before CI: the image build and the closure step are dry-run locally against the fake daemon, and the
  workflow is linted. No CI run is spent discovering a missing prerequisite.

## 11. Lima (later, separate window)

`WF_DOCKER_PROFILE=lima-rootless` against a disposable instance built from the WF-008B template. Record:
- the rootlesskit network driver (`docker info` plus `/proc/<rootlesskit>/cmdline`);
- `--disable-host-loopback`;
- reachability of `10.0.2.2` and `192.168.5.2` from the relay;
- IPv6.

WF-008A's `gvisor-tap-vsock` evidence is not reused.

## 12. Real harness (US-6, later window)

- `adapters/worker-image-claude/`: base `node:<pinned>@sha256`, `python3` from apt, a pinned
  `@anthropic-ai/claude-code` with a lockfile integrity hash, the same `bootstrap.py`, user 10001, no ENTRYPOINT.
- Harness environment from the run spec: `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`, `DISABLE_AUTOUPDATER=1`.
- Profile `claude-code-anthropic`, which allows `api.anthropic.com`, class `model_provider`.
- Prepared, not built.

## 13. Risks and residuals

- **Domain fronting through the HTTP `Host` header** on shared front ends is not prevented. Only SNI is bound.
  Profiles that need an application-level destination guarantee are refused (D6).
- **The resolver** is the relay container's: on its run bridge that is the daemon's embedded DNS, which forwards to the
  host's resolver. The relay asks for the absolute name (`host.`), so no `search` or `ndots` expansion can substitute
  another name; the nameservers it saw are in its readiness line. A compromised host resolver is outside the threat
  model, and any non-global answer is refused anyway.
- **TLS 1.3 HelloRetryRequest:** only the first ClientHello is inspected. A second ClientHello after an HRR is part of
  the spliced stream and is not re-checked; its SNI cannot differ without the server aborting the handshake, so this is
  recorded as a residual, not a bypass.
- **Same-SNI exfiltration:** any data can still go to an allowed host.
- **The relay and forwarder run on the enforcement image**, a separate image whose provenance is verified like the
  worker image's. A hostile enforcement image is an image-provisioning failure (WF-008A §6.1), as for the worker.
- **Services in the pod can use the proxy too.** They are inside the run's policy, so this is by design.

## 14. Linux egress guard (spec amendment A1; D1 as amended on 2026-12-22)

Why: on the rootless runtime, every container's outbound connection leaves through slirp4netns, a process of the service
identity. A compromised relay is not bound by its own address policy, so the same policy is also enforced in the kernel,
outside every container. The full design is the module docstring of `forgenode/egressguard.py`; `integration.md` §7.56,
§7.60 and §7.64 record the rounds.

- **Rules:** nftables table `inet wellforge_egress_guard`, output hook. Sockets of the service uid or its subordinate
  uids are filtered as follows:
  - one exception is accepted first: the stub resolver `127.0.0.53:53`, UDP only;
  - every local address of the node is dropped;
  - every destination in the relay's forbidden sets is dropped.

  A drop makes `connect()` fail; no packet leaves.
- **Verification:** at apply, then every 5 s from a root timer. Each check covers:
  - the table read back exactly;
  - refusals proven by the rules' own counters, through a marked canary chain;
  - the resolver's configuration, with LLMNR and mDNS off;
  - the default gateways inside the forbidden sets;
  - the guard's own boot wiring: enabled, and required by the service user's manager and by the node.

  At apply only, with the node stopped, unmarked probes are sent as the service uid and as both ends of its subordinate
  range.
- **Fail closed:** a failed check writes a root-owned marker before anything is stopped, then reloads the rules and stops
  the node, the user manager and the guard. While the marker exists nothing re-arms the guard; only an explicit
  `recover` that re-verifies clears it (§7.60).
- **Service gate:** the node requires a fresh, root-owned guard status carrying this policy's digest. It checks this
  before `ready` and before every dispatch, on every installed Linux node, whatever the profile. Without it, the refusal
  is `egress_guard_unverified`.
- **Scope:** installed Linux nodes only (the `forge-node` service). The container backend used elsewhere, such as the
  real-daemon test suites, runs without a guard, under the relay-only Guarantee.
- **Residuals:**
  - AF_VSOCK is outside IP. Containers are kept from it by Docker's default seccomp profile, which G1 probes. The node
    service is address-family restricted. dockerd and slirp4netns, which run outside a container, are an accepted
    residual.
  - DNS through the stub resolver is the guard's one exception (security S1).
  - The Mac host's firewall is never modified.
  - Lima's `hostLoopback: false` is defense in depth only.

