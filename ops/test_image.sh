#!/bin/bash
set -euo pipefail
tmp=$(mktemp -d)
trap 'docker rm -f ssh-test >/dev/null 2>&1 || true; rm -rf "$tmp"' EXIT
ssh-keygen -q -t ed25519 -N '' -f "$tmp/key"
docker run -d --name ssh-test -e PUBLIC_KEY="$(cat "$tmp/key.pub")" -p 127.0.0.1::22 lumine:test ssh-test
port=$(docker port ssh-test 22/tcp | cut -d: -f2)
for i in {1..15}; do
    if ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="$tmp/hosts" -i "$tmp/key" -p "$port" root@127.0.0.1 /usr/sbin/sshd -T -f /run/sshd_config >"$tmp/config"; then
        grep -qx 'authenticationmethods publickey' "$tmp/config"
        grep -qx 'passwordauthentication no' "$tmp/config"
        grep -qx 'permitopen 127.0.0.1:8000' "$tmp/config"
        exit 0
    fi
    sleep 1
done
docker logs ssh-test
exit 1
