import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import ms_toolbox.batch.client as client_mod
import ms_toolbox.batch.config as config_mod


@pytest.fixture
def isolated_batch_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """将 BATCH_DIR 隔离至临时目录，并写入测试用 config.yaml"""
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


def test_submit_plain_question(
    isolated_batch_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    post_mock = MagicMock(
        return_value=_mock_response({"id": "batch_001", "status": "validating"})
    )
    monkeypatch.setattr(client_mod.requests, "post", post_mock)

    cid = client_mod.submit("为什么天空是蓝色的？\n请简短回答。")

    task_dir = isolated_batch_dir / cid
    assert task_dir.is_dir()
    assert (task_dir / "question.md").read_text(encoding="utf-8") == (
        "为什么天空是蓝色的？\n请简短回答。"
    )

    meta = json.loads((task_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta == {"title": "为什么天空是蓝色的？", "attachment": None}

    req = json.loads((task_dir / "request.json").read_text(encoding="utf-8"))
    assert req["model"] == "test/model-v1"
    assert req["requests"][0]["custom_id"] == cid
    assert req["requests"][0]["body"]["messages"] == [
        {"role": "user", "content": "为什么天空是蓝色的？\n请简短回答。"}
    ]

    resp = json.loads((task_dir / "response.json").read_text(encoding="utf-8"))
    assert resp["id"] == "batch_001"
    assert resp["status"] == "validating"
    post_mock.assert_called_once()


def test_submit_with_duplicate_titles_and_markdown_attachment(
    isolated_batch_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src_md = tmp_path / "draft.md"
    src_md.write_text("# 草稿\n这是附件里的原始上下文。", encoding="utf-8")

    post_mock = MagicMock(
        side_effect=[
            _mock_response({"id": "batch_a", "status": "in_progress"}),
            _mock_response({"id": "batch_b", "status": "in_progress"}),
        ]
    )
    monkeypatch.setattr(client_mod.requests, "post", post_mock)

    # 连续两次使用相同的自定义标题，底层通过时间戳 + uuid4 区分
    cid1 = client_mod.submit("请审阅这份草稿", title="同名标题测试", attachment=src_md)
    cid2 = client_mod.submit("换个角度再审阅一次", title="同名标题测试", attachment=src_md)
    assert cid1 != cid2

    task_dir = isolated_batch_dir / cid1
    copied_att = task_dir / "assets" / "draft.md"
    assert copied_att.is_file()
    assert copied_att.read_text(encoding="utf-8") == "# 草稿\n这是附件里的原始上下文。"

    expected_content = (
        "请审阅这份草稿\n\n"
        '<file name="draft.md">\n'
        "# 草稿\n这是附件里的原始上下文。\n"
        "</file>"
    )
    assert (task_dir / "question.md").read_text(encoding="utf-8") == expected_content

    req = json.loads((task_dir / "request.json").read_text(encoding="utf-8"))
    assert req["requests"][0]["body"]["messages"][0]["content"] == expected_content

    meta = json.loads((task_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta == {"title": "同名标题测试", "attachment": "assets/draft.md"}


def test_submit_missing_attachment_raises_without_creating_task_dir(
    isolated_batch_dir: Path, tmp_path: Path
) -> None:
    missing = tmp_path / "not_exists.md"
    with pytest.raises(FileNotFoundError):
        client_mod.submit("问题", title="测试", attachment=missing)

    subdirs = [p for p in isolated_batch_dir.iterdir() if p.is_dir()]
    assert subdirs == []


def test_check_handles_503_and_writes_answer_on_completed(
    isolated_batch_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        client_mod.requests,
        "post",
        MagicMock(return_value=_mock_response({"id": "batch_99", "status": "validating"})),
    )
    cid = client_mod.submit("1+1等于几？", title="算术题")
    task_dir = isolated_batch_dir / cid

    # 1. 刚创建时服务端返回 503：应平滑返回旧状态，不抛异常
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
                                        {"message": {"role": "assistant", "content": "等于 **2**。"}}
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

    data_503 = client_mod.check(cid)
    assert data_503["status"] == "validating"
    assert not (task_dir / "answer.md").exists()

    # 2. 第二次查询变成 completed：更新 response.json 并落盘 answer.md
    data_done = client_mod.check(cid)
    assert data_done["status"] == "completed"
    assert (task_dir / "answer.md").read_text(encoding="utf-8") == "等于 **2**。"
    assert get_mock.call_count == 2

    # 3. 已处于终态后再次 check：不再发起任何网络请求
    client_mod.check(cid)
    assert get_mock.call_count == 2


def test_list_batches_and_get_batch_items_ordering_and_legacy_compat(
    isolated_batch_dir: Path,
) -> None:
    # 模拟一个没有 meta.json / question.md 的旧版本已完成目录
    legacy_dir = isolated_batch_dir / "20260410_120000_legacy"
    legacy_dir.mkdir()
    (legacy_dir / "request.json").write_text(
        json.dumps(
            {
                "requests": [
                    {"body": {"messages": [{"role": "user", "content": "旧版遗留问题首行\n第二行"}]}}
                ]
            }
        ),
        encoding="utf-8",
    )
    (legacy_dir / "response.json").write_text(
        json.dumps(
            {
                "id": "b_old",
                "status": "completed",
                "results": [{"response": {"body": {"choices": [{"message": {"content": "旧版回答"}}]}}}]
            }
        ),
        encoding="utf-8",
    )

    # 模拟一个较新的已完成任务和一个未完成任务
    done_newer = isolated_batch_dir / "20260416_100000_done"
    done_newer.mkdir()
    (done_newer / "meta.json").write_text(json.dumps({"title": "今日已完成"}), encoding="utf-8")
    (done_newer / "question.md").write_text("Q1", encoding="utf-8")
    (done_newer / "answer.md").write_text("A1", encoding="utf-8")
    (done_newer / "response.json").write_text(json.dumps({"id": "b_new", "status": "completed"}), encoding="utf-8")

    pending_dir = isolated_batch_dir / "20260415_090000_pending"
    pending_dir.mkdir()
    (pending_dir / "meta.json").write_text(json.dumps({"title": "昨日进行中"}), encoding="utf-8")
    (pending_dir / "question.md").write_text("Q2", encoding="utf-8")
    (pending_dir / "response.json").write_text(json.dumps({"id": "b_pen", "status": "in_progress"}), encoding="utf-8")

    # list_batches 默认只返回未完成任务
    assert client_mod.list_batches(show_done=False) == ["20260415_090000_pending"]

    # get_batch_items：未完成永远置顶；已完成组内按时间倒序（最新在前），且旧目录自动补齐 question.md / answer.md
    items = client_mod.get_batch_items(show_done=True)
    assert [it["custom_id"] for it in items] == [
        "20260415_090000_pending",
        "20260416_100000_done",
        "20260410_120000_legacy",
    ]
    assert items[0]["answer_md"] is None
    assert items[2]["title"] == "旧版遗留问题首行"
    assert items[2]["question_md"] == legacy_dir / "question.md"
    assert items[2]["answer_md"] == legacy_dir / "answer.md"
