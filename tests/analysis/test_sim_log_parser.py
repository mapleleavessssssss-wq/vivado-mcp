"""仿真日志解析:错误、时间、位置、$finish,以及不夸大结论。"""

import pytest

from vivado_mcp.analysis.sim_log_parser import (
    SimLogResult,
    format_sim_result,
    is_normal_end,
    parse_sim_log,
    read_sim_log,
)

FINISH = '$finish called at time : 1 us : File "C:/p/my tb.v" Line 63'


def _parse(*lines, name="simulate.log", modified=100.0):
    result = parse_sim_log(lines)
    result.path, result.modified = f"C:/p/p.sim/sim_1/behav/xsim/{name}", modified
    return result


def _text(*results, **kwargs):
    return format_sim_result("behav (行为仿真)", list(results), **kwargs)


def test_error_with_time_process_and_file():
    result = _parse(
        "run 1000ns", "Error: data mismatch exp=5a got=00",
        "Time: 245 ns  Iteration: 0  Process: /tb/chk  File: C:/my dir/tb.v", FINISH)
    (message,) = result.messages
    assert (message.severity, message.text, message.line) == (
        "Error", "data mismatch exp=5a got=00", 2)
    assert (message.time, message.process, message.location) == (
        "245 ns", "/tb/chk", "C:/my dir/tb.v")
    assert result.finish == "$finish, 1 us, C:/p/my tb.v 第 63 行"


def test_line_number_and_scope_form():
    result = _parse("Fatal: stop here",
                    "Time: 20.5 ns Started: 20 ns Scope: /tb/u0 File: /home/a/tb.sv Line: 23")
    assert result.messages[0].location == "/home/a/tb.sv:23"
    assert result.messages[0].process == "/tb/u0"


def test_multi_line_message_keeps_its_time():
    result = _parse("Error: first", "second line", "Time: 5 ns  Iteration: 0  Process: /tb/a")
    assert result.messages[0].time == "5 ns"


def test_time_far_away_belongs_to_something_else():
    result = _parse("Error: a", "x", "y", "z", "Time: 5 ns  Iteration: 0")
    assert result.messages[0].time == ""


@pytest.mark.parametrize("line", ["Error: a", "Fatal: a", "Failure: a", "ERROR: [Simtcl 6-50] a"])
def test_error_prefixes(line):
    assert _parse(line).errors == 1


@pytest.mark.parametrize("line", [
    "INFO: Error: in a sentence", "  Error: indented", "checker says Error: 0", "Errors: 0",
    "Warning: x", "Note: Fatal: x", "error count = 0",
])
def test_other_lines_are_not_errors(line):
    assert _parse(line).errors == 0


def test_all_errors_are_counted_but_few_are_kept():
    result = _parse(*["Error: x"] * 5000)
    assert result.errors == 5000 and len(result.messages) == 20
    text, _ = _text(result)
    assert "发现 5000 条错误" in text and "其余 4995 条见日志" in text


def test_errors_mean_not_passed():
    text, has_errors = _text(_parse("Error: bad", "Time: 9 ns  Iteration: 0", FINISH))
    assert has_errors
    assert "第 1 行 Error: 9 ns  bad" in text and "仿真有错误,没有通过" in text


def test_no_errors_is_never_called_a_pass():
    text, has_errors = _text(_parse("TEST PASSED", FINISH))
    assert not has_errors
    assert "没有发现错误,但这不等于测试通过" in text
    assert "只供参考" in text and "第 1 行: TEST PASSED" in text


def test_self_reported_failure_is_shown():
    text, _ = _text(_parse("FAIL: 3 errors", FINISH))
    assert "FAIL: 3 errors" in text and "不等于测试通过" in text


def test_missing_finish_is_pointed_out():
    text, _ = _text(_parse("run 1000ns"))
    assert "没有看到 $finish" in text and "没有跑完" in text


def test_stop_is_recognized():
    result = _parse('$stop called at time : 5 ns : File "a.v" Line 3')
    assert result.finish == "$stop, 5 ns, a.v 第 3 行"


def test_compile_failure_ignores_the_old_run():
    text, has_errors = _text(
        _parse("ERROR: [VRFC 10-91] foo is not declared [C:/p/top.v:12]", name="xvlog.log"),
        _parse(FINISH, modified=50.0))
    assert has_errors
    assert "VRFC 10-91" in text and "仿真没有运行" in text and "$finish" not in text


def test_simulate_log_older_than_the_build_is_from_the_last_run():
    text, has_errors = _text(
        _parse("INFO: ok", name="elaborate.log", modified=200.0),
        _parse("Error: old", FINISH, modified=100.0))
    assert not has_errors
    assert "上一次运行留下的" in text and "Error: old" not in text


def test_compile_log_does_not_double_count():
    error = "ERROR: [VRFC 10-91] a"
    text, _ = _text(_parse(error, name="xvlog.log"), _parse("x", error, name="compile.log"))
    assert "编译: 发现 1 条错误" in text


def test_log_older_than_sources():
    log = _parse(FINISH, modified=100.0)
    assert "日志是旧的: C:/p/top.v" in _text(log, newest_source=(101.0, "C:/p/top.v"))[0]
    assert "日志是旧的" not in _text(log, newest_source=(99.0, "C:/p/top.v"))[0]
    # 仿真跑到一半时改了源文件:simulate.log 更新,但编译用的是旧源文件
    text, _ = _text(_parse("ok", name="xvlog.log", modified=90.0), log,
                    newest_source=(95.0, "C:/p/top.v"))
    assert "日志是旧的" in text


def test_no_simulate_log():
    text, has_errors = _text(_parse("ok", name="xvlog.log"))
    assert not has_errors and "没有找到 simulate.log" in text


@pytest.mark.parametrize("system", ["utf-8", "cp936", "cp1252"])  # 中文和英文 Windows
def test_reads_system_encoding(tmp_path, monkeypatch, system):
    monkeypatch.setattr("vivado_mcp.text_encoding.system_encoding", lambda: system)
    path = tmp_path / "simulate.log"
    path.write_bytes("Error: 数据不一致\r\n".encode("gbk") + "Error: 编码\n".encode())
    result = read_sim_log(str(path))
    assert [m.text for m in result.messages] == ["数据不一致", "编码"]
    assert result.modified > 0


def test_empty_log():
    assert parse_sim_log([]) == SimLogResult()


def test_uvm_errors_count_but_the_summary_does_not():
    result = parse_sim_log([
        "UVM_INFO C:/p/tb.sv(20) @ 0: reporter [RNTST] Running test smoke...",
        "UVM_ERROR C:/p/sb.sv(45) @ 100000: uvm_test_top.env.sb [MISMATCH] exp=5a got=00",
        "UVM_FATAL @ 200000: reporter [TIMEOUT] no response",
        "** Report counts by severity",
        "UVM_ERROR :    1",
        "UVM_FATAL :    1",
    ])
    assert dict(result.counts) == {"UVM_ERROR": 1, "UVM_FATAL": 1}
    assert "exp=5a got=00" in result.messages[0].text and result.messages[0].line == 2
    clean = parse_sim_log(["UVM_ERROR :    0", "UVM_FATAL :    0"])
    assert clean.errors == 0


def test_simulator_crash_is_an_error():
    text = "FATAL_ERROR: Iteration limit 10000 is reached. Possible zero delay oscillation"
    result = parse_sim_log([text])
    assert result.errors == 1 and "Iteration limit" in result.messages[0].text


# ---- VHDL 用 severity failure 结束仿真。下面的格式来自 2019.1 的真实日志 ---- #

VHDL_STOP = '$finish called at time : 100 ns : File "C:/p/tb.vhd" Line 10'


def _failure(*message, before=(), after=(VHDL_STOP,)):
    return _parse(*before, f"Failure: {message[0]}", *message[1:],
                  "Time: 100 ns  Iteration: 0  Process: /tb/stim  File: C:/p/tb.vhd", *after)


@pytest.mark.parametrize("message", [
    "NONE. End of simulation.", "Simulation finished", "SIMULATION_END", "end of test",
    "Test done", "Testbench completed successfully", "ALL TESTS PASSED",
    "All 12 of 12 tests passed",
    "Simulation finished. This is not a failure.", "Simulation complete, 0 errors",
    "Test complete: no errors", "Test done, errors: 0", "tb stopped", "Done", "*** FINISHED ***",
    "仿真结束", "测试全部通过", "仿真完成,没有错误", "仿真结束,0 个错误",
])
def test_vhdl_normal_end_is_not_an_error(message):
    text, has_errors = _text(_failure(message))
    assert is_normal_end(message) and not has_errors
    assert "运行: 没有发现错误" in text and "这是正常结束,不算错误" in text
    assert "$finish, 100 ns, C:/p/tb.vhd 第 10 行" in text
    assert "不等于测试通过" in text


@pytest.mark.parametrize("message", [
    "data mismatch", "d is wrong", "Simulation finished with 3 errors", "Test done, errors: 3",
    "Simulation complete, 10 errors", "Test 3 failed", "simulation timeout",
    "end of simulation: FAILED",
    "Simulation ended before all data was received", "test not finished",
    "Simulation stopped: bad CRC",
    "3 of 5 tests passed", "test passed 3/5", "read past the end of the fifo", "write done",
    "pending request", "Simulation didn't complete", "simulation ended by watchdog",
    "Simulation stopped, expected 5", "仿真未完成", "仿真结束,10 个错误", "仿真超时结束",
    "测试不通过",
])
def test_vhdl_real_failure_is_still_an_error(message):
    text, has_errors = _text(_failure(message))
    assert has_errors and "仿真有错误,没有通过" in text and "正常结束,不算错误" not in text


def test_vhdl_end_does_not_hide_earlier_errors():
    result = _failure(
        "End of simulation", before=("Error: d is wrong", "Time: 90 ns  Iteration: 0"))
    text, has_errors = _text(result)
    assert has_errors and dict(result.counts) == {"Error": 1}
    assert [m.text for m in result.messages] == ["d is wrong"]
    assert "仿真有错误,没有通过" in text


def test_vhdl_end_message_on_several_lines():
    assert _failure("Test done", "errors: 0").errors == 0
    assert _failure("Test done", "errors: 3").errors == 1


def test_vhdl_end_after_many_errors():
    result = _failure("End of simulation", before=["Error: x"] * 30)
    assert result.errors == 30 and len(result.messages) == 20


@pytest.mark.parametrize("after", [(), ("tick", VHDL_STOP), ("Error: x", VHDL_STOP)])
def test_vhdl_failure_that_did_not_stop_the_simulation(after):
    """没有马上停下,就不是用来结束仿真的。"""
    result = _failure("End of simulation", after=after)
    assert result.counts["Failure"] == 1 and not result.ended_by


@pytest.mark.parametrize("severity", ["Error", "Fatal"])
def test_only_failure_can_be_a_normal_end(severity):
    result = _parse(f"{severity}: End of simulation", "Time: 1 ns  Iteration: 0", VHDL_STOP)
    assert result.errors == 1


@pytest.mark.parametrize(("message", "hint"), [
    ("Assertion violation", True), ("write done", True), ("data mismatch", False),
])
def test_unclear_vhdl_failure_stays_an_error_with_a_hint(message, hint):
    text, has_errors = _text(_failure(message))
    assert has_errors and ("std.env.finish" in text) is hint
