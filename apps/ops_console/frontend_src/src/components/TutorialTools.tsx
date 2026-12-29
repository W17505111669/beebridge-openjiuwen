import React, { useEffect, useRef, useState } from "react";
import { ApiError, api } from "../lib/api";
import { FAULT_CATALOG, tr } from "../lib/i18n";
import type { Lang } from "../types";
import type { TutorialDrawerProps } from "./TutorialDrawer";

type Action = "apply" | "clear";
interface Result { message: string; warning?: boolean; faults?: string[] }

export async function executeTutorialTool({action,lang,faults}: {action:Action;lang:Lang;faults:string[]}) {
  const t = (zh:string,en:string) => tr(lang,zh,en);
  if (action !== "apply" && action !== "clear") return;
  const list = action === "apply" ? faults : [];
  const none = t("无","None");
  if (!window.confirm(t("将修改整个演示环境的故障设置，影响其他任务。确认已获授权？",
    "This changes global faults and affects other demo tasks. Confirm authorization.") + "\n" + (list.join(", ") || none))) return;
  const result = action === "apply" ? await api.setChaosFaults(list) : await api.resetChaos();
  return { faults:result.active_faults, message:t("当前故障","Active faults")+" · "+(result.active_faults.join(", ")||none) };
}

export function useTutorialTools(props: TutorialDrawerProps) {
  const {lang, activeFaults, onRefresh} = props;
  const t = (zh: string, en: string) => tr(lang, zh, en);
  const [faults, setFaults] = useState(activeFaults);
  const [result, setResult] = useState<Result>();
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  const faultKey = activeFaults.join(",");
  const effectiveFaults=props.faultsKnown===false ? result?.faults : activeFaults;
  useEffect(() => { setFaults(faultKey ? faultKey.split(",") : []); }, [faultKey]);

  async function run(action: Action) {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    try {
      const outcome = await executeTutorialTool({action,lang,faults});
      if (!outcome) return;
      setFaults(outcome.faults);
      setResult(outcome);
      try { await onRefresh(); }
      catch { setResult({warning: true, message: outcome.message + " " + t("控制台刷新失败，请手动刷新。", "Refresh failed. Refresh the console manually.")}); }
    } catch (err) {
      const code = err instanceof ApiError ? "[" + (err.errorCode || "HTTP " + err.status) + "] " : "";
      const message = err instanceof Error ? err.message : String(err);
      setResult({warning: true, message: code + message + " " + t("操作结果不明时只读核对，不要重复执行。", "If uncertain, check records read-only. Do not repeat.")});
    } finally {
      setBusy(false);
      running.current = false;
    }
  }
  return (
    <section className="bb-help-tools">
      <p>{t("仅在获准的隔离测试环境使用。更改全局故障设置会影响其他任务。",
        "Only use in an authorized test environment. Global fault settings affect other tasks.")}</p>
      <div className="bb-help-notice" role="status" data-warning={!!result?.warning && !busy}>
        {busy ? t("处理中，请勿重复操作。","Working. Do not repeat.") : result?.message || t("勾选后点击「应用故障设置」才会生效。","Choose Apply faults to activate the selection.")}
      </div>
      <fieldset disabled={busy}>
        <legend>{t("全局故障设置", "Global faults")}</legend>
        <p>{t("已生效", "Active")} · {effectiveFaults==null?t("未读取，请先选择应用","Unknown. Select an app first."):effectiveFaults.join(", ") || t("无", "None")}</p>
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
    </section>
  );
}
