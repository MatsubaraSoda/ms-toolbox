/** Composer 右下角的上下文用量圆环与 Hover / Focus 浮层 */
import { el } from "./dom";
import { formatCost, formatTokens, type ContextUsage } from "./usage";

const RADIUS = 7.75;
const CIRCUMFERENCE = 2 * Math.PI * RADIUS;

const LEVELS = {
  normal: { stroke: "stroke-foreground/75", text: "text-foreground", bar: "bg-foreground/75" },
  warning: { stroke: "stroke-amber-500", text: "text-amber-500", bar: "bg-amber-500" },
  danger: { stroke: "stroke-red-500", text: "text-red-500", bar: "bg-red-500" },
};

export function contextLevel(
  usage: Pick<ContextUsage, "used" | "contextLength" | "handoffLimit" | "percent">
): keyof typeof LEVELS {
  if (usage.handoffLimit > 0) {
    const handoffRatio = usage.used / usage.handoffLimit;
    const contextRatio = usage.contextLength ? usage.used / usage.contextLength : 0;
    if (handoffRatio >= 1 || contextRatio >= 0.9) return "danger";
    if (handoffRatio >= 0.8 || contextRatio >= 0.75) return "warning";
    return "normal";
  }
  return usage.percent >= 90 ? "danger" : usage.percent >= 75 ? "warning" : "normal";
}

function circle(): SVGCircleElement {
  const node = document.createElementNS("http://www.w3.org/2000/svg", "circle");
  for (const [key, value] of Object.entries({ cx: 9, cy: 9, r: RADIUS, "stroke-width": 2.5 })) {
    node.setAttribute(key, String(value));
  }
  node.setAttribute("fill", "none");
  return node;
}

export function createContextRing() {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 18 18");
  svg.setAttribute("class", "size-4.5 -rotate-90");
  svg.setAttribute("aria-hidden", "true");
  const track = circle();
  track.setAttribute("class", "stroke-foreground/15");
  const arc = circle();
  arc.setAttribute("stroke-linecap", "round");
  arc.setAttribute("stroke-dasharray", String(CIRCUMFERENCE));
  svg.append(track, arc);

  const trigger = el(
    "button",
    "flex size-8 shrink-0 items-center justify-center rounded-full cursor-pointer transition-colors hover:bg-foreground/5"
  );
  trigger.type = "button";
  trigger.setAttribute("aria-label", "上下文用量");
  trigger.append(svg);

  const popover = el(
    "div",
    "absolute bottom-full right-0 z-30 mb-2 hidden w-60 rounded-xl border border-foreground/10 bg-background p-3 text-xs tabular-nums shadow-lg group-hover:block group-focus-within:block"
  );
  popover.setAttribute("data-context-popover", "");

  const root = el("div", "group relative", trigger, popover);
  root.setAttribute("data-context-ring", "");
  root.hidden = true;

  const row = (label: string, value: string, valueClass = "") =>
    el(
      "div",
      "flex justify-between gap-3",
      el("span", "text-muted-foreground", label),
      el("span", valueClass, value)
    );

  let shown = "";

  function render(usage: ContextUsage | null): void {
    // 流式期间每帧都会调用：数值没变就不碰 DOM
    const key = JSON.stringify(usage);
    if (key === shown) return;
    shown = key;
    root.hidden = !usage;
    if (!usage) return;

    const {
      used,
      limit,
      contextLength,
      handoffLimit,
      pricingCliff,
      percent,
      input,
      cached,
      output,
      sessionCost,
    } = usage;
    const level = contextLevel(usage);
    const style = LEVELS[level];
    root.dataset.level = level;
    arc.setAttribute("class", style.stroke);
    arc.setAttribute("stroke-dashoffset", String(CIRCUMFERENCE * (1 - percent / 100)));
    // 圆头端点会让长度为 0 的弧显示成一个点
    arc.style.display = percent > 0 ? "" : "none";

    const fill = el("div", `h-full rounded-full ${style.bar}${percent > 0 ? " min-w-1" : ""}`);
    fill.style.width = `${percent}%`;

    const metaRows = [
      handoffLimit > 0 && row("交接水位", formatTokens(handoffLimit)),
      handoffLimit > 0 && contextLength != null && row("总上下文窗口", formatTokens(contextLength)),
      pricingCliff != null &&
        row("涨价悬崖", `>${formatTokens(pricingCliff)}`, "font-medium text-amber-700"),
    ].filter((node): node is HTMLDivElement => Boolean(node));

    const usageRows = [
      input > 0 && row("输入上下文", formatTokens(input)),
      cached > 0 && row("缓存命中", formatTokens(cached)),
      output > 0 && row("最近输出", formatTokens(output)),
      sessionCost > 0 && row("本会话累计花费", formatCost(sessionCost)),
    ].filter((node): node is HTMLDivElement => Boolean(node));

    const sections: HTMLDivElement[] = [];
    if (metaRows.length) {
      sections.push(el("div", "mt-2.5 flex flex-col gap-1", ...metaRows));
    }
    if (usageRows.length) {
      sections.push(
        el(
          "div",
          metaRows.length
            ? "mt-2 flex flex-col gap-1 border-t border-foreground/10 pt-2"
            : "mt-2.5 flex flex-col gap-1",
          ...usageRows
        )
      );
    }

    popover.replaceChildren(
      el(
        "div",
        "flex items-baseline justify-between gap-3",
        el("span", `text-sm font-medium ${style.text}`, `${percent.toFixed(1)}%`),
        el("span", "text-muted-foreground", `${formatTokens(used)} / ${formatTokens(limit)}`)
      ),
      el("div", "mt-2 h-1.5 w-full overflow-hidden rounded-full bg-foreground/10", fill),
      ...sections
    );
  }

  return { root, render };
}
