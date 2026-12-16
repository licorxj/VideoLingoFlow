import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { marked } from "marked";
import {
  Bot, Plus, Send, Square, Trash2, RefreshCw, Bug, Wrench,
  Loader2, X, MessageSquarePlus, Radio, ChevronDown, ChevronUp,
  Paperclip, Image as ImageIcon, Puzzle, FileText, Check, Cpu, Library, Bookmark,
} from "lucide-react";
import ModelSelectPopup from "@/components/agent/ModelSelectPopup";
import AgentTemplateLibrary from "@/components/agent/AgentTemplateLibrary";
import { piRpcApi, type AgentTemplate, type StudioAgentRecord } from "@/api/piRpc";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import {
  agentBackends, getBackend, loadAgentBackends, defaultBackendId,
  type AgentBackend, type AgentMessage, type AgentAttachment, type AgentIntegration,
  type AgentModel,
} from "@/lib/agentBackends";
import { createAgUiEventSource, type AgUiEventSource } from "@/lib/aguiSocket";
import { agentToolsApi, type AgentTool } from "@/api/agentProviders";
import { useKeepAliveActive } from "@/components/layout/keepAliveActive";

marked.setOptions({ gfm: true, breaks: true });

// 智能体预设：仅决定 systemPrompt 与展示，后端协议一律走标准 AG-UI。
const PRESETS = [
  { id: "general", label: "通用助手", prompt: "你是 VideoLingo 项目的通用 AI 助手。回答简洁、准确，优先给出可执行步骤。" },
  { id: "workflow", label: "工作流编排", prompt: "你是工作流编排助手，熟悉本项目节点链、分步执行与任务投递，请协助设计与排查工作流。" },
  { id: "node", label: "节点开发", prompt: "你是后端节点开发助手，熟悉 BaseStep、step_registry 与 builtin_node_types，请协助编写与调试节点。" },
  { id: "debug", label: "调试分析", prompt: "你是调试分析助手。请基于事件流与日志定位问题，先列证据再给结论，避免猜测。" },
  { id: "custom", label: "自定义", prompt: "" },
];

type UiMessage =
  | { kind: "user"; text: string; attachments?: AgentAttachment[] }
  | { kind: "text"; text: string }
  | { kind: "thinking"; text: string }
  | { kind: "tool"; name: string; args: string; result: string };

interface EventLogEntry {
  t: number;
  type: string;
  detail: string;
}

interface AgentInstance {
  id: string;
  name: string;
  presetId: string;
  systemPrompt: string;
  backendId: string;
  projectId: string;
  sessionId: string | null;
  seq: number;
  /** 建会话时选定的 Pi 模型（provider/model），为空表示走 config.yaml 默认 */
  model?: string;
  messages: UiMessage[];
  events: EventLogEntry[];
  busy: boolean;
  status: string;
  runStartedAt?: number;
  /** 数据库持久化记录的创建时间，回传以保持排序稳定 */
  createdAt?: number;
}

type AgentPatch = Partial<AgentInstance> | ((a: AgentInstance) => Partial<AgentInstance>);

function toUiMessages(messages: AgentMessage[]): UiMessage[] {
  const out: UiMessage[] = [];
  for (const m of messages) {
    if (m.thinking) out.push({ kind: "thinking", text: m.thinking });
    out.push({ kind: m.role === "user" ? "user" : "text", text: m.text });
  }
  return out;
}

function renderMarkdown(text: string): string {
  try {
    return marked.parse(text, { async: false }) as string;
  } catch {
    return text;
  }
}

function shortId(): string {
  return Math.random().toString(36).slice(2, 8);
}

const ACTIVE_KEY = "vl_studio_active_agent";

function toRecord(a: AgentInstance): StudioAgentRecord {
  return {
    agent_id: a.id,
    name: a.name,
    preset_id: a.presetId,
    system_prompt: a.systemPrompt,
    backend_id: a.backendId,
    project_id: a.projectId,
    session_id: a.sessionId ?? "",
    model: a.model ?? "",
    seq: a.seq,
    config: {},
    messages: a.messages as unknown[],
    events: a.events as unknown[],
    status: a.status,
    created_at: a.createdAt,
  };
}

function fromRecord(r: StudioAgentRecord): AgentInstance {
  const status = r.status || "就绪";
  return {
    id: r.agent_id,
    name: r.name || "智能体",
    presetId: r.preset_id,
    systemPrompt: r.system_prompt,
    backendId: r.backend_id || "pi",
    projectId: r.project_id,
    sessionId: r.session_id || null,
    seq: r.seq || 0,
    model: r.model || undefined,
    messages: (r.messages ?? []) as UiMessage[],
    events: (r.events ?? []) as EventLogEntry[],
    busy: false,
    status: status === "运行中" || status.includes("错误") ? "就绪" : status,
    createdAt: r.created_at,
  };
}

export default function AgentStudio() {
  // 页面被 KeepAlive 隐藏时停止 SSE，回到标签页再用 after=seq 续上，不丢消息
  const keepAliveActive = useKeepAliveActive();
  const [backends, setBackends] = useState<AgentBackend[]>(agentBackends);
  const [agents, setAgents] = useState<AgentInstance[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [connEpoch, setConnEpoch] = useState(0);
  const [draft, setDraft] = useState("");
  const [showCreate, setShowCreate] = useState(false);
  const [formName, setFormName] = useState("");
  const [formPreset, setFormPreset] = useState(PRESETS[0].id);
  const [formPrompt, setFormPrompt] = useState(PRESETS[0].prompt);
  const [formModel, setFormModel] = useState("");
  const [modelOpen, setModelOpen] = useState(false);
  const [formModelOpen, setFormModelOpen] = useState(false);
  const [models, setModels] = useState<AgentModel[]>([]);
  const [modelsError, setModelsError] = useState("");
  const [creating, setCreating] = useState(false);
  const [debugOpen, setDebugOpen] = useState(true);
  const [runtime, setRuntime] = useState<{ available: boolean; status: string; message?: string; sessionCount?: number } | null>(null);
  const [pageError, setPageError] = useState("");
  const [eventsExpanded, setEventsExpanded] = useState(true);
  const [attachments, setAttachments] = useState<AgentAttachment[]>([]);
  const [uploading, setUploading] = useState(false);
  const [showIntegrations, setShowIntegrations] = useState(false);
  const [integrationTab, setIntegrationTab] = useState<"skill" | "mcp" | "tools">("skill");
  const [integrations, setIntegrations] = useState<{ skills: AgentIntegration[]; mcps: AgentIntegration[] }>({ skills: [], mcps: [] });
  const [agentTools, setAgentTools] = useState<AgentTool[]>([]);
  const [integrationBusy, setIntegrationBusy] = useState(false);
  const [integrationError, setIntegrationError] = useState("");
  const [templateLibOpen, setTemplateLibOpen] = useState(false);
  const [templateDraft, setTemplateDraft] = useState<Partial<AgentTemplate> | null>(null);
  const [templates, setTemplates] = useState<AgentTemplate[]>([]);

  const agentsRef = useRef(agents);
  agentsRef.current = agents;
  const hydratedRef = useRef(false);
  const saveTimerRef = useRef<number | null>(null);
  const sourceRef = useRef<AgUiEventSource | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const imageInputRef = useRef<HTMLInputElement | null>(null);

  const patchAgent = useCallback((id: string, patch: AgentPatch) => {
    setAgents((prev) => prev.map((a) =>
      a.id === id ? { ...a, ...(typeof patch === "function" ? patch(a) : patch) } : a));
  }, []);

  const appendText = useCallback((id: string, kind: "text" | "thinking", delta: string) => {
    if (!delta) return;
    patchAgent(id, (a) => {
      const list = a.messages.slice();
      const last = list[list.length - 1];
      if (last && last.kind === kind && (last.kind === "text" || last.kind === "thinking")) {
        list[list.length - 1] = { ...last, text: last.text + delta };
      } else {
        list.push(kind === "text" ? { kind: "text", text: delta } : { kind: "thinking", text: delta });
      }
      return { messages: list };
    });
  }, [patchAgent]);

  const patchLastTool = useCallback((id: string, patch: (m: Extract<UiMessage, { kind: "tool" }>) => Extract<UiMessage, { kind: "tool" }>) => {
    patchAgent(id, (a) => {
      const list = a.messages.slice();
      for (let i = list.length - 1; i >= 0; i--) {
        const m = list[i];
        if (m.kind === "tool") {
          list[i] = patch(m);
          break;
        }
      }
      return { messages: list };
    });
  }, [patchAgent]);

  const persistNow = useCallback(async () => {
    if (!hydratedRef.current) return;
    const list = agentsRef.current;
    try {
      await piRpcApi.saveStudioAgents(list.map(toRecord));
    } catch {
      // 保存失败不打断对话；下一次变更会重试
    }
  }, []);

  const schedulePersist = useCallback(() => {
    if (!hydratedRef.current) return;
    if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current);
    saveTimerRef.current = window.setTimeout(() => {
      saveTimerRef.current = null;
      void persistNow();
    }, 1000);
  }, [persistNow]);

  // 首屏恢复：读取已存智能体；探测会话是否存活，失效则用同一 projectId 静默重建，保证可继续对话
  useEffect(() => {
    let cancelled = false;
    (async () => {
      let records: StudioAgentRecord[];
      try {
        records = await piRpcApi.studioAgents();
      } catch {
        hydratedRef.current = true;
        return;
      }
      if (cancelled) return;
      if (records.length) {
        const restored = await Promise.all(records.map(async (r) => {
          if (!r.session_id) return fromRecord(r);
          try {
            await piRpcApi.getSession(r.session_id);
            return fromRecord(r);
          } catch {
            try {
              const handle = await getBackend(r.backend_id || "pi").createSession({
                projectId: r.project_id,
                systemPrompt: r.system_prompt,
                model: r.model || undefined,
              });
              return { ...fromRecord(r), sessionId: handle.sessionId, seq: handle.seq, status: "已重连，历史已恢复" };
            } catch {
              return { ...fromRecord(r), sessionId: null, status: "会话已失效，发送时将自动重建" };
            }
          }
        }));
        if (cancelled) return;
        setAgents(restored);
        const stored = window.localStorage.getItem(ACTIVE_KEY);
        const nextActive = stored && restored.some((a) => a.id === stored) ? stored : (restored[0]?.id ?? null);
        setActiveId(nextActive);
      }
      hydratedRef.current = true;
    })();
    return () => { cancelled = true; };
  }, []);

  const refreshRuntime = useCallback(async () => {
    try {
      setRuntime(await getBackend(defaultBackendId()).diagnostics());
    } catch (e) {
      setRuntime({ available: false, status: "unreachable", message: (e as Error).message });
    }
  }, []);

  // 后端列表由 /api/agents/providers 动态下发；接口不可用时保留静态 fallback
  useEffect(() => {
    void loadAgentBackends().then(({ backends: list }) => setBackends(list));
    void agentToolsApi.list().then((r) => setAgentTools(r.tools)).catch(() => setAgentTools([]));
    void getBackend(defaultBackendId()).listModels()
      .then((list) => { setModels(list); setModelsError(""); })
      .catch((e) => setModelsError((e as Error).message));
    void piRpcApi.listTemplates().then(setTemplates).catch(() => setTemplates([]));
  }, []);

  useEffect(() => {
    void refreshRuntime();
  }, [refreshRuntime]);

  useEffect(() => {
    if (!hydratedRef.current) return;
    schedulePersist();
    if (activeId) window.localStorage.setItem(ACTIVE_KEY, activeId);
    else window.localStorage.removeItem(ACTIVE_KEY);
  }, [agents, activeId, schedulePersist]);

  // 卸载时关闭本页创建的后端会话，避免残留 CLI 子进程；并落盘最后一次变更
  useEffect(() => () => {
    if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current);
    if (hydratedRef.current) void piRpcApi.saveStudioAgents(agentsRef.current.map(toRecord)).catch(() => {});
    for (const a of agentsRef.current) {
      if (a.sessionId) void getBackend(a.backendId).closeSession(a.sessionId).catch(() => {});
    }
  }, []);

  // 活动智能体 / 会话变更时重连 AG-UI SSE；消息更新不会触发重连
  useEffect(() => {
    const agent = agentsRef.current.find((a) => a.id === activeId);
    if (!agent?.sessionId) return;
    // 页面被 KeepAlive 隐藏时保持挂载（对话状态不能丢），但断开 SSE，
    // 等重新可见时用 after=seq 重新订阅，补回隐藏期间产生的事件。
    if (!keepAliveActive) return;
    const aid = agent.id;
    const backend = getBackend(agent.backendId);
    const source = createAgUiEventSource({
      url: backend.eventsUrl(agent.sessionId),
      after: agent.seq,
      onSeq: (seq) => patchAgent(aid, (a) => ({ seq: Math.max(a.seq, seq) })),
      onRunStarted: () => patchAgent(aid, { busy: true, status: "运行中", runStartedAt: Date.now() }),
      onText: (delta) => appendText(aid, "text", delta),
      onReasoning: (delta) => appendText(aid, "thinking", delta),
      onToolStart: (name) => patchAgent(aid, (a) => ({
        messages: [...a.messages, { kind: "tool", name, args: "", result: "" }],
      })),
      onToolArgs: (delta) => patchLastTool(aid, (m) => ({ ...m, args: m.args + delta })),
      onToolResult: (content) => patchLastTool(aid, (m) => ({ ...m, result: content })),
      onWarn: (message) => appendText(aid, "thinking", `⚠️ ${message}`),
      onRunFinished: () => patchAgent(aid, { busy: false, status: "就绪", runStartedAt: undefined }),
      onRunError: (message) => patchAgent(aid, { busy: false, status: `错误：${message}`, runStartedAt: undefined }),
      onError: () => patchAgent(aid, { status: "事件连接中断，正在重连…" }),
      onRaw: (ev) => {
        const type = String(ev.type ?? "unknown");
        const detail = ev.delta != null ? String(ev.delta).slice(0, 80)
          : ev.message != null ? String(ev.message).slice(0, 80)
            : ev.toolCallName != null ? String(ev.toolCallName) : "";
        patchAgent(aid, (a) => ({
          events: [...a.events, { t: Date.now(), type, detail }].slice(-100),
        }));
      },
    });
    sourceRef.current = source;
    return () => {
      source.close();
      if (sourceRef.current === source) sourceRef.current = null;
    };
  }, [activeId, connEpoch, keepAliveActive, patchAgent, appendText, patchLastTool]);

  const activeMessageCount = agents.find((a) => a.id === activeId)?.messages.length ?? 0;
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [activeId, activeMessageCount]);

  // 上游异常（如 LLM 不通导致 Pi 持续重试、永不发结束事件）时兜底解除 busy
  useEffect(() => {
    const timer = window.setInterval(() => {
      const now = Date.now();
      for (const a of agentsRef.current) {
        if (a.busy && a.runStartedAt && now - a.runStartedAt > 120000) {
          patchAgent(a.id, {
            busy: false,
            status: "超时：上游未在时限内完成，可重试或点击停止",
            runStartedAt: undefined,
          });
        }
      }
    }, 5000);
    return () => window.clearInterval(timer);
  }, [patchAgent]);

  const active = agents.find((a) => a.id === activeId) ?? null;
  const backend = active ? getBackend(active.backendId) : null;
  const integrationList = integrationTab === "skill" ? integrations.skills
    : integrationTab === "mcp" ? integrations.mcps : [];

  const reconnect = () => setConnEpoch((n) => n + 1);

  const loadIntegrations = useCallback(async () => {
    setIntegrationBusy(true);
    setIntegrationError("");
    try {
      setIntegrations(await getBackend(defaultBackendId()).listIntegrations());
    } catch (e) {
      setIntegrationError((e as Error).message);
    } finally {
      setIntegrationBusy(false);
    }
  }, []);

  const openIntegrations = () => {
    const next = !showIntegrations;
    setShowIntegrations(next);
    if (next) void loadIntegrations();
  };

  const scanIntegrations = async () => {
    setIntegrationBusy(true);
    setIntegrationError("");
    try {
      if (integrationTab === "tools") {
        const r = await agentToolsApi.list();
        setAgentTools(r.tools);
        return;
      }
      const b = getBackend(defaultBackendId());
      await b.scanIntegrations(integrationTab);
      setIntegrations(await b.listIntegrations());
    } catch (e) {
      setIntegrationError((e as Error).message);
    } finally {
      setIntegrationBusy(false);
    }
  };

  const toggleIntegration = async (item: AgentIntegration) => {
    setIntegrationError("");
    try {
      await getBackend(defaultBackendId()).setIntegrationEnabled(item.kind, item.id, !item.enabled);
      setIntegrations((prev) => {
        const key = item.kind === "skill" ? "skills" : "mcps";
        return { ...prev, [key]: prev[key].map((x) => x.id === item.id ? { ...x, enabled: !item.enabled } : x) };
      });
    } catch (e) {
      setIntegrationError((e as Error).message);
    }
  };

  const insertMention = (item: AgentIntegration) => {
    const mention = `@${item.kind}:${item.name}`;
    setDraft((prev) => (prev ? `${prev.trimEnd()} ${mention} ` : `${mention} `));
    setShowIntegrations(false);
  };

  const handleFiles = async (files: File[]) => {
    const sid = active?.sessionId;
    if (!sid || !files.length || !active) return;
    const b = getBackend(active.backendId);
    setUploading(true);
    setPageError("");
    try {
      for (const file of files.slice(0, 20)) {
        const att = await b.uploadAttachment(sid, file);
        if (att.isImage) {
          att.preview = await new Promise<string>((resolve) => {
            const reader = new FileReader();
            reader.onload = () => resolve(String(reader.result ?? ""));
            reader.onerror = () => resolve("");
            reader.readAsDataURL(file);
          });
        }
        setAttachments((prev) => [...prev, att].slice(0, 20));
      }
    } catch (e) {
      setPageError(`上传失败：${(e as Error).message}`);
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  const removeAttachment = (index: number) =>
    setAttachments((prev) => prev.filter((_, i) => i !== index));

  const createAgent = async () => {
    const tpl = templates.find((t) => t.id === formPreset);
    const preset = PRESETS.find((p) => p.id === formPreset) ?? PRESETS[0];
    const source = tpl
      ? { id: tpl.id, label: tpl.name, prompt: tpl.system_prompt, model: tpl.model }
      : { id: preset.id, label: preset.label, prompt: preset.prompt, model: "" };
    const spec = {
      projectId: `agent-${source.id.replace(/[^A-Za-z0-9_-]/g, "")}-${shortId()}`,
      systemPrompt: formPrompt.trim() || source.prompt,
      model: formModel || source.model || undefined,
    };
    setCreating(true);
    setPageError("");
    try {
      const b = getBackend(defaultBackendId());
      const handle = await b.createSession(spec);
      const id = `a-${Date.now()}-${shortId()}`;
      setAgents((prev) => [...prev, {
        id,
        name: formName.trim() || source.label,
        presetId: source.id,
        systemPrompt: spec.systemPrompt,
        backendId: b.id,
        projectId: spec.projectId,
        sessionId: handle.sessionId,
        seq: handle.seq,
        model: spec.model,
        messages: toUiMessages(handle.messages),
        events: [],
        busy: false,
        status: "就绪",
      }]);
      setActiveId(id);
      reconnect();
      setShowCreate(false);
      setFormName("");
    } catch (e) {
      setPageError(`创建失败：${(e as Error).message}`);
    } finally {
      setCreating(false);
    }
  };

  const send = async () => {
    const text = draft.trim();
    if ((!text && attachments.length === 0) || !active || active.busy) return;
    const aid = active.id;
    let sid = active.sessionId;
    // 恢复后会话可能失效（sessionId 为空），发送前用同一 projectId 静默重建
    if (!sid) {
      try {
        const b = getBackend(active.backendId);
        const handle = await b.createSession({
          projectId: active.projectId,
          systemPrompt: active.systemPrompt,
          model: active.model || undefined,
        });
        sid = handle.sessionId;
        patchAgent(aid, { sessionId: handle.sessionId, seq: handle.seq, status: "已重连" });
        reconnect();
      } catch (e) {
        patchAgent(aid, { status: `重建会话失败：${(e as Error).message}` });
        return;
      }
    }
    const sent = attachments;
    const message = text || "请查看附件";
    patchAgent(aid, (a) => ({
      messages: [...a.messages, {
        kind: "user", text: message,
        attachments: sent.length ? sent : undefined,
      }],
      busy: true, status: "运行中", runStartedAt: Date.now(),
    }));
    setDraft("");
    setAttachments([]);
    try {
      await getBackend(active.backendId).prompt(sid, message, {
        attachments: sent.filter((a) => !a.isImage).map((a) => a.path),
        images: sent.filter((a) => a.isImage).map((a) => a.path),
      });
    } catch (e) {
      patchAgent(aid, { busy: false, status: `发送失败：${(e as Error).message}`, runStartedAt: undefined });
    }
  };

  const runAction = async (action: "new" | "clear" | "abort") => {
    if (!active?.sessionId || !backend) return;
    const aid = active.id;
    try {
      if (action === "new") {
        const h = await backend.newSession(active.sessionId, active.systemPrompt);
        patchAgent(aid, { sessionId: h.sessionId, seq: h.seq, messages: toUiMessages(h.messages), events: [], busy: false, status: "就绪" });
      } else if (action === "clear") {
        const h = await backend.clearSession(active.sessionId);
        patchAgent(aid, { sessionId: h.sessionId, seq: h.seq, messages: toUiMessages(h.messages), events: [], busy: false, status: "就绪" });
      } else {
        await backend.abort(active.sessionId);
        patchAgent(aid, { busy: false, status: "已停止", runStartedAt: undefined });
      }
      if (action !== "abort") reconnect();
    } catch (e) {
      patchAgent(aid, { status: `操作失败：${(e as Error).message}` });
    }
  };

  // 模型在建会话时由 Pi 读取，切换模型必须重建会话；历史消息不带过去，与「新建对话」一致
  const switchModel = async (modelId: string) => {
    if (!active || !backend || active.busy) return;
    if ((active.model ?? "") === modelId) return;
    const aid = active.id;
    const oldSession = active.sessionId;
    patchAgent(aid, { model: modelId || undefined, status: "正在切换模型…" });
    try {
      const handle = await backend.createSession({
        projectId: active.projectId,
        systemPrompt: active.systemPrompt,
        model: modelId || undefined,
      });
      if (oldSession) void backend.closeSession(oldSession).catch(() => {});
      patchAgent(aid, {
        sessionId: handle.sessionId,
        seq: handle.seq,
        messages: toUiMessages(handle.messages),
        events: [],
        busy: false,
        status: "就绪",
      });
      reconnect();
    } catch (e) {
      patchAgent(aid, { model: active.model, status: `切换模型失败：${(e as Error).message}` });
    }
  };

  const removeAgent = async (id: string) => {
    const a = agents.find((x) => x.id === id);
    if (a?.sessionId) void getBackend(a.backendId).closeSession(a.sessionId).catch(() => {});
    setAgents((prev) => prev.filter((x) => x.id !== id));
    if (activeId === id) setActiveId(null);
  };

  return (
    <div className="h-full flex flex-col gap-3 p-3 overflow-hidden">
      <header className="flex items-center gap-3 shrink-0">
        <div className="w-9 h-9 rounded-xl bg-ai/12 text-ai flex items-center justify-center">
          <Bot className="w-5 h-5" />
        </div>
        <div className="min-w-0">
          <h1 className="text-base font-semibold leading-tight">智能体</h1>
          <p className="text-xs text-muted-foreground truncate">
            标准化 AG-UI 对话 · 当前后端：{backends.map((b) => b.label).join(" / ")}
            {backends[0]?.info ? `（契约探测${backends[0].info.healthy ? "通过" : "异常"}）` : "（调试接入）"}
          </p>
        </div>
        <div className="ml-auto flex items-center gap-2 text-xs">
          <span className={cn("inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 border",
            runtime?.available ? "border-success/30 text-success bg-success/8" : "border-warning/30 text-warning bg-warning/8")}>
            <Radio className="w-3 h-3" />
            {runtime ? `运行时 ${runtime.status}` : "检测运行时…"}
          </span>
          <Button variant="outline" size="xs" onClick={() => void refreshRuntime()}>
            <RefreshCw className="w-3.5 h-3.5" /> 诊断
          </Button>
          <Button variant={debugOpen ? "default" : "outline"} size="xs" onClick={() => setDebugOpen((v) => !v)}>
            <Bug className="w-3.5 h-3.5" /> 事件调试
          </Button>
        </div>
      </header>

      {pageError && (
        <div className="shrink-0 rounded-lg border border-destructive/30 bg-destructive/8 px-3 py-2 text-xs text-destructive">{pageError}</div>
      )}

      <div className="flex-1 min-h-0 flex gap-3">
        {/* 左：智能体列表 */}
        <aside className="w-60 shrink-0 rounded-xl border bg-background/60 flex flex-col overflow-hidden">
          <div className="p-2.5 border-b flex items-center justify-between">
            <span className="text-xs font-semibold">智能体 ({agents.length})</span>
            <div className="flex items-center gap-1">
              <Button size="icon-xs" variant="ghost" onClick={() => { setTemplateDraft(null); setTemplateLibOpen(true); }} title="智能体模板库">
                <Bookmark className="w-3.5 h-3.5" />
              </Button>
              <Button size="icon-xs" variant="outline" onClick={() => setShowCreate((v) => !v)} title="新建智能体">
                {showCreate ? <X className="w-3.5 h-3.5" /> : <Plus className="w-3.5 h-3.5" />}
              </Button>
            </div>
          </div>

          {showCreate && (
            <div className="p-2.5 border-b space-y-2 bg-muted/20 overflow-y-auto">
              <input
                value={formName}
                onChange={(e) => setFormName(e.target.value)}
                placeholder="名称（可选）"
                className="w-full h-8 rounded-md border border-input bg-background px-2 text-xs outline-none focus-visible:ring-2 focus-visible:ring-ring"
              />
              <div className="flex items-center gap-1">
                <select
                  value={formPreset}
                  onChange={(e) => {
                    const t = templates.find((x) => x.id === e.target.value);
                    const p = PRESETS.find((x) => x.id === e.target.value) ?? PRESETS[0];
                    setFormPreset(e.target.value);
                    setFormPrompt(t?.system_prompt ?? p.prompt);
                    setFormModel(t?.model ?? "");
                  }}
                  className="h-8 min-w-0 flex-1 rounded-md border border-input bg-background px-2 text-xs outline-none focus-visible:ring-2 focus-visible:ring-ring"
                >
                  {templates.length > 0 ? (
                    [...new Set(templates.map((t) => t.category))].map((cat) => (
                      <optgroup key={cat} label={cat}>
                        {templates.filter((t) => t.category === cat).map((t) => (
                          <option key={t.id} value={t.id}>{t.name}</option>
                        ))}
                      </optgroup>
                    ))
                  ) : (
                    PRESETS.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)
                  )}
                </select>
                <Button size="icon-xs" variant="outline" onClick={() => { setTemplateDraft(null); setTemplateLibOpen(true); }} title="打开模板库">
                  <Library className="w-3.5 h-3.5" />
                </Button>
              </div>
              <div className="space-y-1">
                <div className="flex items-center justify-between">
                  <span className="text-[10px] text-muted-foreground">模型</span>
                  <span className="text-[10px] text-muted-foreground">{models.length} 个可选</span>
                </div>
                <div className="relative">
                  <ModelSelectPopup
                    open={formModelOpen}
                    onClose={() => setFormModelOpen(false)}
                    value={formModel}
                    disabled={creating}
                    onSelect={setFormModel}
                  />
                  <Button variant="outline" size="xs" className="w-full justify-start" disabled={creating}
                    onClick={() => setFormModelOpen((v) => !v)}>
                    <Cpu className="w-3 h-3" />
                    <span className="truncate">{formModel || "默认模型"}</span>
                    <ChevronDown className="ml-auto w-3 h-3 shrink-0 opacity-60" />
                  </Button>
                </div>
                {modelsError && (
                  <div className="text-[10px] text-destructive leading-snug break-words">模型目录不可用：{modelsError}</div>
                )}
              </div>
              <Textarea
                value={formPrompt}
                onChange={(e) => setFormPrompt(e.target.value)}
                placeholder="System Prompt"
                className="min-h-[92px] text-xs"
              />
              <Button size="xs" className="w-full" disabled={creating} onClick={() => void createAgent()}>
                {creating ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Plus className="w-3.5 h-3.5" />}
                创建并连接
              </Button>
            </div>
          )}

          <div className="flex-1 overflow-y-auto p-2 space-y-1.5">
            {agents.length === 0 && (
              <div className="text-xs text-muted-foreground text-center py-8 leading-relaxed">
                还没有智能体<br />点击右上角 + 新建
              </div>
            )}
            {agents.map((a) => (
              <div
                key={a.id}
                onClick={() => setActiveId(a.id)}
                className={cn("group rounded-lg border px-2.5 py-2 cursor-pointer transition-colors",
                  a.id === activeId ? "border-primary/50 bg-primary/8" : "hover:bg-accent/40")}
              >
                <div className="flex items-center gap-2">
                  <Bot className="w-3.5 h-3.5 shrink-0 text-ai" />
                  <span className="text-xs font-medium truncate flex-1">{a.name}</span>
                  <button
                    onClick={(e) => { e.stopPropagation(); void removeAgent(a.id); }}
                    className="opacity-0 group-hover:opacity-100 text-muted-foreground hover:text-destructive"
                    title="删除"
                  ><Trash2 className="w-3 h-3" /></button>
                </div>
                <div className="mt-1 flex items-center gap-1.5 text-[10px] text-muted-foreground">
                  {a.busy && <Loader2 className="w-2.5 h-2.5 animate-spin" />}
                  <span className="truncate">{a.status}</span>
                  <span className="ml-auto shrink-0 max-w-[72px] truncate opacity-70" title={a.model || "默认模型"}>
                    {a.model ? a.model.split("/").pop() : "默认"}
                  </span>
                </div>
              </div>
            ))}
          </div>
        </aside>

        {/* 中：标准化对话 */}
        <main className="flex-1 min-w-0 rounded-xl border bg-background/60 flex flex-col overflow-hidden">
          {!active ? (
            <div className="flex-1 flex flex-col items-center justify-center gap-3 text-muted-foreground">
              <Bot className="w-10 h-10 opacity-40" />
              <p className="text-sm">新建一个智能体，开始标准化 AG-UI 对话</p>
              <Button variant="outline" size="sm" onClick={() => setShowCreate(true)}>
                <Plus className="w-4 h-4" /> 新建智能体
              </Button>
            </div>
          ) : (
            <>
              <div className="shrink-0 px-3 py-2 border-b flex items-center gap-2 flex-wrap">
                <span className="text-sm font-semibold">{active.name}</span>
                <span className="text-[10px] rounded px-1.5 py-0.5 border bg-muted/40 text-muted-foreground">{backend?.label}</span>
                <span className="text-[10px] rounded px-1.5 py-0.5 border bg-muted/40 text-muted-foreground max-w-[240px] truncate" title={active.model || "跟随 config.yaml 的 pi.model"}>
                  {active.model ? (models.find((m) => m.id === active.model)?.name || active.model) : "默认模型"}
                </span>
                <span className={cn("text-[10px] rounded px-1.5 py-0.5 border",
                  active.busy ? "border-info/30 text-info bg-info/8" : "border-success/30 text-success bg-success/8")}>
                  {active.status}
                </span>
                <div className="ml-auto flex items-center gap-1">
                  <Button variant="ghost" size="icon-xs" title="存为模板" onClick={() => {
                    setTemplateDraft({
                      name: active.name,
                      description: `由「${active.name}」保存`,
                      system_prompt: active.systemPrompt,
                      model: active.model ?? "",
                      suggestions: [],
                      category: "通用",
                      icon: "Bot",
                    });
                    setTemplateLibOpen(true);
                  }}><Bookmark className="w-3.5 h-3.5" /></Button>
                  <Button variant="ghost" size="icon-xs" title="新建对话" onClick={() => void runAction("new")}><MessageSquarePlus className="w-3.5 h-3.5" /></Button>
                  <Button variant="ghost" size="icon-xs" title="清空" onClick={() => void runAction("clear")}><RefreshCw className="w-3.5 h-3.5" /></Button>
                  <Button variant="ghost" size="icon-xs" title="停止" onClick={() => void runAction("abort")}><Square className="w-3.5 h-3.5" /></Button>
                  <Button variant="ghost" size="icon-xs" title="重连事件流" onClick={reconnect}><Radio className="w-3.5 h-3.5" /></Button>
                </div>
              </div>

              <div ref={scrollRef} className="flex-1 overflow-y-auto px-4 py-3 space-y-3">
                {active.messages.length === 0 && (
                  <div className="text-xs text-muted-foreground text-center py-10">发送消息开始对话</div>
                )}
                {active.messages.map((m, i) => {
                  if (m.kind === "user") return (
                    <div key={i} className="flex justify-end">
                      <div className="max-w-[80%] rounded-xl rounded-br-sm bg-primary text-primary-foreground px-3 py-2 text-sm whitespace-pre-wrap break-words">
                        {m.text}
                        {!!m.attachments?.length && (
                          <div className="mt-2 flex flex-wrap gap-1.5 justify-end">
                            {m.attachments.map((a, j) => a.preview ? (
                              <img key={j} src={a.preview} alt={a.name} className="w-16 h-16 object-cover rounded-md border border-primary-foreground/20" />
                            ) : (
                              <span key={j} className="inline-flex items-center gap-1 rounded-md bg-primary-foreground/15 px-2 py-1 text-[11px]">
                                <FileText className="w-3 h-3" />{a.name}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    </div>
                  );
                  if (m.kind === "text") return (
                    <div key={i} className="flex justify-start">
                      <div className="max-w-[88%] rounded-xl rounded-bl-sm border bg-muted/30 px-3 py-2 text-sm markdown-body break-words"
                        dangerouslySetInnerHTML={{ __html: renderMarkdown(m.text) }} />
                    </div>
                  );
                  if (m.kind === "thinking") return (
                    <div key={i} className="flex justify-start">
                      <div className="max-w-[88%] rounded-lg border border-dashed px-3 py-2 text-xs text-muted-foreground whitespace-pre-wrap break-words">
                        <div className="mb-1 opacity-70">思考过程</div>{m.text}
                      </div>
                    </div>
                  );
                  return (
                    <div key={i} className="flex justify-start">
                      <div className="max-w-[88%] rounded-lg border border-info/30 bg-info/5 px-3 py-2 text-xs space-y-1 break-words">
                        <div className="flex items-center gap-1.5 font-medium"><Wrench className="w-3 h-3" /> {m.name}</div>
                        {m.args && <pre className="text-[10px] opacity-70 whitespace-pre-wrap max-h-20 overflow-y-auto">{m.args}</pre>}
                        {m.result && <pre className="text-[10px] whitespace-pre-wrap max-h-24 overflow-y-auto border-t pt-1">{m.result}</pre>}
                      </div>
                    </div>
                  );
                })}
              </div>

              <div className="shrink-0 border-t p-2.5 space-y-2">
                {attachments.length > 0 && (
                  <div className="flex flex-wrap gap-1.5">
                    {attachments.map((a, i) => (
                      <div key={i} className="flex items-center gap-1.5 rounded-lg border bg-muted/30 px-2 py-1 text-[11px]">
                        {a.preview
                          ? <img src={a.preview} alt={a.name} className="w-8 h-8 object-cover rounded" />
                          : <FileText className="w-3.5 h-3.5 text-muted-foreground" />}
                        <span className="max-w-[130px] truncate">{a.name}</span>
                        <button onClick={() => removeAttachment(i)} className="text-muted-foreground hover:text-destructive" title="移除">
                          <X className="w-3 h-3" />
                        </button>
                      </div>
                    ))}
                  </div>
                )}

                {showIntegrations && (
                  <div className="rounded-lg border bg-muted/20 p-2.5 space-y-2">
                    <div className="flex items-center gap-2">
                      <div className="flex rounded-md border bg-background p-0.5">
                        {(["skill", "mcp", "tools"] as const).map((k) => (
                          <button key={k} onClick={() => setIntegrationTab(k)}
                            className={cn("px-2.5 py-1 rounded text-[11px] transition-colors",
                              integrationTab === k ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground")}>
                            {k === "skill" ? "Skill" : k === "mcp" ? "MCP" : "工具"}
                          </button>
                        ))}
                      </div>
                      <Button variant="ghost" size="xs" disabled={integrationBusy} onClick={() => void scanIntegrations()}>
                        <RefreshCw className={cn("w-3 h-3", integrationBusy && "animate-spin")} /> {integrationTab === "tools" ? "刷新" : "扫描本机"}
                      </Button>
                      <span className="text-[10px] text-muted-foreground">{integrationTab === "tools" ? agentTools.length : integrationList.length} 项</span>
                      <button className="ml-auto text-muted-foreground hover:text-foreground" onClick={() => setShowIntegrations(false)}>
                        <X className="w-3.5 h-3.5" />
                      </button>
                    </div>
                    <p className="text-[10px] text-muted-foreground leading-relaxed">
                      {integrationTab === "tools"
                        ? <>统一 invoke 网关的 <code>vlf.*</code> 原生工具；写/高危工具需演练与一次性确认令牌，调用只记元数据审计。</>
                        : <>点「插入」把 <code>@skill:名称</code> / <code>@mcp:名称</code> 写进消息，后端会内联注入其配置正文。开关是全局授权标记，会话实际调用仍依赖 @ 提及。</>}
                    </p>
                    {integrationError && <div className="text-[10px] text-destructive">{integrationError}</div>}
                    {integrationTab === "tools" ? (
                      <div className="max-h-44 overflow-y-auto space-y-1">
                        {agentTools.length === 0 && (
                          <div className="text-xs text-muted-foreground py-5 text-center">工具清单不可用（后端未升级或 /api/agent/tools 返回 404）</div>
                        )}
                        {agentTools.map((tool) => (
                          <div key={tool.name} className="flex items-center gap-2 rounded-md border bg-background/60 px-2 py-1.5 text-xs">
                            <div className="min-w-0 flex-1">
                              <div className="truncate font-medium font-mono">{tool.name}</div>
                              <div className="truncate text-[10px] text-muted-foreground">{tool.description}</div>
                            </div>
                            <span className={cn("shrink-0 rounded px-1.5 py-0.5 text-[10px] border",
                              tool.risk === "read" ? "border-success/30 text-success bg-success/8"
                                : tool.risk === "write" ? "border-warning/30 text-warning"
                                  : "border-destructive/30 text-destructive")}>
                              {tool.risk === "read" ? "只读" : tool.risk === "write" ? "写入" : "高危"}
                            </span>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <div className="max-h-44 overflow-y-auto space-y-1">
                        {integrationList.length === 0 && (
                          <div className="text-xs text-muted-foreground py-5 text-center">未发现条目，点击「扫描本机」重试</div>
                        )}
                        {integrationList.map((item) => {
                          const safe = /^[A-Za-z0-9_\-\u4e00-\u9fff.]+$/.test(item.name);
                          return (
                            <div key={item.id} className="flex items-center gap-2 rounded-md border bg-background/60 px-2 py-1.5 text-xs">
                              <div className="min-w-0 flex-1">
                                <div className="truncate font-medium">{item.name}</div>
                                <div className="truncate text-[10px] text-muted-foreground">{item.path}</div>
                              </div>
                              <button onClick={() => void toggleIntegration(item)}
                                title={item.enabled ? "全局已启用，点击停用" : "全局已停用，点击启用"}
                                className={cn("shrink-0 rounded px-1.5 py-0.5 text-[10px] border",
                                  item.enabled ? "border-success/30 text-success bg-success/8" : "text-muted-foreground")}>
                                {item.enabled ? "已启用" : "停用"}
                              </button>
                              <Button size="xs" variant="outline" disabled={!safe}
                                title={safe ? "插入到当前消息" : "名称含特殊字符，后端 @ 提及无法匹配"}
                                onClick={() => insertMention(item)}>
                                <Check className="w-3 h-3" /> 插入
                              </Button>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                )}

                <div className="flex gap-2">
                  <div className="flex-1 min-w-0 space-y-1.5">
                    <Textarea
                      value={draft}
                      onChange={(e) => setDraft(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); void send(); }
                      }}
                      onPaste={(e) => {
                        const files = Array.from(e.clipboardData.files || []).filter((f) => f.type.startsWith("image/"));
                        if (files.length) { e.preventDefault(); void handleFiles(files); }
                      }}
                      placeholder={active.busy ? "智能体执行中…" : "输入消息 / 粘贴图片（Enter 发送，Shift+Enter 换行，@ 可引用 Skill/MCP）"}
                      className="min-h-[62px] resize-none text-sm"
                      disabled={active.busy}
                    />
                    <div className="flex items-center gap-1">
                      <Button variant="ghost" size="icon-xs" title="添加文件" disabled={uploading || active.busy}
                        onClick={() => fileInputRef.current?.click()}><Paperclip className="w-3.5 h-3.5" /></Button>
                      <Button variant="ghost" size="icon-xs" title="添加图片（走模型视觉通道）" disabled={uploading || active.busy}
                        onClick={() => imageInputRef.current?.click()}><ImageIcon className="w-3.5 h-3.5" /></Button>
                      <Button variant={showIntegrations ? "default" : "ghost"} size="xs" onClick={openIntegrations}>
                        <Puzzle className="w-3.5 h-3.5" /> 技能 / MCP
                      </Button>
                      <div className="relative">
                        <Button variant={modelOpen ? "default" : "ghost"} size="xs" disabled={active.busy}
                          title={active.model || "默认模型"} onClick={() => setModelOpen((v) => !v)}>
                          <Cpu className="w-3.5 h-3.5" />
                          <span className="max-w-[150px] truncate">
                            {active.model ? active.model.split("/").pop() : "默认模型"}
                          </span>
                          <ChevronDown className="w-3 h-3 shrink-0 opacity-60" />
                        </Button>
                        <ModelSelectPopup
                          open={modelOpen}
                          onClose={() => setModelOpen(false)}
                          value={active.model ?? ""}
                          disabled={active.busy}
                          onSelect={(modelId) => void switchModel(modelId)}
                        />
                      </div>
                      {uploading && <span className="text-[10px] text-muted-foreground flex items-center gap-1"><Loader2 className="w-3 h-3 animate-spin" /> 上传中…</span>}
                    </div>
                  </div>
                  <Button size="sm" className="h-[62px] w-11 shrink-0"
                    disabled={active.busy || uploading || (!draft.trim() && attachments.length === 0)}
                    onClick={() => void send()}>
                    {active.busy ? <Loader2 className="w-4 h-4 animate-spin" /> : <Send className="w-4 h-4" />}
                  </Button>
                </div>
                <input ref={fileInputRef} type="file" multiple className="hidden"
                  onChange={(e) => void handleFiles(Array.from(e.target.files || []))} />
                <input ref={imageInputRef} type="file" multiple accept="image/*" className="hidden"
                  onChange={(e) => void handleFiles(Array.from(e.target.files || []))} />
              </div>
            </>
          )}
        </main>

        {/* 右：AG-UI 事件调试面板 */}
        {debugOpen && (
          <aside className="w-72 shrink-0 rounded-xl border bg-background/60 flex flex-col overflow-hidden">
            <button
              onClick={() => setEventsExpanded((v) => !v)}
              className="shrink-0 px-3 py-2 border-b flex items-center gap-2 text-xs font-semibold hover:bg-accent/30"
            >
              <Bug className="w-3.5 h-3.5 text-ai" />
              AG-UI 事件流
              <span className="ml-auto text-muted-foreground">{active?.events.length ?? 0}</span>
              {eventsExpanded ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
            </button>
            {eventsExpanded && (
              <div className="flex-1 overflow-y-auto p-2 space-y-0.5 font-mono text-[10px]">
                {!active?.events.length && <div className="text-muted-foreground py-6 text-center">暂无事件</div>}
                {active?.events.map((e, i) => (
                  <div key={i} className="flex gap-1.5 border-b border-border/30 py-1">
                    <span className="text-muted-foreground shrink-0">{new Date(e.t).toLocaleTimeString("zh-CN", { hour12: false })}</span>
                    <span className="text-info truncate">{e.type}</span>
                    {e.detail && <span className="text-muted-foreground truncate">{e.detail}</span>}
                  </div>
                ))}
              </div>
            )}
            <div className="shrink-0 border-t p-2.5 text-[10px] space-y-1 text-muted-foreground">
              <div>后端：{backend?.label ?? agentBackends[0].label}</div>
              <div>运行时：{runtime?.status ?? "—"}{runtime?.sessionCount != null ? ` · 会话 ${runtime.sessionCount}` : ""}</div>
              {runtime?.message && <div className="break-words text-warning">{runtime.message}</div>}
              {active?.sessionId && <div className="break-all">会话：{active.sessionId}</div>}
            </div>
          </aside>
        )}
      </div>
      <AgentTemplateLibrary
        open={templateLibOpen}
        onClose={() => { setTemplateLibOpen(false); setTemplateDraft(null); }}
        presetDraft={templateDraft}
        onChanged={() => { void piRpcApi.listTemplates().then(setTemplates).catch(() => undefined); }}
        onUse={(tpl) => {
          setFormPreset(tpl.id);
          setFormName(tpl.name);
          setFormPrompt(tpl.system_prompt);
          setFormModel(tpl.model);
          setTemplateLibOpen(false);
          setTemplateDraft(null);
          setShowCreate(true);
        }}
      />
    </div>
  );
}
