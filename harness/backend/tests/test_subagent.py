"""M4：后台异步 Subagent、取消隔离与静默完工通知。"""

import asyncio
import json

import pytest

from ms_harness import kernel, llm, queue
from ms_harness.session import Session, list_sessions
from ms_harness.tools.subagent import create_subagent_tool


class Router:
    """按会话首条 user 文本分派脚本，使并发的多会话响应顺序确定。"""

    def __init__(self, fake):
        self.fake = fake
        self.scripts: dict[str, list] = {}
        self.requests: dict[str, list] = {}

    def script(self, key: str, *steps):
        self.scripts.setdefault(key, []).extend(steps)

    def call(self, call_id: str = "call_1", **args) -> dict:
        return self.fake.tool_call_response("subagent", args, call_id=call_id)

    def spawn(self, prompt: str, call_id: str = "call_1", background: bool = True) -> dict:
        return self.call(call_id, prompt=prompt, model="test-subagent", run_in_background=background)

    def gate(self, text: str):
        """返回 (脚本步骤, 已进入事件, 放行事件)。"""
        started, release = asyncio.Event(), asyncio.Event()

        async def step():
            started.set()
            await release.wait()
            return self.fake.text_response(text)

        return step, started, release

    async def __call__(self, body, on_delta=None):
        first = next(m for m in body["messages"] if m["role"] == "user")["content"][0]["text"]
        self.requests.setdefault(first, []).append(body)
        assert self.scripts.get(first), f"会话 {first!r} 没有预置响应"
        step = self.scripts[first].pop(0)
        if callable(step):
            return await step()
        return self.fake.text_response(step) if isinstance(step, str) else step


@pytest.fixture
def router(isolated_msh_home, fake_llm, monkeypatch):
    (isolated_msh_home / "subagents.yaml").write_text("- model: test-subagent\n", encoding="utf-8")
    stub = Router(fake_llm)
    monkeypatch.setattr(llm, "fetch_llm", stub)
    return stub


@pytest.fixture
def parent(make_session):
    def _factory(prompt="父任务"):
        return make_session(prompt=prompt, tools=["subagent", "write"])

    return _factory


def _tool(session: Session):
    return create_subagent_tool(session.meta["workspace_dir"], session.id)


async def _until(predicate):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(poll(), timeout=3.0)


async def _quiet():
    await _until(lambda: not kernel.running_tasks)


def _id_of(prompt: str) -> str:
    for item in list_sessions():
        if Session.load(item["id"]).ui_messages[0]["content"] == prompt:
            return item["id"]
    raise AssertionError(prompt)


def _notes(session_id: str) -> list[dict]:
    return [
        m for m in Session.load(session_id).ui_messages
        if m.get("kind") == "subagent_notification"
    ]


def _tool_results(session_id: str) -> list[str]:
    return [
        json.loads(m["content"])["result"]
        for m in Session.load(session_id).api_messages if m["role"] == "tool"
    ]


def _snapshot(session_id: str) -> dict:
    root = Session.load(session_id).session_dir
    return {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}


def test_background_returns_at_once_and_wakes_idle_parent(router, parent):
    async def case():
        step, started, release = router.gate("子结论")
        session = parent()
        router.script("子任务", step)
        router.script("父任务", router.spawn("子任务"), "已派出", "汇报完成")

        kernel.start(session)
        await started.wait()
        await _until(lambda: not kernel.is_running(session.id))
        child = _id_of("子任务")
        assert kernel.is_running(child)
        assert "status: async_launched" in _tool_results(session.id)[0]
        assert kernel.background_jobs == {child: session.id}

        release.set()
        await _quiet()
        (note,) = _notes(session.id)
        assert (note["child_session_id"], note["status"]) == (child, "completed")
        assert note["content"].startswith(
            f'<subagent_notification session_id="{child}" title="{note["child_title"]}" status="completed">'
        )
        assert "[系统自动投递的后台子会话状态通知]" in note["content"]
        assert "非用户发言" not in note["content"] and "子结论" in note["content"]
        assert Session.load(session.id).ui_messages[-1]["blocks"][-1]["content"] == "汇报完成"
        assert kernel.background_jobs == {}

    asyncio.run(case())


def test_busy_parent_absorbs_notification_and_running_child_queues_follow_up(router, parent):
    async def case():
        child_step, child_started, child_release = router.gate("子首轮")
        parent_started, parent_release = asyncio.Event(), asyncio.Event()

        async def busy():
            parent_started.set()
            await parent_release.wait()
            return router.fake.tool_call_response(
                "write", {"path": "a.txt", "content": "a"}, call_id="call_w",
            )

        session = parent()
        router.script("子任务", child_step, "子最终")
        router.script("父任务", router.spawn("子任务"), busy, "收到")
        kernel.start(session)
        await child_started.wait()
        await parent_started.wait()
        child = _id_of("子任务")
        tool = _tool(session)

        assert "正在运行中" in await tool(session_id=child, prompt="同步追问")
        assert "status: running" in await tool(session_id=child, run_in_background=True)
        reply = await tool(session_id=child, prompt="追加指令", run_in_background=True)
        assert "status: queued" in reply
        assert [i["content"] for i in queue.list_items(child)] == ["追加指令"]

        child_release.set()
        await _until(lambda: queue.list_items(session.id))
        assert kernel.is_running(session.id)
        parent_release.set()
        await _quiet()

        assert [m["content"] for m in Session.load(child).ui_messages if m["role"] == "user"] == [
            "子任务", "追加指令",
        ]
        api = Session.load(session.id).api_messages
        assert [m["role"] for m in api][-3:] == ["tool", "user", "assistant"]
        (note,) = _notes(session.id)
        assert "子最终" in note["content"]

    asyncio.run(case())


def test_parent_stop_spares_background_but_cancels_sync_child(router, parent):
    async def case():
        bg_step, bg_started, bg_release = router.gate("后台结论")
        sync_step, sync_started, _ = router.gate("不可达")
        session = parent()
        router.script("后台任务", bg_step)
        router.script("同步任务", sync_step)
        router.script(
            "父任务",
            router.spawn("后台任务", "c1"),
            router.spawn("同步任务", "c2", background=False),
        )
        kernel.start(session)
        await bg_started.wait()
        await sync_started.wait()
        background, sync = _id_of("后台任务"), _id_of("同步任务")

        kernel.stop(session.id)
        await _until(lambda: not kernel.is_running(session.id))
        assert kernel.is_running(background)
        assert not kernel.is_running(sync)
        assert Session.load(sync).get_interrupt()["reason"] == "stopped"
        assert kernel.sync_callers == {}

        bg_release.set()
        await _quiet()
        (item,) = queue.list_items(session.id)
        assert (item["child_session_id"], item["status"]) == (background, "completed")
        assert Session.load(session.id).get_interrupt()["reason"] == "stopped"

    asyncio.run(case())


@pytest.mark.parametrize("before_first_schedule", [False, True])
def test_stopping_background_child_notifies_parent(router, parent, before_first_schedule):
    async def case():
        step, started, _ = router.gate("不可达")
        session = parent()
        router.script("子任务", step)
        router.script("父任务", "收到停止通知")
        await _tool(session)(prompt="子任务", model="test-subagent", run_in_background=True)
        child = _id_of("子任务")
        if not before_first_schedule:
            await started.wait()
        kernel.stop(child)
        await _until(lambda: _notes(session.id))
        await _quiet()
        (note,) = _notes(session.id)
        assert (note["child_session_id"], note["status"]) == (child, "stopped")
        assert kernel.background_jobs == {}

    asyncio.run(case())


def test_nested_jobs_notify_only_after_grandchild_settles(router, parent):
    async def case():
        step, started, release = router.gate("C结论")
        session = parent("A任务")
        router.script("A任务", "A收到最终")
        router.script("B任务", router.spawn("C任务"), "B阶段性", "B汇总")
        router.script("C任务", step)
        await _tool(session)(
            prompt="B任务", model="test-subagent", tools=["subagent"], run_in_background=True,
        )
        b = _id_of("B任务")
        await started.wait()
        await _until(lambda: not kernel.is_running(b))
        c = _id_of("C任务")
        assert kernel.background_jobs == {b: session.id, c: b}
        assert queue.list_items(session.id) == [] and _notes(session.id) == []

        release.set()
        await _until(lambda: _notes(session.id))
        await _quiet()
        (note,) = _notes(session.id)
        assert note["child_session_id"] == b and "B汇总" in note["content"]
        assert [n["child_session_id"] for n in _notes(b)] == [c]

    asyncio.run(case())


def test_nested_job_settles_when_middle_session_cannot_wake(router, parent):
    async def case():
        step, started, release = router.gate("C结论")
        session = parent("A任务")
        router.script("A任务", "A收到")
        router.script("B任务", router.spawn("C任务"), "B阶段性")
        router.script("C任务", step)
        await _tool(session)(
            prompt="B任务", model="test-subagent", tools=["subagent"], run_in_background=True,
        )
        b = _id_of("B任务")
        await started.wait()
        await _until(lambda: not kernel.is_running(b))
        kernel._auto_wakes[b] = kernel.MAX_AUTO_WAKES
        release.set()
        await _until(lambda: _notes(session.id))
        await _quiet()
        assert _notes(session.id)[0]["child_session_id"] == b
        assert len(queue.list_items(b)) == 1
        assert kernel.background_jobs == {}

    asyncio.run(case())


def test_sync_call_waits_for_child_background_jobs(router, parent):
    async def case():
        step, started, release = router.gate("C结论")
        session = parent("A任务")
        router.script("B任务", router.spawn("C任务"), "B阶段性", "B汇总")
        router.script("C任务", step)
        call = asyncio.create_task(
            _tool(session)(prompt="B任务", model="test-subagent", tools=["subagent"])
        )
        await started.wait()
        b = _id_of("B任务")
        await _until(lambda: not kernel.is_running(b))
        assert not call.done()
        release.set()
        assert "B汇总" in await asyncio.wait_for(call, 3)
        assert kernel.background_jobs == {} and kernel.sync_callers == {}

    asyncio.run(case())


def test_status_only_and_completed_empty_prompt_are_side_effect_free(router, parent):
    async def case():
        session = parent()
        tool = _tool(session)
        started, release = asyncio.Event(), asyncio.Event()

        async def streaming():
            started.set()
            await release.wait()
            return router.fake.text_response("完成结论")

        router.script("子任务", streaming)
        router.script("父任务", "好")
        await tool(prompt="子任务", model="test-subagent", run_in_background=True)
        child = _id_of("子任务")
        await started.wait()
        kernel._session_drafts[child] = {"thought": "", "text": "半截草稿"}

        async def check(status: str, fragment: str):
            before = _snapshot(child), dict(kernel.background_jobs), kernel.is_running(child)
            report = await tool(session_id=child, status_only=True, prompt="应被忽略")
            assert f"status: {status}\n" in report and fragment in report
            assert before == (_snapshot(child), dict(kernel.background_jobs), kernel.is_running(child))

        await check("running", "半截草稿")
        release.set()
        await _quiet()
        await check("completed", "完成结论")

        before = _snapshot(child)
        report = await tool(session_id=child, title="不应生效")
        assert "status: completed" in report and "完成结论" in report
        assert _snapshot(child) == before

        for reason in ("stopped", "error", "max_steps"):
            target = Session.load(child)
            target.pop_interrupt()
            target.ui_messages[-1]["blocks"].append({"type": "interrupt", "reason": reason})
            target.save_messages()
            await check(reason, f"status: {reason}")
        assert not kernel.is_running(child)
        assert "需要传入" in await tool(status_only=True)
        assert "未找到" in await tool(status_only=True, session_id="../x")

    asyncio.run(case())


def test_self_and_ancestor_calls_rejected(router, parent, make_session):
    async def case():
        session = parent()
        child = make_session(prompt="子")
        tool = _tool(session)
        for kwargs in ({"prompt": "x"}, {"prompt": "x", "run_in_background": True}):
            assert "环路" in await tool(session_id=session.id, **kwargs)
        for chain in (kernel.background_jobs, kernel.sync_callers):
            chain[child.id] = session.id
            assert "环路" in await _tool(child)(
                session_id=session.id, prompt="x", run_in_background=True,
            )
            chain.clear()
        assert kernel.background_jobs == {} and queue.list_items(session.id) == []

    asyncio.run(case())


def test_sync_follow_up_drops_background_ownership(router, parent, make_session):
    async def case():
        session = parent()
        child = make_session(prompt="子任务", model="test-subagent")
        kernel.background_jobs[child.id] = session.id
        router.script("子任务", "同步结论")
        assert "同步结论" in await _tool(session)(session_id=child.id, prompt="追问")
        assert kernel.background_jobs == {} and queue.list_items(session.id) == []

    asyncio.run(case())


def test_background_preflight_failure_leaves_no_trace(router, parent, monkeypatch):
    async def case():
        session = parent()

        def broken(_session):
            raise ValueError("模型不存在")

        monkeypatch.setattr(kernel, "build_request", broken)
        report = await _tool(session)(prompt="子", model="test-subagent", run_in_background=True)
        assert "模型不存在" in report
        assert [s["id"] for s in list_sessions()] == [session.id]
        assert kernel.background_jobs == {} and not kernel.running_tasks

    asyncio.run(case())


def test_notifications_respect_auto_wake_limit_and_deleted_parent(router, parent):
    async def case():
        session = parent()
        tool = _tool(session)
        router.script("父任务", "好")
        await kernel.run(session)
        kernel._auto_wakes[session.id] = kernel.MAX_AUTO_WAKES
        router.script("子任务", "结论")
        await tool(prompt="子任务", model="test-subagent", run_in_background=True)
        await _quiet()
        assert len(queue.list_items(session.id)) == 1
        assert len(router.requests["父任务"]) == 1

        step, started, release = router.gate("无人接收")
        router.script("孤儿任务", step)
        await tool(prompt="孤儿任务", model="test-subagent", run_in_background=True)
        await started.wait()
        Session.delete(session.id)
        kernel.clear_session_state(session.id)
        assert kernel.background_jobs == {}
        release.set()
        await _quiet()

    asyncio.run(case())


def test_manual_and_schema_expose_background_params(
    isolated_msh_home, router, parent, tmp_path, monkeypatch
):
    from ms_harness.tools import subagent as subagent_mod
    from ms_harness.tools.utils import function_to_tool

    async def case():
        tool = _tool(parent())
        # 未配置 skills_dir 时，手册省略整个 skills 段落
        manual_empty = await tool()
        for word in (
            "run_in_background",
            "status_only",
            "无需轮询",
            "queued",
            "effort",
            "workspace_dir",
            "默认 effort: `medium`",
            "可选 `tools`、`skills`、`mcp`",
        ):
            assert word in manual_empty
        assert "### 可用 `skills`" not in manual_empty
        assert '- `"skill"`:' not in manual_empty

        # 配置 skills_dir 与 mock mcp 文档后，严格保持 tools -> skills -> mcp 段落顺序
        skills_root = tmp_path / "skills"
        for name, desc in (("alpha", "Alpha desc"), ("beta", "")):
            d = skills_root / name
            d.mkdir(parents=True)
            (d / "SKILL.md").write_text(
                f"---\ndescription: {desc}\n---\n" if desc else "",
                encoding="utf-8",
            )
        cfg_path = isolated_msh_home / "config.yaml"
        lines = cfg_path.read_text(encoding="utf-8").splitlines()
        cfg_path.write_text(
            "\n".join(
                f"skills_dir: {skills_root}" if line.startswith("skills_dir:") else line
                for line in lines
            )
            + "\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(subagent_mod, "format_mcp_doc", lambda: '- `"demo"` (1 tool): echo')

        manual = await tool()
        assert "### 可用 `skills`（按名称传入 `skills` 参数启用）" in manual
        assert '- `"alpha"`: Alpha desc' in manual
        assert '- `"beta"`' in manual
        idx_tools = manual.index('- `"read"`:')
        idx_skills = manual.index("### 可用 `skills`")
        idx_mcp = manual.index("### 可用 `mcp` Servers")
        assert idx_tools < idx_skills < idx_mcp

        schema = function_to_tool(tool)["function"]["parameters"]
        props = schema["properties"]
        prop_keys = list(props.keys())
        assert prop_keys.index("tools") < prop_keys.index("skills") < prop_keys.index("mcp")
        assert props["skills"]["type"] == "array"
        assert props["skills"]["items"] == {"type": "string"}
        assert props["run_in_background"]["type"] == props["status_only"]["type"] == "boolean"
        assert props["effort"]["type"] == props["workspace_dir"]["type"] == "string"
        assert schema["required"] == []

    asyncio.run(case())


def test_status_only_summarizes_running_tool_args_with_fold_and_cap(router, parent):
    async def case():
        session = parent()
        tool = _tool(session)
        step, started, release = router.gate("done")
        router.script("进度摘要子任务", step)
        router.script("父任务", "好")
        await tool(prompt="进度摘要子任务", model="test-subagent", run_in_background=True)
        child_id = _id_of("进度摘要子任务")
        await started.wait()

        try:
            async def check_summary(block: dict, expected: str):
                child = Session.load(child_id)
                child.ui_messages[-1]["blocks"] = [block]
                child.save_messages()
                report = await tool(session_id=child_id, status_only=True)
                assert report == f"session_id: {child_id}\nstatus: running\n\n{expected}"

            await check_summary(
                {"type": "tool", "name": "read", "args": {"path": "src/ms_harness/loop.py", "offset": 201, "limit": 100}, "status": "running"},
                "[正在执行工具] read: src/ms_harness/loop.py (offset=201, limit=100)",
            )
            await check_summary(
                {"type": "tool", "name": "write", "args": {"path": "tmp/report.md", "content": "abcd"}, "status": "running"},
                "[正在执行工具] write: tmp/report.md (4 chars)",
            )
            await check_summary(
                {"type": "tool", "name": "shell", "args": {"command": "echo line1\n   echo line2\t\tline3", "timeout": 120}, "status": "running"},
                "[正在执行工具] shell: echo line1 echo line2 line3 (timeout=120s)",
            )
            await check_summary(
                {"type": "tool", "name": "pwsh", "args": {"command": "echo legacy", "timeout": 60}, "status": "running"},
                "[正在执行工具] pwsh: echo legacy (timeout=60s)",
            )
            long_cmd = "x" * 150
            await check_summary(
                {"type": "tool", "name": "bash", "args": {"command": long_cmd, "background": True}, "status": "running"},
                f"[正在执行工具] bash: {'x' * 120}… (background=True)",
            )
            await check_summary(
                {"type": "tool", "name": "subagent", "args": {"title": "审计后端文案", "model": "anthropic/claude-opus-4.6", "run_in_background": True}, "status": "running"},
                '[正在执行工具] subagent: title="审计后端文案" | model="anthropic/claude-opus-4.6" | bg=True',
            )
            await check_summary(
                {"type": "tool", "name": "subagent", "args": {}, "status": "running"},
                "[正在执行工具] subagent: manual",
            )
            await check_summary(
                {"type": "tool", "name": "read", "args": {}, "status": "running"},
                "[正在执行工具] read",
            )
            await check_summary(
                {"type": "tool", "name": "skill", "args": {}, "status": "running"},
                "[正在执行工具] skill",
            )
            await check_summary(
                {"type": "tool", "name": "skill", "args": {"name": "alpha"}, "status": "running"},
                "[正在执行工具] skill: skill(alpha)",
            )
            await check_summary(
                {"type": "tool", "name": "skill", "args": {"name": "alpha", "path": "references/guide.md"}, "status": "running"},
                "[正在执行工具] skill: skill(alpha, references/guide.md)",
            )
        finally:
            release.set()
            await _quiet()

    asyncio.run(case())


def test_subagent_strictly_validates_tools_on_create_and_update(
    isolated_msh_home, router, parent, tmp_path
):
    from ms_harness.tools.utils import ToolError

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

    async def case():
        session = parent()
        tool = _tool(session)
        router.script("严格工具校验任务", "第一轮完成", "第二轮完成", "第三轮完成", "第四轮完成")
        router.script("默认无技能任务", "无技能完成")

        # 仅传 skills 不得被判为空参手册，必须进入新建 prompt 必填校验
        only_skills = await tool(skills=["alpha"])
        assert isinstance(only_skills, ToolError) and "prompt 不能为空" in only_skills

        # Clean Cut：历史旧名 pwsh / bash / skill、重复工具名、非字符串项与未知工具名一律显式报错
        for bad_tools, expected_frag in [
            (["skill"], "skill"),
            (["read", "skill"], "skill"),
            (["read", "pwsh"], "pwsh"),
            (["bash"], "bash"),
            (["read", "read"], "重复"),
            (["unknown_tool"], "unknown_tool"),
            ([123], "非字符串"),
        ]:
            bad = await tool(prompt="非法工具", model="test-subagent", tools=bad_tools)
            assert isinstance(bad, ToolError)
            assert expected_frag in bad

        # 非法 skills（非 list / 空串 / 首尾空白 / 重复 / 未知）一律返回 ToolError 且不建脏会话
        before_ids = {s["id"] for s in list_sessions()}
        for bad_skills, expected_frag in [
            ("alpha", "字符串列表"),
            ([""], "非空字符串"),
            ([" alpha "], "首尾空白"),
            (["alpha", "alpha"], "重复"),
            (["ghost"], "不可用的 skill"),
        ]:
            bad_s = await tool(prompt="非法技能", model="test-subagent", skills=bad_skills)
            assert isinstance(bad_s, ToolError)
            assert expected_frag in bad_s
        assert {s["id"] for s in list_sessions()} == before_ids

        # 未传 skills -> 新建子会话默认 skills=[] 且不含 skill schema
        res_default = await tool(prompt="默认无技能任务", model="test-subagent", tools=["read"])
        assert "status: completed" in res_default
        default_child = Session.load(_id_of("默认无技能任务"))
        assert default_child.meta["skills"] == []
        assert [s["function"]["name"] for s in default_child.meta["tool_schemas"]] == ["read"]

        # 合法 tools + skills 创建子会话，按 tools -> skills 顺序落盘并冻结 Schema
        res1 = await tool(
            prompt="严格工具校验任务",
            model="test-subagent",
            tools=["read", "shell"],
            skills=["alpha"],
        )
        assert "status: completed" in res1 and "第一轮完成" in res1
        child_id = _id_of("严格工具校验任务")
        c1 = Session.load(child_id)
        assert c1.meta["tools"] == ["read", "shell"]
        assert c1.meta["skills"] == ["alpha"]
        assert [s["function"]["name"] for s in c1.meta["tool_schemas"]] == ["read", "shell", "skill"]

        # 非法 tools / skills 追问均被拒绝，原配置不变
        bad_update = await tool(
            session_id=child_id,
            prompt="非法追问更新工具",
            tools=["skill"],
        )
        assert isinstance(bad_update, ToolError) and "skill" in bad_update
        bad_skill_update = await tool(
            session_id=child_id,
            prompt="非法追问更新技能",
            skills=["ghost"],
        )
        assert isinstance(bad_skill_update, ToolError) and "ghost" in bad_skill_update
        assert Session.load(child_id).meta["tools"] == ["read", "shell"]
        assert Session.load(child_id).meta["skills"] == ["alpha"]

        # 追问省略 skills -> 保留原 skills；更新 tools 生效
        res2 = await tool(
            session_id=child_id,
            prompt="追问更新工具",
            tools=["shell"],
        )
        assert "status: completed" in res2 and "第二轮完成" in res2
        c2 = Session.load(child_id)
        assert c2.meta["tools"] == ["shell"]
        assert c2.meta["skills"] == ["alpha"]

        # 追问更新 skills -> 生效并更新枚举
        res3 = await tool(
            session_id=child_id,
            prompt="追问切换技能",
            skills=["beta"],
        )
        assert "status: completed" in res3 and "第三轮完成" in res3
        c3 = Session.load(child_id)
        assert c3.meta["skills"] == ["beta"]
        assert [s["function"]["name"] for s in c3.meta["tool_schemas"]] == ["shell", "skill"]
        assert c3.meta["tool_schemas"][1]["function"]["parameters"]["properties"]["name"]["enum"] == ["beta"]

        # 追问传显式 skills=[] -> 清空技能并移除 skill schema
        res4 = await tool(
            session_id=child_id,
            prompt="追问清空技能",
            skills=[],
        )
        assert "status: completed" in res4 and "第四轮完成" in res4
        c4 = Session.load(child_id)
        assert c4.meta["skills"] == []
        assert [s["function"]["name"] for s in c4.meta["tool_schemas"]] == ["shell"]

    asyncio.run(case())


def test_session_effort_7_tiers_and_legacy_archive_compat(isolated_msh_home, tmp_path):
    from ms_harness import loop
    from ms_harness.config import DEFAULT_EFFORT, VALID_EFFORTS, get_sessions_dir

    ws = tmp_path / "ws"
    ws.mkdir()

    # 1. 新建会话：None / "" / "default" / 缺省 均归一为 "medium"，7 档均合法
    assert VALID_EFFORTS == ("max", "xhigh", "high", "medium", "low", "minimal", "none")
    assert DEFAULT_EFFORT == "medium"
    for raw in (None, "", "  ", "default"):
        cfg = {"workspace_dir": str(ws), "model": "test-model", "provider": "", "tools": [], "system_prompt": ""}
        if raw is not None:
            cfg["effort"] = raw
        s = Session.create(cfg)
        assert s.meta["effort"] == "medium"
        assert s.meta["baseline_effort"] == "medium"

    for tier in VALID_EFFORTS:
        s = Session.create({
            "workspace_dir": str(ws), "model": "test-model", "provider": "",
            "effort": tier, "tools": [], "system_prompt": "",
        })
        assert s.meta["effort"] == tier
        assert s.meta["baseline_effort"] == tier

    # 新建传非法 effort 抛 ValueError 且不留空目录
    before_count = len(list(get_sessions_dir().iterdir()))
    for invalid in ("turbo", "auto", 123):
        with pytest.raises(ValueError, match="非法"):
            Session.create({
                "workspace_dir": str(ws), "model": "test-model", "provider": "",
                "effort": invalid, "tools": [], "system_prompt": "",
            })
    assert len(list(get_sessions_dir().iterdir())) == before_count

    # 新建会话发往 OpenRouter 时带顶层 reasoning.effort = "medium"
    normal = Session.create({
        "workspace_dir": str(ws), "model": "test-model", "provider": "",
        "tools": [], "system_prompt": "",
    })
    body, _, _ = loop.build_request(normal)
    assert body["reasoning"] == {"effort": "medium"}

    # update_config：正常会话拒绝 default / 非法值且不篡改其他字段；可切 7 档
    with pytest.raises(ValueError, match="非法"):
        normal.update_config({"title": "不应生效", "effort": "default"})
    assert Session.load(normal.id).meta["effort"] == "medium"
    normal.update_config({"effort": "xhigh"})
    assert Session.load(normal.id).meta["effort"] == "xhigh"
    assert Session.load(normal.id).meta["baseline_effort"] == "medium"

    # 2. 磁盘历史旧存档（baseline_effort == "" / 缺省）：原样加载、不发 reasoning、不可变档
    legacy_id = "20250101_000000_legacy00-0000-0000-0000-000000000009"
    legacy_dir = get_sessions_dir() / legacy_id
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "meta.json").write_text(
        json.dumps(
            {
                "id": legacy_id,
                "title": "历史旧存档",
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

    legacy = Session.load(legacy_id)
    assert legacy.meta["baseline_effort"] == ""
    assert legacy.meta["effort"] == ""
    legacy_body, _, _ = loop.build_request(legacy)
    assert "reasoning" not in legacy_body

    # 尝试改档仍维持不可变档保护；修改其他字段保持正常
    legacy.update_config({"effort": "high", "system_prompt": "updated"})
    reloaded_legacy = Session.load(legacy_id)
    assert reloaded_legacy.meta["baseline_effort"] == ""
    assert reloaded_legacy.meta["effort"] == ""
    assert reloaded_legacy.meta["system_prompt"] == "updated"


def test_subagent_effort_and_workspace_dir_routing_and_validation(
    isolated_msh_home, router, parent, tmp_path, monkeypatch
):
    from ms_harness.config import get_sessions_dir
    from ms_harness.tools.utils import ToolError

    (isolated_msh_home / "subagents.yaml").write_text(
        "- model: test-subagent\n"
        "- model: preset-high-model\n"
        "  effort: high\n",
        encoding="utf-8",
    )
    from ms_harness import catalog
    catalog.MODEL_MODALITIES["preset-high-model"] = {"text", "image"}

    async def case():
        session = parent()
        parent_ws = tmp_path / "workspace"
        sub_rel = parent_ws / "sub_rel"
        sub_rel.mkdir(parents=True, exist_ok=True)
        (sub_rel / "marker.txt").write_text("FROM_REL_WS", encoding="utf-8")
        sub_abs = tmp_path / "sub_abs_dir"
        sub_abs.mkdir(parents=True, exist_ok=True)
        (sub_abs / "abs.txt").write_text("FROM_ABS_WS", encoding="utf-8")
        not_a_dir = parent_ws / "plain_file.txt"
        not_a_dir.write_text("hello", encoding="utf-8")

        tool = _tool(session)

        # 1. 仅传 effort / workspace_dir 不当成空参手册，返回新建 prompt 必填错误
        only_effort = await tool(effort="high")
        assert isinstance(only_effort, ToolError) and "prompt 不能为空" in only_effort
        only_ws = await tool(workspace_dir="sub_rel")
        assert isinstance(only_ws, ToolError) and "prompt 不能为空" in only_ws

        # 2. 前置校验：非法 effort（含 default）与非法 workspace_dir（不存在 / 普通文件）不留脏会话
        before_ids = {s["id"] for s in list_sessions()}
        for bad_effort in ("default", "turbo"):
            res = await tool(prompt="任务", model="test-subagent", effort=bad_effort)
            assert isinstance(res, ToolError)
            assert "max" in res and "none" in res and bad_effort in res
        bad_missing_ws = await tool(prompt="任务", model="test-subagent", workspace_dir="no_such_subdir")
        assert isinstance(bad_missing_ws, ToolError) and "目录不存在" in bad_missing_ws
        bad_file_ws = await tool(prompt="任务", model="test-subagent", workspace_dir="plain_file.txt")
        assert isinstance(bad_file_ws, ToolError) and "不是目录" in bad_file_ws
        assert {s["id"] for s in list_sessions()} == before_ids

        # 3. 新建默认 effort（未配 -> medium；subagents.yaml 配 high -> high；显式参数覆盖预设）
        router.script("默认档", "ok1")
        assert "status: completed" in await tool(prompt="默认档", model="test-subagent")
        c1 = Session.load(_id_of("默认档"))
        assert c1.meta["effort"] == "medium" and c1.meta["baseline_effort"] == "medium"
        assert c1.meta["workspace_dir"] == str(parent_ws)

        router.script("预设档", "ok2")
        assert "status: completed" in await tool(prompt="预设档", model="preset-high-model")
        c2 = Session.load(_id_of("预设档"))
        assert c2.meta["effort"] == "high" and c2.meta["baseline_effort"] == "high"

        # 4. 相对 workspace_dir + 显式 effort 覆盖，验证 HostFS 与 shell 工作目录真实生效
        import sys

        cwd_cmd = "(Get-Location).Path" if sys.platform == "win32" else "pwd"
        router.script(
            "相对工作区任务",
            router.fake.tool_call_response("read", {"path": "marker.txt"}, call_id="c_read"),
            router.fake.tool_call_response("write", {"path": "out.txt", "content": "written"}, call_id="c_write"),
            router.fake.tool_call_response("shell", {"command": cwd_cmd}, call_id="c_shell"),
            "相对目录完成",
        )
        res_rel = await tool(
            prompt="相对工作区任务",
            model="preset-high-model",
            effort="low",
            workspace_dir="sub_rel",
            tools=["read", "write", "shell"],
        )
        assert "status: completed" in res_rel and "相对目录完成" in res_rel
        rel_id = _id_of("相对工作区任务")
        rel_sess = Session.load(rel_id)
        assert rel_sess.meta["effort"] == "low" and rel_sess.meta["baseline_effort"] == "low"
        assert rel_sess.meta["workspace_dir"] == str(sub_rel.resolve())
        assert (sub_rel / "out.txt").read_text(encoding="utf-8") == "written"
        rel_tool_results = _tool_results(rel_id)
        assert "FROM_REL_WS" in rel_tool_results[0]
        assert str(sub_rel.resolve()).lower() in rel_tool_results[2].lower()

        # 5. 追问留空 workspace_dir / effort -> 保持子会话原工作区与原 effort 不变！
        router.script("相对工作区任务", "追问保持原配置")
        res_keep = await tool(session_id=rel_id, prompt="继续")
        assert "status: completed" in res_keep
        rel_after_keep = Session.load(rel_id)
        assert rel_after_keep.meta["workspace_dir"] == str(sub_rel.resolve())
        assert rel_after_keep.meta["effort"] == "low"

        # 6. 追问显式切到绝对路径 workspace_dir 并切换 effort 至 xhigh
        router.script(
            "相对工作区任务",
            router.fake.tool_call_response("read", {"path": "abs.txt"}, call_id="c_read_abs"),
            "切换绝对工作区完成",
        )
        res_switch = await tool(
            session_id=rel_id,
            prompt="切到绝对目录",
            effort="xhigh",
            workspace_dir=str(sub_abs),
        )
        assert "status: completed" in res_switch
        rel_after_switch = Session.load(rel_id)
        assert rel_after_switch.meta["workspace_dir"] == str(sub_abs.resolve())
        assert rel_after_switch.meta["effort"] == "xhigh"
        assert rel_after_switch.meta["baseline_effort"] == "low"
        assert "FROM_ABS_WS" in _tool_results(rel_id)[-1]

        # 7. 追问历史旧存档（baseline_effort == ""）传入 effort -> 前置 ToolError 拒绝且不改存档
        legacy_id = "20250101_000000_legacy00-0000-0000-0000-000000000010"
        legacy_dir = get_sessions_dir() / legacy_id
        legacy_dir.mkdir(parents=True)
        (legacy_dir / "meta.json").write_text(
            json.dumps(
                {
                    "id": legacy_id,
                    "title": "旧子会话",
                    "effort": "",
                    "baseline_effort": "",
                    "workspace_dir": str(parent_ws),
                    "model": "test-subagent",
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

        legacy_err = await tool(session_id=legacy_id, prompt="改档", effort="high")
        assert isinstance(legacy_err, ToolError) and "baseline_effort" in legacy_err
        assert Session.load(legacy_id).meta["effort"] == ""
        assert Session.load(legacy_id).meta["baseline_effort"] == ""

        # 8. 忙碌子会话 run_in_background=True 入队时不改 effort / workspace_dir
        step, started, release = router.gate("首轮完成")
        router.script("忙碌子任务", step, "二轮完成")
        router.script("父任务", "收到")
        await tool(prompt="忙碌子任务", model="test-subagent", effort="low", run_in_background=True)
        busy_id = _id_of("忙碌子任务")
        await started.wait()
        try:
            q_res = await tool(
                session_id=busy_id,
                prompt="追加",
                effort="max",
                workspace_dir=str(sub_abs),
                run_in_background=True,
            )
            assert "status: queued" in q_res
            assert Session.load(busy_id).meta["effort"] == "low"
            assert Session.load(busy_id).meta["workspace_dir"] == str(parent_ws)

            # status_only 摘要校验 effort 与 ws 展示
            busy_s = Session.load(busy_id)
            busy_s.ui_messages[-1]["blocks"] = [{
                "type": "tool",
                "name": "subagent",
                "args": {"title": "子任务", "model": "test-subagent", "effort": "high", "workspace_dir": "sub_rel"},
                "status": "running",
            }]
            busy_s.save_messages()
            status_report = await tool(session_id=busy_id, status_only=True)
            assert 'effort="high"' in status_report and 'ws="sub_rel"' in status_report
        finally:
            release.set()
            await _quiet()

    asyncio.run(case())
