# Releasing — the release-candidate checklist

The list, not the reasons. Why each rule exists is in [`VERSIONING.md`](VERSIONING.md); the
CLI procedure, step by step, is in [`RELEASING-CLI.md`](RELEASING-CLI.md). A release candidate
in any of the four series satisfies every item below before its tag is cut, and the evidence
named in each item is kept with the release. `scripts/tests/releasing-doc.test.py` pins this
page against the repository: a command or script named here that does not exist fails CI.

## Every series

1. **The tree is green.** Run `mise run check:full` and keep its exit code and last lines.
   Rule: [Before ANY tag](VERSIONING.md#before-any-tag-scriptscheck-allsh).
2. **CI is green on HEAD.** HEAD is pushed and the `ci.yml` run for it has concluded.
   ```sh
   gh run list --repo matteocodogno/wellforge --workflow ci.yml --commit "$(git rev-parse HEAD)"
   ```
   Then read it at job level, because a job with `continue-on-error` can be red inside a green run.
   `ci.yml` skips three jobs by design (`release guard` outside tags, the optional `prompt evals`,
   `Homebrew formula` outside its refs); the command names exactly those, so that any other skip,
   and any failed or cancelled job, still prints `NOT GREEN` and exits 1:
   ```sh
   scripts/pilot-evidence.py runs --repo matteocodogno/wellforge --sha "$(git rev-parse HEAD)" --expected-skip '^release guard \(' --expected-skip '^prompt evals \(commands' --expected-skip '^Homebrew formula'
   ```
3. **After the tag.** The `release-guard` job is green on the tag run. If it is red, the tag
   is deleted and re-cut, never left:
   [a red tag](VERSIONING.md#a-tag-whose-ci-is-red-is-deleted-and-re-cut--never-left).

Each series section below repeats the same three labelled items (Tree, CI, Pilot CI), so that
none is skipped by reading only one section.

## template (`vX.Y.Z`)

Rule: [the series](VERSIONING.md#before-any-tag-scriptscheck-allsh).

- Tree: `mise run check:full`.
- CI: green on HEAD at job level, with `scripts/pilot-evidence.py runs` as in "Every series" item 2.
- Pilot CI: on a pilot branch, run `copier update --vcs-ref <candidate-sha>` in each project,
  open a draft PR, collect the jobs, then close it:
  ```sh
  scripts/pilot-evidence.py runs --repo matteocodogno/wellforge-pilots --sha <pilot-head>
  ```
  Keep the table of runs. Then plan with `mise run release:template -- <bump>` and cut with
  `mise run release:template -- <bump> --execute --push`.

## gates (`gates-vN`)

Rule: [the series](VERSIONING.md#before-any-tag-scriptscheck-allsh).

- Tree: `mise run check:full`.
- CI: green on HEAD at job level, with `scripts/pilot-evidence.py runs` as in "Every series" item 2.
- Pilot CI: the pilot branch rewrites `@gates-vN` and `gates-ref:` to the candidate SHA in
  `.github/workflows/quality-node.yml` and `.github/workflows/quality-jvm.yml`, then:
  ```sh
  scripts/pilot-evidence.py runs --repo matteocodogno/wellforge-pilots --sha <pilot-head>
  ```
  Keep the table. Cut with `mise run release:gates -- --execute --push`.

## plugin (`plugin-vX.Y.Z`)

Rule: [the plugin series](VERSIONING.md#a-plugin-v-tag-reports-whether-the-prompt-evals-are-fresh).

- Tree: `mise run check:full`.
- CI: green on HEAD at job level, with `scripts/pilot-evidence.py runs` as in "Every series" item 2.
- Evals: `scripts/check-evals-fresh.sh` reports fresh. Cut with
  `mise run release:plugin -- <bump> --execute --push`.
- Pilot CI: not applicable. The pilots install the plugin from the marketplace and none of
  their workflows runs it (WF-003 plan, I-2).
- Listing metadata: `displayName`, `homepage`, `repository`, `icon` (`./assets/icon.png`),
  `documentationUrl` and `supportUrl` in `plugin.json` are not version-bumped; the release
  touches only `version` and the marketplace `ref`. The icon ships because the marketplace
  installs the whole `wellforge-plugin/` subdirectory at the tag. `claude plugin validate
  wellforge-plugin` reports `ICON_MISSING` if it is lost. Anthropic's directory reads `icon`
  and the two URLs only at the first portal save or submission; Claude Code ignores them.

## cli (`cli-vX.Y.Z`)

Procedure: [RELEASING-CLI.md](RELEASING-CLI.md). Do not restate it here.

- Tree: `mise run check:full`.
- CI: green on HEAD at job level, with `scripts/pilot-evidence.py runs` as in "Every series" item 2.
  The `formula` job must conclude `success` on the candidate SHA, and again on the formula
  commit that follows it. Read the job, not the run, since the job is `continue-on-error`.
  `release-guard` refuses a SKIPPED, CANCELLED or FAILED `formula` job on a `cli-v*` tag.
- Sha and package: [step 6b, the sha must be right](RELEASING-CLI.md#6b--the-sha-must-be-right-not-merely-present)
  and [step 7, smoke the package](RELEASING-CLI.md#7--smoke-the-package-not-just-the-script).
  Cut with `mise run release:cli -- <bump> --execute`.
- Pilot CI: not applicable. The pilots consume the template and the gates, never the CLI.
