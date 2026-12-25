"""Tcl 命令包装、输出清洗、路径转换、安全引用工具。

核心职责：
- 生成带 catch + sentinel 的包装命令（十六进制编码防注入）
- 清洗 Vivado 输出（去除 Vivado% 提示符、ANSI 序列等）
- Windows 路径 → Tcl 正斜杠路径转换（含特殊字符转义）
- Tcl 字符串安全引用与标识符白名单验证
"""

import re
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

# --------------------------------------------------------------------------- #
#  常量 & 正则
# --------------------------------------------------------------------------- #

# Vivado 提示符正则。必须带 %:"Vivado Synthesis Defaults"、"Vivado v2019.1" 是正常输出。
# 每个提示符只带走后面一个空格,再往后的缩进属于输出内容;只有提示符的行整行去掉。
_VIVADO_PROMPT_RE = re.compile(r"^(?:Vivado% ?)+\n?", re.MULTILINE)
# ANSI 转义序列
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*m")
# Vivado 标识符白名单：字母、数字、下划线、点、冒号、连字符
_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_.:\-]+$")

# 输出截断阈值（字符数）。头尾都留：报错原因、stderr、弹窗说明和仿真日志都附在末尾
MAX_OUTPUT_CHARS = 50_000
_TAIL_OUTPUT_CHARS = 10_000


# --------------------------------------------------------------------------- #
#  TclResult 数据类
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class TclResult:
    """Tcl 命令执行结果。"""
    output: str       # 命令输出文本
    return_code: int  # Tcl return code（0=OK, 1=ERROR）
    is_error: bool    # 是否执行出错

    @property
    def summary(self) -> str:
        """生成适合 MCP 返回的摘要文本，超长输出自动截断。"""
        text = self.output
        if len(text) > MAX_OUTPUT_CHARS:
            head = MAX_OUTPUT_CHARS - _TAIL_OUTPUT_CHARS
            text = (
                text[:head]
                + f"\n\n... [输出已截断，共 {len(text)} 字符，"
                f"中间省略 {len(text) - MAX_OUTPUT_CHARS} 字符，"
                f"显示前 {head} 和最后 {_TAIL_OUTPUT_CHARS} 字符。"
                "建议使用 -file 选项将完整输出写入文件] ...\n\n"
                + text[-_TAIL_OUTPUT_CHARS:]
            )
        if self.is_error:
            return f"[ERROR] (rc={self.return_code})\n{text}"
        return text if text.strip() else "[OK] 命令执行成功（无输出）"


# --------------------------------------------------------------------------- #
#  安全引用 & 验证
# --------------------------------------------------------------------------- #

def validate_identifier(value: str, param_name: str) -> str:
    """白名单验证 Vivado 标识符（run_name / part / fileset 等）。

    仅允许字母、数字、下划线、点、冒号、连字符。
    拒绝任何可能构成 Tcl 注入的字符（空格、分号、括号等）。

    Args:
        value: 待验证的标识符值。
        param_name: 参数名称（用于错误消息）。

    Returns:
        原样返回的合法标识符。

    Raises:
        ValueError: 标识符含非法字符。
    """
    # 用 fullmatch：$ 会放过末尾的换行，拼进 Tcl 后一条命令会断成两条
    if not value or not _SAFE_ID_RE.fullmatch(value):
        raise ValueError(
            f"参数 '{param_name}' 含非法字符: {value!r}。"
            f"仅允许字母、数字、下划线、点、冒号、连字符。"
        )
    return value


def require_command(tcl_command: str) -> None:
    """拒绝空命令。它没有意义，而旧版服务脚本收到空请求会断开连接。"""
    if not tcl_command.strip():
        raise ValueError("Tcl 命令是空的，没有发送给 Vivado。")


def tcl_quote(value: str) -> str:
    """安全引用 Tcl 字符串值，转义所有特殊字符后用双引号包裹。

    转义规则（反斜杠前缀）：
    - ``\\`` → ``\\\\``
    - ``"``  → ``\\"``
    - ``$``  → ``\\$``
    - ``[``  → ``\\[``
    - ``]``  → ``\\]``
    - ``{``  → ``\\{``
    - ``}``  → ``\\}``

    Returns:
        双引号包裹的安全 Tcl 字符串，如 ``"C:/path/to/\\$dir"``。
    """
    # 反斜杠必须最先处理，避免二次转义
    value = value.replace("\\", "\\\\")
    value = value.replace('"', '\\"')
    value = value.replace("$", "\\$")
    value = value.replace("[", "\\[")
    value = value.replace("]", "\\]")
    value = value.replace("{", "\\{")
    value = value.replace("}", "\\}")
    return f'"{value}"'


# --------------------------------------------------------------------------- #
#  哨兵协议
# --------------------------------------------------------------------------- #

def generate_sentinel() -> str:
    """生成唯一的哨兵标记。"""
    return f"VMCP_{uuid.uuid4().hex[:12]}"


def stderr_marker(sentinel: str) -> str:
    """一条命令执行完后写到 stderr 的标记。"""
    return f"<<<{sentinel}_STDERR>>>"


def wrap_command(tcl_command: str, sentinel: str) -> str:
    """将用户 Tcl 命令包装为带 catch + sentinel 的完整命令。

    **安全机制**：先将命令十六进制编码（仅含 ``[0-9a-f]``），Tcl 端
    通过 ``binary format H*`` 解码后 ``uplevel #0`` 执行。
    无论用户命令包含什么字符（不平衡花括号、反斜杠、美元符号等），
    都不可能突破 catch 块。

    为什么用十六进制而非 Base64：Vivado 2019.1 使用 Tcl 8.5，
    ``binary decode base64`` 是 Tcl 8.6 才有的命令，
    而 ``binary format H*`` 在所有 Tcl 版本可用。

    Args:
        tcl_command: 原始 Tcl 命令（可多行）。
        sentinel: 唯一哨兵标记字符串。

    Returns:
        包装后的完整 Tcl 脚本。
    """
    hex_encoded = tcl_command.encode("utf-8").hex()
    # 关键：VMCP_ERR 行必须在 sentinel 之前输出，否则会被下一条命令读取（B1 修复）
    return (
        f'set __cmd [encoding convertfrom utf-8 '
        f'[binary format H* "{hex_encoded}"]]\n'
        f'set __rc [catch {{uplevel #0 $__cmd}} __out __opts]\n'
        # 顶层 return 的返回码是 2，但和 source 文件一样算正常结束；
        # return -code error 的真实结果在 -code 里，仍是错误
        f'if {{$__rc == 2}} {{ set __rc [dict get $__opts -code] }}\n'
        f'if {{$__rc == 0}} {{ puts $__out }}\n'
        f'if {{$__rc != 0}} {{ puts "VMCP_ERR: $__out" }}\n'
        # stderr 是另一条管道，也写一个标记，读取方才知道哪些行属于这条命令
        f'catch {{puts stderr "{stderr_marker(sentinel)}"; flush stderr}}\n'
        f'puts "<<<{sentinel}_RC=$__rc>>>"\n'
        f'flush stdout\n'
    )


def make_sentinel_pattern(sentinel: str) -> re.Pattern:
    """生成匹配哨兵行的正则模式。"""
    return re.compile(rf"<<<{re.escape(sentinel)}_RC=(-?\d+)>>>")


# --------------------------------------------------------------------------- #
#  输出清洗
# --------------------------------------------------------------------------- #

def clean_output(raw: str) -> str:
    """清洗 Vivado 原始输出。

    去除：
    - ANSI 转义序列
    - Vivado% 提示符
    - 多余空行（连续 3+ 空行合并为 2 行）
    - 首尾空白
    """
    text = _ANSI_ESCAPE_RE.sub("", raw)
    text = _VIVADO_PROMPT_RE.sub("", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def decode_vivado_output(raw: bytes) -> str:
    """解码 Vivado 子进程 stdout/stderr 字节流。

    Vivado 在 Windows 中文系统 stdout 默认是系统 ANSI（CP936/GBK），
    `raw.decode("utf-8", errors="replace")` 会让中文输出大面积变成
    `�`（U+FFFD）—— 这是 0.3.18 修复前的乱码根因。

    策略（双层 fallback）：
    1. 先 UTF-8 严格 decode；若成功且**不含 U+FFFD**，直接返回
    2. UTF-8 失败 或 含 U+FFFD → fallback 到系统 ANSI
       - Windows：`mbcs`（系统 code page，中文系统 = CP936）
       - 非 Windows：兜底 `utf-8` with `errors="replace"`
         （Linux/Mac 上 Vivado 一般就是 UTF-8，这条分支几乎不触发）

    Args:
        raw: 原始字节流（Vivado 子进程 stdout/stderr 一行或一段）。

    Returns:
        正确解码的字符串。绝对不会抛 UnicodeDecodeError。
    """
    try:
        text = raw.decode("utf-8")
        if "�" not in text:
            return text
    except UnicodeDecodeError:
        pass
    if sys.platform == "win32":
        try:
            return raw.decode("mbcs")
        except (UnicodeDecodeError, LookupError):
            pass
    return raw.decode("utf-8", errors="replace")


# --------------------------------------------------------------------------- #
#  路径转换
# --------------------------------------------------------------------------- #

def to_tcl_path(windows_path: str) -> str:
    """将文件路径转换为安全的 Tcl 字符串。

    处理步骤：
    1. 反斜杠 → 正斜杠
    2. 使用 ``tcl_quote()`` 转义 ``$``、``[``、``]`` 等 Tcl 特殊字符
       并用双引号包裹

    这样即使路径含空格、美元符号、方括号等字符也能正确解析。
    """
    normalized = windows_path.replace("\\", "/")
    return tcl_quote(normalized)


def to_tcl_script_path(path: Path) -> str:
    """把路径写成带引号的 Tcl 字符串，用于**写进脚本文件**让 Vivado 读取。

    通过会话发送的命令固定按 UTF-8 解码，用 ``to_tcl_path`` 即可；脚本文件不同，
    Windows 上 Vivado 按系统编码读，直接写中文路径会变成乱码而找不到文件，
    所以非 ASCII 字符写成 ``\\uXXXX``（每个 UTF-16 单元一个）。Linux 的文件名就是字节，
    原样写入在任何系统编码下都能还原，不转换。
    """
    quoted = tcl_quote(path.as_posix())
    if sys.platform != "win32":
        return quoted
    units = quoted.encode("utf-16-be", "surrogatepass")
    codes = (int.from_bytes(units[i : i + 2], "big") for i in range(0, len(units), 2))
    return "".join(chr(code) if code < 0x80 else f"\\u{code:04x}" for code in codes)
