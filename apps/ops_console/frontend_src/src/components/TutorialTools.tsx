import React, { useEffect, useRef, useState } from "react";
import { ApiError, api } from "../lib/api";
import { FAULT_CATALOG, tr } from "../lib/i18n";
import type { Lang, TutorialStatusResponse } from "../types";
import type { TutorialDrawerProps } from "./TutorialDrawer";

const expense = "legacy-expense-portal";
const erp = "dolibarr-erp-sync";
const presets = ["A", "B", "C"] as const;
type Target = typeof expense | typeof erp;
type Action = "check" | "start" | typeof presets[number] | "apply" | "clear" | "reset";
interface ToolRequest {
  action: Action;
  target: Target;
  lang: Lang;
  status?: TutorialStatusResponse;
  faults: string[];
}
interface Result {
  message: string;
  warning?: boolean;
  status?: TutorialStatusResponse;
  faults?: string[];
}

function describeActions(lang: Lang) {
  const t = (zh: string, en: string) => tr(lang, zh, en);
  return {
    A: t("替换文案与绘制按钮 · F02 + F08 · 15,800", "Changed labels and canvas button · F02 + F08 · 15,800"),
    B: t("清除故障并测试金额审批 · 68,500", "Clear faults and test amount approval · 68,500"),
    C: t("模拟金额不符并检查冲销 · F12 · 19,200", "Simulate an amount mismatch and inspect reversal · F12 · 19,200"),
  };
}

function ready(status: TutorialStatusResponse | undefined, target: Target) {
  if (target === expense) return status?.expense_portal.auto_startable && status.expense_portal.available;
  return target === erp && status?.dolibarr.available;
}

export async function executeTutorialTool(
  {action, target, lang, status, faults}: ToolRequest,
  callbacks: Pick<TutorialDrawerProps, "onJumpToWorkspace" | "onLocalScreenshots">
): Promise<Result | undefined> {
  const t = (zh: string, en: string) => tr(lang, zh, en);
  const probe = t("非本机模式会访问已配置的报销和 Dolibarr 地址。请确认两者均为获准的隔离测试环境。",
    "Outside local-only mode this contacts both configured services. Confirm both are authorized, isolated test systems.");
  switch (action) {
    case "check": {
      if (!window.confirm(t("检测两个演示服务？", "Check both demo services?") + "\n" + probe)) return;
      return {status: await api.getTutorialStatus(), message: t("已更新检测结果。", "Service status updated.")};
    }
    case "start": {
      if (!window.confirm(t("启动内置报销服务并检测两个演示服务？", "Start the built-in expense service and check both demos?") + "\n" + probe)) return;
      const response = await api.startLocalSandbox();
      const next = response.sandboxes as TutorialStatusResponse | undefined;
      const ok = response.available && ready(next, expense);
      return {status: next, warning: !ok, message: ok
        ? t("内置报销服务已就绪。", "The local expense service is ready.")
        : String(response.error || t("未能确认本机报销服务，请检查回环地址和端口。", "Local expense service unconfirmed. Check the loopback address and port."))};
    }
    case "A": case "B": case "C": {
      if (!ready(status, target)) throw new Error(t("请先检测并确认目标可用。", "Check the target first."));
      const url = target === expense ? status?.expense_portal.url : status?.dolibarr.url;
      const message = t("将更改全局故障设置并生成新测试单，可能写入账本或触发审批。确认已获授权，且目标为独立的模拟环境？",
        "This changes global faults and generates a new test record. It may write to the ledger or trigger approval. Confirm this isolated demo is authorized.");
      if (!window.confirm([target, url, describeActions(lang)[action], message].join("\n"))) return;
      callbacks.onJumpToWorkspace("web", target);
      const r = await api.runTutorialScenario(action, target);
      const prod = typeof r.screenshot_b64 === "string" ? r.screenshot_b64 : undefined;
      const twin = typeof r.som_screenshot_b64 === "string" ? r.som_screenshot_b64 : undefined;
      if (prod || twin) callbacks.onLocalScreenshots(target, prod, twin);
      return {message: [target, action, r.status || t("状态未知", "Unknown status"), r.idempotency_key,
        t("请在操作台查看报告和台账。结果不明时不要重跑。", "Check the report and ledger in the workspace. Do not rerun an uncertain result.")].filter(Boolean).join(" · ")};
    }
    case "apply": case "clear": {
      const list = action === "apply" ? faults : [];
      const none = t("无", "None");
      if (!window.confirm(t("将修改整个演示环境的故障设置，影响其他任务。确认已获授权？", "This changes global faults and affects other demo tasks. Confirm authorization.")
        + "\n" + (list.join(", ") || none))) return;
      const result = action === "apply" ? await api.setChaosFaults(list) : await api.resetChaos();
      return {faults: result.active_faults, message: t("当前故障", "Active faults") + " · " + (result.active_faults.join(", ") || none)};
    }
    case "reset": {
      const warning = t("此操作可能清除报销、ERP 和财务演示库中匹配测试前缀的记录，还会删除两个演示的编译技能，清空故障、遥测和截图。范围不限于当前目标，无法撤销。仅限已获授权、已备份且没有未决单的隔离环境。输入 RESET 确认。",
        "This can delete matching test records from expense, ERP and treasury demos, remove both compiled skills and clear faults, metrics and screenshots. It affects all demos and cannot be undone. Only for an authorized, backed-up sandbox with no unresolved records. Type RESET to confirm.");
      if (window.prompt(warning) !== "RESET") return;
      const result = await api.resetDemoEnvironment();
      const warnings = Array.isArray(result.warnings) ? result.warnings : [];
      const partial = result.status !== "reset" || warnings.length > 0;
      return {faults: [], warning: partial, message: partial
        ? [t("重置未全部完成，请核对各库。", "Reset incomplete. Check each ledger."), ...warnings].join(" ")
        : t("演示环境已重置。", "Demo environment reset.")};
    }
  }
}

// Keep the in-flight guard alive even if Help is closed and reopened.
export function useTutorialTools(props: TutorialDrawerProps) {
  const {lang, activeFaults, onRefresh} = props;
  const t = (zh: string, en: string) => tr(lang, zh, en);
  const [target, setTarget] = useState<Target>(expense);
  const [status, setStatus] = useState<TutorialStatusResponse>();
  const [faults, setFaults] = useState(activeFaults);
  const [result, setResult] = useState<Result>();
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  const faultKey = activeFaults.join(",");
  useEffect(() => { setFaults(faultKey ? faultKey.split(",") : []); }, [faultKey]);

  async function run(action: Action) {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    try {
      const outcome = await executeTutorialTool({action, target, lang, status, faults}, props);
      if (!outcome) return;
      if (action === "check" || action === "start") setStatus(outcome.status);
      if (outcome.faults) setFaults(outcome.faults);
      setResult(outcome);
      if (action !== "check") {
        try { await onRefresh(); }
        catch { setResult({warning: true, message: outcome.message + " " + t("控制台刷新失败，请手动刷新。", "Refresh failed. Refresh the console manually.")}); }
      }
    } catch (err) {
      setStatus(undefined);
      const code = err instanceof ApiError ? "[" + (err.errorCode || "HTTP " + err.status) + "] " : "";
      const message = err instanceof Error ? err.message : String(err);
      setResult({warning: true, message: code + message + " " + t("操作结果不明时只读核对，不要重复执行。", "If uncertain, check records read-only. Do not repeat.")});
    } finally {
      setBusy(false);
      running.current = false;
    }
  }
  const service = (item?: {available: boolean; url: string}) => item
    ? (item.available ? t("可用", "Available") : t("不可用", "Unavailable")) + " · " + item.url
    : t("尚未检测", "Unchecked");
  const descriptions = describeActions(lang);
  return (
    <section className="bb-help-tools">
      <p>{t("只用于已获授权的隔离演示环境。不要连接真实业务、资金系统或模型。检测和启动都会检查两个服务。", "Only for authorized, isolated demos. Keep live business systems, treasury and models disconnected. Both Check and Start check both services.")}</p>
      <div className="bb-help-notice" role="status" data-warning={!!result?.warning && !busy}>
        {busy ? t("处理中，请勿重复操作。", "Working. Do not repeat.") : result?.message || t("打开此页不会检测、写入或重置。", "Opening this page does not check, write or reset data.")}
      </div>
      <fieldset disabled={busy}>
        <legend>{t("演示服务", "Demo services")}</legend>
        <p>{t("本机报销", "Local expenses")} · {service(status?.expense_portal)}</p>
        <p>Dolibarr · {service(status?.dolibarr)}</p>
        <div className="bb-help-actions">
          <button type="button" onClick={() => void run("check")}>{t("检测状态", "Check status")}</button>
          <button type="button" disabled={!!status?.expense_portal.available || status?.expense_portal.auto_startable === false}
            onClick={() => void run("start")}>{t("启动本机报销", "Start local expenses")}</button>
        </div>
      </fieldset>
      <fieldset disabled={busy}>
        <legend>{t("模拟单据测试", "Test transactions")}</legend>
        <label>{t("目标", "Target")}
          <select value={target} onChange={e => setTarget(e.target.value as Target)}>
            <option value={expense}>{t("内置报销门户", "Built-in expenses")}</option>
            <option value={erp}>Dolibarr · Docker</option>
          </select>
        </label>
        {target === erp && <p>{t("仅限单独获准的 Docker 测试环境。本机模式下不可用。", "Requires a separately authorized Docker sandbox. Unavailable in local-only mode.")}</p>}
        <p>{t("先确认目标和故障设置。每次运行都会生成新单号，审批取决于实际配置。", "Check the target and faults first. Each run generates a new reference. Approval follows the actual settings.")}</p>
        {presets.map(id => <button key={id} type="button" disabled={!ready(status, target)} onClick={() => void run(id)}>
          {id} · {descriptions[id]}
        </button>)}
      </fieldset>
      <fieldset disabled={busy}>
        <legend>{t("全局故障设置", "Global faults")}</legend>
        <p>{t("已生效", "Active")} · {props.faultsKnown===false?t("未读取，请先选择应用","Unknown. Select an app first."):activeFaults.join(", ") || t("无", "None")}</p>
        <div className="bb-help-faults">
          {FAULT_CATALOG.map(f => <label key={f.id}>
            <input type="checkbox" checked={faults.includes(f.id)}
              onChange={e => setFaults(e.target.checked ? [...faults, f.id] : faults.filter(id => id !== f.id))} />
            {f.id} {f[lang]}
          </label>)}
        </div>
        <div className="bb-help-actions">
          <button type="button" onClick={() => void run("apply")}>{t("应用故障设置", "Apply faults")}</button>
          <button type="button" onClick={() => void run("clear")}>{t("清空故障", "Clear faults")}</button>
        </div>
      </fieldset>
      <fieldset disabled={busy}>
        <legend>{t("重置演示环境", "Reset demos")}</legend>
        <p>{t("会影响多个演示库和编译技能，可能永久删除测试记录。不要用重置处理未决单。", "Affects multiple demo ledgers and compiled skills. Test records may be permanently deleted. Never reset to resolve an uncertain result.")}</p>
        <button type="button" className="bb-help-danger" onClick={() => void run("reset")}>{t("重置演示环境…", "Reset demos…")}</button>
      </fieldset>
    </section>
  );
}
