import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  Bot, Boxes, Brain, Bug, Check, Clapperboard, Code2, Cpu, Download,
  FileArchive, FileText, FolderTree, Heart, Library, Lightbulb, Loader2,
  MessageSquare, Pencil, Plus, Puzzle, Search, ShieldCheck, Sparkles, Star,
  Terminal, Trash2, Upload, Users, Workflow, Wrench, X, Zap,
  type LucideIcon,
} from "lucide-react";
import { piRpcApi, type AgentTemplate } from "@/api/piRpc";
import { normalizeApiError } from "@/api/client";
import { cn } from "@/lib/utils";

const ICONS: Record<string, LucideIcon> = {
  Bot, Boxes, Brain, Bug, Clapperboard, Code2, Cpu, FileArchive, FileText,
  FolderTree, Heart, Library, Lightbulb, MessageSquare, Puzzle, ShieldCheck,
  Sparkles, Star, Terminal, Users, Workflow, Wrench, Zap,
};

const ICON_NAMES = Object.keys(ICONS).sort();
const DEFAULT_CATEGORIES = ["通用", "开发", "创作", "运营", "学习"];

const emptyDraft = (): Partial<AgentTemplate> => ({
  name: "", icon: "Bot", category: "通用", description: "",
  system_prompt: "", suggestions: [], model: "",
});

function TemplateIcon({ name, className }: { name: string; className?: string }) {
  const Icon = ICONS[name] ?? Bot;
  return <Icon className={className} />;
}

export default function AgentTemplateLibrary({ open, onClose, onUse, presetDraft, onChanged }: {
  open: boolean;
  onClose: () => void;
  onUse: (template: AgentTemplate) => void;
  presetDraft?: Partial<AgentTemplate> | null;
  onChanged?: () => void;
}) {
  const [templates, setTemplates] = useState<AgentTemplate[]>([]);
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState("");
  const [category, setCategory] = useState("全部");
  const [keyword, setKeyword] = useState("");
  const [editing, setEditing] = useState<Partial<AgentTemplate> | null>(null);
  const [saving, setSaving] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setTemplates(await piRpcApi.listTemplates());
    } catch (e) {
      setNotice(normalizeApiError(e).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { if (open) void load(); }, [open, load]);
  useEffect(() => {
    if (!open) { setEditing(null); setNotice(""); setConfirmDelete(null); return; }
    if (presetDraft) setEditing({ ...emptyDraft(), ...presetDraft, id: undefined });
  }, [open, presetDraft]);
  useEffect(() => { if (!notice) return; const t = window.setTimeout(() => setNotice(""), 2600); return () => window.clearTimeout(t); }, [notice]);

  const categories = useMemo(() => {
    const set = new Set(DEFAULT_CATEGORIES);
    templates.forEach((t) => set.add(t.category));
    return ["全部", ...[...set].filter((c) => templates.some((t) => t.category === c))];
  }, [templates]);

  const filtered = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return templates.filter((t) =>
      (category === "全部" || t.category === category) &&
      (!kw || `${t.name} ${t.description} ${t.category} ${t.system_prompt}`.toLowerCase().includes(kw)),
    );
  }, [templates, category, keyword]);

  const save = async () => {
    if (!editing || saving) return;
    if (!editing.name?.trim() || !editing.system_prompt?.trim()) {
      setNotice("请填写名称与人设提示词");
      return;
    }
    setSaving(true);
    try {
      const saved = await piRpcApi.saveTemplate(editing);
      await load();
      setEditing(null);
      setNotice(`已保存「${saved.name}」`);
      onChanged?.();
    } catch (e) {
      setNotice(normalizeApiError(e).message);
    } finally {
      setSaving(false);
    }
  };

  const remove = async (id: string) => {
    try {
      await piRpcApi.deleteTemplate(id);
      await load();
      setNotice("已删除模板");
      onChanged?.();
    } catch (e) {
      setNotice(normalizeApiError(e).message);
    } finally {
      setConfirmDelete(null);
    }
  };

  const doExport = async () => {
    try {
      const data = await piRpcApi.exportTemplates();
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `agent-templates-${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      URL.revokeObjectURL(url);
      setNotice(`已导出 ${data.templates.length} 个模板`);
    } catch (e) {
      setNotice(normalizeApiError(e).message);
    }
  };

  const doImport = async (file: File | undefined) => {
    if (!file) return;
    try {
      const payload = JSON.parse(await file.text()) as { templates?: AgentTemplate[] } | AgentTemplate[];
      const list = Array.isArray(payload) ? payload : (payload.templates ?? []);
      if (!Array.isArray(list) || !list.length) throw new Error("文件中没有模板数据");
      const result = await piRpcApi.importTemplates(list);
      await load();
      setNotice(`已导入 ${result.count} 个模板`);
      onChanged?.();
    } catch (e) {
      setNotice(normalizeApiError(e).message);
    } finally {
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  if (!open) return null;

  return createPortal(
    <div className="fixed inset-0 z-[12000] flex items-center justify-center bg-black/40 backdrop-blur-sm" onMouseDown={onClose}>
      <div className="flex max-h-[min(680px,88vh)] w-[min(920px,94vw)] flex-col overflow-hidden rounded-2xl border border-white/70 bg-background/95 shadow-2xl" onMouseDown={(e) => e.stopPropagation()}>
        {/* 头部 */}
        <div className="flex items-center gap-2 border-b px-5 py-3">
          <span className="grid h-7 w-7 place-items-center rounded-lg bg-primary/10 text-primary"><Library className="h-4 w-4" /></span>
          <div className="min-w-0">
            <div className="text-sm font-semibold">智能体模板库</div>
            <div className="text-[10px] text-muted-foreground">按分类管理智能体人设，可新建 / 编辑 / 导出导入</div>
          </div>
          <div className="ml-auto flex items-center gap-1.5">
            <button onClick={() => void doExport()} title="导出为 JSON" className="inline-flex items-center gap-1 rounded-lg border px-2.5 py-1.5 text-[11px] text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary">
              <Download className="h-3.5 w-3.5" /> 导出
            </button>
            <button onClick={() => fileRef.current?.click()} title="从 JSON 导入（将覆盖当前模板库）" className="inline-flex items-center gap-1 rounded-lg border px-2.5 py-1.5 text-[11px] text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary">
              <Upload className="h-3.5 w-3.5" /> 导入
            </button>
            <input ref={fileRef} type="file" accept="application/json,.json" className="hidden" onChange={(e) => void doImport(e.target.files?.[0])} />
            <button onClick={() => setEditing(emptyDraft())} className="inline-flex items-center gap-1 rounded-lg bg-primary px-2.5 py-1.5 text-[11px] font-medium text-primary-foreground transition-opacity hover:opacity-90">
              <Plus className="h-3.5 w-3.5" /> 新建
            </button>
            <button onClick={onClose} title="关闭" className="rounded-md p-1.5 text-muted-foreground hover:bg-destructive/10 hover:text-destructive"><X className="h-4 w-4" /></button>
          </div>
        </div>

        {notice && <div className="border-b bg-primary/5 px-5 py-1.5 text-[11px] text-primary">{notice}</div>}

        {/* 主体 */}
        <div className="flex min-h-0 flex-1">
          {/* 分类栏 */}
          <div className="w-36 shrink-0 space-y-0.5 overflow-y-auto border-r p-2">
            {categories.map((c) => (
              <button key={c} onClick={() => setCategory(c)}
                className={cn("flex w-full items-center justify-between rounded-md px-2 py-1.5 text-left text-[11px] transition-colors",
                  category === c ? "bg-primary/10 font-medium text-primary" : "text-muted-foreground hover:bg-muted")}>
                <span className="truncate">{c}</span>
                <span className="text-[9px] opacity-60">{c === "全部" ? templates.length : templates.filter((t) => t.category === c).length}</span>
              </button>
            ))}
          </div>

          {/* 模板列表 */}
          <div className="flex min-w-0 flex-1 flex-col">
            <div className="border-b p-2.5">
              <div className="relative">
                <Search className="absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
                <input value={keyword} onChange={(e) => setKeyword(e.target.value)} placeholder="搜索名称、分类或人设…"
                  className="h-8 w-full rounded-lg border border-input bg-background pl-8 pr-2 text-[11px] outline-none focus-visible:ring-1 focus-visible:ring-ring" />
              </div>
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto p-3">
              {loading ? (
                <div className="flex items-center justify-center gap-2 py-12 text-xs text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />加载中…</div>
              ) : filtered.length === 0 ? (
                <div className="py-12 text-center text-xs text-muted-foreground">{keyword || category !== "全部" ? "没有匹配的模板" : "模板库为空，点击右上角新建"}</div>
              ) : (
                <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                  {filtered.map((t) => (
                    <div key={t.id} className={cn("group flex flex-col rounded-xl border p-3 transition-colors", editing?.id === t.id ? "border-primary/50 bg-primary/5" : "border-border/60 bg-background/60 hover:border-primary/30")}>
                      <div className="flex items-start gap-2">
                        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-primary/10 text-primary"><TemplateIcon name={t.icon} className="h-4 w-4" /></span>
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-1">
                            <span className="truncate text-xs font-semibold">{t.name}</span>
                            {t.builtin && <span className="shrink-0 rounded bg-muted px-1 text-[8px] text-muted-foreground">内置</span>}
                          </div>
                          <div className="truncate text-[10px] text-muted-foreground">{t.category}</div>
                        </div>
                      </div>
                      <p className="mt-2 line-clamp-2 min-h-[28px] text-[10px] leading-3.5 text-muted-foreground">{t.description || t.system_prompt.slice(0, 60)}</p>
                      <div className="mt-2 flex items-center gap-1 text-[9px] text-muted-foreground">
                        <MessageSquare className="h-3 w-3" /> {t.suggestions.length} 条建议
                        {t.model && <><Cpu className="ml-1 h-3 w-3" /> <span className="max-w-[90px] truncate">{t.model.split("/").pop()}</span></>}
                      </div>
                      <div className="mt-2 flex items-center gap-1.5 border-t pt-2">
                        <button onClick={() => onUse(t)} className="inline-flex items-center gap-1 rounded-md bg-primary/10 px-2 py-1 text-[10px] font-medium text-primary hover:bg-primary/20">
                          <Check className="h-3 w-3" /> 使用
                        </button>
                        <button onClick={() => setEditing(t)} className="rounded-md p-1 text-muted-foreground hover:bg-muted hover:text-foreground" title="编辑"><Pencil className="h-3 w-3" /></button>
                        {confirmDelete === t.id ? (
                          <span className="ml-auto flex items-center gap-1">
                            <button onClick={() => void remove(t.id)} className="rounded bg-destructive px-1.5 py-0.5 text-[9px] text-destructive-foreground">确认</button>
                            <button onClick={() => setConfirmDelete(null)} className="rounded bg-muted px-1.5 py-0.5 text-[9px]">取消</button>
                          </span>
                        ) : (
                          <button onClick={() => setConfirmDelete(t.id)} className="ml-auto rounded-md p-1 text-muted-foreground hover:bg-destructive/10 hover:text-destructive" title="删除"><Trash2 className="h-3 w-3" /></button>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>

        {/* 编辑抽屉 */}
        {editing && (
          <div className="absolute inset-0 z-10 flex items-center justify-center bg-black/30" onMouseDown={() => setEditing(null)}>
            <div className="flex max-h-[min(600px,88vh)] w-[min(480px,92vw)] flex-col overflow-hidden rounded-xl border bg-background shadow-2xl" onMouseDown={(e) => e.stopPropagation()}>
              <div className="flex items-center gap-2 border-b px-4 py-2.5">
                <Pencil className="h-4 w-4 text-primary" />
                <span className="text-sm font-semibold">{editing.id ? "编辑模板" : "新建模板"}</span>
                <button onClick={() => setEditing(null)} className="ml-auto rounded-md p-1 text-muted-foreground hover:bg-muted"><X className="h-4 w-4" /></button>
              </div>
              <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-4">
                <label className="block text-[11px] font-medium text-muted-foreground">名称
                  <input value={editing.name ?? ""} onChange={(e) => setEditing({ ...editing, name: e.target.value })} className="mt-1 h-8 w-full rounded-md border border-input bg-background px-2 text-xs outline-none focus-visible:ring-1 focus-visible:ring-ring" placeholder="如：字幕翻译助手" />
                </label>
                <div className="grid grid-cols-2 gap-3">
                  <label className="block text-[11px] font-medium text-muted-foreground">图标
                    <div className="mt-1 flex items-center gap-2">
                      <TemplateIcon name={editing.icon ?? "Bot"} className="h-5 w-5 shrink-0 text-primary" />
                      <select value={editing.icon ?? "Bot"} onChange={(e) => setEditing({ ...editing, icon: e.target.value })} className="h-8 w-full rounded-md border border-input bg-background px-2 text-xs outline-none">
                        {ICON_NAMES.map((n) => <option key={n} value={n}>{n}</option>)}
                      </select>
                    </div>
                  </label>
                  <label className="block text-[11px] font-medium text-muted-foreground">分类
                    <input list="tpl-categories" value={editing.category ?? ""} onChange={(e) => setEditing({ ...editing, category: e.target.value })} className="mt-1 h-8 w-full rounded-md border border-input bg-background px-2 text-xs outline-none" />
                    <datalist id="tpl-categories">{DEFAULT_CATEGORIES.map((c) => <option key={c} value={c} />)}</datalist>
                  </label>
                </div>
                <label className="block text-[11px] font-medium text-muted-foreground">简介
                  <input value={editing.description ?? ""} onChange={(e) => setEditing({ ...editing, description: e.target.value })} className="mt-1 h-8 w-full rounded-md border border-input bg-background px-2 text-xs outline-none" placeholder="一句话说明用途" />
                </label>
                <label className="block text-[11px] font-medium text-muted-foreground">人设 / System Prompt
                  <textarea value={editing.system_prompt ?? ""} onChange={(e) => setEditing({ ...editing, system_prompt: e.target.value })} className="mt-1 min-h-[120px] w-full rounded-md border border-input bg-background p-2 text-xs outline-none focus-visible:ring-1 focus-visible:ring-ring" placeholder="定义角色、任务范围与回答风格" />
                </label>
                <label className="block text-[11px] font-medium text-muted-foreground">建议问题（每行一条）
                  <textarea value={(editing.suggestions ?? []).join("\n")} onChange={(e) => setEditing({ ...editing, suggestions: e.target.value.split("\n").filter(Boolean) })} className="mt-1 min-h-[64px] w-full rounded-md border border-input bg-background p-2 text-xs outline-none" />
                </label>
                <label className="block text-[11px] font-medium text-muted-foreground">默认模型（可选）
                  <input value={editing.model ?? ""} onChange={(e) => setEditing({ ...editing, model: e.target.value })} className="mt-1 h-8 w-full rounded-md border border-input bg-background px-2 text-xs outline-none" placeholder="留空跟随配置；如 DeepSeek/deepseek-v4-flash" />
                </label>
              </div>
              <div className="flex items-center justify-end gap-2 border-t px-4 py-2.5">
                <button onClick={() => setEditing(null)} className="rounded-lg border px-3 py-1.5 text-[11px] text-muted-foreground hover:bg-muted">取消</button>
                <button onClick={() => void save()} disabled={saving} className="inline-flex items-center gap-1 rounded-lg bg-primary px-3 py-1.5 text-[11px] font-medium text-primary-foreground disabled:opacity-50">
                  {saving && <Loader2 className="h-3 w-3 animate-spin" />} 保存模板
                </button>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>,
    document.body,
  );
}
