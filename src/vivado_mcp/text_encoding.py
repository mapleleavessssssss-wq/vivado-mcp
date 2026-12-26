"""读日志和源文件时判断文字编码。"""

import codecs
import locale
import re
import sys

_PAIR = re.compile(rb"[\x81-\xfe][\x40-\xfe]")


def system_encoding() -> str:
    """系统编码。Windows 上直接问系统:打开 Python 的 UTF-8 模式后,locale 总是回答 utf-8。"""
    if sys.platform == "win32":
        import ctypes

        return f"cp{ctypes.windll.kernel32.GetACP()}"
    return locale.getpreferredencoding(False)


def _looks_chinese(raw: bytes) -> bool:
    """能按 GBK 解码的不一定是中文,例如 cp1252 的 ``ür`` 和 ``öß``。

    汉字的两个字节大多不小于 A1,而且至少要有一个常用汉字(首字节 B0–D7)或中文标点(A1–A3)。
    """
    pairs = _PAIR.findall(raw)
    high = [pair for pair in pairs if min(pair) >= 0xA1]
    common = any(pair[0] <= 0xA3 or 0xB0 <= pair[0] <= 0xD7 for pair in high)
    return common and 2 * len(high) > len(pairs)


def decode_text(raw: bytes, *, cut_start: bool = False, cut_end: bool = False) -> str:
    """依次按 UTF-8、系统编码、GBK 解码,都不对时用替换字符,不抛异常。

    ``cut_start``、``cut_end`` 表示开头、末尾可能只有半个字,这半个字会丢掉。
    """
    if raw.isascii():  # 日志可能有几百万行,绝大多数是纯英文
        return raw.decode("ascii")
    system = system_encoding()
    # 英文 Windows 的 cp1252 几乎什么字节都能解出来,放在 GBK 前面会把中文变成乱码
    encodings = [system, "gbk"] if "中".encode(system, "ignore") else ["gbk"]
    for encoding in ("utf-8-sig", *encodings):
        for skip in range(4 if cut_start else 1):
            part = raw[skip:]
            if encoding == "gbk" != system and not _looks_chinese(part):
                continue
            try:
                return codecs.getincrementaldecoder(encoding)().decode(part, final=not cut_end)
            except UnicodeDecodeError:
                continue
    if b"\n" in raw:  # 混着几种编码,或者有损坏的字节:不能让一行影响别的行
        return decode_log(raw, cut_start=cut_start, cut_end=cut_end)
    return raw.decode(system, errors="replace")


def decode_log(raw: bytes, *, cut_start: bool = False, cut_end: bool = False) -> str:
    """一行一行判断编码。源文件的编码不同时,日志里会混着几种。"""
    lines = raw.split(b"\n")
    last = len(lines) - 1
    return "\n".join(
        decode_text(line, cut_start=cut_start and n == 0, cut_end=cut_end and n == last)
        for n, line in enumerate(lines)
    )
