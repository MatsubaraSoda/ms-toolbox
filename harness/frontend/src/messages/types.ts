import type { TurnUsage } from "../protocol";

export type BuiltinToolName =
  | "read"
  | "write"
  | "edit"
  | "shell"
  | "subagent"
  /** 按会话 skills 动态挂载，消息流仍保留专属工具卡片渲染 */
  | "skill"
  /** 旧存档工具块兼容名 */
  | "pwsh"
  | "bash";

/** streaming：模型仍在生成参数，尚未开始执行 */
export type ToolStatus = "streaming" | "running" | "completed" | "failed" | "cancelled";

export interface ToolBlock {
  type: "tool";
  /** 内置工具走专属图标与文案，未来 MCP 工具名自动走通用兜底卡片 */
  name: BuiltinToolName | (string & {});
  args: Record<string, unknown>;
  status: ToolStatus;
  result?: string;
  /** 贯穿 streaming → running → 终态，用于原地复用 DOM */
  callId?: string;
  /** 仅 streaming：未闭合的参数 JSON 原文（此时 args 为空对象） */
  argsText?: string;
}

export interface ThoughtBlock {
  type: "thought";
  content: string;
  /** 仅实时生成中为 true */
  streaming?: boolean;
  /** 思考耗时；非流式与旧存档没有 */
  seconds?: number;
}

export interface TextBlock {
  type: "text";
  content: string;
  streaming?: boolean;
}

export type InterruptBlock =
  | {
      type: "interrupt";
      reason: "stopped" | "max_steps" | "error";
      detail?: string;
    }
  | {
      type: "interrupt";
      reason: "handoff";
      nextSessionId: string;
      nextTitle?: string;
    };

export type Block = ThoughtBlock | TextBlock | ToolBlock | InterruptBlock;

export interface UserAsset {
  name: string;
  url: string;
}

export interface UserMessage {
  role: "user";
  content: string;
  assets?: UserAsset[];
}

export interface AssistantMessage {
  role: "assistant";
  blocks: Block[];
  complete: boolean;
  /** 本条仍在生成中（运行中的末条），此时不挂底栏 */
  streaming?: boolean;
  usage?: TurnUsage;
}

export type NotificationStatus = "completed" | "handoff" | "max_steps" | "stopped" | "error";

/** 后台子会话完工通知（存档中是带 kind 的 user 条目） */
export interface NotificationMessage {
  role: "notification";
  childSessionId: string;
  childTitle?: string;
  status: NotificationStatus;
  /** 剥离外壳后的结论正文 */
  content: string;
}

export type Message = UserMessage | AssistantMessage | NotificationMessage;
