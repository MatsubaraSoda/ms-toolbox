"""里程碑 M2 后端五模态感知、PDF 分页、用户附件校验拼装与静态托管全量测试。"""

import asyncio
import base64
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
from pypdf import PdfReader, PdfWriter
import pytest

from ms_harness import catalog, kernel, llm, loop, webui
from ms_harness.session import Session, save_asset_files
from ms_harness.tools import fs as fs_tools
from ms_harness.tools import media
from ms_harness.tools.utils import ToolError, ToolResult, function_to_tool


# ---------- 测试素材构造函数 ----------


def _make_image_bytes(fmt: str = "PNG", size: tuple[int, int] = (8, 6)) -> bytes:
    buf = BytesIO()
    mode = "RGB" if fmt in ("JPEG", "BMP") else "RGBA"
    color = (20, 120, 220) if mode == "RGB" else (20, 120, 220, 255)
    Image.new(mode, size, color=color).save(buf, format=fmt)
    return buf.getvalue()


def _make_pdf_bytes(num_pages: int, *, password: str | None = None) -> bytes:
    """生成 num_pages 页的合法 PDF；每页高度唯一（100 + idx）便于验证精确切片页序。"""
    writer = PdfWriter()
    for idx in range(num_pages):
        writer.add_blank_page(width=200, height=100 + idx + 1)
    if password is not None:
        writer.encrypt(password)
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _to_data_url(raw: bytes, mime: str = "application/octet-stream") -> str:
    return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")


_WAV_BYTES = b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00"
_AIFF_BYTES = b"FORM\x00\x00\x00\x10AIFFCOMM\x00\x00"
_AIFC_BYTES = b"FORM\x00\x00\x00\x10AIFCFVER\x00\x00"
_FLAC_BYTES = b"fLaC\x00\x00\x00\x22" + b"\x00" * 16
_OGG_BYTES = b"OggS\x00\x02" + b"\x00" * 16
_MP3_ID3_BYTES = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 16
_MP3_FRAME_BYTES = bytes([0xFF, 0xFB, 0x90, 0x00]) + b"\x00" * 16
_AAC_ADTS_BYTES = bytes([0xFF, 0xF1, 0x50, 0x80, 0x00, 0x1F, 0xFC]) + b"\x00" * 8
_M4A_BYTES = b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x00M4A "
_ISO_MP4_BYTES = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isom"
_MOV_BYTES = b"\x00\x00\x00\x14ftypqt  \x20\x05\x03\x00qt  "
_WEBM_BYTES = b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01\x42\x82\x84webm\x42\x87\x81\x02"
_MPEG_PS_BYTES = b"\x00\x00\x01\xba\x44\x00\x04\x00\x04\x01"
_MPEG_ES_BYTES = b"\x00\x00\x01\xb3\x16\x00\xf0\x14"


# ---------- 1. 魔数嗅探与 20 MiB 守卫 ----------


def test_detect_media_all_supported_formats():
    # 5 种光栅图
    for fmt, expected_mime, expected_ext in (
        ("PNG", "image/png", ".png"),
        ("JPEG", "image/jpeg", ".jpg"),
        ("GIF", "image/gif", ".gif"),
        ("WEBP", "image/webp", ".webp"),
        ("BMP", "image/bmp", ".bmp"),
    ):
        info = media.detect_media(_make_image_bytes(fmt))
        assert info == media.MediaInfo("image", expected_mime, expected_ext)

    # BM 开头的纯英文文本不得误判为 BMP
    bm_text = b"BM is short for benchmark in this plain text document.\n"
    assert media.detect_media(bm_text, "notes.txt") == media.MediaInfo("text", "text/plain", "")

    # SVG 归入纯文本
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><circle r="5"/></svg>'
    assert media.detect_media(svg, "icon.svg") == media.MediaInfo("text", "text/plain", "")

    # PDF
    assert media.detect_media(_make_pdf_bytes(1), "doc.pdf") == media.MediaInfo(
        "file", "application/pdf", ".pdf"
    )

    # 7 种音频
    for raw, fname, mime, ext, afmt in (
        (_WAV_BYTES, "a.wav", "audio/wav", ".wav", "wav"),
        (_AIFF_BYTES, "a.aiff", "audio/aiff", ".aiff", "aiff"),
        (_AIFC_BYTES, "a.aifc", "audio/aiff", ".aiff", "aiff"),
        (_FLAC_BYTES, "a.flac", "audio/flac", ".flac", "flac"),
        (_OGG_BYTES, "a.ogg", "audio/ogg", ".ogg", "ogg"),
        (_MP3_ID3_BYTES, "a.mp3", "audio/mpeg", ".mp3", "mp3"),
        (_MP3_FRAME_BYTES, "raw.mp3", "audio/mpeg", ".mp3", "mp3"),
        (_AAC_ADTS_BYTES, "a.aac", "audio/aac", ".aac", "aac"),
        (_M4A_BYTES, "a.m4a", "audio/mp4", ".m4a", "m4a"),
        (_ISO_MP4_BYTES, "voice.m4a", "audio/mp4", ".m4a", "m4a"),
    ):
        assert media.detect_media(raw, fname) == media.MediaInfo("audio", mime, ext, afmt)

    # 4 种视频
    for raw, fname, mime, ext in (
        (_MOV_BYTES, "clip.mov", "video/quicktime", ".mov"),
        (_ISO_MP4_BYTES, "clip.mp4", "video/mp4", ".mp4"),
        (_WEBM_BYTES, "clip.webm", "video/webm", ".webm"),
        (_MPEG_PS_BYTES, "clip.mpeg", "video/mpeg", ".mpeg"),
        (_MPEG_ES_BYTES, "clip.mpg", "video/mpeg", ".mpeg"),
    ):
        assert media.detect_media(raw, fname) == media.MediaInfo("video", mime, ext)


def test_detect_media_ts_code_and_spoofed_extensions_and_unknown_binary():
    # TypeScript .ts 文件 100% 判为文本，绝不误判为视频
    ts_code = b"export const answer: number = 42;\nconsole.log(answer);\n"
    assert media.detect_media(ts_code, "app.ts") == media.MediaInfo("text", "text/plain", "")

    # 伪造后缀的 HTML 内容绝不混入图片 / PDF / 视频
    spoof_html = b"<!doctype html><html><script>alert(1)</script></html>"
    for fake_name in ("evil.png", "evil.pdf", "evil.mp4", "evil.mp3"):
        info = media.detect_media(spoof_html, fake_name)
        assert info is not None and info.modality == "text"

    # 未知二进制（含 NUL 或非法 UTF-8）一律返回 None
    assert media.detect_media(b"\x7fELF\x02\x01\x01\x00\x00\x00", "a.bin") is None
    assert media.detect_media(b"\xff\xfe\xfd\xfc", "bad.dat") is None
    # HEIC/AVIF 静态图 ftyp 不应被误判为 MP4 视频
    assert media.detect_media(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00", "photo.heic") is None


def test_20mb_guard_in_save_asset_files_and_read(tmp_path, monkeypatch):
    monkeypatch.setattr(media, "MAX_FILE_BYTES", 64)
    monkeypatch.setattr(fs_tools, "READ_MAX_BYTES", 64)
    import ms_harness.session as session_mod
    monkeypatch.setattr(session_mod, "MAX_FILE_BYTES", 64)

    big_png = _make_image_bytes("PNG", (32, 32))
    assert len(big_png) > 64

    (tmp_path / "big.png").write_bytes(big_png)
    read = fs_tools.create_fs_tools(fs_tools.HostFS(str(tmp_path)))["read"]
    err = read("big.png")
    assert isinstance(err, ToolError) and "超过" in err

    with pytest.raises(ValueError, match="超过"):
        save_asset_files(
            tmp_path / "assets",
            [{"name": "big.png", "data_url": _to_data_url(big_png, "image/png")}],
        )


# ---------- 2. PDF 分页、切片、加密与非 PDF 拦截 ----------


def test_pdf_read_inline_and_pagination_and_errors(tmp_path):
    pdf3 = _make_pdf_bytes(3)
    pdf12 = _make_pdf_bytes(12)
    pdf25 = _make_pdf_bytes(25)
    pdf_enc = _make_pdf_bytes(2, password="secret")

    (tmp_path / "small.pdf").write_bytes(pdf3)
    (tmp_path / "medium.pdf").write_bytes(pdf12)
    (tmp_path / "large.pdf").write_bytes(pdf25)
    (tmp_path / "enc.pdf").write_bytes(pdf_enc)
    (tmp_path / "corrupt.pdf").write_bytes(b"%PDF-1.7\nnot-a-valid-pdf")
    (tmp_path / "note.txt").write_text("hello\nworld\n", encoding="utf-8")
    (tmp_path / "pic.png").write_bytes(_make_image_bytes("PNG"))

    read = fs_tools.create_fs_tools(fs_tools.HostFS(str(tmp_path)))["read"]

    # <= 10 页直读：复用原字节
    res = read("small.pdf")
    assert isinstance(res, ToolResult)
    assert "共 3 页" in res.result
    file_part = res.pending_user_content[1]
    assert file_part["type"] == "file"
    assert file_part["file"]["filename"] == "small.pdf"
    assert file_part["file"]["file_data"].startswith("data:application/pdf;base64,")
    decoded = base64.b64decode(file_part["file"]["file_data"].split(",", 1)[1])
    assert decoded == pdf3

    # > 10 页未传 pages：ToolError 拦截
    err12 = read("medium.pdf")
    assert isinstance(err12, ToolError) and "12" in err12 and "pages" in err12

    # pages="2-5" 无损抽取，核对页数与每页唯一高度（102..105）
    sliced = read("large.pdf", pages="2-5")
    assert isinstance(sliced, ToolResult)
    assert "第 2-5 页 / 共 25 页" in sliced.result
    sliced_bytes = base64.b64decode(
        sliced.pending_user_content[1]["file"]["file_data"].split(",", 1)[1]
    )
    reader = PdfReader(BytesIO(sliced_bytes))
    assert len(reader.pages) == 4
    assert [int(p.mediabox.height) for p in reader.pages] == [102, 103, 104, 105]

    # 逗号组合 + 去重保序：pages="5,1-2,5"
    combo = read("large.pdf", pages="5,1-2,5")
    assert isinstance(combo, ToolResult)
    combo_bytes = base64.b64decode(
        combo.pending_user_content[1]["file"]["file_data"].split(",", 1)[1]
    )
    combo_reader = PdfReader(BytesIO(combo_bytes))
    assert [int(p.mediabox.height) for p in combo_reader.pages] == [105, 101, 102]

    # 覆盖全页时直接复用原字节
    full_range = read("small.pdf", pages="1-3")
    assert isinstance(full_range, ToolResult)
    full_bytes = base64.b64decode(
        full_range.pending_user_content[1]["file"]["file_data"].split(",", 1)[1]
    )
    assert full_bytes == pdf3

    # 单次 > 20 页拦截
    over20 = read("large.pdf", pages="1-21")
    assert isinstance(over20, ToolError) and "20" in over20
    over20_combo = read("large.pdf", pages="1-10,11-21")
    assert isinstance(over20_combo, ToolError) and "20" in over20_combo

    # 越界与非法格式拦截
    for bad in ("0", "26", "1-30", "5-2", "abc", "1,,2"):
        bad_res = read("large.pdf", pages=bad)
        assert isinstance(bad_res, ToolError), f"pages={bad!r} should fail"

    # 加密 PDF / 损坏 PDF 拦截
    enc_res = read("enc.pdf")
    assert isinstance(enc_res, ToolError) and "加密" in enc_res
    corrupt_res = read("corrupt.pdf")
    assert isinstance(corrupt_res, ToolError) and "损坏" in corrupt_res

    # 非 PDF 文件传非空 pages：精确 ToolError 拦截
    expected_msg = "错误：pages 参数仅适用于 PDF 文件；文本文件请使用 offset 与 limit 分页。"
    for non_pdf in ("note.txt", "pic.png"):
        err_non_pdf = read(non_pdf, pages="1")
        assert isinstance(err_non_pdf, ToolError)
        assert err_non_pdf == expected_msg


def test_save_asset_files_pdf_rules(tmp_path):
    assets_dir = tmp_path / "assets"

    # <= 10 页允许落盘
    pdf10 = _make_pdf_bytes(10)
    saved = save_asset_files(
        assets_dir, [{"name": "ok.pdf", "data_url": _to_data_url(pdf10, "application/pdf")}]
    )
    assert len(saved) == 1
    assert saved[0]["saved_name"].endswith(".pdf")
    assert saved[0]["orig_name"] == "ok.pdf"

    # > 10 页 Fail-closed 拒绝，并提示工作区 read(..., pages=...)
    pdf11 = _make_pdf_bytes(11)
    with pytest.raises(ValueError, match=r"11.*read\(path, pages="):
        save_asset_files(
            assets_dir, [{"name": "big.pdf", "data_url": _to_data_url(pdf11, "application/pdf")}]
        )

    # 加密 PDF 拒绝
    pdf_enc = _make_pdf_bytes(2, password="pw")
    with pytest.raises(ValueError, match="加密"):
        save_asset_files(
            assets_dir, [{"name": "enc.pdf", "data_url": _to_data_url(pdf_enc, "application/pdf")}]
        )

    # 空文件拒绝
    with pytest.raises(ValueError, match="空"):
        save_asset_files(assets_dir, [{"name": "empty.txt", "data_url": "data:text/plain;base64,"}])

    # 未知二进制拒绝
    with pytest.raises(ValueError, match="不支持"):
        save_asset_files(
            assets_dir,
            [{"name": "bin.exe", "data_url": _to_data_url(b"\x7fELF\x00\x01\x02")}],
        )


# ---------- 3. 音频与视频双通道组装 & Schema ----------


def test_audio_and_video_in_read_and_user_attachments(tmp_path, make_session):
    (tmp_path / "voice.wav").write_bytes(_WAV_BYTES)
    (tmp_path / "clip.mp4").write_bytes(_ISO_MP4_BYTES)

    fs_dict = fs_tools.create_fs_tools(fs_tools.HostFS(str(tmp_path)))
    read = fs_dict["read"]

    # 验证 function_to_tool 对 read 新签名的 schema 编译
    schema = function_to_tool(read)
    props = schema["function"]["parameters"]["properties"]
    assert props["pages"]["type"] == "string"
    assert "pages" not in schema["function"]["parameters"]["required"]

    # read 通道：音频纯 Base64 无 data: 前缀
    audio_res = read("voice.wav")
    assert isinstance(audio_res, ToolResult)
    audio_part = audio_res.pending_user_content[1]
    assert audio_part["type"] == "input_audio"
    assert audio_part["input_audio"]["format"] == "wav"
    assert not audio_part["input_audio"]["data"].startswith("data:")
    assert base64.b64decode(audio_part["input_audio"]["data"]) == _WAV_BYTES

    # read 通道：视频 data:<mime>;base64,<b64>
    video_res = read("clip.mp4")
    assert isinstance(video_res, ToolResult)
    video_part = video_res.pending_user_content[1]
    assert video_part["type"] == "video_url"
    assert video_part["video_url"]["url"].startswith("data:video/mp4;base64,")
    assert base64.b64decode(video_part["video_url"]["url"].split(",", 1)[1]) == _ISO_MP4_BYTES

    # 用户附件通道：音频 + 视频
    session = make_session()
    session.add_user_message(
        "请听这段录音并看视频",
        files=[
            {"name": "speech.mp3", "data_url": _to_data_url(_MP3_ID3_BYTES, "audio/mpeg")},
            {"name": "demo.webm", "data_url": _to_data_url(_WEBM_BYTES, "video/webm")},
        ],
    )
    parts = session.api_messages[-1]["content"]
    assert parts[0] == {"type": "text", "text": "请听这段录音并看视频"}
    assert parts[1]["type"] == "text" and "[用户附件: speech.mp3 | path:" in parts[1]["text"]
    assert parts[2] == {
        "type": "input_audio",
        "input_audio": {
            "data": base64.b64encode(_MP3_ID3_BYTES).decode("ascii"),
            "format": "mp3",
        },
    }
    assert parts[3]["type"] == "text" and "[用户附件: demo.webm | path:" in parts[3]["text"]
    assert parts[4] == {
        "type": "video_url",
        "video_url": {
            "url": "data:video/webm;base64," + base64.b64encode(_WEBM_BYTES).decode("ascii"),
        },
    }


# ---------- 4. 用户文本附件 Gemini CLI 拼装、截断与多媒体混发 ----------


def test_user_text_attachments_gemini_cli_assembly_and_mixed_media(make_session):
    session = make_session()

    # 1. 多文本附件（含无后缀 Dockerfile）+ prompt
    py_bytes = b"print('hello')\r\n"
    docker_bytes = b"FROM python:3.12-slim\n"
    session.add_user_message(
        "请检查这两份文件",
        files=[
            {"name": "app.py", "data_url": _to_data_url(py_bytes, "text/x-python")},
            {"name": "Dockerfile", "data_url": _to_data_url(docker_bytes, "text/plain")},
        ],
    )
    ui_assets = session.ui_messages[0]["assets"]
    assert ui_assets[0]["saved_name"].endswith(".py")
    assert ui_assets[1]["saved_name"].endswith(".txt")
    assert ui_assets[1]["orig_name"] == "Dockerfile"

    p0 = (session.assets_dir / ui_assets[0]["saved_name"]).resolve().as_posix()
    p1 = (session.assets_dir / ui_assets[1]["saved_name"]).resolve().as_posix()

    msg0_parts = session.api_messages[0]["content"]
    assert len(msg0_parts) == 1
    expected_text = (
        "请检查这两份文件\n\n"
        "--- Content from referenced files ---\n\n"
        f"Content from @app.py (path: {p0}):\n"
        "print('hello')\n\n\n"
        f"Content from @Dockerfile (path: {p1}):\n"
        "FROM python:3.12-slim\n\n\n"
        "--- End of content ---"
    )
    assert msg0_parts[0]["text"] == expected_text

    # 2. 空 prompt + 纯文本附件：直接从分隔头开始，无前导空行
    session.add_user_message(
        "",
        files=[{"name": "index.ts", "data_url": _to_data_url(b"const x = 1;", "text/plain")}],
    )
    msg1_text = session.api_messages[1]["content"][0]["text"]
    assert msg1_text.startswith("--- Content from referenced files ---\n\nContent from @index.ts (path: ")
    assert msg1_text.endswith("const x = 1;\n\n--- End of content ---")

    # 3. 超过 50000 字符的文本附件截断并附带完整路径续读提示
    huge_text = ("A" * 50020).encode("utf-8")
    session.add_user_message(
        "总结",
        files=[{"name": "huge.log", "data_url": _to_data_url(huge_text, "text/plain")}],
    )
    huge_asset = session.ui_messages[-2]["assets"][0]
    huge_posix = (session.assets_dir / huge_asset["saved_name"]).resolve().as_posix()
    huge_msg_text = session.api_messages[-1]["content"][0]["text"]
    assert "文件共 50020 字符，超出 50000 字符内联上限，仅展示前 50000 字符" in huge_msg_text
    assert f"完整文件位于 {huge_posix}，可用 read 分页读取" in huge_msg_text

    # 4. 文本 + 图片 + PDF 混发，暴露宿主机 path
    png_bytes = _make_image_bytes("PNG")
    pdf_bytes = _make_pdf_bytes(2)
    session.add_user_message(
        "一起看",
        files=[
            {"name": "readme.md", "data_url": _to_data_url(b"# Title", "text/markdown")},
            {"name": "chart.png", "data_url": _to_data_url(png_bytes, "image/png")},
            {"name": "spec.pdf", "data_url": _to_data_url(pdf_bytes, "application/pdf")},
        ],
    )
    mixed_parts = session.api_messages[-1]["content"]
    assert len(mixed_parts) == 5
    assert mixed_parts[0]["type"] == "text"
    assert "一起看\n\n--- Content from referenced files ---" in mixed_parts[0]["text"]
    assert "Content from @readme.md (path:" in mixed_parts[0]["text"]
    assert mixed_parts[1]["type"] == "text" and "[用户附件: chart.png | path:" in mixed_parts[1]["text"]
    assert mixed_parts[2]["type"] == "image_url"
    assert mixed_parts[3]["type"] == "text" and "[用户附件: spec.pdf | path:" in mixed_parts[3]["text"]
    assert mixed_parts[4]["type"] == "file"

    # 5. 磁盘文件缺失时优雅降级
    session._append_user(
        "丢文件",
        [{"saved_name": "missing.pdf", "orig_name": "ghost.pdf"}],
        rewind_to=len(session.api_messages),
    )
    assert session.api_messages[-1]["content"][-1] == {
        "type": "text",
        "text": "[附件读取失败: ghost.pdf]",
    }


# ---------- 5. 模型模态缺失降级与 Clean Cut 链路 ----------


def test_read_omits_unsupported_modalities_gracefully(tmp_path):
    (tmp_path / "img.png").write_bytes(_make_image_bytes("PNG", (10, 8)))
    (tmp_path / "doc.pdf").write_bytes(_make_pdf_bytes(3))
    (tmp_path / "aud.wav").write_bytes(_WAV_BYTES)
    (tmp_path / "vid.mp4").write_bytes(_ISO_MP4_BYTES)

    read = fs_tools.create_fs_tools(
        fs_tools.HostFS(str(tmp_path)),
        model_id="text-only/m",
        modalities={"text"},
    )["read"]

    img_res = read("img.png")
    assert isinstance(img_res, str) and not isinstance(img_res, ToolError)
    assert img_res == "[图片已省略：'img.png' (image/png, 10x8)，当前模型 'text-only/m' 不支持图像输入]"

    pdf_res = read("doc.pdf")
    assert isinstance(pdf_res, str) and not isinstance(pdf_res, ToolError)
    assert pdf_res == "[PDF已省略：'doc.pdf' (application/pdf, 共 3 页)，当前模型 'text-only/m' 不支持文件输入]"

    aud_res = read("aud.wav")
    assert isinstance(aud_res, str) and not isinstance(aud_res, ToolError)
    assert aud_res.startswith("[音频已省略：'aud.wav' (audio/wav, ")
    assert "当前模型 'text-only/m' 不支持音频输入]" in aud_res

    vid_res = read("vid.mp4")
    assert isinstance(vid_res, str) and not isinstance(vid_res, ToolError)
    assert vid_res.startswith("[视频已省略：'vid.mp4' (video/mp4, ")
    assert "当前模型 'text-only/m' 不支持视频输入]" in vid_res


def test_strip_unsupported_modalities_and_build_request_chain(fake_llm, make_session):
    original = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "hello"},
                {"type": "image_url", "image_url": {"url": "data:image/webp;base64,AA", "detail": "auto"}},
                {"type": "file", "file": {"filename": "a.pdf", "file_data": "data:application/pdf;base64,AA"}},
                {"type": "input_audio", "input_audio": {"data": "AA", "format": "wav"}},
                {"type": "video_url", "video_url": {"url": "data:video/mp4;base64,AA"}},
            ],
        }
    ]

    # 全支持：原对象零拷贝返回
    assert llm.strip_unsupported_modalities(original, media.DEFAULT_MODALITIES) is original

    # 仅支持 text + image：保留 image_url，其余三类替换为温和占位，且不修改原对象
    partial = llm.strip_unsupported_modalities(original, {"text", "image"})
    assert partial is not original
    assert [p["type"] for p in original[0]["content"]] == [
        "text", "image_url", "file", "input_audio", "video_url"
    ]
    assert partial[0]["content"] == [
        {"type": "text", "text": "hello"},
        {"type": "image_url", "image_url": {"url": "data:image/webp;base64,AA", "detail": "auto"}},
        {"type": "text", "text": "[PDF已省略：当前模型不支持文件输入]"},
        {"type": "text", "text": "[音频已省略：当前模型不支持音频输入]"},
        {"type": "text", "text": "[视频已省略：当前模型不支持视频输入]"},
    ]

    # 纯文本模型：全部 4 类多模态块被剥离
    text_only = llm.strip_unsupported_modalities(original, {"text"})
    assert [p["text"] for p in text_only[0]["content"]] == [
        "hello",
        "[图片已省略：当前模型不支持图像输入]",
        "[PDF已省略：当前模型不支持文件输入]",
        "[音频已省略：当前模型不支持音频输入]",
        "[视频已省略：当前模型不支持视频输入]",
    ]

    # build_request 返回 frozenset modalities 并驱动 run_agent_loop 内存剥离而不破坏磁盘 api_messages
    catalog.MODEL_MODALITIES["pure-text-model"] = {"text"}
    session = make_session(model="pure-text-model", tools=["read"])
    session.add_user_message(
        "看附件",
        files=[
            {"name": "p.pdf", "data_url": _to_data_url(_make_pdf_bytes(1), "application/pdf")},
            {"name": "s.wav", "data_url": _to_data_url(_WAV_BYTES, "audio/wav")},
        ],
    )
    body, tool_map, mods = loop.build_request(session)
    assert mods == frozenset({"text"})
    assert "read" in tool_map and body["tools"][0]["function"]["name"] == "read"

    fake_llm.push_text("收到")
    asyncio.run(kernel.run(session))
    sent_user_content = fake_llm.requests[0]["messages"][1]["content"]
    sent_types = [p["type"] for p in sent_user_content]
    assert sent_types == ["text", "text", "text", "text", "text"]
    assert "[PDF已省略：当前模型不支持文件输入]" in [p["text"] for p in sent_user_content]
    assert "[音频已省略：当前模型不支持音频输入]" in [p["text"] for p in sent_user_content]

    # 磁盘原 api_messages 未被篡改，仍保留 file 与 input_audio 块
    reloaded = Session.load(session.id)
    disk_types = [p["type"] for p in reloaded.api_messages[0]["content"]]
    assert "file" in disk_types and "input_audio" in disk_types


# ---------- 6. webui._serve_session_asset 静态托管响应头 ----------


def test_webui_serve_session_asset_multimodal_headers(tmp_path, monkeypatch):
    sessions = tmp_path / "sessions"
    assets = sessions / "s1" / "assets"
    assets.mkdir(parents=True)
    webdist = (tmp_path / "webdist").resolve()
    webdist.mkdir()
    (webdist / "index.html").write_bytes(b"<html>app</html>")
    (webdist / "logo.svg").write_bytes(b"<svg/>")

    monkeypatch.setattr(webui, "get_sessions_dir", lambda: sessions)
    monkeypatch.setattr(webui, "WEBDIST_DIR", webdist)

    def get(path: str):
        return webui.serve_site(None, SimpleNamespace(path=path, headers={}))

    samples = [
        ("pic.png", _make_image_bytes("PNG"), "image/png"),
        ("pic.jpg", _make_image_bytes("JPEG"), "image/jpeg"),
        ("pic.gif", _make_image_bytes("GIF"), "image/gif"),
        ("pic.webp", _make_image_bytes("WEBP"), "image/webp"),
        ("pic.bmp", _make_image_bytes("BMP"), "image/bmp"),
        ("doc.pdf", _make_pdf_bytes(1), "application/pdf"),
        ("a.wav", _WAV_BYTES, "audio/wav"),
        ("a.mp3", _MP3_ID3_BYTES, "audio/mpeg"),
        ("a.ogg", _OGG_BYTES, "audio/ogg"),
        ("a.flac", _FLAC_BYTES, "audio/flac"),
        ("a.aac", _AAC_ADTS_BYTES, "audio/aac"),
        ("a.m4a", _M4A_BYTES, "audio/mp4"),
        ("a.aiff", _AIFF_BYTES, "audio/aiff"),
        ("v.mp4", _ISO_MP4_BYTES, "video/mp4"),
        ("v.mov", _MOV_BYTES, "video/quicktime"),
        ("v.webm", _WEBM_BYTES, "video/webm"),
        ("v.mpeg", _MPEG_PS_BYTES, "video/mpeg"),
    ]
    for name, raw, expected_ct in samples:
        (assets / name).write_bytes(raw)
        resp = get(f"/sessions/s1/assets/{name}")
        assert resp.status_code == 200
        assert resp.headers["Content-Type"] == expected_ct
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        # 不得加 CSP: sandbox 以免阻塞 Chromium 内置 PDF 阅读器与媒体播放器
        assert "Content-Security-Policy" not in resp.headers

    # 所有合法 UTF-8 文本附件（含 .html/.svg/.js/.ts/.py/伪造后缀）统一 text/plain; charset=utf-8
    for name, content in (
        ("page.html", b"<script>alert(1)</script>"),
        ("icon.svg", b"<svg onload='alert(1)'/>"),
        ("script.js", b"console.log(1)"),
        ("app.ts", b"const x: number = 1;"),
        ("main.py", b"print(1)"),
        ("spoof.png", b"<html>fake image</html>"),
    ):
        (assets / name).write_bytes(content)
        resp = get(f"/sessions/s1/assets/{name}")
        assert resp.status_code == 200
        assert resp.headers["Content-Type"] == "text/plain; charset=utf-8"
        assert resp.headers["X-Content-Type-Options"] == "nosniff"

    # 未知二进制兜底：application/octet-stream + sandbox + attachment
    (assets / "raw.bin").write_bytes(b"\x7fELF\x00\x01\x02\x03")
    bin_resp = get("/sessions/s1/assets/raw.bin")
    assert bin_resp.status_code == 200
    assert bin_resp.headers["Content-Type"] == "application/octet-stream"
    assert bin_resp.headers["X-Content-Type-Options"] == "nosniff"
    assert bin_resp.headers["Content-Security-Policy"] == "sandbox"
    assert bin_resp.headers["Content-Disposition"] == "attachment"

    # WEBDIST_DIR 前端站点本身 MIME 不受影响
    assert get("/index.html").headers["Content-Type"] == "text/html; charset=utf-8"
    assert get("/logo.svg").headers["Content-Type"] == "image/svg+xml"
