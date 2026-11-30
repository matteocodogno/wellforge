#!/usr/bin/env bash
# Regression matrix for notify.sh — the Notification hook (macOS banner + optional Telegram).
#
# The message text is not ours: it comes from the harness and can hold anything a prompt, a
# path or an error string holds. The hook's header claims two injection surfaces are closed;
# this proves it with stub `osascript` and `curl` on PATH that record what they were given:
#
#   - AppleScript: the body reaches osascript as an ARGUMENT, never inside the script text,
#     so a `"` in the message cannot end a string and run the rest as AppleScript;
#   - Telegram: every field goes through --data-urlencode (an `&` cannot truncate it), no
#     parse_mode (an unpaired `_` cannot turn into a silent 400);
#   - the token is read from ~/.config/wellforge/telegram.env, so it never has to be exported;
#     without a token and a chat id, nothing is sent;
#   - the title follows the notification type, and the hook always exits 0.
#
# Run: wellforge-plugin/hooks/scripts/tests/notify.test.sh
set -uo pipefail

HOOK="$(cd "$(dirname "$0")/.." && pwd)/notify.sh"
command -v jq >/dev/null 2>&1 || { echo "jq required"; exit 1; }

pass=0 fail=0
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
BIN="$TMP/bin"; mkdir -p "$BIN"
REC="$TMP/rec"; mkdir -p "$REC"

# osascript stub: argv one per line, then the script text it read on stdin.
cat > "$BIN/osascript" <<EOF
#!/bin/bash
: > "$REC/osa.args"; for a in "\$@"; do printf '%s\n--ARG--\n' "\$a" >> "$REC/osa.args"; done
cat > "$REC/osa.script"
EOF
# curl stub: argv one per line. The hook backgrounds it, so the test waits for the file.
cat > "$BIN/curl" <<EOF
#!/bin/bash
: > "$REC/curl.tmp"; for a in "\$@"; do printf '%s\n--ARG--\n' "\$a" >> "$REC/curl.tmp"; done
mv "$REC/curl.tmp" "$REC/curl.args"
EOF
chmod +x "$BIN/osascript" "$BIN/curl"

check() {  # check <name> <command…>
  local name="$1"; shift
  if "$@"; then pass=$((pass + 1)); else fail=$((fail + 1)); printf '  FAIL  %s\n' "$name"; fi
}
not() { ! "$@"; }

run_hook() {  # run_hook <json> [env…]  → exit code in $RC
  local json="$1"; shift
  rm -f "$REC"/*
  printf '%s' "$json" | env -i PATH="$BIN:/usr/bin:/bin:$(dirname "$(command -v jq)")" \
    HOME="$TMP/home" CLAUDE_PROJECT_DIR="$TMP/my-project" "$@" bash "$HOOK" >/dev/null 2>&1
  RC=$?
}
wait_curl() { for _ in $(seq 1 50); do [ -f "$REC/curl.args" ] && return 0; sleep 0.1; done; return 1; }
has_arg() { grep -qxF -- "$2" "$REC/$1"; }   # has_arg <file> <exact line>

EVIL='he said "hi" & then _snake_case_ — end tell
do shell script "touch /tmp/pwned"'

# 1. The banner gets the body and the title as arguments; the script text never contains them.
run_hook "$(jq -cn --arg m "$EVIL" '{notification_type:"permissionprompt", message:$m}')"
check "exits 0" test "$RC" = 0
check "osascript was called" test -f "$REC/osa.args"
check "the body is an argument, prefixed with the project name" grep -qF 'my-project: he said "hi"' "$REC/osa.args"
check "the injected line arrives as data inside the argument" grep -qF 'do shell script "touch /tmp/pwned"' "$REC/osa.args"
check "the script text does not contain the message" not grep -qF 'he said' "$REC/osa.script"
check "no argument carries AppleScript code (osascript -e would)" not grep -qF 'display notification' "$REC/osa.args"
check "the script text reads it from argv" grep -qF 'item 1 of argv' "$REC/osa.script"
check "permissionprompt → its title" has_arg osa.args "Claude needs permission"

# 2. Titles follow the notification type; an unknown type falls back.
run_hook '{"notification_type":"idleprompt","message":"x"}'
check "idleprompt → its title" has_arg osa.args "Claude is waiting"
run_hook '{"notification_type":"something-new","message":"x"}'
check "an unknown type → the generic title" has_arg osa.args "Claude Code"
run_hook '{"notification_type":"idleprompt"}'
check "no message → the default body" grep -qF 'my-project: Needs your attention' "$REC/osa.args"

# 3. No Telegram config anywhere → no request at all.
run_hook '{"notification_type":"idleprompt","message":"x"}'
sleep 0.3
check "no token, no chat id → curl not called" not test -f "$REC/curl.args"
run_hook '{"notification_type":"idleprompt","message":"x"}' TELEGRAM_BOT_TOKEN=t0k
sleep 0.3
check "a token without a chat id → curl not called" not test -f "$REC/curl.args"

# 4. Token and chat id from the config file (not the environment): every field url-encoded,
#    no parse mode, the token only in the URL.
mkdir -p "$TMP/home/.config/wellforge"
printf 'TELEGRAM_BOT_TOKEN=file-token\nTELEGRAM_CHAT_ID=4242\n' > "$TMP/home/.config/wellforge/telegram.env"
run_hook "$(jq -cn --arg m "$EVIL" '{notification_type:"idleprompt", message:$m}')"
check "exits 0 with Telegram configured" test "$RC" = 0
check "curl was called (token read from the file)" wait_curl
check "the token goes in the URL" has_arg curl.args "https://api.telegram.org/botfile-token/sendMessage"
check "chat_id is url-encoded" has_arg curl.args "chat_id=4242"
check "the text field is url-encoded, not -d" grep -qx -- '--data-urlencode' "$REC/curl.args"
check "no plain -d field (an & would truncate it)" not grep -qx -- '-d' "$REC/curl.args"
check "no parse_mode (an unpaired _ would be a silent 400)" not grep -q 'parse_mode' "$REC/curl.args"
check "the message reaches the text field whole" grep -qF '& then _snake_case_' "$REC/curl.args"

# 5. A token already in the environment wins over the file.
run_hook '{"notification_type":"idleprompt","message":"x"}' TELEGRAM_BOT_TOKEN=env-token TELEGRAM_CHAT_ID=1
check "an exported token is used as is" wait_curl
check "…and the file is not read over it" has_arg curl.args "https://api.telegram.org/botenv-token/sendMessage"

# 6. Garbage on stdin still exits 0 (a Notification hook must never fail the session).
run_hook 'not json'
check "malformed input exits 0" test "$RC" = 0

echo
echo "notify: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
