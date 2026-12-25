# Claude Code hooks

[简体中文](CLAUDE_CODE_HOOKS.md) · **English** · [← Back to README](../README.en.md)

Hooks are commands that Claude Code runs automatically at certain moments. With these in place, constraints and source files are checked when they are saved, and you are asked for approval before a bitstream is generated. They are optional. Everything else works without them.

| Hook | When it runs | What it does |
|---|---|---|
| `bitstream-guard` | Before a bitstream is generated | Opens a confirmation prompt that reminds you to run `check_bitstream_readiness` first. You decide whether to continue |
| `xdc-lint` | After an `.xdc` file is saved | Checks for pin conflicts, missing I/O standards, clocks without a period and similar problems |
| `verilog-lint` | After a `.v` or `.sv` file is saved | Checks that the module name matches the file name, that `endmodule` is present and that brackets are balanced |
| `iverilog-check` | After a `.v` or `.sv` file is saved | Checks syntax and port connections with iverilog or verilator. Skipped if neither is installed |
| `session-guard` | When Claude stops working | Reminds you to close Vivado sessions if `vivado_pid*.str` files are left in the current directory. A Vivado started by the assistant normally has its own working directory, so this mainly helps with ones you opened yourself |

## Setup

1. Put the content below into `.claude/settings.json` in your own project.
2. Open the project in Claude Code. If it asks whether you trust the hooks in the project, choose to trust them.

The code for the checks is installed with `pip install vivado-mcp`, so no extra scripts are needed. The check results are in Chinese. Two things to confirm:

- The `python` in the commands must be the one that has vivado-mcp installed. If you used a virtual environment, replace it with the full path.
- The MCP server must be named `vivado` (the name that `doctor --fix` uses), or `bitstream-guard` has no effect. It only covers the `generate_bitstream` tool. It doesn't ask when the assistant generates a bitstream through `run_tcl`.

<details>
<summary>Show the full settings.json</summary>

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "mcp__vivado__generate_bitstream",
        "hooks": [
          {
            "type": "command",
            "statusMessage": "bitstream-guard",
            "command": "python -c \"import json; print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'ask', 'permissionDecisionReason': 'Run check_bitstream_readiness first and make sure it returns READY. A bitstream from an unrouted or failing design is not usable.'}}))\""
          }
        ]
      }
    ],
    "PostToolUse": [
      {
        "matcher": "Write|Edit",
        "hooks": [
          {
            "type": "command",
            "statusMessage": "xdc-lint",
            "command": "python -c \"import json,sys; sys.stderr.reconfigure(encoding='utf-8'); d=json.load(sys.stdin); fp=d.get('tool_input',{}).get('file_path') or d.get('tool_response',{}).get('filePath') or ''; fp.lower().endswith('.xdc') or sys.exit(0); from vivado_mcp.analysis.xdc_linter import lint_xdc_files, format_lint_report; r=lint_xdc_files([fp]); r.issues and (sys.stderr.write('[xdc-lint hook] '+format_lint_report(r)+chr(10)), sys.exit(2))\""
          },
          {
            "type": "command",
            "statusMessage": "verilog-lint",
            "command": "python -c \"import json,sys; sys.stderr.reconfigure(encoding='utf-8'); d=json.load(sys.stdin); fp=d.get('tool_input',{}).get('file_path') or d.get('tool_response',{}).get('filePath') or ''; fp.lower().endswith(('.v','.sv')) or sys.exit(0); from vivado_mcp.analysis.verilog_quick_check import quick_check_verilog, format_report; t=format_report(quick_check_verilog(fp)); t and (sys.stderr.write('[verilog-lint hook] '+t+chr(10)), sys.exit(2))\""
          },
          {
            "type": "command",
            "statusMessage": "iverilog-check",
            "command": "python -c \"import json,sys; sys.stderr.reconfigure(encoding='utf-8'); d=json.load(sys.stdin); fp=d.get('tool_input',{}).get('file_path') or d.get('tool_response',{}).get('filePath') or ''; fp.lower().endswith(('.v','.sv')) or sys.exit(0); from vivado_mcp.analysis.verilog_compile_check import compile_check, format_compile_report; r=compile_check([fp], tool='auto', timeout=15.0); r.tool_available or sys.exit(0); r.errors and (sys.stderr.write('[iverilog-check hook] '+format_compile_report(r)+chr(10)), sys.exit(2))\""
          }
        ]
      }
    ],
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "statusMessage": "session-guard",
            "command": "python -c \"import sys,glob; sys.stderr.reconfigure(encoding='utf-8'); pids=glob.glob('vivado_pid*.str'); pids and (sys.stderr.write('[session-guard] Vivado session files were left behind: '+', '.join(pids)+'. Close the session with mcp__vivado__stop_session, or delete the .str files.'+chr(10)), sys.exit(2))\""
          }
        ]
      }
    ]
  }
}
```

</details>

## Changing or turning off a hook

- If you edit a command, keep the `python -c` code on a single line. In the Windows command prompt a line break makes the command fail without any message, as if the hook were not there.
- To turn off a hook, delete its entry from `settings.json`.
