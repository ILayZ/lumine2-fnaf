"""One private JPEG, sequential SASH requests, aggregate output only."""
import base64, json, math, statistics, sys, time, urllib.request
from pathlib import Path
url='http://127.0.0.1:8000'
def request(path,obj=None,*,timeout=120):
    data=None if obj is None else json.dumps(obj).encode()
    req=urllib.request.Request(url+path,data=data,headers={'Content-Type':'application/json'})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=timeout) as resp:
        return resp.read()
def main():
    pic=Path(sys.argv[1]).read_bytes()
    if not pic.startswith(b'\xff\xd8') or len(pic)>3_000_000:raise ValueError('Expected JPEG up to 3 MB')
    prompt=Path(sys.argv[2]).read_text().replace('<thinking_mode>','Adaptive Thinking').replace('<instruction>','Move forward through the arcade corridor.')
    body=dict(messages=[dict(role='system',content=prompt),dict(role='user',content=[dict(type='image_url',image_url=dict(url='data:image/jpeg;base64,'+base64.b64encode(pic).decode()))])],max_tokens=512,action_only=False,stream=False)
    request('/health')
    times=[]; tagged=0
    try:
        for i in range(13):
            request('/reset',{})
            start=time.perf_counter()
            reply=json.loads(request('/v1/chat/completions',body))['choices'][0]['message']['content']
            if i:
                times.append((time.perf_counter()-start)*1000)
                tagged+=int('<|action_start|>' in reply and '<|action_end|>' in reply)
    finally:request('/reset',{})
    print('N=12, action marker pairs=%d, median=%.1f ms, nearest-rank p95=%.1f ms'%(tagged,statistics.median(times),sorted(times)[math.ceil(.95*len(times))-1]))
if __name__=='__main__':main()
