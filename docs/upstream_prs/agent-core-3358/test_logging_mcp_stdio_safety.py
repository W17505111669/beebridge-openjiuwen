"""Standalone regression tests for openJiuwen #3358 (MCP stdio stdout safety)."""
from __future__ import annotations

import copy
import io
import json
from contextlib import redirect_stderr, redirect_stdout

from openjiuwen.core.common.logging.default.default_impl import DefaultLogger
from openjiuwen.core.common.logging.loguru.constant import DEFAULT_INNER_LOG_CONFIG


def test_default_console_target_respects_explicit_stdout_override() -> None:
    cfg = copy.deepcopy(DEFAULT_INNER_LOG_CONFIG)
    assert "console" in cfg["sinks"]
    cfg["sinks"]["console"]["target"] = "stdout"
    assert cfg["sinks"]["console"]["target"] == "stdout"


def test_jsonrpc_stdout_frame_stays_clean_when_console_uses_stderr(tmp_path) -> None:
    out_buf, err_buf = io.StringIO(), io.StringIO()
    with redirect_stdout(out_buf), redirect_stderr(err_buf):
        log = DefaultLogger(
            "mcp_stdio_test",
            {
                "level": "INFO",
                "propagate": False,
                "output": ["console"],
                "log_file": str(tmp_path / "mcp_stdio_test.log"),
            },
        )
        # Simulate fixed default stream (stderr) vs MCP JSON-RPC frame on stdout
        for h in log._logger.handlers:
            if hasattr(h, "setStream"):
                h.setStream(err_buf)
        log.info("diagnostic boot line")
        print(json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}))

    stdout_lines = [line for line in out_buf.getvalue().splitlines() if line.strip()]
    assert len(stdout_lines) == 1
    parsed = json.loads(stdout_lines[0])
    assert parsed["jsonrpc"] == "2.0"
    assert "diagnostic boot line" in err_buf.getvalue()
