"""
Weather Service — multi-provider weather queries with caching.

Providers:
- Open-Meteo and wttr.in, asked at the same time; the first answer wins. Neither needs a key.

Design:
- Accepts a CacheProtocol for dependency injection (can use KageServer._fast_cache)
- All network calls have timeouts
- Graceful fallback chain
"""

from __future__ import annotations

from datetime import datetime
import json
import logging
from typing import Protocol
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)


class CacheProtocol(Protocol):
    """Minimal cache interface for weather service."""

    def get(self, key: str, ttl: int) -> str | None: ...
    def set(self, key: str, value: str) -> None: ...


# WMO weather code → Chinese description
_WMO_DESC: dict[int, str] = {
    0: "晴", 1: "多云", 2: "多云", 3: "阴",
    45: "雾", 48: "雾",
    51: "小毛毛雨", 53: "毛毛雨", 55: "大毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨",
    71: "小雪", 73: "中雪", 75: "大雪",
    80: "阵雨", 81: "阵雨", 82: "强阵雨",
    95: "雷阵雨",
}

_HEADERS = {"User-Agent": "Kage/1.0"}


def _wmo_desc(code: int | None) -> str:
    return _WMO_DESC.get(code, "天气") if code is not None else "天气"


def _fetch_json(url: str, timeout: int = 3) -> dict | None:
    """Fetch JSON from URL with error handling."""
    try:
        req = Request(url, headers=_HEADERS)
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        logger.debug("Failed to fetch %s: %s", url, exc)
        return None


def resolve_coords(
    city: str, cache: CacheProtocol | None = None
) -> tuple[float, float, str] | None:
    """Resolve city name to (lat, lon, display_name) using Open-Meteo geocoding."""
    name = str(city or "").strip()
    if not name:
        return None

    cache_key = f"weather_coords:{name.lower()}"
    if cache:
        cached = cache.get(cache_key, ttl=86400)
        if cached:
            try:
                o = json.loads(cached)
                return (float(o["lat"]), float(o["lon"]), o.get("name", name))
            except (json.JSONDecodeError, KeyError, TypeError):
                pass

    url = (
        "https://geocoding-api.open-meteo.com/v1/search?"
        + urlencode({"name": name, "count": 1, "language": "zh", "format": "json"})
    )
    data = _fetch_json(url)
    if not data:
        return None

    results = data.get("results") or []
    if not results:
        return None

    r0 = results[0]
    lat, lon = r0.get("latitude"), r0.get("longitude")
    if lat is None or lon is None:
        return None

    disp = r0.get("name") or name
    out = {"lat": lat, "lon": lon, "name": disp}
    if cache:
        cache.set(cache_key, json.dumps(out, ensure_ascii=False))

    return (float(lat), float(lon), str(disp))


def fetch_open_meteo(
    city: str, day_offset: int = 0, cache: CacheProtocol | None = None
) -> str:
    """Open-Meteo provider: current weather + daily high/low."""
    coords = resolve_coords(city, cache)
    if not coords:
        return ""
    lat, lon, disp = coords

    url = (
        "https://api.open-meteo.com/v1/forecast?"
        + urlencode({
            "latitude": lat,
            "longitude": lon,
            "current_weather": "true",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "timezone": "auto",
        })
    )
    data = _fetch_json(url)
    if not data:
        return ""

    cw = data.get("current_weather") or {}
    temp = cw.get("temperature")
    code = cw.get("weathercode")
    if temp is None:
        return ""

    try:
        t = int(round(float(temp)))
    except (ValueError, TypeError):
        t = temp

    from core.weather_text import day_name, rain_words
    day = int(day_offset or 0)
    daily = data.get("daily") or {}

    def of(name):
        values = daily.get(name) or []
        return values[day] if len(values) > day else None
    high, low = of("temperature_2m_max"), of("temperature_2m_min")
    if high is None or low is None:
        return f"{disp}今天{_wmo_desc(code)}，现在{t}度。" if day == 0 else ""
    sky = _wmo_desc(of('weather_code'))
    said = f"{disp}{day_name(day)}{sky}，{round(low)}到{round(high)}度"
    return said + rain_words(of("precipitation_probability_max"), sky) + (f"，现在{t}度" if day == 0 else "") + "。"


def fetch_wttr_j1(city: str) -> dict | None:
    """wttr.in provider: j1 JSON format."""
    from urllib.parse import quote
    url = f"https://wttr.in/{quote(str(city or 'Shanghai'))}?format=j1&lang=zh"
    return _fetch_json(url, timeout=6)



def local_city(cache: CacheProtocol | None = None) -> str:
    """The city this computer's network is in (cached for a day). Nothing when the network's time zone is not the
    computer's: that is a proxy in another country, not where the user is."""
    known = cache.get("local_city", 86400) if cache else None
    if known:
        return str(known)
    try:
        req = Request("https://ipinfo.io/json", headers=_HEADERS)
        with urlopen(req, timeout=4) as resp:
            place = json.loads(resp.read().decode("utf-8", errors="replace"))
        here = datetime.now().astimezone().utcoffset()
        there = datetime.now(ZoneInfo(place["timezone"])).utcoffset()
        city = str(place.get("city") or "").strip() if here == there else ""
    except Exception:
        return ""
    if city and cache:
        cache.set("local_city", city)
    return city


# ============================================================================
# City name normalization for weather APIs
# ============================================================================

_CITY_MAPPING: dict[str, str] = {
    "尼斯": "Nice",
    "上海": "Shanghai",
    "北京": "Beijing",
    "广州": "Guangzhou",
    "深圳": "Shenzhen",
    "杭州": "Hangzhou",
    "南京": "Nanjing",
    "成都": "Chengdu",
    "武汉": "Wuhan",
    "重庆": "Chongqing",
    "西安": "Xi'an",
    "天津": "Tianjin",
    "香港": "Hong Kong",
    "澳门": "Macau",
    "台北": "Taipei",
}


def normalize_city_for_weather(city: str) -> str:
    """Normalize Chinese city name to English for weather API."""
    c = str(city or "").strip()
    return _CITY_MAPPING.get(c, c or "Shanghai")
