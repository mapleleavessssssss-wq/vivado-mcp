"""工程里有多套约束集和多个 run 时,要查当前激活的那套。用 Python 自带的 Tcl 真正执行脚本。"""

import pytest

from vivado_mcp.analysis.project_parser import format_project_info, parse_project_info
from vivado_mcp.analysis.suggestion_engine import suggest_next
from vivado_mcp.tcl_scripts import LIST_PROJECT_XDC_FILES, QUERY_DESIGN_STAGE, QUERY_PROJECT_INFO

tkinter = pytest.importorskip("tkinter")

# 只实现脚本用到的命令;get_files 按约束集返回不同文件,过滤条件原样记下来
_STUBS = r"""
proc puts {line} { append ::out "$line\n" }
proc current_project {} { return demo }
proc current_fileset {args} {
    if {$args eq "-constrset"} { return $::constrs }
    return sources_1
}
proc current_run {args} {
    if {[lsearch $args -synthesis] >= 0} { return $::synth }
    return $::impl
}
proc get_filesets {args} { return [lindex $args end] }
proc get_runs {args} {
    set name [lindex $args end]
    if {[dict exists $::runs $name]} { return $name }
    return ""
}
proc get_files {args} {
    set set_name [lindex $args [expr {[lsearch $args -of_objects] + 1}]]
    set at [lsearch $args -filter]
    if {$at >= 0} { lappend ::filters [lindex $args [expr {$at + 1}]] }
    if {[string match constrs* $set_name]} { return "C:/p/$set_name.xdc" }
    if {$set_name eq "sources_1"} { return C:/p/top.v }
    return ""
}
proc get_ips {args} { return "" }
proc report_route_status {args} { return "ok" }
proc get_property {name obj} {
    if {$name eq "STATUS"} { return [dict get $::runs $obj] }
    if {$name eq "NEEDS_REFRESH"} { return 0 }
    return $name
}
set ::out ""
set ::filters {}
"""


def _run(script, *, constrs="constrs_2", synth="synth_2", impl="impl_2", broken=False):
    tcl = tkinter.Tcl()
    tcl.eval(_STUBS)
    for name, value in (("constrs", constrs), ("synth", synth), ("impl", impl)):
        tcl.setvar(name, value)
    tcl.eval(
        "set ::runs {synth_1 {Not started} impl_1 {Not started}"
        " synth_2 {synth_design Complete!} impl_2 {route_design Complete!}}"
    )
    if broken:
        tcl.eval("proc current_run args {error x}; "
                 "proc current_fileset args {if {$args ne {}} {error x}; return sources_1}")
    tcl.eval(script)
    return tcl.getvar("out"), tcl.getvar("filters")


def test_xdc_files_come_from_the_active_set_and_skip_disabled_ones():
    out, filters = _run(LIST_PROJECT_XDC_FILES)
    assert out == "VMCP_XDC_FILE:C:/p/constrs_2.xdc\n"
    assert "IS_ENABLED" in str(filters)


def test_project_info_and_suggestion_use_the_active_runs():
    """impl_2 已经布线完成,以前会按没跑过的 synth_1 建议重新综合。"""
    info = parse_project_info(_run(QUERY_PROJECT_INFO)[0])
    assert (info.synth_run, info.impl_run, info.constrs_set) == ("synth_2", "impl_2", "constrs_2")
    assert (info.synth_status, info.impl_status) == (
        "synth_design Complete!", "route_design Complete!"
    )
    assert "route_design Complete!  [impl_2]" in format_project_info(info)
    sug = suggest_next(info)
    assert sug.stage == "ready_to_bitstream"
    assert any("generate_bitstream(impl_run='impl_2')" in a for a in sug.actions)


def test_default_names_are_used_when_vivado_cannot_tell():
    info = parse_project_info(_run(QUERY_PROJECT_INFO, broken=True)[0])
    assert (info.synth_run, info.impl_run, info.constrs_set) == ("synth_1", "impl_1", "constrs_1")
    assert info.impl_status == "Not started"
    assert _run(LIST_PROJECT_XDC_FILES, broken=True)[0] == "VMCP_XDC_FILE:C:/p/constrs_1.xdc\n"


def test_stage_query_uses_the_active_runs():
    out = _run(QUERY_DESIGN_STAGE)[0]
    assert "synth_status=synth_design Complete!|impl_status=route_design Complete!" in out


@pytest.mark.parametrize(("synth", "impl", "expected"), [
    ("Not started", "Not started", "run_synthesis(run_name='synth_2')"),
    ("synth_design ERROR", "Not started", "get_critical_warnings(run_name='synth_2')"),
    ("synth_design Complete!", "Not started", "run_implementation(run_name='impl_2')"),
    ("synth_design Complete!", "place_design ERROR", "get_critical_warnings(run_name='impl_2')"),
    ("synth_design Complete!", "write_bitstream Complete!", "demo.runs/impl_2/top.bit"),
])
def test_every_suggestion_names_the_active_run(synth, impl, expected):
    info = parse_project_info(
        "VMCP_PROJ:project_name=demo\nVMCP_PROJ:project_dir=C:/p\nVMCP_PROJ:top=top\n"
        "VMCP_PROJ_FILE:source|Verilog|C:/p/top.v\nVMCP_PROJ_FILE:xdc|XDC|C:/p/a.xdc\n"
        "VMCP_PROJ:synth_run=synth_2\nVMCP_PROJ:impl_run=impl_2\n"
        f"VMCP_PROJ:synth_status={synth}\nVMCP_PROJ:impl_status={impl}\n"
    )
    actions = "\n".join(suggest_next(info).actions)
    assert expected in actions
    assert "synth_1" not in actions and "impl_1" not in actions
