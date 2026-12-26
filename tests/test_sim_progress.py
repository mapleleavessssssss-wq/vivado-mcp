"""仿真有没有卡住:取样、判断,以及只结束指定的那一个。"""

import asyncio
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from vivado_mcp.analysis import sim_progress
from vivado_mcp.analysis.sim_progress import SimSample, format_sims, sample_sims
from vivado_mcp.tools.report_tools import get_run_progress
from vivado_mcp.vivado import sim_process
from vivado_mcp.vivado.base_session import sim_hint
from vivado_mcp.vivado.sim_process import SimProcess, end_sim, list_sims


def _process(root: Path, name="tb_behav", pid=100, cpu=1.0, parent="vivado.exe") -> SimProcess:
    exe = root / "xsim.dir" / name / "xsimk.exe"
    return SimProcess(pid, str(exe), time.time() - 200, cpu, parent)


@pytest.fixture
def sims(monkeypatch):
    """假的进程列表。``step`` 在两次取样之间执行,模拟仿真继续运行。"""
    state = {"now": [], "step": lambda: None}
    monkeypatch.setattr(sim_process, "SUPPORTED", True)
    for module in (sim_progress, sim_process):
        monkeypatch.setattr(module, "list_sims", lambda: list(state["now"]))
    real = asyncio.sleep

    async def sleep(_seconds):
        state["step"]()
        await real(0.02)

    monkeypatch.setattr(sim_progress.asyncio, "sleep", sleep)
    return state


def _run(sims, process, cpu, write=None):
    def step():
        sims["now"] = [SimProcess(process.pid, process.exe, process.started, cpu, process.parent)]
        if write:
            write()

    sims["now"], sims["step"] = [process], step


async def _check(**kwargs) -> str:
    return await get_run_progress(run_name="sim_1", **kwargs)


async def test_zero_delay_loop_is_reported_as_stuck(sims, tmp_path):
    (tmp_path / "tb_behav.wdb").write_bytes(b"x" * 2434)
    (tmp_path / "simulate.log").write_text("Vivado Simulator 2019.1\nstart fifo test\n")
    process = _process(tmp_path)
    _run(sims, process, cpu=2.0)
    text = await _check()
    assert "很可能卡住了" in text and "没有延时" in text and "$finish" in text
    assert "点 Break" in text  # 告诉用户怎么区分两种原因
    assert "start fifo test" in text  # 卡在这行打印之后
    assert process.id in text and "用户同意后" in text and "由 Vivado 启动" in text


async def test_growing_waveform_means_it_is_advancing(sims, tmp_path, monkeypatch):
    wave = tmp_path / "tb_behav.wdb"
    wave.write_bytes(b"")
    monkeypatch.setattr(sim_progress.shutil, "disk_usage", lambda _p: SimpleNamespace(free=10**9))
    _run(sims, _process(tmp_path), cpu=2.0, write=lambda: wave.write_bytes(b"x" * 10**6))
    text = await _check()
    assert "还在往前跑" in text and "很可能卡住" not in text
    assert "增长了 977 KB" in text and "写满" in text


async def test_growing_log_means_it_is_advancing(sims, tmp_path):
    log = tmp_path / "simulate.log"
    log.write_text("a\n")
    _run(sims, _process(tmp_path), cpu=2.0, write=lambda: log.write_text("a\ntick 5\n"))
    text = await _check()
    assert "还在往前跑" in text and "tick 5" in text and "写满" not in text


async def test_stopped_simulation_is_not_called_stuck(sims, tmp_path):
    (tmp_path / "simulate.log").write_text('$finish called at time : 10 us : File "a.v" Line 3\n')
    _run(sims, _process(tmp_path), cpu=1.0)
    text = await _check()
    assert "已经停下(日志里有 $finish)" in text and "不需要结束" in text
    assert "stop_sim" not in text


async def test_old_and_build_files_are_ignored(sims, tmp_path):
    """上一次仿真留下的波形,以及编译日志,都不能算成这次的输出。"""
    old = tmp_path / "old.wdb"
    old.write_bytes(b"x")
    os.utime(old, (1, 1))
    (tmp_path / "elaborate.log").write_text("Built simulation snapshot\n")
    _run(sims, _process(tmp_path), cpu=2.0)
    text = await _check()
    assert "old.wdb" not in text and "Built simulation" not in text


async def test_simulations_in_one_folder_are_judged_separately(sims, tmp_path):
    first, second = _process(tmp_path, "a"), _process(tmp_path, "b", pid=101)
    (tmp_path / "a.wdb").write_bytes(b"")
    sims["now"] = [first, second]

    def step():
        (tmp_path / "a.wdb").write_bytes(b"xx")
        sims["now"] = [SimProcess(p.pid, p.exe, p.started, 2.0, p.parent) for p in (first, second)]

    sims["step"] = step
    assert [(s.process.snapshot, s.state) for s in await sample_sims()] == [
        ("a", "advancing"), ("b", "stuck"),
    ]


async def test_log_nobody_can_attribute_is_not_ignored(sims, tmp_path):
    """两个仿真共用 simulate.log。它在增长时,不能说"日志没有新内容,很可能卡住了"。"""
    first, second = _process(tmp_path, "a"), _process(tmp_path, "b", pid=101)
    log = tmp_path / "simulate.log"
    log.write_text("")
    sims["now"] = [first, second]

    def step():
        log.write_text("tick\n")
        sims["now"] = [SimProcess(p.pid, p.exe, p.started, 2.0, p.parent) for p in (first, second)]

    sims["step"] = step
    text = await _check()
    assert text.count("分不清") == 2 and "很可能卡住了" not in text


async def test_server_clock_behind_does_not_hide_growth(sims, tmp_path):
    """工程在网络盘上时,文件时间由服务器写,可能比本机慢几分钟。"""
    wave = tmp_path / "tb_behav.wdb"

    def write(size):
        wave.write_bytes(b"x" * size)
        os.utime(wave, (time.time() - 600,) * 2)

    write(10)
    _run(sims, _process(tmp_path), cpu=2.0, write=lambda: write(5000))
    assert "还在往前跑" in await _check()


async def test_one_unreadable_file_does_not_hide_the_others(sims, tmp_path, monkeypatch):
    """例如扫描途中刚好被删掉的日志。"""
    for name in ("a.log", "tb_behav.wdb", "z.log"):
        (tmp_path / name).write_bytes(b"")
    real = Path.stat

    def stat(self, **kwargs):
        if self.suffix == ".log":
            raise FileNotFoundError(self)
        return real(self, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    _run(sims, _process(tmp_path), 2.0, write=lambda: (tmp_path / "tb_behav.wdb").write_bytes(b"x"))
    assert "还在往前跑" in await _check()


@pytest.mark.parametrize("name", ["vivado.log", "vivado_123.backup.log", "xelab.log"])
async def test_logs_of_other_tools_are_not_progress(sims, tmp_path, name):
    log = tmp_path / name
    log.write_text("")
    _run(sims, _process(tmp_path), cpu=2.0, write=lambda: log.write_text("INFO\n"))
    assert "很可能卡住了" in await _check()


async def test_verdicts_do_not_claim_more_than_was_seen(sims, tmp_path):
    process = _process(tmp_path)
    _run(sims, process, cpu=2.0)
    text = await _check()
    assert "缓冲" in text and "再查一次" in text  # 只看了 3 秒,文件不一定马上写到硬盘
    _run(sims, process, cpu=1.0)
    text = await _check()
    assert "窗口" in text  # $finish 弹窗没有关时,run 也不会返回


@pytest.mark.parametrize("system", ["utf-8", "cp936", "cp1252"])  # 中文和英文 Windows
async def test_chinese_log_is_readable(sims, tmp_path, monkeypatch, system):
    """GBK 源文件里的 $display 按 GBK 写进日志,和系统语言无关。"""
    monkeypatch.setattr("vivado_mcp.text_encoding.system_encoding", lambda: system)
    log = tmp_path / "simulate.log"
    _run(sims, _process(tmp_path), cpu=2.0)
    log.write_bytes("开始测试\n".encode("gbk"))
    assert "开始测试" in await _check()
    # 从中间开始读,第一个字可能只剩半个,不能因此把整段当成别的编码
    log.write_bytes(("测" * 20000 + "\n第二行\n").encode())
    assert "第二行" in await _check()
    # 只有一行时也一样;末尾的字可能还没有写完
    log.write_bytes(("测" * 20000).encode() + "试".encode()[:2])
    text = await _check()
    assert "测测测" in text and "娴" not in text
    # 同一份日志里可能有两种编码
    log.write_bytes("第一行\n".encode() + "第二行\n".encode("gbk"))
    text = await _check()
    assert "第一行" in text and "第二行" in text


async def test_folder_name_that_is_not_utf8(sims, monkeypatch):
    """Linux 上从 Windows 拷来的工程,目录名可能是 GBK。"""
    folder = Path("/w/" + "仿真".encode("gbk").decode("utf-8", "surrogateescape"))
    process = _process(folder)
    _run(sims, process, cpu=2.0)
    text = await _check()
    assert process.id in text and text.encode("utf-8")
    monkeypatch.setattr(sim_process, "end_sim", lambda _id: process)
    assert (await _check(stop_sim=process.id)).encode("utf-8")


async def test_nothing_running(sims):
    text = await _check()
    assert "没有找到正在运行的 XSim 仿真" in text and "编译或展开" in text
    assert "其他用户" in text  # 看不到不等于没有
    process = _process(Path("/w"))
    sims["now"], sims["step"] = [process], lambda: sims.update(now=[])
    assert "没有找到正在运行" in await _check()  # 取样时刚好结束


async def test_failures_are_reported(monkeypatch):
    monkeypatch.setattr(sim_process, "SUPPORTED", False)
    assert "只支持 Windows 和 Linux" in await _check()

    def denied(*_args):
        raise PermissionError("denied")

    monkeypatch.setattr(sim_process, "SUPPORTED", True)
    monkeypatch.setattr(sim_progress, "list_sims", denied)
    monkeypatch.setattr(sim_process, "end_sim", denied)
    assert "读取正在运行的仿真失败: denied" in await _check()
    assert "结束仿真失败: denied" in await _check(stop_sim="1-2")


@pytest.mark.parametrize("sim_id", ["100", "100-00000000", "100-zz; kill", "-1"])
async def test_wrong_id_ends_nothing(sims, tmp_path, monkeypatch, sim_id):
    monkeypatch.setattr(sim_process.os, "kill", lambda *_a: pytest.fail("不能结束"))
    sims["now"] = [_process(tmp_path)]
    assert "没有结束任何程序" in await _check(stop_sim=sim_id)


def test_id_changes_when_the_pid_is_reused(tmp_path):
    old = _process(tmp_path)
    assert SimProcess(old.pid, old.exe, old.started + 1, 0.0).id != old.id
    assert SimProcess(old.pid, old.exe + "x", old.started, 0.0).id != old.id
    assert SimProcess(old.pid, old.exe, old.started, 99.0).id == old.id  # CPU 会变,编号不能变


def test_break_button_is_only_mentioned_for_the_gui(tmp_path):
    for cpu, growth in ((3.0, {}), (3.0, {tmp_path / "a.wdb": 5}), (0.0, {})):
        process = _process(tmp_path, parent="xsim.exe")
        text = format_sims([SimSample(process, 3.0, cpu, growth, growth)])
        assert "Break" not in text and "由 xsim.exe 启动" in text


def test_hint_only_follows_simulation_commands():
    assert 'get_run_progress(run_name="sim_1")' in sim_hint("open_wave_config a; run all")
    assert sim_hint("launch_runs impl_1") == "" and sim_hint("") == ""


def test_linux_process_list(tmp_path, monkeypatch):
    """用假的 /proc,在哪个系统上都能测。"""
    def add(pid, comm, state="R", ppid=1):
        folder = tmp_path / str(pid)
        folder.mkdir()
        (folder / "comm").write_text(comm + "\n")
        fields = [state, ppid, *[0] * 9, 150, 50, *[0] * 6, 1000, 0]
        (folder / "stat").write_text(f"{pid} (a) b) " + " ".join(map(str, fields)))
        (folder / "exe").touch()

    (tmp_path / "stat").write_text("cpu 1 2\nbtime 1000\n")
    (tmp_path / "self").mkdir()
    add(5, "vivado")
    add(7, "xsimk", ppid=5)
    add(8, "xsimk", state="Z")
    add(9, "bash")
    monkeypatch.setattr(sim_process, "_PROC", tmp_path)
    monkeypatch.setattr(sim_process, "_KERNEL", "xsimk")
    monkeypatch.setattr(sim_process.os, "sysconf", lambda _n: 100, raising=False)
    monkeypatch.setattr(sim_process.os, "readlink", lambda _p: "/w/xsim.dir/tb/xsimk (deleted)")
    owner = tmp_path.stat().st_uid
    monkeypatch.setattr(sim_process.os, "geteuid", lambda: owner, raising=False)
    assert list(sim_process._list_linux()) == [
        SimProcess(pid=7, exe="/w/xsim.dir/tb/xsimk", started=1010.0, cpu=2.0, parent="vivado"),
    ]
    # root 能读到所有人的进程,但是不能列出来,更不能结束
    monkeypatch.setattr(sim_process.os, "geteuid", lambda: owner + 1, raising=False)
    assert list(sim_process._list_linux()) == []


@pytest.fixture
def real_kernels(tmp_path):
    """两个真的进程,程序文件改名成 xsimk。"""
    if not sim_process.SUPPORTED:
        pytest.skip("只支持 Windows 和 Linux")
    windows = sys.platform == "win32"
    # 不能用 sleep:Ubuntu 26.04 的 sleep 按程序名决定做什么,改名后马上退出
    source = shutil.which("ping" if windows else "bash")
    args = ["-n", "60", "127.0.0.1"] if windows else ["-c", "read -r _; :"]
    started = []
    for name in ("a", "b"):
        exe = tmp_path / "有 空格" / "xsim.dir" / name / sim_process._KERNEL
        exe.parent.mkdir(parents=True)
        shutil.copy(source, exe)
        # stdin 一直不关,read 就一直等
        started.append(subprocess.Popen(
            [str(exe), *args], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL))
    yield started
    for proc in started:
        proc.kill()
        proc.wait()
        proc.stdin.close()


def test_ends_only_the_chosen_process(real_kernels):
    first, second = real_kernels
    assert first.poll() is None and second.poll() is None
    mine = {p.pid: p for p in list_sims() if p.pid in (first.pid, second.pid)}
    assert set(mine) == {first.pid, second.pid}
    target = mine[first.pid]
    assert target.snapshot == "a" and target.directory.name == "有 空格"
    assert abs(target.started - time.time()) < 30

    assert end_sim(f"{first.pid}-00000000") is None
    assert first.poll() is None
    assert end_sim(target.id).pid == first.pid
    assert first.wait(timeout=5) != 0
    assert second.poll() is None
    assert end_sim(target.id) is None
    assert second.pid in {p.pid for p in list_sims()}
