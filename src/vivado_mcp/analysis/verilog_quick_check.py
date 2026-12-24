"""Verilog/SystemVerilog 极速预检(纯 Python,零依赖)。

保存 .v/.sv 时立即跑,捕到最常见的低级错误——不等综合 30 秒。
覆盖不了语义,只覆盖"打眼就能看出"的毛病:
- 模块名和文件名不一致(项目约定)
- 没有 `endmodule`(package / interface / class 等文件检查各自的 end 关键字)
- 圆/方/花括号数量不匹配(简单计数,已去掉注释和字符串)
- 完全空文件

如果用户机器装了 `iverilog`,可以在外层 hook 里额外调用它做真语法检查。
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

# 字符串 / 行注释 / 块注释必须在同一趟从左到右扫描:分两趟删除时,
# 行注释里的 "rtl/*.v" 会被当成块注释开头,字符串里的 "http://" 会被当成行注释。
# 没有闭合的块注释一直吃到文件末尾,与编译器一致
_STRING_OR_COMMENT_RE = re.compile(
    r'"(?:\\.|[^"\\\n])*"|//[^\n]*|/\*.*?(?:\*/|\Z)', re.DOTALL
)
_MODULE_NAME_RE = re.compile(r"\b(?:macro)?module\s+(?:(?:automatic|static)\s+)?(\w+)")
# module 以外可以单独成文件的顶层声明(IEEE 1800-2017 3.2、3.12.1)
_OTHER_UNIT_RE = re.compile(
    r"\b(package|interface|program|primitive|class|config|checker)\s+\w"
)
# 编译指令整行(含反斜杠续行的 `define)
_DIRECTIVE_RE = re.compile(r"^[ \t]*`(?:[^\n]*\\\r?\n)*[^\n]*$", re.MULTILINE)


@dataclass(frozen=True)
class VerilogIssue:
    severity: str    # "error" / "warning"
    rule: str
    message: str
    file: str
    line: int = 0


@dataclass
class VerilogCheckReport:
    issues: list[VerilogIssue] = field(default_factory=list)
    file: str = ""

    @property
    def errors(self) -> list[VerilogIssue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[VerilogIssue]:
        return [i for i in self.issues if i.severity == "warning"]

    def to_dict(self) -> dict:
        return {
            "file": self.file,
            "issue_count": len(self.issues),
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "issues": [asdict(i) for i in self.issues],
        }


def _strip_comments(text: str) -> str:
    """去掉注释和字符串内容,避免关键字查找与括号计数被它们干扰。"""
    return _STRING_OR_COMMENT_RE.sub(
        lambda m: '""' if m.group().startswith('"') else " ", text
    )


def quick_check_verilog(path: str | Path) -> VerilogCheckReport:
    """对单个 .v / .sv 文件做轻量静态检查。

    返回 VerilogCheckReport,issues 空就是 PASS。
    """
    path_obj = Path(path)
    report = VerilogCheckReport(file=str(path_obj))

    if not path_obj.exists():
        report.issues.append(VerilogIssue(
            severity="error",
            rule="FILE_NOT_FOUND",
            message=f"文件不存在: {path}",
            file=str(path),
        ))
        return report

    try:
        raw = path_obj.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        report.issues.append(VerilogIssue(
            severity="error",
            rule="READ_ERROR",
            message=f"读取失败: {e}",
            file=str(path_obj),
        ))
        return report

    if not raw.strip():
        report.issues.append(VerilogIssue(
            severity="warning",
            rule="EMPTY_FILE",
            message="文件为空",
            file=str(path_obj),
        ))
        return report

    stripped = _strip_comments(raw)

    modules = _MODULE_NAME_RE.findall(stripped)
    other_unit = None if modules else _OTHER_UNIT_RE.search(stripped)
    # 只有 `define / `include 等编译指令的公共头文件,没有 module 是正常的
    directives_only = "`" in stripped and not _DIRECTIVE_RE.sub("", stripped).strip()

    # 规则 1:end 关键字必须存在
    end_keyword = f"end{other_unit.group(1)}" if other_unit else "endmodule"
    if not directives_only and not re.search(rf"\b{end_keyword}\b", stripped):
        report.issues.append(VerilogIssue(
            severity="error",
            rule="MISSING_ENDMODULE",
            message=f"未找到 {end_keyword} 关键字,模块未闭合",
            file=str(path_obj),
        ))

    # 规则 2:module 名必须和文件名一致(第一个顶层 module)
    if not modules:
        if other_unit is None and not directives_only:
            report.issues.append(VerilogIssue(
                severity="error",
                rule="NO_MODULE",
                message="未找到 module 声明",
                file=str(path_obj),
            ))
    else:
        expected = path_obj.stem  # 去掉后缀的纯文件名
        # 约定:文件里至少有一个 module 名和文件名匹配(通常是主 module)
        if expected not in modules:
            report.issues.append(VerilogIssue(
                severity="warning",
                rule="MODULE_NAME_MISMATCH",
                message=(
                    f"文件名 '{expected}' 不在 module 列表 {modules} 里。"
                    f"Vivado 综合时按 module 名找文件,不匹配会找不到;建议至少保留一个同名 module。"
                ),
                file=str(path_obj),
            ))

    # 规则 3:括号计数(去掉注释和字符串后)
    paren_balance = stripped.count("(") - stripped.count(")")
    brace_balance = stripped.count("{") - stripped.count("}")
    bracket_balance = stripped.count("[") - stripped.count("]")

    if paren_balance != 0:
        report.issues.append(VerilogIssue(
            severity="error",
            rule="PAREN_MISMATCH",
            message=(
                f"圆括号 '()' 不配对,差值 {paren_balance:+d}"
                f"({'多左括号' if paren_balance > 0 else '多右括号'})"
            ),
            file=str(path_obj),
        ))
    if brace_balance != 0:
        report.issues.append(VerilogIssue(
            severity="error",
            rule="BRACE_MISMATCH",
            message=(
                f"花括号 '{{}}' 不配对,差值 {brace_balance:+d}"
                f"({'多左括号' if brace_balance > 0 else '多右括号'})"
            ),
            file=str(path_obj),
        ))
    if bracket_balance != 0:
        report.issues.append(VerilogIssue(
            severity="error",
            rule="BRACKET_MISMATCH",
            message=(
                f"方括号 '[]' 不配对,差值 {bracket_balance:+d}"
                f"({'多左括号' if bracket_balance > 0 else '多右括号'})"
            ),
            file=str(path_obj),
        ))

    return report


def format_report(report: VerilogCheckReport) -> str:
    """格式化为中文单行/多行文本。"""
    if not report.issues:
        return ""  # PASS 情况返回空字符串,hook 层据此判断静默

    lines = ["=== Verilog 预检: FAIL ==="]
    name = Path(report.file).name
    for i in report.issues:
        tag = "[ERROR]" if i.severity == "error" else "[WARN]"
        lines.append(f"  {tag} [{i.rule}] {name}: {i.message}")
    return "\n".join(lines)
