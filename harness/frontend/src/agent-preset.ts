/** 对话配置的纯逻辑：agents.yaml 局部覆盖积木与旧终端名归一化 */
import type { AgentPreset, EffortLevel, SessionConfig } from "./protocol";

/** init_state 到达前（或后端未下发）的工具清单 */
export const DEFAULT_TOOLS = [
  "read",
  "write",
  "edit",
  "shell",
  "subagent",
  "skill",
];

export const DEFAULT_EFFORT: EffortLevel = "medium";

export const EMPTY_CONFIG: SessionConfig = {
  effort: DEFAULT_EFFORT,
  workspace_dir: "",
  model: "",
  provider: "",
  tools: [],
  system_prompt: "",
};

const PRESET_KEYS = ["effort", "workspace_dir", "model", "provider", "system_prompt", "tools"] as const;

export interface EffortRule {
  /** 历史旧存档（baseline_effort === ""）：effort 永久锁定 */
  locked?: boolean;
}

/** 旧终端名归一化：pwsh → shell，bash 静默丢弃，保序去重 */
export function normalizeTools(tools: string[]): string[] {
  const seen = new Set<string>();
  const result: string[] = [];
  for (const raw of tools) {
    if (raw === "bash") continue;
    const tool = raw === "pwsh" ? "shell" : raw;
    if (seen.has(tool)) continue;
    seen.add(tool);
    result.push(tool);
  }
  return result;
}

/** 只覆盖预设中实际声明的字段，其余保留当前值 */
export function applyPreset(
  current: SessionConfig,
  preset: AgentPreset,
  rule: EffortRule = {}
): SessionConfig {
  const next: Record<string, unknown> = { ...current };
  for (const key of PRESET_KEYS) {
    if (!Object.hasOwn(preset, key)) continue;
    if (key === "effort" && (rule.locked || !preset.effort)) continue;
    next[key] = preset[key];
  }
  const result = next as unknown as SessionConfig;
  return { ...result, tools: normalizeTools(result.tools) };
}

/** 新建对话的初始配置：套用第一项预设 */
export function initialConfig(agents: AgentPreset[]): SessionConfig {
  return agents[0] ? applyPreset(EMPTY_CONFIG, agents[0]) : EMPTY_CONFIG;
}
