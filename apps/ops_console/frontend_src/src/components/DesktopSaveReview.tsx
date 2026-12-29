import {useLayoutEffect, useRef, useState} from "react";
import type {Lang} from "../types";
import {closedReviewWarning, desktopReviewSession, reviewClosed, reviewUnread, type ReviewDecision, type ReviewResult, type ReviewView} from "../lib/desktopReview";
import {tr} from "../lib/i18n";

type ReviewProps = {lang:Lang; closed?:boolean; unread?:string[]; saveAttempted?:boolean; linked?:boolean};

export function DesktopSaveReview({actionId, initial, onReview, ...props}: ReviewProps & {
  actionId:string; initial?:ReviewResult; onReview?:(result:ReviewResult) => void;
}) {
  const [view, setView] = useState<ReviewView>({result:initial});
  const session = useRef<ReturnType<typeof desktopReviewSession> | null>(null);
  const observer = useRef(onReview);
  useLayoutEffect(() => {observer.current = onReview;});
  useLayoutEffect(() => {
    const owner = desktopReviewSession(actionId, next => {
      setView(next);
      if (next.result) observer.current?.(next.result);
    }, props.closed);
    session.current = owner;
    return () => owner.dispose();
  }, [actionId, props.closed]);
  return <ReviewControls {...props} view={view} decide={choice => session.current?.decide(choice)}/>;
}

export function ReviewScope({lang, unread}: ReviewProps) {
  const names = reviewUnread(unread);
  return names?.length ? <p className="text-xs text-slate-700">
    {tr(lang, "仅核对可见业务列，未读取 ", "Visible business columns only. Unread ")}{names.join(" · ")}
  </p> : null;
}

export function ReviewControls({lang, view, decide, closed, unread, saveAttempted, linked}: ReviewProps & {
  view:ReviewView; decide:(choice:ReviewDecision) => void;
}) {
  const {result, busy, stale, allowed} = view;
  const done = closed || reviewClosed(result);
  const warning = closedReviewWarning(result);
  const unknownSave = result?.reason === "AUTO_SAVE_UNKNOWN";
  const checkOnly = done || saveAttempted || unknownSave;
  const messages = {
    MATCH:tr(lang, "台账新增记录与填写内容一致。请核对单号后确认。", "The new ledger entry matches. Check the business ID before confirming."),
    ABSENT:tr(lang, "未发现本单新增记录或待处理草稿。可确认未保存并结束任务。", "No new entry or open draft was found for this task. You can close it as unsaved."),
    DRAFT:checkOnly
      ? tr(lang, "草稿仍在目标窗口中。请先核对原单和完整台账，请勿重复保存。", "A draft is still open. Check the original record and full ledger. Do not save again.")
      : tr(lang, "草稿仍在目标窗口中。请先保存或放弃草稿，再重新查账。", "The draft is still open. Save or discard it in the target, then check again."),
    MISMATCH:tr(lang, "台账变化与填写内容不一致。请核对原单，暂勿重复提交。", "Ledger changes do not match. Check the original record. Do not resubmit."),
    UNAVAILABLE:tr(lang, "暂时无法查账。请打开原软件并显示完整列表，再重新查账。", "Ledger unavailable. Open the original app and show the full list, then check again."),
    SAVED:tr(lang, "已确认保存，任务已结束。", "Save confirmed. Task closed."),
    NOT_SAVED:tr(lang, "已确认未保存，任务已结束。", "Confirmed unsaved. Task closed."),
  };
  return <section className="mt-3 space-y-2 rounded-lg bg-slate-50 p-3 text-xs text-slate-700">
    {!done && <p>
      {!result && !busy && !stale && (saveAttempted
        ? tr(lang, "已尝试保存，结果待核实。请勿重复保存，请重新查账。", "Save attempted. Do not save again. Check the ledger for the outcome. ")
        : !linked && tr(lang, "请先在目标窗口手动保存或放弃草稿，再重新查账。",
          "Save or discard the draft in the target window first, then check the ledger. "))}
      {tr(lang, "查账只读，确认只记录结果，不会点击目标窗口或替你保存。",
        "Checks are read-only. Confirmation records the outcome without clicking or saving in the target.")}
    </p>}
    <div role="status">
      {busy ? tr(lang, "正在核对…", "Checking…") : stale ? tr(lang,
        "核对结果已过期或暂时不可用，请重新查账。", "Check expired or unavailable. Check the ledger again.") :
        result && <>
          {warning && <p role="alert" className="font-semibold text-amber-900">
            {result.closed_status === "SAVED"
              ? tr(lang, "原任务已结束，记录为已保存。", "The original task was closed as saved. ")
              : tr(lang, "原任务已结束，记录为未保存。", "The original task was closed as unsaved. ")}
            {tr(lang, "本次查账未能核实原结论。保留历史结果，请勿重复提交。",
              "This check cannot confirm the recorded outcome. History is unchanged. Do not resubmit.")}
          </p>}
          <strong>
            {!warning && result.closed_status && tr(lang,"本次查账与历史一致。","Live check matches history. ")}
            {result.reason === "RESTART_IDENTITY_MISSING"
              ? tr(lang,"旧记录缺少可验证的窗口信息，请按原单号人工核对，切勿重复提交。若软件已重启，可在工作台重新选窗、识别控件后再查账。",
                "This older record lacks verifiable window details. Check the original ID manually. Do not resubmit. If the app restarted, select its window and rescan controls in the workspace before checking again.")
              : unknownSave ? tr(lang,
                "原单保存结果仍未核实。请勿重复保存，待原软件的完整列表更新后再查账。",
                "The original save is still unverified. Do not save again. Recheck once the full list refreshes in the original app.")
              : result.reason === "WINDOW_UNAVAILABLE" ? messages.UNAVAILABLE
              : messages[result.status]}
          </strong>
          {result.reason === "LEGACY_REBOUND" && result.status === "MATCH" &&
            <p role="alert" className="font-semibold text-amber-900">{tr(lang,
              "窗口已重新打开，旧记录未绑定软件身份。请先人工核对软件、账户和原单号，再确认保存结果。",
              "The window was reopened. The older record lacks an app binding. Verify the app, account and original ID manually before confirming.")}</p>}
          <p>{tr(lang, "业务单号 ", "Business ID ")}{result.business_id || "—"} · {tr(lang, "原运行编号 ", "Original run ")}{result.run_id || "—"}</p>
          <p>{tr(lang, "字段数 ", "Fields ")}{result.fields} · {tr(lang, "台账行数 ", "Ledger rows ")}{result.rows < 0 ? "—" : result.rows}</p>
        </>}
      <ReviewScope lang={lang} unread={result?.unread ?? unread}/>
    </div>
    <div className="ws-actions">
      <button type="button" disabled={busy} onClick={() => decide("check")} className="disabled:opacity-50">
        {tr(lang, "重新查账", "Check ledger again")}
      </button>
      <button type="button" disabled={busy || done || allowed !== "saved"} onClick={() => decide("saved")} className="disabled:opacity-50">
        {tr(lang, "确认已保存", "Confirm saved")}
      </button>
      <button type="button" disabled={busy || done || allowed !== "unsaved"} onClick={() => decide("unsaved")} className="disabled:opacity-50">
        {tr(lang, "确认未保存并结束任务", "Confirm unsaved and close task")}
      </button>
    </div>
  </section>;
}
