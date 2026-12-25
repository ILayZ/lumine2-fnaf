FROM ghcr.io/astral-sh/uv:0.9.18 AS uv
FROM nvidia/cuda:13.0.0-devel-ubuntu24.04
LABEL org.opencontainers.image.source="https://github.com/ILayZ/lumine2-fnaf"
COPY --from=uv /uv /usr/local/bin/uv
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    git ca-certificates curl openssh-server build-essential tini libgomp1 && \
    rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_* && nvcc --version | grep 'release 13\.0,'
ENV UV_PYTHON_INSTALL_DIR=/opt/python UV_NO_CACHE=1 VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:${PATH}" CUDA_HOME=/usr/local/cuda TORCH_CUDA_ARCH_LIST=8.9 \
    ATTENTION_BACKEND=portable SM89_FP16_ACCUM=0 SM89_ROWWISE_FAST_ACCUM=1 \
    KV_CACHE_DTYPE=fp8 TP_SIZE=1 MAX_LEN=32768 MAX_JOBS=4 PYTHONUNBUFFERED=1
WORKDIR /opt/Lumine2
RUN pin=5c02a7786ae020e8b7accbd8303d0adf32a446bd && git init && \
    git fetch --depth=1 https://github.com/LumineResearch/Lumine2.git "$pin" && \
    git checkout --detach FETCH_HEAD && test "$(git rev-parse HEAD)" = "$pin" && rm -rf .git
WORKDIR /opt/Lumine2/server
RUN uv venv --python 3.13 "$VIRTUAL_ENV" && test -x "$VIRTUAL_ENV/bin/python" && uv pip install setuptools wheel packaging ninja && \
    uv pip install torch==2.12.0 torchvision==0.27.0 --index-url https://download.pytorch.org/whl/cu130
RUN python -c 'import tomllib; print(*[d for d in tomllib.load(open("pyproject.toml","rb"))["project"]["dependencies"] if not d.startswith(("flash-attn==","causal-conv1d=="))],sep="\n")' >/tmp/deps && \
    uv pip install -r /tmp/deps && uv pip install --no-build-isolation --no-deps -e . && \
    python -c 'import torch, torchvision; assert torch.version.cuda=="13.0"' && \
    python -m sash.check_install --imports-only
COPY ops/benchmark.py ops/probe.py /opt/
RUN test -s sash/assets/default_prompt.txt && python -m compileall -q /opt/probe.py /opt/benchmark.py
COPY ops/entrypoint.sh /opt/entrypoint.sh
ENTRYPOINT ["/usr/bin/tini","-s","-g","--","bash","/opt/entrypoint.sh"]
