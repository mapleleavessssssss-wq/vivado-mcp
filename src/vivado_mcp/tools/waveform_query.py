"""有界 VCD 查询工具:离线读文件,或先从板上的 ILA 抓一段再分析。"""

import asyncio
import json
import logging

from mcp.server.mcpserver import Context

from vivado_mcp.analysis.vcd_parser import VcdError, query_vcd
from vivado_mcp.server import _no_session, _require_session, mcp
from vivado_mcp.tools.ila_capture import capture_ila

logger = logging.getLogger(__name__)


@mcp.tool()
async def query_waveform(
    file_path: str = "",
    signals: list[str] | None = None,
    start_time: int | None = None,
    end_time: int | None = None,
    max_events: int = 100,
    condition: dict | None = None,
    capture: dict | None = None,
    session_id: str = "default",
    ctx: Context = None,
) -> str:
    """查询 VCD 波形，或先从开发板的 ILA 抓一段波形再查询，返回 JSON。

    不给 capture 时离线读文件，无需 Vivado 会话。仅 .vcd，最大 32 MiB，不支持 FST/WDB。
    event/real/string 可发现但不可查询，event 瞬时触发不能视为持久逻辑位。
    返回 timescale 与整数 ticks；同一时间戳更新合并，initial_values 是
    start_time 全部更新后的值，events 是之后的变化。条件查询返回 matches，
    equals/unknown/all_equals 也检查初值，change 仅检查之后的变化。
    scan_truncated/result_truncated 表示扫描/结果不完整，不能据此断言无异常；
    simulation_verdict 始终为 not_evaluated。

    **从板上抓波形**：先用 program_device 下载带 ILA 的比特流，再用 capture：
    1. capture={} 列出 ILA、探针名和位宽，不改动硬件；
    2. {"trigger":{"state":"4'h3","err":"R"}} 等触发后采集；{"now":true} 立即采集。
    波形存到 file_path 并直接返回分析结果，之后可以离线反复查询同一个文件。
    会覆盖这个 ILA 上已有的触发设置。没有触发时返回 not_triggered，不能当成抓到了。

    Args:
        file_path: 本地 VCD 文件路径。抓波形时是保存位置，默认不覆盖已有文件。
        signals: 最多 32 个精确层级路径，如 top.data；为空时发现信号/层级。
        start_time: 非负整数 VCD tick，默认 0；抓波形时默认从触发点前 16 个采样开始。
        end_time: 包含此时刻的结束 tick，默认读到文件末尾。
        max_events: 1..1000，变化/条件匹配上限，发现模式用作信号上限。
        condition: 可选结构化条件，信号须已选中，位值为二进制字符串（可 x/z）。
            {"op":"equals","signal":"top.data","value":"0001"}；
            {"op":"change","signal":"top.data"}；
            {"op":"unknown","signal":"top.data"}；
            {"op":"all_equals","values":{"top.valid":"1","top.ready":"1"}}。
            不支持表达式、通配符或 eval；短位值按 VCD 宽度扩展。
        capture: 从 ILA 抓波形的设置，字段都可以省略：
            ila 名称（只有一个时不用写）；trigger 探针名到值的映射，值写二进制
            "10xx"、"8'h3F"、"'d10"，前面可加 != > >= < <=，单比特边沿写 R/F/B；
            match "all"（默认）或 "any"；now 立即采集；depth 采样深度；
            position 触发点位置，默认居中；timeout 等待秒数，默认 30，最多 600；
            resume 接着等上一次的触发；overwrite 允许覆盖 file_path。
        session_id: 抓波形时使用的会话 ID。
    """
    try:
        if capture is not None:
            session = _require_session(ctx, session_id)
            if not session:
                raise VcdError("no_session", _no_session(ctx, session_id))
            result = await capture_ila(
                session, file_path, capture, signals, start_time, end_time, max_events, condition,
            )
        else:
            result = await asyncio.to_thread(
                query_vcd, file_path, signals, start_time or 0, end_time, max_events, condition,
            )
    except asyncio.TimeoutError:
        # Python 3.10 里它不是内置的 TimeoutError
        result = _failure("timeout", "Vivado 没有及时响应，采集可能还在进行，请先确认会话状态。")
    except Exception as exc:
        if capture is None and not isinstance(exc, (VcdError, OSError, ValueError)):
            raise
        logger.warning("%s失败: %s", "离线 VCD 查询" if capture is None else "ILA 采集", exc)
        code = "file_error" if capture is None else "session_error"
        result = _failure(exc.code if isinstance(exc, VcdError) else code, str(exc))
    return json.dumps(result, ensure_ascii=False)


def _failure(code: str, message: str) -> dict:
    return {
        "schema_version": 1, "success": False, "error_code": code, "error": message,
        "simulation_verdict": "not_evaluated",
    }
