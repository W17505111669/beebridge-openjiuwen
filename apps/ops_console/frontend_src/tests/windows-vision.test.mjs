import {test,after} from "node:test";
import assert from "node:assert/strict";
import {createElement} from "react";
import {renderToStaticMarkup} from "react-dom/server";
import {createServer} from "vite";
import {api} from "../src/lib/api.ts";
import {candidateIndex,parseReport} from "../src/lib/windowsVision.ts";
import {diagnosticText} from "../src/lib/desktopDiagnostic.ts";

const provider="https://api.deepseek.com", model="deepseek-flash";
const status={provider,model,verified:true,calls:2,tokens:null,elapsed_ms:205};
const image="iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/w8AAgMBApRolK0AAAAASUVORK5CYII=";
const token="f".repeat(48);
const target={mode:"A",app:"a".repeat(64),rev:"r1"};
const b={mode:"B2",profile_id:"example",title_regex:"^Example$",fingerprint:"f".repeat(64),vision_instance:"a".repeat(64)};
const field={label:"Name",role:"input",required:true,state:"bound",control_id:"n1",box:[0,0,.2,.1]};
const report={fields:[field],inputs:1,unresolved:0,overflow:false};
function mock(t,custom={}) {
  const calls=[];
  t.mock.method(globalThis,"fetch",async (path,opts)=>{
    assert.match(path,/^\/api\/windows-vision\/(capability|probe|preview|analyze|close)$/);
    assert.equal(opts.method,"POST");
    assert.equal(opts.redirect,"error");
    assert.equal(opts.cache,"no-store");
    assert.equal(opts.headers.get("X-API-Key"),"console-example");
    const name=path.split("/").pop(), body=JSON.parse(opts.body);
    calls.push({name,body,opts});
    if(custom[name])return custom[name](body);
    return Response.json({
      capability:{provider,model,saved:true,base_url:provider+"/v1"},
      probe:{...status,session:body.session},preview:{...status,image,token,ttl:90,anchors:2},
      analyze:{...status,...report},close:{verified:false},
    }[name]);
  });
  api.setApiKey("console-example");
  t.after(()=>api.setApiKey(""));
  return calls;
}
test("only explicit steps through authenticated client, fixed destination, single-use masked preview",async t=>{
  const calls=mock(t);
  const cap=await api.windowsVision.capability();
  assert.equal(cap.saved,true);
  assert.deepEqual(calls.map(c=>c.body),[{}]);
  const s=api.windowsVision.connect({...target,x:10,command:"click"});
  await assert.rejects(s.probe({key:"sample-only-key"},false));
  await assert.rejects(s.probe({key:""},true));
  await assert.rejects(s.probe({savedUrl:"https://untrusted.example"},true));
  await assert.rejects(s.preview(true));
  await s.probe({key:"sample-only-key"},true);
  const {session}=calls[1].body;
  assert.match(session,/^[a-f0-9]{64}$/);
  assert.deepEqual(calls[1].body,{base_url:provider,model,api_key:"sample-only-key",session,confirmed:true});
  await assert.rejects(s.preview(false));
  await assert.rejects(s.analyze(true));
  const preview=await s.preview(true);
  assert.equal(preview.frame_kind,"masked");
  assert.equal(preview.image,image);
  assert.equal(preview.anchors,2);
  await assert.rejects(s.analyze(false));
  assert.deepEqual((await s.analyze(true)).fields,parseReport(report).fields);
  await assert.rejects(s.analyze(true));
  await s.close();
  await assert.rejects(s.preview(true));
  assert.deepEqual(calls.map(c=>c.name),["capability","probe","preview","analyze","close"]);
  assert.deepEqual(calls.slice(2).map(c=>c.body),[
    {session,target,confirmed:true},{session,target,confirmed:true,token},{session}
  ]);
});
test("registered targets send binding identity only and cancel pending work once",async t=>{
  let finish;
  const calls=mock(t,{preview:()=>new Promise(resolve=>{finish=resolve})});
  const s=api.windowsVision.connect({...b,mapping:{a:1},values:{a:2}});
  await s.probe({savedUrl:provider+"/v1"},true);
  assert.equal(calls[0].body.api_key,"");
  assert.equal(calls[0].body.base_url,provider+"/v1");
  const pending=s.preview(true);
  await assert.rejects(s.preview(true));
  assert.deepEqual(calls[1].body.target,b);
  await s.close();
  assert.equal(calls[1].opts.signal.aborted,true);
  finish(Response.json({...status,image,token,ttl:90,anchors:0}));
  await assert.rejects(pending);
  await assert.rejects(s.analyze(true));
  await s.close();
  assert.deepEqual(calls.map(c=>c.name),["probe","preview","close"]);
});
test("cancellation during probe retires client session and ignores late success",async t=>{
  let finish;
  const calls=mock(t,{probe:body=>new Promise(resolve=>{
    finish=()=>resolve(Response.json({...status,session:body.session}));
  })});
  const s=api.windowsVision.connect(target);
  const pending=s.probe({key:"sample-only-key"},true);
  await s.close();
  assert.deepEqual(calls[1].body,{session:calls[0].body.session});
  finish();
  await assert.rejects(pending);
  await assert.rejects(s.preview(true));
});
test("untrusted capability, malformed image and expired approval fail closed",async t=>{
  let now=100000;
  t.mock.method(Date,"now",()=>now);
  const calls=mock(t,{capability:()=>Response.json({provider,model:"other",saved:true}),
    preview:()=>Response.json({...status,image:now===100000?"https://example.org":image,token,ttl:90,anchors:0})});
  await assert.rejects(api.windowsVision.capability());
  const s=api.windowsVision.connect({...b,mode:"B1"});
  await s.probe({key:"sample-only-key"},true);
  await assert.rejects(s.preview(true));
  await assert.rejects(s.analyze(true));
  now++;
  await s.preview(true);
  now+=90000;
  await assert.rejects(s.analyze(true));
  assert.equal(calls.some(c=>c.name==="analyze"),false);
  await s.close();
});
test("registered identity is required and preview must state a nonnegative count of anonymous hints",async t=>{
  for(const vision_instance of [undefined,null,"short","A".repeat(64)]) {
    assert.throws(()=>api.windowsVision.connect({...b,vision_instance}));
  }
  let anchors;
  mock(t,{preview:()=>Response.json({...status,image,token,ttl:90,anchors})});
  const session=api.windowsVision.connect(b);
  await session.probe({key:"sample-only-key"},true);
  for(anchors of [undefined,"0",-1,1.5])await assert.rejects(session.preview(true));
  anchors=0;
  assert.equal((await session.preview(true)).anchors,0);
  await session.close();
});

const usage={input_tokens:null,output_tokens:33,total_tokens:null,limit:128,finish_reason:"stop"};
test("preview and last call metadata are validated and limited to known fields",async t=>{
  let frame_kind="layout",last_usage=usage;
  mock(t,{
    probe:body=>Response.json({...status,session:body.session,last_usage:{...usage,extra:"untrusted"}}),
    preview:()=>Response.json({...status,image,token,ttl:90,anchors:2,frame_kind,last_usage}),
    analyze:()=>Response.json({...status,...report,calls:3,last_usage:{...usage,limit:12288}}),
  });
  const s=api.windowsVision.connect(target);
  assert.deepEqual((await s.probe({savedUrl:provider},true)).last_usage,usage);
  for(frame_kind of [null,1,"raw","__proto__"])await assert.rejects(s.preview(true));
  frame_kind="masked";
  for(const change of [{input_tokens:"0"},{output_tokens:-1},{total_tokens:1.3},{limit:120},
    {finish_reason:"unknown"},{input_tokens:undefined}]){
    last_usage={...usage,...change};
    await assert.rejects(s.preview(true));
    await assert.rejects(s.analyze(true));
  }
  last_usage=usage;
  assert.equal((await s.preview(true)).frame_kind,"masked");
  frame_kind="layout";
  assert.equal((await s.preview(true)).frame_kind,"layout");
  assert.deepEqual((await s.analyze(true)).last_usage,{...usage,limit:12288});
  await s.close();
});

test("truncated analysis never returns partial candidates or retries the request",async t=>{
  const calls=mock(t,{analyze:()=>Response.json({...status,...report,calls:3,
    last_usage:{...usage,limit:12288,finish_reason:"length"}})});
  const s=api.windowsVision.connect(target);
  await s.probe({savedUrl:provider},true);
  await s.preview(true);
  await assert.rejects(s.analyze(true),/TRUNCATED/);
  await assert.rejects(s.analyze(true));
  await s.close();
  assert.deepEqual(calls.map(c=>c.name),["probe","preview","analyze","close"]);
});

test("normalized boxes for visual highlighting are validated without adding action data",()=>{
  for(const box of [[-1,0,1,1],[0,0,0,1],[0,.5,1,1],[0,0,"1",1],[0,0,1],null])
    assert.throws(()=>parseReport({...report,fields:[{...field,box}]}));
  assert.deepEqual(parseReport({...report,fields:[{...field,command:"click"}]}).fields,[field]);
});

test("optional match evidence permits only known reasons and bounded integer counts",()=>{
  const parse=extra=>parseReport({...report,fields:[{...field,...extra}]}).fields[0];
  assert.deepEqual(parse({}),field);
  assert.equal(parse({reason:"native_match"}).reason,"native_match");
  for(const matches of [0,1,1024])assert.equal(parse({matches}).matches,matches);
  for(const matches of [-1,1025,2.5,"2",null])assert.throws(()=>parse({matches}));
  for(const reason of ["__proto__","unknown text",null,{}])assert.throws(()=>parse({reason}));
});
test("selection is unique, enabled, unambiguous, kind-matched and limited to teaching inputs",()=>{
  const control={id:"n1",kind:"text",label:"Name",enabled:true};
  assert.equal(candidateIndex(field,[control],[""]),0);
  assert.equal(candidateIndex({...field,reason:"ambiguous",matches:2},[control],[""]),-1);
  assert.equal(candidateIndex(field,[control],["Recorded"]),-1);
  for(const c of [{...control,id:"n2"},{...control,kind:"button"},{...control,label:"Save"},{...control,enabled:false}])
    assert.equal(candidateIndex(field,[c],[""]),-1);
  assert.equal(candidateIndex(field,[control,control],["",""]),-1);
  for(const state of ["visual","blocked","review"])assert.equal(candidateIndex({...field,state},[control],[""]),-1);
  for(const row of [{...field,role:"save"},{...field,state:"other"},{...field,label:{}},{...field,control_id:null}])
    assert.throws(()=>parseReport({...report,fields:[row]}));
  assert.throws(()=>parseReport({...report,unresolved:1}));
});
test("consumes approval even when analysis fails and enforces session deadline",async t=>{
  let now=1000;
  t.mock.method(Date,"now",()=>now);
  const calls=mock(t,{analyze:()=>Response.json({...status,...report,verified:false})});
  const s=api.windowsVision.connect(target);
  await s.probe({key:"sample-only-key"},true);
  await s.preview(true);
  await assert.rejects(s.analyze(true));
  await assert.rejects(s.analyze(true));
  now+=900000;
  await assert.rejects(s.preview(true));
  await s.close();
  assert.deepEqual(calls.map(c=>c.name),["probe","preview","analyze","close"]);
});
const diag={mode:"A",stage:"window",reason:"NO_MAIN_WINDOW",next_step:"请确认目标程序已显示可见主窗口。",
  correlation_id:"0123456789abcdef",action_dispatched:false};
test("blocked open diagnostics use closed reason translations and omit unsafe text",async t=>{
  t.mock.method(globalThis,"fetch",async()=>Response.json({detail:{diagnostic:diag,error_code:"REVIEW_REQUIRED",
    message:"raw application data"}},{status:409}));
  await assert.rejects(api.noCodeCommand(null,{action:"open",confirmed:true,app:target.app}),e=>{
    const msg=diagnosticText(e.diagnostic,"en");
    assert.match(msg,/main window/);
    assert.match(msg,/NO_MAIN_WINDOW/);
    assert.match(msg,/0123456789abcdef/);
    assert.match(msg,/No action/);
    assert.ok(diagnosticText(e.diagnostic,"zh").includes(diag.next_step));
    return true;
  });
  for(const change of [{reason:"secret"},{correlation_id:"secret"},{next_step:"secret"},{reason:"__proto__"}])
    assert.doesNotMatch(diagnosticText({...diag,...change},"zh"),/secret/);
});
const server=await createServer({configFile:false,server:{middlewareMode:true,hmr:false,watch:null},optimizeDeps:{noDiscovery:true}});
after(()=>server.close());
test("disabled and offline hosts stay hidden while transient failures allow a local retry",async()=>{
  const {canRetryCapability}=await server.ssrLoadModule("/src/components/WindowsVisionReview.tsx");
  const {ApiError}=await server.ssrLoadModule("/src/lib/api.ts");
  for(const status of [403,404,405])assert.equal(canRetryCapability(new ApiError(status,""),true),false);
  assert.equal(canRetryCapability(new ApiError(503,""),true),true);
  assert.equal(canRetryCapability(new ApiError(503,"","TRUNCATED"),true),false);
  assert.equal(canRetryCapability(new TypeError(),true),true);
  assert.equal(canRetryCapability(new TypeError(),false),false);
});
test("consent distinguishes layout from masking before disclosing the image and numeric type hints",async()=>{
  const {PreviewApproval}=await server.ssrLoadModule("/src/components/WindowsVisionReview.tsx");
  for(const lang of ["en","zh"]){
    const render=frame_kind=>renderToStaticMarkup(createElement(PreviewApproval,{lang,frame:{image,frame_kind,anchors:7},
      confirm:text=>createElement("label",{},text)}));
    const layout=render("layout"), masked=render("masked");
    assert.match(layout,lang==="zh"?/本机重绘.*空白.*已核实.*控件类型.*原始像素.*字段值.*<label>/:/locally redrawn.*blank.*verified.*control types.*raw window pixels.*field values.*<label>/i);
    assert.match(layout,lang==="zh"?/允许.*按钮.*标签.*位置.*禁用.*<label>/:/allowlisted.*button.*label.*position.*disabled.*<label>/i);
    assert.match(masked,lang==="zh"?/遮罩.*敏感/:/masked.*sensitive/i);
    for(const html of [layout,masked])
      assert.match(html,lang==="zh"?/<label>.*7.*数字.*类型/:/<label>.*7.*numeric.*type/i);
  }
});
test("optional visual coverage accepts only six bounded counts and cannot grant an action",async t=>{
  const coverage={missing:1024,required_unresolved:2,save_matches:3,save_disabled:0,lookup_matches:5,lookup_disabled:4};
  mock(t,{analyze:()=>Response.json({...status,...report,coverage:{...coverage,save_id:"x",can_save:true}})});
  const session=api.windowsVision.connect(target);
  await session.probe({savedUrl:provider},true);
  await session.preview(true);
  const result=await session.analyze(true);
  await session.close();
  assert.deepEqual(result.coverage,coverage);
  assert.equal(parseReport(report).coverage,undefined);
  for(const key of Object.keys(coverage))
    for(const value of [undefined,null,-1,1025,0.5,"1",true])
      assert.throws(()=>parseReport({...report,coverage:{...coverage,[key]:value}}),/INVALID_VISION_RESPONSE/);
  const {CandidateList}=await server.ssrLoadModule("/src/components/WindowsVisionReview.tsx");
  for(const lang of ["en","zh"]){
    const html=renderToStaticMarkup(createElement(CandidateList,{lang,report:result}));
    assert.match(html,lang==="zh"?/未匹配.*1024.*必填.*2.*保存.*3.*禁用.*0.*查阅.*5.*禁用.*4/:
      /Unmatched.*1024.*required.*2.*Save.*3.*disabled.*0.*Lookup.*5.*disabled.*4/i);
    assert.doesNotMatch(html,/<button|can_save|save_id/);
  }
});
test("usage distinguishes unknown from zero and presents input, output and the last call's cap",async()=>{
  const {UsageSummary}=await server.ssrLoadModule("/src/components/WindowsVisionReview.tsx");
  const render=(lang,last_usage)=>renderToStaticMarkup(createElement(UsageSummary,{lang,usage:{...status,last_usage}}));
  assert.match(render("en",usage),/Input —.*Output 33.*Output cap 128/);
  assert.match(render("zh",{...usage,input_tokens:0,limit:12288}),/输入 0.*输出 33.*输出上限 12288/);
});
test("match reasons and zero or multiple local overlaps are explained in both languages",async()=>{
  const {CandidateList}=await server.ssrLoadModule("/src/components/WindowsVisionReview.tsx");
  const reasons=["message","restricted","read_only","wrong_kind","ambiguous","label_conflict","occupied","visual_only","manual_action"];
  const data=parseReport({...report,inputs:10,unresolved:9,fields:[{...field,reason:"native_match",matches:1},
    ...reasons.map(reason=>({...field,reason,state:"review",control_id:null,matches:reason==="ambiguous"?2:0}))]});
  const render=lang=>renderToStaticMarkup(createElement(CandidateList,{report:data,lang}));
  const zh=render("zh"), en=render("en");
  assert.match(zh,/标签不一致/);
  assert.match(en,/Labels differ/);
  for(const count of [0,1,2]){
    assert.ok(zh.includes("重叠控件 "+count));
    assert.ok(en.includes("Overlapping controls "+count));
  }
  for(const html of [zh,en])assert.doesNotMatch(html,/native_match|label_conflict|manual_action|<button/);
});
test("bilingual review shows conflicts and overflow, only A offers selection",async()=>{
  const {CandidateList}=await server.ssrLoadModule("/src/components/WindowsVisionReview.tsx");
  const data={...report,inputs:11,unresolved:10,overflow:true,fields:[field,...Array.from({length:10},(_,i)=>
    ({...field,label:"Field "+i,control_id:null,state:["review","visual","blocked"][i%3]}))]};
  const teaching={controls:[{id:"n1",kind:"text",label:"Name",enabled:true}],disabled:[""],choose:()=>{}};
  const render=(lang,teaching)=>renderToStaticMarkup(createElement(CandidateList,{report:data,teaching,lang}));
  assert.match(render("en",teaching),/Select/);
  assert.match(render("en"),/unresolved/i);
  assert.match(render("zh"),/待核对/);
  assert.doesNotMatch(render("zh"),/<button/);
  const registered=renderToStaticMarkup(createElement(CandidateList,{report:data,lang:"en",
    mapping:[{key:"n1",role:"input",label:"Name"}]}));
  assert.match(registered,/Control #1/);
  assert.doesNotMatch(registered,/<button/);
  const review=renderToStaticMarkup(createElement(CandidateList,{report:data,lang:"en",image}));
  assert.match(review,/src="data:image\/png;base64,/);
  assert.equal(review.match(/aria-pressed=/g)?.length,11);
  assert.doesNotMatch(review,/Select #/);
  for(const name of ["bound","review","visual","blocked"])assert.match(render("en"),new RegExp('data-state="'+name+'"'));
});
test("blocked session shows safe recovery guidance in both languages",async()=>{
  const {NoCodeSession}=await server.ssrLoadModule("/src/components/NoCode.tsx");
  const state={...target,stage:"blocked",version:"",title:"Example",history:[],controls:[],tables:[],fields:[],
    steps:[],note:"PENDING",diagnostic:{...diag,evidence:{raw:"DO_NOT_SHOW"}}};
  for(const lang of ["zh","en"]) {
    const html=renderToStaticMarkup(createElement(NoCodeSession,{lang,state}));
    assert.match(html,/NO_MAIN_WINDOW/);
    assert.match(html,/0123456789abcdef/);
    assert.doesNotMatch(html,/DO_NOT_SHOW|nc-record|nc-submit/);
  }
});
