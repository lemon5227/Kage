import asyncio,json,os,subprocess,sys,tempfile,time,statistics as s
from pathlib import Path
import websockets
where,port=sys.argv[1],sys.argv[2]
h=Path(tempfile.mkdtemp(prefix='kage-live-')).resolve()
for f in('Desktop/归档','Documents','Downloads','Pictures'):(h/f).mkdir(parents=True)
for i in range(12):(h/f'Desktop/票据{i}.pdf').write_text('x')
env={**os.environ,'HOME':str(h),'KAGE_TEXT_ONLY':'1','KAGE_NO_TRAY':'1','KAGE_PORT':port}
p=subprocess.Popen([sys.executable,'main.py'],cwd=where,env=env,stdout=open(f'{h}/out','w'),stderr=subprocess.STDOUT)
async def go():
    for _ in range(300):
        try: ws=await websockets.connect(f'ws://127.0.0.1:{port}/ws');break
        except OSError: await asyncio.sleep(.1)
    async def ask(q):
        t=time.perf_counter();await ws.send(json.dumps({'type':'text_input','text':q}))
        seen=[]
        while True:
            m=json.loads(await asyncio.wait_for(ws.recv(),60));seen.append(m.get('type'))
            if m.get('type')=='speech': return (time.perf_counter()-t)*1000,m.get('text')
    await asyncio.sleep(3)
    try:
        print(await ask('现在几点了'))
        r=[await ask(f'把桌面的票据{i}移到归档文件夹') for i in range(12)]
        print('move ms median',round(s.median(x for x,_ in r),1),'max',round(max(x for x,_ in r),1),r[-1][1],len(list((h/'Desktop/归档').iterdir())))
    except Exception as e: print('ERR',type(e),e,open(f'{h}/out').read()[-1500:])
    cpu=lambda:subprocess.run(['ps','-o','rss=,time=','-p',str(p.pid)],capture_output=True,text=True).stdout.split()
    a=cpu();await asyncio.sleep(1);b=cpu();print('rss MB',int(b[0])//1024,'cpu',a[1],b[1],'in 20 s')
asyncio.run(go());t=time.time();p.terminate();p.wait(40);print("exit s",round(time.time()-t,1))
