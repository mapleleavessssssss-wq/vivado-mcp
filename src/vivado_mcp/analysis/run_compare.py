"""对比同一工程里多个实现 run 的时序结果。

数据来自 run 的 STATS.* 属性,不用逐个打开设计。取不到的数值保持为空,不当成 0,
也不能据此判为满足。只有布线完成、没有过期的 run 参与排名;综合来源、约束集或器件
不同的 run 分开排,它们的 WNS 不能直接比。
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field

from vivado_mcp.analysis import run_status

# 输出字段 → run 属性名
_NUMBERS = {
    "wns_ns": "STATS.WNS",
    "tns_ns": "STATS.TNS",
    "whs_ns": "STATS.WHS",
    "ths_ns": "STATS.THS",
    "tpws_ns": "STATS.TPWS",
    "failed_nets": "STATS.FAILED_NETS",
}

MET, UNKNOWN, NOT_MET = "met", "unknown", "not_met"
_LEVEL = {MET: 0, UNKNOWN: 1, NOT_MET: 2}


@dataclass
class ImplRun:
    """一个实现 run 的属性和判定。"""

    name: str
    props: dict[str, str] = field(default_factory=dict)

    def text(self, prop: str) -> str:
        return self.props.get(prop, "").strip()

    def number(self, key: str) -> float | None:
        try:
            value = float(self.text(_NUMBERS[key]))
        except ValueError:
            return None
        return value if math.isfinite(value) else None

    @property
    def excluded(self) -> str:
        """不参与排名的原因;参与时为空。"""
        status = self.text("STATUS")
        if run_status.is_error(status):
            return f"运行失败({status})"
        if run_status.is_canceled(status):
            return "已取消"
        if run_status.is_running(status):
            return "正在运行"
        if run_status.is_not_started(status):
            return "还没有运行"
        if not run_status.is_routed(status):
            return f"还没有布线,时序只是估算({status})"
        if self.text("NEEDS_REFRESH").lower() in ("1", "true"):
            return "结果已过期"
        if self.text("PARENT_NEEDS_REFRESH").lower() in ("1", "true"):
            return f"综合结果 {self.text('PARENT')} 已过期"
        return ""

    @property
    def problems(self) -> list[str]:
        """确定不满足的项。"""
        found = []
        for key, label in (("wns_ns", "setup"), ("whs_ns", "hold"), ("tpws_ns", "脉宽")):
            value = self.number(key)
            if value is not None and value < 0:
                found.append(f"{label} 不满足")
        nets = self.number("failed_nets")
        if nets:
            found.append(f"{nets:.0f} 个网络没有布通")
        # 数值取不到时,STATUS 里的 Failed Timing / Failed Nets 仍然算数
        for why in run_status.failures(self.text("STATUS")):
            covered = nets if "网络" in why else any("不满足" in item for item in found)
            if not covered:
                found.append(why)
        return found

    @property
    def missing(self) -> list[str]:
        """读不到、因此无法确认的项。"""
        labels = (("wns_ns", "WNS"), ("whs_ns", "WHS"), ("tpws_ns", "TPWS"),
                  ("failed_nets", "未布通网络数"))
        return [label for key, label in labels if self.number(key) is None]

    @property
    def verdict(self) -> str:
        if self.problems:
            return NOT_MET
        return UNKNOWN if self.missing else MET

    @property
    def description(self) -> str:
        if self.excluded:
            return f"不参与排名: {self.excluded}"
        parts = self.problems
        if self.missing:
            parts = [*parts, f"缺少 {'、'.join(self.missing)}"]
        if "NEEDS_REFRESH" not in self.props:
            parts = [*(parts or ["满足"]), "无法确认是否过期"]
        return ",".join(parts) or "满足"

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "strategy": self.text("STRATEGY"),
            "status": self.text("STATUS"),
            **{key: self.number(key) for key in _NUMBERS},
            "elapsed": self.text("STATS.ELAPSED") or None,
            "ranked": not self.excluded,
            "verdict": None if self.excluded else self.verdict,
            "note": self.description,
        }


@dataclass
class RunGroup:
    """综合来源、约束集和器件都相同的一组 run,ranked 已从好到差排好。"""

    parent: str
    constrset: str
    part: str
    ranked: list[ImplRun]
    excluded: list[ImplRun]


def parse_impl_runs(raw: str) -> list[ImplRun]:
    """解析 QUERY_IMPL_RUNS 的输出。

    Raises:
        ValueError: 工程没有打开、查询出错,或输出不完整。
    """
    runs: list[ImplRun] = []
    done = False
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("VMCP_IMPL_ERR:"):
            raise ValueError(line[len("VMCP_IMPL_ERR:"):])
        if line.startswith("VMCP_IMPL_RUN:"):
            runs.append(ImplRun(line[len("VMCP_IMPL_RUN:"):]))
        elif line.startswith("VMCP_IMPL_PROP:") and runs:
            name, _, value = line[len("VMCP_IMPL_PROP:"):].partition("=")
            runs[-1].props[name] = value
        elif line == "VMCP_IMPL_DONE":
            done = True
    if not done:
        raise ValueError("run 列表没有读完整")
    return runs


def _natural(name: str) -> list:
    """impl_2 排在 impl_10 前面。"""
    return [int(p) if p.isdecimal() else p for p in re.split(r"([0-9]+)", name)]


def _rank_key(run: ImplRun):
    wns = run.number("wns_ns")
    return (
        _LEVEL[run.verdict],
        any("网络" in item for item in run.problems),
        -wns if wns is not None else math.inf,
        _natural(run.name),
    )


def group_runs(runs: list[ImplRun]) -> list[RunGroup]:
    groups: dict[tuple[str, str, str], RunGroup] = {}
    for run in sorted(runs, key=lambda r: _natural(r.name)):
        key = (run.text("PARENT"), run.text("CONSTRSET"), run.text("PART"))
        group = groups.setdefault(key, RunGroup(*key, ranked=[], excluded=[]))
        (group.excluded if run.excluded else group.ranked).append(run)
    for group in groups.values():
        group.ranked.sort(key=_rank_key)
    return list(groups.values())


def _advice(group: RunGroup, session_id: str) -> list[str]:
    if not group.ranked:
        return ["没有可以比较的 run: 需要布线完成,并且结果没有过期。"]
    best = group.ranked[0]
    others = len(group.ranked) - 1
    if best.verdict == MET:
        met = sum(run.verdict == MET for run in group.ranked)
        if not others:
            reason = "只有它可以参与比较,setup、hold、脉宽都满足,网络全部布通"
        elif met == 1:
            reason = "只有它的 setup、hold、脉宽都满足,网络全部布通"
        else:
            reason = f"{met} 个 run 满足全部时序并且布通,它的 WNS 最大"
        extra = "" if session_id == "default" else f", session_id='{session_id}'"
        return [
            f"建议: {best.name}。{reason}。",
            f"下一步: 先 run_tcl('open_run {best.name}'{extra}) 打开它,"
            f"再 check_bitstream_readiness(impl_run='{best.name}'{extra})",
        ]
    if best.verdict == UNKNOWN:
        return [
            f"没有能确认满足的 run。{best.name} 没有发现违例,但{best.description},"
            "请打开它后用 get_timing_report 确认。"
        ]
    return [
        f"没有满足的 run。排在最前的是 {best.name},问题是: {best.description}。",
        f"下一步: 先打开它(open_run {best.name}),再用 get_timing_report 看违例路径。",
    ]


def _width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def _table(rows: list[list[str]]) -> list[str]:
    widths = [max(_width(row[i]) for row in rows) for i in range(len(rows[0]))]
    return [
        "  ".join(c + " " * (w - _width(c)) for c, w in zip(row, widths, strict=True)).rstrip()
        for row in rows
    ]


def _row(run: ImplRun) -> list[str]:
    def ns(key: str) -> str:
        value = run.number(key)
        # 没布线的估算值不展示,免得被拿去和布线后的结果比
        return "—" if value is None or run.excluded else f"{value:+.3f}"

    nets = run.number("failed_nets")
    return [
        run.name, run.text("STRATEGY") or "—", ns("wns_ns"), ns("tns_ns"), ns("whs_ns"),
        ns("tpws_ns"), "—" if nets is None or run.excluded else f"{nets:.0f}",
        run.text("STATS.ELAPSED") or "—", run.description,
    ]


def format_run_comparison(runs: list[ImplRun], session_id: str = "default") -> str:
    if not runs:
        return "工程里没有实现 run,没有可以对比的结果。"
    groups = group_runs(runs)
    out = [f"=== 实现 run 对比({len(runs)} 个)==="]
    if len(groups) > 1:
        out.append("综合来源、约束集或器件不同的 run 不能直接比较,下面分组排名。")
    header = ["run", "策略", "WNS", "TNS", "WHS", "TPWS", "未布通", "耗时", "结果"]
    for group in groups:
        out += ["", f"综合: {group.parent or '未知'}  约束集: {group.constrset or '未知'}"
                    f"  器件: {group.part or '未知'}"]
        out += _table([header, *map(_row, [*group.ranked, *group.excluded])])
        if not (group.parent and group.constrset and group.part):
            out.append("[WARN] 综合来源、约束集或器件读不到,无法确认这些 run 的条件相同。")
        out += _advice(group, session_id)
    out += ["", "时间单位 ns。数值是 Vivado 在各 run 完成时记录的,不代表完整签核。"]
    return "\n".join(out)


def comparison_dict(runs: list[ImplRun], session_id: str) -> dict:
    return {
        "schema_version": 1, "kind": "vivado_run_comparison", "session_id": session_id,
        "groups": [
            {
                "parent": group.parent or None, "constrset": group.constrset or None,
                "part": group.part or None,
                # 只有确认全部满足时才给出推荐
                "recommended": next(
                    (r.name for r in group.ranked[:1] if r.verdict == MET), None),
                "runs": [r.to_dict() for r in [*group.ranked, *group.excluded]],
            }
            for group in group_runs(runs)
        ],
    }
