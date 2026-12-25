"""SubprocessSession：Vivado ``-mode tcl`` 子进程管理与哨兵通信协议。

subprocess 实现（两种会话模式之一）。负责：
- 启动/停止 Vivado TCL 子进程
- 通过 catch + sentinel 模式可靠地收发命令
- asyncio.Lock 串行化并发请求
- 超时控制与异常处理

另一种实现见 ``gui_session.py`` (GUI + TCP)。公共接口定义在 ``base_session.py``。
"""

import asyncio
import collections
import logging
import re
import time
from collections.abc import Iterable

from vivado_mcp.config import spawn_error_message, vivado_not_found_message
from vivado_mcp.vivado.base_session import (
    BaseSession,
    SessionBusyError,
    SessionState,
    closing_message,
    kill_process_tree,
    sim_hint,
    vivado_child_env,
)
from vivado_mcp.vivado.tcl_utils import (
    TclResult,
    clean_output,
    decode_vivado_output,
    generate_sentinel,
    make_sentinel_pattern,
    require_command,
    stderr_marker,
    wrap_command,
)

logger = logging.getLogger(__name__)

# stderr 缓冲区保留的最近行数（避免内存无限增长）
_STDERR_RING_SIZE = 200
# 出错时等 stderr 标记的上限。它和 stdout 是两条管道,可能晚到一点。
_STDERR_WAIT = 1.0
_STDERR_MARKER_RE = re.compile(r"<<<(VMCP_[0-9a-f]+)_STDERR>>>")
# 启动失败或进程退出时,报错里附的输出上限。
_DIAG_LINES = 30
_DIAG_CHARS = 4000
_EXIT_WAIT_TIMEOUT = 2.0  # 管道断开后等进程退出、拿退出码的上限

# 管道单行上限。asyncio 默认 64KB,而 Tcl 列表整个打在一行,get_cells 之类很容易超过。
# 超限时 readline 抛异常,剩下的输出留在管道里混进下一条命令;stderr 的读取任务也会
# 退出,管道写满后 Vivado 卡住。结果本来就要完整收进内存,所以放宽到实际不会触及。
_PIPE_LINE_LIMIT = 1 << 30


def _tail(lines: Iterable[str]) -> str:
    """最后若干行,限制总长度:一行也可能有几十万字符。"""
    return "\n".join(list(lines)[-_DIAG_LINES:])[-_DIAG_CHARS:]


class SubprocessSession(BaseSession):
    """Vivado TCL 交互式子进程会话（`-mode tcl` 无头批处理）。

    通过 asyncio subprocess 管理一个 `vivado -mode tcl` 进程，
    使用 catch + UUID sentinel 协议实现可靠的命令执行与输出采集。
    """

    def __init__(self, vivado_path: str, session_id: str = "default"):
        super().__init__(vivado_path=vivado_path, session_id=session_id)
        self._process: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._closing = False
        self._last_command = ""
        # 调用方超时后仍由该任务继续读取到本命令的 UUID sentinel。
        # 在任务完成前禁止发送下一条命令，避免迟到输出污染后续响应。
        self._inflight_task: asyncio.Task[TclResult] | None = None
        # B5 修复：持续采集 stderr，失败时附加到 output（否则 Vivado 错误消息全丢）
        self._stderr_buffer: collections.deque[str] = collections.deque(
            maxlen=_STDERR_RING_SIZE
        )
        self._stderr_task: asyncio.Task | None = None
        # 最近一条执行完的命令:(sentinel, 它自己的 stderr)
        self._stderr_batch: tuple[str, list[str]] = ("", [])
        self._stderr_arrived = asyncio.Event()

    @property
    def exit_code(self) -> int | None:
        """外层进程的退出码。尚未退出时为 None。"""
        return self._process.returncode if self._process is not None else None

    @property
    def mode(self) -> str:
        return "tcl"

    @property
    def is_alive(self) -> bool:
        return (
            self._process is not None
            and self._process.returncode is None
        )

    async def start(self, timeout: float = 60.0) -> str:
        """启动 Vivado TCL 子进程。

        Args:
            timeout: 等待 Vivado 启动完成的超时秒数。

        Returns:
            Vivado 启动横幅（版本信息等）。

        Raises:
            RuntimeError: 进程启动失败或超时。
        """
        if self.is_alive:
            return f"会话 '{self.session_id}' 已在运行中。"

        if not self.vivado_path:
            self._state = SessionState.ERROR
            raise RuntimeError(vivado_not_found_message())

        self._closing = False
        self._state = SessionState.STARTING
        logger.info("启动 Vivado 会话 '%s': %s", self.session_id, self.vivado_path)

        try:
            self._process = await asyncio.create_subprocess_exec(
                self.vivado_path,
                "-mode", "tcl",
                "-nojournal", "-nolog",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=vivado_child_env(),
                limit=_PIPE_LINE_LIMIT,
            )
        except (OSError, FileNotFoundError) as e:
            self._state = SessionState.ERROR
            raise RuntimeError(spawn_error_message(self.vivado_path, e)) from e

        # 等待 Vivado 启动完成（读取初始横幅）
        banner = await self._read_startup_banner(timeout)
        self._state = SessionState.READY
        self._start_time = time.time()

        # B5 修复：启动 stderr 持续读取任务
        self._stderr_task = asyncio.create_task(self._drain_stderr())

        logger.info("Vivado 会话 '%s' 启动成功", self.session_id)
        return banner

    async def _drain_stderr(self) -> None:
        """后台任务：持续读取 Vivado stderr，存入环形缓冲区。

        Vivado 的错误消息（含 ERROR:/CRITICAL WARNING:）部分走 stderr，
        若不持续读取则 pipe 可能阻塞，且错误信息丢失。
        """
        assert self._process and self._process.stderr
        try:
            while True:
                raw = await self._process.stderr.readline()
                if not raw:
                    break
                line = decode_vivado_output(raw).rstrip("\r\n")
                marker = _STDERR_MARKER_RE.search(line)
                if marker:
                    # 命令可能没写换行,标记前面还有它的内容
                    line = line[: marker.start()]
                if line:
                    self._stderr_buffer.append(line)
                if marker:
                    self._stderr_batch = (marker.group(1), list(self._stderr_buffer))
                    self._stderr_buffer.clear()
                    self._stderr_arrived.set()
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.debug("[%s] stderr drain exception: %s", self.session_id, e)

    async def _stderr_of(self, sentinel: str) -> str:
        """这条命令自己写的 stderr。标记没到就等一下,等不到时返回目前收到的。"""
        deadline = time.monotonic() + _STDERR_WAIT
        while self._stderr_batch[0] != sentinel:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or self._stderr_task is None or self._stderr_task.done():
                return _tail(self._stderr_buffer)
            self._stderr_arrived.clear()
            try:
                await asyncio.wait_for(self._stderr_arrived.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                pass
        return _tail(self._stderr_batch[1])

    async def _exit_details(self, output: Iterable[str]) -> str:
        """进程退出时的说明:退出码,加上 stdout 和 stderr 的末尾。

        授权、环境这类错误 Vivado 多半写在 stdout,只看 stderr 会漏掉原因。
        """
        assert self._process is not None
        try:
            await asyncio.wait_for(self._process.wait(), timeout=_EXIT_WAIT_TIMEOUT)
        except asyncio.TimeoutError:
            pass
        code = self.exit_code
        text = f"退出码 {'未知' if code is None else code}。"
        stdout_tail = clean_output(_tail(output))
        stderr_tail = _tail(self._stderr_buffer)
        if stdout_tail:
            text += f"\n--- 最后的输出 ---\n{stdout_tail}"
        if stderr_tail:
            text += f"\n--- stderr ---\n{stderr_tail}"
        if not stdout_tail and not stderr_tail:
            text += "Vivado 没有留下任何输出。"
        return text

    async def _read_startup_banner(self, timeout: float) -> str:
        """读取 Vivado 启动时的初始输出（横幅）。

        发送一个无害命令 + sentinel 来检测 Vivado 何时就绪。
        """
        sentinel = generate_sentinel()
        pattern = make_sentinel_pattern(sentinel)

        # 发送探测命令
        probe = wrap_command('puts "VMCP_READY"', sentinel)
        assert self._process and self._process.stdin and self._process.stdout
        self._process.stdin.write(probe.encode("utf-8"))
        try:
            await self._process.stdin.drain()
        except ConnectionError:
            pass  # 进程已经退出,下面读到 EOF 时会说明原因

        lines: list[str] = []
        try:
            deadline = asyncio.get_event_loop().time() + timeout
            while True:
                remaining = deadline - asyncio.get_event_loop().time()
                if remaining <= 0:
                    raise asyncio.TimeoutError()

                raw = await asyncio.wait_for(
                    self._process.stdout.readline(),
                    timeout=remaining,
                )
                if not raw:
                    # EOF — 进程意外退出
                    if self._process.stderr:
                        try:
                            stderr_out = decode_vivado_output(
                                await asyncio.wait_for(
                                    self._process.stderr.read(), timeout=2.0
                                )
                            )
                            self._stderr_buffer.extend(stderr_out.splitlines())
                        except asyncio.TimeoutError:
                            pass
                    raise RuntimeError(
                        f"Vivado 启动后就退出了,{await self._exit_details(lines)}"
                    )

                line = decode_vivado_output(raw).rstrip("\r\n")
                m = pattern.search(line)
                if m:
                    # 找到 sentinel，启动完成
                    break
                lines.append(line)

        except asyncio.TimeoutError:
            self._state = SessionState.ERROR
            tail = clean_output(_tail(lines))
            raise RuntimeError(
                f"Vivado 启动超时（{timeout}s）。"
                "请检查 Vivado 路径是否正确，或尝试增大超时值。"
                + (f"\n--- 最后的输出 ---\n{tail}" if tail else "Vivado 还没有任何输出。")
            )

        return clean_output("\n".join(lines))

    async def execute(
        self,
        tcl_command: str,
        timeout: float = 120.0,
    ) -> TclResult:
        """执行一条 Tcl 命令并返回结果。

        通过 asyncio.Lock 确保同一时刻只有一条命令在执行。

        Args:
            tcl_command: Tcl 命令文本（可多行）。
            timeout: 命令执行超时秒数。

        Returns:
            TclResult 包含输出文本、返回码和错误标志。

        Raises:
            ValueError: 命令是空的。
            RuntimeError: 会话未启动或已停止。
            SessionBusyError: 上一条超时的命令还没返回,本次命令未发送。
            asyncio.TimeoutError: 命令执行超时。
        """
        require_command(tcl_command)
        if self._closing:
            raise RuntimeError(closing_message(self.session_id))
        if not self.is_alive:
            raise RuntimeError(
                f"会话 '{self.session_id}' 未运行。请先调用 start_session。"
            )

        async with self._lock:
            if self._closing:
                raise RuntimeError(closing_message(self.session_id))
            if self._inflight_task is not None and not self._inflight_task.done():
                raise SessionBusyError(
                    f"会话 '{self.session_id}' 的上一条命令仍在执行。"
                    "请稍后重试；不会向同一 Vivado 会话并发发送新命令。"
                    + sim_hint(self._last_command)
                )

            self._last_command = tcl_command
            self._state = SessionState.BUSY
            task = asyncio.create_task(self._execute_impl(tcl_command))
            self._inflight_task = task
            task.add_done_callback(self._on_inflight_done)
            try:
                result = await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
                self._state = SessionState.READY
                return result
            except asyncio.TimeoutError:
                # shield 保证底层 reader 继续持有本命令的响应，直到读到专属 sentinel。
                self._state = SessionState.BUSY
                raise asyncio.TimeoutError(
                    f"命令执行超时（{timeout}s），Vivado 可能仍在执行。\n"
                    f"会话: {self.session_id}\n"
                    f"命令: {tcl_command[:200]}{sim_hint(tcl_command)}"
                ) from None
            except Exception:
                # 检查进程是否还活着
                if self.is_alive:
                    self._state = SessionState.READY
                else:
                    self._state = SessionState.ERROR
                raise

    def _on_inflight_done(self, task: asyncio.Task[TclResult]) -> None:
        """收尾迟到响应；回调会取走后台异常，避免未检索异常告警。"""
        try:
            exc = task.exception()
            if exc is not None:
                logger.debug("[%s] 在途命令结束时异常: %s", self.session_id, exc)
        except asyncio.CancelledError:
            pass

        if self._inflight_task is task:
            self._inflight_task = None
            if self._state == SessionState.BUSY:
                self._state = SessionState.READY if self.is_alive else SessionState.ERROR

    async def _execute_impl(
        self,
        tcl_command: str,
    ) -> TclResult:
        """内部执行实现（不加锁）。"""
        assert self._process and self._process.stdin and self._process.stdout

        sentinel = generate_sentinel()
        pattern = make_sentinel_pattern(sentinel)
        wrapped = wrap_command(tcl_command, sentinel)

        # 发送命令
        logger.debug(
            "[%s] 发送命令: %s", self.session_id, tcl_command[:200]
        )
        self._process.stdin.write(wrapped.encode("utf-8"))
        await self._process.stdin.drain()

        # 收集输出直到匹配 sentinel
        output_lines: list[str] = []
        return_code = -1

        while True:
            raw = await self._process.stdout.readline()
            if not raw:
                raise RuntimeError(
                    f"Vivado 进程意外终止（会话 '{self.session_id}'），"
                    f"{await self._exit_details(output_lines)}"
                )

            line = decode_vivado_output(raw).rstrip("\r\n")

            m = pattern.search(line)
            if m:
                return_code = int(m.group(1))
                break

            # stderr 被并进 stdout 时会在这里看到标记
            if stderr_marker(sentinel) in line:
                continue

            # 过滤掉 sentinel 相关的内部变量设置行
            if not line.startswith("VMCP_ERR:"):
                output_lines.append(line)
            else:
                # 错误信息行，去掉前缀后保留
                output_lines.append(line[len("VMCP_ERR: "):])

        output = clean_output("\n".join(output_lines))
        is_error = return_code != 0

        # B5 修复：出错时附加 stderr 最近几行，帮助 AI 看到完整错误原因
        if is_error:
            stderr_tail = await self._stderr_of(sentinel)
            if stderr_tail and stderr_tail not in output:
                output = f"{output}\n--- stderr ---\n{stderr_tail}".lstrip("\n")

        logger.debug(
            "[%s] 结果: rc=%d, output=%d chars",
            self.session_id, return_code, len(output),
        )

        return TclResult(
            output=output,
            return_code=return_code,
            is_error=is_error,
        )

    async def stop(self, timeout: float = 10.0) -> None:
        """优雅地关闭 Vivado 会话。

        先发送 exit 命令，超时后 kill。
        """
        # 服务端退出时可能和用户的 stop_session 同时进行,先完成的会把 _process 清掉
        process = self._process
        if not process:
            return

        busy = self._inflight_task is not None and not self._inflight_task.done()
        # 启动途中被取消时 Vivado 还不会处理 exit，不必等它自己退
        starting = self._state is SessionState.STARTING
        grace = 0 if starting or (busy and self.exiting) else timeout

        # 在第一次 await 前关闭命令入口。execute 在锁内再次检查该标志，
        # 因而即使它已通过外层存活检查，也不能在 stop 开始后发送命令。
        self._closing = True
        self._state = SessionState.STOPPING
        logger.info("正在关闭 Vivado 会话 '%s'...", self.session_id)

        # 取消 stderr drain 任务
        if self._stderr_task and not self._stderr_task.done():
            self._stderr_task.cancel()
            try:
                await self._stderr_task
            except (asyncio.CancelledError, Exception):
                pass
            self._stderr_task = None

        inflight = self._inflight_task
        if inflight is None or inflight.done():
            # 无在途 reader 时与 execute 共用同一把锁，完整保护 exit 的发送。
            async with self._lock:
                if process.returncode is None and process.stdin:
                    try:
                        process.stdin.write(b"exit\n")
                        await process.stdin.drain()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass  # 进程可能已退出

        # 等待进程退出
        if process.returncode is None:
            try:
                await asyncio.wait_for(process.wait(), timeout=grace)
            except asyncio.TimeoutError:
                logger.warning(
                    "Vivado 会话 '%s' 未在 %ss 内退出，强制终止。",
                    self.session_id, grace,
                )
                try:
                    await kill_process_tree(process, process.pid, timeout)
                except asyncio.TimeoutError:
                    logger.warning(
                        "Vivado 进程 PID=%s 未在 %ss 内退出，可能仍在后台",
                        process.pid, timeout,
                    )

        self._state = SessionState.STOPPED
        self._process = None
        inflight = self._inflight_task
        if inflight is not None:
            if not inflight.done():
                inflight.cancel()
            try:
                await inflight
            except (asyncio.CancelledError, Exception):
                pass
            if self._inflight_task is inflight:
                self._inflight_task = None
        self._closing = False
        logger.info("Vivado 会话 '%s' 已关闭。", self.session_id)


# 向后兼容别名：0.1.x 代码可能还在引用 VivadoSession
VivadoSession = SubprocessSession
