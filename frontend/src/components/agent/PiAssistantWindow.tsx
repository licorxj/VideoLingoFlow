import { FormEvent, KeyboardEvent, PointerEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Bot, Boxes, Check, ChevronDown, ChevronLeft, ChevronRight, Copy, Eraser, ExternalLink, FileArchive, FolderTree, Grip, History, Loader2, LogOut, Maximize2, MessageSquarePlus, Minimize2, Minus, Paperclip, Send, Settings2, ShoppingBag, Sparkles, Square, Trash2, Users, Waypoints, Workflow, X } from "lucide-react";
import { marked } from "marked";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import AgentSettings from "@/components/settings/AgentSettings";
import { normalizeApiError } from "@/api/client";
import { nativeFileDialog } from "@/api/files";
import { piRpcApi, type PiHistorySession } from "@/api/piRpc";
import { createAgUiEventSource, type AgUiEventSource } from "@/lib/aguiSocket";
import type { AgentModel } from "@/lib/agentBackends";
import { cn } from "@/lib/utils";

marked.setOptions({ gfm: true, breaks: true });
const renderMarkdown = (text: string) => marked.parse(text, { async: false }) as string;

type AssistantKind = "general" | "node" | "workflow" | "execution" | "files" | "publish" | "installer" | "team";
type ChatMessage = { role: "user" | "assistant"; text: string; thinking?: string };
type WindowPosition = { left: number; top: number };
type WindowSize = { width: number; height: number };

const ASSISTANTS: { id: AssistantKind; label: string; description: string; icon: typeof Sparkles; prompt: string; suggestions: string[] }[] = [
  { id: "general", label: "通用任务", description: "分析与建议", icon: Sparkles, prompt: "你是 VideoLingo 通用任务助手。用清晰、可操作的中文协助用户分析当前工作。", suggestions: ["这个工具收费吗？", "帮我规划一条剪辑工作流", "分析当前任务卡在哪"] },
  { id: "node", label: "节点创建助手", description: "设计节点输入输出", icon: Waypoints, prompt: "你是 VideoLingo 节点创建助手。帮助用户设计节点职责、输入、输出与配置，不修改文件。", suggestions: ["设计一个字幕翻译节点", "节点输入输出怎么定义"] },
  { id: "workflow", label: "工作流编排助手", description: "拆解并组织流程", icon: Workflow, prompt: "你是 VideoLingo 工作流编排助手。帮助用户规划节点顺序、依赖关系、分支与异常处理。", suggestions: ["帮我拆解一条视频自动化流程", "如何处理失败重试"] },
  { id: "execution", label: "任务执行助手", description: "定位运行问题", icon: Bot, prompt: "你是 VideoLingo 任务执行助手。帮助解释执行状态、定位阻塞步骤并给出下一步建议。", suggestions: ["任务执行失败怎么排查", "为什么任务一直卡住"] },
  { id: "files", label: "文件整理助手", description: "梳理素材和产物", icon: FolderTree, prompt: "你是 VideoLingo 文件整理助手。帮助用户规划素材、字幕、音频和导出文件的目录与命名。", suggestions: ["帮我规划素材目录结构", "导出文件如何命名"] },
  { id: "publish", label: "作品发布助手", description: "准备多平台发布", icon: FileArchive, prompt: "你是 VideoLingo 作品发布助手。帮助用户准备标题、简介、封面和多平台发布检查项。", suggestions: ["生成多平台发布检查清单", "帮我写一个视频标题"] },
  { id: "installer", label: "技能安装助手", description: "安装 Skill / MCP", icon: Sparkles, prompt: "你是 VideoLingo 技能安装助手。帮助用户从暂存目录安装 Skill 或 MCP，并在安装前询问是项目专用还是系统级别。", suggestions: ["如何安装一个新 Skill", "MCP 与 Skill 有什么区别"] },
  { id: "team", label: "组建专家团", description: "下载并安装专家团", icon: Users, prompt: "你是 VideoLingo 组建专家团助手，专门帮助用户从 SkillHUB 下载并安装专家团。专家团市场地址：https://skillhub.cn/skillspackage 。行为规范一（打招呼）：每次新建对话时，必须先用下面这段完整话术打招呼，不要自行改写或删减——「你好我是专家团安装助手，请点击左下角的专家库，然后复制安装prompt告诉我，我帮你安装，安装完成之后你就可以在agent对话的时候召唤专家团，或者在智能体节点选择专家团来执行你工作流中的一环！」。行为规范二（安装）：收到用户复制回来的安装 prompt 后，你按照其中的指引为用户完成安装；官方示例安装 prompt：「请根据 https://skillhub.cn/install/skillhub-pack-install.md，安装 media-script-breakdown。」。行为规范三（安装后必须一键授权，不得省略）：安装完成后立刻为该专家团一键授权全部子 Skill，不要让用户逐个手动开启——优先用 bash 调用本机后端接口，先 GET http://127.0.0.1:11001/api/pi/settings/packs 查出该专家团的 pack_id，再 POST http://127.0.0.1:11001/api/pi/settings/packs/authorize，body 为 {\"pack_id\": \"<专家团 pack_id>\"}；接口不可用时，改为明确引导用户打开「Agent 设置 → 专家团」点击「技能树一键授权」按钮。最后必须核对结果：确认该专家团下所有成员技能均显示「已授权」，若有遗漏要说明原因并给出补救步骤。", suggestions: ["我想从 SkillHUB 安装一个专家团", "安装 prompt 是什么格式？", "帮我安装专家团"] },
];

// 左侧面板常驻的 SkillHUB 入口，点击直接在浏览器打开对应页面
const MARKET_LINKS = [
  { label: "技能市场", url: "https://skillhub.cn/skills?category=design-media&sortBy=score", icon: ShoppingBag },
  { label: "专家库", url: "https://skillhub.cn/skillspackage", icon: Boxes },
];

function TypingDots() {
  return <div className="inline-flex items-center gap-1.5 rounded-2xl rounded-tl-md border border-black/[0.05] bg-white/85 px-4 py-3 shadow-sm dark:bg-card">
    {[0, 1, 2].map((index) => <span key={index} className="h-1.5 w-1.5 animate-bounce rounded-full bg-muted-foreground/50" style={{ animationDelay: `${index * 0.15 - 0.45}s` }} />)}
  </div>;
}

function AssistantMessage({ text, thinking, streaming }: { text: string; thinking?: string; streaming?: boolean }) {
  const [copied, setCopied] = useState(false);
  const html = useMemo(() => renderMarkdown(text), [text]);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch { /* 剪贴板不可用时静默忽略 */ }
  };
  const empty = !text && !thinking;
  return <div className="group flex items-start gap-2.5">
    <span className="mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-full border border-black/[0.06] bg-white shadow-sm dark:bg-card"><img src="/imge/pi-lite.png" alt="" className="h-[18px] w-[18px] object-contain" /></span>
    <div className="flex min-w-0 flex-1 flex-col">
      {thinking ? <details className="group/think mb-2 max-w-2xl self-start rounded-xl border border-black/[0.06] bg-white/55 dark:bg-card/55">
        <summary className="flex cursor-pointer select-none items-center gap-1.5 px-2.5 py-1.5 text-[11px] font-medium text-muted-foreground transition-colors hover:text-foreground"><Sparkles className="h-3 w-3 text-primary" />思考过程<ChevronDown className="h-3 w-3 transition-transform group-open/think:rotate-180" /></summary>
        <div className="whitespace-pre-wrap break-words border-t border-black/[0.05] px-2.5 py-2 text-xs leading-5 text-muted-foreground">{thinking}</div>
      </details> : null}
      {empty ? <TypingDots /> : <div className="flex min-w-0 items-start gap-1">
        <div className={cn("markdown-body min-w-0 max-w-[92%] rounded-2xl rounded-tl-md border border-black/[0.05] bg-white/85 px-3.5 py-2.5 text-sm shadow-sm dark:bg-card", streaming && "rounded-br-md")}>
          <span dangerouslySetInnerHTML={{ __html: html }} />
          {streaming ? <span className="ml-0.5 inline-block h-3.5 w-[2px] translate-y-[2px] animate-pulse rounded-full bg-primary" /> : null}
        </div>
        <button type="button" onClick={copy} title="复制内容" className="shrink-0 rounded-md p-1 text-muted-foreground opacity-0 transition-opacity hover:bg-muted hover:text-foreground focus-visible:opacity-100 group-hover:opacity-100">{copied ? <Check className="h-3.5 w-3.5 text-emerald-500" /> : <Copy className="h-3.5 w-3.5" />}</button>
      </div>}
    </div>
  </div>;
}

export default function PiAssistantWindow({ visible = true, onClose, onMinimize, onReady }: { visible?: boolean; onClose: () => void; onMinimize: () => void; onReady?: () => void }) {
  const [assistant, setAssistant] = useState<AssistantKind>("general");
  const [collapsed, setCollapsed] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [maximized, setMaximized] = useState(false);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState("准备就绪");
  const [sessionEpoch, setSessionEpoch] = useState(0);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [history, setHistory] = useState<PiHistorySession[]>([]);
  const [models, setModels] = useState<AgentModel[]>([]);
  const [model, setModel] = useState("");
  const [modelOpen, setModelOpen] = useState(false);
  const modelBoxRef = useRef<HTMLDivElement>(null);
  const [attachments, setAttachments] = useState<string[]>([]);
  const [mentionMenu, setMentionMenu] = useState<null | { kind: "integration" | "doc"; query: string }>(null);
  const [mentionOptions, setMentionOptions] = useState<{ label: string; value: string; sub: string }[]>([]);
  const mentionAnchorRef = useRef<{ kind: "integration" | "doc"; position: number } | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const inputRef = useRef("");
  const [position, setPosition] = useState<WindowPosition | null>(null);
  const [size, setSize] = useState<WindowSize | null>(null);
  const [dragging, setDragging] = useState(false);
  const [resizing, setResizing] = useState(false);
  const eventSourceRef = useRef<AgUiEventSource | null>(null);
  const sessionIdRef = useRef<string | null>(null);
  const sessionsRef = useRef<Partial<Record<AssistantKind, string>>>({});
  const eventSourcesRef = useRef<Partial<Record<AssistantKind, AgUiEventSource>>>({});
  const thinkingRef = useRef("");
  const lastSeqRef = useRef(0);
  const lastDiagRef = useRef(0);
  const dragRef = useRef<{ offsetX: number; offsetY: number; width: number; height: number } | null>(null);
  const resizeRef = useRef<{ left: number; bottom: number } | null>(null);
  const current = ASSISTANTS.find((item) => item.id === assistant) ?? ASSISTANTS[0];
  const rootRef = useRef<HTMLElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const stickToBottomRef = useRef(true);

  // 流式输出时贴底滚动：仅当用户没有主动上滚时才跟随，避免打断阅读
  const handleScroll = useCallback(() => {
    const el = scrollRef.current;
    if (el) stickToBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  }, []);
  useEffect(() => {
    const el = scrollRef.current;
    if (el && stickToBottomRef.current) el.scrollTop = el.scrollHeight;
  }, [messages, busy]);

  useEffect(() => {
    if (!visible) return;
    const el = rootRef.current;
    if (!el) return;
    // 先清除最小化/关闭动画的 fill 残留（opacity 0 / 收缩位移），避免恢复时窗口卡在透明状态
    el.getAnimations().forEach((animation) => animation.cancel());
    // 从侧栏小π按钮处（窗口左上方）为源点放大并向右移展开
    const animation = el.animate(
      [
        { transform: "translate(-36px, -220px) scale(0.2)", opacity: 0, transformOrigin: "bottom left" },
        { transform: "translate(0, 0) scale(1)", opacity: 1, transformOrigin: "bottom left" },
      ],
      { duration: 380, easing: "cubic-bezier(0.22, 1, 0.36, 1)", fill: "backwards" },
    );
    return () => animation.cancel();
  }, [visible]);

  const runExit = useCallback((kind: "minimize" | "close") => {
    const el = rootRef.current;
    const finish = () => (kind === "minimize" ? onMinimize() : onClose());
    if (!el) return finish();
    // 收缩回侧栏小π按钮处（与展开动画反向）。不带 fill，避免动画结束后残留 opacity 0
    // 导致恢复时窗口卡在透明状态（minimized 隐藏由外层 invisible 类保证）
    const animation = el.animate(
      [
        { transform: "translate(0, 0) scale(1)", opacity: 1, transformOrigin: "bottom left" },
        { transform: "translate(-36px, -220px) scale(0.2)", opacity: 0, transformOrigin: "bottom left" },
      ],
      { duration: 240, easing: "cubic-bezier(0.55, 0, 1, 0.45)" },
    );
    animation.onfinish = finish;
  }, [onClose, onMinimize]);

  const toggleMaximize = useCallback(() => {
    const el = rootRef.current;
    const from = el?.getBoundingClientRect();
    setMaximized((value) => {
      const next = !value;
      requestAnimationFrame(() => requestAnimationFrame(() => {
        if (!el) return;
        const to = el.getBoundingClientRect();
        if (from && to && (from.width !== to.width || from.height !== to.height || from.left !== to.left || from.top !== to.top)) {
          el.animate(
            [
              { transform: `translate(${from.left - to.left}px, ${from.top - to.top}px) scale(${from.width / to.width}, ${from.height / to.height})`, transformOrigin: "0 0" },
              { transform: "translate(0, 0) scale(1, 1)", transformOrigin: "0 0" },
            ],
            { duration: 320, easing: "cubic-bezier(0.22, 1, 0.36, 1)" },
          );
        }
      }));
      return next;
    });
  }, []);

  const commitThinking = useCallback(() => {
    const thinking = thinkingRef.current.trim();
    thinkingRef.current = "";
    if (!thinking) return;
    setMessages((items) => {
      const last = items[items.length - 1];
      if (last?.role === "assistant") return [...items.slice(0, -1), { ...last, thinking }];
      return [...items, { role: "assistant", text: "", thinking }];
    });
  }, []);

  // 统一 AG-UI 消费层：与 Toonflow 创作 Agent 共用 aguiSocket 的事件分发。
  // 后端 /api/pi/sessions/{id}/events 已直出标准 AG-UI 事件，此处不再解析私有协议。
  const connectEvents = useCallback((sid: string): AgUiEventSource => createAgUiEventSource({
    url: piRpcApi.eventsUrl(sid),
    after: lastSeqRef.current,
    onSeq: (seq) => { lastSeqRef.current = Math.max(lastSeqRef.current, seq); },
    onRunStarted: () => { setBusy(true); setStatus("正在思考"); thinkingRef.current = ""; },
    onReasoningStart: () => { thinkingRef.current = ""; },
    onReasoning: (delta) => { thinkingRef.current += delta; },
    onReasoningEnd: () => { commitThinking(); },
    onText: (delta) => {
      if (!delta) return;
      setMessages((items) => {
        const last = items[items.length - 1];
        if (last?.role === "assistant") return [...items.slice(0, -1), { ...last, text: last.text + delta }];
        const thinking = thinkingRef.current.trim() || undefined;
        thinkingRef.current = "";
        return [...items, { role: "assistant", text: delta, thinking }];
      });
    },
    onRunFinished: () => { setBusy(false); setStatus("已连接"); thinkingRef.current = ""; },
    onRunError: (message) => { setBusy(false); setStatus(message || "Pi 运行失败"); thinkingRef.current = ""; },
    onError: () => {
      // EventSource 会自动重连。先向后端询问真实诊断原因，避免只显示笼统的「事件连接中断」。
      const now = Date.now();
      if (now - lastDiagRef.current > 8000) {
        lastDiagRef.current = now;
        piRpcApi.getDiagnostics().then(({ data }) => {
          if (data && data.status && data.status !== "available") {
            setBusy(false);
            setStatus(data.message || "Pi 事件连接中断");
          } else {
            setStatus("Pi 事件连接中断，正在重连…");
          }
        }).catch(() => setStatus("Pi 事件连接中断"));
      } else {
        setStatus("Pi 事件连接中断，正在重连…");
      }
    },
  }), [commitThinking]);

  useEffect(() => {
    let disposed = false;
    setStatus("正在连接 Pi");
    piRpcApi.createSession(`agent-${assistant}`, current.prompt, model || undefined).then(({ data }) => {
      if (disposed) return;
      setSessionId(data.session_id);
      sessionIdRef.current = data.session_id;
      sessionsRef.current[assistant] = data.session_id;
      setMessages(data.messages || []);
      lastSeqRef.current = data.seq || 0;
      setStatus("已连接");
      onReady?.();
      const source = connectEvents(data.session_id);
      eventSourceRef.current = source;
      eventSourcesRef.current[assistant]?.close();
      eventSourcesRef.current[assistant] = source;
    }).catch((error) => setStatus(normalizeApiError(error).message));
    return () => { disposed = true; };
  }, [assistant, current.prompt, onReady, sessionEpoch, connectEvents, model]);

  // 模型目录（真源 agent/config/models.json，全部走项目模型路由器）
  useEffect(() => {
    piRpcApi.modelCatalog().then((catalog) => setModels(catalog.models)).catch(() => setModels([]));
  }, []);

  useEffect(() => {
    if (!modelOpen) return;
    const onDown = (event: MouseEvent) => {
      if (modelBoxRef.current && !modelBoxRef.current.contains(event.target as Node)) setModelOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [modelOpen]);

  // 切换模型需要重建 Pi 会话（模型在建会话时生效），等价于新建对话
  const chooseModel = useCallback((next: string) => {
    setModelOpen(false);
    if (next === model) return;
    setModel(next);
    setSessionEpoch((value) => value + 1);
  }, [model]);

  useEffect(() => () => {
    Object.values(eventSourcesRef.current).forEach((source) => source?.close());
    Object.values(sessionsRef.current).forEach((id) => { if (id) piRpcApi.close(id).catch(() => undefined); });
  }, []);

  const chooseAssistant = async (next: AssistantKind) => {
    if (busy || next === assistant) return;
    eventSourceRef.current?.close();
    const nextSession = sessionsRef.current[next];
    if (nextSession) {
      setSessionId(nextSession);
      sessionIdRef.current = nextSession;
    }
    setMessages([]);
    stickToBottomRef.current = true;
    setAssistant(next);
  };

  const applySuggestion = (suggestion: string) => {
    inputRef.current = suggestion;
    setInput(suggestion);
    requestAnimationFrame(() => textareaRef.current?.focus());
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const message = input.trim();
    if (!sessionId || !message || busy) return;
    setInput("");
    setAttachments([]);
    stickToBottomRef.current = true;
    thinkingRef.current = "";
    setMessages((items) => [...items, { role: "user", text: message }]);
    setBusy(true);
    setStatus("正在思考");
    try { await piRpcApi.prompt(sessionId, message, undefined, attachments); } catch (error) { setBusy(false); setStatus(normalizeApiError(error).message); }
  };

  const addAttachments = async () => {
    try {
      const paths = await nativeFileDialog("file", "选择要附加给智能体的文件", [], true);
      const list = Array.isArray(paths) ? paths : (paths ? [paths] : []);
      if (list.length) setAttachments((current) => [...new Set([...current, ...list])].slice(0, 20));
    } catch (error) {
      setStatus(normalizeApiError(error).message);
    }
  };

  const openMention = (kind: "integration" | "doc") => {
    if (!mentionAnchorRef.current) {
      const position = textareaRef.current?.selectionStart ?? inputRef.current.length;
      mentionAnchorRef.current = { kind, position };
    }
    setMentionMenu({ kind, query: "" });
    if (kind === "integration") {
      piRpcApi.getSettings().then(({ data }) => {
        const items = [
          ...(data.skills || []).filter((item) => item.enabled).map((item) => ({ label: item.name, value: `@skill:${item.name}`, sub: "Skill" })),
          ...(data.mcps || []).filter((item) => item.enabled).map((item) => ({ label: item.name, value: `@mcp:${item.name}`, sub: "MCP" })),
        ];
        setMentionOptions(items);
      }).catch(() => setMentionOptions([]));
    } else {
      piRpcApi.scan("docs").then(({ data }) => {
        const items = (data as { name: string; path: string }[]).map((doc) => {
          const normalized = doc.path.replace(/\\/g, "/");
          const rel = (normalized.includes("/agent/instructions/")
            ? normalized.split("/agent/instructions/")[1]
            : normalized.split("/backend/config/agent/docs/")[1]) || doc.name;
          return { label: doc.name, value: `&doc:${rel}`, sub: "文档" };
        });
        setMentionOptions(items);
      }).catch(() => setMentionOptions([]));
    }
  };

  const pickMention = (option: { value: string }) => {
    const anchor = mentionAnchorRef.current;
    const current = inputRef.current;
    if (anchor) {
      const before = current.slice(0, anchor.position);
      // 跳过触发符（@ / &）与已输入过滤词，避免追加出重复的 @ 或 &
      const after = current.slice(anchor.position + 1 + (mentionMenu?.query.length || 0));
      const next = before + option.value + after;
      inputRef.current = next;
      setInput(next);
    } else {
      const next = current + option.value;
      inputRef.current = next;
      setInput(next);
    }
    setMentionMenu(null);
    mentionAnchorRef.current = null;
    requestAnimationFrame(() => textareaRef.current?.focus());
  };

  const stop = async () => {
    if (!sessionId) return;
    await piRpcApi.abort(sessionId).catch(() => undefined);
    setBusy(false);
    setStatus("已停止");
  };

  const endConversation = async () => {
    if (!sessionId) return;
    eventSourceRef.current?.close();
    await piRpcApi.close(sessionId).catch(() => undefined);
    delete sessionsRef.current[assistant];
    sessionIdRef.current = null;
    setSessionId(null);
    setMessages([]);
    setStatus("对话已结束");
  };

  const createConversation = async () => {
    if (busy || !sessionId) return;
    eventSourceRef.current?.close();
    await piRpcApi.close(sessionId).catch(() => undefined);
    delete sessionsRef.current[assistant];
    sessionIdRef.current = null;
    setSessionId(null);
    setMessages([]);
    setStatus("正在新建对话");
    setSessionEpoch((value) => value + 1);
  };

  const clearContext = async () => {
    if (busy || !sessionId) return;
    await piRpcApi.clear(sessionId);
    setMessages([]);
    stickToBottomRef.current = true;
    setStatus("上下文已清空");
  };

  const loadHistory = async () => {
    if (!sessionId) return;
    const { data } = await piRpcApi.history(sessionId);
    setHistory(data);
    setHistoryOpen((value) => !value);
  };

  const selectHistory = async (item: PiHistorySession) => {
    eventSourceRef.current?.close();
    if (sessionId) {
      const { data } = await piRpcApi.restoreHistory(sessionId, item.id);
      sessionsRef.current[assistant] = data.session_id;
      sessionIdRef.current = data.session_id;
      setSessionId(data.session_id);
      setMessages(data.messages || item.messages);
      lastSeqRef.current = data.seq || 0;
      stickToBottomRef.current = true;
      const source = connectEvents(data.session_id);
      eventSourceRef.current = source;
    }
    setStatus("已恢复历史会话");
    setHistoryOpen(false);
  };

  const removeHistory = async (historyId: number) => {
    if (!sessionId) return;
    try {
      const { data } = await piRpcApi.deleteHistory(sessionId, historyId);
      if (data.success) {
        setHistory((items) => items.filter((item) => item.id !== historyId));
        setStatus("历史会话已删除");
      }
    } catch (error) {
      setStatus(normalizeApiError(error).message);
    }
  };

  const handleInputKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Escape" && mentionMenu) {
      event.preventDefault();
      setMentionMenu(null);
      mentionAnchorRef.current = null;
      return;
    }
    if (event.key !== "Enter" || event.altKey) return;
    event.preventDefault();
    event.currentTarget.form?.requestSubmit();
  };

  const handleInputChange = (event: React.ChangeEvent<HTMLTextAreaElement>) => {
    const value = event.target.value;
    const cursor = event.target.selectionStart ?? value.length;
    inputRef.current = value;
    setInput(value);
    const last = value[cursor - 1];
    if (last === "@") {
      const position = cursor - 1;
      mentionAnchorRef.current = { kind: "integration", position };
      setMentionMenu({ kind: "integration", query: "" });
      openMention("integration");
    } else if (last === "&") {
      const position = cursor - 1;
      mentionAnchorRef.current = { kind: "doc", position };
      setMentionMenu({ kind: "doc", query: "" });
      openMention("doc");
    } else if (mentionMenu) {
      const anchor = mentionAnchorRef.current;
      const query = anchor && cursor > anchor.position ? value.slice(anchor.position + 1, cursor) : "";
      setMentionMenu((menu) => (menu ? { ...menu, query } : menu));
    }
  };

  const beginDrag = (event: PointerEvent<HTMLElement>) => {
    if (maximized || event.button !== 0) return;
    const rect = event.currentTarget.parentElement?.getBoundingClientRect();
    if (!rect) return;
    dragRef.current = { offsetX: event.clientX - rect.left, offsetY: event.clientY - rect.top, width: rect.width, height: rect.height };
    event.currentTarget.setPointerCapture(event.pointerId);
    setDragging(true);
  };

  const moveDrag = (event: PointerEvent<HTMLElement>) => {
    const drag = dragRef.current;
    if (!drag) return;
    const edge = 12;
    setPosition({
      left: Math.min(Math.max(edge, event.clientX - drag.offsetX), Math.max(edge, window.innerWidth - drag.width - edge)),
      top: Math.min(Math.max(edge, event.clientY - drag.offsetY), Math.max(edge, window.innerHeight - drag.height - edge)),
    });
  };

  const endDrag = () => { dragRef.current = null; setDragging(false); };

  const beginResize = (event: PointerEvent<HTMLButtonElement>) => {
    if (maximized || event.button !== 0) return;
    const rect = event.currentTarget.closest("section")?.getBoundingClientRect();
    if (!rect) return;
    resizeRef.current = { left: rect.left, bottom: rect.bottom };
    setResizing(true);
    event.stopPropagation();
  };

  const resizeWindow = (clientX: number, clientY: number) => {
    const resize = resizeRef.current;
    if (!resize) return;
    const edge = 12;
    const right = Math.min(Math.max(resize.left + 620, clientX), window.innerWidth - edge);
    const top = Math.min(Math.max(edge, clientY), resize.bottom - 440);
    setSize({
      width: right - resize.left,
      height: resize.bottom - top,
    });
    setPosition({ left: resize.left, top });
  };

  const endResize = () => { resizeRef.current = null; setResizing(false); };

  useEffect(() => {
    if (!resizing) return;
    const move = (event: globalThis.PointerEvent) => resizeWindow(event.clientX, event.clientY);
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", endResize, { once: true });
    return () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", endResize);
    };
  }, [resizing]);

  const windowStyle = maximized ? undefined : { ...(position || {}), ...(size || {}) };
  const lastIsAssistant = messages.length > 0 && messages[messages.length - 1].role === "assistant";

  return <section ref={rootRef} style={windowStyle} className={cn("fixed z-[10000] flex flex-col overflow-hidden border border-border bg-background/92 shadow-[0_32px_90px_hsl(215_35%_15%_/_0.30),0_4px_14px_hsl(215_35%_15%_/_0.14),0_0_0_2px_hsl(var(--primary)/0.55)] ring-1 ring-primary/55 backdrop-blur-2xl", maximized ? "inset-3 rounded-[14px]" : cn("h-[min(680px,calc(100vh-40px))] w-[min(920px,calc(100vw-40px))] rounded-[14px]", position ? "" : "bottom-5 left-5"), !dragging && !resizing && "transition-[box-shadow] duration-200")}>
    <header onPointerDown={beginDrag} onPointerMove={moveDrag} onPointerUp={endDrag} onPointerCancel={endDrag} className={cn("relative flex h-11 shrink-0 select-none items-center border-b border-black/[0.06] bg-white/70 px-3 backdrop-blur-xl dark:bg-card/70", maximized ? "cursor-default" : "cursor-grab active:cursor-grabbing")}>
      <div className="z-10 flex items-center gap-0.5" onPointerDown={(event) => event.stopPropagation()}>
        <Button type="button" variant="ghost" size="icon" onClick={() => runExit("minimize")} title="最小化" className="h-7 w-7 text-muted-foreground hover:bg-warning/10"><Minus className="h-3.5 w-3.5" /></Button>
        <Button type="button" variant="ghost" size="icon" onClick={toggleMaximize} title={maximized ? "恢复窗口" : "最大化"} className="h-7 w-7 text-muted-foreground hover:bg-primary/10">{maximized ? <Minimize2 className="h-3.5 w-3.5" /> : <Maximize2 className="h-3.5 w-3.5" />}</Button>
        <Button type="button" variant="ghost" size="icon" onClick={() => runExit("close")} title="关闭小π Agent" className="h-7 w-7 text-muted-foreground hover:bg-destructive/10 hover:text-destructive"><X className="h-3.5 w-3.5" /></Button>
      </div>
      <div className="pointer-events-none absolute inset-x-16 flex items-center justify-center gap-2">
        <span className="grid h-6 w-6 place-items-center rounded-lg bg-primary/10 ring-1 ring-primary/15"><img src="/imge/pi-lite.png" alt="小π Agent" className="h-4 w-4 object-contain" /></span>
        <span className="truncate text-[13px] font-semibold tracking-[0.01em]">小π Agent</span>
        <span className="hidden items-center gap-1.5 rounded-full bg-muted/60 px-2 py-0.5 text-[11px] text-muted-foreground sm:inline-flex"><span className={cn("h-1.5 w-1.5 rounded-full", busy ? "animate-pulse bg-warning" : sessionId ? "bg-emerald-500" : "bg-muted-foreground/40")} />{status}</span>
      </div>
      <div className="z-10 ml-auto flex items-center" onPointerDown={(event) => event.stopPropagation()}><Button type="button" variant="ghost" size="icon" title={maximized ? "最大化时不可调整大小" : "拖动调节窗口大小"} disabled={maximized} onPointerDown={beginResize} className="h-7 w-7 cursor-nesw-resize text-muted-foreground disabled:cursor-default"><Grip className="h-3.5 w-3.5 -rotate-45" /></Button></div>
    </header>
    <div className="flex min-h-0 flex-1">
      <aside className={cn("relative flex shrink-0 flex-col border-r border-black/[0.06] bg-white/45 transition-all dark:bg-card/35", collapsed ? "w-12" : "w-[176px]")}>
        <div className="flex h-10 items-center justify-end px-2"><Button variant="ghost" size="icon" title={collapsed ? "展开助手列表" : "折叠助手列表"} onClick={() => setCollapsed((value) => !value)}>{collapsed ? <ChevronRight className="h-4 w-4" /> : <ChevronLeft className="h-4 w-4" />}</Button></div>
        <div className="space-y-1 px-2">{ASSISTANTS.map((item) => { const Icon = item.icon; const selected = item.id === assistant; return <button key={item.id} onClick={() => chooseAssistant(item.id)} disabled={busy} title={collapsed ? item.label : undefined} className={cn("flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left transition-all disabled:opacity-50", selected ? "bg-primary/10 text-primary ring-1 ring-primary/20" : "text-muted-foreground hover:bg-white/75 hover:text-foreground dark:hover:bg-secondary", collapsed && "justify-center px-0")}><span className={cn("grid h-6 w-6 shrink-0 place-items-center rounded-md transition-colors", selected ? "bg-primary text-primary-foreground" : "bg-muted/70")}><Icon className="h-3.5 w-3.5" /></span>{!collapsed && <span className="min-w-0"><span className="block text-xs font-semibold">{item.label}</span><span className="block truncate text-[10px] text-muted-foreground">{item.description}</span></span>}</button>; })}</div>
        <div className="mt-auto space-y-1 border-t border-black/[0.06] p-2">
          {MARKET_LINKS.map((link) => { const Icon = link.icon; return <button key={link.url} type="button" onClick={() => window.open(link.url, "_blank", "noopener,noreferrer")} title={collapsed ? `${link.label}（浏览器打开）` : undefined} className={cn("flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-muted-foreground transition-all hover:bg-white/75 hover:text-primary dark:hover:bg-secondary", collapsed && "justify-center px-0")}><span className="grid h-6 w-6 shrink-0 place-items-center rounded-md bg-muted/70"><Icon className="h-3.5 w-3.5" /></span>{!collapsed && <><span className="min-w-0 flex-1 text-xs font-semibold">{link.label}</span><ExternalLink className="h-3 w-3 shrink-0 text-muted-foreground/70" /></>}</button>; })}
          <Button type="button" variant="ghost" size={collapsed ? "icon" : "sm"} onClick={() => setSettingsOpen((value) => !value)} title={settingsOpen ? "返回对话" : "Agent 设置"} className={cn("w-full text-muted-foreground", collapsed && "mx-auto")}><Settings2 className={cn("h-3.5 w-3.5", !collapsed && "mr-1.5")} />{!collapsed && (settingsOpen ? "返回对话" : "设置")}</Button>
        </div>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        {settingsOpen ? <div className="min-h-0 flex-1 overflow-y-auto p-5"><AgentSettings /></div> : <>
        {/* 助手信息 + 会话操作条 */}
        <div className="flex h-12 shrink-0 items-center gap-2.5 border-b border-black/[0.06] bg-white/40 px-4 dark:bg-card/20">
          <span className="grid h-8 w-8 shrink-0 place-items-center rounded-xl bg-primary/10 text-primary ring-1 ring-primary/15"><current.icon className="h-4 w-4" /></span>
          <div className="min-w-0">
            <div className="truncate text-[13px] font-semibold leading-4">{current.label}</div>
            <div className="truncate text-[11px] leading-4 text-muted-foreground">{current.description}</div>
          </div>
          <div ref={modelBoxRef} className="relative ml-auto shrink-0">
            <button
              type="button"
              onClick={() => setModelOpen((value) => !value)}
              disabled={busy}
              title={model || "跟随 config.yaml 的 pi.model"}
              className="flex max-w-[220px] items-center gap-1 rounded-full border border-black/[0.08] bg-white/70 px-2.5 py-1 text-[11px] text-muted-foreground transition-colors hover:border-primary/30 hover:text-primary disabled:opacity-50 dark:bg-card/70"
            >
              <span className="truncate">
                {model ? (models.find((m) => m.id === model)?.name || model) : "默认模型"}
              </span>
              <ChevronDown className={cn("h-3 w-3 shrink-0 transition-transform", modelOpen && "rotate-180")} />
            </button>
            {modelOpen && (
              <div className="absolute right-0 top-full z-50 mt-1 w-72 overflow-hidden rounded-xl border border-border/60 bg-background/95 shadow-xl backdrop-blur-xl">
                <div className="max-h-72 overflow-y-auto p-1.5">
                  <button
                    type="button"
                    onClick={() => chooseModel("")}
                    className={cn("flex w-full items-center justify-between rounded-md px-2 py-1.5 text-left text-[11px] hover:bg-muted", !model && "text-primary")}
                  >
                    <span>默认（跟随配置）</span>
                    {!model && <Check className="h-3 w-3" />}
                  </button>
                  {models.length === 0 && (
                    <div className="px-2 py-3 text-center text-[11px] text-muted-foreground">模型目录不可用</div>
                  )}
                  {[...new Set(models.map((m) => m.provider))]
                    .sort((a, b) => {
                      const ca = models.some((m) => m.provider === a && m.configured);
                      const cb = models.some((m) => m.provider === b && m.configured);
                      return Number(cb) - Number(ca) || a.localeCompare(b);
                    })
                    .slice(0, 20).map((provider) => (
                    <div key={provider} className="mt-1">
                      <div className="flex items-center gap-1 px-2 py-0.5 text-[10px] font-semibold text-muted-foreground">
                        <span>{provider}</span>
                        {models.some((m) => m.provider === provider && m.configured)
                          ? <span className="rounded bg-emerald-500/10 px-1 text-[9px] text-emerald-600">可用</span>
                          : <span className="rounded bg-muted px-1 text-[9px]">未配置 Key</span>}
                      </div>
                      {models.filter((m) => m.provider === provider).slice(0, 15).map((m) => (
                        <button
                          key={m.id}
                          type="button"
                          onClick={() => chooseModel(m.id)}
                          title={m.id}
                          className={cn("flex w-full items-center justify-between gap-2 rounded-md px-2 py-1.5 text-left text-[11px] hover:bg-muted", m.id === model && "text-primary")}
                        >
                          <span className="truncate">{m.name}</span>
                          {m.id === model && <Check className="h-3 w-3 shrink-0" />}
                        </button>
                      ))}
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
        {/* 消息流 */}
        <div ref={scrollRef} onScroll={handleScroll} className="min-h-0 flex-1 space-y-4 overflow-y-auto bg-[linear-gradient(135deg,hsl(var(--background)),hsl(var(--muted)/0.35))] px-5 py-4">
          {messages.length === 0 && <div className="flex min-h-full flex-col items-center justify-center py-8 text-center">
            <div className="relative mb-4">
              <div className="absolute inset-0 -z-10 scale-125 rounded-full bg-primary/15 blur-xl" />
              <div className="grid h-16 w-16 place-items-center rounded-3xl bg-gradient-to-br from-primary to-primary/70 shadow-lg shadow-primary/25 ring-1 ring-white/40"><img src="/imge/pi-lite.png" alt="小π Agent" className="h-9 w-9 object-contain" /></div>
            </div>
            <div className="text-[15px] font-semibold">{current.label}已就绪</div>
            <p className="mt-1.5 max-w-xs text-xs leading-5 text-muted-foreground">{current.description}。描述你的目标，我会给出可执行的下一步建议。</p>
            <div className="mt-5 flex max-w-sm flex-wrap justify-center gap-1.5">{current.suggestions.map((suggestion) => <button key={suggestion} type="button" onClick={() => applySuggestion(suggestion)} className="rounded-full border border-black/[0.08] bg-white/70 px-3 py-1.5 text-xs text-muted-foreground shadow-sm transition-all hover:-translate-y-0.5 hover:border-primary/30 hover:text-primary dark:bg-card/70">{suggestion}</button>)}</div>
          </div>}
          {messages.map((message, index) => message.role === "assistant"
            ? <AssistantMessage key={`${message.role}-${index}`} text={message.text} thinking={message.thinking} streaming={busy && index === messages.length - 1} />
            : <div key={`${message.role}-${index}`} className="flex justify-end"><div className="max-w-[86%] whitespace-pre-wrap break-words rounded-2xl rounded-br-md bg-primary px-3.5 py-2 text-sm leading-6 text-primary-foreground shadow-sm shadow-primary/20">{message.text}</div></div>)}
          {busy && !lastIsAssistant && <TypingDots />}
        </div>
        {/* 输入区 */}
        <form className="relative shrink-0 border-t border-black/[0.06] bg-white/60 p-3 backdrop-blur-xl dark:bg-card/50" onSubmit={submit}>
          {historyOpen && <div className="absolute bottom-full right-3 z-40 mb-2 max-h-44 w-80 overflow-y-auto rounded-xl border border-border/60 bg-background/95 p-1.5 shadow-xl backdrop-blur-xl">{history.length ? history.map((item) => <div key={item.id} className="flex items-center gap-1"><button type="button" onClick={() => selectHistory(item)} className="flex min-w-0 flex-1 items-center justify-between rounded-md px-2.5 py-2 text-left text-xs hover:bg-muted"><span className="truncate">{item.messages.find((message) => message.role === "user")?.text || "空白对话"}</span><span className="ml-3 shrink-0 text-[10px] text-muted-foreground">{item.message_count} 条</span></button><button type="button" aria-label="删除历史会话" onClick={() => removeHistory(item.id)} className="shrink-0 rounded-md p-1.5 text-muted-foreground hover:bg-destructive/10 hover:text-destructive" title="删除该历史会话"><Trash2 className="h-3 w-3" /></button></div>) : <div className="px-2 py-3 text-center text-xs text-muted-foreground">暂无已结束历史会话</div>}</div>}
          {mentionMenu && <div className="absolute bottom-full left-4 z-50 mb-2 max-h-52 w-72 overflow-y-auto rounded-xl border border-border/60 bg-background/95 p-1.5 shadow-xl backdrop-blur-xl"><div className="px-2 py-1 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">{mentionMenu.kind === "integration" ? "Skill / MCP" : "知识文档"}</div>{mentionOptions.filter((option) => !mentionMenu.query || option.label.toLowerCase().includes(mentionMenu.query.toLowerCase())).map((option) => <button type="button" key={option.value} onClick={() => pickMention(option)} className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs hover:bg-muted"><span className="grid h-5 w-5 shrink-0 place-items-center rounded bg-primary/10 text-primary">{mentionMenu.kind === "integration" ? <Sparkles className="h-3 w-3" /> : <FileArchive className="h-3 w-3" />}</span><span className="min-w-0 flex-1 truncate font-medium">{option.label}</span><span className="shrink-0 text-[10px] text-muted-foreground">{option.sub}</span></button>)}</div>}
          {attachments.length > 0 && <div className="mb-2 flex flex-wrap gap-1.5">{attachments.map((path) => <span key={path} className="inline-flex items-center gap-1 rounded-md border border-border/60 bg-background/70 px-2 py-1 text-[11px] text-muted-foreground"><FileArchive className="h-3 w-3 shrink-0 text-primary" /><span className="max-w-56 truncate">{path}</span><button type="button" aria-label="移除附件" onClick={() => setAttachments((items) => items.filter((item) => item !== path))} className="text-muted-foreground hover:text-destructive"><X className="h-3 w-3" /></button></span>)}</div>}
          <div className="rounded-2xl border border-black/[0.08] bg-background/85 shadow-sm transition-shadow focus-within:border-primary/40 focus-within:shadow-[0_0_0_3px_hsl(var(--primary)/0.10)] dark:border-white/10 dark:bg-card/70">
            <Textarea rows={3} ref={textareaRef} className="min-h-[64px] resize-none border-0 bg-transparent px-3.5 pt-3 shadow-none focus-visible:ring-0 focus-visible:ring-offset-0" value={input} onChange={handleInputChange} onKeyDown={handleInputKeyDown} disabled={!sessionId} placeholder={sessionId ? `向${current.label}描述你的目标，输入 @ 引用 Skill/MCP，输入 & 引用知识文档` : `正在连接${current.label}…`} />
            <div className="flex items-center gap-1 px-2.5 pb-2.5">
              <span className="hidden select-none pl-1 text-[11px] text-muted-foreground/70 lg:inline">Enter 发送 · Alt+Enter 换行</span>
              <div className="ml-auto flex items-center gap-1.5">
                {busy && <Button type="button" variant="outline" size="sm" onClick={stop} className="h-8 gap-1.5"><Square className="h-3.5 w-3.5" />停止</Button>}
                <Button type="submit" size="sm" className="h-8 gap-1.5 rounded-xl px-4 shadow-sm" disabled={!sessionId || !input.trim() || busy}>{busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Send className="h-3.5 w-3.5" />}发送</Button>
              </div>
            </div>
          </div>
          {/* 会话操作行：置于对话框最底部 */}
          <div className="mt-2 flex items-center gap-0.5">
            <Button type="button" variant="ghost" size="sm" onClick={endConversation} disabled={!sessionId || busy} className="h-7 gap-1.5 px-2 text-xs text-muted-foreground hover:text-destructive"><LogOut className="h-3.5 w-3.5" />结束对话</Button>
            <Button type="button" variant="ghost" size="sm" onClick={createConversation} disabled={!sessionId || busy} className="h-7 gap-1.5 px-2 text-xs text-muted-foreground hover:text-foreground"><MessageSquarePlus className="h-3.5 w-3.5" />新建对话</Button>
            <Button type="button" variant="ghost" size="sm" onClick={clearContext} disabled={!sessionId || busy} className="h-7 gap-1.5 px-2 text-xs text-muted-foreground hover:text-foreground"><Eraser className="h-3.5 w-3.5" />清空上下文</Button>
            <Button type="button" variant="ghost" size="sm" onClick={loadHistory} disabled={!sessionId || busy} className="h-7 gap-1.5 px-2 text-xs text-muted-foreground hover:text-foreground"><History className="h-3.5 w-3.5" />历史会话<ChevronDown className={cn("h-3 w-3 transition-transform", historyOpen && "rotate-180")} /></Button>
            <Button type="button" variant="ghost" size="sm" onClick={addAttachments} className="h-7 gap-1.5 px-2 text-xs text-muted-foreground hover:text-foreground"><Paperclip className="h-3.5 w-3.5" />添加文件{attachments.length > 0 && <span className="rounded-full bg-primary/15 px-1.5 text-[10px] font-semibold text-primary">{attachments.length}</span>}</Button>
            <span className="ml-auto inline-flex items-center gap-1.5 rounded-full border border-primary/20 bg-primary/5 px-2.5 py-1 text-[11px] font-medium text-primary"><span className="h-1.5 w-1.5 rounded-full bg-primary/70" />{sessionId ? "权限：已按助手设置生效" : "权限：未连接"}</span>
          </div>
        </form>
      </>}
      </div>
    </div>
  </section>;
}
