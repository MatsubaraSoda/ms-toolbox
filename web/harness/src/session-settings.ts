import { el } from "./dom";

export interface Tool {
  id: string;
}

export function createSessionSettings(tools: Tool[]) {
  // 当前对话设置
  const sessionSettings = document.createElement("section");
  sessionSettings.className = "w-full max-w-180 h-fit flex flex-col gap-2 py-6 px-4";

  const sessionSettingsPreset = el("fieldset", "shrink-0 flex min-w-0 flex-col gap-2");
  const sessionSettingsConfig = el("fieldset", "shrink-0 flex min-w-0 flex-col gap-2");

  // 智能体预设
  const agentSelect = el(
    "select",
    "flex h-9 items-center px-2.5 rounded-lg shrink-0 border border-foreground/5 focus-within:border-foreground/10 outline-0",
    el("option", "", "【默认】")
  );
  const agent = el(
    "label",
    "shrink-0 flex flex-col gap-1.5",
    el("span", "tracking-tight text-muted-foreground text-sm", "agent"),
    agentSelect
  );

  // 思考强度
  const effortSelect = el(
    "select",
    "flex h-9 items-center px-2.5 rounded-lg shrink-0 border border-foreground/5 focus-within:border-foreground/10 outline-0",
    el("option", "", "default"),
    el("option", "", "max"),
    el("option", "", "xhigh"),
    el("option", "", "high"),
    el("option", "", "medium"),
    el("option", "", "low"),
    el("option", "", "minimal"),
    el("option", "", "none"),
  );
  const effort = el(
    "label",
    "shrink-0 flex flex-col gap-1.5",
    el("span", "tracking-tight text-muted-foreground text-sm", "effort"),
    effortSelect
  );

  // 项目文件夹
  const workspaceDirInput = el(
    "input",
    "flex h-9 items-center px-2.5 rounded-lg shrink-0 border border-foreground/5 focus-within:border-foreground/10 outline-0",
  );
  workspaceDirInput.type = "text";
  const workspaceDir = el(
    "label",
    "shrink-0 flex flex-col gap-1.5",
    el("span", "tracking-tight text-muted-foreground text-sm", "workspace_dir"),
    workspaceDirInput
  );

  // 模型
  const modelInput = el(
    "input",
    "flex h-9 items-center px-2.5 rounded-lg shrink-0 border border-foreground/5 focus-within:border-foreground/10 outline-0",
  );
  modelInput.type = "text";
  const model = el(
    "label",
    "shrink-0 flex flex-col gap-1.5",
    el("span", "tracking-tight text-muted-foreground text-sm", "model"),
    modelInput
  );

  // 提供商
  const providerInput = el(
    "input",
    "flex h-9 items-center px-2.5 rounded-lg shrink-0 border border-foreground/5 focus-within:border-foreground/10 outline-0",
  );
  providerInput.type = "text";
  const provider = el(
    "label",
    "shrink-0 flex flex-col gap-1.5",
    el("span", "tracking-tight text-muted-foreground text-sm", "provider"),
    providerInput
  );

  // 内置工具
  const toolsFieldset = el(
    "fieldset",
    "shrink-0 flex min-w-0 flex-col gap-1",
    el("legend", "mb-1.5 tracking-tight text-muted-foreground text-sm", "tools")
  );

  for (const tool of tools) {
    const toolInput = el("input", "size-4 accent-foreground");
    toolInput.type = "checkbox";
    toolInput.name = "tools";
    toolInput.value = tool.id;

    const toolOption = el(
      "label",
      "flex min-h-9 items-center gap-2 rounded-lg px-2.5 text-sm cursor-pointer transition-colors hover:bg-foreground/5 has-checked:bg-foreground/10 has-disabled:cursor-not-allowed has-disabled:opacity-50",
      toolInput,
      tool.id
    );

    toolsFieldset.append(toolOption);
  }

  // 系统提示词
  const systemPrompt = el(
    "label",
    "shrink-0 flex flex-col gap-1.5",
    el("span", "tracking-tight text-muted-foreground text-sm", "system_prompt"),
    el(
      "textarea",
      "field-sizing-content min-h-80 w-full resize-none outline-none border border-foreground/5 focus-within:border-foreground/10 rounded-lg px-2 py-1 text-sm bg-foreground/5"
    )
  );

  sessionSettingsPreset.append(agent);
  sessionSettingsConfig.append(effort, workspaceDir, model, provider, toolsFieldset, systemPrompt);
  sessionSettings.append(sessionSettingsPreset, sessionSettingsConfig);

  return sessionSettings;
}
