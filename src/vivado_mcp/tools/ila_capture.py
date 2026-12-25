"""板上 ILA 采集:列出探针、设触发、等待、读回并存成 VCD。

供 query_waveform 的 capture 参数使用,本身不注册工具。
"""

import asyncio
import os
import re
import time
from dataclasses import dataclass, field

from vivado_mcp.analysis.vcd_parser import (
    VcdError,
    check_condition,
    query_vcd,
    validate_query,
)
from vivado_mcp.tcl_scripts import ARM_HW_ILA, QUERY_HW_ILAS, SAVE_HW_ILA, WAIT_HW_ILA
from vivado_mcp.vivado.tcl_utils import tcl_quote, to_tcl_path

_KEYS = {
    "ila", "trigger", "match", "now", "depth", "position", "timeout", "overwrite", "resume",
}
_MAX_TIMEOUT = 600
_MAX_SIGNALS = 32
# 每次只让 Vivado 等几秒:等待期间界面会卡住,会话也不能做别的事
_WAIT_SLICE = 3.0
# 采集结束后可能的状态,各版本叫法不同
_FINISHED = ("IDLE", "FULL", "STOPPED")
# Vivado 导出 ILA 数据时,所有探针都放在这个 scope 下面
_SCOPE = "dut."
# 触发前保留多少个采样,作为默认的查询起点
_LEAD_SAMPLES = 16

_OPERATORS = {"==": "eq", "!=": "neq", ">=": "gteq", "<=": "lteq", ">": "gt", "<": "lt"}
_VALUE_RE = re.compile(
    r"\s*(==|!=|>=|<=|>|<)?\s*(?:(\d*)'([bBhHdD])([0-9a-zA-Z_]+)|([0-9a-zA-Z_]+))\s*", re.ASCII,
)


@dataclass
class HwProbe:
    """ILA 的一个探针。"""

    name: str
    width: int | None       # 读不到位宽时为 None
    can_trigger: bool


@dataclass
class HwIla:
    """器件上的一个 ILA。"""

    name: str
    depth: int | None
    status: str
    cell: str = ""
    probes: list[HwProbe] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "ila": self.name, "instance": self.cell, "depth": self.depth, "status": self.status,
            "probes": [
                {"name": p.name, "width": p.width, "can_trigger": p.can_trigger}
                for p in self.probes
            ],
        }


def _bad(message: str) -> VcdError:
    return VcdError("invalid_capture", message)


def parse_ilas(output: str) -> tuple[str, list[HwIla]]:
    """解析 QUERY_HW_ILAS 的输出,返回 (器件名, ILA 列表)。"""
    device, ilas = "", []
    for line in output.splitlines():
        key, _, rest = line.partition(":")
        if key == "VMCP_ILA_DEV":
            device = rest.strip()
        elif key == "VMCP_ILA":
            depth, status, name = rest.split("|", 2)
            ilas.append(HwIla(name, int(depth) if depth.isdecimal() else None, status))
        elif key == "VMCP_ILA_CELL" and ilas:
            ilas[-1].cell = rest
        elif key == "VMCP_PROBE" and ilas:
            compare, bits, name = rest.split("|", 2)
            width = compare or bits
            ilas[-1].probes.append(
                HwProbe(name, int(width) if width.isdecimal() else None, bool(compare))
            )
    return device, ilas


def compare_value(value: str | int, width: int) -> str:
    """把触发条件换成 Vivado 的写法,如 ">=8'h10" 换成 gteq8'b00010000。整数按十进制。"""
    if type(value) is int and value >= 0:
        value = f"'d{value}"
    match = _VALUE_RE.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise _bad(
            f"触发值 {value!r} 看不懂。可以写二进制 \"1\"、\"10xx\",或 \"8'h3F\"、\"'d10\","
            '前面可以加 != > >= < <=;单比特边沿写 "R"(上升)、"F"(下降)、"B"(任意)。'
        )
    operator, size, base, based, plain = match.groups()
    operator = operator or "=="
    digits = (based or plain).replace("_", "").upper()
    base = (base or "b").lower()
    if size and int(size) != width:
        raise _bad(f"触发值 {value!r} 写的是 {size} 位,探针是 {width} 位。")
    if base == "b":
        if not re.fullmatch(r"[01XRFBN]+", digits):
            raise _bad(f"触发值 {value!r} 不是二进制。十六进制写成 \"'h3F\",十进制写成 \"'d63\"。")
        bits = digits
    elif base == "h":
        if not re.fullmatch(r"[0-9A-FX]+", digits):
            raise _bad(f"触发值 {value!r} 不是十六进制。")
        bits = "".join("XXXX" if d == "X" else f"{int(d, 16):04b}" for d in digits)
    else:
        if not digits.isdecimal():
            raise _bad(f"触发值 {value!r} 不是十进制。")
        bits = f"{int(digits):b}"
    # 多出来的高位只有全是 0 时才能去掉,否则是写错了位宽
    extra, bits = bits[:-width], bits[-width:]
    if extra.strip("0"):
        raise _bad(f"触发值 {value!r} 超过探针的 {width} 位。")
    bits = bits.rjust(width, "X" if bits[0] == "X" else "0")
    if not bits.strip("X"):
        raise _bad(f"触发值 {value!r} 没有任何条件。想立即采集请用 \"now\": true。")
    if operator not in ("==", "!=") and not re.fullmatch("[01]+", bits):
        raise _bad(f"触发值 {value!r} 比较大小时不能包含 x 或边沿。")
    return f"{_OPERATORS[operator]}{width}'b{bits}"


def _check_int(capture: dict, key: str, low: int, high: int) -> int | None:
    value = capture.get(key)
    if value is not None and (type(value) is not int or not low <= value <= high):
        raise _bad(f"{key} 必须是 {low} 到 {high} 之间的整数。")
    return value


def _check_options(capture: dict) -> None:
    unknown = set(capture) - _KEYS
    if unknown:
        raise _bad(f"capture 里有不认识的字段: {sorted(unknown)}。可用的: {sorted(_KEYS)}。")
    for key in ("now", "overwrite", "resume"):
        if not isinstance(capture.get(key, False), bool):
            raise _bad(f"{key} 必须是 true 或 false。")
    if capture.get("ila") is not None and not isinstance(capture["ila"], str):
        raise _bad("ila 必须是名称。")
    trigger = capture.get("trigger")
    if trigger is not None and (not isinstance(trigger, dict) or not trigger):
        raise _bad('trigger 写成 {"探针名": "值"},至少一项。')
    if sum(bool(capture.get(key)) for key in ("trigger", "now", "resume")) > 1:
        raise _bad("trigger、now 和 resume 只能用一个。")
    if capture.get("match", "all") not in ("all", "any"):
        raise _bad('match 只能是 "all"(全部满足)或 "any"(任意一个满足)。')
    depth = _check_int(capture, "depth", 1, 2**20)
    if depth and depth & (depth - 1):
        raise _bad("depth 必须是 2 的整数次幂,例如 1024。")
    _check_int(capture, "position", 0, 2**20 - 1)
    _check_int(capture, "timeout", 1, _MAX_TIMEOUT)


def _check_output_path(file_path: str, overwrite: bool) -> str:
    if not file_path:
        raise _bad("请用 file_path 指定波形存到哪个 .vcd 文件。")
    path = os.path.abspath(os.path.expanduser(file_path))
    if not path.lower().endswith(".vcd"):
        raise _bad("file_path 必须以 .vcd 结尾。")
    if not os.path.isdir(os.path.dirname(path)):
        raise _bad(f"文件夹不存在: {os.path.dirname(path)}")
    if os.path.isdir(path) or (os.path.exists(path) and not overwrite):
        raise _bad(f'文件已经存在: {path}。换一个名字,或者加上 "overwrite": true。')
    return path


def _pick_ila(ilas: list[HwIla], wanted: str | None) -> HwIla:
    if wanted is None:
        if len(ilas) == 1:
            return ilas[0]
    else:
        for ila in ilas:
            if wanted in (ila.name, ila.cell):
                return ila
    names = "、".join(f"{i.name}({i.cell})" if i.cell else i.name for i in ilas)
    problem = "有多个 ILA,请用 ila 指定" if wanted is None else f"没有名为 {wanted} 的 ILA"
    raise _bad(f"{problem}。现有的: {names}")


def _trigger_pairs(ila: HwIla, trigger: dict) -> list[tuple[str, str]]:
    probes = {p.name: p for p in ila.probes}
    pairs = []
    for name, value in trigger.items():
        probe = probes.get(name.removeprefix(_SCOPE))
        if probe is None:
            raise _bad(f"{ila.name} 没有探针 {name}。现有的: {'、'.join(probes) or '无'}")
        if not probe.can_trigger or not probe.width:
            raise _bad(f"探针 {name} 只能采集,不能用来触发。")
        pairs.append((probe.name, compare_value(value, probe.width)))
    return pairs


def _check_signals(ila: HwIla, names) -> None:
    """采集前先核对名字,免得等到触发后才发现写错。"""
    known = {p.name for p in ila.probes}
    missing = [n for n in names if n.removeprefix(_SCOPE) not in known]
    if missing:
        existing = "、".join(p.name for p in ila.probes) or "无"
        raise _bad(f"{ila.name} 没有这些探针: {'、'.join(missing)}。现有的: {existing}")


def _condition_signals(condition: dict | None) -> list[str]:
    if not isinstance(condition, dict):
        return []
    values = condition.get("values")
    names = list(values) if isinstance(values, dict) else [condition.get("signal")]
    return [n for n in names if isinstance(n, str)]


async def _run(session, tcl: str, timeout: float = 30.0) -> str:
    result = await session.execute(tcl, timeout=timeout)
    if result.is_error:
        raise VcdError("vivado_error", result.output.strip() or "Vivado 没有说明原因")
    return result.output


def _tagged(output: str, tag: str) -> str:
    for line in output.splitlines():
        if line.startswith(tag):
            return line[len(tag):]
    raise VcdError("vivado_error", f"Vivado 的返回里没有 {tag}")


async def _wait(session, ila_tcl: str, timeout: int) -> tuple[bool, str]:
    """等到采集完成。返回 (是否完成, 最后的状态)。"""
    deadline = time.monotonic() + timeout
    while True:
        part = min(_WAIT_SLICE, max(deadline - time.monotonic(), 0.5))
        output = await _run(
            session, WAIT_HW_ILA.format(ila=ila_tcl, minutes=f"{part / 60:.4f}"), part + 30,
        )
        failed, elapsed, status, error = _tagged(output, "VMCP_ILA_WAIT:").split("|", 3)
        state = status.upper()
        early = int(elapsed) < part * 800      # 毫秒;没有等满就返回,说明不是超时
        if failed == "1" and early:
            raise VcdError("vivado_error", error)
        # WAITING FOR TRIGGER / PRE-TRIGGER CAPTURE / POST-TRIGGER CAPTURE 都是没有采完
        if failed == "0" and "TRIGGER" not in state and (early or state in _FINISHED):
            return True, status
        if time.monotonic() >= deadline:
            return False, status
        await asyncio.sleep(0.3)


def _not_triggered(ila: HwIla, status: str, timeout: int) -> VcdError:
    if "PRE-TRIGGER" in status.upper():
        reason = (
            "还在采触发前的数据,很可能是 ILA 的时钟没有跑起来。检查这个时钟和 MMCM/PLL 是否锁定。"
        )
    else:
        reason = (
            '触发条件没有出现。可以用 "now": true 立即采一段,看信号实际是什么值,'
            "再检查触发值和是否需要先操作板子。"
        )
    return VcdError(
        "not_triggered",
        f"等了 {timeout} 秒没有采集完成(状态: {status or '未知'})。{reason}\n"
        f'{ila.name} 还在等触发。想接着等,用 "resume": true 再调用一次。',
    )


def _analyse(path: str, signals, condition, start, end, max_events, first, trigger_sample, depth):
    """分析刚存下的 VCD。探针名不带 scope 时自动补上。"""
    found = query_vcd(path, max_events=1000)
    paths = [s["path"] for s in found["signals"]]

    def full(name: str) -> str:
        return name if name in paths or _SCOPE + name not in paths else _SCOPE + name

    if signals:
        signals = [full(name) for name in signals]
    else:
        # 触发和条件用到的信号排在前面
        usable = {s["path"] for s in found["signals"] if s["type"] not in ("real", "event")}
        order = [full(name) for name in first] + paths
        signals = [p for p in dict.fromkeys(order) if p in usable][:_MAX_SIGNALS]
    if condition:
        condition = dict(condition)
        if isinstance(condition.get("signal"), str):
            condition["signal"] = full(condition["signal"])
        if isinstance(condition.get("values"), dict):
            condition["values"] = {full(k): v for k, v in condition["values"].items()}
    if start is None:
        start = max(0, (trigger_sample or 0) - _LEAD_SAMPLES)
        if end is not None:
            start = min(start, end)
    result = query_vcd(path, signals, start, end, max_events, condition)
    if depth and result["last_scanned_time"] <= depth:
        # 文件里写的 1ps 只是占位,不能拿来换算时间
        result["timescale"], result["time_unit"] = None, "ila_samples"
        result["warnings"].append("时间单位是采样序号:每个 ILA 时钟采一次,不是皮秒。")
    if len(paths) > len(signals) and len(signals) == _MAX_SIGNALS:
        result["warnings"].append(f"共 {len(paths)} 个信号,这里只分析了 {_MAX_SIGNALS} 个。")
    return result


async def capture_ila(
    session, file_path: str, capture: dict, signals, start_time, end_time, max_events, condition,
) -> dict:
    """按 capture 列出 ILA,或采集一次并分析。出错时抛 VcdError。"""
    if not isinstance(capture, dict):
        raise _bad("capture 必须是对象,例如 {} 或 {\"now\": true}。")
    _check_options(capture)
    acting = [key for key in ("trigger", "now", "resume") if capture.get(key)]
    if acting:
        path = _check_output_path(file_path, capture.get("overwrite", False))
        used = _condition_signals(condition)
        validate_query(signals or used, start_time or 0, end_time, max_events, condition)

    device, ilas = parse_ilas(await _run(session, QUERY_HW_ILAS))
    if not device:
        raise VcdError(
            "no_device",
            "没有连接开发板。先用 program_device 下载带 ILA 的比特流和配套的 .ltx,它会连好板子。",
        )
    if not ilas:
        raise VcdError(
            "no_ila",
            f"{device} 上没有检测到 ILA。请确认比特流里插了 ILA、下载时加载了配套的 .ltx,"
            "并且 dbg_hub 的时钟在运行。",
        )
    if not acting:
        return {
            "schema_version": 1, "success": True, "device": device, "captured": False,
            "ilas": [ila.as_dict() for ila in ilas],
            "next": '加上 "trigger": {"探针名": "值"} 等触发,或 "now": true 立即采集。',
        }

    ila = _pick_ila(ilas, capture.get("ila"))
    trigger = capture.get("trigger") or {}
    pairs = _trigger_pairs(ila, trigger)
    names = [*(signals or []), *used]
    _check_signals(ila, names)
    widths = {p.name: p.width for p in ila.probes}
    chosen = {n: {"width": widths[n.removeprefix(_SCOPE)]} for n in names}
    if all(item["width"] for item in chosen.values()):
        check_condition(condition, chosen)
    ila_tcl = tcl_quote(ila.name)
    timeout = capture.get("timeout") or 30
    now = capture.get("now", False)
    if not capture.get("resume"):
        await _run(session, ARM_HW_ILA.format(
            ila=ila_tcl, depth=capture.get("depth") or "",
            # 立即采集时没有触发前的数据
            position=0 if now else _blank_if_none(capture.get("position")),
            match="OR" if capture.get("match") == "any" else "AND",
            probes=" ".join(f"{tcl_quote(n)} {tcl_quote(v)}" for n, v in pairs),
            now="-trigger_now" if now else "",
        ))
    done, status = await _wait(session, ila_tcl, timeout)
    if not done:
        raise _not_triggered(ila, status, timeout)

    saved = await _run(session, SAVE_HW_ILA.format(
        ila=ila_tcl, path=to_tcl_path(path), force="-force" if capture.get("overwrite") else "",
    ), 120.0)
    depth, position = (
        int(v) if v.strip().isdecimal() else None
        for v in _tagged(saved, "VMCP_ILA_SAVED:").split("|", 1)
    )
    trigger_sample = None if now else position
    info = {
        "device": device, "ila": ila.name, "instance": ila.cell, "depth": depth,
        "trigger": dict(pairs), "match": capture.get("match", "all"),
        "trigger_sample": trigger_sample,
    }
    try:
        result = await asyncio.to_thread(
            _analyse, path, signals, condition, start_time, end_time, max_events,
            [*(name for name, _ in pairs), *used], trigger_sample, depth,
        )
    except (VcdError, OSError) as exc:
        code = exc.code if isinstance(exc, VcdError) else "file_error"
        raise VcdError(code, f"波形已经采集并保存到 {path},但分析失败: {exc}") from exc
    result["capture"] = info
    return result


def _blank_if_none(value):
    return "" if value is None else value
