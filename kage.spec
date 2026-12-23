# The backend as one folder, for the packaged app: pyinstaller kage.spec
from PyInstaller.utils.hooks import collect_all, collect_submodules

datas, binaries, hiddenimports = [], [], []
for package in ('sherpa_onnx', 'sentencepiece', 'jieba', 'rumps'):
    found = collect_all(package)
    datas += found[0]
    binaries += found[1]
    hiddenimports += found[2]

# Loaded by name or on first use, so the import scan alone does not see all of them.
hiddenimports += collect_submodules('core') + collect_submodules('uvicorn') + [
    'edge_tts', 'pygame', 'numpy', 'pyaudio', 'PIL', 'jsonschema', 'websockets', 'huggingface_hub', 'tqdm',
    'objc', 'Quartz', 'AppKit', 'Foundation', 'Vision', 'ApplicationServices', 'CoreFoundation']
datas += [('config', 'config'), ('assets', 'assets'), ('skills', 'skills'), ('core/evolution', 'core/evolution')]

a = Analysis(['main.py'], pathex=['.'], binaries=binaries, datas=datas, hiddenimports=hiddenimports,
             excludes=['tkinter', 'PyQt5', 'PySide2', 'IPython', 'pytest', 'torch', 'transformers', 'chromadb', 'mlx', 'matplotlib',
                       'scipy', 'pandas', 'sklearn', 'playwright', 'grpc', 'lxml', 'Cython'])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='kage-server', console=True)
coll = COLLECT(exe, a.binaries, a.datas, name='kage-server')
