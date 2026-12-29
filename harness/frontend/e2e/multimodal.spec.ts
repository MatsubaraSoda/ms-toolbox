/** M2 五模态全链路验收：统一矩形附件卡片、全格式上传/托管、PDF 页数拦截、拖拽高亮、回溯与纯文本降级 */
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
  harness = await startHarness({ handoffTokens: 0 });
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

const composerInput = (page: Page) => page.getByPlaceholder("输入内容...");
const composerRoot = (page: Page) => composerInput(page).locator("xpath=..");
const sendButton = (page: Page) => page.getByTitle(/^(发送|加入队列)/);
const stopButton = (page: Page) => page.getByTitle("停止", { exact: true });
const main = (page: Page) => page.locator("main");
const field = (page: Page, name: string) => page.getByLabel(name, { exact: true });

async function openDraft(page: Page): Promise<void> {
  await page.goto(`${harness.url}/#draft`);
  await expect(field(page, "model")).toHaveValue("test/mock-model");
}

async function llmRequests(): Promise<{ model: string; messages: { role: string; content: unknown }[] }[]> {
  return (await fetch(`${harness.llm}/control/requests`)).json();
}

/** 构造可被 pypdf 正常解析的 N 页最小合法 PDF */
function buildPdf(pageCount: number): Buffer {
  const kids = Array.from({ length: pageCount }, (_, i) => `${i + 3} 0 R`).join(" ");
  const objects: string[] = [
    "1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
    `2 0 obj\n<< /Type /Pages /Kids [${kids}] /Count ${pageCount} >>\nendobj\n`,
    ...Array.from(
      { length: pageCount },
      (_, i) => `${i + 3} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >>\nendobj\n`
    ),
  ];

  const header = "%PDF-1.4\n";
  const parts: Buffer[] = [Buffer.from(header, "ascii")];
  const offsets: number[] = [0];
  let cursor = parts[0].length;
  for (const obj of objects) {
    offsets.push(cursor);
    const buf = Buffer.from(obj, "ascii");
    parts.push(buf);
    cursor += buf.length;
  }

  const xrefOffset = cursor;
  const xrefLines = [
    "xref",
    `0 ${objects.length + 1}`,
    "0000000000 65535 f ",
    ...offsets.slice(1).map((off) => `${String(off).padStart(10, "0")} 00000 n `),
    "trailer",
    `<< /Size ${objects.length + 1} /Root 1 0 R >>`,
    "startxref",
    String(xrefOffset),
    "%%EOF\n",
  ];
  parts.push(Buffer.from(xrefLines.join("\n"), "ascii"));
  return Buffer.concat(parts);
}

/** 构造最小合法 PCM WAV 音频（含 RIFF....WAVE 魔数） */
function buildWav(): Buffer {
  const dataSize = 16;
  const buf = Buffer.alloc(44 + dataSize);
  buf.write("RIFF", 0, "ascii");
  buf.writeUInt32LE(36 + dataSize, 4);
  buf.write("WAVE", 8, "ascii");
  buf.write("fmt ", 12, "ascii");
  buf.writeUInt32LE(16, 16);
  buf.writeUInt16LE(1, 20); // PCM
  buf.writeUInt16LE(1, 22); // mono
  buf.writeUInt32LE(8000, 24); // sample rate
  buf.writeUInt32LE(8000, 28); // byte rate
  buf.writeUInt16LE(1, 32); // block align
  buf.writeUInt16LE(8, 34); // bits per sample
  buf.write("data", 36, "ascii");
  buf.writeUInt32LE(dataSize, 40);
  return buf;
}

test("五模态附件统一矩形卡片、静态托管 MIME/CSP、LLM 请求体结构与视觉截图", async ({ page }) => {
  await openDraft(page);
  const png = await page.screenshot({ clip: { x: 0, y: 0, width: 120, height: 80 }, scale: "css" });
  const pdf3 = buildPdf(3);
  const wav = buildWav();
  const pyCode = Buffer.from("def add(a: int, b: int) -> int:\n    return a + b\n", "utf-8");
  const tsCode = Buffer.from("export interface Demo { id: string; count: number }\n", "utf-8");

  const picker = page.locator('input[type="file"]');
  await expect(picker).not.toHaveAttribute("accept", /.+/);
  await picker.setInputFiles([
    { name: "helper.py", mimeType: "text/x-python", buffer: pyCode },
    { name: "types.ts", mimeType: "video/mp2t", buffer: tsCode },
    { name: "architecture_diagram_v2_final.png", mimeType: "image/png", buffer: png },
    { name: "design-brief.pdf", mimeType: "application/pdf", buffer: pdf3 },
    { name: "voice-note.wav", mimeType: "audio/wav", buffer: wav },
  ]);

  // 草稿区：5 张统一紧凑矩形卡片，无任何 <img> 缩略图
  const draftCards = page.locator("[data-draft-file]");
  await expect(draftCards).toHaveCount(5);
  await expect(composerRoot(page).locator("img")).toHaveCount(0);
  await expect(draftCards.locator("[data-file-badge]")).toHaveText(["PY", "TS", "PNG", "PDF", "WAV"]);

  const beforeReqs = (await llmRequests()).length;
  await composerInput(page).fill("请结合这 5 份多模态附件给出结论");
  await sendButton(page).click();
  await expect(page).toHaveURL(/#session\//);
  await expect(main(page).getByText("已处理：请结合这 5 份多模态附件给出结论")).toBeVisible();
  await expect(stopButton(page)).toBeHidden();

  // 已发送用户消息：零 <img>，全部为 <a data-user-asset target="_blank"> 紧凑矩形卡片
  const sentCards = main(page).locator("[data-user-asset]");
  await expect(sentCards).toHaveCount(5);
  await expect(main(page).locator("img")).toHaveCount(0);
  await expect(sentCards.locator("[data-file-badge]")).toHaveText(["PY", "TS", "PNG", "PDF", "WAV"]);

  const expectedAssets = [
    { name: "helper.py", contentType: "text/plain; charset=utf-8" },
    { name: "types.ts", contentType: "text/plain; charset=utf-8" },
    { name: "architecture_diagram_v2_final.png", contentType: "image/png" },
    { name: "design-brief.pdf", contentType: "application/pdf" },
    { name: "voice-note.wav", contentType: "audio/wav" },
  ];

  for (let i = 0; i < expectedAssets.length; i++) {
    const card = sentCards.nth(i);
    await expect(card).toHaveAttribute("target", "_blank");
    await expect(card).toHaveAttribute("rel", "noopener noreferrer");
    await expect(card).toHaveAttribute("title", expectedAssets[i].name);
    const href = await card.getAttribute("href");
    expect(href).toBeTruthy();

    const res = await page.request.get(`${harness.url}${href}`);
    expect(res.status()).toBe(200);
    expect(res.headers()["content-type"]).toBe(expectedAssets[i].contentType);
    expect(res.headers()["x-content-type-options"]).toBe("nosniff");
    // 不得施加阻断 PDFium / 媒体播放器的 CSP: sandbox
    expect(res.headers()["content-security-policy"]).toBeUndefined();
  }

  // 校验发往 LLM 的请求体：Gemini CLI 文本引用块 + 宿主机 path 溯源 + image_url / file / input_audio（纯 Base64）
  const reqs = await llmRequests();
  expect(reqs.length).toBeGreaterThan(beforeReqs);
  const lastReq = reqs.at(-1)!;
  const userMsg = lastReq.messages.filter((m) => m.role === "user").at(-1)!;
  const parts = userMsg.content as Array<Record<string, any>>;
  expect(Array.isArray(parts)).toBe(true);

  const firstText = parts[0];
  expect(firstText.type).toBe("text");
  expect(firstText.text).toContain("请结合这 5 份多模态附件给出结论");
  expect(firstText.text).toContain("--- Content from referenced files ---");
  expect(firstText.text).toMatch(/Content from @helper\.py \(path: .+\.py\):\ndef add\(a: int, b: int\) -> int:/);
  // .ts 代码文件必须归入文本引用块，绝不误判为视频
  expect(firstText.text).toMatch(/Content from @types\.ts \(path: .+\.ts\):\nexport interface Demo/);
  expect(firstText.text).toContain("--- End of content ---");

  const textParts = parts.filter((p) => p.type === "text").map((p) => String(p.text));
  expect(textParts.some((t) => /^\[用户附件: architecture_diagram_v2_final\.png \| path: .+\.png\]$/.test(t))).toBe(true);
  expect(textParts.some((t) => /^\[用户附件: design-brief\.pdf \| path: .+\.pdf\]$/.test(t))).toBe(true);
  expect(textParts.some((t) => /^\[用户附件: voice-note\.wav \| path: .+\.wav\]$/.test(t))).toBe(true);

  const imgPart = parts.find((p) => p.type === "image_url");
  expect(imgPart?.image_url?.url).toMatch(/^data:image\/webp;base64,/);

  const pdfPart = parts.find((p) => p.type === "file");
  expect(pdfPart?.file?.filename).toBe("design-brief.pdf");
  expect(pdfPart?.file?.file_data).toMatch(/^data:application\/pdf;base64,/);

  const audioPart = parts.find((p) => p.type === "input_audio");
  expect(audioPart?.input_audio?.format).toBe("wav");
  expect(audioPart?.input_audio?.data).toBeTruthy();
  expect(audioPart?.input_audio?.data).not.toMatch(/^data:/);

  // 再在输入框挂 3 个待发草稿卡片（含无后缀 Dockerfile 与 .env），同屏输出截图供视觉自审
  await picker.setInputFiles([
    { name: "Dockerfile", mimeType: "text/plain", buffer: Buffer.from("FROM python:3.12\n") },
    { name: ".env", mimeType: "text/plain", buffer: Buffer.from("APP_ENV=test\n") },
    { name: "very_long_multimodal_specification_document_2026.pdf", mimeType: "application/pdf", buffer: pdf3 },
  ]);
  await expect(page.locator("[data-draft-file]")).toHaveCount(3);
  await expect(page.locator("[data-draft-file] [data-file-badge]")).toHaveText(["FILE", "ENV", "PDF"]);
  await main(page).locator(":scope > div").first().evaluate((e) => (e.scrollTop = 0));
  await page.mouse.move(0, 0);
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({
    path: path.join(SCREENSHOT_DIR, "m2_multimodal_cards.png"),
    animations: "disabled",
  });

  // 确认整页无横向溢出
  const overflow = await page.evaluate(() =>
    [document.documentElement, document.querySelector("main > div")!].map((e) => e.scrollWidth - e.clientWidth)
  );
  expect(overflow).toEqual([0, 0]);
});

test("超过 10 页的 PDF 被后端 Fail-closed 拒绝，弹出含页数 Toast 且保留草稿可移除重发", async ({ page }) => {
  await openDraft(page);
  const pdf12 = buildPdf(12);
  const pyOk = Buffer.from("print('ok')\n", "utf-8");

  await page.locator('input[type="file"]').setInputFiles([
    { name: "oversized-12p.pdf", mimeType: "application/pdf", buffer: pdf12 },
    { name: "ok.py", mimeType: "text/x-python", buffer: pyOk },
  ]);
  await expect(page.locator("[data-draft-file]")).toHaveCount(2);

  await composerInput(page).fill("帮我看这份长 PDF");
  await sendButton(page).click();

  // 后端拒绝并下发带页数说明的错误 Toast，草稿正文与附件卡片完整退回
  await expect(page.getByText(/共 12 页.*超过直传上限/)).toBeVisible();
  await expect(composerInput(page)).toHaveValue("帮我看这份长 PDF");
  await expect(page.locator("[data-draft-file]")).toHaveCount(2);

  // 移除超页数 PDF 后重新发送成功
  await page.getByTitle("移除 oversized-12p.pdf").click();
  await expect(page.locator("[data-draft-file]")).toHaveCount(1);
  await sendButton(page).click();
  await expect(main(page).getByText("已处理：帮我看这份长 PDF")).toBeVisible();
  await expect(main(page).locator('[data-user-asset][title="ok.py"]')).toBeVisible();
});

test("composer.root 拖拽高亮激活与复位；在热区外拖放不触发高亮也不添加附件", async ({ page }) => {
  await openDraft(page);
  const root = composerRoot(page);
  await expect(root).not.toHaveAttribute("data-dragover", "true");

  // 1. 拖入 composer.root -> data-dragover="true"
  await root.evaluate((el) => {
    const dt = new DataTransfer();
    dt.items.add(new File(["hello"], "drag.txt", { type: "text/plain" }));
    el.dispatchEvent(new DragEvent("dragenter", { bubbles: true, cancelable: true, dataTransfer: dt }));
    el.dispatchEvent(new DragEvent("dragover", { bubbles: true, cancelable: true, dataTransfer: dt }));
  });
  await expect(root).toHaveAttribute("data-dragover", "true");

  // 2. 移出 composer.root -> 高亮复位
  await root.evaluate((el) => {
    const dt = new DataTransfer();
    dt.items.add(new File(["hello"], "drag.txt", { type: "text/plain" }));
    el.dispatchEvent(
      new DragEvent("dragleave", {
        bubbles: true,
        cancelable: true,
        dataTransfer: dt,
        relatedTarget: document.body,
      })
    );
  });
  await expect(root).not.toHaveAttribute("data-dragover", "true");

  // 3. 在热区外（main 顶部）拖放 -> 不触发高亮、不添加草稿，但 window 守卫调用了 preventDefault
  const outsidePrevented = await main(page).evaluate((el) => {
    const dt = new DataTransfer();
    dt.items.add(new File(["outside"], "outside.txt", { type: "text/plain" }));
    const dropEvent = new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: dt });
    el.dispatchEvent(dropEvent);
    return dropEvent.defaultPrevented;
  });
  expect(outsidePrevented).toBe(true);
  await expect(root).not.toHaveAttribute("data-dragover", "true");
  await expect(page.locator("[data-draft-file]")).toHaveCount(0);

  // 4. 在 composer.root 上 drop -> 复位高亮并添加附件卡片
  await root.evaluate((el) => {
    const dt = new DataTransfer();
    dt.items.add(new File(["inside"], "dropped.md", { type: "text/markdown" }));
    el.dispatchEvent(new DragEvent("dragenter", { bubbles: true, cancelable: true, dataTransfer: dt }));
    el.dispatchEvent(new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: dt }));
  });
  await expect(root).not.toHaveAttribute("data-dragover", "true");
  const card = page.locator("[data-draft-file]");
  await expect(card).toHaveCount(1);
  await expect(card.locator("[data-file-badge]")).toHaveText("MD");
  await expect(card).toContainText("dropped.md");
});

test("回溯将多类型附件完整恢复回草稿卡片", async ({ page }) => {
  await openDraft(page);
  const png = await page.screenshot({ clip: { x: 0, y: 0, width: 50, height: 50 }, scale: "css" });
  const pdf2 = buildPdf(2);
  const wav = buildWav();

  await page.locator('input[type="file"]').setInputFiles([
    { name: "app.py", mimeType: "text/x-python", buffer: Buffer.from("x = 1\n") },
    { name: "pic.png", mimeType: "image/png", buffer: png },
    { name: "doc.pdf", mimeType: "application/pdf", buffer: pdf2 },
    { name: "rec.wav", mimeType: "audio/wav", buffer: wav },
  ]);
  await composerInput(page).fill("多模态回溯测试");
  await sendButton(page).click();
  await expect(main(page).getByText("已处理：多模态回溯测试")).toBeVisible();
  await expect(stopButton(page)).toBeHidden();
  await expect(main(page).locator("[data-user-asset]")).toHaveCount(4);

  // 执行回溯
  await main(page).locator("section div.rounded-2xl.bg-sidebar").first().hover();
  await main(page).getByTitle("回溯到此处").first().click();
  await page.getByRole("button", { name: "确认回溯" }).filter({ visible: true }).click();

  await expect(composerInput(page)).toHaveValue("多模态回溯测试");
  const restored = page.locator("[data-draft-file]");
  await expect(restored).toHaveCount(4);
  await expect(restored.locator("[data-file-badge]")).toHaveText(["PY", "PNG", "PDF", "WAV"]);
  await expect(page.getByTitle("移除 app.py")).toBeVisible();
  await expect(page.getByTitle("移除 pic.png")).toBeVisible();
  await expect(page.getByTitle("移除 doc.pdf")).toBeVisible();
  await expect(page.getByTitle("移除 rec.wav")).toBeVisible();
});

test("纯文本模型（test/text-only-model）自动剥离图片/PDF/音频块，仅保留温和占位与文本引用", async ({ page }) => {
  await openDraft(page);
  await field(page, "model").fill("test/text-only-model");

  const png = await page.screenshot({ clip: { x: 0, y: 0, width: 40, height: 40 }, scale: "css" });
  const pdf2 = buildPdf(2);
  const wav = buildWav();
  await page.locator('input[type="file"]').setInputFiles([
    { name: "readme.md", mimeType: "text/markdown", buffer: Buffer.from("# Title\nHello\n") },
    { name: "snap.png", mimeType: "image/png", buffer: png },
    { name: "spec.pdf", mimeType: "application/pdf", buffer: pdf2 },
    { name: "tone.wav", mimeType: "audio/wav", buffer: wav },
  ]);

  const beforeReqs = (await llmRequests()).length;
  await composerInput(page).fill("纯文本降级检验");
  await sendButton(page).click();
  await expect(main(page).getByText("已处理：纯文本降级检验")).toBeVisible();
  await expect(stopButton(page)).toBeHidden();

  const reqs = await llmRequests();
  expect(reqs.length).toBeGreaterThan(beforeReqs);
  const lastReq = reqs.at(-1)!;
  expect(lastReq.model).toBe("test/text-only-model");
  const userMsg = lastReq.messages.filter((m) => m.role === "user").at(-1)!;
  const parts = userMsg.content as Array<Record<string, any>>;

  // 二进制多模态块被剥离，替换为对应的温和占位文本
  expect(parts.some((p) => p.type === "image_url")).toBe(false);
  expect(parts.some((p) => p.type === "file")).toBe(false);
  expect(parts.some((p) => p.type === "input_audio")).toBe(false);

  const texts = parts.filter((p) => p.type === "text").map((p) => String(p.text));
  expect(texts[0]).toContain("Content from @readme.md");
  expect(texts).toContain("[图片已省略：当前模型不支持图像输入]");
  expect(texts).toContain("[PDF已省略：当前模型不支持文件输入]");
  expect(texts).toContain("[音频已省略：当前模型不支持音频输入]");
});
