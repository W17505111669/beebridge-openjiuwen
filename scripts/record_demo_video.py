"""Record crisp 1080p <=178s live demo video (demo/demo_video.mp4) with Microsoft free cloud male TTS."""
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
from typing import List, Optional, Tuple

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
TTS_RATE = "+0%"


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
        subtitle="蜂桥 BeeBridge 4.0：四域解耦路由 + X-Trace-Id + 双密钥鉴权解锁 WS LIVE · 六角色蜂巢监控",
        speech="欢迎来到蜂桥四点零，基于 openJiuwen 多智能体底座与四域解耦路由构建的遗留系统自愈网关。控制面已完成双密钥与追踪透传鉴权，支持中英切换与六角色蜂巢监控。",
    ),
    NarrationCue(
        key="02_scn_a_heal",
        tag="2/7 剧本A 断网自愈",
        subtitle="注入 F02+F08 Canvas 图形按钮故障 → Scout+Weaver 在 Conch 断网沙箱 SoM 定位与 3/3 自愈（外发写: 0）",
        speech="触发剧本 A 注入 F02 与 F08 Canvas 图形按钮故障。侦察与编织角色将网页脱敏拉入 Conch 断网孪生沙箱，依托视觉标注完成零外发自愈。",
    ),
    NarrationCue(
        key="03_formal_modal",
        tag="2/7 形式化验证",
        subtitle="打开 Conch 影子孪生 3/3 不变量检验报告：拦截 3 次写流量、真实生产外发=0，JIT 热回编译实现复发 0-Token",
        speech="打开形式化验证报告可见，全部写流量均在沙箱本地拦截，真实生产外发写入为零。补丁通过三项不变量检验并热回编译，复发重归零 Token。",
    ),
    NarrationCue(
        key="04_time_travel",
        tag="2/7 时光溯源回放",
        subtitle="拖动 7 帧 Time-Travel 轴直观回看 故障爆发 → 孪生接管 → SoM+VLM → 回归编译 全过程",
        speech="拖动七帧时光溯源轴，评委可逐帧回看故障爆发、断网孪生接管、视觉重定位与热回编译完整闭环。",
    ),
    NarrationCue(
        key="05_scn_b_suspend",
        tag="3/7 剧本B 高额HITL",
        subtitle="单笔 ¥68,500 >= 50,000 触发 Guardian 风控门控，持久化挂起至 Redis 7 AOF（跨重启 100% 恢复）",
        speech="演示剧本 B。遇到六万八千五百元高额单据时，风控守卫触发断点挂起并写入 Redis 7 AOF，服务重启后可百分之百完整恢复。",
    ),
    NarrationCue(
        key="06_scn_b_approve",
        tag="3/7 审批放行续跑",
        subtitle="点击「批准放行」恢复断点上下文，写通双库并与 30 分钟 1,082 次并发压测保持 0 错误 / 全表对称",
        speech="人工批准放行后，引擎自动唤醒原断点上下文，顺序写通双库后台并在前端完成余额核对，同时我们在满三十分钟一千零八十二次并发压测中保持零错误与全表双库百分百对称。",
    ),
    NarrationCue(
        key="07_scn_c_saga",
        tag="4/7 剧本C 代理篡改冲销",
        subtitle="混沌代理注入 F12（篡改财务金额 0.9×）→ UI-Only 对账精准捕获并触发双端 Saga VOIDED，0 脏账",
        speech="剧本 C 中，混沌代理注入零点九倍金额篡改。无需直连后台数据库，UI 对账规则秒级捕获差异并触发双端冲销回滚，保障零脏账。",
    ),
    NarrationCue(
        key="08_hetero_portal",
        tag="5/7 双异构真实老系统",
        subtitle="顶栏无缝切换至自研第二异构报销老系统 (:8104 SSR+SQLite)，零核心改码通过断网孪生自愈入账",
        speech="顶栏一键切换至完全异构的报销门户老系统，不改一行核心代码同样通过断网孪生自愈并精准入账。",
    ),
    NarrationCue(
        key="09_nocode_profile",
        tag="5/7 Zero-Code 热接入",
        subtitle="通过无代码 Profile 导入弹窗声明 18-34 行 JSON，即可即时注册新系统的幂等 FastMCP 工具",
        speech="通过无代码配置导入弹窗声明十八到三十四行 JSON，即可分钟级热注册全新老系统的幂等 MCP 工具。",
    ),
    NarrationCue(
        key="10_sota_bench",
        tag="6/7 SOTA 与消融实测",
        subtitle="vs browser-use==1.0.9：安全闭环 25%→100% / Token-90.6% / 8.9×；240 单同底座消融 712.6(-96.6%) · 0 脏账",
        speech="混沌基准实测显示，相比官方 browser-use 一点零点九，蜂桥安全闭环率由百分之二十五升至百分之百，Token 降低百分之九十点六，速度提升八点九倍；在两百四十单同底座消融中均单 Token 降至七百一十二点六，大幅下降百分之九十六点六并保持零脏账。",
    ),
    NarrationCue(
        key="11_audit_team",
        tag="7/7 防篡改账本与生态遥测",
        subtitle="SHA-256 防篡改账本 + openJiuwen 6 大生态组件遥测 · U一点难队（北京邮电大学）",
        speech="最后展示防篡改审计账本与 openJiuwen 六大核心组件遥测。我们还向社区沉淀了四个零耦合生态资产与三份上游 Issue 补丁提案。我们是北京邮电大学 U一点难队，由王凯与柴宇航、刘书凯、陈方琳、李晨鑫共同研发，欢迎访问开源仓库。",
    ),
)


def _probe_duration(ffmpeg_exe: str, media_path: Path) -> float:
    probe = subprocess.run([ffmpeg_exe, "-i", str(media_path)], capture_output=True, text=True)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", probe.stderr)
    return (int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))) if m else 0.0


def _decode_stream_duration(ffmpeg_exe: str, mp4_path: Path, stream_flag: str) -> float:
    """Decode actual video (-an) or audio (-vn) stream completely to read exact stream end time."""
    proc = subprocess.run(
        [ffmpeg_exe, "-i", str(mp4_path), stream_flag, "-f", "null", "-"],
        capture_output=True,
        text=True,
    )
    matches = re.findall(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr)
    if not matches:
        return 0.0
    h, m, s = matches[-1]
    return int(h) * 3600 + int(m) * 60 + float(s)


def _detect_silences(ffmpeg_exe: str, mp4_path: Path, noise_db: str = "-40dB", min_dur: float = 2.5) -> List[str]:
    proc = subprocess.run(
        [ffmpeg_exe, "-i", str(mp4_path), "-af", f"silencedetect=noise={noise_db}:d={min_dur}", "-f", "null", "-"],
        capture_output=True,
        text=True,
    )
    return [line.strip() for line in proc.stderr.splitlines() if "silence_duration" in line]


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
    """Lossless 1920x1080 PNG frame capture with real monotonic timestamps (no cumulative time drift)."""

    def __init__(self, page: Page, cdp: CDPSession, frames_dir: Path) -> None:
        self.page = page
        self.cdp = cdp
        self.frames_dir = frames_dir
        self.frames_dir.mkdir(parents=True, exist_ok=True)
        self.t0 = time.monotonic()
        self.seq = 0
        self.last_t = -1.0
        self.frames: List[Tuple[float, Path]] = []
        self._active = False
        self._handler = self._on_screencast_frame

    def elapsed(self) -> float:
        return time.monotonic() - self.t0

    def _append_png(self, png_bytes: bytes, *, force: bool = False) -> Optional[Path]:
        raw_t = time.monotonic() - self.t0
        if not force and self.last_t >= 0.0 and (raw_t - self.last_t) < (1.0 / 60.0):
            return None
        t = max(self.last_t + 0.002, raw_t) if force else raw_t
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
            self._append_png(base64.b64decode(data_b64), force=False)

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
        await self.snap(force=True)

    async def snap(self, *, force: bool = False) -> Optional[float]:
        if not self._active:
            return None
        try:
            raw = await self.page.screenshot(type="png")
            fp = self._append_png(raw, force=force)
            if fp is not None:
                return self.frames[-1][0]
            return self.last_t if self.last_t >= 0.0 else self.elapsed()
        except Exception:
            return None

    async def stop(self) -> float:
        await self.snap(force=True)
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


def _mux_remapped_segments(
    ffmpeg_exe: str,
    raw_frames: List[Tuple[float, Path]],
    total_real_dur: float,
    cue_spans: List[Tuple[Path, float, float]],  # (mp3_path, audio_dur, real_start_t)
    pad_between: float,
    work_dir: Path,
    out_mp4: Path,
) -> Tuple[float, List[Tuple[Path, float, float]]]:
    """Remap every captured cue span cleanly to [out_start_i, out_start_i + L_i) for exact <=178s sync."""
    n = len(cue_spans)
    pad_last = min(0.45, pad_between)
    out_timeline: List[Tuple[Path, float, float]] = []
    mapped_frames: List[Tuple[float, Path]] = []

    cursor = 0.0
    for idx, (mp3_path, aud_dur, real_start) in enumerate(cue_spans):
        real_end = cue_spans[idx + 1][2] if idx + 1 < n else max(real_start + 0.5, total_real_dur)
        real_len = max(0.05, real_end - real_start)
        seg_pad = pad_last if idx == n - 1 else pad_between
        seg_len = aud_dur + seg_pad
        out_start = cursor
        out_timeline.append((mp3_path, out_start, aud_dur))

        # Find latest pre-boundary frame so cue always starts visually crisp at out_start
        seg_frames = [(t, fp) for (t, fp) in raw_frames if real_start - 1e-4 <= t < real_end]
        if not seg_frames or seg_frames[0][0] > real_start + 0.05:
            prior = [pair for pair in raw_frames if pair[0] <= real_start]
            if prior:
                seg_frames.insert(0, (real_start, prior[-1][1]))

        for t, fp in seg_frames:
            frac = max(0.0, min(0.999, (t - real_start) / real_len))
            out_t = out_start + frac * seg_len
            if mapped_frames and (out_t - mapped_frames[-1][0]) < 0.04:
                continue
            mapped_frames.append((out_t, fp))

        cursor += seg_len

    out_total_dur = cursor
    assert len(mapped_frames) >= 15, f"Too few remapped frames: {len(mapped_frames)}"

    frames_txt = work_dir / "frames.txt"
    lines = ["ffconcat version 1.0"]
    acc_t = 0.0
    for idx, (_, fp) in enumerate(mapped_frames):
        if idx + 1 < len(mapped_frames):
            next_t = mapped_frames[idx + 1][0]
            dur = max(0.04, round(next_t - acc_t, 4))
            # Prevent cumulative overshoot beyond out_total_dur
            if acc_t + dur >= out_total_dur - 0.04:
                dur = 0.04
        else:
            dur = max(0.04, round(out_total_dur - acc_t, 4))
        acc_t += dur
        lines.append(f"file '{fp.as_posix()}'")
        lines.append(f"duration {dur:.4f}")
    lines.append(f"file '{mapped_frames[-1][1].as_posix()}'")
    frames_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")

    filter_parts: List[str] = []
    mix_labels: List[str] = []
    for i, (_, out_start, _) in enumerate(out_timeline, start=1):
        delay_ms = max(0, int(round(out_start * 1000.0)))
        lbl = f"a{i}"
        filter_parts.append(
            f"[{i}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"adelay={delay_ms}|{delay_ms},volume=1.18[{lbl}]"
        )
        mix_labels.append(f"[{lbl}]")

    filter_parts.append(
        f"{''.join(mix_labels)}amix=inputs={len(out_timeline)}:duration=longest:"
        f"dropout_transition=0:normalize=0,alimiter=limit=0.95,apad=whole_dur={out_total_dur:.3f}[aout]"
    )
    filter_complex = ";".join(filter_parts)

    def _run_encode(crf: int) -> None:
        cmd: List[str] = [ffmpeg_exe, "-y", "-f", "concat", "-safe", "0", "-i", str(frames_txt)]
        for mp3_path, _, _ in out_timeline:
            cmd.extend(["-i", str(mp3_path)])
        cmd.extend(
            [
                "-filter_complex",
                filter_complex,
                "-map",
                "0:v",
                "-map",
                "[aout]",
                "-t",
                f"{out_total_dur:.3f}",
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
        _run_encode(crf=19)
    return out_total_dur, out_timeline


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
        sum_audio = sum(dur for _, _, dur in tts_clips)
        pad_between = max(0.45, min(1.0, (169.5 - sum_audio) / max(1, len(tts_clips))))
        print(f"TTS_SUM={sum_audio:.2f}s | pad_between={pad_between:.3f}s")

        cue_map = {cue.key: (cue, mp3, dur) for cue, mp3, dur in tts_clips}
        cue_spans: List[Tuple[Path, float, float]] = []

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

            async def _begin_cue(key: str) -> None:
                cue, mp3_path, aud_dur = cue_map[key]
                await _set_caption(page, cue)
                snap_t = await recorder.snap(force=True)
                real_start = snap_t if snap_t is not None else recorder.elapsed()
                cue_spans.append((mp3_path, aud_dur, real_start))

            # Cue 1: Auth unlock, standby overview & bilingual switch
            await _begin_cue("01_overview")
            await page.wait_for_timeout(1200)
            await recorder.snap()
            await page.click("#langToggleBtn")
            await page.wait_for_timeout(900)
            await recorder.snap()
            await page.click("#langToggleBtn")
            await page.wait_for_timeout(800)

            # Cue 2: Scenario A (F02+F08 Canvas Conch 0-outbound self-healing)
            await _begin_cue("02_scn_a_heal")
            await page.click("#btnScenarioA")
            await page.wait_for_function(
                "() => { const t = document.querySelector('#triggerFeedback')?.innerText || ''; return t.includes('POSTED') && t.includes('SCN-A-'); }",
                timeout=90000,
            )
            await page.wait_for_timeout(900)
            await recorder.snap()

            # Cue 3: Conch 3/3 formal verification modal
            await _begin_cue("03_formal_modal")
            await page.click("#vpTwinBadge")
            await page.wait_for_selector("#twinVerifyModalBackdrop.open", timeout=3000)
            await page.wait_for_timeout(1600)
            await recorder.snap()
            await page.click("#closeTwinModalBtn")
            await page.wait_for_timeout(400)

            # Cue 4: 7-frame Time-Travel slider playback
            await _begin_cue("04_time_travel")
            for idx in (1, 3, 4):
                await page.locator("#scrubberRange").fill(str(idx))
                await page.locator("#scrubberRange").dispatch_event("input")
                await page.wait_for_timeout(900)
                await recorder.snap()
            await page.click("#resumeLiveViewBtn")
            await page.wait_for_timeout(500)
            await recorder.snap()

            # Cue 5: Scenario B (>=50,000 Redis7 GraphInterrupt HITL suspend)
            await _begin_cue("05_scn_b_suspend")
            await page.click("#btnScenarioB")
            await page.wait_for_function(
                "() => (document.querySelector('#hitlInterruptId')?.innerText || '').startsWith('INT-')",
                timeout=25000,
            )
            await page.wait_for_timeout(1200)
            await recorder.snap()

            # Cue 6: Approve HITL & close dual-DB posting
            await _begin_cue("06_scn_b_approve")
            await page.click("#hitlApproveBtn")
            await page.wait_for_function(
                "() => document.querySelector('#hitlInterruptId')?.innerText === '无断点'",
                timeout=60000,
            )
            await page.wait_for_timeout(900)
            await recorder.snap()

            # Cue 7: Scenario C (F12 Proxy Tamper -> UI Saga Rollback)
            await _begin_cue("07_scn_c_saga")
            await page.click("#btnScenarioC")
            await page.wait_for_function(
                "() => (document.querySelector('#triggerFeedback')?.innerText || '').includes('ROLLED_BACK')",
                timeout=90000,
            )
            await page.wait_for_timeout(1000)
            await recorder.snap()

            # Cue 8: 2nd Heterogeneous System (:8104)
            await _begin_cue("08_hetero_portal")
            await page.select_option("#targetProfileSelect", "legacy-expense-portal")
            await page.wait_for_timeout(700)
            await recorder.snap()
            await page.click("#btnScenarioA")
            await page.wait_for_function(
                "() => { const t = document.querySelector('#triggerFeedback')?.innerText || ''; return t.includes('POSTED') && t.includes('EXP-A-'); }",
                timeout=90000,
            )
            await page.wait_for_timeout(800)
            await recorder.snap()

            # Cue 9: Zero-Code Profile Import Modal
            await _begin_cue("09_nocode_profile")
            await page.click("#openManualDrawerBtn")
            await page.wait_for_timeout(500)
            await page.click("#openProfileModalBtn")
            await page.wait_for_selector("#profileImportModalBackdrop.open", timeout=3000)
            await page.wait_for_timeout(600)
            await recorder.snap()
            await page.click("#btnSubmitProfileImport")
            await page.wait_for_function(
                "() => (document.querySelector('#profileImportStatus')?.className || '').includes('live')",
                timeout=8000,
            )
            await page.wait_for_timeout(1200)
            await recorder.snap()
            await page.click("#closeProfileModalBtn")
            await page.wait_for_timeout(350)

            # Cue 10: ChaosBench SOTA vs browser-use 1.0.9 + 240-Order Ablation
            await _begin_cue("10_sota_bench")
            await page.click("#tabBtnBench")
            await page.wait_for_function(
                "() => document.querySelectorAll('#benchMatrixBody tr').length >= 12",
                timeout=15000,
            )
            await page.wait_for_timeout(1800)
            await recorder.snap()

            # Cue 11: SHA-256 Tamper Audit + openJiuwen 6-Component Telemetry + Team closing
            await _begin_cue("11_audit_team")
            await page.click("#tabBtnAudit")
            await page.wait_for_timeout(900)
            await recorder.snap()
            await page.click("#tamperVerifyDemoBtn")
            await page.wait_for_timeout(1100)
            await recorder.snap()
            await page.click("#subTabEcoTelemetry")
            await page.wait_for_function(
                "() => (document.querySelector('#ecoTelemetryView')?.innerText || '').includes('InProcessMessager')",
                timeout=8000,
            )
            await page.wait_for_timeout(1400)

            total_real_dur = await recorder.stop()
            await context.close()
            await browser.close()

        _mux_remapped_segments(
            ffmpeg_exe=ffmpeg_exe,
            raw_frames=recorder.frames,
            total_real_dur=total_real_dur,
            cue_spans=cue_spans,
            pad_between=pad_between,
            work_dir=tmp_dir,
            out_mp4=OUT_MP4,
        )

        v_dur = _decode_stream_duration(ffmpeg_exe, OUT_MP4, "-an")
        a_dur = _decode_stream_duration(ffmpeg_exe, OUT_MP4, "-vn")
        silences = _detect_silences(ffmpeg_exe, OUT_MP4, noise_db="-40dB", min_dur=2.5)
        size_mb = OUT_MP4.stat().st_size / (1024 * 1024)

        print(
            f"VIDEO_QA: v_dur={v_dur:.2f}s | a_dur={a_dur:.2f}s | diff={abs(v_dur - a_dur):.2f}s | "
            f"silences_gt_2.5s={len(silences)} | size={size_mb:.2f}MB"
        )
        assert console_errors == [], f"Console errors during recording: {console_errors}"
        assert v_dur <= 178.0 and a_dur <= 178.0, f"Exceeded 178s ceiling: v={v_dur:.2f}s, a={a_dur:.2f}s"
        assert abs(v_dur - a_dur) < 1.0, f"Video/Audio duration mismatch: v={v_dur:.2f}s vs a={a_dur:.2f}s"
        assert silences == [], f"Detected silence >=2.5s: {silences}"
        assert size_mb < 50.0, f"Video exceeds 50MB: {size_mb:.2f}MB"
        print(
            f"RECORDED_HD_VOICED_DEMO_OK: {OUT_MP4} | voice={chosen_voice} | "
            f"raw_frames={len(recorder.frames)} | {size_mb:.2f} MB | {v_dur:.2f}s"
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
