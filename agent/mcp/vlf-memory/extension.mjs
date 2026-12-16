/**
 * Pi CLI 扩展：长期记忆工具（memory / memory_search）。
 *
 * 由 backend/pi_rpc/client.py 通过 --extension 加载；工具名会加入 --tools 白名单。
 *
 * 设计：
 * - 读取 agent/data/memory/memory_data.json —— 后端每次写库后刷新的只读快照，
 *   因此无需再开一条 HTTP 通道即可跨会话检索；
 * - 写入统一走 POST /api/pi/memory，由后端校验 scope/kind、落库（pi_agent_memory）
 *   并即时重新渲染快照，保证同一轮里写入的记忆下一轮就能被召回。
 *
 * 发布形态：Pi CLI 用 --no-extensions + 显式 --extension 加载本目录，CLI 内的扩展
 * 加载器会把 `typebox` 指定给扩展；那里没有 node_modules，所以仓库里保留的
 * extension.mjs 只能在 Pi CLI 内运行。独立回归（不经 CLI）请用同目录的
 * extension.bundle.mjs —— 它内联了 typebox，`node --check` 与直连加载都能通过。
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { Type } from "typebox";

const API = (process.env.VLF_AGENT_API_BASE || "http://127.0.0.1:11001").replace(/\/+$/, "");
const ROOT = process.env.VLF_PROJECT_ROOT || process.cwd();
const DATA_FILE = join(ROOT, "agent", "data", "memory", "memory_data.json");
const ACTOR = process.env.VLF_MEMORY_ACTOR || "";

function loadData() {
  try {
    return JSON.parse(readFileSync(DATA_FILE, "utf8"));
  } catch {
    return { schema: 1, items: [], scopes: ["global"], kinds: ["preference", "decision", "fact", "workflow", "note"] };
  }
}

function tokenize(text) {
  const lowered = String(text || "").toLowerCase();
  const latin = lowered.match(/[a-z0-9_\-]{2,}/g) || [];
  const cjk = Array.from(lowered).filter((char) => /[\u4e00-\u9fff]/.test(char));
  return [...latin, ...cjk];
}

function score(item, tokens) {
  const haystack = [item.title, item.content, (item.tags || []).join(" ")].join(" ").toLowerCase();
  return tokens.reduce((sum, token) => (token && haystack.includes(token) ? sum + 1 : sum), 0);
}

function visible(item, scope) {
  return item.scope === "global" || item.scope === scope;
}

async function post(path, body) {
  try {
    const response = await fetch(API + path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-VLF-Actor": "pi-cli" },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(20000),
    });
    const text = await response.text();
    let data;
    try {
      data = JSON.parse(text);
    } catch {
      data = { raw: text.slice(0, 800) };
    }
    return response.ok ? data : { http_status: response.status, ...data };
  } catch (error) {
    return { error: String(error) };
  }
}

export default function vlfMemoryExtension(pi) {
  pi.registerTool({
    name: "memory",
    label: "保存长期记忆",
    description:
      "保存一条跨会话长期记忆（用户偏好、已确认的项目决策、可复用事实）。" +
      "content 必填，scope 默认 global（对所有助手可见），kind ∈ preference/decision/fact/workflow/note。" +
      "传 id 表示更新已有条目（先用 memory_search 查 id），避免重复保存。不要存密钥、口令或易变的临时状态。",
    parameters: Type.Object({
      content: Type.String({ description: "要记住的内容，一句话写清结论与范围" }),
      title: Type.Optional(Type.String({ description: "短标题，便于列表展示" })),
      scope: Type.Optional(Type.String({ description: "global 或当前助手的 project_id（如 agent-general）" })),
      kind: Type.Optional(Type.String({ description: "preference / decision / fact / workflow / note" })),
      tags: Type.Optional(Type.Array(Type.String(), { description: "检索关键词" })),
      id: Type.Optional(Type.String({ description: "要更新的记忆 id；留空则新建" })),
    }),
    async execute(_toolCallId, params) {
      const body = {
        content: params.content,
        title: params.title,
        scope: params.scope,
        kind: params.kind,
        tags: params.tags,
        id: params.id,
        source: ACTOR || "pi",
      };
      const data = await post("/api/pi/memory", body);
      return { content: [{ type: "text", text: JSON.stringify(data, null, 2) }] };
    },
  });

  pi.registerTool({
    name: "memory_search",
    label: "检索长期记忆",
    description:
      "在项目长期记忆中检索。query 留空返回置顶与最近更新的条目。" +
      "不确定用户以前是否说过某偏好/决策时先查这里，而不是猜。",
    parameters: Type.Object({
      query: Type.Optional(Type.String({ description: "关键词，中文或英文均可" })),
      scope: Type.Optional(Type.String({ description: "限定可见范围，默认当前助手" })),
      limit: Type.Optional(Type.Number({ description: "返回条数，默认 8，最多 20" })),
    }),
    async execute(_toolCallId, params) {
      const data = loadData();
      const scope = params.scope || ACTOR || "global";
      const limit = Math.max(1, Math.min(20, Number(params.limit) || 8));
      const tokens = tokenize(params.query);
      const pool = (data.items || []).filter((item) => visible(item, scope));
      let picked;
      if (tokens.length) {
        picked = pool
          .map((item) => ({ item, score: score(item, tokens) }))
          .filter((row) => row.score > 0)
          .sort((a, b) => b.score - a.score || (b.item.updated_at || 0) - (a.item.updated_at || 0))
          .slice(0, limit)
          .map((row) => row.item);
        if (!picked.length) {
          return { content: [{ type: "text", text: JSON.stringify({ query: params.query, items: [], hint: "没有命中的记忆条目" }, null, 2) }] };
        }
      } else {
        picked = pool.slice(0, limit);
      }
      return { content: [{ type: "text", text: JSON.stringify({ query: params.query || "", count: picked.length, items: picked }, null, 2) }] };
    },
  });
}
