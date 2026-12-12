"""The A19 platform scope (forgeworker/support.py) for forgenode's ROOT entry points, without the forgeworker package.

`bootstrap` and `lima-launch` run as root and pin what they import (the bootstrap suite lists it): importing
`forgeworker.support` the usual way would run the package `__init__`, which loads about twenty modules. This loads the one
file - a sibling in the same protected, closure-verified release, importing only `sys` - under its real module name, so
`from forgeworker import support` elsewhere (the CLI, the service, WF-008A's `check_invocation`, the suites) returns the
very same module object: one table, one place that decides.
"""
from __future__ import annotations

import importlib.util
import os
import sys

_NAME = "forgeworker.support"


def _load():
    mod = sys.modules.get(_NAME)
    if mod is not None:
        return mod
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "forgeworker", "support.py")
    spec = importlib.util.spec_from_file_location(_NAME, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[_NAME] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(_NAME, None)
        raise
    return mod


SUP = _load()
autonomous_refusal = SUP.autonomous_refusal
