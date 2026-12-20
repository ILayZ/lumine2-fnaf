import json
import unittest
from unittest.mock import patch
import probe


class Startup(unittest.TestCase):
    @patch('probe.request')
    def test_health(self, request):
        for status, engine, expected in [('ok','sash',True), ('busy','sash',False), ('ok','other',False)]:
            request.return_value = json.dumps(dict(status=status, engine=engine))
            self.assertEqual(probe.ready(), expected)
            request.assert_called_with('/health')
