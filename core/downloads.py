"""Resumable, checksum-verified downloads."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import urllib.error
import urllib.request

CHUNK = 1 << 20
SPARE_DISK = 2 << 30        # never fill the user's disk completely


class DownloadError(Exception):
    """A message for the user."""


class Cancelled(Exception):
    pass


def fetch(urls, target, size, digest, progress=lambda done: None, cancelled=lambda: False, timeout=30):
    """Download to `target`, trying each address in turn. `digest` is ('sha256' or 'md5', hex).

    A partial file is kept next to the target, so the next try goes on where this one stopped.
    """
    target = Path(target)
    if target.is_file() and target.stat().st_size == size:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + '.part')
    have = part.stat().st_size if part.exists() else 0
    free = shutil.disk_usage(target.parent).free
    if free < size - have + SPARE_DISK:
        raise DownloadError(f'磁盘空间不够：还要下载 {gb(size - have)}，现在只剩 {gb(free)}')
    problem = None
    for url in urls:
        try:
            _transfer(url, part, size, progress, cancelled, timeout)
            break
        except (urllib.error.URLError, OSError) as error:
            problem = error
    else:
        raise DownloadError('下载断了，检查一下网络再试。已经下好的部分会接着用。') from problem
    if _hash(part, digest[0], cancelled) != digest[1]:
        part.unlink()
        raise DownloadError(f'{target.name} 下载后校验不对，已经删掉，再试一次')
    os.replace(part, target)
    return target


def _transfer(url, part, size, progress, cancelled, timeout):
    have = part.stat().st_size if part.exists() else 0
    if have > size:
        part.unlink()
        have = 0
    if have == size:
        return
    request = urllib.request.Request(url, headers={'User-Agent': 'Kage', **({'Range': f'bytes={have}-'} if have else {})})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if have and response.status != 206:      # the server starts over
            have = 0
        with open(part, 'ab' if have else 'wb') as out:
            while chunk := response.read(CHUNK):
                if cancelled():
                    raise Cancelled
                out.write(chunk)
                have += len(chunk)
                progress(have)
    if have != size:
        raise OSError(f'got {have} of {size} bytes')


def _hash(path, kind, cancelled):
    value = hashlib.new(kind)
    with open(path, 'rb') as source:
        while chunk := source.read(CHUNK * 4):
            if cancelled():
                raise Cancelled
            value.update(chunk)
    return value.hexdigest()


def gb(size):
    return f'{size / 1e9:.1f} GB' if size >= 1e9 else f'{max(1, round(size / 1e6))} MB'
