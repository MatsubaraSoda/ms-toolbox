import { expect, test } from "@playwright/test";
import { contextLevel } from "../../src/context-ring";
import { extractReplyCopyText } from "../../src/messages/assistant-footer";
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
  expect(usageSummary(usage())).toBe("a/b (P)");
  expect(usageSummary(usage({ provider: undefined, cost: undefined }))).toBe("a/b");
  expect(usageSummary(usage({ model: undefined }))).toBe("P");
  expect(usageSummary(usage({ model: undefined, provider: undefined }))).toBe("");
  expect(usageDetail(usage())).toBe("输入 14,000 / 输出 900 / 缓存 8,000 / 思考 0 / 2 步");
});

test("上下文用量取最新回合，花费优先取后端持久化 total_cost", () => {
  const first = turn(usage({ prompt_tokens: 900, context_tokens: 1000, cost: 0.001 }));
  const second = turn(usage());
  expect(contextUsage([first, second], 20000)).toEqual({
    used: 14200,
    limit: 20000,
    contextLength: 20000,
    handoffLimit: 0,
    pricingCliff: null,
    percent: 71,
    input: 14000,
    cached: 8000,
    output: 200,
    sessionCost: expect.closeTo(0.0074),
  });
  // 后端持久化 total_cost 优先（包括 rewind 后不回退、copy 后重置为 0）
  expect(contextUsage([first], 20000, 0, null, 0.0128)?.sessionCost).toBeCloseTo(0.0128);
  expect(contextUsage([first, second], 20000, 0, null, 0)?.sessionCost).toBe(0);
  // 回溯掉末轮后回退；新占位尚无用量时沿用上一轮
  expect(contextUsage([first], 20000)?.used).toBe(1000);
  expect(contextUsage([first, { role: "assistant", blocks: [] }], 20000)?.used).toBe(1000);
  expect(contextUsage([second], 100)?.percent).toBe(100);
});

test("开启自动交接水位时：进度与预警对齐 handoffLimit，保留总窗口与涨价悬崖", () => {
  const near = turn(usage({ prompt_tokens: 189_600, context_tokens: 190_000 }));
  const result = contextUsage([near], 1_000_000, 231_200, 272_000)!;
  expect(result).toMatchObject({
    used: 190_000,
    limit: 231_200,
    contextLength: 1_000_000,
    handoffLimit: 231_200,
    pricingCliff: 272_000,
  });
  expect(result.percent).toBeCloseTo((190_000 / 231_200) * 100, 5);
  expect(contextLevel(result)).toBe("warning");

  const calm = contextUsage([turn(usage({ prompt_tokens: 150_000, context_tokens: 150_400 }))], 1_000_000, 231_200, 272_000)!;
  expect(contextLevel(calm)).toBe("normal");

  const over = contextUsage([turn(usage({ prompt_tokens: 235_000, context_tokens: 235_400 }))], 1_000_000, 231_200, 272_000)!;
  expect(over.percent).toBe(100);
  expect(contextLevel(over)).toBe("danger");

  // 无总窗口但开启 handoffLimit 时仍按 handoffLimit 计算
  const nonCatalog = contextUsage([turn(usage({ prompt_tokens: 127_600, context_tokens: 128_000 }))], null, 256_000, null)!;
  expect(nonCatalog).toMatchObject({ limit: 256_000, contextLength: null, handoffLimit: 256_000, percent: 50 });
  expect(contextLevel(nonCatalog)).toBe("normal");
});

test("窗口未知或旧存档无用量时隐藏，空会话显示 0%", () => {
  expect(contextUsage([turn(usage())], null)).toBeNull();
  expect(contextUsage([turn()], 20000)).toBeNull();
  expect(contextUsage([], 20000)).toMatchObject({ used: 0, percent: 0, sessionCost: 0 });
});

test("usage、context_length 与 handoff 元数据变更触发新引用", () => {
  const meta = {
    id: "a", title: "A", effort: "" as const, workspace_dir: ".", model: "m",
    provider: "", tools: [], skills: [], mcp: [], system_prompt: "",
  };
  const snapshot = (value: TurnUsage): Extract<ServerMessage, { type: "messages" }> => ({
    type: "messages", session_id: "a", data: [turn(value)], sessions: [],
  });
  const loaded = reduce(initialState, {
    type: "session_loaded", session_id: "a", meta, messages: [turn(usage())], total_cost: 0.0064,
    sessions: [], draft: null, draft_seq: 0, retry: null, queue: [], context_length: null,
    handoff_limit: 256_000, pricing_cliff: null,
  });
  expect(loaded.loaded.a).toMatchObject({
    contextLength: null, handoffLimit: 256_000, pricingCliff: null, totalCost: 0.0064,
  });

  const same = reduce(loaded, snapshot(usage()));
  expect(same.loaded.a.messages).toBe(loaded.loaded.a.messages);
  expect(same.loaded.a.totalCost).toBe(0.0064);
  const grown = reduce(same, { ...snapshot(usage({ total_tokens: 30000 })), total_cost: 0.0128 });
  expect(grown.loaded.a.messages).not.toBe(same.loaded.a.messages);
  expect(grown.loaded.a.totalCost).toBe(0.0128);
  expect((grown.loaded.a.messages[0] as AssistantMessage).usage?.total_tokens).toBe(30000);

  const rewound = reduce(grown, {
    type: "session_rewound", session_id: "a", messages: [], total_cost: 0.0128,
    content: "", assets: [], meta, sessions: [],
  });
  expect(rewound.loaded.a.totalCost).toBe(0.0128);

  const length = (model: string): ServerMessage => ({
    type: "context_length", session_id: "a", model, context_length: 1_000_000,
    handoff_limit: 231_200, pricing_cliff: 272_000,
  });
  expect(reduce(grown, length("other"))).toBe(grown);
  const known = reduce(grown, length("m"));
  expect(known.loaded.a).toMatchObject({
    contextLength: 1_000_000, handoffLimit: 231_200, pricingCliff: 272_000,
  });
  const updated = reduce(known, {
    type: "config_updated", session_id: "a", meta: { ...meta, model: "n" }, sessions: [],
    context_length: null, handoff_limit: 0, pricing_cliff: null,
  });
  expect(updated.loaded.a).toMatchObject({ contextLength: null, handoffLimit: 0, pricingCliff: null });
});

test("未知事件不改变状态", () => {
  expect(reduce(initialState, { type: "from_newer_server" } as unknown as ServerMessage)).toBe(initialState);
});

test("回复底栏复制正文判空：纯空白字符串不显示复制按钮", () => {
  const msg = (blocks: AssistantMessage["blocks"], complete = true): AssistantMessage => ({
    role: "assistant",
    blocks,
    complete,
  });

  expect(extractReplyCopyText(msg([]))).toBeNull();
  expect(extractReplyCopyText(msg([{ type: "text", content: "" }]))).toBeNull();
  expect(extractReplyCopyText(msg([{ type: "text", content: "\n" }]))).toBeNull();
  expect(extractReplyCopyText(msg([{ type: "text", content: "  \t\n  " }]))).toBeNull();
  expect(
    extractReplyCopyText(msg([{ type: "thought", content: "思考" }, { type: "text", content: "\n" }]))
  ).toBeNull();
  expect(extractReplyCopyText(msg([{ type: "text", content: "有效正文" }], false))).toBeNull();
  expect(extractReplyCopyText(msg([{ type: "text", content: "有效正文" }]))).toBe("有效正文");
  expect(
    extractReplyCopyText(msg([{ type: "text", content: "第一段" }, { type: "text", content: "第二段" }]))
  ).toBe("第一段\n\n第二段");
});
