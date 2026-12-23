import React, { useEffect, useState } from "react";
import {
  AlertTriangle,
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
import { ROLE_LABELS, tr } from "../lib/i18n";
import { ExecutionReportModal, type ExecutionReportData } from "./ExecutionReportModal";
import type {
  AiEnhancementMeta,
  AppKind,
  DesktopAppProfile,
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
  onOpenApprovals: () => void;
  onOpenOnboarding: (kind: AppKind) => void;
  onOpenSettings?: () => void;
  onReloadSettings?: () => Promise<void>;
  onLocalScreenshots: (prod?: string, twin?: string) => void;
  onRefresh: () => Promise<void>;
}

const ROLES = ["leader", "scout", "weaver", "runner", "guardian", "auditor"] as const;

function asFieldReadbacks(raw: unknown): FieldReadbackItem[] | undefined {
  if (!Array.isArray(raw)) return undefined;
  return raw.filter((item): item is FieldReadbackItem => Boolean(item && typeof item === "object"));
}

function asStepTimeline(raw: unknown): StepTimelineItem[] | undefined {
  if (!Array.isArray(raw)) return undefined;
  return raw.filter((item): item is StepTimelineItem => Boolean(item && typeof item === "object"));
}

function buildReportFromResult(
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
    run_id: typeof res.run_id === "string" ? res.run_id : undefined,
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
    status: String(res.status || nested.status || "OK"),
    summary:
      typeof res.summary === "string"
        ? res.summary
        : typeof res.message === "string"
        ? res.message
        : typeof nested.summary === "string"
        ? nested.summary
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
    menu_command_executed:
      typeof res.menu_command_executed === "string" ? res.menu_command_executed : undefined,
    button_clicked: typeof res.button_clicked === "string" ? res.button_clicked : undefined,
    field_readbacks: fieldReadbacks,
    step_timeline: stepTimeline,
  };
}

export const WorkspaceView: React.FC<WorkspaceViewProps> = ({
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
  onOpenOnboarding,
  onOpenSettings,
  onReloadSettings,
  onLocalScreenshots,
  onRefresh,
}) => {
  const activeWeb =
    selectedKind === "web"
      ? webProfiles.find((p) => p.profile_id === selectedProfileId) || webProfiles[0] || null
      : null;
  const activeDesktop =
    selectedKind === "desktop"
      ? desktopProfiles.find((p) => p.profile_id === selectedProfileId) || desktopProfiles[0] || null
      : null;

  // Web execution state
  const [idemKey, setIdemKey] = useState("");
  const [vendor, setVendor] = useState("阿里云华东节点");
  const [amount, setAmount] = useState("15800");
  const [taxId, setTaxId] = useState("91330100MA2800001X");
  const [customValues, setCustomValues] = useState<Record<string, string>>({});

  // Desktop execution state
  const [deskGoal, setDeskGoal] = useState("");
  const [deskParams, setDeskParams] = useState<Array<{ key: string; value: string }>>([
    { key: "sample_rate", value: "100" },
  ]);
  const [deskDryRun, setDeskDryRun] = useState(false);
  const [deskApproved, setDeskApproved] = useState(false);

  // Common UI state
  const [running, setRunning] = useState(false);
  const [capturing, setCapturing] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [feedbackTitle, setFeedbackTitle] = useState("");
  const [feedbackTone, setFeedbackTone] = useState<"success" | "warn" | "error">("success");
  const [feedbackHints, setFeedbackHints] = useState<string[]>([]);
  const [splitViewport, setSplitViewport] = useState(true);
  const [roleFilter, setRoleFilter] = useState("");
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
  const [deskFieldValues, setDeskFieldValues] = useState<Record<string, string>>({});
  const [showAdvancedParams, setShowAdvancedParams] = useState(false);
  const [deskMeta, setDeskMeta] = useState<{ ai?: AiEnhancementMeta; skipped?: number } | null>(
    null
  );

  useEffect(() => {
    setCaptureMeta(null);
    setLatestReport(null);
    setCdpNotice("");
    setCustomMulti({});
    setFileNames({});
    setShowPwd({});
    setShowPathFallback({});
    setDeskFieldValues({});
    setShowAdvancedParams(false);
    setDeskMeta(null);
  }, [selectedKind, selectedProfileId]);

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
      const merged: TargetSystemProfile = {
        ...activeWeb,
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
            (ai?.enhanced ? ` · 视觉校对 (${ai.model_name || "VLM"})` : "") +
            (skippedN > 0 ? ` · 已忽略 ${skippedN} 个禁用/只读字段` : ""),
          `Re-detected ${fresh.custom_fields.length} form controls` +
            (ai?.enhanced ? ` · Vision-assisted (${ai.model_name || "VLM"})` : "") +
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

  const handleDesktopRediscover = async () => {
    if (!activeDesktop) return;
    setRediscoveringDesk(true);
    setFeedbackTone("success");
    setFeedbackTitle("");
    setFeedbackHints([]);
    try {
      const res = await api.discoverDesktopApp({
        title_regex: activeDesktop.window_title_regex,
        profile_id: activeDesktop.profile_id,
        save_profile: true,
        capture_preview: true,
      });
      onLocalScreenshots(res.screenshot_b64, res.som_screenshot_b64);
      extractCaptureMeta(res as unknown as Record<string, unknown>);
      setDeskMeta({
        ai: res.profile?.ai_enhancement,
        skipped: res.profile?.disabled_controls_skipped,
      });
      setFeedback(
        tr(
          lang,
          `已重新识别：${res.profile?.controls?.length ?? res.controls_discovered} 个可用控件 / ${res.menus_discovered} 项菜单`,
          `Re-discovered ${res.profile?.controls?.length ?? res.controls_discovered} usable controls / ${res.menus_discovered} menus`
        )
      );
      await onRefresh();
    } catch (err) {
      setFeedbackTone("error");
      setFeedbackTitle("");
      setFeedbackHints([]);
      setFeedback(formatStructuredError(err));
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

  useEffect(() => {
    if (!lightbox) return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setLightbox(null);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [lightbox]);

  const formatStructuredError = (err: unknown): string => {
    if (err instanceof ApiError) {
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

  useEffect(() => {
    if (activeWeb && activeWeb.custom_fields && activeWeb.custom_fields.length > 0) {
      const defaults: Record<string, string> = {};
      for (const f of activeWeb.custom_fields) {
        defaults[f.key] = f.default_value || "";
      }
      setCustomValues(defaults);
    }
  }, [activeWeb?.profile_id, activeWeb?.custom_fields]);

  useEffect(() => {
    if (activeDesktop) {
      setDeskParams([]);
      setDeskGoal("");
    }
  }, [activeDesktop?.profile_id]);

  const useCustomWebFields = Boolean(
    activeWeb &&
      activeWeb.custom_fields &&
      activeWeb.custom_fields.length > 0 &&
      !activeWeb.is_builtin_demo
  );

  const handleWebSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeWeb) return;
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
      const res = await api.triggerWebMcp({
        profile_id: activeWeb.profile_id,
        idempotency_key: idemKey.trim(),
        vendor: useCustomWebFields ? activeWeb.display_name : vendor.trim(),
        amount: useCustomWebFields ? 100 : Number(amount) || 100,
        tax_id: useCustomWebFields ? "CUSTOM-APP" : taxId.trim(),
        sync_treasury: activeWeb.profile_id === "dolibarr-erp-sync",
        payload: useCustomWebFields ? payload : {},
      });
      if (typeof res.screenshot_b64 === "string" && res.screenshot_b64.length > 1000) {
        onLocalScreenshots(res.screenshot_b64, typeof res.som_screenshot_b64 === "string" ? res.som_screenshot_b64 : undefined);
      }
      setLatestReport(
        buildReportFromResult(res, {
          app_type: "web",
          profile_id: activeWeb.profile_id,
          app_name: activeWeb.display_name,
        })
      );
      const st = String(res.status || "OK");
      if (st === "PENDING_APPROVAL") {
        setFeedbackTone("warn");
        setFeedbackTitle("PENDING_APPROVAL");
      } else {
        setFeedbackTone("success");
        setFeedbackTitle("");
      }
      setFeedback(
        `${st} · ${String(res.idempotency_key || "")} ${String(
          res.interrupt_id || res.audit_sha256 || ""
        )}`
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
    if (!activeDesktop) return;
    setCapturing(true);
    setFeedbackTone("success");
    setFeedbackTitle("");
    setFeedbackHints([]);
    try {
      const res = await api.captureDesktopSnapshot(
        activeDesktop.window_title_regex,
        activeDesktop.profile_id
      );
      onLocalScreenshots(res.screenshot_b64, res.som_screenshot_b64);
      extractCaptureMeta(res as unknown as Record<string, unknown>);
      setFeedback(
        tr(
          lang,
          `已抓拍窗口「${res.window_title}」：${res.controls_count} 控件 / ${res.som_marks_count} 处 SoM 标注（0 真实点击）`,
          `Captured '${res.window_title}': ${res.controls_count} controls / ${res.som_marks_count} SoM marks (0 actions)`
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

  const handleDesktopRun = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeDesktop) return;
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
      const paramsObj: Record<string, unknown> = {};
      const coerce = (v: string): string | number => {
        const t = v.trim();
        const asNum = Number(t);
        return Number.isFinite(asNum) && t !== "" ? asNum : t;
      };
      for (const [k, v] of Object.entries(deskFieldValues)) {
        if (!k.trim() || v.trim() === "") continue;
        paramsObj[k.trim()] = coerce(v);
      }
      for (const row of deskParams) {
        const k = row.key.trim();
        if (!k || row.value.trim() === "") continue;
        paramsObj[k] = coerce(row.value);
      }
      const res = await api.autoRunDesktopApp({
        title_regex: activeDesktop.window_title_regex,
        profile_id: activeDesktop.profile_id,
        goal: deskGoal.trim(),
        params: paramsObj,
        approved: deskApproved,
        dry_run_dialog_cancel: deskDryRun,
      });
      if (typeof res.snapshot_b64 === "string" || typeof res.som_screenshot_b64 === "string") {
        onLocalScreenshots(
          typeof res.snapshot_b64 === "string" ? res.snapshot_b64 : undefined,
          typeof res.som_screenshot_b64 === "string" ? res.som_screenshot_b64 : undefined
        );
      }
      extractCaptureMeta(res);
      setLatestReport(
        buildReportFromResult(res, {
          app_type: "desktop",
          profile_id: activeDesktop.profile_id,
          app_name: activeDesktop.display_name,
          goal: deskGoal.trim(),
        })
      );
      const status = String(res.status || "DONE");
      const msg = String(res.message || "");
      if (status === "NO_MATCH") {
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
        setFeedbackTone("warn");
        setFeedbackTitle("PENDING_APPROVAL");
        setFeedbackHints([]);
        setFeedback(msg || tr(lang, "已触发高危审批挂起，请前往审批中心放行。", "High-risk action suspended for HITL approval."));
      } else {
        setFeedbackTone("success");
        setFeedbackTitle("");
        setFeedbackHints([]);
        setFeedback(`${status} · ${msg}`);
      }
      await onRefresh();
    } catch (err) {
      setFeedbackTone("error");
      setFeedbackTitle("");
      setFeedbackHints([]);
      setFeedback(formatStructuredError(err));
    } finally {
      setRunning(false);
    }
  };

  const copyHash = (h: string) => {
    navigator.clipboard?.writeText(h).catch(() => {});
    setCopiedHash(h);
    setTimeout(() => setCopiedHash(""), 1200);
  };

  const filteredFeed = roleFilter ? feed.filter((f) => f.role === roleFilter) : feed;
  const deskCleanMenus = (m: Record<string, number> | undefined) =>
    Object.keys(m || {}).filter((k) => !k.endsWith("> -") && !k.endsWith(">-") && k.trim() !== "-");
  const quickMenus = activeDesktop ? deskCleanMenus(activeDesktop.menu_commands) : [];
  const deskEditControls = activeDesktop
    ? activeDesktop.controls.filter((c) => c.control_type === "Edit" || c.control_type === "ComboBox")
    : [];
  const deskActionControls = activeDesktop
    ? activeDesktop.controls.filter(
        (c) =>
          c.control_type === "Button" ||
          c.control_type === "CheckBox" ||
          c.control_type === "RadioButton"
      )
    : [];
  const deskAi = deskMeta?.ai ?? activeDesktop?.ai_enhancement;
  const deskSkipped = deskMeta?.skipped ?? activeDesktop?.disabled_controls_skipped ?? 0;
  const deskSuggestions = (deskAi?.suggestions || []).filter((s) => s && s.trim());

  const twinVerif = (overview?.last_twin_verification || {}) as Record<string, unknown>;
  const verifReport = (twinVerif.verification_report || {}) as {
    outbound_prod_calls?: number;
    results?: Array<{ case_id: string; pre_ok: boolean; payload_ok: boolean; post_ok: boolean; passed: boolean; detail?: string }>;
  };

  return (
    <div className="mx-auto max-w-7xl space-y-5 pb-12">
      {/* Top Target Selector & Status Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 bg-white px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-3">
          <div className="flex items-center gap-2">
            {selectedKind === "desktop" ? (
              <Monitor className="h-4 w-4 text-slate-500" />
            ) : (
              <Globe className="h-4 w-4 text-slate-500" />
            )}
            <select
              aria-label="Active Application"
              value={`${selectedKind}:${selectedProfileId}`}
              onChange={(e) => {
                const [k, pid] = e.target.value.split(":");
                onSelectTarget(k as AppKind, pid);
              }}
              className="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium text-slate-900 focus:border-slate-500 focus:outline-none"
            >
              <optgroup label={tr(lang, "已接入 Web 应用", "Connected Web Apps")}>
                {webProfiles
                  .filter((p) => !p.is_builtin_demo)
                  .map((p) => (
                    <option key={p.profile_id} value={`web:${p.profile_id}`}>
                      [Web] {p.display_name}
                    </option>
                  ))}
              </optgroup>
              <optgroup label={tr(lang, "Windows 桌面软件", "Windows Desktop Apps")}>
                {desktopProfiles.map((p) => (
                  <option key={p.profile_id} value={`desktop:${p.profile_id}`}>
                    [Desktop] {p.display_name}
                  </option>
                ))}
              </optgroup>
              <optgroup label={tr(lang, "内置教程靶场", "Built-in Tutorial Targets")}>
                {webProfiles
                  .filter((p) => p.is_builtin_demo && p.profile_id !== "internal-expense-ticket")
                  .map((p) => (
                    <option key={p.profile_id} value={`web:${p.profile_id}`}>
                      [教程] {p.display_name}
                    </option>
                  ))}
              </optgroup>
            </select>
          </div>

          <span
            className={`rounded bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-600 ${
              developerMode ? "font-mono" : ""
            }`}
          >
            {developerMode
              ? selectedKind === "web"
                ? `Skill v${skillVersion}`
                : "Win32 Zero-Touch"
              : selectedKind === "web"
              ? tr(lang, "网页自动化", "Web Automation")
              : tr(lang, "桌面操控", "Desktop Control")}
          </span>
          {overview && overview.active_faults.length > 0 && (
            <span className="rounded border border-amber-200 bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-800">
              {tr(lang, "教程故障注入：", "Chaos Faults: ")}
              {overview.active_faults.join(", ")}
            </span>
          )}
        </div>

        <div className="flex items-center gap-2">
          {pendingInterrupts.length > 0 && (
            <button
              type="button"
              onClick={onOpenApprovals}
              className="inline-flex items-center gap-1.5 rounded-md border border-amber-300 bg-amber-50 px-2.5 py-1.5 text-xs font-medium text-amber-900 hover:bg-amber-100"
            >
              <ShieldAlert className="h-3.5 w-3.5" />
              {pendingInterrupts.length} {tr(lang, "条待审批", "Pending HITL")}
            </button>
          )}
          <button
            type="button"
            onClick={() => onOpenOnboarding(selectedKind)}
            className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <Plus className="h-3.5 w-3.5" />
            {tr(lang, "接入新应用", "Connect App")}
          </button>
        </div>
      </div>

      {/* Main 12-Col Grid: Left Action Panel (4) + Right Viewports & Swarm (8) */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
        {/* Left Adaptive Execution Panel */}
        <div className="rounded-lg border border-slate-200 bg-white p-4 lg:col-span-4">
          {selectedKind === "web" && activeWeb ? (
            <form onSubmit={handleWebSubmit} className="space-y-4">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold text-slate-900">
                  {developerMode
                    ? tr(lang, "Web 任务执行", "Web Task Runner")
                    : tr(lang, "表单执行", "Form Runner")}
                </h2>
                {developerMode && (
                  <span className="font-mono text-[11px] text-slate-400">
                    {activeWeb.profile_id}
                  </span>
                )}
              </div>

              {/* Compact Current Browser Mode Strip */}
              <div
                data-testid="browser-mode-strip"
                className="space-y-2 rounded-md border border-slate-200 bg-slate-50/70 px-3 py-2.5 text-[11px]"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 font-medium text-slate-700">
                    <span
                      className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                        browserMode === "resident" && residentBrowserOpen
                          ? "bg-emerald-500"
                          : browserMode === "cdp"
                          ? cdpConnected
                            ? "bg-emerald-500"
                            : "bg-amber-500"
                          : "bg-slate-400"
                      }`}
                    />
                    <span>
                      {browserMode === "resident"
                        ? tr(lang, "常驻窗口 · 填完保留", "Resident · Keeps Open")
                        : browserMode === "cdp"
                        ? cdpConnected
                          ? tr(lang, "CDP 已连接", "CDP Connected")
                          : tr(lang, "CDP 未连接", "CDP Disconnected")
                        : browserMode === "headless"
                        ? tr(lang, "静默运行", "Headless")
                        : tr(lang, "可见窗口", "Visible Window")}
                    </span>
                  </div>
                  {onOpenSettings && (
                    <button
                      type="button"
                      onClick={onOpenSettings}
                      className="inline-flex items-center gap-1 rounded border border-slate-200 bg-white px-2 py-0.5 text-[11px] font-medium text-slate-600 hover:bg-slate-100 hover:text-slate-900"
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
                    disabled={openingResident}
                    onClick={handleOpenResident}
                    className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-800 transition hover:bg-slate-100 disabled:opacity-50"
                  >
                    {openingResident ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <ExternalLink className="h-3 w-3" />
                    )}
                    {openingResident
                      ? tr(lang, "正在打开...", "Opening...")
                      : tr(lang, "打开常驻窗口", "Open Window")}
                  </button>
                  <button
                    type="button"
                    data-testid="workspace-rediscover-web-btn"
                    disabled={rediscovering || !targetEntryUrl}
                    onClick={handleRediscoverWeb}
                    className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 transition hover:bg-slate-100 disabled:opacity-50"
                  >
                    {rediscovering ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <RefreshCw className="h-3 w-3" />
                    )}
                    {rediscovering
                      ? tr(lang, "识别中...", "Scanning...")
                      : tr(lang, "重新识别字段", "Re-scan Fields")}
                  </button>
                  <button
                    type="button"
                    disabled={launchingCdp}
                    onClick={handleQuickLaunchCdp}
                    className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-100 disabled:opacity-50"
                  >
                    {launchingCdp ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <ExternalLink className="h-3 w-3" />
                    )}
                    {browserChannel === "chrome" ? "CDP Chrome" : "CDP Edge"}
                  </button>
                </div>

                {cdpNotice && (
                  <div className="border-t border-slate-200/70 pt-1.5 text-[11px] text-slate-600">
                    {cdpNotice}
                  </div>
                )}
              </div>

              {(activeWeb.ai_enhancement?.enhanced || (activeWeb.skipped_fields?.length ?? 0) > 0) && (
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-slate-500">
                  {activeWeb.ai_enhancement?.enhanced && (
                    <span>
                      {tr(
                        lang,
                        `视觉校对 (${activeWeb.ai_enhancement.model_name || "VLM"})`,
                        `Vision-assisted (${activeWeb.ai_enhancement.model_name || "VLM"})`
                      )}
                    </span>
                  )}
                  {(activeWeb.skipped_fields?.length ?? 0) > 0 && (
                    <span>
                      {tr(
                        lang,
                        `已忽略 ${activeWeb.skipped_fields?.length} 个禁用/只读字段`,
                        `${activeWeb.skipped_fields?.length} disabled/read-only skipped`
                      )}
                    </span>
                  )}
                </div>
              )}

              {useCustomWebFields ? (
                <div className="space-y-3">
                  <div>
                    <label className="block text-xs font-medium text-slate-600">
                      {developerMode
                        ? tr(lang, "幂等单号（留空自动）", "Idempotency Key (Auto)")
                        : tr(lang, "任务单号（留空自动生成）", "Task Reference (Auto)")}
                    </label>
                    <input
                      type="text"
                      value={idemKey}
                      onChange={(e) => setIdemKey(e.target.value)}
                      placeholder="AUTO RUN-KEY"
                      className="mt-1 w-full rounded-md border border-slate-200 px-3 py-2 font-mono text-xs focus:border-slate-500 focus:outline-none"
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
                      <div key={field.key}>
                        <label className="block text-xs font-medium text-slate-700">
                          {field.label || field.key}
                          {field.required && <span className="ml-0.5 text-rose-500">*</span>}
                          {developerMode && (
                            <span className="ml-1.5 font-mono text-[10px] text-slate-400">
                              {field.selector}
                            </span>
                          )}
                        </label>
                        {field.field_type === "textarea" ? (
                          <textarea
                            rows={2}
                            required={field.required}
                            value={currentVal}
                            onChange={(e) =>
                              setCustomValues({ ...customValues, [field.key]: e.target.value })
                            }
                            className="mt-1 w-full rounded-md border border-slate-200 px-3 py-2 text-xs focus:border-slate-500 focus:outline-none"
                          />
                        ) : field.field_type === "select" && field.multiple && field.options && field.options.length > 0 ? (
                          <div className="mt-1.5 flex flex-wrap gap-1.5 rounded-md border border-slate-200 bg-slate-50/60 p-2 text-xs">
                            {field.options.map((opt, idx) => {
                              const selectedList = customMulti[field.key] || [];
                              const checked = selectedList.includes(opt);
                              return (
                                <label
                                  key={`${opt}-${idx}`}
                                  className={`flex cursor-pointer items-center gap-1.5 rounded border px-2 py-1 transition ${
                                    checked
                                      ? "border-slate-900 bg-slate-100 font-medium text-slate-900"
                                      : "border-slate-200 bg-white text-slate-700 hover:border-slate-300"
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
                                    className="h-3 w-3 rounded border-slate-300 accent-slate-900"
                                  />
                                  <span>{opt}</span>
                                </label>
                              );
                            })}
                          </div>
                        ) : field.field_type === "select" && field.options && field.options.length > 0 ? (
                          <select
                            required={field.required}
                            value={currentVal}
                            onChange={(e) =>
                              setCustomValues({ ...customValues, [field.key]: e.target.value })
                            }
                            className="mt-1 w-full rounded-md border border-slate-200 bg-white px-3 py-2 text-xs focus:border-slate-500 focus:outline-none"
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
                              className="accent-slate-900"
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
                            <div className="mt-1.5 space-y-1.5 rounded-md border border-slate-200 bg-slate-50/60 p-2.5 text-xs">
                              <div className="flex items-center justify-between text-[10px] text-slate-500">
                                <span>{tr(lang, "单选选项", "Single-choice option")}</span>
                                {currentVal && (
                                  <button
                                    type="button"
                                    onClick={() =>
                                      setCustomValues({ ...customValues, [field.key]: "" })
                                    }
                                    className="text-slate-500 hover:text-slate-900 hover:underline"
                                  >
                                    {tr(lang, "清除 / 跳过", "Clear / Skip")}
                                  </button>
                                )}
                              </div>
                              <div className="flex flex-wrap gap-2">
                                <label className="flex cursor-pointer items-center gap-1.5 rounded border border-slate-200 bg-white px-2.5 py-1 text-slate-500 hover:border-slate-300">
                                  <input
                                    type="radio"
                                    className="accent-slate-900"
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
                                    className="flex cursor-pointer items-center gap-1.5 rounded border border-slate-200 bg-white px-2.5 py-1 text-slate-700 hover:border-slate-400"
                                  >
                                    <input
                                      type="radio"
                                      className="accent-slate-900"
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
                            <label className="mt-1.5 flex cursor-pointer items-center justify-between gap-2 rounded-md border border-slate-200 bg-slate-50/60 px-3 py-2 text-xs text-slate-700 hover:bg-slate-100/70">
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
                                  className="h-3.5 w-3.5 rounded-full border-slate-300 accent-slate-900"
                                />
                                <span>{field.label || field.key}</span>
                              </span>
                              <span className="rounded bg-slate-200/70 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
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
                              className="h-9 w-11 shrink-0 cursor-pointer rounded-md border border-slate-200 bg-white p-0.5"
                            />
                            <input
                              type="text"
                              required={field.required}
                              value={currentVal}
                              placeholder="#3b82f6"
                              onChange={(e) =>
                                setCustomValues({ ...customValues, [field.key]: e.target.value })
                              }
                              className="min-w-0 flex-1 rounded-md border border-slate-200 px-3 py-2 font-mono text-xs focus:border-slate-500 focus:outline-none"
                            />
                            {currentVal && (
                              <button
                                type="button"
                                onClick={() =>
                                  setCustomValues({ ...customValues, [field.key]: "" })
                                }
                                className="rounded px-2 py-1 text-[11px] text-slate-400 hover:bg-slate-100 hover:text-slate-700"
                              >
                                {tr(lang, "跳过", "Clear")}
                              </button>
                            )}
                          </div>
                        ) : field.field_type === "range" ? (
                          <div className="mt-1.5 space-y-1.5 rounded-md border border-slate-200 bg-slate-50/60 px-3 py-2">
                            <div className="flex items-center gap-2.5">
                              <input
                                type="range"
                                min={0}
                                max={100}
                                step={1}
                                value={rangeNumVal}
                                onChange={(e) =>
                                  setCustomValues({ ...customValues, [field.key]: e.target.value })
                                }
                                className="h-2 flex-1 cursor-pointer accent-slate-900"
                              />
                              <span className="min-w-[3.2rem] rounded bg-white px-2 py-0.5 text-center font-mono text-xs font-semibold tabular-nums text-slate-800 ring-1 ring-slate-200">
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
                                  className="text-slate-500 hover:text-slate-900 hover:underline"
                                >
                                  {tr(lang, "清除 / 跳过", "Clear")}
                                </button>
                              )}
                            </div>
                          </div>
                        ) : field.field_type === "password" ? (
                          <div className="relative mt-1">
                            <input
                              type={showPwd[field.key] ? "text" : "password"}
                              required={field.required}
                              autoComplete="new-password"
                              value={currentVal}
                              placeholder={tr(lang, "输入密码（日志与回读自动脱敏）", "Enter password (redacted in logs)")}
                              onChange={(e) =>
                                setCustomValues({ ...customValues, [field.key]: e.target.value })
                              }
                              className="w-full rounded-md border border-slate-200 py-2 pr-9 pl-3 text-xs focus:border-slate-500 focus:outline-none"
                            />
                            <button
                              type="button"
                              onClick={() =>
                                setShowPwd((prev) => ({ ...prev, [field.key]: !prev[field.key] }))
                              }
                              aria-label="Toggle password visibility"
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
                          <div className="mt-1 space-y-2 rounded-md border border-slate-200 bg-slate-50/60 p-2.5">
                            <div className="flex flex-wrap items-center gap-2">
                              <input
                                type="file"
                                multiple={Boolean(field.multiple)}
                                accept={field.accept || undefined}
                                onChange={(e) => handleStageFiles(field, e.target)}
                                className="block w-full text-[11px] text-slate-600 file:mr-2.5 file:cursor-pointer file:rounded file:border-0 file:bg-slate-900 file:px-2.5 file:py-1 file:text-[11px] file:font-medium file:text-white hover:file:bg-slate-800"
                              />
                              {uploadingKey === field.key && (
                                <span className="inline-flex items-center gap-1 text-[11px] text-slate-600">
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
                                    className="inline-flex items-center gap-1 rounded border border-slate-200 bg-white px-2 py-0.5 text-[11px] text-slate-700"
                                  >
                                    <span className="max-w-[180px] truncate">{fname}</span>
                                    <button
                                      type="button"
                                      onClick={() => clearStagedFile(field, idx)}
                                      aria-label="Remove file"
                                      className="text-slate-400 hover:text-rose-600"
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
                              <input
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
                                className="w-full rounded-md border border-slate-200 bg-white px-2.5 py-1.5 font-mono text-[11px] focus:border-slate-500 focus:outline-none"
                              />
                            )}
                          </div>
                        ) : (
                          <input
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
                            required={field.required}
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
                            className="mt-1 w-full rounded-md border border-slate-200 px-3 py-2 text-xs focus:border-slate-500 focus:outline-none"
                          />
                        )}
                      </div>
                    );
                  })}
                </div>
              ) : (
                <div className="space-y-3">
                  <div>
                    <label className="block text-xs font-medium text-slate-600">
                      {developerMode
                        ? tr(lang, "幂等单号（留空自动生成）", "Idempotency Key (Auto)")
                        : tr(lang, "任务单号（留空自动生成）", "Order Reference (Auto)")}
                    </label>
                    <input
                      type="text"
                      value={idemKey}
                      onChange={(e) => setIdemKey(e.target.value)}
                      placeholder="AUTO BB-KEY"
                      className="mt-1 w-full rounded-md border border-slate-200 px-3 py-2 font-mono text-xs focus:border-slate-500 focus:outline-none"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-600">
                      {tr(lang, "供应商 / 主体名称", "Vendor / Entity")}
                    </label>
                    <input
                      type="text"
                      required
                      value={vendor}
                      onChange={(e) => setVendor(e.target.value)}
                      className="mt-1 w-full rounded-md border border-slate-200 px-3 py-2 text-xs focus:border-slate-500 focus:outline-none"
                    />
                  </div>
                  <div className="grid grid-cols-2 gap-2.5">
                    <div>
                      <label className="block text-xs font-medium text-slate-600">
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
                        type="number"
                        step="0.01"
                        required
                        value={amount}
                        onChange={(e) => setAmount(e.target.value)}
                        className="mt-1 w-full rounded-md border border-slate-200 px-3 py-2 font-mono text-xs tabular-nums focus:border-slate-500 focus:outline-none"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-medium text-slate-600">
                        {activeWeb.profile_id === "legacy-expense-portal"
                          ? tr(lang, "成本中心", "Cost Center")
                          : tr(lang, "税号 / 标识", "Tax ID")}
                      </label>
                      <input
                        type="text"
                        required
                        value={taxId}
                        onChange={(e) => setTaxId(e.target.value)}
                        className="mt-1 w-full rounded-md border border-slate-200 px-3 py-2 font-mono text-xs focus:border-slate-500 focus:outline-none"
                      />
                    </div>
                  </div>
                </div>
              )}

              <button
                type="submit"
                disabled={running}
                className="flex w-full items-center justify-center gap-2 rounded-md bg-slate-900 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                {running ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
                {running
                  ? tr(lang, "正在执行任务...", "Running Task...")
                  : useCustomWebFields && !developerMode
                  ? tr(lang, "填写并提交", "Fill & Submit")
                  : tr(lang, "执行虚拟 MCP 任务", "Run Virtual MCP Task")}
              </button>
            </form>
          ) : selectedKind === "desktop" && activeDesktop ? (
            <form onSubmit={handleDesktopRun} className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-sm font-semibold text-slate-900">
                  {tr(lang, "桌面窗口操控", "Desktop Control")}
                </h2>
                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    disabled={capturing}
                    onClick={handleDesktopSnapshot}
                    className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                  >
                    {capturing ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <Camera className="h-3 w-3" />
                    )}
                    {tr(lang, "抓拍画面", "Snapshot")}
                  </button>
                  <button
                    type="button"
                    data-testid="workspace-rediscover-desktop-btn"
                    disabled={rediscoveringDesk}
                    onClick={handleDesktopRediscover}
                    className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                  >
                    {rediscoveringDesk ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <RefreshCw className="h-3 w-3" />
                    )}
                    {rediscoveringDesk
                      ? tr(lang, "识别中...", "Scanning...")
                      : tr(lang, "刷新控件", "Re-scan")}
                  </button>
                </div>
              </div>

              {(deskAi?.enhanced || deskSkipped > 0) && (
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-slate-500">
                  {deskAi?.enhanced && (
                    <span data-testid="workspace-desk-ai-badge">
                      {tr(
                        lang,
                        `视觉校对 (${deskAi.model_name || "VLM"}：优化 ${deskAi.renamed_count ?? 0} · 剔除 ${deskAi.pruned_count ?? 0})`,
                        `Vision-assisted (${deskAi.model_name || "VLM"}: ${deskAi.renamed_count ?? 0} renamed · ${deskAi.pruned_count ?? 0} pruned)`
                      )}
                    </span>
                  )}
                  {deskSkipped > 0 && (
                    <span>
                      {tr(
                        lang,
                        `已过滤 ${deskSkipped} 项无效控件`,
                        `${deskSkipped} invalid controls filtered`
                      )}
                    </span>
                  )}
                </div>
              )}

              {developerMode ? (
                <div className="rounded-md border border-slate-200 bg-slate-50 px-3 py-1.5 font-mono text-[11px] text-slate-600">
                  regex: {activeDesktop.window_title_regex}
                </div>
              ) : (
                <div className="rounded-md border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs text-slate-600">
                  {tr(lang, "目标软件：", "Target App: ")}
                  <strong className="font-medium text-slate-900">{activeDesktop.display_name}</strong>
                </div>
              )}

              <div>
                <label className="block text-xs font-medium text-slate-700">
                  {tr(lang, "操作指令", "Command / Goal")}
                </label>
                <input
                  type="text"
                  value={deskGoal}
                  onChange={(e) => setDeskGoal(e.target.value)}
                  placeholder={tr(lang, "例如：运行仿真 / Customize SystemView", "e.g., Run Simulation / Customize SystemView")}
                  className="mt-1 w-full rounded-md border border-slate-200 px-3 py-2 text-xs focus:border-slate-500 focus:outline-none"
                />
              </div>

              {/* 1. Fillable Inputs */}
              <div className="space-y-2 rounded-md border border-slate-200 bg-slate-50/50 p-3">
                <div className="text-xs font-semibold text-slate-800">
                  {tr(lang, "输入框", "Input Fields")}
                  <span className="ml-1.5 font-normal tabular-nums text-slate-400">
                    ({deskEditControls.length})
                  </span>
                </div>
                {deskEditControls.length > 0 ? (
                  <div className="space-y-2">
                    {deskEditControls.map((c) => (
                      <div key={c.field_key}>
                        <label className="flex items-center justify-between gap-2 text-[11px] font-medium text-slate-700">
                          <span className="truncate">{c.control_name || c.field_key}</span>
                          {developerMode && (
                            <span className="shrink-0 font-mono text-[10px] text-slate-400">
                              {c.field_key} · {c.control_type}
                            </span>
                          )}
                        </label>
                        <input
                          type="text"
                          value={deskFieldValues[c.field_key] ?? ""}
                          onChange={(e) =>
                            setDeskFieldValues((prev) => ({
                              ...prev,
                              [c.field_key]: e.target.value,
                            }))
                          }
                          placeholder={tr(lang, `填写 ${c.control_name || c.field_key}...`, `Value for ${c.control_name || c.field_key}...`)}
                          className="mt-0.5 w-full rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs focus:border-slate-500 focus:outline-none"
                        />
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="rounded border border-dashed border-slate-200 bg-white px-3 py-2 text-[11px] text-slate-500">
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
                  {tr(lang, "高级自定义参数", "Advanced Custom Parameters")}
                </button>
                {showAdvancedParams && (
                  <div className="space-y-1.5 border-t border-slate-200/70 pt-2">
                    <div className="flex justify-end">
                      <button
                        type="button"
                        onClick={() => setDeskParams([...deskParams, { key: "", value: "" }])}
                        className="inline-flex items-center gap-0.5 text-[11px] font-medium text-slate-600 hover:text-slate-900"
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
                          className="w-1/2 rounded-md border border-slate-200 bg-white px-2.5 py-1.5 font-mono text-xs focus:border-slate-500 focus:outline-none"
                        />
                        <input
                          value={row.value}
                          onChange={(e) =>
                            setDeskParams(
                              deskParams.map((r, i) => (i === idx ? { ...r, value: e.target.value } : r))
                            )
                          }
                          placeholder="value"
                          className="w-1/2 rounded-md border border-slate-200 bg-white px-2.5 py-1.5 font-mono text-xs focus:border-slate-500 focus:outline-none"
                        />
                        <button
                          type="button"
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

              {/* 2. Available Buttons, CheckBoxes, RadioButtons & Suggestions */}
              {(deskActionControls.length > 0 || deskSuggestions.length > 0) && (
                <div className="space-y-2 rounded-md border border-slate-200 bg-slate-50/50 p-3">
                  <div className="text-xs font-semibold text-slate-800">
                    {tr(lang, "按钮与开关", "Buttons & Toggles")}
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
                            className="rounded border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 transition hover:border-slate-400 hover:text-slate-900"
                          >
                            {label}
                            {c.control_type === "CheckBox" && " [ ]"}
                            {c.control_type === "RadioButton" && " ( )"}
                          </button>
                        );
                      })}
                    </div>
                  )}
                  {deskSuggestions.length > 0 && (
                    <div className="space-y-1.5 border-t border-slate-200/70 pt-2">
                      <div className="text-[10px] font-medium text-slate-500">
                        {tr(lang, "常用操作建议", "Suggested Actions")}
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        {deskSuggestions.map((s, idx) => (
                          <button
                            key={`${s}-${idx}`}
                            type="button"
                            onClick={() => setDeskGoal(s)}
                            className="rounded border border-slate-200 bg-white px-2 py-0.5 text-[11px] text-slate-700 hover:border-slate-400 hover:text-slate-900"
                          >
                            {s}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              )}

              {/* 3. Top Menu Quick Commands */}
              {quickMenus.length > 0 && (
                <div className="space-y-2 rounded-md border border-slate-200 bg-slate-50/50 p-3">
                  <div className="text-xs font-semibold text-slate-800">
                    {tr(lang, "菜单命令", "Menu Commands")}
                    <span className="ml-1.5 font-normal tabular-nums text-slate-400">
                      ({quickMenus.length})
                    </span>
                  </div>
                  <div className="flex max-h-32 flex-wrap gap-1.5 overflow-y-auto">
                    {quickMenus.slice(0, 24).map((m) => (
                      <button
                        key={m}
                        type="button"
                        onClick={() => setDeskGoal(m)}
                        className="rounded border border-slate-200 bg-white px-2 py-0.5 font-mono text-[10px] text-slate-700 hover:border-slate-400 hover:text-slate-900"
                      >
                        {m}
                      </button>
                    ))}
                  </div>
                </div>
              )}

              <div className="space-y-1.5 rounded-md border border-slate-200 bg-slate-50/50 p-2.5 text-xs text-slate-700">
                <label className="flex cursor-pointer items-center gap-2">
                  <input
                    type="checkbox"
                    className="accent-slate-900"
                    checked={deskDryRun}
                    onChange={(e) => setDeskDryRun(e.target.checked)}
                  />
                  {tr(lang, "安全演练模式（弹窗校验回读后点 Cancel）", "Safe Dry-Run (Click Cancel after dialog readback)")}
                </label>
                <label className="flex cursor-pointer items-center gap-2">
                  <input
                    type="checkbox"
                    className="accent-slate-900"
                    checked={deskApproved}
                    onChange={(e) => setDeskApproved(e.target.checked)}
                  />
                  {tr(lang, "本次已预授权高危动作（跳过 HITL 拦截）", "Pre-approve high-risk action")}
                </label>
              </div>

              <button
                type="submit"
                disabled={running}
                className="flex w-full items-center justify-center gap-2 rounded-md bg-slate-900 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                {running ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
                {running
                  ? tr(lang, "执行中...", "Executing...")
                  : tr(lang, "执行操作", "Execute")}
              </button>
            </form>
          ) : (
            <div className="py-10 text-center text-xs text-slate-500">
              {tr(lang, "请先在应用目录选择或接入一个目标系统。", "Select or connect a target app first.")}
            </div>
          )}

          {feedback && (
            <div
              className={`mt-4 rounded-md border px-3 py-2.5 text-xs break-words ${
                feedbackTone === "error"
                  ? "border-rose-200 bg-rose-50 text-rose-700"
                  : feedbackTone === "warn"
                  ? "border-amber-200 bg-amber-50 text-amber-900"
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
                      <div className="mb-1 text-[10px] font-medium text-amber-800">
                        {tr(lang, "可点击选用候选目标：", "Click a suggested menu/button:")}
                      </div>
                      <div className="flex flex-wrap gap-1">
                        {feedbackHints.map((hint) => (
                          <button
                            key={hint}
                            type="button"
                            onClick={() => setDeskGoal(hint)}
                            className="rounded border border-amber-300 bg-white px-2 py-0.5 font-mono text-[11px] font-medium text-amber-900 hover:bg-amber-100"
                          >
                            {hint}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              ) : (
                <div className="font-mono whitespace-pre-wrap">{feedback}</div>
              )}
              {latestReport && !running && (
                <div className="mt-2.5 border-t border-slate-900/10 pt-2">
                  <button
                    type="button"
                    data-testid="open-readback-report-btn"
                    onClick={() => setActiveReportModal(latestReport)}
                    className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-800 transition hover:bg-slate-50"
                  >
                    <FileCheck2 className="h-3.5 w-3.5 text-emerald-600" />
                    <span>{tr(lang, "查看写入回读报告", "View Readback Report")}</span>
                    {latestReport.field_readbacks && latestReport.field_readbacks.length > 0 && (
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] font-semibold tabular-nums text-slate-700">
                        {latestReport.field_readbacks.filter((r) => r.matched).length}/
                        {latestReport.field_readbacks.length}
                      </span>
                    )}
                  </button>
                </div>
              )}
            </div>
          )}
        </div>

        {/* Right Viewports + Execution Log */}
        <div className="space-y-4 lg:col-span-8">
          {/* Live Dual Viewports */}
          <div className="rounded-lg border border-slate-200 bg-white p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <h2 className="text-sm font-semibold text-slate-900">
                  {tr(lang, "画面预览", "Live Preview")}
                </h2>
                <button
                  type="button"
                  onClick={() => setTwinModalOpen(true)}
                  className="rounded border border-slate-200 bg-slate-50 px-2 py-0.5 font-mono text-[11px] font-medium text-slate-600 hover:bg-slate-100"
                >
                  {tr(lang, "沙箱校验 · 外发 0", "Sandbox · Outbound 0")}
                </button>
              </div>
              <div className="inline-flex rounded-md border border-slate-200 bg-slate-50 p-0.5 text-xs">
                <button
                  type="button"
                  onClick={() => setSplitViewport(false)}
                  className={`inline-flex items-center gap-1 rounded px-2.5 py-1 ${
                    !splitViewport ? "bg-white font-medium text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
                  }`}
                >
                  <Square className="h-3 w-3" />
                  {tr(lang, "单画面", "Single")}
                </button>
                <button
                  type="button"
                  onClick={() => setSplitViewport(true)}
                  className={`inline-flex items-center gap-1 rounded px-2.5 py-1 ${
                    splitViewport ? "bg-white font-medium text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
                  }`}
                >
                  <Columns2 className="h-3 w-3" />
                  {tr(lang, "双画面", "Split")}
                </button>
              </div>
            </div>

            <div className={`grid gap-3 ${splitViewport ? "grid-cols-1 md:grid-cols-2" : "grid-cols-1"}`}>
              <div className="overflow-hidden rounded-md border border-slate-200 bg-[#111317]">
                <div className="flex items-center justify-between gap-2 border-b border-white/10 px-3 py-1.5 text-[11px] text-slate-300">
                  <span className="flex min-w-0 items-center gap-1.5 font-medium">
                    <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-emerald-400" />
                    <span className="truncate">
                      {selectedKind === "desktop"
                        ? tr(lang, "当前窗口", "Current Window")
                        : tr(lang, "目标页面", "Target Page")}
                    </span>
                  </span>
                  <div className="flex shrink-0 items-center gap-1.5">
                    {formatCaptureBadge(captureMeta) ? (
                      <span className="rounded bg-white/10 px-1.5 py-0.5 font-mono text-[10px] tabular-nums text-slate-200">
                        {formatCaptureBadge(captureMeta)}
                      </span>
                    ) : developerMode ? (
                      <span className="font-mono text-slate-500">PNG Stream</span>
                    ) : null}
                    {liveProdB64 && (
                      <button
                        type="button"
                        onClick={() => setLightbox("prod")}
                        title={tr(lang, "点击放大高清原图", "Zoom full-resolution image")}
                        className="rounded p-1 text-slate-400 transition hover:bg-white/10 hover:text-white"
                      >
                        <Maximize2 className="h-3.5 w-3.5" />
                      </button>
                    )}
                  </div>
                </div>
                <div className="flex h-72 items-center justify-center bg-[#111317] p-2">
                  {liveProdB64 ? (
                    <img
                      src={`data:image/png;base64,${liveProdB64}`}
                      alt="Production Live"
                      onClick={() => setLightbox("prod")}
                      title={tr(lang, "点击放大查看高清原图", "Click to inspect full-resolution PNG")}
                      className="max-h-full max-w-full cursor-zoom-in rounded-sm object-contain transition hover:opacity-95"
                    />
                  ) : (
                    <span className="text-xs text-slate-500">
                      {tr(lang, "执行任务或抓拍窗口后在此显示画面", "Run a task or capture a window to preview frames")}
                    </span>
                  )}
                </div>
              </div>

              {splitViewport && (
                <div className="overflow-hidden rounded-md border border-slate-200 bg-[#111317]">
                  <div className="flex items-center justify-between gap-2 border-b border-white/10 px-3 py-1.5 text-[11px] text-slate-300">
                    <span className="flex min-w-0 items-center gap-1.5 font-medium">
                      <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-amber-400" />
                      <span className="truncate">
                        {tr(lang, "离线标注预览 (SoM)", "Offline SoM Preview")}
                      </span>
                    </span>
                    <div className="flex shrink-0 items-center gap-1.5">
                      <span className="font-mono text-[10px] text-slate-400">
                        {developerMode ? "outbound_calls == 0" : tr(lang, "本地隔离", "Isolated")}
                      </span>
                      {liveTwinB64 && (
                        <button
                          type="button"
                          onClick={() => setLightbox("twin")}
                          title={tr(lang, "点击放大 SoM 高清标注图", "Zoom full-resolution SoM image")}
                          className="rounded p-1 text-slate-400 transition hover:bg-white/10 hover:text-white"
                        >
                          <Maximize2 className="h-3.5 w-3.5" />
                        </button>
                      )}
                    </div>
                  </div>
                  <div className="flex h-72 items-center justify-center bg-[#111317] p-2">
                    {liveTwinB64 ? (
                      <img
                        src={`data:image/png;base64,${liveTwinB64}`}
                        alt="Conch Shadow Twin SoM"
                        onClick={() => setLightbox("twin")}
                        title={tr(lang, "点击放大查看高清 SoM 标注", "Click to inspect full-resolution SoM PNG")}
                        className="max-h-full max-w-full cursor-zoom-in rounded-sm object-contain transition hover:opacity-95"
                      />
                    ) : (
                      <span className="text-xs text-slate-500">
                        {tr(lang, "界面自愈或桌面抓拍时在此显示标注预览", "SoM annotations appear during healing or capture")}
                      </span>
                    )}
                  </div>
                </div>
              )}
            </div>
          </div>

          {/* Compact Execution Status & Log */}
          <div className="rounded-lg border border-slate-200 bg-white p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="text-xs font-semibold text-slate-800">
                  {tr(lang, "执行状态与日志", "Execution Log")}
                </h3>
                <div className="flex flex-wrap items-center gap-1">
                  {ROLES.map((r) => {
                    const st = roleStatuses[r] || "IDLE";
                    const dotColor =
                      st === "RUNNING"
                        ? "bg-sky-500"
                        : st === "COMPLETED" || st === "HEALED" || st === "OK"
                        ? "bg-emerald-500"
                        : st === "SUSPENDED" || st === "ROLLED_BACK"
                        ? "bg-amber-500"
                        : st === "FAILED"
                        ? "bg-rose-500"
                        : "bg-slate-300";
                    const selected = roleFilter === r;
                    return (
                      <button
                        key={r}
                        type="button"
                        onClick={() => setRoleFilter(selected ? "" : r)}
                        className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[11px] transition ${
                          selected
                            ? "border-slate-900 bg-slate-900 text-white"
                            : "border-slate-200 bg-slate-50 text-slate-600 hover:border-slate-300 hover:text-slate-900"
                        }`}
                      >
                        <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${dotColor}`} />
                        <span>{ROLE_LABELS[lang][r]}</span>
                        {(st !== "IDLE" || developerMode) && (
                          <span
                            className={`font-mono text-[10px] ${
                              selected ? "text-slate-300" : "text-slate-400"
                            }`}
                          >
                            {st}
                          </span>
                        )}
                      </button>
                    );
                  })}
                </div>
              </div>
              {roleFilter && (
                <button
                  type="button"
                  onClick={() => setRoleFilter("")}
                  className="text-[11px] text-slate-500 hover:text-slate-900 hover:underline"
                >
                  {tr(lang, "清除过滤", "Clear filter")}
                </button>
              )}
            </div>

            <div className="mt-2.5 max-h-40 overflow-y-auto rounded-md border border-slate-200 bg-slate-50/70 p-2.5 font-mono text-[11px] tabular-nums text-slate-700 space-y-1">
              {filteredFeed.length === 0 ? (
                <div className="py-3 text-center text-slate-400">
                  {tr(lang, "暂无运行日志", "No logs yet")}
                </div>
              ) : (
                filteredFeed.slice(0, 20).map((item) => (
                  <div key={item.id} className="flex items-start gap-2">
                    <span className="shrink-0 text-slate-400">[{item.ts}]</span>
                    <span className="shrink-0 font-semibold text-slate-800">
                      {ROLE_LABELS[lang][item.role] || item.role}
                    </span>
                    <span className="min-w-0 break-all text-slate-600">{item.message}</span>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      </div>

      {/* Bottom Unified Run History / Target Ledger Table */}
      <div className="rounded-lg border border-slate-200 bg-white p-4">
        <div className="mb-3 flex items-center justify-between">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">
              {selectedKind === "web" && selectedProfileId === "dolibarr-erp-sync"
                ? tr(lang, "双库实时对账台账（Dolibarr ERP ↔ 财务库）", "Live Dual MariaDB Ledger")
                : selectedKind === "web" && selectedProfileId === "legacy-expense-portal"
                ? tr(lang, "异构报销门户实时台账（SQLite）", "Expense Portal Live Ledger")
                : tr(lang, "任务记录", "Run History")}
            </h2>
          </div>
          <button
            type="button"
            onClick={onRefresh}
            className="inline-flex items-center gap-1 rounded-md border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-600 hover:bg-slate-50"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            {tr(lang, "刷新", "Refresh")}
          </button>
        </div>

        <div className="overflow-x-auto">
          {selectedKind === "web" &&
          (selectedProfileId === "dolibarr-erp-sync" ||
            selectedProfileId === "legacy-expense-portal") &&
          ledger ? (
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
                {(ledger.rows || ledger.erp_rows || []).slice(0, 12).map((row, idx) => {
                  const key = String(row.idempotency_key || idx);
                  const st = String(row.status || "-");
                  return (
                    <tr key={`${key}-${idx}`} className="hover:bg-slate-50">
                      <td className="py-2.5 pr-3 font-mono text-slate-800">{key}</td>
                      <td className="py-2.5 pr-3 text-slate-700">{String(row.vendor || "-")}</td>
                      <td className="py-2.5 pr-3 font-mono tabular-nums text-slate-800">
                        {Number(row.amount || 0).toFixed(2)}
                      </td>
                      <td className="py-2.5 pr-3 font-mono text-slate-500">
                        {String(row.tax_id || "-")}
                      </td>
                      <td className="py-2.5 pr-3">
                        <span
                          className={`rounded px-1.5 py-0.5 text-[11px] font-medium ${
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
                              (ledger.treasury_rows || []).find(
                                (trow) => trow.idempotency_key === row.idempotency_key
                              )?.status || "-"
                            )
                          : st === "POSTED"
                          ? "100% OK"
                          : st}
                      </td>
                    </tr>
                  );
                })}
                {(ledger.rows || ledger.erp_rows || []).length === 0 && (
                  <tr>
                    <td colSpan={6} className="py-6 text-center text-slate-400">
                      {tr(lang, "暂无实盘记录，请在左侧提交任务或从「交互教程」一键演练。", "No live records yet.")}
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          ) : (
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-200 text-slate-500">
                <tr>
                  <th className="py-2 pr-3 font-medium">
                    {developerMode ? "Run ID" : tr(lang, "任务单号", "Run")}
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
                {runs.slice(0, 15).map((r) => {
                  const rbCount = r.field_readbacks?.length ?? 0;
                  const rbMatched = r.field_readbacks?.filter((x) => x.matched).length ?? 0;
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
                      className="cursor-pointer transition hover:bg-slate-50"
                    >
                      <td className="py-2.5 pr-3 font-mono text-slate-800">
                        {r.run_id || r.idempotency_key}
                      </td>
                      <td className="py-2.5 pr-3 text-slate-700">
                        {r.goal || r.summary || r.vendor || r.window_title || "-"}
                      </td>
                      <td className="py-2.5 pr-3">
                        <span
                          className={`rounded px-1.5 py-0.5 text-[11px] font-medium ${
                            r.status === "COMPLETED" || r.status === "POSTED"
                              ? "bg-emerald-50 text-emerald-700"
                              : r.status === "PENDING_APPROVAL" || r.status === "NO_MATCH"
                              ? "bg-amber-50 text-amber-800"
                              : "bg-rose-50 text-rose-700"
                          }`}
                        >
                          {r.status}
                        </span>
                      </td>
                      <td className="py-2.5 pr-3 font-mono tabular-nums text-slate-600">
                        {Math.round(r.latency_ms || 0)}ms
                        {developerMode ? ` · ${r.token_used || 0} tok` : ""}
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
                          className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:border-slate-300 hover:bg-slate-50"
                        >
                          <FileCheck2 className="h-3 w-3 text-emerald-600" />
                          <span>{tr(lang, "查看报告", "Report")}</span>
                          {rbCount > 0 && (
                            <span className="rounded bg-slate-100 px-1 font-mono text-[10px] tabular-nums text-slate-700">
                              {rbMatched}/{rbCount}
                            </span>
                          )}
                        </button>
                      </td>
                    </tr>
                  );
                })}
                {runs.length === 0 && (
                  <tr>
                    <td colSpan={developerMode ? 6 : 5} className="py-6 text-center text-slate-400">
                      {tr(lang, "该应用暂无运行记录，在左侧填写参数后即可首次执行。", "No runs recorded for this app yet.")}
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          )}
        </div>
      </div>

      {/* High-Resolution Click-to-Zoom Lightbox Modal */}
      {lightbox && (lightbox === "prod" ? liveProdB64 : liveTwinB64) && (
        <div
          className="fixed inset-0 z-50 flex flex-col items-center justify-center bg-slate-950/85 p-4 backdrop-blur-xs"
          onClick={(e) => {
            if (e.target === e.currentTarget) setLightbox(null);
          }}
        >
          <div className="mb-3 flex w-full max-w-[92vw] flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-900/95 px-4 py-2.5 text-xs text-slate-200 shadow-lg">
            <div className="flex flex-wrap items-center gap-2.5">
              <span
                className={`h-2 w-2 rounded-full ${
                  lightbox === "prod" ? "bg-emerald-400" : "bg-amber-400"
                }`}
              />
              <span className="font-semibold text-white">
                {lightbox === "prod"
                  ? selectedKind === "desktop"
                    ? tr(lang, "当前窗口高清实景", "Live Desktop Window (Full Resolution)")
                    : tr(lang, "目标页面高清实景", "Live Target Viewport (Full Resolution)")
                  : tr(lang, "离线标注预览高清原图 (SoM)", "Offline SoM Preview (Full Resolution)")}
              </span>
              {formatCaptureBadge(captureMeta) && (
                <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] tabular-nums text-slate-200">
                  {formatCaptureBadge(captureMeta)}
                </span>
              )}
            </div>
            <div className="flex items-center gap-2">
              {liveProdB64 && liveTwinB64 && (
                <div className="inline-flex rounded-md bg-slate-800 p-0.5 text-[11px]">
                  <button
                    type="button"
                    onClick={() => setLightbox("prod")}
                    className={`rounded px-2.5 py-1 transition ${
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
                    className={`rounded px-2.5 py-1 transition ${
                      lightbox === "twin"
                        ? "bg-slate-100 font-semibold text-slate-900"
                        : "text-slate-300 hover:text-white"
                    }`}
                  >
                    {tr(lang, "SoM 标注", "SoM")}
                  </button>
                </div>
              )}
              <button
                type="button"
                onClick={() => setLightbox(null)}
                className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1 text-slate-200 hover:bg-slate-700 hover:text-white"
              >
                <X className="h-4 w-4" />
                <span>ESC</span>
              </button>
            </div>
          </div>
          <img
            src={`data:image/png;base64,${lightbox === "prod" ? liveProdB64 : liveTwinB64}`}
            alt={lightbox === "prod" ? "Full Resolution Live Viewport" : "Full Resolution SoM Twin"}
            className="max-h-[85vh] max-w-[92vw] rounded-lg border border-slate-800 bg-[#111317] object-contain shadow-2xl"
          />
        </div>
      )}

      {/* Shadow Twin 3/3 Proof Modal */}
      {twinModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/45 p-4 backdrop-blur-xs"
          onClick={(e) => {
            if (e.target === e.currentTarget) setTwinModalOpen(false);
          }}
        >
          <div className="w-full max-w-2xl rounded-lg border border-slate-200 bg-white p-5 shadow-xl">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <AlertTriangle className="h-4 w-4 text-emerald-600" />
                <h3 className="text-sm font-semibold text-slate-900">
                  {tr(lang, "离线沙箱校验明细", "Offline Sandbox Proof")}
                </h3>
              </div>
              <button
                type="button"
                onClick={() => setTwinModalOpen(false)}
                className="rounded-md p-1 text-slate-400 hover:bg-slate-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="mt-3 rounded-md border border-emerald-200 bg-emerald-50 px-3.5 py-2 font-mono text-xs text-emerald-800">
              outbound_prod_calls == {verifReport.outbound_prod_calls ?? 0}
            </div>
            <div className="mt-4 space-y-2">
              {(verifReport.results || []).length > 0 ? (
                (verifReport.results || []).map((c) => (
                  <div
                    key={c.case_id}
                    className="flex items-center justify-between rounded-md border border-slate-200 px-3 py-2 text-xs"
                  >
                    <span className="font-mono font-medium text-slate-800">{c.case_id}</span>
                    <span className="font-mono text-emerald-700">
                      Pre:{c.pre_ok ? "✓" : "✗"} · Payload:{c.payload_ok ? "✓" : "✗"} · Post:{c.post_ok ? "✓" : "✗"}
                    </span>
                  </div>
                ))
              ) : (
                <p className="text-xs text-slate-500">
                  {tr(
                    lang,
                    "当前处于 0-Token 稳态热路径，触发 UI 漂移自愈（或从「交互教程」运行剧本 A）后将实时展示 3/3 回归用例明细。",
                    "Currently on 0-token hot path. Trigger UI drift self-healing (or Scenario A from Tutorial) to inspect 3/3 twin cases."
                  )}
                </p>
              )}
            </div>
          </div>
        </div>
      )}
      {/* Human-Readable Execution & Readback Report Modal */}
      <ExecutionReportModal
        lang={lang}
        report={activeReportModal}
        developerMode={developerMode}
        onClose={() => setActiveReportModal(null)}
      />
    </div>
  );
};
