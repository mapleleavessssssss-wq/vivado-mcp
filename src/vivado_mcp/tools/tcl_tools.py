"""通用 Tcl 执行工具：run_tcl / safe_tcl。

**设计哲学**：能用 run_tcl 做的事就不包装成专用工具——
一个工具的存在应该是因为它提供"Tcl 做不了或做不好"的本地价值（如结构化解析、
跨命令协议、本地知识库）。绝大多数 Vivado 操作就是一行 Tcl，让 AI 自己拼。

- ``run_tcl`` — 执行任意 Tcl 命令（AI 自己负责引号 / 路径 / 标识符安全性）
- ``safe_tcl`` — 带参数模板的版本，自动用 Tcl ``list`` 规则转义参数，
  Windows 路径含空格 / 中文 / ``$`` / ``[]`` / ``{}`` / 反斜杠也能安全执行
"""

import re

from mcp.server.mcpserver import Context

from vivado_mcp.server import _no_session, _require_session, _safe_execute, mcp
from vivado_mcp.vivado.tcl_utils import tcl_quote


@mcp.tool()
async def run_tcl(
    command: str,
    session_id: str = "default",
    timeout: int = 120,
    ctx: Context = None,
) -> str:
    r"""执行任意 Vivado Tcl 命令。支持所有 Vivado Tcl API。

    这是最通用的工具，可以执行任何 Vivado Tcl 命令，包括：

    - 工程: ``create_project``, ``open_project``, ``add_files``, ``set_property top``
    - 约束: ``create_clock``, ``set_property PACKAGE_PIN``
    - IP: ``create_ip``, ``generate_target``, ``set_property CONFIG.*``
    - Block Design: ``create_bd_design``, ``create_bd_cell``, ``connect_bd_intf_net``
    - 查询: ``get_ports``, ``get_cells``, ``get_property STATUS [get_runs]``
    - 报告: ``report_utilization -return_string``, ``report_timing_summary -return_string``
    - 仿真: ``launch_simulation``, ``run 100ns``, ``add_wave``
    - 以及任何其他 Vivado Tcl 命令

    支持多行脚本（用换行符分隔）。

    **路径含特殊字符时请用 safe_tcl 而非 run_tcl**，避免 Tcl 解析错误。

    **仿真前请先看 Prompt ``simulation_bringup``**，里面有 XSim 命令的注意事项。最常遇到的两条：

    - 路径里有 ``[0]`` 时用花括号包住，例如 ``add_wave {/tb/gen_ch[0].u/sig}``，
      否则 Tcl 会把 ``[0]`` 当成命令执行。
    - testbench 的 task 里不要写 ``$finish``，要放到 initial 或 always 里。Vivado 2019.1
      会因此弹出 ``Unable to Open File`` 窗口，``run`` 要等窗口关闭才返回。

    Args:
        command: Tcl 命令文本（支持多行）。
        session_id: 目标会话 ID，默认 "default"。
        timeout: 命令执行超时秒数，默认 120。注意超时语义:超时只是 MCP 停止
            等待并返回错误,**命令在 Vivado 里仍在继续跑**(不会被取消),它跑完
            之前,后续命令会被拒绝并提示稍后重试。长任务(综合/实现/比特流)请改用
            run_synthesis / run_implementation / generate_bitstream
            (Python 轮询不阻塞),或按预期耗时调大本值。
    """
    session = _require_session(ctx, session_id)
    if not session:
        return _no_session(ctx, session_id)

    return await _safe_execute(session, command, float(timeout), "命令执行失败")


# 只有 {N}（N 为 ASCII 十进制数字）是占位符，其余花括号原样交给 Tcl。
# 不用 \d：它会匹配全角 / 阿拉伯-印度数字，int() 也照收
_PLACEHOLDER_RE = re.compile(r"\{([0-9]+)\}")


@mcp.tool()
async def safe_tcl(
    template: str,
    args: list[str] | None = None,
    session_id: str = "default",
    timeout: int = 120,
    ctx: Context = None,
) -> str:
    """执行带参数的 Tcl 命令模板，自动用 Tcl list 规则转义参数。

    适用场景：命令中含文件路径、端口名、字符串值等可能有特殊字符的输入。
    Tcl 的 ``$``、``[]``、``{}``、反斜杠、空格都会被正确转义，防注入且防解析错。

    用法示例：

    - ``safe_tcl("create_project {0} {1} -part {2}",
      args=["my_proj", "C:/path with space", "xc7a35tcpg236-1"])``
    - ``safe_tcl("read_verilog {0}", args=["C:/files/top with $dollar.v"])``
    - ``safe_tcl("set_property PACKAGE_PIN {0} [get_ports {1}]",
      args=["W5", "clk"])``

    template 用 ``{0}`` / ``{1}`` 占位符，args 中每个元素会被
    ``tcl_quote()`` 包装成 ``"..."`` 并转义所有特殊字符。只有 ``{N}``（N 为数字）
    是占位符，除此之外的花括号（如 ``{Memory Initialization Files}``、``{*}``、
    ``{}``）原样传给 Tcl，无需 ``{{ }}`` 转义。

    Args:
        template: Tcl 命令模板，用 {0}/{1}/... 表示参数位置。
        args: 参数值列表，将被自动转义。
        session_id: 目标会话 ID，默认 "default"。
        timeout: 命令执行超时秒数，默认 120。
    """
    if args is None:
        args = []
    quoted = [tcl_quote(str(a)) for a in args]
    out_of_range: list[str] = []

    def _sub(m: re.Match) -> str:
        # 超长数字先按长度判越界，避免 int() 触发 4300 位上限 ValueError
        digits = m.group(1).lstrip("0") or "0"
        if len(digits) <= 9 and int(digits) < len(quoted):
            return quoted[int(digits)]
        out_of_range.append(m.group(0))
        return m.group(0)

    cmd = _PLACEHOLDER_RE.sub(_sub, template)
    if out_of_range:
        bad = ", ".join(dict.fromkeys(out_of_range))
        return (
            f"[ERROR] safe_tcl 模板占位符 {bad} 超出 args 范围"
            f"（共 {len(args)} 个）。若这是 Tcl 字面量（如 if {{1}}），请改写"
            f"（如 if 1 / 用变量）。template={template!r}, args={args!r}"
        )

    session = _require_session(ctx, session_id)
    if not session:
        return _no_session(ctx, session_id)

    return await _safe_execute(session, cmd, float(timeout), "safe_tcl 执行失败")
