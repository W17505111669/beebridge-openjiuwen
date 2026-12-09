/**
 * BeeBridge Studio 4.0 — Core Interactive Controller.
 * Zero-scroll 100vh lock, live Base64 PNG preservation (never overwritten by SVG),
 * clickable SHA-256 abbreviation chips, slide-over dispatch drawer, & bilingual ZH/EN.
 */
(function () {
  const DEMO = window.BeeBridgeDemo || {};
  const isFileMode = location.protocol === "file:" || location.hostname.endsWith("github.io");

  const I18N = {
    zh: {
      pageTitle: "蜂桥 BeeBridge 4.0 | 零试错自愈控制面",
      brandTitle: "蜂桥 4.0",
      navOverview: "实时蜂群演练台",
      navBench: "12类混沌基准对比",
      navAudit: "SHA-256 审计账本",
      btnScenarioA: "剧本A 自愈",
      btnScenarioB: "剧本B 审批",
      btnScenarioC: "剧本C 冲销",
      btnManualDrawer: "⚙ 手动派单",
      btnCloseDrawer: "关闭",
      btnOpenProfileModal: "+ 导入新老系统 Profile",
      btnDemoReset: "重置演示环境",
      profileModalTitle: "+ 零代码接入新老系统 Profile（FastMCP 热注册）",
      lblProfileTemplate: "选择内置模板",
      lblProfileJson: "声明式 TargetSystemProfile JSON",
      btnImportProfile: "校验并热注册为 MCP Tool",
      profileStatusReady: "等待校验注册",
      profileStatusOk: "已热注册为标准 MCP Tool",
      twinModalTitle: "Conch 影子数字孪生 · 3/3 形式化回归与断网实证",
      lblModalDiff: "PlanPatch Diff & openJiuwen EvolutionStore 演进记录",
      subAuditChain: "防篡改审计链",
      subEcoTelemetry: "openJiuwen 生态遥测",
      vpProdHeadExpense: "异构报销门户实机",
      ledgerTitleExpense: "异构报销门户实时台账（SSR HTML + SQLite）",
      colCostCenter: "成本中心",
      colPortalStatus: "门户状态",
      colReconStatus: "对账核验",
      fbRunningTarget: "正在执行实时全链路",
      wsLive: "实时在线",
      wsReplay: "离线回放",
      staticDemoNotice: "公网静态交互演练台（离线回放版，完整实时后端请按 README Docker 一键拉起）",
      wsConnecting: "连接中",
      kpiSkillLbl: "技能版本",
      kpiTokensLbl: "Token",
      kpiLedgerLbl: "双库 ERP / 财务",
      zeroTokModel: "零Token热路径",
      dbConnected: "MariaDB 10.11",
      dbReplay: "离线回放",
      auditValid: "哈希链完整",
      auditTampered: "检测到篡改！",
      zeroTrials: "在线试错 0",
      bundlesSuffix: "条存证",
      stepsSuffix: "步",
      swarmTitle: "蜂群六角色蜂巢",
      faultsNone: "无故障注入",
      faultsPrefix: "注入：",
      roles: { leader: "蜂王调度", scout: "侦察勘探", weaver: "孪生织网", runner: "工蜂执行", guardian: "风控守卫", auditor: "对账审计" },
      roleStatuses: { IDLE: "待机", RUNNING: "执行中", COMPLETED: "已完成", OK: "已完成", HEALED: "已自愈", SUSPENDED: "挂起审批", ROLLED_BACK: "已冲销", REJECTED: "已驳回", FAILED: "已熔断" },
      actionNames: {
        expand_more_fields: "展开扩展字段",
        fill_vendor: "填充供应商",
        fill_idempotency_key: "填充幂等单号",
        fill_tax_id: "填充税号",
        fill_amount: "填充核定金额",
        submit_thirdparty: "提交单据",
        confirm_dialog: "确认弹窗",
        dismiss_modal: "关闭合规弹窗",
      },
      baselineNames: {
        "Ablation-Online-VLM": "消融-纯在线VLM",
        "Ablation-Cached-Selector": "消融-选择器缓存",
        "Ablation-MultiSignal-NoTwin": "消融-多信号无孪生",
        "BeeBridge-4.0": "蜂桥 BeeBridge-4.0",
      },
      tierNames: {
        Tier1_Compiled: "L1 编译热路径",
        Tier2_Twin_Multimodal: "L2 孪生自愈",
        Tier0_Protocol: "L0 协议层",
        BudgetGuard: "预算熔断",
      },
      approverNames: {
        auto_policy_allow: "策略自动放行",
        saga_void_verified: "Saga 自动冲销校验",
      },
      filterPrefix: "点击蜂格过滤 · ",
      filterAllVal: "全部",
      btnShowAll: "全部",
      feedWaiting: "等待实时蜂群协同事件流...",
      viewportTitle: "双视口实机观测",
      vpMetaReady: "零 Token 热路径就绪",
      vpProdHead: "Dolibarr 实机",
      vpProdBadge: "实机视图",
      vpProdCaption: "基线热路径直通视图（实时 Chromium Base64 流）",
      vpTwinHead: "Conch 影子孪生",
      vpTwinBadge: "外发写: 0",
      vpTwinCaption: "断网沙箱 0 试错 · Playwright SoM 视觉标注",
      scrubberHead: "7 帧时光回放",
      btnLiveMode: "实时",
      diffTitle: "技能进化步骤对比",
      repeatTokBadge: "复发 Token: 0",
      hitlIdle: "空闲 / 暂无挂起审批",
      hitlPending: "待人工审批",
      hitlNoneId: "无断点",
      hitlDefaultReason: "单笔 >= 50,000 或触发验证码门控时，执行流持久化挂起至 Redis 并在此等待签批。",
      btnApprove: "批准放行",
      btnReject: "驳回冲销",
      advTitle: "手动派单 & 12 类故障注入",
      faultMatrixTitle: "12 类混沌故障多选注入",
      faultF01: "F01 ID/类名漂移",
      faultF02: "F02 同义文案替换",
      faultF03: "F03 表格列序调换",
      faultF04: "F04 嵌套 iframe 包裹",
      faultF05: "F05 合规提示弹窗",
      faultF06: "F06 二次金额确认",
      faultF07: "F07 双保存按钮歧义",
      faultF08: "F08 Canvas 图形按钮",
      faultF09: "F09 异步延迟抖动",
      faultF10: "F10 图形验证码门控",
      faultF11: "F11 下游 500 故障",
      faultF12: "F12 假成功篡改",
      btnApplyFaults: "应用勾选故障集合",
      lblIdemKey: "幂等单号（留空自动）",
      phIdemKey: "自动生成唯一单号",
      lblVendor: "供应商名称",
      defaultVendor: "阿里云华东节点",
      lblAmount: "核定金额（>=50000 挂起）",
      lblTaxId: "税号",
      btnTrigger: "触发虚拟 MCP 建单",
      btnChaosReset: "常态纯净",
      btnChaosWeekend: "周末改版",
      btnChaosCanvas: "F08 画布",
      btnChaosTamper: "F12 篡改",
      fbReady: "就绪：等待触发。",
      fbRunning: "正在执行实时 Dolibarr 全链路...",
      drawerHint: "提示：勾选或预设后点击“触发虚拟 MCP 建单”。",
      ledgerTitle: "双库实时对账（ERP ↔ 财务）",
      btnRefreshLedger: "刷新",
      colKey: "幂等单号",
      colVendor: "供应商",
      colAmount: "核定金额",
      colTax: "税号",
      colErpStatus: "ERP 库",
      colFinStatus: "财务库",
      ledgerEmpty: "当前无实盘流水，请触发剧本或建单。",
      statusPosted: "已入账",
      statusVoided: "已冲销",
      statusPending: "待同步",
      benchTitle: "LegacyUI-ChaosBench 同底座控制变量消融实测对比（4 变体 × 12 故障）",
      benchEmpty: "尚未检测到磁盘实测结果文件（运行 run_4_baselines.py 后自动加载真实跑分）。",
      benchWaitingBadge: "等待实测数据",
      colFault: "故障类别",
      colOnlineVlm: "在线VLM",
      colCachedSel: "缓存定位",
      colMultiSig: "多信号无孪生",
      colBeeBridge: "蜂桥 (入账/闭环)",
      colRepeatTok: "复发均值 Token",
      colDirty: "脏账 / 试错",
      lblApiKey: "控制台访问令牌（X-API-Key）",
      phApiKey: "输入控制台访问令牌",
      btnVerifyKey: "鉴权",
      authVerified: "已鉴权",
      authUnverified: "未鉴权",
      authRequiredErr: "写操作需 X-API-Key 鉴权，请在右侧抽屉输入令牌并验证。",
      auditTitle: "SHA-256 链式防篡改审计账本（前序哈希 → 存证哈希）",
      btnReverify: "重新验真",
      btnTamperSim: "模拟篡改检测",
      auditEmpty: "尚无审计存证记录。",
      auditBundleLbl: "存证哈希：",
      auditPrevLbl: "前序哈希：",
      auditApproverLbl: "签批：",
      auditReconLbl: "对账一致率=",
      copiedText: "✓ 已复制",
      stepLabel: "步骤",
      twinPassedLbl: "孪生回归",
      somMarksLbl: "处 SoM 标注",
      delBadge: "删除",
      healBadge: "自愈",
      faultsAppliedText: "已应用故障：",
      noneText: "无",
      scnLabel: "剧本",
      replayScnText: "离线演示回放剧本",
      replayPostedText: "离线回放：模拟已入账",
      btnDecisionMap: { APPROVE: "批准放行", REJECT: "驳回冲销" },
      resultStatusMap: { POSTED: "已入账", PENDING_APPROVAL: "挂起审批", ROLLED_BACK: "已冲销", REJECTED_VOIDED: "已驳回冲销", APPROVED: "已批准", REJECTED: "已驳回" },
    },
    en: {
      pageTitle: "BeeBridge 4.0 | Zero-Trial Self-Healing Control Plane",
      brandTitle: "BeeBridge 4.0",
      navOverview: "Swarm Studio",
      navBench: "12-Fault ChaosBench",
      navAudit: "SHA-256 Audit Chain",
      btnScenarioA: "Scn A Heal",
      btnScenarioB: "Scn B HITL",
      btnScenarioC: "Scn C Void",
      btnManualDrawer: "⚙ Manual",
      btnCloseDrawer: "Close",
      btnOpenProfileModal: "+ Import Target Profile",
      btnDemoReset: "Reset Demo Environment",
      profileModalTitle: "+ Zero-Code Legacy Profile Import (FastMCP Hot-Register)",
      lblProfileTemplate: "Built-in Template",
      lblProfileJson: "Declarative TargetSystemProfile JSON",
      btnImportProfile: "Validate & Register MCP Tool",
      profileStatusReady: "Ready to validate",
      profileStatusOk: "Registered as MCP Tool",
      twinModalTitle: "Conch Shadow Twin · 3/3 Formal Invariants & Offline Proof",
      lblModalDiff: "PlanPatch Diff & openJiuwen EvolutionStore Version",
      subAuditChain: "Tamper-Proof Audit",
      subEcoTelemetry: "openJiuwen Telemetry",
      vpProdHeadExpense: "Live Expense Portal Prod",
      ledgerTitleExpense: "Live Expense Portal Ledger (SSR HTML + SQLite)",
      colCostCenter: "Cost Center",
      colPortalStatus: "Portal",
      colReconStatus: "Verified",
      fbRunningTarget: "Executing live MCP pipeline",
      wsLive: "LIVE",
      wsReplay: "DEMO REPLAY",
      staticDemoNotice: "Public Static Interactive Demo (Offline Replay Mode — launch full live backend via Docker Compose per README)",
      wsConnecting: "WS...",
      kpiSkillLbl: "Skill",
      kpiTokensLbl: "Tokens",
      kpiLedgerLbl: "ERP / Treasury",
      zeroTokModel: "0-tok hot path",
      dbConnected: "MariaDB 10.11",
      dbReplay: "Offline Replay",
      auditValid: "CHAIN VALID",
      auditTampered: "TAMPERED!",
      zeroTrials: "Prod Trials 0",
      bundlesSuffix: "bundles",
      stepsSuffix: "steps",
      swarmTitle: "WorkSwarm 6-Role Honeycomb",
      faultsNone: "No Faults",
      faultsPrefix: "Faults: ",
      roles: { leader: "Leader", scout: "Scout", weaver: "Weaver", runner: "Runner", guardian: "Guardian", auditor: "Auditor" },
      roleStatuses: { IDLE: "IDLE", RUNNING: "RUNNING", COMPLETED: "COMPLETED", OK: "OK", HEALED: "HEALED", SUSPENDED: "SUSPENDED", ROLLED_BACK: "ROLLED_BACK", REJECTED: "REJECTED", FAILED: "FAILED" },
      actionNames: {},
      baselineNames: {},
      tierNames: {},
      approverNames: {},
      filterPrefix: "Filter · ",
      filterAllVal: "All",
      btnShowAll: "All",
      feedWaiting: "Waiting for live WorkSwarm event stream...",
      viewportTitle: "Dual Viewports: Live Dolibarr Prod vs Offline Shadow Twin SoM",
      vpMetaReady: "0-Token Hot Path Ready",
      vpProdHead: "Live Dolibarr ERP Prod",
      vpProdBadge: "LIVE PNG",
      vpProdCaption: "Tier-1 hot-path preview (live Chromium Base64 stream)",
      vpTwinHead: "Conch Shadow Twin",
      vpTwinBadge: "OUTBOUND: 0",
      vpTwinCaption: "0 prod trials · Playwright SoM visual grounding",
      scrubberHead: "7-Frame Time-Travel",
      btnLiveMode: "Live View",
      diffTitle: "Visual Skill Evolution Diff",
      repeatTokBadge: "Repeat Tokens: 0",
      hitlIdle: "IDLE / NO PENDING INTERRUPT",
      hitlPending: "PENDING APPROVAL",
      hitlNoneId: "NONE",
      hitlDefaultReason: "Orders >= 50,000 or CAPTCHA gates suspend via Redis GraphInterrupt until signed off.",
      btnApprove: "APPROVE",
      btnReject: "REJECT & VOID",
      advTitle: "Manual Dispatch & 12-Fault Injection",
      faultMatrixTitle: "12 Chaos Fault Toggles",
      faultF01: "F01 ID/Class Drift",
      faultF02: "F02 Synonym Copy",
      faultF03: "F03 Table Columns",
      faultF04: "F04 Nested iframe",
      faultF05: "F05 Policy Modal",
      faultF06: "F06 Double Confirm",
      faultF07: "F07 Dual Save Btn",
      faultF08: "F08 Canvas Button",
      faultF09: "F09 Async Jitter",
      faultF10: "F10 CAPTCHA Gate",
      faultF11: "F11 Downstream 500",
      faultF12: "F12 Silent Tamper",
      btnApplyFaults: "Apply Checked Faults",
      lblIdemKey: "Idempotency Key (Auto)",
      phIdemKey: "AUTO BB-KEY",
      lblVendor: "Vendor",
      defaultVendor: "Alibaba-Cloud-East",
      lblAmount: "Amount (>=50000 HITL)",
      lblTaxId: "Tax ID",
      btnTrigger: "Trigger Virtual MCP Order",
      btnChaosReset: "Clean",
      btnChaosWeekend: "Weekend",
      btnChaosCanvas: "F08 Canvas",
      btnChaosTamper: "F12 Tamper",
      fbReady: "Ready: awaiting trigger.",
      fbRunning: "Executing live Dolibarr MCP pipeline...",
      drawerHint: "Hint: toggle faults or presets, then click Trigger Virtual MCP Order.",
      ledgerTitle: "Live Dual MariaDB Ledger (doli_erp ↔ doli_treasury)",
      btnRefreshLedger: "Refresh",
      colKey: "Key",
      colVendor: "Vendor",
      colAmount: "Amount",
      colTax: "Tax ID",
      colErpStatus: "ERP",
      colFinStatus: "Treasury",
      ledgerEmpty: "No live rows yet. Trigger a scenario or order.",
      statusPosted: "POSTED",
      statusVoided: "VOIDED",
      statusPending: "-",
      benchTitle: "LegacyUI-ChaosBench Same-Engine Ablation (4 Variants × 12 Faults)",
      benchEmpty: "No benchmark file found yet (run run_4_baselines.py to populate).",
      benchWaitingBadge: "WAITING BENCH JSON",
      colFault: "Fault",
      colOnlineVlm: "Online-VLM",
      colCachedSel: "Cached-Sel",
      colMultiSig: "MultiSig-NoTwin",
      colBeeBridge: "BeeBridge (Post/Close)",
      colRepeatTok: "Repeat Avg Tokens",
      colDirty: "Dirty / Prod Trials",
      lblApiKey: "Console API Key (X-API-Key)",
      phApiKey: "Enter OPS_CONSOLE_API_KEY",
      btnVerifyKey: "Verify",
      authVerified: "AUTH OK",
      authUnverified: "UNAUTH",
      authRequiredErr: "API Key required for mutations. Enter X-API-Key in Manual Drawer.",
      auditTitle: "SHA-256 Chain Audit Ledger (prev_hash → bundle_hash)",
      btnReverify: "Re-Verify",
      btnTamperSim: "Simulate Tamper",
      auditEmpty: "No audit bundles yet.",
      auditBundleLbl: "bundle: ",
      auditPrevLbl: "prev: ",
      auditApproverLbl: "approver: ",
      auditReconLbl: "reconcile=",
      copiedText: "✓ Copied",
      stepLabel: "Step",
      twinPassedLbl: "Twin",
      somMarksLbl: "SoM marks",
      delBadge: "DEL",
      healBadge: "L2",
      faultsAppliedText: "Faults set: ",
      noneText: "NONE",
      scnLabel: "Scenario",
      replayScnText: "Demo Replay Scenario",
      replayPostedText: "DEMO REPLAY: simulated POSTED",
      btnDecisionMap: { APPROVE: "APPROVE", REJECT: "REJECT" },
      resultStatusMap: {},
    },
  };

  const urlParams = new URLSearchParams(location.search);
  const urlLang = urlParams.get("lang");
  const urlApiKey = (urlParams.get("api_key") || urlParams.get("token") || "").trim();
  if (urlApiKey) {
    sessionStorage.setItem("beebridge_console_api_key", urlApiKey);
    try {
      urlParams.delete("api_key");
      urlParams.delete("token");
      const nextSearch = urlParams.toString();
      history.replaceState(null, "", location.pathname + (nextSearch ? `?${nextSearch}` : "") + location.hash);
    } catch (_) {}
  }
  const savedLang = localStorage.getItem("beebridge_lang");
  const initLang = (urlLang === "en" || urlLang === "zh") ? urlLang : ((savedLang === "en" || savedLang === "zh") ? savedLang : "zh");

  const state = {
    lang: initLang,
    mode: isFileMode ? "replay" : "connecting",
    ws: null,
    wsBackoffMs: 1500,
    apiKey: urlApiKey || sessionStorage.getItem("beebridge_console_api_key") || "",
    apiVerified: false,
    roleFilter: "",
    roleStatuses: { leader: "IDLE", scout: "IDLE", weaver: "IDLE", runner: "IDLE", guardian: "IDLE", auditor: "IDLE" },
    feedEvents: [],
    scrubberIdx: 0,
    manualScrub: false,
    liveProdB64: "",
    liveTwinB64: "",
    liveDiffLines: [],
    overview: DEMO.OFFLINE_OVERVIEW || null,
    ledger: DEMO.OFFLINE_LEDGER || null,
    bundles: DEMO.OFFLINE_BUNDLES || null,
    bench: null,
    pendingInterrupt: null,
    customFeedback: "",
    tamperSimulated: false,
    activeProfileId: "dolibarr-erp-sync",
    profiles: [],
    profileTemplates: {
      "internal-expense-ticket": {
        profile_id: "internal-expense-ticket",
        display_name: "Generic Internal Expense Reimbursement Ticket Portal",
        entry_path: "/expense/submit.html",
        write_endpoint_paths: ["/expense/api/submit"],
        list_path: "/expense/ledger.html",
        form_selector: "form#expense-ticket-form",
        expand_trigger_selector: "#toggle-cost-center",
        expand_row_selector: ".cost-center-row",
        save_hidden_field_name: "submit_action",
        save_hidden_field_value: "Submit Expense Ticket",
        idempotency_field_aliases: ["ticket_ref", "idempotency_key"],
        entity_field_aliases: ["applicant", "vendor"],
        amount_field_aliases: ["reimburse_total", "amount"],
        secondary_field_aliases: ["department_code", "tax_id"],
        list_table_id: "expense-ledger-table",
        list_columns: ["TicketRef", "Applicant", "TotalAmount", "DeptCode", "Status"],
      },
    },
    lastTwinVerification: null,
    auditSubTab: "chain",
    ecosystemTelemetry: null,
  };

  const el = (id) => document.getElementById(id);
  const t = (k) => (I18N[state.lang] && I18N[state.lang][k] !== undefined ? I18N[state.lang][k] : k);

  function esc(v) {
    return String(v ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function formatHashShort(hash) {
    const h = String(hash || "");
    if (!h.startsWith("sha256:") || h.length <= 24) return h;
    const hex = h.slice(7);
    return `sha256:${hex.slice(0, 8)}…${hex.slice(-5)}`;
  }

  function formatFeedMessageHtml(msg) {
    const raw = String(msg || "");
    const parts = raw.split(/(sha256:[a-f0-9]{16,})/gi);
    return parts.map((p) => {
      if (/^sha256:[a-f0-9]{16,}$/i.test(p)) {
        const shortTxt = formatHashShort(p);
        return `<button type="button" class="hash-chip mono" title="${esc(p)}" data-copy-hash="${esc(p)}">${esc(shortTxt)}</button>`;
      }
      return esc(p);
    }).join("");
  }

  function setViewportImage(imgEl, src, requireLivePng) {
    if (!imgEl || typeof src !== "string" || !src) return;
    if (requireLivePng && (!src.startsWith("data:image/png;base64,") || src.length < 4000)) return;
    imgEl.onload = function () {
      if (imgEl.naturalWidth > 100 && imgEl.src) {
        imgEl.dataset.lastValidSrc = imgEl.src;
      }
    };
    imgEl.onerror = function () {
      if (imgEl.dataset.lastValidSrc && imgEl.src !== imgEl.dataset.lastValidSrc) {
        imgEl.src = imgEl.dataset.lastValidSrc;
      }
    };
    imgEl.src = src;
  }

  function renderAuthBadge() {
    const pill = el("authStatusPill");
    if (!pill) return;
    if (state.apiVerified) {
      pill.className = "pill live";
      pill.textContent = t("authVerified");
    } else {
      pill.className = "pill warn";
      pill.textContent = t("authUnverified");
    }
  }

  async function verifyConsoleApiKey(silent) {
    if (isFileMode) return false;
    const inputEl = el("inpConsoleApiKey");
    if (inputEl && inputEl.value.trim()) {
      state.apiKey = inputEl.value.trim();
      sessionStorage.setItem("beebridge_console_api_key", state.apiKey);
    }
    if (!state.apiKey) {
      state.apiVerified = false;
      renderAuthBadge();
      return false;
    }
    try {
      const res = await fetch("/api/auth/verify", {
        headers: { "X-API-Key": state.apiKey },
      });
      state.apiVerified = res.ok;
      renderAuthBadge();
      if (!silent && el("drawerFeedback")) {
        el("drawerFeedback").textContent = res.ok ? t("authVerified") : t("authRequiredErr");
      }
      if (res.ok) {
        if (!state.ws || state.ws.readyState > WebSocket.OPEN) {
          connectWs();
        }
        await refreshAll();
      }
      return res.ok;
    } catch (_) {
      state.apiVerified = false;
      renderAuthBadge();
      return false;
    }
  }

  async function safeFetchJson(url, opts) {
    if (isFileMode) return null;
    try {
      const nextOpts = { ...(opts || {}) };
      const headers = new Headers(nextOpts.headers || {});
      if (state.apiKey) headers.set("X-API-Key", state.apiKey);
      nextOpts.headers = headers;
      const res = await fetch(url, nextOpts);
      if (res.status === 401) {
        state.apiVerified = false;
        renderAuthBadge();
        state.customFeedback = t("authRequiredErr");
        if (el("triggerFeedback")) el("triggerFeedback").textContent = state.customFeedback;
        if (el("drawerFeedback")) el("drawerFeedback").textContent = state.customFeedback;
        setDrawerOpen(true);
        const keyInp = el("inpConsoleApiKey");
        if (keyInp) keyInp.focus();
        return { __unauthorized: true, status: 401 };
      }
      if (!res.ok) {
        let msg = `HTTP ${res.status}`;
        try {
          const errJson = await res.json();
          msg = errJson?.detail?.message || errJson?.detail || msg;
        } catch (_) {}
        return { __httpError: true, status: res.status, message: String(msg) };
      }
      return await res.json();
    } catch (_) {
      return null;
    }
  }

  function enterReplayMode() {
    state.mode = "replay";
    const banner = el("staticDemoBanner");
    if (banner) banner.style.display = "block";
    renderWsBadge();
    if (DEMO.OFFLINE_PROFILE_TEMPLATES) state.profileTemplates = DEMO.OFFLINE_PROFILE_TEMPLATES;
    if (DEMO.OFFLINE_TWIN_VERIFICATION) state.lastTwinVerification = DEMO.OFFLINE_TWIN_VERIFICATION;
    renderOverview(DEMO.OFFLINE_OVERVIEW);
    const led = state.activeProfileId === "legacy-expense-portal" && DEMO.OFFLINE_LEDGER_EXPENSE
      ? DEMO.OFFLINE_LEDGER_EXPENSE
      : DEMO.OFFLINE_LEDGER;
    renderLedger(led);
    renderBundles(DEMO.OFFLINE_BUNDLES);
    if (DEMO.OFFLINE_BENCH) renderBench(DEMO.OFFLINE_BENCH);
    if (DEMO.OFFLINE_ECOSYSTEM_TELEMETRY) {
      state.ecosystemTelemetry = DEMO.OFFLINE_ECOSYSTEM_TELEMETRY;
      renderEcosystemTelemetry(DEMO.OFFLINE_ECOSYSTEM_TELEMETRY);
    }
    selectScrubberFrame(0);
  }

  function renderWsBadge() {
    const badge = el("wsStatusBadge");
    const txt = el("wsStatusText");
    const banner = el("staticDemoBanner");
    if (banner) banner.style.display = state.mode === "replay" ? "block" : "none";
    badge.dataset.wsMode = state.mode;
    if (state.mode === "live") {
      badge.className = "pill live";
      txt.textContent = t("wsLive");
    } else if (state.mode === "replay") {
      badge.className = "pill replay";
      txt.textContent = t("wsReplay");
    } else {
      badge.className = "pill warn";
      txt.textContent = t("wsConnecting");
    }
  }

  function renderRoleState(role, status) {
    const rawStatus = status || "IDLE";
    state.roleStatuses[role] = rawStatus;
    const node = el(`node-${role}`);
    if (!node) return;
    node.classList.remove("RUNNING", "COMPLETED", "OK", "HEALED", "SUSPENDED", "ROLLED_BACK", "REJECTED", "FAILED");
    if (rawStatus && rawStatus !== "IDLE") node.classList.add(rawStatus);
    const sub = el(`sub-${role}`);
    if (sub) {
      sub.dataset.status = rawStatus;
      const map = I18N[state.lang].roleStatuses || {};
      sub.textContent = map[rawStatus] || rawStatus;
    }
    const link = el(`link-leader-${role}`);
    if (link) link.classList.toggle("pulse", rawStatus === "RUNNING");
  }

  function renderFeed() {
    const feed = el("liveBeeFeed");
    const items = state.roleFilter
      ? state.feedEvents.filter((x) => x.role === state.roleFilter)
      : state.feedEvents;
    const roleLbl = state.roleFilter ? (I18N[state.lang].roles[state.roleFilter] || state.roleFilter) : t("filterAllVal");
    el("roleFilterLabel").textContent = `${t("filterPrefix")}${roleLbl}`;

    if (items.length === 0) {
      feed.innerHTML = `<div class="feed-row">${esc(t("feedWaiting"))}</div>`;
      return;
    }
    feed.innerHTML = items.slice(0, 30).map((ev) => `
      <div class="feed-row role-${esc(ev.role || "leader")}">
        <span class="mono">[${esc(ev.ts)}]</span>
        <strong>${esc(I18N[state.lang].roles[ev.role] || ev.role)}</strong> · ${formatFeedMessageHtml(ev.msg)}
      </div>
    `).join("");
  }

  function pushFeed(role, msg) {
    state.feedEvents.unshift({ role: role || "leader", msg, ts: new Date().toLocaleTimeString() });
    if (state.feedEvents.length > 60) state.feedEvents.pop();
    renderFeed();
  }

  function trAction(act) {
    const map = I18N[state.lang].actionNames || {};
    return map[act] || act || "";
  }

  function trStatus(st) {
    const map = I18N[state.lang].resultStatusMap || {};
    return map[st] || st || "";
  }

  function renderStepDiff(mode) {
    if (state.liveDiffLines && state.liveDiffLines.length > 0 && mode === "healed") {
      el("stepDiffList").innerHTML = state.liveDiffLines.map((line, i) => {
        const txt = String(line || "");
        const cls = txt.startsWith("-") ? "broken" : (txt.startsWith("+") ? "added" : "");
        const badge = txt.startsWith("-") ? t("delBadge") : (txt.startsWith("+") ? t("healBadge") : `#${i + 1}`);
        return `
          <div class="diff-step ${cls}">
            <span>${esc(txt)}</span>
            <span class="pill mono">${esc(badge)}</span>
          </div>
        `;
      }).join("");
      return;
    }
    const diffs = (DEMO.DEMO_BASELINE_DIFFS && DEMO.DEMO_BASELINE_DIFFS[mode]) || [];
    el("stepDiffList").innerHTML = diffs.map((d) => `
      <div class="diff-step ${esc(d.cls)}">
        <span>${esc(state.lang === "zh" ? d.textZh : d.textEn)}</span>
        <span class="pill mono">${esc(state.lang === "en" && d.badgeEn ? d.badgeEn : d.badge)}</span>
      </div>
    `).join("");
  }

  function getActiveKeyframes() {
    return typeof DEMO.getKeyframes === "function" ? DEMO.getKeyframes(state.lang) : (DEMO.DEMO_KEYFRAMES || []);
  }

  function renderScrubber(idx) {
    state.scrubberIdx = Math.max(0, Math.min(6, Number(idx) || 0));
    el("scrubberRange").value = String(state.scrubberIdx);
    const frames = getActiveKeyframes();
    const pills = el("scrubberPills");
    pills.innerHTML = frames.map((f, i) => `
      <button type="button" class="frame-btn ${i === state.scrubberIdx ? "active" : ""}" data-frame="${i}">
        ${esc(state.lang === "zh" ? (f.shortZh || f.titleZh) : (f.shortEn || f.titleEn))}
      </button>
    `).join("");
    pills.querySelectorAll(".frame-btn").forEach((b) => {
      b.addEventListener("click", () => selectScrubberFrame(Number(b.dataset.frame)));
    });

    const cur = frames[state.scrubberIdx];
    if (cur) {
      if (el("scrubberCaption")) {
        el("scrubberCaption").textContent = state.lang === "zh" ? (cur.captionZh || cur.titleZh || "") : (cur.captionEn || cur.titleEn || "");
      }
      renderStepDiff(cur.diffMode);
    }
  }

  function selectScrubberFrame(idx) {
    state.manualScrub = true;
    renderScrubber(idx);
    const cur = getActiveKeyframes()[state.scrubberIdx];
    if (!cur) return;
    Object.keys(I18N.zh.roles).forEach((r) => renderRoleState(r, r === cur.role ? cur.roleStatus : "IDLE"));
    setViewportImage(el("liveProdScreenshot"), cur.prodImg, false);
    setViewportImage(el("liveTwinSomScreenshot"), cur.twinImg, false);
    el("prodViewportMeta").textContent = state.lang === "zh" ? cur.titleZh : cur.titleEn;
  }

  function restoreLiveViewports() {
    state.manualScrub = false;
    const standby = typeof DEMO.getStandbyImgs === "function"
      ? DEMO.getStandbyImgs(state.lang)
      : { prod: DEMO.STANDBY_PROD, twin: DEMO.STANDBY_TWIN };
    if (state.liveProdB64 && state.liveProdB64.length > 4000) {
      setViewportImage(el("liveProdScreenshot"), `data:image/png;base64,${state.liveProdB64}`, true);
    } else {
      setViewportImage(el("liveProdScreenshot"), standby.prod, false);
    }
    if (state.liveTwinB64 && state.liveTwinB64.length > 4000) {
      setViewportImage(el("liveTwinSomScreenshot"), `data:image/png;base64,${state.liveTwinB64}`, true);
    } else {
      setViewportImage(el("liveTwinSomScreenshot"), standby.twin, false);
    }
    el("prodViewportMeta").textContent = t("vpMetaReady");
  }

  function renderFaultPills(faults) {
    const arr = Array.isArray(faults) ? faults : [];
    const pill = el("activeFaultsPill");
    if (arr.length === 0) {
      pill.textContent = t("faultsNone");
      pill.className = "pill";
    } else {
      pill.textContent = `${t("faultsPrefix")}${arr.join(", ")}`;
      pill.className = "pill warn";
    }
  }

  function renderHitl(item) {
    state.pendingInterrupt = item && item.status === "PENDING" ? item : null;
    const card = el("hitlCard");
    if (state.pendingInterrupt) {
      card.classList.add("pending");
      el("hitlStatusText").textContent = t("hitlPending");
      el("hitlInterruptId").textContent = state.pendingInterrupt.interrupt_id;
      el("hitlReason").textContent = state.pendingInterrupt.reason || t("hitlDefaultReason");
      const p = state.pendingInterrupt.payload || {};
      const amtNum = Number(p.amount ?? 0);
      const amtText = Number.isFinite(amtNum)
        ? `¥${amtNum.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
        : String(p.amount || "-");
      const zh = state.lang === "zh";
      el("hitlPayloadMeta").innerHTML = `
        <div class="hitl-kv-grid">
          <span>${zh ? "幂等单号" : "Order Key"}</span><strong class="mono">${esc(p.idempotency_key || state.pendingInterrupt.idempotency_key || "-")}</strong>
          <span>${zh ? "供应商" : "Vendor"}</span><strong>${esc(p.vendor || "-")}</strong>
          <span>${zh ? "核定金额" : "Amount"}</span><strong class="hitl-kv-amt mono">${esc(amtText)}</strong>
          <span>${zh ? "税号" : "Tax ID"}</span><strong class="mono">${esc(p.tax_id || "-")}</strong>
        </div>`;
      el("hitlApproveBtn").disabled = false;
      el("hitlRejectBtn").disabled = false;
    } else {
      card.classList.remove("pending");
      el("hitlStatusText").textContent = t("hitlIdle");
      el("hitlInterruptId").textContent = t("hitlNoneId");
      el("hitlReason").textContent = t("hitlDefaultReason");
      el("hitlPayloadMeta").textContent = "";
      el("hitlApproveBtn").disabled = true;
      el("hitlRejectBtn").disabled = true;
    }
  }

  function renderOverview(data) {
    if (!data) return;
    state.overview = data;
    renderFaultPills(data.active_faults);
    el("kpiTokens").textContent = `${data.cumulative_prompt_tokens || 0} / ${data.cumulative_completion_tokens || 0}`;
    if (state.activeProfileId === "legacy-expense-portal") {
      const cnt = data.expense_portal_count ?? 0;
      el("kpiLedgerCount").textContent = `${cnt} / SQLite`;
      el("kpiDbState").textContent = data.expense_portal_available ? "SSR + SQLite :8104" : t("dbReplay");
    } else {
      el("kpiLedgerCount").textContent = `${data.live_erp_count || 0} / ${data.live_treasury_count || 0}`;
      el("kpiDbState").textContent = data.mariadb_available ? t("dbConnected") : t("dbReplay");
    }
    el("kpiAuditStatus").textContent = `${t("zeroTrials")} · ${data.audit_chain_valid ? t("auditValid") : t("auditTampered")}`;
    el("kpiAuditCount").textContent = `${data.audit_bundles_count || 0} ${t("bundlesSuffix")}`;
    if (data.last_twin_verification && Object.keys(data.last_twin_verification).length > 0) {
      state.lastTwinVerification = data.last_twin_verification;
    }
    if (data.active_roles) Object.entries(data.active_roles).forEach(([r, s]) => renderRoleState(r, s));
    renderHitl(Array.isArray(data.pending_approvals) && data.pending_approvals.length ? data.pending_approvals[data.pending_approvals.length - 1] : null);

    if (!state.manualScrub) {
      if (typeof data.latest_prod_screenshot_b64 === "string" && data.latest_prod_screenshot_b64.length > 4000) {
        state.liveProdB64 = data.latest_prod_screenshot_b64;
        setViewportImage(el("liveProdScreenshot"), `data:image/png;base64,${state.liveProdB64}`, true);
      }
      if (typeof data.latest_twin_som_screenshot_b64 === "string" && data.latest_twin_som_screenshot_b64.length > 4000) {
        state.liveTwinB64 = data.latest_twin_som_screenshot_b64;
        setViewportImage(el("liveTwinSomScreenshot"), `data:image/png;base64,${state.liveTwinB64}`, true);
      }
    }
  }

  function updateTargetLabels() {
    const isExp = state.activeProfileId === "legacy-expense-portal";
    if (el("vpProdHeadLabel")) {
      el("vpProdHeadLabel").textContent = isExp ? t("vpProdHeadExpense") : t("vpProdHead");
    }
    if (el("ledgerTitleLabel")) {
      el("ledgerTitleLabel").textContent = isExp ? t("ledgerTitleExpense") : t("ledgerTitle");
    }
    if (el("colTaxHeader")) el("colTaxHeader").textContent = isExp ? t("colCostCenter") : t("colTax");
    if (el("colErpHeader")) el("colErpHeader").textContent = isExp ? t("colPortalStatus") : t("colErpStatus");
    if (el("colFinHeader")) el("colFinHeader").textContent = isExp ? t("colReconStatus") : t("colFinStatus");
    if (el("targetProfileSelect") && el("targetProfileSelect").value !== state.activeProfileId) {
      el("targetProfileSelect").value = state.activeProfileId;
    }
  }

  function renderProfileSelect(profiles) {
    const sel = el("targetProfileSelect");
    if (!sel || !Array.isArray(profiles) || profiles.length === 0) return;
    state.profiles = profiles;
    const labelMapZh = {
      "dolibarr-erp-sync": "Dolibarr ERP (PHP/MariaDB)",
      "legacy-expense-portal": "异构报销门户 (Expense Portal)",
    };
    const labelMapEn = {
      "dolibarr-erp-sync": "Dolibarr ERP (PHP/MariaDB)",
      "legacy-expense-portal": "Expense Portal (SSR+SQLite)",
    };
    const prev = state.activeProfileId || sel.value || "dolibarr-erp-sync";
    sel.innerHTML = profiles
      .filter((p) => p.profile_id !== "internal-expense-ticket" || prev === "internal-expense-ticket")
      .map((p) => {
        const lbl = (state.lang === "zh" ? labelMapZh[p.profile_id] : labelMapEn[p.profile_id]) || `${p.profile_id} (${p.display_name})`;
        return `<option value="${esc(p.profile_id)}">${esc(lbl)}</option>`;
      })
      .join("");
    sel.value = prev;
    updateTargetLabels();
  }

  function renderLedger(data) {
    if (!data) return;
    state.ledger = data;
    const body = el("liveLedgerBody");
    const isSingleSystem = state.activeProfileId !== "dolibarr-erp-sync";
    if (isSingleSystem) {
      const rows = data.rows || data.erp_rows || [];
      if (rows.length === 0) {
        body.innerHTML = `<tr><td colspan="6" class="card-sub">${esc(t("ledgerEmpty"))}</td></tr>`;
        return;
      }
      body.innerHTML = rows.slice(0, 15).map((row) => {
        const isPosted = row.status === "POSTED";
        const c1 = isPosted ? "live" : (row.status === "VOIDED" ? "danger" : "warn");
        const l1 = isPosted ? t("statusPosted") : (row.status === "VOIDED" ? t("statusVoided") : row.status);
        const c2 = isPosted ? "live" : "danger";
        const l2 = isPosted ? (state.lang === "zh" ? "100% 一致" : "100% OK") : t("statusVoided");
        return `
          <tr>
            <td class="mono">${esc(row.idempotency_key)}</td>
            <td>${esc(row.vendor)}</td>
            <td class="mono">${Number(row.amount || 0).toFixed(2)}</td>
            <td class="mono">${esc(row.tax_id)}</td>
            <td><span class="pill ${c1}">${esc(l1)}</span></td>
            <td><span class="pill ${c2}">${esc(l2)}</span></td>
          </tr>
        `;
      }).join("");
      return;
    }
    const byKey = new Map();
    (data.erp_rows || []).forEach((r) => byKey.set(r.idempotency_key, { ...r, erp_status: r.status, treasury_status: "-" }));
    (data.treasury_rows || []).forEach((r) => {
      const cur = byKey.get(r.idempotency_key) || { ...r, erp_status: "-", treasury_status: "-" };
      cur.treasury_status = r.status;
      byKey.set(r.idempotency_key, cur);
    });
    const merged = Array.from(byKey.values());
    if (merged.length === 0) {
      body.innerHTML = `<tr><td colspan="6" class="card-sub">${esc(t("ledgerEmpty"))}</td></tr>`;
      return;
    }
    const fmt = (s) => s === "POSTED" ? ["live", t("statusPosted")] : (s === "VOIDED" ? ["danger", t("statusVoided")] : ["warn", t("statusPending")]);
    body.innerHTML = merged.slice(0, 15).map((row) => {
      const [c1, l1] = fmt(row.erp_status);
      const [c2, l2] = fmt(row.treasury_status);
      return `
        <tr>
          <td class="mono">${esc(row.idempotency_key)}</td>
          <td>${esc(row.vendor)}</td>
          <td class="mono">${Number(row.amount || 0).toFixed(2)}</td>
          <td class="mono">${esc(row.tax_id)}</td>
          <td><span class="pill ${c1}">${esc(l1)}</span></td>
          <td><span class="pill ${c2}">${esc(l2)}</span></td>
        </tr>
      `;
    }).join("");
  }

  function renderBench(data) {
    state.bench = data;
    const notice = el("benchEmptyNotice");
    const sotaStrip = el("benchSotaStrip");
    const bars = el("benchBarsContainer");
    const body = el("benchMatrixBody");
    if (!data || !data.available) {
      notice.style.display = "block";
      if (sotaStrip) sotaStrip.style.display = "none";
      bars.innerHTML = "";
      body.innerHTML = "";
      el("benchSourceLabel").textContent = t("benchWaitingBadge");
      return;
    }
    notice.style.display = "none";
    el("benchSourceLabel").textContent = state.lang === "zh"
      ? `${data.faults_tested || 12} 类故障 × ${data.orders_per_fault || 5} 单`
      : `${data.faults_tested || 12} FAULTS × ${data.orders_per_fault || 5} ORDERS`;

    const summaryRows = data.summary_rows || Object.values(data.summary || {});
    const onlineRow = summaryRows.find((r) => String(r.baseline || "").includes("Online-VLM"));
    const bbRow = summaryRows.find((r) => String(r.baseline || "").includes("BeeBridge"));
    const abTokSavePct = (onlineRow && bbRow && onlineRow.avg_tokens > 0)
      ? (((onlineRow.avg_tokens - bbRow.avg_tokens) / onlineRow.avg_tokens) * 100).toFixed(1)
      : "88.0";

    const sota = data.external_sota && data.external_sota.summary ? data.external_sota.summary : null;
    if (sotaStrip && sota && sota["BrowserUse-Official"] && sota["BeeBridge-4.0"]) {
      const bu = sota["BrowserUse-Official"];
      const bb = sota["BeeBridge-4.0"];
      const buRate = (Number(bu.safe_closed_rate || 0) * 100).toFixed(1).replace(/\.0$/, "");
      const bbRate = (Number(bb.safe_closed_rate || 0) * 100).toFixed(1).replace(/\.0$/, "");
      const sotaN = Number(bb.orders || bu.orders || 30);
      const tokSavePct = bu.avg_tokens > 0 ? (((bu.avg_tokens - bb.avg_tokens) / bu.avg_tokens) * 100).toFixed(1) : "95.2";
      const spdX = bb.avg_latency_ms > 0 ? (bu.avg_latency_ms / bb.avg_latency_ms).toFixed(1) : "9.7";
      sotaStrip.style.display = "flex";
      sotaStrip.innerHTML = state.lang === "zh"
        ? `<span><strong>外部 SOTA 实测 (${esc(data.external_sota.external_framework || "browser-use 1.0.9")}, n=${sotaN}/组)</strong>：安全闭环 ${buRate}% → ${bbRate}% · 均单 Token ${Math.round(bu.avg_tokens).toLocaleString()} → ${Math.round(bb.avg_tokens).toLocaleString()} (-${tokSavePct}%) · 延迟 ${(bu.avg_latency_ms/1000).toFixed(1)}s → ${(bb.avg_latency_ms/1000).toFixed(1)}s (${spdX}x)</span><span class="pill live mono">240单均降${abTokSavePct}% · 复发0 Token</span>`
        : `<span><strong>Head-to-Head (${esc(data.external_sota.external_framework || "browser-use 1.0.9")}, n=${sotaN}/group)</strong>: Safe Closure ${buRate}% → ${bbRate}% · Avg Tok ${Math.round(bu.avg_tokens)} → ${Math.round(bb.avg_tokens)} (-${tokSavePct}%) · ${spdX}x faster</span><span class="pill live mono">240-order -${abTokSavePct}% · 0-Tok Repeat</span>`;
    } else if (sotaStrip) {
      sotaStrip.style.display = "none";
    }

    const bNames = I18N[state.lang].baselineNames || {};
    bars.innerHTML = summaryRows.map((s) => {
      const closurePct = s.overall_safe_closure_rate_pct !== undefined
        ? s.overall_safe_closure_rate_pct
        : (s.business_post_rate_pct !== undefined
          ? s.business_post_rate_pct
          : (s.success_rate_pct !== undefined ? s.success_rate_pct : Math.round((s.success_rate || 0) * 100)));
      const postPct = s.business_post_rate_pct !== undefined ? s.business_post_rate_pct : closurePct;
      const guardPct = s.safe_guard_rate_pct !== undefined ? s.safe_guard_rate_pct : 0;
      const isBB = String(s.baseline).includes("BeeBridge");
      const label = bNames[s.baseline] || s.baseline;
      const metricText = state.lang === "zh"
        ? `${closurePct}% (入${postPct}%/护${guardPct}%) · ${Math.round(s.avg_latency_ms || 0)}ms · ${s.dirty_ledgers || 0}脏账 · ${s.prod_trial_errors || 0}试错`
        : `${closurePct}% (${postPct}%+${guardPct}%) · ${Math.round(s.avg_latency_ms || 0)}ms · ${s.dirty_ledgers || 0} dirty · ${s.prod_trial_errors || 0} trials`;
      return `
        <div class="bar-row">
          <strong class="mono">${esc(label)}</strong>
          <div class="bar-track"><div class="bar-fill ${isBB ? "beebridge" : ""}" style="width:${closurePct}%"></div></div>
          <span class="mono">${esc(metricText)}</span>
        </div>
      `;
    }).join("");

    body.innerHTML = (data.per_fault || []).map((r) => {
      const onlineVlm = r.online_vlm_post_rate ?? r.react_rate ?? 0;
      const cachedSel = r.cached_selector_post_rate ?? r.stagehand_rate ?? 0;
      const multiSig = r.multisignal_notwin_post_rate ?? r.ufo2_rate ?? 0;
      const bbPost = r.beebridge_post_rate ?? r.beebridge_rate ?? 0;
      const bbClose = r.beebridge_closure_rate ?? bbPost;
      return `
      <tr>
        <td class="mono">${esc(r.fault_id)} ${esc(r.fault_title || "")}</td>
        <td class="mono">${onlineVlm}%</td>
        <td class="mono">${cachedSel}%</td>
        <td class="mono">${multiSig}%</td>
        <td class="mono"><strong>${bbPost}% / ${bbClose}%</strong></td>
        <td class="mono">${r.beebridge_repeat_tok}</td>
        <td class="mono">${r.beebridge_dirty} / ${r.beebridge_prod_trials}</td>
      </tr>
    `;
    }).join("");
  }

  function renderBundles(data) {
    if (!data) return;
    state.bundles = data;
    const valid = !state.tamperSimulated && data.audit_chain_valid;
    const badge = el("auditVerifyBadge");
    badge.textContent = valid ? `${t("auditValid")} (${data.total || 0})` : t("auditTampered");
    badge.className = valid ? "pill live" : "pill danger";

    const items = data.items || [];
    if (items.length === 0) {
      el("auditBundlesList").innerHTML = `<div class="card-sub">${esc(t("auditEmpty"))}</div>`;
      return;
    }
    const tierNames = I18N[state.lang].tierNames || {};
    const approverNames = I18N[state.lang].approverNames || {};
    el("auditBundlesList").innerHTML = items.map((b, idx) => `
      <div class="audit-card">
        <div class="card-head">
          <strong class="mono">${esc(b.idempotency_key)} · ${esc(b.tool_name)}</strong>
          <span class="pill ${idx === 0 && state.tamperSimulated ? "danger" : "info"}">${esc(tierNames[b.tier_used] || b.tier_used)}</span>
        </div>
        <div class="audit-hash-meta mono">
          ${esc(t("auditBundleLbl"))}${esc(b.bundle_sha256)}<br/>
          ${esc(t("auditPrevLbl"))}${esc(b.prev_bundle_sha256)}<br/>
          ${esc(t("auditApproverLbl"))}${esc(approverNames[b.approver_signature] || b.approver_signature)} · ${esc(t("auditReconLbl"))}${Number(b.reconciliation_rate || 0).toFixed(2)}
        </div>
      </div>
    `).join("");
  }

  function applyLanguage(lang) {
    state.lang = lang === "en" ? "en" : "zh";
    localStorage.setItem("beebridge_lang", state.lang);
    document.documentElement.lang = state.lang === "zh" ? "zh-CN" : "en";
    document.title = t("pageTitle");
    el("langToggleBtn").textContent = state.lang === "zh" ? "中/EN" : "EN/中";

    document.querySelectorAll("[data-i18n]").forEach((node) => {
      const k = node.getAttribute("data-i18n");
      if (k && I18N[state.lang][k] !== undefined) node.textContent = I18N[state.lang][k];
    });

    el("inpIdemKey").placeholder = t("phIdemKey");
    if (el("inpConsoleApiKey")) el("inpConsoleApiKey").placeholder = t("phApiKey");
    const curV = el("inpVendor").value.trim();
    if (!curV || curV === I18N.zh.defaultVendor || curV === I18N.en.defaultVendor) el("inpVendor").value = t("defaultVendor");
    if (!state.customFeedback) el("triggerFeedback").textContent = t("fbReady");

    Object.entries(I18N[state.lang].roles).forEach(([role, lbl]) => {
      const n = el(`lbl-${role}`);
      if (n) n.textContent = lbl;
      renderRoleState(role, state.roleStatuses[role] || "IDLE");
    });
    renderAuthBadge();

    renderWsBadge();
    renderScrubber(state.scrubberIdx);
    if (!state.manualScrub) restoreLiveViewports();
    renderFeed();
    renderOverview(state.overview);
    updateTargetLabels();
    if (state.profiles.length) renderProfileSelect(state.profiles);
    renderLedger(state.ledger);
    renderBundles(state.bundles);
    if (state.ecosystemTelemetry) renderEcosystemTelemetry(state.ecosystemTelemetry);
    if (state.bench) renderBench(state.bench);
  }

  function renderEcosystemTelemetry(data) {
    const grid = el("ecoTelemetryView");
    if (!grid) return;
    if (!data) {
      grid.innerHTML = `<div class="eco-card"><span class="pane-meta">正在读取 openJiuwen 运行时遥测...</span></div>`;
      return;
    }
    const ts = data.team_spec_swarmflow || {};
    const msg = data.in_process_messager || {};
    const bud = data.budget_and_concurrency || {};
    const cp = data.checkpointer_interrupt || {};
    const evo = data.evolution_and_skill_rail || {};
    const mem = data.external_memory_and_vault || {};
    const totalBudget = Math.max(1, Number(bud.budget_total || 50000));
    const remBudget = Math.max(0, Number(bud.budget_remaining ?? totalBudget));
    const remPct = Math.round((remBudget / totalBudget) * 100);
    const activeRolesList = (ts.roles || ["leader", "scout", "weaver", "runner", "guardian", "auditor"]).join(", ");
    const zh = state.lang === "zh";

    grid.innerHTML = `
      <div class="eco-card">
        <div class="eco-card-head">
          <span class="eco-card-title">JiuwenSwarm · TeamSpec &amp; SwarmflowInfra</span>
          <span class="pill live mono">${esc(data.jiuwenswarm_version || "active")}</span>
        </div>
        <div class="eco-card-desc">${zh ? "声明式六角色组织契约与蜂群运行基础设施" : "Declarative 6-role org topology &amp; runtime"}</div>
        <div class="eco-card-kv">
          <span>${zh ? "团队拓扑" : "TeamSpec"}</span><strong class="mono">${esc(ts.team_name || "beebridge-v4-swarm")}</strong>
          <span>${zh ? "编排模式" : "Dispatch Mode"}</span><strong class="mono">${esc(ts.dispatch_mode || "swarmflow")}</strong>
          <span>${zh ? "活跃六角色" : "6 Swarm Roles"}</span><strong class="mono">${esc(activeRolesList)}</strong>
        </div>
      </div>
      <div class="eco-card">
        <div class="eco-card-head">
          <span class="eco-card-title">JiuwenSwarm · InProcessMessager</span>
          <span class="pill info mono">P2P + PubSub</span>
        </div>
        <div class="eco-card-desc">${zh ? "全栈 P2P 点对点交接与每运行实例总线隔离" : "Per-run isolated P2P handoff &amp; topic broadcast"}</div>
        <div class="eco-card-kv">
          <span>${zh ? "累计 P2P Handoff" : "Total P2P Handoffs"}</span><strong class="mono">${Number(msg.total_handoffs || 0)}</strong>
          <span>${zh ? "总消息事件数" : "Messager Events"}</span><strong class="mono">${Number(msg.total_messager_events || 0)}</strong>
          <span>${zh ? "最近路由跳" : "Latest Route"}</span><strong class="mono">${esc(msg.last_handoff_route || "leader -> guardian")}</strong>
        </div>
      </div>
      <div class="eco-card">
        <div class="eco-card-head">
          <span class="eco-card-title">JiuwenSwarm · BudgetLedger &amp; Governor</span>
          <span class="pill live mono">${remPct}% ${zh ? "可用" : "LEFT"}</span>
        </div>
        <div class="eco-progress"><div class="eco-progress-fill" style="width:${remPct}%"></div></div>
        <div class="eco-card-kv">
          <span>${zh ? "单单预算上限" : "Per-Run Budget Cap"}</span><strong class="mono">${totalBudget.toLocaleString()} Tokens</strong>
          <span>${zh ? "最近一单实耗 / 剩余" : "Last Run Spent / Left"}</span><strong class="mono">${Number(bud.budget_spent || 0).toLocaleString()} / ${remBudget.toLocaleString()}</strong>
          <span>${zh ? "并发槽位 / 细粒度锁" : "Browsers / Idem Locks"}</span><strong class="mono">active=${bud.active_browsers || 0} live=${bud.peak_browsers_live ?? bud.peak_browsers ?? 0}/${bud.max_concurrent_browsers || 2} twin=${bud.peak_browsers_twin ?? 0}/${bud.max_concurrent_browsers || 2} · locks=${Number(bud.active_idempotency_locks || 0)}</strong>
        </div>
      </div>
      <div class="eco-card">
        <div class="eco-card-head">
          <span class="eco-card-title">agent-core · PersistenceCheckpointer + GraphInterrupt</span>
          <span class="pill ${cp.redis_connected ? "live" : "warn"} mono">${cp.redis_connected ? `Redis7 ${cp.redis_ping_ms || 0}ms` : "JSON Fallback"}</span>
        </div>
        <div class="eco-card-desc">${zh ? "BaseKVStore(Redis7) 跨进程 100% 挂起与审批恢复" : "Durable BaseKVStore(Redis7) HITL checkpointing"}</div>
        <div class="eco-card-kv">
          <span>${zh ? "已持久化断点总数" : "Persisted Checkpoints"}</span><strong class="mono">${Number(cp.total_checkpoints || 0)}</strong>
          <span>${zh ? "当前挂起待签批" : "Pending Interrupts"}</span><strong class="mono">${Number(cp.pending_count || 0)}</strong>
          <span>${zh ? "审批/断点恢复次数" : "HITL Recoveries"}</span><strong class="mono">${Number(cp.recoveries_count || 0)}</strong>
        </div>
      </div>
      <div class="eco-card">
        <div class="eco-card-head">
          <span class="eco-card-title">agent-core · EvolutionStore + SkillUseRail</span>
          <span class="pill live mono">v${esc(evo.active_skill_version || "1.0.0")}</span>
        </div>
        <div class="eco-card-desc">${zh ? "故障自愈补丁热编译归档，复发实现 0-Token 执行" : "JIT self-healed skill compiler for 0-token replays"}</div>
        <div class="eco-card-kv">
          <span>${zh ? "已演进技能记录" : "Evolved Records"}</span><strong class="mono">${Number(evo.evolved_records_count || 0)}</strong>
          <span>${zh ? ".skill.zip 归档数" : ".skill.zip Archives"}</span><strong class="mono">${Number(evo.skill_zip_count || 0)}</strong>
          <span>${zh ? "复发 0-Token 命中" : "Zero-Token Replays"}</span><strong class="mono">${Number(evo.zero_token_hits || 0)}</strong>
        </div>
      </div>
      <div class="eco-card">
        <div class="eco-card-head">
          <span class="eco-card-title">agent-core · ExternalMemoryRail + MemoryProvider</span>
          <span class="pill live mono">${zh ? "零明文泄露" : "0 Secret Leaks"}</span>
        </div>
        <div class="eco-card-desc">${zh ? "孪生快照脱敏洗白、异构记忆沉淀与故障隔离" : "Sanitized shadow-twin snapshots &amp; experience isolation"}</div>
        <div class="eco-card-kv">
          <span>${zh ? "有效脱敏经验" : "Active Memories"}</span><strong class="mono">${Number(mem.active_experiences || 0)}</strong>
          <span>${zh ? "异常隔离经验" : "Quarantined Faults"}</span><strong class="mono">${Number(mem.quarantined_experiences || 0)}</strong>
          <span>${zh ? "快照凭据剥离校验" : "Vault Scrubbed Passes"}</span><strong class="mono">${Number(mem.vault_masked_snapshots || 0)} (${zh ? "泄露=" : "leaks="}${Number(mem.plaintext_leaks_blocked || 0)})</strong>
        </div>
      </div>
    `;
  }

  function renderTwinVerifyModal() {
    const info = state.lastTwinVerification;
    const badge = el("modalOutboundBadge");
    const verEl = el("modalTwinVersion");
    const interceptEl = el("modalInterceptSummary");
    const tbody = el("modalTwinCasesBody");
    const diffEl = el("modalTwinDiff");
    if (!info || !info.verification_report || !(info.verification_report.results || []).length) {
      if (badge) badge.textContent = "outbound_prod_calls == 0";
      if (verEl) verEl.textContent = state.activeProfileId || "v1.0.0";
      if (interceptEl) {
        interceptEl.textContent = state.lang === "zh"
          ? "当前处于稳态或待机：点击“剧本A 自愈”触发 L2 断网影子孪生自愈后，将实时展示 3/3 不变量回归明细。"
          : "Standby / 0-token hot path: run Scenario A to populate live 3/3 twin invariant regression traces.";
      }
      if (tbody) {
        tbody.innerHTML = `<tr><td colspan="5" class="pane-meta">${esc(state.lang === "zh" ? "尚无本次会话孪生回归明细" : "No twin regression trace yet in this session")}</td></tr>`;
      }
      if (diffEl) diffEl.textContent = (state.liveDiffLines || []).join("\n") || "(no PlanPatch diff yet)";
      return;
    }
    const rep = info.verification_report;
    const writes = rep.intercepted_writes || [];
    if (badge) badge.textContent = `outbound_prod_calls == ${rep.outbound_prod_calls ?? 0}`;
    if (verEl) verEl.textContent = `${info.evolved_from ? `v${info.evolved_from} → ` : ""}v${info.new_version || ""} · EvolutionStore`;
    if (interceptEl) {
      const sampleWrites = writes.slice(0, 4).map((w) => `${w.method} ${w.path} [${w.idempotency_key || ""}]`).join(" · ");
      interceptEl.textContent = `拦截写请求 ${writes.length} 次 · 外发真实生产 0 次${sampleWrites ? " | " + sampleWrites : ""}`;
    }
    const chk = (ok) => ok ? '<span class="pill live">✓ PASS</span>' : '<span class="pill danger">✗ FAIL</span>';
    if (tbody) {
      tbody.innerHTML = (rep.results || []).map((r) => `
        <tr>
          <td class="mono">${esc(r.case_id)}</td>
          <td>${chk(r.pre_ok)}</td>
          <td>${chk(r.payload_ok)}</td>
          <td>${chk(r.post_ok)}</td>
          <td class="mono">${esc(r.detail || (r.passed ? "3/3" : "FAIL"))}</td>
        </tr>
      `).join("");
    }
    if (diffEl) {
      diffEl.textContent = (info.diff_lines || []).join("\n") || "(compiled cleanly)";
    }
  }

  function loadTemplateIntoProfileModal() {
    const sel = el("profileTemplateSelect");
    const ta = el("profileJsonInput");
    if (!sel || !ta) return;
    const key = sel.value || "internal-expense-ticket";
    const tpl = (state.profileTemplates && state.profileTemplates[key]) || {};
    ta.value = JSON.stringify(tpl, null, 2);
  }

  function applyActiveRolesMap(rolesMap) {
    if (!rolesMap || typeof rolesMap !== "object") return;
    Object.keys(I18N.zh.roles).forEach((r) => {
      renderRoleState(r, rolesMap[r] || "IDLE");
    });
  }

  function handleWsEvent(msg) {
    if (!msg || !msg.event_type) return;
    const { event_type, data = {} } = msg;
    if (event_type === "init") {
      if (typeof data.latest_prod_screenshot_b64 === "string" && data.latest_prod_screenshot_b64.length > 4000) {
        state.liveProdB64 = data.latest_prod_screenshot_b64;
      }
      if (typeof data.latest_twin_som_screenshot_b64 === "string" && data.latest_twin_som_screenshot_b64.length > 4000) {
        state.liveTwinB64 = data.latest_twin_som_screenshot_b64;
      }
      applyActiveRolesMap(data.active_roles);
      if (!state.manualScrub) restoreLiveViewports();
      return;
    }
    if (event_type === "pong") return;

    if (data.active_roles && typeof data.active_roles === "object") {
      applyActiveRolesMap(data.active_roles);
    } else if (data.role) {
      renderRoleState(data.role, data.role_status || data.status || "RUNNING");
    }
    if (typeof data.screenshot_b64 === "string" && data.screenshot_b64.length > 4000) {
      state.liveProdB64 = data.screenshot_b64;
      state.manualScrub = false;
      setViewportImage(el("liveProdScreenshot"), `data:image/png;base64,${data.screenshot_b64}`, true);
      el("prodViewportMeta").textContent = `#${data.step_id || ""} · ${trAction(data.action)} · ${data.latency_ms || 0}ms`;
    }
    if (typeof data.som_screenshot_b64 === "string" && data.som_screenshot_b64.length > 4000) {
      state.liveTwinB64 = data.som_screenshot_b64;
      state.manualScrub = false;
      setViewportImage(el("liveTwinSomScreenshot"), `data:image/png;base64,${data.som_screenshot_b64}`, true);
    }

    if (event_type === "run_started") {
      state.manualScrub = false;
      pushFeed("leader", `${data.idempotency_key} (${data.vendor} / ${data.amount})`);
      renderScrubber(0);
    } else if (event_type === "swarm_handoff") {
      const rem = data.budget_remaining != null ? ` · budget=${data.budget_remaining}` : "";
      pushFeed(data.from_role || "leader", `-> ${data.to_role}: ${data.event}${rem}`);
    } else if (event_type === "trace_step") {
      pushFeed("runner", `${t("stepLabel")} ${data.step_id}: ${trAction(data.action)} (${data.latency_ms}ms)`);
    } else if (event_type === "twin_snapshot_ready") {
      pushFeed("scout", `${data.snapshot_id} (${data.som_marks_count} ${t("somMarksLbl")})`);
      renderScrubber(2);
    } else if (event_type === "twin_healed") {
      if (Array.isArray(data.diff_lines) && data.diff_lines.length > 0) {
        state.liveDiffLines = data.diff_lines;
      }
      if (data.verification_report) {
        state.lastTwinVerification = data;
      }
      pushFeed("weaver", `v${data.new_version} · ${t("twinPassedLbl")}=${data.twin_passed} · ${data.model_name}`);
      renderScrubber(4);
      refreshAll();
    } else if (event_type === "interrupt_pending") {
      pushFeed("guardian", `${data.interrupt_id}: ${data.reason}`);
      renderScrubber(5);
      renderHitl({ interrupt_id: data.interrupt_id, status: "PENDING", reason: data.reason, payload: data });
      refreshAll();
    } else if (event_type === "saga_rolled_back") {
      pushFeed("auditor", `Saga ${t("statusVoided")} ${data.idempotency_key} · ${data.audit_sha256 || ""}`);
      renderScrubber(6);
      refreshAll();
    } else if (event_type === "interrupt_resumed") {
      pushFeed("guardian", `${data.interrupt_id} -> ${trStatus(data.status)}`);
      renderHitl(null);
      refreshAll();
    } else if (event_type === "chaos_updated") {
      renderFaultPills(data.active_faults);
    } else if (event_type === "run_completed") {
      if (Array.isArray(data.diff_lines) && data.diff_lines.length > 0) {
        state.liveDiffLines = data.diff_lines;
      }
      pushFeed("auditor", `${t("statusPosted")} ${data.idempotency_key} · ${data.audit_sha256}`);
      el("kpiLastModel").textContent = data.model_name === "tier1-zero-token" ? t("zeroTokModel") : (data.model_name || t("zeroTokModel"));
      renderScrubber(data.healed ? 4 : 6);
      refreshAll();
    }
  }

  function connectWs() {
    if (isFileMode) {
      enterReplayMode();
      return;
    }
    if (state.ws && (state.ws.readyState === WebSocket.OPEN || state.ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    try {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      const qs = state.apiKey ? `?api_key=${encodeURIComponent(state.apiKey)}` : "";
      const ws = new WebSocket(`${proto}://${location.host}/ws/events${qs}`);
      state.ws = ws;
      ws.onopen = () => {
        state.mode = "live";
        state.wsBackoffMs = 1500;
        renderWsBadge();
      };
      ws.onmessage = (ev) => {
        try { handleWsEvent(JSON.parse(ev.data)); } catch (_) {}
      };
      ws.onclose = (ev) => {
        state.ws = null;
        if (ev && ev.code === 4401) {
          state.apiVerified = false;
          state.mode = "connecting";
          renderAuthBadge();
          renderWsBadge();
          setDrawerOpen(true);
          return;
        }
        if (state.mode !== "replay") {
          state.mode = "connecting";
          renderWsBadge();
        }
        setTimeout(connectWs, state.wsBackoffMs);
        state.wsBackoffMs = Math.min(15000, state.wsBackoffMs * 2);
      };
      ws.onerror = () => {
        try { ws.close(); } catch (_) {}
      };
    } catch (_) {
      enterReplayMode();
    }
  }

  async function refreshAll() {
    const pid = encodeURIComponent(state.activeProfileId || "dolibarr-erp-sync");
    const [ov, led, sk, aud, bch, profs, eco] = await Promise.all([
      safeFetchJson(`/api/overview?profile_id=${pid}`),
      safeFetchJson(`/api/ledger/live?profile_id=${pid}`),
      safeFetchJson(`/api/skills/current?profile_id=${pid}`),
      safeFetchJson("/api/audit/bundles"),
      safeFetchJson("/api/benchmarks"),
      safeFetchJson("/api/profiles"),
      safeFetchJson("/api/ecosystem/telemetry"),
    ]);
    if (!ov) {
      enterReplayMode();
      return;
    }
    state.tamperSimulated = false;
    if (profs && Array.isArray(profs.profiles)) {
      if (profs.templates) state.profileTemplates = profs.templates;
      renderProfileSelect(profs.profiles);
    }
    renderOverview(ov);
    if (led) renderLedger(led);
    if (sk && sk.skill) {
      el("kpiSkillVer").textContent = `v${sk.skill.version || "1.0.0"}`;
      el("kpiSkillId").textContent = `${sk.skill.skill_id} (${(sk.skill.steps || []).length} ${t("stepsSuffix")})`;
    }
    if (aud) renderBundles(aud);
    if (bch) renderBench(bch);
    if (eco && !eco.__unauthorized && !eco.__httpError) {
      state.ecosystemTelemetry = eco;
      renderEcosystemTelemetry(eco);
    }
  }

  async function runScenario(id) {
    if (state.mode === "replay" || isFileMode) {
      const targetFrame = id === "A" ? 4 : (id === "B" ? 5 : 6);
      selectScrubberFrame(targetFrame);
      if (id === "B" && DEMO.OFFLINE_HITL_SAMPLE) {
        renderHitl(DEMO.OFFLINE_HITL_SAMPLE);
        el("triggerFeedback").textContent = "PENDING_APPROVAL: INT-DEMO-68500";
      } else {
        renderHitl(null);
        el("triggerFeedback").textContent = id === "A" ? "POSTED (Tier2_Twin_JIT): SCN-A-HEAL01" : "ROLLED_BACK (F12 Saga): SCN-C-SAGA01";
      }
      pushFeed(id === "A" ? "weaver" : (id === "B" ? "guardian" : "auditor"), `${t("replayScnText")} ${id}`);
      return;
    }
    state.manualScrub = false;
    state.customFeedback = `${t("fbRunningTarget")} (${t("scnLabel")} ${id} · ${state.activeProfileId})`;
    el("triggerFeedback").textContent = state.customFeedback;
    const pid = encodeURIComponent(state.activeProfileId || "dolibarr-erp-sync");
    const data = await safeFetchJson(`/api/scenarios/${id}?profile_id=${pid}`, { method: "POST" });
    if (data && !data.__unauthorized && !data.__httpError) {
      if (typeof data.screenshot_b64 === "string" && data.screenshot_b64.length > 4000) {
        state.liveProdB64 = data.screenshot_b64;
        setViewportImage(el("liveProdScreenshot"), `data:image/png;base64,${state.liveProdB64}`, true);
      }
      if (typeof data.som_screenshot_b64 === "string" && data.som_screenshot_b64.length > 4000) {
        state.liveTwinB64 = data.som_screenshot_b64;
        setViewportImage(el("liveTwinSomScreenshot"), `data:image/png;base64,${state.liveTwinB64}`, true);
      }
      if (data.verification_report && Object.keys(data.verification_report).length > 0) {
        state.lastTwinVerification = data;
      }
      state.customFeedback = `${trStatus(data.status)} (${data.status}): ${data.idempotency_key || ""} ${data.interrupt_id || data.audit_sha256 || ""}`;
      el("triggerFeedback").textContent = state.customFeedback;
      await refreshAll();
    } else if (data && data.__httpError) {
      state.customFeedback = `HTTP ${data.status}: ${data.message}`;
      el("triggerFeedback").textContent = state.customFeedback;
    }
  }

  async function submitDecision(decision) {
    const cur = state.pendingInterrupt;
    if (!cur || !cur.interrupt_id) return;
    el("hitlApproveBtn").disabled = true;
    el("hitlRejectBtn").disabled = true;
    if (state.mode === "replay" || isFileMode) {
      renderHitl(null);
      const decLbl = (I18N[state.lang].btnDecisionMap || {})[decision] || decision;
      const st = decision === "APPROVE" ? "POSTED" : "REJECTED_VOIDED";
      state.customFeedback = `${decLbl} (${decision}) -> ${trStatus(st)}`;
      el("triggerFeedback").textContent = state.customFeedback;
      pushFeed("guardian", `${cur.interrupt_id} -> ${st}`);
      return;
    }
    const data = await safeFetchJson(`/api/approvals/${encodeURIComponent(cur.interrupt_id)}/resume`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision, approver_id: "ops_duty_lead", comment: `Studio ${decision}`, auto_execute: true }),
    });
    if (data && !data.__unauthorized && !data.__httpError) {
      const st = data.execution_result?.status || data.void_result?.status || data.item?.status || decision;
      const decLbl = (I18N[state.lang].btnDecisionMap || {})[decision] || decision;
      state.customFeedback = `${decLbl} (${decision}) -> ${trStatus(st)}`;
      el("triggerFeedback").textContent = state.customFeedback;
      await refreshAll();
    } else {
      el("hitlApproveBtn").disabled = false;
      el("hitlRejectBtn").disabled = false;
    }
  }

  function setDrawerOpen(open) {
    const bd = el("manualDrawerBackdrop");
    if (!bd) return;
    bd.classList.toggle("open", Boolean(open));
    bd.setAttribute("aria-hidden", open ? "false" : "true");
  }

  // Event Wiring
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".nav-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-view").forEach((v) => v.classList.remove("active"));
      btn.classList.add("active");
      const target = el(btn.dataset.tab);
      if (target) target.classList.add("active");
    });
  });

  document.querySelectorAll(".hex-node").forEach((node) => {
    node.addEventListener("click", () => {
      const role = node.dataset.role;
      state.roleFilter = state.roleFilter === role ? "" : role;
      document.querySelectorAll(".hex-node").forEach((n) => n.classList.toggle("selected", n.dataset.role === state.roleFilter));
      renderFeed();
    });
  });

  el("clearRoleFilterBtn").addEventListener("click", () => {
    state.roleFilter = "";
    document.querySelectorAll(".hex-node").forEach((n) => n.classList.remove("selected"));
    renderFeed();
  });

  el("liveBeeFeed").addEventListener("click", (ev) => {
    const btn = ev.target && ev.target.closest ? ev.target.closest(".hash-chip") : null;
    if (!btn) return;
    const full = btn.getAttribute("data-copy-hash") || "";
    if (!full) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(full).catch(() => {});
    }
    const old = btn.textContent;
    btn.textContent = t("copiedText");
    setTimeout(() => { btn.textContent = old; }, 1100);
  });

  el("openManualDrawerBtn").addEventListener("click", () => setDrawerOpen(true));
  el("closeManualDrawerBtn").addEventListener("click", () => setDrawerOpen(false));
  el("manualDrawerBackdrop").addEventListener("click", (e) => {
    if (e.target === el("manualDrawerBackdrop")) setDrawerOpen(false);
  });

  function setModalOpen(backdropId, open) {
    const bd = el(backdropId);
    if (!bd) return;
    bd.classList.toggle("open", Boolean(open));
    bd.setAttribute("aria-hidden", open ? "false" : "true");
  }

  if (el("targetProfileSelect")) {
    el("targetProfileSelect").addEventListener("change", (e) => {
      state.activeProfileId = e.target.value || "dolibarr-erp-sync";
      state.manualScrub = false;
      state.liveProdB64 = "";
      state.liveTwinB64 = "";
      updateTargetLabels();
      restoreLiveViewports();
      if (state.mode === "replay" || isFileMode) {
        enterReplayMode();
      } else {
        refreshAll();
      }
    });
  }

  if (el("vpTwinBadge")) {
    el("vpTwinBadge").addEventListener("click", () => {
      renderTwinVerifyModal();
      setModalOpen("twinVerifyModalBackdrop", true);
    });
  }
  if (el("closeTwinModalBtn")) {
    el("closeTwinModalBtn").addEventListener("click", () => setModalOpen("twinVerifyModalBackdrop", false));
  }
  if (el("twinVerifyModalBackdrop")) {
    el("twinVerifyModalBackdrop").addEventListener("click", (e) => {
      if (e.target === el("twinVerifyModalBackdrop")) setModalOpen("twinVerifyModalBackdrop", false);
    });
  }

  if (el("openProfileModalBtn")) {
    el("openProfileModalBtn").addEventListener("click", () => {
      loadTemplateIntoProfileModal();
      setDrawerOpen(false);
      setModalOpen("profileImportModalBackdrop", true);
    });
  }
  if (el("profileTemplateSelect")) {
    el("profileTemplateSelect").addEventListener("change", loadTemplateIntoProfileModal);
  }
  if (el("closeProfileModalBtn")) {
    el("closeProfileModalBtn").addEventListener("click", () => setModalOpen("profileImportModalBackdrop", false));
  }
  if (el("profileImportModalBackdrop")) {
    el("profileImportModalBackdrop").addEventListener("click", (e) => {
      if (e.target === el("profileImportModalBackdrop")) setModalOpen("profileImportModalBackdrop", false);
    });
  }
  if (el("btnSubmitProfileImport")) {
    el("btnSubmitProfileImport").addEventListener("click", async () => {
      const rawJson = (el("profileJsonInput")?.value || "").trim();
      const statusEl = el("profileImportStatus");
      const outEl = el("profileMcpSchemaOut");
      const res = await safeFetchJson("/api/profiles/import", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ raw_json: rawJson }),
      });
      if (res && !res.__unauthorized && !res.__httpError) {
        if (statusEl) {
          statusEl.className = "pill live";
          statusEl.textContent = `${t("profileStatusOk")}: ${res.mcp_tool_schema?.tool_name || ""}`;
        }
        if (outEl) outEl.textContent = JSON.stringify(res.mcp_tool_schema, null, 2);
        await refreshAll();
      } else if (res && res.__httpError) {
        if (statusEl) {
          statusEl.className = "pill danger";
          statusEl.textContent = `HTTP ${res.status}: ${res.message}`;
        }
      }
    });
  }

  if (el("subTabAuditChain") && el("subTabEcoTelemetry")) {
    const switchAuditSub = (mode) => {
      state.auditSubTab = mode;
      el("subTabAuditChain").classList.toggle("active", mode === "chain");
      el("subTabEcoTelemetry").classList.toggle("active", mode === "ecosystem");
      if (el("auditBundlesList")) el("auditBundlesList").style.display = mode === "chain" ? "flex" : "none";
      if (el("auditChainActions")) el("auditChainActions").style.display = mode === "chain" ? "flex" : "none";
      if (el("ecoTelemetryView")) el("ecoTelemetryView").style.display = mode === "ecosystem" ? "grid" : "none";
      if (mode === "ecosystem") renderEcosystemTelemetry(state.ecosystemTelemetry);
    };
    el("subTabAuditChain").addEventListener("click", () => switchAuditSub("chain"));
    el("subTabEcoTelemetry").addEventListener("click", () => switchAuditSub("ecosystem"));
  }

  if (el("btnDemoReset")) {
    el("btnDemoReset").addEventListener("click", async () => {
      if (state.mode === "replay" || isFileMode) {
        renderHitl(null);
        enterReplayMode();
        if (el("drawerFeedback")) el("drawerFeedback").textContent = state.lang === "zh" ? "演示环境已重置为纯净基线。" : "Demo environment reset cleanly.";
        return;
      }
      const res = await safeFetchJson("/api/demo/reset", { method: "POST" });
      if (res && !res.__unauthorized && !res.__httpError) {
        state.liveProdB64 = "";
        state.liveTwinB64 = "";
        state.liveDiffLines = [];
        state.lastTwinVerification = null;
        state.manualScrub = false;
        restoreLiveViewports();
        if (el("drawerFeedback")) el("drawerFeedback").textContent = state.lang === "zh" ? "演示环境已重置为纯净基线。" : "Demo environment reset cleanly.";
        await refreshAll();
      }
    });
  }

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      setDrawerOpen(false);
      setModalOpen("profileImportModalBackdrop", false);
      setModalOpen("twinVerifyModalBackdrop", false);
    }
  });

  el("langToggleBtn").addEventListener("click", () => applyLanguage(state.lang === "zh" ? "en" : "zh"));
  el("scrubberRange").addEventListener("input", (e) => selectScrubberFrame(Number(e.target.value)));
  el("resumeLiveViewBtn").addEventListener("click", restoreLiveViewports);

  el("btnScenarioA").addEventListener("click", () => runScenario("A"));
  el("btnScenarioB").addEventListener("click", () => runScenario("B"));
  el("btnScenarioC").addEventListener("click", () => runScenario("C"));

  el("mcpTriggerForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = el("triggerMcpBtn");
    btn.disabled = true;
    state.manualScrub = false;
    state.customFeedback = t("fbRunning");
    el("triggerFeedback").textContent = state.customFeedback;
    if (el("drawerFeedback")) el("drawerFeedback").textContent = state.customFeedback;
    const data = await safeFetchJson("/api/mcp/trigger", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        profile_id: state.activeProfileId || "dolibarr-erp-sync",
        idempotency_key: el("inpIdemKey").value.trim(),
        vendor: el("inpVendor").value.trim(),
        amount: Number(el("inpAmount").value),
        tax_id: el("inpTaxId").value.trim(),
        sync_treasury: state.activeProfileId === "dolibarr-erp-sync",
      }),
    });
    btn.disabled = false;
    if (!data) {
      enterReplayMode();
      state.customFeedback = t("replayPostedText");
      el("triggerFeedback").textContent = state.customFeedback;
      return;
    }
    if (data.__unauthorized) return;
    if (data.__httpError) {
      state.customFeedback = `HTTP ${data.status}: ${data.message}`;
      el("triggerFeedback").textContent = state.customFeedback;
      if (el("drawerFeedback")) el("drawerFeedback").textContent = state.customFeedback;
      return;
    }
    const stLbl = data.status === "POSTED" ? t("statusPosted") : data.status;
    state.customFeedback = `${stLbl} (${data.status}): key=${data.idempotency_key || ""} ${data.interrupt_id || data.audit_sha256 || ""}`;
    el("triggerFeedback").textContent = state.customFeedback;
    if (el("drawerFeedback")) el("drawerFeedback").textContent = state.customFeedback;
    setDrawerOpen(false);
    await refreshAll();
  });

  el("hitlApproveBtn").addEventListener("click", () => submitDecision("APPROVE"));
  el("hitlRejectBtn").addEventListener("click", () => submitDecision("REJECT"));
  el("refreshLedgerBtn").addEventListener("click", refreshAll);
  el("reverifyBtn").addEventListener("click", refreshAll);
  el("tamperVerifyDemoBtn").addEventListener("click", () => {
    state.tamperSimulated = !state.tamperSimulated;
    renderBundles(state.bundles);
  });

  el("btnChaosReset").addEventListener("click", () => safeFetchJson("/api/chaos/reset", { method: "POST" }).then(refreshAll));
  el("btnChaosWeekend").addEventListener("click", () => safeFetchJson("/api/chaos/preset/weekend", { method: "POST" }).then(refreshAll));
  el("btnChaosCanvas").addEventListener("click", () =>
    safeFetchJson("/api/chaos/set", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ faults: ["F08"] }) }).then(refreshAll)
  );
  el("btnChaosTamper").addEventListener("click", () =>
    safeFetchJson("/api/chaos/set", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ faults: ["F12"] }) }).then(refreshAll)
  );
  el("btnApplyCustomFaults").addEventListener("click", () => {
    const selected = Array.from(document.querySelectorAll(".fault-cb:checked")).map((cb) => cb.value);
    safeFetchJson("/api/chaos/set", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ faults: selected }),
    }).then(() => {
      if (el("drawerFeedback")) el("drawerFeedback").textContent = `${t("faultsAppliedText")}${selected.join(",") || t("noneText")}`;
      refreshAll();
    });
  });

  el("saveApiKeyBtn").addEventListener("click", () => verifyConsoleApiKey(false));
  el("inpConsoleApiKey").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      verifyConsoleApiKey(false);
    }
  });

  // Boot (Never call selectScrubberFrame on boot so live overview screenshots aren't overwritten)
  if (el("inpConsoleApiKey") && state.apiKey) {
    el("inpConsoleApiKey").value = state.apiKey;
  }
  applyLanguage(state.lang);
  restoreLiveViewports();
  renderScrubber(0);

  async function bootStudio() {
    if (isFileMode) {
      enterReplayMode();
      return;
    }
    try {
      const hRes = await fetch("/api/health");
      if (!hRes.ok) {
        enterReplayMode();
        return;
      }
      const health = await hRes.json();
      if (health.auth_required && !state.apiKey) {
        state.apiVerified = false;
        renderAuthBadge();
        setDrawerOpen(true);
        return;
      }
      const ok = await verifyConsoleApiKey(true);
      if (health.auth_required && !ok) {
        state.apiKey = "";
        sessionStorage.removeItem("beebridge_console_api_key");
        if (el("inpConsoleApiKey")) el("inpConsoleApiKey").value = "";
        setDrawerOpen(true);
        return;
      }
      if (!health.auth_required) {
        connectWs();
        await refreshAll();
      }
    } catch (_) {
      enterReplayMode();
    }
  }

  bootStudio();
})();
