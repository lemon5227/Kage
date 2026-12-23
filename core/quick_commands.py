"""Volume, brightness, Wi-Fi and Bluetooth from plain words, without a model."""
from __future__ import annotations


def infer_scored(user_input: str) -> tuple[dict | None, float]:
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


def command_reply(tool_calls: list[dict]) -> str:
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
