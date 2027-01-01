import { expect, test } from "@playwright/test";
import { isAwaitingModel } from "../../src/messages/message-list";
import type { Block, Message } from "../../src/messages/types";
import type { ServerMessage } from "../../src/protocol";
import { initialState, reduce } from "../../src/store";

const meta = { id: "a", title: "A", effort: "" as const, workspace_dir: ".", model: "m", provider: "", tools: [], skills: [], mcp: [], system_prompt: "" };
const retry = { attempt: 1, max_attempts: 3 };
const loaded: ServerMessage = {
  type: "session_loaded", session_id: "a", meta, sessions: [{ id: "a", title: "A" }], queue: [], context_length: null,
  messages: [{ role: "assistant", blocks: [{ type: "text", content: "上一步" }] }],
  draft: { thought: "", text: "半截" }, draft_seq: 2, retry: null,
};
const delta = (seq: number, text: string): ServerMessage => ({
  type: "stream_delta", session_id: "a", block_type: "text", delta: text, seq,
});

test("进入重试：丢弃半截草稿与迟到增量；清除与重连", () => {
  let state = reduce(reduce(initialState, loaded), { type: "retry_state", session_id: "a", retry, seq: 4 });
  expect(state.loaded.a).toMatchObject({ retry, draft: null, seq: 4 });
  expect(state.loaded.a.messages[0]).toMatchObject({ blocks: [{ content: "上一步" }] });
  expect(reduce(state, delta(4, "迟到"))).toBe(state);

  state = reduce(state, { type: "retry_state", session_id: "a", retry: null, seq: 4 });
  state = reduce(state, delta(5, "新"));
  expect(state.loaded.a).toMatchObject({ retry: null, draft: { text: "新" } });

  // 刷新时正在退避：快照带回状态；服务端重启后作废
  state = reduce(state, { ...loaded, draft: null, retry } as ServerMessage);
  expect(state.loaded.a.retry).toEqual(retry);
  state = reduce(state, { type: "init_state", agents: [], tools: [], sessions: [], running_sessions: [] });
  expect(state.loaded.a.retry).toBeNull();
});

test("等待提示的出现条件", () => {
  const reply = (...blocks: Block[]): Message => ({ role: "assistant", blocks, complete: false });
  const tool = (status: "running" | "completed" | "failed"): Block => ({ type: "tool", name: "read", args: {}, status });
  const thought: Block = { type: "thought", content: "t", streaming: false };

  expect(isAwaitingModel(reply(), true)).toBe(true);
  expect(isAwaitingModel(reply(thought, tool("completed")), true)).toBe(true);
  expect(isAwaitingModel(reply(tool("completed"), tool("failed")), true)).toBe(true);
  expect(isAwaitingModel(reply(tool("completed"), tool("running")), true)).toBe(false);
  expect(isAwaitingModel(reply({ ...thought, streaming: true }), true)).toBe(false);
  expect(isAwaitingModel(reply(thought, { type: "text", content: "x", streaming: true }), true)).toBe(false);
  expect(isAwaitingModel(reply(tool("completed"), { type: "interrupt", reason: "error" }), true)).toBe(false);
  expect(isAwaitingModel(reply(tool("completed")), false)).toBe(false);
  expect(isAwaitingModel({ role: "user", content: "x" }, true)).toBe(false);
});
