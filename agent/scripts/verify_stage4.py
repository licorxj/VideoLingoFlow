# -*- coding: utf-8 -*-
"""阶段 4 回归验证：Pi runtime 装配、路径切换、实弹启动与阶段 1~3 不退化。

用法：python agent/scripts/verify_stage4.py [--cli]
  --cli 额外做一次 Pi RPC 模式启动冒烟（含 vlf 扩展，约 5s）。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import paths  # noqa: E402

SRC = ROOT / "thirdparty" / "pi"
DST = ROOT / "agent" / "runtime" / "pi"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" {detail}" if detail else ""))


def norm(path: Path) -> str:
    return str(path).replace("\\", "/")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_migrator():
    spec = importlib.util.spec_from_file_location("migrate_stage4", ROOT / "agent" / "scripts" / "migrate_stage4.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    with_cli = "--cli" in sys.argv
    print("=== 阶段 4 回归验证 ===")

    # 1) manifest / 契约
    manifest = json.loads((ROOT / "agent" / "manifest.json").read_text(encoding="utf-8-sig"))
    check("manifest stage=4", manifest["stage"] == 4)
    check("pinned runtime=agent/runtime/pi",
          manifest["runtime"]["pinned_runtime"] == "agent/runtime/pi"
          and manifest["runtime"]["fallback"] == "thirdparty/pi")
    check("runtime 版本如实标注 0.84.1", manifest["runtime"]["version"] == "0.84.1")
    check("阶段 3 能力网关仍在清单",
          manifest["capabilities"]["stage"] == 3
          and manifest["capabilities"]["invoke_enabled"] is True)
    check("阶段 3 MCP 入口已登记", manifest["mcp"]["stage"] == 3
          and (ROOT / "agent" / manifest["mcp"]["server"]).is_file()
          and (ROOT / "agent" / manifest["mcp"]["pi_extension"]).is_file())
    check("迁移 pending 已移除 runtime 切换项",
          not any("agent/runtime/pi（阶段 4）" in p for p in manifest["migration"]["pending"]))

    # 2) 路径解析与回滚
    expected = paths.asset_root("runtime") / "pi"
    check("runtime_root() 指向装配目录", paths.runtime_root() == expected, norm(paths.runtime_root()))
    check("resolve('runtime') 与 runtime_root 一致", paths.resolve("runtime") == paths.runtime_root())
    os.environ["VLF_AGENT_RUNTIME"] = "legacy"
    check("VLF_AGENT_RUNTIME=legacy 回退旧目录",
          norm(paths.runtime_root()).endswith("thirdparty/pi"), norm(paths.runtime_root()))
    os.environ.pop("VLF_AGENT_RUNTIME", None)
    os.environ["VLF_AGENT_ASSETS"] = "legacy"
    check("VLF_AGENT_ASSETS=legacy 同样回退 runtime",
          norm(paths.runtime_root()).endswith("thirdparty/pi"))
    os.environ.pop("VLF_AGENT_ASSETS", None)
    check("回滚开关可恢复", paths.runtime_root() == expected)

    # 3) 装配产物
    runtime_meta_file = DST / "runtime.json"
    check("runtime.json 存在", runtime_meta_file.is_file())
    meta = json.loads(runtime_meta_file.read_text(encoding="utf-8-sig")) if runtime_meta_file.is_file() else {}
    check("装配元数据一致", meta.get("stage") == 4 and meta.get("version") == "0.84.1"
          and meta.get("source") == "thirdparty/pi", str(meta.get("deps_mode")))
    cli = DST / "packages" / "coding-agent" / "dist" / "cli.js"
    check("CLI 入口完整", cli.is_file())
    check("模型清单目录完整", (DST / "packages" / "ai" / "dist" / "providers" / "data").is_dir())
    check("node_modules 可见", (DST / "node_modules").is_dir())
    src_pkgs = [p for p in (SRC / "packages").rglob("package.json") if "node_modules" not in p.parts]
    check("包清单复制完整",
          all((DST / p.parent.relative_to(SRC) / "package.json").is_file() for p in src_pkgs),
          f"{len(src_pkgs)} 包")
    check("dist 与源头一致", sha(cli) == sha(SRC / "packages" / "coding-agent" / "dist" / "cli.js"))

    # 4) workspace 依赖必须重绑到新目录（否则「切换」名不副实）
    migrator = load_migrator()
    remap = migrator._workspace_targets()
    scope = DST / "node_modules" / "@earendil-works"
    bad = []
    for name, target in remap.items():
        link = scope / name
        current = migrator._link_target(link)
        if current is None or current.resolve() != target.resolve():
            bad.append(name)
    check("workspace 重绑映射存在", len(remap) >= 8, f"{len(remap)} 项")
    check("workspace 全部指向新 packages", not bad, ",".join(bad))

    # 5) 装配产物不入库
    ignored = subprocess.run(["git", "check-ignore", "-q", str(cli)], cwd=str(ROOT)).returncode
    check("装配产物被 .gitignore 排除", ignored == 0)
    check("runtime/README.md 已入库", (ROOT / "agent" / "runtime" / "README.md").is_file())

    # 6) manager 默认引用 + 实弹启动
    from backend.pi_rpc.manager import PiSessionManager, _find_node_executable
    mgr = PiSessionManager()
    info = mgr.diagnose()
    check("manager 默认 cli_path 指向新目录", norm(Path(info["cli_path"])).startswith(norm(expected)),
          info["status"])
    check("diagnose 状态 available", info["status"] == "available", info.get("message", ""))
    # diagnose() 把启动结果放在 checks.launch，失败时 status 会变成 launch_failed
    check("diagnose 真实启动 CLI 成功",
          info.get("checks", {}).get("launch") is True and info["status"] != "launch_failed",
          str(info.get("launch_error", ""))[:120])
    check("models() 从新目录读到模型", len(mgr.models()) > 0, f"{len(mgr.models())} 个")

    node_path = str(_find_node_executable())
    version = subprocess.run([node_path, str(cli), "--version"], cwd=str(DST),
                             capture_output=True, text=True, timeout=60,
                             encoding="utf-8", errors="replace")
    check("CLI --version 实弹", version.returncode == 0 and "0.84.1" in (version.stdout or ""),
          (version.stdout or version.stderr or "").strip()[:80])

    if with_cli:
        ext = paths.asset_root("mcp") / "vlf-capabilities" / "extension.mjs"
        policy = paths.resolve("config") / "path-policy.mjs"
        args = [node_path, str(cli), "--mode", "rpc", "--provider", "videolingo",
                "--model", "vlf-agent", "--system-prompt", "stage4 probe",
                "--tools", "read,vlf_tools,vlf_invoke",
                "--session-dir", str(ROOT / "agent" / "data" / "staging" / "_stage4_probe"),
                "--no-extensions", "--extension", str(policy), "--extension", str(ext),
                "--no-skills", "--no-context-files", "--no-approve"]
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, cwd=str(DST))
        time.sleep(5)
        alive = proc.poll() is None
        if alive:
            proc.kill()
        out, err = proc.communicate(timeout=15)
        stderr_text = (err or b"").decode("utf-8", "replace")
        check("RPC 启动含 vlf 扩展不报错", alive and "Error" not in stderr_text and "typebox" not in stderr_text,
              stderr_text[:150])

    # 7) 装配脚本幂等
    dry = subprocess.run([sys.executable, str(ROOT / "agent" / "scripts" / "migrate_stage4.py"), "--dry-run"],
                         cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace")
    dry_text = dry.stdout or ""
    copy_line = next((line for line in dry_text.splitlines() if "复制=" in line), "")
    check("二次装配不需要重新复制/链接", dry.returncode == 0 and "复制=0" in copy_line and "链接=0" in copy_line,
          copy_line.strip()[:120])
    clean_dry = subprocess.run([sys.executable, str(ROOT / "agent" / "scripts" / "migrate_stage4.py"),
                                "--dry-run", "--clean"], cwd=str(ROOT), capture_output=True,
                               text=True, encoding="utf-8", errors="replace")
    check("--clean 可执行", clean_dry.returncode == 0)
    check("--clean dry-run 未破坏装配", cli.is_file())

    # 8) 阶段 1~3 不退化
    for script in ("verify_stage1.py", "verify_stage2.py", "verify_stage3.py"):
        result = subprocess.run([sys.executable, str(ROOT / "agent" / "scripts" / script)],
                                cwd=str(ROOT), capture_output=True, text=True,
                                encoding="utf-8", errors="replace")
        last = (result.stdout or result.stderr).strip().splitlines()
        check(f"{script} 全绿", result.returncode == 0, (last[-1] if last else "")[:120])

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"=== 结果：{passed}/{len(RESULTS)} 通过，失败 {failed} ===")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
