import React,{useEffect,useState} from "react";
import {Download} from "lucide-react";
import {maySubmit,resultsCSV,safeStatus,sheetRows,type Preview,type Result,type Values} from "../lib/noCode";
import {Columns,Confirm,DataTable,Entry,Evidence,translate,type Props} from "./NoCodeParts";
import type {Lang} from "../types";

export type Review={preview:Preview;rows:Values[];expiresAt:number};

export function statusText(lang:Lang,code:string) {
  const t=translate(lang);
  const names:Record<string,string>={
    READY:t("可新增","Ready"),DUPLICATE:t("重复，跳过","Duplicate, skipped"),CONFLICT:t("同号不同值，已拦截","Conflicting values, blocked"),
    BLOCKED:t("已暂停","Blocked"),PENDING:t("结果待查，禁止重发","Unresolved, do not resubmit"),
    INVALID:t("请检查数据","Check values"),POLICY:t("安全规则拦截","Blocked by policy"),
    UNVERIFIED:t("未核实，禁止重发","Unverified, do not resubmit"),VERIFIED:t("已新增并核实","New, verified"),
    STOPPED:t("已停止","Stopped"),EXISTING:t("台账已有，跳过","Existing, skipped"),
  };
  return Object.hasOwn(names,code)?names[code]:code;
}

export function BatchInput({state,lang,send,sheet,clearSheet}:Props & {sheet?:string[][];clearSheet:()=>void}) {
  const t=translate(lang);
  const {fields}=state;
  const [values,setValues]=useState<Values>(()=>Object.fromEntries(fields.map(f=>[f.name,""])));
  const [columns,setColumns]=useState(()=>fields.map(()=>-1));
  const rows=sheet?sheetRows(fields,sheet,columns):
    fields.length && fields.every(f=>values[f.name]?.trim())?[values]:null;
  return <section>
    <div className="nc-row">
      <h2>{sheet?t("为每项选择 Excel 列","Match Excel columns"):t("填写一张单据","Enter one record")}</h2>
      {sheet ? <button data-testid="nc-clear-sheet" onClick={clearSheet}>{t("移除工作表","Remove sheet")}</button> :
        <label className="nc-upload">{t("或导入 Excel","Or import Excel")}
          <input type="file" accept=".xlsx" data-testid="nc-file" onChange={e=>{
            const file=e.target.files?.[0];
            e.target.value="";
            if(file)send({action:"sheet",file});
          }}/>
        </label>}
    </div>
    {sheet ? <>
      <p>{sheet.length-1} {t("行。请对照首行样例，为每项选择不同的来源列。",
        "rows. Check the first sample row and select a different source column for each field.")}</p>
      <DataTable headers={sheet[0]} rows={sheet.slice(1,2)}/>
      <Columns lang={lang} state={state} headers={sheet[0]} columns={columns} source="excel" onChange={setColumns}/>
      {!rows && columns.every(v=>v>=0) && <p className="nc-warning">{t("列选择重复或工作表行列不完整，请检查。","Check for duplicate columns or incomplete rows.")}</p>}
    </> : <>
      <p>{t("只用模拟数据。Excel 请用 .xlsx，第一行写列名，下面每行一单，最多 100 单。单号列用文本保留前导零。",
        "Use sample data only. For .xlsx, use a header row and up to 100 records, one per row. Store references as text to preserve leading zeroes.")}</p>
      <div className="nc-fields">{fields.map((f,i)=><label key={f.id}>
        <span>{f.name}{f.reference&&<strong> · {t("唯一单号","Unique reference")}</strong>}</span>
        <Entry lang={lang} field={f} id={"input-"+i} value={values[f.name]}
          onChange={value=>setValues({...values,[f.name]:value})}/>
      </label>)}</div>
    </>}
    <button data-testid="nc-preview" className="of-primary" disabled={!rows}
      onClick={()=>rows&&send({action:"preview",rows})}>{t("预览并查重","Preview and check")}</button>
  </section>;
}

export function ReviewBatch({state,lang,send,preview,rows,expiresAt,back}:Props & Review & {back:()=>void}) {
  const t=translate(lang);
  const [confirmed,setConfirmed]=useState(false);
  const [now,setNow]=useState(Date.now);
  useEffect(()=>{
    const id=window.setInterval(()=>setNow(Date.now()),1000);
    return ()=>window.clearInterval(id);
  },[]);
  const count=preview.rows.filter(r=>r.status==="READY").length;
  const allowed=maySubmit(state,preview,rows) && now<expiresAt;
  return <section>
    <h2>{t("核对预览","Review preview")} · {preview.rows.length} {t("单，尚未保存","records, nothing saved yet")}</h2>
    <div className="nc-scroll"><table data-testid="nc-preview-rows">
      <thead><tr><th>#</th><th>{t("查重结果","Check")}</th>{state.fields.map(f=><th key={f.id}>{f.name}</th>)}</tr></thead>
      <tbody>{preview.rows.map((r,i)=><tr key={i} data-status={r.status}>
        <td>{i+1}</td>
        <td>{statusText(lang,r.status)}{r.reason && r.reason!==r.status && " · "+r.reason}</td>
        {state.fields.map(f=><td key={f.id}>{r.values[f.name]}</td>)}
      </tr>)}</tbody>
    </table></div>
    {allowed ? <Confirm id="execute-consent" checked={confirmed} onChange={setConfirmed}>
      {t("已逐项核对，批准依次保存 ","I checked each value. Save ")}{count}
      {t(" 单。重复和已有记录会跳过，遇到异常立即停止。"," new records in order. Skip duplicates and existing entries. Stop on uncertainty.")}
    </Confirm> : <p className="nc-warning" role="status">
      {now>=expiresAt?t("预览过期，请重新查重。","Preview expired. Check again."):
        t("本次未获保存许可。请核对查重结果、冲突和安全限制。","No permission to save this batch. Review duplicates, conflicts and policy restrictions.")}
    </p>}
    <div className="nc-actions">
      {allowed && <button data-testid="nc-execute" className="of-primary" disabled={!confirmed}
        onClick={()=>confirmed && Date.now()<expiresAt && send({action:"execute",preview,confirmed:true})}>
        {t("确认保存 ","Confirm and save ")}{count} {t("单","records")}</button>}
      <button data-testid="nc-back" onClick={back}>{t("返回修改","Back to edit")}</button>
      {allowed && <small>{Math.ceil((expiresAt-now)/1000)} {t("秒后过期","seconds left")}</small>}
    </div>
  </section>;
}

export function Receipts({lang,state,items,source}:Pick<Props,"state"|"lang"> & {items:Result[];source:"results"|"history"}) {
  const t=translate(lang);
  const statuses=items.map(r=>safeStatus(state.fields,r));
  const verified=statuses.filter(s=>s==="VERIFIED").length;
  function download() {
    const link=document.createElement("a");
    link.href=URL.createObjectURL(new Blob([resultsCSV(state.fields,items)],{type:"text/csv;charset=utf-8"}));
    link.download="BeeBridge-"+source+"-"+Date.now()+".csv";
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),30000);
  }
  return <section data-testid={"nc-"+source}>
    <div className="nc-row">
      <h2>{source==="results"?t("本次结果","Batch results"):t("核账历史","Verification history")}
        {" · "}{t("已核实 ","Verified ")}{verified}/{items.length}</h2>
      {!!items.length && <button data-testid={"nc-export-"+source} onClick={download}>
        <Download size={15}/>{t("导出 CSV 归档","Export CSV")}</button>}
    </div>
    {items.length===0 ? <p>{t("暂无可显示的记录。","No records available to display.")}</p> :
      <div className="nc-scroll"><table>
        <thead><tr><th>#</th><th>{t("单号","Reference")}</th><th>{t("结果及原因","Outcome")}</th><th>{t("证据","Evidence")}</th></tr></thead>
        <tbody>{items.map((r,i)=><tr key={i} data-status={statuses[i]}>
          <td>{i+1}</td><td>{r.reference}</td>
          <td>{statusText(lang,statuses[i])}{r.reason && r.reason!==r.status && " · "+r.reason}</td>
          <td><details><summary data-testid={"nc-"+source+"-detail-"+i}>{t("输入与回读","Input and readback")}</summary>
            <DataTable headers={[t("字段","Field"),t("输入","Input"),t("回读","Readback")]}
              rows={state.fields.map(f=>[f.name,r.values?.[f.name]??"—",r.readback?.[f.name]??"—"])}/>
            <Evidence label={t("运行","Run")} value={r.run_id}/>
            <Evidence label={t("保存动作","Save action")} value={r.action_id}/>
            <Evidence label={t("审计摘要","Audit hash")} value={r.audit_sha256}/>
          </details></td>
        </tr>)}</tbody>
      </table></div>}
  </section>;
}
