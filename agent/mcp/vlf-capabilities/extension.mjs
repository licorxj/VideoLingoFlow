/**
 * Pi CLI 扩展：把统一 invoke 网关注册成两个原生工具。
 *
 * 由 backend/pi_rpc/client.py 通过 --extension 显式加载；工具清单始终来自
 * GET /api/agent/tools，不在本文件里重复维护一份。
 *
 * 注意：Pi CLI 的 --tools 是 allowlist，client.py 会把 vlf_tools / vlf_invoke
 * 一并加入白名单，否则扩展注册的工具不会被激活。
 */
import { Type } from "typebox";

const API = (process.env.VLF_AGENT_API_BASE || "http://127.0.0.1:11001").replace(/\/+$/, "");
const TOKEN = process.env.VLF_AGENT_INVOKE_TOKEN || "";

function headers() {
  const base = { "Content-Type": "application/json", "X-VLF-Actor": "pi-cli" };
  if (TOKEN) base["X-Agent-Token"] = TOKEN;
  return base;
}

async function call(path, options = {}) {
  try {
    const response = await fetch(API + path, {
      ...options,
      headers: headers(),
      signal: AbortSignal.timeout(60000),
    });
    const text = await response.text();
    let data;
    try {
      data = JSON.parse(text);
    } catch {
      data = { raw: text.slice(0, 800) };
    }
    const payload = response.ok ? data : { http_status: response.status, ...data };
    return { content: [{ type: "text", text: JSON.stringify(payload, null, 2) }] };
  } catch (error) {
    return { content: [{ type: "text", text: JSON.stringify({ error: String(error) }) }] };
  }
}

export default function vlfCapabilitiesExtension(pi) {
  pi.registerTool({
    name: "vlf_tools",
    label: "VLF 能力工具清单",
    description: "列出本项目可调用的 vlf.* 工具、参数与风险等级。调用任何能力前先查这里。",
    parameters: Type.Object({}),
    async execute() {
      return call("/api/agent/tools");
    },
  });

  pi.registerTool({
    name: "vlf_invoke",
    label: "调用 VLF 能力",
    description:
      "调用一个已登记的 vlf.* 工具。写/高危工具会返回 confirmation_required 与 confirm_token，" +
      "把该令牌填回 confirm_token 再调用一次即可真正执行；也可用 dry_run=true 先演练。",
    parameters: Type.Object({
      tool: Type.String({ description: "工具名，来自 vlf_tools" }),
      args: Type.Optional(Type.Any()),
      dry_run: Type.Optional(Type.Boolean()),
      confirm_token: Type.Optional(Type.String()),
    }),
    async execute(_toolCallId, params) {
      const body = { tool: params.tool, args: params.args || {} };
      if (typeof params.dry_run === "boolean") body.dry_run = params.dry_run;
      if (params.confirm_token) body.confirm_token = params.confirm_token;
      return call("/api/agent/invoke", { method: "POST", body: JSON.stringify(body) });
    },
  });
}
