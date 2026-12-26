"""报告工具：get_io_report / get_timing_report。

两个工具都把 Vivado 原始表格文本解析为结构化数据（JSON / 格式化文本），
便于 LLM 精确提取数值。没有专门工具的报告命令（drc / clocks 等）
请直接用 ``run_tcl("report_xxx -return_string")``，无需包装。
"""

import asyncio
import json
import logging
import re

from mcp.server.mcpserver import Context

from vivado_mcp.analysis import run_status
from vivado_mcp.analysis.design_health import (
    DesignHealth,
    format_design_health,
    parse_congestion,
    parse_modules,
    parse_power,
)
from vivado_mcp.analysis.drc_report import CheckReport, parse_check_reports
from vivado_mcp.analysis.io_parser import parse_report_io
from vivado_mcp.analysis.ip_status_parser import format_ip_status_report, parse_ip_status
from vivado_mcp.analysis.project_parser import format_project_info, parse_project_info
from vivado_mcp.analysis.run_compare import (
    comparison_dict,
    format_run_comparison,
    parse_impl_runs,
)
from vivado_mcp.analysis.run_progress_parser import format_run_progress, parse_run_progress
from vivado_mcp.analysis.sim_progress import format_ended, format_sims, sample_sims
from vivado_mcp.analysis.suggestion_engine import format_suggestion, suggest_next
from vivado_mcp.analysis.timing_evidence import (
    CW_BLOCK_COUNT,
    MAX_REPORT_BYTES,
    compare_timing_baseline,
    constraint_gaps,
    format_readiness_evidence,
    latest_timing,
    latest_used_note,
    make_timing_evidence,
    no_report_note,
    old_design_note,
    other_open_run,
    other_run_note,
    physical_design_stage,
    read_bounded_text,
    report_context,
    stale_note,
    timing_error,
)
from vivado_mcp.analysis.timing_parser import (
    derive_stage_warning,
    format_timing_report,
    parse_design_stage,
    parse_timing_summary,
    parse_violating_paths,
)
from vivado_mcp.analysis.util_parser import format_utilization_report, parse_utilization
from vivado_mcp.analysis.warning_parser import parse_diag_counts
from vivado_mcp.server import _no_session, _require_session, mcp
from vivado_mcp.tcl_scripts import (
    CHECK_PRE_BITSTREAM,
    COUNT_WARNINGS,
    POLL_RUN_STATUS,
    QUERY_DESIGN_STAGE,
    QUERY_IMPL_RUNS,
    QUERY_OPEN_RUN,
    QUERY_PROJECT_INFO,
    QUERY_RUN_PROGRESS,
    REPORT_VIOLATING_PATHS,
    query_check_reports,
    query_run_stale,
)
from vivado_mcp.vivado import sim_process
from vivado_mcp.vivado.tcl_utils import validate_identifier

logger = logging.getLogger(__name__)


@mcp.tool()
async def get_io_report(
    session_id: str = "default",
    ctx: Context = None,
) -> str:
    """获取结构化 IO 引脚报告（JSON）。

    执行 report_io 并解析为结构化数据，包含：
    - 每个端口的引脚、站点、方向、IO 标准、Bank
    - GT / GPIO 类型自动判定
    - 汇总统计（总数、GT 数、GPIO 数、未分配数）

    Args:
        session_id: 目标会话 ID。
    """
    session = _require_session(ctx, session_id)
    if not session:
        return _no_session(ctx, session_id)

    # 直接获取完整输出（不经 _safe_execute，避免 .summary 截断）
    try:
        result = await session.execute(
            "report_io -return_string", timeout=60.0
        )
        # B2 修复：命令失败时不要把错误文本送进 parser（否则解析出 0 个端口等假结果）
        if result.is_error:
            return (
                f"[ERROR] 获取 IO 报告失败（rc={result.return_code}）：\n"
                f"{result.output}\n\n"
                "提示: report_io 需要打开综合或实现后的设计。"
                "请先运行 run_synthesis 或 run_implementation。"
            )
        io_report = parse_report_io(result.output)
        if not io_report.ports:
            return (
                "[DEGRADED] 没有从 IO 报告里读出任何端口,不能当成端口都没有问题。"
                "可能是当前设计没有端口,也可能是这个 Vivado 版本的报告格式不同。"
                '请用 run_tcl("report_io -return_string") 查看原始报告。'
            )
        return json.dumps(io_report.to_dict(), ensure_ascii=False, indent=2)
    except Exception as e:
        return f"[ERROR] 获取 IO 报告失败: {e}"


@mcp.tool()
async def get_timing_report(
    session_id: str = "default",
    ctx: Context = None,
    output_format: str = "text",
    report_file: str = "",
    baseline_file: str = "",
    compare_runs: bool = False,
) -> str:
    """获取结构化时序报告,或对比工程里的多个实现 run。

    执行 report_timing_summary 并解析为结构化摘要 + 关键路径详情。
    默认返回中文摘要；JSON 模式返回可保存的版本化证据。report_file 可离线
    读取 UTF-8 Vivado 原始报告，无需会话。基线比较只给上下文匹配的观察差值，
    不证明约束等价或完整签核；本工具不写文件。

    跑了多个策略、想知道哪个 run 最好时用 compare_runs=True:列出全部实现 run 的
    WNS/TNS/WHS/TPWS、未布通网络数和耗时并排名,不打开设计,也不启动 run。

    Args:
        session_id: 目标会话 ID。
        output_format: text（默认）或 json；json 模式错误也返回 JSON。
        report_file: 可选原始时序报告路径，最多 16 MiB；不是 JSON 快照。
        baseline_file: 可选之前保存的完整 JSON 返回值路径，最多 4 MiB。
        compare_runs: True 时对比全部实现 run，不能和 report_file、baseline_file 同用。
    """
    def error(message: str) -> str:
        if output_format == "json":
            return json.dumps(
                timing_error(message, session_id, report_file), ensure_ascii=False, indent=2,
            )
        return message

    if output_format not in ("text", "json"):
        return "[ERROR] output_format 必须为 text 或 json"
    if compare_runs:
        if report_file or baseline_file:
            return _run_comparison_error(
                "compare_runs 不能和 report_file、baseline_file 同时使用", output_format,
            )
        return await _compare_impl_runs(ctx, session_id, output_format)
    if report_file:
        try:
            raw = read_bounded_text(report_file, MAX_REPORT_BYTES)
            return _format_timing_result(
                raw, parse_timing_summary(raw), output_format, "", report_file, baseline_file,
            )
        except (OSError, ValueError, UnicodeError) as exc:
            return error(f"[ERROR] 读取时序报告失败: {exc}")
    session = _require_session(ctx, session_id)
    if not session:
        return error(_no_session(ctx, session_id))

    # 第一步:查询当前设计阶段,后面附加到 TimingReport 让用户知道数据来源
    # Bug 2 修复:区分 post-synth 估算 vs post-route 最终,避免误判
    stage, synth_status, impl_status = "unknown", "", ""
    live_stage_output = ""
    try:
        stage_result = await session.execute(QUERY_DESIGN_STAGE, timeout=15.0)
        if not stage_result.is_error:
            stage, synth_status, impl_status = parse_design_stage(stage_result.output)
            live_stage_output = stage_result.output
    except Exception as e:
        # 阶段查询失败不致命,继续跑时序报告,source_stage 保持 "unknown"
        # 但把具体原因打出来,避免报告里 stage=unknown 让人困惑
        logger.warning("查询 design stage 失败,stage 降级为 unknown: %s", e)

    # 第二步:跑时序报告
    try:
        result = await session.execute(
            "report_timing_summary -return_string", timeout=120.0
        )
        if result.is_error:
            return error(
                f"[ERROR] 获取时序报告失败（rc={result.return_code}）：\n"
                f"{result.output}\n\n"
                "提示: report_timing_summary 需要打开综合或实现后的设计。"
                "请先运行 run_synthesis 或 run_implementation。"
            )
        timing_report = parse_timing_summary(result.output)

        # 注入阶段信息
        stage, _ = report_context(result.output)
        if stage == "unknown":
            stage, _ = physical_design_stage(live_stage_output)
        # 状态属于哪个 run 以脚本报告的为准,激活的不一定是 synth_1 / impl_1
        runs = re.search(r"^VMCP_STAGE_RUNS:(\S+)\|(\S+)", live_stage_output, re.M)
        source_detail, stage_warning = derive_stage_warning(
            stage, synth_status, impl_status, *(runs.groups() if runs else ()),
        )
        timing_report.source_stage = stage
        timing_report.source_detail = source_detail
        timing_report.stage_warning = stage_warning

        # 时序违例 → 二次查询违例路径详情 + 模式嗅探 + 修复建议
        # 健康工程跳过不跑,省 10-30s。异常降级:不阻断主报告。
        # parse_status 非 ok(NA/格式不识别)时摘要不可信,跳过这次昂贵查询
        if timing_report.summary.parse_status == "ok" and not timing_report.summary.timing_met:
            try:
                paths_result = await session.execute(
                    REPORT_VIOLATING_PATHS, timeout=60.0
                )
                if paths_result.is_error:
                    err = (
                        f"rc={paths_result.return_code}: "
                        f"{paths_result.output[:200]}"
                    )
                    timing_report.violating_paths_error = err
                    logger.warning("违例路径查询返回错误: %s", err)
                else:
                    timing_report.violating_paths = parse_violating_paths(
                        paths_result.output
                    )
                    path_errors = re.findall(r"^VMCP_PATH_ERROR:(.+)$", paths_result.output, re.M)
                    if path_errors:
                        timing_report.violating_paths_error = "; ".join(path_errors)
                        logger.warning("违例路径查询部分失败: %s", path_errors)
            except Exception as e:
                err_msg = f"{type(e).__name__}: {e}"
                timing_report.violating_paths_error = err_msg
                logger.warning("违例路径查询异常: %s", err_msg)

        return _format_timing_result(
            result.output, timing_report, output_format, session_id, "", baseline_file,
            live_stage_output,
        )
    except Exception as e:
        logger.warning("获取时序报告失败: %s", e)
        return error(f"[ERROR] 获取时序报告失败: {e}")


def _run_comparison_error(message: str, output_format: str) -> str:
    if output_format == "json":
        return json.dumps(
            {"schema_version": 1, "kind": "vivado_run_comparison", "error": message},
            ensure_ascii=False, indent=2,
        )
    return message if message.startswith("[ERROR]") else f"[ERROR] {message}"


async def _compare_impl_runs(ctx, session_id: str, output_format: str) -> str:
    session = _require_session(ctx, session_id)
    if not session:
        return _run_comparison_error(_no_session(ctx, session_id), output_format)
    try:
        result = await session.execute(QUERY_IMPL_RUNS, timeout=30.0)
        if result.is_error:
            raise RuntimeError(f"rc={result.return_code}: {result.output[:500]}")
        runs = parse_impl_runs(result.output)
    except Exception as e:
        logger.warning("对比实现 run 失败: %s", e)
        return _run_comparison_error(f"对比实现 run 失败: {e}", output_format)
    if output_format == "json":
        return json.dumps(comparison_dict(runs, session_id), ensure_ascii=False, indent=2)
    return format_run_comparison(runs, session_id)


def _format_timing_result(
    raw, report, output_format, session_id, report_file, baseline_file, live_stage_output="",
):
    evidence = make_timing_evidence(
        raw, report, session_id=session_id, report_file=report_file,
        live_stage_output=live_stage_output,
    )
    report.source_stage = evidence["stage"]
    if stale := stale_note(live_stage_output):
        evidence["diagnostics"].append(stale)
    old = old_design_note(live_stage_output, raw)
    no_report = "" if old else no_report_note(live_stage_output)
    if output_format == "json":
        evidence["diagnostics"].extend(note for note in (old, no_report) if note)
    if baseline_file:
        evidence["comparison"] = compare_timing_baseline(evidence, baseline_file)
    if output_format == "json":
        return json.dumps(evidence, ensure_ascii=False, indent=2, allow_nan=False)
    output = format_timing_report(report)
    # 新证据解析保留部分 NA / pulse-width 数据；旧摘要不能抢先宣布 PASS。
    status = evidence["verdict"]["status"]
    if status != "met_observed_checks":
        label = {
            "violated": "FAIL (已观察到时序违例)",
            "incomplete": "未知 [DEGRADED] (时序证据不完整)",
            "unavailable": "无时序数据或未知 [DEGRADED] (时序证据不可用)",
        }[status]
        output = f"=== 时序分析摘要 === 状态: {label}\n" + output.split("\n", 1)[1]
    if evidence["diagnostics"]:
        output += "\n[DEGRADED] " + "；".join(evidence["diagnostics"])
    gaps = constraint_gaps(raw)
    if gaps:
        output += "\n[WARN] 约束不完整: " + "；".join(gaps)
    output += f"\n证据判定: {evidence['verdict']['status']}；不代表完整签核。"
    if report.source_stage == "unknown":
        output += "\n[DEGRADED] 报告头未提供可确认的设计阶段；run 完成状态不能替代当前设计阶段。"
    if evidence["comparison"]:
        comparison = evidence["comparison"]
        output += f"\n基线比较: {comparison['status']}；" + "；".join(comparison["reasons"])
        if comparison["deltas"]:
            output += "\n" + json.dumps(comparison["deltas"], ensure_ascii=False)
    if no_report:
        output += f"\n说明: {no_report}"
    return f"[!] {old}\n{output}" if old else output


@mcp.tool()
async def check_bitstream_readiness(
    impl_run: str = "impl_1",
    session_id: str = "default",
    ctx: Context = None,
) -> str:
    """检查比特流生成前的实现状态、时序摘要和严重警告。

    这个工具是"发车前的最后一瞥":在你打算 generate_bitstream 或 program_device
    之前,一次性给出 READY/WARN/BLOCK 的综合结论,避免烧板后才发现问题。

    检查维度:
    - impl_1 run 是否已到达 route_design Complete(没布线 = 无法生成比特流)
    - route 后的 CRITICAL WARNING 数量(> 0 通常意味着潜在功能风险)
    - 时序是否收敛(setup / hold / 脉宽)
    - 布线后自动生成的 DRC 和 methodology 报告:Error 为 BLOCK,Critical Warning 为 WARN
      (NSTD-1、UCIO-1 在生成比特流时会报错,也是 BLOCK);
      没有报告时写明"未检查"和补查的命令,不影响结论
    - 结果是否已过期(运行之后改过源文件或约束),时序是不是来自所问的 run

    返回结论:
    - READY:本次有限检查通过；不证明完整签核或硬件功能
    - BLOCK:存在阻塞性问题(route 未完成 / 时序违例 / 大量严重警告)
    - WARN:可以生成但有风险(少量严重警告、结果过期或估算时序偏低)
    有问题时按原因列出下一步该运行哪个工具。

    Args:
        impl_run: 实现 run 名称,默认 "impl_1"。
        session_id: 目标会话 ID。
    """
    try:
        impl_run = validate_identifier(impl_run, "impl_run")
    except ValueError as e:
        return f"[ERROR] {e}"

    session = _require_session(ctx, session_id)
    if not session:
        return _no_session(ctx, session_id)

    try:
        pre_result = await session.execute(
            CHECK_PRE_BITSTREAM.format(impl_run=impl_run) + query_run_stale(impl_run)
            + query_check_reports(impl_run) + QUERY_DESIGN_STAGE,
            timeout=30.0,
        )
        if pre_result.is_error:
            return (
                f"[ERROR] [DEGRADED] 查询实现状态失败 rc={pre_result.return_code}: "
                f"{pre_result.output[:500]}"
            )
    except Exception as exc:
        logger.warning("查询实现状态失败: %s", exc)
        return f"[ERROR] [DEGRADED] 查询实现状态失败: {exc}"

    timing_output, timing_error_message = None, ""
    try:
        result = await session.execute("report_timing_summary -return_string", timeout=60.0)
        if result.is_error:
            timing_error_message = (
                f"report_timing_summary rc={result.return_code}: {result.output[:200]}"
            )
        else:
            timing_output = result.output
    except Exception as exc:
        timing_error_message = f"{type(exc).__name__}: {exc}"
    output, diagnostics = format_readiness_evidence(
        pre_result.output, timing_output, timing_error_message, impl_run,
    )
    for message in diagnostics:
        logger.warning("%s", message)
    return output


@mcp.tool()
async def get_utilization_report(
    detail: bool = False,
    health: bool = False,
    session_id: str = "default",
    ctx: Context = None,
) -> str:
    """获取资源占用摘要(LUT/FF/BRAM/DSP/IO);health=True 时一次查完资源、功耗、温度和拥塞。

    执行 ``report_utilization -return_string`` 并从多个表格里抽取核心资源行,
    高亮超过 90% 占用的 [CRITICAL] 项和 70-90% 的 [WARN] 项。

    典型用途:
    - 综合后检查"LUT 够不够 / BRAM 够不够"
    - 时序收敛困难时先看资源是否超限(> 90% 会导致拥塞)
    - detail=True 进一步看 BRAM 由 RAMB36 还是 RAMB18 组成(优化位宽/级联时用)
    - 用户问"设计还健康吗""功耗多少""会不会太热""拥塞严不严重"时用 health=True:
      先给结论,再列功耗、结温、拥塞等级和位置、最占资源的模块、资源占用

    Args:
        detail: True 时末尾附加 Block RAM 明细段(RAMB36/FIFO* / RAMB36E1 only /
            RAMB18 的 used/available)。默认 False,输出与原有格式一致。
        health: True 时另外运行 report_power、report_design_analysis -congestion 和
            层次资源报告,大设计可能要几分钟。没有读出来的项目会写明。默认 False。
        session_id: 目标会话 ID。
    """
    session = _require_session(ctx, session_id)
    if not session:
        return _no_session(ctx, session_id)
    if health:
        return await _design_health(session, detail)

    try:
        result = await session.execute(
            "report_utilization -return_string", timeout=60.0
        )
        if result.is_error:
            return (
                f"[ERROR] 获取资源占用失败（rc={result.return_code}）：\n"
                f"{result.output}\n\n"
                "提示: report_utilization 需要打开综合或实现后的设计。"
            )
        report = parse_utilization(result.output)
        old = ""
        try:
            opened = await session.execute(QUERY_OPEN_RUN, timeout=15.0)
            old = old_design_note(opened.output, util_raw=result.output)
        except Exception as e:  # 只影响提示,资源数字照常返回
            logger.warning("查询打开的是哪个 run 失败: %s", e)
        return (f"[!] {old}\n" if old else "") + format_utilization_report(report, detail=detail)
    except Exception as e:
        return f"[ERROR] 获取资源占用失败: {e}"


async def _design_health(session, detail: bool) -> str:
    """依次运行几份报告。一项失败只影响这一项,原因写进结果。"""
    h = DesignHealth()

    async def run(key: str, command: str, timeout: float) -> str:
        """返回命令输出;失败时记下原因并返回空字符串。"""
        try:
            result = await session.execute(command, timeout=timeout)
        except Exception as e:
            h.errors[key] = str(e) or type(e).__name__
        else:
            if not result.is_error:
                if result.output.strip():
                    return result.output
                h.errors[key] = "Vivado 返回了空的报告"
            else:
                h.errors[key] = f"rc={result.return_code}: {result.output.strip()[:300]}"
        logger.warning("设计健康检查 %s 失败: %s", key, h.errors[key])
        return ""

    util = await run("util", "report_utilization -return_string", 60.0)
    # 没有打开工程或设计时每份报告都是同一个错误,不必再试
    if re.search("no open (design|project)", h.errors.get("util", ""), re.I):
        return (
            f"[ERROR] 没有打开的设计，资源、功耗和拥塞都查不到。\n{h.errors['util']}\n\n"
            "提示: 请先打开综合或实现后的设计，例如 run_tcl('open_run impl_1')。"
        )
    stage_output = await run("stage", QUERY_DESIGN_STAGE, 30.0)
    if util:
        h.util = parse_utilization(util)
        h.stage, _ = report_context(util)
    if h.stage == "unknown":
        h.stage, _ = physical_design_stage(stage_output)
    h.open_run = other_open_run(stage_output, "")
    h.stale = old_design_note(stage_output, util_raw=util) or stale_note(stage_output)

    if power := await run("power", "report_power -return_string", 180.0):
        h.power = parse_power(power)
    # 没有布局时这份报告是空的
    if h.stage != "post-synth" and (congestion := await run(
            "congestion", "report_design_analysis -congestion -return_string", 120.0)):
        h.congestion = parse_congestion(congestion)
    if modules := await run(
            "modules", "report_utilization -hierarchical -hierarchical_depth 5 -return_string",
            60.0):
        h.modules = parse_modules(modules)
    return format_design_health(h, detail=detail)


@mcp.tool()
async def get_project_info(
    session_id: str = "default",
    ctx: Context = None,
) -> str:
    """获取当前 Vivado 工程的综合信息(工程名 / part / 顶层 / 文件列表 / IP / run 状态)。

    一次查询完成"摸底":AI 接手陌生工程时的起点。包含:
    - 工程名称、目录、Part 型号、顶层模块
    - 所有源文件(按类型分组)
    - XDC 约束文件列表
    - IP 实例列表(含 VLNV)
    - 当前激活的综合和实现 run 的状态

    Args:
        session_id: 目标会话 ID。
    """
    session = _require_session(ctx, session_id)
    if not session:
        return _no_session(ctx, session_id)

    try:
        result = await session.execute(QUERY_PROJECT_INFO, timeout=30.0)
        if result.is_error:
            return (
                f"[ERROR] 获取工程信息失败（rc={result.return_code}）：\n"
                f"{result.output}"
            )
        info = parse_project_info(result.output)
        return format_project_info(info)
    except Exception as e:
        return f"[ERROR] 获取工程信息失败: {e}"


async def _check_sims(stop_sim: str) -> str:
    """检查正在运行的仿真,或结束其中一个。直接看系统进程,不经过 Vivado。"""
    if not sim_process.SUPPORTED:
        return "[ERROR] 检查正在运行的仿真只支持 Windows 和 Linux。"
    try:
        if not stop_sim:
            return format_sims(await sample_sims())
        ended = await asyncio.to_thread(sim_process.end_sim, stop_sim)
    except OSError as e:
        action = "结束仿真" if stop_sim else "读取正在运行的仿真"
        return f"[ERROR] {action}失败: {e}"
    if ended is None:
        return (
            f"[ERROR] 没有编号为 {stop_sim} 的仿真,没有结束任何程序。它可能已经自己结束了。"
            '请用 get_run_progress(run_name="sim_1") 重新查看。'
        )
    return format_ended(ended)


@mcp.tool()
async def get_run_progress(
    run_name: str = "impl_1",
    tail_lines: int = 30,
    stop_sim: str = "",
    session_id: str = "default",
    ctx: Context = None,
) -> str:
    """查看 run 的运行进度(适合长任务等待时看"走到哪一步"),或检查仿真有没有卡住。

    综合或实现常跑 10-30 分钟,这个工具让你不用开 GUI 就能看到:
    - 当前状态(running / complete / error)与 PROGRESS 百分比
    - runme.log 里最近若干条 Phase 行(Phase 1 → Phase 2.1 → Phase 3 ...)
    - 日志尾部 N 行(含最新 WARNING / CRITICAL WARNING 原文)
    - 日志最后更新时间(判断 Vivado 是否还在活跃)

    仿真一直不结束时传 ``run_name="sim_1"``:列出当前用户正在运行的 XSim 仿真,说明每个是在前进、
    很可能卡住,还是已经停下。这时 Vivado 正忙也能用,不需要会话。

    Args:
        run_name: run 名称(如 "synth_1" / "impl_1"),默认 "impl_1"。以 "sim_" 开头时检查仿真。
        tail_lines: 日志尾部要读多少行,默认 30。检查仿真时不用。
        stop_sim: 要强制结束的仿真编号,来自检查仿真的结果。只结束这一个,不能撤销。
            必须先把检查结果告诉用户,得到同意后才能传。
        session_id: 目标会话 ID。
    """
    try:
        run_name = validate_identifier(run_name, "run_name")
    except ValueError as e:
        return f"[ERROR] {e}"

    if tail_lines < 0 or tail_lines > 500:
        return "[ERROR] tail_lines 必须在 0~500 之间"

    if stop_sim or run_name.startswith("sim_"):
        return await _check_sims(stop_sim.strip())

    session = _require_session(ctx, session_id)
    if not session:
        return _no_session(ctx, session_id)

    try:
        result = await session.execute(
            QUERY_RUN_PROGRESS.format(run_name=run_name, tail_n=tail_lines),
            timeout=30.0,
        )
        if result.is_error:
            return (
                f"[ERROR] 查询 run 进度失败（rc={result.return_code}）：\n"
                f"{result.output}"
            )
        rp = parse_run_progress(result.output, run_name=run_name)
        return format_run_progress(rp)
    except Exception as e:
        return f"[ERROR] 查询 run 进度失败: {e}"


@mcp.tool()
async def get_next_suggestion(
    session_id: str = "default",
    ctx: Context = None,
) -> str:
    """根据当前工程状态推断下一步应该做什么。

    适合新手、刚打开老工程、或者不知道从哪下手的场景。规则:
    - 没工程 → 建议 open_project / create_project
    - 有工程没源文件 → 建议 add_files
    - 没顶层 → 建议 set_property TOP
    - 没 XDC → 建议添加约束
    - 有 testbench 且没跑过行为仿真 → 先 launch_simulation
    - 可综合 → xdc_lint + run_synthesis
    - 综合完成 → run_implementation
    - 布线完成 → check_bitstream_readiness + generate_bitstream
    - 比特流就绪 → program_device
    - 任何阶段失败 → 引导到 get_critical_warnings

    Args:
        session_id: 目标会话 ID。
    """
    session = _require_session(ctx, session_id)
    if not session:
        return _no_session(ctx, session_id)

    try:
        result = await session.execute(QUERY_PROJECT_INFO, timeout=30.0)
        if result.is_error:
            return (
                f"[ERROR] 获取工程信息失败（rc={result.return_code}）：\n"
                f"{result.output}"
            )
        info = parse_project_info(result.output)
        sug = suggest_next(info)
        return format_suggestion(info, sug)
    except Exception as e:
        return f"[ERROR] 生成下一步建议失败: {e}"


@mcp.tool()
async def get_ip_status(
    session_id: str = "default",
    ctx: Context = None,
) -> str:
    """检查工程中所有 IP 的版本状态(哪个需要升级、哪个已锁定)。

    老工程打开后 Vivado 常提示"N 个 IP 需要升级"。这个工具一次性列出:
    - 需要升级的 IP(Vivado 更新了更好的版本)
    - 已锁定的 IP(常见原因是 IP 版本旧或工程换了器件)
    - 已最新的 IP

    附带升级建议(单个升级 / 全部升级 / 升级后验证)。

    Args:
        session_id: 目标会话 ID。
    """
    session = _require_session(ctx, session_id)
    if not session:
        return _no_session(ctx, session_id)

    try:
        result = await session.execute(
            "report_ip_status -return_string", timeout=60.0
        )
        if result.is_error:
            return (
                f"[ERROR] 获取 IP 状态失败（rc={result.return_code}）：\n"
                f"{result.output}\n\n"
                "提示: report_ip_status 需要工程已打开且含 IP 实例。"
            )
        rep = parse_ip_status(result.output)
        return format_ip_status_report(rep)
    except Exception as e:
        return f"[ERROR] 获取 IP 状态失败: {e}"


@mcp.tool()
async def get_pre_commit_summary(
    impl_run: str = "impl_1",
    session_id: str = "default",
    ctx: Context = None,
) -> str:
    """生成一段可以贴进 git commit body 的工程摘要(时序/资源/严重警告)。

    典型用途:做完 RTL 改动、跑完 impl 之后,想把关键数字写进 commit body,
    避免 "改了 UART 模块" 这种无信息量的 commit。本工具一次性采样:
    - 工程 + part + 顶层
    - 时序摘要(WNS / WHS / 失败端点数)
    - 资源占用(LUT / FF / BRAM / DSP / IOB 百分比)
    - 严重警告 / ERROR 计数(若有 impl_run)
    - 布线后 DRC / methodology 报告里各级别的数量,没有报告时写"未检查"
    - 综合生成 READY/WARN/BLOCK 标签,严重警告的门槛和 check_bitstream_readiness 相同;
      时序不是布线后的结果时为 WARN

    输出为 markdown 片段,直接粘贴到 commit 描述。

    Args:
        impl_run: 用来查 runme.log 计数的 run(默认 impl_1)。
        session_id: 目标会话 ID。
    """
    try:
        impl_run = validate_identifier(impl_run, "impl_run")
    except ValueError as e:
        return f"[ERROR] {e}"

    session = _require_session(ctx, session_id)
    if not session:
        return _no_session(ctx, session_id)

    # 采样失败列表:任何一项失败都降级 verdict,commit 摘要不能撒谎
    # 空列表 = 全部采样成功,有元素 = 至少一项降级
    sample_failures: list[str] = []

    # 1. 工程信息
    info = None
    try:
        proj = await session.execute(QUERY_PROJECT_INFO, timeout=30.0)
        if not proj.is_error:
            info = parse_project_info(proj.output)
        else:
            sample_failures.append(f"工程信息 rc={proj.return_code}")
    except Exception as e:
        sample_failures.append(f"工程信息: {type(e).__name__}")
        logger.warning("pre_commit 查工程信息失败: %s", e)

    # 工程信息里是当前激活的 run,查的是别的 run 时单独取它的状态
    impl_status = info.impl_status if info else ""
    if impl_run != (info.impl_run if info else "impl_1"):
        impl_status = ""
        try:
            pr = await session.execute(POLL_RUN_STATUS.format(run_name=impl_run), timeout=15.0)
            line = next(
                (ln for ln in pr.output.splitlines() if ln.startswith("VMCP_POLL|")), ""
            )
            if pr.is_error or not line:
                sample_failures.append(f"{impl_run} 状态 rc={pr.return_code}")
            else:
                impl_status = line.split("|")[1]
        except Exception as e:
            sample_failures.append(f"{impl_run} 状态: {type(e).__name__}")
            logger.warning("pre_commit 查 %s 状态失败: %s", impl_run, e)

    # 2. 时序
    timing = None
    timing_raw = ""
    stage = "unknown"
    gaps: list[str] = []
    try:
        tr = await session.execute(
            "report_timing_summary -return_string", timeout=60.0
        )
        if not tr.is_error:
            timing_raw = tr.output
            timing = parse_timing_summary(tr.output)
            gaps = constraint_gaps(tr.output)
            stage, _ = report_context(tr.output)
            if timing.summary.parse_status != "ok":
                # NA / 格式不识别:全零占位摘要不能进 commit 摘要(会撒谎),
                # 计入采样失败 → verdict 降级 DEGRADED
                reason = {
                    "no_timing_data": "NA,设计无时序约束",
                    "partial": "setup 或 hold 没有可分析的端点",
                }.get(timing.summary.parse_status, "格式不识别")
                sample_failures.append(f"时序解析降级({reason})")
                logger.warning("pre_commit 时序摘要解析降级: %s", reason)
                timing = None
        else:
            sample_failures.append(f"时序 rc={tr.return_code}")
    except Exception as e:
        sample_failures.append(f"时序: {type(e).__name__}")
        logger.warning("pre_commit 查时序失败: %s", e)

    # 2019.1 的报告头没有 Design State,改从布线状态判断当前打开的是哪个阶段
    if timing is not None and stage == "unknown":
        try:
            sr = await session.execute(QUERY_DESIGN_STAGE, timeout=30.0)
            if not sr.is_error:
                stage, _ = physical_design_stage(sr.output)
        except Exception as e:
            logger.warning("pre_commit 查设计阶段失败: %s", e)

    # 3. 资源
    util = None
    ur_raw = ""
    try:
        ur = await session.execute(
            "report_utilization -return_string", timeout=60.0
        )
        if not ur.is_error:
            ur_raw = ur.output
            util = parse_utilization(ur.output)
            if util.parse_error:
                # 格式不识别或缺行:不能静默跳过(会假 READY),
                # 比照时序分支计入采样失败 → verdict 降级 DEGRADED
                reason = "部分资源行读不出" if util.resources else "格式不识别"
                sample_failures.append(f"资源解析降级({reason})")
                logger.warning("pre_commit 资源报告解析降级: %s", util.parse_error)
        else:
            sample_failures.append(f"资源 rc={ur.return_code}")
    except Exception as e:
        sample_failures.append(f"资源: {type(e).__name__}")
        logger.warning("pre_commit 查资源失败: %s", e)

    # 4. CW 计数
    errs, cws, warns = -1, -1, -1
    stale = other = old = latest = no_report = ""
    checks: list[CheckReport] = []
    try:
        cr = await session.execute(
            QUERY_OPEN_RUN + query_run_stale(impl_run)
            + COUNT_WARNINGS.format(run_name=impl_run) + query_check_reports(impl_run),
            timeout=15.0,
        )
        if not cr.is_error and run_status.is_routed(impl_status):
            checks = parse_check_reports(cr.output)
        stale = stale_note(cr.output)
        other = other_open_run(cr.output, impl_run)
        old = old_design_note(cr.output, timing_raw, ur_raw)
        latest = latest_timing(cr.output) if old and not other else ""
        no_report = "" if old else no_report_note(cr.output, impl_run)
        if not cr.is_error:
            errs, cws, warns = parse_diag_counts(cr.output)
            if errs < 0 or cws < 0:
                sample_failures.append("ERROR/严重警告计数无法读取")
        else:
            sample_failures.append(f"严重警告计数 rc={cr.return_code}")
    except Exception as e:
        sample_failures.append(f"严重警告计数: {type(e).__name__}")
        logger.warning("pre_commit 查 CW 计数失败: %s", e)

    # 门禁判定
    verdict = "READY"
    problems: list[str] = []
    # 打开的是旧设计时用最新报告里的数字;读不到就仍用旧的,看到违例不能放过
    if latest:
        timing, stage = parse_timing_summary(latest), "post-route"
    # 打开的是另一个 run 时,它的违例不能算到 impl_run 头上
    foreign = bool(other) and run_status.is_routed(impl_status)
    violated = timing is not None and timing.summary.timing_met is False and not foreign
    if violated:
        problems.append("时序违例")
    if stale:
        problems.append(stale)
    if foreign:
        problems.append(other_run_note(other, impl_run))
    if old:
        problems.append(latest_used_note(impl_run) if latest else old)
    if errs > 0:
        problems.append(f"{errs} 条 ERROR")
    if cws > 0:
        problems.append(f"{cws} 条严重警告")
    if timing is not None and stage != "post-route":
        # 布线前的时序是估算值,不能当成最终结果写进提交说明
        problems.append(
            f"时序来自 {stage} 阶段,不是布线后的结果"
            if stage != "unknown" else "无法确认时序是不是布线后的结果"
        )
    problems.extend(gaps)
    # 时序结论以报告为准,这里只补报告里看不到的布线问题
    unrouted = [why for why in run_status.failures(impl_status) if "时序" not in why]
    problems.extend(f"{impl_run} {why}" for why in unrouted)
    problems.extend(note for c in checks if (note := c.old_note or c.headline))

    if problems:
        blocked = (
            violated or bool(unrouted) or errs > 0 or cws >= CW_BLOCK_COUNT
            or any(c.blocking for c in checks)
        )
        verdict = "BLOCK" if blocked else "WARN"

    # 关键:采样失败不能默认 READY —— 降级为 DEGRADED,避免误导 commit 摘要
    # 例如工程没打开,之前会输出"[READY]"但其实全是空洞,现在会明确告警。
    if sample_failures and verdict == "READY":
        verdict = "DEGRADED"

    # 格式化为 markdown
    out: list[str] = [f"## 工程摘要 [{verdict}]"]
    if info:
        out.append(f"- 工程: `{info.project_name}` / part `{info.part}` / top `{info.top}`")
        out.append(
            f"- 综合: {info.synth_status or '(未运行)'}"
            f" | 实现: {impl_status or '(未运行)'}"
        )
    if timing:
        s = timing.summary
        met = "✅" if s.timing_met else "❌"
        source = other or (f"{impl_run} 最新的报告" if latest else "旧设计" if old else "")
        out.append(
            f"- 时序({stage}{f', 来自 {source}' if source else ''}) {met}: "
            f"WNS `{s.wns:+.3f} ns`, WHS `{s.whs:+.3f} ns`, "
            f"失败端点 `{s.failing_endpoints}/{s.total_endpoints}`"
            + (f", hold 失败端点 `{s.hold_failing_endpoints}/{s.hold_total_endpoints}`"
               if s.hold_failing_endpoints else "")
        )
    if no_report:
        out.append(f"- 说明: {no_report}")
    if util and util.resources:
        # 挑最关心的几种;同一资源在 7 系列 / UltraScale / Versal 上名称不同
        core = {r.name: r for r in util.resources}
        nice = []
        for names in (("Slice LUTs", "CLB LUTs"),
                      ("Slice Registers", "CLB Registers", "Registers"),
                      ("Block RAM Tile",), ("URAM",), ("DSPs", "DSP Slices"), ("Bonded IOB",)):
            row = next((core[name] for name in names if name in core), None)
            if row:
                nice.append(f"`{row.name}` {row.used}/{row.available} ({row.percent:.1f}%)")
        if nice:
            out.append("- 资源: " + "; ".join(nice))
    if errs >= 0 or cws >= 0:
        out.append(f"- 诊断: ERROR `{errs}`, CRITICAL WARNING `{cws}`, WARNING `{warns}`")
    out.extend(f"- {c.kind}: {c.summary}" for c in checks)
    if problems:
        out.append(f"- ⚠️ 阻塞/风险: {' / '.join(problems)}")
    if sample_failures:
        out.append(
            f"- ⚠️ 采样不完整({len(sample_failures)} 项失败): "
            + ", ".join(sample_failures)
            + " —— 摘要可能不准,勿直接贴进 commit"
        )

    out.append("")
    out.append("_Generated by vivado-mcp get_pre_commit_summary._")
    return "\n".join(out)
