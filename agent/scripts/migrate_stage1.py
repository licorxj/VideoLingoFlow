# -*- coding: utf-8 -*-
"""阶段 1：Agent 资产归位。

设计原则：
- **复制而非移动**：旧目录完整保留，作为 ``VLF_AGENT_ASSETS=legacy`` 的回滚目标；
- **幂等**：重复执行不会重复破坏（路径替换单向、文件按内容比对覆盖）；
- **行为不变**：只搬资产与改写绝对路径，不改任何业务逻辑；
- SQLite 用在线 ``backup()`` 复制，避免运行中的后端写入导致不一致。

用法（在项目根执行）：
    python agent/scripts/migrate_stage1.py --dry-run
    python agent/scripts/migrate_stage1.py
    python agent/scripts/migrate_stage1.py --rollback   # 只打印回滚指引
"""
from __future__ import annotations

import argparse
import re
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DIR_COPIES: list[tuple[str, str]] = [
    ("backend/config/agent/docs", "agent/instructions"),
    ("backend/config/agent/skills", "agent/skills"),
    ("data/workspace/pi-agent-config", "agent/config"),
    ("data/workspace/pi-attachments", "agent/data/attachments"),
    ("data/workspace/pi-install-staging", "agent/data/staging"),
]

TOP_LEVEL_MD = ("backend/config/agent", "agent/instructions")
FILE_COPIES: list[tuple[str, str]] = [
    ("backend/config/agent/persona.md", "agent/personas/general.md"),
]
SESSIONS_COPY = ("data/workspace/pi-sessions", "agent/data/sessions")
DB_SRC = ROOT / "data/workspace/pi-sessions/pi_sessions.db"
DB_DST = ROOT / "agent/data/sessions/pi_sessions.db"

TEXT_SUFFIXES = {".md", ".py", ".json", ".mjs", ".js", ".ts", ".txt", ".yaml", ".yml", ".bat", ".ps1"}

# 顺序敏感：具体子路径必须在父路径之前，否则会先被替换成 agent/instructions/skills。
PATH_REPLACEMENTS: list[tuple[str, str]] = [
    ("backend/config/agent/skills", "agent/skills"),
    ("backend/config/agent/docs", "agent/instructions"),
    ("backend/config/agent/mcps", "agent/mcp"),
    ("backend/config/agent/mcp", "agent/mcp"),
    ("backend/config/agent", "agent/instructions"),
    ("data/workspace/pi-agent-config", "agent/config"),
    ("data/workspace/pi-install-staging", "agent/data/staging"),
    ("data/workspace/pi-sessions", "agent/data/sessions"),
    ("data/workspace/pi-attachments", "agent/data/attachments"),
]

# 技能脚本原先用 parents[5] 从 backend/config/agent/skills/<pkg>/ 反推项目根，
# 搬到 agent/skills/<pkg>/ 后层级变浅，改为向上查找含 backend/ 的目录，任意层级都成立。
PROJECT_ROOT_RE = re.compile(r"PROJECT_ROOT = Path\(__file__\)\.resolve\(\)\.parents\[\d+\]")
PROJECT_ROOT_NEW = 'PROJECT_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "backend").is_dir())'


def replace_paths(text: str) -> str:
    for old, new in PATH_REPLACEMENTS:
        for sep in ("/", "\\"):
            text = text.replace(old.replace("/", sep), new.replace("/", sep))
    return text


def copy_tree(src: Path, dst: Path, skip=None, written: list[Path] | None = None) -> list[Path]:
    if written is None:
        written = []
    if not src.is_dir():
        return written
    dst.mkdir(parents=True, exist_ok=True)
    for item in sorted(src.iterdir()):
        if skip and skip(item):
            continue
        target = dst / item.name
        if item.is_dir():
            copy_tree(item, target, skip, written)
        else:
            if not target.exists() or target.read_bytes() != item.read_bytes():
                written.append(target)
    return written


def expected_content(src: Path, dst: Path) -> bytes:
    """目标副本应有的内容：文本先做路径改写，其余保持原始字节。"""
    raw = src.read_bytes()
    if dst.suffix.lower() not in TEXT_SUFFIXES:
        return raw
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw
    updated = replace_paths(text)
    if dst.suffix.lower() == ".py":
        updated = PROJECT_ROOT_RE.sub(PROJECT_ROOT_NEW, updated)
    return updated.encode("utf-8")


def collect_copies() -> list[tuple[Path, Path]]:
    """返回 (源文件, 目标文件) 列表，不写磁盘。"""
    pairs: list[tuple[Path, Path]] = []

    def walk(src: Path, dst: Path, skip=None) -> None:
        if not src.is_dir():
            return
        for item in sorted(src.iterdir()):
            if skip and skip(item):
                continue
            target = dst / item.name
            if item.is_dir():
                walk(item, target, skip)
            else:
                pairs.append((item, target))

    # 阶段 2 起 capability-index.md 由 build_capability_catalog.py 生成，迁移不再覆盖
    for src_rel, dst_rel in DIR_COPIES:
        skip = (lambda item: item.name == "capability-index.md") if src_rel.endswith("/docs") else None
        walk(ROOT / src_rel, ROOT / dst_rel, skip)

    src_top, dst_top = TOP_LEVEL_MD
    for item in sorted((ROOT / src_top).glob("*.md")):
        if item.name == "capability-index.md":
            continue
        pairs.append((item, ROOT / dst_top / item.name))

    for src_rel, dst_rel in FILE_COPIES:
        pairs.append((ROOT / src_rel, ROOT / dst_rel))

    src_sessions, dst_sessions = SESSIONS_COPY
    walk(ROOT / src_sessions, ROOT / dst_sessions,
         skip=lambda p: p.name.startswith("pi_sessions.db"))
    return pairs


def rewrite_text(pairs: list[tuple[Path, Path]], dry_run: bool) -> int:
    """对目标副本做路径文本替换；dry-run 时改从源文件统计命中数。"""
    rewritten = 0
    source_by_target = {dst: src for src, dst in pairs if dst.suffix.lower() in TEXT_SUFFIXES}
    for target in sorted(source_by_target):
        # dry-run 且目标尚未生成时用源文件估算；目标已存在则按真实内容判断是否需要改写
        path = target if (not dry_run or target.exists()) else source_by_target[target]
        if not path.is_file():
            continue
        try:
            original = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        updated = replace_paths(original)
        if target.suffix.lower() == ".py":
            updated = PROJECT_ROOT_RE.sub(PROJECT_ROOT_NEW, updated)
        if updated != original:
            rewritten += 1
            if not dry_run:
                target.write_bytes(updated.encode("utf-8"))
    return rewritten


def ensure_skeleton() -> list[Path]:
    """为运行期数据目录生成 .gitkeep，保证新克隆/分发包里目录骨架存在。"""
    created: list[Path] = []
    for sub in ("sessions", "attachments", "staging", "memory"):
        marker = ROOT / "agent" / "data" / sub / ".gitkeep"
        if not marker.is_file():
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("运行期数据目录占位（内容不入库）。\n", encoding="utf-8")
            created.append(marker)
    return created


def copy_database(dry_run: bool) -> str:
    if not DB_SRC.is_file():
        return "旧库不存在，跳过"
    if DB_DST.exists():
        return "新库已存在，跳过复制（仅做路径改写）"
    if dry_run:
        return f"将在线备份 {DB_SRC.name} -> {DB_DST}"
    DB_DST.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(DB_SRC), timeout=5)
    dst = sqlite3.connect(str(DB_DST), timeout=5)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()
    return "已在线备份数据库"


def migrate_db(dry_run: bool) -> int:
    """把新库里所有 TEXT 列中的旧绝对路径改写为新绝对路径。"""
    db = DB_DST if DB_DST.exists() else DB_SRC
    if not db.is_file():
        return 0
    conn = sqlite3.connect(str(db), timeout=5)
    changed = 0
    try:
        tables = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        for table in tables:
            columns = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")
                       if row[2] and str(row[2]).upper().startswith("TEXT")]
            for column in columns:
                rows = conn.execute(
                    f"SELECT rowid, {column} FROM {table} WHERE {column} IS NOT NULL").fetchall()
                for rowid, value in rows:
                    if not isinstance(value, str):
                        continue
                    updated = replace_paths(value)
                    if updated != value:
                        changed += 1
                        if not dry_run:
                            conn.execute(f"UPDATE {table} SET {column}=? WHERE rowid=?",
                                         (updated, rowid))
        if not dry_run:
            conn.commit()
    finally:
        conn.close()
    return changed


def main() -> int:
    parser = argparse.ArgumentParser(description="阶段 1 Agent 资产归位")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不写任何文件")
    parser.add_argument("--rollback", action="store_true", help="打印回滚指引（不做数据操作）")
    args = parser.parse_args()

    if args.rollback:
        print("回滚方式（不删除任何文件）：")
        print("  1. 设置环境变量 VLF_AGENT_ASSETS=legacy 并重启后端；")
        print("  2. agent/paths.py::resolve() 会把全部逻辑资产指回旧目录，")
        print("     旧目录与原 pi_sessions.db 均保持原样；")
        print("  3. 确认无误后可删除 agent/ 下迁入的资产副本。")
        return 0

    pairs = collect_copies()
    pending = [(src, dst) for src, dst in pairs
               if not dst.exists() or dst.read_bytes() != expected_content(src, dst)]
    print(f"[阶段 1] {'DRY-RUN' if args.dry_run else 'APPLY'}  项目根={ROOT}")
    for src_rel, dst_rel in DIR_COPIES:
        print(f"  copy  {src_rel}/  ->  {dst_rel}/")
    print(f"  copy  {SESSIONS_COPY[0]}/  ->  {SESSIONS_COPY[1]}/  (排除 DB)")
    print(f"  copy  {TOP_LEVEL_MD[0]}/*.md  ->  {TOP_LEVEL_MD[1]}/")
    print(f"  copy  persona.md  ->  agent/personas/general.md")

    skeleton: list[Path] = []
    if not args.dry_run:
        for src, dst in pending:
            dst.parent.mkdir(parents=True, exist_ok=True)
            content = expected_content(src, dst)
            if content != src.read_bytes():
                dst.write_bytes(content)
            else:
                shutil.copy2(src, dst)
        skeleton = ensure_skeleton()

    rewritten = rewrite_text(pairs, args.dry_run)
    db_note = copy_database(args.dry_run)
    db_cells = migrate_db(args.dry_run)

    print(f"  待复制/更新文件：{len(pending)}")
    print(f"  目录骨架占位：{len(skeleton)}")
    print(f"  文本路径改写文件：{rewritten}")
    print(f"  数据库：{db_note}；TEXT 单元格改写：{db_cells}")
    if args.dry_run:
        print("  DRY-RUN 未写入任何文件")
    else:
        print("  完成。旧目录保持原样；设 VLF_AGENT_ASSETS=legacy 可一键回滚。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
