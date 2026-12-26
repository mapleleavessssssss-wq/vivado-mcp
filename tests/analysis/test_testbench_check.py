"""testbench 自检:有没有自动检查、会不会结束、会不会停住。重点是不该报的例子。"""

import time

import pytest

from vivado_mcp.analysis import testbench_check
from vivado_mcp.analysis.testbench_check import (
    check_mixed_files,
    check_testbench,
    conclusion_note,
    find_testbenches,
    format_testbench_report,
)

CLOCK = "reg clk = 0; always #5 clk = ~clk;\n"


@pytest.fixture
def check(tmp_path):
    def run(body, name="tb.sv", top="tb", wrap=True, **others):
        text = f"module tb;\n{body}\nendmodule\n" if wrap else body
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        paths = [str(path)]
        for stem, content in others.items():
            other = tmp_path / f"{stem}.sv"
            other.write_text(content, encoding="utf-8")
            paths.append(str(other))
        return check_testbench(paths, top)
    return run


def _loops(report):
    return [*report.stuck, *report.maybe_stuck, *report.unknown_loops]


# ---- 循环:不该报的 ---- #

@pytest.mark.parametrize("body", [
    "always #5 clk = ~clk;",
    "always #(PERIOD/2) clk = ~clk;",
    "always #PERIOD clk = ~clk;",
    "always #2.5ns clk = ~clk;",
    "always clk = #5 ~clk;",
    "always @(posedge clk) q <= d;",
    "always @(posedge clk or negedge rst_n) if (!rst_n) q <= 0; else q <= d;",
    "always @* y = a & b;",
    "always @(*) begin y = a; end",
    "always @ ( * ) y = a;",
    "always @clk y = a;",
    "always @(posedge clk) begin : n1 if (a) begin q <= d; end else begin q <= 0; end end : n1",
    "always_comb begin y = a; for (int i = 0; i < 4; i++) y = y ^ b[i]; end",
    "always_ff @(posedge clk) q <= d;",
    "always_latch if (en) q = d;",
    "always begin clk = 0; #5; clk = 1; #5; end",
    "always begin wait (req); ack = 1; @(negedge req) ack = 0; end",
    "(* keep = 1 *) always @(posedge clk) q <= d;",
    "always begin repeat (3) @(posedge clk); q = ~q; end",
    "always begin @(posedge clk); case (s) 2'b00: q = 1; 2'd1, 2'd2: q = 0; default: ; "
    "endcase end",
    "always assert property (@(posedge clk) a |-> b);",
    "initial forever #5 clk = ~clk;",
    "initial forever begin @(posedge clk); q = d; end",
    "initial forever @(posedge clk) q = d;",
    "initial begin forever begin #5; clk = ~clk; end end",
    "initial forever begin if (a) begin #1; end else begin @(posedge clk); end end",
    "initial forever begin fork #5 a = 1; #6 b = 1; join end",
    "default clocking cb @(posedge clk); endclocking\ninitial forever begin ##1; q = d; end",
    "initial forever begin q = next(); if (q == 0) break; end",
    "initial forever begin n = n + 1; if (n > 5) disable main; end",
    "initial forever begin if (n++ > 5) $finish; end",
    # 循环里的 task 有延时
    "task tick; begin @(posedge clk); end endtask\ninitial forever tick;",
    "task automatic tick(int n); repeat (n) @(posedge clk); endtask\nalways begin tick(3); end",
    "task a; b; endtask\ntask b; #1; endtask\ninitial forever a();",
    # 对象自带的会等待的方法
    "initial forever begin mbx.get(item); q.push_back(item); end",
    "initial forever begin seq_item_port.get_next_item(req); seq_item_port.item_done(); end",
    # while:条件会变,循环自己会结束
    "initial begin i = 0; while (i < 10) i = i + 1; end",
    "initial begin while (i < 10) begin mem[i] = 0; i++; end end",
    "initial begin while (i-- > 0) x = i; end",
    "initial while (!$feof(fd)) begin r = $fscanf(fd, \"%h\", v); end",
    "initial begin r = 1; while (r == 1) r = $fscanf(fd, \"%h\", v); end",
    "initial while (q.size() > 0) void'(q.pop_front());",
    "initial while (mbx.try_get(t)) handle(t);",
    "initial while (p != null) p = p.next;",
    "initial while (!done) @(posedge clk);",
    "initial while (!done) begin #1; end",
    "initial begin while (!done) begin poll(done); end end",
    "task step; done = 1; endtask\ninitial while (!done) step;",
    "function int f(); done = 1; return 1; endfunction\ninitial while (!done) x = f();",
    "initial do begin i = i + 1; end while (i < 10);",
    "initial do begin x = 1; end while (0);",
    "initial while (0) x = 1;",
    "initial begin while (1) begin #5 clk = ~clk; end end",
    "initial begin while (1) begin if (x) break; x = f(x); end end",
    # 注释、字符串、宏
    "// forever begin end\n/* always begin end\n while (!done) ; */",
    'initial $display("forever while (!done) ; // not a comment");',
    'initial $display("/*"); always @(posedge clk) q <= d; initial $display("*/");',
    "`define TICK @(posedge clk)\ninitial forever begin `TICK; q = d; end",
    "`define HALF 5\nalways #`HALF clk = ~clk;",
    "`define D(x) (x*2)\nalways #`D(3) clk = ~clk;",
    "`define LOOP begin \\\n  forever ; // 说明 \\\n end\n",
    "initial forever begin `uvm_do(req) end",
    # 名字像关键字的一部分
    "reg always_on, forever_x, while_a; initial always_on = 1;",
    "covergroup cg @(posedge clk); a: coverpoint x { bins b[] = {[0:3]}; } endgroup",
    "property p; @(posedge clk) always a; endproperty\nassert property (p);",
    "generate for (genvar i = 0; i < 2; i++) begin : g always @(posedge clk) q[i] <= d[i]; end "
    "endgenerate",
    "initial begin foreach (m[i]) m[i] = i; for (i = 0; i < 9; i = i + 1) x = i; end",
    "initial begin repeat (3) x = x + 1; end",
    "initial forever begin randcase 1: #1; 2: #2; endcase end",
    "initial forever begin void'(randomize(x) with { x > 1; x < 9; }); @(posedge clk); end",
])
def test_loops_that_are_fine(check, body):
    report = check(body)
    assert not _loops(report)
    assert not report.unchecked


@pytest.mark.parametrize("body", [
    # 看不到源码的 task、宏,没生效的分支:不下结论
    "initial forever bfm_step;",
    "always begin u_bfm.do_cycle(1); end",
    "initial forever begin `VENDOR_STEP end",
    "initial forever begin\n`ifdef SLOW\n #5;\n`endif\n x = 1; end",
    'initial forever begin\n`include "missing_step.vh"\nend',
    "initial while (!done) other.poll();",
    "initial while (!done) x = ext();",
])
def test_loops_that_cannot_be_judged(check, body):
    report = check(body)
    assert not report.stuck and not report.maybe_stuck
    assert len(report.unknown_loops) == 1
    assert "[没有判断]" in format_testbench_report(report)


# ---- 循环:该报的 ---- #

@pytest.mark.parametrize(("body", "line"), [
    ("\ninitial forever clk = ~clk;", 3),
    ("always clk = ~clk;", 2),
    ("always begin\n if (a) b = 1;\nend", 2),
    ("initial begin\n x = 1;\n while (!done) ;\nend", 4),
    ("initial begin\n while (dut.busy == 1'b1) begin end\nend", 3),
    ("initial while (1) x = x + 1;", 2),
    ("initial while (!done) $display(\"waiting %b\", done);", 2),
    ("initial forever clk <= #5 ~clk;", 2),
    ("initial forever #0 clk = ~clk;", 2),
    ("initial do x = 1; while (!done);", 2),
    ("/* 多行\n注释 */ initial forever ;", 3),
    ("always @(posedge clk) begin\n while (!ready) ;\nend", 3),
    ("reg [7:0] expect;\ninitial begin expect = 1; forever expect = 2; end", 3),
])
def test_loops_that_stop_time(check, body, line):
    report = check(body)
    assert [h.line for h in report.stuck] == [line]
    text = format_testbench_report(report)
    assert f"[问题] tb.sv:{line} " in text and "仿真时间会停住" in text


def test_known_task_without_delay_is_only_a_question(check):
    report = check("task step; x = x + 1; endtask\ninitial forever step;")
    assert not report.stuck and [h.line for h in report.maybe_stuck] == [3]
    assert "[请确认]" in format_testbench_report(report)


def test_many_levels_of_tasks(check):
    """每层调用下一层两次,逐层展开会是 2 的 60 次方。"""
    levels = "".join(f"task t{i}; t{i + 1}; t{i + 1}; endtask\n" for i in range(60))
    assert not _loops(check(levels + "task t60; #1; t0; endtask\ninitial forever t0;"))
    assert check(levels + "task t60; t0; endtask\ninitial forever t0;").maybe_stuck


def test_task_in_another_file(check):
    report = check("initial forever tick();", pkg="package pkg; task tick; #1; endtask endpackage")
    # 顶层没有引用 pkg,这个文件不看,所以 tick 没有定义:不能说会停住
    assert not report.stuck and not report.maybe_stuck
    report = check("import pkg::*;\ninitial forever tick();",
                   pkg="package pkg; task tick; #1; endtask endpackage")
    assert not _loops(report)


def test_task_included_inside_the_module(tmp_path):
    (tmp_path / "tasks.vh").write_text("task tick; @(posedge clk); endtask\n")
    tb = tmp_path / "tb.v"
    tb.write_text('module tb;\n`include "tasks.vh"\ninitial forever tick;\nendmodule\n')
    report = check_testbench([str(tb)], "tb")
    assert not _loops(report) and len(report.files) == 2


# ---- 自动检查 ---- #

@pytest.mark.parametrize("body", [
    "initial begin #1; if (q !== 1) $error(\"bad\"); end",
    "initial begin #1; if (q !== 1) begin $display(\"x\"); $fatal(1, \"bad\"); end end",
    "initial begin #1 assert (q == 1); end",
    "initial begin #1 assert (q == 1) else $error(\"bad\"); end",
    "initial begin #1 chk: assert (q == 1) else begin errors++; $error(\"bad\"); end end",
    "assert property (@(posedge clk) req |-> ##[1:3] ack);",
    "a1: assert property (p1) else $error(\"x\");",
    "always @(posedge clk) assert final (q == 1);",
    "task check(input [7:0] e); if (q !== e) $error(\"bad\"); endtask",
    "`define CHECK(a, b) if ((a) !== (b)) $error(\"%h\", a)\ninitial begin `CHECK(q, 1); end",
    "initial begin if (a) `uvm_error(\"SB\", \"mismatch\") else x = 1; end",
    "function void write(t x); if (x.a != y.a) uvm_report_error(\"SB\", \"bad\"); endfunction",
])
def test_automatic_checks(check, body):
    report = check(body)
    assert report.checks
    assert "自动检查: 有" in format_testbench_report(report)


@pytest.mark.parametrize("body", [
    "initial begin #1; if (q !== 8'h5) $display(\"ERROR: q=%h\", q); end",
    "initial begin #1; if (q == 8'h5) $display(\"PASS\"); else $display(\"FAIL\"); end",
    "initial begin #1; if (q != 5) errors = errors + 1; end",
    "initial begin #1; if (q != 5) err_cnt++; end",
    "initial begin #1; if (!ok) $display(\"结果不一致\"); end",
    "initial begin #1; $display(\"%s\", (q == 5) ? \"PASS\" : \"FAIL\"); end",
    "initial begin #1; if (q !== 5) $stop; end",
    "initial begin #1 assert (q == 5) else $display(\"bad\"); end",
])
def test_comparison_that_only_prints(check, body):
    report = check(body)
    assert report.prints and not report.checks
    text = format_testbench_report(report)
    assert "日志里不一定有 Error" in text and "自动检查: 没有" not in text


@pytest.mark.parametrize("body", [
    "initial $monitor(\"%t q=%h\", $time, q);",
    "initial begin $dumpfile(\"a.vcd\"); $dumpvars(0, tb); #100 $finish; end",
    "always @(posedge clk) if (valid) $display(\"dout=%h error=%b\", dout, error);",
    "always @(posedge clk) if (cnt == 10) $display(\"half way\");",
    "initial if (irq) interrupt_count = interrupt_count + 1;",
    "// if (q !== 1) $error(\"bad\");\n/* assert (q); */",
    "initial $display(\"assert $error if (a != b)\");",
    "c1: cover property (@(posedge clk) a ##1 b);",
])
def test_display_only(check, body):
    report = check(body)
    assert not report.checks and not report.prints
    assert "自动检查: 没有" in format_testbench_report(report)
    assert "没有自动检查" in conclusion_note(report)


@pytest.mark.parametrize("body", [
    "initial begin assert (pkt.randomize()); end",
    "initial begin assert (std::randomize(x) with { x < 5; }); end",
    "initial begin if (!pkt.randomize()) $error(\"rand\"); end",
    "initial begin fd = $fopen(\"a.txt\", \"r\"); if (fd == 0) $fatal(1, \"open\"); end",
    "initial begin if (!$cast(a, b)) $fatal(1, \"cast\"); end",
    "initial begin #100000; $fatal(1, \"too long\"); end",
    "always @(posedge clk) if (cycles > 1000) $fatal(1, \"watchdog\");",
])
def test_errors_that_do_not_check_the_design(check, body):
    """只管随机化、打开文件或超时的报错,不算检查了结果。"""
    report = check(body)
    assert not report.checks and report.side_checks
    assert "不检查设计的结果" in format_testbench_report(report)


@pytest.mark.parametrize("body", [
    "initial `ASSERT_EQ(q, 1)",
    "`ifdef CHECKS\nalways @(posedge clk) if (q !== e) $error(\"x\");\n`endif",
    '`include "checks.svh"',
])
def test_checks_that_may_exist(check, body):
    report = check(body)
    text = format_testbench_report(report)
    assert "没有看到,但不能确定" in text and "自动检查: 没有。" not in text
    assert "请确认" in conclusion_note(report)


def test_writing_a_file_is_mentioned(check):
    report = check("initial begin fd = $fopen(\"o.txt\"); #1 $fdisplay(fd, \"%h\", q); end")
    assert "需要另外比较" in format_testbench_report(report)


def test_uvm(check):
    report = check("import uvm_pkg::*;\n`include \"uvm_macros.svh\"\ninitial run_test(\"t1\");\n",
                   t1="class t1 extends uvm_test; task run_phase(uvm_phase p); "
                      "if (a != b) `uvm_error(\"T\", \"bad\") endtask endclass")
    assert len(report.files) == 2 and report.checks and report.finishes and not report.unchecked


# ---- 结束和超时 ---- #

def test_no_finish_with_a_free_clock(check):
    text = format_testbench_report(check(CLOCK + "initial begin #10 rst = 0; end"))
    assert "没有看到 $finish 或 $stop" in text and "run all 不会自己结束" in text
    assert "超时保护" not in text


@pytest.mark.parametrize("clock", [
    "initial begin #10 a = 1; end",
    "initial while (!done) #5 clk = ~clk;",
    "initial fork forever #5 clk = ~clk; begin #100 disable fork; end join_any",
])
def test_no_finish_without_a_free_clock_is_conditional(check, clock):
    assert "如果有一直翻转的时钟" in format_testbench_report(check(clock))


def test_finish_in_a_comment_does_not_count(check):
    assert not check("// $finish;\ninitial $display(\"$finish\");").finishes


@pytest.mark.parametrize("body", [
    # 只有固定延时,不可能一直等
    "initial begin rst = 1; #100 rst = 0; #1000 $finish; end",
    "initial begin repeat (100) @(posedge clk); $finish; end",
    "initial begin @(posedge clk); a = 1; @(posedge clk) $finish; end",
    # 有专门的超时
    "initial begin wait (done); $finish; end\ninitial begin #1000000; $finish; end",
    "initial begin wait (done); $finish; end\ninitial #1ms $fatal(1, \"x\");",
    "initial begin wait (done); $finish; end\nalways @(posedge clk) if (cnt > 999) $finish;",
    "initial begin fork wait (done); begin #1000; $error(\"timeout\"); end join_any $finish; end",
    "localparam TIMEOUT = 99; initial begin wait (done); $finish; end",
])
def test_timeout_protection(check, body):
    report = check(CLOCK + body)
    assert report.has_timeout and "[提醒]" not in format_testbench_report(report)


def test_missing_timeout_is_only_a_reminder(check):
    text = format_testbench_report(check(CLOCK + "initial begin wait (done); $finish; end"))
    assert "超时保护: [提醒] 没有看到" in text and "[问题]" not in text


# ---- 文件 ---- #

def test_only_the_current_testbench_counts(check):
    """仿真集里另一个 testbench 有检查,不能算到当前这个头上。"""
    report = check("initial #5 $finish;",
                   tb_other="module tb_other; initial assert (a == b); endmodule")
    assert not report.checks and report.unused == 1
    assert "另有 1 个文件没有用到" in format_testbench_report(report)


def test_checker_module_in_another_file(check):
    report = check("scoreboard u_sb(.q(q)); initial #5 $finish;",
                   sb="module scoreboard(input q); always @(q) assert (q); endmodule")
    assert [h.what for h in report.checks] == ["assert"] and report.unused == 0


def test_top_is_not_in_the_list(check):
    report = check("initial #5 $finish;", top="tb_in_sources")
    text = format_testbench_report(report)
    assert "没有检查: 仿真顶层 tb_in_sources" in text and "自动检查" not in text
    assert "请确认" in conclusion_note(report)


def test_no_files():
    report = check_testbench([], "tb")
    assert "没有检查" in format_testbench_report(report)
    assert "没有自动检查" not in conclusion_note(report)


@pytest.mark.parametrize("system", ["utf-8", "cp936", "cp1252"])  # 中文和英文 Windows
@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "gbk"])
def test_encodings(tmp_path, monkeypatch, encoding, system):
    monkeypatch.setattr("vivado_mcp.text_encoding.system_encoding", lambda: system)
    path = tmp_path / "tb.v"
    path.write_bytes(
        "module tb; // 测试\ninitial begin #1; if (q !== 1) $display(\"结果错误\"); end\nendmodule"
        .replace("\n", "\r\n").encode(encoding))
    report = check_testbench([str(path)], "tb")
    assert [(h.line, h.what) for h in report.prints] == [(2, "$display")]


def test_undecodable_bytes_do_not_matter(tmp_path):
    path = tmp_path / "tb.v"
    path.write_bytes(b"module tb; // \xff\xfe\x81\ninitial forever x = 1;\nendmodule\n")
    assert [h.line for h in check_testbench([str(path)], "tb").stuck] == [2]


def test_large_and_missing_files_are_listed(tmp_path, monkeypatch):
    monkeypatch.setattr(testbench_check, "MAX_FILE_BYTES", 100)
    big = tmp_path / "big.sv"
    big.write_text("module tb; initial assert (a); endmodule\n" + "// x\n" * 100)
    small = tmp_path / "tb.sv"
    small.write_text("module tb; initial #1 $finish; endmodule")
    report = check_testbench([str(small), str(big), str(tmp_path / "gone.sv")], "tb")
    text = format_testbench_report(report)
    assert "big.sv 太大" in text and "gone.sv 读不了" in text
    assert "不能确定" in text and "自动检查: 没有。" not in text


def test_encrypted_file_is_not_judged(tmp_path):
    path = tmp_path / "vip.sv"
    path.write_text("`pragma protect begin_protected\nforever \"abc\n")
    assert "是加密的" in "".join(check_testbench([str(path)]).unchecked)


@pytest.mark.parametrize("body", [
    "initial begin if (a) $error(\"x\"); ",
    "initial begin ) end initial assert (a);",
    "initial case (a) endmodule $error(\"x\");",
    "initial begin " + "if (a) begin " * 400 + "$error(\"x\");" + " end" * 400 + " end",
])
def test_unrecognized_structure_is_not_called_missing(check, body):
    """结构没认出来时,不能说没有检查,也不能报循环。"""
    report = check(body)
    assert report.checks and not _loops(report)
    assert "没有检查里面的循环" in format_testbench_report(report)


def test_time_is_bounded_on_a_big_file(tmp_path):
    path = tmp_path / "tb.sv"
    block = "initial begin if (a) begin x = (b[3:0] + 8'hff); end else #5 y <= {a, b}; end\n"
    path.write_text("module tb;\n" + block * 11_000 + "endmodule\n")
    started = time.monotonic()
    assert check_testbench([str(path)], "tb").files
    assert time.monotonic() - started < 20


def test_never_says_passed(check):
    for body in ("initial assert (a);", "initial $finish;", "initial if (!a) $display(\"FAIL\");"):
        report = check(body)
        text = format_testbench_report(report) + conclusion_note(report)
        assert "通过" not in text and "PASS" not in text


# ---- VHDL ---- #

def _vhdl(check, body, head="entity tb is end tb;"):
    return check(f"library ieee;\nuse std.env.all;\n{head}\narchitecture a of tb is\nbegin\n"
                 f"p: process begin\n{body}\nend process;\nend a;\n", name="tb.vhd", wrap=False)


def test_vhdl_check_and_finish(check):
    report = _vhdl(check, 'wait for 10 ns;\nassert q = "01" report "bad;" severity error;\nfinish;')
    assert [(h.line, h.what) for h in report.checks] == [(8, "assert ... severity error")]
    assert [h.what for h in report.finishes] == ["finish"]
    assert "VHDL 文件没有检查循环" in format_testbench_report(report)


@pytest.mark.parametrize(("body", "checks", "finishes"), [
    ('assert false report "end of simulation" severity failure;', 0, 1),
    ('report "done" severity failure;', 0, 1),
    ('assert q = 1;', 1, 0),
    ('if q /= 1 then report "bad" severity error; end if;', 1, 0),
    ('if q /= 1 then assert false report "mismatch" severity failure; end if;', 1, 0),
    ('if a = 1 then x := 1; end if; assert false severity failure;', 0, 1),
    ('if n = 9 then report "Simulation done, not a failure" severity failure; end if;', 0, 1),
    ('assert false report "start" severity note;', 0, 0),
    ('report "value " & integer\'image(x);', 0, 0),
    ('-- assert q = 1;\nwait;', 0, 0),
    ('x := \'"\'; -- assert q = 1; "', 0, 0),
])
def test_vhdl_statements(check, body, checks, finishes):
    report = _vhdl(check, body)
    assert (len(report.checks), len(report.finishes)) == (checks, finishes)


def test_vhdl_without_finish_is_conditional(check):
    text = format_testbench_report(_vhdl(check, "wait;"))
    assert "如果有一直翻转的时钟" in text and "$finish" not in text


# ---- 从一批文件里挑出 testbench ---- #

@pytest.mark.parametrize(("text", "found"), [
    ("module tb; initial #1 $finish; endmodule", True),
    ("module tb (); initial #1 $finish; endmodule", True),
    ("module tb #(parameter N = (1+2)) (); initial #1; endmodule", True),
    ("module top(input clk, output reg q); initial q = 0; endmodule", False),
    ("module top(a, b); input a; output b; initial $readmemh(\"a\", m); endmodule", False),
    ("module shell; top u(); endmodule", False),
    ("module glbl (); initial GSR = 1; endmodule", False),
    ("// module tb; initial\nmodule top(input a); endmodule", False),
    ("package p; endpackage", False),
])
def test_find_testbenches(tmp_path, text, found):
    path = tmp_path / "a.v"
    path.write_text(text)
    assert bool(find_testbenches([str(path)])) == found


def test_mixed_files_ignore_the_design(tmp_path):
    design, tb = tmp_path / "top.v", tmp_path / "tb.v"
    design.write_text("module top(input clk); always begin end endmodule")
    tb.write_text("module tb; top u(.clk(clk)); initial #5 $finish; endmodule")
    text = check_mixed_files([str(design), str(tb)])
    assert "检查了: tb.v(仿真顶层 tb)" in text and "top.v" not in text
    assert check_mixed_files([str(design)]) == ""


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r\r\n", "\r"])
def test_line_numbers_do_not_depend_on_line_endings(tmp_path, newline):
    """文件被错误转换过时换行是 \\r\\r\\n,以前行号会翻倍。"""
    path = tmp_path / "tb.v"
    lines = ["module tb;", "reg a = 0;", "initial forever a = ~a;", "endmodule", ""]
    path.write_bytes(newline.join(lines).encode())
    assert [h.line for h in check_testbench([str(path)], "tb").stuck] == [3]
