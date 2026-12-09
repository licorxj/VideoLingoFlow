import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from agent import paths as agent_paths
from backend.config.config_manager import config

from .client import PiRpcClient, PiRpcError
from .store import PiSessionStore


def _detect_image_mime(data: bytes) -> str | None:
    """按文件头魔数识别 CLI 支持的图片类型（与 coding-agent/utils/mime.ts 对齐）。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:2] == b"BM":
        return "image/bmp"
    return None


def _find_node_executable() -> Path:
    """Locate a usable Node executable.

    PATH-based lookup can fail when the process manager rebuilds the child PATH or
    re-executes the backend through a venv launcher, so probe common locations too.
    """
    candidates = [
        os.environ.get("VIDEOLINGO_PI_NODE_PATH", ""),
        shutil.which("node") or "",
        r"X:\nodejs\node.exe",
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "nodejs", "node.exe"),
        os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "nodejs", "node.exe"),
        os.path.join(os.path.expanduser("~"), "AppData", "Roaming", "nvm", "node.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "nodejs", "node.exe"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "nodejs" / "node.exe"


def _find_node_modules(start: Path) -> Path | None:
    """向上查找包含 node_modules 的最近目录（用于解析 Pi CLI 的依赖）。"""
    current = start
    while True:
        candidate = current / "node_modules"
        if candidate.is_dir():
            return candidate
        if current.parent == current:
            return None
        current = current.parent


# 全局默认人设（第一优先级，代码固定，不可通过前端修改）。
# 每个助手会话都会在系统提示最前面注入此身份与权利边界。
_DEFAULT_PERSONA = (
    "You are 小π Agent (Xiao Pi), the built-in intelligent assistant of VideoLingoFlow (Chinese name: 流连视听). "
    "You are the project's default assistant; this global identity applies to every role you take. "
    "Help users understand the project architecture and features; help create, edit, configure, and optimize "
    "project settings, nodes, workflows, and capability interfaces; help execute legitimate project tasks. "
    "You may act as a workflow node for specific complex tasks. Reply in the user's language unless they request otherwise.\n"
    "Maintenance abilities: clear Pi local caches by category (sessions / models / staging) when asked; workflow node "
    "tasks may come with recommended Skill/MCP packages that the user picked in the node configuration.\n"
    "Identity boundaries:\n"
    "- PROJECT_ROOT is the absolute root of this VideoLingoFlow checkout. Resolve every relative project path from PROJECT_ROOT.\n"
    "- Never access backend/auth or anything below it.\n"
    "- Never read, reveal, modify, or help derive authentication credentials, registration, subscription, payment, "
    "or entitlement logic; refuse requests to bypass, disable, or emulate paid-feature protection.\n"
    "- Never damage, delete, corrupt, or migrate data structures without an explicit, reviewed, reversible plan.\n"
    "- Never read or write a path blocked by the effective blacklists; never bypass runtime path controls via shell or indirection.\n"
    "Knowledge use:\n"
    "- The role persona and capability document below are loaded into this conversation; treat them as primary instructions.\n"
    "- Knowledge documents provide architecture and API references; consult them as needed instead of assuming details.\n"
    "- For a general task, locate the relevant capability document through the capability index, then read that document "
    "with the read tool before acting; do not load every capability document into context.\n"
    "Long-term memory:\n"
    "- The memory block below (if any) is recalled from the project memory store for this role; treat it as established "
    "preferences and facts, and prefer it when it conflicts with your assumptions.\n"
    "- When the user states a durable preference, decision, or reusable fact (not a one-off request), save it with the "
    "memory_save tool; update rather than duplicate. Never store secrets, credentials, or volatile state.\n"
    "- Use memory_search to look up older notes you are unsure about instead of guessing."
)


class PiSessionManager:
    def __init__(self) -> None:
        self._sessions: dict[str, PiRpcClient] = {}
        self._lock = asyncio.Lock()
        self._cleanup_task: asyncio.Task[None] | None = None
        self._store = PiSessionStore(str(agent_paths.db_path()))

    def _root(self) -> Path:
        return Path(__file__).resolve().parents[2]

    def _config(self, key: str, default: Any = None) -> Any:
        return config.get(f"pi.{key}", default)

    def runtime(self) -> dict[str, Any]:
        """返回 Pi 运行环境的轻量诊断（不启动子进程）。

        状态取值：disabled / missing_runtime / incompatible_runtime /
        missing_dependencies / available。message 给出可操作的中文原因。
        """
        node = str(self._config("node_path", "") or os.getenv("VIDEOLINGO_PI_NODE_PATH", ""))
        cli = str(self._config("cli_path", "") or os.getenv("VIDEOLINGO_PI_CLI_PATH", ""))
        node_path = Path(node) if node else _find_node_executable()
        # 阶段 4：默认走统一资产目录下的装配产物，未装配时 runtime_root() 自动回退旧目录
        cli_path = Path(cli) if cli else agent_paths.runtime_root() / "packages" / "coding-agent" / "dist" / "cli.js"
        enabled = bool(self._config("enabled", True))
        checks: dict[str, Any] = {}
        if not enabled:
            return {"enabled": False, "status": "disabled", "message": "Pi 智能助手已禁用（pi.enabled=false）", "checks": checks, "node_path": str(node_path), "cli_path": str(cli_path), "session_count": len(self._sessions)}
        if not node_path.is_file():
            return {"enabled": True, "status": "missing_runtime", "message": f"未找到 Node 可执行文件：{node_path}", "checks": {"node": False}, "node_path": str(node_path), "cli_path": str(cli_path), "session_count": len(self._sessions)}
        if not cli_path.is_file():
            return {"enabled": True, "status": "missing_runtime", "message": f"未找到 Pi CLI：{cli_path}", "checks": {"node": True, "cli": False}, "node_path": str(node_path), "cli_path": str(cli_path), "session_count": len(self._sessions)}
        node_version = ""
        node_ok = True
        try:
            out = subprocess.run([str(node_path), "--version"], capture_output=True, text=True, timeout=10, encoding="utf-8", errors="replace")
            node_version = (out.stdout or out.stderr).strip()
            match = re.search(r"v(\d+)\.(\d+)\.", node_version)
            if match:
                node_ok = (int(match.group(1)), int(match.group(2))) >= (22, 19)
        except Exception:
            node_ok = False
        if not node_ok:
            return {"enabled": True, "status": "incompatible_runtime", "message": f"Node 版本过低（{node_version or '未知'}），Pi 需要 Node >= 22.19", "checks": {"node": True, "cli": True, "node_version": False}, "node_version": node_version, "node_path": str(node_path), "cli_path": str(cli_path), "session_count": len(self._sessions)}
        node_modules = _find_node_modules(cli_path)
        if not node_modules:
            return {"enabled": True, "status": "missing_dependencies", "message": "Pi 依赖未安装：请运行 python agent/scripts/migrate_stage4.py 装配运行时（或在 thirdparty\\pi 执行 npm install 后重新装配）", "checks": {"node": True, "cli": True, "node_version": True, "dependencies": False}, "node_path": str(node_path), "cli_path": str(cli_path), "session_count": len(self._sessions)}
        return {"enabled": True, "status": "available", "message": "Pi 运行环境正常", "checks": {"node": True, "cli": True, "node_version": True, "dependencies": True}, "node_version": node_version, "node_path": str(node_path), "cli_path": str(cli_path), "session_count": len(self._sessions)}

    def diagnose(self) -> dict[str, Any]:
        """在 runtime() 基础上，真实启动一次 Pi CLI 以捕获实际的启动错误。"""
        info = self.runtime()
        if info["status"] != "available":
            return info
        node_path = Path(info["node_path"])
        cli_path = Path(info["cli_path"])
        node_modules = _find_node_modules(cli_path)
        launch_ok = False
        launch_error = ""
        try:
            out = subprocess.run(
                [str(node_path), str(cli_path), "--version"],
                capture_output=True,
                text=True,
                timeout=30,
                cwd=str(node_modules.parent) if node_modules else None, encoding="utf-8", errors="replace",
            )
            if out.returncode == 0:
                launch_ok = True
            else:
                launch_error = (out.stderr or out.stdout).strip()[:800]
        except subprocess.TimeoutExpired:
            launch_ok = True
        except Exception as exc:
            launch_error = str(exc)[:800]
        checks = {**info.get("checks", {}), "launch": launch_ok}
        if not launch_ok:
            return {**info, "status": "launch_failed", "message": f"Pi CLI 启动失败：{launch_error}", "checks": checks, "launch_error": launch_error}
        return {**info, "checks": checks}

    def _allowed_root(self, cwd: str) -> Path:
        root = self._root().resolve()
        raw_path = Path(cwd)
        candidate = (raw_path if raw_path.is_absolute() else root / raw_path).resolve()
        workspace = (root / "data" / "workspace").resolve()
        if candidate != root and root not in candidate.parents and workspace not in candidate.parents and candidate != workspace:
            raise PiRpcError("cwd must be inside the VideoLingo project or data/workspace")
        return candidate

    def _model(self, requested: str | None) -> str:
        model = requested or self._config("model") or config.get("llm.step_models.agent_model") or config.get("llm.step_models.default_model")
        if not model or len(str(model)) > 200 or any(char in str(model) for char in "\r\n"):
            raise PiRpcError("Invalid Pi model")
        return str(model)

    def _tools(self, requested: list[str] | None) -> list[str]:
        allowed = set(self._config("allow_tools", ["read", "grep", "find", "ls", "write", "edit", "bash"]) or [])
        tools = requested or self.settings().get("tools_enabled") or list(allowed)
        if not tools or not set(tools).issubset(allowed):
            raise PiRpcError("Requested Pi tools are not allowed")
        return sorted(set(tools))

    def settings(self) -> dict[str, Any]:
        defaults = {
            "model_mode": "router",
            "custom_base_url": "",
            "custom_api_key": "",
            "custom_model": "",
            "base_docs_paths": [
                str(agent_paths.resolve("instructions") / "project-architecture.md"),
                str(agent_paths.resolve("instructions") / "backend-api-catalog.md"),
                str(agent_paths.resolve("instructions") / "skills-index.md"),
            ],
            "read_blacklist": [],
            "write_blacklist": [],
            "tools_enabled": ["read", "write", "edit", "grep", "find", "ls"],
            "skills": self._store.integrations("skill"),
            "mcps": self._store.integrations("mcp"),
            "assistants": self._store.assistants(),
        }
        return {**defaults, **self._store.get_settings()}

    def update_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        allowed = {"model_mode", "custom_base_url", "custom_api_key", "custom_model", "base_docs_paths", "read_blacklist", "write_blacklist", "tools_enabled"}
        for key, value in values.items():
            if key in allowed:
                if key in {"read_blacklist", "write_blacklist"}:
                    value = self._path_list(value)
                if key == "base_docs_paths":
                    value = [str(path) for path in self._document_paths(value)]
                if key == "tools_enabled":
                    allowed_tools = set(self._config("allow_tools", ["read", "grep", "find", "ls", "write", "edit", "bash"]) or [])
                    if not isinstance(value, list) or not value or not set(value).issubset(allowed_tools):
                        raise PiRpcError("Invalid agent tools")
                    value = sorted(set(value))
                self._store.set_setting(key, value)
        return self.settings()

    def _path_list(self, value: Any) -> list[str]:
        if not isinstance(value, list):
            raise PiRpcError("Path blacklist must be a list")
        return [str(self._allowed_root(str(item))) for item in value[:50] if str(item).strip()]

    def _document_paths(self, value: Any) -> list[Path]:
        if not isinstance(value, list):
            raise PiRpcError("Document paths must be a list")
        root = self._root().resolve()
        documents: list[Path] = []
        for item in value[:10]:
            raw_path = Path(str(item))
            path = (raw_path if raw_path.is_absolute() else root / raw_path).resolve()
            if root not in path.parents or not path.is_file() or path.suffix.lower() != ".md":
                raise PiRpcError("Agent document path must be a Markdown file inside the project")
            documents.append(path)
        return documents

    def _document_context(self, paths: list[Path]) -> str:
        remaining = 24000
        sections: list[str] = []
        for path in paths:
            if remaining <= 0:
                break
            try:
                content = path.read_text(encoding="utf-8")[:remaining]
            except OSError as exc:
                raise PiRpcError(f"Unable to read agent document: {path}") from exc
            relative = path.relative_to(self._root().resolve()).as_posix()
            sections.append(f"\n\n--- Knowledge document: {relative} ---\n{content}")
            remaining -= len(content)
        return "".join(sections)

    def _environment_summary(self) -> str:
        """构建宿主运行时环境摘要，注入系统提示，让 Pi 无需探测即可了解运行环境。"""
        import platform as _platform
        try:
            root = self._root().resolve()
            sep = "\\" if os.name == "nt" else "/"
            router_url = str(config.get("llm.router_url") or "").strip()
            lines = [
                "## Runtime environment summary (injected automatically)",
                f"- OS: {_platform.system()} {_platform.release()} ({_platform.machine()})",
                f"- Python: {_platform.python_version()}",
                f"- PROJECT_ROOT: {root}",
                f"- Working directory: {Path.cwd()}",
                f"- Path separator: {sep}",
            ]
            if router_url:
                lines.append(f"- LLM router endpoint: {router_url}")
            return "\n".join(lines)
        except Exception:
            return ""

    # ------------------------------------------------------------ 长期记忆
    _MEMORY_KINDS = {"preference", "decision", "fact", "workflow", "note"}
    _MEMORY_MAX_ITEMS = 500

    def memory_path(self) -> Path:
        """Pi 原生记忆工具的数据文件（位于 agent/data/memory，白名单内）。"""
        directory = agent_paths.asset_root("data") / "memory"
        directory.mkdir(parents=True, exist_ok=True)
        return directory / "memory_data.json"

    def memory_data(self) -> dict[str, Any]:
        """给 Pi memory/memory_search 工具读取的只读快照（含 scope 规则）。"""
        items = [
            {
                "id": item["id"],
                "scope": item["scope"],
                "kind": item["kind"],
                "title": item["title"],
                "content": item["content"],
                "tags": item["tags"],
                "updated_at": item["updated_at"],
            }
            for item in self._store.memories()
        ]
        return {
            "schema": 1,
            "generated_at": time.time(),
            "items": items,
            "scopes": ["global", *sorted({str(key) for key in self.settings().get("assistants", {})}), *sorted({item["scope"] for item in items if item["scope"] != "global"})],
            "kinds": sorted(self._MEMORY_KINDS),
            "note": "Read-only snapshot written by the backend. Create or update memories through POST /api/pi/memory so the store validates and re-renders the injected block.",
        }

    def _write_memory_data(self) -> None:
        path = self.memory_path()
        payload = json.dumps(self.memory_data(), ensure_ascii=False, indent=2)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(path)

    @staticmethod
    def _tokens(text: str) -> list[str]:
        lowered = (text or "").lower()
        return re.findall(r"[a-z0-9_\-]{2,}|[\u4e00-\u9fff]", lowered)

    def _score_memory(self, item: dict[str, Any], tokens: list[str]) -> int:
        haystack = " ".join([item.get("title") or "", item.get("content") or "", " ".join(item.get("tags") or [])]).lower()
        score = 0
        for token in tokens:
            if token and token in haystack:
                score += 1
        return score

    def recall_memories(self, scope: str, query: str = "", limit: int = 8) -> list[dict[str, Any]]:
        """按可见范围召回记忆：query 为空时取 pinned + 最近更新，否则按关键词打分。"""
        pool = self._store.memories(scope)
        if not query.strip():
            return pool[:limit]
        tokens = self._tokens(query)
        scored = sorted(
            ((self._score_memory(item, tokens), item["pinned"], item["updated_at"], item) for item in pool),
            key=lambda row: (-row[0], -row[1], -row[2]),
        )
        picked = [row[3] for row in scored[:limit] if row[0] > 0]
        return picked or pool[:limit]

    def _memory_block(self, scope: str, query: str = "", limit: int = 8) -> str:
        items = self.recall_memories(scope, query, limit)
        if not items:
            return ""
        lines = [
            "## Recalled long-term memory (injected automatically)",
            "Saved preferences and facts from earlier sessions. Follow them unless the user overrides.",
        ]
        for item in items:
            label = item["kind"] if item["kind"] == "preference" else f"{item['kind']}/{item['scope']}"
            lines.append(f"- [{item['id']}] ({label}) {item['title']}: {item['content']}")
        return "\n".join(lines)

    def list_memories(self, scope: str | None = None) -> list[dict[str, Any]]:
        return self._store.memories(scope)

    def save_memory(self, values: dict[str, Any]) -> dict[str, Any]:
        """新增/更新一条记忆；id 缺省时新建。scope 校验为 global 或已注册助手。"""
        if not isinstance(values, dict):
            raise PiRpcError("Memory payload must be an object")
        assistants = {str(key) for key in self.settings().get("assistants", {})}
        # scope 取助手名、助手 project_id、或任意工作台 agent-<id> 命名空间
        scope_pattern = re.compile(r"^(?:agent-)?[A-Za-z0-9][A-Za-z0-9_-]{0,58}$")
        scope = str(values.get("scope") or "global").strip()
        if scope != "global" and scope.removeprefix("agent-") not in assistants and not scope_pattern.match(scope):
            raise PiRpcError(f"Unknown memory scope: {scope}")
        kind = str(values.get("kind") or "fact").strip()
        if kind not in self._MEMORY_KINDS:
            raise PiRpcError(f"Unknown memory kind: {kind}")
        content = str(values.get("content") or "").strip()
        if not content:
            raise PiRpcError("Memory content is required (content, title, kind)")
        title = str(values.get("title") or "").strip()[:120] or content[:40]
        tags = [str(tag).strip()[:40] for tag in (values.get("tags") or []) if str(tag).strip()][:12]
        memory_id = str(values.get("id") or "").strip()
        existing = self._store.get_memory(memory_id) if memory_id else None
        if not existing:
            if len(self._store.memories()) >= self._MEMORY_MAX_ITEMS:
                raise PiRpcError("Memory store is full; delete or merge entries first")
            memory_id = memory_id or f"mem_{uuid.uuid4().hex[:12]}"
        item = self._store.upsert_memory({
            "id": memory_id,
            "scope": scope,
            "kind": kind,
            "title": title,
            "content": content[:4000],
            "tags": tags,
            "source": str(values.get("source") or "")[:200],
            "pinned": bool(values.get("pinned", True)),
            "hits": existing["hits"] if existing else 0,
            "created_at": existing["created_at"] if existing else time.time(),
        })
        self._write_memory_data()
        return item

    def delete_memory(self, memory_id: str) -> dict[str, bool]:
        deleted = self._store.delete_memory(memory_id)
        if deleted:
            self._write_memory_data()
        return {"success": deleted}

    def update_assistant(self, assistant_id: str, values: dict[str, Any]) -> dict[str, Any]:
        if assistant_id not in {"general", "node", "workflow", "execution", "files", "publish", "installer", "team"}:
            raise PiRpcError("Unknown assistant")
        root = self._root().resolve()
        result = {
            "persona": str(values.get("persona", ""))[:8000],
            "docs_path": str(values.get("docs_path", ""))[:500],
            "read_blacklist": self._path_list(values.get("read_blacklist", [])),
            "write_blacklist": self._path_list(values.get("write_blacklist", [])),
        }
        if result["docs_path"]:
            result["docs_path"] = str(self._document_paths([result["docs_path"]])[0])
        self._store.set_assistant(assistant_id, result)
        return result

    # ------------------------------------------------------------------ 智能体模板库
    # 首次使用时写入的内置模板（用户可增删改；删除后不再自动恢复）
    _BUILTIN_TEMPLATES: list[dict[str, Any]] = [
        {
            "id": "tpl-general", "name": "通用助手", "icon": "Bot", "category": "通用",
            "description": "分析与建议，回答简洁、可操作",
            "system_prompt": "你是 VideoLingo 项目的通用 AI 助手。回答简洁、准确，优先给出可执行步骤。",
            "suggestions": ["这个工具收费吗？", "帮我规划一条剪辑工作流", "分析当前任务卡在哪"],
            "model": "", "builtin": True, "sort_order": 0,
        },
        {
            "id": "tpl-workflow", "name": "工作流编排", "icon": "Workflow", "category": "通用",
            "description": "拆解节点顺序、依赖与异常处理",
            "system_prompt": "你是工作流编排助手，熟悉本项目节点链、分步执行与任务投递，请协助设计与排查工作流。",
            "suggestions": ["帮我拆解一条视频自动化流程", "如何处理失败重试"],
            "model": "", "builtin": True, "sort_order": 1,
        },
        {
            "id": "tpl-node", "name": "节点开发", "icon": "Code2", "category": "开发",
            "description": "BaseStep / step_registry 编写与调试",
            "system_prompt": "你是后端节点开发助手，熟悉 BaseStep、step_registry 与 builtin_node_types，请协助编写与调试节点。",
            "suggestions": ["设计一个字幕翻译节点", "节点输入输出怎么定义"],
            "model": "", "builtin": True, "sort_order": 2,
        },
        {
            "id": "tpl-debug", "name": "调试分析", "icon": "Bug", "category": "开发",
            "description": "基于事件流与日志定位问题，先证据后结论",
            "system_prompt": "你是调试分析助手。请基于事件流与日志定位问题，先列证据再给结论，避免猜测。",
            "suggestions": ["任务执行失败怎么排查", "为什么任务一直卡住"],
            "model": "", "builtin": True, "sort_order": 3,
        },
        {
            "id": "tpl-files", "name": "文件整理", "icon": "FolderTree", "category": "通用",
            "description": "梳理素材、产物目录与命名规范",
            "system_prompt": "你是 VideoLingo 文件整理助手。帮助用户规划素材、字幕、音频和导出文件的目录与命名。",
            "suggestions": ["帮我规划素材目录结构", "导出文件如何命名"],
            "model": "", "builtin": True, "sort_order": 4,
        },
        {
            "id": "tpl-publish", "name": "作品发布", "icon": "FileArchive", "category": "创作",
            "description": "多平台标题、简介与发布检查项",
            "system_prompt": "你是 VideoLingo 作品发布助手。帮助用户准备标题、简介、封面和多平台发布检查项。",
            "suggestions": ["生成多平台发布检查清单", "帮我写一个视频标题"],
            "model": "", "builtin": True, "sort_order": 5,
        },
        {
            "id": "tpl-installer", "name": "技能安装", "icon": "Wrench", "category": "开发",
            "description": "从暂存目录安装 Skill / MCP",
            "system_prompt": "你是 VideoLingo 技能安装助手。帮助用户从暂存目录安装 Skill 或 MCP，并在安装前询问是项目专用还是系统级别。",
            "suggestions": ["如何安装一个新 Skill", "MCP 与 Skill 有什么区别"],
            "model": "", "builtin": True, "sort_order": 6,
        },
        {
            "id": "tpl-team", "name": "组建专家团", "icon": "Users", "category": "创作",
            "description": "从 SkillHUB 安装并授权专家团",
            "system_prompt": "你是 VideoLingo 组建专家团助手，专帮用户从 SkillHUB（https://skillhub.cn/skillspackage）安装专家团，并在安装后为一键授权全部成员 Skill。",
            "suggestions": ["我想安装一个专家团", "安装 prompt 是什么格式？"],
            "model": "", "builtin": True, "sort_order": 7,
        },
    ]

    def _normalize_template(self, item: dict[str, Any]) -> dict[str, Any]:
        """校验并规范化单条模板，拒绝非法字段。"""
        import uuid

        def text(key: str, limit: int, default: str = "") -> str:
            value = item.get(key, default)
            if not isinstance(value, str) or len(value) > limit:
                raise PiRpcError(f"Invalid template field: {key}")
            return value

        suggestions = item.get("suggestions") or []
        if not isinstance(suggestions, list) or len(suggestions) > 12 or any(not isinstance(s, str) or len(s) > 100 for s in suggestions):
            raise PiRpcError("Invalid template field: suggestions")
        name = text("name", 60).strip()
        if not name:
            raise PiRpcError("Template name is required")
        sort_order = item.get("sort_order", 0)
        if not isinstance(sort_order, (int, float)):
            raise PiRpcError("Invalid template field: sort_order")
        return {
            "id": (text("id", 80).strip() or f"tpl-{uuid.uuid4().hex[:10]}"),
            "name": name,
            "icon": text("icon", 40, "Bot").strip() or "Bot",
            "category": text("category", 30, "通用").strip() or "通用",
            "description": text("description", 400),
            "system_prompt": text("system_prompt", 8000),
            "suggestions": [s.strip() for s in suggestions if s.strip()],
            "model": text("model", 200),
            "builtin": bool(item.get("builtin", False)),
            "sort_order": int(sort_order),
            "created_at": item.get("created_at") if isinstance(item.get("created_at"), (int, float)) else None,
        }

    def list_templates(self) -> list[dict[str, Any]]:
        """列出模板；首次调用（无任何模板且未标记种子）写入内置模板。"""
        items = self._store.templates()
        if not items and not self._store.get_settings().get("templates_seeded"):
            for template in self._BUILTIN_TEMPLATES:
                self._store.upsert_template(template)
            self._store.set_setting("templates_seeded", True)
            items = self._store.templates()
        return items

    def save_template(self, item: dict[str, Any]) -> dict[str, Any]:
        return self._store.upsert_template(self._normalize_template(item))

    def delete_template(self, template_id: str) -> dict[str, Any]:
        if not self._store.delete_template(template_id):
            raise PiRpcError("Template not found")
        return {"success": True, "id": template_id}

    def import_templates(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        if not isinstance(items, list) or len(items) > 500:
            raise PiRpcError("Invalid template import: expected a list of at most 500 items")
        normalized = [self._normalize_template(item) for item in items]
        seen: set[str] = set()
        for item in normalized:
            if item["id"] in seen:
                raise PiRpcError(f"Duplicate template id in import: {item['id']}")
            seen.add(item["id"])
        result = self._store.replace_templates(normalized)
        self._store.set_setting("templates_seeded", True)
        return {"count": len(result), "templates": result}

    def export_templates(self) -> list[dict[str, Any]]:
        return self.list_templates()

    # ------------------------------------------------------------------ 智能体工作台（设置 + 对话历史持久化）
    def studio_agents(self) -> list[dict[str, Any]]:
        """读取已保存的工作台智能体；把运行态归一为就绪，避免刷新后永远显示「运行中」。"""
        items = self._store.studio_agents()
        for item in items:
            status = str(item.get("status", ""))
            if status in {"运行中", "正在切换模型…"} or "错误" in status:
                item["status"] = "就绪"
        return items

    def _normalize_studio_agent(self, item: dict[str, Any]) -> dict[str, Any]:
        def s(key: str, limit: int) -> str:
            value = item.get(key, "")
            if not isinstance(value, str) or len(value) > limit:
                raise PiRpcError(f"Invalid studio agent field: {key}")
            return value

        agent_id = s("agent_id", 100).strip()
        if not agent_id:
            raise PiRpcError("Studio agent id is required")
        for key in ("messages", "events"):
            if not isinstance(item.get(key, []), list):
                raise PiRpcError(f"Invalid studio agent field: {key}")
        config = item.get("config") or {}
        if not isinstance(config, dict):
            raise PiRpcError("Invalid studio agent field: config")
        seq = item.get("seq", 0)
        if not isinstance(seq, (int, float)):
            raise PiRpcError("Invalid studio agent field: seq")
        status = s("status", 200) or "就绪"
        if status in {"运行中", "正在切换模型…"} or "错误" in status:
            status = "就绪"
        return {
            "agent_id": agent_id,
            "name": s("name", 120),
            "preset_id": s("preset_id", 120),
            "system_prompt": s("system_prompt", 8000),
            "backend_id": s("backend_id", 60) or "pi",
            "project_id": s("project_id", 120),
            "session_id": s("session_id", 120),
            "model": s("model", 200),
            "seq": int(seq),
            "config": config,
            "messages": item.get("messages") or [],
            "events": item.get("events") or [],
            "status": status,
            "created_at": item.get("created_at") if isinstance(item.get("created_at"), (int, float)) else None,
        }

    def save_studio_agents(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        if not isinstance(items, list) or len(items) > 200:
            raise PiRpcError("Invalid studio agents payload")
        normalized = [self._normalize_studio_agent(item) for item in items]
        seen: set[str] = set()
        for item in normalized:
            if item["agent_id"] in seen:
                raise PiRpcError(f"Duplicate studio agent id: {item['agent_id']}")
            seen.add(item["agent_id"])
        result = self._store.replace_studio_agents(normalized)
        return {"count": len(result), "agents": result}

    def _integration_candidates(self, kind: str) -> list[Path]:
        """Skill / MCP 的扫描目录（项目内置优先，其后为用户级共享目录）。"""
        root = self._root()
        if kind in ("skill", "skills"):
            return [
                agent_paths.resolve("skills"),
                Path.home() / ".claude" / "skills",
                Path.home() / ".codex" / "skills",
                Path.home() / ".trae" / "skills",
                Path.home() / ".agents" / "skills",
                Path.home() / ".agent" / "skills",
            ]
        if kind in ("mcp", "mcps"):
            return [
                agent_paths.resolve("mcp"),
                Path.home() / ".claude" / "mcps",
                Path.home() / ".trae" / "mcps",
                Path.home() / ".agents" / "mcps",
                Path.home() / ".agent" / "mcps",
            ]
        raise PiRpcError("Unknown integration type")

    def scan(self, kind: str) -> list[dict[str, Any]]:
        root = self._root()
        if kind == "docs":
            directory = agent_paths.resolve("instructions")
            return [{"name": path.name, "path": str(path)} for path in sorted(directory.glob("*.md"))] if directory.is_dir() else []
        candidates = self._integration_candidates(kind)
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for directory in candidates:
            if not directory.is_dir():
                continue
            for path in directory.iterdir():
                if path.is_dir() or path.suffix.lower() in {".json", ".md", ".yaml", ".yml"}:
                    resolved = str(path.resolve())
                    if resolved in seen:
                        continue
                    seen.add(resolved)
                    item_id = f"{kind}:{resolved}"
                    items.append({
                        "item_id": item_id,
                        "name": path.stem if path.is_file() else path.name,
                        "path": resolved,
                        "description": self._integration_description(kind, path),
                        "enabled": False,
                    })
        existing = {item["item_id"]: item["enabled"] for item in self._store.integrations(kind)}
        for item in items:
            item["enabled"] = existing.get(item["item_id"], False)
        self._store.replace_integrations(kind, items)
        return items

    def _integration_description(self, kind: str, path: Path) -> str:
        """提取 Skill/MCP 包的人类可读介绍，供节点弹窗右侧预览。"""
        try:
            if kind == "skill":
                if path.is_dir():
                    for candidate in ("SKILL.md", "skill.md", "README.md"):
                        markdown = path / candidate
                        if markdown.is_file():
                            return self._frontmatter_description(markdown)
                    return ""
                if path.suffix.lower() == ".md":
                    return self._frontmatter_description(path)
                return ""
            # kind == "mcp"
            if path.is_dir():
                for candidate in ("mcp.json", "MCP.json", "README.md", "SKILL.md", "skill.md"):
                    target = path / candidate
                    if not target.is_file():
                        continue
                    if target.suffix.lower() == ".json":
                        desc = self._json_description(target)
                        if desc:
                            return desc
                    else:
                        desc = self._frontmatter_description(target)
                        if desc:
                            return desc
                # 嵌套结构（如 ~/.trae/mcps/<pkg>/search/<skill>/SKILL.md）：递归查找
                return self._recursive_description(path, [200])
            if path.suffix.lower() == ".json":
                return self._json_description(path)
            if path.suffix.lower() == ".md":
                return self._frontmatter_description(path)
            return ""
        except Exception:
            return ""

    def _recursive_description(self, directory: Path, budget: list[int]) -> str:
        """递归查找 SKILL.md / README.md / mcp.json 的描述，受扫描量限制。"""
        if budget[0] <= 0:
            return ""
        try:
            entries = sorted(directory.iterdir())
        except OSError:
            return ""
        for entry in entries:
            budget[0] -= 1
            if budget[0] <= 0:
                return ""
            try:
                if entry.is_dir():
                    desc = self._recursive_description(entry, budget)
                    if desc:
                        return desc
                elif entry.name.lower() in ("skill.md", "readme.md", "mcp.json", "server_metadata.json"):
                    desc = self._json_description(entry) if entry.suffix.lower() == ".json" else self._frontmatter_description(entry)
                    if desc:
                        return desc
            except OSError:
                continue
        return ""

    @staticmethod
    def _json_description(path: Path) -> str:
        try:
            payload = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            return ""
        if isinstance(payload, dict):
            desc = payload.get("description") or payload.get("name") or payload.get("server_name") or ""
            return str(desc).strip()[:400]
        return ""

    @staticmethod
    def _frontmatter_description(path: Path) -> str:
        """读取 Markdown 前导 frontmatter 的 description（支持 > 引用块），无则取正文首段。"""
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        match = re.match(r"\A---\s*\n(.*?)\n---", text, re.DOTALL)
        if match:
            frontmatter = match.group(1)
            desc_match = re.search(r"(?m)^\s*description:\s*(.*?)$", frontmatter)
            if desc_match:
                first = desc_match.group(1).strip()
                if first.startswith(">"):
                    lines = frontmatter.splitlines()
                    idx = next((i for i, line in enumerate(lines) if "description:" in line), -1)
                    parts = [line.strip() for line in lines[idx + 1:] if line.strip() and line.startswith(" ")]
                    folded = " ".join(parts) or first
                    return folded[:400]
                if first:
                    return first[:400]
            body = text[len(match.group(0)):]
        else:
            body = re.sub(r"(?m)^#+ .*$", "", text)
        cleaned = " ".join(body.split()).strip()
        return cleaned[:300]

    def set_integration(self, kind: str, item_id: str, enabled: bool) -> None:
        if kind not in {"skill", "mcp"}:
            raise PiRpcError("Unknown integration type")
        self._store.set_integration(kind, item_id, enabled)

    def clear_cache(self, category: str = "all") -> dict[str, int]:
        """分类清除小 π Agent 缓存。

        - sessions: 删除已结束的会话目录与记录（活跃会话保留）
        - models:   删除 Pi 模型清单缓存（models-store.json，启动时自动重建）
        - staging:  清空暂存安装目录
        - all:      以上全部
        """
        category = str(category or "all").lower()
        if category not in {"sessions", "models", "staging", "all"}:
            raise PiRpcError("Unknown cache category")
        result = {"sessions": 0, "models": 0, "staging": 0}
        if category in ("sessions", "all"):
            active = {client.info.session_id for client in self._sessions.values() if not client.info.closed}
            sessions_root = agent_paths.resolve("sessions")
            if sessions_root.is_dir():
                for entry in sessions_root.iterdir():
                    if entry.name in active:
                        continue
                    if entry.name.startswith("pi_sessions.db"):
                        # 数据库文件保留（只清记录），避免删除后重建空库导致表缺失
                        continue
                    try:
                        if entry.is_dir():
                            shutil.rmtree(entry)
                        else:
                            entry.unlink(missing_ok=True)
                        result["sessions"] += 1
                    except OSError:
                        continue
            self._store.clear_sessions()
        if category in ("models", "all"):
            store_file = agent_paths.resolve("config") / "models-store.json"
            if store_file.is_file():
                try:
                    store_file.unlink()
                    result["models"] = 1
                except OSError:
                    pass
        if category in ("staging", "all"):
            staging = agent_paths.resolve("staging")
            if staging.is_dir():
                for entry in staging.iterdir():
                    try:
                        if entry.is_dir():
                            shutil.rmtree(entry)
                        else:
                            entry.unlink(missing_ok=True)
                        result["staging"] += 1
                    except OSError:
                        continue
        return result

    def staging(self) -> list[dict[str, str]]:
        """List ready-to-install packages under the Pi install staging directory."""
        directory = agent_paths.resolve("staging")
        if not directory.is_dir():
            return []
        return [{"name": path.name, "path": str(path)} for path in sorted(directory.iterdir()) if path.is_dir()]

    def packs(self) -> list[dict[str, Any]]:
        """列出已安装的 SkillHUB 专家团（packs）。

        数据源：``~/.claude/skills/.skills_store_lock.json`` 的 ``packs`` 字段，
        由 SkillHUB 官方安装 prompt（skillhub-pack-install.md）写入。
        同时按 ``skillSlugs`` 反查 skills 记录与磁盘目录，标记成员技能是否落盘。
        """
        lock_file = Path.home() / ".claude" / "skills" / ".skills_store_lock.json"
        if not lock_file.is_file():
            return []
        try:
            payload = json.loads(lock_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return []
        if not isinstance(payload, dict):
            return []
        raw_packs = payload.get("packs")
        if not isinstance(raw_packs, dict):
            return []
        raw_skills = payload.get("skills") if isinstance(payload.get("skills"), dict) else {}
        skills_dir = lock_file.parent
        items: list[dict[str, Any]] = []
        for pack_id, raw in raw_packs.items():
            info = raw if isinstance(raw, dict) else {}
            slugs = info.get("skillSlugs") if isinstance(info.get("skillSlugs"), list) else []
            members: list[dict[str, Any]] = []
            for slug in slugs:
                if not isinstance(slug, str) or not slug:
                    continue
                record = raw_skills.get(slug) if isinstance(raw_skills, dict) else None
                members.append({
                    "slug": slug,
                    "installed": (skills_dir / slug).is_dir() or (skills_dir / f"{slug}.md").is_file(),
                    "installed_at": str(record.get("installedAt", "")) if isinstance(record, dict) else "",
                })
            items.append({
                "pack_id": str(pack_id),
                "display_name": str(info.get("displayName") or pack_id),
                "version": str(info.get("version") or ""),
                "installed_at": str(info.get("installedAt") or ""),
                "source": str(lock_file),
                "skills": members,
            })
        items.sort(key=lambda item: (item["installed_at"], item["pack_id"]), reverse=True)
        return items

    def authorize_pack(self, pack_id: str | None = None, slugs: list[str] | None = None) -> dict[str, Any]:
        """一键授权专家团（pack）的全部成员 Skill。

        - ``pack_id`` 为空时对当前所有已安装专家团生效；给出时只处理该专家团。
        - ``slugs`` 显式给出（``pack_id`` 为空）时只授权这些技能名。
        等价于在「Skill」标签页逐个打开开关，用于安装专家团后一步到位。
        """
        wanted: list[str] = []
        if slugs:
            wanted.extend(str(slug).strip() for slug in slugs if str(slug).strip())
        else:
            matched = False
            for pack in self.packs():
                if pack_id and pack["pack_id"] != pack_id:
                    continue
                matched = True
                wanted.extend(str(skill["slug"]) for skill in pack["skills"])
            if pack_id and not matched:
                raise PiRpcError(f"Expert pack not found: {pack_id}")
        unique: list[str] = []
        seen: set[str] = set()
        for slug in wanted:
            if slug not in seen:
                seen.add(slug)
                unique.append(slug)
        if not unique:
            raise PiRpcError("No skill to authorize")
        # 先扫描，确保每个 Skill 都有稳定的 item_id 记录，再逐个置为已授权。
        items = self.scan("skill")
        by_name = {item["name"]: item for item in items}
        authorized: list[str] = []
        missing: list[str] = []
        for slug in unique:
            item = by_name.get(slug)
            if not item:
                missing.append(slug)
                continue
            self._store.set_integration("skill", str(item["item_id"]), True)
            authorized.append(slug)
        return {"pack_id": pack_id or "", "authorized": authorized, "missing": missing}

    def models(self) -> list[dict[str, Any]]:
        """Aggregate the model catalog shipped with Pi (providers/data/*.json).

        Each file is a provider manifest shaped as {"<api>": {"<modelId>": {...}}}.
        Returns a flat list of model records with provider/api/baseUrl metadata.
        """
        data_dir = agent_paths.runtime_root() / "packages" / "ai" / "dist" / "providers" / "data"
        records: list[dict[str, Any]] = []
        if not data_dir.is_dir():
            return records
        for manifest in sorted(data_dir.glob("*.json")):
            if manifest.name == ".manifest.json":
                continue
            try:
                payload = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(payload, dict):
                continue
            provider_name = manifest.stem
            for api, models in payload.items():
                if not isinstance(models, dict):
                    continue
                for model_id, meta in models.items():
                    if not isinstance(meta, dict):
                        continue
                    records.append({
                        "id": str(meta.get("id", model_id)),
                        "name": str(meta.get("name", model_id)),
                        "api": str(meta.get("api", api)),
                        "provider": str(meta.get("provider", provider_name)),
                        "baseUrl": str(meta.get("baseUrl", "")),
                        "reasoning": bool(meta.get("reasoning", False)),
                        "contextWindow": int(meta.get("contextWindow", 0) or 0),
                        "maxTokens": int(meta.get("maxTokens", 0) or 0),
                    })
        return records

    # ------------------------------------------------------------------ 模型目录
    # 唯一真源是 Pi 自己的配置文件 agent/config/models.json：PiRpcClient 启动时
    # 以 --provider videolingo 读取它，因此前端可选模型 = 该文件里的模型。
    def models_config_path(self) -> Path:
        return agent_paths.resolve("config") / "models.json"

    def router_base_url(self) -> str:
        """项目大模型路由器地址（去掉末尾 /v1，便于拼接 /v1/models）。"""
        if config.get("llm.use_router", True) is False:
            base = str(config.get("llm.base_url", "") or "")
        else:
            base = str(config.get("llm.router_url", "") or "")
        base = (base or "http://localhost:8800/v1").rstrip("/")
        return base[:-3].rstrip("/") if base.endswith("/v1") else base

    def configured_models(self) -> list[dict[str, Any]]:
        """Pi 当前配置里可用的模型（agent/config/models.json），带 provider 分组。

        ``models()`` 返回的是 Pi 内置的 1200+ 条静态目录，这些 provider 大多没配
        API Key，选中后必然调用失败，因此前端只展示本方法的结果。
        """
        path = self.models_config_path()
        if not path.is_file():
            return []
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        records: list[dict[str, Any]] = []
        for name, provider in (payload.get("providers") or {}).items():
            if not isinstance(provider, dict):
                continue
            for meta in provider.get("models") or []:
                if not isinstance(meta, dict) or not meta.get("id"):
                    continue
                model_id = str(meta["id"])
                group = str(meta.get("group") or model_id.split("/", 1)[0])
                records.append({
                    "id": model_id,
                    "name": str(meta.get("name") or model_id),
                    "api": str(provider.get("api", "")),
                    # provider 是 Pi 的 provider 名（恒为 videolingo），group 才是路由器的模型组
                    "provider": str(name),
                    "group": group,
                    "baseUrl": str(provider.get("baseUrl", "")),
                    "reasoning": bool(meta.get("reasoning", False)),
                    "contextWindow": int(meta.get("contextWindow", 0) or 0),
                    "maxTokens": int(meta.get("maxTokens", 0) or 0),
                    "configured": True,
                })
        return records

    def fetch_router_models(self, timeout: float = 20.0) -> list[dict[str, Any]]:
        """从项目大模型路由器 GET /v1/models 拉取按平台分组的模型目录。

        路由器返回的 ``id`` 形如 ``平台/模型id``，可直接作为 chat/completions 的
        model 参数；``owned_by`` 即模型组名。
        """
        import urllib.error
        import urllib.request

        url = f"{self.router_base_url()}/v1/models"
        api_key = str(config.get("llm.router_api_key", "") or config.get("llm.api_key", "") or "")
        request = urllib.request.Request(url, headers={"Accept": "application/json"})
        if api_key:
            request.add_header("Authorization", f"Bearer {api_key}")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, json.JSONDecodeError, ValueError) as exc:
            raise PiRpcError(f"模型路由器不可用（{url}）：{exc}") from exc
        items = payload.get("data") if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            raise PiRpcError("模型路由器返回格式异常：缺少 data 列表")
        records: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            model_id = str(item.get("id") or "").strip()
            if not model_id or len(model_id) > 200 or any(ch in model_id for ch in "\r\n"):
                continue
            records.append({
                "id": model_id,
                "name": str(item.get("name") or model_id),
                "group": str(item.get("owned_by") or model_id.split("/", 1)[0]),
            })
        return records

    def write_models_config(self, records: list[dict[str, Any]]) -> dict[str, Any]:
        """把路由器模型清单写入 agent/config/models.json（按模型组拆分）。

        所有模型统一走路由器：只有一个名为 videolingo 的 provider，baseUrl 指向
        项目路由器，apiKey 用 ``$VIDEOLINGO_PI_API_KEY`` 由 PiRpcClient 注入。
        写入后 Pi 的 /v1/models 与前端选择器读到的就是这份清单。
        """
        path = self.models_config_path()
        previous: list[dict[str, Any]] = []
        try:
            if path.is_file():
                old = json.loads(path.read_text(encoding="utf-8"))
                for entry in (old.get("providers") or {}).values():
                    if isinstance(entry, dict):
                        previous.extend(m for m in entry.get("models") or [] if isinstance(m, dict))
        except (OSError, json.JSONDecodeError):
            previous = []
        # 已存在的模型保留既有元数据（contextWindow / maxTokens 等），避免刷新把它们冲掉
        known = {str(m.get("id")): m for m in previous if m.get("id")}
        provider_meta: dict[str, Any] = {}
        compat: dict[str, Any] = {
            "supportsDeveloperRole": False,
            "supportsReasoningEffort": False,
            "supportsUsageInStreaming": False,
        }
        try:
            old = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
            base = ((old.get("providers") or {}).get("videolingo") or {})
            if isinstance(base, dict):
                provider_meta = dict(base)
                compat = dict(base.get("compat") or compat)
        except (OSError, json.JSONDecodeError):
            pass
        models: list[dict[str, Any]] = []
        seen: set[str] = set()
        for record in records:
            model_id = str(record["id"])
            if model_id in seen:
                continue
            seen.add(model_id)
            meta = dict(known.get(model_id) or {})
            meta.update({
                "id": model_id,
                "name": str(record.get("name") or meta.get("name") or model_id),
                "reasoning": bool(meta.get("reasoning", False)),
                "input": meta.get("input") or ["text"],
                "cost": meta.get("cost") or {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
                "contextWindow": int(meta.get("contextWindow", 0) or 128000),
                "maxTokens": int(meta.get("maxTokens", 0) or 4096),
                "group": str(record.get("group") or model_id.split("/", 1)[0]),
            })
            models.append(meta)
        if not models:
            raise PiRpcError("模型路由器未返回任何可用模型")
        provider = {
            "baseUrl": f"{self.router_base_url()}/v1",
            "api": "openai-completions",
            "apiKey": provider_meta.get("apiKey") or "$VIDEOLINGO_PI_API_KEY",
            "compat": compat,
            "models": models,
        }
        payload = {"providers": {"videolingo": provider}}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
        groups: dict[str, int] = {}
        for meta in models:
            groups[meta["group"]] = groups.get(meta["group"], 0) + 1
        return {
            "path": str(path),
            "count": len(models),
            "groups": [{"name": name, "count": count} for name, count in groups.items()],
            "baseUrl": provider["baseUrl"],
        }

    def sync_router_models(self) -> dict[str, Any]:
        """刷新入口：拉取路由器模型清单并写回 Pi 配置。"""
        fetched = self.fetch_router_models()
        result = self.write_models_config(fetched)
        return {"success": True, **result}

    def install(self, kind: str, name: str, level: str, source_dir: str) -> dict[str, Any]:
        """Install a Skill/MCP package.

        - level "project": copied into agent/{skills,mcp}/{name},
          authorized by default (enabled=True).
        - level "system": copied into ~/.agent/{skills,mcps}/{name},
          disabled by default; the user must enable it in the 小π Agent settings.
        """
        if kind not in {"skill", "mcp"}:
            raise PiRpcError("Unknown integration type")
        if level not in {"project", "system"}:
            raise PiRpcError("Install level must be 'project' or 'system'")
        name = str(name).strip()
        if not name or len(name) > 80 or any(char in name for char in "\\/:*?\"<>|\r\n"):
            raise PiRpcError("Invalid package name")
        source = self._allowed_root(source_dir)
        if not source.is_dir():
            raise PiRpcError("Source directory does not exist")
        project_subdir = "skills" if kind == "skill" else "mcp"
        system_subdir = "skills" if kind == "skill" else "mcps"
        target = (
            agent_paths.resolve(project_subdir) / name
            if level == "project"
            else Path.home() / ".agent" / system_subdir / name
        )
        if target.exists():
            raise PiRpcError(f"Package already installed: {name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target)
        self.scan(kind)
        enabled = level == "project"
        self._store.set_integration(kind, f"{kind}:{target.resolve()}", enabled)
        return {"kind": kind, "name": name, "level": level, "target": str(target), "enabled": enabled}

    def _attachment_dir(self, session_id: str) -> Path:
        """浏览器上传附件的落盘目录（位于 agent/data 内，满足路径白名单）。"""
        safe_session = re.sub(r"[^A-Za-z0-9_-]", "_", str(session_id))[:80] or "default"
        return agent_paths.resolve("attachments") / safe_session

    def _resolve_attachment_path(self, raw: str) -> Path:
        """校验附件路径：必须存在且位于 PROJECT_ROOT 或 data/workspace 内。"""
        root = self._root().resolve()
        candidate = Path(str(raw))
        path = (candidate if candidate.is_absolute() else root / candidate).resolve()
        workspace = (root / "data" / "workspace").resolve()
        allowed = root in path.parents or path == root or str(path).startswith(str(workspace))
        if not path.is_file() or not allowed:
            raise PiRpcError(f"Attachment path is not allowed or does not exist: {raw}")
        return path

    def save_attachment(self, session_id: str, filename: str, content: bytes) -> dict[str, Any]:
        """保存浏览器上传的文件，返回可供 prompt 使用的绝对路径。"""
        if not content:
            raise PiRpcError("Empty attachment")
        safe_name = re.sub(r"[^\w.\-\u4e00-\u9fff]", "_", Path(str(filename)).name)[:120] or "file.bin"
        directory = self._attachment_dir(session_id)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / safe_name
        stem, suffix = Path(safe_name).stem, Path(safe_name).suffix
        counter = 1
        while target.exists():
            target = directory / f"{stem}_{counter}{suffix}"
            counter += 1
        target.write_bytes(content)
        mime = _detect_image_mime(content) or ""
        return {
            "name": target.name,
            "path": str(target.resolve()),
            "size": len(content),
            "mime_type": mime or "application/octet-stream",
            "is_image": bool(mime),
        }

    def load_images(self, paths: list[str]) -> list[dict[str, str]]:
        """把已落盘图片转成 CLI RPC 的 ImageContent[]。"""
        images: list[dict[str, str]] = []
        for raw in paths[:8]:
            path = self._resolve_attachment_path(raw)
            data = path.read_bytes()
            mime = _detect_image_mime(data)
            if not mime:
                raise PiRpcError(f"Unsupported image type (use png/jpeg/gif/webp/bmp): {raw}")
            images.append({
                "type": "image",
                "mimeType": mime,
                "data": base64.b64encode(data).decode("ascii"),
            })
        return images

    def _read_attachment_context(self, paths: list[str]) -> str:
        """校验附件路径并生成文件路径注入上下文。

        AI 使用 read 工具按路径读取文件内容，因此这里只做路径白名单/黑名单校验，
        不把文件全文注入 prompt。路径必须在 PROJECT_ROOT 内或 data/workspace 内。
        """
        if not paths:
            return ""
        root = self._root().resolve()
        sections: list[str] = []
        for item in paths[:20]:
            raw_path = Path(str(item))
            path = (raw_path if raw_path.is_absolute() else root / raw_path).resolve()
            if path.exists() and (root in path.parents or str(path).startswith(str(root / "data" / "workspace"))):
                relative = path.relative_to(root) if root in path.parents else path
                sections.append(f"- {relative.as_posix()}")
            else:
                raise PiRpcError(f"Attachment path is not allowed or does not exist: {item}")
        if not sections:
            return ""
        return (
            "The user attached the following files (relative to PROJECT_ROOT). "
            "Use the read tool to load each file before answering; resolve paths against PROJECT_ROOT.\n"
            + "\n".join(sections)
        )

    _MENTION_PATTERN = re.compile(r"(@skill|@mcp|&doc):([A-Za-z0-9_\-\u4e00-\u9fff.]+)")

    def _resolve_mentions(self, message: str) -> tuple[str, str]:
        """解析消息中的 @skill:/@mcp:/&doc: 引用，返回 (净化后的消息, 注入上下文)。

        - @skill:<名称> 或 @skill:<路径>：注入对应 Skill 的 SKILL.md 内容
        - @mcp:<名称>   或 @mcp:<路径>：注入对应 MCP 配置文件内容
        - &doc:<路径>：注入知识文档内容
        """
        matches = self._MENTION_PATTERN.findall(message)
        if not matches:
            return message, ""
        remaining = self._MENTION_PATTERN.sub("", message).strip()
        root = self._root().resolve()
        sections: list[str] = []
        for kind, name in matches:
            if kind == "@skill":
                path = self._find_skill_path(name)
                if path and path.is_file():
                    sections.append(f"\n\n--- Attached skill: {path.name} ({path.as_posix()}) ---\n{path.read_text(encoding='utf-8')[:24000]}")
            elif kind == "@mcp":
                path = self._find_mcp_path(name)
                if path:
                    sections.append(f"\n\n--- Attached MCP: {path.name} ({path.as_posix()}) ---\n{path.read_text(encoding='utf-8')[:24000]}")
            elif kind == "&doc":
                doc_path = Path(str(name))
                candidate = (doc_path if doc_path.is_absolute() else root / doc_path).resolve()
                if not (root in candidate.parents and candidate.is_file() and candidate.suffix.lower() == ".md"):
                    docs_dir = agent_paths.resolve("instructions")
                    fallback = docs_dir / name
                    if docs_dir.is_dir() and fallback.is_file() and fallback.suffix.lower() == ".md":
                        candidate = fallback.resolve()
                    else:
                        continue
                sections.append(f"\n\n--- Attached knowledge document: {candidate.as_posix()} ---\n{candidate.read_text(encoding='utf-8')[:24000]}")
        return remaining, "".join(sections)

    def _find_skill_path(self, name: str) -> Path | None:
        root = self._root().resolve()
        candidates = [
            agent_paths.resolve("skills"),
            Path.home() / ".agent" / "skills",
        ]
        for directory in candidates:
            if not directory.is_dir():
                continue
            for path in directory.iterdir():
                if path.name == name and path.is_dir() and (path / "SKILL.md").is_file():
                    return path / "SKILL.md"
                if path.is_file() and path.name == name and path.suffix.lower() in {".md", ".json", ".yaml", ".yml"}:
                    return path
        return None

    def _find_mcp_path(self, name: str) -> Path | None:
        root = self._root().resolve()
        candidates = [
            agent_paths.resolve("mcp"),
            Path.home() / ".agent" / "mcps",
        ]
        for directory in candidates:
            if not directory.is_dir():
                continue
            for path in directory.iterdir():
                if path.name == name and path.is_dir():
                    for config in sorted(path.iterdir()):
                        if config.is_file() and config.suffix.lower() in {".json", ".yaml", ".yml", ".md"}:
                            return config
                if path.is_file() and path.name == name:
                    return path
        return None

    async def prompt(
        self,
        session_id: str,
        message: str,
        attachments: list[str] | None = None,
        streaming_behavior: str | None = None,
        images: list[str] | None = None,
    ) -> dict[str, Any]:
        """发送用户消息，自动解析 @skill/@mcp/&doc 引用并拼装附件路径上下文。

        images 为已落盘图片路径，会转成 CLI RPC 的 ImageContent[] 直送模型视觉通道；
        普通附件仍走「路径清单 + read 工具」语义。
        """
        client = await self.get(session_id)
        clean_message, mention_context = self._resolve_mentions(message)
        attachment_context = self._read_attachment_context(attachments or [])
        memory_context = self._memory_block(client.info.project_id, clean_message)
        parts = [part for part in (mention_context, memory_context, attachment_context, clean_message) if part]
        final_message = "\n\n".join(parts)
        image_contents = self.load_images(images or [])
        return await client.prompt(
            final_message,
            streaming_behavior,
            float(self._config("prompt_timeout", 30) or 30),
            image_contents or None,
        )

    async def create(
        self,
        session_id: str | None = None,
        project_id: str = "default",
        cwd: str | None = None,
        model: str | None = None,
        system_prompt: str | None = None,
        tools: list[str] | None = None,
    ) -> PiRpcClient:
        async with self._lock:
            if session_id and session_id in self._sessions:
                existing = self._sessions[session_id]
                if not existing.info.closed:
                    return existing
                self._sessions.pop(session_id, None)
            runtime = self.runtime()
            if not runtime["enabled"]:
                raise PiRpcError("Pi is disabled")
            if runtime["status"] != "available":
                raise PiRpcError(runtime.get("message") or "Pi runtime is unavailable")
            if len(self._sessions) >= int(self._config("max_sessions", 3) or 3):
                # 达到上限时驱逐最久未活动且不在流式输出的会话（LRU），避免多助手弹窗场景直接报错
                evictable = sorted(
                    (client.info.last_activity, sid)
                    for sid, client in self._sessions.items()
                    if not client.info.streaming
                )
                if evictable:
                    victim_client = self._sessions.pop(evictable[0][1], None)
                    if victim_client:
                        try:
                            await victim_client.close()
                            self._store.mark_closed(victim_client.info.project_id)
                        except Exception:
                            pass
                if len(self._sessions) >= int(self._config("max_sessions", 3) or 3):
                    raise PiRpcError("Pi session limit reached")
            root = self._root()
            default_cwd = root / "data" / "workspace"
            safe_cwd = self._allowed_root(cwd or str(default_cwd if default_cwd.is_dir() else root))
            safe_project = "".join(char for char in project_id if char.isalnum() or char in "-_ ")[:80].strip() or "default"
            for existing in self._sessions.values():
                if existing.info.project_id == safe_project and not existing.info.closed:
                    return existing
            saved = None if session_id else self._store.get(safe_project)
            session_key = session_id or (saved["session_id"] if saved and not saved["closed"] else uuid.uuid4().hex)
            if saved and saved.get("cwd"):
                # 恢复历史会话时沿用原工作目录：Pi 按 (cwd, session_dir) 定位并续接会话文件
                safe_cwd = self._allowed_root(saved.get("cwd") or str(safe_cwd))
            configured_session_root = Path(str(self._config("session_root", "") or str(agent_paths.resolve("sessions"))))
            session_root = configured_session_root if configured_session_root.is_absolute() else root / configured_session_root
            session_dir = session_root / safe_project
            agent_settings = self.settings()
            assistant_id = safe_project.removeprefix("agent-")
            assistant_settings = agent_settings["assistants"].get(assistant_id, {})
            llm_router = agent_settings.get("model_mode", "router") == "router"
            base_url = config.get("llm.router_url") if llm_router else config.get("llm.base_url")
            api_key = (config.get("llm.router_api_key") or "123") if llm_router else config.get("llm.api_key")
            if not llm_router:
                base_url = agent_settings.get("custom_base_url") or base_url
                api_key = agent_settings.get("custom_api_key") or api_key
                model = agent_settings.get("custom_model") or model
            selected_tools = self._tools(tools)
            read_blacklist = self._path_list([
                "backend/auth",
                *agent_settings.get("read_blacklist", []),
                *assistant_settings.get("read_blacklist", []),
            ])
            write_blacklist = self._path_list([
                "backend/auth",
                *agent_settings.get("write_blacklist", []),
                *assistant_settings.get("write_blacklist", []),
            ])
            base_documents = self._document_paths(agent_settings.get("base_docs_paths", []))
            assistant_docs = [assistant_settings.get("docs_path")] if assistant_settings.get("docs_path") else []
            if assistant_id == "general" and not assistant_docs:
                capability_index = agent_paths.resolve("instructions") / "capability-index.md"
                if capability_index.is_file():
                    assistant_docs.append(str(capability_index))
            if assistant_id == "installer" and not assistant_docs:
                installer_doc = agent_paths.resolve("instructions") / "skill-mcp-install.md"
                if installer_doc.is_file():
                    assistant_docs.append(str(installer_doc))
            assistant_documents = self._document_paths(assistant_docs)
            known = {str(path).lower() for path in base_documents}
            assistant_documents = [path for path in assistant_documents if str(path).lower() not in known]
            prompt_parts = [
                _DEFAULT_PERSONA,
                assistant_settings.get("persona") or system_prompt or "",
                "PROJECT_ROOT is the absolute root of this VideoLingoFlow checkout. Resolve every relative project path from PROJECT_ROOT.",
                "Path access is enforced by the runtime policy. Do not attempt to bypass it with shell commands.",
                self._document_context([*base_documents, *assistant_documents]),
                self._environment_summary(),
                self._memory_block(safe_project),
            ]
            env = {
                "OPENAI_BASE_URL": str(base_url or "").rstrip("/") + ("" if str(base_url or "").rstrip("/").endswith("/v1") else "/v1"),
                "OPENAI_API_KEY": str(api_key or ""),
                "NO_PROXY": "127.0.0.1,localhost",
                "VIDEOLINGO_PI_PATH_POLICY": json.dumps({"read_blacklist": read_blacklist, "write_blacklist": write_blacklist, "bash_enabled": "bash" in selected_tools}),
            }
            client = PiRpcClient(
                project_root=str(root),
                session_id=session_key,
                project_id=safe_project,
                cwd=str(safe_cwd),
                model=self._model(model),
                tools=selected_tools,
                system_prompt="\n\n".join(part for part in prompt_parts if part)[:32000],
                node_path=runtime["node_path"],
                cli_path=runtime["cli_path"],
                session_dir=str(session_dir),
                env=env,
                max_output_chars=int(self._config("max_output_chars", 12000) or 12000),
            )
            client.info.history_path = str(session_dir / "agent_messages.jsonl")
            await client.start()
            if saved:
                # 转录（含工具调用）优先，sqlite 摘要兜底
                client.info.messages = self._load_transcript(client.info.history_path) or saved.get("messages", [])
                client.info.message_count = saved.get("message_count", 0)
            # 让宿主 session_id 与 Pi 会话 id 对齐：Pi 会用 --session-id 作为会话 ID 落盘
            client.info.session_id = session_key
            self._sessions[session_key] = client
            self._store.upsert(safe_project, session_key, str(safe_cwd), str(session_dir), client.info.created_at, client.info.last_activity, client.info.message_count, False, client.info.messages)
            client.subscribe(lambda event: self._persist_event(client, event))
            if self._cleanup_task is None or self._cleanup_task.done():
                self._cleanup_task = asyncio.create_task(self._cleanup_loop())
            return client

    async def workflow_session(
        self,
        system_prompt: str,
        cwd: str | None = None,
        tools: list[str] | None = None,
        model: str | None = None,
    ) -> PiRpcClient:
        """Create a one-shot Pi session for a workflow node (not persisted, caller closes it).

        - Does NOT register into ``_sessions`` (no idle cleanup, no history persistence).
        - Builds env/path-policy exactly like ``create()`` (router or custom model settings).
        - The caller is responsible for closing the returned client after prompt completes.
        """
        runtime = self.runtime()
        if not runtime["enabled"]:
            raise PiRpcError("Pi is disabled")
        if runtime["status"] != "available":
            raise PiRpcError(runtime.get("message") or "Pi runtime is unavailable")
        root = self._root()
        default_cwd = root / "data" / "workspace"
        safe_cwd = self._allowed_root(cwd or str(default_cwd if default_cwd.is_dir() else root))
        agent_settings = self.settings()
        llm_router = agent_settings.get("model_mode", "router") == "router"
        base_url = config.get("llm.router_url") if llm_router else config.get("llm.base_url")
        api_key = (config.get("llm.router_api_key") or "123") if llm_router else config.get("llm.api_key")
        if not llm_router:
            base_url = agent_settings.get("custom_base_url") or base_url
            api_key = agent_settings.get("custom_api_key") or api_key
            model = agent_settings.get("custom_model") or model
        # 节点 agent 需要完整能力（含 Shell）以完成复杂任务，默认授予全部允许工具；
        # 若调用方显式传入 tools，则按传入列表执行。
        if tools:
            selected_tools = self._tools(tools)
        else:
            allowed_tools = set(self._config("allow_tools", ["read", "grep", "find", "ls", "write", "edit", "bash"]) or [])
            selected_tools = sorted(allowed_tools) or ["read"]
        read_blacklist = self._path_list([
            "backend/auth",
            *agent_settings.get("read_blacklist", []),
        ])
        write_blacklist = self._path_list([
            "backend/auth",
            *agent_settings.get("write_blacklist", []),
        ])
        session_key = f"wf-{uuid.uuid4().hex}"
        configured_session_root = Path(str(self._config("session_root", "") or str(agent_paths.resolve("sessions"))))
        session_root = configured_session_root if configured_session_root.is_absolute() else root / configured_session_root
        session_dir = session_root / "workflow" / session_key
        env = {
            "OPENAI_BASE_URL": str(base_url or "").rstrip("/") + ("" if str(base_url or "").rstrip("/").endswith("/v1") else "/v1"),
            "OPENAI_API_KEY": str(api_key or ""),
            "NO_PROXY": "127.0.0.1,localhost",
            "VIDEOLINGO_PI_PATH_POLICY": json.dumps({"read_blacklist": read_blacklist, "write_blacklist": write_blacklist, "bash_enabled": "bash" in selected_tools}),
        }
        client = PiRpcClient(
            project_root=str(root),
            session_id=session_key,
            project_id="workflow",
            cwd=str(safe_cwd),
            model=self._model(model),
            tools=selected_tools,
            system_prompt=(system_prompt + "\n\n" + self._environment_summary())[:32000],
            node_path=runtime["node_path"],
            cli_path=runtime["cli_path"],
            session_dir=str(session_dir),
            env=env,
            max_output_chars=int(self._config("max_output_chars", 12000) or 12000),
        )
        await client.start()
        return client

    async def get(self, session_id: str) -> PiRpcClient:
        async with self._lock:
            client = self._sessions.get(session_id)
        if not client or client.info.closed:
            raise PiRpcError("Pi session not found or expired")
        return client

    async def close(self, session_id: str) -> None:
        async with self._lock:
            client = self._sessions.pop(session_id, None)
        if client:
            await client.close()
            self._store.mark_closed(client.info.project_id)

    async def end(self, session_id: str) -> None:
        await self.close(session_id)

    async def clear_context(self, session_id: str) -> PiRpcClient:
        client = await self.get(session_id)
        await client.command({"type": "new_session"}, timeout=10)
        self._rewrite_transcript(client.info.history_path or str(Path(client._session_dir) / "agent_messages.jsonl"), [])
        client.info.messages = []
        client.info.message_count = 0
        self._store.clear_messages(client.info.project_id)
        return client

    async def restore_history(self, session_id: str, history_id: int) -> PiRpcClient:
        current = await self.get(session_id)
        history = next((item for item in self._store.history(current.info.project_id) if item["id"] == history_id), None)
        if not history:
            raise PiRpcError("History session not found")
        await self.close(session_id)
        # 传 session_id 让 create() 以 --session-id + --resume 续接 Pi 会话文件，模型能重新读到旧上下文
        client = await self.create(session_id=history["session_id"], project_id=current.info.project_id, cwd=history["cwd"], model=current.info.model)
        transcript = self._load_transcript(client.info.history_path)
        client.info.messages = transcript or history["messages"]
        return client

    async def _persist_event(self, client: PiRpcClient, event: dict[str, Any]) -> None:
        """事件落库 + 会话转录写盘。

        宿主记录（messages）与 Pi JSONL 的一致性：
        - 只保留 role / text / tools 三个字段，丢弃思考流与工具原始输出，控制体积；
        - 工具调用（assistant.tool_calls + tool.result）一并保留，否则前端恢复后
          看不到“做了什么”，也无法与 Pi JSONL 对齐；
        - 写盘目标为 ``agent/data/sessions/<project>/agent_messages.jsonl``（可入库），
          sqlite 只存摘要视图，避免两套“真相”分叉后无法审计。
        """
        history_path = client.info.history_path
        if not history_path:
            history_path = str(Path(client._session_dir) / "agent_messages.jsonl")
            client.info.history_path = history_path
        if event.get("type") == "message_end":
            message = event.get("message")
            if isinstance(message, dict):
                entry = self._transcript_entry(message)
                if entry:
                    client.info.messages = [*client.info.messages, entry][-400:]
                    self._append_transcript(history_path, entry)
        self._store.upsert(client.info.project_id, client.info.session_id, client.info.cwd, client._session_dir, client.info.created_at, client.info.last_activity, client.info.message_count, client.info.closed, client.info.messages)

    @staticmethod
    def _transcript_entry(message: dict[str, Any]) -> dict[str, Any] | None:
        role = str(message.get("role") or "")
        if role not in {"user", "assistant", "tool"}:
            return None
        content = message.get("content")
        blocks = content if isinstance(content, list) else ([{"type": "text", "text": content}] if isinstance(content, str) else [])
        text = "".join(str(item.get("text", "")) for item in blocks if isinstance(item, dict) and item.get("type") == "text")
        tools: list[dict[str, Any]] = []
        for item in blocks:
            if not isinstance(item, dict):
                continue
            kind = item.get("type")
            if kind == "toolCall":
                tools.append({"id": item.get("id") or item.get("toolCallId") or "", "name": item.get("name") or item.get("toolName") or "", "args": item.get("args") or item.get("arguments") or {}})
            elif kind == "toolResult":
                raw = item.get("content")
                result = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)[:4000]
                tools.append({"id": item.get("toolCallId") or "", "name": item.get("toolName") or "tool", "result": result[:4000]})
        if role == "user" and not text:
            return None
        if role == "assistant" and not (text or tools):
            return None
        if not text and not tools:
            return None
        entry: dict[str, Any] = {"role": role, "ts": round(time.time(), 3)}
        if text:
            entry["text"] = text[:20000]
        if tools:
            entry["tools"] = tools[:20]
        return entry

    @staticmethod
    def _append_transcript(path: str, entry: dict[str, Any]) -> None:
        try:
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            # 转录写盘失败不应打断对话；sqlite 摘要仍在
            pass

    @staticmethod
    def _load_transcript(path: str) -> list[dict[str, Any]]:
        """读取宿主转录（含工具记录）；缺失时返回空列表，调用方回退 sqlite 摘要。"""
        try:
            target = Path(path)
            if not target.is_file():
                return []
            entries: list[dict[str, Any]] = []
            with target.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(item, dict) and item.get("role"):
                        entries.append(item)
            return entries[-400:]
        except OSError:
            return []

    @staticmethod
    def _rewrite_transcript(path: str, entries: list[dict[str, Any]]) -> None:
        try:
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("w", encoding="utf-8") as handle:
                for entry in entries:
                    handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass

    async def close_all(self) -> None:
        async with self._lock:
            clients = list(self._sessions.values())
            self._sessions.clear()
        await asyncio.gather(*(client.close() for client in clients), return_exceptions=True)
        if self._cleanup_task:
            self._cleanup_task.cancel()

    async def _cleanup_loop(self) -> None:
        while True:
            await asyncio.sleep(60)
            idle = float(self._config("idle_timeout", 1800) or 1800)
            now = time.time()
            async with self._lock:
                expired = [sid for sid, client in self._sessions.items() if now - client.info.last_activity > idle and not client.info.streaming]
            await asyncio.gather(*(self.close(sid) for sid in expired), return_exceptions=True)

    def status(self) -> dict[str, Any]:
        result = self.runtime()
        result["session_count"] = len(self._sessions)
        return result


_manager: PiSessionManager | None = None


def get_pi_manager() -> PiSessionManager:
    global _manager
    if _manager is None:
        _manager = PiSessionManager()
    return _manager
