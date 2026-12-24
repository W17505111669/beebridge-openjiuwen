import type {
  BatchId,
  OrderBatch,
  OrderCommand,
  OrderFileRef,
  PreviewId,
  AuditBundleItem,
  BrowserMode,
  DesktopAppProfile,
  DesktopWindowInfo,
  DiscoveredDesktopControl,
  DiscoveredDomElement,
  HealthInfo,
  LaunchCdpBrowserResponse,
  LedgerData,
  OverviewData,
  PendingInterrupt,
  RunHistoryItem,
  SettingsPayload,
  SettingsUpdateRequest,
  TargetSystemProfile,
  TestLlmResponse,
  TutorialStatusResponse,
} from "../types";
import {parseBatch, parsePreview, parseRecent, parseTargets} from "./orders";

const orders = "/api/order-batches";

export class ApiError extends Error {
  status: number;
  errorCode: string;
  constructor(status: number, message: string, errorCode = "") {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.errorCode = errorCode;
  }
}

class BeeBridgeApiClient {
  private apiKey = "";
  private onUnauthorized?: () => void;

  setApiKey(key: string) {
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
      try {
        const err = await res.json();
        if (err?.detail && typeof err.detail === "object") {
          msg = err.detail.message || JSON.stringify(err.detail);
          code = err.detail.error_code || "";
        } else if (typeof err?.detail === "string") {
          msg = err.detail;
        } else if (err?.message) {
          msg = err.message;
          code = err.error_code || "";
        }
      } catch {
        // fallback to status text
      }
      throw new ApiError(res.status, msg, code);
    }
    return res;
  }

  private async request<T>(url: string, opts: RequestInit = {}, overrideApiKey?: string): Promise<T> {
    const res = await this.authorized(url, opts, overrideApiKey);
    return res.json();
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
    }>("/api/profiles");
  }

  discoverWebProfile(body: {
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

  getDesktopProfiles() {
    return this.request<{
      count: number;
      platform: string;
      desktop_supported: boolean;
      profiles: DesktopAppProfile[];
      mcp_tools: Array<Record<string, unknown>>;
    }>("/api/desktop/profiles");
  }

  getDesktopWindows() {
    return this.request<{
      platform: string;
      desktop_supported: boolean;
      count: number;
      windows: DesktopWindowInfo[];
    }>("/api/desktop/windows");
  }

  discoverDesktopApp(body: {
    title_regex: string;
    profile_id?: string;
    executable_name?: string;
    save_profile?: boolean;
    capture_preview?: boolean;
  }) {
    return this.request<{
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
      image_size?: [number, number];
      dpi_scale?: number;
    }>("/api/desktop/discover", {
      method: "POST",
      body: JSON.stringify(body),
    });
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

  runDesktopWorkflow(body: ReturnType<typeof import("./desktop").workflowRequest>) {
    return this.request<Record<string, unknown>>("/api/desktop/workflow", {
      method: "POST",
      body: JSON.stringify(body),
    });
  }

  autoRunDesktopApp(body: {
    title_regex: string;
    profile_id?: string;
    goal: string;
    params: Record<string, unknown>;
    approved?: boolean;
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
    );
  }

  getLiveLedger(profileId: string) {
    return this.request<LedgerData>(
      `/api/ledger/live?profile_id=${encodeURIComponent(profileId)}`
    );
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
    );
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
    }>(`/api/audit/bundles?limit=${limit}`);
  }

  getBenchmarks() {
    return this.request<Record<string, unknown>>("/api/benchmarks");
  }

  getEcosystemTelemetry() {
    return this.request<Record<string, unknown>>("/api/ecosystem/telemetry");
  }

  getTutorialStatus() {
    return this.request<TutorialStatusResponse>("/api/tutorial/status");
  }

  startLocalSandbox() {
    return this.request<{
      status: string;
      available?: boolean;
      url?: string;
      message?: string;
      [key: string]: unknown;
    }>("/api/tutorial/start-local-sandbox", {
      method: "POST",
    });
  }

  runTutorialScenario(scenarioId: "A" | "B" | "C", profileId: string) {
    return this.request<Record<string, unknown>>(
      `/api/scenarios/${scenarioId}?profile_id=${encodeURIComponent(profileId)}`,
      { method: "POST" }
    );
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

  resetDemoEnvironment() {
    return this.request<Record<string, unknown>>("/api/demo/reset", {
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

  getDiagnostics() {
    return this.request<Record<string, unknown>>("/api/settings/diagnostics");
  }
}

export const api = new BeeBridgeApiClient();
