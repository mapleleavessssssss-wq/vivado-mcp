"""``vivado-mcp install`` / ``uninstall`` 实现。

**幂等性**：反复运行 ``install`` 不会重复注入；``uninstall`` 找不到注入标记就是 no-op。
**安全性**：第一次运行会备份原 ``Vivado_init.tcl`` 到 ``Vivado_init.tcl.vmcp_backup``，
备份里不含我们自己的代码；原来没有内容就不备份。
**守卫**：注入的代码只绑定 install 指定的单一端口（默认 9999），被占即退出、
不滑动到其他端口；``launch_runs`` 子进程抢不到端口会静默退出（不影响综合）。
详见 ``scripts/vivado_mcp_server.tcl``。
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import uuid
from pathlib import Path

from vivado_mcp.config import executable_from_setting, find_vivado, normalize_path
from vivado_mcp.vivado.gui_session import _locate_server_script
from vivado_mcp.vivado.tcl_utils import to_tcl_script_path

logger = logging.getLogger(__name__)

# 注入标记（用于 install/uninstall 幂等性）
_BEGIN_MARK = "## ===== vivado-mcp injection begin ====="
_END_MARK = "## ===== vivado-mcp injection end ====="

_UNCLOSED_HINT = (
    "请打开 Vivado_init.tcl，在 vivado-mcp 那段代码的最后一个 } 后面另起一行，"
    f"补上：{_END_MARK}，然后重新运行。"
)

_BACKUP_SUFFIX = ".vmcp_backup"

DEFAULT_PORT = 9999

_CLIENT_LEFTOVER_HINT = (
    "  AI 助手的配置没有改动。如果不再使用 vivado-mcp，请从 ~/.claude.json 和\n"
    "  ~/.codex/config.toml 里删除 vivado 这一项，再运行 python -m pip uninstall vivado-mcp。"
)

# Vivado 按系统编码读 init.tcl，中文 Windows 上用户写的内容常是 GBK。读写都用它，
# 不是 UTF-8 的字节才能原样写回，不会变成乱码。
_INIT_TCL_ERRORS = "surrogateescape"


def _read_optional_bytes(path: Path) -> bytes | None:
    """读取文件原始字节；不存在时返回 ``None``。"""
    return path.read_bytes() if path.is_file() else None


def _open_private(path: str, flags: int) -> int:
    """新建只有本人能读写的文件；客户端配置里可能有密钥。"""
    return os.open(path, flags, 0o600)


def _atomic_write_text(
    path: Path,
    text: str,
    *,
    expected_bytes: bytes | None,
    backup_suffix: str = _BACKUP_SUFFIX,
    backup_bytes: bytes | None = None,
    errors: str = "strict",
) -> None:
    """校验原内容后，以同目录临时文件原子替换文本文件。

    ``expected_bytes`` 是调用方完成解析时看到的原始内容；``None`` 表示文件
    当时不存在。写入前再次比较，拒绝覆盖并发修改。

    还没有备份时先备份原文件。``backup_bytes`` 用来指定备份内容，为空则不备份。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    # 配置是符号链接时（常见于集中管理的 dotfiles）写到它指向的文件，不把链接换成普通文件
    link, path = path, Path(os.path.realpath(path))
    if _read_optional_bytes(path) != expected_bytes:
        raise OSError(f"{path} 在修复期间发生变化，拒绝覆盖")

    backup = link.with_suffix(link.suffix + backup_suffix)
    if backup_bytes is None:
        backup_bytes = expected_bytes
    if expected_bytes is not None and backup_bytes and not backup.exists():
        shutil.copy2(path, backup)
        if backup_bytes != expected_bytes:
            backup.write_bytes(backup_bytes)

    # 不用 tempfile：它在 Windows 上把没有写权限当成重名，会不停换名字重试，看起来像卡死。
    temp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    handle = open(
        temp_path, "x", encoding="utf-8", errors=errors, newline="", opener=_open_private
    )
    try:
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())

        if path.exists():
            shutil.copymode(path, temp_path)
        # 第二次比较紧邻 replace，缩小解析后并发更新的覆盖窗口。
        if _read_optional_bytes(path) != expected_bytes:
            raise OSError(f"{path} 在修复期间发生变化，拒绝覆盖")
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def _require_valid_port(port: int) -> None:
    if not 1 <= port <= 65535:
        raise ValueError("port 必须在 1..65535 范围内")


def _explicit_executable(vivado_path: str | None) -> str | None:
    """把命令行给出的路径变成可执行文件的绝对路径；没有给出时返回 ``None``。

    可以写可执行文件、版本目录或 bin 目录，和 ``VIVADO_PATH`` 一样。写错时必须报错：
    ``find_vivado`` 会改用自动找到的版本，可能改错对象。
    """
    if vivado_path is None:
        return None
    executable = executable_from_setting(vivado_path) if vivado_path.strip() else None
    if executable is None:
        raise FileNotFoundError(
            "指定的 Vivado 路径无效。可以写 vivado.bat（Linux 上是 vivado）的完整路径，"
            "或者 Vivado 的版本目录，例如 D:/Xilinx/Vivado/2019.1。"
            f"收到的是：{vivado_path or '（空）'}"
        )
    return normalize_path(os.path.abspath(executable))


def installed_port(content: str) -> int | None:
    """读出 ``Vivado_init.tcl`` 里 vivado-mcp 已经使用的端口；没有安装过返回 ``None``。"""
    block = content.partition(_BEGIN_MARK)[2]
    match = re.search(r"^set ::VMCP_PORT_PREF (\d+)\s*$", block, re.M)
    port = int(match[1]) if match else 0
    return port if 1 <= port <= 65535 else None


def describe_backup(init_tcl: Path) -> str:
    """说明启动脚本的备份在哪、能不能用来恢复；没有备份时返回空字符串。"""
    backup = init_tcl.with_suffix(init_tcl.suffix + _BACKUP_SUFFIX)
    if not backup.is_file():
        return ""
    # 旧版本可能在第二次安装时才备份，那时文件里已经有我们的代码
    if _BEGIN_MARK.encode() in backup.read_bytes():
        return f"{backup} 里含有 vivado-mcp 的代码，不是安装前的原文件，请不要用它恢复"
    return f"第一次安装前的备份：{backup}"


def _resolve_init_tcl(vivado_path: str | None) -> Path:
    """定位 Vivado_init.tcl 文件路径。

    Vivado 安装路径为 ``.../Vivado/<ver>/bin/vivado.bat``，
    ``init.tcl`` 在 ``.../Vivado/<ver>/scripts/Vivado_init.tcl``。

    没有给出路径时和 ``doctor`` 选同一个：``VIVADO_PATH``、AI 助手配置里的路径、自动查找。
    少了中间这一步，装了多个版本时会改到最新的版本，而 AI 助手用的是另一个。
    """
    executable = _explicit_executable(vivado_path)
    if executable is None and not executable_from_setting(os.environ.get("VIVADO_PATH", "")):
        from vivado_mcp.doctor import _configured_vivado  # doctor 导入了本模块

        executable = _configured_vivado(Path.home())
    exe = Path(find_vivado(executable)).resolve()
    # exe 形如 D:/Xilinx/Vivado/2019.1/bin/vivado.bat
    # 目标 init.tcl: D:/Xilinx/Vivado/2019.1/scripts/Vivado_init.tcl
    vivado_root = exe.parent.parent
    init_tcl = vivado_root / "scripts" / "Vivado_init.tcl"
    return init_tcl


def _build_injection_block(server_script: Path, port: int) -> str:
    """生成要写入 init.tcl 的注入代码块。

    关键点：
    - 用 ``-port`` 变量通过 ``set`` 传给 server 脚本（可选，脚本有默认值）
    - catch 保护：加载失败不阻断 Vivado 启动
    """
    return (
        f"{_BEGIN_MARK}\n"
        f"## 由 `vivado-mcp install` 自动生成。如需删除请运行 `vivado-mcp uninstall`\n"
        f"## 或手动删除 begin/end 标记之间的所有行。\n"
        f"set ::VMCP_PORT_PREF {port}\n"
        f'if {{[catch {{source {to_tcl_script_path(server_script)}}} __vmcp_err]}} {{\n'
        f'    puts "vivado-mcp: init server load failed: $__vmcp_err"\n'
        f"}}\n"
        f"{_END_MARK}\n"
    )


def _has_other_vendor_injection(content: str) -> str | None:
    """检测是否有其他 MCP 产品（如 SynthPilot）的注入，返回名称以便提示用户。

    只看会执行的行。注释里提到名字（例如卸载后留下的说明）不会占用端口。
    """
    code = "\n".join(
        line for line in content.splitlines() if not line.lstrip().startswith("#")
    ).lower()
    indicators = {"SynthPilot": "synthpilot", "未知 MCP 产品": "mcp_stop_server"}
    for name, keyword in indicators.items():
        if keyword in code:
            return name
    return None


def install(vivado_path: str | None = None, port: int | None = None) -> None:
    """注入 Vivado_init.tcl，让 GUI 启动自动开启 TCP server。

    Args:
        vivado_path: 可选的 Vivado 可执行文件或版本目录，留空自动检测。
        port: 监听端口。留空时沿用已经安装的端口，没有安装过则用 9999
            （server 只绑定该端口，被占即退出不滑动）。

    Raises:
        FileNotFoundError: 无法定位 Vivado 安装或 server 脚本。
        PermissionError: 没有写 init.tcl 的权限（需管理员运行）。
        ValueError: 端口不在 1..65535 范围内。
    """
    if port is not None:
        _require_valid_port(port)
    init_tcl = _resolve_init_tcl(vivado_path)
    server_script = _locate_server_script()

    # 读取现有内容（不存在则空字符串）
    original_bytes = _read_optional_bytes(init_tcl)
    content = original_bytes.decode("utf-8", errors=_INIT_TCL_ERRORS) if original_bytes else ""
    if port is None:
        port = installed_port(content) or DEFAULT_PORT

    print(f"Vivado init.tcl: {init_tcl}")
    print(f"连接脚本:        {server_script}")
    print(f"连接端口:        {port}")

    # 确保目标目录存在
    init_tcl.parent.mkdir(parents=True, exist_ok=True)

    # 检测是否已注入
    if _BEGIN_MARK in content:
        _require_closed_injection(init_tcl, content)
        print("以前安装过，现在更新为当前版本。")
        content = _remove_injection(content)

    # 检测其他 vendor
    vendor = _has_other_vendor_injection(content)
    if vendor:
        print(
            f"[注意] Vivado_init.tcl 里还有 {vendor} 的代码，它也可能使用 {port} 端口。\n"
            f"  如果连接不上，请卸载 {vendor}，或者用 --port 给 vivado-mcp 换一个端口。"
        )

    # 写入新内容。此时 content 里已经没有我们的代码，备份它才是真正的原文件
    injection = _build_injection_block(server_script, port)
    # 和用户内容之间空一行，卸载时连同这个空行一起删掉，用户自己的行尾不动
    separator = "" if not content else "\n" if content.endswith("\n") else "\n\n"
    new_content = content + separator + injection
    backup_path = init_tcl.with_suffix(init_tcl.suffix + _BACKUP_SUFFIX)
    had_backup = backup_path.exists()

    try:
        _atomic_write_text(
            init_tcl,
            new_content,
            expected_bytes=original_bytes,
            backup_bytes=content.encode("utf-8", _INIT_TCL_ERRORS) if content.strip() else b"",
            errors=_INIT_TCL_ERRORS,
        )
    except PermissionError:
        raise PermissionError(
            f"无权限写入 {init_tcl}。请用管理员权限运行 `vivado-mcp install`，\n"
            f"或手动将以下内容追加到该文件末尾：\n\n{injection}"
        )
    if not had_backup and backup_path.exists():
        print(f"原文件已备份到: {backup_path}")

    spoken_port = "" if port == DEFAULT_PORT else f"，端口 {port}"
    print("已设置好。已经打开的 Vivado 要重启后才生效。")
    print(f"下次打开 Vivado 图形界面后，对 AI 说“连接我打开的 Vivado{spoken_port}”即可。")


def _has_unclosed_injection(content: str) -> bool:
    """是否有开始标记找不到对应的结束标记；这时分不清后面哪些是用户自己的内容。"""
    in_block = False
    for line in content.splitlines():
        if _BEGIN_MARK in line:
            if in_block:
                return True
            in_block = True
        elif _END_MARK in line:
            in_block = False
    return in_block


def _require_closed_injection(init_tcl: Path, content: str) -> None:
    """注入块不完整时报错，不修改文件。"""
    if _has_unclosed_injection(content):
        raise OSError(
            f"{init_tcl} 里 vivado-mcp 那段代码缺少结束标记，没有修改这个文件。\n{_UNCLOSED_HINT}"
        )


def _remove_injection(content: str) -> str:
    """从文本中移除 vivado-mcp 注入块（begin..end）。"""
    lines = content.splitlines(keepends=True)
    result = []
    in_block = False
    for line in lines:
        if _BEGIN_MARK in line:
            in_block = True
            if result and result[-1] == "\n":
                result.pop()  # install 加的空行
            continue
        if _END_MARK in line:
            in_block = False
            continue
        if not in_block:
            result.append(line)
    return "".join(result)


def uninstall(vivado_path: str | None = None) -> None:
    """从 Vivado_init.tcl 移除 vivado-mcp 注入。

    如果 init.tcl 从没被我们碰过（无注入标记），直接 no-op。

    Raises:
        FileNotFoundError: 找不到 Vivado。不能当成已经卸载，否则启动脚本里的改动会留下。
    """
    try:
        init_tcl = _resolve_init_tcl(vivado_path)
    except FileNotFoundError:
        if vivado_path is not None:
            raise
        raise FileNotFoundError(
            "没有找到 Vivado，所以没有修改任何文件。请给出路径再运行一次，例如："
            "vivado-mcp uninstall D:/Xilinx/Vivado/2019.1"
        ) from None

    if not init_tcl.is_file():
        print(f"{init_tcl} 不存在，无需操作。")
        print(_CLIENT_LEFTOVER_HINT)
        return

    original_bytes = _read_optional_bytes(init_tcl)
    assert original_bytes is not None
    content = original_bytes.decode("utf-8", errors=_INIT_TCL_ERRORS)
    if _BEGIN_MARK not in content:
        print(f"{init_tcl} 里没有 vivado-mcp 的代码，无需操作。")
        print(_CLIENT_LEFTOVER_HINT)
        return

    _require_closed_injection(init_tcl, content)
    cleaned = _remove_injection(content)
    try:
        _atomic_write_text(
            init_tcl,
            cleaned,
            expected_bytes=original_bytes,
            backup_bytes=b"",  # 其他内容都没有改动，不需要备份
            errors=_INIT_TCL_ERRORS,
        )
    except PermissionError:
        raise PermissionError(
            f"无权限写入 {init_tcl}。请用管理员权限运行 `vivado-mcp uninstall`。"
        )

    print(f"已从 {init_tcl} 删除 vivado-mcp 的代码，其他内容没有改动。")
    if backup_note := describe_backup(init_tcl):
        print(f"  {backup_note}")
    print(_CLIENT_LEFTOVER_HINT)
