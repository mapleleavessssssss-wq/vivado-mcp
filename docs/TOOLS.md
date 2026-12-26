# 工具参考

**简体中文** · [English](TOOLS.en.md) · [← 返回 README](../README.md)

平时不需要记这些名字。直接说你想做什么，AI 会自己选工具。这一页用来查某个工具能做什么、有什么限制。

**目录**：[工具列表](#工具列表) · [连接方式](#连接方式) · [工作流 Prompt](#工作流-prompt) · [命令行](#命令行) · [架构](#架构)

## 工具列表

### 执行 Tcl

| 工具 | 说明 |
|---|---|
| `run_tcl` | 执行任意 Vivado Tcl 命令。没有专门工具的操作都用它 |
| `safe_tcl` | 执行带参数的 Tcl 模板，自动转义参数。路径里有空格、中文或 `$` 时用它 |

DRC、时钟、方法学等报告没有专门的工具，用 `run_tcl("report_drc -return_string")` 这样的写法即可。

### 管理会话

| 工具 | 说明 |
|---|---|
| `start_session` | 启动或连接 Vivado，见[连接方式](#连接方式) |
| `stop_session` | 关闭会话，并结束由它启动的 Vivado 进程，只清理这个会话自己的临时文件。如果连接的是你自己打开的 Vivado，只断开连接，不会关闭它 |
| `list_sessions` | 列出所有会话的工作目录、进程号和当前弹窗（弹窗只在 Windows 上能看到）。已经退出的会话会附上退出原因 |

### 设计流程

| 工具 | 说明 |
|---|---|
| `run_synthesis` | 运行综合。完成后自动打开结果并分析警告 |
| `run_implementation` | 运行实现，即布局布线 |
| `get_run_progress` | 查看进行到哪个阶段，以及日志的最后几行。日志超过 2 分钟没有更新时，会提示可能卡住了。`run_name="sim_1"` 时检查正在运行的仿真有没有卡住，见[仿真一直不结束](DIAGNOSTICS_GUIDE.md#仿真一直不结束) |
| `generate_bitstream` | 生成比特流，并返回 `.bit` 文件的完整路径。实现没有完成或发现严重警告时默认停止，确认没有风险后可以用 `force=True` 继续。时序不满足或结果已过期时照常生成，但会在开头说明 |
| `program_device` | 通过 JTAG 把比特流下载到 FPGA，掉电后会丢失。链上有多个器件时，选型号与比特流一致的 FPGA。会沿用 Hardware Manager 里已有的连接。比特流旁边有同名的 `.ltx` 时一起加载并列出 ILA，也可以用 `probes_file` 指定。之后用 `query_waveform` 抓波形 |

### 了解工程

| 工具 | 说明 |
|---|---|
| `get_project_info` | 列出工程名称、器件型号、顶层模块、源文件、约束、IP 和运行状态。结果因源文件改动而过期时会注明 |
| `get_next_suggestion` | 根据工程当前的状态建议下一步，并附上可以直接执行的命令 |
| `get_pre_commit_summary` | 生成一段 Markdown 摘要，包含时序、资源、警告数量和 DRC / methodology 结果，可以直接贴进提交说明 |

### 诊断与检查

| 工具 | 说明 |
|---|---|
| `get_critical_warnings` | 提取错误和严重警告，按编号归类，其中 19 种附有修复建议。加上 `compare_with_last=True` 可以和上一次运行对比，错误和严重警告分别列出哪些已经消除、哪些是新出现的。也能分析仿真日志（`run_name` 写仿真集的名字，例如 `sim_1`），包括行为、综合后和实现后仿真，并标明仿真类型和日志的修改时间。最近一次仿真会读完整份日志，说明有几条错误、第一个错误的时间和位置、有没有跑到 `$finish`。没有错误时不会说成测试通过 |
| `check_bitstream_readiness` | 检查布线、时序和严重警告，给出 `READY`（可以）、`WARN`（有风险）或 `BLOCK`（不可以），并按原因说明下一步。有 1 到 4 条严重警告，或结果因源文件改动而过期时为 `WARN`；5 条及以上严重警告为 `BLOCK`。也会读取布线后自动生成的 DRC 和 methodology 报告：有 Error，或有端口缺少管脚、电平标准时为 `BLOCK`，有其他严重警告时为 `WARN`；没有报告时写明未检查，不影响结论 |
| `verify_io_placement_tool` | 对比 XDC 约束与实际的引脚分配。GT 引脚不一致时标为 `CRITICAL`。`-dict` 和传统写法都支持。引脚来自变量或循环的行没有核对，会列出行号 |
| `xdc_lint` | 检查 XDC：引脚冲突、缺少电平标准、端口重复约束、时钟周期缺失或写错、行尾注释缺分号，以及多个文件之间的冲突。常用的端口属性名像是拼错时会提醒，不算错误。引脚来自变量或循环、无法静态判断的行会列为没有检查，不会判为通过。一条引脚或时钟约束都没找到时也不算通过。不需要 Vivado |
| `xdc_auto_fix` | 补上缺失的电平标准和时钟周期。默认只预览，加上 `dry_run=False` 才会写入，写入前会把原文件存为 `.bak`。用 `board` 指定板卡，支持 basys3、nexys-a7、arty-a7、zybo 和 kc705：kc705 的电平补 LVCMOS25，其他补 LVCMOS33；没有指定板卡时电平按 LVCMOS33 补，时钟周期不补。时钟周期只补接在板载时钟引脚上的时钟。补完请对照原理图核对。其他时钟的周期、引脚冲突和差分对的电平标准需要你自己处理 |
| `verilog_compile_check` | 用 iverilog 或 verilator 检查语法和端口连接，通常比完整综合快得多。没有安装这些工具时会给出安装方法。文件里有 testbench 时，还会检查它有没有真的在验证结果，这部分不需要安装工具 |

### 分析报告

| 工具 | 说明 |
|---|---|
| `get_timing_report` | 分析建立时间、保持时间、脉冲宽度和违例路径，并标明设计处于哪个阶段。`report_file` 用来读取现成的报告，`baseline_file` 用来和之前的结果比较，`compare_runs=True` 对比工程里的多个实现 run，指出哪个最好。数据不全时不会判为通过 |
| `get_cdc_report` | 按规则和时钟对统计跨时钟域检查结果，保留已豁免的条目。可以查询当前设计，也可以读取现成的报告。它不修改约束，也不能代替完整的 CDC 签核 |
| `get_utilization_report` | 统计 LUT、FF、BRAM、DSP 和 IO 的占用率。70% 到 90% 标为 `WARN`，超过 90% 标为 `CRITICAL`。加上 `health=True` 会一次查完资源、功耗、芯片温度和布线拥塞，先给结论，再列出最占资源的模块，大设计可能要几分钟 |
| `get_io_report` | 以 JSON 列出每个端口的引脚、方向、电平标准和 Bank，并区分 GT 和普通 IO |

### IP

| 工具 | 说明 |
|---|---|
| `inspect_ip_params` | 查看某个 IP 的全部配置参数，包括图形界面里不显示的。可以按关键词过滤 |
| `compare_xci` | 对比两个 XCI 文件的参数差异，旧版的 XML 和新版的 JSON 格式都支持。不需要 Vivado |
| `get_ip_status` | 列出需要升级、已锁定和已是最新的 IP，并附上升级命令 |

### 离线读取文件

这几个工具不需要启动 Vivado。

| 工具 | 说明 |
|---|---|
| `parse_xpr` | 从 `.xpr` 工程文件里读取器件型号、顶层模块、源文件、约束和运行配置。有多套约束集时标明各自用于哪个 run。工程路径含中文、Vivado 打开时崩溃的情况下也能用 |
| `parse_bit_header` | 从 `.bit` 文件里读取设计名、器件型号、生成时间和 SHA256，烧板前可以用来确认没有拿错文件 |
| `parse_ltx` | 从 `.ltx` 文件里列出 ILA 等调试核的探针名称、位宽和对应的网络 |

### 波形

| 工具 | 说明 |
|---|---|
| `query_waveform` | 在 VCD 文件里查找信号、某段时间内的变化、X/Z，以及多个信号同时满足条件的时刻，不需要 Vivado。加上 `capture` 时，先从开发板的 ILA 抓一段波形存成 VCD，再直接分析，见[从开发板抓波形](DIAGNOSTICS_GUIDE.md#从开发板抓波形)。返回的数量有上限，截断时会注明。查询结果不等于仿真通过 |
| `set_wave_zoom` | 设置 XSim 波形窗口的时间范围。会重新加载波形配置，没有保存的改动会丢失 |
| `set_wave_analog` | 把信号显示为模拟波形。请先设置时间范围，再设置模拟显示，否则后者会被重置 |

## 连接方式

`start_session` 有三种方式：

| 方式 | 行为 | 适合的场景 |
|---|---|---|
| `"gui"`（默认） | 先检查端口。已经有可以连接的 Vivado 时直接使用，没有才启动新的。端口被别的程序占用时直接报错 | 日常开发，想同时看到原理图和波形 |
| `"tcl"` | 在后台启动，没有图形界面 | 批量运行、CI |
| `"attach"` | 只连接已经打开的 Vivado。端口上没有时直接报错 | 确保不会启动新的 Vivado |

要让 AI 连接你手动打开的 Vivado，需要事先运行过 `vivado-mcp install` 或 `vivado-mcp doctor --fix`。

**同时打开多个 Vivado。** 默认使用 9999 端口，换一个会话名称也会连到同一个 Vivado。需要独立的实例时传 `port=0`，会自动分配空闲端口。同一个会话里的命令按顺序执行，不同会话可以同时运行。

**后台运行。** 综合和实现默认会等到结束，综合最多等 30 分钟，实现最多等 60 分钟，可以用 `timeout_minutes` 修改。超时只是不再等待，Vivado 里的任务会继续运行。加上 `wait=False` 会立即返回任务编号，之后再查询进度：

```text
run_synthesis(run_name="synth_1", session_id="default", wait=False)
→ job_id: default:synth_1

get_run_progress(run_name="synth_1", session_id="default")
→ 状态、进度、当前阶段、日志末尾和最后更新时间
```

任务编号由会话名称和运行名称组成，查询时分别填入两个参数。

**会话状态。** 支持 MCP Resource 的客户端可以直接读取：

- `vivado://sessions`：所有会话
- `vivado://session/{session_id}/status`：某个会话的状态、连接方式和端口

**连接打开着的 Vivado。** 如果 Vivado 是在运行 `vivado-mcp install` 之前打开的，要重启它才能连上。Vivado 正在执行命令时不会应答，连接会等到它空闲，最多等 `timeout` 秒。

**关闭 AI 助手时，** 由它启动的 Vivado 会一起关闭，没有保存的内容会丢失。你自己打开的 Vivado 不受影响。

## 工作流 Prompt

工具解决“能做什么”，Prompt 规定“按什么顺序做、做到什么程度才算完成”。只有选用某个 Prompt 时，它的内容才会加载。

| Prompt | 用途 | 完成标准 |
|---|---|---|
| `fpga_workflow` | 从 RTL 到比特流的完整流程 | 前一步失败就不进入下一步，布线后的检查通过才生成比特流 |
| `debug_timing` | 时序收敛 | 先记录基线，每次只做最小的修改，再用同样的指标复测。不允许用错误的 false path 掩盖问题 |
| `debug_gt_mapping` | GT 引脚与通道映射 | 原理图、XDC 和实际布局三者一致后才修改约束 |
| `debug_ip_config` | IP 参数与 XCI 差异 | 参考配置来源可靠，修改后重新生成 IP 并通过综合 |
| `debug_pcie` | PCIe 问题排查 | 依次检查物理层、时钟与复位、时序、协议，前一层没有通过就不往下查 |
| `simulation_bringup` | XSim 仿真 | 编译成功不算通过，必须真正运行了测试，并且结果是最新的 |
| `cdc_audit` | 跨时钟域审查 | 不用豁免掩盖真实问题，每条约束都有结构上的依据 |
| `ila_hardware_debug` | 插入 ILA、下载和抓波形 | 比特流与探针文件匹配，明确指定 JTAG 设备，等待时间有上限 |
| `project_bringup` | 接手或新建工程 | 静态检查、功能验证和构建逐步进行，每一步都有记录 |
| `waveform_debug` | 分析已有的 VCD 波形 | 写明查询的信号和时间范围、结果是否被截断，并与测试结论分开 |
| `constraints_authoring` | 编写或审查 XDC | 参数来自接口或板卡的真实数据，并确认约束作用在正确的对象上 |

其中五个 Prompt 也以 Skill 的形式提供，内容相同，可以导出给支持 Skill 的客户端：Claude Code 放在 `~/.claude/skills`，Codex 放在 `~/.agents/skills`。名称对应如下：`project_bringup` 是 `vivado-project-bringup`，`debug_timing` 是 `vivado-timing-closure`，`waveform_debug` 是 `vivado-waveform-debug`，`cdc_audit` 是 `vivado-cdc-audit`，`constraints_authoring` 是 `vivado-constraints-authoring`。

```bash
vivado-mcp skills list
vivado-mcp skills export ~/.claude/skills
vivado-mcp skills export ./fpga-skills --skill vivado-cdc-audit
```

导出时不会覆盖你改过的文件：内容相同就跳过，有冲突则报错。

## 命令行

| 命令 | 说明 |
|---|---|
| `vivado-mcp doctor [path] [--port N] [--json]` | 检查环境和连接，不做任何修改 |
| `vivado-mcp doctor --fix [--client all\|claude-code\|codex]` | 更新 Vivado 启动脚本（与 `install` 相同），并写好客户端配置。修改已有文件前会备份 |
| `vivado-mcp doctor --report` | 生成可以贴进 issue 的环境报告，自动隐去用户名、主机名和授权服务器地址。不能和 `--fix`、`--json` 一起用 |
| `vivado-mcp install [path] [--port N]` | 让 Vivado 图形界面启动时允许 AI 连接 |
| `vivado-mcp uninstall [path]` | 撤销上面的改动。AI 助手的配置要自己删除 |
| `vivado-mcp skills list [--json]` | 列出自带的 Skill |
| `vivado-mcp skills export DEST [--skill NAME]` | 把 Skill 导出到指定目录。`--skill` 可以写多次 |
| `vivado-mcp version` | 显示版本号。也可以写 `vivado-mcp --version` |
| `vivado-mcp serve` | 启动 MCP 服务。一般由客户端自动运行，与 `python -m vivado_mcp` 相同 |

`path` 可以写 Vivado 的版本目录或可执行文件，例如 `D:/Xilinx/Vivado/2019.1`。省略时依次查找环境变量 `VIVADO_PATH`、AI 助手配置里写的路径、系统 `PATH` 和默认安装目录，默认目录里有多个版本时用最新的。

`--port` 省略时沿用之前安装的端口，第一次安装用 9999。

## 架构

```mermaid
flowchart LR
    Agent["Claude Code / Codex"] -->|"MCP (stdio)"| MCP["vivado-mcp"]
    MCP --> Tools["32 个工具"]
    MCP --> Prompts["11 个工作流 Prompt"]
    MCP --> Resources["2 个会话状态 Resource"]
    Tools --> Tcl["tcl 方式"]
    Tools --> Gui["gui 方式"]
    Tools --> Attach["attach 方式"]
    Tcl -->|"标准输入输出"| VivadoTcl["Vivado（无界面）"]
    Gui -->|"本机 TCP"| VivadoGui["Vivado 图形界面"]
    Attach -->|"本机 TCP"| VivadoGui
```

- **`tcl` 方式**通过标准输入输出通信，每条命令用唯一的标记区分结果。命令以十六进制编码传输，路径里的空格、中文和特殊字符不会破坏命令的边界。
- **`gui` 和 `attach` 方式**通过 TCP 通信，只监听本机地址，没有密码。每条消息前有 4 字节的长度，后面是 UTF-8 文本。
- 每个会话同一时间只处理一条命令。即使某条命令超时，它迟到的结果也不会被当成下一条命令的结果。
