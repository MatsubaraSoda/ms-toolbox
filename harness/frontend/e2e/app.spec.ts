/** 假 LLM + 真 msh 后端 + 真浏览器的全场景验收 */
import { expect, test, type Locator, type Page } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import { SCREENSHOT_DIR, startHarness, type Harness } from "./harness";

let harness: Harness;
let problems: string[] = [];

test.use({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 });
test.setTimeout(60_000);

test.beforeAll(async () => {
  test.setTimeout(150_000);
  fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
  // 常规全场景验收关闭自动交接，避免 [ctx:82]/[ctx:95] 圆环测试触发交接；自动交接见 handoff.spec.ts
  harness = await startHarness({ handoffTokens: 0 });
});
test.afterAll(() => harness?.stop());

// 任何脚本异常、控制台报错或资源 4xx/5xx 都视为失败
test.beforeEach(({ page }) => {
  problems = [];
  page.on("pageerror", (error) => problems.push(String(error)));
  page.on("console", (message) => {
    if (message.type() === "error") problems.push(message.text());
  });
  page.on("response", (response) => {
    // favicon 缺失不算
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
const stopButton = (page: Page) => page.getByTitle("停止", { exact: true });
const main = (page: Page) => page.locator("main");
const queued = (page: Page) => page.locator("li", { hasText: "排队中" });
const sidebarItems = (page: Page) => page.locator("aside li");
const activeItem = (page: Page) => page.locator("aside li[data-active]");
const userBubbles = (page: Page) => main(page).locator("section div.rounded-2xl.bg-sidebar");

async function release(gate: string): Promise<void> {
  await fetch(`${harness.llm}/control/release?name=${gate}`, { method: "POST" });
}

async function llmRequests(): Promise<{ messages: { role: string; content: unknown }[] }[]> {
  return (await fetch(`${harness.llm}/control/requests`)).json();
}

async function openDraft(page: Page): Promise<void> {
  await page.goto(`${harness.url}/#draft`);
  await expect(page.getByLabel("model", { exact: true })).toHaveValue("test/mock-model");
}

async function send(page: Page, text: string): Promise<void> {
  await composer(page).fill(text);
  await sendButton(page).click();
}

async function newChat(page: Page, text: string): Promise<string> {
  await openDraft(page);
  await send(page, text);
  await expect(page).toHaveURL(/#session\//);
  return decodeURIComponent(page.url().split("#session/")[1]);
}

async function rename(page: Page, title: string): Promise<void> {
  await expect(stopButton(page)).toBeHidden();
  await activeItem(page).getByTitle("更多操作").click();
  page.once("dialog", (dialog) => void dialog.accept(title));
  await page.getByRole("button", { name: "重命名" }).click();
  await expect(activeItem(page)).toContainText(title);
}

/** 整页不得出现横向滚动或内容撑破主区域 */
async function expectNoOverflow(page: Page): Promise<void> {
  const overflow = await page.evaluate(() =>
    [document.documentElement, document.querySelector("main > div")!].map((e) => e.scrollWidth - e.clientWidth)
  );
  expect(overflow).toEqual([0, 0]);
}

async function shot(page: Page, name: string): Promise<void> {
  await page.mouse.move(0, 0);
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, `${name}.png`), animations: "disabled" });
}

test("新建并流式回复：思考、工具、代码高亮与公式", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 1200 });
  await newChat(page, "[showcase] 读取 notes.txt，并用代码和公式总结");

  await expect(main(page).getByRole("cell", { name: "前端" })).toBeVisible();
  await expect(stopButton(page)).toBeHidden();
  await expect(main(page).locator("code.language-python .hljs-keyword").first()).toBeVisible();
  await expect(main(page).locator("mjx-container")).toHaveCount(3);
  await expect(main(page).locator("mjx-merror")).toHaveCount(0);
  await expectNoOverflow(page);

  await rename(page, "渲染综合展示");
  await main(page).getByText(/已思考/).click();
  await main(page).getByText("已读取文件").click();
  await expect(main(page).getByText("验收目标：思考块")).toBeVisible();
  await main(page).locator(":scope > div").first().evaluate((e) => (e.scrollTop = 0));
  await shot(page, "01-conversation");
  await main(page).locator(".math-block").screenshot({ path: path.join(SCREENSHOT_DIR, "08-formula.png") });
});

test("Markdown / 公式 / 溢出样例回放", async ({ page }) => {
  await newChat(page, "[math] 回放公式样例");
  await expect(main(page).getByRole("heading", { name: "沉淀与气体符号" })).toBeVisible();
  await expect(stopButton(page)).toBeHidden();
  await expect.poll(() => main(page).locator("mjx-container").count()).toBeGreaterThan(15);
  await expect(main(page).locator("mjx-merror")).toHaveCount(0);
  await expectNoOverflow(page);
  await main(page).getByRole("heading", { name: /有机化学/ }).evaluate((e) => e.scrollIntoView());
  await shot(page, "04-chemistry");

  await send(page, "[overflow] 回放溢出样例");
  await expect(main(page).getByRole("heading", { name: /美元符号/ })).toBeVisible();
  await expect(stopButton(page)).toBeHidden();
  await expectNoOverflow(page);
  await main(page).getByRole("heading", { name: /超长单行代码/ }).evaluate((e) => e.scrollIntoView());
  await expect(main(page).locator("mjx-container").last()).toBeVisible();
  // 表格内的标识符不得从中间折断
  for (const word of ["loader.paths.fonts", "options.enableMenu", "boolean"]) {
    const code = main(page).locator("td code", { hasText: word }).first();
    expect(await code.evaluate((e) => e.getClientRects().length)).toBe(1);
  }
  await shot(page, "05-overflow");

  await send(page, "[markdown] 回放 Markdown 样例");
  await expect(main(page).locator("code.language-pwsh")).toBeVisible();
  await expect(stopButton(page)).toBeHidden();
  await expectNoOverflow(page);
});

test("工具块 running → completed", async ({ page }) => {
  await newChat(page, "[tool] 跑一条命令");
  await expect(main(page).getByText("正在运行命令")).toBeVisible();
  await expect(main(page).getByText("等待输出…")).toBeVisible();
  await expect(main(page).getByText("已运行命令")).toBeVisible({ timeout: 20_000 });
  await expect(main(page).getByText("命令执行完毕。")).toBeVisible();
  await expect(main(page).locator("pre", { hasText: /^exit_code: 0\s+output:\s+e2e-tool-done/ })).toHaveCount(1);
});

test("运行中不锁 Composer：排队、撤回、消费", async ({ page }) => {
  await newChat(page, "[slow:queue] 长任务");
  await expect(main(page).getByText("半截回复开头（queue）")).toBeVisible();
  await expect(composer(page)).toBeEditable();
  await expect(page.locator('aside [aria-label="运行中"]')).toBeVisible();

  await send(page, "排队消息甲");
  await send(page, "排队消息乙");
  await expect(queued(page)).toHaveCount(2);
  await expect(composer(page)).toHaveValue("");

  await queued(page).filter({ hasText: "排队消息甲" }).getByRole("button", { name: "撤回" }).click();
  await expect(queued(page)).toHaveCount(1);
  await expect(composer(page)).toHaveValue("排队消息甲");

  // 运行中设置锁定
  await page.getByTitle("当前对话设置").click();
  await expect(page.getByTitle("会话运行中，暂不可修改设置")).toBeDisabled();
  await page.getByTitle("当前对话内容").click();

  await release("queue");
  await expect(main(page).getByText("已处理：排队消息乙")).toBeVisible();
  await expect(queued(page)).toHaveCount(0);
  await expect(userBubbles(page)).toHaveText(["[slow:queue] 长任务", "排队消息乙"]);
  await expect(composer(page)).toHaveValue("排队消息甲");
});

test("排队条挤压消息区后仍贴底跟随", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 420 });
  await newChat(page, "[math] 先垫高内容");
  await expect(main(page).getByRole("heading", { name: "沉淀与气体符号" })).toBeVisible();
  await expect(stopButton(page)).toBeHidden();
  await send(page, "[slow:pin] 长任务");
  await expect(main(page).getByText("半截回复开头（pin）")).toBeInViewport();
  for (const text of ["一", "二", "三"]) await send(page, text);
  await expect(queued(page)).toHaveCount(3);
  await expect(main(page).getByText("半截回复开头（pin）")).toBeInViewport();
  await release("pin");
  await expect(main(page).getByText("已处理：一；二；三")).toBeInViewport();
});

test("中途刷新恢复半截流", async ({ page }) => {
  await newChat(page, "[slow:reload] 刷新测试");
  await expect(main(page).getByText("半截回复开头（reload）")).toBeVisible();
  await page.reload();
  await expect(main(page).getByText("半截回复开头（reload）")).toBeVisible();
  await expect(stopButton(page)).toBeVisible();
  await release("reload");
  await expect(main(page).getByText("半截回复开头（reload），收尾完成。")).toHaveCount(1);
  await expect(main(page).getByText("半截回复开头")).toHaveCount(1);
});

test("停止与继续、失败重试", async ({ page }) => {
  await newChat(page, "[slow:stop] 停止测试");
  await expect(main(page).getByText("半截回复开头（stop）")).toBeVisible();
  await stopButton(page).click();
  await expect(main(page).getByText("已停止")).toBeVisible();
  await expect(stopButton(page)).toBeHidden();

  await release("stop");
  await main(page).getByRole("button", { name: "继续执行" }).click();
  await expect(main(page).getByText("收尾完成。")).toBeVisible();
  await expect(main(page).getByText("已停止")).toHaveCount(0);

  await send(page, "[fail] 重试测试");
  await expect(main(page).getByText("请求失败")).toBeVisible();
  await main(page).getByRole("button", { name: "重试" }).click();
  await expect(main(page).getByText("已处理：[fail] 重试测试")).toBeVisible();
});

test("工具执行完后显示等待响应；断流自动重试且半截内容清零", async ({ page }) => {
  await newChat(page, "[recover] 读取后总结");
  const hint = main(page).locator("[data-waiting]");
  await expect(main(page).getByText("已读取文件")).toBeVisible();
  await expect(hint).toHaveText("等待响应…");
  await shot(page, "20-waiting-after-tool");

  await release("recover1");
  await expect(main(page).getByText("残缺的半截结论")).toBeVisible();
  await expect(hint).toHaveCount(0);

  await release("recover2");
  await expect(hint).toHaveText("网络波动，正在自动重试 (1/3)…");
  await expect(main(page).getByText("残缺的半截结论")).toHaveCount(0);
  await shot(page, "21-retrying");
  // 刷新后仍能拿到重试状态
  await page.reload();
  await expect(hint).toHaveText("网络波动，正在自动重试 (1/3)…");

  await release("recover3");
  await expect(main(page).getByText("重试后的完整结论。")).toBeVisible();
  await expect(stopButton(page)).toBeHidden();
  await expect(hint).toHaveCount(0);
  await expect(main(page).getByText("已读取文件")).toHaveCount(1);
  await expect(main(page).getByText("请求失败")).toHaveCount(0);
});

test("自动重试耗尽后落入错误面板", async ({ page }) => {
  await newChat(page, "[exhaust] 上游一直故障");
  const hint = main(page).locator("[data-waiting]");
  for (const attempt of [1, 2, 3]) {
    await expect(hint).toHaveText(`网络波动，正在自动重试 (${attempt}/3)…`, { timeout: 20_000 });
  }
  await expect(main(page).getByText("请求失败")).toBeVisible({ timeout: 20_000 });
  await expect(main(page).getByRole("button", { name: "重试" })).toBeVisible();
  await expect(hint).toHaveCount(0);
});

test("回溯同时截断 UI 轨与协议轨", async ({ page }) => {
  const id = await newChat(page, "第一轮问题");
  await expect(main(page).getByText("已处理：第一轮问题")).toBeVisible();
  await send(page, "第二轮待丢弃");
  await expect(main(page).getByText("已处理：第二轮待丢弃")).toBeVisible();
  await expect(stopButton(page)).toBeHidden();

  await userBubbles(page).nth(1).hover();
  await main(page).getByTitle("回溯到此处").nth(1).click();
  await page.getByRole("button", { name: "确认回溯" }).filter({ visible: true }).click();
  await expect(main(page).getByText("已处理：第二轮待丢弃")).toHaveCount(0);
  await expect(composer(page)).toHaveValue("第二轮待丢弃");

  const read = (name: string) => fs.readFileSync(path.join(harness.home, "sessions", id, name), "utf-8");
  expect(read("ui_messages.json")).not.toContain("第二轮");
  expect(read("api_messages.json")).not.toContain("第二轮");

  await send(page, "改写后的问题");
  await expect(main(page).getByText("已处理：改写后的问题")).toBeVisible();
  const last = JSON.stringify((await llmRequests()).at(-1));
  expect(last).toContain("第一轮问题");
  expect(last).not.toContain("第二轮");
});

test("图片附件：统一矩形卡片上传、回显与受控访问", async ({ page }) => {
  await openDraft(page);
  const png = await page.screenshot({ clip: { x: 0, y: 0, width: 260, height: 90 }, scale: "css" });
  await page.locator('input[type="file"]').setInputFiles({ name: "clip.png", mimeType: "image/png", buffer: png });
  const draftCard = page.locator("[data-draft-file]");
  await expect(draftCard).toHaveCount(1);
  await expect(draftCard.locator("[data-file-badge]")).toHaveText("PNG");
  await expect(draftCard).toContainText("clip.png");
  await expect(page.getByTitle("移除 clip.png")).toBeVisible();
  await send(page, "看看这张图");
  const card = main(page).locator('[data-user-asset][title="clip.png"]');
  await expect(card).toBeVisible();
  await expect(card).toHaveAttribute("target", "_blank");
  await expect(card.locator("[data-file-badge]")).toHaveText("PNG");
  await expect(main(page).locator("img")).toHaveCount(0);
  const href = await card.getAttribute("href");
  expect(href).toMatch(/^\/sessions\/.+\/assets\/.+\.png$/);
  const res = await page.request.get(`${harness.url}${href}`);
  expect(res.status()).toBe(200);
  expect(res.headers()["content-type"]).toBe("image/png");
  expect((await res.body()).subarray(0, 8)).toEqual(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]));
  const sid = sessionId(page);
  const forbidden = await page.request.get(`${harness.url}/sessions/${encodeURIComponent(sid)}/meta.json`);
  expect(forbidden.status()).toBe(403);
});

test("后台 Subagent：指示灯、通知唤醒与跳转", async ({ page }) => {
  await newChat(page, "[bg] 后台调研缓存命中率");
  await expect(main(page).getByText("后台任务已派出")).toBeVisible();
  // 主会话已空闲，子会话仍在运行
  await expect(stopButton(page)).toBeHidden();
  const child = sidebarItems(page).filter({ hasText: "后台调研员" });
  await expect(child.getByRole("img", { name: "运行中" })).toBeVisible();
  await expect(activeItem(page).getByRole("img", { name: "运行中" })).toHaveCount(0);
  await rename(page, "后台委派演示");

  await release("child");
  await expect(main(page).getByText("后台任务通知")).toBeVisible();
  await expect(main(page).getByText("已收到后台子会话的结论")).toBeVisible();
  await expect(page.locator('aside [aria-label="运行中"]')).toHaveCount(0);
  await expect(main(page)).not.toContainText("<subagent_notification session_id=");
  await expect(main(page)).not.toContainText("[系统自动投递的后台子会话状态通知]");

  // 截图：通知卡片 + 排队条 + 运行指示灯同屏
  await send(page, "[slow:shot] 继续深挖尾延迟");
  await expect(main(page).getByText("半截回复开头（shot）")).toBeVisible();
  await send(page, "顺便对比一下上周的数据");
  await send(page, "再把结论整理成一张表格，这条消息故意写得很长，用来检查排队条在超长文本下是否能够正确截断而不是换行撑高或者把撤回按钮挤出可视区域");
  await expect(queued(page)).toHaveCount(2);
  await main(page).locator("details > summary", { hasText: "子会话进行中" }).click();
  await expectNoOverflow(page);
  await main(page).getByText("半截回复开头（shot）").evaluate((e) => e.scrollIntoView({ block: "end" }));
  await shot(page, "02-notification-queue");
  await release("shot");
  await expect(queued(page)).toHaveCount(0);
  await expect(stopButton(page)).toBeHidden();

  // 子会话改名后，工具块与通知卡片原地显示新标题
  const toolSummary = main(page).locator("summary", { hasText: "已启动后台子任务" });
  await expect(toolSummary).toContainText("后台调研员");
  await child.getByTitle("更多操作").click();
  page.once("dialog", (dialog) => void dialog.accept("调研员改名"));
  await page.getByRole("button", { name: "重命名" }).click();
  await expect(toolSummary).toContainText("调研员改名");
  const card = main(page).locator("div.rounded-xl", { hasText: "后台任务通知" });
  await expect(card).toContainText("调研员改名");

  // 工具块按钮只跳转，不切换折叠
  await toolSummary.getByRole("button", { name: "查看子会话" }).click();
  await expect(activeItem(page)).toContainText("调研员改名");
  await page.goBack();
  await expect(activeItem(page)).toContainText("后台委派演示");
  await expect(toolSummary.locator("xpath=..")).not.toHaveAttribute("open");

  await card.getByRole("button", { name: "查看子会话" }).click();
  await expect(activeItem(page)).toContainText("调研员改名");
  await expect(main(page).getByText("调研结论：缓存命中率提升到 93%。")).toBeVisible();
});

test("会话管理：复制、改名、删除", async ({ page }) => {
  await newChat(page, "管理测试会话");
  await expect(main(page).getByText("已处理：管理测试会话")).toBeVisible();
  await rename(page, "待复制的对话");

  await activeItem(page).getByTitle("更多操作").click();
  await expect(page.getByRole("button", { name: "删除" })).toBeInViewport();
  await shot(page, "06-menu");
  await page.getByRole("button", { name: "复制", exact: true }).filter({ visible: true, hasText: "复制" }).click();
  await expect(activeItem(page)).toContainText("待复制的对话 (1)");
  await expect(main(page).getByText("已处理：管理测试会话")).toBeVisible();

  await activeItem(page).getByTitle("更多操作").click();
  page.once("dialog", (dialog) => void dialog.accept());
  await page.getByRole("button", { name: "删除" }).click();
  await expect(page).toHaveURL(/#draft/);
  await expect(sidebarItems(page).filter({ hasText: "待复制的对话 (1)" })).toHaveCount(0);
  await expect(sidebarItems(page).filter({ hasText: "待复制的对话" })).toHaveCount(1);
});

const combo = (page: Page, name: "agent" | "effort") => page.getByRole("combobox", { name, exact: true });
const option = (page: Page, name: string) => page.getByRole("option", { name, exact: true });
const field = (page: Page, name: string) => page.getByLabel(name, { exact: true });
const checkbox = (page: Page, name: string) => page.getByRole("checkbox", { name, exact: true });
const headerTitle = (page: Page) => page.locator("main > header span");
const view = (page: Page) => page.locator("main > div").first();
const readMeta = (id: string) =>
  JSON.parse(fs.readFileSync(path.join(harness.home, "sessions", id, "meta.json"), "utf-8"));
const sessionId = (page: Page) => decodeURIComponent(page.url().split("#session/")[1]);

/** 同一行内控件的顶边与高度一致 */
async function expectAligned(...locators: Locator[]): Promise<void> {
  const boxes = await Promise.all(locators.map(async (locator) => (await locator.boundingBox())!));
  for (const box of boxes) {
    expect(Math.abs(box.y - boxes[0].y)).toBeLessThan(0.5);
    expect(box.height).toBe(boxes[0].height);
  }
}

test("#draft：标题、工具、自定义下拉与 Enter 发送", async ({ page }) => {
  await openDraft(page);
  await field(page, "title").fill("收官验收对话");
  await checkbox(page, "skill").check();
  await checkbox(page, "read").uncheck();

  await expectAligned(field(page, "title"), combo(page, "agent"), page.getByTitle("导入预设"));
  await expectAligned(field(page, "model"), field(page, "provider"), combo(page, "effort"));
  // 一屏看全
  expect(await view(page).evaluate((e) => e.scrollHeight - e.clientHeight)).toBe(0);
  await shot(page, "11-draft-settings");

  // 鼠标选择：新建默认 medium，仅展示 7 档 OpenRouter 思考强度（无 default）
  await expect(combo(page, "effort")).toHaveText("medium");
  await combo(page, "effort").click();
  await expect(page.getByRole("option")).toHaveCount(7);
  await expect(option(page, "default")).toHaveCount(0);
  await expect(option(page, "medium")).toHaveAttribute("aria-selected", "true");
  await expect(option(page, "none")).toBeInViewport();
  // 全部档位无需滚动即可见
  expect(await page.getByRole("listbox").evaluate((e) => e.scrollHeight - e.clientHeight)).toBe(0);
  await shot(page, "12-effort-open");
  await option(page, "high").click();
  await expect(page.getByRole("listbox")).toBeHidden();
  await expect(combo(page, "effort")).toHaveText("high");

  // 再点按钮收起、点击外部收起
  await combo(page, "effort").click();
  await combo(page, "effort").click();
  await expect(page.getByRole("listbox")).toBeHidden();
  await combo(page, "effort").click();
  await field(page, "system_prompt").click();
  await expect(page.getByRole("listbox")).toBeHidden();

  // 键盘：打开、移动、选择、Escape、Space
  await combo(page, "effort").focus();
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  await expect(combo(page, "effort")).toHaveText("medium");
  await page.keyboard.press("Space");
  await expect(page.getByRole("listbox")).toBeVisible();
  await page.keyboard.press("ArrowUp");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("listbox")).toBeHidden();
  await expect(combo(page, "effort")).toHaveText("medium");
  await page.keyboard.press("Enter");
  await page.keyboard.press("ArrowUp");
  await page.keyboard.press("Space");
  await expect(page.getByRole("listbox")).toBeHidden();
  await expect(combo(page, "effort")).toHaveText("high");

  await combo(page, "agent").click();
  await shot(page, "13-agent-open");
  await option(page, "精简预设").click();
  // 仅选中不导入
  await expect(checkbox(page, "write")).not.toBeChecked();

  // 切走再切回，草稿标题与设置保留
  await sidebarItems(page).first().locator("button").first().click();
  await expect(page).toHaveURL(/#session/);
  await page.getByRole("button", { name: "新建对话" }).click();
  await expect(field(page, "title")).toHaveValue("收官验收对话");
  await expect(combo(page, "effort")).toHaveText("high");
  await expect(checkbox(page, "skill")).toBeChecked();

  await composer(page).fill("带标题的首条消息");
  await composer(page).press("Enter");
  await expect(main(page).getByText("已处理：带标题的首条消息")).toBeVisible();
  await expect(activeItem(page)).toContainText("收官验收对话");
  await expect(headerTitle(page)).toHaveText("收官验收对话");
  const meta = readMeta(sessionId(page));
  expect(meta).toMatchObject({ title: "收官验收对话", effort: "high", baseline_effort: "high" });
  expect([...meta.tools].sort()).toEqual(["shell", "skill", "subagent"]);

  // 正常 7 档会话编辑态仅展示 7 个档位（无 default），且可自由切档
  await page.getByTitle("当前对话设置").click();
  await page.getByTitle("编辑").click();
  await expect(combo(page, "effort")).toBeEnabled();
  await combo(page, "effort").click();
  await expect(page.getByRole("option")).toHaveCount(7);
  await expect(option(page, "default")).toHaveCount(0);
  await page.keyboard.press("Escape");

  await page.getByRole("button", { name: "新建对话" }).click();
  await expect(field(page, "title")).toHaveValue("");
  await expect(combo(page, "effort")).toHaveText("medium");
});

test("设置面板：改标题、预设局部覆盖、工具勾选与保存", async ({ page }) => {
  await openDraft(page);
  const workspace = field(page, "workspace_dir");
  await workspace.fill(path.join(harness.workspace, "missing"));
  await send(page, "目录不存在");
  await expect(main(page).getByRole("alert")).toHaveText("文件夹不存在");
  await expect(composer(page)).toHaveValue("目录不存在");
  await workspace.fill(harness.workspace);
  await sendButton(page).click();
  await expect(main(page).getByText("已处理：目录不存在")).toBeVisible();
  await expect(stopButton(page)).toBeHidden();
  const id = sessionId(page);

  await page.getByTitle("当前对话设置").click();
  const model = field(page, "model");
  const title = field(page, "title");
  await expect(title).toHaveValue(readMeta(id).title);
  for (const control of [title, model, combo(page, "agent"), combo(page, "effort")]) {
    await expect(control).toBeDisabled();
  }
  await shot(page, "14-settings-locked");
  await page.getByTitle("编辑").click();
  // 新建会话默认 baseline_effort="medium"，编辑态允许在 7 档间切换
  await expect(combo(page, "effort")).toBeEnabled();
  await expect(combo(page, "effort")).toHaveText("medium");

  await expect(checkbox(page, "shell")).toBeChecked();
  await checkbox(page, "shell").uncheck();
  await expect(checkbox(page, "shell")).not.toBeChecked();
  await checkbox(page, "shell").check();
  await expect(checkbox(page, "shell")).toBeChecked();

  await title.fill("尚未保存的标题");
  await model.fill("test/sub-model");
  // 编辑中侧栏改名：同步到标题框（未改过时），不打断编辑
  await title.fill(readMeta(id).title);
  await rename(page, "侧栏改的名");
  await expect(title).toHaveValue("侧栏改的名");
  await expect(model).toHaveValue("test/sub-model");
  await expect(model).toBeEnabled();

  await title.fill("设置面板演示");
  await combo(page, "agent").click();
  await option(page, "精简预设").click();
  await page.getByTitle("导入预设").click();
  await expect(model).toHaveValue("test/sub-model"); // 预设未声明 model，保持原值
  await expect(title).toHaveValue("设置面板演示");
  await expect(workspace).toHaveValue(harness.workspace);
  await expect(checkbox(page, "write")).toBeChecked();
  await expect(checkbox(page, "shell")).not.toBeChecked();
  await expect(field(page, "system_prompt")).toHaveValue("你在精简模式下工作。");

  await page.getByTitle("确认").click();
  await expect(page.getByTitle("编辑")).toBeVisible();
  await expect(activeItem(page)).toContainText("设置面板演示");
  await expect(headerTitle(page)).toHaveText("设置面板演示");

  await page.reload();
  await expect(main(page).getByText("已处理：目录不存在")).toBeVisible();
  await page.getByTitle("当前对话设置").click();
  await expect(title).toHaveValue("设置面板演示");
  await expect(model).toHaveValue("test/sub-model");
  await expect(checkbox(page, "write")).toBeChecked();
  await expect(checkbox(page, "shell")).not.toBeChecked();
  await expectNoOverflow(page);
  await shot(page, "03-settings");

  // 历史旧存档（baseline_effort === ""）：只读显示 legacy 兼容状态、编辑态保持禁用且保存不篡改双空
  const legacyId = "20250101_000000_legacy00-0000-0000-0000-000000000099";
  const legacyDir = path.join(harness.home, "sessions", legacyId);
  fs.mkdirSync(legacyDir, { recursive: true });
  fs.writeFileSync(
    path.join(legacyDir, "meta.json"),
    JSON.stringify({
      id: legacyId,
      title: "历史旧存档会话",
      effort: "",
      baseline_effort: "",
      workspace_dir: harness.workspace,
      model: "test/mock-model",
      provider: "",
      tools: ["read"],
      system_prompt: "",
    }),
    "utf-8"
  );
  fs.writeFileSync(path.join(legacyDir, "ui_messages.json"), "[]", "utf-8");
  fs.writeFileSync(path.join(legacyDir, "api_messages.json"), "[]", "utf-8");

  await page.goto(`${harness.url}/#session/${encodeURIComponent(legacyId)}`);
  await page.getByTitle("当前对话设置").click();
  await expect(combo(page, "effort")).toHaveText("legacy / 未指定");
  await expect(combo(page, "effort")).toBeDisabled();
  await page.getByTitle("编辑").click();
  await expect(title).toBeEnabled();
  await expect(combo(page, "effort")).toBeDisabled();
  await expect(combo(page, "effort")).toHaveText("legacy / 未指定");
  await title.fill("历史旧存档已改名");
  await page.getByTitle("确认").click();
  await expect(page.getByTitle("编辑")).toBeVisible();
  expect(readMeta(legacyId)).toMatchObject({
    title: "历史旧存档已改名",
    effort: "",
    baseline_effort: "",
  });

  // 切回 #draft：不再残留 legacy 项，干净 7 档默认 medium
  await page.getByRole("button", { name: "新建对话" }).click();
  await expect(combo(page, "effort")).toHaveText("medium");
  await expect(combo(page, "effort")).toBeEnabled();
  await combo(page, "effort").click();
  await expect(page.getByRole("option")).toHaveCount(7);
  await page.keyboard.press("Escape");
});

test("左下角“应用目录”只发送 open_app_dir", async ({ page }) => {
  const sent: string[] = [];
  // 拦下请求：绝不让测试在真实桌面弹出资源管理器
  await page.routeWebSocket(/.*/, (ws) => {
    const server = ws.connectToServer();
    ws.onMessage((data) => {
      const { type } = JSON.parse(String(data));
      sent.push(type);
      if (type !== "open_app_dir") server.send(data);
    });
  });
  await openDraft(page);
  const button = page.getByRole("button", { name: "应用目录" });
  await expect(button).toHaveAttribute("title", "在资源管理器中打开应用数据目录");
  await button.click();
  await expect.poll(() => sent.filter((type) => type === "open_app_dir")).toHaveLength(1);
});

test("首字到达前显示等待提示，首个块原位替换", async ({ page }) => {
  await newChat(page, "[wait:first] 排队中的请求");
  const hint = main(page).locator("[data-waiting]");
  await expect(hint).toHaveText("等待响应…");
  const before = (await hint.boundingBox())!;
  await shot(page, "15-waiting");
  // 刷新后仍在运行且无内容：提示仍在
  await page.reload();
  await expect(hint).toHaveCount(1);
  await release("first");
  await expect(main(page).getByText("已处理：[wait:first] 排队中的请求")).toBeVisible();
  await expect(hint).toHaveCount(0);
  // 等定稿节点替换掉流式节点后再量位置
  await expect(stopButton(page)).toBeHidden();
  const reply = (await main(page).getByText("已处理：").boundingBox())!;
  expect(Math.abs(reply.y - before.y)).toBeLessThan(6);

  // 停止时提示随中断块消失
  await send(page, "[wait:never] 停掉它");
  await expect(hint).toHaveCount(1);
  await stopButton(page).click();
  await expect(main(page).getByText("已停止")).toBeVisible();
  await expect(hint).toHaveCount(0);
  await release("never");
});

test("停留在设置页时到达的公式，返回消息页后完成排版", async ({ page }) => {
  await newChat(page, "[wait:offscreen] [math] 公式");
  await expect(main(page).locator("[data-waiting]")).toBeVisible();
  await page.getByTitle("当前对话设置").click();
  await release("offscreen");
  await expect(stopButton(page)).toBeHidden();
  await page.waitForTimeout(300);
  await page.getByTitle("当前对话内容").click();
  await expect.poll(() => main(page).locator("mjx-container").count()).toBeGreaterThan(15);
  await expect(main(page).locator("mjx-merror")).toHaveCount(0);
});

test("含多个附件卡片的长会话：切换进入与冷加载仍贴底", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 500 });
  await openDraft(page);
  const png = await page.screenshot({ clip: { x: 0, y: 0, width: 40, height: 40 }, scale: "css" });
  const attach = () =>
    page.locator('input[type="file"]').setInputFiles(
      [1, 2, 3].map((n) => ({ name: `shot${n}.png`, mimeType: "image/png", buffer: png }))
    );
  await attach();
  await send(page, "[math] 三张附件图");
  await expect(main(page).getByRole("heading", { name: "沉淀与气体符号" })).toBeVisible();
  await expect(stopButton(page)).toBeHidden();
  await attach();
  await send(page, "再来三张");
  await expect(main(page).getByText("已处理：再来三张")).toBeVisible();
  await expect(stopButton(page)).toBeHidden();
  const long = sessionId(page);
  const short = await newChat(page, "附件测试的短会话");
  await expect(main(page).getByText("已处理：附件测试的短会话")).toBeVisible();

  const gap = () => view(page).evaluate((e) => e.scrollHeight - e.scrollTop - e.clientHeight);
  const open = (id: string) => page.evaluate((hash) => (location.hash = hash), `#session/${encodeURIComponent(id)}`);
  const check = async () => {
    await expect(main(page).locator("[data-user-asset]")).toHaveCount(6);
    await expect.poll(() => main(page).locator("mjx-container").count()).toBeGreaterThan(15);
    await expect.poll(gap).toBeLessThan(2);
  };
  await open(long);
  await check();
  await open(short);
  await open(long);
  await check();
  // 冷加载
  await page.reload();
  await check();
});

test("消息流全貌：System Prompt、Markdown 气泡、失败工具与后台通知", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 1100 });
  // 不依赖其他用例放行过子会话闸门
  await release("child");
  await openDraft(page);
  await field(page, "title").fill("消息流总览");
  await send(page, "**验收清单** [dollar]\n\n- 检查 `shell` 退出码\n- 检查折叠条配色\n\n> 失败时默认收起");
  await expect(main(page).getByText("命令失败了。")).toBeVisible();
  await expect(stopButton(page)).toBeHidden();
  await send(page, "[bg] 后台调研缓存命中率");
  await expect(main(page).getByText("已收到后台子会话的结论")).toBeVisible();
  await expect(main(page).getByRole("button", { name: "查看子会话" })).toHaveCount(2);
  await send(page, "[wait:overview] 继续汇总");
  await expect(main(page).locator("[data-waiting]")).toBeVisible();
  await expectNoOverflow(page);
  await view(page).evaluate((e) => (e.scrollTop = 0));
  await shot(page, "16-flow-top");
  await view(page).evaluate((e) => (e.scrollTop = e.scrollHeight));
  await shot(page, "17-flow-bottom");
  await page.locator("[data-system-prompt] summary").click();
  await view(page).evaluate((e) => (e.scrollTop = 0));
  await shot(page, "18-system-prompt-open");
  await release("overview");
  await expect(stopButton(page)).toBeHidden();
});

test("窄屏布局不溢出", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`${harness.url}/#draft`);
  await expect(page.getByLabel("model", { exact: true })).toHaveValue("test/mock-model");
  await send(page, "[showcase] 窄屏渲染");
  await expect(main(page).getByRole("cell", { name: "前端" })).toBeVisible();
  await expect(main(page).locator("mjx-container")).toHaveCount(3);
  await expectNoOverflow(page);
  await shot(page, "07-narrow");
  await page.goto(`${harness.url}/#draft`);
  await expect(page.getByLabel("model", { exact: true })).toBeVisible();
  await expectNoOverflow(page);
  await shot(page, "19-narrow-draft");
});

test("新建对话：工具勾选与取消随首条消息提交", async ({ page }) => {
  await openDraft(page);
  const tool = (name: string) => page.getByRole("checkbox", { name, exact: true });
  await tool("skill").check();
  await expect(tool("skill")).toBeChecked();
  await tool("read").uncheck();
  await expect(tool("read")).not.toBeChecked();
  await tool("shell").uncheck();
  await expect(tool("shell")).not.toBeChecked();
  await tool("shell").check();
  await expect(tool("shell")).toBeChecked();

  await send(page, "勾选工具");
  await expect(main(page).getByText("已处理：勾选工具")).toBeVisible();
  const id = decodeURIComponent(page.url().split("#session/")[1]);
  const meta = fs.readFileSync(path.join(harness.home, "sessions", id, "meta.json"), "utf-8");
  expect([...JSON.parse(meta).tools].sort()).toEqual(["shell", "skill", "subagent"]);
});

test("Enter 发送、Shift+Enter 换行、输入法组字不发送；用户气泡渲染 Markdown", async ({ page }) => {
  await openDraft(page);
  await composer(page).fill("**加粗**");
  await composer(page).press("Shift+Enter");
  await composer(page).pressSequentially("第二行");
  await composer(page).dispatchEvent("keydown", { key: "Enter", isComposing: true });
  await composer(page).dispatchEvent("keydown", { key: "Enter", keyCode: 229 });
  await expect(composer(page)).toHaveValue("**加粗**\n第二行");
  await expect(userBubbles(page)).toHaveCount(0);

  await composer(page).press("Enter");
  await expect(composer(page)).toHaveValue("");
  const bubble = userBubbles(page).first();
  await expect(bubble.locator("strong")).toHaveText("加粗");
  await expect(bubble.locator("br")).toHaveCount(1);
  expect(await bubble.locator("p").evaluate((e) => getComputedStyle(e).marginBlock)).toBe("0px");
});

test("失败工具块默认折叠，MathJax 晚到也不排版标题里的 $", async ({ page }) => {
  await newChat(page, "[dollar] 跑一条会失败的命令");
  await expect(main(page).getByText("命令失败了。")).toBeVisible();
  // 扣住 MathJax 启动所需的扩展，让它在消息上屏之后才就绪
  let release!: () => void;
  const gate = new Promise<void>((resolve) => (release = resolve));
  await page.route("**/mathjax/**/mhchem.js", async (route) => {
    await gate;
    await route.continue();
  });
  await page.reload({ waitUntil: "commit" });
  const summary = main(page).locator("summary", { hasText: "运行命令失败" });
  await expect(summary).toBeVisible();
  await expect(summary.locator("xpath=..")).not.toHaveAttribute("open");
  release();
  await page.waitForFunction(() => Boolean((window as any).MathJax?.startup?.promise));
  await page.evaluate(() => (window as any).MathJax.startup.promise);
  await page.waitForTimeout(500);
  await expect(summary).toContainText(
    process.platform === "win32" ? '$env:E2E_HOME = "$PWD/tmp"' : 'E2E_HOME="$PWD/tmp"'
  );
  await expect(main(page).locator("mjx-container")).toHaveCount(0);
  await shot(page, "09-failed-tool");
});

test("System Prompt 卡片与切换会话贴底", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 600 });
  const long = await newChat(page, "[math] 长会话");
  await expect(stopButton(page)).toBeHidden();
  await expect(main(page).getByRole("heading", { name: "沉淀与气体符号" })).toBeVisible();
  const card = page.locator("[data-system-prompt]");
  await expect(card.locator("summary")).toContainText("你是端到端验收助手。");
  await expect(card).not.toHaveAttribute("open");
  await card.locator("summary").click();
  await expect(card.locator(".prose")).toHaveText("你是端到端验收助手。");
  await shot(page, "10-system-prompt");

  // 流式期间保持展开
  await send(page, "[slow:card] 继续");
  await expect(main(page).getByText("半截回复开头（card）")).toBeVisible();
  await expect(card).toHaveAttribute("open");
  await release("card");
  await expect(stopButton(page)).toBeHidden();

  const view = page.locator("main > div").first();
  const gap = () => view.evaluate((e) => e.scrollHeight - e.scrollTop - e.clientHeight);
  const atBottom = () => expect.poll(gap).toBeLessThan(2);
  const other = await newChat(page, "短会话");
  await expect(main(page).getByText("已处理：短会话")).toBeVisible();
  for (const id of [long, other, long]) {
    await page.evaluate((hash) => (location.hash = hash), `#session/${encodeURIComponent(id)}`);
    await atBottom();
  }
  // 冷加载（异步 session_loaded）与从设置页返回
  await page.reload();
  await atBottom();
  await expect(card).not.toHaveAttribute("open");
  await page.getByTitle("当前对话设置").click();
  await view.evaluate((e) => (e.scrollTop = 0));
  await page.getByTitle("当前对话内容").click();
  await atBottom();
});

const footers = (page: Page) => main(page).locator("[data-assistant-footer]");
const ring = (page: Page) => page.locator("[data-context-ring]");
const ringButton = (page: Page) => page.getByRole("button", { name: "上下文用量" });
const popover = (page: Page) => page.locator("[data-context-popover]");

/** 悬浮展开浮层后截图（通用 shot 会把鼠标移走） */
async function shotContext(page: Page, name: string): Promise<void> {
  await ringButton(page).hover();
  await expect(popover(page)).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, `${name}.png`), animations: "disabled" });
  // 浮层须完整落在视口内
  const box = (await popover(page).boundingBox())!;
  const { width, height } = page.viewportSize()!;
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(width);
  expect(box.y + box.height).toBeLessThanOrEqual(height);
}

async function rewindLast(page: Page): Promise<void> {
  await expect(stopButton(page)).toBeHidden();
  await userBubbles(page).last().hover();
  await main(page).getByTitle("回溯到此处").last().click();
  await page.getByRole("button", { name: "确认回溯" }).filter({ visible: true }).click();
}

test("用量：底栏多步累加、圆环阶梯着色与浮层、回溯回退", async ({ page }) => {
  await openDraft(page);
  await expect(ring(page)).toBeHidden();
  await send(page, "[showcase] 读取 notes.txt，并用代码和公式总结");
  await expect(main(page).getByRole("cell", { name: "前端" })).toBeVisible();
  await expect(stopButton(page)).toBeHidden();

  // 两步：底栏仅展示模型与 Provider（token 与花费统一收口至圆环浮层）
  const stats = footers(page).locator("[data-usage]");
  await expect(stats).toHaveText("test/mock-model (FakeProvider)");
  await expect(stats).toHaveAttribute("title", "输入 13,000 / 输出 800 / 缓存 8,000 / 思考 200 / 2 步");
  // 复制图标与正文左缘对齐、与统计文本垂直居中
  const icon = (await footers(page).locator("[data-copy-reply] svg").boundingBox())!;
  const label = (await stats.boundingBox())!;
  const heading = (await main(page).getByRole("heading", { name: "读取结果" }).boundingBox())!;
  expect(Math.abs(icon.x - heading.x)).toBeLessThan(1);
  expect(Math.abs(icon.y + icon.height / 2 - (label.y + label.height / 2))).toBeLessThan(2);

  // 上下文只取末步：13000 + 400
  await expect(ring(page)).toHaveAttribute("data-level", "normal");
  await expect(popover(page)).toBeHidden();
  await ringButton(page).hover();
  for (const text of ["6.7%", "13.4k / 200.0k", "输入上下文13.0k", "缓存命中8.0k", "最近输出400", "本会话累计花费$0.0064"]) {
    await expect(popover(page)).toContainText(text);
  }
  await shotContext(page, "22-context-normal");
  await page.mouse.move(0, 0);
  await expect(popover(page)).toBeHidden();
  // 键盘聚焦同样展开
  await ringButton(page).focus();
  await expect(popover(page)).toBeVisible();
  await ringButton(page).blur();

  await send(page, "[ctx:82] 接近上限");
  await expect(ring(page)).toHaveAttribute("data-level", "warning");
  await expect(stopButton(page)).toBeHidden();
  await expect(ring(page).locator("circle").nth(1)).toHaveClass("stroke-amber-500");
  await expect(footers(page)).toHaveCount(2);
  await ringButton(page).hover();
  await expect(popover(page)).toContainText("82.0%");
  await expect(popover(page)).toContainText("164.0k / 200.0k");
  await shotContext(page, "23-context-warning");

  await send(page, "[ctx:95] 即将耗尽");
  await expect(ring(page)).toHaveAttribute("data-level", "danger");
  await expect(ring(page).locator("circle").nth(1)).toHaveClass("stroke-red-500");
  await ringButton(page).hover();
  await expect(popover(page)).toContainText("95.0%");
  await expect(popover(page)).toContainText("本会话累计花费$0.0128");
  await shotContext(page, "24-context-danger");

  // 窄屏下浮层与三个按钮不溢出
  await page.setViewportSize({ width: 390, height: 844 });
  await expectNoOverflow(page);
  await shotContext(page, "25-context-narrow");
  // 长模型名在窄屏下于复制按钮右侧内部换行，不整段掉到下一行
  await page.mouse.move(0, 0);
  const narrow = footers(page).last();
  await narrow.locator("[data-usage]").evaluate(
    (e) => (e.textContent = "anthropic/claude-sonnet-5.6 (google-ai-studio/flex)")
  );
  const copy = (await narrow.locator("[data-copy-reply]").boundingBox())!;
  const text = (await narrow.locator("[data-usage]").boundingBox())!;
  expect(text.x).toBeGreaterThan(copy.x + copy.width);
  await expectNoOverflow(page);
  await shot(page, "28-usage-narrow-long");
  await page.setViewportSize({ width: 1280, height: 900 });

  await rewindLast(page);
  await expect(ring(page)).toHaveAttribute("data-level", "warning");
  await rewindLast(page);
  await expect(ring(page)).toHaveAttribute("data-level", "normal");
  await ringButton(page).hover();
  await expect(popover(page)).toContainText("13.4k / 200.0k");
  // 回溯只截断消息轨，本会话累计花费保持真实总账不回退
  await expect(popover(page)).toContainText("本会话累计花费$0.0128");

  // 刷新后从存档恢复
  await page.reload();
  await expect(stats).toHaveText("test/mock-model (FakeProvider)");
  await expect(ring(page)).toHaveAttribute("data-level", "normal");
  await ringButton(page).hover();
  await expect(popover(page)).toContainText("本会话累计花费$0.0128");
  await page.getByRole("button", { name: "新建对话" }).click();
  await expect(ring(page)).toBeHidden();
});

test("用量：生成中不挂底栏，中断后保留已完成步骤的消耗", async ({ page }) => {
  await newChat(page, "[tool] 跑一条命令后停掉");
  await expect(main(page).getByText("正在运行命令")).toBeVisible();
  await expect(footers(page)).toHaveCount(0);
  // 第一步的用量已经到达，运行中即可查看圆环
  await ringButton(page).hover();
  await expect(popover(page)).toContainText("12.4k / 200.0k");
  await expect(stopButton(page)).toBeVisible();
  await shotContext(page, "26-context-running");

  await stopButton(page).click();
  await expect(main(page).getByText("已停止")).toBeVisible();
  await expect(footers(page).locator("[data-usage]")).toHaveText(
    "test/mock-model (FakeProvider)"
  );
  await expect(footers(page).locator("[data-copy-reply]")).toHaveCount(0);
  await page.mouse.move(0, 0);
  await shot(page, "27-usage-interrupted");
});

test("工具参数流式上屏：首帧即现、标题渐进、展开看原文、原地复用到完成", async ({ page }) => {
  await openDraft(page);
  await page.getByRole("checkbox", { name: "write", exact: true }).check();
  await send(page, "[stream:live] 写一份报告，再跑两个步骤");

  const card = (id: string) => main(page).locator(`details[data-call-id="${id}"]`);
  const write = card("call_s_write");
  const label = write.locator("[data-tool-status]");
  const target = write.locator("[data-tool-target]");
  const args = write.locator("[data-tool-args]");
  const hint = main(page).locator("[data-waiting]");

  // 首帧只有 id / name：立即出现折叠的扫光卡片
  await expect(label).toHaveText("正在撰写文件");
  await expect(label).toHaveClass(/thinking/);
  await expect(write).not.toHaveAttribute("open");
  await expect(target).toHaveText("");
  await expect(hint).toHaveCount(0);

  await release("live_head");
  await expect(target).toHaveText("docs/stream-");
  // 中途刷新从快照还原
  await page.reload();
  await expect(target).toHaveText("docs/stream-");
  await expect(label).toHaveText("正在撰写文件");
  await write.evaluate((e) => e.setAttribute("data-probe", "same-node"));

  await release("live_path");
  await expect(target).toHaveText("docs/stream-report.md");
  await expect(args).toContainText("第 63 项");
  await expect(write).not.toHaveAttribute("open");
  await shot(page, "31-tool-streaming-collapsed");
  await expect(label).toHaveCSS("animation-name", "thought-sweep");

  await write.locator("summary").click();
  await expect(write).toHaveAttribute("open");
  await expect(args).toContainText('{"path": "docs/stream-report.md", "content": "# 流式写入报告\\n');
  await expect(write.locator("[data-tool-output]")).toHaveText("等待参数生成完毕…");
  await expect(hint).toHaveCount(0);
  await shot(page, "32-tool-streaming-open");
  await args.evaluate((e) => (e.scrollTop = e.scrollHeight));
  await write.screenshot({ path: path.join(SCREENSHOT_DIR, "35-tool-streaming-caret.png"), animations: "disabled" });
  expect(await args.evaluate((e) => ((e.scrollTop = 60), e.scrollTop))).toBe(60);

  await release("live_body");
  // 第二个工具执行期间，排在后面的第三个不得消失
  await expect(card("call_s_shell").locator("[data-tool-status]")).toHaveText("正在运行命令");
  await expect(card("call_s_read").locator("[data-tool-status]")).toHaveText("正在准备读取文件");
  await expect(card("call_s_read")).not.toHaveAttribute("open");
  await expect(label).toHaveText("已写入文件");
  await expect(label).not.toHaveClass(/thinking/);
  // 加高视口，让三张卡片同框
  await page.setViewportSize({ width: 1280, height: 1400 });
  await shot(page, "33-tool-handoff");

  await expect(main(page).getByText("三个步骤全部完成。")).toBeVisible({ timeout: 20_000 });
  await expect(stopButton(page)).toBeHidden();
  await expect(write).toHaveAttribute("data-probe", "same-node");
  await expect(write).toHaveAttribute("open");
  expect(await args.evaluate((e) => e.scrollTop)).toBe(60);
  await expect(card("call_s_read").locator("[data-tool-status]")).toHaveText("已读取文件");
  await expect(card("call_s_shell")).not.toHaveAttribute("open");
  await expect(main(page).locator("details[data-call-id]")).toHaveCount(3);
});
test("用户气泡与 System Prompt 中的 $ 变量原样显示，模型回复照常排版公式", async ({ page }) => {
  await openDraft(page);
  await field(page, "system_prompt").fill("脚本里用 cp $SRC/$DST 复制");
  const text = '$env:A = "$PWD" 与 [showcase]';
  await send(page, text);
  await expect(main(page).locator("mjx-container")).toHaveCount(3);
  await expect(userBubbles(page)).toHaveText([text]);
  await expect(userBubbles(page).locator("mjx-container, .mathjax-process")).toHaveCount(0);
  await main(page).locator("[data-system-prompt] summary").click();
  const card = main(page).locator("[data-system-prompt] .prose");
  await expect(card).toHaveText("脚本里用 cp $SRC/$DST 复制");
  await expect(card.locator("mjx-container, .mathjax-process")).toHaveCount(0);
});

test("#draft 在文本中间插字：光标不跳、输入框不被回写", async ({ page }) => {
  await openDraft(page);
  for (const name of ["title", "model", "system_prompt"]) {
    const input = field(page, name);
    await input.fill("abcdef");
    await input.evaluate((e: HTMLInputElement) => {
      // 记录脚本对 value 的写入：守卫生效时键入过程中应为 0
      const native = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(e), "value")!;
      Object.defineProperty(e, "value", {
        configurable: true,
        get: () => native.get!.call(e),
        set: (next: string) => {
          e.dataset.writes = String(Number(e.dataset.writes ?? 0) + 1);
          native.set!.call(e, next);
        },
      });
      e.focus();
      e.setSelectionRange(3, 3);
    });
    await page.keyboard.type("XY");
    await expect(input).toHaveValue("abcXYdef");
    expect(await input.evaluate((e: HTMLInputElement) => [e.selectionStart, e.dataset.writes])).toEqual([5, undefined]);
  }
});

test("粘贴或拖入空文件、超大文件被前端拦截，SVG 文本正常接收", async ({ page }) => {
  await openDraft(page);
  for (const event of ["paste", "drop"] as const) {
    await composer(page).evaluate((e, ev) => {
      const data = new DataTransfer();
      data.items.add(new File([], "empty.txt", { type: "text/plain" }));
      const init = { bubbles: true, cancelable: true };
      e.dispatchEvent(
        ev === "paste"
          ? new ClipboardEvent("paste", { ...init, clipboardData: data })
          : new DragEvent("drop", { ...init, dataTransfer: data })
      );
    }, event);
    await expect(page.getByText("附件不能为空文件").last()).toBeVisible();
    await expect(page.locator("[data-draft-file]")).toHaveCount(0);
  }

  // 超过 20MB 的文件直接前端拦截
  await composer(page).evaluate((e) => {
    const oversized = new File(["x"], "huge.bin", { type: "application/octet-stream" });
    Object.defineProperty(oversized, "size", { value: 20 * 1024 * 1024 + 1 });
    const data = { files: [oversized], types: ["Files"] };
    const ev = new Event("drop", { bubbles: true, cancelable: true });
    Object.defineProperty(ev, "dataTransfer", { value: data });
    e.dispatchEvent(ev);
  });
  await expect(page.getByText("附件大小不能超过 20MB").last()).toBeVisible();
  await expect(page.locator("[data-draft-file]")).toHaveCount(0);

  // SVG 按合法文本附件放行
  await composer(page).evaluate((e) => {
    const data = new DataTransfer();
    data.items.add(new File(["<svg/>"], "icon.svg", { type: "image/svg+xml" }));
    e.dispatchEvent(new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData: data }));
  });
  const card = page.locator("[data-draft-file]");
  await expect(card).toHaveCount(1);
  await expect(card.locator("[data-file-badge]")).toHaveText("SVG");
  await expect(card).toContainText("icon.svg");
});

test("回溯：effort 回滚、旁观标签页不被回填、秒发不漏图", async ({ page, context }) => {
  await openDraft(page);
  await combo(page, "effort").click();
  await option(page, "high").click();
  await send(page, "第一轮");
  await expect(main(page).getByText("已处理：第一轮")).toBeVisible();
  await expect(stopButton(page)).toBeHidden();

  await page.getByTitle("当前对话设置").click();
  await page.getByTitle("编辑").click();
  await combo(page, "effort").click();
  await option(page, "low").click();
  await page.getByTitle("确认").click();
  await expect(page.getByTitle("编辑")).toBeVisible();
  await page.getByTitle("当前对话内容").click();

  const png = await page.screenshot({ clip: { x: 0, y: 0, width: 40, height: 40 }, scale: "css" });
  await page.locator('input[type="file"]').setInputFiles({ name: "clip.png", mimeType: "image/png", buffer: png });
  await expect(page.getByTitle("移除 clip.png")).toBeVisible();
  await send(page, "带图第二轮");
  await expect(main(page).getByText("已处理：带图第二轮")).toBeVisible();
  await expect(stopButton(page)).toBeHidden();

  const other = await context.newPage();
  await other.goto(page.url());
  await expect(other.getByText("已处理：带图第二轮")).toBeVisible();
  await composer(other).fill("旁观页草稿");

  // 放慢附件读取，使 Enter 一定早于恢复完成
  await page.route("**/sessions/*/assets/*", async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 800));
    await route.continue();
  });
  await userBubbles(page).nth(1).hover();
  await main(page).getByTitle("回溯到此处").nth(1).click();
  await page.getByRole("button", { name: "确认回溯" }).filter({ visible: true }).click();
  await expect(composer(page)).toHaveValue("带图第二轮");
  await expect(page.getByTitle("移除 clip.png")).toHaveCount(0);

  await expect(other.getByText("已处理：带图第二轮")).toHaveCount(0);
  await expect(composer(other)).toHaveValue("旁观页草稿");
  for (const tab of [page, other]) {
    await tab.getByTitle("当前对话设置").click();
    await expect(combo(tab, "effort")).toHaveText("high");
    await tab.getByTitle("当前对话内容").click();
  }

  await composer(page).press("Enter");
  await expect(main(page).locator('[data-user-asset][title="clip.png"]')).toBeVisible();
  await expect(main(page).getByText("已处理：带图第二轮")).toBeVisible();
  await expect(composer(page)).toHaveValue("");
  await expect(page.getByTitle("移除 clip.png")).toHaveCount(0);
  await expect(other.getByTitle("移除 clip.png")).toHaveCount(0);
  expect(JSON.stringify((await llmRequests()).at(-1))).toContain("data:image/");
  await other.close();
});

test("运行中禁止复制；纯附件消息没有复制按钮；下拉框随视图切换收起并收敛高度", async ({ page }) => {
  await openDraft(page);
  const png = await page.screenshot({ clip: { x: 0, y: 0, width: 40, height: 40 }, scale: "css" });
  await page.locator('input[type="file"]').setInputFiles({ name: "only.png", mimeType: "image/png", buffer: png });
  await expect(page.getByTitle("移除 only.png")).toBeVisible();
  await sendButton(page).click();
  await expect(page).toHaveURL(/#session/);
  await expect(main(page).locator('[data-user-asset][title="only.png"]')).toBeVisible();
  await expect(userBubbles(page)).toHaveCount(0);
  await expect(stopButton(page)).toBeHidden();
  // 只剩回复底栏的复制按钮
  await expect(main(page).getByTitle("复制", { exact: true })).toHaveCount(1);
  await expect(main(page).locator("[data-copy-reply]")).toHaveCount(1);

  await send(page, "[slow:copylock] 长任务");
  await expect(stopButton(page)).toBeVisible();
  await activeItem(page).getByTitle("更多操作").click();
  for (const name of ["复制", "重命名", "删除"]) {
    await expect(page.locator("body > [popover]").getByRole("button", { name, exact: true })).toBeDisabled();
  }
  await expect(page.getByText("运行中不可复制、改名或删除")).toBeVisible();
  await page.keyboard.press("Escape");
  await release("copylock");

  await page.setViewportSize({ width: 1280, height: 360 });
  await page.getByRole("button", { name: "新建对话" }).click();
  // 先滚到位再点：点击引发的页面滚动会按设计收起菜单
  await combo(page, "effort").evaluate(async (e) => {
    e.scrollIntoView({ block: "center" });
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
  await combo(page, "effort").click();
  const [button, menu] = await Promise.all([combo(page, "effort").boundingBox(), page.getByRole("listbox").boundingBox()]);
  expect(menu!.y >= button!.y + button!.height || menu!.y + menu!.height <= button!.y).toBe(true);
  expect(menu!.y).toBeGreaterThanOrEqual(0);
  expect(menu!.y + menu!.height).toBeLessThanOrEqual(360);
  await page.goBack();
  await expect(page).toHaveURL(/#session/);
  await page.getByRole("button", { name: "新建对话" }).click();
  await expect(combo(page, "effort")).toHaveAttribute("aria-expanded", "false");
});
