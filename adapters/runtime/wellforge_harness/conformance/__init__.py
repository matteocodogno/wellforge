"""The conformance suites (AC-4.1 .. AC-4.5).

`run_prompt_suite` checks a prompt adapter's declaration against what its generator prints and
writes (P0-P4).

`run_runtime_suite` drives any `RuntimeAdapter` through a `RuntimeFixture` the adapter supplies. It
imports the interface only, never an adapter: a static test pins that, so the suite stays reusable
unchanged by future adapters.
"""
from .report import CaseResult, Outcome, SuiteReport, format_report, make_report  # noqa: F401
from .runtime_suite import RuntimeFixture, run_runtime_suite  # noqa: F401
from .prompt_suite import run_prompt_suite  # noqa: F401
