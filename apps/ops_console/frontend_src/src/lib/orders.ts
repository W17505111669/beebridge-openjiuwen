import type { BatchId, OrderCommand, OrderFileRef, PreviewId } from "../types";

function invalid(): never {
  throw new Error("Unexpected order response");
}
function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}
const record = (v: unknown) => isRecord(v) ? v : invalid();
const list = (v: unknown): unknown[] => Array.isArray(v) ? v : invalid();
const text = (v: unknown) => typeof v === "string" ? v : invalid();
const positive = (v: unknown) => typeof v === "number" && Number.isSafeInteger(v) && v > 0 ? v : invalid();
const nullableRow = (v: unknown) => v === null ? null : positive(v);
function choice<const T extends string>(v: unknown, ...options: T[]): T {
  return options.find(option => option === v) ?? invalid();
}
function isBatchId(v: unknown): v is BatchId {
  return typeof v === "string" && /^[a-f0-9]{32}$/.test(v);
}
function isPreviewId(v: unknown): v is PreviewId {
  return typeof v === "string" && /^[a-f0-9]{64}$/.test(v);
}
function isFileRef(v: unknown): v is OrderFileRef {
  return typeof v === "string" && /^r[1-9][0-9]{0,18}-[a-f0-9]{32}\.xlsx$/.test(v);
}

export function parseTargets(data: unknown) {
  return list(record(data).items).map(record)
    .filter(item => item.isolated === true && item.target === "qa-orders").map(item => text(item.target));
}

function field(v: unknown) {
  if (v === null) return "";
  if (typeof v === "boolean") return String(v);
  return text(v);
}

function inputRow(r: Record<string, unknown>) {
  const raw = record(r.raw);
  const order = r.order === null ? null : record(r.order);
  return {
    source_row: positive(r.source_row), first_row: nullableRow(r.first_row),
    error: r.error === null ? "" : text(r.error),
    raw: { business_id: field(raw.business_id), customer_id: field(raw.customer_id),
      order_date: field(raw.order_date), amount: field(raw.amount) },
    order: order && { business_id: text(order.business_id), customer_id: text(order.customer_id),
      order_date: text(order.order_date), amount_minor: positive(order.amount_minor) },
  };
}

function totals(values: string[]) {
  const result: Record<string, number> = {};
  for (const key of values) result[key] = (result[key] ?? 0) + 1;
  return result;
}

export function parsePreview(data: unknown) {
  const p = record(data);
  const target = p.target_preview == null ? null : record(p.target_preview);
  const source = list(p.rows).map(record);
  const suggestions = new Map((target ? list(target.rows).map(record) : source)
    .map(r => [positive(r.source_row), choice(r.suggestion, "READY", "NEEDS_APPROVAL", "REQUEST_CREATE",
      "INVALID", "CONFLICT", "WAIT_FIRST", "EXCLUDED", "HOLD", "EXISTING")]));
  if (suggestions.size !== source.length) invalid();
  const rows = source.map(r => {
    const item = inputRow(r);
    return {...item, suggestion: suggestions.get(item.source_row) ?? invalid()};
  });
  return {
    preview_id: isPreviewId(p.preview_id) ? p.preview_id : invalid(),
    target: text(p.target), worksheet: text(p.worksheet), rows,
    counts: totals(rows.map(r => r.suggestion)), hidden: list(p.hidden_rows).map(positive),
    excluded: list(p.excluded_sheets).map(text),
    complete: target?.complete === true && !!p.target_version && !p.target_unavailable,
  };
}

export function canStart(preview: ReturnType<typeof parsePreview>, targets: string[]) {
  return preview.complete && targets.includes(preview.target) && preview.rows.length > 0 && !preview.counts.HOLD;
}

export function parseSummary(data: unknown) {
  const b = record(data);
  return {
    batch_id: isBatchId(b.batch_id) ? b.batch_id : invalid(), target: text(b.target),
    revision: positive(b.revision), current_row: nullableRow(b.current_row), reason_code: text(b.reason_code),
    state: choice(b.state, "RUNNING", "PAUSED", "FROZEN", "CANCELLED", "AWAITING_APPROVAL", "COMPLETED"),
    export_state: choice(b.export_state, "NOT_EXPORTED", "EXPORTING", "FAILED", "EXPORTED", "SNAPSHOT"),
  };
}

export const parseRecent = (data: unknown) => list(record(data).items).map(parseSummary);

export function parseBatch(data: unknown) {
  const b = record(data);
  const plan = b.workflow_plan == null ? null : record(b.workflow_plan);
  const rows = list(b.rows).map(record).map(r => ({
    ...inputRow(r), business_state: choice(r.business_state, "VERIFIED", "UNVERIFIED", "WAIT_FIRST",
      "NOT_STARTED", "READY", "RESERVED", "PENDING_APPROVAL","APPROVED_WAITING", "SENDING", "INVALID", "EXCLUDED",
      "CANCELLED", "FAILED", "REVIEW_REQUIRED", "REJECTED_BLOCKED", "APPROVED_NOT_EXECUTED"),
    blocked: r.blocked === 1 ? true : r.blocked === 0 ? false : invalid(), release_reason: text(r.release_reason),
    disposition: choice(r.disposition, "", "CREATED", "EXISTING", "REUSED"), reason_code: text(r.reason_code),
    erp_id: text(r.erp_id), receipt_ref: text(r.receipt_ref), run_id: text(r.run_id),
    action_id: text(r.action_id), verified_at: text(r.verified_at), evidence_ref: text(r.evidence_ref),
  }));
  if (b.source_count !== rows.length || new Set(rows.map(r => r.source_row)).size !== rows.length) invalid();
  const allowed_actions = list(b.allowed_actions).map(v =>
    choice<OrderCommand["action"]>(v, "pause", "resume", "cancel", "reconcile", "export"));
  return {
    ...parseSummary(b), worksheet: text(b.worksheet), rows, allowed_actions,
    workflow_plan: plan ? {name: plan.name == null ? "" : text(plan.name),
      revision: positive(plan.revision), plan_version: text(plan.plan_version)} : undefined,
    counts: totals(rows.map(r => r.business_state)),
    file_ref: b.file_ref === "" ? null : isFileRef(b.file_ref) ? b.file_ref : invalid(),
    snapshot_at: b.snapshot_at == null ? null : text(b.snapshot_at),
    export_revision: nullableRow(b.export_revision),
  };
}
