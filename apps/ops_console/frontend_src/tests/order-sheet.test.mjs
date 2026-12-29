import { after, test } from "node:test";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const server = await createServer({
  root: fileURLToPath(new URL("../", import.meta.url)), configFile: false,
  server: { middlewareMode: true, hmr: false, watch: null }, optimizeDeps: { noDiscovery: true },
});
after(() => server.close());
const { BatchResults } = await server.ssrLoadModule("/src/components/OrderBatchView.tsx");
const { parseBatch } = await server.ssrLoadModule("/src/lib/orders.ts");
const id = "b".repeat(32);
const row = (source_row, business_state, disposition = "") => {
  const raw = { business_id: "000" + source_row, customer_id: "C" + source_row, order_date: "2026-12-17", amount: "2.00" };
  return {
    source_row, first_row: source_row, business_state, disposition, raw, error: null,
    order: { ...raw, amount_minor: 200 }, blocked: 0, release_reason: "", reason_code: "",
    receipt_ref: "", erp_id: "", run_id: "run-" + source_row, action_id: "", evidence_ref: "", verified_at: "",
  };
};
const first = { ...row(2, "VERIFIED", "CREATED"), evidence_ref: "digest-2", erp_id: "SO-2" };
const held = { ...row(8, "UNVERIFIED"), blocked: 1, reason_code: "MISSING_EVIDENCE" };
const rows = [first, row(4, "VERIFIED", "EXISTING"), {...first, source_row: 5, disposition: "REUSED"}, held];
const batch = parseBatch({
  batch_id: id, target: "qa-orders", worksheet: "Sheet A", current_row: 8, revision: 12,
  state: "FROZEN", reason_code: "MISSING_EVIDENCE", allowed_actions: ["reconcile", "resume", "export"],
  source_count: 4, rows, file_ref: "", export_state: "NOT_EXPORTED", snapshot_at: null, export_revision: null,
});
const render = (options = {}) => renderToStaticMarkup(createElement(BatchResults, {lang: "en", batch, ...options}));

test("opening a frozen workbook prioritizes the held row and read-only lookup over release", () => {
  const html = render();
  assert.match(html, /data-source-row="8"[^>]*aria-selected="true"/);
  assert.ok(html.indexOf("Reconcile") >= 0 && html.indexOf("Reconcile") < html.indexOf("Administrator token"));
  assert.match(html, /3 verified · 1 new/);
  assert.match(html, /may have been sent/i);
  assert.doesNotMatch(html, />Resume</);
});

test("filtering and sorting use immutable source rows, including invalid raw amounts", async () => {
  const { visibleOrders } = await server.ssrLoadModule("/src/components/OrderRows.tsx");
  const invalid = { ...row(6, "INVALID"), order: null, raw: { ...first.raw, amount: "0.001" } };
  const big = { ...held, order: { ...held.order, amount_minor: 1000 }, raw: { ...held.raw, amount: "10.00" } };
  const sample = [invalid, big, first];
  const visible = (filter, query, sort) => visibleOrders(sample, filter, query, sort).map(r => r.source_row);
  assert.deepEqual(visible("", "", { key: "amount", descending: false }), [6, 2, 8]);
  assert.deepEqual(visible("exceptions", "", { key: "amount", descending: true }), [8, 6]);
  assert.deepEqual(visible("UNVERIFIED", " c8 "), [8]);
  assert.deepEqual(visible("INVALID", "0008"), []);
  assert.deepEqual(sample.map(r => r.source_row), [6, 8, 2]);
  assert.equal(sample[0].raw.amount, "0.001");
});

test("preview offers no write when a lookup is incomplete and preserves the source text", async () => {
  const { OrderUpload } = await server.ssrLoadModule("/src/components/OrderBatchView.tsx");
  const preview = {
    preview_id: id + id, target: "qa-orders", worksheet: "Orders", complete: false, hidden: [], excluded: [],
    counts: { INVALID: 1 }, rows: [{source_row: 9, first_row: 9, order: null, error: "amount",
      raw: {...first.raw, amount: "0.001"}, suggestion: "INVALID"}],
  };
  const html = renderToStaticMarkup(createElement(OrderUpload, {lang: "en", targets: ["qa-orders"], preview}));
  assert.match(html, /0\.001/);
  assert.match(html, /<button[^>]+disabled[^>]*>Start batch<\/button>/);
  assert.ok(html.indexOf("Invalid input") < html.indexOf("Start batch"));
  assert.doesNotMatch(html, /Reconcile|Verified/);
});

test("an explicit source row shows its own proof without switching to the blocked row", () => {
  const html = render({ sourceRow: 2 });
  assert.match(html, /data-source-row="2"[^>]*aria-selected="true"/);
  assert.match(html, /digest-2/);
  assert.doesNotMatch(html, /Administrator token/);
  const missing = render({ sourceRow: 999 });
  assert.doesNotMatch(missing, /aria-selected="true"|Administrator token|>Reconcile<|>Export results</);
  assert.match(missing, /999/);
});

test("when another batch blocks this queue, its reason is prominent even with no held rows here", () => {
  const html = render({ batch: {...batch, rows: [first], counts: {VERIFIED: 1}, reason_code: "TARGET_FROZEN"} });
  assert.ok(html.indexOf("Another batch is on hold") >= 0 && html.indexOf("Another batch is on hold") < html.indexOf("<table"));
  assert.doesNotMatch(html, /Administrator token/);
});

test("cancelled work releases only the hold, without dispatching; a released hold keeps its reason", () => {
  const cancelled = { ...batch, state: "CANCELLED", current_row: null };
  assert.match(render({batch: cancelled}), /Release hold only/);
  assert.doesNotMatch(render({batch: cancelled}), />Resume<|Continue unrelated orders/);
  const released = { ...batch.rows.at(-1), release_reason: "authorised after verification" };
  const html = render({ batch: {...cancelled, rows:[released], counts:{UNVERIFIED:1}} });
  assert.match(html, /authorised after verification/);
  assert.doesNotMatch(html, /Administrator token|>Resume</);
});

test("freshness, service permissions and row state each constrain actions", () => {
  const noAction = /Reconcile<|Administrator token|>Resume<|>Export results</;
  assert.doesNotMatch(render({ stale: true }), noAction);
  assert.doesNotMatch(render({ batch: {...batch, allowed_actions: []} }), noAction);
  const sending = { ...batch.rows.at(-1), business_state: "SENDING" };
  const html = render({ batch: { ...batch, rows: [sending], counts: { SENDING: 1 } } });
  assert.match(html, /Reconcile/);
  assert.doesNotMatch(html, /Administrator token|>Resume</);
});

test("a running queue presents pause first and keeps interrupted recovery secondary", () => {
  const html = render({batch: {...batch, rows: [], counts: {}, state: "RUNNING", current_row: null,
    reason_code: "", allowed_actions: ["pause", "resume"]}});
  assert.match(html, />Pause</);
  assert.doesNotMatch(html, />Resume</);
});
