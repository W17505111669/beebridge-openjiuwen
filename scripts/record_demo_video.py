"""Record live end-to-end competition demonstration video (demo/demo_video.mp4) against BeeBridge Studio (:8100)."""
from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx
import imageio_ffmpeg
from playwright.async_api import Page, async_playwright

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from packages.openjiuwen_legacy_mcp.config import get_settings
from scripts.cleanup_dirty_records import cleanup_dirty_records, cleanup_expense_portal_records

OUT_MP4 = ROOT / "demo" / "demo_video.mp4"


async def _set_caption(page: Page, step_tag: str, text: str) -> None:
    await page.evaluate(
        """([tag, txt]) => {
            let box = document.getElementById('beebridge-demo-caption');
            if (!box) {
                box = document.createElement('div');
                box.id = 'beebridge-demo-caption';
                box.style.cssText = [
                    'position:fixed',
                    'left:50%',
                    'bottom:14px',
                    'transform:translateX(-50%)',
                    'z-index:999999',
                    'pointer-events:none',
                    'background:rgba(15,23,42,0.88)',
                    'color:#F8FAFC',
                    'border:1px solid rgba(59,130,246,0.55)',
                    'border-radius:999px',
                    'padding:7px 18px',
                    'font:600 13px/1.35 "Microsoft YaHei",system-ui,sans-serif',
                    'box-shadow:0 8px 24px rgba(15,23,42,0.28)',
                    'max-width:86vw',
                    'white-space:nowrap',
                    'overflow:hidden',
                    'text-overflow:ellipsis'
                ].join(';');
                document.body.appendChild(box);
            }
            box.innerHTML = `<span style="color:#60A5FA;margin-right:8px;">[${tag}]</span>${txt}`;
        }""",
        [step_tag, text],
    )


async def record_live_demo() -> Path:
    cfg = get_settings()
    base_url = f"http://127.0.0.1:{cfg.ops_console_port}"
    api_key = cfg.ops_console_api_key

    async with httpx.AsyncClient(timeout=30.0) as cli:
        r = await cli.post(f"{base_url}/api/demo/reset", headers={"X-API-Key": api_key})
        r.raise_for_status()

    OUT_MP4.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="bb_rec_"))
    console_errors: list[str] = []
    webm_path: Path | None = None

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(
                viewport={"width": 1280, "height": 720},
                record_video_dir=str(tmp_dir),
                record_video_size={"width": 1280, "height": 720},
            )
            page = await context.new_page()
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)

            # Scene 1: Auth unlock, standby overview & bilingual switch
            await page.goto(f"{base_url}?api_key={api_key}", wait_until="domcontentloaded")
            await page.wait_for_function(
                "() => document.querySelector('#wsStatusBadge')?.dataset.wsMode === 'live' && document.querySelector('#liveProdScreenshot')?.naturalWidth > 200",
                timeout=15000,
            )
            await _set_caption(page, "1/7 控制面与双语", "蜂桥 BeeBridge 4.0：企业零死角鉴权解锁 WS LIVE · 支持中/英秒级切换与 6 角色蜂巢监控")
            await page.wait_for_timeout(2600)
            await page.click("#langToggleBtn")
            await page.wait_for_timeout(1400)
            await page.click("#langToggleBtn")
            await page.wait_for_timeout(1200)

            # Scene 2: Scenario A (F02+F08 Canvas Conch 0-outbound self-healing + 3/3 modal + 7-frame Time-Travel)
            await _set_caption(page, "2/7 剧本A 断网自愈", "注入 F02+F08 Canvas 图形按钮故障 → Scout+Weaver 在 Conch 断网沙箱 SoM 定位与 3/3 自愈（外发写: 0）")
            await page.click("#btnScenarioA")
            await page.wait_for_function(
                "() => { const t = document.querySelector('#triggerFeedback')?.innerText || ''; return t.includes('POSTED') && t.includes('SCN-A-'); }",
                timeout=90000,
            )
            await page.wait_for_timeout(2400)

            await _set_caption(page, "2/7 形式化验证", "打开 Conch 影子孪生 3/3 不变量检验报告：拦截 3 次写流量、真实生产外发=0，JIT 热回编译实现复发 0-Token")
            await page.click("#vpTwinBadge")
            await page.wait_for_selector("#twinVerifyModalBackdrop.open", timeout=3000)
            await page.wait_for_timeout(3200)
            await page.click("#closeTwinModalBtn")
            await page.wait_for_timeout(800)

            await _set_caption(page, "2/7 时光溯源回放", "拖动 7 帧 Time-Travel 轴直观回看 故障爆发 → 孪生接管 → SoM+VLM → 回归编译 全过程")
            for idx in (1, 3, 4):
                await page.locator("#scrubberRange").fill(str(idx))
                await page.locator("#scrubberRange").dispatch_event("input")
                await page.wait_for_timeout(1100)
            await page.click("#resumeLiveViewBtn")
            await page.wait_for_timeout(900)

            # Scene 3: Scenario B (>=50,000 Redis7 GraphInterrupt HITL)
            await _set_caption(page, "3/7 剧本B 高额HITL", "单笔 ¥68,500 >= 50,000 触发 Guardian 风控门控，持久化挂起至 Redis 7 AOF（跨重启 100% 恢复）")
            await page.click("#btnScenarioB")
            await page.wait_for_function(
                "() => (document.querySelector('#hitlInterruptId')?.innerText || '').startsWith('INT-')",
                timeout=25000,
            )
            await page.wait_for_timeout(3000)
            await _set_caption(page, "3/7 审批放行续跑", "点击「批准放行」恢复断点上下文，自动写通 Dolibarr ERP 与 Treasury 并完成 UI 对账")
            await page.click("#hitlApproveBtn")
            await page.wait_for_function(
                "() => document.querySelector('#hitlInterruptId')?.innerText === '无断点'",
                timeout=60000,
            )
            await page.wait_for_timeout(2000)

            # Scene 4: Scenario C (F12 Proxy Tamper -> UI Saga Rollback)
            await _set_caption(page, "4/7 剧本C 代理篡改冲销", "混沌代理注入 F12（篡改财务金额 0.9×）→ UI-Only 对账精准捕获并触发双端 Saga VOIDED，0 脏账")
            await page.click("#btnScenarioC")
            await page.wait_for_function(
                "() => (document.querySelector('#triggerFeedback')?.innerText || '').includes('ROLLED_BACK')",
                timeout=90000,
            )
            await page.wait_for_timeout(2600)

            # Scene 5: 2nd Heterogeneous System (:8104) + No-Code Profile Import Modal
            await _set_caption(page, "5/7 双异构真实老系统", "顶栏无缝切换至自研第二异构报销老系统 (:8104 SSR+SQLite)，零核心改码通过断网孪生自愈入账")
            await page.select_option("#targetProfileSelect", "legacy-expense-portal")
            await page.wait_for_timeout(1200)
            await page.click("#btnScenarioA")
            await page.wait_for_function(
                "() => { const t = document.querySelector('#triggerFeedback')?.innerText || ''; return t.includes('POSTED') && t.includes('EXP-A-'); }",
                timeout=90000,
            )
            await page.wait_for_timeout(2200)

            await _set_caption(page, "5/7 Zero-Code 热接入", "通过无代码 Profile 导入弹窗声明 18-34 行 JSON，即可即时注册新系统的幂等 FastMCP 工具")
            await page.click("#openManualDrawerBtn")
            await page.wait_for_timeout(700)
            await page.click("#openProfileModalBtn")
            await page.wait_for_selector("#profileImportModalBackdrop.open", timeout=3000)
            await page.wait_for_timeout(1000)
            await page.click("#btnSubmitProfileImport")
            await page.wait_for_function(
                "() => (document.querySelector('#profileImportStatus')?.className || '').includes('live')",
                timeout=8000,
            )
            await page.wait_for_timeout(2600)
            await page.click("#closeProfileModalBtn")
            await page.wait_for_timeout(700)

            # Scene 6: ChaosBench SOTA vs browser-use 1.0.9 + 240-Order Ablation
            await _set_caption(page, "6/7 SOTA 与消融实测", "vs 官方 browser-use==1.0.9：安全闭环 25%→100%、Token 降 90.6%、速度 8.9×；240 单同底座消融 0 脏账")
            await page.click("#tabBtnBench")
            await page.wait_for_timeout(4800)

            # Scene 7: SHA-256 Tamper Audit + openJiuwen 6-Component Telemetry
            await _set_caption(page, "7/7 防篡改账本与生态遥测", "点击「模拟篡改检测」秒级捕获哈希异常；切换「openJiuwen 生态遥测」实时观测 6 大社区组件健康态")
            await page.click("#tabBtnAudit")
            await page.wait_for_timeout(1400)
            await page.click("#tamperVerifyDemoBtn")
            await page.wait_for_timeout(2000)
            await page.click("#subTabEcoTelemetry")
            await page.wait_for_function(
                "() => (document.querySelector('#ecoTelemetryView')?.innerText || '').includes('InProcessMessager')",
                timeout=8000,
            )
            await page.wait_for_timeout(3200)
            await _set_caption(page, "U一点难队 · 北京邮电大学", "队长：王凯 | 队员：柴宇航、刘书凯、陈方琳、李晨鑫 — 欢迎查看 GitHub 仓库与公网在线交互 Demo")
            await page.wait_for_timeout(3000)

            vid = page.video
            await context.close()
            if vid is not None:
                webm_path = Path(await vid.path())
            await browser.close()

        assert webm_path is not None and webm_path.exists(), "Recorded video file not created"
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        cmd = [
            ffmpeg_exe,
            "-y",
            "-i",
            str(webm_path),
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "24",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(OUT_MP4),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
        _ = proc

        probe = subprocess.run([ffmpeg_exe, "-i", str(OUT_MP4)], capture_output=True, text=True)
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", probe.stderr)
        dur_sec = (int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))) if m else 0.0
        size_mb = OUT_MP4.stat().st_size / (1024 * 1024)
        assert console_errors == [], f"Console errors during recording: {console_errors}"
        assert 20.0 <= dur_sec <= 300.0, f"Unexpected video duration: {dur_sec}s"
        assert size_mb < 50.0, f"Video exceeds 50MB: {size_mb:.2f}MB"
        print(f"RECORDED_DEMO_VIDEO_OK: {OUT_MP4} ({size_mb:.2f} MB, {dur_sec:.1f}s)")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        cleanup_dirty_records()
        cleanup_expense_portal_records()
        async with httpx.AsyncClient(timeout=30.0) as cli:
            await cli.post(f"{base_url}/api/demo/reset", headers={"X-API-Key": api_key})

    return OUT_MP4


if __name__ == "__main__":
    asyncio.run(record_live_demo())
