import React from "react";
import { ROLE_LABELS, tr } from "../lib/i18n";
import { discoveryTarget, exactTitle } from "../lib/desktop";
import type { AppKind, DesktopAppProfile, DesktopWindowInfo, FeedItem, Lang, OverviewData, TargetSystemProfile } from "../types";

export function desktopRescanRequest(profile: DesktopAppProfile | null, selected?: DesktopWindowInfo) {
  if (!profile?.profile_id?.trim() || !profile.executable_name?.trim() || !profile.window_title_regex?.trim()) return null;
  if (selected && (!selected.window_pin || !selected.title.trim() ||
      selected.process_name.toLowerCase() !== profile.executable_name.toLowerCase())) return null;
  return {
    profile_id: profile.profile_id,
    ...discoveryTarget(selected ? exactTitle(selected.title) : profile.window_title_regex, profile.executable_name, selected),
    save_profile: true,
    capture_preview: true,
  };
}

export function TargetDetails({ lang, web, desktop, amountKey, developerMode }: {
  lang: Lang;
  web: TargetSystemProfile | null;
  desktop: DesktopAppProfile | null;
  amountKey?: string;
  developerMode: boolean;
}) {
  const defaults = Object.keys(web?.native_post_defaults ?? {}).sort();
  const fact = (name:string, value:React.ReactNode) =>
    <div><dt>{name}</dt><dd>{value === "" || value == null ? "—" : value}</dd></div>;
  const verification = {
    none: tr(lang, "仅回读字段", "Field readback only"),
    ui_table: tr(lang, "核对页面台账", "Ledger table"),
    receipt_text: tr(lang, "核对回执文本", "Receipt text"),
  };
  if (!web && !desktop) return <p>{tr(lang, "请先选择应用。", "Select an app first.")}</p>;
  return <>
    <h2>{tr(lang, "目标信息", "Target details")}</h2>
    <dl className="ws-facts">
      {fact(tr(lang, "应用", "Application"), web?.display_name || desktop?.display_name)}
      {developerMode && fact(tr(lang, "配置编号", "Profile ID"), web?.profile_id || desktop?.profile_id)}
      {web && <>
        {fact(tr(lang, "打开地址", "Entry URL"), web.base_url && web.base_url + (web.entry_path || ""))}
        {fact(tr(lang, "提交路径", "Submission paths"), web.write_endpoint_paths?.join(" · "))}
        {fact(tr(lang, "提交后核验", "Verification"), verification[web.reconcile_mode])}
        {fact(tr(lang, "审批金额字段", "Approval amount"), amountKey === "" ? tr(lang, "无金额", "No amount") :
          amountKey ?? tr(lang, "待确认", "To confirm"))}
        {!web.is_builtin_demo && fact(tr(lang, "可编辑字段", "Editable fields"), web.custom_fields?.length)}
        {!!web.skipped_fields?.length && fact(tr(lang, "不可编辑字段", "Non-editable fields"),
          web.skipped_fields.map(f => f.label || f.selector).join(" · "))}
        {!!defaults.length && fact(tr(lang, "浏览器默认附带", "Browser defaults"), <details>
          <summary>{tr(lang, "核对字段名称", "Review field names")} ({defaults.length})</summary>
          <p>{defaults.join(" · ")}</p>
        </details>)}
      </>}
      {desktop && <>
        {fact(tr(lang, "进程", "Process"), desktop.executable_name)}
        {fact(tr(lang, "窗口匹配规则", "Window title pattern"), desktop.window_title_regex)}
        {fact(tr(lang, "识别时的页面", "Page at scan"), desktop.active_page)}
        {fact(tr(lang, "识别的控件", "Scanned controls"), desktop.controls.length)}
        {fact(tr(lang, "高危动作", "High-risk actions"), desktop.high_risk_actions?.join(" · "))}
        {desktop.high_risk_threshold_field && fact(tr(lang, "风险门槛", "Risk threshold"),
          desktop.high_risk_threshold_field + " · " + (desktop.high_risk_threshold_value ?? "—"))}
      </>}
    </dl>
    {web && <p className="ws-hint">{!!defaults.length && tr(lang,
      "浏览器可能同时提交只读、隐藏和默认字段。请核对原页面。", "Check the page for read-only, hidden and default fields included with this form. ")}
      {tr(lang, "字段回读一致不能证明已入账。", "Field readback alone does not prove posting.")}</p>}
    {desktop && <p className="ws-hint">{tr(lang,
      "窗口匹配规则来自已保存的配置。切换窗口或页面后，请重新识别并核对控件。",
      "The window pattern comes from saved settings. Scan and review controls again after changing windows or pages.")}</p>}
  </>;
}

export function RoleActivity({ lang, feed, statuses, developerMode }: {
  lang: Lang;
  feed: FeedItem[];
  statuses: Record<string,string>;
  developerMode: boolean;
}) {
  const [filter, setFilter] = React.useState("");
  const responsibilities = {
    leader: tr(lang, "安排任务和检查点", "Plan tasks and checkpoints"),
    scout: tr(lang, "识别目标，采集回执", "Identify targets and collect receipts"),
    guardian: tr(lang, "检查审批与许可", "Check approvals and permits"),
    runner: tr(lang, "按许可执行指定动作", "Execute permitted actions"),
    auditor: tr(lang, "比对台账并记录差异", "Compare ledger entries and record differences"),
    weaver: tr(lang, "提出隔离的修复候选", "Suggest isolated repairs"),
  };
  const events = filter ? feed.filter(f => f.role === filter) : feed;
  const hasRoles = feed.some(f => f.role);
  return <>
    <h2>{tr(lang, "协作分工", "Roles")}</h2>
    {!hasRoles && <p className="ws-caption">{tr(lang, "暂无角色事件，以下仅为职责说明。", "No role events. Only responsibilities are shown.")}</p>}
    <div className="ws-roles">
      {Object.entries(responsibilities).map(([role, description]) => {
        const hasEvent = feed.some(f => f.role === role);
        const status = statuses[role];
        return <button key={role} type="button" aria-pressed={role === filter} disabled={!hasEvent && role !== filter}
          onClick={() => setFilter(role === filter ? "" : role)}>
          <strong>{ROLE_LABELS[lang][role]}</strong><span>{description}</span>
          {hasEvent && status && status !== "IDLE" && <span>{status}</span>}
        </button>;
      })}
    </div>
    {!!feed.length && <div className="ws-events">
      <h3>{tr(lang, "最近事件", "Recent events")}</h3>
      {filter && <button onClick={() => setFilter("")} type="button">{tr(lang, "清除筛选", "Clear filter")}</button>}
      {events.map(item => <div key={item.id}>
        <time>{item.ts}</time><strong>{ROLE_LABELS[lang][item.role] || item.role || "—"}</strong>
        <span>{developerMode && item.event_type && <code>{item.event_type} · </code>}{item.message}</span>
      </div>)}
    </div>}
  </>;
}

type TwinCase = {
  case_id?: string;
  pre_ok?: boolean;
  payload_ok?: boolean;
  post_ok?: boolean;
  passed?: boolean;
  detail?: string;
};

export function twinObservation(overview: OverviewData | null, kind: AppKind, profile: string, run?: string) {
  const latest = overview?.last_twin_verification;
  if (!latest || !profile || kind !== "web" || latest.profile_id !== profile || latest.app_type !== kind ||
      typeof latest.run_id !== "string" || !latest.run_id.trim() || (run && latest.run_id !== run)) return;
  const report = latest.verification_report as
    {run_id?:string; outbound_prod_calls?:number; results?: TwinCase[]; status?:string} | undefined;
  if (!report || (report.run_id != null && report.run_id !== latest.run_id)) return;
  // The envelope may contain a synthetic zero. Only the nested report has an observed count.
  const calls = report.outbound_prod_calls;
  return {
    run:latest.run_id,
    calls:typeof calls === "number" && Number.isSafeInteger(calls) && calls >= 0 ? calls : undefined,
    cases:Array.isArray(report.results) ? report.results.filter(c => c && typeof c === "object") : [],
    status:typeof report.status === "string" ? report.status : undefined,
  };
}

export function formatLedgerAmount(amount: unknown, lang: Lang) {
  if (typeof amount === "string") return amount.trim() || "—";
  if (typeof amount !== "number" || !Number.isFinite(amount)) return "—";
  return amount.toLocaleString(lang === "zh" ? "zh-CN" : "en-US", {minimumFractionDigits:2, maximumFractionDigits:20});
}
