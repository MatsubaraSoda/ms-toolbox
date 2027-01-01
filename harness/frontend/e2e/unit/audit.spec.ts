import { expect, test } from "@playwright/test";
import { renderMarkdown } from "../../src/markdown";
import type { ServerMessage, SessionMeta, StoredMessage } from "../../src/protocol";
import { initialState, reduce, type Action, type State } from "../../src/store";
import { createSocket } from "../../src/ws";

const meta: SessionMeta = {
  id: "a", title: "A", effort: "low", baseline_effort: "high",
  workspace_dir: ".", model: "m", provider: "", tools: [], skills: [], mcp: [], system_prompt: "",
};
const history: StoredMessage[] = [
  { role: "user", content: "hi" },
  { role: "assistant", blocks: [{ type: "tool", call_id: "1", name: "read", args: {}, status: "running" }] },
];
const loaded: ServerMessage = {
  type: "session_loaded", session_id: "a", meta, messages: history, sessions: [{ id: "a", title: "A" }],
  draft: null, draft_seq: 0, retry: null, queue: [], context_length: null,
};
const run = (state: State, ...actions: Action[]) => actions.reduce(reduce, state);
const inA = run(initialState, { type: "select", id: "a" }, loaded);

const rewound = (content: string): ServerMessage => ({
  type: "session_rewound", session_id: "a", messages: [], content, assets: [],
  meta: { ...meta, effort: "high", title: "A2" }, sessions: [{ id: "a", title: "A2" }],
});

test("回溯同步 meta 与标题；旁观标签页的空 content 不动草稿", () => {
  const typed = run(inA, { type: "draft_text", key: "a", text: "正在打字" });
  const bystander = reduce(typed, rewound(""));
  expect(bystander.loaded.a.meta).toMatchObject({ effort: "high", title: "A2" });
  expect(bystander.loaded.a.messages).toEqual([]);
  expect(bystander.drafts.a).toBe(typed.drafts.a);
  expect(reduce(typed, rewound("原文")).drafts.a.text).toBe("正在打字\n原文");
});

const initState = (sessions: string[], running: string[] = []): ServerMessage => ({
  type: "init_state", agents: [], tools: [], running_sessions: running,
  sessions: sessions.map((id) => ({ id, title: id.toUpperCase() })),
});

test("重连 init_state 重算非活跃会话视图，清理已消失会话的孤儿待确认项", () => {
  const live = run(
    inA,
    { type: "running_state", running_sessions: ["a"] },
    { type: "stream_delta", session_id: "a", block_type: "text", delta: "半截", seq: 1 },
    { type: "submit", clientId: "keep" },
    { type: "select", id: "gone" },
    { type: "submit", clientId: "lost" },
    { type: "select", id: null },
    { type: "connection", connected: false }
  );
  const next = reduce(live, initState(["a"]));
  expect(JSON.stringify(next.loaded.a.messages)).not.toContain("半截");
  expect(JSON.stringify(next.loaded.a.messages)).toContain('"cancelled"');
  expect(next.pending.map((p) => p.clientId)).toEqual(["keep"]);
});

test("load_session 失败：只处理报错会话的孤儿项，内容退回草稿", () => {
  const offline = run(
    inA,
    { type: "draft_text", key: "a", text: "没发出去" },
    { type: "submit", clientId: "k" },
    { type: "connection", connected: false }
  );
  const error = (session_id: string): ServerMessage => ({ type: "error", request_type: "load_session", message: "x", session_id });
  expect(reduce(offline, error("z"))).toBe(offline);
  const next = reduce(offline, error("a"));
  expect(next.pending).toEqual([]);
  expect(next.drafts.a.text).toBe("没发出去");
});

test("math: false 不解析 $，默认仍解析", () => {
  const source = '$env:A = "$PWD"';
  expect(renderMarkdown(source, { math: false })).toBe("<p>$env:A = &quot;$PWD&quot;</p>\n");
  expect(renderMarkdown("$x^2$")).toContain("mathjax-process");
  expect(renderMarkdown("$$\nx\n$$", { math: false })).not.toContain("mathjax-process");
});

test("连接未就绪时丢弃消息，重连后不补发", () => {
  const sent: string[] = [];
  let current: FakeSocket;
  class FakeSocket {
    static OPEN = 1;
    readyState = 0;
    listeners: Record<string, () => void> = {};
    constructor() {
      current = this;
    }
    addEventListener(type: string, listener: () => void) {
      this.listeners[type] = listener;
    }
    send(data: string) {
      sent.push(data);
    }
  }
  const globals = globalThis as Record<string, unknown>;
  const saved = { WebSocket: globals.WebSocket, location: globals.location };
  Object.assign(globals, { WebSocket: FakeSocket, location: { protocol: "http:", host: "test" } });
  try {
    const socket = createSocket({ onMessage: () => {}, onStatus: () => {} });
    expect(socket.send({ type: "init_session" })).toBe(false);
    current!.readyState = 1;
    current!.listeners.open();
    expect(sent).toEqual([]);
    expect(socket.send({ type: "init_session" })).toBe(true);
    expect(sent).toHaveLength(1);
  } finally {
    Object.assign(globals, saved);
  }
});
