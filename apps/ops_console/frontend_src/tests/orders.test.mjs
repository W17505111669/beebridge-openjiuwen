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
const { WorkspaceView } = await server.ssrLoadModule("/src/components/WorkspaceView.tsx");
const { ApprovalsView } = await server.ssrLoadModule("/src/components/ApprovalsView.tsx");
const markup = (component, props) => renderToStaticMarkup(createElement(component, props));
const id = "a".repeat(32);
const row = {
  source_row: 2, first_row: 2, suggestion: "READY", error: null,
  raw: { business_id: "00001", customer_id: "C01", order_date: "2026-12-24", amount: "52680.20" },
  order: { business_id: "00001", customer_id: "C01", order_date: "2026-12-24", amount_minor: 5268020 },
};
const preview = {
  preview_id: id + id, target: "qa-orders", worksheet: "订单", rows: [row], counts: { READY: 1 },
  hidden_rows: [], excluded_sheets: [], target_version: "v1",
  target_preview: { complete: true, rows: [{source_row: 2, suggestion: "EXISTING"}], counts: {EXISTING: 1} },
};
const snapshot = {
  ...preview, batch_id: id, state: "FROZEN", current_row: 2, revision: 5, reason_code: "MISSING_EVIDENCE",
  allowed_actions: ["resume", "reconcile", "export"], counts: { UNVERIFIED: 1 }, source_count: 1,
  export_state: "SNAPSHOT", snapshot_at: "2026-12-24T00:00:00Z", export_revision: 3, file_ref: "r3-" + id + ".xlsx",
  rows: [{...row, blocked: 1, release_reason: "", business_state: "UNVERIFIED", reason_code: "MISSING_EVIDENCE",
    disposition: "", receipt_ref: "R-17", erp_id: "", run_id: id, action_id: id, evidence_ref: "", verified_at: ""}],
};

test("bilingual workspace has an independent batch entry and per-order approvals", () => {
  for (const lang of ["zh", "en"]) {
    const html = markup(WorkspaceView, {lang, selectedKind: "web", selectedProfileId: "", desktopProfiles: [],
      webProfiles: [], roleStatuses: {}, feed: [], pendingInterrupts: [], runs: []});
    assert.match(html, lang === "zh" ? /批量订单/ : /Batch orders/);
    const item = { interrupt_id: "i", tool_name: "erp.create_order",
      payload: {...row.order, profile_id: "qa-orders", source_row: 2, batch_id: id, app_type: "order_batch"} };
    const approval = markup(ApprovalsView, {lang, pending: [item]});
    for (const detail of ["00001", "C01", "2026-12-24", "52,680.20", "qa-orders"]) assert.ok(approval.includes(detail));
    assert.match(approval, lang === "zh" ? /驳回/ : /Reject/);
    assert.match(approval, lang === "zh" ? /批准/ : /Approve/);
    const unready = markup(ApprovalsView, {lang, pending: [{...item, requires_batch_recovery:true}]});
    assert.equal((unready.match(/<button[^>]+disabled/g) || []).length, 2);
  }
});

test("target advice is separate from input, unavailable scopes never enable start", async () => {
  const {parsePreview, canStart, parseBatch} = await server.ssrLoadModule("/src/lib/orders.ts");
  const p = parsePreview(preview);
  assert.equal(p.rows[0].suggestion, "EXISTING");
  assert.deepEqual(p.counts, {EXISTING: 1});
  assert.equal(canStart(p, ["qa-orders"]), true);
  assert.equal(canStart(p, []), false);
  assert.equal(canStart(parsePreview({...preview, target_preview: undefined}), ["qa-orders"]), false);
  assert.equal(canStart(parsePreview({...preview, target_preview: {...preview.target_preview, complete:false}}), ["qa-orders"]), false);
  assert.throws(() => parsePreview({...preview, target_preview: {...preview.target_preview, rows: []}}));
  for (const invalid of [{revision: "5"}, {allowed_actions:["resend"]}, {file_ref:"../other"}, {source_count: 2}])
    assert.throws(() => parseBatch({...snapshot, ...invalid}));
});

test("unresolved records expose proof and read-only actions, partial results remain labeled", async () => {
  const {parseBatch} = await server.ssrLoadModule("/src/lib/orders.ts");
  const {BatchResults} = await server.ssrLoadModule("/src/components/OrderBatchView.tsx");
  for (const lang of ["zh", "en"]) {
    const html = markup(BatchResults, {lang, batch: parseBatch(snapshot)});
    assert.match(html, /00001/);
    assert.match(html, /R-17/);
    assert.match(html, /SNAPSHOT/);
    assert.match(html, lang === "zh" ? /只读查账/ : /Reconcile/);
    assert.match(html, lang === "zh" ? /继续无关订单/ : /Continue unrelated orders/);
    assert.doesNotMatch(html, /重投订单|Retry order|>Resume<|>继续</);
  }
});

test("workflows pin their own name and revision without changing unresolved batch status", async () => {
  const {parseBatch} = await server.ssrLoadModule("/src/lib/orders.ts");
  const {BatchResults} = await server.ssrLoadModule("/src/components/OrderBatchView.tsx");
  const workflow_plan = {name:"Frozen workflow",revision:3,plan_version:"b".repeat(64)};
  const pinned = parseBatch({...snapshot,workflow_plan});
  assert.deepEqual(pinned.workflow_plan,workflow_plan);
  assert.equal(parseBatch(snapshot).workflow_plan,undefined);
  assert.throws(()=>parseBatch({...snapshot,workflow_plan:{...workflow_plan,revision:0}}));
  for (const lang of ["zh", "en"]) {
    const html=markup(BatchResults,{lang,batch:pinned});
    assert.match(html,/Frozen workflow · v3/);
    assert.match(html,/FROZEN/);
    assert.match(html,/r5/);
    assert.match(html,lang==="zh"?/只读查账/:/Reconcile/);
  }
});

test("console auth is isolated from the temporary administrator token and file downloads", async t => {
  const {api} = await server.ssrLoadModule("/src/lib/api.ts");
  const {parseBatch} = await server.ssrLoadModule("/src/lib/orders.ts");
  const batch = parseBatch(snapshot);
  const calls = [];
  api.setApiKey("operator");
  t.mock.method(globalThis, "fetch", async (url, init) => {
    calls.push([url, init.headers.get("X-API-Key"), init.body]);
    return init.body ? Response.json(snapshot) : new Response("xlsx");
  });
  await api.orderAction(batch, {action:"resume", reason:"known gap", token:"admin"});
  await api.orderAction(batch, {action:"reconcile", source_row:2});
  await api.orderAction(batch, {action:"export"});
  assert.equal(await (await api.orderFile(batch.batch_id, batch.file_ref)).text(), "xlsx");
  assert.deepEqual(calls.map(c => c[1]), ["admin","operator","operator","operator"]);
  assert.deepEqual(calls.slice(0,3).map(c => JSON.parse(c[2])), [
    {revision:5,reason:"known gap"}, {revision:5,source_row:2}, {revision:5},
  ]);
  assert.equal(calls.at(-1)[0], "/api/order-batches/" + id + "/files/" + batch.file_ref);
});
