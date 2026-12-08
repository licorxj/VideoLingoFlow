# vlf-capabilities（阶段 3）

把项目能力以 `vlf.*` 原生工具的形式暴露出去。**唯一真源**是 `agent/capabilities/tools/index.json`，本目录不另维护工具列表。

## 三个入口

| 入口 | 文件 | 消费方 | 说明 |
|---|---|---|---|
| 统一网关 | `backend/api/agent_invoke.py` | 所有客户端 | `GET /api/agent/tools`、`POST /api/agent/invoke`、`POST /api/agent/invoke/confirm`、`GET /api/agent/invoke/audit` |
| MCP server | `server.py` | 任意标准 MCP 客户端 | stdio、零第三方依赖，实现 MCP 2024-11-05 最小子集；调用转发到网关 |
| Pi 扩展 | `extension.mjs` | 项目内小 Pi 会话 | 注册 `vlf_tools` / `vlf_invoke` 两个原生工具（由 `backend/pi_rpc/client.py` 用 `--extension` 加载） |

## 安全门闩

- 工具名必须出现在 `tools/index.json`，客户端**不能**指定模块、路由或 SQL。
- 参数按注册表声明严格校验（类型、必填、长度、枚举、范围、未登记字段一律拒绝）。
- `write` / `high_risk` 工具需要一次性确认令牌：先 `POST /api/agent/invoke` 拿 `confirm_token`（绑定 tool + args_hash + actor，TTL 120s），再带令牌调用或 `POST /api/agent/invoke/confirm`。
- 高危工具默认演练；`dry_run=true` 只返回预览，不产生任何写入。
- 可选共享密钥 `VLF_AGENT_INVOKE_TOKEN`（请求头 `X-Agent-Token`）；设置后 invoke/confirm 必须携带。
- 审计写 `agent/data/audit/capability-invokes.jsonl`，**只记元数据**（actor、tool、args_hash、risk、confirmed、status），不记参数值与结果。
- 阶段 2 的敏感表/列/API 前缀/密钥字段排除规则原样保留。

## 使用

```bash
# 1) 工具清单
curl http://127.0.0.1:11001/api/agent/tools

# 2) 只读调用（直接执行）
curl -X POST http://127.0.0.1:11001/api/agent/invoke \
  -H "Content-Type: application/json" \
  -d '{"tool":"vlf.db.query","args":{"query":"list_creations","limit":3}}'

# 3) 写调用：先拿令牌
curl -X POST http://127.0.0.1:11001/api/agent/invoke \
  -H "Content-Type: application/json" \
  -d '{"tool":"vlf.workflow.run","args":{"workflow_id":"1715b8c78c7c"},"dry_run":true}'

# 4) 带令牌真正执行（参数以令牌记录为准，不接受重传）
curl -X POST http://127.0.0.1:11001/api/agent/invoke/confirm \
  -H "Content-Type: application/json" \
  -d '{"confirm_token":"<上一步返回的令牌>"}'
```

MCP 客户端按 `servers.json` 的 `client_example` 配置；`tools/call` 的 `arguments` 支持两个桥接字段：`_dry_run`（演练）与 `_confirm_token`（确认），它们会被剥离后映射为网关字段，不会传给工具本身。

## 新增工具

只改 `agent/capabilities/tools/index.json`（声明 name/risk/args/backend/permission），并在 `agent/tools/vlf_capabilities.py` 的 `_HANDLERS` 或写 handler 分支里实现 `backend.target`。改完重跑：

```bash
python agent/scripts/verify_stage3.py
```
