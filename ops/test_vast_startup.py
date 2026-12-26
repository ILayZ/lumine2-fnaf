"""CPU-only checks of the Vast startup's filesystem and command contract."""
import os
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).with_name('vast_onstart.sh').resolve()


class VastStartup(unittest.TestCase):
    def test_unique_private_full_log_path(self):
        with tempfile.TemporaryDirectory() as temp:
            # Sourcing only defines functions; this doesn't touch /workspace,
            # contact any service, inspect GPU hardware or start sshd.
            result = subprocess.run(['bash', '-c', 'source "$1"; new_session_log "$2"; new_session_log "$2"',
                                     'test', str(SCRIPT), temp], check=True, text=True, capture_output=True)
            paths = [Path(p) for p in result.stdout.splitlines()]
            self.assertEqual(len(paths), 2)
            self.assertNotEqual(paths[0], paths[1])
            for path in paths:
                self.assertEqual(path.parent, Path(temp))
                self.assertEqual(path.suffix, '.jsonl')
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(path.stat().st_uid, os.getuid())
                self.assertEqual(path.stat().st_size, 0)

    def test_shell_syntax(self):
        subprocess.run(['bash', '-n', str(SCRIPT)], check=True)

    def test_idle_only_when_pinned_busy_flag_is_false(self):
        class Handler(BaseHTTPRequestHandler):
            value = {'engine': 'sash', 'status': 'ok', 'busy': False}
            status = 200
            def do_GET(self):
                self.send_response(self.status)
                self.end_headers()
                self.wfile.write(json.dumps(self.value).encode())
            def log_message(self, *_): pass
        with ThreadingHTTPServer(('127.0.0.1',0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                def check(expected):
                    result = subprocess.run(['bash','-c','source "$1"; sash_idle "$2"','test',str(SCRIPT),str(server.server_port)], capture_output=True)
                    self.assertEqual(result.returncode == 0, expected)
                check(True)
                Handler.value['busy'] = True
                check(False)
                del Handler.value['busy']
                check(False)
                Handler.value['busy'] = False
                Handler.status = 302
                check(False)
            finally:
                server.shutdown()
                thread.join(2)
