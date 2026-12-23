import React, { useState } from "react";
import { Activity, BarChart3, RefreshCw, ShieldAlert, ShieldCheck } from "lucide-react";
import { tr } from "../lib/i18n";
import type { AuditBundleItem, Lang } from "../types";

interface InsightsViewProps {
  lang: Lang;
  auditValid: boolean;
  auditTotal: number;
  bundles: AuditBundleItem[];
  ecosystem: Record<string, unknown> | null;
  benchmarks: Record<string, unknown> | null;
  onRefresh: () => Promise<void>;
}

export const InsightsView: React.FC<InsightsViewProps> = ({
  lang,
  auditValid,
  auditTotal,
  bundles,
  ecosystem,
  benchmarks,
  onRefresh,
}) => {
  const [subTab, setSubTab] = useState<"audit" | "ecosystem" | "bench">("audit");
  const [tamperSim, setTamperSim] = useState(false);

  const effectiveValid = auditValid && !tamperSim;
  const summaryRows = ((benchmarks?.summary_rows as Array<Record<string, unknown>>) ||
    Object.values((benchmarks?.summary as Record<string, Record<string, unknown>>) || {})) as Array<
    Record<string, unknown>
  >;
  const perFault = (benchmarks?.per_fault as Array<Record<string, unknown>>) || [];

  return (
    <div className="mx-auto max-w-6xl space-y-5 pb-12">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 bg-white px-5 py-3.5 shadow-xs">
        <div className="inline-flex rounded-xl bg-slate-100 p-1">
          <button
            type="button"
            onClick={() => setSubTab("audit")}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-medium transition ${
              subTab === "audit" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600"
            }`}
          >
            <ShieldCheck className="h-3.5 w-3.5" />
            {tr(lang, "SHA-256 审计账本", "SHA-256 Audit Ledger")}
          </button>
          <button
            type="button"
            onClick={() => setSubTab("ecosystem")}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-medium transition ${
              subTab === "ecosystem" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600"
            }`}
          >
            <Activity className="h-3.5 w-3.5" />
            {tr(lang, "openJiuwen 生态遥测", "openJiuwen Telemetry")}
          </button>
          <button
            type="button"
            onClick={() => setSubTab("bench")}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-medium transition ${
              subTab === "bench" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600"
            }`}
          >
            <BarChart3 className="h-3.5 w-3.5" />
            {tr(lang, "ChaosBench 基准对比", "ChaosBench Report")}
          </button>
        </div>

        <button
          type="button"
          onClick={onRefresh}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          {tr(lang, "刷新数据", "Refresh")}
        </button>
      </div>

      {subTab === "audit" && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 bg-white p-4 shadow-xs">
            <div className="flex items-center gap-2.5">
              {effectiveValid ? (
                <ShieldCheck className="h-5 w-5 text-emerald-600" />
              ) : (
                <ShieldAlert className="h-5 w-5 text-rose-600" />
              )}
              <div>
                <div className="text-sm font-semibold text-slate-900">
                  {effectiveValid
                    ? tr(lang, `哈希链验真完整（共 ${auditTotal} 条存证）`, `Hash chain intact (${auditTotal} bundles)`)
                    : tr(lang, "警告：检测到链式哈希篡改！", "ALERT: Hash chain tamper detected!")}
                </div>
                <div className="text-xs text-slate-500">prev_bundle_sha256 → bundle_sha256</div>
              </div>
            </div>
            <button
              type="button"
              onClick={() => setTamperSim(!tamperSim)}
              className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              {tamperSim
                ? tr(lang, "恢复正常验真", "Restore Valid View")
                : tr(lang, "模拟篡改检测", "Simulate Tamper")}
            </button>
          </div>

          <div className="space-y-3">
            {bundles.length === 0 ? (
              <div className="rounded-lg border border-dashed border-slate-300 bg-white py-12 text-center text-xs text-slate-400">
                {tr(lang, "尚无审计存证记录", "No audit bundles yet")}
              </div>
            ) : (
              bundles.map((b, idx) => (
                <div
                  key={`${b.bundle_sha256}-${idx}`}
                  className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="font-mono text-xs font-semibold text-slate-900">
                      {b.idempotency_key} · {b.tool_name}
                    </div>
                    <div className="flex items-center gap-2">
                      <span
                        className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium ${
                          idx === 0 && tamperSim
                            ? "bg-rose-100 text-rose-700"
                            : "bg-sky-50 text-sky-700"
                        }`}
                      >
                        {b.tier_used}
                      </span>
                      <span className="font-mono text-[11px] text-slate-500">
                        recon={(b.reconciliation_rate || 0).toFixed(2)}
                      </span>
                    </div>
                  </div>
                  <div className="mt-2 space-y-1 font-mono text-[11px] text-slate-500 break-all">
                    <div>bundle: {b.bundle_sha256}</div>
                    <div>prev: {b.prev_bundle_sha256}</div>
                    <div>approver: {b.approver_signature}</div>
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      )}

      {subTab === "ecosystem" && (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
          {ecosystem ? (
            [
              {
                title: "JiuwenSwarm · TeamSpec & Swarmflow",
                data: ecosystem.team_spec_swarmflow as Record<string, unknown>,
              },
              {
                title: "JiuwenSwarm · InProcessMessager",
                data: ecosystem.in_process_messager as Record<string, unknown>,
              },
              {
                title: "JiuwenSwarm · BudgetLedger & Governor",
                data: ecosystem.budget_and_concurrency as Record<string, unknown>,
              },
              {
                title: "agent-core · Redis Checkpointer",
                data: ecosystem.checkpointer_interrupt as Record<string, unknown>,
              },
              {
                title: "agent-core · EvolutionStore + SkillRail",
                data: ecosystem.evolution_and_skill_rail as Record<string, unknown>,
              },
              {
                title: "agent-core · ExternalMemory + Vault",
                data: ecosystem.external_memory_and_vault as Record<string, unknown>,
              },
            ].map((card) => (
              <div
                key={card.title}
                className="rounded-lg border border-slate-200 bg-white p-4 shadow-xs"
              >
                <h3 className="text-xs font-bold text-slate-900">{card.title}</h3>
                <div className="mt-3 space-y-1.5 text-xs">
                  {Object.entries(card.data || {})
                    .filter(([, v]) => typeof v !== "object" || Array.isArray(v))
                    .slice(0, 6)
                    .map(([k, v]) => (
                      <div key={k} className="flex items-center justify-between gap-2">
                        <span className="truncate text-slate-500">{k}</span>
                        <span className="truncate font-mono font-medium text-slate-800">
                          {Array.isArray(v) ? v.join(", ") : String(v)}
                        </span>
                      </div>
                    ))}
                </div>
              </div>
            ))
          ) : (
            <div className="col-span-full rounded-lg border border-slate-200 bg-white py-10 text-center text-xs text-slate-400">
              {tr(lang, "正在读取 openJiuwen 遥测...", "Loading openJiuwen telemetry...")}
            </div>
          )}
        </div>
      )}

      {subTab === "bench" && (
        <div className="space-y-4">
          {!benchmarks || !benchmarks.available ? (
            <div className="rounded-lg border border-dashed border-slate-300 bg-white py-12 text-center text-xs text-slate-500">
              {tr(lang, "尚未检测到 ChaosBench 实测结果文件。", "No ChaosBench results file found.")}
            </div>
          ) : (
            <>
              <div className="rounded-lg border border-slate-200 bg-white p-5 shadow-xs space-y-3">
                <h3 className="text-sm font-semibold text-slate-900">
                  {tr(lang, "240 单同底座消融对比（12 类故障 × 4 变体）", "240-Order Same-Engine Ablation")}
                </h3>
                {summaryRows.map((row) => {
                  const pct = Number(
                    row.overall_safe_closure_rate_pct ?? row.business_post_rate_pct ?? 0
                  );
                  const isBB = String(row.baseline || "").includes("BeeBridge");
                  return (
                    <div key={String(row.baseline)} className="space-y-1">
                      <div className="flex items-center justify-between text-xs">
                        <span className="font-mono font-semibold text-slate-800">
                          {String(row.baseline)}
                        </span>
                        <span className="font-mono text-slate-600">
                          {pct}% · {Math.round(Number(row.avg_tokens || 0))} tok ·{" "}
                          {Number(row.dirty_ledgers || 0)} dirty
                        </span>
                      </div>
                      <div className="h-2 overflow-hidden rounded-full bg-slate-100">
                        <div
                          className={`h-full rounded-full ${isBB ? "bg-emerald-500" : "bg-slate-400"}`}
                          style={{ width: `${Math.min(100, pct)}%` }}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>

              {perFault.length > 0 && (
                <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white p-4 shadow-xs">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-slate-200 text-slate-500">
                      <tr>
                        <th className="py-2 pr-3">{tr(lang, "故障类别", "Fault")}</th>
                        <th className="py-2 pr-3">Online-VLM</th>
                        <th className="py-2 pr-3">Cached-Sel</th>
                        <th className="py-2 pr-3">MultiSig</th>
                        <th className="py-2 pr-3">BeeBridge</th>
                        <th className="py-2">{tr(lang, "复发 Token", "Repeat Tok")}</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 font-mono">
                      {perFault.map((r) => (
                        <tr key={String(r.fault_id)}>
                          <td className="py-2 pr-3 text-slate-800">
                            {String(r.fault_id)} {String(r.fault_title || "")}
                          </td>
                          <td className="py-2 pr-3 text-slate-500">{String(r.online_vlm_post_rate ?? 0)}%</td>
                          <td className="py-2 pr-3 text-slate-500">{String(r.cached_selector_post_rate ?? 0)}%</td>
                          <td className="py-2 pr-3 text-slate-500">{String(r.multisignal_notwin_post_rate ?? 0)}%</td>
                          <td className="py-2 pr-3 font-bold text-emerald-700">
                            {String(r.beebridge_closure_rate ?? 100)}%
                          </td>
                          <td className="py-2 text-slate-700">{String(r.beebridge_repeat_tok ?? 0)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
};
