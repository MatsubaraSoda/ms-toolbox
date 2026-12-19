import os
import subprocess
import uuid
from pathlib import Path

from ms_toolbox.harness.config import get_harness_config, get_shell_max_output_chars
from ms_toolbox.harness.tools.utils import save_full_output

# 记录本次进程启动过的容器（存 session_id），便于退出或删除会话时精准清理
active_containers: set[str] = set()

BASH_RUNNER = '__msh_c=$MSH_CMD; unset MSH_CMD; eval -- "$__msh_c"'


def save_container_output(container_name: str, filename: str, text: str) -> str | None:
    container_path = f"/tmp/bash_outputs/{filename}"
    cmd = [
        "docker", "exec", "-i",
        container_name,
        "sh", "-c", f"mkdir -p /tmp/bash_outputs && cat > {container_path}",
    ]
    res = subprocess.run(cmd, input=text.encode("utf-8"), capture_output=True)
    return container_path if res.returncode == 0 else None


def truncate_output(
    text: str,
    container_name: str | None = None,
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
        host_file = save_full_output(text, outputs_dir)
        if container_name:
            container_path = save_container_output(container_name, host_file.name, text)
            if container_path:
                saved_hint = f"；完整输出已保存至: {container_path}"

    return (
        f"{text[:head_chars]}\n"
        f"... [中间已省略 {omitted_chars} 个字符（单次输出上限 {max_chars} 字符）{saved_hint}] ...\n"
        f"{text[-tail_chars:]}"
    )


def is_container_running(session_id: str) -> bool:
    container_name = f"msh-{session_id}"
    cmd = ["docker", "inspect", "-f", "{{.State.Running}}", container_name]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    except FileNotFoundError:
        return False
    return result.returncode == 0 and result.stdout.strip() == "true"


def start_container(session_id: str, workspace_dir: str) -> str | None:
    if is_container_running(session_id):
        active_containers.add(session_id)
        return None

    cfg = get_harness_config()
    image = str(cfg.get("docker_image") or "").strip()
    if not image:
        return "error: 未配置 docker_image，请在 config.yaml 中填写 Docker 镜像名称。"

    container_name = f"msh-{session_id}"
    abs_workspace = Path(workspace_dir).resolve()
    volume_args = ["-v", f"{abs_workspace}:/workspace"]

    skills_dir = str(cfg.get("skills_dir") or "").strip()
    if skills_dir:
        skills_path = Path(skills_dir).expanduser()
        if not skills_path.is_dir():
            return (
                f"error: config.yaml 中配置的 skills_dir 目录不存在: '{skills_dir}'。"
                "这是宿主机配置问题，请停止重试并直接向用户汇报。"
            )
        abs_skills = skills_path.resolve()
        volume_args.extend(["-v", f"{abs_skills}:/skills"])

    cmd = [
        "docker", "run",
        "-d",
        "--rm",
        "--name", container_name,
        *volume_args,
        "-w", "/workspace",
        image,
        "sleep", "infinity",
    ]
    try:
        subprocess.run(["docker", "rm", "-f", container_name], capture_output=True)
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    except FileNotFoundError:
        return "error: 未找到 docker 命令，请确认本机已安装 Docker。"

    if result.returncode != 0:
        return (
            f"error: 启动 Docker 容器失败（请确认 Docker 服务已启动且镜像 '{image}' 有效）。\n"
            f"stderr:\n{result.stderr}"
        )

    active_containers.add(session_id)
    print(f"[Docker] 已启动容器: {container_name} ({image})")
    return None


def exec_in_container(
    session_id: str,
    command: str,
    timeout: int = 30,
    background: bool = False,
    outputs_dir: Path | None = None,
    max_chars: int | None = None,
) -> str:
    container_name = f"msh-{session_id}"
    env = os.environ.copy()
    env["MSH_CMD"] = command

    if background:
        log_path = f"/tmp/bg_{uuid.uuid4().hex[:6]}.log"
        bg_runner = f'(__msh_c=$MSH_CMD; unset MSH_CMD; eval -- "$__msh_c") > {log_path} 2>&1'
        cmd = [
            "docker", "exec", "-d",
            "-e", "MSH_CMD",
            container_name,
            "bash", "-c", bg_runner,
        ]
        subprocess.run(
            cmd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        return (
            f"命令已在后台启动。\n"
            f"log_path: {log_path}\n"
            f"提示: 可使用 `cat {log_path}` 查看运行日志。"
        )

    cmd = [
        "docker", "exec",
        "-e", "MSH_CMD",
        container_name,
        "timeout", str(timeout),
        "bash", "-c", BASH_RUNNER,
    ]
    result = subprocess.run(
        cmd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    raw_output = result.stdout.decode("utf-8", errors="replace")
    output = truncate_output(
        raw_output,
        container_name=container_name,
        outputs_dir=outputs_dir,
        max_chars=max_chars,
    )

    if result.returncode == 124:
        return (
            f"error: 命令执行超时（超过 {timeout} 秒已被终止）。"
            f"耗时任务可调大 timeout，常驻服务请设置 background=True。\n"
            f"output:\n{output}"
        )

    return (
        f"exit_code: {result.returncode}\n"
        f"output:\n{output}"
    )


def stop_container(session_id: str):
    if session_id not in active_containers:
        return

    container_name = f"msh-{session_id}"
    cmd = ["docker", "rm", "-f", container_name]
    try:
        subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    except FileNotFoundError:
        pass

    active_containers.discard(session_id)
    print(f"[Docker] 已销毁容器: {container_name}")


def stop_all_containers():
    for session_id in list(active_containers):
        stop_container(session_id)


def create_bash_tool(session_id: str, workspace_dir: str, outputs_dir: Path | None = None):
    def bash(command: str, timeout: int = 30, background: bool = False) -> str:
        """在当前会话专属的隔离 Linux Docker 容器中执行 Bash 命令。

        容器工作目录默认为 `/workspace`（挂载自当前工作区）。容器镜像的构建配方位于 `/etc/Dockerfile`，如需确认预装软件与工具链（如 TeXLive、RDKit、编译器等）可执行 `cat /etc/Dockerfile` 查看。
        性能提示：`/workspace` 为宿主机跨系统挂载目录，高频小文件 I/O 较慢。遇到编译构建、LaTeX 排版、高频 Git 操作或密集测试等 I/O 密集型任务时，建议仅将相关源码或工作文件复制到容器原生高速目录 `/tmp/...` 中运行（切勿盲目全量复制含 `.venv` / `node_modules` 的大目录），完成后再将最终产物或修改同步回 `/workspace`。

        Args:
            command (str): 要执行的 Bash 命令（例如 "ls -la" 或 "python3 main.py"）。
            timeout (int, optional): 超时时间（秒），默认为 30。耗时较长的任务（如安装依赖、编译）可调大此值。
            background (bool, optional): 是否在后台常驻运行，默认为 False。启动 Web 服务等不会主动退出的命令时设为 True。
        """
        if not is_container_running(session_id):
            err = start_container(session_id, workspace_dir)
            if err:
                return err
        else:
            active_containers.add(session_id)

        return exec_in_container(
            session_id,
            command,
            timeout,
            background,
            outputs_dir=outputs_dir,
        )

    return bash
