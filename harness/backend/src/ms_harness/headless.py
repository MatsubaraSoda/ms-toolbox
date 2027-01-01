"""无头 CLI 任务执行器：与 tools/subagent.py 完全同构，复用其报文格式化与状态判定逻辑。"""

import asyncio
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import sys

from ruamel.yaml import YAML

from ms_harness import kernel
from ms_harness.config import DEFAULT_EFFORT, VALID_EFFORTS, get_harness_config
from ms_harness.session import Session
from ms_harness.tools import (
    close_all_mcp_sessions,
    validate_mcp_servers,
    validate_skill_names,
    validate_tool_names,
)
from ms_harness.tools.subagent import (
    _find_session_id,
    _is_finished,
    _preflight,
    format_subagent_result,
    parse_subagent_report_header,
)
from ms_harness.tools.utils import ERROR_PREFIX

ALLOWED_TASK_KEYS = (
    "session_id",
    "prompt",
    "model",
    "provider",
    "effort",
    "workspace_dir",
    "tools",
    "skills",
    "mcp",
    "system_prompt",
    "title",
    "status_only",
)
_ALLOWED_TASK_KEY_SET = frozenset(ALLOWED_TASK_KEYS)

_STR_KEYS = (
    "session_id",
    "prompt",
    "model",
    "provider",
    "effort",
    "workspace_dir",
    "system_prompt",
    "title",
)


class _TaskError(Exception):
    """任务文件解析、参数校验或启动前预检失败（统一映射为退出码 2）。"""


@contextmanager
def _silence_stdio():
    """执行期间屏蔽底层模块的 print/traceback，确保 stdout/stderr 不污染标准报文。"""
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        yield


def _load_task_yaml(task_path: str | Path) -> dict:
    path = Path(task_path).expanduser()
    if not path.is_file():
        raise _TaskError(f"任务文件不存在：{path}")

    yaml = YAML(typ="safe")
    try:
        with path.open("r", encoding="utf-8") as f:
            data = yaml.load(f)
    except UnicodeDecodeError as e:
        raise _TaskError(f"任务文件编码错误（须为 UTF-8）：{path}（{e}）") from None
    except OSError as e:
        raise _TaskError(f"任务文件读取失败：{path}（{e}）") from None
    except Exception as e:
        mark = getattr(e, "problem_mark", None)
        where = f"第 {mark.line + 1} 行，" if mark else ""
        raise _TaskError(f"任务文件 YAML 解析异常：{path}（{where}{type(e).__name__}）") from None

    if not isinstance(data, dict):
        raise _TaskError("task.yaml 顶层必须是键值映射（YAML dict）。")

    unknown = [k for k in data if not isinstance(k, str) or k not in _ALLOWED_TASK_KEY_SET]
    if unknown:
        raise _TaskError(
            f"task.yaml 包含未知顶层键：{unknown}（合法键：{list(ALLOWED_TASK_KEYS)}）。"
        )
    return data


def _normalize_effort(raw_effort: str, *, allow_empty: bool) -> str:
    val = raw_effort.strip()
    if val == "":
        if allow_empty:
            return DEFAULT_EFFORT
        raise _TaskError(f"effort 不能为空（合法值：{list(VALID_EFFORTS)}）。")
    if val not in VALID_EFFORTS:
        raise _TaskError(f"effort={raw_effort!r} 非法（合法值：{list(VALID_EFFORTS)}）。")
    return val


def _normalize_tools(raw_tools: object) -> list[str]:
    try:
        return validate_tool_names(raw_tools)
    except (ValueError, RuntimeError, OSError) as e:
        raise _TaskError(str(e)) from None


def _normalize_skills(raw_skills: object) -> list[str]:
    try:
        return validate_skill_names(raw_skills)
    except (ValueError, RuntimeError, OSError) as e:
        raise _TaskError(str(e)) from None


def _normalize_mcp(raw_mcp: object) -> list[str]:
    try:
        return validate_mcp_servers(raw_mcp)
    except (ValueError, RuntimeError, OSError) as e:
        raise _TaskError(str(e)) from None


def _resolve_workspace_dir(raw_ws: str | None, *, default_cwd: bool) -> str:
    if raw_ws is None or raw_ws == "":
        if not default_cwd:
            raise _TaskError("workspace_dir 不能为空。")
        target = Path(os.getcwd()).resolve()
    else:
        target = Path(raw_ws).expanduser().resolve()
    if not target.is_dir():
        raise _TaskError(f"workspace_dir 目录不存在：{target}")
    return str(target)


def _parse_task(raw: dict) -> dict:
    for key in _STR_KEYS:
        if key in raw and raw[key] is not None and not isinstance(raw[key], str):
            raise _TaskError(f"字段 {key} 必须是字符串。")

    raw_status_only = raw.get("status_only")
    if raw_status_only is not None and not isinstance(raw_status_only, bool):
        raise _TaskError("字段 status_only 必须是布尔值（true / false）。")

    session_id = (raw.get("session_id") or "").strip()
    prompt = raw.get("prompt") or ""
    status_only = bool(raw_status_only)

    fields: dict = {}
    if raw.get("model") is not None:
        fields["model"] = raw["model"].strip()
    if raw.get("provider") is not None:
        fields["provider"] = raw["provider"].strip()
    if raw.get("effort") is not None:
        fields["effort"] = _normalize_effort(raw["effort"], allow_empty=not session_id)
    if raw.get("workspace_dir") is not None:
        fields["workspace_dir"] = raw["workspace_dir"].strip()
    if raw.get("tools") is not None:
        fields["tools"] = _normalize_tools(raw["tools"])
    if raw.get("skills") is not None:
        fields["skills"] = _normalize_skills(raw["skills"])
    if raw.get("mcp") is not None:
        fields["mcp"] = _normalize_mcp(raw["mcp"])
    if raw.get("system_prompt") is not None:
        fields["system_prompt"] = raw["system_prompt"]
    if raw.get("title") is not None:
        fields["title"] = raw["title"].strip()

    return {
        "session_id": session_id,
        "prompt": prompt,
        "status_only": status_only,
        "fields": fields,
    }


def _validate_effort_lock(session: Session, target_effort: str) -> None:
    baseline = session.meta.get("baseline_effort", "")
    if baseline == "":
        raise _TaskError(
            "该会话 baseline_effort 为空（历史旧存档），effort 已锁定不可修改。"
        )
    if target_effort not in VALID_EFFORTS:
        raise _TaskError(f"effort={target_effort!r} 非法（合法值：{list(VALID_EFFORTS)}）。")


async def _execute_task(task: dict) -> str:
    try:
        return await _execute_task_inner(task)
    finally:
        await close_all_mcp_sessions()


async def _execute_task_inner(task: dict) -> str:
    session_id = task["session_id"]
    prompt = task["prompt"]
    has_prompt = bool(prompt.strip())
    fields = task["fields"]

    if task["status_only"]:
        if not session_id:
            raise _TaskError("status_only: true 需要提供有效的 session_id。")
        target_id = _find_session_id(session_id)
        if target_id is None:
            raise _TaskError(f"未找到会话 '{session_id}'，请核对 session_id。")
        session = Session.load(target_id)
        return format_subagent_result(session)

    if not session_id:
        if not has_prompt:
            raise _TaskError("新建会话时 prompt 不能为空。")
        model = fields.get("model", "")
        if not model:
            raise _TaskError("新建会话时 model 不能为空。")
        workspace_dir = _resolve_workspace_dir(fields.get("workspace_dir"), default_cwd=True)

        cfg = {
            "workspace_dir": workspace_dir,
            "model": model,
            "provider": fields.get("provider", ""),
            "effort": fields.get("effort", DEFAULT_EFFORT),
            "tools": list(fields.get("tools", [])),
            "skills": list(fields.get("skills", [])),
            "mcp": list(fields.get("mcp", [])),
            "system_prompt": fields.get("system_prompt", ""),
        }
        try:
            session = Session.create(cfg, title=fields.get("title", ""))
        except (ValueError, RuntimeError, OSError) as e:
            raise _TaskError(str(e)) from None
        session.add_user_message(prompt)
        with _silence_stdio():
            error = await _preflight(session)
        if error:
            Session.delete(session.id)
            raise _TaskError(str(error).removeprefix(ERROR_PREFIX))

        with _silence_stdio():
            await kernel.run(session)
        return format_subagent_result(Session.load(session.id))

    target_id = _find_session_id(session_id)
    if target_id is None:
        raise _TaskError(f"未找到会话 '{session_id}'，请核对 session_id。")

    session = Session.load(target_id)
    if not has_prompt and _is_finished(session):
        return format_subagent_result(session)

    updates: dict = {}
    if "workspace_dir" in fields:
        updates["workspace_dir"] = _resolve_workspace_dir(
            fields["workspace_dir"], default_cwd=False
        )
    if "model" in fields:
        if not fields["model"]:
            raise _TaskError("model 不能为空。")
        updates["model"] = fields["model"]
    if "provider" in fields:
        updates["provider"] = fields["provider"]
    if "effort" in fields:
        _validate_effort_lock(session, fields["effort"])
        updates["effort"] = fields["effort"]
    if "tools" in fields:
        updates["tools"] = list(fields["tools"])
    if "skills" in fields:
        updates["skills"] = list(fields["skills"])
    if "mcp" in fields:
        updates["mcp"] = list(fields["mcp"])
    if "system_prompt" in fields:
        updates["system_prompt"] = fields["system_prompt"]
    if fields.get("title"):
        updates["title"] = fields["title"]

    if updates:
        orig_meta = dict(session.meta)
        mem_updates = {
            k: v
            for k, v in updates.items()
            if k not in ("effort", "baseline_effort", "total_cost")
        }
        session.meta.update(mem_updates)
        with _silence_stdio():
            error = await _preflight(session)
        session.meta = orig_meta
        if error:
            raise _TaskError(str(error).removeprefix(ERROR_PREFIX))
        try:
            session.update_config(updates)
        except ValueError as e:
            raise _TaskError(str(e)) from None

    if has_prompt:
        session.add_user_message(prompt)
    else:
        session.pop_interrupt()

    with _silence_stdio():
        await kernel.run(session)
    return format_subagent_result(Session.load(target_id))


def run_task_file(task_path: str | Path) -> int:
    """加载并执行无头 task.yaml，仅向 stdout 输出标准报文并返回退出码（0/1/2）。"""
    try:
        get_harness_config()
        raw = _load_task_yaml(task_path)
        task = _parse_task(raw)
        report = asyncio.run(_execute_task(task))
    except (_TaskError, RuntimeError) as e:
        msg = str(e).removeprefix(ERROR_PREFIX)
        print(f"错误：{msg}", file=sys.stderr)
        return 2

    header = parse_subagent_report_header(report)
    status = header[1] if header is not None else ""
    print(str(report))
    return 1 if status == "error" else 0
