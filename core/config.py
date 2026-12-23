# pyright: reportMissingImports=false
"""
Kage 统一配置管理模块
集中管理所有配置，避免硬编码
"""
import os
import shutil
import time
from typing import Any
import json


def _get_nested_val(data: dict, key: str) -> Any:
    """Look up key in dict, supporting dotted paths and searching common sections."""
    if not isinstance(data, dict):
        return None
    if key in data and data[key] is not None:
        return data[key]
    if "." in key:
        cur = data
        parts = key.split(".")
        for part in parts:
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                cur = None
                break
        if cur is not None:
            return cur
    for section in ("tools", "model", "voice", "server", "wakeword", "window", "live2d", "advanced"):
        sec_dict = data.get(section)
        if isinstance(sec_dict, dict) and key in sec_dict and sec_dict[key] is not None:
            return sec_dict[key]
    return None


def get_config(key: str, default: Any = None) -> Any:
    """Retrieve config value by key, checking env vars, user config, and repository settings.
    
    Resolution order:
    1. Environment variable: KAGE_<KEY> or <KEY> (upper-cased, '.' replaced by '_')
    2. ~/.kage/config.json or config/settings.json
       - Direct dotted path: e.g. 'tools.tavily_api_key'
       - Flat key in top-level: e.g. 'tavily_api_key'
       - Common section search: e.g. tools.tavily_api_key
    3. default value
    """
    key_clean = str(key or "").strip()
    if not key_clean:
        return default

    # 1. Environment variables
    env_candidates = []
    env_suffix = key_clean.replace(".", "_").upper()
    env_candidates.extend([f"KAGE_{env_suffix}", env_suffix])
    if "." in key_clean:
        last_seg = key_clean.split(".")[-1].upper()
        env_candidates.extend([f"KAGE_{last_seg}", last_seg])
    for env_var in env_candidates:
        val = os.environ.get(env_var)
        if val is not None and val != "":
            return val

    # 2. File-based settings
    candidate_paths = [
        os.path.expanduser("~/.kage/config.json"),
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "settings.json"),
        "config/settings.json",
    ]
    for p in candidate_paths:
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    cfg_data = json.load(f)
                    val = _get_nested_val(cfg_data, key_clean)
                    if val is not None and val != "":
                        return val
            except Exception:
                continue

    return default


# --- What the program runs with: config/settings.json, then the user's ~/.kage/config.json on top ---
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def user_dir() -> str:
    return os.path.expanduser("~/.kage")


def user_config_path() -> str:
    return os.path.join(user_dir(), "config.json")


def load_json(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_json(path: str, data: dict) -> None:
    """Whole or not at all: a crash halfway must not leave the user without settings."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    scratch = f"{path}.{os.getpid()}.tmp"
    with open(scratch, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    if os.path.exists(path):
        os.chmod(scratch, os.stat(path).st_mode & 0o777)        # it may hold a key: keep the user's permissions
    os.replace(scratch, path)


def deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def with_config_defaults(cfg: dict) -> dict:
    out = dict(cfg) if isinstance(cfg, dict) else {}
    model_cfg = dict(out.get("model") or {})
    local_runtime = dict(model_cfg.get("local_runtime") or {})
    local_runtime_defaults = {
        "engine": "llama.cpp",
        "host": "127.0.0.1",
        "port": 18080,
        "ctx": 8192,
        "max_tokens": 1024,
        "temperature": 0.7,
        "top_p": 0.8,
        "top_k": 20,
        "min_p": 0.0,
        "presence_penalty": 1.5,
        "ngl": 99,
        "reasoning": "off",
        "timeout_sec": 120,
    }
    local_runtime = deep_merge(local_runtime_defaults, local_runtime)
    broker_cfg = dict(model_cfg.get("broker") or {})
    broker_defaults = {
        "routing_provider": "local",
        "realtime_provider": "local",
        "background_provider": "local",
        "fallback_provider": "cloud",
    }
    broker_cfg = deep_merge(broker_defaults, broker_cfg)

    # Hybrid (local-with-cloud-fallback) mode. Disabled by default — when the
    # user opts in we additionally require a cloud_api.api_key before the
    # broker actually wraps providers. Pure-local default is preserved.
    hybrid_cfg = dict(model_cfg.get("hybrid") or {})
    hybrid_defaults = {
        "enabled": False,
        "escalate_keywords": [],
    }
    hybrid_cfg = deep_merge(hybrid_defaults, hybrid_cfg)

    # Cloud provider config. provider_type=="anthropic" routes through the
    # native Anthropic Messages API; otherwise the OpenAI-compatible layer
    # (also covers DeepSeek, Moonshot, Together, Groq, etc.).
    cloud_cfg = dict(model_cfg.get("cloud_api") or {})
    cloud_defaults = {
        "provider_type": "openai",
        "api_key": "",
        "model_name": "",
        "base_url": "",
        "timeout_sec": 120,
    }
    cloud_cfg = deep_merge(cloud_defaults, cloud_cfg)
    local_profiles = model_cfg.get("local_profiles")
    if not isinstance(local_profiles, list) or not local_profiles:
        local_profiles = [
            {
                "id": "qwen3-4b-fast",
                "label": "Qwen3 4B",
                "model": "Qwen/Qwen3-4B-GGUF",
                "description": "Fast local baseline for realtime tasks",
            },
            {
                "id": "qwen3-8b-balanced",
                "label": "Qwen3 8B",
                "model": "Qwen/Qwen3-8B-GGUF",
                "description": "Stronger local model for heavier tasks",
            },
        ]
    model_cfg["local_runtime"] = local_runtime
    model_cfg["broker"] = broker_cfg
    model_cfg["hybrid"] = hybrid_cfg
    model_cfg["cloud_api"] = cloud_cfg
    model_cfg["local_profiles"] = local_profiles
    out["model"] = model_cfg
    return out


def load_effective_config() -> dict:
    repo_cfg = load_json(os.path.join(ROOT, "config", "settings.json"))
    user_cfg = load_json(user_config_path())
    return with_config_defaults(deep_merge(repo_cfg, user_cfg))


def save_user_config_patch(patch: dict) -> dict:
    path = user_config_path()
    current = load_json(path)
    if not current and os.path.exists(path) and os.path.getsize(path) > 2:      # unreadable: keep it, it may hold keys
        shutil.copy2(path, f"{path}.damaged-{int(time.time())}")
    merged = deep_merge(current, patch)
    save_json(path, merged)
    return merged
