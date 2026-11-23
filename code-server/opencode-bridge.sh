#!/bin/sh

# Keep the bridge opencode server on 0.0.0.0:4096. The stop-flag file lets
# `just code-server opencode-update` replace the binary without a respawn race.

FLAG=/tmp/opencode-bridge.stop

eval "$(fixuid -q)"

while :; do
    if [ -f "$FLAG" ]; then
        sleep 2
        continue
    fi
    /home/coder/.opencode/bin/opencode serve --hostname 0.0.0.0 --port 4096 >>/tmp/opencode-bridge.log 2>&1
    sleep 1
done
