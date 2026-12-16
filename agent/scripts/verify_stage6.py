# -*- coding: utf-8 -*-
"""智能体分组节点（pi_agent / expert_agent）适配回归验证。

不启动 Pi、不联网：用假 client 复现真实事件序列，验证节点在
「新的 agent 执行后端」事件形态下能正确收尾、取消、超时与验收。

覆盖：
1. 正常链路：agent_start → text_delta → message_end → agent_settled，产出解析与收拢；
2. 只在 agent_end 给出完整文本（无 text_delta）时的兜底；
3. agent_end(willRetry=True) 不算结束（重试轮次继续等）；
4. 取消：cancel_callback 在等待期间变为 True → abort + 抛「任务已取消」；
5. 超时：timeout 秒数用尽 → abort + 明确报错；
6. pi_closed 且无输出 → 报进程退出错误，而不是误报「未返回 [PI_TASK_DONE]」；
7. 事件循环内调用（asyncio.run 环境）不再直接失败；
8. 真实事件循环内发起 await 时 fake 里没有阻塞调用（回归 asyncio.run 的坑）。

用法：python agent/scripts/verify_stage6.py
退出码 0 表示全部通过。
"""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.steps import s_pi_agent as pi_mod  # noqa: E402
from backend.steps.s_pi_agent import DONE_MARKER, S_PiAgent  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


DONE_PAYLOAD = {DONE_MARKER: None}
DONE_TEXT = '产物已生成\n' + DONE_MARKER + '\n{"status": "success", "message": "ok", "outputs": {"1": "hello", "2": "cache/out.json"}}'


class FakeClient:
    """按脚本顺序在 subscribe 后把事件推给监听器；prompt 只做记录。"""

    def __init__(self, script: list[dict], *, close_after: bool = True) -> None:
        self.script = script
        self.listeners: list = []
        self.prompted: list[tuple[str, str | None, float]] = []
        self.aborted = 0
        self.closed = 0
        self.stderr_tail = ["fake stderr line"] if close_after else []

    def subscribe(self, listener):
        self.listeners.append(listener)
        return lambda: None

    async def _emit(self, event: dict) -> None:
        for listener in list(self.listeners):
            await listener(event)

    async def prompt(self, message, streaming_behavior=None, timeout=30, images=None):
        self.prompted.append((message, streaming_behavior, timeout))
        for event in self.script:
            await self._emit(event)
            await asyncio.sleep(0)
        return {"success": True}

    async def abort(self, timeout: float = 10) -> None:
        self.aborted += 1

    async def close(self) -> None:
        self.closed += 1


def _text_event(text: str) -> list[dict]:
    return [
        {"type": "agent_start"},
        {"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "delta": "思考"}},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": text}},
        {"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}},
        {"type": "agent_end", "willRetry": False, "messages": [{"role": "assistant", "content": [{"type": "text", "text": text}]}]},
        {"type": "agent_settled"},
    ]


def run_node(script: list[dict], task_dir: Path, *, config: dict | None = None,
             cancel_after: int | None = None, client: FakeClient | None = None) -> tuple[dict | None, Exception | None, FakeClient]:
    """在无事件循环的线程（同步）里跑一次节点，替换 workflow_session 为假实现。"""
    from backend.pi_rpc import manager as manager_mod

    fake = client or FakeClient(script)
    polls = {"n": 0}

    async def _fake_workflow_session(self, **kwargs):  # noqa: ANN001
        return fake

    original = manager_mod.PiSessionManager.workflow_session
    manager_mod.PiSessionManager.workflow_session = _fake_workflow_session  # type: ignore[assignment]

    def cancel_cb() -> bool:
        polls["n"] += 1
        return cancel_after is not None and polls["n"] > cancel_after

    node = S_PiAgent()
    node._node_id = "n1"
    node._node_config = {
        "persona": "测试人设",
        "inputCount": 1,
        "outputCount": 2,
        "output_items": [
            {"port": "输出1", "type": "text"},
            {"port": "输出2", "type": "json"},
        ],
        **(config or {}),
    }
    node._step_inputs = {"input_1": "hello"}
    try:
        return node.run(str(task_dir), callback=lambda p, m: None, cancel_callback=cancel_cb), None, fake
    except Exception as exc:  # noqa: BLE001
        return None, exc, fake
    finally:
        manager_mod.PiSessionManager.workflow_session = original  # type: ignore[assignment]


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="vlf_stage6_"))
    try:
        # 1. 正常链路
        task1 = work / "t1"
        (task1 / "cache").mkdir(parents=True)
        (task1 / "cache" / "out.json").write_text('{"a":1}', encoding="utf-8")
        out, err, fake = run_node(_text_event(DONE_TEXT), task1)
        check("正常链路返回成功", err is None and isinstance(out, dict), f"err={err}")
        if out:
            check("文本产物进入 output_1", out["outputs"]["output_1"] == "hello", str(out["outputs"].get("output_1")))
            check("文件产物复制到 cache", out["outputs"]["output_2"].startswith("cache/agent_n1_2"), str(out["outputs"].get("output_2")))
            check("产物清单完整", out.get("artifacts") == [f"cache/{Path(out['outputs']['output_2']).name}"], str(out.get("artifacts")))
        check("prompt 以 steer 发送", bool(fake.prompted) and fake.prompted[0][1] == "steer", str(fake.prompted[:1]))
        check("正常结束后关闭会话", fake.closed == 1, f"closed={fake.closed}")

        # 2. 只有 agent_end 的完整文本（无 text_delta）
        task2 = work / "t2"
        (task2 / "cache").mkdir(parents=True)
        script2 = [
            {"type": "agent_end", "willRetry": False, "messages": [{"role": "assistant", "content": [{"type": "text", "text": DONE_TEXT}]}]},
            {"type": "agent_settled"},
        ]
        out2, err2, _ = run_node(script2, task2)
        check("无增量时用 message 文本兜底", err2 is None and out2 and out2["outputs"]["output_1"] == "hello", f"err={err2}")

        # 3. willRetry 的 agent_end 不算结束
        task3 = work / "t3"
        (task3 / "cache").mkdir(parents=True)
        script3 = [
            {"type": "agent_end", "willRetry": True, "messages": [{"role": "assistant", "content": [{"type": "text", "text": "重试中"}]}]},
            {"type": "agent_start"},
            {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": DONE_TEXT}},
            {"type": "agent_end", "willRetry": False, "messages": [{"role": "assistant", "content": [{"type": "text", "text": DONE_TEXT}]}]},
            {"type": "agent_settled"},
        ]
        out3, err3, _ = run_node(script3, task3)
        check("willRetry 轮次不提前收尾", err3 is None and out3 and out3["outputs"]["output_1"] == "hello", f"err={err3}")

        # 4. 取消
        task4 = work / "t4"
        (task4 / "cache").mkdir(parents=True)
        silent = FakeClient([{"type": "agent_start"}])
        out4, err4, fake4 = run_node([], task4, cancel_after=2, client=silent)
        check("等待期间取消会抛错", err4 is not None and "取消" in str(err4), str(err4))
        check("取消时调用了 abort", fake4.aborted >= 1, f"aborted={fake4.aborted}")
        check("取消后仍关闭会话", fake4.closed == 1, f"closed={fake4.closed}")

        # 5. 超时（节点 timeout 60 秒下限 -> 用 0.3 秒的短超时走 monkeypatch）
        task5 = work / "t5"
        (task5 / "cache").mkdir(parents=True)
        original_timeout = S_PiAgent._node_timeout_seconds
        S_PiAgent._node_timeout_seconds = lambda self, config: 0.3  # type: ignore[assignment]
        try:
            out5, err5, fake5 = run_node([], task5, client=FakeClient([{"type": "agent_start"}]))
        finally:
            S_PiAgent._node_timeout_seconds = original_timeout  # type: ignore[assignment]
        check("超时会中止并报错", err5 is not None and "超时" in str(err5), str(err5))
        check("超时调用了 abort", fake5.aborted >= 1, f"aborted={fake5.aborted}")

        # 6. 进程退出且无输出
        task6 = work / "t6"
        (task6 / "cache").mkdir(parents=True)
        out6, err6, _ = run_node([{"type": "pi_closed"}], task6)
        check("进程退出无输出时给出准确错误", err6 is not None and "进程" in str(err6), str(err6))

        # 7. 事件循环内调用：同步 run() 不再因 asyncio.run 直接失败
        task7 = work / "t7"
        (task7 / "cache").mkdir(parents=True)

        async def _inside_loop() -> tuple[dict | None, Exception | None]:
            from backend.pi_rpc import manager as manager_mod

            fake7 = FakeClient(_text_event(DONE_TEXT))

            async def _fake_ws(self, **kwargs):  # noqa: ANN001
                return fake7

            original = manager_mod.PiSessionManager.workflow_session
            manager_mod.PiSessionManager.workflow_session = _fake_ws  # type: ignore[assignment]
            node = S_PiAgent()
            node._node_id = "n7"
            node._node_config = {"persona": "p", "output_items": [{"port": "输出1", "type": "text"}]}
            node._step_inputs = {}
            loop = asyncio.get_running_loop()
            try:
                # 放进线程池执行，模拟工作流管理器的真实调度方式
                return await loop.run_in_executor(None, lambda: _safe_run(node, task7))
            finally:
                manager_mod.PiSessionManager.workflow_session = original  # type: ignore[assignment]

        def _safe_run(node, task_dir):  # noqa: ANN001
            try:
                return node.run(str(task_dir), callback=lambda p, m: None), None
            except Exception as exc:  # noqa: BLE001
                return None, exc

        got, err7 = asyncio.run(_inside_loop())
        check("线程池调度下节点可正常完成", err7 is None and got and got["outputs"]["output_1"] == "hello", f"err={err7}")

        # 8. _run_coro_sync 在已有事件循环时的行为（直接调用也不应抛 “already running”）
        async def _direct():
            return pi_mod._run_coro_sync(_return_value())

        async def _return_value():
            return "loop-safe"

        value = asyncio.run(_direct())
        check("已有事件循环时 _run_coro_sync 可用", value == "loop-safe", str(value))

        # 9. expert_agent 继承同一链路
        from backend.steps.s_expert_agent import S_ExpertAgent

        task8 = work / "t8"
        (task8 / "cache").mkdir(parents=True)
        from backend.pi_rpc import manager as manager_mod

        from backend.steps.s_expert_agent import S_ExpertAgent as _SA

        _orig_pack = _SA._pack_info
        _SA._pack_info = lambda self, pack_id: {"pack_id": pack_id, "display_name": "假专家团", "summary": "用于回归测试", "skills": [], "docs": []}  # type: ignore[assignment]
        fake8 = FakeClient(_text_event(DONE_TEXT))

        async def _fake_ws(self, **kwargs):  # noqa: ANN001
            return fake8

        original = manager_mod.PiSessionManager.workflow_session
        manager_mod.PiSessionManager.workflow_session = _fake_ws  # type: ignore[assignment]
        try:
            expert = S_ExpertAgent()
            expert._node_id = "e1"
            expert._node_config = {"persona": "专家", "pack_id": "fake-pack", "output_items": [{"port": "输出1", "type": "text"}]}
            expert._step_inputs = {}
            expert_out = expert.run(str(task8), callback=lambda p, m: None)
            check("expert_agent 复用执行链路", expert_out.get("outputs", {}).get("output_1") == "hello", str(expert_out)[:120])
        except Exception as exc:  # noqa: BLE001
            check("expert_agent 复用执行链路", False, str(exc)[:120])
        finally:
            manager_mod.PiSessionManager.workflow_session = original  # type: ignore[assignment]
            _SA._pack_info = _orig_pack  # type: ignore[assignment]
    finally:
        shutil.rmtree(work, ignore_errors=True)

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\n{passed}/{len(RESULTS)} 通过")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
