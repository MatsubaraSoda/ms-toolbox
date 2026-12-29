"""单一同源五模态媒体识别、校验、PDF 分页切片与 OpenRouter 协议块编码模块。

统一供 tools/fs.py（read 工具）、session.py（用户附件落盘与消息拼装）与
webui.py（/sessions/.../assets/ 静态托管）三处复用，消除重复白名单。
"""

import base64
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import re
import struct

from pypdf import PdfReader, PdfWriter

from ms_harness.tools.utils import encode_image_bytes, get_image_dimensions

# 单文件原始体积硬上限（20 MiB，对标 Google Gemini CLI 与 OpenCode 统一阈值）
MAX_FILE_BYTES = 20 * 1024 * 1024
# 默认全模态能力集合
DEFAULT_MODALITIES = frozenset({"text", "image", "file", "audio", "video"})
# PDF 分页阈值（对标 Anthropic Claude Code Read 工具规范）
PDF_INLINE_MAX_PAGES = 10
PDF_SLICE_MAX_PAGES = 20

# ISO BMFF 中属于静态图像的品牌（避免 HEIC/AVIF 被误判为 MP4 视频）
_ISO_IMAGE_BRANDS = frozenset({
    b"avif",
    b"avis",
    b"heic",
    b"heix",
    b"hevc",
    b"hevx",
    b"mif1",
    b"msf1",
})

# M4A 音频 ISO BMFF major brand
_M4A_BRANDS = frozenset({b"M4A ", b"M4B ", b"F4A "})

# 二进制媒体规范扩展名集合（用于避免伪造媒体后缀的纯文本在落盘时沿用误导性后缀）
_BINARY_MEDIA_EXTS = frozenset({
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".bmp",
    ".pdf",
    ".wav",
    ".aiff",
    ".aif",
    ".flac",
    ".ogg",
    ".mp3",
    ".aac",
    ".m4a",
    ".mp4",
    ".mov",
    ".webm",
    ".mpeg",
    ".mpg",
})

_SAFE_SUFFIX_RE = re.compile(r"^\.[a-z0-9]{1,16}$")
_DIGITS_RE = re.compile(r"^\d+$")


@dataclass(frozen=True)
class MediaInfo:
    """魔数识别后的统一媒体元信息。"""

    modality: str       # "image" | "file" | "audio" | "video" | "text"
    mime_type: str      # e.g. "image/png", "application/pdf", "audio/mpeg", "video/mp4", "text/plain"
    ext: str            # 二进制媒体的规范后缀（如 ".png"），纯文本为空串
    audio_format: str = ""  # OpenRouter input_audio.format（仅 modality == "audio" 非空）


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


_IMAGE_EXT_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}


def _is_mpeg_audio_frame(data: bytes) -> bool:
    """校验无 ID3 标签的裸 MPEG Audio Layer I/II/III 帧同步头。"""
    if len(data) < 4:
        return False
    b0, b1, b2 = data[0], data[1], data[2]
    if b0 != 0xFF or (b1 & 0xE0) != 0xE0:
        return False
    version = (b1 >> 3) & 0x03
    layer = (b1 >> 1) & 0x03
    bitrate_idx = (b2 >> 4) & 0x0F
    sample_rate_idx = (b2 >> 2) & 0x03
    return (
        version != 1
        and layer in (1, 2, 3)
        and bitrate_idx not in (0, 15)
        and sample_rate_idx != 3
    )


def _is_aac_adts_frame(data: bytes) -> bool:
    """校验 AAC ADTS 帧同步头（12 位同步字 0xFFF，Layer 位 == 0，采样率位 != 15）。"""
    if len(data) < 4:
        return False
    b0, b1, b2 = data[0], data[1], data[2]
    if b0 != 0xFF or (b1 & 0xF6) != 0xF0:
        return False
    sample_rate_idx = (b2 >> 2) & 0x0F
    return sample_rate_idx != 15


def detect_media(data: bytes, filename: str = "") -> MediaInfo | None:
    """严格依据二进制魔数（结合 UTF-8 可解码性）识别五模态文件类型；未知二进制返回 None。"""
    # 1. 光栅图片（5 种；SVG 不匹配，后续归入 UTF-8 纯文本）
    img_mime = detect_image_mime(data)
    if img_mime is not None:
        return MediaInfo("image", img_mime, _IMAGE_EXT_BY_MIME[img_mime])

    # 2. PDF
    if data.startswith(b"%PDF-"):
        return MediaInfo("file", "application/pdf", ".pdf")

    # 3. 音频（容器魔数 + 帧同步头）
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return MediaInfo("audio", "audio/wav", ".wav", "wav")
    if len(data) >= 12 and data[:4] == b"FORM" and data[8:12] in (b"AIFF", b"AIFC"):
        return MediaInfo("audio", "audio/aiff", ".aiff", "aiff")
    if data.startswith(b"fLaC"):
        return MediaInfo("audio", "audio/flac", ".flac", "flac")
    if data.startswith(b"OggS"):
        return MediaInfo("audio", "audio/ogg", ".ogg", "ogg")
    if data.startswith(b"ID3") or _is_mpeg_audio_frame(data):
        return MediaInfo("audio", "audio/mpeg", ".mp3", "mp3")
    if _is_aac_adts_frame(data):
        return MediaInfo("audio", "audio/aac", ".aac", "aac")

    # 4. ISO BMFF（ftyp）：区分 M4A 音频、MOV 视频与 MP4 视频
    if len(data) >= 12 and data[4:8] == b"ftyp":
        major = data[8:12]
        if all(0x20 <= b <= 0x7E for b in major):
            if major in _M4A_BRANDS or filename.lower().endswith(".m4a"):
                return MediaInfo("audio", "audio/mp4", ".m4a", "m4a")
            if major == b"qt  ":
                return MediaInfo("video", "video/quicktime", ".mov")
            if major not in _ISO_IMAGE_BRANDS:
                return MediaInfo("video", "video/mp4", ".mp4")

    # 5. 其他视频容器（WebM / MPEG-PS / MPEG-ES；刻意不认裸 .ts 以防 TypeScript 误判）
    if data.startswith(b"\x1a\x45\xdf\xa3") and b"webm" in data[:64].lower():
        return MediaInfo("video", "video/webm", ".webm")
    if data.startswith((b"\x00\x00\x01\xba", b"\x00\x00\x01\xb3")):
        return MediaInfo("video", "video/mpeg", ".mpeg")

    # 6. UTF-8 文本 / 代码（含 .ts / .svg / .html / Dockerfile 等）
    if b"\x00" not in data[:8192]:
        try:
            data.decode("utf-8")
            return MediaInfo("text", "text/plain", "")
        except UnicodeDecodeError:
            pass

    return None


def safe_text_suffix(orig_name: str) -> str:
    """为合法 UTF-8 文本附件计算安全的落盘后缀（无后缀、非法后缀或伪造二进制媒体后缀统一用 .txt）。"""
    raw_suffix = Path(orig_name).suffix.lower()
    if (
        not raw_suffix
        or raw_suffix in _BINARY_MEDIA_EXTS
        or not _SAFE_SUFFIX_RE.fullmatch(raw_suffix)
    ):
        return ".txt"
    return raw_suffix


def _open_pdf(raw_bytes: bytes) -> tuple[PdfReader, int]:
    """用 pypdf 打开并校验 PDF 未受密码加密且至少包含 1 页。"""
    try:
        reader = PdfReader(BytesIO(raw_bytes))
    except Exception as e:
        raise ValueError(f"PDF 文件已损坏或无法解析：{e}") from e

    if reader.is_encrypted:
        raise ValueError("PDF 文件受密码加密，无法读取。")

    try:
        total_pages = len(reader.pages)
    except Exception as e:
        raise ValueError(f"PDF 文件已损坏或无法解析：{e}") from e

    if total_pages < 1:
        raise ValueError("PDF 文件不包含任何页面或已损坏。")
    return reader, total_pages


def inspect_pdf_pages(raw_bytes: bytes) -> int:
    """校验 PDF 未加密且可读，返回总页数（>= 1）；异常统一抛 ValueError。"""
    _, total_pages = _open_pdf(raw_bytes)
    return total_pages


def parse_pdf_pages(pages_str: str, total_pages: int) -> list[int]:
    """解析 1-indexed PDF 页码规格（如 "5"、"1-10"、"1-5,8"），去重保序并校验越界与 20 页上限。"""
    cleaned = (pages_str or "").strip()
    if not cleaned:
        raise ValueError("pages 不能为空；请传入如 \"5\"、\"1-10\" 或 \"1-5,8\"。")

    selected: list[int] = []
    seen: set[int] = set()

    for raw_part in cleaned.split(","):
        part = raw_part.strip()
        if not part:
            raise ValueError(
                f"pages 格式无效：'{pages_str}'；请使用 1-indexed 页码或闭区间（如 \"5\"、\"1-10\"、\"1-5,8\"）。"
            )
        if "-" in part:
            bounds = [b.strip() for b in part.split("-")]
            if len(bounds) != 2 or not _DIGITS_RE.fullmatch(bounds[0]) or not _DIGITS_RE.fullmatch(bounds[1]):
                raise ValueError(
                    f"pages 范围格式无效：'{part}'；请使用如 \"1-10\" 的正整数闭区间。"
                )
            start, end = int(bounds[0]), int(bounds[1])
            if start < 1 or end < 1:
                raise ValueError(f"pages 页码必须从 1 开始：'{part}'。")
            if start > end:
                raise ValueError(f"pages 范围无效：'{part}'（起始页 {start} 大于结束页 {end}）。")
            if end > total_pages:
                raise ValueError(
                    f"pages 范围 '{part}' 超出 PDF 总页数（共 {total_pages} 页）。"
                )
            if end - start + 1 > PDF_SLICE_MAX_PAGES:
                raise ValueError(
                    f"单次最多读取 {PDF_SLICE_MAX_PAGES} 页，'{part}' 请求了 {end - start + 1} 页；请缩小范围分段读取。"
                )
            page_iter = range(start, end + 1)
        else:
            if not _DIGITS_RE.fullmatch(part):
                raise ValueError(
                    f"pages 页码格式无效：'{part}'；请使用正整数或闭区间（如 \"5\"、\"1-10\"、\"1-5,8\"）。"
                )
            page = int(part)
            if page < 1:
                raise ValueError(f"pages 页码必须从 1 开始：'{part}'。")
            if page > total_pages:
                raise ValueError(
                    f"pages 页码 {page} 超出 PDF 总页数（共 {total_pages} 页）。"
                )
            page_iter = (page,)

        for p in page_iter:
            if p not in seen:
                seen.add(p)
                selected.append(p)
                if len(selected) > PDF_SLICE_MAX_PAGES:
                    raise ValueError(
                        f"单次最多读取 {PDF_SLICE_MAX_PAGES} 页；当前 pages='{pages_str}' 超出上限，请缩小范围分段读取。"
                    )

    return selected


def slice_pdf_bytes(raw_bytes: bytes, pages_str: str = "") -> tuple[bytes, int, list[int]]:
    """校验 PDF 并按需在内存中无损抽取目标页。

    - 未传 pages：<= 10 页原字节返回；> 10 页抛 ValueError 要求传入 pages。
    - 传了 pages：严格校验单次 <= 20 页；若按原顺序覆盖全页则直接复用原字节，否则 PdfWriter 抽取返回。
    """
    reader, total_pages = _open_pdf(raw_bytes)
    cleaned = (pages_str or "").strip()

    if not cleaned:
        if total_pages > PDF_INLINE_MAX_PAGES:
            sample_end = min(total_pages, PDF_SLICE_MAX_PAGES)
            raise ValueError(
                f"PDF 共 {total_pages} 页，超过直读上限（{PDF_INLINE_MAX_PAGES} 页）；"
                f'请传入 pages 参数分段读取（如 pages="1-{sample_end}"，单次最多 {PDF_SLICE_MAX_PAGES} 页）。'
            )
        return raw_bytes, total_pages, list(range(1, total_pages + 1))

    selected = parse_pdf_pages(cleaned, total_pages)
    if selected == list(range(1, total_pages + 1)):
        return raw_bytes, total_pages, selected

    try:
        writer = PdfWriter()
        for page_num in selected:
            writer.add_page(reader.pages[page_num - 1])
        buf = BytesIO()
        writer.write(buf)
        return buf.getvalue(), total_pages, selected
    except Exception as e:
        raise ValueError(f"PDF 分页抽取失败：{e}") from e


def format_pdf_page_desc(selected_pages: list[int], total_pages: int) -> str:
    """格式化 PDF 页数说明（如 '共 5 页' 或 '第 2-5 页 / 共 25 页'）。"""
    if selected_pages == list(range(1, total_pages + 1)):
        return f"共 {total_pages} 页"
    if len(selected_pages) == 1:
        return f"第 {selected_pages[0]} 页 / 共 {total_pages} 页"
    if selected_pages == list(range(selected_pages[0], selected_pages[-1] + 1)):
        return f"第 {selected_pages[0]}-{selected_pages[-1]} 页 / 共 {total_pages} 页"
    return f"第 {','.join(str(p) for p in selected_pages)} 页 / 共 {total_pages} 页"


def format_file_size(num_bytes: int) -> str:
    """格式化文件体积为人类可读字符串。"""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        kb = num_bytes / 1024
        return f"{kb:.1f} KB"
    mb = num_bytes / (1024 * 1024)
    return f"{mb:.2f} MB"


def encode_pdf_block(pdf_bytes: bytes, filename: str) -> dict:
    """将 PDF 字节编码为 OpenRouter Chat Completions `type: "file"` 块。"""
    b64 = base64.b64encode(pdf_bytes).decode("ascii")
    return {
        "type": "file",
        "file": {
            "filename": filename,
            "file_data": f"data:application/pdf;base64,{b64}",
        },
    }


def encode_audio_block(raw_bytes: bytes, audio_format: str) -> dict:
    """将音频原字节编码为 OpenRouter Chat Completions `type: "input_audio"` 块（纯 Base64 无 data: 前缀）。"""
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    return {
        "type": "input_audio",
        "input_audio": {
            "data": b64,
            "format": audio_format,
        },
    }


def encode_video_block(raw_bytes: bytes, mime_type: str) -> dict:
    """将视频原字节编码为 OpenRouter Chat Completions `type: "video_url"` 块。"""
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    return {
        "type": "video_url",
        "video_url": {
            "url": f"data:{mime_type};base64,{b64}",
        },
    }


__all__ = [
    "DEFAULT_MODALITIES",
    "MAX_FILE_BYTES",
    "MediaInfo",
    "PDF_INLINE_MAX_PAGES",
    "PDF_SLICE_MAX_PAGES",
    "detect_image_mime",
    "detect_media",
    "encode_audio_block",
    "encode_image_bytes",
    "encode_pdf_block",
    "encode_video_block",
    "format_file_size",
    "format_pdf_page_desc",
    "get_image_dimensions",
    "inspect_pdf_pages",
    "parse_pdf_pages",
    "safe_text_suffix",
    "slice_pdf_bytes",
]
