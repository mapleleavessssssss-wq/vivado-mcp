"""入口模块：支持子命令 + MCP server 启动。

用法：
    python -m vivado_mcp              # 启动 MCP server（stdio，供 AI 工具调用）
    python -m vivado_mcp serve         # 同上，显式
    python -m vivado_mcp install       # 注入 Vivado_init.tcl
    python -m vivado_mcp uninstall     # 从 Vivado_init.tcl 移除
    python -m vivado_mcp doctor        # 检查环境，加 --fix 自动设置
    python -m vivado_mcp version       # 显示版本
    vivado-mcp install --port 9998     # 使用自定义端口
"""

from __future__ import annotations

import argparse
import json
import sys

from vivado_mcp import __version__

_PATH_HELP = "Vivado 的版本目录或可执行文件，例如 D:/Xilinx/Vivado/2019.1。不写时自动查找。"


def _use_readable_output(stream) -> None:
    """避免输出中文时崩溃或变成一串问号。

    Windows 上输出被重定向（管道、文件、AI 助手调用）时用系统代码页。西文代码页写不出中文，
    换成 UTF-8；中文代码页保持不变，否则用户的终端会乱码。个别写不出的字符换成 ?。
    """
    if not hasattr(stream, "reconfigure"):
        return
    try:
        "中文".encode(stream.encoding or "ascii")
    except (UnicodeEncodeError, LookupError):
        stream.reconfigure(encoding="utf-8", errors="replace")
    else:
        stream.reconfigure(errors="replace")


def main() -> None:
    _use_readable_output(sys.stdout)
    _use_readable_output(sys.stderr)

    parser = argparse.ArgumentParser(
        prog="vivado-mcp",
        description="让 AI 助手直接操作本机的 Vivado。",
    )
    parser.add_argument(
        "-V", "--version", action="version", version=f"vivado-mcp {__version__}",
        help="显示版本号并退出。",
    )
    sub = parser.add_subparsers(dest="cmd", metavar="COMMAND")

    # doctor
    p_doctor = sub.add_parser(
        "doctor",
        help="检查 Vivado、启动脚本、连接端口和 AI 助手的配置。第一次使用请加 --fix。",
    )
    p_doctor.add_argument(
        "vivado_path",
        nargs="?",
        help=_PATH_HELP,
    )
    p_doctor.add_argument("--port", type=int, help="连接用的端口。不写时用已经安装的端口。")
    p_doctor.add_argument("--json", action="store_true", help="以 JSON 格式输出，供程序读取。")
    p_doctor.add_argument(
        "--report",
        action="store_true",
        help="输出可贴到 GitHub issue 的 Markdown 环境报告（已隐去用户名和主机名）。",
    )
    p_doctor.add_argument(
        "--fix",
        action="store_true",
        help="更新 Vivado 启动脚本，并补上缺少的客户端配置。修改前会备份。",
    )
    p_doctor.add_argument(
        "--client",
        choices=("all", "claude-code", "codex"),
        default="all",
        help="--fix 要配置哪个 AI 助手，默认两个都配置。",
    )

    # serve (默认)
    sub.add_parser(
        "serve",
        help="启动 MCP 服务。由 AI 助手自动运行，不需要手动执行。",
    )

    # install
    p_install = sub.add_parser(
        "install",
        help="修改 Vivado 的启动脚本，让 AI 能连上你手动打开的 Vivado。",
    )
    p_install.add_argument(
        "vivado_path",
        nargs="?",
        help=_PATH_HELP,
    )
    p_install.add_argument(
        "--port",
        type=int,
        help="连接用的端口。不写时沿用之前安装的端口，第一次安装用 9999。被占用时不会自动换。",
    )

    # uninstall
    p_uninstall = sub.add_parser(
        "uninstall",
        help="撤销 install 对 Vivado 启动脚本的改动。",
    )
    p_uninstall.add_argument(
        "vivado_path",
        nargs="?",
        help=_PATH_HELP,
    )

    # version
    sub.add_parser("version", help="显示版本号并退出。")

    # skills：本地资源读取/显式导出，不启动 Vivado 或 MCP 服务。
    p_skills = sub.add_parser("skills", help="查看或导出随包提供的 FPGA Skills。")
    skill_commands = p_skills.add_subparsers(dest="skills_cmd", required=True)
    p_skill_list = skill_commands.add_parser("list", help="列出 Skills 与对应 MCP Prompts。")
    p_skill_list.add_argument("--json", action="store_true", help="输出 JSON 列表。")
    p_skill_export = skill_commands.add_parser(
        "export", help="导出到指定目录，不会覆盖你改过的文件。"
    )
    p_skill_export.add_argument("destination", metavar="DEST", help="目标 Skills 目录。")
    p_skill_export.add_argument(
        "--skill", action="append", dest="skill_names", metavar="NAME",
        help="只导出指定 Skill，可重复；默认导出全部。",
    )

    args = parser.parse_args()

    # 无参数 或 "serve" → 启动 MCP server
    if args.cmd in (None, "serve"):
        if sys.stdin is not None and sys.stdin.isatty():
            print(
                "这个命令由 AI 助手自动启动，不需要手动运行。"
                "检查环境请运行 vivado-mcp doctor，按 Ctrl+C 退出。\n"
                "This command is started by your AI assistant. "
                "To check your setup, run: vivado-mcp doctor",
                file=sys.stderr,
            )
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
