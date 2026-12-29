import {editedSettings} from "../lib/inbox";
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
  Sparkles,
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
  initialPane?: number;
  openDeveloper?: boolean;
  compact:boolean;setCompact:(next:boolean)=>void;setLang:(next:Lang)=>void;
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
  openDeveloper, initialPane = 0,
  lang,
  settingsPayload, compact, setCompact, setLang,
  onSettingsUpdated,
  onReloadSettings,
}) => {
  const [pane,setPane]=useState(openDeveloper ? 4 : initialPane);
  const original=React.useRef(DEFAULT_SETTINGS);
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
    if (!settingsPayload?.settings || dirty) return;
    const s = settingsPayload.settings;
    original.current = {
      ...DEFAULT_SETTINGS,
      ...s,
      browser_mode: normalizeBrowserMode(s.browser_mode),
    };
    setForm(original.current);
    setThresholdInput(String(s.high_amount_threshold ?? 50000));
    setDirty(false);
  }, [settingsPayload,dirty]);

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
      if (!settingsPayload || !Number.isFinite(parsedThreshold) || parsedThreshold < 0.01 || parsedThreshold > 50000 || Number(parsedThreshold.toFixed(2)) !== parsedThreshold) {
        setPane(3); throw new Error(tr(lang,"审批门槛须在 0.01 至 50,000 元之间，最多两位小数。","Choose an approval threshold from 0.01 to 50,000 with at most two decimal places."));
      }
      const body: SettingsUpdateRequest = editedSettings(original.current,{...form,high_amount_threshold:parsedThreshold});
      if (llmApiKey.trim()) {
        body.llm_api_key = llmApiKey.trim();
      }
      if (vlmApiKey.trim()) {
        body.vlm_api_key = vlmApiKey.trim();
      }
      if(!Object.keys(body).length){setDirty(false);return}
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
    if(dirty){setSaveBanner({tone:"error",text:tr(lang,"请先保存正在编辑的设置。","Save pending changes before switching.")});return}
    setSaving(true);
    setSaveBanner(null);
    try {
      const updated = await api.updateSettings({ developer_mode: nextVal });
      if (updated && updated.settings) {
        onSettingsUpdated(updated);
      } else {
        await onReloadSettings();
      }
    } catch (err) {
      setSaveBanner({ tone: "error", text: formatErr(err) });
    } finally {setSaving(false)}
  };

  const handleReload = async () => {
    if(dirty&&!window.confirm(tr(lang,"放弃未保存的编辑并刷新？","Discard unsaved changes and refresh?")))return;
    setReloading(true);
    try {
      await onReloadSettings();
      setDirty(false);setLlmApiKey("");setVlmApiKey("");setSaveBanner(null);
    } catch(err) {setSaveBanner({tone:"error",text:formatErr(err)})} finally {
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
    if (settingsPayload?.model_locked && !llmApiKey.trim() &&
        !settingsPayload.llm_key_configured && !settingsPayload.vlm_key_configured) {
      const showResult = target === "llm" ? setLlmTestResult : setVlmTestResult;
      showResult({
        target, ok:false, missingKey:true, latency_ms:0, status_code:0,
        message:tr(lang,"请在文本推理模型栏填写 DeepSeek 密钥，再测试连接。文本和视觉共用这把密钥，保存后持续生效。",
          "Enter the shared DeepSeek key under Text Reasoning, then test. Save it to use it for both models.")
      });
      return;
    }
    setTestingTarget(target);
    if (target === "llm") setLlmTestResult(null);
    else setVlmTestResult(null);

    try {
      const res = await api.testLlmConnection({
        target,
        base_url: target === "llm" ? form.llm_base_url.trim() : form.vlm_base_url.trim(),
        model_name: target === "llm" ? form.llm_model_name.trim() : form.vlm_model_name.trim(),
        api_key:
          target === "llm" || settingsPayload?.model_locked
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

      title: tr(lang, "常驻可视浏览器 · 填完不关闭", "Resident Visible Browser · Stays Open"),
      desc: tr(
        lang,
        "一个长期保留的可见窗口，填表完成后页面原样留在屏幕上，方便核对或扫码登录。已发送或状态不明时请勿再次提交",
        "One long-lived visible window. After filling, the page stays on screen so you can review or scan QR codes. Do not repeat uncertain submissions."
      ),
    },
    {
      id: "visible_persistent",
      icon: Monitor,
      title: tr(lang, "弹出可见浏览器", "Visible Browser"),
      desc: tr(
        lang,
        "肉眼可见每步填表，支持手工扫码并记住登录态",
        "Watch every fill step live, scan QR codes manually, and keep login cookies."
      ),
    },
    {
      id: "cdp",
      icon: Plug,
      title: tr(lang, "接管当前浏览器标签页", "Attach to Open Browser Tab (CDP)"),
      desc: tr(
        lang,
        "直接在你正在看的 Edge/Chrome 窗口里实时操作",
        "Operate directly inside your live Edge or Chrome window in real time."
      ),
    },
    {
      id: "headless",
      icon: Zap,
      title: tr(lang, "后台静默执行", "Headless Background Mode"),
      desc: tr(
        lang,
        "适合已验证稳定的批量任务",
        "Runs silently in the background — ideal for proven batch jobs."
      ),
    },
  ];

  return (
    <div className="of-prefs of-sub">
      {/* Header Bar */}
      <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-slate-200/90 bg-white p-5 shadow-xs">
        <div>
          <div className="flex items-center gap-2.5">
            <h1 className="text-lg font-bold text-slate-900">
              {tr(lang, "设置", "Settings")}
            </h1>
            {settingsPayload?.local_desktop_mode && (
              <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-700 ring-1 ring-emerald-200/80">
                <Laptop className="h-3 w-3" />
                {tr(lang, "本机模式", "Local Mode")}
              </span>
            )}
          </div>
          <p className="mt-1 text-xs text-slate-500">
            {tr(
              lang,
              "浏览器、模型和审批门槛需要保存后生效。",
              "Save browser, model and approval changes to apply them."
            )}
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={handleReload}
            disabled={reloading}
            className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${reloading ? "animate-spin" : ""}`} />
            {tr(lang, "刷新状态", "Refresh")}
          </button>
          <button
            type="button"
            data-testid="save-settings-btn"
            onClick={handleSave}
            disabled={saving||!settingsPayload||reloading}
            className="inline-flex items-center gap-1.5 rounded-xl bg-slate-900 px-4 py-2 text-xs font-semibold text-white shadow-xs transition hover:bg-slate-800 disabled:opacity-50"
          >
            {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
            {tr(lang, "保存设置", "Save Settings")}
            {dirty && <span className="ml-0.5 h-1.5 w-1.5 rounded-full bg-amber-400" />}
          </button>
        </div>
      </div>

      {saveBanner && (
        <div
          className={`flex items-center gap-2 rounded-xl border px-4 py-3 text-xs font-medium ${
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

      <div className="of-prefgrid">
       <div className="of-prefnav">{(lang==="zh"?["通用","浏览器","模型配置","安全与审批","开发者与诊断"]:["General","Browser","Models","Approvals","Developer & diagnostics"]).map((name,i)=>
        <button type="button" key={i} aria-pressed={pane===i} onClick={()=>setPane(i)}>{name}</button>)}</div>
       <div className="of-prefcontent">
       {!settingsPayload&&<p className="of-note">{tr(lang,"未取得当前设置，请刷新。","Settings unavailable. Refresh before editing.")}</p>}
       <section hidden={pane!==0}>
        <h2>{tr(lang,"通用","General")}</h2>
        <label>{tr(lang,"显示语言","Language")}<select value={lang} onChange={e=>setLang(e.target.value as Lang)}><option value="zh">简体中文</option><option value="en">English</option></select></label>
        <label>{tr(lang,"表格行高","Row height")}<select value={compact?"compact":"standard"} onChange={e=>setCompact(e.target.value==="compact")}><option value="standard">{tr(lang,"标准","Regular")}</option><option value="compact">{tr(lang,"紧凑","Compact")}</option></select></label>
        <p>{tr(lang,"语言和行高仅保存在当前浏览器。按 Ctrl K 查找应用、批次和订单。","Language and row height are local to this browser. Press Ctrl K to search.")}</p>
       </section>
       <fieldset disabled={!settingsPayload||saving||reloading} className="min-w-0">
      <section hidden={pane!==1} className="rounded-2xl border border-slate-200/90 bg-white p-5 shadow-xs space-y-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-sky-50 text-sky-600 ring-1 ring-sky-200/70">
              <Globe className="h-4.5 w-4.5" />
            </div>
            <div>
              <h2 className="text-sm font-bold text-slate-900">
                {tr(lang, "浏览器执行模式", "Browser Execution Mode")}
              </h2>
              <p className="text-xs text-slate-500">
                {tr(
                  lang,
                  "选择执行网页自动化时的浏览器展示方式，日常推荐「弹出可见浏览器」或「接管当前标签页」。",
                  "Choose how the browser behaves during web automation."
                )}
              </p>
            </div>
          </div>

          <span
            className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-medium ring-1 ${
              cdpStatus.connected
                ? "bg-emerald-50 text-emerald-700 ring-emerald-200"
                : "bg-slate-50 text-slate-600 ring-slate-200"
            }`}
          >
            <span
              className={`h-2 w-2 rounded-full ${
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
                className={`relative flex flex-col justify-between rounded-xl border p-4 text-left transition ${
                  selected
                    ? "border-amber-400 bg-amber-50/45 ring-2 ring-amber-400/30 shadow-xs"
                    : "border-slate-200 bg-white hover:border-slate-300 hover:bg-slate-50/60"
                }`}
              >
                <div>
                  <div className="flex items-center justify-between gap-2">
                    <div
                      className={`flex h-8 w-8 items-center justify-center rounded-lg ${
                        selected
                          ? "bg-amber-500 text-white"
                          : "bg-slate-100 text-slate-600"
                      }`}
                    >
                      <Icon className="h-4 w-4" />
                    </div>
                    <div className="flex items-center gap-1.5">
                      {card.badge && (
                        <span className="rounded-full bg-emerald-100 px-2 py-0.5 text-[10px] font-semibold text-emerald-800">
                          {card.badge}
                        </span>
                      )}
                      {selected && (
                        <span className="flex h-5 w-5 items-center justify-center rounded-full bg-amber-500 text-white">
                          <Check className="h-3 w-3" />
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="mt-3 text-sm font-semibold text-slate-900">{card.title}</div>
                  <p className="mt-1 text-xs leading-relaxed text-slate-600">{card.desc}</p>
                </div>
              </button>
            );
          })}
        </div>

        {/* Resident Browser Quick Launch */}
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-emerald-200 bg-emerald-50/60 px-4 py-3">
          <div className="min-w-0 text-xs text-emerald-900">
            <div className="flex flex-wrap items-center gap-2 font-semibold">
              {tr(lang, "常驻可视浏览器", "Resident Visible Browser")}
              <span
                className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-semibold ring-1 ${
                  settingsPayload?.resident_browser_status?.open
                    ? "bg-emerald-100 text-emerald-800 ring-emerald-300"
                    : "bg-white text-slate-500 ring-slate-200"
                }`}
              >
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
              <div className="mt-0.5 truncate font-mono text-[11px] text-emerald-700">
                {settingsPayload.resident_browser_status.current_url}
              </div>
            )}
          </div>
          <button
            type="button"
            data-testid="open-resident-browser-btn"
            disabled={openingResident}
            onClick={handleOpenResident}
            className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-600 px-3.5 py-2 text-xs font-semibold text-white shadow-xs transition hover:bg-emerald-700 disabled:opacity-50"
          >
            {openingResident ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <ExternalLink className="h-3.5 w-3.5" />
            )}
            {openingResident
              ? tr(lang, "正在打开...", "Opening...")
              : tr(lang, "打开常驻可视浏览器", "Open Resident Browser")}
          </button>
          {residentFeedback && (
            <div
              className={`flex w-full items-center gap-2 rounded-lg border px-3 py-2 text-xs ${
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
        <div className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-4 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <div className="text-xs font-semibold text-slate-800">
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
                        className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition ${
                          !isAvailable
                            ? "cursor-not-allowed border-slate-200 bg-slate-100/80 text-slate-400"
                            : isPicked
                            ? "border-emerald-400 bg-emerald-50 text-emerald-800 ring-1 ring-emerald-300"
                            : "border-slate-200 bg-white text-slate-700 hover:border-emerald-300 hover:bg-emerald-50/40"
                        }`}
                      >
                        <span
                          className={`h-2 w-2 rounded-full ${
                            isAvailable ? "bg-emerald-500" : "bg-slate-300"
                          }`}
                        />
                        <span>{b.name}</span>
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] ${
                            isAvailable
                              ? "bg-emerald-100 text-emerald-800"
                              : "bg-slate-200 text-slate-500"
                          }`}
                        >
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
                className="rounded-xl border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-800 focus:border-amber-500 focus:outline-none"
              >
                <option value="auto">{tr(lang, "自动选择（优先本机 Edge/Chrome）", "Auto (Edge/Chrome)")}</option>
                <option value="msedge">Microsoft Edge (msedge)</option>
                <option value="chrome">Google Chrome (chrome)</option>
                <option value="chromium">Chromium (Playwright)</option>
              </select>

              <button
                type="button"
                data-testid="launch-cdp-browser-btn"
                disabled={launchingCdp}
                onClick={handleLaunchCdp}
                className="inline-flex items-center gap-1.5 rounded-xl bg-sky-600 px-3.5 py-2 text-xs font-semibold text-white shadow-xs transition hover:bg-sky-700 disabled:opacity-50"
              >
                {launchingCdp ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <ExternalLink className="h-3.5 w-3.5" />
                )}
                {launchingCdp
                  ? tr(lang, "正在启动浏览器...", "Launching Browser...")
                  : tr(lang, "一键打开可接管浏览器", "Launch Attachable Browser")}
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
                className="w-64 rounded-lg border border-slate-200 bg-white px-3 py-1.5 font-mono text-xs text-slate-800 focus:border-amber-500 focus:outline-none"
              />
              <span className="text-[11px] text-slate-500">
                {tr(
                  lang,
                  "点击「一键打开可接管浏览器」会自动启用 9222 调试端口，也可手动输入已有端口。",
                  "One-click launch opens port 9222 automatically, or enter an existing CDP URL."
                )}
              </span>
            </div>
          )}

          {cdpFeedback && (
            <div
              className={`flex items-center gap-2 rounded-lg border px-3 py-2 text-xs ${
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
      <section hidden={pane!==2} className="rounded-2xl border border-slate-200/90 bg-white p-5 shadow-xs space-y-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-50 text-amber-600 ring-1 ring-amber-200/70">
              <Bot className="h-4.5 w-4.5" />
            </div>
            <div>
              <h2 className="text-sm font-bold text-slate-900">
                {tr(
                  lang,
                  "模型配置（可选）",
                  "Model settings (optional)"
                )}
              </h2>
              <p className="text-xs text-slate-500">
                {tr(
                  lang,
                  "开启蜂群后，各角色分别请求模型。可在任务报告查看响应、用时和用量。",
                  "Routine automation runs locally at 0 tokens. AI models are only called for visual self-healing or complex planning."
                )}
              </p>
            </div>
          </div>
          <span className="inline-flex flex-wrap items-center gap-1.5">
            {settingsPayload?.env_synced && (
              <span
                data-testid="env-synced-badge"
                className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-1 text-[11px] font-semibold text-emerald-700 ring-1 ring-emerald-200"
              >
                <CheckCircle2 className="h-3 w-3" />
                {tr(lang, "已自动同步 .env 配置", "Synced from .env")}
              </span>
            )}
            <span className="inline-flex items-center gap-1 rounded-full bg-slate-100 px-2.5 py-1 text-[11px] font-medium text-slate-600">
              <Sparkles className="h-3 w-3 text-amber-600" />
              {tr(lang, "OpenAI 兼容接口", "OpenAI-Compatible API")}
            </span>
          </span>
        </div>

        {/* One-Click Preset Pills */}
        <div>
          <div className="mb-2 text-xs font-medium text-slate-600">
            {settingsPayload?.model_locked ?
              tr(lang,"当前启动方式限定 DeepSeek 官方服务和 deepseek-flash，文本与视觉共用密钥。",
                "DeepSeek Flash mode uses one shared key for text and vision.") :
              tr(lang, "一键选择模型厂商预设（自动填充地址与推荐模型）", "One-Click Provider Presets")}
          </div>
          <div className="flex flex-wrap gap-2">
            {Object.entries(presets).filter(([key])=>!settingsPayload?.model_locked || key==="deepseek").map(([key, preset]) => {
              const active = form.llm_provider === key;
              return (
                <button
                  key={key}
                  type="button"
                  onClick={() => applyPreset(key, preset)}
                  className={`rounded-full border px-3.5 py-1.5 text-xs font-medium transition ${
                    active
                      ? "border-slate-900 bg-slate-900 text-white shadow-xs"
                      : "border-slate-200 bg-slate-50 text-slate-700 hover:border-amber-300 hover:bg-amber-50/60"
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
          <div className="rounded-xl border border-slate-200 bg-slate-50/50 p-4 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="text-xs font-bold text-slate-900">
                {tr(lang, "文本推理模型 (LLM)", "Text Reasoning Model (LLM)")}
              </div>
              {settingsPayload?.llm_key_configured ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 font-mono text-[10px] font-semibold text-emerald-700 ring-1 ring-emerald-200">
                  <CheckCircle2 className="h-3 w-3" />
                  {tr(lang, "已配置", "Saved")} {settingsPayload.llm_key_masked || "sk-****"}
                </span>
              ) : (
                <span className="rounded-full bg-slate-200/80 px-2 py-0.5 text-[10px] font-medium text-slate-600">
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
                readOnly={settingsPayload?.model_locked}
                value={form.llm_base_url}
                onChange={(e) => patchForm("llm_base_url", e.target.value)}
                placeholder="https://api.deepseek.com"
                className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 font-mono text-xs text-slate-800 focus:border-amber-500 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-[11px] font-medium text-slate-600">
                {tr(lang, "模型名称 (Model Name)", "Model Name")}
              </label>
              <input
                type="text"
                readOnly={settingsPayload?.model_locked}
                value={form.llm_model_name}
                onChange={(e) => patchForm("llm_model_name", e.target.value)}
                placeholder="deepseek-flash / qwen-plus"
                className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 font-mono text-xs text-slate-800 focus:border-amber-500 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-[11px] font-medium text-slate-600">
                {tr(lang, "API Key（加密保存于本机）", "API Key (Encrypted Locally)")}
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
                  className="w-full rounded-lg border border-slate-200 bg-white py-2 pr-9 pl-3 font-mono text-xs text-slate-800 focus:border-amber-500 focus:outline-none"
                />
                <button
                  type="button"
                  onClick={() => setShowLlmKey(!showLlmKey)}
                  className="absolute top-2 right-2.5 text-slate-400 hover:text-slate-600"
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
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-50"
              >
                {testingTarget === "llm" ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Zap className="h-3.5 w-3.5 text-amber-600" />
                )}
                {tr(lang, "测试文本模型", "Test Text Model")}
              </button>
            </div>

            {llmTestResult && (
              <div
                className={`rounded-lg border px-3 py-2 text-xs ${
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
                    {llmTestResult.missingKey ? tr(lang,"尚未填写共用密钥","Shared API key required") : llmTestResult.ok
                      ? tr(lang, "文本计算与格式验证成功", "LLM Answer OK")
                      : tr(lang, "文本计算与格式验证失败", "LLM Answer Failed")}
                  </span>
                  {llmTestResult.latency_ms > 0 && (
                    <span className="ml-auto font-mono text-[10px]">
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
          <div className="rounded-xl border border-slate-200 bg-slate-50/50 p-4 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="text-xs font-bold text-slate-900">
                {tr(lang, "视觉理解模型 (VLM)", "Vision Model (VLM)")}
              </div>
              {settingsPayload?.vlm_key_configured ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 font-mono text-[10px] font-semibold text-emerald-700 ring-1 ring-emerald-200">
                  <CheckCircle2 className="h-3 w-3" />
                  {tr(lang, "已配置", "Saved")} {settingsPayload.vlm_key_masked || "sk-****"}
                </span>
              ) : (
                <span className="rounded-full bg-slate-200/80 px-2 py-0.5 text-[10px] font-medium text-slate-600">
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
                readOnly={settingsPayload?.model_locked}
                value={form.vlm_base_url}
                onChange={(e) => patchForm("vlm_base_url", e.target.value)}
                placeholder="https://api.deepseek.com"
                className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 font-mono text-xs text-slate-800 focus:border-amber-500 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-[11px] font-medium text-slate-600">
                {tr(lang, "模型名称 (Model Name)", "Model Name")}
              </label>
              <input
                type="text"
                readOnly={settingsPayload?.model_locked}
                value={form.vlm_model_name}
                onChange={(e) => patchForm("vlm_model_name", e.target.value)}
                placeholder="deepseek-flash / qwen3-vl-plus"
                className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 font-mono text-xs text-slate-800 focus:border-amber-500 focus:outline-none"
              />
            </div>

            {settingsPayload?.model_locked ?
              <div className="space-y-2 rounded-xl border border-slate-200 bg-white p-3 text-xs text-slate-700">
                <p>{tr(lang, "图文共用上方的文本模型密钥。测试视觉模型只验证图片读数。",
                  "Vision uses the text model key. The vision test only checks image reading.")}</p>
                <label className="flex items-center gap-2 text-sm font-semibold text-slate-900">
                  <input type="checkbox" data-testid="sparse-layout-remote" aria-describedby="sparse-layout-info"
                    disabled={saving || reloading} checked={form.desktop_sparse_layout_remote === true}
                    onChange={e=>patchForm("desktop_sparse_layout_remote",e.target.checked)} />
                  {tr(lang,"自动视觉识别已选桌面窗口","Automatic vision for selected desktop windows")}
                </label>
                <p id="sparse-layout-info">{tr(lang,
                  "已选择或绑定的窗口中，Win32 交互控件不超过 6 个时，允许将本机重绘的无文字布局图和区域位置发送给 DeepSeek，可能产生费用。原始截图保存在本机。",
                  "For selected windows with at most 6 native controls, send a text-free layout diagram and region coordinates to DeepSeek. Fees may apply. Screenshots stay local.")}</p>
                <p role="status">{form.desktop_sparse_layout_remote ?
                  tr(lang,"已开启，下次识别自动检查是否需要补充分析。","On. The next scan will check whether vision is needed.") :
                  tr(lang,"已关闭，自动识别不会向远端发送布局图。","Off. Automatic scans will not send layout diagrams.")}</p>
              </div> :
            <div>
              <label className="block text-[11px] font-medium text-slate-600">
                {tr(lang, "API Key（留空则沿用文本模型密钥或已存密钥）", "API Key (Optional if same as LLM)")}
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
                  className="w-full rounded-lg border border-slate-200 bg-white py-2 pr-9 pl-3 font-mono text-xs text-slate-800 focus:border-amber-500 focus:outline-none"
                />
                <button
                  type="button"
                  onClick={() => setShowVlmKey(!showVlmKey)}
                  className="absolute top-2 right-2.5 text-slate-400 hover:text-slate-600"
                  aria-label="Toggle VLM API key visibility"
                >
                  {showVlmKey ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
                </button>
              </div>
            </div>}

            <div className="pt-1">
              <button
                type="button"
                disabled={testingTarget !== null}
                onClick={() => handleTestLlm("vlm")}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-50"
              >
                {testingTarget === "vlm" ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Zap className="h-3.5 w-3.5 text-sky-600" />
                )}
                {tr(lang, "测试视觉模型", "Test Vision Model")}
              </button>
            </div>

            {vlmTestResult && (
              <div
                className={`rounded-lg border px-3 py-2 text-xs ${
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
                    {vlmTestResult.missingKey ? tr(lang,"尚未填写共用密钥","Shared API key required") : vlmTestResult.ok
                      ? tr(lang, "图片读数验证成功", "Image Reading OK")
                      : tr(lang, "图片读数验证失败", "Image Reading Failed")}
                  </span>
                  {vlmTestResult.latency_ms > 0 && (
                    <span className="ml-auto font-mono text-[10px]">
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
      <section hidden={pane!==3} className="rounded-2xl border border-slate-200/90 bg-white p-5 shadow-xs space-y-5">
        <div className="flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-emerald-50 text-emerald-600 ring-1 ring-emerald-200/70">
            <ShieldCheck className="h-4.5 w-4.5" />
          </div>
          <div>
            <h2 className="text-sm font-bold text-slate-900">
              {tr(lang, "安全与审批", "Safety & approvals")}
            </h2>
            <p className="text-xs text-slate-500">
              {tr(
                lang,
                "金额达到 50,000 元必须审批。可设置更低的门槛，执行和审批由服务端裁决。",
                "Review the threshold. The service enforces execution and approval rules."
              )}
            </p>
          </div>
        </div>

        <div className="divide-y divide-slate-100 rounded-xl border border-slate-200">
          {/* High Amount Threshold */}
          <div className="flex flex-wrap items-center justify-between gap-4 p-4">
            <div className="max-w-lg">
              <div className="text-xs font-semibold text-slate-900">
                {tr(lang, "高风险金额人工确认阈值", "High-Risk Amount Confirmation Threshold")}
              </div>
              <p className="mt-0.5 text-xs text-slate-500">
                {tr(
                  lang,
                  "金额达到或超过门槛时，桌面单笔预检会提示提交审批。提交后可在审批中心核对并放行。",
                  "When a task amount reaches or exceeds this value, execution pauses for manual confirmation."
                )}
              </p>
            </div>
            <div className="flex items-center gap-2">
              <span className="text-xs font-medium text-slate-500">≥</span>
              <input
                type="number"
                min={0.01}
                max={50000}
                step={0.01}
                aria-label={tr(lang,"审批门槛","Approval threshold")} value={thresholdInput}
                onChange={(e) => {
                  setThresholdInput(e.target.value);
                  const n = Number(e.target.value);
                  if (Number.isFinite(n) && n > 0) {
                    patchForm("high_amount_threshold", n);
                  } else {
                    setDirty(true);
                  }
                }}
                className="w-36 rounded-xl border border-slate-200 bg-white px-3 py-2 text-right font-mono text-xs font-semibold text-slate-900 focus:border-amber-500 focus:outline-none"
              />
            </div>
          </div>

        </div></section>
        <section hidden={pane!==4}>
          <h2>{tr(lang,"开发者与诊断","Developer & diagnostics")}</h2>
          <div className="divide-y divide-slate-100">
          <div className="flex flex-wrap items-center justify-between gap-4 p-4">
            <div className="max-w-lg">
              <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-900">
                <Code2 className="h-3.5 w-3.5 text-slate-500" />
                {tr(lang, "开发者高级视图", "Developer Advanced View")}
              </div>
              <p className="mt-0.5 text-xs text-slate-500">
                {tr(
                  lang,
                  "默认关闭以保持清爽易懂；开启后将在应用卡片、操作台和接入向导中显示 CSS 选择器、窗口正则、Profile ID 与 MCP Schema。",
                  "Off by default for a clean plain-language UI. Turn on to inspect CSS selectors, window regexes, Profile IDs, and MCP schemas."
                )}
              </p>
            </div>
            <button
              type="button"
              role="switch"
              data-testid="developer-mode-toggle" aria-label={tr(lang,"开发者视图","Developer view")}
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
                  "一键打包当前浏览器状态、系统环境与最近错误摘要用于排查问题，自动脱敏所有 API Key 与密码。",
                  "Export browser status, runtime environment, and sanitized logs for troubleshooting (all secrets redacted)."
                )}
              </p>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={exportingDiag}
                onClick={() => handleExportDiagnostics("copy")}
                className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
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
                className="inline-flex items-center gap-1.5 rounded-xl border border-slate-300 bg-slate-50 px-3.5 py-2 text-xs font-semibold text-slate-800 hover:bg-slate-100 disabled:opacity-50"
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
          <div className="rounded-xl border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-xs text-slate-700">
            {diagMessage}
          </div>
        )}
      </section>
       </fieldset></div></div>
    </div>
  );
};
