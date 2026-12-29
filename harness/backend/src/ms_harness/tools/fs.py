from pathlib import Path

from PIL import UnidentifiedImageError

from ms_harness.tools.media import (
    DEFAULT_MODALITIES,
    MAX_FILE_BYTES,
    detect_image_mime,
    detect_media,
    encode_audio_block,
    encode_image_bytes,
    encode_pdf_block,
    encode_video_block,
    format_file_size,
    format_pdf_page_desc,
    get_image_dimensions,
    inspect_pdf_pages,
    slice_pdf_bytes,
)
from ms_harness.tools.utils import ToolError, ToolResult

READ_MAX_LINES = 2000
READ_MAX_CHARS = 50000
# 单文件统一体积上限（与 media.MAX_FILE_BYTES 同源，所有模态均不再豁免超限读入）
READ_MAX_BYTES = MAX_FILE_BYTES


def _too_large(path: str) -> RuntimeError:
    return RuntimeError(
        f"错误：文件 '{path}' 超过 {READ_MAX_BYTES // (1024 * 1024)}MB 上限，"
        "read/edit 不支持整体读入；请改用终端工具分段处理。"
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
            raise _too_large(path)
        return p.read_bytes()

    def write_bytes(self, path: str, data: bytes) -> None:
        p = self._resolve(path)
        if p.exists() and p.is_dir():
            raise IsADirectoryError(f"错误：'{path}' 是目录而不是文件。")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


def create_fs_tools(
    fs: HostFS,
    model_id: str = "",
    modalities: set[str] | frozenset[str] | None = None,
) -> dict:
    active_modalities = DEFAULT_MODALITIES if modalities is None else frozenset(modalities)

    def read(path: str, offset: int = 1, limit: int = 2000, pages: str = "") -> ToolResult | str:
        """读取文件内容（支持 UTF-8 文本、光栅图片、PDF、音频与视频，单文件上限 20MB）。

        SVG 按纯文本读取。文本单次上限 2000 行或 50000 字符（先到为准），大文件用 offset/limit 分页续读。
        PDF 10 页以内可省略 pages 直读，超过 10 页须传入 pages（1-indexed，如 "1-10" 或 "1-5,8"，单次最多 20 页）。

        Args:
            path (str): 文件路径（相对或绝对路径）。
            offset (int, optional): 起始行号（1-indexed，仅适用于文本文件），默认 1。
            limit (int, optional): 最大读取行数（仅适用于文本文件），默认 2000。
            pages (str, optional): PDF 页码或范围（1-indexed，仅适用于 PDF，如 "5"、"1-10"、"1-5,8"，单次最多 20 页）。
        """
        if not path or not path.strip():
            return ToolError("错误：文件路径 path 不能为空。")

        try:
            raw_bytes = fs.read_bytes(path)
        except (FileNotFoundError, IsADirectoryError, RuntimeError, OSError) as e:
            return ToolError(e if str(e).startswith("错误：") else f"错误：{e}")

        pages_str = pages.strip() if isinstance(pages, str) else (str(pages).strip() if pages is not None else "")
        info = detect_media(raw_bytes, filename=path)

        if pages_str and (info is None or info.modality != "file"):
            return ToolError("错误：pages 参数仅适用于 PDF 文件；文本文件请使用 offset 与 limit 分页。")

        if info is None:
            if b"\x00" in raw_bytes[:8192]:
                return ToolError(
                    f"错误：文件 '{path}' 为不支持的二进制文件；"
                    "read 支持 UTF-8 文本、PNG/JPEG/GIF/WEBP/BMP 图片、PDF、主流音频与视频。"
                )
            return ToolError(
                f"错误：文件 '{path}' 不是有效的 UTF-8 文本；"
                "read 支持 UTF-8 文本、PNG/JPEG/GIF/WEBP/BMP 图片、PDF、主流音频与视频。"
            )

        if info.modality == "image":
            if "image" not in active_modalities:
                try:
                    width, height = get_image_dimensions(raw_bytes)
                except (UnidentifiedImageError, OSError, ValueError):
                    return ToolError(f"错误：图片文件 '{path}' 已损坏或无法解析。")
                return (
                    f"[图片已省略：'{path}' ({info.mime_type}, {width}x{height})，"
                    f"当前模型 '{model_id}' 不支持图像输入]"
                )

            try:
                data_url, width, height = encode_image_bytes(raw_bytes)
            except (UnidentifiedImageError, OSError, ValueError):
                return ToolError(f"错误：图片文件 '{path}' 已损坏或无法解析。")

            return ToolResult(
                result=f"已加载图片 '{path}' ({info.mime_type}, {width}x{height})，图像内容附于本轮工具回执后的附件消息中。",
                pending_user_content=[
                    {"type": "text", "text": f"[附件: {path} ({info.mime_type}, {width}x{height})]"},
                    {
                        "type": "image_url",
                        "image_url": {"url": data_url, "detail": "auto"},
                    },
                ],
            )

        if info.modality == "file":
            if "file" not in active_modalities:
                try:
                    total_pages = inspect_pdf_pages(raw_bytes)
                except ValueError as e:
                    return ToolError(f"错误：{e}")
                page_desc = f"共 {total_pages} 页"
                return (
                    f"[PDF已省略：'{path}' (application/pdf, {page_desc})，"
                    f"当前模型 '{model_id}' 不支持文件输入]"
                )

            try:
                pdf_bytes, total_pages, selected_pages = slice_pdf_bytes(raw_bytes, pages_str)
            except ValueError as e:
                return ToolError(f"错误：{e}")

            page_desc = format_pdf_page_desc(selected_pages, total_pages)
            filename = Path(path).name or "document.pdf"
            return ToolResult(
                result=f"已加载 PDF '{path}' (application/pdf, {page_desc})，文件内容附于本轮工具回执后的附件消息中。",
                pending_user_content=[
                    {"type": "text", "text": f"[附件: {path} (application/pdf, {page_desc})]"},
                    encode_pdf_block(pdf_bytes, filename),
                ],
            )

        if info.modality == "audio":
            size_desc = format_file_size(len(raw_bytes))
            if "audio" not in active_modalities:
                return (
                    f"[音频已省略：'{path}' ({info.mime_type}, {size_desc})，"
                    f"当前模型 '{model_id}' 不支持音频输入]"
                )
            return ToolResult(
                result=f"已加载音频 '{path}' ({info.mime_type}, {size_desc})，音频内容附于本轮工具回执后的附件消息中。",
                pending_user_content=[
                    {"type": "text", "text": f"[附件: {path} ({info.mime_type}, {size_desc})]"},
                    encode_audio_block(raw_bytes, info.audio_format),
                ],
            )

        if info.modality == "video":
            size_desc = format_file_size(len(raw_bytes))
            if "video" not in active_modalities:
                return (
                    f"[视频已省略：'{path}' ({info.mime_type}, {size_desc})，"
                    f"当前模型 '{model_id}' 不支持视频输入]"
                )
            return ToolResult(
                result=f"已加载视频 '{path}' ({info.mime_type}, {size_desc})，视频内容附于本轮工具回执后的附件消息中。",
                pending_user_content=[
                    {"type": "text", "text": f"[附件: {path} ({info.mime_type}, {size_desc})]"},
                    encode_video_block(raw_bytes, info.mime_type),
                ],
            )

        # UTF-8 文本分支
        text = raw_bytes.decode("utf-8")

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
            next_hint = f"；续读下一行可传 offset={offset + 1}" if offset < total_lines else ""
            return (
                f"{preview}\n\n"
                f"[第 {offset}/{total_lines} 行共 {len(first_line)} 字符，超出 {READ_MAX_CHARS} 字符上限，"
                f"仅展示前 {READ_MAX_CHARS} 字符{next_hint}]"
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
                f"\n\n[展示第 {start_line}-{end_line} 行 / 共 {total_lines} 行；"
                f"续读请传 offset={end_line + 1}]"
            )

        return output

    def write(path: str, content: str) -> str:
        """创建或全量覆盖 UTF-8 文本文件（自动创建父目录，统一写入 LF 换行）。

        Args:
            path (str): 文件路径（相对或绝对路径）。
            content (str): 完整文本内容。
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
        """通过精确匹配与唯一替换对 UTF-8 文本文件做局部修改（保留原文件 CRLF/LF 换行风格）。

        Args:
            path (str): 目标文件路径（相对或绝对路径）。
            old_str (str): 待替换的原始文本（须包含足够上下文以在文件中唯一命中 1 次）。
            new_str (str): 替换后的新文本。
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
            return ToolError(f"错误：在 '{path}' 中未找到匹配的 old_str（须包含精确缩进与空白字符）。")
        if count > 1:
            return ToolError(f"错误：old_str 在 '{path}' 中命中 {count} 处；请补充前后上下文使其唯一。")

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


__all__ = [
    "HostFS",
    "READ_MAX_BYTES",
    "READ_MAX_CHARS",
    "READ_MAX_LINES",
    "create_fs_tools",
    "detect_image_mime",
]
