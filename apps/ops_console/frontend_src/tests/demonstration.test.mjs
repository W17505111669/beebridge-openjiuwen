import {after,test} from "node:test";
import assert from "node:assert/strict";
import {createElement} from "react";
import {renderToStaticMarkup} from "react-dom/server";
import {createServer} from "vite";
import {fileURLToPath} from "node:url";
import {withNodes} from "../src/lib/planSteps.ts";

const server=await createServer({root:fileURLToPath(new URL("../",import.meta.url)),configFile:false,
  server:{middlewareMode:true,hmr:false,watch:null},optimizeDeps:{noDiscovery:true}});
after(()=>server.close());
const {api}=await server.ssrLoadModule("/src/lib/api.ts");
const token="0123".repeat(16);
const ready={token,mode:"step",state:"ready",expected:"shipment_no",reason:"",steps:[],
  can_undo:false,can_resume:false,revision:1};
const head={action:"fill",fields:["shipment_no","recipient","city"],window:"current",confirmed:true};
const open={action:"ship_open",fields:[],window:"current",confirmed:true};
const child={action:"fill",fields:["carrier","tracking_no"],window:"child",confirmed:true};
const apply={action:"ship_apply",fields:[],window:"child",confirmed:true};
const review={...ready,state:"review",expected:"",revision:11,steps:[head,open,child,apply]};

test("recording uses authenticated local POSTs, without values or tokens in URLs or cache",async t=>{
  const requests=[];
  t.mock.method(globalThis,"fetch",async (path,opts)=>{
    requests.push([path,opts.method??"GET",opts.body && JSON.parse(opts.body),opts.cache,
      opts.headers.get("X-API-Key"),!!opts.keepalive]);
    return Response.json({});
  });
  api.setApiKey("test");
  t.after(()=>api.setApiKey(""));
  await api.demoInfo();
  await api.demoStart("step");
  await api.demoStatus(token);
  await api.demoCommand({...ready,value:"never-copy"},"arm");
  await api.demoCommand(review,"split",0);
  await api.demoCommand(review,"undo");
  await api.demoDraft(review);
  await api.demoDiscard(token);
  const post=(route,data,keep=false)=>["/api/plans/demo/"+route,"POST",data,"no-store","test",keep];
  assert.deepEqual(requests,[
    ["/api/plans/demo","GET",undefined,"no-store","test",false],
    post("start",{mode:"step",consent:true}),
    post("status",{token}),
    post("command",{token,op:"arm",revision:1,action:"shipment_no"}),
    post("command",{token,op:"split",revision:11,index:0}),
    post("command",{token,op:"undo",revision:11}),
    post("draft",{token,revision:11,reviewed:true,declare_save:true,wait_s:5}),
    post("command",{token,op:"discard"},true)
  ]);
});

const controls=()=>server.ssrLoadModule("/src/lib/demonstration.ts");
test("review requires each field and both window transitions in order with no gaps",async()=>{
  const {canReview}=await controls();
  assert.equal(typeof canReview,"function");
  assert.equal(canReview(review),true);
  const split=[{...head,fields:["shipment_no"]},{...head,fields:["recipient","city"]},open,child,apply];
  assert.equal(canReview({...review,mode:"continuous",steps:split}),true);
  for(const changes of [
    {reason:"gap"},{state:"blocked"},{state:"paused"},{expected:"tracking_no"},
    {steps:[head,child,apply]},{steps:[head,open,{...child,window:"current"},apply]},
    {steps:[head,{...open,window:"child"},child,apply]},{steps:[head,open,child,{...apply,confirmed:false}]},
    {steps:[{...head,fields:["shipment_no","city","recipient"]},open,child,apply]},
    {steps:[head,open,child,apply,apply]},{steps:[head,open,child,{...apply,action:"ship_save"}]}
  ])assert.equal(canReview({...review,...changes}),false,JSON.stringify(changes));
});

test("untrusted session data cannot put window text, secret fields or foreign tokens on screen",async()=>{
  const {validDemo}=await controls();
  assert.equal(typeof validDemo,"function");
  assert.equal(validDemo(review,ready),true);
  for(const changes of [{expected:"password"},{reason:"confidential"},{state:"arbitrary"},{revision:-1},
    {steps:[{...head,fields:["password"]}]},{steps:[{...open,value:"confidential"}]},
    {mode:"continuous"},{token:"foreign"},{raw_text:"confidential"}]) {
    assert.equal(validDemo({...review,...changes},ready),false);
  }
  assert.equal(validDemo(ready,review),false);
});

test("a slow heartbeat cannot overwrite a newer action, queue a double click or revive a discarded session",async t=>{
  const {demoSession}=await controls();
  assert.equal(typeof demoSession,"function");
  const sessionStates=[],commands=[],late=Promise.withResolvers(),armed={...ready,state:"armed",revision:2};
  const session=demoSession(view=>sessionStates.push(view));
  t.mock.method(globalThis,"fetch",async (path,{body})=>{
    if(path.endsWith("/start"))return Response.json(ready);
    if(path.endsWith("/status"))return late.promise;
    commands.push(JSON.parse(body));
    return Response.json(armed);
  });
  await session.start("step");
  const poll=session.refresh();
  await Promise.all([session.command(ready,"arm"),session.command(ready,"arm")]);
  late.resolve(Response.json(ready));
  await poll;
  assert.deepEqual(sessionStates.at(-1).demo,armed);
  await session.command(ready,"arm");
  session.dispose();
  session.dispose();
  await session.command(armed,"pause");
  assert.deepEqual(commands,[{token,op:"arm",revision:1,action:"shipment_no"},{token,op:"discard"}]);
});

test("closing while start is pending discards the returned token exactly once",async t=>{
  const {demoSession}=await controls();
  const pending=Promise.withResolvers(),sent=[],views=[];
  t.mock.method(globalThis,"fetch",async (path,{body})=>{
    if(path.endsWith("/start"))return pending.promise;
    sent.push(JSON.parse(body));
    return Response.json({});
  });
  const session=demoSession(view=>views.push(view));
  const start=session.start("continuous");
  session.dispose();
  pending.resolve(Response.json({...ready,mode:"continuous",state:"armed"}));
  await start;
  assert.ok(views.every(v=>!v.demo));
  assert.deepEqual(sent,[{token,op:"discard"}]);
});

test("a rejected command blocks stale edits until status is confirmed, without echoing diagnostics",async t=>{
  const {demoSession}=await controls();
  const views=[],sent=[];
  const updated={...ready,state:"paused",reason:"focus",revision:2,can_resume:true};
  t.mock.method(globalThis,"fetch",async (path,{body})=>{
    if(path.endsWith("/start"))return Response.json(ready);
    if(path.endsWith("/status"))return Response.json(updated);
    sent.push(JSON.parse(body).op);
    return Response.json({detail:"secret-marker"},{status:409});
  });
  const session=demoSession(view=>views.push(view));
  await session.start("step");
  await session.command(ready,"arm");
  assert.ok(views.at(-1).error);
  await session.command(ready,"arm");
  assert.deepEqual(sent,["arm"]);
  await session.refresh();
  assert.deepEqual(views.at(-1).demo,updated);
  assert.equal(views.at(-1).error,undefined);
  assert.doesNotMatch(JSON.stringify(views),/secret-marker/);
});

test("an invalid start cannot bind the recorder to an arbitrary token or revision",async()=>{
  const {validDemo}=await controls();
  assert.equal(validDemo({...ready,revision:0}),false);
  assert.equal(validDemo({...ready,token:"private-title"}),false);
});

const input_mapping={shipment_no:"发运单号",recipient:"收货人",city:"收货地",carrier:"承运商",tracking_no:"运单号"};
const base={name:"发运登记回填",template:"shipping",target:"",max_rows:1,input_mapping};
const node=(op,action="",window="current",id=action||op.toLowerCase())=>({
  id,op,action,window,page:"",on_failure:"stop",timeout_s:op==="WAIT"?5:0
});
const flow=withNodes(base,[node("LOOKUP"),node("GATE"),node("OPEN","ship_open"),
  node("WAIT","","current","wait_ship_apply"),node("APPLY","ship_apply","child"),
  node("WAIT","","current","wait_ship_save"),node("SAVE","ship_save","parent"),node("VERIFY"),node("OUTPUT")]);
const catalog={fields:{shipping:Object.entries(input_mapping).map(([key,label])=>({key,label,en:key}))},actions:[],
  templates:[withNodes(base,flow.nodes.filter(n=>n.op!=="WAIT"))],targets:[]};
const result={flow,ok:false,issues:[{code:"target_required"}],paths:[flow.nodes.map(n=>n.op)]};

test("reject bound targets, copied labels, unapproved actions and draft validation issues",async()=>{
  const {reviewedFlow}=await controls();
  assert.deepEqual(reviewedFlow(result,catalog),flow);
  for(const unsafe of [
    {...flow,target:"local"},{...flow,token},{...flow,name:"private"},
    {...flow,input_mapping:{...input_mapping,recipient:"private"}},
    withNodes(base,flow.nodes.filter(n=>n.op!=="OPEN")),
    withNodes(base,flow.nodes.map(n=>n.op==="WAIT"?{...n,timeout_s:0}:n)),
    withNodes(base,flow.nodes.map(n=>n.op==="APPLY"?{...n,window:"current"}:n)),
  ])assert.throws(()=>reviewedFlow({...result,flow:unsafe},catalog));
  assert.throws(()=>reviewedFlow({...result,issues:[{code:"path"}]},catalog));
});

test("only a reviewed revision with an explicit save declaration produces a single unsaved draft",async t=>{
  const {demoSession}=await controls();
  const adopted=[],paths=[];
  const session=demoSession(()=>{});
  t.mock.method(globalThis,"fetch",async path=>{
    paths.push(path);
    return Response.json(path.endsWith("/start")?ready:path.endsWith("/status")?review:result);
  });
  await session.start("step");
  const send=(source,checked,declared)=>session.draft(source,checked,declared,catalog,d=>adopted.push(d));
  await send(ready,true,true);
  await session.refresh();
  await send(review,false,true);
  await send(review,true,false);
  await send({...review,revision:10},true,true);
  assert.deepEqual(adopted,[]);
  await Promise.all([send(review,true,true),send(review,true,true)]);
  session.dispose();
  assert.deepEqual(adopted,[flow]);
  assert.deepEqual(paths,["/api/plans/demo/start","/api/plans/demo/status","/api/plans/demo/draft"]);
});

test("closing during draft generation preserves the editor even if the request succeeds",async t=>{
  const {demoSession}=await controls();
  const adopted=[],pending=Promise.withResolvers();
  const session=demoSession(()=>{});
  t.mock.method(globalThis,"fetch",async path=>path.endsWith("/draft")?pending.promise:Response.json(review));
  await session.start("step");
  const request=session.draft(review,true,true,catalog,d=>adopted.push(d));
  session.dispose();
  pending.resolve(Response.json(result));
  await request;
  assert.deepEqual(adopted,[]);
});

async function render(name,props={},file="DemonstrationReview") {
  const m=await server.ssrLoadModule("/src/components/"+file+".tsx");
  return renderToStaticMarkup(createElement(m[name],{lang:"zh",catalog,records:[],...props}));
}
test("the entry is confined to the editor and the practice consent starts unchecked",async()=>{
  for (const lang of ["zh","en"]) {
    const business=await render("PlanLibrary",{lang},"PlanLibrary");
    assert.doesNotMatch(business,/plan-demo|demo-dialog/);
    const editor=await render("PlanEditor",{lang},"PlanEditor");
    assert.ok(editor.includes('data-testid="plan-demo"'));
    assert.doesNotMatch(editor,/demo-dialog/);
    const modal=await render("DemonstrationReview",{lang});
    assert.match(modal,/BeeBridge-Dev\/tests\/manual\/Start-D15-Practice\.cmd/);
    assert.match(modal,/TEACH/);
    assert.match(modal,/REPLAY/);
    assert.match(modal,lang==="zh"?/密码/:/password/i);
    assert.match(modal,lang==="zh"?/请勿保存/:/do not save/i);
    assert.match(modal,/<button[^>]*data-testid="demo-start"[^>]*disabled/);
    assert.match(modal,/demo-consent/);
    assert.doesNotMatch(modal,/checked=""|demo-draft|plan-publish|plan-run/);
  }
});
test("a focus interruption offers explicit resume, gaps and unconfirmed steps cannot enter review",async()=>{
  for (const lang of ["zh","en"]) {
    for (const [state,action] of [["ready","arm"],["armed",""],["recording",""],["confirm","confirm"],["paused","resume"],["blocked",""]]) {
      const demo={...ready,state,reason:state==="blocked"?"gap":state==="paused"?"focus":"",
        steps:state==="confirm"?[{...head,confirmed:false,fields:["shipment_no"]}]:[],can_resume:state==="paused"};
      const html=await render("Observation",{lang,demo});
      assert.match(html,/TEACH/);
      for (const id of ["pause","finish","discard","state","steps",action].filter(Boolean)) {
        assert.ok(html.includes('data-testid="demo-'+id+'"'),state+" "+id);
      }
      if (state==="paused") assert.match(html,lang==="zh"?/暂停/:/Paused/);
      if (state==="blocked") assert.match(html,lang==="zh"?/中断|缺失/:/gap|missing/i);
      assert.doesNotMatch(html,/demo-draft|demo-declare|plan-run/);
      assert.ok(!html.includes(token));
    }
  }
});
test("review groups only adjacent fills and keeps adoption disabled pending both acknowledgements",async()=>{
  const steps=[head,open,{...child,fields:["carrier"]},{...child,fields:["tracking_no"]},apply];
  for (const lang of ["zh","en"]) {
    const html=await render("Observation",{lang,demo:{...review,steps,can_undo:true}});
    assert.match(html,/demo-split-0/);
    assert.match(html,/demo-merge-2/);
    assert.doesNotMatch(html,/demo-merge-[0134]|demo-split-[1234]|plan-publish|plan-run/);
    assert.match(html,/demo-reviewed/);
    assert.match(html,/demo-declare/);
    assert.match(html,/REPLAY/);
    assert.match(html,/<button[^>]*data-testid="demo-draft"[^>]*disabled/);
    assert.match(html,lang==="zh"?/运单号/:/Tracking number/);
    assert.match(html,lang==="zh"?/独立核账/:/independently/i);
    const interrupted=await render("Observation",{lang,demo:{...review,steps:[head,child,apply]}});
    assert.doesNotMatch(interrupted,/demo-draft|demo-reviewed|demo-declare/);
  }
});

test("an expired session releases review data and stops heartbeats",async t=>{
  const {demoSession}=await controls();
  const views=[],requests=[];
  const session=demoSession(view=>views.push(view));
  t.mock.method(globalThis,"fetch",async path=>{
    requests.push(path);
    return path.endsWith("/start") ? Response.json(review):Response.json({detail:"invalid"},{status:409});
  });
  await session.start("step");
  await session.refresh();
  await session.refresh();
  assert.deepEqual(requests,["/api/plans/demo/start","/api/plans/demo/status"]);
  assert.equal(views.at(-1).error,"expired");
  assert.equal(views.at(-1).demo,undefined);
});
