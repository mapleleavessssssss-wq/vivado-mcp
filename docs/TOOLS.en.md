# Tool reference

[简体中文](TOOLS.md) · **English** · [← Back to README](../README.en.md)

You don't need to remember these names. Say what you want to do and the assistant will choose the tool. Use this page to look up what a tool can do and where its limits are. The tools return their results in Chinese.

**Contents**: [Tools](#tools) · [Connection modes](#connection-modes) · [Workflow prompts](#workflow-prompts) · [Command line](#command-line) · [Architecture](#architecture)

## Tools

### Run Tcl

| Tool | Description |
|---|---|
| `run_tcl` | Runs any Vivado Tcl command. Used for everything that has no dedicated tool |
| `safe_tcl` | Runs a Tcl template with parameters and escapes them for you. Use it when a path contains spaces, non-ASCII characters or `$` |

DRC, clock and methodology reports have no dedicated tool. Use `run_tcl("report_drc -return_string")` and similar commands.

### Manage sessions

| Tool | Description |
|---|---|
| `start_session` | Starts Vivado or connects to it. See [Connection modes](#connection-modes) |
| `stop_session` | Closes a session and ends the Vivado process it started, cleaning up only that session's temporary files. If the session is connected to a Vivado that you opened yourself, it disconnects and leaves Vivado running |
| `list_sessions` | Lists the working directory, process IDs and open dialogs for every session (dialogs are only detected on Windows). Sessions that have exited include the reason |

### Design flow

| Tool | Description |
|---|---|
| `run_synthesis` | Runs synthesis, then opens the result and analyzes the warnings |
| `run_implementation` | Runs implementation (place and route) |
| `get_run_progress` | Shows the current phase and the last lines of the log. If the log hasn't changed for more than 2 minutes, it warns that the run may be stuck. With `run_name="sim_1"`, it checks the running XSim simulations instead and says whether each one is advancing, probably stuck or already stopped. This works even while Vivado is busy. After you agree, `stop_sim="<id>"` ends that one simulation and leaves Vivado open |
| `generate_bitstream` | Generates the bitstream and returns the full path of the `.bit` file. Stops by default if implementation has not finished or there are critical warnings. Use `force=True` to continue once you are sure it is safe. If timing is not met or the result is out of date, it still generates the bitstream and says so at the top |
| `program_device` | Loads the bitstream into the FPGA over JTAG. The design is lost when the board is powered off. If the chain has several devices, it picks the FPGA that matches the bitstream. Existing Hardware Manager connections are reused. If a `.ltx` file with the same name sits next to the bitstream, it is loaded too and the ILAs are listed; `probes_file` selects a different one |

### Understand a project

| Tool | Description |
|---|---|
| `get_project_info` | Lists the project name, part, top module, sources, constraints, IP and run status, and says when a result is out of date because the sources changed |
| `get_next_suggestion` | Suggests the next step from the current state of the project, with commands you can run |
| `get_pre_commit_summary` | Writes a Markdown summary of timing, utilization, warning counts and DRC / methodology results that you can paste into a commit message |

### Diagnose and check

| Tool | Description |
|---|---|
| `get_critical_warnings` | Extracts errors and critical warnings and groups them by ID. Fixes are included for 19 IDs. With `compare_with_last=True` it compares with the previous run and shows, separately for errors and critical warnings, which ones are gone and which are new. It can also analyze simulation logs (set `run_name` to the name of the simulation set, such as `sim_1`) from behavioral, post-synthesis and post-implementation simulation, and shows the simulation type and when each log was modified. For the latest simulation it reads the whole log and reports how many errors there are, the time and location of the first one, and whether `$finish` was reached. A log without errors is never reported as a passed test |
| `check_bitstream_readiness` | Checks routing, timing and critical warnings, and returns `READY`, `WARN` or `BLOCK` with the next step for each problem. One to four critical warnings, or results that are out of date because the sources changed, give `WARN`. Five or more critical warnings give `BLOCK`. It also reads the DRC and methodology reports that Vivado writes after routing: errors, or ports without a pin or I/O standard, give `BLOCK`, and other critical warnings give `WARN`. A missing report is shown as not checked and does not change the result |
| `verify_io_placement_tool` | Compares the XDC constraints with the actual pin assignment. Mismatched GT pins are marked `CRITICAL`. Supports both `-dict` and the traditional syntax. Lines whose pins come from variables or loops are not compared, and their line numbers are listed |
| `xdc_lint` | Checks XDC files for pin conflicts, missing I/O standards, ports constrained twice, missing or invalid clock periods, trailing comments without a semicolon, and conflicts between files. If the name of a common port property looks misspelled, you get a reminder rather than an error. Lines that cannot be read statically, such as pins set from variables or loops, are listed as not checked, and the file is not reported as a pass. Finding no pin or clock constraints at all is not a pass either. Vivado is not needed |
| `xdc_auto_fix` | Fills in missing I/O standards and clock periods. It only shows a preview unless you pass `dry_run=False`, and the original file is saved as `.bak` before writing. Name the board with `board`: basys3, nexys-a7, arty-a7, zybo or kc705. I/O standards are filled in as LVCMOS25 for kc705 and LVCMOS33 for the others. Without a board, LVCMOS33 is used and clock periods are not filled in. Only the clock on the board's own clock pin gets a period. Check the result against your schematic. Other clock periods, pin conflicts and the I/O standards of differential pairs are left for you to resolve |
| `verilog_compile_check` | Checks syntax and port connections with iverilog or verilator, usually much faster than a full synthesis. If neither is installed, it tells you how to install them. If the files include a testbench, it also checks whether the testbench really verifies the results, which needs no extra tools |

### Analyze reports

| Tool | Description |
|---|---|
| `get_timing_report` | Analyzes setup, hold, pulse width and failing paths, and states which design stage the numbers come from. `report_file` reads an existing report, `baseline_file` compares with an earlier result, and `compare_runs=True` compares all implementation runs in the project and says which one is best. Incomplete data is never treated as a pass |
| `get_cdc_report` | Counts clock domain crossing findings by rule and by clock pair, and keeps waived entries visible. Works on the current design or on an existing report. It doesn't change constraints and doesn't replace a full CDC sign-off |
| `get_utilization_report` | Reports LUT, FF, BRAM, DSP and I/O usage. 70% to 90% is marked `WARN`, and above 90% is marked `CRITICAL`. With `health=True` it checks utilization, power, chip temperature and routing congestion in one go, gives the conclusion first and lists the largest modules. This can take a few minutes on a large design |
| `get_io_report` | Lists the pin, direction, I/O standard and bank of every port as JSON, and tells GT pins from ordinary I/O |

### IP

| Tool | Description |
|---|---|
| `inspect_ip_params` | Shows every configuration parameter of an IP, including those hidden in the GUI. Can be filtered by keyword |
| `compare_xci` | Shows the parameters that differ between two XCI files, in either the older XML or the newer JSON format. Vivado is not needed |
| `get_ip_status` | Lists which IP needs an upgrade, is locked, or is up to date, with the commands to upgrade it |

### Read files offline

None of these tools need Vivado to be running.

| Tool | Description |
|---|---|
| `parse_xpr` | Reads the part, top module, sources, constraints and runs from an `.xpr` project file. With several constraint sets, it shows which runs use each one. It still works when Vivado crashes on a project path with Chinese characters |
| `parse_bit_header` | Reads the design name, part, build time and SHA256 from a `.bit` file, so you can confirm that you have the right file before programming |
| `parse_ltx` | Lists the name, width and net of each probe in an `.ltx` file, for ILAs and other debug cores |

### Waveforms

| Tool | Description |
|---|---|
| `query_waveform` | Searches a VCD file for signals, changes in a time window, X/Z, and moments when several signals meet a condition together, without Vivado. With `capture`, it first captures a waveform from an ILA on the board, saves it as a VCD file and then analyzes it: `capture={}` lists the ILAs and probes, `capture={"trigger": {"err": "R"}}` waits for a trigger, and `capture={"now": true}` captures at once. The number of results is limited, and truncated results are marked. A clean query doesn't mean the simulation passed |
| `set_wave_zoom` | Sets the time range of the XSim waveform window. It reloads the wave configuration, so unsaved changes are lost |
| `set_wave_analog` | Shows a signal as an analog waveform. Set the time range first, because changing it resets the analog display |

## Connection modes

`start_session` has three modes:

| Mode | Behavior | Good for |
|---|---|---|
| `"gui"` (default) | Checks the port first. Uses the Vivado that is already there, or starts a new one if there is none. Fails right away if another program is using the port | Everyday work, when you want to see schematics and waveforms |
| `"tcl"` | Runs in the background without a GUI | Batch runs and CI |
| `"attach"` | Only connects to a Vivado that is already open. Fails if there is none on the port | Making sure that no new Vivado is started |

To let the assistant connect to a Vivado that you opened yourself, run `vivado-mcp install` or `vivado-mcp doctor --fix` once beforehand.

**Running several Vivados.** The default port is 9999, so a session with a different name still connects to the same Vivado. For a separate instance, pass `port=0` and a free port is chosen for you. Commands in one session run one after another. Different sessions can run at the same time.

**Running in the background.** By default, synthesis and implementation wait until they finish, for up to 30 minutes and 60 minutes. Use `timeout_minutes` to change this. A timeout only ends the wait, and the run continues in Vivado. With `wait=False` they return a job ID immediately, and you can check the progress later:

```text
run_synthesis(run_name="synth_1", session_id="default", wait=False)
→ job_id: default:synth_1

get_run_progress(run_name="synth_1", session_id="default")
→ status, progress, current phase, end of the log and time of the last update
```

The job ID is the session name followed by the run name. Pass the two parts separately when you check the progress.

**Session status.** Clients that support MCP resources can read these directly:

- `vivado://sessions`: all sessions
- `vivado://session/{session_id}/status`: the state, mode and port of one session

**Connecting to an open Vivado.** If Vivado was opened before you ran `vivado-mcp install`, restart it first. While Vivado is running a command it doesn't answer, so connecting waits until it is idle, for at most `timeout` seconds.

**When you close your AI assistant,** any Vivado it started is closed too, and unsaved work is lost. A Vivado that you opened yourself isn't affected.

## Workflow prompts

Tools decide what can be done. Prompts set the order of the steps and what counts as finished. A prompt is only loaded when you choose it.

| Prompt | Purpose | Finished when |
|---|---|---|
| `fpga_workflow` | The full flow from RTL to bitstream | No step starts until the one before it has succeeded, and the bitstream is generated only after the post-route checks pass |
| `debug_timing` | Timing closure | A baseline is recorded, each change is as small as possible, and the same metrics are measured again. Hiding a problem with an incorrect false path is not allowed |
| `debug_gt_mapping` | GT pin and lane mapping | The schematic, the XDC and the actual placement agree before any constraint is changed |
| `debug_ip_config` | IP parameters and XCI differences | The reference configuration can be trusted, and the IP has been regenerated and synthesized after the change |
| `debug_pcie` | PCIe problems | The physical layer, clocks and resets, timing and protocol are checked in that order, and each must pass before the next |
| `simulation_bringup` | XSim simulation | Tests have actually run and the results are current. Compiling is not enough |
| `cdc_audit` | Clock domain crossing review | No real problem is hidden behind a waiver, and every constraint is backed by the structure of the design |
| `ila_hardware_debug` | Inserting an ILA, programming and capturing | The bitstream matches the probe file, the JTAG device is named explicitly, and waiting has a time limit |
| `project_bringup` | Taking over or creating a project | Static checks, functional verification and the build are done in order, with a record of each step |
| `waveform_debug` | Analyzing an existing VCD waveform | The signals, the time window and any truncation are stated, and kept separate from the test verdict |
| `constraints_authoring` | Writing or reviewing XDC | Values come from real interface or board data, and each constraint is confirmed to apply to the right objects |

Five of these prompts are also available as skills with the same content. You can export them for any client that supports skills: `~/.claude/skills` for Claude Code, `~/.agents/skills` for Codex. The skills are written in Chinese. The names match up as follows: `project_bringup` is `vivado-project-bringup`, `debug_timing` is `vivado-timing-closure`, `waveform_debug` is `vivado-waveform-debug`, `cdc_audit` is `vivado-cdc-audit`, and `constraints_authoring` is `vivado-constraints-authoring`.

```bash
vivado-mcp skills list
vivado-mcp skills export ~/.claude/skills
vivado-mcp skills export ./fpga-skills --skill vivado-cdc-audit
```

Exporting never overwrites files you have changed. Identical files are skipped, and conflicts are reported as errors.

## Command line

| Command | Description |
|---|---|
| `vivado-mcp doctor [path] [--port N] [--json]` | Checks the environment and the connection. Changes nothing |
| `vivado-mcp doctor --fix [--client all\|claude-code\|codex]` | Updates the Vivado startup script (same as `install`) and writes the client configuration. Existing files are backed up first |
| `vivado-mcp doctor --report` | Writes an environment report for an issue, with user names, host names and license server addresses removed. Can't be combined with `--fix` or `--json` |
| `vivado-mcp install [path] [--port N]` | Lets the assistant connect to the Vivado GUI whenever it starts |
| `vivado-mcp uninstall [path]` | Undoes the change above. Your assistant's configuration has to be removed by hand |
| `vivado-mcp skills list [--json]` | Lists the included skills |
| `vivado-mcp skills export DEST [--skill NAME]` | Exports the skills to a directory. `--skill` can be repeated |
| `vivado-mcp version` | Prints the version. `vivado-mcp --version` works too |
| `vivado-mcp serve` | Starts the MCP server. Your client normally does this for you. Same as `python -m vivado_mcp` |

`path` is a Vivado version directory or the Vivado executable, such as `D:/Xilinx/Vivado/2019.1`. If you leave it out, `VIVADO_PATH`, the path in your assistant's configuration, the system `PATH` and the default installation directories are searched in that order. If the default directories hold several versions, the newest is used.

If you leave out `--port`, the port you installed with before is kept. The first installation uses 9999.

## Architecture

```mermaid
flowchart LR
    Agent["Claude Code / Codex"] -->|"MCP (stdio)"| MCP["vivado-mcp"]
    MCP --> Tools["32 tools"]
    MCP --> Prompts["11 workflow prompts"]
    MCP --> Resources["2 session resources"]
    Tools --> Tcl["tcl mode"]
    Tools --> Gui["gui mode"]
    Tools --> Attach["attach mode"]
    Tcl -->|"stdin / stdout"| VivadoTcl["Vivado (no GUI)"]
    Gui -->|"local TCP"| VivadoGui["Vivado GUI"]
    Attach -->|"local TCP"| VivadoGui
```

- **`tcl` mode** uses standard input and output. A unique marker separates the result of each command. Commands are sent in hexadecimal, so spaces, non-ASCII characters and special characters in paths can't break the boundary between commands.
- **`gui` and `attach` modes** use TCP and listen only on the local machine, without a password. Each message is a 4-byte length followed by UTF-8 text.
- Each session handles one command at a time. If a command times out, its late result is never mistaken for the result of the next command.
