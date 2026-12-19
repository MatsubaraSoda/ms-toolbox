import ctypes
import sys


def _init_win32_dpi() -> float:
    """启用 Windows 每显示器 DPI 感知（V2），并返回当前系统缩放倍率"""
    if sys.platform != "win32":
        return 1.0
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass
    try:
        dpi = ctypes.windll.user32.GetDpiForSystem()
        return max(1.0, dpi / 96.0)
    except Exception:
        return 1.0


_SCALE = _init_win32_dpi()

from gooey import Gooey, GooeyParser  # noqa: E402

from ms_toolbox.batch.client import submit  # noqa: E402


def _reconfigure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception:
                pass


@Gooey(
    program_name="Batch 提问",
    program_description="向大模型 Batch 端点提交单轮问答任务（仅提交 POST，不阻塞等待结果）。",
    language="chinese",
    encoding="utf-8",
    target=f'"{sys.executable}" -m ms_toolbox.batch.gui_ask',
    requires_shell=False,
    default_size=(int(540 * _SCALE), int(580 * _SCALE)),
    header_height=int(80 * _SCALE),
    required_cols=1,
    optional_cols=1,
    group_by_type=False,
)
def main() -> None:
    _reconfigure_stdio()

    parser = GooeyParser()
    group = parser.add_argument_group("提问内容")
    group.add_argument(
        "--title",
        metavar="标题",
        default="",
        help="允许同名（留空则自动截取问题首行作为标题）",
        widget="TextField",
    )
    group.add_argument(
        "--attachment",
        metavar="附件",
        default="",
        help="可选：附加一个 Markdown 文本文件（将自动归档至任务 assets 目录）",
        widget="FileChooser",
        gooey_options={
            "wildcard": "Markdown 文件 (*.md;*.markdown)|*.md;*.markdown|文本文件 (*.txt)|*.txt|所有文件 (*.*)|*.*",
        },
    )
    group.add_argument(
        "--question",
        metavar="问题",
        default="",
        help="输入要提问的正文内容",
        widget="Textarea",
        gooey_options={
            "height": int(180 * _SCALE),
        },
    )

    args = parser.parse_args()

    question = (args.question or "").strip()
    attachment = (args.attachment or "").strip()
    title = (args.title or "").strip()

    if not question and not attachment:
        print("错误：问题正文与附件不能同时为空。", file=sys.stderr)
        sys.exit(1)

    custom_id = submit(
        content=question,
        title=title,
        attachment=attachment or None,
    )
    print(f"提交成功！custom_id: {custom_id}")


if __name__ == "__main__":
    main()
