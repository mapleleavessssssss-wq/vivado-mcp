"""从 XSim 的整份日志里得出仿真结果:有没有报错、第一个错误在哪、有没有跑到 $finish。

只认行首的 Error: / Fatal: / Failure: / ERROR: / FATAL_ERROR: 和 UVM_ERROR / UVM_FATAL,
testbench 用 $display 打印在句子中间的不算。
没有找到错误不等于测试通过:testbench 可能根本没有检查结果,所以从不说"通过"。
"""

from __future__ import annotations

import locale
import os
import re
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

_MAX_MESSAGES = 20
_MAX_SHOWN = 5
_COMPILE_LOGS = ("xvlog.log", "xvhdl.log", "compile.log")
_ELABORATE_LOG, _SIMULATE_LOG = "elaborate.log", "simulate.log"

# UVM 结尾的汇总写成 "UVM_ERROR :    2",是数量不是错误,所以排除后面跟冒号的
_ERROR = re.compile(
    r"^(?:(Error|Fatal|Failure|ERROR|FATAL_ERROR):|(UVM_ERROR|UVM_FATAL)\s+(?!:))\s*(.*)$"
)
# 紧跟在 $error / $fatal / VHDL assert 后面:Time: 10 us  Iteration: 0  Process: /tb/chk  File: a.sv
_CONTEXT = re.compile(r"^Time:\s*([\d.]+\s*[munpf]?s)\b(.*)$")
_PROCESS = re.compile(r"\b(?:Process|Scope):\s*(\S+)")
_FILE = re.compile(r"\bFile:\s*(.+?)(?:\s+Line:\s*(\d+))?\s*$")
_FINISH = re.compile(
    r'^\$(finish|stop) called at time\s*:\s*(.+?)(?:\s*:\s*File\s+"(.*)"\s+Line\s+(\d+))?\s*$',
    re.I,
)
_SELF_REPORT = re.compile(r"\b(?:pass(?:ed)?|fail(?:ed|ure)?)\b", re.I)
# 仿真程序自己退出或被结束时,Vivado 写在日志里的话(2019.1 实测)
_ENGINE_LOST = re.compile(
    r"^(?:Simulation engine not responding|The simulator has terminated in an unexpected manner)"
)
# 错误正文可能换行,Time: 行最多往后找这么多行
_CONTEXT_LINES = 3


@dataclass
class SimMessage:
    """一条错误。time / process / location 取不到时为空。"""

    severity: str
    text: str
    line: int
    time: str = ""
    process: str = ""
    location: str = ""


@dataclass
class SimLogResult:
    """一份日志的结果。messages 只留前面若干条,counts 是全部数量。"""

    path: str = ""
    modified: float = 0.0
    counts: Counter = field(default_factory=Counter)
    messages: list[SimMessage] = field(default_factory=list)
    finish: str = ""
    self_reported: list[tuple[int, str]] = field(default_factory=list)
    engine_lost: int = 0  # 仿真程序中途退出的行号,0 表示没有

    @property
    def errors(self) -> int:
        return sum(self.counts.values())


def parse_sim_log(lines: Iterable[str]) -> SimLogResult:
    """逐行解析一份日志。"""
    result = SimLogResult()
    pending: SimMessage | None = None
    for number, raw in enumerate(lines, 1):
        line = raw.rstrip("\r\n")
        if m := _ERROR.match(line):
            severity = m[1] or m[2]
            result.counts[severity] += 1
            pending = SimMessage(severity, m[3].strip(), number)
            if len(result.messages) < _MAX_MESSAGES:
                result.messages.append(pending)
            continue
        if pending and (m := _CONTEXT.match(line)):
            pending.time = m[1]
            if process := _PROCESS.search(m[2]):
                pending.process = process[1]
            if file := _FILE.search(m[2]):
                pending.location = file[1] + (f":{file[2]}" if file[2] else "")
            pending = None
            continue
        if pending and number - pending.line >= _CONTEXT_LINES:
            pending = None
        if m := _FINISH.match(line):
            place = f", {m[3]} 第 {m[4]} 行" if m[3] else ""
            result.finish = f"${m[1].lower()}, {m[2]}{place}"
        elif _ENGINE_LOST.match(line):
            result.engine_lost = result.engine_lost or number
        elif line.startswith("Command failed:"):  # Vivado 的提示,不是 testbench 打印的
            continue
        elif _SELF_REPORT.search(line):
            result.self_reported = [*result.self_reported, (number, line.strip()[:200])][-3:]
    return result


def _decode(raw: bytes) -> str:
    """中文 Windows 上日志可能是系统编码,也可能是 UTF-8。"""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode(locale.getpreferredencoding(False), errors="replace")


def read_sim_log(path: str) -> SimLogResult:
    """读取并解析整份日志。文件可能很大,逐行读。

    Raises:
        OSError: 文件打不开。
    """
    with open(path, "rb") as f:
        result = parse_sim_log(map(_decode, f))
        result.modified = os.fstat(f.fileno()).st_mtime
    result.path = path
    return result


def _name(result: SimLogResult) -> str:
    return result.path.replace("\\", "/").rsplit("/", 1)[-1].lower()


def _describe(message: SimMessage) -> list[str]:
    when = f"{message.time}  " if message.time else ""
    out = [f"  第 {message.line} 行 {message.severity}: {when}{message.text}"]
    details = [f"位置: {message.location}" if message.location else "",
               f"进程: {message.process}" if message.process else ""]
    if any(details):
        out.append("    " + "  ".join(d for d in details if d))
    return out


def _errors(title: str, results: list[SimLogResult]) -> list[str]:
    total = sum(r.errors for r in results)
    if not total:
        return [f"{title}: 没有发现错误"]
    counts = sum((r.counts for r in results), Counter())
    out = [f"{title}: 发现 {total} 条错误({', '.join(f'{k} {n}' for k, n in counts.items())})"]
    messages = [m for r in results for m in r.messages]
    for message in messages[:_MAX_SHOWN]:
        out.extend(_describe(message))
    if total > _MAX_SHOWN:
        out.append(f"  其余 {total - min(len(messages), _MAX_SHOWN)} 条见日志")
    return out


def _without_duplicates(compiled: list[SimLogResult]) -> list[SimLogResult]:
    """compile.log 可能汇总了 xvlog.log 和 xvhdl.log 的内容,同一条错误不能数两遍。"""
    summary = [r for r in compiled if _name(r) == "compile.log"]
    others = [r for r in compiled if _name(r) != "compile.log"]
    if not summary or not others:
        return compiled
    return max(others, summary, key=lambda group: sum(r.errors for r in group))


def format_sim_result(
    kind: str, results: list[SimLogResult], newest_source: tuple[float, str] | None = None,
    testbench: str = "",
) -> tuple[str, bool]:
    """汇总同一次仿真的几份日志。

    Args:
        kind: 仿真类型,如 ``behav (行为仿真)``。
        results: 同一个 xsim 目录里各日志的结果。
        newest_source: 最近修改的源文件 (修改时间, 路径)。
        testbench: 检查 testbench 源码得出的一句话,说明它有没有在检查结果。

    Returns:
        (文本, 有没有发现错误)。
    """
    compiled = [r for r in results if _name(r) in _COMPILE_LOGS]
    elaborated = [r for r in results if _name(r) == _ELABORATE_LOG]
    simulated = [r for r in results if _name(r) == _SIMULATE_LOG]
    built = compiled + elaborated
    out = [f"=== 仿真结果: {kind} ==="]

    # 源文件是在编译那一步读进去的,编译日志比 simulate.log 更能说明用的是哪一版
    reference = max((r.modified for r in compiled or simulated or elaborated), default=0.0)
    if newest_source and reference and newest_source[0] > reference:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(newest_source[0]))
        out.append(f"[注意] 日志是旧的: {newest_source[1]} 在这次仿真之后改过({stamp}),"
                   "下面的结果不包含这次改动,请重新仿真。")

    if compiled:
        out += _errors("编译", _without_duplicates(compiled))
    if elaborated:
        out += _errors("展开", elaborated)
    if any(r.errors for r in built):
        out.append("结论: 编译或展开失败,仿真没有运行。先解决第一个错误。")
        return "\n".join(out), True

    if not simulated:
        out.append("结论: 没有找到 simulate.log,没有仿真的运行结果。")
        return "\n".join(out), False
    if built and max(r.modified for r in built) > simulated[0].modified:
        out.append("结论: simulate.log 比编译日志旧,是上一次运行留下的。"
                   "这次编译之后还没有运行结果。")
        return "\n".join(out), False

    run = simulated[0]
    out += _errors("运行", simulated)
    if run.engine_lost:
        out.append(f"结束: 仿真程序中途退出了(日志第 {run.engine_lost} 行),没有正常结束。"
                   "可能是被手动结束的,也可能是它自己崩溃了。")
    else:
        out.append(f"结束: {run.finish}" if run.finish else
                   "结束: 没有看到 $finish 或 $stop。可能只运行了设定的时间(默认 1000ns)就停下,"
                   "testbench 没有跑完。")
    if run.self_reported:
        out.append("testbench 自己打印的结果(只供参考,不用来下结论):")
        out.extend(f"  第 {n} 行: {text}" for n, text in run.self_reported)
    if run.errors:
        out.append("结论: 仿真有错误,没有通过。先看第一个错误。")
    elif run.engine_lost:
        out.append("结论: 仿真没有跑完,这次的结果不能用。")
    else:
        note = testbench or "请确认 testbench 会检查结果并报错。"
        out.append(f"结论: 没有发现错误,但这不等于测试通过。{note}")
    return "\n".join(out), bool(run.errors)
