import { el } from "./dom";
import { iconButton } from "./ui";
import { ArrowDownToLine, Check, FilePenLine, FolderOpen, Pencil, X } from "lucide";
import { applyPreset, DEFAULT_TOOLS, exclusiveShell } from "./agent-preset";
import type { AgentPreset, Effort, SessionConfig, SessionMeta } from "./protocol";

export interface SessionSettingsOptions {
  onSaveConfig: (config: SessionConfig) => void;
  /** 仅新建对话：表单每次修改 */
  onDraftChange: (config: SessionConfig) => void;
  onPickDir: () => void;
  onOpenAgents: () => void;
  /** 用户修改了工作区或放弃编辑，应清除错误 */
  onClearWorkspaceError: () => void;
}

const SIDE_BUTTON_CLASS =
  "flex size-9 shrink-0 items-center justify-center rounded-lg border border-foreground/15 bg-background text-muted-foreground cursor-pointer transition-colors hover:border-foreground/25 hover:bg-foreground/5 hover:text-foreground disabled:cursor-not-allowed disabled:border-foreground/5 disabled:bg-foreground/5 disabled:opacity-50 disabled:hover:border-foreground/5 disabled:hover:bg-foreground/5 disabled:hover:text-muted-foreground";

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

export function createSessionSettings({
  onSaveConfig,
  onDraftChange,
  onPickDir,
  onOpenAgents,
  onClearWorkspaceError,
}: SessionSettingsOptions) {
  let agents: AgentPreset[] = [];
  let hasSession = false;
  let isEditing = false;
  let savedMeta: SessionMeta | null = null;
  /** 会话运行中或尚未载入 */
  let isLocked = false;
  /** 勾选状态独立于复选框，工具清单重建时不丢 */
  let selectedTools: string[] = [];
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

  // 智能体预设区（局部覆盖导入）；打开配置按钮在锁定时仍可用，故不用 fieldset 整体禁用
  const sessionSettingsPreset = el(
    "div",
    "shrink-0 flex min-w-0 flex-col gap-1.5 border-b border-foreground/10 pb-5"
  );

  const agentSelect = el("select", `${CONTROL_CLASS} flex-1`);
  agentSelect.setAttribute("aria-label", "agent");
  const applyAgentButton = iconButton(ArrowDownToLine, "导入预设");
  applyAgentButton.className = SIDE_BUTTON_CLASS;
  const openAgentsButton = iconButton(FilePenLine, "打开 agents.yaml");
  openAgentsButton.className = SIDE_BUTTON_CLASS;
  openAgentsButton.addEventListener("click", () => onOpenAgents());

  const agentRow = el("div", "flex items-center gap-2", agentSelect, applyAgentButton, openAgentsButton);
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
  workspaceDirInput.setAttribute("aria-label", "workspace_dir");
  const pickDirButton = iconButton(FolderOpen, "选择文件夹");
  pickDirButton.className = SIDE_BUTTON_CLASS;
  pickDirButton.addEventListener("click", () => onPickDir());
  const workspaceError = el("p", "text-xs text-red-700 empty:hidden wrap-anywhere");
  workspaceError.setAttribute("role", "alert");
  const workspaceDirField = el(
    "div",
    "shrink-0 flex flex-col gap-1.5",
    el("span", LABEL_TEXT_CLASS, "workspace_dir"),
    el("div", "flex items-center gap-2", workspaceDirInput, pickDirButton),
    workspaceError
  );
  workspaceDirInput.addEventListener("input", () => onClearWorkspaceError());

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
  let toolCheckboxes: HTMLInputElement[] = [];

  function createToolOption(tool: string) {
    const toolInput = el("input", "size-4 accent-foreground");
    toolInput.type = "checkbox";
    toolInput.name = "tools";
    toolInput.value = tool;
    toolInput.checked = selectedTools.includes(tool);
    // 必须用 input：change 晚于外层表单的 input 冒泡，草稿回写会先把勾选抹掉
    toolInput.addEventListener("input", () => {
      const next = selectedTools.filter((name) => name !== tool);
      if (toolInput.checked) next.push(tool);
      setSelectedTools(exclusiveShell(next, tool));
    });
    toolCheckboxes.push(toolInput);

    return el(
      "label",
      "flex min-h-9 items-center gap-2 rounded-lg border border-foreground/10 bg-background px-2.5 text-sm text-foreground cursor-pointer transition-colors hover:border-foreground/20 hover:bg-foreground/5 has-checked:border-foreground/20 has-checked:bg-foreground/10 has-disabled:cursor-not-allowed has-disabled:border-foreground/5 has-disabled:bg-foreground/5 has-disabled:text-foreground/60 has-disabled:hover:border-foreground/5 has-disabled:hover:bg-foreground/5 has-disabled:has-checked:border-foreground/15 has-disabled:has-checked:bg-foreground/10 has-disabled:has-checked:text-foreground/85",
      toolInput,
      tool
    );
  }

  function setSelectedTools(tools: string[]) {
    selectedTools = [...tools];
    for (const box of toolCheckboxes) box.checked = selectedTools.includes(box.value);
  }

  function setTools(tools: string[]) {
    toolCheckboxes = [];
    toolsGrid.replaceChildren(...(tools.length ? tools : DEFAULT_TOOLS).map(createToolOption));
  }

  /** 刷新预设下拉，保留当前选中项；不改动表单 */
  function setAgents(presets: AgentPreset[]) {
    const selected = agentSelect.value;
    agents = presets;
    agentSelect.replaceChildren(...agents.map((agent) => new Option(agent.name)));
    if (agents.some((agent) => agent.name === selected)) agentSelect.value = selected;
    syncUI();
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

  function fillConfig(config: SessionConfig) {
    effortSelect.value = config.effort ?? "";
    workspaceDirInput.value = config.workspace_dir ?? "";
    modelInput.value = config.model ?? "";
    providerInput.value = config.provider ?? "";
    systemPromptTextarea.value = config.system_prompt ?? "";
    setSelectedTools(config.tools ?? []);
  }

  function readConfig(): SessionConfig {
    return {
      effort: effortSelect.value as Effort,
      workspace_dir: workspaceDirInput.value,
      model: modelInput.value,
      provider: providerInput.value,
      tools: [...selectedTools],
      system_prompt: systemPromptTextarea.value,
    };
  }

  function emitDraft() {
    if (!hasSession) onDraftChange(readConfig());
  }

  function syncUI() {
    const disabled = isLocked || (hasSession && !isEditing);
    const noAgents = agents.length === 0;

    sessionSettingsConfig.disabled = disabled;
    agentSelect.disabled = applyAgentButton.disabled = disabled || noAgents;

    // baseline_effort 锁定规则（与后端 KV 缓存约束保持一致）：
    // - 新建对话时允许自由选择 default 或任意档位；
    // - 创建时若未开启 effort（baseline_effort === ""），后续永久锁定；
    // - 创建时若指定了具体档位，后续编辑可在非 default 档位间切换，但禁止改回 default。
    const baseline = savedMeta?.baseline_effort ?? "";
    defaultEffortOption.disabled = hasSession && baseline !== "";
    effortSelect.disabled = hasSession && baseline === "";

    sessionSettingsActions.hidden = !hasSession;
    editButton.hidden = isEditing;
    editButton.disabled = isLocked;
    editButton.title = isLocked ? "会话运行中，暂不可修改设置" : "编辑";
    confirmButton.hidden = !isEditing;
    cancelButton.hidden = !isEditing;
  }

  function setupNew(config: SessionConfig) {
    hasSession = false;
    isEditing = false;
    savedMeta = null;
    fillConfig(config);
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
    onClearWorkspaceError();
  }

  /** 锁定时放弃未保存的编辑，防止并发覆盖 */
  function setLocked(locked: boolean) {
    if (locked === isLocked) return;
    isLocked = locked;
    if (locked) cancelEditing();
    syncUI();
  }

  function setWorkspaceError(message: string) {
    workspaceError.textContent = message;
  }

  /** 目录选择结果；仅在表单可编辑时填入 */
  function setWorkspaceDir(path: string) {
    if (!sessionSettingsConfig.disabled) workspaceDirInput.value = path;
  }

  sessionSettingsConfig.addEventListener("input", emitDraft);
  sessionSettingsConfig.addEventListener("change", emitDraft);

  applyAgentButton.addEventListener("click", () => {
    const selected = agents.find((agent) => agent.name === agentSelect.value);
    if (!selected) return;
    const rule = { locked: effortSelect.disabled, forbidDefault: defaultEffortOption.disabled };
    fillConfig(applyPreset(readConfig(), selected, rule));
    if (Object.hasOwn(selected, "workspace_dir")) onClearWorkspaceError();
    emitDraft();
  });

  editButton.addEventListener("click", () => {
    isEditing = true;
    syncUI();
  });

  cancelButton.addEventListener("click", cancelEditing);

  confirmButton.addEventListener("click", () => {
    onSaveConfig(readConfig());
  });

  setTools([]);
  syncUI();

  return {
    root,
    setTools,
    setAgents,
    setupNew,
    setupSaved,
    cancelEditing,
    setLocked,
    setWorkspaceError,
    setWorkspaceDir,
    readConfig,
  };
}
