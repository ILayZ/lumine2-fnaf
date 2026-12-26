import threading
import tempfile
from pathlib import Path
from urllib.error import URLError
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from fnaf_live import DrainController, Gate, SessionJournal, play, wait_for_idle, health, ROOT, TASK


class Live(unittest.TestCase):
    def setUp(self):
        self.backend = Mock()
        self.event = threading.Event()
        self.g = Gate(self.backend, self.event, lambda: True, time.monotonic()+120)

    def test_release(self):
        self.g.set_key('w', True)
        self.g.set_mouse_button('left', True)
        self.g.stop()
        self.g.stop()
        self.assertEqual(self.backend.set_key.call_args_list, [call('w',True),call('w',False)])
        self.backend.set_mouse_button.assert_called_with('left',False)
        self.assertFalse(self.g.down)

    def test_focus(self):
        self.g.set_key('e', True)
        self.g.focused = lambda: False
        with self.assertRaises(KeyboardInterrupt):
            self.g.move_mouse(2, 4)
        self.backend.move_mouse.assert_not_called()
        self.backend.set_key.assert_called_with('e', False)

    def test_deadline(self):
        self.g.deadline = 0
        with self.assertRaises(KeyboardInterrupt):
            self.g.scroll(1)
        self.backend.scroll.assert_not_called()

    def test_filter(self):
        for key in ['alt','f8','f9','win','esc']:
            self.g.set_key(key,True)
        self.backend.set_key.assert_not_called()

    def test_pending(self):
        from lumine2_client.env.stop_hotkey import StopController
        ctrl = StopController()
        self.g.event = ctrl.event
        pending, finish = threading.Event(), threading.Event()
        def infer():
            pending.set()
            finish.wait(2)
            return 'w'
        def loop():
            try:
                self.g.set_key(ctrl.call(infer),True)
            except KeyboardInterrupt:
                pass
        t = threading.Thread(target=loop)
        t.start()
        self.assertTrue(pending.wait(1))
        self.g.stop()
        t.join(.5)
        finish.set()
        self.assertFalse(t.is_alive())
        self.backend.set_key.assert_not_called()

    def test_abandoned_call_keeps_controller_busy_until_worker_returns(self):
        from lumine2_client.env.stop_hotkey import StopController
        controller = DrainController(StopController())
        started, release = threading.Event(), threading.Event()
        def operation():
            started.set()
            release.wait(5)
        def invoke():
            try:
                controller.call(operation)
            except KeyboardInterrupt:
                pass
        worker = threading.Thread(target=invoke)
        worker.start()
        try:
            self.assertTrue(started.wait(1))
            controller.event.set()
            worker.join(1)
            self.assertFalse(worker.is_alive())
            self.assertTrue(controller.busy)
        finally:
            release.set()
            worker.join(1)
        end = time.monotonic() + 1
        while controller.busy and time.monotonic() < end:
            time.sleep(.005)
        self.assertFalse(controller.busy)

    def test_late_worker_cannot_send_after_stop(self):
        event = threading.Event()
        pending = []
        base = SimpleNamespace(event=event, call=lambda fn, *a, **kw: pending.append((fn, a, kw)))
        controller = DrainController(base)
        operation = Mock()
        controller.call(operation)
        event.set()
        fn, a, kw = pending[0]
        with self.assertRaises(KeyboardInterrupt):
            fn(*a, **kw)
        operation.assert_not_called()
        self.assertFalse(controller.busy)

    def test_idle_wait_handles_busy_and_refused_without_action(self):
        probe = Mock(side_effect=[URLError('connection refused'), 'busy', 'ok'])
        wait_for_idle(self.g, probe, seconds=2)
        self.assertEqual(probe.call_count, 3)
        self.assertEqual(self.backend.mock_calls, [])

    @patch('fnaf_live.build_opener')
    def test_pinned_health_busy_is_separate_from_status(self, opener):
        import json
        # Provide a context-managed response without invoking real network.
        class Response:
            def __init__(self, value): self.value = value
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def read(self, _): return json.dumps(self.value).encode()
        for busy, expected in ((True, 'busy'), (False, 'ok')):
            opener.return_value.open.return_value = Response(dict(engine='sash', status='ok', busy=busy))
            self.assertEqual(health(), expected)
        opener.return_value.open.return_value = Response(dict(engine='sash', status='ok'))
        with self.assertRaises(ValueError):
            health()

    def test_idle_wait_stops_on_focus_loss(self):
        self.g.focused = lambda: False
        probe = Mock()
        with self.assertRaises(KeyboardInterrupt):
            wait_for_idle(self.g, probe)
        probe.assert_not_called()

    def test_idle_wait_rejects_bad_health_or_deadline(self):
        with self.assertRaisesRegex(RuntimeError, 'Unexpected'):
            wait_for_idle(self.g, lambda: 'other')
        with self.assertRaisesRegex(RuntimeError, 'did not become idle'):
            wait_for_idle(self.g, lambda: 'busy', seconds=0)

    def test_unique_arm_paths_and_journal(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = SessionJournal(Path(temp) / 'run')
            p1, p2 = journal.new_arm(), journal.new_arm()
            self.assertNotEqual(p1, p2)
            self.assertEqual(p1.name, 'arm-001.jsonl')
            self.assertEqual(p2.name, 'arm-002.jsonl')
            import json
            records = [json.loads(row) for row in (journal.root / 'events.jsonl').read_text().splitlines()]
            self.assertEqual([r['arm'] for r in records], [1, 2])
            self.assertEqual({r['event'] for r in records}, {'arm_requested'})

    def test_journal_concurrent_appends(self):
        import json
        with tempfile.TemporaryDirectory() as temp:
            journal = SessionJournal(Path(temp) / 'run')
            journal.new_arm()
            workers = [threading.Thread(target=lambda: [journal.event('probe') for _ in range(10)])
                       for _ in range(4)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(2)
                self.assertFalse(worker.is_alive())
            rows = [json.loads(row) for row in (journal.root / 'events.jsonl').read_text().splitlines()]
            self.assertEqual(len(rows), 41)
            self.assertTrue(all(row['arm'] == 1 for row in rows))

    def test_cli(self):
        from lumine2_client import cli
        old = cli.GAME_ROOT
        self.addCleanup(setattr,cli,'GAME_ROOT',old)
        cli.GAME_ROOT = ROOT/'games'
        def check(argv):
            a = cli.parse_args(argv)
            games = cli.list_games()
            cli.select_game(a,games)
            cli.apply_config(a,games)
            self.assertEqual(a.game,'security_breach_en')
            self.assertEqual(a.window_id,123)
            self.assertIn('127.0.0.1:18000',a.model_api_url)
            self.assertFalse(a.no_crop_window)
            self.assertEqual(a.frame_size,'1024x576')
            self.assertEqual(a.execution_data_path, log_path)
        env = SimpleNamespace(GeneralGameEnv=object, inputs=self.backend)
        log_path = Path("execution_data/fnaf-test/arm-001.jsonl")
        with patch("fnaf_live.wait_for_idle") as idle:
            play(cli, SimpleNamespace(main=check),env,cli.StopController(),self.g,
                 SimpleNamespace(task=TASK,monitor=1),123,log_path)
            idle.assert_called_once_with(self.g)
        self.assertIs(env.inputs,self.backend)


if __name__ == '__main__':
    unittest.main()
