"""program_device:选器件、沿用已有连接、加载探针文件和失败说明。"""

import asyncio
import json
import os
import shutil
import subprocess
from unittest.mock import AsyncMock, patch

import pytest

from tests.analysis.test_bit_header_parser import _build_bit
from vivado_mcp.tcl_scripts import SELECT_HW_DEVICE
from vivado_mcp.tools.flow_tools import program_device
from vivado_mcp.vivado.tcl_utils import TclResult

# 假的 get_hw_devices:无参数返回整条链,有参数按名字过滤
_STUB = """\
set chain [list {chain}]
proc get_hw_devices {{{{pattern *}}}} {{
    return [lsearch -all -inline -glob $::chain $pattern]
}}
set __bit_part "{part}"
set __get_devs get_hw_devices
"""


@pytest.mark.parametrize(
    ("chain", "part", "expected"),
    [
        ("xc7a35t_0", "xc7a35tcsg324", "xc7a35t_0"),
        ("arm_dap_0 xc7z020_1", "xc7z020clg400", "xc7z020_1"),
        ("xczu9_0 arm_dap_1", "xczu9eg", "xczu9_0"),
        ("arm_dap_0 xc7z020_1", "", "xc7z020_1"),
        ("xc7a35t_0 xc7k325t_1", "xc7k325tffg900", "xc7k325t_1"),
        ("xczu1_0 xczu19_1", "xczu19eg", "xczu19_1"),
        ("xc7a35t_0 xc7k325t_1", "xcku040", "xc7a35t_0"),
    ],
    ids=["single", "zynq7", "zynqmp", "unknown_part", "two_fpgas", "prefix", "no_match"],
)
def test_selected_device(tmp_path, chain, part, expected):
    assert _run_tcl(tmp_path, chain, part) == f"dev={expected}"


@pytest.mark.parametrize("chain", ["", "arm_dap_0"])
def test_no_fpga_is_a_clear_error(tmp_path, chain):
    output = _run_tcl(tmp_path, chain, "xc7z020clg400")
    assert output.startswith("err=") and output.endswith(chain or " ")


def _run_tcl(tmp_path, chain: str, part: str) -> str:
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("tclsh 不在 PATH,跳过 Tcl 功能验证")
    script = tmp_path / "select.tcl"
    script.write_text(SELECT_HW_DEVICE, encoding="utf-8")
    driver = tmp_path / "driver.tcl"
    driver.write_text(
        _STUB.format(chain=chain, part=part)
        + f'if {{[catch {{source "{script.as_posix()}"}} msg]}} '
        "{ puts -nonewline \"err=$msg\" } else { puts -nonewline \"dev=$dev\" }\n",
        encoding="utf-8",
    )
    out = subprocess.run([tclsh, str(driver)], capture_output=True, timeout=30)
    return out.stdout.decode("utf-8", errors="replace")


@pytest.mark.parametrize(
    ("part", "expected"),
    [
        ("7z020clg400", "xc7z020clg400"),
        ("xczu9eg-ffvb1156-2-e", "xczu9eg"),
        ('7z020"; exec x', "xc7z020"),
    ],
)
async def test_bitstream_part_is_sent_to_vivado(tmp_path, part, expected):
    bit = tmp_path / "top.bit"
    bit.write_bytes(_build_bit(part=part))
    session = AsyncMock()
    session.execute.return_value = TclResult(output="ok", return_code=0, is_error=False)
    with patch("vivado_mcp.tools.flow_tools._require_session", return_value=session):
        await program_device(bitstream_path=str(bit))
    assert f'set __bit_part "{expected}"\n' in session.execute.await_args.args[0]


# ---------------------------------------------------------------------- #
#  用假的 Hardware Manager 命令真跑整段 Tcl
# ---------------------------------------------------------------------- #

# servers / targets / props 描述当前硬件状态;calls 记录会改变状态的命令
_HW = r"""
proc puts {line} { append ::out "$line\n" }
proc note {args} { lappend ::calls [join $args { }] }
proc open_hw_manager {} {}
proc connect_hw_server {-url url} {
    note connect $url
    if {$::connect_error ne ""} { error $::connect_error }
    if {[lsearch $::servers $url] >= 0} { error "already connected" }
    lappend ::servers $url
    set ::server $url
    dict set ::props $url NAME $url
}
proc current_hw_server {args} {
    if {[llength $args]} { set ::server [lindex $args 0] }
    return $::server
}
proc get_hw_servers {args} { return $::servers }
proc get_hw_targets {args} {
    if {[set i [lsearch $args -of_objects]] >= 0} {
        return [lsearch -all -inline -glob $::targets "[lindex $args [expr {$i + 1}]]/*"]
    }
    set args [lsearch -all -inline -not -exact $args -quiet]
    return [lsearch -all -inline -glob $::targets [expr {[llength $args] ? [lindex $args 0] : "*"}]]
}
proc open_hw_target {t} {
    note open $t
    if {$::open_error ne ""} { error $::open_error }
    dict set ::props $t IS_OPENED 1
    set ::target $t
}
proc current_hw_target {args} {
    if {[llength $args]} { set ::target [lindex $args 0]; note current $::target }
    return $::target
}
proc get_hw_devices {args} {
    if {[lsearch $args -of_objects] >= 0} { return [dict get $::devices [lindex $args 1]] }
    set all [list]
    foreach t $::targets {
        if {[catch {dict get $::props $t IS_OPENED} o] || !$o} { continue }
        foreach d [dict get $::devices $t] { lappend all $d }
    }
    return $all
}
proc current_hw_device {d} {}
proc set_property {name value obj} {
    note set $name $value
    if {[lsearch $::readonly $name] >= 0} { error "no property $name" }
}
proc program_hw_devices {d} {
    note program $d on $::target
    if {$::program_error ne ""} { error $::program_error }
}
proc refresh_hw_device {d} {
    note refresh $d
    if {$::refresh_error ne ""} { error $::refresh_error }
}
proc get_hw_ilas {args} { return $::ilas }
proc get_property {name obj} {
    if {![dict exists $::props $obj $name]} { error "no property $name" }
    return [dict get $::props $obj $name]
}
set props [dict create]
set devices [dict create]
foreach v {out calls servers server targets target connect_error open_error program_error
        refresh_error ilas readonly} { set $v "" }
"""

_URL = "localhost:3121"
_A, _B = f"{_URL}/xilinx_tcf/Digilent/A", f"{_URL}/xilinx_tcf/Digilent/B"
_HINT = (
    "没有找到开发板。请检查：1. 板子已上电，USB 已插好；2. 下载线驱动已安装；"
    "3. 没有别的 Vivado 或 Hardware Manager 占着下载器。"
)


class _Hardware:
    """假的板卡环境,可以直接当会话用。"""

    def __init__(self, targets=None):
        tkinter = pytest.importorskip("tkinter")
        self.tcl, self.error = tkinter.Tcl(), tkinter.TclError
        self.tcl.eval(_HW)
        targets = {_A: "xc7z020_1"} if targets is None else targets
        self.set(targets=tuple(targets))
        for target, devices in targets.items():
            self.tcl.call("dict", "set", "devices", target, devices)

    def set(self, **variables):
        for name, value in variables.items():
            self.tcl.setvar(name, value)
        return self

    def prop(self, obj, **props):
        for name, value in props.items():
            self.tcl.call("dict", "set", "props", obj, name.replace("__", "."), value)
        return self

    def connected(self, server=_URL, opened=()):
        self.tcl.call("lappend", "servers", server)
        self.set(server=server).prop(server, NAME=server)
        for target in opened:
            self.prop(target, IS_OPENED=1).set(target=target)
        return self

    @property
    def calls(self) -> list[str]:
        return [str(c) for c in self.tcl.splitlist(self.tcl.getvar("calls"))]

    async def execute(self, tcl, timeout):
        try:
            self.tcl.eval(tcl)
        except self.error as e:
            return TclResult(f"{self.tcl.getvar('out')}{e}", 1, True)
        return TclResult(self.tcl.getvar("out"), 0, False)


def _bit(tmp_path, part="7z020clg400"):
    bit = tmp_path / "top.bit"
    bit.write_bytes(_build_bit(part=part))
    return bit


def _ltx(path, ilas=1):
    cores = [{"name": f"u_ila_{i}", "type": "ILA_V3", "pins": []} for i in range(ilas)]
    path.write_text(json.dumps({"ltx_root": {"ltx_data": [{"debug_cores": cores}]}}))
    return path


async def _program(hardware, bit, **kwargs) -> str:
    with patch("vivado_mcp.tools.flow_tools._require_session", return_value=hardware):
        return await program_device(bitstream_path=str(bit), **kwargs)


async def test_first_connection_opens_and_programs(tmp_path):
    hw, bit = _Hardware(), _bit(tmp_path)
    result = await _program(hw, bit)
    assert result.strip() == "编程完成: xc7z020_1"
    assert hw.calls == [
        f"connect {_URL}", f"open {_A}", f"set PROGRAM.FILE {bit.as_posix()}",
        f"program xc7z020_1 on {_A}",
    ]


async def test_2019_1_uses_open_hw(tmp_path):
    """2019.1 及更早没有 open_hw_manager。"""
    hw = _Hardware()
    hw.tcl.eval("rename open_hw_manager {}; proc open_hw {} { note open_hw }")
    assert (await _program(hw, _bit(tmp_path))).strip() == "编程完成: xc7z020_1"
    assert hw.calls[0] == "open_hw"


async def test_newer_versions_do_not_need_open_hw(tmp_path):
    hw = _Hardware()
    hw.tcl.eval("proc open_hw_manager {} { note open_hw_manager }")
    assert "编程完成" in await _program(hw, _bit(tmp_path))
    assert hw.calls[0] == "open_hw_manager" and "open_hw" not in hw.calls


@pytest.mark.parametrize("message", ["license expired", 'invalid command name "helper"'])
async def test_other_open_hw_manager_errors_are_kept(tmp_path, message):
    hw = _Hardware()
    hw.tcl.setvar("message", message)
    hw.tcl.eval("proc open_hw_manager {} { error $::message }; proc open_hw {} { note open_hw }")
    result = await _program(hw, _bit(tmp_path))
    assert result.startswith("[ERROR]") and message in result
    assert "没有找到开发板" not in result and hw.calls == []


@pytest.mark.parametrize("server", [
    {"name": _URL}, {"name": "localhost", "SID": "TCP:lab-pc:3121"},
])
async def test_existing_connection_and_target_are_reused(tmp_path, server):
    name = server.pop("name")
    hw = _Hardware().connected(name, opened=[_A]).prop(name, **server)
    result = await _program(hw, _bit(tmp_path))
    assert "编程完成" in result and "沿用已打开的下载器" in result
    assert not any(c.startswith(("connect", "open")) for c in hw.calls)


async def test_second_download_works(tmp_path):
    hw, bit = _Hardware(), _bit(tmp_path)
    await _program(hw, bit)
    assert "编程完成" in await _program(hw, bit)
    assert len([c for c in hw.calls if c.startswith("connect")]) == 1


async def test_same_host_on_another_port_is_not_reused(tmp_path):
    hw = _Hardware().connected("localhost").prop("localhost", SID="TCP:lab-pc:3122")
    await _program(hw, _bit(tmp_path))
    assert f"connect {_URL}" in hw.calls


async def test_only_uses_targets_of_the_requested_server(tmp_path):
    other = "labpc:3121/xilinx_tcf/Digilent/X"
    hw = _Hardware({other: "xc7z020_1", _A: "xc7z020_1"}).connected("labpc:3121", opened=[other])
    assert "编程完成" in await _program(hw, _bit(tmp_path))
    assert hw.calls[-1] == f"program xc7z020_1 on {_A}"


async def test_requested_target_wins_over_the_open_one(tmp_path):
    """另一个下载器还开着时,不能按它上面的器件来选。"""
    hw = _Hardware({_A: "xc7z020_1", _B: "arm_dap_0 xc7z020_9"}).connected(opened=[_A])
    result = await _program(hw, _bit(tmp_path), target="*/B")
    assert hw.calls[-1] == f"program xc7z020_9 on {_B}"
    assert "JTAG 链上的全部器件: arm_dap_0 xc7z020_9" in result


async def test_open_target_is_preferred_when_several_match(tmp_path):
    hw = _Hardware({_A: "xc7z020_1", _B: "xc7z020_1"}).connected(opened=[_B])
    result = await _program(hw, _bit(tmp_path))
    assert hw.calls[-1].endswith(_B) and f"使用 {_B}" in result


@pytest.mark.parametrize("state", [
    {"connect_error": "ERROR: cannot connect"}, {"open_error": "ERROR: No devices detected"},
])
async def test_connection_failure_keeps_vivado_error_and_adds_checks(tmp_path, state):
    result = await _program(_Hardware().set(**state), _bit(tmp_path))
    original = next(iter(state.values()))
    assert result.startswith("[ERROR]") and f"{original}\n{_HINT}" in result
    # 服务器连上了、只是下载器打不开时,不用提 hw_server
    assert ("手动运行 Vivado 自带的 hw_server" in result) == ("connect_error" in state)


async def test_remote_connection_failure_does_not_suggest_local_hw_server(tmp_path):
    hw = _Hardware().set(connect_error="ERROR: cannot connect")
    result = await _program(hw, _bit(tmp_path), hw_server_url="lab-pc")
    assert result.endswith(_HINT)


async def test_no_target_adds_checks(tmp_path):
    result = await _program(_Hardware({}), _bit(tmp_path))
    assert result.startswith("[ERROR]") and result.endswith(_HINT)


async def test_other_failures_do_not_mention_the_board(tmp_path):
    bit = _bit(tmp_path)
    wrong_target = await _program(_Hardware(), bit, target="*/nope")
    assert "没有名字匹配 */nope 的下载器" in wrong_target and _A in wrong_target
    no_fpga = await _program(_Hardware({_A: "arm_dap_0"}), bit)
    mismatch = await _program(_Hardware().set(program_error="IDCODE mismatch"), bit)
    assert "IDCODE mismatch" in mismatch
    for result in (wrong_target, no_fpga, mismatch):
        assert result.startswith("[ERROR]") and "没有找到开发板" not in result


# ---------------------------------------------------------------------- #
#  探针文件
# ---------------------------------------------------------------------- #


def _with_ila(**props):
    return _Hardware().set(ilas="hw_ila_1").prop(
        "hw_ila_1", CONTROL__DATA_DEPTH="1024", STATUS__CORE_STATUS="IDLE", **props)


@pytest.mark.parametrize("name_prop", ["CELL_NAME", "INSTANCE_NAME"])
async def test_same_name_probes_are_loaded(tmp_path, name_prop):
    bit, ltx = _bit(tmp_path), _ltx(tmp_path / "top.ltx")
    _ltx(tmp_path / "debug_nets.ltx")
    hw = _with_ila(**{name_prop: "u_ila_0"})
    result = await _program(hw, bit)
    assert "与比特流同名" in result and "[WARN]" not in result
    assert "hw_ila_1  实例: u_ila_0  深度: 1024  状态: IDLE" in result
    assert hw.calls[2:] == [
        f"set PROBES.FILE {ltx.as_posix()}", f"set FULL_PROBES.FILE {ltx.as_posix()}",
        f"set PROGRAM.FILE {bit.as_posix()}", f"program xc7z020_1 on {_A}", "refresh xc7z020_1",
    ]


async def test_only_probes_file_in_directory_is_loaded(tmp_path):
    _ltx(tmp_path / "debug_nets.ltx")
    result = await _program(_with_ila(), _bit(tmp_path))
    assert "debug_nets.ltx" in result and "唯一的 .ltx" in result


async def test_ambiguous_probes_are_not_guessed(tmp_path):
    for name in ("a.ltx", "b.ltx"):
        _ltx(tmp_path / name)
    hw = _with_ila()
    result = await _program(hw, _bit(tmp_path))
    assert "编程完成" in result and "有 2 个 .ltx" in result and "probes_file" in result
    assert not any("PROBES" in c or "refresh" in c for c in hw.calls)


async def test_explicit_probes_file(tmp_path):
    folder = tmp_path / "探针 [1]"
    folder.mkdir()
    ltx = _ltx(folder / "x.ltx")
    hw = _with_ila()
    result = await _program(hw, _bit(tmp_path), probes_file=str(ltx))
    assert "由 probes_file 指定" in result
    assert f"set PROBES.FILE {ltx.as_posix()}" in hw.calls


@pytest.mark.parametrize("name", ["missing.ltx", "top.bit"])
async def test_bad_explicit_probes_file_downloads_nothing(tmp_path, name):
    hw = _Hardware()
    result = await _program(hw, _bit(tmp_path), probes_file=str(tmp_path / name))
    assert result.startswith("[ERROR]") and "没有下载比特流" in result
    assert hw.calls == []


@pytest.mark.parametrize(("state", "expected"), [
    ({}, "检测到的 ILA 比探针文件里少"),
    ({"refresh_error": "boom"}, "读取 ILA 失败: boom"),
    ({"readonly": "PROBES.FILE", "ilas": "hw_ila_1"}, "设置探针文件失败"),
])
async def test_probe_problems_do_not_fail_the_download(tmp_path, state, expected):
    _ltx(tmp_path / "top.ltx")
    result = await _program(_Hardware().set(**state), _bit(tmp_path))
    assert not result.startswith("[ERROR]")
    assert "编程完成" in result and "[WARN]" in result and expected in result


async def test_old_version_without_full_probes_is_silent(tmp_path):
    _ltx(tmp_path / "top.ltx")
    result = await _program(_with_ila().set(readonly="FULL_PROBES.FILE"), _bit(tmp_path))
    assert "[WARN]" not in result


async def test_old_probes_are_cleared_when_there_is_no_ltx(tmp_path):
    hw = _Hardware().prop("xc7z020_1", PROBES__FILE="old.ltx", FULL_PROBES__FILE="")
    result = await _program(hw, _bit(tmp_path))
    assert "编程完成" in result and "已清除旧的探针文件设置(PROBES.FILE: old.ltx)" in result
    assert [c.strip() for c in hw.calls if "PROBES" in c] == ["set PROBES.FILE"]
    assert hw.calls[-1].startswith("program")


async def test_failure_to_clear_old_probes_is_only_a_warning(tmp_path):
    hw = _Hardware().set(readonly="PROBES.FILE").prop("xc7z020_1", PROBES__FILE="old.ltx")
    result = await _program(hw, _bit(tmp_path))
    assert "编程完成" in result and "[WARN]" in result and "old.ltx" in result


async def test_vio_only_design_does_not_warn(tmp_path):
    _ltx(tmp_path / "top.ltx", ilas=0)
    assert "[WARN]" not in await _program(_Hardware(), _bit(tmp_path))


# ---------------------------------------------------------------------- #
#  远程 hw_server
# ---------------------------------------------------------------------- #


async def test_unreachable_remote_server_is_explained(tmp_path):
    hw = _Hardware()
    with patch("asyncio.open_connection", side_effect=ConnectionRefusedError("refused")):
        result = await _program(hw, _bit(tmp_path), hw_server_url="lab-pc.test:3121")
    assert "连不上远程 hw_server lab-pc.test:3121" in result and "refused" in result
    assert hw.calls == []


async def test_reachable_remote_server_goes_on(tmp_path):
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    real = asyncio.open_connection

    async def redirect(host, port):
        return await real("127.0.0.1", port)

    url = f"lab-pc.test:{port}"
    async with server:
        with patch("asyncio.open_connection", side_effect=redirect):
            hw = _Hardware({f"{url}/x": "xc7z020_1"})
            assert "编程完成" in await _program(hw, _bit(tmp_path), hw_server_url=url)


@pytest.mark.parametrize("url", ["localhost:3121", "127.0.0.1:3121", "lab-pc"])
async def test_local_or_unclear_address_is_not_probed(tmp_path, url):
    with patch("asyncio.open_connection") as probe:
        await _program(_Hardware({f"{url}/x": "xc7z020_1"}), _bit(tmp_path), hw_server_url=url)
    probe.assert_not_called()


def test_flash_recipe_makes_flash_reachable_before_programming():
    recipe = program_device.__doc__
    assert recipe.index("PROGRAM.HW_CFGMEM_BITFILE") < recipe.index("program_hw_cfgmem")


@pytest.mark.parametrize(("hours", "warned"), [(3, False), (50, True)])
async def test_much_older_probes_file_gets_a_note(tmp_path, hours, warned):
    bit, ltx = _bit(tmp_path), _ltx(tmp_path / "old.ltx")
    stamp = bit.stat().st_mtime - hours * 3600
    os.utime(ltx, (stamp, stamp))
    result = await _program(_Hardware(), bit)
    assert "编程完成" in result
    assert ("可能不是同一次生成的" in result) is warned
