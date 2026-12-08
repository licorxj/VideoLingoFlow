import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowLeft, Check, ChevronDown, Cpu, Loader2, RefreshCw, Search } from "lucide-react";
import { cn } from "@/lib/utils";
import { getBackend, defaultBackendId, type AgentModel } from "@/lib/agentBackends";
import { normalizeApiError } from "@/api/client";

/** 模型条目所属的模型组名（后端已经把模型组写在 provider 上）。 */
function groupOf(model: AgentModel): string {
  return model.provider || model.id.split("/")[0] || "其他";
}

/** 模型在组内的展示名：去掉「模型组/」前缀，避免两级里重复。 */
function shortName(model: AgentModel): string {
  const raw = model.name && model.name !== model.id ? model.name : model.id;
  const prefix = `${groupOf(model)}/`;
  return raw.startsWith(prefix) ? raw.slice(prefix.length) : raw;
}

interface ModelSelectPopupProps {
  open: boolean;
  onClose: () => void;
  /** 当前选中的模型 id，空串表示跟随后端默认 */
  value: string;
  onSelect: (modelId: string) => void;
  /** 会话运行中禁止切换（切换会重建 Pi 会话） */
  disabled?: boolean;
}

/**
 * 底部模型选择弹窗：
 * - 顶部：标题 + 刷新按钮（从项目大模型路由器拉取清单并写入 agent/config/models.json）
 * - 两级：第一级列模型组，第二级列该组下的模型；带搜索框可直接跨组过滤
 */
export default function ModelSelectPopup({ open, onClose, value, onSelect, disabled }: ModelSelectPopupProps) {
  const [models, setModels] = useState<AgentModel[]>([]);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [activeGroup, setActiveGroup] = useState<string | null>(null);
  const boxRef = useRef<HTMLDivElement>(null);

  const load = () => {
    setLoading(true);
    getBackend(defaultBackendId()).listModels()
      .then((list) => { setModels(list); setError(""); })
      .catch((e) => setError(normalizeApiError(e).message))
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    if (open) load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      if (boxRef.current && !boxRef.current.contains(event.target as Node)) onClose();
    };
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open, onClose]);

  const refresh = async () => {
    setRefreshing(true);
    setError("");
    try {
      const list = await getBackend(defaultBackendId()).refreshModels();
      setModels(list);
      setActiveGroup(null);
    } catch (e) {
      setError(normalizeApiError(e).message);
    } finally {
      setRefreshing(false);
    }
  };

  const groups = useMemo(() => {
    const map = new Map<string, AgentModel[]>();
    for (const model of models) {
      const name = groupOf(model);
      const list = map.get(name) ?? [];
      list.push(model);
      map.set(name, list);
    }
    return [...map.entries()]
      .map(([name, list]) => ({ name, list }))
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [models]);

  const keyword = query.trim().toLowerCase();
  const hits = useMemo(() => {
    if (!keyword) return [];
    return models.filter((m) => `${m.id} ${m.name} ${groupOf(m)}`.toLowerCase().includes(keyword)).slice(0, 60);
  }, [models, keyword]);

  const currentName = models.find((m) => m.id === value);
  const activeModels = groups.find((g) => g.name === activeGroup)?.list ?? [];

  if (!open) return null;

  const pick = (modelId: string) => {
    if (disabled) return;
    onSelect(modelId);
    onClose();
  };

  return (
    <div
      ref={boxRef}
      className="absolute bottom-full left-0 z-40 mb-2 w-[420px] max-w-[calc(100vw-2rem)] overflow-hidden rounded-xl border bg-popover shadow-xl"
    >
      <div className="flex items-center gap-2 border-b px-2.5 py-2">
        {activeGroup && !keyword ? (
          <button type="button" onClick={() => setActiveGroup(null)}
            className="rounded p-1 text-muted-foreground hover:bg-accent hover:text-foreground" title="返回模型组">
            <ArrowLeft className="h-3.5 w-3.5" />
          </button>
        ) : (
          <Cpu className="h-3.5 w-3.5 shrink-0 text-primary" />
        )}
        <span className="text-xs font-semibold">{activeGroup && !keyword ? activeGroup : "选择模型"}</span>
        <span className="text-[10px] text-muted-foreground">
          {activeGroup && !keyword ? `${activeModels.length} 个` : `${groups.length} 组 / ${models.length} 个`}
        </span>
        <button
          type="button"
          onClick={() => void refresh()}
          disabled={refreshing}
          title="从项目大模型路由器刷新模型清单"
          className="ml-auto flex items-center gap-1 rounded px-1.5 py-1 text-[11px] text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-50"
        >
          <RefreshCw className={cn("h-3 w-3", refreshing && "animate-spin")} />
          {refreshing ? "刷新中" : "刷新"}
        </button>
      </div>

      <div className="border-b px-2 py-1.5">
        <div className="flex items-center gap-1.5 rounded-md border border-input bg-background px-2">
          <Search className="h-3 w-3 shrink-0 text-muted-foreground" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索模型组或模型"
            className="h-7 w-full bg-transparent text-[11px] outline-none"
          />
        </div>
      </div>

      <div className="max-h-72 overflow-y-auto p-1">
        {error && <div className="px-2 py-2 text-[11px] leading-snug text-destructive">{error}</div>}
        {loading && (
          <div className="flex items-center justify-center gap-1.5 py-6 text-[11px] text-muted-foreground">
            <Loader2 className="h-3 w-3 animate-spin" /> 正在读取模型清单
          </div>
        )}
        {!loading && models.length === 0 && !error && (
          <div className="px-2 py-5 text-center text-[11px] leading-relaxed text-muted-foreground">
            暂无模型。点击右上角「刷新」从项目大模型路由器拉取。
          </div>
        )}

        {!loading && models.length > 0 && (
          <>
            {!keyword && (
              <button
                type="button"
                onClick={() => pick("")}
                className={cn("flex w-full items-center justify-between rounded-md px-2 py-1.5 text-left text-[11px] hover:bg-accent",
                  !value && "text-primary")}
              >
                <span>默认（跟随后端配置）</span>
                {!value && <Check className="h-3 w-3" />}
              </button>
            )}

            {/* 搜索结果：跨组扁平展示，避免还要逐层点开 */}
            {keyword && (
              <>
                <div className="px-2 py-1 text-[10px] font-semibold text-muted-foreground">搜索结果 {hits.length}</div>
                {hits.length === 0 && <div className="px-2 py-4 text-center text-[11px] text-muted-foreground">无匹配模型</div>}
                {hits.map((m) => (
                  <button key={m.id} type="button" onClick={() => pick(m.id)} title={m.id}
                    className={cn("flex w-full items-center justify-between gap-2 rounded-md px-2 py-1.5 text-left text-[11px] hover:bg-accent",
                      m.id === value && "text-primary")}>
                    <span className="min-w-0">
                      <span className="block truncate">{shortName(m)}</span>
                      <span className="block truncate text-[10px] text-muted-foreground">{groupOf(m)}</span>
                    </span>
                    {m.id === value && <Check className="h-3 w-3 shrink-0" />}
                  </button>
                ))}
              </>
            )}

            {/* 第一级：模型组 */}
            {!keyword && !activeGroup && groups.map((group) => {
              const selected = group.list.some((m) => m.id === value);
              return (
                <button key={group.name} type="button" onClick={() => setActiveGroup(group.name)}
                  className={cn("flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-[11px] hover:bg-accent",
                    selected && "text-primary")}>
                  <span className="grid h-5 w-5 shrink-0 place-items-center rounded bg-muted text-[9px] font-semibold uppercase">
                    {group.name.slice(0, 2)}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate">{group.name}</span>
                    {selected && <span className="block truncate text-[10px] text-primary/80">{currentName ? shortName(currentName) : value}</span>}
                  </span>
                  <span className="shrink-0 text-[10px] text-muted-foreground">{group.list.length}</span>
                  <ChevronDown className="h-3 w-3 shrink-0 -rotate-90 opacity-50" />
                </button>
              );
            })}

            {/* 第二级：组内模型 */}
            {!keyword && activeGroup && activeModels.map((m) => (
              <button key={m.id} type="button" onClick={() => pick(m.id)} title={m.id}
                className={cn("flex w-full items-center justify-between gap-2 rounded-md px-2 py-1.5 text-left text-[11px] hover:bg-accent",
                  m.id === value && "text-primary")}>
                <span className="min-w-0 truncate">{shortName(m)}</span>
                {m.id === value && <Check className="h-3 w-3 shrink-0" />}
              </button>
            ))}
          </>
        )}
      </div>

      <div className="flex items-center gap-1 border-t px-2.5 py-1.5 text-[10px] text-muted-foreground">
        <span className="truncate">当前：{value ? (currentName ? shortName(currentName) : value) : "默认"}</span>
        <span className="ml-auto shrink-0">{disabled ? "运行中不可切换" : "请求经项目模型路由器转发"}</span>
      </div>
    </div>
  );
}
