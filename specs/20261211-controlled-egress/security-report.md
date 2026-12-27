## Security verdict: PASS (with notes)    (independent owasp-reviewer, measured at 98a3075; base main 93e4945)

0 critical · 0 high · 0 medium · 5 low · 1 info. Read-only review; no guests or network calls.

### Scope
Read in full: `.github/workflows/test-image.yml`; `node-diagnostic.yml` (header, triggers, permissions, token handling,
uploads); the `ci.yml` delta since 4da6046; `forgenode/egressguard.py` (constants, ruleset generation, expected rules,
`fail_closed`, `apply`, `check`, `recover`, marker and status paths, host file-write helpers); the `forgeworker/runtime.py`
delta (canary rotation, `canary_seq`, pending-canary recovery, record validation). Skimmed or relied on evidence:
`egressguard.py` judges and `RealHost` internals (signature level); the install, service, services, identity, layout,
doctor and cli deltas (diffstat only); the units and drop-ins (integration.md §7.56–7.64 and the tests' stated
coverage); the new tests and the G1 driver (not reviewed); the real-nft CI results (recorded evidence). The product delta
since 4da6046 is confined to `forgenode`, `forgeworker/runtime.py`, `config/node/lima/wellforge-node.yaml` and tests;
`forgesched` and the native packages are unchanged.

### Findings
- **S1 low, new, accepted: DNS through the resolver stub is the one residual egress path.** `egressguard.py:116`
  (`_policy_rules`) accepts UDP to 127.0.0.53:53 for the service uid and subuids, then drops fib
  local/broadcast/anycast/multicast and the forbidden v4/v6 sets; TCP to the resolver is deliberately not accepted.
  Names the stub resolves upstream can carry a low-bandwidth covert channel the relay cannot see. Mitigations: the stub
  is the only resolver (`resolv.conf` check), LLMNR/mDNS disabled by drop-in, gateway judge, all enforced by the 5 s
  check. Consistent with D1 (amended); a documented residual, not a closed channel.
- **S2 low, new, positive: fail-closed design is sound.** Marker written and fsynced before any stop
  (`egressguard.py:1091-1131`); one irreversible-job stop transaction; ruleset re-loaded on failure; `marker_present`
  treats any error as present; boot and check never re-arm; `recover` needs root, a quiet node and no identity
  processes, then re-verifies before clearing. O_EXCL/O_NOFOLLOW/fchmod/fsync writes; marker and status 0644 under
  root-owned directories, read by the node with a root-owner check. Residual: the guard trusts root and the kernel and
  covers only the service uid and its subuid range (`meta skuid`), by design.
- **S3 low, new: canary rotation and monotonic `canary_seq`.** Persisted counter written with the pending allocation
  before any create; counter bounded to 10^9, a sequence above it rejected; a name collision with a recorded canary
  discards the pending allocation, never adopts, stops or removes it, re-allocates once, then `ownership_mismatch`;
  the re-check under the hold prevents a double canary. No integrity issue; the earlier L1/L3 items are addressed.
- **S4 low, new: CI workflows.** `test-image.yml` and `node-diagnostic.yml` trigger only on pushes to `diagnostic/*`
  (write access needed; fork PRs do not trigger them); `contents: read`, plus `packages: read` for the acceptance job;
  checkout with `persist-credentials: false`; test-image pushes nothing to a registry, 1-day artifact, built-in
  negative checks; node-diagnostic uploads secret-searched evidence for 30 days; `GITHUB_TOKEN` handoff via `env -u`
  plus stdin; `${{ }}` in `run:` limited to `secrets`, `github.actor` (via `env`) and `runner.temp`; no injection
  found. Note: consider the shorter retention for the diagnostic artifact too.
- **S5 low, pre-existing, unchanged: tag-pinned actions** (`actions/checkout@v7`, `actions/upload-artifact@v4`) in
  `images-publish.yml:44,93` and the two new workflows. Pin by SHA, first in `images-publish.yml` (package publishing).
- **S6 low, pre-existing, accepted (D6): `native-execute` has unrestricted Bash while the CLI holds
  `ANTHROPIC_API_KEY`.** Unchanged. D7 showed the relay allowed only `api.anthropic.com:443` and N5 found 0 key hits;
  compensating controls: relay allowlist, spend stop, dedicated key.
- **S7 info, pre-existing: pathspec magic** on the feature path; unchanged, harmless.

### Mandatory items
1. **Acceptance-criterion integrity gap (integration.md §7.39): pre-existing, unchanged** (`forgesched` has no diff
   since 4da6046). The `spec.md` diff versus base adds 218 lines; since 4da6046 it changes only the D1 scope amendment
   ("a guest-local egress guard managed by the installer is in scope; the host's own firewall stays out of scope"),
   which relaxes a scope exclusion and should be read closely. Acceptable only as numbered debt for WF-016/WF-017, with
   the PR's human reviewer reading the `spec.md` diff. Severity: medium in the abstract, low for this merge.
2. **5.2c dispositions and the guard's threat model: consistent with D1 (amended) and D6.** The two host-directed
   probes were withheld (NOT-RUN), with a judge that FAILs if the worker or relay touched a withheld name; relied on the
   recorded evidence that they were never contacted. The guard drops every non-global destination for the service
   identity except the UDP resolver stub; the relay's refusals are the first layer, the guard defense in depth. The
   `2001::/23` carve-out is a literal list, independent of the interpreter's tables. Residuals: S1 and the root/other-uid
   scope.
3. **D7 key handling (§7.64.9): low, acceptable, with a caveat.** The watchdog destroyed the guest (170 min), with the
   node's encrypted key copy on its disk, before `d7revoke`, so no guest-side 401 check ran; revocation rests on the
   operator's console action. Compensating: dedicated, spend-limited (USD 5) key; about USD 0.036 total spend; vault copy
   destroyed with the disk; N5 found no key in logs or processes. Recommendation: one unbilled models-list call with the
   revoked key from the operator host (expect 401), recorded separately; otherwise the PR states the revocation proof is
   operator-console-only.

### History
- 4da6046 (2026-12-19): PASS (with notes): 0 critical/high/medium; §7.39 gap accepted as WF-016/WF-017 debt;
  unrestricted Bash (D6) and tag-pinned actions low; pathspec and mode-only notes info.
