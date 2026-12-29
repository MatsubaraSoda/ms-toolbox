import { expect, test } from "@playwright/test";
import { applyPreset, DEFAULT_EFFORT, DEFAULT_TOOLS, EMPTY_CONFIG, initialConfig, normalizeTools } from "../../src/agent-preset";
import type { ServerMessage, SessionConfig } from "../../src/protocol";
import { findCopiedSession, initialState, reduce, type Action, type State } from "../../src/store";

const config: SessionConfig = { effort: "low", workspace_dir: "w", model: "m", provider: "p", tools: ["read"], system_prompt: "s" };
const meta = { ...config, id: "a", title: "A" };
const sessions = [{ id: "a", title: "A" }];
const loaded: ServerMessage = {
  type: "session_loaded", session_id: "a", meta, messages: [], sessions, draft: null, draft_seq: 0, retry: null, queue: [], context_length: null,
};
const run = (state: State, ...actions: Action[]) => actions.reduce(reduce, state);
const inA = run(initialState, { type: "select", id: "a" }, loaded);
const failed: ServerMessage = { type: "workspace_error", message: "文件夹不存在" };

test("预设只覆盖已声明字段，默认 effort 为 medium，遵守历史旧存档锁定与精确工具去重", () => {
  expect(DEFAULT_TOOLS).toEqual(["read", "write", "edit", "shell", "subagent", "skill"]);
  expect(DEFAULT_EFFORT).toBe("medium");
  expect(EMPTY_CONFIG.effort).toBe("medium");
  expect(initialConfig([]).effort).toBe("medium");
  expect(initialConfig([{ name: "1", model: "first" }, { name: "2", model: "second" }])).toMatchObject({
    model: "first",
    effort: "medium",
  });
  expect(applyPreset(config, { name: "x", model: "n", provider: "" })).toEqual({ ...config, model: "n", provider: "" });
  expect(applyPreset(config, { name: "x", effort: "high" }, { locked: true }).effort).toBe("low");
  expect(applyPreset({ ...config, effort: "" }, { name: "x", effort: "high" }, { locked: true }).effort).toBe("");
  expect(applyPreset(config, { name: "x", effort: "" }).effort).toBe("low");
  expect(applyPreset(config, { name: "x", effort: "xhigh" }).effort).toBe("xhigh");
  expect(applyPreset(config, { name: "x", tools: ["shell", "ext_lookup"] }).tools).toEqual(["shell", "ext_lookup"]);
  expect(normalizeTools(["read", "shell", "ext_lookup", "read"])).toEqual(["read", "shell", "ext_lookup"]);
  expect(normalizeTools(["pwsh", "bash"])).toEqual(["pwsh", "bash"]);
});

test("复制：认出副本而非同时出现的其他会话", () => {
  const state = run(inA, { type: "copy", sessionId: "a" });
  const reply: ServerMessage = {
    type: "session_copied", sessions: [{ id: "child", title: "子任务" }, { id: "b", title: "A (1)" }, ...sessions],
  };
  expect(findCopiedSession(state, reply)).toBe("b");
  expect(reduce(state, reply).copying).toBeUndefined();
  expect(findCopiedSession(inA, reply)).toBeUndefined();
});

test("删除当前会话回到 #draft，删除其他会话不切换", () => {
  const gone = run(inA, { type: "session_deleted", session_id: "a", sessions: [] });
  expect(gone.activeId).toBeNull();
  expect(gone.loaded.a).toBeUndefined();
  expect(run(inA, { type: "session_deleted", session_id: "z", sessions }).activeId).toBe("a");
});

test("workspace_error 归属发起方，不丢草稿", () => {
  const saved = run(inA, { type: "save_config", sessionId: "a" }, failed);
  expect(saved.workspaceError).toEqual({ sessionId: "a", message: "文件夹不存在" });
  expect(saved.loaded.a.meta).toBe(inA.loaded.a.meta);
  const created = run(initialState, { type: "new_config", config }, { type: "submit", clientId: "k" }, failed);
  expect(created).toMatchObject({ newConfig: config, pending: [], workspaceError: { sessionId: null } });
});

test("预设局部覆盖不引入未声明字段（含 title）", () => {
  expect(applyPreset(config, { name: "x", tools: ["shell"] })).toEqual({ ...config, tools: ["shell"] });
  expect(applyPreset(config, { name: "x", tools: ["ext_lookup"] })).toEqual({ ...config, tools: ["ext_lookup"] });
});

test("#draft 标题独立于配置保存，建会话后清空", () => {
  const typed = run(initialState, { type: "new_title", title: "我的标题" });
  expect(typed.newConfig).toBeNull();
  expect(run(typed, { type: "select", id: "a" }, loaded, { type: "select", id: null }).newTitle).toBe("我的标题");
  const created = run(typed, { type: "submit", clientId: "k" }, { ...loaded, session_id: "b" } as ServerMessage);
  expect(created.newTitle).toBe("");
});

test("改名与保存设置同步会话列表和 meta.title", () => {
  const renamed = [{ id: "a", title: "B" }];
  const viaSidebar = run(inA, { type: "session_renamed", sessions: renamed });
  expect(viaSidebar.loaded.a.meta.title).toBe("B");
  const viaSettings = run(inA, { type: "config_updated", session_id: "a", meta: { ...meta, title: "B" }, sessions: renamed, context_length: null });
  expect(viaSettings.sessions).toEqual(renamed);
  expect(viaSettings.loaded.a.meta.title).toBe("B");
});
