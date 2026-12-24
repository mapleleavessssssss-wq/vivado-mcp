# Worked examples

[简体中文](EXAMPLES.md) · **English** · [← Back to README](../README.en.md)

These excerpts come from two real projects, both run on Vivado 2019.1. A UART project on a Basys 3 shows how to track down a failed implementation. A PCIe XDMA project on a Kintex-7 shows how to analyze timing violations. Square brackets mark the tools that the assistant called, and the indented text below them is what the tools returned. The real output is in Chinese and has been translated here.

## 1. Implementation failed: find the cause

```
You: Open the basys3_uart project and find out why impl failed
AI:  [start_session(mode="gui")]
     [run_tcl("open_project .../basys3_uart.xpr")]
     [get_critical_warnings(run_name="impl_1")]

     !! 3 ERRORs found !!
     Overview: errors=3, critical_warnings=0, warnings=0

     --- [ERROR][DRC BIVC-1] IO_STANDARD_MISMATCH (1) ---
       First seen: line 165
       Message: Bank IO standard Vcc: Conflicting Vcc voltages in bank 14...
       Cause: Inconsistent IOSTANDARD within a bank (ports in the same bank use
              different voltages, for example LVCMOS18 and LVCMOS33).
       Fix: Set IOSTANDARD explicitly for every port in the XDC, and keep the
            voltage the same within each bank.

     --- [ERROR][Vivado_Tcl 4-23] DRC_FAILED (1) ---
       Cause: DRC failed, so the placer did not run.
       Fix: Look for the earlier [DRC xxx-N] in the same log to find the root cause.
            Common ones are BIVC-1, NSTD-1 and UCIO-1.

     --- [ERROR][Common 17-39] STAGE_ABORT (1) ---
       Cause: An earlier stage failed, so the later stages could not start.
```

The first error is the real cause: bank 14 mixes different I/O standards. The other two follow from it.

## 2. Complete the constraints and run again

```
You: Add an explicit IOSTANDARD for every port as suggested, then synthesize again
AI:  [xdc_auto_fix(board="basys3", dry_run=False)]   # fill in IOSTANDARD
     [run_synthesis]
     [run_implementation]
```

## 3. Confirm that the problem is gone

```
You: Check that it's really fixed
AI:  [get_critical_warnings(run_name="impl_1", compare_with_last=True)]

     Overview: errors=0, critical_warnings=0, warnings=3

     === Comparison with the last snapshot ===
     Result: 3 resolved / 0 new / 0 remaining

     [-] Resolved (3):
       • [DRC BIVC-1] IO_STANDARD_MISMATCH
       • [Vivado_Tcl 4-23] DRC_FAILED
       • [Common 17-39] STAGE_ABORT

     Conclusion: the fix worked. All of the previous problems are gone.
```

With `compare_with_last=True` the tool compares against the previous result, so you don't have to compare two logs yourself.

## 4. Analyze a timing violation

Now the PCIe XDMA project:

```
You: Timing doesn't meet. Tell me what to change
AI:  [get_timing_report]

     === Timing summary === Status: FAIL (timing violated)
       Setup  WNS = -9.247 ns  TNS = -495735.094 ns
              Failing endpoints: 247261 / 247354
       Hold   WHS = +0.015 ns  THS = 0.000 ns

     --- Top 10 failing paths ---
       [1] SETUP slack -9.247 ns  [HIGH_FANOUT]
           From: .../xdma_0/.../tready_thrtl_reg/C
           To:   .../pcie_7x_i/pcie_block_i/CFGPMTURNOFFOKN
           Delay: logic 0.309 ns  route 2.094 ns  skew -6.845 ns  levels=2
           Advice: The route delay (2.094 ns) is much larger than the logic delay
                   (0.309 ns), which usually means high fanout or a route across the chip.
                   Run `report_high_fanout_nets -fanout_greater_than 1000` to find the net,
                   then set `set_property MAX_FANOUT 50 [get_cells <...>]` on the driving
                   register, or add `-fanout_limit 50` in synthesis so that the tool
                   duplicates the register for you.

       [2] SETUP slack -9.219 ns  [HIGH_FANOUT]
           ...
```

The tool sorts failing paths into clock domain crossing, high fanout, too much logic, unregistered I/O or unknown, and gives matching Tcl commands.

Treat the category as a starting point, not a verdict. The first path has a clock skew of -6.845 ns, which accounts for most of the violation, but the classification currently only compares route delay with logic delay. In a case like this, check the clock relationship first.

## 5. Check before programming, then program

```
You: It's fixed. Get ready to program the board
AI:  [check_bitstream_readiness]
     [generate_bitstream]
     [program_device(bitstream_path="impl_1/top.bit")]
```

`check_bitstream_readiness` checks that routing is complete, that timing is met and whether critical warnings remain. If the evidence is incomplete or something is blocking, resolve that first. `generate_bitstream` stops by default when there are critical warnings. The last step should only run when you have asked for it and confirmed the target device.

## Other common operations

```
# Compare two XCI files to find configuration differences
compare_xci(file_a="golden.xci", file_b="suspect.xci")
# → PF0_DEVICE_ID: A=9024 | B=9038
# → LINK_SPEED:    A=5.0_GT/s | B=8.0_GT/s

# Check that the GT pins are placed where the XDC says
verify_io_placement_tool
# → !!! CRITICAL mismatch !!!  Port: pcie_7x_mgt_rtl_0_rxp[0]
#    XDC: AA4 | Actual: M6

# Run any Tcl
run_tcl("foreach p [get_ports] { puts \"$p: [get_property PACKAGE_PIN $p]\" }")
safe_tcl("set_property PACKAGE_PIN {0} [get_ports {1}]", args=["W5", "clk"])
```
