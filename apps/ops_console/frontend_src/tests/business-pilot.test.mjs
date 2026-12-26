import assert from "node:assert/strict";
import {test} from "node:test";
import {createElement} from "react";
import {renderToStaticMarkup} from "react-dom/server";
import {fileURLToPath} from "node:url";
import {createServer} from "vite";
import {api} from "../src/lib/api.ts";

const fields=[
  {key:"reference",label:"编号",en:"Reference",value:"TEST-01"},
  {key:"name",label:"名称",en:"Name",value:"样例"},
];
const target={tag:"test",title:"Test App",version:"2.1",fields};
const values={reference:"TEST-01",name:"样例"};
const preview={token:"test-token",allowed:true,reason:"",reference:"TEST-01",amount_minor:750,
  version:"2.1",target:"Test App",values,existing:0};
const report={status:"VERIFIED",reference:"TEST-01",action_id:"save",run_id:"run-01",
  ticket:"T-01",reason:"",audit_sha256:"sha256:"+"a".repeat(64),readback:{...values},
  steps:[{action_id:"fill",name:"Fill",status:"OBSERVED"},{action_id:"save",name:"Save",status:"VERIFIED"}],
  before:0,after:1,save_attempts:1,verified:true};

test("pilot requires an exact hash, developer mode and an authorized private session",async()=>{
  const {pilotEnabled}=await import("../src/lib/businessPilot.ts");
  assert.equal(pilotEnabled("#business-pilot",true,true,false),true);
  for(const args of [["",true,true,false],["#business-pilot2",true,true,false],
    ["#business-pilot",false,true,false],["#business-pilot",true,false,false],
    ["#business-pilot",true,true,true],["#business-pilot",true,true,undefined]]) {
    assert.equal(pilotEnabled(...args),false);
  }
});

test("authenticated preview has no side effects and only one confirmed matching write can leave the client",async t=>{
  const calls=[];
  api.setApiKey("fixture");
  t.after(()=>api.setApiKey(""));
  t.mock.method(globalThis,"fetch",async (path,init)=>{
    assert.equal(init.headers.get("X-API-Key"),"fixture");
    assert.equal(init.cache,"no-store");
    assert.equal(init.redirect,"error","a redirect must not replay an authenticated POST");
    calls.push([path,init.method||"GET",init.body && JSON.parse(init.body)]);
    return Response.json(path.endsWith("/execute")?report:path.endsWith("/preview")?preview:target);
  });
  const config=await api.businessPilot();
  const quote=await api.previewPilot(config,values);
  await assert.rejects(api.executePilot(config,quote,values,false));
  await assert.rejects(api.executePilot(config,quote,{...values,name:"changed"},true));
  const first=api.executePilot(config,quote,values,true);
  await assert.rejects(api.executePilot(config,quote,values,true));
  assert.equal((await first).status,"VERIFIED");
  assert.deepEqual(calls,[
    ["/api/business-pilot","GET",undefined],
    ["/api/business-pilot/preview","POST",{values}],
    ["/api/business-pilot/execute","POST",{values,token:"test-token",confirmed:true}],
  ]);
});

test("a missing execution response locks that reference, including after a fresh preview",async t=>{
  const config={...target,tag:"offline"};
  let attempts=0;
  t.mock.method(globalThis,"fetch",async path=>{
    if(path.endsWith("/preview"))return Response.json(preview);
    attempts++;
    throw new Error("Disconnected");
  });
  const quote=await api.previewPilot(config,values);
  await assert.rejects(api.executePilot(config,quote,values,true));
  const fresh=await api.previewPilot(config,values);
  assert.deepEqual(fresh,preview);
  assert.equal(api.pilotAttempted(config,fresh),true);
  await assert.rejects(api.executePilot(config,fresh,values,true));
  assert.equal(attempts,1);
});

test("a preview cannot approve a duplicate, unknown decision, wrong target or altered fields",async()=>{
  const {parsePilotTarget,canApprovePilot}=await import("../src/lib/businessPilot.ts");
  for(const changes of [{fields:[]},{fields:[fields[0],fields[0]]},{version:""}, {fields:[fields[1]]}]) {
    assert.throws(()=>parsePilotTarget({...target,...changes}));
  }
  assert.equal(canApprovePilot(target,preview,values),true);
  for(const changes of [{token:""},{version:"2.2"},{target:"Other"},{reference:"other"},
    {values:{...values,name:"other"}},{values:{...values,extra:"X"}},{existing:1},{existing:false},
    {allowed:false},{allowed:"true"},{amount_minor:1.5},
    ...["DUPLICATE","CONFLICT","PENDING","POLICY","UNAVAILABLE","UNKNOWN"].map(reason=>({reason}))]) {
    assert.equal(canApprovePilot(target,{...preview,...changes},values),false,JSON.stringify(changes));
  }
});

test("only one evidenced save with independent matching readback can become verified",async()=>{
  const {parsePilotReport}=await import("../src/lib/businessPilot.ts");
  const check=changes=>parsePilotReport({...report,...changes},preview);
  assert.equal(check({}).status,"VERIFIED");
  for(const changes of [{status:"UNVERIFIED"},{status:"REVIEW_REQUIRED"},{status:"REJECTED"},{reason:"PENDING"},
    {verified:false},{reference:"other"},{action_id:""},{run_id:""},{ticket:""},{audit_sha256:"sha256:bad"},
    {before:1},{after:2},{save_attempts:0},{save_attempts:2},{readback:{reference:"TEST-01"}},
    {readback:{...values,total:"7.50"}},{readback:{...values,name:"other"}},{steps:[]},{steps:report.steps.slice(0,1)},
    {steps:[report.steps[1],report.steps[1]]},{steps:[{...report.steps[0],status:"BLOCKED"},report.steps[1]]}]) {
    assert.notEqual(check(changes).status,"VERIFIED",JSON.stringify(changes));
  }
  for(const changes of [{after:true},{steps:null},{readback:null}])assert.throws(()=>check(changes));
});

test("a POS preserves the local reference separately from the three true receipt fields",async()=>{
  const {parsePilotReport}=await import("../src/lib/businessPilot.ts");
  const pos={...target,title:"SCBCarnivalPPPOS",tag:"pos"};
  const readback={clams:"2",crab_cake:"1",cash:"20.00"};
  const quote={...preview,target:pos.title,values:{reference:preview.reference,...readback}};
  const check=(changes={},app=pos)=>parsePilotReport({...report,ticket:"1002",readback,...changes},quote,app);
  assert.equal(check().verified,true);
  assert.equal(check({readback:quote.values}).verified,false);
  assert.equal(check({readback:{...readback,cash:"20.01"}}).verified,false);
  assert.equal(check({ticket:"1003"}).verified,false);
  assert.equal(check({},target).verified,false);
});

test("the bilingual form, preview and receipt expose only actions appropriate for their state",async t=>{
  const server=await createServer({
    root:fileURLToPath(new URL("../",import.meta.url)),configFile:false,
    server:{middlewareMode:true,hmr:false,watch:null},optimizeDeps:{noDiscovery:true}
  });
  t.after(()=>server.close());
  const ui=await server.ssrLoadModule("/src/components/BusinessPilot.tsx");
  for(const lang of ["zh","en"]) {
    const render=(part,props={})=>renderToStaticMarkup(createElement(part,{target,lang,...props}));
    const form=render(ui.PilotForm);
    assert.match(form,/data-testid="pilot-input-name"[^>]*value="样例"/);
    assert.ok(form.includes(lang==="zh"?"编号":"Reference"));
    assert.match(form,/data-testid="pilot-preview"/);
    assert.doesNotMatch(form,/data-testid="pilot-submit"/);
    const review=(changes={},confirmed=false)=>render(ui.PilotDecision,{preview:{...preview,...changes},values,confirmed});
    const initial=review();
    assert.match(initial,/data-testid="pilot-confirm"/);
    assert.match(initial,/data-testid="pilot-submit"[^>]*disabled/);
    assert.doesNotMatch(initial,/test-token/);
    assert.doesNotMatch(review({},true),/data-testid="pilot-submit"[^>]*disabled/);
    for(const reason of ["DUPLICATE","CONFLICT","PENDING","POLICY","UNAVAILABLE"]){
      const blocked=review({reason,allowed:false},true);
      assert.ok(blocked.includes(reason));
      assert.doesNotMatch(blocked,/data-testid="pilot-(confirm|submit)"/);
    }
    const result=render(ui.PilotResult,{report,preview});
    assert.ok(result.includes(report.audit_sha256));
    assert.match(result,/data-status="VERIFIED"/);
    const uncertain=render(ui.PilotResult,{preview,report:null});
    assert.match(uncertain,/data-status="UNVERIFIED"/);
    assert.doesNotMatch(uncertain,/data-testid="pilot-submit"/);
  }
});
