"""硅碳同构自动会话接力（Auto-Handoff）核心模块。

职责：
1. 智能生效水位计算（全局基线 + OpenRouter 涨价悬崖 85% 避险 + 小窗口 80% 护栏）与越线续聊棘轮；
2. 确定性文件操作足迹提取（扫描已执行的 read / write / edit）；
3. Cache-Safe 交接提纯指令模板与静态克隆创建接力会话（花费 $0，不自动启动）。
"""

import json
import re

from ms_harness import catalog
from ms_harness.config import (
    DEFAULT_HANDOFF_TOKENS,
    get_handoff_tokens,
    parse_handoff_tokens,
)
from ms_harness.session import Session, list_sessions, make_default_title

PRICING_CLIFF_RATIO = 0.85
CONTEXT_LENGTH_RATIO = 0.80

RATCHET_STEP_TOKENS = 64000
RATCHET_MIN_HEADROOM = 8000
RATCHET_WINDOW_RATIO = 0.92

MAX_EXTRACTED_FILES = 40

HANDOFF_ACK_TEXT = "已接收上一棒会话的交接上下文与文件现场，请指示下一步任务。"
HANDOFF_CANCELLED_TOOL_RESULT = "已触发上下文水位自动交接，本次工具调用未执行。"

_CANCELLED_TOOL_RESULTS = frozenset({
    "用户手动停止了工具执行",
    HANDOFF_CANCELLED_TOOL_RESULT,
})

HANDOFF_SUMMARY_PROMPT = (
    "[系统提示：上下文水位自动交接]\n"
    "当前会话的上下文占用已达到保护性水位上限，系统将自动创建一个干净的接力新会话以延续当前工作。\n"
    "请在本轮停止调用任何工具，直接以纯文本输出一份高保真、自包含的交接总结（Handoff），供下一棒会话无缝接手。\n\n"
    "要求：\n"
    "- 使用当前对话语言，直入主题，不要寒暄或客套，不要调用任何工具。\n"
    "- 仅总结上文明确已发生和已验证的事实，切勿脑补或虚构未执行的步骤与结果。\n"
    "- 保留后续工作所需的精确代码与文件现场锚点，避免冗长流水账。\n\n"
    "请按以下结构组织输出：\n\n"
    "## 1. 目标与核心约束\n"
    "- 当前任务总目标、已确认的要求、不可违背的工程红线与边界约束。\n\n"
    "## 2. 进展状态\n"
    "- **已完成（Done）**：已落盘或已验证的成果。\n"
    "- **进行中（In Progress）**：正在推进但尚未收尾的工作。\n"
    "- **阻塞项（Blocked）**：尚未解决的问题、风险或待确认事项（无则注明“无”）。\n\n"
    "## 3. 关键决策与精确现场锚点\n"
    "- 已拍板的技术方案与排除掉的错误路线。\n"
    "- 精确文件路径、关键函数/类名/符号名、关键报错原文或测试结果。\n\n"
    "## 4. 下一步具体行动\n"
    "- 按优先级列出下一棒会话可直接起步执行的明确步骤与验证方式。"
)

_TITLE_SUFFIX_RE = re.compile(r" \((\d+)\)$")


def compute_effective_handoff_limit(
    model_id: str,
    provider: str = "",
    handoff_tokens: int | None = None,
) -> int:
    """计算当前模型/渠道的生效交接水位（0 表示关闭自动交接）。

    公式：min(handoff_tokens, int(cliff * 0.85), int(ctx_len * 0.80))，下限为 1。
    """
    if handoff_tokens is None:
        try:
            base = get_handoff_tokens()
        except Exception:
            base = DEFAULT_HANDOFF_TOKENS
    else:
        base = parse_handoff_tokens(handoff_tokens)

    if base <= 0:
        return 0

    candidates = [base]
    cliff = catalog.peek_pricing_cliff(model_id, provider)
    if cliff is not None and cliff > 0:
        candidates.append(int(cliff * PRICING_CLIFF_RATIO))

    ctx_len = catalog.peek_context_length(model_id)
    if ctx_len is not None and ctx_len > 0:
        candidates.append(int(ctx_len * CONTEXT_LENGTH_RATIO))

    return max(1, min(candidates))


def compute_active_handoff_limit(
    model_id: str,
    provider: str = "",
    initial_ctx: int = 0,
    handoff_tokens: int | None = None,
) -> int:
    """计算本次循环生效的动态水位线（含越线续聊防死循环棘轮）。

    若调用者刻意在已超水位的旧会话中继续发消息（initial_ctx >= base_limit），
    本次运行的刹车线上浮至 initial_ctx + 64K（存在已知窗口时按 max(initial_ctx + 8K, int(ctx_len * 0.92)) 封顶）。
    """
    base_limit = compute_effective_handoff_limit(
        model_id, provider, handoff_tokens=handoff_tokens
    )
    if base_limit <= 0:
        return 0
    if initial_ctx < base_limit:
        return base_limit

    target = initial_ctx + RATCHET_STEP_TOKENS
    ctx_len = catalog.peek_context_length(model_id)
    if ctx_len is not None and ctx_len > 0:
        cap = max(initial_ctx + RATCHET_MIN_HEADROOM, int(ctx_len * RATCHET_WINDOW_RATIO))
        target = min(target, cap)
    return target


def get_session_context_tokens(session: Session) -> int:
    """读取会话历史最新已记录的 context_tokens（无记录时返回 0）"""
    for msg in reversed(session.ui_messages):
        if msg.get("role") != "assistant":
            continue
        usage = msg.get("usage")
        if not isinstance(usage, dict):
            continue
        ctx = usage.get("context_tokens")
        if isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0:
            return ctx
    return 0


def _decode_tool_result(raw_content) -> str:
    if not isinstance(raw_content, str):
        return ""
    try:
        parsed = json.loads(raw_content)
    except (ValueError, TypeError):
        return raw_content
    if isinstance(parsed, dict) and "result" in parsed:
        return str(parsed["result"])
    return raw_content


def _is_executed_tool_result(result_text: str) -> bool:
    if result_text in _CANCELLED_TOOL_RESULTS:
        return False
    if result_text.startswith(("错误：", "工具执行报错了！")):
        return False
    if "未在当前会话中启用" in result_text:
        return False
    return True


def extract_file_operations(api_messages: list[dict]) -> tuple[list[str], list[str]]:
    """确定性扫描 api_messages 中已执行的 read / write / edit 工具调用，返回 (modified_files, read_files)。

    规则：
    - 排除未闭合、被取消（手动停止或交接拒收）、执行报错或参数 JSON 解析失败的调用；
    - modified_files 收录 write / edit 路径，read_files 收录仅 read（未出现在 modified_files）路径；
    - 各自保序去重，最多保留最近 40 条以防列表膨胀。
    """
    tool_results: dict[str, str] = {}
    for msg in api_messages:
        if not isinstance(msg, dict) or msg.get("role") != "tool":
            continue
        call_id = msg.get("tool_call_id")
        if isinstance(call_id, str) and call_id:
            tool_results[call_id] = _decode_tool_result(msg.get("content"))

    modified_seen: dict[str, None] = {}
    read_seen: dict[str, None] = {}

    for msg in api_messages:
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        tool_calls = msg.get("tool_calls")
        if not isinstance(tool_calls, list):
            continue

        for tc in tool_calls:
            if not isinstance(tc, dict):
                continue
            call_id = tc.get("id")
            if not isinstance(call_id, str) or call_id not in tool_results:
                continue
            if not _is_executed_tool_result(tool_results[call_id]):
                continue

            fn = tc.get("function")
            if not isinstance(fn, dict):
                continue
            name = fn.get("name")
            if name not in ("read", "write", "edit"):
                continue

            raw_args = fn.get("arguments")
            if isinstance(raw_args, dict):
                args = raw_args
            elif isinstance(raw_args, str):
                try:
                    args = json.loads(raw_args)
                except (ValueError, TypeError):
                    continue
            else:
                continue

            if not isinstance(args, dict):
                continue
            raw_path = args.get("path")
            if not isinstance(raw_path, str):
                continue
            path = raw_path.strip()
            if not path:
                continue

            if name in ("write", "edit"):
                modified_seen[path] = None
            else:
                read_seen[path] = None

    modified_all = list(modified_seen)
    modified_set = set(modified_all)
    read_only = [p for p in read_seen if p not in modified_set]

    return modified_all[-MAX_EXTRACTED_FILES:], read_only[-MAX_EXTRACTED_FILES:]


def make_handoff_title(source: Session) -> str:
    """生成接力新会话标题。

    原会话使用默认标题时返回空串（由 Session.create 生成新默认标题）；
    自定义标题则优雅递增序号："重构内核" -> "重构内核 (2)" -> "重构内核 (3)"。
    """
    source_title = (source.meta.get("title") or "").strip()
    if not source_title or source_title == make_default_title(source.id):
        return ""

    match = _TITLE_SUFFIX_RE.search(source_title)
    if match:
        base = source_title[:match.start()]
        max_num = max(1, int(match.group(1)))
    else:
        base = source_title
        max_num = 1

    pattern = re.compile(rf"{re.escape(base)} \((\d+)\)")
    for item in list_sessions():
        m = pattern.fullmatch(item["title"])
        if m:
            max_num = max(max_num, int(m.group(1)))

    return f"{base} ({max_num + 1})"


def build_handoff_context_message(
    source_session_id: str,
    summary_md: str,
    modified_files: list[str],
    read_files: list[str],
) -> str:
    """组装预装在新会话首轮的自包含交接上下文文本"""
    sections: list[str] = []
    body = (summary_md or "").strip()
    if body:
        sections.append(body)
    else:
        sections.append("（上一棒会话未输出文字摘要，请结合下方文件足迹与工作区真实文件核实当前现场。）")

    file_lines: list[str] = []
    if modified_files:
        file_lines.append("### 已修改文件")
        file_lines.extend(f"- `{p}`" for p in modified_files)
    if read_files:
        if file_lines:
            file_lines.append("")
        file_lines.append("### 已读取文件")
        file_lines.extend(f"- `{p}`" for p in read_files)
    if file_lines:
        sections.append("\n".join(file_lines))

    inner = "\n\n".join(sections)
    return (
        f'<handoff_context source_session_id="{source_session_id}">\n'
        f"{inner}\n"
        "</handoff_context>\n\n"
        "以上为上一棒会话交接的现场状态与摘要；"
        "如遇摘要未覆盖的细节，请以工作区真实文件与代码为第一事实来源核实，切勿凭摘要猜测。"
    )


def create_handoff_session(source: Session, summary_md: str) -> Session:
    """静态克隆原会话配置创建接力新会话，预装首轮已闭合交接上下文并落盘（花费 $0，不启动运行）"""
    source_meta = source.meta
    source_baseline = source_meta.get("baseline_effort", "")
    source_effort = source_meta.get("effort", "")

    # 思考强度对齐契约：新会话无历史 api_messages，baseline_effort 与 effort 一步对齐到原会话当前目标 effort；
    # 若原 baseline_effort == ""（即 default），两者均保持 ""
    if not source_baseline:
        cloned_effort = ""
    else:
        cloned_effort = "" if source_effort in (None, "", "default") else str(source_effort)
        if not cloned_effort:
            cloned_effort = str(source_baseline)

    cfg = {
        "workspace_dir": source_meta.get("workspace_dir", ""),
        "model": source_meta.get("model", ""),
        "provider": source_meta.get("provider", ""),
        "effort": cloned_effort,
        "tools": list(source_meta.get("tools") or []),
        "system_prompt": source_meta.get("system_prompt", ""),
    }

    title = make_handoff_title(source)
    next_session = Session.create(cfg, title=title)

    modified_files, read_files = extract_file_operations(source.api_messages)
    context_text = build_handoff_context_message(
        source.id, summary_md, modified_files, read_files
    )
    next_session.seed_closed_turn(context_text, HANDOFF_ACK_TEXT)
    next_session.save_meta()
    return next_session
