# -*- coding: utf-8 -*-
"""从项目真实数据源生成只读能力目录快照（阶段 2 建立，阶段 3 起含工具注册表）。

所有产出都是**静态 JSON / Markdown**，不含密钥、不含请求体 schema、不含业务写入能力。
用法：
    python agent/scripts/build_capability_catalog.py --dry-run
    python agent/scripts/build_capability_catalog.py
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.paths import asset_root  # noqa: E402

CAP = asset_root("capabilities")
INSTRUCTIONS = asset_root("instructions")
AUDIT = asset_root("data") / "audit"
_DRY_RUN = False


def read_json(path: Path):
    # 部分历史配置文件带 UTF-8 BOM，utf-8-sig 可同时兼容有无 BOM
    with path.open("r", encoding="utf-8-sig") as fh:
        return json.load(fh)


def write_json(path: Path, data) -> None:
    if _DRY_RUN:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8") + b"\n")


def slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(value or "uncategorized")) or "uncategorized"


def build_nodes(boundaries: dict) -> dict:
    from backend.config.builtin_node_types import get_builtin_node_types

    nodes = get_builtin_node_types()
    entries = []
    for node in nodes:
        fields = []
        for field in (node.get("configFields") or []):
            if not isinstance(field, dict):
                continue
            fields.append({
                "key": field.get("key"),
                "label": field.get("label"),
                "type": field.get("type"),
                "apiEndpoint": field.get("apiEndpoint"),
            })
        entries.append({
            "id": node.get("id"),
            "name": node.get("name"),
            "category": node.get("category"),
            "description": node.get("description") or "",
            "execution_domain": node.get("execution_domain"),
            "inputs": [{k: port.get(k) for k in ("id", "label", "type", "required")}
                       for port in (node.get("inputs") or []) if isinstance(port, dict)],
            "outputs": [{k: port.get(k) for k in ("id", "label", "type")}
                        for port in (node.get("outputs") or []) if isinstance(port, dict)],
            "config_fields": fields,
        })

    write_json(CAP / "nodes" / "index.json", {
        "schema_version": "1.0",
        "count": len(entries),
        "nodes": [{"id": e["id"], "name": e["name"], "category": e["category"],
                   "description": e["description"]} for e in entries],
        "sources": ["backend/config/builtin_node_types.py::get_builtin_node_types()"],
    })

    by_category: dict[str, list] = {}
    for entry in entries:
        by_category.setdefault(str(entry.get("category") or "uncategorized"), []).append(entry)
    category_files: dict[str, str] = {}
    used: set[str] = set()
    for category, items in sorted(by_category.items()):
        name = slug(category)
        while name in used:
            name += "_"
        used.add(name)
        filename = f"{name}.json"
        category_files[category] = f"by-category/{filename}"
        write_json(CAP / "nodes" / "by-category" / filename, {
            "schema_version": "1.0", "category": category, "count": len(items), "nodes": items,
        })

    write_json(CAP / "nodes" / "categories.json", {
        "schema_version": "1.0",
        "count": len(by_category),
        "categories": [{"id": key, "count": len(value), "file": category_files[key]}
                       for key, value in sorted(by_category.items())],
    })
    return {"nodes": len(entries), "node_categories": len(by_category),
            "category_files": category_files, "by_category": by_category}


def build_api(boundaries: dict) -> dict:
    warnings.filterwarnings("ignore", message="Duplicate Operation ID")
    from backend.main import app

    spec = app.openapi()
    excluded = tuple(boundaries["api"]["excluded_prefixes"])
    methods = {"get", "post", "put", "patch", "delete", "head", "options"}
    routes = []
    for path, operations in spec.get("paths", {}).items():
        if any(path.startswith(prefix) for prefix in excluded):
            continue
        for method, operation in operations.items():
            if method.lower() not in methods or not isinstance(operation, dict):
                continue
            routes.append({
                "id": f"route:{method.upper()} {path}",
                "method": method.upper(),
                "path": path,
                "summary": operation.get("summary") or "",
                "tags": operation.get("tags") or [],
                "readonly": method.upper() == "GET",
            })
    routes.sort(key=lambda item: (item["path"], item["method"]))
    write_json(CAP / "api" / "routes.json", {
        "schema_version": "1.0",
        "count": len(routes),
        "excluded_prefixes": list(excluded),
        "note": "只登记 method/path/summary/tags；不导出请求体、响应体 schema 与任何示例值。",
        "routes": routes,
    })
    return {"api_routes": len(routes), "routes": routes}


def build_db(boundaries: dict) -> dict:
    from backend.control_plane.models import Base

    denied_tables = set(boundaries["database"]["denied_tables"])
    denied_columns = set(boundaries["database"]["denied_columns"])
    tables: dict[str, dict] = {}
    for name, table in sorted(Base.metadata.tables.items()):
        if name in denied_tables:
            continue
        columns = [column for column in table.columns if column.name not in denied_columns]
        tables[name] = {
            "columns": [{"name": column.name, "type": str(column.type),
                         "primary_key": bool(column.primary_key)} for column in columns],
            "primary_key": [column.name for column in table.primary_key.columns
                            if column.name not in denied_columns],
            "soft_delete": "deleted_at" in table.columns,
        }
    allowed = sorted(tables)
    write_json(CAP / "db" / "schema.json", {
        "schema_version": "1.0",
        "count": len(tables),
        "excluded_tables": sorted(denied_tables),
        "tables": tables,
        "allowed_tables": allowed,
    })

    queries_file = CAP / "db" / "queries.json"
    queries = read_json(queries_file)
    valid = []
    for query in queries.get("queries", []):
        table = query.get("table")
        if table not in allowed:
            continue
        columns = {column["name"] for column in tables[table]["columns"]}
        valid.append({
            **query,
            "filters": [name for name in query.get("filters", []) if name in columns],
            "order_by": query.get("order_by") if query.get("order_by") in columns else None,
        })
    queries["queries"] = valid
    queries["allowed_tables"] = allowed
    write_json(queries_file, queries)
    return {"db_tables": len(tables), "named_queries": len(valid), "allowed_tables": allowed}


def build_workflows() -> dict:
    directory = ROOT / "backend" / "config" / "workflows"
    templates = []
    if directory.is_dir():
        for path in sorted(directory.glob("*.json")):
            try:
                data = read_json(path)
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            raw_nodes = data.get("nodes") or data.get("steps") or []
            node_types = sorted({str(node.get("type") or node.get("node_type"))
                                 for node in raw_nodes
                                 if isinstance(node, dict) and (node.get("type") or node.get("node_type"))})
            templates.append({
                "id": path.stem,
                "file": f"backend/config/workflows/{path.name}",
                "name": data.get("name") or path.stem,
                "description": data.get("description") or "",
                "node_count": len(raw_nodes),
                "node_types": node_types,
            })
    write_json(CAP / "workflows" / "templates.json", {
        "schema_version": "1.0",
        "count": len(templates),
        "submit_endpoint": "backend.control_plane.workflow_runtime.submit_workflow",
        "note": "仅登记模板元数据；执行入口统一走 /api/agent/invoke 的 vlf.workflow.run（需确认）。",
        "templates": templates,
    })
    return {"workflow_templates": len(templates)}


def build_models(boundaries: dict) -> dict:
    from backend.config.config_manager import config

    step_models = config.get("llm.step_models") or {}
    if not isinstance(step_models, dict):
        step_models = {}
    router = {"available": False, "tables": []}
    router_db = ROOT / "thirdparty" / "QM-LocalRouter" / "backend" / "data" / "app.db"
    if router_db.is_file():
        try:
            conn = sqlite3.connect(router_db.as_uri() + "?mode=ro", uri=True, timeout=5)
            existing = {row[0] for row in conn.execute(
                "select name from sqlite_master where type=?", ("table",))}
            conn.close()
            router = {
                "available": True,
                "tables": [name for name in ("strategies", "strategy_rules", "providers", "models")
                           if name in existing],
                "note": "只登记策略/模型表名；api_keys、request_logs 与 .encryption_key 永不进入能力目录",
            }
        except sqlite3.Error:
            pass

    families = []
    for path in sorted((ROOT / "backend" / "config").glob("*_interfaces.json")):
        try:
            data = read_json(path)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            items = data.get("interfaces") or []
        else:
            items = data if isinstance(data, list) else []
        if not isinstance(items, list):
            items = []
        families.append({
            "family": path.stem.replace("_interfaces", ""),
            "config_file": f"backend/config/{path.name}",
            "count": len(items),
            "entries": [{"id": item.get("id"), "name": item.get("name"),
                         "enabled": bool(item.get("enabled"))}
                        for item in items if isinstance(item, dict)],
        })

    payload = {
        "schema_version": "1.0",
        "llm": {
            "use_router": bool(config.get("llm.use_router")),
            "router_url": str(config.get("llm.router_url") or ""),
            "enable_step_models": bool(config.get("llm.enable_step_models")),
            "step_models": {str(k): str(v) for k, v in step_models.items()},
        },
        "entrypoints": {
            "chat": "backend.llm.llm_client.get_llm_client().chat(step_name, prompt, ...)",
            "direct": "backend.llm.direct_router.get_direct_router().forward(step_name, body)",
        },
        "router_db": router,
        "interface_families": families,
        "excluded_keys": boundaries["models"]["excluded_keys"],
        "note": "所有密钥字段与密钥引用均不解析、不回显。",
    }
    write_json(CAP / "models" / "routes.json", payload)
    return {"interface_families": len(families), "step_models": len(step_models)}


def build_instructions(summary: dict, node_info: dict, db_info: dict, boundaries: dict) -> None:
    if _DRY_RUN:
        return
    categories = node_info["by_category"]
    lines = [
        f"# 项目能力目录（自动生成 · 阶段 {int(boundaries.get('stage', 2))}）",
        "",
        "> 本文件由 `agent/scripts/build_capability_catalog.py` 生成，请勿手工编辑。",
        "> 数量均为脚本实测值，禁止硬编码旧数字；如需更新请重跑生成脚本。",
        "",
        "## 1. 使用原则",
        "",
        "1. **优先调用本项目能力**：节点 / 工作流模板 / 命名查询 / 项目 API；项目未覆盖时才使用通用工具。",
        "2. **渐进披露**：先读 `agent/capabilities/catalog.json` 摘要，再按需加载分片，不要一次载入全量。",
        f"3. **受控调用**：能力目录只读；工具调用只经 `/api/agent/invoke` 白名单（invoke_enabled={boundaries['api']['invoke_enabled']}）；严禁任意 SQL；`boundaries.json` 是硬约束。",
        "4. **凭据禁区**：鉴权 / 订阅 / 付费 / 密钥相关数据一律不读取、不推导、不回显。",
        "",
        "## 2. 目录规模",
        "",
        "| 类别 | 数量 | 索引 |",
        "|---|---:|---|",
        f"| 节点 | {summary['nodes']} | `capabilities/nodes/index.json` |",
        f"| 节点分组 | {summary['node_categories']} | `capabilities/nodes/categories.json` |",
        f"| HTTP 路由 | {summary['api_routes']} | `capabilities/api/routes.json` |",
        f"| 可查询数据表 | {summary['db_tables']} | `capabilities/db/schema.json` |",
        f"| 只读命名查询 | {summary['named_queries']} | `capabilities/db/queries.json` |",
        f"| 工作流模板 | {summary['workflow_templates']} | `capabilities/workflows/templates.json` |",
        f"| 接口族 | {summary['interface_families']} | `capabilities/models/routes.json` |",
        "",
        "## 3. 节点分组",
        "",
        "| 分组 | 节点数 | 分片 |",
        "|---|---:|---|",
    ]
    for key, items in sorted(categories.items()):
        lines.append(f"| `{key}` | {len(items)} | `capabilities/nodes/{node_info['category_files'][key]}` |")
    lines += [
        "",
        "## 4. 数据库（只读）",
        "",
        f"允许查询的表：`{'`, `'.join(db_info['allowed_tables'])}`。",
        "",
        "查询方式：`POST /api/agent/db/query`，body 只能是 `{query, params, limit, offset}`；",
        "`query` 必须来自 `db/queries.json` 白名单，**不接受任何 SQL 字符串**。",
        "",
        "## 5. 模型路由",
        "",
        "- 配置来自 `backend/config/config.yaml` 的 `llm.*`（密钥字段已排除）。",
        "- 策略/供应商/模型来自 QM-LocalRouter SQLite，能力目录只登记表结构摘要。",
        "- 调用入口：`get_llm_client().chat(...)` 或 `get_direct_router().forward(...)`。",
        "",
        "## 6. 能力 ID 格式",
        "",
        "- `node:<id>`、`route:<METHOD> <path>`、`table:<name>`、`query:<id>`、`template:<id>`、`family:<name>`",
        "- 通过 `GET /api/agent/capabilities/{id}` 查询单项；URL 中冒号与空格需编码。",
        "",
        "## 7. 边界与 invoke",
        "",
        f"- 目录模式：`{boundaries['mode']}`；`allow_raw_sql={boundaries['database']['allow_raw_sql']}`；`invoke_enabled={boundaries['api']['invoke_enabled']}`。",
        f"- 单查询上限 {boundaries['database']['max_limit']} 行；审计日志：查询 `{boundaries['audit']['path']}`、调用 `{boundaries['audit']['invoke_path']}`。",
        f"- vlf.* 工具：`capabilities/tools/index.json`（{len(read_json(CAP / 'tools' / 'index.json')['tools'])} 个）；入口 `GET /api/agent/tools` 与 `POST /api/agent/invoke`。",
        f"- 写/高危工具需一次性确认令牌（TTL {boundaries['invoke']['confirm_token']['ttl_seconds']}s）与演练；审计只记元数据，不记参数值。",
        "",
    ]
    target = INSTRUCTIONS / "capability-index.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes("\n".join(lines).encode("utf-8") + b"\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="生成只读能力目录快照（阶段 2+）")
    parser.add_argument("--dry-run", action="store_true", help="只统计，不写任何文件")
    args = parser.parse_args()

    global _DRY_RUN
    _DRY_RUN = args.dry_run
    boundaries = read_json(CAP / "boundaries.json")
    node_info = build_nodes(boundaries)
    api_info = build_api(boundaries)
    db_info = build_db(boundaries)
    workflow_info = build_workflows()
    model_info = build_models(boundaries)
    tools_index = read_json(CAP / "tools" / "index.json")

    summary = {
        "nodes": node_info["nodes"],
        "node_categories": node_info["node_categories"],
        "api_routes": api_info["api_routes"],
        "db_tables": db_info["db_tables"],
        "named_queries": db_info["named_queries"],
        "workflow_templates": workflow_info["workflow_templates"],
        "interface_families": model_info["interface_families"],
    }
    catalog = {
        "schema_version": "1.0",
        "stage": int(boundaries.get("stage", 2)),
        "mode": "read_only",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "event_protocol": "ag-ui",
        "summary": summary,
        "policy": {
            "prefer_project_capabilities": True,
            "fallback_to_general_tools": True,
            "progressive_disclosure": True,
        },
        "sections": {
            "nodes": {"index": "nodes/index.json", "count": summary["nodes"],
                      "note": "分组详情见 nodes/categories.json 与 nodes/by-category/"},
            "api": {"index": "api/routes.json", "count": summary["api_routes"],
                    "note": "敏感前缀已排除；仅 method/path/summary/tags"},
            "db": {"index": "db/schema.json", "count": summary["db_tables"],
                   "note": "只读命名查询白名单见 db/queries.json"},
            "workflows": {"index": "workflows/templates.json", "count": summary["workflow_templates"],
                          "note": "执行入口统一走 /api/agent/invoke 的 vlf.workflow.run（需确认）"},
            "models": {"index": "models/routes.json", "count": model_info["step_models"],
                       "note": "模型路由与接口族，密钥字段已排除"},
            "tools": {"index": "tools/index.json", "count": len(tools_index["tools"]),
                      "note": "vlf.* 原生工具注册表；受控 invoke 网关唯一真源"},
        },
        "boundaries": "boundaries.json",
        "schema": "schema.json",
        "instructions": "../instructions/capability-index.md",
        "capability_id_formats": [
            "node:<id>", "route:<METHOD> <path>", "table:<name>",
            "query:<id>", "template:<id>", "family:<name>", "tool:<name>",
        ],
    }
    write_json(CAP / "catalog.json", catalog)
    build_instructions(summary, node_info, db_info, boundaries)
    if not args.dry_run:
        AUDIT.mkdir(parents=True, exist_ok=True)
        marker = AUDIT / ".gitkeep"
        if not marker.is_file():
            marker.write_text("能力查询审计日志目录占位（日志内容不入库）。\n", encoding="utf-8")

    print(f"=== 阶段 {int(boundaries.get('stage', 2))} 能力目录"
          + ("（DRY-RUN，未写入）" if args.dry_run else "已生成") + " ===")
    for key, value in summary.items():
        print(f"  {key}: {value}")
    print(f"  输出根目录：{CAP}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
