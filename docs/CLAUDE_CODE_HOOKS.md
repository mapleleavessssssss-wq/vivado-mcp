# Claude Code Hook 配置

**简体中文** · [English](CLAUDE_CODE_HOOKS.en.md) · [← 返回 README](../README.md)

Hook 是 Claude Code 在特定时刻自动运行的命令。配置以后，保存约束或代码时会自动检查，生成比特流之前会先征求你的同意。这些都是可选的，不配置也不影响使用。

| Hook | 什么时候运行 | 作用 |
|---|---|---|
| `bitstream-guard` | 生成比特流之前 | 弹出确认框，提醒你先运行 `check_bitstream_readiness`。是否继续由你决定 |
| `xdc-lint` | 保存 `.xdc` 文件之后 | 检查引脚冲突、缺少电平标准、时钟缺少周期等问题 |
| `verilog-lint` | 保存 `.v` 或 `.sv` 文件之后 | 检查模块名与文件名是否一致、有没有 `endmodule`、括号是否配对 |
| `iverilog-check` | 保存 `.v` 或 `.sv` 文件之后 | 用 iverilog 或 verilator 检查语法和端口连接。没有安装时自动跳过 |
| `session-guard` | Claude 停止工作时 | 发现当前目录里有残留的 `vivado_pid*.str` 文件时，提醒你关闭 Vivado 会话。由 AI 启动的 Vivado 通常使用单独的工作目录，所以它主要对你手动打开的 Vivado 有用 |

## 配置方法

1. 把下面的内容写入你自己项目的 `.claude/settings.json`。
2. 用 Claude Code 打开这个项目。如果询问是否信任项目里的 Hook，选择信任。

用到的检查代码已经随 `pip install vivado-mcp` 装好，不需要额外的脚本。有两点要确认：

- 命令里的 `python` 必须是装了 vivado-mcp 的那个。装在虚拟环境里时，请换成它的完整路径。
- MCP 服务的名称必须是 `vivado`（`doctor --fix` 写的就是这个名称），否则 `bitstream-guard` 不会生效。它只拦截 `generate_bitstream` 工具，AI 用 `run_tcl` 直接生成比特流时不会询问。

<details>
<summary>展开 settings.json 的完整内容</summary>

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
            "command": "python -c \"import json; print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'ask', 'permissionDecisionReason': '烧板前确认已跑 check_bitstream_readiness 且结论为 READY(时序违例/未布线状态下生成的是无效比特流)'}}))\""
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
            "command": "python -c \"import sys,glob; sys.stderr.reconfigure(encoding='utf-8'); pids=glob.glob('vivado_pid*.str'); pids and (sys.stderr.write('[session-guard] 发现未清理的 Vivado session 痕迹: '+', '.join(pids)+'。建议用 mcp__vivado__stop_session 清理,或手动删除 .str 文件。'+chr(10)), sys.exit(2))\""
          }
        ]
      }
    ]
  }
}
```

</details>

## 修改和停用

- 自己修改命令时，请保持 `python -c` 写在一行里。在 Windows 的 cmd 中，换行会让命令出错，而且没有任何提示，看起来就像没有配置一样。
- 想停用某一个 Hook，从 `settings.json` 里删掉对应的那一项即可。
