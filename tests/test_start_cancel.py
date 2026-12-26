"""同名会话的启动、关闭和取消不能留下没人管的 Vivado。"""

import asyncio
import socket
import sys

import pytest

from tests.test_spawn_ownership import OwnedVivado, spawn  # noqa: F401
from vivado_mcp.vivado import base_session
from vivado_mcp.vivado import session_manager as sm
from vivado_mcp.vivado.gui_session import GuiSession


class FakeSession:
    """只记录 Vivado 是否还在运行。"""

    mode = "tcl"
    start_error: Exception | None = None
    stop_seconds = 0.0

    def __init__(self, vivado_path, session_id):
        self.is_alive = False

    async def start(self, timeout):
        self.running.append(self)
        await asyncio.sleep(0.05)
        if self.start_error:
            raise self.start_error
        self.is_alive = True
        return "ok"

    async def stop(self):
        await asyncio.sleep(self.stop_seconds)
        self.is_alive = False
        if self in self.running:
            self.running.remove(self)


@pytest.fixture
def running(monkeypatch):
    """返回仍在运行的假 Vivado 列表。"""
    monkeypatch.setattr(sm, "SubprocessSession", FakeSession)
    monkeypatch.setattr(FakeSession, "running", [], raising=False)
    return FakeSession.running


async def _cancel_after(coro, seconds: float) -> None:
    task = asyncio.create_task(coro)
    await asyncio.sleep(seconds)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_concurrent_start_shares_one_vivado(running):
    manager = sm.SessionManager("/x")
    (first, _), (second, note) = await asyncio.gather(
        *(manager.start_session("s", mode="tcl") for _ in range(2))
    )
    assert first is second and "已在运行中" in note
    assert len(running) == 1
    await manager.stop_session("s")
    assert not running


async def test_different_sessions_still_start_in_parallel(running):
    manager = sm.SessionManager("/x")
    starting = [
        asyncio.create_task(manager.start_session(name, mode="tcl")) for name in ("a", "b")
    ]
    await asyncio.sleep(0.02)
    assert len(running) == 2
    await asyncio.gather(*starting)


async def test_waiting_start_retries_after_failure(running, monkeypatch):
    """前一个启动失败时,排队的那个自己再启动,不会拿到失败的会话。"""
    monkeypatch.setattr(FakeSession, "start_error", RuntimeError("boom"))
    manager = sm.SessionManager("/x")
    results = await asyncio.gather(
        *(manager.start_session("s", mode="tcl") for _ in range(2)), return_exceptions=True
    )
    assert [str(r) for r in results] == ["boom", "boom"]
    assert not running


async def test_stop_waits_for_start(running):
    manager = sm.SessionManager("/x")
    starting = asyncio.create_task(manager.start_session("s", mode="tcl"))
    await asyncio.sleep(0.01)
    assert "已关闭" in await manager.stop_session("s")
    await starting
    assert not running


async def test_start_during_stop_keeps_new_session_managed(running, monkeypatch):
    """关闭途中重新启动:新会话不能被旧会话的收尾动作移除。"""
    monkeypatch.setattr(FakeSession, "stop_seconds", 0.05)
    manager = sm.SessionManager("/x")
    await manager.start_session("s", mode="tcl")
    stopping = asyncio.create_task(manager.stop_session("s"))
    await asyncio.sleep(0.01)
    session, _ = await manager.start_session("s", mode="tcl")
    await stopping
    assert running == [session]
    assert manager.get("s") is session


async def test_cancelled_start_is_cleaned_up(running, monkeypatch):
    monkeypatch.setattr(FakeSession, "stop_seconds", 0.05)
    manager = sm.SessionManager("/x")
    await _cancel_after(manager.start_session("s", mode="tcl"), 0.01)
    # 同名会话等清理结束才启动,不会连到正在关闭的 Vivado
    session, _ = await manager.start_session("s", mode="tcl")
    assert running == [session]


async def test_cancel_during_failure_cleanup(running, monkeypatch):
    """启动失败后正在清理时被取消,清理也要做完。"""
    monkeypatch.setattr(FakeSession, "start_error", RuntimeError("boom"))
    monkeypatch.setattr(FakeSession, "stop_seconds", 0.1)
    manager = sm.SessionManager("/x")
    await _cancel_after(manager.start_session("s", mode="tcl"), 0.1)
    await manager.close_all()
    assert not running


async def test_close_all_stops_pending_start(running):
    manager = sm.SessionManager("/x")
    starting = asyncio.create_task(manager.start_session("s", mode="tcl"))
    await asyncio.sleep(0.01)
    await manager.close_all()
    assert not running
    with pytest.raises(asyncio.CancelledError):
        await starting


async def test_cancel_while_taking_over_users_gui(spawn, monkeypatch):  # noqa: F811
    """发现端口上是用户的 GUI、正在收尾时被取消:不能向用户的 GUI 发 exit。"""
    fake = OwnedVivado(busy_handshakes=1)
    manager, proc, starting = await spawn(fake, own=False)
    reached = asyncio.Event()

    async def hang(_self):
        reached.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(GuiSession, "_cleanup_failed_spawn", hang)
    task = asyncio.create_task(starting)
    await asyncio.wait_for(reached.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await manager.close_all()
    assert fake.exit_received is False
    assert proc.returncode is not None, "多启动的那个仍要关掉"


# 假 Vivado:占一个端口并写出端口号,端口连得上就说明进程还在
_CHILD = """\
import socket, sys, time
server = socket.create_server(("127.0.0.1", 0))
with open(sys.argv[1], "w") as f:
    f.write(str(server.getsockname()[1]) + "\\n")
time.sleep(60)
"""


def _listening(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1.0).close()
        return True
    except OSError:
        return False


def _fake_vivado(tmp_path, monkeypatch):
    """返回 (启动脚本, 假 Vivado 写端口号的文件)。Windows 上启动脚本和假 Vivado 是两层进程。"""
    monkeypatch.setenv("VIVADO_MCP_LOG_DIR", str(tmp_path / "logs"))
    child, port_file = tmp_path / "child.py", tmp_path / "port.txt"
    child.write_text(_CHILD, encoding="utf-8")
    if sys.platform == "win32":
        vivado = tmp_path / "vivado.bat"
        vivado.write_text(f'@"{sys.executable}" "{child}" "{port_file}"\r\n', encoding="mbcs")
    else:
        vivado = tmp_path / "vivado"
        vivado.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{child}" "{port_file}"\n')
        vivado.chmod(0o755)
    return vivado, port_file


async def _wait_port(port_file) -> int:
    for _ in range(200):
        if port_file.exists() and port_file.read_text().endswith("\n"):
            break
        await asyncio.sleep(0.05)
    port = int(port_file.read_text())
    assert _listening(port)
    return port


@pytest.mark.parametrize("mode", ["gui", "tcl"])
async def test_cancel_ends_real_process_tree(tmp_path, monkeypatch, mode):
    """真实进程:Windows 上 vivado.bat 外壳下面的进程也要结束。"""
    vivado, port_file = _fake_vivado(tmp_path, monkeypatch)
    manager = sm.SessionManager(str(vivado))
    task = asyncio.create_task(manager.start_session("s", mode=mode, port=0, timeout=30))
    port = await _wait_port(port_file)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.wait_for(manager.close_all(), timeout=5.0)
    # 不能再等:close_all 返回就表示已经结束
    assert not _listening(port)


@pytest.mark.parametrize("mode", ["gui", "tcl"])
async def test_cancel_while_the_process_is_being_created(tmp_path, monkeypatch, mode):
    """进程已经在运行、但还没交给会话时被取消:以前没人记得它,会一直留在后台。"""
    vivado, port_file = _fake_vivado(tmp_path, monkeypatch)
    real, created = asyncio.create_subprocess_exec, asyncio.Event()

    async def slow(*args, **kwargs):
        proc = await real(*args, **kwargs)
        await _wait_port(port_file)
        created.set()
        await asyncio.sleep(0.2)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", slow)
    manager = sm.SessionManager(str(vivado))
    task = asyncio.create_task(manager.start_session("s", mode=mode, port=0, timeout=30))
    await asyncio.wait_for(created.wait(), 15)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.wait_for(manager.close_all(), timeout=5.0)
    assert not _listening(int(port_file.read_text()))


@pytest.mark.parametrize("step", ["create", "kill"])
async def test_repeated_cancel_still_ends_the_process(tmp_path, monkeypatch, step):
    """清理途中又被取消:清理也要做完,不能留下进程。"""
    vivado, port_file = _fake_vivado(tmp_path, monkeypatch)
    real, real_kill = asyncio.create_subprocess_exec, base_session.kill_process_tree
    reached = {"create": asyncio.Event(), "kill": asyncio.Event()}

    async def slow_create(*args, **kwargs):
        proc = await real(*args, **kwargs)
        await _wait_port(port_file)
        reached["create"].set()
        await asyncio.sleep(0.2)
        return proc

    async def slow_kill(*args, **kwargs):
        reached["kill"].set()
        await asyncio.sleep(0.2)
        await real_kill(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", slow_create)
    monkeypatch.setattr(base_session, "kill_process_tree", slow_kill)
    task = asyncio.create_task(base_session.spawn_process(str(vivado)))
    await asyncio.wait_for(reached["create"].wait(), 15)
    task.cancel()
    await asyncio.wait_for(reached[step].wait(), 15)
    for _ in range(3):
        await asyncio.sleep(0.02)
        task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not _listening(int(port_file.read_text()))
