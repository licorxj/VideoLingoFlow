import asyncio
import json
from typing import Any, Literal

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from backend.pi_rpc import get_pi_manager
from backend.pi_rpc.ag_ui import PiAgUiTranslator
from backend.pi_rpc.client import PiRpcError

router = APIRouter()


class CreateSessionRequest(BaseModel):
    session_id: str | None = Field(default=None, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    project_id: str = Field(default="default", max_length=100)
    cwd: str | None = Field(default=None, max_length=500)
    model: str | None = Field(default=None, max_length=200)
    system_prompt: str | None = Field(default=None, max_length=8000)
    tools: list[str] | None = None


class PromptRequest(BaseModel):
    message: str = Field(min_length=1, max_length=20000)
    streaming_behavior: Literal["steer", "followUp"] | None = None
    attachments: list[str] | None = Field(default=None, max_length=20)
    # 已上传图片的服务端绝对路径，后端转 base64 后走 CLI 视觉通道
    images: list[str] | None = Field(default=None, max_length=8)


class SessionActionRequest(BaseModel):
    system_prompt: str | None = Field(default=None, max_length=8000)


class AgentSettingsRequest(BaseModel):
    values: dict[str, Any]


class AssistantSettingsRequest(BaseModel):
    values: dict[str, Any]


class IntegrationToggleRequest(BaseModel):
    enabled: bool


class InstallRequest(BaseModel):
    kind: str
    name: str
    level: str
    source_dir: str


class CacheClearRequest(BaseModel):
    category: str = Field(default="all", pattern=r"^(sessions|models|staging|all)$")


class PackAuthorizeRequest(BaseModel):
    pack_id: str | None = Field(default=None, max_length=200)
    slugs: list[str] | None = Field(default=None, max_length=200)


class TemplateUpsertRequest(BaseModel):
    values: dict[str, Any]


class TemplateImportRequest(BaseModel):
    templates: list[dict[str, Any]]


class StudioAgentsRequest(BaseModel):
    agents: list[dict[str, Any]]


class MemoryUpsertRequest(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    title: str | None = Field(default=None, max_length=120)
    scope: str | None = Field(default="global", max_length=60)
    kind: Literal["preference", "decision", "fact", "workflow", "note"] | None = "fact"
    tags: list[str] | None = Field(default=None, max_length=12)
    id: str | None = Field(default=None, max_length=60)
    pinned: bool | None = True
    source: str | None = Field(default=None, max_length=200)


def _error(exc: Exception) -> HTTPException:
    message = str(exc)
    status = 503 if "runtime" in message.lower() or "process" in message.lower() else 400
    return HTTPException(status_code=status, detail={"code": "pi_rpc_error", "message": message[:500]})


@router.get("/health")
async def pi_health() -> dict[str, Any]:
    return get_pi_manager().status()


@router.get("/runtime")
async def pi_runtime() -> dict[str, Any]:
    return get_pi_manager().runtime()


@router.get("/diagnostics")
async def pi_diagnostics() -> dict[str, Any]:
    return get_pi_manager().diagnose()


@router.get("/settings")
async def get_agent_settings() -> dict[str, Any]:
    return get_pi_manager().settings()


@router.put("/settings")
async def update_agent_settings(request: AgentSettingsRequest) -> dict[str, Any]:
    return get_pi_manager().update_settings(request.values)


@router.put("/settings/assistants/{assistant_id}")
async def update_assistant_settings(assistant_id: str, request: AssistantSettingsRequest) -> dict[str, Any]:
    try:
        return get_pi_manager().update_assistant(assistant_id, request.values)
    except Exception as exc:
        raise _error(exc) from exc


@router.post("/settings/scan/{kind}")
async def scan_agent_resources(kind: str) -> list[dict[str, Any]]:
    try:
        return get_pi_manager().scan(kind)
    except Exception as exc:
        raise _error(exc) from exc


@router.put("/settings/{kind}/{item_id:path}")
async def toggle_agent_resource(kind: str, item_id: str, request: IntegrationToggleRequest) -> dict[str, bool]:
    try:
        get_pi_manager().set_integration(kind, item_id, request.enabled)
        return {"success": True}
    except Exception as exc:
        raise _error(exc) from exc


@router.get("/settings/staging")
async def agent_install_staging() -> list[dict[str, str]]:
    return get_pi_manager().staging()


@router.get("/settings/models")
async def agent_model_catalog() -> dict[str, Any]:
    """Agent 可选模型：唯一真源是 agent/config/models.json（全部走项目模型路由器）。

    返回按模型组（路由器返回的 owned_by）分组的扁平清单，前端用「模型组→模型」
    两级弹窗展示。
    """
    manager = get_pi_manager()
    records = manager.configured_models()
    groups: dict[str, int] = {}
    for item in records:
        name = str(item.get("group") or item.get("provider") or "未分类")
        groups[name] = groups.get(name, 0) + 1
    return {
        "source": "agent/config/models.json",
        "base_url": manager.router_base_url(),
        "count": len(records),
        "groups": [{"name": name, "count": count} for name, count in groups.items()],
        "models": records,
    }


@router.post("/settings/models/refresh")
async def refresh_agent_models() -> dict[str, Any]:
    """刷新：把项目大模型路由器 /v1/models 的清单写入 agent/config/models.json。"""
    try:
        return get_pi_manager().sync_router_models()
    except Exception as exc:
        raise _error(exc) from exc


# ------------------------------------------------------------------ 智能体模板库
@router.get("/templates")
async def list_agent_templates() -> list[dict[str, Any]]:
    return get_pi_manager().list_templates()


@router.post("/templates")
async def save_agent_template(request: TemplateUpsertRequest) -> dict[str, Any]:
    try:
        return get_pi_manager().save_template(request.values)
    except Exception as exc:
        raise _error(exc) from exc


@router.delete("/templates/{template_id}")
async def delete_agent_template(template_id: str) -> dict[str, Any]:
    try:
        return get_pi_manager().delete_template(template_id)
    except Exception as exc:
        raise _error(exc) from exc


@router.get("/templates/export")
async def export_agent_templates() -> dict[str, Any]:
    return {"version": 1, "templates": get_pi_manager().export_templates()}


@router.post("/templates/import")
async def import_agent_templates(request: TemplateImportRequest) -> dict[str, Any]:
    try:
        return get_pi_manager().import_templates(request.templates)
    except Exception as exc:
        raise _error(exc) from exc


# ------------------------------------------------------------------ 智能体工作台（设置 + 对话历史持久化）
@router.get("/studio/agents")
async def list_studio_agents() -> list[dict[str, Any]]:
    return get_pi_manager().studio_agents()


@router.put("/studio/agents")
async def save_studio_agents(request: StudioAgentsRequest) -> dict[str, Any]:
    try:
        return get_pi_manager().save_studio_agents(request.agents)
    except Exception as exc:
        raise _error(exc) from exc


@router.get("/settings/packs")
async def agent_expert_packs() -> list[dict[str, Any]]:
    return get_pi_manager().packs()


@router.post("/settings/packs/authorize")
async def authorize_expert_pack(request: PackAuthorizeRequest) -> dict[str, Any]:
    try:
        return get_pi_manager().authorize_pack(request.pack_id, request.slugs)
    except Exception as exc:
        raise _error(exc) from exc


@router.get("/settings/docs")
async def agent_docs_options() -> list[dict[str, Any]]:
    return get_pi_manager().scan("docs")


@router.get("/memory")
async def list_memories(scope: str | None = None, query: str = "", limit: int = 100) -> dict[str, Any]:
    """长期记忆列表；带 query 时按关键词召回（与注入逻辑同一套打分）。"""
    manager = get_pi_manager()
    effective_scope = scope if scope and scope != "all" else None
    if query.strip():
        items = manager.recall_memories(effective_scope or "global", query, max(1, min(50, limit)))
    else:
        items = manager.list_memories(effective_scope)
    return {"scope": scope or "all", "count": len(items), "items": items}


@router.post("/memory")
async def create_memory(request: MemoryUpsertRequest) -> dict[str, Any]:
    try:
        return get_pi_manager().save_memory(request.model_dump())
    except Exception as exc:
        raise _error(exc) from exc


@router.put("/memory/{memory_id}")
async def update_memory(memory_id: str, request: MemoryUpsertRequest) -> dict[str, Any]:
    try:
        return get_pi_manager().save_memory({**request.model_dump(), "id": memory_id})
    except Exception as exc:
        raise _error(exc) from exc


@router.delete("/memory/{memory_id}")
async def delete_memory(memory_id: str) -> dict[str, bool]:
    try:
        return get_pi_manager().delete_memory(memory_id)
    except Exception as exc:
        raise _error(exc) from exc


@router.post("/settings/install")
async def install_agent_resource(request: InstallRequest) -> dict[str, Any]:
    try:
        return get_pi_manager().install(request.kind, request.name, request.level, request.source_dir)
    except Exception as exc:
        raise _error(exc) from exc


@router.post("/cache/clear")
async def clear_agent_cache(request: CacheClearRequest) -> dict[str, Any]:
    try:
        return get_pi_manager().clear_cache(request.category)
    except Exception as exc:
        raise _error(exc) from exc


@router.post("/sessions")
async def create_session(request: CreateSessionRequest) -> dict[str, Any]:
    try:
        client = await get_pi_manager().create(**request.model_dump())
        return client.info.public()
    except Exception as exc:
        raise _error(exc) from exc


@router.get("/sessions/{session_id}")
async def get_session(session_id: str) -> dict[str, Any]:
    try:
        return (await get_pi_manager().get(session_id)).info.public()
    except Exception as exc:
        raise _error(exc) from exc


@router.get("/sessions/{session_id}/history")
async def session_history(session_id: str) -> list[dict[str, Any]]:
    try:
        client = await get_pi_manager().get(session_id)
        return get_pi_manager()._store.history(client.info.project_id)
    except Exception as exc:
        raise _error(exc) from exc


@router.post("/sessions/{session_id}/history/{history_id}/restore")
async def restore_history(session_id: str, history_id: int) -> dict[str, Any]:
    try:
        return (await get_pi_manager().restore_history(session_id, history_id)).info.public()
    except Exception as exc:
        raise _error(exc) from exc


@router.delete("/sessions/{session_id}/history/{history_id}")
async def delete_history(session_id: str, history_id: int) -> dict[str, bool]:
    try:
        manager = get_pi_manager()
        client = await manager.get(session_id)
        deleted = manager._store.delete_history(client.info.project_id, history_id)
        return {"success": deleted}
    except Exception as exc:
        raise _error(exc) from exc


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str) -> dict[str, bool]:
    try:
        await get_pi_manager().close(session_id)
        return {"success": True}
    except Exception as exc:
        raise _error(exc) from exc


@router.post("/sessions/{session_id}/prompt")
async def prompt(session_id: str, request: PromptRequest) -> dict[str, Any]:
    try:
        return await get_pi_manager().prompt(
            session_id,
            request.message,
            request.attachments,
            request.streaming_behavior,
            request.images,
        )
    except Exception as exc:
        raise _error(exc) from exc


@router.post("/sessions/{session_id}/attachments")
async def upload_attachment(session_id: str, file: UploadFile = File(...)) -> dict[str, Any]:
    """浏览器上传附件/图片，落盘到 agent/data/attachments/{session}。

    返回 path 可直接放进 prompt 的 attachments / images 字段。
    """
    try:
        content = await file.read(20 * 1024 * 1024 + 1)
        if len(content) > 20 * 1024 * 1024:
            raise PiRpcError("Attachment too large (max 20MB)")
        return get_pi_manager().save_attachment(session_id, file.filename or "file.bin", content)
    except Exception as exc:
        raise _error(exc) from exc


@router.post("/sessions/{session_id}/abort")
async def abort(session_id: str) -> dict[str, Any]:
    try:
        return await (await get_pi_manager().get(session_id)).abort()
    except Exception as exc:
        raise _error(exc) from exc


@router.post("/sessions/{session_id}/clear")
async def clear_context(session_id: str) -> dict[str, Any]:
    try:
        return (await get_pi_manager().clear_context(session_id)).info.public()
    except Exception as exc:
        raise _error(exc) from exc


@router.post("/sessions/{session_id}/new")
async def new_session(session_id: str, request: SessionActionRequest) -> dict[str, Any]:
    try:
        manager = get_pi_manager()
        current = await manager.get(session_id)
        project_id = current.info.project_id
        cwd = current.info.cwd
        model = current.info.model
        await manager.end(session_id)
        return (await manager.create(project_id=project_id, cwd=cwd, model=model, system_prompt=request.system_prompt)).info.public()
    except Exception as exc:
        raise _error(exc) from exc


@router.get("/sessions/{session_id}/events")
async def events(session_id: str, request: Request, after: int = -1) -> StreamingResponse:
    """AG-UI 标准事件流（SSE），供前端统一 AG-UI 消费层使用。

    对外只发 AG-UI 事件；Pi 私有事件仍由 ``PiRpcClient._publish`` 原样提供给
    进程内消费者（持久化 / 工作流节点 / hyperframes），不受影响。

    相比旧的私有事件流：
    - 每连接独立 subscribe + 队列，避免多个 SSE 连接互相抢占事件；
    - ``after`` 与 ``Last-Event-ID`` 在回放段和实时段统一生效，断线重连不丢事件；
    - SSE ``id:`` 用单调 seq，前端可直接用 ``lastEventId`` 作为续传游标。
    """
    try:
        client = await get_pi_manager().get(session_id)
    except Exception as exc:
        raise _error(exc) from exc

    last_id = request.headers.get("Last-Event-ID")
    if last_id and last_id.isdigit():
        after = max(after, int(last_id))

    translator = PiAgUiTranslator(session_id)

    def sse(seq: int, event: dict) -> str:
        return f"id: {seq}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"

    async def generate():
        cursor = after
        inbox: asyncio.Queue[dict] = asyncio.Queue(maxsize=4096)

        async def on_event(event: dict) -> None:
            try:
                inbox.put_nowait(event)
            except asyncio.QueueFull:
                # SSE 消费不过来时丢弃最旧，绝不阻塞 CLI 主链路
                try:
                    inbox.get_nowait()
                    inbox.put_nowait(event)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    pass

        unsubscribe = client.subscribe(on_event)
        try:
            for event in client.events:
                seq = int(event.get("seq", -1))
                if seq <= cursor:
                    continue
                cursor = seq
                for agui in translator.translate(event):
                    yield sse(seq, agui)
            while not client.info.closed:
                try:
                    event = await asyncio.wait_for(inbox.get(), timeout=20)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                except asyncio.CancelledError:
                    return
                seq = int(event.get("seq", -1))
                if seq <= cursor:
                    continue
                cursor = seq
                for agui in translator.translate(event):
                    yield sse(seq, agui)
        finally:
            unsubscribe()

    return StreamingResponse(generate(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
