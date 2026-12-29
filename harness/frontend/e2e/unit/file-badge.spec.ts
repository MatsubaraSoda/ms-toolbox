import { expect, test } from "@playwright/test";
import { formatFileBadge } from "../../src/file-badge";

test("formatFileBadge：常规扩展名、隐藏点文件、无后缀与超长截断", () => {
  expect(formatFileBadge("photo.png")).toBe("PNG");
  expect(formatFileBadge("report.PDF")).toBe("PDF");
  expect(formatFileBadge("audio.mp3")).toBe("MP3");
  expect(formatFileBadge("video.mp4")).toBe("MP4");
  expect(formatFileBadge("main.py")).toBe("PY");
  expect(formatFileBadge("index.ts")).toBe("TS");
  expect(formatFileBadge("README.md")).toBe("MD");
  expect(formatFileBadge("archive.tar.gz")).toBe("GZ");
  expect(formatFileBadge("dir/sub/voice.wav")).toBe("WAV");
  expect(formatFileBadge("C:\\docs\\notes.json")).toBe("JSON");

  expect(formatFileBadge(".env")).toBe("ENV");
  expect(formatFileBadge(".env.local")).toBe("LOCAL");
  expect(formatFileBadge(".gitignore")).toBe("GITIG");

  expect(formatFileBadge("Dockerfile")).toBe("FILE");
  expect(formatFileBadge("Makefile")).toBe("FILE");
  expect(formatFileBadge("")).toBe("FILE");
  expect(formatFileBadge("   ")).toBe("FILE");
  expect(formatFileBadge(".")).toBe("FILE");
  expect(formatFileBadge("..")).toBe("FILE");
  expect(formatFileBadge("trailing.")).toBe("FILE");

  expect(formatFileBadge("script.typescript")).toBe("TYPES");
  expect(formatFileBadge("page.markdown")).toBe("MARKD");
});
