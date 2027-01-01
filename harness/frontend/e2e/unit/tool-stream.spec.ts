import { expect, test } from "@playwright/test";
import { toViewMessages } from "../../src/adapter";
import { isAwaitingModel } from "../../src/messages/message-list";
import { extractPartialStringField, hasTrueFlag } from "../../src/messages/partial-json";
import { getDraftingLabel, getToolTarget } from "../../src/messages/tool-block";
import type { AssistantMessage, ToolBlock } from "../../src/messages/types";
import type { ServerMessage, StoredBlock } from "../../src/protocol";
import { initialState, reduce, type State } from "../../src/store";

const field = extractPartialStringField;

test("未闭合字符串、转义与半截序列", () => {
  expect(field('{"path": "src/ma', "path")).toBe("src/ma");
  expect(field('{"path":"a.txt","content":"x', "path")).toBe("a.txt");
  expect(field('{"command": "echo \\"hi\\" && ', "command")).toBe('echo "hi" && ');
  expect(field('{"command": "a\\nb\\tc\\\\d\\/', "command")).toBe("a\nb\tc\\d/");
  expect(field('{"q": "abc\\', "q")).toBe("abc");
  expect(field('{"q": "中\\u65', "q")).toBe("中");
  expect(field('{"q": "\\u4e2d\\u6587"}', "q")).toBe("中文");
  expect(field('{"q": "a\\ud83d', "q")).toBe("a");
  for (const partial of ["", "{", '{"pa', '{"path"', '{"path":', '{"path": ']) {
    expect(field(partial, "path")).toBe("");
  }
  // 任意前缀都不抛错，且结果单调增长
  const full = JSON.stringify({ n: 1, list: ["a", { path: "no" }], path: '深\\"/\n路径' });
  let previous = "";
  for (let end = 0; end <= full.length; end++) {
    const value = field(full.slice(0, end), "path");
    expect(value.startsWith(previous)).toBe(true);
    previous = value;
  }
  expect(previous).toBe('深\\"/\n路径');
});

test("嵌套对象与字符串内容里的同名伪键不命中", () => {
  expect(field('{"meta": {"path": "nested"}, "path": "top"}', "path")).toBe("top");
  expect(field('{"meta": {"path": "nested', "path")).toBe("");
  expect(field('{"content": "{\\"path\\": \\"fake\\"}", "path": "real', "path")).toBe("real");
  expect(field('{"content": "\\"path\\": \\"fake', "path")).toBe("");
  expect(field('{"tools": ["path", "x"], "path": "y"', "path")).toBe("y");
  expect(field('{"a": "path", "b": "no"}', "path")).toBe("");
});

const drafting = (name: string, argsText: string): ToolBlock => ({
  type: "tool", name, args: {}, status: "streaming", argsText,
});

test("subagent 按已到达的参数细分动词与摘要", () => {
  const label = (args: string) => getDraftingLabel(drafting("subagent", args));
  expect(label("")).toBe("正在撰写委派指令");
  expect(label('{"status_only": tr')).toBe("正在撰写委派指令");
  expect(label('{"status_only": true, "session_id": "s1"')).toBe("正在查询子任务状态");
  expect(label('{"session_id": "')).toBe("正在撰写委派指令");
  expect(label('{"session_id": "s1", "prompt": "继续')).toBe("正在准备追问子任务");
  expect(label('{"run_in_background":true,"prompt":"查')).toBe("正在准备后台子任务");
  expect(label('{"run_in_background": false')).toBe("正在撰写委派指令");
  expect(hasTrueFlag('{"prompt": "传 \\"status_only\\": true 即可"', "status_only")).toBe(false);

  const target = (args: string) => getToolTarget(drafting("subagent", args));
  expect(target('{"session_id": "s1"')).toBe("s1");
  expect(target('{"session_id": "s1", "prompt": "查缓')).toBe("查缓");
  expect(target('{"prompt": "查缓存", "title": "调研')).toBe("调研");
});

test("其他工具的摘要字段与通用外部工具兜底", () => {
  expect(getToolTarget(drafting("write", '{"path": "a.md", "content": "长'))).toBe("a.md");
  expect(getToolTarget(drafting("shell", '{"command": "ls -'))).toBe("ls -");
  expect(getToolTarget(drafting("bash", '{"command": "ls -'))).toBe("ls -");
  expect(getToolTarget(drafting("skill", '{"name": "demo'))).toBe("demo");
  expect(getToolTarget(drafting("skill", '{"name": "demo", "path": "references/a'))).toBe("demo · references/a");
  expect(getToolTarget(drafting("skill", '{"name": ""}'))).toBe("");
  expect(getDraftingLabel(drafting("skill", ""))).toBe("正在准备查阅技能");
  expect(getToolTarget(drafting("read", ""))).toBe("");
  expect(getToolTarget(drafting("ext_custom", ""))).toBe("");
  expect(getToolTarget(drafting("ext_custom", '{"topic": "agentsk'))).toBe("agentsk");
  expect(getDraftingLabel(drafting("ext_custom", ""))).toBe("正在准备调用 ext_custom");
});

const meta = { id: "a", title: "A", effort: "" as const, workspace_dir: ".", model: "m", provider: "", tools: [], skills: [], mcp: [], system_prompt: "" };
const loaded: ServerMessage = {
  type: "session_loaded", session_id: "a", meta, sessions: [{ id: "a", title: "A" }], queue: [], context_length: null,
  messages: [{ role: "assistant", blocks: [] }], draft: null, draft_seq: 0, retry: null,
};
const call = (seq: number, index: number, delta: string, name = "read"): ServerMessage => ({
  type: "stream_delta", session_id: "a", block_type: "tool_call", index, call_id: `c${index}`, name, delta, seq,
});
const run = (...actions: ServerMessage[]): State => actions.reduce(reduce, initialState);
const reply = (state: State) => state.loaded.a.messages[0] as AssistantMessage;
const running: ServerMessage = { type: "running_state", running_sessions: ["a"] };

test("增量按 index 归位，未变化的块保持引用", () => {
  const first = run(
    running, loaded,
    { type: "stream_delta", session_id: "a", block_type: "text", delta: "好", seq: 1 },
    call(2, 1, "", "shell"),
    call(3, 0, '{"pa'),
  );
  expect(reply(first).blocks).toMatchObject([
    { type: "text", streaming: false },
    { name: "read", callId: "c0", argsText: '{"pa', status: "streaming" },
    { name: "shell", callId: "c1", argsText: "" },
  ]);
  const second = reduce(first, call(4, 0, "th"));
  expect(reply(second).blocks[0]).toBe(reply(first).blocks[0]);
  expect(reply(second).blocks[2]).toBe(reply(first).blocks[2]);
  expect(reply(second).blocks[1]).toMatchObject({ argsText: '{"path' });
  expect(reduce(second, call(4, 0, "迟到"))).toBe(second);
  expect(isAwaitingModel(reply(second), true)).toBe(false);
});

test("messages 快照携带的草稿让待执行调用不断档", () => {
  const stored: StoredBlock = { type: "tool", call_id: "c0", name: "read", args: { path: "x" }, result: "", status: "running" };
  const state = run(running, loaded, call(1, 0, "{}"), call(2, 1, "{}"), {
    type: "messages", session_id: "a", sessions: [], data: [{ role: "assistant", blocks: [stored] }],
    draft: { thought: "", text: "", tool_calls: [{ index: 1, call_id: "c1", name: "read", args_text: "{}" }] },
  });
  expect(reply(state).blocks).toMatchObject([
    { callId: "c0", status: "running" },
    { callId: "c1", status: "streaming" },
  ]);
  // 不带 draft 即清空
  const settled = reduce(state, { type: "messages", session_id: "a", sessions: [], data: [{ role: "assistant", blocks: [stored] }] });
  expect(reply(settled).blocks).toHaveLength(1);
});

test("工具名未到达前不出卡片", () => {
  const [message] = toViewMessages("a", [{ role: "assistant", blocks: [] }], {
    thought: "", text: "", tool_calls: [{ index: 0, call_id: "", name: "", args_text: "" }],
  }, true) as AssistantMessage[];
  expect(message.blocks).toEqual([]);
});
