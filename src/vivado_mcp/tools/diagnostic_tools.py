"""诊断工具：get_critical_warnings / verify_io_placement。

自动从 Vivado 日志中提取 CRITICAL WARNING，
对比 XDC 约束与实际 IO 布局，帮助快速定位引脚映射等问题。
"""

import asyncio
import logging
import re

from mcp.server.mcpserver import Context

from vivado_mcp.analysis import run_status
from vivado_mcp.analysis.io_parser import parse_report_io
from vivado_mcp.analysis.io_verifier import format_io_verification, verify_io_placement
from vivado_mcp.analysis.sim_log_parser import format_sim_result, read_sim_log
from vivado_mcp.analysis.testbench_check import (
    check_mixed_files,
    check_testbench,
    conclusion_note,
    format_testbench_report,
)
from vivado_mcp.analysis.verilog_compile_check import compile_check, format_compile_report
from vivado_mcp.analysis.warning_parser import (
    BatStepResult,
    WarningReport,
    format_bat_steps_section,
    format_nonstandard_section,
    format_warning_report,
    group_warnings,
    parse_bat_run_output,
    parse_critical_warnings,
    parse_diag_counts,
    parse_errors,
    parse_launch_scripts_output,
    parse_sim_logs_output,
    parse_tail_runme_output,
    scan_nonstandard_errors,
    sim_kind,
)
from vivado_mcp.analysis.warning_snapshot import (
    diff_warnings,
    format_diff_report,
    is_same_run,
    load_previous_errors,
    load_snapshot,
    snapshot_cw,
)
from vivado_mcp.analysis.xdc_auto_fixer import (
    BOARD_PROFILES,
    apply_fixes,
    format_fix_report,
    plan_fixes,
)
from vivado_mcp.analysis.xdc_linter import format_lint_report, lint_xdc_files
from vivado_mcp.analysis.xdc_parser import XdcConstraint, format_line_numbers, scan_xdc_file
from vivado_mcp.server import _no_session, _require_session, mcp
from vivado_mcp.tcl_scripts import (
    COUNT_WARNINGS,
    EXTRACT_CRITICAL_WARNINGS,
    EXTRACT_ERRORS,
    LAUNCH_SCRIPTS_AND_GLOB,
    LIST_PROJECT_XDC_FILES,
    QUERY_IS_SIM_FILESET,
    QUERY_SIM_SOURCES,
    QUERY_TARGET_SIMULATOR,
    QUERY_TESTBENCH_FILES,
    RUN_BAT_STEP,
    TAIL_RUNME_LOG,
    TAIL_SIM_LOGS,
)
from vivado_mcp.vivado.tcl_utils import to_tcl_path, validate_identifier

logger = logging.getLogger(__name__)

# 轻量 Tcl:查当前工程目录,没打开工程时输出 NONE。快照路径解析会用到。
_QUERY_PROJECT_DIR = (
    "if {[catch {current_project} __p]} { "
    'puts "VMCP_PROJDIR:NONE" '
    "} else { "
    'puts "VMCP_PROJDIR:[get_property DIRECTORY [current_project]]" '
    "}"
)


async def _get_project_dir(session) -> str | None:
    """查当前工程目录;未打开工程或查询失败返回 None(走 fallback 路径)。"""
    try:
        r = await session.execute(_QUERY_PROJECT_DIR, timeout=5.0)
    except Exception as e:
        logger.warning("查询工程目录失败,快照将走 fallback: %s", e)
        return None

    for line in r.output.splitlines():
        line = line.strip()
        if line.startswith("VMCP_PROJDIR:"):
            value = line[len("VMCP_PROJDIR:"):].strip()
            if value and value != "NONE":
                return value
    return None


async def _fetch_project_xdc_paths(session) -> tuple[list[str] | None, str]:
    """从当前 session 的工程里拉所有 XDC 约束文件路径。

    Returns:
        (paths, error_message) — 成功时 error_message 为空;
        失败时 paths=None,error_message 含 [ERROR] 前缀可直接 return 给用户。
    """
    try:
        r = await session.execute(LIST_PROJECT_XDC_FILES, timeout=15.0)
    except Exception as e:
        return None, f"[ERROR] 获取 XDC 文件列表失败: {e}"

    if r.is_error:
        return None, (
            f"[ERROR] 获取 XDC 文件列表失败(rc={r.return_code}):\n"
            f"{r.output}\n"
            "提示: 需要先打开工程(run_tcl('open_project ...'))"
        )

    paths = [
        line[len("VMCP_XDC_FILE:"):].strip()
        for line in r.output.splitlines()
        if line.startswith("VMCP_XDC_FILE:")
    ]
    return paths, ""


async def _scan_runme_nonstandard(
    session, run_name: str, tail_n: int
) -> tuple[str, str]:
    """tail runme.log 末尾扫非标错误关键词。

    用途:errors=0 且 cw=0 但 run STATUS 含 ERROR 时,Vivado messageDb 看不见
    真正失败原因(典型 TclStackFree / 子进程报错),走这一路兜底。

    Returns:
        ``(status, nonstandard_section)``:
        - ``status``: run STATUS 原文(用于上游判断是否真的失败)
        - ``nonstandard_section``: 格式化后的非标错误段;无命中或脚本失败时为空串
    """
    try:
        out = await session.execute(
            TAIL_RUNME_LOG.format(run_name=run_name, tail_n=tail_n), timeout=20.0
        )
    except Exception as e:
        logger.warning("tail runme.log 失败(run=%s): %s", run_name, e)
        return "", ""

    status, start_line, body = parse_tail_runme_output(out.output)
    if not body:
        return status, ""

    errs = scan_nonstandard_errors(body, start_line=start_line)
    return status, format_nonstandard_section(errs)


async def _get_target_simulator(session) -> str | None:
    """查当前工程 target_simulator;查询失败返回 None(按 XSim 继续,不阻断诊断)。"""
    try:
        r = await session.execute(QUERY_TARGET_SIMULATOR, timeout=10.0)
    except Exception as e:
        logger.warning("查询 target_simulator 失败,按 XSim 继续诊断: %s", e)
        return None

    for line in r.output.splitlines():
        s = line.strip()
        if s.startswith("VMCP_TARGET_SIM:"):
            value = s[len("VMCP_TARGET_SIM:"):].strip()
            if value.startswith("error="):
                logger.warning(
                    "查询 target_simulator 出错,按 XSim 继续诊断: %s",
                    value[len("error="):],
                )
                return None
            return value or None
    # 第三条降级路径:输出里完全没有 VMCP_TARGET_SIM 标记(如传输层吃行)。
    # 同样按 XSim 继续,但要留诊断痕迹(error-handling §1:降级前说明原因)。
    logger.warning(
        "target_simulator 查询输出未含 VMCP_TARGET_SIM 标记,按 XSim 继续诊断,"
        "输出前 200 字: %r",
        r.output[:200],
    )
    return None


async def _run_sim_bat_fallback(session, run_name: str, tail_n: int) -> str:
    """xsim/*.log 缺失时:用 **Vivado session 内 exec** 跑 compile/elaborate.bat。

    Vivado launch_simulation wrapper 在 spawn .bat 之前炸 → xsim/*.log 一个不剩,
    TAIL_SIM_LOGS 拍空。这条路径自己接管:
    1. 调 ``LAUNCH_SCRIPTS_AND_GLOB`` 触发 ``launch_simulation -scripts_only``,
       glob 出 compile/elaborate/simulate .bat
    2. 逐个 ``session.execute(RUN_BAT_STEP)`` —— **Vivado session 自己 exec**,
       PATH 自带 vivado/bin + 完整路径绕开 ``NoDefaultCurrentDirectoryInExePath``
       (父进程环境如 Claude 客户端注入时 Vivado 继承),这两个根因都被绕开
    3. simulate 跳过(拉 xsim/GUI 阻塞),只回带路径

    历史:0.3.15 用 Python subprocess(MCP 进程 spawn .bat),实测因为 MCP 进程
    PATH 没 vivado/bin → xvlog/xelab not_recognized 假阳性误导诊断,返工。
    """
    try:
        out = await session.execute(
            LAUNCH_SCRIPTS_AND_GLOB.format(run_name=run_name), timeout=60.0
        )
    except Exception as e:
        return f"[ERROR] 触发 launch_simulation -scripts_only 失败: {e}"

    sim_dir, scripts_only_status, bat_files = parse_launch_scripts_output(out.output)

    if scripts_only_status == "fileset_not_found":
        return (
            f"[ERROR] 找不到 fileset '{run_name}'。请确认 fileset 名(默认 sim_1)。"
        )

    if scripts_only_status == "not_behav":
        return (
            "目录里只有综合后或实现后仿真,而且没有留下编译脚本。"
            "自动生成的是行为仿真的脚本,结果不能说明这次失败的原因,所以没有运行。\n"
            "可以先生成对应的脚本再查,例如综合后功能仿真:\n"
            f"  run_tcl('launch_simulation -scripts_only -simset {run_name} "
            "-mode post-synthesis -type functional')\n"
            "实现后仿真把 -mode 换成 post-implementation,时序仿真把 -type 换成 timing。"
        )

    if not bat_files:
        return format_bat_steps_section([], scripts_only_status, sim_dir)

    # compile → elaborate → simulate 顺序(simulate 跳过)
    step_order = {"compile": 0, "elaborate": 1, "simulate": 2}
    bat_files.sort(key=lambda x: (step_order.get(x[0], 99), x[2]))

    results: list[BatStepResult] = []
    stop_on_fail = False
    for step, _ext, bat_path in bat_files:
        if step == "simulate":
            results.append(
                BatStepResult(
                    step=step,
                    bat_path=bat_path,
                    returncode=-1,
                    stdout_tail="",
                    stderr_tail=(
                        "simulate 会启动 xsim/GUI 阻塞,fallback 不自动跑;"
                        "前两步通过即可手动跑"
                    ),
                )
            )
            continue
        if stop_on_fail:
            results.append(
                BatStepResult(
                    step=step,
                    bat_path=bat_path,
                    returncode=-1,
                    stdout_tail="",
                    stderr_tail="前一步失败,跳过",
                )
            )
            continue
        # Tcl 模板里 bat_path 已有双引号,这里只要转义后的内容($、[ 等字符)
        normalized = to_tcl_path(bat_path)[1:-1]
        try:
            r = await session.execute(
                RUN_BAT_STEP.format(bat_path=normalized), timeout=180.0
            )
        except Exception as e:
            results.append(
                BatStepResult(
                    step=step,
                    bat_path=bat_path,
                    returncode=-3,
                    stdout_tail="",
                    stderr_tail=f"Tcl exec 调用失败: {e}",
                )
            )
            stop_on_fail = True
            continue

        rc, output = parse_bat_run_output(r.output)
        if rc == -1:
            # Tcl 自己报错时没有退出码。-1 在结果里表示跳过,这里要算失败
            rc, output = -3, r.output.strip() or "Vivado 没有返回这一步的结果"
        body_lines = output.splitlines()
        tail = "\n".join(body_lines[-tail_n:])
        results.append(
            BatStepResult(
                step=step,
                bat_path=bat_path,
                returncode=rc,
                # 合并通道,stdout/stderr 不可分,放在 stderr_tail 让诊断段优先展示
                stdout_tail="",
                stderr_tail=tail,
            )
        )
        if rc != 0:
            stop_on_fail = True

    return format_bat_steps_section(results, scripts_only_status, sim_dir)


async def _check_testbench(raw: str) -> tuple[str, str]:
    """检查 testbench 源码,返回 (完整说明, 放进结论的一句话)。查不到文件列表时都为空。"""
    found: dict[str, list[str]] = {"TOP": [], "TB": [], "INC": [], "DEF": []}
    for m in re.finditer(r"^VMCP_SIM_(TOP|TB|INC|DEF):(.+)$", raw, re.M):
        found[m[1]].append(m[2].strip())
    if "VMCP_SIM_TOP:" not in raw:
        return "", ""
    try:
        report = await asyncio.to_thread(
            check_testbench, found["TB"], "".join(found["TOP"]), found["INC"], found["DEF"])
        return format_testbench_report(report), conclusion_note(report)
    except Exception:  # 自检是附加信息,出错不能影响日志诊断
        logger.exception("testbench 自检失败")
        return "", ""


async def _summarize_simulation(
    sim_dir: str, logs: list, raw: str, testbench: str = "",
) -> tuple[str, bool]:
    """读最近一次仿真的整份日志,返回 (结果说明, 有没有错误)。日志读不了时说明为空。"""
    latest = sim_kind(sim_dir, logs[0].log_path)
    paths = [log.log_path for log in logs if sim_kind(sim_dir, log.log_path) == latest]
    try:
        results = await asyncio.to_thread(lambda: [read_sim_log(path) for path in paths])
    except OSError as e:
        logger.warning("读不了完整的仿真日志,只看末尾: %s", e)
        return "", False
    m = re.search(r"^VMCP_SIM_SRC:(\d+)\|(.+)$", raw, re.M)
    newest = (float(m[1]), m[2].strip()) if m else None
    return format_sim_result(latest, results, newest, testbench)


async def _is_sim_fileset(session, name: str) -> bool:
    """名字是不是一个仿真集。查询失败时按不是处理,调用方会给出原来的报错。"""
    try:
        r = await session.execute(QUERY_IS_SIM_FILESET.format(name=name), timeout=15.0)
    except Exception as e:
        logger.warning("查询 %s 是不是仿真集失败: %s", name, e)
        return False
    return not r.is_error and "VMCP_SIM_FILESET:1" in r.output


async def _diagnose_sim_run(session, run_name: str, tail_n: int) -> str:
    """诊断 simulation fileset(sim_*)失败:tail 所有 xsim 子日志 + 扫非标。

    Vivado launch_simulation 走 .bat/.sh 子进程调 xvlog/xelab/xsim,真错误在
    ``<proj>.sim/<sim_fs>/<phase>/xsim/*.log``(**不在 runme.log**)。本函数 glob
    扫这些日志,tail 末尾 N 行并扫非标错误关键词(如 xvlog not in PATH 的中文
    cmd 报错),把 messageDb 看不见的真错暴露给 AI。

    Args:
        session: vivado session
        run_name: simulation fileset 名(如 ``sim_1``)
        tail_n: 每个日志 tail 多少行
    """
    try:
        out = await session.execute(
            TAIL_SIM_LOGS.format(run_name=run_name, tail_n=tail_n)
            + QUERY_SIM_SOURCES.format(run_name=run_name)
            + QUERY_TESTBENCH_FILES.format(run_name=run_name),
            timeout=30.0,
        )
    except Exception as e:
        return f"[ERROR] 读取 simulation 日志失败: {e}"

    sim_dir, logs = parse_sim_logs_output(out.output)

    if not sim_dir:
        return (
            f"[ERROR] 找不到 fileset '{run_name}'。"
            "请确认 launch_simulation 已执行过,或检查 fileset 名(默认 sim_1)。"
        )

    # guard target_simulator 提前到 logs 判空之前:本诊断(TAIL_SIM_LOGS / bat
    # fallback)硬编码 XSim 日志布局(*/xsim/*.log)。第三方仿真器
    # (ModelSim/Questa/VCS)场景下,拍空是预期;而 logs 非空时命中的只可能是
    # 上一轮 XSim 的**陈旧日志**(本次真日志在 */<simulator>/ 下),把它当本次
    # 失败的证据展示正是「误导性结论比没结论更糟」。
    simulator = await _get_target_simulator(session)
    non_xsim = bool(simulator) and simulator.lower() != "xsim"

    # 日志"存在但 tail 区间全为空白"视同未生成:spawn 秒死时 launcher 可能先
    # touch 了空 log,一个空文件就击穿 `not logs` 会掉进"未命中关键词、加大
    # tail_n"的死胡同。注意判据是 TAIL_SIM_LOGS 回传的 tail 区间(非文件大小),
    # 文件有内容但尾部全空行的场景会被一并触发,reason 里给出逃生口。
    logs_all_empty = all(not lg.body.strip() for lg in logs)

    if not logs or logs_all_empty:
        if non_xsim:
            sim_lc = simulator.lower()
            return (
                f"仿真目录: {sim_dir}\n"
                f"当前 target_simulator={simulator}(非 XSim),本诊断仅覆盖 XSim "
                "的日志目录(*/xsim/*.log),所以没有找到日志，这不是故障。\n"
                f"请手查 {sim_dir}/*/{sim_lc}/ 下的日志;\n"
                f"另:第三方仿真器需先 compile_simlib -simulator {sim_lc} "
                "-directory <libs> 编译仿真库,"
                f"并 set_property compxlib.{sim_lc}_compiled_library_dir <libs> "
                "[current_project]。"
            )

        # launch_simulation wrapper 在 spawn .bat **之前**炸时,xsim/*.log
        # 完全没生成。走 scripts-only fallback:跑 -scripts_only 生成 .bat,
        # 再 **Vivado session 内 exec** 逐个跑 compile/elaborate.bat
        # (见 _run_sim_bat_fallback;0.3.15 的 MCP 进程 spawn 方案因 PATH
        # 假阳性已返工),把 Vivado 吞掉的真错暴露出来。
        fallback = await _run_sim_bat_fallback(session, run_name, tail_n)
        reason = (
            f"未找到 xsim 日志文件(在 {sim_dir} 下各仿真类型的 xsim 目录里找过)"
            if not logs
            else (
                f"xsim 日志存在但 tail 区间全为空白({len(logs)} 个文件,视同未生成;"
                "若确认文件实际有内容,改用更大 tail_n 直接查看)"
            )
        )
        return (
            f"仿真目录: {sim_dir}\n"
            f"{reason} —— "
            "仿真可能在启动编译脚本之前就失败了。下面改为直接运行编译脚本，查找原因:\n\n"
            f"{fallback}"
        )

    lines: list[str] = []
    has_errors = False
    testbench, note = await _check_testbench(out.output)
    if not non_xsim:
        summary, has_errors = await _summarize_simulation(sim_dir, logs, out.output, note)
        if summary:
            lines.extend([summary, ""])
    if testbench:
        lines.extend([testbench, ""])
    lines.append(f"=== 仿真诊断: {run_name} ===")
    lines.append(f"仿真目录: {sim_dir}")
    if non_xsim:
        # 第三方仿真器 + logs 非空 = 命中的是上一轮 XSim 的陈旧日志,头部明示
        sim_lc = simulator.lower()
        lines.append(
            f"⚠ 以下为 */xsim/ 下的陈旧 XSim 日志,当前 target_simulator="
            f"{simulator},本次失败的真日志请查 {sim_dir}/*/{sim_lc}/。"
        )
    lines.append(f"扫描到 {len(logs)} 个日志文件,按修改时间从新到旧排列")
    kinds = list(dict.fromkeys(sim_kind(sim_dir, log.log_path) for log in logs))
    if len(kinds) > 1:
        lines.append(
            f"[注意] 有 {len(kinds)} 种仿真的日志,最近一次是 {kinds[0]}。"
            "看其他类型之前先核对修改时间,可能是以前留下的。"
        )
    lines.append("")

    total_nonstd = total_errors = 0
    for log in logs:
        basename = log.log_path.replace("\\", "/").rsplit("/", 1)[-1]
        errs = scan_nonstandard_errors(log.body, start_line=log.start_line)
        total_nonstd += len(errs)
        when = f", 修改时间 {log.modified}" if log.modified else ""
        lines.append(
            f"--- {sim_kind(sim_dir, log.log_path)}: {basename} (末尾 {tail_n} 行{when}) ---"
        )
        std_errs = [
            (n, text.strip()) for n, text in enumerate(log.body.splitlines(), log.start_line + 1)
            if text.lstrip().startswith("ERROR:")
        ]
        total_errors += len(std_errs)
        if std_errs:
            lines.append(f"  ERROR {len(std_errs)} 条:")
            lines.extend(f"    第 {n} 行: {text}" for n, text in std_errs[:20])
            if len(std_errs) > 20:
                lines.append(f"    ... 其余 {len(std_errs) - 20} 条未列出")
        if errs:
            lines.append(f"  命中非标错误 {len(errs)} 条:")
            for e in errs:
                lines.append(f"    [{e.keyword}] 第 {e.line_number} 行: {e.text}")
        body_lines = log.body.splitlines()
        if body_lines:
            preview = body_lines[-8:]
            lines.append("  尾部内容预览:")
            for ln in preview:
                lines.append(f"    | {ln}")
        else:
            lines.append("  (日志为空)")
        lines.append("")

    if total_nonstd == 0 and total_errors == 0 and not has_errors:
        lines.append(
            "ℹ 末尾这些行里没有找到错误。如果仿真确实失败,真错误可能在"
            "更早的日志区间 —— 加大 tail_n(如 tail_n=200)或手动打开日志查看。"
        )
        lines.append("")

    # R4: launch_simulation 多次失败的状态污染提示
    lines.append(
        "提示: launch_simulation 连续失败可能存在 session 内部状态污染。"
        "如本次修复后仍失败,试试 close_sim,或 stop_session → start_session 重启 Vivado。"
    )
    return "\n".join(lines)


@mcp.tool()
async def get_critical_warnings(
    run_name: str = "impl_1",
    compare_with_last: bool = False,
    tail_n: int = 50,
    session_id: str = "default",
    ctx: Context = None,
) -> str:
    """提取并分类 CRITICAL WARNING / ERROR / 非标错误,统一失败诊断入口。

    解析指定 run 的 runme.log,按 warning ID 聚合分类,返回中文诊断报告。
    包含已知 warning 的分类标签和修复建议。

    **三种诊断模式根据 run_name 自动选择**:

    1. ``synth_*`` / ``impl_*`` 等综合实现 run:走原流程(``runme.log`` 解析
       ERROR/CRITICAL WARNING)。**额外**:errors=0 且 cw=0 但 STATUS 含 ERROR 时,
       自动 tail ``runme.log`` 最后 N 行扫非标错误关键词(TclStackFree / segfault /
       FATAL 等不带 ERROR: 前缀的内部异常),解决"messageDb 显示干净但 run 实际
       崩了"的盲区。
    2. 仿真集(``sim_1`` 或自己起的名字):改去 tail ``<proj>.sim/<sim_fs>/`` 下
       行为、综合后、实现后仿真的 ``xsim/*.log``,标明仿真类型和修改时间
       (Vivado launch_simulation 的真错误位置,**不在** runme.log),扫非标
       关键词,自动暴露 xvlog 未找到等子进程错误。最近一次仿真会读完整份日志,
       开头给出结果:错误条数、第一个错误的时间和位置、有没有跑到 $finish。
       没有错误不等于测试通过,所以还会检查 testbench 源码:有没有自动检查、
       有没有 $finish、有没有超时保护、有没有让仿真时间停住的循环(给出文件和行号)。
       回答"仿真通过了吗"时,要把这两部分一起说明。
    3. 综合和实现:每次都把错误和严重警告存下来(工程目录的 ``.vmcp/``,不可写时存到
       ``~/.claude/vivado-mcp/``)。启用 ``compare_with_last=True`` 时和上一次运行对比,
       错误和严重警告分别报告消除/新增/仍存在的条目。详情没读全,或 run 没有完成
       而日志里又没有错误时,不保存也不对比。

    对比的是上一次**运行**,不是上一次查询:run 没有重跑过时会直接说明。

    Args:
        run_name: run / fileset 名称(如 ``synth_1`` / ``impl_1`` / ``sim_1``),
            默认 ``impl_1``。仿真集走 simulation 日志诊断路径。
        compare_with_last: True 时追加一段与上一次运行的对比(仅对综合/实现有效)。
        tail_n: 非标错误扫描时每个日志 tail 的末尾行数,默认 50,范围 1~500。
            仿真模式适用于每个 xsim 子日志。
        session_id: 目标会话 ID。
    """
    try:
        run_name = validate_identifier(run_name, "run_name")
    except ValueError as e:
        return f"[ERROR] {e}"

    # 范围校验(对齐 get_run_progress 的 tail_lines):0 在 sim fallback 里
    # 切片语义会反转成"全量回灌",负值让 Tcl lrange 静默拍空,直接拒
    if tail_n < 1 or tail_n > 500:
        return f"[ERROR] tail_n 必须在 1~500 之间(收到 {tail_n})。"

    session = _require_session(ctx, session_id)
    if not session:
        return _no_session(ctx, session_id)

    # ============== 仿真分支:走独立路径 ==============
    if run_name.startswith("sim_"):
        return await _diagnose_sim_run(session, run_name, tail_n)

    # ============== 综合 / 实现流程 ==============
    # 第一步：获取计数
    try:
        count_result = await session.execute(
            COUNT_WARNINGS.format(run_name=run_name), timeout=30.0
        )
    except Exception as e:
        return f"[ERROR] 读取警告计数失败: {e}"

    # Tcl 报错(run 不存在/无工程打开)时透传原始错误,不要落进 -1 分支
    # 误报"未找到 runme.log"——那会把 AI 引向"去跑 run"而不是"先开工程"
    if count_result.is_error:
        if await _is_sim_fileset(session, run_name):
            return await _diagnose_sim_run(session, run_name, tail_n)
        return (
            f"[ERROR] 读取警告计数失败(rc={count_result.return_code}):\n"
            f"{count_result.output[:200]}\n"
            f"提示: 请确认工程已打开,并且 {run_name} 这个名字没有写错。"
            "综合和实现的名字用 run_tcl('get_runs') 列出,仿真集用 run_tcl('get_filesets') 列出。"
        )

    errors, cw_count, w_count = parse_diag_counts(count_result.output)

    if cw_count == -1:
        return "[ERROR] 未找到 runme.log，请确认 run 已执行过。"

    # 日志的修改时间和大小,用来判断 run 有没有重跑过
    log_id = next(
        (ln[len("VMCP_DIAG_LOG:"):].strip() for ln in count_result.output.splitlines()
         if ln.startswith("VMCP_DIAG_LOG:")),
        "",
    )
    status = next(
        (ln[len("VMCP_DIAG_STATUS:"):].strip() for ln in count_result.output.splitlines()
         if ln.startswith("VMCP_DIAG_STATUS:")),
        "",
    )

    # 第二步：按需提取详情(ERROR 优先,CW 次之)
    # 即使 cw_count == 0 也要把 cw_list(空) 写快照,下次才能识别"全部消除"
    error_groups = []
    cw_groups = []
    cw_list = []
    err_list = []
    notes: list[str] = []  # 详情没读全等情况,附在主报告后
    not_comparable = ""  # 非空时说明为什么本次结果不能存成快照,也不能参与对比

    if errors > 0:
        try:
            err_result = await session.execute(
                EXTRACT_ERRORS.format(run_name=run_name), timeout=60.0
            )
            err_list = parse_errors(err_result.output)
            error_groups = group_warnings(err_list)
            if err_result.is_error or len(err_list) != errors:
                not_comparable = (
                    f"错误详情未读全: 日志中有 {errors} 条,只提取到 {len(err_list)} 条"
                    f"(rc={err_result.return_code})。"
                )
                notes.append(not_comparable)
        except Exception as e:
            return f"[ERROR] 提取 ERROR 详情失败: {e}"

    if cw_count > 0:
        try:
            cw_result = await session.execute(
                EXTRACT_CRITICAL_WARNINGS.format(run_name=run_name), timeout=60.0
            )
            cw_list = parse_critical_warnings(cw_result.output)
            cw_groups = group_warnings(cw_list)
            # 计数和提取逐行匹配同一个日志,条数不同就是没读全(或日志正在变化)
            if cw_result.is_error or len(cw_list) != cw_count:
                not_comparable = (
                    f"严重警告详情未读全: 日志中有 {cw_count} 条,"
                    f"只提取到 {len(cw_list)} 条(rc={cw_result.return_code})。"
                )
                notes.append(not_comparable)
        except Exception as e:
            return f"[ERROR] 提取 CRITICAL WARNING 详情失败: {e}"

    # 第三步:构造 Report
    report = WarningReport(
        errors=errors,
        critical_warnings=cw_count,
        warnings=w_count,
        groups=cw_groups,
        error_groups=error_groups,
    )

    # 查工程目录,失败走 fallback
    project_dir = await _get_project_dir(session)

    # 第四步:errors=0 且 cw=0 时,tail runme.log 兜底扫非标错误
    # 解决 0.3.13 实战发现的"中文路径 TclStackFree → messageDb 看不见"漏报
    nonstandard_section = ""
    run_failed = False
    if errors == 0 and cw_count == 0:
        status, nonstandard_section = await _scan_runme_nonstandard(
            session, run_name, tail_n
        )
        # 只有 STATUS 含 ERROR 关键字且确实命中关键词时才展示,避免对健康 run 误报
        run_failed = "ERROR" in status.upper() or "ABORT" in status.upper()
        if not run_failed:
            nonstandard_section = ""

    # 失败、仍在运行或状态未知的 run,日志可能还没走到会报严重警告的阶段。
    # 日志里有 ERROR 时例外:错误本身就是要对比的内容,由结论说明这次没有完成
    finished = "COMPLETE" in status.upper()
    if not finished and (
        (status and (errors == 0 or run_status.is_running(status)))
        or (errors == 0 and cw_count == 0)
    ):
        not_comparable = not_comparable or (
            f"run 状态为 {status or '未知'},还没有正常完成,日志不全,条数变少不代表问题已修复。"
        )
    # 有严重警告但读不到状态时照常对比
    complete = finished or (not status and errors == 0)

    # 读上次快照要在覆盖前;列表不完整时两件事都不做,免得把好的基线覆盖掉
    prev_report, prev_cws = (None, [])
    prev_errors, prev_complete = None, True
    same_run = False
    if not not_comparable:
        if compare_with_last and project_dir:
            prev_report, prev_cws = load_snapshot(run_name, project_dir, log_id)
            prev_errors, prev_complete = load_previous_errors(run_name, project_dir, log_id)
            same_run = is_same_run(run_name, project_dir, log_id)

        # 写本次快照(失败只警告,不打断主流程 —— 按铁律 1.4 要打印具体原因)
        try:
            snapshot_cw(
                report, cw_list, run_name, project_dir, log_id,
                raw_errors=err_list, complete=complete,
            )
        except (OSError, PermissionError, ValueError) as e:
            logger.warning(
                "保存快照失败(run=%s, project_dir=%s): %s",
                run_name,
                project_dir,
                e,
            )

    # 第五步:格式化主报告 —— 无 CW 无 ERROR 的短路分支
    if errors == 0 and cw_count == 0:
        if nonstandard_section:
            main = (
                f"诊断概览: errors=0, critical_warnings=0, warnings={w_count}\n"
                f"!! 没有标准格式的错误，但日志末尾有异常信息 !!\n\n"
                + nonstandard_section
            )
        elif run_failed:
            main = (
                f"诊断概览: errors=0, critical_warnings=0, warnings={w_count}\n"
                f"!! run 已失败(状态: {status}),但日志中没有 ERROR/CRITICAL WARNING 行 !!\n"
                f"末尾 {tail_n} 行也没有已知的非标错误关键词,失败原因尚未找到。\n"
                "建议: 调大 tail_n 重试,或用 get_run_progress 查看日志末尾。"
            )
        else:
            main = (
                f"诊断概览: errors=0, critical_warnings=0, warnings={w_count}\n"
                "未发现 ERROR 或 CRITICAL WARNING。\n"
                f"run 状态: {status or '无法读取,不能据此认定 run 已成功'}"
            )
    else:
        main = format_warning_report(report)
    if notes:
        main += "\n\n" + "\n".join(f"[WARN] {note}" for note in notes)

    # 第六步:追加对比(仅当 compare_with_last 启用)
    if compare_with_last:
        if not_comparable:
            return (
                main
                + "\n\n=== 与上一次运行的对比 ===\n"
                f"本次不对比,上次的结果保留不变: {not_comparable}"
            )
        if not project_dir:
            return (
                main
                + "\n\n=== 与上一次运行的对比 ===\n"
                "没能读取工程目录,无法确认上次的结果属于当前工程,本次不对比。"
            )
        if prev_report is None and same_run:
            return (
                main
                + "\n\n=== 与上一次运行的对比 ===\n"
                f"{run_name} 从上次查询之后没有重新运行,日志没有变化,本次不对比。"
                "重新运行之后再查,才能看出修改是否有效。"
            )
        if prev_report is None:
            return (
                main
                + "\n\n=== 与上一次运行的对比 ===\n"
                "没有上一次的结果，本次已保存，下次运行后可以对比。"
            )
        error_diff, errors_note = None, ""
        if prev_errors is not None:
            error_diff = diff_warnings(prev_errors, err_list)
        else:
            errors_note = (
                f"上次的记录里没有保存错误内容,不能逐条对比。上次 {prev_report.errors} 条,"
                f"这次 {errors} 条。" if prev_report.errors
                else f"上次没有记录错误,不能对比。这次 {errors} 条。"
            )
        return main + "\n\n" + format_diff_report(
            diff_warnings(prev_cws, cw_list), error_diff,
            errors_note=errors_note, complete=complete, prev_complete=prev_complete,
        )

    return main


@mcp.tool()
async def verify_io_placement_tool(
    session_id: str = "default",
    ctx: Context = None,
) -> str:
    """验证 IO 引脚分配：比对 XDC 约束与实际布局。

    自动读取工程 XDC 文件中的 PACKAGE_PIN 约束（**支持 -dict 和传统两种语法**），
    与 report_io 的实际分配结果对比，发现 GT 引脚交叉等严重错误。

    GT 端口不匹配标记为 CRITICAL，GPIO 端口标记为 WARNING。

    Args:
        session_id: 目标会话 ID。
    """
    session = _require_session(ctx, session_id)
    if not session:
        return _no_session(ctx, session_id)

    # 第一步：从 Vivado 获取 XDC 文件路径列表，然后 Python 读文件解析
    # B3 修复：不再走 Tcl 正则（不支持 -dict），改 Python 文件解析支持两种语法
    xdc_paths, err = await _fetch_project_xdc_paths(session)
    if err:
        return err

    if not xdc_paths:
        return "工程未添加任何 XDC 约束文件。"

    xdc_constraints: list[XdcConstraint] = []
    read_errors: list[str] = []
    unchecked: list[str] = []
    for xdc_path in xdc_paths:
        try:
            found, unclear = scan_xdc_file(xdc_path)
        except (FileNotFoundError, OSError) as e:
            read_errors.append(f"{xdc_path}: {e}")
            continue
        xdc_constraints.extend(found)
        if unclear:
            unchecked.append(f"{xdc_path}: 第 {format_line_numbers(unclear)} 行")

    if not xdc_constraints:
        msg = (
            "XDC 文件中没有能核对的 PACKAGE_PIN 约束。\n"
            f"已扫描文件: {len(xdc_paths)} 个"
        )
        if read_errors:
            msg += "\n读取失败:\n" + "\n".join(f"  {item}" for item in read_errors)
        if unchecked:
            msg += (
                "\n以下行设置了引脚,但来自变量、循环或无法静态展开的写法,没有核对:\n"
                + "\n".join(f"  {item}" for item in unchecked)
                + "\n请用 run_tcl('report_io -return_string') 直接查看实际分配。"
            )
        return msg

    # 第二步：获取 report_io
    try:
        io_result = await session.execute(
            "report_io -return_string", timeout=60.0
        )
    except Exception as e:
        return f"[ERROR] 获取 IO 报告失败: {e}"

    if io_result.is_error:
        return (
            f"[ERROR] report_io 失败（rc={io_result.return_code}）：\n"
            f"{io_result.output}\n"
            "提示: 需要先打开综合或实现后的设计。"
        )

    io_report = parse_report_io(io_result.output)

    if not io_report.ports:
        return "report_io 未返回任何端口信息。请确认实现已完成。"

    # 第三步：对比验证
    verification = verify_io_placement(xdc_constraints, io_report)
    return format_io_verification(verification, read_errors, unchecked)


@mcp.tool()
async def xdc_lint(
    xdc_paths: list[str] | None = None,
    session_id: str = "default",
    ctx: Context = None,
) -> str:
    """对 XDC 约束文件做静态检查(pure Python,不依赖 Vivado 综合)。

    综合前就能捕到这些常见错误,省掉 30+ 秒的跑综合等待:
    - PIN_CONFLICT:同一物理引脚被多个 port 占用
    - MISSING_IOSTANDARD:有 PACKAGE_PIN 却没配 IOSTANDARD(NSTD-1 / BIVC-1 隐患)
    - DUPLICATE_PORT:同 port 被多次约束不同引脚(后者覆盖)
    - CLOCK_NO_PERIOD:create_clock 缺 -period
    - PIN_CONFLICT_CROSS_FILE:多个 XDC 文件间的引脚冲突
    - COMMENT_NO_SEMICOLON:行尾注释前缺分号,Tcl 会把注释当成命令参数
    - NOT_CHECKED:引脚来自变量、foreach 循环等,列出没有检查的行号,此时结论不会是 PASS
    - IOSTANDARD_UNRESOLVED:写法无法静态展开,不能确认端口是否已设 IOSTANDARD(仅提示)

    Args:
        xdc_paths: 要检查的 XDC 文件路径列表。若不传,则从当前 session 的工程里
            自动抓取当前约束集里所有启用的 XDC 文件。
        session_id: 目标会话 ID(仅在不传 xdc_paths 时使用)。
    """
    # 路径来源:显式传入 > 从 session 拉取
    if xdc_paths is None or len(xdc_paths) == 0:
        session = _require_session(ctx, session_id)
        if not session:
            return (
                "[ERROR] 未传 xdc_paths,且没有可用会话。"
                "请传 xdc_paths=['xxx.xdc',...] 或先 start_session + 打开工程。\n"
                + _no_session(ctx, session_id)
            )
        xdc_paths, err = await _fetch_project_xdc_paths(session)
        if err:
            return err

    if not xdc_paths:
        return "工程未添加任何 XDC 约束文件,没什么可检查的。"

    report = lint_xdc_files(list(xdc_paths))
    return format_lint_report(report)


@mcp.tool()
async def xdc_auto_fix(
    xdc_paths: list[str] | None = None,
    board: str = "",
    dry_run: bool = True,
    session_id: str = "default",
    ctx: Context = None,
) -> str:
    """自动修复 XDC 文件中能安全自修的问题(MISSING_IOSTANDARD / CLOCK_NO_PERIOD)。

    默认 dry_run=True 只预览补丁,确认无误后调用 dry_run=False 实际写回。
    写回前会为每个被修改文件生成同名 .bak 备份;注意 **.bak 只保留最近一次
    修改前的版本**(再次写回会覆盖上一次的 .bak,与 ``sed -i.bak`` 同语义)。
    写回失败时原有的 .bak 保持不变。

    **只修**这两类问题(其他需要人工判断):
    - MISSING_IOSTANDARD —— 在 PACKAGE_PIN 行之后插入 IOSTANDARD 语句
    - CLOCK_NO_PERIOD    —— 仅当 board 已知,且时钟端口绑在该板的板载时钟引脚上时补 -period;
      其他时钟(如以太网接收时钟)的频率推不出来,列为手动处理

    **绝对不碰**:
    - PIN_CONFLICT / DUPLICATE_PORT / PIN_CONFLICT_CROSS_FILE(冲突问题必须人改)
    - IOSTANDARD_UNRESOLVED 的端口(可能已经设过,补默认值会覆盖真实电平)
    - 差分对(要用 LVDS_25 这类差分标准)和高速收发器引脚(不需要 IOSTANDARD)

    Args:
        xdc_paths: XDC 文件路径列表。不传则从当前 session 的工程里抓。
        board: 板卡名,影响默认 IOSTANDARD 和时钟周期。支持:
            basys3 / nexys-a7 / arty-a7 / zybo / kc705。留空用 LVCMOS33 兜底。
        dry_run: True(默认)只输出补丁预览不改文件;False 实际写回。
        session_id: 目标会话 ID(仅在不传 xdc_paths 时使用)。
    """
    # 校验 board
    if board and board.lower() not in BOARD_PROFILES:
        known = ", ".join(sorted(BOARD_PROFILES.keys()))
        return (
            f"[ERROR] 未知板卡 '{board}'。支持的 board: {known}\n"
            "或留空 board 参数(只修 IOSTANDARD,CLOCK 跳过)。"
        )

    # 路径来源:同 xdc_lint
    if xdc_paths is None or len(xdc_paths) == 0:
        session = _require_session(ctx, session_id)
        if not session:
            return (
                "[ERROR] 未传 xdc_paths,且没有可用会话。"
                "请传 xdc_paths=['xxx.xdc',...] 或先 start_session + 打开工程。\n"
                + _no_session(ctx, session_id)
            )
        xdc_paths, err = await _fetch_project_xdc_paths(session)
        if err:
            return err

    if not xdc_paths:
        return "工程未添加任何 XDC 约束文件,没什么可修的。"

    plan = plan_fixes(list(xdc_paths), board=board)
    if not dry_run and plan.patches:
        plan = apply_fixes(plan)
    return format_fix_report(plan)


@mcp.tool()
async def verilog_compile_check(
    files: list[str],
    tool: str = "auto",
    timeout: float = 30.0,
) -> str:
    """用 iverilog / verilator 做 Verilog 语法 + 连接性检查(通常比综合快得多)。

    典型用途:写完或改完 RTL 先查语法和连接错误,不用等 Vivado 综合。
    需要机器上装 iverilog 或 verilator:
        Windows: scoop install iverilog / choco install verilator
        Linux:   apt install iverilog / apt install verilator
        macOS:   brew install icarus-verilog / brew install verilator

    检查模式:
    - iverilog -t null:只做 parse + elaboration,不产物
    - verilator --lint-only -Wall:静态检查,风格警告也给(更严格)

    未装任何工具时返回 SKIP 并附安装指引,不报错。

    files 里有 testbench(顶层没有端口、带 initial)时,后面会附上 testbench 自检:
    有没有自动检查、$finish、超时保护、会停住的循环。这一部分不需要 Vivado,也不需要
    上面的工具,VHDL 也能查一部分。

    Args:
        files: Verilog / SystemVerilog 文件路径列表(.v / .sv)。
            .vhd/.vhdl 不支持,返回 SKIP 并附替代方案指引(check_syntax)。
        tool: "auto"(默认,优先 iverilog) / "iverilog" / "verilator"。
        timeout: 子进程超时秒数,默认 30。
    """
    if not files:
        return "[ERROR] 至少需要一个文件路径"
    if tool not in ("auto", "iverilog", "verilator"):
        return f"[ERROR] 未知 tool '{tool}',应为 auto / iverilog / verilator"

    text = format_compile_report(compile_check(files, tool=tool, timeout=timeout))
    try:
        testbench = await asyncio.to_thread(check_mixed_files, files)
    except Exception:  # 自检是附加信息,出错不能影响编译检查
        logger.exception("testbench 自检失败")
        testbench = ""
    return f"{text}\n\n{testbench}" if testbench else text
