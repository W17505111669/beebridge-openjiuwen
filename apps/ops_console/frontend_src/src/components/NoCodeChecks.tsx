import React,{useState} from "react";
import {lookupControl,mayRecordButton,teachingButton,type Control} from "../lib/noCode";
import {Confirm,translate,type Props} from "./NoCodeParts";

function LookupConsent({lang,send,button}:Pick<Props,"lang"|"send"> & {button:Control}) {
  const t=translate(lang);
  const [approved,setApproved]=useState(false);
  const [follow,setFollow]=useState(false);
  return <div className="nc-actions">
    <Confirm id="lookup-consent" checked={approved} onChange={setApproved}>
      {t("这是空白测试副本。我确认“"+button.label+"”仅用于只读查阅台账，允许 CUA 点击此按钮，重开后复查，后续重开核账时复用此操作。",
        "This is a clean test copy. I confirm “"+button.label+"” opens a read-only list. Allow CUA to click this button, reopen the app to repeat the check and reuse this step for future checks after reopening.")}
    </Confirm>
    <Confirm id="lookup-follow" checked={follow} onChange={setFollow}>
      {t("允许继续查阅唯一的列表或明细入口，最多再进入两层。若有“下一页”，最多读取八页。无法核实末页时停止。",
         "Allow up to two further read-only list or detail links and up to eight pages. Stop if the last page cannot be verified.")}
    </Confirm>
    <button type="button" data-testid="nc-lookup" disabled={!approved} onClick={()=>{
      if (!approved)return;
      setApproved(false);
      setFollow(false);
      send({action:"lookup",id:button.id,confirmed:true,...(follow?{follow:true as const}:{})});
    }}>{t("验证只读查阅","Check read-only lookup")}</button>
  </div>;
}

export function TeachingChecks({state,lang,send}:Props) {
  const t=translate(lang);
  const {completion:report}=state;
  if (state.private_input!==true || state.stage!=="teach" || !report)return null;
  const save=teachingButton(state,report.save_id);
  const lookup=lookupControl(state);
  const ready=save && mayRecordButton(state,save,"save");
  const reasons:Record<string,string>={
    NO_INPUT:t("请先示范输入","Record an input first"),
    MISSING_FIELDS:t("请补齐字段","Complete all fields"),
    MISMATCH:t("请核对示范值和标签","Check sample values and labels"),
    AMBIGUOUS_SAVE:t("无法确定唯一保存按钮","No unique save button"),
    DISABLED:t("保存按钮已禁用","Save button disabled"),
    INCOMPLETE_LEDGER:t("缺少完整台账","Complete list required"),
    COVERAGE:t("台账列数不足","Too few columns to cover the fields"),
    EARLY_SAVE:t("台账已变化，请先查原单，禁止再保存","The register changed. Check the original before any new save."),
  };
  const buttonState=!save ? reasons.AMBIGUOUS_SAVE :
    save.enabled===true ? t("唯一保存按钮可用","Single save button enabled") : reasons.DISABLED;
  const blockers=report.blockers.map(code=>Object.hasOwn(reasons,code)?reasons[code]:t("需人工核对","Review needed"))
    .filter(reason=>reason!==buttonState);
  const total=state.steps.filter(s=>s.role==="field").length+report.missing.length+report.omitted;
  function fieldNames(ids:string[]) {
    const names=ids.map(id=>{
      const i=state.controls.findIndex(c=>c.id===id);
      return i>=0 ? "#"+(i+1)+" "+state.controls[i].label : state.steps.find(s=>s.id===id)?.label;
    }).filter(Boolean);
    return names.length ? " ("+names.join(", ")+")" : "";
  }
  const sources=report.sources.map(source=>source==="tabular"?t("制表符文本","Tab-separated text"):
    source==="business_columns"?t("业务列","Business columns"):
    source==="table"?t("表格","Table"):t("其他","Other"));
  return <div className="nc-checks">
    <div data-testid="nc-completion" role="status">
      {report.sources.includes("business_columns") && <p className="nc-warning">
        {t("只能核对完整的业务列，系统 ID 不可读。限空白测试副本首笔记录。","All business columns must match. The system ID is unreadable. Limited to the first record of a clean test copy.")}</p>}
      <strong>{t("表单核对","Form check")}</strong>
      {" · "}{t("已核对","Verified")} {report.verified}/{total}
      {" · "}{t("未示范","Unrecorded")} {report.missing.length}{fieldNames(report.missing)}
      {" · "}{t("未识别","Omitted")} {report.omitted}
      {" · "}{t("不一致","Mismatches")} {report.mismatches.length}{fieldNames(report.mismatches)}
      <div>{buttonState} · {t("完整台账列数","List columns")} {report.columns.join(" / ") || "—"}
        {!!sources.length && " · "+sources.join(" / ")}
      </div>
      {!ready && <div className="nc-blockers">
        <strong>{t("暂不能保存","Save blocked")}</strong>{blockers.length>0 && " · "+blockers.join(" · ")}
      </div>}
    </div>
    {lookup && <LookupConsent key={state.rev+":"+lookup.id} lang={lang} send={send} button={lookup}/>}
  </div>;
}

export function TeachingEvidence({state,lang}:Pick<Props,"state"|"lang">) {
  const t=translate(lang);
  const {ledger_route:route,teaching_save:save}=state;
  // A separate list may not be visible on the entry page. Only cold reads prove persistence.
  const verified=save && save.dispatched===true && save.persisted===true &&
    Number.isSafeInteger(save.checks) && save.checks>=2 && save.reason==="VERIFIED";
  const reasons:Record<string,string>={
    READBACK_PENDING:save?.checks===1 ? t("发布时再次核对","Recheck on publish") : t("等待读取台账","Waiting for list readback"),
    NO_DELTA:t("台账没有新增记录","No new list entry"),
    MISMATCH:t("回读与示范不符","Readback differs from the sample"),
    UNVERIFIED:t("未通过核对","Check failed"),
  };
  return <>
    {state.tables?.some(item=>item.source==="business_columns") && state.stage!=="teach" &&
      <p className="nc-warning">{t("仅核对已录入的业务列，未核实系统 ID。","Business fields only. The system ID was not verified.")}</p>}
    {route && <p data-testid="nc-ledger-route" role="status">
      {t("只读查阅","Read-only lookup")} · <bdi>{route.label}</bdi>
      {" · "}{route.checked===true?t("重开后已复查","Rechecked after reopening"):t("待复查","Recheck pending")}
      {" · "}{t("台账数","Lists")} {route.table_count}
    </p>}
    {save && <p data-testid="nc-teaching-save" role="status" className={verified?undefined:"nc-warning"}>
      <strong>{t("示范保存","Teaching save")}</strong>
      {" · "}{save.dispatched===true?t("已发出","Dispatched"):t("未确认发出","Dispatch unconfirmed")}
      {" · "}{save.observed===true?t("原页已匹配示范单","Sample matched on original page"):t("原页未匹配示范单","No match on original page")}
      {" · "}{t("重开核对","Reopen checks")} {save.checks}
      {" · "}{verified?t("已确认写入","Persistence verified"):t("写入待核实","Persistence unverified")}
      {Object.hasOwn(reasons,save.reason) && " · "+reasons[save.reason]}
      {" · "}{t("仅限教学副本，不作业务回执。","Teaching copy only. No business receipt.")}
    </p>}
  </>;
}
