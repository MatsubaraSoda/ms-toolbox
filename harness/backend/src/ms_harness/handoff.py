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
    DEFAULT_EFFORT,
    DEFAULT_HANDOFF_TOKENS,
    VALID_EFFORTS,
    get_handoff_tokens,
    parse_handoff_tokens,
)
from ms_harness.session import Session, list_sessions, make_default_title
from ms_harness.tools.utils import (
    ERROR_PREFIX,
    TOOL_STOPPED_RESULT,
    UNCAUGHT_EXCEPTION_PREFIX,
)

PRICING_CLIFF_RATIO = 0.85
CONTEXT_LENGTH_RATIO = 0.80

RATCHET_STEP_TOKENS = 64000
RATCHET_MIN_HEADROOM = 8000
RATCHET_WINDOW_RATIO = 0.92

MAX_EXTRACTED_FILES = 40

HANDOFF_ACK_TEXT = "交接上下文与工作区文件足迹已就绪，请指示下一步任务。"
HANDOFF_CANCELLED_TOOL_RESULT = "已触发上下文水位自动交接，本次工具调用未执行。"

_CANCELLED_TOOL_RESULTS = frozenset({
    TOOL_STOPPED_RESULT,
    HANDOFF_CANCELLED_TOOL_RESULT,
})

HANDOFF_SUMMARY_PROMPT = (
    "[系统提示：上下文水位自动交接（Auto-Handoff）]\n"
    "当前会话上下文已达保护水位上限，系统将静态创建接力新会话延续工作。\n"
    "请在本轮停止调用任何工具，仅使用当前对话语言直接输出一份高保真、自包含的交接摘要（无寒暄客套）：\n"
    "- 仅记录上文已发生、已验证的客观事实，严禁推断或虚构未执行的步骤与结果；\n"
    "- 保留后续推进必需的精确文件路径、符号名（函数/类/常量）、关键报错或验证结论。\n\n"
    "请严格按以下四节结构输出：\n\n"
    "## 1. 目标与约束\n"
    "- 任务总目标、已确认需求及不可违背的工程边界与红线。\n\n"
    "## 2. 进展状态\n"
    "- **已完成（Done）**：已落盘或已验证的成果。\n"
    "- **进行中（In Progress）**：尚未收尾的工作及当前停驻点。\n"
    "- **阻塞项（Blocked）**：待解决问题、风险或待确认项（无则填“无”）。\n\n"
    "## 3. 关键决策与现场锚点\n"
    "- 已确定的技术方案与已排除的路线。\n"
    "- 精确文件路径、关键符号名、核心命令或测试/报错结果。\n\n"
    "## 4. 下一步行动\n"
    "- 按优先级列出接力会话可直接起步的具体步骤与验证方式。"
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
    if result_text.startswith((ERROR_PREFIX, UNCAUGHT_EXCEPTION_PREFIX)):
        return False
    return True


def extract_file_operations(
    api_messages: list[dict],
    ui_messages: list[dict] | None = None,
) -> tuple[list[str], list[str]]:
    """确定性扫描已执行的 read / write / edit 工具调用，返回 (modified_files, read_files)。

    规则：
    - 优先读取 ui_messages 中对应 call_id 的结构化 status（仅 status == "completed" 计入），零文案依赖；
    - 未传 ui_messages 或缺失映射时，回退至 api_messages 回执文本与共享协议常量判定；
    - modified_files 收录 write / edit 路径，read_files 收录仅 read（未出现在 modified_files）路径；
    - 各自保序去重，最多保留最近 40 条以防列表膨胀。
    """
    call_status: dict[str, str] = {}
    if ui_messages:
        for msg in ui_messages:
            if not isinstance(msg, dict):
                continue
            blocks = msg.get("blocks")
            if not isinstance(blocks, list):
                continue
            for block in blocks:
                if not isinstance(block, dict) or block.get("type") != "tool":
                    continue
                call_id = block.get("call_id")
                status = block.get("status")
                if isinstance(call_id, str) and call_id and isinstance(status, str) and status:
                    call_status[call_id] = status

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
            if not isinstance(call_id, str) or not call_id:
                continue
            if call_id in call_status:
                if call_status[call_id] != "completed":
                    continue
            elif call_id not in tool_results or not _is_executed_tool_result(tool_results[call_id]):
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
        sections.append("[源会话未输出文字交接摘要，请结合下方文件足迹与工作区真实文件核实当前现场]")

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
        "以上为源会话（Auto-Handoff）交接摘要与文件操作足迹。"
        "凡摘要未覆盖或存疑的细节，一律以工作区真实文件与代码为第一事实来源核实。"
    )


def create_handoff_session(source: Session, summary_md: str) -> Session:
    """静态克隆原会话配置创建接力新会话，预装首轮已闭合交接上下文并落盘（花费 $0，不启动运行）"""
    source_meta = source.meta
    source_baseline = str(source_meta.get("baseline_effort") or "").strip()
    source_effort = str(source_meta.get("effort") or "").strip()

    # 思考强度对齐契约：新会话无历史 api_messages，baseline_effort 与 effort 一步对齐到原会话当前目标 effort；
    # 若源会话为历史旧存档（baseline_effort == ""），维持双空原样以免突然向旧模型注入 reasoning
    preserve_legacy_empty = not source_baseline
    if preserve_legacy_empty:
        cloned_effort = DEFAULT_EFFORT
    elif source_effort in VALID_EFFORTS:
        cloned_effort = source_effort
    elif source_baseline in VALID_EFFORTS:
        cloned_effort = source_baseline
    else:
        cloned_effort = DEFAULT_EFFORT

    raw_source_skills = source_meta.get("skills")
    if raw_source_skills is None:
        cloned_skills = []
    elif isinstance(raw_source_skills, list):
        cloned_skills = list(raw_source_skills)
    else:
        cloned_skills = raw_source_skills

    cfg = {
        "workspace_dir": source_meta.get("workspace_dir", ""),
        "model": source_meta.get("model", ""),
        "provider": source_meta.get("provider", ""),
        "effort": cloned_effort,
        "tools": list(source_meta.get("tools") or []),
        "skills": cloned_skills,
        "mcp": list(source_meta.get("mcp") or []),
        "system_prompt": source_meta.get("system_prompt", ""),
    }

    title = make_handoff_title(source)
    next_session = Session.create(cfg, title=title)
    if preserve_legacy_empty:
        next_session.meta["effort"] = ""
        next_session.meta["baseline_effort"] = ""

    modified_files, read_files = extract_file_operations(source.api_messages, source.ui_messages)
    context_text = build_handoff_context_message(
        source.id, summary_md, modified_files, read_files
    )
    next_session.seed_closed_turn(context_text, HANDOFF_ACK_TEXT)
    next_session.save_meta()
    return next_session
