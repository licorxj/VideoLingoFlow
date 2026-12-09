# -*- coding: utf-8 -*-
"""Pi 私有事件 → AG-UI 标准事件转换器（仅用于 SSE 出口）。

作用范围：``GET /api/pi/sessions/{id}/events`` 对外事件流。
``PiRpcClient._publish`` 产出的私有事件保持原样，进程内消费者
（``manager._persist_event`` / ``steps/s_pi_agent.py`` / ``utils/hyperframes.py``）
继续消费原始 dict，不受本模块影响。

设计要点：
- 一轮 prompt = 一次 AG-UI run（RunStarted … RunFinished）；
- 用标准 TextMessage*/ReasoningMessage*/ToolCall* 事件，前端与 Toonflow
  创作 Agent 共用同一套 AG-UI 消费层（``frontend/src/lib/aguiSocket.ts``）；
- Start/End 成对由 ``_text_open``/``_reason_open`` 标记保证，且 Content 到达时
  可懒补 Start —— 断线重连从历史中途回放也不会丢文本。

AG-UI 事件 schema：https://docs.ag-ui.com/concepts/events
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _extract_text(content: Any) -> str:
    """Pi 的 message.content 可能是字符串或 [{type:"text", text:"..."}] 数组。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
            elif isinstance(item, str):
                parts.append(item)
        return "".join(parts)
    return ""


class PiAgUiTranslator:
    """有状态翻译器：单个 Pi 事件 → 0..N 个 AG-UI 事件。"""

    def __init__(self, thread_id: str):
        self.thread_id = thread_id
        self.run_id = f"pi-{thread_id}"
        self._msg_id: str | None = None
        self._msg_role: str | None = None
        self._reason_id: str | None = None
        self._text_open = False
        self._reason_open = False
        self._text_emitted = False
        self._run_open = False
        self._finished = False

    def _base(self, event_type: str, **fields: Any) -> dict:
        return {"type": event_type, "timestamp": int(time.time() * 1000), **fields}

    # ---- 生命周期 ----
    def _reset_messages(self) -> None:
        self._msg_id = None
        self._msg_role = None
        self._reason_id = None
        self._text_open = False
        self._reason_open = False
        self._text_emitted = False

    def _ensure_run(self) -> list[dict]:
        """确保当前有一个 AG-UI run；断线回放从历史中途开始时也能懒补。"""
        if self._run_open:
            return []
        self._run_open = True
        self._finished = False
        self.run_id = _new_id("run")
        return [self._base("RunStarted", threadId=self.thread_id, runId=self.run_id)]

    def _reset_run(self) -> list[dict]:
        # Pi 内部重试会再发 agent_start，此时 _run_open 仍为 True，
        # _ensure_run 返回空 → 复用同一个 run，只重置消息状态。
        out = self._ensure_run()
        self._reset_messages()
        return out

    def _finish(self) -> list[dict]:
        if self._finished:
            return []
        self._finished = True
        self._run_open = False
        # 文本增量已在 TextMessageContent 中下发，此处只报运行结束
        return [self._base("RunFinished", outcome={"type": "success", "result": ""}, result="")]

    # ---- 文本 / 推理消息（懒补 Start，保证 Start/End 成对）----
    def _open_text(self) -> list[dict]:
        if self._text_open:
            return []
        if not self._msg_id:
            self._msg_id = _new_id("msg")
        self._text_open = True
        return [self._base("TextMessageStart", messageId=self._msg_id, role="assistant")]

    def _close_text(self) -> list[dict]:
        if not self._text_open or not self._msg_id:
            return []
        out = [self._base("TextMessageEnd", messageId=self._msg_id)]
        self._text_open = False
        return out

    def _open_reason(self) -> list[dict]:
        if self._reason_open:
            return []
        if not self._reason_id:
            self._reason_id = _new_id("rsn")
        self._reason_open = True
        return [self._base("ReasoningMessageStart", messageId=self._reason_id, role="reasoning")]

    def _close_reason(self) -> list[dict]:
        if not self._reason_open or not self._reason_id:
            return []
        out = [self._base("ReasoningMessageEnd", messageId=self._reason_id)]
        self._reason_open = False
        self._reason_id = None
        return out

    # ---- 主入口 ----
    def translate(self, event: dict) -> list[dict]:
        kind = event.get("type")
        if kind == "agent_start":
            # Pi CLI 在 LLM 失败时会内部重试，每轮都发 agent_start。
            # 一次 prompt 只能对应一个 AG-UI run，重试轮次复用该 run。
            self._finished = False
            return self._reset_run()
        if self._finished:
            # 一轮已结束，忽略尾部事件（agent_settled / pi_closed 等）
            return []
        # 回放中途（after 落在 run 中间）懒补 RunStarted，保证协议完整
        return self._ensure_run() + self._inner(event)

    def _inner(self, event: dict) -> list[dict]:
        kind = event.get("type")
        seq = event.get("seq", -1)

        if kind == "agent_end":
            # willRetry=True 表示 CLI 内部仍在重试，本轮未真正结束
            return [] if event.get("willRetry") else self._finish()
        if kind in {"agent_settled", "pi_closed"}:
            return self._finish()
        if kind == "pi_error":
            if self._finished:
                return []
            self._finished = True
            self._run_open = False
            return [self._base("RunError", message=str(event.get("error") or "Pi 运行失败"))]

        if kind == "turn_start":
            return [self._base("StepStarted", stepName="turn")]
        if kind == "turn_end":
            return [self._base("StepFinished", stepName="turn")]

        if kind == "message_start":
            msg = event.get("message") or {}
            self._msg_role = msg.get("role")
            if self._msg_role == "assistant":
                self._msg_id = _new_id("msg")
                self._text_open = False
                self._text_emitted = False
            return []

        if kind == "message_end":
            msg = event.get("message") or {}
            out: list[dict] = []
            # 非流式 / 错误恢复路径：CLI 只在 message_end 给出完整正文。
            # 仅当本条 assistant 消息从未下发过增量时才补发，避免与 text_delta 重复。
            full = _extract_text(msg.get("content"))
            if self._msg_role == "assistant" and not self._text_emitted and full:
                out += self._open_text()
                out.append(self._base("TextMessageContent", messageId=self._msg_id, delta=full))
                self._text_emitted = True
            out += self._close_text()
            self._msg_id = None
            self._msg_role = None
            self._text_emitted = False
            return out

        if kind == "message_update":
            sub = event.get("assistantMessageEvent") or {}
            sub_type = sub.get("type")
            delta = str(sub.get("delta") or "")
            if sub_type == "thinking_start":
                self._reason_id = _new_id("rsn")
                self._reason_open = False
                return self._open_reason()
            if sub_type == "thinking_delta":
                if not delta:
                    return []
                return self._open_reason() + [self._base(
                    "ReasoningMessageContent", messageId=self._reason_id, delta=delta)]
            if sub_type == "thinking_end":
                return self._close_reason()
            if sub_type == "text_start":
                return self._open_text()
            if sub_type == "text_delta":
                if not delta:
                    return []
                out = self._open_text() + [self._base(
                    "TextMessageContent", messageId=self._msg_id, delta=delta)]
                self._text_emitted = True
                return out
            if sub_type == "text_end":
                return self._close_text()
            # toolcall_* 由下方 tool_execution_* 完整事件表达，避免重复
            return []

        if kind == "tool_execution_start":
            tcid = str(event.get("toolCallId") or f"tc-{seq}")
            args = event.get("args")
            args_str = args if isinstance(args, str) else json.dumps(args or {}, ensure_ascii=False)
            return [
                self._base("ToolCallStart", toolCallId=tcid,
                           toolCallName=str(event.get("toolName") or "tool")),
                self._base("ToolCallArgs", toolCallId=tcid, delta=args_str),
            ]
        if kind == "tool_execution_end":
            tcid = str(event.get("toolCallId") or f"tc-{seq}")
            result = event.get("result")
            content = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
            return [
                self._base("ToolCallEnd", toolCallId=tcid),
                self._base("ToolCallResult", messageId=_new_id("msg"), toolCallId=tcid,
                           content=content, role="tool"),
            ]

        # queue_update / extension_* / response 等不面向 UI，忽略
        return []


if __name__ == "__main__":
    # 轻量自测：模拟一轮 prompt 的 Pi 事件序列，校验 AG-UI 事件流与 Start/End 配对
    feed = [
        {"type": "agent_start", "seq": 0},
        {"type": "turn_start", "seq": 1},
        {"type": "message_start", "message": {"role": "assistant"}, "seq": 2},
        {"type": "message_update", "assistantMessageEvent": {"type": "thinking_start"}, "seq": 3},
        {"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "delta": "先查资料"}, "seq": 4},
        {"type": "message_update", "assistantMessageEvent": {"type": "thinking_end"}, "seq": 5},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_start"}, "seq": 6},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "你好"}, "seq": 7},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "，已就绪"}, "seq": 8},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_end"}, "seq": 9},
        {"type": "message_end", "seq": 10},
        {"type": "tool_execution_start", "toolCallId": "t1", "toolName": "bash", "args": {"cmd": "ls"}, "seq": 11},
        {"type": "tool_execution_end", "toolCallId": "t1", "result": "ok", "seq": 12},
        {"type": "turn_end", "seq": 13},
        {"type": "agent_end", "seq": 14},
        {"type": "agent_settled", "seq": 15},
    ]
    tr = PiAgUiTranslator("sess-1")
    out: list[dict] = []
    for e in feed:
        out.extend(tr.translate(e))
    types = [e["type"] for e in out]
    print("AG-UI 事件流：", types)

    assert types[0] == "RunStarted" and types[-1] == "RunFinished"
    assert types.count("RunFinished") == 1, "agent_end + agent_settled 不能重复结束"
    assert types.count("TextMessageStart") == 1 and types.count("TextMessageEnd") == 1
    assert types.count("ReasoningMessageStart") == 1 and types.count("ReasoningMessageEnd") == 1
    mids = {e["messageId"] for e in out if e["type"] in ("TextMessageStart", "TextMessageContent", "TextMessageEnd")}
    assert len(mids) == 1, "同一条消息的 messageId 必须一致"
    start = next(e for e in out if e["type"] == "ToolCallStart")
    end = next(e for e in out if e["type"] == "ToolCallEnd")
    result = next(e for e in out if e["type"] == "ToolCallResult")
    assert start["toolCallId"] == end["toolCallId"] == result["toolCallId"]

    # 回放中途容错：从 text_delta 开始（丢失 Start）也能懒补
    tr2 = PiAgUiTranslator("sess-1")
    replay = [e for e in feed if e["seq"] >= 8]
    out2: list[dict] = []
    for e in replay:
        out2.extend(tr2.translate(e))
    kinds2 = [e["type"] for e in out2]
    assert "TextMessageStart" in kinds2 and "TextMessageContent" in kinds2, "回放中途需懒补 Start"
    print("回放中途容错序列：", kinds2)

    # 非流式 / 错误恢复：CLI 只在 message_end 给出完整正文，且不得混入 user 文本
    feed_nonstream = [
        {"type": "agent_start", "seq": 0},
        {"type": "message_start", "message": {"role": "user", "content": [{"type": "text", "text": "问"}]}, "seq": 1},
        {"type": "message_end", "message": {"role": "user", "content": [{"type": "text", "text": "问"}]}, "seq": 2},
        {"type": "message_start", "message": {"role": "assistant", "content": []}, "seq": 3},
        {"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "答"}]}, "seq": 4},
        {"type": "agent_end", "seq": 5},
    ]
    tr3 = PiAgUiTranslator("sess-1")
    out3: list[dict] = []
    for e in feed_nonstream:
        out3.extend(tr3.translate(e))
    contents3 = [e.get("delta") for e in out3 if e["type"] == "TextMessageContent"]
    assert contents3 == ["答"], f"应只补发 assistant 正文：{contents3}"
    assert sum(e["type"] == "TextMessageStart" for e in out3) == 1
    assert sum(e["type"] == "TextMessageEnd" for e in out3) == 1
    print("非流式 message_end 补发正文：", [e["type"] for e in out3])

    # 增量与完整正文同时存在时不得重复
    feed_both = [
        {"type": "agent_start", "seq": 0},
        {"type": "message_start", "message": {"role": "assistant"}, "seq": 1},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "增"}, "seq": 2},
        {"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "增量"}]}, "seq": 3},
        {"type": "agent_end", "seq": 4},
    ]
    tr4 = PiAgUiTranslator("sess-1")
    out4: list[dict] = []
    for e in feed_both:
        out4.extend(tr4.translate(e))
    contents4 = [e.get("delta") for e in out4 if e["type"] == "TextMessageContent"]
    assert contents4 == ["增"], f"增量与完整正文重复：{contents4}"
    print("增量+完整正文去重：", contents4)

    # Pi 内部重试：多轮 agent_start/turn_* 只能产生一个 RunStarted/RunFinished，
    # 否则前端 onRunStarted/onRunFinished 会反复触发、busy 状态卡死。
    feed_retry = [
        {"type": "agent_start", "seq": 0},
        {"type": "turn_start", "seq": 1},
        {"type": "message_start", "message": {"role": "assistant"}, "seq": 2},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "片段A"}, "seq": 3},
        {"type": "message_end", "seq": 4},
        {"type": "turn_end", "seq": 5},
        {"type": "agent_end", "willRetry": True, "seq": 6},
        {"type": "agent_start", "seq": 7},
        {"type": "turn_start", "seq": 8},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "片段B"}, "seq": 9},
        {"type": "turn_end", "seq": 10},
        {"type": "agent_end", "seq": 11},
        {"type": "agent_settled", "seq": 12},
    ]
    tr5 = PiAgUiTranslator("sess-1")
    out5: list[dict] = []
    for e in feed_retry:
        out5.extend(tr5.translate(e))
    types5 = [e["type"] for e in out5]
    assert types5.count("RunStarted") == 1, f"重试轮次重复开 run：{types5}"
    assert types5.count("RunFinished") == 1, f"重试轮次重复结束 run：{types5}"
    assert [e.get("delta") for e in out5 if e["type"] == "TextMessageContent"] == ["片段A", "片段B"]
    print("重试轮次单 run：", types5)

    print("\n自测通过：AG-UI 事件流、Start/End 配对、toolCallId 一致、断线回放容错、"
          "非流式补发与去重、重试单 run 均正确。")
