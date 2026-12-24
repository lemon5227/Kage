# "Hey Kage" + request while somebody else keeps talking (a video), louder or softer than the user
import sys,wave,subprocess,os,numpy as np
sys.path.insert(0,'.')
from core import ears,people
S=sys.argv[1]; people._names=[]
def say(v,t):
    p=S+'/n.wav'; subprocess.run(['say','-v',v,'-o',p,'--data-format=LEI16@16000',t])
    w=wave.open(p); return np.frombuffer(w.readframes(w.getnframes()),np.int16).astype(np.float32)/32768
class Mic:
    def __init__(s,a): s.a=a; s.i=0
    def read(s):
        c=s.a[s.i:s.i+1600]; s.i+=1600
        if len(c)<1600: raise EOFError
        return c
    def clear(s): pass
    def refresh(s): pass
talk=say('Meijia','这个游戏它的重量越高，它会百分比地降低攻速，但是负重量是百分比增加，非常的高，所以我们总是一个负重量，然后打完了这个，捡到一个头子，运气非常好，然后像这个地方的话，献上五颗宝石，现在我们血量就是九百六了，所以回血这个属性是没有用的，我们直接全部卖掉，接着往下走看看有没有别的房间，这里有一个商店，里面的东西都很贵，我们先不买，继续往前走，前面应该就是最后的首领了，大家注意看它的动作，它抬手的时候一定要往旁边躲开。')
rms=lambda a: np.sqrt(np.mean(a[np.abs(a)>.01]**2))
r=ears.load_recognizer(ears.SPEECH_FOLDER/ears.MODEL)
for db in (None,-20,-14,-10,-6):
  for q in ('现在几点了','今天天气怎么样','打开微信给张三发消息说我晚点到'):
    u=np.concatenate([say('Samantha','Hey Kage'),np.zeros(3000),say('Tingting',q)]).astype(np.float32)
    a=np.random.default_rng(0).normal(0,.0003,16000*32).astype(np.float32)
    if db is not None:
        b=talk*rms(u)/rms(talk)*10**(db/20); n=min(len(a),len(b)); a[:n]+=b[:n]
    at=16000*6; a[at:at+len(u)]+=u; end=(at+len(u))/16000
    m=Mic(a); e=ears.KageEars(r,m)
    try:
        while not e.wait_for_wakeword(.3): pass
        woke=m.i/16000; t=e.listen(8); print(db,q,f'| woke {woke-at/16000:.1f}s, ended {m.i/16000-end:+.1f}s |',t[:60])
    except EOFError: print(db,q,'| NEVER ended/woke |',e._text[-40:])
