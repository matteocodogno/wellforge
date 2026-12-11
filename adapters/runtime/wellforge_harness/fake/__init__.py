"""The fake runtime adapter: a deterministic, offline test double (AC-3.1..3.3).

Never offered to users and never shipped into generated output: its declaration says
`test_double: true`.
"""

from .adapter import FakeAdapter  # noqa: E402,F401
from .exec_adapter import FakeExecutionAdapter  # noqa: E402,F401  (contract 0.2, worker-launched)
