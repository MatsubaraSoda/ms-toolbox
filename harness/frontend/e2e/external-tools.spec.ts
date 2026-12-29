/** M1 外部原生工具 E2E 验收：tools_dir 发现、前端勾选区、通用扳手卡片与异常兜底 */
import { expect, test, type Page } from "@playwright/test";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { startHarness, type Harness } from "./harness";

const E2E_DIR = path.dirname(fileURLToPath(import.meta.url));
const SHOT_DIR = path.resolve(E2E_DIR, "../../../tmp/e2e-screenshots");

let harness: Harness;
let toolsDir: string;
let problems: string[] = [];

test.use({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 });
test.setTimeout(60_000);

test.beforeAll(async () => {
  test.setTimeout(150_000);
  fs.mkdirSync(SHOT_DIR, { recursive: true });
  toolsDir = fs.mkdtempSync(path.join(os.tmpdir(), "msh-e2e-ext-tools-"));
  const pkgDir = path.join(toolsDir, "demo_ext");
  fs.mkdirSync(pkgDir, { recursive: true });
  fs.writeFileSync(
    path.join(pkgDir, "helper.py"),
    'def fmt(k: str) -> str:\n    return f"LOOKUP_OK:{k}"\n',
    "utf-8"
  );
  fs.writeFileSync(
    path.join(pkgDir, "__init__.py"),
    [
      "from .helper import fmt",
      "",
      "def ext_lookup(keyword: str) -> str:",
      '    """按关键字检索外部示例词条。',
      "",
      "    Args:",
      "        keyword (str): 检索关键字。",
      '    """',
      "    return fmt(keyword)",
      "",
      "def ext_boom(reason: str) -> str:",
      '    """模拟外部工具抛出运行时异常。',
      "",
      "    Args:",
      "        reason (str): 失败原因。",
      '    """',
      "    raise RuntimeError(reason)",
      "",
      "TOOLS = [ext_lookup, ext_boom]",
      "",
    ].join("\n"),
    "utf-8"
  );

  harness = await startHarness({ toolsDir });
});

test.afterAll(() => {
  harness?.stop();
  if (toolsDir) fs.rmSync(toolsDir, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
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

test("外部工具勾选区、合入 config.tools、通用扳手卡片与异常兜底", async ({ page }) => {
  await page.goto(`${harness.url}/#draft`);
  await expect(field(page, "model")).toHaveValue("test/mock-model");

  // 1. external_tools 勾选区可见、无顶部分割线且展示 description tooltip
  const extSection = page.locator("[data-external-tools-section]");
  await expect(extSection).toBeVisible();
  await expect(extSection.getByText("external_tools", { exact: true })).toBeVisible();
  await expect(extSection).not.toHaveClass(/border-t/);
  await expect(extSection).toHaveCSS("border-top-width", "0px");
  await expect(extSection.locator('label[data-external-tool="ext_lookup"]')).toHaveAttribute(
    "title",
    "按关键字检索外部示例词条"
  );
  await expect(extSection.locator('label[data-external-tool="ext_boom"]')).toHaveAttribute(
    "title",
    "模拟外部工具抛出运行时异常"
  );

  // 2. 勾选外部工具，与内置工具合并进同一个 tools 数组
  await checkbox(page, "ext_lookup").check();
  await checkbox(page, "ext_boom").check();
  await expect(checkbox(page, "ext_lookup")).toBeChecked();
  await expect(checkbox(page, "ext_boom")).toBeChecked();
  await page.screenshot({ path: path.join(SHOT_DIR, "m1_ext_settings.png") });

  await composer(page).fill("[ext] 测试外部工具与通用扳手卡片");
  await sendButton(page).click();
  await expect(page).toHaveURL(/#session\//);

  // 等待会话完成最终输出
  await expect(page.locator("main")).toContainText("外部工具调用与异常兜底均已完成。", {
    timeout: 20_000,
  });

  // 验证落盘 meta.json 同时合入 tools 与冻结 tool_schemas
  const sid = sessionId(page);
  const meta = readMeta(sid);
  expect(meta.tools).toEqual(expect.arrayContaining(["read", "shell", "subagent", "ext_lookup", "ext_boom"]));
  expect(meta.tool_schemas.map((s: { function: { name: string } }) => s.function.name)).toEqual(meta.tools);

  // 3. 验证正常外部工具卡片：通用扳手图标（data-icon="external"）+ 工具函数名 + 通用紧凑入参摘要
  const okCard = page.locator('details.message-detail[data-call-id="call_ext_ok"]');
  await expect(okCard).toBeVisible();
  await expect(okCard).toHaveAttribute("data-status", "completed");
  const okSummary = okCard.locator("summary");
  await expect(okSummary).toHaveAttribute("data-icon", "external");
  await expect(okSummary.locator("svg").first()).toBeVisible();
  await expect(okSummary.locator("[data-tool-status]")).toHaveText("已调用 ext_lookup");
  await expect(okSummary.locator("[data-tool-target]")).toHaveText("agentskills");

  // 展开卡片验证完整参数与返回值
  await okSummary.click();
  await expect(okCard.locator("[data-tool-name]")).toHaveText("ext_lookup");
  await expect(okCard.locator("[data-tool-args]")).toContainText('"keyword": "agentskills"');
  await expect(okCard.locator("[data-tool-output]")).toContainText("LOOKUP_OK:agentskills");

  // 4. 验证异常外部工具卡片：标红 failed + 工具函数名 + 通用入参摘要 + 展开看到错误文本
  const errCard = page.locator('details.message-detail[data-call-id="call_ext_err"]');
  await expect(errCard).toBeVisible();
  await expect(errCard).toHaveAttribute("data-status", "failed");
  const errSummary = errCard.locator("summary");
  await expect(errSummary).toHaveAttribute("data-icon", "failed");
  await expect(errSummary.locator("[data-tool-status]")).toHaveText("调用 ext_boom 失败");
  await expect(errSummary.locator("[data-tool-target]")).toHaveText("上游限流");
  await errSummary.click();
  await expect(errCard.locator("[data-tool-output]")).toContainText("错误：RuntimeError: 上游限流");
  await page.screenshot({ path: path.join(SHOT_DIR, "m1_ext_cards.png") });

  // 5. 切到已创建会话设置页：外部工具勾选状态正确回显，取消勾选并保存后落盘更新
  await page.getByTitle("当前对话设置").click();
  await expect(checkbox(page, "ext_lookup")).toBeChecked();
  await expect(checkbox(page, "ext_boom")).toBeChecked();
  await page.getByTitle("编辑").click();
  await checkbox(page, "ext_boom").uncheck();
  await page.getByTitle("确认").click();
  await expect(page.getByTitle("编辑")).toBeVisible();
  expect(readMeta(sid).tools).not.toContain("ext_boom");
  expect(readMeta(sid).tools).toContain("ext_lookup");
});
