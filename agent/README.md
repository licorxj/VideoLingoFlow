# agent/ — 统一智能体资产目录

阶段 4 已完成：**运行时装配到 `agent/runtime/pi`（vendored 0.84.1，不入库）**、阶段 3 开启受控 invoke 网关、`thirdparty/pi` 完整保留作为 fallback，未删除任何文件。

回滚：`VLF_AGENT_ASSETS=legacy` 全部回退；`VLF_AGENT_RUNTIME=legacy` 只回退运行时。迁移脚本：`scripts/migrate_stage1.py`（资产）与 `scripts/migrate_stage4.py`（runtime）。

| 路径 | 用途 | 落地阶段 |
|---|---|---|
| `manifest.json` | 机器可读的 provider 清单、资产根、能力契约、runtime 版本与迁移进度 | 0~4 |
| `AGENTS.md` | 智能体认知入口（摘要层） | 0 |
| `paths.py` | 路径唯一解析入口（`VLF_AGENT_ROOT` / `VLF_AGENT_ASSETS` / `VLF_AGENT_RUNTIME`） | 0 / 4 |
| `providers/` | `AgentProvider` 抽象基类、探测注册、Pi 适配 | 0 |
| `runtime/pi/` | Pi CLI 运行时装配产物（dist + package.json + Junction 依赖），**不入库**；详见 `runtime/README.md` | 4 |
| `personas/` `skills/` `mcp/` `models/` `instructions/` `config/` `data/` | 人设、技能、MCP、模型路由、指导文件、运行配置、用户数据 | 1 |
| `tools/` | `vlf.*` 工具执行层（网关 / MCP server 共用） | 3 |
| `capabilities/catalog.json` `schema.json` `boundaries.json` | 能力目录摘要、目录契约、硬约束 | 2 / 3 |
| `capabilities/{nodes,api,db,workflows,models,tools}/` | 节点 / 路由 / 表 / 模板 / 模型族快照 + `vlf.*` 工具注册表 | 2 / 3 |
| `mcp/vlf-capabilities/` | 零依赖 stdio MCP server、Pi 原生工具扩展、接入配置 | 3 |
| `data/audit/` | 命名查询与 invoke 调用审计日志 | 2 / 3 |
| `scripts/` | 生成器、迁移/装配脚本、各阶段回归脚本 | 1~4 |

## 能力目录与 invoke（阶段 2 / 3）

- **真源**：`get_builtin_node_types()`、`app.openapi()`、`Base.metadata.tables`、工作流模板、接口配置、`config.yaml` 的 `llm.*`、QM-LocalRouter `app.db`。
- **生成**：`python agent/scripts/build_capability_catalog.py`（`--dry-run` 预览）；摘要 `catalog.json` + 分片 `nodes/by-category/*.json`、`api/routes.json`、`db/schema.json`、`workflows/templates.json`、`models/routes.json`。
- **只读查询**：`GET /api/agent/capabilities*` 与 `POST /api/agent/db/query`（仅白名单命名查询，SQLite `mode=ro`，单查询 ≤ 50 行）。
- **受控 invoke**：工具注册表 `capabilities/tools/index.json` 是唯一真源；`GET /api/agent/tools`、`POST /api/agent/invoke`、`POST /api/agent/invoke/confirm`。写/高危工具需一次性确认令牌（TTL 120s，绑定 tool + args_hash + actor），高危默认演练；可选共享密钥 `VLF_AGENT_INVOKE_TOKEN`。
- **原生工具**：`mcp/vlf-capabilities/server.py` 提供标准 MCP stdio server；`extension.mjs` 给 Pi 会话注册 `vlf_tools` / `vlf_invoke` 并由 `backend/pi_rpc/client.py` 加载。
- **边界**：`allow_raw_sql=false`、敏感表/列/API 前缀与密钥字段排除、审计只记元数据；严禁客户端指定模块/路由/SQL。

## 运行时装配（阶段 4）

`thirdparty/pi` 约 306 MB / 3317 个已入库文件，`node_modules` 占 250 MB 且 workspace 包是指向旧目录的 Junction，因此**不整目录复制**：装配脚本真实复制 dist（约 18 MB），`node_modules` 默认用 Junction 复用，并把 `@earendil-works/*` 重绑到新 `packages/*`。装配产物由 `.gitignore` 排除，未装配时 `runtime_root()` 自动回退 `thirdparty/pi`。

```bash
python agent/scripts/migrate_stage4.py --dry-run       # 预览
python agent/scripts/migrate_stage4.py                 # 装配（默认 junction）
python agent/scripts/migrate_stage4.py --deps copy     # 完全独立副本（阶段 5 删旧目录前）
python agent/scripts/migrate_stage4.py --clean         # 移除装配产物
```

改完源头（`build-pi.bat` / `thirdparty/install_thirdparty.py` 仍针对 `thirdparty/pi`）请重跑装配脚本同步 dist。

## 回归

```bash
python agent/scripts/verify_stage1.py          # 资产归位与路径
python agent/scripts/verify_stage2.py          # 只读能力目录
python agent/scripts/verify_stage3.py          # invoke 网关 / MCP / 确认令牌
python agent/scripts/verify_stage4.py --cli    # runtime 装配与实弹启动
```

后端只保留薄协议层：`backend/api/agent_providers.py`（provider 探测）、`backend/api/agent_capabilities.py`（只读目录）、`backend/api/agent_invoke.py`（受控网关）与现有 `backend/pi_rpc/`（Pi 适配）。新增 Agent 资产不得再放进 `backend/`。
