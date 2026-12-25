"""GUI 服务脚本 vivado_mcp_server.tcl:用 Python 自带的 Tcl 真正加载并通过 socket 收发。"""

import json
import socket
import struct
import time
from pathlib import Path

import pytest

tkinter = pytest.importorskip("tkinter")

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "vivado_mcp_server.tcl"


class Server:
    def __init__(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.tcl = tkinter.Tcl()
        # 脚本启动时会往标准输出打印,而 Windows 上测试用的 Tcl 没有这个通道(见 conftest.py)
        self.tcl.eval(
            "rename puts __real_puts; proc puts args {"
            "if {[llength $args] > 1 && [lindex $args 0] ne {stdout}} {eval __real_puts $args}}"
        )
        self.tcl.eval(f"set ::VMCP_PORT_PREF {self.port}")
        self.tcl.eval("source -encoding utf-8 {%s}" % SCRIPT.as_posix())
        self.clients = []

    def connect(self) -> socket.socket:
        c = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        self.clients.append(c)
        self.pump(5)
        return c

    def pump(self, rounds: int = 20) -> None:
        for _ in range(rounds):
            self.tcl.eval("after 2; update")

    def reply(self, client: socket.socket) -> dict:
        size = struct.unpack(">I", self._read(client, 4))[0]
        return json.loads(self._read(client, size).decode("utf-8"))

    def _read(self, client: socket.socket, size: int) -> bytes:
        """收满 size 字节。服务端也在本线程里,没有数据时要先让它处理事件。"""
        data = b""
        client.settimeout(0.01)
        deadline = time.monotonic() + 5
        while len(data) < size:
            self.tcl.eval("update")
            try:
                chunk = client.recv(size - len(data))
            except TimeoutError:
                assert time.monotonic() < deadline, "5 秒内没有收到应答"
                continue
            assert chunk, "连接提前关闭"
            data += chunk
        return data

    def run(self, client: socket.socket, command: str) -> dict:
        send(client, command)
        return self.reply(client)

    def close(self) -> None:
        for c in self.clients:
            c.close()
        self.tcl.eval("catch {close $::vmcp::server_sock}")


def send(client: socket.socket, command: str) -> None:
    data = command.encode("utf-8")
    client.sendall(struct.pack(">I", len(data)) + data)


@pytest.fixture
def server():
    s = Server()
    yield s
    s.close()


def test_returns_output_and_value(server):
    c = server.connect()
    assert server.run(c, "puts 你好; expr 1+1") == {"rc": 0, "output": "你好\n2"}


def test_failed_file_write_is_reported(server, tmp_path):
    """写不进文件时必须报错。以前返回成功,文件里却什么都没有。"""
    f = tmp_path / "a.txt"
    f.write_text("old", encoding="utf-8")
    c = server.connect()
    r = server.run(c, f"set f [open {{{f.as_posix()}}} r]; puts $f new")
    assert r["rc"] == 1
    assert "wasn't opened for writing" in r["output"]
    # 出错后 puts 要恢复原样,后面的命令照常
    assert server.run(c, "close $f; puts ok") == {"rc": 0, "output": "ok\n"}


def test_file_write_still_works(server, tmp_path):
    f = tmp_path / "out.txt"
    c = server.connect()
    cmd = f"set f [open {{{f.as_posix()}}} w]; puts $f one; puts -nonewline $f two; close $f"
    assert server.run(c, cmd) == {"rc": 0, "output": ""}
    assert f.read_text(encoding="utf-8") == "one\ntwo"


def test_missing_stderr_does_not_fail_the_command(server):
    c = server.connect()
    server.tcl.eval("catch {close stderr}")
    assert server.run(c, "puts stderr warn; puts done") == {"rc": 0, "output": "done\n"}


def test_request_arriving_during_update_is_answered_afterwards(server):
    """命令里的 update 会让另一个连接的请求插进来:两边的输出都不能丢,也不能串。"""
    a, b = server.connect(), server.connect()
    server.tcl.createcommand("other_client_sends", lambda: send(b, "puts from_b"))
    send(a, "puts before; other_client_sends; after 20; update; puts after")
    assert server.reply(a) == {"rc": 0, "output": "before\nafter\n"}
    assert server.reply(b) == {"rc": 0, "output": "from_b\n"}
    # 两个连接之后都还能用
    assert server.run(a, "puts a2")["output"] == "a2\n"
    assert server.run(b, "puts b2")["output"] == "b2\n"


def test_client_leaving_while_waiting_does_not_break_the_server(server):
    a, b = server.connect(), server.connect()

    def _send_and_leave():
        send(b, "puts from_b")
        b.close()

    server.tcl.createcommand("other_client_leaves", _send_and_leave)
    send(a, "puts before; other_client_leaves; after 20; update; puts after")
    assert server.reply(a) == {"rc": 0, "output": "before\nafter\n"}
    assert server.run(a, "puts still_here")["output"] == "still_here\n"


def test_empty_command_keeps_the_connection(server):
    """空命令以前被当成连接异常而断开,MCP 会误以为 Vivado 退出了。"""
    c = server.connect()
    r = server.run(c, "")
    assert r["rc"] == 1 and "empty command" in r["output"]
    assert server.run(c, "puts ok") == {"rc": 0, "output": "ok\n"}


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("puts before; if {1} { return }; puts never", {"rc": 0, "output": "before\n"}),
        ("return done", {"rc": 0, "output": "done"}),
        ("return -code error boom", {"rc": 1, "output": "boom"}),
        ("break", {"rc": 3, "output": ""}),
    ],
    ids=["return", "value", "error", "break"],
)
def test_top_level_return_is_not_an_error(server, command, expected):
    """和 source 一个文件一样:return 是正常结束,return -code error 才是错误。"""
    assert server.run(server.connect(), command) == expected


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _is_listening(server, port: int) -> bool:
    """由服务端自己的解释器去连,不受各平台连接超时差别影响。"""
    return server.tcl.eval(
        "set r [catch {close [socket 127.0.0.1 %d]}]; update; set r" % port
    ) == "0"


def _source(server, port: int) -> str:
    return f"set ::VMCP_PORT_PREF {port}; source -encoding utf-8 {{{SCRIPT.as_posix()}}}"


def test_sourcing_again_with_another_port_closes_the_old_one(server):
    """init.tcl 绑一个端口、MCP 的 -source 再绑另一个时,只能留下后一个。"""
    old, new = server.port, _free_port()
    assert _is_listening(server, old)
    server.tcl.eval(_source(server, new))
    assert _is_listening(server, new)
    assert not _is_listening(server, old), "旧端口还开着,别的会话会连到这个实例"


def test_sourcing_again_from_a_command_keeps_the_session_working(server):
    """升级后用 run_tcl 重新 source:正在执行的命令、这条连接和监听端口都不能坏。"""
    c = server.connect()
    r = server.run(c, f"puts before; {_source(server, server.port)}; puts after")
    assert r["rc"] == 0, r
    assert r["output"].startswith("before\n") and r["output"].endswith("after\n")
    assert server.run(c, "puts ok") == {"rc": 0, "output": "ok\n"}
    assert server.run(server.connect(), "puts other") == {"rc": 0, "output": "other\n"}
    assert server.tcl.eval("info commands ::__orig_puts") == ""


def test_sourcing_repairs_puts_broken_by_an_older_script(server):
    """旧版脚本在命令里重新 source 后,puts 一直停在被拦截的状态。再 source 一次新版要能恢复。"""
    server.tcl.eval(
        "rename ::puts ::__orig_puts; rename ::vmcp::captured_puts ::puts;"
        "proc ::vmcp::captured_puts args {}"
    )
    c = server.connect()
    assert server.run(c, "puts x")["rc"] == 1
    server.tcl.eval(_source(server, server.port))
    assert server.run(c, "puts ok") == {"rc": 0, "output": "ok\n"}


# 0.3.30 及更早版本里和重新 source 有关的部分:没有 executing 等变量,执行时同样改名 puts
_OLD_EXEC = """
unset -nocomplain ::vmcp::executing ::vmcp::waiting_chans
proc ::vmcp::exec_with_capture {cmd} {
    set ::vmcp::captured_buf ""
    rename ::puts ::__orig_puts
    rename ::vmcp::captured_puts ::puts
    set rc [catch {uplevel #0 $cmd} ret]
    rename ::puts ::vmcp::captured_puts
    rename ::__orig_puts ::puts
    return [list $rc $::vmcp::captured_buf]
}
proc ::vmcp::on_readable {chan} {
    set cmd [encoding convertfrom utf-8 [read $chan [expr {[binary scan [read $chan 4] I n] * $n}]]]
    set result [::vmcp::exec_with_capture $cmd]
    ::vmcp::send_response $chan [lindex $result 0] [lindex $result 1]
}
"""


def test_upgrading_a_running_older_script(server):
    """Vivado 里加载的是旧版:通过它执行 source 新版,之后就是新版的行为。"""
    server.tcl.eval(_OLD_EXEC)
    c = server.connect()
    assert server.run(c, "return")["rc"] == 2, "前提:现在是旧版的行为"
    assert server.run(c, _source(server, server.port))["rc"] == 0
    assert server.run(c, "puts ok; return") == {"rc": 0, "output": "ok\n"}
    assert server.run(c, "")["rc"] == 1
