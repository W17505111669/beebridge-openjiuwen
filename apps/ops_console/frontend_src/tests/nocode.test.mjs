import assert from "node:assert/strict";
import {test,after} from "node:test";
import {createElement} from "react";
import {renderToStaticMarkup} from "react-dom/server";
import {createServer} from "vite";
import {fileURLToPath} from "node:url";
import {api} from "../src/lib/api.ts";

const fields=["单号","明细一","明细二"].map((name,i)=>({
  id:"f"+i, label:i?"项目":"编号", kind:"text", name, role:"field", options:[], column:i, reference:i===0,
}));
const values={"单号":"001","明细一":"A","明细二":"B"};
const state={app:"local",rev:"r1",version:"v1",stage:"ready",title:"Sample",steps:fields,controls:[],
  fields,tables:[{id:"list",label:"List",headers:["Ref","One","Two"],rows:[["001","A","B"]],complete:true}],
  table:"list",history:[],note:""};
const ready={reference:"001",status:"READY",values,reason:""};
const preview={token:"secret",expires:90,rows:[ready]};
const result={reference:"001",status:"VERIFIED",values,verified:true,readback:values,reason:"",
  action_id:"save-1",run_id:"run-1",audit_sha256:"a".repeat(64)};
const lib=()=>import("../src/lib/noCode.ts");

const ledger={id:"items",label:"Items",headers:["Name","Ref"],complete:true,
  rows:[["C","002"],["D","002"],["A","001"],["B","001"]]};
const proposal={table:"items",columns:[1,0,0],reference:0,mode:"rows",lines:2,proof:"b".repeat(64)};
const mapping={...state,stage:"map",version:"",table:"",tables:[ledger],proposal,
  fields:fields.map(f=>({...f,column:-1,reference:false})),steps:[...fields,{id:"save",role:"save",kind:"button"}]};
const adapter={proof:proposal.proof,mode:"rows",lines:2,checks:1,verified:true};
const published={...state,version:"d".repeat(64),fields:fields.map((f,i)=>({...f,column:proposal.columns[i],
    ...(i?{cell:{row:i,column:1,header:"Name"}}:{})})),
  table:ledger.id,tables:[ledger],history:[result],adapter};

const teachScreen={...state,stage:"teach",steps:[],fields:[],controls:[
  {...fields[0],enabled:true,value:""},
  {...fields[1],enabled:false,value:""},
  {id:"save",label:"Save",enabled:true,value:"",kind:"button",options:[]},
]};
const assist={
  source:"ocr",image:"iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/w8AAgMBApRolK0AAAAASUVORK5CYII=",
  boxes:[{text:"Ref",x:.25,y:.05,w:.3,h:.1},{text:"BadBox",x:-1,y:.1,w:2,h:2}],
  suggestions:[{id:"f0",label:"编号",role:"field"},{id:"f1",label:"Hidden",role:"field"},
    {id:"missing",label:"Unknown",role:"open"},{id:"save",label:"Save",role:"save"}],note:"",
};

test("visual inspection sends only an explicit local mode and revision, and never performs a suggested step",async t=>{
  const payload=[];
  t.mock.method(globalThis,"fetch",async (path,opts)=>{
    payload.push([path,JSON.parse(opts.body)]);
    return Response.json({state:{...teachScreen,rev:"after"},assist});
  });
  const op={action:"assist",mode:"ocr",confirmed:true};
  await assert.rejects(api.noCodeCommand(teachScreen,{...op,confirmed:false}));
  await assert.rejects(api.noCodeCommand(teachScreen,{...op,mode:"any"}));
  await assert.rejects(api.noCodeCommand(state,op));
  const response=await api.noCodeCommand(teachScreen,op);
  assert.equal(response.assist.source,"ocr");
  await api.noCodeCommand(response.state,{...op,mode:"model"});
  assert.deepEqual(payload,[
    ["/api/nocode/command",{action:"assist",mode:"ocr",rev:"r1",confirmed:true}],
    ["/api/nocode/command",{action:"assist",mode:"model",rev:"after",confirmed:true}],
  ]);
});

test("no-code is private, authorized and only available at the exact route",async()=>{
  const {noCodeEnabled}=await lib();
  assert.equal(noCodeEnabled("#nocode",true,false),true);
  for (const args of [["#nocode-other",true,false],["#nocode",false,false],["#nocode",true,true],["#nocode",true,undefined]])
    assert.equal(noCodeEnabled(...args),false);
});

test("locate requires one teaching consent and cannot pass any point or control to the server",async t=>{
  const calls=[];
  t.mock.method(globalThis,"fetch",async (path,opts)=>{
    calls.push([path,JSON.parse(opts.body)]);
    return Response.json({state:{...teachScreen,rev:"after"},assist:{...assist,source:"locate",suggestions:[],boxes:[]}});
  });
  const request={action:"assist",mode:"locate",confirmed:true,id:"save",box:[0,0,.5,.5],x:5,y:9};
  await assert.rejects(api.noCodeCommand(state,request));
  await assert.rejects(api.noCodeCommand(teachScreen,{...request,confirmed:false}));
  const response=await api.noCodeCommand(teachScreen,request);
  assert.equal(response.assist.source,"locate");
  assert.deepEqual(calls,[["/api/nocode/command",{action:"assist",mode:"locate",confirmed:true,rev:"r1"}]]);
});

test("Excel mapping preserves names, leading zeroes and detail order, and rejects missing, oversized and reused columns",async()=>{
  const {sheetRows}=await lib();
  const sheet=[["B","Ref","A"],["B","001","A"]];
  assert.deepEqual(sheetRows(fields,sheet,[1,2,0]),[values]);
  for(const cols of [[0,1],[0,1,-1],[0,1,3],[0,1,1]])assert.equal(sheetRows(fields,sheet,cols),null);
  assert.equal(sheetRows(fields,[sheet[0],["foo"]],[1,2,0]),null);
  assert.equal(sheetRows(fields,[sheet[0],...Array(101).fill(sheet[1])],[1,2,0]),null);
});

test("a signed preview grants only the unchanged READY rows, never conflicts, unrecognized states or modified data",async()=>{
  const {maySubmit}=await lib();
  assert.equal(maySubmit(state,preview,[values]),true);
  const dup={...ready,reference:"002",values:{...values,"单号":"002"},status:"DUPLICATE"};
  assert.equal(maySubmit(state,{...preview,rows:[ready,dup]},[values,dup.values]),true);
  for (const status of ["CONFLICT","PENDING","UNKNOWN","POLICY","INVALID","UNVERIFIED","BLOCKED"])
    assert.equal(maySubmit(state,{...preview,rows:[ready,{...dup,status}]},[values,dup.values]),false);
  for (const changes of [{token:""},{expires:0},{rows:[]},{rows:[{...ready,reference:"2"}]},
    {rows:[{...ready,values:{...values,"明细二":"A"}}]},{rows:[{...ready,values:{...values,X:"Y"}}]}])
    assert.equal(maySubmit(state,{...preview,...changes},[values]),false);
  assert.equal(maySubmit({...state,stage:"blocked"},preview,[values]),false);
  assert.equal(maySubmit({...state,history:[{...result,verified:false}]},preview,[values]),false);
  assert.equal(maySubmit(state,{...preview,rows:[dup]},[dup.values]),false);
});

test("same-batch duplicates can only verify the single READY row with matching values",async t=>{
  const {maySubmit}=await lib();
  const skipped={...ready,status:"DUPLICATE"};
  const quote={...preview,rows:[ready,skipped]};
  assert.equal(maySubmit(state,quote,[values,values]),true);
  assert.equal(maySubmit(state,{...preview,rows:[ready,ready]},[values,values]),false);
  const altered={...values,"明细一":"Z"};
  assert.equal(maySubmit(state,{...preview,rows:[ready,{...skipped,values:altered}]},[values,altered]),false);
  t.mock.method(globalThis,"fetch",async (_,opts)=>Response.json(JSON.parse(opts.body).action==="preview"
    ? {state,preview:quote} : {state:{...state,history:[result]},results:[result,skipped]}));
  const {preview:p}=await api.noCodeCommand(state,{action:"preview",rows:[values,values]});
  const {results}=await api.noCodeExecute(state,p,true);
  assert.deepEqual(results.map(r=>r.status),["VERIFIED","DUPLICATE"]);
});

test("retrying a lost stop targets the same revision while execute stays in flight and cannot replay",async t=>{
  let finish;
  const calls=[];
  t.mock.method(globalThis,"fetch",async (path,opts)=>{
    assert.equal(path,"/api/nocode/command");
    const payload=JSON.parse(opts.body);
    calls.push(payload);
    if(payload.action==="preview") return Response.json({state,preview});
    if(payload.action==="execute") return new Promise(resolve=>{
      finish=()=>resolve(Response.json({state:{...state,history:[result]},results:[result]}));
    });
    if(calls.length===3)throw Error("response lost");
    return Response.json({stop_requested:true});
  });
  await api.noCodeCommand(state,{action:"preview",rows:[values]});
  const execution=api.noCodeExecute(state,preview,true);
  await assert.rejects(api.noCodeStop(state.rev),/response lost/);
  await assert.rejects(api.noCodeExecute(state,preview,true));
  await api.noCodeStop(state.rev);
  assert.deepEqual(calls.at(-1),{action:"stop",rev:state.rev,confirmed:true});
  assert.deepEqual(calls.at(-2),calls.at(-1));
  await assert.rejects(api.noCodeExecute(state,preview,true));
  finish();
  assert.equal((await execution).results[0].status,"VERIFIED");
  assert.deepEqual(calls.map(c=>c.action),["preview","execute","stop","stop"]);
});

test("a lost execute keeps stop on its original revision through a failed and an unchanged status load",async t=>{
  const {executionComplete}=await lib();
  const catalog={enabled:true,apps:[],state};
  let loads=0;
  const calls=[];
  t.mock.method(globalThis,"fetch",async (path,opts)=>{
    if(path==="/api/nocode"){
      if(++loads===1) throw Error("status lost");
      return Response.json(loads===2 ? catalog : {...catalog,state:{...state,rev:"r2"}});
    }
    const body=JSON.parse(opts.body);
    calls.push(body);
    if(body.action==="preview")return Response.json({state,preview});
    if(body.action==="execute")throw Error("execute lost");
    return Response.json({stop_requested:true});
  });
  const quote=await api.noCodeCommand(state,{action:"preview",rows:[values]});
  const rev=quote.state.rev;
  await assert.rejects(api.noCodeExecute(quote.state,quote.preview,true),/execute lost/);
  await assert.rejects(api.noCode(),/status lost/);
  assert.equal(executionComplete(rev),false);
  assert.equal(executionComplete(rev,{catalog:await api.noCode()}),false);
  await api.noCodeStop(rev);
  assert.deepEqual(calls.at(-1),{action:"stop",rev:"r1",confirmed:true});
  assert.equal(executionComplete(rev,{catalog:await api.noCode()}),true);
  await assert.rejects(api.noCodeExecute(quote.state,quote.preview,true));
  assert.deepEqual(calls.map(c=>c.action),["preview","execute","stop"]);
});

test("ambiguous results and disabled or malformed status do not retire stop",async()=>{
  const {executionComplete}=await lib();
  const next={...state,rev:"r2"};
  const catalog={enabled:true,apps:[],state:next};
  for(const response of [{...catalog,enabled:false},{...catalog,state:{...state,rev:""}},
    {...catalog,state:undefined},{...catalog,state:{rev:"r2"}},{state:next,results:[result]}])
    assert.equal(executionComplete(state.rev,{catalog:response}),false);
  for(const reply of [{state:next,results:[]},{state:next,results:[{...result,status:"UNVERIFIED"}]},
    {state:{...next,stage:"blocked"},results:[result]}])assert.equal(executionComplete(state.rev,{reply}),false);
  assert.equal(executionComplete(state.rev,{reply:{state:next,results:[result]}}),true);
  assert.equal(executionComplete(state.rev,{catalog:{...catalog,state:null}}),true);
  assert.equal(executionComplete(state.rev,{catalog:{...catalog,state:{...next,stage:"blocked"}}}),true);
});

test("malformed stop receipt stays unconfirmed",async t=>{
  t.mock.method(globalThis,"fetch",async()=>Response.json({stop_requested:"true"}));
  await assert.rejects(api.noCodeStop(state.rev));
});

test("exact, evidenced one-row readback is required in both the current batch and restored history",async()=>{
  const {safeStatus}=await lib();
  assert.equal(safeStatus(fields,result),"VERIFIED");
  assert.equal(safeStatus(fields,result,{...values,"明细二":"Z"}),"UNVERIFIED");
  for(const changes of [{verified:false},{verified:"true"},{reference:"1"},{action_id:""},{run_id:""},
    {audit_sha256:"oops"},{readback:{...values,"明细一":"B"}},{values:null},{readback:{...values,extra:"A"}},
    {values:{"单号":"001"},readback:{"单号":"001"}}])
    assert.equal(safeStatus(fields,{...result,...changes}),"UNVERIFIED");
});

test("archive exports safe statuses and neutralizes formula cells, embedded quotes and separators",async()=>{
  const {resultsCSV}=await lib();
  const text=resultsCSV(fields,[{...result,reason:'  =1,"hi"',action_id:"@x",audit_sha256:"",run_id:"\t+cmd"}]);
  assert.match(text,/UNVERIFIED/);
  assert.doesNotMatch(text,/"VERIFIED"/);
  assert.ok(text.includes('"\'  =1,""hi"""'));
  assert.ok(text.includes('"\'@x"'));
  assert.doesNotMatch(text,/"\t\+cmd"/);
  assert.ok(text.includes('"001"'));
});

test("authenticated commands bind revision and file, and an uncertain execution cannot replay after timeout",async t=>{
  const calls=[];
  api.setApiKey("fixture");
  t.after(()=>api.setApiKey(""));
  t.mock.method(globalThis,"fetch",async (path,opts)=>{
    assert.equal(opts.headers.get("X-API-Key"),"fixture");
    assert.equal(opts.redirect,"error");
    assert.equal(opts.cache,"no-store");
    const b=opts.body instanceof FormData ? [opts.body.get("rev"),opts.body.get("file").name] : opts.body&&JSON.parse(opts.body);
    calls.push([path,b]);
    if(b?.action==="execute")throw Error("disconnected");
    if(b?.action==="preview")return Response.json({state,preview});
    if(!b)return Response.json({enabled:true,apps:[],state});
    return Response.json({state});
  });
  assert.equal(typeof api.noCode,"function");
  assert.equal((await api.noCode()).state.app,"local");
  await api.noCodeCommand(null,{action:"open",app:"local",confirmed:true});
  await api.noCodeCommand(state,{action:"scan"});
  await api.noCodeCommand(state,{action:"sheet",file:new File([""],"fixture.xlsx")});
  const quote=await api.noCodeCommand(state,{action:"preview",rows:[values]});
  await assert.rejects(api.noCodeExecute(state,quote.preview,false));
  await assert.rejects(api.noCodeExecute({...state,rev:"other"},quote.preview,true));
  const first=api.noCodeExecute(state,quote.preview,true);
  await assert.rejects(api.noCodeExecute(state,quote.preview,true));
  await assert.rejects(first,/disconnected/);
  await assert.rejects(api.noCodeExecute(state,quote.preview,true));
  assert.deepEqual(calls,[
    ["/api/nocode",undefined],["/api/nocode/command",{action:"open",app:"local",confirmed:true}],
    ["/api/nocode/command",{rev:"r1",action:"scan"}],["/api/nocode/sheet",["r1","fixture.xlsx"]],
    ["/api/nocode/command",{rev:"r1",action:"preview",rows:[values]}],
    ["/api/nocode/command",{rev:"r1",action:"execute",token:"secret",confirmed:true}]
  ]);
});

test("missing responses cannot be counted as a clean batch",async t=>{
  t.mock.method(globalThis,"fetch",async (_,opts)=>Response.json(JSON.parse(opts.body).action==="preview"
    ? {state,preview} : {state,results:[]}));
  const {preview:p}=await api.noCodeCommand(state,{action:"preview",rows:[values]});
  await assert.rejects(api.noCodeExecute(state,p,true));
});

test("a preview cannot be altered after receipt and a wrong execution receipt is downgraded",async t=>{
  const wrong={...result,values:{...values,"明细二":"X"},readback:{...values,"明细二":"X"}};
  t.mock.method(globalThis,"fetch",async (_,opts)=>{
    const {action}=JSON.parse(opts.body);
    return Response.json(action==="preview"?{state,preview}:{state:{...state,history:[wrong]},results:[wrong]});
  });
  assert.equal(typeof api.noCodeExecute,"function");
  const quote=await api.noCodeCommand(state,{action:"preview",rows:[values]});
  quote.preview.token="other";
  await assert.rejects(api.noCodeExecute(state,quote.preview,true));
  const fresh=await api.noCodeCommand(state,{action:"preview",rows:[values]});
  const reply=await api.noCodeExecute(state,fresh.preview,true);
  assert.equal(reply.results[0].status,"UNVERIFIED");
  assert.equal(reply.state.history[0].status,"UNVERIFIED");
});

const server=await createServer({root:fileURLToPath(new URL("../",import.meta.url)),configFile:false,
  server:{middlewareMode:true,hmr:false,watch:null},optimizeDeps:{noDiscovery:true}});
after(()=>server.close());
async function html(part,props) {
  const ui=await server.ssrLoadModule("/src/components/NoCode.tsx");
  return renderToStaticMarkup(createElement(ui[part],{lang:"zh",state,...props}));
}

const isolated={...teachScreen,private_input:true};
const lookup={id:"view",kind:"button",label:"View records",enabled:true,options:[],value:""};
const completion={can_save:false,blockers:["NO_INPUT","MISSING_FIELDS","INCOMPLETE_LEDGER"],
  missing:["f0"],omitted:0,mismatches:[],verified:0,save_id:"save",lookup_id:"view",columns:[],sources:[]};
const fresh={...isolated,version:"",table:"",tables:[],controls:[...isolated.controls,lookup],completion};
const ledger_route={label:"View records",checked:true,table_count:1};
const filled={...fresh,steps:[fields[0]],fields:[fields[0]],ledger_route,
  controls:[{...fresh.controls[0],value:"001"},...fresh.controls.slice(1)],
  completion:{...completion,missing:[],verified:1,columns:[3],sources:["tabular"],can_save:true,blockers:[]}};

test("private teaching identifies missing and mismatched fields, disabled saves and list coverage",async()=>{
  const screen={...filled,controls:filled.controls.map(c=>c.id==="save"?{...c,enabled:false}:c),
    completion:{...filled.completion,can_save:false,verified:0,omitted:2,missing:["f1"],mismatches:["f0"],
      blockers:["MISSING_FIELDS","MISMATCH","DISABLED","COVERAGE","secret-diagnostic"]}};
  for(const lang of ["zh","en"]){
    const render=state=>html("Teaching",{lang,state});
    const shown=await render(screen);
    assert.match(shown,/data-testid="nc-completion"/);
    assert.match(shown,lang==="zh"?/已核对 0.*未示范 1.*项目.*未识别 2.*不一致 1.*编号/:
      /Verified 0.*Unrecorded 1.*项目.*Omitted 2.*Mismatch.*1.*编号/);
    assert.match(shown,lang==="zh"?/保存按钮已禁用.*台账列数 3.*制表符.*列数不足/:
      /Save button disabled.*List columns 3.*Tab-separated.*Too few columns/);
    assert.doesNotMatch(shown,/secret-diagnostic|MISSING_FIELDS|DISABLED/);
    assert.match(await render(filled),lang==="zh"?/唯一保存按钮可用/:/Single save button enabled/);
    assert.match(await render({...fresh,completion:{...completion,save_id:"",blockers:["AMBIGUOUS_SAVE"]}}),
      lang==="zh"?/无法确定唯一保存按钮/:/No unique save button/);
    for(const change of [{stage:"ready"},{private_input:false},{completion:undefined}])
      assert.doesNotMatch(await render({...fresh,...change}),/nc-completion/);
  }
});

test("only the locally permitted save can be selected and dispatched as a teaching save",async t=>{
  const calls=[];
  t.mock.method(globalThis,"fetch",async(_,opts)=>{
    calls.push(JSON.parse(opts.body));
    return Response.json({state:mapping});
  });
  const save={action:"record",id:"save",role:"save",name:"",value:"",confirmed:true};
  for(const [report,allowed] of [[filled.completion,true],[completion,false],[{...filled.completion,can_save:1},false],
    [{...filled.completion,save_id:"other"},false],[null,false],[undefined,true]]){
    const screen={...filled,completion:report};
    const form=await html("RecordStep",{state:screen,control:screen.controls[2]});
    assert.equal(/value="save" disabled/.test(form),!allowed);
    if(allowed)await api.noCodeCommand(screen,save);
    else await assert.rejects(api.noCodeCommand(screen,save));
  }
  await assert.rejects(api.noCodeCommand(filled,{...save,role:"open"}));
  await assert.rejects(api.noCodeCommand(filled,{...save,role:"other"}));
  assert.deepEqual(calls,[{...save,rev:"r1"},{...save,rev:"r1"}]);
});

test("business-only register discloses the missing ID before saving",async()=>{
  const {resultsCSV}=await lib();
  const screen={...filled,completion:{...filled.completion,sources:["business_columns"]}};
  assert.match(await html("Teaching",{state:screen,lang:"zh"}),/系统 ID.*首笔/);
  assert.match(await html("Teaching",{state:screen,lang:"en"}),/system ID.*first record/);
  assert.match(resultsCSV([], [{reference:"X",verification_scope:"BUSINESS_FIELDS_ONLY",unread:["ID"],values:{},readback:{}}]),/BUSINESS_FIELDS_ONLY.*ID/);
});

test("read-only lookup requires a clean private session, a unique enabled target and explicit consent",async t=>{
  const calls=[];
  t.mock.method(globalThis,"fetch",async(path,opts)=>{
    calls.push([path,JSON.parse(opts.body)]);
    return Response.json({state:{...fresh,rev:"r2",ledger_route}});
  });
  const op={action:"lookup",id:"view",confirmed:true};
  for(const lang of ["zh","en"]){
    const page=await html("Teaching",{lang,state:fresh});
    assert.match(page,/data-testid="nc-lookup-consent"/);
    assert.doesNotMatch(page,/nc-lookup-consent"[^>]+checked/);
    assert.match(page,/data-testid="nc-lookup"[^>]+disabled/);
    assert.match(page,lang==="zh"?/空白测试.*View records.*只读.*重开.*复用/:/clean test.*View records.*read-only.*reopen.*reuse/i);
    const lookupOnly=await html("Teaching",{lang,state:{...fresh,controls:[lookup]}});
    assert.doesNotMatch(lookupOnly,/未识别到可用项目|No usable item found/);
  }
  for(const change of [{private_input:1},{steps:[fields[0]]},{stage:"map"},{ledger_route},{rev:""},
      {completion:{...completion,lookup_id:""}},{controls:[...fresh.controls,lookup]},
      {controls:[{...lookup,enabled:false}]},{controls:[{...lookup,kind:"text"}]}]){
    const screen={...fresh,...change};
    assert.doesNotMatch(await html("Teaching",{state:screen}),/nc-lookup/);
    await assert.rejects(api.noCodeCommand(screen,op));
  }
  await assert.rejects(api.noCodeCommand(fresh,{...op,confirmed:1}));
  await assert.rejects(api.noCodeCommand(fresh,{...op,id:"save"}));
  await assert.rejects(api.noCodeCommand(fresh,{...op,action:"record",role:"open",name:"",value:""}));
  await api.noCodeCommand(fresh,{...op,x:1,y:2,role:"save",value:"ignore"});
  assert.deepEqual(calls,[["/api/nocode/command",{...op,rev:"r1"}]]);
});

test("route and teaching save evidence remain separate from business receipts after teaching",async()=>{
  const saved={dispatched:true,observed:true,persisted:true,checks:2,reason:"VERIFIED"};
  for(const lang of ["en","zh"]){
    const render=teaching_save=>html("NoCodeSession",{lang,state:{...mapping,ledger_route,teaching_save,private_input:true}});
    const shown=await render(saved);
    assert.match(shown,/nc-ledger-route.*View records/);
    assert.match(shown,lang==="zh"?/示范保存.*已发出.*原页已匹配.*重开核对 2.*已确认写入.*业务回执/:
      /Teaching save.*Dispatched.*Sample matched on original page.*Reopen checks 2.*Persistence verified.*business receipt/);
    assert.doesNotMatch(shown,/nc-lookup|nc-adapter|nc-completion/);
    for(const change of [{dispatched:false},{checks:1},{checks:0},{persisted:false},{reason:"unsafe-raw-message"}]){
      const incomplete=await render({...saved,...change});
      assert.doesNotMatch(incomplete,/Persistence verified|已确认写入|unsafe-raw-message/);
      assert.match(incomplete,lang==="zh"?/写入待核实/:/Persistence unverified/);
    }
    assert.match(await render({...saved,observed:false,persisted:false,reason:"NO_DELTA"}),
      lang==="zh"?/台账没有新增记录/:/No new list entry/);
    assert.match(await render({...saved,checks:1,persisted:false,reason:"READBACK_PENDING"}),
      lang==="zh"?/写入待核实.*发布时再次核对/:/Persistence unverified.*Recheck on publish/);
  }
});

test("a separate list can confirm the teaching save on two reopens without an immediate on-page match",async()=>{
  const teaching_save={dispatched:true,observed:false,persisted:true,checks:2,reason:"VERIFIED"};
  const screen={...state,ledger_route,teaching_save,private_input:true};
  for(const lang of ["zh","en"]){
    const shown=await html("NoCodeSession",{lang,state:screen});
    assert.match(shown,lang==="zh"?/原页未匹配.*已确认写入/:/No match on original page.*Persistence verified/);
    assert.match(shown,/nc-adapter" data-state="published"/);
    assert.doesNotMatch(shown,/nc-adapter" data-state="verified"/);
  }
});

const recordText={action:"record",id:"f0",role:"field",name:"编号",value:"样例 7",confirmed:true};
const ineligible=[
  teachScreen,{...isolated,private_input:1},{...isolated,stage:"map"},
  {...isolated,steps:[fields[0]]},{...isolated,controls:[...isolated.controls,isolated.controls[0]]},
  ...[{enabled:1},{kind:"select"},{kind:"button"},{value:" "},{value:null},{cell:null},{label:"Messages"},
    {label:"Ｐａｓｓｗｏｒｄ"},{label:"验证码"},{label:"Secret token"},{label:"Ref\u202EId"},
    {cell:{row:1,column:1,header:"Ref"}}].map(change=>({...isolated,controls:[{...isolated.controls[0],...change}]})),
];
test("private control consent starts unchecked and is limited to one available empty text field",async()=>{
  for(const lang of ["en","zh"]) {
    const form=await html("RecordStep",{lang,state:isolated,control:isolated.controls[0]});
    assert.match(form,/data-testid="nc-cua-consent"/);
    assert.doesNotMatch(form,/nc-cua-consent"[^>]*checked/);
    assert.match(form,lang==="zh"?/重演/:/replay/i);
    for(const state of ineligible)
      assert.doesNotMatch(await html("RecordStep",{lang,state,control:state.controls[0]}),/nc-cua-consent/);
  }
});
test("private record sends only the method flag to the local command endpoint after explicit consent",async t=>{
  const requests=[];
  t.mock.method(globalThis,"fetch",async(path,opts)=>{
    requests.push([path,JSON.parse(opts.body),opts.redirect,opts.mode]);
    return Response.json({state:isolated});
  });
  const approved={...recordText,cua:true};
  for(const screen of ineligible)await assert.rejects(api.noCodeCommand(screen,approved));
  await assert.rejects(api.noCodeCommand(ineligible.at(-1),{...approved,blank:true}));
  for(const change of [{cua:1},{cua:false},{cua:null},{cua:"true"},{id:"save"},{role:"open"},{blank:true},
    {confirmed:1},{value:""},{value:"x\ny"},{value:"x".repeat(121)},{value:{key:"Enter"}},{name:"@x"}])
    await assert.rejects(api.noCodeCommand(isolated,{...approved,...change}));
  await assert.rejects(api.noCodeCommand(isolated,{action:"scan",cua:true}));
  await api.noCodeCommand(isolated,recordText);
  await api.noCodeCommand(isolated,{...approved,tools:["click"],key:"Enter",x:1,y:2,url:"https://example.invalid"});
  assert.deepEqual(requests,[
    ["/api/nocode/command",{...recordText,rev:"r1"},"error","same-origin"],
    ["/api/nocode/command",{...approved,rev:"r1"},"error","same-origin"],
  ]);
});
test("last CUA evidence survives closing visual help and never renders raw trace strings",async()=>{
  const trace={action_id:"hidden-id",control:"hidden-control",tools:["click","type_text"],verified:true};
  const steps=[{...fields[0],cua:true}];
  for(const lang of ["en","zh"]){
    const render=last=>html("NoCodeSession",{lang,state:{...isolated,steps,cua_trace:[trace,last]}});
    const ok=await render(trace);
    assert.match(ok,/nc-cua-step/);
    assert.match(ok,/data-testid="nc-cua-trace" data-state="verified"/);
    assert.match(ok,/click 1.*type_text 1/);
    assert.doesNotMatch(ok,/hidden-id|hidden-control/);
    const stopped=await render({...trace,tools:["click"],verified:false});
    assert.match(stopped,/data-testid="nc-cua-trace" data-state="stopped"/);
    assert.match(stopped,/click 1.*type_text 0/);
    for(const invalid of [null,{...trace,verified:"true"},{...trace,tools:["click"]},
      {...trace,tools:["type_text","click"]},{...trace,tools:["untrusted-tool"]}])
      assert.doesNotMatch(await render(invalid),/data-state="verified"|untrusted-tool/);
  }
});

test("published sessions identify only explicitly recorded CUA steps even before the first run",async()=>{
  const steps=[{...fields[0],cua:true},{...fields[1],cua:"true"},fields[2]];
  for(const lang of ["zh","en"]){
    const session=await html("NoCodeSession",{lang,state:{...state,steps}});
    assert.match(session,/data-testid="nc-cua-step"[^>]*>[^<]*#1[^<]*单号/);
    assert.equal(session.match(/nc-cua-step/g)?.length,1);
    assert.doesNotMatch(session,/nc-cua-trace/);
  }
});

test("bilingual stop permits manual retry only while running and unconfirmed",async()=>{
  for(const lang of ["zh","en"]){
    const ready=await html("ExecutionStop",{lang,running:true});
    assert.match(ready,/data-testid="nc-stop"/);
    assert.doesNotMatch(ready,/disabled/);
    const retry=await html("ExecutionStop",{lang,running:true,status:"unconfirmed"});
    assert.match(retry,lang==="zh" ? /重试停止/ : /Retry stop/);
    assert.doesNotMatch(retry,/disabled|Resume|恢复执行/);
    const lost=await html("ExecutionStop",{lang,running:true,uncertain:true,status:"unconfirmed"});
    assert.match(lost,lang==="zh" ? /后台可能仍在执行/ : /may still be running/);
    assert.match(lost,/data-testid="nc-stop"/);
    assert.doesNotMatch(lost,/disabled|Resume|恢复执行/);
    assert.doesNotMatch(await html("ExecutionStop",{lang,running:false,status:"unconfirmed"}),/<button/);
    for(const status of ["requesting","requested"]){
      const stopped=await html("ExecutionStop",{lang,running:true,status});
      assert.match(stopped,/disabled/);
      assert.doesNotMatch(stopped,/Resume|恢复执行/);
    }
  }
});

test("private catalog has a direct entry, disabled host provides bilingual startup guidance",async()=>{
  const {AppsCatalogView}=await server.ssrLoadModule("/src/components/AppsCatalogView.tsx");
  const catalog=allowNoCode=>renderToStaticMarkup(createElement(AppsCatalogView,
    {lang:"zh",webProfiles:[],desktopProfiles:[],catalogState:"ready",allowNoCode}));
  assert.ok(catalog(true).includes("#nocode"));
  assert.ok(!catalog(false).includes("#nocode"));
  for (const lang of ["zh","en"]) {
    const guide=await html("NoCodeStart",{lang,enabled:false,apps:[]});
    assert.match(guide,/Start-NoCode\.bat/);
    assert.match(guide,/NoCode-Inbox/);
    assert.doesNotMatch(guide,/data-testid="nc-open"/);
  }
});

test("recording lists distinct detail controls, requires explicit final-save choice and stops at unknown controls",async()=>{
  const controls=fields.map(f=>({...f,value:"",enabled:true}));
  const teach={...state,stage:"teach",steps:[],controls:[...controls,{...controls[0],id:"b",kind:"button",label:"Write"}]};
  const s=await html("Teaching",{state:teach});
  assert.match(s,/data-testid="nc-control-1"/);
  assert.match(s,/data-testid="nc-control-2"/);
  assert.doesNotMatch(s,/data-testid="nc-record"/);
  const none=await html("Teaching",{state:{...teach,controls:[]}});
  const prior=await html("Teaching",{state:{...teach,steps:[{...teach.controls[3],role:"open",name:""}]}});
  assert.match(prior,/data-testid="nc-control-3"[^>]*disabled/);
  assert.match(none,/未识别/);
  assert.doesNotMatch(none,/data-testid="nc-record"/);
  const button=await html("RecordStep",{state:{...teach,steps:fields},control:teach.controls[3]});
  assert.match(button,/data-testid="nc-role"/);
  assert.match(button,/data-testid="nc-record"[^>]*disabled/);
});

test("each grid edit requires an empty-template confirmation without changing ordinary controls",async t=>{
  const cell={row:1,column:2,header:"Item"};
  const grid={...teachScreen.controls[0],cell};
  const screen={...teachScreen,controls:[grid]};
  const calls=[];
  t.mock.method(globalThis,"fetch",async (_,opts)=>{
    calls.push(JSON.parse(opts.body));
    return Response.json({state:screen});
  });
  const record={action:"record",id:grid.id,role:"field",name:"Item 1",value:"Blue",confirmed:true};
  for(const lang of ["zh","en"]) {
    for(const steps of [[],[{...fields[1],cell}]]) {
      const form=await html("RecordStep",{lang,state:{...screen,steps},control:grid});
      assert.match(form,/data-testid="nc-blank-consent"/);
      assert.doesNotMatch(form,/data-testid="nc-blank-consent"[^>]*checked/);
      assert.match(form,/\(null\)/);
      assert.match(form,/data-testid="nc-record"[^>]*disabled/);
    }
    const ordinary=await html("RecordStep",{lang,state:teachScreen,control:teachScreen.controls[0]});
    assert.doesNotMatch(ordinary,/nc-blank-consent/);
  }
  const nonempty={...screen,controls:[{...grid,value:"(null)"}]};
  assert.match(await html("Teaching",{state:nonempty}),/data-testid="nc-control-0"[^>]*disabled/);
  await assert.rejects(api.noCodeCommand(screen,record));
  await assert.rejects(api.noCodeCommand(screen,{...record,blank:"true"}));
  await assert.rejects(api.noCodeCommand(nonempty,{...record,blank:true}));
  await api.noCodeCommand(screen,{...record,blank:true,x:1,y:2});
  await api.noCodeCommand(teachScreen,record);
  assert.deepEqual(calls,[{...record,rev:"r1",blank:true},{...record,rev:"r1"}]);
});

test("save stays unavailable while any visible detail cell remains unrecorded",async()=>{
  const grid={...teachScreen.controls[0],cell:{row:1,column:1,header:"Item"}};
  const button=teachScreen.controls[2];
  for (const steps of [[],[fields[0]]]) {
    const screen={...teachScreen,controls:[grid,button],steps};
    const teaching=await html("Teaching",{state:screen});
    const form=await html("RecordStep",{state:screen,control:button});
    if (steps.length){
      assert.match(teaching,/data-testid="nc-grid-progress" data-remaining="0"/);
      assert.doesNotMatch(form,/value="save" disabled/);
    } else {
      assert.match(teaching,/data-testid="nc-grid-progress" data-remaining="1"/);
      assert.match(form,/value="save" disabled/);
    }
  }
});

test("edited steps preserve original indices, reject duplicate field names and cannot replay save",async()=>{
  const {validEdits}=await lib();
  const edits=[{index:2,name:"new"},{index:0,name:"Ref"}];
  assert.equal(validEdits(fields,edits),true);
  for(const invalid of [[],[edits[0],edits[0]],[edits[0],{index:0,name:"new"}],
    [{index:6,name:"wrong"}],[{index:2,name:" "}],[{index:3,name:""}]]) {
    assert.equal(validEdits([...fields,{role:"save"}],invalid),false);
  }
});

test("no implicit table, source column, field or submission approval in either language",async()=>{
  for(const lang of ["zh","en"]) {
    const form=await html("BatchInput",{lang});
    assert.match(form,/data-testid="nc-input-2"/);
    assert.match(form,/data-testid="nc-preview"[^>]*disabled/);
    const map=await html("Mapping",{lang,state:{...state,stage:"map",table:""}});
    assert.match(map,/data-testid="nc-table"/);
    assert.match(map,/data-testid="nc-reference"/);
    assert.match(map,/data-testid="nc-publish"[^>]*disabled/);
    const edit=await html("Teaching",{lang,state:{...state,stage:"teach"}});
    assert.match(edit,/data-testid="nc-edit"/);
  }
});

test("an exact teaching proposal preselects all fields but never approves publishing",async()=>{
  for (const lang of ["zh","en"]) {
    const shown=await html("NoCodeSession",{lang,state:mapping});
    assert.match(shown,/data-testid="nc-proposal" data-mode="rows" data-lines="2"/);
    assert.match(shown,/data-testid="nc-table"[^>]*>.*?<option value="items" selected/);
    assert.match(shown,/data-testid="nc-reference"[^>]*>.*?<option value="0" selected/);
    for(const [i,column] of [1,0,0].entries()){
      const control=shown.match(new RegExp('data-testid="nc-ledger-'+i+'"[^>]*>(.*?)</select>'));
      assert.match(control?.[1]??"",new RegExp('value="'+column+'" selected'));
    }
    assert.match(shown,/data-testid="nc-column-group-0"[^>]*>[^<]*Name[^<]*明细一[^<]*明细二/);
    assert.match(shown,/data-testid="nc-record-group-0" data-lines="2"[^>]*>[^<]*002/);
    assert.match(shown,/data-testid="nc-record-group-1" data-lines="2"[^>]*>[^<]*001/);
    assert.ok(shown.includes(proposal.proof));
    assert.doesNotMatch(shown,/data-testid="nc-publish-consent"[^>]*checked/);
    assert.match(shown,/data-testid="nc-publish"[^>]*disabled/);
    const single=await html("Mapping",{lang,state:{...mapping,proposal:{...proposal,mode:"record",lines:1}}});
    assert.match(single,/data-testid="nc-proposal" data-mode="record" data-lines="1"/);
    assert.doesNotMatch(single,/nc-record-group-/);
  }
});

test("incomplete, unbound or inconsistent proposal evidence falls back to empty manual mapping",async()=>{
  const variants=[{tables:[ledger,ledger]},{tables:[{...ledger,complete:false}]},{tables:[{...ledger,rows:[["X"]]}]},
    {tables:[{...ledger,rows:[ledger.rows[0],ledger.rows[2],ledger.rows[1],ledger.rows[3]]}]},
    {fields:[{...mapping.fields[0],kind:"check"},...mapping.fields.slice(1)]},
    ...[{table:"unknown"},{columns:[1,0]},{columns:[1,.5,0]},{columns:[1,0,2]},{reference:3},{reference:.5},
      {mode:"guess"},{proof:"not a digest"},{lines:0},{lines:5},{mode:"record"}]
      .map(changes=>({proposal:{...proposal,...changes}}))];
  for(const change of variants){
    const shown=await html("Mapping",{state:{...mapping,...change}});
    assert.doesNotMatch(shown,/nc-proposal"|nc-ledger-|nc-record-group-/);
    assert.match(shown,/data-testid="nc-table"/);
    assert.match(shown,/data-testid="nc-publish"[^>]*disabled/);
    assert.match(shown,/data-testid="nc-mapping-help"/);
  }
});

test("only the exact confirmed mapping may publish the current proposal digest",async t=>{
  const calls=[];
  t.mock.method(globalThis,"fetch",async (_,opts)=>{
    calls.push(JSON.parse(opts.body));
    return Response.json({state});
  });
  const command={action:"publish",table:"items",columns:[1,0,0],reference:0,confirmed:true};
  const bound={...command,proposal:proposal.proof};
  for(const change of [{proposal:"c".repeat(64)},{columns:[1,1,0]},{reference:1},{table:"elsewhere"},{confirmed:false}])
    await assert.rejects(api.noCodeCommand(mapping,{...bound,...change}));
  await api.noCodeCommand(mapping,command);
  await api.noCodeCommand(mapping,{...command,columns:[1,1,0]});
  await api.noCodeCommand({...mapping,proposal:undefined},command);
  assert.deepEqual(calls,[{...bound,rev:"r1"},{...command,columns:[1,1,0],rev:"r1"},{...command,rev:"r1"}]);
});

test("visual help starts collapsed and only locates available known controls after an explicit request",async()=>{
  for(const lang of ["zh","en"]) {
    const start=await html("Teaching",{lang,state:teachScreen});
    assert.match(start,/data-testid="nc-vision"[^>]*aria-expanded="false"/);
    assert.doesNotMatch(start,/<img |data-testid="nc-(ocr|model|record)"/);
    for (const source of ["ocr","model"]) {
      const shown=await html("Teaching",{lang,state:teachScreen,assist:{...assist,source}});
      assert.match(shown,/data-testid="nc-vision-consent"/);
      for(const id of ["ocr","model"])assert.match(shown,new RegExp('data-testid="nc-'+id+'"[^>]*disabled'));
      assert.ok(shown.includes("data:image/png;base64,"+assist.image));
      assert.match(shown,/left:25%;top:5%;width:30%;height:10%/);
      assert.match(shown,/data-testid="nc-suggestion-0"/);
      assert.match(shown,/data-testid="nc-suggestion-2"/);
      assert.doesNotMatch(shown,/BadBox|data-testid="nc-(suggestion-1|record|role|sample)"/);
    }
    const missing=await html("Teaching",{lang,state:teachScreen,assist:{...assist,source:"unavailable",image:"",note:"Offline"}});
    assert.match(missing,/Offline/);
    assert.doesNotMatch(missing,/<img |data-testid="nc-suggestion/);
  }
});

test("numbered image controls use only eligible known targets with valid geometry and one-based grid positions",async()=>{
  const box=[.25,.05,.3,.1];
  const grid={...teachScreen.controls[0],cell:{row:2,column:3,header:"Qty"},box};
  const controls=[grid,{...teachScreen.controls[1],box},{...teachScreen.controls[2],box:[.99,0,.4,.2]},
    {...grid,id:"past"},{...grid,id:"ambiguous"},{...grid,id:"ambiguous"},
    {...grid,id:"bad",box:[0,0,.5,-1],cell:{row:0,column:0,header:"Invalid"}},
    {...grid,id:"unsupported",kind:"select",options:[]},{...grid,id:"zero",box:[0,0,0,.1]},
    {...grid,id:"string",box:["0",0,.2,.3]},{...grid,id:"disabled",enabled:"false"}];
  const screen={...teachScreen,controls,steps:[{...fields[1],id:"past"}]};
  for (const lang of ["zh","en"]) {
    const initial=await html("Teaching",{lang,state:screen});
    assert.match(initial,/data-testid="nc-cell-0"[^>]*data-row="2" data-column="3"[^>]*>[^<]*Qty/);
    assert.doesNotMatch(initial,/nc-pin-|nc-cell-6|<img |nc-locate/);
    for(const source of ["locate","ocr","model"]) {
      const shown=await html("Teaching",{lang,state:screen,assist:{...assist,source}});
      assert.match(shown,/data-testid="nc-locate"[^>]*disabled/);
      assert.deepEqual([...shown.matchAll(/data-testid="nc-pin-(\d+)"/g)].map(m=>m[1]),["0"]);
      assert.match(shown,/data-testid="nc-pin-0"[^>]*left:25%;top:5%;width:30%;height:10%/);
      assert.doesNotMatch(shown,/data-testid="nc-(record|role|sample)"/);
    }
    for(const change of [{image:"https://invalid.test/fake.png"},{source:"unavailable"}]) {
      const shown=await html("Teaching",{lang,state:screen,assist:{...assist,...change}});
      assert.doesNotMatch(shown,/nc-pin-|<img /);
    }
  }
});

test("local model status separates unused replies from unavailable service without echoing free text",async()=>{
  const model={...assist,source:"model",model:"local-model:1",modelCalled:true,elapsedMs:325,
    note:"Private raw note",caption:"Private caption",boxes:[{...assist.boxes[0],text:"Private model reply"}]};
  for(const lang of ["zh","en"]) {
    for(const [change,expected] of [[{},"draft"],[{suggestions:[]},"unused"],[{source:"unavailable"},"unused"],
        [{source:"unavailable",modelCalled:false},"unavailable"],[{modelCalled:"false"},"unavailable"],[{modelCalled:false},"unavailable"]]) {
      const shown=await html("Teaching",{lang,state:teachScreen,assist:{...model,...change}});
      assert.match(shown,new RegExp('data-model-status="'+expected+'"'));
      assert.match(shown,/local-model:1/);
      assert.doesNotMatch(shown,/Private|nc-record|nc-sample|nc-role/);
      if(expected!=="draft")assert.doesNotMatch(shown,/nc-suggestion-/);
      if(expected==="draft")assert.match(shown,/325 ms/);
    }
  }
});

test("rechecking a blocked batch or a contradictory receipt revokes verification in both lists and export",async()=>{
  const {reconcile}=await lib();
  const {resultsCSV}=await lib();
  const other={...values,"明细一":"Z"};
  for(const changed of [
    {stage:"blocked",history:[]},
    {stage:"blocked",history:[result]},
    {history:[{...result,verified:false,status:"UNVERIFIED"}]},
    {history:[{...result,reference:"other",status:"UNVERIFIED"}]},
    {history:[{...result,run_id:"new",status:"PENDING"}]},
    {history:[{...result,action_id:"different"}]},
    {history:[{...result,values:other,readback:other}]},
  ]){
    const current={...state,...changed};
    const markup=await html("NoCodeSession",{state:current,results:[result]});
    assert.doesNotMatch(markup,/data-status="VERIFIED"|nc-next|nc-preview/);
    const checked=reconcile(current,[result]);
    assert.equal(checked.results[0].status,"UNVERIFIED");
    assert.equal(checked.results[0].verified,false);
    assert.match(resultsCSV(fields,checked.results),/"UNVERIFIED"/);
    assert.doesNotMatch(resultsCSV(fields,checked.state.history),/"VERIFIED"/);
  }
  const checked=reconcile({...state,history:[result]},[result]);
  assert.equal(checked.results[0].status,"VERIFIED");
});

test("an execution reply cannot overrule a fresh unresolved history from the server",async t=>{
  const history=[{...result,status:"UNVERIFIED",verified:false}];
  t.mock.method(globalThis,"fetch",async (_,opts)=>Response.json(JSON.parse(opts.body).action==="preview"
    ? {state,preview} : {state:{...state,stage:"blocked",history},results:[result]}));
  const {preview:p}=await api.noCodeCommand(state,{action:"preview",rows:[values]});
  const reply=await api.noCodeExecute(state,p,true);
  assert.equal(reply.results[0].status,"UNVERIFIED");
  assert.equal(reply.results[0].verified,false);
});

test("model drafts follow proposed order and show each role without triggering an action",async()=>{
  const open={...teachScreen.controls[2],id:"new",label:"New"};
  const screen={...teachScreen,controls:[...teachScreen.controls,open]};
  const suggestions=[{id:"new",label:"New",role:"open"},...assist.suggestions];
  for (const lang of ["zh","en"]) {
    const draft=await html("Teaching",{lang,state:screen,assist:{...assist,source:"model",suggestions}});
    const rows=[...draft.matchAll(/data-testid="nc-suggestion-(\d+)" data-role="(\w+)"/g)].map(m=>m.slice(1));
    assert.deepEqual(rows,[["3","open"],["0","field"],["2","save"]]);
    assert.ok(draft.includes(lang==="zh"?"流程草稿":"Workflow draft"));
    assert.doesNotMatch(draft,/data-testid="nc-(record|execute|role|sample)"/);
  }
});

test("published configuration becomes reusable only with a verified run of the published workflow",async()=>{
  for (const lang of ["zh","en"]) {
    const published=await html("NoCodeSession",{lang,state});
    assert.match(published,/data-testid="nc-adapter" data-state="published"/);
    const active=await html("NoCodeSession",{lang,state:{...state,history:[result]}});
    assert.match(active,/data-testid="nc-adapter" data-state="verified"/);
    for(const change of [{stage:"blocked"},{version:""},{history:[{...result,readback:{}}]}]){
      const htmlBlocked=await html("NoCodeSession",{lang,state:{...state,history:[result],...change}});
      assert.doesNotMatch(htmlBlocked,/data-state="verified"/);
    }
  }
});

test("published adapters require matching independent receipts, and keep grouped readback and proof visible",async()=>{
  const {reconcile,resultsCSV,maySubmit}=await lib();
  const first={...published,adapter:{...adapter,checks:0,verified:false},history:[]};
  assert.equal(maySubmit(first,preview,[values]),true);
  for (const lang of ["zh","en"]) {
    const initial=await html("NoCodeSession",{lang,state:first});
    assert.match(initial,/data-testid="nc-adapter" data-state="published"/);
    assert.match(initial,/data-testid="nc-preview"/);
    const success=await html("NoCodeSession",{lang,state:published,results:[result]});
    assert.match(success,/data-testid="nc-adapter" data-state="verified" data-mode="rows" data-lines="2" data-checks="1"/);
    assert.match(success,/data-testid="nc-record-group-1" data-lines="2"[^>]*>[^<]*001/);
    for (const digest of [published.version,adapter.proof,result.audit_sha256]) {
      assert.ok(success.includes("<code>"+digest+"</code>"));
      assert.ok(success.includes(digest.slice(0,12)+"…"+digest.slice(-8)));
    }
    const blocked=await html("NoCodeSession",{lang,state:{...published,stage:"blocked"}});
    assert.match(blocked,/data-testid="nc-adapter" data-state="blocked"/);
    assert.doesNotMatch(blocked,/data-state="verified"|nc-preview|nc-execute/);
  }
  for(const change of [{history:[]},{history:[{...result,verified:false}]},{version:""},
      ...[{verified:false},{verified:"true"},{checks:0},{checks:2},{mode:"record"},{lines:0},{proof:"fake"}]
        .map(patch=>({adapter:{...adapter,...patch}}))]) {
    const current={...published,...change};
    assert.equal(maySubmit(current,preview,[values]),false);
    const shown=await html("NoCodeSession",{state:current,results:[result]});
    assert.doesNotMatch(shown,/data-state="verified"|data-status="VERIFIED"|nc-preview|nc-execute|nc-next/);
    const reviewed=reconcile(current,[result]);
    assert.equal(reviewed.results[0].status,"UNVERIFIED");
    assert.doesNotMatch(resultsCSV(current.fields,reviewed.state.history),/"VERIFIED"/);
  }
});

test("a Windows receipt cannot approve a new preview or survive CSV export against an inconsistent list",async()=>{
  const {maySubmit,reconcile,resultsCSV,unresolved}=await lib();
  const next={...values,"单号":"003"};
  const quote={...preview,rows:[{...ready,reference:"003",values:next}]};
  const rows=rows=>({tables:[{...ledger,rows}]});
  const variants=[
    ["missing list",{tables:[]}],
    ["ambiguous list",{tables:[ledger,ledger]}],
    ["incomplete list",{tables:[{...ledger,complete:false}]}],
    ["lost line",rows([["A","001"]])],
    ["different record",rows([["C","002"],["D","002"]])],
    ["duplicate history",{history:[result,result],adapter:{...adapter,checks:2}}],
    ["conflicting reference",rows([["A","001"],["B","002"]])],
    ["swapped detail values",rows([["B","001"],["A","001"]])],
    ["changed value",rows([["A","001"],["Z","001"]])],
    ["repeated record",rows([...ledger.rows,["A","001"],["B","001"]])],
    ["ragged row",rows([["A","001"],["B","001","extra"]])],
  ];
  assert.equal(maySubmit(published,quote,[next]),true);
  for(const [name,change] of variants){
    const altered={...published,...change};
    assert.equal(maySubmit(altered,quote,[next]),false,name);
    const reviewed=reconcile(altered,[result]);
    assert.equal(unresolved(reviewed.state,reviewed.results),true,name);
    assert.equal(maySubmit(reviewed.state,quote,[next]),false,name);
    for(const records of [reviewed.results,reviewed.state.history]){
      assert.ok(records.every(r=>r.status==="UNVERIFIED" && r.verified===false),name);
      assert.doesNotMatch(resultsCSV(altered.fields,records),/"VERIFIED"/,name);
    }
    const page=await html("NoCodeSession",{state:altered,results:[result]});
    assert.match(page,/data-testid="nc-adapter" data-state="blocked"/,name);
    assert.doesNotMatch(page,/data-status="VERIFIED"|nc-next|nc-preview|nc-execute/,name);
  }
});

test("Windows row verification follows grid row addresses and checks shared values on every line",async()=>{
  const {unresolved}=await lib();
  const fields=[published.fields[0],published.fields[2],published.fields[1],
    {...published.fields[0],name:"Site",id:"f3",reference:false,column:2}];
  const readback={...values,Site:"HQ"};
  const history=[{...result,values:readback,readback}];
  const screen=rows=>({...published,fields,history,tables:[{...ledger,headers:["Name","Ref","Site"],rows}]});
  assert.equal(unresolved(screen([["A","001","HQ"],["B","001","HQ"]])),false);
  assert.equal(unresolved(screen([["A","001","HQ"],["B","001","X"]])),true);
});

test("Windows single-row lists verify distinct columns exactly and preserve the server's joined-cell decoder",async()=>{
  const {unresolved}=await lib();
  const single={...state,history:[result],adapter:{...adapter,lines:1,mode:"record"}};
  assert.equal(unresolved(single),false);
  const changed={...state.tables[0],rows:[["001","A","Z"]]};
  assert.equal(unresolved({...single,tables:[changed]}),true);
  const joined={...single,fields:fields.map(f=>({...f,column:0})),
    tables:[{...state.tables[0],headers:["Entry"],rows:[["Order #001 · A / B"]]}]};
  assert.equal(unresolved(joined),false);
  assert.equal(unresolved({...joined,tables:[{...joined.tables[0],complete:false}]}),true);
  assert.equal(unresolved({...joined,tables:[{...joined.tables[0],rows:[]}]}),true);
  const initial={...single,adapter:{...single.adapter,verified:false,checks:0},history:[],
    tables:[{...state.tables[0],headers:[],rows:[]}]};
  assert.equal(unresolved(initial),false);
  assert.equal(unresolved({...state,history:[result],tables:[]}),false);
});

test("a changed adapter cannot inherit preview consent or provide execution evidence",async t=>{
  let response;
  t.mock.method(globalThis,"fetch",async ()=>Response.json(response));
  const first={...published,adapter:{...adapter,checks:0,verified:false},history:[]};
  const command={action:"preview",rows:[values]};
  for(const altered of [undefined,{...first.adapter,proof:"e".repeat(64)},{...first.adapter,mode:"record",lines:1}]) {
    response={state:{...first,adapter:altered},preview};
    await assert.rejects(api.noCodeCommand(first,command));
  }
  response={state:first,preview};
  const quote=await api.noCodeCommand(first,command);
  response={state:{...published,adapter:{...adapter,proof:"e".repeat(64)}},results:[result]};
  await assert.rejects(api.noCodeExecute(first,quote.preview,true));
});

test("mapping is explicit and a blocked app offers only readback, while a batch never exposes the token",async()=>{
  const map=await html("Mapping",{state:{...state,stage:"map",tables:[{...state.tables[0],complete:false}]}});
  assert.match(map,/data-testid="nc-publish"[^>]*disabled/);
  const stopped=await html("NoCodeSession",{state:{...state,stage:"map",note:"UNVERIFIED"}});
  assert.doesNotMatch(stopped,/data-testid="nc-publish"/);
  for(const lang of ["zh","en"]){
    const blocked=await html("NoCodeSession",{lang,state:{...state,stage:"blocked",history:[{...result,verified:false}]}});
    assert.match(blocked,/data-testid="nc-recheck"/);
    assert.match(blocked,/data-status="UNVERIFIED"/);
    assert.doesNotMatch(blocked,/data-testid="nc-(execute|preview|open|record|publish)"/);
    const review=await html("ReviewBatch",{lang,preview,rows:[values],expiresAt:Date.now()+90000});
    assert.match(review,/data-testid="nc-execute"[^>]*disabled/);
    assert.doesNotMatch(review,/secret/);
    const noToken=await html("ReviewBatch",{lang,preview:{...preview,token:""},rows:[values],expiresAt:Date.now()+90000});
    assert.doesNotMatch(noToken,/data-testid="nc-execute"/);
    const expired=await html("ReviewBatch",{lang,preview,rows:[values],expiresAt:Date.now()-1000});
    assert.doesNotMatch(expired,/data-testid="nc-execute"/);
    const sheet=await html("BatchInput",{lang,sheet:[["B","Ref","A"],["B","001","A"]]});
    assert.match(sheet,/data-testid="nc-excel-2"/);
    assert.match(sheet,/data-testid="nc-preview"[^>]*disabled/);
    const verified=await html("NoCodeSession",{lang,results:[result]});
    assert.match(verified,/data-status="VERIFIED"/);
    assert.match(verified,/data-testid="nc-export-results"/);
    assert.match(verified,/data-testid="nc-next"/);
    assert.doesNotMatch(verified,/data-testid="nc-preview"/);
    assert.ok(verified.includes(result.audit_sha256));
    const uncertain=await html("NoCodeSession",{lang,results:[{...result,audit_sha256:""}]});
    assert.doesNotMatch(uncertain,/data-testid="nc-(next|preview|execute)"/);
    const pending=await html("NoCodeSession",{lang,state:{...state,history:[{...result,status:"PENDING"}]}});
    assert.doesNotMatch(pending,/data-testid="nc-(next|preview|execute)"/);
    const stoppedBatch=await html("NoCodeSession",{lang,results:[{...result,status:"STOPPED"}]});
    assert.doesNotMatch(stoppedBatch,/data-testid="nc-(next|preview|execute)"/);
    const cleanStop={...result,reason:"STOPPED",status:"STOPPED",verified:false,readback:{},
      run_id:"",action_id:"",audit_sha256:""};
    const halted=await html("NoCodeSession",{lang,results:[cleanStop]});
    assert.match(halted,/data-testid="nc-next"/);
    const uncertainStop=await html("NoCodeSession",{lang,results:[{...cleanStop,action_id:"in-flight"}]});
    assert.doesNotMatch(uncertainStop,/data-testid="nc-next"/);
  }
});
