"""program_device 选器件:Zynq 的 JTAG 链上第一个常是不能编程的 arm_dap。"""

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
