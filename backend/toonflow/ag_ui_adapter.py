# -*- coding: utf-8 -*-
"""AG-UI 适配层：把现有 ``emit(kind, payload)`` 私有协议翻译为标准 AG-UI 事件流。

设计目标：零侵入、零依赖（仅标准库）。

现有 agent 业务代码（``production_agent`` / ``script_agent`` / ``loop`` / ``tools``）
全部以 ``emit(kind, payload)`` 回调推送过程事件。本模块实现一个签名完全兼容的
``AgUiEmitter.emit(kind, payload)``，内部把私有 kind 映射为标准 AG-UI 事件并推送到
WebSocket。后端业务代码无需任何改动；只需把 WebSocket 出口从私有 JSON 换成 AG-UI
事件流（见 ``backend/api/agent_ws.py`` 的 ``/ws/tf-agent-agui``）。

AG-UI 事件 schema 参考：https://docs.ag-ui.com/concepts/events

私有 kind -> AG-UI 事件映射
---------------------------
    message     -> TextMessageStart / TextMessageContent / TextMessageEnd   （助手整段文本）
    thinking    -> ReasoningMessageStart / ReasoningMessageContent / ReasoningMessageEnd
    tool        -> ToolCallStart / ToolCallArgs                              （参数一次性下发）
    tool_result -> ToolCallEnd / ToolCallResult
    warn        -> Custom(name="warn", value={message})
    error       -> RunError(message)
    done        -> 不由 emit 触发，由 WS 处理器在 agent 返回后发 RunFinished
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any, Awaitable, Callable, Optional

# 合法 AG-UI 事件 type（用于校验，未知类型降级为 Custom）
_VALID_EVENT_TYPES = {
    "RunStarted", "RunFinished", "RunError", "StepStarted", "StepFinished",
    "TextMessageStart", "TextMessageContent", "TextMessageEnd", "TextMessageChunk",
    "ToolCallStart", "ToolCallArgs", "ToolCallEnd", "ToolCallResult", "ToolCallChunk",
    "ReasoningStart", "ReasoningMessageStart", "ReasoningMessageContent",
    "ReasoningMessageEnd", "ReasoningMessageChunk", "ReasoningEnd",
    "StateSnapshot", "StateDelta", "MessagesSnapshot",
    "ActivitySnapshot", "ActivityDelta", "Raw", "Custom",
    "SubagentStarted", "SubagentFinished", "SubagentError", "MetaEvent",
}


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class AgUiEmitter:
    """签名兼容现有 ``emit(kind, payload)``，输出 AG-UI 事件流。

    :param thread_id: 会话 ID（建议用 f"tf-{project_id}"）
    :param run_id:    单次运行 ID（每次请求生成）
    :param loop:      接收端所在的 asyncio 事件循环（emit 可能在线程中调用）
    :param send:      异步写出函数，接收一个 AG-UI 事件 dict（如 ``ws.send_json``）
    """

    def __init__(self, thread_id: str, run_id: str,
                 loop: asyncio.AbstractEventLoop,
                 send: Callable[[dict], Awaitable[None]]):
        self.thread_id = thread_id
        self.run_id = run_id
        self._loop = loop
        self._send = send
        self._tool_call_id: Optional[str] = None  # 最近的 tool 事件对应的 id，供 tool_result 配对

    # ---- 内部：构造并（线程安全地）发送事件 ----
    def _emit_event(self, event_type: str, **fields: Any) -> None:
        if event_type not in _VALID_EVENT_TYPES:
            fields = {"name": "unknown_agui_type",
                      "value": {"original": event_type, **fields}}
            event_type = "Custom"
        event = {"type": event_type, "timestamp": int(time.time() * 1000), **fields}
        # emit 可能在线程中调用，统一走 run_coroutine_threadsafe 保证顺序与线程安全
        asyncio.run_coroutine_threadsafe(self._send(event), self._loop)

    # ---- 生命周期（由 WS 处理器在正确上下文调用）----
    def send_run_started(self) -> None:
        self._emit_event("RunStarted", threadId=self.thread_id, runId=self.run_id)

    def send_run_finished(self, result: str = "") -> None:
        self._emit_event("RunFinished",
                         outcome={"type": "success", "result": result},
                         result=result)

    def send_run_error(self, message: str) -> None:
        self._emit_event("RunError", message=message)

    # ---- 兼容旧签名的主入口（业务代码原样调用 emit(kind, payload)）----
    def emit(self, kind: str, payload: Optional[dict] = None) -> None:
        payload = payload or {}
        if kind == "message":
            mid = _new_id("msg")
            self._emit_event("TextMessageStart", messageId=mid, role="assistant")
            self._emit_event("TextMessageContent", messageId=mid,
                             delta=str(payload.get("content") or ""))
            self._emit_event("TextMessageEnd", messageId=mid)
        elif kind == "thinking":
            rid = _new_id("rsn")
            self._emit_event("ReasoningMessageStart", messageId=rid, role="reasoning")
            self._emit_event("ReasoningMessageContent", messageId=rid,
                             delta=str(payload.get("text") or ""))
            self._emit_event("ReasoningMessageEnd", messageId=rid)
        elif kind == "tool":
            tcid = _new_id("tc")
            self._tool_call_id = tcid
            self._emit_event("ToolCallStart", toolCallId=tcid,
                             toolCallName=str(payload.get("name") or "tool"))
            args = payload.get("args")
            args_str = args if isinstance(args, str) else json.dumps(args or {}, ensure_ascii=False)
            self._emit_event("ToolCallArgs", toolCallId=tcid, delta=args_str)
        elif kind == "tool_result":
            tcid = self._tool_call_id or _new_id("tc")
            self._emit_event("ToolCallEnd", toolCallId=tcid)
            self._emit_event("ToolCallResult", messageId=_new_id("msg"),
                             toolCallId=tcid,
                             content=str(payload.get("preview") or ""), role="tool")
            self._tool_call_id = None
        elif kind == "warn":
            self._emit_event("Custom", name="warn",
                             value={"message": str(payload.get("message") or "")})
        elif kind == "error":
            self.send_run_error(str(payload.get("message") or "unknown error"))
        # 其它 kind（如 done）由 WS 处理器直接处理，这里忽略


if __name__ == "__main__":
    # 轻量自测：模拟一次 agent 推送，收集并校验 AG-UI 事件流。
    import asyncio as _asyncio

    captured: list[dict] = []

    async def _fake_send(event: dict) -> None:
        captured.append(event)

    async def _demo() -> None:
        loop = _asyncio.get_running_loop()
        em = AgUiEmitter("tf-1", _new_id("run"), loop, _fake_send)
        em.send_run_started()
        # 子 Agent 思考 + 工具调用 + 结果
        em.emit("thinking", {"text": "先读取剧本工作区…"})
        em.emit("tool", {"name": "get_flowData", "args": {"key": "script"}})
        em.emit("tool_result", {"name": "get_flowData", "preview": '{"events": 12}'})
        em.emit("warn", {"message": "上游未返回工具调用，按纯文本处理"})
        em.emit("message", {"content": "已为你生成分镜草案，请查看创作画布。"})
        em.send_run_finished("已为你生成分镜草案，请查看创作画布。")
        await _asyncio.sleep(0.05)

    _asyncio.run(_demo())

    kinds = [e["type"] for e in captured]
    print("事件流类型序列：")
    for i, e in enumerate(captured):
        print(f"  {i:2d}. {e['type']}")
    expected_prefix = ["RunStarted", "ReasoningMessageStart", "ReasoningMessageContent",
                       "ReasoningMessageEnd", "ToolCallStart", "ToolCallArgs",
                       "ToolCallEnd", "ToolCallResult", "Custom", "TextMessageStart",
                       "TextMessageContent", "TextMessageEnd", "RunFinished"]
    assert kinds == expected_prefix, f"事件序列不符合预期：{kinds}"
    # ToolCallStart 与 ToolCallEnd/Result 必须同一 toolCallId
    start = next(e for e in captured if e["type"] == "ToolCallStart")
    end = next(e for e in captured if e["type"] == "ToolCallEnd")
    res = next(e for e in captured if e["type"] == "ToolCallResult")
    assert start["toolCallId"] == end["toolCallId"] == res["toolCallId"], "toolCallId 配对失败"
    print("\n自测通过：AG-UI 事件流结构正确，toolCallId 配对一致。")
