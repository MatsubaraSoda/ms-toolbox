import { el } from "./dom";
import { iconButton } from "./ui";
import { ArrowDownToLine, Check, Pencil, X } from "lucide";

export interface Tool {
  id: string;
}

export type Effort = "" | "max" | "xhigh" | "high" | "medium" | "low" | "minimal" | "none";

export interface SessionConfig {
  effort: Effort;
  workspace_dir: string;
  model: string;
  provider: string;
  tools: string[];
  system_prompt: string;
}

export interface SessionMeta extends SessionConfig {
  baseline_effort: Effort;
}

export interface AgentPreset {
  name: string;
  effort?: Effort;
  workspace_dir?: string;
  model?: string;
  provider?: string;
  tools?: string[];
  system_prompt?: string;
}

export interface SessionSettingsOptions {
  tools: Tool[];
  agents: AgentPreset[];
  onSaveConfig: (config: SessionConfig) => void;
}

const EFFORT_OPTIONS: { value: Effort; label: string }[] = [
  { value: "", label: "default" },
  { value: "max", label: "max" },
  { value: "xhigh", label: "xhigh" },
  { value: "high", label: "high" },
  { value: "medium", label: "medium" },
  { value: "low", label: "low" },
  { value: "minimal", label: "minimal" },
  { value: "none", label: "none" },
];

const CONTROL_CLASS =
  "h-9 w-full min-w-0 rounded-lg border border-foreground/15 bg-background px-2.5 text-sm text-foreground outline-none transition-colors hover:border-foreground/25 focus:border-foreground/40 disabled:cursor-not-allowed disabled:border-foreground/5 disabled:bg-foreground/5 disabled:text-foreground/75 disabled:hover:border-foreground/5";

const LABEL_TEXT_CLASS = "tracking-tight text-muted-foreground text-sm";

export function createSessionSettings({ tools, agents, onSaveConfig }: SessionSettingsOptions) {
  let hasSession = false;
  let isEditing = false;
  let savedMeta: SessionMeta | null = null;

  // 当前对话设置容器
  const root = el("section", "w-full max-w-180 h-fit flex flex-col gap-5 py-6 px-4");

  // 顶部标题栏：左文案 + 右编辑操作按钮
  const sessionSettingsTitle = el(
    "div",
    "flex min-h-8 items-center justify-between border-b border-foreground/10 pb-3"
  );
  const titleText = el("h2", "text-base font-semibold tracking-tight", "当前对话设置");

  const sessionSettingsActions = el("div", "flex items-center gap-1");
  const editButton = iconButton(Pencil, "编辑");
  const confirmButton = iconButton(Check, "确认");
  const cancelButton = iconButton(X, "取消");

  sessionSettingsActions.append(editButton, confirmButton, cancelButton);
  sessionSettingsTitle.append(titleText, sessionSettingsActions);

  // 智能体预设区（局部覆盖导入）
  const sessionSettingsPreset = el(
    "fieldset",
    "shrink-0 flex min-w-0 flex-col gap-1.5 border-b border-foreground/10 pb-5"
  );

  const agentSelect = el("select", `${CONTROL_CLASS} flex-1`);
  for (const agent of agents) {
    const option = el("option", "", agent.name);
    option.value = agent.name;
    agentSelect.append(option);
  }

  const applyAgentButton = iconButton(ArrowDownToLine, "导入预设");
  applyAgentButton.className =
    "flex size-9 shrink-0 items-center justify-center rounded-lg border border-foreground/15 bg-background text-muted-foreground cursor-pointer transition-colors hover:border-foreground/25 hover:bg-foreground/5 hover:text-foreground disabled:cursor-not-allowed disabled:border-foreground/5 disabled:bg-foreground/5 disabled:opacity-50 disabled:hover:border-foreground/5 disabled:hover:bg-foreground/5 disabled:hover:text-muted-foreground";

  const agentRow = el("div", "flex items-center gap-2", agentSelect, applyAgentButton);
  sessionSettingsPreset.append(el("span", LABEL_TEXT_CLASS, "agent"), agentRow);

  // 对话配置表单区
  const sessionSettingsConfig = el("fieldset", "shrink-0 flex min-w-0 flex-col gap-4");

  // 思考强度
  const effortSelect = el("select", CONTROL_CLASS);
  let defaultEffortOption!: HTMLOptionElement;

  for (const item of EFFORT_OPTIONS) {
    const option = el("option", "", item.label);
    option.value = item.value;
    if (item.value === "") {
      defaultEffortOption = option;
    }
    effortSelect.append(option);
  }

  const effortField = el(
    "label",
    "shrink-0 flex flex-col gap-1.5",
    el("span", LABEL_TEXT_CLASS, "effort"),
    effortSelect
  );

  // 项目文件夹
  const workspaceDirInput = el("input", CONTROL_CLASS);
  workspaceDirInput.type = "text";
  const workspaceDirField = el(
    "label",
    "shrink-0 flex flex-col gap-1.5",
    el("span", LABEL_TEXT_CLASS, "workspace_dir"),
    workspaceDirInput
  );

  // 模型
  const modelInput = el("input", CONTROL_CLASS);
  modelInput.type = "text";
  const modelField = el(
    "label",
    "shrink-0 flex flex-col gap-1.5",
    el("span", LABEL_TEXT_CLASS, "model"),
    modelInput
  );

  // 提供商
  const providerInput = el("input", CONTROL_CLASS);
  providerInput.type = "text";
  const providerField = el(
    "label",
    "shrink-0 flex flex-col gap-1.5",
    el("span", LABEL_TEXT_CLASS, "provider"),
    providerInput
  );

  // 内置工具
  const toolsFieldset = el(
    "fieldset",
    "shrink-0 flex min-w-0 flex-col gap-1.5",
    el("legend", `mb-1.5 ${LABEL_TEXT_CLASS}`, "tools")
  );
  const toolsGrid = el("div", "grid grid-cols-2 sm:grid-cols-4 gap-1.5");
  const toolCheckboxes: HTMLInputElement[] = [];

  for (const tool of tools) {
    const toolInput = el("input", "size-4 accent-foreground");
    toolInput.type = "checkbox";
    toolInput.name = "tools";
    toolInput.value = tool.id;
    toolCheckboxes.push(toolInput);

    const toolOption = el(
      "label",
      "flex min-h-9 items-center gap-2 rounded-lg border border-foreground/10 bg-background px-2.5 text-sm text-foreground cursor-pointer transition-colors hover:border-foreground/20 hover:bg-foreground/5 has-checked:border-foreground/20 has-checked:bg-foreground/10 has-disabled:cursor-not-allowed has-disabled:border-foreground/5 has-disabled:bg-foreground/5 has-disabled:text-foreground/60 has-disabled:hover:border-foreground/5 has-disabled:hover:bg-foreground/5 has-disabled:has-checked:border-foreground/15 has-disabled:has-checked:bg-foreground/10 has-disabled:has-checked:text-foreground/85",
      toolInput,
      tool.id
    );

    toolsGrid.append(toolOption);
  }
  toolsFieldset.append(toolsGrid);

  // 系统提示词
  const systemPromptTextarea = el(
    "textarea",
    "field-sizing-content min-h-60 w-full resize-none rounded-lg border border-foreground/15 bg-background px-3 py-2 text-sm leading-relaxed text-foreground outline-none transition-colors hover:border-foreground/25 focus:border-foreground/40 disabled:cursor-not-allowed disabled:border-foreground/5 disabled:bg-foreground/5 disabled:text-foreground/75 disabled:hover:border-foreground/5"
  );
  const systemPromptField = el(
    "label",
    "shrink-0 flex flex-col gap-1.5",
    el("span", LABEL_TEXT_CLASS, "system_prompt"),
    systemPromptTextarea
  );

  sessionSettingsConfig.append(
    effortField,
    workspaceDirField,
    modelField,
    providerField,
    toolsFieldset,
    systemPromptField
  );
  root.append(sessionSettingsTitle, sessionSettingsPreset, sessionSettingsConfig);

  function clearConfig() {
    effortSelect.value = "";
    workspaceDirInput.value = "";
    modelInput.value = "";
    providerInput.value = "";
    systemPromptTextarea.value = "";
    for (const box of toolCheckboxes) {
      box.checked = false;
    }
  }

  function fillConfig(config: SessionConfig) {
    effortSelect.value = config.effort;
    workspaceDirInput.value = config.workspace_dir;
    modelInput.value = config.model;
    providerInput.value = config.provider;
    systemPromptTextarea.value = config.system_prompt;
    for (const box of toolCheckboxes) {
      box.checked = config.tools.includes(box.value);
    }
  }

  function applyAgent(agent: AgentPreset) {
    if ("effort" in agent && agent.effort !== undefined) {
      const canApplyEffort =
        !effortSelect.disabled && !(defaultEffortOption.disabled && agent.effort === "");
      if (canApplyEffort) {
        effortSelect.value = agent.effort;
      }
    }
    if ("workspace_dir" in agent && agent.workspace_dir !== undefined) {
      workspaceDirInput.value = agent.workspace_dir;
    }
    if ("model" in agent && agent.model !== undefined) {
      modelInput.value = agent.model;
    }
    if ("provider" in agent && agent.provider !== undefined) {
      providerInput.value = agent.provider;
    }
    if ("system_prompt" in agent && agent.system_prompt !== undefined) {
      systemPromptTextarea.value = agent.system_prompt;
    }
    if ("tools" in agent && agent.tools !== undefined) {
      for (const box of toolCheckboxes) {
        box.checked = agent.tools.includes(box.value);
      }
    }
  }

  function readConfig(): SessionConfig {
    return {
      effort: effortSelect.value as Effort,
      workspace_dir: workspaceDirInput.value,
      model: modelInput.value,
      provider: providerInput.value,
      tools: toolCheckboxes.filter((box) => box.checked).map((box) => box.value),
      system_prompt: systemPromptTextarea.value,
    };
  }

  function syncUI() {
    const isLocked = hasSession && !isEditing;
    const noAgents = agents.length === 0;

    sessionSettingsConfig.disabled = isLocked;
    sessionSettingsPreset.disabled = isLocked || noAgents;

    // baseline_effort 锁定规则（与后端 KV 缓存约束保持一致）：
    // - 新建对话时允许自由选择 default 或任意档位；
    // - 创建时若未开启 effort（baseline_effort === ""），后续永久锁定；
    // - 创建时若指定了具体档位，后续编辑可在非 default 档位间切换，但禁止改回 default。
    if (!hasSession) {
      defaultEffortOption.disabled = false;
      effortSelect.disabled = false;
    } else {
      const baseline = savedMeta?.baseline_effort ?? "";
      defaultEffortOption.disabled = baseline !== "";
      effortSelect.disabled = baseline === "" ? true : isLocked;
    }

    sessionSettingsActions.hidden = !hasSession;
    editButton.hidden = isEditing;
    confirmButton.hidden = !isEditing;
    cancelButton.hidden = !isEditing;
  }

  function setupNew() {
    hasSession = false;
    isEditing = false;
    savedMeta = null;
    clearConfig();
    defaultEffortOption.disabled = false;
    effortSelect.disabled = false;

    if (agents.length > 0) {
      agentSelect.value = agents[0].name;
      applyAgent(agents[0]);
    }

    syncUI();
  }

  function setupSaved(meta: SessionMeta) {
    hasSession = true;
    isEditing = false;
    savedMeta = meta;
    fillConfig(meta);
    syncUI();
  }

  function cancelEditing() {
    if (!hasSession || !isEditing) return;

    isEditing = false;
    if (savedMeta) {
      fillConfig(savedMeta);
    }
    syncUI();
  }

  applyAgentButton.addEventListener("click", () => {
    const selected = agents.find((agent) => agent.name === agentSelect.value);
    if (selected) {
      applyAgent(selected);
    }
  });

  editButton.addEventListener("click", () => {
    isEditing = true;
    syncUI();
  });

  cancelButton.addEventListener("click", cancelEditing);

  confirmButton.addEventListener("click", () => {
    onSaveConfig(readConfig());
  });

  return {
    root,
    setupNew,
    setupSaved,
    cancelEditing,
    readConfig,
  };
}
