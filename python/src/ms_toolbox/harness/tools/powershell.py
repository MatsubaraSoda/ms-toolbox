import os
import shutil
import subprocess
from pathlib import Path

MAX_OUTPUT_CHARS = 10000

PRELUDE = (
    "$ProgressPreference = 'SilentlyContinue'; "
    "$OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
    "try { [Console]::InputEncoding = [Console]::OutputEncoding = $OutputEncoding } catch {}\n"
)


def save_full_output(text: str, outputs_dir: Path) -> Path:
    outputs_dir.mkdir(parents=True, exist_ok=True)
    max_seq = 0
    for p in outputs_dir.glob("*.txt"):
        if p.stem.isdigit():
            max_seq = max(max_seq, int(p.stem))
    out_file = outputs_dir / f"{max_seq + 1:05d}.txt"
    out_file.write_text(text, encoding="utf-8")
    return out_file.resolve()


def truncate_output(
    text: str,
    outputs_dir: Path | None = None,
    max_chars: int = MAX_OUTPUT_CHARS,
) -> str:
    if len(text) <= max_chars:
        return text

    head_chars = max_chars // 2
    tail_chars = max_chars - head_chars
    omitted_chars = len(text) - max_chars

    saved_hint = ""
    if outputs_dir is not None:
        saved_path = save_full_output(text, outputs_dir)
        saved_hint = f"；完整输出已保存至: {saved_path}"

    return (
        f"{text[:head_chars]}\n"
        f"... [中间已省略 {omitted_chars} 个字符（单次输出上限 {max_chars} 字符）{saved_hint}] ...\n"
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


def exec_powershell(
    command: str,
    workspace_dir: str,
    timeout: int = 30,
    outputs_dir: Path | None = None,
) -> str:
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
        stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )

    try:
        output_bytes, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_process_tree(proc.pid)
        output_bytes, _ = proc.communicate()
        output = truncate_output(decode_bytes(output_bytes), outputs_dir=outputs_dir)
        return (
            f"error: 命令执行超时（超过 {timeout} 秒已被终止进程树）。"
            f"耗时较长的任务可调大 timeout。\n"
            f"output:\n{output}"
        )

    output = truncate_output(decode_bytes(output_bytes), outputs_dir=outputs_dir)
    return (
        f"exit_code: {proc.returncode}\n"
        f"output:\n{output}"
    )


def create_powershell_tool(workspace_dir: str, outputs_dir: Path | None = None):
    def powershell(command: str, timeout: int = 30) -> str:
        """在当前工作区所在的 Windows 宿主机上执行 PowerShell 7 命令。

        Args:
            command (str): 要执行的 PowerShell 命令（工作目录已自动设为当前工作区根目录；如需启动 npm run dev 等长期常驻服务，请使用 Start-Process 在独立窗口中启动并立即返回）。
            timeout (int, optional): 超时时间（秒），默认为 30。耗时较长的任务可调大此值，超时后将自动终止整棵子进程树。
        """
        return exec_powershell(command, workspace_dir, timeout, outputs_dir=outputs_dir)

    return powershell
