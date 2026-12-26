"""CPU-only checks of the Vast startup's filesystem and command contract."""
import os
import fcntl
import socket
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
            self.assertEqual(Path(temp).stat().st_mode & 0o777, 0o700)
            self.assertEqual(len(paths), 2)
            self.assertNotEqual(paths[0], paths[1])
            for path in paths:
                self.assertEqual(path.parent, Path(temp))
                self.assertEqual(path.suffix, '.jsonl')
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(path.stat().st_uid, os.getuid())
                self.assertEqual(path.stat().st_size, 0)

    def test_symlink_log_dir_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp)
            target = parent / 'target'
            target.mkdir()
            alias = parent / 'alias'
            alias.symlink_to(target, target_is_directory=True)
            result = subprocess.run(['bash','-c','source "$1"; new_session_log "$2"','test',str(SCRIPT),str(alias)], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(list(target.iterdir()), [])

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
                    result = subprocess.run(['bash','-c','source "$1"; sash_idle "$2"','test',str(SCRIPT),str(server.server_port)], capture_output=True, env={**os.environ, 'PYTHONOPTIMIZE':'1'})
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

    def test_existing_startup_lock_blocks_duplicate(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'startup.lock'
            with path.open('w') as active:
                fcntl.flock(active, fcntl.LOCK_EX | fcntl.LOCK_NB)
                check = subprocess.run(['bash','-c','source "$1"; lock_instance "$2"','test',str(SCRIPT),str(path)], capture_output=True)
                self.assertNotEqual(check.returncode, 0)
            check = subprocess.run(['bash','-c','source "$1"; lock_instance "$2"','test',str(SCRIPT),str(path)], capture_output=True)
            self.assertEqual(check.returncode, 0)

    def test_port_already_in_use_fails_before_startup(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            sock.listen()
            port = sock.getsockname()[1]
            check = subprocess.run(['bash','-c','source "$1"; port_free "$2"','test',str(SCRIPT),str(port)], capture_output=True)
            self.assertNotEqual(check.returncode, 0)
