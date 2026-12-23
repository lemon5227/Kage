"""The console's start button and its model list."""
from __future__ import annotations

import asyncio
import os

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from core import config

from core.launch import DownloadError, Launcher, load_catalog

router = APIRouter(prefix='/api/launch', tags=['launch'])
_launcher: Launcher | None = None


def launcher() -> Launcher:
    global _launcher
    if _launcher is None:
        import core.server as srv
        from core.routes.system import start_runtime
        _launcher = Launcher(
            config.user_dir(), load_catalog(os.path.join(config.ROOT, 'config', 'downloads.json')),
            config.load_effective_config, config.save_user_config_patch, srv._local_runtime, start_runtime,
            lambda: dict(srv._runtime_state))
    return _launcher


async def _do(work):
    try:
        return await asyncio.to_thread(work)
    except DownloadError as error:
        return JSONResponse({'error': str(error)}, status_code=409)


@router.get('')
async def launch_state():
    return await _do(lambda: launcher().state())


@router.post('')
async def launch(payload: dict):
    return await _do(lambda: launcher().launch(download=payload.get('download') is True))


@router.post('/cancel')
async def cancel_launch(payload: dict):
    return await _do(lambda: launcher().cancel())


@router.get('/models')
async def models():
    return await _do(lambda: launcher().models())


@router.post('/models')
async def select_model(payload: dict):
    return await _do(lambda: launcher().select(str(payload.get('id') or ''), download=payload.get('download') is True))
