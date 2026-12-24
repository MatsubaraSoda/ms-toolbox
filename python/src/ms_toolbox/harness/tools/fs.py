import os
import struct
import subprocess
from pathlib import Path

from PIL import UnidentifiedImageError

from ms_toolbox.harness.tools.bash import (
    active_containers,
    is_container_running,
    start_container,
)
from ms_toolbox.harness.tools.utils import (
    ToolError,
    ToolResult,
    encode_image_bytes,
    get_image_dimensions,
)

READ_MAX_LINES = 2000
READ_MAX_CHARS = 50000
# 非图片文件超过该体积时拒绝整体读入内存
READ_MAX_BYTES = 20 * 1024 * 1024
# 嗅探图片魔数所需的文件头长度
_HEADER_BYTES = 32
_CONTAINER_TIMEOUT = 30


def _too_large(path: str) -> RuntimeError:
    return RuntimeError(
        f"错误：文件 '{path}' 超过 {READ_MAX_BYTES // (1024 * 1024)}MB，read / edit 不支持整体读入。"
        "请改用终端命令按需分段查看或处理。"
    )


class HostFS:
    """宿主机文件系统后端：相对路径锚定 workspace_dir，不设人工路径越界栅栏"""

    def __init__(self, workspace_dir: str):
        self.workspace_dir = workspace_dir

    def _resolve(self, path: str) -> Path:
        base = Path(self.workspace_dir).expanduser() if self.workspace_dir else Path.cwd()
        return (base / Path(path).expanduser()).resolve()

    def read_bytes(self, path: str) -> bytes:
        p = self._resolve(path)
        if not p.exists():
            raise FileNotFoundError(f"错误：文件 '{path}' 不存在。")
        if p.is_dir():
            raise IsADirectoryError(f"错误：'{path}' 是目录而不是文件。")
        if not p.is_file():
            raise RuntimeError(f"错误：'{path}' 不是普通文件。")
        if p.stat().st_size > READ_MAX_BYTES:
            with p.open("rb") as f:
                if detect_image_mime(f.read(_HEADER_BYTES)) is None:
                    raise _too_large(path)
        return p.read_bytes()

    def write_bytes(self, path: str, data: bytes) -> None:
        p = self._resolve(path)
        if p.exists() and p.is_dir():
            raise IsADirectoryError(f"错误：'{path}' 是目录而不是文件。")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


class ContainerFS:
    """Docker 容器文件系统后端：所有读写均在隔离容器内部完成，相对路径锚定 /workspace"""

    def __init__(self, session_id: str, workspace_dir: str):
        self.session_id = session_id
        self.workspace_dir = workspace_dir
        self.container_name = f"msh-{session_id}"

    def _ensure_running(self) -> None:
        if not is_container_running(self.session_id):
            err = start_container(self.session_id, self.workspace_dir)
            if err:
                raise RuntimeError(err)
        else:
            active_containers.add(self.session_id)

    def _exec(self, path: str, script: str, action: str, data: bytes | None = None):
        env = os.environ.copy()
        env["MSH_PATH"] = path
        prelude = (
            'p=$MSH_PATH; unset MSH_PATH; '
            'case "$p" in "~") p="$HOME" ;; "~/"*) p="$HOME/${p#~/}" ;; esac; '
        )
        interactive = [] if data is None else ["-i"]
        stdin = {"stdin": subprocess.DEVNULL} if data is None else {"input": data}
        try:
            return subprocess.run(
                ["docker", "exec", *interactive, "-e", "MSH_PATH",
                 self.container_name, "sh", "-c", prelude + script],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=_CONTAINER_TIMEOUT,
                **stdin,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"错误：{action}文件 '{path}' 超时（{_CONTAINER_TIMEOUT} 秒）。") from None

    def read_bytes(self, path: str) -> bytes:
        self._ensure_running()
        check = (
            'if [ ! -e "$p" ]; then exit 44; fi; '
            'if [ -d "$p" ]; then exit 45; fi; '
            'if [ ! -f "$p" ]; then exit 46; fi; '
        )
        # 超限时只回传文件头，确认是图片后再整体读取
        limited = (
            f'if [ "$(stat -L -c %s "$p" 2>/dev/null || echo 0)" -gt {READ_MAX_BYTES} ]; '
            f'then head -c {_HEADER_BYTES} "$p"; exit 47; fi; '
        )
        res = self._exec(path, check + limited + 'cat -- "$p"', "读取")
        if res.returncode == 47:
            if detect_image_mime(res.stdout) is None:
                raise _too_large(path)
            res = self._exec(path, check + 'cat -- "$p"', "读取")
        if res.returncode == 46:
            raise RuntimeError(f"错误：'{path}' 不是普通文件。")
        if res.returncode == 44:
            raise FileNotFoundError(f"错误：文件 '{path}' 不存在。")
        if res.returncode == 45:
            raise IsADirectoryError(f"错误：'{path}' 是目录而不是文件。")
        if res.returncode != 0:
            err_msg = res.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"错误：读取文件 '{path}' 失败：{err_msg}")
        return res.stdout

    def write_bytes(self, path: str, data: bytes) -> None:
        self._ensure_running()
        script = (
            'if [ -d "$p" ]; then exit 45; fi; '
            'mkdir -p -- "$(dirname -- "$p")" && cat > "$p"'
        )
        res = self._exec(path, script, "写入", data=data)
        if res.returncode == 45:
            raise IsADirectoryError(f"错误：'{path}' 是目录而不是文件。")
        if res.returncode != 0:
            err_msg = res.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"错误：写入文件 '{path}' 失败：{err_msg}")


def _is_valid_bmp(data: bytes) -> bool:
    """校验 BMP DIB 文件头结构，防止以 'BM' 开头的普通英文纯文本被误判为图片"""
    if len(data) < 26:
        return False
    file_size, _, pixel_offset, dib_size = struct.unpack_from("<IIII", data, 2)
    if (file_size != 0 and file_size < 26) or pixel_offset < 14 + dib_size:
        return False
    if file_size != 0 and pixel_offset >= file_size:
        return False
    if dib_size == 12:
        planes, bpp = struct.unpack_from("<HH", data, 22)
    elif 40 <= dib_size <= 124 and len(data) >= 30:
        planes, bpp = struct.unpack_from("<HH", data, 26)
    else:
        return False
    return planes == 1 and bpp in (1, 4, 8, 16, 24, 32)


def detect_image_mime(data: bytes) -> str | None:
    """仅依据文件头二进制魔数识别支持的光栅图片格式（PNG/JPEG/GIF/WEBP/BMP）"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"BM") and _is_valid_bmp(data):
        return "image/bmp"
    return None


def create_fs_tools(
    fs: HostFS | ContainerFS,
    model_id: str = "",
    supports_image: bool = True,
) -> dict:
    def read(path: str, offset: int = 1, limit: int = 2000) -> ToolResult | str:
        """读取指定文件的内容（支持纯文本文件与 PNG/JPEG/GIF/WEBP/BMP 光栅图片）。

        优先使用本工具读取文件而非终端 cat/Get-Content 命令。SVG 文件始终作为纯文本代码读取。
        纯文本单次最多返回 2000 行或 50000 字符（先到为准），大文件请结合 offset 与 limit 分页续读。

        Args:
            path (str): 目标文件路径（相对路径或绝对路径）。
            offset (int, optional): 起始行号（从 1 开始计数），默认为 1。
            limit (int, optional): 单次最多读取的行数，默认为 2000。
        """
        if not path or not path.strip():
            return ToolError("错误：文件路径 path 不能为空。")

        try:
            raw_bytes = fs.read_bytes(path)
        except (FileNotFoundError, IsADirectoryError, RuntimeError, OSError) as e:
            return ToolError(e if str(e).startswith("错误：") else f"错误：{e}")

        mime_type = detect_image_mime(raw_bytes)
        if mime_type is not None:
            if not supports_image:
                try:
                    width, height = get_image_dimensions(raw_bytes)
                except (UnidentifiedImageError, OSError, ValueError):
                    return ToolError(f"错误：图片文件 '{path}' 已损坏或无法解析。")
                return (
                    f"提示：文件 '{path}' 是图片 ({mime_type}, {width}x{height})，"
                    f"但当前模型 '{model_id}' 不支持图像输入，已省略图像画面"
                    f"（tool image omitted: model does not support images）。"
                )

            try:
                data_url, width, height = encode_image_bytes(raw_bytes)
            except (UnidentifiedImageError, OSError, ValueError):
                return ToolError(f"错误：图片文件 '{path}' 已损坏或无法解析。")

            return ToolResult(
                result=f"已加载图片 '{path}' ({mime_type}, {width}x{height})，附在随后的用户消息中。",
                pending_user_content=[
                    {
                        "type": "image_url",
                        "image_url": {"url": data_url, "detail": "auto"},
                    }
                ],
            )

        if b"\x00" in raw_bytes[:8192]:
            return ToolError(
                f"错误：文件 '{path}' 为二进制文件，"
                "当前 read 仅支持纯文本文件与光栅图片（PNG/JPEG/GIF/WEBP/BMP）。"
            )

        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return ToolError(
                f"错误：文件 '{path}' 不是有效的 UTF-8 纯文本文件（或为不支持的二进制文件），"
                "当前 read 仅支持 UTF-8 文本与光栅图片（PNG/JPEG/GIF/WEBP/BMP）。"
            )

        if limit < 1:
            return ToolError("错误：limit 必须为正整数。")
        if offset < 1:
            offset = 1

        normalized = text.replace("\r\n", "\n")
        if normalized == "":
            if offset > 1:
                return ToolError(f"错误：offset={offset} 超出文件总行数（空文件，共 0 行）。")
            return ""

        lines = normalized.split("\n")
        if normalized.endswith("\n"):
            lines.pop()

        total_lines = len(lines)
        if offset > total_lines:
            return ToolError(f"错误：offset={offset} 超出文件总行数（共 {total_lines} 行）。")

        start_idx = offset - 1
        max_lines = min(limit, READ_MAX_LINES)
        end_bound = min(start_idx + max_lines, total_lines)

        first_line = lines[start_idx]
        if len(first_line) > READ_MAX_CHARS:
            preview = first_line[:READ_MAX_CHARS]
            next_hint = (
                f' 如需阅读下一行，请调用 read(path="{path}", offset={offset + 1})'
                if offset < total_lines
                else ""
            )
            return (
                f"{preview}\n\n"
                f"[第 {offset} 行单行长度 {len(first_line)} 字符，超出单次 {READ_MAX_CHARS} 字符上限，"
                f"仅展示该行前 {READ_MAX_CHARS} 字符（共 {total_lines} 行）。{next_hint}]"
            )

        out_lines: list[str] = []
        char_count = 0
        for idx in range(start_idx, end_bound):
            line = lines[idx]
            added = len(line) + (1 if out_lines else 0)
            if out_lines and char_count + added > READ_MAX_CHARS:
                break
            out_lines.append(line)
            char_count += added

        start_line = offset
        end_line = offset + len(out_lines) - 1
        output = "\n".join(out_lines)

        if end_line < total_lines:
            output += (
                f"\n\n[当前展示第 {start_line}-{end_line} 行（共 {total_lines} 行）。"
                f'如需继续阅读，请调用 read(path="{path}", offset={end_line + 1})]'
            )

        return output

    def write(path: str, content: str) -> str:
        """创建纯文本新文件或全量覆盖现有文件（自动创建父级目录，统一使用 UTF-8 编码与 LF 换行）。

        Args:
            path (str): 目标文件路径（相对路径或绝对路径）。
            content (str): 要写入文件的完整文本内容。
        """
        if not path or not path.strip():
            return ToolError("错误：文件路径 path 不能为空。")

        normalized = content.replace("\r\n", "\n")
        try:
            fs.write_bytes(path, normalized.encode("utf-8"))
        except (IsADirectoryError, RuntimeError, OSError) as e:
            return ToolError(e if str(e).startswith("错误：") else f"错误：{e}")
        return f"文件 '{path}' 写入成功。"

    def edit(path: str, old_str: str, new_str: str) -> str:
        """通过精确查找并唯一替换文本，对现有纯文本文件进行局部修改（自动保留原文件 CRLF/LF 换行风格）。

        Args:
            path (str): 要修改的目标文件路径（相对路径或绝对路径）。
            old_str (str): 要被替换的原始文本片段（请包含足够的上下文行，确保在文件中唯一命中 1 次）。
            new_str (str): 替换后的新文本片段。
        """
        if not path or not path.strip():
            return ToolError("错误：文件路径 path 不能为空。")
        if not old_str:
            return ToolError("错误：old_str 不能为空。")

        try:
            raw_bytes = fs.read_bytes(path)
        except (FileNotFoundError, IsADirectoryError, RuntimeError, OSError) as e:
            return ToolError(e if str(e).startswith("错误：") else f"错误：{e}")

        if b"\x00" in raw_bytes[:8192]:
            return ToolError(f"错误：文件 '{path}' 为二进制文件，无法使用 edit 修改。")

        try:
            raw_text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return ToolError(f"错误：文件 '{path}' 不是有效的 UTF-8 文本文件，无法使用 edit 修改。")

        line_ending = "\r\n" if b"\r\n" in raw_bytes else "\n"
        content = raw_text.replace("\r\n", "\n")
        norm_old = old_str.replace("\r\n", "\n")
        norm_new = new_str.replace("\r\n", "\n")

        count = content.count(norm_old)
        if count == 0:
            return ToolError("错误：未找到 old_str，请核对原文件内容后重写。")
        if count > 1:
            return ToolError(f"错误：old_str 在文件中命中了 {count} 次，无法确定修改位置。请补充前后上下文使其唯一后重写。")

        updated = content.replace(norm_old, norm_new, 1)
        if line_ending == "\r\n":
            updated = updated.replace("\n", "\r\n")

        try:
            fs.write_bytes(path, updated.encode("utf-8"))
        except (IsADirectoryError, RuntimeError, OSError) as e:
            return ToolError(e if str(e).startswith("错误：") else f"错误：{e}")

        return f"文件 '{path}' 修改成功。"

    return {
        "read": read,
        "write": write,
        "edit": edit,
    }