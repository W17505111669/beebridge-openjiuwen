import type {Box,Control} from "./noCode";
import type {BindingTarget} from "./binding";

export const provider = "https://api.deepseek.com";
export const model = "deepseek-flash";
export const sessionDuration = 900_000;
export type VisionTarget = {mode:"A"; app:string; rev:string} | (BindingTarget & {mode:"B1"|"B2"; fingerprint:string;vision_instance:string});
export const validVisionInstance=(value:unknown):value is string=>typeof value==="string" && /^[a-f0-9]{64}$/.test(value);
export type Capability = {saved:boolean; base_url:string};
type CallUsage = {
  input_tokens:number|null;output_tokens:number|null;total_tokens:number|null;
  limit:128|12288;finish_reason:"stop"|"length";
};
export type Usage = {calls:number;tokens:number|null;elapsed_ms:number;last_usage?:CallUsage};
export type VisionPreview = Usage & {image:string;expiresAt:number;anchors:number;frame_kind:"masked"|"layout"};
type Credential = {key:string} | {savedUrl:string};
const kinds = {input:"text", choice:"select", check:"check", date:"date"} as const;
type Input = keyof typeof kinds;
const reasons=["native_match","message","restricted","read_only","wrong_kind","ambiguous",
  "label_conflict","occupied","visual_only","manual_action"] as const;
export type MatchReason=typeof reasons[number];
export type Candidate = {
  box:Box;
  reason?:MatchReason; matches?:number;
  label:string; role:Input|"save"|"navigate"|"message"|"table"|"unknown";
  required:boolean; state:"bound"|"blocked"|"review"|"visual"; control_id:string|null;
};
type Coverage = {
  missing:number; required_unresolved:number;
  save_matches:number; save_disabled:number; lookup_matches:number; lookup_disabled:number;
};
export type Report = {fields:Candidate[]; inputs:number; overflow:boolean; unresolved:number; coverage?:Coverage};
type Post = (name:"probe"|"preview"|"analyze"|"close"|"capability", body:object, signal?:AbortSignal)=>Promise<unknown>;

function check(valid:unknown): asserts valid {
  if (!valid) throw new Error("INVALID_VISION_RESPONSE");
}
function object(data:unknown): asserts data is Record<string,unknown> {
  check(data && typeof data==="object" && !Array.isArray(data));
}
function allowed(url:unknown):url is string {
  return url===provider || url===provider+"/v1";
}
function count(value:unknown):value is number {
  return typeof value==="number" && Number.isSafeInteger(value) && value>=0;
}
function controlCount(value:unknown):value is number {
  return count(value) && value<=1024;
}
function tokenCount(value:unknown):value is number|null {
  return value===null || (count(value) && value<=10_000_000);
}
function usage(data:Record<string,unknown>,expectedLimit?:CallUsage["limit"]):Usage {
  const {calls,tokens,elapsed_ms,last_usage}=data;
  check(data.provider===provider && data.model===model && data.verified===true &&
    count(calls) && calls>=2 && calls<=8 && (tokens===null || count(tokens)) && count(elapsed_ms));
  if (last_usage===undefined)return {calls,tokens,elapsed_ms};
  object(last_usage);
  const {input_tokens,output_tokens,total_tokens,limit,finish_reason}=last_usage;
  check(tokenCount(input_tokens) && tokenCount(output_tokens) && tokenCount(total_tokens) &&
    (limit===128 || limit===12288) && (!expectedLimit || limit===expectedLimit) &&
    (finish_reason==="stop" || finish_reason==="length"));
  if (finish_reason==="length")throw new Error("TRUNCATED");
  return {calls,tokens,elapsed_ms,last_usage:{input_tokens,output_tokens,total_tokens,limit,finish_reason}};
}

// Never forward UI objects, screen coordinates, control IDs or proposed actions.
function identity(target:VisionTarget):VisionTarget {
  if (target.mode==="A") {
    const {app,rev}=target;
    check(typeof app==="string" && /^[a-f0-9]{64}$/.test(app) && typeof rev==="string" && rev);
    return {mode:"A",app,rev};
  }
  const {mode,profile_id,title_regex,fingerprint,vision_instance}=target;
  check(validVisionInstance(vision_instance));
  check((mode==="B1" || mode==="B2") && [profile_id,title_regex,fingerprint].every(v=>typeof v==="string" && v));
  return {mode,profile_id,title_regex,fingerprint,vision_instance};
}

export function parseReport(data:unknown):Report {
  object(data);
  check(Array.isArray(data.fields) && data.fields.length<=80);
  let inputs=0, unresolved=0;
  const claimed=new Set<string>();
  const fields=data.fields.map((row:unknown)=>{
    object(row);
    const {label,role,state,control_id,required,box,reason,matches}=row;
    check(reason===undefined || reasons.some(value=>value===reason));
    check(matches===undefined || controlCount(matches));
    check(Array.isArray(box) && box.length===4 && box.every(Number.isFinite));
    const [x,y,w,h]=box;
    check(x>=0 && y>=0 && w>0 && h>0 && x+w<=1.000001 && y+h<=1.000001);
    check(typeof label==="string" && label.trim() && label.length<=200 && !/[\p{Cc}\p{Cf}]/u.test(label) &&
      typeof required==="boolean" && typeof role==="string" &&
      (Object.hasOwn(kinds,role) || ["save","navigate","message","table","unknown"].includes(role)) &&
      typeof state==="string" && ["bound","blocked","review","visual"].includes(state));
    if (Object.hasOwn(kinds,role)) {
      inputs++;
      if (state!=="bound") unresolved++;
    }
    if (state==="bound") {
      check(Object.hasOwn(kinds,role) && typeof control_id==="string" && control_id && !claimed.has(control_id));
      claimed.add(control_id);
    } else check(control_id===null);
    return {label,role,state,required,control_id,box,
      ...(reason===undefined ? {} : {reason}),...(matches===undefined ? {} : {matches})} as Candidate;
  });
  check(data.inputs===inputs && data.unresolved===unresolved && data.overflow===(inputs>10));
  const report:Report={fields,inputs,unresolved,overflow:inputs>10};
  if (data.coverage!==undefined) {
    object(data.coverage);
    const {missing,required_unresolved,save_matches,save_disabled,lookup_matches,lookup_disabled}=data.coverage;
    check(controlCount(missing) && controlCount(required_unresolved) && controlCount(save_matches) &&
      controlCount(save_disabled) && controlCount(lookup_matches) && controlCount(lookup_disabled));
    report.coverage={missing,required_unresolved,save_matches,save_disabled,lookup_matches,lookup_disabled};
  }
  return report;
}

const caption=(label:string)=>label.normalize("NFKC").replace(/^[ *:]+|[ *:]+$/g,"").replace(/\s+/g," ").toLowerCase();

export function candidateIndex(row:Candidate,controls:Control[],disabled:string[]) {
  if (row.state!=="bound" || !row.control_id || !Object.hasOwn(kinds,row.role)) return -1;
  if ((row.reason!==undefined && row.reason!=="native_match") || (row.matches!==undefined && row.matches!==1)) return -1;
  const index=controls.findIndex(c=>c.id===row.control_id);
  const c=controls[index];
  return c?.enabled===true && disabled[index]==="" && c.kind===kinds[row.role as Input] &&
    controls.filter(v=>v.id===c.id).length===1 && caption(c.label)===caption(row.label) ? index : -1;
}

export function visionClient(post:Post) {
  return {
    async capability(signal?:AbortSignal):Promise<Capability> {
      const data=await post("capability",{},signal);
      object(data);
      check(data.provider===provider && data.model===model && typeof data.saved==="boolean" && allowed(data.base_url));
      return {saved:data.saved,base_url:data.base_url};
    },
    connect(source:VisionTarget) {
      const target=identity(source);
      const session=Array.from(crypto.getRandomValues(new Uint8Array(32)),n=>n.toString(16).padStart(2,"0")).join("");
      const controller=new AbortController();
      let started=false, active=false, busy=false;
      let deadline=0;
      let pending:{token:string;expiresAt:number}|undefined;
      const {signal}=controller;
      async function send(name:"probe"|"preview"|"analyze",params:object) {
        check(!busy && !signal.aborted && Date.now()<deadline);
        busy=true;
        try {
          const data=await post(name,{session,confirmed:true,...params},signal);
          signal.throwIfAborted();
          check(Date.now()<deadline);
          object(data);
          return data;
        } finally { busy=false; }
      }
      return {
        async probe(credential:Credential,confirmed:boolean) {
          check(confirmed===true && !started);
          const saved="savedUrl" in credential;
          const base_url=saved ? credential.savedUrl : provider;
          const api_key=saved ? "" : credential.key;
          check(allowed(base_url) && (saved || (typeof api_key==="string" && /^[!-~]{12,240}$/.test(api_key))));
          started=true;
          deadline=Date.now()+sessionDuration;
          const data=await send("probe",{base_url,model,api_key});
          check(data.session===session);
          const result=usage(data,128);
          active=true;
          return result;
        },
        async preview(confirmed:boolean):Promise<VisionPreview> {
          check(confirmed===true && active && !busy);
          pending=undefined;
          const data=await send("preview",{target});
          const result=usage(data);
          const {image,token,ttl,anchors,frame_kind="masked"}=data;
          check(count(anchors) && anchors<=80 && (frame_kind==="masked" || frame_kind==="layout"));
          check(typeof image==="string" && image.length<=5592408 && image.length%4===0 &&
            /^iVBORw0KGgo[A-Za-z0-9+/]+={0,2}$/.test(image) &&
            typeof token==="string" && /^[0-9a-f]{48}$/.test(token) && ttl===90);
          const expiresAt=Math.min(deadline,Date.now()+ttl*1000);
          pending={token,expiresAt};
          return {...result,image,expiresAt,anchors,frame_kind};
        },
        async analyze(confirmed:boolean) {
          check(confirmed===true && active && pending && Date.now()<pending.expiresAt);
          const {token}=pending;
          pending=undefined;
          const data=await send("analyze",{target,token});
          return {...usage(data,12288),...parseReport(data)};
        },
        async close() {
          if (signal.aborted) return;
          controller.abort();
          pending=undefined;
          active=false;
          if (started) {
            const response=await post("close",{session});
            object(response);
            check(response.verified===false);
          }
        },
      };
    },
  };
}
