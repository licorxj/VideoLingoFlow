import json
import sqlite3
import time
from pathlib import Path
from typing import Any


class PiSessionStore:
    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA busy_timeout=5000")
            self._init_schema(db)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    def _init_schema(self, db: sqlite3.Connection) -> None:
        """确保数据表存在（幂等，可在清库等场景下重建）。"""
        db.execute("CREATE TABLE IF NOT EXISTS pi_sessions (project_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, cwd TEXT NOT NULL, session_dir TEXT NOT NULL, created_at REAL NOT NULL, last_activity REAL NOT NULL, message_count INTEGER NOT NULL DEFAULT 0, closed INTEGER NOT NULL DEFAULT 0, messages_json TEXT NOT NULL DEFAULT '[]')")
        db.execute("CREATE TABLE IF NOT EXISTS pi_session_history (id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL, session_id TEXT NOT NULL, cwd TEXT NOT NULL DEFAULT '', session_dir TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, closed_at REAL NOT NULL, message_count INTEGER NOT NULL DEFAULT 0, messages_json TEXT NOT NULL DEFAULT '[]')")
        db.execute("CREATE TABLE IF NOT EXISTS pi_settings (key TEXT PRIMARY KEY, value_json TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS pi_assistants (assistant_id TEXT PRIMARY KEY, config_json TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS pi_integrations (kind TEXT NOT NULL, item_id TEXT NOT NULL, name TEXT NOT NULL, path TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(kind, item_id))")
        db.execute("CREATE TABLE IF NOT EXISTS pi_agent_templates (id TEXT PRIMARY KEY, name TEXT NOT NULL, icon TEXT NOT NULL DEFAULT 'Bot', category TEXT NOT NULL DEFAULT '通用', description TEXT NOT NULL DEFAULT '', system_prompt TEXT NOT NULL DEFAULT '', suggestions_json TEXT NOT NULL DEFAULT '[]', model TEXT NOT NULL DEFAULT '', builtin INTEGER NOT NULL DEFAULT 0, sort_order INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS pi_agent_studio (agent_id TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', preset_id TEXT NOT NULL DEFAULT '', system_prompt TEXT NOT NULL DEFAULT '', backend_id TEXT NOT NULL DEFAULT 'pi', project_id TEXT NOT NULL DEFAULT '', session_id TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '', seq INTEGER NOT NULL DEFAULT 0, config_json TEXT NOT NULL DEFAULT '{}', messages_json TEXT NOT NULL DEFAULT '[]', events_json TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT '就绪', created_at REAL NOT NULL, updated_at REAL NOT NULL)")
        # 长期记忆：跨会话可检索的事实库（取代手动维护的 MEMORY.md 单一文件）
        db.execute("CREATE TABLE IF NOT EXISTS pi_agent_memory (id TEXT PRIMARY KEY, scope TEXT NOT NULL DEFAULT 'global', kind TEXT NOT NULL DEFAULT 'fact', title TEXT NOT NULL DEFAULT '', content TEXT NOT NULL DEFAULT '', tags_json TEXT NOT NULL DEFAULT '[]', source TEXT NOT NULL DEFAULT '', pinned INTEGER NOT NULL DEFAULT 1, hits INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_pi_agent_memory_scope ON pi_agent_memory(scope, updated_at)")
        columns = {row[1] for row in db.execute("PRAGMA table_info(pi_session_history)")}
        if "cwd" not in columns:
            db.execute("ALTER TABLE pi_session_history ADD COLUMN cwd TEXT NOT NULL DEFAULT ''")
        if "session_dir" not in columns:
            db.execute("ALTER TABLE pi_session_history ADD COLUMN session_dir TEXT NOT NULL DEFAULT ''")

    def get(self, project_id: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute("SELECT project_id, session_id, cwd, session_dir, created_at, last_activity, message_count, closed, messages_json FROM pi_sessions WHERE project_id = ?", (project_id,)).fetchone()
        if not row:
            return None
        return {"project_id": row[0], "session_id": row[1], "cwd": row[2], "session_dir": row[3], "created_at": row[4], "last_activity": row[5], "message_count": row[6], "closed": bool(row[7]), "messages": json.loads(row[8] or "[]")}

    def upsert(self, project_id: str, session_id: str, cwd: str, session_dir: str, created_at: float, last_activity: float, message_count: int, closed: bool = False, messages: list[dict[str, Any]] | None = None) -> None:
        with self._connect() as db:
            db.execute("INSERT INTO pi_sessions (project_id, session_id, cwd, session_dir, created_at, last_activity, message_count, closed, messages_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(project_id) DO UPDATE SET session_id=excluded.session_id, cwd=excluded.cwd, session_dir=excluded.session_dir, created_at=excluded.created_at, last_activity=excluded.last_activity, message_count=excluded.message_count, closed=excluded.closed, messages_json=excluded.messages_json", (project_id, session_id, cwd, session_dir, created_at, last_activity, message_count, int(closed), json.dumps(messages or [], ensure_ascii=False)))

    def mark_closed(self, project_id: str) -> None:
        with self._connect() as db:
            row = db.execute("SELECT session_id, created_at, message_count, messages_json FROM pi_sessions WHERE project_id = ?", (project_id,)).fetchone()
            if row and not db.execute("SELECT 1 FROM pi_session_history WHERE session_id = ? AND closed_at >= ?", (row[0], time.time() - 2)).fetchone():
                current = db.execute("SELECT cwd, session_dir FROM pi_sessions WHERE project_id = ?", (project_id,)).fetchone()
                db.execute("INSERT INTO pi_session_history (project_id, session_id, cwd, session_dir, created_at, closed_at, message_count, messages_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (project_id, row[0], current[0], current[1], row[1], time.time(), row[2], row[3]))
            db.execute("UPDATE pi_sessions SET closed = 1, last_activity = ? WHERE project_id = ?", (time.time(), project_id))

    def clear_messages(self, project_id: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE pi_sessions SET messages_json = '[]', message_count = 0, last_activity = ? WHERE project_id = ?", (time.time(), project_id))

    def history(self, project_id: str) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute("SELECT id, session_id, cwd, session_dir, created_at, closed_at, message_count, messages_json FROM pi_session_history WHERE project_id = ? ORDER BY closed_at DESC LIMIT 30", (project_id,)).fetchall()
        return [{"id": row[0], "session_id": row[1], "cwd": row[2], "session_dir": row[3], "created_at": row[4], "closed_at": row[5], "message_count": row[6], "messages": json.loads(row[7] or "[]")} for row in rows]

    def delete_history(self, project_id: str, history_id: int) -> bool:
        """删除指定历史会话记录，返回是否删除成功。"""
        with self._connect() as db:
            cursor = db.execute("DELETE FROM pi_session_history WHERE id = ? AND project_id = ?", (history_id, project_id))
        return cursor.rowcount > 0

    def clear_sessions(self) -> None:
        """清空会话记录与历史（设置/授权等配置保留）。"""
        with self._connect() as db:
            self._init_schema(db)
            db.execute("DELETE FROM pi_sessions")
            db.execute("DELETE FROM pi_session_history")

    def get_settings(self) -> dict[str, Any]:
        with self._connect() as db:
            rows = db.execute("SELECT key, value_json FROM pi_settings").fetchall()
        return {row[0]: json.loads(row[1]) for row in rows}

    def set_setting(self, key: str, value: Any) -> None:
        with self._connect() as db:
            db.execute("INSERT INTO pi_settings (key, value_json) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json", (key, json.dumps(value, ensure_ascii=False)))

    def assistants(self) -> dict[str, Any]:
        with self._connect() as db:
            rows = db.execute("SELECT assistant_id, config_json FROM pi_assistants").fetchall()
        return {row[0]: json.loads(row[1]) for row in rows}

    def set_assistant(self, assistant_id: str, value: dict[str, Any]) -> None:
        with self._connect() as db:
            db.execute("INSERT INTO pi_assistants (assistant_id, config_json) VALUES (?, ?) ON CONFLICT(assistant_id) DO UPDATE SET config_json=excluded.config_json", (assistant_id, json.dumps(value, ensure_ascii=False)))

    def integrations(self, kind: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as db:
            if kind:
                rows = db.execute("SELECT kind, item_id, name, path, enabled FROM pi_integrations WHERE kind = ? ORDER BY name", (kind,)).fetchall()
            else:
                rows = db.execute("SELECT kind, item_id, name, path, enabled FROM pi_integrations ORDER BY kind, name").fetchall()
        return [{"kind": row[0], "item_id": row[1], "name": row[2], "path": row[3], "enabled": bool(row[4])} for row in rows]

    def replace_integrations(self, kind: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        with self._connect() as db:
            db.execute("DELETE FROM pi_integrations WHERE kind = ?", (kind,))
            for item in items:
                db.execute("INSERT INTO pi_integrations (kind, item_id, name, path, enabled) VALUES (?, ?, ?, ?, ?)", (kind, item["item_id"], item["name"], item["path"], int(item.get("enabled", False))))
        return self.integrations(kind)

    def set_integration(self, kind: str, item_id: str, enabled: bool) -> None:
        with self._connect() as db:
            db.execute("UPDATE pi_integrations SET enabled = ? WHERE kind = ? AND item_id = ?", (int(enabled), kind, item_id))

    # ------------------------------------------------------------ 智能体模板库
    _TEMPLATE_COLUMNS = ("id", "name", "icon", "category", "description", "system_prompt", "suggestions_json", "model", "builtin", "sort_order", "created_at", "updated_at")

    def _template_row(self, row: Any) -> dict[str, Any]:
        item = dict(zip(self._TEMPLATE_COLUMNS, row))
        item["builtin"] = bool(item["builtin"])
        item["suggestions"] = json.loads(item.pop("suggestions_json") or "[]")
        return item

    def templates(self) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute(f"SELECT {', '.join(self._TEMPLATE_COLUMNS)} FROM pi_agent_templates ORDER BY sort_order, created_at, id").fetchall()
        return [self._template_row(row) for row in rows]

    def get_template(self, template_id: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute(f"SELECT {', '.join(self._TEMPLATE_COLUMNS)} FROM pi_agent_templates WHERE id = ?", (template_id,)).fetchone()
        return self._template_row(row) if row else None

    def upsert_template(self, item: dict[str, Any]) -> dict[str, Any]:
        values = (
            item["id"], item["name"], item.get("icon") or "Bot", item.get("category") or "通用",
            item.get("description") or "", item.get("system_prompt") or "",
            json.dumps(item.get("suggestions") or [], ensure_ascii=False), item.get("model") or "",
            int(item.get("builtin", False)), int(item.get("sort_order", 0)),
            item.get("created_at") or time.time(), time.time(),
        )
        with self._connect() as db:
            db.execute(
                "INSERT INTO pi_agent_templates (id, name, icon, category, description, system_prompt, suggestions_json, model, builtin, sort_order, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                "name=excluded.name, icon=excluded.icon, category=excluded.category, description=excluded.description, "
                "system_prompt=excluded.system_prompt, suggestions_json=excluded.suggestions_json, model=excluded.model, "
                "builtin=excluded.builtin, sort_order=excluded.sort_order, updated_at=excluded.updated_at",
                values,
            )
        return self.get_template(item["id"])  # type: ignore[return-value]

    def delete_template(self, template_id: str) -> bool:
        with self._connect() as db:
            cursor = db.execute("DELETE FROM pi_agent_templates WHERE id = ?", (template_id,))
        return cursor.rowcount > 0

    def replace_templates(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """导入：整体替换模板库（调用方已做校验）。"""
        with self._connect() as db:
            db.execute("DELETE FROM pi_agent_templates")
            for item in items:
                values = (
                    item["id"], item["name"], item.get("icon") or "Bot", item.get("category") or "通用",
                    item.get("description") or "", item.get("system_prompt") or "",
                    json.dumps(item.get("suggestions") or [], ensure_ascii=False), item.get("model") or "",
                    int(item.get("builtin", False)), int(item.get("sort_order", 0)),
                    item.get("created_at") or time.time(), item.get("updated_at") or time.time(),
                )
                db.execute(
                    "INSERT INTO pi_agent_templates (id, name, icon, category, description, system_prompt, suggestions_json, model, builtin, sort_order, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    values,
                )
        return self.templates()

    # ------------------------------------------------------------ 长期记忆
    _MEMORY_COLUMNS = ("id", "scope", "kind", "title", "content", "tags_json", "source", "pinned", "hits", "created_at", "updated_at")

    def _memory_row(self, row: Any) -> dict[str, Any]:
        item = dict(zip(self._MEMORY_COLUMNS, row))
        item["tags"] = json.loads(item.pop("tags_json") or "[]")
        item["pinned"] = bool(item["pinned"])
        return item

    def memories(self, scope: str | None = None) -> list[dict[str, Any]]:
        """按 scope 取记忆；scope=None 表示全部（pinned 优先，其次最近更新）。"""
        sql = f"SELECT {', '.join(self._MEMORY_COLUMNS)} FROM pi_agent_memory"
        params: tuple[Any, ...] = ()
        if scope:
            sql += " WHERE scope IN (?, 'global')" if scope != "global" else " WHERE scope = 'global'"
            params = (scope,) if scope != "global" else ()
        sql += " ORDER BY pinned DESC, updated_at DESC"
        with self._connect() as db:
            rows = db.execute(sql, params).fetchall()
        return [self._memory_row(row) for row in rows]

    def get_memory(self, memory_id: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute(f"SELECT {', '.join(self._MEMORY_COLUMNS)} FROM pi_agent_memory WHERE id = ?", (memory_id,)).fetchone()
        return self._memory_row(row) if row else None

    def upsert_memory(self, item: dict[str, Any]) -> dict[str, Any]:
        with self._connect() as db:
            db.execute(
                "INSERT INTO pi_agent_memory (id, scope, kind, title, content, tags_json, source, pinned, hits, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                "scope=excluded.scope, kind=excluded.kind, title=excluded.title, content=excluded.content, "
                "tags_json=excluded.tags_json, source=excluded.source, pinned=excluded.pinned, updated_at=excluded.updated_at",
                (
                    item["id"], item.get("scope") or "global", item.get("kind") or "fact",
                    item.get("title") or "", item.get("content") or "",
                    json.dumps(item.get("tags") or [], ensure_ascii=False), item.get("source") or "",
                    int(item.get("pinned", True)), int(item.get("hits") or 0),
                    item.get("created_at") or time.time(), time.time(),
                ),
            )
        return self.get_memory(item["id"])  # type: ignore[return-value]

    def delete_memory(self, memory_id: str) -> bool:
        with self._connect() as db:
            cursor = db.execute("DELETE FROM pi_agent_memory WHERE id = ?", (memory_id,))
        return cursor.rowcount > 0

    def touch_memories(self, memory_ids: list[str]) -> None:
        """命中计数（用于热度排序，失败不致命）。"""
        if not memory_ids:
            return
        with self._connect() as db:
            db.executemany("UPDATE pi_agent_memory SET hits = hits + 1 WHERE id = ?", [(mid,) for mid in memory_ids[:50]])

    # ------------------------------------------------------------ 智能体工作台（设置 + 对话历史）
    def studio_agents(self) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute("SELECT agent_id, name, preset_id, system_prompt, backend_id, project_id, session_id, model, seq, config_json, messages_json, events_json, status, created_at, updated_at FROM pi_agent_studio ORDER BY created_at, agent_id").fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            out.append({
                "agent_id": row[0], "name": row[1], "preset_id": row[2],
                "system_prompt": row[3], "backend_id": row[4], "project_id": row[5],
                "session_id": row[6], "model": row[7], "seq": row[8],
                "config": json.loads(row[9] or "{}"),
                "messages": json.loads(row[10] or "[]"),
                "events": json.loads(row[11] or "[]"),
                "status": row[12], "created_at": row[13], "updated_at": row[14],
            })
        return out

    def upsert_studio_agent(self, item: dict[str, Any]) -> None:
        created = item.get("created_at") or time.time()
        values = (
            item["agent_id"], item.get("name") or "", item.get("preset_id") or "",
            item.get("system_prompt") or "", item.get("backend_id") or "pi",
            item.get("project_id") or "", item.get("session_id") or "",
            item.get("model") or "", int(item.get("seq") or 0),
            json.dumps(item.get("config") or {}, ensure_ascii=False),
            json.dumps(item.get("messages") or [], ensure_ascii=False),
            json.dumps(item.get("events") or [], ensure_ascii=False),
            item.get("status") or "就绪", created, time.time(),
        )
        with self._connect() as db:
            db.execute(
                "INSERT INTO pi_agent_studio (agent_id, name, preset_id, system_prompt, backend_id, project_id, session_id, model, seq, config_json, messages_json, events_json, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(agent_id) DO UPDATE SET "
                "name=excluded.name, preset_id=excluded.preset_id, system_prompt=excluded.system_prompt, "
                "backend_id=excluded.backend_id, project_id=excluded.project_id, session_id=excluded.session_id, "
                "model=excluded.model, seq=excluded.seq, config_json=excluded.config_json, "
                "messages_json=excluded.messages_json, events_json=excluded.events_json, "
                "status=excluded.status, updated_at=excluded.updated_at",
                values,
            )

    def delete_studio_agent(self, agent_id: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM pi_agent_studio WHERE agent_id = ?", (agent_id,))

    def replace_studio_agents(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """整批保存工作台（前端防抖批量提交），库内以提交列表为准。"""
        with self._connect() as db:
            db.execute("DELETE FROM pi_agent_studio")
            for item in items:
                created = item.get("created_at") or time.time()
                db.execute(
                    "INSERT INTO pi_agent_studio (agent_id, name, preset_id, system_prompt, backend_id, project_id, session_id, model, seq, config_json, messages_json, events_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        item["agent_id"], item.get("name") or "", item.get("preset_id") or "",
                        item.get("system_prompt") or "", item.get("backend_id") or "pi",
                        item.get("project_id") or "", item.get("session_id") or "",
                        item.get("model") or "", int(item.get("seq") or 0),
                        json.dumps(item.get("config") or {}, ensure_ascii=False),
                        json.dumps(item.get("messages") or [], ensure_ascii=False),
                        json.dumps(item.get("events") or [], ensure_ascii=False),
                        item.get("status") or "就绪", created, time.time(),
                    ),
                )
        return self.studio_agents()
