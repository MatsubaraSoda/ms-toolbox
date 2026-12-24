"""会话统一队列：持久化于 sessions/<id>/queue.json。

独立于 Session 实例（不触碰 meta/messages），避免与运行中的会话争写。
所有函数都是同步的且只应在事件循环线程调用，函数内部无 await，因此天然原子。
调度与唤醒规则见 kernel.py。
"""

import json
import os
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from ms_toolbox.harness.config import get_sessions_dir
from ms_toolbox.harness.session import QUEUE_FILENAME, save_asset_files

KINDS = ("user", "notification")


def _path(session_id: str) -> Path:
    return get_sessions_dir() / session_id / QUEUE_FILENAME


def _write(session_id: str, items: list[dict]):
    path = _path(session_id)
    if not items:
        path.unlink(missing_ok=True)
        return
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def list_items(session_id: str) -> list[dict]:
    """按入队顺序返回待处理项"""
    path = _path(session_id)
    if not path.is_file():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def enqueue(session_id: str, item: dict) -> dict:
    """入队并返回规范化后的项；同 id 仍在排队时直接返回原项（幂等）。

    若携带 base64 附件 `files`，此处即落盘到会话 assets/，队列中只保存文件名。
    """
    kind = item.get("kind", "user")
    if kind not in KINDS:
        raise ValueError(f"未知的队列项类型: {kind}")
    session_dir = get_sessions_dir() / session_id
    if not (session_dir / "meta.json").is_file():
        raise FileNotFoundError(f"会话不存在: {session_id}")

    items = list_items(session_id)
    item_id = str(item.get("id") or uuid.uuid4())
    for existing in items:
        if existing["id"] == item_id:
            return existing

    stored = {
        "id": item_id,
        "kind": kind,
        "content": str(item.get("content") or ""),
        "created_at": item.get("created_at") or datetime.now().isoformat(timespec="seconds"),
    }
    assets = list(item.get("assets") or [])
    if item.get("files"):
        assets += save_asset_files(session_dir / "assets", item["files"])
    if assets:
        stored["assets"] = assets
    for key in ("child_session_id", "child_title", "status"):
        if item.get(key) is not None:
            stored[key] = item[key]

    _write(session_id, [*items, stored])
    return stored


def withdraw(session_id: str, item_id: str) -> dict | None:
    """撤回未消费的项；已消费或不存在返回 None"""
    items = list_items(session_id)
    for index, item in enumerate(items):
        if item["id"] == item_id:
            items.pop(index)
            _write(session_id, items)
            return item
    return None


def has_user_item(session_id: str) -> bool:
    return any(item["kind"] == "user" for item in list_items(session_id))


def drain(session_id: str, commit: Callable[[list[dict]], None]) -> list[dict]:
    """全量取出（user 在前、notification 在后，同类保序）。

    先调用 commit 落盘消费方，成功后才清空队列，commit 抛错时消息不丢失。
    """
    items = sorted(list_items(session_id), key=lambda item: KINDS.index(item["kind"]))
    if items:
        commit(items)
        clear(session_id)
    return items


def clear(session_id: str):
    _path(session_id).unlink(missing_ok=True)
