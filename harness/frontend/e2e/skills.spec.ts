/** M5 Scoped Skills 全栈 E2E 验收：隐藏态、tools->skills->mcp 顺序、4 列对齐、预设联动、Schema 冻结与老存档兼容 */
import { expect, test, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { SCREENSHOT_DIR, startHarness, type Harness, type McpServerSpec } from "./harness";

const E2E_DIR = path.dirname(fileURLToPath(import.meta.url));
const BACKEND_DIR = path.resolve(E2E_DIR, "../../backend");

/** 轻量本地 stdio MCP Server（仅用于展示三栏同时存在的设置面板与数字胶囊） */
const MINI_MCP_SERVER_PY = `
import json, os, sys

profile = os.environ.get("MCP_SERVER_PROFILE", "web")
tool_count = int(os.environ.get("MCP_TOOL_COUNT", "2"))
TOOLS = [
    {"name": f"op_{i}", "description": f"{profile} op {i}", "inputSchema": {"type": "object", "properties": {}}}
    for i in range(1, tool_count + 1)
]

def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
    sys.stdout.flush()

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}
    if method == "initialize":
        send({
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": params.get("protocolVersion", "2025-03-26"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": f"e2e-{profile}", "version": "1.0.0"},
            },
        })
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        send({"jsonrpc": "2.0", "id": msg_id, "result": {"content": [{"type": "text", "text": "ok"}]}})
`;

const makeSkillMd = (name: string, description: string) =>
  `---\nname: ${name}\ndescription: ${description}\n---\n\n# ${name}\n\n${description}\n`;

const field = (page: Page, name: string) => page.getByLabel(name, { exact: true });
const composer = (page: Page) => page.getByPlaceholder("输入内容...");
const sendButton = (page: Page) => page.getByTitle(/^(发送|加入队列)/);
const skillCheckbox = (page: Page, name: string) =>
  page.locator(`input[name="skills"][value="${name}"]`);
const toolCheckbox = (page: Page, name: string) =>
  page.locator(`input[name="tools"][value="${name}"]`);
const mcpCheckbox = (page: Page, name: string) =>
  page.locator(`input[name="mcp"][value="${name}"]`);
const sessionId = (page: Page) => decodeURIComponent(page.url().split("#session/")[1]);

function attachProblemCollectors(page: Page, problems: string[]) {
  page.on("pageerror", (error) => problems.push(String(error)));
  page.on("console", (message) => {
    if (message.type() === "error") problems.push(message.text());
  });
  page.on("response", (response) => {
    if (response.status() >= 400 && !response.url().endsWith("/favicon.ico")) {
      problems.push(`${response.status()} ${response.url()}`);
    }
  });
}

test.use({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 });
test.setTimeout(60_000);

test.describe("未配置 skills_dir 时隐藏 skills 区块", () => {
  let harness: Harness;
  let problems: string[] = [];

  test.beforeAll(async () => {
    test.setTimeout(120_000);
    harness = await startHarness();
  });

  test.afterAll(() => {
    harness?.stop();
  });

  test.beforeEach(({ page }) => {
    problems = [];
    attachProblemCollectors(page, problems);
  });

  test.afterEach(() => {
    expect(problems.filter((p) => !p.includes("404 (Not Found)"))).toEqual([]);
  });

  test("未配置 skills_dir 时 [data-skills-section] 隐藏且 tools 仅含 5 个内置原语", async ({ page }) => {
    await page.goto(`${harness.url}/#draft`);
    await expect(field(page, "model")).toHaveValue("test/mock-model");

    await expect(page.locator("[data-skills-section]")).toBeHidden();
    await expect(page.locator("[data-mcp-section]")).toBeHidden();

    const toolValues = await page
      .locator('input[name="tools"]')
      .evaluateAll((nodes) => nodes.map((el) => (el as HTMLInputElement).value));
    expect(toolValues).toEqual(["read", "write", "edit", "shell", "subagent"]);
  });
});

test.describe("Scoped Skills 三栏顺序、预设联动、静态 Schema 冻结与老存档兼容", () => {
  let harness: Harness;
  let scriptDir: string;
  let problems: string[] = [];

  const readMeta = (id: string) =>
    JSON.parse(fs.readFileSync(path.join(harness.home, "sessions", id, "meta.json"), "utf-8"));

  test.beforeAll(async () => {
    test.setTimeout(150_000);
    fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
    scriptDir = fs.mkdtempSync(path.join(os.tmpdir(), "msh-e2e-skills-"));
    const serverScript = path.join(scriptDir, "mini_mcp.py");
    fs.writeFileSync(serverScript, MINI_MCP_SERVER_PY.trimStart(), "utf-8");

    const pythonExe = execFileSync(
      "uv",
      ["run", "python", "-c", "import sys; print(sys.executable)"],
      { cwd: BACKEND_DIR, encoding: "utf-8" }
    ).trim();

    const makeSpec = (profile: string, count: number): McpServerSpec => ({
      command: pythonExe,
      args: ["-u", serverScript],
      env: { MCP_SERVER_PROFILE: profile, MCP_TOOL_COUNT: String(count) },
    });

    harness = await startHarness({
      skills: {
        "chem-calc": makeSkillMd("chem-calc", "化学计量与热力学换算指南。"),
        "code-review": makeSkillMd("code-review", "严格代码审查与缺陷分级规范。"),
        "git-flow": makeSkillMd("git-flow", "分支策略与提交信息规范。"),
        "paper-notes": makeSkillMd("paper-notes", "学术论文精读与结构化笔记模板。"),
        "pdf-reader": makeSkillMd("pdf-reader", "PDF 文档抽取与版面审校流程。"),
        "sql-helper": makeSkillMd("sql-helper", "SQL 查询优化与索引诊断清单。"),
      },
      mcpServers: {
        web: makeSpec("web", 2),
        sqlite: makeSpec("sqlite", 6),
        github: makeSpec("github", 18),
        chem: makeSpec("chem", 4),
      },
      agentsYaml: (workspace) => [
        "- name: 技能助手",
        "  model: test/mock-model",
        `  workspace_dir: '${workspace}'`,
        "  tools: [read, edit, shell]",
        "  skills: [chem-calc, git-flow]",
        "  mcp: [web, sqlite]",
        "  system_prompt: 你是 Scoped Skills 端到端验收助手。",
        "- name: 精简预设",
        "  tools: [read]",
        "  skills: []",
        "  mcp: []",
        "  system_prompt: 仅保留最小只读能力。",
      ],
    });
  });

  test.afterAll(() => {
    harness?.stop();
    if (scriptDir) {
      fs.rmSync(scriptDir, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
    }
  });

  test.beforeEach(({ page }) => {
    problems = [];
    attachProblemCollectors(page, problems);
  });

  test.afterEach(() => {
    expect(problems.filter((p) => !p.includes("404 (Not Found)"))).toEqual([]);
  });

  test("tools ➔ skills ➔ mcp 顺序、4 列无胶囊卡片、预设联动与 meta.json/Schema 持久化", async ({
    page,
  }) => {
    await page.goto(`${harness.url}/#draft`);
    await expect(field(page, "model")).toHaveValue("test/mock-model");

    // 1. DOM 与视觉顺序严格为 tools -> skills -> mcp
    await expect(page.locator("fieldset > legend")).toHaveText(["tools", "skills", "mcp"]);

    const toolsSection = page.locator("fieldset").filter({
      has: page.locator("> legend", { hasText: /^tools$/ }),
    });
    const skillsSection = page.locator("[data-skills-section]");
    const mcpSection = page.locator("[data-mcp-section]");
    await expect(toolsSection).toBeVisible();
    await expect(skillsSection).toBeVisible();
    await expect(mcpSection).toBeVisible();

    const [toolsBox, skillsBox, mcpBox] = await Promise.all([
      toolsSection.boundingBox(),
      skillsSection.boundingBox(),
      mcpSection.boundingBox(),
    ]);
    expect(toolsBox && skillsBox && mcpBox).toBeTruthy();
    expect(toolsBox!.y + toolsBox!.height).toBeLessThanOrEqual(skillsBox!.y + 1);
    expect(skillsBox!.y + skillsBox!.height).toBeLessThanOrEqual(mcpBox!.y + 1);

    // 2. skills 卡片按字典序 4 列平铺，仅含复选框 + 名称，无数字胶囊
    const expectedSkills: [string, boolean][] = [
      ["chem-calc", true],
      ["code-review", false],
      ["git-flow", true],
      ["paper-notes", false],
      ["pdf-reader", false],
      ["sql-helper", false],
    ];
    for (const [name, checked] of expectedSkills) {
      const card = skillsSection.locator(`label[data-skill="${name}"]`);
      await expect(card).toBeVisible();
      await expect(card.locator("> *")).toHaveCount(2);
      await expect(card.locator("[data-mcp-tool-count]")).toHaveCount(0);
      await expect(card).toHaveText(name);
      if (checked) {
        await expect(skillCheckbox(page, name)).toBeChecked();
      } else {
        await expect(skillCheckbox(page, name)).not.toBeChecked();
      }
    }

    const skillBoxes = (
      await Promise.all(
        expectedSkills.map(([name]) => skillsSection.locator(`label[data-skill="${name}"]`).boundingBox())
      )
    ).map((b) => b!);
    expect(Math.abs(skillBoxes[0].y - skillBoxes[1].y)).toBeLessThan(2);
    expect(Math.abs(skillBoxes[0].y - skillBoxes[2].y)).toBeLessThan(2);
    expect(Math.abs(skillBoxes[0].y - skillBoxes[3].y)).toBeLessThan(2);
    expect(skillBoxes[4].y).toBeGreaterThan(skillBoxes[0].y + 30);
    expect(Math.abs(skillBoxes[4].x - skillBoxes[0].x)).toBeLessThan(2);
    expect(Math.abs(skillBoxes[5].x - skillBoxes[1].x)).toBeLessThan(2);

    // 验证三栏首列左对齐
    const firstToolBox = (await toolsSection.locator("label").first().boundingBox())!;
    const firstMcpBox = (await mcpSection.locator("label").first().boundingBox())!;
    expect(Math.abs(skillBoxes[0].x - firstToolBox.x)).toBeLessThan(2);
    expect(Math.abs(skillBoxes[0].x - firstMcpBox.x)).toBeLessThan(2);

    // 截取同时展示 tools -> skills -> mcp 三栏的设置面板供多模态自审
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, "m5_skills_settings.png") });

    // 3. 验证 agents.yaml 预设切换联动 skills 勾选态
    await page.getByRole("combobox", { name: "agent" }).click();
    await page.getByRole("option", { name: "精简预设" }).click();
    await page.getByTitle("导入预设").click();
    await expect(skillCheckbox(page, "chem-calc")).not.toBeChecked();
    await expect(skillCheckbox(page, "git-flow")).not.toBeChecked();
    await expect(mcpCheckbox(page, "web")).not.toBeChecked();

    await page.getByRole("combobox", { name: "agent" }).click();
    await page.getByRole("option", { name: "技能助手" }).click();
    await page.getByTitle("导入预设").click();
    await expect(skillCheckbox(page, "chem-calc")).toBeChecked();
    await expect(skillCheckbox(page, "git-flow")).toBeChecked();
    await expect(mcpCheckbox(page, "web")).toBeChecked();

    // 4. 手动调整 skills 勾选并创建会话，验证 meta.json 与静态冻结 skill Schema
    await skillCheckbox(page, "chem-calc").uncheck();
    await skillCheckbox(page, "pdf-reader").check();
    await expect(skillCheckbox(page, "chem-calc")).not.toBeChecked();
    await expect(skillCheckbox(page, "git-flow")).toBeChecked();
    await expect(skillCheckbox(page, "pdf-reader")).toBeChecked();

    await composer(page).fill("验证 scoped skills 持久化与 schema 冻结");
    await sendButton(page).click();
    await expect(page).toHaveURL(/#session\//);
    await expect(page.locator("main")).toContainText("已处理：验证 scoped skills 持久化与 schema 冻结");

    const sid = sessionId(page);
    const meta = readMeta(sid);
    expect(meta.tools).toEqual(["read", "edit", "shell"]);
    expect(meta.tools).not.toContain("skill");
    expect(meta.skills).toEqual(["git-flow", "pdf-reader"]);

    const skillSchema = meta.tool_schemas.find(
      (s: { function?: { name?: string } }) => s.function?.name === "skill"
    );
    expect(skillSchema).toBeTruthy();
    expect(skillSchema.function.parameters.properties.name.enum).toEqual(["git-flow", "pdf-reader"]);
    expect(skillSchema.function.description).toContain("git-flow: 分支策略与提交信息规范。");
    expect(skillSchema.function.description).toContain("pdf-reader: PDF 文档抽取与版面审校流程。");
    expect(skillSchema.function.description).not.toContain("chem-calc");

    // 5. 会话设置页回显并清空 skills，确认落盘同步卸载静态 skill Schema
    await page.getByTitle("当前对话设置").click();
    await expect(skillCheckbox(page, "git-flow")).toBeChecked();
    await expect(skillCheckbox(page, "pdf-reader")).toBeChecked();
    await expect(skillCheckbox(page, "chem-calc")).not.toBeChecked();

    await page.getByTitle("编辑").click();
    await skillCheckbox(page, "git-flow").uncheck();
    await skillCheckbox(page, "pdf-reader").uncheck();
    await page.getByTitle("确认").click();
    await expect(page.getByTitle("编辑")).toBeVisible();

    const updatedMeta = readMeta(sid);
    expect(updatedMeta.skills).toEqual([]);
    const updatedNames = updatedMeta.tool_schemas.map(
      (s: { function: { name: string } }) => s.function.name
    );
    expect(updatedNames).not.toContain("skill");
  });

  test("打开含遗留 tools:['skill'] 的老会话 meta.json 正常展示与保存不崩", async ({ page }) => {
    const legacyId = "20250101_000000_legacyskill-0000-0000-000000000001";
    const legacyDir = path.join(harness.home, "sessions", legacyId);
    fs.mkdirSync(legacyDir, { recursive: true });
    fs.writeFileSync(
      path.join(legacyDir, "meta.json"),
      JSON.stringify({
        id: legacyId,
        title: "遗留 skill 老会话",
        effort: "medium",
        baseline_effort: "medium",
        workspace_dir: harness.workspace,
        model: "test/mock-model",
        provider: "",
        tools: ["read", "skill"],
        system_prompt: "",
      }),
      "utf-8"
    );
    fs.writeFileSync(path.join(legacyDir, "ui_messages.json"), "[]", "utf-8");
    fs.writeFileSync(path.join(legacyDir, "api_messages.json"), "[]", "utf-8");

    await page.goto(`${harness.url}/#session/${encodeURIComponent(legacyId)}`);
    await page.getByTitle("当前对话设置").click();

    await expect(toolCheckbox(page, "read")).toBeChecked();
    await expect(toolCheckbox(page, "skill")).toHaveCount(0);
    await expect(page.locator("[data-skills-section]")).toBeVisible();
    await expect(page.locator('input[name="skills"]:checked')).toHaveCount(0);

    await page.getByTitle("编辑").click();
    await field(page, "title").fill("遗留 skill 老会话已更新");
    await page.getByTitle("确认").click();
    await expect(page.getByTitle("编辑")).toBeVisible();

    const updated = readMeta(legacyId);
    expect(updated.title).toBe("遗留 skill 老会话已更新");
    expect(updated.tools).toEqual(["read"]);
    expect(updated.skills).toEqual([]);
  });
});
