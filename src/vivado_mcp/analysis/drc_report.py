"""读取实现 run 自动生成的 DRC 和 methodology 报告的汇总表。

报告由 Vivado 在布线后写进 run 目录,这里只读文件,不重新运行检查。没有报告
(用户关掉了,或是老工程)不算风险,只写明没有检查、怎么补查。
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

DRC, METHODOLOGY = "DRC", "Methodology"
_COMMANDS = {DRC: "report_drc", METHODOLOGY: "report_methodology"}
_SUFFIXES = {DRC: "_drc_routed.rpt", METHODOLOGY: "_methodology_drc_routed.rpt"}
_SERIOUS = ("Error", "Critical Warning")
# 布线后报告里只是 Critical Warning,但 write_bitstream 时会升级为 Error(UG906 第 5 章)。
# 用户自己把它们降级成 Warning 时不算。
_FAILS_BITSTREAM = ("NSTD-1", "UCIO-1")
_MAX_RULES = 8

# 规则 → (含义, 下一步)。只收有官方依据的规则,其他规则显示报告原文。
# TIMING-xx 出自 UG906 (v2021.2) 附录 A;NSTD-1、UCIO-1 在 write_bitstream 时升级为
# Error 出自 UG906 第 5 章;BIVC-1 出自 AMD 答复记录 64450,LUTLP-1 出自 60591 和
# AMD 官方论坛的说明;RTSTAT-1 就是规则标题 Unrouted nets。
_RULES = {
    "NSTD-1": ("有端口没有指定电平标准(IOSTANDARD),生成比特流时会报错",
               "用 xdc_lint 找出这些端口,在 XDC 里补上 IOSTANDARD"),
    "UCIO-1": ("有端口没有指定管脚,生成比特流时会报错",
               "在 XDC 里给这些端口补上 PACKAGE_PIN;端口不该出现时检查顶层设置"),
    "BIVC-1": ("同一个 Bank 里的端口需要不同的 VCCO 电压",
               "让同一 Bank 的 IOSTANDARD 电压一致,或把端口换到别的 Bank"),
    "RTSTAT-1": ("有网络没有布通",
                 "运行 report_route_status 查看是哪些网络"),
    "LUTLP-1": ("组合逻辑形成了环路,可能振荡,时序分析也不准",
                "修改 RTL 去掉环路,例如在环路里加寄存器"),
    "TIMING-1": ("自己定义的时钟波形和 MMCM/PLL 的设置不一致,时序分析不可信",
                 "删掉这条时钟约束,改用 Vivado 自动推导的时钟"),
    "TIMING-2": ("主时钟定义在了不合适的位置,时钟偏斜会算错",
                 "把 create_clock 移到时钟的源头,一般是输入端口"),
    "TIMING-3": ("在 MMCM/PLL 的输出上又定义了主时钟,切断了它和输入时钟的关系",
                 "删掉这条 create_clock,改用 Vivado 自动推导的时钟"),
    "TIMING-4": ("时钟路径的下游又定义了一次主时钟,覆盖了上游的时钟",
                 "删掉下游的 create_clock,或改成 create_generated_clock"),
    "TIMING-5": ("生成时钟的波形和输入时钟对不上",
                 "按实际的分频、相位或反相关系改正 create_generated_clock"),
    "TIMING-6": ("两个时钟没有共同的主时钟,却被当成同步时钟分析,时序满足也可能在板上出错",
                 "确认两个时钟的关系:异步的加时钟域约束和同步电路,同步的改正时钟定义"),
    "TIMING-7": ("两个时钟没有共同节点,无法确认它们在板上是同步的",
                 "异步的加时钟域约束和同步电路;确认是同步的,可以豁免这条检查"),
    "TIMING-8": ("两个时钟找不到公共周期,时序分析不一定覆盖最坏情况",
                 "按异步时钟处理:加时钟域约束,并确认有同步电路"),
    "TIMING-13": ("最大/最小延迟约束的起点或终点不合适,一些路径没有被分析",
                  "改正 set_max_delay / set_min_delay 的起点和终点"),
    "TIMING-14": ("时钟路径上有 LUT,会增大时钟偏斜",
                  "修改设计,不要用逻辑门控时钟,改用时钟使能或 BUFGCE"),
    "TIMING-17": ("有寄存器没有时钟约束,相关路径没有做时序分析",
                  "给驱动它们的时钟补上 create_clock 或 create_generated_clock"),
    "TIMING-20": ("有锁存器没有时钟约束,相关路径没有做时序分析",
                  "给锁存器控制端的时钟源补上时钟约束;不想要锁存器时修改 RTL"),
    "TIMING-25": ("高速收发器输出时钟的约束和收发器设置不一致,或缺少参考时钟定义",
                  "核对收发器参考时钟的 create_clock 和输出时钟的周期"),
    "TIMING-26": ("高速收发器的输出时钟没有定义,相关逻辑没有做时序分析",
                  "给收发器的参考时钟输入端口补上 create_clock"),
    "TIMING-27": ("主时钟定义在了层次化引脚上,两边的时钟偏斜会算错",
                  "删掉这条 create_clock,确实需要时改用 create_generated_clock"),
}

_ROW = re.compile(
    r"^\|\s*([A-Za-z][\w.]*-\d+)\s*\|\s*([A-Za-z][A-Za-z ]*?)\s*\|\s*(.*?)\s*\|\s*(\d+)\s*\|$"
)
_LINE = re.compile(r"^VMCP_CHECK_RPT:(\w+)\|(\w+)\|(.*)$", re.M)


@dataclass
class CheckReport:
    """一类检查的结果。problem 非空表示没有可用的报告。"""

    kind: str
    path: str = ""
    problem: str = ""
    old: bool = False
    rules: list[tuple[str, str, str, int]] = field(default_factory=list)
    counts: Counter = field(default_factory=Counter)
    total: int | None = None

    @property
    def blocking(self) -> bool:
        # 旧报告里的错误不一定还在,不能据此阻塞
        return not self.problem and not self.old and (
            self.counts["Error"] > 0 or bool(self._bitstream_failures))

    @property
    def _bitstream_failures(self) -> list[str]:
        return list(dict.fromkeys(
            r[0] for r in self.rules if r[0] in _FAILS_BITSTREAM and r[1] in _SERIOUS))

    @property
    def risky(self) -> bool:
        return not self.problem and any(self.counts[s] for s in _SERIOUS)

    @property
    def summary(self) -> str:
        """各级别的数量;没有报告时说明没有检查。"""
        if self.problem:
            return f"{self.problem},未检查"
        parts = [f"{severity} {self.counts[severity]}" for severity in _SERIOUS]
        parts += [f"{s} {n}" for s, n in self.counts.items() if s not in _SERIOUS]
        notes = ["报告是旧的"] if self.old else []
        if self.total != sum(self.counts.values()):
            notes.append("报告内容不完整,数量可能偏少")
        return ", ".join(parts) + (f" ({'; '.join(notes)})" if notes else "")

    @property
    def headline(self) -> str:
        """放进风险列表的一句话;没有风险时为空。"""
        if not self.risky:
            return ""
        names = "、".join(dict.fromkeys(r[0] for r in self.rules if r[1] in _SERIOUS))
        counts = "、".join(f"{self.counts[s]} 条 {s}" for s in _SERIOUS if self.counts[s])
        text = f"{self.kind} 有 {counts}({names})"
        if failures := self._bitstream_failures:
            text += f",其中 {'、'.join(failures)} 在生成比特流时会报错"
        return text

    @property
    def old_note(self) -> str:
        if self.problem or not self.old:
            return ""
        return f"{self.kind} 报告是旧的:它比布线结果更早生成,请重新运行检查"


def parse_check_reports(raw: str) -> list[CheckReport]:
    """解析 query_check_reports 的输出。没有任何输出时视为没有找到报告。"""
    reports = {kind: CheckReport(kind, problem="没有找到报告") for kind in _COMMANDS}
    for kind, key, value in _LINE.findall(raw):
        report = reports.get(kind)
        if report is None:
            continue
        value = value.strip()
        if key == "file":
            report.path, report.problem = value, ""
        elif key == "error":
            report.problem = f"报告读取失败({value})"
        elif key == "old":
            report.old = value == "1"
        elif key == "line":
            if m := _ROW.match(value):
                rule, severity, title, count = m.groups()
                report.rules.append((rule, severity, title, int(count)))
                report.counts[severity] += int(count)
            elif m := re.match(r"Violations found:\s*(\d+)", value):
                report.total = int(m[1])
    for report in reports.values():
        # 总数和表格对不上,说明没有读全,不能写成 0 条
        if not report.problem and report.total != sum(report.counts.values()):
            if not report.risky:
                report.problem = "报告格式不认识或内容不完整"
    return list(reports.values())


def _rerun_command(report: CheckReport, impl_run: str, raw: str) -> str:
    """补做检查的命令。写回 run 目录的标准位置,下次检查就能读到。"""
    path = report.path
    if not path:
        m = re.search(r"^VMCP_CHECK_DIR:(.*)\|(.*)$", raw, re.M)
        if not m or not m[1].strip() or not m[2].strip():
            return f"run_tcl('open_run {impl_run}; {_COMMANDS[report.kind]} -return_string')"
        path = f"{m[1].strip()}/{m[2].strip()}{_SUFFIXES[report.kind]}"
    return f"run_tcl('open_run {impl_run}; {_COMMANDS[report.kind]} -file {{{path}}}')"


def format_check_reports(reports: list[CheckReport], impl_run: str, raw: str) -> list[str]:
    """正文:每类检查一行数量,下面列出 Error 和 Critical Warning 的规则。"""
    out = []
    for report in reports:
        out.append(f"{report.kind}: {report.summary}")
        if report.problem or report.old:
            out.append(f"  需要时运行: {_rerun_command(report, impl_run, raw)}")
        if report.problem:
            continue
        serious = sorted((r for r in report.rules if r[1] in _SERIOUS),
                         key=lambda r: (_SERIOUS.index(r[1]), -r[3]))
        for rule, severity, title, count in serious[:_MAX_RULES]:
            meaning, step = _RULES.get(rule, (title, ""))
            out.append(f"  - {rule} ({severity}, {count} 条): {meaning}")
            if step:
                out.append(f"    处理: {step}")
        if len(serious) > _MAX_RULES:
            out.append(f"  另有 {len(serious) - _MAX_RULES} 种规则没有列出")
        if serious:
            out.append(f"  详情见报告: {report.path}")
    return out
