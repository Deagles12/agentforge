"""Own a subprocess tree for the lifetime of a local AgentForge session."""
from __future__ import annotations

import os
import signal
import subprocess
from threading import Lock


class ProcessTree:
    def __init__(self):
        self.process = None
        self.job = None
        self.applied = {}
        self.limit_errors = {}
        self.lock = Lock()

    def launch(self, command, *, memory_limit=None, job_memory_limit=None, cpu_percent=None, **kwargs):
        """Optional OS limits (bytes / percent of all CPUs). `applied` lists only limits the OS accepted;
        `limit_errors` says why any other requested limit is not in force."""
        asked = {k: v for k, v in (("process_memory_bytes", memory_limit), ("job_memory_bytes", job_memory_limit),
                                   ("cpu_percent", cpu_percent)) if v is not None}
        self.applied = {}
        self.limit_errors = {}
        if os.name != "nt":
            self.limit_errors = {k: "unsupported" for k in asked}
            self.process = subprocess.Popen(command, start_new_session=True, **kwargs)
            return self.process

        import ctypes
        from ctypes import wintypes

        class Limits(ctypes.Structure):
            _fields_ = [
                ("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                ("flags", wintypes.DWORD), ("min_working_set", ctypes.c_size_t),
                ("max_working_set", ctypes.c_size_t), ("max_processes", wintypes.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                ("scheduling", wintypes.DWORD),
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("basic", Limits), ("io", ctypes.c_uint64 * 6),
                ("memory", ctypes.c_size_t * 4),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes = (wintypes.HANDLE,wintypes.INT,ctypes.c_void_p,wintypes.DWORD)
        kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE,wintypes.HANDLE)
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.CreateJobObjectW(None,None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        try:
            if not kernel.SetInformationJobObject(handle,9,ctypes.byref(limits),ctypes.sizeof(limits)):
                raise ctypes.WinError(ctypes.get_last_error())
            self._apply_limits(kernel, handle, limits, asked)
            self.process = subprocess.Popen(command, **kwargs)
            if not kernel.AssignProcessToJobObject(handle, int(self.process._handle)):
                error = ctypes.WinError(ctypes.get_last_error())
                self.process.kill()
                self.process.wait()
                raise error
        except BaseException:
            kernel.CloseHandle(handle)
            raise
        self.job = (kernel,handle)
        return self.process

    def _apply_limits(self, kernel, handle, limits, asked):
        import ctypes
        from ctypes import wintypes

        flags, mem = 0x2000, {}
        if "process_memory_bytes" in asked:
            flags |= 0x100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
            limits.memory[0] = mem["process_memory_bytes"] = int(asked["process_memory_bytes"])
        if "job_memory_bytes" in asked:
            flags |= 0x200  # JOB_OBJECT_LIMIT_JOB_MEMORY
            limits.memory[1] = mem["job_memory_bytes"] = int(asked["job_memory_bytes"])
        if mem:
            limits.basic.flags = flags
            if kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                self.applied.update(mem)
            else:
                err = str(ctypes.WinError(ctypes.get_last_error()))
                self.limit_errors.update({k: err for k in mem})
        if "cpu_percent" in asked:
            class CpuRate(ctypes.Structure):
                _fields_ = [("flags", wintypes.DWORD), ("rate", wintypes.DWORD)]

            rate = int(asked["cpu_percent"] * 100)  # 1/100 of a percent of total CPU
            info = CpuRate(0x1 | 0x4, max(1, min(10000, rate)))  # ENABLE | HARD_CAP
            if kernel.SetInformationJobObject(handle, 15, ctypes.byref(info), ctypes.sizeof(info)):
                self.applied["cpu_percent"] = info.rate / 100
            else:
                self.limit_errors["cpu_percent"] = str(ctypes.WinError(ctypes.get_last_error()))

    def close(self):
        with self.lock:
            if self.job:
                kernel,handle = self.job
                self.job = None
                kernel.CloseHandle(handle)
            elif os.name != "nt" and self.process:
                try:
                    os.killpg(self.process.pid,signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self.process = None


class WorkspaceLock:
    """An OS-owned lock whose ownership ends when the process exits."""

    def __init__(self, path):
        self.path = path
        self.file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream = self.path.open('a+b')
        try:
            stream.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(),fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            stream.close()
            raise RuntimeError('Another AgentForge process owns ' + self.path.stem) from exc
        self.file = stream
        return self

    def __exit__(self, *_):
        self.file.close()
        self.file = None
