"""Tcl 模式会话:用真的 tclsh 代替 ``vivado -mode tcl``,验证包装协议在 Tcl 里的实际行为。"""

import asyncio
import shutil
import sys

import pytest

from vivado_mcp.vivado import session as session_module
from vivado_mcp.vivado.session import SubprocessSession
from vivado_mcp.vivado.session_manager import SessionManager

TCLSH = shutil.which("tclsh")
needs_tclsh = pytest.mark.skipif(TCLSH is None, reason="tclsh 不在 PATH")


@pytest.fixture
async def tcl():
    session = SubprocessSession(TCLSH, "t")
    await session.start(timeout=20.0)
    process = session._process
    yield session
    try:
        await asyncio.wait_for(session.stop(timeout=2.0), timeout=10.0)
    finally:
        if process.returncode is None:
            process.kill()


@needs_tclsh
@pytest.mark.parametrize("command", ["", " \n\t"])
async def test_empty_command_does_not_repeat_the_previous_one(tcl, command):
    """以前空命令会让上一条命令再执行一次,例如重复启动综合。"""
    await tcl.execute("set ::n 0")
    await tcl.execute("incr ::n")
    with pytest.raises(ValueError, match="命令是空的"):
        await tcl.execute(command)
    assert (await tcl.execute("set ::n")).output == "1"


@needs_tclsh
async def test_comment_only_command_runs_normally(tcl):
    result = await tcl.execute("# 只有注释")
    assert not result.is_error and result.output == ""


@needs_tclsh
@pytest.mark.parametrize(
    ("command", "is_error", "output"),
    [
        ("puts before\nif {1} { return }\nputs never", False, "before"),
        ("return done", False, "done"),
        ("return -code error boom", True, "boom"),
        ("return -code -5 odd", True, "odd"),
        ("error boom", True, "boom"),
    ],
    ids=["return", "value", "error-code", "negative-code", "error"],
)
async def test_top_level_return(tcl, command, is_error, output):
    result = await tcl.execute(command, timeout=10.0)
    assert (result.is_error, result.output) == (is_error, output)


@needs_tclsh
async def test_error_shows_only_its_own_stderr(tcl):
    """以前会附上之前命令写的 stderr,让人误以为和这次的错误有关。"""
    await tcl.execute("puts stderr OLD_WARNING")
    result = await tcl.execute("puts stderr REASON; puts -nonewline stderr TAIL; error second")
    assert "OLD_WARNING" not in result.output
    assert "second" in result.output
    assert "REASON" in result.output and "TAIL" in result.output
    assert "VMCP_" not in result.output, "内部标记不能出现在结果里"
    assert (await tcl.execute("error third")).output == "third"


# stderr 晚于 stdout 到达的假 Vivado
_LATE_STDERR = r'''
import re, sys, time
for line in sys.stdin:
    found = re.search(r'puts "<<<(VMCP_\w+)_RC=', line)
    if found:
        name = found.group(1)
        print(f"VMCP_ERR: failed\n<<<{name}_RC=1>>>", flush=True)
        time.sleep(0.3)
        print(f"LATE_REASON\n<<<{name}_STDERR>>>", file=sys.stderr, flush=True)
    elif line.strip() == "exit":
        break
'''


def _use_script(monkeypatch, tmp_path, source: str) -> None:
    """把 vivado 换成 Python 脚本,管道等参数照旧。"""
    script = tmp_path / "fake_vivado.py"
    script.write_text(source, encoding="utf-8")
    real = asyncio.create_subprocess_exec

    async def spawn(_vivado, *_args, **kwargs):
        return await real(sys.executable, str(script), **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)


async def test_late_stderr_is_not_lost(monkeypatch, tmp_path):
    _use_script(monkeypatch, tmp_path, _LATE_STDERR)
    monkeypatch.setattr(session_module, "_STDERR_WAIT", 10.0)
    session = SubprocessSession("/fake/vivado", "late")
    await session.start(timeout=20.0)
    try:
        result = await session.execute("whatever", timeout=20.0)
        assert "LATE_REASON" in result.output
    finally:
        await session.stop(timeout=5.0)


async def test_failed_start_shows_stdout_and_exit_code(monkeypatch, tmp_path):
    """授权错误写在 stdout。以前只附 stderr,用户看到的是空的。"""
    _use_script(
        monkeypatch, tmp_path,
        "import sys\nprint('ERROR: license was not found', flush=True)\nsys.exit(3)\n",
    )
    manager = SessionManager("/fake/vivado")
    with pytest.raises(RuntimeError) as raised:
        await manager.start_session("t", mode="tcl", timeout=20.0)
    assert "license was not found" in str(raised.value)
    assert "退出码 3" in str(raised.value)


async def test_start_timeout_shows_output_so_far(monkeypatch, tmp_path):
    # 收到 exit 就退出:测试结束时不能留下它,否则 Windows 上临时目录删不掉
    _use_script(
        monkeypatch, tmp_path,
        "import sys\nprint('waiting for license server', flush=True)\n"
        "for line in sys.stdin:\n    if line.strip() == 'exit':\n        break\n",
    )
    session = SubprocessSession("/fake/vivado", "slow")
    with pytest.raises(RuntimeError, match="waiting for license server"):
        await session.start(timeout=3.0)
    process = session._process
    await session.stop()
    assert process.returncode == 0, "应该自己退出,不用强制结束"


@needs_tclsh
async def test_exit_during_command_is_reported_with_exit_code():
    manager = SessionManager(TCLSH)
    session, _ = await manager.start_session("t", mode="tcl", timeout=20.0)
    with pytest.raises(RuntimeError) as raised:
        await session.execute("puts LAST_WORDS; flush stdout; exit 3", timeout=20.0)
    assert "退出码 3" in str(raised.value) and "LAST_WORDS" in str(raised.value)
    assert manager.get("t") is None
    assert "退出码 3" in manager.no_session_message("t")
    await manager.close_all()
