"""oai.py PORT: speed through the streaming chat API: prose, one long read, one tool call twice (is the prefix reused?)."""
import json,sys,time,urllib.request
P=sys.argv[1]; base=f'http://127.0.0.1:{P}/v1'
def post(body):
    r=urllib.request.Request(base+'/chat/completions',json.dumps(body).encode(),{'Content-Type':'application/json'}); return urllib.request.urlopen(r,timeout=90)
model=json.load(urllib.request.urlopen(base+'/models',timeout=10))['data'][0]['id']
long='\n'.join(f'{i}. 文件报告{i}.txt 修改于上周，大小 {i*37} KB' for i in range(70))
T=json.load(open(sys.argv[2])) if len(sys.argv)>2 else []
def go(tag,msgs,n,tools=None):
    b=dict(model=model,messages=msgs,max_tokens=n,temperature=0,stream=True,stream_options={'include_usage':True},chat_template_kwargs={'enable_thinking':False})
    if tools: b['tools']=tools
    t=time.time(); first=None; text=''; use={}; calls=''
    for line in post(b):
        line=line.decode().strip()
        if not line.startswith('data: {'): continue
        d=json.loads(line[6:]); use=d.get('usage') or use
        for c in d.get('choices',[]):
            x=c.get('delta',{}); s=x.get('content') or x.get('reasoning_content') or ''
            for tc in x.get('tool_calls') or []: s+=(tc['function'].get('name') or '')+(tc['function'].get('arguments') or '')
            if s and first is None: first=time.time()
            text+=s
    e=time.time(); out=use.get('completion_tokens',0); first=first or e
    print(f"{tag:8s} wall {e-t:5.2f} first {first-t:5.2f} in {use.get('prompt_tokens')} out {out} write/s {(out-1)/max(e-first,1e-3):5.1f} read/s {use.get('prompt_tokens',0)/max(first-t,1e-3):5.0f} | {text[:70]!r}",flush=True)
for k in range(2):
    go('prose',[{'role':'user','content':f'写一段两百字的北京旅行建议。{k}'}],120)
    go('read',[{'role':'user','content':f'{k}\n'+long+'\n哪个文件最大？只答文件名'}],12)
if T:
    sys_=[{'role':'system','content':'你是 Kage，用户电脑上的助手。用工具做事。'}]
    for q in ('把下载文件夹里的 report.pdf 移到文稿文件夹','在桌面新建 todo.txt，写上“买牛奶、交水费、取快递”','把桌面的 a.txt 改名叫 b.txt'):
        go('tool',sys_+[{'role':'user','content':q}],80,T)
