# Changelog

## [0.3.33] — 2026-12-26

> 重新实现后,打开着的旧设计不再当成新结果,烧板前检查会按最新时序判断。取消启动或强制关闭后不再残留 Vivado,
> 几个检查工具读不出内容时不再报通过。没有新增工具。
> 旧设计的识别、取消启动和强制关闭在 Windows 的 Vivado 2019.1 命令行模式下实际测试过。
> 图形界面、其他 Vivado 版本和真正的英文 Windows 还没有验证。
> 从 0.3.32 升级只需重启 AI 助手,从更早的版本升级还要重启 Vivado。`Vivado_init.tcl` 不用重装。

### 修复

- 重新运行实现之后,如果之前打开的旧设计没有重新打开,时序、资源、健康检查、烧板前检查和提交摘要会提醒
  这些数字不是最新结果。以前会当成新结果报出来:在 Vivado 2019.1 上,新结果已经时序违例,仍然显示旧的满足。
  烧板前检查和提交摘要改用最新报告里的时序:新结果违例就阻塞,旧设计的违例不算到新结果头上。
  读不到最新报告时,看到违例仍然阻塞。没有自动生成时序报告时,这两个工具和时序报告会说明无法确认,不改变结论。
- 实现还在等综合时,`get_run_progress` 不再说“run 可能未启动”。
- 英文 Windows 上,仿真日志、Vivado 启动日志和命令行输出里的 GBK 中文不再变成乱码。
  同一份仿真日志里混着 UTF-8 和 GBK 时,`get_run_progress(run_name="sim_1")` 显示的最后几行也能读懂。
- `doctor` 读不到 Claude Code 或 Codex 的配置文件时,不再叫用户去改文件,而是说明原因和办法。
  例如从 SSH 运行、配置目录又是目录链接时(WinError 448),提示在那台电脑自己的终端里再运行一次。
- 只是读不到某个客户端配置、其他都正常时,`doctor` 标为“未检查”,退出码从 2 改为 1,不再算成一个待处理的问题。
- 电脑上有多个 Vivado 版本时,`vivado-mcp install` 和 `uninstall` 不写路径也会修改 AI 助手正在用的那个版本。
  以前会改最新的版本并提示成功:换了端口却连不上,或者以为已经卸载,其实改动还留在原来的版本里。
  现在和 `doctor` 一样,先看 `VIVADO_PATH`,再看 AI 助手配置里的路径。
- `xdc_lint` 一条引脚或时钟约束都没找到时不再说 PASS。常见原因是板卡 XDC 里需要的行还没有取消注释,
  或者属性名拼错了,现在会提示检查这两处。
- 仿真没有留下日志、改为直接运行编译脚本时,如果 Vivado 没能运行脚本,现在会给出报错原文。
  以前把这一步写成“跳过”,最后还说全部正常退出。
- `get_io_report` 没有读出任何端口时会说明原因,不再返回“0 个端口、0 个未分配”。
- `xdc_lint` 会检查 `create_clock` 的周期是不是 0、负数或漏写,并提醒像是拼错的属性名(例如 `PACKGE_PIN`)。
  以前文件里只要有一条正常的引脚约束,这些地方仍然报 PASS。不常见但合法的属性不会提醒。
- `xdc_lint` 不再把 `-dict` 里的自建属性当成引脚或电平标准,例如 `X_PACKAGE_PIN`。以前会误报引脚冲突。
- `compare_xci` 没有从文件里读出参数时会报错,不再说两个文件“完全相同”。
- `get_critical_warnings` 可以诊断改过名字的仿真集。以前只认 `sim_` 开头的名字,其他名字会被当成综合或实现。
- Windows 上取消启动或强制关闭会话时,等 Vivado 真正退出才说已关闭。以前偶尔会漏掉刚启动的那一个,
  它会一直留在后台占着内存和授权。只结束自己启动的 Vivado,你自己打开的不受影响。
- `stop_session` 没能结束 Vivado 时会报错并保留会话,可以再关一次。以前仍说已关闭,之后就没法再关了。
- 几处提示里的工具调用改成可以照抄的写法,例如生成比特流失败后的 `get_critical_warnings impl_1`。
- 使用示例里关于 `compare_with_last` 的说明已更新:错误和严重警告都会对比。

## [0.3.32] — 2026-12-25

> 可以直接从开发板的 ILA 抓波形并分析,可以检查和结束卡住的仿真,仿真诊断会检查 testbench,
> 资源、功耗、温度和拥塞可以一次查完,有新版本时会提示。没有新增工具。
> 从这个版本起,启动时会访问一次 GitHub 查询版本号,不发送任何用户信息,可以关掉。
> 仿真相关的功能和设计健康检查在 Windows 的 Vivado 2019.1 命令行模式下实际测试过,还没有在图形界面和 Linux 上验证。
> 抓波形还没有在真实的开发板上验证。有拥塞的报告只对照过官方手册。

### 新增

- `query_waveform` 增加 `capture`:在板上的 ILA 设触发条件、等待、读回数据,存成 VCD 并直接分析触发前后的变化。
  `capture={}` 列出 ILA、探针名和位宽。触发值支持二进制、十六进制、十进制、大小比较和单比特边沿。
  一直没有触发时说明可能的原因,可以用 `resume` 接着等。探针名、位宽和条件写错时,在开始采集之前就报错。
- `program_device` 检测到 ILA 时提示怎么抓波形,`ila_hardware_debug` Prompt 改用这个流程。
- 自动检查新版本:每次启动时在后台向 GitHub 查一次最新版本号,有新版本时由 `start_session` 提示一次,
  `doctor` 也会显示,并按安装方式(pip、uv、pipx、源码)给出更新命令。只提示,不会自动更新。
  断网不影响使用,也不改变 `doctor` 的退出码。`VIVADO_MCP_UPDATE_CHECK=0` 可以关掉。
- `get_run_progress(run_name="sim_1")` 检查正在运行的仿真是在前进、很可能卡住,还是已经停下,并说明常见原因。
  直接看系统进程,Vivado 停在 `run all` 里时也能用。用户同意后,`stop_sim` 只结束指定编号的那一个仿真。
- 仿真命令超时,或者因此不能发送新命令时,提示用上面的办法检查。
- 仿真诊断会检查 testbench 源码:有没有自动检查、`$finish` 和超时保护,有没有让仿真时间停住的循环(给出文件和行号)。
  结论会说明“没有报错”到底能说明多少。`verilog_compile_check` 的文件里有 testbench 时也附上这份检查,不需要 Vivado。
- `get_utilization_report` 增加 `health=True`:一次查完资源、功耗、芯片温度和布线拥塞,先给结论,再列出最占资源的模块。
  功耗可信度低、温度接近上限、拥塞达到 5 级时会提醒。没有读出来的项目会写明,不当成没有问题。

### 修复

- VHDL 用 `severity failure` 正常结束仿真(例如消息是 `End of simulation`)时,仿真诊断不再当成错误。
  之前已经出现的错误照样会报。消息看不出意图时仍按错误处理,并说明怎么写才不会混淆。
- `simulation_bringup` Prompt 不再建议仿真卡住时运行 `close_sim -force`:这时 Vivado 不接受新命令,照做没有用。
- `doctor` 和 `install` 只在 `Vivado_init.tcl` 里有其他产品会执行的代码时才提醒。以前注释里提到 SynthPilot
  也会报“可能抢占同一个端口”。
- `query_waveform` 可以读取 `$dumpvars` 缺少 `$end` 的 VCD,并给出提示。以前整个文件都读不了。

## [0.3.31] — 2026-12-25

> 修复了 Vivado 2019.1 及更早版本无法下载比特流的问题,并改进了安装、烧板前检查和仿真诊断。没有新增工具。
> `vivado_mcp_server.tcl` 有改动,重启 Vivado 后生效,`Vivado_init.tcl` 不用重装。
> 下载比特流、策略对比、DRC 和仿真结果这几项只用模拟环境测试过,还没有在真实的 Vivado 和开发板上验证。

### 新增

- `check_bitstream_readiness` 和 `get_pre_commit_summary` 会读取布线后自动生成的 DRC 和 methodology 报告:
  有 Error,或者端口缺少管脚、电平标准(`UCIO-1`、`NSTD-1`)时为 `BLOCK`,有其他严重警告时为 `WARN`。
  常见规则附中文说明和处理办法。没有报告时写明“未检查”和补查的命令,不影响结论。
- `get_critical_warnings(run_name="sim_1")` 先给出最近一次仿真的结果:有几条错误(包括 `UVM_ERROR`)、第一个错误的
  时间和位置、有没有跑到 `$finish`。没有错误时不会说成测试通过。日志比源文件旧时会提醒。
- `get_timing_report(compare_runs=True)` 对比工程里全部实现 run 的时序、未布通网络和耗时,指出哪个最好。
  读不到的数值不会当成满足,过期或没有布线的 run 不参与排名。
- `program_device` 增加 `probes_file`,下载时一起加载 `.ltx` 并列出检测到的 ILA。留空时自动使用比特流目录里
  同名的或唯一的 `.ltx`,它比比特流早很多时会提醒。
- AI 连接时会收到简短的使用说明:先做什么、什么时候可以离线分析、出错怎么办。
- `vivado-mcp --version`。在终端直接运行 `vivado-mcp` 时会说明它的用途,不再像卡住一样没有输出。

### 改进

- `doctor` 的输出重新整理:写明每个问题怎么处理、改了哪些文件、备份在哪里。最后一行出现“可以使用了”就说明装好了。
  Vivado 没有打开、或只配置了一个 AI 助手时不再报警告,退出码为 0。
- `doctor --fix` 新写 Codex 配置时加上 `tool_timeout_sec = 4200`,避免综合和实现还没跑完就被断开。
  已有的配置只提示,不修改。
- 命令行和 `start_session` 里的 Vivado 路径都可以只写版本目录。
- 输出过长时同时保留开头和末尾,末尾的报错不会再被截掉。
- `run_tcl` 的说明大幅缩短,仿真注意事项移到 `simulation_bringup` Prompt。
- README 和文档重写,增加第一次使用、会改动哪些内容、升级和卸载。问题模板改为中英双语。

### 修复

下载到板子:

- Vivado 2019.1 及更早没有 `open_hw_manager` 命令,`program_device` 第一步就会失败。现在会自动改用 `open_hw`。
- 已经在 Hardware Manager 里连接时,沿用现有连接和已打开的下载器。以前重复连接可能报错。
  连着多个 hw_server 或下载器时,只在指定的那个上选器件。
- 连接失败或找不到开发板时说明怎么检查;`target` 写错时列出现有的下载器;远程 hw_server 连不上时直接说明原因。
- 这次下载没有 `.ltx` 时,清除器件上次留下的探针文件设置,避免用旧探针对新比特流。
- 烧 Flash 的说明补上了缺少的一步:先让 FPGA 能访问 Flash,再烧写。

会话:

- 空命令直接报错。以前 GUI 会话会断开,Tcl 会话会把上一条命令再执行一遍。
- 关闭 AI 助手后,由它启动的 Vivado 不再留在后台,正在执行命令时也会关掉。Linux 上会连启动脚本的子进程
  一起结束。你自己打开的 Vivado 不受影响。
- 连接手动打开的 Vivado 时,端口上没有 Vivado 约 3 秒就报错,以前要等满 120 秒。连接后显示它的实际版本。
- 端口被别的程序占用时立即报错。Vivado 正忙时会等它空闲,不再多启动一个。
- 找不到 Vivado 时,报错会写出当前设置的路径和解决办法。以前只有一句空路径的权限错误。
- 脚本里正常的 `return` 不再被当成错误。重复 source 服务脚本不再弄坏会话,也不会同时占用两个端口。
- 取消 `stop_session` 后,会话不再卡在既不能用也没关闭的状态。
- Tcl 模式下,命令结果不再混入其他命令的错误输出;启动失败时会附上 Vivado 的输出和退出码。
- 末尾带换行的会话名和 run 名会被拒绝。

运行流程:

- `generate_bitstream` 在实现没有完成时停止并说明下一步。时序不满足时第一行就说明,并返回 `.bit` 的完整路径。
- 综合或实现失败时,第一行就说明失败、停在哪一步和下一步。

- 综合和实现显示 `Complete, Failed Timing!`、`Failed Nets!` 时,会明确说明时序不满足或有网络没有布通。
  以前只写“完成”。
- run 被取消、停在中途或一直没有启动时,等待会及时结束并说明停在哪一步。以前会一直等到超时,或者把
  `place_design Complete!` 当成实现已完成。生成比特流时,要等到 `write_bitstream` 完成才算成功。
- `jobs` 小于 1 或 `timeout_minutes` 不大于 0 时,在重置 run 之前就报错,不会先清掉旧结果。
- GUI 模式下写文件失败(例如磁盘已满)会报错,以前会显示成功。命令执行途中如果调用了 `update` 或 `vwait`,
  后到的命令会排队,不再打断前一条命令、丢掉它的输出。

报告和建议:

- 改过源文件或约束后,就绪检查、提交前总结和时序报告会提示结果已过期。以前仍可能给出 `READY`。
- 就绪检查按原因列出下一步,并分别显示建立、保持和脉宽的失败端点数。
- 工程有多个 run 时,提交前总结和时序报告不再把别的 run 的结果当成所问的 run。
- 保持时间违例有单独的建议。以前会建议加流水线或减扇出,方向是反的。
- `Vivado 12-1411` 默认按普通引脚问题给建议,明显是高速收发器时才按收发器处理。
- 仿真诊断先列出 `ERROR`,支持综合后和实现后仿真,工程路径可以含方括号等字符。
- 建议处理 IP 锁定时先看原因再升级,不再建议修改 `IS_LOCKED`。
- `get_project_info`、`get_next_suggestion`、`xdc_lint`、`xdc_auto_fix` 和 `verify_io_placement_tool`
  按当前激活的约束集和 run 查询,并跳过已禁用的 XDC。以前固定查 `constrs_1`、`synth_1` 和 `impl_1`,
  工程里有多套时会得到没在用的那套结果。
- `get_next_suggestion` 能识别综合正在运行、结果过期(Out-of-date)、时序不满足和停在布线之前这几种情况。
  以前会建议重复启动综合,或者为时序不满足的设计生成比特流。
- `get_pre_commit_summary` 会写明设计处于哪个阶段,还没有布线时不再给出 `READY`;有网络没布通时为 `BLOCK`。
  严重警告的判定标准和生成比特流前的检查一致。
- `get_critical_warnings(compare_with_last=True)` 和上一次**运行**比较。以前连续查看两次,第二次总会显示
  没有变化。没有重新运行时会直接说明。对比现在包含错误;run 没有完成时不再说“修复方向正确”。
- 违例路径里有未约束(`Slack: inf`)的路径时,后面的路径不再错位。跨时钟域的建议改为先确认两个时钟的关系,
  不再直接给出 `set_false_path`。
- 警告分类修正了几个编号的含义:`Vivado 12-180` 是找不到 cell,`Synth 8-27` 是不支持的语法,`Synth 8-439`
  是找不到模块,`Vivado 12-1790` 是评估版授权。新增 `Common 17-55`(没有匹配到对象)。
- 资源报告支持 UltraScale 的时钟资源行。
- `verify_io_placement_tool` 遇到同一端口约束多次时,只按实际生效的约束判断,不再误报不匹配。

离线解析:

- `xdc_lint` 支持跨行的 `-dict`、`[list ...]`、`LOC` 等写法。以前会漏掉引脚冲突并判为通过;现在看不懂的行会列为没有检查。
- `xdc_auto_fix` 只给接在板载时钟引脚上的时钟补周期。以前会把板载时钟的周期填给所有时钟。
- `verilog_compile_check` 在工具返回失败时不再显示 `WARN`,并附上原始输出。
- `compare_xci` 在 IP 版本不同时不再说配置相同;`parse_xpr` 分开列出各约束集。
- `set_wave_zoom` 会提醒没有保存的波形改动会丢失。
- `compare_xci` 支持新版 Vivado 的 JSON 格式 `.xci`,以前会报“XML 解析失败”。新旧两种格式也可以互相比较。
- `xdc_auto_fix` 不再给差分对补 `LVCMOS33` 这类单端电平,这样会让布局报错;现在列为需要手动处理。
  `xdc_lint` 不再要求高速收发器(GT)引脚设置 IOSTANDARD。
- `verilog_compile_check` 会在源文件所在的目录里查找 `` `include `` 的文件。
- `parse_ltx` 会列出 ILA 以外的调试核,例如 VIO。`parse_xpr` 会标出已禁用的文件。
- `set_wave_zoom` 和 `set_wave_analog` 会检查范围是否有效,例如 `min` 不小于 `max` 时直接报错。

安装和诊断:

- 没找到 Vivado 时,`doctor --fix` 不再写入缺少路径的客户端配置,并能修复已经写错或缺少的路径。
- 不写 `--port` 时,`install` 和 `doctor --fix` 沿用已经安装的端口。以前会改回 9999。
- `VIVADO_PATH` 写错时,`doctor` 会报告。以前仍显示正常。
- `doctor` 不再把用 `python3.12` 这类命令启动的配置判为错误,也不再把正忙的 Vivado 说成端口被占用。
- 启动脚本的备份不再含有 vivado-mcp 自己的代码。以前照提示恢复后又会装回去。
- `uninstall` 找不到 Vivado 时报错并返回 1。以前显示“无需操作”。
- 西文 Windows 上重定向输出时,中文不再变成问号。
- `VIVADO_PATH` 可以写成 Vivado 的版本目录或 `bin` 目录,带引号也能识别。路径无效时会写日志提醒,
  以前会悄悄改用别的版本。
- `vivado-mcp uninstall` 之后,`Vivado_init.tcl` 和安装前逐字节相同。以前末尾的换行会变。
- 客户端配置或 `Vivado_init.tcl` 是符号链接时,`install` 和 `doctor --fix` 会写入它指向的文件,不再把链接
  换成普通文件。`doctor` 能读取带 BOM 的配置文件,写回时保留 BOM。

## [0.3.30] — 2026-12-24

> 本版集中修 bug:会话启动和关闭、报告结论、XDC 自动修复、离线文件解析和安装命令。文档新增英文版。
> 没有新增工具,TCP 协议和 `vivado_mcp_server.tcl` 都没变。除了安装路径含中文或特殊字符的用户,
> 已安装的 `Vivado_init.tcl` 不用重装。

### 修复

- `get_timing_report` 的违例路径新增 `CLOCK_SKEW` 分类。以前只要布线延迟达到逻辑延迟的 3 倍就判为
  `HIGH_FANOUT`,偏斜才是主因的路径也会得到无效的 `MAX_FANOUT` 建议。现在不利偏斜(setup 为负、
  hold 为正)达到 0.5 ns、占违例量一半以上,并且 setup 路径上不小于布线和逻辑延迟时,
  归为 `CLOCK_SKEW`,建议先检查时钟关系、时钟缓冲和约束。
  跨时钟域和 IO 路径仍按原类别报告;偏斜缺失或很小时结果不变。
- 综合、实现和生成比特流时,一次状态查询没有得到应答不再中断等待。以前在 GUI 里打开大设计等操作会让查询
  超时,工具随即报告失败,而 run 其实还在跑。等待期间工程被关闭时,连续 3 次查询报错就会结束并给出原因。
- 等待超时或会话断开时,会说明 run 没有被停止,并给出 `get_run_progress` 的调用方式,避免重复启动。
- Tcl 模式下单行输出超过 64 KB 不再报错,剩余的输出也不再混进后面的命令。
- GUI 模式下单次输出超过 10 MB 时,只有这条命令报错,会话可以继续使用。以前之后的命令会全部失败。
- `start_session` 遇到你自己打开、正在忙的 Vivado 时,不再把它当成 MCP 启动的。以前 `stop_session` 会把它
  关掉,未保存的内容会丢失;现在改为接管,停止会话时只断开连接。
- 输出中以 `Vivado` 开头的正常内容不再被删掉,例如综合策略 `Vivado Synthesis Defaults`。
- 安装路径含中文或 `$`、`[` 等字符时,`start_session` 能正常启动 GUI 会话。以前只能等到超时。
- 同时用同一个会话名调用两次 `start_session`,只会启动一个 Vivado,两次调用得到同一个会话。以前会启动两个,
  其中一个再也关不掉。关闭会话的同时又用同名启动,也不再丢失新会话。
- `start_session` 途中取消请求或断开客户端时,已启动的 Vivado 会立刻关掉,以前会一直留在后台。
  Windows 上强制关闭 Tcl 模式的会话时,`vivado.bat` 启动的 `vivado.exe` 也会一起结束。
- `program_device` 会跳过 Zynq 的 `arm_dap`。JTAG 链上有多个 FPGA 时,选型号与比特流一致的,并列出链上的
  全部器件。以前总是用第一个,Zynq 板子上可能选到不能编程的 `arm_dap`。
- `get_ip_status` 按 Vivado 的真实表格解析,没有明确标为最新的 IP 都会列出,不再误报“全部最新”;
  `Unlocked` 不再算作锁定。
- 资源报告支持 UltraScale、UltraScale+ 和 Versal 的行名,以及 `Slice LUTs*`、半个 BRAM 和 `<0.01`。
  读不出的核心行会标为 `[DEGRADED]`。
- `verify_io_placement_tool` 会列出没找到的端口和读不了的 XDC,这时不再报告引脚全部正确。
- 有寄存器没有时钟或内部端点未约束时,`check_bitstream_readiness` 和 `get_pre_commit_summary` 由 `READY`
  改为 `WARN`,时序报告也会提示。
- `get_critical_warnings` 在 run 失败但日志没有错误行时会明确说明。详情没读全或 run 未完成时,不再报告
  “已消除”,也不覆盖上次快照。存在用户目录里的快照按工程分开。
- 违例路径的 IOB 建议直接填好端口名,输出端口的寄存器位置改为端口之前。时钟名带特殊字符时,
  建议里的命令也能直接使用。
- `xdc_auto_fix` 写入的行尾注释前补上分号。缺分号时 Tcl 会把注释当成命令参数,约束可能不会生效。
  `xdc_lint` 新增 `COMMENT_NO_SEMICOLON`,报告缺分号的行尾注释。
- XDC 解析支持 `[get_ports led[0]]`、`led\[0\]` 和双引号写法,不再截断端口名,也不再写出不闭合的花括号。
- `xdc_auto_fix` 不再覆盖用 `[list ...]`、`[all_inputs]`、`-filter`、变量或跨行花括号设置的 IOSTANDARD。
  无法确认时提示 `IOSTANDARD_UNRESOLVED`,不生成补丁。
- `xdc_auto_fix` 写回时,没有补丁的行逐字节不变,行尾也保持原样。写回失败时保留已有的 `.bak` 备份。
- `verilog_compile_check` 不再因注释、字符串内容,或只含 package、interface、class、宏定义的文件而误报。
- VCD 的日期或注释含 GBK 字符、无关的 real 信号为 `nan` 或 `inf` 时,仍可查询波形。
- `parse_bit_header` 支持超过 10 MB 的 `.bit` 文件。文件不完整时会提示 `[WARN]`,缺少器件信息时直接报错。
- 离线解析 `.xpr` 时,仿真顶层取自当前激活的仿真集。带 BOM 的 `.ltx` 文件也能读取。
- Windows 上把输出重定向到文件、管道,或由 AI 助手运行命令时,`vivado-mcp install` 和 `uninstall`
  不再因为代码页写不出 `✓`、`⚠` 而崩溃。以前改完 `Vivado_init.tcl` 才报错,看起来像是失败了;
  检测到其他 MCP 产品时,还没写入就会中断。英文 Windows 上 `doctor` 和 `--help` 也有同样的问题。
  现在写不出的字符显示为 `?`。
- `vivado-mcp install`、`uninstall` 和 `doctor --fix` 不再改坏 `Vivado_init.tcl` 里非 UTF-8 的内容。
  中文 Windows 上这个文件常用 GBK 编码,以前安装一次,里面的中文注释和路径就会变成乱码。
  如果已经受影响,可以从同目录的 `Vivado_init.tcl.vmcp_backup` 找回原内容。
- Windows 上 vivado-mcp 装在含中文的目录里(例如用户名是中文)时,`vivado-mcp install` 写入的脚本
  路径能被 Vivado 正确读取。以前 Vivado 会找不到脚本,无法用 `attach` 连接,而 `doctor` 仍显示正常。
  任何系统上路径含 `$`、`[`、`{` 时也有同样的问题。受影响的用户请重新运行一次
  `vivado-mcp doctor --fix`,其他用户不用重装。
- `Vivado_init.tcl` 里的注入代码缺少结束标记时,`install`、`uninstall` 和 `doctor --fix` 不再改动文件,
  并说明该补上哪一行。以前会把开始标记后面的内容全部删掉,包括用户自己写的。
- `install`、`uninstall` 或 `doctor` 后面写的 Vivado 路径不对时会直接报错,`doctor --fix` 也不修改任何
  文件。以前会改用自动找到的另一个 Vivado,并修改那个版本。
- Windows 上没有权限写入 Vivado 目录、而且 `Vivado_init.tcl` 还不存在时,`vivado-mcp install` 会立刻提示
  权限不足。以前会不停地重试,看起来像卡死。写入中途失败时也不再留下临时文件。
- `vivado-mcp install --port` 只接受 1 到 65535,以前会把无效的端口写进 `Vivado_init.tcl`。
  `doctor --port` 现在比较完整的端口号,以前装的是 9999 时,检查 999 也会显示正常。

### 文档

- README、工具参考、实机示例和 Claude Code Hook 四个页面重写了文字,说法更直接,去掉了难懂的缩写和行话。
- 这四个页面新增英文版(`*.en.md`),页面顶部可以切换语言。工具返回的内容仍是中文。
- 实机示例里的时序违例改用新的 `CLOCK_SKEW` 分类和建议,并说明什么情况下不会归为时钟偏斜。
- 文档测试同时检查中英文两套页面:工具表、数量、链接、语言切换和章节结构。
- README 的手动配置只介绍 Claude Code 和 Codex,并说明其他支持 MCP stdio 的客户端怎么写。

## [0.3.29] — 2026-12-24

> 本版新增一条生成环境报告的命令,修好新版 Vivado 的自动检测,并重写了 README。
> MCP 工具、TCP 协议和 `vivado_mcp_server.tcl` 都没变,已安装的 `Vivado_init.tcl` 不用重装。

### 新增

- `vivado-mcp doctor --report`:输出可直接贴到 GitHub issue 的 Markdown 环境报告,
  包含版本、自检结果和最近一次 GUI 启动的两份日志尾部。用户名、主目录、主机名和
  授权服务器地址会先隐去;工程路径保留,发之前请看一眼。只读,不能和 `--fix`、`--json` 同用。

### 修复

- 自动检测支持 Vivado 2025.x 起的安装目录 `<根目录>/<版本>/Vivado`,包括新的默认根目录
  `AMDDesignTools`。以前这类安装必须手动设 `VIVADO_PATH`,而且版本号显示为 `unknown`。
  两种目录并存时,仍优先选旧目录里的版本,和以前一致。
  目录结构依据 AMD UG973,没有在 2025.x 真机上验证。
- `vivado-mcp doctor` 遇到无法访问的客户端配置(权限不足、Windows 不受信任的装入点)时
  不再整个崩溃,而是把这一项标为 critical,其余检查照常完成。

### 文档

- README 重写:加了动画头图和实机演示,安装缩成三步,按「你说什么、它做什么」介绍功能。
- 长内容移到单独页面:`docs/TOOLS.md`(工具、Prompt、命令行、架构)、
  `docs/EXAMPLES.md`(实机对话)、`docs/CLAUDE_CODE_HOOKS.md`(Hook 配置)。
- 新增测试,检查文档里的工具表、数量和仓库内链接与实际一致。
- Bug 模板加了环境报告一栏,会话模式选项改成现在的 `gui` / `tcl` / `attach`。

## [0.3.28] — 2026-12-24

> 本版让 MCP 启动的 GUI 不再被已知弹窗卡住,Vivado 退出后能看到原因,
> 并把仿真打印和真实进程信息交给 AI。没有新增 MCP 工具,TCP 协议和
> `vivado_mcp_server.tcl` 不变,已安装的 `Vivado_init.tcl` 不用重装。

### 行为变化(升级前请看)

- **MCP 启动的 GUI 使用独立工作目录,相对路径的基准变了**:工作目录从 MCP 进程的目录改为
  `<临时目录>/vivado-mcp/sessions/<session_id>_<时间>_<短 uuid>/`。Tcl 里的相对路径
  (`open_project foo.xpr`、`source x.tcl`、`launch_simulation` 的相对输出)现在以它为基准,
  依赖旧基准的脚本要改成绝对路径。实际目录写在 `start_session` 启动信息和 `list_sessions` 的
  `cwd` 字段。临时目录含非 ASCII 字符或创建失败时,退回继承调用方目录并在启动信息里警告。
  attach 和 `mode="tcl"` 不变。
- **`pid` 字段改名**:`list_sessions` 和 `vivado://session/{id}/status` 不再输出 `pid`,
  改为 `vivado_pid`(Tcl `[pid]`,真实 vivado.exe)和 `launcher_pid`(spawn 的外层进程,
  Windows 上是 vivado.bat 的 cmd)。attach 只有 `vivado_pid`。查询失败时 `vivado_pid` 为空,
  启动信息写明原因。`stop_session` 仍按 `launcher_pid` 杀进程树。
- **`stop_session` 不再扫描并删除 MCP 目录下所有 `vivado_pid*.str`**(旧行为会删掉其他实例的文件):
  现在只删本实例的 `vivado_pid<pid>.str`,正常停止时再删专用目录下的 `.Xil/`,目录空了就删除目录,
  其他文件原样保留。attach 什么都不删;Vivado 意外退出后什么都不删;pid 未知时不删 `.str`。
- **`list_sessions` 不再只是读取**:发现已退出的会话时,会把它转入退出记录并列出。
  连续调 `list_sessions` → `stop_session` 不会得到"不存在"。
- **README 的 session-guard 钩子**:MCP 启动的实例不再把 `.str` 写到项目目录,钩子只对
  退回继承目录的实例和手动打开的实例有意义。

### 修复

- **`Unable to Open File` 弹窗卡住命令**(根因在 Vivado:task 里的 `$finish` 就会弹 2 个,
  不经过 MCP 也一样):MCP 启动的 GUI 在命令执行期间自动关闭这个标题的弹窗,方式是向该窗口
  投递 Esc,不抢前台,只处理本会话的 vivado.exe。结果里写明关闭了几个并建议把 `$finish` 移出 task。
  超时之后才关闭的,说明附到下一条结果上并写清属于之前的命令。attach 会话只报告,不发按键。
  其他标题(`Background Task`、`Synthesis Completed` 等)只报告,不关闭。非 Windows 没有这些行为。
- **卡住时看不出是弹窗**:命令超时、"上一条命令仍在执行"、`list_sessions` 这 3 处,
  现在会写出弹窗标题和主窗口是否被禁用(`blocking_dialogs` / `main_window_disabled` 字段)。
- **Vivado 退出后只回答"会话不存在"**:现在报告退出码、`vivado_pid`、工作目录、最后一条命令、
  `hs_err_pid*` 文件路径和正文、Vivado 日志尾部、启动器日志尾部。工具返回、`list_sessions`、
  `vivado://session/{id}/status` 都能看到;命令执行中断开时,同一条错误里就带上。
  退出码的文字保持中性:0 为正常退出,非 0 为异常退出,不断言是崩溃。
  `stop_session` 或同 id 的 `start_session` 清除记录,最多保留最近 10 个。
- **用户手动关闭 GUI 后会话仍显示存活**:对端正常关闭连接(FIN)时写端不会自动关,
  `is_alive` 现在同时看 reader 是否已读到 EOF。
- **GUI 模式看不到 `$display`**:它不进 Tcl 返回值,只进 `-log` 文件。MCP 启动的 GUI 里,
  命令位置出现 `run`、`launch_simulation`、`relaunch_sim` 时,把日志新增内容附到结果后,
  超时错误也附;最多保留尾部 8000 字符,截断时写明总字节数和日志路径。
  `source` 脚本里的 `run` 不附,到 `startup_log` 路径查看。attach 会话附一行 `[DEGRADED]` 说明。
- **中文路径警告只看 MCP 进程的目录**:现在检查 Vivado 的实际工作目录。
- **超时后迟到的异常用户看不到**:日志级别从 debug 提到 warning。
- `safe_tcl` 的 `args`、`set_wave_zoom` 的 `wcfg`、`set_wave_analog` 的 `min` / `max` 改为接受 null：之前 schema 公布 `"default": null`，客户端显式传回 null 却被参数校验拒绝。
  （[#7](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/7)，[@vishalhabib99](https://github.com/vishalhabib99)）

### 文档

- `run_tcl` 说明增加:task 里的 `$finish` 会弹窗;Tcl 8.5 没有 `lmap`;
  `create_bd_port` 没有 `-freq_hz`,用 `set_property CONFIG.FREQ_HZ`;仿真打印的获取方式。
- README 新增贡献者名单，感谢所有提交代码和反馈问题的人。

## [0.3.27] — 2026-10-31

> 本版修复 MCP 启动的 Vivado 跑不了 `launch_simulation` 的问题,
> 并让 `safe_tcl` 不再与 Tcl 花括号冲突、无界面 Vivado 不再占用 9999。

### 修复

- **MCP 启动的 Vivado 跑 `launch_simulation` 必挂**:`NoDefaultCurrentDirectoryInExePath`
  只要存在就生效,值是 0 也一样,只有删掉才放行。Claude 客户端会把它注入自己派生的进程,
  MCP 拉起的 Vivado 原样继承,compile.bat 因此找不到。现在 gui / tcl 两种模式启动
  Vivado 时都会从子进程环境里删掉这个变量。真机实测(Vivado 2019.1,Win 11 build 26100):
  不手动 unset,两种模式下 `launch_simulation` 都能直接跑通。
- **启动警告改为反映真实机制**:去掉"Win 11 24H2 默认开启"的推断。只有接管(attach)
  非 MCP 启动的 Vivado、且注册表里存在该值(任意值)时才警告。建议改为 `reg delete`
  删值,或在 Vivado 里 `unset ::env(NoDefaultCurrentDirectoryInExePath)`;
  不再建议"设成 0",因为那样会让它继续生效。
- **接管已打开工程的 GUI 时说明工程**:`start_session` 的返回信息会写出工程名和目录,
  并提醒在该会话 create / open_project 会切走 current_project(实测 2019.1 不会关闭原工程,
  两者同时打开)、close_project 会关掉它;需要新工程时应先征得用户同意,
  或用 `start_session(port=0)` 另开实例。
- **`safe_tcl` 占位符不再与 Tcl 花括号冲突**:只有 `{N}`(N 为数字)算占位符,
  `{Memory Initialization Files}`、`{*}`、`{}` 等原样交给 Tcl。此前 `{}`、单独的 `}`
  会抛出未捕获的 ValueError。`{N}` 越界时返回 `[ERROR]`。兼容性:以前按旧报错写成
  `{{...}}` 的模板,现在会把双花括号原样送进 Tcl,需要改回单花括号。
- **无界面 Vivado 不再占用 9999**(TCP server 启动时机变更):已 install 的机器上,
  `start_session(mode="tcl")` 和 launch_runs 的 batch 子进程也会经 `Vivado_init.tcl`
  起 server 占住 9999,之后 `mode="gui"` probe 9999 会接管到这个看不见的会话。
  Vivado_init.tcl 阶段即使是 GUI,`::rdi::mode` 也还是 `tcl`,所以 server 脚本改为
  `after idle` 推迟到事件循环里再判,只有 `gui` 才启动;`-source` 阶段(mode 已是 gui)
  仍立即绑 MCP 分配的端口,延迟回调发现 server 已在就跳过。
  真机实测(2019.1):tcl 模式 9999 空闲;手动打开的 GUI(带或不带 `-mode gui`)9999 可连;
  `mode="gui", port=0` 只监听分配端口,无 rebind。

### 认知更正

- 0.3.16 的结论"注入 env=0 不行 → cmd 只读注册表,唯一根治是改注册表"是误判。
  env=0 不行,是因为变量仍然存在;删掉变量(Python 侧移除,或 Tcl 里 `unset ::env(...)`)
  就能放行。本机注册表无此值,从资源管理器启动的进程里也没有这个变量,
  "24H2 默认开启"在本机不成立。

## [0.3.26] — 2026-09-22

> 本版提供 32 个 MCP 工具、11 个 Prompt 和 5 份随包分发的 Skills，
> 补齐时序、CDC 与波形的结构化证据，并移除手写 PITFALLS 建议框架。

### 工作流分发与 CDC 证据

- 新增 `get_cdc_report`：现场/离线原始报告转有界 JSON，区分规则检查条目、时钟对、明细与豁免，缺失或空报告保持未验证，不授予完整签核。
- 五份 Skills 随 Python 包分发，增加 `skills list` / `skills export`；显式目录导出保留已有修改，不改变客户端配置。对应 MCP Prompt 读取同一正文。
- 增加 CDC 与 XDC 编写/覆盖核对 Skills，追加工程接管、波形查询和约束编写 Prompt；原八项名称与顺序保留。
- 全流程补静态预检、适用时的有限自检仿真和逐阶段结果；缺 testbench 明示功能未验证，构建成功不掩盖仿真失败。

### 时序证据、波形查询与 Skills

- `get_timing_report` 新增 JSON 输出、离线报告读取和 JSON 基线比较；保留默认文本调用。结构化结果包含 setup / hold / pulse-width 指标、来源摘要、设计阶段、缺失证据和有条件的观测差值，不凭数值差异宣称完整 signoff。
- 修正设计阶段与烧录就绪检查中的证据判断：其他 run 已完成不能证明当前打开的是布线后设计；缺失日志、未知计数与不完整时序不能成为 READY。
- 新增只读 `query_waveform`，有界解析 VCD 的层次、向量、X/Z 和时间窗内事件，支持值匹配、变化、未知值、多信号相等条件。当前不支持 WDB/FST，不执行任意表达式，不将查询结果当成仿真 PASS。
- 新增三个仓库 Skills：工程接管、时序收敛、波形排障；更新现有 timing / simulation Prompts，并保留八个 Prompt 名称与顺序。
- 移除 PITFALLS 踩坑功能及 `PITFALLS.md`：删除基于关键词追加手写建议的框架和参数覆盖结果中的 quirk 附注；保留 Tcl 原始执行摘要、超时状态说明与结构化诊断。
- 波形工具的用法见 `docs/DIAGNOSTICS_GUIDE.md`，移除关于系统禁止自动截图的绝对化描述。

### GUI 启动诊断

- 从 [PR #5](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/5)
  （[@lingshuncangqiong](https://github.com/lingshuncangqiong)）独立采用 GUI
  启动日志增强：分别保存 Vivado 日志与启动器 stdout/stderr，启动失败、提前退出
  或连接超时时返回日志路径、文件状态及有界尾部，方便定位 [Issue #6](https://github.com/mapleleavessssssss-wq/vivado-mcp/issues/6)。
- 日志默认保存在系统临时目录的 `vivado-mcp/logs` 下，可用
  `VIVADO_MCP_LOG_DIR` 指定目录；成功启动后可从会话状态查看路径。
  日志读取失败保留原始启动错误，attach 到已有 GUI 时不创建启动日志。
- 本次仅增强诊断，保留现有启动器、端口、握手与进程管理行为；尚未确认
  Vivado 2018.3 / Python 3.13 / Windows 11 报告环境中的启动失败根因。

## [0.3.25] — 2026-08-09

> 本版基于同类 Vivado MCP 的协议、工作流和安装体验调研，吸收有效模式，
> 但继续坚持“30 个精选工具 + `run_tcl`”而不是扩张到数百个 Tcl facade。
> 测试基线 766 → 799。

### 环境诊断与安装

- **新增 `vivado-mcp doctor`**：默认只读检查包版本、Vivado executable、
  `Vivado_init.tcl` 注入、第三方注入冲突、随机 token TCP 协议握手，以及
  Claude Code / Codex MCP 配置；支持稳定 `--json` 输出。
- **受限 `doctor --fix`**：只修复明确标记为 fixable 的项目，复用现有幂等
  `install()`，修改客户端配置前首次备份并通过同目录临时文件原子替换。
  不删除第三方注入、不 kill 端口占用者、不自动升级 Python/Vivado。
- Python 3.10 增加条件依赖 `tomli`，保证 Codex TOML 配置检查/修复与
  Python 3.11+ 的 `tomllib` 行为一致。

### MCP 工作流

- **5 → 8 个 Prompt**：保留 `fpga_workflow`、`debug_timing`、
  `debug_gt_mapping`、`debug_ip_config`、`debug_pcie` 的名称和注册顺序，新增
  `simulation_bringup`、`cdc_audit`、`ila_hardware_debug`。
- 抽取共享的证据闭环：前置条件、新鲜 baseline、问题分类、一次一个最小安全
  修改、同指标复测、连续两轮无改善停止、固定输出。每篇控制在约 2.2K-2.7K
  字符，只引用现有工具或 `run_tcl`，不复制 10K+ 字符的重型方法论文档。

### 协议与长任务

- **修复 GUI 超时后的响应串台**：旧实现允许命令 FIRST 超时后立即发送 SECOND，
  迟到的 FIRST 响应可能被误认成 SECOND 结果。stdio 也可能混入旧输出。两种
  Session 现使用 single-inflight + `asyncio.shield` 保留响应所有权；旧响应完成
  前明确拒绝下一命令，完成后自动恢复 READY。
- **综合/实现支持启动即返回**：`run_synthesis` / `run_implementation` 新增兼容
  参数 `wait=True`；传 `wait=False` 时返回稳定 `session_id:run_name` job id，
  后续复用 `get_run_progress` 查询，无需新增 async facade 工具。
- 同名 run 的 Running/Queued 检查与 `reset_run` / `launch_runs` 合并为单次 Tcl
  原子操作，避免并发工作流重置正在运行的综合或实现。
- 未照搬“按进程名结束全部 XSim”的 `sim_stop`。当前架构无法证明 xsim 进程对
  session/job 的归属，贸然实现会影响其他工程；继续使用有限时运行和
  `close_sim -force` 软停止，精确硬停留待受管仿真 job 模型。

### 展示页

- README 首屏重构：突出本地 Vivado 边界、30 tools / 8 prompts / 2 resources、
  五分钟上手与 `doctor`；新增工作流门禁表、Mermaid 架构图、异步运行和协议
  安全说明。
- 本地 `research/synthpilot-analysis/` 加入 `.gitignore`，第三方分发包、展开内容与
  分析材料不会进入源码仓库、wheel 或发布产物。

## [0.3.24] — 2026-08-08

> MCP Python SDK 2.0 发布后，PyPI 上的 `mcp>=1.0.0` 会解析到不兼容的 v2，
> 导致 vivado-mcp 新安装环境启动即报 `ModuleNotFoundError`。本版完成 SDK v2
> 迁移，并一并发布自 0.3.23 以来已在 main 验证的诊断、Vivado 2018.x 兼容、
> CI 与展示页改进。测试基线 754 → 766。

> GitHub issue #2(Vivado 2022.2 / Win10 GUI 模式 `launch_simulation` 报
> `[Common 17-180] Spawn failed: Broken pipe`)触发的诊断链补强。定性:该报错是
> Vivado **自身 spawn 子进程失败**(最常见根因:杀软拦截 .bat / 工程在
> Desktop-OneDrive 同步目录),非 MCP 功能 bug;但现有诊断引导有三个短板,本轮修复。

### 社区贡献

- **迁移到 MCP Python SDK 2.x**（[#3](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/3)，[@Sapient610](https://github.com/Sapient610)）：
  `FastMCP` / v1 `Context` 导入迁移到 `MCPServer` / v2 `Context`，依赖约束改为
  `mcp>=2.0.0,<3`。已通过真实 stdio 握手、30 工具 + 1 Resource + 5 Prompts
  注册与调用验证，以及 Ubuntu / Windows × Python 3.10 / 3.11 / 3.12 CI 矩阵。
- **兼容 Vivado 2018.x IPDEF-only IP 元数据**(#1,@czaozhiyuan):2018.x 的 IP
  对象只有 `IPDEF` 没有 `VLNV` 属性,`inspect_ip_params` / `get_project_info`
  的裸 `get_property VLNV` 会报 `Common 17-39` 提前失败。现先 `list_property`
  探测,优先 VLNV、fallback IPDEF、都没有则 `<unknown>`;VLNV 存在时(2019.1+)
  行为不变。贡献者真机 Vivado 2018.3 验证。残余风险留档:`list_property` 在
  2018.x IP 对象上的可靠性依赖该真机验证(旧代码在 2018.x 上从未执行到这一步)。

### 诊断链修复(issue #2)

- **新增 `Spawn failed` 专项 W-hint**(`server.py`):`run_tcl` 输出含
  `Spawn failed` 时自动追加根因清单(杀软拦截 / OneDrive 同步目录 /
  `NoDefaultCurrentDirectoryInExePath` 策略,按概率排序)+ 引导调
  `get_critical_warnings(run_name='sim_1')` 做判别实验。`error_only=False`:
  AI 用 `catch {launch_simulation}` 包裹(rc=0)时也触发。此前该报错的真错文本
  只出现在 run_tcl 返回里,不落任何日志,日志扫描层物理上打不到。
- **修 scripts-only fallback 的假 "✓" 结论**(`tcl_scripts.py` RUN_BAT_STEP +
  `warning_parser.py`):Tcl `exec` 的子进程 POSIX spawn 失败 / 被杀
  (CHILDKILLED,杀软场景)此前被并进 rc=0,fallback 输出"✓ 复刻的 .bat 步骤
  全部正常退出…wrapper 失败而非脚本失败"的假结论,把杀软拦截误导向改注册表。
  现细分 errorcode:非 CHILDSTATUS/NONE 置 rc=-4,渲染"✗ 子进程未正常退出"
  (全量展示被杀前输出 + errorcode 原文)+ 杀软定向结论,并停跑后续步骤。
  **协议变更**:`VMCP_BAT_RUN:rc=` 取值域新增 -4(解析/渲染侧已同步)。
  顺带修 Linux:RUN_BAT_STEP 此前对 glob 到的 .sh 硬跑 `exec cmd /c`(Linux 无
  cmd,必然 POSIX ENOENT 假结论),现按 `$::tcl_platform(platform)` 分派
  `cmd /c` / `sh`。
- **空日志不再击穿 fallback 触发条件**(`diagnostic_tools.py`):spawn 秒死场景
  launcher 可能留下 0 字节 xsim log,此前一个空文件就绕过 scripts-only fallback,
  掉进"未命中关键词、加大 tail_n"的死胡同。现在"日志全缺 或 全空"都触发 fallback。

### CI 修复

- **修 ci.yml windows 矩阵长红**(2026-05-25 起持续 failure,README 的 CI 徽章
  一直是红的):0.3.18 加的两条 GBK→mbcs 还原测试隐含假设系统 ANSI 代码页 =
  CP936(中文 Windows),GitHub 的 en-US runner(CP1252)把 GBK 字节解成 Latin
  乱码必然失败。现按 `GetACP() == 936` gate,中文 Windows 开发机上仍实跑。
### 文档 / 展示页

- README 首屏重排：明确目标用户、本地 Vivado 边界与 MCP SDK 2.x 依赖；新增
  带 PR/Issue 证据的 Vivado 兼容矩阵和首次调用冒烟验证；「快速开始」前移，
  「0.3 系列新增了什么」折叠进 `<details>`
- 修正展示案例把 Basys 3 与 Kintex-7 写成同一硬件环境的歧义，并收紧未注明
  测试条件的绝对化性能/兼容性表述
- `CONTRIBUTING.md` 新增「Tcl 协议规则」一节(sentinel 命名空间 / `__` 变量前缀 /
  花括号转义等 6 条硬规则);PR 模板死链修复(此前引用未随仓库分发的
  `.trellis/spec/` 内部路径,外部贡献者不可见,PR #1 作者实际踩到)
- pyproject 元数据:keywords 补 `model-context-protocol` / `verilog` / `claude`,
  classifiers 补 Windows / Linux,urls 补 Changelog(PyPI 页面渲染,下次发版生效)

## [0.3.23] — 2026-06-15

> 本次 PyPI 发布(v0.3.23)同时包含下方 [0.3.22] 体检轮(此前已 commit 未 tag)。

> 2026-06-15 场景轮:discovery workflow(53 候选 → 对抗 facade 过滤掉 33 → 20
> 存活 → 7 shortlist)+ 真机经验性验证,落 3 个 G4 离线 introspection parser
> (用户选定)。工具数 27 → 30,全部纯 Python、零 Vivado 依赖、可对真文件离线
> 单测。测试 695 → 754。

### 新工具(离线摸底,无需 Vivado 会话)

- **`parse_xpr`** — 离线解析 .xpr 工程文件,秒级拿 part/顶层/源文件(按 fileset
  分组,含 .v/.mem/.xci IP)/XDC/synth+impl runs 及 Strategy。对照 get_project_info
  需先 start_session + open_project(且中文工程根目录触发 TclStackFree 崩),本工具
  完全离线、CI 友好。真机验证:离线解 gauss_noise.xpr 逐字段 == live get_property
  (part=xc7k325tffg676-2 / top=gauss_noise_top / 7 源 / runs=synth_1+impl_1)。
- **`parse_bit_header`** — 离线解析 .bit 比特流头部(只读 TLV 头,不读 payload):
  设计名 / 目标 part(原始 `7k325tffg900` + 规整 `xc7k325tffg900`,.bit 本就去 xc
  前缀 + 去速度等级)/ 构建日期时间 / SHA256。烧录前防错板(part 比对)、交付/返修
  对账。`info commands read_bitstream*` 实测为空,Vivado 无 Tcl 命令读离线 .bit。
- **`parse_ltx`** — 离线解析 .ltx ILA 探针清单(Vivado 2019.1 是 **JSON** 不是 XML):
  每个 hw_ila 的 probe 名 / 位宽 / 映射 net。连板抓波前先拿清单辅助写
  TRIGGER_COMPARE_VALUE;`get_hw_probes` 需板子在手 + 活 hw session,本工具完全离线。

### 设计纪律

- 三者均满足"Tcl 做不了/做不好"准入(G4 跨会话纯 Python),同 `compare_xci` /
  `wcfg_editor` 范式(analysis/ 纯解析 + tools/ ≤80 行薄壳)。discovery 轮 53 候选
  里 33 个被对抗 facade 过滤驳回,兑现 less-is-more。

## [0.3.22] —(并入 v0.3.23 发布)

> 本版 = b8e748b(wave 工具 + 端口 B 方案,已合入未发布)+ 一轮全方位体检
> (59-agent 审计,17 条 P0/P1 经三视角对抗验证确认,0 误报)+ S3 反馈 PRD
> 实施 + 收尾 review 修复。工具数 25 → 27(仅 b8e748b 的两个 wave 工具,
> 体检轮零新增,less-is-more 兑现)。测试 526 → 695。

### 新工具(b8e748b)

- **`set_wave_zoom`** — XSim 无 Tcl zoom 命令,正则就地改 .wcfg
  `<zoom_setting>` 后 close -force/open 重载;BOM/CRLF/中文逐字保留。
- **`set_wave_analog`** — `WaveformStyle=STYLE_ANALOG` 配方封装
  (STYLE_ 前缀 / DESIGN_OBJECT 寻址 / 空对象判空三静默坑)。
- **多开端口 B 方案** — spawn 不再扫端口池:`bind(("",0))` 拿确切空闲端口,
  tcl server 绑不上即退出;`session_id→(port,pid)` 映射,stop 按 pid 精杀。

### 安全(体检确认,P1)

- **TCP Tcl server 改绑 127.0.0.1**(原 0.0.0.0)— 局域网内任意机器原本可
  向 Vivado 发任意 Tcl(= 任意代码执行)。如确需远程 attach 场景请提 issue。
- **`_handshake` 补 magic token 校验** — 0.3.21 的 token 反射验证只加在了
  probe,attach 握手路径漏掉;现统一为单一实现两处复用(B16 反 fork 纪律)。

### 修复(体检确认 P0/P1,全部带回归测试)

- **[P0] xdc_lint/xdc_auto_fix 不认通配符与 -dict 形式 IOSTANDARD** — 误报
  MISSING_IOSTANDARD 并插入覆盖用户真实电平的约束(改坏 XDC)。lint 改 Tcl
  glob 语义匹配 + -dict 解析 + **跨文件聚合**(IOSTANDARD 与 PACKAGE_PIN 分
  属不同 XDC 的常见组织方式)。
- **XDC 写回安全** — 原 utf-8+errors=replace 读 GBK 文件再写回会把中文注释
  全打成 U+FFFD;现编码探测(utf-8→gbk)同编码写回 + `.bak` 备份 + 临时文件
  原子替换 + CRLF/LF 保留;不可解码文件拒写并在报告露出 ENCODING_DEGRADED。
- **create_clock 续行(行尾 `\`)误报 CLOCK_NO_PERIOD** — parser 层折叠续行;
  fixer 对续行场景拒绝就地改(归 skipped),插入点推进到续行链末尾。
- **GUI 路径 JSON 转义漏 0x00-0x1F 控制字符** — 输出含 ESC/ANSI 序列时
  Python 端 json.loads 抛异常吞掉整条命令结果;tcl 端补 `\u00XX` 映射。
- **spawn 失败/超时不清理已启动的 Vivado** — 真孤儿进程(不进 _sessions,
  stop 无从触达);现失败分支按记录的 pid 清理 + session_manager 兜底。
- **timing_parser 摘要 'NA' 直接 float() 崩溃;表头缺失静默判 PASS** — 新增
  parse_status 三态,NA 报"无时序约束"、格式不识别报 [DEGRADED],绝不默认
  PASS;check_bitstream_readiness / get_pre_commit_summary 同步消费。
- **util_parser 在 2020.1+ 含 Prohibited 列的报告上整列错位**(误报 CRITICAL)
  — 改表头动态定位列;格式不识别显式 [DEGRADED] 而非静默 0 条。
- **verilog_compile_check 对 .sv 缺 -g2012** — 合法 SystemVerilog 误报 FAIL;
  另:iverilog `sorry:` 诊断归为 error(原会产出空 WARN 报告)。
- **generate_bitstream 安全门检查失败静默放行** — 现显式 [DEGRADED] 标记
  (含具体原因),不拦截但 AI/用户必然看见。
- **inspect_ip_params 不查 is_error** — 错误目标时假报"该 IP 没有 CONFIG.*
  参数";get_critical_warnings / flow 诊断概览同类问题一并修。
- **set_wave_zoom 带空格路径必炸** — wcfg 路径过 to_tcl_path 转义;同修
  unsaved 文案 FILE_NAME→FILE_PATH(原指引会撞 [Common 17-54])。
- **VMCP_POLL Tcl 片段与轮询循环两处复制** — 收口 tcl_scripts.py 单一定义
  + 共享 helper(B16 反 fork 纪律)。

### S3 反馈 PRD(0.3.22 计划项全部落地)

- **A1:list_sessions 主动探活 known sessions** — 原 is_alive 纯本地状态,
  Vivado 内部 server 挂了仍报活。现 fresh-connection 并发探活(asyncio
  gather,不阻塞 event loop);探活失败给中性 note(「可能正忙或挂死,勿立即
  stop_session」),**不会**把正在跑长命令的健康 Vivado 引导成 kill 目标
  (execute 超时后 _pending_response 窗口内跳过探活)。
- **A2:start_session banner 显示当前 project** — project 为空/"New Project"
  时提示先 open_project;查询走一次性独立短连接,绝不污染主连接。
- **B1/B2/B3 quirk hint** — `-scripts_only` 重生擦除提醒、wcfg BOM 损坏处置、
  [Coretcl 2-27] 路径排查指引(多层 glob,Tcl 无 ** 递归)。
- **B4:run_synthesis/run_implementation 显示 applied_generic /
  applied_verilog_define**(空值明示「(无)」,附 quirks §3 生效核对提醒)。
- **C2:get_utilization_report 加 detail 参数** — Block RAM 子表
  (RAMB36/FIFO* / RAMB36E1 only / RAMB18 / RAMB18E1 only);默认输出逐字节
  向后兼容。
- **hint 框架升级** — `_QUIRK_HINTS` 改三元组带 error_only 标记:内容型
  hint 在 rc=0 也能触发(A1 误报场景 rc=0,原框架永不触发);A1 误报命中时
  抑制矛盾的 A2 清理指引。
- **超时 hint** — run_tcl 超时追加「超时≠失败,Vivado 仍在执行,勿重发」
  指引(非工程模式长命令最易踩)。

### 场景覆盖(FPGA 全工作流盘点,零新工具)

- **prompts 修死引用** — debug_timing/debug_pcie 引用 0.2.0 已删的
  `report()` 工具;debug_timing 重写为 2019.1 验证过的时序收敛升级链
  (clock_interaction → cdc → methodology → qor_assessment → high_fanout →
  design_analysis);fpga_workflow 补 write_project_tcl 工程入库步骤。
- **第三方仿真器诊断 guard** — target_simulator 非 XSim 时不再用 XSim 日志
  布局得出误导结论(含陈旧 XSim 日志场景)。
- **get_next_suggestion 补仿真档** — 有 testbench 且没跑过行为仿真 → 先
  launch_simulation(原决策表从可综合直接跳综合)。
- **verilog_compile_check 挡 .vhd/.vhdl** — 返回 SKIP + check_syntax 替代
  方案(原会喂给 iverilog 报一堆无关错误)。
- **get_project_info 展示 testbench 列表**(sim_1 独有文件)。
- **docstring 配方** — program_device 补烧 flash 六步配方(write_cfgmem /
  PROGRAM.* 四件套);run_tcl 补 timeout 语义与 §8.6/§8.7 两坑。
- **quirks 新增 §12 多策略并行与增量编译、§13 ILA/VIO 硬件调试配方**
  (wait_on_hw_ila 必带 -timeout / VIO 写后必 commit_hw_vio)。

### 文档同步

- README:工具数 25→27、端口 B 方案语义(删全部「端口池 9999-10003」)、
  hook 节改"可选配置示例"(.claude/ 不随仓库分发,原宣称不成立;示例改
  单行命令 + bitstream-guard 改 ask 不死锁)、verify_io_placement_tool /
  nexys-a7 等名称订正、补 PITFALLS 链接。
- PITFALLS C1 配方订正为真机验证版(glob 寻址 + llength 判空),并指向
  set_wave_analog 工具。
- `::vmcp::start` 加重入守卫 — 修复 init.tcl + spawn -source 双加载导致
  一个 Vivado 进程同时监听 9999 和 auto-alloc 端口。
- 日志默认级别改 WARNING,支持 LOG_LEVEL 环境变量(对齐 logging spec)。

## [0.3.21] — 2026-05-25

### 修复(0.3.19 probe 假阳性 — 现场实测发现)

- **`probe_vmcp_server` 加 magic token 反射验证** — 0.3.19 实测中
  `list_sessions()` 间歇报 `<external@10000>`,但本机**无任何 Vivado GUI 在
  跑**。排查发现 port 10000 被 VMware/Hyper-V vNIC 上的 PID 6408 监听(绑
  192.168.159.1,不是 Vivado);Windows 多接口 weak host model + firewall race
  下被 127.0.0.1 偶发连通,旧 probe 只验响应是 `dict + 含 rc/output 字段`,
  挡不住巧合性回类 JSON 的服务,假阳性。修法:probe payload 改
  `puts VMCP_PROBE_<uuid16>`,vmcp 服务端 captured_puts 会反射 token 到响应
  output,probe 验响应 output 含该 uuid 才判 True。uuid 撞不上,假阳性归零。
- 测试新增 2 项(`tests/test_probe_then_attach.py`):
  `test_returns_false_when_output_lacks_magic_token`(合法 JSON 但 output 不含
  token 时挡掉)+ `test_returns_false_when_output_missing`(缺 output 字段挡
  掉)。468/468 pytest 全过(原 466 + 新 2),ruff clean。
- **协议兼容**:服务端 `vivado_mcp_server.tcl` **零改动**(captured_puts 早就
  把 puts 输出反射进 output);旧 MCP client 升级到 0.3.21 即可,旧 server 实例
  无需重启 / 重 source。

## [0.3.20] — 2026-05-25

### 修复 + 知识库沉淀(XSim 实战 10 项坑收纳 — W+ 路线)

> **设计哲学**:less-is-more 反对加 facade 工具,但**不**反对"把固定信息硬塞给
> AI"。本版本走 W+ 模式:能在 err 触发的坑走 `_safe_execute` 末尾追加 hint(AI
> 必看);写脚本前要知道的进 `run_tcl` tool description(每次调用都加载);用户
> 操作约束进项目根 PITFALLS.md;完整背景留 vivado-quirks.md 作设计文档。

#### A 类(MCP 主动 W hint)

- **A1:`open_wave_database` 在裸 Vivado GUI 里报 `'open_wave_config' failed`
  误报** —— rc=0 但 stderr 输出 err,wdb 实际加载成功。`_safe_execute` 检测到这
  条 err 末尾追加 verify 三连(`current_sim` / `current_wave_config` /
  `get_scopes /*`),AI 不需主动查 quirks。**不改写** 原始 Vivado 输出(透传契约
  保住),只追加。
- **A2:wave 操作失败留下孤儿 sim handle + GUI tab** —— 多次重试 → 多个 simulation_N
  + 多个 tab + 800MB 内存浪费。任何 wave 类命令(`open_wave_database` / `add_wave` /
  `log_wave` / `open_wave_config` / `current_wave_config`)出 err 时自动追加复制粘
  贴的清理片段(while close_sim + close_wave_config) + stop_session 重启兜底。
- **A4:中文 cwd 警告对只读 op 是狼来了** —— `_check_ascii_paths` 警告文本末尾追
  加"受影响命令"段:`create_project` / `synth_design` / `launch_runs` /
  `launch_simulation` 等会写 .runs/.sim/.cache 的命令踩;`open_wave_database` /
  `get_*` / `report_*` / `list_*` 只读 op 不受影响。**零代码逻辑改动,纯文案**。

#### B 类(进 `run_tcl` tool description,AI 每次调用必看)

- **B1:`-filter "name =~ {...[$var]...}"` 污染后续 `set_property` 静默失败** ——
  `[$var]` 触发 Tcl 命令替换,get_scopes 返回对了但 set_property RADIX 静默无效。
  必须改 foreach + regexp 自己过滤。
- **B2:`set_property RADIX` value 大小写敏感** —— `DEC` 静默退回 default,只
  `dec` 生效。Vivado 大部分 property 不敏感,这条反直觉。
- **B3:`wave_design_object` 无 Analog 显示样式属性** —— Tcl 物理上没接口,只
  GUI 右键手点。
- **B4:`add_wave -radix` vs `set_property RADIX` 值集对照表** —— signed
  decimal 叫 `dec` 不叫 `signed`,从 ModelSim 迁过来的脚本会踩。

#### C 类(进项目根 PITFALLS.md,给用户看)

- **C1:Analog 波形显示样式只能 GUI 手点**(B3 的用户侧操作约束)
- **C2:wave window 截图必须 `Win+Shift+S` 自截**

#### 现有 quirks 标注 W hint 自动覆盖

- §6(runme.log tail) → 顶上加"已在 `get_critical_warnings` 自动应用"指针
- §7(sim 多次失败重启) → 顶上加"已在 `_safe_execute` W hint 自动附 cleanup"指针

### 内部架构变化

- `server.py::_DIAG_HINT` 单条模式扩成 `_QUIRK_HINTS` 关键词字典 + `_append_quirk_hints()`
  通用追加函数。每条 hint = `(触发函数, hint 文本)`,触发函数签名
  `(output, command) -> bool`。新 hint 加一行就行。
- `_looks_like_run_failure` 改两参数签名 `(output, command)`,haystack 含命令文本
  让 `launch_runs` 等命令名也能触发(原只看 output)。
- `_safe_execute` 失败路径从"单一 hint 拼接"改成"按 quirk 字典追加 N 段"。

### Updated Files

- `src/vivado_mcp/server.py`(_QUIRK_HINTS 字典 + _append_quirk_hints + A1/A2 触发)
- `src/vivado_mcp/tools/session_tools.py`(_check_ascii_paths 文案加范围段)
- `src/vivado_mcp/tools/tcl_tools.py`(run_tcl docstring 加 B1-B4 精简提示)
- `.trellis/spec/backend/vivado-quirks.md`(§5.4 / §6 顶 W 指针 / §7 顶 W 指针 /
  §8.8 / §8.9 / §8.10 / §10 / §11)
- `PITFALLS.md`(新文件,C1/C2 用户操作约束)
- `tests/test_session.py`(扩 TestQuirkHintsA1A2 + TestAsciiPathScopeAnnotation 共 7 项)

### Acceptance

- 466 测试全过(本版新增 7 项)
- ruff 0 警告
- W 模式契约:**不改写** 原始 Vivado 输出,只追加(回归测试覆盖)

---

## [0.3.19] — 2026-05-25

### 修复(session 注册表与 attach 语义实战 bug)

- **Bug:`list_sessions` 漏报手动启动的 Vivado GUI + `start_session(mode="gui")`
  错误地把命令路由到原 GUI ⭐⭐** —— 用户手动开了 Vivado GUI(`vivado-mcp install`
  已注入 init.tcl,开机自动跑 TCP server),不 stop,从 MCP 调:
  1. `list_sessions` 报"无活跃会话"(只看 `_sessions` dict)
  2. `start_session(mode="gui")` 返回 "attach=False,端口 9999",看似 spawn 成功
  3. 后续 `run_tcl` 命令**实际生效在用户原 GUI**,新 spawn 的 vivado.exe 监听
     在 fallback 端口 10000 上,变成 ~800MB 内存的孤儿进程

  **根因(Python 端 + Tcl 端都是"先成功的赢"+ 无关联机制)**:
  - `vivado_mcp_server.tcl::start` 端口池 fallback(原 GUI 占 9999,新进程 bind
    到 10000)
  - `gui_session.py::start` 也从 9999 起试连,**第一个握手通过的就赢** → 永远
    连到原 GUI
  - `mode` property 直接返回 `"attach" if self._attach_only else "gui"`,字段语义
    是"用户请求的模式",不反映"实际连到外部还是 spawn 的进程"
  - `SessionManager.list_sessions` 只列 `self._sessions.values()`,完全看不见
    用户手动启动的 GUI

  **修复(`vivado/gui_session.py` + `vivado/session_manager.py`)**:
  1. **probe-then-attach**:`start(mode="gui")` 先 probe `port_preference`,握手
     通过 → 直接 attach 不 spawn,标 `_attached_external=True`。从根上消除
     "spawn 出孤儿" 副作用
  2. **`mode` property 改为反映实际行为**:`attach_only OR attached_external`
     都报 `"attach"`,banner 明示 "attach 到现有 GUI(端口 N)... stop_session
     不会关闭这个 GUI"
  3. **`stop()` 跳过外部 attach 进程**:`not self._attach_only and not
     self._attached_external` 时才走优雅 exit + taskkill
  4. **`list_sessions(probe_external=True)` 主动 probe `9999..10003`**:命中的
     端口列为 `owner="external"` + `mode="external"` + `session_id="<external@N>"`,
     note 注明"未由 MCP 启动 / stop_session 无权关闭"
  5. **`status_dict` 暴露 `port` + `attached_external`**:让 list_sessions /
     调试时一眼看出命令落到哪
  6. 新增 `probe_vmcp_server(host, port, timeout)` 同步 helper(用于
     `list_sessions`,绕开 event loop);async 路径仍走 `_handshake()`

  **验证**:`tests/test_probe_then_attach.py` 12 项隔离测试(全部用 OS 分配的
  ephemeral port,绝不撞 9999),覆盖 probe 正常 / 端口空 / 协议错 / 超时 /
  oversize length / GuiSession attach 路径 / stop 不杀外部进程 / spawn fallback /
  list_sessions external entry / probe_external=False / 已管理端口去重。

### Updated Files

- `src/vivado_mcp/vivado/gui_session.py`(probe_vmcp_server + _try_attach_existing +
  _attached_external + mode 语义修复 + stop 守卫)
- `src/vivado_mcp/vivado/session_manager.py`(list_sessions probe_external 参数
  + _EXTERNAL_PROBE_PORTS 配置)
- `src/vivado_mcp/vivado/base_session.py`(status_dict 暴露 port + attached_external)
- `tests/test_probe_then_attach.py`(新文件,12 项隔离回归测试)
- `tests/test_session.py`(`test_list_empty` 改用 `probe_external=False`)
- `.trellis/spec/backend/tcl-protocol-guidelines.md`(增 §7 端口池 + attach 语义)

---

## [0.3.18] — 2026-05-23

### 修复(0.3.17 实战暴露的 sim 工具链可用性问题)

- **Bug-1:中文 Windows stdio mode 输出乱码 ⭐** —— `run_tcl` / `report_*`
  返回的路径含中文时全是 `���` 或 `锟斤拷锟斤拷锟斤拷`。根因:Vivado 子进程 stdout 在
  中文 Win 默认 CP936(GBK)编码,但 `session.py` 4 处 decode 强制
  `raw.decode("utf-8", errors="replace")` 把 GBK 字节全 replace 成 U+FFFD。
  修:新增 `vivado/tcl_utils.py::decode_vivado_output(raw)` —— UTF-8 严格 decode +
  含 U+FFFD 时 fallback `mbcs`(Windows 系统 code page);`session.py` 4 处全部
  改走新 helper。**关键认知**:fallback 不是兜底,是和 Vivado stdout 实际编码
  对齐的完整解;hex 双向 transport 在没具体未解 case 前属预防性重构,违反
  less-is-more,本版本不做。
- **Bug-2:GUI session 中文路径范围扩展(quirks 文档化) ⭐** —— 0.3.13 quirks
  §1 只覆盖"工程根目录中文 → 综合 elaborate 崩 TclStackFree"。0.3.17 实战
  补充:**GUI session 内 `cd D:/项目/...` / `open_project D:/项目/xxx.xpr`
  同样触发 TclStackFree**,session 直接挂掉,范围不限于综合阶段。Vivado 2019.1
  C++ 层 bug 无法从 MCP 修,但 `_check_ascii_paths` 警告文本扩了 GUI 范围
  + quirks §1 扩"影响范围"段。

### 知识库沉淀(用户 0.3.17 会话踩过的 9 项 sim 坑)

`.trellis/spec/backend/vivado-quirks.md` 新增/扩段:

- **§5 重命名为"Tcl 命令替换 + filter 表达式陷阱"**,新增子段:
  - §5.2 `puts "[X]"` 命令替换(Note-6) → 改 `puts {[X]}`
  - §5.3 `=~ filter` 中 `[N]` 单字符是字面非 glob 字符类(Note-5) → 不要转义
- **新增 §8 XSim 仿真 Tcl 写法陷阱**,7 个 sub-section:
  - §8.1 `add_wave` / `get_objects` 拒 escaped id → 必须 `current_scope` + short name
  - §8.2 `if-generate` 命名块不是 scope → 内部 reg 无法 add_wave(0.3.17 实战
    中 `decim_cnt` / `strobe_pipe` / `align_reg` / `valid_d` 4 个 reg 全因此弃)
  - §8.3 `add_wave_group` ⭐⭐⭐ 必须 `-into $g`(最高频踩坑)
  - §8.4 `remove_wave` 只认 `[get_waves *]`,`-all` / `*` / `-of_objects` 都不工作
  - §8.5 `xsim -tclbatch` 在 EOF 不自动 quit,**必须显式 `quit`**
  - §8.6 `get_scopes` 不支持多 path 参数
  - §8.7 `size > 1` filter 对 escaped id 总线对象无效
- **新增 §9 stdio mode 中文输出乱码(0.3.18 修复)** 说明 + 为什么不上 hex transport

### 自动注入(让 AI 调 `run_tcl` 时主动看见 sim 坑)

`tools/tcl_tools.py::run_tcl` docstring 末尾增 "XSim 仿真常见坑摘要" 段,精选
4 个最高频 (§8.3 add_wave_group / §8.1 escaped id / §8.4 remove_wave / §8.5
xsim quit) + 1 个高频混淆点(§5.1 `[N]` 命令替换)。MCP 客户端在工具签名注入
时会读 docstring,AI 每次拿到 `run_tcl` 描述都能看到。

### Less-is-more 拒绝声明

`spec/backend/quality-guidelines.md §1.4 拒绝案例表` 新增一行:wave 类 helper
(`find_scope` / `add_signals_to_group` / `clear_wave_config` / `source_tcl_file`
4 个提议)**全部拒**。等价用法一行 `run_tcl` 即可,已落进 docstring + quirks。

### 测试

- 测试总数:437 → 446(+9 `test_session_encoding.py` decode fallback 覆盖
  UTF-8 / GBK / mbcs / 非法字节 / robustness;+1 `test_session.py` 锁住 GUI
  范围扩展的警告文本断言)
- ruff `All checks passed!`

## [0.3.17] — 2026-05-22

### 修复(0.3.16 实测发现的 3 个 sim 诊断漏洞)

- **Bug D:`LAUNCH_SCRIPTS_AND_GLOB` glob 漏 `/xsim` 三层路径 ⭐** ——
  Vivado 2019.1 实际 layout 是 `<sim_fs>/<phase>/xsim/<step>.{bat,sh}`(三层),
  跟 `TAIL_SIM_LOGS` 的 `*/xsim/*.log` 一致。但 0.3.16 fallback 模板写的是
  两层 `$__sim_dir/*/compile.bat` —— glob **永远空**,触发 `-scripts_only` 但
  拿不到 .bat,fallback 输出"未跑任何 .bat / .sh"完全失效。修:glob 模式补
  `/xsim/` 中间层。

- **Bug E:`RUN_BAT_STEP` 没 cd 到 `xsim_dir`,.bat 内相对路径全错位** ——
  Vivado 生成的 compile.bat 内部用 `-prj tb_xxx_vlog.prj` 等**相对路径**引
  依赖文件(假设 cwd = xsim_dir,这是 Vivado launch_simulation 自己的约定)。
  0.3.16 fallback `exec cmd /c <bat>` 没切 cwd → 抓到 "Unable to open project
  file"假错(实际是 cwd 错位诱发),把真错盖了。修:`cd [file dirname $__bat]`
  后再 exec,跑完 `cd $__orig_pwd` 复原。实测:compile + elaborate 全 rc=0,
  xvlog 完整分析所有 RTL,xelab 出 snapshot。

- **Bug C(0.3.16 实现 bug 补完):24H2 默认无注册表键时漏报** ——
  0.3.16 `_check_win_curdir_policy` 把"注册表无值"硬编码为"不警告",但 Win 11
  24H2 起微软改默认值 = 1(无键即等价于开启)。导致 24H2 用户**没改注册表**
  时 banner 不警告,正中我们的目标用户群体。修:加 `_is_win11_24h2_or_newer()`
  读 `sys.getwindowsversion().build >= 26100`,无键 + 24H2+ → 警告;HKCU 显式
  = 0 → 不警告(opt-out)。

### 关键认知校准(可让后人少走弯路)

- 0.3.16 推测过"是否 spawn vivado 时注入 env `NoDefaultCurrentDirectoryInExePath=0`
  绕开策略"。实测**不行**:Win 24H2 起 cmd.exe **只读注册表,忽略同名 env var**。
  Tcl `::env(NDCD)=0` 子进程能读到,但 cmd 自身仍按注册表行为(`compile.bat`
  无路径前缀照样报"不是命令")。**唯一根治路径 = 改注册表 + 注销重登**。
  fallback 用绝对路径 `cmd /c <full-path>/compile.bat` 是合法绕道。

### 测试

- 测试总数:436 → 437(+1 `_is_win11_24h2_or_newer` 分支,改原"无值=不警告"
  → 拆成老 Win / 24H2+ / 显式 = 0 三个 case)
- ruff `All checks passed!`

## [0.3.16] — 2026-05-22

### 修复(0.3.15 实战定位的 3 个核心问题)

- **Bug A:`get_property DIRECTORY` 在 sim fileset 上返回空 ⭐ 最严重** ——
  0.3.14 和 0.3.15 的 `TAIL_SIM_LOGS` / `LAUNCH_SCRIPTS_AND_GLOB` 都依赖这个属性
  取仿真目录,但 Vivado 2019.1 simulation fileset 的 DIRECTORY 属性**是空的**。
  导致两版 sim 诊断**全部走错分支**(直接报 "找不到 fileset"),用户实战 6 小时
  才定位。0.3.16 改用 `<proj_dir>/<proj_name>.sim/<sim_fs>` 命名约定推导。

- **Bug B:0.3.15 fallback 方向走错,Python subprocess → Tcl exec 返工** ——
  0.3.15 用 Python subprocess(MCP 进程 spawn .bat),实战发现 **MCP 进程 PATH
  不带 vivado/bin** → 跑 compile.bat 时内部 `call xvlog` 报 "xvlog not_recognized"。
  这是假阳性,真错是 Vivado wrapper 失败。0.3.16 改用 **Vivado session 内
  `exec cmd /c <完整路径>`**:Vivado session PATH 自带 vivado/bin + 完整路径绕开
  cwd-in-PATH 安全策略,两个根因都被绕开。新增 `RUN_BAT_STEP` Tcl 模板 +
  `parse_bat_run_output` 解析(处理 `errorcode=CHILDSTATUS pid rc` /
  `errorcode=NONE`(stderr+rc=0)等 Tcl exec 边界)。

- **Bug C:Win 11 24H2+ `NoDefaultCurrentDirectoryInExePath` 真根因检测** ——
  这是 launch_simulation 失败的**真正根因**:Win 11 24H2 默认开 = 1,Vivado 2019.1
  内部 spawn `compile.bat`(无路径)被该策略 block,12 个 USF-XSim ERROR 全是
  连锁反应。MCP 0.3.16 起 `start_session` 自动读 HKCU + HKLM 注册表,检测到 = 1
  就在 banner 警告 + 给用户根治命令:
  ```cmd
  reg add "HKCU\Environment" /v NoDefaultCurrentDirectoryInExePath /d 0 /f
  ```
  注销/重登生效。**MCP 不自动改用户注册表**(less-is-more + 用户系统主权)。

### Spec 文档

- `vivado-quirks.md` case 2 增补:
  - Win 11 24H2 真根因(顶在最显眼位置)
  - 注册表根治命令
  - 0.3.16 fallback 用 Tcl exec 而非 Python subprocess 的设计理由

### 测试

- 测试总数:428 → 436(+4 个 `parse_bat_run_output` + 3 个
  `TestWinCurdirPolicyCheck` + 改 3 个 `TestSimBatFallback` 适配新协议)
- ruff `All checks passed!`

## [0.3.15] — 2026-05-22

### 修复

- **`launch_simulation` 失败但 `xsim/*.log` 全空时的盲区** —— 0.3.14 已会
  glob 这些日志,但 0.3.13 实战又发现一个 case:Vivado wrapper 在生成
  `compile.bat / elaborate.bat / simulate.bat` 之后、spawn 它们之前就崩,
  xsim 工作目录里有 `.bat` 但**一个 `.log` 都没有**,0.3.14 sim 诊断 glob
  拍空,只能输出"未找到任何 xsim 日志文件"。同时 `get_msg_config -count`
  显示 12 个 ERROR 但 `-rules`/`-id` 拿不到具体内容(Vivado 2019.1 quirk)。

  0.3.15 起 sim 诊断在 `xsim/*.log` 缺失时自动走 **scripts-only fallback**,
  复刻用户已验证的绕过工作流:
  1. Vivado 内 `launch_simulation -scripts_only` 触发脚本生成
  2. MCP 进程自己 `cmd /c compile.bat` / `bash compile.sh` 等顺序跑,
     遇错即停,捕获每步 returncode + stdout/stderr 尾
  3. `simulate` 步骤跳过(会拉 xsim/GUI 阻塞),只回带脚本路径
  4. compile/elaborate 全过 → 关键结论:"Vivado wrapper 失败而非 xvlog/xelab
     本身失败,用户可用 -scripts_only + 外部 shell 工作流绕过"
  5. 任一步失败 → 把 stderr 摘要呈现,把 Vivado 吞掉的真错(找不到模块、
     语法错误等)暴露给 AI

  PRD locked: `.trellis/tasks/05-22-05-22-launch-sim-bat-fallback/prd.md`

### Spec 文档

- `vivado-quirks.md` case 2 增补 scripts-only fallback 描述 + 用户手动绕过
  工作流(`launch_simulation -scripts_only` + 外部 shell 跑 `.bat`)

### 测试

- 新增 8 个测试:`parse_launch_scripts_output` 4 个、`format_bat_steps_section`
  5 个、`TestSimBatFallback`(end-to-end mock subprocess)3 个。测试总数
  420 → 436(实际 428,小修了重复的 0.3.14 `test_no_logs_found`)。

## [0.3.14] — 2026-05-22

### 修复(0.3.13 实战发现的 5 个诊断盲区集中补)

- **`get_critical_warnings` 漏报非标 ERROR** —— Vivado 内部异常(中文路径触发的
  `TclStackFree`、`abort()`、`Segmentation fault`、xvlog 子进程 `'xxx' 不是内部或
  外部命令` 等)**不进 Vivado messageDb**,只在 runme.log 尾部 stderr 一行。0.3.13
  及之前 `get_critical_warnings` 只 grep `CRITICAL WARNING:` / `ERROR:` 前缀,这类
  非标错误全部漏报,AI 收到的反馈是 "未发现 ERROR 或 CRITICAL WARNING" —— 完全相反
  于实际情况。0.3.14 起:`errors=0` 且 `cw=0` 但 run STATUS 含 ERROR 时,自动 tail
  runme.log 最后 50 行,扫描非标关键词,命中就拼成"非标错误"段附在主报告下面,
  并按命中关键词给定向修复 hint(中文路径 → ASCII 迁移、xvlog 未找到 → 查 PATH 等)。

- **`launch_simulation` 失败时真错被吞** —— Vivado spawn `compile.bat` 调 xvlog/xelab/
  xsim,真错在 `<proj>.sim/sim_1/behav/xsim/*.log`(**不在** runme.log),0.3.13 之前
  MCP 完全没读这些路径,AI 只能看到 `failed due to earlier errors` 的二手错误。
  0.3.14 起:`get_critical_warnings(run_name='sim_1')` 自动 glob
  `<sim_fs>/*/xsim/*.log`,每个文件 tail 末尾 N 行 + 扫非标关键词,把真错暴露出来。

- **中文路径无预警** —— Vivado 2019.1 在 Windows 中文路径下已知会触发 TclStackFree
  内部 bug(0.3.13 实战遇到,工程目录搬到纯 ASCII 才好)。0.3.14 起 `start_session`
  自动检测 `vivado_path` / `cwd` 是否含非 ASCII 字符,触发醒目警告(只 warn 不 block,
  因为不是所有 2019.x 都必崩,且源文件中文路径仍可用)。

- **`run_tcl` / `safe_tcl` 失败缺诊断指引** —— AI 拿到 rc=1 不知道下一步该调什么。
  0.3.14 起 `_safe_execute` 在 Tcl 命令命中 run/sim 失败模式(`launch_simulation` /
  `launch_runs` / `synth_design` 等)且 rc!=0 时,自动追加一条 hint 指向
  `get_critical_warnings`。

- **launch_simulation 状态污染** —— `launch_simulation` 失败后 close_design + reset_run
  常常救不回,Vivado simulator runtime 内部状态残留。0.3.14 起仿真诊断输出末尾追加
  "考虑 close_sim / stop_session → start_session 重启" 提示。

### 新增 spec 文档

- **`.trellis/spec/backend/vivado-quirks.md`** —— 集中沉淀 7 条 Vivado 2019.1 / XSim
  实战 quirks:中文路径 TclStackFree、launch_simulation 真错位置、`set_property generic`
  类型反转、XSim add_wave 不认 `-label`/`-divider`、Tcl 命令替换吃 generate 层级路径
  `[0]` 等。把"踩了才知道"的坑变成可读的 case 库,新人 / AI 调试时能直接命中。

### 测试

- **391 → 415**(+24):
  - `tests/analysis/test_warning_parser.py`:`scan_nonstandard_errors` / `format_nonstandard_section` /
    `parse_tail_runme_output` / `parse_sim_logs_output` 4 个新函数共 17 条单测 + 2 个
    fixture log 文件(中文路径 TclStackFree、xvlog not in PATH)
  - `tests/test_diagnostic_tools.py`:`get_critical_warnings` 非标 fallback + sim 路径
    分支共 7 条集成测试
  - `tests/test_session.py`:`_check_ascii_paths` + `_safe_execute` hint 共 7 条单测

## [0.3.13] — 2026-05-02

### 修复

- **`__version__` 自 0.2.0 起一直停在 "0.2.0",`vivado-mcp version` CLI 长期打印错版本** —— `src/vivado_mcp/__init__.py` 硬编码 `__version__ = "0.2.0"` 从未跟随 pyproject.toml 更新。直接后果:用户照 README 「通过 Code Agent 提交 Bug」段跑 `vivado-mcp version` 上报版本号 → 全部报 "0.2.0",issue triage 看到老版本号会找错方向。
  - **修复**:`__init__.py` 改用 `importlib.metadata.version("vivado-mcp")` 单一来源,wheel 元数据改了 `__version__` 自动跟。包没装(直接跑源码)时兜底为 `"unknown"`。
  - **回归锁定**:新增 `tests/test_version.py`,断言 `__version__` 与 `pyproject.toml` 严格一致 + 格式必须是 `\d+\.\d+\.\d+`。再忘记同步会立刻 CI 红灯。

### 发布链路

- **publish.yml 加 `verify` job,在 PyPI 真出现新版本前不许 workflow 绿** —— 0.3.9/10/11 三个 tag 因 `test` job 跨平台问题静默失败到 0.3.12 才发现(`needs: [lint, test]` 链断了 publish 跳过,但顶层 workflow 状态被 GitHub Actions 报成 success)。新 verify job 在 publish 后回打 `https://pypi.org/pypi/vivado-mcp/json`,轮询 5 分钟拿不到新版本就红灯,彻底闭环。

### 测试

- **373 → 375**(+2):新增 `test_version.py` 两条断言。

## [0.3.12] — 2026-04-25

### 修复(CI 跨平台)

- **`test_readonly_project_dir_falls_back` 在 Linux runner 上挂掉,导致 0.3.9/0.3.10/0.3.11 三个 tag 的 publish.yml 全部失败,PyPI 自 0.3.8 起停滞** —— 子代理在 0.3.9 写测试时用 `Z:/nonexistent/...` 假盘符模拟"项目目录不可写",本地 Windows 因为没 Z 盘所以 fallback 触发、断言通过;但 GitHub runner 是 Linux,`Z:` 不是盘符只是合法目录名,Linux 把它当相对路径直接 mkdir 成功,fallback 没触发 → AssertionError → test job 红 → build/publish 跳过(`needs: [lint, test]`) → PyPI 没收到包。
  - **修复**:`monkeypatch Path.mkdir`,只对项目目录下 `.vmcp` 抛 OSError,fallback 目录走原行为。跨平台一致,不再依赖盘符假设。
  - **副作用**:这一改也补上 0.3.9/0.3.10/0.3.11 三个 tag 的 PyPI 发布 —— 0.3.12 一次性把 README 重组、违例路径建议、CW 差分、B16 修复都带上 PyPI。

### 经验教训

- 子代理写跨平台测试要主动想"在 Linux 上这条断言会怎样"。`Z:/` 看似"明显非法"其实只对 Windows 成立。
- WebFetch 看 GitHub Actions 页面拿不到 job 级别状态,顶层"success/failure"图标会误导(本案它把 failed 报成 success);要诊断 publish 失败必须人工进 run 详情页或用 gh CLI。

## [0.3.11] — 2026-04-21

### 文档(纯 docs 发布)

- **README 重组使用示例段** —— 删掉散的 5 个小段(基本流程 / 诊断 / 验证引脚 / XCI / 任意 Tcl),换成一条贯穿的实机调试闭环故事:`get_critical_warnings` 看 ERROR 详情 → `xdc_auto_fix` 修 XDC → `compare_with_last` 差分验证修复生效 → 时序违例时 `get_timing_report` 自动给 HIGH_FANOUT + MAX_FANOUT 建议 → 烧板。所有输出片段都来自 Vivado 2019.1 实机(basys3_uart + xdma_bd_test)。
- **头部「0.3 系列新增」置顶 0.3.9 两条**:时序违例自动定位(5 种模式 + Tcl 修复命令)、CW 修复效果差分可视化。0.3.6 之后的两次迭代在 README 头部终于可见。
- **工具表补全**:`get_timing_report` / `get_critical_warnings` 两行描述补上 0.3.9 关键字。
- 同步 PyPI README,让包详情页跟上 GitHub。

### 无代码改动

- 373 tests 不变,无 API 变化,安全升级。

## [0.3.10] — 2026-04-20

### 修复(field test 发现的老 bug)

- **B16 [P1] `get_critical_warnings` 在 tcl 模式下 ERROR 详情全部被吞** —— 实机用 Vivado 2019.1 + basys3_uart 项目测试 0.3.9 时发现:`place_design ERROR` 状态的项目调用工具只返回 "!! 发现 3 条 ERROR !!" 表头,无任何详情;`compare_with_last` 也没追加差分段。
  - **根因**:`EXTRACT_ERRORS` Tcl 脚本输出 `VMCP_ERR:行号|文本` 前缀,与 `SubprocessSession` 内部 sentinel 协议的 `VMCP_ERR: $__out`(见 `tcl_utils.py wrap_command`)**命名冲突**。session 层对所有 `VMCP_ERR:` 开头的行做前缀剥离,把我们应用层输出的 ERROR 详情吞成了 `行号|文本`(前 10 字符被砍掉),`parse_errors` regex 匹配失败 → 空列表 → 报告无内容。
  - **为什么长期没发现**:单元测试用 mock 直接注入 `VMCP_ERR:` 字符串,完全绕过 session 层,测试永远 pass。GUI 模式走 JSON 协议不走前缀剥离所以不受影响。这个 bug 从 0.3.0 引入 `EXTRACT_ERRORS` 至今一直潜伏。
  - **修复**:`EXTRACT_ERRORS` 输出改为 `VMCP_RUNLOG_ERR:行号|文本` 明确区分命名空间。同步更新 `parse_errors` regex + 4 处测试 mock 字符串。

### 经验教训

- 单元测试 mock 拍在解析器输入上,绕过了 session 传输层 —— 这类"协议穿透"问题靠 mock 测不出来,必须实机跑。考虑以后加一个 "session 原样透传"的集成测试(走 subprocess session 但跑 `puts "VMCP_RUNLOG_ERR:test"` 然后验证 Python 拿到的是原文)。
- 前缀命名要能看出是"谁的地盘"—— `VMCP_ERR:` 两边都在用,`VMCP_RUNLOG_ERR:` / `VMCP_CW:` / `VMCP_DIAG:` 这种语义化前缀不容易撞。

### 测试

- 373 → 373,全部依然绿。mock 字符串全量更新到新前缀。

## [0.3.9] — 2026-04-20

### 增强(现有工具扩能,不新建 MCP tool)

- **`get_timing_report` 违例路径详情 + 修复建议** —— 时序违例时自动跑二次 `report_timing -max_paths 10`(setup) + `-max_paths 5`(hold),解析 Top N 违例路径(起点/终点/slack/logic+route+skew 延迟分解/levels),嗅探 5 种模式自动给中文修复建议:
  - `CDC` —— 起止时钟不同 → 建议加 2 级同步器或 `set_false_path`
  - `IO_UNREGISTERED` —— 起止为顶层端口 → 建议加 IOB 寄存器 + `set_property IOB TRUE`
  - `HIGH_FANOUT` —— route_delay > 3× logic_delay → `report_high_fanout_nets` + `MAX_FANOUT` 约束
  - `LONG_COMBO` —— levels > 15 或 logic > 2× route → 切流水线寄存器
  - `UNKNOWN` —— 兜底引导手动 `report_timing -from -to`
  - 时序 PASS 时跳过二次查询省 10-30s;异常降级不阻断主报告。
- **`get_critical_warnings` 快照差分(compare_with_last)** —— 每次调用静默写快照到 `<project>/.vmcp/last_cw_{run}.json`(无项目 fallback 到 `~/.claude/vivado-mcp/`)。启用 `compare_with_last=True` 时读上次快照做 diff,按 warning_id + port + pin + source_file + normalized_message_hash 的指纹识别:
  - `[-]已消除` —— 修对了,结论用"修复生效"鼓励反馈
  - `[+]新出现` —— 改坏了,结论用"回滚检查"警告
  - `[=]仍存在` —— 没改到点子上
  - 指纹剥离行号,XDC 改动导致行号漂移不会被误判为新 CW。向后兼容:不加参数时行为不变,只是偷偷写快照。

### 测试

- **328 → 373**(+45):新增 `TestViolatingPath` / `TestAnalyzePath` / `TestFormatViolatingPaths` / `TestGetTimingReportWithPaths` / `TestWarningSnapshot` / `TestDiffWarnings` / `TestCompareWithLast` 等 7 个测试类。`test_diagnostic_tools.TestGetCriticalWarnings` 加 `autouse` 的 `_isolate_home` fixture 防止快照写污染真实 home。
- 新 fixture `tests/fixtures/sample_violating_paths.txt` 覆盖 5 种违例模式。

### 设计哲学同步

本轮遵守 `tcl_tools.py` 的原则 —— "工具的存在应该是因为它提供 Tcl 做不了或做不好的本地价值"。两个功能都选择**扩已有工具**而非新建 MCP tool:建议段集成到时序报告末尾,差分是 CW 工具的一个开关。避免工具集臃肿。

## [0.3.8] — 2026-04-20

### 修复(Bug 修复包,8 项漏洞)

- **B15 [P1] `iverilog-check` hook 重蹈 B14 覆辙** —— hook 脚本硬编码 `shutil.which('iverilog')` 判断工具存在,Windows+scoop 的 PATH snapshot 问题下永远返回 None,装了 iverilog 也永不触发。改为调 `compile_check(..., tool='auto').tool_available`,复用 0.3.5 的 scoop fallback。
- **[P1] 7 处 `except Exception: pass` 静默吞错(违反 CLAUDE.md 1.4)** —— 最严重:`get_pre_commit_summary` 项目没打开时 4 次 pass 后 verdict 仍 `[READY]`,误导用户贴假摘要进 commit。现在:全部 `logger.warning` 记录真实原因;`pre_commit` 增加 `[DEGRADED]` verdict + 采样失败列表显示;`check_bitstream_readiness` 时序查询失败时把具体异常展示给用户;`generate_bitstream` 前置安全检查失败时 logger 记录并在后续流程保留降级标记。
- **[P1] `generate_bitstream` 未同步 D5 Python 轮询架构** —— 仍用 Tcl `wait_on_run` 阻塞 Vivado event loop,GUI 模式下冻住界面且无进度反馈。重构为 `launch_runs` + Python 2s 轮询 STATUS/PROGRESS + `ctx.report_progress`,与 synthesis/implementation 对齐。
- **[P2] `open_run` catch 不看 `__open_err`** —— 旧写法 `catch { open_run } __open_err` 后只看 Tcl 外层 is_error(永远 false),错误被吞致后续 `report_*` 在旧 design 上跑。改为 `if {[catch { open_run } __open_err]} { puts VMCP_OPEN_ERR:$__open_err }`,Python 侧 grep 并在 "already open" 之外的错误上告警。
- **[P2] `program_device` 不校验 bitstream 路径** —— 用户传错路径要等到 `program_hw_devices` 才报 file not found,此时 hw_server/target 已连上留下脏状态。入口加 `os.path.isfile` + `.bit` 扩展名预检。
- **[P3] `list_sessions` 偷偷删死会话** —— 违反"查询无副作用"原则,AI 链式调 `list → stop` 会拿到误导的"会话不存在"。拆出 `prune_dead()` 显式清理,`list_sessions` 纯只读。
- **[P3] 临时 Tcl 脚本无 atexit 兜底** —— GUI 模式下 MCP server 被强杀时 `/tmp/tmp*.tcl` 堆积。新增全局 `_TMP_SCRIPTS` 集合 + `atexit.register` 清理钩子,正常 stop() 路径从集合移除避免重复 unlink。
- **[P3] DRY:XDC 文件列表 Tcl 串重复 3 处** —— `diagnostic_tools.py` 里 `verify_io_placement_tool` / `xdc_lint` / `xdc_auto_fix` 都硬编码同一段 `foreach __f [get_files ... FILE_TYPE == XDC] ...`。抽 `LIST_PROJECT_XDC_FILES` 常量到 `tcl_scripts.py` + `_fetch_project_xdc_paths(session)` 共享函数。

### 测试

- **328 pass → 328 pass**:同步 `test_allows_with_force` 的 mock side_effect 到新的 launch+poll+bit_dir 三步调用序列。

### 变更统计

8 文件 / +284 / -103 行。无 API 破坏。

## [0.3.7] — 2026-04-18

### 文档

- README 同步到 0.3.6 代码实况:25 工具 + 5 Hook 完整列表、"新手引导 & 工程摸底"新分类、`iverilog-check` hook、`get_critical_warnings` 19 种已知 ID 等。纯文档发布,让 PyPI 页面的 README 与 GitHub 一致。

## [0.3.6] — 2026-04-18

### 修复(B14 第二层)

- **B14-2 [P1] `verilog_compile_check` iverilog 启动时 DLL 加载失败 0xC0000135** —— 0.3.5 的 `_scoop_fallback` 解决了 `shutil.which` 找不到的问题,但在 MCP server 的 subprocess 里调 iverilog.exe 仍返回 returncode=3221225781(0xC0000135 STATUS_DLL_NOT_FOUND),因为 iverilog.exe 启动要加载同目录里的 mingw/cygwin DLL,而父进程 PATH 里没有 scoop 的 apps bin 目录。修复:`compile_check` 里组装 `subprocess.run(env=...)` 时,把 exe 所在目录 + `~/scoop/apps/<name>/current/bin` 双保险注入 PATH 开头。
- **UI bug**:returncode 非 0 但没解析到 issue 时被错误显示为 "WARN (0 warnings)" —— 改判定为"运行异常"并输出 raw stderr + 0xC0000135 专项提示。

### 测试

- **327 → 328**(+1):新增 `test_subprocess_env_gets_scoop_bin_on_path`,验证 env 正确注入 scoop bin + 不覆盖原 PATH。

## [0.3.5] — 2026-04-18

### 修复

- **B14 [P1] `verilog_compile_check` 在 Windows+scoop 环境下 shutil.which 找不到 iverilog** —— 实机发现的典型坑:scoop 装完 iverilog 后 User PATH(注册表)已更新,但 Claude Code 父进程启动时 snapshot 的 PATH 仍是旧的,MCP server 子进程继承的 PATH 里没有 `%USERPROFILE%\scoop\shims`。用户要完全关闭 CC 应用重开才生效,体验很差。新增 `_scoop_fallback(name)` 辅助函数:`shutil.which` 失败时扫 `~/scoop/shims/{name}.exe` 默认路径,subprocess 拿到绝对路径能直接调。其他 Windows 包管理器(choco/winget)默认路径未来可以用同样模式扩展。

### 测试

- **326 → 327**(+1):新增 `test_scoop_fallback_when_path_missing`,mock USERPROFILE + 伪造 shim 文件,验证 which 返回 None 时 subprocess 拿到 shim 绝对路径。

## [0.3.4] — 2026-04-18

### 新增工具(批 3+4:生态联动,22 → 25)

- **`verilog_compile_check`** —— 用 iverilog 或 verilator 做语法 + 连接性检查,比 Vivado 综合快 50 倍(毫秒级 vs 30-60s)。自动探测工具链优先 iverilog,装了才跑,未装返回 SKIP + 安装指引。支持 Windows 路径。同时在 `.claude/settings.json` 追加可选 `iverilog-check` hook,保存 .v/.sv 时自动后台跑。
- **`get_ip_status`** —— 检查项目 IP 版本(`report_ip_status -return_string` 解析)。区分"需要升级" / "已锁定" / "已最新",附批量升级建议。老项目(Vivado 版本迁移后)的必备摸底工具。
- **`get_pre_commit_summary`** —— 生成可粘贴进 git commit body 的 markdown 摘要:项目元信息 / 时序 WNS+WHS / 关键资源占用 / CW+ERROR 计数 / READY/WARN/BLOCK 门禁标签。结束这种"改了 UART 模块"式的无信息量 commit。

### Hooks

- **`iverilog-check`** —— 新增 PostToolUse hook(.v/.sv 保存时),iverilog/verilator 装了才触发,有 error 时阻断并给 Claude 看结构化诊断。

### 测试

- **303 → 326**(+23):新增 verilog_compile_check(15,覆盖 parser+detect+timeout+Windows 路径)、ip_status_parser(8)。

## [0.3.3] — 2026-04-18

### 新增工具(批 2:XDC 自修,21 → 22)

- **`xdc_auto_fix`** —— 从 xdc_lint 的诊断升级为 quick-fix:自动往 XDC 文件里补 IOSTANDARD 语句(消除 NSTD-1/BIVC-1 隐患)和 create_clock -period 参数(仅已知板卡)。
  - **只修**:`MISSING_IOSTANDARD`(插入 IOSTANDARD 语句)、`CLOCK_NO_PERIOD`(板卡已知时补 period)
  - **坚决不碰**:`PIN_CONFLICT` / `DUPLICATE_PORT` / `PIN_CONFLICT_CROSS_FILE`(冲突必须人改)
  - **板卡 profile**:basys3 / nexys-a7 / arty-a7 / zybo / kc705 内置 IOSTANDARD + 时钟频率。未知板只修 IOSTANDARD,CLOCK 跳过。
  - **dry_run=True 默认**:只预览补丁,确认后再 dry_run=False 写回。修改行加 `# auto-fixed by xdc_auto_fix <date>` 注释,回溯容易。
  - **行号保护**:同一文件多条 insert 时按行号降序应用,避免行号偏移。

### 测试

- **303 → 317**,新增 14 个单元测试:xdc_auto_fixer(14)。覆盖 MISSING_IOSTANDARD / CLOCK_NO_PERIOD / 不可修问题跳过 / 未知板 / dry_run vs apply / 多文件 / 多 insert 不偏移。

## [0.3.2] — 2026-04-18

### 新增工具(批 1:长任务可视 + 新手引导,19 → 21)

- **`get_run_progress`** —— 查 run 的实时进度。综合/实现常跑 10-30 分钟,以前只能看到 `status=Running` 黑盒等待。现在返回:Vivado 原生 STATUS + PROGRESS 百分比、runme.log 里的 Phase 序列(最近 5 条 + 当前箭头)、日志尾部 30 行、log mtime 距现在多久(判断进程是否卡住)。log 超过 2 分钟没更新会自动提示"可能卡住"。
- **`get_next_suggestion`** —— 纯 Python 决策引擎,根据 QUERY_PROJECT_INFO 输出推断下一步。11 档决策:没项目 → 开/建项目 / 没源文件 → add_files / 没顶层 → set_property TOP / 没 XDC / 可综合 → xdc_lint + run_synthesis / 综合失败 → get_critical_warnings / 综合完成 → run_implementation / 实现失败 / 布线完成 → check_bitstream_readiness + generate_bitstream / bitstream 已生成 → program_device。每档附具体可执行的工具/Tcl 命令。

### 测试

- **289 → 315**,新增 26 个单元测试:run_progress_parser(11)、suggestion_engine(15)。

## [0.3.1] — 2026-04-18

### 修复

- **B13 [P0] `stop_session` 没真正杀 Vivado GUI 进程** —— 实机发现的严重 bug:原 `GuiSession.stop` 用 `asyncio.subprocess.Process.terminate()`,但 `vivado.bat` 在 Windows 上会起一条 `cmd.exe → vivado.exe` 的进程链;`terminate()` 只杀 cmd.exe 外壳,vivado.exe 成为孤儿进程,继续占 800MB+ 内存,Vivado 自己写的 `vivado_pid<PID>.str` 也不被清理(要等用户手动杀进程+删文件)。新策略:先发 Tcl `exit` 让 Vivado 优雅退出(自动清 pid),超时则 `taskkill /F /T /PID` 递归杀进程树(Windows)或 SIGKILL(Unix),最后兜底扫 `vivado_pid*.str` 强删。

## [0.3.0] — 2026-04-17

### 新增工具(4 个,15 → 19)

- **`check_bitstream_readiness`** —— 烧板前一键 READY/WARN/BLOCK 综合判定。一次性检查 impl 状态、CW 计数、时序收敛,避免烧板后才发现问题。
- **`get_utilization_report`** —— 结构化资源占用报告(LUT/FF/BRAM/DSP/IO)。> 90% 自动标 `[CRITICAL]`,70-90% 标 `[WARN]`,xc7a35t 这种小芯片做设计时最常需要看。
- **`get_project_info`** —— 一次拿齐项目摸底信息:项目名、part、顶层模块、源文件列表、XDC 约束、IP 实例、synth/impl 状态。AI 接手陌生项目的起点。
- **`xdc_lint`** —— 纯 Python 静态 XDC 检查,**不需要 Vivado 进程**。即时捕捉 PIN_CONFLICT、MISSING_IOSTANDARD(NSTD-1/BIVC-1 隐患)、DUPLICATE_PORT、CLOCK_NO_PERIOD、PIN_CONFLICT_CROSS_FILE 五类常见错误,省掉 30 秒以上的跑综合等待。

### 修复

- **B10 [P1] `get_critical_warnings` 严重级别盲区** —— 实现阶段出现 ERROR 时,工具只显示 `errors=3` 数字,不列出具体 ERROR 内容,用户拿到 `critical_warnings=0` 容易误判"没事"。现在 `errors>0` 自动触发 `EXTRACT_ERRORS` Tcl 脚本,报告顶部出现 `!! 发现 N 条 ERROR !!` 并展示分类 + 中文修复建议。`_KNOWN_CATEGORIES` 补充 `DRC BIVC-1`/`Vivado_Tcl 4-23`/`Common 17-39`/`Synth 8-27`/`Synth 8-439`/`Place 30-58`/`Route 35-162` 七类 ERROR/CW ID。
- **B11 [P1] `get_timing_report` 无状态感知** —— impl_1 place_design 失败时,current_design 回落到 synth_1,工具返回 `PASS WNS=+5.813 ns` 但其实是综合估算,用户误以为"时序 OK 可烧板"。新增 `QUERY_DESIGN_STAGE` Tcl 脚本查询 synth_1/impl_1 状态,报告头部明示 `数据来源: post-synth (综合后估算,非最终结果)` / `post-route`,impl 失败时额外插入 `[!] 注意: impl_1 失败...不要据此判断能否烧板` 醒目警告。
- **B12 [P2] `_RE_WARNING_ID` 正则匹配不到字母数字 ID** —— 老正则 `\w+[\s\-]\d+[\-\d]*` 只匹配纯数字 ID,`[DRC BIVC-1]`/`[DRC NSTD-1]`/`[DRC UCIO-1]` 等字母数字混合 ID 全部归类为 UNKNOWN。扩宽为 `\w+[\s\-][\w\-]+` 后可识别常见 DRC 系列。

### 测试

- **216 → 251**,新增 35 个单元测试:xdc_linter(9)、util_parser(9)、project_parser(5)、timing_parser Bug 2(10)、diagnostic_tools Bug 1(2)。

## [0.2.0] — 2026-04-17

### BREAKING CHANGES

- **删除 8 个 facade 工具**（`create_project` / `open_project` / `close_project` / `add_files` / `vivado_help` / `get_status` / `report`），这些都是一行 Tcl 就能做的包装。请使用 `run_tcl` 或新增的 `safe_tcl` 代替。迁移指南见 `docs/MIGRATION_0.1_to_0.2.md`。
- 工具总数 21 → 11。

### 新增

- **双模式会话**：`start_session(mode=...)` 现在支持三种模式：
  - `"gui"`（默认）—— MCP 自动 spawn `vivado -mode gui`，可视化 + TCP 9999 连接
  - `"tcl"` —— 原 subprocess 无头模式（CI 友好）
  - `"attach"` —— 连接到用户已开的 Vivado GUI（需先运行 `vivado-mcp install`）
- **`vivado-mcp install` CLI**：注入 `Vivado_init.tcl`，让 Vivado 启动自动起 TCP server（端口池 9999-10003）。
- **`vivado-mcp uninstall` CLI**：恢复 `Vivado_init.tcl`。
- **`safe_tcl` 工具**：带参数模板的 Tcl 执行器，自动对路径、标识符做 Tcl list 转义，支持 Windows 含空格/中文/$ 的路径。

### 修复

- **B1 [P0 CRITICAL]** 哨兵协议命令输出错位：`VMCP_ERR` 行打印在 sentinel 之后导致错误消息溢出到下一条命令的输出。修复后错误消息与对应命令严格对齐。
- **B2 [P0 CRITICAL]** `get_timing_report` / `get_io_report` 假阳性：报告命令失败时（如"No open design"）返回默认值 WNS=0 → 错误判定为 "PASS 时序满足"。现在失败时直接返回错误信息。
- **B3 [P0]** `verify_io_placement` 不支持 XDC `-dict` 语法：`set_property -dict { PACKAGE_PIN W5 IOSTANDARD LVCMOS33 }` 无法被识别。放弃 Tcl 正则，改走纯 Python 读 XDC 文件，支持两种语法。
- **B4 [P1]** 综合/实现完成后未自动 `open_run`：导致紧随其后的 report 工具全失败。
- **B5 [P1]** Vivado stderr 流完全未读：失败命令的详细错误信息丢失。现在 stderr 被持续 drain 并在错误时附加到 output。
- **B6 [P1]** `get_io_report` 在 Vivado 2019.1 上解析不到端口：老版 Vivado 的 `report_io` 是按 Pin 而非按 Port 的表格（`Pin Number | Signal Name | Bank Type | ...`），与 parser 期望的 "Port Name" 表头不匹配。扩展 parser 自动识别两种表头格式。

### GUI 模式实机验证中新发现并修复

- **B8 握手验证缺失（TCP 会话）**：MCP spawn GUI Vivado 后按端口池顺序尝试连接，若恰好先连上其他产品（如残留的 SynthPilot）占用的端口，会误认为是自己的 server。新增握手步骤：连上后发送 `puts VMCP_HANDSHAKE_ACK`，若响应不是 vivado-mcp 的 length-prefix + JSON 协议则关闭连接跳到下一个端口。
- **B9 TCP 模式 `puts` 输出丢失 + 重复**：
  - **丢失原因**：`puts X` 在 GUI/TCP 模式下写到 Vivado 主 stdout（Tcl Console），客户端拿不到——导致所有依赖 `puts VMCP_XXX` 多行输出的内部命令（`run_synthesis` 的 Python 轮询、`COUNT_WARNINGS`、`EXTRACT_CRITICAL_WARNINGS`、`CHECK_PRE_BITSTREAM`、`INSPECT_IP_PARAMS` 等）在 GUI 模式下失效。
  - **重复原因**：Tcl 的 `append` 返回新字符串值，拦截用的 `captured_puts` 把 append 结果当 return value 返回 → 命令返回值也是 buffer 内容 → 合并时出现两份。
  - **修复**：`vivado_mcp_server.tcl` 用 `rename` 拦截 `puts`，把 stdout 输出捕获到 `::vmcp::captured_buf`（**用绝对路径，避免 rename 后 namespace resolve 陷阱**），`return ""` 模仿原生 puts 语义。subprocess 模式走原来的 sentinel 协议不受影响。

### 架构改进

- 抽象 `BaseSession`，`SubprocessSession` 和 `GuiSession` 各自实现，工具层无感切换。
- 长任务（综合/实现）改为 Python 侧轮询 `get_property STATUS/PROGRESS`，不再依赖 Tcl `wait_on_run` 阻塞事件循环。GUI 模式下 Vivado 界面保持响应。
- TCP 协议使用 length-prefix framing（4 字节 big-endian + UTF-8 payload），比 stdio 时代的 sentinel 协议简洁可靠。
- `init.tcl` 注入守卫使用端口占用判断，避免 `launch_runs` 子进程抢占端口。

## [0.1.0] — 2026 年早期

首个公开版本。21 个工具，subprocess `-mode tcl` 通信。
