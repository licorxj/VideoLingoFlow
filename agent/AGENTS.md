# VideoLingo 智能体认知入口

本文件是智能体读取本项目的第一份指令（渐进披露的摘要层）。详细能力目录见 `capabilities/catalog.json`，硬约束见 `capabilities/boundaries.json`，可调用工具见 `capabilities/tools/index.json`。

## 当前状态（阶段 4）

- 统一资产根目录为 `agent/`，路径解析唯一入口 `agent/paths.py::resolve()`；运行时用 `runtime_root()`。
- 技能、MCP 配置、模型配置、指导文件、人设、会话/附件/暂存数据已归位；旧目录保留为兼容 fallback（`VLF_AGENT_ASSETS=legacy`）。
- 默认智能体为 `pi`，运行时已装配到 `agent/runtime/pi`（vendored **0.84.1**，由 `scripts/migrate_stage4.py` 生成、不入库）；未装配的克隆自动回退 `thirdparty/pi`，`VLF_AGENT_RUNTIME=legacy` 可单独回退。
- 事件协议只有一种：**AG-UI**。私有事件必须经 translator 转换后对外。
- 阶段 2 落地**只读**能力目录（节点 / HTTP 路由 / 数据表 / 命名查询 / 工作流模板 / 模型接口族）。
- 阶段 3 开启**受控 invoke 网关**：`vlf.*` 工具白名单，写/高危操作需演练与一次性确认令牌；MCP server（`mcp/vlf-capabilities/server.py`）与 Pi 原生工具扩展（`extension.mjs`）共用同一网关。
- 阶段 4 完成运行时切换；`thirdparty/pi` 完整保留，删除留到阶段 5。
- Toonflow 创作智能体是独立链路，不在本体系内，不做改动。

## 行为规则

1. **优先调用本项目能力**：凡项目已有节点、工作流、模型路由、素材、任务能力，优先使用；项目未覆盖时才使用通用工具（`read/write/edit/bash`）。
2. **路径纪律**：所有相对路径从 `PROJECT_ROOT` 解析；Agent 资产只读写 `agent/` 下目录，不写入 `backend/`；`agent/runtime/pi/` 是装配产物，重跑脚本会覆盖，不要手工编辑。
3. **能力边界**：以 `capabilities/boundaries.json` 为准（硬约束）。数据库查询只走白名单命名查询；工具调用只走 `tools/index.json`；严禁任意 SQL、严禁客户端指定模块/路由、严禁绕过确认令牌。
4. **凭据**：不得读取、推导或泄露 `backend/auth` 及任何鉴权/订阅/付费逻辑；密钥字段与 `secret://` 引用一律不解析、不回显。
5. **渐进披露**：先读 `capabilities/catalog.json` 摘要，再读 `instructions/capability-index.md`，最后按需加载 `capabilities/nodes/by-category/*.json` 等分片，不要一次载入全量文档。
6. **目录保鲜**：能力数量以生成脚本实测为准；新增节点/路由/表后重跑 `python agent/scripts/build_capability_catalog.py`，禁止硬编码旧数字。

## 能力入口

| 用途 | 接口 / 文件 |
|---|---|
| 目录摘要 | `GET /api/agent/capabilities` |
| 检索 / 单项 | `GET /api/agent/capabilities/search?q=`、`GET /api/agent/capabilities/{capability_id}` |
| 边界、认知索引 | `GET /api/agent/boundaries`、`GET /api/agent/instructions` |
| 表结构、命名查询 | `GET /api/agent/db/schema`、`GET /api/agent/db/queries`、`POST /api/agent/db/query` |
| 工具清单 / 调用 | `GET /api/agent/tools`、`POST /api/agent/invoke`、`POST /api/agent/invoke/confirm` |
| 调用审计 | `GET /api/agent/invoke/audit` |
| provider 契约 | `GET /api/agents/providers` |

阶段 2/3 的写入仅限两类审计日志 `agent/data/audit/capability-{queries,invokes}.jsonl`；阶段 4 另有一次性的运行时装配产物 `agent/runtime/pi/`（不入库）。任何业务写入都必须经确认令牌，不接受客户端自造令牌。

## 接入新智能体

实现 `agent/providers/base.py` 的 `AgentProvider`，放入 `agent/providers/`，在 `agent/manifest.json` 注册，通过 `GET /api/agents/providers` 的探测后即可被前端发现。

## 长期记忆（阶段 5）

- 权威数据在 `pi_agent_memory` 表（`agent/data/sessions/pi_sessions.db`）；`agent/data/memory/memory_data.json` 是后端每次写库后重建的只读快照，供 Pi 原生工具读取。
- 模型侧工具：`memory`（保存/更新）、`memory_search`（检索），由 `agent/mcp/vlf-memory/extension.mjs` 注册，`backend/pi_rpc/client.py` 自动加载并加入 `--tools` 白名单。
- 注入：会话创建时注入置顶+最近的记忆；每轮用户消息按关键词召回后再注入（`PiSessionManager._memory_block`）。
- 宿主会话转录落盘为 `agent/data/sessions/<project>/agent_messages.jsonl`（含工具调用），可入库；sqlite 只存摘要视图。
- REST：`GET/POST /api/pi/memory`、`PUT/DELETE /api/pi/memory/{memory_id}`。
- 回归：`python agent/scripts/verify_stage5.py`。
