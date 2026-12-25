"""Vivado run 的 STATUS 文字怎么读。

STATUS 由"步骤名 + 结尾"拼成,例如 ``synth_design Complete!``、
``route_design Complete, Failed Timing!``、``phys_opt_design (Post-Route) Complete!``、
``place_design ERROR``、``route_design Canceled``、``Running route_design...``。
取值核对自 Vivado 2019.1 的 librdi_runs.dll。各处都从这里判断,不要自己写子串匹配。
"""

from __future__ import annotations

import re

_COMPLETE_RE = re.compile(r"^(?P<step>.*?)\s*\bComplete\b(?P<tail>.*)$", re.IGNORECASE)

# 走完这些步骤,设计就已经布线
_ROUTED_STEPS = ("route_design", "phys_opt_design (post-route)", "write_bitstream")


def is_complete(status: str) -> bool:
    """最近一步已跑完。时序不满足、有网络没布通也算跑完。"""
    return _COMPLETE_RE.match(status) is not None and not is_error(status)


def is_error(status: str) -> bool:
    return "ERROR" in status.upper()


def is_canceled(status: str) -> bool:
    return re.search(r"\bcancell?ed\b", status, re.IGNORECASE) is not None


def is_running(status: str) -> bool:
    lowered = status.lower()
    return "running" in lowered or "queued" in lowered


def is_not_started(status: str) -> bool:
    """还没跑过:Vivado 的 ``Not started``,或工程里没有这个 run(``No run``)。"""
    return status.strip().lower() in ("", "not started", "no run")


def completed_step(status: str) -> str:
    """跑完的那一步,如 ``route_design``;没跑完时返回空字符串。"""
    m = _COMPLETE_RE.match(status)
    return m.group("step").strip() if m and is_complete(status) else ""


def is_routed(status: str) -> bool:
    return completed_step(status).lower() in _ROUTED_STEPS


def failures(status: str) -> list[str]:
    """跑完但结果不合格的原因,来自 ``Complete, Failed Timing & Nets!`` 这类结尾。"""
    m = _COMPLETE_RE.match(status)
    tail = m.group("tail").lower() if m else ""
    if "failed" not in tail:
        return []
    found = []
    if "timing" in tail:
        found.append("时序不满足")
    if "nets" in tail:
        found.append("有网络没有布通")
    return found or [f"Vivado 报告结果不合格({status})"]
