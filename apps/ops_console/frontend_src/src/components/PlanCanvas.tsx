import {useEffect,useRef,useState} from "react";
import {ArrowDown,ArrowUp,ArrowRight,ArrowRightToLine,Clock3,Copy,FileCheck2,FileOutput,
  GitFork,GripVertical,Hand,Layers,Monitor,PanelRight,Plus,Save,SearchCheck,
  ShieldCheck,SquareArrowOutUpRight,Trash2,AppWindow, X} from "lucide-react";
import type {Lang} from "../types";
import {addNode,isDesktop,moveNode,planText,withNodes,type Flow,type Issue,type PlanCatalog,type PlanNode} from "../lib/planSteps";
import {WorkspaceDialog} from "./WorkspaceDialog";

type Props = {
  lang:Lang; flow:Flow; catalog:PlanCatalog; selected:string; select:(id:string)=>void; busy:boolean;
  edit:(next:Flow,focus?:string)=>void; changeTemplate:(next:Flow)=>void; apps:()=>void;
  issues:Issue[]; jump?:Issue; undo:()=>void;
};
const icons={LOOKUP:SearchCheck,GATE:ShieldCheck,OPEN:AppWindow,APPLY:ArrowRightToLine,NEXT:ArrowRight,
  SAVE:Save,WAIT:Clock3,VERIFY:FileCheck2,HANDOFF:Hand,OUTPUT:FileOutput};
const wait:PlanNode={id:"wait",op:"WAIT",action:"",window:"current",page:"",timeout_s:5,on_failure:"stop"};

export function PlanCanvas({lang,flow,catalog,selected,select,edit,busy,changeTemplate,apps,issues,jump,undo}:Props) {
  const {op,t,template,scope,action,when}=planText(lang);
  const {nodes}=flow;
  const index=nodes.findIndex(n=>n.id===selected);
  const current=nodes[index];
  const next=nodes[index+1];
  const spec=current && action(current,catalog);
  const source=catalog.templates.find(f=>f.template===flow.template)!;
  const desktop=isDesktop(flow.template);
  const orders=flow.template==="orders";
  const targets=catalog.targets.filter(target=>target.templates.includes(flow.template) && (!orders||target.id==="qa-orders"));
  const options=desktop ? [...source.nodes,wait] : source.nodes;
  const [drawer,setDrawer]=useState<"palette"|"properties">();
  const [narrow,setNarrow]=useState(false);
  const [drag,setDrag]=useState<number>();
  const [over,setOver]=useState<number>();
  const panel=useRef<HTMLDivElement>(null);
  const selectedButton=useRef<HTMLButtonElement>(null);
  const inspector=useRef<HTMLDivElement>(null);
  const details=t("步骤属性","Properties"),palette=t("步骤与应用","Steps and apps");
  const fields=catalog.fields[flow.template];
  useEffect(()=>{
    const observer=new ResizeObserver(([entry])=>{
      if(entry.contentRect.width){setNarrow(entry.contentRect.width<794);if(entry.contentRect.width>=794)setDrawer(undefined)}
    });
    observer.observe(panel.current!);
    return ()=>observer.disconnect();
  },[]);
  useEffect(()=>{
    if(!jump)return;
    const node=nodes.find(n=>n.id===jump.node);
    if(node)select(node.id);
    if (narrow)setDrawer(node||!jump.code.includes("target")?"properties":"palette");
    const id=node?"pl-active":jump.code.includes("target")?"pl-target":jump.code==="row_limit"?"pl-limit":
      jump.code==="name_required"?"pl-name":"pl-mapping";
    requestAnimationFrame(()=>document.getElementById(id)?.focus());
  },[jump]);
  useEffect(()=>{
    selectedButton.current?.scrollIntoView({block:"nearest"});
    inspector.current?.scrollTo(0,0);
  },[selected,flow.template]);
  const title=(n:PlanNode)=>{
    const a=action(n,catalog);
    return a ? (lang==="zh"?a.goal:op[n.op])+(a.page?" · "+a.page:"") : op[n.op];
  };
  const routes=(n:PlanNode)=>flow.edges.filter(edge=>edge.source===n.id && edge.when!=="next");
  function insert(n:PlanNode,at=index+1) {
    const changed=addNode(flow,at,n);
    edit(changed,changed.nodes[at].id);
    setDrawer(undefined);
  }
  function move(from:number,to:number) {
    edit(moveNode(flow,from,to),nodes[from].id);
    requestAnimationFrame(()=>selectedButton.current?.scrollIntoView({block:"nearest"}));
  }
  function update(changes:Partial<PlanNode>) {
    edit({...flow,nodes:nodes.map(n=>n===current?{...n,...changes}:n)});
  }
  const toolbox=<fieldset className="pl-stack pl-palette" disabled={busy}>
    <label>{t("起始模板","Start from a template")}
      <select data-testid="plan-template" value={flow.template} onChange={e=>{
        changeTemplate(catalog.templates.find(f=>f.template===e.target.value)!);
        setDrawer(undefined);
      }}>
        {catalog.templates.map(f=><option key={f.template} value={f.template}>{template[f.template]}</option>)}
      </select>
    </label>
    <label>{orders?t("目标账套","Target account"):t("已接入应用","Registered app")}
      <select data-testid="plan-target" id="pl-target" value={flow.target} onChange={e=>edit({...flow,target:e.target.value})}>
        <option value="">{t("请选择目标","Select target")}</option>
        {flow.target&&!targets.some(x=>x.id===flow.target)&&<option value={flow.target} disabled>{flow.target} · {t("不可用","Unavailable")}</option>}
        {targets.map(x=><option key={x.id} value={x.id}>{x.label===x.id?x.id:x.label+" · "+x.id}</option>)}
      </select>
    </label>
    {!targets.length && <div>
      <small>{orders?t("可先编辑草稿。请在含 tests 目录的应用根目录运行 tests/manual/Start-D14-Practice.cmd，进入隔离订单练习。","Drafts are available. In the application root, run tests/manual/Start-D14-Practice.cmd for isolated order practice."):
        t("没有兼容目标，仍可编辑草稿。","No compatible targets. You can still edit a draft.")}</small>
      {!orders&&<button className="pl-link" onClick={apps}><Monitor/>{t("应用目录","Applications")}<SquareArrowOutUpRight/></button>}
    </div>}
    {flow.template==="shipping" && <small>{t("同一应用须登记发运单主窗和所属承运登记子窗。","Register both the shipment window and its carrier dialog in the same application.")}</small>}
    {flow.template==="shipping" && <small style={{overflowWrap:"anywhere"}}>{targets.some(a=>a.id==="dispatch-lab")
      ? t("跨软件填报请选择 dispatch-lab。发布后，从已发布流程选择来源。映射名称也用作 Excel 列标题。",
          "For transfers, select dispatch-lab, publish and choose a source in Published. Field labels also define the Excel headers.")
      : t("跨软件填报练习请在应用根目录运行 tests/manual/Start-D16-Practice.cmd。",
          "For transfer practice, run tests/manual/Start-D16-Practice.cmd in the application root.")}</small>}
    <div className="pl-divider">
      <h3>{t("添加步骤","Insert step")}</h3>
      <small>{t("插入选中步骤之后","Insert after selection")}</small>
    </div>
    <div className="pl-options">{options.map(n=>{
      const Icon=icons[n.op];
      return <button key={n.id} disabled={nodes.length>=32} data-testid={"plan-add-"+n.id} onClick={()=>insert(n)}>
        <Icon/>{title(n)}<Plus className="pl-push"/></button>;
    })}</div>
    <small>{desktop?t("含等待最多 12 个桌面动作。","Up to 12 desktop steps including waits."):orders?
      t("单层逐行处理，每批最多 1,000 行。","One pass per batch, up to 1,000 rows."):
      t("仅供静态核对，禁止自动付款。","Review only. Automatic payment is unavailable.")}</small>
  </fieldset>;

  const controls=[
    [t("上移","Move up"),ArrowUp,()=>move(index,index-1),index<1],
    [t("下移","Move down"),ArrowDown,()=>move(index,index+1),index>=nodes.length-1],
    [t("复制步骤","Duplicate step"),Copy,()=>insert(current),nodes.length>=32],
    [t("删除步骤","Delete step"),Trash2,()=>{
      const rest=nodes.filter(n=>n!==current);
      edit(withNodes(flow,rest),rest[Math.min(index,rest.length-1)]?.id??"");
    },false],
  ] as const;
  const help={
    LOOKUP:t("登记并查重。仅确认可继续时才进入审批。","Only proceed to approval when the duplicate check permits it."),
    GATE:t("核对策略与许可。人工确认运行不能替代审批。","Check policy and permits. Confirming a run cannot replace approval."),
    VERIFY:t("按原单号独立核对。结果未知时请保留窗口，勿重投。","Check the original record independently. Keep the window open and never resubmit if uncertain."),
    OUTPUT:t("仅输出已取得的证据。流程结束不代表已核验。","Report the available evidence. Completion alone does not prove a save."),
    HANDOFF:t("仅由人工复核。不会发出付款或终审动作。","Manual review only. No payment or final approval will be issued."),
  };
  const properties=<fieldset className="pl-stack pl-properties" disabled={busy}>
    <label>{t("流程名称","Workflow name")}
      <input data-testid="plan-name" id="pl-name" value={flow.name} maxLength={80} onChange={e=>edit({...flow,name:e.target.value})}/>
    </label>
    {orders && <label>{t("每批行数上限","Maximum rows per batch")}
      <input id="pl-limit" data-testid="plan-limit" type="number" min={1} max={1000} value={flow.max_rows||""}
        onChange={e=>edit({...flow,max_rows:Number(e.target.value)})}/>
    </label>}
    {current && <div className="pl-stack pl-divider" id="pl-active" tabIndex={-1}>
      <div className="pl-line"><h3>{index+1} · {title(current)}</h3>
        <div className="pl-rowtools">{controls.map(([label,Icon,click,disabled])=>
          <button key={label} aria-label={label} title={label} disabled={disabled} onClick={click}><Icon/></button>)}</div>
      </div>
      {spec ? <>
        <p>{desktop?scope(current):t("已选账套","Selected account")} · {spec.goal}</p>
        {desktop && <>
          <label>{t("失败处理","On failure")}
            <select value={current.on_failure} onChange={e=>update({on_failure:e.target.value as PlanNode["on_failure"]})}>
              <option value="stop">{t("停止","Stop")}</option>
              <option value="manual">{t("停止并转人工","Stop for manual review")}</option>
            </select>
          </label>
          <small>{t("两种处理均不自动重试。","Neither option retries the action.")}</small>
          {nodes[index-1]?.op!=="WAIT"&&<button className="pl-btn" disabled={nodes.length>=32} onClick={()=>insert(wait,index)}>
            <Clock3/>{t("在此步前等待","Wait before this step")}</button>}
        </>}
      </> : current.op==="WAIT" ? <>
        <p>{t("只读等待下一动作的窗口和页签就绪。","Wait read-only for the next window and page.")} {next?.action&&scope(next)}</p>
        <label>{t("超时秒数","Timeout in seconds")}
          <input data-testid="plan-timeout" type="number" min={1} max={30} value={current.timeout_s||""}
            onChange={e=>update({timeout_s:Number(e.target.value)})}/>
        </label><small>{t("每次 1–30 秒，合计最多 60 秒。","1–30 s per wait, 60 s total.")}</small>
      </> : <p>{help[current.op as keyof typeof help]}</p>}
      {!!routes(current).length && <div className="pl-routes">
        <span>{current.op==="LOOKUP"?t("可继续","Clear"):t("核准","Approved")} <ArrowRight/> {next?title(next):"—"}</span>
        {routes(current).map(edge=><span key={edge.when}>{when[edge.when]} <ArrowRight/> {edge.when==="pending"||edge.when==="conflict"?
          t("冻结并输出","Hold and report"):op.OUTPUT}</span>)}
      </div>}
    </div>}
    {!!fields.length && <section className="pl-stack pl-divider" id="pl-mapping" tabIndex={-1}>
      <h3>{t("字段映射","Field mapping")}</h3>
      <small>{orders?t("填写原表的列标题。","Enter the original column headers."):t("编辑表单字段名，蓝色标出本步使用的字段。","Edit form labels. Blue marks fields used in this step.")}</small>
      {fields.map(f=><label key={f.key} className={spec?.fields[f.key]?"pl-used":""}>
        {t(f.label,f.en)}{spec?.fields[f.key]&&spec.fields[f.key]!==t(f.label,f.en)?" → "+spec.fields[f.key]:""}
        <input maxLength={80} data-testid={"plan-map-"+f.key} value={flow.input_mapping[f.key]??""}
          onChange={e=>edit({...flow,input_mapping:{...flow.input_mapping,[f.key]:e.target.value}})}/>
      </label>)}
    </section>}
  </fieldset>;

  return <div className="pl-layout" ref={panel} onKeyDown={e=>{
    if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==="z" && !(e.target instanceof HTMLInputElement)){e.preventDefault();undo()}
  }}>
    {!narrow && <div className="pl-side">{toolbox}</div>}
    <section className="pl-canvas">
      <div className="pl-canvas-head">
        {narrow && <div className="pl-line">
          <button className="pl-btn" onClick={()=>setDrawer("palette")}><Layers/>{palette}</button>
          <button className="pl-btn pl-push" onClick={()=>setDrawer("properties")}><PanelRight/>{details}</button>
        </div>}
        <div className="pl-line"><h2>{flow.name||t("未命名","Untitled")}</h2>
          <small className="pl-push">{nodes.length} {t("步","steps")}</small></div>
        <small>{narrow ? t("点选步骤编辑属性","Select a step to edit"):t("拖动调整顺序，或选中后按 Alt + ↑ / ↓","Drag to reorder or use Alt + ↑ / ↓")}</small>
      </div>
      <ol>{nodes.map((n,i)=>{
        const Icon=icons[n.op];
        const branches=routes(n);
        const label=title(n);
        const hint=n.op==="WAIT"?n.timeout_s+" s":n.action&&desktop?scope(n):"";
        const failed=issues.some(issue=>issue.node===n.id);
        return <li key={n.id} className={over===i?"pl-drop":""}>
          <button className="pl-step" aria-pressed={n.id===selected} ref={n.id===selected?selectedButton:undefined}
            data-testid={"plan-step-"+n.id} data-op={n.op} disabled={busy} draggable={!busy}
            onDragStart={e=>{setDrag(i);e.dataTransfer.effectAllowed="move";e.dataTransfer.setData("text/plain",n.id)}}
            onDragOver={e=>{if(drag!==undefined){e.preventDefault();setOver(i)}}}
            onDrop={e=>{e.preventDefault();if(drag!==undefined)move(drag,i);setDrag(undefined);setOver(undefined)}}
            onDragEnd={()=>{setDrag(undefined);setOver(undefined)}}
            onClick={()=>{select(n.id);if(narrow)setDrawer("properties")}}
            onKeyDown={e=>{
              if(e.altKey && (e.key==="ArrowUp"||e.key==="ArrowDown")) {
                e.preventDefault();move(i,i+(e.key==="ArrowUp"?-1:1));
              }
            }}>
            <span className="pl-number">{String(i+1).padStart(2,"0")}</span><span className="pl-icon"><Icon/></span>
            <span className="pl-copy"><b>{label}</b>{hint&&<small>{hint}</small>}</span>
            {failed&&<span className="pl-error">{t("待修正","Check")}</span>}<GripVertical className="pl-grip"/>
          </button>
          {!!branches.length && <div className="pl-branches"><GitFork/>
            {branches.map(b=>when[b.when]).join(" / ")} <ArrowRight/>{op.OUTPUT}</div>}
        </li>;
      })}</ol>
      {!nodes.length&&<p>{t("从可用步骤中添加第一步。","Add your first step from the palette.")}</p>}
    </section>
    {!narrow && <div className="pl-side" ref={inspector}>{properties}</div>}
    {drawer && narrow && <WorkspaceDialog title={drawer==="palette"?palette:details} onClose={()=>setDrawer(undefined)}>
      <div className="pl-drawer">
        <div className="pl-line"><h3>{drawer==="palette"?palette:details}</h3>
          <button aria-label={t("关闭","Close")} className="pl-push" onClick={()=>setDrawer(undefined)}><X/></button></div>
        {drawer==="palette"?toolbox:properties}
      </div>
    </WorkspaceDialog>}
  </div>;
}
