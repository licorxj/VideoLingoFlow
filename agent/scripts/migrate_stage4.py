# -*- coding: utf-8 -*-
"""阶段 4：把 Pi 运行时装配到 ``agent/runtime/pi``（幂等，不删除旧目录）。

背景：``thirdparty/pi`` 约 306 MB / 3317 个已入库文件，其中 ``node_modules``
250 MB，且 ``@earendil-works/*`` 是指向旧 packages 的 Junction。整目录复制
既会让仓库翻倍，又会让新 runtime 实际加载旧目录的代码。

因此采用「装配」而非「复制」：
- 根 package.json / package-lock / 所有包的 package.json 与 dist 真实复制（约 18 MB）；
- node_modules 默认用 Junction 复用旧目录（零复制），其中 workspace 包
  ``@earendil-works/*`` 重新绑定到**新目录**的 packages，保证代码真的切换；
- ``--deps copy`` 会把第三方依赖实体复制过来（供阶段 5 删除旧目录前使用）；
- 装配产物由 .gitignore 整体排除，不入库；未装配的克隆自动回退 thirdparty/pi。

用法：
    python agent/scripts/migrate_stage4.py --dry-run
    python agent/scripts/migrate_stage4.py                    # junction（默认、秒级）
    python agent/scripts/migrate_stage4.py --deps copy        # 完全独立副本
    python agent/scripts/migrate_stage4.py --clean            # 移除装配产物（回退旧 runtime）

回滚：设 ``VLF_AGENT_RUNTIME=legacy`` 或 ``VLF_AGENT_ASSETS=legacy`` 无需删文件。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "thirdparty" / "pi"
DST = ROOT / "agent" / "runtime" / "pi"
ROOT_FILES = ("package.json", "package-lock.json", ".npmrc")

_stats = {"copy": 0, "link": 0, "skip": 0, "remove": 0}
_dry_run = False
_deps_mode = "junction"


def _log(msg: str) -> None:
    print(msg, flush=True)


def _is_link(path: Path) -> bool:
    """Windows Junction 在 Python 3.10 里 is_symlink()=False、也没有 is_junction()，
    但 os.readlink() 可读。把它当普通目录递归删除会删穿到源目录，必须先识别。"""
    if path.is_symlink():
        return True
    try:
        os.readlink(path)
        return True
    except (OSError, ValueError):
        return False


def _link_target(path: Path) -> Path | None:
    try:
        raw = os.readlink(path)
    except (OSError, ValueError):
        return None
    # Windows Junction 目标形如 \\?\Y:\...，去掉前缀才能与 SRC 做 relative_to
    if raw.startswith("\\\\?\\"):
        raw = raw[4:]
    return Path(raw)


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.stat().st_size == b.stat().st_size and a.read_bytes() == b.read_bytes()
    except OSError:
        return False


def _ensure_dir(path: Path) -> None:
    if not _dry_run:
        path.mkdir(parents=True, exist_ok=True)


def _copy_file(src: Path, dst: Path) -> None:
    if dst.is_file() and _same_file(src, dst):
        _stats["skip"] += 1
        return
    if _dry_run:
        _stats["copy"] += 1
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    _stats["copy"] += 1


def _copy_tree(src: Path, dst: Path) -> None:
    for item in src.rglob("*"):
        if item.is_file() and not _is_link(item):
            _copy_file(item, dst / item.relative_to(src))


def _make_link(link: Path, target: Path) -> None:
    if link.exists() or _is_link(link):
        current = _link_target(link)
        if current is not None and current.resolve() == target.resolve():
            _stats["skip"] += 1
            return
        _remove(link)
    if _dry_run:
        _stats["link"] += 1
        return
    link.parent.mkdir(parents=True, exist_ok=True)
    # mklink /J 必须传绝对路径；对 link 用 abspath（resolve 会跟随已有 junction 指到目标）
    proc = subprocess.run(["cmd", "/c", "mklink", "/J",
                           os.path.abspath(str(link)), os.path.abspath(str(target))],
                          capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"mklink /J 失败：{link} -> {target}；{(proc.stderr or proc.stdout).decode('utf-8', 'replace')[:200]}")
    _stats["link"] += 1


def _copy_or_link(src: Path, dst: Path) -> None:
    if _deps_mode == "copy" and src.is_dir() and not _is_link(src):
        if dst.is_dir() and not _is_link(dst):
            _stats["skip"] += 1
            return
        if _dry_run:
            _stats["copy"] += 1
            return
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dst)
        _stats["copy"] += 1
    else:
        _make_link(dst, src)


def _remove(path: Path) -> None:
    """只删除链接/装配产物本身，绝不跟随 Junction 删到源目录。"""
    if not path.exists() and not _is_link(path):
        return
    if _dry_run:
        _stats["remove"] += 1
        return
    if _is_link(path) or path.is_file():
        if _is_link(path) and path.is_dir():
            path.rmdir()
        else:
            path.unlink()
        _stats["remove"] += 1
        return
    for child in list(path.iterdir()):
        _remove(child)
    path.rmdir()
    _stats["remove"] += 1


def _workspace_targets() -> dict[str, Path]:
    """把 @earendil-works/* 的 Junction 目标从旧 packages 映射到新 packages。"""
    mapping: dict[str, Path] = {}
    scope = SRC / "node_modules" / "@earendil-works"
    if not scope.is_dir():
        return mapping
    for item in scope.iterdir():
        target = _link_target(item)
        if target is None:
            continue
        try:
            rel = target.resolve().relative_to(SRC.resolve())
        except ValueError:
            continue
        if rel.parts and rel.parts[0] == "packages":
            mapping[item.name] = DST / rel
    return mapping


def assemble() -> None:
    if not (SRC / "packages" / "coding-agent" / "dist" / "cli.js").is_file():
        raise SystemExit(f"源运行时不完整：缺少 {SRC / 'packages' / 'coding-agent' / 'dist' / 'cli.js'}")
    _ensure_dir(DST)

    for name in ROOT_FILES:
        src = SRC / name
        if src.is_file():
            _copy_file(src, DST / name)

    packages = 0
    for manifest in sorted((SRC / "packages").rglob("package.json")):
        if "node_modules" in manifest.parts:
            continue
        rel_dir = manifest.parent.relative_to(SRC)
        _copy_file(manifest, DST / rel_dir / "package.json")
        dist = manifest.parent / "dist"
        if dist.is_dir():
            _copy_tree(dist, DST / rel_dir / "dist")
        packages += 1

    # node_modules：一级项复用源，workspace 包重新绑定到新 packages
    src_modules = SRC / "node_modules"
    dst_modules = DST / "node_modules"
    if not src_modules.is_dir():
        raise SystemExit(f"源运行时缺少 node_modules：{src_modules}")
    _ensure_dir(dst_modules)
    workspace = _workspace_targets()
    for item in sorted(src_modules.iterdir(), key=lambda p: p.name):
        if item.name == "@earendil-works":
            scope = dst_modules / item.name
            _ensure_dir(scope)
            for sub in sorted((item).iterdir(), key=lambda p: p.name):
                target = workspace.get(sub.name)
                if target is not None:
                    _make_link(scope / sub.name, target)
                else:
                    _copy_or_link(sub, scope / sub.name)
        else:
            _copy_or_link(item, dst_modules / item.name)

    version = "unknown"
    try:
        version = json.loads((SRC / "packages" / "coding-agent" / "package.json")
                            .read_text(encoding="utf-8-sig")).get("version", "unknown")
    except (OSError, json.JSONDecodeError):
        pass

    if not _dry_run:
        (DST / "runtime.json").write_bytes((json.dumps({
            "schema_version": "1.0",
            "stage": 4,
            "source": "thirdparty/pi",
            "version": version,
            "deps_mode": _deps_mode,
            "assembled_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "packages": packages,
            "copied": _stats["copy"],
            "linked": _stats["link"],
            "note": "本目录为装配产物，不入库；删除后 resolve('runtime') 自动回退 thirdparty/pi。",
        }, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    _log(f"[阶段 4] {'DRY-RUN' if _dry_run else 'ASSEMBLE'} 源={SRC}")
    _log(f"  目标={DST} 版本={version} 包数={packages} deps={_deps_mode}")
    _log(f"  复制={_stats['copy']} 链接={_stats['link']} 跳过={_stats['skip']} 移除={_stats['remove']}")
    if _dry_run:
        _log("  DRY-RUN，未写入任何文件")
    else:
        cli = DST / "packages" / "coding-agent" / "dist" / "cli.js"
        _log(f"  CLI 入口：{cli}（{'存在' if cli.is_file() else '缺失'}）")


def clean() -> None:
    if not DST.exists():
        _log("装配目录不存在，无需清理")
        return
    for item in sorted(DST.iterdir(), key=lambda p: p.name):
        _remove(item)
    if not _dry_run and DST.is_dir():
        DST.rmdir()
    _log(f"[阶段 4] 清理完成：移除 {_stats['remove']} 项；resolve('runtime') 将回退 thirdparty/pi")


def main() -> int:
    parser = argparse.ArgumentParser(description="阶段 4 Pi 运行时装配")
    parser.add_argument("--dry-run", action="store_true", help="只统计，不写盘")
    parser.add_argument("--deps", choices=("junction", "copy"), default="junction",
                        help="node_modules 处理方式：junction 复用（默认）/ copy 实体复制")
    parser.add_argument("--clean", action="store_true", help="移除装配产物，回退到旧 runtime")
    args = parser.parse_args()

    global _dry_run, _deps_mode
    _dry_run = args.dry_run
    _deps_mode = args.deps
    if os.name != "nt" and not args.dry_run and not args.clean:
        _log("[WARN] 非 Windows 平台的 Junction 可能不可用；建议 --deps copy")
    if args.clean:
        clean()
    else:
        assemble()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
