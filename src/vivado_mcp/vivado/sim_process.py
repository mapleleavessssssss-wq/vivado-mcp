"""查找和结束 XSim 的仿真内核进程。

仿真卡住时 Vivado 自己也停在 ``run`` 命令里,不再回应 Tcl,只能从系统的进程列表里看。
每个仿真对应一个 xsimk 进程,程序就在仿真目录里:``<仿真目录>/xsim.dir/<快照名>/xsimk.exe``。
启动它的可能是 Vivado(vivado.exe),也可能是命令行的 xsim。只结束 xsimk 时,Vivado 不会退出。

只能看到和结束当前用户自己的进程。
"""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import sys
import time
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

SUPPORTED = sys.platform in ("win32", "linux")
_KERNEL = "xsimk.exe" if sys.platform == "win32" else "xsimk"
_EXIT_TIMEOUT = 5.0


@dataclass(frozen=True)
class SimProcess:
    """一个仿真内核。cpu 是累计占用的 CPU 秒数,started 是启动时刻(Unix 时间)。"""

    pid: int
    exe: str
    started: float
    cpu: float
    parent: str = ""

    @property
    def snapshot(self) -> str:
        return Path(self.exe).parent.name

    @property
    def directory(self) -> Path:
        return Path(self.exe).parents[2]

    @property
    def id(self) -> str:
        """带上启动时刻和路径的校验值:进程号会被系统重复使用,只认号码可能结束错程序。"""
        # surrogatepass:路径里可能有不是 UTF-8 的字节
        text = f"{self.pid}|{self.started:.2f}|{self.exe}".encode("utf-8", "surrogatepass")
        check = zlib.crc32(text)
        return f"{self.pid}-{check:08x}"


def list_sims() -> list[SimProcess]:
    """当前用户正在运行的全部仿真内核,先启动的在前。

    Raises:
        OSError: 读不了系统的进程列表。
    """
    if not SUPPORTED:
        return []
    found = _list_windows() if sys.platform == "win32" else _list_linux()
    return sorted((p for p in found if len(Path(p.exe).parents) > 2), key=lambda p: p.started)


def end_sim(sim_id: str) -> SimProcess | None:
    """结束编号对应的那一个仿真内核,返回它的信息。已经不在运行时返回 ``None``。

    Raises:
        OSError: 没有权限,或者结束后没有退出。
    """
    target = next((p for p in list_sims() if p.id == sim_id), None)
    if target is None:
        return None
    if sys.platform == "win32":
        return target if _end_windows(target) else None
    try:
        os.kill(target.pid, signal.SIGKILL)
    except ProcessLookupError:
        return None
    deadline = time.monotonic() + _EXIT_TIMEOUT
    while any(p.id == sim_id for p in list_sims()):
        if time.monotonic() > deadline:
            raise OSError("已经发出结束信号,但进程没有退出")
        time.sleep(0.1)
    return target


# --------------------------------------------------------------------------- #
#  Linux
# --------------------------------------------------------------------------- #

_PROC = Path("/proc")


def _list_linux() -> Iterator[SimProcess]:
    ticks = os.sysconf("SC_CLK_TCK")
    boot = next(
        int(line.split()[1])
        for line in (_PROC / "stat").read_text().splitlines() if line.startswith("btime ")
    )
    user = os.geteuid()
    for entry in _PROC.iterdir():
        if not entry.name.isdigit():
            continue
        # 进程可能刚好退出,别的用户的进程读不了
        with contextlib.suppress(OSError, ValueError, IndexError):
            if (entry / "comm").read_text().strip() != _KERNEL:
                continue
            if entry.stat().st_uid != user:  # root 能读到所有人的进程
                continue
            # 程序名里可能有空格和括号,从最后一个右括号往后取;state 是第 0 项
            fields = (entry / "stat").read_text().rpartition(")")[2].split()
            if fields[0] in "ZX":  # 已经结束,只是父进程还没有回收
                continue
            parent = ""
            with contextlib.suppress(OSError):
                parent = (_PROC / fields[1] / "comm").read_text().strip()
            yield SimProcess(
                pid=int(entry.name),
                exe=os.readlink(entry / "exe").removesuffix(" (deleted)"),
                started=boot + int(fields[19]) / ticks,
                cpu=(int(fields[11]) + int(fields[12])) / ticks,
                parent=parent,
            )


# --------------------------------------------------------------------------- #
#  Windows
# --------------------------------------------------------------------------- #

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _TH32CS_SNAPPROCESS = 0x2
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _PROCESS_TERMINATE = 0x1
    _SYNCHRONIZE = 0x100000
    _INVALID_HANDLE = ctypes.c_void_p(-1).value
    # FILETIME 从 1601 年起算,单位 100 纳秒
    _EPOCH = 11644473600

    class _ProcessEntry(ctypes.Structure):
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

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
    _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    ]
    _k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    _k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]

    @contextlib.contextmanager
    def _open(pid: int, access: int) -> Iterator[int]:
        handle = _k32.OpenProcess(access, False, pid)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield handle
        finally:
            _k32.CloseHandle(handle)

    def _seconds(value: wintypes.FILETIME) -> float:
        return ((value.dwHighDateTime << 32) | value.dwLowDateTime) / 1e7

    def _describe(handle: int, pid: int, parent: str = "") -> SimProcess:
        size = wintypes.DWORD(32768)
        path = ctypes.create_unicode_buffer(size.value)
        times = [wintypes.FILETIME() for _ in range(4)]
        if not (
            _k32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size))
            and _k32.GetProcessTimes(handle, *map(ctypes.byref, times))
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        created, _exited, kernel, user = map(_seconds, times)
        return SimProcess(pid, path.value, created - _EPOCH, kernel + user, parent)

    def _list_windows() -> Iterator[SimProcess]:
        snapshot = _k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if snapshot == _INVALID_HANDLE:
            raise ctypes.WinError(ctypes.get_last_error())
        names: dict[int, tuple[str, int]] = {}
        try:
            entry = _ProcessEntry(dwSize=ctypes.sizeof(_ProcessEntry))
            more = _k32.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                names[entry.th32ProcessID] = (entry.szExeFile, entry.th32ParentProcessID)
                more = _k32.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            _k32.CloseHandle(snapshot)
        for pid, (name, ppid) in names.items():
            if name.lower() != _KERNEL:
                continue
            try:
                with _open(pid, _PROCESS_QUERY_LIMITED_INFORMATION) as handle:
                    yield _describe(handle, pid, names.get(ppid, ("",))[0])
            except OSError as exc:  # 刚好退出,或者是别的用户的
                logger.info("读不了仿真进程 %d: %s", pid, exc)

    def _end_windows(target: SimProcess) -> bool:
        access = _PROCESS_QUERY_LIMITED_INFORMATION | _PROCESS_TERMINATE | _SYNCHRONIZE
        with _open(target.pid, access) as handle:
            # 拿到句柄后号码不会再换人,这时核对才可靠
            if _describe(handle, target.pid).id != target.id:
                return False
            if not _k32.TerminateProcess(handle, 1):
                raise ctypes.WinError(ctypes.get_last_error())
            if _k32.WaitForSingleObject(handle, int(_EXIT_TIMEOUT * 1000)):
                raise OSError("已经要求结束,但进程没有退出")
        return True
