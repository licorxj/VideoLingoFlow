# -*- coding: utf-8 -*-
"""阶段 1 回归验证：资产路径、扫描、附件/图片、DB、探针与回滚开关。

用法：python agent/scripts/verify_stage1.py
退出码 0 表示全部通过。不启动 Pi CLI，不修改任何既有资产（临时附件会自动清理）。
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import paths  # noqa: E402
from backend.pi_rpc import get_pi_manager  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


def norm(value) -> str:
    return str(value).replace("\\", "/")


def main() -> int:
    print("=== 阶段 1 回归验证 ===")

    # 1) 统一资产解析
    targets = {
        "instructions": "agent/instructions",
        "skills": "agent/skills",
        "mcp": "agent/mcp",
        "config": "agent/config",
        "sessions": "agent/data/sessions",
        "attachments": "agent/data/attachments",
        "staging": "agent/data/staging",
        "db": "agent/data/sessions/pi_sessions.db",
    }
    for kind, expected in targets.items():
        value = paths.resolve(kind)
        check(f"resolve:{kind}", norm(value).endswith(expected), norm(value))
    # 阶段 4：已装配则必须切到统一目录；未装配的克隆允许自动回退
    new_runtime = paths.asset_root("runtime") / "pi"
    if new_runtime.is_dir():
        check("runtime 已切换到 agent/runtime/pi", paths.runtime_root() == new_runtime,
              norm(paths.runtime_root()))
    else:
        check("runtime 未装配时回退 thirdparty/pi",
              norm(paths.runtime_root()).endswith("thirdparty/pi"), norm(paths.runtime_root()))

    # 2) 一键回滚开关
    os.environ["VLF_AGENT_ASSETS"] = "legacy"
    legacy = paths.resolve("skills")
    check("legacy 回滚到旧路径", norm(legacy).endswith("backend/config/agent/skills"), norm(legacy))
    os.environ.pop("VLF_AGENT_ASSETS", None)
    check("回滚开关可恢复", norm(paths.resolve("skills")).endswith("agent/skills"))
    os.environ["VLF_AGENT_RUNTIME"] = "legacy"
    runtime_legacy = paths.runtime_root()
    check("runtime 单独回滚到 thirdparty/pi", norm(runtime_legacy).endswith("thirdparty/pi"),
          norm(runtime_legacy))
    os.environ.pop("VLF_AGENT_RUNTIME", None)

    # 3) 资产内容
    skills_root = paths.resolve("skills")
    instructions_root = paths.resolve("instructions")
    config_root = paths.resolve("config")
    packs = [p for p in skills_root.iterdir() if p.is_dir()]
    docs = list(instructions_root.glob("*.md"))
    check("技能包已归位", len(packs) >= 10, f"{len(packs)} 个")
    check("指导文档已归位", len(docs) >= 10, f"{len(docs)} 份")
    check("path-policy.mjs 已归位", (config_root / "path-policy.mjs").is_file())
    check("models.json 已归位", (config_root / "models.json").is_file())
    check("人设已归位", (paths.resolve("personas") / "general.md").is_file())
    guide = skills_root / "local-material-search" / "material_search.py"
    check("技能脚本项目根推算已修正",
          guide.is_file() and "PROJECT_ROOT = next(" in guide.read_text(encoding="utf-8"))

    # 4) 数据库
    db_file = paths.db_path()
    check("会话库已归位", db_file.is_file(), norm(db_file))
    conn = sqlite3.connect(str(db_file), timeout=5)
    tables = [r[0] for r in conn.execute(
        "select name from sqlite_master where type=? and name not like ?", ("table", "sqlite_%"))]
    cols = {t: [r[1] for r in conn.execute("PRAGMA table_info(" + t + ")")
                if r[2] and str(r[2]).upper().startswith("TEXT")] for t in tables}
    values = [v for t in tables for c in cols[t]
              for (v,) in conn.execute("select " + c + " from " + t + " where " + c + " is not null").fetchall()
              if isinstance(v, str)]
    stale = [v for v in values if "backend/config/agent" in v or "data/workspace/pi-" in v]
    check("会话库无残留旧路径", not stale, f"残留 {len(stale)} 处")
    conn.close()

    # 5) 业务行为（不启动 CLI）
    manager = get_pi_manager()
    settings = manager.settings()
    base_docs = [Path(p) for p in settings.get("base_docs_paths", [])]
    check("默认知识文档全部存在", bool(base_docs) and all(p.is_file() for p in base_docs),
          f"{len(base_docs)} 份")
    check("默认知识文档指向 agent/instructions",
          all("agent/instructions" in norm(p) for p in base_docs))

    scanned_docs = manager.scan("docs")
    check("scan(docs) 返回新目录文档",
          len(scanned_docs) >= 10 and all("agent/instructions" in norm(d["path"]) for d in scanned_docs),
          f"{len(scanned_docs)} 份")
    skill_candidates = manager._integration_candidates("skill")
    mcp_candidates = manager._integration_candidates("mcp")
    check("技能候选首选 agent/skills", "agent/skills" in norm(skill_candidates[0]))
    check("MCP 候选首选 agent/mcp", "agent/mcp" in norm(mcp_candidates[0]))

    # 6) 附件 / 图片链路（创建后自动清理）
    session = "__stage1_verify__"
    try:
        saved = manager.save_attachment(session, "probe.txt", b"stage1")
        attachment = Path(saved["path"])
        check("附件写入 agent/data/attachments",
              "agent/data/attachments" in norm(attachment) and attachment.is_file(), norm(attachment))
        check("附件路径白名单通过", manager._resolve_attachment_path(saved["path"]).is_file())
        context = manager._read_attachment_context([saved["path"]])
        check("附件上下文注入通过", "probe.txt" in context)

        png = manager.save_attachment(session, "probe.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
        check("图片魔数识别", bool(png.get("is_image")) and png.get("mime_type") == "image/png",
              str(png.get("mime_type")))
        images = manager.load_images([png["path"]])
        check("图片转 ImageContent", len(images) == 1 and images[0]["type"] == "image")
    finally:
        shutil.rmtree(manager._attachment_dir(session), ignore_errors=True)

    # 7) 配置与代码引用
    from backend.config.config_manager import config
    check("pi.session_root 已切换", config.get("pi.session_root") == "agent/data/sessions",
          str(config.get("pi.session_root")))
    for rel in ("backend/pi_rpc/manager.py", "backend/pi_rpc/client.py",
                "backend/steps/s_expert_agent.py"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        check(f"{rel} 无旧资产硬编码",
              all(token not in text for token in ("pi-agent-config", "pi-install-staging",
                                                 "pi-attachments", "pi-sessions")))

    # 8) 契约接口与探针
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.api import agent_providers
    from agent.providers import registry
    app = FastAPI()
    app.include_router(agent_providers.router, prefix="/api/agents")
    client = TestClient(app)
    response = client.get("/api/agents/providers")
    # 顶层 stage 随后续阶段推进只增不减，此处只校验契约接口可用且健康
    check("GET /api/agents/providers", response.status_code == 200
          and response.json().get("stage", 0) >= 1 and response.json().get("healthy"),
          f"status={response.status_code}")
    probe = registry.detect(force=True)
    check("provider probe 全绿", probe["healthy"],
          ",".join(i["id"] for i in probe["providers"] if not i["healthy"]))

    # 9) 可选：真实启动一次 Pi CLI，验证新配置目录/path-policy 扩展能被加载
    if "--cli" in sys.argv:
        import asyncio

        async def _probe_cli() -> bool:
            session = "__stage1_cli_probe__"
            client = await get_pi_manager().create(session_id=session, project_id=session)
            started = not client.info.closed
            await get_pi_manager().close(session)
            conn = sqlite3.connect(str(paths.db_path()), timeout=5)
            for table in ("pi_sessions", "pi_session_history"):
                try:
                    conn.execute("delete from " + table + " where project_id=?", (session,))
                except sqlite3.Error:
                    pass
            conn.commit()
            conn.close()
            shutil.rmtree(paths.resolve("sessions") / session, ignore_errors=True)
            return started

        try:
            check("Pi CLI 实弹启动/关闭", asyncio.run(_probe_cli()))
        except Exception as exc:
            check("Pi CLI 实弹启动/关闭", False, str(exc)[:200])

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"=== 结果：{passed}/{len(RESULTS)} 通过，失败 {failed} ===")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
