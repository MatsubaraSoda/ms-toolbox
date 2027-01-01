/** 对话配置的纯逻辑：agents.yaml 局部覆盖积木与工具列表保序去重 */
import type { AgentPreset, EffortLevel, SessionConfig } from "./protocol";

/** init_state 到达前（或后端未下发）的工具清单 */
export const DEFAULT_TOOLS = [
  "read",
  "write",
  "edit",
  "shell",
  "subagent",
];

export const DEFAULT_EFFORT: EffortLevel = "medium";

export const EMPTY_CONFIG: SessionConfig = {
  effort: DEFAULT_EFFORT,
  workspace_dir: "",
  model: "",
  provider: "",
  tools: [],
  skills: [],
  mcp: [],
  system_prompt: "",
};

const PRESET_KEYS = ["effort", "workspace_dir", "model", "provider", "system_prompt", "tools", "skills", "mcp"] as const;

export interface EffortRule {
  /** 历史旧存档（baseline_effort === ""）：effort 永久锁定 */
  locked?: boolean;
}

/** 保序去重（Clean Cut：不再做旧终端名映射或静默丢弃，交由后端严格校验） */
export function normalizeTools(tools: string[]): string[] {
  const seen = new Set<string>();
  const result: string[] = [];
  for (const tool of tools) {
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
  return {
    ...result,
    tools: normalizeTools(result.tools ?? []),
    skills: normalizeTools(result.skills ?? []),
    mcp: normalizeTools(result.mcp ?? []),
  };
}

/** 新建对话的初始配置：套用第一项预设 */
export function initialConfig(agents: AgentPreset[]): SessionConfig {
  return agents[0] ? applyPreset(EMPTY_CONFIG, agents[0]) : EMPTY_CONFIG;
}
