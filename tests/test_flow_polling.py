"""综合 / 实现 / 比特流等待期间的失败处理。

run 在独立进程里跑,MCP 只是定时查状态。这里用假会话按脚本给出每次查询的结果,
验证哪些失败应当继续等、哪些必须立即报错,以及放弃等待时怎么告诉用户。
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from vivado_mcp.tools import flow_tools
from vivado_mcp.vivado.base_session import SessionBusyError, SessionState
from vivado_mcp.vivado.session import SubprocessSession
from vivado_mcp.vivado.tcl_utils import TclResult

_RUNNING = "VMCP_POLL|Running route_design...|66%|00:10:00"


def _ok(output: str = "") -> TclResult:
    return TclResult(output=output, return_code=0, is_error=False)


def _err(output: str) -> TclResult:
    return TclResult(output=output, return_code=1, is_error=True)


class ScriptedSession:
    """按命令种类应答。``polls`` 逐个用于状态查询,异常会被抛出;用完后重复最后一个。"""

    session_id = "build"

    def __init__(self, polls, launch="VMCP_RUN_LAUNCH|started|Queued..."):
        self._polls = iter(polls)
        self._last = None
        self._launch = launch
        self.poll_count = 0

    async def execute(self, tcl: str, timeout: float = 120.0) -> TclResult:
        if "VMCP_POLL" in tcl:
            self.poll_count += 1
            self._last = next(self._polls, self._last)
            return self._reply(self._last)
        if "launch_runs" in tcl:
            return self._reply(self._launch)
        if "VMCP_FS_OVERRIDE" in tcl:
            return _ok("VMCP_FS_OVERRIDE:generic=\nVMCP_FS_OVERRIDE:verilog_define=")
        if "VMCP_DIAG" in tcl:
            return _ok("VMCP_DIAG:errors=0,critical_warnings=0,warnings=0")
        if "VMCP_BITDIR" in tcl:
            return _ok("VMCP_BITDIR:/prj/impl_1")
        return _ok()

    @staticmethod
    def _reply(item):
        if isinstance(item, BaseException):
            raise item
        return item if isinstance(item, TclResult) else _ok(item)


@pytest.fixture(autouse=True)
def _fast_poll(monkeypatch):
    monkeypatch.setattr(flow_tools, "_POLL_INTERVAL_SEC", 0.001)


def _ctx():
    ctx = MagicMock()
    ctx.report_progress = AsyncMock()
    return ctx


async def _implement(session, timeout_minutes=1):
    with patch.object(flow_tools, "_require_session", return_value=session):
        return await flow_tools.run_implementation(
            timeout_minutes=timeout_minutes, session_id="build", ctx=_ctx()
        )


async def _bitstream(session, timeout_minutes=1):
    with patch.object(flow_tools, "_require_session", return_value=session):
        return await flow_tools.generate_bitstream(
            timeout_minutes=timeout_minutes, force=True, session_id="build", ctx=_ctx()
        )


class TestPollFailures:
    """单次状态查询失败时,等待该继续还是该结束。"""

    @pytest.mark.parametrize(
        "error",
        [
            asyncio.TimeoutError("读取响应长度头超时（15.0s）"),
            SessionBusyError("会话 'build' 的上一条命令仍在执行。"),
        ],
        ids=["timeout", "busy"],
    )
    @pytest.mark.parametrize(
        ("run", "done", "expected"),
        [
            (_implement, "VMCP_POLL|route_design Complete!|100%|00:12:00", "实现结果"),
            (_bitstream, "VMCP_POLL|write_bitstream Complete!|100%|00:01:00", "比特流生成结果"),
        ],
        ids=["implementation", "bitstream"],
    )
    async def test_short_stall_does_not_end_waiting(self, run, done, expected, error):
        """用户在 GUI 里开着大设计,Vivado 十几秒没空应答:等它空下来继续查。"""
        session = ScriptedSession([_RUNNING, error, error, error, error, done])
        result = await run(session)
        assert expected in result
        assert "[ERROR]" not in result
        assert session.poll_count == 6

    @pytest.mark.parametrize("run", [_implement, _bitstream])
    async def test_disconnect_is_reported_at_once(self, run):
        """会话真的断开:再等也不会有结果,第一次就要报错。"""
        session = ScriptedSession([_RUNNING, RuntimeError("GUI 会话连接断开")])
        result = await run(session)
        assert result.startswith("[ERROR]")
        assert "GUI 会话连接断开" in result
        assert session.poll_count == 2

    @pytest.mark.parametrize("run", [_implement, _bitstream])
    async def test_persistent_tcl_error_ends_waiting(self, run):
        """等待期间工程被关闭:查询每次都报 Tcl 错,不能静默等满超时时间。"""
        error = _err("ERROR: [Common 17-53] User Exception: No open project.")
        session = ScriptedSession([_RUNNING, error])
        result = await asyncio.wait_for(run(session), timeout=5.0)
        assert result.startswith("[ERROR]")
        assert "No open project" in result

    async def test_single_tcl_error_is_tolerated(self):
        """偶发一次查询报错不算结论,后面查到终态就按终态返回。"""
        session = ScriptedSession(
            [_err("busy"), _RUNNING, _err("busy"),
             "VMCP_POLL|route_design Complete!|100%|00:12:00"]
        )
        assert "实现结果" in await _implement(session)

    async def test_real_session_raises_busy_error(self):
        """真实会话在上一条命令没回来时抛的必须是可识别的忙碌异常。"""
        session = SubprocessSession("/fake/vivado", "busy")
        session._process = MagicMock(returncode=None)
        session._state = SessionState.READY
        release = asyncio.Event()

        async def never(_command):
            await release.wait()

        session._execute_impl = never
        with pytest.raises(asyncio.TimeoutError):
            await session.execute("FIRST", timeout=0.01)
        with pytest.raises(SessionBusyError):
            await session.execute("SECOND", timeout=1.0)
        release.set()




class TestGiveUpMessages:
    """放弃等待时必须说清 run 没有停,并给出能直接用的查询方式。"""

    @pytest.mark.parametrize("run", [_implement, _bitstream])
    async def test_wait_timeout_points_to_get_run_progress(self, run):
        """总超时只是 MCP 不等了。不说明的话用户会以为 run 失败而重新启动。"""
        session = ScriptedSession([_RUNNING])
        result = await run(session, timeout_minutes=0.0005)
        assert result.startswith("[ERROR]")
        assert "Running route_design..." in result and "66%" in result
        assert "仍在运行" in result
        assert "get_run_progress(run_name='impl_1', session_id='build')" in result

    async def test_wait_timeout_says_when_status_is_stale(self):
        """超时前的查询都没得到应答时,要说明显示的状态不是最新的。"""
        session = ScriptedSession([_RUNNING, asyncio.TimeoutError("读取响应长度头超时")])
        result = await _implement(session, timeout_minutes=0.0005)
        assert "Running route_design..." in result
        assert "读取响应长度头超时" in result

    @pytest.mark.parametrize("run", [_implement, _bitstream])
    async def test_disconnect_says_run_may_still_be_running(self, run):
        """会话断开后 run 的进程还在,重新连上可以接着看。"""
        session = ScriptedSession([_RUNNING, RuntimeError("GUI 会话连接断开")])
        result = await run(session)
        assert "仍在运行" in result
        assert "get_run_progress(run_name='impl_1', session_id='build')" in result

    @pytest.mark.parametrize("run", [_implement, _bitstream])
    async def test_launch_timeout_is_not_reported_as_failure(self, run):
        """IP 多的工程 launch_runs 超过 60 秒很常见,命令还在跑,不能说启动失败。"""
        session = ScriptedSession(
            [_RUNNING], launch=asyncio.TimeoutError("读取响应长度头超时（60.0s）")
        )
        result = await run(session)
        assert result.startswith("[ERROR]")
        assert "失败" not in result
        assert "仍在 Vivado 中执行" in result
        assert "get_run_progress(run_name='impl_1', session_id='build')" in result
        assert session.poll_count == 0

    async def test_bitstream_error_names_the_actual_run(self):
        """失败建议里的 run 名必须是用户传的那个,不能写死 impl_1。"""
        session = ScriptedSession(["VMCP_POLL|write_bitstream ERROR|100%|00:01:00"])
        with patch.object(flow_tools, "_require_session", return_value=session):
            result = await flow_tools.generate_bitstream(
                impl_run="impl_2", force=True, session_id="build", ctx=_ctx()
            )
        assert "impl_2" in result
        assert "impl_1" not in result
