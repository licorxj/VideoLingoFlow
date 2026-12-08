// 零依赖的 AG-UI 消费层（无需引入 @ag-ui/client）。
//
// 两条后端链路共用本文件的事件分发：
//   - Toonflow 创作 Agent：WebSocket  /ws/tf-agent-agui        -> createTfAgentClient
//   - 小π Agent (Pi)     ：SSE        /api/pi/sessions/{id}/events -> createAgUiEventSource
// 两者后端都直出标准 AG-UI 事件，前端只需一套 handlers。
//
// 用法（WS）：
//   const client = createTfAgentClient({ projectId: 1, agent: "production", onText, ... });
//   client.send("帮我生成第 3 章分镜");
// 用法（SSE）：
//   const source = createAgUiEventSource({ url: piRpcApi.eventsUrl(id), after: 0, onText, ... });
//   source.close();

/** 标准 AG-UI 事件回调（两条传输链路共用）。 */
export interface AgUiEventHandlers {
  onRunStarted?: () => void;
  onTextStart?: () => void;
  onText?: (delta: string) => void;
  onTextEnd?: () => void;
  onReasoningStart?: () => void;
  onReasoning?: (delta: string) => void;
  onReasoningEnd?: () => void;
  onToolStart?: (name: string) => void;
  onToolArgs?: (delta: string) => void;
  onToolEnd?: () => void;
  onToolResult?: (content: string) => void;
  onWarn?: (message: string) => void;
  onCustom?: (name: string, value: unknown) => void;
  onRunFinished?: (result: string) => void;
  onRunError?: (message: string) => void;
  onRaw?: (event: Record<string, unknown>) => void;
}

/** 把一个 AG-UI 事件分发到对应回调。 */
export function dispatchAgUiEvent(event: Record<string, unknown>, h: AgUiEventHandlers): void {
  h.onRaw?.(event);
  switch (event.type) {
    case "RunStarted":
      h.onRunStarted?.();
      break;
    case "TextMessageStart":
      h.onTextStart?.();
      break;
    case "TextMessageContent":
      h.onText?.(String(event.delta ?? ""));
      break;
    case "TextMessageEnd":
      h.onTextEnd?.();
      break;
    case "ReasoningMessageStart":
      h.onReasoningStart?.();
      break;
    case "ReasoningMessageContent":
      h.onReasoning?.(String(event.delta ?? ""));
      break;
    case "ReasoningMessageEnd":
      h.onReasoningEnd?.();
      break;
    case "ToolCallStart":
      h.onToolStart?.(String(event.toolCallName ?? "tool"));
      break;
    case "ToolCallArgs":
      h.onToolArgs?.(String(event.delta ?? ""));
      break;
    case "ToolCallEnd":
      h.onToolEnd?.();
      break;
    case "ToolCallResult":
      h.onToolResult?.(String(event.content ?? ""));
      break;
    case "Custom":
      if (event.name === "warn") {
        const v = (event.value ?? {}) as { message?: string };
        h.onWarn?.(v.message ?? "");
      }
      h.onCustom?.(String(event.name ?? ""), event.value);
      break;
    case "RunFinished":
      h.onRunFinished?.(String(event.result ?? ""));
      break;
    case "RunError":
      h.onRunError?.(String(event.message ?? "unknown error"));
      break;
    default:
      break;
  }
}

// ---------------- WebSocket 链路（Toonflow 创作 Agent） ----------------

export interface TfAgentClientOptions extends AgUiEventHandlers {
  projectId: number;
  agent?: "production" | "script";
  wsBaseUrl?: string; // 默认使用当前页面同源的 /ws/tf-agent-agui
}

export interface TfAgentClient {
  send: (text: string) => void;
  close: () => void;
  readonly readyState: number;
}

function resolveWsUrl(path: string): string {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${location.host}${path}`;
}

export function createTfAgentClient(opts: TfAgentClientOptions): TfAgentClient {
  const url = opts.wsBaseUrl ?? resolveWsUrl("/ws/tf-agent-agui");
  const ws = new WebSocket(url);
  const queue: string[] = []; // 未连接时的发送缓冲

  ws.onopen = () => {
    while (queue.length) ws.send(queue.shift() as string);
  };

  ws.onmessage = (ev) => {
    let event: Record<string, unknown>;
    try {
      event = JSON.parse(ev.data as string);
    } catch {
      return;
    }
    dispatchAgUiEvent(event, opts);
  };

  return {
    get readyState() {
      return ws.readyState;
    },
    send(text: string) {
      const payload = JSON.stringify({
        type: "chat",
        projectId: opts.projectId,
        agent: opts.agent ?? "production",
        text,
      });
      if (ws.readyState === WebSocket.OPEN) ws.send(payload);
      else queue.push(payload);
    },
    close() {
      ws.close();
    },
  };
}

// ---------------- SSE 链路（小π Agent / Pi） ----------------

export interface AgUiEventSourceOptions extends AgUiEventHandlers {
  url: string;
  /** 续传游标：服务端只回放 seq > after 的历史事件 */
  after?: number;
  /** 服务端 SSE 的 id: 行（单调递增 seq），用于刷新续传游标 */
  onSeq?: (seq: number) => void;
  /** EventSource 连接异常（含自动重连触发的 error） */
  onError?: () => void;
}

export interface AgUiEventSource {
  close: () => void;
  readonly readyState: number;
}

export function createAgUiEventSource(opts: AgUiEventSourceOptions): AgUiEventSource {
  const url = new URL(opts.url, location.href);
  if (opts.after != null && Number.isFinite(opts.after)) {
    url.searchParams.set("after", String(opts.after));
  }
  const source = new EventSource(url.toString(), { withCredentials: true });

  source.onmessage = (ev) => {
    if (ev.lastEventId) {
      const seq = Number(ev.lastEventId);
      if (Number.isFinite(seq)) opts.onSeq?.(seq);
    }
    let event: Record<string, unknown>;
    try {
      event = JSON.parse(ev.data as string);
    } catch {
      return;
    }
    dispatchAgUiEvent(event, opts);
  };
  source.onerror = () => {
    opts.onError?.();
  };

  return {
    get readyState() {
      return source.readyState;
    },
    close() {
      source.close();
    },
  };
}
