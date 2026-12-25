"""Vivado 路径检测与全局配置。

检测优先级：
1. VIVADO_PATH 环境变量
2. 系统 PATH 中的 vivado / vivado.bat
3. 平台相关的默认安装路径（取最新版本）
"""

import glob
import logging
import os
import shutil
import sys
from pathlib import Path

logger = logging.getLogger(__name__)


def _default_install_globs() -> list[str]:
    """根据当前平台返回 Vivado 默认安装搜索路径。

    安装目录有两种布局：2024.x 及更早是 ``Vivado/<版本>/bin``，2025.x 起是
    ``<版本>/Vivado/bin``（默认根目录改为 ``AMDDesignTools``）。旧布局排在前面，
    两种布局并存时，原来选中的版本不变。
    """
    if sys.platform == "win32":
        return [
            "D:/Xilinx/Vivado/*/bin/vivado.bat",
            "C:/Xilinx/Vivado/*/bin/vivado.bat",
            "D:/AMDDesignTools/*/Vivado/bin/vivado.bat",
            "C:/AMDDesignTools/*/Vivado/bin/vivado.bat",
            "D:/Xilinx/*/Vivado/bin/vivado.bat",
            "C:/Xilinx/*/Vivado/bin/vivado.bat",
        ]
    else:
        # Linux / macOS
        return [
            "/tools/Xilinx/Vivado/*/bin/vivado",
            "/opt/Xilinx/Vivado/*/bin/vivado",
            "/opt/xilinx/Vivado/*/bin/vivado",
            os.path.expanduser("~/Xilinx/Vivado/*/bin/vivado"),
            "/tools/AMDDesignTools/*/Vivado/bin/vivado",
            "/opt/AMDDesignTools/*/Vivado/bin/vivado",
            os.path.expanduser("~/AMDDesignTools/*/Vivado/bin/vivado"),
            "/tools/Xilinx/*/Vivado/bin/vivado",
            "/opt/Xilinx/*/Vivado/bin/vivado",
            os.path.expanduser("~/Xilinx/*/Vivado/bin/vivado"),
        ]


def normalize_path(path: str) -> str:
    """将 Windows 反斜杠路径转换为正斜杠（Tcl 兼容）。"""
    return path.replace("\\", "/")


def executable_from_setting(value: str) -> str | None:
    """用户给的路径（``VIVADO_PATH`` 或 ``vivado_path``）可以写可执行文件、安装目录或 bin 目录。

    cmd 里 ``set VIVADO_PATH="D:/..."`` 会把引号一起存进去，这里去掉。
    """
    path = value.strip().strip('"').strip()
    name = "vivado.bat" if sys.platform == "win32" else "vivado"
    for candidate in (path, os.path.join(path, name), os.path.join(path, "bin", name)):
        if os.path.isfile(candidate):
            return candidate
    return None


def find_installed_vivado() -> str | None:
    """不看 ``VIVADO_PATH``，只在 PATH 和默认安装目录里找；找不到返回 ``None``。"""
    which = shutil.which("vivado") or shutil.which("vivado.bat")
    if which:
        return normalize_path(which)

    # 平台相关的默认安装目录（取版本号最大的）
    for pattern in _default_install_globs():
        matches = sorted(glob.glob(pattern), reverse=True)
        if matches:
            return normalize_path(matches[0])
    return None


def find_vivado(vivado_path: str | None = None) -> str:
    """查找 Vivado 可执行文件路径。

    Args:
        vivado_path: 显式指定的路径，优先级最高。

    Returns:
        Vivado 可执行文件的完整路径（正斜杠格式）。

    Raises:
        FileNotFoundError: 未找到任何 Vivado 安装。
    """
    # 1. 显式传入
    if vivado_path and os.path.isfile(vivado_path):
        return normalize_path(vivado_path)

    # 2. 环境变量 VIVADO_PATH
    env_path = os.environ.get("VIVADO_PATH")
    if env_path:
        executable = executable_from_setting(env_path)
        if executable:
            return normalize_path(executable)
        logger.warning("VIVADO_PATH 指向的文件不存在，改用自动查找的版本: %s", env_path)

    # 3. 系统 PATH 和默认安装目录
    installed = find_installed_vivado()
    if installed:
        return installed

    raise FileNotFoundError(
        "未找到 Vivado 安装。请设置 VIVADO_PATH 环境变量，"
        "或确保 vivado 可执行文件在系统 PATH 中。"
    )


def vivado_not_found_message(tried: str = "") -> str:
    """找不到 Vivado 时给用户看的说明：试过哪个路径、接下来怎么做。"""
    env_path = os.environ.get("VIVADO_PATH")
    if tried:
        reason = f"找不到 Vivado：{tried} 这个文件不存在。"
    elif env_path:
        reason = (
            f"找不到 Vivado：VIVADO_PATH 设的是 {env_path}，这个文件不存在；"
            "默认安装目录里也没有找到。"
        )
    else:
        reason = "找不到 Vivado：没有设置 VIVADO_PATH，默认安装目录里也没有找到。"
    name = "vivado.bat" if sys.platform == "win32" else "vivado"
    return (
        f"{reason}\n两种办法选一种：\n"
        f"1. 在终端运行 vivado-mcp doctor --fix <{name} 的完整路径>，然后重启 AI 助手。\n"
        "2. 这次先在 start_session 里传 vivado_path。\n"
        "路径示例：Windows 写 D:/Xilinx/Vivado/2019.1/bin/vivado.bat，"
        "Linux 写 /tools/Xilinx/Vivado/2019.1/bin/vivado。"
    )


def executable_is_missing(vivado_path: str, error: OSError) -> bool:
    """启动失败是不是因为路径不对:文件不存在,或者写成了目录。"""
    if os.path.isfile(vivado_path):
        return False
    return isinstance(error, FileNotFoundError) or os.path.isdir(vivado_path)


def spawn_error_message(vivado_path: str, error: OSError) -> str:
    """启动 Vivado 进程失败时的说明。"""
    if executable_is_missing(vivado_path, error):
        return vivado_not_found_message(vivado_path)
    return f"无法运行 {vivado_path}：{error}。运行 vivado-mcp doctor 可以检查安装。"


def _is_version_dir(name: str) -> bool:
    """目录名是否像 Vivado 版本号（格式 20xx.x）。"""
    return name[:2] == "20" and "." in name


def get_vivado_version(vivado_path: str) -> str:
    """从路径中提取 Vivado 版本号（如 '2019.1'）。

    同时支持 ``Vivado/<版本>/bin`` 和 2025.x 起的 ``<版本>/Vivado/bin``。
    """
    parts = Path(vivado_path).parts
    for i, part in enumerate(parts):
        if part.lower() != "vivado":
            continue
        if i + 1 < len(parts) and _is_version_dir(parts[i + 1]):
            return parts[i + 1]
        if i > 0 and _is_version_dir(parts[i - 1]):
            return parts[i - 1]
    return "unknown"
