/** 纯函数：存档消息 + 流式草稿 → 视图 Message[]（与 ui_messages 下标一一对应） */
import type { Block, Message, NotificationStatus } from "./messages/types";
import type { Draft, StoredBlock, StoredMessage } from "./protocol";

const STOPPED_RESULT = "用户手动停止了工具执行";

function toBlock(block: StoredBlock, running: boolean): Block {
  switch (block.type) {
    case "thought":
      return { ...block, streaming: false };
    case "tool": {
      let status = block.status ?? (block.result === STOPPED_RESULT ? "cancelled" : "completed");
      if (status === "running" && !running) status = "cancelled";
      return {
        type: "tool",
        name: block.name,
        args: block.args,
        result: block.result,
        status,
        ...(block.call_id && { callId: block.call_id }),
      };
    }
    case "interrupt":
      if (block.reason === "handoff") {
        return {
          type: "interrupt",
          reason: "handoff",
          nextSessionId: block.next_session_id ?? "",
          ...(block.next_title && { nextTitle: block.next_title }),
        };
      }
      return block;
    default:
      return block;
  }
}

function draftBlocks({ thought, text, tool_calls = [] }: Draft): Block[] {
  const blocks: Block[] = [];
  // 工具名到达前没有可展示的内容
  const calls = tool_calls.filter((call) => call.name);
  // 正文开始输出即代表思考结束，工具调用开始即代表正文结束
  if (thought) blocks.push({ type: "thought", content: thought, streaming: !text && !calls.length });
  if (text) blocks.push({ type: "text", content: text, streaming: !calls.length });
  for (const { call_id, name, args_text } of calls) {
    blocks.push({
      type: "tool",
      name,
      args: {},
      status: "streaming",
      argsText: args_text,
      ...(call_id && { callId: call_id }),
    });
  }
  return blocks;
}

/** 剥离 <subagent_notification> 外壳与系统提示行 */
export function stripNotification(content: string): string {
  return content
    .replace(/^\s*<subagent_notification\b[^>]*>\s*/, "")
    .replace(/\s*<\/subagent_notification>\s*$/, "")
    .replace(/^\[系统自动投递[^\]\n]*\]\s*/, "");
}

export function toViewMessages(
  sessionId: string,
  stored: StoredMessage[],
  draft: Draft | null,
  running: boolean
): Message[] {
  return stored.map((message, index): Message => {
    if (message.role === "user" && message.kind === "subagent_notification") {
      return {
        role: "notification",
        childSessionId: message.child_session_id ?? "",
        ...(message.child_title && { childTitle: message.child_title }),
        status: (message.status ?? "completed") as NotificationStatus,
        content: stripNotification(message.content),
      };
    }
    if (message.role === "user") {
      const assets = message.assets?.map((asset) => ({
        name: asset.orig_name,
        url: `/sessions/${encodeURIComponent(sessionId)}/assets/${encodeURIComponent(asset.saved_name)}`,
      }));
      return { role: "user", content: message.content, ...(assets && { assets }) };
    }

    const isLast = index === stored.length - 1;
    const blocks = message.blocks.map((block) => toBlock(block, running && isLast));
    if (isLast && draft) blocks.push(...draftBlocks(draft));
    const complete = !(running && isLast) && blocks.at(-1)?.type !== "interrupt";
    return {
      role: "assistant",
      blocks,
      complete,
      ...(running && isLast && { streaming: true }),
      ...(message.usage && { usage: message.usage }),
    };
  });
}
