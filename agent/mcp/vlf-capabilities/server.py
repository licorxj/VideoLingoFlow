# -*- coding: utf-8 -*-
"""vlf-capabilities MCP server（stdio · 零第三方依赖）。

实现 MCP 2024-11-05 的最小子集：initialize / ping / tools/list / tools/call。
工具清单来自 ``agent/capabilities/tools/index.json``，调用统一转发到
``POST /api/agent/invoke``，因此确认令牌、演练、审计等安全门闩与 REST 网关完全一致。

环境变量：
- ``VLF_AGENT_API_BASE`` 后端地址，默认 ``http://127.0.0.1:11001``；
- ``VLF_AGENT_INVOKE_TOKEN`` 可选共享密钥（与网关同名变量一致，转发到 X-Agent-Token）。

``tools/call`` 的 arguments 支持两个桥接控制字段（不会传给工具本身）：
- ``_dry_run`` 映射为网关的 dry_run；
- ``_confirm_token`` 映射为网关的 confirm_token。

用法：python agent/mcp/vlf-capabilities/server.py
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.tools import vlf_capabilities as tools  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "vlf-capabilities", "version": "1.0.0"}
API_BASE = os.environ.get("VLF_AGENT_API_BASE", "http://127.0.0.1:11001").rstrip("/")
SHARED_SECRET = os.environ.get("VLF_AGENT_INVOKE_TOKEN", "").strip()


def _emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _schema(spec: dict[str, Any]) -> dict[str, Any]:
    properties: dict[str, Any] = {}
    required: list[str] = []
    for key, rule in (spec.get("args") or {}).items():
        prop: dict[str, Any] = {"type": rule.get("type", "string")}
        if "description" in rule:
            prop["description"] = rule["description"]
        if rule.get("type") == "string":
            if "max_length" in rule:
                prop["maxLength"] = rule["max_length"]
            if "enum" in rule:
                prop["enum"] = rule["enum"]
            if "pattern" in rule:
                prop["pattern"] = rule["pattern"]
        if rule.get("type") == "integer":
            if "minimum" in rule:
                prop["minimum"] = rule["minimum"]
            if "maximum" in rule:
                prop["maximum"] = rule["maximum"]
        if "default" in rule:
            prop["default"] = rule["default"]
        properties[key] = prop
        if rule.get("required"):
            required.append(key)
    return {"type": "object", "properties": properties,
            "required": required, "additionalProperties": False}


def _tool_definitions() -> list[dict[str, Any]]:
    return [{"name": t["name"], "description": t["description"],
             "inputSchema": _schema(t)} for t in tools.load_registry()["tools"]]


def _post(path: str, body: dict[str, Any]) -> dict[str, Any]:
    headers = {"Content-Type": "application/json", "X-VLF-Actor": "mcp"}
    if SHARED_SECRET:
        headers["X-Agent-Token"] = SHARED_SECRET
    req = urllib.request.Request(
        API_BASE + path,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:800]
        return {"error": {"http_status": exc.code, "detail": detail}}
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        return {"error": {"message": str(exc)[:300]}}


def _tool_result(payload: dict[str, Any]) -> dict[str, Any]:
    is_error = "error" in payload
    return {"content": [{"type": "text",
                         "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
            "isError": is_error}


def dispatch(message: dict[str, Any]) -> dict[str, Any] | None:
    method = message.get("method")
    params = message.get("params") or {}
    if method == "initialize":
        return {"protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO}
    if method == "ping":
        return {}
    if method in ("resources/list", "prompts/list"):
        return {"resources": [], "prompts": []}
    if method == "tools/list":
        return {"tools": _tool_definitions()}
    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = dict(params.get("arguments") or {})
        confirm_token = arguments.pop("_confirm_token", None)
        dry_run = arguments.pop("_dry_run", None)
        body: dict[str, Any] = {"tool": name, "args": arguments}
        if confirm_token:
            body["confirm_token"] = str(confirm_token)
        if dry_run is not None:
            body["dry_run"] = bool(dry_run)
        spec = tools.get_tool(name)
        if spec is None:
            return _tool_result({"error": {"code": "unknown_tool", "message": name}})
        return _tool_result(_post("/api/agent/invoke", body))
    return None


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            _emit({"jsonrpc": "2.0", "id": None,
                   "error": {"code": -32700, "message": "Parse error"}})
            continue
        if not isinstance(message, dict):
            continue
        msg_id = message.get("id")
        if msg_id is None:  # notification，无需响应
            dispatch(message)
            continue
        try:
            result = dispatch(message)
            if result is None:
                _emit({"jsonrpc": "2.0", "id": msg_id,
                       "error": {"code": -32601, "message": f"Method not found: {message.get('method')}"}})
            else:
                _emit({"jsonrpc": "2.0", "id": msg_id, "result": result})
        except Exception as exc:  # 不让单个请求打断 stdio 循环
            _emit({"jsonrpc": "2.0", "id": msg_id,
                   "error": {"code": -32603, "message": str(exc)[:300]}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
