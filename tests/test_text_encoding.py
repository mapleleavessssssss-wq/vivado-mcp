"""decode_text:中文日志在各种系统语言下都能读懂,西欧文字也不会变成汉字。"""

import pytest

from vivado_mcp import text_encoding
from vivado_mcp.text_encoding import decode_text
from vivado_mcp.vivado.gui_session import _decode_log_bytes, _read_log_delta
from vivado_mcp.vivado.tcl_utils import decode_vivado_output


@pytest.fixture(params=["utf-8", "cp936", "cp1252"])
def system(request, monkeypatch):
    monkeypatch.setattr(text_encoding, "system_encoding", lambda: request.param)
    return request.param


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "gbk"])
def test_chinese_is_readable(system, encoding):
    raw = "ERROR: 无法打开 D:/项目/顶层.v".encode(encoding)
    assert decode_text(raw) == "ERROR: 无法打开 D:/项目/顶层.v"


def test_vivado_output_and_logs(system):
    """Vivado 的输出和启动日志也走同一套规则。"""
    raw = "ERROR: 无法加载源文件\n".encode("gbk")
    assert decode_vivado_output(raw) == "ERROR: 无法加载源文件\n"
    assert _decode_log_bytes(raw, False) == "ERROR: 无法加载源文件\n"


def test_mixed_encodings_in_one_log(system):
    """启动日志里可能一行是 UTF-8、一行是 GBK,能读的行不能跟着变成乱码。"""
    raw = "第一行\n".encode() + "第二行\r\n".encode("gbk") + "双数\n".encode() + b"\xff\n"
    for text in (decode_vivado_output(raw), _decode_log_bytes(raw, False)):
        assert text.startswith("第一行\n第二行\r\n双数\n")


def test_short_new_log_line_is_kept(system, tmp_path):
    """新增内容从整行开始,第一个字不能当成半个字丢掉。"""
    path = tmp_path / "vivado.log"
    path.write_bytes(b"old\n" + "测\n完成\n".encode("gbk"))
    assert _read_log_delta(path, 4, 1000)[0] == "测\n完成"


@pytest.mark.parametrize("text", [
    "C:/Users/Müller/tb.v", "Prüfung für café", "“done”", "Größe", "simulação", "créée",
])
def test_western_text_is_not_turned_into_chinese(monkeypatch, text):
    """``ür`` 这样的两个字节碰巧也是合法的 GBK。"""
    monkeypatch.setattr(text_encoding, "system_encoding", lambda: "cp1252")
    assert decode_text(text.encode("cp1252")) == text


@pytest.mark.parametrize("encoding", ["utf-8", "gbk"])
def test_cut_characters_do_not_change_the_encoding(system, encoding):
    raw = "中文日志 done 结束".encode(encoding)
    text = decode_text(raw[1:-1], cut_start=True, cut_end=True)
    assert text.endswith("志 done 结")


def test_damaged_bytes_never_raise(system):
    assert "ok" in decode_text(b"\xff\xfe ok")
    assert decode_text(b"") == ""


def test_system_encoding_is_known():
    assert "a".encode(text_encoding.system_encoding()) == b"a"
