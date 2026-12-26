import asyncio
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

from ms_harness.config import get_shell_max_output_chars
from ms_harness.tools.utils import ERROR_PREFIX, ToolError, save_full_output

IS_WIN = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")

PWSH_RUNNER = (
    "$ProgressPreference = 'SilentlyContinue'; "
    "$OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
    "try { [Console]::InputEncoding = [Console]::OutputEncoding = $OutputEncoding } catch {}; "
    "$__msh_c = $env:MSH_CMD; "
    "Remove-Item Env:MSH_CMD -ErrorAction SilentlyContinue; "
    ". ([ScriptBlock]::Create($__msh_c))"
)

BASH_RUNNER = '__msh_c=$MSH_CMD; unset MSH_CMD; eval -- "$__msh_c"'

_WIN_DOC = (
    "在当前工作区所在的 Windows 宿主机上执行 PowerShell 7 (pwsh) 命令。\n\n"
    "工作目录为当前工作区根目录；单次输出超限时头尾截断并将完整输出落盘至会话 shell_outputs/ 目录"
    "（可用 read 分页查阅）。常驻进程须以独立后台方式启动并立即返回（例如使用 Start-Process）。\n\n"
    "Args:\n"
    "    command (str): PowerShell 7 命令。\n"
    "    timeout (int, optional): 超时秒数，默认 30；超时将终止整棵子进程树。\n"
)

_LINUX_DOC = (
    "在当前工作区所在的 Linux 宿主机上执行 Bash 命令。\n\n"
    "工作目录为当前工作区根目录；单次输出超限时头尾截断并将完整输出落盘至会话 shell_outputs/ 目录"
    "（可用 read 分页查阅）。常驻进程须以独立后台方式启动并立即返回"
    "（例如使用 nohup ... > log 2>&1 & 并自行重定向标准输出，避免阻塞输出管道）。\n\n"
    "Args:\n"
    "    command (str): Bash 命令。\n"
    "    timeout (int, optional): 超时秒数，默认 30；超时将终止整棵子进程树。\n"
)

_UNSUPPORTED_DOC = (
    "在当前工作区所在的本机执行终端命令（当前平台暂不支持）。\n\n"
    "工作目录为当前工作区根目录；单次输出超限时头尾截断并将完整输出落盘至会话 shell_outputs/ 目录"
    "（可用 read 分页查阅）。\n\n"
    "Args:\n"
    "    command (str): 终端命令。\n"
    "    timeout (int, optional): 超时秒数，默认 30；超时将终止整棵子进程树。\n"
)

_SHELL_DOC = _WIN_DOC if IS_WIN else (_LINUX_DOC if IS_LINUX else _UNSUPPORTED_DOC)


def truncate_output(
    text: str,
    outputs_dir: Path | None = None,
    max_chars: int | None = None,
) -> str:
    if max_chars is None:
        max_chars = get_shell_max_output_chars()
    if len(text) <= max_chars:
        return text

    head_chars = max_chars // 2
    tail_chars = max_chars - head_chars
    omitted_chars = len(text) - max_chars

    saved_hint = ""
    if outputs_dir is not None:
        saved_path = save_full_output(text, outputs_dir)
        saved_hint = f"；完整输出已存至 {saved_path}（可用 read 分页查阅）"

    return (
        f"{text[:head_chars]}\n"
        f"... [已省略中间 {omitted_chars} 字符（上限 {max_chars}）{saved_hint}] ...\n"
        f"{text[-tail_chars:]}"
    )


def decode_bytes(data: bytes) -> str:
    if not data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        lines = []
        for raw_line in data.splitlines(keepends=True):
            try:
                lines.append(raw_line.decode("utf-8"))
            except UnicodeDecodeError:
                lines.append(raw_line.decode("gbk", errors="replace"))
        return "".join(lines)


def kill_process_tree(pid: int) -> None:
    if IS_WIN:
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except FileNotFoundError:
            pass
        return

    try:
        pgid = os.getpgid(pid)
    except ProcessLookupError:
        pgid = pid
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


async def exec_shell(
    command: str,
    workspace_dir: str,
    timeout: int = 30,
    outputs_dir: Path | None = None,
    max_chars: int | None = None,
) -> str:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["NO_COLOR"] = "1"

    if IS_WIN:
        pwsh_path = shutil.which("pwsh")
        if not pwsh_path:
            return ToolError(f"{ERROR_PREFIX}未在宿主机 PATH 中找到 pwsh (PowerShell 7)。")
        env["MSH_CMD"] = (
            command
            + "\nif (-not $?) { if ($LASTEXITCODE) { exit $LASTEXITCODE } else { exit 1 } }"
        )
        cmd = [
            pwsh_path,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy", "Bypass",
            "-OutputFormat", "Text",
            "-Command", PWSH_RUNNER,
        ]
        popen_kwargs: dict = {
            "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
        }
    elif IS_LINUX:
        bash_path = shutil.which("bash")
        if not bash_path:
            return ToolError(f"{ERROR_PREFIX}未在宿主机 PATH 中找到 bash。")
        env["MSH_CMD"] = command
        cmd = [bash_path, "-c", BASH_RUNNER]
        popen_kwargs = {"start_new_session": True}
    else:
        return ToolError(
            f"{ERROR_PREFIX}当前操作系统平台 '{sys.platform}' 不支持 shell 工具（仅支持 Windows 与 Linux）。"
        )

    proc = subprocess.Popen(
        cmd,
        cwd=workspace_dir,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        **popen_kwargs,
    )

    completed = False
    timed_out = False
    try:
        try:
            output_bytes, _ = await asyncio.to_thread(proc.communicate, timeout=timeout)
            completed = True
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_process_tree(proc.pid)
            output_bytes, _ = await asyncio.to_thread(proc.communicate)
            completed = True
    finally:
        # 被停止（CancelledError）或异常退出时连根杀掉进程树/进程组，绝不让命令在后台继续产生副作用
        if not completed or proc.poll() is None:
            kill_process_tree(proc.pid)

    output = await asyncio.to_thread(
        truncate_output,
        decode_bytes(output_bytes),
        outputs_dir=outputs_dir,
        max_chars=max_chars,
    )
    if timed_out:
        return ToolError(
            f"{ERROR_PREFIX}命令执行超时（{timeout} 秒），已终止进程树。\n"
            f"output:\n{output}"
        )

    report = (
        f"exit_code: {proc.returncode}\n"
        f"output:\n{output}"
    )
    return ToolError(report) if proc.returncode != 0 else report


def create_shell_tool(workspace_dir: str, outputs_dir: Path | None = None):
    async def shell(command: str, timeout: int = 30) -> str:
        return await exec_shell(command, workspace_dir, timeout, outputs_dir=outputs_dir)

    shell.__doc__ = _SHELL_DOC
    return shell
