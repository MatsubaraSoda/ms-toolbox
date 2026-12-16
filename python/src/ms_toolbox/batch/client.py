from datetime import datetime
import json
from pathlib import Path
import shutil
import time
import uuid

import requests

from ms_toolbox.batch.config import BATCH_DIR, get_batch_config

TERMINAL_STATUSES = {"completed", "failed", "expired", "cancelled"}


def _extract_answer(data: dict) -> str | None:
    """从 completed 状态的响应字典中提取模型回答文本"""
    results = data.get("results")
    if not results:
        return None

    item = results[0]
    resp = item.get("response") or item.get("result") or item
    body = resp.get("body", resp) if isinstance(resp, dict) else {}
    choices = body.get("choices") or []
    if not choices:
        return None

    message = choices[0].get("message") or {}
    content = message.get("content")
    return content if isinstance(content, str) else None


def _extract_request_content(task_dir: Path) -> str:
    """从旧目录的 request.json 中回退提取提问正文"""
    req_file = task_dir / "request.json"
    if not req_file.exists():
        return ""
    try:
        req_data = json.loads(req_file.read_text(encoding="utf-8"))
        msgs = req_data.get("requests", [{}])[0].get("body", {}).get("messages", [])
        if msgs and isinstance(msgs[0].get("content"), str):
            return msgs[0]["content"]
    except (OSError, json.JSONDecodeError, IndexError, KeyError, TypeError):
        return ""
    return ""


def _resolve_title(title: str, content: str, custom_id: str) -> str:
    """优先使用自定义标题；未填写时取问题首行摘要兜底"""
    clean = title.strip()
    if clean:
        return clean
    for line in content.splitlines():
        stripped = line.strip().lstrip("#").strip()
        if stripped:
            return stripped[:30] + ("..." if len(stripped) > 30 else "")
    return custom_id


def _build_question_content(content: str, attachment_file: Path | None) -> str:
    """将用户输入的问题与可选的文本附件按简洁 XML 格式拼接"""
    if attachment_file is None:
        return content

    att_text = attachment_file.read_text(encoding="utf-8")
    file_block = f'<file name="{attachment_file.name}">\n{att_text}\n</file>'
    body = content.rstrip()
    if not body:
        return file_block
    return f"{body}\n\n{file_block}"


def submit(
    content: str,
    *,
    title: str = "",
    attachment: str | Path | None = None,
) -> str:
    """提交单个问题到 Batch 端点，归档附件与 question.md / meta.json / request.json / response.json"""
    att_path: Path | None = None
    if attachment is not None and str(attachment).strip() != "":
        att_path = Path(attachment)
        if not att_path.is_file():
            raise FileNotFoundError(f"未找到附件文件: {att_path}")

    cfg = get_batch_config()
    model = cfg["model"]
    url = cfg["url"].rstrip("/")
    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }

    time_str = datetime.now().strftime("%Y%m%d_%H%M%S")
    custom_id = f"{time_str}_{uuid.uuid4()}"

    task_dir = BATCH_DIR / custom_id
    task_dir.mkdir(parents=True, exist_ok=True)

    request_file = task_dir / "request.json"
    response_file = task_dir / "response.json"
    question_file = task_dir / "question.md"
    meta_file = task_dir / "meta.json"

    if response_file.exists():
        return custom_id

    saved_attachment: str | None = None
    if att_path is not None:
        assets_dir = task_dir / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        dest_att = assets_dir / att_path.name
        shutil.copy2(att_path, dest_att)
        saved_attachment = f"assets/{att_path.name}"

    final_content = _build_question_content(content, att_path)
    resolved_title = _resolve_title(title, content, custom_id)

    meta_file.write_text(
        json.dumps(
            {"title": resolved_title, "attachment": saved_attachment},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    question_file.write_text(final_content, encoding="utf-8")

    payload = {
        "endpoint": "/v1/chat/completions",
        "model": model,
        "requests": [
            {
                "custom_id": custom_id,
                "body": {
                    "model": model,
                    "messages": [{"role": "user", "content": final_content}],
                },
            }
        ],
    }
    request_file.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    resp = requests.post(url=url, headers=headers, json=payload, timeout=60)
    resp.raise_for_status()
    data = resp.json()

    response_file.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return custom_id


def check(custom_id: str) -> dict:
    """查询指定 custom_id 的最新状态并更新 response.json，若完成则落盘 answer.md"""
    task_dir = BATCH_DIR / custom_id
    response_file = task_dir / "response.json"
    answer_file = task_dir / "answer.md"

    if not response_file.exists():
        raise FileNotFoundError(f"未找到已提交的响应记录: {response_file}")

    data = json.loads(response_file.read_text(encoding="utf-8"))

    # 已处于终态时无需再次发起网络请求
    if data.get("status") in TERMINAL_STATUSES:
        if data.get("status") == "completed" and not answer_file.exists():
            answer = _extract_answer(data)
            if answer is not None:
                answer_file.write_text(answer, encoding="utf-8")
        return data

    cfg = get_batch_config()
    url = cfg["url"].rstrip("/")
    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }
    batch_id = data["id"]

    resp = requests.get(url=f"{url}/{batch_id}", headers=headers, timeout=30)
    if resp.status_code == 503:
        print(f"[{custom_id}] 任务刚创建，等待服务端同步 (503)...")
        return data

    resp.raise_for_status()
    data = resp.json()

    response_file.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    if data.get("status") == "completed":
        answer = _extract_answer(data)
        if answer is not None:
            answer_file.write_text(answer, encoding="utf-8")

    return data


def wait(custom_id: str, interval: int = 10) -> dict:
    """循环调用 check 直到任务进入终态，自动容忍瞬时网络抖动与服务端 5xx"""
    while True:
        try:
            data = check(custom_id)
        except requests.HTTPError as exc:
            code = exc.response.status_code if exc.response is not None else 0
            if code != 429 and code < 500:
                raise
            print(f"[{custom_id}] 服务端临时错误 (HTTP {code})，{interval}s 后重试...")
            time.sleep(interval)
            continue
        except requests.RequestException as exc:
            print(f"[{custom_id}] 网络抖动 ({exc.__class__.__name__})，{interval}s 后重试...")
            time.sleep(interval)
            continue

        status = data.get("status", "unknown")
        print(f"[{custom_id}] status: {status}")

        if status in TERMINAL_STATUSES:
            if status == "failed":
                print(f"[{custom_id}] 任务失败: {data.get('error')}")
            return data

        time.sleep(interval)


def list_batches(show_done: bool = False) -> list[str]:
    """列出本地已提交的 Batch 任务 custom_id；默认仅返回未完成任务（全部完成时为空列表）"""
    if not BATCH_DIR.exists():
        return []

    items: list[tuple[bool, str]] = []
    for entry in BATCH_DIR.iterdir():
        if not entry.is_dir():
            continue

        response_file = entry / "response.json"
        if not response_file.exists():
            continue

        data = json.loads(response_file.read_text(encoding="utf-8"))
        status = data.get("status", "unknown")
        is_done = status in TERMINAL_STATUSES

        if not show_done and is_done:
            continue

        items.append((is_done, entry.name))

    # False < True：未完成的排在前面，已完成的排在后面；同组按时间（目录名）排序
    items.sort()
    return [custom_id for _, custom_id in items]


def get_batch_items(show_done: bool = True) -> list[dict]:
    """读取本地已提交任务的展示摘要（未完成置顶，同组内按时间倒序排列）"""
    if not BATCH_DIR.exists():
        return []

    records: list[dict] = []
    for entry in BATCH_DIR.iterdir():
        if not entry.is_dir():
            continue

        response_file = entry / "response.json"
        if not response_file.exists():
            continue

        try:
            resp_data = json.loads(response_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue

        status = resp_data.get("status", "unknown")
        is_done = status in TERMINAL_STATUSES
        if not show_done and is_done:
            continue

        custom_id = entry.name
        question_file = entry / "question.md"
        answer_file = entry / "answer.md"
        meta_file = entry / "meta.json"

        # 兼容早期未落盘 question.md 的旧任务目录
        if not question_file.exists():
            fallback_q = _extract_request_content(entry)
            if fallback_q:
                question_file.write_text(fallback_q, encoding="utf-8")

        if status == "completed" and not answer_file.exists():
            answer = _extract_answer(resp_data)
            if answer is not None:
                answer_file.write_text(answer, encoding="utf-8")

        title = ""
        if meta_file.exists():
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
                title = str(meta.get("title") or "").strip()
            except (OSError, json.JSONDecodeError):
                title = ""

        if not title:
            fallback_content = (
                question_file.read_text(encoding="utf-8")
                if question_file.exists()
                else _extract_request_content(entry)
            )
            title = _resolve_title("", fallback_content, custom_id)

        records.append(
            {
                "custom_id": custom_id,
                "title": title,
                "status": status,
                "is_done": is_done,
                "question_md": question_file if question_file.exists() else None,
                "answer_md": answer_file if answer_file.exists() else None,
            }
        )

    # 未完成在前 (is_done=False)，已完成在后 (is_done=True)；同组按时间戳倒序（最新在前）
    records.sort(key=lambda item: item["custom_id"], reverse=True)
    records.sort(key=lambda item: item["is_done"])
    return records
