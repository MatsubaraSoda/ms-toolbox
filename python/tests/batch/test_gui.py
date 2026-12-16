import ctypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import psutil
import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="Windows GUI 自动化测试仅在 win32 平台运行"
)

if sys.platform == "win32":
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass

from pywinauto import Desktop  # noqa: E402
from pywinauto.timings import wait_until_passes  # noqa: E402


class _MockBatchState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.post_payloads: list[dict] = []
        self.get_count: int = 0
        self.next_status: str = "in_progress"
        self.answer_text: str = "# 自动测试回答\n\n任务已顺利完成！"


@pytest.fixture
def mock_batch_server():
    """启动本地微型 HTTP 服务模拟 OpenRouter /api/v1/batches 端点"""
    state = _MockBatchState()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            pass  # 保持 pytest 输出清爽

        def _send_json(self, code: int, payload: dict) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            with state.lock:
                state.post_payloads.append(body)
                idx = len(state.post_payloads)
            self._send_json(200, {"id": f"batch_mock_{idx}", "status": "in_progress"})

        def do_GET(self) -> None:
            batch_id = self.path.rstrip("/").split("/")[-1]
            with state.lock:
                state.get_count += 1
                status = state.next_status
                ans = state.answer_text

            if status == "completed":
                self._send_json(
                    200,
                    {
                        "id": batch_id,
                        "status": "completed",
                        "results": [
                            {
                                "response": {
                                    "body": {
                                        "choices": [
                                            {"message": {"role": "assistant", "content": ans}}
                                        ]
                                    }
                                }
                            }
                        ],
                    },
                )
            else:
                self._send_json(200, {"id": batch_id, "status": status})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        yield f"http://{host}:{port}/api/v1/batches", state
    finally:
        server.shutdown()
        server.server_close()


def _terminate_tree(proc: subprocess.Popen) -> None:
    """按记录的根 PID 安全清理测试启动的整棵 GUI 子进程树"""
    if proc.poll() is not None:
        return
    try:
        root = psutil.Process(proc.pid)
        children = root.children(recursive=True)
        for child in children:
            try:
                child.terminate()
            except psutil.NoSuchProcess:
                pass
        root.terminate()
        psutil.wait_procs([root, *children], timeout=3)
    except psutil.NoSuchProcess:
        pass


def _find_window_for_proc(proc: subprocess.Popen, title: str):
    root = psutil.Process(proc.pid)
    pids = {p.pid for p in [root, *root.children(recursive=True)]}
    return next(
        w for w in Desktop(backend="uia").windows(title=title) if w.process_id() in pids
    )


def _script_command(script_name: str, module_name: str) -> list[str]:
    exe = Path(sys.executable).with_name(f"{script_name}.exe")
    if exe.exists():
        return [str(exe)]
    return [sys.executable, "-m", module_name]


def test_e2e_batch_ask_and_batch_list_gui(tmp_path: Path, mock_batch_server) -> None:
    """端到端验证：batch-ask 填表提交(仅 POST) -> batch-list 自动心跳更新、终态休眠、打开 md 与关窗停止"""
    server_url, state = mock_batch_server

    batch_dir = tmp_path / "batch_data"
    batch_dir.mkdir()
    (batch_dir / "config.yaml").write_text(
        f'model: "test/e2e-model"\nurl: "{server_url}"\napi_key: "sk-e2e"\n',
        encoding="utf-8",
    )

    sample_att = tmp_path / "context.md"
    sample_att.write_text("附件要点：Batch 模式半价且吞吐高。", encoding="utf-8")

    open_record = tmp_path / "opened_files.log"
    env = {
        **os.environ,
        "MS_TOOLBOX_BATCH_DIR": str(batch_dir),
        "MS_TOOLBOX_BATCH_HEARTBEAT_MS": "450",
        "MS_TOOLBOX_OPEN_MD_RECORD": str(open_record),
    }

    # =========================================================================
    # 第一阶段：启动 batch-ask 窗口，填入标题、附件、问题并提交
    # =========================================================================
    ask_proc = subprocess.Popen(
        _script_command("batch-ask", "ms_toolbox.batch.gui_ask"),
        env=env,
    )
    try:
        ask_win = wait_until_passes(
            15, 0.25, _find_window_for_proc, (StopIteration, psutil.Error), ask_proc, "Batch 提问"
        )
        
        edits = ask_win.descendants(control_type="Edit")
        assert len(edits) >= 3
        edit_title, edit_att, edit_question = edits[0], edits[1], edits[2]

        edit_title.set_edit_text("E2E 自动化提问标题")
        edit_att.set_edit_text(str(sample_att))
        edit_question.set_edit_text("请结合附件回答 Batch 模式的优势。")

        btn_start = next(
            b for b in ask_win.descendants(control_type="Button") if b.window_text() == "开始"
        )
        btn_start.invoke()

        popup = (
            Desktop(backend="win32")
            .window(process=ask_win.process_id(), title="运行完成")
            .wait("visible", timeout=15)
        )
        popup.close()

        wait_until_passes(
            5,
            0.2,
            lambda: next(
                x for x in ask_win.descendants() if "提交成功！custom_id:" in x.window_text()
            ),
            (StopIteration,),
        )
    finally:
        _terminate_tree(ask_proc)

    # 验证窗口 1 严格只发了 1 次 POST，0 次 GET，且本地归档齐全
    assert len(state.post_payloads) == 1
    assert state.get_count == 0

    task_dirs = [p for p in batch_dir.iterdir() if p.is_dir()]
    assert len(task_dirs) == 1
    task_dir = task_dirs[0]
    assert (task_dir / "assets" / "context.md").is_file()
    assert '<file name="context.md">' in (task_dir / "question.md").read_text(encoding="utf-8")

    # =========================================================================
    # 第二阶段：启动 batch-list 窗口，验证自动心跳刷新、终态静默休眠、打开 md 及关窗退出
    # =========================================================================
    list_proc = subprocess.Popen(
        _script_command("batch-list", "ms_toolbox.batch.gui_list"),
        env=env,
    )
    try:
        list_win = wait_until_passes(
            15, 0.25, _find_window_for_proc, (StopIteration, psutil.Error), list_proc, "Batch 列表"
        )
        
        # 初始状态为 in_progress，「回答」按钮应处于禁用状态
        assert any(x.window_text() == "E2E 自动化提问标题" for x in list_win.descendants())
        btn_ans_initial = next(
            b for b in list_win.descendants(control_type="Button") if b.window_text() == "回答"
        )
        assert not btn_ans_initial.is_enabled()

        # 将服务端状态切换为 completed，无需人工点击，等待自动心跳将其拉取并刷新 UI
        with state.lock:
            state.next_status = "completed"

        def _assert_ui_completed():
            assert any(x.window_text() == "completed" for x in list_win.descendants())
            btn_a = next(
                b for b in list_win.descendants(control_type="Button") if b.window_text() == "回答"
            )
            assert btn_a.is_enabled()
            return btn_a

        btn_ans_ready = wait_until_passes(8, 0.25, _assert_ui_completed, (AssertionError, StopIteration))
        assert (task_dir / "answer.md").is_file()

        # 验证全部任务进入终态后，心跳自动休眠（不再继续发送 GET 请求）
        time.sleep(0.2)
        with state.lock:
            gets_at_done = state.get_count
        time.sleep(1.1)  # 跨越 2 个以上心跳周期
        with state.lock:
            assert state.get_count == gets_at_done

        # 点击「提问」与「回答」按钮，验证准确触发对应 Markdown 文件打开
        btn_q = next(
            b for b in list_win.descendants(control_type="Button") if b.window_text() == "提问"
        )
        btn_q.invoke()
        btn_ans_ready.invoke()

        wait_until_passes(
            3,
            0.15,
            lambda: assert_opened_both(open_record, task_dir),
            (AssertionError, FileNotFoundError),
        )

        # 点击「关闭」按钮：验证窗口关闭后进程干净自然退出，后台无残留
        btn_close = next(
            b for b in list_win.descendants(control_type="Button") if b.window_text() == "关闭"
        )
        btn_close.invoke()
        exit_code = list_proc.wait(timeout=5)
        assert exit_code == 0
    finally:
        _terminate_tree(list_proc)


def assert_opened_both(record_file: Path, task_dir: Path) -> None:
    lines = [Path(line.strip()) for line in record_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert (task_dir / "question.md") in lines
    assert (task_dir / "answer.md") in lines
