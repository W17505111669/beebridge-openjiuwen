// Registered single-window applications only. Workbooks never supply executable actions.
const base = "/api/desktop-batches";
const activeStates = ["RUNNING", "PAUSING", "CANCELLING", "WAITING"];
const phases = {
    PREVIEW: ["预检结果", "Preview"], RUNNING: ["填报中", "Running"], PAUSING: ["正在暂停", "Pausing"],
    PAUSED: ["已暂停", "Paused"], WAITING: ["等待审批", "Waiting for approval"],
    HANDOFF: ["等待人工处理", "Manual handoff"], CANCELLING: ["正在取消", "Cancelling"],
    CANCELLED: ["已取消", "Cancelled"], COMPLETED: ["队列已结束", "Finished"], STOPPED: ["已停止，请核对", "Stopped for review"]
};
const english = {READY:"Ready", HIGH:"Needs approval", INVALID:"Invalid", EXCLUDED:"Excluded", DUPLICATE:"Duplicate",
    CONFLICT:"Conflict", REUSED:"Already handled", RUNNING:"In progress", PENDING:"Pending", REJECTED:"Rejected",
    SAVED:"Verified in ledger", RECEIPT:"Receipt only", FILLED:"Filled only", BLOCKED:"Blocked", UNCERTAIN:"Unverified",
    CANCELLED:"Cancelled", HELD:"Check prior record"};
export const phaseName = (code,lang) => phases[code]?.[lang==="zh"?0:1] || code;
// Keep exact cents and any extra precision shown in the original record.
export function displayMoney(amount) {
    const [whole,fraction] = String(amount).split(".");
    if (!/^-?\d+(\.\d+)?$/.test(String(amount))) return String(amount);
    return "¥"+whole.replace(/\B(?=(\d{3})+(?!\d))/g,",")+"."+(fraction||"").padEnd(2,"0");
}
export const rowLabel = (code,lang,labels={}) => (lang==="zh" ? labels[code] : english[code]) || code;
const normal = label => label.toLowerCase().replace(/[\s_：:()（）*＊-]/g,"");
const amountName = /金额|本次付款|总价|应付款|amount|^total$/i;
const docName = /(?:单号|单据编号|业务编号|合同编号|订单编号|order_?no|business_?id|reference)$/i;
function suggest(target, columns) {
    const matched = {}, used = new Set();
    const pick = (f, rx) => {
        const options = columns.filter(c => !used.has(c) && rx(c));
        if (options.length === 1) { matched[f.key] = options[0]; used.add(options[0]); }
    };
    for (const f of target.fields) pick(f, c => normal(f.key) === normal(c));
    for (const f of target.fields) {
        if (matched[f.key]) continue;
        if (f.document) pick(f, c => docName.test(c) && c !== "运单号");
        else if (f.money && target.fields.filter(x => x.money).length === 1) pick(f, c => amountName.test(c));
    }
    const id = target.fields.find(f => f.document);
    const money = target.fields.find(f => f.money && matched[f.key]);
    return {
        fields: matched,
        reference: id ? matched[id.key] || "" : columns.find(c => docName.test(c) && c !== "运单号") || "",
        amount: money ? matched[money.key] : columns.find(c => amountName.test(c)) || ""
    };
}
function validationMessage(error, lang) {
    return error?.message || (lang === "zh" ? "读取失败，请刷新后核对原批次。" : "Refresh and check the original batch.");
}
async function download(api, endpoint, filename) {
    const response = await api.authorized(base + endpoint, { cache:"no-store" });
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.download = filename; link.href = url; document.body.append(link); link.click(); link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 30000);
}

export function createDesktopExcel(React, api, icons) {
    const {createElement:h, useEffect, useRef, useState} = React;
    const icon = (component, size=16) => h(component, {size, "aria-hidden":true});
    const button = (text, action, options={}) => h("button",{type:"button",onClick:action,...options},text);
    const label = (text,input) => h("label",{className:"dx-label"},h("span",null,text),input);
    const option = (v,title=v) => h("option",{key:v,value:v},title);
    const select = (value, change, items, opts={}) => h("select",{value,onChange:e=>change(e.target.value),...opts},items);
    const request = (path,body) => api.request(base+path,{cache:"no-store",...(body ? {
        method:"POST",body:body instanceof FormData ? body : JSON.stringify(body)
    }:{})});

    return function DesktopExcel({lang, preferred, connect, approve, entry={}, draft, connected, updateActivity, refreshApprovals}) {
        const t = (zh,en) => lang==="zh" ? zh : en;
        const phase = state => phases[state]?.[lang==="zh" ? 0 : 1] ?? state;
        const initial=useRef(entry.job || entry.fresh ? null : draft?.current);
        const prior=initial.current;
        const [config,setConfig] = useState(null);
        const [pid,setPid] = useState(preferred || "");
        const [mode,setMode] = useState("fill");
        const [data,setData] = useState(prior?.data || null);
        const [file,setFile] = useState(prior?.file || null);
        const [worksheet,setWorksheet] = useState(prior?.worksheet || "");
        const [head,setHead] = useState(prior?.head ?? "1");
        const [hidden,setHidden] = useState(prior?.hidden || false);
        const [mapping,setMapping] = useState(prior?.mapping || {fields:{},reference:"",amount:""});
        const [batch,setBatch] = useState(null);
        const [filter,setFilter] = useState("");
        const [query,setQuery] = useState("");
        const [busy,setBusy] = useState(false);
        const [error,setError] = useState("");
        const [confirm,setConfirm] = useState(false);
        const [cancel,setCancel] = useState(false);
        const [page,setPage] = useState(0);
        const [detail,setDetail]=useState(null);
        const [drag,setDrag]=useState(false);
        const [headerDirty,setHeaderDirty]=useState(prior?.headerDirty ?? false);
        const container=useRef(null), rowPanel=useRef(null), lastConnected=useRef(connected);
        const updating=useRef(false);
        const seq = useRef(0);
        const target = config?.items.find(x => x.profile===pid);
        const recentKey = "bb.desktop.batch";
        const active = activeStates.includes(batch?.state);
        const stateLabel = key => lang==="zh" ? config?.labels[key] || key : english[key] || key;

        function show(next,sourceRow) {
            setBatch(next);
            setConfirm(false);setCancel(false);setQuery("");setFilter("");
            const index=sourceRow?next?.rows.findIndex(r=>r.row===sourceRow):-1;
            setPage(index>=0?Math.floor(index/40):0);
            setDetail(index>=0?sourceRow:null);
            if (next && next.state!=="PREVIEW") sessionStorage.setItem(recentKey,next.id);
            requestAnimationFrame(()=>container.current?.scrollTo(0,0));
        }
        // Keep the local File only while this tab is open, never in local/session storage.
        useEffect(()=>{
            if (!draft || !config || busy) return;
            if (!batch || batch.state==="PREVIEW")
                draft.current=file ? {pid,mode,file,data,head,headerDirty,worksheet,hidden,mapping,version:target?.version} : null;
        },[config,busy,batch,pid,mode,file,data,head,headerDirty,worksheet,hidden,mapping]);
        useEffect(()=>{
            if(detail!=null&&!rowPanel.current?.open)rowPanel.current?.showModal();
        },[detail]);
        useEffect(()=>{
            if(!connected || lastConnected.current===connected)return;
            lastConnected.current=connected;
            void task(async()=>{
                const cfg=await request("/targets");
                setConfig(cfg);
                const added=cfg.items.find(a=>a.profile===connected.profile);
                if(!added)throw Error(t("应用已登记，但未发现可批量填写的字段。请核对窗口和控件。","The app was registered but no supported input fields were found."));
                choose(added);
            });
        },[connected]);
        async function task(action) {
            const id=++seq.current;
            setBusy(true);setError("");
            try {await action();}
            catch(err){if(seq.current===id)setError(validationMessage(err,lang));}
            finally {if(seq.current===id)setBusy(false);}
        }
        function choose(app) {
            setPid(app?.profile || "");
            setMode(app?.receipt ? "receipt" : "fill");
            if (app && data) setMapping(suggest(app,data.headers));
        }
        async function load() {
            const cfg=await request("/targets");
            setConfig(cfg);
            const target=cfg.items.find(a=>a.profile===(prior?.pid || preferred)) || cfg.items[0];
            if(target && prior?.pid===target.profile && prior.version===target.version){
                setPid(target.profile);setMode(prior.mode);
            } else choose(target);
            const ongoing=cfg.recent.find(x=>activeStates.includes(x.state) || x.state==="HANDOFF");
            const last=entry.job || ongoing?.id || (!entry.fresh && !prior?.file &&
                (cfg.recent.find(x=>x.id===sessionStorage.getItem(recentKey))?.id || cfg.recent.find(x=>x.state==="PAUSED")?.id));
            if(last)show(await request("/jobs/"+last),entry.row);
        }
        useEffect(()=>{void task(load);return ()=>{seq.current++;};},[]);
        useEffect(()=>{
            if(!batch||batch.state==="PREVIEW")return;
            updateActivity?.();
            if(batch.state==="WAITING" || batch.rows.some(r=>r.interrupt))refreshApprovals?.();
        },[batch?.id,batch?.state]);
        useEffect(()=>{
            if (!active || busy) return;
            let done=false, timer;
            const poll=async()=>{
                try {
                    const fresh=await request("/jobs/"+batch.id);
                    if(done)return;
                    setBatch(old=>old?.id===fresh.id && fresh.revision>old.revision ? fresh : old);
                    setError("");
                } catch(e){if(!done)setError(validationMessage(e,lang));}
                if(!done)timer=window.setTimeout(poll,1200);
            };
            timer=window.setTimeout(poll,850);
            return ()=>{done=true;window.clearTimeout(timer);};
        },[batch?.id,batch?.state,busy]);

        const submitForm = (f, sheet, row) => {
            const form=new FormData();
            form.set("file",f);form.set("worksheet",sheet);form.set("header_row",row);
            return form;
        };
        function clearWorkbook() {
            if(draft)draft.current=null;
            setFile(null);setData(null);setWorksheet("");setHead("1");
            setHeaderDirty(false);setHidden(false);
            setMapping({fields:{},reference:"",amount:""});
        }
        function inspect(f, sheet, row) {
            if(!f||busy)return;
            if(!/\.xlsx$/i.test(f.name) || !f.size || f.size>10485760){
                clearWorkbook();
                setError(t("请选择一个不超过 10 MiB 的有效 .xlsx 文件。","Choose a nonempty .xlsx file up to 10 MiB."));
                return;
            }
            // Navigating away before the new inspection completes must not revive old columns.
            if(draft)draft.current=null;
            setData(null);setWorksheet(sheet);setHead(row);setFile(f);
            setHeaderDirty(false);
            if(f!==file)setHidden(false);
            void task(async()=>{
                const info=await request("/inspect",submitForm(f,sheet,row));
                setData(info);setWorksheet(info.worksheet);
                if(target)setMapping(suggest(target,info.headers));
                if(info.warning)setError(info.warning);
            });
        }
        function mapColumn(field, col) {
            const fields={...mapping.fields};
            const next={...mapping,fields};
            if(col)fields[field.key]=col;else delete fields[field.key];
            if(field.document)next.reference=col;
            if(field.money && (!next.amount || next.amount===mapping.fields[field.key]))next.amount=col;
            setMapping(next);
        }
        function preview() {
            void task(async()=>{
                const form=submitForm(file,worksheet,head);
                form.set("profile_id",pid);form.set("include_hidden",String(hidden));
                form.set("mapping",JSON.stringify({...mapping,mode,filename:file.name,hash:data.hash,version:target.version}));
                show(await request("/preview",form));
            });
        }
        function command(action) {
            if(busy||updating.current)return;
            updating.current=true;
            void task(async()=>{
                try{
                    const result=await request("/jobs/"+batch.id+"/"+action,{revision:batch.revision,confirmed:confirm});
                    show(result);
                    if(action==="start"){
                        if(draft)draft.current=null;
                        setConfig(old=>({...old,recent:[{id:result.id,filename:result.filename,state:result.state,name:result.name},...old.recent]}));
                    }
                }finally{updating.current=false;setConfirm(false)}
            });
        }
        function newJob() {
            sessionStorage.removeItem(recentKey);show(null);setError("");clearWorkbook();
            void task(async()=>{
                const cfg=await request("/targets");setConfig(cfg);
                setData(null);choose(cfg.items.find(a=>a.profile===pid) || cfg.items[0]);
            });
        }

        function sourceView() {
            const columns=data?.headers || [];
            const ready=data && !headerDirty && columns.length>0;
            const doc=target?.fields.find(f=>f.document);
            const mapped=Object.values(mapping.fields);
            const duplicate=new Set(mapped).size!==mapped.length;
            const why=!mapped.length?t("至少选择一个表格列与桌面字段对应。","Map at least one column."):
                duplicate?t("同一列不能重复填入不同字段。请调整标记的映射。","Each column can be used only once."):
                !mapping.reference?t("请选择业务单号列，用于重复检查。","Choose the business ID column."):
                mapping.reference===mapping.amount?t("金额和单号须使用不同的列。","Choose different columns for the amount and ID."):"";
            const pick=(value,action,placeholder,props={})=>select(value,action,
                [option("",placeholder),...columns.map(s=>option(s))],props);
            return h(React.Fragment,null,
                h("div",{className:"dx-layout"},
                  h("section",{className:"dx-box"},
                    h("h2",null,icon(icons.Monitor),t("选择桌面应用","Desktop app")),
                    label(t("目标应用","Target app"),select(pid,id=>choose(config.items.find(x=>x.profile===id)),
                        config.items.length ? config.items.map(x=>option(x.profile,x.name)) : [option("",t("未接入可填写的应用","No writable app"))],
                        {disabled:busy||!config.items.length,"data-testid":"excel-target"})),
                    target && h("p",{className:"dx-muted"},target.program," · ",target.fields.length,t(" 个可填字段"," fields")),
                    h("div",{className:"dx-actions"},
                        button(t("接入桌面软件","Connect desktop app"),connect,{disabled:busy}),
                        target && button(t("下载空白模板","Download template"),()=>task(()=>download(api,"/template/"+encodeURIComponent(pid),"BeeBridge-"+pid+".xlsx")),{disabled:busy})),
                    !target && h("p",{className:"dx-notice"},t("先打开目标软件并进入空白表单，再选择窗口完成识别和登记。返回这里即可填报。","Open a blank form, scan its window, save the app and return here."))),
                  h("section",{className:"dx-box"},
                    h("h2",null,icon(icons.FileSpreadsheet),t("导入工作簿","Workbook")),
                    h("label",{className:"dx-file"+(drag?" dx-drag":""),onDragOver:e=>{e.preventDefault();setDrag(true)},
                        onDragLeave:()=>setDrag(false),onDrop:e=>{e.preventDefault();setDrag(false);
                            if(busy||!e.dataTransfer.files.length)return;
                            if(e.dataTransfer.files.length!==1){
                                clearWorkbook();
                                setError(t("每次请选择一个工作簿。","Choose one workbook at a time."));
                            }
                            else inspect(e.dataTransfer.files[0],"","1");
                        }},icon(icons.FileSpreadsheet,23),
                        h("span",null,file?.name||t("点击选择或拖放 .xlsx 文件","Choose or drop an .xlsx file"),
                            h("small",null,file?t("重新选择","Replace file"):t("仅在本机读取，最大 10 MiB","Read locally · max 10 MiB"))),
                        h("input",{type:"file",accept:".xlsx","aria-label":t("Excel 工作簿","Workbook"),disabled:busy,
                            onChange:e=>{inspect(e.target.files?.[0],"","1");e.target.value="";}})),
                    h("div",{className:"dx-source"},
                        label(t("工作表","Sheet"),select(worksheet,s=>inspect(file,s,head),
                            (data?.worksheets || [worksheet]).map(s=>option(s,s||"—")),{"aria-label":t("工作表","Sheet"),disabled:busy||!data})),
                        label(t("标题行","Header row"),h("input",{type:"number",min:1,max:1000,value:head,disabled:busy,"aria-label":t("标题行","Header row"),
                            onChange:e=>{setHead(e.target.value);setHeaderDirty(true);}})),
                        button(t("读取列名","Read headers"),()=>inspect(file,worksheet,head),{disabled:busy||!file||!head})),
                    headerDirty&&file&&h("p",{role:"status"},t("标题行已修改，请点「读取列名」重新匹配。","Header changed. Read headers again to refresh the mapping.")),
                    h("label",{className:"dx-check"},h("input",{type:"checkbox",checked:hidden,disabled:busy,onChange:e=>setHidden(e.target.checked)}),
                        t("纳入隐藏行和隐藏列","Include hidden rows and columns")))),
                target && ready ? h("section",{className:"dx-box"},
                    h("div",{className:"dx-line"},
                        h("h2",null,icon(icons.ListChecks),t("核对字段映射","Review field mapping")),
                        button(t("重新匹配","Match again"),()=>setMapping(suggest(target,columns)),{disabled:busy})),
                    h("p",{className:"dx-muted"},t("每行填一张单据。为桌面字段选择对应的 Excel 列。单号建议使用文本，金额字段会自动检查。","One record per row. Match each desktop field to a column. Use text for IDs. Amounts are checked automatically.")),
                    h("div",{className:"dx-map"},
                        h("div",{className:"dx-map-head"},h("span",null,t("Excel 来源列","Source column")),h("span"),h("span",null,t("目标窗口字段","Destination field")),h("span",null,t("用途","Role"))),
                        target.fields.map(f=>{
                            const value=mapping.fields[f.key]||"";
                            const repeated=value && mapped.filter(v=>v===value).length>1;
                            return h("label",{key:f.key,className:"dx-pair"+(repeated?" dx-conflict":"")},
                                pick(value,v=>mapColumn(f,v),t("不填此字段","Skip this field"),{"aria-label":f.key,"data-field":f.key,"aria-invalid":!!repeated}),
                                icon(icons.ArrowRight),h("b",null,f.key),
                                h("span",null,repeated?t("列已重复","Duplicate"):f.document?t("业务单号","ID"):f.money?t("金额","Amount"):f.kind==="ComboBox"?t("下拉选择","Choice"):t("普通字段","Field")));
                        })),
                    h("div",{className:"dx-grid dx-policy"},
                        label(t("业务单号列 · 同号防重","Business ID · required"),
                            pick(mapping.reference,v=>setMapping({...mapping,reference:v}),t("请选择业务单号","Select ID"),
                            {disabled:!!doc,title:doc?t("跟随目标单号字段的映射","Follows mapped ID"):"","data-testid":"excel-ref"})),
                        label(t("金额列 · 达到门槛先审批","Amount · approval limit"),
                            pick(mapping.amount,v=>setMapping({...mapping,amount:v}),t("无单独金额列","No amount column"),{"data-testid":"excel-amount"})),
                        label(t("每行处理方式","Row action"),select(mode,setMode,[
                            target.receipt && option("receipt",t("点击「"+target.receipt+"」并核对回执","Save and verify receipt")),
                            option("ledger",t("自动保存并独立核账","Save and check ledger")),
                            option("fill",t("仅填写，逐行人工接手","Fill only, hand off each row"))
                        ],{"data-testid":"excel-mode"}))),
                    h("p",{className:"dx-notice"},mode==="receipt"
                        ? t("适用于保存后可继续录入下一张单的表单。每行只点击一次保存，取得软件回执后继续。回执不能替代独立核账。","For forms ready for another entry after saving. Each save requires a receipt. Verify the ledger separately.")
                        : mode==="ledger" ? t("需有可独立读取的完整台账和空白表单，无法核实时停止。","Requires a blank editor and an independent register. Stops if unavailable.")
                        : t("不会点击保存。每行填完后暂停，请在目标软件处理并准备下一张空白表单。","Does not click Save. Prepare the next blank form after each row.")),
                    h("div",{className:"dx-line dx-sticky"},
                        why?h("span",{role:"alert"},why):h("span",{className:"dx-muted"},t("已映射 "+mapped.length+" / "+target.fields.length+" 个字段　·　预检不写入目标","Mapped fields: "+mapped.length+" / "+target.fields.length+" · Read-only preview")),
                        button(t("预检填报","Preview batch"),preview,{className:"dx-primary",disabled:busy||!!why,"data-testid":"excel-preview"}))) :
                    h("p",{className:"dx-muted"},t("单张工作表最多 1,000 行、50 列，文件最大 10 MiB。只读原表，公式不执行。","Up to 1,000 rows, 50 columns and 10 MiB. The source is never modified."))
            );
        }

        function evidence(row) {
            if(!row)return null;
            const line=(a,b)=>h("div",{key:a},h("dt",null,a),h("dd",null,b||"—"));
            const close=()=>{rowPanel.current?.close();setDetail(null);};
            return h("dialog",{ref:rowPanel,className:"dx-detail",onClose:()=>setDetail(null),
                "aria-label":t("填报行详情","Row evidence"),onClick:e=>{if(e.target===e.currentTarget)close()}},
                h("section",null,
                    h("div",{className:"dx-line"},h("h2",null,t("源行 ","Source row ")+row.row+" · "+(row.ref||"—")),
                        button(t("关闭","Close"),close)),
                    h("div",{className:"dx-progress"},h("b",null,stateLabel(row.state))," ",row.note),
                    h("dl",null,line(t("工作簿","Workbook"),batch.filename),line(t("工作表","Worksheet"),batch.worksheet),
                        line(t("目标应用","Target"),batch.name),line(t("业务单号列","Reference column"),batch.reference),
                        row.amount&&line(t("审批金额","Amount"),displayMoney(row.amount)),
                        row.first&&line(t("重复首行","First occurrence"),row.first)),
                    h("div",{className:"dx-breakdown"},h("b",null,t("Excel 来源列","Source column")),h("b",null,t("目标字段","Form field")),h("b",null,t("填报值","Input")),
                        ...Object.entries(batch.mapping).flatMap(([key,col])=>[h("span",{key:"c"+key},col),h("span",{key:"k"+key},key),
                            h("span",{key:"v"+key},String(row.params[key]??"—"))])),
                    !row.params||!Object.keys(row.params).length?h("p",{className:"dx-muted"},t("未生成可写入的字段值，请核对原表。","No executable values. Check the workbook.")):null,
                    h("dl",null,line(t("批次编号","Batch ID"),batch.id),
                        row.interrupt&&line(t("审批编号","Approval ID"),row.interrupt),
                        row.run&&line(t("运行编号","Run ID"),row.run),
                        row.audit&&line(t("审计摘要","Audit digest"),row.audit)),
                    row.state==="PENDING"&&button(t("去审批中心","Open approvals"),()=>approve(row.interrupt,batch.id),{className:"dx-primary"})));
        }

        function results() {
            const {state,rows,counts,id}=batch;
            const preview=state==="PREVIEW", runnable=(counts.READY||0)+(counts.HIGH||0);
            const pending=rows.find(r=>r.state==="PENDING");
            const current=rows.find(r=>r.state==="RUNNING");
            const stopped=rows.find(r=>["BLOCKED","UNCERTAIN"].includes(r.state));
            const keys=Object.keys(batch.mapping).filter(k=>batch.mapping[k]!==batch.reference);
            const extraAmount=rows.some(r=>r.amount) && !Object.values(batch.mapping).includes(batch.amount_column);
            const matched=rows.filter(r=>(!filter||filter===r.state)&&(!query||
                [r.ref,r.row,...Object.values(r.params)].join(" ").toLowerCase().includes(query.toLowerCase())));
            const shownPage=Math.min(page,Math.max(0,Math.ceil(matched.length/40)-1));
            const offset=shownPage*40;
            const queued=runnable+(counts.RUNNING||0)+(counts.PENDING||0);
            const handled=(counts.SAVED||0)+(counts.RECEIPT||0)+(counts.FILLED||0);
            const visibleFilter=Boolean(filter||query.trim());
            const chooseFilter=value=>{setFilter(value);setPage(0);setConfirm(false)};
            const filteredText=visibleFilter?t("当前显示 "+matched.length+" 行，筛选只改变视图。","Showing "+matched.length+" rows. Filters change the view only."):"";
            const nextAction=({PREVIEW:"start",PAUSED:"resume",HANDOFF:"next"})[state];
            const modeText=batch.mode==="receipt" ? t("每行点击「"+batch.receipt+"」并核对回执","Save and check receipt")
                :batch.mode==="ledger"?t("自动保存并独立核账","Save and verify ledger"):t("每行仅填写，不点击保存","Fill only, without saving");
            const ref=rows.find(r=>r.state==="HIGH"||r.state==="READY");
            return h(React.Fragment,null,
                h("section",{className:"dx-box"},
                  h("div",{className:"dx-line"},
                    h("div",null,h("h2",null,batch.name),
                      h("p",{className:"dx-muted"},batch.filename && batch.filename+" · ",batch.worksheet," · ",rows.length,t(" 行"," rows")," · ",modeText),
                      h("p",{className:"dx-muted"},t("目标窗口 ","Target "),batch.window[2]," · PID ",batch.window[0])),
                    h("div",{className:"dx-actions"},
                        preview && button(t("修改映射","Edit mapping"),()=>show(null),{disabled:busy||!file}),
                        !preview && button(t("刷新","Refresh"),()=>task(async()=>show(await request("/jobs/"+id))),{disabled:busy}),
                        button(preview?t("导出预检","Export preview"):t("导出结果","Export"),()=>task(()=>download(api,"/jobs/"+id+"/export","BeeBridge-"+id.slice(0,10)+".xlsx")),{disabled:busy}))),
                  !preview&&h("div",{className:"dx-meter"},
                    h("div",{className:"dx-line"},h("b",null,t("已填报 "+handled+" 行","Filled "+handled+" rows")),
                        h("span",null,t("未填报 "+(rows.length-queued-handled)+" 行 · 剩余 "+queued+" 行 · 共 "+rows.length+" 行",
                            (rows.length-queued-handled)+" other · "+queued+" remaining · "+rows.length+" total"))),
                    h("progress",{value:rows.length-queued,max:Math.max(1,rows.length),"aria-label":t("队列进度（含跳过行）","Queue progress including skipped rows")})),
                  h("div",{className:"dx-summary"},
                    button(t("全部","All")+" "+rows.length,()=>{chooseFilter("");setQuery("")},{"aria-pressed":!filter}),
                    ...Object.entries(counts).map(([k,n])=>button(stateLabel(k)+" "+n,()=>chooseFilter(filter===k?"":k),{key:k,"aria-pressed":filter===k,"data-status":k}))),
                  h("div",{className:"dx-progress",role:"status"},
                    h("b",null,phase(state)),current && " · "+t("源行 ","Row ")+current.row+" · "+current.ref,
                    pending && " · "+t("源行 ","Row ")+pending.row+" · "+pending.ref+" · "+pending.note,
                    stopped && " · "+t("源行 ","Row ")+stopped.row+" · "+stopped.note,
                    state==="COMPLETED" && t("　实际写入请以逐行证据为准，异常和跳过行不计入成功。"," Check each outcome. Skipped and invalid rows are not successes."),
                    state==="HANDOFF" && t("　请先在目标窗口核对并处理上一单，准备好下一张空白表单。"," Review the last record and prepare a blank form."),
                    preview && (runnable ? t("　尚未写入。可处理 "+runnable+" 行，按原表顺序执行。"," No writes yet. "+runnable+" eligible rows in source order.") : t("　没有可执行行，请核对下表。"," No eligible rows."))),
                  pending && h("div",{className:"dx-line dx-pending"},
                    h("span",null,t("批准会继续执行该行。处理后返回「Excel 批量填报」继续。","Approval runs this row. Return to Excel to continue.")),
                    button(t("去审批中心","Open approvals"),()=>approve(pending.interrupt,id),{className:"dx-primary"})),
                  nextAction && runnable>0 && h("div",{className:"dx-launch"},
                    h("label",{className:"dx-check"},h("input",{type:"checkbox",checked:confirm,"data-testid":"excel-confirm",disabled:busy,onChange:e=>setConfirm(e.target.checked)}),
                        h("span",null,filteredText,t("我已核对目标和全部 "+runnable+" 行待处理数据。","I checked the target and all "+runnable+" eligible rows. ")," ",
                        modeText," · ",t("下一单 ","Next "),ref?.ref)),
                    button(preview?t("开始批量填报","Start batch"):t("继续填报","Continue"),()=>command(nextAction),
                        {"data-testid":"excel-start",className:"dx-primary",disabled:!confirm||busy||!!error})),
                  h("div",{className:"dx-actions"},
                    state==="RUNNING" && button(t("暂停","Pause"),()=>command("pause"),{disabled:busy}),
                    ["RUNNING","PAUSED","PAUSING","HANDOFF","STOPPED"].includes(state)&&runnable>0&&(!cancel
                        ?button(t("取消剩余行","Cancel remaining"),()=>setCancel(true),{disabled:busy})
                        :h(React.Fragment,null,h("span",null,t("当前行可能已开始，取消只影响未派发行。","The current row may finish.")),
                          button(t("确认取消","Confirm cancel"),()=>command("cancel"),{disabled:busy}),
                          button(t("返回","Back"),()=>setCancel(false)))))),
                h("section",{className:"dx-box dx-tablebox"},
                    h("div",{className:"dx-line"},h("h2",null,t("逐行明细","Row details")),
                        h("input",{type:"search",value:query,placeholder:t("查找单号或字段","Find ID or value"),"aria-label":t("查找单号或字段","Find ID or value"),
                            onChange:e=>{setQuery(e.target.value);setPage(0);setConfirm(false);}})),
                    h("div",{className:"dx-scroll",tabIndex:0},h("table",null,
                        h("thead",null,h("tr",null,...[t("源行","Row"),t("业务单号","Business ID"),t("状态","Status"),...(extraAmount?[t("审批金额","Amount")]:[]),...keys,t("处理说明","Details")].map((k,i)=>h("th",{key:i},k)))),
                        h("tbody",null,matched.slice(offset,offset+40).map(r=>h("tr",{key:r.row,"data-row":r.row},
                          h("td",null,r.row),h("th",{scope:"row"},button(r.ref||t("查看详情","Details"),()=>setDetail(r.row),
                            {className:"dx-rowlink",title:t("查看原行和审计证据","View source and evidence"),"aria-label":t("查看源行 ","Open row ")+r.row+" · "+(r.ref||"—")})),
                          h("td",null,h("span",{className:"dx-badge","data-status":r.state},stateLabel(r.state))),
                          extraAmount && h("td",null,r.amount?displayMoney(r.amount):"—"),
                          ...keys.map(k=>h("td",{key:k},String(r.params[k]??"—"))),
                          h("td",{className:"dx-comment"},r.note||"—",r.interrupt&&h("small",null,r.interrupt))))))),
                    h("div",{className:"dx-line dx-pager"},
                        h("span",null,matched.length?t("显示 ","Showing ")+(offset+1)+"–"+Math.min(matched.length,offset+40)+" / "+matched.length:t("无匹配行","No matches")),
                        h("div",{className:"dx-actions"},
                          button(t("上一页","Previous"),()=>setPage(shownPage-1),{disabled:shownPage===0}),
                          button(t("下一页","Next"),()=>setPage(shownPage+1),{disabled:offset+40>=matched.length})))),
                evidence(rows.find(r=>r.row===detail)));
        }

        return h("div",{ref:container,className:"dx-page","data-testid":"desktop-excel"},
            h("header",{className:"dx-line"},
                h("div",null,h("h1",null,icon(icons.FileSpreadsheet,22),t("Excel 批量填报","Excel to desktop")),
                    h("p",{className:"dx-muted"},t("直接填入已登记的本机软件。同号防重，","Fill registered desktop apps. Duplicate protection. "),
                        config && t("达到 "+Number(config.threshold).toLocaleString("zh-CN")+" 元须审批。","Approval from ¥"+config.threshold+"."))),
                h("div",{className:"dx-actions"},
                    config && select(batch?.state!=="PREVIEW" && batch ? batch.id:"",value=>value&&task(async()=>show(await request("/jobs/"+value))),
                        [h("option",{key:"",value:"",disabled:true},t("最近批次","Recent batches")),...config.recent.map(j=>option(j.id,(j.filename||j.name)+" · "+phase(batch?.id===j.id?batch.state:j.state)+" · "+j.id.slice(0,6)))],
                        {"aria-label":t("最近填报批次","Recent desktop batches"),disabled:busy||!config.recent.length||active}),
                    batch && button(t("新建填报","New batch"),newJob,{disabled:busy||active||batch.state==="HANDOFF"}))),
            error && h("div",{className:"dx-error",role:"alert"},error," ",(batch||file||!config)&&button(t("重新读取","Refresh"),()=>batch?task(async()=>show(await request("/jobs/"+batch.id))):file?inspect(file,worksheet,head):task(load),{disabled:busy})),
            !config ? h("p",null,t("正在读取应用…","Loading applications…")):batch?results():sourceView());
    };
}
