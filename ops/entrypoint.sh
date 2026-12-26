#!/bin/bash
set -euo pipefail
umask 077
unset RUNPOD_API_KEY
install -d -m 700 /root/.ssh
mkdir -p /run/sshd
printf '%s\n' "${PUBLIC_KEY:?RunPod SSH key required}" > /root/.ssh/authorized_keys
unset PUBLIC_KEY
ssh-keygen -lf /root/.ssh/authorized_keys >/dev/null
# RunPod's workspace can ignore chmod. Never read or copy a legacy volume-backed key.
host_dir=/run/lumine2-ssh-host
install -d -m 700 "$host_dir"
host_key="$host_dir/ssh_host_ed25519_key"
if [[ ! -e "$host_key" ]]; then
    tmp_key_dir=$(mktemp -d "$host_dir/.new.XXXXXX")
    trap 'rm -rf -- "$tmp_key_dir"' EXIT
    ssh-keygen -q -t ed25519 -N '' -f "$tmp_key_dir/key"
    mv -- "$tmp_key_dir/key" "$host_key"
    rm -rf -- "$tmp_key_dir"
    trap - EXIT
fi
chmod 600 "$host_key"
# Fail closed on non-private storage and expose only a public fingerprint.
[[ $(stat -c '%u:%a' -- "$host_key") == 0:600 ]]
printf 'SSH host key fingerprint: ' >&2
ssh-keygen -lf "$host_key" >&2
cat >/run/sshd_config <<'CONF'
HostKey /run/lumine2-ssh-host/ssh_host_ed25519_key
PermitRootLogin prohibit-password
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
AllowTcpForwarding local
PermitOpen 127.0.0.1:8000
AllowAgentForwarding no
X11Forwarding no
Subsystem sftp internal-sftp
CONF
/usr/sbin/sshd -t -f /run/sshd_config
/usr/sbin/sshd -D -e -f /run/sshd_config &
ssh_pid=$!
# tini -g passes termination signals to the entire process group.
if [[ ${1:-} == ssh-test ]]; then wait "$ssh_pid"; exit; fi

# Keep SSH supervised if the model fails. The provider stopAt still applies.
# In this worker, errexit handles preparation failures and EXIT cleans up SASH.
(
    pid=
    exec 3>&2
    on_exit() {
        local status=$?
        if [[ -n $pid ]]; then kill "$pid" 2>/dev/null || true; fi
        printf 'SASH exited (status %s); SSH remains available for diagnostics.\n' "$status" | tee /dev/fd/3 >&2
    }
    trap on_exit EXIT
    cd /workspace
    mkdir -p models logs cache
    # Keep both the legacy console log and the full structured log private.
    # Reject symlinks or unsuitable mounted-storage ownership before opening.
    [[ -d logs && ! -L logs && $(stat -c %u -- logs) == "$(id -u)" ]] || { echo 'Unsafe SASH log directory' >&2; exit 1; }
    chmod 700 -- logs
    [[ $(stat -c %a -- logs) == 700 ]] || { echo 'SASH log directory cannot be made private' >&2; exit 1; }
    console_log=logs/sash.log
    [[ ! -L "$console_log" && ( ! -e "$console_log" || -f "$console_log" ) ]] || { echo 'Unsafe SASH console log' >&2; exit 1; }
    if [[ -e "$console_log" ]]; then
        [[ $(stat -c '%u:%h' -- "$console_log") == "$(id -u):1" ]] || { echo 'Unsafe SASH console ownership or link count' >&2; exit 1; }
    fi
    touch -- "$console_log"
    chmod 600 -- "$console_log"
    [[ $(stat -c '%u:%a:%h' -- "$console_log") == "$(id -u):600:1" ]]
    exec >>"$console_log" 2>&1
    model_repo=LumineResearch/Lumine2-EN
    model_revision=6bad6ea536dd9464fdc27b0953f494fe3b519bbb
    export MODEL_PATH="/workspace/models/Lumine2-EN/$model_revision" HF_HOME=/workspace/cache/hf
    export TRITON_CACHE_DIR=/workspace/cache/triton TORCH_EXTENSIONS_DIR=/workspace/cache/torch
    printf '%s model=%s revision=%s\n' "$(date -u +%FT%TZ)" "$model_repo" "$model_revision"
    gpu=$(nvidia-smi --query-gpu=name --format=csv,noheader)
    grep -q 'RTX 4090' <<<"$gpu"
    nvcc --version | grep 'release 13\.0,'
    cd /opt/Lumine2/server
    python -m sash.check_install --smoke
    hf download "$model_repo" --revision "$model_revision" --local-dir "$MODEL_PATH"
    session_log=$(mktemp --suffix=.jsonl "/workspace/logs/sash-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
    chmod 600 "$session_log"
    [[ $(stat -c '%u:%a' -- "$session_log") == "$(id -u):600" ]]
    printf 'Private structured SASH log: %s\n' "$session_log"
    python -m sash.server --host 127.0.0.1 --port 8000 --idle-reset-secs 3600 --log-file "$session_log" &
    pid=$!
    for _ in {1..180}; do
        kill -0 "$pid"
        if timeout 5 python /opt/probe.py 2>/dev/null; then
            timeout --kill-after=5 620 python /opt/probe.py --smoke
            printf 'SASH ready: loopback health, synthetic inference, and reset passed\n' | tee /dev/fd/3
            wait "$pid"
            exit $?
        fi
        sleep 5
    done
    echo 'Startup timed out'
    exit 1
) &
wait "$ssh_pid"
