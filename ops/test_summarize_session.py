import json
import unittest
from summarize_session import summarize_server, summarize_client, overlap, distribution

A = 'a' * 32
B = 'b' * 32


class Telemetry(unittest.TestCase):
    def test_partial_stdout(self):
        rows = [
            f"[20:01:01] {{'event': 'request', 'request_id': '{A}', 'generated_token_ids': [1, 2,",
            'INFO:     127.0.0.1:22 - "POST /v1/chat/completions HTTP/1.1" 200 OK',
            "[20:01:02] {'event': 'overflow', 'recoverable': True, 'kv_fill': 32000, 'n_new_tokens': 1050, 'max_len': 32768, 'cached_turns': 57}",
            "[20:01:02] {'event': 'clear_action_frames', 'source': 'overflow', 'actions_cleared': 50, 'prefix_turns': 7, 'kv_after': 4100}",
            "[20:01:03] {'event': 'clear_action_frames', 'source': 'reasoning_new_thought', 'actions_cleared': 20}",
            "[20:01:04] {'event': 'reset', 'source': 'api'}",
            "[20:01:05] {'event': 'overflow', 'recoverable': False, 'kv_fill': 0,",
            "[20:01:06] {[]: 1}",
        ]
        summary, ids = summarize_server(rows)
        self.assertEqual(summary['truncated_request_events'], 1)
        self.assertEqual(summary['malformed_structured_lines'], 2)
        self.assertEqual(summary['chat_http_statuses'], {'200': 1})
        self.assertEqual(summary['overflow_recoverability'], {'recoverable': 1})
        self.assertEqual(summary['metrics']['over_limit_tokens']['max'], 282)
        self.assertEqual(summary['metrics']['actions_cleared_on_overflow']['n'], 1)
        self.assertEqual(summary['metrics']['request_total_ms'], {'n': 0})
        self.assertEqual(ids, {A: 1})
        self.assertNotIn(A, json.dumps(summary))

    def test_jsonl_and_privacy(self):
        rows = [json.dumps(dict(event='request', request_id=A, total_ms=100, secret='hidden')),
                json.dumps(dict(event='request', request_id=A, total_ms=200)),
                json.dumps(dict(event='raw private string', request_id=B)),
                json.dumps(dict(event='reset', source='private-text'))]
        summary, ids = summarize_server(rows)
        self.assertEqual(summary['metrics']['request_total_ms']['p50'], 150)
        self.assertEqual(summary['duplicate_request_events'], 1)
        self.assertEqual(summary['reset_sources'], {'other': 1})
        for secret in ('hidden', A, B, 'raw private string', 'private-text'):
            self.assertNotIn(secret, json.dumps(summary))
        self.assertEqual(ids, {A: 2})

    def test_client_nested_timing_and_overlap(self):
        rows = [json.dumps(dict(action_status='executed', inference_status='completed',
                    transport_timing=dict(request_id=A, server_timing=dict(server_total_ms=250)),
                    inference_latency_ms=420, raw_output='private-raw-output', processed_frame='secret-image')),
                json.dumps(dict(action_status='cancelled', inference_status='cancelled', request_id=B)),
                json.dumps(dict(action_status='unknown-private-text', inference_latency_ms=float('nan'))),
                '{"partial":']
        summary, ids = summarize_client([rows])
        self.assertEqual(summary['action_statuses'], {'executed': 1, 'cancelled': 1, 'unknown': 1})
        self.assertEqual(summary['malformed_lines'], 1)
        self.assertEqual(summary['metrics']['server_total_ms']['p50'], 250)
        self.assertEqual(summary['metrics']['inference_latency_ms']['n'], 1)
        self.assertEqual(overlap({A: 2}, ids), dict(distinct_exact_id_matches=1, server_only_ids=0, client_only_ids=1, unique_on_both_sides=0))
        for secret in (A, B, 'private-raw-output', 'secret-image', 'unknown-private-text'):
            self.assertNotIn(secret, json.dumps(summary))

    def test_missing_nonfinite_negative_and_boolean_are_not_samples(self):
        self.assertEqual(distribution([None, True, float('inf'), -1]), {'n': 0})
        self.assertEqual(distribution([0, 10, 20])['p95'], 20)
        self.assertEqual(distribution([1e308, 1e308])['p50'], 1e308)
        self.assertEqual(distribution([10**1000]), {'n': 0})
