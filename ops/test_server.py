"""Local smoke checks with no GPU, network or /workspace writes."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

class Startup(unittest.TestCase):
    def test_existing_server(self):
        script=Path(__file__).with_name('server.sh').read_text()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            script=script.replace('/workspace',d)
            for name,body in [('curl','echo "$HEALTH"'),('nvidia-smi','touch probe; exit 23')]:
                f=root/name
                f.write_text('#!/bin/sh\n'+body+'\n')
                f.chmod(0o700)
            for engine in ('sash','other'):
                env=dict(os.environ,PATH=d+':'+os.environ['PATH'],
                         HEALTH='{"status":"ok","engine":"'+engine+'"}')
                res=subprocess.run(['bash','-c',script,'server.sh','start'],env=env,
                                   text=True,capture_output=True,timeout=5)
                self.assertEqual(res.returncode,0 if engine=='sash' else 23,res.stderr)
                self.assertEqual((root/'probe').exists(),engine!='sash')
