# -*- coding: utf-8 -*-
"""智能体注册表：扫描 manifest → 动态加载 provider → 契约校验 → 探测。

``python -m agent.providers.registry`` 可直接跑一次自检，退出码反映健康状态。
"""
from __future__ import annotations

import importlib
import json
import sys
import time
from typing import Any

from agent.paths import agent_root, manifest_path

from .base import EVENT_PROTOCOL, AgentProvider

SCHEMA_VERSION = "1.0"
_REQUIRED_METHODS = (
    "capabilities", "capability_modes", "runtime_info", "probe",
    "create_session", "prompt", "abort", "close_session", "events_url",
)

_CACHE: dict[str, Any] = {"key": None, "data": None}


def load_manifest() -> dict[str, Any]:
    with manifest_path().open("r", encoding="utf-8") as fh:
        return json.load(fh)


def invalidate() -> None:
    _CACHE["key"] = None
    _CACHE["data"] = None


def _load_provider(entry: dict[str, Any]) -> tuple[AgentProvider | None, str | None]:
    try:
        module = importlib.import_module(str(entry["module"]))
        cls = getattr(module, str(entry["class"]))
        instance = cls()
        if not isinstance(instance, AgentProvider):
            return None, f"{entry['class']} 未继承 AgentProvider"
        missing = [name for name in _REQUIRED_METHODS if not callable(getattr(instance, name, None))]
        if missing:
            return None, f"缺少契约方法：{', '.join(missing)}"
        if instance.id != entry.get("id"):
            return None, f"id 不匹配：实例 {instance.id} / manifest {entry.get('id')}"
        if instance.event_protocol != EVENT_PROTOCOL:
            return None, f"事件协议必须为 {EVENT_PROTOCOL}，实际 {instance.event_protocol}"
        return instance, None
    except Exception as exc:
        return None, f"加载失败：{exc}"


def detect(force: bool = False, deep: bool = False) -> dict[str, Any]:
    """返回全部 provider 的描述 + 探测结果；结果按 (force 后的) deep 值缓存。"""
    key = "deep" if deep else "shallow"
    if not force and _CACHE["key"] == key and _CACHE["data"] is not None:
        return _CACHE["data"]

    manifest = load_manifest()
    providers: list[dict[str, Any]] = []
    for entry in manifest.get("providers", []):
        pid = str(entry.get("id") or "unknown")
        enabled = bool(entry.get("enabled", True))
        instance, error = _load_provider(entry)
        if instance is None or error:
            providers.append({
                "id": pid,
                "label": entry.get("label", pid),
                "description": entry.get("description", ""),
                "event_protocol": EVENT_PROTOCOL,
                "enabled": enabled,
                "healthy": False,
                "status": "contract_error",
                "error": error,
                "probe": None,
                "frontend_impl": entry.get("frontend_impl"),
            })
            continue
        try:
            probe = instance.probe(deep=deep)
            runtime = instance.runtime_info()
            providers.append({
                **instance.describe(),
                "enabled": enabled,
                "healthy": probe.healthy,
                "status": runtime.get("status", "unknown"),
                "runtime": runtime,
                "probe": probe.to_dict(),
                "error": probe.error,
                "frontend_impl": entry.get("frontend_impl"),
            })
        except Exception as exc:
            providers.append({
                **instance.describe(),
                "enabled": enabled,
                "healthy": False,
                "status": "probe_error",
                "error": str(exc)[:500],
                "probe": None,
                "frontend_impl": entry.get("frontend_impl"),
            })

    healthy = all(p["healthy"] for p in providers if p.get("enabled", True))
    data = {
        "schema_version": SCHEMA_VERSION,
        "stage": manifest.get("stage", 0),
        "event_protocol": EVENT_PROTOCOL,
        "healthy": healthy,
        "agents_root": str(agent_root()),
        "providers": providers,
        "checked_at": int(time.time() * 1000),
    }
    _CACHE["key"] = key
    _CACHE["data"] = data
    return data


def list_providers(force: bool = False) -> dict[str, Any]:
    return detect(force=force, deep=False)


def get_provider(provider_id: str) -> AgentProvider | None:
    manifest = load_manifest()
    for entry in manifest.get("providers", []):
        if entry.get("id") == provider_id:
            instance, error = _load_provider(entry)
            return None if error else instance
    return None


def _main() -> int:
    result = detect(force=True, deep="--deep" in sys.argv)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if result["healthy"] else 1


if __name__ == "__main__":
    raise SystemExit(_main())
