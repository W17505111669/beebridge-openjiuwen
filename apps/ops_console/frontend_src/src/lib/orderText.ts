import type { Lang, OrderBatch, OrderPreview } from "../types";

type Status = OrderBatch["state" | "export_state"] | OrderPreview["rows"][number]["suggestion"]
  | OrderBatch["rows"][number]["business_state"] | Exclude<OrderBatch["rows"][number]["disposition"], "">;
type Labels = Record<string, [string, string]>;

const states: Labels = {
  RUNNING: ["运行中", "Running"], FROZEN: ["已冻结", "Frozen"], PAUSED: ["已暂停", "Paused"],
  COMPLETED: ["队列已结束", "Queue finished"], CANCELLED: ["已取消", "Cancelled"],
  AWAITING_APPROVAL: ["等待审批", "Awaiting approval"], PENDING_APPROVAL: ["待审批", "Pending approval"],
  APPROVED_WAITING: ["已批准，待执行", "Approved, awaiting execution"],
  NEEDS_APPROVAL: ["需审批", "Needs approval"], REQUEST_CREATE: ["预计新增", "Expected new"],
  READY: ["可预检", "Ready for lookup"], EXISTING: ["已有记录", "Existing"],
  WAIT_FIRST: ["等待首行", "Waiting for first row"], CONFLICT: ["订单冲突", "Conflict"],
  HOLD: ["暂缓", "On hold"], INVALID: ["输入无效", "Invalid input"], EXCLUDED: ["已排除", "Excluded"],
  NOT_STARTED: ["未开始", "Not started"], RESERVED: ["已登记", "Reserved"], SENDING: ["等待回执", "Awaiting receipt"],
  VERIFIED: ["已核验", "Verified"], UNVERIFIED: ["待核实", "Unverified"], REVIEW_REQUIRED: ["需复核", "Review required"],
  FAILED: ["失败", "Failed"], REJECTED_BLOCKED: ["已驳回", "Rejected"], APPROVED_NOT_EXECUTED: ["已批准未执行", "Approved, not executed"],
  CREATED: ["已新增", "Created"], REUSED: ["复用首行", "Reused"],
  NOT_EXPORTED: ["尚未导出", "No export"], EXPORTING: ["导出中", "Exporting"],
  EXPORTED: ["已导出", "Exported"], SNAPSHOT: ["历史快照", "Prior snapshot"],
} satisfies Record<Status, [string, string]>;

const reasons: Labels = {
  MISSING_EVIDENCE: ["缺少核验证据", "Missing evidence"], CHECK_COMPLETE: ["查账结束", "Lookup finished"],
  TARGET_CHANGED: ["目标身份变化", "Target changed"], TARGET_FROZEN: ["同账套另有未决批次", "Another batch is on hold"],
  TARGET_UNAVAILABLE: ["无法连接目标", "Target unavailable"], INCOMPLETE_LOOKUP: ["查询不完整", "Incomplete lookup"],
  LOOKUP_UNAVAILABLE: ["无法查询台账", "Lookup unavailable"], ACTION_MISMATCH: ["提交批号不符", "Submission ID mismatch"],
  RECEIPT_MISMATCH: ["回执不符", "Receipt mismatch"], REJECTED_NO_RECORD: ["明确拒收且未入账", "Refused, no ledger entry"],
  CONTENT_CONFLICT: ["订单内容冲突", "Conflicting order data"], LEDGER_CONFLICT: ["目标记录冲突", "Ledger conflict"],
  CONFLICTING_EVIDENCE: ["证据冲突", "Conflicting evidence"], PRIOR_OPERATION: ["存在历史操作", "Prior operation"],
  AUDIT_MISMATCH: ["审计记录不符", "Audit mismatch"], AUDIT_PENDING: ["待审计", "Pending audit"],
  APPROVAL_SCOPE_CHANGED: ["审批范围变化", "Approval scope changed"], MISSING_APPROVAL: ["审批记录缺失", "Missing decision"],
  NO_RECEIPT: ["未收回执", "No receipt"], ACK_RECEIVED: ["已收回执", "Receipt received"],
  business_id: ["请核对文本单号", "Check text order ID"], customer_id: ["请核对客户编码", "Check customer ID"],
  order_date: ["请核对订单日期", "Check order date"], amount: ["请核对人民币金额和小数位", "Check CNY amount and decimals"],
  "同一外部单号含不同或无效的订单内容": ["同号订单内容不同或无效", "Inconsistent or invalid duplicate"],
  "当前策略拒绝执行": ["策略拒绝", "Policy denied this order"],
};

export function orderText(lang: Lang, code: string) {
  if (!code) return "";
  const key = code.startsWith("amount:") ? "amount" : code;
  const pair = states[key] ?? reasons[key];
  return pair ? pair[lang === "zh" ? 0 : 1] : code;
}
