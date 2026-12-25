"""检查 GitHub 上有没有新版本。只提示，不会自动更新。

每次启动最多查一次，在后台线程里进行：断网或 GitHub 打不开时不影响使用，也不报错。
请求里只有程序名，没有用户、工程和版本信息。``VIVADO_MCP_UPDATE_CHECK=0`` 可以关掉。
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import logging
import os
import re
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

from vivado_mcp import __version__

logger = logging.getLogger(__name__)

RELEASES_URL = "https://github.com/mapleleavessssssss-wq/vivado-mcp/releases"
_TIMEOUT = 10.0
_OFF = {"0", "false", "no", "off"}

_thread: threading.Thread | None = None
_latest: str | None = None
_notified = False


def enabled() -> bool:
    return (
        os.environ.get("VIVADO_MCP_UPDATE_CHECK", "").strip().lower() not in _OFF
        and _parse(__version__) is not None
    )


def _parse(version: str) -> tuple[int, ...] | None:
    match = re.match(r"(\d+)\.(\d+)\.(\d+)", version)
    return tuple(map(int, match.groups())) if match else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _fetch_latest() -> str:
    """``releases/latest`` 会跳转到最新的正式版本，版本号就在跳转地址里。

    只读跳转地址，不打开那个页面：国内访问 GitHub 一次请求就可能要几秒。
    不用 GitHub 的 API：它限制每个 IP 每小时 60 次，公司里多人共用出口时很容易用完。
    """
    request = urllib.request.Request(
        f"{RELEASES_URL}/latest", method="HEAD", headers={"User-Agent": "vivado-mcp"}
    )
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=_TIMEOUT):
            url = ""  # 没有跳转
    except urllib.error.HTTPError as exc:
        exc.close()
        url = exc.headers.get("Location") or ""
    match = re.fullmatch(re.escape(RELEASES_URL) + r"/tag/v(\d+\.\d+\.\d+)", url)
    if match is None:
        raise ValueError(f"跳转地址里没有版本号: {url!r}")
    return match.group(1)


def _run() -> None:
    global _latest
    try:
        _latest = _fetch_latest()
    except Exception as exc:  # 没有网络很正常，不能影响使用
        logger.info("检查新版本失败: %s", exc)


def start() -> None:
    """在后台开始检查。重复调用只查一次。"""
    global _thread
    if _thread is None and enabled():
        _thread = threading.Thread(target=_run, name="vivado-mcp-update-check", daemon=True)
        _thread.start()


def latest_version(wait: float = 0.0) -> str | None:
    """GitHub 上的最新版本号。还没有查到、查不到或已经关闭时返回 ``None``。"""
    if _thread is not None and wait > 0:
        _thread.join(wait)
    return _latest


def is_newer(latest: str | None) -> bool:
    new, current = _parse(latest or ""), _parse(__version__)
    return new is not None and current is not None and new > current


def _is_editable() -> bool:
    try:
        text = importlib.metadata.distribution("vivado-mcp").read_text("direct_url.json")
        return bool(json.loads(text or "{}").get("dir_info", {}).get("editable"))
    except (importlib.metadata.PackageNotFoundError, OSError, ValueError, AttributeError):
        return False


def upgrade_steps() -> str:
    """按安装方式给出更新办法。"""
    python = f'"{sys.executable}"' if " " in sys.executable else sys.executable
    pip = (
        f"{python} -m pip install"
        if importlib.util.find_spec("pip")
        else f"uv pip install --python {python}"  # uv 建的环境里没有 pip
    )
    # 装在虚拟环境里时,vivado-mcp 命令通常不在 PATH 里
    program = f"{python} -m vivado_mcp"
    parts = {part.lower() for part in Path(sys.prefix).parts}
    if _is_editable():
        how = f"在源码目录里依次运行 git pull 和 {pip} -e ."
    elif "archive-v0" in parts:  # uvx 的临时环境
        how = "把 AI 助手配置里的 vivado-mcp 改成 vivado-mcp@latest"
        program = "uvx vivado-mcp@latest"
    elif {"uv", "tools"} <= parts:
        how, program = "运行 uv tool upgrade vivado-mcp", "vivado-mcp"
    elif "pipx" in parts:
        how, program = "运行 pipx upgrade vivado-mcp", "vivado-mcp"
    else:
        how = f"运行 {pip} -U vivado-mcp"
    return f"{how}，再运行 {program} doctor --fix，最后重启 Vivado 和 AI 助手"


def session_notice() -> str:
    """附在 ``start_session`` 结果后面的提示。每次启动只提示一次，没有新版本时为空。"""
    global _notified
    latest = latest_version()
    if _notified or not is_newer(latest):
        return ""
    _notified = True
    return (
        f"\n\nvivado-mcp 有新版本 {latest}，现在用的是 {__version__}。"
        "请告诉用户，由用户决定要不要更新，不要自行更新。"
        f"\n更新办法：{upgrade_steps()}。"
        f"\n更新内容：{RELEASES_URL}/tag/v{latest}"
    )
