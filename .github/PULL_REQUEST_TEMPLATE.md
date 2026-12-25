<!-- 感谢贡献！提交前请逐条确认 -->

## 改动说明

<!-- 一句话讲清楚做了什么、为什么 -->

## 关联 issue

<!-- 例如 Closes #12 / Refs #34;无则填"无" -->

## 自检清单

- [ ] 运行过 `pytest`，全部通过
- [ ] 运行过 `ruff check src/ tests/`，没有新增警告
- [ ] 如果改了行为，新增或更新了对应的测试
- [ ] 如果改了用户能看到的行为，更新了 README、`docs/`（中英文都要改）和 `CHANGELOG.md`
- [ ] 如果改了 `src/vivado_mcp/vivado/` 或 `tcl_scripts.py`，读过 `CONTRIBUTING.md` 的“Tcl 协议规则”
- [ ] 如果新增了 MCP 工具，确认过用 `run_tcl` 做不到（见 README“少即是多”一节）

## 在真实 Vivado 上的验证（可选，建议填写）

<!--
如果改了和 Vivado 交互的代码，请写明 Vivado 版本、调用过程和输出，例如：
- Vivado 2019.1
- Project: basys3_uart
- 调用序列:run_synthesis → get_critical_warnings → ...
- 输出片段:...
-->
