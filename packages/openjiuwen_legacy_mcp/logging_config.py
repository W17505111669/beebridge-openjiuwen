"""蜂桥 BeeBridge 4.0 全局结构化 JSON 日志与 trace_id 上下文透传模块。"""
from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
import os
import sys
from typing import Any, Dict

TRACE_ID_CTX: ContextVar[str] = ContextVar("trace_id", default="-")


def get_trace_id() -> str:
    """获取当前协程/线程绑定的 trace_id。"""
    return TRACE_ID_CTX.get()


def set_trace_id(trace_id: str) -> Any:
    """设置当前上下文的 trace_id 并返回 ContextVar Token。"""
    return TRACE_ID_CTX.set(trace_id)


def reset_trace_id(token: Any) -> None:
    """恢复上下文先前的 trace_id。"""
    TRACE_ID_CTX.reset(token)


class JsonLogFormatter(logging.Formatter):
    """单行 JSON 结构化日志格式化器（自动注入 UTC 时间戳与 trace_id）。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "trace_id": getattr(record, "trace_id", None) or TRACE_ID_CTX.get(),
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str | None = None, json_format: bool = True) -> None:
    """初始化全进程结构化日志输出至 stderr（避免污染 MCP stdio stdout 帧）。"""
    eff_level = (level or os.getenv("BEEBRIDGE_LOG_LEVEL") or "INFO").upper()
    root = logging.getLogger()
    root.setLevel(getattr(logging, eff_level, logging.INFO))
    for handler in list(root.handlers):
        if getattr(handler, "_beebridge_configured", False):
            return
    handler = logging.StreamHandler(sys.stderr)
    handler._beebridge_configured = True  # type: ignore[attr-defined]
    if json_format:
        handler.setFormatter(JsonLogFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
    root.addHandler(handler)
