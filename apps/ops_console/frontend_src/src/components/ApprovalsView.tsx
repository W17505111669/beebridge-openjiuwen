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
import { api } from "../lib/api";
import { tr } from "../lib/i18n";
import type { Lang, PendingInterrupt } from "../types";

interface ApprovalsViewProps {
  lang: Lang;
  pending: PendingInterrupt[];
  publicDemoMode: boolean;
  localDesktopMode?: boolean;
  developerMode?: boolean;
  highAmountThreshold?: number;
  onRefresh: () => Promise<void>;
}

export const ApprovalsView: React.FC<ApprovalsViewProps> = ({
  lang,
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

  const decide = async (item: PendingInterrupt, decision: "APPROVE" | "REJECT") => {
    setBusyId(item.interrupt_id);
    setMsg("");
    setIsErr(false);
    try {
      const res = await api.resumeApproval(
        item.interrupt_id,
        { decision, comment: `Console ${decision}` },
        approverKey.trim() || undefined
      );
      const st =
        (res.execution_result as Record<string, unknown> | undefined)?.status ||
        (res.void_result as Record<string, unknown> | undefined)?.status ||
        decision;
      setMsg(`${item.interrupt_id} → ${String(st)}`);
      await onRefresh();
    } catch (err) {
      setIsErr(true);
      setMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyId("");
    }
  };

  return (
    <div className="mx-auto max-w-4xl space-y-5 pb-12">
      <div className="flex flex-wrap items-center justify-between gap-4 rounded-lg border border-slate-200 bg-white p-4">
        <div>
          <h1 className="text-lg font-bold text-slate-900">
            {developerMode
              ? tr(lang, "统一 HITL 审批中心（Web + 桌面）", "Unified HITL Approval Center")
              : tr(lang, "待人工确认的操作", "Actions Waiting for Confirmation")}
          </h1>
          <p className="mt-0.5 text-xs text-slate-500">
            {developerMode
              ? tr(
                  lang,
                  "高额交易、验证码门控及高危桌面指令均持久化挂起至 Redis Checkpointer，支持 Maker-Checker 独立令牌签批。",
                  "High-amount orders, CAPTCHA gates, and destructive desktop actions suspend durably via Redis Checkpointer with Maker-Checker RBAC."
                )
              : tr(
                  lang,
                  "涉及高额金额、验证码或高风险电脑操作时，系统会自动暂停并等待您点「确认放行」后再继续执行。",
                  "High-amount submissions, CAPTCHA gates, and risky desktop actions pause here until you confirm."
                )}
          </p>
        </div>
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
                value={approverKey}
                onChange={(e) => setApproverKey(e.target.value)}
                placeholder={tr(lang, "审批令牌 OPS_APPROVER_API_KEY", "Approver Token (OPS_APPROVER_API_KEY)")}
                className="w-64 rounded-xl border border-slate-200 px-3 py-2 text-xs focus:border-slate-500 focus:outline-none"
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
          {msg}
        </div>
      )}

      {pending.length === 0 ? (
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
              `当金额 ≥ ${highAmountThreshold.toLocaleString()} 或电脑软件触发高风险操作时，确认卡片会自动出现在这里。`,
              `When an order reaches ≥ ${highAmountThreshold.toLocaleString()} or a risky desktop action triggers, a confirmation card appears here.`
            )}
          </p>
        </div>
      ) : (
        <div className="space-y-4">
          {pending.map((item) => {
            const p = item.payload || {};
            const isDesktop = p.app_type === "desktop";
            const busy = busyId === item.interrupt_id;
            return (
              <div
                key={item.interrupt_id}
                className="rounded-lg border border-slate-200 bg-white p-4"
              >
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="flex items-start gap-3">
                    <div className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-slate-100 text-slate-700">
                      {isDesktop ? <Monitor className="h-4.5 w-4.5" /> : <Globe className="h-4.5 w-4.5" />}
                    </div>
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono text-sm font-bold text-slate-900">
                          {developerMode
                            ? item.interrupt_id
                            : String(p.vendor || p.goal || p.display_name || item.interrupt_id)}
                        </span>
                        <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-semibold text-amber-900">
                          {isDesktop
                            ? tr(lang, "电脑软件", "Desktop App")
                            : tr(lang, "网页任务", "Web Task")}
                        </span>
                        {developerMode && (
                          <span className="font-mono text-xs text-slate-500">{item.tool_name}</span>
                        )}
                      </div>
                      <p className="mt-1 flex items-center gap-1.5 text-xs text-amber-900">
                        <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
                        {item.reason}
                      </p>
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => decide(item, "REJECT")}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2 text-xs font-semibold text-rose-700 hover:bg-rose-100 disabled:opacity-50"
                    >
                      <XCircle className="h-3.5 w-3.5" />
                      {developerMode
                        ? tr(lang, "驳回拦截", "Reject")
                        : tr(lang, "取消", "Cancel")}
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => decide(item, "APPROVE")}
                      className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-600 px-4 py-2 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
                    >
                      {busy ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <CheckCircle2 className="h-3.5 w-3.5" />
                      )}
                      {developerMode
                        ? tr(lang, "批准并继续执行", "Approve & Resume")
                        : tr(lang, "确认放行", "Confirm & Proceed")}
                    </button>
                  </div>
                </div>

                {developerMode ? (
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
                      {p.amount !== undefined && (
                        <span>
                          {tr(lang, "金额：", "Amount: ")}
                          <strong className="font-mono text-amber-800">{String(p.amount)}</strong>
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
                          {tr(lang, "单号：", "Key: ")}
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
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
