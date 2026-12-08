// 通用智能体契约接口（阶段 0）。
// 类型与 agent/providers/schema.json 对齐；页面不再硬编码后端列表。
import client from "./client";

export interface AgentProbeCheck {
  name: string;
  status: "pass" | "fail" | "skip";
  message: string;
}

export interface AgentProviderInfo {
  id: string;
  label: string;
  description: string;
  version?: string;
  event_protocol: string;
  capabilities: Record<string, boolean>;
  capability_modes?: Record<string, string>;
  required_contract?: string[];
  healthy: boolean;
  status: string;
  enabled?: boolean;
  frontend_impl?: string;
  runtime?: Record<string, unknown>;
  probe?: {
    deep: boolean;
    healthy: boolean;
    checks: AgentProbeCheck[];
    error: string | null;
  } | null;
  error?: string | null;
}

export interface AgentProviderList {
  schema_version: string;
  stage: number;
  event_protocol: string;
  healthy: boolean;
  agents_root: string;
  providers: AgentProviderInfo[];
  checked_at: number;
}

/** 阶段 3：受控 invoke 网关的工具清单（真源 agent/capabilities/tools/index.json）。 */
export interface AgentTool {
  name: string;
  description: string;
  risk: "read" | "write" | "high_risk";
  args: Record<string, unknown>;
  requires_confirmation: boolean;
  default_dry_run?: boolean;
}

export interface AgentToolList {
  stage: number;
  invoke_enabled: boolean;
  gateway: Record<string, string>;
  count: number;
  tools: AgentTool[];
}

export const agentToolsApi = {
  list: async (): Promise<AgentToolList> => {
    const { data } = await client.get<AgentToolList>("/api/agent/tools");
    return data;
  },
};

export const agentProvidersApi = {
  list: async (force = false): Promise<AgentProviderList> => {
    const { data } = await client.get<AgentProviderList>("/api/agents/providers", { params: { force } });
    return data;
  },
  get: async (id: string): Promise<AgentProviderInfo> => {
    const { data } = await client.get<AgentProviderInfo>(`/api/agents/providers/${encodeURIComponent(id)}`);
    return data;
  },
  probe: async (id: string, deep = false): Promise<AgentProviderInfo> => {
    const { data } = await client.post<AgentProviderInfo>(
      `/api/agents/providers/${encodeURIComponent(id)}/probe`,
      null,
      { params: { deep } },
    );
    return data;
  },
  contract: async () => {
    const { data } = await client.get("/api/agents/contract");
    return data as { schema: unknown; manifest: unknown };
  },
};
