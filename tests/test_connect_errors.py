"""连不上、找不到 Vivado、端口被占时:尽快结束,并说清原因和下一步。"""

import os
import threading
import time

import pytest

from tests.test_gui_session_robustness import FakeProc, FakeVivado
from tests.test_probe_then_attach import _find_unused_port, _serve_length_prefix
from vivado_mcp import config
from vivado_mcp.tools import session_tools
from vivado_mcp.vivado import session_manager as sm
from vivado_mcp.vivado.gui_session import GuiSession
from vivado_mcp.vivado.session_manager import SessionManager


@pytest.fixture
def serve():
    stops = []

    def start(handler) -> int:
        port, stop, _ = _serve_length_prefix(handler)
        stops.append(stop)
        return port

    yield start
    for stop in stops:
        stop.set()


@pytest.fixture
def no_spawn(monkeypatch):
    """启动 Vivado 就算失败。"""
    async def fail(*_args, **_kwargs):
        pytest.fail("不应该启动 Vivado")

    monkeypatch.setattr("asyncio.create_subprocess_exec", fail)


async def test_attach_without_vivado_fails_soon_with_steps(no_spawn):
    """以前一直重试到超时(默认 120 秒),还说端口可能被别人抢占。"""
    started = time.monotonic()
    with pytest.raises(RuntimeError) as raised:
        await SessionManager("").start_session(
            "a", mode="attach", port=_find_unused_port(), timeout=60.0
        )
    assert time.monotonic() - started < 20
    text = str(raised.value)
    for part in ("图形界面已经打开", "vivado-mcp install", "重启 Vivado", 'mode="gui"'):
        assert part in text


async def test_attach_waits_for_a_busy_vivado(serve, no_spawn):
    """端口开着但暂时不回答:Vivado 正忙,要等它空闲,不能当成没人监听。"""
    idle = threading.Event()
    fake = FakeVivado()

    def handler(request):
        idle.wait(20)
        return fake(request)

    threading.Timer(4.0, idle.set).start()
    manager = SessionManager("")
    session, _ = await manager.start_session("a", mode="attach", port=serve(handler), timeout=30)
    assert session.mode == "attach"
    await manager.close_all()


async def test_gui_waits_for_a_busy_vivado_instead_of_starting_another(serve, no_spawn):
    """新启动的 Vivado 绑不上被占的端口,启动它没有意义。"""
    idle = threading.Event()
    fake = FakeVivado()

    def handler(request):
        idle.wait(20)
        return fake(request)

    threading.Timer(4.0, idle.set).start()
    manager = SessionManager("/fake/vivado")
    session, _ = await manager.start_session("a", mode="gui", port=serve(handler), timeout=30)
    assert session.mode == "attach"
    await manager.close_all()
    assert not fake.exit_received


async def test_silent_port_reports_both_possible_causes(serve, no_spawn, monkeypatch):
    release = threading.Event()
    port = serve(lambda _request: release.wait(20) and None)
    try:
        for mode in ("gui", "attach"):
            with pytest.raises(RuntimeError) as raised:
                await SessionManager("/fake/vivado").start_session(
                    "a", mode=mode, port=port, timeout=1.0
                )
            assert "长命令" in str(raised.value) and "port=0" in str(raised.value)
    finally:
        release.set()


@pytest.mark.parametrize("mode", ["gui", "attach"])
async def test_port_used_by_another_program_fails_at_once(serve, no_spawn, mode):
    port = serve(lambda _request: b"NOT VIVADO")
    started = time.monotonic()
    with pytest.raises(RuntimeError) as raised:
        await SessionManager("/fake/vivado").start_session("a", mode=mode, port=port, timeout=60)
    assert time.monotonic() - started < 15
    assert ("port=0" if mode == "gui" else "端口号") in str(raised.value)


@pytest.mark.parametrize(("mode", "port"), [("attach", 0), ("attach", 70000), ("gui", -1)])
async def test_invalid_port_is_rejected_immediately(no_spawn, mode, port):
    with pytest.raises(ValueError, match="port="):
        await SessionManager("/fake/vivado").start_session("a", mode=mode, port=port)


async def test_external_session_note_gives_the_right_port(serve, monkeypatch):
    """默认端口是 9999,别的端口上的 Vivado 要把端口写出来才连得上。"""
    port = serve(FakeVivado())
    monkeypatch.setattr(sm, "_EXTERNAL_PROBE_PORTS", (port,))
    entries = await SessionManager("").list_sessions()
    assert f"port={port}" in entries[0]["note"]


@pytest.mark.parametrize("mode", ["gui", "tcl"])
async def test_missing_vivado_names_the_configured_path(monkeypatch, mode):
    monkeypatch.setenv("VIVADO_PATH", "D:/no/such/vivado.bat")
    with pytest.raises(RuntimeError) as raised:
        await SessionManager("").start_session("a", mode=mode, port=0)
    text = str(raised.value)
    for part in (
        "D:/no/such/vivado.bat", "这个文件不存在", "vivado-mcp doctor --fix", "重启 AI 助手",
        "vivado_path", "D:/Xilinx/Vivado/2019.1/bin/vivado.bat",
        "/tools/Xilinx/Vivado/2019.1/bin/vivado",
    ):
        assert part in text


@pytest.mark.parametrize("mode", ["gui", "tcl"])
async def test_wrong_vivado_path_argument_is_named(tmp_path, mode):
    """写成一个没有 Vivado 的目录:系统只会说拒绝访问,看不出是路径错了。"""
    with pytest.raises(RuntimeError) as raised:
        await SessionManager("").start_session(
            "a", mode=mode, port=0, vivado_path=str(tmp_path)
        )
    assert str(tmp_path) in str(raised.value) and "vivado-mcp doctor" in str(raised.value)
    assert "启动日志" not in str(raised.value), "进程没启动过,日志是空的"


def test_message_without_any_setting(monkeypatch):
    monkeypatch.delenv("VIVADO_PATH", raising=False)
    assert "没有设置 VIVADO_PATH" in config.vivado_not_found_message()


async def test_vivado_path_argument_accepts_directory_and_quotes(tmp_path, monkeypatch):
    """和环境变量 VIVADO_PATH 支持的写法一致。"""
    name = "vivado.bat" if os.name == "nt" else "vivado"
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / name).write_text("", encoding="utf-8")
    seen = []

    async def spawn(program, *_args, **_kwargs):
        seen.append(os.path.normpath(program))
        raise OSError("stop here")

    monkeypatch.setattr("asyncio.create_subprocess_exec", spawn)
    for value in (str(tmp_path), f'"{tmp_path / "bin" / name}"'):
        with pytest.raises(RuntimeError, match="stop here"):
            await SessionManager("").start_session("a", mode="tcl", vivado_path=value)
    assert seen == [str(tmp_path / "bin" / name)] * 2


class _VersionedVivado(FakeVivado):
    def __init__(self, version: str):
        super().__init__(cwd="/user/project")
        self.version = version

    def __call__(self, req):
        resp = super().__call__(req)
        if b"VMCP_PROC_PID" in req and self.version:
            resp = resp.replace(
                b"/user/project\\n",
                f"/user/project\\nVMCP_PROC_VERSION:{self.version}\\n".encode(),
            )
        return resp


@pytest.mark.parametrize(
    ("version", "shown"),
    [("2019.1", "Vivado 2019.1（你自己打开的）"), ("", "Vivado（你自己打开的）")],
    ids=["known", "unknown"],
)
@pytest.mark.parametrize("mode", ["attach", "gui"])
async def test_attach_shows_the_connected_version(serve, monkeypatch, version, shown, mode):
    """配置的是 2023.2,连上的是 2019.1:不能把配置里的路径当成连上的 Vivado。"""
    manager = SessionManager("D:/Xilinx/Vivado/2023.2/bin/vivado.bat")
    monkeypatch.setattr(session_tools, "_get_manager", lambda _ctx: manager)
    port = serve(_VersionedVivado(version))
    text = await session_tools.start_session("a", mode=mode, port=port, timeout=20)
    assert shown in text
    assert "2023.2" not in text
    status = manager.get("a").status_dict()
    assert status.get("vivado_version") == (version or None)
    assert "vivado_path" not in status
    await manager.close_all()


async def test_spawned_session_still_shows_its_path(serve, monkeypatch, tmp_path):
    monkeypatch.setenv("VIVADO_MCP_LOG_DIR", str(tmp_path / "logs"))
    port = serve(FakeVivado())

    async def spawn(*_args, **_kwargs):
        return FakeProc()

    monkeypatch.setattr("asyncio.create_subprocess_exec", spawn)
    monkeypatch.setattr(GuiSession, "_alloc_free_port", staticmethod(lambda: port))
    manager = SessionManager("/fake/vivado")
    monkeypatch.setattr(session_tools, "_get_manager", lambda _ctx: manager)
    text = await session_tools.start_session("a", mode="gui", port=0, timeout=20)
    assert "Vivado: /fake/vivado" in text
    await manager.close_all()
