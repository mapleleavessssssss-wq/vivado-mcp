# 实机示例

**简体中文** · [English](EXAMPLES.en.md) · [← 返回 README](../README.md)

这里的片段来自两个真实工程，都在 Vivado 2019.1 上运行：一个是 Basys 3 串口工程，用来演示排查实现失败；另一个是 Kintex-7 的 PCIe XDMA 工程，用来演示分析时序违例。方括号里是 AI 调用的工具，下面缩进的是工具返回的内容，按现在的版本整理过，并省略了一部分。

## 1. 实现失败，先找原因

```
用户: 打开 basys3_uart 工程，看看实现为什么失败
AI:  [start_session(mode="gui")]
     [run_tcl("open_project .../basys3_uart.xpr")]
     [get_critical_warnings(run_name="impl_1")]

     !! 发现 3 条 ERROR !!
     诊断概览: errors=3, critical_warnings=0, warnings=0

     === ERROR 详情 ===
     --- [ERROR][DRC BIVC-1] IO_STANDARD_MISMATCH (1 条) ---
       首次出现: 第 165 行
       示例消息: ERROR: [DRC BIVC-1] Bank IO standard Vcc: Conflicting Vcc voltages in bank 14...
       建议: Bank 内 IOSTANDARD 不一致(同一 Bank 的端口用了不同电压,如 LVCMOS18 和 LVCMOS33)。
       常见原因: 某端口漏写 IOSTANDARD,Vivado 默认 LVCMOS18 与同 Bank 其他端口冲突。
       修复: 在 XDC 给所有端口显式指定 IOSTANDARD,同 Bank 保持电平一致。

     --- [ERROR][Vivado_Tcl 4-23] DRC_FAILED (1 条) ---
       建议: DRC(设计规则检查)失败,布局/布线阶段被阻止。
       修复: 查看同一日志里前面的 [DRC xxx-N] 条目定位根因,常见是 BIVC-1/NSTD-1/UCIO-1。

     --- [ERROR][Common 17-39] STAGE_ABORT (1 条) ---
       建议: 前置阶段失败导致后续阶段未能启动(例如 place_design 失败后 route_design 被中止)。
       修复: 查看日志里更早的 ERROR 条目定位真正原因。
```

真正的原因是第一条：Bank 14 里混用了不同的电平标准。后面两条错误都由它引起。

## 2. 补上约束，重新运行

```
用户: 按建议在 XDC 里给所有端口显式补 IOSTANDARD 再综合
AI:  [xdc_auto_fix(board="basys3", dry_run=False)]   # 一键补 IOSTANDARD
     [run_synthesis]
     [run_implementation]
```

## 3. 确认问题真的解决了

```
用户: 确认一下修好了
AI:  [get_critical_warnings(run_name="impl_1")]

     诊断概览: errors=0, critical_warnings=0, warnings=3
     未发现 ERROR 或 CRITICAL WARNING。
     run 状态: route_design Complete!
```

三条错误都没有了，布线也已完成。

如果上一次有严重警告（CRITICAL WARNING），可以加上 `compare_with_last=True`。工具会列出哪些已经消除、哪些是新出现的，不用自己对照两份日志。目前只比较严重警告，不比较错误。

## 4. 分析时序违例

换到 PCIe XDMA 工程：

```
用户: 时序没过,告诉我怎么改
AI:  [get_timing_report]

     === 时序分析摘要 === 状态: FAIL (已观察到时序违例)
       Setup  WNS = -9.247 ns  TNS = -495735.094 ns
              失败端点: 247261 / 247354
       Hold   WHS = +0.015 ns  THS = 0.000 ns

     --- 违例路径 Top 10 ---
       [1] SETUP slack -9.247 ns  [CLOCK_SKEW]
           起点: .../xdma_0/.../tready_thrtl_reg/C
           终点: .../pcie_7x_i/pcie_block_i/CFGPMTURNOFFOKN
           延迟分解: logic 0.309 ns  route 2.094 ns  skew -6.845 ns  levels=2
           建议: 时钟偏斜(-6.845 ns)是这条违例的主要来源,先处理时钟,再看走线和组合逻辑。
                 建议先用 `report_timing -from {...} -to {...} -delay_type max
                 -path_type full_clock_expanded` 对比两端的时钟路径,然后检查:
                 时钟关系(`report_clock_interaction`);
                 时钟缓冲(`report_clock_utilization`,看两端是否都走全局时钟网络,
                 有没有缺 BUFG、BUFG 级联或用逻辑产生的时钟);
                 约束(`create_clock` / `create_generated_clock` 的定义点和分频关系是否正确)。
                 布局前的偏斜只是估算,以布线后的报告为准。

       [2] SETUP slack -9.219 ns  ...
```

工具会把违例路径归为跨时钟域、IO 未打拍、时钟偏斜、高扇出、组合逻辑过长或未知，并给出对应的 Tcl 命令。

以第一条路径为例，它的布线延迟是逻辑延迟的近 7 倍，看起来像高扇出。但时钟偏斜（skew）达到 -6.845 ns，占了违例的大部分，所以工具把它归为时钟偏斜，建议先检查时钟，而不是限制扇出。（路径数据来自当时的实机运行，分类和建议是用这些数据按现在的规则重新生成的。）

分类是一个起点，不是最终结论。偏斜不到 0.5 ns、不到违例量的一半，或者（建立时间违例时）小于布线延迟或逻辑延迟，都不会归为时钟偏斜，这时仍然要看一眼延迟分解里的 skew。

## 5. 烧板前检查，然后下载

```
用户: 修好了，准备烧板
AI:  [check_bitstream_readiness]
     [generate_bitstream]
     [program_device(bitstream_path="D:/work/basys3_uart/basys3_uart.runs/impl_1/top.bit")]
```

`check_bitstream_readiness` 会核对布线是否完成、时序是否满足、还有没有严重警告。证据不完整或有阻塞问题时，应该先解决再继续。`generate_bitstream` 遇到严重警告默认会停下来。只有你要求下载，并且确认了目标器件，才应该执行最后一步。比特流要写完整路径，写相对路径可能找不到文件。

## 其他常用操作

```
# 对比两个 XCI 文件，找出配置差异
compare_xci(file_a="golden.xci", file_b="suspect.xci")
# → PF0_DEVICE_ID
#     A: 9024
#     B: 9038

# 检查 GT 引脚的实际位置是否与 XDC 一致
verify_io_placement_tool()
# → !!! CRITICAL 不匹配（GT 高速收发器端口）!!!
#     端口: pcie_7x_mgt_rtl_0_rxp[0]
#       XDC 约束引脚:   AA4
#       实际分配引脚:   M6

# 执行任意 Tcl
run_tcl("foreach p [get_ports] { puts \"$p: [get_property PACKAGE_PIN $p]\" }")
safe_tcl("set_property PACKAGE_PIN {0} [get_ports {1}]", args=["W5", "clk"])
```
