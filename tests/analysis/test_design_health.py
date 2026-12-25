"""design_health 单元测试。

样例来源：
- power_routed_2019.txt：公开的 Vivado 2019.2 布线后真实报告，去掉了主机名、工程名和层次明细。
- congestion_ug906_2019_1.txt：照 UG906 v2019.1 图 7-3 的文本截图录入，没有真实报告核对。
- utilization_hierarchical_2019.txt：公开的 Vivado 2019.2 真实报告，删去了几行。
"""

import re
from pathlib import Path

import pytest

from vivado_mcp.analysis.design_health import (
    DesignHealth,
    PowerReport,
    congestion_meaning,
    format_design_health,
    parse_congestion,
    parse_modules,
    parse_power,
)
from vivado_mcp.analysis.util_parser import parse_utilization

_FIXTURES = Path(__file__).parent.parent / "fixtures"


def _load(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


POWER = _load("power_routed_2019.txt")
CONGESTION = _load("congestion_ug906_2019_1.txt")
MODULES = _load("utilization_hierarchical_2019.txt")
UTIL = _load("sample_report_utilization.txt")


def _health(**changes) -> DesignHealth:
    values = {
        "stage": "post-route", "util": parse_utilization(UTIL), "power": parse_power(POWER),
        "congestion": parse_congestion(CONGESTION), "modules": parse_modules(MODULES),
    }
    return DesignHealth(**(values | changes))


def _conclusion(h: DesignHealth) -> str:
    return format_design_health(h).splitlines()[0]


def _set_field(name: str, value: str) -> str:
    """改掉摘要表里的一个值。"""
    text, count = re.subn(rf"(\| {re.escape(name)}\s*\|)[^|]*\|", rf"\1 {value} |", POWER, count=1)
    assert count == 1
    return text


# ------------------------------ 功耗 ------------------------------ #


def test_power_summary():
    p = parse_power(POWER)
    assert (p.total, p.dynamic, p.static) == (6.506, 6.247, 0.259)
    assert (p.junction, p.ambient, p.max_ambient) == (36.6, 25.0, 73.4)
    assert p.confidence == "Low"
    assert p.parse_error == ""
    # Slice Logic 的子项、Static Power 和 Total 不参与排名
    assert [c.name for c in p.components[:3]] == ["GTX", "Block RAM", "I/O"]
    assert not {"LUT as Logic", "Static Power", "Total"} & {c.name for c in p.components}
    assert len(p.weak_inputs) == 2
    assert "More than 75% of inputs" in p.weak_inputs[0]


def test_power_tolerates_layout_changes():
    """列宽、空行和多出来的列不影响结果。"""
    wide = re.sub(r"\|$", "| extra |", POWER.replace(" |", "      |"), flags=re.M)
    spaced = wide.replace("\n|", "\n\n|")
    a, b = parse_power(POWER), parse_power(spaced)
    assert (b.total, b.junction, b.ambient, b.confidence) == (
        a.total, a.junction, a.ambient, a.confidence)
    assert [(c.name, c.watts) for c in b.components] == [(c.name, c.watts) for c in a.components]


def test_junction_limit_from_max_ambient():
    assert parse_power(POWER).junction_limit == 85.0


@pytest.mark.parametrize("name,value", [
    ("Max Ambient (C)", "NA"),
    ("Effective TJA (C/W)", "NA"),
    ("Junction Temperature (C)", "60.0"),  # 用户手动指定的结温，和功耗对不上
])
def test_junction_limit_unknown_is_not_judged(name, value):
    p = parse_power(_set_field(name, value))
    assert p.junction_limit is None
    out = format_design_health(_health(power=p))
    assert "没有判断结温是否安全" in out
    assert "结温上限没有读全" in out


def test_junction_near_and_over_limit():
    near = PowerReport(total=10, dynamic=9, static=1, junction=80, ambient=25, max_ambient=30,
                       theta_ja=5.5, confidence="High")
    assert "结温 80°C 接近上限 85°C" in _conclusion(_health(power=near))
    over = PowerReport(total=12, dynamic=11, static=1, junction=91, ambient=25, max_ambient=19,
                       theta_ja=5.5, confidence="High")
    assert "结温 91°C 达到或超过上限 85°C" in _conclusion(_health(power=over))


def test_report_says_junction_exceeded():
    p = parse_power(_set_field("Total On-Chip Power (W)", "38.9 (Junction temp exceeded!)"))
    assert p.total == 38.9
    assert p.temp_exceeded
    assert "报告写明结温超过器件上限" in _conclusion(_health(power=p))


def test_low_confidence_is_called_an_estimate():
    out = format_design_health(_health())
    assert "可信度为 Low" in out.splitlines()[1]
    assert "只是估算" in out
    assert "没有读入仿真翻转率文件" in out
    assert "I/O nodes activity" in out
    high = format_design_health(_health(power=parse_power(
        _set_field("Confidence Level", "High"))))
    assert "只是估算" not in high


def test_small_power_keeps_less_than_sign():
    p = parse_power(POWER.replace("     4.496 |", "    <0.001 |"))
    gtx = next(c for c in p.components if c.name == "GTX")
    assert gtx.text == "<0.001"
    only = PowerReport(total=0.07, components=[gtx])
    out = format_design_health(_health(power=only))
    assert "GTX <0.001 W" in out
    assert "GTX <0.001 W（" not in out


@pytest.mark.parametrize("text", ["", "完全不是功耗报告", "| Foo | Bar |\n| 1 | 2 |"])
def test_unknown_power_format_has_no_numbers(text):
    p = parse_power(text)
    assert p.total is None and p.junction is None and not p.components
    assert "没有读出来" in p.parse_error
    out = format_design_health(_health(power=p))
    assert "总功耗 没有读出来" in out
    assert "功耗、结温没有读全" in out.splitlines()[0]


def test_missing_power_row_is_named():
    p = parse_power(_set_field("Junction Temperature (C)", "---"))
    assert p.total == 6.506
    assert p.parse_error == "没有读出来: 结温"


# ------------------------------ 拥塞 ------------------------------ #


def test_congestion_reads_both_tables():
    c = parse_congestion(CONGESTION)
    assert c.parse_error == ""
    assert c.tables == ["布局", "布线"]
    assert len(c.windows) == 8
    first, routed = c.windows[0], c.windows[4]
    assert (first.source, first.direction, first.kind, first.level) == ("布局", "North", "", 5)
    assert (routed.source, routed.kind, routed.level) == ("布线", "Global", 5)
    assert c.worst.level == 6
    assert c.worst.window == "(CLEM_X39Y618,CLEM_X70Y729)"
    assert c.worst.cells == "core_top/crc_top9(59%)"


def test_no_congestion_in_a_real_report():
    """2019.1 布线后的真实报告:两张表只有表头,布线那张后面有一句说明。"""
    c = parse_congestion(
        "1. Placer Final Level Congestion Reporting\n---\n"
        "+---+\n| Direction | Level | Congestion | Window | Cell Names |\n+---+\n+---+\n\n"
        "2. Initial Estimated Router Congestion Reporting\n---\n"
        "+---+\n| Direction | Type | Level | Percentage Tiles | Window | Cell Names |\n+---+\n"
        "* No effective congestion windows are found above level 5\n\n"
        "3. SLR Net Crossing Reporting\n---\n"
        "| Cell Names | Number of Nets crossing SLR |\n* The current part is not an SSI device\n")
    assert c.tables == ["布局", "布线"] and not c.windows and not c.parse_error
    assert c.note == "No effective congestion windows are found above level 5"


def test_congestion_older_titles_and_extra_columns():
    text = (CONGESTION.replace("Placer Final Level Congestion Reporting",
                               "Placed Maximum Level Congestion Reporting")
            .replace("Router Initial Congestion", "Initial Estimated Router Congestion Reporting")
            .replace("| Direction |", "| New | Direction |"))
    text = re.sub(r"^\| (North|South|East|West) ", r"| x | \1 ", text, flags=re.M)
    c = parse_congestion(text.replace("\n|", "\n\n|"))
    assert c.tables == ["布局", "布线"]
    assert c.worst.level == 6 and c.worst.direction == "North"


def test_congestion_verdict_and_meaning():
    out = format_design_health(_health())
    assert "布线拥塞最高 6 级" in out.splitlines()[0]
    assert "64x64" in out and "UG949" in out
    assert "(CLEM_X39Y618,CLEM_X70Y729)" in out
    assert "32x32" in congestion_meaning(5) and "很可能影响时序" in congestion_meaning(5)


def test_congestion_below_five_is_not_flagged():
    placer = CONGESTION.split("2. Router Initial Congestion\n---")[0]
    c = parse_congestion(re.sub(r"\|     5 \|", "|     4 |", placer))
    assert c.worst.level == 4
    out = format_design_health(_health(congestion=c))
    assert "没有发现问题" in out.splitlines()[0]
    assert "报告没有列出布线的拥塞表" in out


@pytest.mark.parametrize("text", [
    "", "Report Design Analysis\n", "1. SLR Net Crossing Reporting\n| Cell | Nets |\n| a | 9 |",
])
def test_no_congestion_table_is_not_no_congestion(text):
    c = parse_congestion(text)
    assert not c.windows
    assert "不能据此认为没有拥塞" in c.parse_error
    assert "拥塞没有读全，不能算作没有问题" in _conclusion(_health(congestion=c))


def test_unreadable_congestion_level_is_reported():
    c = parse_congestion(CONGESTION.replace("| Long   |     6 |", "| Long   |     ? |"))
    assert "3 处没有读出来" in c.parse_error
    assert c.worst.level == 5
    first = _conclusion(_health(congestion=c))
    assert "最高 5 级" in first and "拥塞没有读全" in first


def test_congestion_header_without_level():
    c = parse_congestion(CONGESTION.replace("Level |", "Grade |"))
    assert not c.windows
    assert "没有读出来" in c.parse_error


def test_report_own_no_congestion_sentence_is_quoted():
    line = "* No congestion windows are found above level 5"
    c = parse_congestion(f"1. Router Initial Congestion\n---\n\n{line}\n")
    assert c.parse_error == ""
    assert line.lstrip("* ") in format_design_health(_health(congestion=c))


# ------------------------------ 模块 ------------------------------ #


def test_modules_look_inside_the_wrapper():
    """top_level 有九成多的 LUT 在 i_riscv_cpu 里，要列它里面的模块。"""
    m = parse_modules(MODULES)
    assert m.parent == "i_riscv_cpu"
    assert [x.name.split("/")[-1] for x in m.modules[:2]] == ["i_program_counter", "i_station_alu"]
    assert m.modules[0].counts["Total LUTs"] == 185
    assert not any("(" in x.name for x in m.modules)


def test_modules_same_level_when_no_wrapper():
    m = parse_modules(MODULES.replace("|        752 |", "|        400 |"))
    assert m.parent == "top_level"
    assert [x.name for x in m.modules] == ["i_riscv_cpu", "i_ram", "i_program_memory"]


def test_modules_ultrascale_columns():
    """UltraScale+ 多一列 URAM，版式来自一份公开的真实报告。"""
    text = """\
|  Instance  | Module | Total LUTs | Logic LUTs | FFs | RAMB36 | RAMB18 | URAM | DSP48 Blocks |
| top        |  (top) |        100 |        100 |  10 |      0 |      0 |    3 |            2 |
|   (top)    |  (top) |          5 |          5 |   0 |      0 |      0 |    0 |            0 |
|   u_a      |      a |         60 |         60 |   9 |      0 |      0 |    3 |            2 |
|   u_b      |      b |         35 |         35 |   1 |      0 |      0 |    0 |            0 |
"""
    out = format_design_health(_health(modules=parse_modules(text)))
    assert "u_a: LUT 60（60%），FFs 9，URAM 3，DSP48 2" in out


def test_modules_flattened_and_unknown():
    flat = "| Instance | Module | Total LUTs |\n| top | (top) | 10 |\n"
    assert "没有子模块" in format_design_health(_health(modules=parse_modules(flat)))
    assert "没有读出来" in parse_modules("| a | b |").parse_error
    bad = MODULES.replace("|        752 |", "|        ??? |")
    assert "i_riscv_cpu" in parse_modules(bad).parse_error


# ------------------------------ 整页 ------------------------------ #


def test_conclusion_comes_first_and_util_is_kept():
    lines = format_design_health(_health(open_run="impl_1")).splitlines()
    assert lines[0].startswith("结论: ")
    assert lines[1].startswith("打开的是 impl_1。设计阶段: 布线后")
    assert any("Slice LUTs" in line for line in lines)


def test_healthy_design():
    calm = parse_congestion(re.sub(r"\|     [56] \|", "|     2 |", CONGESTION))
    assert _conclusion(_health(congestion=calm)) == "结论: 资源、结温和拥塞都没有发现问题。"


def test_critical_utilization_in_conclusion():
    util = parse_utilization(UTIL.replace("|  6.92 |", "| 95.10 |"))
    assert "资源占用超过 90%（Slice LUTs 95.1%）" in _conclusion(_health(util=util))


def test_synthesized_design_has_no_congestion():
    out = format_design_health(_health(stage="post-synth", congestion=None))
    assert "拥塞要等布局布线后才能查" in out.splitlines()[0]
    assert "综合后" in out.splitlines()[1]
    assert "还没有布局布线，没有这项数据" in out


def test_nothing_readable():
    h = DesignHealth(errors={k: "坏了" for k in ("util", "power", "congestion", "modules")})
    out = format_design_health(h)
    assert out.startswith("结论: 几项都没有读出来，无法判断。")
    assert "没有发现问题" not in out
    assert "无法确认这些数字是不是布线后的结果" in out
    assert out.count("没有读出来: 坏了") == 4
