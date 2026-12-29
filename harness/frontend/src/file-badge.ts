/**
 * 提取附件扩展名大写徽章文本（用于输入框草稿卡片与已发送用户消息附件卡片）。
 *
 * 规则：
 * - 取文件名末段扩展名转大写（如 photo.png → PNG、report.pdf → PDF、app.ts → TS）；
 * - 点开头无后缀隐藏文件取主体（如 .env → ENV）；
 * - 无后缀（如 Dockerfile）、尾随点号或空文件名兜底为 FILE；
 * - 超过 5 个字符截断至 5 个字符。
 */
export function formatFileBadge(filename: string): string {
  const base = filename.trim().split(/[\\/]/).pop()?.trim() ?? "";
  if (!base) return "FILE";

  const dot = base.lastIndexOf(".");
  let ext = "";
  if (dot > 0 && dot < base.length - 1) {
    ext = base.slice(dot + 1);
  } else if (dot === 0 && base.length > 1) {
    ext = base.slice(1);
  }

  const cleaned = ext.replace(/[^a-zA-Z0-9]/g, "").toUpperCase();
  if (!cleaned) return "FILE";
  return cleaned.slice(0, 5);
}
