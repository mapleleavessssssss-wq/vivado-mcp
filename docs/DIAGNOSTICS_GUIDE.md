# 调试指南

[← 返回 README](../README.md)

这一页说明时序对比、CDC 检查和 VCD 波形查询的详细用法。平时直接向 AI 提要求就行，想知道它依据什么下结论，或者想自己指定参数时再看这里。

这些工具只读取数据，不会修改 RTL 和约束。

## 时序：改动前后对比

1. 打开综合或实现后的设计，保存一份改动前的结果：

   ```python
   get_timing_report(output_format="json")
   ```

   把完整的 JSON 存成一个新文件，例如 `D:/work/uart/reports/baseline.json`。工具不会自动保存。

2. 修改设计，重新运行到同一个阶段，然后对比：

   ```python
   get_timing_report(
       output_format="json",
       baseline_file="D:/work/uart/reports/baseline.json",
   )
   ```

路径请写完整。相对路径是从 MCP 服务的工作目录算起的，通常不是你的工程目录。

返回的主要字段：

| 字段 | 含义 |
|---|---|
| `metrics` | 建立时间、保持时间和脉冲宽度的最差裕量、总负裕量、失败端点数和总端点数。没有读到的值是 `null`，不是 0 |
| `verdict` | 结论：有违例、检查过的项目都满足、证据不完整，或没有数据 |
| `stage` | 设计处于综合后、布局后还是布线后 |
| `context` | 设计名称和器件型号 |
| `comparison` | 与基线的差值。设计、器件或阶段对不上时不会比较，并说明原因 |
| `provenance` | 数据来自哪里、什么时候读取的 |
| `paths` / `diagnostics` | 违例路径，以及缺少了哪些数据 |

看结果时注意：

- 只比较同一阶段的结果。综合后的时序是估算，不能和布线后的比。
- 确认时钟频率和约束没有变。降低频率也会让 WNS 变好，但不代表设计改好了。
- 空报告、`NA` 或 0 个端点都不等于时序通过。

### 只有 `.rpt` 文件

不需要启动 Vivado：

```python
get_timing_report(report_file="D:/work/uart/reports/post_route_timing.rpt", output_format="json")
```

文件应当是 `report_timing_summary` 的完整输出，保留开头的 Design、Device 和 Design State。Vivado 2019.1 的报告里没有 Design State，所以 `stage` 会显示为未知。这时也可以用 `baseline_file` 对比，但阶段未知时工具不会给出差值。

## CDC：跨时钟域检查

```python
get_cdc_report(max_details=100)                                      # 当前打开的设计
get_cdc_report(report_file="D:/work/uart/reports/cdc.rpt", max_details=100)  # 已有的报告
```

已有的报告应当是 `report_cdc -details` 的完整文本，最大 16 MiB。`max_details` 可以是 0 到 500。

先看 `parse_status` 确认报告读完整了，再看 `summary`（按规则统计）、`clock_pairs`（按时钟对统计）和 `details`（逐条明细）。

- `reported_checks` 是报告里的条目数。一条总线可能合并成一条，不等于每一位都单独检查过。
- 已豁免的条目单独统计。豁免不等于修好了。
- **没有发现问题，不等于 CDC 没有问题。** 时钟没有定义时，Vivado 2019.1 也会输出“All paths are Safely Timed.”。请先确认所有时钟都有约束，再检查同步结构。

因此 `verdict.signoff` 始终是 `false`，最后的结论需要人来确认。

## 仿真一直不结束

`run all` 一直不返回时，Vivado 不接受新的命令。下面的检查直接看系统里的进程，这时也能用：

```python
get_run_progress(run_name="sim_1")
```

它会列出当前用户正在运行的 XSim 仿真，隔 3 秒看两次，给出判断：

| 判断 | 依据 | 常见原因 |
|---|---|---|
| 很可能卡住了 | 占着 CPU，波形和日志都没有新内容 | 循环里没有延时，也没有等待事件，仿真时间停在原地。也可能是没有录波形，又没有执行到 `$finish`，或者刚启动，内容还没有写进文件 |
| 还在往前跑 | 波形或日志在增长 | testbench 没有 `$finish`，或者在等一个一直不来的信号。文件增长太快时，会估算多久写满硬盘 |
| 分不清 | 占着 CPU，同一个目录里还有别的仿真，文件在增长 | 看不出是哪一个仿真写的 |
| 已经停下 | 不占 CPU | 跑完了设定的时间，或者执行到了 `$finish`、`$stop`。这是正常的 |

确定要结束时，用结果里的编号，只结束那一个：

```python
get_run_progress(run_name="sim_1", stop_sim="45684-e0ee5beb")
```

- AI 会先把情况告诉你，得到同意后才结束。不能撤销，已经录下的波形可能缺少最后一段。
- Vivado 和其他仿真不受影响。卡住的 `run` 命令会停下，并显示 `Simulation engine not responding`，这是正常的。重新仿真前先运行 `close_sim`。
- 仿真还在往前跑时，先在 Vivado 里点 Break（暂停）按钮，这样能保留波形。
- 平时尽量用有限的时间，例如 `run 10us`，不用 `run all`。
- 只支持 XSim，看不到其他用户的仿真。

## 仿真没有报错，算通过吗

不一定。testbench 可能根本没有检查结果。`get_critical_warnings(run_name="sim_1")` 除了看日志，还会检查 testbench 源码：

- 有没有自动检查，例如 `$error`、`$fatal`、`assert`，或者比较后打印对错。
- 有没有 `$finish`，有没有超时保护。
- 有没有会让仿真时间停住的循环，并给出文件和行号。

没有启动 Vivado 时，用 `verilog_compile_check(files=["D:/work/uart/tb_uart.v"])` 也能得到同样的检查。

只读源码，不运行。看不到定义的 task、宏和 include 文件会写明没有判断。VHDL 只查自动检查和结束语句。有自动检查也不等于检查得够，所以它从不说“测试通过”。

VHDL 常用 `severity failure` 结束仿真，日志里和真的出错写法一样。消息写明是正常结束时，例如下面这句，不会当成错误：

```vhdl
assert false report "End of simulation" severity failure;
```

没有写消息，或者看不出意思时，会先按错误处理并提醒你。使用 VHDL-2008 时，也可以改用 `std.env.finish`。

## 波形：在 VCD 里查找

`query_waveform` 读取本地的 VCD 文件，不需要 Vivado。它不能读取 WDB 或 FST。

```python
# 1. 列出信号，拿到准确的路径、位宽和时间单位
query_waveform(file_path="D:/work/uart/sim/trace.vcd")

# 2. 查看一段时间内的变化
query_waveform(
    file_path="D:/work/uart/sim/trace.vcd",
    signals=["tb.valid", "tb.ready", "tb.data"],
    start_time=0,
    end_time=100000,
)

# 3. 查找 data 出现 X 或 Z 的时刻
query_waveform(
    file_path="D:/work/uart/sim/trace.vcd",
    signals=["tb.data"],
    condition={"op": "unknown", "signal": "tb.data"},
)

# 4. 查找 valid 和 ready 同时为 1 的时刻
query_waveform(
    file_path="D:/work/uart/sim/trace.vcd",
    signals=["tb.valid", "tb.ready"],
    condition={"op": "all_equals", "values": {"tb.valid": "1", "tb.ready": "1"}},
)
```

条件还支持 `{"op": "equals", "signal": "tb.data", "value": "00000001"}` 和 `{"op": "change", "signal": "tb.data"}`。条件里的信号必须同时写在 `signals` 里。

- **时间的单位是 VCD 的 tick，不是纳秒。** 时间单位（timescale）是 1 ps 时，100000 就是 100 ns。
- 信号值是二进制字符串，X 和 Z 会原样保留。
- 同一时刻的多次变化只保留最后的值，所以不能用来排除毛刺。
- 条件匹配只说明那个时刻满足条件，不等于时钟上升沿的一次握手。
- 出现 `scan_truncated` 或 `result_truncated` 时，说明只查了一部分，请缩小时间范围再查。
- 没有匹配不代表仿真通过。

每次最多读取 32 MiB 的文件、32 个信号、1000 条结果和 512 KiB 输出。

### 从开发板抓波形

设计里插了 ILA 时，`query_waveform` 加上 `capture` 可以直接从板上抓一段，存成 VCD 后马上分析。先用 `program_device` 下载比特流和配套的 `.ltx`，它会连好板子。

```python
# 1. 列出 ILA、探针名和位宽，不改动硬件
query_waveform(capture={})

# 2. err 出现上升沿、同时 state 等于 3 时触发
query_waveform(
    file_path="D:/work/uart/ila/err.vcd",
    capture={"trigger": {"err": "R", "state": "4'h3"}, "timeout": 60},
)

# 3. 不等触发，立即采一段，看信号现在是什么值
query_waveform(file_path="D:/work/uart/ila/now.vcd", capture={"now": True})
```

触发值可以写成：

| 写法 | 含义 |
|---|---|
| `"1"`、`"10xx"` | 二进制，`x` 表示不关心 |
| `"8'h3F"`、`"'d10"` | 十六进制、十进制 |
| `"!='d0"`、`">='d100"` | 不等于、大于等于。还支持 `>` `<` `<=` |
| `"R"`、`"F"`、`"B"` | 上升沿、下降沿、任意边沿。多位的探针要写满位宽，例如 4 位写 `"xxxR"` |

`capture` 还可以设置：

- `ila`：有多个 ILA 时指定用哪个。
- `match`：多个条件默认要同时满足，写 `"any"` 时满足任意一个就触发。
- `depth` 和 `position`：采样深度和触发点的位置。默认用最大深度，触发点在正中间。
- `timeout`：最多等多少秒，默认 30，最多 600。
- `resume`：上次没有等到触发时，写 `True` 接着等，不会重新设置。中间用过 `now` 就不能再接着等了。
- `overwrite`：默认不覆盖已有的文件，写 `True` 才会覆盖。

返回的 `capture.trigger_sample` 是触发点的位置，默认从它前面 16 个采样开始分析。想看其他范围，用同一个文件再查一次，不用重新抓。

- **时间单位是采样序号，不是时间。** 每个 ILA 时钟采一次。文件里写的 1 ps 只是占位。
- 它会覆盖这个 ILA 上已有的触发设置。
- 返回 `not_triggered` 说明没有抓到，结果里会写明是触发条件没有出现、ILA 的时钟没有跑，还是没有采满。可以先用 `now` 看信号的实际值，再检查触发条件。
- 返回 `capture_busy` 说明同一个 ILA 正在被另一次抓波形使用，等它结束再试。
- 这个功能只用模拟环境测试过，还没有在真实的开发板上验证。

### 从 XSim 导出 VCD

启动仿真后，在要记录的时间段**开始之前**运行：

```tcl
open_vcd {D:/work/uart/sim/trace.vcd}
log_vcd /tb/dut/*
run 1 us
close_vcd
```

把路径和 `/tb/dut` 换成你自己的。已经跑过的时间不会补录，需要时请重新启动仿真。详见 [AMD UG900](https://docs.amd.com/api/khub/documents/SqVYqIHFQHbVQsut~a3JCQ/content)。

## 在 XSim 里调整波形显示

先用 `set_wave_zoom` 设置时间范围，再用 `set_wave_analog` 显示为模拟波形。顺序反了，模拟显示会被重置。

需要分析具体的值时，用 VCD 比看截图更准确。

## Skill

5 个 Skill 规定了完成某类任务的步骤，可以导出后放进支持 Skill 的客户端：

| Skill | 什么时候用 |
|---|---|
| [vivado-project-bringup](../skills/vivado-project-bringup/SKILL.md) | 接手或新建工程 |
| [vivado-timing-closure](../skills/vivado-timing-closure/SKILL.md) | 时序不满足，需要反复修改和复测 |
| [vivado-waveform-debug](../skills/vivado-waveform-debug/SKILL.md) | 从波形里查仿真失败的原因 |
| [vivado-cdc-audit](../skills/vivado-cdc-audit/SKILL.md) | 审查跨时钟域 |
| [vivado-constraints-authoring](../skills/vivado-constraints-authoring/SKILL.md) | 编写或审查 XDC 约束 |

导出方法见[工具参考](TOOLS.md#工作流-prompt)。

## 致谢

工作流的设计参考了 [oh-my-fpga](https://github.com/LNC0831/oh-my-fpga)、[waveform-mcp](https://github.com/jiegec/waveform-mcp)、[fpgaZeroMCP](https://github.com/lcapossio/fpgaZeroMCP) 和 [Sigasi](https://www.sigasi.com/news/sigasi_visual_hdl_2026.2/)，没有使用它们的代码。
