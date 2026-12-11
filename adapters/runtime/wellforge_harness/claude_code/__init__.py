"""The Claude Code execution adapter (contract 0.2, worker-launched; WF-009 T9).

`adapter.py` plans and decodes `claude -p` attempts and never touches a process; `prompts.py`
builds the native-execute and native-review prompts; `probe.py` is the bounded, prompt-free
`claude auth status` readiness probe, the only code here that starts a process.
"""

from .adapter import ClaudeCodeExecutionAdapter, truncation  # noqa: F401
