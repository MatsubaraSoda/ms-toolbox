/** 对话配置的纯逻辑：agents.yaml 局部覆盖积木与终端工具互斥 */
import type { AgentPreset, SessionConfig } from "./protocol";

/** init_state 到达前（或后端未下发）的工具清单 */
export const DEFAULT_TOOLS = [
  "read",
  "write",
  "edit",
  "pwsh",
  "bash",
  "web_search",
  "web_fetch",
  "subagent",
  "skill",
];

export const EMPTY_CONFIG: SessionConfig = {
  effort: "",
  workspace_dir: "",
  model: "",
  provider: "",
  tools: [],
  system_prompt: "",
};

const PRESET_KEYS = ["effort", "workspace_dir", "model", "provider", "system_prompt", "tools"] as const;

export interface EffortRule {
  /** 创建时未开启 effort：永久锁定 */
  locked?: boolean;
  /** 创建时指定了档位：禁止改回 default */
  forbidDefault?: boolean;
}

/** pwsh 与 bash 二选一；同时出现时保留 prefer */
export function exclusiveShell(tools: string[], prefer = "pwsh"): string[] {
  if (!tools.includes("pwsh") || !tools.includes("bash")) return tools;
  const drop = prefer === "bash" ? "pwsh" : "bash";
  return tools.filter((tool) => tool !== drop);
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
    if (key === "effort" && (rule.locked || (rule.forbidDefault && !preset.effort))) continue;
    next[key] = preset[key];
  }
  const result = next as unknown as SessionConfig;
  return { ...result, tools: exclusiveShell(result.tools) };
}

/** 新建对话的初始配置：套用第一项预设 */
export function initialConfig(agents: AgentPreset[]): SessionConfig {
  return agents[0] ? applyPreset(EMPTY_CONFIG, agents[0]) : EMPTY_CONFIG;
}