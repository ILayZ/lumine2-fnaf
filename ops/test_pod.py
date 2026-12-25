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
    def test_github_token_as_registry_id_does_not_create(self):
        for token in ('ghp_'+'a'*36,'gho_'+'a'*36,'github_pat_'+'a'*82):
            for op in ('deploy','resume'):
                with patch.object(pod,'REGISTRY',token),self.assertRaisesRegex(pod.Guard,'looks like a GitHub token') as caught:
                    self.do(op)
                self.assertNotIn(token,str(caught.exception))
        self.assertFalse(self.changes)
    @patch('builtins.print')
    def test_provisioning_success_says_pull_is_unverified(self,output):
        fake=self.fake
        def placed(path,body=None,*,timeout=45):
            result=fake(path,body,timeout=timeout)
            return dict(result,status='PROVISIONING') if path=='pods/test' else result
        with patch.object(pod,'api',placed):self.do('deploy')
        output.assert_called_with(pod.PULL_NOTE)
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
class Retest(unittest.TestCase):
    def setUp(self):
        helper=Guards('test_lifecycle')
        helper.setUp()
        self.addCleanup(helper.doCleanups)
        self.helper=helper
        self.pin=patch.object(pod,'IMAGE',pod.RETEST_IMAGE)
        self.pin.start()
        self.addCleanup(self.pin.stop)
        self.old=dict(name=pod.NAME,status='EXITED')
        base=helper.fake
        def call(path,body=None,*,timeout=45):
            if path=='pods' and body is None:
                items=[self.old]+([helper.item] if helper.item else [])
                return dict(pods=items,pagination=dict(hasNextPage=False))
            return base(path,body,timeout=timeout)
        api=patch.object(pod,'api',call)
        api.start()
        self.addCleanup(api.stop)

    def launch(self,confirm='retest lumine2-fnaf-retest'):
        pod.operate('retest',confirm)

    def test_create_is_bounded_and_disposable(self):
        self.launch()
        spec,=self.helper.changes
        self.assertEqual(self.old['status'],'EXITED')
        self.assertEqual(spec['name'],pod.RETEST_NAME)
        self.assertEqual(spec['image'],pod.RETEST_IMAGE)
        self.assertEqual(spec['dataCenterIds'],[pod.DC])
        self.assertEqual(spec['ports'],['22/tcp'])
        self.assertEqual(spec['gpu']['count'],1)
        self.assertEqual(spec['disk'],50)
        self.assertNotIn('mounts',spec)
        self.assertIn(pod.RETEST_SCRIPT_SHA,spec['cmd'][0])
        end=pod.datetime.fromisoformat(spec['stopAt'].replace('Z','+00:00'))
        minutes=(end-pod.datetime.now(pod.timezone.utc)).total_seconds()/60
        self.assertGreater(minutes,39)
        self.assertLessEqual(minutes,40)

    def test_retest_private_registry_binding(self):
        with patch.object(pod,'REGISTRY','reg_private'):
            self.launch()
        spec,=self.helper.changes
        self.assertEqual(spec['registry'],'reg_private')
        self.assertEqual(self.helper.item['status'],'RUNNING')

    def test_retest_rejects_bad_registry_before_create(self):
        with patch.object(pod,'REGISTRY','https://ghcr.io'), self.assertRaisesRegex(pod.Guard,'Invalid'):
            self.launch()
        self.assertFalse(self.helper.changes)

    def test_retest_rejects_github_token_before_create(self):
        with patch.object(pod,'REGISTRY','ghp_'+'a'*36), self.assertRaisesRegex(pod.Guard,'looks like a GitHub token'):
            self.launch()
        self.assertFalse(self.helper.changes)

    def test_retest_missing_registry_echo_stops_only_retry(self):
        original=pod.api
        def no_echo(path,body=None,*,timeout=45):
            result=original(path,body,timeout=timeout)
            if path=='pods/test':return dict(result,registry=None)
            return result
        with patch.object(pod,'REGISTRY','reg_private'), patch.object(pod,'api',no_echo):
            with self.assertRaisesRegex(pod.Guard,'Stop requested'):self.launch()
        self.assertEqual(self.helper.changes[-1],{'action':'stop'})
        self.assertEqual(self.helper.item['status'],'EXITED')
        self.assertEqual(self.old,dict(name=pod.NAME,status='EXITED'))

    def test_running_original_blocks_creation(self):
        self.old['status']='RUNNING'
        with self.assertRaisesRegex(pod.Guard,'Original pod must be stopped'):
            self.launch()
        self.assertFalse(self.helper.changes)

    def test_existing_retry_blocks_duplicate(self):
        self.launch()
        with self.assertRaisesRegex(pod.Guard,'Retry pod already exists'):
            self.launch()
        self.assertEqual(len(self.helper.changes),1)

    def test_digest_and_confirmation_are_exact(self):
        with patch.object(pod,'IMAGE',pod.REPO+'sha256:'+'1'*64):
            with self.assertRaisesRegex(pod.Guard,'does not match'):
                self.launch()
        with self.assertRaisesRegex(pod.Guard,'Confirmation mismatch'):
            self.launch('retest lumine2-fnaf')
        self.assertFalse(self.helper.changes)

    def test_missing_timer_stops_only_new_pod(self):
        self.helper.lose_timer=True
        with self.assertRaisesRegex(pod.Guard,'Stop requested'):
            self.launch()
        self.assertEqual(self.helper.changes[-1],{'action':'stop'})
        self.assertEqual(self.helper.item['status'],'EXITED')
        self.assertEqual(self.old,dict(name=pod.NAME,status='EXITED'))

    def test_rejects_nonmatching_override_or_storage(self):
        spec=dict(entrypoint=pod.RETEST_ENTRYPOINT,cmd=pod.RETEST_CMD,disk=50,mounts={})
        self.assertTrue(pod.verified_retest_config(spec))
        for change in (dict(cmd=['something else']),dict(disk=80),
                       dict(mounts={'persistent':{'size':10}})):
            self.assertFalse(pod.verified_retest_config(dict(spec,**change)))

    def test_lost_create_never_repeats(self):
        self.helper.lost_create=True
        with self.assertRaisesRegex(pod.Guard,'matching Pod'):
            self.launch()
        self.assertEqual(len(self.helper.changes),2)
        self.assertEqual(self.helper.changes[-1],{'action':'stop'})
        self.assertEqual(self.old['status'],'EXITED')

if __name__=='__main__':unittest.main()
