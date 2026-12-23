"""Clock, date, sums and small talk: answered from code, right away."""
from __future__ import annotations

import ast
import datetime
import operator
import random
import re

from core.turn import Reply

END = r'[了呀啊吗呢吧]*[?？。!！~]*'
TIME = re.compile(r'(请问|告诉我|帮我看看|看看)?(现在|这会儿)?(是)?(几点|什么时间|时间|几点钟)' + END)
DATE = re.compile(r'(请问|告诉我)?(今天|明天|后天|昨天)(是)?(几号|几月几号|几月几日|什么日期|星期几|周几|礼拜几|日期)' + END)
SMALL_TALK = (
    (re.compile(r'(你好|您好|嗨|哈喽|hi|hello|早上好|早|下午好|晚上好|在吗)[呀啊吗]*(kage)?[。!！~]*', re.I), ('在呢，要做什么？', '你好呀，说吧。')),
    (re.compile(r'(好的?|嗯)?[，, ]*(谢谢|多谢|谢啦|辛苦|thank you|thanks)(你|了|啦|啊)*[。!！~]*', re.I), ('不客气。', '应该的。')),
    (re.compile(r'(晚安|拜拜|再见|bye)[啦呀]*[。!！~]*', re.I), ('晚安，好好休息。', )),
)
ABLE = re.compile(r'你(都)?(能|会)(干|做|帮我做)?(什么|啥|哪些事?)' + END)
DAYS = {'昨天': -1, '今天': 0, '明天': 1, '后天': 2}
WORDS = (('加上', '+'), ('加', '+'), ('减去', '-'), ('减', '-'), ('乘以', '*'), ('乘', '*'), ('除以', '/'), ('×', '*'), ('x', '*'),
         ('÷', '/'), ('（', '('), ('）', ')'))
OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.USub: operator.neg}


def reply(text: str) -> Reply | None:
    s, now = str(text or '').strip(), datetime.datetime.now()
    if TIME.fullmatch(s):
        return Reply(f'现在 {now:%H:%M}。', 'instant')
    asked = DATE.fullmatch(s)
    if asked:
        day = now + datetime.timedelta(days=DAYS[asked[2]])
        return Reply(f"{asked[2]}是 {day.month} 月 {day.day} 日，星期{'一二三四五六日'[day.weekday()]}。", 'instant')
    if ABLE.fullmatch(s):
        return Reply('整理和改文件、查网页、看日程和邮件、收发微信、开应用、调声音亮度，还能记住你告诉我的事。直接说要做什么就行。', 'instant')
    for pattern, answers in SMALL_TALK:
        if pattern.fullmatch(s):
            return Reply(random.choice(answers), 'instant')
    value = calculate(s)
    return Reply(f'等于 {value}。', 'instant') if value is not None else None


def calculate(text: str) -> str | None:
    """"128 乘以 46 等于多少", "1500 的 15% 是多少". Anything that is not only a sum is None."""
    s = re.sub(r'^(帮我|请)?(算一下|算算|计算)?|(等于|是)?(多少|几)?[?？。]*$|=$', '', text.strip().lower())
    s = re.sub(r'(\d+(?:\.\d+)?)\s*的\s*(\d+(?:\.\d+)?)\s*%', r'\1*\2/100', s)
    s = re.sub(r'(\d+(?:\.\d+)?)\s*的\s*百分之\s*(\d+(?:\.\d+)?)', r'\1*\2/100', s)
    for word, sign in WORDS:
        s = s.replace(word, sign)
    if not re.fullmatch(r'[\d.+\-*/() ]{3,40}', s) or not re.search(r'\d\s*[+\-*/]', s) or '**' in s or '//' in s:
        return None
    if re.fullmatch(r'[\d\-/ ]+', s) and s.count('-') + s.count('/') > 1:          # a date or a phone number
        return None

    def run(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in OPS:
            return OPS[type(node.op)](run(node.left), run(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in OPS:
            return OPS[type(node.op)](run(node.operand))
        raise ValueError(node)
    try:
        value = run(ast.parse(s.strip(), mode='eval').body)
    except (SyntaxError, ValueError):
        return None
    except ZeroDivisionError:
        return None
    return f'{value:.10g}' if isinstance(value, float) else str(value)
