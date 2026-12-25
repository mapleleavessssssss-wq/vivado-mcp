"""会话管理工具：start_session / stop_session / list_sessions。"""

import json
import logging
import os
import sys

from mcp.server.mcpserver import Context

from vivado_mcp import update_check
from vivado_mcp.server import _get_manager, mcp

logger = logging.getLogger(__name__)


def _check_win_curdir_policy() -> str:
    """检测注册表里的 Windows ``NoDefaultCurrentDirectoryInExePath``。

    该变量 **存在即生效**(值为 0 也一样,只有删除才放行):cmd 不再在当前目录找
    ``compile.bat``,Vivado 2019.1 spawn .bat 不带路径,launch_simulation 全挂。
    MCP spawn 的 Vivado 已在子进程环境里移除它(``vivado_child_env``);这里只为
    attach 用户自己开的 Vivado 时提示 —— 注册表里有值,那个进程多半继承了它。

    本函数 **只读** 注册表,**不改**:

    1. HKCU/HKLM 任一处存在该值(任意值) → 警告
    2. 两处都不存在 → 不警告
    3. 非 Windows → 不警告
    """
    if sys.platform != "win32":
        return ""

    try:
        import winreg  # 标准库,仅 Windows 可用
    except ImportError:
        return ""

    locations = [
        (winreg.HKEY_CURRENT_USER, r"Environment", "HKCU"),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
            "HKLM",
        ),
    ]

    found_at: list[str] = []
    for root, subkey, label in locations:
        try:
            with winreg.OpenKey(root, subkey, 0, winreg.KEY_READ) as k:
                v, _ = winreg.QueryValueEx(k, "NoDefaultCurrentDirectoryInExePath")
                found_at.append(f"{label} 值 {v}")
        except FileNotFoundError:
            # 键或值不存在 = 未设置
            pass
        except OSError as e:
            # 读失败 = 检测能力降级(可能漏警告),warning 留痕带具体原因
            logger.warning(
                "读注册表 %s\\%s 失败,NoDefaultCurrentDirectoryInExePath "
                "检测降级: %s", label, subkey, e,
            )

    if not found_at:
        return ""

    return (
        "\n⚠  警告:注册表中存在 NoDefaultCurrentDirectoryInExePath "
        f"({', '.join(found_at)})。"
        "\n   该变量存在即生效,设成 0 无效。Vivado 2019.1 spawn compile.bat 时不带路径,"
        "受影响的 Vivado 运行 launch_simulation 会失败。"
        "\n   即时绕过:在该 Vivado 的 Tcl Console 执行"
        "\n   unset ::env(NoDefaultCurrentDirectoryInExePath)"
        "\n   根治:删除该值(HKLM 需管理员),改完重开 Vivado:"
        '\n   reg delete "HKCU\\Environment" /v NoDefaultCurrentDirectoryInExePath /f'
    )





def _check_ascii_paths(vivado_path: str | None, cwd: str | None = None) -> str:
    """检测 Vivado 路径 / 工作目录是否含非 ASCII 字符。

    Vivado 2019.x 在中文路径下已知会触发 ``TclStackFree: incorrect freePtr``
    内部异常(0.3.13 实战发现)。本检测只 warn,不 block —— 因为不是所有 2019.x
    都必崩,且用户可能在某些场景下能用(源文件中文 OK,只有 .runs/ .sim/ 输出目录
    必须 ASCII)。检测对象:
    - vivado_path (可执行文件路径)
    - 工作目录(create_project / open_project 多半在这里)

    Args:
        vivado_path: Vivado 可执行文件路径。
        cwd: Vivado 实际工作目录。Tcl 模式不提供,此时 Vivado 继承 MCP 进程的目录。

    Returns:
        警告文本(若需要),否则空串。
    """
    non_ascii_paths: list[str] = []
    if vivado_path and not vivado_path.isascii():
        non_ascii_paths.append(f"vivado_path: {vivado_path}")
    try:
        actual_cwd = cwd or os.getcwd()
        if not actual_cwd.isascii():
            non_ascii_paths.append(f"工作目录: {actual_cwd}")
    except OSError as exc:
        # 极少见:cwd 失效。检测能力降级,不让 start_session 失败
        logger.warning("读取工作目录失败,中文路径检测跳过这一项: %s", exc)

    if not non_ascii_paths:
        return ""

    return (
        "\n⚠  警告:路径里有中文或其他非英文字符:\n"
        + "\n".join(f"   {p}" for p in non_ascii_paths)
        + "\n   Vivado 2019.x 在这种路径下新建工程、打开工程、综合、实现、仿真,"
        "或者 cd 进去时,可能崩溃(日志里会出现 TclStackFree)。"
        "\n   请把工程放到纯英文路径,例如 C:/vivado_work。"
        "\n   只查看波形和报告不受影响。"
    )


@mcp.tool()
async def start_session(
    session_id: str = "default",
    mode: str = "gui",
    port: int = 9999,
    vivado_path: str = "",
    timeout: int = 120,
    ctx: Context = None,
) -> str:
    """启动 Vivado，或连接已经打开的 Vivado。

    三种连接方式：
    - ``"gui"``（默认）— 端口上已有 Vivado 就连接它，没有就启动一个带界面的。
      用户能实时看到 Tcl Console、Block Design 和波形。
    - ``"tcl"`` — 启动没有界面的 Vivado，适合批处理。
    - ``"attach"`` — 只连接用户自己打开的 Vivado，不会启动新的。需要事先运行过
      ``vivado-mcp install``，并且 Vivado 是在那之后打开的。

    用同一个 session_id 再次调用会复用现有会话。

    Args:
        session_id: 会话标识符，默认 "default"。
        mode: ``"gui"`` / ``"tcl"`` / ``"attach"``，默认 ``"gui"``。
        port: 连接用的端口，默认 9999；``tcl`` 方式不使用。只换 session_id 不换端口，
            连到的仍是同一个 Vivado。需要独立的 Vivado 时传 ``port=0``（自动分配空闲
            端口），端口被别的程序占用时也这样做。
        vivado_path: 可选，Vivado 可执行文件的路径。留空则自动查找。
        timeout: 最多等待的秒数，默认 120。``gui`` 方式建议不低于 120。
    """
    manager = _get_manager(ctx)

    path = vivado_path if vivado_path else None
    try:
        session, banner = await manager.start_session(
            session_id=session_id,
            vivado_path=path,
            timeout=float(timeout),
            mode=mode,
            port=int(port),
        )
        status = session.status_dict()
        attached = status["mode"] == "attach"
        if attached:
            # 连上的不一定是配置里的那个 Vivado,只写它自己报告的版本
            vivado = f"Vivado {status.get('vivado_version') or ''}".rstrip() + "（你自己打开的）"
        else:
            vivado = f"Vivado: {status['vivado_path']}"
        ascii_warn = _check_ascii_paths(
            None if attached else status["vivado_path"], status.get("cwd")
        )
        # MCP 自己 spawn 的 Vivado 已去掉该变量,只有 attach 外部进程才可能受影响
        curdir_warn = _check_win_curdir_policy() if attached else ""
        return (
            f"会话 '{session_id}' 已就绪（mode={status['mode']}）。\n"
            f"{vivado}\n"
            f"状态: {status['state']}\n\n"
            f"--- 启动信息 ---\n{banner}"
            f"{ascii_warn}"
            f"{curdir_warn}"
            f"{update_check.session_notice()}"
        )
    except ValueError as e:
        return f"[ERROR] {e}"
    except Exception as e:
        return f"[ERROR] 启动会话 '{session_id}' 失败: {e}"


@mcp.tool()
async def stop_session(
    session_id: str = "default",
    ctx: Context = None,
) -> str:
    """关闭指定的 Vivado 会话。

    对已退出的会话:清理并清除退出记录,不删工作目录里的文件(它们是诊断证据)。

    Args:
        session_id: 要关闭的会话标识符。
    """
    manager = _get_manager(ctx)
    try:
        return await manager.stop_session(session_id)
    except Exception as e:
        # 与 close_all 的兜底一致:stop 异常不能裸出 MCP 工具层。
        # manager 是 stop 成功后才 pop,失败时会话仍在 _sessions,可重试
        logger.error("关闭会话 '%s' 失败: %s", session_id, e)
        return (
            f"[ERROR] 关闭会话 '{session_id}' 失败: {type(e).__name__}: {e}。"
            "会话仍保留,可重试 stop_session。"
        )


@mcp.tool()
async def list_sessions(ctx: Context = None) -> str:
    """列出 Vivado 会话及其状态,包括已退出会话的退出诊断(``state="dead"``)。"""
    manager = _get_manager(ctx)
    sessions = await manager.list_sessions()

    if not sessions:
        return "当前没有活跃的 Vivado 会话。使用 start_session 启动一个新会话。"

    return json.dumps(sessions, indent=2, ensure_ascii=False)
