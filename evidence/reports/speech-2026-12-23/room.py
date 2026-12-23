import numpy as np,wave,glob
q=np.frombuffer(wave.open('quiet.wav').readframes(10**9),np.int16).astype(float); q=q[len(q)//2:]
rng=np.random.default_rng(0); h=rng.normal(size=4800)*np.exp(-np.arange(4800)/900.); h=0.25*h/np.sqrt((h**2).sum()); h[0]=1
for f in sorted(glob.glob('set/*.wav')):
    w=wave.open(f); x=np.frombuffer(w.readframes(10**9),np.int16).astype(float)
    x=np.convolve(x,h); act=np.abs(x)>300; x*=350/np.sqrt((x[act]**2).mean())
    x+=np.resize(q,len(x))+rng.normal(size=len(x))*25
    o=wave.open(f.replace('set/','room/'),'wb');o.setnchannels(1);o.setsampwidth(2);o.setframerate(16000);o.writeframes(np.clip(x,-32768,32767).astype(np.int16).tobytes())
