"""spawn 之后连上的必须是自己启动的那个 Vivado。

检查端口时还空着,等新 Vivado 启动的几十秒里,用户自己也打开了一个并占了这个端口。
MCP 启动的绑不上,随后连到的是用户的 GUI。此时若当成自己的,stop_session 会把
用户的 Vivado 退出,未保存的工作全丢。
"""

import asyncio
import shutil
import subprocess

import pytest

from tests.test_gui_session_robustness import FakeProc, FakeVivado
from tests.test_probe_then_attach import _serve_length_prefix
from vivado_mcp.tcl_scripts import QUERY_VIVADO_PROCESS
from vivado_mcp.vivado.gui_session import GuiSession, PortState
from vivado_mcp.vivado.session_manager import SessionManager


class OwnedVivado(FakeVivado):
    """会回答归属查询的假 server。``token`` 为空表示不是 MCP 启动的。"""

    def __init__(self, busy_handshakes: int = 0):
        super().__init__(cwd="/user/project")
        self.token = ""
        self._busy = busy_handshakes

    def __call__(self, req: bytes) -> bytes | None:
        text = req.decode("utf-8", errors="replace")
        if text.startswith("puts VMCP_PROBE_") and self._busy:
            self._busy -= 1
            return None
        resp = super().__call__(req)
        if "VMCP_PROC_PID" in text and resp is not None:
            resp = resp.replace(
                b'/user/project\\n', f"/user/project\\nVMCP_PROC_SPAWN:{self.token}\\n".encode()
            )
        return resp


@pytest.fixture
def spawn(monkeypatch, tmp_path):
    """返回启动函数。假 server 在测试结束时停掉,taskkill 被拦下。"""
    monkeypatch.setenv("VIVADO_MCP_LOG_DIR", str(tmp_path / "logs"))
    kills: list = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, *a, **kw: kills.append(cmd))
    stops = []

    async def port_was_free(*_args, **_kwargs):
        return PortState.CLOSED

    monkeypatch.setattr(GuiSession, "_try_attach_existing", port_was_free)

    async def start(fake: OwnedVivado, *, own: bool, explicit_port: bool = True):
        port, stop, _ = _serve_length_prefix(fake)
        stops.append(stop)
        proc = FakeProc()

        async def fake_exec(*_args, **kwargs):
            if own:
                fake.token = (kwargs["env"] or {}).get("VMCP_SPAWN_TOKEN", "")
            return proc

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        monkeypatch.setattr(GuiSession, "_alloc_free_port", staticmethod(lambda: port))
        manager = SessionManager(vivado_path="/fake/vivado")
        return manager, proc, manager.start_session(
            "s", mode="gui", port=port if explicit_port else 0, timeout=5.0
        )

    yield start
    for stop in stops:
        stop.set()


async def test_users_busy_gui_is_attached_not_owned(spawn):
    """端口上是用户的 GUI:关掉多余的 Vivado,按 attach 处理,stop 不能退出它。"""
    fake = OwnedVivado(busy_handshakes=1)
    manager, proc, starting = await spawn(fake, own=False)
    session, banner = await starting

    assert session.mode == "attach"
    assert proc.returncode is not None, "没绑上端口的那个 Vivado 要关掉,不能留成孤儿"
    assert "stop_session 不会关闭" in banner
    assert "port=0" in banner, "要告诉用户怎么得到独立实例"
    status = session.status_dict()
    assert "launcher_pid" not in status and "startup_log" not in status

    await manager.stop_session("s")
    assert fake.exit_received is False, "不能退出用户自己的 Vivado"


async def test_own_vivado_is_still_owned(spawn):
    """正常情况不受影响:自己启动的仍是 gui 会话,stop 会让它退出。"""
    fake = OwnedVivado(busy_handshakes=1)
    manager, _, starting = await spawn(fake, own=True)
    session, _ = await starting
    assert fake.token, "spawn 的环境里要带归属标记"
    assert session.mode == "gui"
    await manager.stop_session("s")
    assert fake.exit_received is True


async def test_unknown_owner_is_never_told_to_exit(spawn):
    """归属查询没得到回答时不能确定对面是谁,stop 只按 pid 结束自己启动的进程。"""
    fake = OwnedVivado(busy_handshakes=1)
    fake.pid = None  # 假 server 对归属查询直接断开
    manager, proc, starting = await spawn(fake, own=False)
    session, banner = await starting
    assert session.mode == "gui" and "[DEGRADED]" in banner
    await manager.stop_session("s")
    assert fake.exit_received is False
    assert proc.returncode is not None


async def test_independent_instance_request_fails_instead_of_attaching(spawn):
    """port=0 要的是独立实例,端口被别的 Vivado 抢走时应报错,不能接管别人的。"""
    fake = OwnedVivado()
    _, proc, starting = await spawn(fake, own=False, explicit_port=False)
    with pytest.raises(RuntimeError, match="另一个 Vivado"):
        await starting
    assert proc.returncode is not None
    assert fake.exit_received is False


@pytest.mark.parametrize(
    ("setup", "expected"),
    [
        ("set ::env(VMCP_SPAWN_TOKEN) abc", "VMCP_PROC_SPAWN:abc"),
        ("set ::VMCP_SPAWN_TOKEN abc", "VMCP_PROC_SPAWN:abc"),
        ("", "VMCP_PROC_SPAWN:"),
    ],
    ids=["env", "script", "none"],
)
def test_query_reports_token_via_tclsh(tmp_path, monkeypatch, setup, expected):
    """归属查询在真实 Tcl 里的三种结果。用户的 GUI 必须明确回答空标记。"""
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("tclsh 不在 PATH,跳过 Tcl 功能验证")
    monkeypatch.delenv("VMCP_SPAWN_TOKEN", raising=False)
    driver = tmp_path / "driver.tcl"
    driver.write_text(f"{setup}\n{QUERY_VIVADO_PROCESS}", encoding="utf-8")
    out = subprocess.run([tclsh, str(driver)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert expected in out.stdout.splitlines()
