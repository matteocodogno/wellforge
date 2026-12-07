# forgerun-v1: the released WF-007 v1 client (test fixture)

Verbatim `git archive plugin-v2.80.0` (commit 303562bfd730212fafd8849fb29c1ed9b8b60ca1) of
`wellforge-plugin/scripts/forgerun/`, `scripts/workflow.py`, `scripts/schema_subset.py` and
`config/workflows/plan-0.1.schema.json` - the only released WF-007 client (schema v1).

Committed rather than read from git at test time: CI checks out a shallow clone without tags, and
the fixture must not move when the working tree's forgerun package does. Never edit these files.
`driver.py` (not part of the archive) is the long-lived v1 process the v1-client suite talks to.
Regenerate (and diff against this tree) with:

    git archive plugin-v2.80.0 wellforge-plugin/scripts/forgerun wellforge-plugin/scripts/workflow.py \
        wellforge-plugin/scripts/schema_subset.py wellforge-plugin/config/workflows/plan-0.1.schema.json
