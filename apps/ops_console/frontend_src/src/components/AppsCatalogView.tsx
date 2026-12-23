import React, { useState } from "react";
import {
  Check,
  Copy,
  Globe,
  KeyRound,
  Monitor,
  Play,
  Plus,
  Trash2,
} from "lucide-react";
import { api } from "../lib/api";
import { tr } from "../lib/i18n";
import type { AppKind, DesktopAppProfile, Lang, TargetSystemProfile } from "../types";

interface AppsCatalogViewProps {
  lang: Lang;
  developerMode?: boolean;
  webProfiles: TargetSystemProfile[];
  desktopProfiles: DesktopAppProfile[];
  desktopSupported: boolean;
  auditValid: boolean;
  auditCount: number;
  totalToolsCount: number;
  onOpenOnboarding: (kind: AppKind) => void;
  onSelectApp: (kind: AppKind, profileId: string) => void;
  onOpenTutorial: () => void;
  onRefresh: () => Promise<void>;
}

export const AppsCatalogView: React.FC<AppsCatalogViewProps> = ({
  lang,
  developerMode = false,
  webProfiles,
  desktopProfiles,
  desktopSupported,
  auditValid,
  auditCount,
  totalToolsCount,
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

  const copyTool = (text: string) => {
    navigator.clipboard?.writeText(text).catch(() => {});
    setCopiedId(text);
    setTimeout(() => setCopiedId(""), 1400);
  };

  const handleDeleteWeb = async (profileId: string) => {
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
          `已加密存入本地凭据库：${res.vault_ref}`,
          `Saved to encrypted vault: ${res.vault_ref}`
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
        : Object.keys(p.field_selectors || {}).length || 4;
    const metaParts: string[] = [
      `${fieldsCount} ${developerMode ? tr(lang, "个字段", "fields") : tr(lang, "项表单", "fields")}`,
    ];
    if (developerMode) {
      metaParts.push(`${tr(lang, "对账", "recon")} ${p.reconcile_mode || "ui_table"}`);
    } else if (p.reconcile_mode && p.reconcile_mode !== "none") {
      metaParts.push(tr(lang, "提交后核验", "Auto-verify"));
    }
    if (p.login_path) {
      metaParts.push(
        p.credential_configured
          ? tr(lang, "凭据已保存", "Login saved")
          : tr(lang, "需配置登录", "Login required")
      );
    }

    return (
      <div
        key={p.profile_id}
        className="flex flex-col justify-between rounded-lg border border-slate-200 bg-white p-4 transition hover:border-slate-300"
      >
        <div>
          <div className="flex items-start justify-between gap-2.5">
            <div className="flex min-w-0 items-center gap-2.5">
              <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-slate-100 text-slate-600">
                <Globe className="h-4 w-4" />
              </div>
              <div className="min-w-0">
                <h3 className="truncate text-[13px] font-semibold text-slate-900">
                  {p.display_name}
                </h3>
                <p className="truncate font-mono text-[11px] text-slate-500">
                  {p.base_url ? `${p.base_url}${p.entry_path}` : p.entry_path}
                </p>
              </div>
            </div>
            <span className="shrink-0 rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
              {p.is_builtin_demo ? tr(lang, "示例", "Demo") : tr(lang, "网页", "Web")}
            </span>
          </div>

          <div className="mt-3 text-xs tabular-nums text-slate-500">
            {metaParts.join(" · ")}
          </div>

          {developerMode && (
            <button
              type="button"
              onClick={() => copyTool(toolName)}
              className="mt-2 inline-flex max-w-full items-center gap-1 rounded border border-slate-200 bg-slate-50 px-1.5 py-0.5 font-mono text-[11px] text-slate-600 hover:bg-slate-100"
              title={tr(lang, "复制 MCP 工具名", "Copy MCP tool name")}
            >
              <span className="truncate">{toolName}</span>
              {copiedId === toolName ? (
                <Check className="h-3 w-3 shrink-0 text-emerald-600" />
              ) : (
                <Copy className="h-3 w-3 shrink-0 text-slate-400" />
              )}
            </button>
          )}
        </div>

        <div className="mt-4 flex items-center justify-between gap-2 border-t border-slate-100 pt-3">
          <button
            type="button"
            onClick={() => onSelectApp("web", p.profile_id)}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs font-medium text-slate-800 transition hover:border-slate-900 hover:bg-slate-900 hover:text-white"
          >
            <Play className="h-3 w-3" />
            {tr(lang, "打开", "Open")}
          </button>
          <div className="flex items-center gap-1">
            {p.login_path && (
              <button
                type="button"
                onClick={() => openCredModal(p)}
                className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-slate-500 hover:bg-slate-100 hover:text-slate-900"
                title={tr(lang, "管理登录凭据", "Manage login credentials")}
              >
                <KeyRound className="h-3.5 w-3.5" />
                {tr(lang, "账号", "Login")}
              </button>
            )}
            {!p.is_builtin_demo && (
              <button
                type="button"
                disabled={busyDelete === p.profile_id}
                onClick={() => handleDeleteWeb(p.profile_id)}
                className="inline-flex items-center rounded-md p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-600 disabled:opacity-50"
                title={tr(lang, "删除", "Remove")}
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
        className="flex flex-col justify-between rounded-lg border border-slate-200 bg-white p-4 transition hover:border-slate-300"
      >
        <div>
          <div className="flex items-start justify-between gap-2.5">
            <div className="flex min-w-0 items-center gap-2.5">
              <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-slate-100 text-slate-600">
                <Monitor className="h-4 w-4" />
              </div>
              <div className="min-w-0">
                <h3 className="truncate text-[13px] font-semibold text-slate-900">
                  {p.display_name}
                </h3>
                <p className="truncate font-mono text-[11px] text-slate-500">
                  {developerMode
                    ? p.window_title_regex
                    : p.executable_name || tr(lang, "Windows 窗口", "Windows App")}
                </p>
              </div>
            </div>
            <span className="shrink-0 rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
              {developerMode ? "Win32" : tr(lang, "桌面", "Desktop")}
            </span>
          </div>

          <div className="mt-3 text-xs tabular-nums text-slate-500">
            {p.controls.length} {tr(lang, "个控件", "controls")} · {menuCount}{" "}
            {tr(lang, "项菜单", "menus")}
          </div>

          {developerMode && (
            <button
              type="button"
              onClick={() => copyTool(toolName)}
              className="mt-2 inline-flex max-w-full items-center gap-1 rounded border border-slate-200 bg-slate-50 px-1.5 py-0.5 font-mono text-[11px] text-slate-600 hover:bg-slate-100"
            >
              <span className="truncate">{toolName}</span>
              {copiedId === toolName ? (
                <Check className="h-3 w-3 shrink-0 text-emerald-600" />
              ) : (
                <Copy className="h-3 w-3 shrink-0 text-slate-400" />
              )}
            </button>
          )}
          {p.notes && (
            <p className="mt-2 line-clamp-2 text-[11px] leading-relaxed text-slate-400">{p.notes}</p>
          )}
        </div>

        <div className="mt-4 flex items-center justify-between gap-2 border-t border-slate-100 pt-3">
          <button
            type="button"
            onClick={() => onSelectApp("desktop", p.profile_id)}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs font-medium text-slate-800 transition hover:border-slate-900 hover:bg-slate-900 hover:text-white"
          >
            <Play className="h-3 w-3" />
            {tr(lang, "打开", "Open")}
          </button>
          {!isBuiltin && (
            <button
              type="button"
              disabled={busyDelete === p.profile_id}
              onClick={() => handleDeleteDesktop(p.profile_id)}
              className="inline-flex items-center rounded-md p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-600 disabled:opacity-50"
              title={tr(lang, "删除", "Delete")}
            >
              <Trash2 className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
      </div>
    );
  };

  return (
    <div className="mx-auto max-w-6xl space-y-6 pb-10">
      {/* Compact Desktop Directory Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-200/80 pb-4">
        <div>
          <h1 className="text-base font-semibold tracking-tight text-slate-900">
            {tr(lang, "应用列表", "Applications")}
          </h1>
          <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs tabular-nums text-slate-500">
            <span>
              {tr(lang, "网页", "Web")} <strong className="font-medium text-slate-800">{customWeb.length}</strong>
            </span>
            <span className="text-slate-300">·</span>
            <span>
              {tr(lang, "桌面", "Desktop")} <strong className="font-medium text-slate-800">{desktopProfiles.length}</strong>
              {!desktopSupported ? " (Non-Win32)" : ""}
            </span>
            <span className="text-slate-300">·</span>
            <span>
              {developerMode ? "MCP" : tr(lang, "工具", "Tools")}{" "}
              <strong className="font-medium text-slate-800">{totalToolsCount}</strong>
            </span>
            <span className="text-slate-300">·</span>
            <span className="inline-flex items-center gap-1.5">
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  auditValid ? "bg-emerald-500" : "bg-rose-500"
                }`}
              />
              {auditValid
                ? tr(lang, `审计链正常 (${auditCount})`, `Audit OK (${auditCount})`)
                : tr(lang, "审计链异常", "Audit Alert")}
            </span>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => onOpenOnboarding("web")}
            className="inline-flex h-8 items-center gap-1.5 rounded-md bg-slate-900 px-3 text-xs font-medium text-white transition hover:bg-slate-800"
          >
            <Plus className="h-3.5 w-3.5" />
            {tr(lang, "添加网页", "Add Web App")}
          </button>
          <button
            type="button"
            onClick={() => onOpenOnboarding("desktop")}
            className="inline-flex h-8 items-center gap-1.5 rounded-md border border-slate-200 bg-white px-3 text-xs font-medium text-slate-700 transition hover:bg-slate-50"
          >
            <Monitor className="h-3.5 w-3.5 text-slate-500" />
            {tr(lang, "添加桌面软件", "Add Desktop App")}
          </button>
        </div>
      </div>

      {errorBanner && (
        <div className="rounded-md border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700">
          {errorBanner}
        </div>
      )}

      {/* Custom Web Applications Section */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
            {tr(lang, "网页应用", "Web Applications")}
          </h2>
          <button
            type="button"
            onClick={() => onOpenOnboarding("web")}
            className="text-xs font-medium text-slate-500 hover:text-slate-900"
          >
            {tr(lang, "+ 添加", "+ Add")}
          </button>
        </div>

        {customWeb.length === 0 ? (
          <div className="flex flex-col items-center justify-center rounded-lg border border-dashed border-slate-300 bg-white px-6 py-10 text-center">
            <Globe className="h-6 w-6 text-slate-300" />
            <p className="mt-2.5 text-xs font-medium text-slate-700">
              {tr(lang, "还没有添加网页应用", "No web applications yet")}
            </p>
            <p className="mt-1 max-w-sm text-xs text-slate-500">
              {tr(
                lang,
                "填入表单地址即可自动识别输入框与按钮，执行后逐项回读核对。",
                "Paste a form URL to inspect fields and buttons automatically with readback checks."
              )}
            </p>
            <button
              type="button"
              onClick={() => onOpenOnboarding("web")}
              className="mt-3.5 inline-flex items-center gap-1 rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
            >
              <Plus className="h-3.5 w-3.5" />
              {tr(lang, "添加第一个网页", "Add First Web App")}
            </button>
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2 lg:grid-cols-3">
            {customWeb.map(renderWebCard)}
          </div>
        )}
      </section>

      {/* Windows Desktop Applications Section */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
            {tr(lang, "桌面软件", "Desktop Applications")}
          </h2>
          <button
            type="button"
            onClick={() => onOpenOnboarding("desktop")}
            className="text-xs font-medium text-slate-500 hover:text-slate-900"
          >
            {tr(lang, "+ 扫描窗口", "+ Scan Window")}
          </button>
        </div>
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 lg:grid-cols-3">
          {desktopProfiles.map(renderDesktopCard)}
        </div>
      </section>

      {/* Built-in Demo Sandboxes */}
      <section className="space-y-3 border-t border-slate-200/80 pt-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
              {tr(lang, "内置示例靶场", "Built-in Sandboxes")}
            </h3>
            <p className="mt-0.5 text-xs text-slate-500">
              {tr(
                lang,
                "用于测试自愈、审批拦截与异常回滚。",
                "Pre-configured targets for testing self-healing, approvals, and rollbacks."
              )}
            </p>
          </div>
          <button
            type="button"
            onClick={onOpenTutorial}
            className="rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            {tr(lang, "打开演练教程", "Open Tutorial")}
          </button>
        </div>
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          {builtinWeb.map(renderWebCard)}
        </div>
      </section>

      {/* Vault Credential Modal */}
      {credModalProfile && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/40 p-4 backdrop-blur-xs"
          onClick={(e) => {
            if (e.target === e.currentTarget) setCredModalProfile(null);
          }}
        >
          <div className="w-full max-w-md rounded-lg border border-slate-200 bg-white p-5 shadow-xl">
            <div className="flex items-center gap-2 text-slate-900">
              <KeyRound className="h-4 w-4 text-slate-600" />
              <h3 className="text-sm font-semibold">
                {tr(lang, "登录凭据（本地加密）", "Login Credentials (Encrypted)")}
              </h3>
            </div>
            <p className="mt-1.5 text-xs text-slate-500">
              {tr(
                lang,
                `${credModalProfile.display_name}：密码经 Fernet 加密保存于本机，不写入日志或发送给模型。`,
                `${credModalProfile.display_name}: Password is encrypted locally with Fernet and never logged or sent to models.`
              )}
            </p>
            <form onSubmit={submitCredentials} className="mt-4 space-y-3">
              <div>
                <label className="block text-xs font-medium text-slate-700">
                  {tr(lang, "用户名", "Username")}
                </label>
                <input
                  type="text"
                  value={credUsername}
                  onChange={(e) => setCredUsername(e.target.value)}
                  className="mt-1 w-full rounded-md border border-slate-200 px-3 py-1.5 text-xs focus:border-slate-500 focus:outline-none"
                  placeholder="admin / operator"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700">
                  {tr(lang, "密码", "Password")}
                </label>
                <input
                  type="password"
                  required
                  value={credPassword}
                  onChange={(e) => setCredPassword(e.target.value)}
                  className="mt-1 w-full rounded-md border border-slate-200 px-3 py-1.5 text-xs focus:border-slate-500 focus:outline-none"
                  placeholder="••••••••"
                />
              </div>
              {credMsg && (
                <div className="rounded-md bg-slate-50 px-3 py-2 font-mono text-[11px] text-slate-700">
                  {credMsg}
                </div>
              )}
              <div className="flex justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={() => setCredModalProfile(null)}
                  className="rounded-md border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                >
                  {tr(lang, "关闭", "Close")}
                </button>
                <button
                  type="submit"
                  disabled={credSaving}
                  className="rounded-md bg-slate-900 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                >
                  {credSaving
                    ? tr(lang, "保存中...", "Saving...")
                    : tr(lang, "加密保存", "Save")}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
};
