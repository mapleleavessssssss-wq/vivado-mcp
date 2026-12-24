"""``install`` / ``uninstall`` 与命令行输出测试；只使用临时目录里的假 Vivado。"""

from __future__ import annotations

import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import types
from pathlib import Path

import pytest

from vivado_mcp import __main__ as cli
from vivado_mcp.doctor import _fix_claude_config, run_doctor
from vivado_mcp.install import (
    _BEGIN_MARK,
    _END_MARK,
    install,
    uninstall,
)


@pytest.fixture
def vivado(tmp_path) -> tuple[str, Path]:
    """返回 ``(假的 Vivado 可执行文件, 它对应的 Vivado_init.tcl)``。"""
    root = tmp_path / "Xilinx" / "Vivado" / "2019.1"
    (root / "bin").mkdir(parents=True)
    (root / "scripts").mkdir()
    exe = root / "bin" / "vivado.bat"
    exe.write_text("fake", encoding="utf-8")
    return str(exe), root / "scripts" / "Vivado_init.tcl"


def _run_cli(monkeypatch, encoding: str, *args: str) -> tuple[object, str]:
    """模拟 Windows 上输出被重定向：标准输出用系统代码页，遇到写不出的字符会报错。"""
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding=encoding))
    monkeypatch.setattr(sys, "argv", ["vivado-mcp", *args])
    code: object = 0
    try:
        cli.main()
    except SystemExit as exc:
        code = exc.code or 0
    sys.stdout.flush()
    return code, raw.getvalue().decode(encoding)


@pytest.mark.parametrize("encoding", ["gbk", "cp1252"])
class TestRedirectedOutput:
    def test_install_and_uninstall_finish(self, monkeypatch, vivado, encoding):
        exe, init_tcl = vivado
        # 其他产品的注入会触发带 ⚠ 的警告，GBK 里没有这个字符。
        init_tcl.write_text("# SynthPilot\n", encoding="utf-8")

        code, out = _run_cli(monkeypatch, encoding, "install", exe)
        assert code == 0
        assert "start_session(mode='attach', port=9999)" in out
        assert _BEGIN_MARK in init_tcl.read_text(encoding="utf-8")

        code, out = _run_cli(monkeypatch, encoding, "uninstall", exe)
        assert code == 0
        assert "Vivado_init.tcl.vmcp_backup" in out
        assert _BEGIN_MARK not in init_tcl.read_text(encoding="utf-8")

    def test_help_and_json(self, monkeypatch, vivado, tmp_path, encoding):
        monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
        monkeypatch.setattr("vivado_mcp.doctor.probe_vmcp_server", lambda host, port: True)
        code, out = _run_cli(monkeypatch, encoding, "--help")
        assert code == 0
        assert "doctor" in out

        _, out = _run_cli(monkeypatch, encoding, "doctor", vivado[0], "--json")
        assert json.loads(out)["checks"][-1]["id"] == "mcp_codex"


@pytest.mark.parametrize("encoding", ["gbk", "utf-8", "utf-8-sig"])
def test_existing_content_survives_install_and_uninstall(vivado, encoding):
    """中文 Windows 上的 init.tcl 常是 GBK，不是 UTF-8 的字节也必须原样保留。"""
    exe, init_tcl = vivado
    original = "# 公共库\nset lib_dir {D:/工程/公共库}\n".encode(encoding)
    init_tcl.write_bytes(original)

    install(exe)
    install(exe, port=9998)  # 重复安装会先移除旧的注入
    assert init_tcl.read_bytes().startswith(original)

    uninstall(exe)
    assert init_tcl.read_bytes() == original


def _use_script(monkeypatch, tmp_path: Path, folder: str) -> Path:
    """让 install 和 doctor 使用 ``folder`` 里的假 server 脚本。"""
    script = tmp_path / folder / "vivado_mcp_server.tcl"
    script.parent.mkdir()
    script.write_text('puts "loaded $::VMCP_PORT_PREF"\n', encoding="utf-8")
    monkeypatch.setattr("vivado_mcp.install._locate_server_script", lambda: script)
    monkeypatch.setattr("vivado_mcp.doctor._locate_server_script", lambda: script)
    monkeypatch.setattr("vivado_mcp.doctor.probe_vmcp_server", lambda host, port: True)
    return script


def _init_tcl_status(exe: str, home: Path, **kwargs) -> str:
    report = run_doctor(exe, home=home, **kwargs)
    return next(item for item in report.checks if item.id == "vivado_init_tcl").status


@pytest.mark.parametrize("folder", ["plain", "带 空格 张三", "a$b[c]{d"])
@pytest.mark.parametrize(("platform", "encoding"), [("win32", "cp936"), ("linux", "utf-8")])
def test_vivado_can_load_script_from_any_path(
    vivado, tmp_path, monkeypatch, folder, platform, encoding
):
    """用户名含中文时，脚本装在含中文的目录里；Vivado 按系统编码读 init.tcl 也要能找到。"""
    _use_script(monkeypatch, tmp_path, folder)
    exe, init_tcl = vivado
    with monkeypatch.context() as patch:
        patch.setattr(sys, "platform", platform)
        install(exe)
        assert _init_tcl_status(exe, tmp_path / "home") == "ok"

    text = init_tcl.read_text(encoding="utf-8")
    source_line = next(line for line in text.splitlines() if "catch {source" in line)
    assert source_line.isascii() or platform == "linux"

    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("tclsh 不在 PATH，跳过 Tcl 功能验证")
    driver = tmp_path / "driver.tcl"
    driver.write_text(
        f'source -encoding {encoding} "{init_tcl.as_posix()}"\n', encoding="utf-8"
    )
    result = subprocess.run([tclsh, str(driver)], capture_output=True, timeout=30)
    assert result.stdout.decode("utf-8", "replace").strip() == "loaded 9999"


def test_doctor_updates_old_injection_with_chinese_path(vivado, tmp_path, monkeypatch):
    """旧版直接写入中文路径，Windows 上加载不了；doctor 要提示更新，不能报正常。"""
    script = _use_script(monkeypatch, tmp_path, "张三")
    monkeypatch.setattr(sys, "platform", "win32")
    exe, init_tcl = vivado
    old = f'set ::VMCP_PORT_PREF 9999\nif {{[catch {{source "{script.as_posix()}"}} e]}} {{}}'
    init_tcl.write_text(f"{_BEGIN_MARK}\n{old}\n{_END_MARK}\n", encoding="utf-8")

    assert _init_tcl_status(exe, tmp_path / "home") == "warn"
    assert _init_tcl_status(exe, tmp_path / "home", fix=True) == "ok"


@pytest.mark.parametrize("second_block", [False, True])
def test_unclosed_injection_is_never_modified(vivado, tmp_path, monkeypatch, second_block):
    """缺少结束标记时分不清哪些是用户内容，只能说明情况，不能动文件。

    ``second_block`` 是后面又有一段完整注入的情况，用户内容夹在两个开始标记之间。
    """
    monkeypatch.setattr("vivado_mcp.doctor.probe_vmcp_server", lambda host, port: True)
    exe, init_tcl = vivado
    install(exe)
    block = init_tcl.read_text(encoding="utf-8").strip() + "\n"
    broken = block.replace(f"{_END_MARK}\n", "") + "set user_setting 1\n"
    init_tcl.write_text(broken + (block if second_block else ""), encoding="utf-8")
    before = init_tcl.read_bytes()

    for action in (install, uninstall):
        with pytest.raises(OSError, match="缺少结束标记") as info:
            action(exe)
        assert _END_MARK in str(info.value)  # 说明里给出要补的那一行

    report = run_doctor(exe, home=tmp_path / "home", fix=True)
    check = next(item for item in report.checks if item.id == "vivado_init_tcl")
    assert (check.status, check.fixable) == ("warn", False)
    assert "缺少结束标记" in check.message
    assert _END_MARK in check.proposed_action
    assert not [item for item in report.fixes if item.id == "vivado_init_tcl"]

    assert init_tcl.read_bytes() == before
    assert not list(init_tcl.parent.glob("*.vmcp_backup"))


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("bad", ["missing/vivado.bat", ".", None])
def test_invalid_explicit_path_never_falls_back(vivado, tmp_path, monkeypatch, bad):
    """给出的路径写错时，不能转去修改自动找到的另一个 Vivado。``None`` 表示空字符串。"""
    exe, _ = vivado
    install(exe)
    monkeypatch.setenv("VIVADO_PATH", exe)
    monkeypatch.setattr("vivado_mcp.doctor.probe_vmcp_server", lambda host, port: True)
    path = "" if bad is None else str(tmp_path / bad)
    home = tmp_path / "home"
    before = _snapshot(tmp_path)

    for action in (lambda: install(path, port=9998), lambda: uninstall(path)):
        with pytest.raises(FileNotFoundError, match="指定的 Vivado 路径"):
            action()

    report = run_doctor(path, port=9998, home=home, fix=True)
    assert report.exit_code == 2
    check = next(item for item in report.checks if item.id == "vivado_executable")
    assert check.status == "critical"
    assert "指定的 Vivado 路径" in check.message
    assert [(item.id, item.status) for item in report.fixes] == [("vivado_executable", "failed")]
    assert _snapshot(tmp_path) == before


def test_uninstall_exit_code_for_invalid_path(monkeypatch, tmp_path):
    code, _ = _run_cli(monkeypatch, "utf-8", "uninstall", str(tmp_path / "vivado.bat"))
    assert code == 1


def test_auto_detection_still_works_without_path(vivado, monkeypatch):
    exe, init_tcl = vivado
    monkeypatch.setenv("VIVADO_PATH", exe)
    install()
    assert _BEGIN_MARK in init_tcl.read_text(encoding="utf-8")
    uninstall()
    assert _BEGIN_MARK not in init_tcl.read_text(encoding="utf-8")


def test_unwritable_directory_fails_at_once(vivado, tmp_path, monkeypatch):
    """模拟 Windows 上没有写权限的安装目录：只试一次就提示，不能反复换文件名重试。

    ``tempfile`` 在 Windows 上把权限不足当成重名，会一直重试到 ``TMP_MAX`` 次。
    """
    exe, init_tcl = vivado
    attempts = []
    real_open = os.open

    def deny(path, *args, **kwargs):
        if str(path).endswith(".tmp"):
            attempts.append(path)
            raise PermissionError(13, "Access is denied", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", deny)
    windows_os = types.ModuleType("os")
    windows_os.__dict__.update({"O_TEMPORARY": 0, **os.__dict__, "name": "nt"})
    monkeypatch.setattr(tempfile, "_os", windows_os)
    monkeypatch.setattr(tempfile, "TMP_MAX", 50)

    with pytest.raises(PermissionError, match="无权限写入") as info:
        install(exe)

    assert _BEGIN_MARK in str(info.value)  # 附上可以手动追加的内容
    assert len(attempts) == 1
    assert not list(init_tcl.parent.iterdir())


@pytest.mark.skipif(os.name == "nt", reason="Windows 没有这种权限位")
def test_new_client_config_is_private(tmp_path):
    """客户端配置里可能有密钥，新建的文件只允许本人读写。"""
    config = tmp_path / ".claude.json"
    _fix_claude_config(config, None)
    assert stat.S_IMODE(config.stat().st_mode) == 0o600


def test_failed_write_leaves_no_temp_file(tmp_path, monkeypatch):
    def broken_fsync(fd):
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", broken_fsync)
    with pytest.raises(OSError, match="disk full"):
        _fix_claude_config(tmp_path / ".claude.json", None)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("port", [0, -1, 65536, 99999])
def test_install_rejects_port_out_of_range(vivado, monkeypatch, port):
    exe, init_tcl = vivado
    with pytest.raises(ValueError, match="1..65535"):
        install(exe, port=port)
    code, _ = _run_cli(monkeypatch, "utf-8", "install", exe, f"--port={port}")
    assert code == 2
    assert not init_tcl.exists()


def test_doctor_compares_whole_port_number(vivado, tmp_path, monkeypatch):
    """已装 9999 时，999 只是它的前缀，不能算已经配置好。"""
    monkeypatch.setattr("vivado_mcp.doctor.probe_vmcp_server", lambda host, port: True)
    exe, init_tcl = vivado
    install(exe, port=9999)
    home = tmp_path / "home"
    assert _init_tcl_status(exe, home, port=999) == "warn"
    assert _init_tcl_status(exe, home, port=9999) == "ok"

    # 用 Windows 记事本等工具存成 CRLF 以后仍然认得出来。
    init_tcl.write_bytes(init_tcl.read_bytes().replace(b"\n", b"\r\n"))
    assert _init_tcl_status(exe, home, port=9999) == "ok"
