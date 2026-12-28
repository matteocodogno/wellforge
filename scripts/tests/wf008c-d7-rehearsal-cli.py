#!/usr/bin/env python3
"""WF-008C §7.35 (part b of the split rehearsal): the PINNED Claude Code CLI against a simulated provider, on the shapes
of the three round-11 fixes. No paid call, no real credential; nothing here is product code.

Operator decision 2026-12-17: the full installed-node rehearsal with the real CLI is blocked by design (the node-derived
harness image trusts only public CAs, the node passes no CA/endpoint/proxy override, a test-CA image fails its provenance
check), so the rehearsal is split. Part (a) runs the installed node with its synthetic harness (g1-guest.sh `d7rehearse`).
This part (b) runs the real CLI with the same test-only additions as claude-code-apikey-limits.test.py (the test CA in
NODE_EXTRA_CA_CERTS, private HOME/CLAUDE_CONFIG_DIR/TMPDIR) and nothing else: the adapter's own argv for the D7
configuration (20/10 turns, cap 2048, the pinned model), the bootstrap's own environment with a synthetic key, a CONNECT
proxy that admits only api.anthropic.com:443, and a scripted Messages API.

What it exercises:
  R1 the run repository has D7's shape: base -> a runner-shaped prepare commit (the spec's `base:`, as native-gate writes
     it) -> the execute delivery. Every workspace is built by WF-008A's real code (`workspace.acquire_source` and the
     provisioning helper), grafted at its input.
  R2 execute (depth 1, as on the node): the scripted model answers with PARALLEL tool calls in one response (Write
     docs/hello.txt, Read the spec), then a final answer. The CLI runs them; the file is delivered.
  R3 review: its depth is the real `Supervisor._review_depth` (base..head + 1). The scripted model asks, in one response,
     for `git diff --name-status <base> HEAD`, `git show HEAD:docs/hello.txt` and the spec; the provider then SEES the
     tool results the real CLI produced in the real provisioned workspace: the base-to-revision diff resolves.
     Negative control: the same review at depth 1 (the pre-round-11 workspace) cannot resolve the base.
  R4 fixture attribution: the real judge (`wf008c-node-run.py` judge_fixture) on the delivered revisions: met by
     provenance (execute's own diff is exactly `A docs/hello.txt`, `hi\\n`), while the old base..head diff also lists the
     runner's spec change.
  R5 turns vs requests: the real judge's `_claude_result` on the CLI's own stream counts model responses equal to the
     Messages requests the provider received, within max_turns + 1, and the CLI's `num_turns` differs from it.
  R6 the key only in x-api-key; every CONNECT to api.anthropic.com:443.

What it does NOT exercise (recorded in integration.md §7.35): the real CLI inside the node-derived harness container,
behind the real per-run relay, under the node's scheduler, A1 records and credential vault. Only a paid run does.

Linux only. Run: WF_CLAUDE_CLI=/path/to/pinned/claude python3 scripts/tests/wf008c-d7-rehearsal-cli.py
"""
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import uuid

ROOT = pathlib.Path(__file__).resolve().parents[2]
HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "wellforge-plugin" / "scripts"))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


LIM = _load("wf_d7r_limits", HERE / "claude-code-apikey-limits.test.py")
NR = _load("wf_d7r_node_run", HERE / "wf008c-node-run.py")
from forgeworker import workspace as WS  # noqa: E402
from forgesched import delivery as DL  # noqa: E402
from forgesched import supervisor as SV  # noqa: E402

check, FAILED = LIM.check, LIM.FAILED
GIT_ENV = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_NAME": "runner",
           "GIT_AUTHOR_EMAIL": "runner@example.invalid", "GIT_COMMITTER_NAME": "runner",
           "GIT_COMMITTER_EMAIL": "runner@example.invalid"}
SPEC = ("---\nid: 1\nrisk: low\nrigor: production\nprofile: native\nfootprint:\n  - docs/hello.txt\n---\n\n# Hello\n\n"
        "## Goal\n\nAdd a greeting file under docs/.\n\n- AC-1: docs/hello.txt exists and its content is hi\n")


def git(cwd, *a, check_=True):
    r = subprocess.run(["git", "-C", cwd] + list(a), capture_output=True, text=True, env=GIT_ENV)
    if check_ and r.returncode != 0:
        raise SystemExit("git %s: %s" % (" ".join(a), r.stderr[-300:]))
    return r.stdout.strip()


class ScriptedApi:
    """The interface LIM.Proxy serves (lock, requests, connects, handler()). Each Messages POST gets the next scripted
    response (a list of content blocks, several tool calls at once where scripted); then a final text."""

    def __init__(self):
        self.lock = threading.Lock()
        self.reset([])

    def reset(self, script):
        with self.lock:
            self.requests, self.connects, self.script, self.serial = [], [], list(script), 0

    def handler(self):
        api = self
        import http.server

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _record(self, raw):
                try:
                    body = json.loads(raw) if raw else {}
                except ValueError:
                    body = {}
                rec = {"t": time.monotonic(), "method": self.command, "path": self.path,
                       "headers": [(k.lower(), v) for k, v in self.headers.items()], "raw": raw,
                       "body": body if isinstance(body, dict) else {},
                       "model": body.get("model") if isinstance(body, dict) else None,
                       "max_tokens": body.get("max_tokens") if isinstance(body, dict) else None}
                with api.lock:
                    api.requests.append(rec)
                return rec

            def _json(self, obj):
                out = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(out)))
                self.send_header("connection", "close")
                self.end_headers()
                self.wfile.write(out)

            def do_GET(self):
                self._record(b"")
                self._json({})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))
                rec = self._record(raw)
                if not self.path.split("?")[0].endswith("/v1/messages"):
                    return self._json({"input_tokens": 10})
                with api.lock:
                    api.serial += 1
                    n = api.serial
                    blocks = api.script.pop(0) if api.script else [{"type": "text", "text": "done"}]
                stop = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("connection", "close")
                self.end_headers()

                def ev(name, data):
                    self.wfile.write(("event: %s\ndata: %s\n\n" % (name, json.dumps(data))).encode())
                ev("message_start", {"type": "message_start", "message": {
                    "id": "msg_d7r%05d" % n, "type": "message", "role": "assistant", "model": rec["model"] or "m",
                    "content": [], "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 5}}})
                for i, b in enumerate(blocks):
                    if b["type"] == "text":
                        ev("content_block_start", {"type": "content_block_start", "index": i,
                                                   "content_block": {"type": "text", "text": ""}})
                        ev("content_block_delta", {"type": "content_block_delta", "index": i,
                                                   "delta": {"type": "text_delta", "text": b["text"]}})
                    else:
                        ev("content_block_start", {"type": "content_block_start", "index": i, "content_block": {
                            "type": "tool_use", "id": "toolu_d7r%05d_%d" % (n, i), "name": b["name"], "input": {}}})
                        ev("content_block_delta", {"type": "content_block_delta", "index": i, "delta": {
                            "type": "input_json_delta", "partial_json": json.dumps(b["input"])}})
                    ev("content_block_stop", {"type": "content_block_stop", "index": i})
                ev("message_delta", {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                                     "usage": {"output_tokens": 5}})
                ev("message_stop", {"type": "message_stop"})
        return H


def tool_results(rec):
    """{tool_use_id: text} of the tool results a Messages request carries (what the CLI's tools produced)."""
    out = {}
    for m in rec["body"].get("messages") or []:
        if m.get("role") != "user" or not isinstance(m.get("content"), list):
            continue
        for c in m["content"]:
            if isinstance(c, dict) and c.get("type") == "tool_result":
                v = c.get("content")
                if isinstance(v, list):
                    v = "".join(x.get("text", "") for x in v if isinstance(x, dict))
                out[c.get("tool_use_id")] = str(v)
    return out


def provision(run_git, sha, depth, scratch):
    """WF-008A's real workspace provisioning, as `ContainerReplay` runs it: acquire_source (the depth-limited fetch and
    bundle) and the provisioning helper (the graft, refs/heads/wf/run). -> the workspace path."""
    os.makedirs(scratch, mode=0o700, exist_ok=True)
    source = WS.acquire_source(run_git, sha, scratch, depth=depth, allow_sticky=True)
    vol = tempfile.mkdtemp(prefix="vol-", dir=scratch)
    inp, ws = os.path.join(vol, "in"), os.path.join(vol, "ws")
    os.mkdir(inp, 0o700)
    os.mkdir(ws, 0o700)
    try:
        shutil.copyfile(source.bundle, os.path.join(inp, "base.bundle"))
        with open(os.path.join(inp, "base.sha"), "w") as f:
            f.write(source.sha + "\n")
        with open(os.path.join(inp, "declared.txt"), "w") as f:
            f.write("object_format=%s\ndepth=%s\n" % (source.object_format, source.depth))
    finally:
        source.close()
    p = subprocess.run([sys.executable, "-I", "-S", "-c", WS.helper_source(), inp, ws, shutil.which("git")],
                       capture_output=True)
    if p.returncode != 0:
        raise SystemExit("the provisioning helper exited %d: %s" % (p.returncode, p.stderr.decode()[-400:]))
    return ws


def run_cli(rig, api, proc, ws, home, script, objective):
    api.reset(script)
    key = "wf-synthetic-" + uuid.uuid4().hex
    ctx = LIM.X.LaunchContext(run_id="run-d7r", task_id=proc.split("-")[1], attempt_seq=1, procedure=proc,
                              objective=objective, acceptance=("AC-1",), workdir=ws)
    plan = rig.adapter().launch(ctx)
    rc, out, err = rig.run(plan.argv, ws, home, key)
    time.sleep(1.0)
    reqs = list(api.requests)
    return {"rc": rc, "out": out, "err": err, "reqs": reqs, "msgs": LIM.messages(reqs), "conns": list(api.connects),
            "key": key, "argv": plan.argv}


def main():
    claude = os.environ.get("WF_CLAUDE_CLI")
    if not claude or not sys.platform.startswith("linux"):
        print("FAIL WF_CLAUDE_CLI (the pinned linux binary) is required")
        sys.exit(1)
    check("the CLI is the lock's official binary (size, sha256)", (os.path.getsize(claude), LIM.sha256(claude)),
          (LIM.LOCK["binary"]["size"], LIM.LOCK["binary"]["sha256"]))
    if FAILED:
        sys.exit(1)
    tmp = tempfile.mkdtemp(prefix="wf-d7r-")
    summary = {}
    try:
        ca, tls = LIM.make_certs(tmp)
        api = ScriptedApi()
        LIM.Proxy(api, tls)
        rig = LIM.Rig(tmp, claude, ca)

        # R1: the run repository, D7's shape
        src = os.path.join(tmp, "src")
        os.makedirs(os.path.join(src, "specs", "0001-hello"))
        os.makedirs(os.path.join(src, "docs"))
        git(src, "init", "-q", "-b", "main")
        with open(os.path.join(src, "README.md"), "w") as f:
            f.write("# fixture\n")
        with open(os.path.join(src, "docs", "README.md"), "w") as f:
            f.write("# docs\n")
        with open(os.path.join(src, "specs", "0001-hello", "spec.md"), "w") as f:
            f.write(SPEC)
        git(src, "add", "-A")
        git(src, "commit", "-q", "-m", "docs: spec 0001-hello")
        B = git(src, "rev-parse", "HEAD")
        state = os.path.join(tmp, "state")
        os.makedirs(state, 0o700)
        run_git = os.path.join(state, "repo.git")
        subprocess.run(["git", "init", "-q", "--bare", run_git], check=True, env=GIT_ENV)
        os.chmod(run_git, 0o700)                       # the node's run repository is owner-only (RunRepo checks it)
        os.makedirs(os.path.join(state, "tmp"), 0o700)
        git(src, "push", "-q", run_git, "HEAD:refs/heads/wf/base")
        # the runner's prepare commit: native-gate records `base:` (quoted, `set_frontmatter_field`)
        spec_path = os.path.join(src, "specs", "0001-hello", "spec.md")
        text = open(spec_path).read().replace("profile: native\n", 'profile: native\nbase: "%s"\n' % B, 1)
        with open(spec_path, "w") as f:
            f.write(text)
        git(src, "commit", "-q", "-am", "chore(run): prepare attempt 1 [wf-run run-d7r]")
        P = git(src, "rev-parse", "HEAD")
        git(src, "push", "-q", run_git, "HEAD:refs/heads/wf/run-d7r")
        check("R1 the run repository: base -> the runner's prepare commit (spec base:)",
              git(run_git, "rev-list", "--parents", "-n", "1", P).split(), [P, B])

        # R2: execute, depth 1, parallel tool calls
        ews = provision(run_git, P, 1, os.path.join(tmp, "scratch-e"))
        _b, _r, home = rig.case_dirs()
        ex = run_cli(rig, api, "native-execute", ews, home, [
            [{"type": "text", "text": "Writing the file and reading the spec."},
             {"type": "tool_use", "name": "Write", "input": {"file_path": os.path.join(ews, "docs", "hello.txt"), "content": "hi\n"}},
             {"type": "tool_use", "name": "Read", "input": {"file_path": os.path.join(ews, "specs", "0001-hello", "spec.md")}}],
            [{"type": "text", "text": "Added docs/hello.txt."}]], "Add docs/hello.txt containing hi.")
        res = LIM.result_line(ex["out"]) or {}
        check("R2 execute: the CLI finished (result success, rc 0)", (res.get("subtype"), ex["rc"]), ("success", 0))
        tr = tool_results(ex["msgs"][1]) if len(ex["msgs"]) > 1 else {}
        check("R2 execute: both PARALLEL tool calls of the first response ran and their results came back together",
              (len(ex["msgs"]), len(tr)), (2, 2))
        with open(os.path.join(ews, "docs", "hello.txt"), "rb") as f:
            check("R2 execute: docs/hello.txt is hi\\n", f.read(), b"hi\n")
        git(ews, "add", "-A")
        git(ews, "commit", "-q", "-m", "chore(run): execute attempt 1 [wf-run run-d7r]")
        E = git(ews, "rev-parse", "HEAD")
        git(ews, "push", "-q", run_git, "HEAD:refs/heads/wf/run-d7r")
        check("R2 the execute delivery's parent is the prepare commit", git(run_git, "rev-parse", E + "^"), P)

        # R3: review at the real _review_depth; the provider sees the real tool output
        stub = types.SimpleNamespace(repo=DL.RunRepo(state, allow_sticky=True), events=[])
        att = types.SimpleNamespace(run_id="run-d7r", view={"request": {"request": {"base": B}}})
        depth = SV.Supervisor._review_depth(stub, att, E)
        check("R3 review depth (Supervisor._review_depth): base..head + 1 = 3", depth, 3)
        review_script = [
            [{"type": "tool_use", "name": "Bash", "input": {"command": "git diff --name-status %s HEAD" % B, "description": "diff"}},
             {"type": "tool_use", "name": "Bash", "input": {"command": "git show HEAD:docs/hello.txt", "description": "show"}},
             {"type": "tool_use", "name": "Read", "input": {"file_path": "SPEC"}}],
            [{"type": "text", "text": "REVIEW:\nrevision: %s\nverdict: PASS\nacs:\n- AC-1: met\nblocking: none\n" % E}]]
        objective = "Add docs/hello.txt containing hi.\n\nReview revision %s. End with a REVIEW: block naming that revision." % E
        outs = {}
        for label, d in (("review", depth), ("depth-1 control", 1)):
            rws = provision(run_git, E, d, os.path.join(tmp, "scratch-%d" % d))
            script = json.loads(json.dumps(review_script).replace('"SPEC"', json.dumps(os.path.join(rws, "specs", "0001-hello", "spec.md"))))
            _b, _r, home = rig.case_dirs()
            rv = run_cli(rig, api, "native-review", rws, home, script, objective)
            tr = tool_results(rv["msgs"][1]) if len(rv["msgs"]) > 1 else {}
            diff = tr.get("toolu_d7r00001_0", "")
            outs[label] = (rv, tr, diff)
        rv, tr, diff = outs["review"]
        check("R3 review: the three PARALLEL tool calls of one response ran (3 results in the next request)", len(tr), 3)
        check("R3 review: the provider received the real base-to-revision diff from the provisioned workspace",
              diff.strip().splitlines(), git(run_git, "diff", "--name-status", B, E).splitlines())
        check("R3 review: `git show HEAD:docs/hello.txt` is hi", tr.get("toolu_d7r00001_1", "").strip(), "hi")
        check("R3 review: the CLI finished with the REVIEW block (result success)",
              ((LIM.result_line(rv["out"]) or {}).get("subtype"), rv["rc"]), ("success", 0))
        _rv1, _tr1, diff1 = outs["depth-1 control"]
        check("R3 negative control: at depth 1 (before round 11) the same diff fails on the absent base",
              any(s in diff1 for s in ("bad object", "unknown revision", "fatal")), True)
        summary["review_diff"], summary["depth1_diff"] = diff.strip()[:200], diff1.strip()[:200]

        # R4: fixture attribution by provenance, the real judge
        facts = {"head": E, "tasks": [
            {"ref": "prepare", "attempts": [{"attempt_id": "prepare-1", "state": "succeeded", "delivery": {"input_sha": B, "output_sha": P}}]},
            {"ref": "execute", "attempts": [{"attempt_id": "execute-1", "state": "succeeded", "delivery": {"input_sha": P, "output_sha": E}}]}]}
        met, rows = NR.judge_fixture(facts, run_git, B, "docs/hello.txt", b"hi\n")
        for r, t in rows:
            print("     judge %s %s" % (r, t))
        check("R4 fixture: met by provenance (execute's own diff is exactly A docs/hello.txt, hi\\n)", met, True)
        check("R4 fixture: the old base..head criterion also lists the runner's spec change (why §7.32 said not met)",
              git(run_git, "diff", "--name-status", B, E).splitlines(), ["A\tdocs/hello.txt", "M\tspecs/0001-hello/spec.md"])

        # R5: responses vs turns, from the CLI's own stream, by the real judge parser
        for label, r in (("execute", ex), ("review", rv)):
            cr = NR._claude_result(r["out"].decode("utf-8", "replace")) or {}
            proc = "native-%s" % label
            check("R5 %s: model responses counted from the stream = Messages requests the provider received (%d)"
                  % (label, len(r["msgs"])), cr.get("api_messages"), len(r["msgs"]))
            check("R5 %s: within max_turns %d + 1" % (label, LIM.D7_TURNS[proc]),
                  isinstance(cr.get("api_messages"), int) and cr["api_messages"] <= LIM.D7_TURNS[proc] + 1, True)
            check("R5 %s: the CLI's num_turns differs from the response count (tool rounds, not requests)" % label,
                  cr.get("num_turns") != cr.get("api_messages"), True)
            summary[label] = {"api_messages": cr.get("api_messages"), "num_turns": cr.get("num_turns"),
                              "provider_messages": len(r["msgs"]), "all_requests": len(r["reqs"])}

        # R6: the key and the egress target
        for label, r in (("execute", ex), ("review", rv)):
            check("R6 %s: the key appears only in the x-api-key header" % label,
                  LIM.key_findings(r["key"], r["reqs"], r["out"], r["err"], tmp), ["header:x-api-key"])
            check("R6 %s: every CONNECT targets %s:%d" % (label, LIM.API_HOST, LIM.API_PORT),
                  sorted({(c["method"], c["target"]) for c in r["conns"]}), [("CONNECT", "%s:%d" % (LIM.API_HOST, LIM.API_PORT))])
        print("D7R-SUMMARY " + json.dumps(summary, sort_keys=True))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("wf008c-d7-rehearsal-cli: %d failed" % len(FAILED))
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
