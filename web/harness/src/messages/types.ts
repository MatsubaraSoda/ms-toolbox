export type BuiltinToolName =
  | "read"
  | "write"
  | "edit"
  | "pwsh"
  | "bash"
  | "web_search"
  | "web_fetch"
  | "subagent";

export type ToolStatus = "running" | "completed" | "failed" | "cancelled";

export interface ToolBlock {
  type: "tool";
  /** 8 个内置工具走专属图标与文案，未来 MCP 工具名自动走通用兜底卡片 */
  name: BuiltinToolName | (string & {});
  args: Record<string, unknown>;
  status: ToolStatus;
  result?: string;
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

export interface InterruptBlock {
  type: "interrupt";
  reason: "stopped" | "max_steps" | "error";
  detail?: string;
}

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
}

export type Message = UserMessage | AssistantMessage;
