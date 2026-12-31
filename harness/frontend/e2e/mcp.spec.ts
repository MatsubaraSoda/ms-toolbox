/** M3 MCP (stdio) 全栈 E2E 验收：4 列整组开关、数字胶囊、预设联动、${VAR} 展开与通用扳手卡片 */
import { expect, test, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { SCREENSHOT_DIR, startHarness, type Harness, type McpServerSpec } from "./harness";

const E2E_DIR = path.dirname(fileURLToPath(import.meta.url));
const BACKEND_DIR = path.resolve(E2E_DIR, "../../backend");

/** 本地真实 Python stdio MCP Server（纯标准库，按 PROFILE 返回指定工具清单，支持 web_search / web_fail） */
const FAKE_MCP_SERVER_PY = `
import json
import os
import sys

profile = os.environ.get("MCP_SERVER_PROFILE", "web")
tool_count = int(os.environ.get("MCP_TOOL_COUNT", "2"))
secret_token = os.environ.get("MCP_E2E_TOKEN", "")

if profile == "web":
    TOOLS = [
        {
            "name": "web_search",
            "description": "按关键词检索外部网页资料。",
            "inputSchema": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
        {
            "name": "web_fail",
            "description": "模拟上游限流返回业务错误。",
            "inputSchema": {
                "type": "object",
                "properties": {"reason": {"type": "string"}},
            },
        },
    ]
else:
    TOOLS = [
        {
            "name": f"op_{i}",
            "description": f"{profile} 示例操作 {i}",
            "inputSchema": {"type": "object", "properties": {}},
        }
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
    elif method == "notifications/initialized":
        continue
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "web_search":
            leaked = os.environ.get("OPENROUTER_API_KEY") is not None
            send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{
                        "type": "text",
                        "text": f"SEARCH_OK:{args.get('query', '')} | token={secret_token} | leaked_or={leaked}",
                    }],
                },
            })
        elif name == "web_fail":
            send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": f"业务拒绝: {args.get('reason', '')}"}],
                },
            })
        else:
            send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {"content": [{"type": "text", "text": f"{profile}:{name}:ok"}]},
            })
`;

let harness: Harness;
let scriptDir: string;
let problems: string[] = [];

test.use({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 });
test.setTimeout(60_000);

test.beforeAll(async () => {
  test.setTimeout(150_000);
  fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
  scriptDir = fs.mkdtempSync(path.join(os.tmpdir(), "msh-e2e-mcp-"));
  const serverScript = path.join(scriptDir, "fake_mcp.py");
  fs.writeFileSync(serverScript, FAKE_MCP_SERVER_PY.trimStart(), "utf-8");

  const pythonExe = execFileSync(
    "uv",
    ["run", "python", "-c", "import sys; print(sys.executable)"],
    { cwd: BACKEND_DIR, encoding: "utf-8" }
  ).trim();

  const makeSpec = (profile: string, count: number, extraEnv: Record<string, string> = {}): McpServerSpec => ({
    command: pythonExe,
    args: ["-u", serverScript],
    env: {
      MCP_SERVER_PROFILE: profile,
      MCP_TOOL_COUNT: String(count),
      ...extraEnv,
    },
  });

  harness = await startHarness({
    envVars: {
      MCP_E2E_TOKEN: "tvly-e2e-secret-99",
    },
    mcpServers: {
      web: makeSpec("web", 2, { MCP_E2E_TOKEN: "${MCP_E2E_TOKEN}" }),
      playwright: makeSpec("playwright", 21),
      sqlite: makeSpec("sqlite", 6),
      github: makeSpec("github", 18),
      chem: makeSpec("chem", 4),
      filesystem: makeSpec("filesystem", 9),
    },
    agentsYaml: (workspace) => [
      "- name: MCP 助手",
      "  model: test/mock-model",
      `  workspace_dir: '${workspace}'`,
      "  tools: [read, write, edit, shell, subagent, skill]",
      "  mcp: [web, sqlite, chem]",
      "  system_prompt: 你是 MCP 端到端验收助手。",
      "- name: 精简预设",
      "  tools: [read]",
      "  mcp: []",
      "  system_prompt: 仅保留最小只读能力。",
    ],
  });
});

test.afterAll(() => {
  harness?.stop();
  if (scriptDir) fs.rmSync(scriptDir, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
});

test.beforeEach(({ page }) => {
  problems = [];
  page.on("pageerror", (error) => problems.push(String(error)));
  page.on("console", (message) => {
    if (message.type() === "error") problems.push(message.text());
  });
  page.on("response", (response) => {
    if (response.status() >= 400 && !response.url().endsWith("/favicon.ico")) {
      problems.push(`${response.status()} ${response.url()}`);
    }
  });
});

test.afterEach(() => {
  expect(problems.filter((p) => !p.includes("404 (Not Found)"))).toEqual([]);
});

const composer = (page: Page) => page.getByPlaceholder("输入内容...");
const sendButton = (page: Page) => page.getByTitle(/^(发送|加入队列)/);
const checkbox = (page: Page, name: string) => page.getByRole("checkbox", { name, exact: true });
const field = (page: Page, name: string) => page.getByLabel(name, { exact: true });
const sessionId = (page: Page) => decodeURIComponent(page.url().split("#session/")[1]);
const readMeta = (id: string) =>
  JSON.parse(fs.readFileSync(path.join(harness.home, "sessions", id, "meta.json"), "utf-8"));

test("MCP 4 列平铺开关、数字胶囊、预设联动、${VAR} 展开、扳手卡片与会话设置保存", async ({ page }) => {
  await page.goto(`${harness.url}/#draft`);
  await expect(field(page, "model")).toHaveValue("test/mock-model");

  // 1. 验证 mcp 区块干净呈现：仅小标题 mcp + 6 张 4 列卡片 + 右侧数字胶囊，无 title tooltip
  const mcpSection = page.locator("[data-mcp-section]");
  await expect(mcpSection).toBeVisible();
  await expect(mcpSection.locator("legend")).toHaveText("mcp");

  const expectedServers: [string, string, boolean][] = [
    ["web", "2", true],
    ["playwright", "21", false],
    ["sqlite", "6", true],
    ["github", "18", false],
    ["chem", "4", true],
    ["filesystem", "9", false],
  ];
  for (const [name, count, checked] of expectedServers) {
    const card = mcpSection.locator(`label[data-mcp-server="${name}"]`);
    await expect(card).toBeVisible();
    await expect(card).not.toHaveAttribute("title");
    await expect(card.locator("[data-mcp-tool-count]")).toHaveText(count);
    if (checked) {
      await expect(checkbox(page, name)).toBeChecked();
    } else {
      await expect(checkbox(page, name)).not.toBeChecked();
    }
  }

  // 验证前 4 张卡片位于同一行（4 列平铺）且第 5 张换行并与第 1 列左对齐
  const boxes = await Promise.all(
    expectedServers.map(([name]) => mcpSection.locator(`label[data-mcp-server="${name}"]`).boundingBox())
  );
  expect(boxes.every((b) => b !== null)).toBe(true);
  const b = boxes.map((x) => x!);
  expect(Math.abs(b[0].y - b[1].y)).toBeLessThan(2);
  expect(Math.abs(b[0].y - b[2].y)).toBeLessThan(2);
  expect(Math.abs(b[0].y - b[3].y)).toBeLessThan(2);
  expect(b[4].y).toBeGreaterThan(b[0].y + 30);
  expect(Math.abs(b[4].x - b[0].x)).toBeLessThan(2);

  // 保存多模态视觉自审截图（包含 tools 与 mcp 完整设置面板）
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, "m3_mcp_settings.png") });

  // 2. 验证 Agent 预设切换联动 mcp 勾选
  await page.getByRole("combobox", { name: "agent" }).click();
  await page.getByRole("option", { name: "精简预设" }).click();
  await page.getByTitle("导入预设").click();
  await expect(checkbox(page, "web")).not.toBeChecked();
  await expect(checkbox(page, "sqlite")).not.toBeChecked();
  await expect(checkbox(page, "chem")).not.toBeChecked();

  await page.getByRole("combobox", { name: "agent" }).click();
  await page.getByRole("option", { name: "MCP 助手" }).click();
  await page.getByTitle("导入预设").click();
  await expect(checkbox(page, "web")).toBeChecked();
  await expect(checkbox(page, "sqlite")).toBeChecked();
  await expect(checkbox(page, "chem")).toBeChecked();

  // 手动取消 sqlite 与 chem，仅保留 web 发起会话
  await checkbox(page, "sqlite").uncheck();
  await checkbox(page, "chem").uncheck();
  await expect(checkbox(page, "web")).toBeChecked();
  await expect(checkbox(page, "sqlite")).not.toBeChecked();

  await composer(page).fill("[mcp] 测试 MCP 工具调用与通用扳手卡片");
  await sendButton(page).click();
  await expect(page).toHaveURL(/#session\//);

  await expect(page.locator("main")).toContainText("MCP 工具调用与异常兜底均已完成。", {
    timeout: 20_000,
  });

  // 3. 验证落盘 meta.json：tools 与 mcp 正交分家，冻结 tool_schemas 包含 web__*
  const sid = sessionId(page);
  const meta = readMeta(sid);
  expect(meta.tools).toEqual(["read", "write", "edit", "shell", "subagent", "skill"]);
  expect(meta.mcp).toEqual(["web"]);
  const schemaNames = meta.tool_schemas.map((s: { function: { name: string } }) => s.function.name);
  expect(schemaNames).toContain("web__web_search");
  expect(schemaNames).toContain("web__web_fail");

  // 4. 验证正常 MCP 工具卡片：通用扳手图标 + <server>__<tool> 名称 + .env ${VAR} 展开结果 + 零密钥泄露
  const okCard = page.locator('details.message-detail[data-call-id="call_mcp_ok"]');
  await expect(okCard).toBeVisible();
  await expect(okCard).toHaveAttribute("data-status", "completed");
  const okSummary = okCard.locator("summary");
  await expect(okSummary).toHaveAttribute("data-icon", "external");
  await expect(okSummary.locator("[data-tool-status]")).toHaveText("已调用 web__web_search");
  await expect(okSummary.locator("[data-tool-target]")).toHaveText("agentskills");
  await okSummary.click();
  await expect(okCard.locator("[data-tool-name]")).toHaveText("web__web_search");
  await expect(okCard.locator("[data-tool-args]")).toContainText('"query": "agentskills"');
  await expect(okCard.locator("[data-tool-output]")).toContainText(
    "SEARCH_OK:agentskills | token=tvly-e2e-secret-99 | leaked_or=False"
  );

  // 5. 验证失败 MCP 工具卡片：标红 failed + 错误信息
  const errCard = page.locator('details.message-detail[data-call-id="call_mcp_err"]');
  await expect(errCard).toBeVisible();
  await expect(errCard).toHaveAttribute("data-status", "failed");
  const errSummary = errCard.locator("summary");
  await expect(errSummary).toHaveAttribute("data-icon", "failed");
  await expect(errSummary.locator("[data-tool-status]")).toHaveText("调用 web__web_fail 失败");
  await expect(errSummary.locator("[data-tool-target]")).toHaveText("上游限流");
  await errSummary.click();
  await expect(errCard.locator("[data-tool-output]")).toContainText("错误：RuntimeError: 业务拒绝: 上游限流");

  // 6. 切到已创建会话设置页：回显 mcp 勾选态，修改为 sqlite 并保存，验证落盘同步更新
  await page.getByTitle("当前对话设置").click();
  await expect(checkbox(page, "web")).toBeChecked();
  await expect(checkbox(page, "sqlite")).not.toBeChecked();
  await page.getByTitle("编辑").click();
  await checkbox(page, "web").uncheck();
  await checkbox(page, "sqlite").check();
  await page.getByTitle("确认").click();
  await expect(page.getByTitle("编辑")).toBeVisible();

  const updatedMeta = readMeta(sid);
  expect(updatedMeta.mcp).toEqual(["sqlite"]);
  const updatedSchemaNames = updatedMeta.tool_schemas.map(
    (s: { function: { name: string } }) => s.function.name
  );
  expect(updatedSchemaNames).not.toContain("web__web_search");
  expect(updatedSchemaNames).toContain("sqlite__op_1");
});
