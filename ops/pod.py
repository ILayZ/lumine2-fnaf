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
RETEST_NAME='lumine2-fnaf-retest'
RETEST_IMAGE=REPO+'sha256:774d3ba83895b99532d0adb4f978cc25e5c2b8d5b2dfe84829663fbbb4cb202c'
RETEST_SCRIPT_URL=('https://raw.githubusercontent.com/ILayZ/lumine2-fnaf/'
                   'ba40d1776e1537fd681fb0990c9c9b8ffc745978/ops/entrypoint.sh')
RETEST_SCRIPT_SHA='cacbb5be71e00d0203e99deb0cd39e7f48f33d361a5019c2ec3087a440e44d71'
RETEST_ENTRYPOINT=['/bin/bash','-c']
RETEST_CMD=[
    'set -euo pipefail; umask 077; script=$(mktemp /run/lumine2-start.XXXXXX); '
    'curl --proto =https --max-time 30 --fail --silent --show-error '
    f'{RETEST_SCRIPT_URL} -o "$script"; '
    'actual=$(sha256sum "$script"); '
    f'[[ ${{actual%% *}} == {RETEST_SCRIPT_SHA} ]]; '
    'install -d -m 755 /workspace; '
    'exec /usr/bin/tini -s -g -- /bin/bash "$script"'
]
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
def find(name=NAME,*,timeout=45,pages=20):
    path='pods'; found=[]
    for _ in range(pages):
        page=api(path,timeout=timeout)
        found.extend(p for p in page['pods'] if p['name']==name)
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

def matches(p, pending=False, cleanup=False, *, name=NAME, expected_image=None):
    image=p.get('image','')
    if cleanup:
        if image!=LEGACY and not pinned(image):return False
    elif image!=(expected_image or IMAGE) or not pinned(image):return False
    placement = p.get('dataCenterId')
    if placement != DC and not (pending and placement is None and p['status'] in {'PROVISIONING','STARTING'}):
        return False
    return p['name']==name and p['cloud']=='SECURE' and p['gpu']['id']==GPU and p['gpu']['count']==1 and p['ports']==['22/tcp']
def path(p):
    require(re.fullmatch('[a-zA-Z0-9_-]+',p['id']),'Invalid pod identifier')
    return 'pods/'+p['id']
def verified_retest_config(p):
    mounts=p.get('mounts') or {}
    return (p.get('entrypoint')==RETEST_ENTRYPOINT and p.get('cmd')==RETEST_CMD
            and p.get('disk')==50 and isinstance(mounts,dict)
            and not any(mounts.values()))

def verify(route, until, *, name=NAME, expected_image=None, retest=False):
    # Retry only missing placement. Never repeat a billable request.
    actual = None
    try:
        for attempt in range(7):
            actual = api(route)
            require(actual['status'] in ACTIVE, 'Inactive Pod')
            require(actual.get('locked') is False, 'Pod is locked or lock state is unknown')
            require(matches(actual, pending=True, name=name, expected_image=expected_image), 'Unexpected Pod profile')
            require((actual.get('registry') or '') == REGISTRY, 'Unexpected registry credential binding')
            if retest:
                require(verified_retest_config(actual), 'Unexpected startup override or storage')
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

def recover_create(attempt_id, *, name=NAME, expected_image=None):
    # The POST may have landed. Never repeat it or stop a pod by name alone.
    for attempt in range(3):
        try:
            candidate = find_for_recovery(name)
            if candidate and candidate.get('image') == (expected_image or IMAGE) and (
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


def find_for_recovery(name=NAME):
    # Bound this best-effort lookup even on accounts with long inventories.
    return find(name,timeout=8, pages=3)


PULL_NOTE='Image pull and startup are not verified; check the RunPod console and stop the Pod if the pull fails.'

def registry_config():
    require(not re.match(r'gh[a-z]_|github_pat_', REGISTRY, re.IGNORECASE),
            'LUMINE2_REGISTRY_AUTH_ID looks like a GitHub token; use the RunPod credential ID and revoke the token')
    require(not REGISTRY or re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', REGISTRY),
            'Invalid LUMINE2_REGISTRY_AUTH_ID (use the credential ID, not a token)')
    return {'registry': REGISTRY} if REGISTRY else {}


def run_retest(confirm):
    require(confirm=='retest '+RETEST_NAME,'Confirmation mismatch')
    require(IMAGE==RETEST_IMAGE,'Configured digest does not match the reviewed retry image')
    registry=registry_config()
    old=find()
    require(old is None or old.get('status')=='EXITED','Original pod must be stopped')
    require(find(RETEST_NAME) is None,'Retry pod already exists; do not create another')
    catalog()
    until=(datetime.now(timezone.utc)+timedelta(minutes=40)).replace(microsecond=0)
    stamp=until.isoformat().replace('+00:00','Z')
    marker=uuid.uuid4().hex
    try:
        p=api('pods',dict(name=RETEST_NAME,image=RETEST_IMAGE,cloud='SECURE',dataCenterIds=[DC],
            gpu=dict(id=GPU,count=1,minCudaVersion='13.0',minVcpuCountPerGpu=6,minRamPerGpu=32),
            disk=50,ports=['22/tcp'],startSsh=True,startJupyter=False,stopAt=stamp,
            entrypoint=RETEST_ENTRYPOINT,cmd=RETEST_CMD,env=dict(LUMINE2_CREATE_ATTEMPT=marker),**registry))
        route=path(p)
    except urllib.error.HTTPError as error:
        if error.code not in (408,429) and error.code<500:
            raise
        recover_create(marker,name=RETEST_NAME,expected_image=RETEST_IMAGE)
    except (OSError,ValueError,Guard,TypeError,KeyError):
        recover_create(marker,name=RETEST_NAME,expected_image=RETEST_IMAGE)
    verify(route,until,name=RETEST_NAME,expected_image=RETEST_IMAGE,retest=True)
    print('Retry placement, disposable disk, startup override, registry binding, price and 40-minute timer verified.')
    print(PULL_NOTE)

def operate(op,confirm):
    if op=='retest':
        return run_retest(confirm)
    require(op in ['deploy','resume','status','stop','terminate'],'Unknown operation')
    require(confirm==op+' '+NAME,'Confirmation mismatch')
    if op in ('deploy','resume'):
        require(pinned(IMAGE),'Set LUMINE2_IMAGE_DIGEST to a published sha256 digest')
        registry=registry_config()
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
    print('Placement, registry binding, reported rate and timer verified.')
    print(PULL_NOTE)
if __name__=='__main__':
    try:operate(os.environ['OP'],os.environ['CONFIRM'])
    except Guard as e:sys.exit(str(e))
    except urllib.error.HTTPError as e:sys.exit('RunPod HTTP '+str(e.code)+'. Check console before retrying.')
    except Exception:sys.exit('RunPod response or transport error. Check console immediately before retrying.')
