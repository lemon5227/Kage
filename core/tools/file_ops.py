"""File operation tools — move, rename, write, trash, search, apply."""

from contextlib import contextmanager
from contextvars import ContextVar
import os
import json
import re
import shutil
import subprocess
import tempfile
import time

from core.undo_log import UndoLog, _move_to_trash

# Blocked system-critical paths
_BLOCKED_PATHS = ("/etc", "/usr", "/bin", "/sbin", "/var", "/System", "/Library", "/private/etc")

# Resolve the user home and tmp directories once at import. These are stable
# for the process lifetime, so re-resolving them on every fs_* call is waste.
_HOME_REAL = os.path.realpath(os.path.expanduser("~"))
_TMP_REAL = os.path.realpath(tempfile.gettempdir())


def _is_path_allowed(path: str) -> bool:
    """Check if a resolved path is within allowed directories."""
    real = os.path.realpath(path)
    # Block system-critical paths explicitly
    for blocked in _BLOCKED_PATHS:
        if real == blocked or real.startswith(blocked + "/"):
            # Exception: /private/var/folders (macOS temp) and /var/folders are allowed
            if "/var/folders" in real or "/private/var/folders" in real:
                break
            return False
    # Must be under user home or temp directories (resolved once at import).
    if real == _HOME_REAL or real.startswith(_HOME_REAL + "/"):
        return True
    if real == _TMP_REAL or real.startswith(_TMP_REAL + "/"):
        return True
    return False


def _validate_path(path: str) -> tuple[str, str | None]:
    """Expand and validate a path. Returns (resolved_path, error_message_or_None)."""
    p = os.path.expanduser(str(path or "").strip())
    if not p:
        return "", "path 不能为空"
    if not _is_path_allowed(p):
        return p, f"路径不在允许范围内: {p}"
    return p, None


def fs_move(src: str, dest_dir: str, workspace_dir: str = "~/.kage") -> str:
    """Move a file/dir into dest_dir (non-destructive). Records undo."""
    s = str(src or "").strip()
    d = str(dest_dir or "").strip()
    if not s or not d:
        return json.dumps({"success": False, "error": "InvalidInput", "message": "src/dest_dir 不能为空"}, ensure_ascii=False)
    s = os.path.expanduser(s)
    d = os.path.expanduser(d)
    s, err = _validate_path(s)
    if err:
        return json.dumps({"success": False, "error": "PathBlocked", "message": err}, ensure_ascii=False)
    d, err = _validate_path(d)
    if err:
        return json.dumps({"success": False, "error": "PathBlocked", "message": err}, ensure_ascii=False)
    if not os.path.exists(s):
        return json.dumps({"success": False, "error": "NotFound", "message": f"未找到: {s}"}, ensure_ascii=False)
    os.makedirs(d, exist_ok=True)
    base = os.path.basename(s.rstrip(os.sep))
    target = os.path.join(d, base)
    if os.path.exists(target):
        target = os.path.join(d, f"{base}.{int(time.time())}")
    undo = UndoLog(workspace_dir=workspace_dir)
    entry_id = undo.append({"type": "fs_move", "ops": [{"op": "move", "src": s, "dst": target}]})
    shutil.move(s, target)
    return json.dumps({"success": True, "moved": {"from": s, "to": target}, "undo_id": entry_id}, ensure_ascii=False)


def fs_rename(path: str, new_name: str, workspace_dir: str = "~/.kage") -> str:
    """Rename a file/dir (non-destructive). Records undo."""
    p = str(path or "").strip()
    nn = str(new_name or "").strip()
    if not p or not nn:
        return json.dumps({"success": False, "error": "InvalidInput", "message": "path/new_name 不能为空"}, ensure_ascii=False)
    p, err = _validate_path(p)
    if err:
        return json.dumps({"success": False, "error": "PathBlocked", "message": err}, ensure_ascii=False)
    if not os.path.exists(p):
        return json.dumps({"success": False, "error": "NotFound", "message": f"未找到: {p}"}, ensure_ascii=False)
    # Prevent directory traversal in new_name
    if "/" in nn or "\\" in nn or nn in (".", ".."):
        return json.dumps({"success": False, "error": "InvalidInput", "message": "new_name 不能包含路径分隔符"}, ensure_ascii=False)
    parent = os.path.dirname(p)
    target = os.path.join(parent, nn)
    if os.path.exists(target):
        return json.dumps({"success": False, "error": "Exists", "message": f"目标已存在: {target}"}, ensure_ascii=False)
    undo = UndoLog(workspace_dir=workspace_dir)
    entry_id = undo.append({"type": "fs_rename", "ops": [{"op": "move", "src": p, "dst": target}]})
    shutil.move(p, target)
    return json.dumps({"success": True, "renamed": {"from": p, "to": target}, "undo_id": entry_id}, ensure_ascii=False)


def _keep(path: str, workspace_dir: str) -> dict:
    """The undo step for writing ``path``; an existing file is backed up first."""
    if not os.path.exists(path):
        return {"op": "created", "path": path}
    backup_dir = os.path.join(os.path.expanduser(workspace_dir), "undo", "backups")
    os.makedirs(backup_dir, exist_ok=True)
    backup = os.path.join(backup_dir, f"{os.path.basename(path)}.{time.time_ns()}.bak")
    shutil.copy2(path, backup)
    return {"op": "restore", "path": path, "backup": backup}


def fs_write(path: str, content: str, workspace_dir: str = "~/.kage") -> str:
    """Write text to a file. Undoable: backup created before overwrite."""
    p = str(path or "").strip()
    if not p:
        return json.dumps({"success": False, "error": "InvalidInput", "message": "path 不能为空"}, ensure_ascii=False)
    p, err = _validate_path(p)
    if err:
        return json.dumps({"success": False, "error": "PathBlocked", "message": err}, ensure_ascii=False)
    blocked = _out_of_scope(p) if os.path.exists(p) else None
    if blocked:
        return json.dumps({"success": False, "error": "OutOfScope", "message": f"已经有这个文件了。{blocked}，或者换个文件名"},
                          ensure_ascii=False)
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    undo = UndoLog(workspace_dir=workspace_dir)
    ops = []
    ops.append(_keep(p, workspace_dir))
    if _doc_scope() is not None:
        _doc_scope().add(os.path.realpath(p))                 # its own new file may be edited in the same request
    entry_id = undo.append({"type": "fs_write", "ops": ops})
    with open(p, "w", encoding="utf-8") as f:
        f.write(str(content or ""))
    return json.dumps({"success": True, "written": p, "undo_id": entry_id}, ensure_ascii=False)


def fs_trash(path: str, workspace_dir: str = "~/.kage") -> str:
    """Move file/dir to Trash (recoverable). Records undo."""
    p = str(path or "").strip()
    if not p:
        return json.dumps({"success": False, "error": "InvalidInput", "message": "path 不能为空"}, ensure_ascii=False)
    p, err = _validate_path(p)
    if err:
        return json.dumps({"success": False, "error": "PathBlocked", "message": err}, ensure_ascii=False)
    if not os.path.exists(p):
        return json.dumps({"success": False, "error": "NotFound", "message": f"未找到: {p}"}, ensure_ascii=False)
    undo = UndoLog(workspace_dir=workspace_dir)
    trashed = _move_to_trash(p)
    entry_id = undo.append({"type": "fs_trash", "ops": [{"op": "untrash", "original": p, "trashed": trashed}]})
    return json.dumps({"success": True, "trashed": trashed, "undo_id": entry_id}, ensure_ascii=False)


def fs_undo_last(workspace_dir: str = "~/.kage", within_hours: float | None = None) -> str:
    """Undo the last recorded filesystem operation."""
    undo = UndoLog(workspace_dir=workspace_dir)
    return json.dumps(undo.undo_last(within_hours), ensure_ascii=False)


def fs_copy(src: str, dest_dir: str, new_name: str = "", workspace_dir: str = "~/.kage") -> str:
    """Copy a file or folder; the original stays. Undo moves the copy to the Trash."""
    def refuse(error: str, message: str) -> str:
        return json.dumps({"success": False, "error": error, "message": message}, ensure_ascii=False)
    s, err = _validate_path(str(src or "").strip())
    d, err2 = _validate_path(str(dest_dir or "").strip())
    name = str(new_name or "").strip() or os.path.basename(s.rstrip(os.sep))
    if err or err2:
        return refuse("PathBlocked", err or err2)
    if "/" in name or name in (".", ".."):
        return refuse("InvalidInput", "new_name 只能是文件名")
    if not os.path.exists(s):
        return refuse("NotFound", f"未找到: {s}")
    target = os.path.join(d, name)
    if os.path.exists(target):
        return refuse("Exists", f"目标已存在: {target}")
    if os.path.isdir(s) and os.path.realpath(target).startswith(os.path.realpath(s) + os.sep):
        return refuse("InvalidInput", "不能把文件夹复制到它自己里面")
    os.makedirs(d, exist_ok=True)
    (shutil.copytree if os.path.isdir(s) else shutil.copy2)(s, target)
    if _doc_scope() is not None:
        _doc_scope().add(os.path.realpath(target))            # its own new file may be edited in the same request
    entry_id = UndoLog(workspace_dir=workspace_dir).append({"type": "fs_copy", "ops": [{"op": "created", "path": target}]})
    return json.dumps({"success": True, "copied": {"from": s, "to": target}, "undo_id": entry_id}, ensure_ascii=False)


def fs_mkdir(path: str, workspace_dir: str = "~/.kage") -> str:
    """Make a folder. Undo moves it to the Trash."""
    p, err = _validate_path(str(path or "").strip())
    if err:
        return json.dumps({"success": False, "error": "PathBlocked", "message": err}, ensure_ascii=False)
    if os.path.exists(p):
        return json.dumps({"success": False, "error": "Exists", "message": f"已经有了: {p}"}, ensure_ascii=False)
    os.makedirs(p)
    entry_id = UndoLog(workspace_dir=workspace_dir).append({"type": "fs_mkdir", "ops": [{"op": "created", "path": p}]})
    return json.dumps({"success": True, "created": p, "undo_id": entry_id}, ensure_ascii=False)


def fs_list(path: str, limit: int = 200) -> str:
    """What is directly inside a folder, largest first. Hidden files are counted, not listed."""
    folder, blocked = _validate_path(os.path.expanduser(str(path or "").strip() or "~"))
    if blocked:
        return json.dumps({"success": False, "error": "PathBlocked", "message": blocked}, ensure_ascii=False)
    if not os.path.isdir(folder):
        return json.dumps({"success": False, "error": "NotFound", "message": f"没有这个文件夹: {folder}"}, ensure_ascii=False)
    files, folders, hidden = [], [], 0
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.name.startswith("."):
                hidden += 1
                continue
            info = entry.stat(follow_symlinks=False)
            changed = time.strftime("%Y-%m-%d %H:%M", time.localtime(info.st_mtime))
            if entry.is_dir():
                folders.append({"name": entry.name, "changed": changed})
            else:
                files.append({"name": entry.name, "bytes": info.st_size, "changed": changed})
    files.sort(key=lambda f: -f["bytes"])
    return json.dumps({"success": True, "folder": folder, "file_count": len(files), "folder_count": len(folders),
                       "hidden": hidden, "folders": folders[:limit], "files": files[:limit]}, ensure_ascii=False)


PLACES = ("Desktop", "Documents", "Downloads")
SKIP_FOLDERS = {"node_modules", "__pycache__", "venv", "Library"}


def _walk(roots: list[str], words: list[str], seconds: float = 0.4):
    """Names below the roots that contain every word, nearest first. Stops when the time is up."""
    deadline, level = time.monotonic() + seconds, list(roots)
    while level:
        below = []
        for folder in level:
            if time.monotonic() > deadline:
                return
            try:
                entries = sorted(os.scandir(folder), key=lambda e: e.name)
            except OSError:
                continue
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                if all(w in entry.name.lower() for w in words):
                    yield entry.path
                if entry.is_dir(follow_symlinks=False) and entry.name not in SKIP_FOLDERS:
                    below.append(entry.path)
        level = below


def fs_search(query: str, kind: str = "any", max_results: int = 20, scope: list[str] | None = None) -> str:
    """Find files and folders by name: a direct look in the user's folders, then Spotlight for the rest of the Mac.

    Spotlight alone misses a file made a moment ago, which then "does not exist"."""
    words = str(query or "").replace("*", " ").lower().split()
    if not words:
        return json.dumps({"success": False, "error": "InvalidInput", "message": "query 为空"}, ensure_ascii=False)
    fits = {"dir": os.path.isdir, "file": os.path.isfile}.get(str(kind or "any").strip().lower(), os.path.exists)
    limit = max(1, min(200, int(max_results or 20)))
    scopes = [os.path.expanduser(str(s)) for s in scope or [] if str(s).strip()]
    scopes = [s for s in scopes if os.path.isdir(s)]

    def spotlight():
        for one in scopes or [None]:
            args = ["mdfind", *(["-onlyin", one] if one else []), "-name", " ".join(words)]
            try:
                found = subprocess.run(args, text=True, capture_output=True, timeout=5).stdout
            except (OSError, subprocess.SubprocessError):
                continue
            yield from (line.strip() for line in found.splitlines() if line.strip())

    results: list[str] = []
    roots = scopes or [os.path.expanduser(f"~/{place}") for place in PLACES]
    for source in (_walk(roots, words), spotlight()):
        for path in source:
            if path not in results and fits(path):
                results.append(path)
            if len(results) >= limit:
                break
        if len(results) >= limit:
            break
    return json.dumps({"success": True, "results": results}, ensure_ascii=False)


def fs_preview(ops: list[dict]) -> str:
    """Preview a generic file operation plan."""
    if not isinstance(ops, list) or not ops:
        return json.dumps({"success": False, "error": "InvalidInput", "message": "ops 为空"}, ensure_ascii=False)
    summary = []
    has_trash = False
    for op in ops[:200]:
        if not isinstance(op, dict):
            continue
        kind = str(op.get("op") or "").strip().lower()
        if kind == "move":
            summary.append({"op": "move", "src": op.get("src"), "dest_dir": op.get("dest_dir")})
        elif kind == "rename":
            summary.append({"op": "rename", "path": op.get("path"), "new_name": op.get("new_name")})
        elif kind == "write":
            content = str(op.get("content") or "")
            summary.append({"op": "write", "path": op.get("path"), "bytes": len(content.encode("utf-8"))})
        elif kind == "trash":
            has_trash = True
            summary.append({"op": "trash", "path": op.get("path")})
    return json.dumps({"success": True, "has_trash": has_trash, "ops": summary}, ensure_ascii=False)


def fs_apply(ops: list[dict], workspace_dir: str = "~/.kage") -> str:
    """Apply a generic file operation plan (undoable)."""
    if not isinstance(ops, list) or not ops:
        return json.dumps({"success": False, "error": "InvalidInput", "message": "ops 不能为空"}, ensure_ascii=False)

    undo = UndoLog(workspace_dir=workspace_dir)
    applied = []
    for op in ops:
        if not isinstance(op, dict):
            continue
        kind = str(op.get("op") or "").strip().lower()
        if kind == "move":
            src, err = _validate_path(str(op.get("src", "")))
            if err:
                continue
            dest_dir, err = _validate_path(str(op.get("dest_dir", "")))
            if err:
                continue
            if not src or not dest_dir or not os.path.exists(src):
                continue
            os.makedirs(dest_dir, exist_ok=True)
            base = os.path.basename(src.rstrip(os.sep))
            target = os.path.join(dest_dir, base)
            if os.path.exists(target):
                target = os.path.join(dest_dir, f"{base}.{int(time.time())}")
            shutil.move(src, target)
            applied.append({"op": "move", "src": src, "dst": target})
        elif kind == "rename":
            path, err = _validate_path(str(op.get("path", "")))
            if err:
                continue
            new_name = str(op.get("new_name", ""))
            if not path or not new_name or not os.path.exists(path):
                continue
            if "/" in new_name or "\\" in new_name:
                continue
            parent = os.path.dirname(path)
            target = os.path.join(parent, new_name)
            if os.path.exists(target):
                continue
            shutil.move(path, target)
            applied.append({"op": "rename", "src": path, "dst": target})
        elif kind == "write":
            path, err = _validate_path(str(op.get("path", "")))
            if err:
                continue
            content = str(op.get("content", ""))
            if not path or (os.path.exists(path) and _out_of_scope(path)):
                continue
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            applied.append(_keep(path, workspace_dir))
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
        elif kind == "trash":
            path, err = _validate_path(str(op.get("path", "")))
            if err:
                continue
            if not path or not os.path.exists(path):
                continue
            trashed = _move_to_trash(path)
            applied.append({"op": "trash", "path": path, "trashed": trashed})

    if applied:
        entry_id = undo.append({"type": "fs_apply", "ops": applied})
        return json.dumps({"success": True, "applied": len(applied), "undo_id": entry_id}, ensure_ascii=False)
    return json.dumps({"success": False, "error": "NoOpsApplied", "message": "没有可执行的操作"}, ensure_ascii=False)


# --- D0: line-safe document edits (the G0 interface lesson) ---------------------------------------------
# The 4B student cannot reliably retype a whole document inside a JSON string: in G0 it dropped final line
# breaks or wrote a literal "\n" (TextEdit 4/18 with whole-text writes, 17/18 with these operations). These
# tools read, replace one exact piece, or append lines; line breaks are written by the program, and every
# change goes through fs_write so it is undoable.
_DOC_MAX_BYTES = 200_000
# Files this turn may edit (set by the server per turn from what the user named; None = no restriction, e.g.
# tests and experiments). 10-25: given an unknown file name, the model was handed every open document and ran
# doc_replace three times on the user's real code file in VS Code (no-op replacements, content unchanged).
_DOC_SCOPE: set[str] | None = None


def set_doc_scope(paths) -> None:
    """What holds outside of any request (see ``only_for``)."""
    global _DOC_SCOPE
    _DOC_SCOPE = _real(paths)


def _real(paths) -> set[str] | None:
    return None if paths is None else {os.path.realpath(os.path.expanduser(p)) for p in paths}


# (files it may edit, its words in lower case, files it names that do not exist) of the request being worked on. Each
# request has its own: one in front that ends must not change the rules of the work still running in the background.
_REQUEST: ContextVar[tuple[set[str] | None, str, tuple[str, ...]] | None] = ContextVar("file_rules", default=None)


@contextmanager
def only_for(scope, text: str = "", missing=()):
    before = _REQUEST.set((_real(scope), str(text or "").lower(), tuple(missing)))
    try:
        yield
    finally:
        _REQUEST.reset(before)


def _doc_scope() -> set[str] | None:
    rules = _REQUEST.get()
    return rules[0] if rules else _DOC_SCOPE


def _out_of_scope(path: str) -> str | None:
    scope = _doc_scope()
    if scope is None or os.path.realpath(path) in scope:
        return None
    return ("这个文件不在本次请求涉及的范围内，不能修改；"
            + ("可以修改的文件：" + "、".join(sorted(scope)) if scope else "请先问用户要改哪个文件"))


# Files with an extension, as people say them. Names with spaces or brackets are compared as a whole (_is_named).
FILE_NAME = re.compile(r"[\w\-\u4e00-\u9fff]+\.(?:txt|md|markdown|csv|json|log|py|js|ts|html?|ya?ml|docx?|xlsx?|pptx?|pdf|rtf|pages|"
                       r"numbers|key|epub|png|jpe?g|gif|heic|webp|svg|psd|mp[34]|m4a|wav|mov|mkv|zip|rar|7z|dmg|srt)(?![A-Za-z0-9_])", re.I)
# What may stand right before a name without being part of it: "把我那个发票.pdf". "旧发票.pdf" is another file.
_BEFORE_A_NAME = re.compile(r"(?:的|个|份|张|把|将|和|跟|与|及|到|里|上|中|给|叫|动|移|搬|删|除|开|制|掉|下|看|读|在)$")
_SHELL_CHANGES = re.compile(r"\b(mv|cp|rm|trash|ditto|rsync)\b")


def _is_named(name: str, text: str) -> bool:
    """Whether the request says this very file name."""
    name = name.lower()
    if not FILE_NAME.fullmatch(name):
        return name in text
    return any(said == name or said.endswith(name) and bool(_BEFORE_A_NAME.search(said[:-len(name)]))
               for said in FILE_NAME.findall(text))


def not_the_named_file(tool: str, arguments: dict) -> str | None:
    """Why this call must not run: the user named a file that does not exist and this touches another one.

    The 4B model moved "invoice-old.pdf" when asked for a missing "invoice.pdf", every time, and said it was done."""
    _, text, missing = _REQUEST.get() or (None, "", ())
    if not missing:
        return None
    if tool in ("fs_move", "fs_copy"):
        paths = [arguments.get("src")]
    elif tool in ("fs_rename", "fs_trash"):
        paths = [arguments.get("path")]
    elif tool == "fs_apply":
        paths = [op.get("src") or op.get("path") for op in arguments.get("ops") or []
                 if isinstance(op, dict) and str(op.get("op") or "").strip().lower() != "write"]
    elif tool == "exec" and _SHELL_CHANGES.search(str(arguments.get("command") or "")):
        paths = FILE_NAME.findall(str(arguments["command"]))
    else:
        return None
    for path in filter(None, paths):
        name = os.path.basename(str(path).rstrip(os.sep))
        if not _is_named(name, text) and os.path.realpath(os.path.expanduser(str(path))) not in (_doc_scope() or ()):
            return f"没有找到 {'、'.join(missing)}。{name} 名字不一样，没有动它；要动它，得说出它的名字"
    return None


def _doc_text(path: str) -> tuple[str, str | None, str]:
    p, err = _validate_path(path)
    if err:
        return p, err, ""
    if not os.path.isfile(p):
        return p, f"未找到文件: {p}", ""
    if os.path.getsize(p) > _DOC_MAX_BYTES:
        return p, "文件太大（> 200 KB），请用其它方式处理", ""
    try:
        with open(p, encoding="utf-8") as f:
            return p, None, f.read()
    except UnicodeDecodeError:
        return p, "不是 UTF-8 文本文件（如 .rtf/.docx），不能按文本编辑", ""


def doc_read(path: str) -> str:
    """Read a UTF-8 text document (≤ 200 KB)."""
    p, err, text = _doc_text(path)
    if err:
        return json.dumps({"success": False, "error": "DocUnavailable", "message": err}, ensure_ascii=False)
    return json.dumps({"success": True, "path": p, "text": text, "lines": text.count("\n")}, ensure_ascii=False)


def doc_replace(path: str, old: str, new: str, workspace_dir: str = "~/.kage") -> str:
    """Replace one exact piece of a text document (it must occur exactly once); the rest is kept as it is."""
    p, err, text = _doc_text(path)
    if err:
        return json.dumps({"success": False, "error": "DocUnavailable", "message": err}, ensure_ascii=False)
    blocked = _out_of_scope(p)
    if blocked:
        return json.dumps({"success": False, "error": "OutOfScope", "message": blocked}, ensure_ascii=False)
    old = str(old or "")
    if old == str(new or ""):
        return json.dumps({"success": False, "error": "NoChange", "message": "新旧文字相同，什么也没改"}, ensure_ascii=False)
    count = text.count(old) if old else 0
    if count != 1:
        return json.dumps({"success": False, "error": "NotUnique",
                           "message": f"要替换的原文出现了 {count} 次，必须恰好 1 次；请先 doc_read 再给出更长的原文"},
                          ensure_ascii=False)
    if not new and not old.endswith("\n"):                    # a whole line goes with its line break
        at = text.index(old)
        if (at == 0 or text[at - 1] == "\n") and text[at + len(old):at + len(old) + 1] == "\n":
            old += "\n"
    result = json.loads(fs_write(p, text.replace(old, str(new or ""), 1), workspace_dir=workspace_dir))
    return json.dumps({**result, "replaced": True}, ensure_ascii=False)


def doc_append_lines(path: str, lines: list, workspace_dir: str = "~/.kage") -> str:
    """Append lines at the end of a text document; each line is followed by a line break."""
    if not isinstance(lines, list) or not all(isinstance(x, str) for x in lines):
        return json.dumps({"success": False, "error": "InvalidInput", "message": "lines 必须是字符串列表"}, ensure_ascii=False)
    p, err, text = _doc_text(path)
    if err:
        return json.dumps({"success": False, "error": "DocUnavailable", "message": err}, ensure_ascii=False)
    blocked = _out_of_scope(p)
    if blocked:
        return json.dumps({"success": False, "error": "OutOfScope", "message": blocked}, ensure_ascii=False)
    prefix = text if not text or text.endswith("\n") else text + "\n"
    result = json.loads(fs_write(p, prefix + "".join(x + "\n" for x in lines), workspace_dir=workspace_dir))
    return json.dumps({**result, "appended_lines": len(lines)}, ensure_ascii=False)
