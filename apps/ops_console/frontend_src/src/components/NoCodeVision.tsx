import React,{useState} from "react";
import type {Assist,Box,VisionMode} from "../lib/noCode";
import {Confirm,translate,type Props} from "./NoCodeParts";
import {diagnosticText} from "../lib/desktopDiagnostic";
import {WindowsVisionReview} from "./WindowsVisionReview";

type VisionProps=Props & {desktop?:boolean;assist?:Assist;disabled:string[];choose:(index:number)=>void};

function validBox(box:Box|undefined):box is Box {
  if (!Array.isArray(box) || box.length!==4 || !box.every(Number.isFinite))return false;
  const [x,y,w,h]=box;
  return x>=0 && y>=0 && w>0 && h>0 && x+w<=1 && y+h<=1;
}

function position([x,y,w,h]:Box) {
  return {left:x*100+"%",top:y*100+"%",width:w*100+"%",height:h*100+"%"};
}

// Only the index of a detected, eligible control can be selected. Coordinates
// and vision output are never used in a recording or execution request.
export function Vision({state,lang,send,assist,disabled,choose,desktop}:VisionProps) {
  const t=translate(lang);
  const [approved,setApproved]=useState(false);
  const [marked,setMarked]=useState(-1);
  const available=state.stage==="teach" && assist && (assist.source==="ocr" || assist.source==="locate" ||
    (assist.source==="model" && (assist.modelCalled===true || assist.modelCalled===undefined)));
  const boxes=available && assist.source!=="locate" && Array.isArray(assist.boxes)
    ? assist.boxes.filter(b=>b && typeof b.text==="string" && b.text && validBox([b.x,b.y,b.w,b.h])) : [];
  const pins=available ? state.controls.flatMap((c,index)=>
    disabled[index]==="" && validBox(c.box) ? [{index,label:c.label,box:c.box}] : []) : [];
  const roles={open:t("打开或导航","Open or navigate"),field:t("填写字段","Fill field"),save:t("最终保存","Final save")};
  const picks=available && assist.source!=="locate" && Array.isArray(assist.suggestions) ? assist.suggestions.flatMap(item=>{
    if (!item)return [];
    const {id,role,label}=item;
    const index=state.controls.findIndex(c=>c.id===id);
    const c=state.controls[index];
    if (c?.enabled!==true || c.label!==label || disabled[index]!=="")return [];
    const valid=c.kind==="button" ? role==="open" || role==="save" : role==="field";
    return valid?[{index,role}]:[];
  }) : [];
  const modelStatus=assist?.source==="model" && available ? (picks.length?"draft":"unused") :
    !available && assist?.modelCalled===true ? "unused" : !available ? "unavailable" : undefined;
  const image=available && typeof assist.image==="string" && /^iVBORw0KGgo[A-Za-z0-9+/]+=*$/.test(assist.image);
  function request(mode:VisionMode) {
    if (!approved || state.stage!=="teach")return;
    setApproved(false);
    setMarked(-1);
    send({action:"assist",mode,confirmed:true});
  }
  return <div id="nc-vision-panel" className="nc-vision">
    <p>{t("编号框只选中下方已识别的项目。OCR 可标出文字，本机模型可建议步骤。每一步的控件、示范值和按钮用途都需亲自确认。找不到可靠的对应项时请停止。",
      "Numbers select detected controls. OCR highlights text. A local model can suggest steps. Check the item, sample and button purpose yourself each time. Stop if no reliable match exists.")}</p>
    <Confirm id="vision-consent" checked={approved} onChange={setApproved}>
      {t("我确认当前练习窗口没有敏感信息，允许本次仅在本机读取窗口图像。",
        "The practice window contains no sensitive information. Allow one local-only capture of this window.")}
    </Confirm>
    <div className="nc-actions">
      <button data-testid="nc-locate" disabled={!approved} onClick={()=>request("locate")}>{t("查看控件编号","Show control numbers")}</button>
      <button data-testid="nc-ocr" disabled={!approved} onClick={()=>request("ocr")}>{t("OCR 定位","Locate text with OCR")}</button>
      <button data-testid="nc-model" disabled={!approved} onClick={()=>request("model")}>
        {t("本机多模态模型建议","Local multimodal suggestions")}</button>
    </div>
    {assist && <div role="status" data-testid="nc-vision-result" data-source={assist.source} data-model-status={modelStatus}>
      {modelStatus==="unused" ? <p className="nc-warning">{t("已尝试调用本机模型，没有可采纳的建议。请手动核对下方项目。",
        "Local model requested. No suggestions were accepted. Check the controls manually.")}</p> :
        !available ? <p className="nc-warning">{diagnosticText(assist.diagnostic,lang) || t("本机识别服务不可用，请手动对照下方已识别项目。",
          "Local recognition unavailable. Check the detected items below manually.")}{assist.note==="Offline" && " · Offline"}</p> :
          <p>{assist.source==="ocr"?t("本机 OCR 定位","Local OCR"):assist.source==="locate"?
            t("本机控件定位","Local control locations"):t("本机模型建议","Local model suggestions")}</p>}
      {typeof assist.model==="string" && /^[\w][\w:./-]{0,99}$/.test(assist.model) && <small>
        {t("本机模型","Local model")} · {assist.model}
        {typeof assist.elapsedMs==="number" && Number.isFinite(assist.elapsedMs) && assist.elapsedMs>=0 &&
          " · "+Math.round(assist.elapsedMs)+" ms"}
      </small>}
    </div>}
    {available && <>
      {image && <div className="nc-image">
        <img src={"data:image/png;base64,"+assist.image} alt={t("练习窗口截图","Practice window capture")}/>
        {boxes.map((b,i)=><span key={i} aria-hidden="true" className={i===marked?"nc-marked":""}
          style={position([b.x,b.y,b.w,b.h])}/>)}
        {pins.map(({index,label,box})=><button key={index} type="button" className="nc-pin"
          data-testid={"nc-pin-"+index} aria-label={t("选中项目 ","Select control ")+(index+1)+" · "+label}
          title={(index+1)+". "+label} style={position(box)} onClick={()=>choose(index)}>
          <b>{index+1}</b>
        </button>)}
      </div>}
      {assist.source==="ocr" && !!boxes.length && <>
        <p>{t("选择文字可高亮对应位置。","Choose text to highlight its location.")}</p>
        <div className="nc-actions nc-boxes">
          {boxes.map((b,i)=><button key={i} data-testid={"nc-box-"+i} aria-pressed={i===marked}
            onClick={()=>setMarked(i)}>{i+1}. {b.text}</button>)}
        </div>
      </>}
      {picks.length ? <>
        {assist.source==="model" ? <>
          <h3>{t("流程草稿","Workflow draft")}</h3>
          <p>{t("以下是模型建议的步骤和用途，请逐项确认。点击只定位控件并清除本次草稿。请手动声明这一步，再按需获取新建议。",
            "Check each proposed step and role. Selecting an item locates the control and clears this draft. Define the step yourself, then request new suggestions if needed.")}</p>
        </> : <p>{t("定位到已识别项目，仍需手动声明这一步。","Locate a known item, then define the action yourself.")}</p>}
        <ol className="nc-list">
          {picks.map(({index,role})=><li key={index}>
            <button data-testid={"nc-suggestion-"+index} data-role={role} onClick={()=>choose(index)}>
              {roles[role]} · {state.controls[index].label} (#{index+1})
            </button>
          </li>)}
        </ol>
      </> : (!image || !pins.length) && modelStatus!=="unused" &&
          <p>{t("没有可用的对应项目，请手动核对。","No available match. Check manually.")}</p>}
    </>}
    {desktop && state.stage==="teach" && <WindowsVisionReview lang={lang}
      target={{mode:"A",app:state.app,rev:state.rev}} teaching={{controls:state.controls,disabled,choose}}/>}
  </div>;
}
