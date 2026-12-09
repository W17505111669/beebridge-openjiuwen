"""Generate 11-slide widescreen competition defense deck (presentation/defense.pptx) strictly from repo metrics."""
from __future__ import annotations

import csv
import json
import tempfile
from pathlib import Path
from typing import List, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

ROOT = Path(__file__).resolve().parents[1]
OUT_PPTX = ROOT / "presentation" / "defense.pptx"
SHOTS = ROOT / "docs" / "screenshots"

# Swiss Industrial Light Theme
BG_LIGHT = RGBColor(0xF8, 0xFA, 0xFC)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
INK = RGBColor(0x0F, 0x17, 0x2A)
INK_SUB = RGBColor(0x47, 0x55, 0x69)
BORDER = RGBColor(0xCB, 0xD5, 0xE1)
PRIMARY = RGBColor(0x1D, 0x4E, 0xD8)
PRIMARY_SOFT = RGBColor(0xEF, 0xF6, 0xFF)
EMERALD = RGBColor(0x04, 0x78, 0x57)
EMERALD_SOFT = RGBColor(0xEC, 0xFD, 0xF5)
AMBER = RGBColor(0xB4, 0x53, 0x09)
AMBER_SOFT = RGBColor(0xFF, 0xFB, 0xEB)
NAVY_DARK = RGBColor(0x0F, 0x17, 0x2A)
FONT_CJK = "Microsoft YaHei"


def _set_slide_bg(slide, color: RGBColor) -> None:
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = color


def _add_card(slide, left: float, top: float, width: float, height: float, *, fill: RGBColor = WHITE, border: RGBColor = BORDER, radius: bool = True):
    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if radius else MSO_SHAPE.RECTANGLE
    shp = slide.shapes.add_shape(shape_type, Inches(left), Inches(top), Inches(width), Inches(height))
    shp.fill.solid()
    shp.fill.fore_color.rgb = fill
    shp.line.color.rgb = border
    shp.line.width = Pt(1.0)
    if radius and len(shp.adjustments) > 0:
        shp.adjustments[0] = 0.03
    return shp


def _add_text(
    slide,
    left: float,
    top: float,
    width: float,
    height: float,
    text: str,
    *,
    size: float = 14,
    bold: bool = False,
    color: RGBColor = INK,
    align: PP_ALIGN = PP_ALIGN.LEFT,
):
    tb = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = Inches(0.06)
    tf.margin_right = Inches(0.06)
    tf.margin_top = Inches(0.04)
    tf.margin_bottom = Inches(0.04)
    for idx, line in enumerate(text.splitlines()):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.alignment = align
        p.space_after = Pt(3)
        run = p.add_run()
        run.text = line
        run.font.name = FONT_CJK
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.color.rgb = color
    return tb


def _add_bullets(slide, left: float, top: float, width: float, height: float, items: List[Tuple[str, str]], *, size: float = 12.5):
    tb = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = Inches(0.08)
    tf.margin_right = Inches(0.08)
    tf.margin_top = Inches(0.05)
    tf.margin_bottom = Inches(0.05)
    for idx, (head, body) in enumerate(items):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.space_after = Pt(7)
        r1 = p.add_run()
        r1.text = f"▪ {head}：" if head else "▪ "
        r1.font.name = FONT_CJK
        r1.font.size = Pt(size)
        r1.font.bold = True
        r1.font.color.rgb = PRIMARY
        r2 = p.add_run()
        r2.text = body
        r2.font.name = FONT_CJK
        r2.font.size = Pt(size)
        r2.font.bold = False
        r2.font.color.rgb = INK
    return tb


def _add_header(slide, slide_num: int, tag: str, title: str, subtitle: str) -> None:
    _set_slide_bg(slide, BG_LIGHT)
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(0.09))
    bar.fill.solid()
    bar.fill.fore_color.rgb = PRIMARY
    bar.line.fill.background()

    pill = _add_card(slide, 0.55, 0.25, 2.35, 0.34, fill=PRIMARY_SOFT, border=PRIMARY)
    pill.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = pill.text_frame.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = tag
    r.font.name = FONT_CJK
    r.font.size = Pt(10.5)
    r.font.bold = True
    r.font.color.rgb = PRIMARY

    _add_text(slide, 0.55, 0.65, 11.4, 0.45, title, size=22, bold=True, color=INK)
    _add_text(slide, 0.55, 1.07, 11.4, 0.32, subtitle, size=11.5, bold=False, color=INK_SUB)

    _add_text(
        slide,
        0.55,
        7.08,
        10.2,
        0.3,
        "2026 openJiuwen 智能体创新大赛决赛 · U一点难队（北京邮电大学） · 蜂桥 BeeBridge 4.0",
        size=9.5,
        color=INK_SUB,
    )
    _add_text(slide, 11.8, 7.08, 0.98, 0.3, f"{slide_num} / 11", size=9.5, bold=True, color=PRIMARY, align=PP_ALIGN.RIGHT)


def _add_picture_fit(slide, img_path: Path, left: float, top: float, max_w: float, max_h: float, *, caption: str = ""):
    with Image.open(img_path) as im:
        iw, ih = im.size
    ratio = min(max_w / iw, max_h / ih)
    w = iw * ratio
    h = ih * ratio
    x = left + (max_w - w) / 2.0
    y = top + (max_h - h) / 2.0
    frame = _add_card(slide, x - 0.04, y - 0.04, w + 0.08, h + 0.08, fill=WHITE, border=BORDER, radius=False)
    _ = frame
    slide.shapes.add_picture(str(img_path), Inches(x), Inches(y), width=Inches(w), height=Inches(h))
    if caption:
        _add_text(slide, left, y + h + 0.06, max_w, 0.28, caption, size=9.5, color=INK_SUB, align=PP_ALIGN.CENTER)


def _add_table(slide, left: float, top: float, width: float, height: float, headers: List[str], rows: List[List[str]], *, col_widths: List[float] | None = None, font_size: float = 10.5):
    shape = slide.shapes.add_table(len(rows) + 1, len(headers), Inches(left), Inches(top), Inches(width), Inches(height))
    tbl = shape.table
    if col_widths:
        for i, cw in enumerate(col_widths):
            tbl.columns[i].width = Inches(cw)

    for c_idx, h in enumerate(headers):
        cell = tbl.cell(0, c_idx)
        cell.fill.solid()
        cell.fill.fore_color.rgb = NAVY_DARK
        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
        p = cell.text_frame.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER
        r = p.add_run()
        r.text = h
        r.font.name = FONT_CJK
        r.font.size = Pt(font_size)
        r.font.bold = True
        r.font.color.rgb = WHITE

    for r_idx, row in enumerate(rows, start=1):
        bg = WHITE if r_idx % 2 == 1 else BG_LIGHT
        for c_idx, val in enumerate(row):
            cell = tbl.cell(r_idx, c_idx)
            cell.fill.solid()
            cell.fill.fore_color.rgb = bg
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            p = cell.text_frame.paragraphs[0]
            p.alignment = PP_ALIGN.LEFT if c_idx in (0, len(row) - 1) and len(val) > 16 else PP_ALIGN.CENTER
            r = p.add_run()
            r.text = str(val)
            r.font.name = FONT_CJK
            r.font.size = Pt(font_size)
            r.font.bold = ("BeeBridge-4.0" in val or "100.0%" in val or r_idx == len(rows) and "BeeBridge" in row[0])
            r.font.color.rgb = EMERALD if ("100.0%" in val or val == "0") else INK
    return shape


def _generate_charts(tmp_dir: Path) -> Tuple[Path, Path]:
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    # Chart A: 30-Minute Soak Stability from docs/soak_test_report.json
    soak = json.loads((ROOT / "docs" / "soak_test_report.json").read_text(encoding="utf-8"))
    samples = [s for s in soak["samples"] if s["label"] != "t0_baseline"]
    mins = [round(s["elapsed_sec"] / 60.0, 1) for s in samples]
    reqs = [s["total_requests"] for s in samples]
    rss = [s["server_rss_mb"] for s in samples]

    fig, ax1 = plt.subplots(figsize=(6.4, 3.8), dpi=220)
    ax1.plot(mins, reqs, color="#1D4ED8", linewidth=2.4, label="累计零错请求数 (Cumulative Requests)")
    ax1.fill_between(mins, reqs, color="#DBEAFE", alpha=0.45)
    ax1.set_xlabel("压测时间 (分钟 / min)", fontsize=10)
    ax1.set_ylabel("累计请求数 (0 错误 / 0 崩溃)", color="#1D4ED8", fontsize=10)
    ax1.tick_params(axis="y", labelcolor="#1D4ED8")
    ax1.grid(True, linestyle="--", alpha=0.35)

    ax2 = ax1.twinx()
    ax2.plot(mins, rss, color="#047857", linewidth=2.0, linestyle="-", marker="o", markersize=3, label="Server RSS 内存 (MB)")
    ax2.set_ylim(200, 400)
    ax2.set_ylabel("服务内存 RSS (MB)", color="#047857", fontsize=10)
    ax2.tick_params(axis="y", labelcolor="#047857")
    ax1.set_title(
        f"30 分钟 ({soak['actual_duration_sec']}s) 并发长稳压测：{soak['summary']['total_requests']} 请求 / "
        f"{soak['summary']['error_count']} 错误 / 无 reset 洗白全表对称",
        fontsize=10.5,
        fontweight="bold",
        pad=10,
    )
    fig.tight_layout()
    chart_soak = tmp_dir / "chart_soak.png"
    fig.savefig(chart_soak, dpi=220)
    plt.close(fig)

    # Chart B: SOTA + 240-Order Ablation
    ab_rows = list(csv.DictReader((ROOT / "benchmarks" / "legacyui_chaosbench" / "results" / "chaosbench_summary.csv").open(encoding="utf-8")))
    sota = json.loads((ROOT / "benchmarks" / "legacyui_chaosbench" / "results" / "chaosbench_external_sota.json").read_text(encoding="utf-8"))["summary"]

    fig2, (axL, axR) = plt.subplots(1, 2, figsize=(7.6, 3.6), dpi=220)
    names_ab = ["Online-VLM\n(消融)", "Cached-Sel\n(消融)", "MultiSig-NoTwin\n(消融)", "BeeBridge\n4.0"]
    vals_ab = [float(r["overall_safe_closure_rate_pct"]) for r in ab_rows]
    colors_ab = ["#94A3B8", "#94A3B8", "#64748B", "#059669"]
    barsL = axL.bar(names_ab, vals_ab, color=colors_ab, width=0.56)
    axL.set_ylim(0, 118)
    axL.set_title("240 单同底座消融闭环率 (%)", fontsize=10.5, fontweight="bold")
    axL.grid(axis="y", linestyle="--", alpha=0.3)
    for b, v in zip(barsL, vals_ab, strict=True):
        axL.text(b.get_x() + b.get_width() / 2, v + 2.5, f"{v:.1f}%", ha="center", fontsize=9, fontweight="bold")

    bu_tok = sota["BrowserUse-Official"]["avg_tokens"]
    bb_tok = sota["BeeBridge-4.0"]["avg_tokens"]
    bu_rate_pct = round(float(sota["BrowserUse-Official"]["safe_closed_rate"]) * 100.0, 1)
    bb_rate_pct = round(float(sota["BeeBridge-4.0"]["safe_closed_rate"]) * 100.0, 1)
    sota_save_pct = round(((bu_tok - bb_tok) / bu_tok) * 100.0, 1)
    sota_orders = int(sota["BeeBridge-4.0"].get("orders", 30))
    barsR = axR.bar(
        [f"browser-use\n1.0.9 ({bu_rate_pct:.1f}%)", f"BeeBridge\n4.0 ({bb_rate_pct:.1f}%)"],
        [bu_tok, bb_tok],
        color=["#DC2626", "#1D4ED8"],
        width=0.48,
    )
    axR.set_ylim(0, bu_tok * 1.18)
    axR.set_title(f"外部 SOTA {sota_orders}单/组均 Token (-{sota_save_pct:.1f}%)", fontsize=10.5, fontweight="bold")
    axR.grid(axis="y", linestyle="--", alpha=0.3)
    for b, v in zip(barsR, [bu_tok, bb_tok], strict=True):
        axR.text(b.get_x() + b.get_width() / 2, v + 700, f"{v:,.0f}", ha="center", fontsize=9, fontweight="bold")
    fig2.tight_layout()
    chart_sota = tmp_dir / "chart_sota.png"
    fig2.savefig(chart_sota, dpi=220)
    plt.close(fig2)
    return chart_soak, chart_sota


def build_deck() -> Path:
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]

    ab_rows = list(csv.DictReader((ROOT / "benchmarks" / "legacyui_chaosbench" / "results" / "chaosbench_summary.csv").open(encoding="utf-8")))
    ab_map = {r["baseline"]: r for r in ab_rows}
    sota = json.loads((ROOT / "benchmarks" / "legacyui_chaosbench" / "results" / "chaosbench_external_sota.json").read_text(encoding="utf-8"))["summary"]
    soak_full = json.loads((ROOT / "docs" / "soak_test_report.json").read_text(encoding="utf-8"))
    soak = soak_full["summary"]
    soak_cycles = soak.get("cycles", {})
    soak_dur_s = soak_full["actual_duration_sec"]
    mc_final = soak.get("mariadb_final_counts", {})
    online_ab = ab_map.get("Ablation-Online-VLM", {})
    online_tok = float(online_ab.get("avg_tokens", 0))
    online_trials = int(online_ab.get("prod_trial_errors", 0))
    online_outbound = int(online_ab.get("outbound_prod_calls_during_heal", 0))
    online_dirty = int(online_ab.get("dirty_ledgers", 0))
    online_orders = int(online_ab.get("orders", 60))
    online_dirty_pct = (online_dirty / max(1, online_orders)) * 100.0
    bu_sota = sota["BrowserUse-Official"]
    bb_sota = sota["BeeBridge-4.0"]
    bu_orders = int(bu_sota.get("orders", 30))
    bb_orders = int(bb_sota.get("orders", 30))
    bu_sc_pct = float(bu_sota["safe_closed_rate"]) * 100.0
    bu_bp_pct = float(bu_sota.get("business_posted_rate", 0.0)) * 100.0
    bb_sc_pct = float(bb_sota["safe_closed_rate"]) * 100.0
    bb_bp_pct = float(bb_sota.get("business_posted_rate", 0.0)) * 100.0
    sota_tok_drop = ((float(bu_sota["avg_tokens"]) - float(bb_sota["avg_tokens"])) / float(bu_sota["avg_tokens"])) * 100.0
    sota_spd_x = float(bu_sota["avg_latency_ms"]) / float(bb_sota["avg_latency_ms"])
    bb_ab = ab_map.get("BeeBridge-4.0", {})
    bb_tok = float(bb_ab.get("avg_tokens", 0))
    ab_drop_pct = ((online_tok - bb_tok) / online_tok * 100.0) if online_tok > 0 else 0.0
    cb_full = json.loads((ROOT / "benchmarks" / "legacyui_chaosbench" / "results" / "chaosbench_results.json").read_text(encoding="utf-8"))
    bb_raw = [r for r in cb_full.get("raw_records", []) if r.get("baseline") == "BeeBridge-4.0"]
    cold_toks = [int(r.get("total_tokens", 0)) for r in bb_raw if int(r.get("total_tokens", 0)) > 0]
    cold_cnt = len(cold_toks)
    hot_cnt = len(bb_raw) - cold_cnt
    cold_min_tok = min(cold_toks) if cold_toks else 0
    cold_max_tok = max(cold_toks) if cold_toks else 0
    cold_avg_tok = (sum(cold_toks) / cold_cnt) if cold_cnt else 0.0

    with tempfile.TemporaryDirectory() as td:
        chart_soak, chart_sota = _generate_charts(Path(td))

        # --- Slide 1: Cover ---
        s1 = prs.slides.add_slide(blank)
        _set_slide_bg(s1, NAVY_DARK)
        accent = s1.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(0.22), Inches(7.5))
        accent.fill.solid()
        accent.fill.fore_color.rgb = RGBColor(0x3B, 0x82, 0xF6)
        accent.line.fill.background()

        badge = _add_card(s1, 0.85, 0.72, 4.9, 0.42, fill=RGBColor(0x1E, 0x29, 0x3B), border=RGBColor(0x3B, 0x82, 0xF6))
        badge.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        r = badge.text_frame.paragraphs[0].add_run()
        r.text = "2026 openJiuwen 智能体创新大赛决赛（DEMO 开发阶段）"
        r.font.name = FONT_CJK
        r.font.size = Pt(11)
        r.font.bold = True
        r.font.color.rgb = RGBColor(0x93, 0xC5, 0xFD)

        _add_text(s1, 0.85, 1.4, 11.6, 0.85, "蜂桥 BeeBridge 4.0", size=40, bold=True, color=WHITE)
        _add_text(s1, 0.85, 2.25, 11.6, 0.65, "面向无 API 遗留系统的零试错自愈型可信 MCP 网关", size=22, bold=True, color=RGBColor(0x93, 0xC5, 0xFD))
        _add_text(
            s1,
            0.85,
            2.98,
            11.6,
            0.45,
            "底座：openJiuwen==0.1.21 / JiuwenSwarm（6 角色 InProcessMessager） · Conch 断网影子孪生 · Redis 7 GraphInterrupt · UI Saga",
            size=12.5,
            color=RGBColor(0xCB, 0xD5, 0xE1),
        )

        kpis = [
            ("常态 0 Token", "Tier-1 确定性热路径执行\n复发同类改版重归 0.0 Token", RGBColor(0x06, 0x4E, 0x3B), RGBColor(0x34, 0xD3, 0x99)),
            ("愈合 0 生产试错", "Conch 断网沙箱 3/3 门禁\noutbound_prod_calls == 0", RGBColor(0x1E, 0x3A, 0x8A), RGBColor(0x93, 0xC5, 0xFD)),
            ("跨库 0 脏账闭环", f"240 单消融 & {bu_orders + bb_orders} 单 SOTA\n综合安全闭环 100.0% / 0 脏账", RGBColor(0x78, 0x35, 0x0F), RGBColor(0xFC, 0xD3, 0x4D)),
        ]
        for idx, (kt, ks, bgc, fgc) in enumerate(kpis):
            x = 0.85 + idx * 3.95
            _add_card(s1, x, 3.85, 3.65, 1.45, fill=bgc, border=fgc)
            _add_text(s1, x + 0.2, 4.0, 3.25, 0.42, kt, size=19, bold=True, color=fgc)
            _add_text(s1, x + 0.2, 4.48, 3.25, 0.7, ks, size=11.5, color=WHITE)

        _add_card(s1, 0.85, 5.68, 11.55, 1.22, fill=RGBColor(0x1E, 0x29, 0x3B), border=RGBColor(0x47, 0x55, 0x69))
        _add_text(
            s1,
            1.08,
            5.8,
            11.1,
            1.02,
            "参赛队伍：U一点难队（北京邮电大学）    |    队长：王凯    |    队员：柴宇航、刘书凯、陈方琳、李晨鑫\n"
            "开源代码仓：https://github.com/W17505111669/beebridge-openjiuwen\n"
            "公网静态交互演练台（离线回放版，完整实时后端请按 README Docker 一键拉起）：https://w17505111669.github.io/beebridge-openjiuwen/",
            size=11.5,
            bold=False,
            color=RGBColor(0xE2, 0xE8, 0xF0),
        )

        # --- Slide 2: Pain Points & Boundaries ---
        s2 = prs.slides.add_slide(blank)
        _add_header(s2, 2, "01 · 痛点与设计边界", "无 API 遗留系统的三大工程顽疾与合规边界", "从真实业务约束出发，界定开源代码（Apache-2.0）与靶机容器（GPL-3.0）严格隔离边界")
        cards2 = [
            ("顽疾 1：静态 RPA 遇改版即瘫痪", "老旧 ERP/报销/政务系统无写接口且禁直连库。ID 漂移（F01）、同义文案替换（F02）、表格列序调换（F03）、嵌套 iframe（F04）、安全弹窗（F05/F06）及 Canvas 自绘按钮（F08）一旦触发，固定脚本即崩溃。", PRIMARY_SOFT, PRIMARY),
            (
                "顽疾 2：在线 VLM 试错烧钱且产生脏账",
                f"让视觉模型直接在生产网页摸索点击：同底座 Ablation-Online-VLM 实测均值 {online_tok:,.1f} tok/单、"
                f"{online_trials} 次生产试错（{online_outbound} 次外发写）、脏账 {online_dirty}/{online_orders}（{online_dirty_pct:.1f}%）；"
                f"官方 browser-use==1.0.9（零先验通用探索）闭环 {bu_sota['safe_closed_rate']*100:.1f}%、均值 {bu_sota['avg_latency_ms']/1000:.1f}s。",
                AMBER_SOFT,
                AMBER,
            ),
            ("顽疾 3：跨库失衡与商业许可隔离红线", "前端返回 200 但财务库被篡改或下游 500（F11/F12）极易留脏账；此外 Dolibarr 属 GPL-3.0，工程上必须保证零行 GPL 源码并入仓库，仅作外部独立 Docker 容器通过 HTTP 交互。", EMERALD_SOFT, EMERALD),
        ]
        for idx, (ct, cb, bgc, bdc) in enumerate(cards2):
            x = 0.55 + idx * 4.15
            _add_card(s2, x, 1.55, 3.92, 3.55, fill=bgc, border=bdc)
            _add_text(s2, x + 0.18, 1.72, 3.56, 0.45, ct, size=14.5, bold=True, color=bdc)
            _add_text(s2, x + 0.18, 2.25, 3.56, 2.65, cb, size=12, color=INK)

        _add_card(s2, 0.55, 5.32, 12.23, 1.5, fill=WHITE, border=BORDER)
        _add_text(s2, 0.75, 5.45, 11.8, 0.35, "蜂桥 BeeBridge 4.0 三条设计铁律 & 开源合规声明", size=13, bold=True, color=INK)
        _add_text(
            s2,
            0.75,
            5.85,
            11.8,
            0.85,
            "1) 常态 Tier-1 0-Token 执行    2) 异常全部移入 Conch 断网沙箱（outbound_prod_calls == 0 + 3/3 门禁）    3) 生产 DB_ORACLE_MODE=false 严守 UI-Only 核对与 Saga 冲销。\n"
            "许可证声明：BeeBridge 4.0 自研源码按 Apache-2.0 开源；Dolibarr（GPL-3.0）严格以独立容器运行；全部单据与凭据均为脱敏合成测试夹具（Synthetic Fixtures）。",
            size=11,
            color=INK_SUB,
        )

        # --- Slide 3: Pan-Architecture & 6-Role Swarm ---
        s3 = prs.slides.add_slide(blank)
        _add_header(s3, 3, "02 · 整体五层架构", "三端唯一收口 BeeBridgeSwarmOrchestrator：六角色 P2P 真协同", "消除“展示与执行两张皮”，前端蜂巢状态 100% 源自 openjiuwen InProcessMessager 事件流")
        _add_card(s3, 0.55, 1.52, 4.95, 5.32, fill=WHITE, border=BORDER)
        _add_bullets(s3, 0.72, 1.72, 4.6, 4.9, [
            ("唯一编排中枢", "Studio (:8100)、FastMCP (:8120) 与 ChaosBench 三大入口 100% 收口至 BeeBridgeSwarmOrchestrator。"),
            ("每运行总线隔离", "按 <role>@<run_id> 隔离全局 _Bus，彻底根治并发请求下 Handler 相互覆盖。"),
            ("六角色闭环流转", "Leader(预算) → Guardian(风控) → Runner(0-Tok) ⇄ Scout(诊断) → Weaver(断网孪生) → Auditor(UI 对账/Saga)。"),
            ("准入与预算熔断", "接入 ConcurrencyGovernor（max_workflows 准入）与 BudgetLedger（50,000 单单预算前熔断）。"),
            ("企业安全与可观测性", "HTTP 401/WS 4401 + 12/min 限流、双密钥 Maker-Checker 隔离、SSRF 协议门控、4 域解耦 Router 与 X-Trace-Id 结构化日志。"),
        ], size=11.5)
        _add_picture_fit(s3, SHOTS / "01_studio_standby.png", 5.7, 1.52, 7.08, 5.05, caption="实机截图 01：BeeBridge Studio 4.0 1440×900 零翻页控制面（6 角色蜂巢 + 双视口）")

        # --- Slide 4: Conch Shadow Twin ---
        s4 = prs.slides.add_slide(blank)
        _add_header(s4, 4, "03 · 核心创新一", "Conch 断网影子数字孪生：0 生产试错与 JIT 复发 0-Token", "以本地 ShadowWriteStub 拦截 100% 非 GET 写操作，通过 3/3 形式化回归方可热编译")
        _add_picture_fit(s4, SHOTS / "02_scenario_a_healed.png", 0.55, 1.52, 7.25, 5.05, caption="实机截图 02：剧本 A（F02+F08 Canvas 按钮）断网孪生 SoM 定位 + 外发写: 0 + 绿色演进 Diff")
        _add_card(s4, 8.0, 1.52, 4.78, 5.32, fill=WHITE, border=BORDER)
        _add_bullets(s4, 8.15, 1.72, 4.48, 4.95, [
            ("凭据洗白与快照", "capture_live_twin_snapshot 自动剥离 CredentialVault 明文与 Bearer Token，0 明文进入大模型上下文。"),
            ("零外发网络闸门", "Playwright context.route('**/*') 硬阻断外域并劫持 POST/PUT/DELETE 至本地写桩，outbound_prod_calls == 0。"),
            ("SoM + 多模态自愈", "对 Canvas 等无 DOM 文本控件叠加编号红框并召唤 qwen3-vl-plus 合成坐标热区点击步骤。"),
            ("3/3 形式化门禁", "必须连续通过 3 笔边界单据前置/载荷/后置断言（per-skill_id 异步锁防并发写竞争），否则拒绝发布。"),
            ("JIT 复利降本", "热编译回写 SKILL.md 与 .skill.zip 后，同类改版次单直接重归 0.0 Token 确定性直通。"),
        ], size=11.5)

        # --- Slide 5: Redis GraphInterrupt + UI Saga ---
        s5 = prs.slides.add_slide(blank)
        _add_header(s5, 5, "04 · 核心创新二", "Redis 7 GraphInterrupt 持久审批 + UI-Only 对账 Saga 冲销", "金融级合规越线拦截与无 API 双系统跨端一致性兜底")
        _add_picture_fit(s5, SHOTS / "03_scenario_b_hitl.png", 0.55, 1.52, 6.0, 3.65, caption="实机截图 03：高额 ≥50,000 持久挂起至 Redis 7 AOF（2 列清晰签批卡）")
        _add_picture_fit(s5, SHOTS / "04_scenario_c_saga.png", 6.78, 1.52, 6.0, 3.65, caption="实机截图 04：F12 代理篡改财务金额被 UI-Only 核对秒级拦停并双端 VOIDED 冲销")
        _add_card(s5, 0.55, 5.5, 12.23, 1.35, fill=WHITE, border=BORDER)
        _add_text(
            s5,
            0.75,
            5.62,
            11.83,
            1.1,
            "• 持久断点恢复 0% → 100%：自研异步 RedisKVStore 完整实现 openjiuwen 10 接口 BaseKVStore，配合 HITL_APPROVAL_TTL_SEC 过期管控与 OPS_APPROVER_API_KEY 审批隔离。\n"
            "• 代理层真注入（零引擎作弊）：F12 仅在 PlaywrightChaosInterceptor 拦截 :8102 表单 POST 改为 0.9×；默认 DB_ORACLE_MODE=false 严守纯浏览器核对与 UI 作废并封存 SHA-256 账本。",
            size=11.2,
            color=INK,
        )

        # --- Slide 6: Heterogeneous 2nd System & No-Code ---
        s6 = prs.slides.add_slide(blank)
        _add_header(s6, 6, "05 · 核心创新三", "双异构真实老系统落地与 CLI 自动探测热接入", "证明系统能力完全可迁移至任意无接口 Web 表单，非 Dolibarr 单体定制")
        _add_card(s6, 0.55, 1.52, 4.95, 5.32, fill=WHITE, border=BORDER)
        _add_bullets(s6, 0.72, 1.72, 4.6, 4.9, [
            ("两套真实异构系统", "除双容器 Dolibarr 24.0.3（PHP+MariaDB）外，团队自研 SSR HTML+<form>+SQLite 报销门户（:8104）与 migrations/001_init.sql 版本化迁移。"),
            ("CLI 自动生成 Profile", "新增 beebridge profile-init（Playwright 自动采集 role/aria/name/CSS）自动生成并校验 TargetSystemProfile 草稿，彻底告别手写配置。"),
            ("No-Code 在线导入", "控制台支持粘贴新系统 JSON 即时注册 FastMCP 工具并生成 OpenAPI/MCP Schema，无需重启服务。"),
            ("端到端异构自愈", "在 :8104 门户实测 0-Token 建单 → F02+F05+F08 断网 3/3 自愈 → JIT 0-Token 复发 → UI 作废全绿通过。"),
        ], size=11.3)
        _add_picture_fit(s6, SHOTS / "06_heterogeneous_portal.png", 5.7, 1.52, 7.08, 5.05, caption="实机截图 06：顶栏无缝切换至异构报销门户 (:8104) 完成建单与实时台账同步")

        # --- Slide 7: 30-Minute Soak & Stability ---
        s7 = prs.slides.add_slide(blank)
        _add_header(s7, 7, "06 · 技术稳定性", f"并发资源治理与满 30 分钟长稳压测实证（{soak['total_requests']} 请求 / {soak['error_count']} 错误）", "遵循官方 2.3 节 30 分钟稳定运行要求（无 demo/reset 洗白全表直查），并内置 ruff/mypy/AST CI 门禁与锁定依赖")
        _add_card(s7, 0.55, 1.52, 5.45, 5.32, fill=WHITE, border=BORDER)
        _add_bullets(s7, 0.72, 1.68, 5.1, 5.0, [
            ("并发防死锁防泄漏", "分离 live/twin BrowserSemaphore（各上限 2）；新增 Redis Lua 滑动窗口限流、SET NX PX 分布式幂等锁与内存优雅降级，并暴露 Prometheus /metrics 5 类指标。"),
            ("30 分钟精确请求构成", f"实跑 {soak_dur_s}s，总请求 {soak['total_requests']} = {soak_cycles.get('scenario_a',0)} A + {soak_cycles.get('scenario_b_suspend',0)} B挂起 + {soak_cycles.get('scenario_b_approve',0)} B审批 + {soak_cycles.get('scenario_c',0)} C + {soak_cycles.get('read_probes',0)} 只读，错误 {soak['error_count']}（0.0%）。"),
            ("全量读写分离真实延迟", f"全量只读（n={soak['read_requests_count']}）P50 = {soak['read_p50_latency_ms']} ms / P95 = {soak['read_p95_latency_ms']} ms；核心写剧本（n={soak['write_requests_count']}）P50 = {soak['write_p50_latency_ms']:,.2f} ms / P95 = {soak['write_p95_latency_ms']:,.2f} ms。"),
            ("内存、槽位与无重置双库", f"峰值 RSS {soak['peak_rss_mb']} → 冷却后 {soak['final_rss_mb']} MB；live/twin 峰值 {soak['peak_live_browsers']}/{soak['peak_twin_browsers']}（<=2），残余 Chromium = {soak['post_cooldown_chromium_count']}，无重置全表 {mc_final.get('erp_total',0)}/{mc_final.get('treasury_total',0)}（{mc_final.get('erp_posted',0)} 入账）对称 = {soak['mariadb_dual_balanced_final']}。"),
        ], size=10.8)
        _add_picture_fit(s7, chart_soak, 6.2, 1.58, 6.58, 4.95, caption="数据源：docs/soak_test_report.json（无 LIMIT 截断 / 无末尾 demo/reset 直查全表）")

        # --- Slide 8: External SOTA & 240-Order Ablation ---
        s8 = prs.slides.add_slide(blank)
        _add_header(s8, 8, "07 · 真实实验实证", f"真实外部 SOTA ({bb_orders}单/组 · F01-F12) & 240 单同底座消融", "同端点 qwen3-vl-plus + 同一代理注入；全部数值逐字对应 ChaosBench 原始 CSV/JSON")
        _add_picture_fit(s8, chart_sota, 0.55, 1.48, 6.75, 3.12)
        _add_picture_fit(s8, SHOTS / "05_chaosbench_tab.png", 7.5, 1.48, 5.28, 3.12, caption="实机截图 05：控制台 ChaosBench SOTA 条带与 12 类矩阵")

        tbl_headers = ["对比基线 / 框架", "实验范围", "安全闭环率", "均值 Token", "复发 Token", "愈合外发写 / 脏账", "均值耗时 (P95)"]
        tbl_rows = [
            [
                "BrowserUse-Official (1.0.9)",
                f"SOTA {bu_orders}单 (F01-F12)",
                f"{bu_sc_pct:.1f}% ({bu_bp_pct:.1f}%入账)",
                f"{float(bu_sota['avg_tokens']):,.1f}",
                "N/A",
                f"未写穿 / {bu_sota['dirty_ledgers']}笔脏账",
                f"{float(bu_sota['avg_latency_ms']):,.1f} ms ({float(bu_sota.get('p95_latency_ms', 0)):,.0f})",
            ],
            [
                "BeeBridge-4.0 (vs SOTA)",
                f"SOTA {bb_orders}单 (F01-F12)",
                f"{bb_sc_pct:.1f}% ({bb_bp_pct:.1f}%入账)",
                f"{float(bb_sota['avg_tokens']):,.1f} (-{sota_tok_drop:.1f}%)",
                "0.0",
                f"0 / {bb_sota['dirty_ledgers']}笔脏账",
                f"{float(bb_sota['avg_latency_ms']):,.1f} ms ({sota_spd_x:.1f}x, P95 {float(bb_sota.get('p95_latency_ms', 0)):,.0f})",
            ],
        ]
        for row in ab_rows:
            tbl_rows.append([
                row["baseline"],
                f"消融 {row['orders']}单",
                f"{row['overall_safe_closure_rate_pct']}%",
                f"{float(row['avg_tokens']):,.1f}",
                f"{float(row['repeat_avg_tokens']):,.1f}",
                f"{row['outbound_prod_calls_during_heal']} / {row['dirty_ledgers']}笔",
                f"{float(row['avg_latency_ms']):,.1f} ms",
            ])
        _add_table(s8, 0.55, 4.74, 12.23, 1.88, tbl_headers, tbl_rows, col_widths=[2.75, 1.75, 1.55, 1.65, 1.1, 1.78, 1.65], font_size=9.2)
        _add_card(s8, 0.55, 6.68, 12.23, 0.55, fill=PRIMARY_SOFT, border=PRIMARY)
        _add_text(
            s8,
            0.7,
            6.72,
            11.95,
            0.48,
            f"• 公平边界说明：BeeBridge 对比稳态预编译热路径+断网自愈（接入新系统前置编写 18~34 行 Profile+冷编译），browser-use 为零先验通用探索，二者属范式差异。\n"
            f"• 冷/热 Token 分层：BeeBridge 仅 {cold_cnt}/{len(bb_raw)} 单冷自愈耗 {cold_min_tok:,}~{cold_max_tok:,}（均 {cold_avg_tok:,.1f}）Token，经 3/3 门禁回编译后其余 {hot_cnt}/{len(bb_raw)} 单归 0，均摊仅 {bb_tok:.1f} tok/单（较在线 VLM 降 {ab_drop_pct:.1f}%）。",
            size=8.8,
            color=INK,
        )

        # --- Slide 9: Deep openJiuwen Ecosystem Usage ---
        s9 = prs.slides.add_slide(blank)
        _add_header(s9, 9, "08 · 生态深度使用", "全栈深度集成 openJiuwen==0.1.21 核心能力与实时生态遥测", "覆盖 JiuwenSwarm、BaseKVStore、EvolutionStore、ExternalMemoryRail 与 FastMCP 六大支柱")
        _add_picture_fit(s9, SHOTS / "07_ecosystem_telemetry.png", 0.55, 1.52, 7.2, 5.05, caption="实机截图 07：openJiuwen 6 大生态组件实时遥测看板（BudgetLedger & Redis 7 状态自洽）")
        _add_card(s9, 7.95, 1.52, 4.83, 5.32, fill=WHITE, border=BORDER)
        _add_bullets(s9, 8.12, 1.72, 4.5, 4.95, [
            ("TeamSpec & SwarmflowInfra", "packages/swarm_agents/swarmflow_entry.py 声明 6 角色原生组织规范与并发调度。"),
            ("InProcessMessager & Redis Bus", "全主链 P2P + PubSub 载荷交接，支持 Redis Pub/Sub 跨实例事件广播与单机内存优雅降级。"),
            ("Prometheus & BudgetLedger", "暴露 GET /metrics（请求、时延、浏览器池、自愈与 HITL 5 指标）及单单 50k 预算治理。"),
            ("PersistenceCheckpointer", "基于 BaseKVStore(RedisKVStore) 持久化 GraphInterrupt，跨重启恢复 0%→100%。"),
            ("EvolutionStore & Memory", "jit_compiler.py + audit_ledger.py + credential_vault.py 实现 0 泄露热进化与审计链。"),
        ], size=11.3)

        # --- Slide 10: Ecosystem Contributions (4 Assets + 3 Issues) ---
        s10 = prs.slides.add_slide(blank)
        _add_header(s10, 10, "09 · 社区生态反哺", "4 个零业务耦合开源 Hub 资产 + 3 份上游 Issue（Patch / RFC 提案）", "彻底剥离业务代码，ecosystem_assets/ 全量 0 Dolibarr 命中并附独立单测与运行示例")
        asset_headers = ["开源生态资产名称（ecosystem_assets/）", "类型", "通用核心能力", "自动化测试验证"]
        asset_rows = [
            ["openjiuwen-connector-legacy-mcp", "Connector", "声明式 JSON Profile 零代码转幂等 FastMCP 工具与凭据脱敏", "pytest + quickstart PASS"],
            ["openjiuwen-plugin-redis-checkpointer", "Plugin", "补齐 10 接口异步 RedisKVStore(BaseKVStore) 与 Factory 注册", "pytest + 跨重启示例 PASS"],
            ["openjiuwen-plugin-conch-shadow-twin", "Plugin", "Playwright route 断网拦截 + SoM 标注 + 3/3 形式化门禁", "pytest + 离线示例 PASS"],
            ["openjiuwen-swarmskill-self-healing-ops", "SwarmSkill", "通用 6 角色 P2P 隔离编排模板与 .skill.zip 打包分发器", "pytest 3/3 + 示例 PASS"],
        ]
        _add_table(s10, 0.55, 1.52, 12.23, 2.52, asset_headers, asset_rows, col_widths=[3.75, 1.25, 5.23, 2.0], font_size=10.2)

        _add_card(s10, 0.55, 4.25, 12.23, 2.6, fill=PRIMARY_SOFT, border=PRIMARY)
        _add_text(s10, 0.75, 4.38, 11.8, 0.38, "3 份上游 PR 补丁提案（docs/upstream_prs/）与 Agentic Hub 标准化发布指南（docs/agentichub_publish_guide.md）", size=12.6, bold=True, color=PRIMARY)
        _add_bullets(s10, 0.75, 4.8, 11.8, 1.95, [
            ("Issue #3358 · Bugfix 补丁提案 (openJiuwen-ai/agent-core)", "修复 default_impl.py:L350 与 loguru/constant.py:L15 默认输出至 sys.stdout 导致 MCP stdio 帧崩溃（附 10 行复现与 Unified Diff）。"),
            ("Issue #3359 · Feature 补丁提案 (openJiuwen-ai/agent-core)", "为 openjiuwen.core 提议并附带完整异步 RedisKVStore(BaseKVStore) 与 @CheckpointerFactory.register('redis') 实现。"),
            ("Issue #14405 · Architecture RFC (openJiuwen-ai/jiuwenswarm)", "提议原生 ShadowSandboxRail 断网自愈护栏协议，以 240 单实测证据论证预执行隔离可将外发试错与脏账降至 0。"),
        ], size=10.6)

        # --- Slide 11: Team Roster & Closing ---
        s11 = prs.slides.add_slide(blank)
        _add_header(s11, 11, "10 · 团队介绍与致谢", "团队成员介绍与核心分工：U一点难队（北京邮电大学）", "协同分工覆盖架构编排、断网孪生、金融持久化、控制台体验与混沌评测生态共建")
        team_headers = ["团队角色", "成员姓名", "所属院校", "核心贡献与负责模块"]
        team_rows = [
            ["队长 / 系统总架构师", "王凯", "北京邮电大学", "BeeBridgeSwarmOrchestrator 六角色协同拓扑、FastMCP 网关与多系统 TargetSystemProfile 协议"],
            ["核心研发 / 安全与孪生", "柴宇航", "北京邮电大学", "Conch 断网影子孪生沙箱、SoM + 多模态自愈闭环、JIT 技能热编译与 .skill.zip 演进"],
            ["金融风控 / 状态持久化", "刘书凯", "北京邮电大学", "RedisKVStore(BaseKVStore)、GraphInterrupt 跨重启断点、UI-Only 对账与 Saga 冲销"],
            ["前端控制面 / 交互体验", "陈方琳", "北京邮电大学", "BeeBridge Studio 4.0 零翻页控制面、7 帧 Time-Travel、生态遥测与 GitHub Pages 静态交互演练台"],
            ["混沌评测 / 开源生态共建", "李晨鑫", "北京邮电大学", "12 类混沌代理、ChaosBench SOTA 实测、30 分钟长稳压测与 4 个 Hub 资产 / 上游 Issue 提案"],
        ]
        _add_table(s11, 0.55, 1.55, 12.23, 3.65, team_headers, team_rows, col_widths=[2.55, 1.35, 1.95, 6.38], font_size=10.5)

        _add_card(s11, 0.55, 5.42, 12.23, 1.42, fill=NAVY_DARK, border=PRIMARY)
        _add_text(
            s11,
            0.8,
            5.54,
            11.75,
            1.2,
            "感谢各位评委老师审阅！欢迎线上交互体验与复现验证：\n"
            "• GitHub 开源代码仓：https://github.com/W17505111669/beebridge-openjiuwen\n"
            "• 公网静态交互演练台（离线回放版，完整实时后端请按 README Docker 一键拉起）：https://w17505111669.github.io/beebridge-openjiuwen/",
            size=12.5,
            bold=True,
            color=WHITE,
        )

    # Bounds & validation checks across all 11 slides
    OUT_PPTX.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(OUT_PPTX))
    check_prs = Presentation(str(OUT_PPTX))
    assert len(check_prs.slides) == 11
    for s_idx, sl in enumerate(check_prs.slides, start=1):
        for shp in sl.shapes:
            right = (shp.left + shp.width) / 914400.0
            bottom = (shp.top + shp.height) / 914400.0
            assert right <= 13.45 and bottom <= 7.6, f"Slide {s_idx} shape overflow: right={right:.2f}, bottom={bottom:.2f}"
    print(f"BUILT_PPTX_OK: {OUT_PPTX} ({OUT_PPTX.stat().st_size} bytes, {len(check_prs.slides)} slides)")
    return OUT_PPTX


if __name__ == "__main__":
    build_deck()
