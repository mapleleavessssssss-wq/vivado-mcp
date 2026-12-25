"""Vivado report_timing_summary 解析器。

将 Vivado `report_timing_summary -return_string` 的原始文本输出
解析为结构化 Python 数据对象，供 MCP 工具层直接返回给 LLM。

解析策略：
1. Design Timing Summary 表格 → TimingSummary（WNS/TNS/WHS/THS + 端点计数）
2. 逐条 Slack 路径块 → TimingPath 列表（slack / source / dest / 时钟域等）

不依赖 Vivado 进程，可独立单元测试。

违例路径深度分析(``ViolatingPath`` / ``parse_violating_paths`` /
``analyze_path_pattern``)已拆到 ``violating_path_detector.py``,本模块仍 re-export
这些符号以保持向后兼容(report_tools / 测试不需要改 import)。
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field

from vivado_mcp.analysis.violating_path_detector import (
    ViolatingPath,
    analyze_path_pattern,
    parse_violating_paths,
)

__all__ = [
    "TimingPath",
    "TimingReport",
    "TimingSummary",
    "ViolatingPath",
    "analyze_path_pattern",
    "derive_stage_warning",
    "format_timing_report",
    "parse_design_stage",
    "parse_timing_summary",
    "parse_violating_paths",
]

# 匹配 VMCP_STAGE:stage=X|synth_status=Y|impl_status=Z
_STAGE_RE = re.compile(
    r"VMCP_STAGE:stage=([^|]*)\|synth_status=([^|]*)\|impl_status=(.*)"
)

# ====================================================================== #
#  正则模式
# ====================================================================== #

# Design Timing Summary 表头行（用来定位数据行）
_SUMMARY_HEADER_RE = re.compile(
    r"WNS\(ns\)\s+TNS\(ns\)\s+TNS Failing Endpoints\s+TNS Total Endpoints"
    r"\s+WHS\(ns\)\s+THS\(ns\)\s+THS Failing Endpoints\s+THS Total Endpoints"
)

# 路径块各字段
_SLACK_RE = re.compile(r"Slack\s+\((MET|VIOLATED)\)\s*:\s*([-\d.]+)\s*ns")
# 任何一条路径的开头。没有约束的路径写作 "Slack:  inf",没有 (MET)/(VIOLATED)
_ANY_SLACK_RE = re.compile(r"^\s*Slack\s*(?:\(\w+\)\s*)?:")
_SOURCE_RE = re.compile(r"^\s+Source:\s+(.+)")
_DEST_RE = re.compile(r"^\s+Destination:\s+(.+)")
_PATH_GROUP_RE = re.compile(r"^\s+Path Group:\s+(\S+)")
_PATH_TYPE_RE = re.compile(r"^\s+Path Type:\s+(\S+)")
_REQUIREMENT_RE = re.compile(r"^\s+Requirement:\s+([-\d.]+)\s*ns")
_DATA_DELAY_RE = re.compile(r"^\s+Data Path Delay:\s+([-\d.]+)\s*ns")


# ====================================================================== #
#  数据结构
# ====================================================================== #


@dataclass(frozen=True)
class TimingSummary:
    """时序摘要指标（来自 Design Timing Summary 表格）。"""

    wns: float  # Worst Negative Slack (setup)
    tns: float  # Total Negative Slack (setup)
    whs: float  # Worst Hold Slack
    ths: float  # Total Hold Slack
    failing_endpoints: int  # setup failing endpoints
    total_endpoints: int  # setup total endpoints
    timing_met: bool  # wns >= 0 and whs >= 0
    # 解析状态:
    #   "ok"             — 正常解析出数值,timing_met 可信
    #   "no_timing_data" — 摘要行为 NA(设计无时序约束/无可分析端点)
    #   "unrecognized"   — 表头/数据行格式不识别(全零占位)
    # 非 "ok" 时数值全零、timing_met 取保守值 False,消费方必须先看本字段,
    # 绝不能把"没解析到数据"当成 PASS。
    parse_status: str = "ok"
    hold_failing_endpoints: int | None = None
    hold_total_endpoints: int | None = None
    wpws: float | None = None
    tpws: float | None = None
    pulse_width_failing_endpoints: int | None = None
    pulse_width_total_endpoints: int | None = None


@dataclass(frozen=True)
class TimingPath:
    """单条时序路径信息（来自 Slack 块）。"""

    slack_ns: float
    met: bool  # True = MET, False = VIOLATED
    source: str  # 源寄存器/单元路径
    destination: str  # 目标寄存器/单元路径
    path_group: str  # 时钟域名称（如 "userclk2"）
    path_type: str  # "Setup" 或 "Hold"
    requirement_ns: float
    data_delay_ns: float


@dataclass
class TimingReport:
    """完整时序报告：摘要 + 路径列表 + 设计来源元信息。

    ``source_stage`` / ``stage_warning`` 用于解决 Bug 2:告知用户当前时序数据
    的设计阶段(post-synth 估算 vs post-route 最终)。避免 impl 失败时
    用户把 synth 估算误判为"时序通过可以烧板"。
    """

    summary: TimingSummary
    paths: list[TimingPath] = field(default_factory=list)
    # source_stage: "post-synth" / "post-place" / "post-route" / "unknown"
    source_stage: str = "unknown"
    # source_detail: 自由文本,如 "impl_1=place_design ERROR, 显示 synth_1 估算"
    source_detail: str = ""
    # stage_warning: 有风险时填警告文案,否则空字符串
    stage_warning: str = ""
    # violating_paths: 仅在 timing_met=False 时由 get_timing_report 二次查询填充
    violating_paths: list[ViolatingPath] = field(default_factory=list)
    # violating_paths_error: 违例路径查询失败时的错误文本,正常为空
    violating_paths_error: str = ""

    def to_dict(self) -> dict:
        """返回可直接 ``json.dumps`` 序列化的字典。"""
        return {
            "summary": asdict(self.summary),
            "paths": [asdict(p) for p in self.paths],
            "source_stage": self.source_stage,
            "source_detail": self.source_detail,
            "stage_warning": self.stage_warning,
            "violating_paths": [asdict(v) for v in self.violating_paths],
            "violating_paths_error": self.violating_paths_error,
        }


# ====================================================================== #
#  内部辅助
# ====================================================================== #


def _degraded_summary(status: str) -> TimingSummary:
    """构造无数据/格式不识别时的占位摘要。

    timing_met 取保守值 False(绝不能默认 PASS),真实状态由 parse_status
    标明;消费方应先看 parse_status,非 "ok" 时不要直接当 FAIL 用。
    """
    return TimingSummary(
        wns=0.0, tns=0.0, whs=0.0, ths=0.0,
        failing_endpoints=0, total_endpoints=0,
        timing_met=False, parse_status=status,
    )


def summary_tokens(text: str) -> list[str] | None:
    """提取总摘要数据行，绝不把逐时钟表格当成设计总表。"""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if _SUMMARY_HEADER_RE.match(line.strip()):
            for candidate in lines[i + 1:i + 5]:
                candidate = candidate.strip()
                if candidate and not candidate.startswith("---"):
                    tokens = candidate.split()
                    return tokens if len(tokens) >= 8 else None
            return None
    return None


def _parse_summary_table(text: str) -> TimingSummary:
    """从 Design Timing Summary 表格解析摘要行。

    定位策略：
    1. 找到同时包含 ``WNS(ns)`` 与 ``WHS(ns)`` 的表头行
    2. 跳过紧随其后的 ``-------`` 分隔行
    3. 解析下一行的 8 个数值字段

    找不到表头/数据行 → parse_status="unrecognized";
    数据行是 NA(无约束设计) → parse_status="no_timing_data"。
    两种情况都不抛异常、不默认 PASS。
    """
    tokens = summary_tokens(text)
    if tokens is None or re.search(r"^\s*ERROR\s*:", text, re.M):
        return _degraded_summary("unrecognized")

    # 无时序约束/无 setup 端点的设计,Vivado 打印 'NA NA NA ...':
    # 按"无数据"处理,不能 float('NA') 抛异常,更不能默认 PASS
    if any(t.upper() == "NA" for t in tokens[:8]):
        return _degraded_summary("no_timing_data")

    try:
        wns = float(tokens[0])
        tns = float(tokens[1])
        failing_setup = int(tokens[2])
        total_setup = int(tokens[3])
        whs = float(tokens[4])
        ths = float(tokens[5])
        failing_hold, total_hold = int(tokens[6]), int(tokens[7])
        wpws = tpws = failing_pulse = total_pulse = None
        if len(tokens) >= 12:
            wpws, tpws, failing_pulse, total_pulse = [
                None if token.upper() in ("NA", "N/A", "--") else converter(token)
                for token, converter in zip(tokens[8:12], (float, float, int, int), strict=True)
            ]
        if not all(math.isfinite(v) for v in (wns, tns, whs, ths)):
            raise ValueError("non-finite summary")
        if not (0 <= failing_setup <= total_setup and 0 <= failing_hold <= total_hold):
            raise ValueError("invalid endpoint count")
        if tns > 0 or ths > 0 or (tpws is not None and tpws > 0):
            raise ValueError("positive total negative slack")
        if any(value is not None and not math.isfinite(value) for value in (wpws, tpws)):
            raise ValueError("invalid pulse-width summary")
        if any(value is not None and value < 0 for value in (failing_pulse, total_pulse)):
            raise ValueError("invalid pulse-width endpoint count")
        if (failing_pulse is not None and total_pulse is not None
                and failing_pulse > total_pulse):
            raise ValueError("invalid pulse-width endpoint count")
    except ValueError:
        # 数据行 token 不是数值(未知格式变体):显式标记格式不识别,不抛异常
        return _degraded_summary("unrecognized")

    if total_setup == 0 and total_hold == 0:
        return _degraded_summary("no_timing_data")
    return TimingSummary(
        wns=wns,
        tns=tns,
        whs=whs,
        ths=ths,
        failing_endpoints=failing_setup,
        total_endpoints=total_setup,
        timing_met=(
            wns >= 0 and whs >= 0 and tns >= 0 and ths >= 0
            and failing_setup == 0 and failing_hold == 0
            and all(value is None or value >= 0 for value in (wpws, tpws))
            and failing_pulse in (None, 0)
        ),
        hold_failing_endpoints=failing_hold,
        hold_total_endpoints=total_hold,
        wpws=wpws,
        tpws=tpws,
        pulse_width_failing_endpoints=failing_pulse,
        pulse_width_total_endpoints=total_pulse,
        parse_status="partial" if total_setup == 0 or total_hold == 0 else "ok",
    )


def _parse_paths(text: str) -> list[TimingPath]:
    """逐块解析 ``Slack (MET/VIOLATED)`` 路径信息。

    每个路径块以 ``Slack (MET)`` 或 ``Slack (VIOLATED)`` 行开头，
    后续字段由缩进的 ``Key: Value`` 行组成。Source / Destination
    可能跨越多行（续行以大量空格 + ``(`` 开头），需要拼接。
    """
    lines = text.splitlines()
    paths: list[TimingPath] = []

    i = 0
    while i < len(lines):
        m_slack = _SLACK_RE.search(lines[i])
        if not m_slack:
            i += 1
            continue

        # 解析当前路径块
        met = m_slack.group(1) == "MET"
        slack_ns = float(m_slack.group(2))

        source = ""
        destination = ""
        path_group = ""
        path_type = ""
        requirement_ns = 0.0
        data_delay_ns = 0.0

        # 从 Slack 行之后逐行扫描，直到遇到下一个 Slack 行或文件末尾
        j = i + 1
        while j < len(lines):
            line = lines[j]

            # 遇到下一个 Slack 块，停止
            if _ANY_SLACK_RE.match(line):
                break

            m_src = _SOURCE_RE.match(line)
            if m_src:
                source = m_src.group(1).strip()
                # 检查续行
                j += 1
                while j < len(lines) and _is_continuation(lines[j]):
                    j += 1
                continue

            m_dst = _DEST_RE.match(line)
            if m_dst:
                destination = m_dst.group(1).strip()
                # 检查续行
                j += 1
                while j < len(lines) and _is_continuation(lines[j]):
                    j += 1
                continue

            m_pg = _PATH_GROUP_RE.match(line)
            if m_pg:
                path_group = m_pg.group(1).strip()
                j += 1
                continue

            m_pt = _PATH_TYPE_RE.match(line)
            if m_pt:
                path_type = m_pt.group(1).strip()
                j += 1
                continue

            m_req = _REQUIREMENT_RE.match(line)
            if m_req:
                requirement_ns = float(m_req.group(1))
                j += 1
                continue

            m_dd = _DATA_DELAY_RE.match(line)
            if m_dd:
                data_delay_ns = float(m_dd.group(1))
                j += 1
                continue

            j += 1

        paths.append(
            TimingPath(
                slack_ns=slack_ns,
                met=met,
                source=source,
                destination=destination,
                path_group=path_group,
                path_type=path_type,
                requirement_ns=requirement_ns,
                data_delay_ns=data_delay_ns,
            )
        )

        # 移动到下一个 Slack 块的起始位置
        i = j

    return paths


def _is_continuation(line: str) -> bool:
    """判断是否为 Source/Destination 的续行。

    续行特征：大量前导空格后紧跟 ``(``，例如
    ``                            (rising edge-triggered ...)``
    """
    stripped = line.lstrip()
    return stripped.startswith("(") and len(line) - len(stripped) >= 10


# ====================================================================== #
#  公共 API
# ====================================================================== #


def parse_design_stage(raw: str) -> tuple[str, str, str]:
    """解析 QUERY_DESIGN_STAGE 脚本输出。

    返回 ``(stage, synth_status, impl_status)`` 三元组。
    若未匹配,返回 ``("unknown", "", "")``。
    """
    m = _STAGE_RE.search(raw)
    if m is None:
        return ("unknown", "", "")
    return (m.group(1).strip(), m.group(2).strip(), m.group(3).strip())


def derive_stage_warning(
    stage: str, synth_status: str, impl_status: str,
    synth_run: str = "synth_1", impl_run: str = "impl_1",
) -> tuple[str, str]:
    """根据设计阶段和 run 状态,生成用户友好的 (source_detail, stage_warning) 文案。

    规则:
    - post-route:最终数据,不加警告
    - post-place:布线前,提示数据可能不准
    - post-synth:估算,强警告不要当最终结果
    - 实现 run 是 ERROR 状态:特别说明失败原因,强警告
    """
    has_impl_error = "ERROR" in impl_status.upper()

    if has_impl_error and stage in ("post-synth", "post-place"):
        detail = f"{impl_run} 状态={impl_status},未完成布线;当前显示的是前置阶段的估算时序"
        warning = (
            f"注意: {impl_run} 失败,下面的时序是综合/布局后的估算,不等同于布线后的最终结果。"
            f"不要据此判断能否烧板,先修复 {impl_run} 错误。"
        )
        return (detail, warning)

    if stage == "post-route":
        return (f"{impl_run} 状态={impl_status}", "")

    if stage == "post-place":
        return (
            f"{impl_run} 状态={impl_status}",
            "注意: 尚未布线,时序数据是布局后估算,可能与 post-route 结果有差异。",
        )

    if stage == "post-synth":
        return (
            f"{synth_run} 状态={synth_status},{impl_run} 状态={impl_status or 'Not started'}",
            "注意: 仅有综合估算时序,未经布局布线。不要作为最终判据。",
        )

    return ("", "")


def parse_timing_summary(raw_text: str) -> TimingReport:
    """解析 ``report_timing_summary -return_string`` 的完整输出。

    参数:
        raw_text: Vivado 返回的原始多行文本。

    返回:
        TimingReport —— 包含 summary（TimingSummary）和 paths（TimingPath 列表）。

    空输入或无法识别的格式不会抛异常:summary.parse_status 会标为
    "unrecognized"(格式不识别)或 "no_timing_data"(摘要为 NA,常见于
    无时序约束的设计),数值全零、timing_met=False,不会伪装成 PASS。
    """
    summary = _parse_summary_table(raw_text)
    paths = _parse_paths(raw_text)
    return TimingReport(summary=summary, paths=paths)


def format_timing_report(report: TimingReport) -> str:
    """将 TimingReport 格式化为人类可读的摘要文本。

    重点高亮违例信息，方便 LLM 和用户快速判断时序状态。
    在报告开头明示数据来源阶段(post-synth/post-route),避免用户把估算时序
    误判为最终时序。
    """
    s = report.summary
    lines: list[str] = []

    # 总体状态(parse_status 非 ok 时绝不显示 PASS/FAIL —— 没数据不等于结论)
    if s.parse_status == "no_timing_data":
        status = "无时序数据 (设计无时序约束或无可分析路径)"
    elif s.parse_status != "ok":
        status = "未知 [DEGRADED] (时序报告格式不识别)"
    else:
        status = "PASS (已观察的时序检查满足)" if s.timing_met else "FAIL (时序违例)"
    lines.append(f"=== 时序分析摘要 === 状态: {status}")

    # Bug 2 修复:数据来源元信息(在 PASS/FAIL 旁边,用户不会漏看)
    if report.source_stage and report.source_stage != "unknown":
        stage_label = {
            "post-synth": "post-synth (综合后估算,非最终结果)",
            "post-place": "post-place (布局后估算,尚未布线)",
            "post-route": "post-route (布线后结果，非完整签核)",
        }.get(report.source_stage, report.source_stage)
        lines.append(f"数据来源: {stage_label}")
        if report.source_detail:
            lines.append(f"  详情: {report.source_detail}")
    if report.stage_warning:
        lines.append(f"[!] {report.stage_warning}")
    lines.append("")

    if s.parse_status == "no_timing_data":
        # NA 摘要:不打全零数值(会误导),解释真实原因 + 下一步
        lines.append("  report_timing_summary 摘要为 NA:设计没有时序约束,或没有可分析的端点。")
        lines.append("  如需时序分析,请先在 XDC 中添加 create_clock 等约束,再重跑综合/实现。")
    elif s.parse_status != "ok":
        lines.append(
            "  [DEGRADED] 未能解析 Design Timing Summary 表格,可能是 Vivado 版本格式差异。"
        )
        lines.append('  请用 run_tcl("report_timing_summary -return_string") 查看原始报告。')
    else:
        # Setup 指标
        lines.append(f"  Setup  WNS = {s.wns:+.3f} ns   TNS = {s.tns:.3f} ns")
        lines.append(f"         失败端点: {s.failing_endpoints} / {s.total_endpoints}")

        # Hold 指标
        lines.append(f"  Hold   WHS = {s.whs:+.3f} ns   THS = {s.ths:.3f} ns")
        if s.hold_failing_endpoints is not None:
            lines.append(
                f"         失败端点: {s.hold_failing_endpoints} / {s.hold_total_endpoints}"
            )
        if s.wpws is not None and s.tpws is not None:
            lines.append(f"  Pulse  WPWS = {s.wpws:+.3f} ns   TPWS = {s.tpws:.3f} ns")
        lines.append("")

        # 违例警告
        if s.wns < 0:
            lines.append(f"  [!] Setup 违例: WNS = {s.wns:.3f} ns，需优化关键路径。")
        if s.whs < 0:
            lines.append(f"  [!] Hold 违例: WHS = {s.whs:.3f} ns，需检查时钟偏斜。")

    # 路径详情
    if report.paths:
        lines.append("")
        lines.append(f"--- 关键路径 ({len(report.paths)} 条) ---")
        for idx, p in enumerate(report.paths, 1):
            flag = "MET" if p.met else "VIOLATED"
            lines.append(f"  [{idx}] Slack {p.slack_ns:+.3f} ns ({flag})")
            lines.append(f"      {p.source} -> {p.destination}")
            lines.append(f"      时钟域: {p.path_group}  类型: {p.path_type}")
            lines.append(
                f"      Requirement: {p.requirement_ns:.3f} ns"
                f"  Data Delay: {p.data_delay_ns:.3f} ns"
            )

    # 违例路径详情(仅在 timing_met=False 且查询成功时填充)
    if report.violating_paths:
        lines.append("")
        lines.append(f"--- 违例路径 Top {len(report.violating_paths)} ---")
        for idx, vp in enumerate(report.violating_paths, 1):
            tag, advice = analyze_path_pattern(vp, report.source_stage)
            cdc_hint = ""
            if vp.start_clock and vp.end_clock and vp.start_clock != vp.end_clock:
                cdc_hint = f"  [CDC: {vp.start_clock}→{vp.end_clock}]"
            lines.append(
                f"  [{idx}] {vp.type.upper()} slack {vp.slack:+.3f} ns"
                f"  [{tag}]{cdc_hint}"
            )
            lines.append(f"      起点: {vp.startpoint}")
            lines.append(f"      终点: {vp.endpoint}")
            lines.append(
                f"      延迟分解: logic {vp.logic_delay:.3f} ns  "
                f"route {vp.route_delay:.3f} ns  "
                f"skew {vp.clock_skew:+.3f} ns  levels={vp.levels}"
            )
            lines.append(f"      建议: {advice}")
    elif report.violating_paths_error:
        lines.append("")
        lines.append(f"(违例路径查询失败: {report.violating_paths_error})")

    return "\n".join(lines)
