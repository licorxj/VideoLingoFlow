# -*- coding: utf-8 -*-
"""阶段 3：统一 invoke 网关（受控写通道）。

与阶段 2 的只读能力目录分开：这里只执行 ``agent/capabilities/tools/index.json``
登记过的 vlf.* 工具，且遵守以下门闩（见 boundaries.json 的 invoke 段）：

- 不接受客户端指定模块 / 路由 / SQL，工具名必须在注册表内；
- 写与高危工具默认演练或必须换取一次性确认令牌，令牌绑定 tool + args_hash + actor；
- 可选共享密钥 ``VLF_AGENT_INVOKE_TOKEN``（请求头 ``X-Agent-Token``）；
- 审计只写元数据，不写参数值与返回结果。
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from agent.paths import asset_root
from agent.tools import vlf_capabilities as tools

router = APIRouter()
CAP = asset_root("capabilities")
AUDIT_LOG = asset_root("data") / "audit" / "capability-invokes.jsonl"

_PENDING: dict[str, dict[str, Any]] = {}
_PENDING_LOCK = threading.Lock()


class InvokeRequest(BaseModel):
    tool: str = Field(..., max_length=120)
    args: dict[str, Any] = Field(default_factory=dict)
    dry_run: bool | None = None
    confirm_token: str | None = Field(default=None, max_length=200)


class ConfirmRequest(BaseModel):
    confirm_token: str = Field(..., max_length=200)


def _boundaries() -> dict[str, Any]:
    path = CAP / "boundaries.json"
    if not path.is_file():
        raise HTTPException(status_code=503, detail={"code": "boundaries_missing", "message": str(path)})
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _audit(record: dict[str, Any]) -> None:
    AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
    with AUDIT_LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def _actor(request: Request) -> str:
    return (request.headers.get("X-VLF-Actor") or
            (request.client.host if request.client else "") or "local")[:80]


def _require_secret(request: Request) -> None:
    expected = os.environ.get("VLF_AGENT_INVOKE_TOKEN", "").strip()
    if not expected:
        return
    header = _boundaries()["invoke"].get("optional_shared_secret_header", "X-Agent-Token")
    supplied = request.headers.get(header, "")
    if not supplied or not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail={
            "code": "invoke_token_invalid", "message": f"缺少或无效的 {header}",
        })


def _purge_expired(now: float) -> None:
    for token, entry in list(_PENDING.items()):
        if entry["expires_at"] <= now:
            _PENDING.pop(token, None)


def _issue_token(spec: dict, args: dict, actor: str, boundaries: dict) -> tuple[str, int, dict]:
    ttl = int(boundaries["invoke"]["confirm_token"]["ttl_seconds"])
    token = secrets.token_urlsafe(24)
    payload = {
        "tool": spec["name"],
        "args": args,
        "args_hash": tools.args_hash(spec["name"], args),
        "actor": actor,
        "risk": spec["risk"],
        "permission": spec.get("permission"),
        "expires_at": time.time() + ttl,
    }
    with _PENDING_LOCK:
        _purge_expired(time.time())
        _PENDING[token] = payload
    return token, ttl, payload


def _consume_token(token: str, actor: str, tool: str, args_hash: str) -> dict:
    with _PENDING_LOCK:
        _purge_expired(time.time())
        entry = _PENDING.get(token)
        if entry is None:
            raise HTTPException(status_code=400, detail={
                "code": "confirm_token_invalid", "message": "令牌不存在、已使用或已过期",
            })
        if entry["actor"] != actor or entry["tool"] != tool or entry["args_hash"] != args_hash:
            # 校验失败不销毁令牌：避免一次误报/错 actor 就废掉整次确认
            raise HTTPException(status_code=400, detail={
                "code": "confirm_token_mismatch", "message": "令牌与调用方/工具/参数不匹配",
            })
        _PENDING.pop(token, None)
        return entry


def _error(exc: tools.ToolError) -> HTTPException:
    return HTTPException(status_code=400, detail={"code": exc.code, "message": exc.message})


@router.get("/tools")
async def list_tools() -> dict[str, Any]:
    """工具清单（MCP server / Pi 扩展 / 前端共用的单一真源）。"""
    try:
        return tools.tools_manifest()
    except tools.ToolError as exc:
        raise _error(exc) from exc


@router.get("/invoke/boundaries")
async def invoke_boundaries() -> dict[str, Any]:
    """返回 invoke 段的受控约束，便于客户端决定是否先演练。"""
    return _boundaries()["invoke"]


@router.get("/invoke/audit")
async def invoke_audit(limit: int = Query(default=10, ge=1, le=50)) -> dict[str, Any]:
    """最近 invoke 审计记录（仅元数据）。"""
    if not AUDIT_LOG.is_file():
        return {"count": 0, "records": []}
    lines = AUDIT_LOG.read_text(encoding="utf-8").splitlines()[-limit:]
    records = []
    for line in lines:
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return {"count": len(records), "records": records}


async def _run(spec: dict, args: dict, *, dry_run: bool, actor: str,
               confirmed: bool, boundaries: dict, started: float) -> dict[str, Any]:
    try:
        result = await tools.execute(spec["name"], args, dry_run=dry_run,
                                     max_args_bytes=int(boundaries["invoke"]["max_args_bytes"]))
    except tools.ToolError as exc:
        _audit({"ts": int(time.time() * 1000), "actor": actor, "tool": spec["name"],
                "args_hash": tools.args_hash(spec["name"], args), "risk": spec["risk"],
                "dry_run": dry_run, "confirmed": confirmed, "status": exc.code,
                "duration_ms": int((time.perf_counter() - started) * 1000)})
        raise _error(exc) from exc
    status = result.get("status", "ok")
    _audit({"ts": int(time.time() * 1000), "actor": actor, "tool": spec["name"],
            "args_hash": tools.args_hash(spec["name"], args), "risk": spec["risk"],
            "dry_run": dry_run, "confirmed": confirmed, "status": status,
            "duration_ms": int((time.perf_counter() - started) * 1000)})
    return result


@router.post("/invoke")
async def invoke(request: Request, body: InvokeRequest) -> dict[str, Any]:
    """执行已登记工具；写/高危工具返回一次性确认令牌，带令牌或演练后才真正执行。"""
    _require_secret(request)
    started = time.perf_counter()
    boundaries = _boundaries()
    if not boundaries["api"].get("invoke_enabled") or not boundaries["invoke"].get("allowed_tools_only"):
        raise HTTPException(status_code=403, detail={
            "code": "invoke_disabled", "message": "能力边界未开启受控 invoke",
        })

    try:
        spec = tools.get_tool(body.tool)
    except tools.ToolError as exc:
        raise _error(exc) from exc
    if spec is None:
        raise HTTPException(status_code=404, detail={
            "code": "unknown_tool", "message": body.tool,
        })

    try:
        args = tools.normalize_args(spec, body.args,
                                    int(boundaries["invoke"]["max_args_bytes"]))
    except tools.ToolError as exc:
        raise _error(exc) from exc

    actor = _actor(request)
    digest = tools.args_hash(body.tool, args)
    dry_run = body.dry_run if body.dry_run is not None else bool(spec.get("default_dry_run", False))
    needs_confirm = bool(spec.get("requires_confirmation"))

    if dry_run:
        return await _run(spec, args, dry_run=True, actor=actor, confirmed=False,
                          boundaries=boundaries, started=started)

    if needs_confirm and not body.confirm_token:
        token, ttl, payload = _issue_token(spec, args, actor, boundaries)
        preview = tools.preview(spec, args)
        _audit({"ts": int(time.time() * 1000), "actor": actor, "tool": body.tool,
                "args_hash": digest, "risk": spec["risk"], "dry_run": False,
                "confirmed": False, "status": "confirmation_required", "duration_ms": 0})
        return {"status": "confirmation_required", "tool": body.tool,
                "risk": spec["risk"], "permission": payload["permission"],
                "confirm_token": token, "expires_in": ttl,
                "preview": preview,
                "confirm_endpoint": "POST /api/agent/invoke/confirm"}

    confirmed = False
    if needs_confirm and body.confirm_token:
        _consume_token(body.confirm_token, actor, body.tool, digest)
        confirmed = True

    return await _run(spec, args, dry_run=False, actor=actor, confirmed=confirmed,
                      boundaries=boundaries, started=started)


@router.post("/invoke/confirm")
async def confirm_invoke(request: Request, body: ConfirmRequest) -> dict[str, Any]:
    """用一次性令牌执行此前登记过的调用；参数取自令牌记录，不接受客户端重传。"""
    _require_secret(request)
    started = time.perf_counter()
    boundaries = _boundaries()
    actor = _actor(request)
    with _PENDING_LOCK:
        entry = _PENDING.get(body.confirm_token)
    if entry is None:
        raise HTTPException(status_code=400, detail={
            "code": "confirm_token_invalid", "message": "令牌不存在、已使用或已过期",
        })
    token = body.confirm_token
    spec = tools.get_tool(entry["tool"])
    if spec is None:
        raise HTTPException(status_code=404, detail={"code": "unknown_tool", "message": entry["tool"]})
    consumed = _consume_token(token, actor, entry["tool"], entry["args_hash"])
    return await _run(spec, consumed["args"], dry_run=False, actor=actor, confirmed=True,
                      boundaries=boundaries, started=started)
