"""What a video request is about, and which search result fits it."""
from __future__ import annotations

import re

_RE_NVQ_TRAILING_OPEN_LONG = re.compile(
    r"[，,\s]*(然后|再|并且|并|顺便)\s*(把|帮我)?\s*(它|这个|结果|视频|链接)?\s*(打开|点开|播放|播一下|放一下)(吧|一下)?[。.!！？?]*\s*$",
    re.IGNORECASE,
)
_RE_NVQ_TRAILING_OPEN_SHORT = re.compile(
    r"[，,\s]*(把|帮我)?\s*(它|这个|结果|视频|链接)?\s*(打开|点开|播放|播一下|放一下)(吧|一下)?[。.!！？?]*\s*$",
    re.IGNORECASE,
)
_RE_NVQ_TRAILING_OPEN_PLAIN = re.compile(
    r"[，,\s]*(然后|再|并且|并|顺便)\s*打开[。.!！？?]*\s*$",
    re.IGNORECASE,
)

_RE_EVS_PREFIX_NEGATION = re.compile(r"^不是这个\s*[，,]?\s*是\s*")
_RE_EVS_PREFIX_REQUEST = re.compile(r"^(帮我|请|麻烦|请帮我|我想|我想看|帮忙)\s*")
_RE_EVS_PREFIX_VERB = re.compile(r"^(找|搜|搜索|查|看)(一下|下)?\s*")
_RE_EVS_SUFFIX_VIDEO = re.compile(r"\s*(的)?\s*(最新|最近|刚发|本周|今日)?\s*(视频|频道|直播)\s*$")
_RE_EVS_SUFFIX_PLATFORM = re.compile(
    r"\s*(在)?\s*(youtube|bilibili|油管|b站|哔哩哔哩)\s*(上)?\s*$",
    re.IGNORECASE,
)

_QUERY_STRIP_CHARS = " ，,。.!！？?；;:："

# Detect any CJK character in a string
_RE_HAS_CJK = re.compile(r"[\u4e00-\u9fff]")

def is_video_intent(text: str) -> bool:
    """Wants to find or watch a video. "把视频文件夹里的…移走" is about files."""
    s = str(text or "")
    if re.search(r"文件|移到|移动|放到|改名|整理|删|下载|剪辑|压缩|导出", s):
        return False
    return bool(re.search(r"视频|youtube|youtuber|油管|b站|哔哩|bilibili", s, re.I))


def normalize_video_query_for_search(text: str) -> str:
    s = str(text or "").strip()
    if not s:
        return ""
    s = s.strip(_QUERY_STRIP_CHARS)
    s = _RE_NVQ_TRAILING_OPEN_LONG.sub("", s)
    s = _RE_NVQ_TRAILING_OPEN_SHORT.sub("", s)
    s = _RE_NVQ_TRAILING_OPEN_PLAIN.sub("", s)
    return s.strip(_QUERY_STRIP_CHARS)


def extract_video_subject(text: str) -> str:
    s = normalize_video_query_for_search(text)
    if not s:
        return ""
    s = _RE_EVS_PREFIX_NEGATION.sub("", s)
    s = _RE_EVS_PREFIX_REQUEST.sub("", s)
    s = _RE_EVS_PREFIX_VERB.sub("", s)
    s = s.strip(_QUERY_STRIP_CHARS)
    s = _RE_EVS_SUFFIX_VIDEO.sub("", s)
    s = _RE_EVS_SUFFIX_PLATFORM.sub("", s)
    return s.strip(_QUERY_STRIP_CHARS)


def video_subject_tokens(subject: str) -> list[str]:
    s = str(subject or "").strip().lower()
    if not s:
        return []
    parts = [p for p in re.split(r"[^0-9a-zA-Z\u4e00-\u9fff]+", s) if p]
    out: list[str] = []
    for p in parts:
        if _RE_HAS_CJK.search(p):
            if len(p) >= 1:
                out.append(p)
        elif len(p) >= 3:
            out.append(p)
    return out[:8]


def video_subject_match_score(subject: str, item: dict) -> float:
    subj = str(subject or "").strip().lower()
    if not subj:
        return 0.0
    title = str((item or {}).get("title") or "").strip().lower()
    channel = str((item or {}).get("snippet") or "").strip().lower()
    hay = f"{title} {channel}".strip()
    if not hay:
        return 0.0
    if subj in hay:
        return 10.0
    score = 0.0
    for tok in video_subject_tokens(subj):
        if tok and tok in hay:
            score += 2.5 if _RE_HAS_CJK.search(tok) else 1.5
    return score


def wants_open_video_action(text: str) -> bool:
    s = str(text or "").strip().lower()
    return bool(s) and any(k in s for k in ("打开", "点开", "播放", "播一下", "放一下", "open", "play"))


def is_open_only_followup_text(text: str) -> bool:
    """"打开" / "播放吧" / "就这个", with nothing else named."""
    s = str(text or "").strip(_QUERY_STRIP_CHARS).lower()
    return bool(re.fullmatch(r"(好的?|嗯|行|可以)?[，, ]*(就|帮我|把)?(它|这个|视频|链接)?(打开|点开|播放|播|放|看|open|play)?(一下|吧|它|这个|看看)*", s)) \
        and bool(re.search(r"打开|点开|播|放|看|open|play|就这个", s))
