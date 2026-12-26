"""时序证据、离线输入及保守基线比较；不依赖 Vivado，不写入文件。"""

import hashlib
import json
import math
import re
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from vivado_mcp.analysis import run_status
from vivado_mcp.analysis.drc_report import format_check_reports, parse_check_reports
from vivado_mcp.analysis.timing_parser import TimingReport, summary_tokens
from vivado_mcp.analysis.warning_parser import parse_pre_bitstream

MAX_REPORT_BYTES = 16 * 1024 * 1024
MAX_BASELINE_BYTES = 4 * 1024 * 1024
_FIELDS = (
    "worst_slack_ns", "total_negative_slack_ns", "failing_endpoints", "total_endpoints",
)
_GROUPS = ("setup", "hold", "pulse_width")
# CRITICAL WARNING 达到这个数量就判 BLOCK,烧板前检查和提交摘要共用
CW_BLOCK_COUNT = 5


def read_bounded_text(filename: str, limit: int) -> str:
    """限量读取 UTF-8 文本，拒绝目录、二进制及过大文件。"""
    path = Path(filename).expanduser()
    if not path.is_file():
        raise ValueError(f"文件不存在或不是普通文件: {path}")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"文件超过 {limit} 字节限制: {path}")
    text = data.decode("utf-8-sig")
    if "\x00" in text:
        raise ValueError("输入包含 NUL，需提供 UTF-8 报告文本")
    return text


def report_context(raw: str) -> tuple[str, dict]:
    """只接受报告头的设计阶段，不从 run 完成状态推断当前打开设计。"""
    header = raw.split("Design Timing Summary", 1)[0]

    def field(name: str) -> str | None:
        match = re.search(rf"^\s*\|?\s*{name}\s*:\s*(.+?)\s*$", header, re.M | re.I)
        return match.group(1) if match else None

    state = (field("Design State") or "").lower()
    stage = {
        "synthesized": "post-synth", "synthesised": "post-synth",
        "fully placed": "post-place", "placed": "post-place",
        "physopt postplace": "post-place",
        "fully routed": "post-route", "routed": "post-route",
        "physopt postroute": "post-route",
    }.get(state, "unknown")
    return stage, {
        "design": field("Design"), "device": field("Device"),
        "constraint_fingerprint": None,
    }


def physical_design_stage(raw: str) -> tuple[str, dict]:
    """Vivado 2019 无 Design State 时，从当前网表路由计数识别两种确定状态。

    不推断中间布局状态。缺项、空设计、错误、部分路由均返回 unknown。
    全部未放置的当前网表标记为 post-synth（布线前估算），并保留判断依据。
    """
    lines = [line.removeprefix("VMCP_TIMING_ROUTE:") for line in raw.splitlines()
             if line.startswith("VMCP_TIMING_ROUTE:")]
    route_report = "\n".join(lines)
    counts = {}
    for name, value in re.findall(r"# of ([\w ]+?)\.+\s*:\s*(\d+)\s*:", route_report):
        counts[name.strip().replace(" ", "_")] = int(value)
    evidence = {"method": "current_design_route_counts", "counts": counts,
                "report": route_report[:4096]}
    if "VMCP_TIMING_ROUTE_ERROR:" in raw or not counts:
        return "unknown", evidence
    logical = counts.get("logical_nets", 0)
    routable = counts.get("routable_nets")
    unnecessary = counts.get("nets_not_needing_routing")
    if not logical or counts.get("nets_with_routing_errors") != 0:
        return "unknown", evidence
    if (routable is not None and routable > 0 and unnecessary is not None
            and counts.get("fully_routed_nets") == routable
            and logical == routable + unnecessary
            and counts.get("nets_with_no_placed_pins", 0) == 0):
        return "post-route", evidence
    if (counts.get("nets_with_no_placed_pins") == logical
            and routable == 0 and unnecessary == 0):
        return "post-synth", evidence
    return "unknown", evidence


def constraint_gaps(raw: str) -> list[str]:
    """从 check_timing 段找出没有参与时序分析的引脚；没有该段时返回空列表。

    这些引脚不进摘要，所以 WNS 为正也不能说明它们满足时序。各版本的标题写法不同
    （新版带计数），明细行一致，因此只累加明细行。
    """
    def total(pattern: str) -> int:
        return sum(int(n) for n in re.findall(rf"^\s*There (?:are|is) (\d+) {pattern}", raw, re.M))

    no_clock = total(r"register/latch pins? with no clock")
    endpoints = total(r"pins? that (?:are|is) not constrained for maximum delay")
    gaps = []
    if no_clock:
        gaps.append(f"{no_clock} 个寄存器/锁存器引脚没有时钟约束(no_clock)，未参与时序分析")
    if endpoints:
        gaps.append(
            f"{endpoints} 个内部端点未约束(unconstrained_internal_endpoints)，未参与时序分析"
        )
    return gaps


def summary_metrics(raw: str) -> tuple[dict, str, list[str]]:
    """分别解析 setup/hold/pulse 数值；缺失不是零，部分违例仍保留。"""
    tokens = summary_tokens(raw)
    metrics = {group: dict.fromkeys(_FIELDS) for group in _GROUPS}
    diagnostics = []
    if tokens is None:
        return metrics, "unrecognized", ["未识别 Design Timing Summary 总表"]
    if re.search(r"^\s*ERROR\s*:", raw, re.M):
        diagnostics.append("报告包含 ERROR，数值不可作为成功证据")
    for group, offset in zip(_GROUPS, (0, 4, 8), strict=True):
        if len(tokens) < offset + 4:
            continue
        for index, name in enumerate(_FIELDS):
            token = tokens[offset + index]
            if token.upper() in ("NA", "N/A", "--"):
                continue
            try:
                value = float(token) if index < 2 else int(token)
                if ((index < 2 and not math.isfinite(value))
                        or (index >= 2 and not 0 <= value <= 2**63 - 1)):
                    raise ValueError("非法数值")
                metrics[group][name] = value
            except ValueError:
                diagnostics.append(f"{group}.{name} 非法数值: {token[:40]}")
        values = metrics[group]
        failing, total = values["failing_endpoints"], values["total_endpoints"]
        if failing is not None and total is not None and failing > total:
            diagnostics.append(f"{group} 失败端点大于总端点")
        if values["total_negative_slack_ns"] is not None:
            if values["total_negative_slack_ns"] > 0:
                diagnostics.append(f"{group} 累计负裕量不应为正数")
    if diagnostics:
        return metrics, "invalid", diagnostics
    populated = any(v is not None for group in metrics.values() for v in group.values())
    if not populated:
        return metrics, "no_timing_data", []
    if not any((group["total_endpoints"] or 0) > 0 for group in metrics.values()):
        return metrics, "no_timing_data", ["摘要没有可分析端点"]
    required = [metrics[group][key] for group in ("setup", "hold") for key in _FIELDS]
    partial = any(value is None for value in required)
    partial |= any(metrics[g]["total_endpoints"] == 0 for g in ("setup", "hold"))
    return metrics, "partial" if partial else "ok", []


def evidence_verdict(metrics: dict, parse_status: str, stage: str) -> dict:
    """结论仅覆盖已观察检查，完整签核需要约束覆盖、CDC 和 DRC 等证据。"""
    reasons = []
    if parse_status in ("unrecognized", "invalid", "error", "no_timing_data"):
        status = "unavailable"
        reasons.append(f"时序证据不可用: {parse_status}")
    elif any(
        (g["worst_slack_ns"] is not None and g["worst_slack_ns"] < 0)
        or (g["total_negative_slack_ns"] is not None and g["total_negative_slack_ns"] < 0)
        or (g["failing_endpoints"] is not None and g["failing_endpoints"] > 0)
        for g in metrics.values()
    ):
        status = "violated"
        reasons.append("至少一个已观察的 setup/hold/pulse-width 检查存在违例")
    elif parse_status != "ok":
        status = "incomplete"
        reasons.append("setup/hold 摘要缺少有效端点或数值")
    else:
        status = "met_observed_checks"
        reasons.append("已观察的摘要数值满足要求；未观察的检查不视为通过")
    if stage != "post-route":
        reasons.append(f"当前阶段 {stage}，不代表布线后结果")
    if any(v is None for v in metrics["pulse_width"].values()):
        reasons.append("pulse-width 数据不完整")
    reasons.append("未证明约束覆盖、CDC、DRC 或硬件功能，不能作为完整签核")
    return {"status": status, "signoff": False, "reasons": reasons}


def make_timing_evidence(
    raw: str, report: TimingReport, *, session_id: str = "", report_file: str = "",
    live_stage_output: str = "",
) -> dict:
    """构造版本化 JSON 快照，由调用方自行保存作基线。"""
    stage, context = report_context(raw)
    stage_source = "report_header" if stage != "unknown" else "unknown"
    physical_stage, stage_evidence = physical_design_stage(live_stage_output)
    if not report_file and stage == "unknown" and physical_stage != "unknown":
        stage = physical_stage
        stage_source = "live_route_status"
    metrics, parse_status, diagnostics = summary_metrics(raw)
    verdict = evidence_verdict(metrics, parse_status, stage)
    verdict["reasons"].extend(constraint_gaps(raw))
    if report.violating_paths_error:
        diagnostics.append(f"违例路径查询降级: {report.violating_paths_error}")
    return {
        "schema_version": 1, "kind": "vivado_timing",
        "provenance": {
            "source": "report_file" if report_file else "live",
            "session_id": session_id or None,
            "report_file": str(Path(report_file).expanduser().resolve()) if report_file else None,
            "sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "stage_source": stage_source,
            "stage_evidence": stage_evidence if live_stage_output else None,
        },
        "stage": stage, "context": context, "parse_status": parse_status,
        "metrics": metrics, "verdict": verdict,
        "comparison": None, "diagnostics": diagnostics,
        "paths": [asdict(path) for path in report.paths[:50]],
        "paths_truncated": len(report.paths) > 50,
        "violating_paths": [asdict(path) for path in report.violating_paths[:15]],
    }


def timing_error(message: str, session_id: str = "", report_file: str = "") -> dict:
    """即使会话/文件失败，JSON 模式仍返回同一证据结构。"""
    from vivado_mcp.analysis.timing_parser import parse_timing_summary

    result = make_timing_evidence(
        "", parse_timing_summary(""), session_id=session_id,
    )
    # 文件名本身可能非法，错误处理不能再次 resolve 该路径。
    result["provenance"]["source"] = "report_file" if report_file else "live"
    result["provenance"]["report_file"] = report_file or None
    result["parse_status"] = "error"
    result["error"] = message
    result["provenance"]["sha256"] = None
    result["verdict"] = evidence_verdict(result["metrics"], "error", "unknown")
    result["diagnostics"] = [message]
    return result


def compare_timing_baseline(current: dict, filename: str) -> dict:
    """核验旧快照，匹配上下文才输出观察差值，绝不声称约束等价或优化成功。"""
    result = {"status": "error", "authoritative": False, "reasons": [], "deltas": {}}
    try:
        baseline = json.loads(read_bounded_text(filename, MAX_BASELINE_BYTES))
        if (not isinstance(baseline, dict) or baseline.get("schema_version") != 1
                or baseline.get("kind") != "vivado_timing"):
            raise ValueError("baseline_file 必须是 schema_version=1 的完整 vivado_timing JSON")
        for key in ("context", "metrics", "provenance"):
            if not isinstance(baseline.get(key), dict):
                raise ValueError(f"基线缺少 {key} 对象")
        for group in _GROUPS:
            values = baseline["metrics"].get(group)
            if not isinstance(values, dict) or any(key not in values for key in _FIELDS):
                raise ValueError(f"基线缺少 {group} 完整指标")
            for name, value in values.items():
                if name not in _FIELDS or value is None:
                    continue
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError(f"基线 {group}.{name} 不是数值")
                if isinstance(value, float) and not math.isfinite(value):
                    raise ValueError(f"基线 {group}.{name} 不是有限数值")
                if isinstance(value, int) and abs(value) > 2**63 - 1:
                    raise ValueError(f"基线 {group}.{name} 超出整数范围")
                if "endpoints" in name and (
                    not isinstance(value, int) or not 0 <= value <= 2**63 - 1
                ):
                    raise ValueError(f"基线 {group}.{name} 不是非负整数")
            failing, total = values["failing_endpoints"], values["total_endpoints"]
            if failing is not None and total is not None and failing > total:
                raise ValueError(f"基线 {group} 失败端点大于总端点")
            if group in ("setup", "hold") and (
                any(values[key] is None for key in _FIELDS) or not total
            ):
                result["status"] = "incomparable"
                result["reasons"].append(f"基线 {group} 无完整端点证据")
                return result
        if baseline.get("parse_status") != "ok" or current["parse_status"] != "ok":
            result["status"] = "incomparable"
            result["reasons"].append("当前或基线摘要缺少可比较的完整数值")
            return result
        for field in ("design", "device"):
            old, new = baseline["context"].get(field), current["context"].get(field)
            if not old or not new or old != new:
                result["reasons"].append(f"{field} 未知或不匹配")
        old_stage, stage = baseline.get("stage"), current["stage"]
        if stage == "unknown" or old_stage != stage:
            result["reasons"].append("设计阶段未知或不匹配")
        old_fp = baseline["context"].get("constraint_fingerprint")
        new_fp = current["context"].get("constraint_fingerprint")
        if old_fp and new_fp and old_fp != new_fp:
            result["reasons"].append("约束上下文不匹配")
        if result["reasons"]:
            result["status"] = "incomparable"
            return result
        result["status"] = "observational"
        result["reasons"].append(
            "设计名/器件/阶段匹配，但完整应用约束及工程身份未验证；差值不证明优化成功"
        )
        for group in _GROUPS:
            changes = {}
            for name in _FIELDS:
                old, new = baseline["metrics"][group][name], current["metrics"][group][name]
                if old is not None and new is not None:
                    changes[name] = {"baseline": old, "current": new, "delta": new - old}
            result["deltas"][group] = changes
    except (OSError, ValueError, UnicodeError, RecursionError) as exc:
        result["reasons"].append(f"读取基线失败: {exc}")
    return result


def stale_note(raw: str) -> str:
    """Tcl 报告有 run 过期时的提示;没有过期或没查到时返回空字符串。"""
    runs = list(dict.fromkeys(re.findall(r"^VMCP_RUN_STALE:(\S+)", raw, re.M)))
    if not runs:
        return ""
    return f"{'、'.join(runs)} 的结果已过期: 运行之后改过源文件或约束,这些数字来自旧结果,请重新运行"


def other_open_run(raw: str, impl_run: str) -> str:
    """当前打开的设计是另一个 run 时返回它的名字,否则返回空字符串。"""
    m = re.search(r"^VMCP_OPEN_RUN:(\S+)", raw, re.M)
    return m.group(1) if m and m.group(1) != impl_run else ""


def _primitives(report: str) -> dict[str, str]:
    """资源报告 Primitives 表里每种单元的数量。"""
    table = re.split(r"^\d+\. Primitives\s*$", report, flags=re.M)[-1]
    table = re.split(r"^\d+\. ", table, flags=re.M)[0]
    return dict(re.findall(r"^\|\s*(\w+)\s*\|\s*(\d+)\s*\|", table, re.M))


def latest_timing(open_raw: str) -> str:
    """run 目录里最新的时序摘要,可以代替旧设计的数字;没有或读不全时返回空字符串。

    ``open_raw`` 是 QUERY_OPEN_RUN 的输出。
    """
    text = "\n".join(re.findall(r"^VMCP_OPEN_TIMING:(.*)$", open_raw, re.M))
    metrics, status, _ = summary_metrics(text)
    verdict = evidence_verdict(metrics, status, "post-route")["status"]
    return text if verdict in ("violated", "met_observed_checks") else ""


def old_design_note(open_raw: str, timing_raw: str = "", util_raw: str = "") -> str:
    """打开的是重新运行之前的旧设计时的提示;看不出来时返回空字符串。

    ``open_raw`` 是 QUERY_OPEN_RUN 的输出,另外两个是打开的设计现在的报告。
    """
    def lines(kind: str) -> str:
        return "\n".join(re.findall(rf"^VMCP_OPEN_{kind}:(.*)$", open_raw, re.M))

    m = re.search(r"^VMCP_OPEN_RUN:(\S+)", open_raw, re.M)
    if not m:
        return ""
    run = m.group(1)
    if lines("REDO"):
        return (f"{run} 正在重新运行或已被重置,现在打开的还是以前的设计,这些数字来自旧结果;"
                f"请等它跑完,再 run_tcl('open_run {run}') 重新打开")
    latest, _, _ = summary_metrics(lines("TIMING"))
    shown, status, _ = summary_metrics(timing_raw)
    cells, shown_cells = _primitives(lines("CELLS")), _primitives(util_raw)
    if (lines("TIMING") and status not in ("unrecognized", "invalid") and latest != shown) or (
            cells and shown_cells and cells != shown_cells):
        return (f"打开的设计和 {run} 最新的报告对不上,这些数字不是最新结果:"
                f"可能重新运行后没有重新打开,或者打开后改过;"
                f"请先 run_tcl('open_run {run}') 重新打开再查(没有保存的改动会丢失)")
    return ""


def latest_used_note(run: str) -> str:
    """打开的是旧设计,但时序已经换成最新报告里的数字时,代替 old_design_note 的提示。"""
    return (f"打开的设计和 {run} 最新的报告对不上,可能是重新运行之前的旧设计,或者打开后改过。"
            f"这里的时序已换成 {run} 最新报告里的数字,其他从打开的设计读出的数字(例如资源)"
            f"仍是旧的;请先 run_tcl('open_run {run}') 重新打开再查(没有保存的改动会丢失)")


def no_report_note(open_raw: str, impl_run: str = "") -> str:
    """没有最新的时序报告可以对照时的说明。只是说明,不影响结论:有人一直关着自动报告。

    ``impl_run`` 留空时说明当前打开的 run。
    """
    m = re.search(r"^VMCP_OPEN_NO_TIMING:(\S+)", open_raw, re.M)
    if not m or impl_run not in ("", m.group(1)):
        return ""
    impl_run = m.group(1)
    return (f"没有找到自动生成的时序报告,不能确认打开的是不是最新结果;"
            f"如果重新运行过 {impl_run},请先 run_tcl('open_run {impl_run}') 重新打开设计")


def other_run_note(other: str, impl_run: str) -> str:
    return (
        f"当前打开的是 {other},时序数字属于 {other},不是 {impl_run};"
        f"请先 run_tcl('open_run {impl_run}') 再查"
    )


def _failing_endpoints(metrics: dict) -> str:
    """三类检查分别写失败端点数。只写 setup 会让 hold 违例显示成 0。"""
    parts = []
    for group, label in (("setup", "setup"), ("hold", "hold"), ("pulse_width", "pulse-width")):
        values = metrics[group]
        if values["failing_endpoints"] is not None:
            parts.append(f"{label} {values['failing_endpoints']}/{values['total_endpoints']}")
    return ", ".join(parts)


def _next_steps(
    impl_run: str, status: str, cw_count: int, timing_failed: bool,
) -> list[str]:
    """按原因给下一步。没布线时查严重警告只会得到"未找到日志"。"""
    default = impl_run == "impl_1"
    name_arg = "" if default else f"run_name='{impl_run}'"
    steps = []
    if run_status.is_error(status):
        steps.append(f"运行 get_critical_warnings({name_arg}) 查看实现失败的原因")
    elif run_status.is_running(status):
        steps.append(f"实现还在运行,用 get_run_progress(run_name='{impl_run}') 查看进度,结束后再查")
    elif status and status.upper() != "UNKNOWN" and not run_status.is_routed(status):
        steps.append(f"先运行 run_implementation({name_arg}),完成布局布线")
    if timing_failed:
        steps.append("运行 get_timing_report() 查看最差路径,先解决时序")
    if any("布通" in why for why in run_status.failures(status)):
        steps.append("运行 run_tcl('report_route_status -return_string') 查看没有布通的网络")
    if cw_count > 0 and not run_status.is_error(status):
        steps.append(f"运行 get_critical_warnings({name_arg}) 查看严重警告,修复后再烧板")
    return steps


def format_readiness_evidence(
    pre_raw: str, timing_raw: str | None, timing_error_message: str, impl_run: str,
) -> tuple[str, list[str]]:
    """纯函数生成有限范围的 readiness 判定及需记录的降级原因。"""
    status, cw_count, samples = parse_pre_bitstream(pre_raw)
    blockers, warnings, diagnostics = [], [], []
    degraded = False
    if run_status.is_error(status):
        blockers.append(f"{impl_run} 执行错误: {status}")
    elif not status or status.upper() == "UNKNOWN":
        warnings.append(f"{impl_run} 状态无法读取")
        degraded = True
    elif not run_status.is_routed(status):
        blockers.append(f"{impl_run} 未完成布线(当前状态: {status})")
    else:
        blockers.extend(f"{impl_run} 已布线,但{why}" for why in run_status.failures(status))
    if cw_count >= CW_BLOCK_COUNT:
        blockers.append(f"CRITICAL WARNING 数量过多: {cw_count} 条")
    elif cw_count > 0:
        warnings.append(f"存在 {cw_count} 条 CRITICAL WARNING,建议排查")
    elif cw_count < 0:
        warnings.append("CRITICAL WARNING 无法读取，不能视为 0 条")
        degraded = True

    # 没布线时还没有这两份报告,目录里有也是以前留下的
    checks = parse_check_reports(pre_raw) if run_status.is_routed(status) else []
    for check in checks:
        if check.old_note:
            warnings.append(check.old_note)
        elif check.headline:
            (blockers if check.blocking else warnings).append(check.headline)

    timing_line = ""
    timing_failed = any("时序" in why for why in run_status.failures(status))
    if stale := stale_note(pre_raw):
        warnings.append(stale)
    other = other_open_run(pre_raw, impl_run)
    # 还没布线时,打开综合设计看估算是正常用法;已经布线却打开着别的 run 才要提醒
    foreign = bool(other) and run_status.is_routed(status)
    if foreign:
        warnings.append(other_run_note(other, impl_run))
    old = old_design_note(pre_raw, timing_raw or "")
    # 打开的是旧设计时用最新报告里的数字;读不到就仍用旧的,看到违例不能放过
    latest = latest_timing(pre_raw) if old and not foreign else ""
    if old:
        warnings.append(latest_used_note(impl_run) if latest else old)
    if timing_raw is None:
        warnings.append(f"未能读取时序摘要: {timing_error_message}")
        diagnostics.append(f"check_bitstream_readiness 时序查询失败: {timing_error_message}")
        degraded = True
    else:
        metrics, parse_status, parse_diagnostics = summary_metrics(latest or timing_raw)
        stage, context = report_context(timing_raw)
        if stage == "unknown":
            stage, _ = physical_design_stage(pre_raw)
        if latest:  # 只有布线后才会生成这份报告
            stage = "post-route"
        verdict = evidence_verdict(metrics, parse_status, stage)
        # 打开的是另一个 run 时,它的违例不能算到 impl_run 头上
        if verdict["status"] == "violated" and not foreign:
            timing_failed = True
            blockers.append("时序违例(setup/hold/pulse-width 摘要未满足)")
        warnings.extend(constraint_gaps(timing_raw))
        if parse_status == "ok":
            setup, hold = metrics["setup"], metrics["hold"]
            wpws = metrics["pulse_width"]["worst_slack_ns"]
            timing_line = (
                f"  WNS = {setup['worst_slack_ns']:+.3f} ns  "
                f"WHS = {hold['worst_slack_ns']:+.3f} ns  "
                + (f"WPWS = {wpws:+.3f} ns  " if wpws is not None else "")
                + f"失败端点: {_failing_endpoints(metrics)}"
            )
            if stage != "post-route":
                warnings.append(f"当前报告阶段 {stage}，未确认布线后时序")
                degraded = True
            top_match = re.search(r"^VMCP_PRE_BIT_TOP:(.*)$", pre_raw, re.M)
            run_top = top_match.group(1).strip() if top_match else ""
            if not run_top or run_top != context["design"]:
                warnings.append("报告设计与所选实现 run 的顶层未知或不匹配")
                degraded = True
            pulse = metrics["pulse_width"]
            if any(v is None for v in pulse.values()) or not pulse["total_endpoints"]:
                warnings.append("缺少完整 pulse-width 时序检查")
                degraded = True
        else:
            if parse_status in ("no_timing_data", "partial"):
                reason = "时序摘要为 NA 或不完整(设计无时序约束或无可分析端点)"
            else:
                reason = "时序报告格式不识别或数值无效,未能解析 Design Timing Summary"
                if parse_diagnostics:
                    reason += ": " + "; ".join(parse_diagnostics)
                degraded = True
            warnings.append(f"未能读取时序摘要: {reason}")
            diagnostics.append(
                f"check_bitstream_readiness 时序摘要降级(parse_status={parse_status}): {reason}"
            )
    if blockers:
        verdict_text = "BLOCK (阻塞,不建议生成比特流)"
    elif warnings:
        verdict_text = "WARN (存在风险或证据不足，需补充检查)"
    else:
        verdict_text = "READY (本次有限检查通过，非完整签核)"
    if degraded and not blockers:
        verdict_text += " [DEGRADED]"
    out = [f"=== 烧板前检查: {verdict_text} ===", f"实现状态: {status or 'UNKNOWN'}",
           f"CRITICAL WARNING: {cw_count if cw_count >= 0 else '无法读取'}",
           "范围: 不代替约束覆盖、CDC、供电/引脚及硬件功能验证。"]
    if timing_line:
        source = other or (f"来自 {impl_run} 最新的报告" if latest else "旧设计" if old else "")
        out.extend([f"时序摘要({source}):" if source else "时序摘要:", timing_line])
    if not old and (note := no_report_note(pre_raw, impl_run)):
        out.append(f"说明: {note}")
    out.extend(format_check_reports(checks, impl_run, pre_raw))
    for title, marker, messages in (("阻塞问题:", "X", blockers), ("风险提示:", "!", warnings)):
        if messages:
            out.extend(["", title])
            out.extend(f"  [{marker}] {message}" for message in messages)
    if samples and cw_count > 0:
        out.extend(["", f"CRITICAL WARNING 样本(前 {min(len(samples), 5)} 条):"])
        out.extend(f"  - {sample}" for sample in samples[:5])
    steps = _next_steps(impl_run, status, cw_count, timing_failed)
    if kinds := [c.kind for c in checks if c.headline and not c.old_note]:
        steps.append(f"按上面 {'、'.join(kinds)} 里的处理办法修改,再重新运行实现")
    if outdated := [c.kind for c in checks if c.old_note]:
        steps.append(f"用上面给出的命令重新生成 {'、'.join(outdated)} 报告,再查一次")
    if steps:
        out.extend(["", "下一步:"])
        out.extend(f"  {n}. {step}" for n, step in enumerate(steps, 1))
    return "\n".join(out), diagnostics
