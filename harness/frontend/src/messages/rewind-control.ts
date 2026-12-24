import { Undo2 } from "lucide";
import { el } from "../dom";
import { iconButton } from "../ui";

export const REWIND_TITLE = "回溯到此处";

/** 两段式回溯：先点图标，再确认；运行态由 message-list 统一禁用 */
export function createRewindControl(onConfirm: () => void): HTMLSpanElement {
  const trigger = iconButton(Undo2, REWIND_TITLE);
  trigger.dataset.rewind = "";

  const action = (label: string, className: string) => {
    const button = el("button", `rounded-md px-2 py-1 cursor-pointer hover:bg-foreground/5 ${className}`, label);
    button.type = "button";
    return button;
  };
  const yes = action("确认回溯", "text-red-700");
  const no = action("取消", "");
  const panel = el(
    "span",
    "flex items-center gap-1 text-xs text-muted-foreground",
    "将丢弃此后的全部对话",
    yes,
    no
  );
  panel.dataset.rewindConfirm = "";
  panel.hidden = true;

  const toggle = (open: boolean) => {
    panel.hidden = !open;
    trigger.hidden = open;
  };
  trigger.addEventListener("click", () => {
    toggle(true);
    no.focus();
  });
  no.addEventListener("click", () => toggle(false));
  panel.addEventListener("keydown", (event) => {
    if (event.key === "Escape") toggle(false);
  });
  yes.addEventListener("click", () => {
    toggle(false);
    onConfirm();
  });

  return el("span", "flex items-center", trigger, panel);
}