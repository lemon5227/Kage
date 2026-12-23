"""Words the skills read: videos, weather days and cities, and the direct desktop answers."""
import datetime
import json

from core import intent as intents
from core.skills import desktop
from core.video_words import (extract_video_subject, is_open_only_followup_text, is_video_intent,
                              normalize_video_query_for_search, video_subject_match_score)
from core.weather_text import city_of, day_offset_of, format_wttr


def test_video_requests():
    assert is_video_intent('帮我找个 youtube 视频') and is_video_intent('B站热门') and not is_video_intent('今天天气')
    assert not is_video_intent('把视频文件夹里的 a.mp4 移走')
    assert normalize_video_query_for_search('曹操说最新视频，然后打开') == '曹操说最新视频'
    assert extract_video_subject('帮我找一下曹操说的最新视频') == '曹操说'
    assert video_subject_match_score('曹操说', {'title': '润不了怎么活', 'snippet': '曹操说'}) == 10.0
    assert video_subject_match_score('曹操说', {'title': '别的'}) == 0.0
    assert is_open_only_followup_text('打开') and not is_open_only_followup_text('打开微信')


def test_weather_days():
    wednesday = datetime.date(2026, 12, 23)
    want = {'今天': 0, '明天天气': 1, '后天呢': 2, '大后天': 3, '周五会下雨吗': 2, '这个周末': 3, '下周一': 5, '说明一下天气': 0}
    assert {text: day_offset_of(text, wednesday) for text in want} == want


def test_weather_cities():
    for text in ('嗯，今天天气怎么样？', '我说今天晚上天气怎么样？', '帮我查一下当地天气。', '所以我现在天气怎么样？'):
        assert city_of(text, default='') == '', text
    assert city_of('我去查尼斯的天气怎么样？', default='') == '尼斯'
    assert city_of('北京今天晚上天气怎么样？', default='') == '北京'


def test_forecast_beyond_the_source_says_nothing():
    day = {'mintempC': '3', 'maxtempC': '8', 'hourly': [{'weatherCode': '113', 'chanceofrain': '60'}]}
    data = {'weather': [day, day], 'current_condition': [{'temp_C': '6'}]}
    assert format_wttr(data, '上海', 0) == '上海今天晴，3到8度，60% 可能下雨，带把伞吧，现在6度。'
    assert format_wttr(data, '上海', 4) == ''
    drizzle = {'weather': [dict(day, hourly=[{'weatherCode': '266', 'chanceofrain': '10'}])]}
    assert format_wttr(drizzle, '上海') == '上海今天雨，3到8度。'                 # not "雨，不会下雨"


def test_a_proxy_abroad_is_not_where_the_user_is(monkeypatch):
    import io

    from core import weather_service
    from core.assistant import Cache
    here = datetime.datetime.now().astimezone().utcoffset()
    zone = 'Pacific/Kiritimati' if here != datetime.timedelta(hours=14) else 'UTC'
    monkeypatch.setattr(weather_service, 'urlopen', lambda *a, **k: io.BytesIO(json.dumps({'city': 'X', 'timezone': zone}).encode()))
    assert weather_service.local_city(Cache()) == ''


def test_direct_answers(monkeypatch):
    import core.calendar_brief as cal
    import core.mail_reader as mail
    monkeypatch.setattr(cal, 'reply_for', lambda days: f'日程:{days}')
    monkeypatch.setattr(mail, 'pick_reply', lambda n, mode, summarize: f'邮件:{n}:{mode}')
    ask = lambda name, text, **slots: desktop._handle(text, intents.Intent(name, slots=slots), None)
    assert ask('calendar', '明儿个忙不忙', day='tomorrow') == ('日程:1', 'calendar_fastpath')
    assert ask('mail_pick', '第4封帮我概括一下', mail_mode='summary') == ('邮件:4:summary', 'mail_fastpath')


def test_intent_sets_use_known_names():
    for name in ('dev', 'dev2', 'heldout2'):
        rows = [json.loads(line) for line in open(f'eval/intent_v1/{name}.jsonl', encoding='utf-8') if line.strip()]
        assert rows and all(r['intent'] in intents.INTENTS for r in rows)


def test_quick_commands():
    from core.quick_commands import match, reply
    want = {'声音有点大，帮我小一点': ('volume', 'down'), '太小声了，大一点': ('volume', 'up'), '静音': ('volume', 'mute'),
            '取消静音': ('volume', 'unmute'), '屏幕好刺眼': ('brightness', 'down'), '把 wifi 关了': ('wifi', 'off'),
            '打开蓝牙': ('bluetooth', 'on'), '下一首': ('media', 'next'), '暂停一下': ('media', 'playpause')}
    assert {text: (match(text)['target'], match(text)['action']) for text in want} == want
    assert match('音量调到 30') == {'target': 'volume', 'action': 'set', 'value': '30'}
    for text in ('', '你好', '打开微信', '不要暂停', '播放周杰伦的歌', '网络查询今天天气', '声音开大之后再把灯打开', '怎么调音量'):
        assert match(text) is None, text
    assert reply({'target': 'bluetooth', 'action': 'on'}, False, '{"message": "没装 blueutil"}') == '蓝牙没调成：没装 blueutil。'
    assert reply({'target': 'volume', 'action': 'up'}, True, '{"data": {}, "success": true}') == '音量已调高。'


def test_mail_and_wechat_get_the_local_model_even_with_a_cloud_model(monkeypatch):
    from types import SimpleNamespace
    seen = []
    monkeypatch.setattr('core.wechat_sender.answer_routed', lambda text, model: seen.append(model) or 'ok')
    app = SimpleNamespace(model='cloud', private_model='local')
    desktop._handle('告诉小王晚点到', intents.Intent('wechat_send'), app)
    assert seen == ['local']


def test_clock_and_sums():
    from core.skills.instant import calculate, reply
    today = datetime.datetime.now()
    assert reply('现在几点了？').text.startswith('现在 ') and f'{today.month} 月 {today.day} 日' in reply('今天几号').text
    want = {'128 乘以 46 等于多少': '5888', '1500 的 15% 是多少': '225', '1+1': '2', '(3+4)*2=': '14', '10除以4': '2.5'}
    assert {text: calculate(text) for text in want} == want
    for text in ('2026-12-23', '138-1234-5678', '第 3 封', '1/0', '9**9**9', 'a+b', '5', '今天几点开会'):
        assert calculate(text) is None and reply(text) is None, text


def test_everyday_requests_mostly_need_no_model():
    from core.quick_commands import match
    from core.skills.instant import reply
    from core.turn import TRIM, UNDO
    rows = [json.loads(line) for line in open('eval/assistant_v1/everyday.jsonl', encoding='utf-8')]
    ways = [(row, 'undo' if UNDO.fullmatch(row['text'].strip(TRIM)) else 'command' if match(row['text'])
             else 'instant' if reply(row['text']) else getattr(intents.certain(row['text']), 'name', None)) for row in rows]
    assert not [(r, way) for r, way in ways if way not in (None, 'instant', r['kind'])]
    assert sum(way is not None for r, way in ways if r['kind'] != 'open_app') >= 37       # apps depend on the computer


def test_certain_leaves_doubtful_sentences_alone():
    for text in ('为什么下雨', '我今天很冷', '天气之子好看吗', '有会计吗', '今天的会议纪要在哪', '安排会议', '打开那个文件'):
        assert intents.certain(text) is None, text


def test_calendar_answers_the_day_that_was_asked(monkeypatch):
    import core.calendar_brief as cal
    asked = []
    monkeypatch.setattr(cal, 'events_on', lambda day: asked.append(day) or [])
    monkeypatch.setattr(cal, 'open_reminders', lambda: [])
    today = datetime.date.today()
    for text, slots, days in (('后天有会吗', {}, 2), ('大后天有什么安排', {}, 3), ('今天有什么日程', {}, 0), ('过一天忙不忙', {'day': 'tomorrow'}, 1)):
        desktop._handle(text, intents.Intent('calendar', slots=slots), None)
        assert asked.pop() == today + datetime.timedelta(days=days), text
