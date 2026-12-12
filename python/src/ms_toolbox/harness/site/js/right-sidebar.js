const rightSidebar = document.getElementById('right-sidebar');
const toggleBtn = rightSidebar.querySelector('.toggle-btn');
const configActions = rightSidebar.querySelector('.config-actions');
const editBtn = configActions.querySelector('.edit-btn');
const saveBtn = configActions.querySelector('.save-btn');
const cancelBtn = configActions.querySelector('.cancel-btn');
const agentSelect = rightSidebar.querySelector('.agent-select');
const applyAgentBtn = rightSidebar.querySelector('.apply-agent-btn');
const openAgentsBtn = rightSidebar.querySelector('.open-agents-btn');
const configForm = rightSidebar.querySelector('.config-form');
const effortSelect = configForm.querySelector('[name="effort"]');
const defaultEffortOption = effortSelect.querySelector('option[value=""]');
const workspaceInput = configForm.querySelector('[name="workspace_dir"]');
const workspaceError = configForm.querySelector('.field-error');
const pickDirBtn = configForm.querySelector('.pick-dir-btn');

const CONFIG_KEYS = ['effort', 'workspace_dir', 'model', 'provider', 'system_prompt'];

let agents = [];
let hasSession = false;
let isEditing = false;
let isRunning = false;
let savedConfig = null;

function clearConfig() {
  for (const key of CONFIG_KEYS) {
    configForm.querySelector(`[name="${key}"]`).value = '';
  }
  for (const box of configForm.querySelectorAll('input[name="tools"]')) {
    box.checked = false;
  }
}

function fillConfig(cfg) {
  for (const key of CONFIG_KEYS) {
    configForm.querySelector(`[name="${key}"]`).value = cfg[key] ?? '';
  }
  const tools = cfg.tools ?? [];
  for (const box of configForm.querySelectorAll('input[name="tools"]')) {
    box.checked = tools.includes(box.value);
  }
}

function applyAgent(agent) {
  for (const key of CONFIG_KEYS) {
    if (key in agent) {
      if (key === 'effort' && (effortSelect.disabled || (defaultEffortOption.disabled && agent.effort === ''))) {
        continue;
      }
      configForm.querySelector(`[name="${key}"]`).value = agent[key];
    }
  }
  if ('tools' in agent) {
    for (const box of configForm.querySelectorAll('input[name="tools"]')) {
      box.checked = agent.tools.includes(box.value);
    }
  }
}

function syncConfigUI() {
  const formDisabled = (hasSession && !isEditing) || isRunning;
  const noAgents = agents.length === 0;
  configForm.disabled = formDisabled;
  agentSelect.disabled = formDisabled || noAgents;
  applyAgentBtn.disabled = formDisabled || noAgents;

  if (!hasSession) {
    defaultEffortOption.disabled = false;
    effortSelect.disabled = isRunning;
  } else {
    const baseline = savedConfig?.baseline_effort ?? '';
    defaultEffortOption.disabled = baseline !== '';
    effortSelect.disabled = baseline === '' ? true : formDisabled;
  }

  configActions.hidden = !hasSession;
  editBtn.hidden = isEditing;
  saveBtn.hidden = !isEditing;
  cancelBtn.hidden = !isEditing;
  editBtn.disabled = isRunning;
  saveBtn.disabled = isRunning;
}

export function initRightSidebar({
  onOpenAgents,
  onPickDir,
  onSaveConfig,
}) {
  toggleBtn.addEventListener('click', () => {
    const isCollapsed = rightSidebar.classList.toggle('collapsed');
    toggleBtn.textContent = isCollapsed ? '«' : '»';
  });

  applyAgentBtn.addEventListener('click', () => {
    const agent = agents.find((a) => a.name === agentSelect.value);
    if (agent) {
      setWorkspaceError('');
      applyAgent(agent);
    }
  });

  openAgentsBtn.addEventListener('click', onOpenAgents);

  editBtn.addEventListener('click', () => {
    isEditing = true;
    syncConfigUI();
  });

  cancelBtn.addEventListener('click', () => {
    isEditing = false;
    setWorkspaceError('');
    fillConfig(savedConfig);
    syncConfigUI();
  });

  saveBtn.addEventListener('click', () => {
    onSaveConfig(readConfig());
  });

  pickDirBtn.addEventListener('click', onPickDir);

  workspaceInput.addEventListener('input', () => {
    workspaceError.textContent = '';
  });
}

export function renderAgents(newAgents) {
  const prev = agentSelect.value;
  agents = newAgents;
  agentSelect.innerHTML = '';

  for (const a of agents) {
    const option = document.createElement('option');
    option.value = a.name;
    option.textContent = a.name;
    agentSelect.appendChild(option);
  }

  if (agents.some((a) => a.name === prev)) {
    agentSelect.value = prev;
  } else if (agents.length > 0) {
    agentSelect.value = agents[0].name;
  }
  syncConfigUI();
}

export function setupNewConfig() {
  hasSession = false;
  isEditing = false;
  savedConfig = null;
  setWorkspaceError('');
  clearConfig();
  effortSelect.disabled = false;
  defaultEffortOption.disabled = false;
  if (agents.length > 0) {
    agentSelect.value = agents[0].name;
    applyAgent(agents[0]);
  }
  syncConfigUI();
}

export function setupSavedConfig(cfg) {
  hasSession = true;
  isEditing = false;
  savedConfig = cfg;
  setWorkspaceError('');
  fillConfig(cfg);
  syncConfigUI();
}

export function setConfigRunning(running) {
  isRunning = running;
  if (isRunning && isEditing) {
    isEditing = false;
    setWorkspaceError('');
    fillConfig(savedConfig);
  }
  syncConfigUI();
}

export function readConfig() {
  const cfg = {};
  for (const key of CONFIG_KEYS) {
    cfg[key] = configForm.querySelector(`[name="${key}"]`).value;
  }
  const checkedBoxes = configForm.querySelectorAll('input[name="tools"]:checked');
  cfg.tools = Array.from(checkedBoxes, (box) => box.value);
  return cfg;
}

export function setWorkspaceDir(path) {
  workspaceInput.value = path;
  workspaceError.textContent = '';
}

export function setWorkspaceError(message) {
  workspaceError.textContent = message;
}
