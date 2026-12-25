"""仿真日志的查找和显示。目录是真实的,查询脚本用 Python 自带的 Tcl 执行。"""

import os
from unittest.mock import MagicMock, patch

import pytest

from vivado_mcp.tools import diagnostic_tools
from vivado_mcp.vivado.tcl_utils import TclResult

tkinter = pytest.importorskip("tkinter")
pytestmark = pytest.mark.asyncio

_STUBS = r"""
set out ""
proc puts {args} { append ::out "[lindex $args end]\n" }
proc get_filesets {args} { return sim_1 }
proc current_project {args} { return P }
proc get_property {name obj} {
    switch $name { DIRECTORY { return $::proj } NAME { return p } TARGET_SIMULATOR { return XSim } }
}
proc launch_simulation {args} {
    lappend ::launched $args
    file mkdir "$::proj/p.sim/sim_1/behav/xsim"
    foreach step {compile elaborate} {
        close [open "$::proj/p.sim/sim_1/behav/xsim/$step.sh" w]
    }
}
set launched {}
"""


class _Project:
    def __init__(self, root):
        self.root = root
        self.sim = root / "p.sim" / "sim_1"
        self.sim.mkdir(parents=True)
        self.tcl = tkinter.Tcl()
        self.tcl.eval(_STUBS)
        self.tcl.setvar("proj", root.as_posix())

    def write(self, name, text="", mtime=1_700_000_000):
        path = self.sim / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        os.utime(path, (mtime, mtime))

    async def diagnose(self, **kwargs):
        async def execute(command, timeout=0):
            self.tcl.setvar("out", "")
            self.tcl.eval(command)
            return TclResult(self.tcl.getvar("out"), 0, False)

        session = MagicMock(execute=execute)
        with patch.object(diagnostic_tools, "_require_session", return_value=session):
            return await diagnostic_tools.get_critical_warnings(
                run_name="sim_1", ctx=MagicMock(), **kwargs)


@pytest.fixture
def project(tmp_path):
    return _Project(tmp_path)


async def test_error_lines_are_listed_first(project):
    """错误后面还有 10 行普通输出时,以前只显示末尾 8 行,并说没有命中关键词。"""
    noise = "".join(f"INFO: analyzing module m{i}\n" for i in range(10))
    project.write("behav/xsim/elaborate.log", "INFO: a\nERROR: [VRFC 10-2063] no <fifo>\n" + noise)
    text = await project.diagnose()
    assert "第 2 行: ERROR: [VRFC 10-2063] no <fifo>" in text
    assert text.index("VRFC 10-2063") < text.index("尾部内容预览")
    assert "没有找到错误" not in text


async def test_post_synthesis_logs_are_found(project):
    """综合后仿真的日志多一层目录,以前找不到,拿旧的行为仿真日志充数。"""
    project.write("behav/xsim/xvlog.log", "INFO: old\n", mtime=1_600_000_000)
    project.write("synth/timing/xsim/elaborate.log", "ERROR: [VRFC 10-1] glbl\n")
    text = await project.diagnose()
    assert "最近一次是 synth/timing (综合后时序仿真)" in text
    assert text.index("elaborate.log") < text.index("xvlog.log")
    assert "behav (行为仿真): xvlog.log" in text
    assert "修改时间 2020-09-" in text and "修改时间 2023-11-" in text


@pytest.mark.parametrize("name", ["proj[1]", "proj{1}", "a b", "x$y"])
async def test_special_characters_in_the_project_path(tmp_path, name):
    project = _Project(tmp_path / name)
    project.write("behav/xsim/xvlog.log", "ERROR: [VRFC 10-1] here\n")
    assert "第 1 行: ERROR: [VRFC 10-1] here" in await project.diagnose()


@pytest.mark.skipif(os.name == "nt", reason="脚本用 sh 执行")
@pytest.mark.parametrize("name", ["proj[1]", "plain"])
async def test_fallback_runs_the_latest_scripts_only(tmp_path, name):
    """行为仿真和综合后仿真都有脚本时,只运行最近一次的。"""
    project = _Project(tmp_path / name)
    project.write("behav/xsim/compile.sh", "echo old-behav; exit 1", mtime=1_600_000_000)
    project.write("synth/func/xsim/compile.sh", "echo real-reason; exit 1")
    text = await project.diagnose()
    assert "仿真类型: synth/func (综合后功能仿真)" in text
    assert "real-reason" in text and "old-behav" not in text
    assert project.tcl.getvar("launched") == ""


async def test_fallback_does_not_pass_off_behavioral_simulation(project):
    """只做过综合后仿真:自动生成的是行为仿真脚本,不能当成这次失败的原因。"""
    (project.sim / "synth" / "func" / "xsim").mkdir(parents=True)
    text = await project.diagnose()
    assert not project.tcl.getvar("launched")
    assert "行为仿真" in text and "没有运行" in text
    assert "-mode post-synthesis -type functional" in text


@pytest.mark.skipif(os.name == "nt", reason="脚本用 sh 执行")
async def test_generated_scripts_are_labelled_behavioral(project):
    text = await project.diagnose()
    assert project.tcl.getvar("launched")
    assert "仿真类型: behav (行为仿真)" in text
    assert "如果失败的是综合后或实现后的仿真,下面的结果不适用" in text


async def test_result_uses_the_whole_log(project):
    """第一个错误远在末尾 50 行之前时,以前说末尾没有找到错误。"""
    project.write("behav/xsim/xvlog.log", "INFO: ok\n", mtime=1_699_999_000)
    project.write(
        "behav/xsim/simulate.log",
        "Error: data mismatch\nTime: 245 ns  Iteration: 0  Process: /tb/chk  File: C:/p/tb.v\n"
        + "tick\n" * 200 + '$finish called at time : 1 us : File "C:/p/tb.v" Line 63\n')
    text = await project.diagnose()
    assert text.startswith("=== 仿真结果: behav (行为仿真) ===")
    assert "第 1 行 Error: 245 ns  data mismatch" in text
    assert "结束: $finish, 1 us" in text and "没有找到错误" not in text


async def test_simulation_that_was_ended_is_not_reported_as_clean(project):
    """2019.1 实测:结束卡住的仿真后,日志里没有 Error 行,以前说"没有发现错误"。"""
    project.write(
        "behav/xsim/simulate.log",
        "start dut test\nCommand failed: Simulator command interrupted.\n\n"
        "Simulation engine not responding\nThe simulator has terminated in an unexpected manner."
        "  Please review the simulation log (xsim.log) for details.\n")
    result = (await project.diagnose()).split("=== 仿真诊断")[0]
    assert "结束: 仿真程序中途退出了(日志第 4 行)" in result
    assert "结论: 仿真没有跑完,这次的结果不能用。" in result
    assert "自己打印的结果" not in result


async def test_result_only_covers_the_latest_simulation(project):
    project.write("behav/xsim/simulate.log", "Error: old\n", mtime=1_600_000_000)
    project.write("synth/func/xsim/simulate.log", "ok\n")
    result = (await project.diagnose()).split("=== 仿真诊断")[0]
    assert "综合后功能仿真" in result and "Error: old" not in result


@pytest.mark.parametrize(("age", "stale"), [(100, True), (-100, False)])
async def test_log_older_than_a_source_file(project, age, stale):
    project.write("behav/xsim/simulate.log", "ok\n")
    source = project.root / "my top.sv"
    source.write_text("")
    os.utime(source, (1_700_000_000 + age,) * 2)
    note = project.root / "readme.txt"  # 不是 HDL,改了也不影响仿真结果
    note.write_text("")
    project.tcl.setvar("files", (source.as_posix(), note.as_posix(), "/missing/a.v"))
    project.tcl.eval("proc get_files {args} { return $::files }")
    assert ("日志是旧的" in await project.diagnose()) == stale


async def test_other_simulators_get_no_result(project):
    project.tcl.eval(
        "rename get_property _get_property\n"
        "proc get_property {name obj} { if {$name eq {target_simulator}} { return ModelSim };"
        " return [_get_property $name $obj] }")
    project.write("behav/xsim/simulate.log", "Error: old\n")
    text = await project.diagnose()
    assert "仿真结果" not in text and "target_simulator=ModelSim" in text


# ---- testbench 自检 ---- #

_FILESETS = r"""
rename get_property _get_property
proc get_filesets {args} { return [lindex $args end] }
proc get_files {args} {
    set fs [lindex $args [expr {[lsearch $args -of_objects] + 1}]]
    return [expr {$fs eq {sources_1} ? $::design : [concat $::design $::bench]}]
}
proc get_property {name obj} {
    if {$name eq {TOP}} { return [expr {$obj eq {sources_1} ? {top} : $::sim_top}] }
    if {$name eq {SOURCE_SET}} { return sources_1 }
    return [_get_property $name $obj]
}
"""


def _add_files(project, design=(), bench=(), top="tb"):
    """files: (文件名, 内容)。时间比日志早,不会触发"日志是旧的"。"""
    project.tcl.eval(_FILESETS)
    for variable, files in (("design", design), ("bench", bench)):
        paths = []
        for name, text in files:
            path = project.root / name
            path.write_text(text, encoding="utf-8")
            os.utime(path, (1_600_000_000,) * 2)
            paths.append(path.as_posix())
        project.tcl.setvar(variable, tuple(paths))
    project.tcl.setvar("sim_top", top)


_FINISHED = '$finish called at time : 1 us : File "C:/p/tb.v" Line 9\n'
_DESIGN = ("top.v", "module top; always begin end\ninitial $error(\"x\"); endmodule")


async def test_testbench_without_checks_changes_the_conclusion(project):
    project.write("behav/xsim/simulate.log", _FINISHED)
    _add_files(project, [_DESIGN], [
        ("my tb.v", "module tb;\ninitial begin $monitor(q);\nwhile (!done) ;\n$finish; end\n"
                    "endmodule\n")])
    text = await project.diagnose()
    assert "这不等于测试通过。testbench 里没有自动检查" in text
    assert "[问题] my tb.v:3 while (!done)" in text
    assert "top.v" not in text  # 不检查设计源码
    order = [text.index(f"=== {title}") for title in ("仿真结果", "testbench 自检", "仿真诊断")]
    assert order == sorted(order)


async def test_testbench_with_checks_is_still_not_a_pass(project):
    project.write("behav/xsim/simulate.log", _FINISHED)
    _add_files(project, [_DESIGN], [
        ("tb.sv", "module tb; initial begin #1 assert (q == 1); $finish; end endmodule")])
    text = await project.diagnose()
    assert "这不等于测试通过。testbench 里有 1 处自动检查" in text
    assert "tb.sv:1 assert" in text


async def test_testbench_kept_among_the_design_sources(project):
    """testbench 放进了设计文件集:和仿真顶层同名的文件算 testbench。"""
    project.write("behav/xsim/simulate.log", _FINISHED)
    bench = ("tb.sv", "module tb; initial #1 $finish; endmodule")
    _add_files(project, [_DESIGN, bench])
    text = await project.diagnose()
    assert "检查了: tb.sv(仿真顶层 tb)" in text and "top.v" not in text


async def test_design_simulated_directly_is_not_checked(project):
    project.write("behav/xsim/simulate.log", _FINISHED)
    _add_files(project, [_DESIGN], top="top")
    text = await project.diagnose()
    assert "没有能检查的 testbench 文件" in text and "top.v" not in text
    assert "没有自动检查" not in text


async def test_log_errors_still_decide(project):
    project.write("behav/xsim/simulate.log", "Error: bad\n" + _FINISHED)
    _add_files(project, [], [("tb.sv", "module tb; initial #1 $finish; endmodule")])
    assert "结论: 仿真有错误,没有通过" in await project.diagnose()


async def test_self_check_failure_does_not_hide_the_log(project):
    project.write("behav/xsim/simulate.log", "Error: bad\n")
    _add_files(project, [], [("tb.sv", "module tb; endmodule")])
    with patch.object(diagnostic_tools, "check_testbench", side_effect=RuntimeError):
        text = await project.diagnose()
    assert "Error: bad" in text and "testbench 自检" not in text


async def test_include_dirs_and_defines_come_from_the_fileset(project):
    project.write("behav/xsim/simulate.log", _FINISHED)
    (project.root / "inc").mkdir()
    (project.root / "inc" / "c.svh").write_text("`define CHK(a) assert (a)\n")
    _add_files(project, [], [
        ("tb.sv", 'module tb;\n`include "c.svh"\n`ifdef FAST\ninitial begin `CHK(q); end\n'
                  "`endif\nendmodule")])
    project.tcl.eval(
        "rename get_property _get_property2\n"
        "proc get_property {name obj} { switch $name {"
        " include_dirs { return [list $::proj/inc] } verilog_define { return {FAST A=1} } }\n"
        " return [_get_property2 $name $obj] }")
    text = await project.diagnose()
    assert "自动检查: 有 1 处" in text and "没有找到,里面的内容" not in text


async def test_compile_check_works_without_vivado_or_compilers(tmp_path):
    design, bench = tmp_path / "top.v", tmp_path / "tb.v"
    design.write_text("module top(input clk); endmodule")
    bench.write_text("module tb; top u(); initial #1 $finish; endmodule")
    with patch("vivado_mcp.analysis.verilog_compile_check._detect_tool", return_value=("", "没装")):
        text = await diagnostic_tools.verilog_compile_check([str(design), str(bench)])
        assert "SKIP" in text and "检查了: tb.v" in text and "自动检查: 没有" in text
        text = await diagnostic_tools.verilog_compile_check([str(design)])
    assert "testbench 自检" not in text
