// Shared navigation and read-only projections for the installed workbench.
// No edits, approval decisions or saves are issued by the dashboard.
import { phaseName, rowLabel, displayMoney } from "./desktop-excel.js";
const outstanding = new Set(["PAUSED", "HANDOFF", "STOPPED"]);
const busyStates = new Set(["RUNNING", "PAUSING", "CANCELLING"]);
const modes = {
    orders: ["订单练习","Order practice"], "order-plans": ["订单流程练习","Order workflows"],
    binding: ["单笔填报练习","Form practice"], teaching: ["发运录制练习","Recording practice"],
    transfer: ["跨软件练习","Transfer practice"], nocode: ["免代码工作台","No-code studio"]
};
const tr = lang => (zh,en) => lang === "zh" ? zh : en;
const fileName = job => job.filename || job.worksheet || job.name;
const shortDate = date => new Date(date * 1000).toLocaleString("sv-SE", {month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit"});
const refs = job => Object.values(job.counts || {}).reduce((n,x) => n+x,0);
const left = j => ["READY","HIGH","PENDING","RUNNING"].reduce((n,k) => n+(j.counts?.[k] || 0),0);
export const needsAction = job => outstanding.has(job.state);
export function useDesktopActivity(React, api, enabled, nav) {
    const [view, set] = React.useState({state:"loading",jobs:[],labels:{}});
    const sequence=React.useRef(0);
    const refresh=React.useCallback(async()=>{
        if(!enabled)return;
        const ticket=++sequence.current;
        try {
            const data=await api.request("/api/desktop-batches/recent",{cache:"no-store"});
            if(ticket===sequence.current)set({...data,state:"ready",updated:Date.now()});
        } catch {
            if(ticket===sequence.current)set(old=>({...old,state:"failed"}));
        }
    },[enabled]);
    const fast=view.jobs.some(j=>busyStates.has(j.state)||j.state==="WAITING");
    React.useEffect(()=>{
        if(!enabled)return;
        refresh();
        const tick=()=>{if(!document.hidden)refresh()};
        const timer=window.setInterval(tick,fast?3500:30000);
        document.addEventListener("visibilitychange",tick);
        return ()=>{sequence.current++;window.clearInterval(timer);document.removeEventListener("visibilitychange",tick)};
    },[enabled,nav,fast,refresh]);
    return {...view,refresh};
}

export function makeWorkbench(React,icons,api,orderText) {
    const {createElement:h,useState,useRef,useEffect}=React;
    const icon=(name,size=17)=>h(icons[name],{size,"aria-hidden":true,strokeWidth:1.8});
    const act=(title,onClick,className,body,opts={})=>h("button",{type:"button",onClick,className,"aria-label":title,...opts},body??title);
    const glyph=(name,tone="blue")=>h("span",{className:"wb-glyph wb-"+tone},icon(name,20));
    function Brand(){
        return h("svg",{viewBox:"0 0 40 40",width:32,height:32,"aria-hidden":true},
            h("path",{d:"M7 5h16c9 0 12 9 6 15 9 6 2 16-5 16H7l5-10h11c3 0 3-3 0-3H7l5-8h10c3 0 3-3 0-3H4Z",fill:"#ee8e05"}),
            h("path",{fill:"#ffbe16",d:"M7 5h17c7 0 10 7 7 12-2-4-5-5-9-5H4Z"}),
            h("path",{d:"M12 15h12c6 0 10 4 10 10-2-2-6-2-11-2H7Z",fill:"#ffb610"}),
            h("path",{d:"M4 26h9L7 36H1Z",fill:"#22375c"}));
    }
    function Shell(p) {
        const t=tr(p.lang),scope=p.scope||"main",main=scope==="main";
        const orders=scope==="orders"||scope==="order-plans";
        const [collapse,fold]=useState(false),[mobile,drawer]=useState(false);
        const [mode,display]=useState(null),[query,change]=useState(""),[selected,select]=useState(0);
        const [found,setFound]=useState({items:[],key:""}),popup=useRef(null),rail=useRef(null),opener=useRef(null);
        const q=query.trim().toLowerCase();
        const canFind=p.excelEnabled&&mode==="search"&&q.length>0;
        useEffect(()=>{
            const media=matchMedia("(max-width:960px)");
            const reset=()=>{fold(false);drawer(false)};
            media.addEventListener("change",reset);
            return ()=>media.removeEventListener("change",reset);
        },[]);
        useEffect(()=>{
            if(!canFind)return;
            const controller=new AbortController();
            const timer=setTimeout(async()=>{
                try{
                    const data=await api.request("/api/desktop-batches/search?q="+encodeURIComponent(q),{signal:controller.signal,cache:"no-store"});
                    if(!controller.signal.aborted)setFound({key:q,items:data.items});
                }catch{if(!controller.signal.aborted)setFound({key:q,items:[],failed:true})}
            },200);
            return ()=>{clearTimeout(timer);controller.abort();};
        },[q,canFind]);
        function close(){
            popup.current?.close();
            display(null);drawer(false);
        }
        function show(kind){
            opener.current=document.activeElement;
            change("");select(0);setFound({items:[],key:""});drawer(false);display(kind);
        }
        function go(v){close();if(v==="orders")p.orders();else if(v==="excel")p.openExcel();else p.go(v)}
        useEffect(()=>{
            if(!mode)return;
            const dialog=popup.current;
            dialog.showModal();
            dialog.querySelector(mode==="search"?"input":"button.wb-command")?.focus();
        },[mode]);
        useEffect(()=>{
            if(mobile)rail.current?.querySelector("button")?.focus();
            const key=e=>{
                if(document.querySelector('dialog[open], [aria-modal=true]'))return;
                if(e.key==="Escape"&&mobile){drawer(false);document.querySelector(".wb-menu")?.focus()}
                if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==="k"&&p.authorized){
                    e.preventDefault();show("search");
                }
            };
            window.addEventListener("keydown",key);
            return ()=>window.removeEventListener("keydown",key);
        },[mobile,p.authorized]);
        const activeExcel=p.activity.jobs.find(j=>busyStates.has(j.state)||j.state==="WAITING"||j.state==="HANDOFF");
        const unknown=p.approvalState!=="ready";
        const nav=(id,title,iconName,count,known=true)=>act(title,()=>go(id),"of-navitem",
            h(React.Fragment,null,icon(iconName,18),h("span",null,title),count!=null&&h("small",null,known?count:"—")),
            {"data-testid":"nav-"+id,"aria-current":p.nav===id?"page":undefined,key:id});
        const routes=[
            ...(main||orders?[["inbox",t("我的待办","My tasks"),"Inbox",p.queueCount,!unknown&&p.batchState==="ready"&&(!p.excelEnabled||p.activity.state==="ready")],
                ["approvals",t("审批中心","Approvals"),"Stamp",p.approvals.length,!unknown]]:[]),
            ...(p.excelEnabled?[["excel",t("Excel 批量填报","Excel to desktop"),"FileSpreadsheet"]]:[]),
            ...(main||orders?[["orders",p.excelEnabled?t("标准订单预检","Order preflight"):t("批量订单","Batch orders"),"Table2"]]:[]),
            ...(main||scope==="binding"?[["workspace",t("操作台","Workspace"),"PlayCircle"]]:[]),
            ...(p.plansEnabled?[["plans",t("流程","Workflows"),"Workflow"]]:[]),
            ...(main||orders?[["insights",t("历史与审计","History & audit"),"History"]]:[]),
            ...(main?[["apps",t("应用目录","Applications"),"Blocks"],["settings",t("设置","Settings"),"Settings"]]:[])
        ];
        const command=(label,sub,icon,action,key)=>({label,sub,icon,action,key:key||label});
        const ordersTitle=p.excelEnabled?t("标准订单预检","Order preflight"):t("Excel 批量订单","Excel batch orders");
        const create=[
            ...(p.excelEnabled?[command(t("Excel 批量填报","Excel to desktop"),
                activeExcel?t("有未结束的批次，先查看进度","Review the active batch first"):t("把工作表逐行填到已登记的桌面软件","Map a workbook to a desktop form"),"FileSpreadsheet",
                ()=>activeExcel?p.openExcel({job:activeExcel.id}):p.openExcel({fresh:true}))]:[]),
            ...(main?[command(t("添加桌面软件","Add desktop app"),t("扫描本机窗口，核对并保存字段","Scan a Windows form"),"Monitor",()=>p.add("desktop")),
                command(t("添加网页应用","Add web app"),t("识别网页表单和提交范围","Inspect a web form"),"Globe",()=>p.add("web"))]:[]),
            ...(main||orders?[command(ordersTitle,p.excelEnabled?t("检查标准订单格式，不提交到桌面软件","Check four standard columns without posting"):t("先预检表格，再选择模拟账套","Preview orders in a test account"),"Table2",()=>p.orders({batchId:"",newBatch:true}))]:[]),
            command(t("查看使用教程","Open tutorials"),t("按场景查看步骤和示例","Step-by-step examples"),"BookOpen",p.help)
        ];
        const search=[
            ...(canFind&&found.key===q?found.items.map(r=>command(r.ref,[r.filename||r.name,t("源行 ","Row ")+r.row,rowLabel(r.state,p.lang,p.activity.labels)].join(" · "),"FileSpreadsheet",
                ()=>p.openExcel({job:r.id,row:r.row}),"row"+r.id+r.row)):[]),
            ...p.approvals.map(a=>command(String(a.payload.business_id||a.payload.vendor||a.payload.goal||a.interrupt_id),t("待审批","Pending review"),"Stamp",()=>p.approve(a.interrupt_id),"approval"+a.interrupt_id)),
            ...p.activity.jobs.map(j=>command(fileName(j),j.name+" · "+phaseName(j.state,p.lang)+" · "+j.id.slice(0,8),"FileSpreadsheet",()=>p.openExcel({job:j.id}),"job"+j.id)),
            ...(main?p.apps.map(a=>command(a.name,a.kind==="web"?"Web":"Windows","Monitor",()=>p.open(a.kind,a.id),a.kind+a.id)):[]),
            ...p.recent.map(b=>command(b.target+" · "+b.batch_id.slice(0,12),orderText(p.lang,b.state),"Table2",()=>p.orders({batchId:b.batch_id}),"order"+b.batch_id)),
            ...(p.batch?.rows||[]).map(r=>command(r.raw.business_id||"—",[r.raw.customer_id,t("源行","Row"),r.source_row,orderText(p.lang,r.business_state)].join(" "),"Table2",
                ()=>p.orders({batchId:p.batch.batch_id,sourceRow:r.source_row}),"source"+r.source_row)),
            ...routes.map(([id,title,ic])=>command(title,t("工作区","Workspace"),ic,()=>go(id),"nav"+id)),
            ...create.filter(x=>!routes.some(r=>r[1]===x.label))
        ].filter(x=>!q||[x.label,x.sub,x.key].join(" ").toLowerCase().includes(q)).slice(0,60);
        const list=mode==="new"?create:search;
        const run=entry=>{if(entry){close();entry.action()}};
        const onKey=e=>{
            if(!list.length||e.isComposing||e.nativeEvent?.isComposing)return;
            if(e.key==="Enter"&&e.target.tagName==="INPUT"){e.preventDefault();run(list[selected]||list[0]);return;}
            if(!["ArrowUp","ArrowDown"].includes(e.key))return;
            e.preventDefault();
            const i=(selected+list.length+(e.key==="ArrowUp"?-1:1))%list.length;
            select(i);
            const item=popup.current?.querySelector("#wb-opt-"+i);
            item?.scrollIntoView({block:"nearest"});
            if(e.target.tagName!=="INPUT")item?.focus();
        };
        function recent(title,sub,ic,fn,key){
            return act(title+" · "+sub,()=>{close();fn()},"of-shortcut wb-shortcut",
                h(React.Fragment,null,icon(ic,16),h("span",null,title,h("small",null,sub))),{title:title+" · "+sub,key});
        }
        const recentVisible = (p.activity.jobs.length||p.recent.length)>0;
        const service=modes[scope] ? t(...modes[scope]) : p.local?t("本机工作台","Local workspace"):t("工作区","Workspace");
        const help=()=>{close();p.help()};
        return h("div",{className:"office wb","data-mode":scope},
            h("a",{href:"#office-main",className:"of-skip",onClick:e=>{e.preventDefault();document.getElementById("office-main")?.focus()}},t("跳至正文","Skip to content")),
            h("header",{className:"of-top"},
                h("div",{className:"of-brand"},
                    act(t("切换导航","Toggle navigation"),()=>matchMedia("(max-width:960px)").matches?drawer(!mobile):fold(!collapse),"wb-menu",icon("PanelLeft",19),{"aria-expanded":mobile||(!collapse&&typeof matchMedia!=="undefined"&&!matchMedia("(max-width:960px)").matches)}),
                    h(Brand),h("b",null,"BeeBridge")),
                act(t("搜索","Search"),()=>show("search"),"of-search",
                    h(React.Fragment,null,icon("Search"),h("span",null,t("搜索单号、批次、应用或功能","Search IDs, batches, apps or actions")),h("kbd",null,"Ctrl K")),{disabled:!p.authorized}),
                h("div",{className:"of-icons"},
                    !p.connected&&scope!=="nocode"&&p.authorized&&h("span",{className:"of-offline",role:"status"},icon("WifiOff",15),t("同步中断","Offline")),
                    p.local?h("span",{className:"of-local","data-testid":"local-desktop-badge",title:t("本机免密演示，请勿使用真实资料","Use synthetic data only")},icon("Laptop",16),t("本机模式","Local mode")):
                    act(t("控制台鉴权","Authentication"),p.auth,"wb-auth",icon("LockKeyhole")),
                    act(p.lang==="zh"?"EN":"中文",()=>p.setLang(p.lang==="zh"?"en":"zh")),
                    act(t("使用教程","Tutorials"),help,"wb-help",icon("CircleHelp",19),{title:t("使用教程","Tutorials"),"data-testid":"open-tutorial-btn"}),
                    main&&act(t("打开设置","Open settings"),()=>go("settings"),"",icon("Settings",18),{title:t("打开设置","Open settings")}))),
            h("div",{className:"of-frame"+(collapse?" of-fold":"")+(mobile?" of-mobile":"")},
                mobile&&act(t("关闭导航","Close navigation"),close,"of-mask",""),
                h("nav",{className:"of-nav",ref:rail,"aria-label":t("工作区","Workspace navigation")},
                    (main||orders)&&act(t("新建","New"),()=>show("new"),"of-new",h(React.Fragment,null,icon("Plus",18),t("新建","New"),icon("ChevronDown",16)),{disabled:!p.authorized}),
                    !main&&h("strong",{className:"wb-service"},service),
                    ...routes.filter(r=>!["settings","apps"].includes(r[0])).map(r=>nav(...r)),
                    main&&h("div",{className:"of-navlabel"},t("应用","Apps"),act(t("添加应用","Add App"),()=>{close();p.add("web")},"",icon("Plus",16),{title:t("添加应用","Add App")})),
                    main&&nav("apps",t("应用目录","Applications"),"Blocks"),
                    main&&p.apps.slice(0,6).map(a=>act(a.name,()=>{close();p.open(a.kind,a.id)},"of-shortcut",h(React.Fragment,null,icon(a.kind==="web"?"Globe":"Monitor",16),h("span",null,a.name)),{title:a.name,key:a.kind+a.id})),
                    recentVisible&&h("div",{className:"of-navlabel"},t("最近批次","Recent batches")),
                    ...p.activity.jobs.slice(0,3).map(j=>recent(fileName(j),phaseName(j.state,p.lang),"FileSpreadsheet",()=>p.openExcel({job:j.id}),j.id)),
                    ...p.recent.slice(0,3).map(j=>recent(j.target+" · "+j.batch_id.slice(0,6),orderText(p.lang,j.state),"Table2",()=>p.orders({batchId:j.batch_id}),j.batch_id)),
                    h("div",{className:"of-fill"}),
                    act(t("使用教程","Tutorials"),help,"of-navitem",h(React.Fragment,null,icon("BookOpen"),t("使用教程","Tutorials"))),
                    main&&nav("settings",t("设置","Settings"),"Settings"),
                    h("div",{className:"of-base"},icon(p.dev?"Code2":"Laptop",15),p.dev?t("开发者视图","Developer"):service,h("small",null,p.version))),
                h("main",{id:"office-main",className:"of-main of-"+p.nav,tabIndex:-1},p.children)),
            h("dialog",{className:"of-picker wb-picker",ref:popup,"aria-label":mode==="new"?t("新建","New"):t("搜索","Search"),
                onClose:()=>{display(null);if(opener.current?.isConnected)opener.current.focus()},onKeyDown:onKey,
                onClick:e=>{if(e.target===e.currentTarget)close()}},
                h("div",{className:"wb-command-panel"},
                    h("div",{className:"of-row"},h("strong",null,mode==="new"?t("新建","New"):t("搜索工作区","Search workspace")),
                        act(t("关闭","Close"),close,"",icon("X"))),
                    mode==="search"&&h("input",{type:"search","aria-label":t("关键词","Keyword"),value:query,
                        placeholder:t("输入单号、应用名或功能","Order number, app or action"),onChange:e=>{change(e.target.value);select(0)}}),
                    mode==="search"&&found.failed&&found.key===q&&h("p",{role:"status"},t("桌面单号查询失败，仍可查找已加载的记录。","ID search failed. Showing loaded results.")),
                    ...list.map((entry,i)=>act(entry.label,()=>run(entry),"wb-command"+(i===selected?" wb-chosen":""),
                        h(React.Fragment,null,icon(entry.icon,18),h("span",null,h("b",null,entry.label),h("small",null,entry.sub)),icon("ChevronRight",16)),
                        {key:entry.key,id:"wb-opt-"+i,onFocus:()=>select(i)})),
                    !list.length&&h("p",{role:"status"},canFind&&found.key!==q?t("正在查找…","Searching…"):t("没有匹配项","No matches")))));
    }

    function PreviewDrawing() {
        // An illustration of the mapping, never a substitute for actual batch data.
        return h("svg",{className:"wb-illustration",viewBox:"0 0 310 162",fill:"none","aria-hidden":true},
            h("rect",{x:115,y:13,width:182,height:130,rx:9,fill:"#fff",stroke:"#aebfd9",strokeWidth:1.4}),
            h("path",{d:"M116 36h180M116 57h180M116 81h180M116 104h180M116 126h180M166 36v106M225 36v106",stroke:"#d9e3f1",strokeWidth:1.3}),
            h("path",{d:"M124 15h164q7 0 7 7v13H117V22q0-7 7-7Z",fill:"#dde8f8"}),
            ...[0,1,2].map(i=>h("circle",{key:i,cx:130+i*10,cy:25,r:2.6,fill:i===0?"#e29a19":"#9eafc7"})),
            ...[0,1,2,3].map(i=>h("path",{key:i,d:"M235 "+[47,69,92,115][i]+"h"+[42,30,38,20][i],stroke:"#bdcce1",strokeLinecap:"round",strokeWidth:5})),
            h("rect",{x:166,y:57,width:59,height:24,rx:1,stroke:"#2762bc",strokeWidth:2,fill:"#deecff"}),
            h("path",{d:"M42 31h55l20 20v84H42Z",fill:"#cad9e7",transform:"translate(3 5)"}),
            h("path",{d:"M40 31h57l20 20v84H40Z",fill:"#f8fffc",stroke:"#248069",strokeWidth:1.5}),
            h("path",{d:"M97 31v20h20",fill:"#cdeadc",stroke:"#248069",strokeWidth:1.5}),
            h("path",{d:"M61 69h39v42H61zM61 83h39M61 97h39M80 69v42",stroke:"#68b49d",strokeWidth:1.5}),
            h("rect",{x:20,y:65,width:47,height:47,rx:8,fill:"#138061"}),
            h("path",{d:"M34 77l18 23M52 77l-18 23",stroke:"white",strokeLinecap:"round",strokeWidth:4}),
            h("path",{d:"M106 90h17q10 0 10-10v-1q0-10 10-10h25m-8-8 8 8-8 8",stroke:"#2762bc",strokeLinecap:"round",strokeWidth:3}),
            h("circle",{cx:255,cy:122,r:22,fill:"#ffbe35",stroke:"#f9fbff",strokeWidth:4}),
            h("path",{d:"m246 123 6 5 11-12",stroke:"#39351e",strokeWidth:3,strokeLinecap:"round"}));
    }

    function Home(p){
        const t=tr(p.lang), a=p.activity;
        const [selected,setSelected]=useState("todo");
        const jobs=a.jobs, todo=jobs.filter(needsAction);
        const interrupted=p.reviews.length>0;
        const next=jobs.find(j=>busyStates.has(j.state)||j.state==="WAITING"||j.state==="HANDOFF");
        const start=()=>p.openExcel(next?{job:next.id}:{fresh:true});
        const tasks=p.items.map(item=>{
            const {approval:v,row}=item,rec=v?.payload||{},detail=rec.desktop_excel_row;
            const ref=row?.raw?.business_id||rec.business_id||v?.idempotency_key||v?.interrupt_id;
            const amount=detail?.amount||row?.raw?.amount||(rec.amount_minor!=null?rec.amount_minor/100:rec.amount);
            return {key:item.key,label:ref||t("核对原单","Check record"),icon:v?"Stamp":"ClipboardList",
                subtitle:[detail?"Excel · "+t("源行 ","Row ")+detail.source_row:rec.window_title||rec.vendor||rec.profile_id||p.batch?.target,
                    amount!=null&&amount!==""?displayMoney(amount):"",v?.reason].filter(Boolean).join(" · "),
                action:v?t("去审批","Review"):orderText(p.lang,row.business_state),
                open:()=>v?p.approve(v.interrupt_id):p.orders({batchId:p.batch.batch_id,sourceRow:row.source_row})};
        });
        for (const j of todo)tasks.push({key:j.id,label:fileName(j),icon:"FileSpreadsheet",subtitle:j.name+" · "+phaseName(j.state,p.lang),
            action:j.state==="STOPPED"?t("核对结果","Check results"):t("查看批次","Open batch"),open:()=>p.openExcel({job:j.id})});
        const known=p.read==="ready"&&p.batchRead==="ready"&&a.state==="ready";
        const waiting=(!tasks.length&&jobs.some(j=>j.state==="WAITING"));
        const refresh=()=>{p.retry();void a.refresh()};
        const showAction=(title,description,ic,fn,tone="blue",id)=>act(title,fn,"wb-action",
            h(React.Fragment,null,glyph(ic,tone),h("span",null,h("b",null,title),h("small",null,description)),icon("ChevronRight",16)),{"data-testid":id});
        const sectionTitle=(title,action,fn)=>h("div",{className:"wb-title-line"},h("h2",null,title),fn&&act(action,fn,"wb-link"));
        const startNew=next?t("查看进行中批次","Open current batch"):t("Excel 批量填报","Excel to desktop");
        const readyApps=p.apps.filter(x=>x.kind==="desktop").length;
        const threshold=Number(p.limit).toLocaleString(p.lang==="zh"?"zh-CN":"en-US");
        const listed=selected==="recent"?jobs:jobs.filter(j=>busyStates.has(j.state));
        return h("div",{className:"wb-home","data-testid":"task-home"},
            h("header",{className:"wb-title-line wb-home-title"},
                h("div",null,h("h1",null,t("我的待办","My tasks")),
                    h("p",null,!known?t("正在核对待办与填报记录","Checking pending work and batches"):
                        tasks.length?t("有 "+tasks.length+" 项需要处理","You have "+tasks.length+" items to review"):
                        waiting?t("正在同步审批结果","Synchronizing decisions"):
                        next?t("当前批次处理中，可随时查看进度。","A batch is in progress."):t("当前没有待办，可以开始新任务。","No pending items. Start a new task below."))),
                act(t("刷新待办","Refresh tasks"),refresh,"wb-secondary",
                    h(React.Fragment,null,icon("RefreshCw",15),t("刷新待办","Refresh tasks")))),
            (!known&&![a.state,p.read,p.batchRead].includes("loading")||interrupted)&&
                h("div",{className:"wb-alert",role:"alert"},t("有记录暂时无法核对，请刷新状态后再处理。","Some records could not be confirmed. Refresh before acting."),
                    interrupted&&act(t("查看审批中心","View approvals"),()=>p.approve(),"wb-link")),
            h("div",{className:"wb-home-grid"},
                h("div",{className:"wb-stack"},
                    h("section",{className:"wb-panel wb-queue"},
                        h("div",{className:"wb-job-tabs"},
                            act(t("待处理","To do"),()=>setSelected("todo"),"",[t("待处理","To do"),h("span",{key:"n"},known?tasks.length:"—")],{"aria-pressed":selected==="todo"}),
                            act(t("最近填报","Recent batches"),()=>setSelected("recent"),"",[t("最近填报","Recent batches"),h("span",{key:"n"},a.state==="ready"?jobs.length:"—")],{"aria-pressed":selected==="recent"})),
                        selected==="todo"&&tasks.map(x=>h("div",{key:x.key,className:"wb-job"},glyph(x.icon,"amber"),
                            h("div",null,h("strong",null,x.label),h("small",null,x.subtitle)),act(x.action,x.open,"wb-link"))),
                        listed.map(j=>h("div",{key:j.id,className:"wb-job","data-job":j.id},
                            glyph("FileSpreadsheet","green"),h("div",null,h("strong",null,fileName(j)),
                                h("small",null,j.name+" · "+shortDate(j.created)),h("small",null,
                                    t("共 "+refs(j)+" 行，剩余 "+left(j)+" 行",""+refs(j)+" rows, "+left(j)+" remaining"),
                                    j.counts.RECEIPT?t(" · 回执 "+j.counts.RECEIPT," · Receipts "+j.counts.RECEIPT):"")),
                            act(phaseName(j.state,p.lang),()=>p.openExcel({job:j.id}),"wb-link",h(React.Fragment,null,phaseName(j.state,p.lang),icon("ChevronRight",15))))),
                        selected==="recent"&&a.state==="ready"&&!jobs.length&&h("div",{className:"wb-empty"},icon("History",24),
                            t("尚无已开始的桌面批次。仅预检的表格不会出现在这里。","Only started batches are listed here. No batches yet.")),
                        selected==="todo"&&!tasks.length&&!listed.length&&h("div",{className:"wb-empty"},icon("CheckCircle2",24),
                            h("span",null,known&&!waiting?t("暂无待审批或待接手的单据","No approvals or handoffs waiting"):t("核对批次和审批状态中","Checking batch and approval status")))),
                    h("section",{className:"wb-panel wb-entry"},
                        h("div",null,h("h2",null,t("从 Excel 填入桌面软件","Fill a desktop app from Excel")),
                            h("p",null,readyApps?t("选择目标窗口，匹配表头，再逐行预检和填报。","Choose a target, match columns and check the rows."):
                                t("选择 .xlsx 并接入桌面表单。接入后也可按软件字段下载空白模板。","Choose an .xlsx and connect a form, or connect first to download a matching template.")),
                            act(startNew,start,"wb-primary ts-button",h(React.Fragment,null,icon("FileSpreadsheet",17),startNew),{"data-testid":"home-excel"})),
                        h(PreviewDrawing)),
                    h("section",{className:"wb-panel wb-apps"},
                        sectionTitle(t("已接入应用","Connected apps"),t("应用目录","All apps"),()=>p.go("apps")),
                        p.catalogState==="error"?h("p",{role:"alert"},t("应用目录暂时无法读取","App catalog unavailable")):
                        p.apps.length?p.apps.slice(0,6).map(app=>h("div",{key:app.kind+app.id,className:"wb-job"},
                          glyph(app.kind==="desktop"?"Monitor":"Globe"),h("div",null,h("strong",null,app.name),h("small",null,app.kind==="desktop"?"Windows":"Web")),
                          act(t("进入操作台","Open"),()=>p.open(app.kind,app.id),"wb-link",null,{title:app.name}))):
                        h("p",null,p.catalogState==="ready"?t("还没有接入应用。打开目标软件后，选择「添加桌面软件」。","Open a target program and choose Add desktop app."):t("正在读取…","Loading…")))),
                h("aside",{className:"wb-stack"},
                    h("section",{className:"wb-panel wb-actions"},
                        sectionTitle(t("常用操作","Quick actions")),
                        showAction(t("添加桌面软件","Add desktop app"),t("选择已打开的 Windows 窗口","Select an open Windows form"),"Monitor",()=>p.add("desktop"),"blue","home-connect"),
                        showAction(t("添加网页应用","Add web app"),t("识别地址、字段和提交方式","Scan a form and its submit action"),"Globe",()=>p.add("web"),"blue"),
                        showAction(t("预检 Excel 订单","Preview Excel orders"),t("仅检查四列标准订单，不填报","Check four standard columns only"),"Table2",()=>p.orders({batchId:"",newBatch:true}),"green"),
                        showAction(t("使用教程 · FormLab Pro","Tutorials · FormLab Pro"),t("查看随包练习与操作步骤","Practice with sample forms"),"BookOpen",p.help,"amber")),
                    h("section",{className:"wb-panel wb-prefs"},
                        sectionTitle(t("工作台设置","Workspace settings"),t("查看设置","Settings"),()=>p.settings(3)),
                        act(t("审批门槛","Approval threshold"),()=>p.settings(3),"wb-config-row",
                            h(React.Fragment,null,icon("ShieldCheck"),h("span",null,t("人工审批门槛","Review from")),h("b",null,p.settingsData?"¥"+threshold:"—"))),
                        act(t("模型配置","Models"),()=>p.settings(2),"wb-config-row",h(React.Fragment,null,icon("ScanLine"),
                            h("span",null,t("自动视觉识别","Automatic vision")),h("b",null,!p.settingsData?"—":p.settingsData.model_locked?
                              !p.settingsData.vlm_key_configured?t("未配置密钥","Key missing"):p.settingsData.settings?.desktop_sparse_layout_remote?t("已开启","On"):t("已关闭","Off"):t("查看配置","Configure")))),
                        h("p",null,t("同号自动防重。填报结果不明时，请先查原单。","Duplicate checks are active. Verify uncertain results before proceeding."))))));
    }
    return {Shell,Home};
}
