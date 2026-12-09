# -*- coding: utf-8 -*-
"""通用智能体契约 API（阶段 0）。

只暴露 provider 列表、探测与契约；会话执行仍走现有 /api/pi/*，
Toonflow 链路不受影响。
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException

from agent.paths import contract_path, manifest_path
from agent.providers import registry

router = APIRouter()


@router.get("/providers")
async def list_providers(force: bool = False) -> dict[str, Any]:
    """列出全部智能体 + 能力协商 + 探测结果（前端据此动态生成后端列表）。"""
    return registry.list_providers(force=force)


@router.get("/contract")
async def contract() -> dict[str, Any]:
    """返回机器可读契约与资产清单，供前端/外部 Agent 认知目录使用。"""
    with contract_path().open("r", encoding="utf-8") as fh:
        schema = json.load(fh)
    with manifest_path().open("r", encoding="utf-8") as fh:
        manifest = json.load(fh)
    return {"schema": schema, "manifest": manifest}


@router.get("/providers/{provider_id}")
async def get_provider(provider_id: str) -> dict[str, Any]:
    result = registry.list_providers()
    for item in result["providers"]:
        if item["id"] == provider_id:
            return item
    raise HTTPException(status_code=404, detail={"code": "agent_provider_not_found", "message": f"Unknown provider: {provider_id}"})


@router.post("/providers/{provider_id}/probe")
async def probe_provider(provider_id: str, deep: bool = False) -> dict[str, Any]:
    """重跑探测。deep=true 会真实启动一次 Pi CLI，默认只做静态自检。"""
    result = registry.detect(force=True, deep=deep)
    for item in result["providers"]:
        if item["id"] == provider_id:
            return item
    raise HTTPException(status_code=404, detail={"code": "agent_provider_not_found", "message": f"Unknown provider: {provider_id}"})
