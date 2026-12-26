"""Optional tests for the reviewed Pro binary and Pro templates. Use a private Windows desktop."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from uuid import uuid4

import pytest

from packages.openjiuwen_legacy_mcp.desktop_adapter import (
    DesktopDriftDetectedError, Win32DesktopBackend, inspect_desktop_window_to_profile,
)

pytestmark = pytest.mark.skipif(sys.platform != "win32" or not os.getenv("FORMLAB_PRO_DIR"),
                                reason="requires a separate FormLab Pro test installation")


@pytest.mark.parametrize("template,scenario", [
    ("purchase", "grid"), ("stock", "grid"), ("purchase", "locked"),
    ("employee", "base"), ("purchase", "base"), ("expense", "grid"),
])
def test_pro_controls(tmp_path, template, scenario):
    lab = Path(os.environ["FORMLAB_PRO_DIR"])
    exe = tmp_path / "FormLabPro.exe"
    shutil.copyfile(lab / exe.name, exe)
    assert hashlib.sha256(exe.read_bytes()).hexdigest() == (
        "efbd5889f1c39933a5031a831a353f7ba8058ec64d01aab383a14035b0af40ff")
    filename = template + ".json"
    spec = json.loads((lab / "source/templates" / filename).read_text("utf-8-sig"))
    spec["name"] += " [" + uuid4().hex[:10] + "]"
    data = tmp_path / "trial"
    (data / "templates").mkdir(parents=True)
    (data / "templates" / filename).write_text(json.dumps(spec,ensure_ascii=False),encoding="utf8")
    backend = Win32DesktopBackend()
    title = "^" + re.escape("FormLab · " + spec["name"] + " — 桌面自动化测试台") + "$"
    process = subprocess.Popen([exe,"--template",template,"--data",data,"--scenario",scenario],cwd=tmp_path)
    try:
        for _ in range(160):
            if backend.matching_windows(title):
                break
            time.sleep(.05)
        time.sleep(.45)
        (hwnd, _, _), = backend.matching_windows(title)
        assert backend.window_process_id(hwnd) == process.pid and process.poll() is None
        controls = backend.inspect_controls(hwnd)
        profile = inspect_desktop_window_to_profile(title,backend=backend)
        keys = {c.field_key for c in profile.controls}
        scene, = [c for c in profile.controls if c.control_name == "测试场景"]
        assert scene.action == "read_text"
        if template == "employee":
            assert {"工作模式_驻场","工作模式_混合","工作模式_远程","调入部门","姓名","员工编号",
                    "领用设备","开通门禁","生效日期","调动说明"} <= keys
            assert not {"来源","资产编号","门禁区域"} & keys
        elif scenario == "locked":
            assert not {"交付仓库","供应商","币种"} & keys
            currency, = [n for n in controls if n.native_id == "1005"]
            assert currency.text == "人民币" and currency.read_only
            assert process.poll() is None and backend.window_process_id(hwnd) == process.pid
            with pytest.raises(DesktopDriftDetectedError):
                backend.set_control_text(hwnd, *currency.center_rel(), "测试改写")
            assert backend.read_control_text(hwnd, "", currency.control_id) == "人民币"
        else:
            expected = [None if f.get("readOnly") else f["label"] for f in spec["fields"]]
            expected.extend(None if c.get("readOnly") else f"{i+1}行{c['label']}"
                            for i,_ in enumerate(spec["rows"]) for c in spec["columns"])
            native = {c.control_id:c.native_id for c in controls}
            actual = {int(native[c.automation_id]):c.field_key
                      for c in profile.controls if c.action == "set_text"}
            assert actual == {1000+i:name for i,name in enumerate(expected) if name}
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=5)
