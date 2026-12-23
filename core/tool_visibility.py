"""Single source of truth for which tool schemas the model can see.

Why this module exists
----------------------
Tool pruning used to be a set of hardcoded name literals inlined in
``PromptBuilder._select_tool_names``. A tool that nobody remembered to add there was
silently invisible to the model on **every** route, while still being registered and
still being described to the model in prose. Two incidents:

  * ``search`` was pruned everywhere although the behaviour rule told the model to use
    it (found during the E0 review);
  * an audit of the shipped 34-tool registry found **six** tools unreachable on every
    route — including ``memory_search``, the memory-recall tool of an
    agent-memory project — because no route listed them.

The policy below makes visibility explicit and *total*:

  * each route has a baseline set, plus capability groups selected by intent keywords;
  * every registered tool must be classified; anything unclassified is **fail-open**
    (still offered to the model) so an omission can never silently remove a
    capability — and ``tests/test_tool_visibility.py`` fails while any tool stays
    unclassified, forcing a deliberate decision instead of an accident.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Route classification keywords (frozen for O(1) membership)
# ---------------------------------------------------------------------------
FILE_KEYWORDS = frozenset(
    ("文件", "目录", "文件夹", "路径", "代码", "项目", "仓库", "readme", ".py", ".ts", ".md")
)
SYSTEM_KEYWORDS = frozenset((
    "打开", "启动", "关闭", "调高", "调低", "音量", "亮度", "wifi", "蓝牙", "截图", "截屏",
    "截个图", "屏幕截图", "undo", "撤销", "太暗", "太亮", "太小声", "太大声", "太吵",
    "听不清", "看不清", "静音",
))
INFO_KEYWORDS = frozenset(
    ("天气", "新闻", "查", "搜索", "搜", "资料", "官网", "网页", "网站", "链接", "汇率", "股价", "价格", "机票")
)
WEB_KEYWORDS = frozenset(("天气", "新闻", "查", "搜索", "搜", "资料", "官网", "网页", "网站", "链接"))
OPEN_KEYWORDS = frozenset(("打开", "open", "launch"))
SYSTEM_CTRL_KEYWORDS = frozenset((
    "音量", "亮度", "wifi", "蓝牙", "静音", "截屏", "截图", "截个图", "屏幕截图", "screenshot",
))
SKILL_KEYWORDS = frozenset(("skill", "技能", "流程", "模板", "复用", "沉淀"))
REMINDER_KEYWORDS = frozenset(("提醒", "生日", "纪念日", "记得", "别忘", "截止", "deadline", "remind"))
# D0: a request about a named or open document. Only the document tools are offered (in the first app test
# the 4B model ran `open -a TextEdit /Users/yourname/...` with invented paths instead of reading the file).
DOC_FILE_PATTERN = r"[\w\-\u4e00-\u9fff]+\.(?:txt|md|markdown|csv|json|log|py|yaml|yml)(?![A-Za-z0-9_])"
# D5: requests naming a website OpenCLI covers see only the OpenCLI tools (plus CORE); the server attaches the
# site's read commands to the request.
SITE_TOOLS = frozenset({"opencli_read", "opencli_write"})
DOC_TOOLS = frozenset({"open_documents", "doc_read", "doc_replace", "doc_append_lines", "fs_search", "fs_undo_last"})
# G0 in the app: Calculator / TextEdit / read-only System Settings through accessibility, and the user's correction.
DESKTOP_KEYWORDS = frozenset((
    "textedit", "文本编辑", "系统设置", "设置里", "设置中", "文档", "打开的", "备忘", "笔记",
    "不对", "错了", "应该是",
))

# ---------------------------------------------------------------------------
# CORE: present on every route. Kept small — it is paid for on every request.
# Budget note: the prompt-resident surface should stay well under the 30-50 tool
# range where tool-selection accuracy degrades.
# ---------------------------------------------------------------------------
# Only registered in candidate-private experiment registries, not desktop defaults.
EXPERIMENT_SLOTS: frozenset[str] = frozenset({"skill_search", "skill_call"})

CORE: frozenset[str] = EXPERIMENT_SLOTS | frozenset({
    "get_time",
    "search",
    "smart_search",
    "web_fetch",
    "web_search",
    "memory_search",       # memory recall must always be reachable by the model
})

# BASE: CORE plus the tools any tool-requiring conversational turn may legitimately
# need, including the local skill reuse loop (find -> read -> save).
LOCAL_SKILL_TOOLS: frozenset[str] = frozenset({"find_skills", "skills_read", "skills_save_local"})

BASE: frozenset[str] = CORE | LOCAL_SKILL_TOOLS | frozenset({
    "exec",
    "fs_search",
    "fs_preview",
    "fs_apply",
    "fs_undo_last",
    "system_control",
})

# Tools the server registers after startup because they bind live state (not in
# create_default_registry), so the phantom-name audit must not expect them there.
SERVER_SLOTS: frozenset[str] = frozenset({"remember_date", "desktop_task", "desktop_learn", "open_documents",
                                         "opencli_read", "opencli_write"})
# Prefix of self-learned skill tools adopted with the user's consent (ToolRegistry.register_custom).
ADOPTED_PREFIX = "custom_"

# Capability groups, selected by intent keywords on top of the route baseline.
GROUPS: dict[str, frozenset[str]] = {
    "web": frozenset({"tinyfish_search", "tavily_search", "search_and_open", "fetch_content"}),
    "browse": frozenset({"open_url", "open_website", "open_app"}),
    "files": frozenset({"fs_move", "fs_rename", "fs_write", "fs_trash", "doc_read", "doc_replace", "doc_append_lines"}),
    "system": frozenset({
        "system_capabilities", "take_screenshot",
        "shortcuts_list", "shortcuts_run", "shortcuts_view",
    }),
    "skills": LOCAL_SKILL_TOOLS | frozenset({
        "skills_find_remote", "skills_list", "skills_install", "proactive_agent",
    }),
    # Registered by the server (needs the live MemoryProfile), feeds proactive reminders.
    "reminders": frozenset({"remember_date"}),
    # Registered by the server on macOS (core.computer_use.desktop_service).
    "sites": SITE_TOOLS,
    "desktop": frozenset({"open_documents", "doc_read", "doc_replace", "doc_append_lines",
                          "desktop_task", "desktop_learn"}),
}

# Command route: the action surface (system/file/browse plus search, which the old
# hardcoded set forgot, so "查一下再整理成文件" could not search at all).
CMD_BASE: frozenset[str] = (BASE | GROUPS["browse"] | GROUPS["system"]) - {"take_screenshot"}

# Info route includes recall and candidate execution slots, with a bounded surface.
# Local skill discovery/read/save requires skill intent on info queries; chat and
# command keep them resident. This limits schema cost for ordinary lookups while
# permitting reuse when requested. INFO_DEFAULT grows with CORE; tests bound it.
INFO_DEFAULT: tuple[str, ...] = tuple(sorted(CORE))
INFO_WEATHER: tuple[str, ...] = tuple(sorted(EXPERIMENT_SLOTS | {"smart_search", "web_fetch", "memory_search"}))

# Names the policy reserves for MCP aliases declared in config/mcp.json. They may not
# exist in the registry today (`_register_mcp_dynamic_aliases` does accept these names),
# so they are classified but not treated as "phantom" entries by the audit test.
ALIAS_SLOTS: frozenset[str] = frozenset({"web_search", "search_alias", "lookup"})

# Every name this policy can ever show. Used by the reachability invariant test.
CLASSIFIED: frozenset[str] = frozenset(
    set(CORE) | set(BASE) | set(CMD_BASE) | set(INFO_DEFAULT) | set(INFO_WEATHER)
    | set(ALIAS_SLOTS)
    | {name for group in GROUPS.values() for name in group}
)


@dataclass(frozen=True)
class VisibilityDecision:
    """Result of a visibility query."""

    names: tuple[str, ...]
    route: str
    unclassified: tuple[str, ...] = field(default=())

    @property
    def pruned(self) -> bool:
        return bool(self.names)


def _route_groups(route: str, text: str, groups: dict[str, frozenset[str]]) -> set[str]:
    """Capability groups activated by intent keywords for a route."""
    chosen: set[str] = set()
    is_web = any(k in text for k in WEB_KEYWORDS)
    is_open = any(k in text for k in OPEN_KEYWORDS)
    is_file = any(k in text for k in FILE_KEYWORDS)
    is_system = any(k in text for k in SYSTEM_CTRL_KEYWORDS)
    is_skill = any(k in text for k in SKILL_KEYWORDS)
    is_reminder = any(k in text for k in REMINDER_KEYWORDS)
    is_desktop = any(k in text for k in DESKTOP_KEYWORDS)

    if route == "command":
        # Commands act on the machine: browsing is always in scope; the rest is
        # keyword-driven so a plain command does not carry a screenshot/UI surface.
        chosen |= groups["browse"]
    if is_file:
        chosen |= groups["files"]
    if is_system:
        chosen |= groups["system"]
    if is_open or is_web:
        chosen |= groups["browse"]
    if is_web:
        chosen |= groups["web"]
    if is_skill:
        chosen |= groups["skills"]
    if is_reminder:
        chosen |= groups["reminders"]
    if is_desktop:
        chosen |= groups["desktop"]
    return chosen


def is_document_request(text: str) -> bool:
    import re
    text = str(text or "").lower()
    return bool(re.search(DOC_FILE_PATTERN, text)) or ("打开的" in text and ("文档" in text or "文件" in text))


def select(
    user_input: str,
    route: str,
    registered: set[str] | frozenset[str] | None = None,
) -> VisibilityDecision:
    """Decide which tool names the model may see for this request.

    ``registered`` enables the fail-open guarantee: any registered tool the policy has
    not classified is still offered (and reported in ``unclassified``) so a missing
    entry degrades coverage instead of silently deleting a capability.
    """
    text = str(user_input or "").strip().lower()
    if not text:
        return VisibilityDecision((), route or "chat")

    route = route or "chat"

    if route == "info":
        names = set(INFO_WEATHER if "天气" in text else INFO_DEFAULT)
        # The info surface is intentionally minimal, but a *specific* intent (skills,
        # files, system) must not be swallowed by a stray search keyword: "帮我搜索并
        # 安装一个技能" classifies as info yet clearly needs the skill tools. Only the
        # generic web group is withheld here, so pure lookups stay minimal.
        names |= _route_groups(route, text, GROUPS) - set(GROUPS["web"]) - set(GROUPS["browse"])
    elif route == "command":
        names = set(CMD_BASE)
        names |= _route_groups(route, text, GROUPS)
    else:
        names = set(BASE)
        names |= _route_groups(route, text, GROUPS)

    unclassified: tuple[str, ...] = ()
    if registered:
        # Self-learned skills the user adopted (core/skill_adoption.py) are always offered.
        adopted = {str(n) for n in registered if str(n).startswith(ADOPTED_PREFIX)}
        names |= adopted
        unknown = {str(n) for n in registered} - set(CLASSIFIED) - adopted
        if unknown:
            # Fail-open: never let a missing classification hide a capability.
            unclassified = tuple(sorted(unknown))
            names |= set(unclassified)

    from core.tools.opencli_tool import SITE_PATTERN
    if SITE_PATTERN.search(text) and not is_document_request(text):
        names = (names & set(CORE)) | (set(SITE_TOOLS) & (set(registered) if registered else set(SITE_TOOLS)))
        names -= {"web_fetch", "search", "smart_search", "web_search"}

    if is_document_request(text):
        names = (names & (set(CORE) | set(DOC_TOOLS))) | (set(DOC_TOOLS) & (set(registered) if registered else set(DOC_TOOLS)))
        names -= {"web_fetch", "search", "smart_search", "web_search"}

    # Weather answers inline: never hand the model a browser for it.
    if "天气" in text:
        names -= {"open_url", "open_website"}

    return VisibilityDecision(tuple(sorted(names)), route, unclassified)
