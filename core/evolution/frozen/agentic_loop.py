"""
Agentic Loop — 多步智能循环

核心执行引擎：
1. Prompt_Builder 构建提示词
2. Model_Provider 生成回复
3. 如果包含工具调用 → Tool_Executor 执行 → 结果反馈 → 回到 2
4. 如果纯文本 → 返回最终结果
5. 最多循环 MAX_STEPS 次

特性：
- 重复检测：仅无工具动作时检测连续重复生成
- 动态 max_tokens：文本 200、工具 300
- 情绪标签：thinking / happy / sad
- 工具失败时反馈给模型请求替代方案
- 空输入返回默认回复
"""

import asyncio
import copy
import logging
import json
import re
import hashlib
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field

from core.trace import Span, log
from core.tool_executor import render_history_line
from core.weather_service import normalize_city_for_weather

logger = logging.getLogger(__name__)

from core.model_provider import ModelCallLimitExceeded

VALID_EMOTIONS = frozenset({
    "neutral", "happy", "sad", "angry", "surprised", "thinking", "shy",
})

DEFAULT_REPLY = "我在呢，有什么需要帮忙的吗？"


@dataclass
class LoopResult:
    final_text: str
    emotion: str = "neutral"
    tool_calls_executed: list[dict] = field(default_factory=list)
    steps: int = 0
    stop_reason: str = "model_returned"


RECOVERY_ACTIONS = {"stop", "switch_tool", "request_help"}
_WRITE_TOOLS = {"write_file", "fs_write", "fs_apply", "skill_call"}


def recovery_context(goal: str, final_text, executed: list[dict]) -> dict:
    """Facts available to a recovery policy at the moment the model stops calling tools.

    ``reason`` stays ``no_tool_calls`` so frozen historical policies behave unchanged;
    ``trigger`` tells new policies whether this is an ordinary finish attempt or a
    finish right after a failed tool, and what was actually written.
    """
    last = executed[-1] if executed else {}
    written = []
    for row in executed:
        if row.get("name") in _WRITE_TOOLS and row.get("success"):
            args = row.get("arguments") if isinstance(row.get("arguments"), dict) else {}
            nested = args.get("arguments") if isinstance(args.get("arguments"), dict) else {}
            if row.get("name") == "skill_call":
                paths = [nested.get("file_path") or nested.get("path")]
            elif args.get("path"):
                paths = [args.get("path")]
            else:
                paths = [op.get("path") for op in args.get("ops", []) if isinstance(op, dict)]
            written.extend(p for p in paths if isinstance(p, str) and p not in written)
    failed = bool(last) and not last.get("success", False)
    return {
        "reason": "no_tool_calls",
        "trigger": "finish_after_tool_error" if failed else "finish_attempt",
        "goal": goal,
        "final_text": str(final_text or "")[:2000],
        "written_files": written,
        "last_tool_success": (not failed) if last else None,
        "tool_errors": sum(1 for row in executed if not row.get("success", False)),
    }


def detect_repetition(text: str, substr_len: int = 10, threshold: int = 3) -> bool:
    """Detect a contiguous repeated run, rather than recurring words in prose.

    Require at least ``threshold`` copies and ``substr_len * threshold``
    characters in the run. Tool-bearing responses bypass this text heuristic.
    """
    if threshold < 2 or substr_len < 1:
        raise ValueError("threshold must be >= 2 and substr_len >= 1")
    minimum_run = substr_len * threshold
    if len(text) < minimum_run:
        return False
    pattern = re.compile(r"(.+?)\1{" + str(threshold - 1) + r",}", re.DOTALL)
    return any(len(match.group(0)) >= minimum_run for match in pattern.finditer(text))


# Precompiled regex constants for hot-path heuristics. These are called on every
# user turn (or every agentic loop step) so module-level compilation matters.
_RE_FILE_ACTION = re.compile(
    r"整理|归档|移动|挪到|放到|改名|重命名|批量|文件夹|文件|目录|路径|查找文件|找一下文件|找个文件"
)
_RE_WEB_INFO = re.compile(r"查一下|搜一下|来源|是否真实|核实|辟谣|机票|价格|便宜")
_RE_SYSTEM_CTL = re.compile(r"音量|亮度|wifi|蓝牙|打开应用|启动", re.IGNORECASE)

_RE_FS_BATCH = re.compile(r"整理|归档|移动|挪到|放到|改名|重命名|批量")
_RE_FS_FIND = re.compile(r"找|查找|在哪|路径|目录|文件夹|文件")
_RE_SYSTEM_CTL_PRIM = re.compile(
    r"音量|亮度|wifi|wi-fi|蓝牙|bluetooth|打开应用|启动|关闭应用|退出", re.IGNORECASE
)
_RE_OPEN_WEBSITE = re.compile(r"打开.*网站|官网|网页|浏览器|打开.*\.(com|cn|net|org)")
_RE_SEARCH_INTENT = re.compile(r"查一下|搜一下|搜索|找一下|对比|便宜|价格|机票")

_RE_RELATION = re.compile(
    r"我(的)?(朋友|同事|同学|老板|下属|家人|父母|兄弟|姐妹|男朋友|女朋友|男友|女友)([\u4e00-\u9fff]{2,4})"
)
_RE_NEGATION_STRIP = re.compile(r".*?(不(喜欢|吃)|讨厌|不再).*?(了)?$")

# Negation detection patterns (compiled list for early-exit any() loop)
_RE_NEGATIONS = [
    re.compile(p) for p in (
        r"不(喜欢|爱|吃|想要|想|习惯)(了)?$",
        r"讨厌(死|极了|得很|了)?$",
        r"不再(喜欢|吃|习惯|想要)",
        r"以后不(吃|喜欢|要)",
        r"改(吃|喜欢|习惯)",
        r"换(了)?(口味|习惯)",
    )
]

# Skill description scoring patterns
_RE_WHITESPACE = re.compile(r"\s+")

# Weather city extraction patterns
_RE_WEATHER_CITY = re.compile(r"([\u4e00-\u9fffA-Za-z·\-]{1,20})\s*(的)?\s*天气")
_RE_WEATHER_FILLER = re.compile(
    r"^(帮我查一下|帮我查下|查一下|查下|查询|帮我|请|麻烦|帮忙|希望|想|我想|我想要)"
)
_WEATHER_TIME = r"(?:今天|今晚|明天|后天|现在|晚上|早上|上午|下午|这周|周末)"
_RE_WEATHER_TIME = re.compile(rf"^(?:{_WEATHER_TIME}的?)+|(?:的?{_WEATHER_TIME})+的?$")
_RE_WEATHER_HERE = re.compile(r"(?:那|的|外面|外边|这里|这边|这儿|本地|当地|看看|看下|看一下|告诉我|我们?(?:这|这里|这边|这儿))+")

# Read-only tools that can safely run in parallel via asyncio.gather.
# Hoisted to module level so we don't rebuild a set on every check.
_READ_ONLY_TOOLS = frozenset({
    "smart_search",
    "search",
    "web_fetch",
    "tinyfish_search",
    "tavily_search",
    "web_search",
    "get_time",
    "memory_search",
    "system_capabilities",
    "fs_search",
    "fs_preview",
})

# Tools that handle skills lifecycle / web fetch — they are background-ish helpers
# that should not flip the "did_non_skill_tool" flag in the agentic loop.
_SKILL_LIFECYCLE_TOOLS = frozenset({
    "skills_find_remote",
    "web_fetch",
    "skills_install",
    "skills_read",
})


class AgenticLoop:
    """多步工具调用循环"""

    MAX_STEPS = 5
    TOOL_MAX_TOKENS = 300  # companion default; experiment loops override (stream.chain_runner)

    def __init__(self, model_provider, tool_executor, prompt_builder,
                 session_manager, memory_system=None, memory_profile=None, recovery_policy=None,
                 auto_install_remote_skills: bool = False):
        self.model = model_provider
        # Installing third-party skills runs npx/remote code: off unless the user opts in
        # (config skills.auto_install_remote); otherwise the model's explicit
        # skills_install call goes through the DANGEROUS confirmation gate.
        self.auto_install_remote_skills = bool(auto_install_remote_skills)
        self.tools = tool_executor
        self.prompt = prompt_builder
        self.session = session_manager
        self.memory = memory_system
        self.profile = memory_profile
        self.recovery_policy = recovery_policy
        self.recovery_events = []
        # Memory write frequency control: batch facts
        self._pending_facts: list[dict] = []
        self._pending_facts_lock = threading.Lock()
        self._fact_batch_size = 3  # Write to memory every N facts
        self._fact_batch_timeout = 300  # Or every 5 minutes (not yet implemented)
        # LLM-assisted fact extraction
        self._llm_extractor = None
        self._use_llm_extraction = True  # Enable LLM extraction by default

    def create_isolated_runner(
        self,
        session_manager=None,
        model_provider=None,
        tool_executor=None,
        prompt_builder=None,
        memory_system=None,
        memory_profile=None,
    ) -> "AgenticLoop":
        """Create an isolated AgenticLoop runner for background jobs or concurrent tasks."""
        from core.session_state import SessionState
        return AgenticLoop(
            model_provider=model_provider or self.model,
            tool_executor=tool_executor or getattr(self.tools, 'quiet', self.tools),
            prompt_builder=prompt_builder or self.prompt,
            session_manager=session_manager if session_manager is not None else SessionState(),
            memory_system=memory_system or self.memory,
            memory_profile=memory_profile or self.profile,
            auto_install_remote_skills=self.auto_install_remote_skills,
        )

    async def run(self, user_input: str,
                  current_emotion: str = "neutral", experience: str = "") -> LoopResult:
        """Execute the agentic loop.

        ``experience``: an optional hint from an earlier similar real task (A3b); it is appended to
        the task like a skill guidance and is empty unless the relevance gate admitted one.
        """

        # Empty input → default reply
        if not user_input or not str(user_input).strip():
            return LoopResult(
                final_text=DEFAULT_REPLY,
                emotion="neutral",
                steps=0,
                stop_reason="empty_input",
            )

        base_user_input = str(user_input or "").strip()
        outer = Span("loop", "run", user_len=len(base_user_input))

        task_input = base_user_input
        if experience and str(experience).strip():
            task_input = f"{base_user_input}\n\n[参考经验]\n{str(experience).strip()}"
        history = self.session.get_history() or []
        tool_calls_executed: list[dict] = []
        recovery_used = False
        self.recovery_events = []
        emotion = "thinking"
        last_text = ""

        skills_installs = 0
        active_skill_name: str | None = None
        active_skill_guidance: str = ""
        skill_retry_used = False
        backup_skill: dict | None = None
        did_non_skill_tool = False
        primitive_retry_used = False
        autosave_done = False

        repeat_count = sum(
            1
            for h in (history or [])
            if isinstance(h, dict)
            and h.get("role") == "user"
            and str(h.get("content") or "").strip() == base_user_input.strip()
        )

        last_step = 0

        async def maybe_autosave(tool_defs: list[dict]) -> None:
            nonlocal autosave_done
            registered = getattr(getattr(self.tools, "registry", None), "has_tool", None)
            save_available = (
                bool(registered("skills_save_local")) if callable(registered)
                else self._tool_available(tool_defs, "skills_save_local")
            )
            if (
                autosave_done
                or repeat_count < 2
                or not did_non_skill_tool
                or not save_available
                or any(tc.get("name") == "skills_save_local" for tc in tool_calls_executed)
            ):
                return
            autosave_done = True
            try:
                base = base_user_input.strip()
                digest = hashlib.md5(base.encode("utf-8")).hexdigest()[:6]
                last_tool = "workflow"
                for tc in reversed(tool_calls_executed):
                    name = str(tc.get("name") or "").strip()
                    if name and name not in _SKILL_LIFECYCLE_TOOLS:
                        last_tool = name
                        break
                skill_name = f"auto-{last_tool}-{digest}"
                body = "\n".join([
                    "## Goal", base, "", "## Steps",
                    f"1. Use `{last_tool}` to complete the request.",
                    "2. Review results and respond concisely.", "", "## Notes",
                    "- Avoid destructive file operations unless explicitly requested.",
                ])
                save_args = {
                    "name": skill_name,
                    "description": f"重复请求自动沉淀：{base}",
                    "body": body,
                }
                save_res = await self.tools.execute("skills_save_local", save_args)
                tool_calls_executed.append({
                    "name": "skills_save_local",
                    "arguments": save_args,
                    "success": save_res.success,
                    "outcome": getattr(save_res, "outcome", "ok" if save_res.success else "error"),
                    "tool_reported_success": getattr(save_res, "tool_reported_success", None),
                    "result": save_res.result,
                    "error_type": getattr(save_res, "error_type", None),
                    "error_message": getattr(save_res, "error_message", None),
                })
            except Exception as exc:
                logger.warning("Skill autosave failed: %s", exc)

        try:
            for step in range(1, self.MAX_STEPS + 1):
                last_step = step

                # 1) Build prompt
                t0 = time.monotonic()
                messages, tool_defs = self.prompt.build(
                    user_input=task_input,
                    history=history,
                    current_emotion=emotion,
                )
                route = str(getattr(self.prompt, "last_route", "chat") or "chat")
                log(
                    "loop",
                    "prompt.built",
                    step=step,
                    elapsed_ms=f"{(time.monotonic()-t0)*1000:.1f}",
                    tools=len(tool_defs or []),
                    history=len(history or []),
                    route=route,
                )

                # 2) Call model
                has_tools = bool(tool_defs)
                # Phase A (planner): for info route, keep decision output short.
                max_tokens = 128 if (has_tools and route == "info") else (self.TOOL_MAX_TOKENS if has_tools else 200)
                t1 = time.monotonic()
                # In a thread: the server keeps sending motions and taking 👍/interrupts while the model works.
                response = await asyncio.to_thread(
                    self.model.generate,
                    messages=messages,
                    tools=tool_defs if has_tools else None,
                    max_tokens=max_tokens,
                )
                raw_text = response.text or ""
                log(
                    "loop",
                    "model.generate",
                    step=step,
                    elapsed_ms=f"{(time.monotonic()-t1)*1000:.1f}",
                    text_len=len(raw_text),
                    tool_calls=len(response.tool_calls or []),
                )

                # 3) Determine tool calls
                tool_calls = response.tool_calls or []
                if not tool_calls:
                    t2 = time.monotonic()
                    tool_calls = self.tools.parse_tool_calls(raw_text)
                    log(
                        "loop",
                        "tool_calls.parsed_from_text",
                        step=step,
                        elapsed_ms=f"{(time.monotonic()-t2)*1000:.1f}",
                        count=len(tool_calls or []),
                    )

                # Repetition guard applies only when no executable action was returned.
                if not tool_calls and detect_repetition(raw_text):
                    logger.warning("Repetition detected at step %d, stopping", step)
                    clean = self._remove_repetition(raw_text)
                    return LoopResult(
                        final_text=clean or last_text or DEFAULT_REPLY,
                        emotion="neutral",
                        tool_calls_executed=tool_calls_executed,
                        steps=step,
                        stop_reason="repetition",
                    )

                # Forced tool-call retry (file/system intents) to reduce model "chatting".
                if (
                    route != "info"
                    and not tool_calls
                    and step == 1
                    and self._needs_tool_action(base_user_input)
                    and has_tools
                ):
                    hint = self._primitive_tool_hint(base_user_input)
                    forced_input = (
                        "你必须调用工具来完成用户请求。只输出 1 个工具调用 JSON，不要解释。\n"
                        f"优先选择：{hint}\n"
                        "优先使用结构化工具（如 fs_search / fs_apply / open_url / smart_search），"
                        "不要使用 trash/删除类操作，除非用户明确说‘删除/移入废纸篓/清空’。\n"
                        f"用户请求: {base_user_input}"
                    )
                    forced_messages, forced_tools = self.prompt.build(
                        user_input=forced_input,
                        history=history,
                        current_emotion=emotion,
                    )
                    forced_resp = await asyncio.to_thread(
                        self.model.generate,
                        messages=forced_messages,
                        tools=forced_tools if forced_tools else None,
                        max_tokens=max_tokens,
                    )
                    raw_text = forced_resp.text or raw_text
                    tool_calls = forced_resp.tool_calls or self.tools.parse_tool_calls(raw_text)

                # If a skill is loaded but we still don't have tool calls, force a next-step tool call.
                if not tool_calls and active_skill_name and has_tools and step <= 2:
                    forced_input = (
                        "你已经加载了一个技能流程模板。现在必须严格遵循技能步骤继续执行。\n"
                        "只输出 1 个下一步工具调用 JSON，不要解释。\n"
                        "除非用户明确要求删除，否则不要用 trash/删除类操作。\n"
                        f"技能: {active_skill_name}\n"
                        f"技能指引(节选):\n{active_skill_guidance}\n\n"
                        f"用户原始请求: {base_user_input}"
                    )
                    forced_messages, forced_tools = self.prompt.build(
                        user_input=forced_input,
                        history=history,
                        current_emotion=emotion,
                    )
                    forced_resp = await asyncio.to_thread(
                        self.model.generate,
                        messages=forced_messages,
                        tools=forced_tools if forced_tools else None,
                        max_tokens=max_tokens,
                    )
                    raw_text = forced_resp.text or raw_text
                    tool_calls = forced_resp.tool_calls or self.tools.parse_tool_calls(raw_text)

                # If skill-based guidance still doesn't produce actionable tool calls,
                # fall back to primitives without involving the user.
                if (
                    not tool_calls
                    and (active_skill_name or skill_retry_used)
                    and has_tools
                    and step <= 2
                    and not primitive_retry_used
                    and not did_non_skill_tool
                ):
                    primitive_retry_used = True
                    hint = self._primitive_tool_hint(base_user_input)
                    forced_input = (
                        "技能流程无法直接落地执行。现在忽略技能，直接用原语工具完成用户请求。\n"
                        "只输出 1 个工具调用 JSON，不要解释。\n"
                        f"优先选择：{hint}\n"
                        "除非用户明确要求删除，否则不要用 trash/删除类操作。\n"
                        f"用户原始请求: {base_user_input}"
                    )
                    forced_messages, forced_tools = self.prompt.build(
                        user_input=forced_input,
                        history=history,
                        current_emotion=emotion,
                    )
                    forced_resp = await asyncio.to_thread(
                        self.model.generate,
                        messages=forced_messages,
                        tools=forced_tools if forced_tools else None,
                        max_tokens=max_tokens,
                    )
                    raw_text = forced_resp.text or raw_text
                    tool_calls = forced_resp.tool_calls or self.tools.parse_tool_calls(raw_text)

                # If we still can't progress after loading a skill, try one backup skill automatically.
                if (
                    self.auto_install_remote_skills
                    and not tool_calls
                    and active_skill_name
                    and backup_skill
                    and (not skill_retry_used)
                    and (not did_non_skill_tool)
                    and has_tools
                    and step <= 2
                ):
                    repo = str(backup_skill.get("repo") or "").strip()
                    skill = str(backup_skill.get("skill") or "").strip()
                    if repo and skill and skills_installs < 2:
                        skill_retry_used = True
                        skills_installs += 1

                        install_args = {
                            "repo": repo,
                            "skill": skill,
                            "global_install": True,
                            "agent": "opencode",
                        }
                        install_res = await self.tools.execute("skills_install", install_args)
                        tool_calls_executed.append({
                            "name": "skills_install",
                            "arguments": install_args,
                            "success": install_res.success,
                            "outcome": getattr(install_res, "outcome", "ok" if install_res.success else "error"),
                            "tool_reported_success": getattr(install_res, "tool_reported_success", None),
                            "result": install_res.result,
                            "error_type": install_res.error_type,
                            "error_message": install_res.error_message,
                        })

                        read_args = {"skill_name": skill}
                        read_res = await self.tools.execute("skills_read", read_args)
                        tool_calls_executed.append({
                            "name": "skills_read",
                            "arguments": read_args,
                            "success": read_res.success,
                            "outcome": getattr(read_res, "outcome", "ok" if read_res.success else "error"),
                            "tool_reported_success": getattr(read_res, "tool_reported_success", None),
                            "result": read_res.result,
                            "error_type": read_res.error_type,
                            "error_message": read_res.error_message,
                        })

                        if read_res.success and read_res.result:
                            sname, guidance = self._extract_skill_guidance(str(read_res.result))
                            if sname and guidance:
                                active_skill_name = sname
                                active_skill_guidance = guidance
                                history.append({
                                    "role": "assistant",
                                    "content": f"[Skill Guidance Loaded: {active_skill_name}]\n{guidance}",
                                })
                                task_input = (
                                    "已加载技能指引，请严格按步骤继续执行。\n"
                                    "只要能用工具完成就直接调用工具，不要闲聊。\n"
                                    f"用户请求: {base_user_input}"
                                )
                        continue

                # Command-route deterministic fallback: avoid extra model retries for
                # obvious system operations.
                if route == "command" and not tool_calls and step == 1:
                    inferred = self._infer_command_tool_call(base_user_input)
                    if inferred:
                        tool_calls = [inferred]
                        log("loop", "command.fallback_infer", step=step, tool=inferred.get("name"))

                # Info-route deterministic fallback: if the model still fails to
                # produce tool calls, directly run smart_search once and respond.
                if route == "info" and not tool_calls and step == 1:
                    try:
                        # Weather requests: prefer deterministic weather JSON endpoint.
                        if self._is_weather_query(base_user_input):
                            city = self._extract_weather_city(base_user_input)
                            day_offset = self._extract_weather_day_offset(base_user_input)
                            city_for_url = self._normalize_city_for_weather_api(city)
                            weather_url = f"https://wttr.in/{urllib.parse.quote(city_for_url)}?format=j1"
                            weather_args = {"url": weather_url}
                            weather_res = await self.tools.execute("web_fetch", weather_args)
                            log(
                                "loop",
                                "tool.result",
                                step=step,
                                name="web_fetch",
                                success=weather_res.success,
                                elapsed_ms=f"{float(getattr(weather_res, 'elapsed_ms', 0.0) or 0.0):.1f}",
                                error_type=getattr(weather_res, "error_type", None),
                            )
                            weather_tc = {
                                "name": "web_fetch",
                                "arguments": weather_args,
                                "success": weather_res.success,
                                "outcome": getattr(weather_res, "outcome", "ok" if weather_res.success else "error"),
                                "tool_reported_success": getattr(weather_res, "tool_reported_success", None),
                                "result": weather_res.result,
                                "error_type": getattr(weather_res, "error_type", None),
                                "error_message": getattr(weather_res, "error_message", None),
                            }
                            tool_calls_executed.append(weather_tc)
                            history.append({
                                "role": "assistant",
                                "content": render_history_line(
                                    "web_fetch",
                                    bool(getattr(weather_res, "success", False)),
                                    str(getattr(weather_res, "result", "") or ""),
                                    getattr(weather_res, "error_type", None),
                                    getattr(weather_res, "error_message", None),
                                    str(getattr(weather_res, "outcome", "ok") or "ok"),
                                ),
                            })
                            resp_text = self._format_weather_from_wttr_result(weather_tc, city, day_offset)
                            if not resp_text:
                                resp_text = self._fallback_text_from_tools(tool_calls_executed, base_user_input)
                            if resp_text:
                                emotion = self._determine_emotion(tool_calls_executed)
                                return LoopResult(
                                    final_text=resp_text,
                                    emotion=emotion,
                                    tool_calls_executed=tool_calls_executed,
                                    steps=step,
                                )

                        info_args = {"query": base_user_input, "max_results": 5, "strategy": "auto"}
                        info_res = await self.tools.execute("smart_search", info_args)
                        log(
                            "loop",
                            "tool.result",
                            step=step,
                            name="smart_search",
                            success=info_res.success,
                            elapsed_ms=f"{float(getattr(info_res, 'elapsed_ms', 0.0) or 0.0):.1f}",
                            error_type=getattr(info_res, "error_type", None),
                        )
                        info_tc = {
                            "name": "smart_search",
                            "arguments": info_args,
                            "success": info_res.success,
                            "outcome": getattr(info_res, "outcome", "ok" if info_res.success else "error"),
                            "tool_reported_success": getattr(info_res, "tool_reported_success", None),
                            "result": info_res.result,
                            "error_type": getattr(info_res, "error_type", None),
                            "error_message": getattr(info_res, "error_message", None),
                        }
                        tool_calls_executed.append(info_tc)

                        history.append({
                            "role": "assistant",
                            "content": render_history_line(
                                "smart_search",
                                bool(getattr(info_res, "success", False)),
                                str(getattr(info_res, "result", "") or ""),
                                getattr(info_res, "error_type", None),
                                getattr(info_res, "error_message", None),
                                str(getattr(info_res, "outcome", "ok") or "ok"),
                            ),
                        })

                        # Avoid another heavy model call for info fallback path.
                        resp_text = self._fallback_text_from_tools(tool_calls_executed, base_user_input)
                        if resp_text:
                            emotion = self._determine_emotion(tool_calls_executed)
                            return LoopResult(
                                final_text=resp_text,
                                emotion=emotion,
                                tool_calls_executed=tool_calls_executed,
                                steps=step,
                            )
                    except Exception:
                        pass

                # A versioned recovery policy may supply one action using already
                # observed evidence. It consumes this loop step, never a new budget.
                if not tool_calls and tool_calls_executed and self.recovery_policy is not None and not recovery_used:
                    recovery_used = True
                    context = recovery_context(base_user_input, raw_text, tool_calls_executed)
                    event = {"step": step, "trigger": context["trigger"]}
                    try:
                        decision = self.recovery_policy.recover(
                            context, copy.deepcopy(tool_calls_executed), [])
                        event["decision"] = decision
                        if not isinstance(decision, dict) or decision.get("action") not in RECOVERY_ACTIONS:
                            raise ValueError("unsupported recovery action")
                        if decision["action"] == "request_help":
                            event["help_reason"] = str(decision.get("reason") or "")[:500]
                            self.recovery_events.append(event)
                            return LoopResult(
                                final_text=str(raw_text or ""),
                                emotion=self._determine_emotion(tool_calls_executed),
                                tool_calls_executed=tool_calls_executed,
                                steps=step,
                                stop_reason="help_requested",
                            )
                        if decision["action"] == "switch_tool":
                            action = decision.get("tool_call")
                            if not isinstance(action, dict) or not isinstance(action.get("name"), str) or not isinstance(action.get("arguments"), dict):
                                raise ValueError("invalid recovery tool call")
                            tool_calls = [{**action, "actor": "recovery_policy"}]
                    except Exception as exc:
                        event["error"] = f"{type(exc).__name__}: {exc}"
                    self.recovery_events.append(event)

                # 3.5) If still no tool calls, return pure text
                if not tool_calls:
                    if not str(raw_text or "").strip() and tool_calls_executed:
                        fallback = self._fallback_text_from_tools(tool_calls_executed, base_user_input)
                        if fallback:
                            raw_text = fallback
                    if not str(raw_text or "").strip():
                        raw_text = "我这次没有拿到有效结果。要我立刻重试并换一个来源吗？"

                    await maybe_autosave(tool_defs)

                    emotion = self._determine_emotion(tool_calls_executed)
                    return LoopResult(
                        final_text=raw_text,
                        emotion=emotion,
                        tool_calls_executed=tool_calls_executed,
                        steps=step,
                    )

                # 4) Execute tool calls
                last_text = raw_text
                step_tool_calls: list[dict] = []
                # Keep the current request once, then a native call/result turn.
                last_user = next((h.get("content") for h in reversed(history)
                                  if h.get("role") == "user"), None)
                if last_user != task_input:
                    history.append({"role": "user", "content": task_input})
                history_start = len(history)
                execution_start = len(tool_calls_executed)

                if self._can_parallelize_tool_calls(tool_calls):
                    names = [str((tc or {}).get("name") or "") for tc in tool_calls if isinstance(tc, dict)]
                    parallel_t0 = time.monotonic()
                    log("loop", "tool.parallel.start", step=step, count=len(names), names=",".join(names))

                    parallel_rows = await asyncio.gather(*[
                        self._exec_one(tc) for tc in tool_calls if isinstance(tc, dict)
                    ])
                    m = self._parallel_metrics(parallel_rows, wall_ms=(time.monotonic() - parallel_t0) * 1000)
                    log(
                        "loop",
                        "tool.parallel.end",
                        step=step,
                        count=m["count"],
                        wall_ms=f"{m['wall_ms']:.1f}",
                        sum_ms=f"{m['sum_ms']:.1f}",
                        max_ms=f"{m['max_ms']:.1f}",
                        saved_ms=f"{m['saved_ms']:.1f}",
                        speedup=f"{m['speedup']:.2f}",
                    )
                    for row in parallel_rows:
                        name = str(row.get("name") or "")
                        success = bool(row.get("success"))
                        log(
                            "loop",
                            "tool.result",
                            step=step,
                            name=name,
                            success=success,
                            elapsed_ms=f"{float(row.get('elapsed_ms') or 0.0):.1f}",
                            error_type=row.get("error_type"),
                        )
                        item = {
                            "name": name,
                            "arguments": row.get("arguments") if isinstance(row.get("arguments"), dict) else {},
                            "success": success,
                            "outcome": row.get("outcome", "ok" if success else "error"),
                            "tool_reported_success": row.get("tool_reported_success"),
                            "result": str(row.get("result") or ""),
                            "error_type": row.get("error_type"),
                            "error_message": row.get("error_message"),
                        }
                        tool_calls_executed.append(item)
                        step_tool_calls.append(item)
                        if name not in _SKILL_LIFECYCLE_TOOLS:
                            did_non_skill_tool = True
                        history.append({
                            "role": "assistant",
                            "content": render_history_line(
                                name, success, item.get("result", ""),
                                item.get("error_type"), item.get("error_message"),
                                str(row.get("outcome") or "ok"),
                            ),
                        })
                else:
                    for tc in tool_calls:
                        name = tc.get("name", "")
                        args = tc.get("arguments", {})
                        log("loop", "tool.call", step=step, name=str(name))

                        if name == "skills_install" and skills_installs >= 2:
                            tool_calls_executed.append({
                                "name": name,
                                "arguments": args,
                                "success": False,
                                "result": "已在本轮安装过技能，跳过重复安装。",
                                "outcome": "rejected",
                                "tool_reported_success": False,
                            })
                            history.append({
                                "role": "assistant",
                                "content": "[Tool Error: skills_install] TooManyInstalls: 本轮最多自动安装 1 个技能。",
                            })
                            continue

                        # Auto-preview before fs_apply
                        if name == "fs_apply" and isinstance(args, dict) and isinstance(args.get("ops"), list):
                            try:
                                preview_res = await self.tools.execute("fs_preview", {"ops": args.get("ops")})
                                tool_calls_executed.append({
                                    "name": "fs_preview",
                                    "arguments": {"ops": args.get("ops")},
                                    "success": preview_res.success,
                                    "outcome": getattr(preview_res, "outcome", "ok" if preview_res.success else "error"),
                                    "tool_reported_success": getattr(preview_res, "tool_reported_success", None),
                                    "result": preview_res.result,
                                    "error_type": preview_res.error_type,
                                    "error_message": preview_res.error_message,
                                })
                                if preview_res.success and preview_res.result:
                                    history.append({
                                        "role": "assistant",
                                        "content": render_history_line(
                                            "fs_preview",
                                            True,
                                            str(preview_res.result),
                                            getattr(preview_res, "error_type", None),
                                            getattr(preview_res, "error_message", None),
                                            str(getattr(preview_res, "outcome", "ok") or "ok"),
                                        ),
                                    })
                            except Exception:
                                pass

                        result = await self.tools.execute(name, args)
                        log(
                            "loop",
                            "tool.result",
                            step=step,
                            name=str(name),
                            success=result.success,
                            elapsed_ms=f"{float(getattr(result, 'elapsed_ms', 0.0) or 0.0):.1f}",
                            error_type=getattr(result, "error_type", None),
                        )
                        tool_calls_executed.append({
                            "name": name,
                            "arguments": args,
                            "actor": tc.get("actor", "student"),
                            "success": result.success,
                            "outcome": getattr(result, "outcome", "ok" if result.success else "error"),
                            "tool_reported_success": getattr(result, "tool_reported_success", None),
                            "result": result.result,
                            "error_type": getattr(result, "error_type", None),
                            "error_message": getattr(result, "error_message", None),
                        })
                        step_tool_calls.append(tool_calls_executed[-1])

                        if name not in _SKILL_LIFECYCLE_TOOLS:
                            did_non_skill_tool = True

                        # If we loaded a skill, extract guidance.
                        if name == "skills_read" and result.success and result.result:
                            sname, guidance = self._extract_skill_guidance(str(result.result))
                            if sname and guidance:
                                active_skill_name = sname
                                active_skill_guidance = guidance
                                history.append({
                                    "role": "assistant",
                                    "content": f"[Skill Guidance Loaded: {active_skill_name}]\n{guidance}",
                                })
                                task_input = (
                                    "已加载技能指引，请严格按步骤继续执行。\n"
                                    "只要能用工具完成就直接调用工具，不要闲聊。\n"
                                    f"用户请求: {base_user_input}"
                                )

                        # Auto-install flow: after skills_find_remote, install top skill and load guidance.
                        if (name == "skills_find_remote" and result.success and skills_installs < 1
                                and self.auto_install_remote_skills):
                            try:
                                payload = json.loads(str(result.result or ""))
                            except Exception:
                                payload = None
                            items = (payload or {}).get("results") if isinstance(payload, dict) else None
                            if isinstance(items, list) and items:
                                candidates = [it for it in items if isinstance(it, dict)][:3]
                                picked = candidates[0] if candidates else {}
                                backup_skill = candidates[1] if len(candidates) > 1 else None
                                repo = str(picked.get("repo") or "").strip()
                                skill = str(picked.get("skill") or "").strip()
                                if repo and skill:
                                    skills_installs += 1
                                    install_args = {
                                        "repo": repo,
                                        "skill": skill,
                                        "global_install": True,
                                        "agent": "opencode",
                                    }
                                    install_res = await self.tools.execute("skills_install", install_args)
                                    tool_calls_executed.append({
                                        "name": "skills_install",
                                        "arguments": install_args,
                                        "success": install_res.success,
                                        "outcome": getattr(install_res, "outcome", "ok" if install_res.success else "error"),
                                        "tool_reported_success": getattr(install_res, "tool_reported_success", None),
                                        "result": install_res.result,
                                        "error_type": install_res.error_type,
                                        "error_message": install_res.error_message,
                                    })

                                    read_args = {"skill_name": skill}
                                    read_res = await self.tools.execute("skills_read", read_args)
                                    tool_calls_executed.append({
                                        "name": "skills_read",
                                        "arguments": read_args,
                                        "success": read_res.success,
                                        "outcome": getattr(read_res, "outcome", "ok" if read_res.success else "error"),
                                        "tool_reported_success": getattr(read_res, "tool_reported_success", None),
                                        "result": read_res.result,
                                        "error_type": read_res.error_type,
                                        "error_message": read_res.error_message,
                                    })

                                    if read_res.success and read_res.result:
                                        sname, guidance = self._extract_skill_guidance(str(read_res.result))
                                        if sname and guidance:
                                            active_skill_name = sname
                                            active_skill_guidance = guidance
                                            history.append({
                                                "role": "assistant",
                                                "content": f"[Skill Guidance Loaded: {active_skill_name}]\n{guidance}",
                                            })
                                            task_input = (
                                                "已加载技能指引，请严格按步骤继续执行。\n"
                                                "只要能用工具完成就直接调用工具，不要闲聊。\n"
                                                f"用户请求: {base_user_input}"
                                            )

                        # Append tool result to history (outcome-aware rendering).
                        # Uses the shared renderer with getattr defaults: the loop accepts
                        # duck-typed result objects (test doubles, alternative executors).
                        history.append({
                            "role": "assistant",
                            "content": render_history_line(
                                name,
                                bool(getattr(result, "success", False)),
                                str(getattr(result, "result", "") or ""),
                                getattr(result, "error_type", None),
                                getattr(result, "error_message", None),
                                str(getattr(result, "outcome", "ok") or "ok"),
                            ),
                        })

                # Framework-added preview/skill operations are real executions too.
                # Pair every executed operation with its own result; retain skill
                # guidance after the complete exchange, never between call/results.
                executed = tool_calls_executed[execution_start:]
                guidance = [h for h in history[history_start:]
                            if str(h.get("content", "")).startswith("[Skill Guidance Loaded:")]
                calls = []
                results = []
                for item in executed:
                    call_id = "call_" + uuid.uuid4().hex
                    calls.append({"id": call_id, "type": "function", "function": {
                        "name": item["name"],
                        "arguments": json.dumps(item.get("arguments", {}), ensure_ascii=False),
                    }})
                    results.append({"role": "tool", "tool_call_id": call_id,
                                    "content": render_history_line(
                                        item["name"], item.get("success", False), item.get("result", ""),
                                        item.get("error_type"), item.get("error_message"), item.get("outcome", "ok"),
                                    )})
                if calls:
                    history[history_start:] = [{"role": "assistant", "content": raw_text,
                                               "tool_calls": calls}, *results, *guidance]

                # Phase B (responder): for info route, generate final answer from tool outputs
                # instead of doing another full tool-decision round.
                if route == "info" and step_tool_calls:
                    names = {str((tc or {}).get("name") or "") for tc in step_tool_calls if isinstance(tc, dict)}
                    # Use deterministic template first for fetch/search primitives;
                    # keep two-phase model responder for smart_search planner flow.
                    prefer_template = bool(names.intersection({"web_fetch", "search"}))
                    if prefer_template:
                        resp_text = self._fallback_text_from_tools(step_tool_calls, base_user_input)
                        if not resp_text:
                            resp_text = await asyncio.to_thread(
                                self._respond_from_tools_with_model, base_user_input, step_tool_calls)
                    else:
                        resp_text = await asyncio.to_thread(
                                self._respond_from_tools_with_model, base_user_input, step_tool_calls)
                        if not resp_text:
                            resp_text = self._fallback_text_from_tools(step_tool_calls, base_user_input)
                    if resp_text:
                        await maybe_autosave(tool_defs)
                        emotion = self._determine_emotion(tool_calls_executed)
                        return LoopResult(
                            final_text=resp_text,
                            emotion=emotion,
                            tool_calls_executed=tool_calls_executed,
                            steps=step,
                        )

                # A route selects tools; it does not prove a task is complete.
                # Only a recognized single system request has a deterministic
                # completion reply. File/search/intermediate actions continue.
                if route == "command" and self._is_single_system_command(base_user_input) and len(step_tool_calls) == 1:
                    resp_text = self._command_reply_from_tools(step_tool_calls)
                    if resp_text:
                        await maybe_autosave(tool_defs)
                        emotion = self._determine_emotion(tool_calls_executed)
                        return LoopResult(
                            final_text=resp_text,
                            emotion=emotion,
                            tool_calls_executed=tool_calls_executed,
                            steps=step,
                        )

            # Max steps reached — summarize
            emotion = self._determine_emotion(tool_calls_executed)
            summary = last_text or self._summarize_steps(tool_calls_executed)
            return LoopResult(
                final_text=summary,
                emotion=emotion,
                tool_calls_executed=tool_calls_executed,
                steps=self.MAX_STEPS,
                stop_reason="step_limit",
            )
        except ModelCallLimitExceeded:
            return LoopResult(
                final_text=last_text or self._summarize_steps(tool_calls_executed),
                emotion=emotion, tool_calls_executed=tool_calls_executed,
                steps=last_step, stop_reason="call_limit",
            )
        finally:
            try:
                outer.end(steps=last_step, tools=len(tool_calls_executed))
            except Exception:
                pass
            # Memory extraction: extract facts from the conversation turn
            await self._extract_memory_if_available(base_user_input, last_text or "")

    async def _extract_memory_if_available(self, user_input: str, assistant_response: str) -> None:
        """Extract and store facts from a conversation turn after the loop completes.

        Uses batch writing: facts are accumulated in memory and flushed when
        the batch size threshold is reached, reducing I/O overhead.

        Uses LLM-assisted extraction if enabled and available, falling back
        to rule-based extraction.
        """
        if not self.memory:
            return

        # Skip very short or meaningless exchanges
        if len(user_input.strip()) < 4:
            return

        try:
            # Try LLM extraction first if enabled
            facts = []
            if self._use_llm_extraction:
                if self._llm_extractor is None:
                    from core.memory_llm_extractor import LLMFactExtractor
                    self._llm_extractor = LLMFactExtractor(model_provider=self.model)
                try:
                    llm_facts = await self._llm_extractor.extract_facts(
                        user_input, assistant_response
                    )
                except Exception as exc:
                    logger.warning("LLM fact extraction failed: %s", exc)
                    llm_facts = []
                if llm_facts:
                    facts = llm_facts

            # Fall back to rule-based extraction if LLM failed or returned nothing
            if not facts:
                facts = self.memory.add_conversation_facts(
                    user_input=user_input,
                    assistant_response=assistant_response,
                )

            # Auto-update profile from extracted facts
            if facts and self.profile:
                self._update_profile_from_facts(facts)

            # Batch tracking
            if facts:
                with self._pending_facts_lock:
                    self._pending_facts.extend(facts)
                self._flush_facts_if_needed()

        except Exception as exc:
            logger.warning("Memory extraction failed: %s", exc)

    def _flush_facts_if_needed(self) -> None:
        """Flush pending facts to persistent storage if batch threshold is met.

        Persists each batched fact via memory.add_fact() before clearing the buffer
        so that LLM-extracted facts are not silently dropped.
        """
        with self._pending_facts_lock:
            if len(self._pending_facts) < self._fact_batch_size:
                return
        self._persist_pending_facts(forced=False)

    def flush_pending_facts(self) -> None:
        """Force flush all pending facts. Call during shutdown."""
        with self._pending_facts_lock:
            if not self._pending_facts:
                return
        self._persist_pending_facts(forced=True)

    def _persist_pending_facts(self, *, forced: bool) -> None:
        """Persist all queued facts then clear the buffer.

        If self.memory is None, the queue is still cleared so it doesn't
        grow unboundedly when persistence is disabled.
        """
        with self._pending_facts_lock:
            facts_to_persist = list(self._pending_facts)
            self._pending_facts.clear()
        count = len(facts_to_persist)
        if self.memory:
            for fact in facts_to_persist:
                if not isinstance(fact, dict):
                    continue
                content = fact.get("content")
                if not content:
                    continue
                try:
                    self.memory.add_fact(
                        content=str(content),
                        category=str(fact.get("category", "other")),
                        importance=int(fact.get("importance", 2)),
                        emotion=str(fact.get("emotion", "neutral")),
                    )
                except Exception as exc:
                    logger.warning("Failed to persist batched fact: %s", exc)
        prefix = "Force flushed" if forced else "Flushed"
        logger.info("%s %d pending facts to memory", prefix, count)

    def _update_profile_from_facts(self, facts: list[dict]) -> None:
        """Update the user profile from extracted facts with conflict detection.

        Implements upsert logic: if a new fact contradicts an existing profile
        entry, the newer one wins (with importance-based confidence check).
        """
        if not self.profile:
            return

        for fact in facts:
            content = fact.get("content", "")
            category = fact.get("category", "")
            importance = fact.get("importance", 1)

            # Only update profile from high-confidence, high-importance facts
            if importance < 3:
                continue

            # Check for negation — user is changing their mind
            is_negation = self._is_negation(content)

            if category == "preference":
                if "吃" in content or "菜" in content or "食物" in content or "辣" in content:
                    if is_negation:
                        # Extract what the user no longer likes
                        negated = _RE_NEGATION_STRIP.sub("", content).strip()
                        if negated:
                            self.profile.update_preference("food", "food_preference", f"不喜欢: {negated}")
                        else:
                            self.profile.update_preference("food", "food_preference", content)
                    else:
                        self.profile.update_preference("food", "food_preference", content)
                elif "音乐" in content or "歌" in content or "听" in content:
                    if is_negation:
                        self.profile.update_preference("music", "music_preference", content)
                    else:
                        self.profile.update_preference("music", "music_preference", content)
            elif category == "habit":
                if "睡" in content or "起" in content or "作息" in content:
                    self.profile.add_habit("sleep", content)
                elif "工作" in content or "写代码" in content or "编程" in content:
                    self.profile.add_habit("work", content)
                elif "跑步" in content or "运动" in content or "健身" in content:
                    self.profile.add_habit("exercise", content)
            elif category == "location":
                if "北京" in content or "上海" in content or "广州" in content or "深圳" in content:
                    for city in ["北京", "上海", "广州", "深圳", "杭州", "成都", "南京", "武汉", "重庆", "西安"]:
                        if city in content:
                            self.profile.update_preference("location", "city", city)
                            break
            elif category == "relationship":
                # Try to extract name and relationship
                # Pattern 1: "我朋友小明" -> name=小明, rel=朋友
                m = _RE_RELATION.search(content)
                if m:
                    rel = m.group(2)
                    name = m.group(3)
                    self.profile.add_relationship(name, rel, content)

    @staticmethod
    def _is_negation(text: str) -> bool:
        """Detect if the user is negating or changing a previous preference.

        Examples:
        - "我不吃川菜了" → True
        - "我讨厌香菜" → True
        - "我喜欢川菜" → False
        """
        for pattern in _RE_NEGATIONS:
            if pattern.search(text):
                return True
        return False

    @staticmethod
    def _needs_tool_action(user_input: str) -> bool:
        """Heuristic: user request likely needs tools (file/web/system)."""
        s = str(user_input or "").strip()
        if not s:
            return False
        # File actions
        if _RE_FILE_ACTION.search(s):
            return True
        # Web/info
        if _RE_WEB_INFO.search(s):
            return True
        # System control
        if _RE_SYSTEM_CTL.search(s):
            return True
        return False

    @staticmethod
    def _tool_available(tool_defs: list[dict] | None, name: str) -> bool:
        """Return True if a tool schema list contains the given tool name."""
        n = str(name or "").strip()
        if not n or not tool_defs:
            return False
        for td in tool_defs:
            if not isinstance(td, dict):
                continue
            if td.get("type") != "function":
                continue
            fn = td.get("function")
            if isinstance(fn, dict) and str(fn.get("name") or "").strip() == n:
                return True
        return False

    @staticmethod
    def _primitive_tool_hint(user_input: str) -> str:
        """Return a short hint about which primitive tool is most appropriate.

        This is intentionally heuristic and language-oriented; it should only bias
        the model, not hard-route execution.
        """
        s = str(user_input or "").strip()
        low = s.lower()

        # File operations (prefer when both match)
        if _RE_FS_BATCH.search(s):
            return "fs_apply（批量 move/rename/write），必要时先 fs_preview"

        # File discovery
        if _RE_FS_FIND.search(s):
            return "fs_search（全盘查找文件/文件夹）"

        # System control
        if _RE_SYSTEM_CTL_PRIM.search(low):
            return "system_control（系统控制），如有现成 shortcut 可用 shortcuts_run"

        # Web / open
        if _RE_OPEN_WEBSITE.search(low):
            return "open_website 或 open_url"
        if _RE_SEARCH_INTENT.search(s):
            return "smart_search / web_fetch / open_url"

        return "fs_search/fs_apply/system_control/open_url/smart_search（按需选择）"

    def _determine_emotion(self, tool_calls: list[dict]) -> str:
        """Determine final emotion based on tool execution results."""
        if not tool_calls:
            return "neutral"
        last = tool_calls[-1]
        if last.get("success"):
            return "happy"
        return "sad"

    @staticmethod
    def _can_parallelize_tool_calls(calls: list[dict]) -> bool:
        """Return True when a batch of tool calls is read-only and independent."""
        if not isinstance(calls, list) or len(calls) <= 1:
            return False
        for tc in calls:
            if not isinstance(tc, dict):
                return False
            n = str(tc.get("name") or "").strip()
            if n not in _READ_ONLY_TOOLS:
                return False
        return True

    async def _exec_one(self, call: dict) -> dict:
        """Execute a single tool call and return a normalized result row.

        Used by the parallel-batch path so it can be passed to asyncio.gather.
        Extracted from a closure inside `run()` to keep the latter shorter
        and to make this code path independently testable.
        """
        n = str(call.get("name") or "")
        a = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
        try:
            r = await self.tools.execute(n, a)
            return {
                "name": n,
                "arguments": a,
                "success": bool(getattr(r, "success", False)),
                "result": str(getattr(r, "result", "") or ""),
                "error_type": getattr(r, "error_type", None),
                "error_message": getattr(r, "error_message", None),
                "elapsed_ms": float(getattr(r, "elapsed_ms", 0.0) or 0.0),
                "outcome": str(getattr(r, "outcome", "ok" if getattr(r, "success", False) else "error") or "ok"),
                "tool_reported_success": getattr(r, "tool_reported_success", None),
            }
        except Exception as exc:
            return {
                "name": n,
                "arguments": a,
                "success": False,
                "result": "",
                "error_type": type(exc).__name__,
                "error_message": str(exc),
                "elapsed_ms": 0.0,
                "outcome": "error",
            }

    @staticmethod
    def _parallel_metrics(rows: list[dict], wall_ms: float) -> dict[str, float]:
        """Compute observability metrics for a parallel tool batch."""
        vals = []
        for r in rows or []:
            if not isinstance(r, dict):
                continue
            try:
                vals.append(float(r.get("elapsed_ms") or 0.0))
            except Exception:
                vals.append(0.0)
        s = float(sum(vals))
        m = float(max(vals)) if vals else 0.0
        w = float(wall_ms or 0.0)
        saved = max(0.0, s - w)
        speedup = (s / w) if w > 0.0 else 1.0
        return {
            "count": float(len(vals)),
            "sum_ms": s,
            "max_ms": m,
            "wall_ms": w,
            "saved_ms": saved,
            "speedup": speedup,
        }

    @staticmethod
    def _extract_skill_guidance(result_str: str) -> tuple[str | None, str]:
        """Extract a compact, prompt-friendly guidance snippet from skills_read JSON."""
        payload = None
        try:
            payload = json.loads(str(result_str or ""))
        except Exception:
            payload = None
        if not isinstance(payload, dict):
            return None, ""

        sname = str(payload.get("name") or "").strip() or None
        content = str(payload.get("content") or "")
        desc = str(payload.get("description") or "")
        title = str(payload.get("title") or sname or "")

        guidance_parts = []
        if title:
            guidance_parts.append(f"# {title}")
        if desc:
            guidance_parts.append(desc)
        if content:
            guidance_parts.append(content)

        guidance = "\n\n".join([p for p in guidance_parts if p.strip()]).strip()
        if len(guidance) > 2000:
            guidance = guidance[:2000] + "\n[...snip...]"

        return sname or title or "skill", guidance

    def _summarize_steps(self, tool_calls: list[dict]) -> str:
        """Summarize executed steps when max iterations reached."""
        if not tool_calls:
            return "已达到最大执行步数，但没有明确结果。"
        parts = []
        for tc in tool_calls:
            status = "✓" if tc.get("success") else "✗"
            parts.append(f"{status} {tc['name']}")
        return f"执行了 {len(tool_calls)} 步操作: " + ", ".join(parts)

    def _respond_from_tools_with_model(self, user_input: str, tool_calls: list[dict]) -> str:
        """Phase-B responder: summarize tool outputs without exposing chain-of-thought."""
        try:
            # Weather-specific guardrail: when all weather fetch tools failed,
            # avoid surfacing raw JSON errors and return a concise fallback.
            if self._is_weather_query(user_input):
                has_success = any(isinstance(tc, dict) and bool(tc.get("success")) for tc in (tool_calls or []))
                if not has_success:
                    city = self._extract_weather_city(user_input)
                    return f"我这次没拿到{city}的天气数据（网络服务暂时不可用）。你可以稍后再试，或让我改用网页来源再查一次。"

            lines = []
            for tc in tool_calls[-3:]:
                if not isinstance(tc, dict):
                    continue
                name = str(tc.get("name") or "").strip()
                ok = bool(tc.get("success"))
                result = str(tc.get("result") or "").strip()
                status = "success" if ok else "failed"
                if len(result) > 1200:
                    result = result[:1200] + "..."
                lines.append(f"- {name} ({status}): {result}")

            if not lines:
                return ""

            system = (
                "你是结果整理助手。根据工具输出直接回答用户问题。"
                "不要解释工具调用过程，不要编造。"
                "如果信息不足，明确说还缺什么。"
            )
            user = (
                f"用户问题: {user_input}\n\n"
                f"工具输出:\n{chr(10).join(lines)}\n\n"
                "请用中文给出简洁结论。"
            )
            t0 = time.monotonic()
            resp = self.model.generate(
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                tools=None,
                max_tokens=220,
            )
            text = str(resp.text or "").strip()
            log(
                "loop",
                "model.responder",
                elapsed_ms=f"{(time.monotonic()-t0)*1000:.1f}",
                text_len=len(text),
            )
            return text
        except Exception:
            return ""

    @staticmethod
    def _fallback_text_from_tools(tool_calls: list[dict], user_input: str = "") -> str:
        """Build a user-facing reply when model returns empty text.

        This avoids silent turns when tools already produced useful output.
        """
        for tc in reversed(tool_calls or []):
            if not isinstance(tc, dict) or not tc.get("success"):
                continue
            name = str(tc.get("name") or "").strip()
            result = str(tc.get("result") or "").strip()
            if not result:
                continue

            if name == "smart_search":
                try:
                    payload = json.loads(result)
                    items = payload.get("results") if isinstance(payload, dict) else None
                    if isinstance(items, list) and items:
                        q = str(user_input or "")
                        low_q = q.lower()

                        def _domain_of(it: dict) -> str:
                            u = str(it.get("url") or "").strip().lower()
                            try:
                                return urllib.parse.urlparse(u).netloc
                            except Exception:
                                return ""

                        top = items[0] if isinstance(items[0], dict) else {}
                        if any(k in q for k in ("视频", "最新视频", "频道", "博主", "up主")) or any(
                            k in low_q for k in ("youtube", "youtuber", "video", "channel", "bilibili")
                        ):
                            preferred_domains = ["youtube.com", "youtu.be"]
                            if any(k in q for k in ("b站", "哔哩", "哔哩哔哩")) or "bilibili" in low_q:
                                preferred_domains = ["bilibili.com"]
                            for it in items:
                                if not isinstance(it, dict):
                                    continue
                                d = _domain_of(it)
                                if any(p in d for p in preferred_domains):
                                    top = it
                                    break

                        title = str(top.get("title") or "").strip()
                        url = str(top.get("url") or "").strip()
                        snippet = str(top.get("content") or top.get("snippet") or "").strip()
                        if any(k in q for k in ("视频", "最新视频", "youtube", "b站", "哔哩")):
                            if title and url:
                                return f"我找到一个最新视频候选：{title}。链接：{url}"
                            if title:
                                return f"我找到一个最新视频候选：{title}。"
                        if title and snippet:
                            return f"我查到了：{title}。{snippet[:120]}"
                        if title:
                            return f"我查到了：{title}。"
                except Exception:
                    pass

            if name == "web_fetch":
                # Try weather-specific concise formatter first.
                is_weather = AgenticLoop._is_weather_query(user_input)
                city = AgenticLoop._extract_weather_city(user_input)
                concise_weather = AgenticLoop._format_weather_from_wttr_result(
                    tc,
                    city,
                    AgenticLoop._extract_weather_day_offset(user_input),
                )
                if concise_weather:
                    return concise_weather
                try:
                    payload = json.loads(result)
                    content = str((payload or {}).get("content") or "").strip()
                    if content:
                        # Keep concise and avoid reading long irrelevant blocks.
                        cleaned = _RE_WHITESPACE.sub(" ", content)
                        if is_weather:
                            return f"我查到了{city}天气信息：{cleaned[:80]}"
                        return f"我已抓取到信息：{cleaned[:80]}"
                except Exception:
                    pass

            return f"我已执行{name}，结果是：{result[:140]}"

        return ""

    @staticmethod
    def _infer_command_tool_call(user_input: str) -> dict | None:
        """Infer a deterministic tool call for obvious command intents."""
        call, confidence = AgenticLoop._infer_command_tool_call_scored(user_input)
        if confidence < 0.5:
            return None
        return call

    @staticmethod
    def _infer_command_tool_call_scored(user_input: str) -> tuple[dict | None, float]:
        """Infer deterministic command call with confidence score [0, 1]."""
        s = str(user_input or "")
        low = s.lower()

        def _has_any(text: str, words: tuple[str, ...]) -> bool:
            return any(w in text for w in words)

        def _confidence(base: float) -> float:
            conf = float(base)
            if _has_any(s, ("帮我", "请", "麻烦", "把", "调", "打开", "关闭", "关掉", "开启")):
                conf += 0.2
            if _has_any(s, ("吗", "什么", "怎么", "为何", "意思", "介绍", "教程", "查询", "搜索", "了解", "是什么")):
                conf -= 0.6
            if "?" in s or "？" in s:
                conf -= 0.2
            return max(0.0, min(1.0, conf))

        if "亮度" in s or _has_any(s, ("太暗", "太亮", "屏幕暗", "屏幕亮")):
            action = "up"
            # Brightness intent from natural phrases
            if _has_any(s, ("太亮", "刺眼", "晃眼", "降低", "调低", "调暗", "暗一点")):
                action = "down"
            elif _has_any(s, ("太暗", "看不清", "调高", "调亮", "亮一点")):
                action = "up"
            return ({"name": "system_control", "arguments": {"target": "brightness", "action": action}}, _confidence(0.8))

        if "音量" in s or "声音" in s or _has_any(s, ("太小声", "太大声", "太吵", "听不清")):
            action = "up"
            if _has_any(s, ("太大声", "太吵", "降低", "调低", "小一点", "轻一点")):
                action = "down"
            if "静音" in s or "mute" in low:
                action = "mute"
            elif _has_any(s, ("太小声", "听不清", "大一点", "响一点", "调高")):
                action = "up"
            return ({"name": "system_control", "arguments": {"target": "volume", "action": action}}, _confidence(0.8))

        if "蓝牙" in s:
            action = "off" if any(k in s for k in ("关", "关闭", "关掉")) else "on"
            return ({"name": "system_control", "arguments": {"target": "bluetooth", "action": action}}, _confidence(0.75))

        if "wifi" in low or "wi-fi" in low or "无线网" in s:
            action = "off" if any(k in s for k in ("关", "关闭", "关掉")) else "on"
            return ({"name": "system_control", "arguments": {"target": "wifi", "action": action}}, _confidence(0.75))

        return (None, 0.0)

    @staticmethod
    def _is_single_system_command(user_input: str) -> bool:
        """Conservative fast path: unmatched/compound requests keep the loop."""
        text = str(user_input or "").strip().rstrip("。.!！").strip()
        return bool(re.fullmatch(
            r"(?:请|帮我|麻烦)?(?:把)?(?:"
            r"(?:屏幕)?(?:亮度|音量)(?:调)?(?:高|低|大|小)(?:一点|一些)?|"
            r"(?:调高|调低|增大|减小)(?:屏幕)?(?:亮度|音量)(?:一点|一些)?|"
            r"(?:打开|关闭|开启|关掉)(?:蓝牙|Wi-?Fi|无线网)|"
            r"(?:蓝牙|Wi-?Fi|无线网)(?:打开|关闭|开启|关掉)|静音|"
            r"(?:turn|switch) (?:on|off) (?:wi-?fi|bluetooth)|"
            r"(?:increase|decrease|raise|lower) (?:the )?(?:brightness|volume)|mute"
            r")", text, flags=re.IGNORECASE,
        ))

    @staticmethod
    def _command_reply_from_tools(tool_calls: list[dict]) -> str:
        """Return concise user-facing text for command route."""
        for tc in reversed(tool_calls or []):
            if not isinstance(tc, dict):
                continue
            name = str(tc.get("name") or "")
            ok = bool(tc.get("success"))
            if name != "system_control":
                continue
            args = tc.get("arguments") if isinstance(tc.get("arguments"), dict) else {}
            target = str((args or {}).get("target") or "")
            action = str((args or {}).get("action") or "")
            if not ok:
                return "系统操作失败了，要我再试一次吗？"
            if target == "brightness":
                return "亮度已调高。" if action == "up" else "亮度已调低。"
            if target == "volume":
                if action == "mute":
                    return "已静音。"
                return "音量已调高。" if action == "up" else "音量已调低。"
            if target == "wifi":
                return "Wi-Fi 已打开。" if action == "on" else "Wi-Fi 已关闭。"
            if target == "bluetooth":
                return "蓝牙已打开。" if action == "on" else "蓝牙已关闭。"
            return "系统设置已完成。"
        return ""

    @staticmethod
    def _is_weather_query(user_input: str) -> bool:
        s = str(user_input or "")
        return "天气" in s or "weather" in s.lower()

    @staticmethod
    def _extract_weather_day_offset(user_input: str) -> int:
        s = str(user_input or "")
        if any(k in s for k in ("明天", "tomorrow")):
            return 1
        return 0

    @staticmethod
    def _extract_weather_city(user_input: str, default: str = "上海") -> str:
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

    @staticmethod
    def _normalize_city_for_weather_api(city: str) -> str:
        """Delegate to shared weather service."""
        return normalize_city_for_weather(city)

    @staticmethod
    def _format_weather_from_wttr_result(tool_call: dict, city: str, day_offset: int = 0) -> str:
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

    @staticmethod
    def _remove_repetition(text: str) -> str:
        """Remove repeated tail from text."""
        if len(text) < 20:
            return text
        # Find the first repeated 10-char block and truncate there
        for i in range(len(text) - 10):
            sub = text[i:i + 10]
            first = text.find(sub)
            second = text.find(sub, first + 1)
            if second != -1 and second != first:
                return text[:second].rstrip()
        return text
