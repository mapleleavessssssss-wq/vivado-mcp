"""启动 GUI 用的临时脚本必须能加载任何安装路径下的 server 脚本。

Windows 上 Vivado 按系统编码读脚本(中文系统是 cp936),而临时脚本以 UTF-8 写入。
"""

import asyncio
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from vivado_mcp.vivado import gui_session
from vivado_mcp.vivado.gui_session import GuiSession


async def _capture_spawn_script(monkeypatch, tmp_path, server_script: Path, platform: str) -> bytes:
    """走真实的 start(),在 spawn 那一刻取下临时脚本的内容,然后让 spawn 失败。"""
    monkeypatch.setenv("VIVADO_MCP_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(gui_session, "_locate_server_script", lambda: server_script)
    captured: list[bytes] = []

    async def fake_exec(*args, **_kwargs):
        captured.append(Path(args[args.index("-source") + 1]).read_bytes())
        raise OSError("测试到此为止")

    session = GuiSession("/fake/vivado", session_id="path", port=0)
    with monkeypatch.context() as patch:
        patch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        patch.setattr(sys, "platform", platform)
        with pytest.raises(RuntimeError, match="测试到此为止"):
            await session.start(timeout=1.0)
    await session.stop()
    return captured[0]


@pytest.mark.parametrize("folder", ["plain", "带 空格 张三", "a$b[c]{d"])
@pytest.mark.parametrize(("platform", "encoding"), [("win32", "cp936"), ("linux", "utf-8")])
async def test_vivado_can_load_server_from_any_path(
    monkeypatch, tmp_path, folder, platform, encoding
):
    """按 Vivado 的读法(系统编码)用真实 Tcl 执行临时脚本,必须找到 server 脚本。"""
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("tclsh 不在 PATH,跳过 Tcl 功能验证")
    server_script = tmp_path / folder / "vivado_mcp_server.tcl"
    server_script.parent.mkdir()
    server_script.write_text('puts "loaded $::VMCP_PORT_PREF"\n', encoding="utf-8")

    content = await _capture_spawn_script(monkeypatch, tmp_path, server_script, platform)
    script = tmp_path / "spawn.tcl"
    script.write_bytes(content)
    driver = tmp_path / "driver.tcl"
    driver.write_text(
        # 普通 Tcl 的 source 不认 -notrace,去掉它;其余参数原样传递
        "rename ::source ::__source\n"
        "proc ::source {args} { uplevel 1 [list ::__source [lindex $args end]] }\n"
        f"::__source -encoding {encoding} [file join [file dirname [info script]] spawn.tcl]\n",
        encoding="utf-8",
    )
    result = subprocess.run([tclsh, str(driver)], capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert result.stdout.startswith(b"loaded ")


async def test_windows_spawn_script_is_pure_ascii(monkeypatch, tmp_path):
    """不依赖 tclsh 的直接检查:纯 ASCII 才能在任何系统编码下读出同样的内容。"""
    server_script = tmp_path / "张三" / "vivado_mcp_server.tcl"
    content = await _capture_spawn_script(monkeypatch, tmp_path, server_script, "win32")
    assert content.isascii()
    assert rb"\u5f20\u4e09" in content
