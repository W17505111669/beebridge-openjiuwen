import React, { useEffect, useRef, useState } from "react";
import { ArrowDown, ArrowUp, ArrowUpDown, ChevronsUpDown, Info, PanelRight, Rows3, Search, Table2, TriangleAlert, X } from "lucide-react";
import { tr } from "../lib/i18n";
import { orderText } from "../lib/orderText";
import type { Lang, OrderBatch, OrderPreview } from "../types";
import type { OrderApprovalTarget } from "./OrderBatchView";
import { OrderDetails } from "./OrderDetails";

type Result = OrderBatch["rows"][number];
type Row = OrderPreview["rows"][number] | Result;
type Sort = { key: "source_row" | keyof Row["raw"]; descending: boolean };

export function mayReconcile(row: Result) {
  return row.blocked || row.business_state === "UNVERIFIED" || row.business_state === "SENDING";
}

const statusOf = (row: Row) => "suggestion" in row ? row.suggestion : row.business_state;
const collator = new Intl.Collator(undefined, {numeric: true, sensitivity: "base"});

export function visibleOrders(rows: Row[], filter: string, query: string, sort?: Sort) {
  const needle = query.trim().toLowerCase();
  const visible = rows.filter(r => {
    if (filter && (filter === "exceptions" ? statusOf(r) === "VERIFIED" : statusOf(r) !== filter)) return false;
    return !needle || [r.source_row, ...Object.values(r.raw)].join(" ").toLowerCase().includes(needle);
  });
  if (!sort) return visible;
  const { key, descending } = sort;
  return visible.sort((a, b) => {
    let diff: number;
    if (key === "source_row") diff = a.source_row - b.source_row;
    else if (key === "amount") {
      // Sorting is display-only. Never round or replace an invalid cell's original text.
      const x = Number(a.raw.amount.trim() || NaN);
      const y = Number(b.raw.amount.trim() || NaN);
      if (!Number.isFinite(x) || !Number.isFinite(y)) return Number.isFinite(y) ? 1 : Number.isFinite(x) ? -1 : 0;
      diff = x - y;
    } else diff = collator.compare(a.raw[key], b.raw[key]);
    return descending ? -diff : diff;
  });
}

export interface DensityProps {
  compact?: boolean;
  onCompactChange?: (compact: boolean) => void;
}

interface Props extends DensityProps {
  lang: Lang;
  record: OrderBatch | OrderPreview;
  sourceRow?: number;
  ribbon: React.ReactNode;
  notice?: React.ReactNode;
  footer?: React.ReactNode;
  onReconcile?: (source: number) => void;
  release?: React.ReactNode;
  onOpenApprovals?: (target?: OrderApprovalTarget) => void;
}

export function OrderRows({lang, record, sourceRow, ribbon, notice, footer, onReconcile, release,
  onOpenApprovals, compact, onCompactChange}: Props) {
  const t = (zh: string, en: string) => tr(lang, zh, en);
  const batch = "batch_id" in record ? record : null;
  const {rows, counts} = record;
  const [filter, setFilter] = useState("");
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<Sort>();
  const [localCompact, setLocalCompact] = useState(false);
  const dense = compact ?? localCompact;
  const [selected, setSelected] = useState(sourceRow);
  const [panel, setPanel] = useState(!!batch && (sourceRow != null || typeof window === "undefined" || window.innerWidth > 1050));
  const grid = useRef<HTMLDivElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const visible = visibleOrders(rows, filter, query, sort);
  const atRisk = batch?.rows.filter(mayReconcile) ?? [];
  const risk = atRisk.find(r => r.source_row === batch?.current_row) ?? atRisk.find(r => !r.release_reason) ?? atRisk[0];
  const requested = selected ?? risk?.source_row ?? rows[0]?.source_row;
  const missing = requested != null && !rows.some(r => r.source_row === requested);
  const active = visible.find(r => r.source_row === requested) ?? (!missing ? visible[0] : undefined);
  const current = active?.source_row;
  const open = panel && !!active;
  const heading = batch ? t("订单明细", "Orders") : t("导入预检", "Preview");

  function reveal(n: number, focus = false) {
    const target = grid.current?.querySelector<HTMLElement>('[data-source-row="' + n + '"]');
    if (!target || !grid.current) return;
    if (focus) target.focus({preventScroll: true});
    const area = grid.current.getBoundingClientRect();
    const row = target.getBoundingClientRect();
    const top = area.top + (grid.current.querySelector("thead")?.offsetHeight ?? 0);
    if (row.top < top) grid.current.scrollTop += row.top - top;
    else if (row.bottom > area.bottom) grid.current.scrollTop += row.bottom - area.bottom;
  }
  useEffect(() => {
    if (current != null) reveal(current);
  }, [current, sort, filter, query, dense, open]);
  useEffect(() => {
    if (open && window.innerWidth <= 760) closeButton.current?.focus();
  }, [open]);

  function choose(n: number, jump = false) {
    if (jump) { setFilter(""); setQuery(""); }
    setSelected(n);
    setPanel(true);
    if (jump) requestAnimationFrame(() => reveal(n, window.innerWidth > 760));
  }
  function close() {
    setPanel(false);
    if (current != null) requestAnimationFrame(() => reveal(current, true));
  }
  function sortBy(key: Sort["key"]) {
    setSort({key, descending: sort?.key === key && !sort.descending});
  }
  const columns: [Sort["key"], string][] = [
    ["source_row", t("源行", "Row")], ["business_id", t("外部单号", "Order ID")],
    ["customer_id", t("客户编码", "Customer")], ["order_date", t("订单日期", "Order date")],
    ["amount", t("含税金额（元）", "Amount (CNY)")],
  ];
  const filters: [string, string, number][] = [
    ["", batch ? t("全部结果", "All results") : t("全部源行", "All rows"), rows.length],
  ];
  if (batch) {
    filters.push(["exceptions", t("异常明细", "Exceptions"), rows.length - (counts.VERIFIED ?? 0)]);
    filters.push(["VERIFIED", orderText(lang, "VERIFIED"), counts.VERIFIED ?? 0]);
  }
  for (const [code, count] of Object.entries(counts)) {
    if (code !== "VERIFIED") filters.push([code, orderText(lang, code), count]);
  }
  const group = batch ? t("按状态筛选", "Filter status") : t("预检分组", "Preview group");
  const riskMessage = t("可能已发送，仅可查账，禁止重投。", "May have been sent. Read-only checks only. Never resubmit.");
  const proof = t("查看证据", "Evidence");
  const togglePanel = t("显示或收起详情", "Toggle details");
  const created = batch?.rows.filter(r => r.business_state === "VERIFIED" && r.disposition === "CREATED").length;
  return <>
    <div className="ord-ribbon">
      {ribbon}
      <button type="button" aria-pressed={dense} className="ord-flat ord-push"
        onClick={() => (onCompactChange ?? setLocalCompact)(!dense)}>
        <Rows3/>{dense ? t("标准行高", "Regular") : t("紧凑行高", "Compact")}
      </button>
      <button type="button" className="ord-flat" onClick={() => sortBy("amount")} title={t("按金额排序", "Sort by amount")}>
        <ArrowUpDown/>{t("排序", "Sort")}
      </button>
      <button type="button" className="ord-flat" disabled={!active} title={togglePanel} aria-label={togglePanel}
        aria-expanded={open} onClick={() => open ? close() : setPanel(true)}><PanelRight/></button>
    </div>
    {risk && <div className="ord-notice ord-risk" role="status">
      <TriangleAlert/>
      <span>{orderText(lang, batch!.state)} · {t("源行", "Row")} {risk.source_row} · {risk.raw.business_id || "—"} · {" "}
        {orderText(lang, risk.reason_code || risk.business_state)} · {riskMessage}</span>
      <button type="button" className="ord-link" onClick={() => choose(risk.source_row, true)}>
        {t("定位第 " + risk.source_row + " 行", "Go to row " + risk.source_row)}
      </button>
    </div>}
    {missing && <div role="alert" className="ord-notice ord-risk">
      <Info/>{t("此批次找不到源行", "Row missing from this batch")} {requested}
    </div>}
    {notice}
    <div className={"ord-work" + (open ? " ord-reading" : "")}
      onKeyDown={event => {
        if (event.key === "Escape" && open && !(event.target instanceof HTMLInputElement)) close();
      }}>
      <div key="sheet" className="ord-sheet">
        <div className={"ord-tools" + (batch ? "" : " ord-preview")}>
          <div className="ord-tabs" role="group" aria-label={group}>
            {filters.slice(0, batch ? 3 : filters.length).map(([code, label, count]) =>
              <button key={code} type="button" className="ord-flat" aria-label={label}
                aria-pressed={filter === code} onClick={() => setFilter(code)}>
                {!code ? t("全部", "All") : code === "exceptions" ? t("异常", "Issues") : label} <b>{count}</b>
              </button>)}
          </div>
          <select aria-label={group} className="ord-group" value={filter} onChange={e => setFilter(e.target.value)}>
            {batch && <option value="">{t("筛选状态", "All states")}</option>}
            {filters.slice(batch ? 1 : 0).map(([code, label, count]) =>
              <option key={code} value={code}>{label}　{count}</option>)}
          </select>
          <label className="ord-search ord-push"><Search/>
            <input type="search" aria-label={t("表内查找", "Find in sheet")} value={query}
              placeholder={t("查找单号或客户", "Find order or ID")} onChange={e => setQuery(e.target.value)}/>
          </label>
        </div>
        <div className="ord-grid" tabIndex={0} role="region" aria-label={heading} ref={grid}
          onKeyDown={event => {
            if (!visible.length || !["ArrowDown", "ArrowUp"].includes(event.key)) return;
            event.preventDefault();
            const idx = visible.findIndex(r => r.source_row === current);
            const next = visible[Math.max(0, Math.min(visible.length - 1, idx + (event.key === "ArrowDown" ? 1 : -1)))];
            setSelected(next.source_row);
            reveal(next.source_row, true);
          }}>
          <table className={dense ? "ord-compact" : undefined}>
            <thead><tr>
              {columns.map(([key, label]) => {
                const Icon = sort?.key !== key ? ChevronsUpDown : sort.descending ? ArrowDown : ArrowUp;
                return <th key={key} scope="col" aria-sort={sort?.key === key ? (sort.descending ? "descending" : "ascending") : undefined}>
                  <button type="button" className="ord-flat" onClick={() => sortBy(key)}>{label}<Icon/></button>
                </th>;
              })}
              <th scope="col">{batch ? t("业务结果", "Result") : group}</th>
              <th scope="col">{batch ? t("回执 / 来源", "ERP / Receipt") : t("核对项", "Review")}</th>
            </tr></thead>
            <tbody>{visible.map(row => {
              const n = row.source_row;
              const status = statusOf(row);
              const result = "business_state" in row ? row : null;
              const reason = row.error || result?.reason_code || (status === "CONFLICT" ? "LEDGER_CONFLICT" : status === "HOLD" ? "INCOMPLETE_LOOKUP" : "");
              const label = orderText(lang, result?.disposition && status === "VERIFIED" ? result.disposition : status);
              return <tr id={"source-" + n} data-source-row={n} aria-selected={current === n} key={n}
                tabIndex={current === n ? 0 : -1} onClick={() => choose(n)}
                onKeyDown={e => {
                  if (e.target === e.currentTarget && ["Enter", " "].includes(e.key)) { e.preventDefault(); choose(n); }
                }}>
                <th scope="row">{n}</th>
                <td>
                  <button type="button" className="ord-link" aria-label={result ? proof : t("预检详情", "Preview details")}
                    aria-expanded={open && current === n}><span>{row.raw.business_id || "—"}</span></button>
                  {row.first_row && row.first_row !== n && <button type="button" className="ord-link ord-first"
                    onClick={e => { e.stopPropagation(); choose(row.first_row!, true); }}>
                    {t("首行", "First row")} {row.first_row}
                  </button>}
                </td>
                <td>{row.raw.customer_id || "—"}</td>
                <td>{row.raw.order_date || "—"}</td>
                <td>{row.raw.amount || "—"}</td>
                <td><span className="ord-status" data-status={status} title={[orderText(lang, status),orderText(lang,reason)].filter(Boolean).join(" · ")}>{label}</span>
                  {result && onReconcile && mayReconcile(result) && <button type="button" className="ord-link ord-check"
                    onClick={e => { e.stopPropagation(); choose(n); onReconcile(n); }}>{t("只读查账", "Reconcile")}</button>}
                </td>
                <td>{result ? result.erp_id || result.receipt_ref || "—" : orderText(lang, reason) || "—"}</td>
              </tr>;
            })}</tbody>
          </table>
          {!visible.length && <div className="ord-empty">{t("没有匹配的订单", "No matching orders")}
            {(query || filter) && <button type="button" className="ord-link" onClick={() => { setQuery(""); setFilter(""); }}>
              {t("清除筛选", "Clear filters")}</button>}
          </div>}
        </div>
        <div className="ord-bottom">
          <Table2/><b>{record.worksheet}</b><span>{visible.length} {t("行", "rows")}</span>
          <span className="ord-push">{batch
            ? t("核验 " + (counts.VERIFIED ?? 0) + " 行 · 新增 " + created + " 笔 · 待审批 " + (counts.PENDING_APPROVAL ?? 0) + " 笔",
              (counts.VERIFIED ?? 0) + " verified · " + created + " new · " + (counts.PENDING_APPROVAL ?? 0) + " pending")
            : t("仅预检", "Preview") + " · " + record.target}</span>
        </div>
      </div>
      {open && active && <aside className="ord-pane" aria-label={t("行详情", "Row details")}>
        <div className="ord-title">
          {batch ? t("订单详情", "Order details") : t("预检详情", "Preview details")}
          <button type="button" ref={closeButton} className="ord-flat ord-push" aria-label={t("关闭详情", "Close details")} onClick={close}><X/></button>
        </div>
        <OrderDetails key={current} lang={lang} row={active} record={record} onOpenApprovals={onOpenApprovals}
          onJump={n => choose(n, true)}
          onReconcile={"business_state" in active && mayReconcile(active) ? onReconcile : undefined}
          riskMessage={"business_state" in active && mayReconcile(active) ? riskMessage : ""}
          release={"business_state" in active && active.blocked && !active.release_reason ? release : undefined}/>
      </aside>}
    </div>
    {footer}
  </>;
}
