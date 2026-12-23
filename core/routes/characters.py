"""The user's own characters: make them, list them, and serve them to the windows."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse

from core.characters import banana
from core.characters.studio import Studio, StudioError

router = APIRouter(prefix='/api/characters', tags=['characters'])
_studio: Studio | None = None


def studio() -> Studio:
    global _studio
    if _studio is None:
        import core.server as srv
        _studio = Studio(f'{srv._get_user_dir()}/characters')
    return _studio


async def _do(work, *args):
    try:
        return await asyncio.to_thread(work, *args)
    except StudioError as error:
        return JSONResponse({'error': str(error)}, status_code=409)


@router.get('')
async def list_characters():
    return await _do(lambda: {'characters': studio().list(), 'budget': studio().budget()})


@router.post('')
async def draw_character(payload: dict):
    try:
        count = int(payload.get('count') or 4)
    except (TypeError, ValueError):
        raise HTTPException(422, 'count must be a number') from None
    return await _do(studio().draw, str(payload.get('label') or ''), str(payload.get('look') or ''), count)


@router.post('/key')
async def save_key(payload: dict):
    key = str(payload.get('key') or '').strip()
    if not key or any(c.isspace() for c in key):
        return JSONResponse({'error': '密钥不能是空的，也不能有空格'}, status_code=409)
    await asyncio.to_thread(banana.save_key, key)
    return await _do(lambda: studio().budget())


@router.post('/{character_id}/build')
async def build_character(character_id: str, payload: dict):
    return await _do(studio().build, character_id, str(payload.get('picture') or ''))


@router.post('/{character_id}/resume')
async def resume_character(character_id: str, payload: dict):
    return await _do(studio().resume, character_id)


@router.post('/{character_id}/rename')
async def rename_character(character_id: str, payload: dict):
    return await _do(studio().rename, character_id, str(payload.get('label') or ''))


@router.delete('/{character_id}')
async def delete_character(character_id: str):
    return await _do(lambda: studio().delete(character_id) or {'status': 'ok'})


@router.get('/{character_id}/{name:path}')
async def character_file(character_id: str, name: str):
    try:
        folder = studio().folder(character_id).resolve()
    except StudioError as error:
        raise HTTPException(404, str(error)) from None
    path = (folder / name).resolve()
    if path.suffix not in ('.png', '.json') or not path.is_relative_to(folder) or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, headers={'Cache-Control': 'no-cache'})
