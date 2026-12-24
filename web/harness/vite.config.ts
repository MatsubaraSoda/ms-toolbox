import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig, type Plugin } from "vite";

const ROOT_DIR = path.dirname(fileURLToPath(import.meta.url));

const MIME_TYPES: Record<string, string> = {
  ".js": "application/javascript; charset=utf-8",
  ".mjs": "application/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".woff2": "font/woff2",
  ".woff": "font/woff",
  ".svg": "image/svg+xml",
};

interface StaticMapping {
  /** 暴露在 /mathjax/ 下的相对路径 */
  dest: string;
  /** 对应 node_modules 下的源文件或目录 */
  src: string;
}

/**
 * 将 npm 安装的 MathJax 4 运行时与本地字体按需暴露在 /mathjax/ 下：
 * - dev 模式直接从 node_modules 伺服，不污染源码与 git 仓库；
 * - build 模式拷贝最小必要离线集合（tex-chtml + 全部 TeX 扩展含 mhchem + ui 右键菜单 + newcm CHTML 字体）到 <outDir>/mathjax/。
 */
function mathjaxOfflinePlugin(): Plugin {
  const mathjaxRoot = path.resolve(ROOT_DIR, "node_modules/mathjax");
  const fontRoot = path.resolve(ROOT_DIR, "node_modules/@mathjax/mathjax-newcm-font");
  const mhchemFontRoot = path.resolve(
    ROOT_DIR,
    "node_modules/@mathjax/mathjax-mhchem-font-extension"
  );

  const mappings: StaticMapping[] = [
    { dest: "tex-chtml.js", src: path.join(mathjaxRoot, "tex-chtml.js") },
    { dest: "input", src: path.join(mathjaxRoot, "input") },
    { dest: "output", src: path.join(mathjaxRoot, "output") },
    { dest: "ui", src: path.join(mathjaxRoot, "ui") },
    { dest: "a11y", src: path.join(mathjaxRoot, "a11y") },
    { dest: "mathjax-newcm-font/chtml.js", src: path.join(fontRoot, "chtml.js") },
    { dest: "mathjax-newcm-font/chtml", src: path.join(fontRoot, "chtml") },
    {
      dest: "mathjax-mhchem-font-extension/chtml.js",
      src: path.join(mhchemFontRoot, "chtml.js"),
    },
    {
      dest: "mathjax-mhchem-font-extension/chtml",
      src: path.join(mhchemFontRoot, "chtml"),
    },
  ];

  let outDir = path.resolve(ROOT_DIR, "dist"); // configResolved 时覆盖为实际 build.outDir

  function resolveMappedFile(relPath: string): string | null {
    for (const mapping of mappings) {
      if (relPath === mapping.dest) {
        return mapping.src;
      }
      if (relPath.startsWith(`${mapping.dest}/`)) {
        const subPath = relPath.slice(mapping.dest.length + 1);
        const resolved = path.resolve(mapping.src, subPath);
        const base = path.resolve(mapping.src);
        if (resolved.startsWith(`${base}${path.sep}`)) {
          return resolved;
        }
      }
    }
    return null;
  }

  return {
    name: "mathjax-offline",
    resolveId(id) {
      // markdown-it-texmath 源码中包含 fallback 的 require("katex")，
      // 本项目仅用其词法规则交由 MathJax 4 渲染，用空虚拟模块屏蔽静态解析即可。
      if (id === "katex") {
        return "\0empty-katex";
      }
    },
    load(id) {
      if (id === "\0empty-katex") {
        return "export default {};";
      }
    },
    configResolved(config) {
      outDir = path.resolve(config.root, config.build.outDir);
    },
    configureServer(server) {
      server.middlewares.use("/mathjax", (req, res, next) => {
        if (!req.url) return next();
        const urlPath = decodeURIComponent(req.url.split("?")[0]).replace(/^\/+/, "");
        const filePath = resolveMappedFile(urlPath);
        if (!filePath || !fs.existsSync(filePath) || !fs.statSync(filePath).isFile()) {
          return next();
        }
        const ext = path.extname(filePath).toLowerCase();
        res.setHeader("Content-Type", MIME_TYPES[ext] ?? "application/octet-stream");
        fs.createReadStream(filePath).pipe(res);
      });
    },
    writeBundle() {
      const targetRoot = path.join(outDir, "mathjax");
      for (const mapping of mappings) {
        const destPath = path.join(targetRoot, mapping.dest);
        fs.mkdirSync(path.dirname(destPath), { recursive: true });
        fs.cpSync(mapping.src, destPath, { recursive: true });
      }
    },
  };
}

export default defineConfig({
  plugins: [tailwindcss(), mathjaxOfflinePlugin()],
  build: {
    // 直接产出到 Python 包内，由 harness/webui.py 托管并打进 wheel
    outDir: path.resolve(ROOT_DIR, "../../python/src/ms_toolbox/harness/webdist"),
    emptyOutDir: true,
  },
  server: {
    proxy: {
      "/ws": { target: "ws://127.0.0.1:8000", ws: true },
      "/sessions": "http://127.0.0.1:8000",
    },
  },
});
