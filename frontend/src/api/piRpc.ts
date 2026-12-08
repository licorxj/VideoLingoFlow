import client from "./client";
import { getApiUrl } from "./baseUrl";

export interface PiSession {
  session_id: string;
  project_id: string;
  model: string;
  tools: string[];
  streaming: boolean;
  message_count: number;
  last_error?: string | null;
  closed: boolean;
  seq?: number;
  messages?: PiChatMessage[];
}

export interface PiChatMessage {
  role: "user" | "assistant";
  text: string;
  thinking?: string;
}

export interface PiHistorySession {
  id: number;
  session_id: string;
  created_at: number;
  closed_at: number;
  message_count: number;
  messages: PiChatMessage[];
  cwd?: string;
  session_dir?: string;
}

export interface PiIntegration {
  kind: "skill" | "mcp";
  item_id: string;
  name: string;
  path: string;
  enabled: boolean;
}

export interface PiAttachment {
  name: string;
  path: string;
  size: number;
  mime_type: string;
  is_image: boolean;
}
export interface PiExpertPackSkill {
  slug: string;
  installed: boolean;
  installed_at: string;
}
export interface PiExpertPack {
  pack_id: string;
  display_name: string;
  version: string;
  installed_at: string;
  source: string;
  skills: PiExpertPackSkill[];
}
/** 工作台智能体的持久化记录（设置 + 对话历史 + 事件），字段名与后端 pi_agent_studio 对齐 */
export interface StudioAgentRecord {
  agent_id: string;
  name: string;
  preset_id: string;
  system_prompt: string;
  backend_id: string;
  project_id: string;
  session_id: string;
  model: string;
  seq: number;
  config: Record<string, unknown>;
  messages: unknown[];
  events: unknown[];
  status: string;
  created_at?: number;
  updated_at?: number;
}

export interface AgentTemplate {
  id: string;
  name: string;
  icon: string;
  category: string;
  description: string;
  system_prompt: string;
  suggestions: string[];
  model: string;
  builtin: boolean;
  sort_order: number;
  created_at: number;
  updated_at: number;
}

export interface PiAgentSettings {
  model_mode: "router" | "custom";
  custom_base_url: string;
  custom_api_key: string;
  custom_model: string;
  base_docs_paths: string[];
  read_blacklist: string[];
  write_blacklist: string[];
  tools_enabled: string[];
  skills: PiIntegration[];
  mcps: PiIntegration[];
  assistants: Record<
    string,
    {
      persona?: string;
      docs_path?: string;
      read_blacklist?: string[];
      write_blacklist?: string[];
    }
  >;
}

export const piRpcApi = {
  createSession: (projectId: string, systemPrompt?: string, model?: string) =>
    client.post<PiSession>("/api/pi/sessions", {
      project_id: projectId,
      system_prompt: systemPrompt,
      model,
    }),
  getSession: (sessionId: string) =>
    client.get<PiSession>(`/api/pi/sessions/${encodeURIComponent(sessionId)}`),
  prompt: (
    sessionId: string,
    message: string,
    streamingBehavior?: "steer" | "followUp",
    attachments?: string[],
    images?: string[],
  ) =>
    client.post(`/api/pi/sessions/${encodeURIComponent(sessionId)}/prompt`, {
      message,
      streaming_behavior: streamingBehavior,
      attachments,
      images,
    }),
  /** 浏览器上传附件/图片，返回服务端绝对路径（可直接放进 prompt 的 attachments/images） */
  uploadAttachment: (sessionId: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return client.post<PiAttachment>(
      `/api/pi/sessions/${encodeURIComponent(sessionId)}/attachments`,
      form,
    );
  },
  abort: (sessionId: string) =>
    client.post(`/api/pi/sessions/${encodeURIComponent(sessionId)}/abort`),
  close: (sessionId: string) =>
    client.delete(`/api/pi/sessions/${encodeURIComponent(sessionId)}`),
  clear: (sessionId: string) =>
    client.post<PiSession>(
      `/api/pi/sessions/${encodeURIComponent(sessionId)}/clear`,
    ),
  newSession: (sessionId: string, systemPrompt?: string) =>
    client.post<PiSession>(
      `/api/pi/sessions/${encodeURIComponent(sessionId)}/new`,
      { system_prompt: systemPrompt },
    ),
  history: (sessionId: string) =>
    client.get<PiHistorySession[]>(
      `/api/pi/sessions/${encodeURIComponent(sessionId)}/history`,
    ),
  restoreHistory: (sessionId: string, historyId: number) =>
    client.post<PiSession>(
      `/api/pi/sessions/${encodeURIComponent(sessionId)}/history/${historyId}/restore`,
    ),
  deleteHistory: (sessionId: string, historyId: number) =>
    client.delete<{ success: boolean }>(
      `/api/pi/sessions/${encodeURIComponent(sessionId)}/history/${historyId}`,
    ),
  getSettings: () => client.get<PiAgentSettings>("/api/pi/settings"),
  updateSettings: (values: Partial<PiAgentSettings>) =>
    client.put<PiAgentSettings>("/api/pi/settings", { values }),
  updateAssistant: (assistantId: string, values: Record<string, unknown>) =>
    client.put(`/api/pi/settings/assistants/${assistantId}`, { values }),
  scan: (kind: "docs" | "skill" | "mcp") =>
    client.post(
      kind === "docs"
        ? "/api/pi/settings/scan/docs"
        : `/api/pi/settings/scan/${kind}`,
    ),
  toggleIntegration: (
    kind: "skill" | "mcp",
    itemId: string,
    enabled: boolean,
  ) =>
    client.put(`/api/pi/settings/${kind}/${encodeURIComponent(itemId)}`, {
      enabled,
    }),
  staging: () =>
    client.get<{ name: string; path: string }[]>("/api/pi/settings/staging"),
  packs: () => client.get<PiExpertPack[]>("/api/pi/settings/packs"),
  authorizePack: (packId: string) =>
    client.post<{ pack_id: string; authorized: string[]; missing: string[] }>(
      "/api/pi/settings/packs/authorize",
      { pack_id: packId },
    ),
  clearCache: (category: "sessions" | "models" | "staging" | "all") =>
    client.post<{ sessions: number; models: number; staging: number }>(
      "/api/pi/cache/clear",
      { category },
    ),
  // 智能体模板库（统一解包 data，调用方直接拿到业务数据）
  listTemplates: async () => (await client.get<AgentTemplate[]>("/api/pi/templates")).data,
  saveTemplate: async (values: Partial<AgentTemplate>) =>
    (await client.post<AgentTemplate>("/api/pi/templates", { values })).data,
  deleteTemplate: async (id: string) =>
    (await client.delete<{ success: boolean; id: string }>(
      `/api/pi/templates/${encodeURIComponent(id)}`,
    )).data,
  exportTemplates: async () =>
    (await client.get<{ version: number; templates: AgentTemplate[] }>(
      "/api/pi/templates/export",
    )).data,
  importTemplates: async (templates: AgentTemplate[]) =>
    (await client.post<{ count: number; templates: AgentTemplate[] }>(
      "/api/pi/templates/import",
      { templates },
    )).data,
  // 智能体工作台（设置 + 对话历史持久化）
  studioAgents: async () =>
    (await client.get<StudioAgentRecord[]>("/api/pi/studio/agents")).data,
  saveStudioAgents: async (agents: StudioAgentRecord[]) =>
    (await client.put<{ count: number; agents: StudioAgentRecord[] }>(
      "/api/pi/studio/agents", { agents },
    )).data,
  /** Agent 可选模型（真源 agent/config/models.json，按模型组分组） */
  modelCatalog: async () => {
    const { data } = await client.get<{
      source: string;
      base_url: string;
      count: number;
      groups: { name: string; count: number }[];
      models: {
        id: string;
        name: string;
        provider: string;
        group?: string;
        api?: string;
        reasoning?: boolean;
        contextWindow?: number;
      }[];
    }>("/api/pi/settings/models");
    return {
      source: data.source,
      baseUrl: data.base_url,
      groups: data.groups ?? [],
      models: (data.models ?? []).map((m) => ({
        id: m.id,
        name: m.name || m.id,
        provider: m.group || m.provider,
        api: m.api,
        reasoning: m.reasoning,
        contextWindow: m.contextWindow,
        configured: true,
      })),
    };
  },
  /** 把项目大模型路由器的模型清单刷新写入 agent/config/models.json */
  refreshModels: () =>
    client.post<{ success: boolean; count: number; groups: { name: string; count: number }[]; baseUrl: string }>(
      "/api/pi/settings/models/refresh",
    ),
  install: (
    kind: "skill" | "mcp",
    name: string,
    level: "project" | "system",
    sourceDir: string,
  ) =>
    client.post<{
      kind: string;
      name: string;
      level: string;
      target: string;
      enabled: boolean;
    }>("/api/pi/settings/install", { kind, name, level, source_dir: sourceDir }),
  eventsUrl: (sessionId: string) =>
    getApiUrl(`/api/pi/sessions/${encodeURIComponent(sessionId)}/events`),
  getRuntime: () => client.get<PiRuntimeInfo>("/api/pi/runtime"),
  getDiagnostics: () => client.get<PiRuntimeInfo>("/api/pi/diagnostics"),
};

export interface PiRuntimeInfo {
  enabled: boolean;
  status:
    | "disabled"
    | "missing_runtime"
    | "incompatible_runtime"
    | "missing_dependencies"
    | "launch_failed"
    | "available";
  message?: string;
  node_version?: string;
  node_path?: string;
  cli_path?: string;
  launch_error?: string;
  checks?: Record<string, boolean>;
  session_count?: number;
}
