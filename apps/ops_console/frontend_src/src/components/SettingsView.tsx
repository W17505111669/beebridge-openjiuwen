import React, { useEffect, useState } from "react";
import {
  Bot,
  Check,
  CheckCircle2,
  Code2,
  Copy,
  Download,
  ExternalLink,
  Eye,
  EyeOff,
  Globe,
  Laptop,
  Loader2,
  Monitor,
  Plug,
  RefreshCw,
  Save,
  ShieldCheck,
  XCircle,
  Zap,
} from "lucide-react";
import { ApiError, api } from "../lib/api";
import { tr } from "../lib/i18n";
import type {
  BrowserMode,
  Lang,
  ModelPreset,
  SettingsPayload,
  SettingsUpdateRequest,
  TestLlmResponse,
  UserRuntimeSettings,
} from "../types";

interface SettingsViewProps {
  lang: Lang;
  settingsPayload: SettingsPayload | null;
  onSettingsUpdated: (payload: SettingsPayload) => void;
  onReloadSettings: () => Promise<void>;
}

const DEFAULT_SETTINGS: UserRuntimeSettings = {
  browser_mode: "visible_persistent",
  browser_channel: "auto",
  cdp_url: "http://127.0.0.1:9222",
  llm_provider: "deepseek",
  llm_base_url: "",
  llm_model_name: "",
  vlm_base_url: "",
  vlm_model_name: "",
  high_amount_threshold: 50000,
  developer_mode: false,
};

const FALLBACK_PRESETS: Record<string, ModelPreset> = {
  deepseek: {
    label: "DeepSeek",
    llm_base_url: "https://api.deepseek.com",
    llm_model_name: "deepseek-flash",
    vlm_base_url: "https://api.deepseek.com",
    vlm_model_name: "deepseek-flash",
  },
  qwen: {
    label: "通义千问",
    llm_base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    llm_model_name: "qwen-plus",
    vlm_base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    vlm_model_name: "qwen3-vl-plus",
  },
  zhipu: {
    label: "智谱 GLM",
    llm_base_url: "https://open.bigmodel.cn/api/paas/v4",
    llm_model_name: "glm-4-plus",
    vlm_base_url: "https://open.bigmodel.cn/api/paas/v4",
    vlm_model_name: "glm-4v-plus",
  },
  openai: {
    label: "OpenAI",
    llm_base_url: "https://api.openai.com/v1",
    llm_model_name: "gpt-4o-mini",
    vlm_base_url: "https://api.openai.com/v1",
    vlm_model_name: "gpt-4o",
  },
  ollama: {
    label: "Ollama 本地",
    llm_base_url: "http://127.0.0.1:11434/v1",
    llm_model_name: "qwen2.5:7b",
    vlm_base_url: "http://127.0.0.1:11434/v1",
    vlm_model_name: "qwen2.5vl:7b",
  },
  custom: {
    label: "自定义",
    llm_base_url: "",
    llm_model_name: "",
    vlm_base_url: "",
    vlm_model_name: "",
  },
};

function normalizeBrowserMode(mode?: string): BrowserMode {
  if (
    mode === "resident" ||
    mode === "cdp" ||
    mode === "headless" ||
    mode === "visible_persistent"
  ) {
    return mode;
  }
  return "resident";
}

function formatErr(err: unknown): string {
  if (err instanceof ApiError) {
    return `[${err.errorCode || `HTTP ${err.status}`}] ${err.message}`;
  }
  return err instanceof Error ? err.message : String(err);
}

export const SettingsView: React.FC<SettingsViewProps> = ({
  lang,
  settingsPayload,
  onSettingsUpdated,
  onReloadSettings,
}) => {
  const [form, setForm] = useState<UserRuntimeSettings>(DEFAULT_SETTINGS);
  const [thresholdInput, setThresholdInput] = useState("50000");
  const [llmApiKey, setLlmApiKey] = useState("");
  const [vlmApiKey, setVlmApiKey] = useState("");
  const [showLlmKey, setShowLlmKey] = useState(false);
  const [showVlmKey, setShowVlmKey] = useState(false);

  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [reloading, setReloading] = useState(false);
  const [saveBanner, setSaveBanner] = useState<{ tone: "success" | "error"; text: string } | null>(
    null
  );

  // CDP launch state
  const [launchingCdp, setLaunchingCdp] = useState(false);
  const [cdpFeedback, setCdpFeedback] = useState<{ ok: boolean; text: string } | null>(null);
  const [openingResident, setOpeningResident] = useState(false);
  const [residentFeedback, setResidentFeedback] = useState<{ ok: boolean; text: string } | null>(
    null
  );

  // LLM / VLM test state
  const [testingTarget, setTestingTarget] = useState<"llm" | "vlm" | null>(null);
  const [llmTestResult, setLlmTestResult] = useState<TestLlmResponse | null>(null);
  const [vlmTestResult, setVlmTestResult] = useState<TestLlmResponse | null>(null);

  // Diagnostics state
  const [exportingDiag, setExportingDiag] = useState(false);
  const [copiedDiag, setCopiedDiag] = useState(false);
  const [diagMessage, setDiagMessage] = useState("");

  useEffect(() => {
    if (!settingsPayload?.settings) return;
    const s = settingsPayload.settings;
    setForm({
      ...DEFAULT_SETTINGS,
      ...s,
      browser_mode: normalizeBrowserMode(s.browser_mode),
    });
    setThresholdInput(String(s.high_amount_threshold ?? 50000));
    setDirty(false);
  }, [settingsPayload]);

  const presets: Record<string, ModelPreset> =
    settingsPayload?.presets && Object.keys(settingsPayload.presets).length > 0
      ? settingsPayload.presets
      : FALLBACK_PRESETS;

  const installedBrowsers = settingsPayload?.installed_browsers || [];
  const cdpStatus = settingsPayload?.cdp_status || {
    connected: false,
    browser: "",
    pages_count: 0,
  };

  const patchForm = <K extends keyof UserRuntimeSettings>(key: K, value: UserRuntimeSettings[K]) => {
    setForm((prev) => ({ ...prev, [key]: value }));
    setDirty(true);
    setSaveBanner(null);
  };

  const applyPreset = (presetKey: string, preset: ModelPreset) => {
    setForm((prev) => ({
      ...prev,
      llm_provider: presetKey,
      llm_base_url: preset.llm_base_url || prev.llm_base_url,
      llm_model_name: preset.llm_model_name || prev.llm_model_name,
      vlm_base_url: preset.vlm_base_url || prev.vlm_base_url,
      vlm_model_name: preset.vlm_model_name || prev.vlm_model_name,
    }));
    setDirty(true);
    setSaveBanner(null);
    setLlmTestResult(null);
    setVlmTestResult(null);
  };

  const handleSave = async () => {
    setSaving(true);
    setSaveBanner(null);
    try {
      const parsedThreshold = Number(thresholdInput);
      const body: SettingsUpdateRequest = {
        browser_mode: form.browser_mode,
        browser_channel: form.browser_channel || "auto",
        cdp_url: form.cdp_url.trim() || "http://127.0.0.1:9222",
        llm_provider: form.llm_provider || "deepseek",
        llm_base_url: form.llm_base_url.trim(),
        llm_model_name: form.llm_model_name.trim(),
        vlm_base_url: form.vlm_base_url.trim(),
        vlm_model_name: form.vlm_model_name.trim(),
        high_amount_threshold:
          Number.isFinite(parsedThreshold) && parsedThreshold > 0 ? parsedThreshold : 50000,
        developer_mode: form.developer_mode,
      };
      if (llmApiKey.trim()) {
        body.llm_api_key = llmApiKey.trim();
      }
      if (vlmApiKey.trim()) {
        body.vlm_api_key = vlmApiKey.trim();
      }
      const updated = await api.updateSettings(body);
      if (updated && updated.settings) {
        onSettingsUpdated(updated);
      } else {
        await onReloadSettings();
      }
      setLlmApiKey("");
      setVlmApiKey("");
      setDirty(false);
      setSaveBanner({
        tone: "success",
        text: tr(lang, "设置已保存并立即生效。", "Settings saved and applied."),
      });
    } catch (err) {
      setSaveBanner({
        tone: "error",
        text: formatErr(err),
      });
    } finally {
      setSaving(false);
    }
  };

  const handleToggleDeveloperMode = async () => {
    const nextVal = !form.developer_mode;
    setForm((prev) => ({ ...prev, developer_mode: nextVal }));
    setSaveBanner(null);
    try {
      const updated = await api.updateSettings({ developer_mode: nextVal });
      if (updated && updated.settings) {
        onSettingsUpdated(updated);
      } else {
        await onReloadSettings();
      }
    } catch (err) {
      setDirty(true);
      setSaveBanner({ tone: "error", text: formatErr(err) });
    }
  };

  const handleReload = async () => {
    setReloading(true);
    try {
      await onReloadSettings();
    } finally {
      setReloading(false);
    }
  };

  const handleOpenResident = async () => {
    setOpeningResident(true);
    setResidentFeedback(null);
    try {
      const res = await api.openResidentBrowser();
      setResidentFeedback({
        ok: Boolean(res.ok),
        text:
          res.message ||
          (res.ok
            ? tr(lang, "常驻可视浏览器已打开。", "Resident visible browser opened.")
            : tr(lang, "打开常驻浏览器失败", "Failed to open resident browser.")),
      });
      if (res.ok) {
        setForm((prev) => ({ ...prev, browser_mode: "resident" }));
        try {
          const updated = await api.updateSettings({ browser_mode: "resident" });
          if (updated?.settings) {
            onSettingsUpdated(updated);
          } else {
            await onReloadSettings();
          }
        } catch {
          await onReloadSettings();
        }
      } else {
        await onReloadSettings();
      }
    } catch (err) {
      setResidentFeedback({ ok: false, text: formatErr(err) });
    } finally {
      setOpeningResident(false);
    }
  };

  const handleLaunchCdp = async () => {
    setLaunchingCdp(true);
    setCdpFeedback(null);
    try {
      const res = await api.launchCdpBrowser({
        channel: form.browser_channel || undefined,
      });
      setCdpFeedback({
        ok: Boolean(res.ok),
        text:
          res.ok
            ? res.message
              ? `${res.message} ${tr(lang, "已自动切换至 CDP 接管模式。", "Switched to CDP takeover mode.")}`
              : tr(
                  lang,
                  `已启动可接管浏览器 (${res.browser || "Browser"}) · ${res.cdp_url}，并自动切换至 CDP 接管模式。`,
                  `Launched attachable browser (${res.browser || "Browser"}) · ${res.cdp_url} and switched to CDP takeover mode.`
                )
            : res.message || tr(lang, "启动浏览器失败，请确认本机已安装 Edge 或 Chrome。", "Failed to launch browser."),
      });
      if (res.ok) {
        const nextCdpUrl = res.cdp_url || form.cdp_url.trim() || "http://127.0.0.1:9222";
        setForm((prev) => ({ ...prev, browser_mode: "cdp", cdp_url: nextCdpUrl }));
        try {
          const updated = await api.updateSettings({
            browser_mode: "cdp",
            cdp_url: nextCdpUrl,
          });
          if (updated?.settings) {
            onSettingsUpdated(updated);
          } else {
            await onReloadSettings();
          }
        } catch {
          await onReloadSettings();
        }
      } else {
        if (res.cdp_url && res.cdp_url !== form.cdp_url) {
          setForm((prev) => ({ ...prev, cdp_url: res.cdp_url }));
        }
        await onReloadSettings();
      }
    } catch (err) {
      setCdpFeedback({ ok: false, text: formatErr(err) });
    } finally {
      setLaunchingCdp(false);
    }
  };

  const handleTestLlm = async (target: "llm" | "vlm") => {
    setTestingTarget(target);
    if (target === "llm") setLlmTestResult(null);
    else setVlmTestResult(null);

    try {
      const res = await api.testLlmConnection({
        target,
        base_url: target === "llm" ? form.llm_base_url.trim() : form.vlm_base_url.trim(),
        model_name: target === "llm" ? form.llm_model_name.trim() : form.vlm_model_name.trim(),
        api_key:
          target === "llm"
            ? llmApiKey.trim() || undefined
            : vlmApiKey.trim() || undefined,
      });
      if (target === "llm") setLlmTestResult(res);
      else setVlmTestResult(res);
    } catch (err) {
      const fallback: TestLlmResponse = {
        ok: false,
        target,
        latency_ms: 0,
        status_code: err instanceof ApiError ? err.status : 0,
        message: formatErr(err),
      };
      if (target === "llm") setLlmTestResult(fallback);
      else setVlmTestResult(fallback);
    } finally {
      setTestingTarget(null);
    }
  };

  const handleExportDiagnostics = async (mode: "download" | "copy") => {
    setExportingDiag(true);
    setDiagMessage("");
    try {
      const data = await api.getDiagnostics();
      const jsonStr = JSON.stringify(data, null, 2);
      if (mode === "copy") {
        await navigator.clipboard?.writeText(jsonStr);
        setCopiedDiag(true);
        setTimeout(() => setCopiedDiag(false), 1800);
        setDiagMessage(
          tr(
            lang,
            "已复制脱敏诊断 JSON 到剪贴板（不含任何明文密码与 API Key）。",
            "Redacted diagnostics JSON copied to clipboard (secrets stripped)."
          )
        );
      } else {
        const blob = new Blob([jsonStr], { type: "application/json;charset=utf-8" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
        a.href = url;
        a.download = `beebridge-diagnostics-${stamp}.json`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
        setDiagMessage(
          tr(
            lang,
            "已导出脱敏诊断信息 JSON（已自动移除 API Key 与登录密码）。",
            "Exported redacted diagnostics JSON (API keys and passwords stripped)."
          )
        );
      }
    } catch (err) {
      setDiagMessage(formatErr(err));
    } finally {
      setExportingDiag(false);
    }
  };

  const browserModeCards: Array<{
    id: BrowserMode;
    icon: React.ComponentType<{ className?: string }>;
    badge?: string;
    title: string;
    desc: string;
  }> = [
    {
      id: "resident",
      icon: Globe,
      badge: tr(lang, "推荐", "Recommended"),
      title: tr(lang, "常驻窗口（填完保留）", "Resident Window (Stays Open)"),
      desc: tr(
        lang,
        "复用单个可见窗口，填表完成后页面保留在屏幕上，便于核对或扫码登录。",
        "Reuses one visible window and keeps pages open after filling."
      ),
    },
    {
      id: "visible_persistent",
      icon: Monitor,
      title: tr(lang, "单次可见窗口", "Visible Session"),
      desc: tr(
        lang,
        "每次执行打开可见窗口，支持手工扫码并保留登录态。",
        "Opens a visible window per run while keeping login cookies."
      ),
    },
    {
      id: "cdp",
      icon: Plug,
      title: tr(lang, "CDP 接管已有浏览器", "Attach via CDP"),
      desc: tr(
        lang,
        "连接本机调试端口，直接操作当前打开的 Edge/Chrome。",
        "Connects to your local debug port to drive Edge or Chrome directly."
      ),
    },
    {
      id: "headless",
      icon: Zap,
      title: tr(lang, "后台静默运行", "Headless Mode"),
      desc: tr(
        lang,
        "无界面后台执行，适合已验证稳定的批量任务。",
        "Runs silently in the background for proven batch jobs."
      ),
    },
  ];

  return (
    <div className="mx-auto max-w-5xl space-y-5 pb-14">
      {/* Header Bar */}
      <div className="flex flex-wrap items-center justify-between gap-4 rounded-lg border border-slate-200 bg-white px-5 py-4">
        <div>
          <div className="flex items-center gap-2.5">
            <h1 className="text-base font-semibold text-slate-900">
              {tr(lang, "系统设置", "Settings")}
            </h1>
            {settingsPayload?.local_desktop_mode && (
              <span className="inline-flex items-center gap-1 rounded border border-slate-200 bg-slate-50 px-2 py-0.5 text-[11px] font-medium text-slate-600">
                <Laptop className="h-3 w-3" />
                {tr(lang, "本机运行", "Local")}
              </span>
            )}
          </div>
          <p className="mt-1 text-xs text-slate-500">
            {tr(
              lang,
              "配置浏览器运行方式、模型接口与安全阈值。",
              "Configure browser mode, model endpoints, and safety thresholds."
            )}
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={handleReload}
            disabled={reloading}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${reloading ? "animate-spin" : ""}`} />
            {tr(lang, "刷新状态", "Refresh")}
          </button>
          <button
            type="button"
            data-testid="save-settings-btn"
            onClick={handleSave}
            disabled={saving}
            className="inline-flex items-center gap-1.5 rounded-md bg-slate-900 px-3.5 py-1.5 text-xs font-medium text-white transition hover:bg-slate-800 disabled:opacity-50"
          >
            {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
            {tr(lang, "保存设置", "Save Settings")}
            {dirty && <span className="ml-0.5 h-1.5 w-1.5 rounded-full bg-amber-400" />}
          </button>
        </div>
      </div>

      {saveBanner && (
        <div
          className={`flex items-center gap-2 rounded-md border px-4 py-2.5 text-xs font-medium ${
            saveBanner.tone === "success"
              ? "border-emerald-200 bg-emerald-50 text-emerald-800"
              : "border-rose-200 bg-rose-50 text-rose-700"
          }`}
        >
          {saveBanner.tone === "success" ? (
            <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
          ) : (
            <XCircle className="h-4 w-4 shrink-0 text-rose-600" />
          )}
          <span>{saveBanner.text}</span>
        </div>
      )}

      {/* Section 1: Browser Execution Mode */}
      <section className="rounded-lg border border-slate-200 bg-white p-5 space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">
              {tr(lang, "浏览器运行方式", "Browser Mode")}
            </h2>
            <p className="mt-0.5 text-xs text-slate-500">
              {tr(
                lang,
                "选择执行网页自动化时的浏览器展示方式。",
                "Choose how the browser behaves during web automation."
              )}
            </p>
          </div>

          <span className="inline-flex items-center gap-1.5 rounded border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px] font-medium text-slate-600">
            <span
              className={`h-1.5 w-1.5 rounded-full ${
                cdpStatus.connected ? "bg-emerald-500" : "bg-slate-400"
              }`}
            />
            {cdpStatus.connected
              ? tr(
                  lang,
                  `CDP 已连接 · ${cdpStatus.browser || "Browser"} (${cdpStatus.pages_count} 标签页)`,
                  `CDP Connected · ${cdpStatus.browser || "Browser"} (${cdpStatus.pages_count} tabs)`
                )
              : tr(lang, "CDP 未连接", "CDP Disconnected")}
          </span>
        </div>

        {/* 4 Mode Cards */}
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 lg:grid-cols-4">
          {browserModeCards.map((card) => {
            const Icon = card.icon;
            const selected = form.browser_mode === card.id;
            return (
              <button
                key={card.id}
                type="button"
                data-testid={`browser-mode-${card.id}`}
                onClick={() => patchForm("browser_mode", card.id)}
                className={`relative flex flex-col justify-between rounded-lg border p-3.5 text-left transition ${
                  selected
                    ? "border-slate-900 bg-slate-50/80 ring-1 ring-slate-900"
                    : "border-slate-200 bg-white hover:border-slate-300 hover:bg-slate-50/60"
                }`}
              >
                <div>
                  <div className="flex items-center justify-between gap-2">
                    <div
                      className={`flex h-7 w-7 items-center justify-center rounded-md ${
                        selected
                          ? "bg-slate-900 text-white"
                          : "bg-slate-100 text-slate-600"
                      }`}
                    >
                      <Icon className="h-3.5 w-3.5" />
                    </div>
                    <div className="flex items-center gap-1.5">
                      {card.badge && (
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-700">
                          {card.badge}
                        </span>
                      )}
                      {selected && (
                        <span className="flex h-4 w-4 items-center justify-center rounded-full bg-slate-900 text-white">
                          <Check className="h-2.5 w-2.5" />
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="mt-2.5 text-xs font-semibold text-slate-900">{card.title}</div>
                  <p className="mt-1 text-[11px] leading-relaxed text-slate-500">{card.desc}</p>
                </div>
              </button>
            );
          })}
        </div>

        {/* Resident Browser Quick Launch */}
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-slate-200 bg-slate-50/70 px-4 py-3">
          <div className="min-w-0 text-xs text-slate-800">
            <div className="flex flex-wrap items-center gap-2 font-medium">
              {tr(lang, "常驻窗口状态", "Resident Window Status")}
              <span className="inline-flex items-center gap-1.5 rounded border border-slate-200 bg-white px-2 py-0.5 text-[10px] font-medium text-slate-600">
                <span
                  className={`h-1.5 w-1.5 rounded-full ${
                    settingsPayload?.resident_browser_status?.open ? "bg-emerald-500" : "bg-slate-400"
                  }`}
                />
                {settingsPayload?.resident_browser_status?.open
                  ? tr(
                      lang,
                      `已打开 (${settingsPayload.resident_browser_status.pages_count ?? 1} 标签页)`,
                      `Open (${settingsPayload.resident_browser_status.pages_count ?? 1} tabs)`
                    )
                  : tr(lang, "未打开", "Not open")}
              </span>
            </div>
            {settingsPayload?.resident_browser_status?.current_url && (
              <div className="mt-0.5 truncate font-mono text-[11px] text-slate-500">
                {settingsPayload.resident_browser_status.current_url}
              </div>
            )}
          </div>
          <button
            type="button"
            data-testid="open-resident-browser-btn"
            disabled={openingResident}
            onClick={handleOpenResident}
            className="inline-flex items-center gap-1.5 rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-slate-800 disabled:opacity-50"
          >
            {openingResident ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <ExternalLink className="h-3.5 w-3.5" />
            )}
            {openingResident
              ? tr(lang, "正在打开...", "Opening...")
              : tr(lang, "打开常驻窗口", "Open Resident Window")}
          </button>
          {residentFeedback && (
            <div
              className={`flex w-full items-center gap-2 rounded-md border px-3 py-2 text-xs ${
                residentFeedback.ok
                  ? "border-emerald-200 bg-white text-emerald-800"
                  : "border-rose-200 bg-rose-50 text-rose-700"
              }`}
            >
              {residentFeedback.ok ? (
                <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
              ) : (
                <XCircle className="h-3.5 w-3.5 shrink-0 text-rose-600" />
              )}
              <span>{residentFeedback.text}</span>
            </div>
          )}
        </div>

        {/* Detected Browsers + Channel Picker + Launch CDP Button */}
        <div className="rounded-md border border-slate-200 bg-slate-50/50 p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <div className="text-xs font-medium text-slate-700">
                {tr(lang, "检测到的本机浏览器", "Detected System Browsers")}
              </div>
              <div className="mt-1.5 flex flex-wrap gap-2">
                {installedBrowsers.length > 0 ? (
                  installedBrowsers.map((b) => {
                    const isAvailable = Boolean(b.available ?? b.installed);
                    const binPath = b.path || b.executable_path || b.name;
                    const isPicked = form.browser_channel === b.channel;
                    return (
                      <button
                        key={b.channel}
                        type="button"
                        disabled={!isAvailable}
                        onClick={() => patchForm("browser_channel", b.channel)}
                        title={binPath}
                        className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium transition ${
                          !isAvailable
                            ? "cursor-not-allowed border-slate-200 bg-slate-100 text-slate-400"
                            : isPicked
                            ? "border-slate-900 bg-white text-slate-900 ring-1 ring-slate-900"
                            : "border-slate-200 bg-white text-slate-700 hover:border-slate-300"
                        }`}
                      >
                        <span
                          className={`h-1.5 w-1.5 rounded-full ${
                            isAvailable ? "bg-emerald-500" : "bg-slate-300"
                          }`}
                        />
                        <span>{b.name}</span>
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-500">
                          {isAvailable
                            ? tr(lang, "已就绪", "Ready")
                            : tr(lang, "未安装", "Missing")}
                        </span>
                      </button>
                    );
                  })
                ) : (
                  <span className="text-xs text-slate-500">
                    {tr(lang, "点击右侧选择浏览器内核通道", "Select preferred browser channel below")}
                  </span>
                )}
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <select
                aria-label={tr(lang, "浏览器通道", "Browser Channel")}
                value={form.browser_channel || "auto"}
                onChange={(e) => patchForm("browser_channel", e.target.value)}
                className="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-800 focus:border-slate-500 focus:outline-none"
              >
                <option value="auto">{tr(lang, "自动选择（优先内置 Chromium）", "Auto (Bundled Chromium First)")}</option>
                <option value="msedge">Microsoft Edge (msedge)</option>
                <option value="chrome">Google Chrome (chrome)</option>
                <option value="chromium">Chromium (Playwright)</option>
              </select>

              <button
                type="button"
                data-testid="launch-cdp-browser-btn"
                disabled={launchingCdp}
                onClick={handleLaunchCdp}
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-800 transition hover:bg-slate-50 disabled:opacity-50"
              >
                {launchingCdp ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <ExternalLink className="h-3.5 w-3.5" />
                )}
                {launchingCdp
                  ? tr(lang, "正在启动...", "Launching...")
                  : tr(lang, "启动 CDP 调试窗", "Launch CDP Window")}
              </button>
            </div>
          </div>

          {(form.browser_mode === "cdp" || form.developer_mode) && (
            <div className="flex flex-wrap items-center gap-3 border-t border-slate-200/70 pt-3">
              <label className="text-xs font-medium text-slate-600">
                {tr(lang, "CDP 接管地址", "CDP Endpoint URL")}
              </label>
              <input
                type="url"
                value={form.cdp_url}
                onChange={(e) => patchForm("cdp_url", e.target.value)}
                placeholder="http://127.0.0.1:9222"
                className="w-64 rounded-md border border-slate-200 bg-white px-3 py-1.5 font-mono text-xs text-slate-800 focus:border-slate-500 focus:outline-none"
              />
              <span className="text-[11px] text-slate-500">
                {tr(
                  lang,
                  "启动调试窗会自动开启 9222 端口，也可手动输入已有地址。",
                  "Launching opens port 9222 automatically, or enter an existing CDP URL."
                )}
              </span>
            </div>
          )}

          {cdpFeedback && (
            <div
              className={`flex items-center gap-2 rounded-md border px-3 py-2 text-xs ${
                cdpFeedback.ok
                  ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                  : "border-rose-200 bg-rose-50 text-rose-700"
              }`}
            >
              {cdpFeedback.ok ? (
                <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
              ) : (
                <XCircle className="h-3.5 w-3.5 shrink-0 text-rose-600" />
              )}
              <span>{cdpFeedback.text}</span>
            </div>
          )}
        </div>
      </section>

      {/* Section 2: AI Model Configuration (Optional) */}
      <section className="rounded-lg border border-slate-200 bg-white p-5 space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex items-start gap-2.5">
            <Bot className="mt-0.5 h-4 w-4 shrink-0 text-slate-500" />
            <div>
              <h2 className="text-sm font-semibold text-slate-900">
                {tr(lang, "模型接口（可选）", "Model Endpoints (Optional)")}
              </h2>
              <p className="mt-0.5 text-xs text-slate-500">
                {tr(
                  lang,
                  "常规操作本地执行；仅控件识别增强、界面自愈或复杂规划时调用模型。",
                  "Routine actions run locally; models are only called for vision enhancement, healing, or planning."
                )}
              </p>
            </div>
          </div>
          <span className="inline-flex flex-wrap items-center gap-1.5">
            {settingsPayload?.env_synced && (
              <span
                data-testid="env-synced-badge"
                className="inline-flex items-center gap-1 rounded border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700"
              >
                <CheckCircle2 className="h-3 w-3" />
                {tr(lang, "已同步 .env", "Synced from .env")}
              </span>
            )}
            <span className="rounded border border-slate-200 bg-slate-50 px-2 py-0.5 text-[11px] font-medium text-slate-600">
              {tr(lang, "OpenAI 兼容接口", "OpenAI-Compatible API")}
            </span>
          </span>
        </div>

        {/* One-Click Preset Buttons */}
        <div>
          <div className="mb-2 text-xs font-medium text-slate-600">
            {tr(lang, "厂商预设", "Provider Presets")}
          </div>
          <div className="flex flex-wrap gap-1.5">
            {Object.entries(presets).map(([key, preset]) => {
              const active = form.llm_provider === key;
              return (
                <button
                  key={key}
                  type="button"
                  onClick={() => applyPreset(key, preset)}
                  className={`rounded-md border px-3 py-1 text-xs font-medium transition ${
                    active
                      ? "border-slate-900 bg-slate-900 text-white"
                      : "border-slate-200 bg-white text-slate-700 hover:bg-slate-50"
                  }`}
                >
                  {preset.label || key}
                </button>
              );
            })}
          </div>
          {presets[form.llm_provider]?.notes && (
            <p className="mt-2 text-[11px] text-slate-500">
              {presets[form.llm_provider].notes}
            </p>
          )}
        </div>

        {/* LLM & VLM 2-Column Config Cards */}
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          {/* Text Model (LLM) Card */}
          <div className="rounded-md border border-slate-200 bg-slate-50/40 p-4 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="text-xs font-semibold text-slate-900">
                {tr(lang, "文本模型 (LLM)", "Text Model (LLM)")}
              </div>
              {settingsPayload?.llm_key_configured ? (
                <span className="inline-flex items-center gap-1 rounded border border-emerald-200 bg-emerald-50 px-2 py-0.5 font-mono text-[10px] font-medium text-emerald-700">
                  <CheckCircle2 className="h-3 w-3" />
                  {tr(lang, "已配置", "Saved")} {settingsPayload.llm_key_masked || "sk-****"}
                </span>
              ) : (
                <span className="rounded bg-slate-200/80 px-2 py-0.5 text-[10px] font-medium text-slate-600">
                  {tr(lang, "未配置密钥", "No Key")}
                </span>
              )}
            </div>

            <div>
              <label className="block text-[11px] font-medium text-slate-600">
                {tr(lang, "接口地址 (Base URL)", "Base URL")}
              </label>
              <input
                type="url"
                value={form.llm_base_url}
                onChange={(e) => patchForm("llm_base_url", e.target.value)}
                placeholder="https://api.deepseek.com"
                className="mt-1 w-full rounded-md border border-slate-200 bg-white px-3 py-1.5 font-mono text-xs text-slate-800 focus:border-slate-500 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-[11px] font-medium text-slate-600">
                {tr(lang, "模型名称 (Model Name)", "Model Name")}
              </label>
              <input
                type="text"
                value={form.llm_model_name}
                onChange={(e) => patchForm("llm_model_name", e.target.value)}
                placeholder="deepseek-flash / qwen-plus"
                className="mt-1 w-full rounded-md border border-slate-200 bg-white px-3 py-1.5 font-mono text-xs text-slate-800 focus:border-slate-500 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-[11px] font-medium text-slate-600">
                {tr(lang, "API Key（本机保存）", "API Key (Stored Locally)")}
              </label>
              <div className="relative mt-1">
                <input
                  type={showLlmKey ? "text" : "password"}
                  value={llmApiKey}
                  onChange={(e) => {
                    setLlmApiKey(e.target.value);
                    setDirty(true);
                  }}
                  placeholder={
                    settingsPayload?.llm_key_configured
                      ? tr(
                          lang,
                          `留空保持当前密钥 (${settingsPayload.llm_key_masked || "已保存"})`,
                          `Leave blank to keep (${settingsPayload.llm_key_masked || "saved"})`
                        )
                      : "sk-..."
                  }
                  className="w-full rounded-md border border-slate-200 bg-white py-1.5 pr-9 pl-3 font-mono text-xs text-slate-800 focus:border-slate-500 focus:outline-none"
                />
                <button
                  type="button"
                  onClick={() => setShowLlmKey(!showLlmKey)}
                  className="absolute top-1.5 right-2.5 text-slate-400 hover:text-slate-600"
                  aria-label="Toggle LLM API key visibility"
                >
                  {showLlmKey ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
                </button>
              </div>
            </div>

            <div className="pt-1">
              <button
                type="button"
                disabled={testingTarget !== null}
                onClick={() => handleTestLlm("llm")}
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                {testingTarget === "llm" ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Zap className="h-3.5 w-3.5 text-slate-500" />
                )}
                {tr(lang, "测试文本模型", "Test Text Model")}
              </button>
            </div>

            {llmTestResult && (
              <div
                className={`rounded-md border px-3 py-2 text-xs ${
                  llmTestResult.ok
                    ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                    : "border-rose-200 bg-rose-50 text-rose-700"
                }`}
              >
                <div className="flex items-center gap-1.5 font-semibold">
                  {llmTestResult.ok ? (
                    <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
                  ) : (
                    <XCircle className="h-3.5 w-3.5 shrink-0 text-rose-600" />
                  )}
                  <span>
                    {llmTestResult.ok
                      ? tr(lang, "文本模型连接成功", "LLM Connection OK")
                      : tr(lang, "文本模型连接失败", "LLM Connection Failed")}
                  </span>
                  {llmTestResult.latency_ms > 0 && (
                    <span className="ml-auto font-mono text-[10px] tabular-nums">
                      {Math.round(llmTestResult.latency_ms)}ms · HTTP {llmTestResult.status_code}
                    </span>
                  )}
                </div>
                {llmTestResult.message && (
                  <div className="mt-1 break-words text-[11px] opacity-90">
                    {llmTestResult.message}
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Vision Model (VLM) Card */}
          <div className="rounded-md border border-slate-200 bg-slate-50/40 p-4 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="text-xs font-semibold text-slate-900">
                {tr(lang, "视觉模型 (VLM)", "Vision Model (VLM)")}
              </div>
              {settingsPayload?.vlm_key_configured ? (
                <span className="inline-flex items-center gap-1 rounded border border-emerald-200 bg-emerald-50 px-2 py-0.5 font-mono text-[10px] font-medium text-emerald-700">
                  <CheckCircle2 className="h-3 w-3" />
                  {tr(lang, "已配置", "Saved")} {settingsPayload.vlm_key_masked || "sk-****"}
                </span>
              ) : (
                <span className="rounded bg-slate-200/80 px-2 py-0.5 text-[10px] font-medium text-slate-600">
                  {tr(lang, "未配置密钥", "No Key")}
                </span>
              )}
            </div>

            <div>
              <label className="block text-[11px] font-medium text-slate-600">
                {tr(lang, "接口地址 (Base URL)", "Base URL")}
              </label>
              <input
                type="url"
                value={form.vlm_base_url}
                onChange={(e) => patchForm("vlm_base_url", e.target.value)}
                placeholder="https://api.deepseek.com"
                className="mt-1 w-full rounded-md border border-slate-200 bg-white px-3 py-1.5 font-mono text-xs text-slate-800 focus:border-slate-500 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-[11px] font-medium text-slate-600">
                {tr(lang, "模型名称 (Model Name)", "Model Name")}
              </label>
              <input
                type="text"
                value={form.vlm_model_name}
                onChange={(e) => patchForm("vlm_model_name", e.target.value)}
                placeholder="deepseek-flash / qwen3-vl-plus"
                className="mt-1 w-full rounded-md border border-slate-200 bg-white px-3 py-1.5 font-mono text-xs text-slate-800 focus:border-slate-500 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-[11px] font-medium text-slate-600">
                {tr(lang, "API Key（留空则沿用文本模型密钥）", "API Key (Optional if same as LLM)")}
              </label>
              <div className="relative mt-1">
                <input
                  type={showVlmKey ? "text" : "password"}
                  value={vlmApiKey}
                  onChange={(e) => {
                    setVlmApiKey(e.target.value);
                    setDirty(true);
                  }}
                  placeholder={
                    settingsPayload?.vlm_key_configured
                      ? tr(
                          lang,
                          `留空保持当前密钥 (${settingsPayload.vlm_key_masked || "已保存"})`,
                          `Leave blank to keep (${settingsPayload.vlm_key_masked || "saved"})`
                        )
                      : "sk-..."
                  }
                  className="w-full rounded-md border border-slate-200 bg-white py-1.5 pr-9 pl-3 font-mono text-xs text-slate-800 focus:border-slate-500 focus:outline-none"
                />
                <button
                  type="button"
                  onClick={() => setShowVlmKey(!showVlmKey)}
                  className="absolute top-1.5 right-2.5 text-slate-400 hover:text-slate-600"
                  aria-label="Toggle VLM API key visibility"
                >
                  {showVlmKey ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
                </button>
              </div>
            </div>

            <div className="pt-1">
              <button
                type="button"
                disabled={testingTarget !== null}
                onClick={() => handleTestLlm("vlm")}
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                {testingTarget === "vlm" ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Zap className="h-3.5 w-3.5 text-slate-500" />
                )}
                {tr(lang, "测试视觉模型", "Test Vision Model")}
              </button>
            </div>

            {vlmTestResult && (
              <div
                className={`rounded-md border px-3 py-2 text-xs ${
                  vlmTestResult.ok
                    ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                    : "border-rose-200 bg-rose-50 text-rose-700"
                }`}
              >
                <div className="flex items-center gap-1.5 font-semibold">
                  {vlmTestResult.ok ? (
                    <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
                  ) : (
                    <XCircle className="h-3.5 w-3.5 shrink-0 text-rose-600" />
                  )}
                  <span>
                    {vlmTestResult.ok
                      ? tr(lang, "视觉模型连接成功", "VLM Connection OK")
                      : tr(lang, "视觉模型连接失败", "VLM Connection Failed")}
                  </span>
                  {vlmTestResult.latency_ms > 0 && (
                    <span className="ml-auto font-mono text-[10px] tabular-nums">
                      {Math.round(vlmTestResult.latency_ms)}ms · HTTP {vlmTestResult.status_code}
                    </span>
                  )}
                </div>
                {vlmTestResult.message && (
                  <div className="mt-1 break-words text-[11px] opacity-90">
                    {vlmTestResult.message}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </section>

      {/* Section 3: Safety Confirmation & UI Preferences */}
      <section className="rounded-lg border border-slate-200 bg-white p-5 space-y-4">
        <div className="flex items-start gap-2.5">
          <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-slate-500" />
          <div>
            <h2 className="text-sm font-semibold text-slate-900">
              {tr(lang, "安全与偏好", "Safety & Preferences")}
            </h2>
            <p className="mt-0.5 text-xs text-slate-500">
              {tr(
                lang,
                "调整金额确认阈值、界面细节层级，或导出脱敏诊断信息。",
                "Tune confirmation threshold, detail level, or export redacted diagnostics."
              )}
            </p>
          </div>
        </div>

        <div className="divide-y divide-slate-100 rounded-md border border-slate-200">
          {/* High Amount Threshold */}
          <div className="flex flex-wrap items-center justify-between gap-4 p-4">
            <div className="max-w-lg">
              <div className="text-xs font-semibold text-slate-900">
                {tr(lang, "高风险金额人工确认阈值", "High-Risk Amount Confirmation Threshold")}
              </div>
              <p className="mt-0.5 text-xs text-slate-500">
                {tr(
                  lang,
                  "当表单涉及金额大于或等于该数值时，自动暂停执行并转入「待确认」列表等待您手动放行。",
                  "When a task amount reaches or exceeds this value, execution pauses for manual confirmation."
                )}
              </p>
            </div>
            <div className="flex items-center gap-2">
              <span className="text-xs font-medium text-slate-500">≥</span>
              <input
                type="number"
                min={1}
                step={1000}
                value={thresholdInput}
                onChange={(e) => {
                  setThresholdInput(e.target.value);
                  const n = Number(e.target.value);
                  if (Number.isFinite(n) && n > 0) {
                    patchForm("high_amount_threshold", n);
                  } else {
                    setDirty(true);
                  }
                }}
                className="w-36 rounded-md border border-slate-200 bg-white px-3 py-1.5 text-right font-mono text-xs font-semibold tabular-nums text-slate-900 focus:border-slate-500 focus:outline-none"
              />
            </div>
          </div>

          {/* Developer Mode Switch */}
          <div className="flex flex-wrap items-center justify-between gap-4 p-4">
            <div className="max-w-lg">
              <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-900">
                <Code2 className="h-3.5 w-3.5 text-slate-500" />
                {tr(lang, "开发者高级视图", "Developer Advanced View")}
              </div>
              <p className="mt-0.5 text-xs text-slate-500">
                {tr(
                  lang,
                  "开启后显示 CSS 选择器、窗口正则、Profile ID 与 MCP Schema。",
                  "Show CSS selectors, window regexes, Profile IDs, and MCP schemas."
                )}
              </p>
            </div>
            <button
              type="button"
              role="switch"
              data-testid="developer-mode-toggle"
              aria-checked={form.developer_mode}
              onClick={handleToggleDeveloperMode}
              className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer items-center rounded-full transition-colors ${
                form.developer_mode ? "bg-slate-900" : "bg-slate-200"
              }`}
            >
              <span
                className={`inline-block h-4.5 w-4.5 transform rounded-full bg-white shadow-xs transition-transform ${
                  form.developer_mode ? "translate-x-5.5" : "translate-x-1"
                }`}
              />
            </button>
          </div>

          {/* Export Diagnostics */}
          <div className="flex flex-wrap items-center justify-between gap-4 p-4">
            <div className="max-w-lg">
              <div className="text-xs font-semibold text-slate-900">
                {tr(lang, "脱敏环境诊断信息", "Redacted Diagnostics Bundle")}
              </div>
              <p className="mt-0.5 text-xs text-slate-500">
                {tr(
                  lang,
                  "导出浏览器状态、环境信息与错误摘要用于排查问题，已自动移除 API Key 与密码。",
                  "Export browser status, runtime info, and sanitized logs with secrets stripped."
                )}
              </p>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={exportingDiag}
                onClick={() => handleExportDiagnostics("copy")}
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                {copiedDiag ? (
                  <Check className="h-3.5 w-3.5 text-emerald-600" />
                ) : (
                  <Copy className="h-3.5 w-3.5" />
                )}
                {copiedDiag ? tr(lang, "已复制", "Copied") : tr(lang, "复制 JSON", "Copy JSON")}
              </button>
              <button
                type="button"
                data-testid="export-diagnostics-btn"
                disabled={exportingDiag}
                onClick={() => handleExportDiagnostics("download")}
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-50"
              >
                {exportingDiag ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Download className="h-3.5 w-3.5" />
                )}
                {tr(lang, "导出脱敏诊断信息", "Export Diagnostics JSON")}
              </button>
            </div>
          </div>
        </div>

        {diagMessage && (
          <div className="rounded-md border border-slate-200 bg-slate-50 px-3.5 py-2 text-xs text-slate-700">
            {diagMessage}
          </div>
        )}
      </section>
    </div>
  );
};
