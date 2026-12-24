"""``vivado-mcp doctor --report`` 测试：内容完整、隐去个人信息、命令行行为。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from vivado_mcp import __main__ as cli
from vivado_mcp import doctor, issue_report
from vivado_mcp.doctor import DoctorCheck, DoctorReport
from vivado_mcp.issue_report import build_issue_report, redact

HOME = Path("/data/profiles/alice")


def _check(check_id: str, status: str, message: str, **evidence) -> DoctorCheck:
    return DoctorCheck(check_id, status, message, False, None, evidence)


def _report(*checks: DoctorCheck) -> DoctorReport:
    return DoctorReport(1, "9.9.9", "warning", 1, list(checks), [])


def _build(tmp_path: Path, *checks: DoctorCheck) -> str:
    return build_issue_report(
        _report(*checks), log_dir=tmp_path, home=HOME, hostname="LAB-PC-07"
    )


def _write_log(path: Path, text: str, mtime: int) -> None:
    path.write_bytes(text.encode("utf-8"))
    os.utime(path, (mtime, mtime))


class TestRedact:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("C:\\Users\\NJ\\AppData\\x.log", "C:\\Users\\<user>\\AppData\\x.log"),
            ("C:/Users/John Smith/a.tcl", "C:/Users/<user>/a.tcl"),
            ("C:\\\\Users\\\\张三\\\\a", "C:\\\\Users\\\\<user>\\\\a"),
            ("C:/Users/ADMINI~1/Temp", "C:/Users/<user>/Temp"),
            ("cd /home/bob", "cd /home/<user>"),
            ("C:/Users/NJ and D:/work", "C:/Users/<user> and D:/work"),
        ],
    )
    def test_user_directories(self, raw, expected):
        assert redact(raw, home=HOME, hostname="") == expected

    def test_home_outside_users_directory(self):
        text = "a /data/profiles/alice/x b \\data\\profiles\\Alice\\y"
        assert redact(text, home=HOME, hostname="") == "a ~/x b ~\\y"

    def test_home_does_not_match_longer_sibling(self):
        text = "/data/profiles/alice2/x"
        assert redact(text, home=HOME, hostname="") == text

    def test_windows_home_on_another_drive(self):
        home = Path("E:/profiles/alice")
        assert redact("E:\\profiles\\alice\\x", home=home, hostname="") == "~\\x"

    def test_hostname_and_license_server(self):
        text = "# Running On        :OTHER-HOST\n# Platform :Win\nlab-pc-07 2100@lic.corp.local"
        assert redact(text, home=HOME, hostname="LAB-PC-07") == (
            "# Running On        :<host>\n# Platform :Win\n<host> 2100@<host>"
        )

    def test_empty_running_on_keeps_next_line(self):
        text = "# Running On        :\n# Platform :Win"
        assert redact(text, home=HOME, hostname="") == text

    def test_project_paths_are_kept(self):
        text = "D:/work/uart/uart.runs/impl_1"
        assert redact(text, home=HOME, hostname="LAB-PC-07") == text


class TestBuildReport:
    def test_environment_and_checks(self, tmp_path):
        text = _build(
            tmp_path,
            _check("vivado_executable", "ok", "已找到", path="D:/X/vivado.bat", version="2019.1"),
            _check("vivado_init_tcl", "warn", "第一行\n第二行 a|b"),
        )
        assert "| vivado-mcp | 9.9.9 |" in text
        assert "| Vivado | 2019.1（D:/X/vivado.bat） |" in text
        assert "| warn | vivado_init_tcl | 第一行 第二行 a\\|b |" in text
        assert "### 自检结果：warning" in text

    def test_missing_vivado(self, tmp_path):
        text = _build(tmp_path, _check("vivado_executable", "critical", "未找到 Vivado"))
        assert "| Vivado | 未找到 |" in text

    @pytest.mark.parametrize("sub", ["", "missing"])
    def test_no_logs(self, tmp_path, sub):
        assert "没有找到启动日志" in _build(tmp_path / sub)

    def test_latest_launch_only(self, tmp_path):
        _write_log(tmp_path / "vivado_a_1.log", "old vivado", 100)
        _write_log(tmp_path / "vivado_a_1.launcher.log", "old launcher", 100)
        _write_log(tmp_path / "vivado_b_2.log", "new vivado", 200)
        _write_log(tmp_path / "vivado_b_2.launcher.log", "", 150)
        text = _build(tmp_path)
        assert "new vivado" in text
        assert "**启动器日志**：空文件" in text
        assert "old" not in text

    def test_launcher_failed_before_vivado_log(self, tmp_path):
        """启动器先失败时 Vivado 日志不存在，这本身就是线索，要写出来。"""
        _write_log(tmp_path / "vivado_a_1.launcher.log", "xv_common.dll missing", 100)
        text = _build(tmp_path)
        assert "**Vivado 日志**：没有生成" in text
        assert "xv_common.dll missing" in text

    def test_log_is_redacted_and_cannot_break_out_of_fence(self, tmp_path):
        log = "```\nLAB-PC-07 /data/profiles/alice/p.xpr\n```"
        _write_log(tmp_path / "vivado_a_1.log", log, 100)
        text = _build(tmp_path)
        assert "````text\n```\n<host> ~/p.xpr\n```\n````" in text
        assert "alice" not in text

    def test_crlf_log_is_normalized(self, tmp_path):
        _write_log(tmp_path / "vivado_a_1.log", "one\r\ntwo\r\n", 100)
        text = _build(tmp_path)
        assert "one\ntwo\n" in text
        assert "\r" not in text

    def test_unreadable_log_does_not_abort_report(self, tmp_path, monkeypatch):
        launcher = tmp_path / "vivado_a_1.launcher.log"
        _write_log(launcher, "x", 100)
        real_stat = Path.stat

        def stat(self, **kwargs):
            if self.name == "vivado_a_1.log":
                raise PermissionError("denied")
            return real_stat(self, **kwargs)

        monkeypatch.setattr(Path, "stat", stat)
        assert "**Vivado 日志**：读取失败（denied）" in _build(tmp_path)

    def test_long_log_is_bounded(self, tmp_path):
        _write_log(tmp_path / "vivado_a_1.log", "x" * 50_000 + "END", 100)
        text = _build(tmp_path)
        assert "END" in text
        assert len(text) < issue_report._LOG_TAIL_CHARS + 2000


class TestCli:
    @pytest.fixture(autouse=True)
    def _fake_doctor(self, monkeypatch, tmp_path):
        monkeypatch.setenv("VIVADO_MCP_LOG_DIR", str(tmp_path))
        self.calls = []

        def fake(**kwargs):
            self.calls.append(kwargs)
            return _report(_check("vivado_executable", "critical", "未找到"))

        monkeypatch.setattr(doctor, "run_doctor", fake)

    def test_report_succeeds_even_when_environment_is_broken(self, monkeypatch, capsys):
        monkeypatch.setattr(sys, "argv", ["vivado-mcp", "doctor", "--report"])
        cli.main()
        out, err = capsys.readouterr()
        assert out.startswith("### 环境")
        assert "发出去之前请看一眼" in err
        assert self.calls[0]["fix"] is False

    @pytest.mark.parametrize("other", ["--fix", "--json"])
    def test_report_rejects_other_modes(self, monkeypatch, capsys, other):
        monkeypatch.setattr(sys, "argv", ["vivado-mcp", "doctor", "--report", other])
        with pytest.raises(SystemExit) as info:
            cli.main()
        assert info.value.code == 2
        assert self.calls == []
