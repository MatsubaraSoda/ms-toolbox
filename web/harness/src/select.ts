/**
 * 轻量下拉选择（替代原生 <select>）。
 * 菜单用 popover="auto"：位于 top layer 不被 overflow 裁剪，点击外部自动关闭。
 * 焦点始终留在触发按钮上，键盘高亮经 aria-activedescendant 表达。
 */
import { Check, ChevronDown } from "lucide";
import { el } from "./dom";
import { icon } from "./ui";

export interface SelectOption {
  value: string;
  label?: string;
  disabled?: boolean;
}

let serial = 0;

export function createSelect(name: string, triggerClass: string, onChange: () => void = () => {}) {
  let options: SelectOption[] = [];
  let value = "";
  let active = -1;
  const id = `select-${++serial}`;

  const text = el("span", "min-w-0 truncate");
  const trigger = el(
    "button",
    `${triggerClass} flex items-center justify-between gap-2 text-left cursor-pointer aria-expanded:border-foreground/40`,
    text,
    icon(ChevronDown, "size-4 shrink-0 text-muted-foreground")
  );
  trigger.type = "button";
  trigger.setAttribute("role", "combobox");
  trigger.setAttribute("aria-label", name);
  trigger.setAttribute("aria-haspopup", "listbox");
  trigger.setAttribute("aria-expanded", "false");
  trigger.setAttribute("aria-controls", id);

  const menu = el(
    "div",
    "fixed z-50 m-0 max-h-72 overflow-y-auto rounded-xl border border-foreground/10 bg-background py-1 text-sm text-foreground shadow-lg scrollbar-thin"
  );
  menu.id = id;
  menu.popover = "auto";
  menu.setAttribute("role", "listbox");
  menu.setAttribute("aria-label", `${name} 选项`);
  // 点选项或拖滚动条都不抢走触发按钮的焦点（否则 blur 会先把菜单关掉）
  menu.addEventListener("mousedown", (event) => event.preventDefault());
  // 建立 invoker 关系：点击触发按钮不会被当作「点击外部」而先关后开
  trigger.popoverTargetElement = menu;

  const root = el("div", "min-w-0 flex-1", trigger, menu);
  const isOpen = () => menu.matches(":popover-open");

  function setActive(index: number): void {
    active = index;
    [...menu.children].forEach((item, i) => item.toggleAttribute("data-active", i === index));
    const item = menu.children[index];
    if (!item) return trigger.removeAttribute("aria-activedescendant");
    trigger.setAttribute("aria-activedescendant", item.id);
    item.scrollIntoView({ block: "nearest" });
  }

  function choose(option: SelectOption): void {
    if (option.disabled) return;
    close();
    if (option.value === value) return;
    set(option.value);
    onChange();
  }

  function renderMenu(): void {
    menu.replaceChildren(
      ...options.map((option, i) => {
        const selected = option.value === value;
        const check = icon(Check, `size-4 shrink-0 ${selected ? "" : "invisible"}`);
        const item = el(
          "div",
          "mx-1 flex h-8 items-center justify-between gap-3 rounded-lg px-2 cursor-pointer data-active:bg-foreground/5 aria-selected:bg-foreground/10 aria-selected:font-medium aria-disabled:cursor-not-allowed aria-disabled:opacity-40",
          el("span", "min-w-0 truncate", option.label ?? option.value),
          check
        );
        item.id = `${id}-${i}`;
        item.setAttribute("role", "option");
        item.setAttribute("aria-selected", String(selected));
        if (option.disabled) item.setAttribute("aria-disabled", "true");
        item.addEventListener("pointermove", () => !option.disabled && active !== i && setActive(i));
        item.addEventListener("click", () => choose(option));
        return item;
      })
    );
  }

  /** 贴着按钮下沿展开；下方放不下且上方更宽裕时向上 */
  function place(): void {
    const rect = trigger.getBoundingClientRect();
    menu.style.inset = "auto";
    menu.style.minWidth = `${rect.width}px`;
    menu.style.maxWidth = `${innerWidth - 16}px`;
    menu.style.maxHeight = "";
    const below = innerHeight - rect.bottom;
    const up = menu.offsetHeight + 12 > below && rect.top > below;
    // 高度收敛到所在一侧的可用空间，矮窗口下也不盖住按钮
    const room = Math.max(0, (up ? rect.top : below) - 12);
    if (menu.offsetHeight > room) menu.style.maxHeight = `${room}px`;
    const height = menu.offsetHeight;
    menu.style.left = `${Math.max(8, Math.min(rect.left, innerWidth - menu.offsetWidth - 8))}px`;
    menu.style.top = `${up ? rect.top - height - 4 : rect.bottom + 4}px`;
  }

  // 页面滚动或缩放后锚点失效，直接收起
  const dismiss = (event: Event) => {
    if (event.target !== menu) close();
  };

  function open(): void {
    if (trigger.disabled || isOpen()) return;
    renderMenu();
    menu.showPopover();
    place();
    setActive(options.findIndex((option) => option.value === value));
    window.addEventListener("scroll", dismiss, true);
    window.addEventListener("resize", dismiss);
  }

  /** 收起后的清理，可重复调用 */
  function release(): void {
    trigger.setAttribute("aria-expanded", "false");
    trigger.removeAttribute("aria-activedescendant");
    window.removeEventListener("scroll", dismiss, true);
    window.removeEventListener("resize", dismiss);
  }

  /** 幂等；节点已移出文档时 toggle 不会派发，故在此直接清理 */
  function close(): void {
    if (isOpen()) menu.hidePopover();
    release();
  }

  menu.addEventListener("toggle", () => {
    if (isOpen()) trigger.setAttribute("aria-expanded", "true");
    else release();
  });

  trigger.addEventListener("click", (event) => {
    event.preventDefault();
    isOpen() ? close() : open();
  });
  trigger.addEventListener("blur", close);

  /** 从 from 起沿 step 方向找下一个可选项 */
  function move(from: number, step: 1 | -1): void {
    for (let i = from + step; i >= 0 && i < options.length; i += step) {
      if (!options[i].disabled) return setActive(i);
    }
  }

  trigger.addEventListener("keydown", (event) => {
    const { key } = event;
    if (key === "Tab") return close();
    if (!["ArrowDown", "ArrowUp", "Home", "End", "Enter", " ", "Escape"].includes(key)) return;
    if (!isOpen()) {
      if (key === "Escape") return;
      event.preventDefault();
      return open();
    }
    event.preventDefault();
    if (key === "Escape") close();
    else if (key === "ArrowDown") move(active, 1);
    else if (key === "ArrowUp") move(active < 0 ? options.length : active, -1);
    else if (key === "Home") move(-1, 1);
    else if (key === "End") move(options.length, -1);
    else if (options[active]) choose(options[active]);
    else close();
  });
  // 空格的默认 click 在 keyup 触发，会把刚打开的菜单又关掉
  trigger.addEventListener("keyup", (event) => event.key === " " && event.preventDefault());

  function set(next: string): void {
    value = next;
    const option = options.find((item) => item.value === value);
    text.textContent = option?.label ?? value;
    if (isOpen()) renderMenu();
  }

  return {
    root,
    close,
    get value() {
      return value;
    },
    set value(next: string) {
      set(next);
    },
    get disabled() {
      return trigger.disabled;
    },
    set disabled(next: boolean) {
      trigger.disabled = next;
      if (next) close();
    },
    setOptions(next: SelectOption[]): void {
      options = next;
      set(value);
    },
  };
}
