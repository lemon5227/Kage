# Runs on the Colab VM (colab exec): assemble the uploaded chunks, restore earlier progress, start 'adapter-eval'.
import glob, hashlib, os, site, subprocess, tarfile


def join(pattern, dest):
    parts = sorted(glob.glob(pattern))
    if not parts:
        return None
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, 'wb') as out:
        for q in parts:
            out.write(open(q, 'rb').read())
    return hashlib.sha256(open(dest, 'rb').read()).hexdigest()[:16]


names = open('/content/names.txt').read().split()
mode = 'quick' if os.path.exists('/content/mode.txt') and open('/content/mode.txt').read().strip() == 'quick' else ''
for n in names:
    print(n, join(f'/content/{n}.a*', f'/content/input/e1/{n}-adapter/adapter.gguf'))
gpu = open('/content/gpu.txt').read().strip() if os.path.exists('/content/gpu.txt') else 'T4'
prebuilt = join('/content/lb.a*', '/content/lb.tgz')                  # the Kaggle build (sm75, CUDA 12); T4 only
print('llama-bin', prebuilt, gpu)
if prebuilt:
    tarfile.open('/content/lb.tgz').extractall('/content/input', filter='data')
ARCH = {'T4': '75', 'A100': '80', 'L4': '89', 'G4': '120', 'H100': '90'}
extra = '' if prebuilt else f'KAGE_CUDA_ARCHS={ARCH.get(gpu, "80")} KAGE_MAX_PARALLEL=6 '   # compile here for this GPU
b = join('/content/bakout.a*', '/content/bak.tgz')
if b:                                                                  # stream_run resumes per task
    os.makedirs('/content/work', exist_ok=True)
    tarfile.open('/content/bak.tgz').extractall('/content/work', filter='data')
    print('restored', b)
subprocess.run('pip install -q nvidia-cuda-runtime-cu12 nvidia-cublas-cu12', shell=True)
ld = ':'.join(sorted({os.path.dirname(p) for p in glob.glob(site.getsitepackages()[0] + '/nvidia/*/lib/lib*.so.12')}))
subprocess.run('rm -rf /content/Kage /content/tools; git clone -q -b dev --depth 1 '
               'https://github.com/lemon5227/Kage.git /content/Kage', shell=True)
subprocess.Popen(f'cd /content/Kage && LD_LIBRARY_PATH={ld}:$LD_LIBRARY_PATH KAGE_WORK=/content/work '
                 f'{extra}KAGE_TOOLS=/content/tools KAGE_INPUT=/content/input KAGE_PHASE="adapter-eval {mode} {" ".join(names)}" '
                 'nohup python scripts/experiments/kaggle_e1.py >> /content/eval.out 2>&1 &', shell=True, start_new_session=True)
print('started', subprocess.run('git -C /content/Kage log --oneline -1', shell=True, capture_output=True, text=True).stdout)
