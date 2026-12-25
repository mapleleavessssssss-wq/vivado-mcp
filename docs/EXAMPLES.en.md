# Worked examples

[简体中文](EXAMPLES.md) · **English** · [← Back to README](../README.en.md)

These excerpts come from two real projects, both run on Vivado 2019.1. A UART project on a Basys 3 shows how to track down a failed implementation. A PCIe XDMA project on a Kintex-7 shows how to analyze timing violations. Square brackets mark the tools that the assistant called, and the indented text below them is what the tools returned. The real output is in Chinese. It has been translated, updated to match the current version and shortened here.

## 1. Implementation failed: find the cause

```
You: Open the basys3_uart project and find out why impl failed
AI:  [start_session(mode="gui")]
     [run_tcl("open_project .../basys3_uart.xpr")]
     [get_critical_warnings(run_name="impl_1")]

     !! 3 ERRORs found !!
     Overview: errors=3, critical_warnings=0, warnings=0

     === ERROR details ===
     --- [ERROR][DRC BIVC-1] IO_STANDARD_MISMATCH (1) ---
       First seen: line 165
       Message: ERROR: [DRC BIVC-1] Bank IO standard Vcc: Conflicting Vcc voltages in bank 14...
       Cause: Inconsistent IOSTANDARD within a bank (ports in the same bank use
              different voltages, for example LVCMOS18 and LVCMOS33).
       Common reason: A port has no IOSTANDARD, and the Vivado default LVCMOS18
              conflicts with the other ports in the bank.
       Fix: Set IOSTANDARD explicitly for every port in the XDC, and keep the
            voltage the same within each bank.

     --- [ERROR][Vivado_Tcl 4-23] DRC_FAILED (1) ---
       Cause: The design rule check (DRC) failed, so place or route was blocked.
       Fix: Look for the earlier [DRC xxx-N] in the same log to find the root cause.
            Common ones are BIVC-1, NSTD-1 and UCIO-1.

     --- [ERROR][Common 17-39] STAGE_ABORT (1) ---
       Cause: An earlier stage failed, so the later stages could not start (for
              example, route_design is aborted after place_design fails).
       Fix: Look for an earlier ERROR in the log to find the real cause.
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
AI:  [get_critical_warnings(run_name="impl_1")]

     Overview: errors=0, critical_warnings=0, warnings=3
     No ERROR or CRITICAL WARNING found.
     Run status: route_design Complete!
```

All three errors are gone, and routing is complete.

If the previous run had critical warnings, add `compare_with_last=True`. The tool then lists which ones are gone and which are new, so you don't have to compare two logs yourself. For now it compares critical warnings only, not errors.

## 4. Analyze a timing violation

Now the PCIe XDMA project:

```
You: Timing doesn't meet. Tell me what to change
AI:  [get_timing_report]

     === Timing analysis summary === Status: FAIL (timing violations found)
       Setup  WNS = -9.247 ns  TNS = -495735.094 ns
              Failing endpoints: 247261 / 247354
       Hold   WHS = +0.015 ns  THS = 0.000 ns

     --- Top 10 failing paths ---
       [1] SETUP slack -9.247 ns  [CLOCK_SKEW]
           From: .../xdma_0/.../tready_thrtl_reg/C
           To:   .../pcie_7x_i/pcie_block_i/CFGPMTURNOFFOKN
           Delay: logic 0.309 ns  route 2.094 ns  skew -6.845 ns  levels=2
           Advice: Clock skew (-6.845 ns) is the main source of this violation. Fix the
                   clocking first, then look at routing and logic.
                   Run `report_timing -from {...} -to {...} -delay_type max
                   -path_type full_clock_expanded` to compare the clock paths at both ends,
                   then check:
                   the clock relationship (`report_clock_interaction`);
                   the clock buffers (`report_clock_utilization`: are both ends on the global
                   clock network, is a BUFG missing or cascaded, is a clock made in logic);
                   the constraints (are the `create_clock` / `create_generated_clock` source
                   points and divide ratios correct).
                   Skew is only an estimate before placement. Rely on the routed report.

       [2] SETUP slack -9.219 ns  ...
```

The tool sorts failing paths into clock domain crossing, unregistered I/O, clock skew, high fanout, too much logic or unknown, and gives matching Tcl commands.

Take the first path. Its route delay is nearly 7 times its logic delay, which looks like high fanout. But its clock skew is -6.845 ns, which accounts for most of the violation, so the tool files it under clock skew and tells you to check the clocks instead of limiting fanout. (The path data comes from the original run. The category and advice were regenerated from that data with the current rules.)

Treat the category as a starting point, not a verdict. A path is not filed under clock skew if the skew is under 0.5 ns, is less than half of the violation or, for a setup violation, is smaller than the route delay or the logic delay. In those cases, still look at the skew value in the delay breakdown.

## 5. Check before programming, then program

```
You: It's fixed. Get ready to program the board
AI:  [check_bitstream_readiness]
     [generate_bitstream]
     [program_device(bitstream_path="D:/work/basys3_uart/basys3_uart.runs/impl_1/top.bit")]
```

`check_bitstream_readiness` checks that routing is complete, that timing is met and whether critical warnings remain. If the evidence is incomplete or something is blocking, resolve that first. `generate_bitstream` stops by default when there are critical warnings. The last step should only run when you have asked for it and confirmed the target device. Give the full path of the bitstream, because a relative path may not be found.

## Other common operations

```
# Compare two XCI files to find configuration differences
compare_xci(file_a="golden.xci", file_b="suspect.xci")
# → PF0_DEVICE_ID
#     A: 9024
#     B: 9038

# Check that the GT pins are placed where the XDC says
verify_io_placement_tool()
# → !!! CRITICAL mismatch (GT transceiver ports) !!!
#     Port: pcie_7x_mgt_rtl_0_rxp[0]
#       Pin in XDC:     AA4
#       Assigned pin:   M6

# Run any Tcl
run_tcl("foreach p [get_ports] { puts \"$p: [get_property PACKAGE_PIN $p]\" }")
safe_tcl("set_property PACKAGE_PIN {0} [get_ports {1}]", args=["W5", "clk"])
```
