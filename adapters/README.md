# Adapters

WellForge is written for Claude Code. An **adapter** is how another **harness** (the host tool
that runs agent sessions) gets the same workflow. There are two kinds, and they do different
jobs.

| | Prompt adapter | Runtime adapter |
|---|---|---|
| What it is | A generator: it translates the plugin's agents, commands, skills, hooks and MCP configuration into the files a host tool reads | Executable code that drives a host session |
| Runs a session? | Never. A person starts the host tool, which reads the files | Yes: starts it, streams its events, cancels it, resumes it, reads its usage |
| Lives in | [`codex/`](codex/README.md), [`opencode/`](opencode/README.md), [`copilot/`](copilot/README.md); the Claude Code plugin (`wellforge-plugin/`) is the source they translate | [`runtime/`](runtime/README.md). None is shipped for a real harness yet |
| Checked by | `smoke-test.py` (coverage, links) and the prompt conformance cases (the generator's report equals its declaration) | The runtime conformance suite |

The plugin stays the source of truth. A prompt adapter's output is generated, never edited: if
the wording is wrong for one tool, change the plugin and regenerate.

## What each harness can and cannot do

That is recorded once, as data, in the [harness capability contract](contract/CONTRACT.md):
one declaration per harness in [`contract/declarations/`](contract/declarations/), each value
with a quote-checked reference to the file it came from. The human-readable result is the
generated [capability matrix](../docs/HARNESS-CAPABILITIES.md), and each adapter README opens
its support section with a generated block from the same declaration. That block and the
per-hook table in each README are checked against the declaration; prose elsewhere in a README or in a generated file is not, so trust the declaration
and the matrix over a sentence. Where nobody has established a capability it says `unknown`.

Two distinctions the matrix keeps:

- a *harness capability* (what the host tool does) against a *WellForge guarantee* (what
  WellForge enforces on top of it: a guard hook, sequential dispatch, the CI gates);
- *declared* (read from documentation or code) against *verified* (backed by a test, a
  recorded session or a dated live pass). Every value is `declared` today.

## Changing a claim

Edit the declaration, then run `python3 scripts/harness-contract.py sync`. It relocates any
reference whose line moved and re-renders the matrix and the README blocks; CI runs
`matrix --check` and fails on a hand edit. See "Adapters" in
[CONTRIBUTING.md](../CONTRIBUTING.md).

## Files here

| Path | What |
|---|---|
| [`contract/`](contract/CONTRACT.md) | the contract: `CONTRACT.md`, the two JSON Schemas, `versions.json`, the declarations |
| [`runtime/`](runtime/README.md) | the runtime interface, the conformance suite and the test double |
| `canonical.py` | the one list of agents every generator derives its roster from |
| `deterministic.py` | the deterministic scripts a generated project carries |
| `smoke-test.py` | generates each adapter into a temp dir and checks coverage, links and model names |
