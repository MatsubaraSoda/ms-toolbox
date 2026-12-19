import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import ms_toolbox.batch.client as client_mod
import ms_toolbox.batch.config as config_mod


@pytest.fixture
def isolated_batch_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """将 BATCH_DIR 隔离至临时沙盒目录，并写入测试用 config.yaml。"""
    batch_dir = tmp_path / "batch"
    batch_dir.mkdir(parents=True, exist_ok=True)
    (batch_dir / "config.yaml").write_text(
        'model: "test/model-v1"\n'
        'url: "https://mock.example.com/api/v1/batches"\n'
        'api_key: "sk-test-key"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(config_mod, "BATCH_DIR", batch_dir)
    monkeypatch.setattr(client_mod, "BATCH_DIR", batch_dir)
    return batch_dir


def _mock_response(json_data: dict, status_code: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_data
    resp.raise_for_status.return_value = None
    return resp


def test_submit(
    isolated_batch_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """测试“发”（submit）：验证多行提问提交与本地文件落盘契约。

    覆盖以下核心行为：
    1. 多行普通提问（含空行与引号）未填标题时，自动截取首行作为标题，并将完整多行正文无损落盘至 question.md 与 request.json。
    2. 附带 Markdown 附件时，原文件归档至任务目录 assets/ 下，并以 <file name="..."> 标签拼接到提问末尾。
    """
    post_mock = MagicMock(
        side_effect=[
            _mock_response({"id": "batch_001", "status": "validating"}),
            _mock_response({"id": "batch_002", "status": "in_progress"}),
        ]
    )
    monkeypatch.setattr(client_mod.requests, "post", post_mock)

    # 1. 普通多行提问（无自定义标题、无附件）
    multiline_question = (
        "为什么天空是蓝色的？\n"
        "\n"
        '请分点简短回答，并解释 "瑞利散射" 的基本原理。'
    )
    cid_plain = client_mod.submit(multiline_question)
    plain_dir = isolated_batch_dir / cid_plain
    assert (plain_dir / "question.md").read_text(encoding="utf-8") == multiline_question
    assert json.loads((plain_dir / "meta.json").read_text(encoding="utf-8")) == {
        "title": "为什么天空是蓝色的？",
        "attachment": None,
    }
    plain_req = json.loads((plain_dir / "request.json").read_text(encoding="utf-8"))
    assert plain_req["model"] == "test/model-v1"
    assert plain_req["requests"][0]["custom_id"] == cid_plain
    assert plain_req["requests"][0]["body"]["messages"] == [
        {"role": "user", "content": multiline_question}
    ]
    assert json.loads((plain_dir / "response.json").read_text(encoding="utf-8")) == {
        "id": "batch_001",
        "status": "validating",
    }

    # 2. 带自定义标题与 Markdown 附件的提问
    src_md = tmp_path / "draft.md"
    src_md.write_text("# 草稿\n附件上下文内容。", encoding="utf-8")

    cid_att = client_mod.submit("请审阅这份草稿", title="审阅草稿", attachment=src_md)
    att_dir = isolated_batch_dir / cid_att
    assert (att_dir / "assets" / "draft.md").read_text(encoding="utf-8") == (
        "# 草稿\n附件上下文内容。"
    )

    expected_content = (
        "请审阅这份草稿\n\n"
        '<file name="draft.md">\n'
        "# 草稿\n附件上下文内容。\n"
        "</file>"
    )
    assert (att_dir / "question.md").read_text(encoding="utf-8") == expected_content
    att_req = json.loads((att_dir / "request.json").read_text(encoding="utf-8"))
    assert att_req["requests"][0]["body"]["messages"][0]["content"] == expected_content
    assert json.loads((att_dir / "meta.json").read_text(encoding="utf-8")) == {
        "title": "审阅草稿",
        "attachment": "assets/draft.md",
    }
    assert post_mock.call_count == 2


def test_check(
    isolated_batch_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """测试“收”（check）：验证状态轮询容错、结果提取落盘与终态短路。

    覆盖以下核心行为：
    1. 任务刚创建遇到服务端 HTTP 503 时平滑返回旧状态，不抛异常。
    2. 状态变为 completed 时更新 response.json，并从嵌套响应中提取回答落盘 answer.md。
    3. 任务进入终态后再次调用 check() 直接返回本地数据，不再发起任何网络请求。
    """
    monkeypatch.setattr(
        client_mod.requests,
        "post",
        MagicMock(return_value=_mock_response({"id": "batch_99", "status": "validating"})),
    )
    cid = client_mod.submit("1+1等于几？", title="算术题")
    task_dir = isolated_batch_dir / cid

    get_mock = MagicMock(
        side_effect=[
            _mock_response({}, status_code=503),
            _mock_response(
                {
                    "id": "batch_99",
                    "status": "completed",
                    "results": [
                        {
                            "custom_id": cid,
                            "response": {
                                "body": {
                                    "choices": [
                                        {
                                            "message": {
                                                "role": "assistant",
                                                "content": "等于 **2**。",
                                            }
                                        }
                                    ]
                                }
                            },
                        }
                    ],
                }
            ),
        ]
    )
    monkeypatch.setattr(client_mod.requests, "get", get_mock)

    # 1. 首次查询遇到 503：平滑返回原状态，不生成 answer.md
    data_503 = client_mod.check(cid)
    assert data_503["status"] == "validating"
    assert not (task_dir / "answer.md").exists()

    # 2. 第二次查询完成：更新状态并落盘 answer.md
    data_done = client_mod.check(cid)
    assert data_done["status"] == "completed"
    assert (task_dir / "answer.md").read_text(encoding="utf-8") == "等于 **2**。"
    assert get_mock.call_count == 2

    # 3. 终态再次查询：0 网络请求
    client_mod.check(cid)
    assert get_mock.call_count == 2


def test_get_batch_items(isolated_batch_dir: Path) -> None:
    """测试“列”（list_batches & get_batch_items）：验证本地任务扫描与展示排序规则。

    覆盖以下核心行为：
    1. list_batches(show_done=False) 仅返回未进入终态的任务 custom_id。
    2. get_batch_items() 返回供界面展示的摘要列表：未完成任务永远置顶，同组内按提交时间倒序（最新在前），并准确关联 question.md 与 answer.md 路径。
    """
    tasks = [
        ("20260410_120000_done_old", "早期已完成", "completed", "Q_old", "A_old"),
        ("20260416_100000_done_new", "今日已完成", "completed", "Q_new", "A_new"),
        ("20260415_090000_pending", "昨日进行中", "in_progress", "Q_pen", None),
    ]
    for cid, title, status, q_text, a_text in tasks:
        tdir = isolated_batch_dir / cid
        tdir.mkdir()
        (tdir / "meta.json").write_text(
            json.dumps({"title": title}, ensure_ascii=False), encoding="utf-8"
        )
        (tdir / "question.md").write_text(q_text, encoding="utf-8")
        (tdir / "response.json").write_text(
            json.dumps({"id": f"id_{cid}", "status": status}), encoding="utf-8"
        )
        if a_text is not None:
            (tdir / "answer.md").write_text(a_text, encoding="utf-8")

    assert client_mod.list_batches(show_done=False) == ["20260415_090000_pending"]

    items = client_mod.get_batch_items(show_done=True)
    assert [it["custom_id"] for it in items] == [
        "20260415_090000_pending",
        "20260416_100000_done_new",
        "20260410_120000_done_old",
    ]
    assert items[0]["title"] == "昨日进行中"
    assert items[0]["is_done"] is False
    assert items[0]["question_md"] == isolated_batch_dir / "20260415_090000_pending" / "question.md"
    assert items[0]["answer_md"] is None

    assert items[1]["title"] == "今日已完成"
    assert items[1]["is_done"] is True
    assert items[1]["answer_md"] == isolated_batch_dir / "20260416_100000_done_new" / "answer.md"
