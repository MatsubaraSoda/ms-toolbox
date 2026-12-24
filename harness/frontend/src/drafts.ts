/** 纯函数：会话级草稿与待确认发送的状态流转（由 store 调用） */
import type { UploadFile } from "./protocol";

export interface ComposerDraft {
  text: string;
  files: UploadFile[];
}

/** 已发出、尚未在队列或消息快照中见到 client_id 的提交 */
export interface PendingSubmit {
  clientId: string;
  /** null 表示等待新建会话回执 */
  sessionId: string | null;
  content: string;
  files: UploadFile[];
  /** 发送后断过线：下次 session_loaded 仍未见到则退回草稿 */
  orphaned?: boolean;
}

export const NEW_DRAFT_KEY = "#draft";
export const EMPTY_DRAFT: ComposerDraft = { text: "", files: [] };

export const draftKey = (sessionId: string | null): string => sessionId ?? NEW_DRAFT_KEY;

/** 换行追加，绝不覆盖任何一方 */
export function mergeDraft(current: ComposerDraft, incoming: Partial<ComposerDraft>): ComposerDraft {
  return {
    text: [current.text, incoming.text].filter(Boolean).join("\n"),
    files: [...current.files, ...(incoming.files ?? [])],
  };
}

/** 新建会话回执：从 #draft 中扣除已发出的部分，保留发送后新敲的内容 */
export function subtractSent(draft: ComposerDraft, sent: PendingSubmit): ComposerDraft {
  const text = draft.text.trim();
  return {
    text: text.startsWith(sent.content) ? text.slice(sent.content.length).trimStart() : draft.text,
    files: draft.files.filter((file) => !sent.files.includes(file)),
  };
}