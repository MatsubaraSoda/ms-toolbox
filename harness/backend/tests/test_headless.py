"""无头 CLI 入口（main.py）与同构任务执行器（headless.py）单元测试。"""

import os
from pathlib import Path
import subprocess
import sys

import pytest

from ms_harness import catalog, kernel, main
from ms_harness.config import get_harness_config, get_sessions_dir
from ms_harness.session import Session
from ms_harness.tools.subagent import (
    format_subagent_result,
    parse_subagent_report_header,
)


def _write_task(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def _install_fake_loop(monkeypatch: pytest.MonkeyPatch, handler):
    calls: list[dict] = []

    async def _fake_run_agent_loop(session, on_update=None, on_delta=None, hooks=None):
        calls.append({
            "session_id": session.id,
            "meta": dict(session.meta),
            "api_len": len(session.api_messages),
            "last_user": session.ui_messages[-1]["content"]
            if session.ui_messages and session.ui_messages[-1]["role"] == "user"
            else (
                session.ui_messages[-2]["content"]
                if len(session.ui_messages) >= 2
                else ""
            ),
            "had_interrupt": session.get_interrupt() is not None,
        })
        await handler(session, on_update=on_update)

    monkeypatch.setattr(kernel, "run_agent_loop", _fake_run_agent_loop)
    return calls


async def _append_text(session: Session, text: str, on_update=None) -> None:
    if not session.ui_messages or session.ui_messages[-1]["role"] != "assistant":
        session.ui_messages.append({"role": "assistant", "blocks": []})
    session.ui_messages[-1]["blocks"].append({"type": "text", "content": text})
    session.save_messages()
    if on_update:
        await on_update()


def test_default_max_steps_is_zero_and_blank_falls_back_to_zero(
    isolated_msh_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_llm,
    make_session,
):
    import asyncio

    assert get_harness_config()["max_steps"] == 0

    # 显式留空 max_steps: 同样视为 0（不限步数），可连续执行 6 步而不触发 max_steps
    (isolated_msh_home / "config.yaml").write_text(
        "port: 8000\nmax_steps:\nstream: false\n"
        "url: http://127.0.0.1:9/v1/chat/completions\n",
        encoding="utf-8",
    )
    ws = isolated_msh_home.parent / "ws_blank"
    ws.mkdir(exist_ok=True)
    target = ws / "a.txt"
    target.write_text("ok", encoding="utf-8")

    for i in range(6):
        fake_llm.push_tool_call("read", {"path": str(target)}, call_id=f"c{i}")
    fake_llm.push_text("all done")

    session = make_session(prompt="read 6 times", tools=["read"])
    asyncio.run(kernel.run(session))
    reloaded = Session.load(session.id)
    assert reloaded.get_interrupt() is None
    assert reloaded.ui_messages[-1]["blocks"][-1]["content"] == "all done"


def test_empty_args_and_help_print_manual_without_starting_webui(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    from ms_harness.headless import ALLOWED_TASK_KEYS

    assert len(ALLOWED_TASK_KEYS) == 12
    assert ALLOWED_TASK_KEYS.index("tools") < ALLOWED_TASK_KEYS.index("skills") < ALLOWED_TASK_KEYS.index("mcp")

    started = []
    monkeypatch.setattr(
        "ms_harness.webui.start_webui",
        lambda port: started.append(port),
    )

    main.run([])
    out = capsys.readouterr().out
    assert started == []
    assert "--webui [PORT]" in out
    assert "--task <task.yaml>" in out
    assert "task.yaml" in out
    assert 'effort: "medium"' in out
    assert 'effort: "default"' not in out
    assert "12 个顶层键" in out
    assert "11 个顶层键" not in out
    assert "内置 5 原语（read / write / edit / shell / subagent）" in out
    assert "内置 6 原语" not in out
    assert "skills: []" in out
    assert out.index("tools:") < out.index("skills: []") < out.index("mcp: []")
    assert "退出码" in out

    with pytest.raises(SystemExit) as exc:
        main.run(["--help"])
    assert exc.value.code == 0
    help_out = capsys.readouterr().out
    assert started == []
    assert "--webui" in help_out
    assert "--task" in help_out


def test_webui_and_port_dispatch(monkeypatch: pytest.MonkeyPatch):
    started = []
    monkeypatch.setattr(
        "ms_harness.webui.start_webui",
        lambda port: started.append(port),
    )

    main.run(["--webui"])
    main.run(["--webui", "0"])
    main.run(["--webui", "9123"])
    main.run(["--port", "9456"])
    assert started == [8000, 8000, 9123, 9456]


@pytest.mark.parametrize(
    "argv",
    [
        ["--task", "a.yaml", "--webui"],
        ["--webui", "--task", "a.yaml"],
        ["--task", "a.yaml", "--port", "8080"],
        ["--webui", "8080", "--port", "9090"],
    ],
)
def test_mutually_exclusive_cli_flags_exit_2(
    argv: list[str],
    capsys: pytest.CaptureFixture[str],
):
    with pytest.raises(SystemExit) as exc:
        main.run(argv)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("错误：")


@pytest.mark.parametrize(
    ("name", "yaml_text", "expected_substr"),
    [
        ("empty", "", "顶层必须是键值映射"),
        ("list_root", "- foo\n", "顶层必须是键值映射"),
        ("unknown_key", "model: test-model\nprompt: hi\nmodle: typo\n", "未知顶层键"),
        ("missing_prompt", "model: test-model\n", "prompt 不能为空"),
        ("missing_model", "prompt: hi\n", "model 不能为空"),
        ("bad_effort", "model: test-model\nprompt: hi\neffort: turbo\n", "effort='turbo' 非法"),
        ("default_effort_rejected", "model: test-model\nprompt: hi\neffort: default\n", "effort='default' 非法"),
        ("bad_tools", "model: test-model\nprompt: hi\ntools: [read, nonexistent]\n", "未知工具名"),
        ("skill_in_tools", "model: test-model\nprompt: hi\ntools: [read, skill]\n", "未知工具名"),
        ("bad_tools_type", "model: test-model\nprompt: hi\ntools: read\n", "字符串列表"),
        ("bad_skills_type", "model: test-model\nprompt: hi\nskills: alpha\n", "字符串列表"),
        ("bad_skills_item_type", "model: test-model\nprompt: hi\nskills: [123]\n", "非空字符串"),
        ("bad_skills_empty_str", 'model: test-model\nprompt: hi\nskills: [""]\n', "非空字符串"),
        ("bad_skills_whitespace", 'model: test-model\nprompt: hi\nskills: [" alpha "]\n', "首尾空白"),
        ("bad_skills_duplicate", "model: test-model\nprompt: hi\nskills: [alpha, alpha]\n", "重复"),
        ("bad_skills_unknown", "model: test-model\nprompt: hi\nskills: [ghost]\n", "不可用的 skill"),
        ("bad_workspace", "model: test-model\nprompt: hi\nworkspace_dir: ./no_such_dir_xyz\n", "目录不存在"),
        ("bad_status_only_no_id", "status_only: true\n", "有效的 session_id"),
        ("status_only_missing", "status_only: true\nsession_id: ../escape\n", "未找到会话"),
    ],
)
def test_task_yaml_validation_errors_exit_2(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    name: str,
    yaml_text: str,
    expected_substr: str,
):
    task_file = _write_task(tmp_path / f"{name}.yaml", yaml_text)
    with pytest.raises(SystemExit) as exc:
        main.run(["--task", str(task_file)])
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("错误：")
    assert expected_substr in captured.err
    assert list(get_sessions_dir().iterdir()) == []


def test_missing_task_file_and_corrupted_config_exit_2(
    isolated_msh_home: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    with pytest.raises(SystemExit) as exc:
        main.run(["--task", str(tmp_path / "missing.yaml")])
    assert exc.value.code == 2
    assert "任务文件不存在" in capsys.readouterr().err

    (isolated_msh_home / "config.yaml").write_text(":::invalid: [yaml", encoding="utf-8")
    task_file = _write_task(tmp_path / "ok.yaml", "model: test-model\nprompt: hi\n")
    with pytest.raises(SystemExit) as exc:
        main.run(["--task", str(task_file)])
    assert exc.value.code == 2
    assert "配置文件解析异常" in capsys.readouterr().err


def test_preflight_failure_deletes_new_session_and_exits_2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    def _boom(model_id: str):
        raise ValueError(f"模型不存在: {model_id}")

    monkeypatch.setattr(catalog, "get_model_modalities", _boom)
    task_file = _write_task(
        tmp_path / "preflight_fail.yaml",
        "model: openrouter/missing-model\nprompt: hello\n",
    )

    with pytest.raises(SystemExit) as exc:
        main.run(["--task", str(task_file)])
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "模型不存在" in captured.err
    assert list(get_sessions_dir().iterdir()) == []


def test_new_session_completed_report_is_pure_and_isomorphic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    ws = tmp_path / "ws"
    ws.mkdir()

    # 任意 OpenRouter 模型不受 subagents.yaml 限制（此处 subagents.yaml 为空）
    catalog.MODEL_MODALITIES["vendor/any-model"] = {"text", "image"}

    async def _handler(session: Session, on_update=None):
        print("NOISY_INTERNAL_STDOUT_SHOULD_NOT_LEAK")
        print("NOISY_INTERNAL_STDERR_SHOULD_NOT_LEAK", file=sys.stderr)
        await _append_text(session, "最终结论：已完成检查。", on_update)

    calls = _install_fake_loop(monkeypatch, _handler)
    task_file = _write_task(
        tmp_path / "new.yaml",
        f"""
title: "无头测试"
model: "vendor/any-model"
provider: "deepinfra/fp8"
effort: "high"
workspace_dir: "{ws.as_posix()}"
tools:
  - read
  - shell
system_prompt: "保持简洁"
prompt: |
  执行检查任务
""",
    )

    main.run(["--task", str(task_file)])
    captured = capsys.readouterr()
    assert captured.err == ""
    assert "NOISY_INTERNAL_" not in captured.out

    report = captured.out.rstrip("\n")
    header = parse_subagent_report_header(report)
    assert header is not None
    sid, status = header
    assert status == "completed"
    assert report == format_subagent_result(Session.load(sid))

    assert len(calls) == 1
    meta = calls[0]["meta"]
    assert meta["model"] == "vendor/any-model"
    assert meta["provider"] == "deepinfra/fp8"
    assert meta["effort"] == "high"
    assert meta["baseline_effort"] == "high"
    assert meta["tools"] == ["read", "shell"]
    assert meta["skills"] == []
    assert meta["mcp"] == []
    meta_keys = list(meta.keys())
    assert meta_keys.index("tools") < meta_keys.index("skills") < meta_keys.index("mcp")
    assert meta["workspace_dir"] == str(ws.resolve())
    assert meta["system_prompt"] == "保持简洁"
    assert meta["title"] == "无头测试"


def test_headless_scoped_skills_create_resume_clear_and_legacy_compat(
    isolated_msh_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    import json

    skills_root = tmp_path / "skills"
    for name, desc in (("alpha", "Alpha skill"), ("beta", "Beta skill")):
        d = skills_root / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"---\ndescription: {desc}\n---\n# {name}\n", encoding="utf-8")
    cfg_path = isolated_msh_home / "config.yaml"
    cfg_lines = cfg_path.read_text(encoding="utf-8").splitlines()
    cfg_path.write_text(
        "\n".join(
            f"skills_dir: {skills_root}" if line.startswith("skills_dir:") else line
            for line in cfg_lines
        )
        + "\n",
        encoding="utf-8",
    )

    ws = tmp_path / "ws"
    ws.mkdir()

    async def _handler(sess: Session, on_update=None):
        await _append_text(sess, f"skills={sess.meta['skills']}", on_update)

    _install_fake_loop(monkeypatch, _handler)

    # 1. 新建任务显式启用 skills
    create_file = _write_task(
        tmp_path / "create_skills.yaml",
        f'model: test-model\nworkspace_dir: "{ws.as_posix()}"\ntools: [read]\nskills: [alpha]\nprompt: start\n',
    )
    main.run(["--task", str(create_file)])
    out = capsys.readouterr().out.rstrip("\n")
    sid, status = parse_subagent_report_header(out)
    assert status == "completed"
    sess = Session.load(sid)
    assert sess.meta["skills"] == ["alpha"]
    assert [s["function"]["name"] for s in sess.meta["tool_schemas"]] == ["read", "skill"]
    keys = list(sess.meta.keys())
    assert keys.index("tools") < keys.index("skills") < keys.index("mcp")

    # 2. 续跑不传 skills -> 保持原 skills 不变
    keep_file = _write_task(
        tmp_path / "keep_skills.yaml",
        f"session_id: {sid}\nprompt: keep going\n",
    )
    main.run(["--task", str(keep_file)])
    assert "skills=['alpha']" in capsys.readouterr().out
    assert Session.load(sid).meta["skills"] == ["alpha"]

    # 3. 续跑传非法 skills -> exit 2 且原会话 meta 不变
    bad_resume = _write_task(
        tmp_path / "bad_resume.yaml",
        f"session_id: {sid}\nskills: [ghost]\nprompt: fail\n",
    )
    with pytest.raises(SystemExit) as exc:
        main.run(["--task", str(bad_resume)])
    assert exc.value.code == 2
    assert "ghost" in capsys.readouterr().err
    assert Session.load(sid).meta["skills"] == ["alpha"]

    # 4. 续跑切换 skills -> 生效
    switch_file = _write_task(
        tmp_path / "switch_skills.yaml",
        f"session_id: {sid}\nskills: [beta]\nprompt: switch\n",
    )
    main.run(["--task", str(switch_file)])
    assert "skills=['beta']" in capsys.readouterr().out
    assert Session.load(sid).meta["skills"] == ["beta"]

    # 5. 续跑传显式 skills: [] -> 清空并移除 skill schema
    clear_file = _write_task(
        tmp_path / "clear_skills.yaml",
        f"session_id: {sid}\nskills: []\nprompt: clear\n",
    )
    main.run(["--task", str(clear_file)])
    assert "skills=[]" in capsys.readouterr().out
    cleared = Session.load(sid)
    assert cleared.meta["skills"] == []
    assert [s["function"]["name"] for s in cleared.meta["tool_schemas"]] == ["read"]

    # 6. 老存档缺省 skills 字段 -> status_only 只读查询正常且归一化为 []
    legacy_id = "20250101_000000_legacy00-0000-0000-0000-000000000099"
    legacy_dir = get_sessions_dir() / legacy_id
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "meta.json").write_text(
        json.dumps(
            {
                "id": legacy_id,
                "title": "legacy-no-skills",
                "effort": "medium",
                "baseline_effort": "medium",
                "workspace_dir": str(ws),
                "model": "test-model",
                "provider": "",
                "tools": ["read"],
                "system_prompt": "",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (legacy_dir / "ui_messages.json").write_text(
        json.dumps(
            [
                {"role": "user", "content": "hi", "rewind_to": 0},
                {"role": "assistant", "blocks": [{"type": "text", "content": "legacy ok"}]},
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (legacy_dir / "api_messages.json").write_text("[]", encoding="utf-8")

    so_file = _write_task(
        tmp_path / "legacy_so.yaml",
        f"status_only: true\nsession_id: {legacy_id}\n",
    )
    main.run(["--task", str(so_file)])
    so_out = capsys.readouterr().out.rstrip("\n")
    assert parse_subagent_report_header(so_out) == (legacy_id, "completed")
    assert "legacy ok" in so_out
    assert Session.load(legacy_id).meta["skills"] == []


def test_followup_resume_idempotent_and_effort_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    ws = tmp_path / "ws"
    ws.mkdir()

    # 1. 新建并停在 max_steps 中断态
    session = Session.create(
        {
            "workspace_dir": str(ws),
            "model": "test-model",
            "provider": "",
            "effort": "medium",
            "tools": ["read"],
            "system_prompt": "sys",
        },
        title="orig",
    )
    session.add_user_message("first")
    session.ui_messages[-1]["blocks"].append({"type": "interrupt", "reason": "max_steps"})
    session.save_messages()

    # 试图传入已移除的 default 或显式空串 -> exit 2 且原会话未被篡改
    for bad_yaml, expected in (
        (f"session_id: {session.id}\neffort: default\nprompt: next\n", "effort='default' 非法"),
        (f"session_id: {session.id}\neffort: \"\"\nprompt: next\n", "effort 不能为空"),
    ):
        bad_effort_file = _write_task(tmp_path / "bad_effort.yaml", bad_yaml)
        with pytest.raises(SystemExit) as exc:
            main.run(["--task", str(bad_effort_file)])
        assert exc.value.code == 2
        assert expected in capsys.readouterr().err
        assert Session.load(session.id).meta["effort"] == "medium"

    # 历史旧存档（磁盘 baseline_effort == ""）试图改为具体档位 -> 触发 baseline_effort 锁报 exit 2
    import json

    legacy_id = "20250101_000000_legacy00-0000-0000-0000-000000000002"
    legacy_dir = get_sessions_dir() / legacy_id
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "meta.json").write_text(
        json.dumps(
            {
                "id": legacy_id,
                "title": "legacy",
                "effort": "",
                "baseline_effort": "",
                "workspace_dir": str(ws),
                "model": "test-model",
                "provider": "",
                "tools": [],
                "system_prompt": "",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (legacy_dir / "ui_messages.json").write_text("[]", encoding="utf-8")
    (legacy_dir / "api_messages.json").write_text("[]", encoding="utf-8")
    legacy_lock_file = _write_task(
        tmp_path / "legacy_lock.yaml",
        f"session_id: {legacy_id}\neffort: high\nprompt: hi\n",
    )
    with pytest.raises(SystemExit) as exc:
        main.run(["--task", str(legacy_lock_file)])
    assert exc.value.code == 2
    assert "baseline_effort" in capsys.readouterr().err
    assert Session.load(legacy_id).meta["baseline_effort"] == ""
    assert Session.load(legacy_id).meta["effort"] == ""

    # 2. 空 prompt 原地续跑 max_steps（并切换 effort 至 high）
    async def _resume_handler(sess: Session, on_update=None):
        assert sess.get_interrupt() is None
        await _append_text(sess, "续跑完成", on_update)

    calls = _install_fake_loop(monkeypatch, _resume_handler)
    resume_file = _write_task(
        tmp_path / "resume.yaml",
        f"session_id: {session.id}\neffort: high\n",
    )
    main.run(["--task", str(resume_file)])
    out = capsys.readouterr().out.rstrip("\n")
    assert parse_subagent_report_header(out) == (session.id, "completed")
    assert "续跑完成" in out
    assert len(calls) == 1
    assert Session.load(session.id).meta["effort"] == "high"
    assert Session.load(session.id).meta["baseline_effort"] == "medium"

    # 3. 已完结会话传空 prompt -> 幂等返回原结论，不调用 run_agent_loop
    main.run(["--task", str(_write_task(tmp_path / "idem.yaml", f"session_id: {session.id}\n"))])
    idem_out = capsys.readouterr().out.rstrip("\n")
    assert idem_out == out
    assert len(calls) == 1

    # 4. 追问已有会话（effort 显式 null 保持原值不变）
    async def _followup_handler(sess: Session, on_update=None):
        await _append_text(sess, "追问回复", on_update)

    calls2 = _install_fake_loop(monkeypatch, _followup_handler)
    followup_file = _write_task(
        tmp_path / "followup.yaml",
        f"session_id: {session.id}\neffort:\nprompt: 继续补充\ntools: [read, edit]\n",
    )
    main.run(["--task", str(followup_file)])
    follow_out = capsys.readouterr().out.rstrip("\n")
    assert parse_subagent_report_header(follow_out) == (session.id, "completed")
    assert "追问回复" in follow_out
    assert len(calls2) == 1
    assert Session.load(session.id).meta["tools"] == ["read", "edit"]
    assert Session.load(session.id).meta["effort"] == "high"


@pytest.mark.parametrize("effort_line", ["", "effort:\n", 'effort: ""\n'])
def test_headless_new_session_effort_defaults_to_medium(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    effort_line: str,
):
    from ms_harness.headless import VALID_EFFORTS

    assert VALID_EFFORTS == ("max", "xhigh", "high", "medium", "low", "minimal", "none")
    ws = tmp_path / "ws"
    ws.mkdir()

    async def _handler(sess: Session, on_update=None):
        await _append_text(sess, "ok", on_update)

    _install_fake_loop(monkeypatch, _handler)
    task_file = _write_task(
        tmp_path / "default_medium.yaml",
        f'model: test-model\nworkspace_dir: "{ws.as_posix()}"\n{effort_line}prompt: hi\n',
    )
    main.run(["--task", str(task_file)])
    report = capsys.readouterr().out.rstrip("\n")
    sid, status = parse_subagent_report_header(report)
    assert status == "completed"
    meta = Session.load(sid).meta
    assert meta["effort"] == "medium"
    assert meta["baseline_effort"] == "medium"


def test_handoff_error_stopped_and_status_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    ws = tmp_path / "ws"
    ws.mkdir()

    # handoff：exit 0，正文含 next_session_id
    handoff_sess = Session.create(
        {
            "workspace_dir": str(ws),
            "model": "test-model",
            "provider": "",
            "effort": "",
            "tools": [],
            "system_prompt": "",
        },
        title="handoff-src",
    )
    handoff_sess.add_user_message("long task")
    handoff_sess.ui_messages[-1]["blocks"].extend([
        {"type": "text", "content": "交接摘要正文"},
        {"type": "interrupt", "reason": "handoff", "next_session_id": "20260101_000000_next"},
    ])
    handoff_sess.save_messages()

    main.run([
        "--task",
        str(_write_task(tmp_path / "h.yaml", f"session_id: {handoff_sess.id}\n")),
    ])
    h_out = capsys.readouterr().out.rstrip("\n")
    assert parse_subagent_report_header(h_out) == (handoff_sess.id, "handoff")
    assert "next_session_id: 20260101_000000_next" in h_out

    # status: error -> exit 1，标准报文输出到 stdout
    async def _err_handler(sess: Session, on_update=None):
        sess.ui_messages[-1]["blocks"].append({
            "type": "interrupt",
            "reason": "error",
            "detail": "boom 400",
        })
        sess.save_messages()

    _install_fake_loop(monkeypatch, _err_handler)
    with pytest.raises(SystemExit) as exc:
        main.run([
            "--task",
            str(_write_task(tmp_path / "err.yaml", "model: test-model\nprompt: fail\n")),
        ])
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    err_header = parse_subagent_report_header(captured.out.rstrip("\n"))
    assert err_header is not None and err_header[1] == "error"
    assert "boom 400" in captured.out

    # status_only: true 只读查询已完成/错误会话
    main.run([
        "--task",
        str(_write_task(
            tmp_path / "so_h.yaml",
            f"status_only: true\nsession_id: {handoff_sess.id}\n",
        )),
    ])
    so_out = capsys.readouterr().out.rstrip("\n")
    assert so_out == h_out

    with pytest.raises(SystemExit) as exc:
        main.run([
            "--task",
            str(_write_task(
                tmp_path / "so_err.yaml",
                f"status_only: true\nsession_id: {err_header[0]}\n",
            )),
        ])
    assert exc.value.code == 1
    assert parse_subagent_report_header(capsys.readouterr().out.rstrip("\n")) == err_header

    # stopped -> exit 0（与 subagent 非 ToolError 语义同构）
    stopped_sess = Session.create(
        {
            "workspace_dir": str(ws),
            "model": "test-model",
            "provider": "",
            "effort": "",
            "tools": [],
            "system_prompt": "",
        },
        title="stopped",
    )
    stopped_sess.add_user_message("work")
    stopped_sess.ui_messages[-1]["blocks"].append({"type": "interrupt", "reason": "stopped"})
    stopped_sess.save_messages()
    main.run([
        "--task",
        str(_write_task(
            tmp_path / "stopped.yaml",
            f"status_only: true\nsession_id: {stopped_sess.id}\n",
        )),
    ])
    assert parse_subagent_report_header(capsys.readouterr().out.rstrip("\n")) == (
        stopped_sess.id,
        "stopped",
    )


def test_real_subprocess_cli_encoding_and_exit_codes(isolated_msh_home: Path, tmp_path: Path):
    env = {
        **os.environ,
        "MSH_HOME": str(isolated_msh_home),
        "PYTHONUTF8": "1",
    }

    help_proc = subprocess.run(
        [sys.executable, "-m", "ms_harness.main"],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert help_proc.returncode == 0
    assert help_proc.stderr == ""
    assert "--task <task.yaml>" in help_proc.stdout
    assert "task.yaml" in help_proc.stdout

    # 预置已完成会话并用真实子进程执行 status_only 查询，验证 stdout 字节纯净与 UTF-8 编码
    ws = tmp_path / "ws"
    ws.mkdir()
    sess = Session.create(
        {
            "workspace_dir": str(ws),
            "model": "test-model",
            "provider": "",
            "effort": "",
            "tools": [],
            "system_prompt": "",
        },
        title="subproc",
    )
    sess.add_user_message("你好")
    sess.ui_messages[-1]["blocks"].append({"type": "text", "content": "中文报文 ✓"})
    sess.save_messages()

    task_file = _write_task(
        tmp_path / "status.yaml",
        f"status_only: true\nsession_id: {sess.id}\n",
    )
    ok_proc = subprocess.run(
        [sys.executable, "-m", "ms_harness.main", "--task", str(task_file)],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert ok_proc.returncode == 0
    assert ok_proc.stderr == ""
    assert ok_proc.stdout.rstrip("\n") == format_subagent_result(Session.load(sess.id))

    # 互斥参数在真实子进程下返回 exit 2
    bad_proc = subprocess.run(
        [sys.executable, "-m", "ms_harness.main", "--task", str(task_file), "--webui"],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert bad_proc.returncode == 2
    assert bad_proc.stdout == ""
    assert bad_proc.stderr.startswith("错误：")
