# Security review (OWASP): WF-008B autonomous deployment (ADR annotated with the D3 amendment)

**Verdict: PASS WITH NOTES** (low-severity only). Run-trace mapping: `verdicts.security: "PASS"`, with the two open
low findings below (S-2, S-3) copied verbatim into `security.notes[]`.

- Reviewed revision: `8fda6498cab8c937892e78abe93fd46b6666f9fc`
- Base: `b322e9d648f6c680dbb790b796f15af890164fe3` (main)
- Scope: `full` (`git diff origin/main HEAD`: 87 files, 19,627 lines added, 126 removed; feature commits `5807d7d`,
  `8f7c683`, `c5b90fb`, `c5ad997`, `2615798`, `8fda649`)
- Definition: repo wellforge-plugin/agents/owasp-reviewer.md @ 8fda649, plugin 2.80.0, run via general-purpose agent
- Rigor / risk: production / critical
- Date: 2026-12-13

## History

| round | revision | verdict | outcome |
|-------|----------|---------|---------|
| 1 | `64f0cbd` (base `161a856`) | PASS WITH NOTES | 4 lows: S-1 (service uid accepted as operator), S-2 (operators read once, revocation needs a restart), S-3 (node unit sandboxing), S-4 (`credential status`/`remove` without root) |
| 2 | `8f7c683` (base `b322e9d`) | PASS WITH NOTES | S-1 and S-4 fixed and verified (tests plus mutants); S-2 documented, accepted by design; S-3 recorded debt (owner WF-008C); operator-named base fetch judged acceptable on the node; no new findings |
| 3 | `c5b90fb` (base `b322e9d`) | PASS WITH NOTES | records-only delta; no new findings |
| 4 | `2615798` (base `b322e9d`) | PASS WITH NOTES | D3 amendment (AC-7.2 worker delivery to WF-008C AC-6.2 / I15), docs wording, one test-only change; no unowned credential obligation; no new findings |
| 5 (this) | `8fda649` (base `b322e9d`) | PASS WITH NOTES | ADR-only delta (D3 annotated with the amendment, one history entry); text matches code, no overclaim; no new findings |

## Delta since round 4 (`git diff 2615798 8fda649`)

- One file: `docs/adr/20261211-node-deployment-and-credential-bootstrap.md`, 2 lines added, 0 removed.
  `git diff --stat 2615798 8fda649 -- . ':!docs/adr'` is empty.
- **All code is byte-identical to round 4** (and product code to round 2). I carry forward round 4's full-diff review
  and its executed evidence (and round 2's line-level review and S-1/S-4 mutants) for that code.
- The delta adds no input, file, socket, subprocess, environment read, CI step or permission.
- Privacy: the diff contains no local paths, usernames, emails, infrastructure ids or personal data.

## Assessment of the ADR text

The amendment annotates D3 (the original text stays, marked "The text above is the original decision") and adds a
history entry. It matches `decisions.md` ("D3 amendment: AC-7.2 worker delivery transferred to WF-008C").

**Claims checked against the code:**

- "worker-delivery and in-worker verification part of 7.2 ... moved to WF-008C AC-6.2 / I15": consistent with the code.
  The only modules that reference the vault are `forgenode/secrets.py` and `forgenode/service.py`. `forgesched/config.py:246`
  mentions it only in the comment explaining why an execution adapter is refused on an autonomous node
  (`harness_unavailable`). Nothing in WF-008B delivers a value into a worker, and the ADR no longer implies it does.
- "WF-008B keeps the protected provisioning, storage, access and integrity of a slot": these match round 4's verified
  mapping: `systemd-creds encrypt` from stdin, never argv; `LoadCredentialEncrypted=` with a `root:root 0700` credentials
  directory; `$CREDENTIALS_DIRECTORY` as the only environment read; S-4 `permission_denied`; the `Vault` refusing repr,
  str, pickling, iteration and `keys`.
- "including the vault keeping the value for later attempts without re-reading the source": `Vault` is documented as
  "read once at service start and never consumed". `forgenode-secrets.test.py` (section "Vault: N attempts, both grant
  kinds, never consumed") asserts that `from_fd` closes the source descriptor, and that four `open_fd`/`environ`
  attempts plus three WF-008A resolver attempts over both grant kinds keep serving the value.
- **No overclaim about delivery or protection.** The amendment claims no worker isolation, in-worker digest check or
  cross-attempt protection for WF-008B. Those are explicitly assigned to WF-008C.
- The original D3 sentence about the value never reaching "argv, environment, logs, errors, the status file or the
  store" is unchanged and still describes the service process. `VaultEnviron` is a mapping object, not `os.environ`.
  Only the delivery to a worker, which WF-008B does not perform, would change that surface.

Informational, carried from round 4: WF-008C's acceptance of AC-6.2 / I15 lives on an unmerged branch, so the transfer
is complete on both sides only once WF-008C merges. Its grant wiring and in-worker probe are the first path by which a
vault value leaves the service process, and they need their own review.

## Findings

| id | severity | OWASP | file:line | description | recommendation | status |
|----|----------|-------|-----------|-------------|----------------|--------|
| S-1 | Low | A01 Broken Access Control | `wellforge-plugin/scripts/forgesched/config.py:239-268`; `forgesched/autonomous.py:37-48`; `forgenode/service.py:257-258` | The service uid was accepted as an operator. | Refuse it (`config_invalid`), with a regression test. | **Fixed** in 8f7c683, verified in round 2 (tests plus mutant); code unchanged since then. Residual: subuid ranges are not refused; accepted, informational, owned by WF-008C. |
| S-2 | Low | A01 / A09 | `wellforge-plugin/scripts/forgesched/autonomous.py:37-48`; `docs/NODE-DEPLOYMENT.md` (operators section) | `operators.json` is read once at scheduler start, so a revocation takes effect only on `systemctl restart wellforge-node.service`. | Keep the documented restart procedure. Optionally re-read the file through `read_protected` when its (dev, ino, mtime, size) changes, failing closed. | **Open (documented, accepted by design)** |
| S-3 | Low | A05 Security Misconfiguration | `wellforge-plugin/scripts/forgenode/services.py:151-158` | The node unit lacks `ProtectHome`, `PrivateDevices`, `CapabilityBoundingSet=`, `RestrictNamespaces`, `RestrictAddressFamilies`, `SystemCallFilter`, `ProtectKernelModules` and `ProtectKernelLogs`. This is defense in depth only, because A20 refuses capabilities and foreign groups at runtime. | Add the directives the service tolerates, byte-pin them in `verify` and prove them on the Linux CI e2e job. | **Open (recorded debt, owner: next node change / WF-008C)** |
| S-4 | Low | A04 Insecure Design | `wellforge-plugin/scripts/forgenode/secrets.py:585-597, 600-617` | Without root, `credential status` reported an existing slot `absent`, and `remove` raised a traceback. | Classify EACCES as `credential_unavailable/permission_denied`. | **Fixed** in 8f7c683; code unchanged. Mutant killed in rounds 2 and 4 (2 named failures); not re-run, because the code is byte-identical. |

No new findings in round 5.

## Evidence

Re-run at `8fda649` as a sanity check, both green:

| suite | passed | failed | round 4 |
|-------|-------:|-------:|--------:|
| forgenode-secrets | 190 | 0 | 190 |
| forgesched-autonomous | 57 | 0 | 57 |

Carried forward from round 4 (`2615798`, byte-identical code), not re-run:

| suite | passed | failed |
|-------|-------:|-------:|
| forgenode-service | 169 | 0 |
| forgeworker-node | 168 | 0 |
| forgenode-runtimeid | 65 | 0 |
| forgenode-services | 124 | 0 |

- On macOS, `forgenode-runtimeid` skips its real `/proc` reads and `forgenode-services` skips `systemd-analyze`. Those
  run on the Linux CI job.
- No mutants were run this round. No code changed, and the S-1 and S-4 mutants are recorded in rounds 2 and 4.
- No file other than this report was written.

Summary: 0 critical · 0 high · 0 medium · 2 low open (S-2, S-3) · 2 low fixed (S-1, S-4)
