"""入口模块：支持子命令 + MCP server 启动。

用法：
    python -m vivado_mcp              # 启动 MCP server（stdio，供 AI 工具调用）
    python -m vivado_mcp serve         # 同上，显式
    python -m vivado_mcp install       # 注入 Vivado_init.tcl
    python -m vivado_mcp uninstall     # 从 Vivado_init.tcl 移除
    python -m vivado_mcp doctor        # 只读环境诊断
    python -m vivado_mcp version       # 显示版本
    vivado-mcp install --port 9998     # 使用自定义端口
"""

from __future__ import annotations

import argparse
import json
import sys

from vivado_mcp import __version__


def main() -> None:
    # Windows 上输出被重定向（管道、文件、AI 助手调用）时用系统代码页，GBK 没有 ✓ 和 ⚠，
    # cp1252 没有中文。写不出的字符换成 ?，不能让命令做到一半崩溃。
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    parser = argparse.ArgumentParser(
        prog="vivado-mcp",
        description="Vivado MCP Server — AI 驱动的 FPGA 开发助手。",
    )
    sub = parser.add_subparsers(dest="cmd", metavar="COMMAND")

    # serve (默认)
    sub.add_parser(
        "serve",
        help="启动 MCP server（stdio 传输，供 Claude Code 等 AI 工具调用）。",
    )

    # install
    p_install = sub.add_parser(
        "install",
        help="注入 Vivado_init.tcl，让 Vivado GUI 启动时自动开启 TCP server。",
    )
    p_install.add_argument(
        "vivado_path",
        nargs="?",
        help="Vivado 可执行文件路径（可选，留空则自动检测）。",
    )
    p_install.add_argument(
        "--port",
        type=int,
        default=9999,
        help="监听端口（默认 9999；server 只绑定该端口，被占即退出不滑动）。",
    )

    # uninstall
    p_uninstall = sub.add_parser(
        "uninstall",
        help="从 Vivado_init.tcl 移除 vivado-mcp 注入。",
    )
    p_uninstall.add_argument(
        "vivado_path",
        nargs="?",
        help="Vivado 可执行文件路径（可选）。",
    )

    # version
    sub.add_parser("version", help="显示版本号并退出。")

    # skills：本地资源读取/显式导出，不启动 Vivado 或 MCP 服务。
    p_skills = sub.add_parser("skills", help="查看或导出随包提供的 FPGA Skills。")
    skill_commands = p_skills.add_subparsers(dest="skills_cmd", required=True)
    p_skill_list = skill_commands.add_parser("list", help="列出 Skills 与对应 MCP Prompts。")
    p_skill_list.add_argument("--json", action="store_true", help="输出 JSON 列表。")
    p_skill_export = skill_commands.add_parser("export", help="导出到显式目录，冲突不覆盖。")
    p_skill_export.add_argument("destination", metavar="DEST", help="目标 Skills 目录。")
    p_skill_export.add_argument(
        "--skill", action="append", dest="skill_names", metavar="NAME",
        help="只导出指定 Skill，可重复；默认导出全部。",
    )

    # doctor
    p_doctor = sub.add_parser(
        "doctor",
        help="诊断 Vivado、init Tcl、协议端口和 MCP 客户端配置。",
    )
    p_doctor.add_argument(
        "vivado_path",
        nargs="?",
        help="Vivado 可执行文件路径（可选，留空则自动检测）。",
    )
    p_doctor.add_argument("--port", type=int, default=9999, help="检查的 TCP 端口（默认 9999）。")
    p_doctor.add_argument("--json", action="store_true", help="输出稳定 JSON 结构。")
    p_doctor.add_argument(
        "--report",
        action="store_true",
        help="输出可贴到 GitHub issue 的 Markdown 环境报告（已隐去用户名和主机名）。",
    )
    p_doctor.add_argument(
        "--fix",
        action="store_true",
        help="仅修复安全项：复用 install，并备份后原子写入缺失的客户端配置。",
    )
    p_doctor.add_argument(
        "--client",
        choices=("all", "claude-code", "codex"),
        default="all",
        help="--fix 要配置的 MCP 客户端（默认 all）。",
    )

    args = parser.parse_args()

    # 无参数 或 "serve" → 启动 MCP server
    if args.cmd in (None, "serve"):
        from vivado_mcp.server import mcp

        mcp.run(transport="stdio")
        return

    if args.cmd == "version":
        print(f"vivado-mcp {__version__}")
        return

    if args.cmd == "skills":
        from vivado_mcp.workflows import export_workflows, list_workflows

        try:
            if args.skills_cmd == "list":
                entries = list_workflows()
                if args.json:
                    print(json.dumps(entries, ensure_ascii=False, indent=2))
                else:
                    for entry in entries:
                        print(f"{entry['name']} -> {entry['prompt']}\n  {entry['description']}")
            else:
                result = export_workflows(args.destination, args.skill_names)
                print(f"导出目录: {result['destination']}")
                for name in result["exported"]:
                    print(f"已导出: {name}")
                for name in result["skipped"]:
                    print(f"已存在且相同，跳过: {name}")
        except (OSError, ValueError) as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            sys.exit(2)
        return

    if args.cmd == "doctor":
        from vivado_mcp.doctor import format_report, run_doctor

        if args.report and (args.fix or args.json):
            p_doctor.error("--report 只读且只输出 Markdown，不能和 --fix 或 --json 一起用")
        try:
            report = run_doctor(
                vivado_path=args.vivado_path,
                port=args.port,
                fix=args.fix,
                client=args.client,
            )
        except ValueError as e:
            print(f"[ERROR] {e}", file=sys.stderr)
            sys.exit(2)
        if args.report:
            from vivado_mcp.issue_report import build_issue_report

            print(build_issue_report(report))
            print("提示: 日志里可能还有工程路径或 IP 名称，发出去之前请看一眼。", file=sys.stderr)
            return  # 生成成功就是 0；环境有没有问题写在报告里
        print(format_report(report, as_json=args.json))
        if report.exit_code:
            sys.exit(report.exit_code)
        return

    if args.cmd == "install":
        from vivado_mcp.install import install

        try:
            install(vivado_path=args.vivado_path, port=args.port)
        except (FileNotFoundError, PermissionError, OSError) as e:
            print(f"[ERROR] {e}", file=sys.stderr)
            sys.exit(1)
        except ValueError as e:
            print(f"[ERROR] {e}", file=sys.stderr)
            sys.exit(2)
        return

    if args.cmd == "uninstall":
        from vivado_mcp.install import uninstall

        try:
            uninstall(vivado_path=args.vivado_path)
        except (FileNotFoundError, PermissionError, OSError) as e:
            print(f"[ERROR] {e}", file=sys.stderr)
            sys.exit(1)
        return


if __name__ == "__main__":
    main()
