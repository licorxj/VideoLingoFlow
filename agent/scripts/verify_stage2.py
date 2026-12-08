# -*- coding: utf-8 -*-
"""阶段 2 回归验证：能力目录、能力边界、脱敏、只读查询与阶段 1 不退化。

用法：python agent/scripts/verify_stage2.py
退出码 0 表示全部通过。不启动 Pi CLI，不写任何业务数据。
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.paths import asset_root  # noqa: E402

CAP = asset_root("capabilities")
INSTRUCTIONS = asset_root("instructions")
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


def load(rel: str):
    with (CAP / rel).open("r", encoding="utf-8-sig") as fh:
        return json.load(fh)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    print("=== 阶段 2 回归验证 ===")

    # 1) 资产完整性
    required = [
        "catalog.json", "schema.json", "boundaries.json", "nodes/index.json",
        "nodes/categories.json", "api/routes.json", "db/schema.json",
        "db/queries.json", "workflows/templates.json", "models/routes.json",
        "tools/index.json",
    ]
    for rel in required:
        check(f"资产 {rel}", (CAP / rel).is_file())
    check("认知索引已生成", (INSTRUCTIONS / "capability-index.md").is_file()
          and "自动生成" in (INSTRUCTIONS / "capability-index.md").read_text(encoding="utf-8"))
    check("节点分组分片齐全", len(list((CAP / "nodes" / "by-category").glob("*.json"))) == 24,
          f"{len(list((CAP / 'nodes' / 'by-category').glob('*.json')))} 个")
    check("审计目录占位", (asset_root("data") / "audit" / ".gitkeep").is_file())

    catalog = load("catalog.json")
    boundaries = load("boundaries.json")
    schema = load("db/schema.json")
    queries = load("db/queries.json")
    routes = load("api/routes.json")
    templates = load("workflows/templates.json")
    models = load("models/routes.json")
    node_index = load("nodes/index.json")

    # 2) 与真实数据源一致
    from backend.config.builtin_node_types import get_builtin_node_types
    from backend.control_plane.models import Base
    check("catalog.stage>=2 / read_only",
          catalog.get("stage", 0) >= 2 and catalog.get("mode") == "read_only")
    check("节点数与真源一致", catalog["summary"]["nodes"] == len(get_builtin_node_types()),
          str(catalog["summary"]["nodes"]))
    check("分组数与分片一致", catalog["summary"]["node_categories"] == load("nodes/categories.json")["count"])
    check("表数 = 全部表 - 排除表",
          catalog["summary"]["db_tables"] == len(Base.metadata.tables) - len(boundaries["database"]["denied_tables"]),
          str(catalog["summary"]["db_tables"]))
    check("路由数与快照一致", catalog["summary"]["api_routes"] == routes["count"])
    check("命名查询数一致", catalog["summary"]["named_queries"] == len(queries["queries"]))
    check("模板数与磁盘一致",
          catalog["summary"]["workflow_templates"] ==
          len(list((ROOT / "backend" / "config" / "workflows").glob("*.json"))))
    check("接口族覆盖 7 类", len(models["interface_families"]) == 7,
          ",".join(f["family"] for f in models["interface_families"]))

    # 3) 边界与脱敏
    check("边界：禁止任意 SQL", boundaries["database"]["allow_raw_sql"] is False)
    check("边界：仅命名查询", boundaries["database"]["named_queries_only"] is True)
    # 阶段 3 起允许开启 invoke，但必须满足受控约束；阶段 2 关闭时同样通过
    invoke_on = boundaries["api"]["invoke_enabled"] is True
    check("invoke 开启则必须受控",
          (not invoke_on) or (
              boundaries["invoke"]["allowed_tools_only"] is True
              and boundaries["invoke"]["allow_arbitrary_target"] is False
              and boundaries["escalation"]["high_risk_requires_confirmation"] is True
          ))
    denied_tables = set(boundaries["database"]["denied_tables"])
    check("db/schema 不含敏感表", not (set(schema["tables"]) & denied_tables))
    denied_columns = set(boundaries["database"]["denied_columns"])
    leaked_cols = [f"{name}.{col['name']}" for name, info in schema["tables"].items()
                   for col in info["columns"] if col["name"] in denied_columns]
    check("db/schema 不含敏感列", not leaked_cols, ",".join(leaked_cols[:3]))
    bad_queries = [q["id"] for q in queries["queries"]
                   if q["table"] in denied_tables or q["table"] not in schema["allowed_tables"]]
    check("命名查询全部指向允许表", not bad_queries, ",".join(bad_queries))
    sensitive_routes = [r["path"] for r in routes["routes"]
                        if any(r["path"].startswith(p) for p in boundaries["api"]["excluded_prefixes"])]
    check("API 快照无敏感前缀", not sensitive_routes, str(len(sensitive_routes)))
    check("模型路由不含密钥键", not any(
        key in json.dumps(models["llm"], ensure_ascii=False).lower()
        for key in ("router_api_key", "api_key", "secret")))
    secret_pattern = re.compile(r"secret://[A-Za-z0-9_]{3,}|sk-[A-Za-z0-9]{12,}")
    policy_files = {"boundaries.json", "schema.json"}
    leaks = []
    for path in CAP.rglob("*.json"):
        if path.name in policy_files:
            continue
        if secret_pattern.search(path.read_text(encoding="utf-8-sig")):
            leaks.append(path.name)
    check("目录无凭据引用/明文密钥", not leaks, ",".join(leaks[:3]))
    registry = load("tools/index.json")
    check("工具清单与边界一致",
          registry["invoke_enabled"] == invoke_on
          and all(t["name"].startswith("vlf.") for t in registry["tools"])
          and all(t["requires_confirmation"] for t in registry["tools"]
                  if t["risk"] in ("write", "high_risk"))
          and all(not t["requires_confirmation"] for t in registry["tools"]
                  if t["risk"] == "read"))

    # 4) HTTP 契约
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.api import agent_capabilities, agent_providers
    app = FastAPI()
    app.include_router(agent_capabilities.router, prefix="/api/agent")
    app.include_router(agent_providers.router, prefix="/api/agents")
    client = TestClient(app)

    endpoints = [
        "/api/agent/capabilities", "/api/agent/capabilities/search?q=translat",
        "/api/agent/capabilities/nodes/categories", "/api/agent/boundaries",
        "/api/agent/instructions", "/api/agent/db/schema", "/api/agent/db/queries",
        "/api/agents/providers",
    ]
    for endpoint in endpoints:
        response = client.get(endpoint)
        check(f"GET {endpoint}", response.status_code == 200, str(response.status_code))

    first_category = load("nodes/categories.json")["categories"][0]["id"]
    check("GET 分组节点", client.get(f"/api/agent/capabilities/nodes/category/{first_category}").status_code == 200)
    first_node = node_index["nodes"][0]["id"]
    detail = client.get(f"/api/agent/capabilities/node:{first_node}")
    check("GET node:<id> 含端口", detail.status_code == 200 and "inputs" in detail.json())
    check("GET table:<name>", client.get("/api/agent/capabilities/table:cp_creations").status_code == 200)
    check("GET query:<id>", client.get("/api/agent/capabilities/query:list_creations").status_code == 200)
    first_template = templates["templates"][0]["id"]
    check("GET template:<id>", client.get(f"/api/agent/capabilities/template:{first_template}").status_code == 200)
    check("GET family:<name>", client.get("/api/agent/capabilities/family:tts").status_code == 200)
    check("检索有结果", client.get("/api/agent/capabilities/search?q=translat").json()["count"] > 0)

    # 5) 只读命名查询安全
    db_path = ROOT / "data" / "control-plane.db"
    before = digest(db_path) if db_path.is_file() else ""
    ok_query = client.post("/api/agent/db/query", json={"query": "list_creations", "limit": 3})
    check("合法命名查询", ok_query.status_code == 200 and ok_query.json().get("readonly") is True,
          str(ok_query.status_code))
    if ok_query.status_code == 200:
        rows = ok_query.json()["rows"]
        check("返回行不含敏感列", all(not (set(row) & denied_columns) for row in rows))
    check("未知查询被拒", client.post("/api/agent/db/query", json={"query": "DROP TABLE x"}).status_code == 400)
    check("缺少 query 被拒", client.post("/api/agent/db/query", json={"limit": 1}).status_code == 422)
    check("超限 limit 被拒",
          client.post("/api/agent/db/query", json={"query": "list_creations", "limit": 999}).status_code == 422)
    check("非法 filter 被拒", client.post(
        "/api/agent/db/query", json={"query": "list_creations", "params": {"password_hash": "x"}}
    ).status_code == 400)
    injection = client.post("/api/agent/db/query", json={
        "query": "list_creations", "sql": "DROP TABLE cp_creations", "limit": 1})
    check("任意 SQL 字段被忽略", injection.status_code == 200 and "sql" not in injection.json())
    check("业务库未被写入", digest(db_path) == before if before else True)
    audit = asset_root("data") / "audit" / "capability-queries.jsonl"
    check("审计日志已记录", audit.is_file() and audit.stat().st_size > 0)

    # 6) 阶段 1 不退化
    from agent import paths
    check("阶段 1 资产路径未退化", str(paths.resolve("skills")).replace("\\", "/").endswith("agent/skills"))
    new_runtime = paths.asset_root("runtime") / "pi"
    runtime_now = paths.runtime_root()
    check("runtime 解析优先新目录",
          (runtime_now == new_runtime) if new_runtime.is_dir()
          else str(runtime_now).replace("\\", "/").endswith("thirdparty/pi"))
    index_hash = digest(INSTRUCTIONS / "capability-index.md")
    import subprocess
    migration = subprocess.run(
        [sys.executable, str(ROOT / "agent" / "scripts" / "migrate_stage1.py"), "--dry-run"],
        cwd=str(ROOT), capture_output=True, text=True)
    check("阶段 1 迁移脚本可用", migration.returncode == 0,
          (migration.stderr or "")[:120])
    check("迁移脚本不覆盖认知索引",
          digest(INSTRUCTIONS / "capability-index.md") == index_hash)

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"=== 结果：{passed}/{len(RESULTS)} 通过，失败 {failed} ===")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
