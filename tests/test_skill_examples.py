"""分发 Skill 的 MCP 示例必须与真实公开工具签名一致。"""

import ast
import inspect
import re
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SKILLS = sorted((PROJECT_ROOT / "skills").glob("*/SKILL.md"))


def _tool_signatures() -> dict[str, inspect.Signature]:
    """从工具注册源码读取签名，不需要 Vivado 或执行示例。"""
    signatures = {}
    for path in (PROJECT_ROOT / "src" / "vivado_mcp" / "tools").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not any(
                isinstance(decorator, ast.Call)
                and ast.unparse(decorator.func) == "mcp.tool"
                for decorator in node.decorator_list
            ):
                continue
            required_count = len(node.args.args) - len(node.args.defaults)
            parameters = [
                inspect.Parameter(
                    argument.arg,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    default=inspect.Parameter.empty if index < required_count else None,
                )
                for index, argument in enumerate(node.args.args)
            ]
            signatures[node.name] = inspect.Signature(parameters)
    return signatures


@pytest.mark.parametrize("skill_path", SKILLS, ids=lambda path: path.parent.name)
def test_skill_examples_bind_to_public_tools(skill_path):
    """接口变更不能让分发的示例引用未知工具、参数或缺少必需输入。"""
    signatures = _tool_signatures()
    examples = re.findall(r"```python\n(.*?)```", skill_path.read_text(encoding="utf-8"), re.S)

    assert examples, f"{skill_path.name}: no public tool examples"
    for example in examples:
        for statement in ast.parse(example).body:
            assert isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call)
            call = statement.value
            assert isinstance(call.func, ast.Name) and call.func.id in signatures
            signatures[call.func.id].bind(
                *(ast.literal_eval(argument) for argument in call.args),
                **{keyword.arg: ast.literal_eval(keyword.value) for keyword in call.keywords},
            )


def _message_texts() -> list[tuple[str, str]]:
    """源码里的全部字符串和用户文档,返回 [(位置, 文字)]。f-string 里的变量换成 \\0。"""
    texts = []
    for path in (PROJECT_ROOT / "src" / "vivado_mcp").rglob("*.py"):
        nodes = list(ast.walk(ast.parse(path.read_text(encoding="utf-8"))))
        pieces = {id(part) for n in nodes if isinstance(n, ast.JoinedStr) for part in n.values}
        for node in nodes:
            if isinstance(node, ast.JoinedStr):
                text = "".join(
                    part.value if isinstance(part, ast.Constant) else "\0" for part in node.values
                )
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = "" if id(node) in pieces else node.value
            else:
                continue
            texts.append((f"{path.name}:{node.lineno}", text))
    for path in [*PROJECT_ROOT.glob("README*.md"), *PROJECT_ROOT.glob("docs/*.md"), *SKILLS]:
        texts.append((path.name, path.read_text(encoding="utf-8")))
    # 自动修复写进 XDC 的标记,后面跟的是日期,不是工具调用
    return [(where, text) for where, text in texts if not text.startswith("# auto-fixed by")]


def _call_arguments(text: str) -> str | None:
    """取出开头这对括号里的内容;括号没有配对时返回 None。"""
    depth, quote = 0, ""
    for i, ch in enumerate(text):
        if quote:
            quote = "" if ch == quote and text[i - 1] != "\\" else quote
        elif ch in "'\"":
            quote = ch
        else:
            depth += (ch in "([{") - (ch in ")]}")
            if depth == 0:
                return text[1:i]
    return None


def _wrong_calls(text: str, signatures: dict[str, inspect.Signature]) -> list[str]:
    """文字里写错的工具调用:没有括号、参数名不存在、缺少必填参数、括号没有配对。"""
    names = "|".join(signatures)
    wrong = re.findall(rf"\b(?:{names})[ \t]+(?:['\"\0]|\w+_\d+\b)[^\n]{{0,30}}", text)
    for match in re.finditer(rf"\b({names})\((?![\u4e00-\u9fff])", text):
        arguments = _call_arguments(text[match.end() - 1:])
        shown = f"{match[1]}({arguments})"
        try:
            if arguments is None:
                raise SyntaxError("括号没有配对")
            # 引号后面的变量是整段“, session_id=...”,也可能为空
            arguments = re.sub("(?<=['\"])\0$", "", arguments).replace("\0", "X")
            arguments = re.sub(r"<[^<>]+>", "X", arguments)  # <命令> 这样的占位
            # 括号里是说明文字,或者是参数的类型
            if re.fullmatch(r"[^'\"=]*[\u4e00-\u9fff][^'\"=]*|\w+: \w+", arguments):
                continue
            # 末尾的省略号表示还有别的参数,只检查写出来的
            arguments, more = re.subn(r"(?:^|,)\s*(?:\.\.\.|…)\s*$", "", arguments)
            call = ast.parse(f"f({arguments})", mode="eval").body
            signature = signatures[match[1]]
            (signature.bind_partial if more else signature.bind)(
                *call.args, **{k.arg: k.value for k in call.keywords if k.arg}
            )
        except (SyntaxError, TypeError) as e:
            wrong.append(f"{shown}: {e}")
    return wrong


def test_tool_calls_in_messages_are_valid():
    """提示里写的工具调用要能照抄:以前有 get_critical_warnings impl_1 这样的写法。"""
    signatures = _tool_signatures()
    texts = _message_texts()
    assert sum("run_tcl(" in text for _, text in texts) > 20  # 确实读到了提示文字
    wrong = [f"{where} {call}" for where, text in texts for call in _wrong_calls(text, signatures)]
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize("text,ok", [
    ("请运行 get_critical_warnings(run_name='\0') 查看", True),
    ("check_bitstream_readiness(impl_run='\0'\0)", True),
    ("run_tcl(\"report_io -return_string\")", True),
    ("用 get_timing_report 查看", True),
    ("run_tcl(…)", True),
    ("run_tcl(...)", True),
    ("get_critical_warnings(run_name='impl_1', ...)", True),
    ("get_critical_warnings(run_name='impl_1', …)", True),
    ("run_tcl(<命令>)", True),
    ("run_tcl(command=<命令>)", True),
    ("run_tcl(command: str)", True),
    ("xdc_lint(XDC 静态检查)", True),
    ("get_critical_warnings(run='impl_1', ...)", False),
    ("get_critical_warnings(run=<名称>)", False),
    ("get_critical_warnings \0 查看", False),
    ("get_critical_warnings impl_1", False),
    ("run_tcl 'get_runs'", False),
    ("get_critical_warnings(run='impl_1')", False),
    ("program_device()", False),
    ("get_run_progress('synth_1' 或 'impl_1')", False),
])
def test_wrong_tool_calls_are_recognized(text, ok):
    assert (_wrong_calls(text, _tool_signatures()) == []) == ok
