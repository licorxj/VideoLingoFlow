import { useState, useEffect, useCallback } from "react";
import { NavLink, useLocation } from "react-router-dom";
import { cn } from "@/lib/utils";
import { isTabActive, resolveTabLocation } from "@/lib/tabMemory";
import {
  LayoutDashboard,
  Layers,
  History,
  Settings,
  Info,
  Power,
  RefreshCw,
  Terminal,
  Share2,
  Server,
  Globe,
  Radio,
  Network,
  Users,
  Clapperboard,
  Images,
  Scissors,
  Mic2,
  Store,
  Sparkles,
  Library,
  Boxes,
  Bot,
} from "lucide-react";
import SkillMcpPickerDialog, { type PickerKind } from "@/components/workflow/SkillMcpPickerDialog";

const NAV_GROUPS = [
  [
    { to: "/agents", icon: Bot, label: "智能体" },
    { to: "/", icon: LayoutDashboard, label: "工作流编排" },
    { to: "/batch", icon: Layers, label: "批量工作台" },
    { to: "/history", icon: History, label: "历史项目" },
  ],
  [
    { to: "/materials", icon: Images, label: "素材库" },
    { to: "/creation-canvas", icon: Sparkles, label: "创作画布" },
    { to: "/ai-editing", icon: Sparkles, label: "AI剪辑台" },
    { to: "/voiceforge", icon: Mic2, label: "晴沐配音谷" },
    { to: "/social", icon: Share2, label: "多平台发布" },
  ],
  [
    { to: "/collaboration", icon: Users, label: "多人协作" },
    { to: "/llm-router", icon: Network, label: "大模型路由器" },
    { to: "/settings", icon: Settings, label: "全局设置" },
  ],
  [
    { to: "/logs", icon: Terminal, label: "后台日志" },
    { to: "/about", icon: Info, label: "关于软件" },
    { to: "/community", icon: Store, label: "共享社区" },
  ],
];

// 「小π智助」标识下方的本机库入口：点击后弹窗展示列表
const LIBRARY_LINKS = [
  { kind: "skills", label: "技能库", tip: "查看本机已安装的技能库", icon: Library },
  { kind: "packs", label: "专家库", tip: "查看本机已安装的专家团", icon: Boxes },
] as const;

export default function Sidebar({ collapsed, agentState }: { collapsed: boolean; agentState: "closed" | "booting" | "open" | "minimized" }) {
  const location = useLocation();
  const [services, setServices] = useState<Record<string, { status: string; port?: number; managed?: boolean }>>({});
  const [restartingSvc, setRestartingSvc] = useState<string | null>(null);
  const [stoppingSvc, setStoppingSvc] = useState<string | null>(null);
  const [shuttingDownAll, setShuttingDownAll] = useState(false);
  const [restartingBackendAll, setRestartingBackendAll] = useState(false);
  const [piJump, setPiJump] = useState(false);
  const [libraryKind, setLibraryKind] = useState<PickerKind | null>(null);
  const [hiddenRoutes, setHiddenRoutes] = useState<Set<string>>(() => {
    const set = new Set<string>();
    try {
      const raw = JSON.parse(localStorage.getItem("vl_nav_hidden") || "{}");
      Object.entries(raw).forEach(([k, v]) => { if (v) set.add(k); });
    } catch {}
    return set;
  });
  const navItems = NAV_GROUPS;

  useEffect(() => {
    const handler = (e: Event) => {
      const detail = (e as CustomEvent).detail;
      if (detail.key === "nav_icons_visible") {
        document.body.classList.toggle("nav-icons-hidden", !detail.val);
      } else if (typeof detail.key === "string" && detail.key.startsWith("nav_hidden_")) {
        const routeKey = detail.key.replace("nav_hidden_", "");
        setHiddenRoutes(prev => {
          const next = new Set(prev);
          if (detail.val) next.add(routeKey);
          else next.delete(routeKey);
          return next;
        });
      }
    };
    window.addEventListener("vl-ui-change", handler);
    return () => window.removeEventListener("vl-ui-change", handler);
  }, []);

  useEffect(() => {
    if (hiddenRoutes.size === 0) { localStorage.removeItem("vl_nav_hidden"); return; }
    const obj: Record<string, boolean> = {};
    hiddenRoutes.forEach((k) => { obj[k] = true; });
    localStorage.setItem("vl_nav_hidden", JSON.stringify(obj));
  }, [hiddenRoutes]);

  const fetchStatus = useCallback(async () => {
    try {
      const res = await fetch("http://localhost:18001/manager/status");
      const data = await res.json();
      setServices(data);
    } catch {
    }
  }, []);

  const restartService = useCallback(async (endpoint: string, svcKey: string) => {
    setRestartingSvc(svcKey);
    try {
      await fetch(`http://localhost:18001/${endpoint}`, { method: "POST" });
    } catch { /* ignore */ }
    // Poll until service is back up
    let attempts = 0;
    const poll = setInterval(async () => {
      attempts++;
      try {
        const res = await fetch("http://localhost:18001/manager/status");
        const data = await res.json();
        setServices(data);
        if (data[svcKey]?.status === "running") {
          clearInterval(poll);
          setRestartingSvc(null);
        }
      } catch { /* ignore */ }
      if (attempts > 30) {
        clearInterval(poll);
        setRestartingSvc(null);
      }
    }, 1000);
  }, []);

  const stopService = useCallback(async (endpoint: string, svcKey: string) => {
    setStoppingSvc(svcKey);
    try {
      await fetch(`http://localhost:18001/${endpoint}`, { method: "POST" });
    } catch { /* ignore */ }
    // Poll until service is stopped
    let attempts = 0;
    const poll = setInterval(async () => {
      attempts++;
      try {
        const res = await fetch("http://localhost:18001/manager/status");
        const data = await res.json();
        setServices(data);
        if (data[svcKey]?.status === "stopped") {
          clearInterval(poll);
          setStoppingSvc(null);
        }
      } catch { /* ignore */ }
      if (attempts > 20) {
        clearInterval(poll);
        setStoppingSvc(null);
      }
    }, 1000);
  }, []);

  const shutdownAll = useCallback(async () => {
    if (shuttingDownAll) return;
    const confirmed = window.confirm("确认关闭所有端口对应进程，并退出程序吗？");
    if (!confirmed) return;
    setShuttingDownAll(true);
    try {
      await fetch("http://localhost:18001/manager/shutdown-all", { method: "POST" });
    } catch {
      setShuttingDownAll(false);
      return;
    }
    window.setTimeout(() => {
      setShuttingDownAll(false);
    }, 3000);
  }, [shuttingDownAll]);

  const restartBackendAndWorker = useCallback(async () => {
    if (restartingBackendAll) return;
    setRestartingBackendAll(true);
    try {
      // 1) 先硬重启主后端（较快）
      await fetch("http://localhost:18001/manager/restart-main", { method: "POST" }).catch(() => {});
      // 2) 再软重启任务 Worker（在途任务完成后生效，可能耗时较长）
      await fetch("http://localhost:18001/manager/restart-control-plane-worker", { method: "POST" }).catch(() => {});
      fetchStatus();
    } finally {
      // 请求已发出，按钮短暂展示“重启中”后恢复；worker 实际仍在后台软重启
      window.setTimeout(() => setRestartingBackendAll(false), 1500);
    }
  }, [fetchStatus, restartingBackendAll]);

  useEffect(() => {
    fetchStatus();
    const interval = setInterval(fetchStatus, 8000);
    return () => clearInterval(interval);
  }, [fetchStatus]);

  return (
    <>
    <aside
      className={cn(
        "bg-[hsl(var(--surface))] border-r border-[hsl(var(--surface-border))] flex flex-col py-3 relative z-10 transition-all duration-300",
        collapsed ? "w-[60px]" : "w-[11.5rem]"
      )}
    >
      <div className="sidebar-divider mx-3 mb-1 h-[1.5px]" />
      <nav className="flex-1 space-y-0 px-2">
        {navItems.map((group, groupIdx) => {
          const visible = group.filter((item) => !hiddenRoutes.has(item.to.replace("/", "")));
          if (visible.length === 0) return null;
          return (
            <div key={groupIdx}>
              {groupIdx > 0 && (
                <div className="my-2.5 mx-3 flex items-center">
                  <div className="sidebar-divider flex-1 h-[1.5px]" />
                </div>
              )}
              <div className="space-y-0.5">
                {visible.map((item) => {
                  // 回到该标签页上次离开的位置，而不是固定回首页
                  const to = resolveTabLocation(item.to);
                  const active = isTabActive(item.to, location.pathname);
                  return (
                    <NavLink
                      key={item.to}
                      to={to}
                      aria-current={active ? "page" : undefined}
                      className={cn(
                        "group flex items-center gap-3 rounded-xl text-sm font-medium transition-all duration-200 w-full",
                        collapsed ? "justify-center px-0 py-2.5" : "px-3 py-2.5",
                        active
                          ? "bg-sidebar-active text-foreground font-semibold scale-[1.01]"
                          : "text-muted-foreground hover:bg-muted hover:text-foreground"
                      )}
                    >
                      <item.icon
                        className={cn(
                          "sidebar-nav-icon w-[18px] h-[18px] transition-all duration-200 flex-shrink-0",
                          active ? "text-primary" : "group-hover:scale-105"
                        )}
                        strokeWidth={active ? 2.5 : 2}
                      />
                      {!collapsed && <span>{item.label}</span>}
                    </NavLink>
                  );
                })}
              </div>
            </div>
          );
        })}
      </nav>
      {!collapsed && (
        <div className="px-3 py-3 mt-auto space-y-2">
          <button
            onClick={() => {
              if (agentState !== "booting") setPiJump(true);
              window.dispatchEvent(new Event("vl-pi-wake"));
            }}
            className="relative flex w-full flex-col items-center gap-1.5 rounded-lg px-2.5 py-2 text-center"
            title="唤醒小π Agent"
          >
            <span className="relative">
              <img
                src="/imge/pi-lite.png"
                alt="小π智助"
                className={cn(
                  "h-[54px] w-[54px] object-contain drop-shadow-sm transition-transform duration-700 ease-out",
                  agentState === "booting" && "scale-[3] origin-bottom",
                  agentState === "open" && "scale-[1.35]",
                  agentState !== "booting" && piJump && "animate-pi-jump",
                )}
                onAnimationEnd={() => setPiJump(false)}
              />
              {agentState === "booting" && (
                <span className="animate-pi-pop absolute top-full right-0 z-10 mt-1 whitespace-nowrap rounded-lg border border-primary/30 bg-background/95 px-2.5 py-1.5 shadow-xl backdrop-blur">
                  <span className="block text-xs font-semibold">小π启动中....</span>
                  <span className="block text-[10px] text-muted-foreground">就是这么带派</span>
                </span>
              )}
              {(agentState === "open" || agentState === "minimized") && <span className="absolute -right-0.5 -top-0.5 h-2 w-2 rounded-full border-2 border-background bg-[hsl(var(--success))]" />}
            </span>
            <span className="block w-full text-[21px] font-bold bg-gradient-to-r from-purple-500 to-violet-400 bg-clip-text text-transparent">小π智助</span>
          </button>
          {/* 本机库入口：技能库 / 专家库，点击弹窗展示列表 */}
          <div className="grid grid-cols-2 gap-1.5">
            {LIBRARY_LINKS.map((link) => { const Icon = link.icon; return (
              <button
                key={link.kind}
                type="button"
                onClick={() => setLibraryKind(link.kind)}
                title={link.tip}
                className="flex items-center justify-center gap-1 rounded-lg border border-[hsl(var(--surface-border))] bg-background/60 px-2 py-1.5 text-[11px] font-medium text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary"
              >
                <Icon className="h-3.5 w-3.5" />{link.label}
              </button>
            ); })}
          </div>
          {/* 横线：位于 Agent 按钮之下、服务列表之上 */}
          <div className="border-t border-[hsl(var(--surface-border))]" />

          {/* 主后端 */}
          <ServiceRow
            icon={Server}
            label="主后端"
            port={services.main_backend?.port}
            status={services.main_backend?.status}
            restarting={restartingSvc === "main_backend"}
            stopping={stoppingSvc === "main_backend"}
            onRestart={() => restartService("manager/restart-main", "main_backend")}
            onStop={() => stopService("manager/stop-main", "main_backend")}
          />

          {/* Social 后端 */}
          <ServiceRow
            icon={Globe}
            label="Social后端"
            port={services.social_backend?.port}
            status={services.social_backend?.status}
            restarting={restartingSvc === "social_backend"}
            stopping={stoppingSvc === "social_backend"}
            onRestart={() => restartService("manager/restart-social", "social_backend")}
            onStop={() => stopService("manager/stop-social", "social_backend")}
          />

          {/* Social 前端 */}
          <ServiceRow
            icon={Globe}
            label="Social前端"
            port={services.social_frontend?.port}
            status={services.social_frontend?.status}
            restarting={restartingSvc === "social_frontend"}
            stopping={stoppingSvc === "social_frontend"}
            onRestart={() => restartService("manager/restart-social-frontend", "social_frontend")}
            onStop={() => stopService("manager/stop-social-frontend", "social_frontend")}
          />

          {/* Social MCP */}
          <ServiceRow
            icon={Radio}
            label="Social MCP"
            port={services.social_mcp?.port}
            status={services.social_mcp?.status}
            restarting={restartingSvc === "social_mcp"}
            stopping={stoppingSvc === "social_mcp"}
            onRestart={() => restartService("manager/restart-mcp", "social_mcp")}
            onStop={() => stopService("manager/stop-mcp", "social_mcp")}
          />

          {/* LLM Router */}
          <ServiceRow
            icon={Network}
            label="LLM路由"
            port={services.llm_router?.port}
            status={services.llm_router?.status}
            restarting={restartingSvc === "llm_router"}
            stopping={stoppingSvc === "llm_router"}
            onRestart={() => restartService("manager/restart-llm-router", "llm_router")}
            onStop={() => stopService("manager/stop-llm-router", "llm_router")}
          />

          {/* AI剪辑台（OpenChatCut，独立 Node 进程，端口来自「AI剪辑台」设置） */}
          <ServiceRow
            icon={Clapperboard}
            label="AI剪辑台"
            port={services.openchatcut?.port}
            status={services.openchatcut?.status}
            restarting={restartingSvc === "openchatcut"}
            stopping={stoppingSvc === "openchatcut"}
            onRestart={() => restartService("manager/restart-openchatcut", "openchatcut")}
            onStop={() => stopService("manager/stop-openchatcut", "openchatcut")}
          />

          <button
            type="button"
            onClick={restartBackendAndWorker}
            disabled={restartingBackendAll}
            className={cn(
              "flex h-9 w-full items-center justify-center gap-2 whitespace-nowrap rounded-lg border text-[12px] font-semibold leading-none transition-colors",
              "border-primary/40 bg-primary/10 text-primary hover:bg-primary/15",
              "disabled:cursor-not-allowed disabled:opacity-60"
            )}
            title="同时重启主后端与任务 Worker（Worker 为软重启，在途任务完成后生效）"
          >
            <RefreshCw className={cn("h-3.5 w-3.5", restartingBackendAll && "animate-spin")} />
            {restartingBackendAll ? "重启中..." : "一键重启后端"}
          </button>

          <div className="flex items-center gap-1.5 pt-1">
            <button
              type="button"
              onClick={fetchStatus}
              className="flex h-8 flex-1 items-center justify-center gap-1.5 whitespace-nowrap rounded-lg border border-[hsl(var(--surface-border))] px-2 text-[11px] font-medium leading-none text-muted-foreground transition-all duration-200 hover:bg-secondary hover:text-foreground"
              title="刷新所有状态"
            >
              <RefreshCw className="h-3 w-3" />
              刷新
            </button>
            <button
              type="button"
              onClick={shutdownAll}
              disabled={shuttingDownAll}
              className={cn(
                "flex h-8 flex-1 items-center justify-center whitespace-nowrap rounded-lg border px-2 text-[10px] font-medium leading-none transition-colors",
                "border-destructive/35 bg-destructive/10 text-destructive hover:bg-destructive/15",
                "disabled:cursor-not-allowed disabled:opacity-60"
              )}
              title="关闭所有端口进程并退出程序"
            >
              {shuttingDownAll ? "关闭中..." : "关闭所有端口"}
            </button>
          </div>
        </div>
      )}
      {collapsed && (
        <>
        <button
          onClick={() => {
            if (agentState !== "booting") setPiJump(true);
            window.dispatchEvent(new Event("vl-pi-wake"));
          }}
          className="relative mx-auto mb-3 grid h-[54px] w-[54px] place-items-center rounded-md bg-primary/10"
          title="唤醒小π Agent"
        >
          <img
            src="/imge/pi-lite.png"
            alt="小π智助"
            className={cn(
              "h-[42px] w-[42px] object-contain transition-transform duration-700 ease-out",
              agentState === "booting" && "scale-[3] origin-bottom",
              agentState === "open" && "scale-[1.35]",
              agentState !== "booting" && piJump && "animate-pi-jump",
            )}
            onAnimationEnd={() => setPiJump(false)}
          />
          {agentState === "booting" && (
            <span className="animate-pi-pop absolute top-full right-0 z-10 mt-1 whitespace-nowrap rounded-lg border border-primary/30 bg-background/95 px-2.5 py-1.5 shadow-xl backdrop-blur">
              <span className="block text-xs font-semibold">小π启动中....</span>
              <span className="block text-[10px] text-muted-foreground">就是这么带派</span>
            </span>
          )}
          {(agentState === "open" || agentState === "minimized") && <span className="absolute -right-0.5 -top-0.5 h-2 w-2 rounded-full border-2 border-background bg-[hsl(var(--success))]" />}
        </button>
        {/* 折叠态：本机库入口（图标按钮），仅在侧边栏折叠时渲染 */}
        <div className="mb-3 flex flex-col items-center gap-1">
          {LIBRARY_LINKS.map((link) => { const Icon = link.icon; return (
            <button
              key={link.kind}
              type="button"
              onClick={() => setLibraryKind(link.kind)}
              title={link.tip}
              className="grid h-8 w-8 place-items-center rounded-lg border border-[hsl(var(--surface-border))] bg-background/60 text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary"
            >
              <Icon className="h-4 w-4" />
            </button>
          ); })}
        </div>
        </>
      )}
      </aside>
      <SkillMcpPickerDialog
        kind={libraryKind ?? "skills"}
        open={libraryKind !== null}
        selected={[]}
        label={libraryKind === "packs" ? "专家团" : "可调用 Skill"}
        onConfirm={() => setLibraryKind(null)}
        onClose={() => setLibraryKind(null)}
      />
    </>
    );
  }

function ServiceRow({
  icon: Icon,
  label,
  port,
  status,
  restarting,
  stopping,
  onRestart,
  onStop,
}: {
  icon: any;
  label: string;
  port?: number;
  status?: string;
  restarting: boolean;
  stopping: boolean;
  onRestart: () => void;
  onStop: () => void;
}) {
  const isRunning = status === "running";

  return (
    <div className="flex items-center gap-1.5">
      <Icon className="w-3 h-3 text-muted-foreground flex-shrink-0" />
      <span className="text-[11px] text-muted-foreground flex-shrink-0">{label}</span>
      <span className={cn(
        "w-1.5 h-1.5 rounded-full flex-shrink-0",
        status === undefined ? "bg-warning animate-pulse" :
        isRunning ? "bg-success" : "bg-destructive"
      )} />
      <span className="text-[10px] text-muted-foreground font-mono ml-auto">
        :{port || "?"}
      </span>
      <button
        onClick={onStop}
        disabled={stopping || !isRunning}
        className="flex-shrink-0 w-5 h-5 rounded flex items-center justify-center hover:bg-destructive/15 text-muted-foreground hover:text-destructive transition-colors disabled:opacity-40"
        title={`关闭 ${label}`}
      >
        <Power className={cn("w-2.5 h-2.5", stopping && "animate-pulse text-destructive")} />
      </button>
      <button
        onClick={onRestart}
        disabled={restarting}
        className="flex-shrink-0 w-5 h-5 rounded flex items-center justify-center hover:bg-secondary text-muted-foreground hover:text-foreground transition-colors disabled:opacity-50"
        title={`重启 ${label}`}
      >
        <RefreshCw className={cn("w-2.5 h-2.5", restarting && "animate-pulse text-warning")} />
      </button>
    </div>
  );
}
