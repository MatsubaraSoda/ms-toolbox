/** 用量数据的格式化与派生（纯函数，不碰 DOM） */
import type { StoredMessage, TurnUsage } from "./protocol";

export function formatTokens(count: number): string {
  if (count >= 1_000_000) return `${(count / 1_000_000).toFixed(2)}M`;
  if (count >= 1000) return `${(count / 1000).toFixed(1)}k`;
  return String(count);
}

export function formatCost(cost: number): string {
  if (cost > 0 && cost < 0.0001) return "<$0.0001";
  return `$${cost.toFixed(cost < 1 ? 4 : 2)}`;
}

/** 消息底栏主文本：`{model} ({provider})`，无值项省略（token 与花费统一收口至右下角圆环浮层） */
export function usageSummary({ model, provider }: TurnUsage): string {
  if (model) return provider ? `${model} (${provider})` : model;
  return provider ?? "";
}

export function usageDetail(usage: TurnUsage): string {
  const count = (value = 0) => value.toLocaleString("en-US");
  return [
    `输入 ${count(usage.prompt_tokens)}`,
    `输出 ${count(usage.completion_tokens)}`,
    `缓存 ${count(usage.cached_tokens)}`,
    `思考 ${count(usage.reasoning_tokens)}`,
    `${usage.steps ?? 1} 步`,
  ].join(" / ");
}

export interface ContextUsage {
  used: number;
  /** 圆环与进度条对齐的基准上限：开启自动交接时取 handoffLimit，否则取 contextLength */
  limit: number;
  /** 模型总上下文窗口（未知时为 null） */
  contextLength: number | null;
  /** 生效自动交接水位（0 表示已关闭） */
  handoffLimit: number;
  /** OpenRouter 长上下文涨价悬崖（无则为 null） */
  pricingCliff: number | null;
  /** 0–100（相对 limit 的占比） */
  percent: number;
  /** 以下三项取最新一步 */
  input: number;
  cached: number;
  output: number;
  /** 本会话累计花费（优先取后端 meta.json 持久化 total_cost，缺省回退现存消息求和） */
  sessionCost: number;
}

/**
 * 上下文圆环数据：取最新一条带用量的回复（回溯后自然回退到剩余的最新回合）；
 * 累计花费优先使用后端持久化的 persistedTotalCost（含 copy 重置的 0），回溯后绝不回退。
 * 窗口与交接水位均未知时返回 null；有回复内容却完全没有用量记录（旧存档）时同样返回 null，避免误报 0%。
 */
export function contextUsage(
  messages: StoredMessage[],
  contextLength: number | null,
  handoffLimit = 0,
  pricingCliff: number | null = null,
  persistedTotalCost?: number
): ContextUsage | null {
  const effectiveHandoff = handoffLimit > 0 ? handoffLimit : 0;
  const effectiveContext = contextLength && contextLength > 0 ? contextLength : null;
  const limit = effectiveHandoff > 0 ? effectiveHandoff : effectiveContext;
  if (!limit) return null;
  let last: TurnUsage | undefined;
  let summedCost = 0;
  let unrecorded = false;
  for (const message of messages) {
    if (message.role !== "assistant") continue;
    if (message.usage) {
      summedCost += message.usage.cost ?? 0;
      if (message.usage.context_tokens != null) last = message.usage;
    } else if (message.blocks.some((block) => block.type !== "interrupt")) {
      unrecorded = true;
    }
  }
  if (!last && unrecorded) return null;

  const used = last?.context_tokens ?? 0;
  const input = last?.prompt_tokens ?? 0;
  const sessionCost =
    typeof persistedTotalCost === "number" && Number.isFinite(persistedTotalCost)
      ? persistedTotalCost
      : summedCost;
  return {
    used,
    limit,
    contextLength: effectiveContext,
    handoffLimit: effectiveHandoff,
    pricingCliff: pricingCliff && pricingCliff > 0 ? pricingCliff : null,
    percent: Math.min((used / limit) * 100, 100),
    input,
    cached: last?.cached_tokens ?? 0,
    // completion_tokens 是回合累计值，末步输出须由上下文占用反推
    output: used - input,
    sessionCost,
  };
}
