# -*- coding: utf-8 -*-
"""长期记忆 + 会话转录对齐 回归验证（不启动 Pi CLI）。

覆盖：
1. 记忆表结构、scope/kind 校验、id 幂等更新、删除；
2. API：GET/POST/PUT/DELETE /api/pi/memory（FastAPI TestClient）；
3. 召回打分、system prompt 注入块、每轮 prompt 注入块（memory_data.json 快照写入）；
4. 转录：message_end 事件 → agent_messages.jsonl（含工具调用）+ sqlite 摘要；
5. 上下文对齐：CLI 参数固定携带 --session-id（Pi 侧“存在即续接，不存在即新建”），
   且不与 --resume 混用（Pi 会直接报错退出）。

用法：python agent/scripts/verify_stage5.py
退出码 0 表示全部通过；测试产生的记忆与临时会话文件都会清理。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import paths  # noqa: E402
from backend.pi_rpc import get_pi_manager  # noqa: E402
from backend.pi_rpc.client import PiRpcClient  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


class _FakeInfo:
    session_id = "sess-memory-test"
    project_id = "agent-memory-test"
    cwd = str(ROOT)
    created_at = 1.0
    last_activity = 1.0
    message_count = 0
    closed = False
    messages: list = []
    history_path = ""


class _FakeClient:
    """只提供 _persist_event 需要的字段，避免真正启动 Pi 子进程。"""

    def __init__(self, session_dir: Path, project_id: str = "agent-memory-test") -> None:
        self.info = _FakeInfo()
        self.info.project_id = project_id
        self.info.messages = []
        self.info.history_path = ""
        self._session_dir = str(session_dir)


def main() -> int:
    manager = get_pi_manager()
    store = manager._store
    baseline = {item["id"] for item in store.memories()}
    created_ids: list[str] = []
    tmp_dir = paths.resolve("sessions") / "_verify_stage5"

    # ---------------------------------------------------------------- 1. 存储层
    schema = {row[0] for row in store._connect().execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    check("表 pi_agent_memory 存在", "pi_agent_memory" in schema)

    first = manager.save_memory({"content": "验证：提交前必须跑 py_compile", "title": "验证约定", "kind": "workflow", "tags": ["验证", "编译"]})
    created_ids.append(first["id"])
    check("新建记忆返回 id", first["id"].startswith("mem_"), first["id"])
    check("kind/tags 落库", first["kind"] == "workflow" and first["tags"] == ["验证", "编译"], f"{first['kind']} {first['tags']}")

    updated = manager.save_memory({"id": first["id"], "content": "验证：提交前跑 py_compile 与 tsc"})
    check("按 id 更新而非新增", updated["id"] == first["id"] and "tsc" in updated["content"], updated["content"])
    check("更新保留创建时间", abs(updated["created_at"] - first["created_at"]) < 0.001, f"{updated['created_at']}")

    try:
        manager.save_memory({"content": "x", "kind": "bogus"})
        check("非法 kind 被拒绝", False)
    except Exception as exc:  # noqa: BLE001
        check("非法 kind 被拒绝", "kind" in str(exc).lower(), str(exc)[:60])

    try:
        manager.save_memory({"content": "x", "scope": "bad scope!"})
        check("非法 scope 被拒绝", False)
    except Exception as exc:  # noqa: BLE001
        check("非法 scope 被拒绝", "scope" in str(exc).lower(), str(exc)[:60])

    try:
        manager.save_memory({})
        check("缺少 content 被拒绝", False)
    except Exception as exc:  # noqa: BLE001
        check("缺少 content 被拒绝", "content" in str(exc).lower(), str(exc)[:60])

    try:
        manager.save_memory({"content": "x", "scope": "agent general!"})
        check("非法字符 scope 被拒绝", False)
    except Exception as exc:  # noqa: BLE001
        check("非法字符 scope 被拒绝", "scope" in str(exc).lower(), str(exc)[:60])

    try:
        manager.save_memory({"content": "   "})
        check("空内容被拒绝", False)
    except Exception as exc:  # noqa: BLE001
        check("空内容被拒绝", bool(str(exc)), str(exc)[:60])

    # scope 规则：global / 已注册助手名 / agent-<任意 id>；其余一律拒绝
    scoped = manager.save_memory({"content": "角色内记忆：只用中文回复", "scope": "agent-general", "kind": "preference"})
    created_ids.append(scoped["id"])
    workspace = manager.save_memory({"content": "工作台命名空间记忆", "scope": "agent-studio-abc", "kind": "note"})
    created_ids.append(workspace["id"])
    check("scope 支持工作台 agent-<id>", workspace["scope"] == "agent-studio-abc", workspace["scope"])
    general_view = {item["id"] for item in store.memories("agent-general")}
    other_view = {item["id"] for item in store.memories("agent-node")}
    check("角色可见自己的 + global", general_view >= {first["id"], scoped["id"]})
    check("其他角色看不到角色内记忆", scoped["id"] not in other_view and first["id"] in other_view)

    # ---------------------------------------------------------------- 2. 召回与注入
    hits = manager.recall_memories("agent-general", "编译 验证")
    check("关键词召回命中", any(item["id"] == first["id"] for item in hits), f"命中 {len(hits)} 条")
    block = manager._memory_block("agent-general", "tsc")
    check("system prompt 记忆块含条目", "Recalled long-term memory" in block and first["id"] in block, f"{len(block)} 字符")

    snapshot = manager.memory_path()
    manager._write_memory_data()
    payload = json.loads(snapshot.read_text(encoding="utf-8")) if snapshot.is_file() else {}
    check("快照文件已写入 memory_data.json", snapshot.name == "memory_data.json" and payload.get("schema") == 1, str(snapshot))
    check("快照含新建条目", any(item["id"] == first["id"] for item in payload.get("items", [])))
    check("快照 scope 列表含实际 scope", "agent-general" in payload.get("scopes", []), str(payload.get("scopes"))[:80])

    class _Client:
        class info:  # noqa: N801
            project_id = "agent-general"

    original_get = manager.get

    async def _fake_get(_session_id: str):
        return _Client()

    async def _capture_prompt() -> tuple[dict, dict]:
        captured: dict = {}

        class _Prompted(_Client):
            async def prompt(self, message, streaming_behavior, timeout, images=None):  # noqa: ANN001
                captured["message"] = message
                return {"success": True}

        async def _get(_session_id: str):
            return _Prompted()

        manager.get = _get  # type: ignore[assignment]
        try:
            await manager.prompt("sess-1", "帮我确认 tsc 怎么跑")
        finally:
            manager.get = original_get  # type: ignore[assignment]
        return captured, {}

    captured, _ = asyncio.run(_capture_prompt())
    message = str(captured.get("message", ""))
    check("每轮 prompt 注入召回块", "Recalled long-term memory" in message and first["id"] in message, f"{len(message)} 字符")
    check("注入不吞掉用户原话", "帮我确认 tsc 怎么跑" in message)

    # ---------------------------------------------------------------- 3. 转录与上下文对齐
    tmp_dir.mkdir(parents=True, exist_ok=True)
    client = _FakeClient(tmp_dir)
    events = [
        {"type": "message_end", "message": {"role": "user", "content": [{"type": "text", "text": "列一下 agent 目录"}]}},
        {"type": "message_end", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "先看目录"},
            {"type": "toolCall", "id": "t1", "name": "ls", "args": {"path": "agent"}},
        ]}},
        {"type": "message_end", "message": {"role": "tool", "content": [
            {"type": "toolResult", "toolCallId": "t1", "toolName": "ls", "content": "README.md\npaths.py"},
        ]}},
        {"type": "message_end", "message": {"role": "assistant", "content": [{"type": "toolUse", "name": "grep"}]}},
        {"type": "message_update", "message": {"role": "assistant", "content": [{"type": "text", "text": "只落 message_end"}]}},
    ]
    asyncio.run(_feed(manager, client, events))
    messages = client.info.messages
    roles = [item.get("role") for item in messages]
    check("转录保留 user/assistant/tool", roles == ["user", "assistant", "tool"], str(roles))
    check("工具调用被保留（assistant.tools）", messages[1].get("tools", [{}])[0].get("name") == "ls", json.dumps(messages[1], ensure_ascii=False)[:80])
    check("工具结果被保留（tool.result）", messages[2].get("tools", [{}])[0].get("result", "").startswith("README.md"), json.dumps(messages[2], ensure_ascii=False)[:80])
    check("message_update 不落库", len(messages) == 3, f"{len(messages)} 条")

    transcript = Path(client.info.history_path)
    on_disk = [json.loads(line) for line in transcript.read_text(encoding="utf-8").splitlines() if line.strip()]
    check("转录写入 agent_messages.jsonl", transcript.name == "agent_messages.jsonl" and len(on_disk) == 3, str(transcript))
    check("转录与内存一致", [item.get("role") for item in on_disk] == roles)

    reloaded = manager._load_transcript(str(transcript))
    check("转录可回读含工具", len(reloaded) == 3 and reloaded[1]["tools"][0]["name"] == "ls")

    manager._rewrite_transcript(str(transcript), [])
    check("清空上下文重写转录", manager._load_transcript(str(transcript)) == [])

    saved_row = store.get(client.info.project_id)
    check("sqlite 摘要同步（含工具条目）", bool(saved_row) and len(saved_row["messages"]) == 3, f"{saved_row and len(saved_row['messages'])}")

    # CLI 参数：续接 vs 新建
    def _cli_args(session_id: str | None = "01a2b3c4-0000-4000-8000-00000000abcd") -> list[str]:
        fake = PiRpcClient(
            project_root=str(ROOT), session_id=session_id, project_id="agent-general",
            cwd=str(ROOT), model="vlf-agent", tools=["read"], system_prompt="", node_path=sys.executable,
            cli_path=str(Path(__file__).resolve()), session_dir=str(tmp_dir), env={},
        )

        async def _spawn(*args, **kwargs):  # noqa: ANN002
            raise RuntimeError("stop-after-capture")

        original = asyncio.create_subprocess_exec
        asyncio.create_subprocess_exec = _spawn  # type: ignore[assignment]
        try:
            asyncio.run(fake.start())
        except Exception:  # noqa: BLE001
            pass
        finally:
            asyncio.create_subprocess_exec = original  # type: ignore[assignment]
        return list(fake._spawn_args)

    resumed = _cli_args()
    check("续接/新建统一用 --session-id", "--session-id" in resumed and "01a2b3c4-0000-4000-8000-00000000abcd" in resumed, str(resumed[:6]))
    check("--session-id 不与 --resume 同时出现", "--resume" not in resumed, "Pi 明确拒绝该组合；--session-id 已含续接语义")
    tool_arg = resumed[resumed.index("--tools") + 1] if "--tools" in resumed else ""
    check("记忆工具进入 --tools 白名单", "memory" in tool_arg.split(",") and "memory_search" in tool_arg.split(","), tool_arg)
    check("记忆扩展被加载", any("vlf-memory" in str(arg) for arg in resumed), "")

    # ---------------------------------------------------------------- 4. HTTP API
    try:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from backend.api import pi_rpc as pi_api

        app = FastAPI()
        app.include_router(pi_api.router, prefix="/api/pi")
        api = TestClient(app)
        created = api.post("/api/pi/memory", json={"content": "API 写入的记忆", "kind": "fact", "tags": ["api"]})
        check("POST /api/pi/memory", created.status_code == 200, str(created.status_code))
        api_id = created.json().get("id", "")
        if api_id:
            created_ids.append(api_id)
        listed = api.get("/api/pi/memory")
        check("GET /api/pi/memory", listed.status_code == 200 and any(item["id"] == api_id for item in listed.json().get("items", [])))
        searched = api.get("/api/pi/memory", params={"query": "API 写入"})
        check("GET /api/pi/memory?query", searched.status_code == 200 and any(item["id"] == api_id for item in searched.json().get("items", [])))
        put = api.put(f"/api/pi/memory/{api_id}", json={"content": "API 更新后的记忆", "kind": "fact"})
        check("PUT /api/pi/memory/{id}", put.status_code == 200 and "更新后" in put.json().get("content", ""))
        bad = api.post("/api/pi/memory", json={"content": "x", "kind": "nope"})
        check("POST 非法 kind 返回 4xx", bad.status_code == 422, str(bad.status_code))
        deleted = api.delete(f"/api/pi/memory/{api_id}")
        check("DELETE /api/pi/memory/{id}", deleted.status_code == 200 and deleted.json().get("success") is True)
        created_ids.remove(api_id)
    except Exception as exc:  # noqa: BLE001
        check("HTTP API 测试可执行", False, str(exc)[:120])

    # ---------------------------------------------------------------- 清理
    # 只删除本次运行新建的条目（含被拒绝用例意外落库的），不动用户原有记忆
    for item in store.memories():
        if item["id"] not in baseline:
            manager.delete_memory(item["id"])
    created_ids = []
    with store._connect() as db:
        db.execute("DELETE FROM pi_sessions WHERE project_id = 'agent-memory-test'")
    transcript.unlink(missing_ok=True)
    if tmp_dir.is_dir():
        for child in tmp_dir.iterdir():
            if child.is_file():
                child.unlink(missing_ok=True)
        tmp_dir.rmdir()
    manager._write_memory_data()
    leftover = {item["id"] for item in store.memories()} - baseline
    check("清理测试数据", not leftover, f"新增残留 {len(leftover)} 条")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\n{passed}/{len(RESULTS)} 通过")
    return 0 if passed == len(RESULTS) else 1


async def _feed(manager, client, events) -> None:  # noqa: ANN001
    for event in events:
        await manager._persist_event(client, event)


if __name__ == "__main__":
    sys.exit(main())
