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
  Sparkles,
  X,
  XCircle,
} from "lucide-react";
import { tr } from "../lib/i18n";
import { fieldObservations } from "../lib/binding";
import { closedReviewWarning, desktopReviewId, reviewClosed, type ReviewResult } from "../lib/desktopReview";
import { DesktopSaveReview } from "./DesktopSaveReview";
import { WorkspaceDialog } from "./WorkspaceDialog";
import { api } from "../lib/api";
import type { AppKind, AuditEvidence, FieldReadbackItem, Lang, StepTimelineItem, RunHistoryItem } from "../types";

export interface ExecutionReportData extends AuditEvidence {
  review_action_id?: string;
  review_unread?: string[];
  reviewResult?: ReviewResult;
  dry_run_dialog_cancel?: boolean;
  save_attempted?: boolean;
  active_page?: string;
  next_window?: string;
  workflow_steps?: RunHistoryItem["workflow_steps"];
  field_observations?: RunHistoryItem["field_observations"];
  business_id?: string | null;
  save_verified?: boolean;
  readback_verified?: Record<string, boolean>;
  suggestions?: string[];
  root_run_id?: string;
  decision?: string;
  write_http?: number | null;
  reconcile_checks?: { rejected?: boolean };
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
  onReview?: (result:ReviewResult) => void;
  lang: Lang;
  report: ExecutionReportData | null;
  developerMode: boolean;
  onClose: () => void;
}

export function isRollback(report: ExecutionReportData): boolean {
  return ["ROLLED_BACK", "VOIDED"].includes((report.status || "").toUpperCase());
}

// Mirror audit_facts.evidence(). A receipt, HTTP status or audit seal alone
// never establishes a posting. Conflicting nested evidence also fails closed.
function postingVerified(report: ExecutionReportData) {
  const facts = report.evidence_v2;
  return !report.audit_blocked && report.app_type !== "desktop" &&
    (report.status === "POSTED" || report.status === "RECONCILED") &&
    report.business_state === "VERIFIED" && report.evidence_level === "LEDGER" &&
    (facts?.business_state === undefined || facts.business_state === "VERIFIED") &&
    (facts?.evidence_level === undefined || facts.evidence_level === "LEDGER");
}

function confirmedDesktopSave(report: ExecutionReportData) {
  return report.status === "SAVED" && report.save_verified === true && !report.audit_blocked &&
    !!desktopReviewId(report.app_type, report.review_action_id);
}

function saveVerified(report: ExecutionReportData) {
  if (report.status !== "COMPLETED" || report.app_type === "web" || report.audit_blocked ||
      report.save_verified === false) return false;
  const facts = report.evidence_v2;
  if ([report.business_state, facts?.business_state].some(value => !!value && value !== "COMPLETED") ||
      [report.evidence_level, facts?.evidence_level].some(value => !!value && value !== "DESKTOP_READBACK")) return false;
  // Some legacy desktop results and individual workflow steps only have the explicit receipt.
  return (report.app_type === "desktop" && report.save_verified === true) ||
    (report.business_state === "COMPLETED" && report.evidence_level === "DESKTOP_READBACK");
}

function rollbackProof(report: ExecutionReportData) {
  const proof = report.evidence_v2?.evidence_refs?.compensation;
  const present = (s: unknown) => typeof s === "string" && !!s.trim();
  if (!isRollback(report) || report.business_state !== "ROLLED_BACK" ||
      report.evidence_v2?.business_state !== "ROLLED_BACK" || report.evidence_level !== "LEDGER" ||
      !proof || !present(proof.original_run_id) || !Array.isArray(proof.targets) || !proof.targets.length) {
    return null;
  }
  const targets = new Set<string>();
  for (const row of proof.targets) {
    if (!row || !present(row.target) || targets.has(row.target) || !present(row.source) ||
        !present(row.rowid) || row.status !== "VOIDED" || !present(row.read_at) ||
        !Number.isFinite(Date.parse(row.read_at))) return null;
    targets.add(row.target);
  }
  return proof;
}

export function RollbackDetails({ report, lang }: { report: ExecutionReportData; lang: Lang }) {
  const proof = rollbackProof(report);
  if (!proof) return null;
  return (
    <div className="mt-3 space-y-1 break-all text-xs text-slate-700">
      <p>{tr(lang, "冲销复查 · 原运行", "Rollback review · Original run")} {proof.original_run_id}</p>
      {proof.targets.map(row => (
        <p key={row.target}>{row.target} · {row.source} · #{row.rowid} · {row.status} · {row.read_at}</p>
      ))}
    </div>
  );
}

export function AuditFacts({ report, lang }: { report: ExecutionReportData; lang: Lang }) {
  const missing = tr(lang, "未记录", "Not recorded");
  const proof = rollbackProof(report);
  const business = {
    AWAITING_SAVE: report.save_attempted ? tr(lang, "已尝试保存，待核账", "Save attempted. Check ledger.")
      : report.reviewResult ? tr(lang, "保存结果待核实", "Save unverified")
      : tr(lang, "待手动保存", "Awaiting manual save"),
    SAVED: confirmedDesktopSave(report) ? tr(lang, "已确认保存", "Save confirmed") : tr(lang, "保存待核实", "Save unverified"),
    NOT_SAVED: tr(lang, "已确认未保存", "Confirmed unsaved"),
    VERIFIED: postingVerified(report) ? tr(lang, "已核实入账", "Posting verified")
      : report.evidence_level === "RECEIPT_ONLY" ? tr(lang, "仅有回执，入账待核实", "Receipt only, posting unverified")
      : tr(lang, "入账待核实", "Posting unverified"),
    FAILED: tr(lang, "失败", "Failed"),
    REVIEW_REQUIRED: tr(lang, "待复核", "Review required"),
    UNVERIFIED: report.evidence_level === "RECEIPT_ONLY"
      ? tr(lang, "仅有回执，入账待核实", "Receipt only, posting unverified")
      : tr(lang, "待核实", "Unverified"),
    COMPLETED: saveVerified(report) ? tr(lang, "已核实保存", "Save verified") : tr(lang, "保存待核实", "Save unverified"),
    ROLLED_BACK: proof ? tr(lang, "已回滚", "Rolled back") : tr(lang, "冲销待核实", "Rollback unverified"),
    REJECTED_BLOCKED: tr(lang, "已驳回", "Rejected"),
    APPROVED_NOT_EXECUTED: tr(lang, "未执行", "Not executed"),
    BUDGET_EXHAUSTED: tr(lang, "预算耗尽", "Budget exhausted"),
  } as Record<string, string>;
  const twin = {
    VERIFIED: tr(lang, "通过 3/3", "Passed 3/3"),
    NOT_RUN: tr(lang, "未运行", "Not run"),
    FAILED: tr(lang, "未通过", "Failed"),
  } as Record<string, string>;
  const pending = report.audit_status === "PENDING";
  const review = desktopReviewId(report.app_type, report.review_action_id);
  const businessState = review && ["SAVED", "NOT_SAVED", "AWAITING_SAVE"].includes(report.status)
    ? report.status : report.business_state;
  const audit = review && report.audit_blocked ? tr(lang, "本次未执行", "This run did not execute")
    : review && pending ? tr(lang, "待补存", "Pending recovery")
    : report.audit_blocked ? tr(lang, "本次未执行，受审计冻结影响", "This run was blocked by an audit freeze")
    : pending ? tr(lang, "待补存，写入已冻结", "Pending recovery, writes frozen")
    : report.audit_status === "SEALED" ? tr(lang, "已存证", "Sealed") : missing;
  const coordinates = report.evidence_v2?.coordinate_verified;
  const level = {
    LEDGER: tr(lang, "台账", "Ledger"),
    DESKTOP_READBACK: tr(lang, "桌面回读", "Desktop readback"),
    UNKNOWN: tr(lang, "未知", "Unknown"),
    RECEIPT_ONLY: tr(lang, "仅有回执", "Receipt only"),
    NONE: tr(lang, "无", "None"),
  } as Record<string, string>;
  return (
    <dl className="ws-audit-facts mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs leading-5 text-slate-600">
      {report.evidence_level && <div><dt className="inline">{tr(lang, "证据", "Evidence")} </dt>
        <dd className="inline font-medium">{level[report.evidence_level] ?? report.evidence_level}</dd></div>}
      <div><dt className="inline">{closedReviewWarning(report.reviewResult)
        ? tr(lang, "历史业务结果", "Recorded outcome") : tr(lang, "业务", "Business")} </dt>
        <dd className="inline font-medium">{business[businessState || ""] || missing}</dd></div>
      <div><dt className="inline">{tr(lang, "网页孪生", "Web twin")} </dt>
        <dd className="inline font-medium">{twin[report.twin_state || ""] || missing}</dd></div>
      {typeof coordinates === "boolean" && <div><dt className="inline">{tr(lang, "桌面坐标", "Desktop coordinates")} </dt>
        <dd className="inline font-medium">{coordinates ? tr(lang, "已核实", "Verified") : tr(lang, "未核实", "Unverified")}</dd></div>}
      <div><dt className="inline">{tr(lang, "审计", "Audit")} </dt>
        <dd className={pending ? "inline font-semibold text-amber-800" : "inline font-medium"}>{audit}</dd></div>
    </dl>
  );
}

export function getStatusMeta(report: ExecutionReportData, lang: Lang): {
  tone: "success" | "warn" | "error";
  label: string;
} {
  const s = (report.status || "").toUpperCase();
  if (s === "COMPLETED" && report.app_type !== "web") {
    return saveVerified(report)
      ? { tone: report.audit_status === "PENDING" ? "warn" : "success", label: tr(lang, "已核实软件保存回执，需另行核账", "Save verified by receipt. Check the ledger separately.") }
      : { tone: "warn", label: tr(lang, "执行结束，保存结果待核实，请勿重复提交", "Execution ended. Save unverified. Check before retrying.") };
  }
  if (report.app_type === "desktop") {
    if (closedReviewWarning(report.reviewResult)) {
      return {tone:"warn",label:tr(lang,"原任务已结束，本次查账无法印证历史结果","Task closed. This check cannot confirm the recorded outcome.")};
    }
    if (s === "DRY_RUN" && report.summary?.includes("待验证焦点")) {
      return {tone:"warn",label:tr(lang,"已定位视觉区域，输入焦点待核实。本次仅预检。","Region located. Focus still needs to be verified. Preflight only.")};
    }
    if (s === "INPUT_UNVERIFIED" && /控件位置与登记的视觉输入框不一致|编辑器边界与登记区域|登记区域内有多个候选编辑器|文字光标|未取得输入焦点/.test(report.summary ?? "")) {
      return {tone:"warn",label:report.dry_run_dialog_cancel
        ? tr(lang,"未确认目标编辑器。本次预检未点击、未写入。","Editor not confirmed. No clicks or writes in preflight.")
        : tr(lang,"未核实编辑器或文字焦点，请检查原输入框。","Could not verify the editor or caret. Check the field.")};
    }
    if (report.dry_run_dialog_cancel && (s === "INPUT_UNVERIFIED" || s === "REVIEW_REQUIRED")) {
      const why = [report.summary, ...(report.suggestions || [])].join(" ");
      if (s === "INPUT_UNVERIFIED") {
        const reason = [
          [/独立台账|独立列表/, "缺少独立台账，可选核对回执并在原软件查账", "No independent ledger. Check receipt and verify separately"],
          [/审批/, "请先处理本单审批", "Review the approval request"],
          [/窗口|弹窗/, "请核对当前窗口和弹窗，重新识别后预检", "Check the window and rescan"],
          [/选项|下拉/, "请重新读取并核对下拉选项", "Refresh and check choices"],
          [/保存按钮/, "未确定唯一的保存按钮，请核对目标", "Check the save button"],
          [/筛选条件/, "请检查已有内容、遗漏字段和搜索条件", "Check existing values, coverage and filters"],
        ] as const;
        const match = reason.find(([pattern])=>pattern.test(why));
        if (match) return {tone:"warn",label:tr(lang,match[1]+"。本次预检未写入。",match[2]+". No writes.")};
      }
      return {tone:"warn",label:s === "INPUT_UNVERIFIED"
        ? tr(lang,"预检未通过，字段未核实。本次未点击、未写入。","Preflight blocked. Check the fields. No clicks, no writes.")
        : tr(lang,"预检未通过，需核对原单。本次未点击、未写入。","Preflight blocked. Check the original record. No clicks, no writes.")};
    }
    switch (s) {
      case "FILLED_ONLY":
        return {tone:"warn",label:tr(lang,"字段回读一致，需在原软件核对保存结果","Fields match. Verify saving in the original application.")};
      case "AWAITING_SAVE":
        if (report.save_attempted) return {tone:"warn", label:tr(lang,
          "已尝试保存，请勿重复保存。请核对台账。", "Save attempted. Do not save again. Check the ledger.")};
        if (report.reviewResult) return {tone:"warn", label:tr(lang,
          "保存结果待确认，请核对原单。", "Save outcome pending. Review the original record.")};
        return {tone:"warn", label:tr(lang,"已填写并回读，待手动保存或放弃草稿","Fields filled and checked. Awaiting manual save or discard.")};
      case "SAVED":
        return confirmedDesktopSave(report)
          ? {tone:report.audit_status === "PENDING" ? "warn" : "success", label:tr(lang,"已确认保存","Save confirmed")}
          : {tone:"warn", label:tr(lang,"保存待核实","Save unverified")};
      case "NOT_SAVED":
        return {tone:"warn", label:tr(lang,"已确认未保存，任务已结束","Confirmed unsaved. Task closed.")};
      case "REVIEW_REQUIRED":
        if (desktopReviewId(report.app_type, report.review_action_id)) {
          if (reviewClosed(report.reviewResult)) return {tone:"warn", label:tr(lang,"本次未执行，上次填写的任务已结束","This run did not execute. The previous task is closed.")};
          return {tone:"warn", label:tr(lang,"本次未执行，请核对上次填写的保存结果","This run did not execute. Check the previous fill.")};
        }
        break;
      case "UNVERIFIED":
        return {tone:"warn", label:tr(lang,"UNVERIFIED · 保存待核实。请按原单号独立核账，勿重试。",
          "UNVERIFIED · Check the original record independently. Do not retry.")};
      case "WINDOW_AMBIGUOUS":
        return {tone:"warn", label:tr(lang,"匹配到多个窗口，请选择唯一目标","Multiple matches. Choose one unique window.")};
      case "WINDOW_BLOCKED":
        return {tone:"warn", label:tr(lang,"目标窗口已禁用，请先处理弹窗","Window disabled. Resolve the dialog first.")};
      case "WINDOW_CHANGED":
        return {tone:"warn", label:tr(lang,"窗口或控件已变化，请重新识别","Window or controls changed. Scan again.")};
      case "WINDOW_OPENED":
        return {tone:"success", label:tr(lang,"已打开后续窗口","Next window opened")};
      case "NAVIGATED":
        return {tone:"success", label:tr(lang,"已切换页面","Navigated to another page")};
      case "BACKFILLED":
        return {tone:"success", label:tr(lang,"已回填上级窗口","Parent window backfilled")};
      case "CANCELLED":
        return {tone:"success", label:tr(lang,"已取消操作","Action cancelled")};
      case "DRY_RUN":
        return { tone: "warn", label: tr(lang, "仅预检，未点击、未写入", "Preflight only. No clicks or writes.") };
      case "AWAITING_CONFIRMATION":
        return { tone: "warn", label: tr(lang, "等待目标弹窗确认，请勿重复提交", "Awaiting confirmation in the target dialog. Do not resubmit.") };
      case "APPROVAL_REQUIRED":
        return {tone:"warn",label:tr(lang,"预检完成，执行前需要人工审批","Preflight complete. Approval required before execution.")};
      case "PENDING_APPROVAL":
        return { tone: "warn", label: tr(lang, "已暂停，待人工审批", "Paused for approval") };
      case "FAILED":
        return { tone: "error", label: tr(lang, "目标系统拒收", "Rejected by target") };
    }
  }
  if (s === "POSTED" || s === "RECONCILED") {
    if (report.evidence_level === "RECEIPT_ONLY") {
      return { tone: "warn", label: tr(lang, "仅有回执，入账待核实，请勿重复提交", "Receipt only. Check the ledger before retrying.") };
    }
    if (!postingVerified(report)) {
      return { tone: "warn", label: tr(lang, "入账待核实", "Posting unverified") };
    }
    return { tone: report.audit_status === "PENDING" ? "warn" : "success",
      label: tr(lang, "已核实入账", "Posting verified") };
  }
  if (s === "UNVERIFIED") {
    return { tone: "warn", label: tr(lang, "提交结果待核实，请先查验目标系统，勿重复提交", "Unverified. Check the target before retrying.") };
  }
  if (s === "FAILED" && report.reconcile_checks?.rejected) {
    return { tone: "error", label: tr(lang, "目标系统拒收", "Rejected by target") };
  }
  if (s === "DRY_RUN_OK") {
    return { tone: "warn", label: tr(lang, "预检结束，未执行写入", "Preflight complete. No write performed.") };
  }
  if (s === "PENDING_APPROVAL") {
    return { tone: "warn", label: tr(lang, "等待人工确认", "Pending Confirmation") };
  }
  if (s === "REJECTED_BLOCKED") {
    return { tone: "warn", label: tr(lang, "提交前已驳回，未执行写入", "Rejected before submission. No write performed.") };
  }
  if (s === "APPROVED_NOT_EXECUTED") {
    return { tone: "warn", label: tr(lang, "审批已通过，尚未执行", "Approved, not executed") };
  }
  if (s === "REVIEW_REQUIRED") {
    return { tone: "warn", label: tr(lang, "需人工核对目标系统", "Manual review required") };
  }
  if (s === "INPUT_UNVERIFIED") {
    const rows = fieldObservations(report.field_observations);
    if (report.app_type === "desktop" && rows.length && rows.every(r => r.attempted === false) &&
        !report.save_attempted) {
      return { tone: "warn", label: tr(lang, "本次未尝试写入。请查看下方停止原因和执行时间轴。", "No write was attempted. Check the stop reason and timeline below.") };
    }
    return { tone: "warn", label: tr(lang, "字段未核实，已停止保存。请核对原任务的输入和回读结果。", "Input unverified, save stopped. Check the original task and readback.") };
  }
  if (s === "NO_MATCH") {
    return { tone: "warn", label: tr(lang, "未匹配到目标控件", "No Matching Target") };
  }
  if (s === "ROLLED_BACK" || s === "VOIDED") {
    return { tone: "warn", label: rollbackProof(report)
      ? tr(lang, "已回滚", "Rolled back")
      : tr(lang, "冲销待核实，请复查目标台账", "Rollback unverified. Check the target ledger.") };
  }
  if (!s || s === "UNKNOWN") return {tone:"warn", label:tr(lang, "执行结果未记录", "Outcome not recorded")};
  if (s === "FAILED" || s === "ERROR") return {tone:"error", label:tr(lang, "执行失败", "Failed")};
  return {tone:"warn", label:tr(lang, "执行状态", "Run status") + " · " + s};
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
  return typeof val === "string" && /^#[0-9a-fA-F]{6}$/.test(val.trim());
}

function ApprovalHistory({ report, lang }: { report: ExecutionReportData; lang: Lang }) {
  const [events, setEvents] = useState<RunHistoryItem[]>();
  const [error, setError] = useState(false);
  const [open, setOpen] = useState(false);
  const root = report.root_run_id || report.run_id;
  useEffect(() => {
    if (!open || !root) return;
    let active = true;
    setEvents(undefined);
    setError(false);
    api.getRuns(report.profile_id, 200, "events", report.app_type)
      .then(({ items }) => {
        if (active) setEvents(items.filter(e => (e.root_run_id || e.run_id) === root).reverse());
      }).catch(() => { if (active) setError(true); });
    return () => { active = false; };
  }, [open, root, report.profile_id, report.app_type]);
  return (
    <details className="mt-2 rounded-lg bg-white/80 p-2" onToggle={e => setOpen(e.currentTarget.open)}>
      <summary className="cursor-pointer font-medium">{tr(lang, "审批与执行记录", "Approval and execution history")}</summary>
      <div className="my-1 break-all font-mono">{[root, report.interrupt_id, report.decision].filter(Boolean).join(" · ")}</div>
      {!root ? tr(lang, "缺少关联运行编号", "No linked run ID") :
        error ? tr(lang, "加载失败，请收起后重试", "Could not load. Reopen to retry.") :
        !events ? tr(lang, "正在加载…", "Loading…") :
        !events.length ? tr(lang, "最近 200 条内无关联事件", "No linked events in the most recent 200") :
        events.map((row, index) => <div className="break-all py-1" key={index}>
          {row.created_at} · {row.run_id} · {getStatusMeta(row, lang).label}
        </div>)}
    </details>
  );
}

export const ExecutionReportModal: React.FC<ExecutionReportModalProps> = ({
  onReview,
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

  if (!report) return null;

  const statusMeta = getStatusMeta(report, lang);
  const reviewId = desktopReviewId(report.app_type, report.review_action_id);
  const proof = rollbackProof(report);
  const readbacks = report.field_readbacks || [];
  const timeline = report.step_timeline || [];
  const agents = timeline.filter(e=>e.step==="desktop_agent");
  const differences = timeline.filter(e=>e.step==="desktop_delta" || e.step==="agent_evidence");
  const observations = fieldObservations(report.field_observations);
  const steps = report.workflow_steps ?? [];
  const finalObservations = fieldObservations(steps[steps.length-1]?.field_observations);
  const showRoot = observations.length > 0 && JSON.stringify(observations) !== JSON.stringify(finalObservations);
  const observedInput = report.app_type === "desktop" &&
    (observations.length > 0 || steps.some(step => fieldObservations(step.field_observations).length > 0));
  const matchedCount = readbacks.filter(r => r.matched === true).length;
  const fallbackFields = [...new Set([
    ...Object.keys(report.fields_updated || {}), ...Object.keys(report.readback_verified || {}),
  ])];

  const copyHash = async () => {
    if (!report.audit_sha256) return;
    try {
      await navigator.clipboard.writeText(report.audit_sha256);
      setCopiedHash(true);
      setTimeout(() => setCopiedHash(false), 1400);
    } catch { setCopiedHash(false); }
  };

  return (
    <WorkspaceDialog title={tr(lang, "执行结果与写入回读报告", "Execution & Field Readback Report")} onClose={onClose}>
      <div data-testid="execution-report-modal" className="ws-report">
        {/* Header */}
        <div className="ws-report-heading">
          <div className="flex items-center gap-3">
            <div className="text-blue-700">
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
            aria-label={tr(lang, "关闭报告", "Close report")}
            className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-700"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        {/* Body */}
        <div className="ws-report-body">
          <div className="ws-outcome" data-tone={statusMeta.tone}>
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
                  {report.write_http != null && ` · HTTP ${report.write_http}`}
                </span>
                {report.healed && report.twin_state === "VERIFIED" && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-semibold text-amber-900">
                    <Sparkles className="h-3 w-3" />
                    {tr(lang, "已触发视觉自愈", "Auto-Healed")}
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

            {reviewId && <DesktopSaveReview lang={lang} actionId={reviewId}
              initial={report.reviewResult} onReview={onReview} unread={report.review_unread}
              saveAttempted={report.save_attempted === true}
              linked={report.status === "REVIEW_REQUIRED" || report.dry_run_dialog_cancel}
              closed={report.status === "SAVED" || report.status === "NOT_SAVED" || reviewClosed(report.reviewResult)}
              key={JSON.stringify([reviewId, report.run_id, report.business_id, report.status])}/>}
            {agents.length>0 && <div className="mt-3 rounded-lg border border-slate-200 bg-white p-3 text-xs">
              <strong>{tr(lang,"模型有效回答 ","Valid replies ")}{agents.filter(e=>e.status==="LLM").length} / {agents.length}</strong>
              <p className="mt-1 text-slate-500">{tr(lang,"以下是模型建议，实际审批与操作结果以系统记录为准。","These are recommendations. System records determine approvals and outcomes.")}</p>
              <ol>{agents.map((event,i)=>{
                const d = event.decision_data;
                return <li key={i} className="border-b py-2 leading-5 last:border-0">
                  <div className="flex flex-wrap gap-x-3">
                    <b>{event.intent}</b><span className="grow">{event.detail}</span>
                    <span>{event.model} · {event.ms} ms{event.tokens!=null ? " · "+event.tokens+" tok" : ""}</span>
                  </div>
                  {d?.problem && <div className="break-words">
                    <p>{d.problem}{d.next_agent && <> · {tr(lang,"建议交接 ","Suggested next ")}{d.next_agent}</>}
                      {d.requires_approval!=null && <> · {d.requires_approval ? tr(lang,"建议审批","Approval suggested") : tr(lang,"模型未建议审批","No approval suggested")}</>}
                    </p>
                    <p className="text-slate-600">{tr(lang,"引用证据 ","Evidence ")}{d.evidence?.join(" · ")}
                      {" / "}{tr(lang,"主动调用 ","Requested tools ")}{d.requested_tools?.join(" · ") || tr(lang,"无","None")}</p>
                    <p className="text-slate-600">{tr(lang,"提供经验 ","Available memory ")}{d.provided_refs?.length || 0}
                      {d.memory_queried && tr(lang," · 主动查询过记忆"," · Queried memory")}
                      {" · "}{d.memory_ref ? tr(lang,"引用 ","Cited ")+d.memory_ref : tr(lang,"未引用","No citation")}
                      {d.memory_use==="unconfirmed" && tr(lang,"（未确认沿用）"," (reuse unconfirmed)")}</p>
                  </div>}
                </li>;
              })}</ol>
              {timeline.filter(e=>e.step==="role_budgets" && e.roles).map((e,i)=><details key={i} className="mt-2">
                <summary className="cursor-pointer">{tr(lang,"各角色查询额度与恢复复查","Per-role queries and recovery")}</summary>
                {Object.entries(e.roles || {}).map(([role,b])=><p key={role} className="leading-5">
                  {agents.find(a=>a.role===role)?.intent || role} · {tr(lang,"主动查询 ","Queries ")}{b.used}/{b.limit}
                  {" · "}{tr(lang,"恢复复查 ","Recovery ")}{b.recovery}/{b.recovery_limit}
                </p>)}
              </details>)}
            </div>}
            {differences.length>0 && <section className="mt-3 text-xs leading-6">
              <strong>{tr(lang,"复查依据与处理结果","Evidence and recovery")}</strong>
              {differences.map((e,i)=><p key={i}>{e.intent && <b>{e.intent} · </b>}{e.detail}</p>)}
            </section>}
            <AuditFacts report={report} lang={lang} />
            <RollbackDetails report={report} lang={lang} />

            {(report.summary || report.goal || report.business_id || report.idempotency_key || report.interrupt_id ||
              report.run_id || report.button_clicked || report.menu_command_executed || report.amount != null ||
              report.root_run_id || report.decision || report.vendor) && (
              <div className="mt-2.5 space-y-1 text-xs text-slate-700">
                {report.summary && (!isRollback(report) || proof) && <p className="leading-relaxed">
                  {closedReviewWarning(report.reviewResult) && tr(lang,"历史摘要 · ","Original summary · ")}{report.summary}
                </p>}
                {report.vendor && <p>{tr(lang, "供应商", "Vendor")} <strong>{report.vendor}</strong></p>}
                {typeof report.amount === "number" && <p>{tr(lang, "金额", "Amount")} <strong>
                  {report.amount.toLocaleString(lang === "zh" ? "zh-CN" : "en-US", {minimumFractionDigits: 2, maximumFractionDigits: 20})}
                </strong></p>}
                {(report.interrupt_id || report.decision || (report.root_run_id && report.root_run_id !== report.run_id)) &&
                  <ApprovalHistory report={report} lang={lang} key={report.run_id} />}
                <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-600">
                  {report.business_id && (
                    <span className="select-text break-all">
                      {tr(lang, "业务单号", "Business ID")} <strong>{report.business_id}</strong>
                    </span>
                  )}
                  {report.idempotency_key && (
                    <span>
                      {tr(lang, "幂等键", "Idempotency key")}{" "}
                      <code className="font-mono font-semibold text-slate-800">
                        {report.idempotency_key}
                      </code>
                    </span>
                  )}
                  {report.run_id && (
                    <span className="select-text break-all">
                      {tr(lang, "运行编号", "Run ID")} <code>{report.run_id}</code>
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
                      {tr(lang, "已点击按钮", "Clicked button")}{" "}
                      <strong>{report.button_clicked}</strong>
                    </span>
                  )}
                </div>
              </div>
            )}

            {report.app_type === "desktop" && (
              <div className="mt-2 space-y-1 break-all text-xs text-slate-700">
                {report.window_title && <p>{tr(lang,"目标窗口","Target window")} <strong>{report.window_title}</strong></p>}
                {report.active_page && <p>{tr(lang,"当前页","Active page")} <strong>{report.active_page}</strong></p>}
                {report.next_window && <p>{tr(lang,"后续窗口","Next window")} <strong>{report.next_window}</strong></p>}
                {report.status === "WINDOW_AMBIGUOUS" && !!report.suggestions?.length &&
                  <p>{tr(lang,"候选窗口","Matching windows")} {report.suggestions.join(" · ")}</p>}
                {!!report.workflow_steps?.length && <ol className="mt-3 divide-y divide-slate-200 rounded-lg bg-white/80 px-3">
                  {report.workflow_steps.map((step, i) => {
                    const meta = getStatusMeta({...step, app_type:"desktop"}, lang);
                    return <li key={i} className="space-y-1 py-2">
                      <strong>{i+1}. {step.goal} · {meta.label}</strong>
                      <ObservationList data={step.field_observations} lang={lang}/>
                      <p>{[step.window_title, step.active_page, step.next_window && "→ " + step.next_window].filter(Boolean).join(" · ")}</p>
                      <p>{step.message}</p>
                      <p className="font-mono text-[11px]">{[
                        step.business_id && tr(lang,"业务单号 ","Business ID ") + step.business_id,
                        step.run_id && tr(lang,"运行编号 ","Run ID ") + step.run_id,
                      ].filter(Boolean).join(" · ")}</p>
                    </li>;
                  })}
                </ol>}
                {showRoot && <ObservationList data={observations} lang={lang}/>}
              </div>
            )}
            {report.status === "INPUT_UNVERIFIED" && Boolean(report.suggestions?.length) && (
              <p className="mt-2 break-all text-xs text-amber-900">
                {tr(lang, "停止原因与处理建议", "Why it stopped and what to check")} {report.suggestions?.join(" · ")}
              </p>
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
                    {tr(lang, "查看存证摘要 (SHA-256)", "Show audit hash (SHA-256)")}
                  </button>
                ) : (
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex min-w-0 items-center gap-1.5 text-[11px] text-slate-600">
                      {!developerMode && (
                        <button
                          type="button"
                          onClick={() => setShowAuditHash(false)}
                          aria-label={tr(lang, "收起摘要", "Collapse hash")}
                          className="text-slate-500 hover:text-slate-800"
                        >
                          <ChevronDown className="h-3.5 w-3.5" />
                        </button>
                      )}
                      <ShieldCheck className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
                      <span className="shrink-0 font-medium">
                        {tr(lang, "存证哈希：", "Audit Hash:")}
                      </span>
                      <code className="break-all font-mono text-slate-800">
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
          <div className="ws-report-section">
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
              <div className="ws-scroll" tabIndex={0} role="region" aria-label={tr(lang, "字段回读", "Field readbacks")}>
                <p className="ws-caption">{tr(lang, "字段一致仅说明页面回读结果，不能单独证明保存或入账。", "A field match alone cannot verify a save or posting.")}</p>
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
                              <span className="text-slate-500">{tr(lang, "（空）", "(empty)")}</span>
                            ) : (
                              rb.expected ?? "—"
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
                              <span className="text-slate-500">{tr(lang, "（空）", "(empty)")}</span>
                            ) : (
                              rb.actual ?? "—"
                            )}
                          </span>
                        </td>
                        <td className="px-4 py-2.5 text-right">
                          {typeof rb.matched !== "boolean" ? tr(lang, "未核验", "Unverified") : rb.matched ? (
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
                {fallbackFields.map(k => (
                  <div
                    key={k}
                    className="flex items-center justify-between gap-4 px-4 py-2.5 text-xs"
                  >
                    <span className="font-medium text-slate-800">{k}</span>
                    <span className="whitespace-pre-wrap break-all font-mono text-slate-700">
                      {report.fields_updated?.[k] === "" ? tr(lang, "（空）", "(empty)") :
                        String(report.fields_updated?.[k] ?? "—")}
                    </span>
                    {report.app_type === "desktop" && (
                      report.readback_verified?.[k] === true
                        ? <span className="text-emerald-700">{tr(lang, "一致", "Match")}</span>
                        : <span className="text-amber-800">{observations.some(o => o.field === k && o.attempted === false && o.verified === null)
                          ? tr(lang, "未尝试写入", "No write attempted")
                          : report.readback_verified?.[k] === false
                          ? tr(lang, "回读不一致或失败", "Mismatch or failed readback")
                          : tr(lang, "未核验", "Unverified")}</span>
                    )}
                  </div>
                ))}
              </div>
            ) : (
              <div className="px-4 py-6 text-center text-xs text-slate-400">
                {report.dry_run_dialog_cancel || report.status === "DRY_RUN" ? tr(lang,
                  "预检没有写入字段。", "Preflight did not write fields.") :
                  observedInput ? tr(lang, "逐项变化见上方输入记录。请在原窗口核对实际值。",
                  "See the input observations above. Check actual values in the original window.") : tr(
                  lang,
                  "本次任务没有逐字段回读值。无法据此判断窗口是否有变化。",
                  "No per-field readback values were returned. The window may have changed."
                )}
              </div>
            )}
          </div>

          {/* Step-by-Step Execution Timeline */}
          <div className="ws-report-section">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 bg-slate-50/80 px-4 py-2.5">
              <div className="flex items-center gap-2">
                <ListChecks className="h-4 w-4 text-amber-600" />
                <h3 className="text-xs font-bold text-slate-900">
                  {tr(lang, "逐步执行时间轴", "Step-by-Step Execution Timeline")}
                </h3>
              </div>
              <span className="text-[11px] text-slate-500">
                {!!timeline.length && <>{timeline.length} {tr(lang, "个步骤", "steps")}</>}
              </span>
            </div>

            {timeline.length > 0 ? (
              <div className="divide-y divide-slate-100 p-4 space-y-2.5">
                {timeline.map((step, idx) => {
                  const st = (step.status || "").toUpperCase();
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
                              {step.status || tr(lang, "未记录", "Not recorded")}
                            </span>
                          </div>
                        </div>
                        {step.step === "verify_target" && st === "UNVERIFIED" && report.save_attempted ? (
                          <p className="mt-1 text-xs text-slate-600">{tr(lang,
                            "这是保存前的字段回读。保存结果请查看上方的独立查账记录。",
                            "This field check preceded the save. See the independent ledger result above.")}</p>
                        ) : step.step === "fill_review" && st === "AWAITING_SAVE" &&
                            (report.reviewResult || report.status === "SAVED" || report.status === "NOT_SAVED") ? (
                          <p className="mt-1 text-xs text-slate-600">{tr(lang,
                            "填表时尚未核实保存结果。最新查账结果见上方。",
                            "Save was pending at fill time. See the latest ledger check above.")}</p>
                        ) : step.detail && (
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
        <div className="ws-report-footer">
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl bg-slate-900 px-4 py-2 text-xs font-semibold text-white hover:bg-slate-800"
          >
            {tr(lang, "关闭报告", "Close Report")}
          </button>
        </div>
      </div>
    </WorkspaceDialog>
  );
};

function ObservationList({data, lang}: {data: unknown; lang: Lang}) {
  const observations = fieldObservations(data);
  if (!observations.length) return null;
  return <div className="mt-2 rounded bg-white p-3">
    <strong>{tr(lang, "输入经过与回读", "Input attempts and readbacks")}</strong>
    <ul className="divide-y divide-slate-100">
      {observations.map(({field, attempted, changed, verified, unchanged_verified}, i) => <li key={i} className="py-1">
        <strong>{field}</strong> · {attempted === null ? tr(lang, "尝试情况未知", "Attempt unknown")
          : attempted ? tr(lang, "已尝试", "Attempted") : tr(lang, "未尝试", "Not attempted")}
        {" · "}{changed === null ? tr(lang, "变化未知", "Change unknown")
          : changed ? tr(lang, "已观察到变化", "Change observed") : tr(lang, "未观察到变化", "No change observed")}
        {" · "}{unchanged_verified ? tr(lang, "原值已符合，重新读回一致", "Existing value checked and matched")
          : verified === null ? tr(lang, "回读未知", "Readback unknown")
          : verified ? tr(lang, "回读一致", "Readback matched") : tr(lang, "回读未通过", "Readback failed")}
      </li>)}
    </ul>
    <p>{tr(lang, "回读只反映窗口里的内容，保存结果需另行核对。", "Readbacks describe the window only. Verify any save separately.")}</p>
  </div>;
}
