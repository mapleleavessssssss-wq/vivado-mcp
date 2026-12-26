"""XDC 约束解析器。

两种来源：
1. ``parse_xdc_constraints(raw)`` — 旧接口，解析 Tcl 脚本预处理后的
   ``VMCP_XDC_PIN:<file>|<line>|<pin>|<port>`` 格式（保留向后兼容）。
2. ``parse_xdc_file(path)`` — **新接口**，直接读取原始 XDC 文件，支持两种语法：

   - 传统：``set_property PACKAGE_PIN W5 [get_ports clk]``
   - -dict：``set_property -dict { PACKAGE_PIN W5 IOSTANDARD LVCMOS33 } [get_ports clk]``

   - 跨行花括号、``-dict [list ...]``、``get_ports -quiet``、带引号的引脚、
     端口的 ``LOC``。看不懂的行由 ``scan_xdc_file`` 报告行号，不会悄悄略过。

   **B3 修复**：原 Tcl 正则只支持传统语法，导致 90% 的现代项目（用 -dict 语法）
   `verify_io_placement` 返回"未找到 PACKAGE_PIN 约束"。改走纯 Python 后两种都支持。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class XdcConstraint:
    """单条 PACKAGE_PIN 约束的结构化信息。

    Attributes:
        source_file: 约束来源 XDC 文件路径。
        line_number: 在 XDC 文件中的行号。
        pin: 封装引脚名称，如 "AA4"。
        port: 端口名称，如 "pcie_7x_mgt_rtl_0_rxp[0]"。
    """

    source_file: str
    line_number: int
    pin: str
    port: str


# 旧：VMCP_XDC_PIN 结构化格式
_XDC_PIN_RE = re.compile(
    r"^VMCP_XDC_PIN:"
    r"([^|]+)"
    r"\|"
    r"(\d+)"
    r"\|"
    r"([^|]+)"
    r"\|"
    r"(.+)$"
)

# get_ports 后可能是 {花括号}、"双引号" 或裸字,裸字里的总线位可以带转义:
# [get_ports clk]、[get_ports {led[0]}]、[get_ports led[0]]、[get_ports led\[0\]]
# 裸字必须把 [0] 当成名字的一部分,否则端口名会在第一个 ] 处被截断成 led[0
# 匹配后由 _clean_port 剥掉外层符号和转义
_PORT_WORD = (
    r"(?:\{[^}]+\}"
    r'|"[^"]+"'
    r"|(?:\\.|\$\{[^}]*\}|\[[^\s\[\]]*\]|[^\s\[\]\\{}\"])+)"
)
_GET_PORTS_TOKEN = "(" + _PORT_WORD + ")"

# 新：传统语法 set_property PACKAGE_PIN <pin> [get_ports <port>]
_TRADITIONAL_RE = re.compile(
    r"set_property\s+PACKAGE_PIN\s+(\S+)\s+\[\s*get_ports\s+"
    + _GET_PORTS_TOKEN
    + r"\s*\]",
    re.IGNORECASE,
)

# 新：-dict 语法 set_property -dict { ... PACKAGE_PIN <pin> ... } [get_ports <port>]
_DICT_RE = re.compile(
    r"set_property\s+-dict\s+\{\s*([^}]+?)\s*\}\s+\[\s*get_ports\s+"
    + _GET_PORTS_TOKEN
    + r"\s*\]",
    re.IGNORECASE | re.DOTALL,
)

# 从 -dict 内部提取 PACKAGE_PIN 值
_DICT_PIN_KEY_RE = re.compile(r"\bPACKAGE_PIN\s+(\S+)", re.IGNORECASE)


def _read_xdc_text(path: str | Path) -> tuple[str, str | None]:
    """读 XDC 文件并探测编码,返回 (文本, 编码名)。

    依次尝试 UTF-8 严格解码、GBK 严格解码(中文 Windows 记事本默认 ANSI=GBK
    存盘很常见)。两者都失败时降级为 UTF-8 + errors="replace" **仅供只读解析**,
    此时编码名返回 None —— 调用方不得用该结果写回文件(会把替换符落盘损坏内容)。
    """
    data = Path(path).read_bytes()
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        # 非法 UTF-8 → 继续尝试 GBK,这是预期路径不算降级
        pass
    try:
        return data.decode("gbk"), "gbk"
    except UnicodeDecodeError as e:
        logger.warning(
            "[DEGRADED] %s 既不是合法 UTF-8 也不是合法 GBK,按 UTF-8 替换符降级解码(只读): %s",
            path, e,
        )
        return data.decode("utf-8", errors="replace"), None


def _split_physical_lines(text: str) -> list[tuple[str, str]]:
    """按 Tcl 的换行规则拆行,返回 [(行内容, 原始行尾)],行尾可能是空串。

    不能用 str.splitlines():它还会在换页符、NEL、U+2028 等字符处拆行,而 Tcl 不会。
    拆开后行号对不上,写回时注释的后半段还会变成生效的命令。
    """
    lines = re.findall(r"([^\r\n]*)(\r\n|\r|\n|\Z)", text)
    # 正则在文本末尾还会多匹配一个空行
    return [(body, eol) for body, eol in lines if body or eol]


def _ends_with_continuation(line: str) -> bool:
    """判断物理行是否以 Tcl 续行反斜杠结尾(奇数个尾随反斜杠 = 续行)。

    偶数个尾随反斜杠是转义的字面反斜杠,不构成续行;反斜杠后若有空白
    也不是续行(Tcl 里 backslash-space 是转义空格),故不做 rstrip。
    """
    return (len(line) - len(line.rstrip("\\"))) % 2 == 1


# 只有这两条命令的花括号会跨行折叠。if / foreach 的花括号里是别的命令,仍然逐行看
_FOLDED_COMMAND_RE = re.compile(r"\ufeff?\s*(?:set_property|create_clock)\b")


def _has_open_brace(line: str) -> bool:
    """命令在这里还没有结束:花括号还没有配对。"""
    depth = 0
    escaped = False
    for ch in _strip_comment(line):
        if escaped:
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
    return depth > 0


def _logical_lines(text: str) -> list[tuple[int, int, str]]:
    """把跨行的命令折叠成一行,返回 [(首行号, 末行号, 逻辑行)] 列表。

    两种跨行写法都合法:行尾反斜杠(等价于一个空格),以及花括号没有配对时直接换行:

        set_property -dict {
            PACKAGE_PIN W5
        } [get_ports clk]

    逐物理行的正则扫描看不见后面的内容,这里先折叠。行号供 lint 报告与 fixer 定位。
    """
    physical = [body for body, _ in _split_physical_lines(text)]
    logical: list[tuple[int, int, str]] = []

    def _join_continuations(index: int) -> tuple[int, str]:
        line = physical[index]
        while _ends_with_continuation(line) and index + 1 < len(physical):
            index += 1
            line = line[:-1].rstrip() + " " + physical[index].lstrip()
        return index, line

    i = 0
    while i < len(physical):
        start = i
        i, line = _join_continuations(i)
        if _FOLDED_COMMAND_RE.match(line) and _has_open_brace(line):
            end, joined = i, line
            while _has_open_brace(joined) and end + 1 < len(physical):
                # 又遇到一条命令,说明是漏写了右括号,不能把后面的约束都吞进来
                if _FOLDED_COMMAND_RE.match(physical[end + 1]):
                    break
                end, more = _join_continuations(end + 1)
                joined = joined.rstrip() + " " + more.lstrip()
            if not _has_open_brace(joined):
                i, line = end, joined
        logical.append((start + 1, i + 1, line))
        i += 1
    return logical


# -- 把等价写法统一成上面两条正则认识的样子 ------------------------------------ #

_SWITCHES_RE = re.compile(r"\b(set_property|get_ports)((?:\s+-(?:quiet|verbose))+)(?=\s)", re.I)
_DICT_LIST_RE = re.compile(r"-dict\s+\[\s*list\s+([^\[\]{}]*)\]", re.IGNORECASE)
_DICT_QUOTED_RE = re.compile(r'-dict\s+"([^"{}]*)"', re.IGNORECASE)
_WRAPPED_VALUE_RE = re.compile(
    r"\b(PACKAGE_PIN|LOC|IOSTANDARD)\s+"
    r"(?:\"\s*([^\"\s{}]+)\s*\"|\{\s*([^\"\s{}]+)\s*\})",
    re.IGNORECASE,
)
# 端口的 LOC 写成封装引脚(W5、AA12)时和 PACKAGE_PIN 是一回事
_PORT_LOC_RE = re.compile(
    r"(set_property\s+(?:-dict\s+\{[^{}]*?)?)\bLOC"
    r"(\s+[A-Z]{1,2}\d{1,2}\b[^{}\[\]]*\}?\s*\[\s*get_ports\b)",
    re.IGNORECASE,
)


def _normalize_command(line: str) -> str:
    line = _SWITCHES_RE.sub(r"\1", line)
    line = _DICT_LIST_RE.sub(r"-dict {\1}", line)
    line = _DICT_QUOTED_RE.sub(r"-dict {\1}", line)
    line = _WRAPPED_VALUE_RE.sub(lambda m: f"{m[1]} {m[2] or m[3]}", line)
    return _PORT_LOC_RE.sub(r"\1PACKAGE_PIN\2", line)


# 会改动端口引脚的命令。属性名本身来自变量或命令时,也可能是在设置引脚
_PIN_ASSIGN_RE = re.compile(
    r"\b(?:re)?set_property\b[^;]*?\bPACKAGE_PIN\b"
    r"|\bset_property\s+(?:-dict\s+)?[$\[][^;]*\bget_ports\b"
    r"|\bset_property\s+(?:-dict\s+\{[^{}]*?)?\bLOC\s[^;]*\bget_ports\b"
    r"|\bplace_ports\b",
    re.IGNORECASE,
)


def _pins_in_command(line: str) -> tuple[list[tuple[str, str, str]], bool]:
    """从一行(已去注释、已统一写法)取出 [(端口, 引脚, -dict 内容)]。

    第二个返回值为 True 时,这一行还有设置引脚的语句没看懂(变量、-filter 等)。
    """
    pins: list[tuple[str, str, str]] = []
    for m in _DICT_RE.finditer(line):
        pin = _DICT_PIN_KEY_RE.search(m.group(1))
        if pin:
            pins.append((_clean_port(m.group(2)), pin.group(1), m.group(1)))
    for m in _TRADITIONAL_RE.finditer(line):
        pins.append((_clean_port(m.group(2)), m.group(1), ""))
    known = [item for item in pins if "$" not in item[0] and "$" not in item[1]]
    unclear = (
        len(known) < len(pins)
        or len(_PIN_ASSIGN_RE.findall(line)) > len(pins)
        # 折叠之后花括号仍没有配对:漏写了右括号,不知道里面写了什么
        or bool(_FOLDED_COMMAND_RE.match(line) and _has_open_brace(line))
    )
    return known, unclear


def _clean_port(port_raw: str) -> str:
    """清理端口名：去除外围的花括号、双引号、空白和方括号转义。

    XDC 写法示例:
      [get_ports clk]              → port_raw = "clk"
      [get_ports {led[0]}]         → port_raw = "{led[0]}" → "led[0]"
      [get_ports { led[0] }]       → port_raw = "{ led[0] }" → "led[0]"
      [get_ports "led[0]"]         → port_raw = '"led[0]"' → "led[0]"
      [get_ports led\\[0\\]]       → port_raw = "led\\[0\\]" → "led[0]"
    """
    port = port_raw.strip()
    if len(port) > 1 and (port[0], port[-1]) in {("{", "}"), ('"', '"')}:
        port = port[1:-1].strip()
    return re.sub(r"\\([\[\]])", r"\1", port)


def scan_xdc_file(path: str | Path) -> tuple[list[XdcConstraint], list[int]]:
    """读取 XDC 文件,返回 (PACKAGE_PIN 约束, 没看懂的引脚语句所在行号)。

    第二项不为空时,这些行里的引脚没有参与检查,调用方必须告诉用户。

    Raises:
        FileNotFoundError: 文件不存在。
        OSError: 文件读取失败。
    """
    path_obj = Path(path)
    text = _read_xdc_text(path_obj)[0]
    constraints: list[XdcConstraint] = []
    unchecked: list[int] = []
    for lineno, _, raw_line in _logical_lines(text):
        pins, unclear = _pins_in_command(_normalize_command(_strip_comment(raw_line)))
        constraints.extend(
            XdcConstraint(source_file=str(path_obj), line_number=lineno, pin=pin, port=port)
            for port, pin, _ in pins
        )
        if unclear:
            unchecked.append(lineno)
    return constraints, unchecked


def parse_xdc_file(path: str | Path) -> list[XdcConstraint]:
    """只取 PACKAGE_PIN 约束,忽略 ``#`` 注释。异常同 ``scan_xdc_file``。"""
    return scan_xdc_file(path)[0]


def format_line_numbers(lines: list[int], limit: int = 20) -> str:
    """行号列表转成 ``3、5、7`` 这样的文字,太多时只列前面的。"""
    shown = "、".join(str(n) for n in lines[:limit])
    return shown + (f" 等 {len(lines)} 行" if len(lines) > limit else "")


def _strip_comment(line: str) -> str:
    """去掉 XDC 行尾注释（# 开始），保留引号/花括号内的 #。

    为简化处理，当 # 出现在最外层时截断。XDC 语法中很少在字符串里用 #，
    实在遇到可以让用户改为转义。
    """
    in_single = False
    in_double = False
    brace_depth = 0
    escaped = False
    for i, ch in enumerate(line):
        if escaped:
            # 上一个字符是反斜杠,本字符被转义,不参与引号/花括号/# 判定
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "'" and not in_double:
            in_single = not in_single
        elif ch == "{" and not in_single and not in_double:
            brace_depth += 1
        elif ch == "}" and not in_single and not in_double:
            brace_depth -= 1
        elif ch == "#" and not in_single and not in_double and brace_depth == 0:
            return line[:i]
    return line


def parse_xdc_constraints(raw: str) -> list[XdcConstraint]:
    """解析 VMCP_XDC_PIN 格式的约束输出（旧接口，向后兼容）。

    逐行扫描，匹配 VMCP_XDC_PIN: 前缀的行，提取约束信息。
    忽略 VMCP_XDC_PIN_DONE 标记和其他非匹配行。

    **建议新代码使用 `parse_xdc_file(path)` 直接读文件**，因为 VMCP_XDC_PIN
    Tcl 脚本不支持 -dict 语法。

    Args:
        raw: 包含 VMCP_XDC_PIN 行的原始文本。

    Returns:
        解析后的 XdcConstraint 列表。
    """
    if not raw or not raw.strip():
        return []

    constraints: list[XdcConstraint] = []

    for line in raw.splitlines():
        line = line.strip()

        # 跳过结束标记和空行
        if not line or line == "VMCP_XDC_PIN_DONE":
            continue

        match = _XDC_PIN_RE.match(line)
        if match:
            constraints.append(
                XdcConstraint(
                    source_file=match.group(1).strip(),
                    line_number=int(match.group(2)),
                    pin=match.group(3).strip(),
                    port=match.group(4).strip(),
                )
            )

    return constraints
