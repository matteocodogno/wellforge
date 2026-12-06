#!/usr/bin/env python3
"""The four WF-007 ADRs, pinned against their topics and against the code's error codes.

WHY THIS EXISTS. These ADRs carry the claims a reader of the run-state store most needs and is
least able to check: where the store lives, what a crash can and cannot lose, what fencing does
NOT protect, that nothing is exactly-once, that history is never fabricated. A prose edit that
quietly drops one of those - or a new error code nobody explained - leaves a document that still
reads well and says less than the code does. So the topics are listed here, and a mutated copy
of each ADR with one topic removed must fail (the suite proves its own check can fail).

  topics      each ADR names what the spec requires it to name (AC-2.11, AC-4.6, AC-5.5, AC-9.5)
  amended     each ADR carries a dated "Amended ... (implementation)" note naming what was built
              where the plan was silent, and stays Accepted
  codes       every code in forgerun/errors.py is documented in the ADRs or in `forge-run.py
              --help`, and no documented `code` is missing from errors.py
  mutants     removing any one topic from a copy of its ADR makes the check fail

Stdlib only. errors.py is loaded by path (it needs no SQLite), and the CLI help is read with the
running interpreter, so this runs on any Python 3.9+ - the SQLite >= 3.51.3 prerequisite is the
store's, not this document test's.

Run: python3 scripts/tests/forgerun-adr.test.py
"""
import importlib.util
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
ADR_DIR = os.path.join(ROOT, "docs", "adr")
SCRIPTS = os.path.join(ROOT, "wellforge-plugin", "scripts")

ADRS = {
    "storage": "20261206-run-state-store-sqlite.md",
    "leases": "20261206-leases-with-fencing-tokens.md",
    "idempotency": "20261206-three-idempotency-mechanisms.md",
    "history": "20261206-history-imported-not-reconstructed.md",
}

# (label, regex) - case-insensitive, searched in the ADR's text. Each pattern is specific enough
# that the removal of the sentence it pins removes the match (the mutant check proves that).
TOPICS = {
    "storage": [
        ("repository identity", r"### Repository and worktree identity[\s\S]*repository_id"),
        ("worktree identity", r"Worktree identity:\*\*[^\n]*realpath"),
        ("location", r"### Location[\s\S]*--git-common-dir"),
        ("store lives in run-state/", r"<git-common-dir>/wellforge/run-state/runstate\.sqlite3"),
        ("the shared wellforge/ directory is acknowledged", r"shared with that script[\s\S]*`mkdir -p`"),
        ("the earlier location is refused", r"`store_relocated`[\s\S]*creates nothing"),
        ("private boundary checks", r"### Permissions[\s\S]*run-state/[\s\S]*`lstat`[\s\S]*symlinked"),
        ("relocation amendment", r"Amended 2026-12-06 \(fix round 2, maintainer decision\): the store moves to `wellforge/run-state/`"),
        ("concurrency", r"### Connection settings and local concurrency[\s\S]*BEGIN IMMEDIATE"),
        ("filesystem assumptions", r"### Filesystem assumptions[\s\S]*Local disk only"),
        ("network filesystems unsupported", r"Network filesystems are unsupported"),
        ("durability matrix", r"### Durability[\s\S]*\| Settings \(platform\) \| Process crash \| Power loss \|"),
        ("measured macOS row", r"\| WAL \+ `synchronous=FULL` \+ `fullfsync=ON` \(chosen, macOS\) \| \d"),
        ("measured Linux row", r"\| WAL \+ `synchronous=FULL` \(chosen, Linux\) \| \d"),
        ("backup and restore", r"### Backup and restore[\s\S]*Never\*\* copy the main database file alone while a `-wal`"),
        ("backup uses the online API", r"`sqlite3\.Connection\.backup\(\)`"),
        ("SQLite 3.51.3 prerequisite", r"\*\*3\.51\.3 or later\*\*[\s\S]*`sqlite_unsupported`"),
        ("trust boundary", r"### Trust boundary[\s\S]*not\*\* tamper-proof"),
        ("crash points", r"### Crash-point design[\s\S]*named points"),
        ("caller-side points in the driver", r"after_effect_before_confirm[\s\S]*live in the test driver"),
        ("export temp-file sweep", r"### Export temp files[\s\S]*pid no longer exists"),
        ("error code table", r"### Error codes[\s\S]*\| `trace_invalid` \|"),
        ("replayable requests", r"`request\.recorded`"),
    ],
    "leases": [
        ("fencing scope is store operations only", r"[Ff]encing protects store operations only"),
        ("WF-008 owns worker isolation", r"WF-008"),
        ("holder on every holder mutation", r"Holder is required on every holder mutation"),
        ("expiry committed, mutation refused", r"Expiry detection is committed while the mutation is refused"),
        ("recovery resolves only on observations", r"Recovery resolves only on observations"),
        ("probe answers", r"`active`, `ended` and `not_found`[\s\S]*`unknown`, `unsupported` and `inconclusive`"),
        ("exception or timeout is inconclusive", r"An exception, a timeout[\s\S]*is `inconclusive`"),
        ("compare-and-set raced", r"compare-and-set[\s\S]*`raced`"),
        ("resolve is the human exit", r"`resolve` is the human exit from `needs_human` and from `recovery_required`, and reconciliation precedes execution"),
        ("only reconciliation makes a task ready", r"only reconciliation makes a task `ready` or a run `open` again"),
        ("a person cannot ready a recovery_required task", r"a person can never make a `recovery_required` task `ready`"),
        ("administrative termination preserves evidence", r"Termination is administrative[\s\S]*does not close the attempt, does not decide any effect"),
        ("closing a run hides nothing", r"Closing a run hides nothing[\s\S]*`claimed`, `running`, `recovery_required` or `needs_human`"),
        ("the unapproved extension is withdrawn", r"the unapproved `resolve` extension is withdrawn"),
        ("plan switch never honoured", r"Plan switch requests are never honoured"),
    ],
    "idempotency": [
        ("no exactly-once", r"no exactly-once guarantee|No exactly-once claim|never exactly-once|not exactly-once"),
        ("failed call not recorded", r"A failed call is not recorded"),
        ("request lookup first", r"The request lookup comes first"),
        ("effect_id is an idempotency key", r"`effect_id` is itself an idempotency key"),
        ("ingest_event has no request_id", r"`ingest_event` has no `request_id`"),
        ("requests replayable", r"Requests are replayable"),
    ],
    "history": [
        ("no fabrication", r"never reconstructed|Never Reconstructed|fabricat"),
        ("run_id from filename", r"named by its file stem[\s\S]*run_id_from"),
        ("created_at is import time", r"`created_at` is the import time"),
        ("original bytes in the journal", r"Original bytes are journal-stored"),
        ("repeat import is a no-op", r"A repeat import is a no-op"),
        ("depth limit", r"deeper than 64 levels"),
    ],
}

passed = failed = 0


def check(cond, label, detail=""):
    global passed, failed
    if cond:
        passed += 1
    else:
        failed += 1
        print("FAIL: %s%s" % (label, (" - " + detail) if detail else ""))


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def missing_topics(key, text):
    return [label for label, rx in TOPICS[key] if not re.search(rx, text, re.I)]


def load_codes():
    spec = importlib.util.spec_from_file_location("forgerun_errors_under_test",
                                                  os.path.join(SCRIPTS, "forgerun", "errors.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return sorted(mod.CODES)


def cli_help():
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    r = subprocess.run([sys.executable, "-B", os.path.join(SCRIPTS, "forge-run.py"), "--help"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                       env=env, cwd=ROOT)
    return r.returncode, r.stdout + r.stderr


texts = {}
for key, name in ADRS.items():
    path = os.path.join(ADR_DIR, name)
    check(os.path.isfile(path), "%s ADR exists" % key, name)
    texts[key] = read(path) if os.path.isfile(path) else ""

# -- topics ---------------------------------------------------------------------------------
for key in ADRS:
    miss = missing_topics(key, texts[key])
    check(not miss, "%s ADR names every required topic" % key, "missing: %s" % ", ".join(miss))

# -- status and amendment note ----------------------------------------------------------------
for key, text in texts.items():
    check(re.search(r"^\*\*Status:\*\* Accepted", text, re.M) is not None,
          "%s ADR is Accepted" % key)
    check(re.search(r"^## Amended 2026-12-06 \(implementation\)$", text, re.M) is not None,
          "%s ADR carries the dated implementation amendment" % key)
    check(re.search(r"^## Failure shape$", text, re.M) is not None,
          "%s ADR keeps its failure-shape section" % key)

# -- error codes -----------------------------------------------------------------------------
codes = load_codes()
check(len(codes) >= 17, "errors.py declares the closed code set", "found %d" % len(codes))
rc, help_text = cli_help()
check(rc == 0, "forge-run.py --help exits 0", "rc=%s: %s" % (rc, help_text[:200]))
corpus = "\n".join(texts.values()) + "\n" + help_text
for code in codes:
    check(re.search(r"(?<![A-Za-z_])%s(?![A-Za-z_])" % re.escape(code), corpus) is not None,
          "error code %r is documented in an ADR or the CLI help" % code)
# the table in the storage ADR is the one list of codes: nothing there may be unknown to the code
table = re.search(r"### Error codes([\s\S]*?)\n### ", texts["storage"])
check(table is not None, "the storage ADR has an error code table")
if table:
    listed = set(re.findall(r"^\| `([a-z_]+)` \|", table.group(1), re.M))
    check(listed == set(codes), "the ADR error table equals errors.py",
          "only in ADR: %s; only in code: %s" % (sorted(listed - set(codes)), sorted(set(codes) - listed)))

# -- mutants: the check must be able to fail --------------------------------------------------
def without(text, rx):
    """`text` with every line a match of `rx` touches removed, until none is left - a topic
    stated in several places is gone only when all of them are."""
    for _ in range(100):
        m = re.search(rx, text, re.I)
        if m is None:
            return text
        start = text.rfind("\n", 0, m.start()) + 1
        end = text.find("\n", m.end())
        text = text[:start] + (text[end + 1:] if end >= 0 else "")
    raise AssertionError("could not remove %r" % rx)


for key in ADRS:
    for label, rx in TOPICS[key]:
        if re.search(rx, texts[key], re.I) is None:
            continue  # already reported above
        mutant = without(texts[key], rx)
        check(label in missing_topics(key, mutant),
              "mutant: removing %r from the %s ADR is detected" % (label, key))

if failed:
    print("\n%d passed, %d failed" % (passed, failed))
    sys.exit(1)
print("forgerun-adr: %d passed, 0 failed" % passed)
