from argparse import ArgumentParser, RawDescriptionHelpFormatter
import io
import sys

from ms_harness.config import get_harness_config

_HELP_EPILOG = """常用命令:
  msh --webui [PORT]        启动 Web UI（省略端口或为 0 时读取 config.yaml 的 port，默认 8000）
  msh --port <PORT>         兼容旧版 Web UI 端口参数（等价于 msh --webui <PORT>）
  msh --task <task.yaml>    以无头模式执行 YAML 任务，仅向 stdout 输出标准报文

说明:
  直接运行 msh（不带任何参数）会打印本帮助并退出（退出码 0），不会误启动 Web 服务。
  数据目录默认为用户配置目录下的 ms-harness/（可通过环境变量 MSH_HOME 覆盖）。
  完整无头模式说明见 harness/docs/headless.md。

退出码（--task）:
  0   正常完结或业务停顿（completed / max_steps / handoff / stopped）
  1   会话运行出错（status: error，标准报文仍输出到 stdout）
  2   命令行冲突、task.yaml / config.yaml 校验失败或启动前预检失败（错误信息输出到 stderr）

标准报文格式（与 subagent 工具完全同构）:
  session_id: <session_id>
  status: <completed|max_steps|handoff|stopped|error>

  <Markdown 正文（status 为 handoff 时正文内含独立一行 `next_session_id: <id>`）>

task.yaml 完整模板（仅允许以下 12 个顶层键，未知键将报 exit 2）:
  # session_id: ""                         # 留空新建；填已有 ID 则追问 / 续跑 / status_only 查询
  # status_only: false                     # true 时只读查询 session_id 当前状态（不启动会话）
  title: "示例任务"                        # 可选：会话标题（新建默认按时间戳生成）
  model: "google/gemini-4-hydrogen"        # 新建必填：任意 OpenRouter 模型 ID（不受 subagents.yaml 限制）
  provider: ""                             # 可选：锁定单一上游渠道 slug（留空自动路由）
  effort: "medium"                         # 可选：max / xhigh / high / medium / low / minimal / none（新建默认 medium）
  workspace_dir: "."                       # 可选：新建默认当前目录；相对路径按 resolve 解析且须存在
  tools:                                   # 可选：内置 5 原语（read / write / edit / shell / subagent），未知工具报 exit 2
    - read
    - write
    - edit
    - shell
  skills: []                               # 可选：会话级启用的 skills 名称列表（默认空）
  mcp: []                                  # 可选：按整组启用的 MCP Server 名称列表（来自 MSH_HOME/mcp.json）
  system_prompt: ""                        # 可选：系统提示词（新建默认空；唤醒省略或 null 则保持不变）
  prompt: |                                # 新建必填；已有会话留空可原地续跑（已完结/已交接则幂等返回原结论）
    请检查当前工作区并输出简要结论。
"""


def _ensure_utf8_stdio() -> None:
    """在非 UTF-8 的真实标准流（如旧版 Windows 控制台管道）上切换为 UTF-8，避免编码崩溃。"""
    for stream in (sys.stdout, sys.stderr):
        if (
            (stream is sys.__stdout__ or stream is sys.__stderr__)
            and isinstance(stream, io.TextIOWrapper)
            and (stream.encoding or "").lower().replace("-", "") != "utf8"
        ):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def _build_parser() -> ArgumentParser:
    parser = ArgumentParser(
        prog="msh",
        description="Harness (msh) — 本地 Web UI 与无头 Subagent 同构 CLI 入口",
        epilog=_HELP_EPILOG,
        formatter_class=RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--webui",
        nargs="?",
        const=0,
        type=int,
        metavar="PORT",
        help="启动 Web UI；省略 PORT 或传 0 时读取 config.yaml 中的 port（默认 8000）",
    )
    parser.add_argument(
        "--port",
        type=int,
        metavar="PORT",
        help="兼容保留：在指定端口启动 Web UI（等价于 --webui <PORT>）",
    )
    parser.add_argument(
        "--task",
        metavar="PATH",
        help="以无头模式执行 task.yaml（不能与 --webui 或 --port 同时使用）",
    )
    return parser


def _cli_error(message: str) -> None:
    print(f"错误：{message}", file=sys.stderr)
    raise SystemExit(2)


def run(argv: list[str] | None = None) -> None:
    if argv is None:
        _ensure_utf8_stdio()
    args_list = sys.argv[1:] if argv is None else list(argv)

    parser = _build_parser()
    if not args_list:
        print(parser.format_help(), end="")
        return

    args = parser.parse_args(args_list)

    if args.task is not None and (args.webui is not None or args.port is not None):
        _cli_error("--task 不能与 --webui 或 --port 同时使用。")

    if args.webui is not None and args.port is not None:
        _cli_error("--webui 与 --port 不能同时指定，请仅保留其一。")

    if args.task is not None:
        try:
            from ms_harness.headless import run_task_file

            exit_code = run_task_file(args.task)
        except RuntimeError as e:
            _cli_error(str(e).removeprefix("错误："))
        if exit_code:
            raise SystemExit(exit_code)
        return

    raw_port = args.port if args.port is not None else args.webui
    if raw_port < 0 or raw_port > 65535:
        _cli_error("端口号必须在 1..65535 之间（传 0 表示读取 config.yaml 中的默认端口）。")

    try:
        port = raw_port or get_harness_config()["port"]
    except RuntimeError as e:
        _cli_error(str(e).removeprefix("错误："))

    from ms_harness.webui import start_webui

    start_webui(port)


if __name__ == "__main__":
    run()
