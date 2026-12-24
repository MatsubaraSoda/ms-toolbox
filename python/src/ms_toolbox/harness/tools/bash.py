import asyncio
import os
import subprocess
import uuid
from pathlib import Path

from ms_toolbox.harness.config import get_harness_config, get_shell_max_output_chars
from ms_toolbox.harness.tools.utils import ToolError, save_full_output

# 记录本次进程启动过的容器（存 session_id），便于退出或删除会话时精准清理
active_containers: set[str] = set()

BASH_RUNNER = '__msh_c=$MSH_CMD; unset MSH_CMD; eval -- "$__msh_c"'

# 按继承的 MSH_EXEC_ID 环境变量找出某次前台命令的全部后代进程（含另起进程组者）并强杀，不落任何 PID 文件。
# 扫三遍：兼顾扫描期间新 fork 的子进程，以及停止瞬间 docker exec 尚未真正拉起命令的情况
KILL_EXEC_SCRIPT = (
    'for _ in 1 2 3; do '
    'for p in /proc/[0-9]*; do '
    'if tr "\\0" "\\n" 2>/dev/null < "$p/environ" | grep -qxF "MSH_EXEC_ID=$1"; then '
    'kill -9 "${p#/proc/}" 2>/dev/null; fi; '
    'done; sleep 0.2; done'
)


def kill_exec_processes(container_name: str, exec_id: str) -> None:
    cmd = ["docker", "exec", container_name, "sh", "-c", KILL_EXEC_SCRIPT, "sh", exec_id]
    try:
        subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"[Docker] 清理容器内命令进程失败: {container_name}: {e}")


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


async def exec_in_container(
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
        result = await asyncio.to_thread(
            subprocess.run,
            cmd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        if result.returncode != 0:
            return ToolError(
                f"error: 后台命令启动失败（docker exec 返回码 {result.returncode}）。\n"
                f"output:\n{result.stdout.decode('utf-8', errors='replace')}"
            )
        return (
            f"命令已在后台启动。\n"
            f"log_path: {log_path}\n"
            f"提示: 可使用 `cat {log_path}` 查看运行日志。"
        )

    exec_id = uuid.uuid4().hex
    env["MSH_EXEC_ID"] = exec_id
    cmd = [
        "docker", "exec",
        "-e", "MSH_CMD",
        "-e", "MSH_EXEC_ID",
        container_name,
        "timeout", str(timeout),
        "bash", "-c", BASH_RUNNER,
    ]
    proc = subprocess.Popen(
        cmd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        stdout, _ = await asyncio.to_thread(proc.communicate)
    except asyncio.CancelledError:
        # 杀掉 docker 客户端并不会终止容器内进程，需另行清理
        proc.kill()
        await asyncio.to_thread(kill_exec_processes, container_name, exec_id)
        raise

    output = await asyncio.to_thread(
        truncate_output,
        stdout.decode("utf-8", errors="replace"),
        container_name=container_name,
        outputs_dir=outputs_dir,
        max_chars=max_chars,
    )

    if proc.returncode == 124:
        return ToolError(
            f"error: 命令执行超时（超过 {timeout} 秒已被终止）。"
            f"耗时任务可调大 timeout，常驻服务请设置 background=True。\n"
            f"output:\n{output}"
        )

    report = (
        f"exit_code: {proc.returncode}\n"
        f"output:\n{output}"
    )
    return ToolError(report) if proc.returncode != 0 else report


def needs_container_cleanup(
    session_id: str, old_tools: list[str], new_tools: list[str], workspace_changed: bool
) -> bool:
    """配置变更后旧容器是否需要销毁。不能只看 active_containers：服务重启后旧容器仍可能存活"""
    if workspace_changed:
        return True
    return "bash" not in new_tools and ("bash" in old_tools or session_id in active_containers)


def stop_container(session_id: str):
    """无条件 docker rm -f（容器可能由上一个服务进程启动）；不存在或无 docker 时静默"""
    container_name = f"msh-{session_id}"
    cmd = ["docker", "rm", "-f", container_name]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
        )
    except FileNotFoundError:
        pass
    except (OSError, subprocess.TimeoutExpired) as e:
        # 保留在 active_containers 中，退出时再试一次
        print(f"[Docker] 销毁容器失败: {container_name}: {e}")
        return
    else:
        if result.returncode == 0 and result.stdout.strip():
            print(f"[Docker] 已销毁容器: {container_name}")

    active_containers.discard(session_id)


def stop_all_containers():
    for session_id in list(active_containers):
        stop_container(session_id)


def create_bash_tool(session_id: str, workspace_dir: str, outputs_dir: Path | None = None):
    async def bash(command: str, timeout: int = 30, background: bool = False) -> str:
        """在当前会话专属的隔离 Linux Docker 容器中执行 Bash 命令。

        容器工作目录默认为 `/workspace`（挂载自当前工作区）。容器镜像的构建配方位于 `/etc/Dockerfile`，如需确认预装软件与工具链（如 TeXLive、RDKit、编译器等）可执行 `cat /etc/Dockerfile` 查看。
        性能提示：`/workspace` 为宿主机跨系统挂载目录，高频小文件 I/O 较慢。遇到编译构建、LaTeX 排版、高频 Git 操作或密集测试等 I/O 密集型任务时，建议仅将相关源码或工作文件复制到容器原生高速目录 `/tmp/...` 中运行（切勿盲目全量复制含 `.venv` / `node_modules` 的大目录），完成后再将最终产物或修改同步回 `/workspace`。

        Args:
            command (str): 要执行的 Bash 命令（例如 "ls -la" 或 "python3 main.py"）。
            timeout (int, optional): 超时时间（秒），默认为 30。耗时较长的任务（如安装依赖、编译）可调大此值。
            background (bool, optional): 是否在后台常驻运行，默认为 False。启动 Web 服务等不会主动退出的命令时设为 True。
        """
        def ensure_container() -> str | None:
            if is_container_running(session_id):
                active_containers.add(session_id)
                return None
            return start_container(session_id, workspace_dir)

        if err := await asyncio.to_thread(ensure_container):
            return ToolError(err)

        return await exec_in_container(
            session_id,
            command,
            timeout,
            background,
            outputs_dir=outputs_dir,
        )

    return bash
