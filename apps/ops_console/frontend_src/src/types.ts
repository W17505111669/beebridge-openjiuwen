export type Lang = "zh" | "en";

export type NavSection = "excel" | "orders" | "plans" | "inbox" | "apps" | "workspace" | "approvals" | "insights" | "settings";

export type AppKind = "web" | "desktop";

export type BrowserMode = "resident" | "visible_persistent" | "cdp" | "headless";

export interface VisualRegion {
  id: string;
  kind?: string;
  role?: string;
  state?: string;
  bounds: [number,number,number,number];
}

export interface VisualSelection {
  ticket:string;
  scan_id:string;
  regions:string[];
  expires_in:number;
}

export interface AiEnhancementMeta {
  vlm_status?: string;
  vlm_requested?: boolean;
  threshold?: number;
  regions?: number;
  scan_id?: string;
  region_details?: VisualRegion[];
  enhanced: boolean;
  mode?: string;
  model_name?: string;
  latency_ms?: number;
  renamed_count?: number;
  pruned_count?: number;
  suggestions?: string[];
  summary?: string;
}

export interface FormFieldSpec {
  key: string;
  label: string;
  selector: string;
  field_type:
    | "text"
    | "number"
    | "select"
    | "textarea"
    | "date"
    | "checkbox"
    | "radio"
    | "email"
    | "url"
    | "color"
    | "range"
    | "file"
    | "password"
    | "tel"
    | "search"
    | "time"
    | "datetime-local"
    | "month"
    | "week";
  required: boolean;
  default_value: string;
  aliases: string[];
  options?: string[];
  multiple?: boolean;
  accept?: string;
}

export interface TargetSystemProfile {
  profile_id: string;
  display_name: string;
  base_url: string;
  entry_path: string;
  write_endpoint_paths: string[];
  native_post_defaults?: Record<string, string>;
  list_path: string;
  form_selector: string;
  submit_button_selector: string;
  login_path: string;
  login_username: string;
  login_user_selector: string;
  login_password_selector: string;
  login_submit_selector: string;
  detail_url_pattern: string;
  void_button_selector: string;
  receipt_selector: string;
  rejection_selector?: string;
  amount_field_key?: string | null;
  field_selectors: Record<string, string>;
  custom_fields: FormFieldSpec[];
  healthcheck_path: string;
  reconcile_mode: "ui_table" | "receipt_text" | "none";
  requires_auth: boolean;
  credential_ref: string;
  is_builtin_demo: boolean;
  credential_configured?: boolean;
  idempotency_field_aliases?: string[];
  entity_field_aliases?: string[];
  amount_field_aliases?: string[];
  secondary_field_aliases?: string[];
  list_table_id?: string;
  list_columns?: string[];
  skipped_fields?: Array<{ label: string; selector: string; reason: string }>;
  ai_enhancement?: AiEnhancementMeta;
}

export interface DesktopControlSpec {
  options?: string[];
  field_key: string;
  control_type:
    | "Edit"
    | "Button"
    | "CheckBox"
    | "RadioButton"
    | "ComboBox"
    | "CanvasRegion"
    | "MenuItem"
    | "Text";
  automation_id: string;
  control_name: string;
  class_name: string;
  rel_bbox?: [number, number, number, number] | null;
  action: "set_text" | "click" | "click_canvas" | "read_text";
  high_risk: boolean;
  multiline?: boolean;
}

export interface DesktopAppProfile {
  active_page?: string;
  profile_id: string;
  display_name: string;
  window_title_regex: string;
  window_binding?: string;
  executable_name: string;
  controls: DesktopControlSpec[];
  menu_commands: Record<string, number>;
  submit_control_key: string;
  status_control_key: string;
  high_risk_actions: string[];
  high_risk_threshold_field: string;
  high_risk_threshold_value: number;
  require_approval_for_high_risk: boolean;
  notes: string;
  disabled_controls_skipped?: number;
  ai_enhancement?: AiEnhancementMeta;
}

export interface DesktopWindowInfo {
  window_pin?: string;
  hwnd: number;
  title: string;
  class_name: string;
  pid: number;
  process_name: string;
  rect: [number, number, number, number];
  suggested_regex: string;
}

export interface DiscoveredDomElement {
  tag: string;
  type: string;
  id: string;
  name: string;
  role: string;
  aria_label: string;
  placeholder: string;
  label_text: string;
  text: string;
  css_selector: string;
  xpath: string;
}

export interface DiscoveredDesktopControl {
  control_id: string;
  class_name: string;
  text: string;
  paired_label: string;
  rel_bbox: number[];
  visible: boolean;
}

export interface PendingInterrupt {
  requires_batch_recovery?: boolean;
  interrupt_id: string;
  run_id: string;
  idempotency_key: string;
  tool_name: string;
  reason: string;
  risk_level: string;
  status: string;
  created_at?: string;
  expires_at?: string;
  payload: Record<string, unknown>;
}

export type BatchId = string & { readonly __brand: "BatchId" };
export type PreviewId = string & { readonly __brand: "PreviewId" };
export type OrderFileRef = string & { readonly __brand: "OrderFileRef" };
export type OrderMapping = Record<"business_id" | "customer_id" | "order_date" | "amount", string>;
export type OrderCommand =
  | {action: "pause" | "resume" | "cancel" | "export"}
  | {action: "resume"; reason: string; token: string}
  | {action: "reconcile"; source_row: number};
export type OrderBatch = ReturnType<typeof import("./lib/orders").parseBatch>;
export type OrderSummary = ReturnType<typeof import("./lib/orders").parseSummary>;
export type OrderPreview = ReturnType<typeof import("./lib/orders").parsePreview>;

export interface FieldReadbackItem {
  key: string;
  selector: string;
  action: string;
  expected: string;
  actual: string;
  matched: boolean;
}

export interface RoleBudget {
  used: number;
  limit: number;
  recovery: number;
  recovery_limit: number;
}

export interface StepTimelineItem {
  budget?: RoleBudget;
  roles?: Record<string, RoleBudget>;
  decision_data?: {
    problem?: string;
    evidence?: string[];
    proposed_action?: string;
    next_agent?: string | null;
    requires_approval?: boolean | null;
    requested_tools?: string[];
    provided_refs?: string[];
    memory_queried?: boolean;
    memory_ref?: string | null;
    memory_use?: string;
  };
  model?: string;
  role?: string;
  tokens?: number | null;
  step_id?: number;
  step?: string;
  intent?: string;
  action?: string;
  selector?: string;
  status?: string;
  detail?: string;
  latency_ms?: number;
  ms?: number;
}

export interface DesktopStepResult {
  review_action_id?: string;
  field_observations?: ReturnType<typeof import("./lib/binding").fieldObservations>;
  status: string;
  run_id?: string;
  message?: string;
  goal?: string;
  business_id?: string | null;
  active_page?: string;
  next_window?: string;
  window_title?: string;
  save_verified?: boolean;
}

export interface AuditEvidence {
  business_state?: string;
  evidence_level?: string;
  twin_state?: string;
  audit_status?: string;
  audit_blocked?: boolean;
  evidence_v2?: {
    coordinate_verified?: boolean;
    business_state?: string;
    evidence_level?: string;
    evidence_refs?: {
      compensation?: {
        original_run_id: string;
        targets: { target: string; source: string; rowid: string; status: string; read_at: string }[];
      };
    };
  };
}

export interface RunHistoryItem extends AuditEvidence {
  review_action_id?: string;
  review_unread?: string[];
  reviewResult?: import("./lib/desktopReview").ReviewResult;
  dry_run_dialog_cancel?: boolean;
  save_attempted?: boolean;
  field_observations?: DesktopStepResult["field_observations"];
  active_page?: string;
  next_window?: string;
  workflow_steps?: DesktopStepResult[];
  business_id?: string | null;
  save_verified?: boolean;
  readback_verified?: Record<string, boolean>;
  suggestions?: string[];
  root_run_id?: string;
  decision?: string;
  write_http?: number | null;
  reconcile_checks?: { rejected?: boolean };
  run_id: string;
  profile_id: string;
  app_type: AppKind;
  idempotency_key: string;
  vendor?: string;
  amount?: number;
  tax_id?: string;
  goal?: string;
  window_title?: string;
  status: string;
  summary?: string;
  healed?: boolean;
  latency_ms?: number;
  token_used?: number;
  audit_sha256?: string;
  interrupt_id?: string;
  created_at?: string;
  fields_updated?: Record<string, string>;
  menu_command_executed?: string;
  button_clicked?: string;
  field_readbacks?: FieldReadbackItem[];
  step_timeline?: StepTimelineItem[];
}

export interface AuditBundleItem extends Pick<AuditEvidence, "evidence_v2"> {
  business_id?: string | null;
  run_id: string;
  idempotency_key: string;
  tool_name: string;
  tier_used: string;
  twin_verified: boolean;
  reconciliation_rate: number | null;
  outcome?: string | null;
  dom_diff?: string[];
  approver_signature: string;
  prev_bundle_sha256: string;
  bundle_sha256: string;
  created_at: string;
}

export interface OverviewData {
  team_name?: string;
  active_profile_id?: string;
  profiles_count?: number;
  active_faults: string[];
  pending_approvals: PendingInterrupt[];
  audit_chain_valid: boolean;
  audit_bundles_count: number;
  live_erp_count: number;
  live_treasury_count: number;
  mariadb_available: boolean;
  checkpointer_available?: boolean;
  expense_portal_count: number;
  expense_portal_available: boolean;
  active_roles: Record<string, string>;
  cumulative_prompt_tokens: number;
  cumulative_completion_tokens: number;
  last_twin_verification?: Record<string, unknown>;
  latest_prod_screenshot_b64?: string;
  latest_twin_som_screenshot_b64?: string;
}

export interface LedgerData {
  profile_id: string;
  mode?: "dual_mariadb" | "expense_sqlite" | "run_history";
  available: boolean;
  rows?: Array<Record<string, unknown>>;
  erp_rows?: Array<Record<string, unknown>>;
  treasury_rows?: Array<Record<string, unknown>>;
  error?: string;
}

export interface FeedItem {
  id: string;
  ts: string;
  role: string;
  event_type: string;
  message: string;
  hash?: string;
}

export type ConsoleScope = "main" | "binding" | "orders" | "order-plans" | "transfer" | "teaching" | "nocode";
export interface HealthInfo {
  console_scope?: ConsoleScope;
  plans_enabled?: boolean;
  desktop_batches_enabled?: boolean;
  status: string;
  auth_required: boolean;
  public_demo_mode: boolean;
  demo_rate_limit_per_min: number;
  local_desktop_mode?: boolean;
  browser_mode?: string;
}

export interface TutorialStatusResponse {
  expense_portal: { available: boolean; url: string; auto_startable: boolean };
  dolibarr: { available: boolean; url: string; requires_docker: boolean };
}

export interface ModelPreset {
  id?: string;
  label: string;
  llm_base_url: string;
  llm_model_name: string;
  vlm_base_url: string;
  vlm_model_name: string;
  notes?: string;
  requires_api_key?: boolean;
}

export interface InstalledBrowserInfo {
  channel: string;
  name: string;
  path?: string;
  executable_path?: string;
  available?: boolean;
  installed?: boolean;
  recommended?: boolean;
}

export interface CdpStatusInfo {
  connected: boolean;
  browser: string;
  pages_count: number;
  cdp_url?: string;
  error?: string;
}

export interface UserRuntimeSettings {
  desktop_sparse_layout_remote?: boolean;
  browser_mode: BrowserMode;
  browser_channel: "auto" | "msedge" | "chrome" | "chromium" | string;
  cdp_url: string;
  llm_provider: string;
  llm_base_url: string;
  llm_model_name: string;
  vlm_base_url: string;
  vlm_model_name: string;
  high_amount_threshold: number;
  developer_mode: boolean;
}

export interface SettingsPayload {
  model_locked?: boolean;
  settings: UserRuntimeSettings;
  presets: Record<string, ModelPreset>;
  llm_key_configured: boolean;
  llm_key_masked: string;
  vlm_key_configured: boolean;
  vlm_key_masked: string;
  installed_browsers: InstalledBrowserInfo[];
  cdp_status: CdpStatusInfo;
  local_desktop_mode: boolean;
  env_synced?: boolean;
  resident_browser_status?: {
    open: boolean;
    pages_count?: number;
    channel?: string;
    current_url?: string;
  };
}

export interface SettingsUpdateRequest extends Partial<UserRuntimeSettings> {
  llm_api_key?: string;
  vlm_api_key?: string;
}

export interface TestLlmResponse {
  missingKey?: boolean;
  ok: boolean;
  target: string;
  latency_ms: number;
  status_code: number;
  message: string;
}

export interface LaunchCdpBrowserResponse {
  ok: boolean;
  cdp_url: string;
  browser: string;
  message: string;
}
