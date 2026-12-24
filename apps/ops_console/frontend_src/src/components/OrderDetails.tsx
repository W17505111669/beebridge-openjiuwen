import React from "react";
import { FileSearch, TriangleAlert } from "lucide-react";
import { tr } from "../lib/i18n";
import { orderText } from "../lib/orderText";
import type { Lang, OrderBatch, OrderPreview } from "../types";
import type { OrderApprovalTarget } from "./OrderBatchView";

interface Props {
  lang: Lang;
  row: OrderBatch["rows"][number] | OrderPreview["rows"][number];
  record: OrderBatch | OrderPreview;
  riskMessage: string;
  onReconcile?: (source: number) => void;
  onJump: (source: number) => void;
  onOpenApprovals?: (target?: OrderApprovalTarget) => void;
  release?: React.ReactNode;
}

export function OrderDetails({lang, row, record, riskMessage, onReconcile, onJump, onOpenApprovals, release}: Props) {
  const t = (zh: string, en: string) => tr(lang, zh, en);
  const result = "business_state" in row ? row : null;
  const status = "suggestion" in row ? row.suggestion : row.business_state;
  const reason = row.error || result?.reason_code || (status === "CONFLICT" ? "LEDGER_CONFLICT" : status === "HOLD" ? "INCOMPLETE_LOOKUP" : "");
  const reasonText = reason && reason !== status ? orderText(lang, reason) : "";
  const raw = row.raw;
  const first = row.first_row;
  const field = (label: string, value: React.ReactNode) => <div>
    <dt>{label}</dt><dd>{value || "—"}</dd>
  </div>;
  return <div className="ord-facts">
    <div className="ord-subject">
      <h2>{t("订单", "Order")} {raw.business_id || "—"}</h2>
      <span className="ord-status" data-status={status}>{orderText(lang, status)}</span>
    </div>
    <p>{record.target}　/　{record.worksheet}　/　{t("源行", "Row")} {row.source_row}</p>
    {riskMessage ? <div className="ord-notice ord-risk"><TriangleAlert/>
      <span>{reasonText && reasonText + " · "}{riskMessage}</span>
    </div> : reasonText && <p className="ord-notice">{reasonText}</p>}
    <dl>
      {field(t("含税金额", "Amount (CNY)"), <strong>{raw.amount ? (row.order ? "¥" : "") + raw.amount : "—"}</strong>)}
      {field(t("客户编码", "Customer ID"), raw.customer_id)}
      {field(t("订单日期", "Order date"), raw.order_date)}
      {field(t("目标账套", "Account"), record.target)}
      {first && first !== row.source_row ? field(t("来源", "Source"),
        <button type="button" className="ord-link" onClick={() => onJump(first)}>{t("首行", "First row")} {first}</button>) : null}
    </dl>
    {onReconcile && <button type="button" className="ord-primary" onClick={() => onReconcile(row.source_row)}>
      <FileSearch/>{t("只读查账", "Reconcile")}
    </button>}
    {status === "PENDING_APPROVAL" && "batch_id" in record && onOpenApprovals &&
      <button type="button" className="ord-primary" onClick={() => onOpenApprovals({
        batchId: record.batch_id,
        sourceRow: row.source_row,
        businessId: row.order?.business_id ?? raw.business_id,
        target: record.target,
      })}>{t("前往审批中心", "Open approval center")}</button>}
    {result ? <>
      <h3>{t("核验记录", "Verification")}</h3>
      <dl>
        {field(t("核验结果", "Result"), orderText(lang, result.business_state))}
        {field(t("处置类型", "Disposition"), orderText(lang, result.disposition))}
        {field(t("目标单号", "ERP ID"), result.erp_id)}
        {field(t("回执", "Receipt"), result.receipt_ref)}
        {field(t("核验时间", "Verified at"), result.verified_at)}
        {result.release_reason && field(t("放行原因", "Reason for release"), result.release_reason)}
      </dl>
      {release}
      <h3>{t("核验依据", "Evidence")}</h3>
      <dl className="ord-ids">
        {field(t("审计摘要", "Audit digest"), result.evidence_ref)}
        {field(t("运行编号", "Run ID"), result.run_id)}
        {field(t("动作编号", "Action ID"), result.action_id)}
      </dl>
    </> : <p className="ord-notice">{t("仅为预检分组，尚未开始此批次。", "Preview groups only. This batch has not been started.")}</p>}
  </div>;
}
