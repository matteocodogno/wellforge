"""forgesched - the WF-009 headless runner and minimal scheduler (specs/20261211-headless-runner).

Standard library only, like `forgerun` (the WF-007 store it writes) and `forgeworker` (the WF-008A
worker lifecycle it drives). Modules:

* `request`  - the `wellforge-run-request/1` schema, roles, the submit pipeline and approval decisions;
* `config`   - `runner.json` and `operators.json` from the owner-only state directory;
* `dispatch` - a compiled plan to tasks, edges and specs, with the executability check;
* `gateway`  - the local `AF_UNIX` gateway (peer uid from the kernel, a closed command set);
* `policy`   - pure scheduling functions (ready set, footprint overlap, completion edges, retry stub);
* `scheduler`- ownership of a state directory and the dispatch tick.

Trust statement (plan §5): the gateway authenticates the caller's uid; every process running as an
operator uid, including host-backend workers, can connect; protected separation requires WF-008B.
"""

TRUST_STATEMENT = ("the gateway authenticates the caller's uid; every process running as an operator uid, "
                   "including host-backend workers, can connect; protected separation requires WF-008B")


class SchedError(Exception):
    """A refusal with a stable `code` and structured `detail` (never a secret)."""

    def __init__(self, code, message, detail=None):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message
        self.detail = dict(detail) if detail else {}

    def to_reply(self):
        return {"ok": False, "error": self.code, "detail": dict(self.detail, message=self.message)}


__all__ = ["SchedError", "TRUST_STATEMENT"]
