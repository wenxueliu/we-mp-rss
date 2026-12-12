"""配置管理

- 读取：config.yaml + config.overrides.yaml 合并后的配置，按分组/字段返回
- 保存：写入 config.overrides.yaml 并热重载，不改动 config.yaml 及其注释
- 脱敏：api_key / secret / token / password 等字段只返回掩码
- 测试：对支持的分组（目前是 recommend.jev）发起一次真实连通性测试
"""
import json
import re
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from apis.base import success_response, error_response
from core.auth import get_current_user_or_ak
from core.config import cfg
from core.recommend.jev_client import JevClient, JevError

router = APIRouter(prefix="/configs", tags=["配置管理"])

SECRET_RE = re.compile(
    r"(api[_-]?key|secret|token|password|passwd|credential|cookie|private[_-]?key|access[_-]?key)",
    re.IGNORECASE,
)
MASK_PREFIX = "****"
ENV_PLACEHOLDER_RE = re.compile(r"^\$\{[^}]+\}$")


class ConfigUpdateRequest(BaseModel):
    values: Dict[str, Any] = Field(..., description="点分路径 -> 新值")


class ConfigTestRequest(BaseModel):
    section: str = Field(..., description="配置分组，如 recommend.jev")
    values: Optional[Dict[str, Any]] = Field(None, description="表单中的临时值")


class ConfigResetRequest(BaseModel):
    paths: List[str] = Field(..., description="要恢复默认的配置键")


def _is_secret(path: str) -> bool:
    return bool(SECRET_RE.search(path))


def _is_env_placeholder(value: Any) -> bool:
    return isinstance(value, str) and bool(ENV_PLACEHOLDER_RE.match(value))


def _has_path(root: Any, path: str) -> bool:
    node = root
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    return True


def _mask(value: Any) -> str:
    text = "" if value is None else str(value)
    if not text:
        return ""
    if len(text) <= 8:
        return "******"
    return MASK_PREFIX + text[-4:]


def _render_value(path: str, value: Any) -> Dict[str, Any]:
    """把叶子节点转成前端字段，敏感值脱敏"""
    env_placeholder = _is_env_placeholder(value) if isinstance(value, str) else False
    secret = _is_secret(path)
    # 展示解析后的值，环境变量占位符保留原文提示（敏感项不返回原文）
    effective = cfg.replace_env_vars(value) if isinstance(value, str) else value
    source = value if env_placeholder and not secret else None

    if isinstance(effective, list):
        text = json.dumps(effective, ensure_ascii=False)
        value_type = "list"
    else:
        text = "" if effective is None else str(effective)
        if isinstance(effective, bool):
            value_type = "bool"
        elif isinstance(effective, int):
            value_type = "int"
        elif isinstance(effective, float):
            value_type = "float"
        elif isinstance(effective, str) and effective.lower() in ("true", "false"):
            value_type = "bool"
        else:
            value_type = "str"

    if secret:
        return {
            "key": path,
            "value": "",
            "type": value_type,
            "secret": True,
            "masked": _mask(text),
            "has_value": bool(text),
            "env": env_placeholder,
            "source": source,
            "overridden": _has_path(cfg._overrides, path),
        }
    return {
        "key": path,
        "value": text,
        "type": value_type,
        "secret": False,
        "masked": "",
        "has_value": bool(text),
        "env": env_placeholder,
        "source": source,
        "overridden": _has_path(cfg._overrides, path),
    }


def _flatten(prefix: str, value: Any, out: List[Dict[str, Any]]):
    if isinstance(value, dict):
        for key, sub_value in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            _flatten(path, sub_value, out)
        return
    out.append(_render_value(prefix, value))


# config.yaml 未配置 JEV 时，页面上仍展示这组字段（保存后写入覆盖配置）
JEV_DEFAULTS = {
    "enabled": False,
    "base_url": "https://api.commandcode.ai/provider/v1/systemone",
    "api_key": "",
    "model": "typesafe/jev",
    "batch_size": 20,
    "score_limit": 200,
    "timeout": 15,
    "like_threshold": 0.65,
    "dislike_threshold": 0.35,
    "min_history": 5,
    "max_interactions": 300,
    "max_exemplars": 15,
    "profile_ttl_hours": 24,
}


def _sections() -> List[Dict[str, Any]]:
    sections = []
    for name, value in cfg.config.items():
        fields: List[Dict[str, Any]] = []
        if isinstance(value, dict):
            _flatten(name, value, fields)
        else:
            fields.append(_render_value(name, value))
        sections.append({"name": name, "fields": fields})

    recommend = next((s for s in sections if s["name"] == "recommend"), None)
    if recommend is not None:
        existing = {field["key"] for field in recommend["fields"]}
        for key, default in JEV_DEFAULTS.items():
            path = f"recommend.jev.{key}"
            if path not in existing:
                recommend["fields"].append(_render_value(path, default))
    return sections


def _get_path(path: str, default=None):
    node: Any = cfg.config
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def _coerce(path: str, raw: Any, existing: Any) -> Any:
    """按原值类型转换表单输入"""
    if isinstance(raw, (bool, int, float)):
        return raw
    text = "" if raw is None else str(raw)

    if _is_secret(path):
        return text
    if isinstance(existing, bool):
        return text.strip().lower() in ("true", "1", "yes", "on")
    if isinstance(existing, int):
        return int(float(text))
    if isinstance(existing, float):
        return float(text)
    if isinstance(existing, list):
        value = json.loads(text)
        if not isinstance(value, list):
            raise ValueError("需要 JSON 数组")
        return value
    if existing is None:
        low = text.strip().lower()
        if low in ("true", "false"):
            return low == "true"
        if re.fullmatch(r"-?\d+", text.strip()):
            return int(text.strip())
        if re.fullmatch(r"-?\d+\.\d+", text.strip()):
            return float(text.strip())
    return text


@router.get("", summary="获取配置分组")
def list_configs(
    current_user: dict = Depends(get_current_user_or_ak),
):
    """返回 config.yaml + 覆盖配置合并后的所有字段"""
    try:
        return success_response(
            data={
                "sections": _sections(),
                "config_path": cfg.config_path,
                "overrides_path": cfg.overrides_path,
            }
        )
    except Exception as e:
        return error_response(code=500, message=str(e))


@router.put("", summary="保存配置分组")
def update_configs(
    config_data: ConfigUpdateRequest,
    current_user: dict = Depends(get_current_user_or_ak),
):
    """写入 config.overrides.yaml 并热重载"""
    try:
        if not config_data.values:
            return error_response(code=400, message="没有需要保存的配置")

        updates: Dict[str, Any] = {}
        skipped: List[str] = []
        for path, raw in config_data.values.items():
            parts = path.split(".")
            if not path or any(not part for part in parts) or len(parts) > 10:
                return error_response(code=400, message=f"非法配置键: {path}")
            if parts[0] not in cfg.config:
                return error_response(code=400, message=f"未知配置分组: {parts[0]}")

            if _is_secret(path):
                text = "" if raw is None else str(raw)
                # 空值 / 掩码表示保持原值不变
                if text == "" or text.startswith(MASK_PREFIX):
                    skipped.append(path)
                    continue

            try:
                updates[path] = _coerce(path, raw, _get_path(path))
            except (TypeError, ValueError) as e:
                return error_response(code=400, message=f"{path} 的值非法: {e}")

        if updates:
            cfg.set_overrides(updates)
        return success_response(
            data={
                "saved": sorted(updates.keys()),
                "skipped": skipped,
                "overrides_path": cfg.overrides_path,
            }
        )
    except Exception as e:
        return error_response(code=500, message=str(e))


@router.post("/reset", summary="恢复默认配置")
def reset_configs(
    request: ConfigResetRequest,
    current_user: dict = Depends(get_current_user_or_ak),
):
    """删除覆盖项，回退到 config.yaml 的值"""
    removed = []
    for path in request.paths:
        try:
            if cfg.remove_override(path):
                removed.append(path)
        except Exception as e:
            return error_response(code=500, message=str(e))
    return success_response(data={"removed": removed})


@router.post("/test", summary="测试配置连通性")
def test_config(
    request: ConfigTestRequest,
    current_user: dict = Depends(get_current_user_or_ak),
):
    if request.section != "recommend.jev":
        return error_response(code=400, message="该配置分组暂不支持测试")

    values = request.values or {}

    def pick(name: str, config_key: str):
        raw = values.get(name)
        if raw is None or raw == "" or (
            isinstance(raw, str) and raw.startswith(MASK_PREFIX)
        ):
            raw = cfg.get(config_key)
        if isinstance(raw, str):
            raw = cfg.replace_env_vars(raw)
        return raw

    api_key = pick("api_key", "recommend.jev.api_key")
    base_url = pick("base_url", "recommend.jev.base_url")
    model = pick("model", "recommend.jev.model") or "typesafe/jev"
    try:
        timeout = float(pick("timeout", "recommend.jev.timeout") or 15)
    except (TypeError, ValueError):
        timeout = 15

    if not api_key:
        return success_response(data={"ok": False, "message": "未配置 API Key"})

    client = JevClient(
        base_url=base_url,
        api_key=api_key,
        model=model,
        timeout=timeout,
        max_retries=0,
    )
    started = time.monotonic()
    try:
        data = client.judge(
            "这是一次连接测试。",
            {
                "ping": {
                    "type": "noul",
                    "instructions": "这句话是一次连接测试吗？",
                }
            },
        )
        return success_response(
            data={
                "ok": True,
                "latency_ms": int((time.monotonic() - started) * 1000),
                "model": model,
                "usage": data.get("usage") or {},
                "answer": (data.get("answers") or {}).get("ping"),
            }
        )
    except JevError as e:
        return success_response(
            data={
                "ok": False,
                "message": str(e),
                "latency_ms": int((time.monotonic() - started) * 1000),
            }
        )
    except Exception as e:
        return success_response(
            data={"ok": False, "message": f"{type(e).__name__}: {e}"}
        )


@router.get("/{config_key}", summary="获取单个配置项")
def get_config(
    config_key: str,
    current_user: dict = Depends(get_current_user_or_ak),
):
    value = _get_path(config_key)
    if value is None and config_key not in cfg.config:
        return error_response(code=404, message="配置项不存在")
    return success_response(data=_render_value(config_key, value))
