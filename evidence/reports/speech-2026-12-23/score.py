import json,re,statistics as st
T=json.load(open('set/t.json')); R={}
for w in ('x','sv','pf'):
    d=json.load(open(w+'.json')); R[w]=d['out']; print(w,'load',round(d['load'],1),'rss',round(d['rss']))
R['ap']={}
for l in open('ap.txt'):
    m=re.match(r'1 (\S+) (.*) (\S+)$',l)
    if m: R['ap'][m[1]]=(m[2],float(m[3]),float(m[3]))
def n(s):
    s=s.lower().replace('30%','百分之三十').replace('3点','三点').replace('视频儿','视频'); return re.sub(r'[^\w]|_','',s)
def ed(a,b):
    p=list(range(len(b)+1))
    for i,c in enumerate(a,1):
        q=[i]
        for j,e in enumerate(b,1): q.append(min(p[j]+1,q[-1]+1,p[j-1]+(c!=e)))
        p=q
    return p[-1]
for c in ('set','room'):
    for w in R:
        E=N=ok=0;L=[];C=[]
        for i in range(15):
            for v in range(3):
                o=R[w][f'{c}/{i:02d}_{v}.wav']; a,b=n(T[i]),n(o[0]); e=ed(a,b); E+=e;N+=len(a);ok+=e==0;L.append(o[1]);C.append(o[2])
        print(c,w,'CER %.1f%%'%(100*E/N),f'exact {ok}/45','final ms med %d max %d'%(1000*st.median(L),1000*max(L)),'cpu ms',round(1000*st.median(C)))
for i in range(20):
    for w in R:
        s=[R[w][f'{c}/{i:02d}_{v}.wav'][0] for c in ('set','room') for v in range(3)]
        if i>=15 or any(n(q)!=n(T[i]) for q in s): print(i,w,s)
