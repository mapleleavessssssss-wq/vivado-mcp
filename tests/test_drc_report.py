"""就绪检查和提交前总结里的 DRC / methodology 结果。查询脚本由真实的 Tcl 执行。"""

import os

import pytest

from tests.test_run_freshness import HOLD_FAIL, _commit, _ready, vivado  # noqa: F401
from vivado_mcp.analysis.drc_report import _RULES, parse_check_reports

NSTD = ("NSTD-1", "Critical Warning", "Unspecified I/O Standard", 2)
ERROR = ("RTSTAT-1", "Error", "Unrouted net", 1)
OTHER = ("LUTLP-1", "Critical Warning", "Combinatorial Loop Alert", 1)
NOTE = ("RTSTAT-10", "Warning", "No routable loads", 7)
TIMING_6 = ("TIMING-6", "Critical Warning", "No common primary clock between related clocks", 3)


def _report(*rules, title="DRC", total=None) -> str:
    table = "\n".join(f"| {r} | {s} | {t} | {n} |" for r, s, t, n in rules)
    total = sum(r[3] for r in rules) if total is None else total
    return f"""Copyright 1986-2019 Xilinx, Inc. All Rights Reserved.
| Tool Version : Vivado v.2019.1
| Design       : top

Report {title}

Table of Contents
-----------------
1. REPORT SUMMARY
2. REPORT DETAILS

1. REPORT SUMMARY
-----------------
             Max violations: <unlimited>
             Violations found: {total}
+------+----------+-------------+------------+
| Rule | Severity | Description | Violations |
+------+----------+-------------+------------+
{table}
+------+----------+-------------+------------+

2. REPORT DETAILS
-----------------
| FAKE-1 | Error | 详情里的内容不能当成汇总表 | 9 |
"""


@pytest.fixture
def run_dir(tmp_path):
    """返回一个函数:往 impl_1 目录写文件。at 是修改时间,布线结果固定为 1000。"""
    folder = tmp_path / "impl_1"
    folder.mkdir()

    def write(name, text="", at=2000):
        path = folder / name
        path.write_text(text, encoding="utf-8")
        os.utime(path, (at, at))
        return path

    write("top_routed.dcp", at=1000)
    return write


def _clean(write):
    write("top_drc_routed.rpt", _report())
    write("top_methodology_drc_routed.rpt", _report(title="Methodology"))


def _verdict(text: str) -> str:
    return text.splitlines()[0]


async def test_clean_reports_are_ready(vivado, run_dir):  # noqa: F811
    _clean(run_dir)
    text = await _ready(vivado())
    assert "READY" in _verdict(text)
    assert "\nDRC: Error 0, Critical Warning 0\n" in text
    assert "\nMethodology: Error 0, Critical Warning 0" in text
    assert "未检查" not in text


async def test_missing_reports_do_not_change_the_verdict(vivado, run_dir, tmp_path):  # noqa: F811
    text = await _ready(vivado())
    assert "READY" in _verdict(text) and "风险提示" not in text
    assert "DRC: 没有找到报告,未检查" in text and "Methodology: 没有找到报告,未检查" in text
    folder = (tmp_path / "impl_1").as_posix()
    assert (f"run_tcl('open_run impl_1; report_drc -file {{{folder}/top_drc_routed.rpt}}')"
            in text)
    assert f"report_methodology -file {{{folder}/top_methodology_drc_routed.rpt}}" in text


async def test_methodology_report_is_not_taken_for_drc(vivado, run_dir):  # noqa: F811
    run_dir("top_methodology_drc_routed.rpt", _report(TIMING_6, title="Methodology"))
    text = await _ready(vivado())
    assert "DRC: 没有找到报告,未检查" in text
    assert "Methodology: Error 0, Critical Warning 3" in text


async def test_error_blocks(vivado, run_dir):  # noqa: F811
    _clean(run_dir)
    run_dir("top_drc_routed.rpt", _report(NSTD, ERROR, NOTE))
    text = await _ready(vivado())
    assert "BLOCK" in _verdict(text)
    assert "[X] DRC 有 1 条 Error、2 条 Critical Warning(NSTD-1、RTSTAT-1)" in text
    assert "DRC: Error 1, Critical Warning 2, Warning 7" in text
    assert text.index("- RTSTAT-1 (Error") < text.index("- NSTD-1 (Critical")
    assert "IOSTANDARD" in text and "处理:" in text
    assert "RTSTAT-10" not in text and "FAKE-1" not in text  # Warning 只列数量


@pytest.mark.parametrize("rule", ["NSTD-1", "UCIO-1"])
@pytest.mark.parametrize(("severity", "verdict"), [
    ("Critical Warning", "BLOCK"), ("Error", "BLOCK"), ("Warning", "READY"),
])
async def test_missing_io_constraints_block(
    vivado, run_dir, rule, severity, verdict,  # noqa: F811
):
    """这两条在生成比特流时会升级为 Error;用户自己降级成 Warning 的不算。"""
    _clean(run_dir)
    run_dir("top_drc_routed.rpt", _report((rule, severity, "x", 2)))
    text = await _ready(vivado())
    assert verdict in _verdict(text)
    assert (f"其中 {rule} 在生成比特流时会报错" in text) == (verdict == "BLOCK")


async def test_critical_warning_is_warn(vivado, run_dir):  # noqa: F811
    _clean(run_dir)
    run_dir("top_methodology_drc_routed.rpt", _report(TIMING_6, title="Methodology"))
    text = await _ready(vivado())
    assert "WARN" in _verdict(text) and "没有共同的主时钟" in text


async def test_warnings_only_stay_ready(vivado, run_dir):  # noqa: F811
    _clean(run_dir)
    run_dir("top_drc_routed.rpt", _report(NOTE))
    text = await _ready(vivado())
    assert "READY" in _verdict(text) and "Warning 7" in text


async def test_unknown_rule_shows_original_title(vivado, run_dir):  # noqa: F811
    _clean(run_dir)
    run_dir("top_drc_routed.rpt", _report(("ABCD-7", "Critical Warning", "Some new rule", 1)))
    assert "- ABCD-7 (Critical Warning, 1 条): Some new rule" in await _ready(vivado())


async def test_report_older_than_routing_is_a_warning(vivado, run_dir):  # noqa: F811
    """旧报告里的 Error 可能已经改好了,只提醒重新检查。"""
    _clean(run_dir)
    run_dir("top_drc_routed.rpt", _report(ERROR), at=500)
    text = await _ready(vivado())
    assert "WARN" in _verdict(text) and "DRC 报告是旧的" in text
    assert "report_drc -file" in text and "report_methodology -file" not in text


async def test_newest_report_is_used(vivado, run_dir):  # noqa: F811
    _clean(run_dir)
    run_dir("old_top_drc_routed.rpt", _report(ERROR), at=1500)
    run_dir("top_drc_routed_1.rpt", _report(ERROR), at=3000)
    assert "READY" in _verdict(await _ready(vivado()))


@pytest.mark.parametrize("text", ["", "garbage", _report(total=5)])
async def test_unreadable_report_is_not_shown_as_zero(vivado, run_dir, text):  # noqa: F811
    _clean(run_dir)
    run_dir("top_drc_routed.rpt", text)
    result = await _ready(vivado())
    assert "DRC: 报告格式不认识或内容不完整,未检查" in result
    assert "READY" in _verdict(result)


async def test_incomplete_table_still_reports_errors(vivado, run_dir):  # noqa: F811
    _clean(run_dir)
    run_dir("top_drc_routed.rpt", _report(ERROR, total=9))
    text = await _ready(vivado())
    assert "BLOCK" in _verdict(text) and "数量可能偏少" in text


async def test_reports_are_ignored_before_routing(vivado, run_dir):  # noqa: F811
    run_dir("top_drc_routed.rpt", _report(ERROR))
    text = await _ready(vivado(impl_1="place_design Complete!"))
    assert "DRC:" not in text and "RTSTAT-1" not in text


async def test_other_run_uses_its_own_directory(vivado, run_dir):  # noqa: F811
    run_dir("top_drc_routed.rpt", _report(ERROR))
    text = await _ready(vivado(active="impl_2", open_design="impl_2"), impl_run="impl_2")
    assert "DRC: 没有找到报告,未检查" in text and "open_run impl_2" in text


@pytest.mark.parametrize(("rules", "verdict"), [
    ((), "READY"), ((NOTE,), "READY"), ((OTHER,), "WARN"), ((NSTD,), "BLOCK"),
    ((ERROR,), "BLOCK"),
])
async def test_commit_summary(vivado, run_dir, rules, verdict):  # noqa: F811
    _clean(run_dir)
    run_dir("top_drc_routed.rpt", _report(*rules))
    text = await _commit(vivado())
    assert f"[{verdict}]" in _verdict(text)
    assert "- DRC: Error" in text and "- Methodology: Error 0" in text


async def test_commit_summary_says_not_checked(vivado, run_dir):  # noqa: F811
    text = await _commit(vivado())
    assert "- DRC: 没有找到报告,未检查" in text and "阻塞/风险" not in text


async def test_timing_and_drc_problems_together(vivado, run_dir):  # noqa: F811
    """时序和 DRC 同时有问题:各自列出原因、失败端点和下一步。"""
    _clean(run_dir)
    run_dir("top_drc_routed.rpt", _report(ERROR))
    run_dir("top_methodology_drc_routed.rpt", _report(TIMING_6, title="Methodology"))
    text = await _ready(vivado(timing=HOLD_FAIL, log="CRITICAL WARNING: [A 1-1] x\n"))
    assert "BLOCK" in _verdict(text)
    assert "hold 40/150" in text
    assert "[X] 时序违例" in text and "[X] DRC 有 1 条 Error(RTSTAT-1)" in text
    assert "[!] Methodology 有 3 条 Critical Warning(TIMING-6)" in text
    steps = text.split("下一步:")[1]
    positions = [steps.index(step) for step in (
        "1. 运行 get_timing_report()", "2. 运行 get_critical_warnings()",
        "3. 按上面 DRC、Methodology 里的处理办法修改",
    )]
    assert positions == sorted(positions)


async def test_commit_summary_combines_requested_run_and_drc(
    vivado, run_dir, tmp_path,  # noqa: F811
):
    """问的是 impl_2:状态、DRC 都取它的;打开着的 impl_1 的时序违例不算到它头上。"""
    folder = tmp_path / "impl_2"
    folder.mkdir()
    (folder / "top_drc_routed.rpt").write_text(_report(OTHER), encoding="utf-8")
    run_dir("top_drc_routed.rpt", _report(ERROR))
    session = vivado(impl_1="place_design ERROR", timing=HOLD_FAIL)
    text = await _commit(session, impl_run="impl_2")
    assert "[WARN]" in _verdict(text)
    assert "实现: route_design Complete!" in text
    assert "hold 失败端点 `40/150`" in text and "来自 impl_1" in text
    assert "- DRC: Error 0, Critical Warning 1" in text and "LUTLP-1" in text
    assert "RTSTAT-1" not in text and "- Methodology: 没有找到报告,未检查" in text


def test_no_query_output_means_not_checked():
    assert [r.summary for r in parse_check_reports("")] == ["没有找到报告,未检查"] * 2


def test_every_rule_has_meaning_and_step():
    assert all(meaning and step for meaning, step in _RULES.values())


async def test_report_of_another_module_is_not_used(vivado, run_dir):  # noqa: F811
    """目录里有更新的子模块报告时,仍用当前顶层的那份。"""
    _clean(run_dir)
    run_dir("top_drc_routed.rpt", _report(ERROR))
    run_dir("sub_drc_routed.rpt", _report(), at=3000)
    text = await _ready(vivado())
    assert "BLOCK" in _verdict(text) and "RTSTAT-1" in text
