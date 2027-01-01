/** 后端 WebSocket 协议与存档结构（事实来源：harness/backend/src/ms_harness/{webui,kernel,session}.py） */

/** OpenRouter 7 档思考强度（新建与正常会话使用） */
export type EffortLevel = "max" | "xhigh" | "high" | "medium" | "low" | "minimal" | "none";
/** 含历史旧存档兼容空串 ""（baseline_effort === "" 时只读回显） */
export type Effort = "" | EffortLevel;

export interface SessionConfig {
  effort: Effort;
  workspace_dir: string;
  model: string;
  provider: string;
  tools: string[];
  skills: string[];
  mcp: string[];
  system_prompt: string;
}

export interface SessionMeta extends SessionConfig {
  id: string;
  title: string;
  baseline_effort?: Effort;
  /** 单会话持久化的真实累计花费（美元，只增不减；旧存档缺省） */
  total_cost?: number;
}

export type AgentPreset = Partial<SessionConfig> & { name: string };

export interface McpServerInfo {
  name: string;
  tool_count: number;
}

export interface SessionSummary {
  id: string;
  title: string;
}

// ---- ui_messages.json ----

export interface StoredAsset {
  saved_name: string;
  orig_name: string;
}

export type StoredBlock =
  | { type: "thought"; content: string; seconds?: number }
  | { type: "text"; content: string }
  | {
      type: "tool";
      call_id?: string;
      name: string;
      args: Record<string, unknown>;
      result?: string;
      status?: "running" | "completed" | "failed" | "cancelled";
    }
  | { type: "interrupt"; reason: "stopped" | "max_steps" | "error"; detail?: string }
  | {
      type: "interrupt";
      reason: "handoff";
      next_session_id: string;
      next_title?: string;
    };

/** 一个回合（可能含多次 LLM 请求）的用量；口径见后端 usage.py */
export interface TurnUsage {
  model?: string;
  provider?: string;
  steps?: number;
  /** 末步输入 */
  prompt_tokens: number;
  /** 各步累加 */
  completion_tokens: number;
  /** 各步累加 */
  total_tokens: number;
  /** 末步输入 + 输出：当前上下文占用 */
  context_tokens: number;
  /** 各步累加，美元 */
  cost?: number;
  /** 末步缓存命中 */
  cached_tokens?: number;
  /** 各步累加 */
  reasoning_tokens?: number;
}

export type StoredMessage =
  | {
      role: "user";
      content: string;
      assets?: StoredAsset[];
      rewind_to?: number;
      client_id?: string;
      kind?: "subagent_notification";
      child_session_id?: string;
      /** 通知时刻的子会话标题；旧存档没有 */
      child_title?: string;
      status?: string;
    }
  | { role: "assistant"; blocks: StoredBlock[]; usage?: TurnUsage };

export interface DraftToolCall {
  index: number;
  call_id: string;
  name: string;
  /** 已到达的参数 JSON 原文，通常尚未闭合 */
  args_text: string;
}

export interface Draft {
  thought: string;
  text: string;
  /** 正在生成或等待执行的工具调用，按 index 排序 */
  tool_calls?: DraftToolCall[];
}

/** 后端正在自动重试 LLM 请求 */
export interface RetryState {
  attempt: number;
  max_attempts: number;
}

export interface QueueItem {
  id: string;
  kind: "user" | "notification";
  content: string;
  assets?: StoredAsset[];
  child_session_id?: string;
  child_title?: string;
  status?: string;
  created_at?: number | string;
}

export interface UploadFile {
  name: string;
  /** `data:<mime>;base64,...`，后端字段名为 data_url */
  data_url: string;
}

// ---- C → S ----

export type ClientMessage =
  | { type: "init_session" | "open_app_dir" | "reload_agents" }
  | {
      type: "load_session" | "copy_session" | "delete_session" | "stop_chat" | "continue_chat";
      session_id: string;
    }
  | { type: "rename_session"; session_id: string; title: string }
  /** title 为空串表示恢复默认标题 */
  | { type: "update_config"; session_id: string; config: SessionConfig; title?: string }
  | {
      type: "submit_chat";
      /** null 表示新建会话，此时必须带 config */
      session_id: string | null;
      content: string;
      client_id: string;
      config?: SessionConfig;
      /** 仅新建会话：留空沿用默认标题 */
      title?: string;
      files?: UploadFile[];
    }
  | { type: "withdraw_queued"; session_id: string; item_id: string }
  | { type: "rewind_session"; session_id: string; ui_index: number /* user 条目在 ui_messages 中的下标 */ };

// ---- S → C ----

export type ServerMessage =
  | {
      type: "init_state";
      agents: AgentPreset[];
      tools: string[];
      skills?: string[];
      mcp_servers?: McpServerInfo[];
      sessions: SessionSummary[];
      running_sessions: string[];
    }
  | {
      type: "session_loaded";
      session_id: string;
      meta: SessionMeta;
      messages: StoredMessage[];
      /** 单会话持久化累计花费（美元，只增不减） */
      total_cost?: number;
      sessions: SessionSummary[];
      draft: Draft | null;
      draft_seq: number;
      retry: RetryState | null;
      queue: QueueItem[];
      /** 会话模型的上下文窗口；未知时为 null */
      context_length: number | null;
      /** 生效自动交接水位（0 表示已关闭） */
      handoff_limit?: number;
      /** OpenRouter 长上下文涨价悬崖（无则为 null） */
      pricing_cliff?: number | null;
    }
  | {
      type: "messages";
      session_id: string;
      data: StoredMessage[];
      /** 单会话持久化累计花费（美元，只增不减） */
      total_cost?: number;
      sessions: SessionSummary[];
      /** 尚未转正的工具调用仍在草稿里 */
      draft?: Draft | null;
    }
  | {
      type: "stream_delta";
      session_id: string;
      block_type: "thought" | "text";
      delta: string;
      seq: number;
    }
  | {
      type: "stream_delta";
      session_id: string;
      block_type: "tool_call";
      index: number;
      call_id?: string;
      name?: string;
      /** 参数 JSON 的增量片段 */
      delta: string;
      seq: number;
    }
  /** retry 非空时此前的流式草稿作废；seq 为已作废增量的最大序号 */
  | { type: "retry_state"; session_id: string; retry: RetryState | null; seq: number }
  | { type: "running_state"; running_sessions: string[] }
  | { type: "queue_state"; session_id: string; queue: QueueItem[] }
  | { type: "queue_withdrawn"; session_id: string; item_id: string; ok: boolean; item?: QueueItem }
  | { type: "session_copied" | "session_renamed"; sessions: SessionSummary[] }
  | { type: "session_deleted"; session_id: string; sessions: SessionSummary[] }
  | {
      type: "config_updated";
      session_id: string;
      meta: SessionMeta;
      total_cost?: number;
      sessions: SessionSummary[];
      context_length: number | null;
      handoff_limit?: number;
      pricing_cliff?: number | null;
    }
  /** 快照发出时模型目录尚未拉取，拿到后补发 */
  | {
      type: "context_length";
      session_id: string;
      model: string;
      context_length: number;
      handoff_limit?: number;
      pricing_cliff?: number | null;
    }
  | {
      type: "session_rewound";
      session_id: string;
      messages: StoredMessage[];
      /** 单会话持久化累计花费（回溯不回退） */
      total_cost?: number;
      /** 被回溯消息的原文与附件；旁观标签页收到空串与空数组 */
      content: string;
      assets: StoredAsset[];
      /** effort 已随历史回滚 */
      meta: SessionMeta;
      sessions: SessionSummary[];
    }
  | { type: "agents_updated"; agents: AgentPreset[]; skills?: string[]; mcp_servers?: McpServerInfo[] }
  | { type: "workspace_error"; message: string }
  /** session_id 目前仅 load_session 的失败回执携带 */
  | { type: "error"; request_type: string; message: string; session_id?: string };
