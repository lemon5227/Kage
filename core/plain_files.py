"""File requests that say everything themselves ("把桌面的购房合同移到归档文件夹"): done at once, without a model.

Two things must hold, else the request is left to the model: the whole sentence is one of the forms below, and every
file and folder it names is really there, by its full name or its name without the ending. Nothing is guessed: two
files that both fit, a folder that does not exist, a second wish in the sentence all mean "not mine".
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re

from core.tools.file_ops import FILE_NAME, PLACES, _walk

FOLDERS = {'桌面': 'Desktop', '文稿': 'Documents', '文档': 'Documents', '下载': 'Downloads', '图片': 'Pictures',
           '音乐': 'Music', '影片': 'Movies'}
SHOWN = {v: k for k, v in FOLDERS.items() if k != '文档'}
IN = '(?:文件夹|目录)?(?:里面|上面|里边|上边|里头|上|里|中|下)?(?:的|那个|这个)*'
PLACE = re.compile(f"我?的?(?P<name>{'|'.join(FOLDERS)}){IN}")
SUFFIX = re.compile('txt|md|csv|json|log|docx?|xlsx?|pptx?|pdf|png|jpe?g|gif|heic|mp[34]|m4a|wav|mov|zip|rar|7z|dmg|epub')
TRASH = '废纸篓|垃圾桶|垃圾箱|回收站'
Q = '[“"「『\'‘](?P<{}>[^“”"「」『』\'‘’]+)[”"」』\'’]'
START, END = r'(?:请|麻烦|帮我|给我|帮忙|你)*', r'(?:吧|了|一下|啊|呀|哦)*[。.!！~]*'
ASK = r'(?:呢|啊|呀)?[?？。]*'
LOOK = r'(?:请|麻烦|帮我|给我|你)*(?:看看|看一下|查一下|数一下|数数|告诉我)?'

MOVE = re.compile(rf'{START}(?:把|将)?(?P<src>.+?)(?P<all>都|全部|全)?(?:移动?|搬|挪|放|丢|扔)(?:到|进|去|入|在)+(?P<dest>.+?){END}')
COPY = re.compile(rf'{START}(?:把|将)?(?P<src>.+?)(?P<all>都|全部|全)?(?:复制|拷贝|拷)(?:一份|一个|份)?(?:放)?(?:到|进|去)+(?P<dest>[^，,]+?)(?:[，,]?(?:并)?(?:命名为|改名为|改名叫|叫做?|名为)(?P<new>.+?))?{END}')
RENAME = re.compile(rf'{START}(?:把|将)?(?P<src>.+?)(?:改名|重命名|改个名字|名字改)(?:叫做?|为|成|到)?(?P<new>.+?){END}')
TRASH_1 = re.compile(rf'{START}(?:把|将)?(?P<src>.+?)(?P<all>都|全部|全)?(?:不要了[，, ]*)?(?:帮我|给我)?(?:都|全)?(?:删除|删掉|删|扔掉){END}')
TRASH_2 = re.compile(rf'{START}(?:删除|删掉|删)(?P<src>.+?)(?P<all>)(?:吧|啊|呀)?[。.!！~]*')
MKDIR = re.compile(rf'{START}在(?P<place>.+?)(?:新建|创建|建)(?:一个|个)?(?:叫做?|名为|名叫)?(?P<name>.+?)的?文件夹{END}')
MKDIR_2 = re.compile(rf'{START}在(?P<place>.+?)(?:新建|创建|建)(?:一个|个)?文件夹[，,]?(?:叫做?|名为|名叫|名字叫)(?P<name>.+?){END}')
WRITE = re.compile(rf'{START}在(?P<place>.+?)(?:新建|创建|建)(?:一个|个)?(?:文件)?(?:叫做?|名为)?(?P<name>.+?)[，, ]*(?:里面?|内容)?(?:写上?|是|为|内容是|内容为)[:：]?\s*{Q.format("text")}{END}')
REPLACE = re.compile(rf'{START}(?:把|将)?(?P<src>.+?)(?:里面?|中)?的?(?:把|将)?{Q.format("old")}(?:改成|换成|改为|替换成|替换为){Q.format("new")}{END}')
APPEND = re.compile(rf'{START}(?:在|给|往)(?P<src>.+?)的?(?:里面?|中)?的?(?:最后面?|末尾|结尾|后面)(?:再)?(?:加上?|添加|补上?|写上?)(?:一行|一句)?{Q.format("text")}(?:这一行|这行)?{END}')
CUT = re.compile(rf'{START}(?:把|将)(?P<src>.+?)(?:里面?|中)?的?{Q.format("old")}(?:这|那)?一?行(?:删掉|删除|删|去掉){END}')
LIST = re.compile(rf'{LOOK}(?P<src>.+?)(?:现在)?(?:都)?(?:有|放着)(?:些)?(?:什么|哪些|啥)(?:文件|东西)?{ASK}')
COUNT = re.compile(rf'{LOOK}(?P<src>.+?)(?:一共|总共|现在)?有(?:几|多少)个?\s*(?P<kind>[A-Za-z0-9]+|文件夹|)\s*(?:文件)?{ASK}')
LARGEST = re.compile(rf'{LOOK}(?P<src>.+?)(?:哪个文件最大|最大的(?:文件)?是(?:哪个|什么|哪一个)(?:文件)?){ASK}')
WHERE = re.compile(rf'{LOOK}(?:找一下|找找|找)?(?:我的?)?(?P<name>.+?)(?:在哪里?|放哪里?|放在哪里?|存哪里?)(?:了|儿)?{ASK}')
READ_1 = re.compile(rf'{LOOK}(?P<src>.+?)(?:里面?|中)?(?:写了?|写的|内容)(?:是|的是)?(?:些)?(?:什么|啥)(?:内容)?{ASK}')
READ_2 = re.compile(r'(?:请|麻烦|帮我|给我)*(?:读一下|读读|念一下|念念|读|念)(?:给我听)?(?P<src>.+?)(?:给我听|吧)?[。.!！]*')
# A new name that is really an instruction: "改名为今天的日期".
TOLD = re.compile('的|日期|时间|今天|昨天|明天|一样|英文|中文|拼音|大写|小写|序号|编号|规范|合适|好听|别的|其他')
SHORT = 160                        # characters read out as they are; anything longer is summed up by the model


@dataclass
class Plan:
    calls: list[tuple[str, dict]] = field(default_factory=list)
    text: str = ''                 # the answer; with calls, what is said when all of them worked
    edits: str = ''                # the one document these calls may change


def _plain(name: str) -> str:
    return re.sub(r'\s+', '', name).lower()


def _entries(folder: Path) -> list[os.DirEntry]:
    try:
        with os.scandir(folder) as found:
            return [e for e in found if not e.name.startswith('.')]
    except OSError:
        return []


def _one(words: str, folder: Path, kind: str = 'any') -> Path | None:
    """The entry with this name, or the only one with it before the ending."""
    fits = [e for e in _entries(folder) if kind == 'any' or e.is_dir() == (kind == 'dir')]
    full = [e for e in fits if _plain(e.name) == words]
    found = full or [e for e in fits if _plain(os.path.splitext(e.name)[0]) == words and not e.is_dir()]
    return Path(found[0].path) if len(found) == 1 else None


def _inside(words: str, folder: Path) -> list[tuple[str, Path]]:
    """Folders in ``folder`` that the words begin with, longest name first, with what is said after them."""
    out = []
    for e in _entries(folder):
        name = _plain(e.name)
        if e.is_dir() and words.startswith(name):
            rest = re.sub(f'^{IN}', '', words[len(name):])
            out.append((len(name), rest, Path(e.path)))
    return [(rest, path) for _, rest, path in sorted(out, key=lambda x: -x[0])]


def _place(words: str) -> tuple[str, Path] | None:
    found = PLACE.match(words)
    return (words[found.end():], Path.home() / FOLDERS[found['name']]) if found else None


def _folder(words: str, near: Path | None = None) -> Path | None:
    """An existing folder: 文稿, 桌面的归档文件夹, or 归档文件夹 next to the file."""
    words = re.sub('去$', '', _plain(words))
    placed = _place(words)
    if placed is None and near is None:
        return None
    rest, here = placed or (re.sub('^(?:里面|里边|这里|旁边)的', '', words), near)
    if not rest:
        return here if here.is_dir() else None
    bare = re.sub('(?:这个|那个)?(?:文件夹|目录)?(?:里面|里边|里|中|下面|下)?去?$', '', rest)
    for name in dict.fromkeys((rest, bare)):
        found = _one(name, here, 'dir')
        if found:
            return found
    for rest, path in _inside(rest, here):
        found = path if not rest else _folder(rest, path) if not _place(rest) else None
        if found:
            return found
    return None


def _named(words: str, folder: Path, every: bool) -> list[Path] | None:
    one = _one(words, folder)
    if one:
        return [one]
    kind = re.fullmatch(rf'(?P<all>所有的?|全部的?)?({SUFFIX.pattern})(?:格式的?)?(?:文件)?', words)
    if kind and (every or kind['all']):
        endings = {'.jpg', '.jpeg'} if kind[2] in ('jpg', 'jpeg') else {f'.{kind[2]}'}
        found = sorted(Path(e.path) for e in _entries(folder) if not e.is_dir() and Path(e.name).suffix.lower() in endings)
        return found or None
    parts = [p for p in re.split('以及|[、，,和跟与及]', words) if p]
    if len(parts) > 1:
        found = [_one(re.sub(r'^还有|都$', '', p), folder) for p in parts]
        if all(found) and len(set(found)) == len(found):
            return found
    for rest, path in _inside(words, folder):
        if rest and (found := _named(rest, path, every)):
            return found
    return None


def _files(words: str, every: bool = False) -> list[Path] | None:
    words = re.sub('^(?:我的?|那个|这个)(?=.)', '', _plain(words))
    if words.startswith('打开的'):
        from core.computer_use import desktop_service
        found = {d['path'] for d in desktop_service.open_documents() if _plain(Path(d['path']).name) == words[3:]}
        return [Path(found.pop())] if len(found) == 1 else None
    placed = _place(words)
    if placed:
        rest = re.sub('(?:这个|那个)文件$', '', placed[0])
        found = _named(rest, placed[1], every) if rest else None
        if found:
            return found
        parts = [_place(p) for p in re.split(f"[、，,和跟与及](?={'|'.join(FOLDERS)})", words)]       # 文稿里的甲和桌面的乙
        each = [_one(p[0], p[1]) if p and p[0] else None for p in parts]
        return each if len(each) > 1 and all(each) else None
    return _anywhere(words) if FILE_NAME.fullmatch(words) else None


def _anywhere(words: str) -> list[Path] | None:
    """The only file of this full name in the user's folders."""
    found = {Path(p) for p in _walk([str(Path.home() / p) for p in PLACES], [words]) if _plain(Path(p).name) == words}
    return list(found) if len(found) == 1 else None


def _missing(words: str) -> Plan | None:
    """A full file name that is nowhere: say so. Any doubt about where the name begins is left to the model."""
    placed = _place(_plain(words))
    name = placed[0] if placed else ''
    if not FILE_NAME.fullmatch(name) or re.search('的|[那这]个|[和跟与或]', name):
        return None
    ending = os.path.splitext(name)[1]
    near = _walk([str(Path.home() / p) for p in PLACES], [ending])
    if any(name.endswith(_plain(Path(p).name)) for p in near):
        return None
    return Plan(text=f'没找到 {name}，什么都没动。')


def _new_name(words: str, old: Path | None = None) -> str | None:
    said = re.fullmatch(Q.format('name'), words.strip())
    name = said['name'].strip() if said else words.strip()
    if not name or len(name) > 60 or re.search('[/\\\\:：，,。；;！？!?\n]', name) or name.startswith('.'):
        return None
    if not said and not FILE_NAME.fullmatch(_plain(name)) and (len(name) > 15 or TOLD.search(name) or re.search('然后|再|并', name)):
        return None
    ending = old.suffix if old and not old.is_dir() else ''
    return name if not ending or os.path.splitext(name)[1] else name + ending


def _shown(folder: Path) -> str:
    return SHOWN.get(folder.name, folder.name) if folder.parent == Path.home() else folder.name


def _names(paths: list[Path]) -> str:
    return '、'.join(p.name for p in paths[:5]) + (f' 等 {len(paths)} 个文件' if len(paths) > 5 else '')


def _text_of(path: Path) -> str | None:
    try:
        return path.read_text('utf-8') if path.is_file() and path.stat().st_size < 200_000 else None
    except (OSError, UnicodeDecodeError):
        return None


# --- one function for each form ---------------------------------------------------------------------------------------
def _move(m) -> Plan | None:
    files = _files(m['src'], bool(m['all']))
    if not files:
        return _missing(m['src']) if _folder(m['dest'], Path.home() / 'Desktop') else None
    if re.fullmatch(f'(?:{TRASH})(?:里|去)*', _plain(m['dest'])):
        return Plan([('fs_trash', {'path': str(p)}) for p in files])
    to = _folder(m['dest'], files[0].parent)
    if to is None or any(p.parent == to or p == to or p in to.parents or (to / p.name).exists() for p in files):
        return None
    if len(files) == 1:
        calls = [('fs_move', {'src': str(files[0]), 'dest_dir': str(to)})]
    else:                                                      # one step, so that one "撤销" takes all of it back
        calls = [('fs_apply', {'ops': [{'op': 'move', 'src': str(p), 'dest_dir': str(to)} for p in files]})]
    return Plan(calls, f'{_names(files)} 移到{_shown(to)}了。')


def _copy(m) -> Plan | None:
    files = _files(m['src'], bool(m['all']))
    if not files:
        return _missing(m['src'])
    to = _folder(m['dest'], files[0].parent)
    name = _new_name(m['new'], files[0]) if m['new'] else ''
    if to is None or len(files) != 1 or name is None or (to / (name or files[0].name)).exists() or files[0] in (to, *to.parents):
        return None
    return Plan([('fs_copy', {'src': str(files[0]), 'dest_dir': str(to), **({'new_name': name} if name else {})})],
                f'{files[0].name} 复制到{_shown(to)}了{f"，叫 {name}" if name else ""}。')


def _rename(m) -> Plan | None:
    files = _files(m['src'])
    if not files:
        return _missing(m['src'])
    name = _new_name(m['new'], files[0])
    if len(files) != 1 or not name or (files[0].parent / name).exists():
        return None
    return Plan([('fs_rename', {'path': str(files[0]), 'new_name': name})], f'{files[0].name} 改名为 {name} 了。')


def _trash(m) -> Plan | None:
    files = _files(m['src'], bool(m['all']))
    return Plan([('fs_trash', {'path': str(p)}) for p in files]) if files else _missing(m['src'])


def _mkdir(m) -> Plan | None:
    where, name = _folder(m['place']), _new_name(m['name'])
    if not where or not name or re.search('[、和跟与]|[几两三四五六七八九十]个', name) or (where / name).exists():
        return None
    return Plan([('fs_mkdir', {'path': str(where / name)})], f'在{_shown(where)}建好了文件夹 {name}。')


def _write(m) -> Plan | None:
    where, name = _folder(m['place']), _new_name(m['name'])
    if not where or not name or not FILE_NAME.fullmatch(_plain(name)) or (where / name).exists():
        return None
    return Plan([('fs_write', {'path': str(where / name), 'content': m['text'] + '\n'})], f'在{_shown(where)}写好了 {name}。')


def _document(words: str) -> tuple[Path, str] | None:
    files = _files(words)
    text = _text_of(files[0]) if files and len(files) == 1 else None
    return (files[0], text) if text is not None else None


def _replace(m) -> Plan | None:
    found = _document(m['src'])
    if not found or found[1].count(m['old']) != 1 or m['old'] == m['new']:
        return None
    return Plan([('doc_replace', {'path': str(found[0]), 'old': m['old'], 'new': m['new']})],
                f"{found[0].name} 里的“{m['old']}”改成“{m['new']}”了。", str(found[0]))


def _append(m) -> Plan | None:
    found = _document(m['src'])
    if not found:
        return None
    return Plan([('doc_append_lines', {'path': str(found[0]), 'lines': [m['text']]})],
                f"在 {found[0].name} 最后加上了“{m['text']}”。", str(found[0]))


def _cut(m) -> Plan | None:
    found = _document(m['src'])
    lines = [line for line in found[1].splitlines() if m['old'] in line] if found else []
    if len(lines) != 1 or found[1].count(lines[0]) != 1:
        return None
    return Plan([('doc_replace', {'path': str(found[0]), 'old': lines[0], 'new': ''})],
                f'{found[0].name} 里“{lines[0].strip()}”那行删掉了。', str(found[0]))


def _look(words: str) -> tuple[Path, list[os.DirEntry], list[os.DirEntry]] | None:
    folder = _folder(words)
    if not folder:
        return None
    entries = sorted(_entries(folder), key=lambda e: e.name)
    return folder, [e for e in entries if not e.is_dir()], [e for e in entries if e.is_dir()]


def _list(m) -> Plan | None:
    found = _look(m['src'])
    if not found:
        return None
    where, files, folders = found
    said = [f"{len(group)} 个{what}：{'、'.join(e.name for e in group[:6])}{' 等' if len(group) > 6 else ''}"
            for group, what in ((files, '文件'), (folders, '文件夹')) if group]
    return Plan(text=f"{_shown(where)}里有 {'；'.join(said)}。" if said else f'{_shown(where)}里是空的。')


def _count(m) -> Plan | None:
    found, kind = _look(m['src']), m['kind'].lower()
    if not found or kind and kind != '文件夹' and not SUFFIX.fullmatch(kind):
        return None
    where, files, folders = found
    if kind == '文件夹':
        return Plan(text=f'{_shown(where)}里有 {len(folders)} 个文件夹。')
    if kind:
        endings = ('.jpg', '.jpeg') if kind in ('jpg', 'jpeg') else (f'.{kind}',)
        return Plan(text=f'{_shown(where)}里有 {sum(e.name.lower().endswith(endings) for e in files)} 个 {kind} 文件。')
    return Plan(text=f"{_shown(where)}里有 {len(files)} 个文件{f'，另外有 {len(folders)} 个文件夹' if folders else ''}。")


def _largest(m) -> Plan | None:
    found = _look(m['src'])
    if not found or not found[1]:
        return None
    big = max(found[1], key=lambda e: e.stat().st_size)
    size, unit = float(big.stat().st_size), 'B'
    for unit in ('B', 'KB', 'MB', 'GB'):
        if size < 1000 or unit == 'GB':
            break
        size /= 1000
    return Plan(text=f'{_shown(found[0])}里最大的文件是 {big.name}，{size:.3g} {unit}。')


def _where(m) -> Plan | None:
    name = _plain(m['name'])
    if len(name) < 2:
        return None
    found = sorted({p for p in _walk([str(Path.home() / p) for p in PLACES], [name])
                    if name in (_plain(Path(p).name), _plain(Path(p).stem))})
    if not found or len(found) > 3:
        return None
    def said(path: str) -> str:
        parts = Path(path).relative_to(Path.home()).parts[:-1]
        return '的 '.join([SHOWN.get(parts[0], parts[0]), '/'.join(parts[1:])]) + ' 文件夹里' if parts[1:] else f'{SHOWN[parts[0]]}里'
    return Plan(text='；'.join(f'{Path(p).name} 在{said(p)}' for p in found) + '。')


def _read(m) -> Plan | None:
    found = _document(m['src'])
    if not found or len(found[1].strip()) > SHORT:
        return None
    text = '；'.join(line.strip() for line in found[1].splitlines() if line.strip())
    return Plan(text=f'{found[0].name} 里写着：{text}' if text else f'{found[0].name} 是空的。')


FORMS = ((REPLACE, _replace), (APPEND, _append), (CUT, _cut), (WRITE, _write), (MKDIR_2, _mkdir), (MKDIR, _mkdir), (COPY, _copy), (RENAME, _rename),
         (MOVE, _move), (TRASH_1, _trash), (TRASH_2, _trash), (COUNT, _count), (LARGEST, _largest), (LIST, _list),
         (READ_1, _read), (READ_2, _read), (WHERE, _where))


def fits(text: str) -> bool:
    """Whether the words alone could be such a request; looks at no file."""
    s = text.strip()
    return len(s) <= 100 and '\n' not in s and any(form.fullmatch(s) for form, _ in FORMS)


def match(text: str) -> Plan | None:
    s = text.strip()
    for form, plan in FORMS:
        m = form.fullmatch(s)
        if m and (found := plan(m)):
            return found
    return None
