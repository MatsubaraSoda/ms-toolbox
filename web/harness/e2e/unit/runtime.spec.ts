import { expect, test } from "@playwright/test";
import { stripNotification, toViewMessages } from "../../src/adapter";
import { getToolTarget } from "../../src/messages/tool-block";
import type { ServerMessage } from "../../src/protocol";
import { initialState, reduce, type Action, type State } from "../../src/store";

const meta = { id: "a", title: "A", effort: "" as const, workspace_dir: ".", model: "m", provider: "", tools: [], system_prompt: "" };
const file = { name: "a.png", data_url: "data:image/png;base64,AA==" };
const loaded = (queue: { id: string; kind: "user"; content: string }[] = []): ServerMessage => ({
  type: "session_loaded", session_id: "a", meta, messages: [], sessions: [{ id: "a", title: "A" }],
  draft: null, draft_seq: 0, queue,
});
const run = (state: State, ...actions: Action[]) => actions.reduce(reduce, state);
const inA = run(initialState, { type: "select", id: "a" }, loaded(), { type: "connection", connected: true });
const typed = (text: string): Action => ({ type: "draft_text", key: "a", text });

test("通知剥离外壳并转为通知卡片", () => {
  const content = '<subagent_notification session_id="c" status="error">\n[系统自动投递的后台子会话完工通知，非用户发言]\n\n**结论**\n</subagent_notification>';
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

test("8 个内置工具的摘要键", () => {
  const cases: [string, Record<string, unknown>, string][] = [
    ["read", { path: "p" }, "p"], ["write", { path: "p", content: "c" }, "p"], ["edit", { path: "p" }, "p"],
    ["pwsh", { command: "c" }, "c"], ["bash", { command: "c" }, "c"], ["web_search", { query: "q" }, "q"],
    ["web_fetch", { url: "u" }, "u"], ["subagent", { prompt: "do", title: "t" }, "t"], ["subagent", { session_id: "s" }, "s"],
  ];
  for (const [name, args, target] of cases) {
    expect(getToolTarget({ type: "tool", name, args, status: "completed" })).toBe(target);
  }
});