import unittest
from unittest.mock import patch
import pod

class Guards(unittest.TestCase):
    def setUp(self):
        image=patch.object(pod,'IMAGE',pod.REPO+'sha256:'+'1'*64)
        image.start()
        self.addCleanup(image.stop)
        registry=patch.object(pod,'REGISTRY','')
        registry.start()
        self.addCleanup(registry.stop)
        self.item=None
        self.rate=.89
        self.lose_timer=False
        self.changes=[]
        mock=patch.object(pod,'api',self.fake)
        mock.start()
        self.addCleanup(mock.stop)
    def fake(self,path,body=None,*,timeout=45):
        if body is not None:self.changes.append(body)
        if path.startswith('catalog/'):
            return dict(gpus=[dict(id=pod.GPU,secure=True,price=dict(secure=pod.Decimal(str(self.rate))),dataCenters=[dict(id=pod.DC,availability='MEDIUM')])])
        if path=='pods' and body is None:
            return dict(pods=[self.item] if self.item else [],pagination=dict(hasNextPage=False))
        if path=='pods':
            self.item=dict(body,id='test',dataCenterId=pod.DC,status='RUNNING',locked=False,actions=['stop','restart','terminate'],cost=pod.Decimal('0.89'))
            if self.lose_timer:self.item['stopAt']=None
            if getattr(self,'lost_create',False):
                if self.lost_create=='wrong':self.item['env']={}
                raise TimeoutError
            if getattr(self,'locked_create',False):self.item['locked']=True
        if path.endswith('/action'):
            self.item['status']={'stop':'EXITED','start':'RUNNING','terminate':'TERMINATED'}[body['action']]
            self.item['actions']={'stop':['start','terminate'],'start':['stop','restart','terminate'],'terminate':[]}[body['action']]
            self.item['stopAt']=body.get('stopAt')
        if path=='pods/test' and getattr(self,'pending',0):
            self.pending-=1
            return dict(self.item,status='PROVISIONING',dataCenterId=None)
        return self.item
    def do(self,op):pod.operate(op,op+' '+pod.NAME)
    def test_missing_pin(self):
        for suffix in ('', 'latest', 'sha256:abc'):
            with patch.object(pod,'IMAGE',pod.REPO+suffix),self.assertRaises(pod.Guard):
                self.do('deploy')
        self.assertFalse(self.changes)
    def test_rotated_pin(self):
        self.do('deploy')
        with patch.object(pod,'IMAGE',pod.REPO+'sha256:'+'2'*64):
            self.do('stop')
            with self.assertRaises(pod.Guard):self.do('resume')
            self.do('terminate')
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
        self.assertEqual(self.item['status'],'EXITED')
    @patch('pod.time.sleep')
    def test_delayed_placement(self,sleep):
        self.pending=6
        self.do('deploy')
        self.assertEqual(sleep.call_count,6)
        self.assertEqual(len(self.changes),1)
        self.do('stop')
        self.pending=1
        self.do('resume')
        self.assertEqual(sleep.call_count,7)
        self.assertEqual(len(self.changes),3)
    @patch('pod.time.sleep')
    def test_placement_timeout(self,sleep):
        self.pending=7
        with self.assertRaisesRegex(pod.Guard,'Stop requested'):self.do('deploy')
        self.assertEqual(sleep.call_count,6)
        self.assertEqual(self.changes[-1],{'action':'stop'})
    def test_explicit_stop_guards(self):
        self.do('deploy')
        self.item.update(status='STARTING',dataCenterId=None,actions=[])
        with self.assertRaisesRegex(pod.Guard,'unavailable'):self.do('stop')
        self.item['actions']=['stop']
        self.do('stop')
        self.item['dataCenterId']=pod.DC
        with self.assertRaisesRegex(pod.Guard,'Stop requires'):self.do('stop')
        self.assertEqual(len(self.changes),2)
    @patch('pod.time.sleep')
    def test_unsafe_placement_no_wait(self,sleep):
        self.pending=3
        self.lose_timer=True
        with self.assertRaises(pod.Guard):self.do('deploy')
        sleep.assert_not_called()
        self.assertEqual(self.changes[-1],{'action':'stop'})
    def test_lost_create_stops_only_identified_pod(self):
        self.lost_create=True
        with self.assertRaisesRegex(pod.Guard,'Stop requested for matching Pod'):self.do('deploy')
        self.assertEqual(self.changes[-1],{'action':'stop'})
        self.assertEqual(len(self.changes),2)
        self.assertEqual(self.item['status'],'EXITED')
    @patch('pod.time.sleep')
    def test_lost_create_does_not_stop_same_name_with_different_marker(self,sleep):
        self.lost_create='wrong'
        with self.assertRaisesRegex(pod.Guard,'no safely stoppable'):self.do('deploy')
        self.assertEqual(len(self.changes),1)
        self.assertEqual(sleep.call_count,2)
    def test_locked_pod_fails_post_check_without_claiming_stop(self):
        self.locked_create=True
        with self.assertRaisesRegex(pod.Guard,'stop unavailable'):self.do('deploy')
        self.assertEqual(len(self.changes),1)
    def test_private_registry_binding_and_cleanup(self):
        with patch.object(pod,'REGISTRY','test_registry'):
            self.do('deploy')
        self.assertEqual(self.changes[0]['registry'],'test_registry')
        self.do('stop')
        with self.assertRaisesRegex(pod.Guard,'binding differs'):self.do('resume')
        with patch.object(pod,'REGISTRY','test_registry'):
            self.do('resume')
        self.do('stop')
        self.do('terminate')
    def test_bad_registry_id_does_not_create(self):
        with patch.object(pod,'REGISTRY','https://ghcr.io'), self.assertRaisesRegex(pod.Guard,'Invalid'):
            self.do('deploy')
        self.assertFalse(self.changes)
    def test_wrong_reported_registry_requests_stop(self):
        fake=self.fake
        def wrong_registry(path,body=None,*,timeout=45):
            result=fake(path,body,timeout=timeout)
            if path=='pods/test':return dict(result,registry='unexpected')
            return result
        with patch.object(pod,'REGISTRY','test_registry'), patch.object(pod,'api',wrong_registry):
            with self.assertRaisesRegex(pod.Guard,'Stop requested'):self.do('deploy')
        self.assertEqual(self.item['status'],'EXITED')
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
        self.assertEqual(self.item['status'],'TERMINATED')
if __name__=='__main__':unittest.main()
