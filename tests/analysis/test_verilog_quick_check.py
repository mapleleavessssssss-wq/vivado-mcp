"""verilog_quick_check 单元测试。"""

from pathlib import Path

import pytest

from vivado_mcp.analysis.verilog_quick_check import (
    format_report,
    quick_check_verilog,
)


@pytest.fixture
def tmp_v(tmp_path: Path):
    def _make(name: str, content: str) -> Path:
        p = tmp_path / name
        p.write_text(content, encoding="utf-8")
        return p
    return _make


class TestEndmodule:
    def test_missing_endmodule_error(self, tmp_v):
        p = tmp_v("foo.v", "module foo(); // 忘了 endmodule\n")
        r = quick_check_verilog(p)
        assert any(i.rule == "MISSING_ENDMODULE" for i in r.errors)

    def test_endmodule_present_ok(self, tmp_v):
        p = tmp_v("foo.v", "module foo();\nendmodule\n")
        r = quick_check_verilog(p)
        assert all(i.rule != "MISSING_ENDMODULE" for i in r.issues)


class TestModuleName:
    def test_name_mismatch_warning(self, tmp_v):
        p = tmp_v("foo.v", "module bar();\nendmodule\n")
        r = quick_check_verilog(p)
        assert any(i.rule == "MODULE_NAME_MISMATCH" for i in r.warnings)

    def test_name_match_ok(self, tmp_v):
        p = tmp_v("top.v", "module top();\nendmodule\n")
        r = quick_check_verilog(p)
        assert all(i.rule != "MODULE_NAME_MISMATCH" for i in r.issues)

    def test_no_module_error(self, tmp_v):
        p = tmp_v("foo.v", "// 注释而已,没有 module\n")
        r = quick_check_verilog(p)
        assert any(i.rule == "NO_MODULE" for i in r.errors)


class TestBracketBalance:
    def test_paren_mismatch_detected(self, tmp_v):
        p = tmp_v("foo.v", "module foo(input clk;\nendmodule\n")  # 少 )
        r = quick_check_verilog(p)
        assert any(i.rule == "PAREN_MISMATCH" for i in r.errors)

    def test_balanced_ok(self, tmp_v):
        p = tmp_v("foo.v", "module foo(input clk);\nendmodule\n")
        r = quick_check_verilog(p)
        assert all(i.rule != "PAREN_MISMATCH" for i in r.issues)

    def test_comment_braces_ignored(self, tmp_v):
        """注释里的括号不应计数,避免误报。"""
        p = tmp_v("foo.v", "module foo();\n// 这里(括号)不算\nendmodule\n")
        r = quick_check_verilog(p)
        assert all(
            i.rule not in ("PAREN_MISMATCH", "BRACE_MISMATCH", "BRACKET_MISMATCH")
            for i in r.issues
        )


class TestEmpty:
    def test_empty_file_warning(self, tmp_v):
        p = tmp_v("foo.v", "")
        r = quick_check_verilog(p)
        assert any(i.rule == "EMPTY_FILE" for i in r.warnings)

    def test_missing_file(self, tmp_path):
        r = quick_check_verilog(tmp_path / "does_not_exist.v")
        assert any(i.rule == "FILE_NOT_FOUND" for i in r.errors)


class TestFormat:
    def test_pass_returns_empty(self, tmp_v):
        p = tmp_v("foo.v", "module foo();\nendmodule\n")
        r = quick_check_verilog(p)
        assert format_report(r) == ""

    def test_fail_returns_text(self, tmp_v):
        p = tmp_v("foo.v", "module foo(;\n")  # 缺 endmodule + 括号错
        r = quick_check_verilog(p)
        text = format_report(r)
        assert "FAIL" in text
        assert "MISSING_ENDMODULE" in text or "PAREN_MISMATCH" in text


class TestNoFalseErrors:
    """合法代码不能报 error:保存钩子会据此让 AI 去改本来正确的文件。"""

    @pytest.mark.parametrize("name,text", [
        # 行注释里的 /* 不是块注释开头(IEEE 1800-2017 5.4)
        ("foo.v", "// 编译 rtl/*.v\nmodule foo(input a);\nendmodule\n/* 结束 */\n"),
        # 字符串里的 // 和括号不参与检查
        ("foo.v", 'module foo;\ninitial $display("http://x.y (%0d)", 1);\nendmodule\n'),
        ("foo.v", 'module foo;\ninitial $display("[%0t] :( {", $time);\nendmodule\n'),
        ("foo.v", 'module foo;\ninitial $display("a\\"(b", 1);\nendmodule\n'),
        ("foo.v", 'module foo;\ninitial $display("/* (", 1);\nendmodule\n'),
        # module 以外的合法顶层声明(IEEE 1800-2017 3.2、3.12.1)
        ("foo_pkg.sv", "package foo_pkg;\n  typedef logic [3:0] nib_t;\nendpackage\n"),
        ("bus_if.sv", "interface bus_if (input logic clk);\nendinterface : bus_if\n"),
        ("item.sv", "class item;\n  rand int x;\nendclass\n"),
        ("tb.sv", "program automatic tb;\nendprogram\n"),
        ("mux.v", "primitive mux (o, a);\noutput o; input a;\ntable 0:0; endtable\n"
                  "endprimitive\n"),
        ("foo.sv", "module automatic foo;\nendmodule\n"),
        ("foo.v", "macromodule foo;\nendmodule\n"),
        # 只含编译指令的公共头文件
        ("defs.v", "`ifndef DEFS\n`define DEFS\n`define W 8\n"
                   "`define MAX(a, b) \\\n  ((a) > (b) ? (a) : (b))\n`endif\n"),
    ])
    def test_legal_source_passes(self, tmp_v, name, text):
        assert quick_check_verilog(tmp_v(name, text)).issues == []

    @pytest.mark.parametrize("text,rule", [
        ("package foo;\n  typedef logic t;\n", "MISSING_ENDMODULE"),
        ("module foo;\n/* 没有结束\nendmodule\n", "MISSING_ENDMODULE"),
        ('module foo;\ninitial $display("(", (1);\nendmodule\n', "PAREN_MISMATCH"),
        ("`define W 8\nassign a = b;\n", "NO_MODULE"),
        ("interface foo;\nendinterface\nmodule bar;\n", "MISSING_ENDMODULE"),
    ])
    def test_real_errors_still_reported(self, tmp_v, text, rule):
        report = quick_check_verilog(tmp_v("foo.sv", text))
        assert rule in [i.rule for i in report.errors]
