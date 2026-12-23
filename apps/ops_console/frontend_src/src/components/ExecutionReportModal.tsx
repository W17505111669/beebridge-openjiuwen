import React, { useEffect, useState } from "react";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  FileCheck2,
  ListChecks,
  ShieldCheck,
  X,
  XCircle,
} from "lucide-react";
import { tr } from "../lib/i18n";
import type { AppKind, FieldReadbackItem, Lang, StepTimelineItem } from "../types";

export interface ExecutionReportData {
  run_id?: string;
  profile_id?: string;
  app_type?: AppKind;
  app_name?: string;
  idempotency_key?: string;
  vendor?: string;
  amount?: number;
  goal?: string;
  window_title?: string;
  status: string;
  summary?: string;
  healed?: boolean;
  latency_ms?: number;
  token_used?: number;
  audit_sha256?: string;
  interrupt_id?: string;
  created_at?: string;
  fields_updated?: Record<string, string>;
  menu_command_executed?: string;
  button_clicked?: string;
  field_readbacks?: FieldReadbackItem[];
  step_timeline?: StepTimelineItem[];
}

interface ExecutionReportModalProps {
  lang: Lang;
  report: ExecutionReportData | null;
  developerMode: boolean;
  onClose: () => void;
}

function getStatusMeta(status: string, lang: Lang): {
  tone: "success" | "warn" | "error";
  label: string;
} {
  const s = (status || "").toUpperCase();
  if (s === "POSTED") {
    return { tone: "success", label: tr(lang, "已提交入账 (POSTED)", "Posted") };
  }
  if (s === "COMPLETED" || s === "OK" || s === "SUCCESS" || s === "DRY_RUN_OK") {
    return { tone: "success", label: tr(lang, `执行完成 (${s})`, `Completed (${s})`) };
  }
  if (s === "PENDING_APPROVAL") {
    return { tone: "warn", label: tr(lang, "等待人工确认", "Pending Confirmation") };
  }
  if (s === "NO_MATCH") {
    return { tone: "warn", label: tr(lang, "未匹配到目标控件", "No Matching Target") };
  }
  if (s === "ROLLED_BACK" || s === "VOIDED") {
    return { tone: "warn", label: tr(lang, `已安全回滚 (${s})`, `Rolled Back (${s})`) };
  }
  return { tone: "error", label: tr(lang, `执行异常 (${s || "FAILED"})`, `Failed (${s || "FAILED"})`) };
}

function formatActionLabel(action: string, lang: Lang): string {
  const a = (action || "").toLowerCase();
  if (a === "fill" || a === "type" || a === "set_text") return tr(lang, "填写", "Fill");
  if (a === "select" || a === "select_option") return tr(lang, "下拉选择", "Select");
  if (a === "check" || a === "uncheck" || a === "checkbox") return tr(lang, "勾选", "Check");
  if (a === "radio") return tr(lang, "单选", "Radio");
  if (a === "click") return tr(lang, "点击", "Click");
  if (a === "set_color" || a === "color") return tr(lang, "取色", "Color");
  if (a === "set_range" || a === "range") return tr(lang, "滑块", "Range");
  return action || tr(lang, "写入", "Write");
}

function isHexColor(val: string): boolean {
  return /^#[0-9a-fA-F]{6}$/.test(val.trim());
}

export const ExecutionReportModal: React.FC<ExecutionReportModalProps> = ({
  lang,
  report,
  developerMode,
  onClose,
}) => {
  const [showAuditHash, setShowAuditHash] = useState(developerMode);
  const [copiedHash, setCopiedHash] = useState(false);

  useEffect(() => {
    setShowAuditHash(developerMode);
  }, [developerMode, report]);

  useEffect(() => {
    if (!report) return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [report, onClose]);

  if (!report) return null;

  const statusMeta = getStatusMeta(report.status, lang);
  const readbacks = report.field_readbacks || [];
  const timeline = report.step_timeline || [];
  const matchedCount = readbacks.filter((r) => r.matched).length;
  const fallbackFields = Object.entries(report.fields_updated || {});

  const copyHash = () => {
    if (!report.audit_sha256) return;
    navigator.clipboard?.writeText(report.audit_sha256).catch(() => {});
    setCopiedHash(true);
    setTimeout(() => setCopiedHash(false), 1400);
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4 backdrop-blur-xs"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        data-testid="execution-report-modal"
        className="flex max-h-[88vh] w-full max-w-3xl flex-col overflow-hidden rounded-lg border border-slate-200 bg-white shadow-xl"
      >
        {/* Header */}
        <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-emerald-50 text-emerald-600 ring-1 ring-emerald-200/70">
              <FileCheck2 className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-base font-semibold text-slate-900">
                {tr(lang, "执行结果与写入回读报告", "Execution & Field Readback Report")}
              </h2>
              <p className="text-xs text-slate-500">
                {report.app_name || report.window_title || report.profile_id || tr(lang, "任务运行实证", "Task verification summary")}
                {report.created_at ? ` · ${report.created_at}` : ""}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-6 space-y-5">
          {/* Status Banner */}
          <div
            className={`rounded-xl border p-4 ${
              statusMeta.tone === "success"
                ? "border-emerald-200 bg-emerald-50/70"
                : statusMeta.tone === "warn"
                ? "border-amber-200 bg-amber-50/80"
                : "border-rose-200 bg-rose-50/80"
            }`}
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                {statusMeta.tone === "success" ? (
                  <CheckCircle2 className="h-5 w-5 text-emerald-600" />
                ) : statusMeta.tone === "warn" ? (
                  <AlertTriangle className="h-5 w-5 text-amber-600" />
                ) : (
                  <XCircle className="h-5 w-5 text-rose-600" />
                )}
                <span
                  className={`text-sm font-bold ${
                    statusMeta.tone === "success"
                      ? "text-emerald-900"
                      : statusMeta.tone === "warn"
                      ? "text-amber-900"
                      : "text-rose-900"
                  }`}
                >
                  {statusMeta.label}
                </span>
                {report.healed && (
                  <span className="rounded bg-slate-200/80 px-1.5 py-0.5 text-[10px] font-medium text-slate-700">
                    {tr(lang, "已自愈", "Healed")}
                  </span>
                )}
              </div>

              <div className="flex flex-wrap items-center gap-2 text-xs">
                {typeof report.latency_ms === "number" && report.latency_ms > 0 && (
                  <span className="inline-flex items-center gap-1 rounded-lg bg-white/80 px-2.5 py-1 font-mono text-[11px] font-medium text-slate-700 ring-1 ring-slate-200/80">
                    <Clock className="h-3 w-3 text-slate-400" />
                    {report.latency_ms >= 1000
                      ? `${(report.latency_ms / 1000).toFixed(2)}s`
                      : `${Math.round(report.latency_ms)}ms`}
                  </span>
                )}
                {developerMode && typeof report.token_used === "number" && (
                  <span className="rounded-lg bg-white/80 px-2.5 py-1 font-mono text-[11px] text-slate-600 ring-1 ring-slate-200/80">
                    {report.token_used} tok
                  </span>
                )}
              </div>
            </div>

            {(report.summary || report.goal || report.idempotency_key) && (
              <div className="mt-2.5 space-y-1 text-xs text-slate-700">
                {report.summary && <p className="leading-relaxed">{report.summary}</p>}
                <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-600">
                  {report.idempotency_key && (
                    <span>
                      {tr(lang, "任务单号：", "Key: ")}
                      <code className="font-mono font-semibold text-slate-800">
                        {report.idempotency_key}
                      </code>
                    </span>
                  )}
                  {report.goal && (
                    <span>
                      {tr(lang, "执行目标：", "Goal: ")}
                      <strong>{report.goal}</strong>
                    </span>
                  )}
                  {report.menu_command_executed && (
                    <span>
                      {tr(lang, "已触发菜单：", "Menu: ")}
                      <strong>{report.menu_command_executed}</strong>
                    </span>
                  )}
                  {report.button_clicked && (
                    <span>
                      {tr(lang, "已点击按钮：", "Button: ")}
                      <strong>{report.button_clicked}</strong>
                    </span>
                  )}
                </div>
              </div>
            )}

            {/* Audit Hash (collapsible in non-developer mode) */}
            {report.audit_sha256 && (
              <div className="mt-3 border-t border-slate-900/10 pt-2.5">
                {!developerMode && !showAuditHash ? (
                  <button
                    type="button"
                    onClick={() => setShowAuditHash(true)}
                    className="inline-flex items-center gap-1 text-[11px] font-medium text-slate-600 hover:text-slate-900"
                  >
                    <ChevronRight className="h-3.5 w-3.5" />
                    <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" />
                    {tr(lang, "查看防篡改存证编号 (SHA-256)", "Show Tamper-Proof Audit Hash")}
                  </button>
                ) : (
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex min-w-0 items-center gap-1.5 text-[11px] text-slate-600">
                      {!developerMode && (
                        <button
                          type="button"
                          onClick={() => setShowAuditHash(false)}
                          className="text-slate-500 hover:text-slate-800"
                        >
                          <ChevronDown className="h-3.5 w-3.5" />
                        </button>
                      )}
                      <ShieldCheck className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
                      <span className="shrink-0 font-medium">
                        {tr(lang, "存证哈希：", "Audit Hash:")}
                      </span>
                      <code className="truncate font-mono text-slate-800">
                        {report.audit_sha256}
                      </code>
                    </div>
                    <button
                      type="button"
                      onClick={copyHash}
                      className="inline-flex shrink-0 items-center gap-1 rounded-md bg-white px-2 py-0.5 text-[11px] font-medium text-slate-700 ring-1 ring-slate-200 hover:bg-slate-50"
                    >
                      {copiedHash ? (
                        <Check className="h-3 w-3 text-emerald-600" />
                      ) : (
                        <Copy className="h-3 w-3 text-slate-400" />
                      )}
                      {copiedHash ? tr(lang, "已复制", "Copied") : tr(lang, "复制", "Copy")}
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Field Write Readback Verification Table */}
          <div className="rounded-xl border border-slate-200 overflow-hidden">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 bg-slate-50/80 px-4 py-2.5">
              <div className="flex items-center gap-2">
                <FileCheck2 className="h-4 w-4 text-sky-600" />
                <h3 className="text-xs font-bold text-slate-900">
                  {tr(lang, "表单写入回读校验表", "Form Write Readback Verification")}
                </h3>
              </div>
              {readbacks.length > 0 && (
                <span
                  className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                    matchedCount === readbacks.length
                      ? "bg-emerald-100 text-emerald-800"
                      : "bg-amber-100 text-amber-900"
                  }`}
                >
                  {matchedCount} / {readbacks.length}{" "}
                  {tr(lang, "项页面回读一致", "fields verified")}
                </span>
              )}
            </div>

            {readbacks.length > 0 ? (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-slate-100 bg-white text-slate-500">
                    <tr>
                      <th className="px-4 py-2 font-medium">{tr(lang, "字段", "Field")}</th>
                      <th className="px-4 py-2 font-medium">{tr(lang, "期望写入值", "Expected")}</th>
                      <th className="px-4 py-2 font-medium">
                        {tr(lang, "页面回读实际值", "Actual Readback")}
                      </th>
                      <th className="px-4 py-2 text-right font-medium">
                        {tr(lang, "校验结果", "Result")}
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {readbacks.map((rb, idx) => (
                      <tr key={`${rb.key}-${idx}`} className="hover:bg-slate-50/60">
                        <td className="px-4 py-2.5">
                          <div className="flex items-center gap-1.5">
                            <span className="font-semibold text-slate-900">{rb.key}</span>
                            <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-500">
                              {formatActionLabel(rb.action, lang)}
                            </span>
                          </div>
                          {developerMode && rb.selector && (
                            <div className="mt-0.5 font-mono text-[10px] text-slate-400">
                              {rb.selector}
                            </div>
                          )}
                        </td>
                        <td className="px-4 py-2.5 font-mono text-slate-700">
                          <span className="inline-flex items-center gap-1.5 break-all">
                            {isHexColor(rb.expected) && (
                              <span
                                className="inline-block h-3 w-3 shrink-0 rounded-xs border border-slate-300"
                                style={{ backgroundColor: rb.expected }}
                              />
                            )}
                            {rb.expected === "" ? (
                              <span className="text-slate-400">(empty)</span>
                            ) : (
                              rb.expected
                            )}
                          </span>
                        </td>
                        <td className="px-4 py-2.5 font-mono text-slate-900">
                          <span className="inline-flex items-center gap-1.5 break-all">
                            {isHexColor(rb.actual) && (
                              <span
                                className="inline-block h-3 w-3 shrink-0 rounded-xs border border-slate-300"
                                style={{ backgroundColor: rb.actual }}
                              />
                            )}
                            {rb.actual === "" ? (
                              <span className="text-slate-400">(empty)</span>
                            ) : (
                              rb.actual
                            )}
                          </span>
                        </td>
                        <td className="px-4 py-2.5 text-right">
                          {rb.matched ? (
                            <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-700 ring-1 ring-emerald-200">
                              <Check className="h-3 w-3" />
                              {tr(lang, "一致", "Match")}
                            </span>
                          ) : (
                            <span className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2.5 py-0.5 text-[11px] font-semibold text-rose-700 ring-1 ring-rose-200">
                              <X className="h-3 w-3" />
                              {tr(lang, "不一致", "Mismatch")}
                            </span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : fallbackFields.length > 0 ? (
              <div className="divide-y divide-slate-100">
                {fallbackFields.map(([k, v]) => (
                  <div
                    key={k}
                    className="flex items-center justify-between gap-4 px-4 py-2.5 text-xs"
                  >
                    <span className="font-medium text-slate-800">{k}</span>
                    <span className="font-mono text-slate-700">{String(v)}</span>
                  </div>
                ))}
              </div>
            ) : (
              <div className="px-4 py-6 text-center text-xs text-slate-400">
                {tr(
                  lang,
                  "本次任务未返回逐字段页面回读明细（例如无输入框操作或尚未执行提交）。",
                  "No per-field DOM readbacks recorded for this run."
                )}
              </div>
            )}
          </div>

          {/* Step-by-Step Execution Timeline */}
          <div className="rounded-xl border border-slate-200 overflow-hidden">
            <div className="flex items-center justify-between border-b border-slate-100 bg-slate-50/80 px-4 py-2.5">
              <div className="flex items-center gap-2">
                <ListChecks className="h-4 w-4 text-amber-600" />
                <h3 className="text-xs font-bold text-slate-900">
                  {tr(lang, "逐步执行时间轴", "Step-by-Step Execution Timeline")}
                </h3>
              </div>
              <span className="text-[11px] text-slate-500">
                {timeline.length} {tr(lang, "个步骤", "steps")}
              </span>
            </div>

            {timeline.length > 0 ? (
              <div className="divide-y divide-slate-100 p-4 space-y-2.5">
                {timeline.map((step, idx) => {
                  const st = (step.status || "OK").toUpperCase();
                  const isOk =
                    st === "OK" ||
                    st === "SUCCESS" ||
                    st === "COMPLETED" ||
                    st === "PASSED" ||
                    st === "DONE";
                  const isFail = st === "FAILED" || st === "ERROR";
                  const stepLatency =
                    typeof step.latency_ms === "number"
                      ? step.latency_ms
                      : typeof step.ms === "number"
                      ? step.ms
                      : undefined;
                  const stepTitle =
                    step.intent || step.step || step.action || tr(lang, "执行动作", "Step");
                  return (
                    <div
                      key={`${step.step_id ?? idx}-${idx}`}
                      className="flex items-start gap-3 pt-2.5 first:pt-0"
                    >
                      <div
                        className={`mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-[11px] font-bold ${
                          isOk
                            ? "bg-emerald-100 text-emerald-700"
                            : isFail
                            ? "bg-rose-100 text-rose-700"
                            : "bg-amber-100 text-amber-800"
                        }`}
                      >
                        {step.step_id ?? idx + 1}
                      </div>
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-1.5 text-xs">
                            <span className="font-semibold text-slate-900">
                              {stepTitle}
                            </span>
                            {step.action && step.action !== stepTitle && (
                              <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-600">
                                {step.action}
                              </span>
                            )}
                            {developerMode && step.selector && (
                              <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-500">
                                {step.selector}
                              </span>
                            )}
                          </div>
                          <div className="flex items-center gap-1.5">
                            {typeof stepLatency === "number" && (
                              <span className="font-mono text-[10px] text-slate-400">
                                {Math.round(stepLatency)}ms
                              </span>
                            )}
                            <span
                              className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                                isOk
                                  ? "bg-emerald-50 text-emerald-700"
                                  : isFail
                                  ? "bg-rose-50 text-rose-700"
                                  : "bg-amber-50 text-amber-800"
                              }`}
                            >
                              {step.status || "OK"}
                            </span>
                          </div>
                        </div>
                        {step.detail && (
                          <p className="mt-1 break-words text-xs text-slate-600">{step.detail}</p>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            ) : (
              <div className="px-4 py-6 text-center text-xs text-slate-400">
                {tr(
                  lang,
                  "本次任务未记录细分步骤时间轴。",
                  "No detailed step timeline recorded for this run."
                )}
              </div>
            )}
          </div>
        </div>

        {/* Footer */}
        <div className="flex items-center justify-end border-t border-slate-200 bg-slate-50/70 px-6 py-3">
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl bg-slate-900 px-4 py-2 text-xs font-semibold text-white hover:bg-slate-800"
          >
            {tr(lang, "关闭报告", "Close Report")}
          </button>
        </div>
      </div>
    </div>
  );
};
