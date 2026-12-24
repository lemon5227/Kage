"""int8.py IN OUT : block-of-32 int4 weights -> int8 per row, which the Neural Engine handles itself."""
import sys,pathlib,numpy as np
from ai_edge_litert.litert_model import litert_model as ir
from ai_edge_litert.aot.vendors.apple_coreai.core import dtypes,quantization as q
m=ir.Model.load_from_file(sys.argv[1]); g=m.subgraphs[0]; n=0; err=[]
for o in g.ops:
    if o.name!='FULLY_CONNECTED': continue
    t=o.inputs[1]
    if type(t.quantization).__name__!='BlockWiseQuantization': continue
    p=q.params_of(t); a=dtypes.constant_array(t); f=np.asarray(q.dequantize_array(a,p,np.float32),np.float32).reshape(t.shape)
    s=np.abs(f).max(1)/127; s[s==0]=1; w=np.clip(np.round(f/s[:,None]),-127,127).astype(np.int8)
    err.append(np.linalg.norm(w*s[:,None]-f)/np.linalg.norm(f))
    c=g.add_tensor(element_type=ir.ElementType.INT8,shape=t.shape,name=t.name[-40:]+f'_i8_{n}',weights=w,quantization=ir.PerChannelQuantization(scales=s.astype(np.float32),zero_points=np.zeros(len(s),np.int64),quantized_dimension=0))
    o.set_input(1,c); n+=1
while g.dce(): pass
pathlib.Path(sys.argv[2]).write_bytes(m.serialize()); print('replaced',n,'weight error',np.max(err))
