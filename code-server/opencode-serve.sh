#!/bin/sh

BIN=/home/coder/.opencode/bin/opencode
LOG=/tmp/opencode-serve.log
URL=http://127.0.0.1:4096

eval "$(fixuid -q)"

idle() {
  body=$(curl -fsS -u "opencode:$OPENCODE_SERVER_PASSWORD" "$URL/api/session/active" 2>/dev/null) || return 1
  printf '%s' "$body" | jq -e '.data == {}' >/dev/null 2>&1
}

upgrade() {
  before=$("$BIN" --version)
  "$BIN" upgrade >>"$LOG" 2>&1 || return
  after=$("$BIN" --version)
  [ "$after" != "$before" ] || return
  echo "$(date -u +%FT%TZ) opencode-serve: $before -> $after, waiting for an idle server" >>"$LOG"
  while ! idle; do
    sleep 60
  done
  echo "$(date -u +%FT%TZ) opencode-serve: restarting server on $after" >>"$LOG"
  pkill -TERM -f "opencode serve"
}

(while :; do upgrade; sleep 24h; done) &

# dumb-init delivers SIGTERM to the whole process group, so serve already has it; this only keeps the script alive until it has shut down.
trap 'stopping=1' TERM

while :; do
  "$BIN" serve --hostname 0.0.0.0 --port 4096 >>"$LOG" 2>&1
  [ "$stopping" = 1 ] && exit 0
  sleep 1
done
