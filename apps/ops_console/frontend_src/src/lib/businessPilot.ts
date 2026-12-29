export type PilotValues = Record<string,string>;
export type PilotTarget = {
  tag:string; title:string; version:string;
  fields:{key:string;label:string;en:string;value:string}[];
};
export type PilotPreview = {
  token:string; allowed:boolean; reason:string; reference:string; amount_minor:number;
  version:string; target:string; values:PilotValues; existing:number;
};
export type PilotReport = {
  status:"VERIFIED"|"UNVERIFIED"|"REVIEW_REQUIRED"|"REJECTED";
  reference:string; action_id:string; run_id:string; ticket:string; reason:string; audit_sha256:string;
  readback:PilotValues; steps:{action_id:string;name:string;status:string}[];
  before:number; after:number; save_attempts:number; verified:boolean;
};

export function pilotEnabled(hash:string, developer:boolean, authorized:boolean, demo?:boolean) {
  return hash==="#business-pilot" && developer===true && authorized===true && demo===false;
}

const object=(v:unknown):v is Record<string,unknown>=>!!v && typeof v==="object" && !Array.isArray(v);
const text=(v:unknown):v is string=>typeof v==="string";
const present=(v:unknown):v is string=>text(v) && !!v.trim();
const strings=(v:unknown):v is PilotValues=>object(v) && Object.values(v).every(text);
const count=(v:unknown):v is number=>typeof v==="number" && Number.isSafeInteger(v) && v>=0;

export function parsePilotTarget(raw:unknown):PilotTarget {
  if (!object(raw) || !present(raw.tag) || !present(raw.title) || !present(raw.version) ||
      !Array.isArray(raw.fields) || !raw.fields.every(f=>object(f) && present(f.key) &&
        present(f.label) && present(f.en) && text(f.value))) throw Error("Invalid pilot target");
  const keys=new Set(raw.fields.map(f=>f.key));
  if (keys.size!==raw.fields.length || !keys.has("reference")) throw Error("Invalid pilot fields");
  return {tag:raw.tag,title:raw.title,version:raw.version,fields:raw.fields};
}

export function parsePilotPreview(raw:unknown):PilotPreview {
  if (!object(raw) || !text(raw.token) || typeof raw.allowed!=="boolean" || !text(raw.reason) ||
      !text(raw.reference) || !Number.isSafeInteger(raw.amount_minor) || !present(raw.version) ||
      !present(raw.target) || !strings(raw.values) || !Number.isSafeInteger(raw.existing)) {
    throw Error("Invalid pilot preview");
  }
  return raw as PilotPreview;
}

export function canApprovePilot(target:PilotTarget,p:PilotPreview,values:PilotValues) {
  return p.allowed===true && p.reason==="" && p.existing===0 && present(p.token) &&
    p.target===target.title && p.version===target.version && count(p.amount_minor) &&
    present(p.reference) && p.reference===values.reference &&
    Object.keys(values).length===target.fields.length && Object.keys(p.values).length===target.fields.length &&
    target.fields.every(({key})=>Object.hasOwn(values,key) && text(values[key]) && values[key]===p.values[key]);
}

export function parsePilotReport(raw:unknown,preview:PilotPreview,target?:PilotTarget):PilotReport {
  if (!object(raw) || !text(raw.reference) || !text(raw.action_id) || !text(raw.run_id) ||
      !text(raw.ticket) || !text(raw.reason) || !text(raw.audit_sha256) || !strings(raw.readback) ||
      !Number.isSafeInteger(raw.before) || !Number.isSafeInteger(raw.after) ||
      !count(raw.save_attempts) || !Array.isArray(raw.steps) ||
      !raw.steps.every(s=>object(s) && text(s.action_id) && text(s.name) && text(s.status))) {
    throw Error("Invalid pilot report");
  }
  const r=raw as PilotReport;
  const localReference=target?.tag==="pos" && target.title==="SCBCarnivalPPPOS" && preview.target===target.title;
  const exactReceipt=!localReference || (r.ticket==="1002" && !Object.hasOwn(r.readback,"reference") &&
    Object.keys(r.readback).length===3 && ["cash","clams","crab_cake"].every(k=>present(r.readback[k])));
  const verified=r.status==="VERIFIED" && r.verified===true && r.reason==="" &&
    r.reference===preview.reference && r.before===0 && r.after===1 && r.save_attempts===1 &&
    present(r.ticket) && present(r.run_id) && present(r.action_id) &&
    /^sha256:[a-f0-9]{64}$/.test(r.audit_sha256) &&
    exactReceipt && Object.keys(r.readback).length===Object.keys(preview.values).length-Number(localReference) &&
    Object.entries(preview.values).every(([k,v])=>(localReference && k==="reference") ||
      (Object.hasOwn(r.readback,k) && r.readback[k]===v)) &&
    r.steps.length>0 && new Set(r.steps.map(s=>s.action_id)).size===r.steps.length &&
    r.steps.every((s,i)=>present(s.name) && present(s.action_id) &&
      (i===r.steps.length-1 ? s.status==="VERIFIED" && s.action_id===r.action_id : s.status==="OBSERVED"));
  const status=verified?"VERIFIED":r.status==="REJECTED" || r.status==="REVIEW_REQUIRED"?r.status:"UNVERIFIED";
  return {...r,status,verified};
}
