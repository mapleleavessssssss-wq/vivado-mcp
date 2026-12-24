<p align="center">
  <img src="https://raw.githubusercontent.com/mapleleavessssssss-wq/vivado-mcp/main/docs/assets/hero.svg" width="100%" alt="vivado-mcp：让 AI 直接操作你的 Vivado">
</p>

<p align="center">
  <b>简体中文</b> · <a href="https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/README.en.md">English</a>
</p>

<p align="center">
  <a href="https://pypi.org/project/vivado-mcp/"><img src="https://img.shields.io/pypi/v/vivado-mcp" alt="PyPI"></a>
  <a href="https://pypi.org/project/vivado-mcp/"><img src="https://img.shields.io/pypi/pyversions/vivado-mcp" alt="Python"></a>
  <a href="https://github.com/mapleleavessssssss-wq/vivado-mcp/actions/workflows/ci.yml"><img src="https://github.com/mapleleavessssssss-wq/vivado-mcp/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/LICENSE"><img src="https://img.shields.io/github/license/mapleleavessssssss-wq/vivado-mcp" alt="License"></a>
</p>

**vivado-mcp 让 AI 助手直接操作你电脑上的 Vivado。**

装好以后，在 Claude Code、Codex 或 Cursor 里用平常说话的方式提要求就行。AI 会去跑综合和实现、分析时序、检查约束、把比特流下载到板子上。遇到报错，它会解释原因，并给出修改办法。

<p align="center">
  <img src="https://raw.githubusercontent.com/mapleleavessssssss-wq/vivado-mcp/main/docs/assets/demo.svg" width="860" alt="演示：AI 查出 Bank 内电平标准冲突，补齐约束后重跑，确认 3 条错误全部消除">
</p>

<p align="center"><sub>节选自一次真实的排错过程，完整对话见<a href="https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/docs/EXAMPLES.md">实机示例</a></sub></p>

## 安装

需要 Windows 或 Linux、Python 3.10 以上，并且 Vivado 装在同一台电脑上。

```bash
python -m pip install vivado-mcp
vivado-mcp doctor --fix
```

第二条命令会找到你的 Vivado，在它的启动脚本里加一小段代码，让 AI 能连上图形界面，然后写好 Claude Code 和 Codex 的配置。修改前会备份原文件。以后不想用了，运行 `vivado-mcp uninstall` 就能撤销对 Vivado 的改动。

最后重启 AI 助手，对它说：

> 打开 Vivado 图形界面，告诉我版本号。

如果 Vivado 打开了，AI 也报出了版本号，就说明一切正常。

<details>
<summary>使用 Cursor 或其他客户端（手动配置）</summary>

Cursor 的配置文件是项目里的 `.cursor/mcp.json`，或用户目录下的 `~/.cursor/mcp.json`。Claude Code 的是 `~/.claude.json`。在 `mcpServers` 里加入：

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

Codex 的配置文件是 `~/.codex/config.toml`：

```toml
[mcp_servers.vivado]
command = "python"
args = ["-m", "vivado_mcp"]

[mcp_servers.vivado.env]
VIVADO_PATH = "D:/Xilinx/Vivado/2019.1/bin/vivado.bat"
```

- 把 `VIVADO_PATH` 改成你自己的路径。如果 Vivado 装在默认位置，或者它的 `bin` 目录已经在 `PATH` 里，可以省略这一项。
- 如果电脑上有多个 Python，请把 `python` 换成安装了 vivado-mcp 的那个解释器的完整路径。
- 如果想让 AI 连接你手动打开的 Vivado，还要运行一次 `vivado-mcp install`。

</details>

<details>
<summary>从源码安装</summary>

```bash
git clone https://github.com/mapleleavessssssss-wq/vivado-mcp.git
cd vivado-mcp
python -m pip install -e ".[dev]"
```

</details>

## 能做什么

| 你可以这样问 | AI 会做什么 |
|---|---|
| 实现失败了，帮我看看原因 | 从日志里找出真正的错误，说明原因和修改办法 |
| 时序没过，该怎么改？ | 列出最差的路径，判断是时钟偏斜、高扇出、跨时钟域、组合逻辑过长还是 IO 未打拍，并给出对应的 Tcl 命令 |
| 这次改动让时序变好了吗？ | 与之前保存的结果比较建立时间、保持时间和脉冲宽度 |
| 现在可以烧板了吗？ | 检查布线、时序和严重警告，然后给出结论：可以、有风险，或不可以 |
| 检查一下这个 XDC 文件 | 找出引脚冲突、缺失的电平标准和时钟周期，后两种可以自动补上。不需要打开 Vivado |
| 这段时间里握手成功了吗？ | 在 VCD 波形里查信号的值和 X/Z，以及几个信号同时满足条件的时刻 |
| 帮我分析这份时序报告 | 直接读取 `.rpt` 文件，不需要打开工程 |
| 我刚接手这个工程，从哪里开始？ | 列出器件型号、顶层模块、源文件、IP 和运行状态，并建议下一步 |

没有列在这里的操作，AI 会自己写 Tcl 来完成。各场景的参数和更多例子见[调试指南][diagnostics]。

## 为什么不让 AI 直接写 Tcl

写 Tcl 只是一部分工作。更麻烦的是读懂结果、判断能不能继续，这正是 vivado-mcp 补上的部分：

- **先整理报告，再交给 AI。** 几百行的报告会变成 JSON 或简短的摘要，既省上下文，也不容易读错。
- **常见错误有现成的答案。** 内置 18 种 Vivado 错误编号的原因和修复步骤。
- **证据不足时不会说“通过”。** 报告缺少数据，或者还没有布线，都会明确写出来。
- **生成比特流前先检查。** 发现严重警告时默认停下，由你决定是否继续。
- **耗时的任务可以放到后台。** 综合和实现运行期间，你可以继续聊别的，随时询问进度。
- **Vivado 卡住或退出时有据可查。** 可以看到弹窗标题、退出码和相关日志。

## 三种连接方式

| 方式 | 什么时候用 |
|---|---|
| `gui`（默认） | 想看着 Vivado 工作。已经有打开并可以连接的 Vivado 时会直接使用它，否则新开一个 |
| `tcl` | 不需要图形界面，例如批量运行或放在 CI 里 |
| `attach` | 只连接你手动打开的 Vivado，不会新开。需要事先运行过 `vivado-mcp install` |

## 少即是多：只有 32 个工具

一行 Tcl 就能完成的事，AI 自己会写，用 `run_tcl` 执行即可，不必再包一层。所以这里只保留 Tcl 不擅长的部分：

| 用途 | 工具 |
|---|---|
| 执行 Tcl | `run_tcl` `safe_tcl` |
| 管理会话 | `start_session` `stop_session` `list_sessions` |
| 设计流程 | `run_synthesis` `run_implementation` `get_run_progress` `generate_bitstream` `program_device` |
| 了解工程 | `get_project_info` `get_next_suggestion` `get_pre_commit_summary` |
| 诊断与检查 | `get_critical_warnings` `check_bitstream_readiness` `verify_io_placement_tool` `xdc_lint` `xdc_auto_fix` `verilog_compile_check` |
| 分析报告 | `get_timing_report` `get_cdc_report` `get_utilization_report` `get_io_report` |
| IP | `inspect_ip_params` `compare_xci` `get_ip_status` |
| 离线读取文件 | `parse_xpr` `parse_bit_header` `parse_ltx` |
| 波形 | `query_waveform` `set_wave_zoom` `set_wave_analog` |

此外还有 11 个工作流 Prompt 和 5 个 [Skills][skills]，用来规定时序收敛、CDC 审查、ILA 抓波形这类任务的步骤和完成标准。详细说明见[工具参考][tools]。

如果你用 Claude Code，还可以配置 [Hook][hooks]：保存 XDC 或 Verilog 文件时自动检查，生成比特流前先征求你的同意。

## 遇到问题

先运行自检。它只检查，不修改任何东西，并会指出哪里有问题、该怎么修：

```bash
vivado-mcp doctor
```

| 现象 | 解决办法 |
|---|---|
| 找不到 Vivado | 把环境变量 `VIVADO_PATH` 设为 `vivado.bat` 的完整路径（Linux 上是 `vivado`） |
| 提示没有写入权限 | Vivado 装在 `C:\Program Files` 这类受保护的目录时，请用管理员身份打开终端再运行 |
| 9999 端口被占用 | 运行 `vivado-mcp install --port 9998`，然后告诉 AI 使用 9998 端口 |
| Vivado 启动失败或超时 | 查看报错中列出的两份日志。也可以先手动打开 Vivado，再让 AI 用 `attach` 方式连接 |

启动日志默认保存在系统临时目录的 `vivado-mcp/logs` 里，可以用环境变量 `VIVADO_MCP_LOG_DIR` 改到别处。

如果还是解决不了，请运行下面的命令，把输出贴到 [issue](https://github.com/mapleleavessssssss-wq/vivado-mcp/issues/new/choose) 里：

```bash
vivado-mcp doctor --report
```

报告包含版本信息、自检结果和最近一次的启动日志，其中的用户名、主机名和授权服务器地址会自动隐去。日志里可能还有工程路径，提交前请检查一遍。

## 支持的 Vivado 版本

| 版本 | 测试情况 |
|---|---|
| 2019.1 | **主要支持的版本。** 作者长期使用，三种连接方式和完整流程都测试过 |
| 2018.3 | 社区验证过部分功能（[PR #1](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/1)） |
| 2022.2 | 社区在 Windows 10 上使用过图形界面和 XSim（[Issue #2](https://github.com/mapleleavessssssss-wq/vivado-mcp/issues/2)），没有做过完整测试 |
| 2025.1 及以后 | 能识别新的安装目录结构，还没有在真实环境中测试 |
| 其他版本 | 预计可以使用，但没有逐一测试 |

AI 执行的命令拥有你当前用户的权限，请像对待自己敲的命令一样对待它们。

## 文档

- [工具参考][tools]：全部工具、连接方式、工作流 Prompt、命令行和架构
- [实机示例][examples]：从实现失败到烧板的完整对话
- [调试指南][diagnostics]：时序对比、CDC、VCD 波形和 Skills
- [Claude Code Hook][hooks]：可以直接复制的配置
- [IP 调试手册][ip-debug]：PCIe GT 引脚映射、XCI 对比
- [更新日志][changelog] · [从 0.1 升级到 0.2][migration] · [0.1.0 审计报告][audit]

## 参与开发

运行测试不需要安装 Vivado：

```bash
python -m pip install -e ".[dev]"
pytest
ruff check src/ tests/
```

提交代码前，请先阅读[贡献指南][contributing]。

## 贡献者

感谢每一位提交代码和反馈问题的人：

| 贡献者 | 贡献 |
|---|---|
| [@czaozhiyuan](https://github.com/czaozhiyuan) | 兼容 Vivado 2018.x 只有 IPDEF 的 IP 元数据（[PR #1](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/1)） |
| [@Sapient610](https://github.com/Sapient610) | 迁移到 MCP Python SDK 2.x（[PR #3](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/3)） |
| [@lingshuncangqiong](https://github.com/lingshuncangqiong) | 增强 GUI 启动日志（[PR #5](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/5)） |
| [@vishalhabib99](https://github.com/vishalhabib99) | 让可选的工具参数接受 null（[PR #7](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/7)） |
| [@SamZhu19921116](https://github.com/SamZhu19921116) | 反馈 GUI 模式下 `launch_simulation` 失败（[Issue #2](https://github.com/mapleleavessssssss-wq/vivado-mcp/issues/2)） |
| [@xieshirley](https://github.com/xieshirley) | 反馈 GUI 启动失败，并提供了对照实验（[Issue #6](https://github.com/mapleleavessssssss-wq/vivado-mcp/issues/6)） |

## 许可证

[Apache License 2.0][license]

[tools]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/docs/TOOLS.md
[examples]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/docs/EXAMPLES.md
[diagnostics]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/docs/DIAGNOSTICS_GUIDE.md
[hooks]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/docs/CLAUDE_CODE_HOOKS.md
[ip-debug]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/docs/IP_DEBUG_GUIDE.md
[skills]: https://github.com/mapleleavessssssss-wq/vivado-mcp/tree/main/skills
[changelog]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/CHANGELOG.md
[migration]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/docs/MIGRATION_0.1_to_0.2.md
[audit]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/docs/AUDIT_REPORT.md
[contributing]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/CONTRIBUTING.md
[license]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/LICENSE
