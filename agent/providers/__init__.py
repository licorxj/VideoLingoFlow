# -*- coding: utf-8 -*-
"""智能体 provider 包。导入本包不会触发任何探测或子进程启动。"""
from .base import (
    CAPABILITY_KEYS,
    CAPABILITY_MODES,
    EVENT_PROTOCOL,
    AgentProvider,
    ProbeCheck,
    ProbeResult,
)

__all__ = [
    "AgentProvider", "ProbeCheck", "ProbeResult",
    "EVENT_PROTOCOL", "CAPABILITY_KEYS", "CAPABILITY_MODES",
]


def get_registry():
    """按需加载探测注册表（避免包导入时执行检查）。"""
    from . import registry
    return registry
