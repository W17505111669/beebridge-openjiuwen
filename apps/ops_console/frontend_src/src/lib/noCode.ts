export type AppFile={id:string;name:string;kind:"web"|"desktop";version:string;published:boolean};
export type Target={id:string;label:string;kind:"text"|"select"|"check"|"button";options:string[]};
export type Box=[x:number,y:number,w:number,h:number];
type Cell={row:number;column:number;header:string};
export type Control=Target & {value:string;enabled:boolean;box?:Box;cell?:Cell};
export type Table={id:string;label:string;headers:string[];rows:string[][];complete:boolean};
export type Step=Target & {name:string;role:"field"|"open"|"save";cell?:Cell};
export type VisionMode="ocr"|"model"|"locate";
export type Assist={
  image:string;source:VisionMode|"unavailable";note:string;
  model?:string;caption?:string;modelCalled?:boolean;elapsedMs?:number;
  boxes:{text:string;x:number;y:number;w:number;h:number}[];
  suggestions:Pick<Step,"id"|"label"|"role">[];
};
export type Field=Step & {column:number;reference:boolean};
export type Values=Record<string,string>;
export type Decision={reference:string;values:Values;status:string;reason:string};
export type Preview={token:string;rows:Decision[];expires:number};
export type Result=Decision & {
  verified:boolean;readback:Values;action_id:string;audit_sha256:string;run_id:string;
};
type Mapping={table:string;columns:number[];reference:number};
type Evidence={proof:string;mode:"rows"|"record";lines:number};
export type Proposal=Mapping & Evidence;
type Adapter=Evidence & {verified:boolean;checks:number};
export type Session={
  rev:string;app:string;version:string;stage:"teach"|"map"|"ready"|"blocked";title:string;
  steps:Step[];controls:Control[];tables:Table[];fields:Field[];table:string;history:Result[];note:string;
  proposal?:Proposal;adapter?:Adapter;
};
export type Catalog={enabled:boolean;apps:AppFile[];state:Session|null};
export type Edit={index:number;name:string};
export type Command=
  | {action:"open";app:string;confirmed:true}
  | {action:"assist";mode:VisionMode;confirmed:true}
  | {action:"scan"|"recheck"}
  | {action:"reset";confirmed:true}
  | {action:"record";id:string;role:Step["role"];name:string;value:string;confirmed:true;blank?:true}
  | {action:"edit";steps:Edit[]}
  | ({action:"publish";proposal?:string;confirmed:true} & Mapping)
  | {action:"preview";rows:Values[]}
  | {action:"sheet";file:File};
export type Reply={state:Session;sheet?:string[][];results?:Result[];preview?:Preview;expiresAt?:number;assist?:Assist};

export function isCell(cell?:Cell):cell is Cell {
  return !!cell && Number.isSafeInteger(cell.row) && cell.row>0 && Number.isSafeInteger(cell.column) &&
    cell.column>0 && typeof cell.header==="string";
}

export function emptyCell(c:Control) {
  return isCell(c.cell) && c.value==="" && c.kind==="text";
}

function validEvidence(value:Evidence) {
  return typeof value.proof==="string" && /^(sha256:)?[a-f0-9]{64}$/i.test(value.proof) &&
    Number.isSafeInteger(value.lines) && (value.mode==="record" ? value.lines===1 :
      value.mode==="rows" && value.lines>1 && value.lines<=10);
}

// Never reorder rows to repair a split reference or hide an unexpected line.
export function groupRows(rows:string[][],column:number,lines:number) {
  if (!Number.isSafeInteger(lines) || lines<=1 || rows.length%lines)return;
  const groups=new Map<string,string[][]>();
  for(let start=0;start<rows.length;start+=lines) {
    const items=rows.slice(start,start+lines);
    const reference=items[0][column];
    if (!reference?.trim() || groups.has(reference) || items.some(row=>row[column]!==reference))return;
    groups.set(reference,items);
  }
  return groups;
}

export function mappedLedger(s:Session,m:Mapping) {
  if (s.stage!=="map" || s.note==="UNVERIFIED" || s.steps.at(-1)?.role!=="save" ||
      !m.table || !Number.isInteger(m.reference) || s.fields[m.reference]?.kind!=="text" ||
      !Array.isArray(m.columns) || m.columns.length!==s.fields.length)return;
  const tables=s.tables.filter(v=>v.id===m.table);
  const [table]=tables;
  if (tables.length!==1 || table.complete!==true || !table.rows.length ||
      table.rows.some(row=>row.length!==table.headers.length) ||
      !m.columns.every(c=>Number.isInteger(c) && c>=0 && c<table.headers.length))return;
  return table;
}

export function proposalFor(s:Session,selection?:Mapping) {
  const p=s.proposal;
  if (!p || !validEvidence(p))return;
  const table=mappedLedger(s,p);
  if (!table || table.rows.length<p.lines ||
      (p.mode==="rows" && !groupRows(table.rows,p.columns[p.reference],p.lines)))return;
  if (selection && (p.table!==selection.table || p.reference!==selection.reference ||
      p.columns.length!==selection.columns.length || p.columns.some((c,i)=>c!==selection.columns[i])))return;
  return p;
}

export function validEdits(steps:Step[],edits:Edit[]) {
  const names=new Set<string>();
  return edits.length>0 && new Set(edits.map(e=>e.index)).size===edits.length &&
    edits.every(({index,name})=>{
      const step=steps[index];
      if (step?.role==="open")return name==="";
      const key=name.trim().toLowerCase();
      if (step?.role!=="field" || !key || names.has(key))return false;
      names.add(key);
      return true;
    });
}

export const noCodeEnabled=(hash:string,authorized:boolean,publicDemo?:boolean)=>
  hash==="#nocode" && authorized===true && publicDemo===false;

export function sheetRows(fields:Field[],sheet:string[][],columns:number[]):Values[]|null {
  const [headers,...rows]=sheet;
  if (!fields.length || !headers?.length || rows.length<1 || rows.length>100 ||
    columns.length!==fields.length || new Set(columns).size!==fields.length ||
    columns.some(i=>!Number.isInteger(i)||i<0||i>=headers.length) ||
    rows.some(row=>row.length!==headers.length || row.some(v=>typeof v!=="string"))) return null;
  return rows.map(row=>Object.fromEntries(fields.map((f,i)=>[f.name,row[columns[i]]])));
}

function matches(fields:Field[],reference:string,values:Values,other:Values) {
  const refs=fields.filter(f=>f.reference===true && f.kind==="text");
  return !!values && !!other && !!reference && refs.length===1 && values[refs[0].name]===reference &&
    new Set(fields.map(f=>f.name)).size===fields.length &&
    Object.keys(values).length===fields.length && Object.keys(other).length===fields.length &&
    fields.every(({name})=>Object.hasOwn(values,name) && Object.hasOwn(other,name) &&
      typeof values[name]==="string" && values[name]===other[name]);
}

export function sameAdapter(a:Session,b:Session) {
  const before=a.adapter,after=b.adapter;
  if (!before || !after)return before===after;
  return before.proof===after.proof && before.mode===after.mode && before.lines===after.lines;
}

function adapterAgrees(s:Session) {
  const a=s.adapter;
  if (a===undefined)return true; // Existing installations without adapter metadata.
  const {fields,history}=s;
  if (!a || !validEvidence(a) || !s.version || a.checks!==history.length ||
      a.verified!==(history.length>0) || history.some(r=>safeStatus(fields,r)!=="VERIFIED"))return false;
  const normalize=(ref:string)=>ref.normalize("NFKC").trim().toLowerCase();
  if (new Set(history.map(r=>normalize(r.reference))).size!==history.length ||
      new Set(history.map(r=>r.run_id)).size!==history.length)return false;

  const tables=s.tables.filter(t=>t.id===s.table);
  const refs=fields.filter(f=>f.reference===true);
  if (!s.table || tables.length!==1 || tables[0].complete!==true ||
      refs.length!==1 || refs[0].kind!=="text")return false;
  const {headers,rows}=tables[0];
  if (rows.length<history.length*a.lines || rows.some(row=>row.length!==headers.length ||
      row.some(value=>typeof value!=="string")))return false;
  // A newly opened, empty list can expose its headers only after the first save.
  if (!rows.length && !headers.length)return true;
  const columns=fields.map(f=>f.column);
  if (columns.some(i=>!Number.isInteger(i) || i<0 || i>=headers.length))return false;
  // Joined list cells use the published separator rules held by the server.
  // Neither direct equality nor substring matching can decode them here.
  if (a.mode==="record" && new Set(columns).size!==columns.length)return true;

  const key=refs[0].column;
  const groups=a.mode==="rows" ? groupRows(rows,key,a.lines) : new Map(rows.map(row=>[row[key],[row]]));
  if (!groups || groups.size*a.lines!==rows.length ||
      new Set([...groups.keys()].map(normalize)).size!==groups.size)return false;
  return history.every(receipt=>{
    const group=groups.get(receipt.reference);
    return !!group && fields.every(({column,name,cell})=>{
      const expected=receipt.readback[name];
      if (a.mode==="rows" && cell!==undefined)
        return isCell(cell) && cell.row<=a.lines && group[cell.row-1][column]===expected;
      return group.every(row=>row[column]===expected);
    });
  });
}

export function unresolved(s:Session,results:Result[]=[]) {
  return s.stage==="blocked" || (s.stage==="ready" && !adapterAgrees(s)) ||
    s.history.some(r=>safeStatus(s.fields,r)!=="VERIFIED") ||
    results.some(r=>!["VERIFIED","DUPLICATE","EXISTING"].includes(safeStatus(s.fields,r)));
}

export function maySubmit(s:Session,p:Preview,rows:Values[]) {
  return s.stage==="ready" && !unresolved(s) && !!s.version && typeof p.token==="string" && !!p.token.trim() &&
    Number.isFinite(p.expires) && p.expires>0 && rows.length<=100 && p.rows.length===rows.length &&
    p.rows.some(r=>r.status==="READY") &&
    p.rows.every((r,i)=>["READY","DUPLICATE","EXISTING"].includes(r.status) &&
      matches(s.fields,r.reference,r.values,rows[i])) &&
    p.rows.every((r,i)=>{
      const first=p.rows.findIndex(v=>v.reference===r.reference);
      return first===i || (r.status==="DUPLICATE" && matches(s.fields,r.reference,r.values,rows[first]));
    });
}

export function safeStatus(fields:Field[],r:Result,expected?:Values) {
  if (r.status!=="VERIFIED") return r.status;
  return r.verified===true && typeof r.action_id==="string" && r.action_id.trim() &&
    typeof r.run_id==="string" && r.run_id.trim() && /^(sha256:)?[a-f0-9]{64}$/i.test(r.audit_sha256) &&
    matches(fields,r.reference,r.values,r.readback) &&
    (expected===undefined || matches(fields,r.reference,r.values,expected)) ? "VERIFIED" : "UNVERIFIED";
}

// Recheck retained receipts against the current session. A later contradiction
// invalidates both views, even if the previous response was complete on its own.
export function reconcile(state:Session,results?:Result[],preview?:Preview) {
  const denied=new Set<string>();
  const evidence=new Map<string,Result>();
  const trusted=state.stage==="ready" && !!state.version && adapterAgrees(state);
  const keys=(r:Result)=>[
    ...(r.run_id?["run:"+r.run_id]:[]),
    ...(r.reference?["ref:"+r.reference.normalize("NFKC").trim().toLowerCase()]:[]),
  ];
  function reject(r:Result) {
    for (const key of keys(r)) denied.add(key);
  }
  function check(r:Result,expected?:Decision) {
    // A skipped duplicate can share a reference with a valid earlier save.
    if (["DUPLICATE","EXISTING","STOPPED"].includes(r.status))return;
    if (!trusted || safeStatus(state.fields,r,expected?.values)!=="VERIFIED" ||
        (expected && (expected.status!=="READY" || expected.reference!==r.reference))) {
      reject(r);
      return;
    }
    for (const key of keys(r)) {
      const other=evidence.get(key);
      if (other && (other.run_id!==r.run_id || other.reference!==r.reference ||
          other.action_id!==r.action_id || other.audit_sha256!==r.audit_sha256 ||
          !matches(state.fields,r.reference,r.values,other.values))) {
        reject(r);
        reject(other);
      } else evidence.set(key,r);
    }
  }
  state.history.forEach(r=>check(r));
  results?.forEach((r,i)=>{
    if (state.adapter && r.status==="VERIFIED" && !evidence.has("run:"+r.run_id))reject(r);
    check(r,preview?.rows[i]);
  });
  const reviewed=(r:Result):Result=>r.status==="VERIFIED" &&
    (safeStatus(state.fields,r)!=="VERIFIED" || keys(r).some(k=>denied.has(k)))
    ? {...r,status:"UNVERIFIED",verified:false} : r;
  return {state:{...state,history:state.history.map(reviewed)},results:results?.map(reviewed)};
}

function csvCell(value:string) {
  // A quoted CSV cell can still be interpreted as a formula by a spreadsheet.
  const s=value??"";
  const escape=/^[\s\p{Cf}\p{Cc}]*[=+\-@＝＋－＠]|^[\t\r\n]/u.test(s);
  return '"'+(escape?"'":"")+s.replaceAll('"','""')+'"';
}

export function resultsCSV(fields:Field[],results:Result[]) {
  return "\uFEFF"+[
    ["reference","status","reason","run_id","action_id","audit_sha256",
      ...fields.flatMap(f=>["input."+f.name,"readback."+f.name])],
    ...results.map(r=>[r.reference,safeStatus(fields,r),r.reason,r.run_id,r.action_id,r.audit_sha256,
      ...fields.flatMap(f=>[r.values?.[f.name]??"",r.readback?.[f.name]??""])])
  ].map(row=>row.map(csvCell).join(",")).join("\r\n");
}
