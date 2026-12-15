import os
import shutil
import subprocess

MAX_OUTPUT_CHARS = 10000

PRELUDE = (
    "$ProgressPreference = 'SilentlyContinue'; "
    "$OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
    "try { [Console]::InputEncoding = [Console]::OutputEncoding = $OutputEncoding } catch {}\n"
)


def truncate_output(text: str, max_chars: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= max_chars:
        return text

    head_chars = max_chars // 2
    tail_chars = max_chars - head_chars
    omitted_chars = len(text) - max_chars
    return (
        f"{text[:head_chars]}\n"
        f"... [中间已省略 {omitted_chars} 个字符，如需查看特定内容请使用 Select-String / Select-Object 等命令过滤] ...\n"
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
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError:
        pass


def exec_powershell(command: str, workspace_dir: str, timeout: int = 30) -> str:
    pwsh_path = shutil.which("pwsh")
    if not pwsh_path:
        return "error: 未在宿主机 PATH 中找到 pwsh (PowerShell 7)，请确认本机已安装 PowerShell 7。"

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["NO_COLOR"] = "1"

    cmd = [
        pwsh_path,
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy", "Bypass",
        "-OutputFormat", "Text",
        "-Command", PRELUDE + command,
    ]

    proc = subprocess.Popen(
        cmd,
        cwd=workspace_dir,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )

    try:
        stdout_bytes, stderr_bytes = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_process_tree(proc.pid)
        stdout_bytes, stderr_bytes = proc.communicate()
        stdout = truncate_output(decode_bytes(stdout_bytes))
        stderr = truncate_output(decode_bytes(stderr_bytes))
        return (
            f"error: 命令执行超时（超过 {timeout} 秒已被终止进程树）。"
            f"耗时较长的任务可调大 timeout。\n"
            f"stdout:\n{stdout}"
            f"stderr:\n{stderr}"
        )

    stdout = truncate_output(decode_bytes(stdout_bytes))
    stderr = truncate_output(decode_bytes(stderr_bytes))
    return (
        f"exit_code: {proc.returncode}\n"
        f"stdout:\n{stdout}"
        f"stderr:\n{stderr}"
    )


def create_powershell_tool(workspace_dir: str):
    def powershell(command: str, timeout: int = 30) -> str:
        """在当前工作区所在的 Windows 宿主机上执行 PowerShell 7 命令。

        Args:
            command (str): 要执行的 PowerShell 命令（工作目录已自动设为当前工作区根目录；如需启动 npm run dev 等长期常驻服务，请使用 Start-Process 在独立窗口中启动并立即返回）。
            timeout (int, optional): 超时时间（秒），默认为 30。耗时较长的任务可调大此值，超时后将自动终止整棵子进程树。
        """
        return exec_powershell(command, workspace_dir, timeout)

    return powershell
