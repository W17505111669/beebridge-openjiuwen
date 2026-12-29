import * as consoleCatalog from "../flash/console-catalog.js";
import type {
  BatchId,
  OrderBatch,
  OrderCommand,
  OrderFileRef,
  PreviewId,
  AuditBundleItem,
  BrowserMode,
  DesktopAppProfile,
  VisualSelection,
  DesktopControlSpec,
  DesktopWindowInfo,
  DiscoveredDesktopControl,
  DiscoveredDomElement,
  HealthInfo,
  LaunchCdpBrowserResponse,
  OverviewData,
  PendingInterrupt,
  RunHistoryItem,
  SettingsPayload,
  SettingsUpdateRequest,
  TargetSystemProfile,
  TestLlmResponse,
} from "../types";
import {parseBatch, parsePreview, parseRecent, parseTargets} from "./orders.ts";
import {visionClient} from "./windowsVision.ts";
import {parseDiagnostic} from "./desktopDiagnostic.ts";
import type {DesktopReviewRequest, DesktopReviewResponse} from "./desktopReview";
import type {ApiCandidate, DesktopAccess, LiveChoice} from "./desktop";
import {
  canUseCua, emptyCell, lookupControl, mappedLedger, mayRecordButton, maySubmit, proposalFor, reconcile, sameAdapter, validCuaText,
  type Catalog, type Command, type Preview, type Reply, type Session,
} from "./noCode.ts";
import {
  canApprovePilot, parsePilotPreview, parsePilotReport, parsePilotTarget,
  type PilotTarget, type PilotPreview, type PilotValues,
} from "./businessPilot.ts";
import type {Flow, PlanCatalog, PlanPreview, PlanRecord, PlanRun, Validation} from "./planSteps";
import type {Demo,DemoMode,DemoOp} from "./demonstration";
import {mayAct,parseTransferBatch,parseTransferList,parseTransferPreview,transferId,transferPayload,
  type TransferBatch,type TransferCommand,type TransferInput,type TransferPreview} from "./transfer.ts";
import {
  parseHandoff, parseHistory, parsePreview as parseBindingPreview, parseSnapshot,
  type BindingTarget, type BindingValues,
} from "./binding.ts";

type BindingVersion = BindingTarget & {fingerprint: string; version: string};

const orders = "/api/order-batches";
const transfers = "/api/transfers";
const pilot = "/api/business-pilot";
const attemptKey=(target:PilotTarget,p:PilotPreview)=>"beebridge_pilot:"+JSON.stringify([target.tag,p.reference]);

export class ApiError extends Error {
  diagnostic?: ReturnType<typeof parseDiagnostic>;
  en: string;
  status: number;
  errorCode: string;
  constructor(status: number, message: string, errorCode = "", en = "") {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.errorCode = errorCode;
    this.en = en;
  }
}

class BeeBridgeApiClient {
  private apiKey = "";
  private readonly visualOffers = new Map<string,VisualSelection & {
    image:string; expires:number; binding:string; profileId:string
  }>();

  visualSelection(profile:DesktopAppProfile) {
    const grant=this.visualOffers.get(profile.ai_enhancement?.scan_id ?? "");
    return grant && grant.binding===profile.window_binding && grant.profileId===profile.profile_id ? grant : undefined;
  }

  async addVisualField(profile:DesktopAppProfile, region:string, name:string) {
    const grant=this.visualSelection(profile);
    if (!grant || grant.expires<=Date.now() || !grant.regions.includes(region))
      throw new Error("本次选区已过期，请重新识别。");
    return this.request<{profile:DesktopAppProfile;control:DesktopControlSpec;message:string;
      click_dispatched:false;stored:boolean;region:string;action_id:string;status:"FIELD_REGISTERED"}>(
      "/api/desktop/visual-input", {method:"POST",cache:"no-store",body:JSON.stringify({
        ticket:grant.ticket,scan_id:grant.scan_id,region,name,confirm_registration:true,
      })});
  }
  private onUnauthorized?: () => void;

  setApiKey(key: string) {
    if (this.apiKey !== key.trim()) this.visualOffers.clear();
    this.apiKey = key.trim();
  }

  getApiKey(): string {
    return this.apiKey;
  }

  setUnauthorizedHandler(fn: () => void) {
    this.onUnauthorized = fn;
  }

  private async authorized(
    url: string,
    opts: RequestInit = {},
    overrideApiKey?: string
  ): Promise<Response> {
    const headers = new Headers(opts.headers || {});
    if (opts.body && !(opts.body instanceof FormData) && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
    const token = overrideApiKey !== undefined ? overrideApiKey : this.apiKey;
    if (token) {
      headers.set("X-API-Key", token);
    }

    const res = await fetch(url, { ...opts, headers });
    if (res.status === 401 && overrideApiKey === undefined) {
      this.onUnauthorized?.();
    }
    if (!res.ok) {
      let msg = `HTTP ${res.status}`;
      let code = "";
      let en = "";
      let diagnostic;
      try {
        const err = await res.json();
        if (err?.detail && typeof err.detail === "object") {
          if (Object.hasOwn(err.detail,"diagnostic")) {
            diagnostic=parseDiagnostic(err.detail.diagnostic);
            code=diagnostic?.reason ?? "REVIEW_REQUIRED";
          } else {
            msg = err.detail.message || JSON.stringify(err.detail);
            code = err.detail.error_code || "";
            en = err.detail.en || "";
          }
        } else if (typeof err?.detail === "string") {
          msg = err.detail;
        } else if (err?.message) {
          msg = err.message;
          code = err.error_code || "";
        }
      } catch {
        // fallback to status text
      }
      const error=new ApiError(res.status, msg, code, en);
      error.diagnostic=diagnostic;
      throw error;
    }
    return res;
  }

  private async request<T>(url: string, opts: RequestInit = {}, overrideApiKey?: string): Promise<T> {
    const res = await this.authorized(url, opts, overrideApiKey);
    return res.json();
  }

  private noCodeApproval?:{snapshot:string;expiresAt:number};

  readonly windowsVision=visionClient((name,body,signal)=>this.request("/api/windows-vision/"+name,{
    method:"POST",body:JSON.stringify(body),cache:"no-store",redirect:"error",mode:"same-origin",
    signal:AbortSignal.any([AbortSignal.timeout(name==="close" ? 10000 : 180000),...(signal ? [signal] : [])]),
    keepalive:name==="close",
  }));

  private noCodeRequest<T>(path:string,body?:FormData|object,timeout=90000) {
    this.noCodeApproval=undefined;
    return this.request<T>("/api/nocode"+path,{
      cache:"no-store",redirect:"error",mode:"same-origin",signal:AbortSignal.timeout(timeout),
      ...(body?{method:"POST",body:body instanceof FormData ? body : JSON.stringify(body)}:{}),
    });
  }

  noCode() {
    return this.noCodeRequest<Catalog>("");
  }

  async noCodeCommand(state:Session|null,cmd:Command):Promise<Reply> {
    if ("cua" in cmd && (cmd.action!=="record" || cmd.cua!==true))throw Error("Invalid input method");
    if (cmd.action==="open" && cmd.confirmed===true) {
      return this.noCodeRequest("/command",cmd);
    }
    if (cmd.action==="lookup") {
      const button=state && lookupControl(state);
      if (!state || !button || cmd.confirmed!==true || cmd.id!==button.id)throw Error("Unavailable list lookup");
      return this.noCodeRequest("/command",{action:"lookup",rev:state.rev,id:button.id,confirmed:true});
    }
    if (cmd.action==="assist" && state?.rev && state.stage==="teach" &&
        cmd.confirmed===true && (cmd.mode==="ocr" || cmd.mode==="model" || cmd.mode==="locate")) {
      const result=await this.noCodeRequest<Reply>("/command",{
        action:"assist",rev:state.rev,mode:cmd.mode,confirmed:true,
      });
      if (result.state.app!==state.app || result.state.stage!=="teach" || !result.assist)
        throw Error("Unable to inspect the current screen");
      return result;
    }
    if (!state?.rev || !["scan","recheck","reset","record","edit","publish","preview","sheet"].includes(cmd.action))
      throw Error("Missing or invalid session");
    if (cmd.action==="record") {
      const matches=state.controls.filter(c=>c.id===cmd.id);
      const [control]=matches;
      if (state.stage!=="teach" || cmd.confirmed!==true || matches.length!==1 || control.enabled!==true)
        throw Error("Unavailable control");
      if (control.cell!==undefined && (!emptyCell(control) || cmd.blank!==true || cmd.role!=="field"))
        throw Error("Empty grid confirmation required");
      const {id,role,name,value}=cmd;
      if (role==="field" ? control.kind==="button" : !mayRecordButton(state,control,role))
        throw Error("Unavailable teaching action");
      if (cmd.cua===true && (!canUseCua(state,control) || role!=="field" || cmd.blank!==undefined || !validCuaText(name,value)))
        throw Error("Private input unavailable");
      return this.noCodeRequest("/command",{action:"record",rev:state.rev,id,role,name,value,confirmed:true,
        ...(control.cell?{blank:true}:{}),...(cmd.cua===true?{cua:true}:{})});
    }
    if (cmd.action==="publish") {
      if (cmd.confirmed!==true || !mappedLedger(state,cmd))throw Error("Incomplete mapping");
      const proof=proposalFor(state,cmd)?.proof;
      if (cmd.proposal!==undefined && cmd.proposal!==proof)throw Error("Mapping changed");
      const {table,columns,reference}=cmd;
      return this.noCodeRequest("/command",{action:"publish",rev:state.rev,table,columns,reference,
        confirmed:true,...(proof?{proposal:proof}:{})});
    }
    if (cmd.action==="sheet") {
      const form=new FormData();
      form.append("rev",state.rev);
      form.append("file",cmd.file);
      return this.noCodeRequest("/sheet",form);
    }
    const result=await this.noCodeRequest<Reply>("/command",{...cmd,rev:state.rev});
    if (cmd.action==="preview" && result.preview) {
      const {preview,state:current}=result;
      if (current.app!==state.app || current.version!==state.version || !sameAdapter(state,current) ||
          JSON.stringify(current.fields)!==JSON.stringify(state.fields)) throw Error("Target changed");
      result.expiresAt=Date.now()+preview.expires*1000;
      if (maySubmit(current,preview,cmd.rows)) {
        this.noCodeApproval={snapshot:JSON.stringify([current,preview]),expiresAt:result.expiresAt};
      }
    }
    return result;
  }

  async noCodeStop(rev:string) {
    if (typeof rev!=="string" || !rev) throw Error("Missing revision");
    const response=await this.noCodeRequest<{stop_requested:boolean}>("/command",{
      action:"stop",rev,confirmed:true,
    },10000);
    if (response?.stop_requested!==true) throw Error("Stop not confirmed");
  }

  async noCodeExecute(state:Session,preview:Preview,confirmed:boolean):Promise<Reply> {
    const approval=this.noCodeApproval;
    if (confirmed!==true || !approval || approval.expiresAt<=Date.now() ||
        approval.snapshot!==JSON.stringify([state,preview])) throw Error("Preview not approved");
    // Consume the reviewed snapshot before sending, even if the response never arrives.
    const reply=await this.noCodeRequest<Reply>("/command",{
      action:"execute",rev:state.rev,token:preview.token,confirmed:true,
    },600000);
    if (reply.state.app!==state.app || reply.state.version!==state.version || !sameAdapter(state,reply.state) ||
        !Array.isArray(reply.results) ||
        reply.results.length!==preview.rows.length)
      throw Error("Cannot confirm execution");
    return reconcile(reply.state,reply.results,preview);
  }

  private pilotRequest(path:""|"/preview"|"/execute",timeout:number,body?:object) {
    return this.request<unknown>(pilot+path,{
      cache:"no-store",redirect:"error",signal:AbortSignal.timeout(timeout),
      ...(body?{method:"POST",body:JSON.stringify(body)}:{}),
    });
  }

  businessPilot() {
    return this.pilotRequest("",15000).then(parsePilotTarget);
  }

  // Reserve before sending. Even a lost response may represent a committed save.
  private readonly pilotAttempts=new Set<string>();

  pilotAttempted(target:PilotTarget,preview:PilotPreview) {
    const key=attemptKey(target,preview);
    return this.pilotAttempts.has(key) || (typeof window!=="undefined" && window.sessionStorage.getItem(key)!==null);
  }

  async previewPilot(target:PilotTarget,values:PilotValues) {
    if (target.fields.length!==Object.keys(values).length || target.fields.some(f=>typeof values[f.key]!=="string")) {
      throw Error("Invalid pilot input");
    }
    return parsePilotPreview(await this.pilotRequest("/preview",30000,{values}));
  }

  async executePilot(target:PilotTarget,preview:PilotPreview,values:PilotValues,confirmed:boolean) {
    if (confirmed!==true || !canApprovePilot(target,preview,values) || this.pilotAttempted(target,preview)) {
      throw Error("Pilot not approved");
    }
    const key=attemptKey(target,preview);
    this.pilotAttempts.add(key);
    if (typeof window!=="undefined")window.sessionStorage.setItem(key,"1");
    const data=await this.pilotRequest("/execute",180000,{values,token:preview.token,confirmed:true});
    return parsePilotReport(data,preview,target);
  }

  private planRequest<T>(route:string, data?:object, options:Pick<RequestInit,"keepalive"|"signal">={}) {
    return this.request<T>("/api/plans"+route, data ? {
      method:"POST", body:data instanceof FormData ? data : JSON.stringify(data), cache:"no-store", ...options
    } : {cache:"no-store", ...options});
  }
  demoInfo() {
    return this.planRequest<{available:boolean;target:string}>("/demo",undefined,{signal:AbortSignal.timeout(10000)});
  }
  demoStart(mode:DemoMode) {
    return this.planRequest<Demo>("/demo/start",{mode,consent:true},{signal:AbortSignal.timeout(15000)});
  }
  demoStatus(token:string) {
    return this.planRequest<Demo>("/demo/status",{token},{signal:AbortSignal.timeout(10000)});
  }
  demoCommand({token,revision,expected}:Demo,op:DemoOp,index?:number) {
    const extra=op==="arm"?{action:expected}:op==="split"||op==="merge"?{index}:{};
    return this.planRequest<Demo>("/demo/command",{token,op,revision,...extra},{signal:AbortSignal.timeout(15000)});
  }
  demoDiscard(token:string) {
    return this.planRequest<unknown>("/demo/command",{token,op:"discard"},{keepalive:true});
  }
  demoDraft({token,revision}:Demo) {
    return this.planRequest<Validation & {flow:Flow}>("/demo/draft",{
      token,revision,reviewed:true,declare_save:true,wait_s:5
    },{signal:AbortSignal.timeout(15000)});
  }
  planCatalog() { return this.planRequest<PlanCatalog>("/catalog").then(consoleCatalog.planCatalog); }
  plans() { return this.planRequest<{items:PlanRecord[]}>(""); }
  validatePlan(flow:Flow) { return this.planRequest<Validation>("/validate",{flow}); }
  draftPlan(text:string) { return this.planRequest<Validation & {flow:Flow}>("/draft",{text}); }
  savePlan(id:string,base:number,flow:Flow) { return this.planRequest<PlanRecord>("/save",{id,base,flow}); }
  publishPlan(id:string,base:number) { return this.planRequest<PlanRecord>("/publish",{id,base}); }
  previewPlan(id:string,revision:number,values:Record<string,string>) {
    return this.planRequest<PlanPreview>("/preview",{id,revision,values});
  }
  async previewOrderPlan(form:FormData) {
    const preview=await this.planRequest<PlanPreview>("/order-preview",form);
    return preview.order ? {...preview,order:parsePreview(preview.order)} : preview;
  }
  async runPlan(id:string,revision:number,token:string):Promise<PlanRun> {
    const result=await this.planRequest<PlanRun>("/run",{id,revision,token,confirmed:true});
    return result.kind==="orders" ? {...result,batch:parseBatch(result.batch)} : result;
  }

  private transferRequest(path:string, data?:object) {
    return this.request<unknown>(transfers+path,{
      cache:"no-store",signal:AbortSignal.timeout(30000),
      ...(data?{method:"POST",body:data instanceof FormData?data:JSON.stringify(data)}:{}),
    });
  }
  previewTransfer(id:string,revision:number,input:TransferInput) {
    return this.transferRequest(input.source==="excel"?"/excel":"/preview",transferPayload(id,revision,input))
      .then(parseTransferPreview);
  }
  async runTransfer(preview:TransferPreview) {
    const {id,revision,token}=preview;
    const data=await this.transferRequest("/run",{id,revision,token,confirmed:true});
    return parseTransferBatch(data,undefined,preview);
  }
  transfers() {
    return this.transferRequest("").then(parseTransferList);
  }
  async transferBatch(bid:string,previous?:TransferBatch) {
    return parseTransferBatch(await this.transferRequest("/"+transferId(bid)),bid,previous);
  }
  async transferAction(batch:TransferBatch,action:TransferCommand) {
    if(!mayAct(batch,action))throw new Error("Unavailable shipment action");
    const data=await this.transferRequest("/"+transferId(batch.batch_id)+"/"+action,{});
    return parseTransferBatch(data,batch.batch_id,batch);
  }
  async transferFile(batch:TransferBatch) {
    if(!batch.allowed_actions.includes("export"))throw new Error("Unavailable shipment export");
    const res=await this.authorized(transfers+"/"+transferId(batch.batch_id)+"/export",{
      cache:"no-store",signal:AbortSignal.timeout(30000)
    });
    return res.blob();
  }

  orderTargets() {
    return this.request<unknown>(orders + "/targets").then(parseTargets);
  }

  orderBatches() {
    return this.request<unknown>(orders).then(parseRecent);
  }

  orderBatch(id: BatchId) {
    return this.request<unknown>(orders + "/" + id, {cache: "no-store"}).then(parseBatch);
  }

  previewOrders(body: FormData) {
    return this.request<unknown>(orders + "/preview", {method: "POST", body}).then(parsePreview);
  }

  startOrders(preview_id: PreviewId) {
    return this.request<unknown>(orders, {method: "POST", body: JSON.stringify({preview_id})}).then(parseBatch);
  }

  orderAction(batch: OrderBatch, cmd: OrderCommand) {
    const extra = cmd.action === "reconcile" ? {source_row: cmd.source_row} :
      "reason" in cmd ? {reason: cmd.reason.trim()} : {};
    const token = "token" in cmd ? cmd.token.trim() || undefined : undefined;
    return this.request<unknown>(orders + "/" + batch.batch_id + "/" + cmd.action, {
      method: "POST", body: JSON.stringify({revision: batch.revision, ...extra}),
    }, token).then(parseBatch);
  }

  async orderFile(id: BatchId, file: OrderFileRef) {
    const res = await this.authorized(orders + "/" + id + "/files/" + file, {cache: "no-store"});
    return res.blob();
  }

  getHealth() {
    return this.request<HealthInfo>("/api/health");
  }

  verifyAuth(key?: string) {
    return this.request<{ authenticated: boolean }>("/api/auth/verify", {}, key);
  }

  getOverview(profileId?: string, kind = "web") {
    const q = profileId ? `?app_type=${kind}&profile_id=${encodeURIComponent(profileId)}` : "";
    return this.request<OverviewData>(`/api/overview${q}`);
  }

  getWebProfiles() {
    return this.request<{
      active_profile_id: string;
      profiles: TargetSystemProfile[];
      mcp_tools: Array<Record<string, unknown>>;
      templates: Record<string, TargetSystemProfile>;
      registered_server_tools: Array<Record<string, unknown>>;
    }>("/api/profiles").then(consoleCatalog.profiles);
  }

  discoverWebProfile(body: {
    refresh_registered?: boolean;
    url: string;
    purpose?: string;
    profile_id?: string;
    display_name?: string;
    login_url?: string;
    username?: string;
    password?: string;
    list_path?: string;
    capture_screenshot?: boolean;
  }) {
    return this.request<{
      status: string;
      profile: TargetSystemProfile;
      elements: DiscoveredDomElement[];
      elements_count: number;
      screenshot_b64: string;
      mcp_tool_schema: Record<string, unknown>;
    }>("/api/profiles/discover", {
      method: "POST",
      body: JSON.stringify(body),
    });
  }

  importWebProfile(body: {
    profile?: TargetSystemProfile;
    raw_json?: string;
    template_id?: string;
  }) {
    return this.request<{
      status: string;
      profile: TargetSystemProfile;
      mcp_tool_schema: Record<string, unknown>;
      total_tools: number;
    }>("/api/profiles/import", {
      method: "POST",
      body: JSON.stringify(body),
    });
  }

  updateWebProfile(profileId: string, profile: TargetSystemProfile) {
    return this.request<{
      status: string;
      profile: TargetSystemProfile;
      mcp_tool_schema: Record<string, unknown>;
    }>(`/api/profiles/${encodeURIComponent(profileId)}`, {
      method: "PUT",
      body: JSON.stringify(profile),
    });
  }

  deleteWebProfile(profileId: string) {
    return this.request<{ status: string; profile_id: string }>(
      `/api/profiles/${encodeURIComponent(profileId)}`,
      { method: "DELETE" }
    );
  }

  storeWebCredentials(profileId: string, username: string, password: string) {
    return this.request<{
      status: string;
      profile_id: string;
      configured: boolean;
      login_username: string;
      vault_ref: string;
    }>(`/api/profiles/${encodeURIComponent(profileId)}/credentials`, {
      method: "POST",
      body: JSON.stringify({ username, password }),
    });
  }

  private bindingRequest(action: "inspect" | "save" | "preview" | "fill" | "history" | "check", data: object) {
    return this.request<unknown>("/api/desktop/bindings/" + action, {
      method: "POST", body: JSON.stringify(data), cache: "no-store",
    });
  }

  inspectBinding(target: BindingTarget) {
    return this.bindingRequest("inspect", target).then(parseSnapshot);
  }

  saveBinding(body: BindingVersion & {mapping: BindingValues}) {
    return this.bindingRequest("save", body).then(parseSnapshot);
  }

  previewBinding(body: BindingVersion & {values: BindingValues}) {
    return this.bindingRequest("preview", body).then(parseBindingPreview);
  }

  fillBinding(body: BindingVersion & {values: BindingValues; token: string}) {
    return this.bindingRequest("fill", body).then(parseHandoff);
  }

  bindingHistory() {
    return this.bindingRequest("history", {}).then(parseHistory).then(consoleCatalog.visibleRows);
  }

  checkHandoff(action_id: string) {
    return this.bindingRequest("check", {action_id}).then(parseHandoff);
  }

  getDesktopProfiles() {
    return this.request<{
      count: number;
      platform: string;
      desktop_supported: boolean;
      profiles: DesktopAppProfile[];
      mcp_tools: Array<Record<string, unknown>>;
    }>("/api/desktop/profiles").then(consoleCatalog.profiles);
  }

  getDesktopWindows() {
    return this.request<{
      platform: string;
      desktop_supported: boolean;
      count: number;
      windows: DesktopWindowInfo[];
    }>("/api/desktop/windows");
  }

  inspectDesktopApi(profile_id:string,window_binding:string,document:string) {
    return this.request<{candidates:ApiCandidate[]}>("/api/desktop/openapi-preview",{
      method:"POST",body:JSON.stringify({profile_id,window_binding,document}),
      mode:"same-origin",redirect:"error",cache:"no-store",signal:AbortSignal.timeout(12000),
    });
  }

  askDesktop(request: {profile_id:string;window_binding:string;question:string;provided:string[];
              run_id:string;allow_remote:boolean}) {
    return this.request<{source:"LLM"|"rules";answer:string;reason:string;model?:string;verified?:string;
      window:string;status:string}>("/api/desktop/ask", {
      method:"POST", cache:"no-store", redirect:"error", mode:"same-origin",
      body:JSON.stringify(request), signal:AbortSignal.timeout(45000),
    });
  }

  liveDesktopChoices(profile_id: string, window_binding: string) {
    return this.request<{access: DesktopAccess; choices: LiveChoice[]; local_model?:string; remote_model?:string;
      text_status?:string; vision_status?:string}>("/api/desktop/choices", {
      method:"POST", cache:"no-store", redirect:"error", mode:"same-origin",
      body:JSON.stringify({profile_id,window_binding}), signal:AbortSignal.timeout(20000),
    });
  }

  async discoverDesktopApp(body: {
    title_regex: string;
    window_pin?: string;
    profile_id?: string;
    executable_name?: string;
    save_profile?: boolean;
    capture_preview?: boolean;
    enable_ai_enhance?: boolean;
  }) {
    const result=await this.request<{
      visual_selection?: VisualSelection;
      access?: DesktopAccess;
      status: string;
      controls_discovered: number;
      menus_discovered: number;
      discovery_ms: number;
      profile: DesktopAppProfile;
      mcp_tool_schema: Record<string, unknown>;
      controls: DiscoveredDesktopControl[];
      screenshot_b64: string;
      som_screenshot_b64: string;
      som_marks_count: number;
      preview_diagnostic?: unknown;
      image_size?: [number, number];
      dpi_scale?: number;
    }>("/api/desktop/discover", {
      method: "POST",
      body: JSON.stringify(body),
    });
    const grant=result.visual_selection;
    const profile=result.profile;
    for (const [id,old] of this.visualOffers) {
      if (old.expires<=Date.now() || old.profileId===profile.profile_id) this.visualOffers.delete(id);
    }
    if (grant && grant.scan_id===profile.ai_enhancement?.scan_id && profile.window_binding) {
      this.visualOffers.set(grant.scan_id,{...grant,image:result.screenshot_b64,
        expires:Date.now()+grant.expires_in*1000,binding:profile.window_binding,profileId:profile.profile_id});
      while (this.visualOffers.size>4) this.visualOffers.delete(this.visualOffers.keys().next().value!);
    }
    return result;
  }

  captureDesktopSnapshot(titleRegex: string, profileId = "desktop-preview") {
    return this.request<{
      status: string;
      hwnd: number;
      window_title: string;
      controls_count: number;
      menus_count: number;
      som_marks_count: number;
      screenshot_b64: string;
      som_screenshot_b64: string;
      controls: DiscoveredDesktopControl[];
      menu_commands: Record<string, number>;
      image_size?: [number, number];
      dpi_scale?: number;
    }>("/api/desktop/snapshot", {
      method: "POST",
      body: JSON.stringify({ title_regex: titleRegex, profile_id: profileId }),
    });
  }

  saveDesktopProfile(profile: DesktopAppProfile) {
    return this.request<{
      status: string;
      profile: DesktopAppProfile;
      mcp_tool_schema: Record<string, unknown>;
    }>("/api/desktop/profiles/save", {
      method: "POST",
      body: JSON.stringify({ profile }),
    });
  }

  deleteDesktopProfile(profileId: string) {
    return this.request<{ status: string; profile_id: string }>(
      `/api/desktop/profiles/${encodeURIComponent(profileId)}`,
      { method: "DELETE" }
    );
  }

  reviewDesktop(body: DesktopReviewRequest, signal: AbortSignal) {
    return this.request<DesktopReviewResponse>("/api/desktop/review", {
      method:"POST", body:JSON.stringify(body), mode:"same-origin", cache:"no-store", redirect:"error",
      signal:AbortSignal.any([signal, AbortSignal.timeout(30000)]),
    });
  }

  runDesktopWorkflow(body: ReturnType<typeof import("./desktop").workflowRequest>) {
    return this.request<Record<string, unknown>>("/api/desktop/workflow", {
      method: "POST",
      body: JSON.stringify(body),
    });
  }

  newDesktopForm(profile_id: string, title_regex: string) {
    return this.request<{status:string; message:string}>("/api/desktop/new-form", {
      method:"POST", body:JSON.stringify({profile_id, title_regex}),
      mode:"same-origin", cache:"no-store", redirect:"error",
    });
  }

  autoRunDesktopApp(body: {
    approval_request?: string;
    use_team?: boolean;
    allow_remote_team?: boolean;
    assist_layout?: boolean;
    title_regex: string;
    profile_id?: string;
    goal: string;
    params: Record<string, unknown>;
    approved?: boolean;
    auto_save?: boolean;
    dismiss_save_notice?: boolean;
    save_with_receipt?: boolean;
    dry_run_dialog_cancel?: boolean;
    save_profile?: boolean;
  }) {
    return this.request<Record<string, unknown>>("/api/desktop/auto-run", {
      method: "POST",
      body: JSON.stringify(body),
    });
  }

  triggerWebMcp(body: {
    profile_id: string;
    idempotency_key?: string;
    vendor?: string;
    amount?: number;
    tax_id?: string;
    sync_treasury?: boolean;
    payload?: Record<string, unknown>;
  }) {
    return this.request<Record<string, unknown>>("/api/mcp/trigger", {
      method: "POST",
      body: JSON.stringify(body),
    });
  }

  getRuns(profileId = "", limit = 30, history: "latest" | "events" = "latest", kind = "") {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (kind) qs.set("app_type", kind);
    if (history === "events") qs.set("history", history);
    if (profileId) qs.set("profile_id", profileId);
    return this.request<{ profile_id: string; count: number; items: RunHistoryItem[] }>(
      `/api/runs?${qs.toString()}`
    ).then(consoleCatalog.records);
  }

  getCurrentSkill(profileId: string) {
    return this.request<{
      profile_id: string;
      skill: { skill_id: string; version: string; target_url: string; steps: Array<Record<string, unknown>> };
      skill_md: string;
    }>(`/api/skills/current?profile_id=${encodeURIComponent(profileId)}`);
  }

  getApprovals() {
    return this.request<{ items: PendingInterrupt[]; checkpointer_available: boolean; review_required?:import("./inbox").Review[] }>(
      "/api/approvals"
    ).then(consoleCatalog.records);
  }

  resumeApproval(
    interruptId: string,
    body: { decision: "APPROVE" | "REJECT"; approver_id?: string; comment?: string; auto_execute?: boolean },
    approverApiKey?: string
  ) {
    return this.request<Record<string, unknown>>(
      `/api/approvals/${encodeURIComponent(interruptId)}/resume`,
      {
        method: "POST",
        body: JSON.stringify({
          approver_id: "ops_duty_lead",
          auto_execute: true,
          ...body,
        }),
      },
      approverApiKey ? approverApiKey : undefined
    );
  }

  getAuditBundles(limit = 40) {
    return this.request<{
      audit_chain_valid: boolean;
      total: number;
      items: AuditBundleItem[];
    }>(`/api/audit/bundles?limit=${limit}`).then(consoleCatalog.records);
  }

  getBenchmarks() {
    return this.request<Record<string, unknown>>("/api/benchmarks");
  }

  getEcosystemTelemetry() {
    return this.request<Record<string, unknown>>("/api/ecosystem/telemetry").then(consoleCatalog.ecosystem);
  }

  setChaosFaults(faults: string[]) {
    return this.request<{ active_faults: string[] }>("/api/chaos/set", {
      method: "POST",
      body: JSON.stringify({ faults }),
    });
  }

  resetChaos() {
    return this.request<{ active_faults: string[] }>("/api/chaos/reset", {
      method: "POST",
    });
  }

  getSettings() {
    return this.request<SettingsPayload>("/api/settings");
  }

  updateSettings(body: SettingsUpdateRequest) {
    return this.request<SettingsPayload>("/api/settings", {
      method: "PUT",
      body: JSON.stringify(body),
    });
  }

  testLlmConnection(body: {
    target: "llm" | "vlm";
    base_url?: string;
    api_key?: string;
    model_name?: string;
  }) {
    return this.request<TestLlmResponse>("/api/settings/test-llm", {
      method: "POST",
      body: JSON.stringify(body),
    });
  }

  launchCdpBrowser(body?: { channel?: string; open_url?: string }) {
    return this.request<LaunchCdpBrowserResponse>("/api/settings/launch-cdp-browser", {
      method: "POST",
      body: JSON.stringify(body || {}),
    });
  }

  stageUploadFiles(files: File[]) {
    const form = new FormData();
    for (const f of files) {
      form.append("files", f, f.name);
    }
    return this.request<{ ok: boolean; paths: string[]; filenames: string[] }>(
      "/api/files/stage",
      { method: "POST", body: form }
    );
  }

  openResidentBrowser(body?: { open_url?: string; channel?: string }) {
    return this.request<{
      ok: boolean;
      browser_mode: BrowserMode;
      message: string;
      current_url?: string;
    }>("/api/settings/open-resident-browser", {
      method: "POST",
      body: JSON.stringify(body || {}),
    });
  }

  async getDiagnostics() {
    const [report, web, desktop] = await Promise.all([
      this.request<Record<string, unknown>>("/api/settings/diagnostics"),
      this.getWebProfiles(), this.getDesktopProfiles()
    ]);
    return {
      ...report, profiles_count: web.profiles.length + desktop.profiles.length,
      web_profiles_count: web.profiles.length, desktop_profiles_count: desktop.profiles.length,
      recent_run_statuses: consoleCatalog.visibleRows(report.recent_run_statuses),
    };
  }
}

export const api = new BeeBridgeApiClient();
