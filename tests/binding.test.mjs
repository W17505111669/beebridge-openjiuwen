import test from "node:test";
import assert from "node:assert/strict";
import * as binding from "../apps/ops_console/frontend_src/src/lib/binding.ts";

const target = {profile_id: "dispatch", title_regex: "^发运登记$"};
const input = {key: "a", label: "单号", field: "运单号", role: "input", kind: "Edit",
  required: true, box: [1, 1, 80, 28], detail: ""};
const snapshot = {window_title: "发运登记", application: "dispatch.exe", fingerprint: "layout",
  version: "v2", document_key: "a", eligible: true, reasons: [], controls: [
    input, {...input, key: "b", label: "收方", field: "收货人"},
    {...input, role: "environment", key: "c", label: "场景", field: ""}]};
const values = {a: "00042", b: "林晓"};
const preview = {window_title: "发运登记", token: "one-use", business_id: "00042", allowed: true,
  reasons: [], changes: [
    {key: "b", field: "收货人", before: "", after: "林晓"},
    {key: "a", field: "运单号", before: "", after: "00042"}]};

test("drafts include unpaired controls, exclude environment controls and report trimmed conflicts on both fields", () => {
  const draft = {...snapshot, eligible: false, reasons: ["UNMAPPED"], version: "",
    controls: [...snapshot.controls, {...input, role: "unknown", key: "u", label: "", field: ""}]};
  const review = binding.reviewMapping(draft, {a: "客户 ", b: " 客户", c: "修改场景", u: "  "});
  assert.deepEqual(review.mapping, {a: "客户", b: "客户", u: ""});
  assert.deepEqual(review.issues, {a: "duplicate", b: "duplicate", u: "missing"});
  assert.equal(review.canSave, false);
  const valid = binding.reviewMapping(draft, {a: "运单号", b: "客户", u: "待确认"});
  assert.equal(valid.canSave, true);
  assert.equal(valid.canUse, false);
});

test("mapping versions and edits follow control keys across reordering, never carrying values into an unsaved revision", () => {
  const reopened = {...snapshot, controls: snapshot.controls.toReversed()};
  const saved = binding.reviewMapping(reopened, {a: "运单号", b: "收货人"});
  assert.equal(saved.canUse, true);
  assert.equal(saved.canSave, false);
  const changed = binding.reviewMapping(reopened, {a: "运单号", b: "签收人"});
  assert.deepEqual(changed.differences, [{key: "b", before: "收货人", after: "签收人"}]);
  assert.equal(changed.canUse, false);
  assert.equal(changed.canSave, true);
});

test("only complete mapped inputs are previewable, and digit strings stay exact", () => {
  assert.deepEqual(binding.previewRequest(target, snapshot, values), {...target,
    fingerprint: "layout", version: "v2", values: {a: "00042", b: "林晓"}});
  for (const form of [{a: "00042"}, {...values, a: " "}, {...values, c: "场景"}]) {
    assert.equal(binding.previewRequest(target, snapshot, form), null);
  }
  for (const change of [{eligible: false}, {version: ""}, {reasons: ["PENDING"]},
    {controls: [input, input]}, {controls: [...snapshot.controls, {...input, key: "x", role: "unknown"}]}]) {
    assert.equal(binding.previewRequest(target, {...snapshot, ...change}, values), null);
  }
});

test("fill requires confirmation, an exact target and a complete matching preview without overwrites", () => {
  assert.deepEqual(binding.fillRequest(target, snapshot, values, preview, true), {...target,
    fingerprint: "layout", version: "v2", values, token: "one-use"});
  assert.equal(binding.fillRequest(target, snapshot, values, preview, false), null);
  assert.equal(binding.fillRequest(target, snapshot, {...values, a: "42"}, preview, true), null);
  const [b, a] = preview.changes;
  for (const change of [{token: ""}, {allowed: "false"}, {allowed: false}, {window_title: "另一张"},
    {reasons: ["PENDING"]}, {business_id: ""}, {business_id: "42"}, {changes: [a]}, {changes: [a, a]},
    {changes: [a, {...b, field: "其他人"}]}, {changes: [{...a, before: "00420"}, b]}]) {
    assert.equal(binding.fillRequest(target, snapshot, values, {...preview, ...change}, true), null);
  }
});

test("partial evidence stays pending even with matching fields and an empty result never means saved", () => {
  for (const status of ["HANDOFF", "INPUT_UNVERIFIED", "SENDING"]) {
    assert.equal(binding.pendingHandoff({status}), true);
  }
  assert.equal(binding.pendingHandoff({status: "MANUAL_DISCARDED"}), false);
  assert.equal(binding.pendingHandoff({status: "MANUAL_SAVED"}), false);
  assert.equal(binding.pendingHandoff({status: "NOT_SENT"}), false);
  const item = {status: "INPUT_UNVERIFIED", action_id: "id1", profile_id: "dispatch",
    window_title: "发运登记", business_id: "00042", message: "", fields: [
      {field: "运单号", state: "MATCH"}, {field: "收货人", state: "UNKNOWN"}]};
  assert.deepEqual(binding.parseHistory({items: [item]}), [item]);
  assert.throws(() => binding.parseHistory({items: [{...item, status: "SUCCESS"}]}));
  assert.throws(() => binding.parseHistory({items: [{...item, fields: [{field: "收货人", state: "OK"}]}]}));
  assert.throws(() => binding.parseHistory({}));
});

test("legacy partial input distinguishes observed changes, failed readback and unknowns without exposing values", () => {
  const changed = {field: "运单号", attempted: true, changed: true, verified: true};
  const unknown = {field: "收方", attempted: true, changed: null, verified: null};
  assert.deepEqual(binding.fieldObservations([{...changed, raw_value: "private"}, unknown]), [changed, unknown]);
  assert.deepEqual(binding.fieldObservations([{field: "收方", attempted: true, changed: "no"}]), [unknown]);
  assert.deepEqual(binding.fieldObservations(null), []);
});

test("incomplete controls and unreadable preview data cannot produce a usable form", () => {
  assert.deepEqual(binding.parseSnapshot(snapshot), snapshot);
  assert.deepEqual(binding.parsePreview(preview), preview);
  assert.throws(() => binding.parseSnapshot({...snapshot, controls: [{...input, role: "other"}]}));
  assert.throws(() => binding.parseSnapshot({...snapshot, eligible: "false"}));
  assert.throws(() => binding.parsePreview({...preview, changes: [{...preview.changes[0], before: null}]}));
});

test("history and reconciliation call only the authenticated read endpoints, with no order values", async t => {
  const {api} = await import("../apps/ops_console/frontend_src/src/lib/api.ts");
  const calls = [];
  const result = {status: "SENDING", action_id: "recheck", profile_id: "dispatch",
    window_title: "发运登记", business_id: "00042", message: "", fields: []};
  t.mock.method(globalThis, "fetch", async (url, init) => {
    calls.push([url, init.method, init.headers.get("X-API-Key"), JSON.parse(init.body)]);
    return Response.json(url.endsWith("/history") ? {items: [result]} : result);
  });
  api.setApiKey("local-test");
  t.after(() => api.setApiKey(""));
  assert.deepEqual(await api.bindingHistory(), [result]);
  assert.deepEqual(await api.checkHandoff(result.action_id), result);
  assert.deepEqual(calls, [
    ["/api/desktop/bindings/history", "POST", "local-test", {}],
    ["/api/desktop/bindings/check", "POST", "local-test", {action_id: "recheck"}],
  ]);
});

test("inspection, saved names, preview, and fill use separate contracts without the desktop auto-run route", async t => {
  const {api} = await import("../apps/ops_console/frontend_src/src/lib/api.ts");
  const calls = [];
  const responses = [snapshot, snapshot, preview, {status: "HANDOFF", action_id: "id1",
    profile_id: "dispatch", window_title: "发运登记", business_id: "00042", message: "", fields: []}];
  t.mock.method(globalThis, "fetch", async (url, init) => {
    calls.push([url, init.method, JSON.parse(init.body)]);
    return Response.json(responses.shift());
  });
  const data = {...target, fingerprint: "layout", version: "v2"};
  const mapping = {a: "运单号", b: "收货人"};
  const inspected = await api.inspectBinding(target);
  const saved = await api.saveBinding({...target, fingerprint: inspected.fingerprint, version: inspected.version, mapping});
  const compared = await api.previewBinding(binding.previewRequest(target, saved, values));
  assert.equal((await api.fillBinding(binding.fillRequest(target, saved, values, compared, true))).status, "HANDOFF");
  assert.deepEqual(calls, [
    ["/api/desktop/bindings/inspect", "POST", target],
    ["/api/desktop/bindings/save", "POST", {...data, mapping}],
    ["/api/desktop/bindings/preview", "POST", {...data, values}],
    ["/api/desktop/bindings/fill", "POST", {...data, values, token: "one-use"}],
  ]);
});

test("a reply for a different order, profile or action cannot replace the unresolved handoff", () => {
  const identity = {profile_id: "dispatch", action_id: "id1", business_id: "00042", window_title: "登记"};
  assert.equal(binding.sameHandoff(identity, {...identity, status: "MANUAL_SAVED"}), true);
  for (const change of [{profile_id: "other"}, {business_id: "42"}, {action_id: "id2"}])
    assert.equal(binding.sameHandoff(identity, {...identity, ...change}), false);
});

test("a reopened snapshot compares control identity, labels, and role separately from layout order", () => {
  const [a,b,c] = snapshot.controls;
  assert.deepEqual(binding.compareControls(snapshot, {...snapshot, controls: [b,c,{...a, box:[25,100,20,50]}]}), []);
  const replaced = {...b, key: "new"};
  assert.deepEqual(binding.compareControls(snapshot, {...snapshot, controls: [
    {...a, label: "其他编号"}, {...c, role: "input"}, replaced]}), [
    {key: "a", before: "单号", after: "其他编号", issue: "changed"},
    {key: "b", before: "收方", after: "", issue: "missing"},
    {key: "c", before: "场景", after: "场景", issue: "changed"},
    {key: "new", before: "", after: "收方", issue: "added"},
  ]);
});

test("changed templates show previous aliases and permit re-saving identical names against the new fingerprint", () => {
  const changed = {...snapshot, eligible: false, reasons: ["TEMPLATE_CHANGED"]};
  const names = {a: "运单号", b: "收货人"};
  assert.equal(binding.reviewMapping(changed, names).canSave, true);
  const controls = [{...input, previous_field: "旧单号"}, ...snapshot.controls.slice(1)];
  assert.deepEqual(binding.reviewMapping({...changed, controls}, names).differences,
    [{key: "a", before: "旧单号", after: "运单号"}]);
});

test("names are checked for normalized duplicates and invalid punctuation before saving", () => {
  assert.deepEqual(binding.reviewMapping(snapshot, {a: "第一 货号", b: "一_货号"}).issues, {a: "duplicate", b: "duplicate"});
  assert.deepEqual(binding.reviewMapping(snapshot, {a: "a|b", b: "x".repeat(41)}).issues, {a: "invalid", b: "invalid"});
});

test("the preview never trims or truncates a malformed identifier or input", () => {
  for (const name of [" a", "a ", "a|b", "x".repeat(81)]) {
    assert.equal(binding.previewRequest(target, snapshot, {...values, b: name}), null);
  }
  for (const id of ["合同", "a b", "x".repeat(49)]) {
    assert.equal(binding.previewRequest(target, snapshot, {...values, a: id}), null);
  }
});

test("only same-program windows appear and a matching title in any process is ambiguous", () => {
  const window = {title: "发运登记 A", process_name: "dispatch.exe"};
  assert.deepEqual(binding.windowChoices([window, {...window, process_name: "other.exe"},
    {...window, title: "发运登记 B"}, {...window, title: "发运登记 B"}, {...window, title: "发运登记 C"},
    {title: "Different app", process_name: "other.exe"}], "DISPATCH.EXE"), [
    {title: "发运登记 A", unique: false}, {title: "发运登记 B", unique: false}, {title: "发运登记 C", unique: true},
  ]);
  assert.deepEqual(binding.windowChoices([window], ""), []);
});

test("a normalized Win32 control occupies its true share of the window diagram", () => {
  const {boxes, viewBox} = binding.controlDiagram([
    {...input, box: []}, {...input, box: [0.12, 0.40, 0.72, 0.05]},
    {...input, box: [0.6, 0.7, 0, 0.2]},
  ]);
  assert.deepEqual(boxes, [{x: 0.12, y: 0.40, w: 0.72, h: 0.05, i: 1}]);
  assert.equal(viewBox, "0 0 1 1");
});

test("pending handoffs stay attached to the original profile after a window change or restart", () => {
  const pending = {profile_id: "dispatch", window_title: "此前窗口", status: "SENDING"};
  assert.equal(binding.hasPending([pending], "dispatch"), true);
  assert.equal(binding.hasPending([{...pending, status: "MANUAL_DISCARDED"}], "dispatch"), false);
  assert.equal(binding.hasPending([pending], "dispatch-other"), false);
});
