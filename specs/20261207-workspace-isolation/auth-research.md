# Harness authentication for unattended workers — research notes (2026-12-07)

Official documentation only; anything not confirmed verbatim is marked UNVERIFIED. Sources were
read by a research agent; quotes are short. No credential was used.

## Claude Code (https://code.claude.com/docs/en/authentication, /headless, /env-vars, /settings-reference)

| Method | Delivery | Interactive step | Renewal | Notes |
|---|---|---|---|---|
| `ANTHROPIC_API_KEY` | env | none at run time | static (rotate by hand) | "In non-interactive mode (`-p`), the key is always used when present." |
| `ANTHROPIC_AUTH_TOKEN` | env | provisioning | gateway-dependent | bearer token for gateways |
| `apiKeyHelper` | settings script | provisioning | refresh interval `CLAUDE_CODE_API_KEY_HELPER_TTL_MS` | for vault-fetched/rotating keys |
| `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`) | env | once, on a machine with a browser | **no refresh**: "generate a one-year OAuth token" | subscription plans; not read in `--bare` mode |
| stored `/login` credentials | macOS Keychain; Linux `~/.claude/.credentials.json` (0600) | `/login` once | "Using Claude Code doesn't extend the login"; refresh UNVERIFIED | relocated by `CLAUDE_CONFIG_DIR` |
| Bedrock / Vertex / Foundry, profiles / WIF | provider chain | provider setup | provider-dependent; profiles refresh automatically | highest precedence |

`--bare`: "never reads OAuth credentials or the system keychain". Writable HOME for `-p`: UNVERIFIED — a run-owned `HOME`/`CLAUDE_CONFIG_DIR` is provided anyway.

## Codex CLI (https://learn.chatgpt.com/docs/auth, /non-interactive-mode, /config-file/environment-variables — redirected from developers.openai.com/codex)

| Method | Delivery | Interactive step | Renewal | Notes |
|---|---|---|---|---|
| `CODEX_API_KEY` | env | none | static | "Provides an API key to a non-interactive Codex process. Set it inline rather than job-wide when running repository-controlled code." |
| `codex login --with-api-key` | writes `$CODEX_HOME/auth.json` | once | static | `codex exec` reuses saved auth |
| ChatGPT-plan login (`--device-auth` beta, or seeded `auth.json`) | `$CODEX_HOME/auth.json` | once | "Codex refreshes tokens automatically during use"; CI: "run Codex on the runner so Codex refreshes it in place" | needs writable `CODEX_HOME`; "Treat `~/.codex/auth.json` like a password" |
| `CODEX_ACCESS_TOKEN` | env | UNVERIFIED | UNVERIFIED | "for trusted automation" |

## Consequences for WF-008 (design input, not decisions)

- Env-deliverable, non-refreshing credentials (`ANTHROPIC_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN`, `CODEX_API_KEY`) fit the stdin-bootstrap delivery and a run-owned, in-memory `HOME`/`CLAUDE_CONFIG_DIR`/`CODEX_HOME`.
- Credentials that refresh themselves into a file (Codex ChatGPT-plan `auth.json`; Claude `/login` file credentials) conflict with "never persist credentials" and with per-run isolation: a per-run copy that refreshes may invalidate or diverge from the master copy (refresh-token rotation: UNVERIFIED). WF-008 treats file-refreshing credentials as unsupported for isolated workers unless a trusted resolver owns refresh outside the worker — a follow-up, not built here.
- `CLAUDE_CODE_OAUTH_TOKEN` expires after a year with no refresh; expiry must surface as an explicit, actionable failure (and `claude -p` warns on stderr under 10 days).
