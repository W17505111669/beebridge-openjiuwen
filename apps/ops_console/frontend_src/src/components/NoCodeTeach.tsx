import React,{useRef,useState} from "react";
import {ArrowDown,ArrowUp,Trash2} from "lucide-react";
import {canUseCua,emptyCell,isCell,lookupControl,mappedLedger,mayRecordButton,proposalFor,validCuaText,validEdits,type Assist,type Control,type Edit,type Step} from "../lib/noCode";
import {Vision} from "./NoCodeVision";
import {TeachingChecks} from "./NoCodeChecks";
import {Columns,Confirm,Entry,Evidence,Ledger,translate,type Props} from "./NoCodeParts";

function remainingCells({controls,steps}:Props["state"]) {
  return controls.filter(c=>c.cell!==undefined && !steps.some(s=>s.role==="field" && s.id===c.id)).length;
}

export function RecordStep({state,lang,control:c,send}:Props & {control:Control}) {
  const t=translate(lang);
  const [role,setRole]=useState<Step["role"]|"">(c.kind==="button"?"":"field");
  const [name,setName]=useState(c.kind==="button"?"":c.label);
  const [value,setValue]=useState("");
  const [consent,setConsent]=useState(false);
  const [blank,setBlank]=useState(false);
  const [cua,setCua]=useState(false);
  const offerCua=role==="field" && canUseCua(state,c);
  const clean=validCuaText(name.trim(),value);
  const fields=state.steps.filter(s=>s.role==="field");
  const canSave=!remainingCells(state) && mayRecordButton(state,c,"save");
  const canOpen=mayRecordButton(state,c,"open");
  const duplicate=fields.some(s=>s.name.toLowerCase()===name.trim().toLowerCase());
  const valid=role==="field"?!!name.trim() && !!value.trim() && !duplicate && fields.length<10 :
    role==="open" ? canOpen : role==="save" && canSave && fields.some(f=>f.kind==="text") && consent;
  const allowed=valid && (!cua || (offerCua && clean)) && c.enabled===true && state.steps.length<(role==="save"?12:11) &&
    (c.cell===undefined || (emptyCell(c) && blank));
  return <div className="nc-step">
    <h3>{t("示范第","Step ")}{state.steps.length+1}{t(" 步","")} · {c.label}</h3>
    {c.kind==="button"?<>
      <label>{t("点击后会发生什么？","What does this button do?")}
        <select data-testid="nc-role" value={role} onChange={e=>{
          setConsent(false);setRole(e.target.value as Step["role"]|"");
        }}>
          <option value="">{t("请选择","Choose")}</option>
          <option value="open" disabled={!canOpen}>{t("打开表单、切换页面或增加明细行","Open, navigate or add a detail row")}</option>
          <option value="save" disabled={!canSave}>{t("最终保存整张单据","Save the entire record")}</option>
        </select>
      </label>
      {role==="save" ? <>
        {!fields.some(f=>f.kind==="text") && <p className="nc-warning">
          {t("请先示范至少一个可作为单号的文本字段。","First record a text field for the unique reference.")}
        </p>}
        <Confirm id="save-consent" checked={consent} onChange={setConsent}>
          {t("我确认这是唯一的保存按钮，编辑不会自动保存。允许重开教学副本核对初始台账、重演以上步骤、保存一次并再次重开核账。",
            "This is the only save action. Edits do not auto-save. Reopen the teaching copy to check the initial list, replay the steps, save once and reopen to verify.")}
          {state.private_input===true && t(" 同意 CUA 在隔离桌面点击已核对的保存按钮。"," Allow CUA to click the verified save button on the isolated desktop.")}
        </Confirm>
      </> : <p>{t("只可示范不会保存数据的操作。不要点击删除、支付、发送或用途不明的按钮。",
        "Only navigate without saving. Never delete, pay, send or use an unknown action.")}</p>}
    </> : <>
      <label>{t("单据字段名","Field name")}
        <input data-testid="nc-name" autoComplete="off" value={name} onChange={e=>setName(e.target.value)}/>
      </label>
      {duplicate && <p className="nc-warning">{t("字段已重名，请加上明细行号。","Duplicate field. Include the detail row number.")}</p>}
      <label>{t("示范值","Sample value")}<Entry lang={lang} field={c} id="sample" value={value} onChange={setValue}/></label>
      <p>{t("给每项不同的模拟值，便于在台账里找到它。","Use distinct sample values so each one is clear in the list.")}</p>
      {offerCua && <Confirm id="cua-consent" checked={cua} onChange={setCua}>
        {t("允许 CUA 在隔离桌面只点击此空文本框、输入并回读核对。示范、重演和发布后运行此步骤都将使用此方式。核对失败即停止。",
          "Allow CUA to click only this empty text box on the isolated desktop, type and verify the value. This applies to teaching, replay and published runs of this step. Stop if verification fails.")}
      </Confirm>}
      {cua && !!value && !clean && <p className="nc-warning">
        {t("请检查字段名（最多 40 字）和示范值（最多 120 字）。仅用可打印文本，去掉首尾空格，避免以 = + @ - 开头。",
          "Check the field name (up to 40 characters) and value (up to 120). Use printable text without outer spaces or a leading = + @ - symbol.")}
      </p>}
      {c.cell && <Confirm id="blank-consent" checked={blank} onChange={setBlank}>
        {t("我确认示范前整张明细表为空白模板，(null) 文本不算空白。我会逐行填全每一列，连同最终保存共不超过 12 步。",
          "Before teaching, the whole grid was blank. Literal (null) is not blank. I will fill every column in every row within 12 steps, including the final save.")}
      </Confirm>}
    </>}
    <button className="of-primary" data-testid="nc-record" disabled={!allowed}
      onClick={()=>allowed && role && send({action:"record",id:c.id,role,name:name.trim(),value,confirmed:true,
        ...(c.cell?{blank:true}:{}),...(cua===true?{cua:true}:{})})}>
      {role==="save"?t("确认示范保存并核账","Confirm teaching save and verify"):t("执行并记录这一步","Perform and record step")}
    </button>
  </div>;
}

function EditSteps({state,send,lang,cancel}:Props & {cancel:()=>void}) {
  const t=translate(lang);
  const [draft,setDraft]=useState<Edit[]>(()=>state.steps.map((s,index)=>({index,name:s.role==="field"?s.name:""})));
  function move(i:number,direction:number) {
    const next=[...draft];
    next.splice(i+direction,0,...next.splice(i,1));
    setDraft(next);
  }
  const valid=validEdits(state.steps,draft);
  return <section>
    <h2>{t("编辑示范步骤","Edit steps")}</h2>
    <p>{t("应用修改会在新的教学副本中重演所列步骤。要更换示范值，请移除该步后重新示范。",
      "Applying edits replays this list in a new teaching copy. Remove a step and record it again to change its sample value.")}</p>
    <ol>{draft.map(({index,name},i)=>{
      const s=state.steps[index];
      return <li className="nc-edit" key={index}>
        <span>{i+1}. {s.label}{s.cua===true && " · CUA"}</span>
        {s.role==="field"&&<input data-testid={"nc-rename-"+i} aria-label={t("字段名 ","Field name ")+(i+1)}
          value={name} onChange={e=>setDraft(draft.map((v,j)=>i===j?{index,name:e.target.value}:v))}/>}
        <div className="nc-actions">
          <button data-testid={"nc-up-"+i} aria-label={t("上移步骤 ","Move up ")+(i+1)} disabled={i===0} onClick={()=>move(i,-1)}><ArrowUp size={16}/></button>
          <button data-testid={"nc-down-"+i} aria-label={t("下移步骤 ","Move down ")+(i+1)} disabled={i===draft.length-1} onClick={()=>move(i,1)}><ArrowDown size={16}/></button>
          <button data-testid={"nc-remove-"+i} aria-label={t("删除步骤 ","Remove ")+(i+1)} onClick={()=>setDraft(draft.filter((_,j)=>i!==j))}><Trash2 size={16}/></button>
        </div>
      </li>;
    })}</ol>
    {!valid && <p className="nc-warning">{t("请保留至少一步，并给字段取不同的名字。","Keep at least one step and use unique field names.")}</p>}
    <div className="nc-actions">
      <button className="of-primary" data-testid="nc-apply" disabled={!valid}
        onClick={()=>send({action:"edit",steps:draft.map(s=>({...s,name:s.name.trim()}))})}>
        {t("应用并在新副本重演","Apply and replay in new copy")}</button>
      <button data-testid="nc-cancel-edit" onClick={cancel}>{t("放弃修改","Discard edits")}</button>
    </div>
  </section>;
}

export function Teaching(props:Props & {desktop?:boolean;assist?:Assist;clear:()=>void}) {
  const {state,lang}=props;
  const {steps,controls}=state;
  const t=translate(lang);
  const [editing,setEditing]=useState(false);
  const [selected,setSelected]=useState(-1);
  const [vision,setVision]=useState(!!props.assist);
  const buttons=useRef<(HTMLButtonElement|null)[]>([]);
  function dismiss() {
    setVision(false);
    if (props.assist)props.clear();
  }
  function choose(i:number) {
    if (!controls[i] || reasons[i] || state.stage!=="teach")return;
    dismiss();
    setSelected(i);
    buttons.current[i]?.focus();
  }
  if (editing)return <EditSteps {...props} cancel={()=>setEditing(false)}/>;
  const kinds={text:t("文本","Text"),check:t("勾选框","Checkbox"),select:t("选项","List"),button:t("按钮","Button")};
  const used=steps.filter(s=>s.role==="field");
  const remaining=remainingCells(state);
  const reasons=controls.map(c=>{
    if(c.enabled!==true)return t("不可用","Disabled");
    if(!Object.hasOwn(kinds,c.kind) || (c.kind==="select" && !c.options.length))return t("暂不支持","Unsupported");
    if(!c.id || controls.filter(v=>v.id===c.id).length!==1)return t("无法区分","Ambiguous");
    if(c.id===state.completion?.lookup_id)return t("仅供查阅台账","List lookup only");
    if(c.id===state.completion?.save_id && !mayRecordButton(state,c,"save"))return t("暂不能保存","Save blocked");
    if(steps.some(v=>v.id===c.id))return t("已记录","Recorded");
    if(c.cell!==undefined && !emptyCell(c))return t("需空白单元格","Blank cell required");
    if(c.kind!=="button" && (used.length>=10 || steps.length>=11))return t("已达上限","Limit reached");
    return "";
  });
  return <>
    <TeachingChecks {...props}/>
    <div className="nc-vision-toggle">
      <button data-testid="nc-vision" aria-expanded={vision} aria-controls="nc-vision-panel"
        onClick={()=>{if(vision)dismiss();else{setSelected(-1);setVision(true)}}}>
        {vision?t("关闭视觉辅助并清除结果","Close visual help and clear results"):
          t("识别不全？视觉辅助","Missing items? Visual help")}</button>
      {vision && <Vision {...props} disabled={reasons} choose={choose}/>}
    </div>
    <div className="nc-split">
    <section>
      <h2>{t("选择下一步要操作的项目","Choose the next item")}</h2>
      <p>{t("按平时填单的顺序逐项示范。每步后重新读取界面。相同名称按当前顺序编号，不能分辨时请停止。",
        "Follow your normal entry order. The view refreshes after each step. Items are numbered in display order. Stop if two items are indistinguishable.")}</p>
      {reasons.every(Boolean) && !lookupControl(state) && <p className="nc-warning">
        {t("未识别到可用项目。请重新读取界面，仍无可用项时停止示范。","No usable item found. Read the screen again. Stop if the required item stays unavailable.")}
      </p>}
      <div className="nc-controls">
        {controls.map((c,i)=><button key={i} data-testid={"nc-control-"+i} disabled={!!reasons[i]}
          ref={el=>{buttons.current[i]=el}} aria-pressed={i===selected} onClick={()=>choose(i)}>
          <span>{i+1}. {c.label} {c.kind!=="button" && c.value && <small>· {c.value}</small>}
            {isCell(c.cell) &&
              <small className="nc-cell" data-testid={"nc-cell-"+i} data-row={c.cell.row} data-column={c.cell.column}>
                {t("第 "+c.cell.row+" 行 · 第 "+c.cell.column+" 列","Row "+c.cell.row+" · Column "+c.cell.column)}
                {c.cell.header && " · "+c.cell.header}
              </small>}
          </span>
          <small>{reasons[i] || kinds[c.kind]}</small>
        </button>)}
      </div>
    </section>
    <section>
      {!!controls[selected] && !reasons[selected] && <RecordStep key={selected} {...props} control={controls[selected]}/>}
      <div className="nc-row">
        <h2>{t("已记录","Recorded")} · {steps.length}/12</h2>
        {!!steps.length && <button data-testid="nc-edit" onClick={()=>{dismiss();setEditing(true)}}>{t("编辑步骤","Edit steps")}</button>}
      </div>
      <ol className="nc-list">{steps.map((s,i)=><li key={i}>{s.label}{s.role==="field"?" → "+s.name:""}
        {s.cua===true && <strong data-testid="nc-cua-step"> · CUA</strong>}
      </li>)}</ol>
      {controls.some(c=>c.cell) && <p data-testid="nc-grid-progress" data-remaining={remaining}>
        {remaining?t("还需示范 "+remaining+" 个明细单元格，填全后才能选择最终保存。",
          "Record "+remaining+" more detail cells before choosing the final save."):
          t("当前明细已示范，请逐行核对。","All visible detail cells were recorded. Check each row.")}
      </p>}
      <p>{t("一张单据可含 1–10 项。多行明细要分别示范，取名如“明细1数量”“明细2数量”。最后选择唯一的保存按钮。",
        "Record 1–10 fields. Give each detail row its own fields, such as Qty 1 and Qty 2. Finish with the single save button.")}</p>
    </section>
    </div>
  </>;
}

export function Mapping({state,lang,send}:Props) {
  const t=translate(lang);
  const {tables,fields}=state;
  const proposal=proposalFor(state);
  const [id,setId]=useState(proposal?.table??"");
  const [reference,setReference]=useState(proposal?.reference??-1);
  const [columns,setColumns]=useState(()=>proposal?.columns??fields.map(()=>-1));
  const [consent,setConsent]=useState(false);
  const table=tables.find(v=>v.id===id);
  const selection={table:id,reference,columns};
  const bound=proposalFor(state,selection);
  const enabled=consent && !!mappedLedger(state,selection);
  return <section>
    <h2>{t("用重开的台账核对示范单","Match the sample against the reopened list")}</h2>
    <p>{t("选择重开后可完整读取的台账。用唯一文本单号查重，再为每个字段指定核账列。如果多项合并显示，可选同一列，系统会按示范值识别分隔方式。",
      "Choose a complete list available after reopening. Identify a unique text reference and match every field. If several values appear together, select the same column to infer separators from the sample.")}</p>
    {bound && table ? <div className="nc-proposal" data-testid="nc-proposal" data-mode={bound.mode} data-lines={bound.lines}>
      <h3>{t("根据示范生成的适配器建议","Suggested adapter from the sample")}</h3>
      <p>{table.label} · {table.rows.length} {t("行","rows")} · {t("示范新增 ","Sample added ")}{bound.lines}
        {t(" 行"," rows")} · {t("单号字段","Reference")} {fields[reference].name}</p>
      {bound.mode==="rows" && <p>{t("同一单号的多行明细按一张单据核账。同一列可对应不同行的字段，请核对每一行。",
        "Rows with the same reference form one record. A column can hold different fields on different rows. Check every row.")}</p>}
      <ul>{[...new Set(columns)].map(c=><li key={c} data-testid={"nc-column-group-"+c}>
        {c+1}. {table.headers[c]} ← {fields.filter((_,i)=>columns[i]===c).map(f=>f.name).join(" · ")}
      </li>)}</ul>
      <Evidence label={t("示范凭据摘要","Teaching proof")} value={bound.proof}/>
    </div> : <div data-testid="nc-mapping-help">
      <p>{t("请手动匹配台账。示范值重复、列无法区分、台账不完整或重开后数值发生变化，都会妨碍精确核账。无法逐项核实时请停止。",
        "Map the list manually. Duplicate samples, ambiguous columns, incomplete lists or changed values after reopening can prevent an exact match. Stop if any field cannot be verified.")}</p>
      {proposal && <button data-testid="nc-restore-proposal" onClick={()=>{
        setConsent(false);setId(proposal.table);setColumns(proposal.columns);setReference(proposal.reference);
      }}>{t("恢复示范建议","Restore suggestion")}</button>}
    </div>}
    <div className="nc-fields">
      <label>{t("台账","List")}
        <select data-testid="nc-table" value={id} onChange={e=>{
          setConsent(false);setId(e.target.value);setColumns(fields.map(()=>-1));
        }}>
          <option value="">{t("请选择","Choose")}</option>
          {tables.map((v,i)=><option key={i} value={v.id}>{i+1}. {v.label} ({v.rows.length})</option>)}
        </select>
      </label>
      <label>{t("唯一单号字段","Unique reference")}
        <select data-testid="nc-reference" value={reference} onChange={e=>{setReference(Number(e.target.value));setConsent(false)}}>
          <option value="-1">{t("请选择文本字段","Choose a text field")}</option>
          {fields.map((f,i)=>f.kind==="text" && <option key={f.id} value={i}>{f.name}</option>)}
        </select>
      </label>
    </div>
    {!tables.some(v=>v.complete && v.headers.length) && <p className="nc-warning">
      {t("找不到完整台账。请重新读取界面，仍无法核账时不可发布。","No complete list found. Read the screen again. Publishing requires a verifiable list.")}
    </p>}
    {table && <>
      <Ledger table={table} lang={lang} group={bound?.mode==="rows"?{column:columns[reference],lines:bound.lines}:undefined}/>
      <Columns lang={lang} state={state} source="ledger" headers={table.headers} columns={columns}
        onChange={cols=>{setConsent(false);setColumns(cols)}}/>
    </>}
    <Confirm id="publish-consent" checked={consent} onChange={setConsent}>
      {t("已核对全部字段，台账完整且未筛选。编辑不会自动保存，仅在最后保存一次。发布后本安装的映射将锁定，只能在独立副本中使用模拟数据，禁止连接真实 ERP 或处理真实款项。",
        "I checked all fields and the complete, unfiltered list. Edits do not auto-save. There is one final save. Publishing locks this mapping for this installation. Use isolated samples only, never a live ERP or real payments.")}
    </Confirm>
    <button className="of-primary" data-testid="nc-publish" disabled={!enabled}
      onClick={()=>enabled && send({action:"publish",...selection,confirmed:true,...(bound?{proposal:bound.proof}:{})})}>
      {t("校验并发布到独立副本","Validate and publish to a separate copy")}</button>
  </section>;
}
