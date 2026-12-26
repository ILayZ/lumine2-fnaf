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
# Seed an invalid, deliberately world-readable legacy file. It must not be used.
docker run --rm --entrypoint bash -v "$volume:/workspace" lumine:test -c '
    install -d /workspace/.ssh-host
    printf "legacy sentinel\n" >/workspace/.ssh-host/ssh_host_ed25519_key
    chmod 0666 /workspace/.ssh-host/ssh_host_ed25519_key
'
start ssh-test
connect accept-new /usr/sbin/sshd -T -f /run/sshd_config >"$tmp/config"
grep -qx 'authenticationmethods publickey' "$tmp/config"
grep -qx 'passwordauthentication no' "$tmp/config"
grep -qx 'kbdinteractiveauthentication no' "$tmp/config"
grep -qx 'allowtcpforwarding local' "$tmp/config"
grep -qx 'permitopen 127.0.0.1:8000' "$tmp/config"
grep -qx 'allowagentforwarding no' "$tmp/config"
grep -qx 'x11forwarding no' "$tmp/config"
grep -qx 'hostkey /run/lumine2-ssh-host/ssh_host_ed25519_key' "$tmp/config"
docker exec "$cid" bash -ec '
    test "$(stat -c %u:%a /run/lumine2-ssh-host/ssh_host_ed25519_key)" = 0:600
    test "$(cat /workspace/.ssh-host/ssh_host_ed25519_key)" = "legacy sentinel"
    test "$(stat -c %a /workspace/.ssh-host/ssh_host_ed25519_key)" = 666
'
before=$(docker exec "$cid" ssh-keygen -lf /run/lumine2-ssh-host/ssh_host_ed25519_key)
docker rm -f "$cid" >/dev/null
cid=
# Recreate without a GPU with the same model volume. Only the server
# identity rotates. The SSH client key is unchanged and remains authorized.
start
mv "$tmp/hosts" "$tmp/hosts.before"
connect accept-new 'test -s /workspace/logs/sash.log'
after=$(docker exec "$cid" ssh-keygen -lf /run/lumine2-ssh-host/ssh_host_ed25519_key)
test "$before" != "$after"
if cmp -s "$tmp/hosts.before" "$tmp/hosts"; then exit 1; fi
failed_without_gpu=false
for _ in {1..15}; do
    if docker exec "$cid" grep -q 'SASH exited (status [1-9]' /workspace/logs/sash.log; then
        connect yes true
        docker exec "$cid" bash -ec '
            test "$(stat -c %u:%a /workspace/logs)" = 0:700
            test "$(stat -c %u:%a:%h /workspace/logs/sash.log)" = 0:600:1
        '
        failed_without_gpu=true
        break
    fi
    sleep 1
done
if [[ $failed_without_gpu != true ]]; then
    docker logs "$cid"
    docker exec "$cid" tail -n 40 /workspace/logs/sash.log || true
    exit 1
fi
# A reused volume can contain attacker-controlled symlinks. Refuse the
# unsafe log path without writing to its target; keep SSH for diagnostics.
previous_log=$(docker exec "$cid" sha256sum /workspace/logs/sash.log | cut -d' ' -f1)
docker rm -f "$cid" >/dev/null
cid=
docker run --rm --entrypoint bash -v "$volume:/workspace" lumine:test -c '
    mv /workspace/logs /workspace/logs.saved
    ln -s /workspace/logs.saved /workspace/logs
'
rm -f "$tmp/hosts"
start
connect accept-new 'test -L /workspace/logs'
for _ in {1..15}; do
    if docker logs "$cid" 2>&1 | grep -q 'Unsafe SASH log directory'; then
        connect yes true
        current_log=$(docker exec "$cid" sha256sum /workspace/logs.saved/sash.log | cut -d' ' -f1)
        test "$previous_log" = "$current_log"
        exit 0
    fi
    sleep 1
done
docker logs "$cid"
exit 1
