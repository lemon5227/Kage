"""cut.py SIGNATURE LAYERS OUT.tflite : the first LAYERS layers of the converted Agents-A1 with their weights put back in."""
import mmap,pathlib,re,sys,time
import numpy as np
from ai_edge_litert import schema_py_generated as s
from ai_edge_litert.litert_model import litert_model as ir
sig,layers,out=sys.argv[1],int(sys.argv[2]),sys.argv[3]
P='a1/Section3_TFLiteModel_tf_lite_prefill_decode.tflite'; W='a1/Section4_TFLiteWeights_tf_lite_prefill_decode.weight'
raw=open(P,'rb').read(); fb=s.Model.GetRootAsModel(raw,0)
ext={}
for i in range(fb.ExternalBuffersLength()):
    b=fb.ExternalBuffers(i); ext[b.Id()]=(b.Offset(),b.Length(),b.Packing())
print(len(ext),'outside buffers',{v[2] for v in ext.values()})
m=ir.Model.load_from_bytes(raw)
g=m.find_signature(sig).subgraph; names={t.name:n for n,t in zip(m.find_signature(sig).input_names,m.find_signature(sig).inputs)}
onames={t.name:n for n,t in zip(m.find_signature(sig).output_names,m.find_signature(sig).outputs)}
fg=fb.Subgraphs(g.index); data=np.memmap(W,np.uint8,'r')
where={}
for t in g.tensors:
    f=fg.Tensors(t.index)
    if f.ExternalBuffer(): assert f.Name().decode()==t.name; where.setdefault(t.name,[]).append(ext[f.ExternalBuffer()])
if layers<32:
    end=[o.outputs[0] for o in g.ops if o.name=='ADD' and re.search(r'DecoderLayer_%d;\d*$'%(layers-1),o.outputs[0].name)][-1]
    print('end',end.shape,end.name[-40:])
    keep=[t for t in g.outputs if re.search(r'_(\d+)_output$|_(\d+)$',t.name) and int(re.search(r'_(\d+)(_output)?$',t.name)[1])<layers and 'cache' in t.name]
    end.set_name('hidden'); g.set_outputs([end]+keep); onames['hidden']='hidden'
    while g.dce(): pass
    used=[t for t in g.inputs if t.users]; g.set_inputs(used)
for k in [x.key for x in m.signatures]: m.remove_signature(k)
total=0
byname={k:v[0] for k,v in where.items()}; print('same name, other weights',sum(len(set(v))>1 for v in where.values()))
for t in g.tensors:
    if t.name in byname and not t.defining_op and not t.is_subgraph_input and t.weights_bytes is None:
        o,n,_=byname[t.name]; t.set_weights(bytes(data[o:o+n])); total+=n
print('weights MB',total/1e6,'ops',len(g.ops),'inputs',len(g.inputs),'outputs',len(g.outputs))
m.add_signature(sig,g,inputs=[(names[t.name],t) for t in g.inputs],outputs=[(onames[t.name],t) for t in g.outputs])
m.prune_unreachable_subgraphs()
open(out,'wb').write(m.serialize()); print('ok',pathlib.Path(out).stat().st_size/1e6)
