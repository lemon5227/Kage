import sys,json,time,wave,glob,re,resource,os
import numpy as np
sys.path.insert(0,'lib'); which=sys.argv[1]
def rd(f): return np.frombuffer(wave.open(f).readframes(10**9),np.int16).astype(np.float32)/32768
D=lambda p:glob.glob(p)[0]
t=time.time()
if which=='x':
    import sherpa_onnx as s; d=D('dl/x/*')
    r=s.OnlineRecognizer.from_transducer(tokens=d+'/tokens.txt',encoder=d+'/encoder.int8.onnx',decoder=d+'/decoder.onnx',joiner=d+'/joiner.int8.onnx',num_threads=2,provider='cpu')
    def run(x):
        st=r.create_stream(); c=time.time()
        for i in range(0,len(x),1600):
            st.accept_waveform(16000,x[i:i+1600])
            while r.is_ready(st): r.decode_stream(st)
        a=time.time(); st.accept_waveform(16000,np.zeros(int(16000*.66),np.float32)); st.input_finished()
        while r.is_ready(st): r.decode_stream(st)
        return r.get_result(st),time.time()-a,time.time()-c
elif which=='sv':
    import sherpa_onnx as s; d=D('dl/sv/*')
    r=s.OfflineRecognizer.from_sense_voice(model=d+'/model.int8.onnx',tokens=d+'/tokens.txt',num_threads=2,use_itn=True,language='auto')
    def run(x):
        a=time.time(); st=r.create_stream(); st.accept_waveform(16000,x); r.decode_stream(st); return st.result.text,time.time()-a,time.time()-a
else:
    from funasr import AutoModel
    m=AutoModel(model="paraformer-zh",vad_model="fsmn-vad",punc_model="ct-punc",disable_update=True,disable_pbar=True)
    def run(x):
        a=time.time(); o=m.generate(input=x); return (o[0]['text'] if o else ''),time.time()-a,time.time()-a
load=time.time()-t; run(rd('set/00_0.wav')); out={}
for c in ('set','room'):
    for f in sorted(glob.glob(c+'/*.wav')):
        x=rd(f)
        out[f]=run(x)
json.dump({'load':load,'rss':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1e6,'out':out},open(which+'.json','w'),ensure_ascii=False)
print(which,'done',flush=True)
