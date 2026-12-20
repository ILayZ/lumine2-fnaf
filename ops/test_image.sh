#!/bin/bash
set -euo pipefail
tmp=$(mktemp -d)
volume=$(docker volume create)
cid=
cleanup() {
    if [[ -n $cid ]]; then docker rm -f "$cid" >/dev/null 2>&1 || true; fi
    docker volume rm "$volume" >/dev/null 2>&1 || true
    rm -rf "$tmp"
}
trap cleanup EXIT
ssh-keygen -q -t ed25519 -N '' -f "$tmp/key"
start() {
    cid=$(docker run -d -e PUBLIC_KEY="$(cat "$tmp/key.pub")" -v "$volume:/workspace" \
        -p 127.0.0.1::22 lumine:test "$@")
    port=$(docker port "$cid" 22/tcp | cut -d: -f2)
}
connect() {
    local strict=$1
    shift
    for _ in {1..15}; do
        if ssh -o BatchMode=yes -o ConnectTimeout=2 -o "StrictHostKeyChecking=$strict" \
            -o HostKeyAlias=lumine-ci -o UserKnownHostsFile="$tmp/hosts" \
            -i "$tmp/key" -p "$port" root@127.0.0.1 "$@"; then return 0; fi
        sleep 1
    done
    docker logs "$cid" >&2
    return 1
}
start ssh-test
connect accept-new /usr/sbin/sshd -T -f /run/sshd_config >"$tmp/config"
grep -qx 'authenticationmethods publickey' "$tmp/config"
grep -qx 'passwordauthentication no' "$tmp/config"
grep -qx 'kbdinteractiveauthentication no' "$tmp/config"
grep -qx 'allowtcpforwarding local' "$tmp/config"
grep -qx 'permitopen 127.0.0.1:8000' "$tmp/config"
grep -qx 'allowagentforwarding no' "$tmp/config"
grep -qx 'x11forwarding no' "$tmp/config"
docker rm -f "$cid" >/dev/null
cid=
# Recreate without a GPU. The normal worker must fail, but the same key
# must still authenticate on a new container using the same volume.
start
connect yes 'test -s /workspace/logs/sash.log'
for _ in {1..15}; do
    if docker exec "$cid" grep -q 'SASH exited (status [1-9]' /workspace/logs/sash.log; then
        connect yes true
        exit 0
    fi
    sleep 1
done
docker logs "$cid"
docker exec "$cid" tail -n 40 /workspace/logs/sash.log || true
exit 1
