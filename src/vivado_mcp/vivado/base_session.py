"""会话抽象基类。

两种实现共享同一接口：
- ``SubprocessSession`` — 启动 ``vivado -mode tcl`` 无头子进程（CI / 批处理友好）
- ``GuiSession`` — Popen ``vivado -mode gui`` 或 attach 已有 GUI，通过 TCP 通信

工具层代码通过 BaseSession 接口操作会话，不感知具体实现。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import signal
import subprocess
import sys
import time
from abc import ABC, abstractmethod
from enum import Enum

from vivado_mcp.vivado import sim_process
from vivado_mcp.vivado.tcl_utils import TclResult

logger = logging.getLogger(__name__)

# 该变量"存在即生效"(值为 0 也一样):cmd 不再在当前目录找 .bat,
# Vivado 2019.1 的 launch_simulation 调 compile.bat 不带路径,于是必挂。
# Claude 客户端等父进程会注入它,MCP spawn 的 Vivado 原样继承。
_CURDIR_POLICY_VAR = "NoDefaultCurrentDirectoryInExePath"


def vivado_child_env() -> dict[str, str] | None:
    """返回 spawn Vivado 用的环境;无需改动时返回 None(= 继承父进程)。

    仅 Windows 上移除 ``NoDefaultCurrentDirectoryInExePath``(大小写不敏感匹配),
    其余变量原样保留,与从开始菜单启动 Vivado 的环境一致。
    """
    if sys.platform != "win32":
        return None
    target = _CURDIR_POLICY_VAR.upper()
    if not any(k.upper() == target for k in os.environ):
        return None
    env = {k: v for k, v in os.environ.items() if k.upper() != target}
    logger.info(
        "已从 Vivado 子进程环境移除 %s(该变量存在即阻止 cmd 在当前目录找 .bat,"
        "launch_simulation 会挂)",
        _CURDIR_POLICY_VAR,
    )
    return env


class SessionState(str, Enum):
    """会话状态枚举。"""
    STARTING = "starting"
    READY = "ready"
    BUSY = "busy"
    STOPPING = "stopping"
    STOPPED = "stopped"
    ERROR = "error"
    DEAD = "dead"  # D4: socket 断开 / 进程崩溃 / 用户关闭 GUI


class SessionBusyError(RuntimeError):
    """上一条命令还没返回,本次命令没有发送。会话仍然有效,稍后可以重试。"""


# 仿真打印($display)不进 Tcl 返回值,只进 -log 文件。命令位置出现这些命令时附日志增量。
# 后面必须跟空白、命令结束符或串尾,所以 run_tcl / launch_runs / get_runs 都不匹配。
_SIM_COMMAND_RE = re.compile(
    r"(?:^|[;\[{])\s*(?:run|launch_simulation|relaunch_sim)(?=[\s;\]}]|$)", re.M
)


def is_sim_command(tcl_command: str) -> bool:
    return bool(_SIM_COMMAND_RE.search(tcl_command))


def sim_hint(tcl_command: str) -> str:
    """仿真命令一直不返回时,告诉调用方怎么查。其他命令返回空串。"""
    if not is_sim_command(tcl_command):
        return ""
    return (
        '\n仿真可能卡住了,也可能还在跑。用 get_run_progress(run_name="sim_1") 查看,'
        "Vivado 正忙时也能用。"
    )


def closing_message(session_id: str) -> str:
    return (
        f"会话 '{session_id}' 正在关闭，命令没有发送。"
        "请稍后用 list_sessions 确认；一直没关掉时再调用一次 stop_session。"
    )


def _descendants(pid: int) -> list[int]:
    """Unix 上 pid 的全部子孙进程。pid 不是本进程启动的,或者查不到时,返回空列表。"""
    try:
        with subprocess.Popen(
            ["ps", "-A", "-o", "pid=,ppid="], stdout=subprocess.PIPE, text=True
        ) as ps:
            try:
                listing = ps.communicate(timeout=2)[0]
            except subprocess.TimeoutExpired:
                ps.kill()
                raise
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("查不到 Vivado 的子进程,只结束启动脚本: %s", exc)
        return []
    children: dict[int, list[int]] = {}
    for line in listing.splitlines():
        child, parent = map(int, line.split())
        children.setdefault(parent, []).append(child)
    # 进程号可能已经被别的程序重新使用,不能结束不是自己启动的进程
    if pid not in children.get(os.getpid(), []):
        return []
    found, todo = [], [pid]
    while todo:
        for child in children.get(todo.pop(), []):
            found.append(child)
            todo.append(child)
    return found


async def kill_process_tree(
    proc: asyncio.subprocess.Process,
    pid: int,
    timeout: float,
    left: dict[int, float] | None = None,
) -> None:
    """强制结束 MCP 启动的 Vivado,并等它退出。

    Windows 上 ``proc`` 是 vivado.bat 的 cmd 外壳,只结束它会留下 vivado.exe,
    所以结束整个进程树。Unix 上 ``proc`` 可能是没有 exec 的包装脚本,
    所以连它的子孙进程一起结束。不用单独的进程组:有些客户端靠结束整组进程来收尾,
    那样会漏掉 Vivado。

    ``left`` 记着没能结束的进程(只有 Windows 用),再次调用时传同一个,见 ``end_tree``。

    Raises:
        asyncio.TimeoutError: 超过 ``timeout`` 秒仍未退出。
        OSError: 结束不了,例如没有权限。
    """
    if sys.platform == "win32":
        # 放到线程里:服务端退出时要同时结束多个 Vivado,不能一个等一个
        try:
            await asyncio.to_thread(
                sim_process.end_tree, pid, timeout, {} if left is None else left
            )
        except TimeoutError as exc:  # Python 3.10 里和 asyncio 的不是同一个
            raise asyncio.TimeoutError(str(exc)) from exc
    else:
        children = await asyncio.to_thread(_descendants, proc.pid)
        proc.kill()
        for child in children:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(child, signal.SIGKILL)
    try:
        await asyncio.wait_for(proc.wait(), timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise asyncio.TimeoutError(f"进程 {pid} 在 {timeout:g} 秒内没有退出") from exc


async def spawn_process(*args, **kwargs) -> asyncio.subprocess.Process:
    """启动进程。正在创建时被取消,也等它创建完,连子进程一起结束后再抛出。

    asyncio 自己只会结束 vivado.bat 的外壳,刚启动的 Vivado 会一直留在后台。
    """
    creating = asyncio.ensure_future(asyncio.create_subprocess_exec(*args, **kwargs))

    async def end() -> None:
        try:
            proc = await creating
            await kill_process_tree(proc, proc.pid, timeout=10.0)
        except (OSError, asyncio.TimeoutError) as exc:
            logger.warning("取消启动时清理 Vivado 进程失败: %s", exc)

    try:
        return await asyncio.shield(creating)
    except asyncio.CancelledError:
        ending = asyncio.ensure_future(end())
        while not ending.done():
            # 清理途中可能又被取消,也要等它做完
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({ending})
        raise


class BaseSession(ABC):
    """Vivado 会话抽象基类。

    子类必须实现 ``start``、``execute``、``stop``、``is_alive``。
    """

    # 服务端正在退出:客户端通常只等约 2 秒就强制结束服务端,有命令在跑时不再等 Vivado
    # 自己退出,否则它会一直留在后台。用户调用 stop_session 时保持 False。
    exiting: bool = False

    def __init__(self, vivado_path: str, session_id: str = "default"):
        self.vivado_path = vivado_path
        self.session_id = session_id
        self._state: SessionState = SessionState.STOPPED
        self._start_time: float | None = None
        # 强制关闭时没能结束的进程,再次关闭时接着结束。见 kill_process_tree
        self._left: dict[int, float] = {}

    @property
    def state(self) -> SessionState:
        return self._state

    @property
    def uptime_seconds(self) -> float:
        if self._start_time is None:
            return 0.0
        return time.time() - self._start_time

    @property
    @abstractmethod
    def is_alive(self) -> bool:
        """会话是否仍可响应命令。"""

    @property
    @abstractmethod
    def mode(self) -> str:
        """会话类型标识：``"tcl"`` / ``"gui"`` / ``"attach"``。"""

    @abstractmethod
    async def start(self, timeout: float = 120.0) -> str:
        """启动或连接 Vivado，返回启动信息。"""

    @abstractmethod
    async def execute(
        self,
        tcl_command: str,
        timeout: float = 120.0,
    ) -> TclResult:
        """执行一条 Tcl 命令并返回结果。"""

    @abstractmethod
    async def stop(self, timeout: float = 10.0) -> None:
        """关闭会话。"""

    def status_dict(self) -> dict:
        """返回会话状态信息字典。"""
        d = {
            "session_id": self.session_id,
            "mode": self.mode,
            "state": self._state.value,
            "vivado_path": self.vivado_path,
            "is_alive": self.is_alive,
            "uptime_seconds": round(self.uptime_seconds, 1),
        }
        # 可选字段:GUI session 暴露端口和 external attach 标志,让 list_sessions
        # / 调试时一眼看出命令会落到哪个 Vivado 实例
        port = getattr(self, "connected_port", None)
        if port is not None:
            d["port"] = port
        if getattr(self, "attached_external", False):
            d["attached_external"] = True
        return d
