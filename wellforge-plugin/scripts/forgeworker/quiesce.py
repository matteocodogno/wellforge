"""Quiescence (WF-008 T7): plan §8.6 (settlement of operations), §8.7 (barriers and tombstone retention),
§8.8 (quarantine). Standard library only (the store is reached through callables the caller injects).

A verifier that holds the seal of an attempt calls `Quiescer.settle(snapshot)`. For every non-terminal
obligation of the attempt it decides what the daemon holds and, where the plan allows it, makes the world
quiet: it removes by id, creates a *tombstone* with the same name, or contains a volume. The answer is a
`Settlement` per obligation: a **finding** (`present`, `removed`, `never_sent`, `tombstone_established`,
`contained`, `absent_after_barrier`, `inconclusive`) and never a state. The store maps findings to states
(WF-007 `obligations.observe`, plan §7.4); the inspector (inspector.py) is the registered caller.

What this module never does:

* conclude `never_created` (or `never_sent`) from a timeout, a disconnect, a missing object, a clock or an
  elapsed time (plan §8.5): `never_sent` needs a journal that carries the seal anchor and no corrupt line
  and no `may_execute` for the create; `tombstone_established` needs an observed tombstone;
  `absent_after_barrier` needs a proven barrier;
* act on an object whose labels are not exactly the obligation's (`wf.nonce`, `wf.run`, `wf.attempt`): a
  look-alike (same name, same nonce under another run, no labels) is `ownership_mismatch`, left alone;
* remove by name (volumes excepted, which Docker addresses by name only) or without journaling
  `may_execute` first (every mutation is a `Fence.guarded_call` of the verifier);
* trust a 404 from a daemon that is not provably the recorded one: continuity is re-checked after the read.

Host process groups (`host_process_group` obligations, T13a) are settled by `settle_host_group` from process identity, never
from absence alone: `removed` needs the recorded boot session changed (a barrier) or, on the same boot, the leader's
(pid, start time) gone AND every recorded (pid, start time) pair gone AND (Linux) no process left in the leader's session. A
macOS remainder cannot be scanned, so it is `inconclusive`: the obligation is `unknown` and blocks release (plan §3, §8.4).

Interfaces it relies on (T5/T6, unchanged): `Fence` (verifier role, sealed: `guarded_call`, `read_journal`,
the journal event writer used for `adopted` and `barrier.canary`), `Runtime` (`meta`, `current_epoch`,
`rotate_epoch`, `canary_state`, `require_continuity`) and the `LABEL_*` scheme.
"""
from __future__ import annotations

import dataclasses
import hashlib
import os
import re
import select
import signal
import sys
import time

from . import dockerapi, fs, procid
from .errors import WorkerError
from .fence import FenceViolation, parse_journal
from .runtime import LABEL_ATTEMPT, LABEL_NONCE, LABEL_ROLE, LABEL_RUN, LABEL_RUNTIME


def _terminal():
    """The store's terminal obligation states (`released`, `never_created`, `retired`, `unused`; plan §19 C2)."""
    from forgerun.lifecycle import OB_TERMINAL
    return OB_TERMINAL


ROLE_TOMBSTONE = "tombstone"
HARD_STOP_EXIT = 255                    # the daemon killed with SIGKILL / the VM stopped (FE E12 T5)
MAX_JOURNAL = 16 * 1024 * 1024
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_CREATE_OPS = {"container": "containers.create", "network": "networks.create", "volume": "volumes.create"}
_OBJECT_KINDS = ("container", "network", "volume")


# ── results ─────────────────────────────────────────────────────────────────────────────────────
class _Swapped(Exception):
    """The object changed identity between the check and the request: nothing was sent (private to this module)."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


@dataclasses.dataclass
class Settlement:
    """What the verifier found for one obligation. `finding` is `(name, argument)` (forgerun
    `obligations.FINDINGS`) or None (no observation: nothing to report, e.g. a quarantined volume that
    still waits for a barrier). `code` names a non-state failure (`ownership_mismatch`,
    `tombstone_not_established`, `continuity_lost`, ...); `flags` are findings that are not errors
    (`tombstone_lost`, `untracked:<id>`); `actions` is the trail of Docker mutations made."""
    obligation_id: str
    row: dict
    finding: object = None
    journal_pos: object = None
    barrier_ref: object = None
    code: object = None
    reason: object = None
    actions: tuple = ()
    flags: tuple = ()


@dataclasses.dataclass(frozen=True)
class ControllerStatus:
    """The verifier's knowledge of the controller(s) that issued the attempt's requests: `dead` True only
    when every issuer is verified dead (gone, another process, or another boot AND `ctl.lock` free);
    `boot_changed` True only when EVERY issuer's recorded `node_boot_session` is not the current one
    (barrier (a), plan §8.7)."""
    dead: object = None
    boot_changed: bool = False
    detail: str = ""
    issuers: tuple = ()


@dataclasses.dataclass
class Barrier:
    proven: bool = False
    kind: object = None
    ref: object = None
    reasons: tuple = ()
    canary: object = None


class _NoHooks:
    def point(self, name):
        return None


def _inconclusive(row, reason, code=None, **kw):
    return Settlement(row["obligation_id"], row, ("inconclusive", reason), code=code or reason, reason=reason, **kw)



# ═══ host process groups (plan §3, §7.2, §8.4, §8.10; AC-7.2) ═══════════════════════════════════════
HOST_KIND = "host_process_group"
_HOST_ID = "hpg1"
_SIGKILL = signal.SIGKILL


def host_group_id(ident):
    """The object id recorded through the `created` finding: the leader's boot session, pid and start time (a pid alone proves nothing)."""
    return "%s/%s/%d/%s" % (_HOST_ID, ident.boot_session, ident.pid, ident.start_time)


def parse_host_group_id(oid):
    """The leader `ProcessIdentity` (its own process group) of a recorded id, or None for anything that is not exactly `host_group_id`'s."""
    if not isinstance(oid, str):
        return None
    parts = oid.split("/")
    if len(parts) != 4 or parts[0] != _HOST_ID or not parts[1] or not parts[3] or not parts[2].isdigit() or int(parts[2]) <= 1:
        return None
    return procid.ProcessIdentity(int(parts[2]), parts[3], parts[1], int(parts[2]))


def _pidfd_exited(fd):
    """True once the process behind a pidfd has terminated. `poll`, not `procid`'s `select`: a verifier holding more than 1024
    descriptors would fail `select` with `ValueError` (FD_SETSIZE) on a perfectly good pidfd."""
    p = select.poll()
    p.register(fd, select.POLLIN)
    return bool(p.poll(0))


class HostSignalOps(procid.SignalOps):
    """`procid.SignalOps` with the descriptor-number-safe liveness poll: what the verifier signals a host group with by default."""
    pidfd_exited = staticmethod(_pidfd_exited)


class HostEvidence:
    """What a settler may know about one host worker, injected so a test can model any world. `reader` the `procid` reader;
    `session_members(sid)` the pids of a session (None where the platform cannot list one: Linux only); `platform`
    (`sys.platform`); `tree()` the durable tree record of the attempt (`cancel.CancelLedger.tree`: name, leader identity, the
    (pid, start time) pairs) or None; `live` name -> `ProcessIdentity` of a leader this very controller started; `signal_ops` /
    `sleeper` for the verifier's one group signal."""

    def __init__(self, *, reader=None, session_members=None, platform=None, tree=None, live=None, signal_ops=None, sleeper=None, polls=40):
        self.platform = sys.platform if platform is None else platform
        self.reader = reader
        if session_members is None and self.platform.startswith("linux"):
            from .cancel import _linux_session_members
            session_members = _linux_session_members
        self.session_members = session_members
        self.tree, self.live = tree, live if live is not None else {}
        self.signal_ops, self.sleeper, self.polls = signal_ops if signal_ops is not None else HostSignalOps, sleeper or time.sleep, polls

    def recorded(self, row):
        """The tree record of THIS obligation's worker, or None (a record of another worker is not evidence about this one)."""
        rec = self.tree() if self.tree is not None else None
        return rec if isinstance(rec, dict) and rec.get("name") == row["name"] else None

    def leader_of(self, row):
        """The leader identity the launch recorded for this obligation (in memory, else the durable record), or None."""
        ident = self.live.get(row["name"])
        if ident is not None:
            return ident
        rec = self.recorded(row)
        if rec is None:
            return None
        try:
            return procid.ProcessIdentity.from_dict(rec["leader"])
        except (KeyError, ValueError):
            return None

    def pairs(self, row):
        rec = self.recorded(row)
        out = []
        for p in (rec or {}).get("pairs") or ():
            if isinstance(p, (list, tuple)) and len(p) == 2 and isinstance(p[0], int) and isinstance(p[1], str):
                out.append((p[0], p[1]))
        return out


def host_group_verdict(ident, pairs, ev):
    """`(state, reason, members)`: `gone` only on proof, `alive`, or `unverifiable` (never a guess). A changed boot session is a
    barrier (every process of that boot is dead). On the same boot the leader is gone when its pid is free or now another process
    (a reused pid is NOT the leader: a different start time); then every recorded pair must be gone (same pid AND start time =
    alive; a reused pid is not) and, where the platform can list a session, no process may be left in the leader's session."""
    reader = ev.reader if ev.reader is not None else procid.default_reader()
    try:
        state = procid.check_identity(ident, reader)
    except WorkerError:
        return "unverifiable", "identity_unverifiable", []
    if state == "other_boot":
        return "gone", "other_boot", []
    if state == "match":
        return "alive", "leader_alive", [ident.pid]
    alive = []
    for pid, start in pairs or ():
        if pid == ident.pid:
            continue                                  # the leader's pid: already judged by its identity
        try:
            if reader.start_time(pid) == start:
                alive.append(pid)
        except ProcessLookupError:
            continue
        except WorkerError:
            return "unverifiable", "identity_unverifiable", []
    if alive:
        return "alive", "member_alive", sorted(alive)
    if ev.session_members is None or not ev.platform.startswith("linux"):
        return "unverifiable", "remainder_unverified", []
    try:
        left = sorted(p for p in ev.session_members(ident.pid) if p != ident.pid)
    except OSError:
        return "unverifiable", "scan_failed", []
    if left:
        return "alive", "session_member_alive", left
    return "gone", state, []


def settle_host_group(row, ev, *, may_signal=False):
    """One `host_process_group` obligation -> a `Settlement` (finding `created` / `present` / `removed` / `inconclusive`, never
    `never_sent` / `never_created`: the absence of a record proves nothing about a process). `may_signal` is the verifier's:
    a live leader's group is signalled once (SIGKILL, identity-verified `killpg`) and judged again; a controller never signals
    here (its `Canceller` does)."""
    oid = row["object_id"]
    ident = parse_host_group_id(oid) if oid else None
    if oid and ident is None:
        return _inconclusive(row, "bad_object_id", "ownership_mismatch")
    if ident is None:
        leader = ev.leader_of(row)
        if leader is None:
            return _inconclusive(row, "identity_unrecorded", "unverifiable")
        return Settlement(row["obligation_id"], row, ("created", host_group_id(leader)))
    pairs = ev.pairs(row)
    state, reason, members = host_group_verdict(ident, pairs, ev)
    if state == "alive" and reason == "leader_alive" and may_signal:
        try:
            res = procid.signal_group_verified(ident, _SIGKILL, ev.reader, ops=ev.signal_ops)
        except (OSError, ValueError, WorkerError) as e:           # a signal that could not be sent concludes nothing
            return _inconclusive(row, "signal_failed", "termination_unverified", flags=("signal:%s" % type(e).__name__,))
        for _ in range(ev.polls):
            state, reason, members = host_group_verdict(ident, pairs, ev)
            if reason != "leader_alive":
                break
            ev.sleeper(0.05)
        if reason == "leader_alive":
            return _inconclusive(row, "leader_alive_after_signal", "termination_unverified", flags=("signal:%s" % res.reason,))
    if state == "gone":
        return Settlement(row["obligation_id"], row, ("removed", oid))
    if state == "alive" and reason == "leader_alive":
        return Settlement(row["obligation_id"], row, ("present", oid))
    flags = ("members:" + ",".join(str(m) for m in members),) if members else ()
    if state == "alive":
        return _inconclusive(row, "member_alive", "termination_unverified", flags=flags)
    return _inconclusive(row, reason, "termination_unverified")


# ── the attempt journal (read-only) ─────────────────────────────────────────────────────────────
def read_attempt_journal(runs_root, run_id, attempt_id, *, owners=None, allow_sticky=False):
    """Every line of `<runs>/<run>/<attempt>/ops.journal` (corrupt ones as `{"ev": "corrupt"}`); `[]` when
    the attempt has no directory or no journal. Read-only: it creates nothing (a `Fence` would)."""
    path = os.path.join(runs_root, run_id, attempt_id)
    try:
        dfd = fs.open_dir_chain(path, private_leaf=True, owners=owners, allow_sticky=allow_sticky)
    except WorkerError as e:
        if e.detail.get("reason") == "missing":
            return []
        raise
    try:
        try:
            return parse_journal(fs.read_file_at(dfd, "ops.journal", MAX_JOURNAL, owners=owners))
        except WorkerError as e:
            if e.detail.get("reason") == "missing":
                return []
            raise
    finally:
        os.close(dfd)


def read_seal_file(runs_root, run_id, attempt_id, *, owners=None, allow_sticky=False):
    """The attempt's seal file as a dict (None when there is none). Read-only."""
    import json
    path = os.path.join(runs_root, run_id, attempt_id)
    try:
        dfd = fs.open_dir_chain(path, private_leaf=True, owners=owners, allow_sticky=allow_sticky)
    except WorkerError as e:
        if e.detail.get("reason") == "missing":
            return None
        raise
    try:
        try:
            return json.loads(fs.read_file_at(dfd, "seal", 4096, owners=owners, max_nlink=2).decode("utf-8"))
        except WorkerError as e:
            if e.detail.get("reason") == "missing":
                return None
            raise
        except (ValueError, UnicodeDecodeError):
            return {"seal_id": None}
    finally:
        os.close(dfd)


@dataclasses.dataclass(frozen=True)
class CreateRecord:
    """What the journal says about the one create request of an obligation."""
    sent: bool = False
    outcome: object = None            # "ok" (2xx) | "error" | "unknown" | None (no outcome line: a crash)
    pos: object = None                # index of the `may_execute` line
    outcome_pos: object = None        # index of the outcome line
    object_id: object = None          # an id the journal names for this obligation (adoption, a removal)


def create_record(entries, ob):
    """The `may_execute` of the obligation's create (matched by op, name and nonce), its outcome (the line
    of the same hold and op), and any object id the journal names for (name, nonce): an `adopted` line, a
    later `may_execute` of the controller or a verifier removal, or an `object_id` on the outcome line."""
    op = _CREATE_OPS.get(ob["kind"])
    pos = None
    for i, e in enumerate(entries):
        if e.get("ev") == "may_execute" and e.get("op") == op and e.get("name") == ob["name"] \
                and e.get("nonce") == ob["nonce"]:
            pos = i
    object_id = None
    for e in entries:
        if e.get("ev") in ("adopted", "may_execute") and e.get("name") == ob["name"] \
                and e.get("nonce") == ob["nonce"] and _plausible_id(ob["kind"], e.get("object_id")):
            object_id = e["object_id"]
    if pos is None:
        return CreateRecord(False, None, None, None, object_id)
    outcome, outcome_pos = None, None
    for j in range(pos + 1, len(entries)):
        e = entries[j]
        if e.get("ev") == "outcome" and e.get("op") == op and e.get("hold") == entries[pos].get("hold"):
            outcome, outcome_pos = e.get("outcome"), j
            if _plausible_id(ob["kind"], e.get("object_id")):
                object_id = e["object_id"]
            break
    return CreateRecord(True, outcome if outcome in ("ok", "error", "unknown") else None, pos, outcome_pos, object_id)


def _plausible_id(kind, value):
    if not isinstance(value, str):
        return False
    return bool(_HEX64.match(value)) if kind in ("container", "network") else "@" in value


def never_sent_provable(entries, seal_id):
    """The journal proves a create was never sent only when it is whole (no corrupt line) and anchored by
    the seal's own line (`seal.written` of this seal id, journaled under the lock by the verifier that
    wrote the seal): a controller's `may_execute` is written under the lock BEFORE the seal can exist, so
    none before the anchor and none after the seal (the fence refuses it) means none."""
    if any(e.get("ev") == "corrupt" for e in entries):
        return False
    return any(e.get("ev") == "seal.written" and e.get("seal_id") == seal_id for e in entries)


# ── object identity and nonce adoption ──────────────────────────────────────────────────────────
def volume_object_id(vol):
    """A volume's object id: its name and `CreatedAt` as recorded at post-create verification (plan §7.1)."""
    return "%s@%s" % (vol.get("Name"), vol.get("CreatedAt"))


def _labels_of(kind, info):
    if kind == "container":
        return (info.get("Config") or {}).get("Labels") or info.get("Labels") or {}
    return info.get("Labels") or {}


def _ours(labels, ob):
    """The obligation's own object: nonce, run and attempt labels all equal (never name alone)."""
    return (isinstance(labels, dict) and labels.get(LABEL_NONCE) == ob["nonce"] and labels.get(LABEL_RUN) == ob["run_id"]
            and labels.get(LABEL_ATTEMPT) == ob["attempt_id"])


def _is_tombstone_of(labels, tomb):
    return _ours(labels, tomb) and labels.get(LABEL_ROLE) == ROLE_TOMBSTONE


@dataclasses.dataclass(frozen=True)
class Adoption:
    state: str                        # "one" | "none" | "mismatch" | "unreadable"
    object_id: object = None
    detail: object = None


def adopt(client, ob, *, by_name=True, kind=None):
    """Nonce adoption (plan §8.6) on the recorded daemon: list by label (volume: inspect by name). Exactly
    one object with the obligation's nonce, run and attempt labels -> `one`; none -> `none` (no
    conclusion: the tombstone path or quarantine); more than one, or a name match / nonce match whose
    labels are not ours -> `mismatch` (nothing is touched); a list that cannot be read in full
    (oversize, truncated, unparsable, a daemon error) -> `unreadable`, never `none`."""
    kind = kind or ob["kind"]
    try:
        if kind == "volume":
            try:
                vol = client.volume_inspect(ob["name"])
            except dockerapi.DockerApiError as e:
                if e.status == 404:
                    return Adoption("none")
                return Adoption("unreadable", detail="status_%s" % e.status)
            if _ours(vol.get("Labels") or {}, ob) and vol.get("Name") == ob["name"]:
                return Adoption("one", volume_object_id(vol))
            return Adoption("mismatch", detail="name_taken")
        cands = {}
        want = {"label": ["%s=%s" % (LABEL_NONCE, ob["nonce"])]}
        if kind == "container":
            rows = list(client.container_list(all=True, filters=want))
            if by_name:
                rows += [r for r in client.container_list(all=True, filters={"name": [ob["name"]]})
                         if "/" + ob["name"] in (r.get("Names") or [])]
        else:
            rows = list(client.network_list(filters=want))
            if by_name:
                rows += [r for r in client.network_list(filters={"name": [ob["name"]]}) if r.get("Name") == ob["name"]]
        for r in rows:
            cands[r["Id"]] = r
    except (WorkerError, dockerapi.DockerApiError, OSError, KeyError, TypeError) as e:
        return Adoption("unreadable", detail=getattr(e, "code", type(e).__name__))
    tn = tombstone_nonce(ob)
    ours = [i for i, r in cands.items() if _ours(r.get("Labels") or {}, ob)]
    # the obligation's OWN tombstone (same name, role tombstone, its own nonce) is neither ours nor foreign
    mine = [i for i, r in cands.items() if i not in ours and (r.get("Labels") or {}).get(LABEL_ROLE) == ROLE_TOMBSTONE
            and (r.get("Labels") or {}).get(LABEL_NONCE) == tn and (r.get("Labels") or {}).get(LABEL_RUN) == ob["run_id"]
            and (r.get("Labels") or {}).get(LABEL_ATTEMPT) == ob["attempt_id"]]
    others = [i for i in cands if i not in ours and i not in mine]
    if len(ours) == 1 and not others:
        return Adoption("one", ours[0])
    if ours or others:
        return Adoption("mismatch", detail="ours=%d others=%d" % (len(ours), len(others)))
    return Adoption("none")


# ═══ the quiescer ═════════════════════════════════════════════════════════════════════════════════
class Quiescer:
    """Settles the obligations of ONE sealed attempt on ONE runtime for one verifier.

    `runtime` the T6 `Runtime` (ledger, continuity, canaries); `client` a negotiated `DockerClient` built with
    `fence.hooks()` (its mutations are journaled and fenced; its reads are free); `fence` the verifier's
    sealed `Fence` (None = read-only use: `inspect`); `journal()` the attempt's journal lines; `seal_id`
    the seal this verifier holds; `image` the pinned local image id tombstone containers are created from;
    `tombstone_opener(row, nonce) -> row` opens the tombstone obligation (a store write, outside any SQLite
    transaction: the caller owns the thread and the connection); `controller_status()` the verifier's proof
    about the controller(s) (reconcile wires it to `Fence.terminate_controller`); `hooks.point(name)` named
    crash/jump points (tests); `deadline` the verifier's D_v."""

    def __init__(self, runtime, client, *, fence=None, journal=None, seal_id=None, image=None, tombstone_opener=None,
                 controller_status=None, hooks=None, deadline=None, reader=None, host=None):
        self.runtime, self.client, self.fence = runtime, client, fence
        self.host = host
        self._journal_fn = journal
        self.seal_id = seal_id
        self.image = image
        self._open_tomb = tombstone_opener
        self._controller_status = controller_status
        self.hooks = hooks or _NoHooks()
        self.deadline = deadline
        self.reader = reader
        self.entries = []
        self.rows = {}
        self.settled = set()
        self._barrier = None
        self._cs = None

    # ── one pass ─────────────────────────────────────────────────────────────────────────────
    def settle(self, snapshot):
        """Settle every non-terminal obligation of the snapshot. Returns Settlements in commit order (a
        tombstone's own finding precedes the finding of the obligation it guards)."""
        rows = snapshot["obligations"]
        self.rows = {r["obligation_id"]: r for r in rows}
        self.entries = self._journal_fn() if self._journal_fn else []
        self.settled = {r["obligation_id"] for r in rows if r["state"] in _terminal()}
        self._barrier, self._cs = None, None
        live = [r for r in rows if r["state"] not in _terminal()]
        out = []
        for r in live:                  # a host process group is not a daemon object: no daemon continuity is asked about it
            if r["kind"] == HOST_KIND:
                out.extend(self._guard(r, self._settle_host))
        try:
            self._continuity()
        except WorkerError as e:
            reasons = ",".join(e.detail.get("reasons") or [e.code])
            return out + [_inconclusive(r, "continuity_lost", "continuity_lost", flags=("reasons:" + reasons,))
                          for r in live if r["kind"] not in ("tombstone", HOST_KIND)]
        objects = [r for r in live if r["kind"] in ("container", "network")]
        volumes = [r for r in live if r["kind"] == "volume"]
        for r in objects:
            if self._out_of_time():
                return out
            out.extend(self._guard(r, self._settle_object))
        for r in volumes:
            if self._out_of_time():
                return out
            out.extend(self._guard(r, self._settle_volume))
        for r in live:
            if r["kind"] == "tombstone":
                if self._out_of_time():
                    return out
                out.extend(self._guard(r, self._settle_tombstone))
        return out

    def _settle_host(self, row):
        if self.host is None:
            return _inconclusive(row, "no_host_evidence", "unverifiable")
        return settle_host_group(row, self.host, may_signal=self.fence is not None)

    # ── read-only inspection (plan §7.5): no lock, no seal, no tombstone, no Docker mutation ──────
    def inspect(self, snapshot):
        """What the daemon holds for each obligation, and the barrier as the journal shows it. Only reads (a
        `Quiescer` without a fence cannot mutate)."""
        rows = snapshot["obligations"]
        self.rows = {r["obligation_id"]: r for r in rows}
        self.entries = self._journal_fn() if self._journal_fn else []
        self._barrier, self._cs = None, None
        out = []
        for r in rows:
            f = {"obligation_id": r["obligation_id"], "kind": r["kind"], "state": r["state"], "object": None,
                 "object_id": None, "flags": []}
            try:
                self._inspect_one(r, f)
            except (WorkerError, dockerapi.DockerApiError) as e:
                f["object"], f["detail"] = "unreadable", getattr(e, "code", type(e).__name__)
            out.append(f)
        live = [r for r in rows if r["state"] not in _terminal()]
        if any(r["kind"] == "tombstone" or r["state"] == "quarantined" for r in live):
            b = self.barrier()
            return {"obligations": out, "barrier": dataclasses.asdict(b)}
        return {"obligations": out, "barrier": None}

    def _inspect_one(self, r, f):
        kind, st = r["kind"], r["state"]
        if kind == "tombstone":
            if st != "held":
                return
            g = self.rows.get(r["guards"])
            gk = g["kind"] if g else "container"
            state, info = self._probe(gk, r["object_id"])
            f["object"], f["object_id"] = state, r["object_id"]
            if state == "absent":
                f["flags"].append("tombstone_lost")
                if g is not None:
                    a = adopt(self.client, g)
                    if a.state == "one":
                        f["flags"].append("untracked:%s" % a.object_id)
            elif state == "present" and not _is_tombstone_of(_labels_of(gk, info), r):
                f["object"] = "ownership_mismatch"
            return
        if kind not in _OBJECT_KINDS:
            return
        if st in _terminal():
            return
        rec = create_record(self.entries, r)
        f["create"] = {"sent": rec.sent, "outcome": rec.outcome}
        if r["object_id"]:
            state, info = self._probe(kind, r["name"] if kind == "volume" else r["object_id"])
            f["object"], f["object_id"] = state, r["object_id"]
            if state == "present" and not _ours(_labels_of(kind, info), r):
                f["object"] = "ownership_mismatch"
            return
        a = adopt(self.client, r)
        f["object"] = {"one": "present", "none": "absent", "mismatch": "ownership_mismatch", "unreadable": "unreadable"}[a.state]
        f["object_id"] = a.object_id

    # ── plumbing ─────────────────────────────────────────────────────────────────────────────
    def _out_of_time(self):
        return self.deadline is not None and self.deadline.expired()

    def _continuity(self):
        self.runtime.require_continuity(self._read_client())

    def _read_client(self):
        return self.client

    def _guard(self, row, fn):
        try:
            res = fn(row)
        except WorkerError as e:
            return [_inconclusive(row, e.code, e.code)]
        except dockerapi.DockerApiError as e:
            return [_inconclusive(row, "docker_status_%s" % e.status, "backend_unavailable")]
        except Exception as e:  # noqa: BLE001
            if type(e).__name__ != "StoreError":       # a WF-007 refusal (e.g. the tombstone could not be opened)
                raise
            return [_inconclusive(row, "store_%s" % getattr(e, "code", "error"), "tombstone_not_established")]
        return res if isinstance(res, list) else [res]

    def _journal_event(self, entry):
        """`adopted` / `barrier.canary` through the fence's public journal operation (plan §19 C3): validated, stamped
        with this attempt and process, written under `ops.lock` by the verifier that holds the seal."""
        if self.fence is None:
            raise FenceViolation("a read-only quiescer writes no journal line")
        fields = dict(entry)
        self.fence.journal_event(fields.pop("ev"), **fields)

    def _meta(self, row, object_id=None):
        return self.runtime.meta(self.client, name=row["name"], nonce=row["nonce"], object_id=object_id)

    def _mutate(self, op, row, fn, object_id=None):
        if self.fence is None:
            raise FenceViolation("a read-only quiescer cannot mutate")
        return self.fence.guarded_call(op, fn, meta=self._meta(row, object_id), role="verifier")

    # ── reading one object ───────────────────────────────────────────────────────────────────
    def _probe(self, kind, ident):
        """("present", info) | ("absent", None) | ("unreadable", detail), addressed by id (volume: name)."""
        try:
            if kind == "container":
                return "present", self.client.container_inspect(ident)
            if kind == "network":
                return "present", self.client.network_inspect(ident)
            return "present", self.client.volume_inspect(ident)
        except dockerapi.DockerApiError as e:
            return ("absent", None) if e.status == 404 else ("unreadable", "status_%s" % e.status)
        except (WorkerError, OSError) as e:
            return "unreadable", getattr(e, "code", type(e).__name__)

    # ── containers and networks ──────────────────────────────────────────────────────────────
    def _settle_object(self, row):
        if row["state"] == "held" or row["object_id"]:     # the id is recorded (held, or unknown after a lost continuity)
            return self._remove_recorded(row)
        rec = create_record(self.entries, row)
        if not rec.sent and never_sent_provable(self.entries, self.seal_id):
            self.settled.add(row["obligation_id"])
            return Settlement(row["obligation_id"], row, ("never_sent", len(self.entries)), journal_pos=len(self.entries))
        # sent (outcome unknown, error, or lost in a crash) - or a journal that cannot prove it was NOT sent (a torn
        # or corrupt line could have been this very create): nonce adoption, then the tombstone path
        a = adopt(self.client, row)
        if a.state == "unreadable":
            return _inconclusive(row, "list_unreadable", "backend_unavailable")
        if a.state == "mismatch":
            return _inconclusive(row, "ownership_mismatch", "ownership_mismatch", flags=("detail:%s" % a.detail,))
        if a.state == "one":
            self._journal_event({"ev": "adopted", "name": row["name"], "nonce": row["nonce"], "object_id": a.object_id,
                                 "obligation": row["obligation_id"]})
            if rec.outcome == "ok":              # the create concluded with a 2xx: the removal cites it
                return self._remove(row, a.object_id, journal_pos=rec.outcome_pos)
            return Settlement(row["obligation_id"], row, ("present", a.object_id))
        if rec.object_id:                      # the journal names it (an earlier verifier adopted it, or the create said)
            if rec.outcome == "ok":
                return self._remove(row, rec.object_id, journal_pos=rec.outcome_pos)
            return Settlement(row["obligation_id"], row, ("created", rec.object_id))   # held now; removed next round
        return self._tombstone_path(row)

    def _remove_recorded(self, row):
        oid = row["object_id"]
        if not isinstance(oid, str) or not _HEX64.match(oid):
            return _inconclusive(row, "bad_object_id")
        return self._remove(row, oid)

    def _remove(self, row, oid, journal_pos=None):
        """Remove by id under the fence, then verify 404 by id and the daemon's continuity."""
        kind = row["kind"]
        state, info = self._probe(kind, oid)
        if state == "unreadable":
            return _inconclusive(row, "object_unreadable", "backend_unavailable")
        actions = []
        if state == "present":
            if not _ours(_labels_of(kind, info), row):
                return _inconclusive(row, "ownership_mismatch", "ownership_mismatch")
            for attempt in (1, 2):
                if self._out_of_time():
                    return _inconclusive(row, "verifier_deadline", "timeout")
                self._remove_once(row, oid)
                actions.append("removed:%s" % oid)
                self.hooks.point("removed.before_verify")
                state, _ = self._probe(kind, oid)
                if state != "present":
                    break
            if state != "absent":
                return _inconclusive(row, "removal_unverified", actions=tuple(actions))
        self._continuity()                     # a 404 of another daemon proves nothing
        self.settled.add(row["obligation_id"])
        return Settlement(row["obligation_id"], row, ("removed", oid), journal_pos=journal_pos, actions=tuple(actions))

    def _remove_once(self, row, oid):
        kind = row["kind"]
        op, call = {"container": ("containers.remove", self.client.container_remove),
                    "network": ("networks.remove", self.client.network_remove)}[kind]
        try:
            self._mutate(op, row, lambda h: call(oid, deadline=h.deadline), oid)
        except dockerapi.DockerApiError:
            pass                               # 404 is "gone"; any other status is settled by reading
        except dockerapi.DockerTransportError:
            pass                               # an unknown outcome: the read decides

    # ── volumes (plan §8.6, §8.8): cannot be tombstoned; quarantined, never_created only after a barrier ──
    def _consumers(self):
        return [r for r in self.rows.values() if r["kind"] == "container"]

    def _consumers_unsettled(self):
        return [r for r in self._consumers() if r["obligation_id"] not in self.settled]

    def _settle_volume(self, row):
        st = row["state"]
        if st == "quarantined":
            return self._settle_quarantined(row)
        if self._consumers_unsettled():
            return _inconclusive(row, "consumers_unsettled", "termination_unverified")
        if st == "held" or row["object_id"]:
            return self._remove_volume(row, row["object_id"])
        rec = create_record(self.entries, row)
        a = adopt(self.client, row)
        if a.state == "unreadable":
            return _inconclusive(row, "volume_unreadable", "backend_unavailable")
        if a.state == "mismatch":
            return _inconclusive(row, "ownership_mismatch", "ownership_mismatch", flags=("detail:%s" % a.detail,))
        if a.state == "one":
            self._journal_event({"ev": "adopted", "name": row["name"], "nonce": row["nonce"], "object_id": a.object_id,
                                 "obligation": row["obligation_id"]})
            if rec.outcome == "ok":
                return self._remove_volume(row, a.object_id, journal_pos=rec.outcome_pos)
            return Settlement(row["obligation_id"], row, ("present", a.object_id))
        if rec.object_id:
            if rec.outcome == "ok":
                return self._remove_volume(row, rec.object_id, journal_pos=rec.outcome_pos)
            return Settlement(row["obligation_id"], row, ("created", rec.object_id))
        return Settlement(row["obligation_id"], row, ("contained", [r["obligation_id"] for r in self._consumers()]))

    def _remove_volume(self, row, oid, journal_pos=None):
        """DELETE by name (Docker addresses volumes by name only), once the volume is provably the recorded one
        and every consumer is settled; verified 404 by name."""
        name = row["name"]
        if not isinstance(oid, str) or oid.split("@", 1)[0] != name:
            return _inconclusive(row, "bad_object_id")
        state, info = self._probe("volume", name)
        if state == "unreadable":
            return _inconclusive(row, "volume_unreadable", "backend_unavailable")
        actions = []
        if state == "present":
            if not _ours(info.get("Labels") or {}, row) or volume_object_id(info) != oid:
                return _inconclusive(row, "ownership_mismatch", "ownership_mismatch")
            for attempt in (1, 2):
                if self._out_of_time():
                    return _inconclusive(row, "verifier_deadline", "timeout")
                try:
                    self._mutate("volumes.remove", row, lambda h: self._delete_volume_if_ours(name, row, oid, h), oid)
                except _Swapped as sw:
                    return _inconclusive(row, sw.reason, sw.reason)
                except dockerapi.DockerApiError:
                    pass
                except dockerapi.DockerTransportError:
                    pass
                actions.append("removed:%s" % oid)
                self.hooks.point("removed.before_verify")
                state, _ = self._probe("volume", name)
                if state != "present":
                    break
            if state != "absent":
                return _inconclusive(row, "removal_unverified", actions=tuple(actions))
        self._continuity()
        return Settlement(row["obligation_id"], row, ("removed", oid), journal_pos=journal_pos, actions=tuple(actions))

    def _delete_volume_if_ours(self, name, row, oid, hold):
        """Plan §19 / Low #13: the label check and the DELETE are two requests and Docker has no conditional delete. The
        volume is read AGAIN here - inside the guarded call, under `ops.lock`, immediately before the DELETE (so nothing
        is journaled and nothing sent when it is no longer ours). Only a swap between this read and the DELETE itself
        remains: a stated residual (plan §15), not a window as wide as the settlement."""
        state, info = self._probe("volume", name)
        if state == "unreadable":
            raise _Swapped("volume_unreadable")
        if state == "present" and (not _ours(info.get("Labels") or {}, row) or volume_object_id(info) != oid):
            raise _Swapped("ownership_mismatch")
        if state == "absent":
            raise dockerapi.DockerApiError(404, "gone before the delete")      # verified as 404 by the caller's read
        return self.client.volume_remove(name, deadline=hold.deadline)

    def _settle_quarantined(self, row):
        a = adopt(self.client, row)
        if a.state == "one":                   # a late create landed: present + removed in one observation
            return self._remove_volume(row, a.object_id)
        if a.state == "mismatch":
            return Settlement(row["obligation_id"], row, None, code="ownership_mismatch", flags=("detail:%s" % a.detail,))
        if a.state == "unreadable":
            return Settlement(row["obligation_id"], row, None, code="backend_unavailable", flags=("volume_unreadable",))
        b = self.barrier()
        if b.proven:
            return Settlement(row["obligation_id"], row, ("absent_after_barrier", b.ref), barrier_ref=b.ref)
        return Settlement(row["obligation_id"], row, None, flags=("awaiting_barrier",))

    # ── tombstone retention and release (plan §8.7) ──────────────────────────────────────────
    def _settle_tombstone(self, row):
        st = row["state"]
        guarded = self.rows.get(row["guards"])
        kind = guarded["kind"] if guarded else "container"
        if st in ("open", "unknown"):
            proof = self._unused_proof(row, guarded)
            if proof is not None:
                arg, pos = proof
                return Settlement(row["obligation_id"], row, ("tombstone_unused", arg), journal_pos=pos)
        if st == "unknown":
            a = adopt(self.client, row, by_name=False, kind=kind)
            if a.state == "one":
                return Settlement(row["obligation_id"], row, ("present", a.object_id))
            return Settlement(row["obligation_id"], row, None, flags=("tombstone_unverified",))
        if st != "held":
            return []                          # open: created together with the guarded obligation's settlement
        oid = row["object_id"]
        state, info = self._probe(kind, oid)
        flags = []
        if state == "unreadable":
            return Settlement(row["obligation_id"], row, None, code="backend_unavailable", flags=("tombstone_unreadable",))
        if state == "present" and not _is_tombstone_of(_labels_of(kind, info), row):
            return Settlement(row["obligation_id"], row, None, code="ownership_mismatch", flags=("tombstone_mismatch",))
        if state == "absent":
            flags.append("tombstone_lost")
            if guarded is not None:
                a = adopt(self.client, guarded)
                if a.state == "one":
                    flags.append("untracked:%s" % a.object_id)     # reported, never deleted
        b = self.barrier()
        if not b.proven:
            return Settlement(row["obligation_id"], row, None, flags=tuple(flags + ["awaiting_barrier"]))
        actions = []
        if state == "present":
            for attempt in (1, 2):
                if self._out_of_time():
                    return Settlement(row["obligation_id"], row, None, code="timeout", flags=tuple(flags))
                self._remove_once(dict(row, kind=kind), oid)
                actions.append("removed:%s" % oid)
                self.hooks.point("removed.before_verify")
                state, _ = self._probe(kind, oid)
                if state != "present":
                    break
            if state != "absent":
                return Settlement(row["obligation_id"], row, None, code="removal_unverified", flags=tuple(flags))
        self._continuity()
        return Settlement(row["obligation_id"], row, ("removed", oid), barrier_ref=b.ref, actions=tuple(actions),
                          flags=tuple(flags))

    # ── barriers (plan §8.7) ─────────────────────────────────────────────────────────────────
    def controller_status(self):
        if self._cs is None:
            self._cs = self._controller_status() if self._controller_status else ControllerStatus(None, False, "no_probe")
        return self._cs

    def barrier(self):
        """(a) the node rebooted (every issuing controller's boot session is gone), or (b) every issuing
        controller is verified dead AND the barrier canary - the epoch canary the verifier observed RUNNING
        after verifying the controller dead, journaled `barrier.canary` - is observed exited with 255 (a hard
        daemon stop). A canary current when the request was sent, one that exited before the verifier looked,
        and any other exit code are not barriers."""
        if self._barrier is not None:
            return self._barrier
        cs = self.controller_status()
        rid = self.runtime.runtime_id
        if cs.boot_changed:
            self._barrier = Barrier(True, "node_reboot", "node_reboot:%s" % (cs.detail or "boot"), ())
        elif cs.dead is not True:
            self._barrier = Barrier(False, reasons=("controller_alive" if cs.dead is False else "controller_unverified",))
        else:
            recorded = [e["canary"] for e in self.entries if e.get("ev") == "barrier.canary" and e.get("runtime") == rid
                        and isinstance(e.get("canary"), str)]
            running, hit = None, None
            for cid in recorded:
                try:
                    st = self.runtime.canary_state(self.client, cid)
                except (WorkerError, ValueError):
                    continue
                if st.exists and st.running:
                    running = cid
                elif st.exists and st.exit_code == HARD_STOP_EXIT:
                    hit = cid
            if hit is not None:
                self._barrier = Barrier(True, "canary_exit_255", "canary:%s:%d" % (hit, HARD_STOP_EXIT), ())
            else:
                if running is None and self.fence is not None:
                    running = self._record_barrier_canary(cs)
                self._barrier = Barrier(False, reasons=("awaiting_canary_exit_255",), canary=running)
        return self._barrier

    def _record_barrier_canary(self, cs):
        """The controller is verified dead (now): the epoch canary running NOW is the barrier canary; with none
        running the verifier starts a fresh epoch canary under `rt.lock` and that is it."""
        try:
            cur = self.runtime.current_epoch(self.client)
            if cur is None:
                cur = self.runtime.rotate_epoch()
        except WorkerError:
            return None
        self._journal_event({"ev": "barrier.canary", "canary": cur, "runtime": self.runtime.runtime_id,
                             "daemon": self.runtime.daemon_id, "controller": cs.detail, "after_controller_dead": True})
        return cur

    # ── tombstones (plan §8.6) ───────────────────────────────────────────────────────────────
    def _tomb_for(self, row):
        for r in self.rows.values():
            if r["kind"] == "tombstone" and r["guards"] == row["obligation_id"]:
                return r
        return None

    def _tombstone_path(self, row):
        """Unknown or error, nothing found: open a tombstone obligation (a store write) and create a tombstone
        with the SAME name. 201: the original can never be created while it exists. 409: the existing
        object decides by its labels (an earlier tombstone of ours, the original, or foreign)."""
        tomb = self._tomb_for(row)
        if tomb is not None and tomb["state"] == "unused":
            return _inconclusive(row, "tombstone_unused_recorded", "tombstone_not_established")   # unreachable by the store's rules
        if tomb is not None and tomb["state"] in ("held", "released"):
            return self._cite(row, tomb)
        if not self.image or self._open_tomb is None:
            return _inconclusive(row, "tombstone_not_established", "tombstone_not_established",
                                 flags=("detail:no_image_or_opener",))
        if tomb is None:
            tomb = self._open_tomb(row, tombstone_nonce(row))
            self.rows[tomb["obligation_id"]] = tomb
            self.hooks.point("tombstone.opened")
        made, ident = self._create_tombstone(row, tomb)
        if made == "original":
            # the 409 named the ORIGINAL (labels checked): record that fact next to the refusal, so the next round can
            # prove the tombstone unused from the journal alone (`_unused_proof`), then commit `present(id)` first
            self._journal_event({"ev": "adopted", "name": row["name"], "nonce": row["nonce"], "object_id": ident,
                                 "obligation": row["obligation_id"]})
            return Settlement(row["obligation_id"], row, ("present", ident), flags=("unused_tombstone:%s" % tomb["obligation_id"],))
        if made != "created" and made != "adopted":
            return _inconclusive(row, "tombstone_not_established", "tombstone_not_established",
                                 flags=("detail:%s" % ident,))
        self.hooks.point("tombstone.created")
        self.settled.add(row["obligation_id"])
        return [Settlement(tomb["obligation_id"], tomb, ("created", ident), actions=("tombstone:%s" % ident,)),
                Settlement(row["obligation_id"], row, ("tombstone_established", tomb["obligation_id"]))]

    def _unused_proof(self, tomb, guarded):
        """Plan §19 C2: `(argument, journal_pos)` of a `tombstone_unused` finding when the fence journal PROVES the
        tombstone was not acquired and cannot materialize through an outstanding operation; else None (it stays
        what it is: `open`/`unknown`, non-blocking, and `tombstone_established` / adoption / barriers remain the way
        its guarded obligation is settled). Never from the daemon's state, absence or elapsed time: only from lines
        the fence itself wrote under `ops.lock`, in a journal with no corrupt line.

        * `create_refused_name_taken`: every create of the tombstone (`may_execute` with its name and nonce) has an
          outcome line of its hold, every outcome is `error` with status 409 (a definite refusal - an `unknown` or an
          `ok` outcome keeps it open), the guarded obligation is `released` (never `held`: r2 N4) with a recorded object id, that
          object is the one the refusal named (the outcome's `conflict_id` when the daemon gave one) and the
          verifier journaled `adopted` for it after the last refusal. `journal_pos` = the last refusal's line.
        * `create_never_sent`: the guarded obligation is `never_created`/`released` and no create of the tombstone was
          ever journaled, in a journal whole and anchored by this seal (`never_sent_provable`). `journal_pos` = the anchor."""
        if guarded is None or tomb["kind"] != "tombstone" or guarded["kind"] not in ("container", "network"):
            return None
        # r2 N2: the proof is read under `ops.lock` NOW, never from the pass's earlier snapshot (another verifier's
        # hold could have appended since); only this fresh read is used.
        entries = self.entries = self.fence.read_journal_locked() if self.fence is not None else self.entries
        if any(e.get("ev") == "corrupt" for e in entries):
            return None
        op = _CREATE_OPS[guarded["kind"]]
        creates = [i for i, e in enumerate(entries) if e.get("ev") == "may_execute" and e.get("op") == op
                   and e.get("name") == tomb["name"] and e.get("nonce") == tomb["nonce"]]
        gstate, goid = guarded["state"], guarded["object_id"]
        if not creates:
            if gstate not in ("never_created", "released") or not never_sent_provable(entries, self.seal_id):
                return None
            anchor = max(i for i, e in enumerate(entries) if e.get("ev") == "seal.written" and e.get("seal_id") == self.seal_id)
            return ({"basis": "create_never_sent", "guarded": guarded["obligation_id"], "journal_pos": anchor,
                     "operations_concluded": True}, anchor)
        if gstate != "released" or not _plausible_id(guarded["kind"], goid):       # r2 N4: never while still `held`
            return None
        last = None
        for i in creates:
            hold = entries[i].get("hold")
            out = [j for j in range(i + 1, len(entries)) if entries[j].get("ev") == "outcome" and entries[j].get("op") == op
                   and entries[j].get("hold") == hold]
            if not out:
                return None                    # a create with no outcome: it may still be in flight
            o = entries[out[0]]
            if o.get("outcome") != "error" or o.get("status") != 409:
                return None
            if o.get("conflict_id") is not None and o.get("conflict_id") != goid:
                return None
            last = max(last or 0, out[0])
        if not any(e.get("ev") == "adopted" and e.get("obligation") == guarded["obligation_id"] and e.get("object_id") == goid
                   for e in entries[last:]):
            return None
        return ({"basis": "create_refused_name_taken", "guarded": guarded["obligation_id"], "journal_pos": last,
                 "operations_concluded": True, "conflicting_id": goid}, last)

    def _cite(self, row, tomb):
        """The tombstone exists in the store (`held`, or `released` by a barrier): verify it, then cite it."""
        if tomb["state"] == "held":
            state, info = self._probe(row["kind"], tomb["object_id"])
            if state == "unreadable":
                return _inconclusive(row, "tombstone_unreadable", "backend_unavailable")
            if state == "absent":
                return _inconclusive(row, "tombstone_lost", "tombstone_not_established", flags=("tombstone_lost",))
            if not _is_tombstone_of(_labels_of(row["kind"], info), tomb):
                return _inconclusive(row, "ownership_mismatch", "ownership_mismatch")
        self.settled.add(row["obligation_id"])
        return Settlement(row["obligation_id"], row, ("tombstone_established", tomb["obligation_id"]))

    def _tombstone_labels(self, tomb):
        return {LABEL_ROLE: ROLE_TOMBSTONE, LABEL_RUN: tomb["run_id"], LABEL_ATTEMPT: tomb["attempt_id"],
                LABEL_NONCE: tomb["nonce"], LABEL_RUNTIME: tomb["runtime_id"]}

    def _create_tombstone(self, row, tomb):
        """-> (made, id-or-reason): made is created | adopted | original | failed."""
        kind, name = row["kind"], row["name"]
        if kind == "container":
            try:
                self.client.image_inspect(self.image)
            except dockerapi.DockerApiError as e:
                return "failed", "image_missing" if e.status == 404 else "image_status_%s" % e.status
            except (WorkerError, OSError) as e:
                return "failed", "image_unreadable:%s" % getattr(e, "code", type(e).__name__)
        labels = self._tombstone_labels(tomb)
        self.hooks.point("tombstone.before_create")
        try:
            if kind == "container":
                cfg = {"Image": self.image, "Cmd": ["true"], "Labels": labels, "NetworkDisabled": True,
                       "HostConfig": {"NetworkMode": "none", "CapDrop": ["ALL"], "ReadonlyRootfs": True,
                                      "Privileged": False, "RestartPolicy": {"Name": "no"}}}
                tid = self._mutate("containers.create", tomb,
                                   lambda h: self.client.container_create(name, cfg, deadline=h.deadline))["Id"]
            else:
                spec = {"Name": name, "Internal": True, "CheckDuplicate": True, "Labels": labels}
                tid = self._mutate("networks.create", tomb,
                                   lambda h: self.client.network_create(spec, deadline=h.deadline))["Id"]
        except dockerapi.DockerApiError as e:
            if e.status != 409:
                return "failed", "status_%s" % e.status
            return self._read_conflict(row, tomb, e)
        except dockerapi.DockerTransportError:
            a = adopt(self.client, tomb, by_name=False, kind=kind)        # the request may have been executed: find it by ITS nonce
            if a.state == "one":
                return "adopted", a.object_id
            return "failed", "create_unknown"
        state, info = self._probe(kind, tid)
        if state != "present" or not _is_tombstone_of(_labels_of(kind, info), tomb):
            return "failed", "unverified_after_create"
        if kind == "container" and (info.get("State") or {}).get("Running"):
            return "failed", "tombstone_running"
        return "created", tid

    def _read_conflict(self, row, tomb, err):
        kind = row["kind"]
        cid = err.conflicting_id if kind == "container" else None
        if cid is None:
            try:
                if kind == "container":
                    rows = [r for r in self.client.container_list(all=True, filters={"name": [row["name"]]})
                            if "/" + row["name"] in (r.get("Names") or [])]
                else:
                    rows = [r for r in self.client.network_list(filters={"name": [row["name"]]})
                            if r.get("Name") == row["name"]]
            except (WorkerError, dockerapi.DockerApiError, OSError):
                return "failed", "conflict_unreadable"
            if len(rows) != 1:
                return "failed", "conflict_ambiguous"
            cid = rows[0]["Id"]
        state, info = self._probe(kind, cid)
        if state != "present":
            return "failed", "conflict_unreadable"
        labels = _labels_of(kind, info)
        if _is_tombstone_of(labels, tomb):
            return "adopted", cid
        if _ours(labels, row):
            return "original", cid
        return "failed", "foreign_object"


def controller_issuers(entries):
    """The distinct identities of the controllers that issued `may_execute` lines (None when one line's
    identity cannot be parsed: nothing then proves who sent what)."""
    seen = {}
    for e in entries:
        if e.get("ev") == "may_execute" and e.get("role") == "controller":
            try:
                ident = procid.ProcessIdentity.from_dict(e.get("issuer"))
            except (ValueError, TypeError, AttributeError):
                return None
            seen[(ident.pid, ident.start_time, ident.boot_session)] = ident
    return list(seen.values())


def identity_status(entries, reader=None):
    """Read-only controller status (inspection): by identity only (the lock is not probed here)."""
    issuers = controller_issuers(entries)
    if issuers is None:
        return ControllerStatus(None, False, "issuer_unparsable")
    if not issuers:
        return ControllerStatus(True, False, "no_controller_requests")
    try:
        states = [procid.check_identity(i, reader) for i in issuers]
    except WorkerError:
        return ControllerStatus(None, False, "identity_unverifiable")
    desc = tuple("%s:%s" % (i.pid, i.start_time) for i in issuers)
    if all(st == "other_boot" for st in states):
        return ControllerStatus(True, True, "boot:" + ",".join(sorted({i.boot_session for i in issuers})), desc)
    return ControllerStatus(all(st != "match" for st in states), False, ",".join(states), desc)


def tombstone_nonce(row):
    """The tombstone's own nonce: deterministic per guarded obligation, so a re-run opens the same
    obligation (`UNIQUE(guards)`) and finds its own object by label."""
    return hashlib.sha256(("wf-tombstone:%s:%s" % (row["obligation_id"], row["nonce"])).encode()).hexdigest()[:32]


