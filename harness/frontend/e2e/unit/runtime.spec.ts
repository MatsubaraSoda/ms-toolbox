import { expect, test } from "@playwright/test";
import { stripNotification, toViewMessages } from "../../src/adapter";
import { getSubagentSessionId, getToolTarget, getToolVerb } from "../../src/messages/tool-block";
import type { ToolBlock } from "../../src/messages/types";
import type { ServerMessage } from "../../src/protocol";
import { initialState, reduce, type Action, type State } from "../../src/store";

const meta = { id: "a", title: "A", effort: "" as const, workspace_dir: ".", model: "m", provider: "", tools: [], skills: [], mcp: [], system_prompt: "" };
const file = { name: "a.png", data_url: "data:image/png;base64,AA==" };
const loaded = (queue: { id: string; kind: "user"; content: string }[] = []): ServerMessage => ({
  type: "session_loaded", session_id: "a", meta, messages: [], sessions: [{ id: "a", title: "A" }],
  draft: null, draft_seq: 0, retry: null, queue, context_length: null,
});
const run = (state: State, ...actions: Action[]) => actions.reduce(reduce, state);
const inA = run(initialState, { type: "select", id: "a" }, loaded(), { type: "connection", connected: true });
const typed = (text: string): Action => ({ type: "draft_text", key: "a", text });

test("通知剥离外壳并转为通知卡片", () => {
  const content = '<subagent_notification session_id="c" title="子任务" status="error">\n[系统自动投递的后台子会话状态通知]\n\n**结论**\n</subagent_notification>';
  expect(stripNotification(content)).toBe("**结论**");
  const [message] = toViewMessages("a", [{ role: "user", content, kind: "subagent_notification", child_session_id: "c", status: "error" }], null, false);
  expect(message).toEqual({ role: "notification", childSessionId: "c", status: "error", content: "**结论**" });
});

test("撤回内容追加到草稿，不覆盖已输入文字", () => {
  const state = run(inA, loaded([{ id: "q", kind: "user", content: "旧" }]), typed("新"), {
    type: "queue_withdrawn", session_id: "a", item_id: "q", ok: true, item: { id: "q", kind: "user", content: "旧" },
  });
  expect(state.drafts.a.text).toBe("新\n旧");
  expect(state.loaded.a.queue).toEqual([]);
});

test("发送：排队确认、服务端拒绝与断线对账", () => {
  const sent = run(inA, typed("hi"), { type: "draft_add", key: "a", files: [file] }, { type: "submit", clientId: "k" });
  expect(sent.drafts.a).toEqual({ text: "", files: [] });
  const queued = run(sent, { type: "queue_state", session_id: "a", queue: [{ id: "k", kind: "user", content: "hi" }] });
  expect(queued.pending).toEqual([]);

  const rejected = run(sent, typed("later"), { type: "error", request_type: "submit_chat", message: "x" });
  expect(rejected.drafts.a).toEqual({ text: "later\nhi", files: [file] });

  const offline = run(sent, { type: "connection", connected: false });
  expect(offline.pending[0].orphaned).toBe(true);
  expect(run(offline, loaded()).drafts.a.text).toBe("hi");
  expect(run(offline, loaded([{ id: "k", kind: "user", content: "hi" }])).drafts.a.text).toBe("");
});

test("新建会话：回执后清空 #draft，保留发送后的新输入", () => {
  const sent = run(initialState, { type: "draft_text", key: "#draft", text: "hi" }, { type: "submit", clientId: "k" });
  expect(sent.drafts["#draft"].text).toBe("hi");
  const receipt = { ...loaded(), sessions: [{ id: "a", title: "A" }] } as ServerMessage;
  const created = run(sent, { type: "draft_text", key: "#draft", text: "hi more" }, receipt);
  expect(created.drafts["#draft"]).toBeUndefined();
  expect(created.drafts.a.text).toBe("more");
  expect(created.pending[0].sessionId).toBe("a");
});

test("内置工具与外部工具的通用紧凑摘要与动词", () => {
  const cases: [string, Record<string, unknown>, string][] = [
    ["read", { path: "p" }, "p"], ["write", { path: "p", content: "c" }, "p"], ["edit", { path: "p" }, "p"],
    ["shell", { command: "c" }, "c"], ["pwsh", { command: "c" }, "c"], ["bash", { command: "c" }, "c"],
    ["subagent", { prompt: "do", title: "t" }, "t"], ["subagent", { session_id: "s" }, "s"],
    ["skill", { name: "demo" }, "demo"],
    ["skill", { name: "demo", path: "references/guide.md" }, "demo · references/guide.md"],
    ["skill", { name: "" }, ""], ["skill", { name: "   " }, ""], ["skill", {}, ""],
    // 所有非内置外部工具统一走通用紧凑入参摘要（无特定工具名硬编码）
    ["ext_lookup", { keyword: "harness" }, "harness"],
    ["ext_multi", { city: "Tokyo", days: 3 }, "city=Tokyo, days=3"],
    ["ext_ping", {}, ""],
  ];
  for (const [name, args, target] of cases) {
    expect(getToolTarget({ type: "tool", name, args, status: "completed" })).toBe(target);
  }
  // shell 与旧存档 pwsh / bash 卡片均保持「运行命令」动词
  for (const name of ["shell", "pwsh", "bash"]) {
    expect(getToolVerb({ type: "tool", name, args: { command: "echo hi" }, status: "completed" })).toBe("运行命令");
  }
  // 任意非内置外部工具统一走「调用 <name>」动词
  expect(getToolVerb({ type: "tool", name: "ext_lookup", args: { keyword: "x" }, status: "completed" })).toBe(
    "调用 ext_lookup"
  );
});
const subagent = (args: Record<string, unknown>, result?: string): ToolBlock => ({
  type: "tool", name: "subagent", args, result, status: "completed",
});

test("subagent 动词按参数与返回细分", () => {
  const cases: [ToolBlock, string][] = [
    [subagent({ status_only: true, session_id: "s" }), "查询子任务状态"],
    [subagent({}), "查阅 Subagent 手册"],
    [subagent({ prompt: "", session_id: "", run_in_background: false }), "查阅 Subagent 手册"],
    [subagent({ effort: "high" }), "委派子任务"],
    [subagent({ workspace_dir: "./sub" }), "委派子任务"],
    [subagent({ system_prompt: "x" }), "委派子任务"],
    [subagent({ session_id: "s", prompt: "p" }, "session_id: s\nstatus: queued\n\n已排队"), "追加子任务指令"],
    [subagent({ session_id: "s" }), "续跑子任务"],
    [subagent({ session_id: "s", prompt: "p" }, "session_id: s\nstatus: completed\n\nx\nstatus: queued"), "追问子任务"],
    [subagent({ prompt: "p", run_in_background: true }), "启动后台子任务"],
    [subagent({ prompt: "p" }), "委派子任务"],
  ];
  for (const [block, verb] of cases) expect(getToolVerb(block)).toBe(verb);
});

test("subagent 子会话 ID 与标题摘要", () => {
  const id = "20261225_021542_c30170c6-0000";
  const block = subagent({ prompt: "p", title: "t" }, `session_id: ${id}\nstatus: completed\n\nok`);
  expect(getSubagentSessionId(block)).toBe(id);
  expect(getSubagentSessionId(subagent({ session_id: "arg" }, `session_id: ${id}`))).toBe("arg");
  expect(getToolTarget(block, () => "实时标题")).toBe("实时标题");
  expect(getToolTarget(block, () => undefined)).toBe("t");
  expect(getToolTarget(subagent({ session_id: id }))).toBe("c30170c6");
  expect(getToolTarget(subagent({}), () => "x")).toBe("");
});

test("通知携带 child_title", () => {
  const [message] = toViewMessages("a", [{ role: "user", content: "x", kind: "subagent_notification", child_session_id: "c", child_title: "侦察" }], null, false);
  expect(message).toMatchObject({ childTitle: "侦察" });
});

test("handoff 中断块与 handoff 后台通知正确适配", () => {
  const [assistant, notification] = toViewMessages(
    "a",
    [
      {
        role: "assistant",
        blocks: [
          { type: "text", content: "交接摘要" },
          { type: "interrupt", reason: "handoff", next_session_id: "next-1", next_title: "核心重构 (2)" },
        ],
      },
      {
        role: "user",
        kind: "subagent_notification",
        child_session_id: "child-1",
        child_title: "调研员",
        status: "handoff",
        content: '<subagent_notification session_id="child-1" title="调研员" status="handoff">\n[系统自动投递的后台子会话状态通知]\n\n已交接至 next-2\n</subagent_notification>',
      },
    ],
    null,
    false
  );
  expect(assistant).toEqual({
    role: "assistant",
    complete: false,
    blocks: [
      { type: "text", content: "交接摘要" },
      { type: "interrupt", reason: "handoff", nextSessionId: "next-1", nextTitle: "核心重构 (2)" },
    ],
  });
  expect(notification).toEqual({
    role: "notification",
    childSessionId: "child-1",
    childTitle: "调研员",
    status: "handoff",
    content: "已交接至 next-2",
  });
});
