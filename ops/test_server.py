import json
import unittest
from unittest.mock import patch
import probe


class Startup(unittest.TestCase):
    @patch('probe.request')
    def test_health(self, request):
        for status, engine, busy, expected in [('ok','sash',False,True), ('ok','sash',True,False),
                ('ok','sash',None,False), ('busy','sash',False,False), ('ok','other',False,False)]:
            request.return_value = json.dumps(dict(status=status, engine=engine, busy=busy))
            self.assertEqual(probe.ready(), expected)
            request.assert_called_with('/health')

    @patch('probe.request')
    def test_bad_health_schema(self, request):
        for health in ([], {'status':'ok','engine':'sash'}, {'status':'ok','engine':'sash','busy':0}):
            request.return_value = json.dumps(health)
            self.assertFalse(probe.ready())
