from datetime import datetime
import json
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


def submit(content: str) -> str:
    """提交单个问题到 Batch 端点，落盘 request.json 与 response.json，返回 custom_id"""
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

    if response_file.exists():
        return custom_id

    payload = {
        "endpoint": "/v1/chat/completions",
        "model": model,
        "requests": [
            {
                "custom_id": custom_id,
                "body": {
                    "model": model,
                    "messages": [{"role": "user", "content": content}],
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
