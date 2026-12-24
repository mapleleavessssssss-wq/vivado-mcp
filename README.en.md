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

Once it is set up, ask for what you need in Claude Code, Codex or Cursor, in plain language. The assistant runs synthesis and implementation, analyzes timing, checks constraints and programs the board. When something fails, it explains the cause and suggests a fix.

> The tools return their results in Chinese. Your assistant reads them and answers in whatever language you use.

<p align="center">
  <img src="https://raw.githubusercontent.com/mapleleavessssssss-wq/vivado-mcp/main/docs/assets/demo.en.svg" width="860" alt="Demo: the assistant finds conflicting I/O standards in one bank, completes the constraints, reruns the flow and confirms that all three errors are gone">
</p>

<p align="center"><sub>Taken from a real debugging session, translated from Chinese. The full conversation is in <a href="https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/docs/EXAMPLES.en.md">Worked examples</a>.</sub></p>

## Installation

You need Windows or Linux, Python 3.10 or later, and Vivado installed on the same computer.

```bash
python -m pip install vivado-mcp
vivado-mcp doctor --fix
```

The second command finds your Vivado, adds a few lines to its startup script so that the assistant can connect to the GUI, and writes the configuration for Claude Code and Codex. It backs up each file before changing it. To undo the change to Vivado later, run `vivado-mcp uninstall`.

Then restart your AI assistant and tell it:

> Open the Vivado GUI and tell me its version.

If Vivado opens and the assistant reports the version, everything is working.

<details>
<summary>Using Cursor or another client (manual setup)</summary>

Cursor reads `.cursor/mcp.json` in your project, or `~/.cursor/mcp.json` in your home directory. Claude Code reads `~/.claude.json`. Add this under `mcpServers`:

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

[mcp_servers.vivado.env]
VIVADO_PATH = "D:/Xilinx/Vivado/2019.1/bin/vivado.bat"
```

- Change `VIVADO_PATH` to your own path. You can leave it out if Vivado is in its default location or its `bin` directory is already on your `PATH`.
- If you have several Python installations, replace `python` with the full path of the one that has vivado-mcp installed.
- To let the assistant connect to a Vivado window that you opened yourself, also run `vivado-mcp install` once.

</details>

<details>
<summary>Installing from source</summary>

```bash
git clone https://github.com/mapleleavessssssss-wq/vivado-mcp.git
cd vivado-mcp
python -m pip install -e ".[dev]"
```

</details>

## What it can do

| You can ask | What the assistant does |
|---|---|
| Implementation failed. What went wrong? | Finds the real error in the log and explains the cause and the fix |
| Timing doesn't meet. What should I change? | Lists the worst paths, works out whether the cause is clock skew, high fanout, a clock domain crossing, too much logic or unregistered I/O, and gives you the matching Tcl commands |
| Did this change improve timing? | Compares setup, hold and pulse width with a result you saved earlier |
| Is it safe to program the board? | Checks routing, timing and critical warnings, then answers ready, risky or blocked |
| Check this XDC file | Finds pin conflicts, missing I/O standards and missing clock periods, and can fill in the last two. Vivado doesn't need to be open |
| Did the handshake happen in this window? | Searches a VCD waveform for signal values, X/Z, and the moments when several signals meet a condition together |
| Analyze this timing report for me | Reads the `.rpt` file directly, without opening the project |
| I've just inherited this project. Where do I start? | Lists the part, top module, sources, IP and run status, and suggests the next step |

For anything not listed here, the assistant writes the Tcl itself. The [diagnostics guide][diagnostics] (in Chinese) covers the parameters for each case and has more examples.

## Why not just let the AI write Tcl?

Writing Tcl is only part of the job. The harder part is reading the results and deciding whether to go on. That is what vivado-mcp adds:

- **Reports are condensed first.** A report of several hundred lines becomes JSON or a short summary. This saves context and leaves less room for misreading.
- **Common errors come with answers.** The causes and fixes for 18 Vivado message IDs are built in.
- **It doesn't claim a pass without evidence.** If a report is incomplete or the design isn't routed yet, it says so.
- **It checks before generating a bitstream.** If there are critical warnings, it stops by default and leaves the decision to you.
- **Long jobs can run in the background.** You can carry on with the conversation during synthesis and implementation, and ask for progress at any time.
- **You can see why Vivado got stuck or exited.** Dialog titles, exit codes and the relevant logs are all reported.

## Three ways to connect

| Mode | When to use it |
|---|---|
| `gui` (default) | You want to watch Vivado work. It uses an open Vivado if one is available to connect to, and otherwise starts a new one |
| `tcl` | You don't need the GUI, for example in batch runs or CI |
| `attach` | You only want to connect to a Vivado that you opened yourself. It never starts a new one. Run `vivado-mcp install` once beforehand |

## Less is more: just 32 tools

If one line of Tcl does the job, the assistant can write it and run it with `run_tcl`, so there is no need to wrap it in another tool. What remains are the things Tcl isn't good at:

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

There are also 11 workflow prompts and 5 [skills][skills]. They set out the steps and the completion criteria for tasks such as timing closure, CDC review and ILA capture. See the [tool reference][tools] for details.

If you use Claude Code, you can also set up [hooks][hooks] that check XDC and Verilog files when they are saved and ask for your approval before a bitstream is generated.

## Troubleshooting

Start with the self-check. It changes nothing, and it tells you what is wrong and how to fix it:

```bash
vivado-mcp doctor
```

| Problem | What to do |
|---|---|
| Vivado not found | Set the `VIVADO_PATH` environment variable to the full path of `vivado.bat` (`vivado` on Linux) |
| No permission to write | If Vivado is in a protected directory such as `C:\Program Files`, run the command from an administrator terminal |
| Port 9999 is in use | Run `vivado-mcp install --port 9998`, then tell the assistant to use port 9998 |
| Vivado fails to start or times out | Look at the two log files named in the error. You can also open Vivado yourself and have the assistant connect in `attach` mode |

Startup logs are kept in `vivado-mcp/logs` under the system temp directory. Set `VIVADO_MCP_LOG_DIR` to use another location.

If that doesn't solve it, run the command below and paste the output into an [issue](https://github.com/mapleleavessssssss-wq/vivado-mcp/issues/new/choose). The form is in Chinese, but you can fill it in in English.

```bash
vivado-mcp doctor --report
```

The report contains version details, the self-check results and the most recent startup logs. User names, host names and license server addresses are removed automatically. Project paths may still appear in the logs, so read it through before you post it.

## Supported Vivado versions

| Version | Testing |
|---|---|
| 2019.1 | **Primary version.** In long-term use by the author, with all three modes and the full flow tested |
| 2018.3 | Some features confirmed by the community ([PR #1](https://github.com/mapleleavessssssss-wq/vivado-mcp/pull/1)) |
| 2022.2 | The GUI and XSim have been used by the community on Windows 10 ([Issue #2](https://github.com/mapleleavessssssss-wq/vivado-mcp/issues/2)). Not fully tested |
| 2025.1 and later | The new installation layout is recognized. Not yet tested on a real installation |
| Other versions | Expected to work, but not tested individually |

Commands from the assistant run with your user permissions, so treat them as you would commands you type yourself.

## Documentation

- [Tool reference][tools]: all tools, connection modes, workflow prompts, command line and architecture
- [Worked examples][examples]: a full conversation, from a failed implementation to programming the board
- [Claude Code hooks][hooks]: a configuration you can copy

These pages are only available in Chinese for now:

- [Diagnostics guide][diagnostics]: timing comparison, CDC, VCD waveforms and skills
- [IP debugging handbook][ip-debug]: PCIe GT pin mapping and XCI comparison
- [Changelog][changelog] · [Migrating from 0.1 to 0.2][migration] · [0.1.0 audit report][audit]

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
[migration]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/docs/MIGRATION_0.1_to_0.2.md
[audit]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/docs/AUDIT_REPORT.md
[contributing]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/CONTRIBUTING.md
[license]: https://github.com/mapleleavessssssss-wq/vivado-mcp/blob/main/LICENSE
