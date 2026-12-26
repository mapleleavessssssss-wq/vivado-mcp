"""XDC 静态检查器 (pure Python,不依赖 Vivado)。

在综合/实现之前就能发现常见约束错误,避免等 30s 综合后才看到
NSTD-1/UCIO-1 之类的问题。检查维度:

1. PACKAGE_PIN 冲突:同一物理引脚被多个 port 引用
2. 漏 IOSTANDARD:有 PACKAGE_PIN 但没配 IOSTANDARD(触发 NSTD-1);
   存在无法静态展开的 IOSTANDARD 语句时只提示"无法确认"
3. 重复约束:同一 port 被多次赋同属性(后者覆盖前者)
4. create_clock 缺少 -period,或者 -period 的值写错(0、负数、漏写)
5. set_property 语法明显错误(空引脚名等)
6. 编码降级提示:文件既非 UTF-8 也非 GBK 时按替换符降级解码,检查结果可能不完整
7. 行尾注释前缺分号:Tcl 会把 # 当成命令参数,这条约束可能不会生效
8. 没看懂的引脚语句(变量、foreach 循环等):列出行号,说明这几行没有检查
9. 端口的属性名像是拼错了:只提醒,不算错误

所有检查基于原始 XDC 文件文本,不依赖 Vivado Tcl 解析器。
"""

from __future__ import annotations

import difflib
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from vivado_mcp.analysis.xdc_parser import (
    _DICT_RE,
    _PORT_WORD,
    _clean_port,
    _logical_lines,
    _normalize_command,
    _pins_in_command,
    _read_xdc_text,
    _strip_comment,
    format_line_numbers,
)

# 收发器的收发引脚,如 pcie_7x_mgt_rtl_0_rxp[0]、gt_txn_out[1]、sfp_rx_p
_GT_LANE_RE = re.compile(r"[rt]x_?[pn](?:_?(?:in|out))?(?:\[\d+\])?$", re.IGNORECASE)
_GT_HINT_RE = re.compile(
    r"(?:^|_)(?:mgt|gt[xhpyzm]?|pcie|pci_express|q?sfp\w*|sata|xaui)(?=_|\d|$)", re.IGNORECASE
)
_DIFF_RE = re.compile(r"^(?P<base>.*?)(?P<pol>[pn])(?P<index>(?:\[\d+\])?)$", re.IGNORECASE)


def is_transceiver_port(port: str) -> bool:
    """按名字判断是不是 GT 收发引脚。两个条件都要满足,避免误伤普通的 uart_rxp 之类。"""
    return bool(_GT_LANE_RE.search(port) and _GT_HINT_RE.search(port))


def differential_partner(port: str) -> str:
    """差分对另一端的名字(``clk_p`` ↔ ``clk_n``);名字不像差分端口时返回空字符串。"""
    m = _DIFF_RE.match(port)
    if not m or not m["base"]:
        return ""
    other = {"p": "n", "n": "p", "P": "N", "N": "P"}[m["pol"]]
    return f"{m['base']}{other}{m['index']}"


@dataclass(frozen=True)
class LintIssue:
    """一条 lint 问题。"""
    severity: str       # "error" / "warning" / "info"
    rule: str           # 规则名(如 "PIN_CONFLICT")
    message: str        # 中文说明
    file: str           # XDC 文件路径
    line: int           # 行号
    port: str = ""      # 涉及端口(如适用)


@dataclass
class LintReport:
    """lint 总报告。"""
    issues: list[LintIssue] = field(default_factory=list)
    files_checked: list[str] = field(default_factory=list)
    constraint_count: int = 0  # 找到的引脚和时钟约束条数;为 0 时没有问题也不能算通过

    @property
    def errors(self) -> list[LintIssue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[LintIssue]:
        return [i for i in self.issues if i.severity == "warning"]

    def to_dict(self) -> dict:
        return {
            "files_checked": self.files_checked,
            "issue_count": len(self.issues),
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "issues": [asdict(i) for i in self.issues],
        }


# -dict 内部 IOSTANDARD 值
_DICT_IOSTD_RE = re.compile(r"\bIOSTANDARD\s+(\S+)", re.IGNORECASE)
# 传统语法的 IOSTANDARD 设置,端口可以是单个名字、{a b c} 或 [list a b c]
_TRAD_IOSTD_RE = re.compile(
    r"set_property\s+IOSTANDARD\s+(\S+)\s+\[\s*get_ports\s+(?:-(?:quiet|verbose)\s+)*"
    rf"(?:\[\s*list\s+(?P<list>(?:{_PORT_WORD}\s+)*{_PORT_WORD})\s*\]|(?P<port>{_PORT_WORD}))"
    r"\s*\]",
    re.IGNORECASE,
)
_PORT_WORD_RE = re.compile(_PORT_WORD)
# 任何"给 IOSTANDARD 赋值"的文本。比上面两种已识别写法多出来的部分无法静态展开:
# [all_inputs]、-filter、-of_objects、Tcl 变量等
_IOSTD_ASSIGN_RE = re.compile(r"\bIOSTANDARD\s+[\"{$A-Za-z]", re.IGNORECASE)
# 属性整体来自变量或命令:里面可能有 IOSTANDARD
_OPAQUE_PROPERTY_RE = re.compile(
    r"\bset_property\s+(?:-dict\s+)?[$\[][^;]*\bget_ports\b", re.IGNORECASE
)
# create_clock 检测(含 -period 则合法)
_CREATE_CLOCK_RE = re.compile(r"create_clock\b(.*)", re.IGNORECASE)


# -period 的值:带括号或引号的整段,或者一个词
_PERIOD_RE = re.compile(
    r'(?<!\S)-period(?!\S)\s*(\{[^{}]*\}|"[^"]*"|\[\s*\w*|[^\s;]+)?', re.IGNORECASE
)

# set_property 设置端口属性:一个属性,或者 -dict 里成对的属性和值
_PORT_PROPERTY_RE = re.compile(
    r"\bset_property\s+(?:-dict\s+\{(?P<dict>[^{}]*)\}"
    r"|(?P<name>[A-Za-z][\w-]*)\s+(?:\{[^{}]*\}|\"[^\"]*\"|[^\s{}\[\]]+))\s*\[\s*get_ports\b",
    re.IGNORECASE,
)
# 只和这几个常用属性比较。端口合法的属性很多,也可以自己建,名字不认识不等于写错
_COMMON_PORT_PROPERTIES = (
    "PACKAGE_PIN", "IOSTANDARD", "PULLUP", "PULLDOWN", "DIFF_TERM", "DRIVE", "SLEW",
)


def _bad_period(command: str) -> str:
    """-period 的值肯定不对时返回原因。变量和 [expr ...] 算不出来,不判断。"""
    for m in _PERIOD_RE.finditer(command):
        value = (m[1] or "").strip('{}" \t')
        if re.fullmatch(r"-[A-Za-z]\w*|\[\s*get_(?:ports|pins|nets|cells|clocks)|", value):
            return "-period 后面漏写了周期"
        try:
            if float(value) <= 0:
                return f"时钟周期必须大于 0,现在写的是 {value}"
        except ValueError:
            continue
    return ""


def _misspelled_properties(line: str) -> list[tuple[str, str]]:
    """找出像是拼错的端口属性名,返回 [(写的名字, 可能想写的名字)]。"""
    names: list[str] = []
    for m in _PORT_PROPERTY_RE.finditer(line):
        names += [m["name"]] if m["name"] else re.findall(r'"[^"]*"|\S+', m["dict"])[::2]
    found = []
    # 写对了,或者是用下划线加了前后缀的自建属性,例如 PACKAGE_PIN_2
    known = rf"(?:\w+_)?(?:{'|'.join(_COMMON_PORT_PROPERTIES)})(?:_\w+)?"
    for name in dict.fromkeys(names):
        if re.fullmatch(known, name, re.IGNORECASE):
            continue
        close = difflib.get_close_matches(name.upper(), _COMMON_PORT_PROPERTIES, 1, 0.85)
        if close:
            found.append((name, close[0]))
    return found


def _split_ports(port: str) -> list[str]:
    """把 get_ports 的多端口列表(如 "a b c")拆成单个端口名。"""
    return port.split()


def _glob_match(pattern: str, name: str) -> bool:
    """Tcl get_ports 风格的 glob 匹配:* 任意串、? 任意单字符,[ ] 按字面匹配。

    不能用 fnmatch:fnmatch 把 [*] 当字符类,而 XDC 总线写法 led[*] 里的
    方括号是端口名的字面字符,led[*] 应当匹配 led[0]、led[7]。
    """
    regex = "".join(
        ".*" if ch == "*" else "." if ch == "?" else re.escape(ch)
        for ch in pattern
    )
    return re.fullmatch(regex, name) is not None


def _comment_without_semicolon(text: str) -> list[tuple[int, str]]:
    """找出行尾 # 前没有用分号结束命令的行,返回 [(行号, 逻辑行)]。

    UG894:行尾注释要先写分号再写 #。缺分号时 # 及其后的文字都会作为参数传给命令。
    """
    found: list[tuple[int, str]] = []
    for lineno, _, raw_line in _logical_lines(text):
        command = _strip_comment(raw_line)
        if command == raw_line or not command.strip("\ufeff \t"):
            continue
        if command[-1] in " \t" and not command.rstrip().endswith(";"):
            found.append((lineno, raw_line.strip()))
    return found


def _parse_constraints_with_iostd(path: Path) -> tuple[
    list[tuple[int, str, str, str | None]],   # (line, port, pin, iostandard|None)  -dict 和传统
    list[tuple[int, str, str]],                # (line, port, iostandard) 独立 IOSTANDARD 语句
    list[tuple[int, str]],                     # (line, raw) create_clock 行
    list[int],                                 # 设置了 IOSTANDARD 但目标端口无法静态展开的行
    list[int],                                 # 没看懂的引脚语句所在行
    list[tuple[int, str, str]],                # (line, 写的名字, 可能想写的名字) 像拼错的属性
    str | None,                                # 探测到的编码,None = 降级解码(替换符)
]:
    """扫描 XDC 文件,返回结构化结果 + 编码探测结果。

    - 每个 PACKAGE_PIN 约束(含 -dict 内联的 IOSTANDARD)
    - 独立的 set_property IOSTANDARD 语句
    - create_clock 语句
    - 无法静态展开目标端口的 IOSTANDARD 语句行号
    - 没看懂的引脚语句行号(这些行没有参与检查)
    - 像是拼错的属性名。其余检查按想写的名字继续,否则会再报一次缺少电平标准
    - 编码名(None 表示走了替换符降级解码,文本可能不完整)
    """
    text, encoding = _read_xdc_text(path)
    pin_constraints: list[tuple[int, str, str, str | None]] = []
    iostd_constraints: list[tuple[int, str, str]] = []
    create_clock_lines: list[tuple[int, str]] = []
    unresolved_iostd: list[int] = []
    unchecked_pins: list[int] = []
    typos: list[tuple[int, str, str]] = []

    # 先折叠跨行命令,否则续行 create_clock / 跨行 -dict 全部不可见
    for lineno, _, raw_line in _logical_lines(text):
        command = _strip_comment(raw_line)
        line = _normalize_command(command)
        if not line.strip():
            continue
        for written, meant in _misspelled_properties(line):
            typos.append((lineno, written, meant))
            line = re.sub(rf"(?<![\w-]){re.escape(written)}(?![\w-])", meant, line)
        iostd_seen = 0
        iostd_before = len(iostd_constraints)

        # PACKAGE_PIN(-dict 和传统两种语法)
        pins, unclear = _pins_in_command(line)
        if unclear:
            unchecked_pins.append(lineno)
        for port, pin, inner in pins:
            iostd_match = _DICT_IOSTD_RE.search(inner)
            pin_constraints.append(
                (lineno, port, pin, iostd_match.group(1) if iostd_match else None)
            )

        # -dict 里的 IOSTANDARD:Vivado 属性按 port 累积,不管同一条语句里有没有
        # PACKAGE_PIN 都要入账,否则同 port 的其它行会误报 MISSING_IOSTANDARD
        for m in _DICT_RE.finditer(line):
            iostd_match = _DICT_IOSTD_RE.search(m.group(1))
            if iostd_match:
                iostd_seen += 1
                for p in _split_ports(_clean_port(m.group(2))):
                    iostd_constraints.append((lineno, p, iostd_match.group(1)))

        # 独立 IOSTANDARD(多端口列表 {a b c} 和 [list a b c] 拆成单端口)
        for m in _TRAD_IOSTD_RE.finditer(line):
            iostd_seen += 1
            words = _PORT_WORD_RE.findall(m["list"]) if m["list"] else [m["port"]]
            for word in words:
                for p in _split_ports(_clean_port(word)):
                    iostd_constraints.append((lineno, p, m.group(1)))

        # 有赋值但没识别出端口,或端口来自 Tcl 变量:目标未知
        if len(_IOSTD_ASSIGN_RE.findall(line)) > iostd_seen or any(
            "$" in port for (_, port, _) in iostd_constraints[iostd_before:]
        ) or _OPAQUE_PROPERTY_RE.search(line):
            unresolved_iostd.append(lineno)

        # create_clock
        m_clk = _CREATE_CLOCK_RE.search(line)
        if m_clk:
            create_clock_lines.append((lineno, command.strip()))

    return (
        pin_constraints, iostd_constraints, create_clock_lines,
        unresolved_iostd, unchecked_pins, typos, encoding,
    )


def lint_xdc_file(
    path: str | Path,
    known_iostd_ports: set[str] | None = None,
    known_unresolved: list[str] | None = None,
) -> list[LintIssue]:
    """对单个 XDC 文件做静态检查,返回问题列表。

    Args:
        path: XDC 文件路径。
        known_iostd_ports: 其它 XDC 文件里已配置 IOSTANDARD 的端口集合
            (可含通配符模式),供 lint_xdc_files 跨文件聚合后传入;
            单文件直接调用时留空即可。
        known_unresolved: 所有 XDC 里目标端口无法静态展开的 IOSTANDARD 语句位置
            ("文件名:行号"),同样由 lint_xdc_files 传入;留空时只看本文件。
    """
    path_obj = Path(path)
    if not path_obj.is_file():
        if not str(path).strip():
            problem = "XDC 文件路径为空"
        elif path_obj.is_dir():
            problem = f"这是目录,不是 XDC 文件: {path}"
        else:
            problem = f"XDC 文件不存在: {path}"
        return [LintIssue(
            severity="error",
            rule="FILE_NOT_FOUND",
            message=problem,
            file=str(path),
            line=0,
        )]

    issues: list[LintIssue] = []
    source_file = str(path_obj)

    pin_cs, iostd_cs, create_clock_lines, unresolved, unchecked, typos, encoding = (
        _parse_constraints_with_iostd(path_obj)
    )
    if known_unresolved is None:
        known_unresolved = [f"{path_obj.name}:{lineno}" for lineno in unresolved]

    # 规则 0: 编码降级要在用户可见报告里露出(不只进日志)——
    # 替换符可能已破坏部分约束文本,下游检查结果可能不完整,fixer 也会拒写该文件
    if encoding is None:
        issues.append(LintIssue(
            severity="warning",
            rule="ENCODING_DEGRADED",
            message=(
                "文件既不是合法 UTF-8 也不是合法 GBK,已按 UTF-8 替换符降级解码(只读):"
                "部分约束文本可能损坏导致漏检,自动修复将跳过该文件,请先转存为 UTF-8"
            ),
            file=source_file,
            line=0,
        ))

    # 规则 6: 没看懂的引脚语句。必须说出来,否则没有问题会被理解成全部检查过
    if unchecked:
        issues.append(LintIssue(
            severity="warning",
            rule="NOT_CHECKED",
            message=(
                f"第 {format_line_numbers(unchecked)} 行没有检查: "
                "引脚或端口来自变量、循环或无法静态展开的写法,请打开设计后用 report_io 核对"
            ),
            file=source_file,
            line=unchecked[0],
        ))

    # 规则 5: 行尾注释前缺分号。其余规则仍按"用户想写的约束"继续检查
    for (lineno, raw) in _comment_without_semicolon(_read_xdc_text(path_obj)[0]):
        issues.append(LintIssue(
            severity="error",
            rule="COMMENT_NO_SEMICOLON",
            message=(
                f"行尾注释前缺少分号: {raw} —— Tcl 会把 # 当成命令参数,"
                "这条约束可能不会生效;请改成 `命令; # 注释`"
            ),
            file=source_file,
            line=lineno,
        ))

    # 规则 1: PACKAGE_PIN 冲突(同一 pin 被不同 port 占用)
    pin_to_ports: dict[str, list[tuple[int, str]]] = {}
    for (lineno, port, pin, _iostd) in pin_cs:
        pin_to_ports.setdefault(pin.upper(), []).append((lineno, port))
    for pin, occurrences in pin_to_ports.items():
        if len({p for _, p in occurrences}) > 1:
            ports_str = ", ".join(f"{p}(行{ln})" for ln, p in occurrences)
            issues.append(LintIssue(
                severity="error",
                rule="PIN_CONFLICT",
                message=f"引脚 {pin} 被多个 port 占用: {ports_str}",
                file=source_file,
                line=occurrences[0][0],
            ))

    # 规则 2: 漏 IOSTANDARD(同 port 没有在 -dict 里带 IOSTANDARD,也没有独立语句)
    # 通配符写法 set_property IOSTANDARD ... [get_ports {led[*]}] 覆盖 led[0] 等,
    # 必须按 Tcl glob 语义匹配,不能字符串精确相等。
    # 多文件 lint 时并上跨文件聚合的端口集合,IOSTANDARD 与 PACKAGE_PIN
    # 分属不同 XDC 是常见组织方式,只看本文件会误报
    iostd_ports = {port for (_, port, _) in iostd_cs}
    if known_iostd_ports:
        iostd_ports |= known_iostd_ports
    iostd_patterns = [p for p in iostd_ports if "*" in p or "?" in p]
    missing = [
        (lineno, port, pin) for (lineno, port, pin, iostd) in pin_cs
        if iostd is None and port not in iostd_ports
        and not any(_glob_match(pat, port) for pat in iostd_patterns)
    ]
    if missing and known_unresolved:
        # 有语句可能已经设置了这些端口。断言漏配会让 fixer 写入默认电平,
        # 覆盖真实值(如 1.8V Bank 被改成 LVCMOS33),所以只提示"无法确认"
        ports = list(dict.fromkeys(port for (_, port, _) in missing))
        shown = ", ".join(ports[:8]) + (f" 等 {len(ports)} 个" if len(ports) > 8 else "")
        issues.append(LintIssue(
            severity="info",
            rule="IOSTANDARD_UNRESOLVED",
            message=(
                f"无法确认端口 {shown} 是否已设置 IOSTANDARD: "
                f"{', '.join(known_unresolved[:8])} 的写法无法静态展开目标端口,"
                "请打开设计后用 report_io 核对"
            ),
            file=source_file,
            line=missing[0][0],
        ))
        missing = []
    for (lineno, port, pin) in missing:
        if is_transceiver_port(port):
            issues.append(LintIssue(
                severity="info",
                rule="IOSTANDARD_NOT_NEEDED",
                message=f"端口 {port} 从名字看是高速收发器(GT)引脚,不需要设置 IOSTANDARD",
                file=source_file,
                line=lineno,
                port=port,
            ))
            continue
        issues.append(LintIssue(
            severity="warning",
            rule="MISSING_IOSTANDARD",
            message=(
                f"端口 {port} 只有 PACKAGE_PIN={pin} 没配 IOSTANDARD,"
                "将触发 NSTD-1 警告,严重时会导致 Bank 电压冲突(BIVC-1 ERROR)"
            ),
            file=source_file,
            line=lineno,
            port=port,
        ))

    # 规则 3: 同 port 多次被约束 PACKAGE_PIN(后者覆盖前者)
    port_to_pins: dict[str, list[tuple[int, str]]] = {}
    for (lineno, port, pin, _) in pin_cs:
        port_to_pins.setdefault(port, []).append((lineno, pin))
    for port, occurrences in port_to_pins.items():
        if len(occurrences) > 1 and len({p for _, p in occurrences}) > 1:
            pins_str = ", ".join(f"{p}(行{ln})" for ln, p in occurrences)
            issues.append(LintIssue(
                severity="warning",
                rule="DUPLICATE_PORT",
                message=(
                    f"端口 {port} 被多次约束不同引脚: {pins_str} —— "
                    "Vivado 会采用最后一个,前面的约束无效"
                ),
                file=source_file,
                line=occurrences[0][0],
                port=port,
            ))

    # 规则 7: 属性名像是拼错。不能肯定,所以只提醒
    for (lineno, written, meant) in typos:
        issues.append(LintIssue(
            severity="warning",
            rule="PROPERTY_TYPO",
            message=(
                f"属性名 {written} 像是 {meant} 写错了,Vivado 不会按 {meant} 处理。"
                "如果是你自己建的属性,可以忽略"
            ),
            file=source_file,
            line=lineno,
        ))

    # 规则 4: create_clock 缺 -period,或者值不对
    for (lineno, raw) in create_clock_lines:
        if reason := _bad_period(raw):
            issues.append(LintIssue(
                severity="error",
                rule="CLOCK_BAD_PERIOD",
                message=f"{reason}: {raw}",
                file=source_file,
                line=lineno,
            ))
        if "-period" not in raw.lower():
            issues.append(LintIssue(
                severity="error",
                rule="CLOCK_NO_PERIOD",
                message=f"create_clock 缺少 -period 参数: {raw}",
                file=source_file,
                line=lineno,
            ))

    return issues


def lint_xdc_files(paths: list[str | Path]) -> LintReport:
    """批量 lint 多个 XDC 文件,并做跨文件检查(全局 pin 冲突、全局 IOSTANDARD)。"""
    report = LintReport()
    all_pin_map: dict[str, list[tuple[str, int, str]]] = {}  # pin -> [(file, line, port)]

    # 第一遍:跨文件聚合(与 PIN_CONFLICT 聚合同模式)。
    # IOSTANDARD 端口集合必须先聚合成全局再跑规则 2:
    # "公共 XDC 放通配 IOSTANDARD + 引脚 XDC 放 PACKAGE_PIN" 是真实组织方式,
    # 逐文件检查会误报 MISSING_IOSTANDARD,fixer 进而写入覆盖真实值的约束
    global_iostd_ports: set[str] = set()
    global_unresolved: list[str] = []
    for p in paths:
        path_obj = Path(p)
        if path_obj.is_file():
            pin_cs, iostd_cs, clocks, unresolved, *_ = _parse_constraints_with_iostd(path_obj)
            report.constraint_count += len(pin_cs) + len(clocks)
            global_iostd_ports.update(port for (_, port, _) in iostd_cs)
            global_unresolved.extend(f"{path_obj.name}:{lineno}" for lineno in unresolved)
            # 收集 pin 供跨文件冲突检查
            for (lineno, port, pin, _iostd) in pin_cs:
                all_pin_map.setdefault(pin.upper(), []).append(
                    (str(path_obj), lineno, port)
                )

    # 第二遍:逐文件 lint,规则 2 带上全局 IOSTANDARD 信息
    for p in paths:
        path_obj = Path(p)
        report.files_checked.append(str(path_obj))
        report.issues.extend(
            lint_xdc_file(
                p,
                known_iostd_ports=global_iostd_ports,
                known_unresolved=global_unresolved,
            )
        )

    # 跨文件的 PIN_CONFLICT(同一 pin 在不同文件里指向不同 port)
    for pin, occurrences in all_pin_map.items():
        files_with_pin = {f for f, _, _ in occurrences}
        ports_for_pin = {p for _, _, p in occurrences}
        if len(files_with_pin) > 1 and len(ports_for_pin) > 1:
            # 只在"跨文件冲突"时报告,避免单文件已经报过的重复
            # 但要判断是否和单文件内冲突重复 —— 按文件数 > 1 判断即可
            loc_str = ", ".join(
                f"{Path(f).name}:{ln}:{p}" for f, ln, p in occurrences
            )
            report.issues.append(LintIssue(
                severity="error",
                rule="PIN_CONFLICT_CROSS_FILE",
                message=f"引脚 {pin} 在多个 XDC 文件里被不同 port 占用: {loc_str}",
                file=occurrences[0][0],
                line=occurrences[0][1],
            ))

    return report


def format_lint_report(report: LintReport) -> str:
    """格式化 lint 报告为中文文本。"""
    lines: list[str] = []

    if not report.issues and not report.constraint_count:
        # 整份板卡 XDC 都还是注释、属性名拼错时都会走到这里
        lines.append("=== XDC 静态检查: 没有可检查的约束 ===")
        lines.append(
            f"检查了 {len(report.files_checked)} 个文件,没有找到引脚或时钟约束,不能算通过。"
        )
        lines.append(
            "如果这些文件里应该有,请检查需要的行是不是还在注释里(行首有 #),"
            "以及 PACKAGE_PIN 等属性名有没有写错。"
        )
        return "\n".join(lines)

    if not report.issues:
        lines.append("=== XDC 静态检查: PASS ===")
        lines.append(f"检查了 {len(report.files_checked)} 个文件,无问题。")
        return "\n".join(lines)

    n_err = len(report.errors)
    n_warn = len(report.warnings)
    header = "=== XDC 静态检查: "
    if n_err > 0:
        header += f"FAIL ({n_err} errors, {n_warn} warnings) ==="
    elif n_warn > 0:
        header += f"WARN ({n_warn} warnings) ==="
    else:
        header += f"无错误,有 {len(report.issues)} 条提示 ==="
    lines.append(header)
    lines.append(f"扫描文件: {len(report.files_checked)}")
    lines.append("")

    # 按严重级分组展示
    for sev, label in [("error", "ERROR"), ("warning", "WARNING"), ("info", "INFO")]:
        subset = [i for i in report.issues if i.severity == sev]
        if not subset:
            continue
        lines.append(f"--- {label} ({len(subset)} 条) ---")
        for issue in subset:
            file_name = Path(issue.file).name
            lines.append(f"  [{issue.rule}] {file_name}:{issue.line}")
            lines.append(f"    {issue.message}")
        lines.append("")

    return "\n".join(lines).rstrip()
