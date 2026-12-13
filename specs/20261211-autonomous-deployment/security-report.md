# Security review (OWASP): WF-008B autonomous deployment (final pre-eval revision)

**Verdict: PASS WITH NOTES** (low-severity only). Run-trace mapping: `verdicts.security: "PASS"`, with the two open
low findings below (S-2, S-3) copied verbatim into `security.notes[]`.

- Reviewed revision: `c5b90fb83e56aadb87ade1ae2478221667c94eb9`
- Base: `b322e9d648f6c680dbb790b796f15af890164fe3` (main)
- Scope: `full` (`git diff origin/main HEAD`: 84 files, about 19.2k lines added; three feature commits `5807d7d`, `8f7c683`, `c5b90fb`)
- Definition: repo wellforge-plugin/agents/owasp-reviewer.md @ c5b90fb, plugin 2.80.0, run via general-purpose agent
- Rigor / risk: production / critical
- Date: 2026-12-13

## History

| round | revision | verdict | outcome |
|-------|----------|---------|---------|
| 1 | `64f0cbd` (base `161a856`) | PASS WITH NOTES | 4 lows: S-1 (service uid accepted as operator), S-2 (operators read once, revocation needs a restart), S-3 (node unit sandboxing), S-4 (`credential status`/`remove` without root) |
| 2 | `8f7c683` (base `b322e9d`) | PASS WITH NOTES | S-1 and S-4 fixed and verified (tests plus mutants); S-2 documented, accepted by design; S-3 recorded debt (owner WF-008C); operator-named base fetch judged acceptable on the node; no new findings |
| 3 (this) | `c5b90fb` (base `b322e9d`) | PASS WITH NOTES | records-only delta; no new findings |

## Delta since round 2 (`git diff 8f7c683 HEAD`)

- Only two files change, both under `specs/20261211-autonomous-deployment/`, with 4 lines added and 4 removed:
  - `tasks.md`: T11 (descoped, A19) and T12 ticked; T13's line gains the closing phrase "all gates green, spec status → done".
  - `evidence.md`: one row's suite counts updated to the remediation-round numbers (57 / 169 / 190).
- **The code is byte-identical.** The blob of every file in the feature diff outside `specs/` is the same at `8f7c683` and `HEAD` (checked per file with `git rev-parse <rev>:<path>`), and `git diff 8f7c683 HEAD -- . ':!specs'` is empty.
- The delta adds no input, file, socket, subprocess, environment read, CI step or permission.

## Re-confirmation of the full-diff review

The code is identical, so I rely on round 2's executed evidence (mutants for S-1 and S-4, the line-level review of every focus area) and say so here. I re-read these points at `HEAD` and re-ran the key suites (below).

- **Privilege boundaries / A19 / A20.** `check_invocation` refuses euid 0 first. A19 keeps macOS autonomous mode refused at the CLI, the root entry points and the service, before any service-uid check. A20 (`serve.guarded` → `verify_identity` before each dispatch) fails closed into a permanent `phase: refused`. Recovery precedes the gateway.
- **Gateway socket place and peer-uid authorization** (`forgesched/gateway.py`):
  - The IPC directory must be owned by the euid, belong to the ops group, have mode 0750 or 2750 and sit on a trusted chain.
  - The socket must be `S_ISSOCK`, owned by the euid, belong to the ops gid, have mode exactly 0660 (`SHARED_SOCKET_MODE`, :195), nlink 1, and the same (dev, ino) as at bind (:232-236).
  - This is checked at bind, which fails closed with unlink, and before each accepted connection.
  - An unlisted peer uid is refused `caller_unknown` before its frame is read (:413, :432).
- **Operators file.**
  - `read_protected` checks the root chain, opens the file with `O_NOFOLLOW`, checks it with fstat and reads it bounded. Parsing is strict.
  - `autonomous()` (`forgesched/config.py:239-268`) validates `service_uid` and refuses it as an operator (`service_uid_is_operator`), which keeps S-1 fixed.
- **Credentials.**
  - Values travel on stdin only, never in argv, the environment, logs or errors.
  - `CREDENTIALS_DIRECTORY` is the only environment variable read.
  - `secrets.py:588, 616` map `PermissionError` to `credential_unavailable/permission_denied` (S-4 stays fixed).
- **Installer and units.**
  - `manifest.extract` path guards, `O_EXCL|O_NOFOLLOW` writes, setuid/setgid stripping and `bundle._git` env scrubbing are unchanged.
  - The node unit (`forgenode/services.py:151-158`) is unchanged, so S-3 is still open.
- **Shell and CI.**
  - Product code has no shell: no added line in the diff contains `shell=True`, `os.system` or `eval(`. The only `pickle` lines are tests that assert pickling is refused.
  - `ci.yml` has no `pull_request_target` and no `github.event` interpolation, and keeps `permissions: contents: read`.
  - The e2e script refuses to run outside a GitHub-hosted runner.
- **Operator-named base fetch** (`forgesched/request.py`): the round-2 judgment stands unchanged, since the code is identical. The source must be owned by the service uid on a safe chain; the fetch is hardened (file protocol only, empty config, fsck); nothing executes on the node. Any widening of `resolve_common_dir`'s owner rule in WF-008C is the point to re-review.

## Findings

| id | severity | OWASP | file:line | description | recommendation | status |
|----|----------|-------|-----------|-------------|----------------|--------|
| S-1 | Low | A01 Broken Access Control | `wellforge-plugin/scripts/forgesched/config.py:239-268`; `forgesched/autonomous.py:37-48`; `forgenode/service.py:257-258` | The service uid was accepted as an operator. | Refuse it (`config_invalid`), with a regression test. | **Fixed** in 8f7c683, verified in round 2 (tests plus mutant); code unchanged since then. Residual: subuid ranges are not refused; accepted, informational, owned by WF-008C. |
| S-2 | Low | A01 / A09 | `wellforge-plugin/scripts/forgesched/autonomous.py:37-48`; `docs/NODE-DEPLOYMENT.md:123-125` | `operators.json` is read once at scheduler start, so a revocation takes effect only on `systemctl restart wellforge-node.service`. | Keep the documented restart procedure. Optionally re-read the file through `read_protected` when its (dev, ino, mtime, size) changes, failing closed. | **Open (documented, accepted by design)** |
| S-3 | Low | A05 Security Misconfiguration | `wellforge-plugin/scripts/forgenode/services.py:151-158` | The node unit lacks `ProtectHome`, `PrivateDevices`, `CapabilityBoundingSet=`, `RestrictNamespaces`, `RestrictAddressFamilies`, `SystemCallFilter`, `ProtectKernelModules` and `ProtectKernelLogs`. This is defense in depth only, because A20 refuses capabilities and foreign groups at runtime. | Add the directives the service tolerates, byte-pin them in `verify` and prove them on the Linux CI e2e job. | **Open (recorded debt, owner: next node change / WF-008C)** |
| S-4 | Low | A04 Insecure Design | `wellforge-plugin/scripts/forgenode/secrets.py:585-597, 600-617` | Without root, `credential status` reported an existing slot `absent`, and `remove` raised a traceback. | Classify EACCES as `credential_unavailable/permission_denied`. | **Fixed** in 8f7c683, verified in round 2 (tests plus mutant); code unchanged since then. |

No new findings in round 3.

Not a security item, and outside the security scope: `tasks.md` now ticks T11 `[x]` while its text says it was descoped
with a FAIL recorded. Whether a descoped task counts as complete is for QE and the eval, not this review.

## Evidence (re-run locally at c5b90fb, all green)

| suite | passed | failed | round 2 |
|-------|-------:|-------:|--------:|
| forgesched-autonomous | 57 | 0 | 57 |
| forgenode-secrets | 190 | 0 | 190 |
| forgenode-service | 169 | 0 | 169 |
| forgenode-runtimeid | 65 | 0 | 65 |
| forgeworker-node | 168 | 0 | 168 |
| forgenode-services | 124 | 0 | 124 |

Notes on the evidence:
- On macOS, `forgenode-runtimeid` skips its real `/proc` reads and `forgenode-services` skips `systemd-analyze`. Those run on the Linux CI job.
- No mutants were re-run, because the code is byte-identical to round 2, where both the S-1 and S-4 mutants were killed.
- No file other than this report was written.

Summary: 0 critical · 0 high · 0 medium · 2 low open (S-2, S-3) · 2 low fixed (S-1, S-4)
