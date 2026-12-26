"""下一步建议引擎:根据 ProjectInfo 推断用户应该做什么。

用途:``get_next_suggestion`` 工具。新手在不同阶段卡住最常问的
"我下一步该干啥",用一张决策表直接告诉他。

决策顺序(自上而下,命中即停):
  1. 没打开工程 → open_project / create_project
  2. 没源文件 → add_files
  3. 没顶层 → set_property TOP
  4. 没 XDC → 添加约束
  4.5 有 testbench 且没跑过行为仿真 → 先 launch_simulation 验证逻辑
  5. 综合正在跑 → get_run_progress;没综合 → xdc_lint + run_synthesis(无 testbench 时附补仿真提醒)
  6. 综合失败 / 有 ERROR → get_critical_warnings;综合结果已过期 → 重新综合
  7. 综合完成但没实现 → run_implementation
  8. 实现失败(place/route ERROR) → get_critical_warnings;实现结果已过期 → 重新实现
  9. 布线完成但时序不满足或有网络没布通 → 先解决问题
 10. 布线完成但没 bitstream → check_bitstream_readiness + generate_bitstream
 11. bitstream 已生成 → program_device
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from vivado_mcp.analysis import run_status
from vivado_mcp.analysis.project_parser import ProjectInfo

logger = logging.getLogger(__name__)


@dataclass
class Suggestion:
    """单个阶段的建议动作。"""
    stage: str              # 决策表匹配到的阶段 key
    summary: str            # 一句话概括
    reasons: list[str] = field(default_factory=list)   # 为什么判断到这里
    actions: list[str] = field(default_factory=list)   # 具体可执行动作(工具名或 Tcl)


def _has_top(info: ProjectInfo) -> bool:
    return bool(info.top) and info.top.strip() not in ("", "(未设置)")


def _source_count(info: ProjectInfo) -> int:
    return sum(1 for f in info.files if f.category == "source")


def _xdc_count(info: ProjectInfo) -> int:
    return sum(1 for f in info.files if f.category == "xdc")


def _sim_count(info: ProjectInfo) -> int:
    """sim_1 fileset 独有文件数(QUERY_PROJECT_INFO 已剔除继承自 sources_1 的)。"""
    return sum(1 for f in info.files if f.category == "sim")


def _has_sim_products(info: ProjectInfo) -> bool:
    """检查 <project_dir>/<project_name>.sim 下是否已有行为仿真产物。

    Vivado 默认 layout:跑过 launch_simulation 后生成 <proj>.sim/<fileset>/behav/。
    session 即本机 Vivado,目录本机可达,纯 os 检查即可,不依赖 session。
    """
    if not info.project_dir or not info.project_name:
        return False
    sim_root = Path(info.project_dir) / f"{info.project_name}.sim"
    try:
        return any(sim_root.glob("*/behav"))
    except OSError as e:
        # 目录不可读按"无产物"处理,但要留诊断痕迹(错误处理铁律)
        logger.warning("检查仿真产物目录失败(%s),按无产物处理: %s", sim_root, e)
        return False


def suggest_next(info: ProjectInfo) -> Suggestion:
    """根据工程当前状态推导下一步建议。"""
    # 规则 1: 没工程
    if info.error or not info.project_name:
        return Suggestion(
            stage="no_project",
            summary="当前没有打开的 Vivado 工程。",
            reasons=[
                f"query_project_info 返回: {info.error or '工程名为空'}",
            ],
            actions=[
                "已有 .xpr 文件 → run_tcl(\"open_project <path/to/proj.xpr>\")",
                "新建工程 → safe_tcl(\"create_project {0} {1} -part {2}\", "
                "args=[name, dir, part_id])",
            ],
        )

    src_n = _source_count(info)
    xdc_n = _xdc_count(info)

    # 规则 2: 没源文件
    if src_n == 0:
        return Suggestion(
            stage="no_source",
            summary="工程已打开但还没源文件。",
            reasons=[f"工程 '{info.project_name}' 的 sources_1 为空"],
            actions=[
                "新建 .v/.sv 文件(例:top.v),然后:",
                "  run_tcl(\"add_files -fileset sources_1 {path}\")",
                "  run_tcl(\"update_compile_order -fileset sources_1\")",
            ],
        )

    # 规则 3: 没顶层
    if not _has_top(info):
        return Suggestion(
            stage="no_top",
            summary="未设置顶层模块。",
            reasons=[f"共 {src_n} 个源文件但 TOP 属性为空"],
            actions=[
                "run_tcl(\"set_property TOP <模块名> [current_fileset]\")",
                "run_tcl(\"update_compile_order -fileset sources_1\")",
            ],
        )

    # 规则 4: 没 XDC
    if xdc_n == 0:
        return Suggestion(
            stage="no_xdc",
            summary="还没添加 XDC 约束文件。",
            reasons=[f"顶层 '{info.top}' 已设,但当前约束集 {info.constrs_set} 里没有启用的 XDC"],
            actions=[
                "从板卡厂商官方仓库拷贝 .xdc(如 Basys3-Master.xdc / Nexys4DDR-Master.xdc),",
                "或自己新建一个,然后:",
                f"  run_tcl(\"add_files -fileset {info.constrs_set} {{path/to/board.xdc}}\")",
            ],
        )

    synth = info.synth_status or ""
    impl = info.impl_status or ""
    # 激活的 run 不是默认那个时,建议里的调用要带上名字,否则会去跑另一个 run
    synth_run, impl_run = info.synth_run, info.impl_run
    run_synth = "run_synthesis()" if synth_run == "synth_1" else (
        f"run_synthesis(run_name='{synth_run}')")
    default_impl = impl_run == "impl_1"
    run_impl = "run_implementation()" if default_impl else (
        f"run_implementation(run_name='{impl_run}')")
    impl_arg = "" if default_impl else f"impl_run='{impl_run}'"

    sim_n = _sim_count(info)

    if run_status.is_running(synth):
        return Suggestion(
            stage="synth_running",
            summary=f"综合正在进行中: {synth}",
            reasons=[f"{synth_run} 还没有跑完,不要重复启动"],
            actions=[f"get_run_progress('{synth_run}')  # 查看当前阶段和日志"],
        )

    # 规则 4.5: 有 testbench 且没跑过行为仿真 → 先仿真验证逻辑再综合
    # (FPGA 基本纪律:烧完板才发现逻辑错的代价远高于先仿真)
    synth_done = run_status.is_complete(synth)
    if (
        not synth_done
        and not run_status.is_error(synth)
        and sim_n > 0
        and not _has_sim_products(info)
    ):
        return Suggestion(
            stage="ready_to_sim",
            summary="发现 testbench 且尚未跑过行为仿真,建议先仿真验证逻辑再综合。",
            reasons=[
                f"sim_1 fileset 有 {sim_n} 个文件,但 "
                f"{info.project_name}.sim 下无行为仿真产物",
                f"{synth_run} 状态: {synth or '未启动'}",
            ],
            actions=[
                "run_tcl(\"launch_simulation\")  # 行为仿真(XSim)",
                "run_tcl(\"run 1us\")  # 跑一段仿真时间,观察波形/输出",
                "失败诊断用 get_critical_warnings(run_name='sim_1')",
                f"仿真通过后再 {run_synth}",
            ],
        )

    # 规则 5: 没综合
    if not synth_done and not run_status.is_error(synth):
        actions = [
            "xdc_lint()  # 先跑纯 Python 静态 XDC 检查(< 1s),捕捉低级错误",
            f"{run_synth}  # 正式综合(5-15 分钟,取决于设计规模)",
        ]
        if sim_n == 0:
            actions.append(
                "提醒: 未发现 testbench(sim_1 为空),建议先补行为仿真验证逻辑"
                "(add_files -fileset sim_1 tb.v 后 launch_simulation)。"
            )
        return Suggestion(
            stage="ready_to_synth",
            summary="源文件 + 顶层 + XDC 已就绪,可以综合。",
            reasons=[f"{synth_run} 状态: {synth or '未启动'}"],
            actions=actions,
        )

    # 规则 6: 综合失败
    if run_status.is_error(synth):
        return Suggestion(
            stage="synth_failed",
            summary="综合失败,需要先看 ERROR。",
            reasons=[f"{synth_run} 状态: {synth}"],
            actions=[
                f"get_critical_warnings(run_name='{synth_run}')  # 会自动展开 ERROR 详情",
                f"修复 RTL / XDC 问题后重新 {run_synth}",
            ],
        )

    # 综合完成
    if run_status.is_running(impl):
        return Suggestion(
            stage="impl_running",
            summary=f"实现正在进行中: {impl}",
            reasons=[f"{impl_run} 还没有跑完,不要重复启动"],
            actions=[
                f"get_run_progress('{impl_run}')  # 查看当前 Phase 和已用时",
                "等到 route_design Complete 再看 get_timing_report",
            ],
        )

    if info.synth_outdated:
        return Suggestion(
            stage="synth_outdated",
            summary="源文件或约束改动过,综合结果已经过期,需要重新综合。",
            reasons=[f"{synth_run}: {synth},但 Vivado 标记为 Out-of-date"],
            actions=[
                f"{run_synth}  # 会清掉旧结果重新跑",
                "如果确认改动不影响结果: "
                f"run_tcl(\"set_property NEEDS_REFRESH false [get_runs {synth_run}]\")",
            ],
        )

    # 规则 7: 没实现
    if run_status.is_not_started(impl):
        return Suggestion(
            stage="ready_to_impl",
            summary="综合完成,可以开始实现(place + route)。",
            reasons=[f"{synth_run}: {synth}, {impl_run}: {impl or '(无 run)'}"],
            actions=[
                "get_utilization_report()  # 确认资源占用 < 90%(避免布线拥塞)",
                f"{run_impl}  # place_design + route_design(10-30 分钟)",
            ],
        )

    # 规则 8: 实现失败
    if run_status.is_error(impl):
        return Suggestion(
            stage="impl_failed",
            summary="实现失败(place 或 route 阶段)。",
            reasons=[f"{impl_run} 状态: {impl}"],
            actions=[
                f"get_critical_warnings(run_name='{impl_run}')  # 看 ERROR 和严重警告",
                "常见原因: XDC 引脚冲突 / 时序不收敛 / 资源超限",
                f"修复后重新 {run_impl}",
            ],
        )

    if info.impl_outdated and run_status.is_complete(impl):
        return Suggestion(
            stage="impl_outdated",
            summary="源文件、约束或综合结果改动过,实现结果已经过期,需要重新实现。",
            reasons=[f"{impl_run}: {impl},但 Vivado 标记为 Out-of-date"],
            actions=[f"{run_impl}  # 会清掉旧结果重新跑,比特流也要重新生成"],
        )

    # 规则 9: 布线跑完了,但结果不合格
    failed = run_status.failures(impl)
    if run_status.is_routed(impl) and failed:
        return Suggestion(
            stage="impl_not_clean",
            summary=f"布线已跑完,但{'、'.join(failed)},先不要生成比特流。",
            reasons=[f"{impl_run}: {impl}"],
            actions=[
                "get_timing_report()  # 看违例最严重的路径和修改建议",
                "get_timing_report(compare_runs=True)  # 有多个实现 run 时,看哪个结果最好",
                "run_tcl(\"report_route_status -return_string\")  # 看哪些网络没有布通",
                f"改完后重新 {run_synth} / {run_impl}",
            ],
        )

    # 规则 10: route 完成
    if run_status.is_routed(impl):
        if run_status.completed_step(impl) == "write_bitstream":
            # 规则 11: bitstream 已生成
            return Suggestion(
                stage="ready_to_program",
                summary="比特流已生成,可以烧板。",
                reasons=[f"{impl_run}: {impl}"],
                actions=[
                    f"program_device(bitstream_path='{info.project_dir}/"
                    f"{info.project_name}.runs/{impl_run}/{info.top}.bit')",
                ],
            )
        return Suggestion(
            stage="ready_to_bitstream",
            summary="布线完成,可以生成比特流。",
            reasons=[f"{impl_run}: {impl}"],
            actions=[
                "get_timing_report()          # 确认 WNS >= 0",
                f"check_bitstream_readiness({impl_arg})  # 综合判定 READY/WARN/BLOCK",
                f"generate_bitstream({impl_arg})         # 输出 .bit 文件",
            ],
        )

    # 规则 12: 停在布线之前(只跑到某一步,或被取消)
    if run_status.is_complete(impl) or run_status.is_canceled(impl):
        return Suggestion(
            stage="impl_partial",
            summary=f"实现没有跑到布线就停了: {impl}",
            reasons=["布线完成之前不能生成比特流,也看不到最终时序"],
            actions=[
                f"get_run_progress('{impl_run}')  # 确认没有在继续跑",
                f"{run_impl}  # 从头跑完布局布线",
            ],
        )

    # 兜底
    return Suggestion(
        stage="unknown",
        summary="无法推断明确的下一步,建议手动检查状态。",
        reasons=[f"{synth_run}: {synth}", f"{impl_run}: {impl}"],
        actions=[
            "get_project_info()  # 看完整工程信息",
            f"get_run_progress(run_name='{synth_run}')  # 看综合",
            f"get_run_progress(run_name='{impl_run}')  # 看实现",
        ],
    )


def format_suggestion(info: ProjectInfo, suggestion: Suggestion) -> str:
    """人类可读建议。"""
    out: list[str] = [f"=== 下一步建议: {suggestion.summary} ==="]

    if info.project_name:
        out.append(f"  工程: {info.project_name}  |  part: {info.part or '(未知)'}")
    if info.top:
        out.append(f"  顶层: {info.top}")
    if info.synth_status:
        out.append(f"  综合: {info.synth_status}")
    if info.impl_status:
        out.append(f"  实现: {info.impl_status}")

    out.append("")
    out.append(f"[阶段] {suggestion.stage}")
    if suggestion.reasons:
        out.append("[判断依据]")
        for r in suggestion.reasons:
            out.append(f"  - {r}")

    out.append("")
    out.append("[建议动作]")
    for a in suggestion.actions:
        out.append(f"  {a}")

    return "\n".join(out)
