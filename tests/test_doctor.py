"""``vivado-mcp doctor`` 成功、失败、降级和安全修复测试。"""

from __future__ import annotations

import contextlib
import inspect
import json
import os
import socket
import threading
from pathlib import Path

import pytest

from vivado_mcp import doctor
from vivado_mcp.install import _BEGIN_MARK, _build_injection_block
from vivado_mcp.tools.flow_tools import (
    generate_bitstream,
    run_implementation,
    run_synthesis,
)


def _fake_vivado(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "Xilinx" / "Vivado" / "2024.1"
    exe = root / "bin" / "vivado.bat"
    init_tcl = root / "scripts" / "Vivado_init.tcl"
    exe.parent.mkdir(parents=True)
    init_tcl.parent.mkdir(parents=True)
    exe.write_text("fake", encoding="utf-8")
    return exe, init_tcl


def _patch_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, probe: bool) -> Path:
    import vivado_mcp.install as install_module

    script = tmp_path / "vivado_mcp_server.tcl"
    script.write_text("# server", encoding="utf-8")
    monkeypatch.setattr(doctor, "_locate_server_script", lambda: script)
    monkeypatch.setattr(install_module, "_locate_server_script", lambda: script)
    monkeypatch.setattr(doctor, "probe_vmcp_server", lambda host, port: probe)
    monkeypatch.setattr(doctor, "_port_state", lambda host, port: "closed")
    monkeypatch.setattr(doctor, "__version__", "0.3.24")
    return script


def _write_valid_clients(home: Path, vivado_path: Path) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / ".claude.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "vivado": {
                        "command": "python",
                        "args": ["-m", "vivado_mcp"],
                        "env": {"VIVADO_PATH": str(vivado_path)},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    codex = home / ".codex" / "config.toml"
    codex.parent.mkdir()
    codex.write_text(
        '[mcp_servers.vivado]\ncommand = "python"\nargs = ["-m", "vivado_mcp"]\n'
        f"env = {{ VIVADO_PATH = '{vivado_path}' }}\n",
        encoding="utf-8",
    )


def _by_id(report: doctor.DoctorReport) -> dict[str, doctor.DoctorCheck]:
    return {item.id: item for item in report.checks}


@pytest.mark.skipif(doctor.tomllib is None, reason="Python 环境没有结构化 TOML 解析器")
def test_all_checks_success_and_stable_json(monkeypatch, tmp_path):
    exe, init_tcl = _fake_vivado(tmp_path)
    script = _patch_runtime(monkeypatch, tmp_path, probe=True)
    init_tcl.write_text(_build_injection_block(script, 9999), encoding="utf-8")
    home = tmp_path / "home"
    _write_valid_clients(home, exe)

    report = doctor.run_doctor(str(exe), home=home)

    assert report.exit_code == 0
    assert report.overall_status == "ok"
    assert [item.id for item in report.checks] == [
        "package_version",
        "vivado_executable",
        "vivado_init_tcl",
        "third_party_injection",
        "vivado_tcp_server",
        "mcp_claude_code",
        "mcp_codex",
    ]
    data = json.loads(doctor.format_report(report, as_json=True))
    assert set(data) == {
        "schema_version",
        "package_version",
        "overall_status",
        "exit_code",
        "checks",
        "fixes",
    }
    assert set(data["checks"][0]) == {
        "id",
        "status",
        "message",
        "fixable",
        "proposed_action",
        "evidence",
    }


def test_missing_vivado_degrades_dependent_checks(monkeypatch, tmp_path):
    _patch_runtime(monkeypatch, tmp_path, probe=False)
    monkeypatch.setattr(
        doctor, "find_vivado", lambda path=None: (_ for _ in ()).throw(FileNotFoundError("missing"))
    )
    monkeypatch.setattr(doctor, "find_installed_vivado", lambda: None)  # 本机可能真装了

    report = doctor.run_doctor(home=tmp_path / "home")
    checks = _by_id(report)

    assert report.exit_code == 2
    assert checks["vivado_executable"].status == "critical"
    assert checks["vivado_init_tcl"].status == "degraded"
    assert checks["third_party_injection"].status == "degraded"


@pytest.mark.parametrize(("reply", "status"), [
    (b"HTTP/1.1 400 Bad Request\r\n\r\n", "critical"),  # 别的程序
    (b"", "critical"),  # 收到不认识的内容就断开
    (None, "warn"),  # 不应答：可能是正在忙的 Vivado，不能说成被别的程序占用
])
def test_port_held_by_something_that_is_not_ready(tmp_path, monkeypatch, reply, status):
    exe, _ = _fake_vivado(tmp_path)
    accepted = []

    def serve(listener):
        with contextlib.suppress(OSError):
            while True:
                conn, _ = listener.accept()
                accepted.append(conn)
                if reply is not None:
                    conn.recv(1024)
                    conn.sendall(reply)
                    conn.close()

    with socket.create_server(("127.0.0.1", 0)) as listener:
        thread = threading.Thread(target=serve, args=(listener,), daemon=True)
        thread.start()
        port = listener.getsockname()[1]
        report = doctor.run_doctor(str(exe), port=port, home=tmp_path / "home")
    for conn in accepted:
        conn.close()

    check = _by_id(report)["vivado_tcp_server"]
    assert check.status == status
    assert check.evidence == {
        "host": "127.0.0.1", "port": port, "protocol_verified": False, "tcp_open": True,
    }


def test_third_party_injection_is_report_only(monkeypatch, tmp_path):
    exe, init_tcl = _fake_vivado(tmp_path)
    _patch_runtime(monkeypatch, tmp_path, probe=False)
    original = "# SynthPilot injection\nputs keep_me\n"
    init_tcl.write_text(original, encoding="utf-8")

    doctor.run_doctor(str(exe), fix=True, client="claude-code", home=tmp_path / "home")

    content = init_tcl.read_text(encoding="utf-8")
    assert "SynthPilot injection" in content
    assert "puts keep_me" in content
    assert _BEGIN_MARK in content


@pytest.mark.skipif(doctor.tomllib is None, reason="Python 环境没有结构化 TOML 解析器")
def test_fix_uses_install_and_atomic_client_writes(monkeypatch, tmp_path):
    exe, init_tcl = _fake_vivado(tmp_path)
    script = _patch_runtime(monkeypatch, tmp_path, probe=True)
    init_tcl.write_text("# user init\n", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    claude = home / ".claude.json"
    claude.write_text('{"theme": "dark"}\n', encoding="utf-8")
    codex = home / ".codex" / "config.toml"
    codex.parent.mkdir()
    codex.write_text('model = "example"\n', encoding="utf-8")

    report = doctor.run_doctor(str(exe), fix=True, home=home)

    assert {item.id for item in report.fixes if item.status == "applied"} == {
        "vivado_init_tcl",
        "mcp_claude_code",
        "mcp_codex",
    }
    assert _build_injection_block(script, 9999) in init_tcl.read_text(encoding="utf-8")
    assert json.loads(claude.read_text(encoding="utf-8"))["theme"] == "dark"
    assert (home / ".claude.json.vmcp_backup").read_text(encoding="utf-8") == '{"theme": "dark"}\n'
    assert doctor.tomllib.loads(codex.read_text(encoding="utf-8"))["model"] == "example"
    assert (home / ".codex" / "config.toml.vmcp_backup").read_text(
        encoding="utf-8"
    ) == 'model = "example"\n'
    assert not list(home.rglob("*.tmp"))


def test_fix_refuses_invalid_existing_entries(monkeypatch, tmp_path):
    exe, init_tcl = _fake_vivado(tmp_path)
    script = _patch_runtime(monkeypatch, tmp_path, probe=True)
    init_tcl.write_text(_build_injection_block(script, 9999), encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    claude = home / ".claude.json"
    original = '{"mcpServers":{"vivado":{"command":"other"}}}\n'
    claude.write_text(original, encoding="utf-8")
    _write_valid_clients(home, exe)
    claude.write_text(original, encoding="utf-8")

    report = doctor.run_doctor(str(exe), fix=True, client="claude-code", home=home)

    check = next(item for item in report.checks if item.id == "mcp_claude_code")
    assert check.status == "critical"
    assert not any(item.id == "mcp_claude_code" for item in report.fixes)
    assert claude.read_text(encoding="utf-8") == original


def _block(monkeypatch, name: str, error: OSError) -> None:
    """让名为 ``name`` 的文件读不到。"""
    # Python 3.14 的 is_file() 不经过 Path.stat，所以两个都要换掉
    for method in ("stat", "read_text"):
        def blocked(self, *args, _real=getattr(Path, method), **kwargs):
            if self.name == name:
                raise error
            return _real(self, *args, **kwargs)

        monkeypatch.setattr(Path, method, blocked)


@pytest.mark.skipif(doctor.tomllib is None, reason="Python 环境没有结构化 TOML 解析器")
@pytest.mark.parametrize(
    ("check_id", "blocked"),
    [("mcp_claude_code", ".claude.json"), ("mcp_codex", "config.toml")],
)
def test_inaccessible_client_config_does_not_abort_doctor(
    monkeypatch, tmp_path, check_id, blocked
):
    """实机遇到过 ~/.codex 是不受信任的装入点（WinError 448），doctor 整个退出。"""
    exe, _ = _fake_vivado(tmp_path)
    _patch_runtime(monkeypatch, tmp_path, probe=False)
    _block(monkeypatch, blocked, OSError("untrusted mount point"))

    report = doctor.run_doctor(str(exe), fix=True, home=tmp_path / "home")
    checks = {item.id: item for item in report.checks}

    assert len(checks) == 7
    assert checks[check_id].status == "degraded"
    assert "untrusted mount point" in checks[check_id].message
    assert check_id not in {item.id for item in report.fixes}


def test_default_run_is_strictly_read_only(monkeypatch, tmp_path):
    exe, init_tcl = _fake_vivado(tmp_path)
    _patch_runtime(monkeypatch, tmp_path, probe=False)
    init_tcl.write_text("# untouched\n", encoding="utf-8")
    home = tmp_path / "missing-home"

    doctor.run_doctor(str(exe), home=home)

    assert init_tcl.read_text(encoding="utf-8") == "# untouched\n"
    assert not home.exists()


def test_fix_failure_is_audited_and_rechecked(monkeypatch, tmp_path):
    exe, _ = _fake_vivado(tmp_path)
    _patch_runtime(monkeypatch, tmp_path, probe=True)
    monkeypatch.setattr(
        doctor, "_fix_claude_config", lambda *args: (_ for _ in ()).throw(OSError("denied"))
    )

    report = doctor.run_doctor(str(exe), fix=True, client="claude-code", home=tmp_path / "home")

    assert report.exit_code == 2
    assert any(item.id == "mcp_claude_code" and item.status == "failed" for item in report.fixes)


def test_python310_without_toml_parser_degrades_codex_check(monkeypatch, tmp_path):
    exe, _ = _fake_vivado(tmp_path)
    _patch_runtime(monkeypatch, tmp_path, probe=True)
    monkeypatch.setattr(doctor, "tomllib", None)
    monkeypatch.setattr(doctor, "_TOML_DECODE_ERRORS", ())

    report = doctor.run_doctor(str(exe), fix=True, client="codex", home=tmp_path / "home")
    codex_check = next(item for item in report.checks if item.id == "mcp_codex")

    assert codex_check.status == "degraded"
    assert codex_check.fixable is False
    assert not any(item.id == "mcp_codex" for item in report.fixes)
    assert not (tmp_path / "home" / ".codex").exists()


def test_invalid_port_rejected(tmp_path):
    with pytest.raises(ValueError, match="1..65535"):
        doctor.run_doctor(port=0, home=tmp_path)


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ({"command": "vivado-mcp", "args": []}, True),
        ({"command": "vivado-mcp", "args": ["serve"]}, True),
        ({"command": "python", "args": ["-m", "vivado_mcp"]}, True),
        ({"command": "python", "args": ["-m", "vivado_mcp", "serve"]}, True),
        ({"command": "python", "args": ["-m", "vivado_mcp", "doctor"]}, False),
        ({"command": "python", "args": ["-m", "vivado_mcp", "uninstall"]}, False),
        (
            {"command": "python", "args": ["-c", "print(1)", "-m", "vivado_mcp"]},
            False,
        ),
    ],
)
def test_server_entry_requires_exact_serve_argv(entry, expected):
    assert doctor._valid_server_entry(entry) is expected


def test_client_fix_refuses_concurrent_config_change(monkeypatch, tmp_path):
    exe, init_tcl = _fake_vivado(tmp_path)
    script = _patch_runtime(monkeypatch, tmp_path, probe=True)
    init_tcl.write_text(_build_injection_block(script, 9999), encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    claude = home / ".claude.json"
    claude.write_text('{"theme": "dark"}\n', encoding="utf-8")
    concurrent = '{"theme": "light", "concurrent": true}\n'
    real_atomic_write = doctor._atomic_write_with_backup

    def mutate_before_cas(path, text, *, expected_bytes):
        path.write_text(concurrent, encoding="utf-8")
        return real_atomic_write(path, text, expected_bytes=expected_bytes)

    monkeypatch.setattr(doctor, "_atomic_write_with_backup", mutate_before_cas)

    report = doctor.run_doctor(str(exe), fix=True, client="claude-code", home=home)

    assert claude.read_text(encoding="utf-8") == concurrent
    assert any(
        item.id == "mcp_claude_code"
        and item.status == "failed"
        and "发生变化" in item.message
        for item in report.fixes
    )


def test_install_uses_same_directory_fsync_replace_and_backup(monkeypatch, tmp_path):
    import vivado_mcp.install as install_module

    exe, init_tcl = _fake_vivado(tmp_path)
    server_script = tmp_path / "server.tcl"
    server_script.write_text("# server", encoding="utf-8")
    original = "# user init\n"
    init_tcl.write_text(original, encoding="utf-8")
    real_fsync = os.fsync
    real_replace = os.replace
    calls = {"fsync": 0, "replace": 0}

    def spy_fsync(fd):
        calls["fsync"] += 1
        return real_fsync(fd)

    def spy_replace(source, target):
        source_path = Path(source)
        target_path = Path(target)
        assert source_path.parent == target_path.parent == init_tcl.parent
        assert target_path.read_text(encoding="utf-8") == original
        calls["replace"] += 1
        return real_replace(source, target)

    monkeypatch.setattr(install_module, "_locate_server_script", lambda: server_script)
    monkeypatch.setattr(install_module.os, "fsync", spy_fsync)
    monkeypatch.setattr(install_module.os, "replace", spy_replace)

    install_module.install(str(exe), port=9999)

    assert calls == {"fsync": 1, "replace": 1}
    assert _BEGIN_MARK in init_tcl.read_text(encoding="utf-8")
    assert init_tcl.with_suffix(".tcl.vmcp_backup").read_text(encoding="utf-8") == original
    assert not list(init_tcl.parent.glob(f".{init_tcl.name}.*.tmp"))


ENTRY = {"command": "python", "args": ["-m", "vivado_mcp"]}
CONFIGS = {"mcp_claude_code": ".claude.json", "mcp_codex": ".codex/config.toml"}


@pytest.fixture
def setup(monkeypatch, tmp_path):
    """装好启动脚本的假 Vivado，自动查找找不到它；返回 ``(可执行文件, 主目录)``。"""
    exe, init_tcl = _fake_vivado(tmp_path)
    script = _patch_runtime(monkeypatch, tmp_path, probe=False)
    init_tcl.write_text(_build_injection_block(script, 9999), encoding="utf-8")
    monkeypatch.delenv("VIVADO_PATH", raising=False)
    monkeypatch.setattr(doctor, "find_installed_vivado", lambda: None)
    monkeypatch.setattr("vivado_mcp.config.find_installed_vivado", lambda: None)
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    return exe, home


def _env_path(home: Path, check_id: str) -> str:
    text = (home / CONFIGS[check_id]).read_text(encoding="utf-8")
    if check_id == "mcp_codex":
        return doctor.tomllib.loads(text)["mcp_servers"]["vivado"]["env"]["VIVADO_PATH"]
    return json.loads(text)["mcpServers"]["vivado"]["env"]["VIVADO_PATH"]


def test_first_run_ends_with_ready_to_use(setup):
    """第一次装完时 Vivado 没有打开，这不是问题，结尾不能是警告。"""
    exe, home = setup
    report = doctor.run_doctor(str(exe), fix=True, home=home)
    assert (report.overall_status, report.exit_code) == ("ok", 0)
    text = doctor.format_report(report)
    assert str(home / ".claude.json") in text  # 写明改了哪些文件
    # README 写着“最后一行出现‘可以使用了’就说明装好了”
    assert text.splitlines()[-1].startswith("可以使用了。请重启 AI 助手")
    assert text.splitlines()[-2].startswith("Ready. Restart")
    assert "怎么办" not in text

    again = doctor.format_report(doctor.run_doctor(str(exe), home=home))
    assert again.splitlines()[-1].startswith("可以使用了。")
    assert "重启" not in again


def test_vivado_not_found_changes_nothing_then_recovers(setup):
    """以前第一次没找到 Vivado 也会写配置，之后补上路径也不再更新，却显示正常。"""
    exe, home = setup
    report = doctor.run_doctor(fix=True, home=home)
    assert report.exit_code == 2
    assert [item.status for item in report.fixes] == ["failed"]
    assert not [p for p in home.rglob("*") if p.is_file()]
    text = doctor.format_report(report)
    assert "doctor --fix <Vivado 的版本目录>" in text
    assert "还有 3 个问题" in text and "3 problems left" in text
    # 单独处理客户端配置没有用，不能让用户去运行会再次失败的命令
    assert text.count("先处理上面的 Vivado") == 2
    assert "可以使用了" not in text

    assert doctor.run_doctor(str(exe), fix=True, home=home).exit_code == 0
    for check_id in CONFIGS:
        assert Path(_env_path(home, check_id)) == exe


@pytest.mark.parametrize("env", [None, {}, {"KEEP": "1"}, {"VIVADO_PATH": "D:/gone/vivado.bat"}])
@pytest.mark.parametrize("check_id", CONFIGS)
def test_missing_or_wrong_path_in_config_is_repaired(setup, check_id, env):
    exe, home = setup
    path = home / CONFIGS[check_id]
    entry = ENTRY if env is None else {**ENTRY, "env": env}
    if check_id == "mcp_codex":
        lines = ["[mcp_servers.vivado]", 'command = "python"', 'args = ["-m", "vivado_mcp"]']
        if env is not None:
            lines += ["[mcp_servers.vivado.env]", *(f'{k} = "{v}"' for k, v in env.items())]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    else:
        path.write_text(json.dumps({"mcpServers": {"vivado": entry}}), encoding="utf-8")
    before = path.read_bytes()

    check = _by_id(doctor.run_doctor(str(exe), home=home))[check_id]
    assert (check.status, check.fixable) == ("warn", True)
    assert path.read_bytes() == before  # 不加 --fix 时只报告

    report = doctor.run_doctor(str(exe), fix=True, home=home)
    assert _by_id(report)[check_id].status == "ok"
    assert Path(_env_path(home, check_id)) == exe
    if env and "KEEP" in env:
        assert "KEEP" in path.read_text(encoding="utf-8")
    backup = path.with_suffix(path.suffix + ".vmcp_backup")
    assert backup.read_bytes() == before
    assert str(backup) in next(item.message for item in report.fixes if item.id == check_id)


def test_valid_path_in_config_is_kept(setup, tmp_path):
    """配置里写的是另一个装好的版本时，不替用户改，只说明不一致。"""
    exe, home = setup
    other = tmp_path / "Vivado" / "2019.1" / "bin" / "vivado.bat"
    other.parent.mkdir(parents=True)
    other.write_text("", encoding="utf-8")
    _write_valid = json.dumps(
        {"mcpServers": {"vivado": {**ENTRY, "env": {"VIVADO_PATH": str(other)}}}}
    )
    (home / ".claude.json").write_text(_write_valid, encoding="utf-8")

    report = doctor.run_doctor(str(exe), fix=True, client="claude-code", home=home)
    check = _by_id(report)["mcp_claude_code"]
    assert check.status == "ok" and str(other) in check.message
    assert (home / ".claude.json").read_text(encoding="utf-8") == _write_valid

    # 没有指定路径时，检查 AI 助手实际会用的那个
    report = doctor.run_doctor(home=home)
    assert Path(_by_id(report)["vivado_executable"].evidence["path"]) == other


def test_path_not_required_when_vivado_is_found_anyway(setup, monkeypatch):
    exe, home = setup
    monkeypatch.setattr(doctor, "find_installed_vivado", lambda: str(exe))
    (home / ".claude.json").write_text(
        json.dumps({"mcpServers": {"vivado": ENTRY}}), encoding="utf-8"
    )
    report = doctor.run_doctor(str(exe), home=home)
    assert _by_id(report)["mcp_claude_code"].status == "ok"
    assert _by_id(report)["mcp_codex"].status == "ok"  # 只用一个客户端不算问题
    assert report.exit_code == 0


TOML_HEAD = """# 我的配置 "VIVADO_PATH = 'x'"
model = "gpt" # 行尾注释

[mcp_servers.other]
command = "node"
env = { VIVADO_PATH = "D:/gone/vivado.bat" }

[mcp_servers.other-env]
command = "node"
"""


@pytest.mark.skipif(doctor.tomllib is None, reason="Python 环境没有结构化 TOML 解析器")
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("body", [
    "",
    "env = {}\n",
    'env = { A = "1" } # 保留\n',
    'env = { A = "1", VIVADO_PATH = "D:/gone/vivado.bat" } # 保留\n',
    "\n[mcp_servers.vivado.env] # 保留\nVIVADO_PATH = 'D:\\gone\\vivado.bat' # 保留\n",
    '\n[ mcp_servers . "vivado" . env ]\nA = "1"\n\n[after]\nx = 1',
])
def test_codex_edit_touches_only_our_value(setup, body, newline):
    """标准库不能写 TOML，只能改文字：注释、换行和其他条目（哪怕值相同）都要原样保留。"""
    exe, home = setup
    path = home / ".codex" / "config.toml"
    original = (
        TOML_HEAD
        + '\n[mcp_servers.vivado]\ncommand = "python"\nargs = ["-m", "vivado_mcp"]\n'
        + body
    ).replace("\n", newline)
    path.write_bytes(original.encode("utf-8"))

    report = doctor.run_doctor(str(exe), fix=True, client="codex", home=home)

    assert _by_id(report)["mcp_codex"].status == "ok"
    text = path.read_bytes().decode("utf-8")
    assert text.startswith(TOML_HEAD.replace("\n", newline))
    assert text.count("# 保留") == original.count("# 保留")
    assert newline == "\n" or "\n" not in text.replace("\r\n", "")
    expected = doctor.tomllib.loads(original)
    expected["mcp_servers"]["vivado"].setdefault("env", {})["VIVADO_PATH"] = exe.as_posix()
    assert doctor.tomllib.loads(text) == expected


@pytest.mark.skipif(doctor.tomllib is None, reason="Python 环境没有结构化 TOML 解析器")
def test_codex_layout_that_cannot_be_edited_safely_is_left_alone(setup):
    exe, home = setup
    path = home / ".codex" / "config.toml"
    original = (
        'mcp_servers = { vivado = { command = "python", args = ["-m", "vivado_mcp"] } }\n'
    )
    path.write_text(original, encoding="utf-8")
    report = doctor.run_doctor(str(exe), fix=True, client="codex", home=home)
    assert "手动" in next(item.message for item in report.fixes if item.id == "mcp_codex")
    assert path.read_text(encoding="utf-8") == original


def test_claude_edit_keeps_other_settings_and_newlines(setup):
    exe, home = setup
    path = home / ".claude.json"
    data = {
        "名称": "中文",
        "mcpServers": {"other": {"command": "node", "env": {"VIVADO_PATH": "x"}}, "v": ENTRY},
    }
    path.write_bytes(json.dumps(data, ensure_ascii=False, indent=2).replace("\n", "\r\n").encode())
    doctor.run_doctor(str(exe), fix=True, client="claude-code", home=home)
    raw = path.read_bytes()
    assert b"\n" not in raw.replace(b"\r\n", b"")
    data["mcpServers"]["v"] = {**ENTRY, "env": {"VIVADO_PATH": exe.as_posix()}}
    assert json.loads(raw) == data


def test_later_change_gets_its_own_backup(setup):
    """已经有一份旧备份时，不能覆盖它，也不能说它就是这次修改前的内容。"""
    exe, home = setup
    path, first = home / ".claude.json", home / ".claude.json.vmcp_backup"
    first.write_text("{}", encoding="utf-8")
    path.write_text(json.dumps({"mcpServers": {"vivado": ENTRY}}), encoding="utf-8")
    before = path.read_bytes()
    report = doctor.run_doctor(str(exe), fix=True, client="claude-code", home=home)
    second = home / ".claude.json.vmcp_backup2"
    assert first.read_text(encoding="utf-8") == "{}"
    assert second.read_bytes() == before
    assert str(second) in report.fixes[0].message


@pytest.mark.skipif(doctor.tomllib is None, reason="Python 环境没有结构化 TOML 解析器")
def test_codex_timeout_covers_the_longest_default_wait(setup):
    """Codex 官方文档的默认上限是 60 秒。新条目写足时间，已有条目只提示。"""
    exe, home = setup
    doctor.run_doctor(str(exe), fix=True, client="codex", home=home)
    path = home / ".codex" / "config.toml"
    written = doctor.tomllib.loads(path.read_text(encoding="utf-8"))["mcp_servers"]["vivado"]
    longest = max(
        inspect.signature(tool).parameters["timeout_minutes"].default
        for tool in (run_synthesis, run_implementation, generate_bitstream)
    )
    # 等待之外还有启动 run（60 秒）、打开结果（120 秒）和几次查询
    assert written["tool_timeout_sec"] >= longest * 60 + 300

    _write_codex = path.read_text(encoding="utf-8").replace("tool_timeout_sec", "# x")
    path.write_text(_write_codex, encoding="utf-8")
    report = doctor.run_doctor(str(exe), fix=True, client="codex", home=home)
    check = _by_id(report)["mcp_codex"]
    assert check.status == "ok" and "tool_timeout_sec" in check.message
    assert path.read_text(encoding="utf-8") == _write_codex


@pytest.mark.parametrize("name", [
    "python3.12", "python3.12.exe", "/usr/bin/python3", "python", "py.exe",
])
def test_versioned_interpreter_is_recognized(name):
    """python3.12 -m vivado_mcp doctor --fix 写入的就是 python3.12，不能判成配置有错。"""
    assert doctor._valid_server_entry({**ENTRY, "command": name})
    assert not doctor._valid_server_entry({**ENTRY, "command": name.replace("py", "xpy")})


class TestVivadoPathVariable:
    def test_wrong_value_is_a_warning_not_ok(self, setup, monkeypatch):
        """以前悄悄换成别的版本，自检仍显示正常，--json 和 --report 里也看不出来。"""
        exe, home = setup
        monkeypatch.setenv("VIVADO_PATH", "D:/typo/vivado.bat")
        monkeypatch.setattr(doctor, "find_installed_vivado", lambda: str(exe))
        check = _by_id(doctor.run_doctor(home=home))["vivado_executable"]
        assert check.status == "warn"
        assert "D:/typo/vivado.bat" in check.message and "2024.1" in check.message

    def test_wrong_value_and_nothing_found(self, setup, monkeypatch):
        monkeypatch.setenv("VIVADO_PATH", "D:/typo/vivado.bat")
        check = _by_id(doctor.run_doctor(home=setup[1]))["vivado_executable"]
        assert check.status == "critical" and "D:/typo/vivado.bat" in check.message

    def test_explicit_path_is_used_instead(self, setup, monkeypatch):
        monkeypatch.setenv("VIVADO_PATH", "D:/typo/vivado.bat")
        check = _by_id(doctor.run_doctor(str(setup[0]), home=setup[1]))["vivado_executable"]
        assert check.status == "ok"


def test_existing_port_is_kept_when_not_given(setup):
    """升级后再运行 doctor --fix，不能把之前换过的端口改回 9999。"""
    exe, home = setup
    init_tcl = exe.parent.parent / "scripts" / "Vivado_init.tcl"
    text = init_tcl.read_text(encoding="utf-8")
    init_tcl.write_text(text.replace("9999", "9998"), encoding="utf-8")
    script = _by_id(doctor.run_doctor(str(exe), home=home))["vivado_init_tcl"]
    assert script.evidence["port"] == 9998
    # 让启动脚本过期，确认更新时也沿用
    stale = init_tcl.read_text(encoding="utf-8").replace("vivado_mcp_server.tcl", "old.tcl")
    init_tcl.write_text(stale, encoding="utf-8")

    report = doctor.run_doctor(str(exe), fix=True, home=home)

    assert report.exit_code == 0
    assert "set ::VMCP_PORT_PREF 9998\n" in init_tcl.read_text(encoding="utf-8")
    assert _by_id(report)["vivado_tcp_server"].evidence["port"] == 9998
    assert "9998" in _by_id(report)["vivado_init_tcl"].message  # 用户要告诉 AI 这个端口


def test_suggested_command_names_the_vivado_that_was_checked(setup):
    """装在别处时，不带路径再运行会找不到，或者改到另一个版本。"""
    exe, home = setup
    text = doctor.format_report(doctor.run_doctor(str(exe), home=home))
    assert f'vivado-mcp doctor --fix "{exe.as_posix()}"' in text


@pytest.mark.parametrize("check_id", CONFIGS)
def test_broken_config_file_is_named_and_left_alone(setup, check_id):
    exe, home = setup
    path = home / CONFIGS[check_id]
    path.write_text("{ broken", encoding="utf-8")
    report = doctor.run_doctor(str(exe), fix=True, home=home)
    check = _by_id(report)[check_id]
    if doctor.tomllib is not None or check_id == "mcp_claude_code":
        assert check.status == "critical" and str(path) in check.proposed_action
    assert path.read_text(encoding="utf-8") == "{ broken"


@pytest.mark.parametrize(("content", "vendor"), [
    ("## 此文件由 SynthPilot 注入，已由用户清理。\n## 备份: init.tcl.synthpilot_backup\n", None),
    ("  # mcp_stop_server\nputs keep_me\n", None),
    ('# begin\nproc mcp_stop_server {} {\n    puts "SynthPilot: Stopped"\n}\n', "SynthPilot"),
    ("source C:/synthpilot/tcl_server.tcl\n", "SynthPilot"),
    ("mcp_stop_server\n", "未知 MCP 产品"),
])
def test_only_active_code_counts_as_another_product(content, vendor):
    """卸载后留下的说明只是注释,不会占用端口。"""
    assert doctor._has_other_vendor_injection(content) == vendor


@pytest.mark.skipif(doctor.tomllib is None, reason="Python 环境没有结构化 TOML 解析器")
@pytest.mark.parametrize("check_id", CONFIGS)
@pytest.mark.parametrize("winerror", [448, None])
def test_unreadable_config_is_not_called_wrong(setup, monkeypatch, check_id, winerror):
    """从 SSH 运行时读不到目录链接里的配置。文件没有错，不能叫用户去改。"""
    exe, home = setup
    doctor.run_doctor(str(exe), fix=True, home=home)
    error = PermissionError(13, "Permission denied")
    if winerror:
        error = OSError(22, "无法遍历该路径，因为它包含不受信任的装入点")
        error.winerror = winerror
    _block(monkeypatch, Path(CONFIGS[check_id]).name, error)

    report = doctor.run_doctor(str(exe), home=home)
    check = _by_id(report)[check_id]
    text = doctor.format_report(report)
    assert check.status == "degraded" and "读不到" in check.message
    assert "改正" not in text
    assert ("自己的终端" if winerror else "权限") in check.proposed_action
    # 别的都正常：没有发现问题，但也不能说全部检查过了
    assert (report.overall_status, report.exit_code) == ("warning", 1)
    assert "问题需要处理" not in text and "没能检查" in text.splitlines()[-1]


@pytest.mark.skipif(doctor.tomllib is None, reason="Python 环境没有结构化 TOML 解析器")
@pytest.mark.parametrize("check_id", CONFIGS)
def test_broken_config_still_asks_to_correct_it(setup, check_id):
    exe, home = setup
    (home / CONFIGS[check_id]).write_text("[[[", encoding="utf-8")
    report = doctor.run_doctor(str(exe), home=home)
    check = _by_id(report)[check_id]
    assert check.status == "critical" and "内容有错误" in check.message
    assert "改正错误" in check.proposed_action
    assert report.exit_code == 2


def test_unreadable_startup_script_uses_the_same_advice(setup, monkeypatch):
    exe, home = setup
    error = OSError(22, "不受信任的装入点")
    error.winerror = 448
    _block(monkeypatch, "Vivado_init.tcl", error)
    check = _by_id(doctor.run_doctor(str(exe), home=home))["vivado_init_tcl"]
    assert check.status == "critical" and "自己的终端" in check.proposed_action
