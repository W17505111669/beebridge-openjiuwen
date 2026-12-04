"""进程内线程锁与临时文件原子替换工具，消除 JSON 状态文件并发写损坏。"""
from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict

_LOCKS_GUARD = threading.Lock()
_FILE_LOCKS: Dict[str, threading.RLock] = {}


def get_file_lock(path: Path) -> threading.RLock:
    """按规范化文件路径返回进程级可重入锁（threading.RLock）。"""
    key = str(Path(path).resolve())
    with _LOCKS_GUARD:
        lock = _FILE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _FILE_LOCKS[key] = lock
        return lock


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """使用同目录临时文件 + os.replace 实现原子落盘，避免截断或脏读。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lock = get_file_lock(target)
    with lock:
        fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding=encoding) as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            for attempt in range(10):
                try:
                    os.replace(str(tmp_path), str(target))
                    break
                except PermissionError:
                    if attempt == 9:
                        raise
                    time.sleep(0.005 * (attempt + 1))
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise


def atomic_write_json(path: Path, data: Any, indent: int = 2) -> None:
    """将对象序列化为格式化 UTF-8 JSON 并原子写入磁盘。"""
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=indent), encoding="utf-8")


def locked_read_text(path: Path, default: str = "", encoding: str = "utf-8") -> str:
    """在文件锁保护下读取文本，文件不存在时返回默认值。"""
    target = Path(path)
    lock = get_file_lock(target)
    with lock:
        if not target.exists():
            return default
        return target.read_text(encoding=encoding)


def locked_read_json(path: Path, default: Any = None, encoding: str = "utf-8") -> Any:
    """在文件锁保护下读取并解析 JSON，文件不存在或为空时返回深拷贝默认值。"""
    target = Path(path)
    lock = get_file_lock(target)
    with lock:
        if not target.exists():
            return copy.deepcopy(default)
        raw = target.read_text(encoding=encoding).strip()
        if not raw:
            return copy.deepcopy(default)
        return json.loads(raw)


def atomic_update_json(
    path: Path,
    default: Any,
    updater: Callable[[Any], Any],
    *,
    indent: int = 2,
) -> Any:
    """在同一文件可重入锁下原子完成 读取 -> 变更 -> 临时文件替换落盘。"""
    target = Path(path)
    lock = get_file_lock(target)
    with lock:
        current = locked_read_json(target, default)
        updated = updater(current)
        atomic_write_json(target, updated, indent=indent)
        return updated
