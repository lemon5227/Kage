"""Which city and day a weather question means, and wttr.in data in one sentence."""
from __future__ import annotations

import datetime
import re

_RE_WEATHER_CITY = re.compile(r"((?:[A-Za-z.\-]+ )*[\u4e00-\u9fffA-Za-z·\-]{1,20})\s*(的)?\s*天气")
_RE_WEATHER_FILLER = re.compile(
    r"^(?:嗯|那|所以|请|麻烦|帮忙|帮我|网络|网上|去|再|搜一下|搜|查一下|查下|查询|查查|查|看看|看下|看一下|问一下|问|告诉我|我说|我问|我想知道|我想|我要|想知道|想|知道|我)+"
)
_WEATHER_TIME = r"(?:今天|今晚|明天|后天|现在|晚上|早上|上午|下午|大后天|(?:这个?|下个?)?(?:周|星期|礼拜)[一二三四五六日天末]|这周)"
_RE_WEATHER_TIME = re.compile(rf"^(?:{_WEATHER_TIME}的?)+|(?:的?{_WEATHER_TIME})+的?$")
_RE_WEATHER_HERE = re.compile(r"(?:那|的|外面|外边|这里|这边|这儿|本地|当地|看看|看下|看一下|告诉我|我们?(?:这|这里|这边|这儿))+")


WEEKDAYS = '一二三四五六日'


def day_offset_of(user_input: str, today: datetime.date | None = None) -> int:
    """Days from today: 明天, 后天, 周末, 周五, 下周一. At most six (what the forecast covers)."""
    s, today = str(user_input or ''), today or datetime.date.today()
    for word, days in (('大后天', 3), ('后天', 2), ('明', 1), ('tomorrow', 1)):
        if word in s.lower() and not (word == '明' and not re.search('明天|明早|明晚|明日|明儿', s)):
            return days
    named = re.search(r'(下)?(?:周|星期|礼拜)([一二三四五六日天末])', s)
    if not named:
        return 0
    want = {'天': 6, '末': 5}.get(named[2], WEEKDAYS.find(named[2]))
    days = want - today.weekday()
    if named[1]:
        days += 7
    elif days < 0:
        days = 0 if named[2] == '末' else days + 7
    return min(max(days, 0), 6)


def day_name(offset: int, today: datetime.date | None = None) -> str:
    if offset < 3:
        return ('今天', '明天', '后天')[offset]
    return '周' + WEEKDAYS[((today or datetime.date.today()).weekday() + offset) % 7]


def city_of(user_input: str, default: str = "上海") -> str:
    s = str(user_input or "").strip()
    m = _RE_WEATHER_CITY.search(s)
    if m:
        city = str(m.group(1) or "").strip(" ，,。.!！?")
        # remove common fillers and temporal words accidentally captured
        city = _RE_WEATHER_FILLER.sub("", city)
        city = _RE_WEATHER_TIME.sub("", city).strip(" ，,。.!！?的")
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


def format_wttr(data: dict, city: str, day: int = 0) -> str:
    """wttr.in j1 data for one day. Nothing when the day is beyond its three-day forecast."""
    days = data.get('weather') or []
    if day >= len(days):
        return ''
    hours = days[day].get('hourly') or [{}]
    noon = hours[len(hours) // 2]
    rain = max((int(h.get('chanceofrain') or 0) for h in hours), default=0)
    sky = _sky(noon.get('weatherCode'))
    said = f"{city}{day_name(day)}{sky}，{days[day].get('mintempC')}到{days[day].get('maxtempC')}度"
    now = (data.get('current_condition') or [{}])[0].get('temp_C')
    return said + rain_words(rain, sky) + (f'，现在{now}度' if day == 0 and now else '') + '。'


def _sky(code) -> str:
    code = int(code or 0)
    if code in (113, 116, 119, 122, 143, 248, 260):
        return {113: '晴', 116: '多云', 119: '阴', 122: '阴'}.get(code, '雾')
    if code in (200, 386, 389, 392, 395):
        return '雷阵雨'
    return '雪' if code in (179, 227, 230, 323, 326, 329, 332, 335, 338, 368, 371) else '雨' if code else ''


def rain_words(percent, sky: str = '') -> str:
    if percent is None:
        return ''
    percent, wet = int(percent), any(word in sky for word in '雨雪雷')
    if wet and percent < 50:                    # the sky already says it; two sources of odds would contradict it
        return ''
    return '，不会下雨' if percent < 20 else f'，{percent}% 可能下雨' + ('，带把伞吧' if percent >= 50 else '')
