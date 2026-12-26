"""Summarize private SASH server/Windows client logs without exporting their contents.

Usage: python ops/summarize_session.py --server server.jsonl [--client step.jsonl ...]
Server input can instead be provider console stdout (possibly truncated).
"""
import argparse
import ast
from collections import Counter
import json
import math
from pathlib import Path
import re

# The pinned server emits Python dict reprs after HH:MM:SS and structured JSONL
# in --log-file. Only recognize an explicitly anchored prefix when a provider
# truncates a request; never regex-search image, thought or error contents.
STDOUT = re.compile(r"^\[\d{2}:\d{2}:\d{2}\] (\{.*)$")
REQUEST_PREFIX = re.compile(r"^\{'event': 'request', 'request_id': '([0-9a-f]{32})',")
ACCESS = re.compile(r'^INFO:\s+\S+ - "POST /v1/chat/completions HTTP/\d(?:\.\d)?" (\d{3})(?:\s|$)')
ID = re.compile(r"[0-9a-f]{32}\Z")
EVENTS = {"request", "overflow", "clear_action_frames", "async_context_compact", "reset",
          "reasoning_segment", "reasoning_compact", "reasoning_slide", "reasoning_refresh",
          "async_compact_error", "error", "fallback_reset", "evict", "startup"}
ACTION_STATUSES = {"executed", "discarded", "interrupted", "cancelled", "empty_action",
                   "inference_error", "queued", "executing"}
INFERENCE_STATUSES = {"completed", "error", "cancelled"}


def number(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def nonnegative(value):
    return number(value) and value >= 0


def distribution(values):
    values = sorted(v for v in values if nonnegative(v))
    if not values:
        return {"n": 0}
    n = len(values)
    # Half first avoids overflow when both finite middle values are large.
    midpoint = values[n//2] if n % 2 else values[n//2-1] / 2 + values[n//2] / 2
    return {"n": n, "min": round(values[0], 3),
            "p50": round(midpoint, 3),
            "p95": round(values[math.ceil(.95 * len(values))-1], 3), "max": round(values[-1], 3)}


def valid_id(value):
    return isinstance(value, str) and ID.fullmatch(value) is not None


def parse_server_line(line):
    """Return (event, truncated, malformed, HTTP-status) for one line."""
    line = line.strip()
    status = ACCESS.match(line)
    if status:
        return None, False, False, status.group(1)
    prefixed = STDOUT.match(line)
    try:
        if prefixed:
            record = ast.literal_eval(prefixed.group(1))
        elif line.startswith('{'):
            record = json.loads(line)
        else:
            return None, False, False, None
    except (ValueError, TypeError, SyntaxError, OverflowError, RecursionError):
        # In a partial provider export the event/request identity survives,
        # but not a complete record. Do not recover fields from nested text.
        prefix = REQUEST_PREFIX.match(prefixed.group(1)) if prefixed else None
        if prefix:
            return {"event": "request", "request_id": prefix.group(1)}, True, False, None
        return None, False, True, None
    if not isinstance(record, dict):
        return None, False, True, None
    return record, False, False, None


def summarize_server(lines):
    events, access, recovery, resets = Counter(), Counter(), Counter(), Counter()
    ids = Counter()
    metrics = {name: [] for name in ("kv_fill", "n_new_tokens", "max_len", "cached_turns",
                                      "over_limit_tokens", "actions_cleared_on_overflow",
                                      "prefix_turns_after_overflow", "kv_after_overflow", "compact_ms",
                                      "request_total_ms")}
    truncated = malformed = missing_id = total = 0
    for line in lines:
        total += 1
        row, was_truncated, bad, status = parse_server_line(line)
        truncated += was_truncated
        malformed += bad
        if status:
            access[status] += 1
        if row is None:
            continue
        event = row.get("event")
        if not isinstance(event, str):
            continue
        events[event if event in EVENTS else "other"] += 1
        if event == "request":
            req_id = row.get("request_id")
            if valid_id(req_id):
                ids[req_id] += 1
            else:
                missing_id += 1
            metrics["request_total_ms"].append(row.get("total_ms"))
        elif event == "overflow":
            label = {True: "recoverable", False: "unrecoverable"}.get(row.get("recoverable"), "unknown") if type(row.get("recoverable")) is bool else "unknown"
            recovery[label] += 1
            for key in ("kv_fill", "n_new_tokens", "max_len", "cached_turns"):
                metrics[key].append(row.get(key))
            fill, new, cap = (row.get(k) for k in ("kv_fill", "n_new_tokens", "max_len"))
            if all(nonnegative(x) for x in (fill, new, cap)):
                metrics["over_limit_tokens"].append(max(0, fill + new - cap))
        elif event == "clear_action_frames" and row.get("source") == "overflow":
            for key, source in (("actions_cleared_on_overflow", "actions_cleared"),
                                ("prefix_turns_after_overflow", "prefix_turns"),
                                ("kv_after_overflow", "kv_after")):
                metrics[key].append(row.get(source))
        elif event == "reset":
            source = row.get("source")
            resets[source if isinstance(source, str) and source in {"api", "overflow", "stateless", "idle", "reasoning_refresh"} else "other"] += 1
        elif event == "async_context_compact":
            metrics["compact_ms"].append(row.get("compact_ms"))
    return {"lines": total, "structured_events": dict(events), "chat_http_statuses": dict(access),
            "truncated_request_events": truncated, "malformed_structured_lines": malformed,
            "request_events_without_id": missing_id, "distinct_request_ids": len(ids),
            "duplicate_request_events": sum(n-1 for n in ids.values()),
            "overflow_recoverability": dict(recovery), "reset_sources": dict(resets),
            "metrics": {k: distribution(v) for k, v in metrics.items()}}, ids


def summarize_client(sources):
    action, inference, recovery = Counter(), Counter(), Counter()
    metrics = {name: [] for name in ("inference_latency_ms", "server_total_ms", "request_bytes",
                                      "response_bytes", "action_slices_duration_ms", "action_overrun_ms")}
    ids = Counter()
    malformed = total = no_id = 0
    for lines in sources:
        for line in lines:
            total += 1
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                malformed += 1
                continue
            if not isinstance(row, dict):
                malformed += 1
                continue
            a, i = row.get("action_status"), row.get("inference_status")
            action[a if isinstance(a, str) and a in ACTION_STATUSES else "unknown"] += 1
            inference[i if isinstance(i, str) and i in INFERENCE_STATUSES else "unknown"] += 1
            r = row.get("context_recovery_status")
            if r is not None:
                recovery[r if isinstance(r, str) and r in {"completed", "failed", "cancelled", "pending", "retrying"} else "unknown"] += 1
            transport = row.get("transport_timing")
            transport = transport if isinstance(transport, dict) else {}
            # Completed rows store nested transport_timing; an abandoned request
            # may store its last immutable receipt at top level instead.
            req_id = transport.get("request_id", row.get("request_id"))
            if valid_id(req_id):
                ids[req_id] += 1
            else:
                no_id += 1
            for key in ("inference_latency_ms", "action_slices_duration_ms", "action_overrun_ms"):
                metrics[key].append(row.get(key))
            for key in ("request_bytes", "response_bytes"):
                metrics[key].append(transport.get(key, row.get(key)))
            server = transport.get("server_timing", row.get("server_timing"))
            if isinstance(server, dict):
                metrics["server_total_ms"].append(server.get("server_total_ms"))
    return {"lines": total, "malformed_lines": malformed, "rows_without_id": no_id,
            "distinct_request_ids": len(ids), "duplicate_request_rows": sum(n-1 for n in ids.values()),
            "action_statuses": dict(action), "inference_statuses": dict(inference),
            "context_recovery_statuses": dict(recovery),
            "metrics": {k: distribution(v) for k, v in metrics.items()}}, ids


def overlap(server_ids, client_ids):
    return {"distinct_exact_id_matches": len(server_ids.keys() & client_ids.keys()),
            "server_only_ids": len(server_ids.keys() - client_ids.keys()),
            "client_only_ids": len(client_ids.keys() - server_ids.keys()),
            "unique_on_both_sides": sum(server_ids[k] == client_ids[k] == 1 for k in server_ids.keys() & client_ids.keys())}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path)
    parser.add_argument("--client", type=Path, action="append", default=[])
    args = parser.parse_args(argv)
    if args.server is None and not args.client:
        parser.error("at least one server or client file is required")
    report = {"scope": "Only supplied excerpts; missing and truncated observations are not zeros. HTTP and executed-status counts do not measure gameplay success."}
    if args.server:
        with args.server.open(encoding="utf-8", errors="replace") as stream:
            report["server"], server_ids = summarize_server(stream)
    if args.client:
        from contextlib import ExitStack
        with ExitStack() as stack:
            streams = [stack.enter_context(path.open(encoding="utf-8", errors="replace")) for path in args.client]
            report["client"], client_ids = summarize_client(streams)
        if args.server:
            report["request_id_overlap"] = overlap(server_ids, client_ids)
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
