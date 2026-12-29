import {displayMoney,type OpenExcel} from "../flash/desktop-excel";
import {findApproval,type ApprovalFocus} from "../lib/inbox";
import React, { useState } from "react";
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Globe,
  KeyRound,
  Laptop,
  Loader2,
  Monitor,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import { api, ApiError } from "../lib/api";
import { orderText } from "../lib/orderText";
import { getStatusMeta } from "./ExecutionReportModal";
import { tr } from "../lib/i18n";
import type { Lang, PendingInterrupt } from "../types";

interface ApprovalsViewProps {
  openExcel?: OpenExcel;
  read?:import("../lib/inbox").ReadState;
  reviews?:import("../lib/inbox").Review[];
  focusId?:ApprovalFocus;
  openOrder?:(selection:import("./OfficeShell").Jump)=>void;
  lang: Lang;
  pending: PendingInterrupt[];
  publicDemoMode: boolean;
  localDesktopMode?: boolean;
  developerMode?: boolean;
  highAmountThreshold?: number;
  onRefresh: () => Promise<void>;
}

export const ApprovalsView: React.FC<ApprovalsViewProps> = ({
  lang, openExcel, read="ready", reviews=[], focusId, openOrder,
  pending,
  publicDemoMode,
  localDesktopMode = false,
  developerMode = false,
  highAmountThreshold = 50000,
  onRefresh,
}) => {
  const [approverKey, setApproverKey] = useState("");
  const [busyId, setBusyId] = useState("");
  const [msg, setMsg] = useState("");
  const [isErr, setIsErr] = useState(false);
  const [expandedRaw, setExpandedRaw] = useState<Record<string, boolean>>({});

  const [chosen,setChosen]=useState(focusId);
  const first=chosen!==undefined?findApproval(chosen,pending):pending[0];
  const ordered=chosen!==undefined?(first?[first]:[]):pending;
  React.useEffect(()=>setChosen(focusId),[focusId]);
  const decisionBlocked=(item:PendingInterrupt)=>Boolean(busyId)||item.requires_batch_recovery||
    (read==="mismatch"?item.tool_name==="erp.create_order":read!=="ready");
  const decide = async (item: PendingInterrupt, decision: "APPROVE" | "REJECT") => {
    if(decisionBlocked(item))return;
    setBusyId(item.interrupt_id);
    setMsg("");
    setIsErr(false);
    try {
      const res = await api.resumeApproval(
        item.interrupt_id,
        { decision, comment: `Console ${decision}` },
        approverKey.trim() || undefined
      );
      if (item.tool_name === "erp.create_order") {
        setIsErr(!["VERIFIED", "REJECTED_BLOCKED", "APPROVED_WAITING"].includes(String(res.status)));
        setMsg([item.payload.business_id, decision === "APPROVE"
          ? tr(lang, "已批准", "Approved") : tr(lang, "已驳回", "Rejected"),
          orderText(lang, String(res.status))].join(" · "));
        await onRefresh();
        return;
      }
      const execution = res.execution_result as Record<string, unknown> | undefined;
      const st = execution?.status ||
        (res.void_result as Record<string, unknown> | undefined)?.status ||
        res.status || (decision === "APPROVE" ? "APPROVED_NOT_EXECUTED" : "REVIEW_REQUIRED");
      const isDesktop = item.payload?.app_type === "desktop";
      if (isDesktop) setChosen(undefined);
      const result = getStatusMeta({
        ...execution, app_type: isDesktop ? "desktop" : "web", status: String(st)
      }, lang);
      setIsErr(result.tone !== "success");
      setMsg([item.payload?.business_id, item.interrupt_id, result.label, execution?.message].filter(Boolean).join(" · "));
      await onRefresh();
    } catch (err) {
      setIsErr(true);
      if (item.tool_name === "erp.create_order") {
        setMsg(err instanceof ApiError && [401,403].includes(err.status)
          ? tr(lang, "请核对独立审批令牌。", "Check the separate approver token.")
          : tr(lang, "请核对批次的最新状态和审批记录。", "Check the current batch and decision history."));
        await onRefresh();
      } else {
        setMsg(err instanceof Error ? err.message : String(err));
        await onRefresh();
      }
    } finally {
      setBusyId("");
    }
  };

  return (
    <div className="of-approve of-sub">
     <section className="of-queue-side">
       <div className="of-listhead"><h1>{tr(lang,"审批中心","Approval center")} <small>{read==="ready"?pending.length:"—"}</small></h1>
       <button type="button" onClick={onRefresh} disabled={!!busyId} aria-label={tr(lang,"刷新审批","Refresh approvals")}>{tr(lang,"刷新","Refresh")}</button></div>
       {pending.map(item=><button key={item.interrupt_id} className="of-task" aria-pressed={first===item} onClick={()=>{setChosen(item.interrupt_id);document.getElementById("decision-body")?.scrollTo(0,0)}}>
        <span><b>{String(item.payload.business_id||item.payload.vendor||item.payload.goal||item.interrupt_id)}</b><small className="of-state PENDING_APPROVAL">{tr(lang,"待审批","Pending")}</small></span>
        <small>{item.tool_name==="erp.create_order"?tr(lang,"批量订单","Batch order"):item.reason}</small>
       </button>)}
     </section>
     <div id="decision-body">
      <div className="of-permission">
       <div><h2>{tr(lang,"核对审批内容","Review approval")}</h2>
       <p>{tr(lang,"请先核对目标与金额。批准后仍须确认执行和核验结果。","Check the target and amount. Approval alone does not confirm execution or posting.")}</p></div>
        {localDesktopMode ? (
          <span className="inline-flex items-center gap-1.5 rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs font-medium text-emerald-700">
            <Laptop className="h-3.5 w-3.5" />
            {tr(lang, "本机免密确认模式", "Local One-Click Confirmation")}
          </span>
        ) : (
          !publicDemoMode && (
            <div className="flex items-center gap-2">
              <KeyRound className="h-4 w-4 text-slate-400" />
              <input
                type="password"
                aria-label={tr(lang, "审批令牌", "Approver token")}
                autoComplete="off"
                value={approverKey}
                onChange={(e) => setApproverKey(e.target.value)}
                placeholder={tr(lang, "审批令牌 OPS_APPROVER_API_KEY", "Approver Token (OPS_APPROVER_API_KEY)")}
                className="w-64 rounded-xl border border-slate-200 px-3 py-2 text-xs focus:border-amber-500 focus:outline-none"
              />
            </div>
          )
        )}
      </div>

      {msg && (
        <div
          className={`rounded-xl border px-4 py-3 text-xs font-medium ${
            isErr
              ? "border-rose-200 bg-rose-50 text-rose-700"
              : "border-emerald-200 bg-emerald-50 text-emerald-800"
          }`}
        >
          <span role="status">{msg}</span>
        </div>
      )}

      {read!=="ready"&&<p role={read==="loading" ? "status":"alert"} className="of-note">{read==="loading"?tr(lang,"正在核对待办…","Checking approvals…"):read==="mismatch"?tr(lang,"批次与审批列表尚未同步。请刷新核对，暂不可审批批量订单。","Batch and approvals are out of sync. Refresh before reviewing batch orders."):read==="degraded"?tr(lang,"审批服务降级，暂不可决定。请刷新核对。","Approval service degraded. Refresh before deciding."):tr(lang,"待办读取失败，状态未知。请刷新。","Could not read approvals. Refresh before deciding.")}</p>}
      {reviews.map(i=><p key={i.interrupt_id} className="of-note">{tr(lang,"审批记录需人工复核","Manual review required")} · {i.run_id} · {i.reason_code}</p>)}
      {chosen!==undefined&&!first&&read==="ready"&&<div role="alert" className="of-note">{tr(lang,"未找到对应审批。请在列表中重新选择并核对单据。","No matching approval. Select and verify the record again.")}</div>}
      {pending.length===0 && (read!=="ready"||reviews.length) ? null : pending.length === 0 ? (
        <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-slate-300 bg-white py-16 text-center">
          <CheckCircle2 className="h-10 w-10 text-emerald-400" />
          <p className="mt-3 text-sm font-semibold text-slate-700">
            {developerMode
              ? tr(lang, "当前无挂起待签批任务", "All clear — no pending approvals")
              : tr(lang, "当前没有待确认的操作", "All clear — nothing waiting for confirmation")}
          </p>
          <p className="mt-1 text-xs text-slate-500">
            {tr(
              lang,
              `金额达到 ${highAmountThreshold.toLocaleString()} 元或触发其他风控规则时，先在工作台提交审批。仅预检不会生成待办。`,
              `At ${highAmountThreshold.toLocaleString()} or when a desktop risk rule applies, request approval from the workspace. Preview alone creates no task.`
            )}
          </p>
        </div>
      ) : (
        <div className="space-y-4">
          {ordered.map((item) => {
            const p = item.payload || {};
            const isDesktop = p.app_type === "desktop";
            const row = p.desktop_excel_row as {source_row:number;batch:string;amount?:string} | undefined;
            const order = item.tool_name === "erp.create_order";
            const busy = busyId === item.interrupt_id;
            return (
              <div
                key={item.interrupt_id}
                data-order-id={order ? String(p.business_id) : undefined}
                className="of-decision"
              >
                {isDesktop && row && openExcel && <div className="wb-approval-context">
                  <b>Excel · {tr(lang,"源行 ","Row ")}{row.source_row}</b>
                  <span>{String(p.business_id)}</span>
                  {row.amount && <strong>{displayMoney(row.amount)}</strong>}
                  <button type="button" className="of-link" disabled={!!busyId}
                    onClick={()=>openExcel({job:row.batch,row:row.source_row})}>
                    {tr(lang,"查看填报原行","View source row")}
                  </button>
                </div>}
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="flex items-start gap-3">
                    <div className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-amber-100 text-amber-700">
                      {isDesktop ? <Monitor className="h-4.5 w-4.5" /> : <Globe className="h-4.5 w-4.5" />}
                    </div>
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono text-sm font-bold text-slate-900">
                          {order ? String(p.business_id) : developerMode
                            ? item.interrupt_id
                            : String(p.vendor || p.goal || p.display_name || item.interrupt_id)}
                        </span>
                        <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-semibold text-amber-900">
                          {order ? tr(lang, "批量订单", "Batch order") : isDesktop
                            ? tr(lang, "电脑软件", "Desktop App")
                            : tr(lang, "网页任务", "Web Task")}
                        </span>
                        {developerMode && (
                          <span className="font-mono text-xs text-slate-500">{item.tool_name}</span>
                        )}
                      </div>
                      <p className="mt-1 flex items-center gap-1.5 text-xs text-amber-900">
                        <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
                        {order ? tr(lang, "高额订单，请核对客户、日期和金额", "High-value order. Check the customer, date and amount.") : item.reason}
                      </p>
                      {isDesktop && <div className="mt-2 break-all text-sm leading-6">
                        <p>{tr(lang,"目标窗口","Window")} · {String(p.window_title||p.profile_id||"—")}</p>
                        <p><strong>{tr(lang,"批准后","On approval")}</strong> · {p.auto_save===true
                          ? tr(lang,"填写并保存一次，独立核账","Fill, save once and reconcile")
                          : p.save_with_receipt===true ? tr(lang,"填写后点击“"+String(p.goal)+"”一次，核对软件回执，仍需另行查账。",
                            "Fill and click "+String(p.goal)+" once. Check the ledger separately.")
                          : p.goal ? String(p.goal) : tr(lang,"仅填写，不自动保存","Fill only, no save")}</p>
                        <p>{tr(lang,"请保持原窗口与资料不变。拒绝后不会写入。","Keep the original window and values unchanged. Rejecting performs no write.")}</p>
                      </div>}
                      {isDesktop && (
                        <p className="mt-1 break-all text-xs text-slate-700">
                          {tr(lang, "业务单号", "Business ID")} <strong>{String(p.business_id || "—")}</strong>
                          {" · "}{tr(lang, "运行编号", "Run ID")} <code>{item.run_id}</code>
                        </p>
                      )}
                    </div>
                  </div>
                </div>

                {!order&&!isDesktop&&<div className="mt-3 break-all text-sm">
                  {tr(lang,"目标","Target")} · {String(p.profile_id||p.display_name||"—")}
                  {tr(lang,"写入阶段","Write phase")} · {String(p.write_phase||"—")}
                  {tr(lang,"同步资金","Treasury sync")} · {p.sync_treasury===true?tr(lang,"是","Yes"):p.sync_treasury===false?tr(lang,"否","No"):tr(lang,"未记录","Not recorded")}
                </div>}
                {order ? (
                  <div className="mt-4 flex flex-wrap gap-3 rounded-xl bg-slate-50 p-3 text-xs text-slate-700">
                    <strong>{String(p.profile_id)}</strong>
                    <span>{tr(lang, "客户", "Customer")} {String(p.customer_id)}</span>
                    <span>{String(p.order_date)}</span>
                    <strong>{typeof p.amount_minor === "number" && (p.amount_minor / 100).toLocaleString(
                      lang === "zh" ? "zh-CN" : "en-US", {style: "currency", currency: "CNY"})}</strong>
                    <span>{tr(lang, "源行", "Source row")} {String(p.source_row)}</span>
                    <code className="break-all">{tr(lang, "批次", "Batch")} {String(p.batch_id)}</code>
                    {item.requires_batch_recovery && <strong className="text-rose-700">
                      {tr(lang, "请先回到批量订单继续此批次。", "Resume this batch in Batch orders first.")}
                    </strong>}
                  </div>
                ) : developerMode ? (
                  <pre className="mt-4 max-h-40 overflow-auto rounded-xl bg-slate-50 p-3 font-mono text-[11px] text-slate-700">
                    {JSON.stringify(p, null, 2)}
                  </pre>
                ) : (
                  <div className="mt-4 space-y-2">
                    <div className="flex flex-wrap gap-2 rounded-xl bg-slate-50 px-3.5 py-2.5 text-xs text-slate-700">
                      {p.vendor !== undefined && (
                        <span>
                          {tr(lang, "对象：", "Entity: ")}
                          <strong>{String(p.vendor)}</strong>
                        </span>
                      )}
                      {typeof p.amount === "number" && (
                        <span>
                          {tr(lang, "金额：", "Amount: ")}
                          <strong className="font-mono text-amber-800">{p.amount.toLocaleString(lang === "zh" ? "zh-CN" : "en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</strong>
                        </span>
                      )}
                      {p.goal !== undefined && (
                        <span>
                          {tr(lang, "目标操作：", "Goal: ")}
                          <strong>{String(p.goal)}</strong>
                        </span>
                      )}
                      {item.idempotency_key && (
                        <span>
                          {isDesktop ? tr(lang, "幂等键 ", "Idempotency key ") : tr(lang, "单号：", "Key: ")}
                          <code className="font-mono">{item.idempotency_key}</code>
                        </span>
                      )}
                    </div>
                    <button
                      type="button"
                      onClick={() =>
                        setExpandedRaw((prev) => ({
                          ...prev,
                          [item.interrupt_id]: !prev[item.interrupt_id],
                        }))
                      }
                      className="inline-flex items-center gap-1 text-[11px] font-medium text-slate-500 hover:text-slate-800"
                    >
                      {expandedRaw[item.interrupt_id] ? (
                        <ChevronDown className="h-3.5 w-3.5" />
                      ) : (
                        <ChevronRight className="h-3.5 w-3.5" />
                      )}
                      {tr(lang, "查看完整参数详情", "Show raw payload details")}
                    </button>
                    {expandedRaw[item.interrupt_id] && (
                      <pre className="max-h-40 overflow-auto rounded-xl bg-slate-50 p-3 font-mono text-[11px] text-slate-700">
                        {JSON.stringify(p, null, 2)}
                      </pre>
                    )}
                  </div>
                )}
              {order&&openOrder&&typeof p.batch_id==="string"&&typeof p.source_row==="number"&&
                <button type="button" className="of-link" onClick={()=>openOrder({batchId:String(p.batch_id),sourceRow:Number(p.source_row)})}>
                 {tr(lang,"在表格中查看","Show in sheet")}</button>}
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={decisionBlocked(item)}
                      onClick={() => decide(item, "REJECT")}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2 text-xs font-semibold text-rose-700 hover:bg-rose-100 disabled:opacity-50"
                    >
                      <XCircle className="h-3.5 w-3.5" />
                      {order ? tr(lang, "驳回", "Reject") : developerMode
                        ? tr(lang, "驳回拦截", "Reject")
                        : tr(lang, "驳回", "Reject")}
                    </button>
                    <button
                      type="button"
                      disabled={decisionBlocked(item)}
                      onClick={() => decide(item, "APPROVE")}
                      className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-600 px-4 py-2 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
                    >
                      {busy ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <CheckCircle2 className="h-3.5 w-3.5" />
                      )}
                      {order ? tr(lang, "批准", "Approve") : developerMode || isDesktop
                        ? tr(lang, "批准并继续执行", "Approve & Resume")
                        : tr(lang, "确认放行", "Confirm & Proceed")}
                    </button>
                  </div>
              </div>
            );
          })}
        </div>
      )}
     </div>
    </div>
  );
};
