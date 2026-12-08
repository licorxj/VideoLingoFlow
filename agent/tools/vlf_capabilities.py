# -*- coding: utf-8 -*-
"""阶段 3：vlf.* 工具执行器。

唯一真源是 ``agent/capabilities/tools/index.json``：网关、MCP server、Pi 扩展
都从该文件派生工具列表，不允许客户端指定任意模块、路由或 SQL。

设计约束（见 capabilities/boundaries.json）：
- 读工具直接复用阶段 2 的只读能力目录 API，不另写一套查询逻辑；
- 写/高危工具由调用方先演练并换取一次性确认令牌，本模块只负责执行；
- 所有同步阻塞操作（重跑生成器、提交工作流）放到线程里，不阻塞事件循环。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from agent.paths import asset_root, project_root

CAP = asset_root("capabilities")
REGISTRY = CAP / "tools" / "index.json"
AUDIT_LOG = asset_root("data") / "audit" / "capability-invokes.jsonl"


class ToolError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def load_registry() -> dict[str, Any]:
    if not REGISTRY.is_file():
        raise ToolError("tool_registry_missing", str(REGISTRY))
    return json.loads(REGISTRY.read_text(encoding="utf-8-sig"))


def get_tool(name: str) -> dict[str, Any] | None:
    return next((t for t in load_registry()["tools"] if t["name"] == name), None)


def tools_manifest() -> dict[str, Any]:
    """给 MCP server / Pi 扩展 / 前端用的精简清单（不含内部 backend 细节）。"""
    registry = load_registry()
    return {
        "stage": registry["stage"],
        "invoke_enabled": registry["invoke_enabled"],
        "gateway": registry["gateway"],
        "count": len(registry["tools"]),
        "tools": [
            {k: t[k] for k in ("name", "description", "risk", "args",
                               "requires_confirmation", "default_dry_run") if k in t}
            for t in registry["tools"]
        ],
    }


def args_hash(tool: str, args: dict[str, Any]) -> str:
    raw = json.dumps({"tool": tool, "args": args}, ensure_ascii=False,
                     sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _json_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":")).encode("utf-8"))


def normalize_args(spec: dict[str, Any], args: dict[str, Any], max_bytes: int = 8192) -> dict[str, Any]:
    """按注册表声明做严格校验并填默认值；任何未登记字段一律拒绝。"""
    if not isinstance(args, dict):
        raise ToolError("invalid_args", "args 必须是对象")
    if _json_bytes(args) > max_bytes:
        raise ToolError("args_too_large", f"args 超过 {max_bytes} 字节上限")

    declared = spec.get("args") or {}
    unknown = sorted(set(args) - set(declared))
    if unknown:
        raise ToolError("unexpected_argument", ",".join(unknown))

    result: dict[str, Any] = {}
    for key, rule in declared.items():
        if key not in args:
            if rule.get("required"):
                raise ToolError("missing_argument", key)
            if "default" in rule:
                result[key] = rule["default"]
            continue
        value = args[key]
        kind = rule.get("type", "string")
        if kind == "string":
            if not isinstance(value, str):
                raise ToolError("invalid_argument_type", f"{key} 必须是字符串")
            if len(value) > int(rule.get("max_length", 1000)):
                raise ToolError("argument_too_long", key)
            pattern = rule.get("pattern")
            if pattern and not re.fullmatch(pattern, value):
                raise ToolError("invalid_argument_format", key)
            enum = rule.get("enum")
            if enum and value not in enum:
                raise ToolError("invalid_argument_enum", f"{key} 只允许 {enum}")
        elif kind == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ToolError("invalid_argument_type", f"{key} 必须是整数")
            if value < int(rule.get("minimum", 0)) or value > int(rule.get("maximum", 10 ** 9)):
                raise ToolError("argument_out_of_range", key)
        elif kind == "object":
            if not isinstance(value, dict):
                raise ToolError("invalid_argument_type", f"{key} 必须是对象")
        elif kind == "boolean":
            if not isinstance(value, bool):
                raise ToolError("invalid_argument_type", f"{key} 必须是布尔值")
        else:
            raise ToolError("unsupported_argument_type", kind)
        result[key] = value
    return result


# ---- 只读 handler：直接复用阶段 2 的只读 API ----
async def _capabilities_catalog(_args: dict) -> dict:
    from backend.api.agent_capabilities import get_catalog
    return await get_catalog()


async def _capabilities_search(args: dict) -> dict:
    from backend.api.agent_capabilities import search_capabilities
    return await search_capabilities(q=args["q"], limit=args.get("limit", 20))


async def _capabilities_get(args: dict) -> dict:
    from backend.api.agent_capabilities import get_capability
    return await get_capability(args["capability_id"])


async def _boundaries_get(_args: dict) -> dict:
    from backend.api.agent_capabilities import get_boundaries
    return await get_boundaries()


async def _tools_list(_args: dict) -> dict:
    return tools_manifest()


async def _db_query(args: dict) -> dict:
    from backend.api.agent_capabilities import QueryRequest, run_named_query
    request = QueryRequest(query=args["query"], params=args.get("params") or {},
                           limit=args.get("limit", 20), offset=args.get("offset", 0))
    return await run_named_query(request)


async def _audit_tail(args: dict) -> dict:
    def _read() -> list[dict]:
        if not AUDIT_LOG.is_file():
            return []
        lines = AUDIT_LOG.read_text(encoding="utf-8").splitlines()
        out = []
        for line in lines[-int(args.get("limit", 10)):]:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out
    return {"records": await asyncio.to_thread(_read)}


# ---- 写 handler：只在拿到确认令牌后才会被调用 ----
def _refresh_capabilities() -> dict:
    script = project_root() / "agent" / "scripts" / "build_capability_catalog.py"
    if not script.is_file():
        raise ToolError("builder_missing", str(script))
    proc = subprocess.run([sys.executable, str(script)], cwd=str(project_root()),
                          capture_output=True, text=True, timeout=180,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise ToolError("refresh_failed", (proc.stderr or proc.stdout)[:300])
    catalog = json.loads((CAP / "catalog.json").read_text(encoding="utf-8-sig"))
    return {"status": "refreshed", "summary": catalog.get("summary"),
            "generated_at": catalog.get("generated_at")}


def _workflow_template(workflow_id: str) -> tuple[Path, dict]:
    path = project_root() / "backend" / "config" / "workflows" / f"{workflow_id}.json"
    if not path.is_file():
        raise ToolError("workflow_template_not_found", workflow_id)
    try:
        return path, json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ToolError("workflow_template_invalid", str(exc)[:200]) from exc


def _submit_workflow(args: dict) -> dict:
    from backend.control_plane.workflow_runtime import submit_workflow
    _path, workflow = _workflow_template(args["workflow_id"])
    try:
        task, created = submit_workflow(workflow, args.get("input_config") or {},
                                        mode=args.get("mode", "new"))
    except TypeError:
        task, created = submit_workflow(workflow, args.get("input_config") or {})
    return {"task_id": getattr(task, "id", None), "created": bool(created),
            "status": str(getattr(task, "status", ""))}


def _cancel_task(args: dict) -> dict:
    from backend.control_plane.workflow_runtime import request_cancel
    task = request_cancel(args["task_id"], args.get("reason", "cancelled by agent invoke"))
    return {"task_id": args["task_id"], "found": task is not None,
            "status": str(getattr(task, "status", "")) if task is not None else None}


_HANDLERS = {
    "capabilities.catalog": _capabilities_catalog,
    "capabilities.search": _capabilities_search,
    "capabilities.get": _capabilities_get,
    "boundaries.get": _boundaries_get,
    "tools.list": _tools_list,
    "db.query": _db_query,
    "audit.tail": _audit_tail,
}


def preview(spec: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """演练结果：只做只读探查，绝不触发业务写入。"""
    target = spec["backend"]["target"]
    base = {"tool": spec["name"], "risk": spec["risk"],
            "target": target, "args_hash": args_hash(spec["name"], args)}
    if target == "capabilities.refresh":
        return {**base, "will_write": ["agent/capabilities/*.json",
                                       "agent/instructions/capability-index.md"]}
    if target == "workflow.run":
        try:
            path, workflow = _workflow_template(args["workflow_id"])
            return {**base, "template": path.name,
                    "node_count": len(workflow.get("nodes") or []),
                    "mode": args.get("mode", "new"),
                    "will_call": "submit_workflow(...)"}
        except ToolError as exc:
            return {**base, "check": exc.code, "detail": exc.message}
    if target == "task.cancel":
        return {**base, "task_id": args["task_id"],
                "will_call": "request_cancel(...)"}
    return {**base, "note": "只读工具无需演练"}


async def execute(tool: str, args: dict[str, Any], *, dry_run: bool = False,
                  max_args_bytes: int = 8192) -> dict[str, Any]:
    """执行一个已登记工具。dry_run=True 时只返回演练预览，不产生任何写入。"""
    spec = get_tool(tool)
    if spec is None:
        raise ToolError("unknown_tool", tool)
    normalized = normalize_args(spec, args, max_args_bytes)
    if dry_run:
        return {"status": "dry_run", **preview(spec, normalized)}

    target = spec["backend"]["target"]
    handler = _HANDLERS.get(target)
    started = time.perf_counter()
    if handler is not None:
        result = await handler(normalized)
    elif target == "capabilities.refresh":
        result = await asyncio.to_thread(_refresh_capabilities)
    elif target == "workflow.run":
        result = await asyncio.to_thread(_submit_workflow, normalized)
    elif target == "task.cancel":
        result = await asyncio.to_thread(_cancel_task, normalized)
    else:
        raise ToolError("unregistered_backend", target)
    return {"status": "ok", "tool": tool, "result": result,
            "duration_ms": int((time.perf_counter() - started) * 1000)}
