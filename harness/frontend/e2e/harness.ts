/** E2E 底座：临时 MSH_HOME + 假 LLM + 真实 msh 子进程（经 msh_stub.py 启动） */
import { execFileSync, spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const E2E_DIR = path.dirname(fileURLToPath(import.meta.url));
const BACKEND_DIR = path.resolve(E2E_DIR, "../../backend");
export const SCREENSHOT_DIR = path.resolve(E2E_DIR, "../../../tmp/e2e-screenshots");

export interface Harness {
  url: string;
  llm: string;
  home: string;
  workspace: string;
  stop: () => void;
}

function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address() as net.AddressInfo;
      server.close(() => resolve(port));
    });
  });
}

/** 启动子进程并等待 stdout 匹配 */
function launch(args: string[], env: NodeJS.ProcessEnv, ready: RegExp) {
  const childEnv: NodeJS.ProcessEnv = { ...process.env, ...env, PYTHONUNBUFFERED: "1", PYTHONUTF8: "1" };
  delete childEnv.OPENROUTER_API_KEY;
  const child = spawn("uv", args, {
    cwd: BACKEND_DIR,
    env: childEnv,
    // POSIX 下独立进程组，便于整组终止
    detached: process.platform !== "win32",
  });
  let output = "";
  return new Promise<{ child: ChildProcess; match: RegExpMatchArray }>((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`启动超时: ${args.join(" ")}\n${output}`)), 60_000);
    const collect = (data: Buffer) => {
      output += data.toString();
      const match = output.match(ready);
      if (match) {
        clearTimeout(timer);
        resolve({ child, match });
      }
    };
    child.stdout.on("data", collect);
    child.stderr.on("data", collect);
    child.once("exit", (code) => reject(new Error(`进程退出 ${code}\n${output}`)));
  });
}

/** `uv run` 会派生孙进程，必须终止整棵进程树 */
function killTree(child: ChildProcess): void {
  if (!child.pid || child.exitCode !== null) return;
  try {
    if (process.platform === "win32") {
      execFileSync("taskkill", ["/pid", String(child.pid), "/T", "/F"], { stdio: "ignore" });
    } else {
      process.kill(-child.pid, "SIGKILL");
    }
  } catch {
    // 已退出
  }
}

export interface McpServerSpec {
  command: string;
  args?: string[];
  env?: Record<string, string>;
  cwd?: string;
}

export interface HarnessOptions {
  handoffTokens?: number;
  skills?: Record<string, string>;
  mcpServers?: Record<string, McpServerSpec>;
  envVars?: Record<string, string>;
  agentsYaml?: (workspace: string) => string[];
}

export async function startHarness(options: HarnessOptions = {}): Promise<Harness> {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "msh-e2e-"));
  const home = path.join(root, "home");
  const workspace = path.join(root, "workspace");
  fs.mkdirSync(home);
  fs.mkdirSync(workspace);
  fs.writeFileSync(path.join(workspace, "notes.txt"), "验收目标：思考块、工具块、代码与公式全部正确渲染。\n");

  const fake = await launch(["run", "python", path.join(E2E_DIR, "fake_llm.py")], { MSH_HOME: home }, /^(\d+)\r?$/m);
  const llm = `http://127.0.0.1:${fake.match[1]}`;
  const port = await freePort();

  const write = (name: string, lines: string[]) =>
    fs.writeFileSync(path.join(home, name), lines.join("\n") + "\n");
  const envLines = ["OPENROUTER_API_KEY=sk-e2e"];
  if (options.envVars) {
    for (const [k, v] of Object.entries(options.envVars)) {
      envLines.push(`${k}=${v}`);
    }
  }
  write(".env", envLines);

  const configLines = [
    `port: ${port}`,
    "max_steps: 5",
    "stream: true",
    `url: ${llm}/api/v1/chat/completions`,
  ];
  if (options.handoffTokens !== undefined) {
    configLines.push(`handoff_tokens: ${options.handoffTokens}`);
  }
  if (options.skills !== undefined) {
    const skillsDir = path.join(home, "skills");
    fs.mkdirSync(skillsDir, { recursive: true });
    for (const [name, content] of Object.entries(options.skills)) {
      const skillPath = path.join(skillsDir, name);
      fs.mkdirSync(skillPath, { recursive: true });
      fs.writeFileSync(path.join(skillPath, "SKILL.md"), content, "utf-8");
    }
    configLines.push(`skills_dir: '${skillsDir.replace(/'/g, "''")}'`);
  }
  write("config.yaml", configLines);
  if (options.mcpServers) {
    fs.writeFileSync(
      path.join(home, "mcp.json"),
      JSON.stringify({ mcpServers: options.mcpServers }, null, 2) + "\n",
      "utf-8"
    );
  }
  write(
    "agents.yaml",
    options.agentsYaml
      ? options.agentsYaml(workspace)
      : [
          "- name: 通用助手",
          "  model: test/mock-model",
          `  workspace_dir: '${workspace}'`,
          "  tools: [read, shell, subagent]",
          "  system_prompt: 你是端到端验收助手。",
          "- name: 精简预设",
          "  tools: [write, read]",
          "  system_prompt: 你在精简模式下工作。",
        ]
  );
  write("subagents.yaml", ["- model: test/sub-model"]);

  let server: ChildProcess;
  try {
    server = (
      await launch(
        ["run", "python", path.join(E2E_DIR, "msh_stub.py"), "--port", String(port)],
        { MSH_HOME: home, NO_PROXY: "127.0.0.1,localhost", E2E_MODELS_URL: `${llm}/api/v1/models` },
        /启动成功/
      )
    ).child;
  } catch (error) {
    killTree(fake.child);
    throw error;
  }

  return {
    url: `http://localhost:${port}`,
    llm,
    home,
    workspace,
    stop: () => {
      killTree(server);
      killTree(fake.child);
      fs.rmSync(root, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
    },
  };
}
