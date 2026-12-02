# Decisions — Guard prerequisites and degraded mode (WF-002)

Choices the agents made that the spec, plan and tasks did not dictate. Disagree with one?
It is drift: amend the spec/plan and re-sync tasks — do not quietly edit the code.

## T1 · backend-dev · 2026-12-02
- default: `wf_degraded` takes `<hook> [what] [fix]`; `what` defaults from state (no parser, or "the hook payload could not be read") and `fix` defaults to the jq install command (`brew install jq` on macOS, `apt-get install jq (or your package manager)` elsewhere) — why: T3 callers cannot drift from the plan's messages and every degraded path names the install command — where: `lib/guard-input.sh`
- reinterpretation: the override stderr line also carries "Fix: <fix>, then restart." — why: AC-3.1 requires every degraded message, override included, to name the prerequisite, install command and restart; the plan's example line omits them — where: `lib/guard-input.sh`
- default: precedence in `wf_degraded` is override, then Codex deny, then unattended deny, then ask; the Codex deny has its own message, "BLOCKED (degraded, codex)" — why: the plan fixes Codex to deny in both modes and the override as the operator's explicit say-so — where: `lib/guard-input.sh`
- assumption: only the exact values `WELLFORGE_UNATTENDED=1`, `CI=true` and `WELLFORGE_ALLOW_DEGRADED=1` count; `CI=1`, `CI=True` and `ALLOW_DEGRADED=true` do not — why: matches the plan's env table and fails safe, since a stray value never turns on the override; the tests assert it — where: `lib/guard-input.sh`, `guard-lib.test.sh`
- default: `wf_get` returns empty for non-string values; the jq filter uses `try (… | strings) catch empty` and the python path uses an `isinstance(str)` check — why: both parsers give identical results for odd payloads, and a non-string command is not a command to check — where: `lib/guard-input.sh`
- default: a parser is accepted only if it runs (`jq -n 1`, `python3 -I -c 'import json'`) — why: the macOS python3 stub exists on PATH but fails, and treating it as a parser would recreate a silent fail-open — where: `lib/guard-input.sh`
- scope: the tests contain no destructive or secret-file payload strings, because the library is payload-agnostic — why: the live security guard blocks such text on command lines and T3 owns the guard matrices — where: `guard-lib.test.sh`
- scope: the python-path latency (about 95 ms per call: parse + one `wf_get` + `wf_unattended`, bash startup included) is reported, not measured end to end — why: T3 owns the latency record — where: T1 report
