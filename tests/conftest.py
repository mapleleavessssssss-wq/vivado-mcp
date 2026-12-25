"""测试 fixtures：mock Vivado 进程、会话管理器等。"""

import logging
import os
import sys
import tempfile

import pytest

from vivado_mcp.vivado.session_manager import SessionManager

# 测试不联网,测试启动的子进程也会继承这个设置
os.environ["VIVADO_MCP_UPDATE_CHECK"] = "0"


def _init_tcl_without_std_channels() -> None:
    """让本进程里的 Tcl 不记录标准输入输出,必须在创建第一个解释器之前调用。

    有些测试用 Python 自带的 Tcl 执行脚本。Tcl 会缓存标准输入输出的句柄,而 pytest 接管输出时
    会不断换掉它们。Windows 会把旧句柄的编号分给新打开的文件,Tcl 发现编号重复就拒绝打开,
    于是偶尔报“couldn't read file ...: No error”。
    """
    try:
        import tkinter
    except ImportError:  # 没有 tkinter 的环境里,相关测试会自己跳过
        return
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetStdHandle.restype = ctypes.c_void_p
    kernel32.SetStdHandle.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
    std_ids = [2**32 - n for n in (10, 11, 12)]
    saved = [kernel32.GetStdHandle(ctypes.c_uint32(i)) for i in std_ids]
    try:
        for i in std_ids:
            kernel32.SetStdHandle(i, None)
        tkinter.Tcl().eval("file channels")
    finally:
        for i, handle in zip(std_ids, saved, strict=True):
            kernel32.SetStdHandle(i, handle)


if sys.platform == "win32":
    _init_tcl_without_std_channels()


def _keep_tcl_interpreters() -> None:
    """测试创建的 Tcl 解释器一直保留到进程结束。

    解释器只能在创建它的线程里释放。它被循环引用时要等垃圾回收,而回收可能发生在
    别的测试启动的线程里,那时 Tcl 会直接中止整个进程。
    """
    try:
        import tkinter
    except ImportError:
        return
    create, kept = tkinter.Tcl, []

    def tcl(*args, **kwargs):
        interp = create(*args, **kwargs)
        kept.append(interp)
        return interp

    tkinter.Tcl = tcl


_keep_tcl_interpreters()


@pytest.fixture(scope="session")
def _isolated_tempdir(tmp_path_factory):
    try:
        return tmp_path_factory.mktemp("session_tempdir")
    except OSError as exc:
        # 不让与 tmp_path 无关的测试也跟着报错;它们照旧使用系统临时目录。
        logging.getLogger(__name__).warning("无法创建隔离的临时目录: %s", exc)
        return None


@pytest.fixture(autouse=True)
def _no_real_tempdir(monkeypatch, _isolated_tempdir):
    """GuiSession spawn 会建工作目录和临时脚本,测试不能写到真实 %TEMP%。"""
    if _isolated_tempdir is not None:
        monkeypatch.setattr(tempfile, "tempdir", str(_isolated_tempdir))


@pytest.fixture
def session_manager() -> SessionManager:
    """创建一个不连接实际 Vivado 的 SessionManager 实例。"""
    return SessionManager(vivado_path="/fake/vivado")
