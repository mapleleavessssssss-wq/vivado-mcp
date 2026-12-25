"""XDC 自动修复器 (pure Python)。

把 xdc_linter 检出的"可安全自动修"问题转成补丁,dry-run 预览 / 实际写回。

**只修**这两类(其他问题太依赖人工判断,坚决不自动改):
- MISSING_IOSTANDARD —— 在 PACKAGE_PIN 行之后插入 IOSTANDARD 语句
- CLOCK_NO_PERIOD    —— 仅当 board 已知,且时钟端口就绑在该板的板载时钟引脚上时补 -period

**绝对不碰**:
- PIN_CONFLICT / PIN_CONFLICT_CROSS_FILE —— 不知道哪条是对的
- 差分对的 IOSTANDARD —— 要用 LVDS_25、DIFF_SSTL15 这类差分标准,补单端电平会让布局报错
- DUPLICATE_PORT —— 后者覆盖前者,但可能是用户故意(多板复用)
- 其他时钟的周期 —— 以太网、摄像头等外部时钟的频率从板卡名推不出来
- FILE_NOT_FOUND —— 没文件没法修
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from pathlib import Path

from vivado_mcp.analysis.xdc_linter import LintIssue, differential_partner, lint_xdc_files
from vivado_mcp.analysis.xdc_parser import (
    _GET_PORTS_TOKEN,
    _clean_port,
    _ends_with_continuation,
    _logical_lines,
    _normalize_command,
    _read_xdc_text,
    _split_physical_lines,
    _strip_comment,
    parse_xdc_file,
)

logger = logging.getLogger(__name__)

# 板卡 profile:已知板的常用 IOSTANDARD + 时钟频率
# 加新板时:iostd 按板上 bank 电压(3.3V→LVCMOS33,2.5V→LVCMOS25,1.8V→LVCMOS18);
# clock_period_ns = 1000 / 频率MHz;clock_pin 是板载时钟所在的 FPGA 引脚。
# 引脚核对自 Digilent 的 Master XDC(github.com/Digilent/digilent-xdc),
# kc705 核对自 litex-boards 的 xilinx_kc705.py(差分时钟的 P 端)。
BOARD_PROFILES: dict[str, dict] = {
    "basys3":   {"iostd": "LVCMOS33", "clock_period_ns": 10.0, "clock_pin": "W5"},   # 100 MHz
    "nexys-a7": {"iostd": "LVCMOS33", "clock_period_ns": 10.0, "clock_pin": "E3"},   # 100 MHz
    "arty-a7":  {"iostd": "LVCMOS33", "clock_period_ns": 10.0, "clock_pin": "E3"},   # 100 MHz
    "zybo":     {"iostd": "LVCMOS33", "clock_period_ns": 8.0, "clock_pin": "L16"},   # 125 MHz
    "kc705":    {"iostd": "LVCMOS25", "clock_period_ns": 5.0, "clock_pin": "AD12"},  # 200 MHz
}

DEFAULT_IOSTD = "LVCMOS33"  # 未知板时的兜底


@dataclass(frozen=True)
class Patch:
    """一条修复补丁。"""
    file: str
    rule: str              # 原 lint rule(MISSING_IOSTANDARD / CLOCK_NO_PERIOD)
    action: str            # "insert_after" / "modify"
    line: int              # 参考行号(原文件)
    before_text: str       # 原文(insert_after 时为触发行,modify 时为原行)
    after_text: str        # 修后文本(insert_after 时为新插入行,modify 时为替换后行)
    reason: str            # 人类可读说明


@dataclass
class FixReport:
    """总修复报告。"""
    dry_run: bool = True
    board: str = ""
    patches: list[Patch] = field(default_factory=list)
    skipped: list[LintIssue] = field(default_factory=list)  # 检出但不能自动修
    files_modified: list[str] = field(default_factory=list)
    failed_files: list[tuple[str, str]] = field(default_factory=list)  # (路径, 失败原因)

    def to_dict(self) -> dict:
        return {
            "dry_run": self.dry_run,
            "board": self.board,
            "patch_count": len(self.patches),
            "skipped_count": len(self.skipped),
            "files_modified": self.files_modified,
            "failed_files": [{"file": f, "reason": r} for f, r in self.failed_files],
            "patches": [asdict(p) for p in self.patches],
            "skipped": [asdict(i) for i in self.skipped],
        }


def _iostd_for_board(board: str) -> str:
    return BOARD_PROFILES.get(board.lower(), {}).get("iostd", DEFAULT_IOSTD)


_CLOCK_PORT_RE = re.compile(
    r"create_clock\b[^;]*\[\s*get_ports\s+" + _GET_PORTS_TOKEN + r"\s*\]", re.IGNORECASE
)


def _clock_port(issue: LintIssue) -> str:
    """create_clock 所在行指向的端口;不是单个端口时返回空字符串。"""
    try:
        text = _read_xdc_text(issue.file)[0]
    except OSError as e:
        logger.warning("读取 %s 失败,无法确认 create_clock 的端口: %s", issue.file, e)
        return ""
    for start, _, line in _logical_lines(text):
        if start == issue.line:
            m = _CLOCK_PORT_RE.search(_normalize_command(_strip_comment(line)))
            return _clean_port(m.group(1)) if m else ""
    return ""


def _tag() -> str:
    return f"# auto-fixed by xdc_auto_fix {date.today().isoformat()}"


def _with_tag(line: str) -> str:
    """给命令行追加修复标记。

    Tcl 只在命令开头识别 #,行尾注释必须先用分号结束命令(UG894),
    否则标记会变成 set_property / create_clock 的多余参数,这条约束可能不会生效。
    行尾已有注释时直接接在注释后面。
    """
    line = line.rstrip()
    if _strip_comment(line) != line or line.endswith(";"):
        return f"{line}  {_tag()}"
    return f"{line};  {_tag()}"


def _build_iostd_patch(issue: LintIssue, iostd: str) -> Patch | None:
    """为 MISSING_IOSTANDARD 构造"在原行后插入新行"的补丁。"""
    # 端口名会写进 {花括号}:含 $ 时变量不再替换,含反斜杠或花括号时可能让括号不闭合,
    # 把后面的约束全部吞掉 —— 这些写法交给人工处理
    if any(ch in issue.port for ch in "$\\{}\""):
        return None
    path = Path(issue.file)
    if not path.exists():
        return None
    try:
        text, encoding = _read_xdc_text(path)
    except OSError as e:
        logger.warning("读取 %s 失败,无法构造 IOSTANDARD 补丁: %s", path, e)
        return None
    if encoding is None:
        logger.warning("%s 编码未知(非 UTF-8/GBK),拒绝构造补丁以免写坏文件", path)
        return None
    lines = [body for body, _ in _split_physical_lines(text)]
    if issue.line < 1 or issue.line > len(lines):
        return None
    trigger_line = lines[issue.line - 1]
    # 跨行约束(行尾反斜杠或花括号换行):插到整条命令的最后一行之后,避免插进命令中间
    insert_line = next(
        (end for start, end, _ in _logical_lines(text) if start == issue.line), issue.line
    )
    # 终端守卫:续行链悬挂到文件末尾(插入点前一行仍以反斜杠结尾)时,
    # Tcl 会把 backslash-newline 折叠成空格,新行被拼进上一条命令变成非法 Tcl
    # —— 拒绝自动修,归入 skipped 由人工处理(与 _build_clock_patch 守卫同款)
    if _ends_with_continuation(lines[insert_line - 1]):
        return None
    # 对齐缩进
    indent = ""
    for ch in trigger_line:
        if ch in (" ", "\t"):
            indent += ch
        else:
            break
    new_line = _with_tag(
        f"{indent}set_property IOSTANDARD {iostd} [get_ports {{{issue.port}}}]"
    )
    return Patch(
        file=str(path),
        rule="MISSING_IOSTANDARD",
        action="insert_after",
        line=insert_line,
        before_text=trigger_line,
        after_text=new_line,
        reason=f"补 IOSTANDARD={iostd}:消除 NSTD-1/BIVC-1 隐患",
    )


def _build_clock_patch(issue: LintIssue, period_ns: float) -> Patch | None:
    """为 CLOCK_NO_PERIOD 构造"就地修改 create_clock 行"的补丁。"""
    path = Path(issue.file)
    if not path.exists():
        return None
    try:
        text, encoding = _read_xdc_text(path)
    except OSError as e:
        logger.warning("读取 %s 失败,无法构造 create_clock 补丁: %s", path, e)
        return None
    if encoding is None:
        logger.warning("%s 编码未知(非 UTF-8/GBK),拒绝构造补丁以免写坏文件", path)
        return None
    lines = [body for body, _ in _split_physical_lines(text)]
    if issue.line < 1 or issue.line > len(lines):
        return None
    original = lines[issue.line - 1]
    # 跨行的 create_clock:就地改写会把注释 tag 拼到命令中间,
    # 断掉 Tcl 结构 —— 拒绝自动修,归入 skipped 由人工处理
    if _ends_with_continuation(original) or any(
        start == issue.line and end > start for start, end, _ in _logical_lines(text)
    ):
        return None
    # 简单策略:在 "create_clock" 关键字之后插 -period <ns>
    # 已有 -period 的行压根儿不会进这里(lint 不会报)
    idx = original.lower().find("create_clock")
    if idx < 0:
        return None
    insert_at = idx + len("create_clock")
    modified = _with_tag(
        original[:insert_at] + f" -period {period_ns}" + original[insert_at:]
    )
    return Patch(
        file=str(path),
        rule="CLOCK_NO_PERIOD",
        action="modify",
        line=issue.line,
        before_text=original,
        after_text=modified,
        reason=f"补 -period {period_ns} ns:Vivado 没 period 不会做时序分析",
    )


def plan_fixes(
    xdc_paths: list[str | Path],
    board: str = "",
) -> FixReport:
    """扫描 XDC 文件并生成修复计划(不落盘)。"""
    report = FixReport(dry_run=True, board=board)

    lint_report = lint_xdc_files(xdc_paths)
    iostd = _iostd_for_board(board)
    profile = BOARD_PROFILES.get(board.lower())
    # 同一端口约束多次时后面的生效
    ports = {
        c.port: c.pin.upper()
        for path in xdc_paths if Path(path).is_file() for c in parse_xdc_file(str(path))
    }

    for issue in lint_report.issues:
        if issue.rule == "IOSTANDARD_NOT_NEEDED":
            continue
        if issue.rule == "MISSING_IOSTANDARD":
            if differential_partner(issue.port) in ports:
                report.skipped.append(replace(issue, message=(
                    f"端口 {issue.port} 是差分对,要用差分电平标准"
                    "(如 LVDS_25、DIFF_SSTL15),请按原理图和 Bank 电压手动设置"
                )))
                continue
            patch = _build_iostd_patch(issue, iostd)
            if patch is not None:
                report.patches.append(patch)
            else:
                report.skipped.append(issue)
        elif issue.rule == "CLOCK_NO_PERIOD":
            if profile is None:
                # 未知板,不猜 period
                report.skipped.append(issue)
                continue
            port = _clock_port(issue)
            if ports.get(port) != profile["clock_pin"]:
                report.skipped.append(replace(issue, port=port, message=(
                    f"时钟 {port or '(端口不明)'} 没有绑在 {board} 的板载时钟引脚 "
                    f"{profile['clock_pin']} 上,请按实际频率手动填写 -period"
                )))
            else:
                patch = _build_clock_patch(issue, profile["clock_period_ns"])
                if patch is not None:
                    report.patches.append(patch)
                else:
                    report.skipped.append(issue)
        else:
            # PIN_CONFLICT / DUPLICATE_PORT / FILE_NOT_FOUND / CROSS_FILE
            # 一律不自动改
            report.skipped.append(issue)

    return report


def _restore_backup(backup: Path, previous: bytes | None) -> None:
    """本次没有改成原文件时还原 .bak:原来有就写回旧内容,原来没有就删除。"""
    try:
        if previous is None:
            backup.unlink(missing_ok=True)
        else:
            backup.write_bytes(previous)
    except OSError as e:
        logger.warning("还原备份 %s 失败: %s", backup, e)


def apply_fixes(report: FixReport) -> FixReport:
    """把 plan_fixes 的计划实际写回磁盘。返回更新了 dry_run/files_modified 的新报告。

    策略:
    - 按文件分组 patches
    - 同一文件内,按 line 降序处理 insert_after(从下往上插,行号不会偏移)
    - modify 直接就地改
    - 编码按读取时探测的结果原样写回(UTF-8/GBK),编码未知则拒绝写,不损坏文件
    - 每行保留自己的行尾(CRLF/LF 可混用),没有补丁的行逐字节不变
    - 写回前留 .bak 备份,临时文件 + os.replace 原子落盘
    - .bak 只保留最近一次修改前的版本:再次 apply 会覆盖旧 .bak(sed -i.bak 同款语义)
    - 任一文件失败(读取/备份/写回)记入 failed_files(路径+具体原因),
      并撤销本次的 .bak:原来没有就删除(留着会误导"已经修过"),原来有就还原旧内容
    """
    by_file: dict[str, list[Patch]] = {}
    for p in report.patches:
        by_file.setdefault(p.file, []).append(p)

    modified_files: list[str] = []
    failed_files: list[tuple[str, str]] = []

    for file_path, patches in by_file.items():
        path = Path(file_path)
        try:
            text, encoding = _read_xdc_text(path)
        except OSError as e:
            logger.warning("读取 %s 失败,跳过该文件的修复: %s", path, e)
            failed_files.append((str(path), f"读取失败: {e}"))
            continue
        if encoding is None:
            logger.warning(
                "[DEGRADED] %s 编码既不是 UTF-8 也不是 GBK,拒绝写回以免损坏文件内容", path
            )
            failed_files.append(
                (str(path), "编码既不是 UTF-8 也不是 GBK,拒绝写回以免损坏文件内容")
            )
            continue
        # 每行保留自己的行尾,没有补丁的行逐字节不变
        lines = _split_physical_lines(text)
        # 文件最后一行没有换行时,插入新行要先补一个:跟随文件里出现过的行尾
        newline = "\r\n" if "\r\n" in text else "\n"

        # 先处理 modify(就地改),再处理 insert_after 但按 line 降序
        # insert_after 降序避免行号偏移
        inserts = sorted(
            [p for p in patches if p.action == "insert_after"],
            key=lambda x: x.line,
            reverse=True,
        )
        modifies = [p for p in patches if p.action == "modify"]

        for p in modifies:
            if 1 <= p.line <= len(lines):
                lines[p.line - 1] = (p.after_text, lines[p.line - 1][1])

        for p in inserts:
            if 1 <= p.line <= len(lines):
                body, eol = lines[p.line - 1]
                lines[p.line - 1] = (body, eol or newline)
                lines.insert(p.line, (p.after_text, eol))

        new_text = "".join(body + eol for body, eol in lines)

        # 写回前留 .bak 备份(用户约束文件,改坏可恢复)
        backup = Path(str(path) + ".bak")
        try:
            # 先记住已有的 .bak:本次没改成时要还原,不能把用户上一次的备份弄丢
            previous = backup.read_bytes() if backup.exists() else None
        except OSError as e:
            logger.warning("读取旧备份 %s 失败,跳过该文件的修复: %s", backup, e)
            failed_files.append((str(path), f"创建备份 {backup.name} 失败: {e}"))
            continue
        try:
            shutil.copy2(path, backup)
        except OSError as e:
            logger.warning("创建备份 %s 失败,跳过该文件的修复: %s", backup, e)
            failed_files.append((str(path), f"创建备份 {backup.name} 失败: {e}"))
            _restore_backup(backup, previous)
            continue

        # 临时文件 + os.replace 原子替换,避免写一半进程被杀截断原文件。
        # 约束文件是符号链接时写到它指向的文件,不把链接换成普通文件
        target = Path(os.path.realpath(path))
        tmp_path = target.with_name(f".{target.name}.tmp")
        try:
            tmp_path.write_bytes(new_text.encode(encoding))
            os.replace(tmp_path, target)
            modified_files.append(str(path))
        except OSError as e:
            logger.warning("写回 %s 失败: %s", path, e)
            failed_files.append((str(path), f"写回失败: {e}"))
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError as e2:
                logger.warning("清理临时文件 %s 失败: %s", tmp_path, e2)
            # 原文件没改成,刚建的 .bak 与原文件内容相同,
            # 留着会误导用户以为"已经修过一轮"
            _restore_backup(backup, previous)
            continue

    # 复制一份,把 dry_run=False
    result = FixReport(
        dry_run=False,
        board=report.board,
        patches=report.patches,
        skipped=report.skipped,
        files_modified=modified_files,
        failed_files=failed_files,
    )
    return result


def format_fix_report(report: FixReport) -> str:
    """格式化修复报告。"""
    mode = "DRY-RUN(仅预览,未写盘)" if report.dry_run else "APPLIED(已写入)"
    header = f"=== XDC 自动修复: {mode} ==="

    out: list[str] = [header]
    out.append(f"板卡 profile: {report.board or '(未指定,只用默认 IOSTANDARD=LVCMOS33)'}")
    out.append(f"补丁: {len(report.patches)} 条  |  跳过(需人工处理): {len(report.skipped)} 条")

    if not report.dry_run:
        out.append(f"已修改文件: {len(report.files_modified)} 个")
        for f in report.files_modified:
            out.append(f"  - {f}")

    # 写回失败必须在用户可见报告里露出,只靠"已修改文件: 0 个"极易被当成成功
    if report.failed_files:
        out.append("")
        out.append(f"[DEGRADED] 以下文件写回失败({len(report.failed_files)} 个),约束未被修改:")
        for f, reason in report.failed_files:
            out.append(f"  - {f}: {reason}")

    if report.patches:
        out.append("")
        out.append("--- 修复补丁 ---")
        by_file: dict[str, list[Patch]] = {}
        for p in report.patches:
            by_file.setdefault(p.file, []).append(p)
        for file_path, patches in by_file.items():
            out.append(f"[{Path(file_path).name}]  ({len(patches)} 条)")
            for p in patches:
                out.append(f"  行 {p.line} [{p.rule}] {p.reason}")
                out.append(f"    - 原 : {p.before_text.strip()}")
                if p.action == "insert_after":
                    out.append(f"    + 新 : {p.after_text.strip()}")
                else:
                    out.append(f"    + 改 : {p.after_text.strip()}")

    if report.skipped:
        out.append("")
        out.append("--- 跳过(需手动处理) ---")
        for i in report.skipped:
            out.append(
                f"  [{i.rule}] {Path(i.file).name}:{i.line}  "
                f"{i.message[:80]}"
            )

    if report.dry_run and report.patches:
        out.append("")
        out.append("确认无误后,重新调用:xdc_auto_fix(..., dry_run=False)")

    return "\n".join(out)
