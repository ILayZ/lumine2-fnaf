#!/bin/bash
set -euo pipefail
umask 077
unset RUNPOD_API_KEY
install -d -m 700 /root/.ssh
mkdir -p /run/sshd
printf '%s\n' "${PUBLIC_KEY:?RunPod SSH key required}" > /root/.ssh/authorized_keys
unset PUBLIC_KEY
ssh-keygen -lf /root/.ssh/authorized_keys >/dev/null
ssh-keygen -A >/dev/null
cat >/run/sshd_config <<'CONF'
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
/usr/sbin/sshd -f /run/sshd_config
if [[ ${1:-} == ssh-test ]]; then exec sleep 90; fi
cd /workspace
mkdir -p models logs cache
export MODEL_PATH=/workspace/models/Lumine2-EN HF_HOME=/workspace/cache/hf
export TRITON_CACHE_DIR=/workspace/cache/triton TORCH_EXTENSIONS_DIR=/workspace/cache/torch
exec >>logs/sash.log 2>&1
date -u
nvidia-smi --query-gpu=name --format=csv,noheader | grep 'RTX 4090'
nvcc --version | grep 'release 13\.0,'
cd /opt/Lumine2/server
python -m sash.check_install --smoke
hf download LumineResearch/Lumine2-EN --local-dir "$MODEL_PATH"
python -m sash.server --host 127.0.0.1 --port 8000 --idle-reset-secs 3600 &
pid=$!
for _ in {1..180}; do
    kill -0 "$pid"
    if curl -fs --max-time 3 http://127.0.0.1:8000/health | python -c 'import json,sys; h=json.load(sys.stdin);sys.exit(h.get("status")!="ok" or h.get("engine")!="sash")' 2>/dev/null; then
        echo 'SASH ready'
        wait "$pid"
        exit $?
    fi
    sleep 5
done
echo 'Startup timed out'
exit 1
