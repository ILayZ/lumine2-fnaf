#!/bin/bash
# Reviewed Vast template on-start for the pinned CUDA13/4090 image.
# Paste this script into the private template after review; never include secrets.
set -euo pipefail
umask 077

new_session_log() {
    local log_dir=$1 path
    mkdir -p -- "$log_dir"
    [[ -d "$log_dir" && ! -L "$log_dir" && $(stat -c %u -- "$log_dir") == "$(id -u)" ]] || return 1
    chmod 700 -- "$log_dir"
    [[ $(stat -c %a -- "$log_dir") == 700 ]] || return 1
    path=$(mktemp --suffix=.jsonl "$log_dir/sash-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
    chmod 600 -- "$path"
    # A full log may contain token sequences. Do not silently use permissive disks.
    [[ $(stat -c '%u:%a' -- "$path") == "$(id -u):600" ]] || return 1
    printf '%s\n' "$path"
}

ssh_ready() {
    python -I -c 'import socket, sys; s=socket.create_connection(("127.0.0.1",22),3); s.settimeout(3); handshake=s.makefile("rb").readline(128); s.close(); sys.exit(0 if handshake.startswith(b"SSH-") else 1)'
}

sash_idle() {
    # The previously built image has an older probe that only checked status.
    # Check the pinned busy flag before invoking its single-session smoke.
    timeout 5 python -I - "${1:-8000}" <<'PYHEALTH'
import http.client
import json
import sys
connection = http.client.HTTPConnection('127.0.0.1', int(sys.argv[1]), timeout=3)
try:
    connection.request('GET', '/health')
    response = connection.getresponse()
    if response.status != 200:
        sys.exit(1)
    raw = response.read(65537)
    if len(raw) > 65536:
        sys.exit(1)
    body = json.loads(raw)
    sys.exit(0 if isinstance(body, dict) and body.get('engine') == 'sash'
             and body.get('status') == 'ok' and body.get('busy') is False else 1)
finally:
    connection.close()
PYHEALTH
}

lock_instance() {
    # Hold this descriptor for the whole server lifecycle. It is acquired
    # after starting SSH so the SSH daemon cannot inherit or pin the lock.
    command -v flock >/dev/null || { echo "flock unavailable; refusing concurrent-start risk." >&2; return 1; }
    exec 9>"$1" || return 1
    if ! flock -n 9; then
        exec 9>&-
        return 1
    fi
}

port_free() {
    python -I -c 'import socket, sys; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(("127.0.0.1",int(sys.argv[1]))); s.close()' "${1:-8000}"
}

cleanup_sash() {
    if [[ -n ${sash_pid:-} ]]; then kill "$sash_pid" 2>/dev/null || true; fi
}

main() {
    install -d -m 755 /workspace /run/sshd
    cd /workspace
    mkdir -p models cache
    printf 'Lumine2 startup %s\n' "$(date -u +%FT%TZ)"
    # Vast attaches authorized client keys. Never copy or replace them here.
    ssh-keygen -A
    local ssh_opts=(-o AuthenticationMethods=publickey -o PasswordAuthentication=no
      -o KbdInteractiveAuthentication=no -o PermitRootLogin=prohibit-password
      -o AllowTcpForwarding=local -o PermitOpen=127.0.0.1:8000
      -o AllowAgentForwarding=no -o X11Forwarding=no)
    /usr/sbin/sshd -t "${ssh_opts[@]}"
    if ! ssh_ready 2>/dev/null; then
        /usr/sbin/sshd "${ssh_opts[@]}"
    else
        # Do not stop a provider-managed daemon or imply its live policy has
        # been verified with a config belonging to a different process.
        printf 'SSH already listening; provider daemon policy not verified by on-start.\n'
    fi
    ssh_ready
    printf 'SSH localhost:22 ready; host fingerprints (local key files):\n'
    local f
    for f in /etc/ssh/ssh_host_*_key.pub; do [[ -f "$f" ]] && ssh-keygen -lf "$f" || true; done
    # Fail before downloading/loading a second model or probing another
    # session. The lock covers our own concurrent on-start invocations.
    install -d -m 700 /run/lumine2-vast
    if ! lock_instance /run/lumine2-vast/sash.lock; then
        echo 'Cannot acquire the Vast startup lock; refusing to run a second SASH.' >&2
        return 1
    fi
    if ! port_free 8000; then
        echo 'Port 8000 already in use; refusing to reset an existing session.' >&2
        return 1
    fi
    # Check the directory and both log targets before writing any server data.
    local session_log
    session_log=$(new_session_log /workspace/logs) || { echo "Cannot create private SASH structured log." >&2; return 1; }
    local console_log=/workspace/logs/sash.log
    [[ ! -L "$console_log" && ( ! -e "$console_log" || -f "$console_log" ) ]]
    if [[ -e "$console_log" ]]; then
        [[ $(stat -c '%u:%h' -- "$console_log") == "$(id -u):1" ]]
    fi
    touch -- "$console_log"
    chmod 600 -- "$console_log"
    [[ $(stat -c '%u:%a:%h' -- "$console_log") == "$(id -u):600:1" ]]
    exec > >(tee -a "$console_log") 2>&1
    local gpu
    gpu=$(nvidia-smi --query-gpu=name --format=csv,noheader)
    [[ $gpu == "NVIDIA GeForce RTX 4090" ]]
    nvcc --version | grep 'release 13\.0,'
    local model_repo=LumineResearch/Lumine2-EN
    local model_revision=6bad6ea536dd9464fdc27b0953f494fe3b519bbb
    export MODEL_PATH="/workspace/models/Lumine2-EN/$model_revision" HF_HOME=/workspace/cache/hf
    export TRITON_CACHE_DIR=/workspace/cache/triton TORCH_EXTENSIONS_DIR=/workspace/cache/torch
    # Keep a unique full structured log separate from the provider's console
    # tail and outside /opt/Lumine2. Ownership/mode is checked above.
    printf 'Private structured SASH log: %s\n' "$session_log"
    cd /opt/Lumine2/server
    python -m sash.check_install --smoke
    hf download "$model_repo" --revision "$model_revision" --local-dir "$MODEL_PATH"
    python -m sash.server --host 127.0.0.1 --port 8000 --idle-reset-secs 3600 --log-file "$session_log" &
    sash_pid=$!
    trap cleanup_sash EXIT
    trap 'exit 143' TERM
    trap 'exit 130' INT
    local deadline=$((SECONDS + 900))
    while ((SECONDS < deadline)); do
        kill -0 "$sash_pid"
        if sash_idle 2>/dev/null && ((SECONDS < deadline)); then
            # The smoke has its own separate bound after idle health.
            timeout --kill-after=5 620 python /opt/probe.py --smoke
            printf 'SASH ready: loopback health, synthetic inference, and reset passed\n'
            local exit_code=0
            wait "$sash_pid" || exit_code=$?
            sash_pid=
            return "$exit_code"
        fi
        sleep 5
    done
    echo 'SASH idle health wait timed out; inspect logs and stop billed instance in the console.' >&2
    return 1
}

if [[ -z ${BASH_SOURCE[0]:-} || ${BASH_SOURCE[0]} == "$0" ]]; then main "$@"; fi
