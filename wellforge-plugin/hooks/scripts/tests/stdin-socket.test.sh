#!/usr/bin/env bash
# The guards read their payload from fd 0 however the host connected it. Node (libuv) hands a
# child its piped stdin as a SOCKET, and on Linux a socket cannot be re-opened through
# /dev/stdin (ENXIO): a hook that read `$(</dev/stdin)` got an empty payload there and degraded
# every call (found by the security review of specs/20261203-guard-followups). This suite feeds
# each hook through a real socketpair, as the host does, and checks the decision is the normal
# rule's — not "payload could not be read". It matters on Linux (the CI runner); macOS can
# re-open a socket, so there it passes either way.
#
# Run: wellforge-plugin/hooks/scripts/tests/stdin-socket.test.sh   (needs python3)
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
SCRIPTS="$(cd "$HERE/.." && pwd)"
command -v python3 >/dev/null 2>&1 || { echo "stdin-socket: needs python3"; exit 1; }

pass=0 fail=0
check() {  # check <name> <want rc> <got rc> <stderr>
  if [ "$2" = "$3" ] && ! printf '%s' "$4" | grep -q 'could not be read'; then
    pass=$((pass + 1)); echo "  ok    $1"
  else
    fail=$((fail + 1)); echo "  FAIL  $1 (want rc $2, got $3: $4)"
  fi
}
# via_socket <hook> <payload> -> sets RC and ERR; the payload travels over a socketpair as fd 0
via_socket() {
  local out
  out=$(python3 -I - "$1" "$2" <<'PY'
import os, socket, subprocess, sys
hook, payload = sys.argv[1], sys.argv[2].encode()
parent, child = socket.socketpair()
env = {k: v for k, v in os.environ.items()
       if k not in ("CI", "WELLFORGE_UNATTENDED", "WELLFORGE_HOST", "WELLFORGE_ALLOW_DEGRADED")}
env["WELLFORGE_UNATTENDED"] = "1"          # a degraded call would be exit 2 + "could not be read"
p = subprocess.Popen(["bash", hook], stdin=child, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
child.close()
parent.sendall(payload)
parent.shutdown(socket.SHUT_WR)
out, err = p.communicate(timeout=30)
parent.close()
print(p.returncode)
sys.stdout.write(err.decode(errors="replace").replace("\n", " "))
PY
)
  RC=${out%%$'\n'*}; ERR=${out#*$'\n'}
}

# A literal ~/ is the payload under test: it must not expand.
D='rm -rf'; E='env'
# shellcheck disable=SC2088
T='~/'
via_socket "$SCRIPTS/pre-bash-guard.sh" "{\"tool_name\":\"Bash\",\"tool_input\":{\"command\":\"$D $T\"}}"
check "pre-bash-guard over a socket: a destructive command is blocked by its rule" 2 "$RC" "$ERR"
via_socket "$SCRIPTS/pre-bash-guard.sh" '{"tool_name":"Bash","tool_input":{"command":"ls -la"}}'
check "pre-bash-guard over a socket: a benign command passes" 0 "$RC" "$ERR"
via_socket "$SCRIPTS/pre-file-guard.sh" "{\"tool_name\":\"Read\",\"tool_input\":{\"file_path\":\"backend/.$E\"}}"
check "pre-file-guard over a socket: a secret file is blocked by its rule" 2 "$RC" "$ERR"
via_socket "$SCRIPTS/pre-file-guard.sh" '{"tool_name":"Read","tool_input":{"file_path":"src/a.ts"}}'
check "pre-file-guard over a socket: an ordinary file passes" 0 "$RC" "$ERR"
via_socket "$SCRIPTS/post-spec-guard.sh" '{"tool_name":"Write","tool_input":{"file_path":"src/a.ts"}}'
check "post-spec-guard over a socket: an ordinary edit passes" 0 "$RC" "$ERR"

echo
echo "stdin-socket: $pass passed, $fail failed"
[ "$fail" = 0 ]
