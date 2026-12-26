"""服务端退出、取消 stop_session 时,自己启动的 Vivado 要关掉,别人的不能动。"""

import asyncio
import functools
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.test_gui_session_robustness import FakeProc, FakeVivado, _resp
from tests.test_probe_then_attach import _serve_length_prefix, record_kills
from vivado_mcp.vivado import base_session, sim_process
from vivado_mcp.vivado.base_session import SessionState, kill_process_tree
from vivado_mcp.vivado.gui_session import GuiSession
from vivado_mcp.vivado.session import SubprocessSession
from vivado_mcp.vivado.session_manager import SessionManager

ROOT = Path(__file__).resolve().parents[1]
TCLSH = shutil.which("tclsh")
needs_tclsh = pytest.mark.skipif(TCLSH is None, reason="tclsh 不在 PATH")
# 假 Vivado 打开一个端口,端口连不上了就说明进程已经结束。Windows 上不能用 os.kill(pid, 0) 检查
LISTEN = "lindex [fconfigure [socket -server list -myaddr 127.0.0.1 0] -sockname] 2"


def _listening(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.3).close()
        return True
    except OSError:
        return False


def _gone(port: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while _listening(port):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


async def _busy_tcl_session(manager: SessionManager, name: str) -> int:
    """启动一个会话并让它一直忙,返回假 Vivado 监听的端口。"""
    session, _ = await manager.start_session(name, mode="tcl", timeout=20.0)
    port = int((await session.execute(LISTEN, timeout=10.0)).output)
    with pytest.raises((asyncio.TimeoutError, TimeoutError)):
        await session.execute("after 60000", timeout=0.2)
    return port


@needs_tclsh
async def test_close_all_ends_busy_sessions_quickly():
    """客户端约 2 秒后就会强制结束服务端。以前每个忙的会话要等 10 秒,而且一个等一个。"""
    manager = SessionManager(TCLSH)
    ports = [await _busy_tcl_session(manager, name) for name in ("a", "b", "c")]
    started = time.monotonic()
    await manager.close_all()
    assert time.monotonic() - started < 4.0
    assert all(_gone(port) for port in ports)


async def test_close_all_stops_sessions_at_the_same_time(monkeypatch):
    class Slow:
        is_alive = True

        async def stop(self):
            await asyncio.sleep(0.5)

    manager = SessionManager("/x")
    manager._sessions = {name: Slow() for name in "abcdef"}
    started = time.monotonic()
    await manager.close_all()
    assert time.monotonic() - started < 1.5
    assert not manager._sessions


@pytest.fixture
def busy_gui(monkeypatch, tmp_path):
    """返回 (假 Vivado, 端口, Windows 上被结束的进程号)。命令 HANG 一直不返回。"""
    monkeypatch.setenv("VIVADO_MCP_LOG_DIR", str(tmp_path / "logs"))
    kills = record_kills(monkeypatch)
    fake = FakeVivado()
    port, stop, _ = _serve_length_prefix(fake)

    def on_command(text):
        if text == "HANG":
            stop.wait(30)
            return None
        return _resp(text)

    fake.on_command = on_command
    yield fake, port, kills
    stop.set()


async def _hang(session) -> None:
    with pytest.raises((asyncio.TimeoutError, TimeoutError)):
        await session.execute("HANG", timeout=0.2)


@pytest.mark.parametrize("mode", ["attach", "gui"])
async def test_close_all_never_ends_a_vivado_it_did_not_start(busy_gui, mode):
    """attach 的,以及 gui 方式接管的,都是用户自己的 Vivado,忙不忙都只断开连接。"""
    fake, port, kills = busy_gui
    for busy in (True, False):
        manager = SessionManager("/fake/vivado")
        session, _ = await manager.start_session("a", mode=mode, port=port, timeout=20)
        if busy:
            await _hang(session)
        await manager.close_all()
        assert not fake.exit_received
        assert not kills
        assert _listening(port)


@pytest.mark.parametrize("exiting", [True, False])
async def test_only_server_exit_skips_the_grace_period(busy_gui, monkeypatch, exiting):
    """用户主动 stop_session 时仍先等 Vivado 自己退出,不直接强杀。"""
    _, port, _ = busy_gui
    proc = FakeProc(hang=True)
    waited = []
    real_wait_for = asyncio.wait_for

    async def wait_for(awaitable, timeout):
        if getattr(awaitable, "__qualname__", "") == "FakeProc.wait" and proc.hang:
            waited.append(timeout)
            proc.hang = False  # 之后的强杀立即成功
            awaitable.close()
            raise asyncio.TimeoutError
        return await real_wait_for(awaitable, timeout)

    async def spawn(*_args, **_kwargs):
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(GuiSession, "_alloc_free_port", staticmethod(lambda: port))
    manager = SessionManager("/fake/vivado")
    session, _ = await manager.start_session("a", mode="gui", port=0, timeout=20)
    await _hang(session)
    monkeypatch.setattr(asyncio, "wait_for", wait_for)
    await (manager.close_all() if exiting else manager.stop_session("a"))
    assert waited[0] == (0 if exiting else 5.0)


@needs_tclsh
async def test_cancelled_stop_still_closes_the_session():
    """以前取消后停在中途:命令提示去 start_session,start_session 又说已在运行。"""
    manager = SessionManager(TCLSH)
    port = await _busy_tcl_session(manager, "s")
    session = manager.get("s")
    real_stop = session.stop
    session.stop = lambda: real_stop(timeout=1.0)
    task = asyncio.create_task(manager.stop_session("s"))
    await asyncio.sleep(0.3)
    with pytest.raises(RuntimeError, match="stop_session"):
        await session.execute("puts hi")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # 同名启动会等后台的关闭做完,得到的是新会话
    fresh, _ = await manager.start_session("s", mode="tcl", timeout=20.0)
    assert fresh is not session
    assert _gone(port)
    assert (await fresh.execute("puts hi", timeout=10.0)).output == "hi"
    await manager.close_all()


class _Server:
    """真实的 stdio 服务端。"""

    def __init__(self, tmp_path):
        self.stderr = open(tmp_path / "stderr.txt", "w")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "vivado_mcp"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.stderr,
            cwd=tmp_path, text=True, encoding="utf-8",
            env={
                **os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1",
                "VIVADO_PATH": TCLSH,
            },
        )
        self._id = 0
        self.request("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        })
        self.send({"method": "notifications/initialized"})

    def send(self, message: dict) -> None:
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict) -> dict:
        self._id += 1
        self.send({"id": self._id, "method": method, "params": params})
        while True:
            line = self.proc.stdout.readline()
            assert line, "服务端提前退出"
            message = json.loads(line)
            if message.get("id") == self._id:
                return message["result"]

    def tool(self, name: str, **arguments) -> str:
        result = self.request("tools/call", {"name": name, "arguments": arguments})
        return result["content"][0]["text"]

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(10)
        for stream in (self.proc.stdin, self.proc.stdout, self.stderr):
            try:
                stream.close()
            except OSError:
                pass


@needs_tclsh
@pytest.mark.parametrize("busy", ["idle", "timed_out", "running"])
@pytest.mark.parametrize("how", ["stdin", "sigterm"])
def test_server_exit_leaves_no_vivado_behind(tmp_path, how, busy):
    if how == "sigterm" and sys.platform == "win32":
        pytest.skip("Windows 没有可以处理的 SIGTERM")
    server = _Server(tmp_path)
    try:
        assert "已就绪" in server.tool("start_session", mode="tcl", timeout=20)
        port = int(server.tool("run_tcl", command=LISTEN))
        assert _listening(port)
        if busy == "timed_out":
            assert "[ERROR]" in server.tool("run_tcl", command="after 60000", timeout=1)
        elif busy == "running":
            server.send({"id": 999, "method": "tools/call", "params": {
                "name": "run_tcl", "arguments": {"command": "after 60000"},
            }})
            time.sleep(0.5)
        started = time.monotonic()
        if how == "stdin":
            server.proc.stdin.close()
        else:
            server.proc.send_signal(signal.SIGTERM)
        assert _gone(port, timeout=5.0), "服务端退出后 Vivado 还在运行"
        assert time.monotonic() - started < 4.0, "太慢,客户端会先强制结束服务端"
        server.proc.wait(10)
    finally:
        server.close()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 用 end_tree")
async def test_kill_also_ends_children_of_a_wrapper_script(tmp_path):
    """Linux 的 vivado 是包装脚本,只结束脚本会留下真正的 Vivado。"""
    pid_file = tmp_path / "pid"
    wrapper = await asyncio.create_subprocess_exec(
        "/bin/sh", "-c", f"sleep 60 & echo $! > '{pid_file}'; wait"
    )
    while not (pid_file.exists() and pid_file.read_text().strip()):
        await asyncio.sleep(0.02)
    child = int(pid_file.read_text())
    await kill_process_tree(wrapper, wrapper.pid, timeout=5)
    for _ in range(100):
        state = subprocess.run(
            ["ps", "-o", "stat=", "-p", str(child)], capture_output=True, text=True
        ).stdout.strip()
        if not state or state.startswith("Z"):
            break
        await asyncio.sleep(0.02)
    else:
        pytest.fail("子进程还在运行")


async def _sleeping_session(manager, monkeypatch, program) -> SubprocessSession:
    """登记一个不理会 exit 的 tcl 会话,stop 只等 0.3 秒就强制结束。"""
    session = SubprocessSession("/x", "s")
    session._process = await asyncio.create_subprocess_exec(
        *program, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL
    )
    session._state = SessionState.READY
    monkeypatch.setattr(session, "stop", functools.partial(session.stop, timeout=0.3))
    manager._sessions["s"] = session
    return session


async def test_stop_that_times_out_can_be_retried(monkeypatch):
    """强制结束超时:以前仍说已关闭并删掉记录,Vivado 还在运行,也没法再关。"""
    manager = SessionManager("/x")
    session = await _sleeping_session(
        manager, monkeypatch, [sys.executable, "-c", "import time; time.sleep(60)"]
    )
    process = session._process

    with monkeypatch.context() as patch:
        # 结束不了的进程:发出结束要求后没有反应
        patch.setattr(process, "kill", lambda: None)
        patch.setattr(sim_process, "end_tree", lambda *_args: None, raising=False)
        for _ in range(2):
            with pytest.raises((asyncio.TimeoutError, TimeoutError), match="没有退出"):
                await manager.stop_session("s")
            assert manager.get("s") is session
            assert (await manager.list_sessions(probe_external=False))[0]["state"] == "stopping"
            with pytest.raises(RuntimeError, match="再调用一次 stop_session"):
                await session.execute("puts hi")
    assert process.returncode is None

    assert "已关闭" in await manager.stop_session("s")
    assert process.returncode is not None
    assert manager.get("s") is None


only_windows = pytest.mark.skipif(sys.platform != "win32", reason="只有 Windows 有 .bat 外壳")


@only_windows
async def test_kill_returns_after_the_process_is_really_gone(tmp_path):
    """占内存多的进程要几十毫秒才退干净。以前这时就说已关闭,工作目录还被占着,删不掉。"""
    ready = tmp_path / "ready"
    code = (
        "import os, sys, time; m = bytearray(b'x') * (512 << 20); "
        "open(sys.argv[1] + '.t', 'w').write(str(os.getpid())); "
        "os.replace(sys.argv[1] + '.t', sys.argv[1]); time.sleep(60)"
    )
    shell = tmp_path / "vivado.bat"
    shell.write_text(f'@"{sys.executable}" -c "{code}" "{ready}"\r\n', encoding="mbcs")
    proc = await asyncio.create_subprocess_exec(str(shell))
    for _ in range(400):
        if ready.exists():
            break
        await asyncio.sleep(0.05)
    with sim_process._open(int(ready.read_text()), sim_process._SYNCHRONIZE) as child:
        await kill_process_tree(proc, proc.pid, timeout=10)
        assert sim_process._k32.WaitForSingleObject(child, 0) == 0, "进程还没退出"


@only_windows
async def test_kill_ends_children_started_at_the_last_moment(tmp_path, monkeypatch):
    """刚列完进程,外壳又启动了一个。以前只列一次,它会一直留在后台。"""
    shell = tmp_path / "vivado.bat"
    # 收到一行输入才启动子进程,自己再等着;两个 ping 最多运行 20 秒
    shell.write_text(
        "@set /p go=\r\n"
        '@start /b "" ping -n 20 127.0.0.1 >nul\r\n'
        "@ping -n 20 127.0.0.1 >nul\r\n"
    )
    proc = await asyncio.create_subprocess_exec(str(shell), stdin=subprocess.PIPE)
    loop = asyncio.get_running_loop()
    real, late = sim_process._snapshot, set()

    def children(listing) -> set[int]:
        return {pid for pid, (_, parent) in listing.items() if parent == proc.pid}

    def snapshot():
        listing = real()
        if not late:  # 第一次列完才让外壳启动子进程,返回的名单里没有它
            loop.call_soon_threadsafe(proc.stdin.write, b"go\r\n")
            deadline = time.monotonic() + 10
            while not late and time.monotonic() < deadline:
                time.sleep(0.02)
                late.update(children(real()) - children(listing))
            assert late, "外壳没有启动子进程"
        return listing

    try:
        with monkeypatch.context() as patch:
            patch.setattr(sim_process, "_snapshot", snapshot)
            await kill_process_tree(proc, proc.pid, timeout=10)
        assert late.isdisjoint(real())
        assert not children(real())
    finally:
        if proc.returncode is None:
            proc.kill()


@only_windows
async def test_retry_ends_what_was_left_after_the_shell_exited(tmp_path, monkeypatch):
    """第一次只结束了 vivado.bat 的外壳,下面的 Vivado 没退出:再关一次要能找到它。"""
    pid_file = tmp_path / "pid"
    code = "import os, sys, time; print(os.getpid(), flush=True); time.sleep(60)"
    shell = tmp_path / "vivado.bat"
    shell.write_text(f'@"{sys.executable}" -c "{code}" >"{pid_file}"\r\n', encoding="mbcs")
    manager = SessionManager("/x")
    session = await _sleeping_session(manager, monkeypatch, [str(shell)])
    process = session._process
    while not (pid_file.exists() and pid_file.read_text().strip()):
        await asyncio.sleep(0.05)
    real, shell_only = sim_process._k32.TerminateProcess, []

    def terminate(handle, code):
        shell_only.append(handle)
        return real(handle, code) if len(shell_only) == 1 else 1

    with monkeypatch.context() as patch:
        patch.setattr(sim_process._k32, "TerminateProcess", terminate)
        with pytest.raises((asyncio.TimeoutError, TimeoutError), match="没有退出"):
            await manager.stop_session("s")
        await asyncio.wait_for(process.wait(), 5)
        with pytest.raises((asyncio.TimeoutError, TimeoutError), match="没有退出"):
            await manager.stop_session("s")
    child = int(pid_file.read_text())
    assert child in sim_process._snapshot()
    assert manager.get("s") is session, "外壳退出了,Vivado 还在,不能当成已退出"

    assert "已关闭" in await manager.stop_session("s")
    assert child not in sim_process._snapshot()
    assert not session._left


@only_windows
async def test_retry_never_ends_a_program_that_reused_the_pid(users_vivado):
    """上次没退出的进程后来自己退了,号码分给了用户的 Vivado。"""
    left = {users_vivado: 1.0}  # 启动时刻对不上
    sim_process.end_tree(0, 5.0, left)
    assert users_vivado in sim_process._snapshot()
    assert not left


@pytest.fixture
def users_vivado():
    """用户自己打开的 Vivado:父进程不是测试进程。返回它的进程号。"""
    code = (
        "import subprocess, sys\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(p.pid, flush=True)\n"
        "p.wait()\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    pid = int(proc.stdout.readline())
    yield pid
    # 虚拟环境的 python.exe 是外壳,结束它时中间那层会自己退出,最下面的也不能漏
    sim_process.end_tree(proc.pid, 5.0, {})
    assert pid not in sim_process._snapshot()
    proc.communicate(timeout=10)


@only_windows
def test_vivado_opened_by_the_user_is_never_ended(users_vivado):
    """记着的进程号后来分给了用户的 Vivado:它不是 MCP 启动的,不能结束。"""
    sim_process.end_tree(users_vivado, 5.0, {})
    assert users_vivado in sim_process._snapshot()


@only_windows
async def test_vivado_opened_from_a_reused_pid_is_never_ended(users_vivado, monkeypatch):
    """用户从命令行打开 Vivado 后关了命令行,MCP 的外壳碰巧分到同一个进程号。

    这时系统里用户的 Vivado 看起来像是外壳的子进程,但它启动得更早。
    """
    shell = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "import time; time.sleep(60)"
    )
    real = sim_process._snapshot

    def reused():
        found = real()
        found[users_vivado] = (found[users_vivado][0], shell.pid)
        return found

    with monkeypatch.context() as patch:
        patch.setattr(sim_process, "_snapshot", reused)
        await kill_process_tree(shell, shell.pid, timeout=10)
    assert shell.returncode is not None
    assert users_vivado in real()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 用 end_tree")
def test_children_of_other_programs_are_never_listed():
    """进程号被别的程序重新使用时,不能去结束它的子进程。"""
    assert base_session._descendants(os.getppid()) == []
