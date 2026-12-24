import { expect, test } from "@playwright/test";
import type { AssistantMessage } from "../../src/messages/types";
import type { ServerMessage, StoredMessage, TurnUsage } from "../../src/protocol";
import { initialState, reduce } from "../../src/store";
import { contextUsage, formatCost, formatTokens, usageDetail, usageSummary } from "../../src/usage";

const usage = (patch: Partial<TurnUsage> = {}): TurnUsage => ({
  model: "a/b",
  provider: "P",
  steps: 2,
  prompt_tokens: 14000,
  completion_tokens: 900,
  total_tokens: 27000,
  context_tokens: 14200,
  cost: 0.0064,
  cached_tokens: 8000,
  ...patch,
});

const turn = (value?: TurnUsage): StoredMessage => ({
  role: "assistant",
  blocks: [{ type: "text", content: "ok" }],
  ...(value && { usage: value }),
});

test("Token 与花费格式化", () => {
  expect([999, 1000, 14200, 1_048_576].map(formatTokens)).toEqual(["999", "1.0k", "14.2k", "1.05M"]);
  expect([0, 0.00001, 0.0064, 0.123, 1.234].map(formatCost)).toEqual([
    "$0.0000", "<$0.0001", "$0.0064", "$0.1230", "$1.23",
  ]);
});

test("底栏文本按缺失项省略", () => {
  expect(usageSummary(usage())).toBe("a/b (P) · 27.0k tokens · $0.0064");
  expect(usageSummary(usage({ provider: undefined, cost: undefined }))).toBe("a/b · 27.0k tokens");
  expect(usageSummary(usage({ model: undefined }))).toBe("27.0k tokens · $0.0064");
  expect(usageDetail(usage())).toBe("输入 14,000 / 输出 900 / 缓存 8,000 / 思考 0 / 2 步");
});

test("上下文用量取最新回合，花费累计整个会话", () => {
  const first = turn(usage({ prompt_tokens: 900, context_tokens: 1000, cost: 0.001 }));
  const second = turn(usage());
  expect(contextUsage([first, second], 20000)).toEqual({
    used: 14200, limit: 20000, percent: 71, input: 14000, cached: 8000, output: 200,
    sessionCost: expect.closeTo(0.0074),
  });
  // 回溯掉末轮后回退；新占位尚无用量时沿用上一轮
  expect(contextUsage([first], 20000)?.used).toBe(1000);
  expect(contextUsage([first, { role: "assistant", blocks: [] }], 20000)?.used).toBe(1000);
  expect(contextUsage([second], 100)?.percent).toBe(100);
});

test("窗口未知或旧存档无用量时隐藏，空会话显示 0%", () => {
  expect(contextUsage([turn(usage())], null)).toBeNull();
  expect(contextUsage([turn()], 20000)).toBeNull();
  expect(contextUsage([], 20000)).toMatchObject({ used: 0, percent: 0, sessionCost: 0 });
});

test("usage 与 context_length 变更触发新引用", () => {
  const meta = {
    id: "a", title: "A", effort: "" as const, workspace_dir: ".", model: "m",
    provider: "", tools: [], system_prompt: "",
  };
  const snapshot = (value: TurnUsage): ServerMessage => ({
    type: "messages", session_id: "a", data: [turn(value)], sessions: [],
  });
  const loaded = reduce(initialState, {
    type: "session_loaded", session_id: "a", meta, messages: [turn(usage())], sessions: [],
    draft: null, draft_seq: 0, retry: null, queue: [], context_length: null,
  });

  const same = reduce(loaded, snapshot(usage()));
  expect(same.loaded.a.messages).toBe(loaded.loaded.a.messages);
  const grown = reduce(same, snapshot(usage({ total_tokens: 30000 })));
  expect(grown.loaded.a.messages).not.toBe(same.loaded.a.messages);
  expect((grown.loaded.a.messages[0] as AssistantMessage).usage?.total_tokens).toBe(30000);

  const length = (model: string): ServerMessage => ({
    type: "context_length", session_id: "a", model, context_length: 200000,
  });
  expect(reduce(grown, length("other"))).toBe(grown);
  const known = reduce(grown, length("m"));
  expect(known.loaded.a.contextLength).toBe(200000);
  const updated = reduce(known, {
    type: "config_updated", session_id: "a", meta: { ...meta, model: "n" }, sessions: [], context_length: null,
  });
  expect(updated.loaded.a.contextLength).toBeNull();
});

test("未知事件不改变状态", () => {
  expect(reduce(initialState, { type: "from_newer_server" } as unknown as ServerMessage)).toBe(initialState);
});
