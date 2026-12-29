declare const __BEEBRIDGE_RELEASE__: string;
import { once } from "./lib/catalog";
import { sameTarget } from "./lib/eventScope";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertOctagon, KeyRound, X } from "lucide-react";
import * as icons from "./flash/icons";
import { useDesktopActivity, needsAction } from "./flash/workbench";
import { createDesktopExcel, type ExcelEntry } from "./flash/desktop-excel";
import {OfficeShell,TaskHome,type Jump} from "./components/OfficeShell";
import {OfficeInbox} from "./components/OfficeInbox";
import {BusinessPilot} from "./components/BusinessPilot";
import {NoCode} from "./components/NoCode";
import {noCodeEnabled} from "./lib/noCode";
import {pilotEnabled} from "./lib/businessPilot";
import {OrderBatchView} from "./components/OrderBatchView";
import {PlanSteps} from "./components/PlanSteps";
import {useInbox} from "./lib/useInbox";
import "./office.css";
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
  NavSection,
  OverviewData,
  PendingInterrupt,
  RunHistoryItem,
  SettingsPayload,
  TargetSystemProfile,
} from "./types";

const DesktopExcel = createDesktopExcel(React, api, icons);

export default function App() {
  const [lang, setLang] = useState<Lang>(() => {
    const saved = localStorage.getItem("beebridge_lang");
    return saved === "en" ? "en" : "zh";
  });
  const [nav, changeNav] = useState<NavSection>("inbox");
  const [hash,setHash]=useState(()=>window.location.hash);
  useEffect(()=>{
    const sync=()=>setHash(window.location.hash);
    window.addEventListener("hashchange",sync);
    return ()=>window.removeEventListener("hashchange",sync);
  },[]);
  const [planDirty,setPlanDirty] = useState(false);
  function setNav(next:NavSection) {
    if (nav==="plans" && next!=="plans" && planDirty) {
      if (!window.confirm(tr(lang,"离开流程页将丢弃未保存的修改，继续吗？","Leave Workflows and discard unsaved edits?"))) return;
      setPlanDirty(false);
    }
    if (pilotOpen || noCodeOpen) window.location.hash="";
    changeNav(next);
  }
  const [openDeveloper,setOpenDeveloper] = useState(false);
  const [selectedKind, setSelectedKind] = useState<AppKind>("web");
  const [selectedProfileId, setSelectedProfileId] = useState<string>("");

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
  const [gatewayToolsCount, setGatewayToolsCount] = useState(0);
  const [overview, setOverview] = useState<OverviewData | null>(null);
  const [runs, setRuns] = useState<RunHistoryItem[]>([]);
  const [keyVerified,setKeyVerified]=useState(false);
  const allowOrders=!!health&&(!health.public_demo_mode||keyVerified);
  const scope = health?.console_scope ?? "main";
  const excelEnabled = !!health?.desktop_batches_enabled && allowOrders;
  const activity = useDesktopActivity(React, api, excelEnabled && authVerified, nav);
  const [excelEntry, chooseExcel] = useState<ExcelEntry & { serial: number }>({ serial: 0 });
  const draftExcel = useRef<unknown>(null);
  const [connectedExcel, attachExcel] = useState<{profile:string} | null>(null);
  const [fromExcel, returnExcel] = useState("");
  const [settingsPane, choosePane] = useState(0);
  const openExcel = excelEnabled ? (item: ExcelEntry = {}) => {
    chooseExcel(old => ({serial: old.serial + 1, job:item.job, row:item.row, fresh:!!item.fresh}));
    setNav("excel");
  } : undefined;
  const showPreferences = (index: number) => {
    choosePane(index);
    setOpenDeveloper(false);
    setNav("settings");
  };
  const Inbox = excelEnabled ? TaskHome : OfficeInbox;
  const inbox = useInbox(authVerified, nav, allowOrders && ["main","orders","order-plans"].includes(scope));
  const [sourceErrors,setSourceErrors]=useState<string[]>([]);
  const {pending:pendingApprovals,refresh:refreshPending}=inbox;
  const [orderEntry, setOrderEntry]=useState(0);
  const [jump,setJump]=useState<Jump>();
  const [focusId,setFocusId]=useState<import("./lib/inbox").ApprovalFocus>();
  const [compact,setCompact]=useState(()=>localStorage.getItem("bb_compact")==="1");
  const [auditState,setAuditState]=useState<"loading"|"failed"|"ready">("loading");
  const changeDensity=(next:boolean)=>{setCompact(next);localStorage.setItem("bb_compact",next?"1":"0")};
  const openOrders=(selection?:Jump)=>{if(!allowOrders){setAuthModalOpen(true);return}if(selection||nav!=="orders"){setOrderEntry(x=>x+1);setJump(selection);setNav("orders")}};
  const approvals = (id?: import("./lib/inbox").ApprovalFocus, job?: string) => {
    const row = pendingApprovals.find(a => a.interrupt_id === id)?.payload.desktop_excel_row;
    const batch = row && typeof row === "object" && "batch" in row && row.batch;
    returnExcel(job || (typeof batch === "string" ? batch : ""));
    setFocusId(id);
    void refreshPending(true);
    setNav("approvals");
  };
  const navigate=(to:NavSection)=>{if(to==="approvals")approvals();else setNav(to)};
  const [auditBundles, setAuditBundles] = useState<AuditBundleItem[]>([]);
  const [auditValid, setAuditValid] = useState(false);
  const [auditTotal, setAuditTotal] = useState(0);
  const [ecosystem, setEcosystem] = useState<Record<string, unknown> | null>(null);
  const [benchmarks, setBenchmarks] = useState<Record<string, unknown> | null>(null);
  const [skillVersion, setSkillVersion] = useState("");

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
  const targetKey = JSON.stringify([selectedKind, selectedProfileId]);
  const target = useRef({ kind: selectedKind, id: selectedProfileId, key: targetKey });
  target.current = { kind: selectedKind, id: selectedProfileId, key: targetKey };
  const refreshId = useRef(0);
  const [catalogState, setCatalogState] = useState<"loading" | "ready" | "error">("loading");

  useEffect(() => {
    setSourceErrors([]);
    setLiveProdB64("");
    setLiveTwinB64("");
    setFeed([]);
    setRoleStatuses({});
    setRunFailure(null);
    setOverview(null);
    setRuns([]);

    setSkillVersion("");
  }, [selectedKind, selectedProfileId]);

  useEffect(() => {
    localStorage.setItem("beebridge_lang", lang);
    document.documentElement.lang=lang==="zh"?"zh-CN":"en";
    document.title="BeeBridge "+__BEEBRIDGE_RELEASE__+" — "+tr(lang,"自动化工作台","Automation workspace");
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
      setKeyVerified(false);setAuthVerified(false);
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
      throw new Error(tr(lang,"读取设置失败，未覆盖草稿。","Failed to load settings. Draft preserved."));
    }
  }, [lang]);

  const loadCatalog = useMemo(() => once(async () => {
    setCatalogState(old => old === "ready" ? old : "loading");
    try {
      const [web, desktop] = await Promise.all([api.getWebProfiles(), api.getDesktopProfiles()]);
      setWebProfiles(web.profiles || []);
      setDesktopProfiles(desktop.profiles || []);
      setDesktopSupported(Boolean(desktop.desktop_supported));
      setTotalToolsCount((web.mcp_tools?.length ?? 0) + (desktop.mcp_tools?.length ?? 0));
      setGatewayToolsCount(web.registered_server_tools?.length ?? 0);
      setCatalogState("ready");
      return web.profiles || [];
    } catch {
      setCatalogState("error");
    }
  }), []);

  const refreshAll = useCallback(async () => {
    const { kind, id, key } = target.current;
    const generation = ++refreshId.current;
    const current = () => key === target.current.key && generation === refreshId.current;
    const update = async <T,>(request: Promise<T>, apply: (value: T) => void,source?:string) => {
      try {
        const value = await request;
        if (current()) {apply(value);if(source)setSourceErrors(e=>e.filter(x=>x!==source))}
      } catch {if(current()&&source)setSourceErrors(e=>[...new Set([...e,source])])}
    };
    const catalog = loadCatalog();
    const approvals = refreshPending(true);
    const history = id?update(api.getRuns(id, 30, "latest", kind), value => setRuns(value.items || []),"runs"):undefined;
    const overviewRead=id?update(api.getOverview(id, kind), value => {
      setOverview(value);
      if (value.latest_prod_screenshot_b64) setLiveProdB64(value.latest_prod_screenshot_b64);
      if (value.latest_twin_som_screenshot_b64) setLiveTwinB64(value.latest_twin_som_screenshot_b64);
    },"overview"):undefined;
    void update(api.getAuditBundles(40).catch(err=>{if(current())setAuditState("failed"); throw err}), value => {
      if(!Array.isArray(value.items)||typeof value.audit_chain_valid!=="boolean"||!Number.isSafeInteger(value.total)){setAuditState("failed");return}
      setAuditState("ready");
      setAuditBundles(value.items || []);
      setAuditValid(Boolean(value.audit_chain_valid));
      setAuditTotal(Number(value.total || 0));
    });
    void update(api.getSettings(), value => {
      setSettingsPayload(value);
      if (value.local_desktop_mode) localDesktopRef.current = true;
    });
    void update(api.getBenchmarks(), setBenchmarks);
    void update(api.getEcosystemTelemetry(), setEcosystem);
    if (id && kind === "web") {
      void catalog.then(profiles => {
        if (!current() || !profiles) return;
        if (!profiles.some(profile => profile.profile_id === id)) {
          setSkillVersion("");
          return;
        }
        return update(api.getCurrentSkill(id), r => { if (r.skill?.version) setSkillVersion(r.skill.version); });
      });
    }
    await Promise.all([catalog, history, approvals,overviewRead]);
  }, [loadCatalog,refreshPending]);

  const connectWs = useCallback(() => {
    if (wsRef.current && wsRef.current.readyState <= WebSocket.OPEN) return;
    try {
      const proto = window.location.protocol === "https:" ? "wss" : "ws";
      const token = api.getApiKey();
      const qs = token ? `?api_key=${encodeURIComponent(token)}` : "";
      const ws = new WebSocket(`${proto}://${window.location.host}/ws/events${qs}`);
      wsRef.current = ws;
      ws.onopen = () => {setWsConnected(true);void refreshPending()};
      ws.onclose = (ev) => {
        if(wsRef.current!==ws)return;
        wsRef.current = null;
        setWsConnected(false);
        if (ev.code === 4401 && !localDesktopRef.current) {
          setKeyVerified(false);setAuthVerified(false);
          setAuthModalOpen(true);
        }
      };
      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data) as { event_type?: string; data?: Record<string, unknown> };
          if (!msg.event_type || msg.event_type === "pong") return;
          const d = msg.data || {};
          if (msg.event_type === "init") return;
          const { kind, id } = target.current;
          const evProfileId = String(d.profile_id || "");
          const screenshotsAllowed = sameTarget(kind, id, d);
          if (!screenshotsAllowed) {
            if (["profile_imported", "desktop_profile_saved"].includes(msg.event_type)) void loadCatalog();
            if (["interrupt_pending", "interrupt_resumed"].includes(msg.event_type)) {
              void refreshPending();
            }
            return;
          }
          if(msg.event_type==="run_started"){
            setLiveProdB64(""); setLiveTwinB64(""); setRoleStatuses({});setFeed([]);setRunFailure(null);
          }
          if (typeof d.role === "string" && (d.role_status||d.status)) {
            setRoleStatuses(prev => ({
              ...(msg.event_type === "run_started" ? {} : prev),
              [String(d.role)]: String(d.role_status || d.status),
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
          if (msg.event_type === "run_failed" && d.status !== "INPUT_UNVERIFIED" && d.status !== "NO_MATCH") {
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
                role: String(d.role || d.from_role || ""),
                event_type: msg.event_type || "",
                message: text,
              },
              ...prev.slice(0, 49),
            ]);
          }
          if (
            ["run_completed", "run_failed", "run_unverified", "reconciliation_pending", "audit_pending", "interrupt_pending", "interrupt_resumed", "saga_rolled_back", "profile_imported", "desktop_profile_saved"].includes(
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
  }, [refreshAll, loadCatalog, refreshPending]);

  const healthRequest = useMemo(() => once(() => api.getHealth()), []);
  useEffect(() => {
    let active = true;
    void healthRequest().then(async h => {
      if (!active) return;
      setHealth(h);
      if (h.console_scope === "binding") changeNav("workspace");
      if (h.console_scope === "nocode" && location.hash !== "#nocode") location.hash = "#nocode";
      if (h.console_scope && ["order-plans","transfer","teaching"].includes(h.console_scope)) changeNav("plans");
      if (h.console_scope === "orders") changeNav("orders");
      localDesktopRef.current = !!h.local_desktop_mode;
      if (!h.local_desktop_mode && !h.public_demo_mode && h.auth_required) {
        if (!api.getApiKey()) { setAuthModalOpen(true); return; }
        await api.verifyAuth();
      }
      if (active) { setAuthVerified(true); setAuthModalOpen(false); }
    }).catch(() => {
      if (active) {
        if (api.getApiKey()) setAuthModalOpen(true);
        else setCatalogState("error");
      }
    });
    return () => { active = false; };
  }, [healthRequest]);

  useEffect(() => {
    if (authVerified) {
      if (scope !== "nocode") connectWs();
      void refreshAll();
    }
  }, [authVerified, targetKey, connectWs, refreshAll]);

  useEffect(()=>{
    if(!authVerified || scope==="nocode")return;
    const timer=window.setInterval(()=>{if(!document.hidden && !wsRef.current)connectWs()},6000);
    return ()=>{clearInterval(timer);const ws=wsRef.current;wsRef.current=null;ws?.close()};
  },[authVerified,connectWs]);

  useEffect(()=>{
    if(nav!=="settings") {setOpenDeveloper(false);choosePane(0);}
    if(authVerified&&nav==="insights")void refreshAll();
    document.getElementById("office-main")?.scrollTo(0,0);
  },[nav,authVerified,refreshAll]);

  const handleAuthSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setAuthErr("");
    try {
      await api.verifyAuth(apiKeyInput.trim());
      api.setApiKey(apiKeyInput.trim());
      sessionStorage.setItem("beebridge_console_api_key", apiKeyInput.trim());
      setKeyVerified(true);setAuthVerified(true);
      setAuthModalOpen(false);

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
  const pilotOpen=scope==="main" && pilotEnabled(hash,settingsPayload?.settings?.developer_mode===true,authVerified,health?.public_demo_mode);
  const noCodeOpen=["main","nocode"].includes(scope) && noCodeEnabled(scope==="nocode"?"#nocode":hash,authVerified,health?.public_demo_mode);
  const browserMode =
    settingsPayload?.settings?.browser_mode || health?.browser_mode || "visible_persistent";
  const browserChannel = settingsPayload?.settings?.browser_channel || "";
  const cdpConnected = Boolean(settingsPayload?.cdp_status?.connected ?? false);
  const highAmountThreshold = settingsPayload?.settings?.high_amount_threshold ?? 50000;

  const shortcuts=[
    ...webProfiles.filter(p=>!p.is_builtin_demo).map(p=>({kind:"web" as const,id:p.profile_id,name:p.display_name})),
    ...desktopProfiles.map(p=>({kind:"desktop" as const,id:p.profile_id,name:p.display_name})),
  ];

  return (
    <>
     <OfficeShell scope={scope} activity={activity} openExcel={openExcel} excelEnabled={excelEnabled}
      plansEnabled={health?.plans_enabled !== false} lang={lang} nav={noCodeOpen?"apps":nav} go={navigate} setLang={setLang} add={setOnboardingKind}
      help={()=>setTutorialOpen(true)} auth={()=>setAuthModalOpen(true)} dev={developerMode}
      local={localDesktopMode} connected={wsConnected} authorized={authVerified} apps={shortcuts}
      open={openTargetInWorkspace} orders={openOrders} approve={approvals} batch={inbox.batch} recent={inbox.recent}
      queueCount={inbox.items.length + activity.jobs.filter(needsAction).length} approvals={pendingApprovals} approvalState={inbox.state}
      batchState={inbox.batchState} version={__BEEBRIDGE_RELEASE__}>
      {!authVerified ? <div className="of-wait" role="status">{catalogState==="error"?
        <button onClick={()=>location.reload()}>{tr(lang,"无法连接服务，点击重试","Service unavailable. Retry")}</button>:tr(lang,"正在连接控制台…","Connecting to console…")}</div>:
        noCodeOpen ? <NoCode lang={lang} close={scope==="main"?()=>setNav("apps"):undefined}/> : pilotOpen ? <BusinessPilot lang={lang}/> : <>
          {nav==="excel" && excelEnabled && (
            <DesktopExcel key={excelEntry.serial} lang={lang} entry={excelEntry}
              preferred={selectedKind==="desktop" ? selectedProfileId : ""}
              connect={()=>setOnboardingKind("desktop")} approve={approvals}
              draft={draftExcel} connected={connectedExcel}
              updateActivity={activity.refresh} refreshApprovals={refreshPending}/>
          )}
          {nav==="inbox"&&<Inbox lang={lang} scope={scope} openExcel={openExcel} activity={activity}
           catalogState={catalogState} apps={shortcuts} open={openTargetInWorkspace} settings={showPreferences}
           settingsData={settingsPayload} limit={highAmountThreshold} go={navigate} dev={developerMode} items={inbox.items} batch={inbox.batch}
           recent={inbox.recent} approvals={pendingApprovals} reviews={inbox.reviews} read={inbox.state}
           batchRead={inbox.batchState} chooseBatch={id=>void inbox.reload(id)} retry={()=>{void refreshPending(true);void inbox.reload()}}
           orders={openOrders} approve={approvals} add={setOnboardingKind} help={()=>setTutorialOpen(true)}/>}
          {nav==="orders"&&allowOrders&&<OrderBatchView key={orderEntry} lang={lang} openExcel={openExcel} restricted={scope!=="main"} onClose={()=>setNav(scope==="main"?"workspace":"inbox")} onOpenApprovals={approvals}
           initialSelection={jump} onBatchChange={inbox.received} compact={compact} onCompactChange={changeDensity}/>}
          {nav==="plans" && health?.plans_enabled!==false && <PlanSteps scope={scope} lang={lang} dev={developerMode} onDirty={setPlanDirty}
           settings={()=>{setOpenDeveloper(true);setNav("settings")}} apps={()=>setNav("apps")}
           batch={(batchId,b)=>{if(b)inbox.received(b);openOrders({batchId})}}
           approvals={()=>approvals()} refresh={()=>void refreshAll()}/>}
          {nav === "apps" && (
            <AppsCatalogView
              allowNoCode={noCodeEnabled("#nocode",authVerified,health?.public_demo_mode)}
              catalogState={catalogState}
              onRetry={() => authVerified ? void refreshAll() : window.location.reload()}
              lang={lang}
              developerMode={developerMode}
              webProfiles={webProfiles}
              desktopProfiles={desktopProfiles}
              desktopSupported={desktopSupported}
              auditValid={auditValid}
              auditCount={auditTotal}
              totalToolsCount={totalToolsCount}
              gatewayToolsCount={gatewayToolsCount}
              onOpenOnboarding={(k) => setOnboardingKind(k)}
              onSelectApp={openTargetInWorkspace}
              onOpenTutorial={() => setTutorialOpen(true)}
              onRefresh={refreshAll}
            />
          )}

          {nav==="workspace"&&sourceErrors.length>0&&<div role="alert" className="of-note">
           {tr(lang,"部分数据读取失败，历史或台账可能已过期，请勿据此重投。","Some data failed to load. History or ledger may be stale. Do not resubmit.")} {sourceErrors.join(" · ")}
           <button className="of-link" onClick={refreshAll}>{tr(lang,"刷新","Refresh")}</button></div>}
          {nav === "workspace" && (
            <WorkspaceView
              key={targetKey}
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
              openExcel={openExcel} bindingOnly={scope==="binding"}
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
              onOpenApprovals={approvals}
              onOpenOrders={()=>openOrders()}
              onOpenOnboarding={(k) => setOnboardingKind(k)}
              onOpenSettings={() => setNav("settings")}
              onReloadSettings={reloadSettings}
              onLocalScreenshots={(p, tw) => {
                if (target.current.key !== targetKey) return;
                if (p) setLiveProdB64(p);
                if (tw) setLiveTwinB64(tw);
              }}
              onRefresh={refreshAll}
            />
          )}

          {nav==="approvals" && openExcel && fromExcel &&
            <div className="dx-to-excel">
              <button className="of-link" type="button" onClick={()=>openExcel({job:fromExcel})}>
                {tr(lang,"← 返回 Excel 填报批次","← Back to Excel batch")}
              </button>
            </div>}
          {nav === "approvals" && (
            <ApprovalsView openExcel={openExcel} key={JSON.stringify(focusId)} read={inbox.state} reviews={inbox.reviews} focusId={focusId} openOrder={openOrders}
              lang={lang}
              pending={pendingApprovals}
              publicDemoMode={Boolean(health?.public_demo_mode)}
              localDesktopMode={localDesktopMode}
              developerMode={developerMode}
              highAmountThreshold={highAmountThreshold}
              onRefresh={async()=>{await Promise.all([refreshAll(),inbox.reload(undefined,true),activity.refresh()])}}
            />
          )}

          {nav === "insights" && (
            <InsightsView read={auditState}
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
            <SettingsView initialPane={settingsPane} openDeveloper={openDeveloper} compact={compact} setCompact={changeDensity} setLang={setLang}
              lang={lang}
              settingsPayload={settingsPayload}
              onSettingsUpdated={(payload) => setSettingsPayload(payload)}
              onReloadSettings={reloadSettings}
            />
          )}
       </>}
     </OfficeShell>

      {/* Prominent run failure toast */}
      {runFailure && (
        <div
          role="alert"
          data-testid="run-failed-toast"
          className="fixed top-4 right-4 z-[70] w-full max-w-md rounded-2xl border border-rose-300 bg-rose-50 p-4 shadow-2xl ring-1 ring-rose-200"
        >
          <div className="flex items-start gap-3">
            <AlertOctagon className="mt-0.5 h-5 w-5 shrink-0 text-rose-600" />
            <div className="min-w-0 flex-1">
              <div className="flex items-center justify-between gap-2">
                <div className="text-sm font-bold text-rose-900">
                  {tr(lang, "任务执行失败", "Task Run Failed")}
                </div>
                <span className="font-mono text-[10px] text-rose-500">{runFailure.ts}</span>
              </div>
              {runFailure.profileId && (
                <div className="mt-0.5 font-mono text-[11px] text-rose-600">
                  {runFailure.profileId}
                </div>
              )}
              <div className="mt-1.5 max-h-48 overflow-y-auto text-xs leading-relaxed break-words whitespace-pre-wrap text-rose-800">
                {runFailure.message}
              </div>
            </div>
            <button
              type="button"
              onClick={() => setRunFailure(null)}
              aria-label="Dismiss"
              className="rounded-lg p-1 text-rose-400 hover:bg-rose-100 hover:text-rose-700"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>
      )}

      {/* Onboarding Dual-Track Wizard Modal */}
      {authVerified && onboardingKind && (
        <OnboardingModal returnToExcel={nav==="excel"}
          lang={lang}
          developerMode={developerMode}
          initialKind={onboardingKind}
          onClose={() => setOnboardingKind(null)}
          onCompleted={async (k, pid) => {
            setOnboardingKind(null);
            await refreshAll();
            if (nav==="excel" && k==="desktop") {
              setSelectedKind(k);
              setSelectedProfileId(pid);
              attachExcel({profile:pid});
            } else openTargetInWorkspace(k, pid);
          }}
        />
      )}

      {/* Offline bilingual guide */}
      <TutorialDrawer
        lang={lang}
        open={authVerified && tutorialOpen}
        faultsKnown={!!overview&&!sourceErrors.includes("overview")} activeFaults={overview?.active_faults || []}
        onClose={() => setTutorialOpen(false)}
        onRefresh={refreshAll}
      />

      {/* API Key Auth Modal */}
      {authModalOpen && (
        <div
          role="dialog" aria-modal="true" aria-labelledby="auth-heading" className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/40 p-4"
          onClick={(e) => {
            if (e.target === e.currentTarget && authVerified) setAuthModalOpen(false);
          }}
        >
          <div className="w-full max-w-sm rounded-2xl border border-slate-200 bg-white p-6 shadow-2xl">
            <div className="flex items-center gap-2 text-slate-900">
              <KeyRound className="h-5 w-5 text-amber-600" />
              <h3 id="auth-heading" className="text-base font-semibold">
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
                id="inpConsoleApiKey" aria-label="OPS_CONSOLE_API_KEY"
                type="password"
                autoFocus
                required
                value={apiKeyInput}
                onChange={(e) => setApiKeyInput(e.target.value)}
                placeholder="OPS_CONSOLE_API_KEY"
                className="w-full rounded-xl border border-slate-200 px-3.5 py-2.5 text-sm focus:border-amber-500 focus:outline-none"
              />
              {authErr && <div className="text-xs text-rose-600">{authErr}</div>}
              <div className="flex justify-end gap-2 pt-1">
                {authVerified && (
                  <button
                    type="button"
                    onClick={() => setAuthModalOpen(false)}
                    className="rounded-lg border border-slate-200 px-3.5 py-2 text-xs font-medium text-slate-700"
                  >
                    {tr(lang, "取消", "Cancel")}
                  </button>
                )}
                <button
                  type="submit"
                  className="rounded-xl bg-slate-900 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800"
                >
                  {tr(lang, "验证并进入", "Verify & Continue")}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </>
  );
}
