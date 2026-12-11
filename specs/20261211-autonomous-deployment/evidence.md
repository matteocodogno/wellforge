# Evidence: autonomous deployment (WF-008B)

Real-environment evidence only. Staging and fake-seam suites are listed in plan §9; none of them stands in for a
"real" cell (the maintainer's rule: no AC is claimed from an environment it was not exercised in).

## Linux real install (GitHub-hosted ubuntu-24.04, real sudo, systemd, rootless dockerd)

CI run 48874627793 at commit bfc2e68, job `forge-node real Linux install`: success (`E2E RESULT: all checks passed`).
The whole run finished `success` (60 jobs succeeded, 3 skipped). The job is driven by
`scripts/tests/forgenode-linux-e2e.sh`, which refuses to run outside a GitHub-hosted runner.

| AC | What the job showed |
|---|---|
| 1 | The B1 inventory and hash checks passed on the root-owned copy. `install` stops at the runtime (A13): the node unit is not loaded. `doctor` as root exits 0; `verify` reports 0 findings. `uninstall --purge-state` leaves no user, group, path, unit, user manager or process. `doctor` afterwards: "not installed" with named actions. |
| 2 | `wellforge`: uid 300, `nologin`, subordinate ids `1000000000:65536`. `wellforge-ops` holds the operator only. The service reached `ready` as `wellforge`, so `check_invocation` passed on the real identity. `image pull` as root is refused (`identity_conflict`). An ops-group probe user is refused state, `node.json`, home and credentials, and sees 0 journal lines; `status.json` is readable (the positive control). |
| 3 | A tampered bundle is caught (symlink, extra file). On the installed tree, `verify` refuses an extra `.pth` and an extra `.so` (`extra_file`), a symlink and a modified file (`hash_mismatch`). A group-writable release directory is refused by the first stage (exit 3, `group_other_writable`). |
| 4 | dockerd runs rootless as `wellforge`, socket mode 0600. Exit 75: `auto-restart`, `NRestarts=1`, then active. A refusal (exit 0): inactive, `NRestarts=0` after 40 s. Exit 243: failed, `NRestarts=0` after 40 s. |
| 5 | After the provisioning scopes ended: `wellforge-node.service`, `user@300.service` and the user unit `wellforge-docker.service` are active, and linger is on. Stated limit: a runner cannot end a real SSH login, so the macOS SSH disconnect remains the real proof. |
| 6 | `doctor` maps the unit's exit 243 to `credential_unavailable` with its action. |
| 7.1 | `systemd-creds` round trip of a synthetic value: the sha256 matches and the `.cred` file contains no value bytes. The service's status `proof.sha256` equals the value's sha256 (delivery into the service). |
| 7.1 leak | 0 matches (raw/base64/hex) across the journal, `ps`, `/proc/*/environ` and `cmdline`, state, IPC, `/etc/wellforge`, `/opt/wellforge`, `/tmp`, the units and the work dir. A planted positive control was found. |
| 7.2 | Partial. The canary is a CI-only fixture: the pinned `python@sha256:5b5f…`, pulled with the docker CLI as the service user, Id `sha256:5b5fe805…5016`. `forge-node image pull` of that image is refused (`artifact_unverified`, `label_mismatch`), which is real negative evidence. Delivery into a running worker container: `not_exercised` (no published worker image). |
| 7.3 | `not_exercised`: the verified image has no harness. |

Product bugs this job found, each fixed with a regression test:
- the copy mode;
- bytecode in the root-owned trees (A14);
- the dockerd socket mode;
- the leaked runner environment in the docker unit;
- the sysfs `product_uuid` size;
- runtime registration not recorded in `node.json`;
- the `image pull` peer policy;
- uninstall ordering (account database preload, the user manager, the IPC directory);
- the install/activation split (A13).

## Bundle determinism (B2)

Job `forge-node bundle digest`: each cell staged twice with separate caches and got equal digests. The digests change
with every commit. The window uses the digest CI publishes for the approved commit.

| Cell | Digest at bfc2e68 |
|---|---|
| macOS arm64 | `b96c6b422dd2a794d047627b667f0fffdba861645112670e346278f6db88f9df` |
| Linux x86_64 | `49a4b7c2d19e1709492b6da8c109b0a27feda74ab2a5dea191da4bca66723fff` |

## Pending

- **macOS real host (T11):** every row of `docs/NODE-PROVISIONING.md` §4.4: the D2 proof, `vz` under a LaunchDaemon,
  the Lima socket, the entitlement, `getgroups()`, the Lima UNVERIFIED items, launchd restart behaviour, survival after
  the SSH session ends. Waits for the window's approval.
- **Cold boot and logout (plan §11 outcome 6):** a separate authorization, after WF-009 has finished.
- **AC-8, AC-11 (T12):** after WF-009 merges.
- **AC-7.2 delivery and 7.3 readiness:** need a published worker image.
- **AC-7.4:** WF-008C.
