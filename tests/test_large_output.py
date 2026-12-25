"""超大输出不能打断响应协议:既不能丢结果,也不能混进下一条命令。

两条传输路径各有一套收包逻辑,这里都用真实的子进程管道 / TCP 连接验证。
"""

import asyncio
import json
import sys

import pytest

from tests.test_probe_then_attach import _serve_length_prefix
from vivado_mcp.vivado import gui_session as gui_session_module
from vivado_mcp.vivado.gui_session import GuiSession
from vivado_mcp.vivado.session import SubprocessSession

# 假的 ``vivado -mode tcl``:只认包装协议。命令 ``LINE n`` 输出 n 个字符的单行,
# ``STDERR n`` 往 stderr 写同样一行,其余命令原样回显。
_FAKE_VIVADO = r'''
import re, sys
command = ""
for line in sys.stdin:
    found = re.search(r"binary format H\* .([0-9a-f]*)", line)
    if found:
        command = bytes.fromhex(found.group(1)).decode("utf-8")
        continue
    found = re.search(r'puts "<<<(VMCP_\w+)_RC=', line)
    if found:
        name, _, size = command.partition(" ")
        if name == "LINE":
            print("x" * int(size))
        elif name == "STDERR":
            print("e" * int(size), file=sys.stderr, flush=True)
            print("done")
        else:
            print(command)
        print(f"<<<{found.group(1)}_RC=0>>>", flush=True)
    elif line.strip() == "exit":
        break
'''


@pytest.fixture
async def tcl_session(monkeypatch, tmp_path):
    """把 vivado 换成假脚本,其余参数(管道、limit)原样传给真实子进程。"""
    script = tmp_path / "fake_vivado.py"
    script.write_text(_FAKE_VIVADO, encoding="utf-8")
    real_spawn = asyncio.create_subprocess_exec

    async def spawn(_vivado, *_args, **kwargs):
        return await real_spawn(sys.executable, str(script), **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    session = SubprocessSession("/fake/vivado", "large")
    await session.start(timeout=20.0)
    process = session._process
    yield session
    try:
        await asyncio.wait_for(session.stop(timeout=2.0), timeout=10.0)
    finally:
        # stop 卡住也不留下子进程
        if process.returncode is None:
            process.kill()


class TestSubprocessLongLine:
    """``get_cells -hierarchical`` 这类命令把整个列表打在一行,很容易超过 64KB。"""

    async def test_long_line_is_returned_whole(self, tcl_session):
        result = await tcl_session.execute("LINE 300000", timeout=20.0)
        assert result.output == "x" * 300_000

    async def test_next_command_gets_its_own_output(self, tcl_session):
        """旧代码读长行失败后,剩下的输出留在管道里,被算进下一条命令的结果。"""
        try:
            await tcl_session.execute("LINE 300000", timeout=20.0)
        except Exception:
            pass
        result = await tcl_session.execute("SECOND", timeout=20.0)
        assert result.output == "SECOND"

    async def test_long_stderr_line_keeps_stderr_drained(self, tcl_session):
        """stderr 读取任务不能因为一条长行退出,否则管道写满后 Vivado 会卡住。"""
        for size in (300_000, 300_000, 10):
            await tcl_session.execute(f"STDERR {size}", timeout=5.0)
        for _ in range(100):
            if len(tcl_session._stderr_buffer) == 3:
                break
            await asyncio.sleep(0.02)
        assert [len(line) for line in tcl_session._stderr_buffer] == [300_000, 300_000, 10]


class TestGuiOversizedResponse:
    """TCP 响应超过上限时,这一帧必须读完,否则剩余字节会被当成下一帧的长度头。"""

    @pytest.fixture
    async def gui_session(self, monkeypatch):
        monkeypatch.setattr(gui_session_module, "_MAX_RESPONSE_BYTES", 1000)

        def handler(request: bytes) -> bytes:
            text = request.decode("utf-8")
            output = "y" * 500_000 if text == "BIG" else text
            return json.dumps({"rc": 0, "output": output}).encode("utf-8")

        port, stop, _ = _serve_length_prefix(handler)
        session = GuiSession("/fake/vivado", session_id="big", port=port, attach_only=True)
        await session.start(timeout=5.0)
        yield session
        await session.stop()
        stop.set()

    async def test_oversized_response_does_not_shift_next_command(self, gui_session):
        with pytest.raises(RuntimeError) as raised:
            await gui_session.execute("BIG", timeout=5.0)
        message = str(raised.value)
        assert "已执行完" in message, "命令其实跑完了,不能让用户以为没执行"
        assert "-file" in message, "要给出能拿到完整结果的办法"

        for command in ("SECOND", "THIRD"):
            result = await gui_session.execute(command, timeout=5.0)
            assert result.output == command
