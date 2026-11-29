"""Windows 剪贴板（纯 ctypes，无额外依赖）：读写文本、读取复制的文件列表。非 Windows 平台静默降级。"""
from __future__ import annotations

import ctypes
import sys
import time
from pathlib import Path

from .util import log

CF_UNICODETEXT = 13
CF_HDROP = 15
GMEM_MOVEABLE = 0x0002

if sys.platform == "win32":
    from ctypes import wintypes

    _u32 = ctypes.WinDLL("user32", use_last_error=True)
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _sh32 = ctypes.WinDLL("shell32", use_last_error=True)

    _u32.OpenClipboard.argtypes = [wintypes.HWND]
    _u32.OpenClipboard.restype = wintypes.BOOL
    _u32.CloseClipboard.restype = wintypes.BOOL
    _u32.EmptyClipboard.restype = wintypes.BOOL
    _u32.GetClipboardData.argtypes = [wintypes.UINT]
    _u32.GetClipboardData.restype = wintypes.HANDLE
    _u32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    _u32.SetClipboardData.restype = wintypes.HANDLE
    _u32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    _u32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    _u32.GetClipboardSequenceNumber.restype = wintypes.DWORD
    _k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _k32.GlobalAlloc.restype = wintypes.HGLOBAL
    _k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    _k32.GlobalLock.restype = wintypes.LPVOID
    _k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    _k32.GlobalUnlock.restype = wintypes.BOOL
    _k32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    _k32.GlobalFree.restype = wintypes.HGLOBAL
    _sh32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
    _sh32.DragQueryFileW.restype = wintypes.UINT


def available() -> bool:
    return sys.platform == "win32"


class _Open:
    """剪贴板可能被其他程序短暂占用，重试几次。"""

    def __enter__(self):
        for _ in range(20):
            if _u32.OpenClipboard(None):
                return self
            time.sleep(0.05)
        raise OSError("剪贴板被其他程序占用")

    def __exit__(self, *exc):
        _u32.CloseClipboard()


def get_text() -> str:
    if not available() or not _u32.IsClipboardFormatAvailable(CF_UNICODETEXT):
        return ""
    try:
        with _Open():
            h = _u32.GetClipboardData(CF_UNICODETEXT)
            if not h:
                return ""
            p = _k32.GlobalLock(h)
            if not p:
                return ""
            try:
                return ctypes.wstring_at(p)
            finally:
                _k32.GlobalUnlock(h)
    except OSError as e:
        log.debug(f"读取剪贴板失败：{e}")
        return ""


def set_text(text: str) -> bool:
    if not available():
        return False
    data = ctypes.create_unicode_buffer(text)
    size = ctypes.sizeof(data)
    try:
        with _Open():
            _u32.EmptyClipboard()
            h = _k32.GlobalAlloc(GMEM_MOVEABLE, size)
            if not h:
                return False
            p = _k32.GlobalLock(h)
            if not p:
                _k32.GlobalFree(h)
                return False
            ctypes.memmove(p, data, size)
            _k32.GlobalUnlock(h)
            if not _u32.SetClipboardData(CF_UNICODETEXT, h):
                _k32.GlobalFree(h)  # 设置成功后内存归系统所有，失败才需要自己释放
                return False
            return True
    except OSError as e:
        log.debug(f"写入剪贴板失败：{e}")
        return False


def get_files() -> list[Path]:
    """资源管理器里 Ctrl+C 复制的文件。"""
    if not available() or not _u32.IsClipboardFormatAvailable(CF_HDROP):
        return []
    try:
        with _Open():
            h = _u32.GetClipboardData(CF_HDROP)
            if not h:
                return []
            n = _sh32.DragQueryFileW(h, 0xFFFFFFFF, None, 0)
            out = []
            for i in range(n):
                ln = _sh32.DragQueryFileW(h, i, None, 0)
                buf = ctypes.create_unicode_buffer(ln + 1)
                _sh32.DragQueryFileW(h, i, buf, ln + 1)
                out.append(Path(buf.value))
            return out
    except OSError as e:
        log.debug(f"读取剪贴板文件失败：{e}")
        return []


def sequence() -> int:
    """剪贴板内容每变化一次，序号加一；watch 模式用它判断是否有新复制。"""
    return int(_u32.GetClipboardSequenceNumber()) if available() else 0
