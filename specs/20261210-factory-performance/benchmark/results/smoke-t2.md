# T2 pre-run harness smoke check (2026-12-10)

| Check | Result |
|---|---|
| Credential across a resumed turn (C and D) | PASS: same session, no error. HOME is changed only for Bash (CLAUDE_ENV_FILE); the CLI keeps its own (cause of the T1 `no_credential` fault). Token refresh itself was not forced. |
| Cumulative token accounting | PASS: after 2 turns, harness total = session cumulative modelUsage (C 39,336; D 24,543), not the sum of turns |
| Repo / workspace / bench / held-out / harness-temp isolation | PASS: Bash `Operation not permitted`, Read tool denied, network 403 |
| Temporary directory | LIMITATION: the sandbox sets TMPDIR=/tmp/claude-501 for every run; no held-out content there (grep); runs are now sequential |
| Timeout (wall cap during a silent command) | FAIL then fixed: the cap was only checked on stream output (20 s cap fired at 94 s); a timer now kills the process group (fired at 20 s) |
| Token cap | PASS as an after-the-fact limit (fires on streamed usage; subagent usage lags) |
| Plugin isolation | PASS: C = `wellforge@inline` only (49 wellforge commands); D = none; no MCP; the project's `enabledPlugins: wellforge@wellforge` is overridden to false |
| Repository instructions | FAIL then fixed: `--setting-sources ""` loaded no CLAUDE.md/AGENTS.md (also true for ALL T1 arms); now `project`: both arms quote `# Greeter — Project Context` |
