"""IP 状态解析器:把 Vivado ``report_ip_status -return_string`` 的表格翻成结构化数据。

用途:``get_ip_status`` 工具。老工程打开后 Vivado 常会提示"N 个 IP 需要升级",
但用户不知道是哪些 / 升级风险多大。

真实输出是 ``Project IP Instances`` 标题下的管道表格(节选):

    +---------------+----------------------------------+----------------+-----------+
    | Instance Name | Status                           | Recommendation | Change    |
    |               |                                  |                | Log       |
    +---------------+----------------------------------+----------------+-----------+
    | iomodule_0    | IP board change. IP part change. | Retarget IP.   |  *(1)     |
    +---------------+----------------------------------+----------------+-----------+

列随版本增减(UG835 2024.1 有 Lock Status),所以按表头名定位;单元格过长时会折行,
折出来的行要并回上一行。没有管道表格时退回按空格分列的简表(IP / Status / Lock Status)。

只有明确写着 Up-to-date(简表为 Current)的 IP 才算最新,其余状态一律列出来。
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

# 真实报告的标题是 "IP Status Summary",不能当成简表表头
_HEADER_RE = re.compile(r"^\s*IP\s+Status(?!\s+Summary)", re.IGNORECASE)
_SEP_RE = re.compile(r"^[\-=\s]+$")
_TABLE_SEP_RE = re.compile(r"^\+[-+]+\+$")
_CURRENT_RE = re.compile(r"(?:up-to-date|current)\.?", re.IGNORECASE)
# 加词边界:Unlocked 里也含有 locked
_LOCKED_RE = re.compile(r"\block(?:ed| is on)\b", re.IGNORECASE)


@dataclass(frozen=True)
class IpStatus:
    name: str
    status: str       # 原始 status 列
    lock: str         # 原始 lock 列
    needs_upgrade: bool  # 状态不是明确的"最新",需要升级或处理
    is_locked: bool
    recommendation: str = ""  # Vivado 给出的 Recommendation 列


@dataclass
class IpStatusReport:
    ips: list[IpStatus] = field(default_factory=list)
    raw_output: str = ""

    @property
    def need_upgrade(self) -> list[IpStatus]:
        return [ip for ip in self.ips if ip.needs_upgrade]

    @property
    def locked(self) -> list[IpStatus]:
        return [ip for ip in self.ips if ip.is_locked]

    @property
    def current(self) -> list[IpStatus]:
        return [ip for ip in self.ips if not ip.needs_upgrade]

    def to_dict(self) -> dict:
        return {
            "total": len(self.ips),
            "upgrade_required": len(self.need_upgrade),
            "locked": len(self.locked),
            "current": len(self.current),
            "ips": [asdict(ip) for ip in self.ips],
        }


def _make_status(name: str, status: str, lock: str, recommendation: str = "") -> IpStatus:
    return IpStatus(
        name=name,
        status=status,
        lock=lock,
        needs_upgrade=_CURRENT_RE.fullmatch(status) is None,
        is_locked=bool(_LOCKED_RE.search(lock) or _LOCKED_RE.search(status)),
        recommendation=recommendation,
    )


def _table_cells(line: str) -> list[str] | None:
    """把 ``| a | b |`` 拆成单元格;不是表格行返回 None。"""
    s = line.strip()
    if len(s) < 2 or not (s.startswith("|") and s.endswith("|")):
        return None
    return [c.strip() for c in s[1:-1].split("|")]


def _merge_cells(rows: list[list[str]]) -> list[str]:
    """把同一条记录折成的多行按列拼回一行。"""
    return [" ".join(c for c in column if c) for column in zip(*rows, strict=True)]


def _parse_ip_table(lines: list[str]) -> list[IpStatus]:
    """解析 ``Project IP Instances`` 管道表格,没有这种表格时返回空列表。"""
    ips: list[IpStatus] = []
    header_rows: list[list[str]] | None = None  # 非 None 表示正在收集表头
    columns: dict[str, int] = {}
    records: list[list[list[str]]] = []

    def flush() -> None:
        for record in records:
            cells = _merge_cells(record)

            def cell(*names: str, cells: list[str] = cells) -> str:
                return next((cells[columns[n]] for n in names if n in columns), "")

            ips.append(_make_status(
                cell("instance name"), cell("ip status", "status"),
                cell("lock status"), cell("recommendation"),
            ))
        records.clear()
        columns.clear()

    for line in lines:
        if _TABLE_SEP_RE.match(line.strip()):
            if columns:
                continue  # 数据区里的分隔线
            if not header_rows:
                header_rows = []
                continue
            names = [name.lower() for name in _merge_cells(header_rows)]
            header_rows = None
            if "instance name" in names and {"ip status", "status"} & set(names):
                columns.update({name: i for i, name in enumerate(names)})
            continue
        cells = _table_cells(line)
        if cells is None:
            flush()
            header_rows = None
        elif header_rows is not None:
            if header_rows and len(header_rows[0]) != len(cells):
                header_rows = None
            else:
                header_rows.append(cells)
        elif columns and len(cells) == max(columns.values()) + 1:
            # 新记录的实例名和状态都不为空,否则是上一行折下来的
            status_i = columns.get("ip status", columns.get("status", 0))
            if cells[columns["instance name"]] and cells[status_i]:
                records.append([cells])
            elif records:
                records[-1].append(cells)
    flush()
    return ips


def parse_ip_status(raw: str) -> IpStatusReport:
    """解析 report_ip_status 输出。

    策略:
    - 优先解析带 "Instance Name" 列的管道表格
    - 否则找简表的表头行(含 "IP" + "Status")
    - 跳过分隔符行
    - 每个数据行按 2+ 个连续空格切分列,前 3 列分别是 name / status / lock
    """
    report = IpStatusReport(raw_output=raw)

    lines = raw.splitlines()
    report.ips = _parse_ip_table(lines)
    if report.ips:
        return report

    header_idx = -1
    for i, line in enumerate(lines):
        if _HEADER_RE.match(line):
            header_idx = i
            break

    if header_idx < 0:
        return report

    # 扫描 header 之后的行
    for raw_line in lines[header_idx + 1:]:
        line = raw_line.rstrip()
        if not line.strip() or line.lstrip().startswith(("|", "+")):
            continue
        if _SEP_RE.match(line):
            continue
        # 遇到空行或分隔符后的新标题块就停
        if line.startswith("INFO:") or line.startswith("WARNING:"):
            continue
        # 2+ 连续空格作为列分隔符
        parts = re.split(r"\s{2,}", line.strip())
        if len(parts) < 2:
            continue
        name = parts[0].strip()
        status = parts[1].strip()
        lock = parts[2].strip() if len(parts) >= 3 else ""
        # 忽略仍然是 header 的行(header 分隔符之下 Vivado 偶尔重复输出)
        if name.lower() in ("ip", ""):
            continue
        report.ips.append(_make_status(name, status, lock))

    return report


def format_ip_status_report(report: IpStatusReport) -> str:
    if not report.ips:
        return (
            "=== IP 状态: 无 IP 或未能解析 ===\n"
            "可能原因: 工程没有 IP 实例,或 Vivado 版本输出格式不兼容。\n"
            "原始输出前 500 字节:\n"
            + (report.raw_output[:500] if report.raw_output else "(空)")
        )

    n_upg = len(report.need_upgrade)
    n_lock = len(report.locked)
    header = "=== IP 状态: "
    if n_upg == 0:
        header += f"全部最新 ({len(report.ips)} 个 IP) ==="
    else:
        header += f"{n_upg}/{len(report.ips)} 个需要升级或处理 ==="

    out = [header]

    if report.need_upgrade:
        out.append("")
        out.append(f"--- 需要升级或处理 ({n_upg} 个) ---")
        for ip in report.need_upgrade:
            tag = "[锁定]" if ip.is_locked else ""
            out.append(f"  {ip.name:<30}{ip.status}  {tag}".rstrip())
            if ip.recommendation:
                out.append(f"      Vivado 建议: {ip.recommendation}")
        out.append("")
        out.append("建议:")
        out.append("  1. 备份 XCI 文件(在工程目录下 .srcs/sources_1/ip/)")
        out.append("  2. run_tcl(\"upgrade_ip [get_ips <ip_name>]\")  # 单个升级,验证后再批量")
        out.append("  3. 或 run_tcl(\"upgrade_ip [get_ips]\")  # 全部一次性升级(风险:配置可能失效)")
        out.append("  4. 升级后跑 run_synthesis 验证功能")

    if report.locked:
        out.append("")
        out.append(f"--- 已锁定 ({n_lock} 个) ---")
        for ip in report.locked:
            out.append(f"  {ip.name:<30}{ip.lock or ip.status}")
        out.append(
            "先看上面的锁定原因,或运行 run_tcl(\"report_ip_status -return_string\") 查看。"
            "常见原因是 IP 版本旧或工程换了器件,用 upgrade_ip 升级后会解除锁定。"
            "不要直接改 IS_LOCKED 属性。"
        )

    if report.current:
        out.append("")
        out.append(f"--- 已是最新 ({len(report.current)} 个) ---")
        for ip in report.current[:10]:
            out.append(f"  {ip.name}")
        if len(report.current) > 10:
            out.append(f"  ... 还有 {len(report.current) - 10} 个")

    return "\n".join(out)
