#!/usr/bin/env python3
"""Shared helpers for the forgenode suites (WF-008B). Plain-Python style: check() counters, exit 1 on failure.

Standard library only; any Python >= 3.9. Nothing here touches the host outside a private temporary directory:
no user, group, service, keychain or system path is created (D4). Run a suite with
  python3 wellforge-plugin/scripts/tests/forgenode-<name>.test.py
"""
import copy
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as WT  # noqa: E402  (puts wellforge-plugin/scripts on sys.path)

make_tmp = WT.make_tmp
cleanup = WT.cleanup
mode = WT.mode

RELEASE_ID = "2.80.0-0123456789ab"


class Checker(WT.Checker):
    def raises(self, desc, code, fn):
        """fn() must raise NodeError (or WorkerError) with exactly this code; returns the error (or None)."""
        from forgenode.errors import NodeError
        from forgeworker.errors import WorkerError
        try:
            fn()
        except (NodeError, WorkerError) as e:
            self.check(desc, e.code, code)
            return e
        except Exception as e:  # noqa: BLE001 - report whatever came out
            self.check(desc, "%s: %s" % (type(e).__name__, e), code)
            return None
        self.check(desc, "no error", code)
        return None


def sample_config(platform="darwin", **over):
    """A valid root configuration (synthetic ids that are never the test process's own)."""
    from forgenode.layout import CONFIG_SCHEMA, Layout
    lay = Layout(platform)
    rec = {
        "schema": CONFIG_SCHEMA,
        "platform": platform,
        "service": {"user": lay.service_user, "uid": 401, "gid": 401},
        "ops": {"group": lay.ops_group, "gid": 402},
        "operator": {"user": "operator", "uid": 501},
        "release_id": RELEASE_ID,
        "credentials": [{"name": "ANTHROPIC_API_KEY", "purpose": "harness:claude-code"}],
        "runtime": {"socket": lay.docker_socket(401), "wait_s": 300},
        "target": "none",
        "authorized_by": "test",
    }
    rec = copy.deepcopy(rec)
    rec.update(over)
    return rec


# WF-008B A19 (forgeworker_testlib): the platform scope of autonomous execution
exercise_deferred_autonomous = WT.exercise_deferred_autonomous
autonomous_platforms = WT.autonomous_platforms
