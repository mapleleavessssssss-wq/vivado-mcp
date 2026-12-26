"""中英文 README 和工具参考必须与实际注册的工具一致，避免新增工具后文档悄悄过期。"""

import re
from pathlib import Path

import pytest

from vivado_mcp.analysis.warning_parser import _KNOWN_CATEGORIES
from vivado_mcp.server import mcp

ROOT = Path(__file__).resolve().parent.parent
REPO = "mapleleavessssssss-wq/vivado-mcp"
# 图片和 README 里的文档链接用 main 分支的绝对地址，这样 PyPI 页面也能用；检查时换回仓库内的路径。
MAIN_URLS = (
    f"https://raw.githubusercontent.com/{REPO}/main/",
    f"https://github.com/{REPO}/blob/main/",
    f"https://github.com/{REPO}/tree/main/",
)
PAGES = [
    "README.md",
    "README.en.md",
    *sorted(f"docs/{p.name}" for p in ROOT.glob("docs/*.md")),
]


def _read(page: str) -> str:
    return (ROOT / page).read_text(encoding="utf-8")


def _section(text: str, heading: str) -> str:
    """取某个二级标题下的正文。"""
    match = re.search(rf"^## {heading}.*?\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    assert match, f"找不到章节: {heading}"
    return match.group(1)


def _table_names(section: str, column: int) -> list[str]:
    """取表格某一列里反引号包着的名字。"""
    rows = [line.split("|") for line in section.splitlines() if line.startswith("|")]
    return [name for row in rows for name in re.findall(r"`(\w+)`", row[column])]


def _local_targets(page: str) -> list[tuple[str, Path]]:
    """取页面里指向仓库内文件的链接，返回 (原链接, 本地路径)。"""
    text = _read(page)
    links = re.findall(r"\]\(([^)\s]+)\)", text)
    links += re.findall(r'(?:href|src)="([^"]+)"', text)
    links += re.findall(r"^\[[^\]]+\]:\s*(\S+)", text, re.M)
    targets = []
    for link in links:
        prefix = next((url for url in MAIN_URLS if link.startswith(url)), None)
        if prefix:
            targets.append((link, ROOT / link.removeprefix(prefix).split("#")[0]))
        elif not re.match(r"[a-z]+:|#", link):
            targets.append((link, (ROOT / page).parent / link.split("#")[0]))
    return targets


@pytest.mark.parametrize(
    ("page", "heading", "column", "count_text"),
    [
        ("README.md", "少即是多", 2, "只有 {} 个工具"),
        ("README.en.md", "Less is more", 2, "just {} tools"),
        ("docs/TOOLS.md", "工具列表", 1, "{} 个工具"),
        ("docs/TOOLS.en.md", "Tools", 1, "{} tools"),
    ],
)
async def test_tool_tables_match_registered_tools(page, heading, column, count_text):
    registered = sorted(tool.name for tool in await mcp.list_tools())
    text = _read(page)
    assert sorted(_table_names(_section(text, heading), column)) == registered
    assert count_text.format(len(registered)) in text


@pytest.mark.parametrize(
    ("readme", "tools_doc", "heading", "count_text"),
    [
        ("README.md", "docs/TOOLS.md", "工作流 Prompt", "{} 个工作流 Prompt"),
        ("README.en.md", "docs/TOOLS.en.md", "Workflow prompts", "{} workflow prompts"),
    ],
)
async def test_prompt_table_matches_registered_prompts(readme, tools_doc, heading, count_text):
    registered = sorted(prompt.name for prompt in await mcp.list_prompts())
    assert sorted(_table_names(_section(_read(tools_doc), heading), 1)) == registered
    for page in (readme, tools_doc):
        assert count_text.format(len(registered)) in _read(page)


@pytest.mark.parametrize("page", PAGES)
def test_repo_links_exist(page):
    for link, target in _local_targets(page):
        assert target.exists(), f"{page} 里的链接失效: {link}"


@pytest.mark.parametrize("english", [page for page in PAGES if page.endswith(".en.md")])
def test_language_versions_link_to_each_other(english):
    """每个英文页都有对应的中文页，并且两边可以互相切换。"""
    chinese = english.replace(".en.md", ".md")
    for page, other in ((english, chinese), (chinese, english)):
        targets = {target.resolve() for _, target in _local_targets(page)}
        assert (ROOT / other).resolve() in targets, f"{page} 没有链接到 {other}"


@pytest.mark.parametrize("english", [page for page in PAGES if page.endswith(".en.md")])
def test_language_versions_have_same_structure(english):
    """两种语言的章节、表格行数和代码块数量要一致，防止只改了其中一边。"""

    def shape(page: str) -> tuple[list[str], int, int]:
        text = _read(page)
        prose = re.sub(r"^```.*?^```", "", text, flags=re.M | re.S)
        headings = re.findall(r"^(#+) ", prose, re.M)
        return headings, len(re.findall(r"^\|", prose, re.M)), len(re.findall(r"^```", text, re.M))

    assert shape(english) == shape(english.replace(".en.md", ".md"))


@pytest.mark.parametrize(("page", "text"), [
    ("README.md", "内置 {} 种 Vivado 错误编号"),
    ("README.en.md", "fixes for {} Vivado message IDs"),
    ("docs/TOOLS.md", "其中 {} 种附有修复建议"),
    ("docs/TOOLS.en.md", "included for {} IDs"),
])
def test_number_of_known_messages_matches_the_code(page, text):
    assert text.format(len(_KNOWN_CATEGORIES)) in _read(page)


@pytest.mark.parametrize(("page", "outdated"), [
    ("docs/EXAMPLES.md", "不比较错误"),
    ("docs/EXAMPLES.en.md", "not errors"),
])
def test_examples_say_errors_are_compared_too(page, outdated):
    """compare_with_last 也会对比错误，示例里不能说不会。"""
    assert outdated not in _read(page)
