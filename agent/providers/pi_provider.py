# -*- coding: utf-8 -*-
"""Pi 智能体适配器（阶段 0 建立，阶段 4 起运行时为 ``agent/runtime/pi``）。

只包住现有 ``backend/pi_rpc``，不改动其协议与事件转换；运行时路径统一由
``agent/paths.py::runtime_root()`` 解析，本适配器契约保持不变。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from agent.paths import agent_root, contract_path, manifest_path, resolve

from .base import AgentProvider, ProbeCheck, ProbeResult


class PiAgentProvider(AgentProvider):
    id = "pi"
    label = "小π Agent（Pi CLI）"
    description = "项目默认智能体 · Node CLI 子进程 · SSE 直出 AG-UI"
    version = "0.84.1"  # vendored runtime 版本；升级上游时同步 manifest.runtime.version

    # ---- 描述与能力协商 ----
    def capabilities(self) -> dict[str, bool]:
        return {
            "file_upload": True,
            "image_input": True,
            "skills": True,
            "mcp": True,
            "tool_calls": True,
            "reasoning": True,
            "streaming": True,
        }

    def capability_modes(self) -> dict[str, str]:
        # @skill:/@mcp: 提及仍是把配置正文注入 prompt，不是原生工具注册。
        # 阶段 3 另由 agent/mcp/vlf-capabilities 的 extension.mjs 注册 vlf_tools /
        # vlf_invoke 原生工具，并由 server.py 提供标准 MCP server；两者走同一网关。
        return {
            "file_upload": "native",
            "image_input": "native",
            "skills": "prompt_mention",
            "mcp": "prompt_mention",
            "tool_calls": "native",
            "reasoning": "native",
            "streaming": "native",
        }

    def _manager(self):
        from backend.pi_rpc import get_pi_manager
        return get_pi_manager()

    def runtime_info(self) -> dict[str, Any]:
        """轻量诊断（manager.runtime() 不启动子进程）。"""
        try:
            return self._manager().runtime()
        except Exception as exc:
            return {"enabled": False, "status": "unavailable", "message": str(exc)[:300]}

    # ---- 探测 ----
    def probe(self, deep: bool = False) -> ProbeResult:
        checks: list[ProbeCheck] = []

        def add(name: str, ok: bool, msg: str, **detail: Any) -> None:
            checks.append(self.check(name, "pass" if ok else "fail", msg, **detail))

        runtime: dict[str, Any] = {}
        try:
            runtime = self._manager().runtime()
            add("runtime_module", True, "backend.pi_rpc 可导入")
        except Exception as exc:
            add("runtime_module", False, f"backend.pi_rpc 导入失败：{exc}")
            runtime = {"status": "unavailable"}

        status = runtime.get("status")
        add("runtime_status", status == "available", f"运行时状态：{status}",
            runtime_message=runtime.get("message", ""))

        version = str(runtime.get("node_version") or "")
        match = re.search(r"v(\d+)\.(\d+)\.", version)
        node_ok = bool(match) and (int(match.group(1)), int(match.group(2))) >= (22, 19)
        add("node_version", node_ok, f"Node {version or '未知'}（要求 >=22.19）", version=version)

        cli_path = Path(str(runtime.get("cli_path") or ""))
        add("cli_entry", cli_path.is_file(), f"CLI 入口：{cli_path}", path=str(cli_path))

        deps_ok = bool((runtime.get("checks") or {}).get("dependencies"))
        add("dependencies", deps_ok, "Pi node_modules 依赖就绪" if deps_ok else "Pi 依赖缺失")

        try:
            from backend.pi_rpc.ag_ui import PiAgUiTranslator
            translator = PiAgUiTranslator("probe")
            started = translator.translate({"type": "agent_start"})
            finished = translator.translate({"type": "agent_end"})
            agui_ok = bool(started and started[0].get("type") == "RunStarted"
                           and finished and finished[-1].get("type") == "RunFinished")
            add("agui_protocol", agui_ok, "AG-UI RunStarted/RunFinished 自检通过" if agui_ok
                else "AG-UI 转换器事件配对异常")
        except Exception as exc:
            add("agui_protocol", False, f"AG-UI 转换器不可用：{exc}")

        root = agent_root()
        add("asset_root", root.is_dir() and os.access(root, os.W_OK),
            f"统一资产根：{root}", path=str(root))

        try:
            schema = json.loads(contract_path().read_text(encoding="utf-8"))
            add("contract_schema", "$schema" in schema, "providers/schema.json 可解析")
        except Exception as exc:
            add("contract_schema", False, f"契约 schema 缺失：{exc}")

        try:
            manifest = json.loads(manifest_path().read_text(encoding="utf-8"))
            add("manifest", manifest.get("schema_version") == "1.0" and bool(manifest.get("providers")),
                f"manifest schema_version={manifest.get('schema_version')}")
        except Exception as exc:
            add("manifest", False, f"manifest 读取失败：{exc}")

        session_root = resolve("sessions")
        add("session_store", session_root.is_dir() and os.access(session_root, os.W_OK),
            f"会话数据目录：{session_root}", path=str(session_root))

        try:
            from backend.config.config_manager import config
            router_url = str(config.get("llm.router_url", "") or "")
            add("model_route", bool(router_url), f"LLM 路由：{router_url or '未配置'}", router_url=router_url)
        except Exception as exc:
            add("model_route", False, f"模型路由配置不可读：{exc}")

        if deep:
            try:
                diag = self._manager().diagnose()
                launched = bool((diag.get("checks") or {}).get("launch")) and diag.get("status") == "available"
                add("cli_launch", launched, f"CLI 真启动诊断：{diag.get('status')}")
            except Exception as exc:
                add("cli_launch", False, f"CLI 真启动诊断异常：{exc}")
        else:
            checks.append(self.check("cli_launch", "skip", "深度探测未启用（deep=false）"))

        failed = [c.name for c in checks if c.status == "fail"]
        return ProbeResult(
            provider_id=self.id,
            healthy=not failed,
            checks=checks,
            deep=deep,
            error=(", ".join(failed)) if failed else None,
        )

    # ---- 会话执行契约（阶段 3 起由统一网关调用；当前 HTTP 层仍走 /api/pi/*）----
    async def create_session(self, spec: dict[str, Any]) -> dict[str, Any]:
        client = await self._manager().create(
            session_id=spec.get("session_id"),
            project_id=spec.get("project_id") or "default",
            cwd=spec.get("cwd"),
            model=spec.get("model"),
            system_prompt=spec.get("system_prompt"),
            tools=spec.get("tools"),
        )
        info = client.info
        return {
            "session_id": getattr(info, "session_id", ""),
            "project_id": getattr(info, "project_id", ""),
            "seq": getattr(info, "seq", 0),
            "messages": list(getattr(info, "messages", []) or []),
        }

    async def prompt(self, session_id: str, text: str, extras: dict[str, Any] | None = None) -> dict[str, Any]:
        extras = extras or {}
        return await self._manager().prompt(
            session_id,
            text,
            attachments=extras.get("attachments"),
            streaming_behavior=extras.get("streaming_behavior"),
            images=extras.get("images"),
        )

    async def abort(self, session_id: str) -> None:
        client = await self._manager().get(session_id)
        await client.command({"type": "abort"}, timeout=10)

    async def close_session(self, session_id: str) -> None:
        await self._manager().close(session_id)

    def events_url(self, session_id: str) -> str:
        return f"/api/pi/sessions/{session_id}/events"
