import { expect, test } from "@playwright/test";
import { toViewMessages } from "../../src/adapter";
import type { AssistantMessage } from "../../src/messages/types";
import type { ServerMessage, StoredMessage } from "../../src/protocol";
import { initialState, reduce, type State } from "../../src/store";

const meta = {
  id: "a",
  title: "A",
  effort: "" as const,
  workspace_dir: ".",
  model: "m",
  provider: "",
  tools: [],
  skills: [],
  mcp: [],
  system_prompt: "",
};

const history = (): StoredMessage[] => [
  { role: "user", content: "hi" },
  {
    role: "assistant",
    blocks: [{ type: "tool", call_id: "1", name: "read", args: { path: "x" }, result: "ok", status: "completed" }],
  },
];

const loaded = (id: string, draft_seq = 0): ServerMessage => ({
  type: "session_loaded",
  session_id: id,
  meta: { ...meta, id },
  messages: history(),
  sessions: [{ id, title: id }],
  draft: null,
  draft_seq,
  retry: null,
  queue: [],
  context_length: null,
});

const delta = (seq: number, text: string, block_type: "text" | "thought" = "text"): ServerMessage => ({
  type: "stream_delta",
  session_id: "a",
  block_type,
  delta: text,
  seq,
});

const run = (...actions: ServerMessage[]): State => actions.reduce(reduce, initialState);
const reply = (state: State, id = "a") => state.loaded[id].messages[1] as AssistantMessage;

test("未变化的消息与块保持同一引用", () => {
  const first = run({ type: "running_state", running_sessions: ["a"] }, loaded("a"), delta(1, "想", "thought"), delta(2, "答"));
  const second = reduce(first, delta(3, "案"));
  expect(second.loaded.a.messages[0]).toBe(first.loaded.a.messages[0]);
  expect(reply(second).blocks[0]).toBe(reply(first).blocks[0]);
  expect(reply(second).blocks[1]).toBe(reply(first).blocks[1]);
  expect(reply(second).blocks[2]).toMatchObject({ content: "答案", streaming: true });

  const snapshot: ServerMessage = { type: "messages", session_id: "a", data: history(), sessions: [] };
  const settled = reduce(second, snapshot);
  expect(reply(settled).blocks).toHaveLength(1);
  expect(reply(settled).blocks[0]).toBe(reply(first).blocks[0]);
  expect(reduce(settled, snapshot).loaded.a.messages).toBe(settled.loaded.a.messages);
});

test("seq <= draft_seq 的增量被丢弃，快照后迟到增量不重字", () => {
  let state = run(loaded("a", 5));
  expect(reduce(state, delta(5, "旧"))).toBe(state);
  state = reduce(state, delta(6, "新"));
  state = reduce(state, { type: "messages", session_id: "a", data: history(), sessions: [] });
  expect(reduce(state, delta(6, "新"))).toBe(state);
  expect(reduce(state, delta(7, "续")).loaded.a.draft?.text).toBe("续");
});

test("旧存档兼容：缺 status / seconds，残留 running，附件地址", () => {
  const stored: StoredMessage[] = [
    { role: "user", content: "", assets: [{ saved_name: "a b.png", orig_name: "o.png" }] },
    {
      role: "assistant",
      blocks: [
        { type: "thought", content: "t" },
        { type: "tool", name: "read", args: {}, result: "ok" },
        { type: "tool", name: "pwsh", args: {}, result: "工具执行已中止。" },
        { type: "tool", name: "pwsh", args: {}, status: "running" },
      ],
    },
  ];
  const [user, assistant] = toViewMessages("s 1", stored, null, false);
  expect(user).toMatchObject({ assets: [{ name: "o.png", url: "/sessions/s%201/assets/a%20b.png" }] });
  expect(assistant).toMatchObject({
    complete: true,
    blocks: [{ streaming: false }, { status: "completed" }, { status: "cancelled" }, { status: "cancelled" }],
  });
  expect(toViewMessages("s", stored, null, true)[1]).toMatchObject({ complete: false });
});

test("按 session_id 隔离，未加载会话忽略增量", () => {
  const state = run(loaded("a"), loaded("b"));
  const next = reduce(state, delta(1, "只给 a"));
  expect(next.loaded.b).toBe(state.loaded.b);
  expect(reply(next).blocks).toHaveLength(2);
  expect(reduce(state, { ...delta(1, "x"), session_id: "c" } as ServerMessage)).toBe(state);
});
