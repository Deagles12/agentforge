"""RAM/CPU measurement and OS limit settings without psutil. Windows only (ctypes); elsewhere everything is None.

Unknown is None, never 0.
"""
from __future__ import annotations

import os
import threading
from typing import Any, Mapping

MB = 2 ** 20


def limits_from(settings: Mapping[str, Any] | None) -> dict[str, Any]:
    """Keys memory_mb, job_memory_mb, cpu_percent (0-100] -> kwargs for ProcessTree.launch. Missing/None = no limit."""
    out: dict[str, Any] = {}
    for key, arg, scale, top in (("memory_mb", "memory_limit", MB, None), ("job_memory_mb", "job_memory_limit", MB, None),
                                 ("cpu_percent", "cpu_percent", 1, 100)):
        value = (settings or {}).get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0 or (top and value > top):
            raise ValueError(f"{key} must be a positive number" + (f" <= {top}" if top else ""))
        out[arg] = int(value * scale) if scale > 1 else value
    return out


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    class _Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD), ("peak_ws", ctypes.c_size_t),
                    ("ws", ctypes.c_size_t), ("rest", ctypes.c_size_t * 6)]

    class _Entry(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                    ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                    ("parent", wintypes.DWORD), ("pri", wintypes.LONG), ("flags", wintypes.DWORD),
                    ("exe", wintypes.WCHAR * 260)]

    _k = ctypes.WinDLL("kernel32", use_last_error=True)
    _p = ctypes.WinDLL("psapi", use_last_error=True)
    _k.OpenProcess.restype = wintypes.HANDLE
    _k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _k.CloseHandle.argtypes = (wintypes.HANDLE,)
    _k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    _k.Process32FirstW.argtypes = _k.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_Entry))
    _k.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    _p.GetProcessMemoryInfo.argtypes = (wintypes.HANDLE, ctypes.POINTER(_Counters), wintypes.DWORD)

    def _stats(pid: int) -> tuple[int, int, float] | None:
        """(working set, peak working set, cpu seconds) of one process, or None when it cannot be read."""
        h = _k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            c = _Counters()
            c.cb = ctypes.sizeof(c)
            ft = [wintypes.FILETIME() for _ in range(4)]
            if not _p.GetProcessMemoryInfo(h, ctypes.byref(c), c.cb) or not _k.GetProcessTimes(h, *map(ctypes.byref, ft)):
                return None
            ticks = sum((f.dwHighDateTime << 32) | f.dwLowDateTime for f in ft[2:])
            return c.ws, c.peak_ws, ticks / 1e7
        finally:
            _k.CloseHandle(h)

    def _tree(root: int) -> list[int]:
        snap = _k.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
        if snap in (None, ctypes.c_void_p(-1).value):
            return [root]
        kids: dict[int, list[int]] = {}
        try:
            e = _Entry()
            e.size = ctypes.sizeof(e)
            ok = _k.Process32FirstW(snap, ctypes.byref(e))
            while ok:
                kids.setdefault(e.parent, []).append(e.pid)
                ok = _k.Process32NextW(snap, ctypes.byref(e))
        finally:
            _k.CloseHandle(snap)
        out, todo = [], [root]
        while todo:
            pid = todo.pop()
            if pid not in out:
                out.append(pid)
                todo += kids.get(pid, [])
        return out
else:
    def _stats(pid):
        return None

    def _tree(root):
        return [root]


def _pid(target) -> int | None:
    pid = getattr(getattr(target, "process", target), "pid", target)
    return pid if isinstance(pid, int) else None


def sample_process_tree(target, *, include_root: bool = True) -> dict[str, Any]:
    """Sum a process and its descendants. target: pid, Popen or ProcessTree. Values are None when unknown.

    peak_mb sums per-process peak working sets (an upper bound for the tree at any one instant).
    """
    unknown = {"processes": None, "rss_mb": None, "peak_rss_mb": None, "cpu_s": None}
    pid = _pid(target)
    if pid is None or _stats(pid) is None:
        return unknown
    got = [s for p in _tree(pid) if (include_root or p != pid) and (s := _stats(p))]
    if not got:
        return unknown
    return {"processes": len(got), "rss_mb": round(sum(s[0] for s in got) / MB, 1),
            "peak_rss_mb": round(sum(s[1] for s in got) / MB, 1), "cpu_s": round(sum(s[2] for s in got), 2)}


class TreeSampler:
    """Polls descendants of `root` (default: this process) so short-lived workers are not lost when they exit.

    children_peak_rss_mb is the maximum over polls of the summed CURRENT working sets of the live descendants
    (peak concurrent memory). Working sets count shared pages once per process, so it can overstate real memory.
    Totals are lower bounds: a child or spike between two polls is missed. CPU is the sum of per-process cpu (last seen).
    """

    def __init__(self, root: int | None = None, interval: float = 0.2):
        self.root = root or os.getpid()
        self.interval = interval
        self.cpu: dict[int, float] = {}  # pid -> cpu s
        self.peak_ws = 0  # max over polls of summed current working set bytes
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._start = _stats(self.root)

    def _poll(self) -> None:
        total = 0
        for pid in _tree(self.root):
            if pid != self.root and (s := _stats(pid)):
                total += s[0]
                self.cpu[pid] = max(self.cpu.get(pid, 0), s[2])
        self.peak_ws = max(self.peak_ws, total)

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            self._poll()

    def start(self) -> None:
        if self._start:
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(2)
            self._poll()

    def result(self) -> dict[str, float | None]:
        """service_* is this process (peak is its lifetime peak, cpu is the delta over the run); children_* its tree."""
        end = _stats(self.root)
        if not self._start or not end:
            return {"service_peak_rss_mb": None, "service_cpu_s": None, "children_peak_rss_mb": None, "children_cpu_s": None}
        return {"service_peak_rss_mb": round(end[1] / MB, 1), "service_cpu_s": round(end[2] - self._start[2], 2),
                "children_peak_rss_mb": round(self.peak_ws / MB, 1),
                "children_cpu_s": round(sum(self.cpu.values()), 2)}
