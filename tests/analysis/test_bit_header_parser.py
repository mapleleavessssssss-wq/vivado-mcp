""".bit 比特流头部解析器测试。

覆盖核心解析（对合成 fixture 断言字段）、降级路径（缺段）、
边界（文件不存在 / 空 / 截断 / 大文件 / 非 .bit）。
"""

from __future__ import annotations

import hashlib
import struct
import tracemalloc
from pathlib import Path

import pytest

from vivado_mcp.analysis.bit_header_parser import (
    BitHeader,
    format_bit,
    parse_bit,
)

_FIXTURES = Path(__file__).parent.parent / "fixtures"
_SAMPLE = _FIXTURES / "sample_header.bit"

# 前导魔数
_INTRO = b"\x00\x09" + b"\x0f\xf0\x0f\xf0\x0f\xf0\x0f\xf0\x00"
_KEY_A_INTRO = b"\x00\x01\x61"


def _section(key: str, content: str) -> bytes:
    """构造 [key(1B)][2B 大端长度][内容\\x00] 段。"""
    body = content.encode("latin-1") + b"\x00"
    return key.encode("latin-1") + struct.pack(">H", len(body)) + body


def _build_bit(
    design: str = "sample_top;COMPRESS=TRUE;UserID=0XFFFFFFFF;Version=2019.1",
    part: str = "7k325tffg900",
    date: str = "2026/06/15",
    time: str = "12:00:00",
    payload_len: int = 64,
    include_b: bool = True,
    include_c: bool = True,
    include_d: bool = True,
    include_e: bool = True,
) -> bytes:
    """合成一个忠于已验 schema 的 .bit 头部字节串（可选裁掉某些段）。"""
    out = bytearray()
    out += _INTRO
    # 'a' 段：引导 + 2B 长度 + 设计名串
    out += _KEY_A_INTRO
    a_body = design.encode("latin-1") + b"\x00"
    out += struct.pack(">H", len(a_body)) + a_body
    if include_b:
        out += _section("b", part)
    if include_c:
        out += _section("c", date)
    if include_d:
        out += _section("d", time)
    if include_e:
        out += b"e" + struct.pack(">I", payload_len)
        out += b"\xff\xff\xff\xff\xaa\x99\x55\x66" + b"\x00" * max(0, payload_len - 8)
    return bytes(out)


# ====================================================================== #
#  核心解析
# ====================================================================== #


class TestParseBitCore:
    """对合成 fixture 与就地构造样本断言字段。"""

    def test_parse_sample_fixture(self):
        """解析仓库内 fixture，验证全部字段。"""
        r = parse_bit(str(_SAMPLE))
        assert isinstance(r, BitHeader)
        assert r.design == "sample_top;COMPRESS=TRUE;UserID=0XFFFFFFFF;Version=2019.1"
        assert r.part_raw == "7k325tffg900"
        assert r.part_normalized == "xc7k325tffg900"
        assert r.date == "2026/06/15"
        assert r.time == "12:00:00"
        assert r.bitstream_size == 64

    def test_part_normalization(self, tmp_path):
        """关键坑：part_raw 去 xc 前缀，part_normalized 补回 xc。"""
        bit = tmp_path / "p.bit"
        bit.write_bytes(_build_bit(part="7k325tffg900"))
        r = parse_bit(str(bit))
        assert r.part_raw == "7k325tffg900"          # 原样（无 xc，无速度等级）
        assert r.part_normalized == "xc7k325tffg900"  # 补回 xc 前缀

    def test_sha256_matches_whole_file(self, tmp_path):
        """SHA256 应是整个文件（含 payload）的摘要，而非仅头部。"""
        raw = _build_bit()
        bit = tmp_path / "s.bit"
        bit.write_bytes(raw)
        r = parse_bit(str(bit))
        assert r.sha256 == hashlib.sha256(raw).hexdigest()
        assert r.file_size == len(raw)

    def test_to_dict_structure(self):
        """to_dict 输出包含全部字段且可序列化。"""
        r = parse_bit(str(_SAMPLE))
        d = r.to_dict()
        for key in (
            "file_path", "design", "part_raw", "part_normalized",
            "date", "time", "bitstream_size", "file_size", "sha256",
        ):
            assert key in d
        assert d["part_normalized"] == "xc7k325tffg900"

    def test_format_bit_contains_key_fields(self):
        """中文摘要应包含 part / date / time / sha256 等关键字段。"""
        r = parse_bit(str(_SAMPLE))
        text = format_bit(r)
        assert "7k325tffg900" in text
        assert "xc7k325tffg900" in text
        assert "2026/06/15" in text
        assert "12:00:00" in text
        assert r.sha256 in text

    def test_part_already_normalized_not_doubled(self, tmp_path):
        """part 已含 xc 前缀时不重复添加。"""
        bit = tmp_path / "pre.bit"
        bit.write_bytes(_build_bit(part="xc7k325tffg900"))
        r = parse_bit(str(bit))
        assert r.part_normalized == "xc7k325tffg900"


# ====================================================================== #
#  降级路径（缺段）
# ====================================================================== #


class TestParseBitDegraded:
    """部分段缺失时优雅降级，不抛异常。"""

    def test_missing_e_section(self, tmp_path):
        """缺 'e' 段时 bitstream_size 为 0，其余字段正常。"""
        bit = tmp_path / "no_e.bit"
        bit.write_bytes(_build_bit(include_e=False))
        r = parse_bit(str(bit))
        assert r.part_raw == "7k325tffg900"
        assert r.bitstream_size == 0

    def test_missing_date_time(self, tmp_path):
        """缺 'c'/'d' 段时 date/time 为空串，仍能读到 part。"""
        bit = tmp_path / "no_cd.bit"
        bit.write_bytes(_build_bit(include_c=False, include_d=False))
        r = parse_bit(str(bit))
        assert r.part_raw == "7k325tffg900"
        assert r.date == ""
        assert r.time == ""

    def test_only_design_and_part(self, tmp_path):
        """仅有 'a' 和 'b' 段时其余为空/0。"""
        bit = tmp_path / "min.bit"
        bit.write_bytes(_build_bit(include_c=False, include_d=False, include_e=False))
        r = parse_bit(str(bit))
        assert r.design.startswith("sample_top")
        assert r.part_raw == "7k325tffg900"
        assert r.date == ""
        assert r.time == ""
        assert r.bitstream_size == 0


# ====================================================================== #
#  边界与错误
# ====================================================================== #


class TestParseBitErrors:
    """边界条件与非法输入。"""

    def test_file_not_found(self, tmp_path):
        """文件不存在抛 FileNotFoundError。"""
        missing = tmp_path / "nope.bit"
        with pytest.raises(FileNotFoundError):
            parse_bit(str(missing))

    def test_empty_file(self, tmp_path):
        """空文件抛 ValueError（过短）。"""
        empty = tmp_path / "empty.bit"
        empty.write_bytes(b"")
        with pytest.raises(ValueError):
            parse_bit(str(empty))

    def test_truncated_before_magic(self, tmp_path):
        """前导未读完即截断，抛 ValueError。"""
        trunc = tmp_path / "trunc.bit"
        trunc.write_bytes(_INTRO[:5])
        with pytest.raises(ValueError):
            parse_bit(str(trunc))

    def test_truncated_mid_section(self, tmp_path):
        """段长度声明越界（内容被截断），抛 ValueError。"""
        # 前导 + a 引导 + 声明 a 长度=100 但只给 4 字节内容
        raw = _INTRO + _KEY_A_INTRO + struct.pack(">H", 100) + b"abcd"
        trunc = tmp_path / "midtrunc.bit"
        trunc.write_bytes(raw)
        with pytest.raises(ValueError):
            parse_bit(str(trunc))

    def test_not_a_bit_no_magic(self, tmp_path):
        """无 0F F0 前导（非 .bit）抛 ValueError。"""
        notbit = tmp_path / "fake.bit"
        notbit.write_bytes(b"\x00\x09" + b"\x12\x34" * 8)
        with pytest.raises(ValueError, match="0F F0|前导"):
            parse_bit(str(notbit))

    def test_missing_a_intro(self, tmp_path):
        """前导正确但缺 'a' 段引导（00 01 61），抛 ValueError。"""
        raw = _INTRO + b"\x00\x02\x61\x62"  # 引导处不是 00 01 61
        bad = tmp_path / "no_a.bit"
        bad.write_bytes(raw)
        with pytest.raises(ValueError, match="'a' 段引导"):
            parse_bit(str(bad))

    def test_large_non_bit_rejected_by_magic(self, tmp_path):
        """大文件不是 .bit 时按前导报错，不再受 10MB 限制。"""
        big = tmp_path / "huge.bit"
        big.write_bytes(b"\x00" * (10 * 1024 * 1024 + 1))
        with pytest.raises(ValueError, match="前导"):
            parse_bit(str(big))


def test_large_bitstream_uses_bounded_memory(tmp_path):
    """未压缩的 7K325T 比特流约 11MB,UltraScale+ 更大;内存占用不能随文件增长。"""
    raw = _build_bit(payload_len=24 * 1024 * 1024)
    bit = tmp_path / "k7.bit"
    bit.write_bytes(raw)
    expected = (len(raw), hashlib.sha256(raw).hexdigest())
    del raw
    tracemalloc.start()
    try:
        r = parse_bit(str(bit))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert r.part_raw == "7k325tffg900"
    assert r.bitstream_size == 24 * 1024 * 1024
    assert (r.file_size, r.sha256) == expected
    assert peak < 4 * 1024 * 1024


def test_longest_possible_header(tmp_path):
    """四个段都取 2 字节长度字段的最大值时,头部仍要完整读到。"""
    text = "x" * 65534  # 加上结尾 NUL 正好 65535
    bit = tmp_path / "long.bit"
    bit.write_bytes(_build_bit(design=text, part=text, date=text, time=text))
    r = parse_bit(str(bit))
    assert (r.design, r.part_raw, r.date, r.time) == (text, text, text, text)
    assert r.bitstream_size == 64


# ====================================================================== #
#  截断的文件必须说明不完整
# ====================================================================== #


class TestTruncatedBit:
    """复制或下载中断的 .bit 不能看起来像正常结果。"""

    def test_missing_part_is_error(self, tmp_path):
        """在器件段之前截断:防错板比对没有依据,不能返回空器件名。"""
        raw = _build_bit()
        bit = tmp_path / "t.bit"
        bit.write_bytes(raw[:raw.index(b"b\x00\x0d")])
        with pytest.raises(ValueError, match="器件"):
            parse_bit(str(bit))

    def test_incomplete_payload_warns(self, tmp_path):
        """payload 少于 'e' 段声明的长度:字段照常返回,同时说明缺多少。"""
        bit = tmp_path / "t.bit"
        bit.write_bytes(_build_bit(payload_len=64)[:-24])
        r = parse_bit(str(bit))
        assert r.part_raw == "7k325tffg900"
        assert len(r.warnings) == 1
        assert "64" in r.warnings[0] and "40" in r.warnings[0]
        assert r.to_dict()["warnings"] == list(r.warnings)
        text = format_bit(r)
        assert text.splitlines()[1].startswith("[WARN]")
        assert "不完整" in text

    def test_header_cut_after_part_warns(self, tmp_path):
        """在日期段之前截断:缺少的段要列出来。"""
        raw = _build_bit(include_c=False, include_d=False, include_e=False)
        bit = tmp_path / "t.bit"
        bit.write_bytes(raw)
        r = parse_bit(str(bit))
        assert len(r.warnings) == 1
        for name in ("日期", "时间", "比特流长度"):
            assert name in r.warnings[0]
        assert "构建日期: (缺失)" in format_bit(r)

    def test_complete_file_has_no_warning(self):
        r = parse_bit(str(_SAMPLE))
        assert r.warnings == ()
        assert "[WARN]" not in format_bit(r)
