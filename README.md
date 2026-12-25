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

装好以后，在 Claude Code 或 Codex 里用平常说话的方式提要求就行。AI 会去跑综合和实现、分析时序、检查约束、把比特流下载到板子上。遇到报错，它会解释原因，并给出修改办法。

**适合谁：** 用 Vivado 做 FPGA 开发，并且在用 Claude Code、Codex 或其他支持 MCP 的 AI 助手。Vivado 要装在同一台电脑上，支持 Windows 和 Linux。免费开源，不是 AMD 官方产品。

<p align="center">
  <img src="https://raw.githubusercontent.com/mapleleavessssssss-wq/vivado-mcp/main/docs/assets/demo.svg" width="860" alt="演示：AI 查出 Bank 内电平标准冲突，补齐约束后重跑，确认错误已经消失">
</p>

<p align="center"><sub>根据一次真实的排错过程整理，完整对话见<a href="https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/docs/EXAMPLES.md">实机示例</a></sub></p>

## 能做什么

| 你可以这样问 | AI 会做什么 |
|---|---|
| 实现失败了，帮我看看原因 | 从日志里找出真正的错误，说明原因和修改办法 |
| 时序没过，该怎么改？ | 列出最差的路径，判断是时钟偏斜、高扇出、跨时钟域、组合逻辑过长还是 IO 未打拍，并给出对应的 Tcl 命令 |
| 这次改动让时序变好了吗？ | 与之前保存的结果比较建立时间、保持时间和脉冲宽度 |
| 我跑了几个实现策略，哪个最好？ | 对比工程里已经跑完的实现 run：时序、未布通的网络数和耗时，指出哪个最好、有没有满足时序。综合结果、约束或器件不同的分开比较。不会重新运行 |
| 资源、功耗、拥塞怎么样？ | 一次查完资源占用、功耗、芯片温度和布线拥塞，先给结论，再列出最占资源的模块 |
| 现在可以烧板了吗？ | 检查布线、时序、严重警告，以及布线后的 DRC 和方法学报告，然后给出结论：可以、有风险，或不可以 |
| 仿真有没有报错？ | 读取最近一次仿真的日志，列出错误的数量、时间和位置，并说明有没有跑到 `$finish`。还会检查 testbench 有没有真的在验证结果，避免把“没有报错”当成通过 |
| 仿真一直不结束，是不是卡住了？ | 看仿真是在前进、卡住还是已经停下，说明可能的原因。你同意后只结束那一个，不用关 Vivado |
| 下载到板子上，我要用 ILA 抓波形 | 下载比特流，同时加载探针文件（`.ltx`）并列出 ILA。没有指定探针文件时，用与比特流同名的，或同一目录里唯一的一个 |
| err 拉高的时候抓一段波形 | 在开发板的 ILA 上设好触发条件，等它出现后读回数据，存成 VCD 并直接分析触发前后的变化。一直没有触发时会说明可能的原因 |
| 检查一下这个 XDC 文件 | 找出引脚冲突、缺失的电平标准和时钟周期。告诉它板卡型号，可以自动补上电平标准和板载时钟的周期。不需要打开 Vivado |
| 这段时间里握手成功了吗？ | 在 VCD 波形里查信号的值和 X/Z，以及几个信号同时满足条件的时刻 |
| 帮我分析这份时序报告 | 直接读取 `.rpt` 文件，不需要打开工程 |
| 我刚接手这个工程，从哪里开始？ | 列出器件型号、顶层模块、源文件、IP 和运行状态，并建议下一步 |

没有列在这里的操作，AI 会自己写 Tcl 来完成。时序、CDC 和波形的详细用法见[调试指南][diagnostics]。

## 安装

需要 Windows 或 Linux、Python 3.10 以上，并且 Vivado 装在同一台电脑上。

```bash
python -m pip install vivado-mcp
vivado-mcp doctor --fix
```

第二条命令做三件事：找到你的 Vivado；在它的启动脚本 `Vivado_init.tcl` 里加一小段代码，让 AI 能连上你手动打开的 Vivado；写好 Claude Code 和 Codex 的配置。第一次修改已有的文件时，会在旁边留一份 `.vmcp_backup` 备份。

最后一行出现“可以使用了”就说明装好了，否则按输出里的“怎么办”处理。

- 只用其中一个客户端：加上 `--client claude-code` 或 `--client codex`，就不会写另一个的配置。
- 装了多个 Vivado：默认用找到的最新版本。要指定版本，把它的目录写在后面，例如 `vivado-mcp doctor --fix D:/Xilinx/Vivado/2019.1`。
- 提示找不到 `vivado-mcp` 命令：改用 `python -m vivado_mcp doctor --fix`。本页其他 `vivado-mcp` 命令也可以这样写。

<details>
<summary>Linux 上 pip 报 externally-managed-environment</summary>

较新的 Ubuntu 和 Debian 不允许往系统自带的 Python 里装包。先建一个单独的虚拟环境，再装到里面：

```bash
python3 -m venv ~/vivado-mcp-env
~/vivado-mcp-env/bin/python -m pip install vivado-mcp
~/vivado-mcp-env/bin/python -m vivado_mcp doctor --fix
```

如果第一条命令报错，先运行 `sudo apt install python3-venv`。

`doctor --fix` 会把这个环境里的 Python 写进 AI 助手的配置，以后不需要手动激活环境，但不要删除这个文件夹。之后要用 `vivado-mcp` 命令时，写成 `~/vivado-mcp-env/bin/vivado-mcp`。

</details>

<details>
<summary>手动配置</summary>

Claude Code 的配置文件是 `~/.claude.json`，在 `mcpServers` 里加入：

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
tool_timeout_sec = 4200

[mcp_servers.vivado.env]
VIVADO_PATH = "D:/Xilinx/Vivado/2019.1/bin/vivado.bat"
```

`tool_timeout_sec` 是 Codex 最多等一次工具调用多少秒。官方文档写的默认值是 60 秒，综合和实现通常跑不完，所以这里设为 70 分钟。

其他支持 MCP stdio 的客户端，参照同样的 `command`、`args` 和 `env` 来写就可以。

- 把 `VIVADO_PATH` 改成你自己的路径。如果 Vivado 装在默认位置，或者它的 `bin` 目录已经在 `PATH` 里，可以省略这一项。
- 如果电脑上有多个 Python，请把 `python` 换成安装了 vivado-mcp 的那个解释器的完整路径。
- 如果想让 AI 连接你手动打开的 Vivado，还要运行一次 `vivado-mcp install`。`doctor --fix` 已经包含这一步。

</details>

<details>
<summary>从源码安装</summary>

```bash
git clone https://github.com/mapleleavessssssss-wq/vivado-mcp.git
cd vivado-mcp
python -m pip install -e ".[dev]"
```

</details>

## 第一次使用

重启 AI 助手，然后对它说：

> 打开 Vivado 图形界面，告诉我版本号。

第一次启动 Vivado 可能要等一两分钟。如果 Vivado 打开了，AI 也报出了版本号，就说明一切正常。

接下来可以打开一个自己的工程，先让它只看不改：

> 打开 D:/work/uart/uart.xpr，看看这个工程现在是什么状态，下一步该做什么。先不要改任何东西。

工程请放在只含英文和数字的路径里。Vivado 2019.x 在中文路径下可能崩溃。

## 遇到问题

先运行自检。它只检查，不修改任何东西，并会指出哪里有问题、该怎么修：

```bash
vivado-mcp doctor
```

| 现象 | 解决办法 |
|---|---|
| 找不到 Vivado | 运行 `vivado-mcp doctor --fix D:/Xilinx/Vivado/2019.1`，路径换成你自己的 Vivado 版本目录，然后重启 AI 助手 |
| 提示没有写入权限 | Vivado 装在 `C:\Program Files` 这类受保护的目录时，请用管理员身份打开终端再运行 |
| 9999 端口被其他程序占用 | 对 AI 说“用 `port=0` 启动 Vivado”，会自动选空闲端口。只有要连接自己打开的 Vivado 时，才需要运行 `vivado-mcp install --port 9998`，然后重启 Vivado，让 AI 连接 9998 端口 |
| 下载时找不到板子 | 检查板子是否已经通电、USB 线是否插在 JTAG 口上、是不是只能充电的线。再确认没有其他 Vivado 或 Vitis 占用下载器。Linux 上还要安装 Vivado 自带的下载线驱动。都没问题时，在 Vivado 的 Hardware Manager 里点 Auto Connect，这里也找不到，就说明问题在驱动或连线上 |
| Vivado 启动失败或超时 | 查看报错中列出的两份日志。也可以先手动打开 Vivado，再让 AI 用 `attach` 方式连接 |

启动日志默认保存在系统临时目录的 `vivado-mcp/logs` 里，可以用环境变量 `VIVADO_MCP_LOG_DIR` 改到别处。

如果还是解决不了，请运行下面的命令，把输出贴到 [issue](https://github.com/mapleleavessssssss-wq/vivado-mcp/issues/new/choose) 里：

```bash
vivado-mcp doctor --report
```

报告包含版本信息、自检结果和最近一次的启动日志，其中的用户名、主机名和授权服务器地址会自动隐去。日志里可能还有工程路径，提交前请检查一遍。

## 会不会改我的工程，数据会不会外传

**AI 执行的命令拥有你当前用户的权限。** `run_tcl` 可以运行任何 Tcl 命令，包括修改和删除文件。请像对待自己敲的命令一样对待它们，重要的工程先提交到 Git 或做好备份。

专门的工具会改动这些内容：

| 操作 | 会改什么 |
|---|---|
| 查看状态、分析报告、检查约束 | 不改源文件和约束。查看严重警告时，会在工程目录下建一个 `.vmcp` 文件夹，用来和下次的结果比较。可以把它加进 `.gitignore` |
| 重新运行综合或实现 | 先清除这个 run 上一次的结果，再重新运行 |
| 自动补约束（`xdc_auto_fix`） | 默认只预览。确认写入时，会先把原文件存为 `.bak`，只保留最近一份 |
| 调整波形的时间范围 | 改写 `.wcfg` 文件，没有保存的波形显示设置会丢失 |
| 下载到板子 | 只写入 FPGA，掉电后丢失，不会改动 Flash |
| 关闭会话 | 只关闭由 AI 启动的 Vivado。你自己打开的 Vivado 不会被关掉 |

**数据：** vivado-mcp 不收集使用数据，只在本机和 Vivado 通信。它唯一的联网操作，是启动时和运行 `doctor` 时向 GitHub 查一次最新版本号，不会发送你的工程、版本或系统信息。不想联网，就把环境变量 `VIVADO_MCP_UPDATE_CHECK` 设为 `0`。另外，工具返回的内容（日志、报告、路径、代码片段）会交给你用的 AI 助手，由它发送给背后的模型服务。工程需要保密时，请先确认你用的 AI 服务是否符合要求。

**多人共用的电脑：** Vivado 图形界面打开时，会在本机的 9999 端口等待连接，没有密码。其他电脑连不上，但同一台电脑上的其他用户可以连上，并以你的身份执行命令。在共用的服务器上，请改用 `tcl` 方式，并运行 `vivado-mcp uninstall`。

## 升级和卸载

有新版本时，AI 打开 Vivado 后会告诉你，`vivado-mcp doctor` 也会显示，并按你的安装方式给出更新命令。它只提示，不会自动更新。连不上 GitHub 时不影响使用。

用 pip 安装的，运行下面两条命令，然后重启 Vivado 和 AI 助手：

```bash
python -m pip install -U vivado-mcp
vivado-mcp doctor --fix
```

如果装在虚拟环境里，把 `python` 换成 `~/vivado-mcp-env/bin/python`，把 `vivado-mcp` 换成 `~/vivado-mcp-env/bin/vivado-mcp`。

卸载分三步：

1. 运行 `vivado-mcp uninstall`，撤销对 Vivado 启动脚本的改动。给多个 Vivado 版本装过的话，要带上路径各运行一次。
2. 从 `~/.claude.json` 和 `~/.codex/config.toml` 里删掉 `vivado` 那一段。上一条命令不会改这两个文件。
3. 运行 `python -m pip uninstall vivado-mcp`。装在虚拟环境里的，直接删除 `~/vivado-mcp-env` 文件夹。

## 支持的 Vivado 版本

| 版本 | 测试情况 |
|---|---|
| 2019.1 | **主要支持的版本。** 作者长期使用，三种连接方式和完整流程都测试过 |
| 2018.3 | 社区验证过部分功能（[PR #1](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/1)） |
| 2022.2 | 社区在 Windows 10 上使用过图形界面和 XSim（[Issue #2](https://github.com/mapleleavessssssss-wq/vivado-mcp/issues/2)），没有做过完整测试 |
| 2025.1 及以后 | 能识别新的安装目录结构，还没有在真实环境中测试 |
| 其他版本 | 预计可以使用，但没有逐一测试 |

## 三种连接方式

| 方式 | 什么时候用 |
|---|---|
| `gui`（默认） | 想看着 Vivado 工作。已经有打开并可以连接的 Vivado 时会直接使用它，否则新开一个 |
| `tcl` | 不需要图形界面，例如批量运行或放在 CI 里 |
| `attach` | 只连接你手动打开的 Vivado，不会新开。需要事先运行过 `vivado-mcp install` 或 `vivado-mcp doctor --fix` |

## 少即是多：只有 32 个工具

一行 Tcl 就能完成的事，AI 自己会写，用 `run_tcl` 执行即可。专门的工具只做 Tcl 不擅长的部分：把几百行的报告整理成摘要，解释常见错误（内置 19 种 Vivado 错误编号的原因和修复步骤），在证据不足时明确说“还不能下结论”，以及在后台运行综合和实现。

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

此外还有 11 个工作流 Prompt 和 5 个 [Skill][skills]，用来规定时序收敛、CDC 审查这类任务的步骤和完成标准。不用它们也能正常使用，完整列表见[工具参考][tools]。

- **Prompt** 由你主动选用：在 Claude Code 里输入 `/`，选择 `vivado` 下的一项，例如 `/vivado:debug_timing`。
- **Skill** 导出后，AI 会在合适的时候自己使用，内容与对应的 Prompt 相同。Claude Code 运行 `vivado-mcp skills export ~/.claude/skills`，Codex 运行 `vivado-mcp skills export ~/.agents/skills`。

如果你用 Claude Code，还可以配置 [Hook][hooks]：保存 XDC 或 Verilog 文件时自动检查，生成比特流前先征求你的同意。

## 文档

- [工具参考][tools]：全部工具、连接方式、工作流 Prompt、命令行和架构
- [实机示例][examples]：从实现失败到烧板的完整对话
- [调试指南][diagnostics]：时序对比、CDC、VCD 波形和 Skill
- [Claude Code Hook][hooks]：可以直接复制的配置
- [IP 调试手册][ip-debug]：PCIe GT 引脚映射、XCI 对比
- [更新日志][changelog]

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
[contributing]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/CONTRIBUTING.md
[license]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/LICENSE
