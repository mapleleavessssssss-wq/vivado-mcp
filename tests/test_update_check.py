"""检查新版本:用本机的假 GitHub 测试,不访问外网。"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from vivado_mcp import doctor, issue_report, update_check


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setenv("VIVADO_MCP_UPDATE_CHECK", "1")
    monkeypatch.setattr(update_check, "_thread", None)
    monkeypatch.setattr(update_check, "_latest", None)
    monkeypatch.setattr(update_check, "_notified", False)
    for module in (update_check, doctor):
        monkeypatch.setattr(module, "__version__", "0.3.31")


@pytest.fixture
def github(monkeypatch):
    """假的发布页。``target`` 是 latest 跳转到的位置,``None`` 表示返回 500。"""
    state = SimpleNamespace(target="/tag/v0.3.32", requests=[])

    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            state.requests.append((self.command, self.path, dict(self.headers)))
            if state.target is None:
                self.send_response(500)
            else:
                self.send_response(302)
                self.send_header("Location", update_check.RELEASES_URL + state.target)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_HEAD = _reply

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setattr(
        update_check, "RELEASES_URL", f"http://127.0.0.1:{server.server_port}/releases"
    )
    yield state
    server.shutdown()
    server.server_close()


def _check() -> str | None:
    update_check.start()
    return update_check.latest_version(wait=10)


def test_reads_the_version_from_the_redirect(github):
    assert _check() == "0.3.32"
    # 国内访问很慢,只发一次请求,不打开跳转后的页面
    ((method, path, headers),) = github.requests
    assert (method, path) == ("HEAD", "/releases/latest")
    # 不能带上版本、系统这些信息
    assert headers["User-Agent"] == "vivado-mcp"


def test_checks_only_once(github):
    _check()
    count = len(github.requests)
    _check()
    assert len(github.requests) == count


@pytest.mark.parametrize("target", [
    None, "", "/login", "/tag/nightly", "/tag/v1.2.3; rm -rf",
])
def test_unexpected_answers_are_ignored(github, target):
    github.target = target
    assert _check() is None
    assert update_check.session_notice() == ""


@pytest.mark.parametrize("value", ["0", "false", "No", " off "])
def test_can_be_turned_off(github, monkeypatch, value):
    monkeypatch.setenv("VIVADO_MCP_UPDATE_CHECK", value)
    assert _check() is None and github.requests == []


def test_source_tree_without_version_is_not_checked(github, monkeypatch):
    monkeypatch.setattr(update_check, "__version__", "unknown")
    assert _check() is None and github.requests == []


@pytest.mark.parametrize(("latest", "current", "newer"), [
    ("0.3.32", "0.3.31", True), ("0.3.100", "0.3.31", True), ("1.0.0", "0.9.9", True),
    ("0.3.31", "0.3.31", False), ("0.3.9", "0.3.31", False), ("0.3.31", "0.3.32.dev1", False),
    (None, "0.3.31", False), ("0.3.32", "unknown", False),
])
def test_versions_are_compared_as_numbers(monkeypatch, latest, current, newer):
    monkeypatch.setattr(update_check, "__version__", current)
    assert update_check.is_newer(latest) is newer


def test_a_slow_network_does_not_block(monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(update_check, "_fetch_latest", lambda: release.wait(10) and "0.3.32")
    started = time.monotonic()
    update_check.start()
    assert update_check.session_notice() == ""
    assert update_check.latest_version(wait=0.05) is None
    assert time.monotonic() - started < 2
    release.set()
    assert update_check.latest_version(wait=10) == "0.3.32"
    # 第一次没赶上,之后再提示
    assert "0.3.32" in update_check.session_notice()


async def test_start_session_mentions_it_once(monkeypatch):
    from vivado_mcp.tools import session_tools

    monkeypatch.setattr(update_check, "_latest", "0.3.32")
    session = SimpleNamespace(status_dict=lambda: {
        "mode": "tcl", "vivado_path": "/v", "state": "ready", "cwd": "/tmp",
    })
    manager = SimpleNamespace(start_session=AsyncMock(return_value=(session, "banner")))
    with patch.object(session_tools, "_get_manager", return_value=manager):
        first = await session_tools.start_session()
        second = await session_tools.start_session()
    assert "有新版本 0.3.32" in first and "不要自行更新" in first and "/tag/v0.3.32" in first
    assert "新版本" not in second


@pytest.mark.parametrize(("prefix", "editable", "pip", "expected"), [
    ("/usr", False, True, "/py -m pip install -U vivado-mcp"),
    ("/home/u/env", False, False, "uv pip install --python /py -U vivado-mcp"),
    ("/home/u/src/.venv", True, True, "git pull 和 /py -m pip install -e ."),
    ("/home/u/.local/share/uv/tools/vivado-mcp", False, False, "uv tool upgrade vivado-mcp"),
    ("/home/u/.local/share/pipx/venvs/vivado-mcp", False, True, "pipx upgrade vivado-mcp"),
    ("/home/u/.cache/uv/archive-v0/abc", False, False, "vivado-mcp@latest"),
])
def test_steps_match_the_installation(monkeypatch, prefix, editable, pip, expected):
    monkeypatch.setattr(update_check.sys, "prefix", prefix)
    monkeypatch.setattr(update_check.sys, "executable", "/py")
    monkeypatch.setattr(update_check, "_is_editable", lambda: editable)
    monkeypatch.setattr(update_check.importlib.util, "find_spec", lambda _n: pip or None)
    steps = update_check.upgrade_steps()
    assert expected in steps and "doctor --fix" in steps and "重启 Vivado" in steps


@pytest.mark.parametrize(("prefix", "editable", "command"), [
    # 装在虚拟环境里时,vivado-mcp 命令通常不在 PATH 里
    ("/home/u/env", False, "/py -m vivado_mcp doctor --fix"),
    ("/home/u/src/.venv", True, "/py -m vivado_mcp doctor --fix"),
    # uvx 不会安装 vivado-mcp 命令
    ("/home/u/.cache/uv/archive-v0/abc", False, "uvx vivado-mcp@latest doctor --fix"),
    ("/home/u/.local/share/pipx/venvs/vivado-mcp", False, "运行 vivado-mcp doctor --fix"),
])
def test_second_step_can_be_run_as_written(monkeypatch, prefix, editable, command):
    monkeypatch.setattr(update_check.sys, "prefix", prefix)
    monkeypatch.setattr(update_check.sys, "executable", "/py")
    monkeypatch.setattr(update_check, "_is_editable", lambda: editable)
    assert command in update_check.upgrade_steps()


def test_python_path_with_spaces_is_quoted(monkeypatch):
    monkeypatch.setattr(update_check.sys, "executable", "C:/Program Files/py.exe")
    monkeypatch.setattr(update_check, "_is_editable", lambda: False)
    monkeypatch.setattr(update_check.sys, "prefix", "/usr")
    assert '"C:/Program Files/py.exe"' in update_check.upgrade_steps()


@pytest.fixture
def healthy(monkeypatch, tmp_path):
    """只留版本这一项,其他项目和这里无关。"""
    def collect(*_args):
        return [doctor._check("package_version", "ok", "vivado-mcp 版本：0.3.31")], None, 9999

    monkeypatch.setattr(doctor, "_collect_checks", collect)
    return lambda: doctor.run_doctor(home=tmp_path)


@pytest.mark.parametrize(("latest", "text"), [
    ("0.3.32", "[更新 UPDATE] 版本 Version：0.3.31，有新版本 0.3.32"),
    ("0.3.31", "已经是最新版本"),
    (None, "没能从 GitHub 查到"),
])
def test_doctor_shows_it_without_failing(monkeypatch, healthy, latest, text):
    monkeypatch.setattr(update_check, "_fetch_latest", lambda: latest)
    report = healthy()
    output = doctor.format_report(report)
    assert text in output
    assert ("怎么更新 Update：" in output) == (latest == "0.3.32")
    # 版本旧或者断网,不等于环境有问题
    assert report.exit_code == 0 and "可以使用了" in output.splitlines()[-1]
    data = json.loads(doctor.format_report(report, as_json=True))
    assert data["checks"][0]["evidence"]["latest_version"] == latest
    assert "0.3.31" in issue_report.build_issue_report(report)


def test_doctor_stays_quiet_when_turned_off(monkeypatch, healthy):
    monkeypatch.setenv("VIVADO_MCP_UPDATE_CHECK", "0")
    output = doctor.format_report(healthy())
    assert "GitHub" not in output and "版本 Version" not in output
