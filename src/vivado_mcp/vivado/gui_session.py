"""GuiSession：连接到 Vivado GUI 的 TCP 会话。

两种启动方式：
1. ``attach_only=False`` （默认）—— MCP 自己 spawn ``vivado -mode gui``，
   GUI 启动时 source 注入脚本开启 TCP server，然后 MCP 连上。用户**会看到 Vivado 图标**。
2. ``attach_only=True`` —— 假设用户已手动打开 Vivado（需先 ``vivado-mcp install``
   让 init.tcl 自动开 server），MCP 直接 TCP 连。

协议：length-prefix framing（4 字节 big-endian + UTF-8 payload）
- 请求 payload = Tcl 命令文本
- 响应 payload = JSON: ``{"rc": int, "output": string}``
"""

from __future__ import annotations

import asyncio
import atexit
import codecs
import errno
import importlib.resources
import json
import logging
import os
import re
import shutil
import socket
import tempfile
import time
import uuid
from collections.abc import Collection
from dataclasses import replace
from datetime import datetime
from enum import Enum
from pathlib import Path

from vivado_mcp.config import (
    executable_is_missing,
    spawn_error_message,
    vivado_not_found_message,
)
from vivado_mcp.tcl_scripts import QUERY_CURRENT_PROJECT, QUERY_VIVADO_PROCESS
from vivado_mcp.vivado import win32_dialogs
from vivado_mcp.vivado.base_session import (
    BaseSession,
    SessionBusyError,
    SessionState,
    closing_message,
    kill_process_tree,
    vivado_child_env,
)
from vivado_mcp.vivado.tcl_utils import (
    TclResult,
    clean_output,
    decode_vivado_output,
    require_command,
    to_tcl_script_path,
)

logger = logging.getLogger(__name__)

# 默认最大响应大小（10MB）
_MAX_RESPONSE_BYTES = 10 * 1024 * 1024

# 握手响应合理上限(超过这个值 = 端口上是别的协议,把 ASCII 当 length 解释)
_HANDSHAKE_MAX_RESP = 8192

# 进程退出兜底:记录所有临时 tcl 脚本,强杀 MCP 时也会被 atexit 清掉
# 避免 /tmp/tmp*.tcl 堆积。正常路径 stop() 会主动 unlink 并从此集合移除。
_TMP_SCRIPTS: set[str] = set()

# 正在 spawn、尚未注册进 SessionManager._sessions 的目标端口集合。
# list_sessions 外部探测据此跳过,避免把自己正在启动的 GUI 误报为 external。
# start() 在 spawn 后登记,连接循环结束(成功/失败)即移除。
# 已知窗口(审计 P3,接受现状):普通 set 非引用计数 —— 同端口并发 spawn 时
# (AI 重试/双发),先结束的 start 在 finally discard 会摘掉后者的标记,后者
# 余下启动窗口内可能被外部探测误报为 external 一次。瞬时且无害:同端口的
# 第二个 spawn 本就注定 bind 失败,不值得为此换 Counter。
_PENDING_SPAWN_PORTS: set[int] = set()

# current_project 一次性查询(PRD A2)的独立短连接超时。模块级常量便于测试覆盖。
_CURPROJ_TIMEOUT = 5.0
# 真实 vivado pid / pwd 一次性查询的超时。
_PROC_QUERY_TIMEOUT = 5.0

# 自动关闭的弹窗白名单:标题必须完全相等。其他弹窗只报告,不发按键。
_AUTO_DISMISS_TITLES = frozenset({"Unable to Open File"})
_DIALOG_POLL_INTERVAL = 1.0  # 巡检间隔
_DIALOG_MIN_AGE = 1.0  # 窗口存在这么久才发 Esc,给它留出完成创建的时间
_DIALOG_RETRY_INTERVAL = 2.0  # 同一窗口两次 Esc 的最小间隔
_DIALOG_MAX_ATTEMPTS = 3  # 同一窗口最多发几次 Esc
_DIALOG_SETTLE_POLLS = 5  # 命令结束后,再确认几次发过 Esc 的窗口是否消失
_DIALOG_SETTLE_INTERVAL = 0.1
_DIALOG_JOIN_TIMEOUT = 2.0  # 等巡检任务收尾的上限

# 仿真打印($display)不进 Tcl 返回值,只进 -log 文件。命令位置出现这些命令时附日志增量。
# 后面必须跟空白、命令结束符或串尾,所以 run_tcl / launch_runs / get_runs 都不匹配。
_SIM_COMMAND_RE = re.compile(
    r"(?:^|[;\[{])\s*(?:run|launch_simulation|relaunch_sim)(?=[\s;\]}]|$)", re.M
)
_SIM_LOG_MAX_CHARS = 8000

_LAST_COMMAND_CHARS = 200
_EXIT_WAIT_TIMEOUT = 2.0  # 连接断开后等外层进程退出、拿退出码的上限
_CRASH_FILE_LIMIT = 10
_REFUSED_GRACE = 3.0  # attach 时端口没人监听,最多再等这么久(Vivado 可能刚打开)


class PortState(Enum):
    """连一次端口、发一次握手得到的结论。"""

    CLOSED = "closed"  # 没有程序在监听
    VMCP = "vmcp"  # 是本项目的服务
    SILENT = "silent"  # 连得上但不回答:Vivado 正忙,或者别的程序
    OTHER = "other"  # 回答不对或直接断开:别的程序


def _safe_session_id(session_id: str) -> str:
    """把 session_id 收敛成可放进文件名的字符。"""
    return re.sub(r"[^a-zA-Z0-9_-]", "_", session_id)[:64] or "session"


def startup_log_dir() -> Path:
    """GUI 启动日志目录；``VIVADO_MCP_LOG_DIR`` 优先于系统临时目录。"""
    return Path(
        os.environ.get(
            "VIVADO_MCP_LOG_DIR",
            str(Path(tempfile.gettempdir()) / "vivado-mcp" / "logs"),
        )
    ).expanduser().resolve()


def _new_startup_log_path(session_id: str) -> Path:
    """生成独立诊断目录中的唯一日志路径；目录由启动方创建。"""
    root = startup_log_dir()
    safe_id = _safe_session_id(session_id)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return root / f"vivado_{safe_id}_{stamp}_{uuid.uuid4().hex}.log"


def _new_session_workdir(session_id: str) -> tuple[Path | None, str]:
    """创建本次 spawn 专用的工作目录,返回 (目录, 退回原因)。

    Vivado 2019.x 在非 ASCII 路径下可能崩溃,所以临时目录含非 ASCII 字符时不用它。
    无法使用时返回 ``(None, 原因)``,调用方退回继承 MCP 进程的目录。
    """
    try:
        root = Path(tempfile.gettempdir()).resolve() / "vivado-mcp" / "sessions"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = root / f"{_safe_session_id(session_id)}_{stamp}_{uuid.uuid4().hex[:8]}"
        if not str(path).isascii():
            reason = f"临时目录含中文或其他非英文字符: {path}"
        else:
            path.mkdir(parents=True)
            return path, ""
    except OSError as exc:
        reason = f"创建工作目录失败: {exc}"
    logger.warning("会话 '%s' 退回继承调用方工作目录: %s", session_id, reason)
    return None, reason


def _decode_log_bytes(raw: bytes, clipped: bool) -> str:
    """解码从日志中间读出的字节段。``clipped`` 表示开头可能切开了多字节字符。

    窗口可能从半个多字节字符开始，文件末尾也可能仍在写入。
    先对齐编码边界，避免有效 UTF-8 因截断而整段误走系统 ANSI 回退。
    """
    encodings = ("utf-8", "mbcs") if os.name == "nt" else ("utf-8",)
    for encoding in encodings:
        for skip in range(min(4, len(raw)) if clipped else 1):
            decoder = codecs.getincrementaldecoder(encoding)()
            try:
                decoder.decode(raw[skip:], final=False)
            except UnicodeDecodeError:
                continue
            pending, _ = decoder.getstate()
            aligned = raw[skip:len(raw) - len(pending)]
            return decode_vivado_output(aligned)
    return decode_vivado_output(raw)


def _tail_text_file(path: Path | None, max_chars: int = 4000) -> str:
    """只读取有界日志尾部；读取失败不覆盖原始启动错误。"""
    if path is None or max_chars <= 0:
        return ""
    max_bytes = max_chars * 4
    try:
        with path.open("rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            offset = max(0, size - max_bytes)
            handle.seek(offset)
            raw = handle.read(min(size, max_bytes))
    except FileNotFoundError:
        # Vivado 尚未进入日志初始化阶段时，这是正常诊断信息。
        return ""
    except OSError as exc:
        logger.warning("读取启动日志 %s 失败，保留原始启动错误: %s", path, exc)
        return ""
    return _decode_log_bytes(raw, offset > 0)[-max_chars:].strip()


def _read_log_delta(path: Path, offset: int, max_chars: int) -> tuple[str, int, bool]:
    """读取日志从 offset 起新增的内容,返回 ``(尾部文本, 新增字节数, 是否截断)``。

    只读有界尾部,读取限制作用在字节 IO 上。读取失败时抛 OSError,由调用方降级。
    """
    max_bytes = max_chars * 4
    with path.open("rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        if size < offset:
            # 日志变短说明被轮转或截断,文件里全是发送命令之后的内容。
            logger.warning("日志 %s 比命令发送前短(%d < %d),从头读取", path, size, offset)
            offset = 0
        total = size - offset
        if total <= 0:
            return "", 0, False
        start = max(offset, size - max_bytes)
        handle.seek(start)
        raw = handle.read(size - start)
    text = _decode_log_bytes(raw, start > 0)
    truncated = start > offset or len(text) > max_chars
    return text[-max_chars:].strip(), total, truncated


def _describe_text_file(path: Path | None) -> str:
    """同时报告日志路径和状态，明确区分未创建与无法读取。"""
    if path is None:
        return "<未分配>"
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return f"{path} (NOT_CREATED，尚未创建)"
    except OSError as exc:
        logger.warning("检查启动日志 %s 失败: %s", path, exc)
        return f"{path} (状态读取失败: {exc})"
    return f"{path} (已存在，{size} 字节)"


def format_death_report(report: dict) -> str:
    """把退出诊断转成中文文本。文字保持中性:只说退出码,不断言是崩溃。"""
    sid = report.get("session_id", "?")
    code = report.get("exit_code")
    if code is None:
        head = f"[ERROR] 会话 '{sid}' 的 Vivado 连接已断开,可能已退出,退出码未知。"
    elif code == 0:
        head = f"[ERROR] 会话 '{sid}' 的 Vivado 已退出:正常退出(退出码 0)。"
    else:
        head = f"[ERROR] 会话 '{sid}' 的 Vivado 已退出:异常退出(退出码 {code})。"
    lines = [head, f"模式: {report.get('mode', '未知')}"]
    for label, key in (
        ("vivado_pid", "vivado_pid"),
        ("launcher_pid", "launcher_pid"),
        ("工作目录", "cwd"),
        ("最后一条命令", "last_command"),
        ("运行时长(秒)", "uptime_seconds"),
        ("说明", "note"),
    ):
        value = report.get(key)
        if value not in (None, ""):
            lines.append(f"{label}: {value}")
    if "crash_files" in report:
        files = report["crash_files"]
        lines.append(
            "hs_err 文件: " + ", ".join(files)
            if files
            else "hs_err 文件: 工作目录下未找到(若执行过 Tcl cd,可能在其他目录)"
        )
    if report.get("hs_err_text"):
        lines.append(f"hs_err 正文:\n{report['hs_err_text']}")
    for label, path_key, tail_key in (
        ("Vivado 日志", "startup_log", "log_tail"),
        ("启动器日志", "launcher_log", "launcher_tail"),
    ):
        if report.get(path_key):
            lines.append(f"{label}: {_describe_text_file(Path(report[path_key]))}")
        if report.get(tail_key):
            lines.append(f"{label}尾部:\n{report[tail_key]}")
    lines.append("处理: start_session 用同一 id 可重新启动;stop_session 清理并清除这条记录。")
    return "\n".join(lines)


def _make_probe_payload() -> tuple[str, bytes]:
    """生成一次性握手探测 payload:(magic token, 未加 length 头的 payload 字节)。

    vmcp 服务端会把 ``puts`` 的 token 反射进响应 output(captured_buf 路径),
    校验方用 :func:`_verify_probe_resp` 验反射。probe(同步)与 _probe_peer(异步)
    **必须共用**这一份逻辑 —— 0.3.21 token 校验只打在 probe 漏了异步这半边,
    正是 B16「逻辑 fork 改一处漏一处」的重演。
    """
    token = "VMCP_PROBE_" + uuid.uuid4().hex[:16]
    return token, f"puts {token}".encode("utf-8")


def _verify_probe_resp(obj: object, token: str) -> bool:
    """校验握手响应:必须是含 rc/output 的 dict,且 output 反射了本次 token。

    仅验"dict + rc/output 字段"挡不住 VMware vNIC 等假阳性 listener
    (0.3.21 真机实测),必须验响应**内容**包含本次探测的随机 token。
    """
    if not (isinstance(obj, dict) and "rc" in obj and "output" in obj):
        return False
    return token in str(obj.get("output", ""))


def _recv_exact(sock: socket.socket, n: int) -> bytes | None:
    """同步阻塞收满 n 字节,失败返回 None。"""
    buf = bytearray()
    while len(buf) < n:
        try:
            chunk = sock.recv(n - len(buf))
        except (OSError, socket.timeout):
            return None
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def probe_vmcp_server(host: str, port: int, timeout: float = 0.5) -> bool:
    """同步探测 host:port 是否在跑 vivado-mcp 的 length-prefix TCP server。

    用 ``puts VMCP_PROBE_<uuid>`` 发起握手 —— vmcp 服务端会把 token 反射到
    响应 output(走 captured_buf 路径),probe 验响应 output 含该 uuid 才算
    vmcp 兼容。无副作用、只读探测。

    0.3.21 修:加 magic token 验证。0.3.19 实测中曾观察到 VMware vNIC 虚拟
    接口 listener 在某种 Windows 多接口/firewall race 下被错判为 vmcp server
    (PID 6408 绑 192.168.159.1:10000)。仅验"响应是 dict + 有 rc/output 字段"
    挡不住此类假阳性,必须验响应**内容**包含本次探测的随机 token。

    Returns:
        True 表示成功握手且响应 output 含 magic token(对面是同协议 server);
        False 表示连不上 / 协议不匹配 / 响应 output 缺 magic。
    """
    token, payload = _make_probe_payload()
    header = len(payload).to_bytes(4, "big")
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(header + payload)
            hdr = _recv_exact(s, 4)
            if hdr is None:
                return False
            resp_len = int.from_bytes(hdr, "big")
            if resp_len <= 0 or resp_len > _HANDSHAKE_MAX_RESP:
                return False
            body = _recv_exact(s, resp_len)
            if body is None:
                return False
            obj = json.loads(body.decode("utf-8"))
            # magic token 反射校验:挡掉 echo-type / 非 vmcp 服务的假阳性
            return _verify_probe_resp(obj, token)
    except (OSError, socket.timeout, json.JSONDecodeError, UnicodeDecodeError):
        return False


def _query_short_connection(
    host: str, port: int, script: str, timeout: float
) -> tuple[str | None, str]:
    """一次性独立短连接执行 Tcl 脚本,返回 ``(output, 失败原因)``。

    **绝不走会话主连接**:主连接上的查询一旦超时,迟到的响应会残留在流上,
    让后续所有 execute 的请求/响应永久错位一格(0.3.22 审计 P1,fake server
    实测复现)。本函数与 :func:`probe_vmcp_server` 同款同步收发:
    连接 → 发一帧 → 读一帧 → 关闭,失败即丢弃连接。
    """
    payload = script.encode("utf-8")
    header = len(payload).to_bytes(4, "big")
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(header + payload)
            hdr = _recv_exact(s, 4)
            if hdr is None:
                return None, f"读响应头失败(对端关闭或 {timeout}s 超时)"
            resp_len = int.from_bytes(hdr, "big")
            if resp_len <= 0 or resp_len > _HANDSHAKE_MAX_RESP:
                return None, f"响应长度非法: {resp_len}"
            body = _recv_exact(s, resp_len)
            if body is None:
                return None, f"读响应体失败(对端关闭或 {timeout}s 超时)"
            obj = json.loads(body.decode("utf-8"))
    except (OSError, socket.timeout) as e:
        return None, f"连接/收发失败: {e}"
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        return None, f"响应解析失败: {e}"
    if not isinstance(obj, dict):
        return None, f"响应不是 JSON 对象,前 200 字: {str(obj)[:200]!r}"
    return str(obj.get("output", "")), ""


def _query_current_project(
    host: str, port: int, timeout: float = _CURPROJ_TIMEOUT
) -> tuple[str, str] | None:
    """一次性独立短连接查询 current_project(PRD A2 横幅提示用)。

    Returns:
        ``(工程名, 工程目录)``:无项目时工程名为 ``""``,目录取不到时为 ``""``;
        任何失败返回 None 并 logger.warning 具体原因 —— 失败只意味着 banner 无提示。
    """
    output, reason = _query_short_connection(host, port, QUERY_CURRENT_PROJECT, timeout)
    if output is None:
        logger.warning("current_project 查询失败,banner 省略项目提示: %s", reason)
        return None

    name: str | None = None
    directory = ""
    for line in output.splitlines():
        if line.startswith("VMCP_CURPROJ:"):
            name = line[len("VMCP_CURPROJ:"):].strip()
        elif line.startswith("VMCP_CURPROJ_DIR:"):
            directory = line[len("VMCP_CURPROJ_DIR:"):].strip()
    if name is not None:
        return name, directory
    logger.warning(
        "current_project 查询输出缺 VMCP_CURPROJ 标记,前 200 字: %r",
        output[:200],
    )
    return None


def _query_vivado_process(
    host: str, port: int, timeout: float = _PROC_QUERY_TIMEOUT
) -> tuple[int | None, str | None, str | None, str | None, str]:
    """一次性独立短连接查询真实 vivado pid、pwd、归属标记和版本。

    Returns:
        ``(pid, pwd, 归属标记, 版本, 失败原因)``。标记为空串表示不是 MCP 启动的,
        None 表示没得到回答。
    """
    output, reason = _query_short_connection(host, port, QUERY_VIVADO_PROCESS, timeout)
    if output is None:
        return None, None, None, None, reason

    pid: int | None = None
    cwd: str | None = None
    spawn: str | None = None
    version: str | None = None
    for line in output.splitlines():
        if line.startswith("VMCP_PROC_PID:"):
            value = line[len("VMCP_PROC_PID:"):].strip()
            pid = int(value) if value.isdecimal() else None
        elif line.startswith("VMCP_PROC_CWD:"):
            cwd = line[len("VMCP_PROC_CWD:"):].strip() or None
        elif line.startswith("VMCP_PROC_SPAWN:"):
            spawn = line[len("VMCP_PROC_SPAWN:"):].strip()
        elif line.startswith("VMCP_PROC_VERSION:"):
            version = line[len("VMCP_PROC_VERSION:"):].strip() or None
    if pid is None:
        return None, cwd, spawn, version, f"输出缺 VMCP_PROC_PID 标记,前 200 字: {output[:200]!r}"
    return pid, cwd, spawn, version, ""


def _cleanup_tmp_scripts_atexit() -> None:
    """atexit 钩子:清理遗留的临时 Tcl 脚本。"""
    for path in list(_TMP_SCRIPTS):
        try:
            os.unlink(path)
        except OSError:
            pass
    _TMP_SCRIPTS.clear()


atexit.register(_cleanup_tmp_scripts_atexit)


def _locate_server_script() -> Path:
    """定位打包进 wheel 的 vivado_mcp_server.tcl 文件。

    优先级：
    1. 与源码同级的 scripts/ 目录（editable 安装 / 源码运行）
    2. 已安装的 wheel 内的 ``vivado_mcp/scripts/``（importlib.resources）
    """
    # 路径 1：仓库根的 scripts/（editable 模式）
    here = Path(__file__).resolve().parent
    # here = .../vivado_mcp/vivado/，上上级是仓库根
    candidate = here.parent.parent.parent / "scripts" / "vivado_mcp_server.tcl"
    if candidate.is_file():
        return candidate

    # 路径 2：package data（wheel 安装模式）
    try:
        with importlib.resources.as_file(
            importlib.resources.files("vivado_mcp").joinpath(
                "scripts/vivado_mcp_server.tcl"
            )
        ) as p:
            if p.is_file():
                return p
    except (ModuleNotFoundError, FileNotFoundError, AttributeError):
        pass

    raise FileNotFoundError(
        "找不到 vivado_mcp_server.tcl。请重新安装 vivado-mcp 或检查包完整性。"
    )


class GuiSession(BaseSession):
    """连接到 Vivado GUI 的 TCP 会话。"""

    def __init__(
        self,
        vivado_path: str,
        session_id: str = "default",
        port: int = 0,
        attach_only: bool = False,
    ):
        super().__init__(vivado_path=vivado_path, session_id=session_id)
        # 端口意图哨兵(B 方案):
        #   port == 0 = 未指定 → auto-alloc 一个空闲端口 spawn 全新独立实例,**跳过 probe**
        #               (多开正解:连开两次 = 两个独立 GUI,不会被 probe 抢成 attach)
        #   port  > 0 = 显式目标端口 → 先 probe→命中则 attach,否则 spawn 并绑该确切端口
        # attach 模式下 port 始终是要连的显式端口(attach 本就需知道连哪)。
        self._port_preference = port
        self._attach_only = attach_only
        # probe-then-attach 命中外部 GUI(用户手动启动 + init.tcl 已注入)时为 True
        # 与 _attach_only 区别:_attach_only 是用户显式请求,_attached_external
        # 是 mode="gui" 时的隐式 attach。两者对 mode/stop 行为意义相同。
        self._attached_external: bool = False
        self._proc: asyncio.subprocess.Process | None = None
        # auto-alloc 出来的确切端口(port==0 路径);显式端口路径下保持 None。
        self._allocated_port: int | None = None
        # spawn 的外层进程 pid(vivado.bat 的 cmd),供 stop() 在 self._proc 引用丢失时
        # 按 pid 精杀进程树。attach / 命中外部 GUI 路径本就不 spawn,保持 None,
        # 被 stop 双守卫挡住。
        self._launcher_pid: int | None = None
        # 真实 vivado.exe 的 pid(Tcl [pid]),查询失败时为 None。
        self._vivado_pid: int | None = None
        # 本次 spawn 的归属标记,随环境变量和临时脚本带进子进程;连上后核对,
        # 防止把占着端口的别人的 Vivado 当成自己的。
        self._spawn_token: str = ""
        # 连上的 Vivado 报告的标记。None = 没得到回答。
        self._reported_token: str | None = None
        # 连上的 Vivado 报告的版本,查不到时为 None。attach 时它可能和配置的不是同一个。
        self._vivado_version: str | None = None
        # 实际工作目录:优先用 Tcl [pwd],查询失败时 spawn 路径用传给子进程的目录。
        self._cwd: str | None = None
        # 本实例专用工作目录;退回继承调用方目录或 attach 时为 None。
        self._workdir: Path | None = None
        self._workdir_warning: str = ""
        # 弹窗巡检任务;它只观察在途任务,不碰 _lock / _inflight_task / reader。
        self._dialog_watcher: asyncio.Task[None] | None = None
        # 已关闭但还没告诉调用方的弹窗数,归属 _last_command。
        self._dismissed_dialogs: int = 0
        # 之前超时的命令留下的说明,还没能附到任何结果上。
        self._late_dialog_note: str = ""
        self._last_command: str = ""
        # 第一次生成退出诊断的时刻,用来冻结运行时长。
        self._ended_at: float | None = None
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._connected_port: int | None = None
        self._lock = asyncio.Lock()
        self._closing = False
        # 调用方超时不能取消底层读帧；否则迟到响应会被下一条命令误收。
        self._inflight_task: asyncio.Task[TclResult] | None = None
        self._response_phase: str | None = None
        self._tmp_script: str | None = None
        # 上一条 execute 超时且响应尚未收到时为 True(下次成功收到一帧即清除)。
        # list_sessions 探活守卫据此跳过 fresh probe:Vivado 单线程 event loop
        # 正在跑已超时的长命令时,新连接得不到服务,1s 探活必然落空 ≠ 挂死。
        self._pending_response: bool = False
        self._startup_log_path: Path | None = None
        self._launcher_log_path: Path | None = None

    @property
    def mode(self) -> str:
        # 实际行为而非用户请求:外部 attach(显式 attach_only 或 probe 命中)
        # 都报 "attach",让上层(AI / list_sessions)能直接看出命令落到哪
        if self._attach_only or self._attached_external:
            return "attach"
        return "gui"

    @property
    def connected_port(self) -> int | None:
        """已连接的 TCP 端口(尚未连接为 None)。"""
        return self._connected_port

    @property
    def attached_external(self) -> bool:
        """是否 attach 到了非 MCP spawn 的 Vivado(用户手动启动 + init.tcl)。"""
        return self._attached_external

    @property
    def pid(self) -> int | None:
        """本 session spawn 的外层进程 pid(attach / 外部命中路径为 None)。"""
        return self._launcher_pid

    def status_dict(self) -> dict:
        """在基类字段上补 pid 和工作目录,便于 list_sessions / 诊断定位实例。"""
        d = super().status_dict()
        d["vivado_pid"] = self._vivado_pid
        if self._vivado_version is not None:
            d["vivado_version"] = self._vivado_version
        if self.mode == "attach":
            # 配置里的路径不一定是连上的这个 Vivado
            d.pop("vivado_path", None)
        if self._launcher_pid is not None:
            d["launcher_pid"] = self._launcher_pid
        if self._cwd is not None:
            d["cwd"] = self._cwd
        if self.is_alive and self._vivado_pid is not None:
            dialogs = win32_dialogs.list_dialogs(self._vivado_pid)
            if dialogs:
                d["blocking_dialogs"] = [w.title for w in dialogs]
                d["main_window_disabled"] = win32_dialogs.main_window_disabled(
                    self._vivado_pid
                )
        if self._startup_log_path is not None:
            d["startup_log"] = str(self._startup_log_path)
        if self._launcher_log_path is not None:
            d["launcher_log"] = str(self._launcher_log_path)
        return d

    def _startup_diagnostics(self) -> str:
        """失败消息共用双日志诊断，不向正常状态列表填入日志正文。"""
        details = (
            f"\n启动日志: {_describe_text_file(self._startup_log_path)}"
            f"\n启动器日志: {_describe_text_file(self._launcher_log_path)}"
        )
        log_tail = _tail_text_file(self._startup_log_path)
        launcher_tail = _tail_text_file(self._launcher_log_path)
        if log_tail:
            details += f"\n启动日志尾部:\n{log_tail}"
        if launcher_tail:
            details += f"\n启动器日志尾部:\n{launcher_tail}"
        return details

    @staticmethod
    def _alloc_free_port() -> int:
        """bind(("127.0.0.1", 0)) 抢一个 OS 分配的空闲端口号,立即释放后返回。

        留一个极小的 TOCTOU 竞争窗口(取号→释放→tcl server 真正 bind 之间别的
        进程可能抢走),但这是**可观测失败**:tcl server 绑不上会退出 + Python 连
        该端口超时报错,不会像旧池逻辑那样静默串台连到别人的端口。
        """
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]
        finally:
            s.close()

    @property
    def is_alive(self) -> bool:
        if self._state in (SessionState.DEAD, SessionState.STOPPED):
            return False
        if self._writer is None:
            return False
        # 对端正常关闭(FIN)时 StreamWriter 不会自动关,要看 reader 是否已读到 EOF。
        # 用户手动关 GUI、Tcl exit 都走这条路,此后这条连接不可能再有响应。
        if isinstance(self._reader, asyncio.StreamReader) and self._reader.at_eof():
            return False
        # StreamWriter.is_closing() 反映 socket 状态
        return not self._writer.is_closing()

    async def _try_attach_existing(
        self,
        port: int,
        timeout: float = 3.0,
    ) -> PortState:
        """非 attach 模式下,试探 port 上是否已有 vivado-mcp server。

        命中(连得上 + 握手通过)→ reader/writer/_connected_port 就绪,设
        ``_attached_external=True``,返回 ``VMCP``。
        其他情况 → 释放半开连接,返回端口的状态。

        修复 0.3.19 Bug:防止用户已装 init.tcl 且手动开了 GUI 时,MCP
        spawn 一份新 Vivado,但 Python 端"先连上 9999 谁就赢"的逻辑
        把客户端连到原 GUI,新 spawn 出来的进程变成孤儿。
        """
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", port),
                timeout=timeout,
            )
        except (ConnectionRefusedError, asyncio.TimeoutError, OSError):
            return PortState.CLOSED

        state = await self._probe_peer(reader, writer)
        if state is not PortState.VMCP:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            return state

        self._reader = reader
        self._writer = writer
        self._connected_port = port
        self._attached_external = True
        return PortState.VMCP

    async def _take_over_port(self, port: int, timeout: float) -> bool:
        """显式端口:已有 Vivado 就接管,返回 True;端口空着返回 False,由调用方启动新的。

        端口被占时新启动的 Vivado 绑不上,只会白等到超时。所以别的程序占着就立刻报错;
        连得上但不回答的多半是正忙的 Vivado,等它空闲后接管。
        """
        deadline = time.monotonic() + timeout
        others = 0
        while True:
            state = await self._try_attach_existing(port, timeout=3.0)
            if state in (PortState.VMCP, PortState.CLOSED):
                return state is PortState.VMCP
            if state is PortState.OTHER:
                others += 1
                # 对方可能刚好在退出,隔一会再确认一次
                if others >= 2:
                    raise RuntimeError(
                        f"端口 {port} 被别的程序占用,没有启动 Vivado。"
                        "请改用 start_session(port=0),会自动分配空闲端口。"
                    )
            if time.monotonic() >= deadline:
                raise RuntimeError(self._silent_port_message(port, timeout))
            await asyncio.sleep(0.5)

    @staticmethod
    def _silent_port_message(port: int, timeout: float) -> str:
        return (
            f"端口 {port} 有程序在监听,但 {timeout:g}s 内没有应答。"
            "可能是 Vivado 正在执行长命令,等它空闲后重试;"
            "如果是别的程序占用了端口,请改用 start_session(port=0) 启动独立的 Vivado。"
        )

    async def start(self, timeout: float = 120.0) -> str:
        """启动 Vivado GUI（或 attach 已有实例），建立 TCP 连接。"""
        if self.is_alive:
            return f"会话 '{self.session_id}' 已在运行中。"

        # 同一对象停用后可重新启动；转为 attach 时不应沿用上次 spawn 的日志。
        self._startup_log_path = None
        self._launcher_log_path = None
        self._launcher_pid = None
        self._vivado_pid = None
        self._reported_token = None
        self._vivado_version = None
        self._cwd = None
        self._workdir = None
        self._workdir_warning = ""
        self._dismissed_dialogs = 0
        self._late_dialog_note = ""
        self._last_command = ""
        self._ended_at = None
        self._closing = False
        self._state = SessionState.STARTING
        logger.info(
            "启动 GUI 会话 '%s' (attach=%s, port_pref=%d)",
            self.session_id, self._attach_only, self._port_preference,
        )

        if not self._attach_only and self._port_preference == 0 and not self.vivado_path:
            self._state = SessionState.ERROR
            raise RuntimeError(vivado_not_found_message())

        # ---- 0. 非 attach + 显式端口(port>0):先 probe,命中则直接 attach ----
        # 避免和用户手动启动的 GUI 抢端口最后 spawn 出孤儿(0.3.19 Bug,§6 第1条)。
        # port==0(未指定)= 明确要"独立新实例",**跳过 probe**,否则第2个实例会被
        # attach 到第1个。两种意图都成立靠这个哨兵区分。
        if not self._attach_only and self._port_preference > 0:
            try:
                taken_over = await self._take_over_port(self._port_preference, timeout)
            except RuntimeError:
                self._state = SessionState.ERROR
                raise
            if taken_over:
                self._state = SessionState.READY
                self._start_time = time.time()
                msg = (
                    f"已连接到正在运行的 Vivado（端口 {self._connected_port}），"
                    "没有启动新的。stop_session 不会关闭它。"
                )
                logger.info(
                    "会话 '%s' attach 到外部 GUI(端口 %d),跳过 spawn",
                    self.session_id, self._connected_port,
                )
                return (
                    msg + await self._process_banner() + await self._current_project_hint()
                )
            logger.info(
                "端口 %d 无 vivado-mcp server,走 spawn 新 GUI 路径",
                self._port_preference,
            )
            if not self.vivado_path:
                self._state = SessionState.ERROR
                raise RuntimeError(vivado_not_found_message())

        # ---- 1. 如果非 attach 模式，spawn Vivado GUI(绑确切端口) ----
        if not self._attach_only:
            # 确定要注入给新 vivado 的**确切目标端口**:
            #   port>0 → 用这个显式端口;port==0 → auto-alloc 一个空闲端口(独立实例)
            if self._port_preference > 0:
                target_port = self._port_preference
            else:
                self._allocated_port = self._alloc_free_port()
                target_port = self._allocated_port
                logger.info(
                    "会话 '%s' 未指定端口,auto-alloc 空闲端口 %d 启动独立实例",
                    self.session_id, target_port,
                )

            try:
                script_path = _locate_server_script()
            except FileNotFoundError as e:
                self._state = SessionState.ERROR
                raise RuntimeError(str(e)) from e

            spawn_path = self._prepare_workdir()
            self._spawn_token = uuid.uuid4().hex

            try:
                self._startup_log_path = _new_startup_log_path(self.session_id)
                self._launcher_log_path = self._startup_log_path.with_suffix(
                    ".launcher.log"
                )
                self._startup_log_path.parent.mkdir(parents=True, exist_ok=True)
                # 关键：-source 临时注入 tcl server（即使用户没跑 install 也能工作）
                # 注入 VMCP_PORT_PREF = 确切端口,tcl server 绑这个端口否则退出
                # (不再池滑动 → 杜绝新 vivado 监听在没人连的端口=孤儿)
                with tempfile.NamedTemporaryFile(
                    mode="w", suffix=".tcl", delete=False, encoding="utf-8"
                ) as tmp:
                    tmp.write(f"set ::VMCP_PORT_PREF {target_port}\n")
                    tmp.write(f"set ::VMCP_SPAWN_TOKEN {self._spawn_token}\n")
                    # -notrace:否则整份脚本逐行回显进日志,诊断的日志尾部全是 ## 行
                    tmp.write(f"source -notrace {to_tcl_script_path(script_path)}\n")
                    tmp_script = tmp.name
                self._tmp_script = tmp_script
                # atexit 兜底:MCP 进程被强杀时仍会清理
                _TMP_SCRIPTS.add(tmp_script)

                # Vivado 自身的 -log 仅在可执行程序启动后生效；另存启动器
                # stdout/stderr，保留 .bat / loader 提前失败时的错误。
                # 父进程句柄在启动成功、异常或取消时均关闭，子进程持有自己的副本。
                with self._launcher_log_path.open("xb", buffering=0) as launcher_log:
                    self._proc = await asyncio.create_subprocess_exec(
                        spawn_path,
                        "-mode", "gui",
                        "-source", tmp_script,
                        "-nojournal", "-log", str(self._startup_log_path),
                        stdin=asyncio.subprocess.DEVNULL,
                        stdout=launcher_log,
                        stderr=asyncio.subprocess.STDOUT,
                        env={
                            **(vivado_child_env() or os.environ),
                            "VMCP_SPAWN_TOKEN": self._spawn_token,
                        },
                        # None = 继承调用方目录(独立工作目录不可用时的退回路径)
                        cwd=str(self._workdir) if self._workdir is not None else None,
                    )
                # 记下 pid:stop() 在 self._proc 引用因故丢失时仍能按 pid 精杀
                self._launcher_pid = self._proc.pid
                logger.info(
                    "已 spawn Vivado GUI (pid=%s, 目标端口=%d), 等待 TCP server 就绪...",
                    self._proc.pid, target_port,
                )
            except (OSError, FileNotFoundError) as e:
                self._state = SessionState.ERROR
                message = spawn_error_message(self.vivado_path, e)
                if not executable_is_missing(self.vivado_path, e):
                    message += self._startup_diagnostics()
                raise RuntimeError(message) from e

        # ---- 2. 只连那一个确切端口,轮询直到新 vivado 起完 ----
        # 不再扫端口池:连别人的端口正是 0.3.19 串台的根因。
        #   spawn 路径 → 连 auto-alloc / 显式注入的确切端口
        #   attach 路径 → 连用户给的显式端口
        target_port = (
            self._allocated_port
            if self._allocated_port is not None
            else self._port_preference
        )

        # spawn 中的目标端口登记进 pending 集合:此时 session 尚未进
        # SessionManager._sessions,list_sessions 外部探测会把自己正在启动的
        # GUI 误报为 external,靠这个集合跳过。try/finally 保证异常路径也移除。
        spawned = self._proc is not None
        if spawned:
            _PENDING_SPAWN_PORTS.add(target_port)
        try:
            deadline = time.time() + timeout
            connect_err: Exception | None = None
            refused_since: float | None = None
            reached = False
            others = 0
            while time.time() < deadline:
                try:
                    reader, writer = await asyncio.wait_for(
                        asyncio.open_connection("127.0.0.1", target_port),
                        timeout=2.0,
                    )
                except (ConnectionRefusedError, asyncio.TimeoutError, OSError) as e:
                    # 新 vivado 还没起完 → 等下一轮重试同一个确切端口
                    connect_err = e
                    now = time.monotonic()
                    refused_since = refused_since or now
                    if self._attach_only and now - refused_since >= _REFUSED_GRACE:
                        break
                else:
                    refused_since = None
                    reached = True
                    # 连上后必须握手验证：确认对面说的是我们的 length-prefix 协议
                    # （避免连到 SynthPilot 等其他产品的 server 上）
                    peer = await self._probe_peer(reader, writer)
                    if peer is PortState.VMCP:
                        self._reader = reader
                        self._writer = writer
                        self._connected_port = target_port
                        self._state = SessionState.READY
                        self._start_time = time.time()
                        msg = (
                            f"已连接到正在运行的 Vivado（端口 {target_port}）。"
                            "stop_session 不会关闭它。"
                            if self._attach_only
                            else f"Vivado 图形界面已就绪，端口 {target_port}。"
                        )
                        logger.info(msg)
                        process_note = await self._process_banner()
                        if spawned and self._connected_to_foreign():
                            process_note = process_note.removesuffix(self._workdir_warning)
                            msg = await self._hand_over_to_foreign(target_port)
                        return msg + process_note + await self._current_project_hint()
                    logger.debug(
                        "端口 %d 握手失败（可能是其他产品的 server），重试",
                        target_port,
                    )
                    writer.close()
                    try:
                        await writer.wait_closed()
                    except Exception:
                        pass
                    others = others + 1 if peer is PortState.OTHER else 0
                    if self._attach_only and others >= 2:
                        self._state = SessionState.ERROR
                        raise RuntimeError(
                            f"端口 {target_port} 上不是 Vivado(或没有加载 vivado-mcp 的服务)。"
                            "请确认端口号;用 list_sessions 可以查看能连接的 Vivado。"
                        )

                # 进程还活吗
                if self._proc is not None and self._proc.returncode is not None:
                    self._state = SessionState.ERROR
                    raise RuntimeError(
                        f"Vivado GUI 进程提前退出 "
                        f"(returncode={self._proc.returncode})"
                        + self._startup_diagnostics()
                    )
                # attach 不用等 Vivado 启动,端口一开就连
                await asyncio.sleep(0.5 if self._attach_only else 2.0)

            if self._attach_only:
                self._state = SessionState.ERROR
                if reached and refused_since is None:
                    raise RuntimeError(self._silent_port_message(target_port, timeout))
                raise RuntimeError(
                    f"端口 {target_port} 上没有可以连接的 Vivado。请检查:\n"
                    "1. Vivado 图形界面已经打开。\n"
                    "2. 运行过 vivado-mcp install。如果是打开 Vivado 之后才运行的,"
                    "要重启 Vivado 才生效。\n"
                    "也可以改用 start_session(mode=\"gui\"),由 MCP 启动 Vivado。"
                )

            # 超时:先杀掉自己 spawn 的 Vivado 再抛 —— 异常上传后 session 不会
            # 进 SessionManager._sessions,stop_session 无从清理,不杀就是真孤儿
            await self._cleanup_failed_spawn()
            self._state = SessionState.ERROR
            raise RuntimeError(
                f"连接 Vivado GUI 超时（{timeout}s，确切端口 {target_port}）。"
                "可以调大 timeout 重试;如果日志里写着 port ... busy,"
                f"请改用 port=0。最后一次错误: {connect_err}"
                + self._startup_diagnostics()
            )
        finally:
            if spawned:
                _PENDING_SPAWN_PORTS.discard(target_port)

    def _connected_to_foreign(self) -> bool:
        """连上的 Vivado 明确回答了归属,但不是本次 spawn 的那个。"""
        return (
            self._reported_token is not None
            and self._spawn_token not in self._reported_token.split()
        )

    async def _hand_over_to_foreign(self, port: int) -> str:
        """端口上是别人的 Vivado:关掉自己多余的那个,改按 attach 处理。

        检查端口时还空着,启动期间用户自己打开的 Vivado 占了它;新 Vivado 绑不上端口,
        这里连到的是用户的 GUI。当成自己的话,stop 会把它退出。
        """
        logger.warning(
            "会话 '%s' 端口 %d 上是另一个 Vivado (pid=%s),关闭本次多启动的实例",
            self.session_id, port, self._vivado_pid,
        )
        await self._cleanup_failed_spawn()
        # 只回收本次 spawn 的空目录。必须在标记 attach 之前,attach 时什么都不删。
        self._cleanup_session_files(expected_stop=False)
        # 从这里起 stop 只断开连接,不再退出对方。
        self._attached_external = True
        self._proc = None
        self._launcher_pid = None
        # 这两份日志属于已关掉的实例,不能当成现有 GUI 的日志。
        self._startup_log_path = None
        self._launcher_log_path = None
        self._workdir_warning = ""
        if self._port_preference == 0:
            self._state = SessionState.ERROR
            raise RuntimeError(
                f"分配的端口 {port} 被另一个 Vivado 抢先占用,没有接管它,请重试。"
            )
        return (
            f"已连接到正在运行的 Vivado（端口 {port}）。"
            "启动期间它占用了这个端口，所以 MCP 新启动的那个已关闭。"
            "stop_session 不会关闭它。需要独立的 Vivado 时用 start_session(port=0)。"
        )

    def _prepare_workdir(self) -> str:
        """准备本次 spawn 的工作目录,返回传给子进程的可执行文件路径。

        相对路径的 vivado_path 在指定 cwd 后解析基准会变,这里先转成绝对路径。
        裸文件名走 PATH 查找,不受 cwd 影响,保持原样。
        """
        self._workdir, reason = _new_session_workdir(self.session_id)
        if self._workdir is not None:
            self._cwd = str(self._workdir)
            has_dir = "/" in self.vivado_path or "\\" in self.vivado_path
            if has_dir and not os.path.isabs(self.vivado_path):
                return os.path.abspath(self.vivado_path)
            return self.vivado_path
        try:
            self._cwd = os.getcwd()
        except OSError as exc:
            logger.warning("读取调用方工作目录失败: %s", exc)
        self._workdir_warning = (
            f"\n⚠  警告:未使用独立工作目录,继承调用方目录 {self._cwd or '<未知>'}。"
            f"原因: {reason}"
        )
        return self.vivado_path

    async def _process_banner(self) -> str:
        """查询真实 vivado pid 和 pwd,生成启动信息。查询失败不影响启动。"""
        if self._connected_port is None:
            return ""
        pid, cwd, self._reported_token, self._vivado_version, reason = await asyncio.to_thread(
            _query_vivado_process, "127.0.0.1", self._connected_port, _PROC_QUERY_TIMEOUT
        )
        self._vivado_pid = pid
        if cwd is not None:
            self._cwd = cwd
        lines = f"\n工作目录: {self._cwd or '<未知>'}(Tcl 相对路径以它为基准)"
        if pid is None:
            logger.warning(
                "会话 '%s' 查询 vivado_pid 失败,不处理弹窗: %s", self.session_id, reason
            )
            lines += f"\n[DEGRADED] 未取得 vivado_pid,不会处理弹窗: {reason}"
        return lines + self._workdir_warning

    async def _cleanup_failed_spawn(self) -> None:
        """start() 超时/失败时杀掉自己 spawn 的 Vivado,防止产生孤儿进程。

        start 失败异常上传后 session 不会进 SessionManager._sessions,
        stop_session 此后无从清理 —— 必须在抛错前自己收尾。
        attach / 外部命中路径不 spawn(_proc is None),天然跳过。
        """
        if self._proc is None or self._proc.returncode is not None:
            return
        kill_pid = self._launcher_pid if self._launcher_pid is not None else self._proc.pid
        logger.warning(
            "会话 '%s' 启动失败,清理已 spawn 的 Vivado 进程 (pid=%s)",
            self.session_id, kill_pid,
        )
        try:
            await kill_process_tree(self._proc, kill_pid, timeout=10.0)
        except Exception as e:
            logger.warning(
                "清理 spawn 失败的 Vivado (pid=%s) 异常: %s", kill_pid, e
            )

    async def _current_project_hint(self) -> str:
        """启动横幅的项目状态提示(PRD A2)。

        spawn 出来的全新 GUI / 用户停在 Start Page 的 GUI 没打开任何项目
        (current_project 为空或 "New Project"),AI 直接跑 report_* 只会
        拿到一串错。此时提示先 open_project。已打开工程时说明工程名与目录,
        提醒 create/open_project 会切走 current_project、close_project 会关掉它
        (2019.1 实测:create_project 不关原工程,两者同时打开),避免 AI 误动用户工程。

        查询走 :func:`_query_current_project` 的**一次性独立短连接**,主连接
        零接触 —— 在主连接上 execute 查询一旦超时,残留响应会让后续所有命令
        的结果永久错位(0.3.22 审计 P1)。查询失败不阻塞启动,降级为无提示
        (helper 内已 log 具体原因)。同步收发包进 to_thread,不阻塞 event loop。
        """
        if self._connected_port is None:
            return ""
        result = await asyncio.to_thread(
            _query_current_project,
            "127.0.0.1",
            self._connected_port,
            _CURPROJ_TIMEOUT,
        )
        if result is None:
            return ""
        proj, directory = result
        if proj in ("", "New Project"):
            shown = proj if proj else "<无>"
            return (
                f"\n提示: 当前 project={shown},如非预期请先 "
                "close_project -quiet 再 open_project <绝对路径>"
            )
        where = f"({directory})" if directory else ""
        return (
            f"\n提示: 当前 GUI 已打开工程 {proj}{where}。在此会话 create_project / "
            "open_project 会把 current_project 切走(原工程仍打开),close_project "
            "会关掉它;需要新工程时请先征得用户同意,或用 start_session(port=0) "
            "另开独立实例。"
        )

    async def _probe_peer(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        timeout: float = 3.0,
    ) -> PortState:
        """发送探测命令验证对端说的是我们的 length-prefix 协议。

        与同步版 :func:`probe_vmcp_server` 共用同一份 token 生成 + 反射校验
        (_make_probe_payload / _verify_probe_resp)。0.3.21 的 magic token
        修复曾只打在 probe 这半边,这里仍是弱校验(只验 rc/output
        字段存在),VMware vNIC 类假阳性 listener 在 attach 路径上仍能骗过
        —— 本次归一,杜绝逻辑 fork。

        ``VMCP``:JSON 响应是 dict、含 rc/output 字段,且 output 反射了本次 token
        ``SILENT``:超时没有回答,可能是正忙的 Vivado
        ``OTHER``:断开 / 长度头异常大 / JSON 解析失败 / token 未反射,
        说明对面可能是 SynthPilot / VMware vNIC 等其他服务
        """
        token, payload = _make_probe_payload()
        header = len(payload).to_bytes(4, "big")
        try:
            writer.write(header + payload)
            await writer.drain()

            # 读 4 字节响应头
            resp_hdr = await asyncio.wait_for(
                reader.readexactly(4), timeout=timeout
            )
            resp_len = int.from_bytes(resp_hdr, "big")
            # 合理响应通常 <1KB；超过这值大概率是把 ASCII 当长度解释的
            if resp_len <= 0 or resp_len > _HANDSHAKE_MAX_RESP:
                return PortState.OTHER

            body = await asyncio.wait_for(
                reader.readexactly(resp_len), timeout=timeout
            )
            obj = json.loads(body.decode("utf-8"))
            return PortState.VMCP if _verify_probe_resp(obj, token) else PortState.OTHER
        except asyncio.TimeoutError:
            return PortState.SILENT
        except asyncio.CancelledError:
            # 连接还没交给会话,这里不关就一直占着对方
            writer.close()
            raise
        except Exception:
            return PortState.OTHER

    async def execute(
        self,
        tcl_command: str,
        timeout: float = 120.0,
    ) -> TclResult:
        """发送 Tcl 命令并等待响应。空命令抛 ValueError。"""
        require_command(tcl_command)
        if self._closing:
            raise RuntimeError(closing_message(self.session_id))
        if not self.is_alive:
            detail = ""
            if self._state not in (
                SessionState.STOPPED, SessionState.STOPPING,
            ):
                detail = await self._exit_diagnostics()
            raise RuntimeError(
                f"会话 '{self.session_id}' 未连接。请先调用 start_session。{detail}"
            )

        assert self._reader and self._writer

        async with self._lock:
            # 等锁期间 stop 可能已经做完,此时 _closing 已复位,要看 writer。
            if self._closing or self._writer is None:
                raise RuntimeError(closing_message(self.session_id))
            if self._inflight_task is not None and not self._inflight_task.done():
                raise SessionBusyError(
                    f"会话 '{self.session_id}' 的上一条命令仍在执行。"
                    "请稍后重试；不会向同一 Vivado 会话并发发送新命令。"
                    + self._dialog_note()
                    + self._take_dismissal_note(own=False)
                )

            await self._join_dialog_watcher()
            # 上面会让出事件循环,stop 可能在此期间开始。此时不能再向 Vivado 发命令。
            if self._closing:
                raise RuntimeError(closing_message(self.session_id))
            self._late_dialog_note += self._take_dismissal_note(own=False)
            is_sim = bool(_SIM_COMMAND_RE.search(tcl_command))
            log_offset, offset_error = self._sim_log_offset() if is_sim else (None, "")
            self._last_command = tcl_command

            self._state = SessionState.BUSY
            task = asyncio.create_task(self._execute_impl(tcl_command))
            self._inflight_task = task
            task.add_done_callback(self._on_inflight_done)
            self._dialog_watcher = self._start_dialog_watcher(task)
            try:
                result = await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
                self._state = SessionState.READY
            except asyncio.TimeoutError:
                # 读任务继续独占这一帧；完成前下一次 execute 会被上面的守卫拒绝。
                self._pending_response = True
                self._state = SessionState.BUSY
                phase = (
                    "读取响应体超时"
                    if self._response_phase == "body"
                    else "读取响应长度头超时"
                )
                notes = self._dialog_note() + self._take_result_notes()
                if is_sim:
                    notes += await self._sim_log_note(log_offset, offset_error)
                raise asyncio.TimeoutError(
                    f"{phase}（{timeout}s）。命令: {tcl_command[:200]}{notes}"
                ) from None
            except (ConnectionError, asyncio.IncompleteReadError) as e:
                # D4: 连接断开，标记为 DEAD，不自动重连
                self._state = SessionState.DEAD
                detail = "" if self._closing else await self._exit_diagnostics()
                raise RuntimeError(
                    f"GUI 会话连接断开（Vivado 可能被关闭或崩溃）: {e}。"
                    f"请重新调用 start_session。{detail}"
                ) from e
            except Exception:
                if self.is_alive:
                    self._state = SessionState.READY
                else:
                    self._state = SessionState.DEAD
                raise

            await self._join_dialog_watcher()
            notes = self._take_result_notes()
            if is_sim:
                notes += await self._sim_log_note(log_offset, offset_error)
            if not notes:
                return result
            return replace(result, output=f"{result.output}{notes}".lstrip("\n"))

    def _start_dialog_watcher(self, task: asyncio.Task[TclResult]) -> asyncio.Task[None] | None:
        """只有自己 spawn、已知真实 pid 的 Windows 会话才巡检,attach 绝不发按键。"""
        if (
            not win32_dialogs.SUPPORTED
            or self._vivado_pid is None
            or self.mode == "attach"
        ):
            return None
        return asyncio.create_task(self._watch_dialogs(task, self._vivado_pid))

    async def _watch_dialogs(self, task: asyncio.Task[TclResult], pid: int) -> None:
        """在途命令期间关闭白名单弹窗。任务结束后确认一次结果就退出。

        超时后命令还在跑,本任务也继续,所以超时之后出现的弹窗照样会关。
        只读 task 的完成状态,异常只记 warning,不影响命令本身。
        """
        first_seen: dict[int, float] = {}
        # hwnd → (已发 Esc 次数, 上次发送时刻)
        attempts: dict[int, tuple[int, float]] = {}
        # 发送失败的窗口(已换人 / 权限不够)。重试没有意义,post_escape 已记 warning。
        unsendable: set[int] = set()
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=_DIALOG_POLL_INTERVAL)
                if done:
                    await self._settle_dialogs(pid, attempts)
                    return
                windows = await asyncio.to_thread(win32_dialogs.list_dialogs, pid)
                present = {w.hwnd: w.title for w in windows if w.title in _AUTO_DISMISS_TITLES}
                self._count_closed_dialogs(attempts, present)
                now = time.monotonic()
                first_seen = {h: first_seen.get(h, now) for h in present}
                for hwnd, seen_at in first_seen.items():
                    count, last = attempts.get(hwnd, (0, 0.0))
                    if now - seen_at < _DIALOG_MIN_AGE or hwnd in unsendable:
                        continue
                    if count >= _DIALOG_MAX_ATTEMPTS:
                        if count == _DIALOG_MAX_ATTEMPTS:
                            attempts[hwnd] = (count + 1, last)
                            logger.warning(
                                "会话 '%s' 弹窗 hwnd=%s 发了 %d 次 Esc 仍未关闭,不再重试",
                                self.session_id, hwnd, count,
                            )
                        continue
                    if count and now - last < _DIALOG_RETRY_INTERVAL:
                        continue
                    if win32_dialogs.post_escape(hwnd, pid, present[hwnd]):
                        attempts[hwnd] = (count + 1, now)
                    else:
                        unsendable.add(hwnd)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "会话 '%s' 弹窗巡检异常,本条命令不再自动关闭弹窗: %s",
                self.session_id, exc, exc_info=True,
            )

    def _count_closed_dialogs(
        self, attempts: dict[int, tuple[int, float]], present: Collection[int]
    ) -> None:
        """发过 Esc 且窗口已消失的,才算关闭了一个弹窗。"""
        for hwnd in [h for h in attempts if h not in present]:
            del attempts[hwnd]
            self._dismissed_dialogs += 1

    async def _settle_dialogs(
        self, pid: int, attempts: dict[int, tuple[int, float]]
    ) -> None:
        """命令已结束:窗口销毁可能略晚于 Tcl 返回,短暂等一下再结算计数。"""
        for _ in range(_DIALOG_SETTLE_POLLS):
            if not attempts:
                return
            windows = await asyncio.to_thread(win32_dialogs.list_dialogs, pid)
            self._count_closed_dialogs(
                attempts, {w.hwnd for w in windows if w.title in _AUTO_DISMISS_TITLES}
            )
            if attempts:
                await asyncio.sleep(_DIALOG_SETTLE_INTERVAL)
        if attempts:
            logger.warning(
                "会话 '%s' 命令已结束,但弹窗 %s 发过 Esc 后仍未关闭",
                self.session_id, sorted(attempts),
            )

    async def _join_dialog_watcher(self) -> None:
        """等上一个巡检任务收尾,保证同时只有一个巡检、计数不丢。"""
        watcher = self._dialog_watcher
        if watcher is None:
            return
        done, _ = await asyncio.wait({watcher}, timeout=_DIALOG_JOIN_TIMEOUT)
        if not done:
            logger.warning(
                "会话 '%s' 弹窗巡检 %ss 内未收尾,已取消", self.session_id, _DIALOG_JOIN_TIMEOUT
            )
            watcher.cancel()
            await asyncio.wait({watcher}, timeout=_DIALOG_JOIN_TIMEOUT)
        self._dialog_watcher = None

    def _dialog_note(self) -> str:
        """当前弹窗的文字说明:标题、主窗口是否被禁用、处理建议。没有弹窗返回空串。"""
        pid = self._vivado_pid
        if pid is None:
            return ""
        dialogs = win32_dialogs.list_dialogs(pid)
        if not dialogs:
            return ""
        titles = "、".join(repr(w.title) for w in dialogs)
        disabled = "已被禁用" if win32_dialogs.main_window_disabled(pid) else "未被禁用"
        if self.mode == "attach":
            advice = "这是 attach 会话,MCP 不发按键,请到 Vivado 窗口里手动关闭。"
        elif all(w.title in _AUTO_DISMISS_TITLES for w in dialogs):
            advice = "MCP 正在自动关闭。"
        else:
            advice = "MCP 不会自动关闭其他弹窗,请到 Vivado 窗口里手动关闭。"
        return f"\n检测到 Vivado 弹窗: {titles}。主窗口{disabled}。{advice}"

    def _take_dismissal_note(self, own: bool) -> str:
        """取走已关闭弹窗的计数并生成说明。own=False 表示属于之前超时的命令。"""
        count = self._dismissed_dialogs
        self._dismissed_dialogs = 0
        if not count:
            return ""
        where = (
            "本命令执行期间"
            if own
            else f"之前超时的命令({' '.join(self._last_command.split())[:80]})在超时之后"
        )
        return (
            f"\n[弹窗] {where}出现 {count} 个 'Unable to Open File' 弹窗,MCP 已自动关闭。"
            "这通常由 task 里的 $finish 触发,建议把 $finish 移出 task。"
        )

    def _take_result_notes(self) -> str:
        """取走要附到当前命令结果上的弹窗说明:之前命令遗留的 + 本命令的。"""
        late = self._late_dialog_note
        self._late_dialog_note = ""
        return late + self._take_dismissal_note(own=True)

    def _sim_log_offset(self) -> tuple[int | None, str]:
        """发送命令前记下日志大小,返回 ``(offset, 失败原因)``。attach 没有日志路径。"""
        path = self._startup_log_path
        if path is None:
            return None, ""
        try:
            return path.stat().st_size, ""
        except FileNotFoundError:
            return 0, ""
        except OSError as exc:
            return None, str(exc)

    async def _sim_log_note(self, offset: int | None, offset_error: str) -> str:
        """生成仿真日志增量段。读日志失败只降级,不影响命令结果。"""
        path = self._startup_log_path
        if path is None:
            return (
                "\n[DEGRADED] attach 会话不知道 Vivado 日志路径,仿真打印($display)"
                "不在上面的结果里,请看该 Vivado 的 Tcl Console 或它的 vivado.log。"
            )
        reason = offset_error
        if offset is not None:
            try:
                text, total, truncated = await asyncio.to_thread(
                    _read_log_delta, path, offset, _SIM_LOG_MAX_CHARS
                )
            except FileNotFoundError as exc:
                # 发送前后都没有日志文件 = 没有新增内容;发送前有、之后没了才算失败。
                if offset == 0:
                    return ""
                reason = str(exc)
            except OSError as exc:
                reason = str(exc)
            else:
                if not total:
                    return ""
                extra = f",已截断,只保留尾部 {_SIM_LOG_MAX_CHARS} 字符" if truncated else ""
                return f"\n--- 仿真日志(新增 {total} 字节{extra},来自 {path}) ---\n{text}"
        logger.warning("会话 '%s' 读取仿真日志 %s 失败: %s", self.session_id, path, reason)
        return f"\n[DEGRADED] 读取仿真日志失败: {reason}"

    async def _exit_diagnostics(self) -> str:
        """连接断开时生成退出诊断。此刻进程可能还没退完,等一下才拿得到退出码。"""
        if self.mode != "attach" and self._proc is not None and self._proc.returncode is None:
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=_EXIT_WAIT_TIMEOUT)
            except asyncio.TimeoutError:
                logger.warning(
                    "会话 '%s' 连接已断开,但外层进程 %ss 内未退出,退出码未知",
                    self.session_id, _EXIT_WAIT_TIMEOUT,
                )
            except OSError as exc:
                logger.warning("会话 '%s' 等待进程退出失败: %s", self.session_id, exc)
        return "\n" + format_death_report(self.death_report())

    @property
    def exit_code(self) -> int | None:
        """外层进程的退出码。attach 或尚未退出时为 None。"""
        if self.mode == "attach" or self._proc is None:
            return None
        return self._proc.returncode

    def death_report(self) -> dict:
        """生成退出诊断。同步、有界,可直接放进 JSON。"""
        if self._ended_at is None:
            self._ended_at = time.time()
        started = self._start_time
        hs_err_files = self._find_crash_files()
        hs_err_log = next((f for f in hs_err_files if f.suffix == ".log"), None)
        return {
            "session_id": self.session_id,
            "mode": self.mode,
            "state": "dead",
            "is_alive": False,
            "exit_code": self.exit_code,
            "vivado_pid": self._vivado_pid,
            "launcher_pid": self._launcher_pid,
            "cwd": self._cwd,
            "last_command": self._last_command[:_LAST_COMMAND_CHARS],
            "uptime_seconds": round(self._ended_at - started, 1) if started else 0.0,
            "crash_files": [str(f) for f in hs_err_files],
            "hs_err_text": _tail_text_file(hs_err_log),
            "startup_log": str(self._startup_log_path) if self._startup_log_path else None,
            "log_tail": _tail_text_file(self._startup_log_path),
            "launcher_log": str(self._launcher_log_path) if self._launcher_log_path else None,
            "launcher_tail": _tail_text_file(self._launcher_log_path),
        }

    def _find_crash_files(self) -> list[Path]:
        """找工作目录下的 ``hs_err_pid*``。pid 已知时只认本进程的。"""
        if not self._cwd:
            return []
        pattern = f"hs_err_pid{self._vivado_pid or '*'}.*"
        try:
            return sorted(Path(self._cwd).glob(pattern))[:_CRASH_FILE_LIMIT]
        except OSError as exc:
            logger.warning("在 %s 查找 hs_err 文件失败: %s", self._cwd, exc)
            return []

    def _on_inflight_done(self, task: asyncio.Task[TclResult]) -> None:
        """收尾迟到响应，并保证同一连接始终只有一个 reader。"""
        try:
            exc = task.exception()
            if exc is not None:
                # 超时后迟到的异常没有调用方接,用户只能从这里看到。
                # 正在 stop 时关连接必然打断读取,不算异常。
                log = logger.info if self._closing else logger.warning
                log("[%s] 在途命令结束时异常: %s", self.session_id, exc)
        except asyncio.CancelledError:
            pass

        if self._inflight_task is task:
            self._inflight_task = None
            self._pending_response = False
            self._response_phase = None
            if self._state == SessionState.BUSY:
                self._state = SessionState.READY if self.is_alive else SessionState.DEAD

    async def _execute_impl(
        self,
        tcl_command: str,
    ) -> TclResult:
        assert self._reader and self._writer

        # 发送：[4 字节长度][UTF-8 payload]
        payload = tcl_command.encode("utf-8")
        header = len(payload).to_bytes(4, "big")
        self._writer.write(header + payload)
        await self._writer.drain()

        # 接收：[4 字节长度][UTF-8 JSON payload]
        self._response_phase = "header"
        resp_hdr = await self._reader.readexactly(4)

        resp_len = int.from_bytes(resp_hdr, "big")
        self._response_phase = "body"
        if resp_len > _MAX_RESPONSE_BYTES:
            # 必须把这一帧读完再报错。留在流上的话,下一条命令会把它当成长度头,
            # 之后每条命令都失败,只能重开会话。
            remaining = resp_len
            while remaining:
                chunk = await self._reader.read(min(remaining, 1 << 20))
                if not chunk:
                    raise asyncio.IncompleteReadError(b"", remaining)
                remaining -= len(chunk)
            raise RuntimeError(
                f"命令已执行完,但输出有 {resp_len} 字节,超过 {_MAX_RESPONSE_BYTES} 字节"
                "上限,已丢弃。请用 -file 选项写入文件,或缩小查询范围。"
            )

        resp_body = await self._reader.readexactly(resp_len)
        try:
            obj = json.loads(resp_body.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise RuntimeError(
                f"响应 JSON 解析失败: {e}。原始响应前 200 字节: "
                f"{resp_body[:200]!r}"
            ) from e

        rc = int(obj.get("rc", -1))
        output = clean_output(str(obj.get("output", "")))
        if rc == 2:
            # 新版脚本会把 return 换算成真实结果,只有旧版还会回 2
            output += (
                "\n[提示] 脚本停在顶层的 return。Vivado 里加载的是旧版 vivado-mcp 脚本,"
                "分不清正常返回和 return -code error;重启 Vivado 后就能区分。"
            )
        return TclResult(
            output=output,
            return_code=rc,
            is_error=(rc != 0),
        )

    def _cleanup_session_files(self, expected_stop: bool) -> None:
        """只清理本实例的文件,其他实例的 ``.str`` 和目录里的其他文件原样保留。

        attach 的 Vivado 不归 MCP 管,什么都不删。意外退出和启动失败不删证据,
        只回收完全空的专用目录。pid 未知时不删 ``.str``,因为分不清是谁的。
        """
        if self.mode == "attach":
            return
        workdir = self._workdir
        self._workdir = None
        if not expected_stop:
            if workdir is not None:
                try:
                    os.rmdir(workdir)
                except OSError as exc:
                    # 目录非空是预期情况:里面的文件是诊断证据。
                    log = logger.info if exc.errno == errno.ENOTEMPTY else logger.warning
                    log("保留工作目录 %s: %s", workdir, exc)
            return

        base = workdir if workdir is not None else (Path(self._cwd) if self._cwd else None)
        if base is not None and self._vivado_pid is not None:
            pid_file = base / f"vivado_pid{self._vivado_pid}.str"
            try:
                pid_file.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("清理 %s 失败: %s", pid_file, exc)
        if workdir is None:
            return
        xil_dir = workdir / ".Xil"
        try:
            if xil_dir.exists():
                shutil.rmtree(xil_dir)
            if not any(workdir.iterdir()):
                workdir.rmdir()
        except OSError as exc:
            logger.warning("清理工作目录 %s 失败: %s", workdir, exc)

    async def stop(self, timeout: float = 10.0) -> None:
        """关闭 TCP 连接 + 终止 spawn 的 GUI 进程（attach 模式不终止外部进程）。

        B13 修复:原 ``_proc.terminate()`` 只杀 ``vivado.bat`` 的 cmd.exe 外壳,
        Windows 没有进程组概念,子进程 vivado.exe 会变成孤儿继续占 800MB+ 内存,
        且 Vivado 自己写的 ``vivado_pid<PID>.str`` 文件不被清理。

        新策略:
        1. 先通过 TCP 发 Tcl ``exit`` 让 Vivado 优雅退出(会自动清 pid 文件)
        2. 若超时,Windows 用 ``taskkill /F /T`` 递归杀进程树,Unix 用 SIGKILL
        3. 正常停止时清理本实例留下的文件;意外退出时一律不删,它们是诊断证据
        """
        # 服务端退出时可能和用户的 stop_session 同时进行,先完成的会把 _proc 清掉
        proc = self._proc
        busy = self._inflight_task is not None and not self._inflight_task.done()
        # 必须在改任何状态之前判定:进 stop 时 Vivado 还活着才算正常停止。
        was_alive = self.is_alive
        # 启动途中被取消:没有发过 exit,不必等 Vivado 自己退
        starting = self._state is SessionState.STARTING
        # 正要改为接管用户的 GUI 时被取消:连着的是对方,自己启动的那个也还没收尾
        foreign = self._proc is not None and self._connected_to_foreign()
        expected_stop = was_alive and not foreign and (
            self._proc is None or self._proc.returncode is None
        )

        self._closing = True
        self._state = SessionState.STOPPING
        logger.info("正在关闭 GUI 会话 '%s'...", self.session_id)

        # 先停弹窗巡检:接下来要结束进程,不能再向它的窗口发按键。
        watcher = self._dialog_watcher
        self._dialog_watcher = None
        if watcher is not None:
            watcher.cancel()
            await asyncio.wait({watcher})

        # 步骤 1:尝试优雅退出 —— 发 Tcl `exit`,Vivado 自己清 pid/journal
        # attach 模式 OR probe-then-attach 命中外部 GUI 时,都是用户的 Vivado,不主动 exit
        # spawn 后没查到对方身份时也不发:端口上可能是用户的 GUI,步骤 3 会按 pid 结束自己的进程
        not_ours = foreign or (self._proc is not None and self._vivado_pid is None)
        inflight = self._inflight_task
        if inflight is None or inflight.done():
            # 没有在途 reader 时才获取 execute 的锁并执行裸协议退出；活跃命令
            # 场景直接关连接，避免等待长命令导致 stop 死锁。
            async with self._lock:
                if (
                    was_alive
                    and not not_ours
                    and not self._attach_only
                    and not self._attached_external
                    and self._writer is not None
                ):
                    try:
                        payload = b"exit"
                        header = len(payload).to_bytes(4, "big")
                        self._writer.write(header + payload)
                        await self._writer.drain()
                        await asyncio.wait_for(
                            self._reader.read(4) if self._reader else asyncio.sleep(0),
                            timeout=5.0,
                        )
                    except Exception as e:
                        logger.debug("优雅 exit 失败(将走强杀): %s", e)

        # 步骤 2:关 socket
        if self._writer is not None:
            try:
                self._writer.close()
                await self._writer.wait_closed()
            except Exception as e:
                logger.debug("关闭 writer 异常: %s", e)
            self._writer = None
            self._reader = None

        # 步骤 3:确保进程真退出。Windows 用 taskkill /T 递归杀树
        # 外部 attach(显式 attach_only 或 probe 命中)不杀进程
        if (
            proc is not None
            and not self._attach_only
            and not self._attached_external
        ):
            if proc.returncode is None:
                # taskkill 用记录的 launcher pid(spawn 时存),即使 self._proc 引用因故
                # 丢失也能按确切 pid 精杀;正常情况它等于 self._proc.pid。
                kill_pid = (
                    self._launcher_pid if self._launcher_pid is not None else proc.pid
                )
                # 先给 Vivado 一点时间自己退(响应 Tcl exit)
                skip_wait = starting or (busy and self.exiting)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=0 if skip_wait else 5.0)
                except asyncio.TimeoutError:
                    # 没退,强杀
                    try:
                        await kill_process_tree(proc, kill_pid, timeout)
                    except asyncio.TimeoutError:
                        logger.warning(
                            "Vivado 进程 PID=%s 未在 %ss 内退出,可能成为孤儿进程",
                            kill_pid, timeout,
                        )
                    except Exception as e:
                        logger.warning("强杀 Vivado 进程异常: %s", e)
            self._proc = None

        # 步骤 4:清理本实例留下的文件(Vivado 强杀时不会自己删)
        self._cleanup_session_files(expected_stop)

        # 步骤 5:清理临时脚本(正常路径,同时从 atexit 集合移除)
        if self._tmp_script:
            try:
                os.unlink(self._tmp_script)
            except OSError:
                pass
            _TMP_SCRIPTS.discard(self._tmp_script)
            self._tmp_script = None

        self._state = SessionState.STOPPED
        inflight = self._inflight_task
        if inflight is not None:
            if not inflight.done():
                inflight.cancel()
            try:
                await inflight
            except (asyncio.CancelledError, Exception):
                pass
            if self._inflight_task is inflight:
                self._inflight_task = None
        self._pending_response = False
        self._response_phase = None
        self._closing = False
        logger.info("GUI 会话 '%s' 已关闭。", self.session_id)
