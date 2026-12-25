"""静态检查 testbench 源码:它有没有真的在验证结果。只读文件,不运行仿真,不依赖 Vivado。

回答四个问题:
1. 有没有自动检查($error / $fatal / assert / UVM / 比较后打印)。
2. 有没有 $finish / $stop。
3. 有没有超时保护(只提醒)。
4. 有没有让仿真时间停住的循环。

原则是宁可漏报也不误报:能从源码确定的才下结论,看不到定义的 task、宏、include 文件
都写成"请确认"或"没有判断"。有自动检查也不等于检查得够,所以从不说"测试通过"。

Verilog / SystemVerilog 按语句结构分析。VHDL 只查自动检查和结束语句,不查循环。
"""

from __future__ import annotations

import locale
import os
import re
from bisect import bisect_left
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from vivado_mcp.analysis.sim_log_parser import is_normal_end
from vivado_mcp.analysis.verilog_quick_check import _STRING_OR_COMMENT_RE

MAX_FILE_BYTES = 1_000_000
MAX_TOTAL_BYTES = 6_000_000
MAX_FILES = 300
_MAX_DEPTH = 150  # begin/if 嵌套层数的上限,防止递归过深
_MAX_FAILED = 50  # 一个文件里认不出结构的地方太多时不再继续
_MAX_SHOWN = 5

_VHDL_EXT = (".vhd", ".vhdl")
_HDL_EXT = (".v", ".vh", ".sv", ".svh", *_VHDL_EXT)


# --------------------------------------------------------------------------- #
#  结果
# --------------------------------------------------------------------------- #

class Hit(NamedTuple):
    """源码里的一个位置。"""

    path: str
    line: int
    what: str


@dataclass
class TestbenchReport:
    """检查结果。各列表都按文件和行号排列。"""

    __test__ = False  # 名字以 Test 开头,不是 pytest 的测试类

    files: list[str] = field(default_factory=list)
    top: str = ""
    top_found: bool = True
    unused: int = 0                                     # 仿真顶层没有用到的文件数
    checks: list[Hit] = field(default_factory=list)     # 出错时日志里会有 Error / Fatal
    prints: list[Hit] = field(default_factory=list)     # 比较了结果,但只是打印或计数
    side_checks: list[Hit] = field(default_factory=list)  # 只管超时、随机化、打开文件等
    maybe_checks: list[str] = field(default_factory=list)  # 可能有检查,但确定不了
    writes_file: list[Hit] = field(default_factory=list)
    finishes: list[Hit] = field(default_factory=list)
    maybe_finishes: list[str] = field(default_factory=list)
    clocks: list[Hit] = field(default_factory=list)     # 一直翻转的时钟
    has_timeout: bool = False
    stuck: list[Hit] = field(default_factory=list)      # 能确定会停住的循环
    maybe_stuck: list[Hit] = field(default_factory=list)
    unknown_loops: list[Hit] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)  # 没有检查的内容
    incomplete: bool = False                            # 有文件没看到,"没有"只能说"没有看到"
    verilog: bool = False
    vhdl: bool = False


# --------------------------------------------------------------------------- #
#  读文件、去注释、拆成记号
# --------------------------------------------------------------------------- #

def _decode(raw: bytes) -> str:
    """源文件可能是 UTF-8、系统编码或 GBK。都不对时用替换字符,只影响注释和字符串。"""
    system = locale.getpreferredencoding(False)
    # 英文 Windows 的 cp1252 几乎什么字节都能解出来,放在 GBK 前面会把中文变成乱码
    order = (system, "gbk") if "中".encode(system, "ignore") else ("gbk", system)
    for encoding in ("utf-8-sig", *order):
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


class _Tok(NamedTuple):
    kind: str  # id / num / str / sys / mac / op
    text: str
    line: int


class _Skipped(NamedTuple):
    """没有生效的 `ifdef 分支。"""

    first: int
    last: int
    macro: str
    words: frozenset[str]


class _Macro(NamedTuple):
    has_args: bool
    tokens: list[_Tok]
    path: str


_TOKEN = re.compile(
    r"""
      (?P<define>`define\s+(?P<name>\w+)(?P<args>\([^)\n]*\))?(?P<body>(?:[^\n\\]|\\\n|\\.)*))
    | (?P<include>`include\s*["<](?P<file>[^">\n]*)[">])
    | (?P<cond>`(?:(?:ifdef|ifndef|elsif)\s+\w+|(?:else|endif)\b))
    | (?P<other>`(?:timescale|default_nettype|line|pragma|undef|resetall|celldefine
        |endcelldefine|begin_keywords|end_keywords|unconnected_drive
        |nounconnected_drive)\b[^\n]*)
    | (?P<str>"(?:\\(?:.|\n)|[^"\\\n])*")
    | (?P<attr>\(\*(?!\s*\))[^;]{0,300}?\*\))
    | (?P<num>(?:\d[\d_]*\s*)?'[sS]?[bodhBODH]\s*[\da-fA-FxXzZ?_]+
        | '[01xXzZ](?!\w)
        | \d[\d_]*(?:\.\d[\d_]*)?(?:[eE][+-]?\d+)?(?:[munpf]?s\b|step\b)?)
    | (?P<sys>\$[A-Za-z_]\w*(?:\$\w+)*)
    | (?P<mac>`\w+)
    | (?P<id>[A-Za-z_][\w$]*|\\[^\s\\]\S*)
    | (?P<op>===|!==|==\?|!=\?|<<<=|>>>=|<<=|>>=|<<<|>>>|<->|->>|\|->|\|=>|\#\#|&&&
        |==|!=|<=|>=|&&|\|\||\+\+|--|->|=>|::|[-+*/%&|^]=|<<|>>|[^\s\w`"\\])
    """,
    re.VERBOSE,
)
_DEFINE_NAME = re.compile(r"`define\s+(\w+)")


def _unix_lines(text: str) -> str:
    """统一换行。\\r\\r\\n 是文件被错误转换过的结果,只算一行,否则行号会翻倍。"""
    return re.sub(r"\r+\n|\r", "\n", text)


def _strip_comments(text: str) -> str:
    """去掉注释,保留字符串和换行,行号不变。"""

    def blank(m: re.Match) -> str:
        s = m.group()
        if s.startswith('"'):
            return s
        # 多行宏里 "// 说明 \" 结尾的反斜杠仍然表示下一行属于这个宏
        return " " + "\n" * s.count("\n") + ("\\" if s.startswith("//") and s[-1] == "\\" else "")

    text = _unix_lines(text)
    return _STRING_OR_COMMENT_RE.sub(blank, text)


def _tokenize(text: str, line: int = 1) -> list[_Tok]:
    """把一小段文本(宏的内容)拆成记号。"""
    out, last = [], 0
    for m in _TOKEN.finditer(text):
        line += text.count("\n", last, m.start())
        last = m.start()
        if m.lastgroup in ("id", "num", "str", "sys", "mac", "op"):
            out.append(_Tok(m.lastgroup, m.group(), line))
    return out


class _Source:
    """一个 Verilog / SystemVerilog 文件拆开后的内容。"""

    def __init__(self, path: str, text: str, defined: set[str]):
        self.path = path
        self.tokens: list[_Tok] = []
        self.skipped: list[_Skipped] = []
        self.includes: list[tuple[int, str]] = []
        self.macros: dict[str, _Macro] = {}
        self._scan(text, defined)
        words = [t.text for t in self.tokens]
        self.words = set(words)
        named = [w for w in words if w not in ("automatic", "static")]
        pairs = [(a, b) for a, b in zip(named, named[1:])
                 if a in _UNIT_WORDS and re.match(r"[A-Za-z_\\]", b)]
        self.units = {name for _, name in pairs} - _KEYWORDS
        self.program = any(word == "program" for word, _ in pairs)

    def _scan(self, text: str, defined: set[str]) -> None:
        stack: list[list] = []  # [这一支生效, 已经有一支生效, 外层生效, 宏名]
        dropped: set[str] = set()
        first = last = 0
        line, position = 1, 0

        def flush() -> None:
            if dropped:
                self.skipped.append(_Skipped(first, last, stack[-1][3], frozenset(dropped)))
                dropped.clear()

        for m in _TOKEN.finditer(text):
            line += text.count("\n", position, m.start())
            position = m.start()
            kind, active = m.lastgroup, not stack or stack[-1][0]
            if m["cond"]:
                kind = "cond"
                word, *rest = m["cond"][1:].split()
                macro = rest[0] if rest else ""
                if word in ("ifdef", "ifndef"):
                    flush()
                    if word == "ifdef":
                        take = macro in defined
                    else:
                        # `ifndef X 后面紧跟 `define X:防止重复包含,内容是生效的
                        following = _DEFINE_NAME.match(text[m.end():m.end() + 200].lstrip())
                        guard = following is not None and following[1] == macro
                        take = guard or macro not in defined
                    stack.append([active and take, take, active, macro])
                elif stack:
                    flush()
                    frame = stack[-1]
                    if word == "endif":
                        stack.pop()
                    else:
                        take = not frame[1] and (word == "else" or macro in defined)
                        frame[0], frame[1] = frame[2] and take, frame[1] or take
                        frame[3] = macro or frame[3]
                continue
            if not active:
                first = first if dropped else line
                last = line
                dropped.add(m.group() if not m["define"] else "")
                continue
            if m["define"]:
                body = _tokenize(m["body"], line)
                self.macros[m["name"]] = _Macro(bool(m["args"]), body, self.path)
            elif m["include"]:
                self.includes.append((line, m["file"]))
                self.tokens.append(_Tok("mac", "`include", line))
            elif kind in ("id", "num", "str", "sys", "mac", "op"):
                self.tokens.append(_Tok(kind, m.group(), line))


# --------------------------------------------------------------------------- #
#  语句解析
# --------------------------------------------------------------------------- #

_UNIT_WORDS = {"module", "macromodule", "interface", "program", "package", "class", "checker"}
_ALWAYS = {"always", "always_comb", "always_ff", "always_latch"}
_ASSERTS = {"assert", "assume", "cover", "expect", "restrict"}
_CASES = {"case", "casex", "casez", "randcase"}
_JOINS = {"join", "join_any", "join_none"}
# 一条普通语句里不会出现这些词,遇到说明结构没有认对
_STRUCTURE = {
    "begin", "end", "fork", "if", "else", "endcase", "forever", "while", "repeat", "initial",
    "module", "endmodule", "task", "endtask", "function", "endfunction", "endclass",
    "endpackage", "endinterface", "endprogram", "generate", "endgenerate",
} | _ALWAYS | _CASES | _JOINS
_KEYWORDS = _STRUCTURE | {
    "for", "foreach", "do", "wait", "disable", "return", "break", "continue", "virtual",
    "automatic", "static", "extern", "default", "posedge", "negedge", "edge", "or", "iff",
    "inside", "with", "null", "this", "super", "void", "new", "assign", "force", "release",
}
# Verilog-2001 里不是关键字,老代码会拿来当信号名,如 reg [7:0] expect
_SOFT = _ASSERTS | {"do", "break", "return", "continue", "unique", "unique0", "priority"}
_CLOSE = {"(": ")", "[": "]", "{": "}"}
_ASSIGN = {"=", "<=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=",
           "<<=", ">>=", "<<<=", ">>>="}


class _ParseError(Exception):
    pass


@dataclass
class _Node:
    """一条语句。kind 见 _Parser.statement。"""

    kind: str
    line: int
    tokens: list[_Tok] = field(default_factory=list)  # 条件、延时或整条普通语句
    kids: list[_Node] = field(default_factory=list)
    extra: str = ""
    last: int = 0

    def walk(self) -> Iterator[_Node]:
        stack = [self]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(reversed(node.kids))


@dataclass
class _Root:
    """一个 initial / always / final / task / function,或者模块层的断言。"""

    kind: str
    line: int
    body: _Node
    name: str = ""


class _Parser:
    def __init__(self, source: _Source, macros: dict[str, _Macro]):
        self.t = source.tokens
        self.macros = macros
        self.n = len(self.t)
        self.roots: list[_Root] = []
        self.failed: list[int] = []
        self._top_level()

    # ---- 模块层:只找过程块,其余跳过 ---- #

    def _top_level(self) -> None:
        i = 0
        while i < self.n and len(self.failed) < _MAX_FAILED:
            word = self.t[i].text if self.t[i].kind in ("id", "op") else ""
            start = i
            try:
                if word in _ALWAYS or word in ("initial", "final"):
                    body, i = self.statement(i + 1)
                    self.roots.append(_Root(word, self.t[start].line, body))
                elif word in ("task", "function"):
                    i = self._subroutine(i)
                elif word in _ASSERTS and self._is_assertion(i):
                    body, i = self.statement(i)
                    self.roots.append(_Root("assertion", self.t[start].line, body))
                elif word == "covergroup":
                    i = self._until(i, {"endgroup"})
                elif word in ("property", "sequence") and self._need(i + 1).kind == "id":
                    i = self._until(i, {f"end{word}"})
                elif word in ("extern", "import", "export", "pure", "typedef", "modport"):
                    i = self._semicolon(i)
                elif word in _CLOSE:
                    i = self._skip(i)
                else:
                    i += 1
            except (_ParseError, RecursionError):
                self.failed.append(self.t[start].line)
                i = start + 1

    def _subroutine(self, i: int) -> int:
        kind, line = self.t[i].text, self.t[i].line
        stop, name, j = f"end{kind}", "", i + 1
        while self._text(j) not in ("(", ";"):
            if self._text(j) == "[":
                j = self._skip(j)
                continue
            if self._need(j).kind == "id":
                name = self.t[j].text
            j += 1
        j = self._semicolon(j)
        kids = []
        while self._text(j) != stop:
            node, j = self.statement(j)
            kids.append(node)
        self.roots.append(_Root(kind, line, _Node("begin", line, kids=kids), name))
        return j + 1

    # ---- 小工具 ---- #

    def _need(self, i: int) -> _Tok:
        if i >= self.n:
            raise _ParseError
        return self.t[i]

    def _text(self, i: int) -> str:
        """第 i 个记号的文本。字符串返回 '"',不会和关键字混淆。"""
        tok = self._need(i)
        return '"' if tok.kind == "str" else tok.text

    def _peek(self, i: int) -> str:
        return self._text(i) if i < self.n else ""

    def _until(self, i: int, words: set[str]) -> int:
        while self._text(i) not in words:
            i += 1
        return i + 1

    def _skip(self, i: int) -> int:
        """跳过一对括号,返回右括号之后的位置。"""
        stack = [_CLOSE[self._text(i)]]
        i += 1
        while stack:
            word = self._text(i)
            if word in _CLOSE:
                stack.append(_CLOSE[word])
            elif word in (")", "]", "}"):
                if word != stack.pop():
                    raise _ParseError
            elif word in ("endmodule", "endtask", "endfunction", "endclass"):
                raise _ParseError
            i += 1
        return i

    def _is_assertion(self, i: int) -> bool:
        return self._peek(i + 1) in ("(", "property", "sequence", "final", "#")

    def _semicolon(self, i: int) -> int:
        """跳到这一项结尾的分号之后。"""
        while (word := self._text(i)) != ";":
            i = self._skip(i) if word in _CLOSE else i + 1
        return i + 1

    def _group(self, i: int) -> tuple[list[_Tok], int]:
        if self._text(i) != "(":
            raise _ParseError
        j = self._skip(i)
        return self.t[i + 1:j - 1], j

    def _label(self, i: int) -> int:
        """begin / end / fork / join 后面的 ": 名字"。"""
        return i + 2 if self._peek(i) == ":" and i + 1 < self.n else i

    def _name(self, i: int) -> int:
        """层次名 a.b[0].c 或宏,返回之后的位置。"""
        if self._need(i).kind == "mac":
            macro = self.macros.get(self.t[i].text[1:])
            i += 1
            if self._peek(i) == "(" and (macro is None or macro.has_args):
                i = self._skip(i)
            return i
        i += 1
        while self._peek(i) in (".", "::", "["):
            i = self._skip(i) if self._text(i) == "[" else i + 2
        return i

    def _delay(self, i: int) -> int:
        """# ## @ 后面的值。"""
        i += 1
        if self._text(i) == "(":
            return self._skip(i)
        if self._text(i) == "*" or self._need(i).kind == "num":
            return i + 1
        if self._need(i).kind in ("id", "mac"):
            return self._name(i)
        raise _ParseError

    # ---- 语句 ---- #

    def statement(self, i: int, depth: int = 0) -> tuple[_Node, int]:
        node, j = self._statement(i, depth)
        node.last = self.t[min(j, self.n) - 1].line
        return node, j

    def _statement(self, i: int, depth: int) -> tuple[_Node, int]:
        if depth > _MAX_DEPTH:
            raise _ParseError
        tok = self._need(i)
        word, line, deeper = self._text(i), tok.line, depth + 1

        if word == ";":
            return _Node("null", line), i + 1
        if tok.kind == "mac":
            return self._macro_statement(i)
        if word in ("#", "##", "@"):
            j = self._delay(i)
            body, k = self.statement(j, deeper)
            return _Node("delay", line, self.t[i + 1:j], [body], word), k
        if tok.kind != "id" or (word in _SOFT and self._peek(i + 1) in _ASSIGN | {"[", "."}):
            return self._simple(i)
        if word in ("unique", "unique0", "priority"):
            return self.statement(i + 1, deeper)
        if word not in _KEYWORDS and self._peek(i + 1) == ":":
            return self.statement(i + 2, deeper)

        if word in ("begin", "fork"):
            stop = {"end"} if word == "begin" else _JOINS
            j, kids = self._label(i + 1), []
            while self._text(j) not in stop:
                kid, j = self.statement(j, deeper)
                kids.append(kid)
            return _Node(word, line, kids=kids, extra=self._text(j)), self._label(j + 1)
        if word == "if":
            cond, j = self._group(i + 1)
            kid, j = self.statement(j, deeper)
            kids = [kid]
            if self._peek(j) == "else":
                kid, j = self.statement(j + 1, deeper)
                kids.append(kid)
            return _Node("if", line, cond, kids), j
        if word in _CASES:
            return self._case(i, deeper)
        if word == "forever":
            body, j = self.statement(i + 1, deeper)
            return _Node("forever", line, kids=[body]), j
        if word in ("while", "repeat", "for", "foreach"):
            cond, j = self._group(i + 1)
            body, j = self.statement(j, deeper)
            return _Node(word, line, cond, [body]), j
        if word == "do":
            body, j = self.statement(i + 1, deeper)
            if self._text(j) != "while":
                raise _ParseError
            cond, j = self._group(j + 1)
            return _Node("while", line, cond, [body], "do"), self._semicolon(j)
        if word == "wait":
            if self._text(i + 1) == "fork":
                return _Node("delay", line, extra="wait"), self._semicolon(i + 1)
            cond, j = self._group(i + 1)
            body, j = self.statement(j, deeper)
            return _Node("delay", line, cond, [body], "wait"), j
        if (word in _ASSERTS and self._is_assertion(i)) or word == "wait_order":
            return self._assertion(i, deeper)
        if word == "randsequence":
            return _Node("opaque", line), self._until(i, {"endsequence"})
        if word in ("disable", "break", "return", "continue"):
            j = i + 1 if word == "disable" and self._peek(i + 1) == "fork" else i
            return _Node("exit" if word != "continue" else "null", line), self._semicolon(j)
        if word in _STRUCTURE:
            raise _ParseError
        return self._simple(i)

    def _case(self, i: int, depth: int) -> tuple[_Node, int]:
        word, line = self._text(i), self.t[i].line
        cond, j = ([], i + 1) if word == "randcase" else self._group(i + 1)
        if self._peek(j) in ("inside", "matches"):
            j += 1
        kids = []
        while self._text(j) != "endcase":
            if self._text(j) == "default":
                j += 2 if self._peek(j + 1) == ":" else 1
            else:
                while (label := self._text(j)) != ":":
                    if label in _STRUCTURE or label == ";":
                        raise _ParseError
                    j = self._skip(j) if label in _CLOSE else j + 1
                j += 1
            kid, j = self.statement(j, depth)
            kids.append(kid)
        return _Node("case", line, cond, kids), j + 1

    def _assertion(self, i: int, depth: int) -> tuple[_Node, int]:
        """extra 是关键字;kids[0] 是成立时的动作,kids[1](如果有)是不成立时的动作。"""
        word, line, j = self._text(i), self.t[i].line, i + 1
        while self._text(j) != "(":
            if self._text(j) not in ("property", "sequence", "final", "#") and (
                    self._need(j).kind != "num"):
                raise _ParseError
            j += 1
        cond, j = self._group(j)
        passed = _Node("null", line)
        if self._text(j) != "else":
            passed, j = self.statement(j, depth)
        kids = [passed]
        if self._peek(j) == "else":
            kid, j = self.statement(j + 1, depth)
            kids.append(kid)
        return _Node("assert", line, cond, kids, word), j

    def _macro_statement(self, i: int) -> tuple[_Node, int]:
        line, name = self.t[i].line, self.t[i].text
        if name == "`include":
            return _Node("macro", line, extra=name), i + 1
        j = self._name(i)
        following = self._peek(j)
        if following == ";":
            return _Node("macro", line, self.t[i:j], extra=name), j + 1
        if following in _ASSIGN or following in (".", "[", "::", "++", "--"):
            return self._simple(i)
        return _Node("macro", line, self.t[i:j], extra=name), j

    def _simple(self, i: int) -> tuple[_Node, int]:
        j = i
        while (word := self._text(j)) != ";":
            if word in _STRUCTURE or word in (")", "]", "}"):
                raise _ParseError
            j = self._skip(j) if word in _CLOSE else j + 1
        return _Node("simple", self.t[i].line, self.t[i:j]), j + 1


# --------------------------------------------------------------------------- #
#  语句的含义
# --------------------------------------------------------------------------- #

_ERRORS = {"$error", "$fatal"}
_UVM_ERRORS = {"`uvm_error", "`uvm_fatal", "`uvm_error_context", "`uvm_fatal_context"}
_UVM_CALLS = {"uvm_report_error", "uvm_report_fatal"}
_UVM_PRINTS = {"`uvm_info", "`uvm_warning", "`uvm_info_context", "`uvm_warning_context"}
_ENDS = {"$finish", "$stop", "$exit"}
_PRINT = re.compile(r"\$(?:display|write|strobe|info|warning)[bho]?$")
_FILE_PRINT = re.compile(r"\$(?:f(?:display|write|strobe|monitor)[bho]?|writemem[bh])$")
_COMPARE = {"==", "!=", "===", "!==", "==?", "!=?", "<", ">", "<=", ">="}
# 条件里有这些,检查的是环境(随机化、打开文件、取接口),不是设计的结果
_SETUP = {"randomize", "$cast", "$fopen", "$value$plusargs", "$test$plusargs", "$ferror",
          "$fscanf", "$sscanf", "$fgets", "$fread", "uvm_config_db", "uvm_resource_db", "null"}
_FAIL_WORD = re.compile(
    r"fail|mismatch|not\s+match|wrong|incorrect|失败|不一致|不匹配|不相等|不符|不对|不正确", re.I)
_ERROR_WORD = re.compile(r"\berr(?:or)?s?\b|错误|出错", re.I)
_PASSED = re.compile(r"\bpass(?:ed)?\b|通过", re.I)
_PASS_WORD = re.compile(r"success|\bcorrect|\bok\b|\bmatch|正确|一致", re.I)
_TIMEOUT_WORD = re.compile(r"time_?out|timed\s+out|watch_?dog|超时|看门狗", re.I)
_VALUE_PRINT = re.compile(r"\w+\s*[=:]\s*(?:0x)?%")  # "error = %d" 是打印信号的值
# interrupt 里也有 err,所以要求 err 在开头、下划线后面或者大写开头
_ERROR_COUNTER = re.compile(r"(?i:(?:^|_)n?err|fail|mismatch|wrong|errors?$)|Err")
_COUNTER = re.compile(r"cnt|count|cycle|time|tick", re.I)
_CLOCK = re.compile(r"clk|clock", re.I)
_CHECK_MACRO = re.compile(r"check|assert|expect|error|fatal|fail", re.I)
# 邮箱、信号量、sequencer 等自带的方法,会等待
_BLOCKING_METHOD = re.compile(
    r"^(?:get|put|peek|await|get_next_item|try_next_item|start|start_item|finish_item"
    r"|get_response|transport|b_transport|wait\w*)$")

_TIME, _NONE, _UNKNOWN = "time", "none", "unknown"


def _ids(tokens: Iterable[_Tok]) -> set[str]:
    return {t.text for t in tokens if t.kind == "id" and t.text not in _KEYWORDS}


def _assign_at(tokens: list[_Tok]) -> int:
    """赋值号的位置,没有赋值时为 -1。括号里的 <= 是比较。"""
    depth = 0
    for k, tok in enumerate(tokens):
        if tok.kind != "op":
            continue
        if tok.text in _CLOSE:
            depth += 1
        elif tok.text in (")", "]", "}"):
            depth -= 1
        elif depth == 0 and tok.text in _ASSIGN:
            return k
    return -1


def _statement_call(tokens: list[_Tok]) -> tuple[str, bool]:
    """整条语句就是一次调用时返回 (名字, 是不是对象的方法),否则名字为空。"""
    if len(tokens) > 3 and tokens[0].text == "void" and tokens[1].text == "'":
        tokens = tokens[3:-1]
    if not tokens or tokens[0].kind == "sys":
        return (tokens[0].text, False) if tokens else ("", False)
    name, dotted, k, expect_name = "", False, 0, True
    while k < len(tokens):
        tok = tokens[k]
        if expect_name:
            if tok.kind != "id":
                return "", False
            name, expect_name = tok.text, False
        elif tok.text in (".", "::"):
            dotted, expect_name = dotted or tok.text == ".", True
        elif tok.text == "[" or (tok.text == "#" and k + 1 < len(tokens)):
            k = _after_group(tokens, k if tok.text == "[" else k + 1)
            continue
        elif tok.text == "(":
            k = _after_group(tokens, k)
            if k < len(tokens) and tokens[k].text == ".":
                continue
            done = k == len(tokens) or tokens[k].text == "with"
            return (name, dotted) if done else ("", False)
        else:
            return "", False
        k += 1
    return ("", False) if expect_name else (name, dotted)


def _after_group(tokens: list[_Tok], k: int) -> int:
    depth = 0
    while k < len(tokens):
        if tokens[k].kind == "op":
            depth += (tokens[k].text in _CLOSE) - (tokens[k].text in (")", "]", "}"))
        k += 1
        if depth == 0:
            break
    return k


def _expression_calls(tokens: list[_Tok]) -> set[str]:
    return {a.text for a, b in zip(tokens, tokens[1:])
            if a.kind == "id" and a.text not in _KEYWORDS and b.text == "(" and b.kind == "op"}


def _call_arguments(tokens: list[_Tok]) -> set[str]:
    """所有调用的参数里出现的名字。参数可能是 output,会被改掉。"""
    out: set[str] = set()
    for k in range(len(tokens) - 1):
        if tokens[k].kind in ("id", "sys", "mac") and tokens[k + 1].text == "(":
            out |= _ids(tokens[k + 1:_after_group(tokens, k + 1)])
    return out


def _is_zero(tokens: list[_Tok]) -> bool:
    """#0 不会让仿真时间前进。"""
    return len(tokens) == 1 and re.fullmatch(r"0+(?:\.0+)?[munpf]?s?", tokens[0].text) is not None


def _blocking(node: _Node) -> str:
    """普通语句 a = #5 b 会等待,a <= #5 b 不会。返回 "#"、"@" 或空。"""
    k = _assign_at(node.tokens)
    if k < 0 or node.tokens[k].text == "<=" or k + 1 >= len(node.tokens):
        return ""
    following = node.tokens[k + 1].text
    if following in ("#", "##") and _is_zero(node.tokens[k + 2:k + 3]):
        return ""
    return "#" if following in ("#", "##") else "@" if following in ("@", "repeat") else ""


@dataclass
class _Effect:
    """一段语句会不会让时间前进,以及改了哪些变量。"""

    timing: str = _NONE
    exits: bool = False       # break / return / disable / $finish
    ends: bool = False        # 其中的 $finish 一类,从 task 里调用也有效
    calls: bool = False       # 调用了 task 或宏,结论要留余地
    unknown_change: bool = False  # 调用了看不到源码的函数,可能改了变量
    changed: set[str] = field(default_factory=set)
    called: set[str] = field(default_factory=set)  # 能找到源码的 task / function

    def merge(self, other: _Effect) -> None:
        self.wait(other.timing)
        self.exits |= other.exits
        self.ends |= other.ends
        self.calls |= other.calls
        self.unknown_change |= other.unknown_change
        self.changed |= other.changed
        self.called |= other.called

    def wait(self, timing: str) -> None:
        if timing == _TIME or (timing == _UNKNOWN and self.timing == _NONE):
            self.timing = timing


class _Design:
    """全部文件合在一起:task 和宏可能定义在另一个文件里。"""

    def __init__(self, sources: list[_Source]):
        self.macros: dict[str, _Macro] = {}
        for source in sources:
            self.macros.update(source.macros)
        self.parsed = [(source, _Parser(source, self.macros)) for source in sources]
        self.subroutines: dict[str, list[_Node]] = {}
        for _, parser in self.parsed:
            for root in parser.roots:
                if root.kind in ("task", "function"):
                    self.subroutines.setdefault(root.name, []).append(root.body)
        self._own: dict[str, _Effect] = {}
        self._ending: dict[tuple[str, bool], str] = {}

    # ---- 时间会不会前进 ---- #

    def effect(self, body: _Node) -> _Effect:
        """包括它调用的全部 task 和 function。"""
        result = self._own_effect(body)
        queue, seen = list(result.called), set(result.called)
        while queue:
            name = queue.pop()
            if name not in self._own:
                own = _Effect()
                for each in self.subroutines[name]:
                    own.merge(self._own_effect(each))
                own.exits = own.ends  # task 里的 return 只退出 task 自己
                self._own[name] = own
            result.merge(self._own[name])
            queue += self._own[name].called - seen
            seen |= self._own[name].called
        return result

    def _own_effect(self, body: _Node) -> _Effect:
        result = _Effect()
        stack = [(body, False)]
        while stack:
            node, detached = stack.pop()
            if node.kind == "delay" and not (node.extra == "#" and _is_zero(node.tokens)):
                # fork ... join_none 不等里面的语句,里面有延时也不算
                result.wait(_UNKNOWN if detached else _TIME)
            elif node.kind == "assert" and (
                    node.extra in ("expect", "wait_order") or "@" in {t.text for t in node.tokens}):
                result.wait(_TIME)
            elif node.kind == "opaque":
                result.wait(_UNKNOWN)
            elif node.kind == "exit":
                result.exits = True
            elif node.kind == "macro":
                result.merge(self._macro_effect(node))
            elif node.kind == "simple":
                result.merge(self._simple_effect(node))
            if node.kind in ("if", "case", "while", "for", "repeat", "assert"):
                self._expression_effect(node.tokens, result)
                if node.kind == "for":
                    result.changed |= _ids(node.tokens)
            inside = detached or (node.kind == "fork" and node.extra == "join_none")
            stack.extend((kid, inside) for kid in node.kids)
        return result

    def _expression_effect(self, tokens: list[_Tok], result: _Effect) -> None:
        """表达式里只能调用函数。函数不花时间,但可能改变量。"""
        result.changed |= _call_arguments(tokens)
        for k, tok in enumerate(tokens):
            if tok.text in ("++", "--"):
                result.changed |= _ids(tokens[max(k - 1, 0):k + 2])
        for name in _expression_calls(tokens):
            if name in self.subroutines:
                result.called.add(name)
            else:
                result.unknown_change = True

    def _simple_effect(self, node: _Node) -> _Effect:
        result, tokens = _Effect(), node.tokens
        if _blocking(node):
            result.timing = _TIME
        k = _assign_at(tokens)
        if k >= 0:
            result.changed |= _ids(tokens[:k])
        name, dotted = ("", False) if k >= 0 else _statement_call(tokens)
        if name.startswith("$"):
            result.exits = result.ends = name in _ENDS or name == "$fatal"
            printed = _PRINT.match(name) or _FILE_PRINT.match(name)
            self._expression_effect(tokens[1:], result)
            result.changed |= set() if printed else _ids(tokens)
            return result
        self._expression_effect(
            [t for t in tokens if t.text != name] if name else tokens, result)
        if not name:
            return result
        result.calls = True
        result.changed |= _ids(tokens)
        if dotted and _BLOCKING_METHOD.match(name):
            result.timing = _TIME
        elif name in self.subroutines:
            result.called.add(name)
        elif name in ("randomize", "srandom", "push_back", "push_front", "delete", "sort",
                      "shuffle", "reverse", "sample", "item_done"):
            pass
        else:
            result.timing, result.unknown_change = _UNKNOWN, True
        return result

    def _macro_effect(self, node: _Node) -> _Effect:
        name = node.extra
        if name in _UVM_ERRORS | _UVM_PRINTS:
            fatal = name.startswith("`uvm_fatal")
            return _Effect(exits=fatal, ends=fatal)
        if name.startswith("`uvm_"):
            return _Effect(_TIME)
        macro = self.macros.get(name[1:])
        if macro is None:
            return _Effect(_UNKNOWN, calls=True, unknown_change=True)
        words = {t.text for t in macro.tokens if t.kind != "str"}
        if words & {"#", "##", "@", "wait"}:
            return _Effect(_TIME, calls=True)
        opaque = _expression_calls(macro.tokens) or any(t.kind == "mac" for t in macro.tokens)
        ends = bool(words & (_ENDS | {"$fatal"}))
        return _Effect(_UNKNOWN if opaque or _ids(macro.tokens) else _NONE,
                       exits=ends or bool(words & {"break", "return", "disable"}), ends=ends,
                       calls=True, unknown_change=True)

    # ---- 循环 ---- #

    def loops(self, source: _Source, parser: _Parser, report: TestbenchReport) -> None:
        for root in parser.roots:
            if root.kind == "always":
                self._judge(source, "always", root.line, root.body, None, report)
            for node in root.body.walk():
                if node.kind == "forever":
                    self._judge(source, "forever", node.line, node.kids[0], None, report)
                elif node.kind == "while":
                    self._judge(source, node.extra or "while", node.line, node.kids[0],
                                node.tokens, report)

    def _judge(self, source: _Source, word: str, line: int, body: _Node,
               cond: list[_Tok] | None, report: TestbenchReport) -> None:
        name = "do ... while" if word == "do" else word
        endless = cond is None or _constant(cond) is True
        effect = self.effect(body)
        if effect.timing == _TIME or effect.exits:
            return
        # 里面还有循环时由里面那个说明,不重复报
        if any(n.kind == "forever" or (n.kind == "while" and _constant(n.tokens) is True)
               for n in body.walk()):
            return
        if not endless:
            if _constant(cond) is False or any(t.kind in ("mac", "sys") for t in cond):
                return
            if _expression_calls(cond) or {t.text for t in cond} & {"++", "--", "="}:
                return
            if not _ids(cond) or _ids(cond) & effect.changed:
                return
        # 没有生效的 `ifdef 分支里可能有延时
        hidden = any(s.first <= body.last and s.last >= line for s in source.skipped)
        if effect.timing == _UNKNOWN or hidden or (not endless and effect.unknown_change):
            report.unknown_loops.append(Hit(source.path, line, name))
            return
        if endless:
            why = f"{name} 里没有会等待的 #、@ 或 wait"
        else:
            text = re.sub(r"(?<=[!~(\[.]) | (?=[)\].\[])", "", " ".join(t.text for t in cond))
            text = text if len(text) <= 60 else text[:57] + "..."
            why = f"{name} ({text}) 里没有会等待的 #、@ 或 wait,也没有改变条件里的信号"
        if any(n.kind == "simple" and _nonblocking_delay(n) for n in body.walk()):
            why += "(<= 后面的延时不会让循环等待)"
        (report.maybe_stuck if effect.calls else report.stuck).append(
            Hit(source.path, line, why))

    # ---- 自动检查 ---- #

    def checks(self, source: _Source, parser: _Parser, report: TestbenchReport) -> None:
        setup_ids: set[str] = set()  # fd = $fopen(...) 里的 fd
        for root in parser.roots:
            for node in root.body.walk():
                k = _assign_at(node.tokens) if node.kind == "simple" else -1
                if k >= 0 and {t.text for t in node.tokens[k:]} & _SETUP - {"null"}:
                    setup_ids |= _ids(node.tokens[:k])
        for root in parser.roots:
            callable_ = root.kind in ("task", "function")
            self._visit(root.body, [], callable_, setup_ids, source.path, report)

    def _visit(self, node: _Node, conds: list[list[_Tok]], callable_: bool,
               setup_ids: set[str], path: str, report: TestbenchReport) -> None:
        stack = [(node, conds)]
        while stack:
            node, conds = stack.pop()
            if node.kind == "assert":
                self._assertion(node, setup_ids, path, report)
                if node.extra != "wait_order":
                    stack.extend((kid, conds) for kid in node.kids[:1])
                    continue
            elif node.kind in ("simple", "macro"):
                self._action(node, conds, callable_, setup_ids, path, report)
            inner = [*conds, node.tokens] if node.kind in ("if", "case") else conds
            stack.extend((kid, inner) for kid in node.kids)

    def _assertion(self, node: _Node, setup_ids: set[str], path: str,
                   report: TestbenchReport) -> None:
        if node.extra in ("cover", "restrict", "wait_order"):
            return
        hit = Hit(path, node.line, node.extra)
        if _is_setup(node.tokens, setup_ids):
            report.side_checks.append(hit)
            return
        # 写了 else 时,不成立只执行 else 里的语句,不会自动报错
        inside = [n for n in node.kids[1].walk() if n.kind in ("simple", "macro")] \
            if len(node.kids) > 1 else []
        only_prints = inside and all(
            (n.kind == "macro" and n.extra in _UVM_PRINTS)
            or (n.kind == "simple" and (_assign_at(n.tokens) >= 0
                or _PRINT.match(n.tokens[0].text) or n.tokens[-1].text in ("++", "--")))
            for n in inside)
        (report.prints if only_prints else report.checks).append(hit)

    def _action(self, node: _Node, conds: list[list[_Tok]], callable_: bool,
                setup_ids: set[str], path: str, report: TestbenchReport) -> None:
        tokens = node.tokens
        name = node.extra if node.kind == "macro" else _statement_call(tokens)[0]
        cond = conds[-1] if conds else []
        message = " ".join(t.text for t in tokens if t.kind == "str")
        if name in _ERRORS | _UVM_ERRORS | _UVM_CALLS:
            words = message + " " + " ".join(t.text for c in conds for t in c)
            setup = cond and _is_setup(cond, setup_ids)
            conditional = conds or callable_
            side = setup or not conditional or _TIMEOUT_WORD.search(words)
            (report.side_checks if side else report.checks).append(Hit(path, node.line, name))
            return
        if node.kind == "macro":
            self._macro_check(name, Hit(path, node.line, name), report)
            return
        compared = any(t.text in _COMPARE for c in conds for t in c)
        hit = Hit(path, node.line, name)
        if _PRINT.match(name):
            text = _VALUE_PRINT.sub("", message)
            result = _FAIL_WORD.search(text) or _PASSED.search(text)
            weaker = _ERROR_WORD.search(text) or _PASS_WORD.search(text)
            if _TIMEOUT_WORD.search(message) or (cond and _is_setup(cond, setup_ids)):
                return
            chosen = any(t.text == "?" for t in tokens)
            if (conds and (result or (compared and weaker))) or (chosen and result):
                report.prints.append(hit)
        elif name in ("$stop", "$finish") and cond and {t.text for t in cond} & {"!=", "!=="}:
            if not _is_setup(cond, setup_ids):
                report.prints.append(Hit(path, node.line, f"比较后 {name}"))
        elif conds and not name.startswith("$"):
            k = _assign_at(tokens)
            grows = tokens[-1].text == "++" or tokens[0].text == "++" or (
                k > 0 and (tokens[k].text == "+=" or _ids(tokens[:k]) & _ids(tokens[k:])))
            target = tokens[:k] if k > 0 else tokens
            if grows and any(_ERROR_COUNTER.search(n) for n in _ids(target)):
                report.prints.append(Hit(path, node.line, "错误计数"))

    def _macro_check(self, name: str, hit: Hit, report: TestbenchReport) -> None:
        macro = self.macros.get(name[1:])
        if macro is None:
            if _CHECK_MACRO.search(name):
                report.maybe_checks.append(f"宏 {name} 的定义没有找到")
            return
        words = {t.text for t in macro.tokens}
        if words & (_ERRORS | _UVM_ERRORS | _UVM_CALLS | {"assert"}) and not words & _SETUP:
            report.checks.append(hit)
        elif "if" in words and any(_PRINT.match(w) for w in words) and any(
                t.kind == "str" and (_FAIL_WORD.search(t.text) or _ERROR_WORD.search(t.text))
                for t in macro.tokens):
            report.prints.append(hit)

    # ---- 结束和超时 ---- #

    def ending(self, source: _Source, parser: _Parser, report: TestbenchReport) -> None:
        path = source.path
        for tok in source.tokens:
            if tok.kind == "sys" and tok.text in _ENDS:
                report.finishes.append(Hit(path, tok.line, tok.text))
            elif tok.kind == "id" and tok.text == "run_test":
                report.finishes.append(Hit(path, tok.line, "run_test(UVM 结束时调用 $finish)"))
            elif tok.kind == "id" and tok.text == "program" and source.program:
                report.finishes.append(Hit(path, tok.line, "program(运行完自动结束)"))
            elif tok.kind == "mac" and tok.text[1:] in self.macros:
                body = self.macros[tok.text[1:]].tokens
                if any(t.text in _ENDS for t in body):
                    report.finishes.append(Hit(path, tok.line, tok.text))
            if tok.kind in ("id", "str", "mac") and _TIMEOUT_WORD.search(tok.text):
                report.has_timeout = True
            elif tok.text == "run_test" and tok.kind == "id":
                report.has_timeout = True  # UVM 自带超时(默认 9200 秒)
        for root in parser.roots:
            if root.kind == "initial" and self._reaches_end(root.body) == "end":
                report.has_timeout = True
                report.finishes += [
                    Hit(path, n.line, "$fatal") for n in root.body.walk()
                    if n.kind == "simple" and n.tokens[0].text == "$fatal"]
            if root.kind == "always" and self._toggles(root.body):
                report.clocks.append(Hit(path, root.line, "always"))
            for node in root.body.walk():
                if node.kind == "forever" and root.kind == "initial" and (
                        "disable" not in source.words and self._toggles(node.kids[0])):
                    report.clocks.append(Hit(path, node.line, "forever"))
                elif node.kind == "fork" and any(
                        self._reaches_end(kid) == "end" for kid in node.kids):
                    report.has_timeout = True
                elif node.kind == "if" and {t.text for t in node.tokens} & {">", ">=", "=="}:
                    counter = any(_COUNTER.search(t.text) for t in node.tokens)
                    if counter and any(n.kind == "simple" and n.tokens[0].text in
                                       _ENDS | _ERRORS for n in node.walk()):
                        report.has_timeout = True

    @staticmethod
    def _toggles(body: _Node) -> bool:
        """只靠 # 延时一直循环,没有 @ 或 wait,也没有退出。"""
        kinds = {n.extra for n in body.walk()
                 if n.kind == "delay" and not _is_zero(n.tokens)}
        kinds |= {_blocking(n) for n in body.walk() if n.kind == "simple"} - {""}
        return kinds == {"#"} and not any(
            n.kind in ("exit", "macro") or (n.kind == "simple" and n.tokens[0].text in _ENDS)
            for n in body.walk())

    def _reaches_end(self, node: _Node, repeated: bool = False) -> str:
        """只靠固定的时间就能走到 $finish 返回 end;要等信号返回 wait;否则返回空。"""
        def inner(kid: _Node, again: bool = repeated) -> str:
            return self._reaches_end(kid, again)

        if node.kind == "simple":
            if _blocking(node) == "@" and not repeated:
                return "wait"
            name = "" if _assign_at(node.tokens) >= 0 else _statement_call(node.tokens)[0]
            if name in _ENDS or name == "$fatal":
                return "end"
            if not name or name.startswith("$"):
                return ""
            if name not in self.subroutines:
                return "wait"
            if (name, repeated) not in self._ending:
                self._ending[name, repeated] = "wait"  # 递归调用自己时按会等待算
                found = {inner(b) for b in self.subroutines[name]}
                self._ending[name, repeated] = (
                    "wait" if "wait" in found else "end" if "end" in found else "")
            return self._ending[name, repeated]
        if node.kind in ("macro", "opaque", "exit"):
            known = node.kind == "macro" and node.extra in _UVM_PRINTS
            return "" if known else "wait"
        if node.kind in ("forever", "while"):
            return "wait"
        if node.kind == "begin":
            for kid in node.kids:
                if state := inner(kid):
                    return state
            return ""
        if node.kind == "delay":
            names = [t.text for t in node.tokens if t.kind == "id"]
            clocked = {"posedge", "negedge"} & set(names) and _CLOCK.search(names[-1])
            if node.extra in ("@", "wait") and not (
                    node.extra == "@" and (repeated or clocked)):
                return "wait"
            return inner(node.kids[0]) if node.kids else ""
        if node.kind in ("repeat", "for", "foreach"):
            return inner(node.kids[0], True)
        states = [inner(kid) for kid in node.kids]
        if node.kind == "fork":
            if "end" in states:
                return "end"
            if node.extra == "join_none" or (node.extra == "join_any" and "" in states):
                return ""
        return "wait" if "wait" in states else ""


def _constant(tokens: list[_Tok]) -> bool | None:
    """条件是常数时返回真假,否则返回 None。"""
    if len(tokens) != 1 or tokens[0].kind != "num":
        return None
    digits = re.sub(r"^.*'[sS]?[bodhBODH]?", "", tokens[0].text)
    if re.search(r"[xXzZ?]", digits):
        return None
    return re.search(r"[1-9a-fA-F]", digits) is not None


def _nonblocking_delay(node: _Node) -> bool:
    k = _assign_at(node.tokens)
    return 0 <= k < len(node.tokens) - 1 and node.tokens[k].text == "<=" and (
        node.tokens[k + 1].text in ("#", "##", "@"))


def _is_setup(cond: list[_Tok], setup_ids: set[str]) -> bool:
    names = _ids(cond)
    return bool({t.text for t in cond} & _SETUP) or bool(names) and names <= setup_ids


# --------------------------------------------------------------------------- #
#  VHDL
# --------------------------------------------------------------------------- #

_VHDL_SPLIT = re.compile(r"""--[^\n]*|/\*.*?(?:\*/|\Z)|'"'|"(?:[^"\n]|"")*\"""", re.DOTALL)
_VHDL_REPORT = re.compile(r"\b(assert|report)\b([^;]*);", re.I)
_VHDL_SEVERITY = re.compile(r"\bseverity\s+(\w+)", re.I)
_VHDL_FINISH = re.compile(
    r"\b(?:(?:std\.)?env\.)?(finish|stop)\s*(?:\([^)]*\))?\s*;|\b(test_runner_cleanup)\b", re.I)
_VHDL_LIBRARY = re.compile(r"\b(?:vunit_lib|osvvm|uvvm_util)\b", re.I)
_VHDL_LIBRARY_CHECK = re.compile(
    r"\b(check|check_equal|check_value|check_stable|check_match|check_relation"
    r"|affirmif\w*|alertif\w*)\s*\(", re.I)
_VHDL_UNIT = re.compile(r"\b(?:entity|package)\s+(\w+)\s+is\b", re.I)
_VHDL_DONE = re.compile(r"end|finish|done|complete|success|pass|stop|结束|完成|通过", re.I)


class _VhdlSource:
    """VHDL 文件。text 里的注释和字符串已换成等长的空白,raw 是原文。"""

    def __init__(self, path: str, text: str):
        self.path = path
        self.raw = _unix_lines(text)
        self.text = _VHDL_SPLIT.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), self.raw)
        self.words = {w.lower() for w in re.findall(r"\w+", self.text)}
        self.units = set(_VHDL_UNIT.findall(self.text))
        self.lower = self.text.lower()
        self.newlines = [m.start() for m in re.finditer("\n", self.text)]
        self.includes: list[tuple[int, str]] = []

    def check(self, report: TestbenchReport) -> None:
        def hit(position: int, what: str) -> Hit:
            return Hit(self.path, bisect_left(self.newlines, position) + 1, what)

        for m in _VHDL_REPORT.finditer(self.text):
            word, rest = m[1].lower(), m[2]
            found = _VHDL_SEVERITY.search(rest)
            severity = found[1].lower() if found else ("error" if word == "assert" else "note")
            if severity in ("note", "warning"):
                continue
            condition = re.split(r"\b(?:report|severity)\b", rest, flags=re.I)[0].strip(" \n\t()")
            what = f"{word} ... severity {severity}"
            if word == "assert" and condition.lower() != "false":
                report.checks.append(hit(m.start(), what))
                continue
            # assert false 和单独的 report:在 if 里是检查,否则是结束仿真或超时
            message = self.raw[m.start():m.end()]
            inside_if = self._inside_if(m.start())
            if _TIMEOUT_WORD.search(message):
                report.side_checks.append(hit(m.start(), what))
            elif inside_if and not (severity == "failure" and is_normal_end(
                    " ".join(re.findall(r'"([^"]*)"', message)))):
                report.checks.append(hit(m.start(), what))
            if severity == "failure":
                target = report.finishes
                if not inside_if or _VHDL_DONE.search(message):
                    target.append(hit(m.start(), what))
        for m in _VHDL_FINISH.finditer(self.text):
            if m[2] or "env" in self.words:
                report.finishes.append(hit(m.start(), (m[1] or m[2]).lower()))
        if _VHDL_LIBRARY.search(self.text):
            for m in _VHDL_LIBRARY_CHECK.finditer(self.text):
                report.checks.append(hit(m.start(), m[1]))
        if _TIMEOUT_WORD.search(self.raw):
            report.has_timeout = True

    def _inside_if(self, position: int) -> bool:
        nearest = max(position - 5000, 0)  # 只往回看一段,文件很大时不会变慢
        start = max(self.lower.rfind(w, nearest, position) for w in ("process", "procedure"))
        before = self.text[max(start, nearest):position]
        ends = len(re.findall(r"\bend\s+if\b", before, re.I))
        return len(re.findall(r"\bif\b", before, re.I)) - 2 * ends > 0


# --------------------------------------------------------------------------- #
#  入口
# --------------------------------------------------------------------------- #

class _Loader:
    """读文件,控制总量,记下读不了的。"""

    def __init__(self, include_dirs: Iterable[str], defines: Iterable[str]):
        self.texts: dict[str, tuple[str, str]] = {}  # 规范路径 -> (显示路径, 去掉注释的文本)
        self.problems: list[str] = []
        self.missing: set[str] = set()
        self.total = 0
        self.include_dirs = list(include_dirs)
        self.defined = {d.split("=")[0].strip() for d in defines} | {"XILINX_SIMULATOR"}

    def add(self, path: str) -> str:
        """返回规范路径;读不了时返回空。"""
        key = os.path.normcase(os.path.realpath(path))
        if key in self.texts:
            return key
        name = Path(path).name
        if len(self.texts) >= MAX_FILES:
            self._problem(f"文件超过 {MAX_FILES} 个,其余的没有检查")
            return ""
        try:
            size = os.path.getsize(path)
            if size > MAX_FILE_BYTES or self.total + size > MAX_TOTAL_BYTES:
                self._problem(f"{name} 太大({size / 1e6:.1f} MB),没有检查")
                return ""
            text = _decode(Path(path).read_bytes())
        except OSError:
            self._problem(f"{name} 读不了,没有检查")
            return ""
        if re.search(r"`(?:pragma\s+)?protect(?:ed)?\s+(?:begin_protected|data_block)", text):
            self._problem(f"{name} 是加密的,没有检查")
            return ""
        self.total += size
        if not path.lower().endswith(_VHDL_EXT):
            text = _strip_comments(text)
            self.defined |= set(_DEFINE_NAME.findall(text))
        self.texts[key] = (path, text)
        return key

    def _problem(self, text: str) -> None:
        if text not in self.problems:
            self.problems.append(text)

    def add_with_includes(self, paths: list[str]) -> dict[str, set[str]]:
        """读入全部文件和它们 include 的文件,返回每个文件 include 了哪些。"""
        queue = [key for path in paths if (key := self.add(path))]
        listed = [os.path.dirname(os.path.abspath(p)) for p in paths]
        links: dict[str, set[str]] = {}
        while queue:
            key = queue.pop(0)
            if key in links:
                continue
            links[key] = set()
            path, text = self.texts[key]
            if path.lower().endswith(_VHDL_EXT):
                continue
            here = os.path.dirname(os.path.abspath(path))
            for name in re.findall(r'`include\s*["<]([^">\n]+)[">]', text):
                folders = dict.fromkeys([here, *self.include_dirs, *listed])
                found = next((p for d in folders if os.path.isfile(p := os.path.join(d, name))), "")
                if not found:
                    if os.path.basename(name) != "uvm_macros.svh":
                        self.missing.add(name)
                elif target := self.add(found):
                    links[key].add(target)
                    queue.append(target)
        return links


def _reachable(sources: dict[str, _Source | _VhdlSource], links: dict[str, set[str]],
               top: str) -> set[str]:
    """从仿真顶层出发用到的文件。一个仿真集里常有好几个 testbench,只该看当前这个。"""
    owners: dict[str, set[str]] = {}
    for key, source in sources.items():
        for unit in source.units:
            owners.setdefault(unit.lower(), set()).add(key)
    start = owners.get(top.lower(), set())
    # 没有模块的头文件、bind 语句不会被别的文件按名字用到
    queue = [*start, *(k for k, s in sources.items() if not s.units or "bind" in s.words)]
    used: set[str] = set()
    while queue:
        key = queue.pop()
        if key in used:
            continue
        used.add(key)
        queue.extend(links.get(key, ()))
        for word in sources[key].words:
            queue.extend(owners.get(word.lower(), ()))
    return used


def check_testbench(
    paths: Iterable[str], top: str = "", include_dirs: Iterable[str] = (),
    defines: Iterable[str] = (),
) -> TestbenchReport:
    """检查 testbench 源文件。

    Args:
        paths: testbench 文件(不含设计源码)。不是 HDL 的忽略。
        top: 仿真顶层模块名。给出时只看它用到的文件。
        include_dirs: `include 的查找目录;源文件所在的目录总会查找。
        defines: 编译时定义的宏,如 ``["FAST", "WIDTH=8"]``。
    """
    report = TestbenchReport(top=top)
    loader = _Loader(include_dirs, defines)
    links = loader.add_with_includes([p for p in paths if p.lower().endswith(_HDL_EXT)])
    sources: dict[str, _Source | _VhdlSource] = {
        key: _VhdlSource(path, text) if path.lower().endswith(_VHDL_EXT)
        else _Source(path, text, loader.defined)
        for key, (path, text) in loader.texts.items()
    }

    if top:
        report.top_found = any(top.lower() == u.lower() for s in sources.values() for u in s.units)
        # UVM 按字符串名字创建对象,从代码里看不出用了哪些文件
        uvm = any("uvm_pkg" in s.words for s in sources.values())
        if report.top_found and not uvm:
            used = _reachable(sources, links, top)
            report.unused = len(sources) - len(used)
            sources = {key: s for key, s in sources.items() if key in used}

    report.files = [s.path for s in sources.values()]
    report.unchecked += loader.problems
    verilog = [s for s in sources.values() if isinstance(s, _Source)]
    missing = sorted({name for s in verilog for _, name in s.includes} & loader.missing)
    report.unchecked += [f"include 的 {name} 没有找到,里面的内容没有检查" for name in missing]
    report.incomplete = bool(loader.problems or missing or not report.top_found)

    design = _Design(verilog)
    for source, parser in design.parsed:
        report.verilog = True
        design.checks(source, parser, report)
        design.ending(source, parser, report)
        design.loops(source, parser, report)
        _look_flat(source, parser, report)
    for source in sources.values():
        if isinstance(source, _VhdlSource):
            report.vhdl = True
            source.check(report)
    if report.vhdl:
        report.unchecked.append("VHDL 文件没有检查循环;超时保护只找 timeout 一类的名字")
    if any("uvm_pkg" in s.words for s in verilog) and not report.checks:
        report.maybe_checks.append("用了 UVM,但没有看到 `uvm_error,请确认有 scoreboard")

    for name in ("checks", "prints", "side_checks", "writes_file", "finishes", "clocks",
                 "stuck", "maybe_stuck", "unknown_loops"):
        setattr(report, name, sorted(set(getattr(report, name))))
    report.maybe_checks = list(dict.fromkeys(report.maybe_checks))
    report.maybe_finishes = list(dict.fromkeys(report.maybe_finishes))
    return report


def _look_flat(source: _Source, parser: _Parser, report: TestbenchReport) -> None:
    """不看结构也能确定的内容,以及结构没认出来时的补救。"""
    path = source.path
    for tok in source.tokens:
        if tok.kind == "sys" and _FILE_PRINT.match(tok.text):
            report.writes_file.append(Hit(path, tok.line, tok.text))
    for skipped in source.skipped:
        where = f"{Path(path).name}:{skipped.first} 的 `ifdef {skipped.macro} 分支没有生效"
        if skipped.words & (_ERRORS | {"assert"} | _UVM_ERRORS):
            report.maybe_checks.append(f"{where},里面有检查")
        if skipped.words & _ENDS:
            report.maybe_finishes.append(f"{where},里面有 $finish 或 $stop")
    # 结构没认出来,或者是插在语句中间的 include 片段:有这些词就算有检查,避免误说"没有"
    if parser.failed or (not source.units and not parser.roots):
        if parser.failed:
            line = parser.failed[0]
            report.unchecked.append(
                f"{Path(path).name} 从第 {line} 行起有一段结构没有认出来,没有检查里面的循环")
        if not any(h.path == path for h in report.checks):
            report.checks += [
                Hit(path, t.line, t.text) for t in source.tokens
                if t.text in _ERRORS | _UVM_ERRORS | {"assert"} and t.kind != "str"]


# --------------------------------------------------------------------------- #
#  从一批文件里挑出 testbench
# --------------------------------------------------------------------------- #

_MODULE_HEAD = re.compile(r"\b(?:macro)?module\s+(?:(?:automatic|static)\s+)?(\w+)([^;]{0,20000});")
_VHDL_NO_PORTS = re.compile(r"\bentity\s+(\w+)\s+is\s+(?:begin\s+)?end\b", re.I)


def _portless_module(text: str) -> str:
    """第一个没有端口的模块名,参数 #(...) 不算端口。没有时返回空。"""
    for m in _MODULE_HEAD.finditer(text):
        tokens = _tokenize(m[2])
        if tokens and tokens[0].text == "#":
            tokens = tokens[_after_group(tokens, 1):]
        if [t.text for t in tokens] in ([], ["(", ")"]) and m[1] != "glbl":
            return m[1]
    return ""


def find_testbenches(paths: Iterable[str]) -> dict[str, str]:
    """挑出 testbench 文件,返回 {路径: 顶层名}。

    testbench 的顶层没有端口,并且里面有 initial(VHDL 是 wait 或 after)。
    设计源码几乎不会这样写。读不了的文件跳过。
    """
    out: dict[str, str] = {}
    for path in paths:
        try:
            if not path.lower().endswith(_HDL_EXT) or os.path.getsize(path) > MAX_FILE_BYTES:
                continue
            text = _decode(Path(path).read_bytes())
        except OSError:
            continue
        if path.lower().endswith(_VHDL_EXT):
            text = _VhdlSource(path, text).text
            found = _VHDL_NO_PORTS.search(text)
            top = found[1] if found else ""
            moving = re.search(r"\b(?:wait|after)\b", text, re.I)
        else:
            text = _strip_comments(text)
            top = _portless_module(text)
            moving = re.search(r"\binitial\b", text)
        if top and moving:
            out[path] = top
    return out


def check_mixed_files(paths: Iterable[str]) -> str:
    """文件里可能既有设计也有 testbench:挑出 testbench 检查,没有时返回空。"""
    paths = list(paths)
    texts = []
    for path, top in list(find_testbenches(paths).items())[:3]:
        others = [p for p in paths if p != path and _supports_testbench(p)]
        texts.append(format_testbench_report(check_testbench([path, *others], top)))
    return "\n\n".join(texts)


def _supports_testbench(path: str) -> bool:
    """class、package、interface,或者带检查语句的模块可能属于 testbench,纯设计模块不看。"""
    try:
        if not path.lower().endswith(_HDL_EXT) or os.path.getsize(path) > MAX_FILE_BYTES:
            return False
        text = _decode(Path(path).read_bytes())
    except OSError:
        return False
    if path.lower().endswith(_VHDL_EXT):
        return re.search(r"\bseverity\b|\bprocedure\b", _VhdlSource(path, text).text,
                         re.I) is not None
    text = re.sub(r'"[^"\n]*"', '""', _strip_comments(text))
    return re.search(r"\b(?:class|package|interface|program|assert|task)\b"
                     r"|\$(?:error|fatal|finish|stop)\b", text) is not None


# --------------------------------------------------------------------------- #
#  文字说明
# --------------------------------------------------------------------------- #

def _where(report: TestbenchReport, hits: list[Hit], shown: int = 3) -> str:
    names = Counter(Path(p).name for p in {*report.files, *(h.path for h in hits)})

    def label(hit: Hit) -> str:
        name = Path(hit.path).name
        name = name if names[name] == 1 else hit.path
        return f"{name}:{hit.line} {hit.what}"

    text = ", ".join(label(h) for h in hits[:shown])
    return text + (f" 等 {len(hits)} 处" if len(hits) > shown else "")


def _check_lines(report: TestbenchReport) -> list[str]:
    out = []
    if report.checks:
        out.append(f"自动检查: 有 {len(report.checks)} 处,出错时会写进日志。"
                   f"{_where(report, report.checks)}")
        others = [h for h in report.prints if h.what != "错误计数"]  # 计数常和 $error 写在一起
        if others:
            out.append(f"  另外 {len(others)} 处只打印,不报错: {_where(report, others)}")
        return out
    if report.prints:
        out.append(f"自动检查: 会比较结果,但只是打印或计数,出错时日志里不一定有 Error。"
                   f"{_where(report, report.prints)}")
        out.append("  建议把这些地方改用 $error,出错时才能自动发现。" if report.verilog else
                   "  建议改用 assert ... severity error。")
    elif report.maybe_checks or report.incomplete:
        out.append("自动检查: 没有看到,但不能确定,请确认。")
    else:
        need = "$error、$fatal、assert,也没有比较后打印对错" if report.verilog else \
            "assert 或 report ... severity error"
        out.append(f"自动检查: 没有。没有找到 {need},结果对不对只能靠人看波形或打印内容。")
    if report.writes_file:
        out.append(f"  结果写到了文件里,需要另外比较: {_where(report, report.writes_file)}")
    if report.side_checks:
        out.append("  下面这些只管超时、随机化或打开文件,不检查设计的结果: "
                   f"{_where(report, report.side_checks)}")
    out.extend(f"  {text}" for text in report.maybe_checks[:_MAX_SHOWN])
    return out


def _finish_lines(report: TestbenchReport) -> list[str]:
    if report.finishes:
        return [f"结束仿真: 有。{_where(report, report.finishes)}"]
    words = [w for w, on in (("$finish 或 $stop", report.verilog),
                             ("std.env.finish 或 assert false ... severity failure", report.vhdl))
             if on]
    text = f"结束仿真: 没有看到 {'、'.join(words)}。"
    if report.maybe_finishes or report.incomplete:
        return [text + "不能确定,请确认。", *(f"  {t}" for t in report.maybe_finishes[:_MAX_SHOWN])]
    if report.clocks:
        return [text + f"时钟一直在翻转({_where(report, report.clocks, 1)}),"
                       "run all 不会自己结束。"]
    return [text + "如果有一直翻转的时钟,run all 不会自己结束。"]


def _loop_lines(report: TestbenchReport) -> list[str]:
    if not report.verilog:
        return []
    out = []
    for hits, title in ((report.stuck, "[问题]"), (report.maybe_stuck, "[请确认]")):
        for hit in hits[:_MAX_SHOWN]:
            tail = "执行到这里仿真时间会停住。" if title == "[问题]" else \
                "调用的 task 或宏里也没有看到,仿真时间可能会停住。"
            out.append(f"  {title} {_where(report, [hit])},{tail}")
        if len(hits) > _MAX_SHOWN:
            out.append(f"  {title} 其余 {len(hits) - _MAX_SHOWN} 处未列出")
    if report.unknown_loops:
        out.append("  [没有判断] 循环里调用了看不到源码的 task 或宏,或者有没生效的 `ifdef: "
                   f"{_where(report, report.unknown_loops)}")
    if out:
        return ["会停住的循环:", *out]
    return ["会停住的循环: 没有发现"]


def format_testbench_report(report: TestbenchReport) -> str:
    """生成检查说明。任何情况下都不说"测试通过"。"""
    title = "=== testbench 自检(只看现在的源文件,没有运行) ==="
    if not report.files or not report.top_found:
        why = (f"仿真顶层 {report.top} 不在仿真文件集单独添加的文件里" if report.files else
               "仿真文件集里没有能检查的 testbench 文件")
        return "\n".join([
            title, f"没有检查: {why},可能和设计源码放在了一起,也可能没有 testbench。",
            *(f"  {text}" for text in report.unchecked[:_MAX_SHOWN])])
    names = [Path(p).name for p in report.files]
    more = f" 等 {len(names)} 个文件" if len(names) > _MAX_SHOWN else ""
    head = f"检查了: {', '.join(names[:_MAX_SHOWN])}{more}"
    if report.top:
        head += f"(仿真顶层 {report.top}"
        head += f",另有 {report.unused} 个文件没有用到,没有检查)" if report.unused else ")"
    out = [title, head, *_check_lines(report), *_finish_lines(report)]
    if report.verilog and report.finishes and not report.has_timeout:
        out.append("超时保护: [提醒] 没有看到。设计一直不响应时仿真不会结束,"
                   "可以加一个 initial 块,过了足够长的时间就 $fatal。")
    elif report.has_timeout:
        out.append("超时保护: 有,或者仿真时间本来就是固定的")
    out += _loop_lines(report)
    if report.unchecked:
        out.append("没有检查的部分:")
        out += [f"  {text}" for text in report.unchecked[:_MAX_SHOWN]]
        if len(report.unchecked) > _MAX_SHOWN:
            out.append(f"  其余 {len(report.unchecked) - _MAX_SHOWN} 项未列出")
    return "\n".join(out)


def conclusion_note(report: TestbenchReport) -> str:
    """日志里没有错误时,接在"这不等于测试通过"后面的一句话。"""
    if not report.files or not report.top_found:
        return "没有找到 testbench 源码,请确认它会检查结果并报错。"
    if report.checks:
        return (f"testbench 里有 {len(report.checks)} 处自动检查,日志里没有它们的报错;"
                "这些检查有没有都执行到、够不够,从日志看不出来。")
    if report.prints:
        return ("testbench 比较了结果,但只是打印或计数,出错时日志里不一定有 Error。"
                "请看它自己打印的内容。")
    if report.maybe_checks or report.incomplete:
        return "没有看到 testbench 有自动检查,但源码没有看全,请确认。"
    return "testbench 里没有自动检查,所以没有报错说明不了结果对不对,需要人看波形或打印内容。"
