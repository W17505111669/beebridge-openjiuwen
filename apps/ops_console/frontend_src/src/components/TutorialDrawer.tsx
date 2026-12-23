import React, { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  BookOpen,
  ChevronDown,
  ChevronRight,
  Loader2,
  Play,
  RefreshCw,
  Rocket,
  RotateCcw,
  ShieldAlert,
  Wrench,
  X,
} from "lucide-react";
import { ApiError, api } from "../lib/api";
import { FAULT_CATALOG, tr } from "../lib/i18n";
import type { AppKind, Lang, TutorialStatusResponse } from "../types";

interface TutorialDrawerProps {
  lang: Lang;
  open: boolean;
  activeFaults: string[];
  onClose: () => void;
  onJumpToWorkspace: (kind: AppKind, profileId: string) => void;
  onLocalScreenshots: (prod?: string, twin?: string) => void;
  onRefresh: () => Promise<void>;
}

export const TutorialDrawer: React.FC<TutorialDrawerProps> = ({
  lang,
  open,
  activeFaults,
  onClose,
  onJumpToWorkspace,
  onLocalScreenshots,
  onRefresh,
}) => {
  const [tutorialTarget, setTutorialTarget] = useState<string>("legacy-expense-portal");
  const [runningScn, setRunningScn] = useState<string>("");
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [checkedFaults, setCheckedFaults] = useState<string[]>(activeFaults);
  const [statusMsg, setStatusMsg] = useState("");
  const [statusCode, setStatusCode] = useState("");
  const [isErr, setIsErr] = useState(false);
  const [tutorialStatus, setTutorialStatus] = useState<TutorialStatusResponse | null>(null);
  const [statusLoading, setStatusLoading] = useState(false);
  const [startingSandbox, setStartingSandbox] = useState(false);

  const fetchTutorialStatus = useCallback(async () => {
    setStatusLoading(true);
    try {
      const st = await api.getTutorialStatus();
      setTutorialStatus(st);
    } catch {
      // Keep prior status if endpoint is temporarily unavailable
    } finally {
      setStatusLoading(false);
    }
  }, []);

  useEffect(() => {
    if (open) {
      void fetchTutorialStatus();
    }
  }, [open, fetchTutorialStatus]);

  const activeFaultsKey = activeFaults.join(",");
  useEffect(() => {
    if (open) {
      setCheckedFaults(activeFaults);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, activeFaultsKey]);

  if (!open) return null;

  const setStructuredError = (err: unknown) => {
    setIsErr(true);
    if (err instanceof ApiError) {
      setStatusCode(err.errorCode || `HTTP ${err.status}`);
      setStatusMsg(err.message);
    } else {
      setStatusCode("");
      setStatusMsg(err instanceof Error ? err.message : String(err));
    }
  };

  const handleStartLocalSandbox = async () => {
    setStartingSandbox(true);
    setIsErr(false);
    setStatusCode("");
    setStatusMsg(
      tr(lang, "正在启动内置本地报销靶场...", "Starting built-in local expense sandbox...")
    );
    try {
      const res = await api.startLocalSandbox();
      await fetchTutorialStatus();
      await onRefresh();
      setStatusMsg(
        res.message ||
          tr(
            lang,
            "内置本地报销靶场已就绪，可直接运行课程 1–3。",
            "Built-in local expense sandbox is online and ready for Lessons 1–3."
          )
      );
    } catch (err) {
      setStructuredError(err);
    } finally {
      setStartingSandbox(false);
    }
  };

  const runScenario = async (id: "A" | "B" | "C") => {
    setRunningScn(id);
    setIsErr(false);
    setStatusCode("");
    setStatusMsg(tr(lang, `正在运行教程演练剧本 ${id}...`, `Running guided scenario ${id}...`));
    onJumpToWorkspace("web", tutorialTarget);
    try {
      const res = await api.runTutorialScenario(id, tutorialTarget);
      if (typeof res.screenshot_b64 === "string" || typeof res.som_screenshot_b64 === "string") {
        onLocalScreenshots(
          typeof res.screenshot_b64 === "string" ? res.screenshot_b64 : undefined,
          typeof res.som_screenshot_b64 === "string" ? res.som_screenshot_b64 : undefined
        );
      }
      setStatusMsg(
        `${tr(lang, "剧本", "Scenario")} ${id} → ${String(res.status || "OK")} (${String(
          res.idempotency_key || ""
        )})`
      );
      await onRefresh();
    } catch (err) {
      setStructuredError(err);
    } finally {
      setRunningScn("");
    }
  };

  const applyFaults = async () => {
    setIsErr(false);
    setStatusCode("");
    try {
      const res = await api.setChaosFaults(checkedFaults);
      setStatusMsg(
        `${tr(lang, "已应用故障注入：", "Applied faults: ")}${
          res.active_faults.length ? res.active_faults.join(", ") : tr(lang, "无", "NONE")
        }`
      );
      await onRefresh();
    } catch (err) {
      setStructuredError(err);
    }
  };

  const handleResetDemo = async () => {
    setRunningScn("RESET");
    setIsErr(false);
    setStatusCode("");
    try {
      await api.resetDemoEnvironment();
      setCheckedFaults([]);
      setStatusMsg(tr(lang, "演练沙箱已重置为纯净基线。", "Tutorial sandbox reset cleanly."));
      await onRefresh();
    } catch (err) {
      setStructuredError(err);
    } finally {
      setRunningScn("");
    }
  };

  const expenseAvailable = tutorialStatus?.expense_portal.available ?? null;
  const dolibarrAvailable = tutorialStatus?.dolibarr.available ?? null;
  const showDolibarrWarning =
    tutorialTarget === "dolibarr-erp-sync" && tutorialStatus !== null && !tutorialStatus.dolibarr.available;

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-slate-950/35 backdrop-blur-xs"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <aside className="flex h-full w-full max-w-md flex-col border-l border-slate-200 bg-white shadow-2xl">
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-4">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-slate-100 text-slate-700">
              <BookOpen className="h-4 w-4" />
            </div>
            <div>
              <h2 className="text-sm font-semibold text-slate-900">
                {tr(lang, "交互教程 · 演练沙箱", "Guided Tutorial & Sandbox")}
              </h2>
              <p className="text-[11px] text-slate-500">
                {tr(lang, "通过 3 个内置场景快速体验蜂桥核心机制", "Walk through 3 core capabilities on built-in sandboxes")}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
          >
            <X className="h-4.5 w-4.5" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-5 space-y-5">
          {/* Sandbox Target Picker + Live Health Indicators */}
          <div className="space-y-3">
            <div className="flex items-center justify-between">
              <label className="block text-xs font-medium text-slate-600">
                {tr(lang, "演练靶场目标", "Sandbox Target")}
              </label>
              <button
                type="button"
                onClick={() => void fetchTutorialStatus()}
                disabled={statusLoading}
                className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] font-medium text-slate-500 hover:bg-slate-100 hover:text-slate-800 disabled:opacity-50"
              >
                <RefreshCw className={`h-3 w-3 ${statusLoading ? "animate-spin" : ""}`} />
                {tr(lang, "检测状态", "Check")}
              </button>
            </div>

            <select
              value={tutorialTarget}
              onChange={(e) => setTutorialTarget(e.target.value)}
              className="w-full rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-xs font-medium text-slate-800 focus:border-slate-500 focus:outline-none"
            >
              <option value="legacy-expense-portal">
                {tr(
                  lang,
                  "内置报销门户 (免 Docker · 推荐)",
                  "Built-in Expense Portal (No Docker · Recommended)"
                )}
              </option>
              <option value="dolibarr-erp-sync">
                {tr(
                  lang,
                  "Dolibarr ERP (需 Docker Desktop)",
                  "Dolibarr ERP (Requires Docker Desktop)"
                )}
              </option>
            </select>

            {/* Live Status Cards for Both Sandboxes */}
            <div className="space-y-2 rounded-xl border border-slate-200 bg-slate-50/70 p-3">
              {/* Expense Portal Status Row */}
              <div className="flex items-center justify-between gap-2 text-xs">
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5 font-medium text-slate-800">
                    <span
                      className={`h-2 w-2 shrink-0 rounded-full ${
                        expenseAvailable === true
                          ? "bg-emerald-500"
                          : expenseAvailable === false
                          ? "bg-amber-500"
                          : "bg-slate-300"
                      }`}
                    />
                    <span className="truncate">
                      {tr(lang, "内置报销门户 (免 Docker · 推荐)", "Built-in Expense Portal (No Docker)")}
                    </span>
                  </div>
                  {tutorialStatus?.expense_portal.url && (
                    <div className="mt-0.5 pl-3.5 font-mono text-[10px] text-slate-400 truncate">
                      {tutorialStatus.expense_portal.url}
                    </div>
                  )}
                </div>
                <span
                  className={`shrink-0 rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                    expenseAvailable === true
                      ? "bg-emerald-100 text-emerald-800"
                      : expenseAvailable === false
                      ? "bg-amber-100 text-amber-800"
                      : "bg-slate-200 text-slate-600"
                  }`}
                >
                  {expenseAvailable === true
                    ? tr(lang, "在线就绪", "Online")
                    : expenseAvailable === false
                    ? tr(lang, "未启动", "Stopped")
                    : tr(lang, "检测中", "Checking")}
                </span>
              </div>

              {expenseAvailable === false && (
                <button
                  type="button"
                  disabled={startingSandbox}
                  onClick={handleStartLocalSandbox}
                  className="flex w-full items-center justify-center gap-1.5 rounded-lg bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white shadow-xs transition hover:bg-amber-700 disabled:opacity-50"
                >
                  {startingSandbox ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Rocket className="h-3.5 w-3.5" />
                  )}
                  {startingSandbox
                    ? tr(lang, "正在启动本地报销靶场...", "Starting Local Sandbox...")
                    : tr(lang, "一键启动本地报销靶场", "One-Click Start Local Expense Sandbox")}
                </button>
              )}

              <div className="border-t border-slate-200/80 pt-2">
                <div className="flex items-center justify-between gap-2 text-xs">
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5 font-medium text-slate-800">
                      <span
                        className={`h-2 w-2 shrink-0 rounded-full ${
                          dolibarrAvailable === true
                            ? "bg-emerald-500"
                            : dolibarrAvailable === false
                            ? "bg-amber-500"
                            : "bg-slate-300"
                        }`}
                      />
                      <span className="truncate">
                        {tr(lang, "Dolibarr ERP (需 Docker Desktop)", "Dolibarr ERP (Requires Docker)")}
                      </span>
                    </div>
                    {tutorialStatus?.dolibarr.url && (
                      <div className="mt-0.5 pl-3.5 font-mono text-[10px] text-slate-400 truncate">
                        {tutorialStatus.dolibarr.url}
                      </div>
                    )}
                  </div>
                  <span
                    className={`shrink-0 rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                      dolibarrAvailable === true
                        ? "bg-emerald-100 text-emerald-800"
                        : dolibarrAvailable === false
                        ? "bg-amber-100 text-amber-800"
                        : "bg-slate-200 text-slate-600"
                    }`}
                  >
                    {dolibarrAvailable === true
                      ? tr(lang, "在线就绪", "Online")
                      : dolibarrAvailable === false
                      ? tr(lang, "需 Docker", "Docker Needed")
                      : tr(lang, "检测中", "Checking")}
                  </span>
                </div>
              </div>
            </div>

            {/* Inline Amber Warning when Dolibarr is Selected but Offline */}
            {showDolibarrWarning && (
              <div className="rounded-xl border border-amber-300 bg-amber-50 p-3.5 text-xs text-amber-900 space-y-2">
                <div className="flex items-start gap-2">
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
                  <div className="space-y-1 leading-relaxed">
                    <div className="font-semibold">
                      {tr(lang, "Dolibarr ERP 靶场尚未启动", "Dolibarr ERP Sandbox Is Offline")}
                    </div>
                    <p className="text-[11px] text-amber-800">
                      {tr(
                        lang,
                        "请先启动 Docker Desktop 并在项目根目录执行 ",
                        "Start Docker Desktop and run "
                      )}
                      <code className="rounded bg-amber-100 px-1 py-0.5 font-mono text-[11px] font-semibold text-amber-950">
                        docker compose up -d
                      </code>
                      {tr(
                        lang,
                        "，或立即切回「内置报销门户」进行免 Docker 极速全流程演练。",
                        ", or switch back to the Built-in Expense Portal for an instant zero-Docker walkthrough."
                      )}
                    </p>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setTutorialTarget("legacy-expense-portal")}
                  className="inline-flex items-center gap-1 rounded-lg bg-amber-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-amber-700"
                >
                  {tr(lang, "切回内置报销门户（免 Docker）", "Switch to Built-in Expense Portal")}
                </button>
              </div>
            )}
          </div>

          {/* 3 Guided Tutorial Cards */}
          <div className="space-y-3">
            {[
              {
                id: "A" as const,
                icon: RefreshCw,
                badge: "F02 + F08",
                title: tr(lang, "课程 1：UI 改版零试错自愈", "Lesson 1: Zero-Trial UI Self-Healing"),
                desc: tr(
                  lang,
                  "注入文案漂移与 Canvas 按钮故障，观察 Conch 断网影子孪生 3/3 回归并 JIT 编译为 0-Token 技能。",
                  "Inject copy drift & Canvas button faults to watch Conch offline Shadow Twin heal and JIT-compile a 0-token skill."
                ),
              },
              {
                id: "B" as const,
                icon: ShieldAlert,
                badge: ">= 50,000",
                title: tr(lang, "课程 2：高危操作断点挂起与签批", "Lesson 2: Durable HITL Approval Gate"),
                desc: tr(
                  lang,
                  "触发高额单据，工作流经 Redis GraphInterrupt 持久化挂起，随后在「审批中心」进行 Maker-Checker 放行。",
                  "Trigger a high-amount order that suspends durably in Redis until approved via Maker-Checker in the Approval Center."
                ),
              },
              {
                id: "C" as const,
                icon: Wrench,
                badge: "F12 Saga",
                title: tr(lang, "课程 3：代理篡改拦截与 Saga 冲销", "Lesson 3: Tamper Detection & Saga Void"),
                desc: tr(
                  lang,
                  "注入 F12 金额静默篡改，触发 UI-Only 对账告警并自动逆序冲销双库单据，确保 0 脏账。",
                  "Inject F12 silent amount tampering to trigger UI-only reconciliation and automatic Saga rollback with zero dirty ledgers."
                ),
              },
            ].map((card) => {
              const Icon = card.icon;
              const busy = runningScn === card.id;
              return (
                <div
                  key={card.id}
                  className="rounded-xl border border-slate-200 bg-slate-50/60 p-4 transition hover:border-amber-300 hover:bg-white"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Icon className="h-4 w-4 text-amber-600" />
                      <h3 className="text-xs font-semibold text-slate-900">{card.title}</h3>
                    </div>
                    <span className="rounded bg-slate-200/70 px-1.5 py-0.5 font-mono text-[10px] text-slate-700">
                      {card.badge}
                    </span>
                  </div>
                  <p className="mt-1.5 text-xs leading-relaxed text-slate-600">{card.desc}</p>
                  <button
                    type="button"
                    disabled={Boolean(runningScn)}
                    onClick={() => runScenario(card.id)}
                    className="mt-3 inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                  >
                    {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
                    {tr(lang, `运行演练 ${card.id}`, `Run Lesson ${card.id}`)}
                  </button>
                </div>
              );
            })}
          </div>

          {statusMsg && (
            <div
              className={`rounded-xl border px-3.5 py-2.5 text-xs break-words ${
                isErr
                  ? "border-rose-200 bg-rose-50 text-rose-700"
                  : "border-emerald-200 bg-emerald-50 text-emerald-800"
              }`}
            >
              {isErr && statusCode && (
                <span className="mr-1.5 inline-block rounded bg-rose-200/80 px-1.5 py-0.5 font-mono text-[10px] font-bold text-rose-900">
                  [{statusCode}]
                </span>
              )}
              <span className="font-mono">{statusMsg}</span>
            </div>
          )}

          {/* Collapsible Advanced Chaos Controls */}
          <div className="rounded-xl border border-slate-200">
            <button
              type="button"
              onClick={() => setShowAdvanced(!showAdvanced)}
              className="flex w-full items-center justify-between px-4 py-3 text-xs font-semibold text-slate-700 hover:bg-slate-50"
            >
              <span>{tr(lang, "高级混沌注入开关（F01–F12）", "Advanced Chaos Fault Toggles (F01–F12)")}</span>
              {showAdvanced ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
            </button>
            {showAdvanced && (
              <div className="border-t border-slate-100 p-4 space-y-3">
                <div className="grid grid-cols-2 gap-2 text-xs">
                  {FAULT_CATALOG.map((f) => {
                    const checked = checkedFaults.includes(f.id);
                    return (
                      <label
                        key={f.id}
                        className="flex cursor-pointer items-center gap-1.5 rounded-lg border border-slate-100 px-2 py-1.5 hover:bg-slate-50"
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(e) => {
                            if (e.target.checked) {
                              setCheckedFaults([...checkedFaults, f.id]);
                            } else {
                              setCheckedFaults(checkedFaults.filter((x) => x !== f.id));
                            }
                          }}
                        />
                        <span className="font-mono text-[11px] font-semibold text-slate-700">
                          {f.id}
                        </span>
                        <span className="truncate text-[11px] text-slate-600">
                          {lang === "zh" ? f.zh : f.en}
                        </span>
                      </label>
                    );
                  })}
                </div>
                <div className="flex gap-2">
                  <button
                    type="button"
                    onClick={applyFaults}
                    className="flex-1 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
                  >
                    {tr(lang, "应用故障集合", "Apply Faults")}
                  </button>
                  <button
                    type="button"
                    onClick={async () => {
                      setIsErr(false);
                      setStatusCode("");
                      try {
                        setCheckedFaults([]);
                        await api.resetChaos();
                        setStatusMsg(tr(lang, "已清空全部故障注入。", "Cleared all chaos faults."));
                        await onRefresh();
                      } catch (err) {
                        setStructuredError(err);
                      }
                    }}
                    className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    {tr(lang, "清空", "Clear")}
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>

        <div className="border-t border-slate-200 px-5 py-3.5">
          <button
            type="button"
            disabled={runningScn === "RESET"}
            onClick={handleResetDemo}
            className="flex w-full items-center justify-center gap-1.5 rounded-xl border border-rose-200 bg-rose-50 px-4 py-2 text-xs font-semibold text-rose-700 hover:bg-rose-100 disabled:opacity-50"
          >
            <RotateCcw className="h-3.5 w-3.5" />
            {tr(lang, "重置演练靶场环境", "Reset Sandbox Environment")}
          </button>
        </div>
      </aside>
    </div>
  );
};
