import { Pause, Play, RotateCcw, StepBack, StepForward } from "lucide";
import { el } from "./dom";
import { icon, iconButton } from "./ui";
import type { Step } from "./playground-scenes";
import type { Message } from "./messages/types";

// 只替换当前增量块。固定分片序列保证同一时刻的 Markdown 可复现，按码点避免截断代理对。
function sample(step: Step, elapsed: number): Message[] {
  const messages = step.messages;
  const last = messages.at(-1);
  if (!step.stream || last?.role !== "assistant") return messages;
  const block = last.blocks.at(-1);
  if (block?.type !== "thought" && block?.type !== "text") return messages;
  const chars = Array.from(step.stream);
  const target = Math.floor((chars.length * elapsed) / step.duration);
  const sizes = [1, 3, 2, 5, 1, 2];
  let count = 0;
  for (let i = 0; count + sizes[i % sizes.length] <= target; i++) {
    count += sizes[i % sizes.length];
  }
  const content = block.content + chars.slice(0, count).join("");
  const blocks = [...last.blocks.slice(0, -1), { ...block, content }];
  return [...messages.slice(0, -1), { ...last, blocks }];
}

export function createPlayground(
  draw: (messages: Message[], playing: boolean, seek: boolean) => void,
  onStepChange?: (stepIndex: number) => void
) {
  const reset = iconButton(RotateCcw, "重新开始");
  const prev = iconButton(StepBack, "上一步");
  const toggle = iconButton(Play, "播放");
  const next = iconButton(StepForward, "下一步");
  const progress = el(
    "span",
    "ml-1 w-16 border-l border-foreground/10 text-center text-xs tabular-nums text-muted-foreground"
  );
  const root = el(
    "div",
    "playback flex items-center rounded-xl border border-foreground/10 bg-sidebar/50 px-1",
    reset,
    prev,
    toggle,
    next,
    progress
  );

  let steps: Step[] = [];
  let index = 0;
  let elapsed = 0;
  let started = 0;
  let timer: number | undefined;
  let playing = false;

  function controls() {
    root.hidden = !steps.length;
    prev.disabled = index === 0;
    next.disabled = index === steps.length - 1;
    toggle.title = playing ? "暂停" : "播放";
    toggle.replaceChildren(icon(playing ? Pause : Play));
    progress.textContent = `${index + 1} / ${steps.length}`;
  }

  function stop() {
    window.clearTimeout(timer);
    playing = false;
  }

  function seek(to: number, play = false, notify = true) {
    stop();
    index = to;
    elapsed = 0;
    if (notify) onStepChange?.(index);
    if (play && !steps[index].interrupt && index < steps.length - 1) {
      resume();
    } else {
      controls();
      draw(steps[index].messages, false, true);
    }
  }

  function tick() {
    const step = steps[index];
    elapsed = performance.now() - started;
    if (elapsed >= step.duration) return seek(index + 1, true);
    draw(sample(step, elapsed), true, false);
    timer = window.setTimeout(
      tick,
      Math.min(step.stream ? 65 : step.duration, step.duration - elapsed)
    );
  }

  function resume() {
    if (!steps.length || playing) return;
    if (index === steps.length - 1) return seek(0, true);
    if (steps[index].interrupt) return seek(index + 1, true);
    playing = true;
    started = performance.now() - elapsed;
    controls();
    tick();
  }

  reset.addEventListener("click", () => seek(0));
  prev.addEventListener("click", () => seek(index - 1));
  next.addEventListener("click", () => seek(index + 1));
  toggle.addEventListener("click", () => {
    if (!playing) return resume();
    stop();
    const step = steps[index];
    elapsed = Math.min(performance.now() - started, step.duration);
    controls();
    onStepChange?.(index);
    draw(sample(step, elapsed), false, false);
  });

  function load(scene: Step[] = [], initialStep = 0) {
    stop();
    steps = scene;
    if (steps.length) {
      const target = Math.max(0, Math.min(initialStep, steps.length - 1));
      seek(target, false, false);
    } else {
      controls();
    }
  }

  return { root, load, resume };
}
