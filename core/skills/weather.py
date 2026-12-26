"""Weather in one sentence. Fresh for ten minutes; the local answer is usually fetched before it is asked for."""
from __future__ import annotations

import asyncio
import logging

from core import network, weather_service
from core.turn import Reply
from core.weather_text import city_of, day_name, day_offset_of, format_wttr

logger = logging.getLogger(__name__)
FRESH_S = 600
LAST_DAY = 6                 # what the forecast covers


async def run(turn, app) -> Reply | None:
    if any(word in turn.text for word in ('打开', '浏览器', '网页', '网站')):
        return None
    city = city_of(turn.text, default='') or await asyncio.to_thread(app.local_city)
    if not city:
        return Reply('我不知道你在哪个城市，告诉我城市名就能查。', 'weather_fastpath')
    day = day_offset_of(turn.text)
    if day > LAST_DAY:
        return Reply(f'天气预报只到{day_name(LAST_DAY)}，再往后的还查不到。', 'weather_fastpath')
    return Reply(await forecast(city, day, app.cache), 'weather_fastpath')


async def forecast(city: str, day: int, cache) -> str:
    key = f'weather_fast:{city.strip().lower()}:{day}'
    known = cache.get(key, FRESH_S)
    if known:
        return str(known)
    said = await _ask(city, day, cache)
    if said:
        cache.set(key, said)
        return said
    if not await asyncio.to_thread(network.online):
        return network.OFFLINE
    return f'这会儿没查到{city}的天气，过一会儿再问我。'


async def _ask(city: str, day: int, cache) -> str:
    name = weather_service.normalize_city_for_weather(city)

    def wttr() -> str:
        data = weather_service.fetch_wttr_j1(name)
        return format_wttr(data, city, day) if data else ''
    asks = [asyncio.create_task(asyncio.to_thread(ask)) for ask in
            (lambda: weather_service.fetch_open_meteo(name, day_offset=day, cache=cache), wttr)]
    try:
        for next_done in asyncio.as_completed(asks, timeout=8):
            try:
                said = await next_done
            except Exception:
                logger.info('weather source failed', exc_info=True)
                continue
            if said:
                return said
    except asyncio.TimeoutError:
        pass
    finally:
        for ask in asks:
            ask.cancel()
    return ''


async def prefetch(app) -> None:
    """Today and tomorrow where the user is, so the common question needs no network when asked."""
    city = await asyncio.to_thread(app.local_city)
    for day in (0, 1) if city else ():
        app.cache.set(f'weather_fast:{city.strip().lower()}:{day}', await _ask(city, day, app.cache) or None)
