import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  AlertOctagon,
  BookOpen,
  Code2,
  Hexagon,
  KeyRound,
  Laptop,
  LayoutGrid,
  PlayCircle,
  Plus,
  Settings,
  ShieldCheck,
  X,
} from "lucide-react";
import { AppsCatalogView } from "./components/AppsCatalogView";
import { ApprovalsView } from "./components/ApprovalsView";
import { InsightsView } from "./components/InsightsView";
import { OnboardingModal } from "./components/OnboardingModal";
import { SettingsView } from "./components/SettingsView";
import { TutorialDrawer } from "./components/TutorialDrawer";
import { WorkspaceView } from "./components/WorkspaceView";
import { api } from "./lib/api";
import { tr } from "./lib/i18n";
import type {
  AppKind,
  AuditBundleItem,
  DesktopAppProfile,
  FeedItem,
  HealthInfo,
  Lang,
  LedgerData,
  NavSection,
  OverviewData,
  PendingInterrupt,
  RunHistoryItem,
  SettingsPayload,
  TargetSystemProfile,
} from "./types";

export default function App() {
  const [lang, setLang] = useState<Lang>(() => {
    const saved = localStorage.getItem("beebridge_lang");
    return saved === "en" ? "en" : "zh";
  });
  const [nav, setNav] = useState<NavSection>("apps");
  const [selectedKind, setSelectedKind] = useState<AppKind>("web");
  const [selectedProfileId, setSelectedProfileId] = useState<string>("dolibarr-erp-sync");

  const [onboardingKind, setOnboardingKind] = useState<AppKind | null>(null);
  const [tutorialOpen, setTutorialOpen] = useState(false);

  // Auth & WS
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [settingsPayload, setSettingsPayload] = useState<SettingsPayload | null>(null);
  const [apiKeyInput, setApiKeyInput] = useState(() => sessionStorage.getItem("beebridge_console_api_key") || "");
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [authVerified, setAuthVerified] = useState(false);
  const [authErr, setAuthErr] = useState("");
  const [wsConnected, setWsConnected] = useState(false);
  const localDesktopRef = useRef(false);

  // Data state
  const [webProfiles, setWebProfiles] = useState<TargetSystemProfile[]>([]);
  const [desktopProfiles, setDesktopProfiles] = useState<DesktopAppProfile[]>([]);
  const [desktopSupported, setDesktopSupported] = useState(true);
  const [totalToolsCount, setTotalToolsCount] = useState(0);
  const [overview, setOverview] = useState<OverviewData | null>(null);
  const [ledger, setLedger] = useState<LedgerData | null>(null);
  const [runs, setRuns] = useState<RunHistoryItem[]>([]);
  const [pendingApprovals, setPendingApprovals] = useState<PendingInterrupt[]>([]);
  const [auditBundles, setAuditBundles] = useState<AuditBundleItem[]>([]);
  const [auditValid, setAuditValid] = useState(true);
  const [auditTotal, setAuditTotal] = useState(0);
  const [ecosystem, setEcosystem] = useState<Record<string, unknown> | null>(null);
  const [benchmarks, setBenchmarks] = useState<Record<string, unknown> | null>(null);
  const [skillVersion, setSkillVersion] = useState("1.0.0");

  // Live stream state
  const [liveProdB64, setLiveProdB64] = useState("");
  const [liveTwinB64, setLiveTwinB64] = useState("");
  const [roleStatuses, setRoleStatuses] = useState<Record<string, string>>({});
  const [feed, setFeed] = useState<FeedItem[]>([]);
  const [runFailure, setRunFailure] = useState<{
    id: string;
    message: string;
    profileId: string;
    ts: string;
  } | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const selectedProfileRef = useRef<string>(selectedProfileId);
  selectedProfileRef.current = selectedProfileId;

  // Switching apps: immediately drop the previous app's screenshots so a stale
  // frame is never shown for the newly selected application.
  useEffect(() => {
    setLiveProdB64("");
    setLiveTwinB64("");
  }, [selectedKind, selectedProfileId]);

  useEffect(() => {
    localStorage.setItem("beebridge_lang", lang);
  }, [lang]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const urlKey = (params.get("api_key") || params.get("token") || "").trim();
    if (urlKey) {
      sessionStorage.setItem("beebridge_console_api_key", urlKey);
      api.setApiKey(urlKey);
      setApiKeyInput(urlKey);
      try {
        params.delete("api_key");
        params.delete("token");
        const nextQs = params.toString();
        window.history.replaceState(
          null,
          "",
          window.location.pathname + (nextQs ? `?${nextQs}` : "") + window.location.hash
        );
      } catch {
        // ignore history error
      }
    } else {
      const saved = sessionStorage.getItem("beebridge_console_api_key") || "";
      if (saved) api.setApiKey(saved);
    }
    api.setUnauthorizedHandler(() => {
      if (localDesktopRef.current) return;
      setAuthVerified(false);
      setAuthModalOpen(true);
    });
  }, []);

  const reloadSettings = useCallback(async () => {
    try {
      const s = await api.getSettings();
      setSettingsPayload(s);
      if (s.local_desktop_mode) {
        localDesktopRef.current = true;
      }
    } catch {
      // ignore if endpoint temporarily unavailable
    }
  }, []);

  const refreshAll = useCallback(async () => {
    const requestedProfileId = selectedProfileId;
    const isStale = () => selectedProfileRef.current !== requestedProfileId;
    try {
      const [webRes, deskRes, ovRes, appRes, audRes, ecoRes, benchRes, runsRes, settingsRes] =
        await Promise.all([
          api.getWebProfiles(),
          api.getDesktopProfiles(),
          api.getOverview(selectedKind === "web" ? selectedProfileId : undefined),
          api.getApprovals(),
          api.getAuditBundles(40),
          api.getEcosystemTelemetry(),
          api.getBenchmarks(),
          api.getRuns(selectedProfileId, 30),
          api.getSettings().catch(() => null),
        ]);
      setWebProfiles(webRes.profiles || []);
      setDesktopProfiles(deskRes.profiles || []);
      setDesktopSupported(Boolean(deskRes.desktop_supported));
      setTotalToolsCount(
        (webRes.mcp_tools?.length || 0) + (deskRes.mcp_tools?.length || 0)
      );
      setPendingApprovals(appRes.items || []);
      setAuditBundles(audRes.items || []);
      setAuditValid(Boolean(audRes.audit_chain_valid));
      setAuditTotal(Number(audRes.total || 0));
      setEcosystem(ecoRes);
      setBenchmarks(benchRes);
      if (settingsRes) {
        setSettingsPayload(settingsRes);
        if (settingsRes.local_desktop_mode) {
          localDesktopRef.current = true;
        }
      }
      // Guard against stale async responses after the user switched apps.
      if (isStale()) return;
      setOverview(ovRes);
      setRuns(runsRes.items || []);
      if (ovRes.active_roles) setRoleStatuses(ovRes.active_roles);
      if (ovRes.latest_prod_screenshot_b64 && ovRes.latest_prod_screenshot_b64.length > 1000) {
        setLiveProdB64(ovRes.latest_prod_screenshot_b64);
      }
      if (ovRes.latest_twin_som_screenshot_b64 && ovRes.latest_twin_som_screenshot_b64.length > 1000) {
        setLiveTwinB64(ovRes.latest_twin_som_screenshot_b64);
      }
      if (selectedKind === "web") {
        const [ledRes, skRes] = await Promise.all([
          api.getLiveLedger(selectedProfileId),
          api.getCurrentSkill(selectedProfileId).catch(() => null),
        ]);
        if (isStale()) return;
        setLedger(ledRes);
        if (skRes?.skill?.version) setSkillVersion(skRes.skill.version);
      } else {
        setLedger(null);
      }
    } catch {
      // Handled by unauthorized handler or offline state
    }
  }, [selectedKind, selectedProfileId]);

  const connectWs = useCallback(() => {
    if (wsRef.current && wsRef.current.readyState <= WebSocket.OPEN) return;
    try {
      const proto = window.location.protocol === "https:" ? "wss" : "ws";
      const token = api.getApiKey();
      const qs = token ? `?api_key=${encodeURIComponent(token)}` : "";
      const ws = new WebSocket(`${proto}://${window.location.host}/ws/events${qs}`);
      wsRef.current = ws;
      ws.onopen = () => setWsConnected(true);
      ws.onclose = (ev) => {
        wsRef.current = null;
        setWsConnected(false);
        if (ev.code === 4401 && !localDesktopRef.current) {
          setAuthVerified(false);
          setAuthModalOpen(true);
        }
      };
      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data) as { event_type?: string; data?: Record<string, unknown> };
          if (!msg.event_type || msg.event_type === "pong") return;
          const d = msg.data || {};
          const currentSelected = selectedProfileRef.current;
          const evProfileId =
            msg.event_type === "init"
              ? String(d.active_profile_id || "")
              : String(d.profile_id || "");
          const screenshotsAllowed =
            msg.event_type === "init"
              ? evProfileId === currentSelected
              : !evProfileId || evProfileId === currentSelected;
          if (d.active_roles && typeof d.active_roles === "object") {
            setRoleStatuses(d.active_roles as Record<string, string>);
          } else if (typeof d.role === "string") {
            setRoleStatuses((prev) => ({
              ...prev,
              [String(d.role)]: String(d.role_status || d.status || "RUNNING"),
            }));
          }
          if (
            screenshotsAllowed &&
            typeof d.screenshot_b64 === "string" &&
            d.screenshot_b64.length > 1000
          ) {
            setLiveProdB64(d.screenshot_b64);
          }
          if (
            screenshotsAllowed &&
            typeof d.som_screenshot_b64 === "string" &&
            d.som_screenshot_b64.length > 1000
          ) {
            setLiveTwinB64(d.som_screenshot_b64);
          }
          if (msg.event_type === "run_failed") {
            const errText = String(
              d.error || d.reason || d.message || "Run failed (no error detail provided)"
            );
            setRunFailure({
              id: `${Date.now()}-${Math.random()}`,
              message: errText,
              profileId: evProfileId,
              ts: new Date().toLocaleTimeString(),
            });
          }
          if (msg.event_type !== "init") {
            const text =
              String(
                d.error || d.reason || d.action || d.event || d.idempotency_key || msg.event_type
              ) +
              (d.audit_sha256 ? ` · ${String(d.audit_sha256).slice(0, 18)}…` : "");
            setFeed((prev) => [
              {
                id: `${Date.now()}-${Math.random()}`,
                ts: new Date().toLocaleTimeString(),
                role: String(d.role || d.from_role || "leader"),
                event_type: msg.event_type || "",
                message: text,
              },
              ...prev.slice(0, 49),
            ]);
          }
          if (
            ["run_completed", "run_failed", "interrupt_pending", "interrupt_resumed", "saga_rolled_back", "profile_imported", "desktop_profile_saved"].includes(
              msg.event_type
            )
          ) {
            refreshAll();
          }
        } catch {
          // ignore malformed ws message
        }
      };
    } catch {
      setWsConnected(false);
    }
  }, [refreshAll]);

  // Bootstrap health + auth check
  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const h = await api.getHealth();
        if (!active) return;
        setHealth(h);
        if (h.local_desktop_mode) {
          localDesktopRef.current = true;
        }
        if (h.local_desktop_mode || h.public_demo_mode || !h.auth_required) {
          setAuthVerified(true);
          setAuthModalOpen(false);
          connectWs();
          await refreshAll();
        } else if (api.getApiKey()) {
          try {
            await api.verifyAuth();
            if (!active) return;
            setAuthVerified(true);
            connectWs();
            await refreshAll();
          } catch {
            if (active) setAuthModalOpen(true);
          }
        } else {
          setAuthModalOpen(true);
        }
      } catch {
        // Backend offline
      }
    })();
    return () => {
      active = false;
    };
  }, [connectWs, refreshAll]);

  useEffect(() => {
    if (authVerified) {
      refreshAll();
    }
  }, [authVerified, selectedKind, selectedProfileId, refreshAll]);

  const handleAuthSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setAuthErr("");
    try {
      await api.verifyAuth(apiKeyInput.trim());
      api.setApiKey(apiKeyInput.trim());
      sessionStorage.setItem("beebridge_console_api_key", apiKeyInput.trim());
      setAuthVerified(true);
      setAuthModalOpen(false);
      connectWs();
      await refreshAll();
    } catch (err) {
      setAuthErr(err instanceof Error ? err.message : "Invalid API Key");
    }
  };

  const openTargetInWorkspace = (kind: AppKind, profileId: string) => {
    setSelectedKind(kind);
    setSelectedProfileId(profileId);
    setNav("workspace");
  };

  const localDesktopMode = Boolean(health?.local_desktop_mode || settingsPayload?.local_desktop_mode);
  const developerMode = Boolean(settingsPayload?.settings?.developer_mode ?? false);
  const browserMode =
    settingsPayload?.settings?.browser_mode || health?.browser_mode || "visible_persistent";
  const browserChannel = settingsPayload?.settings?.browser_channel || "";
  const cdpConnected = Boolean(settingsPayload?.cdp_status?.connected ?? false);
  const highAmountThreshold = settingsPayload?.settings?.high_amount_threshold ?? 50000;

  const toggleDeveloperModeQuick = async () => {
    const nextVal = !developerMode;
    setSettingsPayload((prev) =>
      prev
        ? {
            ...prev,
            settings: {
              ...prev.settings,
              developer_mode: nextVal,
            },
          }
        : prev
    );
    try {
      const updated = await api.updateSettings({ developer_mode: nextVal });
      if (updated && updated.settings) {
        setSettingsPayload(updated);
      } else {
        await reloadSettings();
      }
    } catch {
      await reloadSettings();
    }
  };

  const navItems: Array<{
    id: NavSection;
    label: string;
    icon: React.ComponentType<{ className?: string }>;
    badge?: number;
  }> = [
    {
      id: "apps",
      label: developerMode
        ? tr(lang, "应用目录", "Applications")
        : tr(lang, "应用列表", "Apps"),
      icon: LayoutGrid,
    },
    {
      id: "workspace",
      label: developerMode
        ? tr(lang, "任务工作台", "Workspace")
        : tr(lang, "工作台", "Workspace"),
      icon: PlayCircle,
    },
    {
      id: "approvals",
      label: developerMode
        ? tr(lang, "审批中心", "Approvals")
        : tr(lang, "待确认", "Approvals"),
      icon: ShieldCheck,
      badge: pendingApprovals.length,
    },
    {
      id: "insights",
      label: developerMode
        ? tr(lang, "审计与遥测", "Insights")
        : tr(lang, "审计记录", "Audit Logs"),
      icon: Activity,
    },
    {
      id: "settings",
      label: tr(lang, "设置", "Settings"),
      icon: Settings,
    },
  ];

  return (
    <div className="flex h-screen overflow-hidden bg-[#f6f7f9] text-slate-900">
      {/* Left Navigation Sidebar */}
      <aside className="hidden w-52 shrink-0 flex-col border-r border-slate-200/90 bg-[#fbfbfc] md:flex">
        <div className="flex h-12 items-center gap-2.5 border-b border-slate-200/70 px-3.5">
          <div className="flex h-7 w-7 items-center justify-center rounded-md bg-slate-900 text-white">
            <Hexagon className="h-3.5 w-3.5" />
          </div>
          <div className="min-w-0">
            <div className="flex items-baseline gap-1.5">
              <span className="text-[13px] font-semibold tracking-tight text-slate-900">BeeBridge</span>
              <span className="font-mono text-[10px] text-slate-400">v4.1</span>
            </div>
            <div className="truncate text-[10px] text-slate-400">
              {developerMode
                ? "MCP Gateway"
                : tr(lang, "桌面与网页自动化", "Web & Desktop")}
            </div>
          </div>
        </div>

        <nav className="flex-1 space-y-0.5 p-2">
          {navItems.map((item) => {
            const Icon = item.icon;
            const active = nav === item.id;
            return (
              <button
                key={item.id}
                data-testid={`nav-${item.id}`}
                type="button"
                onClick={() => setNav(item.id)}
                className={`flex w-full items-center justify-between rounded-md px-2.5 py-1.5 text-[13px] transition ${
                  active
                    ? "bg-white font-semibold text-slate-900 shadow-2xs ring-1 ring-slate-200/90"
                    : "font-medium text-slate-600 hover:bg-slate-200/50 hover:text-slate-900"
                }`}
              >
                <span className="flex items-center gap-2">
                  <Icon className={`h-4 w-4 ${active ? "text-slate-900" : "text-slate-400"}`} />
                  {item.label}
                </span>
                {item.badge !== undefined && item.badge > 0 && (
                  <span className="rounded bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold tabular-nums text-amber-800">
                    {item.badge}
                  </span>
                )}
              </button>
            );
          })}
        </nav>

        {/* Sidebar Footer Tutorial Trigger */}
        <div className="border-t border-slate-200/70 p-2">
          <button
            data-testid="open-tutorial-btn"
            type="button"
            onClick={() => setTutorialOpen(true)}
            className="flex w-full items-center justify-between rounded-md px-2.5 py-1.5 text-xs font-medium text-slate-600 transition hover:bg-slate-200/50 hover:text-slate-900"
          >
            <span className="flex items-center gap-2">
              <BookOpen className="h-3.5 w-3.5 text-slate-400" />
              {tr(lang, "演练沙箱", "Sandbox Demo")}
            </span>
            <span className="text-[10px] text-slate-400">
              {tr(lang, "教程", "Guide")}
            </span>
          </button>
        </div>
      </aside>

      {/* Main Content Area */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* Clean Top Header */}
        <header className="flex h-12 shrink-0 items-center justify-between border-b border-slate-200/90 bg-white px-4 lg:px-5">
          <div className="flex items-center gap-3">
            <span className="text-sm font-semibold text-slate-900">
              {navItems.find((x) => x.id === nav)?.label}
            </span>
            <span className="inline-flex items-center gap-1.5 text-xs text-slate-500">
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  wsConnected ? "bg-emerald-500" : "bg-slate-300"
                }`}
              />
              {wsConnected ? tr(lang, "已连接", "Connected") : tr(lang, "未连接", "Offline")}
            </span>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={toggleDeveloperModeQuick}
              title={tr(
                lang,
                "切换视图（显示/隐藏选择器、正则与底层 MCP 信息）",
                "Toggle view (show/hide selectors, regexes, and MCP schemas)"
              )}
              className={`hidden h-8 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium transition sm:inline-flex ${
                developerMode
                  ? "border-slate-300 bg-slate-100 text-slate-900"
                  : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50 hover:text-slate-900"
              }`}
            >
              <Code2 className="h-3.5 w-3.5 text-slate-500" />
              <span>{developerMode ? tr(lang, "开发者视图", "Dev View") : tr(lang, "简洁视图", "Simple")}</span>
            </button>
            <button
              type="button"
              onClick={() => setOnboardingKind("web")}
              className="inline-flex h-8 items-center gap-1.5 rounded-md bg-slate-900 px-3 text-xs font-medium text-white transition hover:bg-slate-800"
            >
              <Plus className="h-3.5 w-3.5" />
              {developerMode
                ? tr(lang, "接入应用", "Connect App")
                : tr(lang, "添加应用", "Add App")}
            </button>
            <button
              type="button"
              onClick={() => setNav("settings")}
              className="inline-flex h-8 items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 text-xs font-medium text-slate-600 hover:bg-slate-50 md:hidden"
            >
              <Settings className="h-3.5 w-3.5" />
              {tr(lang, "设置", "Settings")}
            </button>
            <button
              type="button"
              onClick={() => setTutorialOpen(true)}
              className="inline-flex h-8 items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 text-xs font-medium text-slate-600 hover:bg-slate-50 md:hidden"
            >
              <BookOpen className="h-3.5 w-3.5 text-slate-500" />
              {tr(lang, "教程", "Demo")}
            </button>
            {localDesktopMode ? (
              <span
                data-testid="local-desktop-badge"
                className="inline-flex h-8 items-center gap-1.5 rounded-md border border-slate-200 bg-slate-50 px-2.5 text-xs font-medium text-slate-600"
                title={tr(lang, "本机桌面直连模式，无需手动输入 API 密钥", "Local Desktop Mode — No manual API key required")}
              >
                <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
                <Laptop className="h-3.5 w-3.5 text-slate-500" />
                {tr(lang, "本机直连", "Local")}
              </span>
            ) : (
              <button
                type="button"
                onClick={() => setAuthModalOpen(true)}
                className={`inline-flex h-8 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium ${
                  authVerified
                    ? "border-slate-200 bg-slate-50 text-slate-700"
                    : "border-amber-300 bg-amber-50 text-amber-800"
                }`}
                title="Console API Key"
              >
                <KeyRound className="h-3.5 w-3.5" />
                {authVerified ? tr(lang, "已鉴权", "Auth") : tr(lang, "鉴权", "Sign In")}
              </button>
            )}
            <button
              type="button"
              onClick={() => setLang(lang === "zh" ? "en" : "zh")}
              className="inline-flex h-8 items-center rounded-md border border-slate-200 bg-white px-2.5 text-xs font-medium text-slate-600 hover:bg-slate-50 hover:text-slate-900"
            >
              {lang === "zh" ? "EN" : "中文"}
            </button>
          </div>
        </header>

        {/* Scrollable Workspace Body */}
        <main className="flex-1 overflow-y-auto p-4 lg:p-5">
          {nav === "apps" && (
            <AppsCatalogView
              lang={lang}
              developerMode={developerMode}
              webProfiles={webProfiles}
              desktopProfiles={desktopProfiles}
              desktopSupported={desktopSupported}
              auditValid={auditValid}
              auditCount={auditTotal}
              totalToolsCount={totalToolsCount}
              onOpenOnboarding={(k) => setOnboardingKind(k)}
              onSelectApp={openTargetInWorkspace}
              onOpenTutorial={() => setTutorialOpen(true)}
              onRefresh={refreshAll}
            />
          )}

          {nav === "workspace" && (
            <WorkspaceView
              lang={lang}
              developerMode={developerMode}
              browserMode={browserMode}
              browserChannel={browserChannel}
              residentBrowserOpen={Boolean(settingsPayload?.resident_browser_status?.open)}
              cdpConnected={cdpConnected}
              highAmountThreshold={highAmountThreshold}
              selectedKind={selectedKind}
              selectedProfileId={selectedProfileId}
              webProfiles={webProfiles}
              desktopProfiles={desktopProfiles}
              overview={overview}
              ledger={ledger}
              runs={runs}
              liveProdB64={liveProdB64}
              liveTwinB64={liveTwinB64}
              roleStatuses={roleStatuses}
              feed={feed}
              pendingInterrupts={pendingApprovals}
              skillVersion={skillVersion}
              onSelectTarget={(k, pid) => {
                setSelectedKind(k);
                setSelectedProfileId(pid);
              }}
              onOpenApprovals={() => setNav("approvals")}
              onOpenOnboarding={(k) => setOnboardingKind(k)}
              onOpenSettings={() => setNav("settings")}
              onReloadSettings={reloadSettings}
              onLocalScreenshots={(p, tw) => {
                if (p) setLiveProdB64(p);
                if (tw) setLiveTwinB64(tw);
              }}
              onRefresh={refreshAll}
            />
          )}

          {nav === "approvals" && (
            <ApprovalsView
              lang={lang}
              pending={pendingApprovals}
              publicDemoMode={Boolean(health?.public_demo_mode)}
              localDesktopMode={localDesktopMode}
              developerMode={developerMode}
              highAmountThreshold={highAmountThreshold}
              onRefresh={refreshAll}
            />
          )}

          {nav === "insights" && (
            <InsightsView
              lang={lang}
              auditValid={auditValid}
              auditTotal={auditTotal}
              bundles={auditBundles}
              ecosystem={ecosystem}
              benchmarks={benchmarks}
              onRefresh={refreshAll}
            />
          )}

          {nav === "settings" && (
            <SettingsView
              lang={lang}
              settingsPayload={settingsPayload}
              onSettingsUpdated={(payload) => setSettingsPayload(payload)}
              onReloadSettings={reloadSettings}
            />
          )}
        </main>
      </div>

      {/* Prominent run failure toast */}
      {runFailure && (
        <div
          role="alert"
          data-testid="run-failed-toast"
          className="fixed top-4 right-4 z-[70] w-full max-w-md rounded-lg border border-rose-200 bg-white p-3.5 shadow-lg ring-1 ring-slate-900/5"
        >
          <div className="flex items-start gap-2.5">
            <AlertOctagon className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
            <div className="min-w-0 flex-1">
              <div className="flex items-center justify-between gap-2">
                <div className="text-xs font-semibold text-slate-900">
                  {tr(lang, "任务执行失败", "Task Run Failed")}
                </div>
                <span className="font-mono text-[10px] tabular-nums text-slate-400">{runFailure.ts}</span>
              </div>
              {runFailure.profileId && (
                <div className="mt-0.5 font-mono text-[11px] text-slate-500">
                  {runFailure.profileId}
                </div>
              )}
              <div className="mt-1 max-h-48 overflow-y-auto text-xs leading-relaxed break-words whitespace-pre-wrap text-rose-700">
                {runFailure.message}
              </div>
            </div>
            <button
              type="button"
              onClick={() => setRunFailure(null)}
              aria-label="Dismiss"
              className="rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      )}

      {/* Onboarding Dual-Track Wizard Modal */}
      {onboardingKind && (
        <OnboardingModal
          lang={lang}
          developerMode={developerMode}
          initialKind={onboardingKind}
          onClose={() => setOnboardingKind(null)}
          onCompleted={async (k, pid) => {
            setOnboardingKind(null);
            await refreshAll();
            openTargetInWorkspace(k, pid);
          }}
        />
      )}

      {/* Tucked-Away Guided Tutorial & Demo Sandbox Drawer */}
      <TutorialDrawer
        lang={lang}
        open={tutorialOpen}
        activeFaults={overview?.active_faults || []}
        onClose={() => setTutorialOpen(false)}
        onJumpToWorkspace={openTargetInWorkspace}
        onLocalScreenshots={(p, tw) => {
          if (p) setLiveProdB64(p);
          if (tw) setLiveTwinB64(tw);
        }}
        onRefresh={refreshAll}
      />

      {/* API Key Auth Modal */}
      {authModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/45 p-4 backdrop-blur-xs"
          onClick={(e) => {
            if (e.target === e.currentTarget && authVerified) setAuthModalOpen(false);
          }}
        >
          <div className="w-full max-w-sm rounded-lg border border-slate-200 bg-white p-5 shadow-xl">
            <div className="flex items-center gap-2 text-slate-900">
              <KeyRound className="h-4 w-4 text-slate-600" />
              <h3 className="text-sm font-semibold">
                {tr(lang, "控制台访问鉴权", "Console Authentication")}
              </h3>
            </div>
            <p className="mt-1.5 text-xs text-slate-500">
              {tr(
                lang,
                "请输入后端 .env 中配置的 OPS_CONSOLE_API_KEY 以启用自动识别、执行与控制面写入。",
                "Enter OPS_CONSOLE_API_KEY from .env to authenticate with the BeeBridge control plane."
              )}
            </p>
            <form onSubmit={handleAuthSubmit} className="mt-4 space-y-3">
              <input
                id="inpConsoleApiKey"
                type="password"
                autoFocus
                required
                value={apiKeyInput}
                onChange={(e) => setApiKeyInput(e.target.value)}
                placeholder="OPS_CONSOLE_API_KEY"
                className="w-full rounded-md border border-slate-200 px-3 py-2 text-xs focus:border-slate-500 focus:outline-none focus:ring-2 focus:ring-slate-900/5"
              />
              {authErr && <div className="text-xs text-rose-600">{authErr}</div>}
              <div className="flex justify-end gap-2 pt-1">
                {authVerified && (
                  <button
                    type="button"
                    onClick={() => setAuthModalOpen(false)}
                    className="rounded-md border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    {tr(lang, "取消", "Cancel")}
                  </button>
                )}
                <button
                  type="submit"
                  className="rounded-md bg-slate-900 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
                >
                  {tr(lang, "验证并进入", "Verify & Continue")}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
