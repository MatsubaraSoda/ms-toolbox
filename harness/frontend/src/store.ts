/** 纯 reducer + 订阅：唯一的前端状态源。不碰 DOM 与 WebSocket */
import { toViewMessages } from "./adapter";
import {
  draftKey,
  EMPTY_DRAFT,
  mergeDraft,
  NEW_DRAFT_KEY,
  subtractSent,
  type ComposerDraft,
  type PendingSubmit,
} from "./drafts";
import type { Message } from "./messages/types";
import type {
  AgentPreset,
  Draft,
  DraftToolCall,
  McpServerInfo,
  QueueItem,
  RetryState,
  ServerMessage,
  SessionConfig,
  SessionMeta,
  SessionSummary,
  StoredMessage,
} from "./protocol";

export interface SessionState {
  meta: SessionMeta;
  stored: StoredMessage[];
  /** 后端 meta.json 持久化的单会话累计花费（undefined 表示旧服务端未下发） */
  totalCost?: number;
  draft: Draft | null;
  /** 已应用的最大流式序号 */
  seq: number;
  /** 自动重试中；null 表示没有 */
  retry: RetryState | null;
  queue: QueueItem[];
  contextLength: number | null;
  /** 生效自动交接水位（0 表示已关闭） */
  handoffLimit: number;
  /** OpenRouter 长上下文涨价悬崖（无则为 null） */
  pricingCliff: number | null;
  messages: Message[];
}

export interface State {
  connected: boolean;
  /** null 表示新建对话 */
  activeId: string | null;
  agents: AgentPreset[];
  tools: string[];
  skills: string[];
  mcpServers: McpServerInfo[];
  sessions: SessionSummary[];
  running: string[];
  loaded: Record<string, SessionState>;
  /** 按会话键（#draft 或 sessionId）隔离的未发送内容；服务端快照与增量从不写它 */
  drafts: Record<string, ComposerDraft>;
  pending: PendingSubmit[];
  /** #draft 的对话配置；null 表示未改过，跟随 agents[0] */
  newConfig: SessionConfig | null;
  /** #draft 的自定义标题；空串表示沿用默认 */
  newTitle: string;
  /** 以下两类回执不带来源信息，需记录请求发起方（undefined 表示无在途请求） */
  saving?: string;
  copying?: string;
  workspaceError: { sessionId: string | null; message: string } | null;
}

export type Action =
  | ServerMessage
  | { type: "select"; id: string | null }
  | { type: "connection"; connected: boolean }
  | { type: "draft_text"; key: string; text: string }
  | { type: "draft_add"; key: string; text?: string; files?: ComposerDraft["files"] }
  | { type: "draft_remove_file"; key: string; index: number }
  | { type: "submit"; clientId: string }
  | { type: "new_config"; config: SessionConfig }
  | { type: "new_title"; title: string }
  | { type: "save_config"; sessionId: string }
  | { type: "copy"; sessionId: string }
  | { type: "clear_workspace_error" };

export const initialState: State = {
  connected: false,
  activeId: null,
  agents: [],
  tools: [],
  skills: [],
  mcpServers: [],
  sessions: [],
  running: [],
  loaded: {},
  drafts: {},
  pending: [],
  newConfig: null,
  newTitle: "",
  workspaceError: null,
};

/** 结构共享：内容未变的子树沿用旧引用（视图层靠引用判断是否重建 DOM） */
export function share<T>(prev: unknown, next: T): T {
  if (prev === next || !prev || !next || typeof prev !== "object" || typeof next !== "object") {
    return next;
  }
  if (Array.isArray(prev) !== Array.isArray(next)) return next;

  const before = prev as Record<string, unknown>;
  const entries = Object.entries(next).map(
    ([key, value]) => [key, share(before[key], value)] as const
  );
  const same =
    entries.length === Object.keys(before).length &&
    entries.every(([key, value]) => key in before && before[key] === value);
  if (same) return prev as T;
  return (
    Array.isArray(next) ? entries.map(([, value]) => value) : Object.fromEntries(entries)
  ) as T;
}

type StreamDelta = Extract<ServerMessage, { type: "stream_delta" }>;

/** 按 index 更新草稿中的工具调用槽位 */
function appendDelta(draft: Draft | null, action: StreamDelta): Draft {
  const base = draft ?? { thought: "", text: "" };
  if (action.block_type !== "tool_call") {
    return { ...base, [action.block_type]: base[action.block_type] + action.delta };
  }
  const calls = base.tool_calls ?? [];
  const prior: DraftToolCall = calls.find((c) => c.index === action.index) ??
    { index: action.index, call_id: "", name: "", args_text: "" };
  const call: DraftToolCall = {
    index: action.index,
    call_id: action.call_id || prior.call_id,
    name: action.name || prior.name,
    args_text: prior.args_text + action.delta,
  };
  const others = calls.filter((c) => c.index !== action.index);
  return { ...base, tool_calls: [...others, call].sort((a, b) => a.index - b.index) };
}

/** 写入单个会话并重算视图消息 */
function withSession(state: State, id: string, patch: Partial<SessionState>): State {
  const prev = state.loaded[id];
  const next = { ...prev, ...patch } as SessionState;
  next.messages = share(
    prev?.messages,
    toViewMessages(id, next.stored, next.draft, state.running.includes(id))
  );
  return { ...state, loaded: { ...state.loaded, [id]: next } };
}

/** 仅更新已加载的会话；未加载的等 session_loaded 整体给出 */
function patchSession(state: State, id: string, patch: Partial<SessionState>): State {
  return state.loaded[id] ? withSession(state, id, patch) : state;
}

function setDraft(state: State, key: string, draft: ComposerDraft): State {
  return { ...state, drafts: { ...state.drafts, [key]: draft } };
}

function addToDraft(state: State, key: string, incoming: Partial<ComposerDraft>): State {
  return setDraft(state, key, mergeDraft(state.drafts[key] ?? EMPTY_DRAFT, incoming));
}

/** 移除已在服务端出现（队列或消息）的待确认项 */
function confirm(state: State, ids: (string | undefined)[]): State {
  const pending = state.pending.filter((p) => !ids.includes(p.clientId));
  return pending.length === state.pending.length ? state : { ...state, pending };
}

const clientIds = (messages: StoredMessage[]) =>
  messages.map((m) => (m.role === "user" ? m.client_id : undefined));

/** session_loaded 是否为本端新建会话的回执 */
export function isCreationReceipt(state: State, action: ServerMessage): boolean {
  return (
    action.type === "session_loaded" &&
    action.messages.length === 0 &&
    !state.sessions.some((s) => s.id === action.session_id) &&
    state.pending.some((p) => p.sessionId === null)
  );
}

function adoptNewSession(state: State, id: string): State {
  const sent = state.pending.find((p) => p.sessionId === null)!;
  const { [NEW_DRAFT_KEY]: draft = EMPTY_DRAFT, ...drafts } = state.drafts;
  return {
    ...state,
    newConfig: null,
    newTitle: "",
    workspaceError: null,
    drafts: { ...drafts, [id]: subtractSent(draft, sent) },
    pending: state.pending.map((p) => (p === sent ? { ...p, sessionId: id } : p)),
  };
}

/** 写入会话列表，并把改名同步进已载入会话的 meta */
function withSessions(state: State, sessions: SessionSummary[]): State {
  let next: State = { ...state, sessions: share(state.sessions, sessions) };
  for (const { id, title } of sessions) {
    const meta = next.loaded[id]?.meta;
    if (meta && meta.title !== title) next = withSession(next, id, { meta: { ...meta, title } });
  }
  return next;
}

/** submit_chat 被拒：后端按序处理，对应最早的待确认项（附件错误优先匹配带附件者） */
function rejectSubmit(state: State, message: string): State {
  const failed =
    (message.includes("附件") && state.pending.find((p) => p.files.length)) || state.pending[0];
  if (!failed) return state;
  const next = { ...state, pending: state.pending.filter((p) => p !== failed) };
  // 新建会话尚未回执时 #draft 从未清空
  if (failed.sessionId === null) return next;
  return addToDraft(next, failed.sessionId, { text: failed.content, files: failed.files });
}

/** 断线前发出、服务端快照里见不到的提交退回草稿 */
function restoreOrphans(state: State, id: string): State {
  let next = state;
  for (const lost of state.pending.filter((p) => p.orphaned && p.sessionId === id)) {
    next = addToDraft(next, id, { text: lost.content, files: lost.files });
    next = confirm(next, [lost.clientId]);
  }
  return next;
}

function reduceReceipt(state: State, action: Extract<ServerMessage, { type: "session_loaded" }>): State {
  const id = action.session_id;
  const base = isCreationReceipt(state, action) ? adoptNewSession(state, id) : state;
  const next = confirm(base, [...clientIds(action.messages), ...action.queue.map((q) => q.id)]);
  return restoreOrphans(next, id);
}

/** session_copied 不带新 id：在新增会话中按后端的「原标题 (n)」规则认出副本 */
export function findCopiedSession(state: State, action: ServerMessage): string | undefined {
  if (action.type !== "session_copied" || !state.copying) return;
  const title = state.sessions.find((s) => s.id === state.copying)?.title ?? "";
  const prefix = `${title.replace(/ \(\d+\)$/, "")} (`;
  const added = action.sessions.filter((s) => !state.sessions.some((old) => old.id === s.id));
  return (added.find((s) => s.title.startsWith(prefix)) ?? added[0])?.id;
}

export function reduce(state: State, action: Action): State {
  switch (action.type) {
    case "select":
      return { ...state, activeId: action.id };
    case "connection":
      if (action.connected) return { ...state, connected: true };
      return {
        ...state,
        connected: false,
        saving: undefined,
        copying: undefined,
        // 新建请求无从对账：丢弃记录（#draft 内容仍在）；已有会话等重连后的快照对账
        pending: state.pending
          .filter((p) => p.sessionId !== null)
          .map((p) => ({ ...p, orphaned: true })),
      };
    case "draft_text":
      return setDraft(state, action.key, {
        ...(state.drafts[action.key] ?? EMPTY_DRAFT),
        text: action.text,
      });
    case "draft_add":
      return addToDraft(state, action.key, { text: action.text, files: action.files });
    case "draft_remove_file": {
      const draft = state.drafts[action.key] ?? EMPTY_DRAFT;
      const files = draft.files.filter((_, i) => i !== action.index);
      return setDraft(state, action.key, { ...draft, files });
    }
    case "submit": {
      const key = draftKey(state.activeId);
      const draft = state.drafts[key] ?? EMPTY_DRAFT;
      const pending = [
        ...state.pending,
        {
          clientId: action.clientId,
          sessionId: state.activeId,
          content: draft.text.trim(),
          files: draft.files,
        },
      ];
      // #draft 要等 session_loaded 回执才清空
      return state.activeId === null
        ? { ...state, pending }
        : setDraft({ ...state, pending }, key, EMPTY_DRAFT);
    }
    case "init_state": {
      // 服务端可能已重启：序号归零、草稿作废，并按最新运行态重算各会话视图（share 保住展开态）
      const exists = new Set(action.sessions.map((s) => s.id));
      let next: State = {
        ...state,
        agents: share(state.agents, action.agents),
        tools: share(state.tools, action.tools),
        skills: share(state.skills, action.skills ?? []),
        mcpServers: share(state.mcpServers, action.mcp_servers ?? []),
        sessions: share(state.sessions, action.sessions),
        running: share(state.running, action.running_sessions),
        // 会话已不存在的孤儿待确认项永远等不到对账
        pending: state.pending.filter((p) => !p.orphaned || exists.has(p.sessionId!)),
      };
      for (const id of Object.keys(state.loaded)) {
        next = withSession(next, id, { draft: null, seq: 0, retry: null });
      }
      return next;
    }
    case "session_loaded": {
      const base = reduceReceipt(state, action);
      const totalCost = action.total_cost ?? action.meta.total_cost;
      return withSession(
        { ...base, sessions: share(base.sessions, action.sessions) },
        action.session_id,
        {
          meta: share(state.loaded[action.session_id]?.meta, action.meta),
          stored: action.messages,
          totalCost,
          draft: action.draft,
          seq: action.draft_seq,
          retry: action.retry,
          queue: action.queue,
          contextLength: action.context_length,
          handoffLimit: action.handoff_limit ?? 0,
          pricingCliff: action.pricing_cliff ?? null,
        }
      );
    }
    case "messages":
      // 新快照已包含此前的思考与正文，只剩未转正的工具调用；seq 保留，用于丢弃迟到增量
      return patchSession(
        { ...confirm(state, clientIds(action.data)), sessions: share(state.sessions, action.sessions) },
        action.session_id,
        {
          stored: action.data,
          draft: action.draft ?? null,
          ...(action.total_cost !== undefined && { totalCost: action.total_cost }),
        }
      );
    case "session_rewound": {
      const id = action.session_id;
      const totalCost = action.total_cost ?? action.meta.total_cost;
      const next = patchSession(withSessions(state, action.sessions), id, {
        meta: share(state.loaded[id]?.meta, action.meta),
        stored: action.messages,
        draft: null,
        ...(totalCost !== undefined && { totalCost }),
      });
      // 旁观标签页收到空串：不碰它的草稿
      return action.content ? addToDraft(next, id, { text: action.content }) : next;
    }
    case "stream_delta": {
      const session = state.loaded[action.session_id];
      if (!session || action.seq <= session.seq) return state;
      const draft = appendDelta(session.draft, action);
      return withSession(state, action.session_id, { draft, seq: action.seq });
    }
    case "retry_state": {
      const session = state.loaded[action.session_id];
      if (!session) return state;
      if (!action.retry) return withSession(state, action.session_id, { retry: null });
      // 丢弃半截流；推进序号，让迟到的旧增量也被忽略
      return withSession(state, action.session_id, {
        retry: action.retry,
        draft: null,
        seq: Math.max(session.seq, action.seq),
      });
    }
    case "running_state": {
      const running = share(state.running, action.running_sessions);
      let next: State = { ...state, running };
      for (const id of Object.keys(state.loaded)) {
        if (state.running.includes(id) !== running.includes(id)) next = withSession(next, id, {});
      }
      return next;
    }
    case "queue_state":
      return patchSession(
        confirm(state, action.queue.map((q) => q.id)),
        action.session_id,
        { queue: action.queue }
      );
    case "new_config":
      return { ...state, newConfig: action.config };
    case "new_title":
      return { ...state, newTitle: action.title };
    case "save_config":
      return { ...state, saving: action.sessionId, workspaceError: null };
    case "copy":
      return { ...state, copying: action.sessionId };
    case "clear_workspace_error":
      return state.workspaceError ? { ...state, workspaceError: null } : state;
    case "config_updated": {
      const totalCost = action.total_cost ?? action.meta.total_cost;
      return patchSession(
        withSessions({ ...state, saving: undefined, workspaceError: null }, action.sessions),
        action.session_id,
        {
          meta: share(state.loaded[action.session_id]?.meta, action.meta),
          contextLength: action.context_length,
          handoffLimit: action.handoff_limit ?? 0,
          pricingCliff: action.pricing_cliff ?? null,
          ...(totalCost !== undefined && { totalCost }),
        }
      );
    }
    case "context_length":
      // 拉取期间模型可能已被改掉
      if (state.loaded[action.session_id]?.meta.model !== action.model) return state;
      return withSession(state, action.session_id, {
        contextLength: action.context_length,
        ...(action.handoff_limit !== undefined && { handoffLimit: action.handoff_limit }),
        ...(action.pricing_cliff !== undefined && { pricingCliff: action.pricing_cliff }),
      });
    case "session_copied":
      return { ...state, copying: undefined, sessions: share(state.sessions, action.sessions) };
    case "session_renamed":
      return withSessions(state, action.sessions);
    case "session_deleted": {
      const { [action.session_id]: _removed, ...loaded } = state.loaded;
      const { [action.session_id]: _draft, ...drafts } = state.drafts;
      return {
        ...state,
        loaded,
        drafts,
        pending: state.pending.filter((p) => p.sessionId !== action.session_id),
        sessions: share(state.sessions, action.sessions),
        activeId: state.activeId === action.session_id ? null : state.activeId,
      };
    }
    case "agents_updated":
      return {
        ...state,
        agents: share(state.agents, action.agents),
        ...(action.skills !== undefined && {
          skills: share(state.skills, action.skills),
        }),
        ...(action.mcp_servers !== undefined && {
          mcpServers: share(state.mcpServers, action.mcp_servers),
        }),
      };
    case "error":
      if (action.request_type === "submit_chat") return rejectSubmit(state, action.message);
      if (action.request_type === "update_config") return { ...state, saving: undefined };
      if (action.request_type === "copy_session") return { ...state, copying: undefined };
      if (action.request_type === "load_session" && action.session_id) {
        return restoreOrphans(state, action.session_id);
      }
      return state;
    case "workspace_error": {
      const sessionId = state.saving ?? null;
      const workspaceError = { sessionId, message: action.message };
      if (sessionId !== null) return { ...state, saving: undefined, workspaceError };
      // 新建被拒：#draft 内容原样保留
      return { ...state, workspaceError, pending: state.pending.filter((p) => p.sessionId !== null) };
    }
    case "queue_withdrawn": {
      const { ok, item, session_id, item_id } = action;
      if (!ok || !item) return state;
      const queue = state.loaded[session_id]?.queue.filter((q) => q.id !== item_id);
      const next = addToDraft(confirm(state, [item_id]), session_id, { text: item.content });
      return queue ? patchSession(next, session_id, { queue }) : next;
    }
    // 忽略未知事件（如服务端升级后仍开着的旧页面），避免状态变成 undefined
    default:
      return state;
  }
}

export function createStore() {
  let state = initialState;
  const listeners = new Set<(state: State) => void>();

  return {
    getState: () => state,
    dispatch(action: Action): void {
      const next = reduce(state, action);
      if (next === state) return;
      state = next;
      for (const listener of listeners) listener(state);
    },
    subscribe(listener: (state: State) => void): void {
      listeners.add(listener);
    },
  };
}
