# 项目能力目录（自动生成 · 阶段 3）

> 本文件由 `agent/scripts/build_capability_catalog.py` 生成，请勿手工编辑。
> 数量均为脚本实测值，禁止硬编码旧数字；如需更新请重跑生成脚本。

## 1. 使用原则

1. **优先调用本项目能力**：节点 / 工作流模板 / 命名查询 / 项目 API；项目未覆盖时才使用通用工具。
2. **渐进披露**：先读 `agent/capabilities/catalog.json` 摘要，再按需加载分片，不要一次载入全量。
3. **受控调用**：能力目录只读；工具调用只经 `/api/agent/invoke` 白名单（invoke_enabled=True）；严禁任意 SQL；`boundaries.json` 是硬约束。
4. **凭据禁区**：鉴权 / 订阅 / 付费 / 密钥相关数据一律不读取、不推导、不回显。

## 2. 目录规模

| 类别 | 数量 | 索引 |
|---|---:|---|
| 节点 | 187 | `capabilities/nodes/index.json` |
| 节点分组 | 24 | `capabilities/nodes/categories.json` |
| HTTP 路由 | 569 | `capabilities/api/routes.json` |
| 可查询数据表 | 18 | `capabilities/db/schema.json` |
| 只读命名查询 | 12 | `capabilities/db/queries.json` |
| 工作流模板 | 49 | `capabilities/workflows/templates.json` |
| 接口族 | 7 | `capabilities/models/routes.json` |

## 3. 节点分组

| 分组 | 节点数 | 分片 |
|---|---:|---|
| `agent` | 2 | `capabilities/nodes/by-category/agent.json` |
| `agi_asset` | 6 | `capabilities/nodes/by-category/agi_asset.json` |
| `agi_data` | 3 | `capabilities/nodes/by-category/agi_data.json` |
| `agi_render` | 2 | `capabilities/nodes/by-category/agi_render.json` |
| `agi_shot` | 4 | `capabilities/nodes/by-category/agi_shot.json` |
| `agi_story` | 4 | `capabilities/nodes/by-category/agi_story.json` |
| `ai_desk` | 7 | `capabilities/nodes/by-category/ai_desk.json` |
| `ai_gen` | 22 | `capabilities/nodes/by-category/ai_gen.json` |
| `aigc` | 4 | `capabilities/nodes/by-category/aigc.json` |
| `asset` | 9 | `capabilities/nodes/by-category/asset.json` |
| `audio` | 11 | `capabilities/nodes/by-category/audio.json` |
| `file` | 3 | `capabilities/nodes/by-category/file.json` |
| `flow_control` | 6 | `capabilities/nodes/by-category/flow_control.json` |
| `hyperframes` | 4 | `capabilities/nodes/by-category/hyperframes.json` |
| `io` | 10 | `capabilities/nodes/by-category/io.json` |
| `music_gen` | 21 | `capabilities/nodes/by-category/music_gen.json` |
| `music_step` | 4 | `capabilities/nodes/by-category/music_step.json` |
| `network_request` | 7 | `capabilities/nodes/by-category/network_request.json` |
| `ocr` | 3 | `capabilities/nodes/by-category/ocr.json` |
| `preview` | 4 | `capabilities/nodes/by-category/preview.json` |
| `prompt_opt` | 3 | `capabilities/nodes/by-category/prompt_opt.json` |
| `translation` | 16 | `capabilities/nodes/by-category/translation.json` |
| `utility` | 12 | `capabilities/nodes/by-category/utility.json` |
| `video` | 20 | `capabilities/nodes/by-category/video.json` |

## 4. 数据库（只读）

允许查询的表：`cp_assets`, `cp_chapter_stitch`, `cp_characters`, `cp_creation_assets`, `cp_creation_chapters`, `cp_creation_characters`, `cp_creation_props`, `cp_creation_scenes`, `cp_creation_shots`, `cp_creations`, `cp_file_transit`, `cp_generation_tasks`, `cp_images`, `cp_projects`, `cp_style_presets`, `cp_videodub_workspaces`, `cp_videos`, `cp_workflow_versions`。

查询方式：`POST /api/agent/db/query`，body 只能是 `{query, params, limit, offset}`；
`query` 必须来自 `db/queries.json` 白名单，**不接受任何 SQL 字符串**。

## 5. 模型路由

- 配置来自 `backend/config/config.yaml` 的 `llm.*`（密钥字段已排除）。
- 策略/供应商/模型来自 QM-LocalRouter SQLite，能力目录只登记表结构摘要。
- 调用入口：`get_llm_client().chat(...)` 或 `get_direct_router().forward(...)`。

## 6. 能力 ID 格式

- `node:<id>`、`route:<METHOD> <path>`、`table:<name>`、`query:<id>`、`template:<id>`、`family:<name>`
- 通过 `GET /api/agent/capabilities/{id}` 查询单项；URL 中冒号与空格需编码。

## 7. 边界与 invoke

- 目录模式：`read_only`；`allow_raw_sql=False`；`invoke_enabled=True`。
- 单查询上限 50 行；审计日志：查询 `agent/data/audit/capability-queries.jsonl`、调用 `agent/data/audit/capability-invokes.jsonl`。
- vlf.* 工具：`capabilities/tools/index.json`（10 个）；入口 `GET /api/agent/tools` 与 `POST /api/agent/invoke`。
- 写/高危工具需一次性确认令牌（TTL 120s）与演练；审计只记元数据，不记参数值。

