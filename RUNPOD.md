# Lumine2 single-Pod pilot

## Image validation and release

PRs build locally on an Ubuntu x86-64 GitHub runner. The build checks CUDA 13.0 nvcc, PyTorch cu130 and SASH imports. Disposable CPU containers test key-only SSH, a stable host key across recreation, and SSH availability after model startup fails without a GPU. No weights, RunPod secrets, deployment or publication are involved. Reproduce with Bash, Docker, OpenSSH and Python 3.11+ via `bash ops/build.sh`.

For a future release, review redistribution rights first. After merge the owner can manually select **Lumine2 image** on main with **publish** checked. It rebuilds and tests before pushing the commit tag using the workflow token. For a private smoke test keep the package private, verify its visibility, and set the repository Actions variable `LUMINE2_IMAGE_DIGEST` to just the `sha256:…` portion from the summary. In RunPod, store the GHCR pull-only credential under **Container Registry Auth**. Set `LUMINE2_REGISTRY_AUTH_ID` in GitHub Actions variables to the RunPod credential ID (not the token). The workflow sends only the credential reference, verifies the returned binding, and still checks the compute rate and stop deadline. A blank ID is only for an anonymously pullable image whose redistribution has been separately cleared. Publishing never starts a Pod. Deploy and resume require that exact pin. Restore the original digest to resume an older Pod. Stop and terminate also recognize older pinned images and the prior cluster image.

## Infrastructure

No GitHub environments or SSH secrets are required. The owner-only manual workflow on main uses typed confirmation with no second reviewer. Protect main and restrict workflow edits because repository secrets are accessible to modified workflows. Keep SSH private keys on your laptop.

Use a restricted RUNPOD_API_KEY secret. Register a dedicated SSH public key on RunPod before deploying. Check current stock, price and the SSH key in the console. Run **RunPod manual controls** with the chosen operation and exact confirmation, e.g. `status lumine2-fnaf`. The predefined options are status, deploy, stop, resume and terminate. Dispatch deploy only if you accept charges. Recheck the console after every action, especially after failures. Never retry a timed-out create blindly.

Deploy requests one Secure Cloud RTX 4090, EU-RO-1, CUDA host compatibility 13+, SSH only, 30 GB temporary disk and 80 GB persistent volume. The GPU catalog rate must be at most USD 0.89/h. At that rate 118 minutes is about USD 1.75 for compute alone. Disk and volume are extra; stopped volumes still incur charges. This is a precheck, not an atomic price lock or spending guarantee. The script asks RunPod to stop after 118 minutes on every deploy/resume to allow for stop latency. When placement is still pending, the workflow retries a missing data center six times at five-second intervals. A failed post-check with a known Pod ID requests a stop unless the API indicates stop is unavailable. A lost create response triggers a bounded lookup for the unique marker on that specific request. The workflow never retries the create or stops a pod by name alone. Resume and terminate require EXITED; a locked pod must be handled in the console. If the ID is unknown, the runner dies or any checks fail, inspect the console immediately. A stopped Pod still accrues storage charges. Terminate permanently removes the Pod and volume and requires a separate confirmation on a stopped Pod. Stop or terminate manually in RunPod if the profile or name no longer matches.

## Server

The image installs SASH under /opt with portable attention for SM89. Each boot starts key-only SSH using RunPod PUBLIC_KEY, checks the RTX 4090 and toolkit, tests GPU kernels and synchronizes the upstream LumineResearch/Lumine2-EN weights under /workspace/models. The [model revision](https://huggingface.co/LumineResearch/Lumine2-EN/tree/6bad6ea536dd9464fdc27b0953f494fe3b519bbb) is pinned, logged, cached in a revision-specific directory, and requires network access to fill the cache. The default MAX_LEN is 32768 to leave VRAM headroom. The server binds to loopback. Check /workspace/logs/sash.log for SASH ready after a synthetic inference and reset. The cold smoke request allows up to 600 seconds. The GPU path requires a separate paid validation. If startup or SASH fails, SSH stays available to read the log; check billing and stop manually rather than waiting. The native stop timer still applies. The SASH idle reset clears the inference session, not the pod or billing.

Verify the SSH host key independently through a trusted provider channel before connecting. The SSH host key is generated on the mounted volume and reused on restart and stop/resume with that volume. Verify the key again after termination, volume replacement, or a fresh pod. Use the current mapped SSH port and address from RunPod.

```powershell
ssh -N -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes -i "$HOME/.ssh/lumine2_runpod" -p PORT -L 127.0.0.1:8000:127.0.0.1:8000 root@IP
```

In a second terminal:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
$env:MODEL_API_URL="http://127.0.0.1:8000/v1/chat/completions"
$env:LUMINE_FRAME_SIZE="1024x576"
```

Disconnect gameplay before running `python ops/benchmark.py test.jpg default_prompt.txt` locally through the tunnel. Use a JPEG and the pinned server/sash/assets/default_prompt.txt. The benchmark resets the session between trials and never executes model actions.

## Pinned benchmark contract

At [Lumine2 5c02a77](https://github.com/LumineResearch/Lumine2/blob/5c02a7786ae020e8b7accbd8303d0adf32a446bd/server/docs/API.md), SASH [parses action_only](https://github.com/LumineResearch/Lumine2/blob/5c02a7786ae020e8b7accbd8303d0adf32a446bd/server/sash/server.py#L1980) and [registers POST /reset](https://github.com/LumineResearch/Lumine2/blob/5c02a7786ae020e8b7accbd8303d0adf32a446bd/server/sash/server.py#L2266). The reset handler returns 409 during concurrent inference. These are source checks only.
