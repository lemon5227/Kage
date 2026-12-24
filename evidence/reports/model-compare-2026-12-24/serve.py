import sys,os,subprocess
sys.path.insert(0,'.')
from core.local_model_runtime import LocalModelRuntime
model,port,*extra=sys.argv[1:]
d=os.path.expanduser('/private/tmp/claude-501/s/106894822007/scratchpad/cmp/kage'); os.makedirs(d+'/cache/prompts',exist_ok=True)
r=LocalModelRuntime(d,lambda _:None); cmd=r.build_command('/opt/homebrew/bin/llama-server',model,{'port':int(port)})+extra
print(' '.join(cmd)); subprocess.Popen(cmd,stdout=open(f'{d}/{port}.log','w'),stderr=subprocess.STDOUT,start_new_session=True)
import urllib.request,time
t=time.time()
while time.time()-t<100:
    try:
        if urllib.request.urlopen(f'http://127.0.0.1:{port}/health',timeout=2).status==200: print('healthy',round(time.time()-t,1)); break
    except Exception: time.sleep(.2)
else: print('NOT healthy'); print(open(f'{d}/{port}.log').read()[-1500:])
