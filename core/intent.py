"""Which kind of request is this? The cloud decision model, then the local model, then patterns.

The first that answers decides. Each step down happens without telling the user: no network, no quota and no model
all still give an Intent. "other" means: hand it to the model loop.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import logging
import re

from core.config import get_config

logger = logging.getLogger(__name__)

INTENTS = {
    'calendar': '查看今天或明天的日程、会议、安排、待办提醒',
    'mail_list': '查看有哪些新邮件、未读邮件',
    'mail_pick': '阅读、打开或总结邮件列表里的第几封',
    'wechat_unread': '查看微信里有没有新消息、谁找我',
    'wechat_send': '用微信给某人或某个群发一条消息',
    'open_app': '打开或启动电脑上的某个应用程序',
    'website': '查看或搜索某个网站（B站、知乎、微博、小红书、抖音等）上的内容、热榜',
    'usage_log': '查看 Kage 自己的使用记录：今天帮我做了什么',
    'user_method': '用户在告诉 Kage 一件事他自己是怎么做成的',
    'weather': '问天气、气温、会不会下雨',
    'chat': '闲聊、问候、不需要实时信息的知识问答、写作或建议（不用操作电脑）',
    'other': '其它要操作电脑、文件或查实时信息的事：调亮度音量、整理文件、搜索网页新闻、播放音乐视频等',
}
DAYS = {'today': '今天（或没说哪天）', 'tomorrow': '明天'}
MAIL_MODES = {'summary': '总结、概括、问讲了什么', 'read': '看原文、打开、读一下'}
LETTERS = dict(zip('ABCDEFGHIJKL', INTENTS))
# The last two lines of each kind settle what the short descriptions leave open (tuned on eval/intent_v1/dev*.jsonl).
LOCAL_PROMPT = '''把用户对桌面助手说的话归到一类，只回答一个字母。
''' + '\n'.join(f'{letter} {INTENTS[name]}' for letter, name in LETTERS.items()) + '''
F 只是启动一个应用。截图、打开网址，以及读、写、改名、移动、删除、合并文件，都是 L。
A 要问到日程或会议；问某个文件里写了什么、有几件事，是 L。提到微信的消息是 D，不是邮件。
发消息给谁、通知谁，即使内容里有时间和会议，也是 E。
问某个应用或网站本身的知识（“微信是哪家公司做的”）是 K。问用户自己以前说过的事、要提醒或记住的事，是 L。'''


@dataclass(frozen=True)
class Intent:
    name: str
    confidence: float = 1.0
    slots: dict = field(default_factory=dict)
    by: str = 'rules'
    ms: int = 0


def _slots(text: str) -> dict:
    return {'day': 'tomorrow' if re.search('明天|明日|明儿|明早|明晚', text) else 'today',
            'mail_mode': 'summary' if re.search('总结|概括|讲了什么|说了什么|大意|主要', text) else 'read'}


def cloud(text: str) -> Intent | None:
    from core import decision_model
    if not decision_model.available():
        return None
    try:
        a = decision_model.ask(f'用户对桌面助手说：{text}', {
            'intent': {'type': 'choice', 'question': '用户这句话想让桌面助手做哪一类事？', 'criteria': INTENTS},
            'day': {'type': 'choice', 'question': '如果和日程有关，问的是哪一天？', 'criteria': DAYS},
            'mail_mode': {'type': 'choice', 'question': '如果是要看某封邮件，用户要的是？', 'criteria': MAIL_MODES},
        }, run_id='intent-route')
    except decision_model.DecisionUnavailable:
        return None
    name, confidence = a['intent']
    return Intent(name, confidence, {'day': a['day'][0] or 'today', 'mail_mode': a['mail_mode'][0] or 'read'}, 'cloud',
                  int(a['_latency_s'] * 1000))


def local(text: str, model) -> Intent | None:
    """One letter from the local model. The instructions come first and never change, so only the sentence is new."""
    if model is None:
        return None
    answer = model.generate(messages=[{'role': 'system', 'content': LOCAL_PROMPT}, {'role': 'user', 'content': text}],
                            max_tokens=3, temperature=0.0)
    letter = str(getattr(answer, 'text', '') or '').strip()[:1].upper()
    if getattr(answer, 'error', None) or letter not in LETTERS:
        return None
    return Intent(LETTERS[letter], 1.0, _slots(text), 'local')


def rules(text: str) -> Intent:
    from core import calendar_brief, mail_reader, wechat_reader, wechat_sender
    from core.activity_log import USER_METHOD, wants_log
    from core.tools.app_index import parse_open_request
    from core.tools.opencli_tool import SITE_PATTERN
    checks = (('website', SITE_PATTERN.search), ('usage_log', wants_log), ('user_method', USER_METHOD.search),
              ('calendar', calendar_brief.ASK.search), ('mail_pick', mail_reader.PICK.search),
              ('mail_list', mail_reader.ASK.search), ('wechat_send', wechat_sender.parse),
              ('wechat_unread', wechat_reader.ASK.search), ('open_app', parse_open_request),
              ('weather', re.compile('天气|下雨|下雪|气温|带伞').search))
    return Intent(next((name for name, check in checks if check(text)), 'other'), 0.6, _slots(text), 'rules')


ASK_ = r'(帮我|给我|你|请|嗯|那|呃|我)*(看看|看一下|查一下|查查|说一下|读一下|想知道)?(我)?'
END_ = r'[吗呢呀啊吧]*[?？。!！~]*'
DAY_ = r'(今天|明天|后天|大后天|今晚|明早|明晚|明儿个?|今儿个?|周末|(这|下)?(周|星期)[一二三四五六日天]|现在|上午|下午|早上|晚上|的)*'
PLACE_ = r'(?P<place>[\u4e00-\u9fff]{2,6}?)?(外面|外边|这边|这里)?'
CERTAIN = tuple((name, re.compile(f'{ASK_}(?:{pattern}){END_}', re.I)) for name, pattern in (
    ('weather', DAY_ + PLACE_ + DAY_ + r'(天气|气温)(怎么样|怎样|如何|预报|好不好|好)?'),
    ('weather', DAY_ + PLACE_ + DAY_ + r'(会|要)?(不会)?(下雨|下雪|多少度|几度|冷不冷|热不热)'),
    ('weather', DAY_ + r'(出门)?(用|要|需要)(不要|不用)?带伞'),
    ('calendar', DAY_ + r'(都)?(有没有|有|还有|还剩)?(什么|哪些|啥|几个)?(日程|安排|会议|行程)(安排)?'),
    ('calendar', DAY_ + r'(都)?(有没有|有|还有|还剩)(什么|哪些|啥|几个)?会'),
    ('mail_list', r'(有没有|有)?(什么)?(新|未读)(的)?(邮件|邮箱)(没有)?'),
    ('mail_list', r'(今天|昨天|最近)?(谁|有没有人|有人|有谁)(今天|昨天|最近)?(给我)?(写|寄|来)(过|了)?信(给我)?(了|没有)?'),
    ('mail_list', r'(收件箱|信箱|邮箱)(里)?(有没有|有)(什么)?(新|未读)?(的)?(邮件|信)(没有)?'),
    ('usage_log', r'今天(都)?(帮我)?(做|干)(了|过)?(什么|哪些事?|啥)|(你)?今天(都)?帮我(做|干)(了|过)?(什么|哪些事?|啥)'),
    ('wechat_unread', r'(有没有|有)?微信(上|里)?(有没有|有)?(什么)?(新|未读)(的)?消息|微信(上|里)?(有)?(谁|没有?人)找我'),
))
ABOUT_A_FILE = frozenset({'calendar', 'weather', 'usage_log', 'mail_list', 'mail_pick', 'chat'})      # not when a file is named


LOOK_UP = re.compile(r'(帮我|给我|替我|麻烦|请|你|去)*(查查|查一下|查一查|查下|搜搜|搜一下|搜一搜|搜下|搜索|上网)')


def is_place(words: str) -> bool:
    """巴黎, 布达佩斯; not 烤箱 or 喜欢."""
    import jieba.posseg
    return words in ('外面', '外边', '这边', '这里') \
        or all(kind[:2] in ('ns', 'nr', 'nz') for _, kind in jieba.posseg.cut(words))       # 布达佩斯 is tagged as a name


def certain(text: str) -> Intent | None:
    """The everyday questions, when the whole sentence is one of them. Costs nothing, so it is asked first."""
    from core.activity_log import wants_log
    from core.mail_reader import PICK
    from core.tools.app_index import is_exact, parse_open_request
    s = text.strip()
    if len(s) > 24:
        return None
    for name, pattern in CERTAIN:
        found = pattern.fullmatch(s)
        if found and (not found.groupdict().get('place') or is_place(found['place'])):
            return Intent(name, 1.0, _slots(s), 'certain')
    app = parse_open_request(s)
    if app and is_exact(app):
        return Intent('open_app', 1.0, {}, 'certain')
    if PICK.search(s) and len(s) <= 12:
        return Intent('mail_pick', 1.0, _slots(s), 'certain')
    return Intent('usage_log', 1.0, {}, 'certain') if wants_log(s) else None


async def classify(text: str, model=None) -> Intent:
    text = str(text or '')
    return settle(text, await _classify(text, model))


def settle(text: str, found: Intent) -> Intent:
    from core.tools.file_ops import FILE_NAME
    if found.name in ABOUT_A_FILE and FILE_NAME.search(text) \
            or found.name == 'chat' and LOOK_UP.match(text.strip()):   # "plan.txt 里写的是几点集合" is not the calendar
        return Intent('other', found.confidence, found.slots, found.by, found.ms)
    return found


async def _classify(text: str, model) -> Intent:
    found = certain(text)
    if found:
        return found
    try:
        found = await asyncio.wait_for(asyncio.to_thread(cloud, text), float(get_config('decision_model.route_timeout_s', 1.0)))
    except Exception:
        logger.info('cloud routing unavailable', exc_info=True)
    if found is None:
        try:
            found = await asyncio.wait_for(asyncio.to_thread(local, text, model), 1.5)
        except Exception:
            logger.info('local routing unavailable', exc_info=True)
    if found is None:
        return rules(text)
    if found.confidence < float(get_config('decision_model.intent_confidence', 0.8)):
        return Intent('other', found.confidence, found.slots, found.by, found.ms)      # unsure: the general loop
    return found
