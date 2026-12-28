import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { mergeDraft, compatibleDraft, canRefreshNativePost, nativePostNotice } from "../lib/draft";
import { runLabel } from "../lib/runLabel";
import { fieldObservations } from "../lib/binding";
import { ControlBindingLauncher } from "./ControlBindingView";
import { DesktopHelp } from "./DesktopHelp";
import { DesktopApiSetup } from "./DesktopApiSetup";
import {
  changedDuplicateKeys, desktopRequest, draftScopeChanged, exactTitle, selectableWindow, windowIdentity,
  workflowRequest, importDesktopValues, receiptButton, liveDesktopFields, accessSummary,
  type DesktopDraft, type LiveChoice, type DesktopAccess,
} from "../lib/desktop";
import {
  Camera,
  Check,
  ChevronDown,
  ChevronRight,
  Columns2,
  Copy,
  ExternalLink,
  Eye,
  EyeOff,
  FileCheck2,
  Globe,
  Info,
  Loader2,
  Maximize2,
  Monitor,
  Play,
  Plus,
  RefreshCw,
  Settings,
  ShieldAlert,
  Square,
  Trash2,
  X,
} from "lucide-react";
import { ApiError, api } from "../lib/api";
import { diagnosticText } from "../lib/desktopDiagnostic";
import { closedReviewWarning, desktopReviewId, reviewClosed, reviewUnread, type ReviewResult } from "../lib/desktopReview";
import { ReviewScope } from "./DesktopSaveReview";
import { OrderBatchView } from "./OrderBatchView";
import { WorkspaceDialog } from "./WorkspaceDialog";
import { desktopRescanRequest, formatLedgerAmount, TargetDetails, RoleActivity, twinObservation } from "./WorkspaceDetails";
import { tr } from "../lib/i18n";
import { AuditFacts, ExecutionReportModal, getStatusMeta, isRollback, type ExecutionReportData } from "./ExecutionReportModal";
import type {
  AiEnhancementMeta,
  AppKind,
  DesktopAppProfile,
  DesktopWindowInfo,
  FeedItem,
  FieldReadbackItem,
  FormFieldSpec,
  Lang,
  LedgerData,
  OverviewData,
  PendingInterrupt,
  RunHistoryItem,
  StepTimelineItem,
  TargetSystemProfile,
} from "../types";

interface WorkspaceViewProps {
  lang: Lang;
  developerMode?: boolean;
  browserMode?: string;
  browserChannel?: string;
  residentBrowserOpen?: boolean;
  cdpConnected?: boolean;
  highAmountThreshold?: number;
  selectedKind: AppKind;
  selectedProfileId: string;
  webProfiles: TargetSystemProfile[];
  desktopProfiles: DesktopAppProfile[];
  overview: OverviewData | null;
  ledger: LedgerData | null;
  runs: RunHistoryItem[];
  liveProdB64: string;
  liveTwinB64: string;
  roleStatuses: Record<string, string>;
  feed: FeedItem[];
  pendingInterrupts: PendingInterrupt[];
  skillVersion: string;
  onSelectTarget: (kind: AppKind, profileId: string) => void;
  onOpenApprovals: (id?:import("../lib/inbox").ApprovalFocus) => void;
  onOpenOrders?: () => void;
  onOpenOnboarding: (kind: AppKind) => void;
  onOpenSettings?: () => void;
  onReloadSettings?: () => Promise<void>;
  onLocalScreenshots: (prod?: string, twin?: string) => void;
  onRefresh: () => Promise<void>;
}

const tabs = ["task", "target", "observe", "history", "roles"] as const;
type WorkspaceTab = typeof tabs[number];

function asFieldReadbacks(raw: unknown): FieldReadbackItem[] | undefined {
  if (!Array.isArray(raw)) return undefined;
  return raw.filter((item): item is FieldReadbackItem => Boolean(item && typeof item === "object"));
}

function asStepTimeline(raw: unknown): StepTimelineItem[] | undefined {
  if (!Array.isArray(raw)) return undefined;
  return raw.filter((item): item is StepTimelineItem => Boolean(item && typeof item === "object"));
}

export function buildReportFromResult(
  res: Record<string, unknown>,
  meta: { app_type: AppKind; profile_id: string; app_name: string; goal?: string }
): ExecutionReportData {
  const nested =
    (res.execution_result as Record<string, unknown> | undefined) ||
    (res.result as Record<string, unknown> | undefined) ||
    {};
  const fieldReadbacks =
    asFieldReadbacks(res.field_readbacks) || asFieldReadbacks(nested.field_readbacks);
  const stepTimeline =
    asStepTimeline(res.step_timeline) || asStepTimeline(nested.step_timeline);
  const rawFieldsUpdated =
    (res.fields_updated as Record<string, string> | undefined) ||
    (nested.fields_updated as Record<string, string> | undefined);

  return {
    run_id: typeof res.run_id === "string" ? res.run_id : typeof nested.run_id === "string" ? nested.run_id : undefined,
    review_action_id: desktopReviewId(meta.app_type, res.review_action_id ?? nested.review_action_id),
    review_unread: reviewUnread(res.review_unread ?? nested.review_unread),
    dry_run_dialog_cancel: (res.dry_run_dialog_cancel ?? nested.dry_run_dialog_cancel) === true,
    save_attempted: (res.save_attempted ?? nested.save_attempted) === true,
    business_id: typeof res.business_id === "string" ? res.business_id :
      typeof nested.business_id === "string" ? nested.business_id : undefined,
    root_run_id: typeof res.root_run_id === "string" ? res.root_run_id : undefined,
    decision: typeof res.decision === "string" ? res.decision : undefined,
    amount: typeof res.amount === "number" ? res.amount : undefined,
    profile_id: meta.profile_id,
    app_type: meta.app_type,
    app_name: meta.app_name,
    idempotency_key:
      typeof res.idempotency_key === "string"
        ? res.idempotency_key
        : typeof nested.idempotency_key === "string"
        ? nested.idempotency_key
        : undefined,
    goal: meta.goal || (typeof res.goal === "string" ? res.goal : undefined),
    window_title: typeof res.window_title === "string" ? res.window_title : undefined,
    active_page: String(res.active_page || nested.active_page || ""),
    next_window: String(res.next_window || nested.next_window || ""),
    workflow_steps: Array.isArray(res.workflow_steps) ? res.workflow_steps : undefined,
    status: String(nested.status || res.status || "UNKNOWN"),
    business_state: String(nested.business_state || res.business_state || ""),
    evidence_level: String(nested.evidence_level || res.evidence_level || ""),
    twin_state: String(nested.twin_state || res.twin_state || ""),
    audit_status: String(nested.audit_status || res.audit_status || ""),
    audit_blocked: (nested.audit_blocked ?? res.audit_blocked) === true,
    evidence_v2: (nested.evidence_v2 || res.evidence_v2) as ExecutionReportData["evidence_v2"],
    write_http: typeof res.write_http === "number" ? res.write_http : undefined,
    reconcile_checks: res.reconcile_checks as ExecutionReportData["reconcile_checks"],
    summary:
      typeof res.reason === "string" && res.reason
        ? res.reason
        : typeof res.summary === "string"
        ? res.summary
        : typeof res.message === "string"
        ? res.message
        : typeof nested.summary === "string"
        ? nested.summary
        : typeof nested.message === "string"
        ? nested.message
        : undefined,
    healed: Boolean(res.healed ?? nested.healed),
    latency_ms:
      typeof res.latency_ms === "number"
        ? res.latency_ms
        : typeof res.total_ms === "number"
        ? res.total_ms
        : typeof nested.latency_ms === "number"
        ? nested.latency_ms
        : undefined,
    token_used:
      typeof res.token_used === "number"
        ? res.token_used
        : typeof nested.token_used === "number"
        ? nested.token_used
        : undefined,
    audit_sha256:
      typeof res.audit_sha256 === "string"
        ? res.audit_sha256
        : typeof nested.audit_sha256 === "string"
        ? nested.audit_sha256
        : undefined,
    interrupt_id: typeof res.interrupt_id === "string" ? res.interrupt_id : undefined,
    fields_updated: rawFieldsUpdated,
    field_observations: fieldObservations(res.field_observations ?? nested.field_observations),
    save_verified: res.save_verified == null && nested.save_verified == null ? undefined
      : (res.save_verified ?? nested.save_verified) === true,
    readback_verified: res.readback_verified as ExecutionReportData["readback_verified"],
    suggestions: Array.isArray(res.suggestions) ? res.suggestions.map(String) : undefined,
    menu_command_executed:
      typeof res.menu_command_executed === "string" ? res.menu_command_executed : undefined,
    button_clicked: typeof res.button_clicked === "string" ? res.button_clicked : undefined,
    field_readbacks: fieldReadbacks,
    step_timeline: stepTimeline,
  };
}

// A blocked retry can link to the original fill. It must never inherit its save status.
export function withReviewOutcome(report:ExecutionReportData, result:ReviewResult): ExecutionReportData {
  if (desktopReviewId(report.app_type, report.review_action_id) !== result.action_id) return report;
  if (closedReviewWarning(result)) return {...report, reviewResult:result};
  if (result.status !== "SAVED" && result.status !== "NOT_SAVED") {
    return report.status === "AWAITING_SAVE" ? {...report, reviewResult:result, summary:undefined} : report;
  }
  const linked = {...report, reviewResult:result, review_unread:result.unread};
  if (report.run_id !== result.run_id || report.status === "REVIEW_REQUIRED" ||
      (report.business_id && report.business_id !== result.business_id)) return linked;
  const saved = result.status === "SAVED";
  return {...linked, status:result.status, business_id:result.business_id, business_state:result.status,
    evidence_level:saved ? "DESKTOP_READBACK" : "NONE", save_verified:saved, summary:undefined};
}

function pendingDesktopSave(report: ExecutionReportData | null) {
  return report?.save_attempted === true && !!desktopReviewId(report.app_type, report.review_action_id) &&
    (report.status === "AWAITING_SAVE" || report.status === "REVIEW_REQUIRED") && !reviewClosed(report.reviewResult);
}

// Keep a draft while switching tabs or polling the same target. Never carry fields,
// staged files or a one-time desktop approval into a different application.
export const WorkspaceView: React.FC<WorkspaceViewProps> = props =>
  <TargetWorkspace key={props.selectedKind + ":" + props.selectedProfileId} {...props} />;

const TargetWorkspace: React.FC<WorkspaceViewProps> = ({
  lang,
  developerMode = false,
  browserMode = "visible_persistent",
  browserChannel = "",
  residentBrowserOpen = false,
  cdpConnected = false,
  highAmountThreshold = 50000,
  selectedKind,
  selectedProfileId,
  webProfiles,
  desktopProfiles,
  overview,
  ledger,
  runs,
  liveProdB64,
  liveTwinB64,
  roleStatuses,
  feed,
  pendingInterrupts,
  skillVersion,
  onSelectTarget,
  onOpenApprovals,
  onOpenOrders,
  onOpenOnboarding,
  onOpenSettings,
  onReloadSettings,
  onLocalScreenshots,
  onRefresh,
}) => {
  const [ordersOpen, setOrdersOpen] = useState(false);
  const [tab, setTab] = useState<WorkspaceTab>("task");
  const [query, setQuery] = useState("");
  const [splitViewport, setSplitViewport] = useState(false);
  const activeWeb = selectedKind === "web"
    ? webProfiles.find(p => p.profile_id === selectedProfileId) ?? null : null;
  const activeDesktop = selectedKind === "desktop"
    ? desktopProfiles.find(p => p.profile_id === selectedProfileId) ?? null : null;
  const activeTarget = activeWeb || activeDesktop;
  const tabLabels = {
    task: tr(lang, "任务内容", "Task"), target: tr(lang, "目标信息", "Target"),
    observe: tr(lang, "执行画面", "Screenshots"), history: tr(lang, "运行历史", "History"),
    roles: tr(lang, "协作分工", "Roles"),
  };
  const tabRef = useRef<HTMLDivElement>(null);
  const feedbackRef = useRef<HTMLDivElement>(null);
  const openTab = (name: WorkspaceTab) => {
    setTab(name);
    tabRef.current?.querySelector<HTMLButtonElement>("#ws-tab-" + name)?.focus();
  };
  const panel = (name: WorkspaceTab) => ({
    id: "ws-panel-" + name, role: "tabpanel", "aria-labelledby": "ws-tab-" + name,
    hidden: tab !== name, tabIndex: 0,
  });

  // Web execution state
  const [idemKey, setIdemKey] = useState("");
  const [vendor, setVendor] = useState("");
  const [amount, setAmount] = useState("");
  const [amountChoice, setAmountChoice] = useState<{ id: string; key: string } | null>(null);
  const [taxId, setTaxId] = useState("");
  const [customValues, setCustomValues] = useState<Record<string, string>>({});

  // Desktop execution state
  const [deskGoal, setDeskGoal] = useState("");
  const [deskParams, setDeskParams] = useState<Array<{ key: string; value: string }>>([]);
  const [deskDryRun, setDeskDryRun] = useState(true);
  const [teamEnabled,setTeamEnabled] = useState<boolean | null>(null);
  const [teamRemote,setTeamRemote] = useState(false);
  const [teamLayout,setTeamLayout] = useState(false);
  const [approvalPreview,setApprovalPreview] = useState("");
  const lastApprovalDraft=useRef("");
  const [deskAutoSave, setDeskAutoSave] = useState(false);
  const [dismissNotice, setDismissNotice] = useState(false);
  const [deskReceipt, setDeskReceipt] = useState(false);
  const [importText, setImportText] = useState("");
  const [importNote, setImportNote] = useState("");
  const importVersion = useRef(0);
  const [stepMode, setStepMode] = useState(false);
  const [stepText, setStepText] = useState("");
  const [desktopWindows, setDesktopWindows] = useState<DesktopWindowInfo[]>();
  const [loadingWindows, setLoadingWindows] = useState(false);
  const [targetWindow, setTargetWindow] = useState<DesktopWindowInfo>();
  const [requireScan, setRequireScan] = useState(false);
  const scopedDesktop = activeDesktop && targetWindow ?
    {...activeDesktop, window_title_regex:exactTitle(targetWindow.title)} : activeDesktop;
  const rescanRequest = desktopRescanRequest(activeDesktop, targetWindow);
  const pickingWindow = desktopWindows !== undefined;
  const [probeVersion, setProbeVersion] = useState(0);
  const [live, setLive] = useState<{scope:string; access?:DesktopAccess; choices:LiveChoice[]; local_model?:string;
    remote_model?:string; text_status?:string; vision_status?:string; error?:string}>();
  const probeId = activeDesktop?.profile_id;
  const binding = activeDesktop?.window_binding;
  const scope = JSON.stringify([probeId,binding,probeVersion,
    activeDesktop?.controls.map(c => [c.automation_id,c.control_name,c.action])]);
  const observed = live?.scope === scope && !pickingWindow && !requireScan ? live : undefined;
  useEffect(() => {
    if (!probeId || !binding || pickingWindow || requireScan) {
      setLive(undefined);
      return;
    }
    let keep = true;
    const timer = setTimeout(() => {
      api.liveDesktopChoices(probeId,binding).then(res => {
        if (keep) setLive({...res,scope});
      }).catch(err => {
        if (keep) setLive({scope,choices:[],error:err instanceof ApiError ? err.message :
          tr(lang,"暂时无法读取选项，请核对原窗口。","Cannot read choices. Check the target window.")});
      });
    }, 100);
    return () => { keep=false; clearTimeout(timer); };
  }, [scope,probeId,binding,pickingWindow,requireScan,lang]);
  const autoSave = !stepMode && !deskGoal.trim() && deskAutoSave;
  const receiptName = scopedDesktop ? receiptButton(scopedDesktop) : "";
  const useReceipt = !!receiptName && !stepMode && !deskGoal.trim() && !autoSave && deskReceipt;
  let workflow: ReturnType<typeof workflowRequest> | undefined;
  let stepError = "";
  if (stepMode && scopedDesktop) {
    try { workflow = workflowRequest(scopedDesktop, stepText, deskDryRun, lang); }
    catch (err) { stepError = (err as Error).message; }
  }

  // Common UI state
  const [running, setRunning] = useState(false);
  const [capturing, setCapturing] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [feedbackTitle, setFeedbackTitle] = useState("");
  const [feedbackTone, setFeedbackTone] = useState<"success" | "warn" | "error">("success");
  const [feedbackHints, setFeedbackHints] = useState<string[]>([]);
  const [twinModalOpen, setTwinModalOpen] = useState(false);
  const [lightbox, setLightbox] = useState<"prod" | "twin" | null>(null);
  const [captureMeta, setCaptureMeta] = useState<{
    imageSize?: [number, number];
    dpiScale?: number;
  } | null>(null);
  const [copiedHash, setCopiedHash] = useState("");
  const [latestReport, setLatestReport] = useState<ExecutionReportData | null>(null);
  const [activeReportModal, setActiveReportModal] = useState<ExecutionReportData | null>(null);
  const [launchingCdp, setLaunchingCdp] = useState(false);
  const [cdpNotice, setCdpNotice] = useState("");
  const [openingResident, setOpeningResident] = useState(false);
  const [rediscovering, setRediscovering] = useState(false);
  const [rediscoveringDesk, setRediscoveringDesk] = useState(false);
  const [customMulti, setCustomMulti] = useState<Record<string, string[]>>({});
  const [fileNames, setFileNames] = useState<Record<string, string[]>>({});
  const [uploadingKey, setUploadingKey] = useState("");
  const [showPwd, setShowPwd] = useState<Record<string, boolean>>({});
  const [showPathFallback, setShowPathFallback] = useState<Record<string, boolean>>({});
  const [deskFieldValues, setDeskFieldValues] = useState<DesktopDraft>({});
  const setDeskValue = (key: string, value: string | null) =>
    setDeskFieldValues(prev => ({ ...prev, [key]: value }));
  const [showAdvancedParams, setShowAdvancedParams] = useState(false);
  const [deskMeta, setDeskMeta] = useState<{ ai?: AiEnhancementMeta; skipped?: number } | null>(
    null
  );

  const busy = running || rediscovering || rediscoveringDesk || loadingWindows || !!uploadingKey || capturing || openingResident || launchingCdp;
  const pendingSave = pendingDesktopSave(latestReport) ? latestReport : selectedKind === "desktop" &&
    runs.find(row => row.profile_id === selectedProfileId && pendingDesktopSave(row));
  const loadingChoices = !!binding && !pickingWindow && !requireScan && !observed;
  const desktopBlocked = busy || pickingWindow || requireScan || !!pendingSave || loadingChoices;
  const teamActive = teamEnabled ?? Boolean(observed?.local_model);
  const modelState = (s?:string) => s==="verified"?tr(lang,"已实测","Verified"):s==="failed"?
    tr(lang,"验证失败","Failed"):s==="unconfigured"?tr(lang,"未配置","Not configured"):tr(lang,"未验证","Not verified");
  const teamUnavailable = teamActive && !observed?.local_model && (!observed?.remote_model || !teamRemote);
  const approvalDraft = JSON.stringify([scope,deskGoal,deskParams,deskFieldValues,deskAutoSave,deskReceipt,
    dismissNotice,stepMode,receiptName,teamActive,teamRemote,teamLayout,highAmountThreshold]);
  lastApprovalDraft.current=approvalDraft;
  useLayoutEffect(()=>{setTeamRemote(false);setTeamEnabled(null);setDeskDryRun(true);},[scope]);
  useLayoutEffect(() => {
    setApprovalPreview("");
    if (!deskAutoSave) setDismissNotice(false);
    if (deskGoal.trim() || stepMode || deskAutoSave || !receiptName) setDeskReceipt(false);
    if (deskGoal.trim() || stepMode) setDeskAutoSave(false);
  }, [deskGoal, deskParams, deskFieldValues, deskDryRun, stepMode, targetWindow, deskAutoSave, deskReceipt,
      receiptName, selectedProfileId, scope, teamActive, teamRemote, teamLayout, dismissNotice, highAmountThreshold]);
  useEffect(() => {
    if (!running && (feedback || feedbackTitle)) {
      feedbackRef.current?.scrollIntoView({block: "nearest"});
    }
  }, [feedback, feedbackTitle, running]);

  const targetEntryUrl =
    activeWeb && activeWeb.base_url
      ? `${activeWeb.base_url}${activeWeb.entry_path || ""}`
      : undefined;

  const handleOpenResident = async () => {
    setOpeningResident(true);
    setCdpNotice("");
    try {
      const res = await api.openResidentBrowser({ open_url: targetEntryUrl });
      if (res.ok && browserMode !== "resident") {
        try {
          await api.updateSettings({ browser_mode: "resident" });
        } catch {
          // ignore if demo/read-only environment blocks persisting settings
        }
      }
      setCdpNotice(
        res.message ||
          (res.ok
            ? tr(lang, "已打开常驻可视浏览器，填表完成后页面会保留在屏幕上。", "Resident browser opened; the page stays open after filling.")
            : tr(lang, "打开常驻浏览器失败", "Failed to open resident browser"))
      );
      await onReloadSettings?.();
    } catch (err) {
      setCdpNotice(formatStructuredError(err));
    } finally {
      setOpeningResident(false);
    }
  };

  const handleRediscoverWeb = async () => {
    if (!activeWeb || !targetEntryUrl) return;
    setRediscovering(true);
    setCdpNotice("");
    try {
      const res = await api.discoverWebProfile({
        url: targetEntryUrl,
        profile_id: activeWeb.profile_id,
        display_name: activeWeb.display_name,
        list_path: activeWeb.list_path || undefined,
        capture_screenshot: true,
      });
      const fresh = res.profile;
      if (!canRefreshNativePost(activeWeb, fresh)) {
        setCdpNotice(tr(lang, "提交路径或表单结构已变化，请重新核对并登记应用。",
          "The submission URL or form structure changed. Review and register the app again."));
        return;
      }
      const notice = nativePostNotice(fresh, lang);
      if (notice && !window.confirm(notice)) return;
      const merged: TargetSystemProfile = {
        ...activeWeb,
        native_post_defaults: fresh.native_post_defaults,
        custom_fields: fresh.custom_fields,
        field_selectors: fresh.field_selectors ?? activeWeb.field_selectors,
        form_selector: fresh.form_selector || activeWeb.form_selector,
        submit_button_selector: fresh.submit_button_selector || activeWeb.submit_button_selector,
        skipped_fields: fresh.skipped_fields,
        ai_enhancement: fresh.ai_enhancement,
      };
      await api.updateWebProfile(activeWeb.profile_id, merged);
      if (res.screenshot_b64 && res.screenshot_b64.length > 1000) {
        onLocalScreenshots(res.screenshot_b64, undefined);
      }
      const ai = fresh.ai_enhancement;
      const skippedN = fresh.skipped_fields?.length ?? 0;
      setCdpNotice(
        tr(
          lang,
          `已重新识别 ${fresh.custom_fields.length} 个表单控件` +
            (ai?.enhanced ? ` · ✨ ${ai.model_name || "VLM"} 视觉增强` : "") +
            (skippedN > 0 ? ` · 已忽略 ${skippedN} 个禁用/只读字段` : ""),
          `Re-detected ${fresh.custom_fields.length} form controls` +
            (ai?.enhanced ? ` · ✨ ${ai.model_name || "VLM"} vision-enhanced` : "") +
            (skippedN > 0 ? ` · ${skippedN} disabled/read-only skipped` : "")
        )
      );
      await onRefresh();
    } catch (err) {
      setCdpNotice(formatStructuredError(err));
    } finally {
      setRediscovering(false);
    }
  };

  const handleStageFiles = async (field: FormFieldSpec, input: HTMLInputElement) => {
    const files = Array.from(input.files || []);
    if (files.length === 0) return;
    setUploadingKey(field.key);
    try {
      const res = await api.stageUploadFiles(files);
      if (!res.ok || !res.paths || res.paths.length === 0) {
        throw new Error(tr(lang, "文件上传暂存失败", "File staging failed"));
      }
      if (field.multiple) {
        setCustomMulti((prev) => ({
          ...prev,
          [field.key]: [...(prev[field.key] || []), ...res.paths],
        }));
        setFileNames((prev) => ({
          ...prev,
          [field.key]: [...(prev[field.key] || []), ...(res.filenames || [])],
        }));
      } else {
        setCustomValues((prev) => ({ ...prev, [field.key]: res.paths[0] }));
        setFileNames((prev) => ({
          ...prev,
          [field.key]: [(res.filenames || [])[0] || res.paths[0]],
        }));
      }
    } catch (err) {
      setFeedbackTone("error");
      setFeedbackTitle("");
      setFeedbackHints([]);
      setFeedback(formatStructuredError(err));
    } finally {
      setUploadingKey("");
      input.value = "";
    }
  };

  const clearStagedFile = (field: FormFieldSpec, idx: number) => {
    if (field.multiple) {
      setCustomMulti((prev) => ({
        ...prev,
        [field.key]: (prev[field.key] || []).filter((_, i) => i !== idx),
      }));
      setFileNames((prev) => ({
        ...prev,
        [field.key]: (prev[field.key] || []).filter((_, i) => i !== idx),
      }));
    } else {
      setCustomValues((prev) => ({ ...prev, [field.key]: "" }));
      setFileNames((prev) => ({ ...prev, [field.key]: [] }));
    }
  };

  const loadDesktopWindows = async () => {
    if (!activeDesktop) return;
    setApprovalPreview("");
    setDeskAutoSave(false);
    setTargetWindow(undefined);
    setDesktopWindows([]);
    setLoadingWindows(true);
    try {
      const {windows} = await api.getDesktopWindows();
      setDesktopWindows(windows.filter(w => w.window_pin && selectableWindow(w, windows) &&
        w.process_name.toLowerCase() === activeDesktop.executable_name.toLowerCase()));
    } catch (err) {
      setFeedbackTone("error");
      setFeedbackTitle("");
      setFeedback(formatStructuredError(err));
    } finally {
      setLoadingWindows(false);
    }
  };

  const handleDesktopRediscover = async (newForm = false) => {
    if (!rescanRequest || busy || (pickingWindow && !targetWindow)) return;
    if (newForm && (desktopBlocked || stepMode || deskDryRun)) return;
    setApprovalPreview("");
    setDeskAutoSave(false);
    setRediscoveringDesk(true);
    setFeedbackTone("success");
    setFeedbackTitle("");
    setFeedbackHints([]);
    let ready = "";
    try {
      if (newForm) {
        // New is one explicit action. Never chain a fill or save onto this request.
        setRequireScan(true);
        const reply = await api.newDesktopForm(rescanRequest.profile_id, rescanRequest.title_regex);
        if (reply.status !== "READY") throw new Error(reply.message || tr(lang,
          "未确认表单已打开，请核对原窗口。","Could not verify the new form. Check the original window."));
        clearDesktopDraft();
        setLatestReport(null);
        ready = reply.message || tr(lang, "空白表单已打开。", "Blank form opened.");
      }
      const res = await api.discoverDesktopApp(rescanRequest);
      onLocalScreenshots(res.screenshot_b64, res.som_screenshot_b64);
      extractCaptureMeta(res as unknown as Record<string, unknown>);
      setDeskMeta({
        ai: res.profile?.ai_enhancement,
        skipped: res.profile?.disabled_controls_skipped,
      });
      if (newForm || latestReport?.status === "WINDOW_AMBIGUOUS") setLatestReport(null);
      setTargetWindow(undefined);
      setDesktopWindows(undefined);
      const diagnostic=diagnosticText(res.preview_diagnostic,lang);
      if (diagnostic) setFeedbackTone("error");
      setFeedbackTitle(ready);
      setFeedback(diagnostic ||
        tr(
          lang,
          `已重新识别：${res.profile?.controls?.length ?? res.controls_discovered} 个可用控件 / ${res.menus_discovered} 项菜单`,
          `Re-discovered ${res.profile?.controls?.length ?? res.controls_discovered} usable controls / ${res.menus_discovered} menus`
        )
      );
      await onRefresh();
      setRequireScan(false);
      setProbeVersion(v => v+1);
    } catch (err) {
      setFeedbackTone("error");
      setFeedbackTitle(ready);
      setFeedbackHints([]);
      setFeedback(formatStructuredError(err));
      if (err instanceof ApiError && ["WINDOW_AMBIGUOUS","WINDOW_CHANGED"].includes(err.errorCode)) {
        setRequireScan(true);
        await loadDesktopWindows();
      }
    } finally {
      setRediscoveringDesk(false);
    }
  };

  const handleQuickLaunchCdp = async () => {
    setLaunchingCdp(true);
    setCdpNotice("");
    try {
      const targetUrl =
        activeWeb && activeWeb.base_url
          ? `${activeWeb.base_url}${activeWeb.entry_path || ""}`
          : undefined;
      const res = await api.launchCdpBrowser({
        channel: browserChannel || "auto",
        open_url: targetUrl,
      });
      if (res.ok) {
        try {
          await api.updateSettings({
            browser_mode: "cdp",
            ...(res.cdp_url ? { cdp_url: res.cdp_url } : {}),
          });
        } catch {
          // ignore if demo/read-only environment blocks persisting settings
        }
      }
      setCdpNotice(
        res.ok
          ? res.message
            ? `${res.message} ${tr(lang, "已自动切换至 CDP 接管模式。", "Switched to CDP takeover mode.")}`
            : tr(
                lang,
                `已打开可接管浏览器 (${res.browser || "Edge"})，并自动切换至 CDP 接管模式。`,
                `Launched ${res.browser || "Browser"} and switched to CDP takeover mode.`
              )
          : res.message || tr(lang, "启动可接管浏览器失败", "Failed to launch browser")
      );
      await onReloadSettings?.();
    } catch (err) {
      setCdpNotice(formatStructuredError(err));
    } finally {
      setLaunchingCdp(false);
    }
  };

  const formatStructuredError = (err: unknown): string => {
    if (err instanceof ApiError) {
      if (err.diagnostic) return diagnosticText(err.diagnostic,lang);
      return `[${err.errorCode || `HTTP ${err.status}`}] ${err.message}`;
    }
    return err instanceof Error ? err.message : String(err);
  };

  const extractCaptureMeta = (raw: Record<string, unknown>) => {
    const rawSize = raw.image_size;
    const imageSize: [number, number] | undefined =
      Array.isArray(rawSize) &&
      rawSize.length >= 2 &&
      typeof rawSize[0] === "number" &&
      typeof rawSize[1] === "number" &&
      rawSize[0] > 0 &&
      rawSize[1] > 0
        ? [rawSize[0], rawSize[1]]
        : undefined;
    const dpiScale =
      typeof raw.dpi_scale === "number" && raw.dpi_scale > 0 ? raw.dpi_scale : undefined;
    if (imageSize || dpiScale) {
      setCaptureMeta({ imageSize, dpiScale });
    }
  };

  const formatCaptureBadge = (
    meta: { imageSize?: [number, number]; dpiScale?: number } | null
  ): string => {
    if (!meta) return "";
    const parts: string[] = [];
    if (meta.imageSize) {
      parts.push(`${meta.imageSize[0]}×${meta.imageSize[1]}`);
    }
    if (meta.dpiScale) {
      const s = Number.isInteger(meta.dpiScale)
        ? String(meta.dpiScale)
        : String(Number(meta.dpiScale.toFixed(2)));
      parts.push(`DPI ${s}x`);
    }
    return parts.join(" · ");
  };

  const extractDesktopHints = (res: Record<string, unknown>): string[] => {
    const keys = [
      "suggested_menus",
      "suggested_buttons",
      "suggestions",
      "hints",
      "available_menus",
      "available_buttons",
    ];
    const out: string[] = [];
    const seen = new Set<string>();
    for (const k of keys) {
      const val = res[k];
      if (Array.isArray(val)) {
        for (const item of val) {
          if (typeof item === "string" && item.trim() && !seen.has(item.trim())) {
            seen.add(item.trim());
            out.push(item.trim());
          }
        }
      }
    }
    return out.slice(0, 8);
  };

  const previousProfile = useRef<typeof activeWeb>(null);
  useEffect(() => {
    const old = previousProfile.current;
    const prior = old?.profile_id === activeWeb?.profile_id ? old?.custom_fields ?? [] : [];
    const fields = activeWeb?.custom_fields ?? [];
    previousProfile.current = activeWeb;
    setCustomValues(prev => mergeDraft(compatibleDraft(prev, fields, prior), fields));
    setCustomMulti(prev => compatibleDraft(prev, fields, prior));
    setFileNames(prev => compatibleDraft(prev, fields, prior));
    setShowPwd(prev => compatibleDraft(prev, fields, prior));
    setShowPathFallback(prev => compatibleDraft(prev, fields, prior));
  }, [activeWeb?.profile_id, activeWeb?.custom_fields]);

  const previousDesktop = useRef<typeof activeDesktop>(null);
  const clearDesktopDraft = () => {
    importVersion.current++;
    setImportText("");
    setImportNote("");
    setDeskReceipt(false);
    setDeskParams([]);
    setDeskGoal("");
    setApprovalPreview("");
    setDeskAutoSave(false);
    setDeskFieldValues({});
  };
  useLayoutEffect(() => {
    const prior = previousDesktop.current;
    previousDesktop.current = activeDesktop;
    if (!activeDesktop) return;
    if (prior?.profile_id !== activeDesktop.profile_id) {
      clearDesktopDraft();
      setTargetWindow(undefined);
      setDesktopWindows(undefined);
      setStepMode(false);
      setStepText("");
      setRequireScan(false);
      return;
    }
    if (draftScopeChanged(prior, activeDesktop) || prior.executable_name !== activeDesktop.executable_name) {
      clearDesktopDraft();
      setRequireScan(false);
      if (prior.window_title_regex !== activeDesktop.window_title_regex ||
          prior.window_binding !== activeDesktop.window_binding || prior.executable_name !== activeDesktop.executable_name) {
        setTargetWindow(undefined);
        setDesktopWindows(undefined);
        setStepText("");
      }
    }
    const stale = changedDuplicateKeys(prior, activeDesktop);
    if (!stale.size) return;
    setDeskFieldValues(values => Object.fromEntries(Object.entries(values).filter(([key]) => !stale.has(key))));
    setDeskParams(rows => rows.filter(row => !stale.has(row.key.trim())));
    setApprovalPreview("");
    setFeedbackTone("warn");
    setFeedbackTitle("");
    setFeedback(tr(lang,
      "同名控件的顺序或标识发生变化。请核对用途并重新填写以下字段",
      "The order or IDs of repeated controls changed. Verify and re-enter these fields"
    ) + " · " + [...stale].join(", "));
  }, [activeDesktop, lang]);

  const requiresOrderKey = !!activeWeb &&
    ["dolibarr-erp-sync", "legacy-expense-portal", "internal-expense-ticket"].includes(activeWeb.profile_id);
  const useCustomWebFields = Boolean(
    activeWeb &&
      activeWeb.custom_fields &&
      activeWeb.custom_fields.length > 0 &&
      !activeWeb.is_builtin_demo
  );

  const needsAmountChoice = activeWeb && useCustomWebFields && (
    activeWeb.amount_field_key == null
      ? !activeWeb.custom_fields.some(f => f.key === "amount")
      : !!activeWeb.amount_field_key && !activeWeb.custom_fields.some(f => f.key === activeWeb.amount_field_key)
  );
  const amountKey = needsAmountChoice
    ? (amountChoice?.id === activeWeb?.profile_id ? amountChoice?.key : undefined)
    : activeWeb?.amount_field_key ?? "amount";
  const handleWebSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeWeb || busy) return;
    setLatestReport(null);
    setRunning(true);
    setFeedbackTone("success");
    setFeedbackTitle("");
    setFeedbackHints([]);
    setFeedback(tr(lang, `正在执行 ${activeWeb.display_name}...`, `Executing ${activeWeb.display_name}...`));
    try {
      const payload: Record<string, unknown> = {};
      if (useCustomWebFields) {
        for (const f of activeWeb.custom_fields) {
          const raw = customValues[f.key] ?? "";
          const trimmed = raw.trim();
          if (f.field_type === "password") {
            if (raw !== "") payload[f.key] = raw;
          } else if (f.field_type === "file") {
            if (f.multiple) {
              const staged = (customMulti[f.key] || []).filter((p) => p.trim() !== "");
              const fallbackPaths = trimmed
                ? trimmed.split(/[\r\n,;]+/).map((s) => s.trim()).filter(Boolean)
                : [];
              const paths = staged.length > 0 ? staged : fallbackPaths;
              if (paths.length > 0) payload[f.key] = paths;
            } else if (trimmed !== "") {
              payload[f.key] = trimmed;
            }
          } else if (f.field_type === "select" && f.multiple) {
            const vals = customMulti[f.key] || [];
            if (vals.length > 0) payload[f.key] = vals;
          } else if (f.field_type === "checkbox") {
            if (trimmed === "true") {
              payload[f.key] = true;
            }
          } else if (f.field_type === "radio") {
            if (f.options && f.options.length > 0) {
              if (trimmed !== "") {
                payload[f.key] = trimmed;
              }
            } else if (trimmed === "true") {
              payload[f.key] = true;
            }
          } else if (f.field_type === "number" || f.field_type === "range") {
            if (trimmed !== "") {
              const parsed = Number(trimmed);
              payload[f.key] = Number.isFinite(parsed) ? parsed : trimmed;
            }
          } else if (trimmed !== "") {
            payload[f.key] = raw;
          }
        }
      }
      const orderKey = idemKey.trim() || String(payload.idempotency_key ?? "").trim();
      if (requiresOrderKey && !orderKey) {
        throw new Error(tr(lang, "请输入业务单号后再提交。", "Enter the order reference before submitting."));
      }
      const monetaryValue = useCustomWebFields ? (amountKey ? customValues[amountKey] : undefined) : amount;
      if (useCustomWebFields) {
        for (const f of activeWeb.custom_fields) {
          const value = payload[f.key];
          const empty = Array.isArray(value) ? !value.length : value == null || String(value).trim() === "";
          if (f.required && (empty || (f.field_type === "checkbox" && value !== true))) {
            throw new Error((f.label || f.key) + tr(lang, " 为必填项", " is required"));
          }
        }
      }
      if ((!useCustomWebFields || amountKey) && (!monetaryValue ||
        !/^\d+(?:\.\d{1,2}0*)?$/.test(monetaryValue.trim()) ||
        Number(monetaryValue) < 0.01 || Number(monetaryValue) > 1_000_000_000)) {
        throw new Error(tr(lang, "金额须为 0.01 至 1000000000，最多两位小数。", "Enter 0.01 to 1000000000 with at most two decimal places."));
      }
      if (needsAmountChoice) {
        if (amountKey == null) throw new Error(tr(lang, "请先确认审批金额字段。", "Confirm the approval amount field first."));
        await api.updateWebProfile(activeWeb.profile_id, { ...activeWeb, amount_field_key: amountKey });
      }
      const res = await api.triggerWebMcp({
        profile_id: activeWeb.profile_id,
        idempotency_key: orderKey,
        vendor: useCustomWebFields ? String(payload.vendor ?? activeWeb.display_name).trim() : vendor.trim(),
        ...(useCustomWebFields ? {} : { amount: Number(amount) }),
        tax_id: useCustomWebFields ? String(payload.tax_id ?? "CUSTOM-APP").trim() : taxId.trim(),
        sync_treasury: activeWeb.profile_id === "dolibarr-erp-sync",
        payload: useCustomWebFields ? payload : {},
      });
      if (typeof res.screenshot_b64 === "string" && res.screenshot_b64.length > 1000) {
        onLocalScreenshots(res.screenshot_b64, typeof res.som_screenshot_b64 === "string" ? res.som_screenshot_b64 : undefined);
      }
      const report = buildReportFromResult(res, {
        app_type: "web",
        profile_id: activeWeb.profile_id,
        app_name: activeWeb.display_name,
      });
      setLatestReport(report);
      const { tone, label } = getStatusMeta(report, lang);
      setFeedbackTone(tone);
      setFeedbackTitle(label);
      setFeedback(
        [report.audit_blocked ? tr(lang, "本次未执行，写入已冻结", "This run was blocked by an audit freeze")
          : report.audit_status === "PENDING" && tr(lang, "审计待补存，写入已冻结", "Audit pending recovery, writes frozen"),
          report.write_http != null && `HTTP ${report.write_http}`,
          report.idempotency_key, report.interrupt_id || report.audit_sha256].filter(Boolean).join(" · ")
      );
      await onRefresh();
    } catch (err) {
      setFeedbackTone("error");
      setFeedbackTitle("");
      setFeedbackHints([]);
      setLatestReport(null);
      setFeedback(formatStructuredError(err));
    } finally {
      setRunning(false);
    }
  };

  const handleDesktopSnapshot = async () => {
    if (!scopedDesktop) return;
    setCapturing(true);
    setFeedbackTone("success");
    setFeedbackTitle("");
    setFeedbackHints([]);
    try {
      const res = await api.captureDesktopSnapshot(
        scopedDesktop.window_title_regex,
        scopedDesktop.profile_id
      );
      onLocalScreenshots(res.screenshot_b64, res.som_screenshot_b64);
      extractCaptureMeta(res as unknown as Record<string, unknown>);
      setFeedback(
        tr(
          lang,
          `已抓拍窗口「${res.window_title}」 · ${res.controls_count} 个控件 · ${res.som_marks_count} 处标注`,
          `Captured '${res.window_title}' · ${res.controls_count} controls · ${res.som_marks_count} annotations`
        )
      );
    } catch (err) {
      setFeedbackTone("error");
      setFeedbackTitle("");
      setFeedbackHints([]);
      setFeedback(formatStructuredError(err));
    } finally {
      setCapturing(false);
    }
  };

  const handleDesktopRun = async (e: React.SyntheticEvent, request = "") => {
    e.preventDefault();
    if (!activeDesktop || !scopedDesktop || desktopBlocked || teamUnavailable || (stepMode && !workflow)) return;
    const submitting = Boolean(request);
    if (submitting && (!deskDryRun || stepMode || approvalPreview !== request)) return;
    const previewOnly = deskDryRun && !submitting;
    setRunning(true);
    setFeedbackTone("success");
    setFeedbackTitle("");
    setFeedbackHints([]);
    setFeedback(
      tr(
        lang,
        `正在通过 Win32 零配置引擎执行「${activeDesktop.display_name}」...`,
        `Executing '${activeDesktop.display_name}' via Win32 auto-agent...`
      )
    );
    try {
      setLatestReport(null);
      setApprovalPreview("");
      const options = {use_team:teamActive,allow_remote_team:teamActive && teamRemote,assist_layout:teamActive && teamLayout};
      const res = workflow ? await api.runDesktopWorkflow({...workflow,...options})
        : await api.autoRunDesktopApp({...desktopRequest(scopedDesktop, useReceipt ? receiptName : deskGoal, deskFieldValues, deskParams,
          previewOnly, false, lang, autoSave, dismissNotice, useReceipt),...options,
          ...(submitting ? {approval_request:request} : {})});
      if (typeof res.snapshot_b64 === "string" || typeof res.som_screenshot_b64 === "string") {
        onLocalScreenshots(
          typeof res.snapshot_b64 === "string" ? res.snapshot_b64 : undefined,
          typeof res.som_screenshot_b64 === "string" ? res.som_screenshot_b64 : undefined
        );
      }
      extractCaptureMeta(res);
      const report = buildReportFromResult({...res, dry_run_dialog_cancel:previewOnly}, {
        app_type: "desktop", profile_id: activeDesktop.profile_id,
        app_name: activeDesktop.display_name, goal: workflow ? undefined : deskGoal.trim(),
      });
      setLatestReport(report);
      const {status} = report;
      if (!deskDryRun && status === "SAVED" && report.save_attempted) clearDesktopDraft();
      if (status === "WINDOW_AMBIGUOUS") {
        setRequireScan(true);
        setDeskAutoSave(false);
      }
      if (status === "NAVIGATED" || status === "WINDOW_CHANGED" ||
          report.workflow_steps?.some(step => step.status === "NAVIGATED")) {
        clearDesktopDraft();
        setRequireScan(true);
      }
      const msg = report.summary || "";
      const meta = getStatusMeta(report, lang);
      setFeedbackTone(meta.tone);
      setFeedbackTitle(meta.label);
      const reference = [
        report.business_id && tr(lang, "业务单号 ", "Business ID ") + report.business_id,
        report.active_page && tr(lang, "当前页 ", "Active page ") + report.active_page,
        report.next_window && tr(lang, "后续窗口 ", "Next window ") + report.next_window,
      ].filter(Boolean).join(" · ");
      if (status === "APPROVAL_REQUIRED" && previewOnly) {
        if (lastApprovalDraft.current===approvalDraft && typeof res.approval_preview==="string" &&
            /^[a-f0-9]{64}$/.test(res.approval_preview))
          setApprovalPreview(res.approval_preview);
        setFeedback([reference,msg].filter(Boolean).join(" · "));
      } else if ((deskDryRun || submitting) && (status === "INPUT_UNVERIFIED" || status === "REVIEW_REQUIRED")) {
        setFeedback([reference, msg, report.suggestions?.filter(s => s !== msg).join(" · "), report.review_action_id &&
          tr(lang, "请打开报告重新查账，核对上次任务。", "Open the report to check the previous task.")].filter(Boolean).join(" · "));
      } else if (report.save_attempted && (status === "AWAITING_SAVE" || status === "REVIEW_REQUIRED")) {
        setFeedback([reference, tr(lang,
          "保存结果待核实。请勿重复保存或重新执行。请在原软件显示完整列表，再打开报告重新查账。",
          "Save unverified. Do not save again or rerun. Show the full list in the original app and check the ledger in the report."
        )].filter(Boolean).join(" · "));
      } else if (report.review_action_id && status === "REVIEW_REQUIRED") {
        setFeedback([reference, tr(lang, "请打开报告核对上次任务，暂勿重复执行。",
          "Check the previous task in the report. Do not run it again.")].filter(Boolean).join(" · "));
      } else if (report.review_action_id && status === "AWAITING_SAVE") {
        setFeedback([reference, tr(lang,
          "请在目标窗口核对原单，手动保存或放弃草稿，再打开报告重新查账。请勿重复执行。",
          "Review the original record in the target window. Save or discard the draft, then open the report to check the ledger. Do not run again."
        )].filter(Boolean).join(" · "));
      } else if (status === "INPUT_UNVERIFIED") {
        const fields = Array.isArray(res.suggestions) ? res.suggestions.join(", ") : "";
        setFeedback([status, reference, msg, fields, tr(lang,
          "请保留目标窗口，查看报告中的字段变化。先按原单号查账，暂勿补填、清空或重投。",
          "Keep the window open. Review field changes in the report and check the original record before taking any further action."
        )].filter(Boolean).join(" · "));
      } else if (status === "NO_MATCH") {
        setFeedbackTone("warn");
        setFeedbackTitle(tr(lang, "NO_MATCH · 未匹配到控件或菜单", "NO_MATCH · No Matching Menu/Button"));
        setFeedbackHints(extractDesktopHints(res));
        setFeedback(
          msg ||
            tr(
              lang,
              "未在当前桌面窗口匹配到目标菜单或按钮，请参考下方建议重试。",
              "No matching menu or button found in this window. Try one of the suggested targets below."
            )
        );
      } else if (status === "PENDING_APPROVAL") {
        setFeedback([reference,msg,tr(lang,"待办已创建。请保持目标窗口打开，进入审批中心核对金额和操作。",
          "Keep the window open. Review the amount and action in Approvals.")].filter(Boolean).join(" · "));
      } else {
        setFeedback([status, reference, msg].filter(Boolean).join(" · "));
      }
      if (status === "WINDOW_AMBIGUOUS") await loadDesktopWindows();
      await onRefresh();
    } catch (err) {
      setFeedbackTone("error");
      setFeedbackTitle((autoSave || useReceipt) && !deskDryRun ? tr(lang,
        "请先核对原单和运行历史，勿重复保存。","Check the original record and history. Do not save again.") : "");
      setFeedbackHints([]);
      setFeedback(formatStructuredError(err));
    } finally {
      if (!deskDryRun) {
        setDeskAutoSave(false);
        setDeskReceipt(false);
      }
      setRunning(false);
    }
  };

  const copyHash = async (h: string) => {
    try {
      await navigator.clipboard.writeText(h);
      setCopiedHash(h);
      setTimeout(() => setCopiedHash(""), 1200);
    } catch { setCopiedHash(""); }
  };
  const deskCleanMenus = (m: Record<string, number> | undefined) =>
    Object.keys(m || {}).filter((k) => !k.endsWith("> -") && !k.endsWith(">-") && k.trim() !== "-");
  const quickMenus = activeDesktop ? deskCleanMenus(activeDesktop.menu_commands) : [];
  const deskEditControls = activeDesktop ? liveDesktopFields(activeDesktop,observed?.choices ?? []) : [];
  const deskActionControls = activeDesktop?.controls.filter(c => c.control_type === "Button") ?? [];
  const searchField = (name: string) => /^(search|find|filter|lookup|query|搜索|筛选|查询|查找)$/iu.test(name.trim());
  const hasNew = deskActionControls.some(c => /^(new|new entry|new record|新建|新增|新建记录)$/iu.test(
    (c.control_name || "").replace(/&/g, "").trim()));
  const searchOnly = hasNew && deskEditControls.length > 0 && deskEditControls.every(f => searchField(f.name));
  const deskAi = deskMeta?.ai ?? activeDesktop?.ai_enhancement;
  const deskSkipped = deskMeta?.skipped ?? activeDesktop?.disabled_controls_skipped ?? 0;
  const deskSuggestions = (deskAi?.suggestions || []).filter((s) => s && s.trim());

  const visibleRuns = runs.filter(r => (!r.profile_id || r.profile_id === selectedProfileId) &&
    (!r.app_type || r.app_type === selectedKind));
  const search = query.trim().toLocaleLowerCase();
  const matchingRuns = visibleRuns.filter(r => [r.business_id, r.run_id, r.idempotency_key, r.root_run_id, r.vendor, r.goal]
    .some(value => value?.toLocaleLowerCase().includes(search)) || !search);
  const currentRun = visibleRuns[0] ?? latestReport;
  const twin = running ? undefined : twinObservation(overview, selectedKind, selectedProfileId, currentRun?.run_id);
  const noRecord = tr(lang, "未记录", "Not recorded");
  const noTwin = running ? tr(lang, "执行中", "Running") :
    !overview ? tr(lang, "暂无概览数据", "Overview unavailable") :
    currentRun?.twin_state === "NOT_RUN" ? tr(lang, "未运行", "Not run") :
    currentRun?.twin_state === "FAILED" ? tr(lang, "未通过", "Failed") : noRecord;
  const twinCheck = (flag?: boolean) => flag === true ? "✓" : flag === false ? "✗" : "—";
  const ledgerTarget = selectedKind === "web" &&
    (selectedProfileId === "dolibarr-erp-sync" || selectedProfileId === "legacy-expense-portal");
  const targetLedger = ledger && (!ledger.profile_id || ledger.profile_id === selectedProfileId) ? ledger : null;
  const hasDefaults = !!Object.keys(activeWeb?.native_post_defaults ?? {}).length;

  if (ordersOpen) return (
    <OrderBatchView lang={lang} onClose={() => setOrdersOpen(false)} onOpenApprovals={onOpenApprovals} />
  );
  return (
    <div className="ws-office">
      <div className="ws-header">
        <div className="ws-heading">
          {selectedKind === "desktop" ? <Monitor size={23} /> : <Globe size={23} />}
          <h1>{activeTarget?.display_name || tr(lang, "选择应用", "Select an app")}</h1>
          <label className="ws-picker">
            {tr(lang, "切换应用", "Switch app")} <ChevronDown size={16} />
            <select aria-label={tr(lang, "选择目标应用", "Active Application")}
              value={activeTarget ? `${selectedKind}:${selectedProfileId}` : ""}
              disabled={busy}
              onChange={e => {
                const value = e.target.value;
                const i = value.indexOf(":");
                if (i > 0) onSelectTarget(value.slice(0,i) as AppKind, value.slice(i + 1));
              }}>
              <option value="" disabled>{tr(lang, "选择应用", "Select an app")}</option>
              <optgroup label={tr(lang, "网页应用", "Web apps")}>
                {webProfiles.filter(p => !p.is_builtin_demo).map(p =>
                  <option key={p.profile_id} value={"web:" + p.profile_id}>[Web] {p.display_name}</option>)}
              </optgroup>
              <optgroup label={tr(lang, "桌面应用", "Desktop apps")}>
                {desktopProfiles.map(p => <option key={p.profile_id} value={"desktop:" + p.profile_id}>
                  [{tr(lang, "桌面", "Desktop")}] {p.display_name}</option>)}
              </optgroup>
              <optgroup label={tr(lang, "内置模板", "Built-in templates")}>
                {webProfiles.filter(p => p.is_builtin_demo && p.profile_id !== "internal-expense-ticket").map(p =>
                  <option key={p.profile_id} value={"web:" + p.profile_id}>[{tr(lang, "模板", "Template")}] {p.display_name}</option>)}
              </optgroup>
            </select>
          </label>
          {developerMode && activeWeb && skillVersion && <code>Skill v{skillVersion}</code>}
        </div>
        <div className="ws-actions">
          <button type="button" onClick={onOpenOrders ?? (() => setOrdersOpen(true))}>
            <FileCheck2 size={16}/>{tr(lang, "批量订单", "Batch orders")}
          </button>
          {pendingInterrupts.length > 0 && <button type="button" onClick={()=>onOpenApprovals()}>
            <ShieldAlert size={16}/>{tr(lang, "待审批", "Pending approvals")} {pendingInterrupts.length}
          </button>}
          <button type="button" onClick={() => onOpenOnboarding(selectedKind)}>
            <Plus size={16}/>{tr(lang, "接入新应用", "Connect app")}
          </button>
        </div>
      </div>
      <div className="ws-tabs" ref={tabRef} role="tablist" aria-label={tr(lang, "工作台", "Workspace")}>
        {tabs.map((name, index) =>
          <button key={name} type="button" role="tab" id={"ws-tab-" + name} aria-selected={tab === name}
            aria-controls={"ws-panel-" + name} tabIndex={tab === name ? 0 : -1} onClick={() => setTab(name)}
            onKeyDown={e => {
              const position = { ArrowLeft:index - 1, ArrowRight:index + 1, Home:0, End:tabs.length - 1 }[e.key];
              if (position == null) return;
              e.preventDefault();
              openTab(tabs[(position + tabs.length) % tabs.length]);
            }}>{tabLabels[name]}</button>)}
      </div>
      {!!overview?.active_faults?.length && <p className="ws-hint">{tr(lang, "教程故障注入", "Tutorial faults")} · {overview.active_faults.join(", ")}</p>}
      <section {...panel("task")} className="ws-document">
          {activeWeb ? (
            <form onSubmit={handleWebSubmit} className="space-y-4">
              <h2>{activeWeb.profile_id === "legacy-expense-portal" ? tr(lang, "报销单", "Expense claim") :
                activeWeb.profile_id === "dolibarr-erp-sync" ? tr(lang, "ERP 订单", "ERP order") :
                tr(lang, "表单字段", "Form fields")}</h2>
              {developerMode && <code>{activeWeb.profile_id}</code>}
              {(activeWeb.reconcile_mode === "none" || hasDefaults) && <div className="ws-hint">
                <Info size={16}/>
                <span>{activeWeb.reconcile_mode === "none" && tr(lang, "仅回读字段，提交结果需另行核实。", "Readback only. Verify posting separately. ")}
                  {hasDefaults && tr(lang, "浏览器还会附带默认字段。", "Browser defaults are also included.")}</span>
                <button type="button" onClick={() => openTab("target")}>{tr(lang, "核对提交范围", "Review target")}</button>
              </div>}
              {/* Compact Current Browser Mode Strip */}
              <div
                data-testid="browser-mode-strip"
                className="ws-browser"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 font-medium text-slate-700">
                    <span
                      className={`h-2 w-2 shrink-0 rounded-full ${
                        browserMode === "resident"
                          ? residentBrowserOpen
                            ? "bg-emerald-500"
                            : "bg-slate-400"
                          : browserMode === "cdp"
                          ? cdpConnected
                            ? "bg-emerald-500"
                            : "bg-amber-500"
                          : browserMode === "visible_persistent"
                          ? "bg-sky-500"
                          : "bg-slate-400"
                      }`}
                    />
                    <span>
                      {browserMode === "resident"
                        ? tr(lang, "常驻可视浏览器 · 填完保留页面", "Resident Visible · Keeps Page Open")
                        : browserMode === "cdp"
                        ? cdpConnected
                          ? tr(lang, "浏览器接管已连接", "Browser connected")
                          : tr(lang, "浏览器接管未连接", "Browser disconnected")
                        : browserMode === "headless"
                        ? tr(lang, "后台静默", "Headless")
                        : tr(lang, "可见浏览器窗口", "Visible Browser")}
                    </span>
                  </div>
                  {onOpenSettings && (
                    <button
                      type="button"
                      onClick={onOpenSettings}
                      className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-0.5 text-[11px] font-medium text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                    >
                      <Settings className="h-3 w-3" />
                      {tr(lang, "切换模式", "Switch Mode")}
                    </button>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    data-testid="workspace-open-resident-btn"
                    disabled={busy}
                    onClick={handleOpenResident}
                    className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-2.5 py-1.5 text-[11px] font-semibold text-white shadow-xs transition hover:bg-emerald-700 disabled:opacity-50"
                  >
                    {openingResident ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <ExternalLink className="h-3 w-3" />
                    )}
                    {openingResident
                      ? tr(lang, "正在打开...", "Opening...")
                      : tr(lang, "打开常驻浏览器", "Open resident browser")}
                  </button>
                  <button
                    type="button"
                    data-testid="workspace-rediscover-web-btn"
                    disabled={busy || !targetEntryUrl}
                    onClick={handleRediscoverWeb}
                    className="inline-flex items-center gap-1 rounded-lg border border-indigo-200 bg-indigo-50 px-2.5 py-1.5 text-[11px] font-medium text-indigo-700 transition hover:bg-indigo-100 disabled:opacity-50"
                  >
                    {rediscovering ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <RefreshCw className="h-3 w-3" />
                    )}
                    {rediscovering
                      ? tr(lang, "识别中...", "Scanning...")
                      : tr(lang, "重新识别表单控件", "Re-scan controls")}
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={handleQuickLaunchCdp}
                    className="inline-flex items-center gap-1 rounded-md border border-sky-200 bg-sky-50 px-2 py-1 text-[10px] font-medium text-sky-700 hover:bg-sky-100 disabled:opacity-50"
                  >
                    {launchingCdp ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <ExternalLink className="h-3 w-3" />
                    )}
                    {browserChannel === "chrome"
                      ? tr(lang, "打开可接管 Chrome", "Open Chrome")
                      : tr(lang, "打开可接管 Edge", "Open Edge")}
                  </button>
                </div>

                {cdpNotice && (
                  <div role="status" className="ws-caption">
                    {cdpNotice}
                  </div>
                )}
              </div>

              {(activeWeb.ai_enhancement?.enhanced || (activeWeb.skipped_fields?.length ?? 0) > 0) && (
                <div className="flex flex-wrap gap-1.5 text-[11px]">
                  {activeWeb.ai_enhancement?.enhanced && (
                    <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 font-medium text-emerald-700 ring-1 ring-emerald-200">
                      {activeWeb.ai_enhancement.model_name || "VLM"} {tr(lang, "已视觉增强", "Vision enhanced")}
                    </span>
                  )}
                  {(activeWeb.skipped_fields?.length ?? 0) > 0 && (
                    <span className="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2.5 py-0.5 font-medium text-amber-800 ring-1 ring-amber-200">
                      {tr(
                        lang,
                        `${activeWeb.skipped_fields?.length} 个字段不可编辑`,
                        `${activeWeb.skipped_fields?.length} non-editable fields`
                      )}
                    </span>
                  )}
                </div>
              )}

              {useCustomWebFields ? (
                <div className="ws-fields">
                  {needsAmountChoice && (
                    <label className="block text-xs font-medium text-amber-800">
                      {tr(lang, "首次执行前，请确认并保存审批金额字段", "Confirm and save the amount field before the first run")}
                      <select value={amountKey ?? "__choose__"}
                        className="mt-1 w-full rounded-lg border border-amber-300 bg-white px-2.5 py-1.5 text-xs"
                        onChange={e => setAmountChoice({ id: activeWeb.profile_id, key: e.target.value })}>
                        <option value="__choose__" disabled>{tr(lang, "请选择", "Choose a field")}</option>
                        <option value="">{tr(lang, "无金额", "No amount")}</option>
                        {activeWeb.custom_fields.filter(f => ["number", "text"].includes(f.field_type))
                          .map(f => <option key={f.key} value={f.key}>{f.label} ({f.key})</option>)}
                      </select>
                    </label>
                  )}
                  <div>
                    <label htmlFor="ws-key" className="block text-xs font-medium text-slate-600">
                      {requiresOrderKey ? tr(lang, "业务单号（必填）", "Order reference (required)") : developerMode
                        ? tr(lang, "幂等单号（留空自动）", "Idempotency Key (Auto)")
                        : tr(lang, "任务单号（留空自动生成）", "Task Reference (Auto)")}
                    </label>
                    <input
                      id="ws-key" type="text"
                      value={idemKey}
                      onChange={(e) => setIdemKey(e.target.value)}
                      required={requiresOrderKey}
                      placeholder={requiresOrderKey ? "BB-KEY" : "AUTO RUN-KEY"}
                      className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 font-mono text-xs focus:border-amber-500 focus:outline-none"
                    />
                  </div>
                  {activeWeb.custom_fields.map((field) => {
                    const currentVal = customValues[field.key] ?? "";
                    const colorSwatchVal = /^#[0-9a-fA-F]{6}$/.test(currentVal.trim())
                      ? currentVal.trim()
                      : "#3b82f6";
                    const rangeNumVal =
                      currentVal.trim() !== "" && Number.isFinite(Number(currentVal))
                        ? Number(currentVal)
                        : 50;
                    return (
                      <div key={field.key} role="group" aria-label={field.label || field.key}>
                        <label className="block text-xs font-medium text-slate-700">
                          {field.label || field.key}
                          {field.key === amountKey && <span className="ws-amount"> · {tr(lang,
                            `审批金额（≥${highAmountThreshold.toLocaleString()} 需确认）`,
                            `Approval amount (≥${highAmountThreshold.toLocaleString()} requires review)`)}</span>}
                          {field.required && <span className="ml-0.5 text-rose-500">*</span>}
                          {developerMode && (
                            <span className="ml-1.5 font-mono text-[10px] text-slate-400">
                              {field.selector}
                            </span>
                          )}
                        </label>
                        {field.field_type === "textarea" ? (
                          <textarea aria-label={field.label || field.key}
                            rows={2}
                            required={field.required}
                            value={currentVal}
                            onChange={(e) =>
                              setCustomValues({ ...customValues, [field.key]: e.target.value })
                            }
                            className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs focus:border-amber-500 focus:outline-none"
                          />
                        ) : field.field_type === "select" && field.multiple && field.options && field.options.length > 0 ? (
                          <div className="mt-1.5 flex flex-wrap gap-1.5 rounded-lg border border-slate-200 bg-slate-50/70 p-2.5 text-xs">
                            {field.options.map((opt, idx) => {
                              const selectedList = customMulti[field.key] || [];
                              const checked = selectedList.includes(opt);
                              return (
                                <label
                                  key={`${opt}-${idx}`}
                                  className={`flex cursor-pointer items-center gap-1.5 rounded-full border px-2.5 py-1 transition ${
                                    checked
                                      ? "border-amber-400 bg-amber-50 font-medium text-amber-900"
                                      : "border-slate-200 bg-white text-slate-700 hover:border-amber-300"
                                  }`}
                                >
                                  <input
                                    type="checkbox"
                                    checked={checked}
                                    onChange={(e) => {
                                      setCustomMulti((prev) => {
                                        const cur = prev[field.key] || [];
                                        return {
                                          ...prev,
                                          [field.key]: e.target.checked
                                            ? cur.includes(opt)
                                              ? cur
                                              : [...cur, opt]
                                            : cur.filter((x) => x !== opt),
                                        };
                                      });
                                    }}
                                    className="h-3 w-3 rounded border-slate-300 text-amber-600"
                                  />
                                  <span>{opt}</span>
                                </label>
                              );
                            })}
                          </div>
                        ) : field.field_type === "select" && field.options && field.options.length > 0 ? (
                          <select aria-label={field.label || field.key}
                            required={field.required}
                            value={currentVal}
                            onChange={(e) =>
                              setCustomValues({ ...customValues, [field.key]: e.target.value })
                            }
                            className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs focus:border-amber-500 focus:outline-none"
                          >
                            <option value="">{tr(lang, "-- 不修改 / 跳过 --", "-- Keep / Skip --")}</option>
                            {field.options.map((opt, idx) => (
                              <option key={`${opt}-${idx}`} value={opt}>
                                {opt}
                              </option>
                            ))}
                          </select>
                        ) : field.field_type === "checkbox" ? (
                          <label className="mt-1.5 flex cursor-pointer items-center gap-2 text-xs text-slate-600">
                            <input
                              type="checkbox"
                              checked={currentVal === "true"}
                              onChange={(e) =>
                                setCustomValues({
                                  ...customValues,
                                  [field.key]: e.target.checked ? "true" : "",
                                })
                              }
                            />
                            <span>{field.label || field.key}</span>
                          </label>
                        ) : field.field_type === "radio" ? (
                          field.options && field.options.length > 0 ? (
                            <div className="mt-1.5 space-y-1.5 rounded-lg border border-slate-200 bg-slate-50/70 p-2.5 text-xs">
                              <div className="flex items-center justify-between text-[10px] text-slate-500">
                                <span>{tr(lang, "单选选项", "Single-choice option")}</span>
                                {currentVal && (
                                  <button
                                    type="button"
                                    onClick={() =>
                                      setCustomValues({ ...customValues, [field.key]: "" })
                                    }
                                    className="text-amber-700 hover:underline"
                                  >
                                    {tr(lang, "清除 / 跳过", "Clear / Skip")}
                                  </button>
                                )}
                              </div>
                              <div className="flex flex-wrap gap-2">
                                <label className="flex cursor-pointer items-center gap-1.5 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-slate-500 hover:border-slate-300">
                                  <input
                                    type="radio"
                                    name={`custom-radio-${field.key}`}
                                    checked={currentVal === ""}
                                    onChange={() =>
                                      setCustomValues({ ...customValues, [field.key]: "" })
                                    }
                                  />
                                  <span>{tr(lang, "不修改 / 跳过", "Keep / Skip")}</span>
                                </label>
                                {field.options.map((opt, idx) => (
                                  <label
                                    key={`${opt}-${idx}`}
                                    className="flex cursor-pointer items-center gap-1.5 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-slate-700 hover:border-amber-300"
                                  >
                                    <input
                                      type="radio"
                                      name={`custom-radio-${field.key}`}
                                      checked={currentVal === opt}
                                      onChange={() =>
                                        setCustomValues({ ...customValues, [field.key]: opt })
                                      }
                                    />
                                    <span>{opt}</span>
                                  </label>
                                ))}
                              </div>
                            </div>
                          ) : (
                            <label className="mt-1.5 flex cursor-pointer items-center justify-between gap-2 rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-2 text-xs text-slate-700 hover:bg-slate-100/70">
                              <span className="flex items-center gap-2">
                                <input
                                  type="checkbox"
                                  checked={currentVal === "true"}
                                  onChange={(e) =>
                                    setCustomValues({
                                      ...customValues,
                                      [field.key]: e.target.checked ? "true" : "",
                                    })
                                  }
                                  className="h-3.5 w-3.5 rounded-full border-slate-300 text-amber-600 focus:ring-amber-500"
                                />
                                <span>{field.label || field.key}</span>
                              </span>
                              <span className="rounded-full bg-slate-200/80 px-2 py-0.5 text-[10px] font-medium text-slate-600">
                                {tr(lang, "单选项", "Single-choice")}
                              </span>
                            </label>
                          )
                        ) : field.field_type === "color" ? (
                          <div className="mt-1 flex items-center gap-2">
                            <input
                              type="color"
                              aria-label={field.label || field.key}
                              value={colorSwatchVal}
                              onChange={(e) =>
                                setCustomValues({ ...customValues, [field.key]: e.target.value })
                              }
                              className="h-9 w-11 shrink-0 cursor-pointer rounded-lg border border-slate-200 bg-white p-0.5"
                            />
                            <input aria-label={field.label || field.key}
                              type="text"
                              required={field.required}
                              value={currentVal}
                              placeholder="#3b82f6"
                              onChange={(e) =>
                                setCustomValues({ ...customValues, [field.key]: e.target.value })
                              }
                              className="min-w-0 flex-1 rounded-lg border border-slate-200 px-3 py-2 font-mono text-xs focus:border-amber-500 focus:outline-none"
                            />
                            {currentVal && (
                              <button
                                type="button"
                                onClick={() =>
                                  setCustomValues({ ...customValues, [field.key]: "" })
                                }
                                className="rounded-md px-2 py-1 text-[11px] text-slate-400 hover:bg-slate-100 hover:text-slate-700"
                              >
                                {tr(lang, "跳过", "Clear")}
                              </button>
                            )}
                          </div>
                        ) : field.field_type === "range" ? (
                          <div className="mt-1.5 space-y-1.5 rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-2">
                            <div className="flex items-center gap-2.5">
                              <input aria-label={field.label || field.key}
                                type="range"
                                min={0}
                                max={100}
                                step={1}
                                value={rangeNumVal}
                                onChange={(e) =>
                                  setCustomValues({ ...customValues, [field.key]: e.target.value })
                                }
                                className="h-2 flex-1 cursor-pointer accent-amber-500"
                              />
                              <span className="min-w-[3.2rem] rounded-md bg-white px-2 py-0.5 text-center font-mono text-xs font-semibold text-slate-800 ring-1 ring-slate-200">
                                {currentVal.trim() === "" ? "--" : currentVal}
                              </span>
                            </div>
                            <div className="flex items-center justify-between text-[10px] text-slate-500">
                              <span>
                                {currentVal.trim() === ""
                                  ? tr(lang, "拖动滑块即可设定数值（当前留空跳过）", "Drag slider to set value (blank skips)")
                                  : tr(lang, `当前设定值：${currentVal}`, `Selected value: ${currentVal}`)}
                              </span>
                              {currentVal.trim() !== "" && (
                                <button
                                  type="button"
                                  onClick={() =>
                                    setCustomValues({ ...customValues, [field.key]: "" })
                                  }
                                  className="text-amber-700 hover:underline"
                                >
                                  {tr(lang, "清除 / 跳过", "Clear")}
                                </button>
                              )}
                            </div>
                          </div>
                        ) : field.field_type === "password" ? (
                          <div className="relative mt-1">
                            <input aria-label={field.label || field.key}
                              type={showPwd[field.key] ? "text" : "password"}
                              required={field.required}
                              autoComplete="new-password"
                              value={currentVal}
                              placeholder={tr(lang, "输入密码（日志与回读自动脱敏）", "Enter password (redacted in logs)")}
                              onChange={(e) =>
                                setCustomValues({ ...customValues, [field.key]: e.target.value })
                              }
                              className="w-full rounded-lg border border-slate-200 py-2 pr-9 pl-3 text-xs focus:border-amber-500 focus:outline-none"
                            />
                            <button
                              type="button"
                              onClick={() =>
                                setShowPwd((prev) => ({ ...prev, [field.key]: !prev[field.key] }))
                              }
                              aria-label={tr(lang, "切换密码可见性", "Toggle password visibility")}
                              className="absolute top-2 right-2.5 text-slate-400 hover:text-slate-600"
                            >
                              {showPwd[field.key] ? (
                                <EyeOff className="h-3.5 w-3.5" />
                              ) : (
                                <Eye className="h-3.5 w-3.5" />
                              )}
                            </button>
                          </div>
                        ) : field.field_type === "file" ? (
                          <div className="mt-1 space-y-2 rounded-lg border border-slate-200 bg-slate-50/60 p-2.5">
                            <div className="flex flex-wrap items-center gap-2">
                              <input aria-label={field.label || field.key}
                                type="file"
                                multiple={Boolean(field.multiple)}
                                accept={field.accept || undefined}
                                onChange={(e) => handleStageFiles(field, e.target)}
                                className="block w-full text-[11px] text-slate-600 file:mr-2.5 file:cursor-pointer file:rounded-md file:border-0 file:bg-slate-900 file:px-2.5 file:py-1 file:text-[11px] file:font-medium file:text-white hover:file:bg-slate-800"
                              />
                              {uploadingKey === field.key && (
                                <span className="inline-flex items-center gap-1 text-[11px] text-amber-700">
                                  <Loader2 className="h-3 w-3 animate-spin" />
                                  {tr(lang, "正在上传暂存...", "Staging file...")}
                                </span>
                              )}
                            </div>
                            {(fileNames[field.key] || []).length > 0 && (
                              <div className="flex flex-wrap gap-1.5">
                                {(fileNames[field.key] || []).map((fname, idx) => (
                                  <span
                                    key={`${fname}-${idx}`}
                                    className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 text-[11px] font-medium text-emerald-800 ring-1 ring-emerald-200"
                                  >
                                    <span className="max-w-[180px] truncate">{fname}</span>
                                    <button
                                      type="button"
                                      onClick={() => clearStagedFile(field, idx)}
                                      aria-label={tr(lang, "移除文件 ", "Remove file ") + fname}
                                      className="text-emerald-600 hover:text-rose-600"
                                    >
                                      <X className="h-3 w-3" />
                                    </button>
                                  </span>
                                ))}
                              </div>
                            )}
                            <button
                              type="button"
                              onClick={() =>
                                setShowPathFallback((prev) => ({
                                  ...prev,
                                  [field.key]: !prev[field.key],
                                }))
                              }
                              className="inline-flex items-center gap-1 text-[10px] font-medium text-slate-500 hover:text-slate-800"
                            >
                              {showPathFallback[field.key] ? (
                                <ChevronDown className="h-3 w-3" />
                              ) : (
                                <ChevronRight className="h-3 w-3" />
                              )}
                              {tr(lang, "或直接输入本机文件路径", "Or enter local file path directly")}
                            </button>
                            {showPathFallback[field.key] && (
                              <input aria-label={field.label || field.key}
                                type="text"
                                value={currentVal}
                                placeholder={
                                  field.multiple
                                    ? tr(lang, "多个路径用逗号或换行分隔", "Comma/newline separated paths")
                                    : tr(lang, "例如：D:\\docs\\report.pdf", "e.g., D:\\docs\\report.pdf")
                                }
                                onChange={(e) =>
                                  setCustomValues({ ...customValues, [field.key]: e.target.value })
                                }
                                className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 font-mono text-[11px] focus:border-amber-500 focus:outline-none"
                              />
                            )}
                          </div>
                        ) : (
                          <input aria-label={field.label || field.key}
                            type={
                              field.field_type === "number" ||
                              field.field_type === "date" ||
                              field.field_type === "time" ||
                              field.field_type === "datetime-local" ||
                              field.field_type === "month" ||
                              field.field_type === "week" ||
                              field.field_type === "tel" ||
                              field.field_type === "search" ||
                              field.field_type === "email" ||
                              field.field_type === "url"
                                ? field.field_type
                                : "text"
                            }
                            required={field.required || amountKey === field.key}
                            step={field.field_type === "number" ? (amountKey === field.key ? "0.01" : "any") : undefined}
                            min={amountKey === field.key ? "0.01" : undefined}
                            max={amountKey === field.key ? "1000000000" : undefined}
                            value={currentVal}
                            placeholder={
                              field.field_type === "email"
                                ? "name@example.com"
                                : field.field_type === "url"
                                ? "https://example.com"
                                : field.field_type === "tel"
                                ? "138-0000-0000"
                                : field.field_type === "search"
                                ? tr(lang, "输入搜索关键词", "Search keyword")
                                : field.field_type === "time"
                                ? "HH:MM"
                                : field.field_type === "datetime-local"
                                ? "YYYY-MM-DDTHH:mm"
                                : field.field_type === "month"
                                ? "YYYY-MM"
                                : field.field_type === "week"
                                ? "YYYY-Www"
                                : field.field_type === "select"
                                ? tr(lang, "输入下拉项值（留空跳过）", "Enter option value (leave blank to skip)")
                                : undefined
                            }
                            onChange={(e) =>
                              setCustomValues({ ...customValues, [field.key]: e.target.value })
                            }
                            className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs focus:border-amber-500 focus:outline-none"
                          />
                        )}
                      </div>
                    );
                  })}
                </div>
              ) : (
                <div className="ws-fields">
                  <div>
                    <label htmlFor="ws-key" className="block text-xs font-medium text-slate-600">
                      {requiresOrderKey ? tr(lang, "业务单号（必填）", "Order reference (required)") : developerMode
                        ? tr(lang, "幂等单号（留空自动生成）", "Idempotency Key (Auto)")
                        : tr(lang, "任务单号（留空自动生成）", "Order Reference (Auto)")}
                    </label>
                    <input
                      id="ws-key" type="text"
                      value={idemKey}
                      onChange={(e) => setIdemKey(e.target.value)}
                      required={requiresOrderKey}
                      placeholder={requiresOrderKey ? "BB-KEY" : "AUTO BB-KEY"}
                      className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 font-mono text-xs focus:border-amber-500 focus:outline-none"
                    />
                  </div>
                  <div>
                    <label htmlFor="ws-vendor" className="block text-xs font-medium text-slate-600">
                      {tr(lang, "供应商 / 主体名称", "Vendor / Entity")}
                    </label>
                    <input
                      id="ws-vendor" type="text"
                      placeholder={tr(lang, "请输入供应商或主体名称", "Enter vendor or entity name")}
                      required
                      value={vendor}
                      onChange={(e) => setVendor(e.target.value)}
                      className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs focus:border-amber-500 focus:outline-none"
                    />
                  </div>
                  <div className="contents">
                    <div>
                      <label htmlFor="ws-amount" className="block text-xs font-medium text-slate-600">
                        {developerMode
                          ? tr(
                              lang,
                              `核定金额（>=${highAmountThreshold} 挂起）`,
                              `Amount (>=${highAmountThreshold} HITL)`
                            )
                          : tr(
                              lang,
                              `核定金额（≥${highAmountThreshold.toLocaleString()} 需确认）`,
                              `Amount (≥${highAmountThreshold.toLocaleString()} confirm)`
                            )}
                      </label>
                      <input
                        id="ws-amount" type="number"
                        placeholder={tr(lang, "例如 120.50", "e.g. 120.50")}
                        step="0.01"
                        min="0.01"
                        max="1000000000"
                        required
                        value={amount}
                        onChange={(e) => setAmount(e.target.value)}
                        className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 font-mono text-xs focus:border-amber-500 focus:outline-none"
                      />
                    </div>
                    <div>
                      <label htmlFor="ws-tax" className="block text-xs font-medium text-slate-600">
                        {activeWeb.profile_id === "legacy-expense-portal"
                          ? tr(lang, "成本中心", "Cost Center")
                          : tr(lang, "税号 / 标识", "Tax ID")}
                      </label>
                      <input
                        id="ws-tax" type="text"
                        placeholder={activeWeb.profile_id === "legacy-expense-portal"
                          ? tr(lang, "请输入成本中心", "Enter cost center")
                          : tr(lang, "请输入税号或标识", "Enter tax ID or reference")}
                        required
                        value={taxId}
                        onChange={(e) => setTaxId(e.target.value)}
                        className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 font-mono text-xs focus:border-amber-500 focus:outline-none"
                      />
                    </div>
                  </div>
                </div>
              )}

              <div className="ws-submit">
                <button type="button" onClick={() => openTab("target")}>
                  {tr(lang, "核对提交范围", "Review target")}
                </button>
                <button type="submit" disabled={busy}>
                  {running ? <Loader2 className="animate-spin" size={16}/> : <Play size={16}/>}
                  {running ? tr(lang, "正在执行任务…", "Running task…") :
                    useCustomWebFields ? tr(lang, "开始自动填表执行", "Run Auto-Fill Task") :
                    tr(lang, "提交任务", "Submit task")}
                </button>
              </div>
            </form>
          ) : selectedKind === "desktop" && activeDesktop ? (
            <form onSubmit={handleDesktopRun} className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-sm font-semibold text-slate-900">
                  {tr(lang, "桌面任务", "Desktop task")}
                </h2>
                <div className="flex flex-wrap items-center gap-1.5">
                  {scopedDesktop && <ControlBindingLauncher lang={lang} profile={scopedDesktop}
                    disabled={busy || pickingWindow} onOpen={() => { setApprovalPreview(""); setDeskAutoSave(false); }}/>}
                  <button
                    type="button"
                    disabled={busy || pickingWindow}
                    onClick={handleDesktopSnapshot}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                  >
                    {capturing ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <Camera className="h-3 w-3" />
                    )}
                    {tr(lang, "抓拍实时画面", "Live Snapshot")}
                  </button>
                  <button type="button" onClick={loadDesktopWindows} disabled={busy || !rescanRequest}
                    className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs disabled:opacity-50">
                    {pickingWindow ? tr(lang,"刷新窗口列表","Refresh windows") : tr(lang,"重新选窗","Choose window")}
                  </button>
                  <button
                    type="button"
                    data-testid="workspace-rediscover-desktop-btn"
                    disabled={busy || !rescanRequest || (pickingWindow && !targetWindow)}
                    onClick={() => handleDesktopRediscover()}
                    className="inline-flex items-center gap-1 rounded-lg border border-indigo-200 bg-indigo-50 px-2.5 py-1 text-[11px] font-medium text-indigo-700 hover:bg-indigo-100 disabled:opacity-50"
                  >
                    {rediscoveringDesk ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <RefreshCw className="h-3 w-3" />
                    )}
                    {rediscoveringDesk
                      ? tr(lang, "识别中...", "Scanning...")
                      : tr(lang, "重新识别可用控件", "Re-scan controls")}
                  </button>
                </div>
              </div>

              {(deskAi?.enhanced || deskSkipped > 0) && (
                <div className="flex flex-wrap gap-1.5 text-[11px]">
                  {deskAi?.enhanced && (
                    <span
                      data-testid="workspace-desk-ai-badge"
                      className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 font-medium text-emerald-700 ring-1 ring-emerald-200"
                    >
                      {tr(
                        lang,
                        `${deskAi.model_name || "VLM"} 视觉增强（优化 ${deskAi.renamed_count ?? "—"} 项 · 剔除 ${deskAi.pruned_count ?? "—"} 项）`,
                        `${deskAi.model_name || "VLM"} enhanced (${deskAi.renamed_count ?? "—"} renamed · ${deskAi.pruned_count ?? "—"} pruned)`
                      )}
                    </span>
                  )}
                  {deskSkipped > 0 && (
                    <span className="inline-flex items-center gap-1 rounded-full bg-sky-50 px-2.5 py-0.5 font-medium text-sky-800 ring-1 ring-sky-200">
                      {tr(
                        lang,
                        `已过滤 ${deskSkipped} 个禁用控件/分组边框`,
                        `${deskSkipped} disabled/group controls filtered`
                      )}
                    </span>
                  )}
                </div>
              )}

              {!rescanRequest && <p role="alert" className="ws-hint">
                {tr(lang, "缺少已登记的进程名或窗口规则。请重新接入并核对目标，再重新识别控件。",
                  "The registered process name or window pattern is missing. Reconnect the app and check its target before rescanning.")}
              </p>}
              {binding && !pickingWindow && !requireScan && <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-600">
                <span role="status">{loadingChoices ? tr(lang,"正在核对接口和控件…","Checking API and controls…")
                  : observed?.error || (observed?.access && accessSummary(observed.access,lang))}</span>
                <button type="button" disabled={busy || loadingChoices}
                  onClick={() => setProbeVersion(v=>v+1)}
                  className="rounded border border-slate-200 bg-white px-3 py-1.5 disabled:opacity-50">
                  {tr(lang,"重新读取选项","Refresh choices")}</button>
              </div>}
              <DesktopApiSetup key={"api-"+scope} lang={lang} profileId={activeDesktop.profile_id}
                binding={binding} busy={busy || pickingWindow || requireScan || loadingChoices}/>
              <DesktopHelp key={scope} lang={lang} profileId={activeDesktop.profile_id} binding={binding}
                runId={(pendingSave && pendingSave.run_id) || (latestReport?.profile_id === activeDesktop.profile_id ?
                  latestReport.run_id : visibleRuns[0]?.run_id)}
                provided={deskEditControls.filter(f=>Object.hasOwn(deskFieldValues,f.key) && !!deskFieldValues[f.key])
                  .map(f=>f.control.field_key)}
                busy={busy || pickingWindow || requireScan || loadingChoices}/>
              <fieldset className="ws-mode" disabled={busy}>
                <legend>{tr(lang,"蜂群协作","Agent team")}</legend>
                <label><input type="checkbox" checked={teamActive} onChange={e=>{
                  setTeamEnabled(e.target.checked);setTeamRemote(false);setDeskDryRun(true);
                }}/>{tr(lang,"启用六个 Agent","Use six agents")}</label>
                <span>{observed?.local_model || observed?.remote_model || tr(lang,"未配置模型","Model not configured")}</span>
                <p>{tr(lang,"文本","Text")} · {modelState(observed?.text_status)}　{tr(lang,"图片","Image")} · {modelState(observed?.vision_status)}
                  {onOpenSettings && <button type="button" className="ml-3 underline" onClick={onOpenSettings}>
                    {tr(lang,"模型设置与验证","Model settings")}</button>}</p>
                {teamActive && <>
                  <p>{tr(lang,"六个角色分别请求模型。模型未响应时暂停，不会自动切换写入方式。",
                    "Each role makes its own request. Missing decisions pause the task.")}</p>
                  <label><input type="checkbox" checked={teamLayout} onChange={e=>setTeamLayout(e.target.checked)}/>
                    {tr(lang,"遇到无法解释的变化时，允许视觉模型分析无文字布局图","Use a text-free layout diagram for unclear changes")}</label>
                  {observed?.remote_model && <label><input type="checkbox" checked={teamRemote} onChange={e=>{
                    setTeamRemote(e.target.checked);setDeskDryRun(true);
                  }}/>
                    {tr(lang,"当前窗口允许远端模型分析控件标签和状态摘要（含预检与执行）","Allow the remote model for this window, preflight and execution")}</label>}
                  {teamUnavailable && <p role="alert">{tr(lang,"启用蜂群需要配置模型并确认使用范围。","Configure a model and confirm scope.")}</p>}
                </>}
              </fieldset>
              <fieldset className="ws-mode" disabled={busy}>
                <legend>{tr(lang, "执行方式", "Execution mode")}</legend>
                <label><input type="radio" name="desktop-mode" checked={deskDryRun}
                  onChange={() => { setDeskDryRun(true); setApprovalPreview(""); }}/>
                  {tr(lang, "仅预检", "Preflight only")}</label>
                <label><input type="radio" name="desktop-mode" checked={!deskDryRun}
                  onChange={() => { setDeskDryRun(false); setApprovalPreview(""); }}/>
                  {tr(lang, "实际执行", "Live execution")}</label>
                <p>{tr(lang, "预检不填表、不点击、不保存。实际执行可能修改目标窗口的数据。",
                  "Preflight performs no fills, clicks or saves. Live execution may change data in the target window.")}</p>
                {developerMode && <code>{scopedDesktop?.window_title_regex}</code>}
              </fieldset>

              {desktopWindows && <div className="ws-hint">
                <label className="block w-full">
                  <strong>{tr(lang,"按 PID 和 HWND 选择窗口，再点“重新识别可用控件”更新绑定。",
                    "Choose by PID and HWND, then select Re-scan controls to update the binding.")}</strong>
                  <select className="w-full p-2" value={targetWindow?.hwnd ?? ""} disabled={busy}
                    onChange={e => {
                      setTargetWindow(desktopWindows.find(w => String(w.hwnd) === e.target.value));
                      clearDesktopDraft();
                      setStepText("");
                    }}>
                    <option value="">{loadingWindows ? tr(lang,"正在读取窗口…","Loading windows…")
                      : desktopWindows.length ? tr(lang,"选择目标窗口","Choose a window")
                      : tr(lang,"没有可核实的同一程序窗口，请刷新列表","No verifiable windows for this app. Refresh the list.")}</option>
                    {desktopWindows.map(w => <option key={w.hwnd} value={w.hwnd}>
                      {windowIdentity(w)} · {w.title}
                    </option>)}
                  </select>
                </label>
                <button type="button" disabled={busy} onClick={() => {
                  setTargetWindow(undefined);
                  setDesktopWindows(undefined);
                }}>{tr(lang,"取消选窗","Cancel selection")}</button>
              </div>}
              {requireScan && !pickingWindow && <p role="status" className="text-xs text-amber-800">
                {tr(lang,"窗口或页面已切换。请先重新识别当前控件。","Window or page changed. Scan the current controls again.")}
              </p>}
              {pendingSave && <div className="ws-hint" role="alert">
                <strong>{tr(lang, "保存结果待核实，请勿重复保存。", "Save unverified. Do not save again.")}</strong>
                <button type="button" onClick={() => setActiveReportModal(pendingSave)}>{tr(lang,
                  "打开报告重新查账", "Open report to check ledger")}</button>
              </div>}
              <button type="button" aria-expanded={stepMode} aria-controls="desktop-steps"
                onClick={() => { setStepMode(!stepMode); setApprovalPreview(""); }} disabled={busy}
                className="flex w-full items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 text-xs font-semibold text-slate-800 hover:bg-slate-50">
                {stepMode ? <ChevronDown size={14}/> : <ChevronRight size={14}/>}
                {tr(lang,"分步执行","Multi-step workflow")}
              </button>
              {stepMode ? <div id="desktop-steps" className="space-y-2 rounded-xl border border-slate-200 bg-slate-50 p-3 text-xs text-slate-700">
                <label htmlFor="workflow-json" className="font-semibold">{tr(lang,"步骤清单（JSON）","Steps (JSON)")}</label>
                <p>{tr(lang,"首步使用 current。后续可用 child 进入子窗，或用 parent 返回上级。用 page 指定页名。保存需单独列明，遇到审批或核验失败会暂停。",
                  "Start with current. Use child or parent to change windows and page to name a tab. Include the save action explicitly. Approval or failed verification stops the workflow.")}</p>
                {deskDryRun && <p className="text-amber-800">
                  {tr(lang,"演练只检查步骤格式和首个窗口。后续页面和窗口会在实际执行时核验。",
                    "Preflight checks the step format and the first window. Later pages and windows are verified during execution.")}
                </p>}
                <textarea id="workflow-json" value={stepText} onChange={e => setStepText(e.target.value)}
                  className="min-h-44 w-full rounded-lg border border-slate-300 bg-white p-2 font-mono focus:border-amber-500"
                  spellCheck={false} disabled={running}
                  placeholder={'[\n  {"target":"current","page":"基本信息","goal":"下一页","params":{"联系人":"甲"}},\n  {"page":"交付","goal":"下一页","params":{"联系人":"乙"}},\n  {"page":"结算","goal":"保存","params":{"联系人":"丙"}}\n]'}/>
                {stepError && !!stepText && <p role="alert" className="text-rose-700">{stepError}</p>}
                {workflow && <div className="space-y-1">
                  <strong>{tr(lang,"步骤预览","Step preview")}</strong>
                  <ol className="space-y-2">
                    {workflow.steps.map((step,i) => <li key={i} className="break-all rounded-md bg-white p-2">
                      <strong>{i+1}. {step.goal}</strong> · {({
                        current:tr(lang,"当前窗口","Current window"), child:tr(lang,"子窗口","Child window"), parent:tr(lang,"上级窗口","Parent window"),
                      })[step.target]} {step.page && " / " + step.page}
                      <div className="text-slate-600">{Object.keys(step.params).join(" · ")}</div>
                    </li>)}
                  </ol>
                </div>}
              </div> : <>
              <div>
                <label htmlFor="ws-goal" className="block text-xs font-medium text-slate-700">
                  {tr(lang, "指定窗口按钮或菜单（可选）", "Specific button or menu (optional)")}
                </label>
                <input
                  id="ws-goal" type="text"
                  value={deskGoal}
                  disabled={busy}
                  aria-describedby={!deskGoal.trim() ? "desk-fill-only" : undefined}
                  onChange={(e) => setDeskGoal(e.target.value)}
                  placeholder={tr(lang, "常规录入请留空。指定操作后将替代下方保存方式", "Leave blank for normal entry. A named action replaces the save mode.")}
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-xs focus:border-amber-500 focus:outline-none"
                />
                {!deskGoal.trim() && <div id="desk-fill-only" className="ws-mode">
                  {searchOnly && <p role="note"><strong>{tr(lang,
                    "当前只有搜索框可用。先选“实际执行”，点击“新建空白表单”，业务字段会在这里出现。",
                    "Only search is active. Choose Live execution and open a blank form to show the record fields.")}</strong></p>}
                  {!hasNew && deskEditControls.length > 0 && <p>{tr(lang,
                    "请先核对原软件。已有空白表单时，可直接在下方录入。",
                    "Check the target app. If the form is already blank, enter the record below.")}</p>}
                  <div className="ws-subhead">
                    <label><input type="radio" name="write-mode" checked={!useReceipt && !autoSave}
                      disabled={desktopBlocked} onChange={()=>{ setDeskReceipt(false);setDeskAutoSave(false);setDeskDryRun(true); }}/>
                      <strong>{tr(lang,"仅填写","Fill only")}</strong></label>
                    <label>
                      <input id="desk-auto-save" type="radio" name="write-mode" checked={autoSave} disabled={desktopBlocked}
                        onChange={()=>{ setDeskReceipt(false);setDeskAutoSave(true);setDeskDryRun(true); }}/>
                      <strong>{tr(lang, "自动保存并核账", "Save and check ledger automatically")}</strong>
                    </label>
                    <button type="button" disabled={desktopBlocked || deskDryRun || !rescanRequest || (!hasNew && deskEditControls.length > 0)}
                      onClick={() => handleDesktopRediscover(true)} className="disabled:opacity-50">
                      <Plus size={15}/>{tr(lang,"新建空白表单","Open blank form")}
                    </button>
                  </div>
                  {autoSave && !observed?.access?.create && <label>
                    <input id="desk-dismiss-save-notice" type="checkbox" checked={dismissNotice}
                      disabled={desktopBlocked} onChange={e => setDismissNotice(e.target.checked)}/>
                    {tr(lang, "允许关闭一次只有“确定”的保存成功通知。其他弹窗会暂停操作。",
                      "Allow one verified save notification with a single OK button to close. Other dialogs pause the run.")}
                  </label>}
                  {receiptName && <label>
                    <input id="desk-save-receipt" type="radio" name="write-mode" checked={useReceipt} disabled={desktopBlocked}
                      onChange={e => {
                        setDeskAutoSave(false);
                        setDeskReceipt(e.target.checked);
                        if (e.target.checked) setDeskDryRun(true);
                      }}/>
                    <strong>{tr(lang, "使用“" + receiptName + "”并核对回执", "Use “" + receiptName + "” and check receipt")}</strong>
                  </label>}
                  {receiptName && !useReceipt && <p>{tr(lang,
                    "原窗口没有可核对的独立列表时，请选“核对回执”。两种方式只能选一种。",
                    "If the target has no independent list, choose receipt checking. Select only one mode.")}</p>}
                  <p>{autoSave && observed?.access?.create ? tr(lang,
                    "将通过已登记的业务接口创建一次，并从独立查询结果核账。不会同时点击窗口中的保存按钮。",
                    "Create once through the enrolled API and verify against a separate read. No save button will be clicked.")
                    : useReceipt ? tr(lang,
                    "先预检，再切换到实际执行。系统将填写并点击一次所选按钮，只检查软件回执。请另行打开原软件的记录核对。",
                    "Preflight, then choose Live execution. The selected button is clicked once. Check the saved record separately in the app.")
                    : autoSave ? tr(lang,
                    "实际执行时，填写并回读本单后尝试保存一次，再独立核对台账。需要审批时会停止。预检不会保存。",
                    "A live run fills and checks this entry, attempts one save and checks the ledger independently. Approval requirements stop the run. Preflight never saves.")
                    : tr(lang, "目标留空，实际执行默认只填表，不自动保存。", "Blank goal · Fill only by default on a live run. No automatic save.")}</p>
                  <p>{tr(lang,
                    "没有可见单号时自动生成业务编号，也可在补充联动字段或业务编号（高级）中指定 business_ref。新建只打开空白表单并刷新控件。",
                    "Without a visible ID, a reference is generated unless you specify business_ref in Advanced Custom Parameters. Opening a blank form refreshes controls without filling or saving.")}</p>
                </div>}
              </div>

              {/* 1. Fillable Inputs */}
              <div className="ws-group">
                <div className="text-xs font-semibold text-slate-800">
                  {tr(lang, "可填写输入框", "Fillable input fields")}
                  <span className="ml-1.5 font-normal text-slate-400">
                    ({deskEditControls.length})
                  </span>
                </div>
                <details className="ws-mode">
                  <summary>{tr(lang, "导入录入资料", "Import record data")}</summary>
                  <p>{tr(lang,
                    "选择本机 JSON 文件或粘贴字段和值。应用后替换本页草稿，并切换到仅预检。不会填写目标软件。",
                    "Choose a local JSON file or paste key-value pairs. Applying replaces this draft and selects preflight. The target app stays untouched.")}</p>
                  <input type="file" accept=".json,application/json" disabled={desktopBlocked}
                    aria-label={tr(lang, "选择录入资料文件", "Choose record file")} onChange={async e => {
                      const file = e.target.files?.[0];
                      const version = ++importVersion.current;
                      e.target.value = "";
                      setImportText("");
                      setImportNote("");
                      if (!file) return;
                      try {
                        if (file.size > 400000) throw new Error();
                        const text = await file.text();
                        if (version === importVersion.current) setImportText(text);
                      } catch {
                        if (version === importVersion.current) setImportNote(tr(lang,"无法读取文件，请选择较小的 JSON 文件。","Choose a smaller, readable JSON file."));
                      }
                    }}/>
                  <textarea value={importText} rows={4} disabled={desktopBlocked}
                    aria-label={tr(lang,"录入资料 JSON","Record JSON")} spellCheck={false}
                    className="w-full rounded border border-slate-300 bg-white p-2 font-mono"
                    onChange={e => { importVersion.current++; setImportText(e.target.value); setImportNote(""); }}/>
                  <button type="button" disabled={desktopBlocked || !importText.trim()}
                    className="rounded bg-blue-700 px-3 py-2 text-white disabled:opacity-50"
                    onClick={() => {
                      if (!scopedDesktop) return;
                      try {
                        const {values, custom} = importDesktopValues(scopedDesktop, importText, lang);
                        clearDesktopDraft();
                        setDeskFieldValues(values);
                        setDeskParams(custom);
                        setShowAdvancedParams(custom.length > 0);
                        setDeskDryRun(true);
                        setImportNote(tr(lang,
                          "已匹配 " + Object.keys(values).length + " 项。另有 " + custom.length + " 项需在补充联动字段或业务编号（高级）中核对。请选择保存方式后预检。",
                          "Matched " + Object.keys(values).length + " fields. Review " + custom.length + " extra parameters, choose a save mode and preflight."));
                      } catch (err) { setImportNote((err as Error).message); }
                    }}>{tr(lang, "应用到草稿", "Apply to draft")}</button>
                  {importNote && <p role="status">{importNote}</p>}
                </details>
                {deskEditControls.length > 0 ? (
                  <div className="ws-fields">
                    <p className="text-[11px] leading-relaxed text-slate-600">
                      {tr(lang,
                        "留空不传值。若目标文本框有旧值，保存将被阻止。请填写新值或勾选“清空”。下拉框只需选择一项。如果没有选项，请点“重新读取选项”。",
                        "Blank fields are omitted. Existing text can block saving. Enter a value or select Clear. For a dropdown, enter the exact option name.")}
                    </p>
                    {deskEditControls.some(field => field.key !== field.name) && (
                      <p role="note" className="rounded-lg bg-amber-50 px-2.5 py-2 text-xs leading-relaxed text-amber-900">
                        {tr(lang,
                          "同名字段按扫描顺序编号（如 #2）。若窗口布局或字段顺序有变，请重新识别可用控件，逐项核对用途并重新填写。",
                          "Repeated labels are numbered in scan order (e.g. #2). If the layout or order changes, re-scan controls, verify each field’s purpose and re-enter its value.")}
                      </p>
                    )}
                    {deskEditControls.some(({control}) => control.control_type === "Edit" && !control.multiline) && (
                      <p className="text-[11px] leading-relaxed text-slate-600">
                        {tr(lang,
                          "若多行文本框显示为单行，请先重新识别可用控件，再粘贴文本。",
                          "If a multiline field appears on one line, re-scan controls before pasting text.")}
                      </p>
                    )}
                    {deskEditControls.map(({key, name, control: c, options, choice}) => (
                      <div key={key}>
                        {searchField(name) && <p className="ws-caption">{tr(lang,
                          "搜索条件，录入时留空", "Search filter. Leave blank when entering records.")}</p>}
                        <div className="flex items-center justify-between gap-2 text-[11px] font-medium text-slate-700">
                          <label htmlFor={`desk-${c.field_key}`} className="break-all">
                            {key}{c.control_type === "ComboBox" && tr(lang, "（下拉）", " (dropdown)")}
                          </label>
                          {developerMode && (
                            <span className="shrink-0 font-mono text-[10px] text-slate-400">
                              {c.field_key} · {c.control_type}
                            </span>
                          )}
                          {c.control_type === "Edit" && (
                            <label className="flex shrink-0 items-center gap-1">
                              <input type="checkbox" checked={deskFieldValues[key] === null}
                                onChange={e => setDeskValue(key, e.target.checked ? null : "")} />
                              {tr(lang, "清空", "Clear")}
                            </label>
                          )}
                        </div>
                        {c.control_type === "CheckBox" || c.control_type === "RadioButton" ||
                            c.control_type === "ComboBox" ? (
                          <select id={`desk-${c.field_key}`} value={deskFieldValues[key] ?? ""}
                            disabled={c.control_type === "ComboBox" && !options.length}
                            onChange={e => setDeskValue(key, e.target.value)}
                            className="mt-0.5 w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs">
                            <option value="">{c.control_type === "ComboBox" && !options.length
                              ? tr(lang, "等待读取选项", "Awaiting choices") : tr(lang, "未指定", "Unspecified")}</option>
                            {c.control_type === "ComboBox" && deskFieldValues[key] && !options.includes(deskFieldValues[key]!) &&
                              <option disabled value={deskFieldValues[key]!}>{tr(lang,"选项已变化，请重选","Options changed. Select again.")}</option>}
                            {c.control_type === "CheckBox" ? <>
                              <option value="true">{tr(lang, "勾选", "Checked")}</option>
                              <option value="false">{tr(lang, "取消勾选", "Unchecked")}</option>
                            </> : options.map(option => <option key={option} value={option}>{option}</option>)}
                          </select>
                        ) : c.control_type === "Edit" && c.multiline ? (
                          <textarea
                            id={`desk-${c.field_key}`}
                            rows={3}
                            disabled={deskFieldValues[key] === null}
                            value={deskFieldValues[key] ?? ""}
                            onChange={e => setDeskValue(key, e.target.value)}
                            onKeyDown={e => { if (e.key === "Enter") e.stopPropagation(); }}
                            placeholder={tr(lang, `填写 ${key}...`, `Value for ${key}...`)}
                            className="mt-0.5 w-full resize-y rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs focus:border-amber-500 focus:outline-none disabled:bg-slate-100"
                          />
                        ) : (
                          <input
                            id={`desk-${c.field_key}`}
                            type="text"
                            disabled={deskFieldValues[key] === null}
                            value={deskFieldValues[key] ?? ""}
                            onChange={e => setDeskValue(key, e.target.value)}
                            placeholder={tr(lang, `填写 ${key}...`, `Value for ${key}...`)}
                            className="mt-0.5 w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs focus:border-amber-500 focus:outline-none disabled:bg-slate-100"
                          />
                        )}
                        {c.control_type === "ComboBox" && <p className="mt-1 text-xs text-slate-600">
                          {choice ? choice.source + " · " + tr(lang,
                            "已读取 " + options.length + " 个选项，原值为" + (choice.current || "空"),
                            options.length + " options. Original value " + (choice.current || "empty"))
                            : loadingChoices ? tr(lang,"读取中…","Reading…") : tr(lang,
                              "选项未读全。请在原软件确认列表已加载，再点“重新读取选项”。",
                              "Check that the list has loaded, then refresh choices.")}
                        </p>}
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="rounded-lg border border-dashed border-slate-200 bg-white px-3 py-2 text-[11px] text-slate-500">
                    {tr(
                      lang,
                      "当前窗口状态下无可填写的激活输入框",
                      "No active fillable input fields in the current window state"
                    )}
                  </div>
                )}

                <button
                  type="button"
                  onClick={() => setShowAdvancedParams(!showAdvancedParams)}
                  className="inline-flex items-center gap-1 pt-0.5 text-[11px] font-medium text-slate-500 hover:text-slate-800"
                >
                  {showAdvancedParams ? (
                    <ChevronDown className="h-3.5 w-3.5" />
                  ) : (
                    <ChevronRight className="h-3.5 w-3.5" />
                  )}
                  {tr(lang, "补充联动字段或业务编号（高级）", "Conditional fields or reference (advanced)")}
                </button>
                {showAdvancedParams && (
                  <div className="space-y-1.5 border-t border-slate-200/70 pt-2">
                    <p className="ws-caption">{tr(lang,"仅补充尚未出现的字段或 business_ref。名称不能与上方字段重复。","Only add deferred fields or business_ref. Avoid duplicate names.")}</p>
                    <div className="flex justify-end">
                      <button
                        type="button"
                        onClick={() => setDeskParams([...deskParams, { key: "", value: "" }])}
                        className="inline-flex items-center gap-0.5 text-[11px] font-medium text-amber-700 hover:text-amber-800"
                      >
                        <Plus className="h-3 w-3" />
                        {tr(lang, "添加参数", "Add")}
                      </button>
                    </div>
                    {deskParams.map((row, idx) => (
                      <div key={idx} className="flex items-center gap-1.5">
                        <input
                          value={row.key}
                          onChange={(e) =>
                            setDeskParams(
                              deskParams.map((r, i) => (i === idx ? { ...r, key: e.target.value } : r))
                            )
                          }
                          placeholder="param_key"
                          className="w-1/2 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 font-mono text-xs"
                        />
                        <input
                          value={row.value}
                          onChange={(e) =>
                            setDeskParams(
                              deskParams.map((r, i) => (i === idx ? { ...r, value: e.target.value } : r))
                            )
                          }
                          placeholder="value"
                          className="w-1/2 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 font-mono text-xs"
                        />
                        <button
                          type="button"
                          aria-label={tr(lang, "移除参数 ", "Remove parameter ") + (row.key || idx + 1)}
                          onClick={() => setDeskParams(deskParams.filter((_, i) => i !== idx))}
                          className="p-1 text-slate-400 hover:text-rose-600"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {/* 2. Available buttons and AI suggestions */}
              {(deskActionControls.length > 0 || deskSuggestions.length > 0) && (
                <details className="ws-group">
                  <summary>{tr(lang, "从窗口按钮选择指定操作", "Pick an action from this window")}</summary>
                  <p>{tr(lang, "以下按钮会把操作名称填入目标栏，切换到指定动作。执行前请核对目标和字段。",
                    "These buttons set the action goal. Check the goal and fields before executing.")}</p>
                  <div className="text-xs font-semibold text-slate-800">
                    {tr(lang, "当前可用按钮", "Available buttons")}
                  </div>
                  {deskActionControls.length > 0 && (
                    <div className="flex flex-wrap gap-1.5">
                      {deskActionControls.map((c) => {
                        const label = c.control_name || c.field_key;
                        return (
                          <button
                            key={c.field_key}
                            type="button"
                            onClick={() => setDeskGoal(label)}
                            className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 transition hover:border-amber-300 hover:bg-amber-50"
                          >
                            {label}
                          </button>
                        );
                      })}
                    </div>
                  )}
                  {deskSuggestions.length > 0 && (
                    <div className="space-y-1 border-t border-slate-200/70 pt-2">
                      <div className="text-[10px] font-medium text-emerald-700">
                        {tr(lang, "快捷目标", "Suggested goals")}
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        {deskSuggestions.map((s, idx) => (
                          <button
                            key={`${s}-${idx}`}
                            type="button"
                            onClick={() => setDeskGoal(s)}
                            className="rounded-full border border-emerald-200 bg-emerald-50 px-2.5 py-0.5 text-[11px] font-medium text-emerald-800 hover:bg-emerald-100"
                          >
                            {s}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </details>
              )}

              {/* 3. Top Menu Quick Commands */}
              {quickMenus.length > 0 && (
                <div className="ws-group">
                  <div className="text-xs font-semibold text-slate-800">
                    {tr(lang, "顶部菜单快捷指令", "Menu bar commands")}
                    <span className="ml-1.5 font-normal text-slate-400">
                      ({quickMenus.length})
                    </span>
                  </div>
                  <div className="flex max-h-32 flex-wrap gap-1.5 overflow-y-auto">
                    {quickMenus.map((m) => (
                      <button
                        key={m}
                        type="button"
                        onClick={() => setDeskGoal(m)}
                        className="rounded-md border border-amber-200/70 bg-amber-50 px-2 py-0.5 text-[10px] font-medium text-amber-800 hover:bg-amber-100"
                      >
                        {m}
                      </button>
                    ))}
                  </div>
                </div>
              )}

              </>}
              {!stepMode && <p className="ws-caption">
                {tr(lang,`金额达到 ${highAmountThreshold.toLocaleString()} 元或触发其他风控规则时，预检后可提交审批。批准前不写入。`,
                  `An amount of ${highAmountThreshold.toLocaleString()} or another policy trigger requires review before writing.`)}
              </p>}
              <div className="ws-submit">
                <button type="button" onClick={() => openTab("target")}>{tr(lang, "核对目标窗口", "Review window")}</button>
                <button type="submit" disabled={desktopBlocked || teamUnavailable || (stepMode && !workflow)}>
                  {running ? <Loader2 className="animate-spin" size={16}/> : <Play size={16}/>}
                  {running ? tr(lang, "桌面任务执行中…", "Running desktop task…")
                    : stepMode ? (deskDryRun ? tr(lang,"预检步骤","Preflight steps") : tr(lang,"执行所列步骤","Run listed steps"))
                    : useReceipt ? (deskDryRun ? tr(lang, "预检填写与回执", "Preflight receipt check") : tr(lang, "填写并点击“" + receiptName + "”", "Fill and click “" + receiptName + "”"))
                    : autoSave ? (deskDryRun ? tr(lang, "预检填写与保存", "Preflight fill and save") : tr(lang, "填写、保存并核账", "Fill, save and check ledger"))
                    : deskDryRun ? tr(lang, "开始预检", "Run preflight") : tr(lang, "执行桌面任务", "Run desktop task")}
                </button>
              </div>
            </form>
          ) : (
            <div className="py-10 text-center text-xs text-slate-500">
              {tr(lang, "请先在应用目录选择或接入一个目标系统。", "Select or connect a target app first.")}
            </div>
          )}
      </section>
      <section {...panel("target")} className="ws-document">
        <TargetDetails web={activeWeb} desktop={scopedDesktop} amountKey={amountKey} lang={lang} developerMode={developerMode}/>
        <div className="ws-actions"><button type="button" onClick={() => openTab("task")}>
          {tr(lang, "返回任务内容", "Back to task")}
        </button></div>
      </section>
      <section {...panel("observe")}>
        <div className="ws-subhead">
          <h2>{tr(lang, "执行画面", "Execution screenshots")}</h2>
          {selectedKind === "web" && <button type="button" className="ws-proof" onClick={() => setTwinModalOpen(true)}>
            {tr(lang, "网页孪生", "Web twin")} · {tr(lang, "外发调用 ", "Outbound calls ")}{twin ? twin.calls ?? noRecord : noTwin}
          </button>}
          <div className="ws-actions">
            <button type="button" aria-pressed={!splitViewport} onClick={() => setSplitViewport(false)}>
              <Square size={15}/>{tr(lang, "单屏", "Single")}
            </button>
            <button type="button" aria-pressed={splitViewport} onClick={() => setSplitViewport(true)}>
              <Columns2 size={15}/>{tr(lang, "原图与标注", "Split view")}
            </button>
          </div>
        </div>
        {twin && <p className="ws-caption">{tr(lang, "孪生验证所属运行", "Twin verification run")} · {twin.run}</p>}
            <div className={`grid gap-3 ${splitViewport ? "grid-cols-1 md:grid-cols-2" : "grid-cols-1"}`}>
              <div className="overflow-hidden rounded-xl border border-slate-200 bg-slate-950/95">
                <div className="flex items-center justify-between gap-2 border-b border-slate-800 px-3 py-1.5 text-[11px] text-slate-300">
                  <span className="flex min-w-0 items-center gap-1.5 font-medium">
                    <span className="truncate">
                      {selectedKind === "desktop"
                        ? tr(lang, "Windows 窗口截图", "Desktop screenshot")
                        : tr(lang, "目标页面截图", "Target screenshot")}
                    </span>
                  </span>
                  <div className="flex shrink-0 items-center gap-1.5">
                    {formatCaptureBadge(captureMeta) ? (
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-sky-300">
                        {formatCaptureBadge(captureMeta)}
                      </span>
                    ) : null}
                    {liveProdB64 && (
                      <button
                        type="button"
                        onClick={() => setLightbox("prod")}
                        title={tr(lang, "点击放大高清原图", "Zoom full-resolution image")}
                        className="rounded p-1 text-slate-400 transition hover:bg-slate-800 hover:text-white"
                      >
                        <Maximize2 className="h-3.5 w-3.5" />
                      </button>
                    )}
                  </div>
                </div>
                <div className="ws-frame" data-empty={!liveProdB64}>
                  {liveProdB64 ? (
                    <img
                      src={`data:image/png;base64,${liveProdB64}`}
                      alt="Production Live"
                      onClick={() => setLightbox("prod")}
                      title={tr(lang, "点击放大查看高清原图", "Click to inspect full-resolution PNG")}
                      className="max-h-full max-w-full cursor-zoom-in rounded object-contain transition hover:opacity-95"
                    />
                  ) : (
                    <span className="text-xs text-slate-500">
                      {tr(lang, "触发执行或点击抓拍后在此呈现真实画面", "Trigger a task or snapshot to stream live frames")}
                    </span>
                  )}
                </div>
              </div>

              {splitViewport && (
                <div className="overflow-hidden rounded-xl border border-slate-200 bg-slate-950/95">
                  <div className="flex items-center justify-between gap-2 border-b border-slate-800 px-3 py-1.5 text-[11px] text-slate-300">
                    <span className="flex min-w-0 items-center gap-1.5 font-medium">
                      {developerMode ? tr(lang, "SoM 控件标注", "SoM annotations") : tr(lang, "控件标注", "Control annotations")}
                    </span>
                    <div className="flex shrink-0 items-center gap-1.5">
                      {liveTwinB64 && (
                        <button
                          type="button"
                          onClick={() => setLightbox("twin")}
                          title={tr(lang, "点击放大 SoM 高清标注图", "Zoom full-resolution SoM image")}
                          className="rounded p-1 text-slate-400 transition hover:bg-slate-800 hover:text-white"
                        >
                          <Maximize2 className="h-3.5 w-3.5" />
                        </button>
                      )}
                    </div>
                  </div>
                  <div className="ws-frame" data-empty={!liveTwinB64}>
                    {liveTwinB64 ? (
                      <img
                        src={`data:image/png;base64,${liveTwinB64}`}
                        alt="Conch Shadow Twin SoM"
                        onClick={() => setLightbox("twin")}
                        title={tr(lang, "点击放大查看高清 SoM 标注", "Click to inspect full-resolution SoM PNG")}
                        className="max-h-full max-w-full cursor-zoom-in rounded object-contain transition hover:opacity-95"
                      />
                    ) : (
                      <span className="text-xs text-slate-500">
                        {tr(lang, "暂无控件标注图。", "No annotated screenshot available.")}
                      </span>
                    )}
                  </div>
                </div>
              )}
            </div>
      </section>
      <section {...panel("roles")} className="ws-document">
        <RoleActivity lang={lang} feed={feed} statuses={roleStatuses} developerMode={developerMode}/>
      </section>
      <section {...panel("history")}>
        <div className="ws-subhead">
          <h2>{tr(lang, "运行历史与审计", "Run history and audit")}</h2>
          <button
            type="button"
            onClick={onRefresh}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-600 hover:bg-slate-50"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            {tr(lang, "刷新", "Refresh")}
          </button>
        </div>

        {ledgerTarget && <>
          <h3>{selectedProfileId === "dolibarr-erp-sync"
            ? tr(lang, "双库台账 · Dolibarr ERP 与财务库", "Dolibarr ERP and treasury ledgers")
            : tr(lang, "报销门户台账", "Expense portal ledger")}</h3>
          {(!targetLedger || targetLedger.available === false || targetLedger.error) ?
            <p className="ws-hint">{targetLedger?.error || tr(lang, "暂无可用台账数据。", "Ledger unavailable.")}</p> :
            <div className="ws-scroll" role="region" tabIndex={0} aria-label={tr(lang, "目标台账", "Target ledger")}>
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-200 text-slate-500">
                <tr>
                  <th className="py-2 pr-3 font-medium">{tr(lang, "幂等单号", "Key")}</th>
                  <th className="py-2 pr-3 font-medium">{tr(lang, "供应商", "Vendor")}</th>
                  <th className="py-2 pr-3 font-medium">{tr(lang, "金额", "Amount")}</th>
                  <th className="py-2 pr-3 font-medium">{tr(lang, "税号 / 成本中心", "Tax / CC")}</th>
                  <th className="py-2 pr-3 font-medium">{tr(lang, "主库状态", "Primary")}</th>
                  <th className="py-2 font-medium">{tr(lang, "对账 / 财务", "Reconcile")}</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {(targetLedger.rows || targetLedger.erp_rows || []).map((row, idx) => {
                  const key = String(row.idempotency_key || "—");
                  const st = String(row.status || "-");
                  return (
                    <tr key={`${key}-${idx}`} className="hover:bg-slate-50/70">
                      <td className="py-2.5 pr-3 font-mono text-slate-800">{key}</td>
                      <td className="py-2.5 pr-3 text-slate-700">{String(row.vendor || "-")}</td>
                      <td className="py-2.5 pr-3 font-mono text-slate-800">
                        {formatLedgerAmount(row.amount, lang)}
                      </td>
                      <td className="py-2.5 pr-3 font-mono text-slate-500">
                        {String(row.tax_id || "-")}
                      </td>
                      <td className="py-2.5 pr-3">
                        <span
                          className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                            st === "POSTED"
                              ? "bg-emerald-50 text-emerald-700"
                              : st === "VOIDED"
                              ? "bg-rose-50 text-rose-700"
                              : "bg-amber-50 text-amber-700"
                          }`}
                        >
                          {st}
                        </span>
                      </td>
                      <td className="py-2.5 font-mono text-slate-500">
                        {selectedProfileId === "dolibarr-erp-sync"
                          ? String(
                              (targetLedger.treasury_rows || []).find(
                                (trow) => row.idempotency_key && trow.idempotency_key === row.idempotency_key
                              )?.status || "-"
                            )
                          : tr(lang, "见运行历史", "See run history")}
                      </td>
                    </tr>
                  );
                })}
                {(targetLedger.rows || targetLedger.erp_rows || []).length === 0 && (
                  <tr>
                    <td colSpan={6} className="py-6 text-center text-slate-400">
                      {tr(lang, "本次查询未返回台账记录。", "No ledger rows returned.")}
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
            </div>}
        </>}
        <div className="ws-subhead">
          <label>
            {tr(lang, "查找运行记录", "Find a run")}
            <input type="search" value={query} onChange={e => setQuery(e.target.value)}
              placeholder={tr(lang, "业务单号、运行编号或目标", "Reference, run ID or goal")} />
          </label>
          <span className="ws-caption">{tr(lang, "本应用最近 30 条以内", "Up to 30 recent runs for this app")}</span>
        </div>
        <div className="ws-scroll" role="region" tabIndex={0} aria-label={tr(lang, "运行历史", "Run history")}>
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-200 text-slate-500">
                <tr>
                  <th className="py-2 pr-3 font-medium">
                    {selectedKind === "desktop" ? tr(lang, "业务单号 / 运行编号", "Business ID / Run ID") :
                      tr(lang, "任务单号 / 运行编号", "Task reference / Run ID")}
                  </th>
                  <th className="py-2 pr-3 font-medium">{tr(lang, "目标摘要 / 指令", "Summary / Goal")}</th>
                  <th className="py-2 pr-3 font-medium">{tr(lang, "状态", "Status")}</th>
                  <th className="py-2 pr-3 font-medium">
                    {developerMode ? tr(lang, "耗时 / Token", "Latency / Tok") : tr(lang, "耗时", "Latency")}
                  </th>
                  {developerMode && (
                    <th className="py-2 pr-3 font-medium">{tr(lang, "SHA-256 存证", "Audit SHA-256")}</th>
                  )}
                  <th className="py-2 text-right font-medium">{tr(lang, "写入校验", "Report")}</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {matchingRuns.map((r) => {
                  const { tone, label } = getStatusMeta(r, lang);
                  const rbCount = r.field_readbacks?.length ?? 0;
                  const rbMatched = r.field_readbacks?.filter((x) => x.matched === true).length ?? 0;
                  return (
                    <tr
                      key={`${r.run_id}-${r.created_at}`}
                      onClick={() =>
                        setActiveReportModal({
                          ...r,
                          app_name:
                            activeWeb?.display_name || activeDesktop?.display_name || r.profile_id,
                        })
                      }
                      className="cursor-pointer transition hover:bg-amber-50/40"
                    >
                      <td className="py-2.5 pr-3 font-mono text-slate-800">
                        <div className="select-text break-all">{r.app_type === "desktop" ? r.business_id || "—" : runLabel(r)}</div>
                        {r.run_id && (r.app_type === "desktop" || r.run_id !== runLabel(r)) &&
                          <small className="select-text break-all text-slate-500">{tr(lang, "运行编号", "Run ID")} {r.run_id}</small>}
                        {r.created_at && <div className="ws-caption">{r.created_at}</div>}
                      </td>
                      <td className="py-2.5 pr-3 text-slate-700">
                        {isRollback(r) ? label : r.goal || r.summary || r.vendor || r.window_title || "-"}
                        {r.active_page && <div className="text-[11px]">{tr(lang,"当前页 ","Active page ")}{r.active_page}</div>}
                        {r.next_window && <div className="break-all text-[11px]">{tr(lang,"后续窗口 ","Next window ")}{r.next_window}</div>}
                      </td>
                      <td className="py-2.5 pr-3">
                        <span
                          className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                            tone === "success"
                              ? "bg-emerald-50 text-emerald-700"
                              : tone === "warn"
                              ? "bg-amber-50 text-amber-800"
                              : "bg-rose-50 text-rose-700"
                          }`}
                        >
                          {label}
                        </span>
                        <AuditFacts report={r} lang={lang} />
                        {desktopReviewId(r.app_type, r.review_action_id) && <ReviewScope lang={lang} unread={r.review_unread}/>}
                        {developerMode && !isRollback(r) && <code>{r.status}</code>}
                      </td>
                      <td className="py-2.5 pr-3 font-mono text-slate-600">
                        {typeof r.latency_ms === "number" ? Math.round(r.latency_ms) + "ms" : "—"}
                        {developerMode && typeof r.token_used === "number" && ` · ${r.token_used} tok`}
                      </td>
                      {developerMode && (
                        <td
                          className="py-2.5 pr-3"
                          onClick={(e) => e.stopPropagation()}
                        >
                          {r.audit_sha256 ? (
                            <button
                              type="button"
                              onClick={() => copyHash(r.audit_sha256 || "")}
                              className="inline-flex items-center gap-1 rounded bg-slate-100 px-2 py-0.5 font-mono text-[11px] text-slate-700 hover:bg-slate-200"
                            >
                              <span>{r.audit_sha256.slice(0, 18)}…</span>
                              {copiedHash === r.audit_sha256 ? (
                                <Check className="h-3 w-3 text-emerald-600" />
                              ) : (
                                <Copy className="h-3 w-3 text-slate-400" />
                              )}
                            </button>
                          ) : (
                            <span className="text-slate-400">-</span>
                          )}
                        </td>
                      )}
                      <td className="py-2.5 text-right">
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setActiveReportModal({
                              ...r,
                              app_name:
                                activeWeb?.display_name ||
                                activeDesktop?.display_name ||
                                r.profile_id,
                            });
                          }}
                          className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:border-amber-300 hover:bg-amber-50/60 hover:text-amber-900"
                        >
                          <FileCheck2 className="h-3 w-3 text-emerald-600" />
                          <span>{tr(lang, "查看报告", "Report")}</span>
                          {rbCount > 0 && (
                            <span className="rounded bg-slate-50 px-1 font-mono text-[10px] text-slate-700">
                              {rbMatched}/{rbCount}
                            </span>
                          )}
                        </button>
                      </td>
                    </tr>
                  );
                })}
                {matchingRuns.length === 0 && (
                  <tr>
                    <td colSpan={developerMode ? 6 : 5} className="py-6 text-center text-slate-500">
                      {tr(lang, "当前查询范围内没有匹配的运行记录。", "No matching runs in the current results.")}
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
        </div>
      </section>
      {(feedback || feedbackTitle) && (
        <div ref={feedbackRef} role={feedbackTone === "error" ? "alert" : "status"}
          className={`ws-feedback mt-4 rounded-xl border px-3.5 py-2.5 text-xs break-words ${
                running ? "bg-slate-50 border-slate-200 text-slate-700" : feedbackTone === "error"
                  ? "border-rose-200 bg-rose-50 text-rose-700"
                  : feedbackTone === "warn"
                  ? "border-amber-300 bg-amber-50 text-amber-900"
                  : "border-emerald-200 bg-emerald-50 text-emerald-800"
              }`}
            >
              {feedbackTone === "warn" ? (
                <div className="space-y-2">
                  <div className="flex items-center gap-1.5 font-semibold text-amber-900">
                    <Info className="h-3.5 w-3.5 shrink-0 text-amber-600" />
                    <span>{feedbackTitle || tr(lang, "执行提示", "Execution Notice")}</span>
                  </div>
                  <div className="whitespace-pre-wrap leading-relaxed text-amber-800">
                    {feedback}
                  </div>
                  {feedbackHints.length > 0 && selectedKind === "desktop" && (
                    <div className="pt-1">
                      <div className="mb-1 text-[10px] font-semibold uppercase tracking-wide text-amber-700">
                        {tr(lang, "可点击选用候选目标：", "Click a suggested menu/button:")}
                      </div>
                      <div className="flex flex-wrap gap-1">
                        {feedbackHints.map((hint) => (
                          <button
                            key={hint}
                            type="button"
                            onClick={() => {setDeskGoal(hint); openTab("task");}}
                            className="rounded-md border border-amber-300 bg-white px-2 py-0.5 font-mono text-[11px] font-medium text-amber-900 hover:bg-amber-100"
                          >
                            {hint}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              ) : (
                <div className="whitespace-pre-wrap">
                  {latestReport?.status==="APPROVAL_REQUIRED" && !approvalPreview && !running
                    ? <div className="font-semibold">{tr(lang,"上次预检已失效","Previous preflight expired")}</div>
                    : <>{feedbackTitle && <div className="font-semibold">{feedbackTitle}</div>}
                      <div className="font-mono">{feedback}</div></>}
                </div>
              )}
              {latestReport && !running && (
                <div className="mt-2.5 flex flex-wrap items-center gap-2 border-t border-slate-900/10 pt-2">
                  {latestReport.app_type==="desktop" && latestReport.status==="APPROVAL_REQUIRED" &&
                    (approvalPreview && deskDryRun && !stepMode
                      ? <button type="button" className="rounded-lg bg-amber-800 px-4 py-2 text-sm font-semibold text-white"
                          disabled={desktopBlocked || teamUnavailable}
                          onClick={e=>void handleDesktopRun(e,approvalPreview)}>
                          {tr(lang,"提交审批（不写入）","Request approval without writing")}</button>
                      : <span>{tr(lang,"资料或执行选项已变化，请重新预检。","Settings changed. Preflight again.")}</span>)}
                  {latestReport.app_type==="desktop" && latestReport.status==="PENDING_APPROVAL" &&
                    <button type="button" className="rounded-lg bg-amber-800 px-4 py-2 text-sm font-semibold text-white"
                      onClick={()=>onOpenApprovals(latestReport.interrupt_id || undefined)}>
                      {tr(lang,"前往审批中心核对本单","Review this task in Approvals")}</button>}
                  <button
                    type="button"
                    data-testid="open-readback-report-btn"
                    onClick={() => setActiveReportModal(latestReport)}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-white px-3 py-1.5 text-xs font-semibold text-slate-800 shadow-xs ring-1 ring-slate-200 transition hover:bg-slate-50"
                  >
                    <FileCheck2 className="h-3.5 w-3.5 text-slate-600" />
                    <span>{tr(lang, "查看写入回读报告", "View Readback Report")}</span>
                    {latestReport.field_readbacks && latestReport.field_readbacks.length > 0 && (
                      <span className="rounded-full bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] font-bold text-slate-800">
                        {latestReport.field_readbacks.filter((r) => r.matched === true).length}/
                        {latestReport.field_readbacks.length}
                      </span>
                    )}
                  </button>
                </div>
              )}
            </div>
          )}
      {lightbox && (lightbox === "prod" ? liveProdB64 : liveTwinB64) && (
        <WorkspaceDialog image title={tr(lang, "查看原图", "Full-resolution screenshot")} onClose={() => setLightbox(null)}>
          <div className="mb-3 flex w-full max-w-[92vw] flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-900/95 px-4 py-2.5 text-xs text-slate-200 shadow-lg">
            <div className="flex flex-wrap items-center gap-2.5">
              <span
                className={`h-2.5 w-2.5 rounded-full ${
                  lightbox === "prod" ? "bg-emerald-400" : "bg-amber-400"
                }`}
              />
              <span className="font-semibold text-white">
                {lightbox === "prod"
                  ? selectedKind === "desktop"
                    ? tr(lang, "Windows 窗口高清实景", "Live Desktop Window (Full Resolution)")
                    : tr(lang, "生产目标高清实景", "Live Target Viewport (Full Resolution)")
                  : tr(lang, "Conch 影子孪生 SoM 高清标注", "Conch Shadow Twin SoM (Full Resolution)")}
              </span>
              {formatCaptureBadge(captureMeta) && (
                <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-sky-300">
                  {formatCaptureBadge(captureMeta)}
                </span>
              )}
            </div>
            <div className="flex items-center gap-2">
              {liveProdB64 && liveTwinB64 && (
                <div className="inline-flex rounded-lg bg-slate-800 p-0.5 text-[11px]">
                  <button
                    type="button"
                    onClick={() => setLightbox("prod")}
                    className={`rounded-md px-2.5 py-1 transition ${
                      lightbox === "prod"
                        ? "bg-slate-100 font-semibold text-slate-900"
                        : "text-slate-300 hover:text-white"
                    }`}
                  >
                    {tr(lang, "原图实景", "Live")}
                  </button>
                  <button
                    type="button"
                    onClick={() => setLightbox("twin")}
                    className={`rounded-md px-2.5 py-1 transition ${
                      lightbox === "twin"
                        ? "bg-amber-400 font-semibold text-slate-950"
                        : "text-slate-300 hover:text-white"
                    }`}
                  >
                    {tr(lang, "SoM 红框", "SoM Twin")}
                  </button>
                </div>
              )}
              <button
                type="button"
                onClick={() => setLightbox(null)}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1 text-slate-200 hover:bg-slate-700 hover:text-white"
              >
                <X className="h-4 w-4" />
                <span>ESC</span>
              </button>
            </div>
          </div>
          <img
            src={`data:image/png;base64,${lightbox === "prod" ? liveProdB64 : liveTwinB64}`}
            alt={lightbox === "prod" ? "Full Resolution Live Viewport" : "Full Resolution SoM Twin"}
            className="max-h-[85vh] max-w-[92vw] rounded-xl border border-slate-800 bg-slate-950 object-contain shadow-2xl"
          />
        </WorkspaceDialog>
      )}

      {twinModalOpen && (
        <WorkspaceDialog title={tr(lang, "网页孪生验证详情", "Web twin verification details")} onClose={() => setTwinModalOpen(false)}>
          <section className="ws-twin">
            <div className="ws-subhead">
              <h2>{tr(lang, "网页孪生验证详情", "Web twin verification details")}</h2>
              <button type="button" onClick={() => setTwinModalOpen(false)} aria-label={tr(lang, "关闭", "Close")}><X size={18}/></button>
            </div>
            <p>{tr(lang, "运行编号", "Run ID")} · {twin?.run ?? currentRun?.run_id ?? noRecord}</p>
            <p>{tr(lang, "外发调用", "Outbound calls")} · {twin ? twin.calls ?? noRecord : noTwin}</p>
            {twin?.status && <p>{tr(lang, "验证状态", "Verification status")} · {twin.status}</p>}
            {twin?.cases.length ? twin.cases.map((c, index) => <div key={index}>
              <strong>{c.case_id || noRecord}</strong>
              <p>{tr(lang, "前置检查", "Pre")} {twinCheck(c.pre_ok)} · {tr(lang, "载荷", "Payload")} {twinCheck(c.payload_ok)} · {tr(lang, "后置检查", "Post")} {twinCheck(c.post_ok)}</p>
              {c.detail && <p>{c.detail}</p>}
            </div>) : <p>{tr(lang, "未记录孪生用例明细。", "No twin case details recorded.")}</p>}
          </section>
        </WorkspaceDialog>
      )}
      {/* Human-Readable Execution & Readback Report Modal */}
      <ExecutionReportModal
        lang={lang}
        report={activeReportModal}
        developerMode={developerMode}
        onReview={result => {
          setActiveReportModal(current => current && withReviewOutcome(current, result));
          if (!reviewClosed(result)) return;
          if (latestReport?.review_action_id === result.action_id) {
            const next = withReviewOutcome(latestReport, result);
            setLatestReport(next);
            const meta = getStatusMeta(next, lang);
            setFeedbackTone(meta.tone);
            setFeedbackTitle(meta.label);
            setFeedback([result.business_id, result.run_id, closedReviewWarning(result)
              ? tr(lang, "请人工核对完整台账，请勿重复提交。", "Check the full ledger manually. Do not resubmit.")
              : result.status === "SAVED"
              ? tr(lang, "原任务已确认保存", "Original save confirmed")
              : tr(lang, "原任务已确认未保存", "Original task confirmed unsaved")].join(" · "));
          }
          void onRefresh();
        }}
        onClose={() => setActiveReportModal(null)}
      />
    </div>
  );
};
