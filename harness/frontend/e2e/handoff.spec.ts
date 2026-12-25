/** M9 同构自动交接（Auto-Handoff）全链路 E2E 验收（真实 msh 后端 + 假 LLM + 真浏览器） */
import { expect, test, type Page } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { startHarness, type Harness } from "./harness";

const E2E_DIR = path.dirname(fileURLToPath(import.meta.url));
const HANDOFF_SCREENSHOT = path.resolve(E2E_DIR, "../../../tmp/m9_handoff_ui.png");
const EXTRA_SHOT_DIR = path.resolve(E2E_DIR, "../../../tmp/e2e-screenshots");

let harness: Harness;
let problems: string[] = [];

test.use({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 });
test.setTimeout(60_000);

test.beforeAll(async () => {
  test.setTimeout(150_000);
  fs.mkdirSync(path.dirname(HANDOFF_SCREENSHOT), { recursive: true });
  fs.mkdirSync(EXTRA_SHOT_DIR, { recursive: true });
  // 使用默认 handoff_tokens（256000），验证真实自动交接全链路
  harness = await startHarness();
});
test.afterAll(() => harness?.stop());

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
const stopButton = (page: Page) => page.getByTitle("停止", { exact: true });
const main = (page: Page) => page.locator("main");
const activeItem = (page: Page) => page.locator("aside li[data-active]");
const headerTitle = (page: Page) => page.locator("main > header span");
const field = (page: Page, name: string) => page.getByLabel(name, { exact: true });
const ring = (page: Page) => page.locator("[data-context-ring]");
const ringButton = (page: Page) => page.getByRole("button", { name: "上下文用量" });
const popover = (page: Page) => page.locator("[data-context-popover]");

async function openDraft(page: Page): Promise<void> {
  await page.goto(`${harness.url}/#draft`);
  await expect(field(page, "model")).toHaveValue("test/mock-model");
}

async function send(page: Page, text: string): Promise<void> {
  await composer(page).fill(text);
  await sendButton(page).click();
}

async function expectNoOverflow(page: Page): Promise<void> {
  const overflow = await page.evaluate(() =>
    [document.documentElement, document.querySelector("main > div")!].map(
      (e) => e.scrollWidth - e.clientWidth
    )
  );
  expect(overflow).toEqual([0, 0]);
}

test("自动交接全链路：交接水位圆环、涨价悬崖提示、跳转卡片一键切换与旧会话继续追问", async ({ page }) => {
  const sentTypes: string[] = [];
  await page.routeWebSocket(/.*/, (ws) => {
    const server = ws.connectToServer();
    ws.onMessage((data) => {
      try {
        sentTypes.push(JSON.parse(String(data)).type);
      } catch {
        // ignore
      }
      server.send(data);
    });
  });

  await openDraft(page);
  await field(page, "title").fill("M9 核心交接验收");
  await field(page, "model").fill("test/cliff-model");

  // 第 1 轮：正常水位（100k / 231.2k ≈ 43.3%）
  await send(page, "[tokens:100000] 第一阶段架构分析");
  await expect(page).toHaveURL(/#session\//);
  const oldSessionId = decodeURIComponent(page.url().split("#session/")[1]);
  await expect(main(page).getByText("已处理：[tokens:100000] 第一阶段架构分析")).toBeVisible();
  await expect(stopButton(page)).toBeHidden();

  await expect(ring(page)).toHaveAttribute("data-level", "normal");
  await ringButton(page).hover();
  await expect(popover(page)).toBeVisible();
  for (const text of [
    "43.3%",
    "100.0k / 231.2k",
    "交接水位231.2k",
    "总上下文窗口1.00M",
    "涨价悬崖>272.0k",
  ]) {
    await expect(popover(page)).toContainText(text);
  }
  await page.mouse.move(0, 0);

  // 第 2 轮：逼近交接水位（190k / 231.2k ≈ 82.2% → 琥珀色预警）
  await send(page, "[tokens:190000] 接近交接水位线");
  await expect(main(page).getByText("已处理：[tokens:190000] 接近交接水位线")).toBeVisible();
  await expect(stopButton(page)).toBeHidden();
  await expect(ring(page)).toHaveAttribute("data-level", "warning");
  await expect(ring(page).locator("circle").nth(1)).toHaveClass("stroke-amber-500");
  await ringButton(page).hover();
  await expect(popover(page)).toContainText("82.2%");
  await expect(popover(page)).toContainText("190.0k / 231.2k");
  await page.mouse.move(0, 0);

  // 第 3 轮：触达交接水位（235k >= 231.2k → 触发真实 Auto-Handoff + 红色 100% 圆环 + 跳转卡片）
  await send(page, "[tokens:235000] 触达交接水位并提纯交接摘要");
  const handoffCard = main(page).locator('[data-interrupt="handoff"]');
  await expect(handoffCard).toBeVisible();
  await expect(stopButton(page)).toBeHidden();

  // 圆环已达交接水位：红色 danger
  await expect(ring(page)).toHaveAttribute("data-level", "danger");
  await expect(ring(page).locator("circle").nth(1)).toHaveClass("stroke-red-500");

  // 跳转卡片文案、目标标题与配色：不含错误红、不含继续执行/重试按钮
  await expect(handoffCard).toContainText("已达上下文水位并完成交接，接力会话已就绪");
  await expect(handoffCard).toContainText("M9 核心交接验收 (2)");
  const jumpButton = handoffCard.getByRole("button", { name: "前往新会话继续" });
  await expect(jumpButton).toBeVisible();
  await expect(main(page).getByRole("button", { name: "继续执行" })).toHaveCount(0);
  await expect(main(page).getByRole("button", { name: "重试" })).toHaveCount(0);
  const cardClass = (await handoffCard.getAttribute("class")) ?? "";
  expect(cardClass).not.toContain("red-");
  await expectNoOverflow(page);

  // 悬浮展开右下角圆环浮层，确认水位、总窗口与涨价悬崖完整落于视口内
  await ringButton(page).hover();
  await expect(popover(page)).toBeVisible();
  await expect(popover(page)).toContainText("100.0%");
  await expect(popover(page)).toContainText("交接水位231.2k");
  await expect(popover(page)).toContainText("总上下文窗口1.00M");
  await expect(popover(page)).toContainText("涨价悬崖>272.0k");
  const box = (await popover(page).boundingBox())!;
  const viewport = page.viewportSize()!;
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
  expect(box.y + box.height).toBeLessThanOrEqual(viewport.height);
  await page.mouse.move(0, 0);

  // 窄屏下跳转卡片不溢出（等待窄屏媒体查询收起侧边栏）
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.locator("#shell")).toHaveAttribute("data-collapsed", "");
  await expectNoOverflow(page);
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({
    path: path.join(EXTRA_SHOT_DIR, "m9-handoff-narrow.png"),
    animations: "disabled",
  });
  await page.setViewportSize({ width: 1280, height: 900 });
  await expect(page.locator("#shell")).not.toHaveAttribute("data-collapsed", "");

  // 点击一键跳转至接力新会话
  await jumpButton.click();
  await expect.poll(() => decodeURIComponent(page.url().split("#session/")[1] ?? "")).not.toBe(
    oldSessionId
  );
  await expect(activeItem(page)).toContainText("M9 核心交接验收 (2)");
  await expect(headerTitle(page)).toHaveText("M9 核心交接验收 (2)");
  await expect(
    main(page).getByText("已接收上一棒会话的交接上下文与文件现场，请指示下一步任务。")
  ).toBeVisible();
  await expect(main(page).getByText("完成 M9 同构自动交接前后端验收与界面视觉自审")).toBeVisible();
  // 绝不误发 continue_chat
  expect(sentTypes).not.toContain("continue_chat");

  // 切回旧会话：跳转卡片仍在，且底部输入框保持开放可发新消息
  await page.locator("aside li", { hasText: /^M9 核心交接验收$/ }).locator("button").first().click();
  await expect(page).toHaveURL(new RegExp(`#session/${encodeURIComponent(oldSessionId)}$`));
  await expect(handoffCard).toBeVisible();
  await expect(composer(page)).toBeEditable();
  await expect(sendButton(page)).toBeEnabled();

  await send(page, "旧会话追问：确认输入框开放且棘轮正常放行");
  await expect(
    main(page).getByText("已处理：旧会话追问：确认输入框开放且棘轮正常放行")
  ).toBeVisible();
  await expect(stopButton(page)).toBeHidden();
});

test("视觉自审截图：无遮挡同屏展示 Handoff 跳转卡片与右下角水位圆环浮层", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 1000 });
  await openDraft(page);
  await field(page, "title").fill("自动交接视觉验收");
  await field(page, "model").fill("test/cliff-model");
  await send(page, "[tokens:235000] 触达交接水位并提纯交接摘要");

  const handoffCard = main(page).locator('[data-interrupt="handoff"]');
  await expect(handoffCard).toBeVisible();
  await expect(stopButton(page)).toBeHidden();
  await expectNoOverflow(page);

  await ringButton(page).hover();
  await expect(popover(page)).toBeVisible();
  // 确认跳转卡片与圆环浮层无重叠
  const cardBox = (await handoffCard.boundingBox())!;
  const popBox = (await popover(page).boundingBox())!;
  expect(cardBox.y + cardBox.height).toBeLessThan(popBox.y);

  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: HANDOFF_SCREENSHOT, animations: "disabled" });
});

test("next_title 缺省时跳转卡片回退显示 next_session_id", async ({ page }) => {
  const fallbackTargetId = "20261226_090000_fallback-id-check";
  await page.routeWebSocket(/.*/, (ws) => {
    const server = ws.connectToServer();
    server.onMessage((data) => {
      const payload = JSON.parse(String(data));
      if (payload.type === "session_loaded" && Array.isArray(payload.messages) && payload.messages.length > 0) {
        const last = payload.messages[payload.messages.length - 1];
        if (last?.role === "assistant") {
          last.blocks = [
            ...last.blocks,
            { type: "interrupt", reason: "handoff", next_session_id: fallbackTargetId },
          ];
        }
        ws.send(JSON.stringify(payload));
        return;
      }
      ws.send(data);
    });
  });

  await openDraft(page);
  await send(page, "准备测试缺省标题回退");
  await expect(main(page).getByText("已处理：准备测试缺省标题回退")).toBeVisible();
  await expect(stopButton(page)).toBeHidden();

  // 刷新触发 session_loaded 拦截注入无 next_title 的 handoff 块
  await page.reload();
  const handoffCard = main(page).locator('[data-interrupt="handoff"]');
  await expect(handoffCard).toBeVisible();
  await expect(handoffCard).toContainText(fallbackTargetId);
});

test("后台子会话触发自动交接：subagent_notification(status=handoff) 渲染“已交接”且不误判为错误", async ({ page }) => {
  await openDraft(page);
  await field(page, "title").fill("后台交接主会话");
  await send(page, "[bg-handoff] 派发后台子任务测试交接通知");

  const card = main(page).locator("div.rounded-xl", { hasText: "后台任务通知" });
  await expect(card).toBeVisible({ timeout: 20_000 });
  await expect(main(page).getByText("已收到后台子会话的自动交接通知")).toBeVisible();
  await expect(stopButton(page)).toBeHidden();

  const badge = card.locator('[data-notification-status="handoff"]');
  await expect(badge).toHaveText("已交接");
  const badgeClass = (await badge.getAttribute("class")) ?? "";
  expect(badgeClass).toContain("sky-");
  expect(badgeClass).not.toContain("red-");
  await expect(card).toContainText("交接子调研员");

  // 展开通知正文可见 next_session_id 引导
  await card.locator("details > summary").click();
  await expect(card).toContainText("next_session_id:");
  await expectNoOverflow(page);
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({
    path: path.join(EXTRA_SHOT_DIR, "m9-subagent-handoff.png"),
    animations: "disabled",
  });

  // 点击查看子会话，可见子会话自身的 handoff 跳转卡片
  await card.getByRole("button", { name: "查看子会话" }).click();
  await expect(activeItem(page)).toContainText("交接子调研员");
  await expect(main(page).locator('[data-interrupt="handoff"]')).toBeVisible();
});
