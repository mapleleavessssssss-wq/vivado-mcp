"""报告里的数字属于哪个 run、是不是旧结果。用 Python 自带的 Tcl 真正执行查询脚本。"""

import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from vivado_mcp.tcl_scripts import QUERY_OPEN_RUN
from vivado_mcp.tools import flow_tools, report_tools
from vivado_mcp.vivado.tcl_utils import TclResult

tkinter = pytest.importorskip("tkinter")

_STUBS = r"""
proc puts {args} {
    if {[llength $args] == 1} { append ::out "[lindex $args 0]\n" }
}
proc current_project {args} { return demo }
proc current_fileset {args} {
    if {$args eq "-constrset"} { return constrs_1 }
    return sources_1
}
proc current_run {args} {
    if {[lsearch $args -synthesis] >= 0} { return synth_1 }
    return $::active
}
proc current_design {args} {
    if {$::open eq ""} { error "No open design" }
    return $::open
}
proc get_runs {args} {
    set name [lindex $args end]
    if {$name in {synth_1 impl_1 impl_2}} { return $name }
    return ""
}
proc get_filesets {args} { return [lindex $args end] }
proc get_files {args} { return "" }
proc get_ips {args} { return "" }
proc report_route_status {args} { return "" }
proc launch_runs {args} { set ::launched 1 }
proc get_property {name obj} {
    if {$obj eq ""} { error "no object" }
    switch $name {
        STATUS { return [dict get $::status $obj] }
        PARENT { if {$obj eq "synth_1"} { return "" }; return synth_1 }
        IS_SYNTHESIS { return [string match synth* $obj] }
        NEEDS_REFRESH {
            if {$::stale eq "unavailable"} { error "no such property" }
            return [expr {$obj in $::stale}]
        }
        DIRECTORY { return "$::dir/$obj" }
        TOP { return top }
        PROGRESS { return 100% }
        STATS.ELAPSED { return 00:01:00 }
    }
    return $name
}
set ::out ""
"""

_TIMING = """Design : top
Design State : Fully Routed
| Design Timing Summary
WNS(ns) TNS(ns) TNS Failing Endpoints TNS Total Endpoints WHS(ns) THS(ns) THS Failing Endpoints THS Total Endpoints WPWS(ns) TPWS(ns) TPWS Failing Endpoints TPWS Total Endpoints
-------
{row}
"""  # noqa: E501
MET = _TIMING.format(row="0.1 0 0 150 0.1 0 0 150 0.2 0 0 2")
SETUP_FAIL = _TIMING.format(row="-0.3 -9 30 150 0.1 0 0 150 0.2 0 0 2")
HOLD_FAIL = _TIMING.format(row="0.1 0 0 150 -0.1 -3 40 150 0.2 0 0 2")
PULSE_FAIL = _TIMING.format(row="0.1 0 0 150 0.1 0 0 150 -0.2 -0.2 1 2")
NO_DATA = _TIMING.format(row="NA NA NA NA NA NA NA NA NA NA NA NA")
ROUTED = "route_design Complete!"


@pytest.fixture
def vivado(tmp_path):
    """返回一个函数:按给定的工程状态建立会话,查询脚本由真实的 Tcl 执行。"""
    def make(*, impl_1=ROUTED, impl_2=ROUTED, active="impl_1", open_design="impl_1",
             stale="", timing=MET, util="", log="INFO: ok\n", after_launch=None):
        for run in ("impl_1", "impl_2"):
            (tmp_path / run).mkdir(exist_ok=True)
            (tmp_path / run / "runme.log").write_text(log, encoding="utf-8")
        tcl = tkinter.Tcl()
        tcl.eval(_STUBS)
        for name, value in (("active", active), ("open", open_design), ("stale", stale),
                            ("dir", tmp_path.as_posix())):
            tcl.setvar(name, value)
        tcl.eval(f"set ::status [dict create synth_1 {{synth_design Complete!}}"
                 f" impl_1 {{{impl_1}}} impl_2 {{{impl_2}}}]")
        commands = []

        async def execute(command, timeout=0):
            commands.append(command)
            if command.startswith("report_timing_summary"):
                return TclResult(timing, 0, False)
            if command.startswith("report_utilization"):
                return TclResult("" if "-hier" in command else util, 0, False)
            if command.startswith(("report_power", "report_design_analysis")):
                return TclResult("", 0, False)
            tcl.setvar("out", "")
            if command.startswith("launch_runs") and after_launch:
                tcl.eval(f"dict set ::status impl_1 {{{after_launch}}}")
            tcl.eval(command)
            return TclResult(tcl.getvar("out"), 0, False)

        session = MagicMock(session_id="default", commands=commands)
        session.execute = execute
        return session
    return make


async def _call(module, tool, session, **kwargs):
    ctx = MagicMock()
    ctx.report_progress = AsyncMock()
    with patch.object(module, "_require_session", return_value=session):
        return await getattr(module, tool)(ctx=ctx, **kwargs)


async def _ready(session, **kwargs):
    return await _call(report_tools, "check_bitstream_readiness", session, **kwargs)


async def _commit(session, **kwargs):
    return await _call(report_tools, "get_pre_commit_summary", session, **kwargs)


async def _util(session, **kwargs):
    return await _call(report_tools, "get_utilization_report", session, **kwargs)


async def _timing(session, **kwargs):
    return await _call(report_tools, "get_timing_report", session, **kwargs)


@pytest.mark.asyncio
class TestStaleResults:
    @pytest.mark.parametrize("stale", ["impl_1", "synth_1"])
    async def test_stale_is_warn_not_ready_or_block(self, vivado, stale):
        """改过源文件之后,旧结果再好也不能算 READY。只有综合过期时实现同样是旧的。"""
        ready = await _ready(vivado(stale=stale))
        assert "检查: WARN" in ready
        assert "impl_1 的结果已过期" in ready
        commit = await _commit(vivado(stale=stale))
        assert "impl_1 的结果已过期" in commit
        assert "[READY]" not in commit and "[BLOCK]" not in commit
        assert "impl_1 的结果已过期" in await _timing(vivado(stale=stale))
        assert "impl_1 的结果已过期" in await _timing(vivado(stale=stale), output_format="json")

    @pytest.mark.parametrize("stale", ["", "unavailable", "impl_2"])
    async def test_fresh_or_unknown_is_not_called_stale(self, vivado, stale):
        for text in (await _ready(vivado(stale=stale)), await _commit(vivado(stale=stale)),
                     await _timing(vivado(stale=stale))):
            assert "过期" not in text
        assert "READY" in await _ready(vivado(stale=stale))


def _run_reports(tmp_path, timing=MET, flops=65):
    """run 目录里 Vivado 自动生成的报告,格式取自 2019.1。"""
    folder = tmp_path / "impl_1"
    folder.mkdir(exist_ok=True)
    (folder / "top_routed.dcp").write_text("")
    # 真实报告的数字行前面有空格
    (folder / "top_timing_summary_routed.rpt").write_text(timing)
    (folder / "top_utilization_placed.rpt").write_text(UTIL.format(flops=flops))


UTIL = """8. Primitives
9. Black Boxes

1. Slice Logic
--------------
| Slice LUTs | 1 | 0 | 17600 | 0.01 |

8. Primitives
-------------
| Ref Name | Used | Functional Category |
| FDRE     |   {flops} |        Flop & Latch |
| IBUF     |    1 |                  IO |

9. Black Boxes
--------------
| Ref Name | Used |
"""


@pytest.mark.asyncio
class TestOldDesignStillOpen:
    """2019.1 实测:重新运行后,打开着的旧设计不会更新,NEEDS_REFRESH 却是 0。"""

    async def test_old_numbers_are_not_reported_as_new(self, vivado, tmp_path):
        _run_reports(tmp_path, SETUP_FAIL)
        for text in (await _timing(vivado()), await _timing(vivado(), output_format="json")):
            assert "不是最新结果" in text and "open_run impl_1" in text
        # 这两个已经换成最新的时序,不能再说这些数字不是最新的
        for text in (await _ready(vivado()), await _commit(vivado())):
            assert "不是最新结果" not in text and "open_run impl_1" in text
            assert "时序已换成 impl_1 最新报告里的数字" in text and "资源" in text
        assert "WARN" in await _ready(vivado()) and "[READY]" not in await _commit(vivado())
        assert (await _timing(vivado())).startswith("[!]")

    @pytest.mark.parametrize("shown,latest,blocked,wns", [
        (MET, SETUP_FAIL, True, "-0.300"),  # 旧的通过,新的违例
        (SETUP_FAIL, MET, False, "+0.100"),  # 旧的违例,新的通过
        (HOLD_FAIL, SETUP_FAIL, True, "-0.300"),  # 都违例
        (MET, "", False, "+0.100"),  # 读不到最新的摘要
        (SETUP_FAIL, "", True, "-0.300"),
        (MET, NO_DATA, False, "+0.100"),
        (NO_DATA, SETUP_FAIL, True, "-0.300"),  # 旧设计还没有时序约束
    ])
    async def test_latest_report_decides(self, vivado, tmp_path, shown, latest, blocked, wns):
        _run_reports(tmp_path, latest or MET)
        if not latest:  # 只能从单元数量看出是旧设计
            (tmp_path / "impl_1" / "top_timing_summary_routed.rpt").unlink()
        util = UTIL.format(flops=9)
        texts = [await _commit(vivado(timing=shown, util=util))]
        if latest:  # 烧板前检查不查资源
            texts.append(await _ready(vivado(timing=shown)))
        for text in texts:
            assert ("BLOCK" in text) is blocked
            replaced = "150" in latest
            assert "READY" not in text and wns in text
            assert ("不是最新结果" in text) is not replaced
            assert ("时序已换成 impl_1 最新报告里的数字" in text) is replaced
            assert ("来自 impl_1 最新的报告" in text) is replaced

    @pytest.mark.parametrize("timing", [MET, SETUP_FAIL])
    async def test_redone_run_without_a_report(self, vivado, timing):
        """正在重跑,没有最新的摘要:看到违例仍要阻塞。"""
        text = await _commit(vivado(impl_1="Running route_design...", timing=timing))
        assert ("BLOCK" in text) is (timing == SETUP_FAIL)
        assert "READY" not in text and "以前的设计" in text

    @pytest.mark.parametrize("timing,verdict", [(MET, "READY"), (SETUP_FAIL, "BLOCK")])
    async def test_no_report_is_explained_without_changing_the_verdict(
            self, vivado, tmp_path, timing, verdict):
        """有人一直关着自动报告,不能每次都警告。"""
        _run_reports(tmp_path)
        report = tmp_path / "impl_1" / "top_timing_summary_routed.rpt"
        texts = [await _ready(vivado(timing=timing)), await _commit(vivado(timing=timing))]
        assert not any("没有找到自动生成的时序报告" in text for text in texts)
        verdicts = [text.splitlines()[0] for text in texts]
        report.unlink()
        texts = [await _ready(vivado(timing=timing)), await _commit(vivado(timing=timing))]
        for text in texts:
            assert text.count("没有找到自动生成的时序报告") == 1 and "open_run impl_1" in text
            assert verdict in text.splitlines()[0]
        if timing == MET:
            assert [text.splitlines()[0] for text in texts] == verdicts

    @pytest.mark.parametrize("timing,status", [(MET, "PASS"), (SETUP_FAIL, "FAIL")])
    async def test_timing_report_explains_the_missing_report(
            self, vivado, tmp_path, timing, status):
        text = await _timing(vivado(timing=timing))
        assert text.count("没有找到自动生成的时序报告") == 1 and status in text.splitlines()[0]
        data = json.loads(await _timing(vivado(timing=timing), output_format="json"))
        assert sum("没有找到自动生成的时序报告" in d for d in data["diagnostics"]) == 1
        _run_reports(tmp_path, timing)
        assert "没有找到" not in await _timing(vivado(timing=timing))
        found = json.loads(await _timing(vivado(timing=timing), output_format="json"))
        assert found["verdict"] == data["verdict"]

    @pytest.mark.parametrize("state", [
        {"impl_1": "place_design Complete!"},  # 还没有布线
        {"open_design": "synth_1"}, {"open_design": "my_checkpoint"}, {"open_design": ""},
    ])
    async def test_missing_report_is_only_mentioned_for_the_open_routed_run(self, vivado, state):
        for text in (await _ready(vivado(**state)), await _commit(vivado(**state)),
                     await _timing(vivado(**state))):
            assert "没有找到自动生成的时序报告" not in text

    @pytest.mark.parametrize("report", [MET, NO_DATA, NO_DATA.replace("NA", "")])
    async def test_only_the_summary_of_a_long_report_is_read(self, vivado, tmp_path, report):
        """没有时钟约束时摘要里没有数字,以前会把后面整份报告都输出来,大工程有上万行。"""
        _run_reports(tmp_path, report + "| Clock Summary\n" + "path detail\n" * 5000)
        output = (await vivado().execute(QUERY_OPEN_RUN)).output
        lines = [ln for ln in output.splitlines() if ln.startswith("VMCP_OPEN_TIMING:")]
        assert "Design Timing Summary" in lines[0]
        assert len(lines) <= 10  # 真实报告的数字在第 7 行

    async def test_report_before_post_route_phys_opt_is_not_the_latest(self, vivado, tmp_path):
        """布线后又做了 phys_opt,却只有布线时的报告:数字不同不说明打开的是旧设计。"""
        _run_reports(tmp_path, SETUP_FAIL)
        folder = tmp_path / "impl_1"
        (folder / "top_postroute_physopt.dcp").write_text("")
        os.utime(folder / "top_timing_summary_routed.rpt", (1, 1))
        os.utime(folder / "top_routed.dcp", (1, 1))
        text = await _ready(vivado())
        assert "READY" in text and "没有找到自动生成的时序报告" in text

    async def test_same_numbers_are_fine(self, vivado, tmp_path):
        _run_reports(tmp_path)
        for text in (await _ready(vivado()), await _commit(vivado()), await _timing(vivado()),
                     await _util(vivado(util=UTIL.format(flops=65)))):
            assert "最新结果" not in text
        assert "READY" in await _ready(vivado())

    @pytest.mark.parametrize("health", [False, True])
    async def test_utilization_of_the_old_design(self, vivado, tmp_path, health):
        _run_reports(tmp_path)
        text = await _util(vivado(util=UTIL.format(flops=9)), health=health)
        assert "不是最新结果" in text

    async def test_phys_opt_changes_cells_without_being_old(self, vivado, tmp_path):
        _run_reports(tmp_path)
        (tmp_path / "impl_1" / "top_physopt.dcp").write_text("")
        assert "最新结果" not in await _util(vivado(util=UTIL.format(flops=70)))

    @pytest.mark.parametrize("status", ["Queued...", "Running place_design...", "Not started"])
    async def test_run_is_being_redone(self, vivado, status):
        assert "以前的设计" in await _timing(vivado(impl_1=status))

    async def test_bitstream_step_keeps_the_open_design_valid(self, vivado, tmp_path):
        _run_reports(tmp_path)
        assert "旧结果" not in await _timing(vivado(impl_1="Running write_bitstream..."))


@pytest.mark.asyncio
class TestWhichRun:
    async def test_open_design_is_another_run(self, vivado):
        """问的是 impl_2,打开的是 impl_1:时序数字不能当成 impl_2 的。"""
        for text in (await _ready(vivado(), impl_run="impl_2"),
                     await _commit(vivado(), impl_run="impl_2")):
            assert "WARN" in text
            assert "时序数字属于 impl_1,不是 impl_2" in text

    async def test_violation_of_another_run_does_not_block(self, vivado):
        for text in (await _ready(vivado(timing=SETUP_FAIL), impl_run="impl_2"),
                     await _commit(vivado(timing=SETUP_FAIL), impl_run="impl_2")):
            assert "BLOCK" not in text
            assert "时序数字属于 impl_1" in text

    @pytest.mark.parametrize("name", ["impl_1", "my_checkpoint", ""])
    async def test_other_design_names_are_not_reported(self, vivado, name):
        """自己取名的设计或 DCP 看不出属于哪个 run,维持原来的判断。"""
        ready = await _ready(vivado(open_design=name))
        assert "READY" in ready and "时序数字属于" not in ready

    async def test_synth_estimate_before_implementation_is_normal(self, vivado):
        session = vivado(impl_1="Not started", open_design="synth_1")
        assert "时序数字属于" not in await _ready(session)

    async def test_commit_summary_uses_the_requested_run(self, vivado):
        """激活的是 impl_2 时,默认参数 impl_1 的状态要单独查。"""
        bad = "route_design Complete, Failed Nets!"
        text = await _commit(vivado(active="impl_2", impl_1=bad))
        assert "[BLOCK]" in text and "impl_1 有网络没有布通" in text
        assert "没有布通" not in await _commit(vivado(active="impl_2", impl_2=bad))

    async def test_timing_report_names_the_run_it_describes(self, vivado):
        timing = MET.replace("Fully Routed", "Synthesized")
        text = await _timing(vivado(
            active="impl_2", open_design="synth_1", impl_2="place_design ERROR", timing=timing))
        assert "impl_2 失败" in text and "impl_1" not in text
        text = await _timing(vivado(active="impl_2", impl_2="Not started"))
        assert "impl_1 状态=route_design Complete!" in text


@pytest.mark.asyncio
class TestReadinessNextStep:
    @pytest.mark.parametrize("state,kwargs,step,absent", [
        ({"impl_1": "Not started"}, {}, "run_implementation()", "get_critical_warnings"),
        ({"impl_2": "place_design Complete!"}, {"impl_run": "impl_2"},
         "run_implementation(run_name='impl_2')", "get_critical_warnings"),
        ({"impl_1": "Running route_design..."}, {}, "get_run_progress", "run_implementation"),
        ({"impl_1": "place_design ERROR"}, {}, "get_critical_warnings()", "run_implementation"),
        ({"timing": SETUP_FAIL}, {}, "get_timing_report()", "get_critical_warnings"),
        ({"impl_1": "route_design Complete, Failed Nets!"}, {},
         "report_route_status", "get_critical_warnings"),
        ({"log": "CRITICAL WARNING: [A 1-1] x\n" * 6}, {},
         "get_critical_warnings()", "get_timing_report"),
    ])
    async def test_step_matches_the_reason(self, vivado, state, kwargs, step, absent):
        text = (await _ready(vivado(**state), **kwargs)).split("下一步:")[1]
        assert step in text
        assert absent not in text

    async def test_every_reason_gets_its_own_step(self, vivado):
        text = await _ready(vivado(timing=SETUP_FAIL, log="CRITICAL WARNING: [A 1-1] x\n" * 6))
        steps = text.split("下一步:")[1]
        assert "1. 运行 get_timing_report()" in steps
        assert "2. 运行 get_critical_warnings()" in steps

    async def test_ready_has_no_next_step(self, vivado):
        assert "下一步" not in await _ready(vivado())

    @pytest.mark.parametrize("timing,expected", [
        (HOLD_FAIL, "hold 40/150"), (PULSE_FAIL, "pulse-width 1/2"),
    ])
    async def test_failing_endpoints_cover_every_check(self, vivado, timing, expected):
        """只有 hold 或脉宽违例时,以前显示失败端点 0/150。"""
        text = await _ready(vivado(timing=timing))
        assert "BLOCK" in text and expected in text

    async def test_commit_summary_shows_hold_failures(self, vivado):
        assert "hold 失败端点 `40/150`" in await _commit(vivado(timing=HOLD_FAIL))


@pytest.mark.asyncio
class TestGenerateBitstream:
    @pytest.fixture(autouse=True)
    def _fast_poll(self, monkeypatch):
        monkeypatch.setattr(flow_tools, "_POLL_INTERVAL_SEC", 0.001)

    @pytest.mark.parametrize("status,advice", [
        ("Not started", "请先运行 run_implementation()。"),
        ("place_design Complete!", "请先运行 run_implementation()。"),
        ("Running route_design...", "get_run_progress"),
        ("place_design ERROR", "get_critical_warnings"),
    ])
    async def test_stops_before_implementation_is_done(self, vivado, status, advice):
        session = vivado(impl_1=status)
        text = await _call(flow_tools, "generate_bitstream", session)
        assert "实现还没有完成，无法检查严重警告。" in text
        assert advice in text and status in text
        assert not any(c.startswith("launch_runs") for c in session.commands)

    @pytest.mark.parametrize("status,kwargs", [
        ("write_bitstream ERROR", {}),  # 布线结果还在,可以重试
        ("Not started", {"force": True}),
    ])
    async def test_allowed_to_start(self, vivado, status, kwargs):
        session = vivado(impl_1=status, after_launch="write_bitstream Complete!")
        text = await _call(flow_tools, "generate_bitstream", session, **kwargs)
        assert "比特流生成结果" in text

    @pytest.mark.parametrize("before,after", [
        (ROUTED, "write_bitstream Complete, Failed Timing!"),
        ("route_design Complete, Failed Timing!", "write_bitstream Complete!"),
    ])
    async def test_timing_failure_is_the_first_line(self, vivado, before, after):
        text = await _call(
            flow_tools, "generate_bitstream", vivado(impl_1=before, after_launch=after))
        assert text.splitlines()[0] == "比特流已生成，但时序不满足，上板可能不稳定"

    async def test_returns_full_bit_path(self, vivado, tmp_path):
        session = vivado(after_launch="write_bitstream Complete!")
        bit = tmp_path / "impl_1" / "top.bit"
        bit.write_bytes(b"")
        text = await _call(flow_tools, "generate_bitstream", session)
        assert f"比特流文件: {bit.as_posix()}" in text
        assert f"program_device(bitstream_path='{bit.as_posix()}')" in text
        assert text.startswith("--- 比特流生成结果 ---")

        (tmp_path / "impl_1" / "old.bit").write_bytes(b"")
        text = await _call(flow_tools, "generate_bitstream", session)
        assert "有多个" in text and "old.bit" in text and "top.bit" in text

    @pytest.mark.parametrize("kwargs", [{}, {"force": True}])
    async def test_stale_result_is_generated_with_a_note(self, vivado, kwargs):
        session = vivado(stale="impl_1", after_launch="write_bitstream Complete!")
        text = await _call(flow_tools, "generate_bitstream", session, **kwargs)
        assert "比特流来自旧结果" in text.splitlines()[0]
        assert "比特流生成结果" in text
