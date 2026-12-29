"""Real Windows native desktop controller for Elanix SystemView 5.0 (SysVu_32.exe)."""
from __future__ import annotations

import asyncio
import ctypes
import logging
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from packages.openjiuwen_legacy_mcp.audit_facts import evidence, projection
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
from packages.openjiuwen_legacy_mcp.desktop_adapter import (
    DesktopControlNode,
    DesktopSnapshotTwin,
    DesktopTaskRunner,
    Win32DesktopBackend,
)
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle
from packages.twin_sandbox.profiles import load_desktop_profile

logger = logging.getLogger(__name__)

DEFAULT_SYSTEMVIEW_EXE = Path(r"C:\Program Files\SystemView\SysVu_32.exe")
DEFAULT_SYSTEMVIEW_SAMPLE_SVU = Path(r"C:\Program Files\SystemView\Qam.svu")


@dataclass
class SystemViewWorkflowResult:
    """End-to-end 6-stage real SystemView 5.0 automation outcome."""

    run_id: str
    status: str
    svu_copy_name: str
    hitl_blocked: bool
    hitl_message: str
    sample_rate_before: str
    sample_rate_after: str
    token0_amp_before: str
    token0_amp_after: str
    token0_freq_before: str
    token0_freq_after: str
    som_marks_count: int
    outbound_twin_actions: int
    comparison_panel_path: str
    audit_sha256: str
    baseline_plot_status: str = ""
    modified_plot_status: str = ""
    evidence: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {**asdict(self), **{k: self.evidence[k] for k in ("audit_status", "evidence_v2",
                "business_state", "twin_state", "evidence_level") if k in self.evidence}}


def _load_cjk_font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\simhei.ttf"]
        if bold
        else [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"]
    )
    for fp in candidates:
        p = Path(fp)
        if p.exists():
            return ImageFont.truetype(str(p), size)
    return ImageFont.load_default()


class SystemViewController:
    """端到端操控 Elanix SystemView 5.0（SysVu_32.exe）的 Win32/VB6 控制器。"""

    def __init__(
        self,
        *,
        backend: Optional[Win32DesktopBackend] = None,
        skills_root: Optional[Path] = None,
        audit_ledger: Optional[AuditLedger] = None,
    ) -> None:
        if sys.platform != "win32":
            raise RuntimeError("SystemViewController requires Windows (win32)")
        from ctypes import wintypes

        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._send_message = self._user32.SendMessageW
        self._send_message.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        self._send_message.restype = ctypes.c_ssize_t
        self._post_message = self._user32.PostMessageW
        self._post_message.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        self._post_message.restype = wintypes.BOOL
        self.backend = backend or Win32DesktopBackend(action_delay_s=0.14)
        self.twin = DesktopSnapshotTwin()
        self.skills_root = Path(skills_root) if skills_root else Path("packages/swarm_agents/skills")
        self.audit_ledger = audit_ledger or AuditLedger(self.skills_root.parent / "systemview_audit_ledger.json")

    def prepare_sandbox_svu(self, src_svu: Path, work_dir: Path) -> Path:
        """Copy .svu file to isolated sandbox work_dir without ever touching Program Files."""
        work_dir.mkdir(parents=True, exist_ok=True)
        dst = work_dir / f"{src_svu.stem}_sandbox{src_svu.suffix}"
        shutil.copy2(src_svu, dst)
        return dst

    def _window_title(self, hwnd: int) -> str:
        from ctypes import wintypes

        tlen = int(self._user32.GetWindowTextLengthW(wintypes.HWND(hwnd)))
        tbuf = ctypes.create_unicode_buffer(max(256, tlen + 2))
        self._user32.GetWindowTextW(wintypes.HWND(hwnd), tbuf, len(tbuf))
        return tbuf.value.strip()

    def _find_windows_by_pid(self, pid: int) -> List[Tuple[int, str, str]]:
        from ctypes import wintypes

        res: List[Tuple[int, str, str]] = []
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd: int, _lp: int) -> bool:
            if not self._user32.IsWindowVisible(wintypes.HWND(hwnd)):
                return True
            wpid = wintypes.DWORD()
            self._user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(wpid))
            if int(wpid.value) != pid:
                return True
            cbuf = ctypes.create_unicode_buffer(128)
            self._user32.GetClassNameW(wintypes.HWND(hwnd), cbuf, 128)
            res.append((int(hwnd), cbuf.value, self._window_title(hwnd)))
            return True

        self._user32.EnumWindows(enum_proc(_cb), 0)
        return res

    def _wait_window(self, pid: int, substr: str, *, timeout_s: float = 12.0) -> int:
        deadline = time.time() + timeout_s
        target = substr.lower()
        while time.time() < deadline:
            for hwnd, _cls, title in self._find_windows_by_pid(pid):
                if target in title.lower():
                    return hwnd
            time.sleep(0.25)
        raise RuntimeError(f"Window matching {substr!r} did not appear for pid={pid}: {self._find_windows_by_pid(pid)}")

    def _close_window(self, hwnd: int) -> None:
        from ctypes import wintypes

        self._post_message(wintypes.HWND(hwnd), 0x0010, 0, 0)  # WM_CLOSE

    def _wm_click_hwnd(self, hwnd: int) -> None:
        from ctypes import wintypes

        # PostMessageW avoids synchronous deadlock when VB6 Click handler opens a vbModal form
        self._post_message(wintypes.HWND(hwnd), 0x00F5, 0, 0)  # BM_CLICK
        time.sleep(0.25)

    def _wm_set_text_hwnd(self, hwnd: int, value: str) -> None:
        from ctypes import wintypes

        buf = ctypes.create_unicode_buffer(str(value))
        self._send_message(wintypes.HWND(hwnd), 0x000C, 0, ctypes.addressof(buf))  # WM_SETTEXT
        time.sleep(0.12)

    def open_system_time_dialog(self, main_hwnd: int, pid: int) -> int:
        """Click the stopwatch icon inside SystemView top msvb_lib_toolbar to open System Time Specification."""
        from ctypes import wintypes

        ctrls = self.backend.inspect_controls(main_hwnd)
        toolbar = next(
            (n for n in ctrls if n.class_name.lower() == "msvb_lib_toolbar" and n.rel_bbox[1] < 0.12),
            None,
        )
        if toolbar is None:
            raise RuntimeError("Top msvb_lib_toolbar not found on SystemView main window")
        _, _, tw, _ = toolbar.screen_bbox
        lx = min(max(620, int(tw * 0.91)), max(20, tw - 40))
        # On SysVu_32.exe standard toolbar width 713px, stopwatch sits cleanly at lx=650, ly=15
        if tw >= 670:
            lx = 650
        lp = ((15 & 0xFFFF) << 16) | (lx & 0xFFFF)
        thwnd = int(toolbar.control_id)
        self._post_message(wintypes.HWND(thwnd), 0x0201, 1, lp)
        self._post_message(wintypes.HWND(thwnd), 0x0202, 0, lp)
        return self._wait_window(pid, "System Time Specification", timeout_s=8.0)

    def update_system_time(
        self,
        main_hwnd: int,
        pid: int,
        *,
        sample_rate_hz: Optional[str] = None,
        stop_time_s: Optional[str] = None,
        commit: bool = True,
        before_png: Optional[Path] = None,
        after_png: Optional[Path] = None,
    ) -> Dict[str, str]:
        """Open System Time Specification, edit Sample Rate / Stop Time, click Update & verify readback."""
        from ctypes import wintypes

        dlg = self.open_system_time_dialog(main_hwnd, pid)
        time.sleep(0.35)
        ctrls = self.backend.inspect_controls(dlg)
        dx, dy, _, _ = self.backend._window_rect(dlg)
        boxes: List[Tuple[int, int, DesktopControlNode]] = []
        for n in ctrls:
            if "textbox" in n.class_name.lower() and self._user32.IsWindowEnabled(wintypes.HWND(int(n.control_id))):
                cx, cy, _, _ = n.screen_bbox
                boxes.append((cx - dx, cy - dy, n))

        # Locate Sample Rate (middle column x in [150, 320], middle row y in [95, 180])
        # and StopTime (middle column x in [150, 320], top row y < 95)
        stop_box = next((n for x, y, n in boxes if 150 <= x <= 320 and y < 95), None)
        rate_box = next((n for x, y, n in boxes if 150 <= x <= 320 and 95 <= y <= 180), None)
        if rate_box is None or stop_box is None:
            found_summary = [(x, y, n.text) for x, y, n in boxes]
            raise RuntimeError(f"Expected System Time TextBoxes missing; found={found_summary}")

        before_rate = rate_box.text
        before_stop = stop_box.text
        if before_png is not None:
            png_b, _ = self.backend.capture_window_png(dlg)
            before_png.write_bytes(png_b)

        if stop_time_s is not None:
            self._wm_set_text_hwnd(int(stop_box.control_id), stop_time_s)
        if sample_rate_hz is not None:
            self._wm_set_text_hwnd(int(rate_box.control_id), sample_rate_hz)

        update_btn = next(
            (n for n in ctrls if "commandbutton" in n.class_name.lower() and "update" in n.text.lower()),
            None,
        )
        if update_btn is not None:
            self._wm_click_hwnd(int(update_btn.control_id))
            time.sleep(0.25)

        ctrls_after = self.backend.inspect_controls(dlg)
        rate_after = next((n.text for n in ctrls_after if n.control_id == rate_box.control_id), "")
        stop_after = next((n.text for n in ctrls_after if n.control_id == stop_box.control_id), "")
        if sample_rate_hz is not None and not rate_after:
            raise RuntimeError("Sample Rate readback came back empty after WM_SETTEXT")

        if after_png is not None:
            png_a, _ = self.backend.capture_window_png(dlg)
            after_png.write_bytes(png_a)

        btn_label = "ok" if commit else "cancel"
        close_btn = next(
            (n for n in ctrls_after if "commandbutton" in n.class_name.lower() and n.text.lower().strip("&") == btn_label),
            None,
        )
        if close_btn is not None:
            self._wm_click_hwnd(int(close_btn.control_id))
        else:
            self._close_window(dlg)
        time.sleep(0.35)
        return {
            "sample_rate_before": before_rate,
            "sample_rate_after": rate_after,
            "stop_time_before": before_stop,
            "stop_time_after": stop_after,
        }

    def edit_token_sinusoid(
        self,
        main_hwnd: int,
        pid: int,
        *,
        token_rel_xy: Tuple[float, float] = (0.048, 0.325),
        amplitude_v: Optional[str] = None,
        frequency_hz: Optional[str] = None,
        phase_deg: Optional[str] = None,
        commit: bool = True,
        before_png: Optional[Path] = None,
        after_png: Optional[Path] = None,
    ) -> Dict[str, str]:
        """Double-click canvas token -> Parameters -> edit Sinusoid TextBoxes -> verify & commit."""
        from ctypes import wintypes

        wx, wy, ww, wh = self.backend._window_rect(main_hwnd)
        ctrls = self.backend.inspect_controls(main_hwnd)
        canvases = [n for n in ctrls if n.class_name.lower() == "thunderrt6pictureboxdc"]
        if not canvases:
            raise RuntimeError("No ThunderRT6PictureBoxDC canvas found on SystemView window")
        canvas = max(canvases, key=lambda n: n.screen_bbox[2] * n.screen_bbox[3])
        cx, cy, _, _ = canvas.screen_bbox
        lx = int(wx + ww * token_rel_xy[0] - cx)
        ly = int(wy + wh * token_rel_xy[1] - cy)
        lp = ((ly & 0xFFFF) << 16) | (lx & 0xFFFF)
        chwnd = wintypes.HWND(int(canvas.control_id))
        self._post_message(chwnd, 0x0201, 1, lp)
        self._post_message(chwnd, 0x0202, 0, lp)
        self._post_message(chwnd, 0x0203, 1, lp)  # WM_LBUTTONDBLCLK
        self._post_message(chwnd, 0x0202, 0, lp)

        lib_dlg = self._wait_window(pid, "Source Library", timeout_s=8.0)
        time.sleep(0.3)
        lib_ctrls = self.backend.inspect_controls(lib_dlg)
        params_btn = next(
            (n for n in lib_ctrls if "commandbutton" in n.class_name.lower() and "parameters" in n.text.lower()),
            None,
        )
        if params_btn is None:
            raise RuntimeError("&Parameters... button not found in SystemView Source Library")
        self._wm_click_hwnd(int(params_btn.control_id))

        sin_dlg = self._wait_window(pid, "Sinusoid", timeout_s=8.0)
        time.sleep(0.35)
        sin_ctrls = self.backend.inspect_controls(sin_dlg)
        _, dy, _, _ = self.backend._window_rect(sin_dlg)
        boxes = sorted(
            [
                n
                for n in sin_ctrls
                if "textbox" in n.class_name.lower() and self._user32.IsWindowEnabled(wintypes.HWND(int(n.control_id)))
            ],
            key=lambda n: n.screen_bbox[1] - dy,
        )
        if len(boxes) < 3:
            raise RuntimeError(f"Expected 3 TextBoxes in Sinusoid dialog, got {len(boxes)}")

        amp_box, freq_box, phase_box = boxes[0], boxes[1], boxes[2]
        amp_before, freq_before, phase_before = amp_box.text, freq_box.text, phase_box.text
        if before_png is not None:
            png_b, _ = self.backend.capture_window_png(sin_dlg)
            before_png.write_bytes(png_b)

        if amplitude_v is not None:
            self._wm_set_text_hwnd(int(amp_box.control_id), amplitude_v)
        if frequency_hz is not None:
            self._wm_set_text_hwnd(int(freq_box.control_id), frequency_hz)
        if phase_deg is not None:
            self._wm_set_text_hwnd(int(phase_box.control_id), phase_deg)

        sin_after = self.backend.inspect_controls(sin_dlg)
        amp_after = next((n.text for n in sin_after if n.control_id == amp_box.control_id), "")
        freq_after = next((n.text for n in sin_after if n.control_id == freq_box.control_id), "")
        phase_after = next((n.text for n in sin_after if n.control_id == phase_box.control_id), "")

        if after_png is not None:
            png_a, _ = self.backend.capture_window_png(sin_dlg)
            after_png.write_bytes(png_a)

        btn_label = "ok" if commit else "cancel"
        for dlg_hwnd, c_list in ((sin_dlg, sin_after), (lib_dlg, lib_ctrls)):
            btn = next(
                (n for n in c_list if "commandbutton" in n.class_name.lower() and n.text.lower().strip("&") == btn_label),
                None,
            )
            if btn is not None:
                self._wm_click_hwnd(int(btn.control_id))
            else:
                self._close_window(dlg_hwnd)
            time.sleep(0.3)

        return {
            "amp_before": amp_before,
            "amp_after": amp_after,
            "freq_before": freq_before,
            "freq_after": freq_after,
            "phase_before": phase_before,
            "phase_after": phase_after,
        }

    def run_simulation_and_capture(self, main_hwnd: int, pid: int, out_png: Path) -> Dict[str, Any]:
        """Trigger Run System and Auto Plot (WM_COMMAND 152) and capture Analysis plots."""
        from ctypes import wintypes

        for hwnd, _cls, title in self._find_windows_by_pid(pid):
            if "SystemView Analysis" in title:
                self._close_window(hwnd)
                time.sleep(0.4)

        self._post_message(wintypes.HWND(main_hwnd), 0x0111, 152, 0)
        analysis_hwnd = self._wait_window(pid, "SystemView Analysis", timeout_s=15.0)
        time.sleep(2.4)
        png_bytes, rect = self.backend.capture_window_png(analysis_hwnd)
        out_png.parent.mkdir(parents=True, exist_ok=True)
        out_png.write_bytes(png_bytes)

        ctrls = self.backend.inspect_controls(analysis_hwnd)
        plots = [n.text for n in ctrls if n.text.startswith(("w0:", "w1:", "w2:", "w3:"))]
        completed_banner = next((n.text for n in ctrls if "completed" in n.text.lower()), "")
        return {
            "analysis_hwnd": analysis_hwnd,
            "window_rect": list(rect),
            "plots": plots,
            "status_banner": completed_banner or f"4 plots ({len(ctrls)} controls)",
        }

    def _compose_evidence_panel(
        self,
        *,
        out_path: Path,
        som_png: Path,
        systime_png: Path,
        sinusoid_png: Path,
        baseline_plot: Path,
        modified_plot: Path,
        systime_info: Dict[str, str],
        token_info: Dict[str, str],
        hitl_msg: str,
        som_marks_count: int,
    ) -> None:
        canvas = Image.new("RGB", (1600, 980), (244, 247, 251))
        draw = ImageDraw.Draw(canvas)
        f_title = _load_cjk_font(24, bold=True)
        f_sub = _load_cjk_font(15, bold=False)
        f_card = _load_cjk_font(16, bold=True)
        f_small = _load_cjk_font(13, bold=False)

        # Header
        draw.rectangle([0, 0, 1600, 74], fill=(15, 23, 42))
        draw.text(
            (28, 13),
            "BeeBridge 4.0 × 真实 SystemView 5.0 (SysVu_32.exe) — 6 阶段全流程实机闭环实证",
            fill=(255, 255, 255),
            font=f_title,
        )
        draw.text(
            (28, 45),
            f"Win32/VB6 协议适配 · SoM 冻帧 ({som_marks_count} 控件 / 0 实机写) · HITL 25MHz 拦截 · 改参前后 16-QAM 实机仿真对比",
            fill=(147, 197, 253),
            font=f_sub,
        )

        def _paste_card(
            box: Tuple[int, int, int, int],
            title: str,
            badge: str,
            badge_bg: Tuple[int, int, int],
            img_path: Path,
        ) -> None:
            x0, y0, w, h = box
            draw.rounded_rectangle([x0, y0, x0 + w, y0 + h], radius=10, fill=(255, 255, 255), outline=(203, 213, 225), width=2)
            draw.text((x0 + 14, y0 + 10), title, fill=(15, 23, 42), font=f_card)
            bw = max(120, min(w - 28, int(len(badge) * 8.2 + 24)))
            draw.rounded_rectangle([x0 + 14, y0 + 36, x0 + 14 + bw, y0 + 60], radius=5, fill=badge_bg)
            draw.text((x0 + 22, y0 + 40), badge, fill=(255, 255, 255), font=f_small)
            with Image.open(img_path) as im:
                rgb = im.convert("RGB")
                max_w, max_h = w - 24, h - 76
                scale = min(max_w / rgb.width, max_h / rgb.height)
                rw, rh = max(1, int(rgb.width * scale)), max(1, int(rgb.height * scale))
                resized = rgb.resize((rw, rh), Image.Resampling.LANCZOS)
                px = x0 + 12 + (max_w - rw) // 2
                py = y0 + 68 + (max_h - rh) // 2
                canvas.paste(resized, (px, py))

        _paste_card(
            (24, 92, 504, 370),
            "① 主界面 SoM 影子冻帧",
            f"识别 {som_marks_count} 个 VB6 控件 · 外发动作 = 0",
            (29, 78, 216),
            som_png,
        )
        _paste_card(
            (548, 92, 504, 370),
            "② System Time + ③ HITL 防呆拦截",
            f"Fs: {systime_info['sample_rate_before']}→{systime_info['sample_rate_after']} Hz | 25MHz 阻断",
            (180, 83, 9),
            systime_png,
        )
        _paste_card(
            (1072, 92, 504, 370),
            "④ 双击画布元器件 Sinusoid (Token 0)",
            f"Amp {token_info['amp_before']}→{token_info['amp_after']}V · Freq {token_info['freq_before']}→{token_info['freq_after']}Hz",
            (4, 120, 87),
            sinusoid_png,
        )
        _paste_card(
            (24, 480, 764, 476),
            "⑤ 改参前基准仿真结果 (Run System & Auto Plot)",
            f"Fs={systime_info['sample_rate_before']} Hz, A={token_info['amp_before']} V, f0={token_info['freq_before']} Hz",
            (71, 85, 105),
            baseline_plot,
        )
        _paste_card(
            (812, 480, 764, 476),
            "⑥ 改参重跑后最新仿真结果 (16-QAM 4 路信号对比)",
            f"Fs={systime_info['sample_rate_after']} Hz, A={token_info['amp_after']} V, f0={token_info['freq_after']} Hz (已落盘 SHA-256 审计)",
            (4, 120, 87),
            modified_plot,
        )
        _ = hitl_msg
        out_path.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(out_path, format="PNG")

    def run_full_qam_workflow(
        self,
        *,
        sv_exe: Path = DEFAULT_SYSTEMVIEW_EXE,
        src_svu: Path = DEFAULT_SYSTEMVIEW_SAMPLE_SVU,
        work_dir: Path,
        comparison_out: Path,
        sample_rate_hz: str = "100",
        amplitude_v: str = "1.5",
        frequency_hz: str = "12",
        hitl_test_rate_hz: str = "25000000",
    ) -> SystemViewWorkflowResult:
        """Execute full 6-stage real SystemView 5.0 workflow safely against an isolated .svu copy."""
        self.audit_ledger.check_write()
        if not sv_exe.exists():
            raise FileNotFoundError(f"SystemView executable not found: {sv_exe}")
        if not src_svu.exists():
            raise FileNotFoundError(f"SystemView sample project not found: {src_svu}")

        rid = f"svwf_{uuid.uuid4().hex[:8]}"
        svu_copy = self.prepare_sandbox_svu(src_svu, work_dir)
        som_png_path = work_dir / "stage1_som_twin.png"
        systime_after_path = work_dir / "stage4_systime_after.png"
        sin_after_path = work_dir / "stage5_sinusoid_after.png"
        base_plot_path = work_dir / "stage2_baseline_plot.png"
        mod_plot_path = work_dir / "stage6_modified_plot.png"

        proc = subprocess.Popen([str(sv_exe), str(svu_copy)], cwd=str(work_dir))
        try:
            main_hwnd = self._wait_window(proc.pid, svu_copy.stem, timeout_s=15.0)
            time.sleep(2.2)

            # Stage 1: Main schematic capture + 0-outbound DesktopSnapshotTwin freeze
            main_controls = self.backend.inspect_controls(main_hwnd)
            main_png, main_rect = self.backend.capture_window_png(main_hwnd)
            twin_frame = self.twin.capture_frozen_twin(
                profile_id="systemview-dsp-template",
                window_title=self._window_title(main_hwnd),
                window_rect=main_rect,
                png_bytes=main_png,
                controls=main_controls,
            )
            som_png_path.write_bytes(twin_frame.som_png_bytes)

            # Stage 2: Baseline simulation before parameter mutation, then close Analysis MDI so main schematic stays clear
            base_sim = self.run_simulation_and_capture(main_hwnd, proc.pid, base_plot_path)
            if isinstance(base_sim.get("analysis_hwnd"), int):
                self._close_window(int(base_sim["analysis_hwnd"]))
                time.sleep(0.4)

            # Stage 3: High-risk HITL guardrail check (>= 10 MHz sample rate)
            sv_profile = load_desktop_profile("systemview-dsp-template")
            runner = DesktopTaskRunner(
                self.backend,
                skills_root=self.skills_root,
                audit_ledger=self.audit_ledger,
            )
            hitl_outcome = asyncio.run(
                runner.execute_task(sv_profile, payload={
                    "business_ref": str(src_svu.resolve()), "sample_rate_hz": hitl_test_rate_hz,
                }, approved=False)
            )
            if hitl_outcome.status != "PENDING_APPROVAL" or hitl_outcome.outbound_twin_actions != 0:
                raise RuntimeError(f"Expected PENDING_APPROVAL from HITL gate, got {hitl_outcome}")

            # Stage 4: Update Sample Rate in System Time Specification dialog
            self.audit_ledger.check_write()
            systime_res = self.update_system_time(
                main_hwnd,
                proc.pid,
                sample_rate_hz=sample_rate_hz,
                commit=True,
                after_png=systime_after_path,
            )

            # Stage 5: Double-click Sinusoid Token 0 on canvas & update Amplitude/Frequency
            self.audit_ledger.check_write()
            token_res = self.edit_token_sinusoid(
                main_hwnd,
                proc.pid,
                amplitude_v=amplitude_v,
                frequency_hz=frequency_hz,
                commit=True,
                after_png=sin_after_path,
            )

            # Stage 6: Re-run simulation & capture post-edit 16-QAM plots
            mod_sim = self.run_simulation_and_capture(main_hwnd, proc.pid, mod_plot_path)

            self._compose_evidence_panel(
                out_path=comparison_out,
                som_png=som_png_path,
                systime_png=systime_after_path,
                sinusoid_png=sin_after_path,
                baseline_plot=base_plot_path,
                modified_plot=mod_plot_path,
                systime_info=systime_res,
                token_info=token_res,
                hitl_msg=hitl_outcome.message,
                som_marks_count=len(twin_frame.som_marks),
            )

            bundle = self.audit_ledger.seal(
                AuditBundle(
                    run_id=rid,
                    idempotency_key=f"sysview-{rid}",
                    tool_name="desktop.systemview_workflow",
                    tier_used="Win32_VB6_Hybrid",
                    twin_verified=False, reconciliation_rate=None, outcome="COMPLETED",
                    evidence_v2=evidence(rid, "systemview-dsp-template", "COMPLETED", app_type="desktop",
                                         refs={"comparison_panel": comparison_out.name}),
                    approver_signature="hitl_gate_enforced",
                )
            )

            return SystemViewWorkflowResult(
                run_id=rid,
                status="COMPLETED",
                svu_copy_name=svu_copy.name,
                hitl_blocked=True,
                hitl_message=hitl_outcome.message,
                sample_rate_before=systime_res["sample_rate_before"],
                sample_rate_after=systime_res["sample_rate_after"],
                token0_amp_before=token_res["amp_before"],
                token0_amp_after=token_res["amp_after"],
                token0_freq_before=token_res["freq_before"],
                token0_freq_after=token_res["freq_after"],
                som_marks_count=len(twin_frame.som_marks),
                outbound_twin_actions=twin_frame.outbound_desktop_actions,
                comparison_panel_path=comparison_out.name,
                audit_sha256=bundle.bundle_sha256,
                baseline_plot_status=str(base_sim.get("status_banner", "")),
                modified_plot_status=str(mod_sim.get("status_banner", "")),
                evidence={
                    **projection(bundle),
                    "baseline_plots": base_sim.get("plots", []),
                    "modified_plots": mod_sim.get("plots", []),
                    "window_rect": list(main_rect),
                },
            )
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=4.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
            time.sleep(0.25)

    def build_circuit_interactive(
        self,
        *,
        sv_exe: Path = DEFAULT_SYSTEMVIEW_EXE,
        out_dir: Optional[Path] = None,
        sample_rate_hz: str = "1000",
        frequency_hz: str = "50",
        amplitude_v: str = "2.0",
        keep_open: bool = False,
    ) -> Dict[str, Any]:
        """Interactive foreground desktop builder: drag Source -> Sink, wire, configure, and run."""
        from ctypes import wintypes

        pt = wintypes.POINT()
        has_cursor = bool(self._user32.GetCursorPos(ctypes.byref(pt)))
        fg = int(self._user32.GetForegroundWindow())
        if not has_cursor or fg == 0:
            return {
                "status": "REQUIRES_INTERACTIVE_DESKTOP",
                "reason": (
                    "Current shell has no interactive Windows foreground desktop session "
                    f"(GetCursorPos={int(has_cursor)}, GetForegroundWindow={fg}). "
                    "Run the CLI command in an unlocked desktop PowerShell terminal to execute live drag-and-wire."
                ),
                "command": "python -m packages.openjiuwen_legacy_mcp.cli systemview-build",
            }

        self.audit_ledger.check_write()
        if not sv_exe.exists():
            raise FileNotFoundError(f"SystemView executable not found: {sv_exe}")

        target_dir = out_dir or Path("runtime_systemview_build")
        target_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen([str(sv_exe)], cwd=str(target_dir))
        try:
            main_hwnd = self._wait_window(proc.pid, "SystemView", timeout_s=15.0)
            time.sleep(2.2)
            for hwnd, _cls, title in self._find_windows_by_pid(proc.pid):
                if "tip" in title.lower():
                    self._close_window(hwnd)
                    time.sleep(0.3)

            if not self.backend._focus_window(main_hwnd):
                return {
                    "status": "REQUIRES_INTERACTIVE_DESKTOP",
                    "reason": "Unable to bring SystemView window to foreground for real mouse drag.",
                    "command": "python -m packages.openjiuwen_legacy_mcp.cli systemview-build",
                }

            ctrls = self.backend.inspect_controls(main_hwnd)
            palette = next(
                (n for n in ctrls if n.class_name.lower() == "thunderrt6pictureboxdc" and 35 <= n.screen_bbox[2] <= 60 and n.screen_bbox[3] > 400),
                None,
            )
            canvases = [n for n in ctrls if n.class_name.lower() == "thunderrt6pictureboxdc"]
            canvas = max(canvases, key=lambda n: n.screen_bbox[2] * n.screen_bbox[3])
            if palette is None:
                raise RuntimeError("Left token palette ThunderRT6PictureBoxDC not found")

            px, py, pw, _ = palette.screen_bbox
            cx, cy, _, _ = canvas.screen_bbox

            def _drag_mouse(x0: int, y0: int, x1: int, y1: int, steps: int = 16) -> None:
                self._user32.SetCursorPos(x0, y0)
                time.sleep(0.08)
                self._user32.mouse_event(self.backend._MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
                for s in range(1, steps + 1):
                    nx = int(x0 + (x1 - x0) * s / steps)
                    ny = int(y0 + (y1 - y0) * s / steps)
                    self._user32.SetCursorPos(nx, ny)
                    time.sleep(0.015)
                self._user32.mouse_event(self.backend._MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
                time.sleep(0.25)

            # Drag Source token & Sink token onto canvas
            _drag_mouse(px + pw // 2, py + 105, cx + 260, cy + 260)
            _drag_mouse(px + pw // 2, py + 915, cx + 560, cy + 260)
            # Drag wire between Source right port & Sink left port (or connect via canvas drag)
            _drag_mouse(cx + 286, cy + 260, cx + 534, cy + 260)

            self.update_system_time(main_hwnd, proc.pid, sample_rate_hz=sample_rate_hz, commit=True)
            self.edit_token_sinusoid(
                main_hwnd,
                proc.pid,
                token_rel_xy=((260 + cx - self.backend._window_rect(main_hwnd)[0]) / max(1, self.backend._window_rect(main_hwnd)[2]),
                              (260 + cy - self.backend._window_rect(main_hwnd)[1]) / max(1, self.backend._window_rect(main_hwnd)[3])),
                amplitude_v=amplitude_v,
                frequency_hz=frequency_hz,
                commit=True,
            )
            plot_path = target_dir / "interactive_build_plot.png"
            sim_res = self.run_simulation_and_capture(main_hwnd, proc.pid, plot_path)
            if keep_open:
                time.sleep(5.0)
            return {
                "status": "COMPLETED",
                "plot_png": str(plot_path),
                "sim": sim_res,
            }
        finally:
            if not keep_open:
                proc.terminate()
                try:
                    proc.wait(timeout=4.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
