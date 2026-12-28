import {after, test} from "node:test";
import assert from "node:assert/strict";
import {fileURLToPath} from "node:url";
import {createElement} from "react";
import {renderToStaticMarkup} from "react-dom/server";
import {createServer} from "vite";

const server = await createServer({
  root:fileURLToPath(new URL("../", import.meta.url)), configFile:false,
  server:{middlewareMode:true, hmr:false, watch:null}, optimizeDeps:{noDiscovery:true},
});
after(() => server.close());
const {WorkspaceView, buildReportFromResult, withReviewOutcome} = await server.ssrLoadModule("/src/components/WorkspaceView.tsx");
const {ExecutionReportModal, getStatusMeta} = await server.ssrLoadModule("/src/components/ExecutionReportModal.tsx");
const {desktopRequest, currentWindow, windowIdentity, selectableWindow, draftScopeChanged, discoveryTarget,
  receiptButton, importDesktopValues, liveDesktopFields} = await server.ssrLoadModule("/src/lib/desktop.ts");
const {desktopRescanRequest} = await server.ssrLoadModule("/src/components/WorkspaceDetails.tsx");
const {api} = await server.ssrLoadModule("/src/lib/api.ts");
const action_id = "abcdef0123456789".repeat(2);
const profile = {profile_id:"desk", display_name:"Desk", controls:[]};
const meta = {app_type:"desktop", profile_id:"desk", app_name:"Desk"};
const fill = {...meta, run_id:"original", status:"AWAITING_SAVE", review_action_id:action_id};
const render = (component, props) => renderToStaticMarkup(createElement(component, props));
const report = (row, lang="zh") => render(ExecutionReportModal, {report:row, lang});
const workspace = (row, lang="zh") => render(WorkspaceView, {
  lang, selectedKind:"desktop", selectedProfileId:"desk", desktopProfiles:[profile],
  webProfiles:[], roleStatuses:{}, feed:[], pendingInterrupts:[], runs:[row],
});
function button(html, label, enabled) {
  const tag = html.match(new RegExp(`<button([^>]*)>${label}</button>`));
  assert.ok(tag, `Missing button ${label}`);
  assert.equal(/\bdisabled=/.test(tag[1]), !enabled, label);
}

test("direct and wrapped desktop reports keep the review link and start with read-only checks", () => {
  for (const raw of [fill, {execution_result:fill}, {result:fill}]) {
    const mapped = buildReportFromResult(raw, meta);
    assert.equal(mapped.review_action_id, action_id);
    assert.equal(getStatusMeta(mapped, "zh").tone, "warn");
    const html = report(mapped);
    button(html, "重新查账", true);
    button(html, "确认已保存", false);
    button(html, "确认未保存并结束任务", false);
    assert.match(html, /先在目标.*放弃.*草稿/);
    assert.doesNotMatch(html, /已核实保存|冻结/);
    assert.match(report(mapped, "en"), /check ledger again/i);
  }
});

test("only desktop reports with a valid linked action can review an earlier fill", () => {
  const blocked = {...fill, status:"REVIEW_REQUIRED", run_id:"retry", audit_blocked:true, audit_status:"PENDING"};
  const html = report(blocked);
  button(html, "重新查账", true);
  assert.match(html, /本次未执行.*上次/);
  assert.doesNotMatch(html, /冻结/);
  for (const row of [{...blocked, app_type:"web"}, ...[null, undefined, [action_id], " ", action_id.slice(1),
    action_id.toUpperCase(), action_id + "0"].map(review_action_id => ({...blocked, review_action_id}))]) {
    assert.doesNotMatch(report(row), /重新查账|确认已保存|确认未保存并结束任务/);
    assert.equal(buildReportFromResult(row, row).review_action_id, undefined);
  }
});

test("desktop history and the report distinguish awaiting, recorded and unverified saves", () => {
  for (const [status, save_verified, zh, en] of [
    ["AWAITING_SAVE", false, /已填写.*待.*手动保存/, /filled.*manual save/i],
    ["SAVED", true, /已确认保存/, /save confirmed/i],
    ["SAVED", false, /保存待核实/, /save unverified/i],
    ["NOT_SAVED", false, /已确认未保存/, /confirmed unsaved/i],
  ]) {
    const row = {...fill, status, save_verified};
    for (const show of [report, workspace]) {
      assert.match(show(row), zh);
      assert.match(show(row, "en"), en);
    }
  }
});

test("a blank desktop goal explains fill only and keeps the custom business reference available", () => {
  assert.match(workspace(fill), /只填.*不.*保存/);
  assert.match(workspace(fill, "en"), /fill only/i);
  assert.match(workspace(fill), /business_ref/);
  const body = desktopRequest(profile, "  ", {}, [{key:"business_ref", value:"00123"}], false, false, "zh");
  assert.equal(body.goal, "");
  assert.deepEqual(body.params, {business_ref:"00123"});
});

test("an exact window selection survives a refresh only with the same process, handle, title and pin", () => {
  const first = {title:"Order [1]", suggested_regex:".*Order.*", process_name:"billing.exe",
    pid:100, hwnd:10, window_pin:"a".repeat(64)};
  const second = {...first, hwnd:11, window_pin:"b".repeat(64)};
  const copy = {...second};
  const anonymous = {...first,window_pin:undefined};
  assert.equal(selectableWindow(first,[first, second]),true);
  assert.equal(selectableWindow(anonymous,[anonymous,second]),false);
  assert.equal(selectableWindow(anonymous,[anonymous]),true);
  assert.equal(currentWindow(second, [first, copy]), copy);
  assert.match(windowIdentity(second), /PID 100.*HWND 11/);
  for (const change of [{hwnd:12}, {pid:200}, {title:"Order [2]"}, {window_pin:first.window_pin}, {window_pin:undefined}]) {
    assert.equal(currentWindow(second, [first, {...second,...change}]), undefined);
  }
  assert.deepEqual(discoveryTarget(second.suggested_regex, second.process_name, second), {
    title_regex:second.suggested_regex, executable_name:second.process_name, window_pin:second.window_pin,
  });
  assert.deepEqual(discoveryTarget("  ^Order$  ", " Other.exe "), {title_regex:"^Order$", executable_name:"Other.exe"});
  const saved = {...profile, window_title_regex:".*Order.*", executable_name:"Billing.EXE", window_binding:"old"};
  assert.deepEqual(desktopRescanRequest(saved, second), {
    profile_id:"desk", executable_name:"Billing.EXE", title_regex:"^Order \\[1\\]$",
    save_profile:true, capture_preview:true, window_pin:second.window_pin,
  });
  assert.equal(desktopRescanRequest(saved, {...second,process_name:"Other.exe"}), null);
  assert.equal(draftScopeChanged(saved, {...saved,window_binding:"new"}), true);
});

test("auto save is opt-in for a blank goal and one entry, with a separate explicit new form request", async t => {
  const html = workspace(fill);
  assert.match(html, /自动生成.*business_ref/);
  assert.match(html, /自动保存并核账/);
  const checkbox = html.match(/<input[^>]*id="desk-auto-save"[^>]*>/)?.[0];
  assert.ok(checkbox);
  assert.doesNotMatch(checkbox, /checked/);
  assert.match(html, /新建空白表单/);
  const make = (goal, preview, save) => desktopRequest(profile,goal,{},[{key:"Name", value:"A"}],preview,false,"zh",save);
  for (const preview of [true,false]) {
    assert.equal(make("",preview).auto_save,undefined);
    assert.equal(make("Save",preview,true).auto_save,undefined);
    const body = make("  ",preview,true);
    assert.equal(body.auto_save,true);
    assert.equal(body.dismiss_save_notice,undefined);
    const notice = (goal, save) => desktopRequest(profile,goal,{},[],preview,false,"zh",save,true);
    assert.equal(notice("",true).dismiss_save_notice,true);
    assert.equal(notice("Save",true).dismiss_save_notice,undefined);
    assert.equal(notice("",false).dismiss_save_notice,undefined);
    assert.equal(body.dry_run_dialog_cancel,preview);
    assert.deepEqual(body.params,{Name:"A"});
  }
  const save = desktopRequest(profile,"",{},[{key:"Name", value:"A"}],false,true,"zh",true);
  assert.equal(save.approved,false);
  const posts = [];
  t.mock.method(globalThis, "fetch", async (path, opts) => {
    posts.push([path, opts.method, JSON.parse(opts.body)]);
    return Response.json({status:"READY", message:"Ready"});
  });
  await api.newDesktopForm("desk","^Order$");
  assert.deepEqual(posts, [["/api/desktop/new-form","POST",{profile_id:"desk", title_regex:"^Order$"}]]);
});

test("search-only startup explains how to open a record, without suggesting search as data", () => {
  const controls = [
    {control_type:"Edit",control_name:"Search",field_key:"search",action:"set_text"},
    {control_type:"Button",control_name:"New",field_key:"create",action:"click"},
  ];
  const html = render(WorkspaceView, {lang:"zh", selectedKind:"desktop", selectedProfileId:"desk",
    desktopProfiles:[{...profile,controls}],webProfiles:[],roleStatuses:{},feed:[],pendingInterrupts:[],runs:[]});
  assert.match(html,/当前只有搜索框可用/);
  assert.match(html,/搜索条件，录入时留空/);
});

test("report distinguishes measured agent decisions from an invalid reply",()=>{
  const html = render(ExecutionReportModal,{lang:"zh",report:{...fill,step_timeline:[
    {step:"desktop_agent",intent:"织网蜂",status:"LLM",detail:"检查字段绑定",model:"local",ms:82},
    {step:"desktop_agent",intent:"守卫蜂",status:"invalid",detail:"回答不符合限定动作",ms:31}
  ]}});
  assert.match(html,/模型有效回答 1 \/ 2/);
  assert.match(html,/检查字段绑定/);
  assert.match(html,/回答不符合限定动作/);
});
test("an incomplete combo stays a selector and cannot be mistaken for free text", () => {
  const controls = [{control_type:"ComboBox",control_name:"区域",field_key:"area",action:"set_text"}];
  const html = render(WorkspaceView,{lang:"zh",selectedKind:"desktop",selectedProfileId:"desk",
    desktopProfiles:[{...profile,controls}],webProfiles:[],roleStatuses:{},feed:[],pendingInterrupts:[],runs:[]});
  assert.match(html,/<select id="desk-area"[^>]*disabled/);
  assert.doesNotMatch(html,/<input id="desk-area"/);
});
test("missing ledger does not accuse the user of missing inputs",()=>{
  const label = getStatusMeta({...meta,status:"INPUT_UNVERIFIED",dry_run_dialog_cancel:true,
    summary:"未找到能核对全部录入值的独立台账，未提交。"},"zh").label;
  assert.match(label,/台账/);
  assert.doesNotMatch(label,/字段未核实/);
});

test("catalog choices are presented as actual selections and never defaulted", () => {
  const controls = [{control_type:"ComboBox",control_name:"Active",field_key:"active",
    action:"set_text",options:["Yes","No"]}];
  const html = render(WorkspaceView, {lang:"zh", selectedKind:"desktop", selectedProfileId:"desk",
    desktopProfiles:[{...profile,controls}],webProfiles:[],roleStatuses:{},feed:[],pendingInterrupts:[],runs:[]});
  assert.match(html,/<select id="desk-active"[^>]*>.*未指定.*value="Yes".*value="No"/);
});

test("live dropdown data stays local to the active window and is never copied into the profile", () => {
  const sheet = {...profile,controls:[{field_key:"kind",control_type:"ComboBox",control_name:"品类",action:"set_text"}]};
  const entry = {key:"kind",source:"Win32",complete:true,current:"乙",options:["甲","乙","丙"]};
  const [field] = liveDesktopFields(sheet,[entry]);
  assert.deepEqual(field.options,["甲","乙","丙"]);
  assert.equal(sheet.controls[0].options,undefined);
  assert.deepEqual(desktopRequest(sheet,"",{},[],true,false,"zh").params,{});
  for (const change of [{key:"another"},{complete:false},{options:["错","错"]},{current:"unknown"}]) {
    assert.deepEqual(liveDesktopFields(sheet,[{...entry,...change}])[0].options,[]);
  }
});

test("one explicit receipt request contains the exact selected button, never auto-save or approval", () => {
  const sheet={...profile,controls:[{field_key:"s",control_type:"Button",control_name:"保存单据",action:"click"}]};
  const make=goal=>desktopRequest(sheet,goal,{},[{key:"单号",value:"0009"}],false,true,"zh",false,true,true);
  const data=make("保存单据");
  assert.equal(data.save_with_receipt,true);
  assert.equal(data.approved,false);
  assert.equal(data.dismiss_save_notice,undefined);
  assert.equal(data.auto_save,undefined);
  assert.throws(()=>make("保存"));
});

test("live choice request is scoped to an existing binding and forbids caches", async t => {
  const calls=[];
  t.mock.method(globalThis,"fetch", async (path,opts)=>{
    calls.push({path,body:JSON.parse(opts.body),cache:opts.cache});
    return Response.json({choices:[],access:{registered:false}});
  });
  await api.liveDesktopChoices("demo","bound");
  assert.deepEqual(calls,[{path:"/api/desktop/choices",cache:"no-store",body:{profile_id:"demo",window_binding:"bound"}}]);
});

test("a later confirmed save explains the earlier pre-save snapshot", () => {
  const text = "已尝试填写字段，未点击按钮或菜单，保存结果未核实。";
  const row = {...fill,status:"SAVED",save_verified:true,save_attempted:true,
               step_timeline:[{step:"verify_target",status:"UNVERIFIED",detail:text}]};
  assert.doesNotMatch(report(row),/未点击按钮或菜单/);
  assert.match(report(row),/保存前的字段回读/);
});

test("desktop questions cannot submit the underlying task or ship values", async t=>{
  const html=workspace(fill);
  assert.match(html,/询问当前状态/);
  assert.match(html,/辅助识别/);
  const sent=[];
  t.mock.method(globalThis,"fetch",async(path,opts)=>{
    sent.push([path,JSON.parse(opts.body)]);
    return Response.json({source:"rules",answer:"本机诊断"});
  });
  await api.askDesktop({profile_id:"demo",window_binding:"bound",run_id:"rid",question:"什么原因",provided:["vendor"],allow_remote:false});
  assert.deepEqual(sent,[["/api/desktop/ask",{profile_id:"demo",window_binding:"bound",run_id:"rid",question:"什么原因",provided:["vendor"],allow_remote:false}]]);
});

test("API discovery inspects the document without enabling any operation",async t=>{
  const html=workspace(fill);
  assert.match(html,/识别业务 API/);
  const calls=[];
  t.mock.method(globalThis,"fetch",async(path,opts)=>{
    calls.push([path,JSON.parse(opts.body)]);
    return Response.json({candidates:[]});
  });
  await api.inspectDesktopApi("demo","bound",'{"openapi":"3.0.3"}');
  assert.deepEqual(calls,[["/api/desktop/openapi-preview",
    {profile_id:"demo",window_binding:"bound",document:'{"openapi":"3.0.3"}'}]]);
});

test("only an explicitly entered address can produce a read-only registration",async ()=>{
  const {registration} = await server.ssrLoadModule("/src/components/DesktopApiSetup.tsx");
  const bound="single."+"1".repeat(64)+"."+"2".repeat(64)+"."+"3".repeat(64)+".56";
  const candidate={path:"/records",fields:{vendor:"Vendor"},read:true,create:true,compatible:true};
  const data=registration(bound,candidate,"https://service.invalid/openapi.json","demo");
  assert.equal(data.records,"https://service.invalid/records");
  assert.equal(data.image_key,"3".repeat(64));
  assert.equal(data.allow_create,false);
  assert.equal(data.require_token,true);
  for (const url of ["http://service.invalid/spec","https://user:pwd@other.invalid/spec","https://service.invalid/?token=data"]) {
    assert.throws(()=>registration(bound,candidate,url,"demo"));
  }
  assert.throws(()=>registration(bound,{...candidate,path:"//outside.invalid"},"https://service.invalid/spec","demo"));
});

test("a native receipt is clearly distinguished from an independent ledger check", ()=>{
  const body = getStatusMeta({app_type:"desktop",status:"COMPLETED",save_verified:true},"zh");
  assert.match(body.label,/已核实.*回执.*另行核账/);
});

test("the user can choose an exact receipt action separately from ledger checking", () => {
  const save = {field_key:"save",control_name:"保存单据",control_type:"Button",action:"click"};
  const sheet = {...profile,controls:[save]};
  assert.equal(receiptButton(sheet),"保存单据");
  for (const name of ["提交报销","保存采购单","Save record","保存数据"]) {
    assert.equal(receiptButton({...profile,controls:[{...save,control_name:name}]}),name);
  }
  for (const name of ["保存并付款","提交并审批","Save to file","另存为","导出"]) {
    assert.equal(receiptButton({...profile,controls:[{...save,control_name:name}]}),"");
  }
  assert.equal(receiptButton({...profile,controls:[save,save]}),"");
  const html = render(WorkspaceView,{lang:"zh",selectedKind:"desktop",selectedProfileId:"desk",
    desktopProfiles:[sheet],webProfiles:[],roleStatuses:{},feed:[],pendingInterrupts:[],runs:[]});
  assert.match(html,/使用“保存单据”并核对回执/);
  assert.match(html,/导入录入资料/);
});

test("import data keeps exact strings, repeated fields and flags without running anything", () => {
  const sheet = {...profile,controls:[
    {field_key:"no",control_type:"Edit",control_name:"单号",action:"set_text"},
    {field_key:"to",control_type:"Edit",control_name:"收件人",action:"set_text"},
    {field_key:"to2",control_type:"Edit",control_name:"收件人",action:"set_text"},
    {field_key:"check",control_type:"CheckBox",control_name:"加急",action:"click"},
    {field_key:"hint",control_type:"Edit",control_name:"提示",action:"read_text"},
  ]};
  const parsed = importDesktopValues(sheet,'{"单号":"00073","收件人":"小王","收件人#2":"小李","加急":false,"联动项":"A"}',"zh");
  assert.deepEqual(parsed.values,{"单号":"00073","收件人":"小王","收件人#2":"小李","加急":"false"});
  assert.deepEqual(parsed.custom,[{key:"联动项",value:"A"}]);
  for (const data of ['{}','{"单号":"1","单号":"2"}','{"单号":12}','{"单号":null}','{"加急":"不确定"}',
    '{"提示":"尝试改写"}','{"goal":"保存单据"}','{"__proto__":"x"}','{"approved":true}','{"auto_save":true}']) {
    assert.throws(()=>importDesktopValues(sheet,data,"zh"));
  }
});

test("blocked preflight never implies writes, an open draft or a successful check", () => {
  for (const status of ["INPUT_UNVERIFIED", "REVIEW_REQUIRED"]) {
    const row = buildReportFromResult({result:{...fill,status,dry_run_dialog_cancel:true}}, meta);
    assert.equal(row.dry_run_dialog_cancel,true);
    assert.equal(getStatusMeta(row,"zh").tone,"warn");
    for (const show of [report, workspace]) {
      assert.match(show(row), /预检未通过.*未写入/);
      assert.match(show(row,"en"), /preflight blocked.*no writes/i);
    }
    assert.doesNotMatch(report(row), /手动保存|无法据此判断窗口|已停止保存/);
  }
});

test("pending automated saves in reports and history direct operators to check without saving again", () => {
  const row = buildReportFromResult({execution_result:{...fill, save_attempted:true, business_state:"AWAITING_SAVE"}}, meta);
  assert.equal(row.save_attempted,true);
  for (const show of [report,workspace]) {
    assert.match(show(row), /请勿重复保存/);
    assert.match(show(row,"en"), /do not save again/i);
    assert.doesNotMatch(show(row), /待手动保存|请先在目标窗口手动保存/);
  }
  button(report(row),"重新查账",true);
});

test("a pending save can be rechecked after reopening the workspace without rerunning it", () => {
  const row = {...fill,save_attempted:true};
  for (const pending of [row, {...row,status:"REVIEW_REQUIRED",run_id:"retry"}]) {
    const html = workspace(pending);
    button(html, "打开报告重新查账", true);
    assert.match(html, /<button[^>]*type="submit"[^>]*disabled/);
  }
  for (const closed of [{...row,status:"SAVED",save_verified:true},
    {...row,status:"REVIEW_REQUIRED",reviewResult:{...receipt,status:"SAVED"}},
    {...row,profile_id:"other"},{...row,app_type:"web"}]) {
    assert.doesNotMatch(workspace(closed), /打开报告重新查账/);
  }
});

test("the current check replaces earlier manual-save instructions without changing the recorded status", () => {
  for (const status of ["MATCH","ABSENT","UNAVAILABLE","MISMATCH"]) {
    const row = withReviewOutcome({...fill, summary:"手动保存或放弃草稿。"},
      {...receipt,status,reason:status === "UNAVAILABLE" ? "RESTART_IDENTITY_MISSING" : undefined});
    assert.equal(row.status,"AWAITING_SAVE");
    assert.doesNotMatch(report(row),/手动保存|保存或放弃/);
  }
});

test("a confirmed save never repeats old manual instructions from the original fill timeline", () => {
  const step = {step:"fill_review",status:"AWAITING_SAVE",detail:"请在原软件保存或取消，然后打开报告重新查账。"};
  const row = withReviewOutcome({...fill,step_timeline:[step]}, {...receipt,status:"SAVED"});
  assert.match(report(row),/已确认保存/);
  assert.doesNotMatch(report(row),/请在原软件保存或取消/);
  assert.equal(row.step_timeline[0].status,"AWAITING_SAVE");
});

const receipt = {action_id, run_id:"original", business_id:"00123", fields:3, rows:4,
  unread:["ID"], reason:"OK", status:"MATCH", token:"first-check"};
async function openReview(t, respond) {
  const {desktopReviewSession} = await server.ssrLoadModule("/src/lib/desktopReview.ts");
  const {ReviewControls} = await server.ssrLoadModule("/src/components/DesktopSaveReview.tsx");
  const posts = [], updates = [];
  api.setApiKey("operator");
  t.after(() => api.setApiKey(""));
  t.mock.method(globalThis, "fetch", async (path, opts) => {
    assert.equal(path, "/api/desktop/review");
    assert.equal(opts.method, "POST");
    assert.equal(opts.headers.get("X-API-Key"), "operator");
    assert.equal(opts.mode, "same-origin");
    assert.equal(opts.redirect, "error");
    assert.equal(opts.cache, "no-store");
    const body = JSON.parse(opts.body);
    posts.push(body);
    return respond(body);
  });
  const session = desktopReviewSession(action_id, state => updates.push(state));
  t.after(session.dispose);
  return {...session, posts, updates, show:(lang="zh") => render(ReviewControls, {lang, view:updates.at(-1)})};
}

for (const [status, decision, done, text] of [
  ["MATCH", "saved", "SAVED", "已确认保存"], ["ABSENT", "unsaved", "NOT_SAVED", "已确认未保存"],
]) {
  test(`${status} enables only its corresponding decision and records the outcome once`, async t => {
    const {decide, posts, show} = await openReview(t, body =>
      Response.json({...receipt, status:body.decision === "check" ? status : done}));
    const wrong = decision === "saved" ? "unsaved" : "saved";
    await decide(decision);
    await decide("check");
    button(show(), "确认已保存", decision === "saved");
    button(show(), "确认未保存并结束任务", decision === "unsaved");
    assert.match(show(), /00123/);
    assert.match(show(), /original/);
    assert.match(show(), /仅.*业务列.*ID/);
    assert.match(show("en"), /business columns only.*ID/i);
    assert.doesNotMatch(show(), /first-check/);
    await decide(wrong);
    await Promise.all([decide(decision), decide(decision)]);
    await decide(decision);
    assert.deepEqual(posts, [{action_id, decision:"check"}, {action_id, decision, token:"first-check"}]);
    assert.ok(show().includes(text));
    button(show(), "确认已保存", false);
    button(show(), "确认未保存并结束任务", false);
  });
}

test("draft, mismatched, unreadable or stale replies never unlock either confirmation", async t => {
  let answer;
  const {decide, posts, show} = await openReview(t, () => Response.json(answer));
  for (const [change, message] of [
    [{status:"DRAFT"}, /草稿仍/], [{status:"MISMATCH"}, /不一致/],
    [{status:"UNAVAILABLE", rows:-1}, /无法查账/], [{token:""}, /重新查账/],
    [{action_id:"a".repeat(32)}, /重新查账/], [{rows:-1}, /重新查账/],
    [{status:"untrusted"}, /重新查账/], [{unread:"ID"}, /重新查账/],
  ]) {
    answer = {...receipt, ...change};
    await decide("check");
    assert.match(show(), message);
    assert.doesNotMatch(show(), /-1|untrusted/);
    button(show(), "确认已保存", false);
    button(show(), "确认未保存并结束任务", false);
    await decide("saved");
    await decide("unsaved");
  }
  assert.equal(posts.length, 8);
  assert.ok(posts.every(body => body.decision === "check"));
});

test("a stale confirmation or a new check clears the old token and closing ignores late replies", async t => {
  const delayed = Promise.withResolvers();
  const replies = [Response.json(receipt), new Response(null, {status:409}), Response.json(receipt), delayed.promise];
  const {decide, dispose, posts, show, updates} = await openReview(t, () => replies.shift());
  await decide("check");
  await decide("saved");
  button(show(), "确认已保存", false);
  await decide("saved");
  await decide("check");
  const pending = decide("check");
  button(show(), "重新查账", false);
  button(show(), "确认已保存", false);
  await decide("saved");
  await decide("check");
  const count = updates.length;
  dispose();
  delayed.resolve(Response.json(receipt));
  await pending;
  await decide("saved");
  assert.equal(updates.length, count);
  assert.deepEqual(posts.map(body => body.decision), ["check", "saved", "check", "check"]);
  assert.ok(posts.filter(body => body.decision === "check").every(body => !("token" in body)));
});

test("expired checks cannot be used even while the tab is idle", async t => {
  t.mock.timers.enable({apis:["Date", "setTimeout"]});
  const {decide, posts, show} = await openReview(t, () => Response.json(receipt));
  await decide("check");
  button(show(), "确认已保存", true);
  t.mock.timers.tick(120_001);
  button(show(), "确认已保存", false);
  assert.doesNotMatch(show(),/手动保存/);
  await decide("saved");
  assert.equal(posts.length, 1);
});

test("a closed task never asks the operator to save again, even when reopening from history", async t => {
  const {decide, show, updates} = await openReview(t, () => Response.json({...receipt, status:"SAVED"}));
  await decide("check");
  const outcome = updates.at(-1).result;
  const old = {...fill, status:"SAVED", save_verified:true, review_unread:["ID"]};
  assert.doesNotMatch(report(old), /请先在目标窗口手动保存/);
  assert.match(report(old), /仅.*业务列.*ID/);
  assert.match(workspace(old), /仅.*业务列.*ID/);
  assert.deepEqual(buildReportFromResult({result:old}, meta).review_unread, ["ID"]);
  const resolved = withReviewOutcome(fill, outcome);
  for (const html of [show(), report(resolved)]) {
    assert.match(html, /已确认保存/);
    assert.match(html, /仅.*业务列.*ID/);
    assert.doesNotMatch(html, /待手动保存|请先在目标窗口手动保存/);
    button(html, "确认已保存", false);
  }
  const retry = {...fill, run_id:"retry", status:"REVIEW_REQUIRED"};
  assert.equal(withReviewOutcome(retry, outcome).status, "REVIEW_REQUIRED");
  const other = {...fill, review_action_id:"b".repeat(32)};
  assert.equal(withReviewOutcome(other, outcome), other);
});

test("a save label needs the linked desktop action, matching receipt and an unblocked run", () => {
  const saved = {...fill, status:"SAVED", save_verified:true, business_state:"SAVED"};
  for (const changes of [{review_action_id:undefined}, {save_verified:false}, {audit_blocked:true},
    {status:"REVIEW_REQUIRED"}, {app_type:"web"}]) {
    const row = {...saved, ...changes};
    assert.notEqual(getStatusMeta(row, "zh").tone, "success");
    assert.doesNotMatch(report(row), /已确认保存/);
  }
});

test("live checks expose missing restart identity, unavailable windows and unknown saves without a decision", async t => {
  let reason;
  const {decide, show, posts} = await openReview(t, () => Response.json({...receipt,status:"UNAVAILABLE",rows:-1,reason}));
  for (const [code, pattern] of [["RESTART_IDENTITY_MISSING",/旧记录.*人工核对/],
    ["WINDOW_UNAVAILABLE", /原软件.*完整列表/], ["AUTO_SAVE_UNKNOWN", /请勿重复保存/]]) {
    reason = code;
    await decide("check");
    assert.match(show(),pattern);
    assert.doesNotMatch(show(), /first-check|手动保存/);
    await decide("saved");
    await decide("unsaved");
  }
  assert.equal(posts.length,3);
});

test("a matched legacy ledger asks for an independent app and account check before confirming", async t => {
  const {decide, show, posts} = await openReview(t, () => Response.json({...receipt,reason:"LEGACY_REBOUND"}));
  await decide("check");
  assert.match(show(),/重新打开.*人工核对.*软件.*账户/);
  assert.match(show("en"),/reopened.*app.*account/i);
  button(show(),"确认已保存",true);
  button(show(),"确认未保存并结束任务",false);
  assert.equal(posts.length,1);
});

test("a changed ledger after closure is a warning and cannot reopen, overwrite or offer to save the task", async t => {
  let answer;
  const {decide, show, posts, updates} = await openReview(t, () => Response.json(answer));
  for (const closed_status of ["SAVED","NOT_SAVED"]) {
    for (const status of ["DRAFT","MISMATCH","UNAVAILABLE"]) {
      answer = {...receipt,closed_status,status};
      await decide("check");
      const result = updates.at(-1).result;
      assert.equal(result.closed_status,closed_status);
      assert.match(show(), /已结束.*本次查账/);
      assert.doesNotMatch(show(), /保存或放弃|first-check/);
      button(show(), "确认已保存", false);
      button(show(), "确认未保存并结束任务", false);
      await decide("saved");
      await decide("unsaved");
      const old = {...fill,status:closed_status,save_verified:closed_status==="SAVED"};
      const checked = withReviewOutcome(old,result);
      assert.equal(checked.status,closed_status);
      assert.equal(checked.save_verified,old.save_verified);
      assert.equal(getStatusMeta(checked,"zh").tone,"warn");
      assert.match(report(checked), /已结束.*本次查账/);
    }
    answer = {...receipt, closed_status};
    await decide("check");
    await decide("saved");
  }
  assert.ok(posts.every(p => p.decision === "check"));
});

test("confirmed saves publish the latest evidence without inheriting a previous read", async t => {
  const {decide, updates} = await openReview(t, () => Response.json({...receipt,status:"SAVED",closed_status:"SAVED"}));
  await decide("check");
  const row = withReviewOutcome({...fill,evidence_level:"NONE",review_unread:["Old"]}, updates.at(-1).result);
  assert.equal(row.evidence_level,"DESKTOP_READBACK");
  assert.equal(row.business_state,"SAVED");
  assert.equal(row.business_id,"00123");
  assert.deepEqual(row.review_unread,["ID"]);
  assert.match(report(row), /本次查账.*已确认保存/);
  assert.match(report(row), /台账行数 4/);
  assert.doesNotMatch(report(row), /Old|first-check/);
});
