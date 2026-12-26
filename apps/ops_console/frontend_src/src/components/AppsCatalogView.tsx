import React, { useState } from "react";
import {
  Check,
  Copy,
  Globe,
  KeyRound,
  Monitor,
  Play,
  Plus,
  ShieldCheck,
  Sparkles,
  Trash2,
} from "lucide-react";
import { api } from "../lib/api";
import { ControlBindingLauncher } from "./ControlBindingView";
import { tr } from "../lib/i18n";
import type { AppKind, DesktopAppProfile, Lang, TargetSystemProfile } from "../types";

interface AppsCatalogViewProps {
  allowNoCode?: boolean;
  catalogState: "loading" | "ready" | "error";
  onRetry: () => void;
  lang: Lang;
  developerMode?: boolean;
  webProfiles: TargetSystemProfile[];
  desktopProfiles: DesktopAppProfile[];
  desktopSupported: boolean;
  auditValid: boolean;
  auditCount: number;
  totalToolsCount: number;
  gatewayToolsCount: number;
  onOpenOnboarding: (kind: AppKind) => void;
  onSelectApp: (kind: AppKind, profileId: string) => void;
  onOpenTutorial: () => void;
  onRefresh: () => Promise<void>;
}

export const AppsCatalogView: React.FC<AppsCatalogViewProps> = ({
  allowNoCode = false,
  lang,
  developerMode = false,
  catalogState, onRetry,
  webProfiles,
  desktopProfiles,
  desktopSupported,
  auditValid,
  auditCount,
  totalToolsCount,
  gatewayToolsCount,
  onOpenOnboarding,
  onSelectApp,
  onOpenTutorial,
  onRefresh,
}) => {
  const [copiedId, setCopiedId] = useState("");
  const [credModalProfile, setCredModalProfile] = useState<TargetSystemProfile | null>(null);
  const [credUsername, setCredUsername] = useState("");
  const [credPassword, setCredPassword] = useState("");
  const [credSaving, setCredSaving] = useState(false);
  const [credMsg, setCredMsg] = useState("");
  const [busyDelete, setBusyDelete] = useState("");
  const [errorBanner, setErrorBanner] = useState("");

  const customWeb = webProfiles.filter((p) => !p.is_builtin_demo);
  const builtinWeb = webProfiles.filter(
    (p) => p.is_builtin_demo && p.profile_id !== "internal-expense-ticket"
  );

  const copyTool = async (text: string) => {
    try {await navigator.clipboard.writeText(text)} catch {setErrorBanner(tr(lang,"复制失败，请手动复制。","Copy failed. Copy manually."));return}
    setCopiedId(text);
    setTimeout(() => setCopiedId(""), 1400);
  };

  const handleDeleteWeb = async (profileId: string) => {
    if(!window.confirm(tr(lang,"确认移除此应用配置？不会解除未决任务。","Remove this profile? Unresolved tasks remain protected.")+"\n"+profileId))return;
    setBusyDelete(profileId);
    setErrorBanner("");
    try {
      await api.deleteWebProfile(profileId);
      await onRefresh();
    } catch (e) {
      setErrorBanner(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyDelete("");
    }
  };

  const handleDeleteDesktop = async (profileId: string) => {
    if(!window.confirm(tr(lang,"确认移除此应用配置？不会解除未决任务。","Remove this profile? Unresolved tasks remain protected.")+"\n"+profileId))return;
    setBusyDelete(profileId);
    setErrorBanner("");
    try {
      await api.deleteDesktopProfile(profileId);
      await onRefresh();
    } catch (e) {
      setErrorBanner(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyDelete("");
    }
  };

  const openCredModal = (p: TargetSystemProfile) => {
    setCredModalProfile(p);
    setCredUsername(p.login_username || "");
    setCredPassword("");
    setCredMsg("");
  };

  const submitCredentials = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!credModalProfile || !credPassword.trim()) return;
    setCredSaving(true);
    setCredMsg("");
    try {
      const res = await api.storeWebCredentials(
        credModalProfile.profile_id,
        credUsername.trim(),
        credPassword
      );
      setCredMsg(
        tr(
          lang,
          `已安全加密存入 Vault：${res.vault_ref}`,
          `Encrypted into Vault: ${res.vault_ref}`
        )
      );
      setCredPassword("");
      await onRefresh();
    } catch (err) {
      setCredMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setCredSaving(false);
    }
  };

  const renderWebCard = (p: TargetSystemProfile) => {
    const toolName = `${p.profile_id.replace(/-/g, "_")}.submit_entry`;
    const fieldsCount =
      p.custom_fields && p.custom_fields.length > 0
        ? p.custom_fields.length
        : Object.keys(p.field_selectors || {}).length;
    return (
      <div
        key={p.profile_id}
        className="group flex flex-col justify-between rounded-xl border border-slate-200/90 bg-white p-5 shadow-xs transition hover:border-amber-300 hover:shadow-md"
      >
        <div>
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-sky-50 text-sky-600 ring-1 ring-sky-200/70">
                <Globe className="h-4.5 w-4.5" />
              </div>
              <div className="min-w-0">
                <h3 className="truncate text-sm font-semibold text-slate-900">
                  {p.display_name}
                </h3>
                <p className="truncate font-mono text-xs text-slate-500">
                  {p.base_url ? `${p.base_url}${p.entry_path}` : p.entry_path}
                </p>
              </div>
            </div>
            {p.is_builtin_demo ? (
              <span className="shrink-0 rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-600">
                {tr(lang, "内置模板", "Built-in")}
              </span>
            ) : (
              <span className="shrink-0 rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700 ring-1 ring-emerald-200/70">
                {tr(lang, "自定义接入", "Custom")}
              </span>
            )}
          </div>

          <div className="mt-4 flex flex-wrap items-center gap-2 text-xs text-slate-600">
            {developerMode && (
              <button
                type="button"
                onClick={() => copyTool(toolName)}
                className="inline-flex items-center gap-1 rounded-md bg-slate-50 px-2 py-1 font-mono text-[11px] text-slate-700 ring-1 ring-slate-200 hover:bg-slate-100"
                title={tr(lang, "复制 MCP 工具名", "Copy MCP tool name")}
              >
                <span>{toolName}</span>
                {copiedId === toolName ? (
                  <Check className="h-3 w-3 text-emerald-600" />
                ) : (
                  <Copy className="h-3 w-3 text-slate-400" />
                )}
              </button>
            )}
            <span className="rounded-md bg-slate-50 px-2 py-1 text-[11px] text-slate-600">
              {fieldsCount ? fieldsCount+" "+tr(lang,"个字段","fields") : tr(lang,"字段数未提供","Field count unavailable")}
            </span>
            {developerMode ? (
              <span className="rounded-md bg-slate-50 px-2 py-1 text-[11px] text-slate-600">
                {tr(lang, "对账:", "Recon:")} {p.reconcile_mode || "ui_table"}
              </span>
            ) : (
              p.reconcile_mode && p.reconcile_mode !== "none" && (
                <span className="rounded-md bg-sky-50 px-2 py-1 text-[11px] text-sky-700">
                  {tr(lang, "已配置核验", "Verification configured")}
                </span>
              )
            )}
            {p.login_path && (
              <span
                className={`rounded-md px-2 py-1 text-[11px] font-medium ${
                  p.credential_configured
                    ? "bg-emerald-50 text-emerald-700"
                    : "bg-amber-50 text-amber-700"
                }`}
              >
                {p.credential_configured
                  ? developerMode
                    ? tr(lang, "Vault 凭据已托管", "Vault Ready")
                    : tr(lang, "已保存登录账号", "Login Saved")
                  : developerMode
                  ? tr(lang, "待配置登录凭据", "Needs Credentials")
                  : tr(lang, "需配置登录账号", "Needs Login")}
              </span>
            )}
          </div>
        </div>

        <div className="mt-5 flex items-center justify-between gap-2 border-t border-slate-100 pt-3.5">
          <button
            type="button"
            onClick={() => onSelectApp("web", p.profile_id)}
            className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-slate-800"
          >
            <Play className="h-3.5 w-3.5" />
            {developerMode
              ? tr(lang, "进入工作台", "Open Workspace")
              : tr(lang, "打开操作台", "Open")}
          </button>
          <div className="flex items-center gap-1">
            {p.login_path && (
              <button
                type="button"
                onClick={() => openCredModal(p)}
                className="inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-xs text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                title={tr(lang, "配置加密登录凭据", "Manage login credentials")}
              >
                <KeyRound className="h-3.5 w-3.5" />
                {developerMode ? tr(lang, "凭据", "Vault") : tr(lang, "账号", "Login")}
              </button>
            )}
            {!p.is_builtin_demo && (
              <button
                type="button"
                disabled={busyDelete === p.profile_id}
                onClick={() => handleDeleteWeb(p.profile_id)}
                className="inline-flex items-center rounded-lg p-1.5 text-slate-400 hover:bg-rose-50 hover:text-rose-600 disabled:opacity-50"
                title={tr(lang, "删除此接入", "Remove app")}
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
        </div>
      </div>
    );
  };

  const renderDesktopCard = (p: DesktopAppProfile) => {
    const toolName = `desktop.${p.profile_id.replace(/-/g, "_")}.auto_run`;
    const isBuiltin =
      p.profile_id === "legacy-desktop-engineering" || p.profile_id === "systemview-5-0";
    const menuCount = Object.keys(p.menu_commands || {}).length;
    return (
      <div
        key={p.profile_id}
        className="group flex flex-col justify-between rounded-xl border border-slate-200/90 bg-white p-5 shadow-xs transition hover:border-amber-300 hover:shadow-md"
      >
        <div>
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-amber-50 text-amber-600 ring-1 ring-amber-200/70">
                <Monitor className="h-4.5 w-4.5" />
              </div>
              <div className="min-w-0">
                <h3 className="truncate text-sm font-semibold text-slate-900">
                  {p.display_name}
                </h3>
                {developerMode ? (
                  <p className="truncate font-mono text-xs text-slate-500">
                    {p.window_title_regex}
                  </p>
                ) : (
                  <p className="truncate text-xs text-slate-500">
                    {p.executable_name || tr(lang, "本机 Windows 软件", "Local Windows App")}
                  </p>
                )}
              </div>
            </div>
            <span className="shrink-0 rounded-full bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-700 ring-1 ring-amber-200/70">
              {developerMode ? "Win32" : tr(lang, "桌面软件", "Desktop")}
            </span>
          </div>

          <div className="mt-4 flex flex-wrap items-center gap-2 text-xs text-slate-600">
            {developerMode && (
              <button
                type="button"
                onClick={() => copyTool(toolName)}
                className="inline-flex items-center gap-1 rounded-md bg-slate-50 px-2 py-1 font-mono text-[11px] text-slate-700 ring-1 ring-slate-200 hover:bg-slate-100"
              >
                <span>{toolName}</span>
                {copiedId === toolName ? (
                  <Check className="h-3 w-3 text-emerald-600" />
                ) : (
                  <Copy className="h-3 w-3 text-slate-400" />
                )}
              </button>
            )}
            <span className="rounded-md bg-slate-50 px-2 py-1 text-[11px] text-slate-600">
              {p.controls.length} {tr(lang, "控件", "controls")}
            </span>
            <span className="rounded-md bg-slate-50 px-2 py-1 text-[11px] text-slate-600">
              {menuCount} {tr(lang, "菜单项", "menus")}
            </span>
          </div>
          {developerMode && p.notes && (
            <p className="mt-2.5 line-clamp-2 text-xs text-slate-500">{p.notes}</p>
          )}
        </div>

        <div className="mt-5 flex items-center justify-between gap-2 border-t border-slate-100 pt-3.5">
          <ControlBindingLauncher lang={lang} profile={p}/>
          <button
            type="button"
            onClick={() => onSelectApp("desktop", p.profile_id)}
            className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-slate-800"
          >
            <Play className="h-3.5 w-3.5" />
            {tr(lang, "操控此软件", "Control App")}
          </button>
          {!isBuiltin && (
            <button
              type="button"
              disabled={busyDelete === p.profile_id}
              onClick={() => handleDeleteDesktop(p.profile_id)}
              className="inline-flex items-center rounded-lg p-1.5 text-slate-400 hover:bg-rose-50 hover:text-rose-600 disabled:opacity-50"
              title={tr(lang, "删除桌面配置", "Delete profile")}
            >
              <Trash2 className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
      </div>
    );
  };

  if (catalogState !== "ready") return (
    <section role="status" className="mx-auto mt-12 max-w-lg rounded-2xl border border-slate-200 bg-white p-8 text-center text-sm text-slate-700">
      {catalogState === "loading" ? tr(lang, "正在加载应用目录…", "Loading apps…") : (
        <><p>{tr(lang, "应用目录加载失败，请检查本机服务。", "Could not load apps. Check the local service.")}</p>
          <button onClick={onRetry} className="mt-4 rounded-lg bg-slate-900 px-4 py-2 text-white">{tr(lang, "重试", "Retry")}</button></>
      )}
    </section>
  );

  return (
    <div className="of-catalog of-sub">
      <div className="of-listhead"><h1>{tr(lang,"应用目录","Applications")}</h1>
        <div className="of-actions"><button onClick={onOpenTutorial}>{tr(lang,"使用教程","Tutorials")}</button>
        {allowNoCode && <a className="of-link border border-slate-300 text-blue-700" data-testid="nc-entry" href="#nocode">
          {tr(lang,"免代码接入","No-code setup")}</a>}
        <ControlBindingLauncher lang={lang}/>
        <button onClick={()=>onOpenOnboarding("desktop")}><Monitor size={16}/>{tr(lang,"扫描桌面窗口","Scan Desktop Window")}</button>
        <button className="of-primary" onClick={()=>onOpenOnboarding("web")}><Plus size={16}/>{tr(lang,"添加网页应用","Add Web App")}</button></div>
      </div>
      {errorBanner&&<p role="alert" className="of-note">{errorBanner}</p>}
      <div className="of-catalog-meta">
       {tr(lang,"网页应用","Web apps")} {customWeb.length}　·　{tr(lang,"桌面配置","Desktop profiles")} {desktopProfiles.length}　·　{tr(lang,"内置模板","Built-in")} {builtinWeb.length}
       {developerMode&&<>　·　MCP {tr(lang,"定义","schemas")} {totalToolsCount}　·　{tr(lang,"网关工具","Gateway tools")} {gatewayToolsCount}</>}
      </div>
      <section><h2>{tr(lang,"网页应用","Web applications")}</h2>
       {!customWeb.length&&<p>{tr(lang,"还没有网页应用。添加授权的测试表单后，在这里管理字段和登录账号。","No web apps. Add an authorized test form to manage fields and credentials.")}</p>}
       {customWeb.map(renderWebCard)}
      </section>
      <section><h2>{tr(lang,"桌面软件","Desktop software")}</h2>
       <p>{!desktopSupported?tr(lang,"当前环境不支持 Windows 桌面自动化。","Windows automation is not available."):tr(lang,"已登记配置不代表当前窗口可用。执行前核对目标窗口。","Saved profiles do not confirm window availability. Verify the target first.")}</p>
       {desktopProfiles.map(renderDesktopCard)}
      </section>
      <section><h2>{tr(lang,"内置应用","Built-in applications")}</h2>
       <p>{tr(lang,"本机练习请使用报销门户。外部系统需要单独的环境和授权。","Use the local expense portal to practice. External targets require separate authorization.")}</p>
       {builtinWeb.map(renderWebCard)}
      </section>
      {/* Vault Credential Modal */}
      {credModalProfile && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/40 p-4 backdrop-blur-xs"
          onClick={(e) => {
            if (e.target === e.currentTarget) setCredModalProfile(null);
          }}
        >
          <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-6 shadow-xl">
            <div className="flex items-center gap-2 text-slate-900">
              <KeyRound className="h-5 w-5 text-amber-600" />
              <h3 className="text-base font-semibold">
                {tr(lang, "托管加密登录凭据（Fernet Vault）", "Store Encrypted Vault Credentials")}
              </h3>
            </div>
            <p className="mt-1.5 text-xs text-slate-500">
              {tr(
                lang,
                `目标系统：${credModalProfile.display_name}。密码仅经 PBKDF2+Fernet 加密落盘，绝不进入 LLM Prompt 或回传前端。`,
                `Target: ${credModalProfile.display_name}. Password is encrypted at rest with Fernet and never exposed to LLMs or responses.`
              )}
            </p>
            <form onSubmit={submitCredentials} className="mt-4 space-y-3">
              <div>
                <label className="block text-xs font-medium text-slate-700">
                  {tr(lang, "登录用户名", "Username")}
                </label>
                <input
                  type="text"
                  value={credUsername}
                  onChange={(e) => setCredUsername(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-sm focus:border-amber-500 focus:outline-none"
                  placeholder="admin / operator"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700">
                  {tr(lang, "登录密码（密文托管）", "Password (Encrypted)")}
                </label>
                <input
                  type="password"
                  required
                  value={credPassword}
                  onChange={(e) => setCredPassword(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-sm focus:border-amber-500 focus:outline-none"
                  placeholder="••••••••"
                />
              </div>
              {credMsg && (
                <div className="rounded-lg bg-slate-50 px-3 py-2 font-mono text-xs text-slate-700">
                  {credMsg}
                </div>
              )}
              <div className="flex justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={() => setCredModalProfile(null)}
                  className="rounded-lg border border-slate-200 px-3.5 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
                >
                  {tr(lang, "关闭", "Close")}
                </button>
                <button
                  type="submit"
                  disabled={credSaving}
                  className="rounded-lg bg-slate-900 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                >
                  {credSaving
                    ? tr(lang, "加密保存中...", "Encrypting...")
                    : tr(lang, "加密保存至 Vault", "Encrypt & Save")}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
};
