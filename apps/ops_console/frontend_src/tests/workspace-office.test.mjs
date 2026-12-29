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
const { WorkspaceView, buildReportFromResult } = await server.ssrLoadModule("/src/components/WorkspaceView.tsx");
const { ExecutionReportModal, getStatusMeta } = await server.ssrLoadModule("/src/components/ExecutionReportModal.tsx");
const details = await server.ssrLoadModule("/src/components/WorkspaceDetails.tsx");
const {desktopFields} = await server.ssrLoadModule("/src/lib/desktop.ts");
test("monitored controls cannot enter the desktop input form", () => {
  const controls = [
    {control_type:"ComboBox",control_name:"测试场景",action:"read_text"},
    {control_type:"Edit",control_name:"未知用途",action:"read_text"},
    {control_type:"Edit",control_name:"发运单号",action:"set_text"},
  ];
  assert.deepEqual(desktopFields({controls}).map(f=>f.key), ["发运单号"]);
});
const markup = (component, props) => renderToStaticMarkup(createElement(component, props));
const content = html => html.replace(/<[^>]*>/g, "");
const profile_id = "dolibarr-erp-sync";
const run = {profile_id, app_type: "web", run_id: "r-20", status: "UNVERIFIED"};
const web = {profile_id, display_name: "ERP", is_builtin_demo: true, custom_fields: [], field_selectors: {}};
function workspace(props) {
  return markup(WorkspaceView, {
    lang:"en", selectedKind:"web", selectedProfileId:profile_id, webProfiles:[web],
    desktopProfiles:[], runs:[], roleStatuses:{}, feed:[], pendingInterrupts:[], ...props
  });
}

test("opening an unselected workspace never enables the first registered app", () => {
  for (const selectedProfileId of ["", "removed"]) {
    const html = workspace({selectedProfileId});
    assert.doesNotMatch(html, /<button[^>]*type="submit"/);
    assert.match(content(html), /Batch orders/);
  }
});

test("ERP and expense templates do not submit illustrative business values", () => {
  for (const id of [profile_id, "legacy-expense-portal"]) {
    const html = workspace({selectedProfileId:id,webProfiles:[{...web,profile_id:id}]});
    for (const name of ["ws-vendor", "ws-amount", "ws-tax"]) {
      const input = html.match(new RegExp('<input[^>]*id="' + name + '"[^>]*>'))?.[0] || "";
      assert.match(input, /required=""/);
      assert.match(input, /value=""/);
      assert.match(input, /placeholder="[^"]+"/);
    }
  }
});

test("workspace separates task and evidence while exposing browser defaults by name only", () => {
  const html = workspace({webProfiles:[{
    ...web, is_builtin_demo:false, reconcile_mode:"none", amount_field_key:"total",
    custom_fields:[{key:"total", label:"Total", field_type:"number", required:true}],
    native_post_defaults:{hidden_name:"never-display-value"}
  }]});
  assert.equal(html.match(/role="tab"/g)?.length, 5);
  assert.equal(html.match(/role="tabpanel"/g)?.length, 5);
  assert.match(content(html), /hidden_name/);
  assert.doesNotMatch(html, /never-display-value/);
  assert.match(content(html), /readback alone/i);
});

test("outbound count requires a scoped observation even when the envelope supplies a default zero", () => {
  function show(report, extra = {}) {
    const last_twin_verification = { ...run, outbound_prod_calls:0, verification_report:report, ...extra };
    return content(workspace({developerMode:true, runs:[run], overview:{ active_faults:[], last_twin_verification }}));
  }
  assert.match(show({outbound_prod_calls:0}), /Outbound calls\s*0/);
  assert.match(show({outbound_prod_calls:2}, {outbound_prod_calls:2}), /Outbound calls\s*2/);
  for (const value of [undefined, {}, {outbound_prod_calls:false}, {outbound_prod_calls:-1},
    {run_id:"other", outbound_prod_calls:0}]) {
    assert.doesNotMatch(show(value), /Outbound(?: calls)?[: ]+0|outbound_calls == 0/);
  }
  for (const extra of [{profile_id:"other"}, {app_type:"desktop"}, {run_id:"previous"}]) {
    assert.doesNotMatch(show({outbound_prod_calls:0}, extra), /Outbound(?: calls)?[: ]+0/);
  }
});

test("roles with no events have responsibilities and no synthetic activity", () => {
  const text = content(workspace({roleStatuses:{leader:"IDLE", auditor:"COMPLETED"}}));
  assert.doesNotMatch(text, /IDLE|COMPLETED|Outbound: 0/);
  assert.match(text, /No role events/i);
  const withEvent = content(workspace({roleStatuses:{scout:"RUNNING"},
    feed:[{id:"e", role:"scout", ts:"09:45", event_type:"scan", message:"scanned window"}]}));
  assert.match(withEvent, /scanned window/);
});

test("all loaded runs remain reachable and absent ledger amounts and latency stay unknown", () => {
  const runs = Array.from({length:30}, (_,i) => ({...run, run_id:"trace-" + i}));
  const text = content(workspace({runs, developerMode:true,
    ledger:{profile_id, available:true, erp_rows:[{vendor:"Vendor X"}, {amount:"0.001"}]}}));
  assert.match(text, /trace-29/);
  assert.equal(details.formatLedgerAmount("0.001", "en"), "0.001");
  assert.equal(details.formatLedgerAmount(undefined, "en"), "—");
  assert.doesNotMatch(text, /Vendor X|0\.001/);
  assert.doesNotMatch(text, /0ms|0 tok|0\.00(?!1)/);
});

test("desktop preflight and live execution are separate choices, preapproval is explicit", () => {
  const html = workspace({selectedKind:"desktop", selectedProfileId:"desk",
    desktopProfiles:[{profile_id:"desk", display_name:"Desk", controls:[]}]});
  assert.equal(html.match(/name="desktop-mode"/g)?.length, 2);
  assert.match(html, /name="desktop-mode" checked=""/);
  assert.doesNotMatch(html, /Pre-approve/i);
  assert.match(content(html), /requires review before writing/i);
  assert.match(content(html), /no fills/i);
});

test("execution report has dialog semantics and never counts an unreported step as OK", () => {
  const html = markup(ExecutionReportModal, {lang:"en", report:{
    ...run, step_timeline:[{intent:"Inspect"}], field_readbacks:[{key:"x", expected:"A", actual:""}]
  }});
  assert.match(html, /<dialog\b/);
  assert.doesNotMatch(content(html), /InspectOK|Mismatch/);
  assert.match(content(html), /InspectNot recorded/);
});

test("completed desktop action without a save receipt cannot be called a verified save", () => {
  const html = markup(ExecutionReportModal, {lang:"en", report:{
    app_type:"desktop", status:"COMPLETED", business_state:"COMPLETED", save_verified:false,
  }});
  assert.doesNotMatch(content(html), /Save verified/i);
});

for (const lang of ["zh","en"]) {
  const posted = lang === "zh" ? /已核实入账/ : /Posting verified/i;
  const unverified = lang === "zh" ? /待核实|仅有回执/ : /unverified|receipt only/i;
  const valid = {...run, status:"POSTED", business_state:"VERIFIED", evidence_level:"LEDGER", audit_status:"SEALED"};
  function rendered(report) {
    return [
      content(markup(ExecutionReportModal, {lang, report})),
      content(workspace({lang, runs:[report]})),
      content(markup(ExecutionReportModal, {lang, report:buildReportFromResult(report, {...run, app_name:"ERP"})})),
    ];
  }
  test("ledger evidence is required in both history and report " + lang, () => {
    for (const changes of [
      ...["NONE","UNKNOWN",undefined,"","DESKTOP_READBACK","RECEIPT_ONLY"].map(evidence_level => ({evidence_level})),
      {business_state:"UNVERIFIED"}, {audit_blocked:true},
      {evidence_v2:{business_state:"UNVERIFIED"}}, {evidence_v2:{evidence_level:"NONE"}},
      {status:"UNVERIFIED"}, {status:"RECONCILED", evidence_level:"NONE"},
    ]) {
      const report = {...valid, ...changes};
      assert.notEqual(getStatusMeta(report,lang).tone, "success", JSON.stringify(changes));
      for (const text of rendered(report)) {
        assert.doesNotMatch(text,posted);
        assert.match(text,unverified);
      }
    }
  });
  test("verified reconciliations and postings keep ledger proof separate from audit recovery " + lang, () => {
    for (const status of ["POSTED","RECONCILED"]) {
      for (const audit_status of ["SEALED","PENDING"]) {
        const report = {...valid,status,audit_status};
        assert.equal(getStatusMeta(report,lang).tone,audit_status === "PENDING" ? "warn" : "success");
        for (const text of rendered(report)) assert.match(text,posted);
      }
    }
  });
}

test("desktop save receipts do not override explicit conflicting evidence", () => {
  const complete = {app_type:"desktop", status:"COMPLETED", save_verified:true};
  for (const changes of [
    {business_state:"UNVERIFIED"}, {evidence_level:"NONE"}, {evidence_level:"LEDGER"},
    {audit_blocked:true}, {status:"UNVERIFIED",business_state:"COMPLETED"},
    {business_state:"COMPLETED",evidence_level:"DESKTOP_READBACK",save_verified:false},
  ]) {
    const report = {...complete, ...changes};
    assert.notEqual(getStatusMeta(report,"en").tone,"success",JSON.stringify(changes));
    assert.doesNotMatch(content(markup(ExecutionReportModal,{lang:"en",report})),/Save verified/i);
  }
  for (const report of [complete,{status:"COMPLETED",business_state:"COMPLETED",evidence_level:"DESKTOP_READBACK"}]) {
    assert.match(getStatusMeta(report,"en").label,/Save verified/i);
  }
});

test("desktop rescan carries the registered process and exact selected title, never overwrites a missing binding", () => {
  const profile = {profile_id:"desk", display_name:"Desk", controls:[], window_title_regex:"^FormLab$", executable_name:"Legacy.EXE"};
  const desktop = desktopProfile => workspace({selectedKind:"desktop", selectedProfileId:"desk", desktopProfiles:[desktopProfile]});
  for (const broken of [{...profile,executable_name:" "},{...profile,window_title_regex:""}]) {
    const html = desktop(broken);
    assert.match(content(html),/reconnect/i);
    assert.match(html,/data-testid="workspace-rediscover-desktop-btn"[^>]*disabled/);
    assert.equal(details.desktopRescanRequest(broken),null);
  }
  assert.deepEqual(details.desktopRescanRequest(profile), {
    profile_id:"desk", executable_name:"Legacy.EXE", title_regex:"^FormLab$", save_profile:true, capture_preview:true,
  });
});
