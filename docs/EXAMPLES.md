# 实机示例

**简体中文** · [English](EXAMPLES.en.md) · [← 返回 README](../README.md)

这里的片段来自两个真实工程，都在 Vivado 2019.1 上运行：一个是 Basys 3 串口工程，用来演示排查实现失败；另一个是 Kintex-7 的 PCIe XDMA 工程，用来演示分析时序违例。方括号里是 AI 调用的工具，下面缩进的是工具返回的内容。

## 1. 实现失败，先找原因

```
用户: 打开 basys3_uart 工程看看为什么 impl 挂了
AI:  [start_session(mode="gui")]
     [run_tcl("open_project .../basys3_uart.xpr")]
     [get_critical_warnings(run_name="impl_1")]

     !! 发现 3 条 ERROR !!
     诊断概览: errors=3, critical_warnings=0, warnings=0

     --- [ERROR][DRC BIVC-1] IO_STANDARD_MISMATCH (1 条) ---
       首次出现: 第 165 行
       示例消息: Bank IO standard Vcc: Conflicting Vcc voltages in bank 14...
       建议: Bank 内 IOSTANDARD 不一致(同一 Bank 的端口用了不同电压,如 LVCMOS18 和 LVCMOS33)。
       修复: 在 XDC 给所有端口显式指定 IOSTANDARD,同 Bank 保持电平一致。

     --- [ERROR][Vivado_Tcl 4-23] DRC_FAILED (1 条) ---
       建议: DRC 失败导致 Placer 未运行。
       修复: 查看同一日志里前面的 [DRC xxx-N] 定位根因,常见是 BIVC-1/NSTD-1/UCIO-1。

     --- [ERROR][Common 17-39] STAGE_ABORT (1 条) ---
       建议: 前置阶段失败导致后续阶段未能启动。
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
AI:  [get_critical_warnings(run_name="impl_1", compare_with_last=True)]

     诊断概览: errors=0, critical_warnings=0, warnings=3

     === CW 差分报告(对比上次快照)===
     修复效果: 已消除 3 条 / 新出现 0 条 / 仍存在 0 条

     [-] 已消除(3):
       • [DRC BIVC-1] IO_STANDARD_MISMATCH
       • [Vivado_Tcl 4-23] DRC_FAILED
       • [Common 17-39] STAGE_ABORT

     结论: 修复生效,所有上次存在的问题均已消除。
```

加上 `compare_with_last=True`，工具会与上一次的结果比较，不用自己对照两份日志。

## 4. 分析时序违例

换到 PCIe XDMA 工程：

```
用户: 时序没过,告诉我怎么改
AI:  [get_timing_report]

     === 时序摘要 === 状态: FAIL (时序违例)
       Setup  WNS = -9.247 ns  TNS = -495735.094 ns
              失败端点: 247261 / 247354
       Hold   WHS = +0.015 ns  THS = 0.000 ns

     --- 违例路径 Top 10 ---
       [1] SETUP slack -9.247 ns  [HIGH_FANOUT]
           起点: .../xdma_0/.../tready_thrtl_reg/C
           终点: .../pcie_7x_i/pcie_block_i/CFGPMTURNOFFOKN
           延迟分解: logic 0.309 ns  route 2.094 ns  skew -6.845 ns  levels=2
           建议: 布线延迟(2.094 ns)远大于逻辑延迟(0.309 ns),通常是高扇出或跨芯片走线。
                 先跑 `report_high_fanout_nets -fanout_greater_than 1000` 定位,
                 然后对主干寄存器加 `set_property MAX_FANOUT 50 [get_cells <...>]`,
                 或在综合阶段加 `-fanout_limit 50` 让工具自动复制寄存器。

       [2] SETUP slack -9.219 ns  [HIGH_FANOUT]
           ...
```

工具会把违例路径归为跨时钟域、高扇出、组合逻辑过长、IO 未打拍或未知，并给出对应的 Tcl 命令。

分类是一个起点，不是最终结论。以第一条路径为例，它的时钟偏斜（skew）达到 -6.845 ns，占了违例的大部分，而目前的分类只比较布线延迟和逻辑延迟。遇到这种情况，应该先检查时钟关系。

## 5. 烧板前检查，然后下载

```
用户: 修好了，准备烧板
AI:  [check_bitstream_readiness]
     [generate_bitstream]
     [program_device(bitstream_path="impl_1/top.bit")]
```

`check_bitstream_readiness` 会核对布线是否完成、时序是否满足、还有没有严重警告。证据不完整或有阻塞问题时，应该先解决再继续。`generate_bitstream` 遇到严重警告默认会停下来。只有你要求下载，并且确认了目标器件，才应该执行最后一步。

## 其他常用操作

```
# 对比两个 XCI 文件，找出配置差异
compare_xci(file_a="golden.xci", file_b="suspect.xci")
# → PF0_DEVICE_ID: A=9024 | B=9038
# → LINK_SPEED:    A=5.0_GT/s | B=8.0_GT/s

# 检查 GT 引脚的实际位置是否与 XDC 一致
verify_io_placement_tool
# → !!! CRITICAL 不匹配 !!!  端口: pcie_7x_mgt_rtl_0_rxp[0]
#    XDC: AA4 | 实际: M6

# 执行任意 Tcl
run_tcl("foreach p [get_ports] { puts \"$p: [get_property PACKAGE_PIN $p]\" }")
safe_tcl("set_property PACKAGE_PIN {0} [get_ports {1}]", args=["W5", "clk"])
```
