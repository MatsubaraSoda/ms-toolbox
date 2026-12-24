/** 纯 reducer + 订阅：唯一的前端状态源。不碰 DOM 与 WebSocket */
import { toViewMessages } from "./adapter";
import type { Message } from "./messages/types";
import type {
  AgentPreset,
  Draft,
  QueueItem,
  ServerMessage,
  SessionMeta,
  SessionSummary,
  StoredMessage,
} from "./protocol";

export interface SessionState {
  meta: SessionMeta;
  stored: StoredMessage[];
  draft: Draft | null;
  /** 已应用的最大流式序号 */
  seq: number;
  queue: QueueItem[];
  messages: Message[];
}

export interface State {
  connected: boolean;
  /** null 表示新建对话 */
  activeId: string | null;
  agents: AgentPreset[];
  tools: string[];
  sessions: SessionSummary[];
  running: string[];
  loaded: Record<string, SessionState>;
  error: string | null;
}

export type Action =
  | ServerMessage
  | { type: "select"; id: string | null }
  | { type: "connection"; connected: boolean };

export const initialState: State = {
  connected: false,
  activeId: null,
  agents: [],
  tools: [],
  sessions: [],
  running: [],
  loaded: {},
  error: null,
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

export function reduce(state: State, action: Action): State {
  switch (action.type) {
    case "select":
      return { ...state, activeId: action.id, error: null };
    case "connection":
      return { ...state, connected: action.connected };
    case "init_state": {
      // 服务端可能已重启：序号归零、草稿作废；保留消息引用以免重载时丢失展开态
      const loaded = Object.fromEntries(
        Object.entries(state.loaded).map(([id, s]) => [id, { ...s, draft: null, seq: 0 }])
      );
      return {
        ...state,
        loaded,
        agents: share(state.agents, action.agents),
        tools: share(state.tools, action.tools),
        sessions: share(state.sessions, action.sessions),
        running: share(state.running, action.running_sessions),
      };
    }
    case "session_loaded":
      return withSession(
        { ...state, sessions: share(state.sessions, action.sessions) },
        action.session_id,
        {
          meta: share(state.loaded[action.session_id]?.meta, action.meta),
          stored: action.messages,
          draft: action.draft,
          seq: action.draft_seq,
          queue: action.queue,
        }
      );
    case "messages":
      // 新快照已包含此前的草稿；seq 保留，用于丢弃迟到增量
      return patchSession(
        { ...state, sessions: share(state.sessions, action.sessions) },
        action.session_id,
        { stored: action.data, draft: null }
      );
    case "session_rewound":
      return patchSession(
        { ...state, sessions: share(state.sessions, action.sessions) },
        action.session_id,
        { stored: action.messages, draft: null }
      );
    case "stream_delta": {
      const session = state.loaded[action.session_id];
      if (!session || action.seq <= session.seq) return state;
      const draft = { ...(session.draft ?? { thought: "", text: "" }) };
      draft[action.block_type] += action.delta;
      return withSession(state, action.session_id, { draft, seq: action.seq });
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
      return patchSession(state, action.session_id, { queue: action.queue });
    case "config_updated":
      return patchSession(state, action.session_id, {
        meta: share(state.loaded[action.session_id]?.meta, action.meta),
      });
    case "session_copied":
    case "session_renamed":
      return { ...state, sessions: share(state.sessions, action.sessions) };
    case "session_deleted": {
      const { [action.session_id]: _removed, ...loaded } = state.loaded;
      return {
        ...state,
        loaded,
        sessions: share(state.sessions, action.sessions),
        activeId: state.activeId === action.session_id ? null : state.activeId,
      };
    }
    case "agents_updated":
      return { ...state, agents: share(state.agents, action.agents) };
    case "error":
    case "workspace_error":
      return { ...state, error: action.message };
    case "queue_withdrawn":
    case "dir_picked":
      // 一次性回执，由 main.ts 直接处理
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
