"""
Model Provider — 模型抽象层

统一的 LLM 调用接口，支持 OpenAI 兼容 API（OpenAI、本地 llama-server 等）。

从 config/settings.json 读取 cloud_api 配置。
若无有效 API 密钥，则默认指向本地 llama-server（http://127.0.0.1:18080/v1）。
"""

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from core.local_model_runtime import wake_local_model
from core.trace import log

logger = logging.getLogger(__name__)


class ModelCallLimitExceeded(RuntimeError):
    """A bounded execution stopped before making another model call."""

def _coerce_message_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
                continue
            if not isinstance(item, dict):
                continue
            item_type = str(item.get("type") or "").strip().lower()
            if item_type in ("text", "output_text"):
                text = item.get("text")
                if isinstance(text, str) and text:
                    parts.append(text)
            elif item_type in ("input_text",):
                text = item.get("text")
                if isinstance(text, str) and text:
                    parts.append(text)
        return "".join(parts)
    return ""


def _extract_message_text(message: dict[str, Any]) -> str:
    direct = _coerce_message_text(message.get("content"))
    if direct:
        return direct

    for key in ("output_text", "text"):
        text = _coerce_message_text(message.get(key))
        if text:
            return text

    # Some OpenAI-compatible runtimes expose reasoning in a parallel field.
    for key in ("reasoning_content", "reasoning", "thinking", "reasoning_text"):
        text = _coerce_message_text(message.get(key))
        if text:
            return text

    return ""


def extract_usage(usage: Any) -> dict[str, int]:
    """Normalize provider-reported token usage into {input_tokens, output_tokens}.

    Accepts OpenAI style (prompt_tokens/completion_tokens) and Anthropic style
    (input_tokens/output_tokens). Returns {} when the provider reported nothing,
    so callers can distinguish "unknown" from "zero" and settle conservatively.
    """
    if not isinstance(usage, dict):
        return {}
    raw_in = usage.get("input_tokens", usage.get("prompt_tokens"))
    raw_out = usage.get("output_tokens", usage.get("completion_tokens"))
    if raw_in is None and raw_out is None:
        return {}
    try:
        input_tokens = int(raw_in or 0)
        output_tokens = int(raw_out or 0)
    except (TypeError, ValueError):
        return {}
    if input_tokens < 0 or output_tokens < 0:
        return {}
    return {"input_tokens": input_tokens, "output_tokens": output_tokens}


@dataclass
class ModelResponse:
    text: str
    tool_calls: list[dict] = field(default_factory=list)
    emotion: str = "neutral"
    raw_output: str = ""
    # Populated when generation failed (network, timeout, parse error).
    # Successful responses always have error=None. The hybrid provider uses
    # this to decide whether to escalate to a cloud model.
    error: Optional[str] = None
    # Provider-reported token usage for this single call (EvoLab E0 accounting).
    # Empty dict means the provider did not report usage.
    usage: dict[str, int] = field(default_factory=dict)


def _read_stream(resp, on_text) -> dict[str, Any]:
    """Server-sent events -> the same body a plain request returns."""
    text, usage, finish = [], None, None
    for line in resp:
        if not line.startswith(b"data:") or line[5:].strip() == b"[DONE]":
            continue
        event = json.loads(line[5:])
        if event.get("error"):
            raise RuntimeError(str(event["error"])[:300])
        usage = event.get("usage") or usage
        for choice in event.get("choices") or []:
            finish = choice.get("finish_reason") or finish
            piece = _coerce_message_text((choice.get("delta") or {}).get("content"))
            if piece:
                text.append(piece)
                on_text(piece)
    return {"choices": [{"message": {"content": "".join(text)}, "finish_reason": finish}], "usage": usage or {}}


class ModelProvider:
    """统一的 LLM 调用接口（基类）"""

    def generate(
        self,
        messages: list[dict],
        tools: Optional[list[dict]] = None,
        max_tokens: int = 200,
        temperature: float = 0.7,
    ) -> ModelResponse:
        raise NotImplementedError


class OpenAICompatibleProvider(ModelProvider):
    """OpenAI 兼容 API 实现（支持 OpenAI、Anthropic 等）"""

    def __init__(self, api_key: str, model_name: str = "gpt-4o-mini",
                 base_url: str = "https://api.openai.com/v1",
                 timeout_sec: int = 120, thinking: bool | None = None):
        self.thinking = thinking
        self.api_key = api_key
        self.model_name = model_name
        self.base_url = base_url.rstrip("/")
        self.timeout_sec = int(timeout_sec) if timeout_sec else 120

    def _request_payload(self, messages, tools=None, max_tokens=200, temperature=0.7):
        payload = {"model":self.model_name,"messages":messages,
                   "max_tokens":max_tokens,"temperature":temperature}
        if self.thinking is not None:
            payload["thinking"] = {"type":"enabled" if self.thinking else "disabled"}
        if tools:
            payload["tools"] = tools
        return payload

    @staticmethod
    def _serialize_request(payload):
        return json.dumps(payload).encode("utf-8")

    def generate(
        self,
        messages: list[dict],
        tools: Optional[list[dict]] = None,
        max_tokens: int = 200,
        temperature: float = 0.7,
        on_text=None,
    ) -> ModelResponse:
        """`on_text` gets each piece of the answer as it is written (answers without tools only)."""
        import urllib.request
        import urllib.error

        url = f"{self.base_url}/chat/completions"
        payload = self._request_payload(messages,tools,max_tokens,temperature)
        if on_text is not None and not tools:
            payload |= {"stream": True, "stream_options": {"include_usage": True}}

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }

        try:
            wake_local_model(self.base_url)
            t0 = time.monotonic()
            data = self._serialize_request(payload)
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                body = _read_stream(resp, on_text) if payload.get("stream") else json.loads(resp.read().decode("utf-8"))

            log(
                "model",
                "openai_compat.request",
                base_url=self.base_url,
                model=self.model_name,
                tools=bool(tools),
                elapsed_ms=f"{(time.monotonic()-t0)*1000:.1f}",
            )

            choice = body.get("choices", [{}])[0]
            message = choice.get("message", {})
            text = _extract_message_text(message)

            # Parse tool_calls from OpenAI format
            tool_calls = []
            for tc in message.get("tool_calls", []):
                func = tc.get("function", {})
                args = func.get("arguments", "{}")
                try:
                    parsed_args = json.loads(args) if isinstance(args, str) else args
                except json.JSONDecodeError:
                    return ModelResponse(
                        text=text, error=f"InvalidToolArguments: {func.get('name', '')} (finish_reason={choice.get('finish_reason')})",
                        raw_output=json.dumps(body, ensure_ascii=False),
                        usage=extract_usage(body.get("usage")),
                    )
                if not isinstance(parsed_args, dict):
                    return ModelResponse(
                        text=text, error=f"InvalidToolArguments: {func.get('name', '')} (arguments must be an object)",
                        raw_output=json.dumps(body, ensure_ascii=False),
                        usage=extract_usage(body.get("usage")),
                    )
                tool_calls.append({
                    "name": func.get("name", ""),
                    "arguments": parsed_args,
                })

            return ModelResponse(
                text=text,
                tool_calls=tool_calls,
                emotion="neutral",
                raw_output=json.dumps(body, ensure_ascii=False),
                usage=extract_usage(body.get("usage")),
            )
        except urllib.error.URLError as exc:
            detail = ""
            if isinstance(exc, urllib.error.HTTPError) and exc.code == 400:
                detail = exc.read(2000).decode("utf-8", "replace")
            if "exceed_context_size" in detail or "context size" in detail:
                logger.error("Request too long for the model: %s", detail[:300])
                return ModelResponse(text="", emotion="sad", error=f"ContextTooLong: {detail[:200]}")
            logger.error("OpenAI API call failed: %s", exc)
            return ModelResponse(
                text=f"云端模型调用失败: {exc}",
                tool_calls=[],
                emotion="sad",
                raw_output="",
                error=f"URLError: {exc}",
            )
        except Exception as exc:
            logger.error("OpenAI API unexpected error: %s", exc)
            return ModelResponse(
                text=f"云端模型调用失败: {exc}",
                tool_calls=[],
                emotion="sad",
                raw_output="",
                error=f"{type(exc).__name__}: {exc}",
            )


def create_provider_from_settings(settings_path: str = "config/settings.json") -> ModelProvider:
    """从 settings.json 创建 OpenAICompatibleProvider。

    优先使用配置中的 cloud_api 设置。
    若无有效 API 密钥，则默认指向本地 llama-server。
    """
    try:
        with open(settings_path, "r", encoding="utf-8") as f:
            settings = json.load(f)
    except Exception:
        settings = {}

    cloud_cfg = settings.get("model", {}).get("cloud_api", {})

    if cloud_cfg.get("api_key"):
        return OpenAICompatibleProvider(
            api_key=cloud_cfg["api_key"],
            model_name=cloud_cfg.get("model_name", "gpt-4o-mini"),
            base_url=cloud_cfg.get("base_url", "https://api.openai.com/v1"),
        )

    # 默认：本地 llama-server
    return OpenAICompatibleProvider(
        api_key="local",
        model_name="local-model",
        base_url="http://127.0.0.1:18080/v1",
    )
