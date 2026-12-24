<p align="center">
  <img src="https://raw.githubusercontent.com/mapleleavessssssss-wq/vivado-mcp/main/docs/assets/hero.svg" width="100%" alt="vivado-mcp：让 AI 直接操作你的 Vivado">
</p>

<p align="center">
  <a href="https://pypi.org/project/vivado-mcp/"><img src="https://img.shields.io/pypi/v/vivado-mcp" alt="PyPI"></a>
  <a href="https://pypi.org/project/vivado-mcp/"><img src="https://img.shields.io/pypi/pyversions/vivado-mcp" alt="Python"></a>
  <a href="https://github.com/mapleleavessssssss-wq/vivado-mcp/actions/workflows/ci.yml"><img src="https://github.com/mapleleavessssssss-wq/vivado-mcp/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/mapleleavessssssss-wq/vivado-mcp" alt="License"></a>
</p>

<p align="center">
  <a href="#三步跑起来">安装</a> ·
  <a href="#你可以这样说">能做什么</a> ·
  <a href="#遇到问题">遇到问题</a> ·
  <a href="docs/TOOLS.md">全部工具</a> ·
  <a href="docs/EXAMPLES.md">实机示例</a> ·
  <a href="CHANGELOG.md">更新日志</a>
</p>

你跟 Claude Code、Codex、Cursor 说要做什么，它在**你自己电脑上的 Vivado** 里做完：跑综合和实现，读时序和 CDC 报告，查约束，看波形，烧板子。Vivado 报的错会翻成中文，附上改法。

> **English:** Drive your local Xilinx/AMD Vivado from any MCP client. It runs synthesis and implementation, turns timing, CDC and utilization reports into structured data, explains critical warnings, and programs the board. Tool output is in Chinese.

<p align="center">
  <img src="https://raw.githubusercontent.com/mapleleavessssssss-wq/vivado-mcp/main/docs/assets/demo.svg" width="860" alt="演示：AI 查出 Bank 电压冲突，补上约束重跑，确认 3 条错误全部消除">
</p>

## 三步跑起来

先准备好：Windows 或 Linux，Python 3.10 以上，本机已装 Vivado。

**1. 安装**

```bash
python -m pip install vivado-mcp
```

**2. 自动配置**

```bash
vivado-mcp doctor --fix
```

它会找到你的 Vivado，让 GUI 启动时自动打开一个只有本机能连的端口，再写好 Claude Code 和 Codex 的配置。改文件前会备份；想撤掉 Vivado 里的改动，运行 `vivado-mcp uninstall`。

**3. 重启 AI 客户端，对它说**

```text
启动一个 GUI 会话，然后执行 Tcl: version -short
```

Vivado 打开、返回版本号，就装好了。

<details>
<summary>用 Cursor 或其他客户端，手动写配置</summary>

Cursor 写在项目里的 `.cursor/mcp.json` 或用户目录的 `~/.cursor/mcp.json`，Claude Code 写在 `~/.claude.json`，都放进 `mcpServers`：

```json
"vivado": {
  "command": "python",
  "args": ["-m", "vivado_mcp"],
  "env": {
    "VIVADO_PATH": "D:/Xilinx/Vivado/2019.1/bin/vivado.bat"
  },
  "type": "stdio"
}
```

Codex 写在 `~/.codex/config.toml`：

```toml
[mcp_servers.vivado]
command = "python"
args = ["-m", "vivado_mcp"]

[mcp_servers.vivado.env]
VIVADO_PATH = "D:/Xilinx/Vivado/2019.1/bin/vivado.bat"
```

- `VIVADO_PATH` 换成你的实际路径。Vivado 装在默认位置，或 `bin` 目录已在 `PATH` 里，可以不写。
- 电脑上有多个 Python 时，把 `python` 换成装了 vivado-mcp 的那个解释器的绝对路径。
- 想让 AI 连接你手动打开的 Vivado，再运行一次 `vivado-mcp install`。

</details>

<details>
<summary>从源码安装</summary>

```bash
git clone https://github.com/mapleleavessssssss-wq/vivado-mcp.git
cd vivado-mcp
python -m pip install -e ".[dev]"
```

</details>

## 你可以这样说

| 你说 | 它做 |
|---|---|
| 「impl 挂了，看看为什么」 | 从日志里挑出错误和严重警告，按编号归类，讲清原因和改法 |
| 「时序没过，怎么改？」 | 列出最差的路径，判断是高扇出、跨时钟、组合逻辑太长还是 IO 没打拍，给出能直接跑的 Tcl |
| 「改完 RTL，时序好了多少？」 | 和上次存的结果逐项比较 setup、hold、脉宽 |
| 「现在能烧了吗？」 | 查布线、时序和严重警告，回答可以、有风险或不行 |
| 「这个 XDC 有没有问题？」 | 不开 Vivado 就能查引脚冲突、漏写电平标准、时钟缺周期，还能自动补 |
| 「握手到底发生了没有？」 | 查 VCD 波形里那段时间的信号值、X/Z 和多信号条件 |
| 「同事发来一份时序报告」 | 直接读 `.rpt` 文件，不用打开工程 |
| 「刚接手这个工程，从哪开始？」 | 列出芯片型号、顶层、源文件、IP 和运行状态，告诉你下一步 |
| 其他任何 Vivado 操作 | 现写 Tcl 执行 |

每个场景的参数和例子见 [调试指南](docs/DIAGNOSTICS_GUIDE.md)，完整对话见 [实机示例](docs/EXAMPLES.md)。

## 比让 AI 裸写 Tcl 强在哪

- **报告读得懂。** 几百行的表格先整理成 JSON 或中文摘要，再交给 AI。
- **自带错误手册。** 18 种常见错误编号直接给出中文原因和修复步骤。
- **不会假装通过。** 报告缺数据、阶段不对，就说证据不完整，不当成通过。
- **烧板前拦一道。** 有严重警告时，默认不生成比特流。
- **长任务不占着对话。** 综合可以放到后台跑，随时问进度。
- **Vivado 出事看得见。** 被弹窗卡住或意外退出时，能看到弹窗标题、退出码和日志。

## 三种打开方式

| 方式 | 适合 |
|---|---|
| `gui`（默认） | 想看着 Vivado 干活。端口上已有连接就直接接管，没有才新开一个 |
| `tcl` | 不要界面，批量跑 |
| `attach` | 只连你手动打开的 Vivado，绝不新开。要先运行过 `vivado-mcp install` |

## 少即是多：为什么只有 32 个工具

一行 Tcl 能做的事，AI 自己会写，交给 `run_tcl` 就行。只有 Tcl 做不好的事才单独做成工具：

| 用途 | 工具 |
|---|---|
| 执行 Tcl | `run_tcl` `safe_tcl` |
| 会话 | `start_session` `stop_session` `list_sessions` |
| 流程 | `run_synthesis` `run_implementation` `get_run_progress` `generate_bitstream` `program_device` |
| 摸底 | `get_project_info` `get_next_suggestion` `get_pre_commit_summary` |
| 诊断 | `get_critical_warnings` `check_bitstream_readiness` `verify_io_placement_tool` `xdc_lint` `xdc_auto_fix` `verilog_compile_check` |
| 报告 | `get_timing_report` `get_cdc_report` `get_utilization_report` `get_io_report` |
| IP | `inspect_ip_params` `compare_xci` `get_ip_status` |
| 离线读文件 | `parse_xpr` `parse_bit_header` `parse_ltx` |
| 波形 | `query_waveform` `set_wave_zoom` `set_wave_analog` |

另有 11 个工作流 Prompt 和 5 个 [Skills](skills/)，规定时序收敛、CDC 审计、ILA 抓波这类活按什么顺序做、做到什么程度才算完。逐项说明见 [工具参考](docs/TOOLS.md)。

用 Claude Code 的话，还可以装 [Hook](docs/CLAUDE_CODE_HOOKS.md)：保存 XDC 或 Verilog 时自动检查，生成比特流前先问你。

## 遇到问题

先跑自检。它只看不改，会告诉你哪一项不对、怎么修：

```bash
vivado-mcp doctor
```

| 现象 | 怎么办 |
|---|---|
| 找不到 Vivado | 把 `VIVADO_PATH` 设成 `vivado.bat`（Linux 是 `vivado`）的完整路径 |
| 写文件没权限 | Vivado 装在 `C:\Program Files` 这类目录时，用管理员终端运行 |
| 9999 端口被占 | 运行 `vivado-mcp install --port 9998`，再让 AI 用 9998 端口启动会话 |
| GUI 启动失败或超时 | 看报错里列出的两份日志；再手动打开同一个 Vivado，让 AI 用 `attach` 方式连接 |

启动日志默认在系统临时目录的 `vivado-mcp/logs`，用 `VIVADO_MCP_LOG_DIR` 可以换地方。

还是不行，就生成一份报告，贴到 [issue](https://github.com/mapleleavessssssss-wq/vivado-mcp/issues/new/choose) 里：

```bash
vivado-mcp doctor --report
```

报告包含版本、自检结果和最近一次 GUI 启动日志，用户名、主机名和授权服务器地址已隐去。日志里可能还有工程路径，发之前看一眼。

## 支持哪些 Vivado

| 版本 | 情况 |
|---|---|
| 2019.1 | **主力版本**，作者长期实测三种打开方式和完整流程 |
| 2018.3 | 部分功能由社区验证（[PR #1](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/1)） |
| 2022.2 | 社区在 Windows 10 上用过 GUI 和 XSim（[Issue #2](https://github.com/mapleleavessssssss-wq/vivado-mcp/issues/2)），没做完整回归 |
| 2025.1 及以后 | 能找到新的安装目录（`2025.x/Vivado`），没有做过真机测试 |
| 其他 | 应该能用，没有逐个测过。先跑一遍上面的第 3 步 |

命令在你的用户权限下执行，Vivado 必须和 vivado-mcp 在同一台电脑上。

## 文档

- [工具参考](docs/TOOLS.md)：32 个工具、会话模式、工作流 Prompt、命令行、架构
- [调试指南](docs/DIAGNOSTICS_GUIDE.md)：时序对比、CDC、VCD 查询、Skills
- [实机示例](docs/EXAMPLES.md)：从实现失败到烧板的一轮完整对话
- [Claude Code Hook](docs/CLAUDE_CODE_HOOKS.md)：可直接复制的配置
- [IP 调试手册](docs/IP_DEBUG_GUIDE.md)：PCIe GT 映射、XCI 对比
- [更新日志](CHANGELOG.md) · [从 0.1 升级到 0.2](docs/MIGRATION_0.1_to_0.2.md) · [0.1.0 审计报告](docs/AUDIT_REPORT.md)

## 参与开发

跑测试不需要装 Vivado：

```bash
python -m pip install -e ".[dev]"
pytest
ruff check src/ tests/
```

提交代码前请看 [CONTRIBUTING](CONTRIBUTING.md)。

## 贡献者

感谢每一位提交代码和反馈问题的人：

| 贡献者 | 贡献 |
|---|---|
| [@czaozhiyuan](https://github.com/czaozhiyuan) | 兼容 Vivado 2018.x IPDEF-only IP 元数据([PR #1](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/1)) |
| [@Sapient610](https://github.com/Sapient610) | 迁移到 MCP Python SDK 2.x([PR #3](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/3)) |
| [@lingshuncangqiong](https://github.com/lingshuncangqiong) | GUI 启动日志增强([PR #5](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/5)) |
| [@vishalhabib99](https://github.com/vishalhabib99) | 可选工具参数接受 null([PR #7](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/7)) |
| [@SamZhu19921116](https://github.com/SamZhu19921116) | 反馈 GUI 模式 `launch_simulation` 失败([Issue #2](https://github.com/mapleleavessssssss-wq/vivado-mcp/issues/2)) |
| [@xieshirley](https://github.com/xieshirley) | 反馈 GUI 启动失败并提供对照实验([Issue #6](https://github.com/mapleleavessssssss-wq/vivado-mcp/issues/6)) |

## 许可证

[Apache License 2.0](LICENSE)
