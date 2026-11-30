---
name: wf-new
description: 'WellForge command — Scaffold a new WellForge project — interview, stack recommendation, generation, connections. Invoke explicitly: $wf-new <short product description> (optional — interview fills the gaps)'
---
> WellForge command, generated for Codex from `wellforge-plugin/commands/new.md` — do not edit; regenerate with `adapters/codex/generate.py`.
> Invoked as `$wf-new <short product description> (optional — interview fills the gaps)`. **ARGUMENTS** below means the text the user wrote after `$wf-new` in the invoking message (empty if nothing).


Scaffold a new WellForge project end-to-end: analyze what's being built, recommend a stack,
generate from the versioned template, verify it builds, and guide tool connections
(load the **connections** skill for that last stage).

Product: ARGUMENTS

## Stage 1 — Understand the product

Interview with AskUserQuestion (batch, max 2 rounds). You need:
- Product type: internal tool / customer-facing app / API-only service / prototype — or
  **infrastructure** (the cloud resources an app runs on, rather than the app). Ask this
  explicitly: an IaC project is a first-class preset here, and a user who says "set up our
  GCP environment" will otherwise be pushed toward an application stack they didn't ask for.
- Scale & lifetime: throwaway experiment vs long-lived product; expected load.
- Domain complexity: rich domain logic and transactions vs thin CRUD/aggregation.
- Team & ecosystem constraints: who maintains it, existing systems it must talk to.
- Anything already decided (DB, hosting, auth provider) — record as constraints.

From the "scale & lifetime" answer, also settle the **rigor tier** (load the **rigor-tiers**
skill; it becomes the project default in `.forge/manifest.json`):
- throwaway experiment / feasibility PoC → `spike`
- first release to validate with users → `mvp`
- long-lived product / critical use case → `production` (default)

State the tier you'll use and why; the user can override. It sets how strict generated CI is
(`spike` = build + secret-scan floor; `mvp` = coverage advisory; `production` = full gates) and
can be raised later with `$wf-promote`.

## Stage 2 — Recommend a stack

**The preset list is the root `copier.yml`'s `preset:` choices — read it, don't trust this
table's age.** Never invent a preset that isn't in that list; if the two disagree,
`copier.yml` wins and this table is the bug. As of writing, six:

| Preset | Sweet spot |
|---|---|
| `spring-kotlin-react` | rich domain logic, transactions, long-lived products, JVM ecosystem integration, Spring Modulith boundaries |
| `hono-react` | lightweight APIs, fast iteration, prototypes→small products, all-TypeScript team, edge/container deploys |
| `python-django` | a Python **API service** (backend only): the Django ORM, admin-grade data modelling and the Python ecosystem (data, ML, integrations) behind a typed API (Django, Django Ninja, uv, mypy strict) |
| `rust-axum` | a single Rust **service** (API, no frontend): performance-sensitive or long-running, small memory footprint, a team that wants the compiler to catch what tests miss (Axum, Tokio, sqlx, utoipa) |
| `go-service` | a single Go **service** (API, no frontend): simple to operate and to read, one static binary, fast builds, the standard library over frameworks (net/http, pgx + sqlc, goose) |
| `pulumi-gcp-ts` | **infrastructure, not an application** — Pulumi IaC in TypeScript on GCP: stacks, ComponentResources, CrossGuard policy, mock tests |

The first five are alternatives to each other — `rust-axum`, `python-django` and `go-service` only when the
deliverable is a **service without a frontend** (they ship none; pairing one with a UI is two
projects). `pulumi-gcp-ts`
is **orthogonal** to all of them — it answers "what runs this", not "what is this". So:

- Application project → recommend ONE of the app presets with a 3-5 line rationale tied
  to the interview answers, and say why not the others. A Rust request for a full-stack app
  is `rust-axum` for the service plus a second project for the UI — say so, don't bolt one on;
  the same for a Django request (`python-django` is an API service, not a server-rendered site)
  and a Go one (`go-service`).
- Infrastructure project → `pulumi-gcp-ts`. Do not "fall back" to an app preset.
- Both needed (an app *and* its infra) → they are two projects, and this command does one per
  invocation (hard rules). Scaffold the one they need first, and tell them the exact second
  command to run for the other.
- Genuinely fits none (mobile, ML pipeline, desktop) → say so and stop; don't force a preset.
  "Fits none" now means none of **five**, and an infra project is no longer one of them.

User confirms or overrides; their choice wins.

## Stage 3 — Generate

1. Locate the wellforge repo (checkout path or git URL — ask once, remember for the
   session). The template source is the REPO ROOT: one `copier.yml` serves all presets.
2. Collect the answers (read the root `copier.yml` for the full list — questions are
   preset-conditional, so let the file tell you which apply): always `preset`,
   `project_name`, `project_slug`, `description`, `ci`, `rigor`; plus `base_package` for
   `spring-kotlin-react`, `db` for the four app presets, and `gcp_project` + `gcp_region` for
   `pulumi-gcp-ts` (which has no `db`).
3. Run, from the target parent directory:
   ```bash
   uvx copier copy --trust <wellforge repo/URL> <project_slug> \
     --data preset=<preset> --data project_name=... [--data ...]
   ```
   (requires `uv`; if missing: `brew install uv` or `mise use -g uv`.)
   Prefer the git URL over a local path once wellforge is hosted — it makes
   `$wf-upgrade` work for every team member, not just this machine.

   **Inside an existing git repository** (the target directory is in a working tree:
   `git -C <target parent> rev-parse --show-toplevel` succeeds), the project goes in a
   SUBDIRECTORY of it — one of several projects in one repository. Ask where (suggest
   `services/<project_slug>`), then run from the **repository root**, with the root as the
   destination and the answers file inside the project:
   ```bash
   cd "$(git rev-parse --show-toplevel)"
   uvx copier copy --trust <wellforge repo/URL> . \
     --data repo_path=services/<project_slug> \
     --answers-file services/<project_slug>/.copier-answers.yml \
     --data preset=<preset> --data project_name=... [--data ...]
   ```
   `repo_path` must be lowercase, relative, without `.`/`..` segments, and must not exist
   yet. Everything of the project lands under it, except its CI workflows: GitHub reads
   those only from the root `.github/workflows/`, so they arrive there as
   `quality-<project_slug>.yml` (and `heartbeat-<project_slug>.yml`), named
   `quality · <project_slug>` and run only when something under `repo_path` (or the
   workflow itself) changed. A subdirectory project needs `gates_ref` gates-v20 or later;
   copier refuses an older one. Releases are tagged `<project_slug>-v<version>`.
   Outside a git repository, the command above (destination `<project_slug>`, `repo_path`
   left at its default `.`) is unchanged.
4. **Stamp the plugin version into `.forge/manifest.json`** — copier cannot, and this is
   the only record of which plugin set the project up (its `AGENTS.md` conventions, spec
   formats, trace schema and hooks all move with the plugin):

   ```jsonc
   // added to the generated manifest, alongside template/version/answers
   "plugin": { "version": "<this plugin's version>", "set_by": "new", "at": "<today>",
               "marketplace": "<where the plugin came from>" }
   ```

   Read the version from the installed plugin's own `.claude-plugin/plugin.json` — never
   from memory, and never a copier answer (a persisted answer would replay the scaffold-time
   version forever; see the template-contract skill for why).

   Record **where the plugin came from** too, in the same object:

   ```bash
   # marketplace install → "wellforge@wellforge"; nothing here → "local" (--plugin-dir)
   jq -r '.plugins | keys[] | select(startswith("wellforge@"))' \
     ~/.claude/plugins/installed_plugins.json 2>/dev/null | head -1
   ```

   A project set up by a checkout and a project set up by a published release are different
   provenance, and only one of them can be reproduced by a teammate. `$wf-doctor`
   reports it; if it is `local`, doctor says so rather than implying the release is pinned.

5. Initialize: `git init -b main && git add -A && git commit -m "chore: scaffold from <template> v<version>"`.
   The scaffold commit must be pristine — no manual edits before it, and the manifest
   including its `plugin` object is part of that first commit.
   In a subdirectory project the repository already exists: no `git init`; commit only the
   new project and its workflows — `git add <repo_path> .github/workflows/*-<project_slug>.yml`.

From here on, a subdirectory project is worked on from `<repo_path>`: open the Claude Code
session there (its `specs/`, `.forge/` and `mise.toml` are the project's own), and run
Stage 4's commands there.

## Stage 4 — Verify the build

In the generated project: `mise trust && mise install`, then `mise run install`,
`mise run build`, `mise run test`. All three must pass — this is the acceptance bar for
the scaffold itself.

**Then commit the lockfiles the install created** (`pnpm-lock.yaml`, `uv.lock`,
`Cargo.lock` — the scaffold ships only `go.sum`): `chore: lock dependencies`. The gates
install with `--frozen-lockfile` / `--locked`, so a project pushed without them fails CI on
its first run. A separate commit, so the scaffold commit stays pristine. A failure here is a TEMPLATE bug: report it precisely (file a note
to add to the wellforge repo), apply the minimal local fix, and continue.

## Stage 5 — Connect

Load the **connections** skill and walk its checklists in order (GitHub, CI secrets,
MCP servers, environments/DB, then the groma.md architecture map — offered by default,
declined = recorded `skipped-by-choice`). Every connection ends with that checklist's verification
command — run it and show the output. Skip checklists the user declines; record skipped
ones in the project README under "Pending setup".

## Stage 6 — Hand off

Summarize: project path, template+version (from `.forge/manifest.json`), build/test
results, connections established vs skipped. Tell the user the project is spec-driven:
the natural next step is `$wf-spec <first feature>` (or `$wf-orchestrate`).

## Hard rules

- Never scaffold by hand or "adapt" template output structurally — if the template is
  wrong, that's a template bug to report (the upgrade path depends on projects staying
  template-shaped).
- Never edit `.forge/manifest.json` or `.copier-answers.yml`.
- The root `copier.yml`'s `preset:` choices are the authoritative preset list. Read it before
  recommending; a preset that exists there but not in Stage 2's table is reachable and this
  file is out of date — say so rather than steering the user away from it.
- One project per invocation. A second project in the same repository is a second
  invocation with its own `repo_path`.
