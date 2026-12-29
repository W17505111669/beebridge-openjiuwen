import React from "react";
import type {Lang} from "../types";
import {groupRows,type Command,type Preview,type Session,type Table,type Target} from "../lib/noCode";

export type Op=Command|{action:"execute";preview:Preview;confirmed:true};
export type Dispatch=(op:Op)=>void;
export type Props={lang:Lang;state:Session;send:Dispatch};
export const translate=(lang:Lang)=>(zh:string,en:string)=>lang==="zh"?zh:en;

export function Confirm({id,checked,onChange,children}:{
  id:string;checked:boolean;onChange:(value:boolean)=>void;children:React.ReactNode;
}) {
  return <label className="nc-confirm">
    <input data-testid={"nc-"+id} type="checkbox" checked={checked} onChange={e=>onChange(e.target.checked)}/>
    <span>{children}</span>
  </label>;
}

export function Entry({lang,field,id,value,onChange}:{
  lang:Lang;field:Target;id:string;value:string;onChange:(value:string)=>void;
}) {
  const t=translate(lang);
  const props={"data-testid":"nc-"+id,value,onChange:(e:React.ChangeEvent<HTMLInputElement|HTMLSelectElement>)=>onChange(e.target.value)};
  if(field.kind==="text")return <input type="text" autoComplete="off" {...props}/>;
  return <select {...props}>
    <option value="">{t("请选择","Choose")}</option>
    {field.kind==="check" ? <>
      <option value="true">{t("勾选","Checked")}</option>
      <option value="false">{t("不勾选","Unchecked")}</option>
    </> : field.options.map((v,i)=><option key={i} value={v}>{v}</option>)}
  </select>;
}

export function Evidence({label,value}:{label:string;value:string}) {
  if (!value || value.length<=24)return <div>{label} · {value||"—"}</div>;
  return <details className="nc-digest">
    <summary>{label} · {value.slice(0,12)}…{value.slice(-8)}</summary>
    <code>{value}</code>
  </details>;
}

type Group={column:number;lines:number;lang:Lang};

export function DataTable({headers,rows,group}:{headers:string[];rows:string[][];group?:Group}) {
  const groups=group && groupRows(rows,group.column,group.lines);
  const t=translate(group?.lang??"en");
  const body=(items:string[][])=>items.map((row,i)=><tr key={i}>
    {row.map((v,j)=><td key={j}>{v}</td>)}
  </tr>);
  return <div className="nc-scroll"><table>
    <thead><tr>{headers.map((h,i)=><th key={i} scope="col">{h||"#"+(i+1)}</th>)}</tr></thead>
    {group && groups ? [...groups].map(([reference,items],i)=><tbody key={reference}>
      <tr><th scope="rowgroup" colSpan={headers.length} data-testid={"nc-record-group-"+i} data-lines={items.length}>
        {t("单号","Reference")} {reference} · {items.length} {t("行明细","detail rows")}
      </th></tr>
      {body(items)}
    </tbody>) : <tbody>{body(rows)}</tbody>}
  </table></div>;
}

export function Ledger({lang,table,group}:{lang:Lang;table:Table;group?:Omit<Group,"lang">}) {
  const t=translate(lang);
  return <section className="nc-ledger">
    <h3>{table.label} · {table.rows.length} {t("行","rows")}</h3>
    {(!table.complete || !table.headers.length) && <p className="nc-warning">
      {t("台账不完整或无可辨认的表头，不能用来核账。","The list is incomplete or has no readable headers. It cannot verify a save.")}
    </p>}
    {(!!table.headers.length || !!table.rows.length) &&
      <DataTable headers={table.headers} rows={table.rows} group={table.complete && group?{...group,lang}:undefined}/>}
  </section>;
}

export function Columns({lang,state,headers,columns,onChange,source}:Pick<Props,"lang"|"state"> & {
  headers:string[];columns:number[];onChange:(cols:number[])=>void;source:"ledger"|"excel";
}) {
  const t=translate(lang);
  return <div className="nc-fields">{state.fields.map((f,i)=><label key={f.id}>
    <span>{f.name} · {source==="ledger"?t("核账列","Ledger column"):t("Excel 列","Sheet column")}</span>
    <select data-testid={"nc-"+source+"-"+i} value={columns[i]??-1}
      onChange={e=>onChange(columns.map((c,j)=>i===j?Number(e.target.value):c))}>
      <option value="-1">{t("请选择","Choose")}</option>
      {headers.map((h,j)=><option key={j} value={j}>{j+1}. {h}</option>)}
    </select>
  </label>)}</div>;
}
