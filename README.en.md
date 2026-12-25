<p align="center">
  <img src="https://raw.githubusercontent.com/mapleleavessssssss-wq/vivado-mcp/main/docs/assets/hero.en.svg" width="100%" alt="vivado-mcp: let AI drive your Vivado">
</p>

<p align="center">
  <a href="https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/README.md">简体中文</a> · <b>English</b>
</p>

<p align="center">
  <a href="https://pypi.org/project/vivado-mcp/"><img src="https://img.shields.io/pypi/v/vivado-mcp" alt="PyPI"></a>
  <a href="https://pypi.org/project/vivado-mcp/"><img src="https://img.shields.io/pypi/pyversions/vivado-mcp" alt="Python"></a>
  <a href="https://github.com/mapleleavessssssss-wq/vivado-mcp/actions/workflows/ci.yml"><img src="https://github.com/mapleleavessssssss-wq/vivado-mcp/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/LICENSE"><img src="https://img.shields.io/github/license/mapleleavessssssss-wq/vivado-mcp" alt="License"></a>
</p>

**vivado-mcp lets AI assistants work directly with the Vivado installed on your computer.**

Once it is set up, ask for what you need in Claude Code or Codex, in plain language. The assistant runs synthesis and implementation, analyzes timing, checks constraints and programs the board. When something fails, it explains the cause and suggests a fix.

**Who it's for:** FPGA developers who use Vivado together with Claude Code, Codex or another AI assistant that supports MCP. Vivado must be installed on the same computer, running Windows or Linux. Free and open source. Not an official AMD product.

> The tools return their results in Chinese. Your assistant reads them and answers in whatever language you use.

<p align="center">
  <img src="https://raw.githubusercontent.com/mapleleavessssssss-wq/vivado-mcp/main/docs/assets/demo.en.svg" width="860" alt="Demo: the assistant finds conflicting I/O standards in one bank, completes the constraints, reruns the flow and confirms that the errors are gone">
</p>

<p align="center"><sub>Based on a real debugging session, translated from Chinese. The full conversation is in <a href="https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/docs/EXAMPLES.en.md">Worked examples</a>.</sub></p>

## What it can do

| You can ask | What the assistant does |
|---|---|
| Implementation failed. What went wrong? | Finds the real error in the log and explains the cause and the fix |
| Timing doesn't meet. What should I change? | Lists the worst paths, works out whether the cause is clock skew, high fanout, a clock domain crossing, too much logic or unregistered I/O, and gives you the matching Tcl commands |
| Did this change improve timing? | Compares setup, hold and pulse width with a result you saved earlier |
| I ran several implementation strategies. Which is best? | Compares the timing, unrouted nets and run time of the finished implementation runs in the project, and says which is best and whether it meets timing. Runs with different synthesis results, constraints or parts are compared separately. Nothing is rerun |
| How are utilization, power and congestion? | Checks utilization, power, chip temperature and routing congestion in one go. Gives the conclusion first, then lists the largest modules |
| Is it safe to program the board? | Checks routing, timing, critical warnings, and the DRC and methodology reports from after routing, then answers ready, risky or blocked |
| Did the simulation report any errors? | Reads the logs of the latest simulation, lists how many errors there were, when and where, and says whether it reached `$finish`. It also checks whether the testbench really verifies the results, so that "no errors" isn't mistaken for a pass |
| The simulation never ends. Is it stuck? | Checks whether it is advancing, stuck or already stopped, and explains the likely cause. If you agree, it ends only that simulation and leaves Vivado open |
| Program the board. I want to capture with the ILA | Programs the bitstream, loads the probe file (`.ltx`) with it and lists the ILAs. If you don't name a probe file, it uses the one with the same name as the bitstream, or the only one in the same directory |
| Capture a waveform when err goes high | Sets the trigger on the board's ILA, waits for it, reads the data back, saves it as a VCD file and analyzes what changed around the trigger. If it never triggers, it explains the likely causes |
| Check this XDC file | Finds pin conflicts, missing I/O standards and missing clock periods. Name your board and it can fill in the I/O standards and the period of the on-board clock. Vivado doesn't need to be open |
| Did the handshake happen in this window? | Searches a VCD waveform for signal values, X/Z, and the moments when several signals meet a condition together |
| Analyze this timing report for me | Reads the `.rpt` file directly, without opening the project |
| I've just inherited this project. Where do I start? | Lists the part, top module, sources, IP and run status, and suggests the next step |

For anything not listed here, the assistant writes the Tcl itself. The [diagnostics guide][diagnostics] (in Chinese) covers timing, CDC and waveforms in detail.

## Installation

You need Windows or Linux, Python 3.10 or later, and Vivado installed on the same computer.

```bash
python -m pip install vivado-mcp
vivado-mcp doctor --fix
```

The second command does three things. It finds your Vivado, adds a few lines to its startup script `Vivado_init.tcl` so that the assistant can connect to a Vivado you open yourself, and writes the configuration for Claude Code and Codex. The first time it changes an existing file, it leaves a `.vmcp_backup` copy next to it.

The installation worked if the output ends with a line that starts with `Ready.`, followed by the same line in Chinese (`可以使用了`). Otherwise, follow the `Fix` lines in the output.

- If you use only one of the clients, add `--client claude-code` or `--client codex`. The other one's configuration is then left alone.
- If you have several versions of Vivado, the newest one found is used. To choose another, add its directory, for example `vivado-mcp doctor --fix D:/Xilinx/Vivado/2019.1`.
- If the `vivado-mcp` command isn't found, use `python -m vivado_mcp doctor --fix`. The other `vivado-mcp` commands on this page work the same way.

<details>
<summary>pip reports externally-managed-environment on Linux</summary>

Recent versions of Ubuntu and Debian don't let you install packages into the system Python. Create a separate virtual environment and install there:

```bash
python3 -m venv ~/vivado-mcp-env
~/vivado-mcp-env/bin/python -m pip install vivado-mcp
~/vivado-mcp-env/bin/python -m vivado_mcp doctor --fix
```

If the first command fails, run `sudo apt install python3-venv` first.

`doctor --fix` writes this environment's Python into your assistant's configuration, so you never need to activate it. Don't delete the folder, though. When you need the `vivado-mcp` command later, use `~/vivado-mcp-env/bin/vivado-mcp`.

</details>

<details>
<summary>Manual setup</summary>

Claude Code reads `~/.claude.json`. Add this under `mcpServers`:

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

Codex reads `~/.codex/config.toml`:

```toml
[mcp_servers.vivado]
command = "python"
args = ["-m", "vivado_mcp"]
tool_timeout_sec = 4200

[mcp_servers.vivado.env]
VIVADO_PATH = "D:/Xilinx/Vivado/2019.1/bin/vivado.bat"
```

`tool_timeout_sec` is the longest time, in seconds, that Codex waits for one tool call. Its documentation gives a default of 60 seconds, which is usually too short for synthesis and implementation, so this sets it to 70 minutes.

For any other client that supports MCP over stdio, use the same `command`, `args` and `env`.

- Change `VIVADO_PATH` to your own path. You can leave it out if Vivado is in its default location or its `bin` directory is already on your `PATH`.
- If you have several Python installations, replace `python` with the full path of the one that has vivado-mcp installed.
- To let the assistant connect to a Vivado window that you opened yourself, also run `vivado-mcp install` once. `doctor --fix` already includes this step.

</details>

<details>
<summary>Installing from source</summary>

```bash
git clone https://github.com/mapleleavessssssss-wq/vivado-mcp.git
cd vivado-mcp
python -m pip install -e ".[dev]"
```

</details>

## First use

Restart your AI assistant and tell it:

> Open the Vivado GUI and tell me its version.

Vivado may take a minute or two to start the first time. If it opens and the assistant reports the version, everything is working.

Next, open one of your own projects and have the assistant look without changing anything:

> Open D:/work/uart/uart.xpr. What state is the project in, and what should I do next? Don't change anything yet.

Keep projects in a path that contains only English letters and digits. Vivado 2019.x can crash on paths with Chinese or other non-ASCII characters.

## Troubleshooting

Start with the self-check. It changes nothing, and it tells you what is wrong and how to fix it:

```bash
vivado-mcp doctor
```

| Problem | What to do |
|---|---|
| Vivado not found | Run `vivado-mcp doctor --fix D:/Xilinx/Vivado/2019.1` with the directory of your own Vivado version, then restart the assistant |
| No permission to write | If Vivado is in a protected directory such as `C:\Program Files`, run the command from an administrator terminal |
| Port 9999 is used by another program | Tell the assistant to start Vivado with `port=0`, and a free port is chosen automatically. Only if you want to connect to a Vivado you open yourself, run `vivado-mcp install --port 9998`, restart Vivado and have the assistant connect to port 9998 |
| The board isn't found when programming | Check that the board is powered, that the USB cable is in the JTAG port and that it isn't a charge-only cable. Make sure no other Vivado or Vitis is using the programmer. On Linux, also install the cable drivers that come with Vivado. If all of that is fine, click Auto Connect in the Vivado Hardware Manager. If the board doesn't show up there either, the problem is the driver or the cable |
| Vivado fails to start or times out | Look at the two log files named in the error. You can also open Vivado yourself and have the assistant connect in `attach` mode |

Startup logs are kept in `vivado-mcp/logs` under the system temp directory. Set `VIVADO_MCP_LOG_DIR` to use another location.

If that doesn't solve it, run the command below and paste the output into an [issue](https://github.com/mapleleavessssssss-wq/vivado-mcp/issues/new/choose). You can write in English.

```bash
vivado-mcp doctor --report
```

The report contains version details, the self-check results and the most recent startup logs. User names, host names and license server addresses are removed automatically. Project paths may still appear in the logs, so read it through before you post it.

## What it changes, and where your data goes

**Commands from the assistant run with your user permissions.** `run_tcl` can run any Tcl command, including ones that change or delete files. Treat them as you would commands you type yourself, and commit or back up important projects first.

The dedicated tools change the following:

| Action | What changes |
|---|---|
| Checking status, analyzing reports, checking constraints | Sources and constraints are left alone. Looking up critical warnings creates a `.vmcp` folder in the project directory, which is used to compare with the next result. You can add it to `.gitignore` |
| Running synthesis or implementation again | The previous results of that run are cleared first |
| Filling in constraints (`xdc_auto_fix`) | Only a preview by default. When you confirm, the original file is first saved as `.bak`. Only the latest copy is kept |
| Changing the waveform time range | The `.wcfg` file is rewritten, and unsaved display settings are lost |
| Programming the board | Only the FPGA is written. The design is lost at power-off, and flash memory isn't touched |
| Closing a session | Only a Vivado started by the assistant is closed. One that you opened yourself stays open |

**Your data:** vivado-mcp collects no usage data and only talks to Vivado on your computer. It goes online only to ask GitHub for the latest version number, at startup and when you run `doctor`. It sends nothing about your projects, version or system. To stay offline, set the environment variable `VIVADO_MCP_UPDATE_CHECK` to `0`. Separately, everything the tools return (logs, reports, paths, code excerpts) goes to your AI assistant, which sends it to the model service behind it. If a project is confidential, first check that the AI service you use is acceptable.

**Shared computers:** while the Vivado GUI is open, it listens on local port 9999 without a password. Other computers can't connect, but other users on the same machine can, and they can run commands as you. On a shared server, use `tcl` mode and run `vivado-mcp uninstall`.

## Upgrading and uninstalling

When a new version is out, the assistant tells you after opening Vivado, and `vivado-mcp doctor` shows it too, with the update command for the way you installed it. It never updates by itself. If GitHub can't be reached, everything else still works.

If you installed with pip, run these two commands, then restart Vivado and your AI assistant:

```bash
python -m pip install -U vivado-mcp
vivado-mcp doctor --fix
```

If you installed into a virtual environment, replace `python` with `~/vivado-mcp-env/bin/python` and `vivado-mcp` with `~/vivado-mcp-env/bin/vivado-mcp`.

To uninstall:

1. Run `vivado-mcp uninstall` to undo the change to the Vivado startup script. If you set up several versions of Vivado, run it once for each, with the path.
2. Delete the `vivado` entry from `~/.claude.json` and `~/.codex/config.toml`. The command above doesn't touch these files.
3. Run `python -m pip uninstall vivado-mcp`. If you used a virtual environment, just delete the `~/vivado-mcp-env` folder.

## Supported Vivado versions

| Version | Testing |
|---|---|
| 2019.1 | **Primary version.** In long-term use by the author, with all three modes and the full flow tested |
| 2018.3 | Some features confirmed by the community ([PR #1](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/1)) |
| 2022.2 | The GUI and XSim have been used by the community on Windows 10 ([Issue #2](https://github.com/mapleleavessssssss-wq/vivado-mcp/issues/2)). Not fully tested |
| 2025.1 and later | The new installation layout is recognized. Not yet tested on a real installation |
| Other versions | Expected to work, but not tested individually |

## Three ways to connect

| Mode | When to use it |
|---|---|
| `gui` (default) | You want to watch Vivado work. It uses an open Vivado if one is available to connect to, and otherwise starts a new one |
| `tcl` | You don't need the GUI, for example in batch runs or CI |
| `attach` | You only want to connect to a Vivado that you opened yourself. It never starts a new one. Run `vivado-mcp install` or `vivado-mcp doctor --fix` once beforehand |

## Less is more: just 32 tools

If one line of Tcl does the job, the assistant can write it and run it with `run_tcl`. The dedicated tools only cover what Tcl isn't good at: condensing long reports into a summary, explaining common errors (with causes and fixes for 19 Vivado message IDs), saying clearly when there isn't enough evidence for a conclusion, and running synthesis and implementation in the background.

| Purpose | Tools |
|---|---|
| Run Tcl | `run_tcl` `safe_tcl` |
| Manage sessions | `start_session` `stop_session` `list_sessions` |
| Design flow | `run_synthesis` `run_implementation` `get_run_progress` `generate_bitstream` `program_device` |
| Understand a project | `get_project_info` `get_next_suggestion` `get_pre_commit_summary` |
| Diagnose and check | `get_critical_warnings` `check_bitstream_readiness` `verify_io_placement_tool` `xdc_lint` `xdc_auto_fix` `verilog_compile_check` |
| Analyze reports | `get_timing_report` `get_cdc_report` `get_utilization_report` `get_io_report` |
| IP | `inspect_ip_params` `compare_xci` `get_ip_status` |
| Read files offline | `parse_xpr` `parse_bit_header` `parse_ltx` |
| Waveforms | `query_waveform` `set_wave_zoom` `set_wave_analog` |

There are also 11 workflow prompts and 5 [skills][skills]. They set out the steps and the completion criteria for tasks such as timing closure and CDC review. Everything works without them. The [tool reference][tools] has the full list.

- **Prompts** are for you to choose: in Claude Code, type `/` and pick one under `vivado`, such as `/vivado:debug_timing`.
- **Skills** are used by the assistant when they fit the task, once you have exported them. They have the same content as the matching prompts and are written in Chinese. Run `vivado-mcp skills export ~/.claude/skills` for Claude Code, or `vivado-mcp skills export ~/.agents/skills` for Codex.

If you use Claude Code, you can also set up [hooks][hooks] that check XDC and Verilog files when they are saved and ask for your approval before a bitstream is generated.

## Documentation

- [Tool reference][tools]: all tools, connection modes, workflow prompts, command line and architecture
- [Worked examples][examples]: a full conversation, from a failed implementation to programming the board
- [Claude Code hooks][hooks]: a configuration you can copy

These pages are only available in Chinese for now:

- [Diagnostics guide][diagnostics]: timing comparison, CDC, VCD waveforms and skills
- [IP debugging handbook][ip-debug]: PCIe GT pin mapping and XCI comparison
- [Changelog][changelog]

## Contributing

You don't need Vivado to run the tests:

```bash
python -m pip install -e ".[dev]"
pytest
ruff check src/ tests/
```

Please read the [contributing guide][contributing] (in Chinese) before you send a change.

## Contributors

Thank you to everyone who has sent code or reported a problem:

| Contributor | Contribution |
|---|---|
| [@czaozhiyuan](https://github.com/czaozhiyuan) | Support for Vivado 2018.x IP metadata that only has an IPDEF ([PR #1](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/1)) |
| [@Sapient610](https://github.com/Sapient610) | Migration to MCP Python SDK 2.x ([PR #3](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/3)) |
| [@lingshuncangqiong](https://github.com/lingshuncangqiong) | Better GUI startup logs ([PR #5](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/5)) |
| [@vishalhabib99](https://github.com/vishalhabib99) | Null accepted for optional tool parameters ([PR #7](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/7)) |
| [@SamZhu19921116](https://github.com/SamZhu19921116) | Reported that `launch_simulation` failed in GUI mode ([Issue #2](https://github.com/mapleleavessssssss-wq/vivado-mcp/issues/2)) |
| [@xieshirley](https://github.com/xieshirley) | Reported a GUI startup failure and ran comparison tests ([Issue #6](https://github.com/mapleleavessssssss-wq/vivado-mcp/issues/6)) |

## License

[Apache License 2.0][license]

[tools]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/docs/TOOLS.en.md
[examples]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/docs/EXAMPLES.en.md
[diagnostics]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/docs/DIAGNOSTICS_GUIDE.md
[hooks]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/docs/CLAUDE_CODE_HOOKS.en.md
[ip-debug]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/docs/IP_DEBUG_GUIDE.md
[skills]: https://github.com/mapleleavessssssss-wq/vivado-mcp/tree/main/skills
[changelog]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/CHANGELOG.md
[contributing]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/CONTRIBUTING.md
[license]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/LICENSE
