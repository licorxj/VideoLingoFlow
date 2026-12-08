# -*- coding: utf-8 -*-
"""agent/ 资产路径的唯一解析入口。

阶段 1：Agent 资产读写统一经 :func:`resolve` 解析，消除 ``backend/config/agent``、
``data/workspace/pi-*`` 的散落路径。旧目录保留为兼容 fallback。

环境变量：
- ``VLF_AGENT_ROOT`` 覆盖资产根目录（便于分发包/测试隔离）；
- ``VLF_AGENT_ASSETS=legacy`` 一键回滚到全部旧路径（不删任何文件）；
- ``VLF_AGENT_RUNTIME=legacy`` 只把 Pi 运行时回退到 ``thirdparty/pi``。

阶段 4：``runtime/pi`` 由 ``scripts/migrate_stage4.py`` 装配（不入库），
未装配的克隆会自动回退 ``thirdparty/pi``，不会中断服务。
"""
from __future__ import annotations

import os
from pathlib import Path

AGENT_ROOT_ENV = "VLF_AGENT_ROOT"

ASSET_ROOTS: dict[str, str] = {
    "runtime": "runtime",
    "providers": "providers",
    "personas": "personas",
    "skills": "skills",
    "mcp": "mcp",
    "models": "models",
    "capabilities": "capabilities",
    "instructions": "instructions",
    "tools": "tools",
    "config": "config",
    "data": "data",
    "scripts": "scripts",
}

# 契约先声明子路径，避免阶段 1~3 落地时再次散落；磁盘目录按需创建。
ASSET_SUBPATHS: dict[str, tuple[str, ...]] = {
    "runtime": ("pi",),
    "mcp": ("vlf-capabilities", "thirdparty"),
    "capabilities": ("nodes", "api", "db", "workflows", "models", "tools"),
    "data": ("sessions", "attachments", "staging", "memory", "audit"),
}


def project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def agent_root() -> Path:
    override = os.environ.get(AGENT_ROOT_ENV, "").strip()
    return Path(override) if override else project_root() / "agent"


def asset_root(name: str) -> Path:
    if name not in ASSET_ROOTS:
        raise KeyError(f"Unknown agent asset root: {name}")
    return agent_root() / ASSET_ROOTS[name]


def asset_path(name: str, *parts: str) -> Path:
    return asset_root(name).joinpath(*parts)


def manifest_path() -> Path:
    return agent_root() / "manifest.json"


def contract_path() -> Path:
    return asset_path("providers", "schema.json")


def ensure_dirs() -> list[Path]:
    """显式创建全部契约目录。阶段 0 不自动调用，供阶段 1 迁移脚本使用。"""
    created: list[Path] = []
    for name in ASSET_ROOTS:
        root = asset_root(name)
        targets = [root, *(root / part for part in ASSET_SUBPATHS.get(name, ()))]
        for path in targets:
            if not path.is_dir():
                path.mkdir(parents=True, exist_ok=True)
                created.append(path)
    return created


def legacy_paths() -> dict[str, Path]:
    """阶段 1 待迁移的旧路径（只读声明，不改任何现有行为）。"""
    root = project_root()
    return {
        "agent_docs": root / "backend" / "config" / "agent",
        "pi_config": root / "data" / "workspace" / "pi-agent-config",
        "pi_sessions": root / "data" / "workspace" / "pi-sessions",
        "pi_attachments": root / "data" / "workspace" / "pi-attachments",
        "pi_staging": root / "data" / "workspace" / "pi-install-staging",
        "pi_runtime": root / "thirdparty" / "pi",
    }


# 逻辑资产 → (统一后的相对路径, 阶段 1 之前的相对路径)。
# resolve() 依据磁盘存在性与 VLF_AGENT_ASSETS 在两者之间选择，实现平滑迁移与回滚。
ASSET_TARGETS: dict[str, tuple[str, str]] = {
    "instructions": ("agent/instructions", "backend/config/agent/docs"),
    "docs_index": ("agent/instructions", "backend/config/agent"),
    "skills": ("agent/skills", "backend/config/agent/skills"),
    "mcp": ("agent/mcp", "backend/config/agent/mcp"),
    "personas": ("agent/personas", "backend/config/agent"),
    "config": ("agent/config", "data/workspace/pi-agent-config"),
    "sessions": ("agent/data/sessions", "data/workspace/pi-sessions"),
    "attachments": ("agent/data/attachments", "data/workspace/pi-attachments"),
    "staging": ("agent/data/staging", "data/workspace/pi-install-staging"),
    "db": ("agent/data/sessions/pi_sessions.db", "data/workspace/pi-sessions/pi_sessions.db"),
    "runtime": ("agent/runtime/pi", "thirdparty/pi"),
}

ASSET_MODE_ENV = "VLF_AGENT_ASSETS"
RUNTIME_MODE_ENV = "VLF_AGENT_RUNTIME"


def asset_mode() -> str:
    """``legacy`` 强制使用旧路径（一键回滚）；其余值均使用统一资产目录。"""
    return "legacy" if os.environ.get(ASSET_MODE_ENV, "").strip().lower() == "legacy" else "agent"


def resolve(kind: str) -> Path:
    """返回逻辑资产的实际路径。

    优先级：强制 legacy → 新路径（若已存在）→ 旧路径。
    阶段 1 迁移脚本生成新目录后自动切换；若新目录被删除也能自动回退，不会中断服务。
    """
    if kind not in ASSET_TARGETS:
        raise KeyError(f"Unknown agent asset: {kind}")
    new_rel, old_rel = ASSET_TARGETS[kind]
    root = project_root()
    if asset_mode() == "legacy":
        return root / old_rel
    new_path = root / new_rel
    return new_path if new_path.exists() else root / old_rel


def runtime_root() -> Path:
    """Pi CLI 运行时根目录（阶段 4）。

    优先 ``agent/runtime/pi`` 装配产物；未装配或 ``VLF_AGENT_RUNTIME=legacy``
    / ``VLF_AGENT_ASSETS=legacy`` 时回退 ``thirdparty/pi``。
    """
    if os.environ.get(RUNTIME_MODE_ENV, "").strip().lower() == "legacy":
        return project_root() / ASSET_TARGETS["runtime"][1]
    return resolve("runtime")


def resolve_file(kind: str, name: str) -> Path:
    return resolve(kind) / name


def db_path() -> Path:
    """会话库强制落在统一目录；文件不存在时由 PiSessionStore 自动建表。

    不做存在性回退，否则新克隆/分发包里 ``agent/data/`` 为空时会写回旧库，
    造成新旧数据分叉。仅 ``VLF_AGENT_ASSETS=legacy`` 可显式回滚。
    """
    if asset_mode() == "legacy":
        return project_root() / ASSET_TARGETS["db"][1]
    return project_root() / ASSET_TARGETS["db"][0]

