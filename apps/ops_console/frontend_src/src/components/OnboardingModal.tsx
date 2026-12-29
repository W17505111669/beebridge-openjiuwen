import React, { useEffect, useState } from "react";
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Code2,
  Globe,
  Info,
  Loader2,
  Maximize2,
  Monitor,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { ApiError, api } from "../lib/api";
import { diagnosticText } from "../lib/desktopDiagnostic";
import { layoutFeedback, accessSummary, currentWindow, discoveryTarget, selectableWindow, windowIdentity, type DesktopAccess } from "../lib/desktop";
import { ControlBindingLauncher } from "./ControlBindingView";
import { VisualInputPicker } from "./VisualInputPicker";
import { tr } from "../lib/i18n";
import { nativePostNotice } from "../lib/draft";
import type {
  AiEnhancementMeta,
  AppKind,
  DesktopAppProfile,
  DesktopWindowInfo,
  DiscoveredDesktopControl,
  FormFieldSpec,
  Lang,
  TargetSystemProfile,
} from "../types";

const controlTypeLabels: Record<string,string> = {
  Edit:"输入框", ComboBox:"下拉框", Button:"按钮", RadioButton:"单选", CheckBox:"复选"
};

interface OnboardingModalProps {
  returnToExcel?: boolean;
  lang: Lang;
  developerMode?: boolean;
  initialKind: AppKind;
  onClose: () => void;
  onCompleted: (kind: AppKind, profileId: string) => void;
}

const AiEnhancementBadge: React.FC<{ lang: Lang; meta?: AiEnhancementMeta }> = ({ lang, meta }) => {
  if (!meta) return null;
  if (meta.vlm_status) {
    return <div data-testid="desktop-layout-status" role="status"
      className="rounded-xl border border-indigo-200 bg-indigo-50 px-3.5 py-2 text-xs text-indigo-800">
      {layoutFeedback(meta,lang)}
    </div>;
  }
  if (meta.enhanced) {
    const model = meta.model_name || "VLM";
    const renamed = meta.renamed_count ?? "—";
    const pruned = meta.pruned_count ?? "—";
    const ms = meta.latency_ms == null ? "—" : Math.round(meta.latency_ms);
    return (
      <div
        data-testid="ai-enhancement-badge"
        className="flex flex-wrap items-center gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-3.5 py-2 text-xs font-medium text-emerald-800"
      >
        <span>
          {tr(
            lang,
            `已由 ${model} 多模态视觉增强（优化 ${renamed} 项命名 · 剔除 ${pruned} 项噪音 · ${ms}ms）`,
            `Enhanced by ${model} multimodal vision (${renamed} renamed · ${pruned} noise pruned · ${ms}ms)`
          )}
        </span>
        {meta.summary && <span className="font-normal text-emerald-700">{meta.summary}</span>}
      </div>
    );
  }
  return (
    <div
      data-testid="ai-enhancement-fallback"
      className="rounded-xl border border-indigo-200 bg-indigo-50 px-3.5 py-2 text-xs text-indigo-800"
    >
      {tr(
        lang,
        "本次采用离线启发式识别（未调用 AI 视觉增强）。可在「设置」中配置视觉模型密钥后重新识别以获得更语义化的命名。",
        "Offline heuristic detection was used (AI vision enhancement not applied). Configure a VLM key in Settings and re-scan for semantic names."
      )}
      {meta.summary ? ` ${meta.summary}` : ""}
    </div>
  );
};

export const OnboardingModal: React.FC<OnboardingModalProps> = ({
  lang,
  developerMode = false,
  initialKind, returnToExcel,
  onClose,
  onCompleted,
}) => {
  const [kind, setKind] = useState<AppKind>(initialKind);
  const [showRawSchema, setShowRawSchema] = useState(false);
  const [showManualDeskRegex, setShowManualDeskRegex] = useState(false);
  const [selectedWindow, setSelectedWindow] = useState<DesktopWindowInfo>();
  const windowLoad = React.useRef(0);

  // ---------------- WEB STATE ----------------
  const [webStep, setWebStep] = useState<1 | 2 | 3>(1);
  const [webUrl, setWebUrl] = useState("");
  const [webDisplayName, setWebDisplayName] = useState("");
  const [webPurpose, setWebPurpose] = useState("custom_form_entry");
  const [webNeedsLogin, setWebNeedsLogin] = useState(false);
  const [webLoginUrl, setWebLoginUrl] = useState("");
  const [webUsername, setWebUsername] = useState("");
  const [webPassword, setWebPassword] = useState("");
  const [webListPath, setWebListPath] = useState("");
  const [webScanning, setWebScanning] = useState(false);
  const [webSaving, setWebSaving] = useState(false);
  const [webError, setWebError] = useState("");
  const [webDraft, setWebDraft] = useState<TargetSystemProfile | null>(null);
  const [webScreenshot, setWebScreenshot] = useState("");
  const [webJsonMode, setWebJsonMode] = useState(false);
  const [webRawJson, setWebRawJson] = useState("");
  const [webRegisteredSchema, setWebRegisteredSchema] = useState<Record<string, unknown> | null>(null);

  // ---------------- DESKTOP STATE ----------------
  const [deskStep, setDeskStep] = useState<1 | 2 | 3>(1);
  const [windows, setWindows] = useState<DesktopWindowInfo[]>([]);
  const [winLoading, setWinLoading] = useState(false);
  const [winFilter, setWinFilter] = useState("");
  const [deskRegex, setDeskRegex] = useState("");
  const [deskExe, setDeskExe] = useState("");
  const [deskProfileId, setDeskProfileId] = useState("");
  const [deskScanning, setDeskScanning] = useState(false);
  const [deskSaving, setDeskSaving] = useState(false);
  const [addingVisual, setAddingVisual] = useState(false);
  const [pendingVisual, setPendingVisual] = useState(false);
  const [deskError, setDeskError] = useState("");
  const [deskDraft, setDeskDraft] = useState<DesktopAppProfile | null>(null);
  const [access, setAccess] = useState<DesktopAccess>();
  const [deskControls, setDeskControls] = useState<DiscoveredDesktopControl[]>([]);
  const [deskShot, setDeskShot] = useState("");
  const [deskSomShot, setDeskSomShot] = useState("");
  const [deskViewMode, setDeskViewMode] = useState<"orig" | "som">("som");
  const [deskImageSize, setDeskImageSize] = useState<[number, number] | null>(null);
  const [deskDpiScale, setDeskDpiScale] = useState<number | null>(null);
  const [deskMenuFilter, setDeskMenuFilter] = useState("");
  const [deskRegisteredSchema, setDeskRegisteredSchema] = useState<Record<string, unknown> | null>(null);
  const [lightbox, setLightbox] = useState<{ kind: "web" | "desktop"; mode?: "orig" | "som" } | null>(null);

  const modal=React.useRef<HTMLDialogElement>(null);
  const errorRef=React.useRef<HTMLDivElement>(null);
  useEffect(()=>{
    const el=modal.current;
    el?.showModal();
    return ()=>el?.close();
  },[]);
  useEffect(()=>{
    if(kind==="web"?webError:deskError){
      errorRef.current?.scrollIntoView({block:"center"});
      errorRef.current?.focus({preventScroll:true});
    }
  },[webError,deskError,kind]);
  useEffect(()=>{modal.current?.querySelector(".of-scanbody")?.scrollTo(0,0)},[webStep,deskStep,kind]);
  const formatError = (err: unknown): string => {
    if (err instanceof ApiError) {
      if (err.diagnostic) return diagnosticText(err.diagnostic,lang);
      return `[${err.errorCode || `HTTP ${err.status}`}] ${err.message}`;
    }
    return err instanceof Error ? err.message : String(err);
  };

  const deskCaptureBadge = (() => {
    const parts: string[] = [];
    if (deskImageSize) {
      parts.push(`${deskImageSize[0]}×${deskImageSize[1]}`);
    }
    if (deskDpiScale) {
      const s = Number.isInteger(deskDpiScale)
        ? String(deskDpiScale)
        : String(Number(deskDpiScale.toFixed(2)));
      parts.push(`DPI ${s}x`);
    }
    return parts.join(" · ");
  })();

  useEffect(() => {
    if (!lightbox) return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {ev.preventDefault(); setLightbox(null);}
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [lightbox]);

  const loadWindows = async () => {
    const load = ++windowLoad.current;
    setWinLoading(true);
    setDeskError("");
    try {
      const res = await api.getDesktopWindows();
      if (load !== windowLoad.current) return;
      const roster = res.windows || [];
      setWindows(roster);
      if (selectedWindow) {
        const current = currentWindow(selectedWindow, roster);
        setSelectedWindow(current);
        if (!current) {
          setDeskRegex("");
          setDeskExe("");
          setDeskError(tr(lang,"原窗口已变化，请重新选择。","The selected window changed. Choose it again."));
        }
      }
    } catch (e) {
      if (load !== windowLoad.current) return;
      setWindows([]);
      if (selectedWindow) {
        setSelectedWindow(undefined);
        setDeskRegex("");
        setDeskExe("");
      }
      setDeskError(formatError(e));
    } finally {
      if (load === windowLoad.current) setWinLoading(false);
    }
  };

  useEffect(() => {
    if (kind === "desktop" && windows.length === 0) {
      loadWindows();
    }
  }, [kind]);

  // Web Step 1 -> Step 2
  const handleWebDiscover = async (e: React.FormEvent) => {
    e.preventDefault();
    setWebScanning(true);
    setWebError("");
    try {
      const res = await api.discoverWebProfile({
        url: webUrl.trim(),
        display_name: webDisplayName.trim(),
        purpose: webPurpose.trim() || "custom_form_entry",
        login_url: webNeedsLogin ? webLoginUrl.trim() : "",
        username: webNeedsLogin ? webUsername.trim() : "",
        password: webNeedsLogin ? webPassword : "",
        list_path: webListPath.trim(),
        capture_screenshot: true,
      });
      setWebDraft(res.profile);
      setWebRawJson(JSON.stringify(res.profile, null, 2));
      setWebScreenshot(res.screenshot_b64 || "");
      setWebJsonMode(false);
      setWebStep(2);
    } catch (err) {
      setWebError(formatError(err));
    } finally {
      setWebScanning(false);
    }
  };

  const handleManualJsonShortcut = () => {
    const stub: TargetSystemProfile = {
      profile_id: "custom-web-app",
      display_name: "My Legacy Web Portal",
      base_url: "http://127.0.0.1:8080",
      entry_path: "/form",
      write_endpoint_paths: ["/form/submit"],
      list_path: "/list",
      form_selector: "form",
      submit_button_selector: "button[type='submit']",
      login_path: "",
      login_username: "",
      login_user_selector: "#username",
      login_password_selector: "#password",
      login_submit_selector: "button[type='submit']",
      detail_url_pattern: "",
      void_button_selector: "",
      receipt_selector: "",
      field_selectors: {},
      custom_fields: [
        {
          key: "title",
          label: "标题",
          selector: "input[name='title']",
          field_type: "text",
          required: true,
          default_value: "",
          aliases: ["title"],
        },
      ],
      healthcheck_path: "",
      reconcile_mode: "none",
      requires_auth: false,
      credential_ref: "",
      is_builtin_demo: false,
    };
    setWebDraft(stub);
    setWebRawJson(JSON.stringify(stub, null, 2));
    setWebJsonMode(true);
    setWebStep(2);
  };

  const updateDraftField = (idx: number, patch: Partial<FormFieldSpec>) => {
    if (!webDraft) return;
    const nextFields = webDraft.custom_fields.map((f, i) => (i === idx ? { ...f, ...patch } : f));
    const next = { ...webDraft, custom_fields: nextFields };
    setWebDraft(next);
    setWebRawJson(JSON.stringify(next, null, 2));
  };

  const removeDraftField = (idx: number) => {
    if (!webDraft) return;
    const nextFields = webDraft.custom_fields.filter((_, i) => i !== idx);
    const next = { ...webDraft, custom_fields: nextFields };
    setWebDraft(next);
    setWebRawJson(JSON.stringify(next, null, 2));
  };

  const addDraftField = () => {
    if (!webDraft) return;
    const n = webDraft.custom_fields.length + 1;
    const nextFields: FormFieldSpec[] = [
      ...webDraft.custom_fields,
      {
        key: `field_${n}`,
        label: `字段 ${n}`,
        selector: `#field_${n}`,
        field_type: "text",
        required: false,
        default_value: "",
        aliases: [],
      },
    ];
    const next = { ...webDraft, custom_fields: nextFields };
    setWebDraft(next);
    setWebRawJson(JSON.stringify(next, null, 2));
  };

  const handleWebRegister = async () => {
    setWebSaving(true);
    setWebError("");
    try {
      const candidate = webJsonMode ? JSON.parse(webRawJson) as TargetSystemProfile : webDraft;
      if (candidate?.entry_path?.includes("?") &&
          !window.confirm(tr(lang, "请确认此入口只含固定业务参数", "Confirm this address has only fixed business parameters") + "\n" + candidate.entry_path)) return;
      if (!webJsonMode && webDraft) {
        if (webDraft.reconcile_mode === "ui_table" && (!webDraft.list_path?.trim() ||
            !webDraft.list_columns || webDraft.list_columns.length<6 || webDraft.list_columns.some(c=>!c.trim()))) {
          setWebError(tr(lang,"请核对台账路径和至少六个有效列名。","Check the ledger path and at least six column names."));
          return;
        }
        const key = webDraft.amount_field_key;
        if (webDraft.custom_fields.length && (key == null || (key !== "" &&
            !webDraft.custom_fields.some(f => f.key === key && ["number", "text"].includes(f.field_type))))) {
          setWebError(tr(lang, "请选择要审批的金额字段，或确认此表单无金额。", "Choose the amount field or confirm this form has no amount."));
          return;
        }
        if (webDraft.reconcile_mode === "receipt_text" && !webDraft.receipt_selector.trim()) {
          setWebError(tr(lang, "请填写成功回执的 CSS 选择器。", "Enter the CSS selector for the success receipt."));
          return;
        }
      }
      const notice = candidate && nativePostNotice(candidate, lang);
      if (notice && !window.confirm(notice)) return;
      const res = webJsonMode
        ? await api.importWebProfile({ raw_json: webRawJson })
        : await api.importWebProfile({ profile: webDraft || undefined });
      if (webNeedsLogin && webPassword.trim()) {
        await api.storeWebCredentials(res.profile.profile_id, webUsername.trim(), webPassword);
      }
      setWebDraft(res.profile);
      setWebRegisteredSchema(res.mcp_tool_schema);
      setWebStep(3);
    } catch (err) {
      setWebError(formatError(err));
    } finally {
      setWebSaving(false);
    }
  };

  // Desktop Step 1 -> Step 2
  const handleDesktopDiscover = async (e?: React.FormEvent) => {
    e?.preventDefault();
    if (winLoading || deskScanning || !deskRegex.trim()) return;
    setDeskScanning(true);
    setDeskError("");
    try {
      const res = await api.discoverDesktopApp({
        ...discoveryTarget(deskRegex, deskExe, selectedWindow),
        profile_id: deskProfileId.trim(),
        save_profile: false,
        capture_preview: true,
      });
      setDeskDraft(res.profile);
      setAccess(res.access);
      setDeskControls(res.controls || []);
      setDeskError(diagnosticText(res.preview_diagnostic,lang));
      setDeskShot(res.screenshot_b64 || "");
      setDeskSomShot(res.som_screenshot_b64 || "");
      setDeskImageSize(
        Array.isArray(res.image_size) &&
          res.image_size.length >= 2 &&
          res.image_size[0] > 0 &&
          res.image_size[1] > 0
          ? [res.image_size[0], res.image_size[1]]
          : null
      );
      setDeskDpiScale(
        typeof res.dpi_scale === "number" && res.dpi_scale > 0 ? res.dpi_scale : null
      );
      setDeskStep(2);
    } catch (err) {
      setDeskError(formatError(err));
    } finally {
      setDeskScanning(false);
    }
  };

  const handleDesktopSave = async () => {
    if (!deskDraft) return;
    if(!deskDraft.executable_name?.trim()){
      setDeskError(tr(lang,"缺少目标进程名。请返回并从本机列表选择唯一窗口。","Missing process name. Return and select one running window."));return;
    }
    setDeskSaving(true);
    setDeskError("");
    try {
      const res = await api.saveDesktopProfile(deskDraft);
      setDeskDraft(res.profile);
      setDeskRegisteredSchema(res.mcp_tool_schema);
      setDeskStep(3);
    } catch (err) {
      setDeskError(formatError(err));
    } finally {
      setDeskSaving(false);
    }
  };

  const filteredWindows = windows.filter((w) => {
    const q = winFilter.trim().toLowerCase();
    if (!q) return true;
    return (
      w.title.toLowerCase().includes(q) ||
      windowIdentity(w).toLowerCase().includes(q) ||
      w.process_name.toLowerCase().includes(q) ||
      w.class_name.toLowerCase().includes(q)
    );
  });

  const filteredMenus = Object.entries(deskDraft?.menu_commands || {}).filter(([path]) =>
    path.toLowerCase().includes(deskMenuFilter.trim().toLowerCase())
  );

  return (
    <dialog className="of-wizard of-sub" ref={modal} aria-modal="true" aria-labelledby="wizard-name"
      onCancel={e=>{e.preventDefault();if(lightbox)setLightbox(null);else if(!webSaving&&!deskSaving&&!addingVisual)onClose()}}>
      <div className="flex h-full min-h-0 flex-col">
        {/* Modal Header */}
        <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-100 text-amber-700">
              <Sparkles className="h-5 w-5" />
            </div>
            <div>
              <h2 id="wizard-name" className="text-base font-semibold text-slate-900">
                {developerMode
                  ? tr(lang, "接入应用", "Auto-Discover & Connect Application")
                  : tr(lang, "添加网页或电脑软件", "Add Web App or Desktop Software")}
              </h2>
              <p className="text-xs text-slate-500">
                {developerMode
                  ? tr(
                      lang,
                      "自动提取控件、预览画面并生成 MCP 接口定义",
                      "Inspect controls, preview the form and generate an MCP schema"
                    )
                  : tr(
                      lang,
                      "识别后请先核对目标、可用字段与提交范围。",
                      "Review the target, fields and submission scope after discovery."
                    )}
              </p>
            </div>
          </div>
          <button
            type="button"
            aria-label={tr(lang,"关闭","Close")} disabled={webSaving||deskSaving||addingVisual} onClick={onClose}
            className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        {/* Track Switcher */}
        <div className="flex items-center justify-between border-b border-slate-100 bg-slate-50/70 px-6 py-2.5">
          <div className="inline-flex rounded-lg bg-slate-200/70 p-0.5">
            <button
              type="button"
              disabled={addingVisual} onClick={() => setKind("web")}
              className={`inline-flex items-center gap-1.5 rounded-md px-3.5 py-1.5 text-xs font-medium transition ${
                kind === "web"
                  ? "bg-white text-slate-900 shadow-xs"
                  : "text-slate-600 hover:text-slate-900"
              }`}
            >
              <Globe className="h-3.5 w-3.5 text-sky-600" />
              {developerMode
                ? tr(lang, "Web 遗留系统（URL 扫描）", "Web Legacy Portal (URL Scan)")
                : tr(lang, "网页系统", "Web App")}
            </button>
            <button
              type="button"
              onClick={() => setKind("desktop")}
              className={`inline-flex items-center gap-1.5 rounded-md px-3.5 py-1.5 text-xs font-medium transition ${
                kind === "desktop"
                  ? "bg-white text-slate-900 shadow-xs"
                  : "text-slate-600 hover:text-slate-900"
              }`}
            >
              <Monitor className="h-3.5 w-3.5 text-amber-600" />
              {developerMode
                ? tr(lang, "Windows 桌面软件（Win32 窗口扫描）", "Windows Desktop App (Win32 Scan)")
                : tr(lang, "电脑桌面软件", "Desktop Software")}
            </button>
          </div>

          <div className="flex items-center gap-2 text-xs text-slate-500">
            {[1, 2, 3].map((n) => {
              const cur = kind === "web" ? webStep : deskStep;
              return (
                <span
                  key={n}
                  className={`inline-flex min-h-7 min-w-7 px-2 items-center justify-center rounded text-[11px] font-semibold ${
                    cur === n
                      ? "bg-slate-900 text-white"
                      : cur > n
                      ? "bg-emerald-100 text-emerald-700"
                      : "bg-slate-200 text-slate-500"
                  }`}
                >
                  {n}<span className="hidden sm:inline">　{(lang==="zh"?["确认目标","核对字段","登记结果"]:["Target","Review","Result"])[n-1]}</span>
                </span>
              );
            })}
          </div>
        </div>

        {/* Modal Body */}
        <div className="of-scanbody min-h-0 flex-1 overflow-y-auto p-6">
          {kind === "web" ? (
            <>
              {webError && (
                <div ref={errorRef} role="alert" tabIndex={-1} className="mb-4 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-700">
                  {webError}
                </div>
              )}

              {webStep === 1 && (
                <form onSubmit={handleWebDiscover} className="space-y-4">
                  <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                    <div className="sm:col-span-2">
                      <label className="block text-xs font-medium text-slate-700">
                        {tr(lang, "目标表单页面 URL *", "Target Form URL *")}
                      </label>
                      <input
                        type="url"
                        required
                        value={webUrl}
                        onChange={(e) => setWebUrl(e.target.value)}
                        placeholder="https://example.com/forms/new"
                        className="mt-1 w-full rounded-xl border border-slate-200 px-3.5 py-2.5 font-mono text-sm focus:border-amber-500 focus:outline-none"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-medium text-slate-700">
                        {tr(lang, "应用显示名称（可选）", "Display Name (Optional)")}
                      </label>
                      <input
                        type="text"
                        value={webDisplayName}
                        onChange={(e) => setWebDisplayName(e.target.value)}
                        placeholder={tr(lang, "例如：内部工单审批系统", "e.g., Internal Ticket Portal")}
                        className="mt-1 w-full rounded-xl border border-slate-200 px-3.5 py-2 text-sm focus:border-amber-500 focus:outline-none"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-medium text-slate-700">
                        {tr(lang, "台账/列表页路径（可选）", "Ledger/List Path (Optional)")}
                      </label>
                      <input
                        type="text"
                        value={webListPath}
                        onChange={(e) => setWebListPath(e.target.value)}
                        placeholder="/records"
                        className="mt-1 w-full rounded-xl border border-slate-200 px-3.5 py-2 font-mono text-sm focus:border-amber-500 focus:outline-none"
                      />
                    </div>
                  </div>

                  <div className="rounded-xl border border-slate-200 bg-slate-50/60 p-4">
                    <label className="flex cursor-pointer items-center gap-2 text-xs font-medium text-slate-800">
                      <input
                        type="checkbox"
                        checked={webNeedsLogin}
                        onChange={(e) => setWebNeedsLogin(e.target.checked)}
                        className="h-4 w-4 rounded border-slate-300 text-amber-600 focus:ring-amber-500"
                      />
                      {tr(
                        lang,
                        "该页面需要先登录（登录密码将自动加密托管至 Fernet Vault）",
                        "Requires login first (password encrypted in Fernet Vault)"
                      )}
                    </label>
                    {webNeedsLogin && (
                      <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-3">
                        <input
                          type="url"
                          value={webLoginUrl}
                          onChange={(e) => setWebLoginUrl(e.target.value)}
                          placeholder={tr(lang, "登录页 URL", "Login URL")}
                          className="rounded-lg border border-slate-200 bg-white px-3 py-2 font-mono text-xs focus:border-amber-500 focus:outline-none"
                        />
                        <input
                          type="text"
                          value={webUsername}
                          onChange={(e) => setWebUsername(e.target.value)}
                          placeholder={tr(lang, "用户名", "Username")}
                          className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs focus:border-amber-500 focus:outline-none"
                        />
                        <input
                          type="password"
                          value={webPassword}
                          onChange={(e) => setWebPassword(e.target.value)}
                          placeholder={tr(lang, "密码（密文隔离）", "Password")}
                          className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs focus:border-amber-500 focus:outline-none"
                        />
                      </div>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-3 pt-2">
                    {developerMode ? (
                      <button
                        type="button"
                        onClick={handleManualJsonShortcut}
                        className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-500 hover:text-slate-800"
                      >
                        <Code2 className="h-3.5 w-3.5" />
                        {tr(lang, "跳过扫描，直接手写/粘贴 JSON", "Skip scan & paste JSON directly")}
                      </button>
                    ) : (
                      <span className="text-[11px] text-slate-400">
                        {tr(lang, "将自动打开页面并识别可填写字段", "Will open the page and detect inputs automatically")}
                      </span>
                    )}
                    <button
                      type="submit"
                      disabled={webScanning}
                      className="inline-flex items-center gap-2 rounded-xl bg-slate-900 px-5 py-2.5 text-sm font-medium text-white shadow-xs hover:bg-slate-800 disabled:opacity-50"
                    >
                      {webScanning ? (
                        <Loader2 className="h-4 w-4 animate-spin" />
                      ) : (
                        <Search className="h-4 w-4" />
                      )}
                      {webScanning
                        ? developerMode
                          ? tr(lang, "Playwright 正在扫描页面控件...", "Scanning DOM via Playwright...")
                          : tr(lang, "正在自动识别页面表单...", "Scanning webpage form...")
                        : tr(lang, "开始自动识别表单", "Auto-Discover Form")}
                    </button>
                  </div>
                </form>
              )}

              {webStep === 2 && webDraft && (
                <div className="space-y-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <h3 className="text-sm font-semibold text-slate-900">
                        {developerMode
                          ? tr(lang, "确认识别到的字段映射与配置", "Review Discovered Fields & Config")
                          : tr(lang, "确认识别到的表单项", "Review Detected Form Fields")}
                      </h3>
                      <p className="text-xs text-slate-500">
                        {developerMode
                          ? tr(
                              lang,
                              "可直接调整字段名称、类型与 CSS 选择器，或切换高级 JSON 模式编辑。",
                              "Edit labels, field types, or CSS selectors directly, or toggle raw JSON mode."
                            )
                          : tr(
                              lang,
                              "可修改显示名称、调整输入类型或删除不需要填写的字段。",
                              "Rename fields, adjust input types, or remove fields you do not need."
                            )}
                      </p>
                    </div>
                    {developerMode && (
                      <button
                        type="button"
                        onClick={() => {
                          if (webJsonMode) {
                            try {
                              setWebDraft(JSON.parse(webRawJson));
                            } catch {
                              // keep draft
                            }
                          } else {
                            setWebRawJson(JSON.stringify(webDraft, null, 2));
                          }
                          setWebJsonMode(!webJsonMode);
                        }}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                      >
                        <Code2 className="h-3.5 w-3.5" />
                        {webJsonMode ? tr(lang, "切回可视编辑", "Visual Editor") : "JSON"}
                      </button>
                    )}
                  </div>

                  <AiEnhancementBadge lang={lang} meta={webDraft.ai_enhancement} />

                  {!webJsonMode && webDraft.skipped_fields && webDraft.skipped_fields.length > 0 && (
                    <div
                      data-testid="skipped-fields-banner"
                      className="flex items-start gap-2 rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-xs text-amber-900"
                    >
                      <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
                      <span>
                        {tr(
                          lang,
                          `已自动忽略 ${webDraft.skipped_fields.length} 个网页禁止编辑的字段（如：${webDraft.skipped_fields
                            .slice(0, 4)
                            .map((s) => s.label || s.selector)
                            .join("、")} — 禁用/只读状态无法填写）`,
                          `Automatically skipped ${webDraft.skipped_fields.length} disabled/read-only fields (e.g. ${webDraft.skipped_fields
                            .slice(0, 4)
                            .map((s) => s.label || s.selector)
                            .join(", ")}) that the page does not allow editing.`
                        )}
                      </span>
                    </div>
                  )}

                  {webScreenshot && !webJsonMode && (
                    <div className="group relative overflow-hidden rounded-xl border border-slate-200 bg-slate-100">
                      <img
                        src={`data:image/png;base64,${webScreenshot}`}
                        alt="Discovered web page"
                        onClick={() => setLightbox({ kind: "web" })}
                        title={tr(lang, "点击放大查看原图", "Click to zoom full-size preview")}
                        className="max-h-56 w-full cursor-zoom-in object-contain transition group-hover:opacity-95"
                      />
                      <button
                        type="button"
                        onClick={() => setLightbox({ kind: "web" })}
                        title={tr(lang, "放大预览图", "Zoom full-size preview")}
                        className="absolute top-2 right-2 inline-flex items-center gap-1 rounded-lg bg-slate-900/75 px-2 py-1 text-[11px] font-medium text-white shadow-xs backdrop-blur-xs transition hover:bg-slate-900"
                      >
                        <Maximize2 className="h-3 w-3" />
                        <span>{tr(lang, "放大", "Zoom")}</span>
                      </button>
                    </div>
                  )}

                  {webJsonMode ? (
                    <textarea
                      rows={15}
                      value={webRawJson}
                      onChange={(e) => setWebRawJson(e.target.value)}
                      spellCheck={false}
                      className="w-full rounded-xl border border-slate-200 bg-slate-950 p-4 font-mono text-xs text-emerald-300 focus:border-amber-500 focus:outline-none"
                    />
                  ) : (
                    <div className="space-y-4">
                      <div className="break-all rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-700">
                        {tr(lang, "执行入口", "Entry URL")} <code>{webDraft.base_url}{webDraft.entry_path}</code>
                        <p>{tr(lang,"提交路径","Submission paths")}　{webDraft.write_endpoint_paths?.join(" · ")||"—"}</p>
                        {webDraft.native_post_defaults && Object.keys(webDraft.native_post_defaults).length>0&&
                         <details className="my-2"><summary className="cursor-pointer font-semibold text-amber-900">
                         {tr(lang,"核对浏览器附带的默认字段（含空值、只读和隐藏字段）","Review browser defaults including blank, read-only and hidden fields")}
                         · {Object.keys(webDraft.native_post_defaults).length}</summary>
                         {Object.keys(webDraft.native_post_defaults).join(", ")}</details>}
                        {webDraft.reconcile_mode==="none"&&<p className="text-amber-900">{tr(lang,"仅回读字段，无法确认是否入账。","Field readback does not verify posting.")}</p>}
                      </div>
                      <div className={`grid grid-cols-1 gap-3 ${developerMode ? "sm:grid-cols-3" : "sm:grid-cols-2"}`}>
                        {developerMode && (
                          <div>
                            <label className="text-[11px] font-medium text-slate-500">Profile ID</label>
                            <input
                              type="text"
                              value={webDraft.profile_id}
                              onChange={(e) =>
                                setWebDraft({ ...webDraft, profile_id: e.target.value })
                              }
                              className="mt-1 w-full rounded-lg border border-slate-200 px-2.5 py-1.5 font-mono text-xs"
                            />
                          </div>
                        )}
                        <div>
                          <label className="text-[11px] font-medium text-slate-500">
                            {tr(lang, "应用名称", "Display Name")}
                          </label>
                          <input
                            type="text"
                            value={webDraft.display_name}
                            onChange={(e) =>
                              setWebDraft({ ...webDraft, display_name: e.target.value })
                            }
                            className="mt-1 w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs"
                          />
                        </div>
                        <div>
                          <label className="text-[11px] font-medium text-slate-500">
                            {tr(lang, "提交后核验方式", "Post-Submit Verification")}
                          </label>
                          <select
                            value={webDraft.reconcile_mode}
                            onChange={(e) =>
                              setWebDraft({
                                ...webDraft,
                                reconcile_mode: e.target.value as TargetSystemProfile["reconcile_mode"],
                              })
                            }
                            className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs"
                          >
                            <option value="none">{tr(lang, "仅回读字段，提交结果待核实", "Read back fields only · submission unverified")}</option>
                            <option value="receipt_text">{tr(lang, "核对页面成功提示文本", "Verify receipt text")}</option>
                            <option value="ui_table">{tr(lang, "核对列表/台账新增记录", "Verify in list table")}</option>
                          </select>
                        </div>
                        {webDraft.custom_fields.length > 0 && (
                          <label className="text-[11px] font-medium text-slate-600">
                            {tr(lang, "审批金额字段", "Approval amount field")}
                            <select className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs"
                              value={webDraft.amount_field_key ?? "__choose__"}
                              onChange={e => setWebDraft({ ...webDraft, amount_field_key: e.target.value })}>
                              <option value="__choose__" disabled>{tr(lang, "请选择金额字段", "Choose amount field")}</option>
                              <option value="">{tr(lang, "无金额", "No amount")}</option>
                              {webDraft.custom_fields.filter(f => ["number", "text"].includes(f.field_type))
                                .map(f => <option key={f.key} value={f.key}>{f.label} ({f.key})</option>)}
                            </select>
                          </label>
                        )}
                        {webDraft.reconcile_mode === "ui_table" && (
                          <div className="col-span-full space-y-2">
                            <p className="text-xs text-slate-600">{tr(lang,
                              "前六列依次为记录 ID、单号、主体、金额、辅助标识、状态。核对目标页实际表头，台账必须能证明列表完整。",
                              "The first six columns are ID, reference, entity, amount, secondary ID and status. Verify the complete ledger.")}</p>
                            {([["list_path","台账路径","Ledger path"],
                              ["list_table_id","台账表格 ID（无 ID 可留空）","Ledger table ID (optional)"],
                              ["list_columns","表头（按页面顺序，逗号分隔）","Column names in order, comma separated"]] as const)
                              .map(([key,zh,en])=><label key={key} className="block text-xs">
                                {tr(lang,zh,en)}
                                <input className="mt-1 w-full rounded-lg border border-slate-200 px-2.5 py-2 text-sm"
                                  value={key==="list_columns" ? (webDraft[key]??[]).join(",") : webDraft[key]??""}
                                  onChange={e=>setWebDraft({...webDraft,[key]:key==="list_columns" ?
                                    e.target.value.split(/[,，]/).map(c=>c.trim()) : e.target.value})} />
                              </label>)}
                          </div>
                        )}
                        {webDraft.reconcile_mode === "receipt_text" && (
                          <label className="text-[11px] font-medium text-slate-600">
                            {tr(lang, "成功回执 CSS 选择器", "Success receipt CSS selector")}
                            <input className="mt-1 w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs" placeholder="#receipt"
                              value={webDraft.receipt_selector} onChange={e => setWebDraft({ ...webDraft, receipt_selector: e.target.value })}/>
                          </label>
                        )}
                        <label className="text-[11px] font-medium text-slate-600">
                          {tr(lang, "拒收提示 CSS 选择器（可选）", "Rejection CSS selector (optional)")}
                          <input className="mt-1 w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs" placeholder=".error, .alert-error"
                            value={webDraft.rejection_selector ?? ""} onChange={e => setWebDraft({ ...webDraft, rejection_selector: e.target.value })}/>
                        </label>
                      </div>

                      <div className="rounded-xl border border-slate-200">
                        <div className="flex items-center justify-between border-b border-slate-100 bg-slate-50 px-3.5 py-2">
                          <span className="text-xs font-semibold text-slate-700">
                            {tr(lang, "已识别表单字段", "Detected Form Fields")} (
                            {webDraft.custom_fields.length})
                          </span>
                          <button
                            type="button"
                            onClick={addDraftField}
                            className="inline-flex items-center gap-1 rounded-md bg-white px-2 py-1 text-[11px] font-medium text-slate-700 ring-1 ring-slate-200 hover:bg-slate-50"
                          >
                            <Plus className="h-3 w-3" />
                            {tr(lang, "添加字段", "Add Field")}
                          </button>
                        </div>
                        <div className="divide-y divide-slate-100">
                          {webDraft.custom_fields.map((f, i) => (
                            <div
                              key={`${f.key}-${i}`}
                              className="of-fieldline grid grid-cols-12 items-center gap-2 px-3 py-2 text-xs"
                            >
                              {developerMode && (
                                <input
                                  value={f.key}
                                  onChange={(e) => updateDraftField(i, { key: e.target.value })}
                                  className="col-span-2 rounded border border-slate-200 px-2 py-1 font-mono"
                                  placeholder="key"
                                />
                              )}
                              <input
                                aria-label={tr(lang,"字段名称 ","Field label ")+(i+1)} value={f.label}
                                onChange={(e) => updateDraftField(i, { label: e.target.value })}
                                className={`${developerMode ? "col-span-3" : "col-span-6"} rounded border border-slate-200 px-2 py-1`}
                                placeholder={tr(lang, "字段显示名称", "Field label")}
                              />
                              {developerMode && (
                                <input
                                  value={f.selector}
                                  onChange={(e) => updateDraftField(i, { selector: e.target.value })}
                                  className="col-span-3 rounded border border-slate-200 px-2 py-1 font-mono text-[11px]"
                                  placeholder="#selector"
                                />
                              )}
                              <div className={`${developerMode ? "col-span-3" : "col-span-5"} flex items-center gap-1.5`}>
                                <select
                                  aria-label={tr(lang,"输入类型 ","Input type ")+f.label} value={f.field_type}
                                  onChange={(e) =>
                                    updateDraftField(i, {
                                      field_type: e.target.value as FormFieldSpec["field_type"],
                                    })
                                  }
                                  className="min-w-0 flex-1 rounded border border-slate-200 bg-white px-1.5 py-1 text-[11px]"
                                >
                                  <option value="text">text</option>
                                  <option value="number">number</option>
                                  <option value="date">date</option>
                                  <option value="time">time</option>
                                  <option value="datetime-local">datetime-local</option>
                                  <option value="month">month</option>
                                  <option value="week">week</option>
                                  <option value="tel">tel</option>
                                  <option value="search">search</option>
                                  <option value="email">email</option>
                                  <option value="url">url</option>
                                  <option value="color">color</option>
                                  <option value="range">range</option>
                                  <option value="file">file</option>
                                  <option value="password">password</option>
                                  <option value="textarea">textarea</option>
                                  <option value="select">select</option>
                                  <option value="checkbox">checkbox</option>
                                  <option value="radio">radio</option>
                                </select>
                                <label className="flex shrink-0 items-center gap-1 text-[11px] text-slate-700">
                                  <input type="checkbox" checked={!!f.required}
                                    onChange={e => updateDraftField(i, { required: e.target.checked })}/>
                                  {tr(lang, "必填", "Required")}
                                </label>
                                {f.field_type === "file" && (
                                  <label className="flex shrink-0 cursor-pointer items-center gap-1 text-[11px] text-slate-600">
                                    <input
                                      type="checkbox"
                                      checked={Boolean(f.multiple)}
                                      onChange={(e) => updateDraftField(i, { multiple: e.target.checked })}
                                      className="h-3 w-3 rounded border-slate-300 text-amber-600"
                                    />
                                    {tr(lang, "允许多文件", "Allow multiple")}
                                  </label>
                                )}
                                {f.field_type === "select" && (
                                  <span
                                    title={
                                      f.options && f.options.length > 0
                                        ? f.options.join(" / ")
                                        : tr(lang, "未识别到固定选项", "No static options detected")
                                    }
                                    className={`shrink-0 rounded-full px-1.5 py-0.5 font-mono text-[10px] font-medium ${
                                      f.options && f.options.length > 0
                                        ? "bg-sky-50 text-sky-700 ring-1 ring-sky-200"
                                        : "bg-slate-100 text-slate-500"
                                    }`}
                                  >
                                    {tr(
                                      lang,
                                      `${f.options?.length ?? 0} 选项`,
                                      `${f.options?.length ?? 0} opts`
                                    )}
                                  </span>
                                )}
                              </div>
                              <button
                                type="button"
                                aria-label={tr(lang,"移除字段 ","Remove field ")+f.label} onClick={() => removeDraftField(i)}
                                className="col-span-1 flex justify-center text-slate-400 hover:text-rose-600"
                              >
                                <Trash2 className="h-3.5 w-3.5" />
                              </button>
                            </div>
                          ))}
                        </div>
                      </div>
                    </div>
                  )}

                  <div className="of-wizard-actions flex items-center justify-between pt-2">
                    <button
                      type="button"
                      onClick={() => setWebStep(1)}
                      className="rounded-lg border border-slate-200 px-4 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
                    >
                      {tr(lang, "上一步", "Back")}
                    </button>
                    <button
                      type="button"
                      disabled={webSaving}
                      onClick={handleWebRegister}
                      className="inline-flex items-center gap-2 rounded-xl bg-slate-900 px-5 py-2.5 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                    >
                      {webSaving && <Loader2 className="h-4 w-4 animate-spin" />}
                      {developerMode
                        ? tr(lang, "校验并保存 MCP 配置", "Validate & Save MCP Configuration")
                        : tr(lang, "保存并完成添加", "Save & Finish")}
                    </button>
                  </div>
                </div>
              )}

              {webStep === 3 && webDraft && (
                <div className="space-y-4">
                  <div className="flex items-center gap-3 rounded-xl border border-emerald-200 bg-emerald-50/70 p-4">
                    <CheckCircle2 className="h-6 w-6 text-emerald-600" />
                    <div>
                      <div className="text-sm font-semibold text-emerald-900">
                        {webRegisteredSchema?.publishable
                          ? tr(lang, "配置已保存，连接网关后可调用", "Configuration saved. Connect the gateway to call this tool.")
                          : webDraft.custom_fields.length && webDraft.amount_field_key == null
                            ? tr(lang, "配置已保存，请重新确认金额字段后再连接网关。", "Saved. Confirm the amount mapping before connecting the gateway.")
                            : tr(lang, "配置已保存，仅生成接口定义。", "Saved as a schema only.")}
                      </div>
                      <div className="text-xs text-emerald-700">
                        {developerMode ? (
                          <span className="font-mono">
                            {String(webRegisteredSchema?.tool_name || webDraft.profile_id)}
                          </span>
                        ) : (
                          <span>
                            {webDraft.display_name} · {webDraft.custom_fields.length}{" "}
                            {tr(lang, "个已识别表单项", "detected form fields")}
                          </span>
                        )}
                      </div>
                    </div>
                  </div>
                  {developerMode ? (
                    <pre className="max-h-64 overflow-auto rounded-xl bg-slate-950 p-4 font-mono text-xs text-slate-200">
                      {JSON.stringify(webRegisteredSchema, null, 2)}
                    </pre>
                  ) : (
                    <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 space-y-2 text-xs text-slate-600">
                      <div>
                        {tr(lang, "目标页面：", "Target URL: ")}
                        <span className="font-mono text-slate-800">
                          {webDraft.base_url}
                          {webDraft.entry_path}
                        </span>
                      </div>
                      <button
                        type="button"
                        onClick={() => setShowRawSchema(!showRawSchema)}
                        className="inline-flex items-center gap-1 text-[11px] font-medium text-slate-500 hover:text-slate-800"
                      >
                        {showRawSchema ? (
                          <ChevronDown className="h-3.5 w-3.5" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5" />
                        )}
                        {tr(lang, "查看技术接口定义 (MCP Schema)", "View technical MCP schema")}
                      </button>
                      {showRawSchema && (
                        <pre className="max-h-52 overflow-auto rounded-lg bg-slate-950 p-3 font-mono text-[11px] text-slate-200">
                          {JSON.stringify(webRegisteredSchema, null, 2)}
                        </pre>
                      )}
                    </div>
                  )}
                  <div className="flex justify-end gap-2">
                    <button
                      type="button"
                      onClick={() => onCompleted("web", webDraft.profile_id)}
                      className="rounded-xl bg-slate-900 px-5 py-2.5 text-sm font-medium text-white hover:bg-slate-800"
                    >
                      {developerMode
                        ? tr(lang, "立即进入工作台执行", "Open in Workspace")
                        : tr(lang, "打开操作台开始填表", "Open & Start Filling")}
                    </button>
                  </div>
                </div>
              )}
            </>
          ) : (
            <>
              {deskError && (
                <div ref={errorRef} role="alert" tabIndex={-1} className="mb-4 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-700">
                  {deskError}
                </div>
              )}

              {deskStep === 1 && (
                <div className="space-y-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="relative flex-1">
                      <Search className="pointer-events-none absolute top-2.5 left-3 h-4 w-4 text-slate-400" />
                      <input
                        type="text"
                        value={winFilter}
                        onChange={(e) => setWinFilter(e.target.value)}
                        placeholder={tr(lang, "搜索当前运行中的桌面窗口标题或进程名...", "Filter running desktop windows by title or process...")}
                        className="w-full rounded-xl border border-slate-200 py-2 pr-3 pl-9 text-xs focus:border-amber-500 focus:outline-none"
                      />
                    </div>
                    <button
                      type="button"
                      onClick={loadWindows}
                      disabled={winLoading || deskScanning}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
                    >
                      <RefreshCw className={`h-3.5 w-3.5 ${winLoading ? "animate-spin" : ""}`} />
                      {tr(lang, "刷新本机窗口", "Refresh Windows")}
                    </button>
                  </div>

                  <div className="max-h-56 overflow-y-auto rounded-xl border border-slate-200 divide-y divide-slate-100">
                    {filteredWindows.length === 0 ? (
                      <div className="p-6 text-center text-xs text-slate-500">
                        {winLoading
                          ? tr(lang, "正在枚举桌面窗口...", "Enumerating desktop windows...")
                          : tr(lang, "未发现匹配的可见窗口，你也可以在下方手动填写窗口标题正则。", "No matching visible windows found. You can also enter a title regex below.")}
                      </div>
                    ) : (
                      filteredWindows.map((w) => {
                        const selected = selectedWindow === w;
                        const selectable = selectableWindow(w, windows);
                        return (
                          <button
                            key={w.hwnd}
                            type="button"
                            disabled={winLoading || deskScanning || !selectable}
                            aria-pressed={selected}
                            onClick={() => {
                              setDeskError("");
                              setSelectedWindow(w);
                              setDeskRegex(w.suggested_regex);
                              setDeskExe(w.process_name);
                              const slug = (w.process_name.replace(/\.exe$/i, "") || w.title)
                                .toLowerCase()
                                .replace(/[^a-z0-9]+/g, "-")
                                .replace(/^-|-$/g, "")
                                .slice(0, 28);
                              setDeskProfileId(slug);
                            }}
                            className={`flex w-full items-center justify-between gap-3 px-4 py-2.5 text-left transition ${
                              selected ? "bg-amber-50/90" : "hover:bg-slate-50"
                            }`}
                          >
                            <div className="min-w-0">
                              <div className="truncate text-xs font-semibold text-slate-900">
                                {w.title}
                              </div>
                              <div className="mt-0.5 flex flex-wrap items-center gap-2 font-mono text-[11px] text-slate-500">
                                <span>{w.process_name || "win32"}</span>
                                <span>{windowIdentity(w)}</span>
                                {developerMode && (
                                  <>
                                    <span>·</span>
                                    <span>{w.class_name}</span>
                                  </>
                                )}
                                <span>·</span>
                                <span>
                                  {w.rect[2]}×{w.rect[3]}
                                </span>
                              </div>
                            </div>
                            <span
                              className={`shrink-0 rounded-full px-2.5 py-0.5 text-[11px] font-medium ${
                                selected
                                  ? "bg-amber-600 text-white"
                                  : "bg-slate-100 text-slate-600"
                              }`}
                            >
                              {!selectable ? tr(lang, "身份未核实", "Unverified")
                                : selected ? tr(lang, "已选", "Selected") : tr(lang, "选择", "Select")}
                            </span>
                          </button>
                        );
                      })
                    )}
                  </div>

                  <form onSubmit={handleDesktopDiscover} className="space-y-3">
                    {!developerMode && selectedWindow && (
                      <div className="flex items-center justify-between rounded-xl border border-emerald-200 bg-emerald-50/70 px-3.5 py-2 text-xs text-emerald-800">
                        <span className="truncate">
                          {tr(lang, "已选择窗口：", "Selected window: ")}
                          <strong>{selectedWindow.title}</strong>
                        </span>
                        <span className="shrink-0 font-mono text-[11px] text-emerald-700">
                          {windowIdentity(selectedWindow)}
                        </span>
                      </div>
                    )}

                    {!developerMode && (
                      <button
                        type="button"
                        onClick={() => setShowManualDeskRegex(!showManualDeskRegex)}
                        className="inline-flex items-center gap-1 text-[11px] font-medium text-slate-500 hover:text-slate-800"
                      >
                        {showManualDeskRegex ? (
                          <ChevronDown className="h-3.5 w-3.5" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5" />
                        )}
                        {tr(lang, "手动输入窗口标题匹配规则（高级）", "Enter window title pattern manually (Advanced)")}
                      </button>
                    )}

                    {(developerMode || showManualDeskRegex) && (
                      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                        <div className="sm:col-span-2">
                          <label className="block text-xs font-medium text-slate-700">
                            {tr(lang, "窗口标题正则（window_title_regex）*", "Window Title Regex *")}
                          </label>
                          <input
                            type="text"
                            required
                            value={deskRegex}
                            disabled={winLoading || deskScanning}
                            onChange={(e) => { setSelectedWindow(undefined); setDeskRegex(e.target.value); }}
                            placeholder="^My Window$"
                            className="mt-1 w-full rounded-xl border border-slate-200 px-3 py-2 font-mono text-xs focus:border-amber-500 focus:outline-none"
                          />
                        </div>
                        <div>
                          <label className="block text-xs font-medium text-slate-700">
                            Profile ID
                          </label>
                          <input
                            type="text"
                            value={deskProfileId}
                            disabled={winLoading || deskScanning}
                            onChange={(e) => setDeskProfileId(e.target.value)}
                            placeholder="my-desktop-app" aria-label="Profile ID"
                            className="mt-1 w-full rounded-xl border border-slate-200 px-3 py-2 font-mono text-xs focus:border-amber-500 focus:outline-none"
                          />
                        </div>
                        <label className="sm:col-span-3 text-xs">
                          {tr(lang,"进程名（与选定程序完全一致）","Process name (exact executable)")}
                          <input className="mt-1 block w-full rounded border border-slate-300 px-3" value={deskExe}
                            disabled={winLoading || deskScanning}
                            onChange={e => { setSelectedWindow(undefined); setDeskExe(e.target.value); }} placeholder="app.exe"/>
                        </label>
                      </div>
                    )}

                    <div className="flex justify-end">
                      <button
                        type="submit"
                        disabled={winLoading || deskScanning || !deskRegex.trim()}
                        className="inline-flex items-center gap-2 rounded-xl bg-slate-900 px-5 py-2.5 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                      >
                        {deskScanning ? (
                          <Loader2 className="h-4 w-4 animate-spin" />
                        ) : (
                          <Monitor className="h-4 w-4" />
                        )}
                        {deskScanning
                          ? developerMode
                            ? tr(lang, "正在扫描 Win32 控件与菜单树...", "Inspecting Win32 controls & menus...")
                            : tr(lang, "正在识别窗口控件与菜单...", "Scanning window controls & menus...")
                          : developerMode
                          ? tr(lang, "扫描控件、菜单与 SoM 预览", "Scan Controls, Menus & SoM")
                          : tr(lang, "识别此窗口界面", "Scan Window UI")}
                      </button>
                    </div>
                  </form>
                </div>
              )}

              {deskStep === 2 && deskDraft && (
                <div className="space-y-4">
                  {selectedWindow && <p className="break-all text-xs text-slate-700">
                    {selectedWindow.title} · {selectedWindow.process_name} · {windowIdentity(selectedWindow)}
                  </p>}
                  {access && <p className="text-xs text-slate-700">{accessSummary(access,lang)}</p>}
                  {(deskDraft.ai_enhancement?.vlm_status || deskDraft.ai_enhancement?.enhanced) && <AiEnhancementBadge lang={lang} meta={deskDraft.ai_enhancement} />}
                  {(deskDraft.disabled_controls_skipped ?? 0) > 0 && (
                    <div
                      data-testid="disabled-controls-banner"
                      className="flex items-start gap-2 rounded-xl border border-sky-200 bg-sky-50 px-3.5 py-2.5 text-xs text-sky-900"
                    >
                      <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-sky-600" />
                      <span>
                        {tr(
                          lang,
                          `已自动过滤 ${deskDraft.disabled_controls_skipped} 个当前灰显禁用控件与分组边框（当目标软件载入进程/解锁按钮后，可在工作台一键刷新识别）`,
                          `Auto-filtered ${deskDraft.disabled_controls_skipped} greyed-out/disabled controls and group borders (refresh discovery from the Workspace once the target app unlocks them).`
                        )}
                      </span>
                    </div>
                  )}
                  <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                    <div className="space-y-2">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="text-xs font-semibold text-slate-700">
                            {tr(lang, "识别时的窗口画面", "Window at discovery")}
                          </span>
                          {deskCaptureBadge && (
                            <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] font-medium text-sky-700 ring-1 ring-slate-200">
                              {deskCaptureBadge}
                            </span>
                          )}
                        </div>
                        <div className="inline-flex rounded-md bg-slate-100 p-0.5 text-[11px]">
                          <button
                            type="button"
                            onClick={() => setDeskViewMode("som")}
                            className={`rounded px-2 py-0.5 ${
                              deskViewMode === "som" ? "bg-white font-medium shadow-xs" : "text-slate-600"
                            }`}
                          >
                            {tr(lang,"区域标注","Regions")}
                          </button>
                          <button
                            type="button"
                            onClick={() => setDeskViewMode("orig")}
                            className={`rounded px-2 py-0.5 ${
                              deskViewMode === "orig" ? "bg-white font-medium shadow-xs" : "text-slate-600"
                            }`}
                          >
                            原图
                          </button>
                        </div>
                      </div>
                      <div className="group relative flex h-60 items-center justify-center overflow-hidden rounded-xl border border-slate-200 bg-slate-100">
                        {(deskViewMode === "som" ? deskSomShot : deskShot) ? (
                          <>
                            <img
                              src={`data:image/png;base64,${deskViewMode === "som" ? deskSomShot : deskShot}`}
                              alt="Desktop preview"
                              onClick={() => setLightbox({ kind: "desktop", mode: deskViewMode })}
                              title={tr(lang, "点击放大查看高清原图", "Click to zoom full-size preview")}
                              className="max-h-60 w-full cursor-zoom-in object-contain transition group-hover:opacity-95"
                            />
                            <button
                              type="button"
                              onClick={() => setLightbox({ kind: "desktop", mode: deskViewMode })}
                              title={tr(lang, "放大高清预览", "Zoom full-resolution preview")}
                              className="absolute top-2 right-2 inline-flex items-center gap-1 rounded-lg bg-slate-900/75 px-2 py-1 text-[11px] font-medium text-white shadow-xs backdrop-blur-xs transition hover:bg-slate-900"
                            >
                              <Maximize2 className="h-3 w-3" />
                              <span>{tr(lang, "放大", "Zoom")}</span>
                            </button>
                          </>
                        ) : (
                          <span className="text-xs text-slate-400">No Preview</span>
                        )}
                      </div>
                    </div>

                    <div className="space-y-3">
                      <div className={`grid gap-2 ${developerMode ? "grid-cols-2" : "grid-cols-1"}`}>
                        {developerMode && (
                          <div>
                            <label className="text-[11px] font-medium text-slate-500">Profile ID</label>
                            <input
                              disabled={addingVisual || deskDraft.controls.some(c=>c.class_name==="CUA:VisualEdit")}
                              value={deskDraft.profile_id}
                              onChange={(e) =>
                                setDeskDraft({ ...deskDraft, profile_id: e.target.value })
                              }
                              className="mt-0.5 w-full rounded-lg border border-slate-200 px-2.5 py-1.5 font-mono text-xs"
                            />
                          </div>
                        )}
                        <div>
                          <label className="text-[11px] font-medium text-slate-500">
                            {tr(lang, "软件显示名称", "Display Name")}
                          </label>
                          <input
                            disabled={addingVisual}
                            value={deskDraft.display_name}
                            onChange={(e) =>
                              setDeskDraft({ ...deskDraft, display_name: e.target.value })
                            }
                            className="mt-0.5 w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs"
                          />
                        </div>
                      </div>

                      <div className="rounded-xl border border-slate-200 p-3">
                        <div className="text-xs font-semibold text-slate-700">
                          {tr(lang, "识别到控件", "Discovered Controls")}: {deskDraft.controls.length}{" "}
                          {developerMode && (
                            <span className="font-normal text-slate-400">
                              (raw {deskControls.length})
                            </span>
                          )}
                        </div>
                        <div className="mt-2 max-h-24 overflow-y-auto space-y-1 text-[11px] text-slate-600">
                          {deskDraft.controls.map((c) => (
                            <div key={c.field_key} className="flex justify-between">
                              <span>
                                <strong>{c.control_name || c.field_key}</strong>
                                {developerMode && c.control_name ? ` (${c.field_key})` : ""}
                              </span>
                              <span className="text-slate-500">{developerMode ? c.class_name :
                                lang==="zh" ? controlTypeLabels[c.control_type] ?? c.control_type : c.control_type}</span>
                            </div>
                          ))}
                          {deskDraft.controls.length === 0 && (
                            <span className="text-slate-400">
                              {tr(lang, "主窗口无直接输入控件（将通过菜单下钻与视觉识别操作）", "No top-level inputs (menu drilldown + vision ready)")}
                            </span>
                          )}
                        </div>
                      </div>

                      <div className="rounded-xl border border-slate-200 p-3">
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-xs font-semibold text-slate-700">
                            {tr(lang, "识别到的菜单项", "Menu Tree")} (
                            {Object.keys(deskDraft.menu_commands).length})
                          </span>
                          <input
                            type="text"
                            value={deskMenuFilter}
                            onChange={(e) => setDeskMenuFilter(e.target.value)}
                            placeholder={tr(lang, "筛选菜单...", "Filter menus...")}
                            className="w-36 rounded border border-slate-200 px-2 py-0.5 text-[11px]"
                          />
                        </div>
                        <div className="mt-2 max-h-24 overflow-y-auto space-y-1 text-[11px] text-slate-600">
                          {filteredMenus.slice(0, 40).map(([path, id]) => (
                            <div key={path} className="flex justify-between gap-2">
                              <span className="truncate">{path}</span>
                              {developerMode && <span className="font-mono text-slate-400">#{id}</span>}
                            </div>
                          ))}
                        </div>
                      </div>
                    </div>
                  </div>

                  <VisualInputPicker key={deskDraft.ai_enhancement?.scan_id} profile={deskDraft}
                    lang={lang} disabled={deskSaving || addingVisual} onBusy={setAddingVisual}
                    onAdded={p=>setDeskDraft(p)} onPending={setPendingVisual}/>
                  {pendingVisual && <p className="text-xs text-amber-700">{tr(lang,
                    "请先为勾选区域命名并点“添加文字框”，或取消勾选后保存。","Name and add the selected fields or clear the selections before saving.")}</p>}
                  <div className="of-wizard-actions flex items-center justify-between pt-2">
                    <button
                      type="button"
                      disabled={addingVisual}
                      onClick={() => setDeskStep(1)}
                      className="rounded-lg border border-slate-200 px-4 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
                    >
                      {tr(lang, "重新选窗", "Back")}
                    </button>
                    <button
                      type="button"
                      disabled={deskSaving||addingVisual||pendingVisual}
                      onClick={handleDesktopSave}
                      className="inline-flex items-center gap-2 rounded-xl bg-slate-900 px-5 py-2.5 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                    >
                      {deskSaving && <Loader2 className="h-4 w-4 animate-spin" />}
                      {developerMode
                        ? tr(lang, "保存桌面应用并暴露 MCP", "Save Desktop App & Register MCP")
                        : tr(lang, "保存并完成添加", "Save & Finish")}
                    </button>
                  </div>
                </div>
              )}

              {deskStep === 3 && deskDraft && (
                <div className="space-y-4">
                  <div className="flex items-center gap-3 rounded-xl border border-emerald-200 bg-emerald-50/70 p-4">
                    <CheckCircle2 className="h-6 w-6 text-emerald-600" />
                    <div>
                      <div className="text-sm font-semibold text-emerald-900">
                        {developerMode
                          ? tr(lang, "Windows 桌面应用已接入并持久化", "Windows Desktop App Saved")
                          : tr(lang, "电脑软件已添加。请先核对窗口和字段。", "Desktop app added. Check the window and fields first.")}
                      </div>
                      <div className="text-xs text-emerald-700">
                        {developerMode ? (
                          <span className="font-mono">
                            {String(deskRegisteredSchema?.tool_name || deskDraft.profile_id)}
                          </span>
                        ) : (
                          <span>
                            {deskDraft.display_name} · {deskDraft.controls.length}{" "}
                            {tr(lang, "个控件", "controls")} ·{" "}
                            {Object.keys(deskDraft.menu_commands).length}{" "}
                            {tr(lang, "项菜单", "menus")}
                          </span>
                        )}
                      </div>
                    </div>
                  </div>
                  {developerMode ? (
                    <pre className="max-h-60 overflow-auto rounded-xl bg-slate-950 p-4 font-mono text-xs text-slate-200">
                      {JSON.stringify(deskRegisteredSchema, null, 2)}
                    </pre>
                  ) : (
                    <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 space-y-2 text-xs text-slate-600">
                      <button
                        type="button"
                        onClick={() => setShowRawSchema(!showRawSchema)}
                        className="inline-flex items-center gap-1 text-[11px] font-medium text-slate-500 hover:text-slate-800"
                      >
                        {showRawSchema ? (
                          <ChevronDown className="h-3.5 w-3.5" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5" />
                        )}
                        {tr(lang, "查看技术接口定义 (MCP Schema)", "View technical MCP schema")}
                      </button>
                      {showRawSchema && (
                        <pre className="max-h-52 overflow-auto rounded-lg bg-slate-950 p-3 font-mono text-[11px] text-slate-200">
                          {JSON.stringify(deskRegisteredSchema, null, 2)}
                        </pre>
                      )}
                    </div>
                  )}
                  <div className="flex flex-wrap justify-end gap-2">
                    <ControlBindingLauncher lang={lang} profile={deskDraft}/>
                    <button
                      type="button"
                      onClick={() => onCompleted("desktop", deskDraft.profile_id)}
                      className="rounded-xl bg-slate-900 px-5 py-2.5 text-sm font-medium text-white hover:bg-slate-800"
                    >
                      {developerMode
                        ? tr(lang, "立即前往工作台操控", "Control in Workspace")
                        : returnToExcel ? tr(lang,"返回 Excel 核对映射","Back to Excel mapping") : tr(lang, "打开操作台开始操控", "Open & Control App")}
                    </button>
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </div>

      {/* Full-Size Preview Lightbox Modal */}
      {lightbox && (() => {
        const isDesktop = lightbox.kind === "desktop";
        const activeMode = lightbox.mode || "som";
        const b64 = isDesktop
          ? activeMode === "som"
            ? deskSomShot || deskShot
            : deskShot || deskSomShot
          : webScreenshot;
        if (!b64) return null;
        return (
          <div
            className="fixed inset-0 z-[60] flex flex-col items-center justify-center bg-slate-950/85 p-4 backdrop-blur-xs"
            onClick={(e) => {
              if (e.target === e.currentTarget) setLightbox(null);
            }}
          >
            <div className="mb-3 flex w-full max-w-[92vw] flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-900/95 px-4 py-2.5 text-xs text-slate-200 shadow-lg">
              <div className="flex flex-wrap items-center gap-2.5">
                <span className="font-semibold text-white">
                  {isDesktop
                    ? activeMode === "som"
                      ? tr(lang, "桌面窗口 SoM 红框标注（高清原图）", "Desktop Window SoM Preview (Full Size)")
                      : tr(lang, "桌面窗口原始截图（高清原图）", "Desktop Window Capture (Full Size)")
                    : tr(lang, "Web 页面扫描截图（高清原图）", "Discovered Web Page (Full Size)")}
                </span>
                {isDesktop && deskCaptureBadge && (
                  <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-sky-300">
                    {deskCaptureBadge}
                  </span>
                )}
              </div>
              <div className="flex items-center gap-2">
                {isDesktop && deskSomShot && deskShot && (
                  <div className="inline-flex rounded-lg bg-slate-800 p-0.5 text-[11px]">
                    <button
                      type="button"
                      onClick={() => setLightbox({ kind: "desktop", mode: "som" })}
                      className={`rounded-md px-2.5 py-1 transition ${
                        activeMode === "som"
                          ? "bg-amber-400 font-semibold text-slate-950"
                          : "text-slate-300 hover:text-white"
                      }`}
                    >
                      SoM 红框
                    </button>
                    <button
                      type="button"
                      onClick={() => setLightbox({ kind: "desktop", mode: "orig" })}
                      className={`rounded-md px-2.5 py-1 transition ${
                        activeMode === "orig"
                          ? "bg-slate-100 font-semibold text-slate-900"
                          : "text-slate-300 hover:text-white"
                      }`}
                    >
                      原图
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
              src={`data:image/png;base64,${b64}`}
              alt={isDesktop ? "Desktop Full Preview" : "Web Full Preview"}
              className="max-h-[85vh] max-w-[92vw] rounded-xl border border-slate-800 bg-slate-950 object-contain shadow-2xl"
            />
          </div>
        );
      })()}
    </dialog>
  );
};
