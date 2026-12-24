"""Look inside a GGUF file without running it: metadata, chat template, bytes that belong to no tensor."""
import sys,struct,os,re,json,difflib,urllib.request,math
f=open(sys.argv[1],'rb'); size=os.path.getsize(sys.argv[1])
T={0:'B',1:'b',2:'H',3:'h',4:'I',5:'i',6:'f',7:'?',10:'Q',11:'q',12:'d'}
rd=lambda c:struct.unpack('<'+c,f.read(struct.calcsize('<'+c)))[0]
def st():
    n=rd('Q'); assert n<50_000_000; return f.read(n).decode('utf8','replace')
def val(t):
    if t==8: return st()
    if t==9:
        et,n=rd('I'),rd('Q')
        return [val(et) for _ in range(n)]
    return rd(T[t])
assert f.read(4)==b'GGUF'; ver=rd('I'); nt,nk=rd('Q'),rd('Q'); kv={}
for _ in range(nk):
    k=st(); kv[k]=val(rd('I'))
ts=[]
for _ in range(nt):
    n=st(); d=[rd('Q') for _ in range(rd('I'))]; ts.append((n,d,rd('I'),rd('Q')))
al=kv.get('general.alignment',32); start=(f.tell()+al-1)//al*al
print('version',ver,'tensors',nt,'arch',kv.get('general.architecture'),'size',size)
for k,v in kv.items():
    if k.startswith('tokenizer.chat_template'): continue
    print('  ',k,'=',(f'[{len(v)}]' if isinstance(v,list) else str(v)[:140]))
# gaps between tensors: every block length against the bits per weight of its type
o=sorted(ts,key=lambda t:t[3]); by={}
for a,b in zip(o,o[1:]+[('END',[0],-1,size-start)]):
    by.setdefault(a[2],[]).append(((b[3]-a[3])*8/math.prod(a[1]),a[0],b[3]-a[3]))
for t,r in by.items():
    r.sort(); print(f'type {t}: {len(r)} tensors, bits/weight {r[0][0]:.4f}..{r[-1][0]:.4f}, largest {r[-1][1]} | last tensor' if o[-1][2]==t else f'type {t}: {len(r)} tensors, bits/weight {r[0][0]:.4f}..{r[-1][0]:.4f}, widest {r[-1][1]}')
print('last tensor',o[-1][:3],'block bytes',size-start-o[-1][3])
f.seek(max(start,size-64)); print('tail',f.read()[-32:].hex())
odd=[x for x in kv.get('tokenizer.ggml.tokens',[]) if re.search(r'https?://|powershell|curl |/bin/|\.exe\b',x)]; print('odd tokens',odd[:10])
bad=re.compile(r'https?://|curl|wget|powershell|\.exe|\.sh\b|/bin/|base64|sudo|chmod|eval\(|exec|download|install|ignore (all|previous)|__\w+__|[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]|[\U000e0000-\U000e007f]',re.I)
for k in kv:
    if not k.startswith('tokenizer.chat_template'): continue
    t=kv[k]; out=sys.argv[2]+'.'+k.split('.')[-1]+'.jinja' if isinstance(t,str) else None
    if out: open(out,'w').write(t)
    t=t if isinstance(t,str) else str(t)
    print(k,len(t),'chars, suspicious:',[(m.group(0),t[max(0,m.start()-50):m.end()+50]) for m in bad.finditer(t)][:8])
    strings=re.findall(r"'((?:[^'\\]|\\.){25,})'|\"((?:[^\"\\]|\\.){25,})\"",t); pass
    for ref in sys.argv[3:]:
        try: r=urllib.request.urlopen(urllib.request.Request(ref,headers={'User-Agent':'Mozilla/5.0'}),timeout=20).read().decode()
        except Exception as e: print('  ref',ref,e); continue
        if ref.endswith('.json'): r=json.loads(r).get('chat_template') or ''
        d=[l for l in difflib.unified_diff(r.splitlines(),t.splitlines(),lineterm='',n=0) if l[:1] in '+-' and l[:3] not in('+++','---')]
        print('  versus',ref.split('huggingface.co/')[-1],':',len(d),'changed lines'); [print('     ',l[:220]) for l in d[:40]]
