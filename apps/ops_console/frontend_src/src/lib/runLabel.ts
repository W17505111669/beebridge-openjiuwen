export function runLabel(row: { idempotency_key?: string; run_id?: string }): string {
  return row.idempotency_key?.trim() || row.run_id?.trim() || "—";
}
