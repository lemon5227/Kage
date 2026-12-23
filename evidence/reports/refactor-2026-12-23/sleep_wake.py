import sys,time,json,subprocess,logging,os
sys.path.insert(0,'.'); logging.basicConfig(level=logging.INFO,format='%(message)s')
from core.local_model_runtime import LocalModelRuntime
from core.model_provider import OpenAICompatibleProvider
from core.intent import LOCAL_PROMPT
from core.prompt_builder import RULES
from core.tool_catalog import RESIDENT
r=LocalModelRuntime(sys.argv[1],lambda i:None)
tools=[*RESIDENT] if isinstance(RESIDENT,list) else list(RESIDENT.values())
r.prompts.register(0,'intent',lambda:([{'role':'system','content':LOCAL_PROMPT}],[])); r.prompts.register(1,'tasks',lambda:([{'role':'system','content':RULES}],tools))
print(r.start({'model_path':'~/.kage/models/agents-a1-4b/Agents-A1-4B-Q4_K_M.gguf','port':18195,'presence_penalty':1.1,'sleep_after_minutes':0.02}).ok)
m=OpenAICompatibleProvider('local','local-model','http://127.0.0.1:18195/v1')
def ask(tag):
    t=time.time(); a=m.generate([{'role':'system','content':LOCAL_PROMPT},{'role':'user','content':'明天有会吗'}],max_tokens=3,temperature=0); t1=time.time()
    b=m.generate([{'role':'system','content':RULES},{'role':'user','content':'下载文件夹里有什么'}],tools=tools,max_tokens=60,temperature=0); print(tag,a.text,round(t1-t,2),'s |',b.tool_calls or b.text,round(time.time()-t1,2),'s',b.error)
ask('first'); ask('again'); pid=r._proc.pid; print(subprocess.run(['footprint','-p',str(pid)],capture_output=True,text=True).stdout.split('Footprint')[1][:12])
r.sleep_if_unused(); time.sleep(2); print('slept',r.sleep_if_unused(),r.status()['status'],r.is_running()); ask('after sleep')
r.stop(); print(r.status()['status'], r.wake()); print({f:os.path.getsize(os.path.join(sys.argv[1],'cache/prompts',f))//2**20 for f in os.listdir(os.path.join(sys.argv[1],'cache/prompts'))})
