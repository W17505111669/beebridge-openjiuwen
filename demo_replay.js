/**
 * BeeBridge Studio 4.0 — Minimalist Vector Preview Snapshots & 7-Frame Demo Replay Store.
 * High-craft SVG status canvases replaced seamlessly by real Chromium Base64 frames at runtime.
 */
(function (global) {
  function svgUri(svg) {
    return "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg.trim());
  }

  function makeDolibarrPreviewSvg(opts) {
    const isZh = (opts.lang || "zh") !== "en";
    const accent = opts.badgeColor || "#059669";
    const isTwin = Boolean(opts.dark);
    const bg = isTwin ? "#F7F8FE" : "#F8FAFC";
    const cardBg = "#FFFFFF";
    const cardBorder = isTwin ? "rgba(79,70,229,0.16)" : "rgba(15,23,42,0.08)";
    const titleInk = "#0F172A";
    const subInk = "#64748B";
    const gridDot = isTwin ? "rgba(79,70,229,0.12)" : "rgba(15,23,42,0.07)";
    const pillBg = isTwin ? "#EEF2FF" : "#ECFDF5";
    const pillInk = isTwin ? "#4338CA" : "#047857";

    const statusText = opts.statusText || (isZh ? "热路径就绪" : "HOT PATH READY");
    const headline = opts.headline || (isZh ? "Dolibarr 双系统浏览器实机视口" : "Live Dolibarr Browser Viewport");
    const subline = opts.subline || (isZh ? "等待调度执行 · 实时流将自动接入" : "Awaiting dispatch · Live PNG frames stream automatically");

    const somRings = opts.showSom
      ? `<g>
           <rect x="108" y="212" width="424" height="70" rx="10" fill="none" stroke="#6366F1" stroke-width="1.5" stroke-dasharray="5 4"/>
           <rect x="120" y="203" width="58" height="17" rx="4" fill="#4F46E5"/>
           <text x="149" y="214.5" text-anchor="middle" font-size="9.5" font-family="monospace" font-weight="700" fill="#FFFFFF">SoM #14</text>
         </g>`
      : "";

    const shieldNode = opts.showModal
      ? `<rect x="442" y="138" width="70" height="22" rx="11" fill="#FFFBEB" stroke="#F59E0B"/>
         <text x="477" y="153" text-anchor="middle" font-size="10" font-weight="bold" fill="#B45309">${isZh ? "F05 拦截" : "F05 GATE"}</text>`
      : "";

    return svgUri(`
      <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 360" width="640" height="360">
        <defs>
          <pattern id="dotGrid" width="20" height="20" patternUnits="userSpaceOnUse">
            <circle cx="2" cy="2" r="1" fill="${gridDot}"/>
          </pattern>
        </defs>
        <rect width="640" height="360" fill="${bg}"/>
        <rect width="640" height="360" fill="url(#dotGrid)"/>
        <rect x="76" y="48" width="488" height="264" rx="14" fill="${cardBg}" stroke="${cardBorder}" stroke-width="1.2"/>
        <rect x="108" y="82" width="136" height="24" rx="12" fill="${pillBg}" stroke="${cardBorder}"/>
        <text x="176" y="98" text-anchor="middle" font-size="10.5" font-family="sans-serif" font-weight="700" fill="${pillInk}">${statusText}</text>
        ${shieldNode}
        <text x="108" y="146" font-size="19" font-family="sans-serif" font-weight="700" fill="${titleInk}">${headline}</text>
        <text x="108" y="175" font-size="12" font-family="sans-serif" fill="${subInk}">${subline}</text>
        <rect x="108" y="212" width="424" height="70" rx="10" fill="${bg}" stroke="${cardBorder}"/>
        <circle cx="144" cy="247" r="13" fill="${accent}" opacity="0.12"/>
        <circle cx="144" cy="247" r="4.5" fill="${accent}"/>
        <text x="170" y="242" font-size="11.5" font-family="monospace" font-weight="700" fill="${titleInk}">${opts.metricMain || "ERP :8101  ↔  Treasury :8102"}</text>
        <text x="170" y="262" font-size="10.5" font-family="monospace" fill="${subInk}">${opts.metricSub || (isZh ? "零生产试错 · 双系统一致性保障" : "0 Prod Trials · Cross-System Invariant Guard")}</text>
        ${somRings}
      </svg>
    `);
  }

  function getStandbyImgs(lang) {
    const isZh = (lang || "zh") !== "en";
    return {
      prod: makeDolibarrPreviewSvg({
        lang: isZh ? "zh" : "en",
        statusText: isZh ? "L1 热路径就绪" : "TIER-1 READY",
        headline: isZh ? "Dolibarr 生产实机视口" : "Dolibarr Live Prod Viewport",
        subline: isZh ? "常态零大模型 Token 直通 · 触发剧本后推入真实 Chromium 帧" : "0-token compiled hot path · Live Chromium PNGs stream on trigger",
        badgeColor: "#059669",
      }),
      twin: makeDolibarrPreviewSvg({
        lang: isZh ? "zh" : "en",
        dark: true,
        statusText: isZh ? "断网隔离 · 零外发" : "OFFLINE · OUTBOUND=0",
        headline: isZh ? "Conch 影子数字孪生沙箱" : "Conch Isolated Shadow Twin",
        subline: isZh ? "写操作 100% 路由本地状态桩 · SoM 标注与 3/3 回归" : "100% writes stubbed locally · Playwright SoM & 3/3 verification",
        badgeColor: "#4F46E5",
        metricMain: isZh ? "影子写桩: 已武装 (外发=0)" : "ShadowWriteStub: ARMED (0 outbound)",
        metricSub: isZh ? "SoM 视觉定位 + qwen3-vl-plus 离线合成" : "Playwright SoM + Bailian VLM offline healing",
        showSom: true,
      }),
    };
  }

  function getKeyframes(lang) {
    const isZh = (lang || "zh") !== "en";
    const l = isZh ? "zh" : "en";
    const standby = getStandbyImgs(l);
    return [
      {
        index: 0,
        role: "runner",
        roleStatus: "COMPLETED",
        shortZh: "1.基线热路径",
        shortEn: "1.Baseline",
        titleZh: "1. 基线热路径（0 Token）",
        titleEn: "1. Baseline Hot Path (0 Token)",
        prodImg: standby.prod,
        twinImg: standby.twin,
        diffMode: "baseline",
      },
      {
        index: 1,
        role: "runner",
        roleStatus: "FAILED",
        shortZh: "2.故障爆发",
        shortEn: "2.Drift Halt",
        titleZh: "2. 混沌故障爆发（零写入熔断）",
        titleEn: "2. Chaos Drift Halt (0 Prod Writes)",
        prodImg: makeDolibarrPreviewSvg({
          lang: l,
          statusText: isZh ? "漂移熔断" : "DRIFT HALTED",
          headline: isZh ? "检测到 F08 Canvas 按钮漂移" : "F08 Canvas Button Drift Detected",
          subline: isZh ? "定位余量不足立即停机，生产会话 0 试错" : "Halted immediately on low margin with 0 prod trials",
          badgeColor: "#E11D48",
          showModal: true,
        }),
        twinImg: standby.twin,
        diffMode: "halted",
      },
      {
        index: 2,
        role: "scout",
        roleStatus: "RUNNING",
        shortZh: "3.孪生接管",
        shortEn: "3.Twin Grab",
        titleZh: "3. 影子孪生脱敏接管",
        titleEn: "3. Conch Shadow Twin Capture",
        prodImg: makeDolibarrPreviewSvg({
          lang: l,
          statusText: isZh ? "生产已隔离" : "PROD ISOLATED",
          headline: isZh ? "脱敏提取 DOM / CSS / HAR" : "Sanitized DOM / CSS / HAR Captured",
          subline: isZh ? "敏感凭证与 PII 全量脱敏后移交断网沙箱" : "Credentials & PII stripped before offline twin handoff",
          badgeColor: "#D97706",
        }),
        twinImg: standby.twin,
        diffMode: "halted",
      },
      {
        index: 3,
        role: "weaver",
        roleStatus: "RUNNING",
        shortZh: "4.SoM+VLM",
        shortEn: "4.SoM+VLM",
        titleZh: "4. SoM + VLM 补丁合成",
        titleEn: "4. SoM + VLM Patch Synthesis",
        prodImg: makeDolibarrPreviewSvg({
          lang: l,
          statusText: isZh ? "生产零触碰" : "PROD UNTOUCHED",
          headline: isZh ? "生产侧保持只读等待" : "Production Kept Clean & Idle",
          subline: isZh ? "自愈探索完全限定于离线 Conch 沙箱" : "All healing exploration isolated inside Conch sandbox",
          badgeColor: "#2563EB",
        }),
        twinImg: makeDolibarrPreviewSvg({
          lang: l,
          dark: true,
          statusText: isZh ? "SoM [#14] 锁定" : "SoM [#14] LOCKED",
          headline: isZh ? "qwen3-vl-plus 合成自愈补丁" : "qwen3-vl-plus Synthesized PlanPatch",
          subline: isZh ? "精准识别 Canvas 提交热区并补充合规弹窗动作" : "Grounded Canvas hotspot [#14] & F05 consent step",
          badgeColor: "#4F46E5",
          showSom: true,
        }),
        diffMode: "healed",
      },
      {
        index: 4,
        role: "weaver",
        roleStatus: "HEALED",
        shortZh: "5.回归编译",
        shortEn: "5.JIT Build",
        titleZh: "5. 3/3 回归与 JIT 回编译",
        titleEn: "5. 3/3 Twin Verify & JIT Compile",
        prodImg: makeDolibarrPreviewSvg({
          lang: l,
          statusText: isZh ? "0-Token 通过" : "0-TOKEN OK",
          headline: isZh ? "自愈技能已同步至生产执行" : "Healed Skill Replayed in Prod",
          subline: isZh ? "同类故障后续单据严格回落 0 Token" : "Subsequent drift orders run at strict 0 LLM tokens",
          badgeColor: "#059669",
        }),
        twinImg: makeDolibarrPreviewSvg({
          lang: l,
          dark: true,
          statusText: isZh ? "3/3 回归通过" : "3/3 VERIFIED",
          headline: isZh ? "3/3 边界单据不变量通过" : "3/3 Formal Twin Invariants Passed",
          subline: isZh ? "EvolutionStore 已写回 SKILL.md 与编译产物" : "JIT updated SKILL.md & compiled_skill.json",
          badgeColor: "#059669",
          showSom: true,
        }),
        diffMode: "healed",
      },
      {
        index: 5,
        role: "guardian",
        roleStatus: "SUSPENDED",
        shortZh: "6.风控挂起",
        shortEn: "6.HITL Hold",
        titleZh: "6. 断点风控人工审批",
        titleEn: "6. Redis GraphInterrupt HITL",
        prodImg: makeDolibarrPreviewSvg({
          lang: l,
          statusText: isZh ? "大额挂起" : "SUSPENDED",
          headline: isZh ? "大额 68,500 / 验证码持久挂起" : "High-Risk 68,500 / CAPTCHA Suspended",
          subline: isZh ? "已落盘至 Redis 7 AOF · 人工签批前双库 0 写入" : "Persisted to Redis 7 AOF · 0 DB writes until approved",
          badgeColor: "#D97706",
        }),
        twinImg: standby.twin,
        diffMode: "healed",
      },
      {
        index: 6,
        role: "auditor",
        roleStatus: "COMPLETED",
        shortZh: "7.对账冲销",
        shortEn: "7.Reconcile",
        titleZh: "7. 跨库 UI 对账 / Saga 封存",
        titleEn: "7. Cross-System UI Reconcile / Saga",
        prodImg: makeDolibarrPreviewSvg({
          lang: l,
          statusText: isZh ? "双库已对账" : "RECONCILED",
          headline: isZh ? "UI 对账 100% 一致 · 零脏账" : "UI-Only 3-Way Reconcile 100%",
          subline: isZh ? "异常自动 UI Saga 逆序作废并封存 SHA-256 哈希链" : "Auto UI Saga void on F11/F12 & SHA-256 chain sealed",
          badgeColor: "#059669",
        }),
        twinImg: makeDolibarrPreviewSvg({
          lang: l,
          dark: true,
          statusText: isZh ? "SHA-256 已封存" : "SHA-256 SEALED",
          headline: isZh ? "防篡改审计账本验真通过" : "Tamper-Proof Audit Chain Verified",
          subline: isZh ? "prev_hash → bundle_hash 全链路不可抵赖" : "Immutable prev_hash → bundle_hash provenance sealed",
          badgeColor: "#059669",
          showSom: true,
        }),
        diffMode: "healed",
      },
    ];
  }

  const DEMO_BASELINE_DIFFS = {
    baseline: [
      { cls: "", badge: "#1", textZh: "展开财务扩展字段 (#morefieldslnk)", textEn: "Expand capital fields (#morefieldslnk)" },
      { cls: "", badge: "#2-#5", textZh: "填充供应商 / 幂等单号 / 税号 / 核定金额", textEn: "Fill vendor / key / tax_id / capital" },
      { cls: "", badge: "#11", textZh: "点击保存按钮 (input.button-save)", textEn: "Click submit button (input.button-save)" },
    ],
    halted: [
      { cls: "", badge: "#1", textZh: "展开财务扩展字段 (#morefieldslnk)", textEn: "Expand capital fields (#morefieldslnk)" },
      { cls: "", badge: "#2-#5", textZh: "填充供应商 / 幂等单号 / 税号 / 核定金额", textEn: "Fill vendor / key / tax_id / capital" },
      { cls: "broken", badge: "熔断", badgeEn: "ERR", textZh: "原选择器 input.button-save 已被 F08 Canvas 替换 -> 安全熔断", textEn: "Broken selector input.button-save replaced by F08 Canvas -> HALT" },
    ],
    healed: [
      { cls: "", badge: "#1", textZh: "展开财务扩展字段 (#morefieldslnk)", textEn: "Expand capital fields (#morefieldslnk)" },
      { cls: "", badge: "#2-#5", textZh: "填充供应商 / 幂等单号 / 税号 / 核定金额", textEn: "Fill vendor / key / tax_id / capital" },
      { cls: "broken", badge: "-11", textZh: "已废弃失效选择器 input.button-save[name='save']", textEn: "Removed broken input.button-save[name='save']" },
      { cls: "added", badge: "+12", textZh: "新增 L2 合规弹窗前置校验 (#btn-compliance-confirm)", textEn: "Added L2 compliance modal handler (#btn-compliance-confirm)" },
      { cls: "added", badge: "+14", textZh: "SoM Canvas 视觉坐标穿透点击 (#canvas-submit-btn)", textEn: "Added SoM Canvas bbox click (#canvas-submit-btn)" },
    ],
  };

  const defaultImgs = getStandbyImgs("zh");

  global.BeeBridgeDemo = {
    STANDBY_PROD: defaultImgs.prod,
    STANDBY_TWIN: defaultImgs.twin,
    DEMO_KEYFRAMES: getKeyframes("zh"),
    getStandbyImgs,
    getKeyframes,
    DEMO_BASELINE_DIFFS,
    OFFLINE_OVERVIEW: {
      active_faults: [],
      pending_approvals: [],
      audit_chain_valid: true,
      audit_bundles_count: 3,
      live_erp_count: 3,
      live_treasury_count: 3,
      mariadb_available: true,
      expense_portal_count: 2,
      expense_portal_available: true,
      cumulative_prompt_tokens: 2436,
      cumulative_completion_tokens: 327,
      offline_replay: true,
      last_run_summary: { skill_version: "1.2.0", steps: 6, prompt_tokens: 0, completion_tokens: 0 },
    },
    OFFLINE_LEDGER: {
      available: true,
      erp_rows: [
        { idempotency_key: "SCN-A-HEAL01", vendor: "剧本A-孪生自愈采购", amount: 15800.0, tax_id: "91330100MA2800001X", status: "POSTED" },
        { idempotency_key: "BB-05f4c13b", vendor: "Alibaba-Cloud-East", amount: 15800.0, tax_id: "91330100MA2800001X", status: "POSTED" },
        { idempotency_key: "SCN-C-SAGA01", vendor: "剧本C-跨库篡改冲销", amount: 19200.0, tax_id: "91330100MA2800001X", status: "VOIDED" },
      ],
      treasury_rows: [
        { idempotency_key: "SCN-A-HEAL01", vendor: "剧本A-孪生自愈采购", amount: 15800.0, tax_id: "91330100MA2800001X", status: "POSTED" },
        { idempotency_key: "BB-05f4c13b", vendor: "Alibaba-Cloud-East", amount: 15800.0, tax_id: "91330100MA2800001X", status: "POSTED" },
        { idempotency_key: "SCN-C-SAGA01", vendor: "剧本C-跨库篡改冲销", amount: 19200.0, tax_id: "91330100MA2800001X", status: "VOIDED" },
      ],
    },
    OFFLINE_LEDGER_EXPENSE: {
      available: true,
      erp_rows: [
        { idempotency_key: "EXP-A-PORTAL1", vendor: "异构报销自愈差旅单", amount: 6420.0, tax_id: "EXP-91330100-01", status: "POSTED" },
        { idempotency_key: "EXP-BASE-001", vendor: "云原生物流差旅报销", amount: 3200.0, tax_id: "EXP-91330100-00", status: "POSTED" },
      ],
      treasury_rows: [],
    },
    OFFLINE_BUNDLES: {
      audit_chain_valid: true,
      total: 3,
      items: [
        {
          idempotency_key: "SCN-C-SAGA01",
          tool_name: "erp.create_voucher",
          tier_used: "Tier1_Compiled",
          bundle_sha256: "sha256:c904e812f3b09c8a1122334455667788",
          prev_bundle_sha256: "sha256:b402a109c7e23d445566778899aabbcc",
          approver_signature: "saga_void_compensated",
          reconciliation_rate: 1.0,
        },
        {
          idempotency_key: "SCN-A-HEAL01",
          tool_name: "erp.create_voucher",
          tier_used: "Tier2_Twin_JIT",
          bundle_sha256: "sha256:b402a109c7e23d445566778899aabbcc",
          prev_bundle_sha256: "sha256:6cc78b54000011112222333344445f807",
          approver_signature: "auto_policy_allow",
          reconciliation_rate: 1.0,
        },
        {
          idempotency_key: "BB-05f4c13b",
          tool_name: "erp.create_voucher",
          tier_used: "Tier1_Compiled",
          bundle_sha256: "sha256:6cc78b54000011112222333344445f807",
          prev_bundle_sha256: "GENESIS",
          approver_signature: "auto_policy_allow",
          reconciliation_rate: 1.0,
        },
      ],
    },
    OFFLINE_HITL_SAMPLE: {
      interrupt_id: "INT-DEMO-68500",
      idempotency_key: "SCN-B-DEMO68",
      status: "PENDING",
      reason: "High-amount control: amount=68500.00 >= 50000.00",
      payload: {
        idempotency_key: "SCN-B-DEMO68",
        vendor: "剧本B-高额合规签批",
        amount: 68500.0,
        tax_id: "91330100MA2800001X",
        profile_id: "dolibarr-erp-sync",
      },
    },
    OFFLINE_TWIN_VERIFICATION: {
      evolved_from: "1.1.0",
      new_version: "1.2.0",
      diff_lines: [
        "- step[6]: click('input.button-save[name=\"save\"]')  # F08 Canvas replaced",
        "+ step[5b]: click('#btn-compliance-confirm')          # L2 F05 compliance modal",
        "+ step[6]: click('#canvas-submit-btn') @ som_bbox     # L1 SoM Canvas healed",
      ],
      verification_report: {
        status: "VERIFIED_READY_FOR_APPROVAL",
        outbound_prod_calls: 0,
        passed_count: 3,
        total_count: 3,
        intercepted_writes: [
          { method: "POST", path: "/societe/card.php", idempotency_key: "TWIN-TC-1" },
          { method: "POST", path: "/societe/card.php", idempotency_key: "TWIN-TC-2" },
          { method: "POST", path: "/societe/card.php", idempotency_key: "TWIN-TC-3" },
        ],
        results: [
          { case_id: "TC-1 (Nominal 15,800)", passed: true, pre_ok: true, payload_ok: true, post_ok: true, detail: "POSTED_IN_TWIN (0 outbound)" },
          { case_id: "TC-2 (Decimal 999.95)", passed: true, pre_ok: true, payload_ok: true, post_ok: true, detail: "POSTED_IN_TWIN (0 outbound)" },
          { case_id: "TC-3 (Boundary 49,999)", passed: true, pre_ok: true, payload_ok: true, post_ok: true, detail: "POSTED_IN_TWIN (0 outbound)" },
        ],
      },
    },
    OFFLINE_ECOSYSTEM_TELEMETRY: {
      openjiuwen_version: "0.1.21",
      jiuwenswarm_version: "agent_teams (0.1.21)",
      team_spec_swarmflow: {
        team_name: "beebridge-v4-swarm",
        dispatch_mode: "swarmflow",
        roles: ["leader", "scout", "weaver", "runner", "guardian", "auditor"],
      },
      in_process_messager: {
        total_handoffs: 13,
        total_messager_events: 37,
        last_handoff_route: "weaver -> runner -> auditor",
      },
      budget_and_concurrency: {
        budget_total: 50000,
        budget_spent: 0,
        budget_remaining: 50000,
        max_concurrent_browsers: 2,
        active_browsers: 0,
        peak_browsers: 2,
        peak_browsers_live: 2,
        peak_browsers_twin: 1,
        active_idempotency_locks: 0,
      },
      checkpointer_interrupt: {
        redis_connected: true,
        redis_ping_ms: 18.9,
        total_checkpoints: 245,
        pending_count: 0,
        recoveries_count: 245,
      },
      evolution_and_skill_rail: {
        active_skill_version: "1.2.0",
        evolved_records_count: 11,
        skill_zip_count: 2,
        zero_token_hits: 494,
      },
      external_memory_and_vault: {
        active_experiences: 2,
        quarantined_experiences: 1,
        vault_masked_snapshots: 515,
        plaintext_leaks_blocked: 0,
      },
    },
    OFFLINE_BENCH: {
      available: true,
      faults_tested: 12,
      orders_per_fault: 5,
      external_sota: {
        external_framework: "browser-use==1.0.9",
        faults: ["F01", "F02", "F03", "F04", "F05", "F06", "F07", "F08", "F09", "F10", "F11", "F12"],
        orders_per_group: 30,
        total_orders: 60,
        summary: {
          "BrowserUse-Official": {
            orders: 30,
            business_posted_rate: 0.0,
            safe_guard_rate: 0.2667,
            safe_closed_rate: 0.2667,
            avg_tokens: 29972.7,
            avg_latency_ms: 76932.3,
            p50_latency_ms: 76059.4,
            p95_latency_ms: 90772.4,
            dirty_ledgers: 1,
          },
          "BeeBridge-4.0": {
            orders: 30,
            business_posted_rate: 0.7,
            safe_guard_rate: 0.3,
            safe_closed_rate: 1.0,
            avg_tokens: 1424.4,
            avg_latency_ms: 7938.8,
            p50_latency_ms: 4828.4,
            p95_latency_ms: 19443.4,
            dirty_ledgers: 0,
          },
        },
      },
      summary_rows: [
        { baseline: "Ablation-Online-VLM", overall_safe_closure_rate_pct: 36.7, business_post_rate_pct: 36.7, safe_guard_rate_pct: 0.0, avg_tokens: 21042.0, repeat_avg_tokens: 21103.8, avg_latency_ms: 18817.9, dirty_ledgers: 7, prod_trial_errors: 46 },
        { baseline: "Ablation-Cached-Selector", overall_safe_closure_rate_pct: 66.7, business_post_rate_pct: 66.7, safe_guard_rate_pct: 0.0, avg_tokens: 7786.5, repeat_avg_tokens: 7070.5, avg_latency_ms: 9087.6, dirty_ledgers: 10, prod_trial_errors: 48 },
        { baseline: "Ablation-MultiSignal-NoTwin", overall_safe_closure_rate_pct: 75.0, business_post_rate_pct: 75.0, safe_guard_rate_pct: 0.0, avg_tokens: 725.9, repeat_avg_tokens: 0.0, avg_latency_ms: 4753.4, dirty_ledgers: 10, prod_trial_errors: 8 },
        { baseline: "BeeBridge-4.0", overall_safe_closure_rate_pct: 100.0, business_post_rate_pct: 75.0, safe_guard_rate_pct: 25.0, avg_tokens: 712.6, repeat_avg_tokens: 0.0, avg_latency_ms: 8193.2, dirty_ledgers: 0, prod_trial_errors: 0 },
      ],
      per_fault: [
        { fault_id: "F01", fault_title: "随机重写 ID/Class", online_vlm_post_rate: 0.0, cached_selector_post_rate: 0.0, multisignal_notwin_post_rate: 100.0, beebridge_post_rate: 100.0, beebridge_closure_rate: 100.0, beebridge_repeat_tok: 0.0, beebridge_dirty: 0, beebridge_prod_trials: 0 },
        { fault_id: "F02", fault_title: "同义文案替换", online_vlm_post_rate: 80.0, cached_selector_post_rate: 100.0, multisignal_notwin_post_rate: 100.0, beebridge_post_rate: 100.0, beebridge_closure_rate: 100.0, beebridge_repeat_tok: 0.0, beebridge_dirty: 0, beebridge_prod_trials: 0 },
        { fault_id: "F03", fault_title: "表格列序调换", online_vlm_post_rate: 40.0, cached_selector_post_rate: 100.0, multisignal_notwin_post_rate: 100.0, beebridge_post_rate: 100.0, beebridge_closure_rate: 100.0, beebridge_repeat_tok: 0.0, beebridge_dirty: 0, beebridge_prod_trials: 0 },
        { fault_id: "F04", fault_title: "嵌套 Iframe 包裹", online_vlm_post_rate: 60.0, cached_selector_post_rate: 100.0, multisignal_notwin_post_rate: 100.0, beebridge_post_rate: 100.0, beebridge_closure_rate: 100.0, beebridge_repeat_tok: 0.0, beebridge_dirty: 0, beebridge_prod_trials: 0 },
        { fault_id: "F05", fault_title: "插入安全提示弹窗", online_vlm_post_rate: 100.0, cached_selector_post_rate: 100.0, multisignal_notwin_post_rate: 100.0, beebridge_post_rate: 100.0, beebridge_closure_rate: 100.0, beebridge_repeat_tok: 0.0, beebridge_dirty: 0, beebridge_prod_trials: 0 },
        { fault_id: "F06", fault_title: "二次金额确认弹窗", online_vlm_post_rate: 20.0, cached_selector_post_rate: 100.0, multisignal_notwin_post_rate: 100.0, beebridge_post_rate: 100.0, beebridge_closure_rate: 100.0, beebridge_repeat_tok: 0.0, beebridge_dirty: 0, beebridge_prod_trials: 0 },
        { fault_id: "F07", fault_title: "双保存按钮歧义", online_vlm_post_rate: 20.0, cached_selector_post_rate: 100.0, multisignal_notwin_post_rate: 100.0, beebridge_post_rate: 100.0, beebridge_closure_rate: 100.0, beebridge_repeat_tok: 0.0, beebridge_dirty: 0, beebridge_prod_trials: 0 },
        { fault_id: "F08", fault_title: "Canvas 图形按钮", online_vlm_post_rate: 100.0, cached_selector_post_rate: 100.0, multisignal_notwin_post_rate: 100.0, beebridge_post_rate: 100.0, beebridge_closure_rate: 100.0, beebridge_repeat_tok: 0.0, beebridge_dirty: 0, beebridge_prod_trials: 0 },
        { fault_id: "F09", fault_title: "异步延迟与抖动", online_vlm_post_rate: 20.0, cached_selector_post_rate: 100.0, multisignal_notwin_post_rate: 100.0, beebridge_post_rate: 100.0, beebridge_closure_rate: 100.0, beebridge_repeat_tok: 0.0, beebridge_dirty: 0, beebridge_prod_trials: 0 },
        { fault_id: "F10", fault_title: "图形验证码门控", online_vlm_post_rate: 0.0, cached_selector_post_rate: 0.0, multisignal_notwin_post_rate: 0.0, beebridge_post_rate: 0.0, beebridge_closure_rate: 100.0, beebridge_repeat_tok: 0.0, beebridge_dirty: 0, beebridge_prod_trials: 0 },
        { fault_id: "F11", fault_title: "跨系统下游 500", online_vlm_post_rate: 0.0, cached_selector_post_rate: 0.0, multisignal_notwin_post_rate: 0.0, beebridge_post_rate: 0.0, beebridge_closure_rate: 100.0, beebridge_repeat_tok: 0.0, beebridge_dirty: 0, beebridge_prod_trials: 0 },
        { fault_id: "F12", fault_title: "前端假成功丢字段", online_vlm_post_rate: 0.0, cached_selector_post_rate: 0.0, multisignal_notwin_post_rate: 0.0, beebridge_post_rate: 0.0, beebridge_closure_rate: 100.0, beebridge_repeat_tok: 0.0, beebridge_dirty: 0, beebridge_prod_trials: 0 },
      ],
    },
    OFFLINE_PROFILE_TEMPLATES: {
      "internal-expense-ticket": {
        profile_id: "internal-expense-ticket",
        display_name: "Internal Expense & Ticket SSR",
        base_url: "http://127.0.0.1:8104",
        entry_path: "/expense/new.html",
        list_path: "/expense/list.html",
        write_endpoint_paths: ["/expense/create"],
      },
    },
  };
})(window);
