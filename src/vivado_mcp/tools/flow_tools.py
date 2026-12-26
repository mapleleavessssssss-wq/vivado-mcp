"""设计流程工具。

run_synthesis / run_implementation / generate_bitstream / program_device。
封装 Vivado 长时间运行的操作，提供超时管理和进度反馈。
综合/实现完成后自动执行警告诊断，bitstream 生成前自动安全检查。

**D5 架构**：长任务使用 Python 侧轮询 STATUS/PROGRESS，不再依赖 Tcl `wait_on_run`
阻塞事件循环。这样 subprocess 和 GuiSession 两种实现共用同一套轮询代码，
GUI 模式下 Vivado 界面保持响应。
"""

import asyncio
import logging
import os
import re
import socket
import time

from mcp.server.mcpserver import Context

from vivado_mcp.analysis import run_status
from vivado_mcp.analysis.bit_header_parser import parse_bit
from vivado_mcp.analysis.ltx_parser import parse_ltx
from vivado_mcp.analysis.timing_evidence import stale_note
from vivado_mcp.analysis.warning_parser import parse_diag_counts, parse_pre_bitstream
from vivado_mcp.server import _no_session, _require_session, _safe_execute, mcp
from vivado_mcp.tcl_scripts import (
    CHECK_HW_ILAS,
    CHECK_PRE_BITSTREAM,
    CLEAR_HW_PROBES,
    COUNT_WARNINGS,
    LAUNCH_RUN_IF_IDLE,
    OPEN_HW_MANAGER,
    OPEN_HW_TARGET,
    POLL_RUN_STATUS,
    QUERY_FILESET_OVERRIDES,
    SELECT_HW_DEVICE,
    query_run_stale,
)
from vivado_mcp.vivado.base_session import SessionBusyError
from vivado_mcp.vivado.tcl_utils import to_tcl_path, validate_identifier

logger = logging.getLogger(__name__)

# 轮询间隔（秒）。综合/实现任务通常以分钟计，2 秒足够快响应完成事件
_POLL_INTERVAL_SEC = 2.0

# 状态查询连续报 Tcl 错(工程被关、run 被删)达到这个次数就停止等待
_MAX_POLL_TCL_ERRORS = 3

# 两步之间会短暂显示上一步 Complete。进度不到 100% 时,连续看到这么多次才算真的停了
_STABLE_COMPLETE_POLLS = 5

# 启动后一直是 Not started,说明 run 没跑起来(常见原因是它依赖的 IP 综合失败)
_MAX_NOT_STARTED_POLLS = 15

# --------------------------------------------------------------------------- #
#  内部辅助：综合 / 实现 / bitstream 共享的轮询逻辑(单一来源,勿复制)
# --------------------------------------------------------------------------- #

def _progress_hint(session, run_name: str) -> str:
    """放弃等待时附上的说明:run 没有被停止,怎么接着看。"""
    return (
        f"run '{run_name}' 没有被停止,可能仍在运行,请勿重复启动。\n"
        f"继续查看: get_run_progress(run_name='{run_name}', "
        f"session_id='{session.session_id}')"
    )


def _launch_timeout_text(session, run_name: str, label: str, error: Exception) -> str:
    """启动命令超时的说明。命令还在 Vivado 里跑,不能说成启动失败。"""
    return (
        f"[ERROR] 启动{label}的命令超时未返回,仍在 Vivado 中执行"
        f"(IP 较多时提交 run 会比较久): {error}\n"
        f"{_progress_hint(session, run_name)}"
    )


async def _poll_run_until_done(
    session,
    run_name: str,
    timeout_sec: float,
    ctx: Context,
    final_step: str = "",
) -> tuple[str, str, str, str]:
    """每 2s 轮询 run STATUS/PROGRESS 直到终态(完成/失败/取消/没启动)或超时。

    Tcl 片段在 tcl_scripts.POLL_RUN_STATUS(单一定义);本 helper 是
    _launch_and_wait 和 generate_bitstream 的共用轮询循环。

    run 在独立进程里跑,一次查询没得到应答不代表它停了。Vivado 单线程,用户在 GUI 里
    打开大设计就能让查询超时,之后的查询又会因"上一条命令仍在执行"被会话拒绝。
    这两种情况都继续等,直到总超时。会话断开等其他异常立即上抛。

    Args:
        final_step: 要等到哪一步完成(如 ``write_bitstream``)。启动后第一次查询可能还是
            上一步的 ``route_design Complete!``,不能当成这一步已经完成。

    Returns:
        ``(outcome, final_status, final_progress, final_elapsed)``,
        outcome ∈ {"done", "stopped", "timeout"}。"done" 表示跑完或报错,已上报 100% 进度;
        "stopped" 表示被取消、没启动,或停在 final_step 之前。
        超时前最后一次查询没得到应答时,final_status 会注明状态不是最新的。

    Raises:
        RuntimeError: 状态查询连续 ``_MAX_POLL_TCL_ERRORS`` 次报 Tcl 错。
        其余 execute 异常原样上抛,由调用方格式化错误消息。
    """
    deadline = time.time() + timeout_sec
    final_status = "UNKNOWN"
    final_progress = "0%"
    final_elapsed = ""
    last_progress_int = 0
    tcl_errors = 0
    no_reply = ""
    outcome = "done"
    last_seen = ""
    same_seen = 0

    await ctx.report_progress(progress=0, total=100)

    while time.time() < deadline:
        try:
            poll = await session.execute(
                POLL_RUN_STATUS.format(run_name=run_name), timeout=15.0
            )
        # Python 3.10 的 asyncio.TimeoutError 与内置 TimeoutError 是不同类型。
        except (asyncio.TimeoutError, TimeoutError, SessionBusyError) as e:
            logger.warning("查询 run '%s' 状态未得到应答,继续等待: %s", run_name, e)
            no_reply = str(e).split("\n", 1)[0]
            await asyncio.sleep(_POLL_INTERVAL_SEC)
            continue
        no_reply = ""

        if poll.is_error:
            tcl_errors += 1
            if tcl_errors >= _MAX_POLL_TCL_ERRORS:
                raise RuntimeError(
                    f"查询 run '{run_name}' 连续 {tcl_errors} 次报错"
                    f"(工程可能已关闭): {poll.output[:200]}"
                )
            await asyncio.sleep(_POLL_INTERVAL_SEC)
            continue
        tcl_errors = 0

        line = next(
            (ln for ln in poll.output.splitlines() if ln.startswith("VMCP_POLL|")),
            None,
        )
        if line:
            parts = line[len("VMCP_POLL|"):].split("|")
            if len(parts) >= 2:
                final_status = parts[0]
                final_progress = parts[1]
                final_elapsed = parts[2] if len(parts) >= 3 else ""

        # 进度更新
        try:
            progress_int = int(final_progress.rstrip("%").strip() or "0")
        except ValueError:
            progress_int = last_progress_int
        if progress_int != last_progress_int:
            await ctx.report_progress(progress=progress_int, total=100)
            last_progress_int = progress_int

        same_seen = same_seen + 1 if final_status == last_seen else 1
        last_seen = final_status

        if run_status.is_error(final_status):
            break
        if run_status.is_canceled(final_status):
            outcome = "stopped"
            break
        if run_status.is_complete(final_status):
            reached = not final_step or run_status.completed_step(final_status) == final_step
            if reached and progress_int >= 100:
                break
            if same_seen >= _STABLE_COMPLETE_POLLS:
                outcome = "done" if reached else "stopped"
                break
        elif (final_status.strip().lower() == "not started"
              and same_seen >= _MAX_NOT_STARTED_POLLS):
            outcome = "stopped"
            break

        await asyncio.sleep(_POLL_INTERVAL_SEC)
    else:
        if no_reply:
            final_status += f"(不是最新状态,最近一次查询无应答: {no_reply})"
        return ("timeout", final_status, final_progress, final_elapsed)

    if outcome == "done":
        await ctx.report_progress(progress=100, total=100)
    return (outcome, final_status, final_progress, final_elapsed)


def _stopped_text(run_name: str, label: str, status: str, progress: str) -> str:
    """run 停了但没有完成时的说明。"""
    if run_status.is_canceled(status):
        reason = "run 被取消了"
        advice = "如需继续,请重新启动。"
    elif run_status.is_complete(status):
        reason = f"run 停在 {run_status.completed_step(status)},没有继续往下跑"
        advice = f"请运行 get_critical_warnings(run_name='{run_name}') 查看原因。"
    else:
        reason = "run 一直没有启动"
        advice = (
            "常见原因是它依赖的 IP 综合失败,可以查看全部 run 的状态:\n"
            "run_tcl('foreach r [get_runs] { puts \"$r: [get_property STATUS $r]\" }')"
        )
    return f"[ERROR] {label}没有完成: {reason}。\n状态: {status}\n进度: {progress}\n{advice}"


async def _query_fileset_overrides(session) -> list[str]:
    """PRD B4:查 sources_1 的 generic / verilog_define,格式化成结果行。

    Returns:
        要追加进结果的行列表:成功时两行 ``applied_generic: ...`` /
        ``applied_verilog_define: ...``(空值明示「(无)」);
        查询失败时一行 ``[DEGRADED]``(含具体原因,不阻塞主流程)。
    """
    try:
        ov = await session.execute(QUERY_FILESET_OVERRIDES, timeout=15.0)
    except Exception as e:
        logger.warning("查询 fileset 参数覆盖(generic/verilog_define)异常: %s", e)
        return [f"[DEGRADED] generic/verilog_define 查询异常: {e}"]

    if ov.is_error:
        logger.warning(
            "查询 fileset 参数覆盖失败(rc=%d): %s", ov.return_code, ov.output[:200]
        )
        return [
            f"[DEGRADED] generic/verilog_define 查询失败"
            f"(rc={ov.return_code}): {ov.output[:200]}"
        ]

    applied_generic = "(无)"
    applied_vdefine = "(无)"
    for ln in ov.output.splitlines():
        s = ln.strip()
        if s.startswith("VMCP_FS_OVERRIDE:generic="):
            applied_generic = s[len("VMCP_FS_OVERRIDE:generic="):].strip() or "(无)"
        elif s.startswith("VMCP_FS_OVERRIDE:verilog_define="):
            applied_vdefine = (
                s[len("VMCP_FS_OVERRIDE:verilog_define="):].strip() or "(无)"
            )
    return [
        f"applied_generic: {applied_generic}",
        f"applied_verilog_define: {applied_vdefine}",
    ]


def _check_run_args(jobs: int, timeout_minutes: int) -> str:
    """启动前检查数值。先 reset_run 再启动失败的话,旧结果就没了。"""
    if jobs < 1:
        return f"[ERROR] jobs 至少为 1,当前是 {jobs}。run 没有启动,原有结果不变。"
    if timeout_minutes <= 0:
        return (
            f"[ERROR] timeout_minutes 必须大于 0,当前是 {timeout_minutes}。"
            "run 没有启动,原有结果不变。"
        )
    return ""


# --------------------------------------------------------------------------- #
#  内部辅助：综合 / 实现共享的 launch-and-wait 逻辑
# --------------------------------------------------------------------------- #

async def _launch_and_wait(
    session,
    run_name: str,
    jobs: int,
    timeout_minutes: int,
    label: str,
    ctx: Context,
    wait: bool = True,
) -> str:
    """原子启动 run；按 wait 选择立即返回或轮询、open_run、诊断。

    不再调用 Tcl 的 `wait_on_run`（它会阻塞 Vivado event loop，
    GUI 模式下会冻住界面）。wait=True 时改用 Python 每 2 秒查一次
    STATUS/PROGRESS；wait=False 时返回 job_id，由 get_run_progress 查询。
    """
    timeout_sec = timeout_minutes * 60.0

    # ------------------- 0. PRD B4:读取实际生效的参数覆盖 -------------------
    # 在 reset_run 之前查 generic / verilog_define,结果里明示,
    # 防止"以为 set_property generic 生效了实际没设上"的隐性坑。
    override_lines = await _query_fileset_overrides(session)

    # ------------------- 1. 启动 -------------------
    try:
        launch_result = await session.execute(
            LAUNCH_RUN_IF_IDLE.format(run_name=run_name, jobs=jobs), timeout=60.0
        )
        if launch_result.is_error:
            return f"[ERROR] 启动 {label} 失败:\n{launch_result.output}"
    except (asyncio.TimeoutError, TimeoutError) as e:
        return _launch_timeout_text(session, run_name, label, e)
    except Exception as e:
        return f"[ERROR] 启动 {label} 失败: {e}"

    launch_line = next(
        (
            line for line in launch_result.output.splitlines()
            if line.startswith("VMCP_RUN_LAUNCH|")
        ),
        None,
    )
    if launch_line is None:
        return f"[ERROR] 启动 {label} 失败: Vivado 未返回 VMCP_RUN_LAUNCH 状态标记"

    launch_parts = launch_line.split("|", 2)
    launch_state = launch_parts[1] if len(launch_parts) >= 2 else ""
    launch_status = launch_parts[2] if len(launch_parts) >= 3 else ""
    if launch_state == "busy":
        return (
            f"[BUSY] {label} run '{run_name}' 已在运行，未执行 reset_run。\n"
            f"状态: {launch_status}\n"
            f"请用 get_run_progress(run_name='{run_name}', "
            f"session_id='{session.session_id}') 查询。"
        )
    if launch_state == "missing":
        return f"[ERROR] 启动 {label} 失败: 找不到 run '{run_name}'"
    if launch_state != "started":
        return f"[ERROR] 启动 {label} 失败: 未知启动状态 {launch_state!r}"

    if not wait:
        result_parts = [
            f"{label}已异步启动。",
            f"job_id: {session.session_id}:{run_name}",
            f"状态: {launch_status or '已提交'}",
            (
                f"查询: get_run_progress(run_name='{run_name}', "
                f"session_id='{session.session_id}')"
            ),
        ]
        result_parts.extend(override_lines)
        return "\n".join(result_parts)

    # ------------------- 2. 轮询 -------------------
    try:
        outcome, final_status, final_progress, final_elapsed = (
            await _poll_run_until_done(session, run_name, timeout_sec, ctx)
        )
    except Exception as e:
        return f"[ERROR] 轮询 {label} 状态失败: {e}\n{_progress_hint(session, run_name)}"
    if outcome == "timeout":
        return (
            f"[ERROR] 等待{label}超时（{timeout_minutes} 分钟），"
            f"最后状态: {final_status}，进度: {final_progress}\n"
            f"{_progress_hint(session, run_name)}"
        )

    if outcome == "stopped":
        return _stopped_text(run_name, label, final_status, final_progress)

    # ------------------- 3. B4 修复：自动 open_run -------------------
    # 综合/实现完成后自动打开设计，让紧随其后的 report_* / report_io 能工作。
    # catch 保护：run 可能已经打开（无害），或有其他运行时错误
    # 注意:catch 吞异常后外层 return_code=0,所以不能只看 is_error。
    # 必须把 $__open_err 的内容 puts 出来,Python 侧检测 VMCP_OPEN_ERR: 前缀。
    open_note = ""
    if run_status.is_complete(final_status):
        try:
            open_result = await session.execute(
                f"if {{[catch {{ open_run {run_name} }} __open_err]}} "
                f'{{ puts "VMCP_OPEN_ERR:$__open_err" }}',
                timeout=120.0,
            )
            # 外层 is_error (Tcl 语法错等) 和内层 VMCP_OPEN_ERR 都要看
            err_line = next(
                (ln for ln in open_result.output.splitlines()
                 if ln.startswith("VMCP_OPEN_ERR:")),
                None,
            )
            if open_result.is_error:
                open_note = f"(open_run 自动打开失败: {open_result.output[:200]})"
            elif err_line:
                inner = err_line[len("VMCP_OPEN_ERR:"):].strip()
                # "already open" 这类无害信息不告警
                if "already" not in inner.lower():
                    open_note = f"(open_run 返回错误: {inner[:200]})"
        except Exception as e:
            open_note = f"(open_run 自动打开异常: {e})"

    # ------------------- 4. 诊断概览 -------------------
    result_parts: list[str] = [
        f"--- {label}结果 ---",
        f"状态: {final_status}",
        f"进度: {final_progress}",
        f"耗时: {final_elapsed}",
    ]
    result_parts.extend(override_lines)
    if open_note:
        result_parts.append(open_note)
    failed = run_status.failures(final_status)
    if failed:
        result_parts.insert(
            0,
            f"!! {label}已跑完,但{'、'.join(failed)} !! "
            "请用 get_timing_report 查看时序,"
            "用 run_tcl('report_route_status -return_string') 查看布线。",
        )

    try:
        diag_result = await session.execute(
            COUNT_WARNINGS.format(run_name=run_name), timeout=30.0
        )
        if diag_result.is_error:
            # 计数命令本身失败:不能把 -1 哨兵打成数字误导 AI,显式降级
            result_parts.append(
                f"\n[DEGRADED] 诊断计数不可用(rc={diag_result.return_code}): "
                f"{diag_result.output[:200]}"
            )
        else:
            errors, cw, w = parse_diag_counts(diag_result.output)
            if errors < 0 or cw < 0:
                # -1 哨兵 = runme.log 缺失或输出无 VMCP_DIAG 标记
                result_parts.append(
                    "\n[DEGRADED] 诊断计数不可用: "
                    "runme.log 缺失或未匹配到 VMCP_DIAG 标记"
                )
            else:
                if cw > 0:
                    result_parts.insert(
                        0,
                        f"!! 发现 {cw} 条 CRITICAL WARNING !! "
                        f"建议立即运行 get_critical_warnings(run_name='{run_name}') "
                        "查看分类详情和修复建议。",
                    )
                if errors > 0:
                    result_parts.insert(
                        0,
                        f"!! 发现 {errors} 条 ERROR !! "
                        f"请运行 get_critical_warnings(run_name='{run_name}') 查看详情。",
                    )
                result_parts.append(
                    f"\n诊断概览: errors={errors},"
                    f" critical_warnings={cw}, warnings={w}"
                )
    except Exception as e:
        # 诊断失败不阻塞主流程，但要告诉用户原因（1.4 错误处理铁律）
        result_parts.append(f"\n（诊断统计失败: {e}）")

    # 失败放在最前面。日志里没有 ERROR 行时,只看"诊断概览: errors=0"会以为成功了
    if run_status.is_error(final_status):
        result_parts.insert(
            0,
            f"[ERROR] {label}失败，停在 {final_status}。"
            f"请运行 get_critical_warnings(run_name='{run_name}') 查看原因。",
        )

    return "\n".join(result_parts)


# --------------------------------------------------------------------------- #
#  工具定义
# --------------------------------------------------------------------------- #

@mcp.tool()
async def run_synthesis(
    run_name: str = "synth_1",
    jobs: int = 4,
    timeout_minutes: int = 30,
    session_id: str = "default",
    ctx: Context = None,
    wait: bool = True,
) -> str:
    """启动综合；默认等待完成，也可异步提交后查询状态。

    不调用 Tcl wait_on_run(会阻塞 Vivado event loop,GUI 模式冻住界面);
    wait=True 时 Python 每 2 秒查一次状态并上报进度；wait=False 时立即
    返回 job_id，随后用 get_run_progress 查询。

    Args:
        run_name: 综合 run 名称，默认 "synth_1"。
        jobs: 并行任务数，默认 4。
        timeout_minutes: 超时分钟数，默认 30。
        session_id: 目标会话 ID。
        wait: True 等待完成并诊断；False 启动后立即返回 job_id。
    """
    try:
        run_name = validate_identifier(run_name, "run_name")
    except ValueError as e:
        return f"[ERROR] {e}"
    if bad := _check_run_args(jobs, timeout_minutes):
        return bad

    session = _require_session(ctx, session_id)
    if not session:
        return _no_session(ctx, session_id)

    return await _launch_and_wait(
        session, run_name, jobs, timeout_minutes, "综合", ctx, wait=wait
    )


@mcp.tool()
async def run_implementation(
    run_name: str = "impl_1",
    jobs: int = 4,
    timeout_minutes: int = 60,
    session_id: str = "default",
    ctx: Context = None,
    wait: bool = True,
) -> str:
    """启动实现（布局布线）；默认等待完成，也可异步提交。

    不调用 Tcl wait_on_run(会阻塞 Vivado event loop,GUI 模式冻住界面);
    wait=True 时 Python 每 2 秒查一次 STATUS/PROGRESS；wait=False 时立即
    返回 job_id，随后用 get_run_progress 查询。

    Args:
        run_name: 实现 run 名称，默认 "impl_1"。
        jobs: 并行任务数，默认 4。
        timeout_minutes: 超时分钟数，默认 60。
        session_id: 目标会话 ID。
        wait: True 等待完成并诊断；False 启动后立即返回 job_id。
    """
    try:
        run_name = validate_identifier(run_name, "run_name")
    except ValueError as e:
        return f"[ERROR] {e}"
    if bad := _check_run_args(jobs, timeout_minutes):
        return bad

    session = _require_session(ctx, session_id)
    if not session:
        return _no_session(ctx, session_id)

    return await _launch_and_wait(
        session, run_name, jobs, timeout_minutes, "实现", ctx, wait=wait
    )


def _not_implemented_text(impl_run: str, status: str) -> str:
    """能明确读到状态、且实现没有完成时的说明;其他情况返回空字符串。"""
    if status.strip().upper() in ("", "UNKNOWN") or run_status.is_routed(status):
        return ""
    # 上次只有生成比特流这一步失败,布线结果还在,可以直接重试
    if status.lower().startswith("write_bitstream") and not run_status.is_running(status):
        return ""
    default = impl_run == "impl_1"
    if run_status.is_running(status):
        advice = (
            f"{impl_run} 正在运行,用 get_run_progress(run_name='{impl_run}') 查看进度,结束后再试。"
        )
    elif run_status.is_error(status):
        advice = (
            f"{impl_run} 上次失败,请先运行 "
            f"get_critical_warnings({'' if default else f'run_name={impl_run!r}'}) 查看原因。"
        )
    else:
        advice = f"请先运行 run_implementation({'' if default else f'run_name={impl_run!r}'})。"
    return (
        f"[ERROR] 实现还没有完成，无法检查严重警告。{advice}\n"
        f"实现状态: {status}"
    )


@mcp.tool()
async def generate_bitstream(
    impl_run: str = "impl_1",
    jobs: int = 4,
    timeout_minutes: int = 30,
    force: bool = False,
    session_id: str = "default",
    ctx: Context = None,
) -> str:
    """生成比特流文件。在实现完成后执行。

    默认启用前置安全检查：实现没有完成，或发现 CRITICAL WARNING 时停止，
    需确认无风险后使用 force=True 跳过检查。时序不满足或结果已过期时照常生成，
    但会在结果开头说明。返回 .bit 文件的完整路径。

    Args:
        impl_run: 实现 run 名称，默认 "impl_1"。
        jobs: 并行任务数，默认 4。
        timeout_minutes: 超时分钟数，默认 30。
        force: 跳过 CRITICAL WARNING 安全检查，默认 False。
        session_id: 目标会话 ID。
    """
    try:
        impl_run = validate_identifier(impl_run, "impl_run")
    except ValueError as e:
        return f"[ERROR] {e}"
    if bad := _check_run_args(jobs, timeout_minutes):
        return bad

    session = _require_session(ctx, session_id)
    if not session:
        return _no_session(ctx, session_id)

    # 前置安全检查：force=False 时确认实现已完成,再检测 CRITICAL WARNING。
    # 检查本身失败时不拦截,但必须降级为显式 [DEGRADED](追加进最终返回),
    # 不允许静默放行 —— 否则"未布线/日志不可读"这类信号会被吞掉。
    precheck_warn = ""
    status = ""
    if not force:
        try:
            pre_result = await session.execute(
                CHECK_PRE_BITSTREAM.format(impl_run=impl_run), timeout=30.0
            )
            status, cw_count, samples = parse_pre_bitstream(pre_result.output)
            if not pre_result.is_error and (blocked := _not_implemented_text(impl_run, status)):
                return blocked

            if pre_result.is_error or cw_count < 0:
                # Tcl 报错(run 不存在/无工程)或输出无 VMCP_PRE_BIT 标记(-1 哨兵)
                reason = (
                    f"rc={pre_result.return_code}, 输出: {pre_result.output[:200]}"
                    if pre_result.is_error
                    else "输出未匹配到 VMCP_PRE_BIT 标记(run 不存在或日志不可读)"
                )
                logger.warning("bitstream 前置安全检查未能执行: %s", reason)
                precheck_warn = (
                    f"[DEGRADED] 严重警告检查未能执行: {reason}。"
                    "这次没有检查严重警告，烧板前请运行 check_bitstream_readiness。"
                )
            elif cw_count > 0:
                lines = [
                    f"!! 安全检查未通过: 发现 {cw_count} 条 CRITICAL WARNING !!",
                    f"实现状态: {status}",
                    "",
                    "前 10 条 CRITICAL WARNING 样本:",
                ]
                for s in samples:
                    lines.append(f"  - {s}")
                lines.append("")
                lines.append(
                    f"建议: 先运行 get_critical_warnings(run_name='{impl_run}') 查看详情并修复。"
                )
                lines.append(
                    "如确认可忽略，请使用 force=True 跳过安全检查。"
                )
                return "\n".join(lines)
        except Exception as e:
            # 安全检查本身失败不应阻塞——降级为跳过检查。但一定要告诉用户:
            # 否则"未布线"这种致命信号会被静默吞,用户以为一切正常继续跑。
            logger.warning(
                "bitstream 前置安全检查失败,降级跳过: %s: %s",
                type(e).__name__, e,
            )
            precheck_warn = (
                f"[DEGRADED] 严重警告检查失败: {type(e).__name__}: {e}。"
                "这次没有检查严重警告，烧板前请运行 check_bitstream_readiness。"
            )

    # D5 架构同步到 bitstream:不再用 Tcl wait_on_run(阻塞 Vivado event loop,
    # GUI 模式下界面冻住)。改 Python 轮询 STATUS/PROGRESS,界面保持响应 +
    # 提供进度反馈。
    timeout_sec = timeout_minutes * 60.0

    # 启动 —— 到 write_bitstream step 为止,不重置 route 结果
    try:
        launch_result = await session.execute(
            f"launch_runs {impl_run} -to_step write_bitstream -jobs {jobs}",
            timeout=60.0,
        )
        if launch_result.is_error:
            return f"[ERROR] 启动比特流生成失败:\n{launch_result.output}"
    except (asyncio.TimeoutError, TimeoutError) as e:
        return _launch_timeout_text(session, impl_run, "比特流生成", e)
    except Exception as e:
        return f"[ERROR] 启动比特流生成失败: {e}"

    # 轮询(与 _launch_and_wait 共用 _poll_run_until_done,单一来源)
    try:
        outcome, final_status, final_progress, final_elapsed = (
            await _poll_run_until_done(
                session, impl_run, timeout_sec, ctx, final_step="write_bitstream"
            )
        )
    except Exception as e:
        return f"[ERROR] 轮询比特流状态失败: {e}\n{_progress_hint(session, impl_run)}"
    if outcome == "timeout":
        return (
            f"[ERROR] 等待比特流生成超时({timeout_minutes} 分钟)。"
            f"最后状态: {final_status},进度: {final_progress}\n"
            f"{_progress_hint(session, impl_run)}"
        )

    if outcome == "stopped":
        return _stopped_text(impl_run, "比特流生成", final_status, final_progress)

    if run_status.is_error(final_status):
        return (
            f"[ERROR] 生成比特流失败。\n状态: {final_status}\n"
            f"进度: {final_progress}\n耗时: {final_elapsed}\n"
            f"建议:运行 get_critical_warnings(run_name='{impl_run}') 查看详情。"
        )

    # 查比特流输出目录和文件,顺带看结果是否已过期
    bit_files: list[str] = []
    stale = ""
    try:
        bit_result = await session.execute(
            f'set d [get_property DIRECTORY [get_runs {impl_run}]]\n'
            'puts "VMCP_BITDIR:$d"\n'
            'foreach __f [lsort [glob -nocomplain -directory $d *.bit]] '
            '{ puts "VMCP_BITFILE:$__f" }\n' + query_run_stale(impl_run),
            timeout=10.0,
        )
        bit_files = re.findall(r"^VMCP_BITFILE:(.+?)\s*$", bit_result.output, re.M)
        stale = stale_note(bit_result.output)
        bit_dir = next(
            (ln[len("VMCP_BITDIR:"):].strip()
             for ln in bit_result.output.splitlines()
             if ln.startswith("VMCP_BITDIR:")),
            "(未能读取)",
        )
    except Exception as e:
        bit_dir = f"(查询失败: {e})"

    if len(bit_files) == 1:
        located = (
            f"比特流文件: {bit_files[0]}\n"
            f"下载到 FPGA: program_device(bitstream_path={bit_files[0]!r})"
        )
    elif bit_files:
        located = "比特流文件(有多个,下载前确认用哪一个):\n" + "\n".join(
            f"  {path}" for path in bit_files
        )
    else:
        located = f"比特流目录: {bit_dir}\n[WARN] 目录里没有找到 .bit 文件"
    failed = run_status.failures(final_status) or run_status.failures(status)
    headline = ""
    if "时序不满足" in failed:
        headline = "比特流已生成，但时序不满足，上板可能不稳定\n"
    elif failed:
        headline = f"比特流已生成，但{'、'.join(failed)}\n"
    if stale:
        headline += f"[WARN] 比特流来自旧结果。{stale}\n"

    result_text = (
        f"{headline}--- 比特流生成结果 ---\n"
        f"状态: {final_status}\n"
        f"进度: {final_progress}\n"
        f"耗时: {final_elapsed}\n"
        f"{located}"
    )
    if precheck_warn:
        # 安全门检查失败时的显式降级标记:不拦截,但必须让 AI/用户看见
        result_text += f"\n{precheck_warn}"
    return result_text


def _probes_age(probes_path: str, bitstream_path: str) -> str:
    """自动找到的 .ltx 比比特流早很多时的提醒。

    同一次实现里 .ltx 可能先写出,大设计会差几个小时,所以超过 12 小时才提醒。
    """
    hours = (os.path.getmtime(bitstream_path) - os.path.getmtime(probes_path)) / 3600
    if hours <= 12:
        return ""
    return f"。注意: 它比比特流早 {hours:.0f} 小时,可能不是同一次生成的,波形会对错信号"


def _find_probes(bitstream_path: str, probes_file: str) -> tuple[str, str]:
    """确定要一起加载的 .ltx。返回 (绝对路径, 说明);没有可用的文件时路径为空。

    只自动用两种:和比特流同名的,或目录里唯一的一个。其他情况不猜,配错的探针文件
    会让波形对错信号。

    Raises:
        ValueError: 用户指定的文件不能用。
    """
    if probes_file:
        path = os.path.abspath(probes_file)
        if not path.lower().endswith(".ltx"):
            raise ValueError(f"探针文件扩展名不是 .ltx: {path}")
        if not os.path.isfile(path):
            raise ValueError(f"探针文件不存在: {path}")
        return path, "由 probes_file 指定"
    folder, bit_name = os.path.split(bitstream_path)
    try:
        names = [n for n in sorted(os.listdir(folder)) if n.lower().endswith(".ltx")]
    except OSError as e:
        logger.warning("列不出比特流所在目录,不自动查找探针文件: %s", e)
        return "", ""
    stem = os.path.splitext(bit_name)[0]
    for name in names:
        if os.path.splitext(name)[0] == stem:
            path = os.path.join(folder, name)
            return path, "与比特流同名,自动找到" + _probes_age(path, bitstream_path)
    if len(names) == 1:
        path = os.path.join(folder, names[0])
        return path, "比特流目录里唯一的 .ltx,自动找到" + _probes_age(path, bitstream_path)
    if names:
        return "", f"比特流目录里有 {len(names)} 个 .ltx,都和比特流不同名,没有加载。" \
                   "需要用 ILA 时请用 probes_file 指定一个"
    return "", ""


def _count_ilas(probes_file: str) -> int:
    """探针文件里的 ILA 个数。读不出来(如旧版 XML 格式)时按至少 1 个算。"""
    try:
        return len(parse_ltx(probes_file).ila_cores)
    except (OSError, ValueError) as e:
        logger.warning("读不出探针文件里的 ILA 个数: %s", e)
        return 1


def _is_local_host(host: str) -> bool:
    host = host.lower()
    return host in ("localhost", socket.gethostname().lower()) or host.startswith("127.")


async def _remote_hw_server_error(url: str) -> str:
    """远程 hw_server 连不上时返回说明,否则返回空串。

    本机地址不探测:Vivado 会尝试自己启动本机的 hw_server。
    认不出"主机:端口"的写法也不探测,交给 Vivado 处理。
    """
    match = re.fullmatch(r"([^:]+):(\d{1,5})", url)
    if not match or int(match[2]) > 65535:
        return ""
    host, port = match[1], int(match[2])
    if _is_local_host(host):
        return ""
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=5.0)
    except (OSError, asyncio.TimeoutError) as e:
        return (
            f"[ERROR] 连不上远程 hw_server {url}: {e or '5 秒内没有响应'}\n"
            "请检查: 1. 地址和端口正确；2. 那台电脑已开机，并且 hw_server 正在运行；"
            "3. 防火墙放行了这个端口。没有下载比特流。"
        )
    writer.close()
    return ""


@mcp.tool()
async def program_device(
    bitstream_path: str,
    target: str = "*",
    hw_server_url: str = "localhost:3121",
    session_id: str = "default",
    ctx: Context = None,
    probes_file: str = "",
) -> str:
    """编程 FPGA 设备。封装打开 Hardware Manager → 连接 → 下载多步操作。

    只烧 .bit 进 FPGA(掉电即丢)。要掉电自启动须烧 SPI flash,见下面配方。
    JTAG 链上有多个器件时,选型号与比特流一致的 FPGA,跳过 Zynq 的 arm_dap。
    已经在 Hardware Manager 里连好的服务器和打开的下载器会直接沿用,不会断开。

    设计里有 ILA 时会一起加载 .ltx 探针文件,并列出检测到的 ILA。

    **烧 flash 配方(run_tcl 逐步执行；步骤 5 不能省)**:
    先连好板子:用本工具下载一次比特流即可。手动连接时先 ``open_hw_manager``,
    2019.1 及更早的版本用 ``open_hw``(对应的关闭命令是 close_hw_manager / close_hw)。
    1. 查 flash 型号: ``get_cfgmem_parts -of [get_hw_devices xc*]``
       (或按板上 flash 用 -filter 选,如 mt25ql128-spi-x1_x2_x4)
    2. 生成 .mcs: ``write_cfgmem -format mcs -size 16 -interface SPIx4
       -loadbit {up 0x0 <top>.bit} -force out.mcs``
    3. 建 cfgmem 对象: ``create_hw_cfgmem -hw_device [current_hw_device]
       [lindex [get_cfgmem_parts <part>] 0]``
    4. 设属性四件套: ``set_property PROGRAM.FILES {out.mcs} [current_hw_cfgmem]``
       + PROGRAM.ERASE 1 / PROGRAM.CFG_PROGRAM 1 / PROGRAM.VERIFY 1，
       以及 PROGRAM.ADDRESS_RANGE {use_file}
    5. 先让 FPGA 能访问 flash(会冲掉 FPGA 里正在运行的设计):
       ``create_hw_bitstream -hw_device [current_hw_device]
       [get_property PROGRAM.HW_CFGMEM_BITFILE [current_hw_device]]``,
       再 ``program_hw_devices [current_hw_device]``
    6. 烧写: ``program_hw_cfgmem [current_hw_cfgmem]``
    7. 烧后 ``boot_hw_device [current_hw_device]`` 或断电重启从 flash 加载。
    (Zynq 用 .bin: ``write_cfgmem -format bin -interface SMAPx32 ...``)

    Args:
        bitstream_path: 比特流文件路径（.bit 文件）。
        target: 下载器(hw_target)过滤器，默认 "*"（优先用已打开的，否则用第一个）。
        hw_server_url: 硬件服务器地址，默认 "localhost:3121"。
        session_id: 目标会话 ID。
        probes_file: ILA 探针文件（.ltx）。留空时自动用比特流目录里同名的，
            或唯一的一个；都没有就只下载比特流。
    """
    # 路径预检:避免半路 program_hw_devices 才报 "file not found",
    # 此时 hw_server / hw_target 已连上,留下脏状态。
    # Vivado 的工作目录和 MCP 进程不同。先转绝对路径,两边才是同一个文件。
    bitstream_path = os.path.abspath(bitstream_path)
    if not os.path.isfile(bitstream_path):
        return (
            f"[ERROR] 比特流文件不存在: {bitstream_path}\n"
            "提示:先 generate_bitstream 或确认路径(常见位置:"
            "<proj>.runs/impl_1/<top>.bit)"
        )
    if not bitstream_path.lower().endswith(".bit"):
        return (
            f"[ERROR] 文件扩展名不是 .bit: {bitstream_path}\n"
            "program_device 只接受 .bit 文件(.bin/.mcs 用 write_cfgmem 烧 flash,"
            "配方见本工具 docstring)"
        )

    try:
        ltx_path, ltx_note = _find_probes(bitstream_path, probes_file)
    except ValueError as e:
        return f"[ERROR] {e}\n没有下载比特流。"

    # 轻量参数校验:两者都会裸拼进 Tcl,空串/含 Tcl 特殊字符直接报清晰错误,
    # 而不是半路炸出难懂的 Tcl 解析错(此时 hw_server 可能已连上,留脏状态)。
    _TCL_UNSAFE = set(' \t\n;$[]{}"\\')
    if not target or any(c in _TCL_UNSAFE for c in target):
        # 文案与实现对齐:实现是黑名单(只拒会破坏 Tcl 裸拼词法的字符)
        return (
            f"[ERROR] target 为空或含非法字符: {target!r}。"
            "不允许空白/;/$/[]/{}/引号/反斜杠"
            "(如 '*' 或 'localhost:3121/xilinx_tcf/...')"
        )
    if not hw_server_url or any(c in _TCL_UNSAFE or c == "*" for c in hw_server_url):
        return (
            f"[ERROR] hw_server_url 为空或含非法字符: {hw_server_url!r}。"
            "应形如 'localhost:3121' 或 '<主机名/IP>:<端口>'"
        )

    session = _require_session(ctx, session_id)
    if not session:
        return _no_session(ctx, session_id)

    server_error = await _remote_hw_server_error(hw_server_url)
    if server_error:
        return server_error

    bit_tcl = to_tcl_path(bitstream_path)
    try:
        header = await asyncio.to_thread(parse_bit, bitstream_path)
        # 只留型号本身(xc7z020clg400、xczu9eg),也避免把文件里的其他字符带进 Tcl
        bit_part = re.match(r"[A-Za-z0-9]*", header.part_normalized).group()
    except (OSError, ValueError) as e:
        logger.warning("读不出比特流的器件型号,不按型号选器件: %s", e)
        bit_part = ""

    set_probes, check_ilas = CLEAR_HW_PROBES, ""
    if ltx_path:
        # FULL_PROBES.FILE 旧版本没有。设置失败不影响下载,只提示
        set_probes = (
            f'set __ltx {to_tcl_path(ltx_path)}\n'
            f'puts "探针文件: $__ltx ({ltx_note})"\n'
            f'if {{[catch {{set_property PROBES.FILE $__ltx $dev}} __err]}} '
            f'{{ puts "\\[WARN\\] 设置探针文件失败: $__err" }}\n'
            f'catch {{set_property FULL_PROBES.FILE $__ltx $dev}}\n'
        )
        want = await asyncio.to_thread(_count_ilas, ltx_path)
        check_ilas = "\n" + CHECK_HW_ILAS.format(want=want)

    open_target = OPEN_HW_TARGET.format(
        url=hw_server_url, target=target,
        local=int(_is_local_host(hw_server_url.partition(":")[0])),
    )
    tcl = (
        f'{OPEN_HW_MANAGER}'
        f'{open_target}'
        f'set __bit_part "{bit_part}"\n'
        f'{SELECT_HW_DEVICE}'
        f'current_hw_device $dev\n'
        f'{set_probes}'
        f'set_property PROGRAM.FILE {bit_tcl} $dev\n'
        f'program_hw_devices $dev\n'
        f'puts "编程完成: $dev"\n'
        f'if {{[llength $__names] > 1}} '
        f'{{ puts "JTAG 链上的全部器件: $__names" }}'
        f'{check_ilas}'
    )

    # 读调试核要多花一些时间
    timeout = 90.0 if ltx_path else 60.0
    result = await _safe_execute(session, tcl, timeout, "编程设备失败")
    return f"{result}\n{ltx_note}" if ltx_note and not ltx_path else result
