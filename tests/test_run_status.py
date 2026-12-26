"""run STATUS 的读法。取值核对自 Vivado 2019.1 的 librdi_runs.dll。"""

import pytest

from vivado_mcp.analysis import run_status
from vivado_mcp.analysis.run_progress_parser import format_run_progress, parse_run_progress
from vivado_mcp.analysis.timing_evidence import format_readiness_evidence
from vivado_mcp.analysis.warning_parser import parse_pre_bitstream

TIMING = "route_design Complete, Failed Timing!"
NETS = "route_design Complete, Failed Nets!"
BOTH = "route_design Complete, Failed Timing & Nets!"
POST_ROUTE = "phys_opt_design (Post-Route) Complete!"


@pytest.mark.parametrize(
    ("status", "step", "routed", "failures"),
    [
        ("synth_design Complete!", "synth_design", False, []),
        ("place_design Complete!", "place_design", False, []),
        ("route_design Complete!", "route_design", True, []),
        (TIMING, "route_design", True, ["时序不满足"]),
        (NETS, "route_design", True, ["有网络没有布通"]),
        (BOTH, "route_design", True, ["时序不满足", "有网络没有布通"]),
        (POST_ROUTE, "phys_opt_design (Post-Route)", True, []),
        ("write_bitstream Complete!", "write_bitstream", True, []),
    ],
)
def test_complete_states(status, step, routed, failures):
    assert run_status.is_complete(status)
    assert run_status.completed_step(status) == step
    assert run_status.is_routed(status) is routed
    assert run_status.failures(status) == failures


@pytest.mark.parametrize(
    "status",
    ["", "Not started", "No run", "Queued...", "Running route_design...",
     "place_design ERROR", "write_bitstream ERROR", "route_design Canceled"],
)
def test_other_states_are_not_complete(status):
    assert not run_status.is_complete(status)
    assert not run_status.is_routed(status)
    assert run_status.completed_step(status) == ""


def test_other_predicates():
    assert run_status.is_canceled("route_design Canceled")
    assert run_status.is_error("place_design ERROR")
    assert run_status.is_running("Queued...") and run_status.is_running("Running place_design...")
    assert all(run_status.is_not_started(s) for s in ("", "Not started", "No run"))


def _pre_bit(status: str, cw: int = 0) -> str:
    return (
        f"VMCP_PRE_BIT:status={status},critical_warnings={cw}\n"
        "VMCP_PRE_BIT_TOP:top\nVMCP_PRE_BIT_DONE"
    )


def test_pre_bitstream_status_may_contain_a_comma():
    """以前按逗号截断,状态和 CW 数都变成读不出。"""
    assert parse_pre_bitstream(_pre_bit(BOTH, 3))[:2] == (BOTH, 3)


@pytest.mark.parametrize(
    ("status", "reason"), [(TIMING, "时序不满足"), (NETS, "有网络没有布通")]
)
def test_readiness_blocks_and_says_why(status, reason):
    text, _ = format_readiness_evidence(_pre_bit(status), None, "未查询", "impl_1")
    assert "BLOCK" in text
    assert f"impl_1 已布线,但{reason}" in text
    assert "未完成布线" not in text


def test_readiness_accepts_post_route_phys_opt():
    text, _ = format_readiness_evidence(_pre_bit(POST_ROUTE), None, "未查询", "impl_1")
    assert "未完成布线" not in text


@pytest.mark.parametrize(
    ("status", "label", "advice"),
    [
        (TIMING, "已完成、时序不满足", "get_timing_report"),
        (NETS, "已完成、有网络没有布通", "report_route_status"),
        (POST_ROUTE, "已完成", "get_next_suggestion"),
        ("route_design Canceled", "已取消", ""),
    ],
)
def test_progress_report_label(status, label, advice):
    raw = f"VMCP_RUN:status={status}\nVMCP_RUN:progress=100%\nVMCP_RUN:log_exists=1"
    text = format_run_progress(parse_run_progress(raw, "impl_1"))
    assert text.startswith(f"=== impl_1 运行进度: {label} ===")
    assert advice in text


def test_waiting_for_synthesis_is_not_called_not_started():
    """2019.1 实测:实现等综合时状态是 Queued...,还没有 runme.log。"""
    raw = "VMCP_RUN:status=Queued...\nVMCP_RUN:progress=0%\nVMCP_RUN:log_exists=0"
    text = format_run_progress(parse_run_progress(raw, "impl_1"))
    assert "未启动" not in text and "排队" in text
    raw = raw.replace("Queued...", "Not started")
    assert "可能未启动" in format_run_progress(parse_run_progress(raw, "impl_1"))
