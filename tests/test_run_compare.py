"""get_timing_report(compare_runs=True):对比多个实现 run。用 Python 自带的 Tcl 真跑查询脚本。"""

import json
from unittest.mock import AsyncMock, patch

import pytest

from vivado_mcp.analysis.run_compare import format_run_comparison, group_runs, parse_impl_runs
from vivado_mcp.tcl_scripts import QUERY_IMPL_RUNS
from vivado_mcp.tools.report_tools import get_timing_report
from vivado_mcp.vivado.tcl_utils import TclResult

_GOOD = {
    "STRATEGY": "Performance_Explore", "STATUS": "route_design Complete!", "PARENT": "synth_1",
    "CONSTRSET": "constrs_1", "PART": "xc7a35tcsg324-1", "NEEDS_REFRESH": "0",
    "STATS.WNS": "0.041", "STATS.TNS": "0.000", "STATS.WHS": "0.012", "STATS.THS": "0.000",
    "STATS.TPWS": "0.000", "STATS.FAILED_NETS": "0", "STATS.ELAPSED": "00:41:10",
}

_STUBS = r"""
proc puts {line} { append ::out "$line\n" }
proc current_project {} { if {!$::opened} { error "no project" }; return demo }
proc get_runs {args} {
    if {[lsearch $args -filter] >= 0} {
        if {[lindex $args end] ne "IS_IMPLEMENTATION"} { error "bad filter" }
        return $::impls
    }
    return [lindex $args end]
}
proc get_property {name obj} {
    if {![dict exists $::props $obj $name]} { error "no property $name" }
    return [dict get $::props $obj $name]
}
set ::out ""
"""


def _query(runs: dict[str, dict[str, str]], *, synth_stale="0", opened=1) -> str:
    tkinter = pytest.importorskip("tkinter")
    tcl = tkinter.Tcl()
    tcl.eval(_STUBS)
    tcl.setvar("opened", opened)
    tcl.setvar("impls", tuple(runs))
    tcl.eval("set ::props [dict create]")
    for run, props in {**runs, "synth_1": {"NEEDS_REFRESH": synth_stale}}.items():
        for name, value in props.items():
            tcl.call("dict", "set", "::props", run, name, value)
    tcl.eval(QUERY_IMPL_RUNS)
    return tcl.getvar("out")


def _ranking(runs: dict[str, dict[str, str]], **kwargs) -> list[str]:
    (group,) = group_runs(parse_impl_runs(_query(runs, **kwargs)))
    return [run.name for run in group.ranked]


def _run(**changes) -> dict[str, str]:
    """changes 里的 WNS 对应 STATS.WNS;值为 None 表示这个版本没有该属性。"""
    props = dict(_GOOD)
    for name, value in changes.items():
        key = f"STATS.{name}" if f"STATS.{name}" in _GOOD else name
        if value is None:
            del props[key]
        else:
            props[key] = value
    return props


def test_hold_or_unrouted_run_does_not_win_on_wns():
    runs = {
        "impl_1": _run(WNS="-0.112", TNS="-3.480", STATUS="route_design Complete, Failed Timing!"),
        "impl_2": _run(WNS="0.063", WHS="-0.031"),
        "impl_3": _run(),
        "impl_4": _run(WNS="0.500", FAILED_NETS="3"),
    }
    assert _ranking(runs) == ["impl_3", "impl_2", "impl_1", "impl_4"]
    text = format_run_comparison(parse_impl_runs(_query(runs)))
    assert "建议: impl_3。只有它的 setup、hold、脉宽都满足" in text
    assert "open_run impl_3" in text and "check_bitstream_readiness(impl_run='impl_3')" in text
    assert "3 个网络没有布通" in text


def test_met_runs_are_ordered_by_wns_then_name():
    runs = {"impl_10": _run(), "impl_2": _run(), "impl_1": _run(WNS="0.040"),
            "impl_3": _run(WNS="0.050")}
    assert _ranking(runs) == ["impl_3", "impl_2", "impl_10", "impl_1"]


@pytest.mark.parametrize("name", ["WHS", "TPWS", "FAILED_NETS", "WNS"])
@pytest.mark.parametrize("value", [None, "", "NA", "nan"])
def test_missing_value_is_never_met(name, value):
    runs = {"impl_1": _run(**{name: value})}
    (run,) = parse_impl_runs(_query(runs))
    assert run.verdict == "unknown"
    text = format_run_comparison([run])
    assert "建议:" not in text and "没有能确认满足的 run" in text and "—" in text
    # 数据完整的 run 即使 WNS 更小也排在前面
    assert _ranking({**runs, "impl_2": _run(WNS="0.001")}) == ["impl_2", "impl_1"]


def test_failed_status_counts_when_numbers_are_missing():
    status = "route_design Complete, Failed Timing & Nets!"
    (run,) = parse_impl_runs(_query({"impl_1": _run(
        STATUS=status, WNS=None, WHS=None, TPWS=None, FAILED_NETS=None)}))
    assert run.verdict == "not_met"
    assert run.problems == ["时序不满足", "有网络没有布通"]


@pytest.mark.parametrize(("changes", "reason"), [
    ({"STATUS": "place_design Complete!"}, "还没有布线"),
    ({"STATUS": "phys_opt_design Complete!"}, "还没有布线"),
    ({"STATUS": "Not started"}, "还没有运行"),
    ({"STATUS": "Running route_design..."}, "正在运行"),
    ({"STATUS": "route_design ERROR"}, "运行失败"),
    ({"STATUS": "route_design Canceled"}, "已取消"),
    ({"NEEDS_REFRESH": "1"}, "结果已过期"),
])
def test_unfinished_or_stale_runs_are_listed_but_not_ranked(changes, reason):
    runs = {"impl_1": _run(WNS="9.876", **changes), "impl_2": _run()}
    assert _ranking(runs) == ["impl_2"]
    text = format_run_comparison(parse_impl_runs(_query(runs)))
    assert f"不参与排名: {reason}" in text
    assert "9.876" not in text  # 估算值或旧值不展示


def test_stale_synthesis_excludes_its_runs():
    assert _ranking({"impl_1": _run()}, synth_stale="1") == []
    text = format_run_comparison(parse_impl_runs(_query({"impl_1": _run()}, synth_stale="1")))
    assert "综合结果 synth_1 已过期" in text and "没有可以比较的 run" in text


def test_different_inputs_are_ranked_separately():
    runs = {"impl_1": _run(), "impl_2": _run(WNS="0.9", PARENT="synth_2"),
            "impl_3": _run(WNS="0.8", CONSTRSET="constrs_2")}
    groups = group_runs(parse_impl_runs(_query(runs)))
    assert [[r.name for r in g.ranked] for g in groups] == [["impl_1"], ["impl_2"], ["impl_3"]]
    assert "不能直接比较" in format_run_comparison(parse_impl_runs(_query(runs)))


def test_all_failing_runs_are_not_recommended():
    text = format_run_comparison(parse_impl_runs(_query(
        {"impl_1": _run(WNS="-0.5"), "impl_2": _run(WNS="-0.1")})))
    assert "没有满足的 run。排在最前的是 impl_2,问题是: setup 不满足" in text
    assert "建议:" not in text


def test_no_runs_and_incomplete_output():
    assert "没有实现 run" in format_run_comparison(parse_impl_runs(_query({})))
    with pytest.raises(ValueError, match="没有打开的工程"):
        parse_impl_runs(_query({}, opened=0))
    with pytest.raises(ValueError, match="没有读完整"):
        parse_impl_runs("VMCP_IMPL_RUN:impl_1\n")


async def _call(output: str, *, is_error=False, **kwargs):
    session = AsyncMock()
    session.execute.return_value = TclResult(output, int(is_error), is_error)
    with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
        return await get_timing_report(compare_runs=True, **kwargs), session


@pytest.mark.asyncio
async def test_tool_only_queries_run_properties():
    result, session = await _call(_query({"impl_1": _run()}), session_id="s2")
    session.execute.assert_awaited_once()
    assert session.execute.await_args.args[0] == QUERY_IMPL_RUNS
    assert "只有它可以参与比较" in result and "session_id='s2'" in result


@pytest.mark.asyncio
async def test_tool_json():
    raw = _query({"impl_1": _run(WHS=None), "impl_2": _run()})
    data = json.loads((await _call(raw, output_format="json"))[0])
    assert data["kind"] == "vivado_run_comparison"
    (group,) = data["groups"]
    assert group["recommended"] == "impl_2"
    assert group["runs"][1]["whs_ns"] is None and group["runs"][1]["verdict"] == "unknown"
    data = json.loads((await _call("boom", is_error=True, output_format="json"))[0])
    assert "boom" in data["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("other", ["report_file", "baseline_file"])
async def test_tool_rejects_file_arguments(other):
    result, session = await _call("", **{other: "x"})
    assert result.startswith("[ERROR]") and "不能" in result
    session.execute.assert_not_called()


def test_says_when_freshness_is_unknown():
    (run,) = parse_impl_runs(_query({"impl_1": _run(NEEDS_REFRESH=None)}))
    assert run.description == "满足,无法确认是否过期"
