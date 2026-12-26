"""``vivado-mcp doctor`` 的只读诊断与受限修复编排。"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import re
import socket
import sys
from collections.abc import Iterator
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10：项目不强制引入额外 TOML 依赖
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:
        tomllib = None  # type: ignore[assignment]

from vivado_mcp import __version__, update_check
from vivado_mcp.config import (
    executable_from_setting,
    find_installed_vivado,
    find_vivado,
    get_vivado_version,
    normalize_path,
)
from vivado_mcp.install import (
    _BACKUP_SUFFIX,
    _BEGIN_MARK,
    _END_MARK,
    _UNCLOSED_HINT,
    DEFAULT_PORT,
    _atomic_write_text,
    _explicit_executable,
    _has_other_vendor_injection,
    _has_unclosed_injection,
    _require_valid_port,
    _resolve_init_tcl,
    describe_backup,
    install,
    installed_port,
)
from vivado_mcp.vivado.gui_session import (
    _locate_server_script,
    _make_probe_payload,
    probe_vmcp_server,
)
from vivado_mcp.vivado.tcl_utils import to_tcl_script_path

_SCHEMA_VERSION = 1
# Codex 等一次工具调用的上限。官方文档写的默认值是 60 秒，而 run_implementation 默认最长等
# 60 分钟，前后还有启动 run、打开结果等步骤，所以留到 70 分钟。
CODEX_TOOL_TIMEOUT_SEC = 4200
_STATUS_RANK = {"ok": 0, "warn": 1, "degraded": 1, "critical": 2}
_TOML_DECODE_ERRORS = (tomllib.TOMLDecodeError,) if tomllib is not None else ()


_FIX_COMMAND = "vivado-mcp doctor --fix"
_FIND_VIVADO_ACTION = (
    "运行 vivado-mcp doctor --fix <Vivado 的版本目录>，"
    "例如 vivado-mcp doctor --fix D:/Xilinx/Vivado/2019.1"
)
_ENTRY_ACTION = (
    "手动改正 {path} 里的 {name}，或者删掉这一项，再运行 vivado-mcp doctor --fix"
)


@dataclass(frozen=True)
class DoctorCheck:
    """单项诊断结果；字段是 ``--json`` 的稳定公共结构。"""

    id: str
    status: str
    message: str
    fixable: bool
    proposed_action: str | None
    evidence: dict[str, Any]


@dataclass(frozen=True)
class FixResult:
    """一次受限修复动作的审计记录。"""

    id: str
    status: str
    message: str


@dataclass(frozen=True)
class DoctorReport:
    """完整诊断报告。"""

    schema_version: int
    package_version: str
    overall_status: str
    exit_code: int
    checks: list[DoctorCheck]
    fixes: list[FixResult]

    def to_dict(self) -> dict[str, Any]:
        """转为可 JSON 序列化的稳定字典。"""
        return asdict(self)


def _check(
    check_id: str,
    status: str,
    message: str,
    *,
    fixable: bool = False,
    proposed_action: str | None = None,
    **evidence: Any,
) -> DoctorCheck:
    return DoctorCheck(
        id=check_id,
        status=status,
        message=message,
        fixable=fixable,
        proposed_action=proposed_action,
        evidence=evidence,
    )


def _port_state(host: str, port: int, timeout: float = 1.0) -> str:
    """协议探针失败后看端口的情况。

    Returns:
        ``closed`` 没有程序监听；``silent`` 能连上但不应答，正在忙的 Vivado 就是这样，
        它是单线程的；``other`` 应答了别的内容或直接断开，是其他程序。
    """
    payload = _make_probe_payload()[1]
    try:
        conn = socket.create_connection((host, port), timeout=timeout)
    except OSError:
        return "closed"
    with conn:
        try:
            conn.sendall(len(payload).to_bytes(4, "big") + payload)
            conn.recv(1)
        except (socket.timeout, TimeoutError):
            return "silent"
        except OSError:
            pass
    return "other"


def _find_server_entry(servers: object) -> tuple[str | None, object]:
    """在任意键名下查找可验证的 vivado-mcp stdio 启动项。"""
    if not isinstance(servers, dict):
        return None, None
    for name, entry in servers.items():
        if _valid_server_entry(entry):
            return str(name), entry
    for name in ("vivado", "vivado-mcp"):
        if name in servers:
            return name, servers[name]
    return None, None


def _valid_server_entry(entry: object) -> bool:
    """验证配置确实启动本包，而不是只按条目名称猜测。"""
    if not isinstance(entry, dict):
        return False
    command = entry.get("command")
    args = entry.get("args", [])
    if not isinstance(command, str) or not isinstance(args, list):
        return False
    if not all(isinstance(arg, str) for arg in args):
        return False
    if entry.get("type", "stdio") != "stdio":
        return False
    command_name = Path(command).name.lower()
    if command_name in {"vivado-mcp", "vivado-mcp.exe"}:
        return not args or args == ["serve"]
    # 用 python3.12 -m vivado_mcp 运行时，--fix 写入的就是带版本号的解释器
    if not re.fullmatch(r"(python[\d.]*|py)(\.exe)?", command_name):
        return False
    return args in (["-m", "vivado_mcp"], ["-m", "vivado_mcp", "serve"])


def _entry_vivado_path(entry: object) -> str:
    """客户端条目里写的 ``VIVADO_PATH``，没有写时返回空字符串。"""
    env = entry.get("env") if isinstance(entry, dict) else None
    value = env.get("VIVADO_PATH") if isinstance(env, dict) else None
    return value.strip() if isinstance(value, str) else ""


def _is_valid_vivado_value(value: str) -> bool:
    # 含 $ 或 % 的是变量引用，由客户端展开，这里判断不了
    return "$" in value or "%" in value or executable_from_setting(value) is not None


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _entry_check(
    check_id: str, name: str, entry: object, path: Path, vivado_path: str | None, note: str = ""
) -> DoctorCheck:
    """条目本身有效时，再看它能不能让 MCP 服务找到 Vivado。"""
    value = _entry_vivado_path(entry)
    problem = ""
    if value and not _is_valid_vivado_value(value):
        problem = f"配置里的 VIVADO_PATH 指向的文件不存在：{value}"
    elif not value and vivado_path is not None:
        # 客户端不一定把系统环境变量传给 MCP 服务（Codex 只传固定的几个），不能依赖它
        found = find_installed_vivado()
        if found is None or not _same_path(found, vivado_path):
            problem = "配置里没有写 VIVADO_PATH，AI 助手可能找不到 Vivado，或者用错版本。"
    if problem:
        return _check(
            check_id,
            "warn",
            problem,
            fixable=vivado_path is not None,
            proposed_action=(
                f"运行 {_FIX_COMMAND}，会把 {path} 里的 VIVADO_PATH 设为 {vivado_path}"
                if vivado_path is not None
                else _FIND_VIVADO_ACTION
            ),
            path=str(path),
            entry=name,
        )
    message = f"已配置（{name}）。"
    executable = executable_from_setting(value) if value else None
    if executable and vivado_path is not None and not _same_path(executable, vivado_path):
        message += f"注意：配置里用的是 {value}，不是上面这个 Vivado。"
    return _check(check_id, "ok", message + note, path=str(path), entry=name)


def _configured_vivado(home: Path) -> str | None:
    """客户端配置里能用的 Vivado。AI 助手用的就是它，比自动查找的更准确。"""
    sources = [(home / ".claude.json", json.loads, "mcpServers")]
    if tomllib is not None:
        sources.append((home / ".codex" / "config.toml", tomllib.loads, "mcp_servers"))
    for path, parse, key in sources:
        try:
            data = parse(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue  # 读不了的原因由后面的客户端配置检查说明
        _, entry = _find_server_entry(data.get(key) if isinstance(data, dict) else None)
        value = _entry_vivado_path(entry)
        executable = executable_from_setting(value) if value else None
        if executable:
            return normalize_path(executable)
    return None


def _unreadable_action(path: Path, exc: OSError) -> str:
    """文件读不到时怎么办。文件本身没有错，不能叫用户去改内容。"""
    if getattr(exc, "winerror", None) == 448:
        return (
            f"{path} 所在的目录是一个链接，Windows 不允许这次登录访问它，从 SSH 远程运行时会这样。"
            "请在那台电脑自己的终端里再运行一次 vivado-mcp doctor，不需要修改这个文件"
        )
    return f"确认当前用户有权限读取 {path}，再检查一次，不需要修改文件内容"


def _unreadable_config(check_id: str, path: Path, exc: OSError) -> DoctorCheck:
    """读不到不等于配置有错，所以算“未检查”。"""
    return _check(
        check_id,
        "degraded",
        f"读不到配置文件，不知道有没有配置好：{exc}",
        proposed_action=_unreadable_action(path, exc),
        path=str(path),
    )


def _inaccessible_config(check_id: str, path: Path) -> DoctorCheck | None:
    """配置路径无法访问时返回诊断项，能访问（包括不存在）时返回 ``None``。

    不用 ``Path.is_file()``：权限不足、Windows 不受信任的装入点等错误，
    有的 Python 版本会抛 OSError，有的会当成文件不存在。
    """
    try:
        path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        return _unreadable_config(check_id, path, exc)
    return None


def _check_claude_config(path: Path, vivado_path: str | None) -> DoctorCheck:
    check_id = "mcp_claude_code"
    action = f"运行 {_FIX_COMMAND}，会在 {path} 里添加 vivado-mcp"
    inaccessible = _inaccessible_config(check_id, path)
    if inaccessible is not None:
        return inaccessible
    if not path.is_file():
        return _check(
            check_id,
            "warn",
            "还没有配置。",
            fixable=True,
            proposed_action=action,
            path=str(path),
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        return _unreadable_config(check_id, path, exc)
    except (UnicodeError, json.JSONDecodeError) as exc:
        return _check(
            check_id,
            "critical",
            f"配置文件内容有错误：{exc}",
            path=str(path),
        )
    if not isinstance(data, dict):
        return _check(
            check_id,
            "critical",
            "Claude Code 配置根节点不是 JSON 对象。",
            path=str(path),
        )
    servers = data.get("mcpServers")
    if servers is None:
        return _check(
            check_id,
            "warn",
            "还没有配置 vivado-mcp。",
            fixable=True,
            proposed_action=action,
            path=str(path),
        )
    if not isinstance(servers, dict):
        return _check(
            check_id,
            "critical",
            "Claude Code 的 mcpServers 不是 JSON 对象。",
            path=str(path),
        )
    name, entry = _find_server_entry(servers)
    if name is None:
        return _check(
            check_id,
            "warn",
            "还没有配置 vivado-mcp。",
            fixable=True,
            proposed_action=action,
            path=str(path),
        )
    if not _valid_server_entry(entry):
        return _check(
            check_id,
            "critical",
            f"{name!r} 这一项的 command 或 args 不是启动 vivado-mcp 的写法。",
            proposed_action=_ENTRY_ACTION.format(path=path, name=name),
            path=str(path),
            entry=name,
        )
    return _entry_check(check_id, name, entry, path, vivado_path)


def _check_codex_config(path: Path, vivado_path: str | None) -> DoctorCheck:
    check_id = "mcp_codex"
    action = f"运行 {_FIX_COMMAND}，会在 {path} 里添加 vivado-mcp"
    if tomllib is None:
        return _check(
            check_id,
            "degraded",
            "当前 Python 缺少 tomli，无法检查 Codex 配置。",
            proposed_action="使用 Python 3.11+ 运行 doctor",
            path=str(path),
        )
    inaccessible = _inaccessible_config(check_id, path)
    if inaccessible is not None:
        return inaccessible
    if not path.is_file():
        return _check(
            check_id,
            "warn",
            "还没有配置。",
            fixable=True,
            proposed_action=action,
            path=str(path),
        )
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        return _unreadable_config(check_id, path, exc)
    except (UnicodeError, *_TOML_DECODE_ERRORS) as exc:
        return _check(
            check_id,
            "critical",
            f"配置文件内容有错误：{exc}",
            path=str(path),
        )
    servers = data.get("mcp_servers")
    if servers is None:
        return _check(
            check_id,
            "warn",
            "还没有配置 vivado-mcp。",
            fixable=True,
            proposed_action=action,
            path=str(path),
        )
    if not isinstance(servers, dict):
        return _check(check_id, "critical", "Codex 的 mcp_servers 不是 TOML 表。", path=str(path))
    name, entry = _find_server_entry(servers)
    if name is None:
        return _check(
            check_id,
            "warn",
            "还没有配置 vivado-mcp。",
            fixable=True,
            proposed_action=action,
            path=str(path),
        )
    if not _valid_server_entry(entry):
        return _check(
            check_id,
            "critical",
            f"{name!r} 这一项的 command 或 args 不是启动 vivado-mcp 的写法。",
            proposed_action=_ENTRY_ACTION.format(path=path, name=name),
            path=str(path),
            entry=name,
        )
    note = ""
    if isinstance(entry, dict) and "tool_timeout_sec" not in entry:
        note = (
            "提示：没有设置 tool_timeout_sec，Codex 可能不等综合、实现跑完就断开。"
            f"建议在这一项里加上 tool_timeout_sec = {CODEX_TOOL_TIMEOUT_SEC}。"
        )
    return _entry_check(check_id, name, entry, path, vivado_path, note)


def _atomic_write_with_backup(
    path: Path, text: str, *, expected_bytes: bytes | None
) -> Path | None:
    """以调用方读取到的原内容为 CAS 条件提交客户端配置，返回备份文件；新建文件时返回 ``None``。

    以前的备份内容不同时另存一份，不覆盖，也不拿它冒充这次修改前的内容。
    """
    suffix = _BACKUP_SUFFIX
    number = 1
    while expected_bytes is not None:
        backup = path.with_suffix(path.suffix + suffix)
        if not backup.exists() or backup.read_bytes() == expected_bytes:
            break
        number += 1
        suffix = f"{_BACKUP_SUFFIX}{number}"
    _atomic_write_text(path, text, expected_bytes=expected_bytes, backup_suffix=suffix)
    return backup if expected_bytes is not None else None


def _bom_of(original_bytes: bytes | None) -> str:
    """原文件带 BOM（Windows 记事本另存会加）时，写回也保留。"""
    return "\ufeff" if original_bytes and original_bytes.startswith(b"\xef\xbb\xbf") else ""


def _newline_of(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _server_entry(vivado_path: str | None) -> dict[str, object]:
    entry: dict[str, object] = {
        "command": sys.executable,
        "args": ["-m", "vivado_mcp"],
        "type": "stdio",
    }
    if vivado_path:
        entry["env"] = {"VIVADO_PATH": vivado_path}
    return entry


def _fix_claude_config(path: Path, vivado_path: str | None) -> Path | None:
    """添加 vivado-mcp 条目，或只改已有条目的 ``env.VIVADO_PATH``。返回备份文件。"""
    original_bytes = path.read_bytes() if path.is_file() else None
    content = original_bytes.decode("utf-8-sig") if original_bytes is not None else "{}"
    data = json.loads(content)
    if not isinstance(data, dict):
        raise ValueError("配置根节点不是 JSON 对象")
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError("mcpServers 不是 JSON 对象")
    name, existing = _find_server_entry(servers)
    if name is not None and not _valid_server_entry(existing):
        raise ValueError(f"已有无法验证的 {name!r} 条目，拒绝覆盖")
    if name is None:
        servers["vivado"] = _server_entry(vivado_path)
    elif vivado_path:
        env = existing.setdefault("env", {})
        if not isinstance(env, dict):
            raise ValueError(f"{name!r} 的 env 不是 JSON 对象")
        env["VIVADO_PATH"] = vivado_path
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    text = _bom_of(original_bytes) + text.replace("\n", _newline_of(content))
    return _atomic_write_with_backup(path, text, expected_bytes=original_bytes)


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


_TOML_VIVADO_PATH_RE = re.compile(
    r"""(["']?VIVADO_PATH["']?[ \t]*=[ \t]*)("(?:[^"\\\n]|\\.)*"|'[^'\n]*')"""
)


def _toml_env_candidates(content: str, name: str, value: str) -> Iterator[str]:
    """逐个给出“把 ``VIVADO_PATH`` 写进去”的改法，由调用方用解析器挑出正确的那个。

    标准库只能读 TOML，不能写；整份重写会丢掉用户的注释和排版，所以只改一处文字。
    """
    newline = _newline_of(content)
    for match in _TOML_VIVADO_PATH_RE.finditer(content):
        yield content[: match.start(2)] + value + content[match.end(2) :]
    setting = f"VIVADO_PATH = {value}"
    for match in re.finditer(r"^[ \t]*\[[^\[\]\n]*env[^\[\]\n]*\][^\r\n]*", content, re.M):
        yield content[: match.end()] + newline + setting + content[match.end() :]
    for match in re.finditer(r"env[\"']?[ \t]*=[ \t]*\{", content):
        for comma in (", ", " "):
            yield f"{content[: match.end()]} {setting}{comma}{content[match.end() :].lstrip()}"
    key = name if re.fullmatch(r"[\w-]+", name, re.A) else _toml_string(name)
    table = f"[mcp_servers.{key}.env]{newline}{setting}{newline}"
    yield content + ("" if content.endswith("\n") else newline) + newline + table


def _set_codex_vivado_path(content: str, data: dict, name: str, vivado_path: str) -> str:
    """只改 ``name`` 条目的 ``env.VIVADO_PATH``，其他文字原样保留。"""
    expected = copy.deepcopy(data)
    env = expected["mcp_servers"][name].setdefault("env", {})
    if not isinstance(env, dict):
        raise ValueError(f"{name!r} 的 env 不是 TOML 表")
    env["VIVADO_PATH"] = vivado_path
    for text in _toml_env_candidates(content, name, _toml_string(vivado_path)):
        try:
            if tomllib.loads(text) == expected:
                return text
        except tomllib.TOMLDecodeError:
            continue
    raise ValueError(f"没有找到安全的改法，请手动在 {name!r} 的 env 里设置 VIVADO_PATH")


def _fix_codex_config(path: Path, vivado_path: str | None) -> Path | None:
    """添加 vivado-mcp 条目，或只改已有条目的 ``env.VIVADO_PATH``。返回备份文件。"""
    if tomllib is None:
        raise RuntimeError("当前 Python 缺少 TOML 解析器")
    original_bytes = path.read_bytes() if path.is_file() else None
    content = original_bytes.decode("utf-8-sig") if original_bytes is not None else ""
    data = tomllib.loads(content) if content.strip() else {}
    servers = data.get("mcp_servers", {})
    if not isinstance(servers, dict):
        raise ValueError("mcp_servers 不是 TOML 表")
    name, existing = _find_server_entry(servers)
    if name is not None:
        if not _valid_server_entry(existing):
            raise ValueError(f"已有无法验证的 {name!r} 条目，拒绝覆盖")
        text = _set_codex_vivado_path(content, data, name, vivado_path) if vivado_path else content
        return _atomic_write_with_backup(
            path, _bom_of(original_bytes) + text, expected_bytes=original_bytes
        )
    lines = [
        "[mcp_servers.vivado]",
        'type = "stdio"',
        f"command = {_toml_string(sys.executable)}",
        'args = ["-m", "vivado_mcp"]',
        f"tool_timeout_sec = {CODEX_TOOL_TIMEOUT_SEC}",
    ]
    if vivado_path:
        lines.extend(
            [
                "",
                "[mcp_servers.vivado.env]",
                f"VIVADO_PATH = {_toml_string(vivado_path)}",
            ]
        )
    prefix = content.rstrip()
    newline = _newline_of(content)
    text = (prefix + newline * 2 if prefix else "") + newline.join(lines) + newline
    # 写入前必须由标准解析器验证生成结果。
    tomllib.loads(text)
    return _atomic_write_with_backup(
        path, _bom_of(original_bytes) + text, expected_bytes=original_bytes
    )


def _locate_vivado(vivado_path: str | None, home: Path) -> tuple[str | None, DoctorCheck]:
    """确定要检查哪个 Vivado：明确给出的路径、``VIVADO_PATH``、客户端配置、自动查找。"""
    check_id = "vivado_executable"
    env_path = (os.environ.get("VIVADO_PATH") or "").strip() if vivado_path is None else ""
    bad_env = f"VIVADO_PATH 指向的文件不存在：{env_path}。" if (
        env_path and executable_from_setting(env_path) is None
    ) else ""
    try:
        found = _explicit_executable(vivado_path)
        if found is None and (not env_path or bad_env):
            found = _configured_vivado(home) or find_installed_vivado()
            if found is None:
                raise FileNotFoundError("没有找到 Vivado。")
        resolved = normalize_path(os.path.abspath(found or find_vivado()))
    except FileNotFoundError as exc:
        message = str(exc) if vivado_path is not None else "没有找到 Vivado。" + bad_env
        return None, _check(
            check_id, "critical", message, proposed_action=_FIND_VIVADO_ACTION
        )
    version = get_vivado_version(resolved)
    label = "Vivado" if version == "unknown" else f"Vivado {version}"
    if bad_env:
        return resolved, _check(
            check_id,
            "warn",
            f"{bad_env}现在用的是 {label}：{resolved}",
            proposed_action="把环境变量 VIVADO_PATH 改成正确的路径，或者删掉它",
            path=resolved,
            version=version,
        )
    return resolved, _check(
        check_id, "ok", f"已找到 {label}：{resolved}", path=resolved, version=version
    )


def _collect_checks(
    vivado_path: str | None, port: int | None, home: Path
) -> tuple[list[DoctorCheck], str | None, int]:
    """返回 ``(检查结果, Vivado 路径, 检查用的端口)``。没有指定端口时用已经安装的端口。"""
    checks = [
        _check(
            "package_version",
            "ok" if __version__ != "unknown" else "degraded",
            f"vivado-mcp 版本：{__version__}",
            version=__version__,
        )
    ]
    resolved_vivado, vivado_check = _locate_vivado(vivado_path, home)
    checks.append(vivado_check)

    if resolved_vivado is None:
        port = port or DEFAULT_PORT
        skipped = "没有找到 Vivado，这一项没有检查。"
        checks.append(_check("vivado_init_tcl", "degraded", skipped))
        checks.append(_check("third_party_injection", "degraded", skipped))
    else:
        init_tcl = _resolve_init_tcl(resolved_vivado)
        try:
            init_content = (
                init_tcl.read_text(encoding="utf-8", errors="replace") if init_tcl.is_file() else ""
            )
            port = port or installed_port(init_content) or DEFAULT_PORT
            expected_script = to_tcl_script_path(_locate_server_script())
            has_marks = _BEGIN_MARK in init_content and _END_MARK in init_content
            current = (
                has_marks
                and re.search(rf"^set ::VMCP_PORT_PREF {port}\s*$", init_content, re.M)
                and expected_script in init_content
            )
            if _has_unclosed_injection(init_content):
                checks.append(
                    _check(
                        "vivado_init_tcl",
                        "warn",
                        f"{init_tcl} 里 vivado-mcp 那段代码缺少结束标记，需要手动处理。",
                        proposed_action=_UNCLOSED_HINT,
                        path=str(init_tcl),
                        port=port,
                    )
                )
            elif current:
                note = "" if port == DEFAULT_PORT else f"请告诉 AI 使用 {port} 端口。"
                checks.append(
                    _check(
                        "vivado_init_tcl",
                        "ok",
                        f"AI 可以连接你自己打开的 Vivado（端口 {port}）。{note}",
                        path=str(init_tcl),
                        port=port,
                    )
                )
            else:
                checks.append(
                    _check(
                        "vivado_init_tcl",
                        "warn",
                        (
                            f"已经安装过，但端口不是 {port}，或者 vivado-mcp 换了安装位置。"
                            if has_marks
                            else "还没有安装，AI 连接不了你自己打开的 Vivado。"
                        ),
                        fixable=True,
                        proposed_action=f"运行 {_FIX_COMMAND}"
                        + ("" if port == DEFAULT_PORT else f" --port {port}"),
                        path=str(init_tcl),
                        port=port,
                    )
                )
            vendor = _has_other_vendor_injection(init_content)
            if vendor:
                checks.append(
                    _check(
                        "third_party_injection",
                        "warn",
                        f"{init_tcl} 里还有 {vendor} 的代码，可能抢占同一个端口。",
                        proposed_action=(
                            f"如果连接不上，卸载 {vendor}，"
                            "或者给 vivado-mcp 换一个端口；这里不会改动它"
                        ),
                        vendor=vendor,
                        path=str(init_tcl),
                    )
                )
            else:
                checks.append(
                    _check(
                        "third_party_injection",
                        "ok",
                        "没有发现其他 MCP 产品的代码。",
                        path=str(init_tcl),
                    )
                )
        except OSError as exc:
            port = port or DEFAULT_PORT
            checks.append(
                _check(
                    "vivado_init_tcl",
                    "critical",
                    f"无法读取 {init_tcl}：{exc}",
                    proposed_action=_unreadable_action(init_tcl, exc),
                    path=str(init_tcl),
                )
            )
            checks.append(
                _check(
                    "third_party_injection",
                    "degraded",
                    "启动脚本读取不了，这一项没有检查。",
                    path=str(init_tcl),
                )
            )

    checks.append(_check_port(port))
    checks.append(_check_claude_config(home / ".claude.json", resolved_vivado))
    checks.append(_check_codex_config(home / ".codex" / "config.toml", resolved_vivado))
    checks = [
        # 配置文件本身有错时只能由用户改，不能只报错不说去哪里改
        replace(item, proposed_action=f"打开 {item.evidence['path']}，改正错误后再检查一次")
        if item.status == "critical" and item.proposed_action is None
        else item
        for item in _ignore_unused_client(checks)
    ]
    if resolved_vivado is None:
        # 这时 --fix 不会写客户端配置，不能让用户以为可以先单独处理它们
        action = "先处理上面的 Vivado，那条命令会一起设置好"
        checks = [
            replace(item, fixable=False, proposed_action=action) if item.fixable else item
            for item in checks
        ]
    elif vivado_path is not None:
        # 不带路径再运行时可能找到别的版本，给出的命令要和这次检查的对象一致
        command = f'{_FIX_COMMAND} "{resolved_vivado}"'
        checks = [
            replace(item, proposed_action=item.proposed_action.replace(_FIX_COMMAND, command))
            if item.fixable and item.proposed_action
            else item
            for item in checks
        ]
    return checks, resolved_vivado, port


def _check_port(port: int) -> DoctorCheck:
    if probe_vmcp_server("127.0.0.1", port):
        status, message, action = "ok", f"端口 {port} 上的 Vivado 可以连接。", None
        evidence = {"protocol_verified": True}
    else:
        state = _port_state("127.0.0.1", port)
        evidence = {"protocol_verified": False, "tcp_open": state != "closed"}
        if state == "closed":
            status, message, action = "ok", "Vivado 现在没有打开，不影响使用。", None
        elif state == "silent":
            status = "warn"
            message = f"端口 {port} 能连上，但没有应答。可能是 Vivado 正在忙，也可能是别的程序。"
            action = "如果 Vivado 正在执行命令，等它结束后再检查一次"
        else:
            status = "critical"
            message = f"端口 {port} 被别的程序占用。"
            other = 9998 if port != 9998 else 9997
            action = f"关闭那个程序，或者换一个端口，例如 vivado-mcp install --port {other}"
    return _check(
        "vivado_tcp_server",
        status,
        message,
        proposed_action=action,
        host="127.0.0.1",
        port=port,
        **evidence,
    )


def _ignore_unused_client(checks: list[DoctorCheck]) -> list[DoctorCheck]:
    """两个客户端通常只用一个。一个已经配好时，另一个没有配置文件不算问题。"""
    clients = {item.id: item for item in checks if item.id in ("mcp_claude_code", "mcp_codex")}
    if not any(item.status == "ok" for item in clients.values()):
        return checks
    return [
        replace(item, status="ok", message="没有找到配置文件。如果不用它，可以忽略。")
        if item.id in clients and item.fixable and not Path(item.evidence["path"]).exists()
        else item
        for item in checks
    ]


def _overall(checks: list[DoctorCheck]) -> tuple[str, int]:
    worst = max((_STATUS_RANK[item.status] for item in checks), default=0)
    if worst == 2:
        return "critical", 2
    if worst == 1:
        return "warning", 1
    return "ok", 0


def _fix_init_tcl(init_tcl: Path, vivado_path: str, port: int) -> str:
    """运行 install，返回给用户看的说明。"""
    existed = init_tcl.exists()
    # install 的人类输出不得污染 doctor --json。
    with contextlib.redirect_stdout(io.StringIO()):
        install(vivado_path=vivado_path, port=port)
    note = describe_backup(init_tcl) or ("" if existed else "新建")
    note = f"（{note}）" if note else ""
    return f"{init_tcl}{note}。已经打开的 Vivado 要重启后才生效"


def _with_update_result(check: DoctorCheck) -> DoctorCheck:
    """补上有没有新版本。状态不变：版本旧不等于环境有问题，不能影响退出码。"""
    latest = update_check.latest_version(wait=10.0)
    if latest is None:
        note, action = "没能从 GitHub 查到最新版本号，不知道有没有新版本。", None
    elif update_check.is_newer(latest):
        note, action = f"有新版本 {latest}。", update_check.upgrade_steps()
    else:
        note, action = "已经是最新版本。", None
    return replace(
        check,
        message=f"{__version__}，{note}",
        proposed_action=action,
        evidence={**check.evidence, "latest_version": latest},
    )


def run_doctor(
    vivado_path: str | None = None,
    port: int | None = None,
    *,
    fix: bool = False,
    client: str = "all",
    home: Path | None = None,
) -> DoctorReport:
    """运行诊断，可选执行安全、可审计的有限修复。

    ``port`` 留空时使用启动脚本里已经安装的端口，没有安装过则用 9999。
    """
    if port is not None:
        _require_valid_port(port)
    if client not in {"all", "claude-code", "codex"}:
        raise ValueError("client 必须是 all、claude-code 或 codex")
    update_check.start()  # 先在后台查，等其他项目检查完再取结果
    user_home = home if home is not None else Path.home()
    checks, resolved_vivado, used_port = _collect_checks(vivado_path, port, user_home)
    fixes: list[FixResult] = []
    if fix and resolved_vivado is None:
        # 找不到 Vivado 时什么都不改，否则客户端配置里会缺少 VIVADO_PATH。
        reason = "没有找到 Vivado" if vivado_path is None else "指定的 Vivado 路径无效"
        fixes.append(FixResult("vivado_executable", "failed", f"{reason}，没有修改任何文件。"))
    elif fix:
        by_id = {item.id: item for item in checks}
        init_check = by_id["vivado_init_tcl"]
        if init_check.fixable:
            try:
                done = _fix_init_tcl(Path(init_check.evidence["path"]), resolved_vivado, used_port)
                fixes.append(FixResult("vivado_init_tcl", "applied", done))
            except (FileNotFoundError, PermissionError, OSError) as exc:
                fixes.append(FixResult("vivado_init_tcl", "failed", f"启动脚本修改失败：{exc}"))

        client_fixes = {
            "mcp_claude_code": (
                "claude-code",
                user_home / ".claude.json",
                _fix_claude_config,
            ),
            "mcp_codex": ("codex", user_home / ".codex" / "config.toml", _fix_codex_config),
        }
        for check_id, (client_name, path, fixer) in client_fixes.items():
            item = by_id[check_id]
            if client not in {"all", client_name} or not item.fixable:
                continue
            try:
                backup = fixer(path, resolved_vivado)
                note = f"（原文件备份为 {backup}）" if backup else "（新建）"
                fixes.append(FixResult(check_id, "applied", f"{path}{note}"))
            except (
                OSError,
                UnicodeError,
                ValueError,
                RuntimeError,
                json.JSONDecodeError,
                *_TOML_DECODE_ERRORS,
            ) as exc:
                fixes.append(FixResult(check_id, "failed", f"{client_name} 配置修改失败：{exc}"))

        checks, _, _ = _collect_checks(vivado_path, used_port, user_home)

    if update_check.enabled():
        checks = [
            _with_update_result(item) if item.id == "package_version" else item for item in checks
        ]
    overall_status, exit_code = _overall(checks)
    if any(item.status == "failed" for item in fixes):
        overall_status, exit_code = "critical", 2
    return DoctorReport(
        schema_version=_SCHEMA_VERSION,
        package_version=__version__,
        overall_status=overall_status,
        exit_code=exit_code,
        checks=checks,
        fixes=fixes,
    )


_LABELS = {
    "ok": "[正常 OK]",
    "warn": "[注意 WARN]",
    "degraded": "[未检查 SKIPPED]",
    "critical": "[错误 ERROR]",
}
_TITLES = {
    "package_version": "版本 Version",
    "vivado_executable": "Vivado",
    "vivado_init_tcl": "启动脚本 Startup script",
    "third_party_injection": "其他插件 Other plugins",
    "vivado_tcp_server": "连接 Connection",
    "mcp_claude_code": "Claude Code",
    "mcp_codex": "Codex",
}
# 正常时没有信息量，只在有问题时显示
_QUIET_WHEN_OK = {"package_version", "third_party_injection"}


def format_report(report: DoctorReport, *, as_json: bool = False) -> str:
    """格式化人类文本或稳定 JSON。文字以中文为主，关键处带简短英文。"""
    if as_json:
        return json.dumps(report.to_dict(), ensure_ascii=False, indent=2)
    lines = [f"vivado-mcp {report.package_version} 自检 Self-check"]
    for item in report.checks:
        if "latest_version" in item.evidence:
            label = "[更新 UPDATE]" if item.proposed_action else _LABELS[item.status]
            lines.append(f"{label} {_TITLES[item.id]}：{item.message}")
            if item.proposed_action:
                lines.append(f"    怎么更新 Update：{item.proposed_action}")
            continue
        if item.status == "ok" and item.id in _QUIET_WHEN_OK:
            continue
        lines.append(f"{_LABELS[item.status]} {_TITLES[item.id]}：{item.message}")
        if item.proposed_action and item.status != "ok":
            lines.append(f"    怎么办 Fix：{item.proposed_action}")
    for status, heading in (
        ("applied", "本次修改 Changed files:"),
        ("failed", "没有完成 Not done:"),
    ):
        messages = [item.message for item in report.fixes if item.status == status]
        if messages:
            lines += ["", heading, *(f"  {message}" for message in messages)]
    lines += ["", *_closing_lines(report)]
    return "\n".join(lines)


def _closing_lines(report: DoctorReport) -> list[str]:
    """结尾：中英文各一行。README 告诉用户，最后一行出现“可以使用了”就是装好了。"""
    if report.exit_code == 0:
        restart_en, restart = (
            ("Restart your AI assistant, then tell it", "请重启 AI 助手，然后对它说")
            if report.fixes
            else ("Tell your AI assistant", "对 AI 助手说")
        )
        return [
            f"Ready. {restart_en}: Open the Vivado GUI and tell me its version.",
            f"可以使用了。{restart}：打开 Vivado 图形界面，告诉我版本号。",
        ]
    failed = {item.id for item in report.fixes if item.status == "failed"}
    count = len(failed | {item.id for item in report.checks if item.status in ("warn", "critical")})
    if not count:
        return [
            "Some checks were skipped. See above.",
            "有的项目没能检查，原因见上面。",
        ]
    return [
        f"{count} {'problem' if count == 1 else 'problems'} left. See the Fix lines above.",
        f"还有 {count} 个问题需要处理，请看上面的“怎么办”。",
    ]
