// 标准化 Agent 后端契约。
//
// 「智能体」页面只依赖 AgentBackend 接口 + AG-UI 事件流（aguiSocket.ts），
// 不感知任何后端私有协议。后端列表由 GET /api/agents/providers 动态下发：
// 新增 Agent 只需实现后端 AgentProvider 契约 + 在此提供前端实现。
import { piRpcApi, type PiSession } from "@/api/piRpc";
import { agentProvidersApi, type AgentProviderInfo } from "@/api/agentProviders";

export interface AgentMessage {
  role: "user" | "assistant";
  text: string;
  thinking?: string;
}

export interface AgentSpec {
  /** 后端侧的项目标识，需唯一以保证新建智能体拿到独立会话 */
  projectId: string;
  systemPrompt: string;
  /** 模型 id（路由器返回的「模型组/模型」，如 DeepSeek/deepseek-v4-flash） */
  model?: string;
}

/** 模型条目：真源是 agent/config/models.json，全部经项目大模型路由器转发。 */
export interface AgentModel {
  id: string;
  name: string;
  /** 模型组（路由器 /v1/models 的 owned_by） */
  provider: string;
  api?: string;
  reasoning?: boolean;
  contextWindow?: number;
  configured?: boolean;
}

/** 模型目录：按模型组分组，供「模型组 → 模型」两级选择器使用。 */
export interface AgentModelGroup {
  name: string;
  count: number;
}

export interface AgentModelCatalog {
  models: AgentModel[];
  groups: AgentModelGroup[];
  /** 路由器地址（弹窗副标题展示） */
  baseUrl: string;
  source: string;
}

export interface AgentSessionHandle {
  sessionId: string;
  seq: number;
  messages: AgentMessage[];
}

export interface AgentRuntimeInfo {
  available: boolean;
  status: string;
  message?: string;
  sessionCount?: number;
}

/** 已上传到服务端的文件/图片 */
export interface AgentAttachment {
  name: string;
  path: string;
  size: number;
  mimeType: string;
  isImage: boolean;
  /** 本地预览用的 data URL（仅前端持有） */
  preview?: string;
}

/** 可被调用的 Skill / MCP 条目 */
export interface AgentIntegration {
  kind: "skill" | "mcp";
  id: string;
  name: string;
  path: string;
  enabled: boolean;
}

export interface AgentPromptExtras {
  /** 普通附件服务端路径（模型通过 read 工具读取） */
  attachments?: string[];
  /** 图片服务端路径（直送模型视觉通道） */
  images?: string[];
}

export interface AgentBackend {
  id: string;
  label: string;
  description: string;
  /** SSE 端点（必须直出标准 AG-UI 事件） */
  eventsUrl: (sessionId: string) => string;
  createSession: (spec: AgentSpec) => Promise<AgentSessionHandle>;
  newSession: (sessionId: string, systemPrompt: string) => Promise<AgentSessionHandle>;
  clearSession: (sessionId: string) => Promise<AgentSessionHandle>;
  prompt: (sessionId: string, text: string, extras?: AgentPromptExtras) => Promise<void>;
  /** 浏览器文件上传（字节进后端，返回可提交的服务端路径） */
  uploadAttachment: (sessionId: string, file: File) => Promise<AgentAttachment>;
  /** 列出可调用的 Skill / MCP */
  listIntegrations: () => Promise<{ skills: AgentIntegration[]; mcps: AgentIntegration[] }>;
  /** 列出该后端可选的模型（真源 agent/config/models.json） */
  listModels: () => Promise<AgentModel[]>;
  /** 从项目大模型路由器刷新模型清单并写回 agent/config/models.json */
  refreshModels: () => Promise<AgentModel[]>;
  /** 重新扫描本机已安装的 Skill / MCP */
  scanIntegrations: (kind: "skill" | "mcp") => Promise<void>;
  /** 全局启用/停用某个 Skill / MCP */
  setIntegrationEnabled: (kind: "skill" | "mcp", id: string, enabled: boolean) => Promise<void>;
  abort: (sessionId: string) => Promise<void>;
  closeSession: (sessionId: string) => Promise<void>;
  diagnostics: () => Promise<AgentRuntimeInfo>;
  /** 后端契约探测与能力协商结果（离线 fallback 时为 undefined） */
  info?: AgentProviderInfo;
}

function toHandle(data: PiSession): AgentSessionHandle {
  return {
    sessionId: data.session_id,
    seq: data.seq ?? data.message_count ?? 0,
    messages: (data.messages ?? []).map((m) => ({
      role: m.role,
      text: m.text,
      thinking: m.thinking,
    })),
  };
}

const piBackend: AgentBackend = {
  id: "pi",
  label: "小π Agent（Pi CLI）",
  description: "Node CLI 子进程 · SSE 直出 AG-UI · 当前用于调试",
  eventsUrl: (sessionId) => piRpcApi.eventsUrl(sessionId),
  createSession: async (spec) => {
    const { data } = await piRpcApi.createSession(spec.projectId, spec.systemPrompt, spec.model);
    return toHandle(data);
  },
  newSession: async (sessionId, systemPrompt) => {
    const { data } = await piRpcApi.newSession(sessionId, systemPrompt);
    return toHandle(data);
  },
  clearSession: async (sessionId) => {
    const { data } = await piRpcApi.clear(sessionId);
    return toHandle(data);
  },
  prompt: async (sessionId, text, extras) => {
    await piRpcApi.prompt(sessionId, text, undefined, extras?.attachments, extras?.images);
  },
  uploadAttachment: async (sessionId, file) => {
    const { data } = await piRpcApi.uploadAttachment(sessionId, file);
    return {
      name: data.name,
      path: data.path,
      size: data.size,
      mimeType: data.mime_type,
      isImage: data.is_image,
    };
  },
  listIntegrations: async () => {
    const { data } = await piRpcApi.getSettings();
    const map = (list: typeof data.skills, kind: "skill" | "mcp") =>
      (list ?? []).map((item) => ({
        kind,
        id: item.item_id,
        name: item.name,
        path: item.path,
        enabled: item.enabled,
      }));
    return { skills: map(data.skills, "skill"), mcps: map(data.mcps, "mcp") };
  },
  listModels: async () => (await piRpcApi.modelCatalog()).models,
  refreshModels: async () => {
    await piRpcApi.refreshModels();
    return (await piRpcApi.modelCatalog()).models;
  },
  scanIntegrations: async (kind) => {
    await piRpcApi.scan(kind);
  },
  setIntegrationEnabled: async (kind, id, enabled) => {
    await piRpcApi.toggleIntegration(kind, id, enabled);
  },
  abort: async (sessionId) => {
    await piRpcApi.abort(sessionId);
  },
  closeSession: async (sessionId) => {
    await piRpcApi.close(sessionId);
  },
  diagnostics: async () => {
    const { data } = await piRpcApi.getDiagnostics();
    return {
      available: data.enabled && data.status === "available",
      status: data.status,
      message: data.message,
      sessionCount: data.session_count,
    };
  },
};

/** 静态实现表：新增后端时在此提供前端实现，由后端 manifest 决定是否启用。 */
const STATIC_BACKENDS: AgentBackend[] = [piBackend];

/**
 * 当前可用后端。初始为静态 fallback；loadAgentBackends() 会按后端契约刷新。
 * 使用 let 的 live binding，使 getBackend() / defaultBackendId() 始终读到最新列表，
 * 页面里所有既有调用点无需传递列表参数。
 */
export let agentBackends: AgentBackend[] = STATIC_BACKENDS;

/**
 * 从后端契约接口动态加载：标签、能力协商与健康状态一律以服务端为准。
 * 后端声明了但前端尚无实现的 id 进入 pending，不伪装成可用后端。
 */
export async function loadAgentBackends(): Promise<{ backends: AgentBackend[]; pending: string[] }> {
  try {
    const list = await agentProvidersApi.list();
    const byId = new Map(STATIC_BACKENDS.map((b) => [b.id, b]));
    const enabled = list.providers.filter((p) => p.enabled !== false);
    const built = enabled
      .filter((p) => byId.has(p.id))
      .map((p) => ({
        ...byId.get(p.id)!,
        label: p.label,
        description: p.description,
        info: p,
      }));
    const pending = enabled.filter((p) => !byId.has(p.id)).map((p) => p.id);
    if (built.length) agentBackends = built;
    return { backends: agentBackends, pending };
  } catch {
    // 契约接口不可用（例如旧后端未重启）时保留离线 fallback，不影响现有对话
    return { backends: agentBackends, pending: [] };
  }
}

/** 默认后端 id（读取动态列表，替代页面内硬编码 agentBackends[0].id）。 */
export function defaultBackendId(): string {
  return agentBackends[0]?.id ?? "pi";
}

export function getBackend(id: string, backends: AgentBackend[] = agentBackends): AgentBackend {
  return backends.find((b) => b.id === id) ?? backends[0];
}
