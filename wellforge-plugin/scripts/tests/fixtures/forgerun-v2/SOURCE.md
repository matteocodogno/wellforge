# forgerun-v2: the last schema-v2 WF-007 client (test fixture)

Verbatim `git archive 2391cc9` (the WF-009 base, `docs(wf009): tasks re-synced with the design review
resolutions`) of `wellforge-plugin/scripts/forgerun/`, `scripts/workflow.py`, `scripts/schema_subset.py`
and `config/workflows/plan-0.1.schema.json` - the WF-007 client that speaks schema v2 only, as it stood
before WF-009 T1 added schema v3. No plugin release carries schema v2 yet, so the commit is the source.

Committed rather than read from git at test time, for the same reasons as `forgerun-v1`: CI checks out a
shallow clone, and the fixture must not move when the working tree's forgerun package does. Never edit
these files. `driver.py` is a byte-identical copy of `forgerun-v1/driver.py` (not part of the archive).
Regenerate (and diff against this tree) with:

    git archive 2391cc9 wellforge-plugin/scripts/forgerun wellforge-plugin/scripts/workflow.py \
        wellforge-plugin/scripts/schema_subset.py wellforge-plugin/config/workflows/plan-0.1.schema.json
