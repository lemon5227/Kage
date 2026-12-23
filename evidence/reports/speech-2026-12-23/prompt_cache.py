import sys,json,time,urllib.request,datetime
sys.path.insert(0,'.')
import core.prompt_builder as pb
from core.identity_store import IdentityStore
from core.tool_registry import create_default_registry
class Mem:
    def recall(s,q,n_results=5): return []
    bm25_search=vector_search=recall
b=pb.PromptBuilder(identity_store=IdentityStore(),memory_system=Mem(),tool_registry=create_default_registry(memory_system=Mem()),prune_tools=True)
class T(datetime.datetime):
    m=0
    @classmethod
    def now(c,tz=None): return datetime.datetime(2026,12,23,21,30+c.m)
real=pb.datetime
class D: datetime=T
pb.datetime=D
def ask(q,m,h=[]):
    T.m=m; ms,ts=b.build(q,h); r=urllib.request.Request('http://127.0.0.1:18080/v1/chat/completions',json.dumps({'messages':ms,'tools':ts,'max_tokens':1,'cache_prompt':True}).encode(),{'content-type':'application/json'})
    t=time.time(); d=json.loads(urllib.request.urlopen(r,timeout=100).read()); x=d['timings']
    print(b.last_route,q,'tools',len(ts),'total tok',d['usage']['prompt_tokens'],'computed',x['prompt_n'],'ms',round(x['prompt_ms']))
ask('在文稿里找到上周的报告并读给我听',0); ask('在文稿里找到上周的报告并读给我听',0); ask('在文稿里找到上周的报告并读给我听',1); ask('把下载里的截图整理到一个文件夹',1); ask('帮我搜一下今天的科技新闻',1); ask('你觉得我该学什么',1)
