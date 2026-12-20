"""Owner-dispatched RunPod v2 operations. Never log response bodies or account identifiers."""
import json, os, re, sys, time, uuid, urllib.error, urllib.request, urllib.parse
from datetime import datetime, timezone, timedelta
from decimal import Decimal
NAME='lumine2-fnaf'
GPU='NVIDIA GeForce RTX 4090'
DC='EU-RO-1'
REPO='ghcr.io/ilayz/lumine2-fnaf@'
IMAGE=REPO+os.getenv('IMAGE_DIGEST','')
REGISTRY=os.getenv('LUMINE2_REGISTRY_AUTH_ID','')
LEGACY='runpod/pytorch:1.0.7-cu1300-torch291-ubuntu2404-cluster'
CAP=Decimal('0.89')
class Guard(Exception):pass
def require(flag,reason):
    if not flag:raise Guard(reason)
class Direct(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):return None
def api(path,body=None,*,timeout=45):
    key=os.environ['RUNPOD_API_KEY'].strip()
    require(key,'Missing RunPod secret')
    req=urllib.request.Request('https://api.runpod.io/v2/'+path,
        headers={'Authorization':'Bearer '+key,'Content-Type':'application/json'},
        data=None if body is None else json.dumps(body).encode())
    with urllib.request.build_opener(Direct).open(req,timeout=timeout) as response:
        return json.loads(response.read() or b'{}',parse_float=Decimal)
def find(*,timeout=45,pages=20):
    path='pods'; found=[]
    for _ in range(pages):
        page=api(path,timeout=timeout)
        found.extend(p for p in page['pods'] if p['name']==NAME)
        if not page['pagination']['hasNextPage']:
            require(len(found)<=1,'Ambiguous Pod name')
            return found[0] if found else None
        path='pods?'+urllib.parse.urlencode({'cursor':page['pagination']['nextCursor']})
    raise Guard('Incomplete inventory')
def catalog():
    page=api('catalog/gpus?include=AVAILABILITY&product=POD&cloud=SECURE&count=1&countryCodes=RO&minCudaVersion=13.0&minVcpuCountPerGpu=6&minRamPerGpu=32')
    gpu=next((x for x in page['gpus'] if x['id']==GPU),None)
    require(gpu and gpu['secure'],'GPU unavailable')
    require(0<gpu['price']['secure']<=CAP,'Unknown or excessive catalog price')
    require(any(d['id']==DC and d['availability'] in ('HIGH','MEDIUM','LOW') for d in gpu['dataCenters']),'No matching stock')
ACTIVE = {'RUNNING', 'PROVISIONING', 'STARTING'}

def pinned(image):
    return bool(re.fullmatch(re.escape(REPO)+r'sha256:[a-f0-9]{64}', image))

def matches(p, pending=False, cleanup=False):
    image=p.get('image','')
    if cleanup:
        if image!=LEGACY and not pinned(image):return False
    elif image!=IMAGE or not pinned(image):return False
    placement = p.get('dataCenterId')
    if placement != DC and not (pending and placement is None and p['status'] in {'PROVISIONING','STARTING'}):
        return False
    return p['name']==NAME and p['cloud']=='SECURE' and p['gpu']['id']==GPU and p['gpu']['count']==1 and p['ports']==['22/tcp']
def path(p):
    require(re.fullmatch('[a-zA-Z0-9_-]+',p['id']),'Invalid pod identifier')
    return 'pods/'+p['id']
def verify(route, until):
    # Retry only missing placement. Never repeat a billable request.
    actual = None
    try:
        for attempt in range(7):
            actual = api(route)
            require(actual['status'] in ACTIVE, 'Inactive Pod')
            require(actual.get('locked') is False, 'Pod is locked or lock state is unknown')
            require(matches(actual, pending=True), 'Unexpected Pod profile')
            require((actual.get('registry') or '') == REGISTRY, 'Unexpected registry credential binding')
            require(0 < actual['cost'] <= CAP, 'Unexpected price')
            end = datetime.fromisoformat(actual['stopAt'].replace('Z','+00:00'))
            require(datetime.now(timezone.utc) < end <= until, 'Invalid deadline')
            if actual.get('dataCenterId') == DC:
                return
            require(attempt < 6, 'Placement timed out')
            time.sleep(5)
    except Exception:
        if isinstance(actual, dict) and (actual.get('locked') is True or actual.get('status') in ('EXITED','ERROR','TERMINATED')
                                         or 'stop' not in actual.get('actions', ['stop'])):
            raise Guard('Verification failed and stop unavailable. Check console immediately.') from None
        try:
            api(route+'/action', {'action':'stop'})
        except Exception:
            raise Guard('Stop unconfirmed. Check console immediately.') from None
        raise Guard('Verification failed. Stop requested. Check console.') from None

def recover_create(attempt_id):
    # The POST may have landed. Never repeat it or stop a pod by name alone.
    for attempt in range(3):
        try:
            candidate = find_for_recovery()
            if candidate and candidate.get('image') == IMAGE and (
                candidate.get('env') or {}
            ).get('LUMINE2_CREATE_ATTEMPT') == attempt_id:
                if candidate.get('status') == 'EXITED':
                    raise Guard('Create response lost. Matching Pod is stopped; check storage in console.')
                if candidate.get('status') in ACTIVE and candidate.get('locked') is False and 'stop' in candidate.get('actions', ()):
                    try:
                        api(path(candidate)+'/action', {'action':'stop'}, timeout=8)
                    except Exception:
                        raise Guard('Create response lost and stop unconfirmed. Check console immediately.') from None
                    raise Guard('Create response lost. Stop requested for matching Pod; verify in console.')
        except Guard:
            raise
        except (OSError, ValueError):
            pass
        if attempt < 2:
            time.sleep(2)
    raise Guard('Create response lost; no safely stoppable matching Pod was confirmed. Check console immediately; do not retry.') from None


def find_for_recovery():
    # Bound this best-effort lookup even on accounts with long inventories.
    return find(timeout=8, pages=3)


def operate(op,confirm):
    require(op in ['deploy','resume','status','stop','terminate'],'Unknown operation')
    require(confirm==op+' '+NAME,'Confirmation mismatch')
    if op in ('deploy','resume'):
        require(pinned(IMAGE),'Set LUMINE2_IMAGE_DIGEST to a published sha256 digest')
        require(not REGISTRY or re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', REGISTRY),
                'Invalid LUMINE2_REGISTRY_AUTH_ID (use the credential ID, not a token)')
    p=find()
    if op=='status':
        print('Absent' if not p else 'Running' if p['status']=='RUNNING' else 'Stopped' if p['status']=='EXITED' else 'Other state')
        if p: print('Matches expected profile:',matches(p),'Timer present:',bool(p.get('stopAt')))
        return
    if op=='deploy':require(p is None,'Pod already exists')
    else:
        require(p and matches(p, pending=op=='stop', cleanup=op in ('stop','terminate')),'Expected Pod missing or profile mismatch')
        if op=='stop':
            require(p['status'] in ACTIVE, 'Stop requires RUNNING, PROVISIONING or STARTING')
        action='start' if op=='resume' else op
        require(action in p['actions'], 'Transition unavailable in current Pod state')
    if op in ['terminate','resume']:require(p['status']=='EXITED','Requires a stopped Pod')
    if op=='resume':
        require(p.get('locked') is False,'Pod is locked or lock state is unknown')
        require((p.get('registry') or '') == REGISTRY, 'Registry credential binding differs; check console')
    if op in ['stop','terminate']:
        api(path(p)+'/action',{'action':op})
        print('Request accepted. Verify state in console.')
        return
    catalog()
    until=(datetime.now(timezone.utc)+timedelta(minutes=118)).replace(microsecond=0)
    stamp=until.isoformat().replace('+00:00','Z')
    if op=='deploy':
        attempt_id = uuid.uuid4().hex
        registry = {'registry': REGISTRY} if REGISTRY else {}
        try:
            p=api('pods',dict(name=NAME,image=IMAGE,cloud='SECURE',dataCenterIds=[DC],
              gpu=dict(id=GPU,count=1,minCudaVersion='13.0',minVcpuCountPerGpu=6,minRamPerGpu=32),
              disk=30,mounts=dict(persistent=dict(size=80,path='/workspace')),
              env=dict(LUMINE2_CREATE_ATTEMPT=attempt_id),
              ports=['22/tcp'],startSsh=True,startJupyter=False,stopAt=stamp,**registry))
            path(p)
        except urllib.error.HTTPError as error:
            if error.code not in (408, 429) and error.code < 500:
                raise
            recover_create(attempt_id)
        except (OSError, ValueError, Guard, TypeError, KeyError):
            recover_create(attempt_id)
    else:api(path(p)+'/action',dict(action='start',stopAt=stamp))
    verify(path(p),until)
    print('Placement, reported rate and timer verified.')
if __name__=='__main__':
    try:operate(os.environ['OP'],os.environ['CONFIRM'])
    except Guard as e:sys.exit(str(e))
    except urllib.error.HTTPError as e:sys.exit('RunPod HTTP '+str(e.code)+'. Check console before retrying.')
    except Exception:sys.exit('RunPod response or transport error. Check console immediately before retrying.')
