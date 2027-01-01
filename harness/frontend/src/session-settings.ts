import { el } from "./dom";
import { iconButton } from "./ui";
import { ArrowDownToLine, Check, Pencil, X } from "lucide";
import { createSelect } from "./select";
import { applyPreset, DEFAULT_EFFORT, DEFAULT_TOOLS, normalizeTools } from "./agent-preset";
import type {
  AgentPreset,
  Effort,
  EffortLevel,
  McpServerInfo,
  SessionConfig,
  SessionMeta,
} from "./protocol";

export interface SessionSettingsOptions {
  onSaveConfig: (config: SessionConfig, title: string) => void;
  /** 仅新建对话：表单每次修改 */
  onDraftChange: (config: SessionConfig) => void;
  /** 仅新建对话：标题单独记录，修改它不应让配置脱离 agents[0] */
  onDraftTitleChange: (title: string) => void;
  /** 用户修改了工作区或放弃编辑，应清除错误 */
  onClearWorkspaceError: () => void;
}

const SIDE_BUTTON_CLASS =
  "flex size-9 shrink-0 items-center justify-center rounded-lg border border-foreground/15 bg-background text-muted-foreground cursor-pointer transition-colors hover:border-foreground/25 hover:bg-foreground/5 hover:text-foreground disabled:cursor-not-allowed disabled:border-foreground/5 disabled:bg-foreground/5 disabled:opacity-50 disabled:hover:border-foreground/5 disabled:hover:bg-foreground/5 disabled:hover:text-muted-foreground";

const EFFORT_OPTIONS: { value: EffortLevel; label: string }[] = [
  { value: "max", label: "max" },
  { value: "xhigh", label: "xhigh" },
  { value: "high", label: "high" },
  { value: "medium", label: "medium" },
  { value: "low", label: "low" },
  { value: "minimal", label: "minimal" },
  { value: "none", label: "none" },
];

const LEGACY_EFFORT_OPTION: { value: Effort; label: string; disabled: true } = {
  value: "",
  label: "legacy / 未指定",
  disabled: true,
};

const CONTROL_CLASS =
  "h-9 w-full min-w-0 rounded-lg border border-foreground/15 bg-background px-2.5 text-sm text-foreground outline-none transition-colors hover:border-foreground/25 focus:border-foreground/40 disabled:cursor-not-allowed disabled:border-foreground/5 disabled:bg-foreground/5 disabled:text-foreground/75 disabled:hover:border-foreground/5";

const LABEL_TEXT_CLASS = "tracking-tight text-muted-foreground text-sm";

const FIELD_CLASS = "flex min-w-0 flex-col gap-1.5";

/** 值未变时不写 DOM：避免移动光标、打断输入法组字 */
function setValue(field: HTMLInputElement | HTMLTextAreaElement, next: string): void {
  if (field.value !== next) field.value = next;
}

export function createSessionSettings({
  onSaveConfig,
  onDraftChange,
  onDraftTitleChange,
  onClearWorkspaceError,
}: SessionSettingsOptions) {
  let agents: AgentPreset[] = [];
  let hasSession = false;
  let isEditing = false;
  let savedMeta: SessionMeta | null = null;
  /** 会话运行中或尚未载入 */
  let isLocked = false;
  /** 勾选状态独立于复选框，清单重建时不丢 */
  let selectedTools: string[] = [];
  let selectedSkills: string[] = [];
  let selectedMcp: string[] = [];
  // 当前对话设置容器
  // 栅格按面板实际宽度（容器查询）而非视口换列：侧栏占去了 260px
  const root = el("section", "@container w-full max-w-180 h-fit flex flex-col gap-4 py-5 px-4");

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

  // 会话元信息：title 与预设导入不进入请求体，不影响 KV 缓存
  const titleInput = el("input", CONTROL_CLASS);
  titleInput.type = "text";
  const titleField = el("label", FIELD_CLASS, el("span", LABEL_TEXT_CLASS, "title"), titleInput);
  titleInput.addEventListener("input", () => {
    if (!hasSession) onDraftTitleChange(titleInput.value);
  });

  const agentSelect = createSelect("agent", CONTROL_CLASS);
  const applyAgentButton = iconButton(ArrowDownToLine, "导入预设");
  applyAgentButton.className = SIDE_BUTTON_CLASS;
  const agentField = el(
    "div",
    FIELD_CLASS,
    el("span", LABEL_TEXT_CLASS, "agent"),
    el("div", "flex items-center gap-2", agentSelect.root, applyAgentButton)
  );
  const sessionSettingsPreset = el(
    "div",
    "shrink-0 grid min-w-0 gap-3 border-b border-foreground/10 pb-5 @lg:grid-cols-2",
    titleField,
    agentField
  );

  // 对话配置表单区
  const sessionSettingsConfig = el("fieldset", "shrink-0 flex min-w-0 flex-col gap-4");

  // 思考强度
  const effortSelect = createSelect("effort", CONTROL_CLASS, () => emitDraft());
  const effortField = el("div", FIELD_CLASS, el("span", LABEL_TEXT_CLASS, "effort"), effortSelect.root);

  /** 历史旧存档（baseline_effort === ""）：思考强度只读锁定，不可变档 */
  const isLegacyEffortSession = () => hasSession && (savedMeta?.baseline_effort ?? "") === "";

  // 项目文件夹
  const workspaceDirInput = el("input", CONTROL_CLASS);
  workspaceDirInput.type = "text";
  workspaceDirInput.setAttribute("aria-label", "workspace_dir");
  const workspaceError = el("p", "text-xs text-red-700 empty:hidden wrap-anywhere");
  workspaceError.setAttribute("role", "alert");
  const workspaceDirField = el(
    "div",
    "shrink-0 flex flex-col gap-1.5",
    el("span", LABEL_TEXT_CLASS, "workspace_dir"),
    workspaceDirInput,
    workspaceError
  );
  workspaceDirInput.addEventListener("input", () => onClearWorkspaceError());

  // 模型
  const modelInput = el("input", CONTROL_CLASS);
  modelInput.type = "text";
  const modelField = el(
    "label",
    FIELD_CLASS,
    el("span", LABEL_TEXT_CLASS, "model"),
    modelInput
  );

  // 提供商
  const providerInput = el("input", CONTROL_CLASS);
  providerInput.type = "text";
  const providerField = el(
    "label",
    FIELD_CLASS,
    el("span", LABEL_TEXT_CLASS, "provider"),
    providerInput
  );

  const OPTION_CARD_CLASS =
    "group flex min-h-9 min-w-0 items-center gap-2 rounded-lg border border-foreground/10 bg-background px-2.5 text-sm text-foreground cursor-pointer transition-colors hover:border-foreground/20 hover:bg-foreground/5 has-checked:border-foreground/20 has-checked:bg-foreground/10 has-disabled:cursor-not-allowed has-disabled:border-foreground/5 has-disabled:bg-foreground/5 has-disabled:text-foreground/60 has-disabled:hover:border-foreground/5 has-disabled:hover:bg-foreground/5 has-disabled:has-checked:border-foreground/15 has-disabled:has-checked:bg-foreground/10 has-disabled:has-checked:text-foreground/85";

  // 工具选择区：仅包含 5 个内置原语（skill 已改为按会话 skills 动态挂载）
  const toolsFieldset = el(
    "fieldset",
    "shrink-0 flex min-w-0 flex-col gap-2",
    el("legend", `mb-1.5 ${LABEL_TEXT_CLASS}`, "tools")
  );
  const toolsGrid = el("div", "grid grid-cols-2 sm:grid-cols-4 gap-1.5");
  let availableTools: string[] = [...DEFAULT_TOOLS];
  let toolCheckboxes: HTMLInputElement[] = [];

  function createToolOption(tool: string) {
    const toolInput = el("input", "size-4 shrink-0 accent-foreground");
    toolInput.type = "checkbox";
    toolInput.name = "tools";
    toolInput.value = tool;
    toolInput.checked = selectedTools.includes(tool);
    // 必须用 input：change 晚于外层表单的 input 冒泡，草稿回写会先把勾选抹掉
    toolInput.addEventListener("input", () => {
      const next = selectedTools.filter((name) => name !== tool);
      if (toolInput.checked) next.push(tool);
      setSelectedTools(next);
    });
    toolCheckboxes.push(toolInput);

    return el("label", OPTION_CARD_CLASS, toolInput, el("span", "min-w-0 truncate", tool));
  }

  function setSelectedTools(tools: string[]) {
    // 仅保留当前已知合法内置工具，忽略历史老会话 meta.tools 中遗留的 "skill"
    const allowed = new Set(availableTools);
    selectedTools = normalizeTools(tools).filter((tool) => allowed.has(tool));
    for (const box of toolCheckboxes) box.checked = selectedTools.includes(box.value);
  }

  function setTools(tools: string[]) {
    availableTools = tools.length ? normalizeTools(tools) : [...DEFAULT_TOOLS];
    const allowed = new Set(availableTools);
    selectedTools = selectedTools.filter((tool) => allowed.has(tool));
    toolCheckboxes = [];
    toolsGrid.replaceChildren(...availableTools.map((tool) => createToolOption(tool)));
  }

  // Skills 选择区：4 列同构平铺技能卡片（无技能时整体隐藏）
  const skillsFieldset = el(
    "fieldset",
    "shrink-0 flex min-w-0 flex-col gap-2",
    el("legend", `mb-1.5 ${LABEL_TEXT_CLASS}`, "skills")
  );
  skillsFieldset.dataset.skillsSection = "";
  skillsFieldset.hidden = true;
  const skillsGrid = el("div", "grid grid-cols-2 sm:grid-cols-4 gap-1.5");
  let skillCheckboxes: HTMLInputElement[] = [];

  function createSkillOption(skill: string) {
    const skillInput = el("input", "size-4 shrink-0 accent-foreground");
    skillInput.type = "checkbox";
    skillInput.name = "skills";
    skillInput.value = skill;
    skillInput.checked = selectedSkills.includes(skill);
    skillInput.addEventListener("input", () => {
      const next = selectedSkills.filter((name) => name !== skill);
      if (skillInput.checked) next.push(skill);
      setSelectedSkills(next);
    });
    skillCheckboxes.push(skillInput);

    const option = el(
      "label",
      OPTION_CARD_CLASS,
      skillInput,
      el("span", "min-w-0 truncate", skill)
    );
    option.dataset.skill = skill;
    return option;
  }

  function setSelectedSkills(skills: string[]) {
    selectedSkills = normalizeTools(skills);
    for (const box of skillCheckboxes) box.checked = selectedSkills.includes(box.value);
  }

  function setSkills(skills: string[]) {
    skillCheckboxes = [];
    if (skills.length > 0) {
      skillsFieldset.hidden = false;
      skillsGrid.replaceChildren(...skills.map((skill) => createSkillOption(skill)));
    } else {
      skillsFieldset.hidden = true;
      skillsGrid.replaceChildren();
    }
  }

  // MCP 选择区：4 列同构平铺 Server 卡片（无配置时整体隐藏）
  const mcpFieldset = el(
    "fieldset",
    "shrink-0 flex min-w-0 flex-col gap-2",
    el("legend", `mb-1.5 ${LABEL_TEXT_CLASS}`, "mcp")
  );
  mcpFieldset.dataset.mcpSection = "";
  mcpFieldset.hidden = true;
  const mcpGrid = el("div", "grid grid-cols-2 sm:grid-cols-4 gap-1.5");
  let mcpCheckboxes: HTMLInputElement[] = [];

  function createMcpOption(server: McpServerInfo) {
    const mcpInput = el("input", "size-4 shrink-0 accent-foreground");
    mcpInput.type = "checkbox";
    mcpInput.name = "mcp";
    mcpInput.value = server.name;
    mcpInput.checked = selectedMcp.includes(server.name);
    mcpInput.addEventListener("input", () => {
      const next = selectedMcp.filter((name) => name !== server.name);
      if (mcpInput.checked) next.push(server.name);
      setSelectedMcp(next);
    });
    mcpCheckboxes.push(mcpInput);

    const countBadge = el(
      "span",
      "inline-flex h-4.5 min-w-5.5 shrink-0 items-center justify-center rounded-full bg-foreground/5 px-1.5 font-mono text-[11px] leading-none text-muted-foreground transition-colors group-has-checked:bg-foreground/10 group-has-checked:text-foreground/75 group-has-disabled:opacity-75",
      String(server.tool_count)
    );
    countBadge.setAttribute("aria-hidden", "true");
    countBadge.dataset.mcpToolCount = String(server.tool_count);

    const option = el(
      "label",
      OPTION_CARD_CLASS,
      mcpInput,
      el("span", "min-w-0 flex-1 truncate", server.name),
      countBadge
    );
    option.dataset.mcpServer = server.name;
    return option;
  }

  function setSelectedMcp(mcp: string[]) {
    selectedMcp = normalizeTools(mcp);
    for (const box of mcpCheckboxes) box.checked = selectedMcp.includes(box.value);
  }

  function setMcpServers(servers: McpServerInfo[]) {
    mcpCheckboxes = [];
    if (servers.length > 0) {
      mcpFieldset.hidden = false;
      mcpGrid.replaceChildren(...servers.map((server) => createMcpOption(server)));
    } else {
      mcpFieldset.hidden = true;
      mcpGrid.replaceChildren();
    }
  }

  /** 刷新预设下拉，保留当前选中项；不改动表单 */
  function setAgents(presets: AgentPreset[]) {
    const selected = agentSelect.value;
    agents = presets;
    agentSelect.setOptions(agents.map((agent) => ({ value: agent.name })));
    agentSelect.value = agents.some((agent) => agent.name === selected) ? selected : (agents[0]?.name ?? "");
    syncUI();
  }
  toolsFieldset.append(toolsGrid);
  skillsFieldset.append(skillsGrid);
  mcpFieldset.append(mcpGrid);

  // 系统提示词
  const systemPromptTextarea = el(
    "textarea",
    "field-sizing-content min-h-40 w-full resize-none rounded-lg border border-foreground/15 bg-background px-3 py-2 text-sm leading-relaxed text-foreground outline-none transition-colors hover:border-foreground/25 focus:border-foreground/40 disabled:cursor-not-allowed disabled:border-foreground/5 disabled:bg-foreground/5 disabled:text-foreground/75 disabled:hover:border-foreground/5"
  );
  const systemPromptField = el(
    "label",
    "shrink-0 flex flex-col gap-1.5",
    el("span", LABEL_TEXT_CLASS, "system_prompt"),
    systemPromptTextarea
  );

  sessionSettingsConfig.append(
    el("div", "shrink-0 grid min-w-0 gap-3 @lg:grid-cols-[2fr_1.5fr_1fr]", modelField, providerField, effortField),
    workspaceDirField,
    toolsFieldset,
    skillsFieldset,
    mcpFieldset,
    systemPromptField
  );
  root.append(sessionSettingsTitle, sessionSettingsPreset, sessionSettingsConfig);

  function fillConfig(config: SessionConfig) {
    effortSelect.value = isLegacyEffortSession()
      ? (config.effort ?? "")
      : (config.effort || DEFAULT_EFFORT);
    setValue(workspaceDirInput, config.workspace_dir ?? "");
    setValue(modelInput, config.model ?? "");
    setValue(providerInput, config.provider ?? "");
    setValue(systemPromptTextarea, config.system_prompt ?? "");
    setSelectedTools(config.tools ?? []);
    setSelectedSkills(config.skills ?? []);
    setSelectedMcp(config.mcp ?? []);
  }

  let effortOptionsMode: "legacy" | "standard" | "" = "";

  /** 新建与正常 7 档会话仅展示 7 档；历史旧存档（baseline_effort === ""）附加只读禁用兼容项用于回显 */
  function syncEffortOptions() {
    const mode = isLegacyEffortSession() ? "legacy" : "standard";
    if (mode === effortOptionsMode) return;
    effortOptionsMode = mode;
    effortSelect.setOptions(
      mode === "legacy" ? [LEGACY_EFFORT_OPTION, ...EFFORT_OPTIONS] : EFFORT_OPTIONS
    );
  }

  function readConfig(): SessionConfig {
    return {
      effort: effortSelect.value as Effort,
      workspace_dir: workspaceDirInput.value,
      model: modelInput.value,
      provider: providerInput.value,
      tools: [...selectedTools],
      skills: [...selectedSkills],
      mcp: [...selectedMcp],
      system_prompt: systemPromptTextarea.value,
    };
  }

  function emitDraft() {
    if (!hasSession) onDraftChange(readConfig());
  }

  function syncUI() {
    const disabled = isLocked || (hasSession && !isEditing);
    const noAgents = agents.length === 0;

    sessionSettingsConfig.disabled = titleInput.disabled = disabled;
    agentSelect.disabled = applyAgentButton.disabled = disabled || noAgents;
    titleInput.placeholder = hasSession ? "留空则恢复默认标题" : "留空则按时间与短 ID 自动生成";

    // baseline_effort 锁定规则（与后端 KV 缓存约束保持一致）：
    // - 新建对话与正常 7 档会话仅展示 OpenRouter 7 档（新建默认 medium），可自由在 7 档间切换；
    // - 历史旧存档（baseline_effort === ""）只读回显 legacy 兼容项并永久禁用下拉框。
    syncEffortOptions();
    effortSelect.disabled = disabled || isLegacyEffortSession();

    sessionSettingsActions.hidden = !hasSession;
    editButton.hidden = isEditing;
    editButton.disabled = isLocked;
    editButton.title = isLocked ? "会话运行中，暂不可修改设置" : "编辑";
    confirmButton.hidden = !isEditing;
    cancelButton.hidden = !isEditing;
  }

  function setupNew(config: SessionConfig, title: string) {
    hasSession = false;
    isEditing = false;
    savedMeta = null;
    setValue(titleInput, title);
    fillConfig(config);
    syncUI();
  }

  function setupSaved(meta: SessionMeta) {
    hasSession = true;
    isEditing = false;
    savedMeta = meta;
    setValue(titleInput, meta.title);
    fillConfig(meta);
    syncUI();
  }

  /** 侧栏改名：只更新标题，不打断正在进行的编辑 */
  function setTitle(title: string) {
    if (!savedMeta) return;
    if (titleInput.value === savedMeta.title) setValue(titleInput, title);
    savedMeta = { ...savedMeta, title };
  }

  function cancelEditing() {
    // 离开视图时节点移出文档不会触发 popover 的 toggle，须主动收起
    agentSelect.close();
    effortSelect.close();
    if (!hasSession || !isEditing) return;

    isEditing = false;
    if (savedMeta) {
      setValue(titleInput, savedMeta.title);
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

  sessionSettingsConfig.addEventListener("input", emitDraft);
  sessionSettingsConfig.addEventListener("change", emitDraft);

  applyAgentButton.addEventListener("click", () => {
    const selected = agents.find((agent) => agent.name === agentSelect.value);
    if (!selected) return;
    fillConfig(applyPreset(readConfig(), selected, { locked: isLegacyEffortSession() }));
    if (Object.hasOwn(selected, "workspace_dir")) onClearWorkspaceError();
    emitDraft();
  });

  editButton.addEventListener("click", () => {
    isEditing = true;
    syncUI();
  });

  cancelButton.addEventListener("click", cancelEditing);

  confirmButton.addEventListener("click", () => {
    onSaveConfig(readConfig(), titleInput.value.trim());
  });

  setTools([]);
  setSkills([]);
  setMcpServers([]);
  syncUI();

  return {
    root,
    setTools,
    setSkills,
    setMcpServers,
    setAgents,
    setupNew,
    setupSaved,
    setTitle,
    cancelEditing,
    setLocked,
    setWorkspaceError,
    readConfig,
  };
}
