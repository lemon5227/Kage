import sys,time,pathlib,resource,shutil
from ai_edge_litert.aot.vendors.apple_coreai.core import compiler,options as o
from ai_edge_litert.aot.vendors.apple_coreai.core import dtypes,lowering
import numpy as np
_old=dtypes.constant_array
def constant_array(t):                       # RESHAPE to a scalar has an empty shape vector, stored without a buffer
    if t.weights_bytes is None and t.shape==(0,): return np.zeros(0,np.int32)
    return _old(t)
dtypes.constant_array=constant_array
src,dst=sys.argv[1:3]; low=dict(x.split('=') for x in sys.argv[3:])
t=time.time()
r=compiler.compile_model(pathlib.Path(src),options=o.CompilerOptions(precision=o.Precision.FP16,compute_unit=o.ComputeUnit.NEURAL_ENGINE,lowerings=low),work_dir='work')
pathlib.Path(dst).write_bytes(r.model_bytes)
print(r.report.summary()[:1200]); print('compiled',round(time.time()-t,1),'s',pathlib.Path(dst).stat().st_size/1e6,'MB peak',resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1e9,'GB')
