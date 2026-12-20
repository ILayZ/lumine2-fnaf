#!/usr/bin/env bash
set -euo pipefail
umask 077
cd /workspace
mkdir -p logs cache models
pin=5c02a7786ae020e8b7accbd8303d0adf32a446bd
export CUDA_HOME=/usr/local/cuda CUDA_VISIBLE_DEVICES=0 TORCH_CUDA_ARCH_LIST=8.9
export ATTENTION_BACKEND=portable SM89_FP16_ACCUM=0 SM89_ROWWISE_FAST_ACCUM=1
export KV_CACHE_DTYPE=fp8 TP_SIZE=1 MAX_LEN="${MAX_LEN:-131072}" MAX_JOBS=4 PYTHONUNBUFFERED=1
export TRITON_CACHE_DIR=/workspace/cache/triton TORCH_EXTENSIONS_DIR=/workspace/cache/torch
export MODEL_PATH=/workspace/models/Lumine2-EN HF_HOME=/workspace/cache/hf
export UV_INSTALL_DIR=/workspace/tools UV_PYTHON_INSTALL_DIR=/workspace/python
export PATH="/workspace/tools:$CUDA_HOME/bin:$PATH"
unset RUNPOD_API_KEY
healthy() {
    curl --noproxy '*' -fsS --max-time 3 http://127.0.0.1:8000/health 2>/dev/null |
        python3 -c 'import json,sys; h=json.load(sys.stdin);sys.exit(not (h.get("status")=="ok" and h.get("engine")=="sash"))' 2>/dev/null
}
if [[ ${1:-} == start ]]; then
    exec 9>/workspace/.sash-start.lock
    flock -w 620 9
    if healthy; then echo 'SASH already ready'; exit 0; fi
fi
nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv
nvcc --version | grep 'release 13\.0,'
nvidia-smi --query-gpu=name --format=csv,noheader | grep -q 'RTX 4090'
if [[ ${1:-} == install ]]; then
    command -v uv >/dev/null || python3 -m pip install --no-cache-dir --target /workspace/tools-pip uv
    if ! command -v uv >/dev/null; then
        mkdir -p /workspace/tools
        cp /workspace/tools-pip/bin/uv /workspace/tools/
    fi
    if [[ ! -d Lumine2/.git ]]; then git clone https://github.com/LumineResearch/Lumine2.git; fi
    git -C Lumine2 checkout --detach "$pin"
    cd Lumine2/server
    [[ -x .venv/bin/python ]] || uv venv --seed --python 3.13 .venv
    .venv/bin/python -m pip install --no-cache-dir -U pip setuptools wheel packaging ninja
    .venv/bin/python -m pip install --no-cache-dir torch==2.12.0 torchvision==0.27.0 --index-url https://download.pytorch.org/whl/cu130
    .venv/bin/python - <<'PY'
import tomllib, subprocess, sys
from packaging.requirements import Requirement
deps=tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']
deps=[d for d in deps if Requirement(d).name.replace('_','-') not in ('flash-attn','causal-conv1d')]
subprocess.check_call([sys.executable,'-m','pip','install','--no-cache-dir',*deps])
PY
    .venv/bin/python -m pip install --no-build-isolation --no-deps -e .
    .venv/bin/python -m sash.check_install --imports-only
    .venv/bin/python -m sash.check_install --smoke
    .venv/bin/hf download LumineResearch/Lumine2-EN --local-dir "$MODEL_PATH"
    .venv/bin/python -m pip freeze > /workspace/logs/packages.txt
elif [[ ${1:-} == start ]]; then
    cd Lumine2/server
    [[ $(git rev-parse HEAD) == "$pin" ]]
    [[ -s "$MODEL_PATH/config.json" ]]
    nohup .venv/bin/python -m sash.server --host 127.0.0.1 --port 8000 --idle-reset-secs 3600 9>&- </dev/null >>/workspace/logs/sash.log 2>&1 &
    pid=$!
    for _ in {1..120}; do
        kill -0 "$pid" || exit 1
        if healthy; then echo Ready;exit 0;fi
        sleep 5
    done
    echo "Startup timeout. Inspect /workspace/logs/sash.log" >&2
    exit 1
else
    echo 'Usage: bash server.sh install|start' >&2
    exit 2
fi
