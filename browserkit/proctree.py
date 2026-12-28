"""轻量跨平台进程树工具（P0 浏览器关闭兜底）：只用标准库，不依赖 psutil。

daemon 在 open 前记录后代 PID 快照，open 成功后的新增后代归属该会话；
close 超时或关闭后残留时按 PID 强杀，避免浏览器/渲染子进程泄漏。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import os
import signal
import subprocess
import time
from pathlib import Path


def _windows_parent_map() -> dict[int, int]:
    import ctypes
    from ctypes import wintypes

    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32FirstW.restype = wintypes.BOOL
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL

    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return {}
    out: dict[int, int] = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            out[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return out


def _proc_parent_map() -> dict[int, int]:
    out: dict[int, int] = {}
    try:
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                raw = Path(f"/proc/{name}/stat").read_text(encoding="utf-8", errors="ignore")
                rest = raw.rsplit(")", 1)[1].strip().split()
                out[int(name)] = int(rest[1])
            except Exception:  # noqa: BLE001
                _log_ignore(__name__, "line 73"); continue
    except Exception:  # noqa: BLE001
        _log_ignore(__name__, "line 75")
    if out:
        return out
    try:
        r = subprocess.run(["ps", "-eo", "pid=,ppid="], capture_output=True, text=True, timeout=3)
        for line in r.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                out[int(parts[0])] = int(parts[1])
    except Exception:  # noqa: BLE001
        _log_ignore(__name__, "line 85")
    return out


def _parent_map() -> dict[int, int]:
    return _windows_parent_map() if os.name == "nt" else _proc_parent_map()


def descendant_pids(root_pid: int | None = None) -> set[int]:
    """返回 root_pid（默认当前进程）的全部后代 PID（不含 root 自身）。"""
    root = os.getpid() if root_pid is None else int(root_pid)
    parents = _parent_map()
    children: dict[int, list[int]] = {}
    for pid, ppid in parents.items():
        children.setdefault(ppid, []).append(pid)
    out: set[int] = set()
    stack = list(children.get(root, []))
    while stack:
        pid = stack.pop()
        if pid in out or pid == root:
            continue
        out.add(pid)
        stack.extend(children.get(pid, []))
    return out


def pid_alive(pid: int) -> bool:
    try:
        pid = int(pid)
    except Exception:  # noqa: BLE001
        return False
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            k32.GetExitCodeProcess.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                return ctypes.get_last_error() == 5  # access denied => 进程仍存在
            try:
                code = wintypes.DWORD()
                if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return False
                return code.value == 259  # STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:  # noqa: BLE001
        return False


def kill_pids(pids) -> dict:
    """强杀给定 PID 列表（Windows 用 taskkill /T；POSIX 用 SIGKILL），返回实际终止结果。"""
    targets = []
    for p in pids or []:
        try:
            n = int(p)
        except Exception:  # noqa: BLE001
            _log_ignore(__name__, "line 161"); continue
        if n > 0 and n != os.getpid() and n not in targets:
            targets.append(n)
    before = [p for p in targets if pid_alive(p)]
    if not before:
        return {"requested": targets, "killed": [], "failed": []}
    for pid in before:
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=5, creationflags=0x08000000, check=False)
            else:
                os.kill(pid, signal.SIGKILL)
        except Exception:  # noqa: BLE001
            _log_ignore(__name__, "line 176")
    deadline = time.time() + 1.5
    while time.time() < deadline:
        alive = [p for p in before if pid_alive(p)]
        if not alive:
            break
        time.sleep(0.05)
    failed = [p for p in before if pid_alive(p)]
    killed = [p for p in before if p not in failed]
    return {"requested": targets, "killed": killed, "failed": failed}
