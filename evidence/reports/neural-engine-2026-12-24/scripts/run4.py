import sys,time,os,re,subprocess,numpy as np
import ai_edge_litert_sdk_apple_coreai as sdk
from ai_edge_litert.compiled_model import CompiledModel
from ai_edge_litert.environment import Environment
from ai_edge_litert.hardware_accelerator import HardwareAccelerator as H
from ai_edge_litert.options import AppleCoreAiComputeUnit as U, AppleCoreAiOptions as AO, Options
kind,path,steps=sys.argv[1],sys.argv[2],int(sys.argv[3])
env=Environment.create(dispatch_library_path=str(sdk.get_dispatch_lib_dir()))
os.makedirs('cache',exist_ok=True)
if kind=='cpu': opt=Options(hardware_accelerators=H.CPU)
else: opt=Options(hardware_accelerators=H.NPU|H.CPU,apple_coreai_options=AO(compute_unit={'ane':U.NEURAL_ENGINE,'gpu':U.GPU}[kind],model_cache_directory=os.path.abspath('cache'),keep_model_cache=True))
t=time.time(); m=CompiledModel.from_file(path,environment=env,options=opt); print(kind,'load',round(time.time()-t,1),'accelerated',m.is_fully_accelerated(),flush=True)
sig=list(m.get_signature_list().items())[0]; key,ports=sig; ins=ports['inputs']; outs=ports['outputs']
I=dict(zip(ins,m.create_input_buffers(0))); O=dict(zip(outs,m.create_output_buffers(0)))
det=m.get_input_tensor_details(key)
shape={k:tuple(det[k]['shape']) for k in ins}; N=shape['tokens'][1]
state={k:np.zeros(shape[k],np.float32) for k in ins if 'cache' in k}
size={k:int(np.prod(shape[k])) for k in state}
rng=np.random.default_rng(0); toks=rng.integers(1000,90000,(steps,N)); hid=[]; times=[]
def gpu(): return int(re.search(r'"Device Utilization %"=(\d+)',subprocess.run(['ioreg','-r','-d','1','-c','IOAccelerator'],capture_output=True,text=True).stdout)[1])
hs=None
for s in range(steps):
    pos=np.arange(s*N,(s+1)*N)
    if 'mask' in shape:
        ms=shape['mask']; mask=np.full(ms,-30000,np.float32)
        for r in range(ms[2]): mask[0,0,r,:pos[r]+1]=0
        I['mask'].write(mask)
    I['tokens'].write(toks[s:s+1].astype(np.int32)); 'input_pos' in I and I['input_pos'].write(pos.astype(np.int32))
    for k,v in state.items(): I[k].write(v)
    t=time.perf_counter(); m.run_by_index(0,list(I.values()),list(O.values()))
    hs=O['hidden'].read(N*2560,np.float32).copy(); times.append(time.perf_counter()-t); hid.append(hs)
    for k in state: state[k]=O[k].read(size[k],np.float32).reshape(shape[k]).copy()
np.save(f'hid_{kind}.npy',np.array(hid)); print(kind,'ms per call',round(np.median(times[2:])*1000,2),'first',round(times[0]*1000,1),'nan',int(np.isnan(hid).sum()),'gpu',gpu())
if os.path.exists('hid_cpu.npy') and kind!='cpu':
    a,b=np.load('hid_cpu.npy').reshape(steps*N,-1),np.array(hid).reshape(steps*N,-1); c=(a*b).sum(1)/np.linalg.norm(a,axis=1)/np.linalg.norm(b,axis=1); print('cosine min',c.min(),'median',np.median(c),'by step',np.round(c[:6],3))
