"""query_waveform 的 capture:在假的 ILA 上真跑整段 Tcl,再分析存下的 VCD。"""

import asyncio
import json
from unittest.mock import patch

import pytest

from vivado_mcp.analysis.vcd_parser import VcdError
from vivado_mcp.tools import ila_capture
from vivado_mcp.tools.ila_capture import compare_value
from vivado_mcp.tools.waveform_query import query_waveform
from vivado_mcp.vivado.tcl_utils import TclResult

# 假的 ILA 命令。waits 是每次 wait_on_hw_ila 之后的 {是否报错 状态},用完后一直用最后一个。
_HW = r"""
proc puts {line} { append ::out "$line\n" }
proc note {args} { lappend ::calls [join $args { }] }
proc current_hw_device {} {
    if {$::device eq ""} { error "No current hw_device" }
    return $::device
}
proc get_hw_ilas {args} { return $::ilas }
proc get_hw_probes {args} { return [dict get $::probes [lindex $args end]] }
proc get_property {name obj} {
    if {![dict exists $::props $obj $name]} { error "no property $name" }
    return [dict get $::props $obj $name]
}
proc set_property {name value obj} {
    note set $obj $name $value
    dict set ::props $obj $name $value
}
proc reset_hw_ila {i} { note reset $i; dict set ::props $i CONTROL.DATA_DEPTH 1024 }
proc run_hw_ila {args} { note run {*}$args }
proc wait_on_hw_ila {args} {
    note wait {*}$args
    lassign [lindex $::waits 0] failed status
    if {[llength $::waits] > 1} { set ::waits [lrange $::waits 1 end] }
    dict set ::props [lindex $args end] STATUS.CORE_STATUS $status
    if {$failed} { error $::wait_error }
}
proc upload_hw_ila_data {i} { note upload $i; return data_$i }
proc write_hw_ila_data {args} {
    note write {*}$args
    set f [open [lindex $args end-1] w]
    fconfigure $f -translation lf
    ::_write $f $::vcd
    close $f
}
"""

# 按 Vivado 2019.1 的导出格式(librdi_labtools.dll 里的格式串):scope 固定是 dut,时间是采样序号
_VCD = """\
$date 2026 $end
$version ILA $end
$timescale 1ps $end
$scope module dut $end
$var reg 1 ! u_rx/valid $end
$var reg 4 " state [3:0] $end
$var reg 8 # data[7:0] [7:0] $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
b0 "
b1010 #
$end
#100
b1 "
#500
b10 "
#512
1!
b11 "
#513
0!
#900
b0 "
#1023
"""


class _Ila:
    """假的板卡,可以直接当会话用。"""

    def __init__(self):
        tkinter = pytest.importorskip("tkinter")
        self.tcl, self.error = tkinter.Tcl(), tkinter.TclError
        self.tcl.eval("rename puts _write")
        self.tcl.eval(_HW)
        self.set(out="", calls="", device="xc7a35t_0", ilas="hw_ila_1", vcd=_VCD,
                 waits=(("0", "IDLE"),), wait_error="timed out", probes="", props="")
        self.add("hw_ila_1", "u_ila_0", {
            "u_rx/valid": "eq1'bX", "state": "eq4'hX", "data[7:0]": "eq8'hXX",
        })

    def set(self, **variables):
        for name, value in variables.items():
            self.tcl.setvar(name, value)
        return self

    def prop(self, obj, name, value):
        self.tcl.call("dict", "set", "props", obj, name, value)

    def add(self, ila, cell, probes):
        self.tcl.call("dict", "set", "probes", ila, tuple(probes))
        self.prop(ila, "CELL_NAME", cell)
        self.prop(ila, "CONTROL.DATA_DEPTH", 1024)
        self.prop(ila, "STATUS.CORE_STATUS", "IDLE")
        for name, compare in probes.items():
            if compare:
                self.prop(name, "TRIGGER_COMPARE_VALUE", compare)

    @property
    def calls(self) -> list[str]:
        return [str(c) for c in self.tcl.splitlist(self.tcl.getvar("calls"))]

    async def execute(self, tcl, timeout):
        self.set(out="")
        try:
            self.tcl.eval(tcl)
        except self.error as e:
            return TclResult(f"{self.tcl.getvar('out')}{e}", 1, True)
        return TclResult(self.tcl.getvar("out"), 0, False)


@pytest.fixture
def board():
    return _Ila()


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    real = asyncio.sleep
    monkeypatch.setattr(ila_capture.asyncio, "sleep", lambda _s: real(0))


async def _query(board, path="", **kwargs) -> dict:
    with patch("vivado_mcp.tools.waveform_query._require_session", return_value=board):
        return json.loads(await query_waveform(str(path) if path else "", **kwargs))


async def test_empty_capture_lists_probes_without_touching_the_ila(board):
    result = await _query(board, capture={})
    assert result["success"] and not result["captured"]
    (ila,) = result["ilas"]
    assert (ila["ila"], ila["instance"], ila["depth"]) == ("hw_ila_1", "u_ila_0", 1024)
    assert ila["probes"][2] == {"name": "data[7:0]", "width": 8, "can_trigger": True}
    assert board.calls == []


async def test_trigger_captures_and_returns_the_waveform(board, tmp_path):
    path = tmp_path / "有 空格[1].vcd"
    result = await _query(board, path, capture={"trigger": {"u_rx/valid": "R", "state": "4'h3"}})
    assert result["success"], result
    assert board.calls == [
        "reset hw_ila_1",
        "set hw_ila_1 CONTROL.TRIGGER_POSITION 512",
        "set hw_ila_1 CONTROL.TRIGGER_CONDITION AND",
        "set u_rx/valid TRIGGER_COMPARE_VALUE eq1'bR",
        "set state TRIGGER_COMPARE_VALUE eq4'b0011",
        "run hw_ila_1",
        "wait -timeout 0.0500 hw_ila_1",
        "upload hw_ila_1",
        board.calls[-1],
    ]
    # 先存成同一个文件夹里的临时文件,写完整了才换成用户要的名字
    assert board.calls[-1].startswith(f"write -vcd_file {path.as_posix()[:-4]}_")
    assert [f.name for f in tmp_path.iterdir()] == [path.name]
    assert result["capture"]["trigger_sample"] == 512 and result["capture"]["ila"] == "hw_ila_1"
    # 默认从触发点前 16 个采样看起,触发用到的探针排在前面
    assert result["query"]["start_time"] == 496
    assert [s["path"] for s in result["signals"]] == [
        "dut.u_rx/valid", "dut.state", "dut.data[7:0]",
    ]
    assert result["initial_values"]["dut.state"] == "0001"
    assert [e["time"] for e in result["events"]] == [500, 512, 513, 900]
    # 1ps 只是占位,不能让 AI 拿去换算时间
    assert result["timescale"] is None and result["time_unit"] == "ila_samples"


async def test_saved_file_can_be_queried_offline(board, tmp_path):
    path = tmp_path / "a.vcd"
    await _query(board, path, capture={"now": True})
    result = json.loads(await query_waveform(str(path), ["dut.state"]))
    assert result["success"] and result["query"]["start_time"] == 0


async def test_dumpvars_without_end_is_still_readable(board, tmp_path):
    """没有真实的 ILA 文件可以核对,两种写法都要能读。"""
    vcd = _VCD.replace("b1010 #\n$end\n", "b1010 #\n")
    result = await _query(board.set(vcd=vcd), tmp_path / "a.vcd", capture={"now": True})
    assert result["success"] and result["initial_values"]["dut.data[7:0]"] == "00001010"
    assert any("$dumpvars" in w for w in result["warnings"])


async def test_now_does_not_claim_a_trigger(board, tmp_path):
    result = await _query(board, tmp_path / "a.vcd", capture={"now": True})
    assert "run -trigger_now hw_ila_1" in board.calls
    assert "set hw_ila_1 CONTROL.TRIGGER_POSITION 0" in board.calls
    assert result["capture"]["trigger_sample"] is None and result["query"]["start_time"] == 0


async def test_options_reach_vivado(board, tmp_path):
    await _query(board, tmp_path / "a.vcd", capture={
        "trigger": {"state": ">='d2"}, "match": "any", "depth": 256, "position": 10,
    })
    assert board.calls[1:5] == [
        "set hw_ila_1 CONTROL.DATA_DEPTH 256", "set hw_ila_1 CONTROL.TRIGGER_POSITION 10",
        "set hw_ila_1 CONTROL.TRIGGER_CONDITION OR", "set state TRIGGER_COMPARE_VALUE gteq4'b0010",
    ]


async def test_probe_names_work_in_signals_and_condition(board, tmp_path):
    result = await _query(
        board, tmp_path / "a.vcd", signals=["state"], start_time=0,
        condition={"op": "equals", "signal": "state", "value": "11"},
        capture={"trigger": {"u_rx/valid": 1}},
    )
    assert [m["time"] for m in result["matches"]] == [512]
    assert result["query"]["condition"]["signal"] == "dut.state"


async def test_waits_until_the_buffer_is_full(board, tmp_path):
    board.set(waits=(
        ("1", "WAITING FOR TRIGGER"), ("0", "POST-TRIGGER CAPTURE"), ("0", "FULL"),
    ))
    with patch.object(ila_capture, "_WAIT_SLICE", 0.0):  # 每次都算等满了
        result = await _query(board, tmp_path / "a.vcd", capture={"trigger": {"state": "1"}})
    assert result["success"] and len([c for c in board.calls if c.startswith("wait")]) == 3


@pytest.mark.parametrize(("status", "hint"), [
    ("WAITING FOR TRIGGER", "触发条件没有出现"), ("PRE-TRIGGER CAPTURE", "时钟没有跑起来"),
    ("POST-TRIGGER CAPTURE", "已经触发"),
])
async def test_no_trigger_is_not_reported_as_a_capture(board, tmp_path, monkeypatch, status, hint):
    clock = iter(range(0, 1000, 10))
    monkeypatch.setattr(ila_capture.time, "monotonic", lambda: next(clock))
    board.set(waits=(("0", status),))
    path = tmp_path / "a.vcd"
    result = await _query(board, path, capture={"trigger": {"state": "1"}, "timeout": 20})
    assert not result["success"] and result["error_code"] == "not_triggered"
    assert hint in result["error"] and "resume" in result["error"]
    assert not path.exists() and not any(c.startswith("upload") for c in board.calls)


async def test_unfinished_now_is_not_blamed_on_the_trigger(board, tmp_path, monkeypatch):
    clock = iter(range(0, 1000, 10))
    monkeypatch.setattr(ila_capture.time, "monotonic", lambda: next(clock))
    board.set(waits=(("0", "POST-TRIGGER CAPTURE"),))
    result = await _query(board, tmp_path / "a.vcd", capture={"now": True, "timeout": 5})
    assert "时钟" in result["error"]
    assert "触发条件" not in result["error"] and "resume" not in result["error"]


async def test_timeout_error_with_a_stale_idle_status_is_not_finished(board, tmp_path, monkeypatch):
    """到时间报错、状态又还没有刷新时,不能当成采完了。"""
    clock = iter(range(0, 1000, 10))
    monkeypatch.setattr(ila_capture.time, "monotonic", lambda: next(clock))
    board.tcl.eval("rename wait_on_hw_ila _w; "
                   "proc wait_on_hw_ila {args} { after 420; error {timed out} }")
    result = await _query(
        board, tmp_path / "a.vcd", capture={"trigger": {"state": "1"}, "timeout": 5},
    )
    assert result["error_code"] == "not_triggered"


async def test_resume_does_not_rearm(board, tmp_path):
    board.prop("hw_ila_1", "CONTROL.TRIGGER_POSITION", 100)
    result = await _query(board, tmp_path / "a.vcd", capture={"resume": True})
    assert result["success"] and result["capture"]["trigger_sample"] == 100
    assert not any(c.startswith(("run", "reset", "set")) for c in board.calls)


async def test_resume_reports_the_trigger_that_was_set(board, tmp_path, monkeypatch):
    clock = iter(range(0, 1000, 10))
    monkeypatch.setattr(ila_capture.time, "monotonic", lambda: next(clock))
    board.set(waits=(("0", "WAITING FOR TRIGGER"),))
    trigger = {"trigger": {"state": "4'h3"}, "match": "any", "timeout": 5}
    assert (await _query(board, tmp_path / "a.vcd", capture=trigger))["error_code"] == (
        "not_triggered"
    )
    board.set(waits=(("0", "IDLE"),))
    result = await _query(board, tmp_path / "a.vcd", capture={"resume": True})
    assert result["capture"]["trigger"] == {"state": "eq4'b0011"}
    assert result["capture"]["match"] == "any"
    assert not any("resume" in w for w in result["warnings"])


async def test_resume_without_a_known_trigger_says_the_data_may_be_old(board, tmp_path):
    """没有在等触发时,Vivado 会立刻返回,读到的是以前的数据。"""
    board.prop("hw_ila_1", "CONTROL.TRIGGER_POSITION", 100)
    result = await _query(board, tmp_path / "a.vcd", capture={"resume": True})
    assert result["capture"]["trigger"] is None and result["capture"]["match"] is None
    assert any("可能是以前" in w for w in result["warnings"])


async def test_resume_after_now_is_refused(board, tmp_path):
    """now 会取消原来的触发。再 resume 时没有触发可等,不能把 now 的数据当成抓到了。"""
    await _query(board, tmp_path / "a.vcd", capture={"trigger": {"state": "1"}})
    await _query(board, tmp_path / "b.vcd", capture={"now": True})
    result = await _query(board, tmp_path / "c.vcd", capture={"resume": True})
    assert result["error_code"] == "invalid_capture" and "没有触发可以等" in result["error"]
    assert not (tmp_path / "c.vcd").exists()


async def test_second_capture_cannot_replace_the_first_trigger(board, tmp_path, monkeypatch):
    """第一次还在等触发时,第二次会清掉它的触发条件,第一次就会把别人的数据当成自己的。"""
    second = []

    async def meanwhile(_seconds):
        if not second:
            second.append(None)
            second[0] = await _query(board, tmp_path / "b.vcd", capture={"now": True})

    monkeypatch.setattr(ila_capture.asyncio, "sleep", meanwhile)
    board.set(waits=(("0", "WAITING FOR TRIGGER"), ("0", "IDLE")))
    first = await _query(board, tmp_path / "a.vcd", capture={"trigger": {"state": "1"}})
    assert first["success"] and second[0]["error_code"] == "capture_busy"
    assert [c for c in board.calls if c.startswith("run")] == ["run hw_ila_1"]
    # 结束后可以再抓
    assert (await _query(board, tmp_path / "b.vcd", capture={"now": True}))["success"]


async def test_names_with_tcl_characters_are_safe(board, tmp_path):
    ila, probe = 'u $x [exit] {', 'g[0].$q "a b" } \\ ; [exit]'
    board.set(ilas=(ila,))
    board.add(ila, "u_gen[0].ila", {probe: "eq1'bX"})
    result = await _query(
        board, tmp_path / "a [exit] $x {.vcd", capture={"trigger": {probe: "R"}},
    )
    assert result["success"], result
    assert f"set {probe} TRIGGER_COMPARE_VALUE eq1'bR" in board.calls


async def test_real_wait_error_is_kept(board, tmp_path):
    board.set(waits=(("1", "IDLE"),), wait_error="ERROR: [Labtools 27-3] cable\nunplugged")
    result = await _query(board, tmp_path / "a.vcd", capture={"now": True})
    assert result["error_code"] == "vivado_error" and "cable unplugged" in result["error"]


async def test_several_ilas_need_a_choice(board, tmp_path):
    board.set(ilas=("hw_ila_1", "hw_ila_2"))
    board.add("hw_ila_2", "u_tx/u_ila", {"busy": "eq1'bX", "raw": ""})
    result = await _query(board, tmp_path / "a.vcd", capture={"now": True})
    assert "有多个 ILA" in result["error"] and "hw_ila_2(u_tx/u_ila)" in result["error"]
    # 实例名也可以用
    result = await _query(board, tmp_path / "a.vcd", capture={"now": True, "ila": "u_tx/u_ila"})
    assert result["success"] and "run -trigger_now hw_ila_2" in board.calls
    result = await _query(
        board, tmp_path / "b.vcd", capture={"trigger": {"raw": "1"}, "ila": "hw_ila_2"},
    )
    assert "不能用来触发" in result["error"]


async def test_no_board_and_no_ila_are_explained(board):
    result = await _query(board.set(ilas=""), capture={})
    assert result["error_code"] == "no_ila" and "dbg_hub" in result["error"]
    result = await _query(board.set(device=""), capture={})
    assert result["error_code"] == "no_device" and "program_device" in result["error"]


@pytest.mark.parametrize(("kwargs", "message"), [
    ({"capture": {"now": True, "probe": "x"}}, "不认识的字段"),
    ({"capture": {"now": True, "resume": True}}, "只能用一个"),
    ({"capture": {"now": "yes"}}, "true 或 false"),
    ({"capture": {"trigger": {}}}, "至少一项"),
    ({"capture": {"now": True, "depth": 1000}}, "2 的整数次幂"),
    ({"capture": {"now": True, "timeout": 9999}}, "timeout"),
    ({"capture": {"now": True, "match": "or"}}, "match"),
    ({"capture": {"now": True, "ila": 1}}, "ila 必须是名称"),
    ({"capture": {"trigger": {"stat": "1"}}}, "没有探针 stat"),
    ({"capture": {"now": True}, "signals": ["dut.stat"]}, "没有这些探针"),
    ({"capture": {"now": True}, "max_events": 0}, "max_events"),
    ({"capture": {"now": True}, "condition": {"op": "equals", "signal": "state",
                                              "value": "11111"}}, "超过声明宽度"),
    ({"capture": {"now": True}, "signals": ["u_rx/valid"],
      "condition": {"op": "change", "signal": "state"}}, "写进 signals"),
    ({"capture": {"now": True}, "signals": ["state", "dut.state"]}, "重复"),
    ({"capture": {"now": True}, "path": "a.csv"}, ".vcd 结尾"),
    ({"capture": {"now": True}, "path": "none/a.vcd"}, "文件夹不存在"),
    ({"capture": {"now": True}, "path": ""}, "file_path"),
])
async def test_mistakes_are_reported_before_arming(board, tmp_path, kwargs, message):
    name = kwargs.pop("path", "a.vcd")
    result = await _query(board, tmp_path / name if name else "", **kwargs)
    assert not result["success"] and message in result["error"], result
    assert board.calls == []


async def test_existing_file_is_kept_unless_overwrite(board, tmp_path):
    path = tmp_path / "a.vcd"
    path.write_text("mine")
    result = await _query(board, path, capture={"now": True})
    assert "已经存在" in result["error"] and path.read_text() == "mine" and board.calls == []
    assert (await _query(board, path, capture={"now": True, "overwrite": True}))["success"]
    assert path.read_text() == _VCD + "\n"


@pytest.mark.parametrize("overwrite", [True, False])
async def test_failed_save_leaves_no_partial_file(board, tmp_path, overwrite):
    """写到一半失败(例如硬盘满了)时,原来的文件还在,也不留下看起来正常的半截文件。"""
    path = tmp_path / "a.vcd"
    if overwrite:
        path.write_text("mine")
    board.tcl.eval("rename write_hw_ila_data _w; proc write_hw_ila_data {args} { "
                   "_w {*}$args; error {no space left} }")
    result = await _query(board, path, capture={"now": True, "overwrite": overwrite})
    assert result["error_code"] == "vivado_error" and "no space left" in result["error"]
    assert {f.name: f.read_text() for f in tmp_path.iterdir()} == (
        {"a.vcd": "mine"} if overwrite else {}
    )


async def test_file_created_while_waiting_is_not_overwritten(board, tmp_path):
    path = tmp_path / "a.vcd"
    board.tcl.createcommand("mine", lambda: path.write_text("mine"))
    board.tcl.eval("rename run_hw_ila _r; proc run_hw_ila {args} { mine; _r {*}$args }")
    result = await _query(board, path, capture={"trigger": {"state": "1"}})
    assert result["error_code"] == "file_error" and path.read_text() == "mine"
    # 触发可能很难再等到,数据不能丢
    (saved,) = [f for f in tmp_path.iterdir() if f != path]
    assert str(saved) in result["error"] and saved.read_text() == _VCD + "\n"


async def test_missing_output_is_not_reported_as_saved(board, tmp_path):
    board.tcl.eval("proc write_hw_ila_data {args} {}")
    result = await _query(board, tmp_path / "a.vcd", capture={"now": True})
    assert result["error_code"] == "vivado_error" and "没有存下" in result["error"]


async def test_unreadable_vcd_still_tells_where_the_capture_is(board, tmp_path):
    path = tmp_path / "a.vcd"
    result = await _query(board.set(vcd="garbage"), path, capture={"now": True})
    assert result["error_code"] == "malformed_vcd"
    assert "已经采集并保存到" in result["error"] and str(path) in result["error"]


async def test_missing_session_and_timeout_are_json():
    with patch("vivado_mcp.tools.waveform_query._require_session", return_value=None), \
            patch("vivado_mcp.tools.waveform_query._no_session", return_value="没有会话"):
        result = json.loads(await query_waveform(capture={}))
    assert (result["error_code"], result["error"]) == ("no_session", "没有会话")

    class Slow:
        async def execute(self, tcl, timeout):
            raise asyncio.TimeoutError

    assert (await _query(Slow(), capture={}))["error_code"] == "timeout"


@pytest.mark.parametrize(("value", "width", "expected"), [
    ("1", 1, "eq1'b1"), ("R", 1, "eq1'bR"), ("f", 1, "eq1'bF"), ("10", 4, "eq4'b0010"),
    ("x1", 4, "eq4'bXXX1"), ("8'h3F", 8, "eq8'b00111111"), ("'h0x", 8, "eq8'b0000XXXX"),
    ("'h07", 3, "eq3'b111"),
    ("6'hX3", 6, "eq6'bXX0011"), ("xxxR", 4, "eq4'bXXXR"),
    ("!='d10", 4, "neq4'b1010"), ("> 'd2", 4, "gt4'b0010"),
    ("<=8'b1111_0000", 8, "lteq8'b11110000"), (3, 4, "eq4'b0011"),
])
def test_compare_value(value, width, expected):
    assert compare_value(value, width) == expected


@pytest.mark.parametrize(("value", "width"), [
    ("2", 4), ("0x3F", 8), ("'hFF", 4), ("4'h1", 8), ("xx", 2), (">1x", 2), ("", 1), ("'d1x", 8),
    ("1; exec x", 8), ('1"]', 8), (-1, 4), (True, 1), (None, 1), ("_", 1), ("'hR", 4),
    ("R", 4), ("B", 8),  # 补 0 会变成"其他位必须是 0",和"这条总线有变化"不是一回事
])
def test_bad_compare_value(value, width):
    with pytest.raises(VcdError):
        compare_value(value, width)
