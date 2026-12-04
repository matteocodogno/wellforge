# Releasing the `wellforge` CLI

The procedure for the `cli-vX.Y.Z` series. **Why** it is a series of its own, and the rules
it shares with the other three, are in [`VERSIONING.md`](VERSIONING.md) — that page is the
authority on versioning; this one is the authority on the steps.

`scripts/release-cli.sh` performs all of this and prints each step as it goes, so the
script and this file cannot drift far: if they disagree, the script is what ran.

**The checklist: [`RELEASING.md`](RELEASING.md)** — what every release candidate, this series
included, must satisfy before its tag; this page holds the CLI's steps.

```bash
scripts/release-cli.sh patch            # plan only — prints every step, changes nothing
scripts/release-cli.sh patch --execute  # do it
```

## Why it is two commits

The Formula pins the sha256 of GitHub's generated tarball. That tarball **does not exist
until the tag is pushed**, and it is **not reproducible locally** — measured on the
existing `v0.9.0` tag:

```
GitHub   b61eafcb2f37753faea37c836ecce6aa4e53ccd207ef39b719a3d04a09115bc6   ← what the Formula pins
local    746cc34fd84f6563a3ad4c688b1c195852b3a9d7969e7d8538232b4098010441   ← git archive, same tree
```

So the order is forced: **tag first, sha second.** Commit 1 moves the version everywhere it
is stated — the constant, the Formula's url, AGENTS.md — and carries the tag; commit 2 writes
the sha of the tarball that now exists. Anything promising one commit is either not pinning
a sha or not checking it.

**The tagged commit therefore carries a placeholder sha, and that is correct.** It is the
one thing commit 1 cannot know. Three checks used to fail on it, which made every CLI tag
red by construction — `cli-v1.5.1` was cut that way, and the first attempt at `cli-v1.5.2`
stopped at its own step 3:

| Check | On the release commit | On any later commit with a placeholder |
|---|---|---|
| `check-docs.py` | passes, with a warning naming the commit that must follow | **fails** — the formula commit never landed |
| `formula` CI job | `brew style` only; install/test/audit skipped with a notice | same skip — and `check-docs` is what fails |
| CLI matrix, mid-release | `WELLFORGE_RELEASING=<version>` accepts exactly the version being cut | n/a |

The package for `cli-vX.Y.Z` is defined by commit 2, and commit 2 is where `brew install`,
`brew test` and `brew audit` actually run.

## The checklist

### 1 — decide the increment

Semver by **user-visible CLI behaviour**: patch = a fix or clearer output, minor = a new
subcommand, flag or check, major = a removed subcommand, a renamed flag, or a changed
exit-status contract. That last one matters more than it looks: scripts wrap this CLI, and
`wellforge doctor` returning 1 instead of 0 is an interface change.

### 2 — bump the version, in the three places that state it

`WELLFORGE_CLI_VERSION` at the top of `scripts/wellforge` is the single source:
`wellforge version` prints it, the Formula's `test` block asserts it, and CI asserts it
equals the newest `cli-v*` tag. Two files must name the same version in the same commit,
or `check-docs.py` fails it:

- `Formula/wellforge.rb` — the `url` names `cli-vX.Y.Z`; the `sha256` becomes the all-zero
  placeholder (step 6 replaces it).
- `AGENTS.md` — the "Latest tags" paragraph, both mentions (`cli-vX.Y.Z` and CLI `X.Y.Z`).

`release-cli.sh` does all three. This step used to bump only the constant, and the commit
it produced could not pass its own CI. If the release stops before the commit, the script
reverts these three files.

### 3 — prove it before tagging

```bash
WELLFORGE_RELEASING=X.Y.Z scripts/tests/wellforge.test.sh   # the tag does not exist yet — say which version is being cut
shellcheck -s bash --severity=warning -f gcc scripts/wellforge scripts/*.sh
brew style Formula/wellforge.rb
python3 wellforge-plugin/scripts/check-docs.py              # the three bumped files agree
brew audit --strict --online matteocodogno/wellforge/wellforge   # needs the tap, see below
```

`-f gcc` is not cosmetic: shellcheck's default format dies rendering a source line that
contains a non-ASCII character, and these scripts are full of em dashes. It exits 2 with
the output cut mid-line, which reads like a parse error in the script.

`brew audit` refuses a **path** (*"Calling `brew audit [path ...]` is disabled"*) — it takes
a formula *name*, so the repo has to be tapped once:

```bash
brew tap matteocodogno/wellforge https://github.com/matteocodogno/wellforge
```

Audit then reads the **tap's** checkout, not your working tree. To audit an unreleased
change, copy the file in, audit, and put it back:

```bash
TAP=$(brew --repository matteocodogno/wellforge)
cp Formula/wellforge.rb "$TAP/Formula/wellforge.rb"
brew audit --strict --online matteocodogno/wellforge/wellforge
git -C "$TAP" checkout -- Formula/wellforge.rb        # always restore
```

### 4 — commit and tag

```bash
git commit -m "chore(cli): release X.Y.Z"      # constant + Formula url/placeholder + AGENTS.md
git tag cli-vX.Y.Z
git tag --points-at HEAD                        # MUST print exactly one tag
```

One series per commit. A second tag here would make `git describe` answer with the wrong
one, which is how a scaffold records the wrong template version.

### 5 — push the tag, then compute the sha

```bash
git push origin main cli-vX.Y.Z
curl -fsSL https://github.com/matteocodogno/wellforge/archive/refs/tags/cli-vX.Y.Z.tar.gz \
  | shasum -a 256
```

This is the step that cannot be reordered. Until the tag is on the remote there is no
tarball to hash.

### 6 — give the Formula its real sha

The `url` already names the `cli-vX.Y.Z` tarball (step 2); this replaces the placeholder
`sha256` with the hash just computed. There is **no `version` line**. Then:

```bash
git commit -m "chore(cli): formula for cli-vX.Y.Z"
git push origin main
```

**The url IS the version.** This section used to say the opposite — that `version` is stated
explicitly because "brew's guess at `cli-v1.0.0.tar.gz` is not something to depend on". That
was measured and found false: brew scans the version straight out of that url (`brew info`
reports `derived version: 1.5.1`), and `brew audit --strict` — step 8 below — *fails* on an
explicit line as redundant. The bug the explicit line was really hiding was a url that still
named the **template** tag `v0.9.0`, from which brew derived `0.9.0` perfectly correctly.
Monotonicity across the change of series still holds, because `cli-v1.x` > `0.9.0`.

`release-cli.sh` deletes a stale `version` line rather than updating one, and both
`check-docs.py` and the CLI matrix assert that the url names `cli-v<the constant>`.

### 6b — the sha must be RIGHT, not merely present

`check-docs.py` distinguishes three states, because they need three different answers:

| Formula state | Verdict |
|---|---|
| placeholder sha, the `cli-v*` tag is on the remote, and HEAD **is** the tagged commit | WARN — the release commit cannot be in any other state; the formula commit must follow |
| placeholder sha, the tag is on the remote, and HEAD is **past** it | **FAIL**, naming the `release-cli.sh` command |
| placeholder sha and no such tag | WARN — an unreleased formula is a true state and must not block unrelated work |
| a real sha | fetch the tarball the url names and compare |

The third is the one that matters. A wrong hash is worse than a placeholder: a placeholder
announces itself — brew refuses it loudly and this script says so — while a plausible wrong
one passes every check that only reads the file, and then fails on someone else's machine as
`SHA256 mismatch`, which reads like a corrupted download or a tampered tarball rather than a
release cut wrong. A definite mismatch FAILs; offline, proxied or rate-limited is a WARNING,
because that is a statement about the network and not about the formula.
`WELLFORGE_SKIP_SHA_VERIFY=1` skips the fetch.

### 7 — smoke the package, not just the script

```bash
brew tap matteocodogno/wellforge https://github.com/matteocodogno/wellforge   # once
git -C "$(brew --repository matteocodogno/wellforge)" pull --ff-only          # get this release
brew reinstall --build-from-source matteocodogno/wellforge/wellforge
brew test matteocodogno/wellforge/wellforge
```

**Not `brew install --build-from-source Formula/wellforge.rb`.** Homebrew 7 refuses a
formula given by a path outright — *"Homebrew requires formulae to be in a tap, rejecting"* —
so that command, which this page printed for a long time, cannot succeed. `release-cli.sh`
used it too, which meant its step-7 smoke could only ever print its own warning: a step
reporting failure about being unable to start. Going through the tap is also what a user
does, so it tests the path that matters. `reinstall` rather than `install`, because `install`
answers "already installed and up-to-date" and builds nothing.

`brew test` is where the packaged CLI is exercised: `help` mentions doctor, `version`
matches the version brew derived from the url, `doctor` with an empty HOME prints its full
report and exits **1**, and an unknown subcommand exits non-zero. The repo's own suite covers
the script; this covers the script *as installed*.

> **`missing test dependencies: uv` does not mean missing.** It means **outdated**. If
> `brew test` refuses with that, the named dependency is installed and linked — `brew missing`
> will report nothing — but homebrew/core has moved past it, usually because `brew` just
> auto-updated. `brew upgrade uv` and run it again. This cost a confused half hour once; the
> word "missing" is Homebrew's, not ours.

**Proof for cli-v1.5.1**, on macOS 15 / Homebrew 7.0.6:
`brew reinstall --build-from-source matteocodogno/wellforge/wellforge` then
`brew test matteocodogno/wellforge/wellforge` — both clean, and the installed CLI reports
`wellforge 1.5.1 (brew)`. The sha256 in the Formula was independently recomputed from the
pushed tarball and matches.

**And on every push**, without anyone remembering to: the `formula` job in `ci.yml`
(macos-latest) taps the checkout at `GITHUB_SHA` and runs `brew style`,
`brew install --build-from-source`, `brew test` and `brew audit --strict --online`. That job
is the standing proof — for example
[run 35741076487](https://github.com/matteocodogno/wellforge/actions/runs/35741076487/job/106790680978),
all four steps green. It is `continue-on-error` so a 10x macOS runner cannot hold up an
ordinary push, but `release-guard` reads its real result, so it blocks a release tag.

### 8 — after the tap catches up

```bash
brew audit --strict --online matteocodogno/wellforge/wellforge
```

Run it again once the tap has the new commit, because that is the copy your teammates
actually install.

## What CI does and does not cover

| Check | Where | Note |
|---|---|---|
| CLI regression matrix | `cli` job, ubuntu | every push |
| shellcheck | `cli` job, ubuntu | every push, `-f gcc` |
| constant == newest `cli-v*` tag | CLI matrix | needs `fetch-depth: 0` |
| `brew install --build-from-source` + `brew test` | `formula` job, macos-latest | **non-blocking** (`continue-on-error`) — a macOS runner is billed at 10× and this only needs to be right at release time. **Skipped on a placeholder sha** (the release commit); runs on the formula commit after it |
| placeholder-sha rule | `check-docs-formula.test.py` | every push — a real clone with a real remote, all three states |
| `brew audit --strict --online` | `formula` job, macos-latest | every push, same job, same caveat |

The formula job being advisory is deliberate: it tells you the package is broken without
making every unrelated push wait on a 10×-cost runner. Read it before you tag.

**Advisory does not mean unread.** It was red for four pushes in a row and said nothing:
Homebrew 7 stopped accepting a formula by path (*"Homebrew requires formulae to be in a tap,
rejecting"*), so `brew install Formula/wellforge.rb` had not run at all. The job now taps the
checkout at `GITHUB_SHA` and installs by name, which is both what a user does and what lets
`brew audit` run — it needs a tap, which is why the table used to say "nowhere".

So step 3 and step 8 below are now **confirmations**, not discoveries: if CI is green on the
commit you are tagging, both have already passed on a macOS runner. Run them anyway at step
8, because the tap is the copy teammates install.
