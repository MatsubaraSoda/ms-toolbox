import json
import os
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from ms_toolbox.config import get_config

# 仅针对 Windows 11 + Conda 环境
WORKER_SCRIPT = Path(__file__).resolve().with_name("tipo_worker.py")


@dataclass
class TipoRequest:
    tags: str
    nl_prompt: str = ""
    black_list: str = ""
    output_format: str = "Both, tag first (recommend)"
    target_length: str = "long"
    temp: float = 0.5
    top_p: float = 0.95
    min_p: float = 0.05
    top_k: int = 60
    seed: int = 20090220
    escape_brackets: bool = False


def _get_worker_env(python_exe: Path) -> dict[str, str]:
    """补齐 Windows Conda 环境必要的 PATH 与编码环境变量"""
    env_dir = python_exe.parent
    extra_paths = [
        str(env_dir),
        str(env_dir / "Library" / "bin"),
        str(env_dir / "Library" / "mingw-w64" / "bin"),
        str(env_dir / "Scripts"),
    ]
    return {
        **os.environ,
        "PATH": ";".join(extra_paths) + ";" + os.environ.get("PATH", ""),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    }


def tag2nl(request: list[TipoRequest]) -> list[str]:
    python_exe = Path(get_config()["tag"]["tipo_worker_python_exe"])
    env = _get_worker_env(python_exe)

    # 约定 JSONL 作为 runner 与 worker 之间的数据交换格式
    payload = "\n".join(json.dumps(asdict(item), ensure_ascii=False) for item in request) + "\n"

    result = subprocess.run(
        [str(python_exe), str(WORKER_SCRIPT)],
        input=payload,
        capture_output=True,    # 捕获标准输出和标准错误，不在终端中打印。
        text=True,              # 自动把 stdout/stderr 转成字符串，不手动 decode
        encoding="utf-8",       # 指定编码
        errors="replace",       # 解码出错时自动替换，不报错
        env=env,
        check=True,             # 替代 returncode
    )

    return [
        json.loads(line)["prompt"]
        for line in result.stdout.splitlines()
        if line.strip()
    ]
