"""判断正在运行的 XSim 仿真是在前进、卡住了,还是已经停下。

隔几秒取两次样,比较仿真内核占用的 CPU,以及波形文件和日志的大小。
从外面看不到仿真时间,所以 CPU 在用却没有任何输出时只能说"很可能卡住了"。
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from vivado_mcp.vivado.sim_process import SimProcess, list_sims

SAMPLE_SECONDS = 3.0
# 实测:死循环约占一个核的 40%,跑完停着时是 0
_BUSY = 0.05
_LOG_TAIL_BYTES = 16384
_LOG_TAIL_LINES = 3
_FULL_DISK_HOURS = 24
_BUILD_LOGS = ("compile", "elaborate", "xvlog", "xvhdl", "xelab", "webtalk")
_FINISH = re.compile(r"^\$(finish|stop) called at time\b", re.I | re.M)


@dataclass
class SimSample:
    """一个仿真的两次取样结果。files 是 {文件: 大小}。"""

    process: SimProcess
    seconds: float
    cpu: float
    files: dict[Path, int] = field(default_factory=dict)
    growth: dict[Path, int] = field(default_factory=dict)
    log_tail: str = ""
    disk_free: int = 0

    @property
    def state(self) -> str:
        """``advancing`` 在前进 / ``stuck`` 很可能卡住 / ``idle`` 已经停下。"""
        if any(self.growth.values()):
            return "advancing"
        return "stuck" if self.cpu / self.seconds >= _BUSY else "idle"


def _output_files(process: SimProcess, shared: bool) -> dict[Path, int]:
    """这个仿真正在写的波形和日志。shared 表示同一目录里还有别的仿真在跑。"""
    # 目录里有别的仿真时,simulate.log 不知道是谁的,只看以快照命名的文件
    pattern = f"{process.snapshot}." if shared else ""
    sizes = {}
    try:
        with os.scandir(process.directory) as entries:
            for entry in entries:
                path = Path(entry.path)
                if path.suffix.lower() not in (".wdb", ".log", ".vcd"):
                    continue
                if not entry.name.startswith(pattern):
                    continue
                # 不用 entry.stat():Windows 上正在写的文件,目录里记录的大小可能是旧的
                info = path.stat()
                if info.st_mtime >= process.started - 1:
                    sizes[path] = info.st_size
    except OSError:
        pass  # 目录读不了时只看 CPU
    return sizes


def _tail(files: dict[Path, int]) -> str:
    """仿真日志的末尾。编译和展开的日志不算。"""
    logs = [p for p in files if p.suffix.lower() == ".log" and p.stem.lower() not in _BUILD_LOGS]
    if not logs:
        return ""
    path = max(logs, key=lambda p: (p.name.lower() == "simulate.log", files[p]))
    try:
        with open(path, "rb") as f:
            f.seek(max(0, files[path] - _LOG_TAIL_BYTES))
            return f.read(_LOG_TAIL_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return ""


async def sample_sims() -> list[SimSample]:
    """给全部正在运行的仿真取样,约需 3 秒。没有仿真时立即返回。

    Raises:
        OSError: 读不了系统的进程列表。
    """
    first = await asyncio.to_thread(list_sims)
    if not first:
        return []
    folders = [p.directory for p in first]

    def files() -> dict[str, dict[Path, int]]:
        return {p.id: _output_files(p, folders.count(p.directory) > 1) for p in first}

    before, began = await asyncio.to_thread(files), time.monotonic()
    await asyncio.sleep(SAMPLE_SECONDS)
    second = {p.id: p for p in await asyncio.to_thread(list_sims)}
    after, seconds = await asyncio.to_thread(files), time.monotonic() - began

    samples = []
    for old in first:
        new = second.get(old.id)
        if new is None:  # 取样期间自己结束了
            continue
        sizes = after[old.id]
        try:
            free = shutil.disk_usage(old.directory).free
        except OSError:
            free = 0
        samples.append(SimSample(
            process=new, seconds=seconds, cpu=new.cpu - old.cpu, files=sizes,
            growth={p: n - before[old.id].get(p, 0) for p, n in sizes.items()},
            log_tail=await asyncio.to_thread(_tail, sizes), disk_free=free,
        ))
    return samples


def _duration(seconds: float) -> str:
    minutes, secs = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} 小时 {minutes} 分"
    return f"{minutes} 分 {secs} 秒" if minutes else f"{secs} 秒"


def _size(value: float) -> str:
    for unit in ("B", "KB", "MB"):
        if value < 1024:
            return f"{value:.0f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def _verdict(sample: SimSample) -> list[str]:
    in_gui = sample.process.parent.lower().startswith("vivado")
    if sample.state == "stuck":
        out = [
            "判断: 很可能卡住了。它占着 CPU,但波形和日志都没有新内容。可能的原因:",
            "  1. 时间停在原地:某个 always、forever 或 while 循环里没有延时(#),"
            "也没有等待事件(@、wait)。先检查最近改过的循环。",
            "  2. 时间其实在走,只是没有录波形也没有打印:执行了 run all,"
            "而 testbench 一直没有执行到 $finish。",
        ]
        if in_gui:
            out.append("  怎么区分:在 Vivado 里点 Break(暂停)按钮。能停下来就是第 2 种,"
                       "停不下来就是第 1 种,只能结束它。")
        return out
    if sample.state == "advancing":
        out = [
            "判断: 仿真还在往前跑,不是死循环。如果早就该结束了,常见原因是 testbench 没有 $finish,"
            "或者在等一个一直不来的信号,而时钟还在翻转。",
        ]
        if in_gui:
            out.append("  不想再等的话,先在 Vivado 里点 Break(暂停)按钮,这样能保留波形。")
        rate = sum(sample.growth.values()) / sample.seconds
        if sample.disk_free and sample.disk_free < rate * 3600 * _FULL_DISK_HOURS:
            out.append(f"  [注意] 文件每秒增长 {_size(rate)},硬盘剩余 {_size(sample.disk_free)},"
                       f"大约 {_duration(sample.disk_free / rate)}后写满。")
        return out
    ended = _FINISH.search(sample.log_tail)
    why = f"日志里有 ${ended[1].lower()}" if ended else "例如跑完了设定的时间"
    return [f"判断: 没有在计算,已经停下({why}),在等下一条命令。这是正常的,不需要结束。"]


def format_sims(samples: list[SimSample]) -> str:
    """给用户和 AI 看的说明。"""
    if not samples:
        return (
            "没有正在运行的 XSim 仿真。\n"
            "如果 launch_simulation 一直没有返回,说明还在编译或展开,仿真还没有开始。\n"
            '看上一次仿真的结果,用 get_critical_warnings(run_name="sim_1")。'
        )
    out = [f"正在运行的 XSim 仿真: {len(samples)} 个(取样 {samples[0].seconds:.0f} 秒)"]
    for sample in samples:
        process = sample.process
        starter = "Vivado" if process.parent.lower().startswith("vivado") else process.parent
        out += [
            "",
            f"=== {process.snapshot} ===",
            f"编号: {process.id}",
            f"目录: {process.directory}",
            f"已运行: {_duration(time.time() - process.started)}"
            + (f",由 {starter} 启动" if starter else ""),
            f"CPU: {sample.cpu / sample.seconds:.0%}(100% 是占满一个核)",
        ]
        for path, size in sorted(sample.files.items()):
            grown = sample.growth[path]
            if path.suffix.lower() == ".wdb" or grown:
                change = f"增长了 {_size(grown)}" if grown > 0 else "没有增长"
                out.append(f"{path.name}: {_size(size)},{change}")
        out += _verdict(sample)
        lines = [line.strip()[:200] for line in sample.log_tail.splitlines() if line.strip()]
        if lines:
            out.append("日志最后几行:")
            out += [f"  {line}" for line in lines[-_LOG_TAIL_LINES:]]
    if any(sample.state != "idle" for sample in samples):
        out += [
            "",
            "要结束某一个时,先把上面的情况告诉用户,用户同意后再调用 "
            'get_run_progress(run_name="sim_1", stop_sim="<编号>")。'
            "只会结束这一个,Vivado 和其他仿真不受影响。",
        ]
    return "\n".join(out)


def format_ended(process: SimProcess) -> str:
    return (
        f"已结束仿真 {process.snapshot}(进程 {process.pid},目录 {process.directory})。"
        "没有动其他仿真和 Vivado。\n"
        "- 卡住的 run 命令会停下,并显示 Simulation engine not responding,这是正常的。\n"
        "- 重新仿真前先运行 close_sim。\n"
        "- 已经录下的波形可能缺少最后一段。\n"
        "- 先改掉卡住的原因再重跑,否则还会卡住。"
    )
