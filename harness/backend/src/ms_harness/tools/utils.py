import base64
from io import BytesIO
from pathlib import Path

from docstring_parser import parse
from PIL import Image

ERROR_PREFIX = "错误："
TOOL_STOPPED_RESULT = "工具执行已中止。"
UNCAUGHT_EXCEPTION_PREFIX = "[Harness 工具内部未捕获异常]"


class ToolError(str):
    """工具业务失败返回字符串：模型侧文本不变，内核将 UI 工具块标记为 failed"""


class ToolResult:
    """统一封装工具执行结果：基础文本与借道 user 消息传递的多模态内容"""

    def __init__(self, result: str, pending_user_content: list | None = None):
        self.result = result
        self.pending_user_content = pending_user_content or []


def get_image_dimensions(raw_bytes: bytes) -> tuple[int, int]:
    """在内存中校验图片完整性并返回原始宽高 (width, height)"""
    with Image.open(BytesIO(raw_bytes)) as img:
        img.load()
        return img.size


def encode_image_bytes(raw_bytes: bytes) -> tuple[str, int, int]:
    """在内存中统一色彩模式、等比缩放至 1568x1568 并编码为 WebP Base64 Data URL，同时返回原始宽高"""
    with Image.open(BytesIO(raw_bytes)) as img:
        width, height = img.size
        if img.mode not in ("RGB", "RGBA"):
            target_mode = (
                "RGBA"
                if ("A" in img.mode or "transparency" in img.info or img.mode == "P")
                else "RGB"
            )
            img = img.convert(target_mode)
        else:
            img.load()

        img.thumbnail((1568, 1568))
        buffer = BytesIO()
        img.save(buffer, format="WEBP")

    b64 = base64.b64encode(buffer.getvalue()).decode("utf-8")
    return f"data:image/webp;base64,{b64}", width, height


def to_image_url(image_source: str) -> str:
    """将本地图片路径或远程链接转换为 chat/completions 要求的 image_url 格式"""
    if image_source.startswith(("http://", "https://")):
        return image_source
    data_url, _, _ = encode_image_bytes(Path(image_source).read_bytes())
    return data_url


def function_to_tool(func) -> dict:
    doc = parse(func.__doc__)

    schema_map = {
        "str": {"type": "string"},
        "int": {"type": "integer"},
        "float": {"type": "number"},
        "bool": {"type": "boolean"},
        "list": {"type": "array"},
        "list[str]": {"type": "array", "items": {"type": "string"}},
        "dict": {"type": "object"},
    }

    properties = {}
    required = []
    for p in doc.params:
        properties[p.arg_name] = {
            **schema_map[p.type_name],
            "description": p.description,
        }
        if not p.is_optional:
            required.append(p.arg_name)

    description = "\n\n".join(filter(None, [doc.short_description, doc.long_description]))

    tool = {
        "type": "function",
        "function": {
            "name": func.__name__,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            }
        }
    }

    return tool


def save_full_output(text: str, outputs_dir: Path) -> Path:
    """按五位递增序号（00001.txt）将超长完整输出落盘至指定目录"""
    outputs_dir.mkdir(parents=True, exist_ok=True)
    max_seq = 0
    for p in outputs_dir.glob("*.txt"):
        if p.stem.isdigit():
            max_seq = max(max_seq, int(p.stem))
    out_file = outputs_dir / f"{max_seq + 1:05d}.txt"
    out_file.write_text(text, encoding="utf-8")
    return out_file.resolve()