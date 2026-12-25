"""ip_status_parser 单元测试。"""

from pathlib import Path

import pytest

from vivado_mcp.analysis.ip_status_parser import (
    format_ip_status_report,
    parse_ip_status,
)

# Vivado 2019.1 典型输出(对齐列)
SAMPLE_MIXED = """\
INFO: [IP_Flow 19-5107] No upgrade source is specified, using latest version
Time (s): cpu = 00:00:01

IP STATUS
---------

IP                     Status                       Lock Status
-------------------------------------------------------------------
axi_gpio_0             IP upgrade is required       Unlocked
axi_bram_ctrl_0        Current                      Unlocked
fifo_generator_0       Major changes from prior     Locked
clk_wiz_0              Current                      Unlocked
"""

SAMPLE_ALL_CURRENT = """\
IP STATUS
---------
IP                 Status      Lock Status
-------------------------------------------
foo_0              Current     Unlocked
bar_1              Current     Unlocked
"""

SAMPLE_NO_IP = """\
ERROR: [Vivado 12-3645] There are no IP instances
"""


def test_parses_mixed_statuses():
    rep = parse_ip_status(SAMPLE_MIXED)
    assert len(rep.ips) == 4
    names = [ip.name for ip in rep.ips]
    assert "axi_gpio_0" in names
    assert "clk_wiz_0" in names


def test_detects_upgrade_required():
    rep = parse_ip_status(SAMPLE_MIXED)
    upgrade_names = {ip.name for ip in rep.need_upgrade}
    assert "axi_gpio_0" in upgrade_names
    assert "fifo_generator_0" in upgrade_names
    assert "axi_bram_ctrl_0" not in upgrade_names  # Current


def test_detects_locked():
    rep = parse_ip_status(SAMPLE_MIXED)
    locked_names = {ip.name for ip in rep.locked}
    assert locked_names == {"fifo_generator_0"}  # Unlocked 不算锁定


def test_all_current_has_empty_upgrade_list():
    rep = parse_ip_status(SAMPLE_ALL_CURRENT)
    assert len(rep.need_upgrade) == 0
    assert len(rep.current) == 2


def test_no_header_returns_empty():
    rep = parse_ip_status(SAMPLE_NO_IP)
    assert len(rep.ips) == 0


def test_format_mentions_upgrade_count():
    rep = parse_ip_status(SAMPLE_MIXED)
    text = format_ip_status_report(rep)
    assert "升级" in text
    assert "axi_gpio_0" in text
    assert "upgrade_ip" in text  # 升级建议里


def test_format_all_current_says_up_to_date():
    rep = parse_ip_status(SAMPLE_ALL_CURRENT)
    text = format_ip_status_report(rep)
    assert "最新" in text


def test_empty_report_graceful():
    rep = parse_ip_status("")
    text = format_ip_status_report(rep)
    assert "无 IP" in text or "未能解析" in text


# ====================================================================== #
#  真实 report_ip_status 表格
# ====================================================================== #
#
# 版式来源:AMD 社区帖 0D52E00006iHkKLSA0("IPs in this design are locked" error)
# 贴出的 Vivado 2014.1 原始输出,主机名已去掉,原帖只贴了 13 行中的 1 行。
# 状态名来源:UG896 "Reporting IP Status" 的过滤项(Major / Minor / Revision /
# Part change、Up-to-date、Other)。列名来源:UG835 report_ip_status。

_REAL_TABLE = (
    Path(__file__).parents[1] / "fixtures" / "ip_status_2014_1.txt"
).read_text(encoding="utf-8")

_REAL_STATUS = "| IP board change. IP part change. | Retarget IP.   |"


def _real_table_with_status(status: str) -> str:
    return _REAL_TABLE.replace(_REAL_STATUS, f"| {status:<32} | Retarget IP.   |")


def test_real_table_yields_one_ip_not_title_and_header_rows():
    """"IP Status Summary" 是标题不是表头,表头/续行也不是 IP。"""
    rep = parse_ip_status(_REAL_TABLE)
    assert [ip.name for ip in rep.ips] == ["mb_ex_1_iomodule_0_0"]
    assert rep.ips[0].status == "IP board change. IP part change."
    assert rep.ips[0].recommendation == "Retarget IP."


def test_real_table_with_part_change_is_not_up_to_date():
    text = format_ip_status_report(parse_ip_status(_REAL_TABLE))
    assert "全部最新" not in text
    assert "mb_ex_1_iomodule_0_0" in text
    assert "Retarget IP." in text


def test_real_table_up_to_date_status():
    rep = parse_ip_status(_real_table_with_status("Up-to-date"))
    assert [ip.name for ip in rep.current] == ["mb_ex_1_iomodule_0_0"]
    assert "全部最新" in format_ip_status_report(rep)


@pytest.mark.parametrize("status", [
    "IP revision change", "IP definition not found", "Up-to-date. IP part change.",
])
def test_only_explicit_up_to_date_counts_as_latest(status):
    """认不出的状态不能算最新(UG896 的 Other 类含"找不到 IP 定义"等)。"""
    rep = parse_ip_status(_real_table_with_status(status))
    assert rep.current == []
    assert "全部最新" not in format_ip_status_report(rep)


def test_ip_status_and_lock_status_columns_located_by_header():
    """UG835 2024.1 的列名是 IP Status / Lock Status,位置与 2014.1 不同。"""
    raw = """\
+---------------+------------+---------------------+-------------+
| Instance Name | IP Status  | Recommendation      | Lock Status |
+---------------+------------+---------------------+-------------+
| fifo_0        | Up-to-date | No changes required | Locked      |
| fifo_1        | Up-to-date | No changes required | Unlocked    |
+---------------+------------+---------------------+-------------+
"""
    rep = parse_ip_status(raw)
    assert [ip.name for ip in rep.ips] == ["fifo_0", "fifo_1"]
    assert [ip.name for ip in rep.locked] == ["fifo_0"]


def test_locked_advice_points_to_the_reason():
    """锁定多半是版本旧,应当升级;IS_LOCKED 不该直接改。"""
    text = format_ip_status_report(parse_ip_status(SAMPLE_MIXED))
    assert "set_property IS_LOCKED" not in text
    assert "report_ip_status" in text and "upgrade_ip" in text
