"""Record crisp 1080p live end-to-end demo video (demo/demo_video.mp4) with Microsoft free cloud male TTS."""
from __future__ import annotations

import asyncio
import base64
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple

import edge_tts
import httpx
import imageio_ffmpeg
from playwright.async_api import CDPSession, Page, async_playwright

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from packages.openjiuwen_legacy_mcp.config import get_settings
from scripts.cleanup_dirty_records import cleanup_dirty_records, cleanup_expense_portal_records

OUT_MP4 = ROOT / "demo" / "demo_video.mp4"
MALE_VOICES = ("zh-CN-YunyangNeural", "zh-CN-YunxiNeural", "zh-CN-YunjianNeural")
TTS_RATE = "+5%"


@dataclass(frozen=True)
class NarrationCue:
    key: str
    tag: str
    subtitle: str
    speech: str


NARRATION_CUES: Tuple[NarrationCue, ...] = (
    NarrationCue(
        key="01_overview",
        tag="1/7 控制面与双语",
        subtitle="蜂桥 BeeBridge 4.0：全链路零死角鉴权解锁 WS LIVE · 支持中英秒级切换与六角色蜂巢监控",
        speech="欢迎来到蜂桥四点零，基于 openJiuwen 多智能体底座构建的企业级遗留系统自愈系统。当前控制面已通过严格鉴权解锁实时监控，并支持中英文秒级切换与六角色蜂巢实时观测。",
    ),
    NarrationCue(
        key="02_scn_a_heal",
        tag="2/7 剧本A 断网自愈",
        subtitle="注入 F02+F08 Canvas 图形按钮故障 → Scout+Weaver 在 Conch 断网沙箱 SoM 定位与 3/3 自愈（外发写: 0）",
        speech="现在触发剧本 A，向生产页面注入 F02 与 F08 Canvas 图形按钮故障。传统规则失效后，侦察与编织角色立即将网页脱敏拉入 Conch 断网孪生沙箱，依托视觉标注完成无外发自愈。",
    ),
    NarrationCue(
        key="03_formal_modal",
        tag="2/7 形式化验证",
        subtitle="打开 Conch 影子孪生 3/3 不变量检验报告：拦截 3 次写流量、真实生产外发=0，JIT 热回编译实现复发 0-Token",
        speech="点开形式化验证报告可以看到，全部写流量均已在沙箱本地拦截，真实生产外发写入严格为零。补丁经过三项不变量检验并热回编译为技能包后，复发故障将重归零 Token 执行。",
    ),
    NarrationCue(
        key="04_time_travel",
        tag="2/7 时光溯源回放",
        subtitle="拖动 7 帧 Time-Travel 轴直观回看 故障爆发 → 孪生接管 → SoM+VLM → 回归编译 全过程",
        speech="拖动七帧时光溯源时间轴，评委可以逐帧回看从故障爆发、断网孪生接管，到视觉重定位与热回编译的完整闭环轨迹。",
    ),
    NarrationCue(
        key="05_scn_b_suspend",
        tag="3/7 剧本B 高额HITL",
        subtitle="单笔 ¥68,500 >= 50,000 触发 Guardian 风控门控，持久化挂起至 Redis 7 AOF（跨重启 100% 恢复）",
        speech="接着演示剧本 B。当出现六万八千五百元高额报销时，守卫角色立即阻断越界操作并触发断点挂起，状态持久化写入 Redis 7 AOF，服务重启后可百分之百完整恢复。",
    ),
    NarrationCue(
        key="06_scn_b_approve",
        tag="3/7 审批放行续跑",
        subtitle="点击「批准放行」恢复断点上下文，自动写通 Dolibarr ERP 与 Treasury 并完成 UI 对账",
        speech="人工点击批准放行后，引擎自动唤醒原断点上下文，顺序写通双库后台并在前端界面完成余额核对。",
    ),
    NarrationCue(
        key="07_scn_c_saga",
        tag="4/7 剧本C 代理篡改冲销",
        subtitle="混沌代理注入 F12（篡改财务金额 0.9×）→ UI-Only 对账精准捕获并触发双端 Saga VOIDED，0 脏账",
        speech="在剧本 C 中，混沌代理故意注入零点九倍财务金额篡改。无需直连后台数据库，仅凭 UI 仅对账规则即可秒级捕获差异，自动触发双端冲销回滚，确保零脏账。",
    ),
    NarrationCue(
        key="08_hetero_portal",
        tag="5/7 双异构真实老系统",
        subtitle="顶栏无缝切换至自研第二异构报销老系统 (:8104 SSR+SQLite)，零核心改码通过断网孪生自愈入账",
        speech="为验证通用泛化能力，顶栏一键切换至完全异构的第二套报销门户老系统。不改动一行核心代码，蜂桥同样完成故障自愈并精准入账。",
    ),
    NarrationCue(
        key="09_nocode_profile",
        tag="5/7 Zero-Code 热接入",
        subtitle="通过无代码 Profile 导入弹窗声明 18-34 行 JSON，即可即时注册新系统的幂等 FastMCP 工具",
        speech="通过无代码配置导入弹窗声明十几到三十几行配置文件，即可分钟级热注册全新系统的幂等 MCP 工具接口。",
    ),
    NarrationCue(
        key="10_sota_bench",
        tag="6/7 SOTA 与消融实测",
        subtitle="vs 官方 browser-use==1.0.9：安全闭环 25%→100%、Token 降 90.6%、速度 8.9×；240 单同底座消融 0 脏账",
        speech="在混沌基准评测中，相比官方 browser-use 一点零点九，蜂桥将安全闭环率由百分之二十五提升至百分之百，Token 消耗降低百分之九十点六，运行速度提升八点九倍，并在两百四十单消融中保持零脏账。",
    ),
    NarrationCue(
        key="11_audit_team",
        tag="7/7 防篡改账本与生态遥测",
        subtitle="SHA-256 防篡改账本 + openJiuwen 6 大生态组件遥测 · U一点难队（北京邮电大学）",
        speech="最后展示防篡改审计账本与 openJiuwen 六大核心组件实时遥测。我们是北京邮电大学 U一点难队，由王凯与队友柴宇航、刘书凯、陈方琳、李晨鑫联合打造，欢迎访问开源仓库与公网在线体验。",
    ),
)


def _probe_duration(ffmpeg_exe: str, media_path: Path) -> float:
    probe = subprocess.run([ffmpeg_exe, "-i", str(media_path)], capture_output=True, text=True)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", probe.stderr)
    return (int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))) if m else 0.0


async def _synthesize_tts_cues(ffmpeg_exe: str, audio_dir: Path) -> Tuple[str, List[Tuple[NarrationCue, Path, float]]]:
    audio_dir.mkdir(parents=True, exist_ok=True)
    chosen_voice = ""
    results: List[Tuple[NarrationCue, Path, float]] = []

    async def _tts_with_retry(text: str, voice: str, dest: Path, attempts: int = 5) -> None:
        last_exc: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                comm = edge_tts.Communicate(text, voice, rate=TTS_RATE, connect_timeout=20, receive_timeout=60)
                await comm.save(str(dest))
                if dest.exists() and dest.stat().st_size > 1000:
                    return
            except Exception as exc:
                last_exc = exc
                dest.unlink(missing_ok=True)
                await asyncio.sleep(min(6.0, 1.5 * attempt))
        raise RuntimeError(f"TTS failed after {attempts} attempts ({voice}): {last_exc}")

    for voice in MALE_VOICES:
        probe_mp3 = audio_dir / "_voice_probe.mp3"
        try:
            await _tts_with_retry("测试语音。", voice, probe_mp3, attempts=2)
            chosen_voice = voice
            probe_mp3.unlink(missing_ok=True)
            break
        except Exception:
            probe_mp3.unlink(missing_ok=True)

    if not chosen_voice:
        raise RuntimeError("All Microsoft Edge cloud male TTS voices failed to respond.")

    print(f"TTS_VOICE_SELECTED: {chosen_voice} (rate={TTS_RATE})")
    for idx, cue in enumerate(NARRATION_CUES, start=1):
        out_mp3 = audio_dir / f"cue_{idx:02d}_{cue.key}.mp3"
        if not (out_mp3.exists() and out_mp3.stat().st_size > 2000):
            await _tts_with_retry(cue.speech, chosen_voice, out_mp3, attempts=5)
        dur = _probe_duration(ffmpeg_exe, out_mp3)
        assert out_mp3.stat().st_size > 2000 and dur > 0.5, f"TTS clip invalid: {out_mp3}"
        results.append((cue, out_mp3, dur))
        print(f"  [TTS {idx:02d}/{len(NARRATION_CUES)}] {dur:5.2f}s -> {cue.key}")
    return chosen_voice, results


class LosslessCDPRecorder:
    """Lossless 1920x1080 PNG frame capture via Chromium CDP screencast + explicit milestone snaps."""

    def __init__(self, page: Page, cdp: CDPSession, frames_dir: Path) -> None:
        self.page = page
        self.cdp = cdp
        self.frames_dir = frames_dir
        self.frames_dir.mkdir(parents=True, exist_ok=True)
        self.t0 = time.monotonic()
        self.seq = 0
        self.last_t = -0.02
        self.frames: List[Tuple[float, Path]] = []
        self._active = False
        self._handler = self._on_screencast_frame

    def elapsed(self) -> float:
        return time.monotonic() - self.t0

    def _append_png(self, png_bytes: bytes) -> Path:
        raw_t = time.monotonic() - self.t0
        t = max(self.last_t + 0.015, raw_t)
        self.last_t = t
        self.seq += 1
        fp = self.frames_dir / f"frame_{self.seq:06d}.png"
        fp.write_bytes(png_bytes)
        self.frames.append((t, fp))
        return fp

    def _on_screencast_frame(self, event: dict) -> None:
        if not self._active:
            return
        sid = event.get("sessionId")
        data_b64 = event.get("data", "")
        if sid is not None:
            asyncio.create_task(self._ack_frame(sid))
        if data_b64:
            self._append_png(base64.b64decode(data_b64))

    async def _ack_frame(self, sid: int) -> None:
        try:
            await self.cdp.send("Page.screencastFrameAck", {"sessionId": sid})
        except Exception:
            pass

    async def start(self) -> None:
        self._active = True
        self.t0 = time.monotonic()
        self.cdp.on("Page.screencastFrame", self._handler)
        await self.cdp.send(
            "Page.startScreencast",
            {"format": "png", "maxWidth": 1920, "maxHeight": 1080, "everyNthFrame": 1},
        )
        await self.snap()

    async def snap(self) -> None:
        if not self._active:
            return
        try:
            raw = await self.page.screenshot(type="png")
            self._append_png(raw)
        except Exception:
            pass

    async def hold_for_cue(self, cue_start_t: float, audio_dur: float, pad: float = 0.55) -> None:
        await self.snap()
        target_end = cue_start_t + audio_dur + pad
        while True:
            remaining = target_end - self.elapsed()
            if remaining <= 0.0:
                break
            await self.page.wait_for_timeout(int(min(400.0, remaining * 1000.0)))
            await self.snap()

    async def stop(self) -> float:
        await self.snap()
        total_dur = self.elapsed()
        self._active = False
        try:
            await self.cdp.send("Page.stopScreencast")
        except Exception:
            pass
        return total_dur


async def _set_caption(page: Page, cue: NarrationCue) -> None:
    await page.evaluate(
        """([tag, txt]) => {
            let box = document.getElementById('beebridge-demo-caption');
            if (!box) {
                box = document.createElement('div');
                box.id = 'beebridge-demo-caption';
                box.style.cssText = [
                    'position:fixed',
                    'left:50%',
                    'bottom:16px',
                    'transform:translateX(-50%)',
                    'z-index:999999',
                    'pointer-events:none',
                    'background:rgba(15,23,42,0.92)',
                    'color:#F8FAFC',
                    'border:1px solid rgba(59,130,246,0.65)',
                    'border-radius:999px',
                    'padding:8px 22px',
                    'font:600 14px/1.4 "Microsoft YaHei",system-ui,sans-serif',
                    'box-shadow:0 10px 28px rgba(15,23,42,0.34)',
                    'max-width:88vw',
                    'white-space:nowrap',
                    'overflow:hidden',
                    'text-overflow:ellipsis'
                ].join(';');
                document.body.appendChild(box);
            }
            box.innerHTML = `<span style="color:#60A5FA;margin-right:10px;">[${tag}]</span>${txt}`;
        }""",
        [cue.tag, cue.subtitle],
    )


def _mux_video_and_audio(
    ffmpeg_exe: str,
    frames: List[Tuple[float, Path]],
    total_video_dur: float,
    audio_timeline: List[Tuple[Path, float, float]],
    work_dir: Path,
    out_mp4: Path,
) -> None:
    frames_txt = work_dir / "frames.txt"
    lines = ["ffconcat version 1.0"]
    for idx, (t, fp) in enumerate(frames):
        next_t = frames[idx + 1][0] if idx + 1 < len(frames) else max(t + 0.5, total_video_dur)
        dur = max(0.02, next_t - t)
        lines.append(f"file '{fp.as_posix()}'")
        lines.append(f"duration {dur:.4f}")
    lines.append(f"file '{frames[-1][1].as_posix()}'")
    frames_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Ensure total video covers final audio clip cleanly
    audio_end = max(start_s + dur_s for _, start_s, dur_s in audio_timeline)
    target_end = max(total_video_dur, audio_end + 0.6)
    if target_end > total_video_dur:
        extra = target_end - total_video_dur
        lines[-2] = f"duration {max(0.5, (total_video_dur - frames[-1][0]) + extra):.4f}"
        frames_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")

    filter_parts: List[str] = []
    mix_labels: List[str] = []
    for i, (_, start_s, _) in enumerate(audio_timeline, start=1):
        delay_ms = max(0, int(round(start_s * 1000.0)))
        lbl = f"a{i}"
        filter_parts.append(
            f"[{i}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"adelay={delay_ms}|{delay_ms},volume=1.18[{lbl}]"
        )
        mix_labels.append(f"[{lbl}]")

    filter_parts.append(
        f"{''.join(mix_labels)}amix=inputs={len(audio_timeline)}:duration=longest:"
        f"dropout_transition=0:normalize=0,alimiter=limit=0.95[aout]"
    )
    filter_complex = ";".join(filter_parts)

    def _run_encode(crf: int) -> None:
        cmd: List[str] = [ffmpeg_exe, "-y", "-f", "concat", "-safe", "0", "-i", str(frames_txt)]
        for mp3_path, _, _ in audio_timeline:
            cmd.extend(["-i", str(mp3_path)])
        cmd.extend(
            [
                "-filter_complex",
                filter_complex,
                "-map",
                "0:v",
                "-map",
                "[aout]",
                "-vf",
                "scale=1920:1080:flags=lanczos,fps=30,format=yuv420p",
                "-c:v",
                "libx264",
                "-preset",
                "medium",
                "-crf",
                str(crf),
                "-profile:v",
                "high",
                "-level",
                "4.1",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-movflags",
                "+faststart",
                str(out_mp4),
            ]
        )
        subprocess.run(cmd, capture_output=True, text=True, check=True)

    _run_encode(crf=16)
    if out_mp4.stat().st_size > 45 * 1024 * 1024:
        print(f"Re-encoding CRF 19 because CRF 16 exceeded 45MB ({out_mp4.stat().st_size / (1024 * 1024):.2f} MB)")
        _run_encode(crf=19)


async def record_live_demo() -> Path:
    cfg = get_settings()
    base_url = f"http://127.0.0.1:{cfg.ops_console_port}"
    api_key = cfg.ops_console_api_key
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()

    async with httpx.AsyncClient(timeout=30.0) as cli:
        r = await cli.post(f"{base_url}/api/demo/reset", headers={"X-API-Key": api_key})
        r.raise_for_status()

    OUT_MP4.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="bb_rec_hd_"))
    console_errors: list[str] = []

    try:
        chosen_voice, tts_clips = await _synthesize_tts_cues(ffmpeg_exe, tmp_dir / "audio")
        cue_map = {cue.key: (cue, mp3, dur) for cue, mp3, dur in tts_clips}
        audio_timeline: List[Tuple[Path, float, float]] = []

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(
                viewport={"width": 1600, "height": 900},
                device_scale_factor=1.2,
            )
            page = await context.new_page()
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)

            await page.goto(f"{base_url}?api_key={api_key}", wait_until="domcontentloaded")
            await page.wait_for_function(
                "() => document.querySelector('#wsStatusBadge')?.dataset.wsMode === 'live' && document.querySelector('#liveProdScreenshot')?.naturalWidth > 200",
                timeout=15000,
            )

            cdp = await context.new_cdp_session(page)
            recorder = LosslessCDPRecorder(page, cdp, tmp_dir / "frames")
            await recorder.start()

            async def _begin_cue(key: str) -> Tuple[float, float, Path]:
                cue, mp3_path, aud_dur = cue_map[key]
                await _set_caption(page, cue)
                await recorder.snap()
                start_t = recorder.elapsed()
                audio_timeline.append((mp3_path, start_t, aud_dur))
                return start_t, aud_dur, mp3_path

            # Cue 1: Auth unlock, standby overview & bilingual toggle
            s1, d1, _ = await _begin_cue("01_overview")
            await page.wait_for_timeout(1800)
            await recorder.snap()
            await page.click("#langToggleBtn")
            await page.wait_for_timeout(1300)
            await recorder.snap()
            await page.click("#langToggleBtn")
            await recorder.hold_for_cue(s1, d1)

            # Cue 2: Scenario A (F02+F08 Canvas Conch 0-outbound self-healing)
            s2, d2, _ = await _begin_cue("02_scn_a_heal")
            await page.click("#btnScenarioA")
            await page.wait_for_function(
                "() => { const t = document.querySelector('#triggerFeedback')?.innerText || ''; return t.includes('POSTED') && t.includes('SCN-A-'); }",
                timeout=90000,
            )
            await recorder.hold_for_cue(s2, d2)

            # Cue 3: Conch 3/3 formal verification modal
            s3, d3, _ = await _begin_cue("03_formal_modal")
            await page.click("#vpTwinBadge")
            await page.wait_for_selector("#twinVerifyModalBackdrop.open", timeout=3000)
            await recorder.hold_for_cue(s3, d3)
            await page.click("#closeTwinModalBtn")
            await page.wait_for_timeout(500)

            # Cue 4: 7-frame Time-Travel slider playback
            s4, d4, _ = await _begin_cue("04_time_travel")
            for idx in (1, 3, 4):
                await page.locator("#scrubberRange").fill(str(idx))
                await page.locator("#scrubberRange").dispatch_event("input")
                await page.wait_for_timeout(1100)
                await recorder.snap()
            await page.click("#resumeLiveViewBtn")
            await recorder.hold_for_cue(s4, d4)

            # Cue 5: Scenario B (>=50,000 Redis7 GraphInterrupt HITL suspend)
            s5, d5, _ = await _begin_cue("05_scn_b_suspend")
            await page.click("#btnScenarioB")
            await page.wait_for_function(
                "() => (document.querySelector('#hitlInterruptId')?.innerText || '').startsWith('INT-')",
                timeout=25000,
            )
            await recorder.hold_for_cue(s5, d5)

            # Cue 6: Approve HITL & close dual-DB posting
            s6, d6, _ = await _begin_cue("06_scn_b_approve")
            await page.click("#hitlApproveBtn")
            await page.wait_for_function(
                "() => document.querySelector('#hitlInterruptId')?.innerText === '无断点'",
                timeout=60000,
            )
            await recorder.hold_for_cue(s6, d6)

            # Cue 7: Scenario C (F12 Proxy Tamper -> UI Saga Rollback)
            s7, d7, _ = await _begin_cue("07_scn_c_saga")
            await page.click("#btnScenarioC")
            await page.wait_for_function(
                "() => (document.querySelector('#triggerFeedback')?.innerText || '').includes('ROLLED_BACK')",
                timeout=90000,
            )
            await recorder.hold_for_cue(s7, d7)

            # Cue 8: 2nd Heterogeneous System (:8104)
            s8, d8, _ = await _begin_cue("08_hetero_portal")
            await page.select_option("#targetProfileSelect", "legacy-expense-portal")
            await page.wait_for_timeout(900)
            await recorder.snap()
            await page.click("#btnScenarioA")
            await page.wait_for_function(
                "() => { const t = document.querySelector('#triggerFeedback')?.innerText || ''; return t.includes('POSTED') && t.includes('EXP-A-'); }",
                timeout=90000,
            )
            await recorder.hold_for_cue(s8, d8)

            # Cue 9: Zero-Code Profile Import Modal
            s9, d9, _ = await _begin_cue("09_nocode_profile")
            await page.click("#openManualDrawerBtn")
            await page.wait_for_timeout(600)
            await page.click("#openProfileModalBtn")
            await page.wait_for_selector("#profileImportModalBackdrop.open", timeout=3000)
            await page.wait_for_timeout(800)
            await recorder.snap()
            await page.click("#btnSubmitProfileImport")
            await page.wait_for_function(
                "() => (document.querySelector('#profileImportStatus')?.className || '').includes('live')",
                timeout=8000,
            )
            await recorder.hold_for_cue(s9, d9)
            await page.click("#closeProfileModalBtn")
            await page.wait_for_timeout(450)

            # Cue 10: ChaosBench SOTA vs browser-use 1.0.9 + 240-Order Ablation
            s10, d10, _ = await _begin_cue("10_sota_bench")
            await page.click("#tabBtnBench")
            await recorder.hold_for_cue(s10, d10)

            # Cue 11: SHA-256 Tamper Audit + openJiuwen 6-Component Telemetry + Team closing
            s11, d11, _ = await _begin_cue("11_audit_team")
            await page.click("#tabBtnAudit")
            await page.wait_for_timeout(1200)
            await recorder.snap()
            await page.click("#tamperVerifyDemoBtn")
            await page.wait_for_timeout(1800)
            await recorder.snap()
            await page.click("#subTabEcoTelemetry")
            await page.wait_for_function(
                "() => (document.querySelector('#ecoTelemetryView')?.innerText || '').includes('InProcessMessager')",
                timeout=8000,
            )
            await recorder.hold_for_cue(s11, d11, pad=0.8)

            total_dur_captured = await recorder.stop()
            await context.close()
            await browser.close()

        assert len(recorder.frames) >= 25, f"Too few frames captured: {len(recorder.frames)}"
        _mux_video_and_audio(
            ffmpeg_exe=ffmpeg_exe,
            frames=recorder.frames,
            total_video_dur=total_dur_captured,
            audio_timeline=audio_timeline,
            work_dir=tmp_dir,
            out_mp4=OUT_MP4,
        )

        dur_sec = _probe_duration(ffmpeg_exe, OUT_MP4)
        size_mb = OUT_MP4.stat().st_size / (1024 * 1024)
        assert console_errors == [], f"Console errors during recording: {console_errors}"
        assert 90.0 <= dur_sec <= 290.0, f"Unexpected video duration: {dur_sec}s"
        assert size_mb < 50.0, f"Video exceeds 50MB: {size_mb:.2f}MB"
        print(
            f"RECORDED_HD_VOICED_DEMO_OK: {OUT_MP4} | voice={chosen_voice} | "
            f"frames={len(recorder.frames)} | {size_mb:.2f} MB | {dur_sec:.1f}s"
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        cleanup_dirty_records()
        cleanup_expense_portal_records()
        async with httpx.AsyncClient(timeout=30.0) as cli:
            await cli.post(f"{base_url}/api/demo/reset", headers={"X-API-Key": api_key})

    return OUT_MP4


if __name__ == "__main__":
    asyncio.run(record_live_demo())
