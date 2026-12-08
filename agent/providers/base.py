# -*- coding: utf-8 -*-
"""智能体抽象基类与探测契约。

任意智能体（Pi / 未来的其他 Agent）接入本项目只需实现 :class:`AgentProvider`
并在 ``agent/manifest.json`` 注册；协议层、探测层与前端列表都不需要改动。
事件协议固定为 AG-UI，私有协议必须自带 translator。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

EVENT_PROTOCOL = "ag-ui"

# 能力协商的标准键；前端按此决定显示哪些交互面板。
CAPABILITY_KEYS: tuple[str, ...] = (
    "file_upload",
    "image_input",
    "skills",
    "mcp",
    "tool_calls",
    "reasoning",
    "streaming",
)

# 能力实现模式：native=运行时原生工具，prompt_mention=提示词提及注入，none=未实现。
CAPABILITY_MODES: tuple[str, ...] = ("native", "prompt_mention", "none")

CheckStatus = Literal["pass", "fail", "skip"]


@dataclass(frozen=True)
class ProbeCheck:
    name: str
    status: CheckStatus
    message: str
    detail: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ProbeResult:
    provider_id: str
    healthy: bool
    checks: list[ProbeCheck] = field(default_factory=list)
    deep: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "healthy": self.healthy,
            "deep": self.deep,
            "error": self.error,
            "checks": [check.to_dict() for check in self.checks],
        }


class AgentProvider(ABC):
    """智能体后端契约。同步方法用于描述/探测，异步方法用于会话执行。"""

    id: str = ""
    label: str = ""
    description: str = ""
    version: str = "0"
    event_protocol: str = EVENT_PROTOCOL

    # ---- 描述与能力协商 ----
    @abstractmethod
    def capabilities(self) -> dict[str, bool]:
        """返回 CAPABILITY_KEYS 的子集，值为是否可用。"""

    @abstractmethod
    def capability_modes(self) -> dict[str, str]:
        """返回能力实现模式（native / prompt_mention / none）。"""

    @abstractmethod
    def runtime_info(self) -> dict[str, Any]:
        """轻量运行时诊断，禁止启动子进程或发起网络请求。"""

    # ---- 探测 ----
    @abstractmethod
    def probe(self, deep: bool = False) -> ProbeResult:
        """契约自检。默认只做静态检查；deep=True 才允许真实启动 CLI。"""

    # ---- 会话执行契约（阶段 3 起由统一网关调用）----
    @abstractmethod
    async def create_session(self, spec: dict[str, Any]) -> dict[str, Any]:
        """创建会话，返回 {session_id, seq, messages}。"""

    @abstractmethod
    async def prompt(self, session_id: str, text: str, extras: dict[str, Any] | None = None) -> dict[str, Any]:
        """发送消息。extras 可含 attachments / images / streaming_behavior。"""

    @abstractmethod
    async def abort(self, session_id: str) -> None:
        """中止当前运行。"""

    @abstractmethod
    async def close_session(self, session_id: str) -> None:
        """关闭会话并释放运行时资源。"""

    @abstractmethod
    def events_url(self, session_id: str) -> str:
        """返回直出 AG-UI 标准事件的 SSE/WS 地址。"""

    # ---- 通用实现 ----
    def describe(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "description": self.description,
            "version": self.version,
            "event_protocol": self.event_protocol,
            "capabilities": self.capabilities(),
            "capability_modes": self.capability_modes(),
            "required_contract": [
                "capabilities", "capability_modes", "runtime_info", "probe",
                "create_session", "prompt", "abort", "close_session", "events_url",
            ],
        }

    @staticmethod
    def check(name: str, status: CheckStatus, msg: str, **detail: Any) -> ProbeCheck:
        return ProbeCheck(name=name, status=status, message=msg, detail=detail or None)
