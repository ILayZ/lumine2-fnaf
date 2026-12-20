# Lumine2 single-Pod pilot

Only the preflight can run on push, and only on changes to its own file on main. It makes GET requests and prints sanitized status. All other operations require Actions → Run workflow on main by the repository owner. No issue, PR or comment can request a deployment. Restrict write access and protect main. A user who can change workflows can potentially use repository secrets. Keep personal data, SSH material and raw logs out of the public repository.

## Infrastructure

Before enabling paid actions, configure **Settings → Environments → pod-control** with required reviewers and main-only deployment. GitHub does not add reviewers just because the workflow names an environment. This gate precedes deploy, resume and terminate. Status and emergency stop bypass it. The environment guards this workflow, not all uses of a repository-level key. Protect the workflow files themselves.

Use a restricted RUNPOD_API_KEY secret. Register a dedicated SSH public key on RunPod before deploying. Check current stock, price and the SSH key in the console. Run **RunPod manual controls** with the chosen operation and exact confirmation, e.g. `status lumine2-fnaf`. The predefined options are status, deploy, stop, resume and terminate. Dispatch deploy only if you accept charges. Recheck the console after every action, especially after failures. Never retry a timed-out create blindly.

Deploy requests one Secure Cloud RTX 4090, EU-RO-1, CUDA host compatibility 13+, SSH only, 30 GB temporary disk and 80 GB persistent volume. The GPU catalog rate must be at most USD 0.89/h. This is a precheck, not an atomic price lock. The script asks RunPod to stop after 118 minutes on every deploy/resume to allow for stop latency. When placement is still pending, the workflow retries a missing data center six times at five-second intervals. A failed post-check with a known Pod ID requests a stop unless the API indicates stop is unavailable. Resume and terminate require EXITED. If the ID is unknown, the runner dies or any checks fail, inspect the console immediately. A stopped Pod still accrues storage charges. Terminate permanently removes the Pod and volume and requires a separate confirmation on a stopped Pod. Stop or terminate manually in RunPod if the profile or name no longer matches.

## Server

Verify the mapped SSH endpoint and the host key independently through the provider console. Check effective sshd settings for key-only access. Ensure nvcc 13.0, driver 580+, git and Python 3 are available. The installer uses a pinned Lumine2 source commit, the portable SM89 path without native FlashAttention or causal-conv1d, and upstream Hugging Face model weights. Package and model downloads require internet. The cluster image and RTX 4090 have not been tested with these scripts.

The simplest path is to copy ops/server.sh via SCP to /workspace and run these inside the Pod:

```bash
bash /workspace/server.sh install
bash /workspace/server.sh start
curl -fsS http://127.0.0.1:8000/health
```

On resume run start again. Startup uses flock and checks SASH health before launching. The default MAX_LEN=131072 matches the prior L4 experiment. If startup runs out of GPU memory, inspect logs and try `MAX_LEN=32768 bash /workspace/server.sh start` after the failed process exits. An already healthy instance keeps its existing settings. If the image or system dependencies changed, check the environment before reinstalling. The launcher binds to loopback. From Windows OpenSSH, use your own SSH key with the provider's direct connection details:

```powershell
ssh -N -o ExitOnForwardFailure=yes -i "$HOME/.ssh/lumine2_runpod" -p PORT -L 127.0.0.1:8000:127.0.0.1:8000 root@IP
```

In a second terminal:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
$env:MODEL_API_URL="http://127.0.0.1:8000/v1/chat/completions"
$env:LUMINE_FRAME_SIZE="1024x576"
```

Optional **Manual SASH server tasks** workflow: use a protected GitHub environment named pod-ssh with required approval and main-only deployment. Add environment secrets POD_IP, POD_PORT, POD_HOST_KEY (verified SSH host public key type and base64, no hostname), POD_SSH_KEY (dedicated short-lived automation private key matching a separately registered public key). Never reuse your laptop key. Update these settings when placement changes. You can avoid all SSH secrets in GitHub by using the manual path above.

Run install, start, health separately. For benchmark put a non-sensitive 1024x576 JPEG at /workspace/test.jpg via SCP. This resets the single session between trials. Disconnect the game client first. Only timings and action marker counts are public. To measure latency from the laptop, run `python ops/benchmark.py test.jpg default_prompt.txt` locally through the tunnel with the pinned server/sash/assets/default_prompt.txt. The script never executes model actions. Compare these results before enabling supervised controls.

## Offline checks

Run `python -m unittest discover -s ops` with Python 3.11+ and `bash -n ops/server.sh`. Tests mock the API. No live credentials are required.


## Pinned benchmark contract

At [Lumine2 5c02a77](https://github.com/LumineResearch/Lumine2/blob/5c02a7786ae020e8b7accbd8303d0adf32a446bd/server/docs/API.md), SASH [parses action_only](https://github.com/LumineResearch/Lumine2/blob/5c02a7786ae020e8b7accbd8303d0adf32a446bd/server/sash/server.py#L1980) and [registers POST /reset](https://github.com/LumineResearch/Lumine2/blob/5c02a7786ae020e8b7accbd8303d0adf32a446bd/server/sash/server.py#L2266). The reset handler returns 409 during concurrent inference. These are source checks only.
