# Session diagnostics (offline)

The pinned Lumine2 server writes full request events to `--log-file` (default `server.jsonl` in its working directory). Copy that file over an authorized SSH session **before destroying** the instance. The provider console export is a useful fallback but may be a partial tail and may truncate long dictionary representations of requests. The Windows client writes step JSONL files under `execution_data/`, plus a `.server.jsonl` configuration sidecar. Retain the full logs privately; the client may contain base64 gameplay frames and model text. Do not commit any of these logs, URL/credential fields, screenshots or ZIPs.

From the cloned `lumine2-fnaf` repository (Python standard library only):

```shell
python ops/summarize_session.py --server /private/server.jsonl
python ops/summarize_session.py --server /private/provider-console.log --client /private/general_game_async_1.jsonl --client /private/general_game_async_2.jsonl
```

On Windows use `py -3` in place of `python` if necessary, with quoted file paths. Supply actual step logs, not the `.server.jsonl` sidecar. The tool emits aggregate JSON to stdout and doesn't modify its inputs or contact the server. It suppresses request IDs, model text, screenshots, unknown event/status names, URLs and arbitrary error text. Missing metrics have `n: 0`; percentile `p95` is nearest-rank and p50 is the median. Exact request ID intersection provides correlation coverage; unmatched IDs can be legitimate when excerpts cover different intervals. Multiple rows for the same ID are counted, not silently deduplicated. Compare client and server logs from the same interval for a fair latency comparison.

`executed` means the upstream client recorded a completed action batch, not that the intended action advanced the game. A successfully returned HTTP request is not proof of action execution or mission success. Reasoning and action event counts cannot provide per-frame latency when the request records are truncated. In the complete JSONL, `request_total_ms` is the server event field `total_ms`; client `inference_latency_ms` is elapsed request timing, including transport/processing and potentially failed requests. The report's metric denominators reflect available numeric samples, not all calls. No causal inference from aggregate timings.

## Context overflow follow-up

At the pinned server revision `5c02a77`, capacity is checked against `kv_fill + n_new_tokens` (not against the action-frame count alone). With non-streaming reasoning enabled, SASH handles recoverable capacity overflows by clearing continuous action frames first while retaining sparse reasoning context; if necessary it removes the oldest reasoning turn. This is different from a full `/reset`, and observed recoverable overflow events are not by themselves a failed request.

Before changing the gameplay profile, test a reduced `--action-window-frames` setting (e.g. 32 versus the current default) on the same recorded clip, same model and same image resolution, with fresh context per arm and full logs. Compare overflow count per request, observed retained prefix/history, request p50/p95, invalid actions, and actual task completion. Action-frame count isn't a token limit: long reasoning histories or different image sizes may still consume the 32,768-token KV budget. Do not interpret a lower overflow count as improved gameplay; preserve the current default until a real comparison validates it.
