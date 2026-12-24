/** 假 LLM + 真 msh 后端 + 真浏览器的全场景验收 */
import { expect, test, type Page } from "@playwright/test";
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
  harness = await startHarness();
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

test("图片附件：上传、回显与受控访问", async ({ page }) => {
  await openDraft(page);
  const png = await page.screenshot({ clip: { x: 0, y: 0, width: 260, height: 90 }, scale: "css" });
  await page.locator('input[type="file"]').setInputFiles({ name: "clip.png", mimeType: "image/png", buffer: png });
  await expect(page.getByTitle("移除 clip.png")).toBeVisible();
  await send(page, "看看这张图");
  const image = main(page).getByRole("img", { name: "clip.png" });
  await expect.poll(() => image.evaluate((e: HTMLImageElement) => e.naturalWidth)).toBe(260);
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
  await expect(main(page)).not.toContainText("<subagent_notification");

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

test("设置面板：终端互斥、预设局部覆盖、选目录与保存", async ({ page }) => {
  // 原生目录弹窗打桩：拦截 pick_dir，其余消息透传真实后端
  const picked = path.join(harness.workspace, "picked");
  fs.mkdirSync(picked, { recursive: true });
  await page.routeWebSocket(/.*/, (ws) => {
    const server = ws.connectToServer();
    ws.onMessage((data) => {
      if (JSON.parse(String(data)).type === "pick_dir") ws.send(JSON.stringify({ type: "dir_picked", path: picked }));
      else server.send(data);
    });
  });

  await openDraft(page);
  const workspace = page.getByLabel("workspace_dir");
  await workspace.fill(path.join(harness.workspace, "missing"));
  await send(page, "目录不存在");
  await expect(main(page).getByRole("alert")).toHaveText("文件夹不存在");
  await expect(composer(page)).toHaveValue("目录不存在");
  await workspace.fill(harness.workspace);
  await sendButton(page).click();
  await expect(main(page).getByText("已处理：目录不存在")).toBeVisible();
  await rename(page, "设置面板演示");

  await page.getByTitle("当前对话设置").click();
  const model = page.getByLabel("model", { exact: true });
  const tool = (name: string) => page.getByRole("checkbox", { name, exact: true });
  await expect(model).toBeDisabled();
  await page.getByTitle("编辑").click();

  await expect(tool("pwsh")).toBeChecked();
  await tool("bash").check();
  await expect(tool("pwsh")).not.toBeChecked();
  await tool("pwsh").check();
  await expect(tool("bash")).not.toBeChecked();

  await model.fill("test/sub-model");
  await page.getByLabel("agent", { exact: true }).selectOption("容器预设");
  await page.getByTitle("导入预设").click();
  await expect(model).toHaveValue("test/sub-model"); // 预设未声明 model，保持原值
  await expect(tool("bash")).toBeChecked();
  await expect(tool("pwsh")).not.toBeChecked();
  await expect(page.getByLabel("system_prompt")).toHaveValue("你在隔离容器中工作。");

  await page.getByTitle("选择文件夹").click();
  await expect(workspace).toHaveValue(picked);
  await page.getByTitle("确认").click();
  await expect(page.getByTitle("编辑")).toBeVisible();

  await page.reload();
  await expect(main(page).getByText("已处理：目录不存在")).toBeVisible();
  await page.getByTitle("当前对话设置").click();
  await expect(model).toHaveValue("test/sub-model");
  await expect(workspace).toHaveValue(picked);
  await expect(tool("bash")).toBeChecked();
  await expectNoOverflow(page);
  await page.setViewportSize({ width: 1280, height: 1000 });
  await shot(page, "03-settings");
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
});

test("新建对话：工具勾选、取消与终端互斥随首条消息提交", async ({ page }) => {
  await openDraft(page);
  const tool = (name: string) => page.getByRole("checkbox", { name, exact: true });
  await tool("web_search").check();
  await expect(tool("web_search")).toBeChecked();
  await tool("read").uncheck();
  await expect(tool("read")).not.toBeChecked();
  await tool("bash").check();
  await expect(tool("pwsh")).not.toBeChecked();
  await tool("pwsh").check();
  await expect(tool("bash")).not.toBeChecked();

  await send(page, "勾选工具");
  await expect(main(page).getByText("已处理：勾选工具")).toBeVisible();
  const id = decodeURIComponent(page.url().split("#session/")[1]);
  const meta = fs.readFileSync(path.join(harness.home, "sessions", id, "meta.json"), "utf-8");
  expect([...JSON.parse(meta).tools].sort()).toEqual(["pwsh", "subagent", "web_search"]);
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
  await expect(summary).toContainText('$env:E2E_HOME = "$PWD/tmp"');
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
