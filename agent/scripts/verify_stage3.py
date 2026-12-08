# -*- coding: utf-8 -*-
"""阶段 3 回归验证：统一 invoke 网关、vlf.* 工具、确认令牌、审计与边界。

用法：python agent/scripts/verify_stage3.py
退出码 0 表示全部通过。不启动 Pi CLI、不写业务库（只重跑能力目录生成器）。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.paths import asset_root  # noqa: E402

CAP = asset_root("capabilities")
MCP = asset_root("mcp") / "vlf-capabilities"
AUDIT = asset_root("data") / "audit"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" {detail}" if detail else ""))


def load(rel: str):
    return json.loads((CAP / rel).read_text(encoding="utf-8-sig"))


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def main() -> int:
    print("=== 阶段 3 回归验证 ===")

    # 1) 资产完整性
    for rel in ["tools/index.json", "catalog.json", "boundaries.json", "schema.json"]:
        check(f"资产 {rel}", (CAP / rel).is_file())
    for rel in ["server.py", "servers.json", "extension.mjs", "README.md"]:
        check(f"MCP 资产 {rel}", (MCP / rel).is_file())
    check("工具执行层", (asset_root("tools") / "vlf_capabilities.py").is_file())
    check("网关路由", (ROOT / "backend" / "api" / "agent_invoke.py").is_file())
    check("invoke 审计目录占位", (AUDIT / ".gitkeep").is_file())

    registry = load("tools/index.json")
    boundaries = load("boundaries.json")
    catalog = load("catalog.json")
    tools_list = registry["tools"]
    index_text = (asset_root("instructions") / "capability-index.md").read_text(encoding="utf-8")

    # 2) 契约一致性
    check("边界 stage>=3 / invoke 开启",
          boundaries.get("stage", 0) >= 3 and boundaries["api"]["invoke_enabled"] is True)
    check("invoke 仅白名单且禁止任意目标",
          boundaries["invoke"]["allowed_tools_only"] is True
          and boundaries["invoke"]["allow_arbitrary_target"] is False)
    check("高危需二次确认 + 令牌 TTL",
          boundaries["escalation"]["high_risk_requires_confirmation"] is True
          and boundaries["invoke"]["confirm_token"]["one_time_use"] is True
          and boundaries["invoke"]["confirm_token"]["ttl_seconds"] > 0)
    check("catalog 与边界/注册表一致",
          catalog["stage"] == boundaries["stage"]
          and catalog["mode"] == "read_only"
          and catalog["sections"]["tools"]["count"] == len(tools_list))
    check("认知索引已同步阶段 3",
          "invoke_enabled=True" in index_text and "阶段 3 才会开启" not in index_text)
    check("工具命名与风险登记完整",
          len(tools_list) >= 8
          and all(t["name"].startswith("vlf.") for t in tools_list)
          and all(t["risk"] in ("read", "write", "high_risk") for t in tools_list)
          and all(t["backend"]["kind"] == "builtin" for t in tools_list))
    check("写/高危工具必须确认",
          all(t["requires_confirmation"] is True for t in tools_list
              if t["risk"] in ("write", "high_risk")))
    check("读工具不需确认",
          all(t["requires_confirmation"] is False for t in tools_list if t["risk"] == "read"))
    check("高危工具默认演练",
          all(t.get("default_dry_run") is True for t in tools_list if t["risk"] == "high_risk"))

    # 3) 阶段 2 的敏感排除未被削弱
    denied_tables = set(boundaries["database"]["denied_tables"])
    schema = load("db/schema.json")
    check("敏感表仍排除", not (set(schema["tables"]) & denied_tables))
    check("敏感列仍排除", not any(
        col["name"] in set(boundaries["database"]["denied_columns"])
        for info in schema["tables"].values() for col in info["columns"]))
    routes = load("api/routes.json")
    check("敏感 API 前缀仍排除", not any(
        r["path"].startswith(p) for r in routes["routes"]
        for p in boundaries["api"]["excluded_prefixes"]))
    check("仍禁止任意 SQL", boundaries["database"]["allow_raw_sql"] is False
          and boundaries["database"]["named_queries_only"] is True)

    # 4) Pi 扩展与网关接线
    client_src = (ROOT / "backend" / "pi_rpc" / "client.py").read_text(encoding="utf-8")
    main_src = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
    ext_src = (MCP / "extension.mjs").read_text(encoding="utf-8")
    check("client 加载 vlf 扩展", "vlf-capabilities" in client_src and "extension.mjs" in client_src)
    check("vlf 工具加入 --tools 白名单",
          '"vlf_tools", "vlf_invoke"' in client_src and "cli_tools" in client_src)
    check("扩展注册两个原生工具",
          "vlf_tools" in ext_src and "vlf_invoke" in ext_src and "registerTool" in ext_src)
    check("主应用挂载网关", "agent_invoke.router" in main_src)
    manager_src = (ROOT / "backend" / "manager.py").read_text(encoding="utf-8")
    check("网关地址注入后端环境", "VLF_AGENT_API_BASE" in manager_src)

    # 5) HTTP 契约
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.api import agent_capabilities, agent_invoke, agent_providers
    app = FastAPI()
    app.include_router(agent_capabilities.router, prefix="/api/agent")
    app.include_router(agent_invoke.router, prefix="/api/agent")
    app.include_router(agent_providers.router, prefix="/api/agents")
    client = TestClient(app)

    check("GET /api/agent/tools", client.get("/api/agent/tools").status_code == 200
          and client.get("/api/agent/tools").json()["count"] == len(tools_list))
    check("GET /api/agent/invoke/boundaries",
          client.get("/api/agent/invoke/boundaries").status_code == 200)
    check("GET /api/agent/invoke/audit",
          client.get("/api/agent/invoke/audit").status_code == 200)

    ok_read = client.post("/api/agent/invoke", json={"tool": "vlf.capabilities.catalog", "args": {}})
    check("只读工具直接执行", ok_read.status_code == 200 and ok_read.json().get("status") == "ok",
          str(ok_read.status_code))
    db_read = client.post("/api/agent/invoke", json={
        "tool": "vlf.db.query", "args": {"query": "list_creations", "limit": 2}})
    check("命名查询经网关可用", db_read.status_code == 200
          and db_read.json()["result"].get("readonly") is True, str(db_read.status_code))
    check("未知工具被拒", client.post("/api/agent/invoke", json={
        "tool": "os.system", "args": {}}).status_code == 404)
    check("未登记参数被拒", client.post("/api/agent/invoke", json={
        "tool": "vlf.db.query", "args": {"query": "list_creations", "sql": "DROP TABLE x"}}).status_code == 400)
    check("参数类型被拒", client.post("/api/agent/invoke", json={
        "tool": "vlf.capabilities.search", "args": {"q": 123}}).status_code == 400)
    check("缺少必填参数被拒", client.post("/api/agent/invoke", json={
        "tool": "vlf.capabilities.search", "args": {}}).status_code == 400)
    check("枚举外取值被拒", client.post("/api/agent/invoke", json={
        "tool": "vlf.workflow.run", "args": {"workflow_id": "abc", "mode": "delete_all"}}).status_code == 400)

    dry = client.post("/api/agent/invoke", json={
        "tool": "vlf.workflow.run", "args": {"workflow_id": "1715b8c78c7c"}})
    check("高危默认演练且不执行", dry.status_code == 200
          and dry.json().get("status") == "dry_run", str(dry.status_code))

    pending = client.post("/api/agent/invoke", json={
        "tool": "vlf.capabilities.refresh", "args": {}, "dry_run": False},
        headers={"X-VLF-Actor": "stage3-test"})
    check("写工具要求确认令牌", pending.status_code == 200
          and pending.json().get("status") == "confirmation_required"
          and bool(pending.json().get("confirm_token")), str(pending.status_code))
    token = pending.json().get("confirm_token", "")

    wrong_actor = client.post("/api/agent/invoke/confirm", json={"confirm_token": token},
                              headers={"X-VLF-Actor": "someone-else"})
    check("令牌绑定调用方", wrong_actor.status_code == 400
          and wrong_actor.json()["detail"]["code"] == "confirm_token_mismatch")

    db_before = digest(ROOT / "data" / "control-plane.db")
    catalog_before = load("catalog.json").get("generated_at")
    confirmed = client.post("/api/agent/invoke/confirm", json={"confirm_token": token},
                            headers={"X-VLF-Actor": "stage3-test"})
    check("确认后真实执行", confirmed.status_code == 200
          and confirmed.json().get("status") == "ok", str(confirmed.status_code))
    check("刷新后目录时间戳更新", load("catalog.json").get("generated_at") != catalog_before)
    check("业务库未被写入", digest(ROOT / "data" / "control-plane.db") == db_before)
    check("令牌一次性", client.post("/api/agent/invoke/confirm", json={"confirm_token": token},
                                  headers={"X-VLF-Actor": "stage3-test"}).status_code == 400)

    # 6) 可选共享密钥
    os.environ["VLF_AGENT_INVOKE_TOKEN"] = "stage3-secret"
    try:
        denied = client.post("/api/agent/invoke", json={"tool": "vlf.tools.list", "args": {}})
        allowed = client.post("/api/agent/invoke", json={"tool": "vlf.tools.list", "args": {}},
                              headers={"X-Agent-Token": "stage3-secret"})
        check("共享密钥拦截未授权调用", denied.status_code == 401)
        check("共享密钥允许授权调用", allowed.status_code == 200)
    finally:
        os.environ.pop("VLF_AGENT_INVOKE_TOKEN", None)

    # 7) 审计
    audit_file = AUDIT / "capability-invokes.jsonl"
    records = [json.loads(line) for line in audit_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    check("invoke 审计已记录", len(records) > 0)
    check("审计只写元数据", all(
        set(r) >= {"ts", "actor", "tool", "args_hash", "risk", "status"}
        and not any(k in r for k in ("args", "params", "result")) for r in records))
    check("确认调用被标记", any(r.get("confirmed") is True for r in records))

    # 8) MCP stdio server 冒烟
    server = MCP / "server.py"
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "ping", "params": {}},
    ]
    proc = subprocess.run([sys.executable, str(server)],
                          input="\n".join(json.dumps(m) for m in messages) + "\n",
                          cwd=str(ROOT), capture_output=True, text=True, timeout=60,
                          encoding="utf-8", errors="replace")
    replies = {}
    for line in proc.stdout.splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "id" in item:
            replies[item["id"]] = item
    check("MCP initialize", replies.get(1, {}).get("result", {}).get("protocolVersion") == "2024-11-05",
          (proc.stderr or "")[:120])
    mcp_tools = replies.get(2, {}).get("result", {}).get("tools", [])
    check("MCP tools/list 与注册表一致",
          len(mcp_tools) == len(tools_list)
          and all("inputSchema" in t for t in mcp_tools), f"{len(mcp_tools)} 个")
    check("MCP ping", 3 in replies)
    check("MCP 通知不回包", len(replies) == 3)

    # 9) 阶段 1 / 2 不退化
    for script in ("verify_stage1.py", "verify_stage2.py"):
        result = subprocess.run([sys.executable, str(ROOT / "agent" / "scripts" / script)],
                                cwd=str(ROOT), capture_output=True, text=True,
                                encoding="utf-8", errors="replace")
        check(f"{script} 全绿", result.returncode == 0,
              (result.stdout or result.stderr).strip().splitlines()[-1][:120])

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"=== 结果：{passed}/{len(RESULTS)} 通过，失败 {failed} ===")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
