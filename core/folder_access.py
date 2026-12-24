"""Desktop, Documents and Downloads belong to the user: macOS asks before an app may look into them.

Looking blocks until that question is answered. So the first request about files looks in the background, and when the
question stays open Kage says so instead of seeming to think forever.
"""
from __future__ import annotations

import asyncio
import os
import re
import threading
from pathlib import Path

from core.tools.file_ops import FILE_NAME

FOLDERS = {'Desktop': '桌面', 'Documents': '文稿', 'Downloads': '下载'}
NAMED = {'桌面': 'Desktop', '文稿': 'Documents', '文档': 'Documents', '下载': 'Downloads'}
ABOUT_FILES = re.compile('桌面|文稿|文档|下载|文件')

_ready: set[str] = set()                                # folders that could be read once
_asking: dict[str, threading.Thread] = {}               # looks that have not returned yet


def _look(path: str) -> None:
    os.scandir(path).close()


async def blocked(text: str, patience: float = 1.5) -> str:
    """What to tell the user when the folders this request needs cannot be read now; '' when they can."""
    if not ABOUT_FILES.search(text) and not FILE_NAME.search(text):
        return ''
    named = {folder for word, folder in NAMED.items() if word in text}
    wanted = {str(Path.home() / folder): name for folder, name in FOLDERS.items() if not named or folder in named}
    refused: set[str] = set()

    def look(path: str) -> None:
        try:
            _look(path)
        except PermissionError:
            refused.add(path)
            return
        except OSError:
            pass                                        # no such folder: nothing to be allowed
        _ready.add(path)

    for path in wanted:
        if path not in _ready and not (path in _asking and _asking[path].is_alive()):
            _asking[path] = threading.Thread(target=look, args=(path,), daemon=True)
            _asking[path].start()
    looks = [_asking[path] for path in wanted if path not in _ready]
    end = asyncio.get_running_loop().time() + patience
    while any(t.is_alive() for t in looks) and asyncio.get_running_loop().time() < end:
        await asyncio.sleep(0.01)
    waiting = [name for path, name in wanted.items() if path not in _ready and _asking[path].is_alive()]
    if waiting:
        return f"我要先看{'、'.join(waiting)}里的文件，系统正在问你同不同意。请在弹出的窗口里点“允许”，然后再跟我说一遍。"
    if refused and (named or len(refused) == len(wanted)):
        return (f"我没有权限看{'、'.join(wanted[p] for p in wanted if p in refused)}里的文件。"
                '到“系统设置 > 隐私与安全性 > 文件与文件夹”里允许 Kage，再跟我说一遍。')
    return ''
