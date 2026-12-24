"""``vivado-mcp doctor --report``：生成可直接贴到 GitHub issue 的环境报告。

只读。内容是版本信息、doctor 结论和最近一次 GUI 启动的日志尾部。报告会被贴到
公开页面，所以用户名、主目录和主机名在输出前统一隐去。
"""

from __future__ import annotations

import importlib.metadata
import locale
import logging
import platform
import re
import socket
import tempfile
from pathlib import Path

from vivado_mcp.doctor import DoctorCheck, DoctorReport
from vivado_mcp.vivado.gui_session import _tail_text_file, startup_log_dir

logger = logging.getLogger(__name__)

_LOG_TAIL_CHARS = 3000
_LAUNCHER_SUFFIX = ".launcher.log"

# C:\Users\<名字>\... 和 /home/<名字>/...；名字可能含空格，也可能是 ADMINI~1 这样的短名。
_USER_DIR_RE = re.compile(
    r"([\\/](?:Users|home)[\\/]+)(?:[^\\/\r\n\"'<>|:*?]+(?=[\\/])|[^\\/\s\"'<>|:*?]+)",
    re.IGNORECASE,
)
# 新版 Vivado 的日志头会写运行主机，例如 "# Running On        :WORKSTATION"。
_RUNNING_ON_RE = re.compile(r"(?im)^(#[ \t]*Running On[ \t]*:[ \t]*)\S.*$")
# 授权服务器写成 端口@主机名，会暴露公司内网主机。
_LICENSE_SERVER_RE = re.compile(r"\b(\d{2,5})@[\w.-]+")


def redact(text: str, *, home: Path | None = None, hostname: str | None = None) -> str:
    """隐去主目录、用户目录名、主机名和授权服务器。工程路径不处理，由用户自己检查。"""
    home_text = str(home if home is not None else Path.home())
    # 主目录不一定在 Users 或 home 下，先按原文替换；分隔符可能是 /、\ 或双写的 \。
    home_parts = [re.escape(part) for part in re.split(r"[\\/]+", home_text) if part]
    if home_parts:
        lead = r"[\\/]" if home_text[0] in "\\/" else ""
        pattern = lead + r"[\\/]+".join(home_parts) + r"(?![\w.-])"
        text = re.sub(pattern, "~", text, flags=re.IGNORECASE)
    text = _USER_DIR_RE.sub(r"\1<user>", text)
    text = _RUNNING_ON_RE.sub(r"\1<host>", text)
    text = _LICENSE_SERVER_RE.sub(r"\1@<host>", text)
    host = socket.gethostname() if hostname is None else hostname
    if len(host) >= 3 and host.lower() != "localhost":
        pattern = rf"(?<![\w-]){re.escape(host)}(?![\w-])"
        text = re.sub(pattern, "<host>", text, flags=re.IGNORECASE)
    return text


def _package_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "未安装"


def _cell(text: object) -> str:
    """转成 Markdown 表格单元格：去掉换行，转义竖线。"""
    return " ".join(str(text).split()).replace("|", "\\|")


def _table(header: tuple[str, ...], rows: list[tuple[object, ...]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines.extend("| " + " | ".join(_cell(value) for value in row) + " |" for row in rows)
    return lines


def _code_block(text: str) -> list[str]:
    """用比正文更长的围栏包裹，日志里的反引号不会提前结束代码块。"""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return [f"{fence}text", text, fence]


def _environment_rows(report: DoctorReport) -> list[tuple[object, ...]]:
    checks: dict[str, DoctorCheck] = {item.id: item for item in report.checks}
    vivado = checks.get("vivado_executable")
    evidence = vivado.evidence if vivado is not None else {}
    vivado_text = (
        f"{evidence.get('version', 'unknown')}（{evidence['path']}）"
        if evidence.get("path")
        else "未找到"
    )
    return [
        ("vivado-mcp", report.package_version),
        ("Vivado", vivado_text),
        ("操作系统", platform.platform()),
        ("Python", f"{platform.python_version()}（{platform.architecture()[0]}）"),
        ("MCP Python SDK", _package_version("mcp")),
        ("系统编码", locale.getpreferredencoding(False)),
        # 用户名已隐去，看不出临时目录是否含中文，而 Vivado 2019.x 在这种路径下可能崩溃。
        ("临时目录只含 ASCII", "是" if tempfile.gettempdir().isascii() else "否"),
    ]


def _latest_startup_logs(log_dir: Path) -> tuple[Path, Path] | None:
    """返回最近一次 GUI 启动的 ``(Vivado 日志, 启动器日志)``，文件不保证都存在。"""
    newest: tuple[float, Path] | None = None
    for path in log_dir.glob("vivado_*.log"):
        try:
            mtime = path.stat().st_mtime
        except OSError as exc:
            logger.warning("读取启动日志 %s 的时间失败，跳过: %s", path, exc)
            continue
        if newest is None or mtime > newest[0]:
            newest = (mtime, path)
    if newest is None:
        return None
    stem = newest[1].name.removesuffix(_LAUNCHER_SUFFIX).removesuffix(".log")
    return log_dir / f"{stem}.log", log_dir / f"{stem}{_LAUNCHER_SUFFIX}"


def _log_section(title: str, path: Path) -> list[str]:
    try:
        path.stat()
    except FileNotFoundError:
        return [f"**{title}**：没有生成", ""]
    except OSError as exc:
        logger.warning("读取启动日志 %s 失败: %s", path, exc)
        return [f"**{title}**：读取失败（{exc}）", ""]
    # Windows 日志是 CRLF，统一成 LF，否则打印时会多出空行。
    tail = "\n".join(_tail_text_file(path, _LOG_TAIL_CHARS).splitlines())
    if not tail:
        return [f"**{title}**：空文件", ""]
    return [f"**{title}**（尾部）", "", *_code_block(tail), ""]


def build_issue_report(
    report: DoctorReport,
    *,
    log_dir: Path | None = None,
    home: Path | None = None,
    hostname: str | None = None,
) -> str:
    """把诊断结果拼成 Markdown，并隐去用户名、主目录和主机名。"""
    lines = ["### 环境", "", *_table(("项目", "值"), _environment_rows(report)), ""]
    lines += [f"### 自检结果：{report.overall_status}", ""]
    lines += _table(
        ("状态", "检查项", "说明"),
        [(item.status, item.id, item.message) for item in report.checks],
    )
    lines += ["", "### 最近一次 GUI 启动日志", ""]
    logs = _latest_startup_logs(log_dir if log_dir is not None else startup_log_dir())
    if logs is None:
        lines.append("没有找到启动日志（没有用 MCP 启动过 GUI，或日志已被清理）。")
    else:
        lines += _log_section("Vivado 日志", logs[0])
        lines += _log_section("启动器日志", logs[1])
    return redact("\n".join(lines).rstrip(), home=home, hostname=hostname)
