#!/bin/bash
# Reviewed Vast template on-start for the pinned CUDA13/4090 image.
# Paste this script into the private template after review; never include secrets.
set -euo pipefail
umask 077

new_session_log() {
    local log_dir=$1 path
    mkdir -p -- "$log_dir"
    path=$(mktemp --suffix=.jsonl "$log_dir/sash-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
    chmod 600 -- "$path"
    # A full log may contain token sequences. Do not silently use permissive disks.
    [[ $(stat -c '%u:%a' -- "$path") == "$(id -u):600" ]] || return 1
    printf '%s\n' "$path"
}

ssh_ready() {
    python -c 'import socket; s=socket.create_connection(("127.0.0.1",22),3); s.settimeout(3); assert s.makefile("rb").readline(128).startswith(b"SSH-"); s.close()'
}

sash_idle() {
    # The previously built image has an older probe that only checked status.
    # Check the pinned busy flag before invoking its single-session smoke.
    timeout 5 python -c 'import http.client as h, json, sys; c=h.HTTPConnection("127.0.0.1", int(sys.argv[1]), timeout=3); c.request("GET","/health"); r=c.getresponse(); assert r.status==200; raw=r.read(65537); c.close(); assert len(raw)<=65536; body=json.loads(raw); assert body.get("engine")=="sash" and body.get("status")=="ok" and body.get("busy") is False' "${1:-8000}"
}

cleanup_sash() {
    if [[ -n ${sash_pid:-} ]]; then kill "$sash_pid" 2>/dev/null || true; fi
}

main() {
    install -d -m 755 /workspace /run/sshd
    cd /workspace
    mkdir -p models logs cache
    exec > >(tee -a /workspace/logs/sash.log) 2>&1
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
    local gpu
    gpu=$(nvidia-smi --query-gpu=name --format=csv,noheader)
    [[ $(wc -l <<<"$gpu") == 1 && $gpu == *'RTX 4090'* ]]
    nvcc --version | grep 'release 13\.0,'
    local model_repo=LumineResearch/Lumine2-EN
    local model_revision=6bad6ea536dd9464fdc27b0953f494fe3b519bbb
    export MODEL_PATH="/workspace/models/Lumine2-EN/$model_revision" HF_HOME=/workspace/cache/hf
    export TRITON_CACHE_DIR=/workspace/cache/triton TORCH_EXTENSIONS_DIR=/workspace/cache/torch
    # Keep a unique full structured log separate from the provider's console
    # tail and outside /opt/Lumine2. Ownership/mode is checked above.
    local session_log
    session_log=$(new_session_log /workspace/logs)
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
        if sash_idle 2>/dev/null; then
            timeout --kill-after=5 620 python /opt/probe.py --smoke
            printf 'SASH ready: loopback health, synthetic inference, and reset passed\n'
            local exit_code=0
            wait "$sash_pid" || exit_code=$?
            sash_pid=
            return "$exit_code"
        fi
        sleep 5
    done
    echo 'SASH startup timed out; inspect logs and stop billed instance in the console.' >&2
    return 1
}

if [[ -z ${BASH_SOURCE[0]:-} || ${BASH_SOURCE[0]} == "$0" ]]; then main "$@"; fi
