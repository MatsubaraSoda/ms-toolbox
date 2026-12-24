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
  /** 仅用于静态样本册：强制指定初始展开/收起状态 */
  defaultOpen?: boolean;
}

export interface ThoughtBlock {
  type: "thought";
  content: string;
  /** 未定义表示正在思考中；有数值表示已思考完成 */
  seconds?: number;
  /** 仅用于静态样本册：强制指定初始展开/收起状态 */
  defaultOpen?: boolean;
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

export interface MessageGroup {
  title: string;
  messages: Message[];
}
