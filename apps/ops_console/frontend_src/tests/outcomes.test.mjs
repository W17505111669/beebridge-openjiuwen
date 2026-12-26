import { after, test } from "node:test";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const server = await createServer({
  root: fileURLToPath(new URL("../", import.meta.url)),
  configFile: false,
  server: { middlewareMode: true, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
});
after(() => server.close());
const { ExecutionReportModal } = await server.ssrLoadModule("/src/components/ExecutionReportModal.tsx");
const { InsightsView } = await server.ssrLoadModule("/src/components/InsightsView.tsx");
const { ApprovalsView } = await server.ssrLoadModule("/src/components/ApprovalsView.tsx");
const workspace = await server.ssrLoadModule("/src/components/WorkspaceView.tsx");
const { desktopRequest, changedDuplicateKeys } = await server.ssrLoadModule("/src/lib/desktop.ts");
const { workflowRequest, draftScopeChanged, exactTitle } = await server.ssrLoadModule("/src/lib/desktop.ts");

const control = (control_name, field_key, control_type = "Edit") => ({control_name, field_key, control_type});
const profile = {
  profile_id: "fl", display_name: "FormLab", window_title_regex: "FormLab",
  controls: [
    control("申请单号", "field_1"), control("01 1 行物料编码", "01_1"),
    control("Vendor", "field_2"), control("Vendor", "field_3"), control("备注", "field_4"),
    control("所属部门", "field_5", "ComboBox"), control("领用电脑", "btn_1", "CheckBox"),
    control("用工类型：全职", "btn_2", "RadioButton"), control("用工类型：实习", "btn_3", "RadioButton"),
    control("保存", "btn_4", "Button")
  ],
};
function request(values, custom = []) {
  return desktopRequest(profile, "保存", values, custom, true, true, "zh");
}

function desktopMarkup(controls, lang = "zh") {
  return renderToStaticMarkup(createElement(workspace.WorkspaceView, {
    lang, selectedKind: "desktop", selectedProfileId: "fl", desktopProfiles: [{ ...profile, controls }],
    webProfiles: [], roleStatuses: {}, feed: [], pendingInterrupts: [], runs: []
  }));
}

test("multiline edits use a labelled textarea while ordinary fields stay single-line", () => {
  const html = desktopMarkup([
    { ...control("检验备注", "notes"), multiline: true },
    { ...control("样本编号", "sample"), multiline: false },
  ]);
  assert.ok(html.includes('for="desk-notes"'));
  assert.ok(/<textarea[^>]*id="desk-notes"[^>]*placeholder="填写 检验备注\.\.\."/.test(html));
  assert.ok(/<input[^>]*id="desk-sample"/.test(html));
  assert.equal(html.match(/清空<\/label>/g)?.length, 2);
});

test("desktop requests keep line breaks and significant whitespace including whitespace-only text", () => {
  const form = { ...profile, controls: [
    { ...control("检验备注", "notes"), multiline: true },
    control("样本编号", "sample"), control("编码", "code")
  ] };
  const params = values => desktopRequest(form, "保存", values, [], false, false, "zh").params;
  assert.deepEqual(params({ 检验备注:" 第一行\n\n第二行 \n", 样本编号:" A-1 ", 编码:"  " }),
    { 检验备注:" 第一行\n\n第二行 \n", 样本编号:" A-1 ", 编码:"  " });
  assert.deepEqual(params({ 检验备注:null }), { 检验备注:"" });
  assert.deepEqual(params({ 检验备注:"" }), {});
});

test("desktop forms warn about position-dependent duplicate labels only when present", () => {
  const fields = [control("收件人", "first"), control("收件人", "second")];
  assert.ok(/同名字段.*重新识别.*核对/.test(desktopMarkup(fields)));
  assert.ok(/re-scan.*verify/i.test(desktopMarkup(fields, "en")));
  assert.ok(!desktopMarkup(fields.slice(0, 1)).includes("同名字段"));
});

const recipients = (ids) => ({ ...profile, controls: [
  control("订单号", "order"),
  ...ids.map((automation_id, i) => ({ ...control("收件人", "field_" + i), automation_id })),
  control("电话", "phone1"), control("电话", "phone2"),
] });

test("a rescan invalidates every occurrence in a reordered or replaced duplicate group", () => {
  const before = recipients(["delivery", "return"]);
  for (const after of [["return", "delivery"], ["delivery", "other"], ["delivery"]]) {
    assert.deepEqual([...changedDuplicateKeys(before, recipients(after))], ["收件人", "收件人#2"]);
  }
  assert.deepEqual([...changedDuplicateKeys(recipients(["delivery"]), before)], ["收件人", "收件人#2"]);
});

test("polling the same desktop bindings leaves all drafts intact", () => {
  const before = recipients(["delivery", "return"]);
  const after = { ...recipients(["delivery", "return"]), notes: "refreshed" };
  assert.equal(changedDuplicateKeys(before, after).size, 0);
});

test("desktop form renders canonical labels, options, preflight and traceable history", () => {
  const html = renderToStaticMarkup(createElement(workspace.WorkspaceView, {
    lang: "zh", selectedKind: "desktop", selectedProfileId: "fl", desktopProfiles: [profile],
    webProfiles: [], roleStatuses: {}, feed: [], pendingInterrupts: [],
    runs: [{app_type:"desktop", status:"AWAITING_CONFIRMATION", business_id:"000042", run_id:"desk-3"}]
  }));
  for (const label of ["填写 1行物料编码", "填写 Vendor#2", "用工类型", "实习", "领用电脑", "预检", "000042", "desk-3", "弹窗"]) {
    assert.ok(html.includes(label), label);
  }
  assert.doesNotMatch(html, /弹窗校验回读后点 Cancel/);
});

test("desktop request preserves identifiers, row labels, duplicate fields and option values", () => {
  const result = request({
    申请单号: "987654321012345678", "1行物料编码": "000042", Vendor:" A ", "Vendor#2":"B", 备注:"",
    所属部门:"销售部", 领用电脑:"false", 用工类型:"实习", stale:"not in profile"
  }, [{key:"资产编号",value:"00123"}]);
  assert.deepEqual(result.params, {
    申请单号:"987654321012345678", "1行物料编码":"000042", Vendor:" A ", "Vendor#2":"B",
    所属部门:"销售部", 领用电脑:false, 用工类型:"实习", 资产编号:"00123"
  });
  assert.equal(result.approved, false);
  assert.equal(result.dry_run_dialog_cancel, true);
});

test("untouched blank fields are omitted and explicit clear sends an empty string", () => {
  assert.deepEqual(request({Vendor: "", 备注:null}).params, {备注:""});
});

test("custom parameters cannot silently replace a discovered value", () => {
  assert.throws(() => request({Vendor:"A"}, [{key:"Vendor", value:"B"}]), /Vendor/);
});

test("desktop report distinguishes the save receipt, preflight, pending dialog, approval and refusal", () => {
  for (const [status, zh, en] of [
    ["DRY_RUN", /预检.*未.*写入/, /preflight.*no.*write/i],
    ["AWAITING_CONFIRMATION", /弹窗/, /dialog/i],
    ["PENDING_APPROVAL", /审批/, /approval/i],
    ["UNVERIFIED", /待核实/, /unverified/i],
    ["COMPLETED", /已核实/, /verified/i],
    ["FAILED", /拒收/, /rejected/i],
  ]) {
    const report = {app_type:"desktop", status, save_verified:status==="COMPLETED", business_id:"000042", run_id:"r-99", idempotency_key:"DSK-r-99"};
    const text = reportText(report, "zh");
    assert.match(text, zh);
    assert.match(reportText(report), en);
    assert.match(text, /业务单号.*000042/);
    assert.match(text, /运行编号.*r-99/);
    assert.match(text, /DSK-r-99/);
  }
});

test("desktop audit keeps the business ID separate from the run and key", () => {
  const bundles = [{ business_id:"000042", run_id:"run-33", idempotency_key:"DSK-33", outcome:"UNVERIFIED" }];
  const html = renderToStaticMarkup(createElement(InsightsView, { lang:"zh", bundles, auditValid:true }));
  for (const id of ["000042","run-33","DSK-33"]) assert.ok(html.includes(id), id);
});

test("desktop approvals identify the business record before the operator decides", () => {
  const pending = [{
    payload:{app_type:"desktop", business_id:"000042", goal:"保存"}, run_id:"run-33",
    idempotency_key:"DSK-33", interrupt_id:"int-99"
  }];
  const html = renderToStaticMarkup(createElement(ApprovalsView, { lang:"zh", pending }));
  for (const id of ["业务单号","000042","run-33","DSK-33"]) assert.ok(html.includes(id), id);
});

test("legacy desktop completion does not imply verified saving, including when every input matched", () => {
  const old = { app_type:"desktop", status:"COMPLETED", button_clicked:"保存", readback_verified:{Vendor:true} };
  assert.match(reportText(old, "zh"), /保存.*待核实/);
  assert.doesNotMatch(reportText(old, "zh"), /已核实保存/);
  assert.match(reportText({...old, business_id:"000042", save_verified:false}, "zh"), /保存.*待核实/);
  assert.match(reportText({...old, business_id:"", save_verified:true}, "zh"), /已核实/);
});

test("desktop reports flag failed and absent readbacks without inventing actual values", () => {
  const text = reportText({
    app_type:"desktop", status:"INPUT_UNVERIFIED", fields_updated:{Vendor:"A", 备注:""},
    readback_verified:{Vendor:false, 申请单号:true}, suggestions:["供应商"]
  }, "zh");
  for (const label of ["Vendor", "不一致", "备注", "未核验", "申请单号", "供应商"]) assert.ok(text.includes(label), text);
});

function reportText(report, lang = "en") {
  return renderToStaticMarkup(createElement(ExecutionReportModal, { report, lang })).replace(/<[^>]*>/g, "");
}

test("partial observations appear once and are not contradicted by an empty receipt", () => {
  const row = {field:"付款单号",attempted:true,changed:true,verified:true};
  const report = {app_type:"desktop", status:"INPUT_UNVERIFIED", field_observations:[row],fields_updated:{}};
  for (const detail of [report, {...report, workflow_steps:[report]}]) {
    const zh = reportText(detail, "zh");
    assert.equal(zh.split("输入经过与回读").length, 2);
    assert.ok(zh.includes("已观察到变化"));
    assert.doesNotMatch(zh, /无法据此判断窗口/);
    const en = reportText(detail);
    assert.equal(en.split("Input attempts and readbacks").length, 2);
    assert.doesNotMatch(en, /No per-field readback/);
  }
});

test("step outcomes and window guards are distinct from save receipts in both languages", () => {
  for (const [status, zh, en] of [
    ["WINDOW_AMBIGUOUS", /唯一/, /unique/i], ["WINDOW_BLOCKED", /禁用|弹窗/, /dialog/i],
    ["WINDOW_CHANGED", /变化|更换/, /changed/i], ["WINDOW_OPENED", /打开/, /opened/i],
    ["NAVIGATED", /翻页|切换/, /navigated/i], ["BACKFILLED", /回填/, /backfill/i],
    ["CANCELLED", /取消/, /cancelled/i],
  ]) {
    const result = {status, app_type:"desktop", active_page:"Page-2", next_window:"Win-B", business_id:"0001"};
    const text = reportText(result, "zh");
    assert.match(text, zh);
    assert.match(reportText(result), en);
    assert.doesNotMatch(text, /已保存|已核实保存/);
    for (const value of ["Page-2", "Win-B", "0001"]) assert.ok(text.includes(value));
  }
});

test("window suggestions are literal titles and require explicit disambiguation", () => {
  const title = "Ware.house + [A] (new)";
  assert.ok(reportText({status:"WINDOW_AMBIGUOUS", app_type:"desktop", suggestions:[title]}).includes(title));
  assert.match(title, new RegExp(exactTitle(title)));
  assert.doesNotMatch(title + " copy", new RegExp(exactTitle(title)));
});

test("desktop drafts survive polling but not a page or live field identity change", () => {
  const first = {...profile, controls:[{...control("联系人","person"), automation_id:"21"}]};
  assert.equal(draftScopeChanged(first, {...first, notes:"poll"}), false);
  assert.equal(draftScopeChanged({...first,active_page:"A"}, {...first,active_page:"B"}), true);
  assert.equal(draftScopeChanged(first, {...first,controls:[{...first.controls[0],automation_id:"13"}]}), true);
  assert.equal(draftScopeChanged(first, {...first,controls:[...first.controls,control("日期","date")]}), true);
});

test("workflow preview uses the selected target and keeps each explicit step separate", () => {
  const steps = [
    {target:"current", page:"销售",goal:"下一页",params:{"联系人":"甲","编号":"00012"}},
    {target:"current", page:"交付",goal:"保存",params:{"联系人":"乙","自提":true}},
  ];
  const body = workflowRequest(profile, JSON.stringify(steps), true, "zh");
  assert.deepEqual(body, {profile_id:"fl",title_regex:"FormLab",dry_run_dialog_cancel:true,steps});
  const html = desktopMarkup(profile.controls);
  assert.match(html,/分步执行/);
  assert.deepEqual(workflowRequest(profile,'[{"goal":"打开"}]',false,"en").steps,
    [{target:"current", goal:"打开", params:{}}]);
  const text = reportText({status:"COMPLETED",save_verified:true,app_type:"desktop",workflow_steps:[
    {status:"NAVIGATED",goal:"下一页",run_id:"sub-run",active_page:"销售",window_title:"Main",message:"ok"},
    {status:"COMPLETED",save_verified:true,goal:"保存",run_id:"sub-end",business_id:"00012"},
  ]}, "zh");
  for (const label of ["sub-run","sub-end","销售","Main","00012","下一页","已核实"]) assert.ok(text.includes(label));
});

test("workflow targets are balanced and duplicate JSON keys never silently overwrite inputs", () => {
  const body = workflowRequest(profile,'[{"goal":"登记"},{"target":"child","goal":"回填"},{"target":"parent","goal":"保存"}]',true,"zh");
  assert.deepEqual(body.steps.map(step => step.target), ["current","child","parent"]);
  for (const text of [
    '[{"goal":"打开"},{"target":"parent","goal":"保存"}]',
    '[{"goal":"下一页","page":"签约","params":{"签约::客户":"A"}}]',
    '[{"goal":"下一页","params":{"联系人":"甲","联系人":"乙"}}]',
    '[{"goal":"下一页","goal":"保存"}]',
    JSON.stringify([{goal:"A".repeat(301)}]),JSON.stringify([{goal:"保存",page:"B".repeat(201)}]),
  ]) assert.throws(() => workflowRequest(profile,text,false,"en"));
});

test("invalid workflow input never becomes a dispatchable body", () => {
  const first = {target:"current",goal:"打开",params:{}};
  for (const list of [[], {}, [{...first,target:"child"},first], [first,{...first,target:"other"}],
    [first,{...first,goal:" "}], [first,{...first,params:{金额:123}}], [first,{...first,approved:true}],
    [first,{...first,page:" "}], [first,{...first,params:{联系人:null}}]]) {
    assert.throws(() => workflowRequest(profile,JSON.stringify(list),false,"zh"), /步骤|步/);
  }
});

test("HTTP 500 with a successful field readback asks for verification before retrying", () => {
  const text = reportText({
    status: "UNVERIFIED", write_http: 500,
    field_readbacks: [{ key: "a", matched: true, expected: "1", actual: "1", selector: "#a", action: "fill" }],
  });
  assert.match(text, /unverified/i);
  assert.match(text, /before retrying/i);
  assert.match(text, /HTTP 500/);
  assert.doesNotMatch(text, /posted/i);
});

test("approval results distinguish a decision from posting or voiding an order", () => {
  const text = reportText({status:"REJECTED_BLOCKED", root_run_id:"root-01", interrupt_id:"int-01",
    decision:"REJECT", idempotency_key:"B", amount:63000}, "zh");
  for (const item of ["提交前已驳回", "root-01", "int-01", "63,000.00"]) assert.ok(text.includes(item), text);
  assert.doesNotMatch(text, /已作废|已提交入账/);
  assert.match(reportText({ status:"APPROVED_NOT_EXECUTED" }), /approved.+not executed/i);
  assert.match(reportText({ status:"REVIEW_REQUIRED" }), /review required/i);
});

test("only explicit rejection is labelled as such", () => {
  assert.match(reportText({ status: "FAILED", reconcile_checks: { rejected: true } }, "zh"), /拒收/);
  assert.doesNotMatch(reportText({ status: "FAILED" }, "zh"), /拒收/);
});

test("unconfirmed desktop input explicitly stops saving", () => {
  assert.match(reportText({ status: "INPUT_UNVERIFIED", app_type: "desktop" }, "zh"), /已停止保存/);
  assert.match(reportText({ status: "INPUT_UNVERIFIED", app_type: "desktop" }), /save stopped/i);
});

test("audit view distinguishes missing verification from zero", () => {
  const bundles = [
    { outcome: "UNVERIFIED", reconciliation_rate: null },
    { outcome: "FAILED", reconciliation_rate: 0 },
  ];
  const html = renderToStaticMarkup(createElement(InsightsView, { lang: "zh", bundles, auditValid: true }));
  assert.match(html, /未核验/);
  assert.match(html, /UNVERIFIED/);
  assert.equal(html.match(/0\.00/g)?.length, 1);
});

// Run the real SSR components. A live ledger must not hide run-specific evidence.
for (const lang of ["zh", "en"]) {
  const zh = lang === "zh";
  for (const [status, business_state, evidence_level, twin_state, audit_status, labels] of [
    ["POSTED", "VERIFIED", "LEDGER", "NOT_RUN", "SEALED",
     zh ? ["已核实入账", "未运行", "已存证"] : ["Posting verified", "Not run", "Sealed"]],
    ["POSTED", "UNVERIFIED", "RECEIPT_ONLY", "NOT_RUN", "SEALED",
     zh ? ["仅有回执", "未运行", "已存证"] : ["Receipt only", "Not run", "Sealed"]],
    ["FAILED", "FAILED", "NONE", "VERIFIED", "SEALED",
     zh ? ["失败", "通过 3/3", "已存证"] : ["Failed", "Passed 3/3", "Sealed"]],
    ["POSTED", "VERIFIED", "LEDGER", "NOT_RUN", "PENDING",
     zh ? ["已核实入账", "未运行", "待补存"] : ["Posting verified", "Not run", "Pending recovery"]],
    ["POSTED", undefined, undefined, undefined, undefined,
     zh ? ["未记录"] : ["Not recorded"]],
  ]) {
    test(`audit facts ${lang} ${business_state} ${audit_status}`, () => {
      const profile_id = "dolibarr-erp-sync";
      const row = {app_type:"web", profile_id, run_id:"offline-01", status, business_state,
                   evidence_level, twin_state, audit_status};
      const history = renderToStaticMarkup(createElement(workspace.WorkspaceView, {
        lang, selectedKind:"web", selectedProfileId:profile_id, desktopProfiles:[], webProfiles:[],
        roleStatuses:{}, feed:[], pendingInterrupts:[], runs:[row], ledger:{rows:[]}
      })).replace(/<[^>]*>/g,"");
      for (const text of [reportText(row, lang), history]) {
        for (const label of [...labels, zh ? "网页孪生" : "Web twin", zh ? "审计" : "Audit"]) {
          assert.ok(text.includes(label), "Missing " + label);
        }
        if (business_state !== "VERIFIED") assert.doesNotMatch(text, /已提交入账|已核实入账|Posted|Posting verified/);
      }
      const immediate = workspace.buildReportFromResult(row, {profile_id, app_type:"web", app_name:"Demo"});
      for (const label of labels) assert.ok(reportText(immediate, lang).includes(label), label);
    });
  }
}

test("blocked ERP attempts do not claim pending evidence for their own run", () => {
  const row = {app_type:"web", status:"REVIEW_REQUIRED", audit_status:"PENDING", audit_blocked:true};
  assert.match(reportText(row, "zh"), /本次未执行/);
  assert.doesNotMatch(reportText(row, "zh"), /待补存/);
  assert.match(reportText(row), /This run was blocked/);
  assert.doesNotMatch(reportText(row), /Pending recovery/);
});

for (const lang of ["zh", "en"]) {
  const zh = lang === "zh";
  const profile_id = "dolibarr-erp-sync";
  const props = {
    lang, selectedKind:"web", selectedProfileId:profile_id, desktopProfiles:[], roleStatuses:{},
    webProfiles:[{profile_id,display_name:"Demo",custom_fields:[],field_selectors:{},is_builtin_demo:true}],
    feed:[], pendingInterrupts:[], runs:[], ledger:{rows:[]}
  };
  function render(row) {
    return renderToStaticMarkup(createElement(workspace.WorkspaceView, {...props, runs:row ? [row] : []}));
  }
  test("explicit ERP key required " + lang, () => {
    const html = render();
    assert.match(html, zh ? /单号（必填）/ : /reference \(required\)/i);
    assert.doesNotMatch(html, /AUTO BB-KEY|留空自动生成/);
    assert.match(html, /<input[^>]*(?:required=""[^>]*placeholder="BB-KEY"|placeholder="BB-KEY"[^>]*required="")/);
  });
  const observed = {target:"erp", source:"https://erp.invalid", rowid:"7", status:"VOIDED",
                    read_at:"2026-12-24T03:10:00+00:00"};
  const make = targets => ({status:"ROLLED_BACK", business_state:"ROLLED_BACK", evidence_level:"LEDGER",
    audit_status:"SEALED", run_id:"review", profile_id, app_type:"web", evidence_v2:{
      business_state:"ROLLED_BACK", evidence_refs:{compensation:{original_run_id:"run-original",targets}}}});
  test("unproven rollback stays unverified in history and report " + lang, () => {
    for (const row of [{status:"VOIDED"}, {status:"ROLLED_BACK"}, make([]),
        make([{...observed, read_at:""}]), make([observed,{...observed, status:"POSTED"}])]) {
      for (const text of [reportText(row, lang), render(row).replace(/<[^>]*>/g,"")]) {
        assert.match(text, zh ? /冲销待核实/ : /rollback unverified/i);
        assert.doesNotMatch(text, /已安全回滚|已回滚|Rolled back/i);
      }
    }
  });
  test("audit bundles distinguish verified and unsupported rollbacks " + lang, () => {
    const facts = {...make([observed]).evidence_v2, evidence_level:"LEDGER"};
    function audit(evidence_v2, auditValid = true) {
      const bundles = [{outcome:"ROLLED_BACK", evidence_v2, reconciliation_rate:0}];
      return renderToStaticMarkup(createElement(InsightsView, {lang, bundles, auditValid})).replace(/<[^>]*>/g,"");
    }
    for (const text of [audit(undefined), audit(facts, false)]) {
      assert.match(text, zh ? /冲销待核实/ : /rollback unverified/i);
      assert.doesNotMatch(text, /已回滚|Rolled back|ROLLED_BACK/i);
    }
    const verified = audit(facts);
    for (const term of ["run-original", "erp.invalid", "#7", "VOIDED", observed.read_at]) {
      assert.ok(verified.includes(term), term);
    }
  });
  test("verified rollback includes every ledger and read time " + lang, () => {
    const row = make([observed,{...observed, target:"treasury", source:"https://treasury.invalid", rowid:"9"}]);
    const text = reportText(row, lang);
    for (const term of [zh ? "已回滚" : "Rolled back","run-original","erp.invalid","treasury.invalid",
                        "VOIDED",observed.read_at,"#7","#9"]) assert.ok(text.includes(term),term);
  });
}
