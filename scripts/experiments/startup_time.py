"""How long each part of starting takes, in a fresh process. Opens no microphone and plays nothing."""
import json
import sys
import time

sys.path.insert(0, '.')
begun = time.perf_counter()
steps = {}


def mark(name):
    global begun
    now = time.perf_counter()
    steps[name] = round(now - begun, 2)
    begun = now


import uvicorn  # noqa: E402,F401
import core.server as server  # noqa: E402
mark('imports')
from core.ears import KageEars  # noqa: E402
KageEars()
mark('hearing')
from core.mouth import KageMouth  # noqa: E402
KageMouth()
mark('sound output')
server._load_effective_config()
from core.computer_use.desktop_service import DesktopService  # noqa: E402,F401
from core.memory import MemorySystem  # noqa: E402
from core.tool_registry import create_default_registry  # noqa: E402
create_default_registry(memory_system=MemorySystem())
mark('memory and tools')
from core.tools import opencli_tool  # noqa: E402
try:
    opencli_tool.binary()
except Exception:
    pass
mark('website commands')
print(json.dumps(steps | {'total': round(sum(steps.values()), 2)}))
