"""Volume, brightness, Wi-Fi, Bluetooth and playback from plain words, without a model.

Only acts when the words name both the thing and the direction ("声音小一点") and nothing else is said: a remark, a
question, a reminder or a sentence about something else ("把字体调大一点") is left to the model.
"""
from __future__ import annotations

import json
import re

UP = r'大点声|大声点|大一?点|大一?些|大声|响一?点|调大|调高|调亮|亮一?点|亮一?些|高一?点|高一?些|增大|提高|加大|太小声?|太暗|太轻|听不清|听不见|看不清'
DOWN = r'小点声|小声点|小一?点|小一?些|小声|轻一?点|调小|调低|调暗|暗一?点|暗一?些|低一?点|低一?些|减小|降低|太大声?|太吵|太响|太亮|刺眼|晃眼|有点大|有点吵|有点亮'
QUESTION = re.compile(r'吗|呢|[?？]|什么|怎么|怎样|为什么|多少|几格|是不是|能不能.*(查|告诉)|如何|教程|介绍')
SECOND = re.compile(r'然后|接着|再(把|帮|打开|关)|顺便|同时|并且|[，,].*(打开|关闭|播放|搜|查|发|写)')
SOUND, SCREEN = re.compile(r'音量|声音|太吵|太响|大声|小声|[大小]点声|听不清|听不见|静音'), re.compile(r'亮度|屏幕|屏太|刺眼|晃眼|太暗|太亮')
WIFI, BLUETOOTH = re.compile(r'wi-?fi|无线网', re.I), re.compile(r'蓝牙|bluetooth', re.I)
OFF, ON = re.compile(r'关(?!于)|断开|停用|turn off', re.I), re.compile(r'开(?!始)|连上|启用|turn on', re.I)
MEDIA = (('next', re.compile(r'下一(首|曲|个歌)|切歌|换(一)?首')), ('previous', re.compile(r'上一(首|曲)')),
         ('playpause', re.compile(r'^(先)?(暂停(一下)?(播放|音乐|歌|视频)?|继续(播放|放)(音乐|歌|视频)?)(吧|一下)?[。!！]?$|(停|暂停)(一下|掉)?(音乐|歌|视频)|(音乐|歌|视频)(停|暂停|继续)|别(放|唱)了')))
NAMES = {'volume': '音量', 'brightness': '亮度', 'wifi': 'Wi-Fi', 'bluetooth': '蓝牙', 'media': '播放'}

# What such a command is made of. Anything left over means the sentence is about something else.
PLAIN = re.compile(r'帮我|帮忙|麻烦|请|给我|把|将|我想|我要|可以|能不能|你|现在|先|再|就|都|有点儿?|一点儿?|一下|一些|稍微|电脑|系统|这个?|放的?|播放|'
                   r'音量|声音|亮度|屏幕?|wi-?fi|无线网络?|网络|蓝牙|bluetooth|音乐|歌曲?|视频|曲子?|打开|关闭|关掉?|开启?|断开|连上|停用|启用|'
                   r'调整?|设置?|到|成|为|百分之|最|暂停|停|继续|别|唱|切|换|下一?|上一?|首|个|turn|on|off|the|volume|up|down|取消|解除|恢复|静音|掉|'
                   r'[大小高低亮暗响轻吵]|太|声|些|点|增|减|降低?|提高?|加|刺眼|晃眼|好|真|很|听不清|听不见|看不清|了|吧|的|啊|呀|哦|嘛|啦|一|\d+|%|[\s，,。.!！~～、]', re.I)


# "宝宝睡着了，电脑别响": the reason may be anything, the wish is the whole last part. The model took it for a wish that
# it be quiet itself. Not for later ("明天开会的时候，电脑别响").
QUIET = re.compile(r'(?:(?P<why>.{1,16})[，,。 ])?(?:请|麻烦|帮我)?(?:让|叫)?(?:我的?|这台?)?电脑(?:先|都|就)?(?:别|不要|不许|不能)(?:再)?'
                   r'(?:响|出声|发出?声音?|有声音|吵)(?:了|啊|吧|哦|呀)*[。!！~～]*')
LATER = re.compile(r'明|后天|等|如果|要是|以后|之后|时候|的时|点|下次|每')


def match(text: str) -> dict | None:
    """system_control arguments, or None when this is not plainly one of these commands."""
    s = str(text or '').strip()
    quiet = QUIET.fullmatch(s)
    if quiet and not LATER.search(quiet['why'] or ''):
        return {'target': 'volume', 'action': 'mute'}
    if not s or len(s) > 24 or QUESTION.search(s) or SECOND.search(s) or re.search(r'不要|别(关|开|调|暂停|停)', s) \
            or PLAIN.sub('', s):
        return None
    for action, words in MEDIA:
        if words.search(s) and not re.search('打开|播放.*的', s):
            return {'target': 'media', 'action': action}
    if WIFI.search(s) or BLUETOOTH.search(s):
        off, on = bool(OFF.search(s)), bool(ON.search(s))
        if off == on or re.search(r'设置|密码|名字|耳机|设备', s):
            return None
        return {'target': 'wifi' if WIFI.search(s) else 'bluetooth', 'action': 'off' if off else 'on'}
    target = 'volume' if SOUND.search(s) else 'brightness' if SCREEN.search(s) else None
    if target is None:
        return None
    if target == 'volume' and re.search(r'取消静音|解除静音|恢复声音|打开声音', s):
        return {'target': target, 'action': 'unmute'}
    if target == 'volume' and re.search(r'静音|关掉?声音|声音关', s):
        return {'target': target, 'action': 'mute'}
    level = re.search(r'(?:到|成|为)\s*(?:百分之)?\s*(\d{1,3})', s)
    if level and int(level[1]) <= 100:
        return {'target': target, 'action': 'set', 'value': level[1]}
    # "太小声了，大一点": the wish at the end decides
    found = [(m.start(), way) for way, words in (('up', UP), ('down', DOWN)) for m in re.finditer(words, s)]
    return {'target': target, 'action': max(found)[1]} if found else None


def reply(arguments: dict, success: bool, result: str) -> str:
    target, action = arguments['target'], arguments['action']
    try:
        data = json.loads(result or '{}')
    except ValueError:
        data = {}
    name = NAMES.get(target, '设置')
    if not success:
        return f"{name}没调成：{data.get('message') or '系统没有响应'}。"
    if target == 'media':
        return {'next': '切到下一首了。', 'previous': '切回上一首了。', 'playpause': '按了播放/暂停键。'}[action]
    if target in ('wifi', 'bluetooth'):
        return f"{name}已{'打开' if action == 'on' else '关闭'}。"
    if action in ('mute', 'unmute'):
        return '已静音。' if action == 'mute' else '声音恢复了。'
    value = str(data.get('value') or arguments.get('value') or '')
    way = {'up': '调高', 'down': '调低', 'set': '调到'}[action]
    if value:
        return f'{name}{way}{"" if action == "set" else "到 "}{value}%。'.replace('调到', '调到 ').replace('  ', ' ')
    return f'{name}已{way}。'
