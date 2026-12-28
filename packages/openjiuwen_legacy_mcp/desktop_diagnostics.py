"""Diagnostic evidence for one read-only desktop observation, collected before cleanup."""
from contextvars import ContextVar
import re
from secrets import token_hex

from .desktop_target import WindowRefused


_REASONS = {
    "DESKTOP_UNAVAILABLE": ("admission", "请核实当前 Windows 桌面及其访问权限。"),
    "ADMISSION_FAILED": ("admission", "请核对本地程序版本及隔离环境的准入条件。"),
    "PROCESS_CREATE_FAILED": ("process", "请核对程序的运行前提及启动权限。"),
    "PROCESS_IDENTITY_UNVERIFIED": ("process", "请核对程序实例和隔离环境。"),
    "PROCESS_EXITED": ("process", "请在本机查看应用退出记录。"),
    "WINDOW_WAIT_TIMEOUT": ("window", "请在本机确认当前实例是否仍在加载。"),
    "NO_MAIN_WINDOW": ("window", "请确认目标程序已显示可见主窗口。"),
    "WINDOW_AMBIGUOUS": ("window", "请在本机辨认目标实例并选择唯一窗口。"),
    "WINDOW_BLOCKED": ("window", "请核对当前弹窗及窗口状态。"),
    "WINDOW_CHANGED": ("window", "请重新确认当前实例和窗口。"),
    "STARTUP_BLOCKED": ("window", "请在本机核对程序显示的启动错误。"),
    "CONTROL_SCAN_FAILED": ("controls", "请在本机核对窗口中的控件是否可读取。"),
    "UIA_TIMEOUT": ("controls", "请确认当前窗口的辅助功能接口已响应。"),
    "IMAGE_SCOPE_DENIED": ("image", "请在本机核对窗口范围及敏感内容。"),
    "IMAGE_CAPTURE_FAILED": ("image", "请核对当前窗口的显示状态及采集权限。"),
    "IMAGE_BLANK": ("image", "请在本机确认窗口已绘制可见内容。"),
}
_FLAGS = {"process_created", "process_alive", "input_idle_timeout", "uia_available", "permission_verified"}
_COUNTS = {"visible_roots", "disabled_roots", "owned_windows", "win32_controls", "readable_controls",
           "window_wait_ms", "process_create_ms", "hidden_controls", "occluded_controls"}
_current = ContextVar("desktop_open_observation", default=None)


class Observation:
    def __init__(self):
        self.evidence = {}
        self.reason = None

    def run(self, fn, *args):
        token = _current.set(self)
        try:
            return fn(*args)
        finally:
            _current.reset(token)

    def payload(self, mode, *, open_only=False):
        if self.reason not in _REASONS:
            return None
        stage, step = _REASONS[self.reason]
        result = dict(mode=mode, stage=stage, reason=self.reason, next_step=step,
                      correlation_id=token_hex(8), evidence=dict(self.evidence))
        if open_only:
            result["action_dispatched"] = False
        return result


def record(**facts):
    observation = _current.get()
    if observation is None or observation.reason:
        return
    for key, value in facts.items():
        if key in _FLAGS and type(value) is bool:
            observation.evidence[key] = value
        elif key in _COUNTS and type(value) is int and value >= 0:
            observation.evidence[key] = min(value, 1_000_000)
        elif key == "program_version_sha256" and type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value):
            observation.evidence[key] = value


def stopped(reason):
    observation = _current.get()
    if observation is not None and observation.reason is None and reason in _REASONS:
        observation.reason = reason


def control_failure_reason(exc):
    # UIAutomationCoreApi.h defines UIA_E_TIMEOUT as HRESULT 0x80131505.
    if isinstance(exc, TimeoutError) or getattr(exc, "hresult", None) in (-2146233083, 0x80131505):
        return "UIA_TIMEOUT"
    return "CONTROL_SCAN_FAILED"


def attached_failure(exc, pattern, *, open_only=False):
    """Use the producer's specific signal, never the general HTTP classification."""
    obs = Observation()
    if isinstance(exc, WindowRefused):
        obs.reason = {"IMAGE_BLANK": "IMAGE_BLANK", "IMAGE_CAPTURE_FAILED": "IMAGE_CAPTURE_FAILED",
                      "UIA_TIMEOUT": "UIA_TIMEOUT", "CONTROL_SCAN_FAILED": "CONTROL_SCAN_FAILED",
                      "APP_STARTUP_BLOCKED": "STARTUP_BLOCKED", "WINDOW_CHANGED": "WINDOW_CHANGED",
                      "WINDOW_AMBIGUOUS": "WINDOW_AMBIGUOUS", "WINDOW_BLOCKED": "WINDOW_BLOCKED"}.get(exc.status)
    elif type(exc) is LookupError and exc.args == (f"No visible desktop window matching regex {pattern!r}",):
        obs.reason = "NO_MAIN_WINDOW"
        obs.evidence["matching_windows"] = 0
    elif type(exc) is RuntimeError:
        if exc.args == ("Win32DesktopBackend is only supported on Windows (win32)",):
            obs.reason = "DESKTOP_UNAVAILABLE"
        elif exc.args == ("Target window is minimized; restore it before capturing.",):
            obs.reason = "IMAGE_SCOPE_DENIED"
    return obs.payload("B", open_only=open_only)
