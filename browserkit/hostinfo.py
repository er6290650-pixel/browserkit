"""本机真机基线信息（本地、离线、纯标准库）。

v1.20.1：用于让无头 Chromium 的 screen / devicePixelRatio 与本机真实 Chrome 对齐，
并让 `bk fp check` 能把页面信号与本机屏幕基线比对；不联网、不读取页面数据。

支持环境变量 BK_HOST_SCREEN（例如 "1707x1067@1.5"）在无法探测显示的 Linux/CI
环境手动指定逻辑屏幕基线；探测失败返回 None，调用方保持原行为。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import os
import re
import sys


def _from_env():
    raw = (os.environ.get("BK_HOST_SCREEN") or "").strip()
    if not raw:
        return None
    m = re.match(r"^(\d{2,5})[xX](\d{2,5})(?:@([0-9]+(?:\.[0-9]+)?))?$", raw)
    if not m:
        return None
    w, h = int(m.group(1)), int(m.group(2))
    dpr = float(m.group(3)) if m.group(3) else 1.0
    if w < 100 or h < 100 or dpr <= 0 or dpr > 8:
        return None
    return {"width": w, "height": h, "availWidth": w, "availHeight": h,
            "dpr": round(dpr, 3), "source": "env"}


def _windows_screen():
    try:
        import ctypes
    except Exception:
        return None
    try:
        user32 = ctypes.windll.user32
        # 线程级 Per-Monitor V2 感知：读取物理像素与系统 DPI，再换算为浏览器 CSS 逻辑像素。
        # 使用线程级 API，避免改动 daemon 进程的全局 DPI 感知状态。
        prev = None
        set_ctx = getattr(user32, "SetThreadDpiAwarenessContext", None)
        if set_ctx is not None:
            try:
                prev = set_ctx(ctypes.c_void_p(-4))
            except Exception:
                prev = None
        try:
            w = int(user32.GetSystemMetrics(0))
            h = int(user32.GetSystemMetrics(1))
            dpi = 96
            try:
                dpi = int(user32.GetDpiForSystem())
            except Exception:
                try:
                    dpi = int(ctypes.windll.gdi32.GetDeviceCaps(user32.GetDC(0), 88))  # LOGPIXELSX
                except Exception:
                    dpi = 96
            work_w, work_h = w, h
            try:
                class _RECT(ctypes.Structure):
                    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]
                rect = _RECT()
                if user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
                    ww, wh = rect.right - rect.left, rect.bottom - rect.top
                    if ww > 0 and wh > 0:
                        work_w, work_h = ww, wh
            except Exception:
                _log_ignore(__name__, "line 69")
        finally:
            if prev is not None:
                try:
                    user32.SetThreadDpiAwarenessContext(prev)
                except Exception:
                    _log_ignore(__name__, "line 75")
        if w < 100 or h < 100 or dpi < 48 or dpi > 768:
            return None
        scale = dpi / 96.0
        lw, lh = int(round(w / scale)), int(round(h / scale))
        aw, ah = int(round(work_w / scale)), int(round(work_h / scale))
        if lw < 100 or lh < 100:
            return None
        return {"width": lw, "height": lh, "availWidth": min(lw, max(1, aw)), "availHeight": min(lh, max(1, ah)),
                "dpr": round(scale, 3), "source": "win32"}
    except Exception:
        return None


def screen_metrics():
    """返回本机主屏逻辑尺寸与缩放（CSS 像素）；无法探测时返回 None。"""
    env = _from_env()
    if env:
        return env
    if sys.platform.startswith("win"):
        return _windows_screen()
    return None
