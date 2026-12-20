import unittest
from unittest.mock import patch
import pod

class Guards(unittest.TestCase):
    def setUp(self):
        self.item=None
        self.rate=.89
        self.lose_timer=False
        self.changes=[]
        mock=patch.object(pod,'api',self.fake)
        mock.start()
        self.addCleanup(mock.stop)
    def fake(self,path,body=None):
        if body is not None:self.changes.append(body)
        if path.startswith('catalog/'):
            return dict(gpus=[dict(id=pod.GPU,secure=True,price=dict(secure=pod.Decimal(str(self.rate))),dataCenters=[dict(id=pod.DC,availability='MEDIUM')])])
        if path=='pods' and body is None:
            return dict(pods=[self.item] if self.item else [],pagination=dict(hasNextPage=False))
        if path=='pods':
            self.item=dict(body,id='test',dataCenterId=pod.DC,status='RUNNING',cost=pod.Decimal('0.89'))
            if self.lose_timer:self.item['stopAt']=None
        if path.endswith('/action'):
            self.item['status']={'stop':'STOPPED','start':'RUNNING','terminate':'DELETED'}[body['action']]
            self.item['stopAt']=body.get('stopAt')
        return self.item
    def do(self,op):pod.operate(op,op+' '+pod.NAME)
    def test_confirm(self):
        with self.assertRaises(pod.Guard):pod.operate('deploy','')
        self.assertFalse(self.changes)
    def test_price(self):
        self.rate=.90
        with self.assertRaises(pod.Guard):self.do('deploy')
        self.assertFalse(self.changes)
    def test_timer(self):
        self.lose_timer=True
        with self.assertRaises(pod.Guard):self.do('deploy')
        self.assertEqual(self.item['status'],'STOPPED')
    def test_lifecycle(self):
        self.do('status')
        self.assertFalse(self.changes)
        self.do('deploy')
        self.assertEqual(self.item['ports'],['22/tcp'])
        for action in ('deploy','terminate','resume'):
            with self.assertRaises(pod.Guard):self.do(action)
        self.do('stop')
        self.do('resume')
        self.assertTrue(self.item['stopAt'])
        self.do('stop')
        self.do('terminate')
        self.assertEqual(self.item['status'],'DELETED')
if __name__=='__main__':unittest.main()
