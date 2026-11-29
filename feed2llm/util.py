"""通用工具：控制台编码、日志、进度条、文件名与时间格式化。"""
from __future__ import annotations

import logging
import re
import sys
import threading
import time

log = logging.getLogger("feed2llm")


def setup_console(verbose: bool = False) -> None:
    """Windows 控制台统一 UTF-8 输出，并配置日志格式。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    if not log.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(_Formatter())
        log.addHandler(handler)
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.propagate = False


class _Formatter(logging.Formatter):
    PREFIX = {logging.DEBUG: "  · ", logging.INFO: "", logging.WARNING: "[!] ", logging.ERROR: "[x] "}

    def format(self, record: logging.LogRecord) -> str:
        return self.PREFIX.get(record.levelno, "") + record.getMessage()


_INVALID_FS = re.compile(r'[\\/:*?"<>|\r\n\t]+')


def safe_filename(name: str, maxlen: int = 80) -> str:
    name = _INVALID_FS.sub("_", name).strip(" ._")
    name = re.sub(r"\s+", " ", name)
    return (name[:maxlen].rstrip(" ._") or "untitled")


def fmt_duration(sec: float | None) -> str:
    if sec is None or sec < 0:
        return "未知"
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_ts(sec: float) -> str:
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


class Progress:
    """单行刷新的进度显示，线程安全，自动节流。"""

    def __init__(self, label: str, total: float | None = None, unit: str = "MB", scale: float = 1 / 1048576):
        self.label, self.total, self.unit, self.scale = label, total, unit, scale
        self.done = 0.0
        self._lock = threading.Lock()
        self._t0 = time.monotonic()
        self._last = 0.0
        self._tty = sys.stderr.isatty()

    def add(self, n: float) -> None:
        with self._lock:
            self.done += n
            self._render()

    def set(self, value: float) -> None:
        with self._lock:
            self.done = value
            self._render()

    def _render(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last < (0.2 if self._tty else 5.0):
            return
        self._last = now
        elapsed = max(now - self._t0, 1e-6)
        d = self.done * self.scale
        rate = d / elapsed
        if self.total:
            t = self.total * self.scale
            pct = min(self.done / self.total * 100, 100)
            text = f"  {self.label} {pct:5.1f}%  {d:.1f}/{t:.1f} {self.unit}  {rate:.1f} {self.unit}/s"
        else:
            text = f"  {self.label} {d:.1f} {self.unit}  {rate:.1f} {self.unit}/s"
        if self._tty:
            sys.stderr.write("\r" + text.ljust(70))
        else:
            # 非终端（重定向到文件/管道）时逐行输出，进度没变的行不重复打印
            key = text.split("  ")[1] if "  " in text else text
            if key == getattr(self, "_last_key", None):
                return
            self._last_key = key
            sys.stderr.write(text + "\n")
        sys.stderr.flush()

    def close(self) -> None:
        with self._lock:
            self._render(force=True)
            if self._tty:
                sys.stderr.write("\n")
                sys.stderr.flush()
