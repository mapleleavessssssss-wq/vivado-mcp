"""README 和工具参考必须与实际注册的工具一致，避免新增工具后文档悄悄过期。"""

import re
from pathlib import Path

import pytest

from vivado_mcp.server import mcp

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
TOOLS_DOC = (ROOT / "docs" / "TOOLS.md").read_text(encoding="utf-8")


def _section(text: str, heading: str) -> str:
    """取某个二级标题下的正文。"""
    match = re.search(rf"^## {heading}.*?\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    assert match, f"找不到章节: {heading}"
    return match.group(1)


def _table_names(section: str, column: int) -> list[str]:
    """取表格某一列里反引号包着的名字。"""
    rows = [line.split("|") for line in section.splitlines() if line.startswith("|")]
    return [name for row in rows for name in re.findall(r"`(\w+)`", row[column])]


async def test_tool_tables_match_registered_tools():
    registered = sorted(tool.name for tool in await mcp.list_tools())
    assert sorted(_table_names(_section(README, "少即是多"), 2)) == registered
    assert sorted(_table_names(_section(TOOLS_DOC, "工具列表"), 1)) == registered
    assert f"为什么只有 {len(registered)} 个工具" in README


async def test_prompt_table_matches_registered_prompts():
    registered = sorted(prompt.name for prompt in await mcp.list_prompts())
    assert sorted(_table_names(_section(TOOLS_DOC, "工作流 Prompts"), 1)) == registered
    assert f"{len(registered)} 个工作流 Prompt" in README


@pytest.mark.parametrize("page", ["README.md", *(f"docs/{p.name}" for p in ROOT.glob("docs/*.md"))])
def test_relative_links_exist(page):
    path = ROOT / page
    text = path.read_text(encoding="utf-8")
    links = re.findall(r"\]\(([^)\s]+)\)", text) + re.findall(r'(?:href|src)="([^"]+)"', text)
    # 图片用 main 分支的绝对地址，这样 PyPI 页面也能显示；检查时换回仓库内的路径。
    raw = "https://raw.githubusercontent.com/mapleleavessssssss-wq/vivado-mcp/main/"
    for link in links:
        if link.startswith(raw):
            target = ROOT / link.removeprefix(raw)
        elif re.match(r"[a-z]+:|#", link):
            continue
        else:
            target = path.parent / link.split("#")[0]
        assert target.exists(), f"{page} 里的链接失效: {link}"
