"""设计健康检查：解析功耗、拥塞、层次资源三份报告，和资源占用合成一页结论。

只处理报告文本，不依赖 Vivado 进程。读不出来的项目一律写明没有读出来，
不当成没有问题，也不补数字。

报告格式的依据：
- 功耗：2019.1 和 2019.2 布线后的真实报告。
- 拥塞：没有拥塞时是 2019.1 的真实报告；有拥塞时只有 UG906 v2019.1 图 7-3 的文本截图。
- 层次资源：2019.1 和 2019.2 布线后的真实报告，UltraScale+ 多一列 URAM。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from vivado_mcp.analysis.util_parser import UtilizationReport, format_utilization_report

# UG949 v2019.1 表 5-4 的说明写着 "Congestion levels of 5 or higher often impact QoR and
# always lead to longer router runtime"。report_design_analysis 默认也只列 5 级以上的布线窗口。
CONGESTION_NOTICE_LEVEL = 5

# 结温离上限不到这么多度就提醒。Xilinx 没有规定这个数，是本工具取的，仅供参考。
TEMP_MARGIN_C = 10.0

# 占用和拥塞各阶段的可信程度不同，阶段名和 timing_evidence 的一致
_STAGE_TEXT = {
    "post-synth": "综合后，还没有布局布线。资源和功耗是估算值",
    "post-place": "布局后，还没有布线。功耗是估算值，拥塞是布局器的估计",
    "post-route": "布线后",
}
_UNKNOWN_STAGE = "没有读出来，无法确认这些数字是不是布线后的结果"


def congestion_meaning(level: int) -> str:
    """拥塞等级的含义，来自 UG949 v2019.1 表 5-4（边长是 2 的 level 次方个 CLB）。"""
    if level <= 2:
        text = "没有影响"
    elif level <= 4:
        text = "轻度，可能影响时序"
    elif level == 5:
        text = "中度，很可能影响时序"
    elif level == 6:
        text = "高度，布线困难"
    else:
        text = "极高，很可能布不通"
    size = 2 ** level
    return f"{size}x{size} 的区域，{text}"


# ============================================================== #
#  数据结构
# ============================================================== #


@dataclass(frozen=True)
class PowerComponent:
    """片上功耗的一类，如 Block RAM、I/O。"""
    name: str
    watts: float
    text: str  # 报告原文，"<0.001" 不能写成 0.001


@dataclass
class PowerReport:
    """report_power 的摘要。None 表示没有读出来。"""
    total: float | None = None
    dynamic: float | None = None
    static: float | None = None
    junction: float | None = None
    ambient: float | None = None
    max_ambient: float | None = None
    theta_ja: float | None = None
    confidence: str = ""
    activity_file: str = ""  # 报告原文，"---" 表示没有读入仿真翻转率
    temp_exceeded: bool = False  # 报告自己写了 Junction temp exceeded!
    weak_inputs: list[str] = field(default_factory=list)  # 拉低可信度的输入及原因
    components: list[PowerComponent] = field(default_factory=list)
    parse_error: str = ""

    @property
    def junction_limit(self) -> float | None:
        """结温上限。报告不直接写，用 Max Ambient 反推；不能确定时返回 None。

        UG907：结温 = 环境温度 + 总功耗 × θJA。Max Ambient 是结温正好到上限时的环境温度，
        所以上限 = Max Ambient + (结温 - 环境温度)。四份商业级真实报告都算出 85.0。
        用户手动指定结温，或报告已经写超温时，这个式子不成立，要先核对。
        """
        if self.temp_exceeded:
            return None
        values = (self.total, self.junction, self.ambient, self.max_ambient, self.theta_ja)
        if any(v is None for v in values):
            return None
        total, junction, ambient, max_ambient, theta_ja = values
        # θJA 只写到一位小数，误差随功耗变大
        if abs(junction - (ambient + total * theta_ja)) > total * 0.05 + 0.2:
            return None
        return round(max_ambient + junction - ambient, 1)


@dataclass(frozen=True)
class CongestionWindow:
    """一个拥塞区域。"""
    source: str     # 布局 / 布线 / 报告里的表名
    direction: str
    kind: str       # Global / Long / Short，布局的表没有这一列
    level: int
    window: str     # 左下角和右上角的 CLB
    cells: str


@dataclass
class CongestionReport:
    """report_design_analysis -congestion 的结果。"""
    windows: list[CongestionWindow] = field(default_factory=list)
    tables: list[str] = field(default_factory=list)  # 认出来的表：布局、布线
    note: str = ""  # 报告自己写的“没有找到拥塞”，照抄
    parse_error: str = ""

    @property
    def worst(self) -> CongestionWindow | None:
        return max(self.windows, key=lambda w: w.level, default=None)


@dataclass(frozen=True)
class ModuleUsage:
    """层次资源报告的一行。"""
    name: str    # 从顶层下一级开始的路径
    module: str
    depth: int
    counts: dict[str, float]


@dataclass
class ModuleReport:
    """最占资源的模块。"""
    parent: str = ""  # 这些模块属于哪一层
    parent_luts: float = 0
    modules: list[ModuleUsage] = field(default_factory=list)
    parse_error: str = ""


# ============================================================== #
#  解析
# ============================================================== #


def _raw_cells(line: str) -> list[str] | None:
    """拆开 ``| a | b |``，保留单元格里的空格：缩进表示层级。不是表格行时返回 None。"""
    s = line.strip()
    if len(s) < 2 or not (s.startswith("|") and s.endswith("|")):
        return None
    return s[1:-1].split("|")


def _number(cell: str) -> float | None:
    """读单元格开头的数字，后面可以跟说明文字；``<0.001`` 取上限。"""
    m = re.match(r"\s*<?\s*(-?\d+(?:\.\d+)?)(?![\w.])", cell)
    return float(m.group(1)) if m else None


def _title(line: str) -> str:
    """``1.1 On-Chip Components`` 这样的章节标题，不是标题时返回空字符串。"""
    m = re.match(r"\s*\d+(?:\.\d+)*\.?\s+([A-Za-z].*?)\s*$", line)
    return m.group(1) if m else ""


_POWER_FIELDS = {
    "total on-chip power (w)": "total",
    "dynamic (w)": "dynamic",
    "device static (w)": "static",
    "junction temperature (c)": "junction",
    "ambient temp (c)": "ambient",
    "max ambient (c)": "max_ambient",
    "effective tja (c/w)": "theta_ja",
}


def parse_power(raw_text: str) -> PowerReport:
    """解析 report_power 的摘要、片上分类和可信度说明。"""
    report = PowerReport()
    seen: set[str] = set()
    table = ""  # 当前表格：components / confidence
    for line in raw_text.splitlines():
        raw = _raw_cells(line)
        if raw is None:
            # 只有下一个章节标题才结束一张表，空行不算
            if _title(line):
                table = ""
            continue
        cells = [c.strip() for c in raw]
        key = cells[0].lower()
        if "Power (W)" in cells and key == "on-chip":
            table, power_col = "components", cells.index("Power (W)")
            continue
        if key == "user input data" and "Confidence" in cells:
            table, conf_col = "confidence", cells.index("Confidence")
            continue

        if table == "components":
            # 缩进的是子项，已经算在上一级里
            indented = len(raw[0]) - len(raw[0].lstrip()) > 1
            if indented or key in ("static power", "total") or len(cells) <= power_col:
                continue
            watts = _number(cells[power_col])
            if cells[0] and watts is not None:
                report.components.append(PowerComponent(cells[0], watts, cells[power_col]))
        elif table == "confidence":
            if len(cells) > conf_col and cells[conf_col].lower() in ("low", "medium"):
                details = cells[conf_col + 1] if len(cells) > conf_col + 1 else ""
                if not key.startswith("overall"):
                    report.weak_inputs.append(f"{cells[0]}: {details or cells[conf_col]}")
        elif len(cells) >= 2 and key not in seen:
            # 摘要和环境表都是“名称 | 值”；同名只认第一次出现的
            if key in _POWER_FIELDS:
                seen.add(key)
                setattr(report, _POWER_FIELDS[key], _number(cells[1]))
                if "exceeded" in cells[1].lower():
                    report.temp_exceeded = True
            elif key == "confidence level":
                seen.add(key)
                report.confidence = cells[1]
            elif key == "simulation activity file":
                seen.add(key)
                report.activity_file = cells[1]

    report.components.sort(key=lambda c: c.watts, reverse=True)
    missing = [
        label for label, value in (
            ("总功耗", report.total), ("动态功耗", report.dynamic), ("静态功耗", report.static),
            ("结温", report.junction), ("环境温度", report.ambient),
            ("可信度", report.confidence or None), ("分类功耗", report.components or None),
        ) if value is None
    ]
    if missing:
        report.parse_error = f"没有读出来: {'、'.join(missing)}"
    return report


def _congestion_source(title: str) -> str:
    low = title.lower()
    if "rout" in low:
        return "布线"
    return "布局" if "plac" in low else title


def parse_congestion(raw_text: str) -> CongestionReport:
    """解析拥塞表。表头按列名定位，布局和布线两张表的列不同。

    没有任何表时不能说没有拥塞：UG906 说明没有达到最低等级的窗口时不输出，
    而布局布线不在当前会话里运行时，也可能没有这些表。
    """
    report = CongestionReport()
    source = ""
    header: list[str] | None = None
    unreadable = 0
    for line in raw_text.splitlines():
        raw = _raw_cells(line)
        if raw is None:
            title = _title(line)
            if title:
                source = _congestion_source(title) if "congestion" in title.lower() else ""
                header = None
            elif re.match(r"\W*No\b.*congest.*\b(above|over|greater)\b.*level", line, re.I):
                report.note = line.strip().lstrip("* ")
            continue
        cells = [c.strip() for c in raw]
        lowered = [c.lower() for c in cells]
        if "direction" in lowered:
            header = [{"congestion level": "level", "congestion window": "window"}.get(c, c)
                      for c in lowered]
            if "level" not in header:
                header = None
                unreadable += 1
            elif (source or "拥塞") not in report.tables:
                report.tables.append(source or "拥塞")
            continue
        if header is None:
            continue
        row = dict(zip(header, cells, strict=False))
        level = _number(row.get("level", ""))
        # 等级只有 0 到 8；别的数字说明列没有对上
        if level is None or level != int(level) or not 0 <= level <= 8:
            unreadable += 1
            continue
        report.windows.append(CongestionWindow(
            source=source or "拥塞", direction=row["direction"], kind=row.get("type", ""),
            level=int(level), window=row.get("window", ""), cells=row.get("cell names", ""),
        ))

    if unreadable:
        report.parse_error = f"拥塞表有 {unreadable} 处没有读出来，可能漏掉更严重的区域"
    elif not report.windows and not report.note:
        report.parse_error = (
            "报告里没有拥塞数据。可能是没有达到 5 级的区域，也可能是布局布线不在当前会话里运行，"
            "所以不能据此认为没有拥塞。可以在 impl run 的 runme.log 里搜索 "
            "Initial Estimated Congestion"
        )
    return report


# 只有一个大模块的外壳没有参考价值，它占到这个比例就改看里面的模块
_WRAPPER_SHARE = 0.9
_MODULE_COLUMNS = ("Total LUTs", "FFs", "RAMB36", "RAMB18", "URAM", "DSP48 Blocks", "DSP Blocks")


def parse_modules(raw_text: str, limit: int = 5) -> ModuleReport:
    """从 report_utilization -hierarchical 里取 LUT 最多的几个模块。

    父模块的数字包含子模块，所以只比较同一层的模块。
    """
    rows: list[ModuleUsage] = []
    path: list[str] = []
    header: list[str] | None = None
    for line in raw_text.splitlines():
        raw = _raw_cells(line)
        if raw is None:
            continue
        cells = [c.strip() for c in raw]
        if "Instance" in cells and "Total LUTs" in cells:
            header = cells
            continue
        if header is None or len(cells) < len(header):
            continue
        row = dict(zip(header, cells, strict=False))
        name = row["Instance"]
        # 括号里的是这一层自己的逻辑，不含子模块
        if not name or name.startswith("("):
            continue
        cell = raw[header.index("Instance")]
        depth = max(len(cell) - len(cell.lstrip()) - 1, 0) // 2
        counts = {c: n for c in _MODULE_COLUMNS
                  if c in row and (n := _number(row[c])) is not None}
        if "Total LUTs" not in counts:
            return ModuleReport(parse_error=f"模块 {name} 的 LUT 数没有读出来")
        path[depth:] = [name]
        rows.append(ModuleUsage("/".join(path[1:]) or name, row.get("Module", ""), depth, counts))

    if not rows:
        return ModuleReport(parse_error="层次资源报告的格式不认识，没有读出来")

    def children(index: int) -> list[int]:
        found = []
        for i in range(index + 1, len(rows)):
            if rows[i].depth <= rows[index].depth:
                break
            if rows[i].depth == rows[index].depth + 1:
                found.append(i)
        return found

    top = 0
    while True:
        below = children(top)
        if not below:
            break
        biggest = max(below, key=lambda i: rows[i].counts["Total LUTs"])
        total = rows[top].counts["Total LUTs"]
        if (rows[biggest].counts["Total LUTs"] < total * _WRAPPER_SHARE or not total
                or not children(biggest)):
            break
        top = biggest
    modules = sorted((rows[i] for i in below),
                     key=lambda r: r.counts["Total LUTs"], reverse=True)[:limit]
    return ModuleReport(rows[top].name, rows[top].counts["Total LUTs"], modules)


# ============================================================== #
#  合成一页
# ============================================================== #


@dataclass
class DesignHealth:
    """各项结果。某一项没有查到时，对象为 None，原因写在 errors 里。"""
    stage: str = "unknown"
    open_run: str = ""
    stale: str = ""
    util: UtilizationReport | None = None
    power: PowerReport | None = None
    congestion: CongestionReport | None = None
    modules: ModuleReport | None = None
    errors: dict[str, str] = field(default_factory=dict)  # util / power / congestion / modules


def _findings(h: DesignHealth) -> tuple[list[str], list[str]]:
    """返回需要注意的问题，以及没有读全的项目。"""
    problems: list[str] = []
    unread: list[str] = []

    if h.util is None or not h.util.resources or h.util.parse_error:
        unread.append("资源")
    if h.util:
        for tight, word in ((True, "超过 90%"), (False, "超过 70%")):
            found = [r for r in h.util.resources if (r.is_critical if tight else r.is_warning)]
            found.sort(key=lambda r: r.percent, reverse=True)
            if found:
                names = "、".join(f"{r.name} {r.percent:g}%" for r in found[:3])
                more = f" 等 {len(found)} 项" if len(found) > 3 else ""
                problems.append(f"资源占用{word}（{names}{more}）")

    if h.power is None or h.power.total is None:
        unread.append("功耗")
    if h.power is None or (h.power.junction is None and not h.power.temp_exceeded):
        unread.append("结温")
    elif h.power.temp_exceeded:
        problems.append("报告写明结温超过器件上限")
    elif (limit := h.power.junction_limit) is None:
        unread.append("结温上限")
    elif h.power.junction >= limit:
        problems.append(f"结温 {h.power.junction:g}°C 达到或超过上限 {limit:g}°C")
    elif limit - h.power.junction < TEMP_MARGIN_C:
        problems.append(f"结温 {h.power.junction:g}°C 接近上限 {limit:g}°C")

    if h.stage != "post-synth":
        if h.congestion is None or h.congestion.parse_error:
            unread.append("拥塞")
        worst = h.congestion.worst if h.congestion else None
        if worst and worst.level >= CONGESTION_NOTICE_LEVEL:
            problems.append(f"{worst.source}拥塞最高 {worst.level} 级")
    return problems, unread


def _conclusion(h: DesignHealth) -> list[str]:
    problems, unread = _findings(h)
    missing = f"{'、'.join(unread)}没有读全，不能算作没有问题" if unread else ""
    if problems:
        first = f"结论: 需要注意 {len(problems)} 项: {'；'.join(problems)}。"
        if missing:
            first += f"另外{missing}。"
    elif not (h.util and h.util.resources) and not (
            h.power and (h.power.total is not None or h.power.junction is not None)) and not (
            h.congestion and h.congestion.windows):
        first = "结论: 几项都没有读出来，无法判断。"
    elif missing:
        first = f"结论: 读到的数字没有发现问题，但{missing}。"
    elif h.stage == "post-synth":
        first = "结论: 资源和结温没有发现问题，拥塞要等布局布线后才能查。"
    else:
        first = "结论: 资源、结温和拥塞都没有发现问题。"
    second = f"设计阶段: {_STAGE_TEXT.get(h.stage, _UNKNOWN_STAGE)}。"
    if h.open_run:
        second = f"打开的是 {h.open_run}。{second}"
    if h.power and h.power.confidence.lower() == "low":
        second += "功耗和结温只是估算，可信度为 Low。"
    lines = [first, second]
    if h.stale:
        lines.append(f"[!] {h.stale}")
    return lines


def _power_lines(h: DesignHealth) -> list[str]:
    p = h.power
    if p is None:
        return [f"  没有读出来: {h.errors.get('power', '原因未知')}"]

    def show(value: float | None, unit: str) -> str:
        return "没有读出来" if value is None else f"{value:g} {unit}"

    lines = [
        f"  总功耗 {show(p.total, 'W')}（动态 {show(p.dynamic, 'W')}，静态 {show(p.static, 'W')}）",
        f"  结温 {show(p.junction, '°C')}，环境温度 {show(p.ambient, '°C')}",
    ]
    limit = p.junction_limit
    if p.temp_exceeded:
        lines.append("  [!] 报告写明 Junction temp exceeded: 按现在的散热条件，结温超过器件上限")
    elif limit is None:
        lines.append("  结温上限没有读出来，没有判断结温是否安全")
    elif p.junction is not None:
        lines.append(f"  结温上限 {limit:g} °C（由报告的 Max Ambient 推算），"
                     f"还差 {limit - p.junction:.1f} °C")
    if p.components:
        top = []
        for c in p.components[:4]:
            share = f"（{c.watts / p.total:.0%}）" if p.total and not c.text.startswith("<") else ""
            top.append(f"{c.name} {c.text} W{share}")
        lines.append(f"  动态功耗最多的几类: {'，'.join(top)}。百分比是占总功耗的比例")
    if p.confidence.lower() == "low":
        lines.append("  可信度 Low: 以上只是估算，实际功耗和结温可能差很多")
    elif p.confidence:
        lines.append(f"  可信度 {p.confidence}")
    if p.confidence.lower() in ("low", "medium"):
        if p.activity_file.strip("- ") == "":
            lines.append("    常见原因是没有仿真翻转率，这份报告没有读入仿真翻转率文件"
                         if p.activity_file else "    常见原因是没有仿真翻转率")
        lines.extend(f"    报告给出的原因: {reason}" for reason in p.weak_inputs)
    if p.parse_error:
        lines.append(f"  [DEGRADED] {p.parse_error}")
    return lines


def _congestion_lines(h: DesignHealth) -> list[str]:
    if h.stage == "post-synth":
        return ["  还没有布局布线，没有这项数据"]
    c = h.congestion
    if c is None:
        return [f"  没有读出来: {h.errors.get('congestion', '原因未知')}"]
    lines = []
    if worst := c.worst:
        lines.append(f"  最高 {worst.level} 级: {congestion_meaning(worst.level)}"
                     f"（等级说明来自 UG949，{CONGESTION_NOTICE_LEVEL} 级以上值得注意）")
        for w in sorted(c.windows, key=lambda w: w.level, reverse=True)[:4]:
            kind = f" {w.kind}" if w.kind else ""
            cells = f"，主要模块 {w.cells}" if w.cells else ""
            lines.append(f"  {w.source} {w.direction}{kind} {w.level} 级 "
                         f"{w.window or '位置没有读出来'}{cells}")
        if len(c.windows) > 4:
            lines.append(f"  另外还有 {len(c.windows) - 4} 个区域，等级不高于以上几个")
        if h.stage == "post-route" and "布线" not in c.tables:
            lines.append("  报告没有列出布线的拥塞表，以上是布局器的估计。"
                         "没有达到 5 级的区域，或布线不在当前会话里运行时，都可能没有这张表")
    if c.note:
        lines.append(f"  报告原文: {c.note}")
    if c.parse_error:
        lines.append(f"  [DEGRADED] {c.parse_error}")
    return lines


def _module_lines(h: DesignHealth) -> list[str]:
    m = h.modules
    if m is None or m.parse_error:
        reason = m.parse_error if m else h.errors.get("modules", "原因未知")
        return [f"  没有读出来: {reason}"]
    if not m.modules:
        return ["  报告里只有顶层，没有子模块。综合时层次可能已经被展平"]
    lines = [f"  {m.parent} 里 LUT 最多的模块（共 {m.parent_luts:g} 个 LUT，按同一层比较）"]
    for mod in m.modules:
        share = f"（{mod.counts['Total LUTs'] / m.parent_luts:.0%}）" if m.parent_luts else ""
        rest = "，".join(f"{name.removesuffix(' Blocks')} {n:g}" for name, n in mod.counts.items()
                        if name != "Total LUTs" and n)
        lines.append(f"  {mod.name}: LUT {mod.counts['Total LUTs']:g}{share}"
                     + (f"，{rest}" if rest else ""))
    return lines


def format_design_health(h: DesignHealth, detail: bool = False) -> str:
    """先写结论，再写各项数字。"""
    util = (format_utilization_report(h.util, detail=detail) if h.util
            else f"=== 资源占用摘要 ===\n  没有读出来: {h.errors.get('util', '原因未知')}")
    return "\n".join([
        *_conclusion(h),
        "", "=== 功耗和温度 ===", *_power_lines(h),
        "", "=== 布线拥塞 ===", *_congestion_lines(h),
        "", "=== 最占资源的模块 ===", *_module_lines(h),
        "", util,
        "", "这里没有检查时序，请用 get_timing_report。",
    ])
