import {useEffect,useState} from "react";
import {BookOpenCheck, PencilLine, RefreshCw} from "lucide-react";
import type {Lang, OrderBatch} from "../types";
import {api} from "../lib/api";
import {planError} from "../lib/planError";
import {latest, published, translate, type PlanCatalog, type PlanRecord} from "../lib/planSteps";
import {PlanEditor} from "./PlanEditor";
import {PlanLibrary} from "./PlanLibrary";
import "./planSteps.css";

type Props = {
  scope?: import("../types").ConsoleScope;
  lang:Lang; dev:boolean; settings:()=>void; apps:()=>void;
  onDirty:(dirty:boolean)=>void;
  batch:(id:string,received?:OrderBatch)=>void; approvals:()=>void; refresh:()=>void;
};

export function PlanSteps(props:Props) {
  const {lang,dev}=props, t=translate(lang);
  const [library,setLibrary]=useState(false);
  const [source,setSource]=useState<{catalog:PlanCatalog; records:PlanRecord[]}>();
  const [error,setError]=useState<unknown>();
  const [reload,setReload]=useState(0);
  const [selected,setSelected]=useState("");
  const [dirty,setDirty]=useState(false);
  const [busy,setBusy]=useState(false);
  const editing=dev && !library;
  useEffect(()=>{
    props.onDirty(dirty);
    if(!dirty)return;
    const guard=(e:BeforeUnloadEvent)=>{e.preventDefault();e.returnValue=true};
    window.addEventListener("beforeunload",guard);
    return ()=>window.removeEventListener("beforeunload",guard);
  },[dirty,props.onDirty]);
  useEffect(()=>{
    let active=true;
    Promise.all([api.planCatalog(),api.plans()]).then(([catalog,{items}])=>{
      const template = props.scope === "order-plans" ? "orders" :
        props.scope === "teaching" || props.scope === "transfer" ? "shipping" : undefined;
      if (template) {
        catalog = {...catalog,templates:catalog.templates.filter(f=>f.template===template)};
        if (Array.isArray(items)) items=items.filter(r=>latest(r)?.flow.template===template);
      }
      if (!catalog.templates.length || !Array.isArray(items) || items.some(r=>!latest(r) || r.published>0 && !published(r)))
        throw new Error("Incomplete workflows");
      if (active) setSource({catalog,records:items});
    }).catch(e=>{if(active)setError(e)});
    return ()=>{active=false};
  },[reload,props.scope]);
  function reset() {
    if (dirty && !window.confirm(t("刷新将丢弃未保存的修改，继续吗？","Discard unsaved edits and refresh?"))) return;
    setError(undefined);setSource(undefined);setDirty(false);setReload(r=>r+1);
  }
  function changed(next:PlanRecord) {
    setSource(old=>old&&({...old,records:[next,...old.records.filter(r=>r.id!==next.id)]}));
    if (published(next)) setSelected(next.id);
  }
  return <section className="pl-page">
    <header className="pl-top">
      <h1>{t("流程","Workflows")}</h1>
      {dev && <div className="pl-switch">
        <button data-testid="plan-editor" disabled={busy} aria-pressed={editing} onClick={()=>setLibrary(false)}>
          <PencilLine/>{t("流程编辑","Editor")}</button>
        <button data-testid="plan-library" disabled={busy} aria-pressed={!editing} onClick={()=>setLibrary(true)}>
          <BookOpenCheck/>{t("已发布","Published")}</button>
      </div>}
      <button className="pl-push" disabled={busy} title={t("刷新","Refresh")} aria-label={t("刷新","Refresh")} onClick={reset}><RefreshCw/></button>
    </header>
    {error ? <div className="pl-empty" role="alert">{planError(error,lang)}
      <button className="pl-btn" onClick={reset}>{t("重试","Retry")}</button></div>
    : !source ? <p className="pl-empty" role="status">{t("正在读取流程…","Loading workflows…")}</p>
    : <>
      {dev && <div className="pl-editor" hidden={!editing}>
        <PlanEditor {...source} scope={props.scope} lang={lang} apps={props.apps} updated={changed} lock={setBusy} markDirty={setDirty}/>
      </div>}
      {!editing && <PlanLibrary {...props} {...source} selected={selected} select={setSelected}
        edit={()=>setLibrary(false)} lock={setBusy}/>}
    </>}
  </section>;
}
