"""Which city and day a weather question means, and wttr.in data in one sentence."""
from __future__ import annotations

import json
import re

_RE_WEATHER_CITY = re.compile(r"([\u4e00-\u9fffA-Za-z·\-]{1,20})\s*(的)?\s*天气")
_RE_WEATHER_FILLER = re.compile(
    r"^(帮我查一下|帮我查下|查一下|查下|查询|帮我|请|麻烦|帮忙|希望|想|我想|我想要)"
)
_WEATHER_TIME = r"(?:今天|今晚|明天|后天|现在|晚上|早上|上午|下午|这周|周末)"
_RE_WEATHER_TIME = re.compile(rf"^(?:{_WEATHER_TIME}的?)+|(?:的?{_WEATHER_TIME})+的?$")
_RE_WEATHER_HERE = re.compile(r"(?:那|的|外面|外边|这里|这边|这儿|本地|当地|看看|看下|看一下|告诉我|我们?(?:这|这里|这边|这儿))+")


def day_offset_of(user_input: str) -> int:
    s = str(user_input or "")
    if any(k in s for k in ("明天", "tomorrow")):
        return 1
    return 0


def city_of(user_input: str, default: str = "上海") -> str:
    s = str(user_input or "").strip()
    m = _RE_WEATHER_CITY.search(s)
    if m:
        city = str(m.group(1) or "").strip(" ，,。.!！?")
        # remove common fillers and temporal words accidentally captured
        city = _RE_WEATHER_FILLER.sub("", city)
        city = _RE_WEATHER_TIME.sub("", city).strip(" ，,。.!！?")
        if _RE_WEATHER_HERE.fullmatch(city):
            city = ""
        if city:
            return city
    else:                                   # "明天上海会下雨吗"
        import jieba.posseg
        for word, kind in jieba.posseg.cut(s):
            if kind == "ns" or word.isascii() and word.istitle():
                return word
    return default


def format_wttr(tool_call: dict, city: str, day_offset: int = 0) -> str:
    """Parse wttr.in JSON from web_fetch tool result into a concise reply."""
    try:
        raw = str((tool_call or {}).get("result") or "")
        payload = json.loads(raw)
        content = payload.get("content") if isinstance(payload, dict) else None
        data = json.loads(content) if isinstance(content, str) else None
        if not isinstance(data, dict):
            return ""

        cc = (data.get("current_condition") or [{}])[0]
        weather_days = data.get("weather") or []
        idx = max(0, min(int(day_offset), len(weather_days) - 1)) if weather_days else 0
        day = weather_days[idx] if weather_days else {}

        desc = ""
        wdesc = cc.get("weatherDesc")
        if isinstance(wdesc, list) and wdesc:
            d0 = wdesc[0]
            if isinstance(d0, dict):
                desc = str(d0.get("value") or "").strip()

        temp_c = str(cc.get("temp_C") or "").strip()
        feels = str(cc.get("FeelsLikeC") or "").strip()
        mint = str(day.get("mintempC") or "").strip()
        maxt = str(day.get("maxtempC") or "").strip()
        humidity = str(cc.get("humidity") or "").strip()

        when = "明天" if int(day_offset) == 1 else "今天"
        city_name = str(city or "该城市").strip()

        parts = [f"{city_name}{when}"]
        if desc:
            parts.append(desc)
        if mint or maxt:
            if mint and maxt:
                parts.append(f"气温{mint}到{maxt}度")
            elif maxt:
                parts.append(f"最高{maxt}度")
            elif mint:
                parts.append(f"最低{mint}度")
        elif temp_c:
            parts.append(f"当前约{temp_c}度")
        if feels:
            parts.append(f"体感{feels}度")
        if humidity:
            parts.append(f"湿度{humidity}%")
        return "，".join(parts) + "。"
    except Exception:
        return ""
