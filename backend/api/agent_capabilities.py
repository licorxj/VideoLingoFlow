# -*- coding: utf-8 -*-
"""阶段 2：通用智能体能力目录（只读）API。

设计约束（见 agent/capabilities/boundaries.json）：
- 只提供查询与认知，不提供任何 invoke / 业务写入；
- 数据库查询只接受命名查询白名单，绝不接受任意 SQL；
- 表名/列名来自白名单与 PRAGMA，过滤值参数化，连接使用 SQLite 只读 URI；
- 唯一允许的写入是查询审计日志。
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from agent.paths import asset_root
from backend.control_plane.database import database_path

router = APIRouter()
CAP = asset_root("capabilities")
INSTRUCTIONS = asset_root("instructions")


def _load(rel: str) -> Any:
    path = CAP / rel
    if not path.is_file():
        raise HTTPException(status_code=503, detail={
            "code": "capability_catalog_missing",
            "message": f"能力目录尚未生成：{path.name}；请运行 python agent/scripts/build_capability_catalog.py",
        })
    with path.open("r", encoding="utf-8-sig") as fh:
        return json.load(fh)


def _audit(query: str, table: str, row_count: int) -> None:
    log = asset_root("data") / "audit" / "capability-queries.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    record = {"ts": int(time.time() * 1000), "query": query, "table": table, "rows": row_count}
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


# ---- 目录与认知 ----
@router.get("/capabilities")
async def get_catalog() -> dict[str, Any]:
    """返回能力目录摘要（渐进披露第一层）。"""
    return _load("catalog.json")


@router.get("/capabilities/search")
async def search_capabilities(q: str = "", limit: int = Query(default=20, ge=1, le=100)) -> dict[str, Any]:
    """按关键字检索节点 / 路由 / 表 / 命名查询 / 工作流模板。"""
    keyword = q.strip().lower()
    if not keyword:
        return {"q": q, "count": 0, "results": []}
    results: list[dict[str, Any]] = []

    for node in _load("nodes/index.json")["nodes"]:
        haystack = f"{node['id']} {node['name']} {node.get('description', '')}".lower()
        if keyword in haystack:
            results.append({"id": f"node:{node['id']}", "kind": "node",
                            "label": node["name"], "category": node["category"]})

    for route in _load("api/routes.json")["routes"]:
        haystack = f"{route['method']} {route['path']} {route.get('summary', '')}".lower()
        if keyword in haystack:
            results.append({"id": route["id"], "kind": "route",
                            "label": f"{route['method']} {route['path']}"})

    schema = _load("db/schema.json")
    for table in schema["allowed_tables"]:
        if keyword in table.lower():
            results.append({"id": f"table:{table}", "kind": "table", "label": table})

    for query in _load("db/queries.json")["queries"]:
        haystack = f"{query['id']} {query.get('description', '')}".lower()
        if keyword in haystack:
            results.append({"id": f"query:{query['id']}", "kind": "query", "label": query["id"]})

    for template in _load("workflows/templates.json")["templates"]:
        haystack = f"{template['id']} {template['name']} {template.get('description', '')}".lower()
        if keyword in haystack:
            results.append({"id": f"template:{template['id']}", "kind": "template",
                            "label": template["name"]})

    for family in _load("models/routes.json")["interface_families"]:
        if keyword in family["family"].lower():
            results.append({"id": f"family:{family['family']}", "kind": "family",
                            "label": family["family"]})

    return {"q": q, "count": len(results), "results": results[:limit]}


@router.get("/capabilities/nodes/categories")
async def get_node_categories() -> dict[str, Any]:
    return _load("nodes/categories.json")


@router.get("/capabilities/nodes/category/{category}")
async def get_nodes_by_category(category: str) -> dict[str, Any]:
    for item in _load("nodes/categories.json")["categories"]:
        if item["id"] == category or Path(item["file"]).stem == category:
            return _load("nodes/" + item["file"])
    raise HTTPException(status_code=404, detail={"code": "category_not_found", "message": category})


@router.get("/capabilities/{capability_id:path}")
async def get_capability(capability_id: str) -> dict[str, Any]:
    """按能力 ID 查单项：node: / route: / table: / query: / template: / family: 。"""
    kind, _, value = capability_id.partition(":")
    if not value:
        raise HTTPException(status_code=400, detail={
            "code": "invalid_capability_id",
            "message": "格式应为 node:<id> / route:<METHOD> <path> / table:<name> / query:<id> / template:<id> / family:<name>",
        })

    if kind == "node":
        entry = next((n for n in _load("nodes/index.json")["nodes"] if n["id"] == value), None)
        if not entry:
            raise HTTPException(status_code=404, detail={"code": "node_not_found", "message": value})
        for category in _load("nodes/categories.json")["categories"]:
            if category["id"] == entry["category"]:
                group = _load("nodes/" + category["file"])
                return next((n for n in group["nodes"] if n["id"] == value), entry)
        return entry

    if kind == "route":
        return next((r for r in _load("api/routes.json")["routes"] if r["id"] == capability_id), {}) or \
            _not_found(capability_id)

    if kind == "table":
        schema = _load("db/schema.json")
        if value not in schema["tables"]:
            _not_found(capability_id)
        return {"id": f"table:{value}", "name": value, **schema["tables"][value]}

    if kind == "query":
        spec = next((q for q in _load("db/queries.json")["queries"] if q["id"] == value), None)
        return spec or _not_found(capability_id)

    if kind == "template":
        spec = next((t for t in _load("workflows/templates.json")["templates"] if t["id"] == value), None)
        return spec or _not_found(capability_id)

    if kind == "family":
        spec = next((f for f in _load("models/routes.json")["interface_families"]
                     if f["family"] == value), None)
        return spec or _not_found(capability_id)

    raise HTTPException(status_code=400, detail={"code": "unknown_capability_kind", "message": kind})


def _not_found(capability_id: str):
    raise HTTPException(status_code=404, detail={"code": "capability_not_found", "message": capability_id})


@router.get("/boundaries")
async def get_boundaries() -> dict[str, Any]:
    return _load("boundaries.json")


@router.get("/instructions")
async def get_instructions() -> dict[str, Any]:
    path = INSTRUCTIONS / "capability-index.md"
    if not path.is_file():
        raise HTTPException(status_code=503, detail={"code": "instructions_missing", "message": str(path)})
    return {"path": str(path), "content": path.read_text(encoding="utf-8")}


@router.get("/db/schema")
async def get_db_schema() -> dict[str, Any]:
    return _load("db/schema.json")


@router.get("/db/queries")
async def get_named_queries() -> dict[str, Any]:
    return _load("db/queries.json")


# ---- 只读命名查询 ----
class QueryRequest(BaseModel):
    query: str = Field(..., max_length=80)
    params: dict[str, Any] = Field(default_factory=dict)
    limit: int = Field(default=20, ge=1, le=50)
    offset: int = Field(default=0, ge=0)


@router.post("/db/query")
async def run_named_query(request: QueryRequest) -> dict[str, Any]:
    boundaries = _load("boundaries.json")
    database = boundaries["database"]
    if database.get("allow_raw_sql") or not database.get("named_queries_only"):
        raise HTTPException(status_code=403, detail={
            "code": "raw_sql_forbidden", "message": "能力边界禁止任意 SQL",
        })

    queries = _load("db/queries.json")
    spec = next((q for q in queries["queries"] if q["id"] == request.query), None)
    if not spec:
        raise HTTPException(status_code=400, detail={
            "code": "unknown_named_query", "message": request.query,
        })
    table = spec["table"]
    if table not in queries.get("allowed_tables", []) or table in database["denied_tables"]:
        raise HTTPException(status_code=403, detail={"code": "table_not_allowed", "message": table})

    db_file: Path = database_path()
    try:
        conn = sqlite3.connect(db_file.as_uri() + "?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            columns = [row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')]
            denied = set(database["denied_columns"])
            selected = [name for name in columns if name not in denied]
            if not selected:
                raise HTTPException(status_code=403, detail={
                    "code": "no_visible_columns", "message": table,
                })

            clauses: list[str] = []
            values: list[Any] = []
            for key, value in (request.params or {}).items():
                if key not in spec.get("filters", []) or key not in selected:
                    raise HTTPException(status_code=400, detail={
                        "code": "filter_not_allowed", "message": key,
                    })
                if not isinstance(value, (str, int, float, bool)) or value is None:
                    raise HTTPException(status_code=400, detail={
                        "code": "invalid_filter_value", "message": key,
                    })
                clauses.append(f'"{key}" = ?')
                values.append(value)
            if "deleted_at" in columns:
                clauses.append("deleted_at IS NULL")

            quoted = ", ".join(f'"{name}"' for name in selected)
            sql = f'SELECT {quoted} FROM "{table}"'
            if clauses:
                sql += " WHERE " + " AND ".join(clauses)
            order_by = spec.get("order_by")
            if order_by and order_by in selected:
                sql += f' ORDER BY "{order_by}" DESC'
            limit = min(request.limit, int(database["max_limit"]))
            sql += " LIMIT ? OFFSET ?"
            values.extend([limit, request.offset])
            rows = [dict(row) for row in conn.execute(sql, values).fetchall()]
        finally:
            conn.close()
    except HTTPException:
        raise
    except sqlite3.Error as exc:
        raise HTTPException(status_code=503, detail={
            "code": "capability_db_unavailable", "message": str(exc)[:300],
        })

    _audit(request.query, table, len(rows))
    return {"query": request.query, "table": table, "rows": rows,
            "count": len(rows), "limit": limit, "offset": request.offset, "readonly": True}
