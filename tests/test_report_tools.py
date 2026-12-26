"""report_tools 工具层测试。

通过 mock VivadoSession 与 MCP Context,覆盖:
- get_utilization_report 的 detail 参数(C2:Block RAM 明细)与向后兼容
- get_utilization_report 的 health 参数:各阶段的内容,单项失败不影响其他项
- get_timing_report / check_bitstream_readiness / get_pre_commit_summary
  对 NA 时序摘要(无约束设计)的降级行为 —— 不崩溃、不假 PASS、不假 READY
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from vivado_mcp.vivado.session_manager import SessionManager
from vivado_mcp.vivado.tcl_utils import TclResult

_FIXTURES = Path(__file__).parent / "fixtures"


def _make_tcl_result(output: str, return_code: int = 0) -> TclResult:
    """构造 TclResult 实例。"""
    return TclResult(output=output, return_code=return_code, is_error=return_code != 0)


def _load_fixture(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


def _mock_context() -> MagicMock:
    ctx = MagicMock()
    ctx.report_progress = AsyncMock()
    ctx.request_context.lifespan_context.session_manager = SessionManager("/fake/vivado")
    return ctx


# 无时序约束设计的 report_timing_summary 摘要(数据行全 NA)
_NA_TIMING = """\
------------------------------------------------------------------------------------
| Design Timing Summary
| ---------------------
------------------------------------------------------------------------------------

    WNS(ns)      TNS(ns)  TNS Failing Endpoints  TNS Total Endpoints      WHS(ns)      THS(ns)  THS Failing Endpoints  THS Total Endpoints
    -------      -------  ---------------------  -------------------      -------      -------  ---------------------  -------------------
         NA           NA                     NA                   NA           NA           NA                     NA                   NA
"""  # noqa: E501

_STAGE_POST_ROUTE = (
    "VMCP_STAGE:stage=post-route"
    "|synth_status=synth_design Complete!"
    "|impl_status=route_design Complete!"
)

_PROJ_INFO = (
    "VMCP_PROJ:project_name=demo\n"
    "VMCP_PROJ:part=xc7a35tcpg236-1\n"
    "VMCP_PROJ:top=top\n"
    "VMCP_PROJ:synth_status=synth_design Complete!\n"
    "VMCP_PROJ:impl_status=route_design Complete!\n"
)

_FULL_TIMING = """Design : top
Device : xc7a35tcpg236-1
Design State : Fully Routed
| Design Timing Summary
WNS(ns) TNS(ns) TNS Failing Endpoints TNS Total Endpoints WHS(ns) THS(ns) THS Failing Endpoints THS Total Endpoints WPWS(ns) TPWS(ns) TPWS Failing Endpoints TPWS Total Endpoints
-------
0.1 0 0 150 0.1 0 0 150 0.2 0 0 2
"""  # noqa: E501


def _with_check_timing(name: str) -> str:
    """把真实的 check_timing 段插到摘要表之前(和 Vivado 的输出顺序一致)。"""
    marker = "Design Timing Summary"
    return _FULL_TIMING.replace(marker, _load_fixture(name) + "\n" + marker, 1)


class TestTimingEvidenceTools:
    @pytest.mark.asyncio
    async def test_offline_and_saved_baseline_need_no_session_or_writes(self, tmp_path):
        from vivado_mcp.tools.report_tools import get_timing_report

        path = tmp_path / "report.rpt"
        path.write_text(_FULL_TIMING, encoding="utf-8")
        with patch("vivado_mcp.tools.report_tools._require_session") as require:
            first = await get_timing_report(output_format="json", report_file=str(path))
            baseline = tmp_path / "before.json"
            baseline.write_text(first, encoding="utf-8")
            before_files = set(tmp_path.iterdir())
            second = json.loads(await get_timing_report(
                output_format="json", report_file=str(path), baseline_file=str(baseline),
            ))
        require.assert_not_called()
        assert set(tmp_path.iterdir()) == before_files
        assert second["comparison"]["status"] == "observational"
        assert second["comparison"]["authoritative"] is False
        assert second["provenance"]["source"] == "report_file"

    @pytest.mark.asyncio
    async def test_missing_baseline_does_not_overwrite_main_verdict(self, tmp_path):
        from vivado_mcp.tools.report_tools import get_timing_report

        path = tmp_path / "report.rpt"
        path.write_text(_FULL_TIMING, encoding="utf-8")
        data = json.loads(await get_timing_report(
            output_format="json", report_file=str(path), baseline_file=str(tmp_path / "absent"),
        ))
        assert data["verdict"]["status"] == "met_observed_checks"
        assert data["comparison"]["status"] == "error"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["bad\x00path.rpt", "missing.rpt"])
    async def test_bad_file_paths_are_json_errors(self, path):
        from vivado_mcp.tools.report_tools import get_timing_report

        data = json.loads(await get_timing_report(output_format="json", report_file=path))
        assert data["parse_status"] == "error"
        assert data["error"]

    @pytest.mark.asyncio
    async def test_no_session_is_json_and_positional_context_remains_compatible(self):
        from vivado_mcp.tools.report_tools import get_timing_report

        ctx = _mock_context()
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=None) as require:
            data = json.loads(await get_timing_report("named", ctx, output_format="json"))
        require.assert_called_once_with(ctx, "named")
        assert data["parse_status"] == "error"

    @pytest.mark.asyncio
    async def test_live_command_failure_is_json(self):
        from vivado_mcp.tools.report_tools import get_timing_report

        session = AsyncMock()
        session.execute.side_effect = [
            _make_tcl_result(_STAGE_POST_ROUTE), _make_tcl_result("failed", 1),
        ]
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
            data = json.loads(await get_timing_report(ctx=_mock_context(), output_format="json"))
        assert data["parse_status"] == "error"
        assert "rc=1" in data["error"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("row", [
        "0.1 1 0 150 0.1 0 0 150 0.2 0 0 2",
        "0.1 0 0 150 0.1 0 0 150 -0.2 NA 1 2",
    ])
    async def test_text_cannot_say_pass_when_evidence_does_not(self, tmp_path, row):
        from vivado_mcp.tools.report_tools import get_timing_report

        path = tmp_path / "report.rpt"
        path.write_text(_FULL_TIMING.replace("0.1 0 0 150 0.1 0 0 150 0.2 0 0 2", row))
        text = await get_timing_report(report_file=str(path))
        assert "PASS" not in text


class TestReadinessEvidence:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("pre,report,ready", [
        ("route_design Complete!,critical_warnings=0\nVMCP_PRE_BIT_TOP:top", _FULL_TIMING, True),
        ("route_design Complete!,critical_warnings=-1\nVMCP_PRE_BIT_TOP:top", _FULL_TIMING, False),
        ("UNKNOWN,critical_warnings=0", _FULL_TIMING, False),
        ("write_bitstream Running,critical_warnings=0", _FULL_TIMING, False),
        ("write_bitstream ERROR,critical_warnings=0", _FULL_TIMING, False),
        ("route_design Complete!,critical_warnings=0\nVMCP_PRE_BIT_TOP:other", _FULL_TIMING, False),
        ("route_design Complete!,critical_warnings=0\nVMCP_PRE_BIT_TOP:top",
         _FULL_TIMING.replace("Fully Routed", "Synthesized"), False),
        ("route_design Complete!,critical_warnings=0\nVMCP_PRE_BIT_TOP:top",
         _FULL_TIMING.replace("0.1 0 0 150 0.1 0 0 150 0.2 0 0 2", "0 0 0 0 0 0 0 0"), False),
    ])
    async def test_only_complete_matched_evidence_can_be_ready(self, pre, report, ready):
        from vivado_mcp.tools.report_tools import check_bitstream_readiness

        session = AsyncMock()
        session.execute.side_effect = [
            _make_tcl_result("VMCP_PRE_BIT:status=" + pre), _make_tcl_result(report),
        ]
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
            result = await check_bitstream_readiness(ctx=_mock_context())
        assert ("READY" in result) is ready

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name,no_clock,endpoints", [
        ("check_timing_2019_2.txt", 116, 168), ("check_timing_2024_2.txt", 117, 298),
    ])
    async def test_unclocked_registers_are_not_ready(self, name, no_clock, endpoints):
        """摘要全部满足,但没有时钟的寄存器根本没参与分析(来源见 test_timing_evidence.py)。"""
        from vivado_mcp.tools.report_tools import check_bitstream_readiness

        session = AsyncMock()
        session.execute.side_effect = [
            _make_tcl_result("VMCP_PRE_BIT:status=route_design Complete!,critical_warnings=0\n"
                             "VMCP_PRE_BIT_TOP:top"),
            _make_tcl_result(_with_check_timing(name)),
        ]
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
            result = await check_bitstream_readiness(ctx=_mock_context())
        assert "READY" not in result
        assert "WARN" in result
        assert str(no_clock) in result
        assert str(endpoints) in result

    @pytest.mark.asyncio
    async def test_zero_check_timing_counts_stay_ready(self):
        from vivado_mcp.tools.report_tools import check_bitstream_readiness

        clean = re.sub(r"There are \d+", "There are 0", _with_check_timing(
            "check_timing_2019_2.txt"))
        session = AsyncMock()
        session.execute.side_effect = [
            _make_tcl_result("VMCP_PRE_BIT:status=route_design Complete!,critical_warnings=0\n"
                             "VMCP_PRE_BIT_TOP:top"),
            _make_tcl_result(clean),
        ]
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
            result = await check_bitstream_readiness(ctx=_mock_context())
        assert "READY" in result

    @pytest.mark.asyncio
    async def test_timing_report_text_mentions_unclocked_registers(self, tmp_path):
        from vivado_mcp.tools.report_tools import get_timing_report

        path = tmp_path / "report.rpt"
        path.write_text(_with_check_timing("check_timing_2024_2.txt"), encoding="utf-8")
        text = await get_timing_report(report_file=str(path))
        assert "117" in text
        assert "298" in text

    @pytest.mark.asyncio
    async def test_preflight_command_error_cannot_use_success_looking_payload(self):
        from vivado_mcp.tools.report_tools import check_bitstream_readiness

        session = AsyncMock()
        session.execute.return_value = _make_tcl_result(
            "VMCP_PRE_BIT:status=route_design Complete!,critical_warnings=0", 1,
        )
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
            result = await check_bitstream_readiness(ctx=_mock_context())
        assert "READY" not in result
        assert "rc=1" in result
        assert session.execute.await_count == 1


# ====================================================================== #
#  get_utilization_report: detail 参数(C2)
# ====================================================================== #


class TestGetUtilizationReportDetail:
    @pytest.mark.asyncio
    async def test_default_no_bram_detail_section(self):
        """detail 默认 False:输出保持原有格式,无 Block RAM 明细段。"""
        from vivado_mcp.tools.report_tools import get_utilization_report

        session = AsyncMock()
        session.execute = AsyncMock(
            return_value=_make_tcl_result(_load_fixture("sample_report_utilization.txt"))
        )
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
            result = await get_utilization_report(ctx=_mock_context())

        assert "资源占用摘要" in result
        assert "Slice LUTs" in result
        assert "Block RAM 明细" not in result

    @pytest.mark.asyncio
    async def test_detail_true_appends_bram_section(self):
        """detail=True:末尾追加 RAMB36/FIFO* / RAMB36E1 only / RAMB18 明细。"""
        from vivado_mcp.tools.report_tools import get_utilization_report

        session = AsyncMock()
        session.execute = AsyncMock(
            return_value=_make_tcl_result(_load_fixture("sample_report_utilization.txt"))
        )
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
            result = await get_utilization_report(detail=True, ctx=_mock_context())

        assert "Block RAM 明细" in result
        assert "RAMB36/FIFO*" in result
        assert "RAMB36E1 only" in result
        assert "RAMB18" in result

    @pytest.mark.asyncio
    async def test_error_passthrough(self):
        """report_utilization 失败时返回 [ERROR] 而不是把错误文本喂给 parser。"""
        from vivado_mcp.tools.report_tools import get_utilization_report

        session = AsyncMock()
        session.execute = AsyncMock(
            return_value=_make_tcl_result("ERROR: no open design", return_code=1)
        )
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
            result = await get_utilization_report(ctx=_mock_context())

        assert "[ERROR]" in result


# ====================================================================== #
#  get_utilization_report: health 参数
# ====================================================================== #


def _route_lines(name: str) -> str:
    return "\n".join(
        f"VMCP_TIMING_ROUTE:{line}" for line in _load_fixture(name).splitlines()
    )


class TestGetUtilizationReportHealth:
    _ROUTED = _route_lines("timing_route_status_routed_2019.txt")
    _SYNTH = _route_lines("timing_route_status_synth_2019.txt")

    async def _run(self, **changes):
        """按命令返回样例;值为异常时抛出,为 TclResult 时原样返回。"""
        from vivado_mcp.tools.report_tools import get_utilization_report

        replies = {
            "stage": f"VMCP_OPEN_RUN:impl_1\n{self._ROUTED}",
            "util": _load_fixture("sample_report_utilization.txt"),
            "power": _load_fixture("power_routed_2019.txt"),
            "congestion": _load_fixture("congestion_ug906_2019_1.txt"),
            "modules": _load_fixture("utilization_hierarchical_2019.txt"),
        } | changes
        asked = []

        async def execute(command, timeout):
            key = (
                "modules" if "-hierarchical" in command
                else "util" if command.startswith("report_utilization")
                else "power" if command.startswith("report_power")
                else "congestion" if "-congestion" in command
                else "stage"
            )
            asked.append(key)
            reply = replies[key]
            if isinstance(reply, Exception):
                raise reply
            return reply if isinstance(reply, TclResult) else _make_tcl_result(reply)

        session = AsyncMock()
        session.execute = execute
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
            return await get_utilization_report(health=True, ctx=_mock_context()), asked

    @pytest.mark.asyncio
    async def test_one_call_covers_everything(self):
        out, asked = await self._run()
        assert out.startswith("结论: 需要注意 1 项: 布线拥塞最高 6 级。")
        assert "打开的是 impl_1。设计阶段: 布线后" in out
        for text in ("总功耗 6.506 W", "结温 36.6 °C", "i_program_counter", "Slice LUTs"):
            assert text in out
        assert sorted(asked) == ["congestion", "modules", "power", "stage", "util"]

    @pytest.mark.asyncio
    async def test_default_skips_the_slow_reports(self):
        from vivado_mcp.tools.report_tools import get_utilization_report

        session = AsyncMock()
        session.execute.return_value = _make_tcl_result(
            _load_fixture("sample_report_utilization.txt"))
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
            out = await get_utilization_report(ctx=_mock_context())
        # 另一条只是查打开的是哪个 run,不生成报告
        reports = [c.args[0] for c in session.execute.await_args_list
                   if c.args[0].startswith("report_")]
        assert reports == ["report_utilization -return_string"]
        assert "结论" not in out

    @pytest.mark.asyncio
    async def test_synthesized_design_skips_congestion(self):
        util = _load_fixture("sample_report_utilization.txt")
        out, asked = await self._run(
            util=util.replace("Design State : Routed", "Design State : Synthesized"),
            stage=self._SYNTH)
        assert "congestion" not in asked
        assert "设计阶段: 综合后" in out
        assert "拥塞要等布局布线后才能查" in out

    @pytest.mark.asyncio
    async def test_placed_design_uses_report_header(self):
        util = _load_fixture("sample_report_utilization.txt")
        out, asked = await self._run(
            util=util.replace("Design State : Routed", "Design State : Fully Placed"), stage="")
        assert "congestion" in asked
        assert "设计阶段: 布局后" in out

    @pytest.mark.asyncio
    async def test_stage_falls_back_to_route_status(self):
        util = _load_fixture("sample_report_utilization.txt")
        out, asked = await self._run(
            util=util.replace("| Design State : Routed\n", ""), stage=self._SYNTH)
        assert "congestion" not in asked
        assert "设计阶段: 综合后" in out

    @pytest.mark.asyncio
    @pytest.mark.parametrize("key,kept", [
        ("util", "总功耗 6.506 W"), ("power", "Slice LUTs"),
        ("congestion", "总功耗 6.506 W"), ("modules", "总功耗 6.506 W"),
        ("stage", "设计阶段: 布线后"),
    ])
    @pytest.mark.parametrize("failure", [
        _make_tcl_result("ERROR: broken here", 1), RuntimeError("broken here"),
    ])
    async def test_one_failure_does_not_stop_the_rest(self, key, kept, failure):
        out, asked = await self._run(**{key: failure})
        assert kept in out
        assert len(asked) == 5
        if key != "stage":
            assert "没有读出来" in out and "broken here" in out

    @pytest.mark.asyncio
    async def test_empty_report_is_not_success(self):
        out, _ = await self._run(congestion="  \n")
        assert "Vivado 返回了空的报告" in out
        assert "拥塞没有读全，不能算作没有问题" in out

    @pytest.mark.asyncio
    @pytest.mark.parametrize("message", [
        "ERROR: [Common 17-53] User Exception: No open design. Please open an "
        "elaborated, synthesized or implemented design before executing this command.",
        "ERROR: [Common 17-53] User Exception: No open project. Please create or open "
        "a project before executing this command.",  # 2019.1 实测
    ])
    async def test_no_open_design(self, message):
        out, asked = await self._run(util=_make_tcl_result(message, 1))
        assert out.startswith("[ERROR] 没有打开的设计")
        assert "open_run impl_1" in out
        assert asked == ["util"]

    @pytest.mark.asyncio
    async def test_stale_run_is_reported(self):
        out, _ = await self._run(
            stage=f"VMCP_OPEN_RUN:impl_1\nVMCP_RUN_STALE:impl_1\n{self._ROUTED}")
        assert "impl_1 的结果已过期" in out


# ====================================================================== #
#  get_timing_report: NA 摘要(无约束设计)
# ====================================================================== #


class TestGetTimingReportNa:
    @pytest.mark.asyncio
    async def test_na_no_crash_no_false_pass(self):
        """NA 摘要不再 float('NA') 崩溃,且不显示 PASS,解释真实原因。"""
        from vivado_mcp.tools.report_tools import get_timing_report

        session = AsyncMock()
        session.execute = AsyncMock(
            side_effect=[
                _make_tcl_result(_STAGE_POST_ROUTE),  # QUERY_DESIGN_STAGE
                _make_tcl_result(_NA_TIMING),         # report_timing_summary
            ]
        )
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
            result = await get_timing_report(ctx=_mock_context())

        assert "[ERROR]" not in result
        assert "PASS" not in result
        assert "无时序" in result
        # NA(timing_met=False 但 parse_status 非 ok)不应触发第三次违例路径查询
        assert session.execute.await_count == 2

    @pytest.mark.asyncio
    async def test_unrecognized_format_marked_degraded(self):
        """格式不识别时输出 [DEGRADED],不默认 PASS。"""
        from vivado_mcp.tools.report_tools import get_timing_report

        session = AsyncMock()
        session.execute = AsyncMock(
            side_effect=[
                _make_tcl_result(_STAGE_POST_ROUTE),
                _make_tcl_result("完全不是时序报告的输出"),
            ]
        )
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
            result = await get_timing_report(ctx=_mock_context())

        assert "[DEGRADED]" in result
        assert "PASS" not in result
        assert session.execute.await_count == 2


# ====================================================================== #
#  check_bitstream_readiness: NA 时序不参与 READY/BLOCK 判定
# ====================================================================== #


class TestCheckBitstreamReadinessNa:
    _PRE_OK = "VMCP_PRE_BIT:status=route_design Complete!,critical_warnings=0"

    @pytest.mark.asyncio
    async def test_na_timing_degrades_to_warn(self, caplog):
        """NA 摘要 → 时序不可读,verdict 为 WARN(显示原因),不是假 READY/假 BLOCK。"""
        import logging

        from vivado_mcp.tools.report_tools import check_bitstream_readiness

        session = AsyncMock()
        session.execute = AsyncMock(
            side_effect=[
                _make_tcl_result(self._PRE_OK),
                _make_tcl_result(_NA_TIMING),
            ]
        )
        with caplog.at_level(logging.WARNING, logger="vivado_mcp.tools.report_tools"):
            with patch(
                "vivado_mcp.tools.report_tools._require_session", return_value=session
            ):
                result = await check_bitstream_readiness(ctx=_mock_context())

        assert "WARN" in result
        assert "READY" not in result
        assert "BLOCK" not in result
        assert "未能读取时序摘要" in result
        assert "无时序约束" in result  # 具体原因可见
        # NA = 数据本来就不存在,不是子查询失败 → 不附 [DEGRADED] 标记
        assert "[DEGRADED]" not in result
        # 降级原因写进了日志(spec §5:caplog 断言具体原因)
        assert any("no_timing_data" in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_unrecognized_timing_marks_degraded(self, caplog):
        """时序报告格式不识别(解析失败)→ 判定不可信,verdict 行附 [DEGRADED] 标记。"""
        import logging

        from vivado_mcp.tools.report_tools import check_bitstream_readiness

        session = AsyncMock()
        session.execute = AsyncMock(
            side_effect=[
                _make_tcl_result(self._PRE_OK),
                _make_tcl_result("完全不是时序报告的输出"),
            ]
        )
        with caplog.at_level(logging.WARNING, logger="vivado_mcp.tools.report_tools"):
            with patch(
                "vivado_mcp.tools.report_tools._require_session", return_value=session
            ):
                result = await check_bitstream_readiness(ctx=_mock_context())

        assert "[DEGRADED]" in result
        assert "WARN" in result
        assert "READY" not in result
        assert "格式不识别" in result  # 具体原因可见
        assert any("unrecognized" in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_timing_query_rc_error_marks_degraded(self):
        """report_timing_summary rc 非 0(子查询失败)→ verdict 行附 [DEGRADED] 标记。"""
        from vivado_mcp.tools.report_tools import check_bitstream_readiness

        session = AsyncMock()
        session.execute = AsyncMock(
            side_effect=[
                _make_tcl_result(self._PRE_OK),
                _make_tcl_result("ERROR: no open design", return_code=1),
            ]
        )
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
            result = await check_bitstream_readiness(ctx=_mock_context())

        assert "[DEGRADED]" in result
        assert "WARN" in result
        assert "READY" not in result
        assert "rc=1" in result  # 具体原因可见

    @pytest.mark.asyncio
    async def test_run_complete_without_report_stage_is_not_ready(self):
        """run 完成不能替代报告阶段与 pulse-width 证据。"""
        from vivado_mcp.tools.report_tools import check_bitstream_readiness

        session = AsyncMock()
        session.execute = AsyncMock(
            side_effect=[
                _make_tcl_result(self._PRE_OK),
                _make_tcl_result(_load_fixture("sample_report_timing.txt")),
            ]
        )
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
            result = await check_bitstream_readiness(ctx=_mock_context())

        assert "READY" not in result
        assert "unknown" in result
        assert "[DEGRADED]" in result


# ====================================================================== #
#  get_pre_commit_summary: NA 时序 → DEGRADED,不假 READY
# ====================================================================== #


# 2019.1 的时序报告头没有 Design State,阶段从布线状态判断
_ROUTED = """\
VMCP_TIMING_ROUTE:   # of logical nets.......................... :         100 :
VMCP_TIMING_ROUTE:       # of nets not needing routing.......... :          40 :
VMCP_TIMING_ROUTE:       # of routable nets..................... :          60 :
VMCP_TIMING_ROUTE:           # of fully routed nets............. :          60 :
VMCP_TIMING_ROUTE:       # of nets with routing errors.......... :           0 :
"""
_UNPLACED = """\
VMCP_TIMING_ROUTE:   # of logical nets.......................... :         100 :
VMCP_TIMING_ROUTE:       # of nets with no placed pins.......... :         100 :
VMCP_TIMING_ROUTE:       # of nets not needing routing.......... :           0 :
VMCP_TIMING_ROUTE:       # of routable nets..................... :           0 :
VMCP_TIMING_ROUTE:       # of nets with routing errors.......... :           0 :
"""


class TestPreCommitSummaryNa:
    @pytest.mark.asyncio
    async def test_na_timing_marks_degraded(self, caplog):
        """NA 摘要计入采样失败,verdict 从 READY 降级为 DEGRADED。"""
        import logging

        from vivado_mcp.tools.report_tools import get_pre_commit_summary

        session = AsyncMock()
        session.execute = AsyncMock(
            side_effect=[
                _make_tcl_result(_PROJ_INFO),                                  # 项目信息
                _make_tcl_result(_NA_TIMING),                                  # 时序 → NA
                _make_tcl_result(_load_fixture("sample_report_utilization.txt")),  # 资源
                _make_tcl_result("VMCP_DIAG:errors=0,critical_warnings=0,warnings=0"),
            ]
        )
        with caplog.at_level(logging.WARNING, logger="vivado_mcp.tools.report_tools"):
            with patch(
                "vivado_mcp.tools.report_tools._require_session", return_value=session
            ):
                result = await get_pre_commit_summary(ctx=_mock_context())

        assert "[DEGRADED]" in result
        assert "时序解析降级" in result
        assert "[READY]" not in result
        # 降级原因写进了日志(spec §5:caplog 断言具体原因)
        assert any("时序摘要解析降级" in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_util_parse_error_marks_degraded(self, caplog):
        """资源报告格式不识别 → 计入采样失败 + 日志告警 + 资源段不渲染,
        verdict 落 DEGRADED,不再假 READY(比照时序分支的处理)。"""
        import logging

        from vivado_mcp.tools.report_tools import get_pre_commit_summary

        # 有表格行但表头不识别 → parse_utilization 置 parse_error
        bad_util = (
            "+------------+------+\n"
            "| Site Type  | Cnt  |\n"
            "+------------+------+\n"
            "| Slice LUTs | 1440 |\n"
            "+------------+------+\n"
        )
        session = AsyncMock()
        session.execute = AsyncMock(
            side_effect=[
                _make_tcl_result(_PROJ_INFO),                                # 项目信息
                _make_tcl_result(_load_fixture("sample_report_timing.txt")),  # 时序 OK
                _make_tcl_result(_ROUTED),                                   # 已布线
                _make_tcl_result(bad_util),                                  # 资源 → 格式不识别
                _make_tcl_result("VMCP_DIAG:errors=0,critical_warnings=0,warnings=0"),
            ]
        )
        with caplog.at_level(logging.WARNING, logger="vivado_mcp.tools.report_tools"):
            with patch(
                "vivado_mcp.tools.report_tools._require_session", return_value=session
            ):
                result = await get_pre_commit_summary(ctx=_mock_context())

        assert "[DEGRADED]" in result
        assert "[READY]" not in result          # 不再假 READY
        assert "资源解析降级" in result
        assert "- 资源:" not in result          # 资源段不渲染(空数据不能装有数据)
        # 降级原因写进了日志(spec §5:caplog 断言具体原因)
        assert any("资源报告解析降级" in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_ultrascale_luts_and_uram_are_listed(self):
        """UltraScale 的 CLB LUTs / URAM 也要进摘要(命名来源见 test_util_parser.py)。"""
        from vivado_mcp.tools.report_tools import get_pre_commit_summary

        util = (
            "| Site Type | Used | Fixed | Prohibited | Available | Util% |\n"
            "| CLB LUTs | 91 | 0 | 0 | 1728000 | <0.01 |\n"
            "| CLB Registers | 104 | 0 | 0 | 3456000 | <0.01 |\n"
            "| Block RAM Tile | 1 | 0 | 0 | 2688 | 0.04 |\n"
            "| URAM | 0 | 0 | 0 | 1280 | 0.00 |\n"
        )
        session = AsyncMock()
        session.execute = AsyncMock(side_effect=[
            _make_tcl_result(_PROJ_INFO),
            _make_tcl_result(_load_fixture("sample_report_timing.txt")),
            _make_tcl_result(_ROUTED),
            _make_tcl_result(util),
            _make_tcl_result("VMCP_DIAG:errors=0,critical_warnings=0,warnings=0"),
        ])
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
            result = await get_pre_commit_summary(ctx=_mock_context())

        for name in ("CLB LUTs", "CLB Registers", "Block RAM Tile", "URAM"):
            assert f"`{name}`" in result

    @pytest.mark.asyncio
    async def test_unclocked_registers_are_a_risk(self):
        from vivado_mcp.tools.report_tools import get_pre_commit_summary

        session = AsyncMock()
        session.execute = AsyncMock(side_effect=[
            _make_tcl_result(_PROJ_INFO),
            _make_tcl_result(_with_check_timing("check_timing_2024_2.txt")),
            _make_tcl_result(_ROUTED),
            _make_tcl_result(_load_fixture("sample_report_utilization.txt")),
            _make_tcl_result("VMCP_DIAG:errors=0,critical_warnings=0,warnings=0"),
        ])
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
            result = await get_pre_commit_summary(ctx=_mock_context())
        assert "[WARN]" in result
        assert "117" in result

    @pytest.mark.asyncio
    async def test_ok_timing_stays_ready(self):
        """positive 对照:四项采样全部成功且无问题 → READY。"""
        from vivado_mcp.tools.report_tools import get_pre_commit_summary

        session = AsyncMock()
        session.execute = AsyncMock(
            side_effect=[
                _make_tcl_result(_PROJ_INFO),
                _make_tcl_result(_load_fixture("sample_report_timing.txt")),
                _make_tcl_result(_ROUTED),
                _make_tcl_result(_load_fixture("sample_report_utilization.txt")),
                _make_tcl_result("VMCP_DIAG:errors=0,critical_warnings=0,warnings=0"),
            ]
        )
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
            result = await get_pre_commit_summary(ctx=_mock_context())

        assert "[READY]" in result
        assert "DEGRADED" not in result

    async def _summary(self, *, proj=_PROJ_INFO, stage=_ROUTED, cw=0, impl_run="impl_1", run=""):
        from vivado_mcp.tools.report_tools import get_pre_commit_summary

        async def execute(tcl, timeout=0):
            if "VMCP_PROJ_DONE" in tcl:
                return _make_tcl_result(proj)
            if "VMCP_POLL" in tcl:
                return _make_tcl_result(f"VMCP_POLL|{run}|100%|")
            if tcl.startswith("report_timing_summary"):
                return _make_tcl_result(_load_fixture("sample_report_timing.txt"))
            if "VMCP_TIMING_ROUTE" in tcl:
                return _make_tcl_result(stage)
            if tcl.startswith("report_utilization"):
                return _make_tcl_result(_load_fixture("sample_report_utilization.txt"))
            return _make_tcl_result(f"VMCP_DIAG:errors=0,critical_warnings={cw},warnings=0")

        session = AsyncMock()
        session.execute = execute
        with patch("vivado_mcp.tools.report_tools._require_session", return_value=session):
            return await get_pre_commit_summary(impl_run=impl_run, ctx=_mock_context())

    @pytest.mark.parametrize(
        ("stage", "reason"),
        [(_UNPLACED, "时序来自 post-synth 阶段"), ("", "无法确认时序是不是布线后的结果")],
    )
    async def test_estimated_timing_is_not_ready(self, stage, reason):
        """只跑完综合时的时序是估算值,以前照样判 READY。"""
        result = await self._summary(stage=stage)
        assert "[WARN]" in result
        assert reason in result

    @pytest.mark.parametrize(
        ("cw", "verdict"), [(0, "READY"), (1, "WARN"), (4, "WARN"), (5, "BLOCK")]
    )
    async def test_cw_threshold_matches_bitstream_check(self, cw, verdict):
        """和 check_bitstream_readiness 用同一个门槛,以前 1~5 条都是 READY。"""
        assert f"[{verdict}]" in await self._summary(cw=cw)

    async def test_other_run_shows_its_own_status(self):
        """以前查 impl_2 时显示的是 impl_1 的状态。"""
        result = await self._summary(
            impl_run="impl_2", run="route_design Complete, Failed Nets!"
        )
        assert "实现: route_design Complete, Failed Nets!" in result
        assert "impl_2 有网络没有布通" in result
        assert "[BLOCK]" in result
