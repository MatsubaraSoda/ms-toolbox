import { expect, test } from "@playwright/test";
import { createAutoScroll } from "../../src/auto-scroll";

/** 最小滚动容器：scrollTop 按内容高度钳制，scroll 事件与渲染帧手动派发 */
function setup() {
  const frames: (() => void)[] = [];
  Object.assign(globalThis, {
    ResizeObserver: class {
      observe() {}
    },
    requestAnimationFrame: (callback: () => void) => frames.push(callback),
  });
  let top = 0;
  let onScroll = () => {};
  const view = {
    scrollHeight: 400,
    clientHeight: 400,
    get scrollTop() {
      return Math.min(top, this.scrollHeight - this.clientHeight);
    },
    set scrollTop(value: number) {
      top = Math.max(0, Math.min(value, this.scrollHeight - this.clientHeight));
    },
    addEventListener: (_type: string, listener: () => void) => (onScroll = listener),
  };
  const content = { isConnected: true, addEventListener() {} };
  const { pin } = createAutoScroll(view as unknown as HTMLElement, content as unknown as HTMLElement);
  return { view, pin, scroll: () => onScroll(), frame: () => frames.splice(0).forEach((f) => f()) };
}

test("上一个长会话的滚动位置不会让新会话停在顶部", () => {
  const { view, pin, scroll, frame } = setup();
  view.scrollHeight = 5400;
  pin();
  scroll();
  frame();

  // 切换：内容清空后重新长高，scroll 事件迟到
  view.scrollHeight = 400;
  view.scrollTop = 0;
  pin();
  view.scrollHeight = 2000;
  scroll();
  frame();
  expect(view.scrollTop).toBe(1600);
});

test("稳定后用户上滚暂停跟随", () => {
  const { view, pin, scroll, frame } = setup();
  view.scrollHeight = 2000;
  pin();
  frame();
  scroll();
  view.scrollTop = 500;
  scroll();
  view.scrollHeight = 2500;
  pin.call(null); // 主动 pin 重新贴底
  expect(view.scrollTop).toBe(2100);
  frame();
  view.scrollTop = 500;
  scroll();
  expect(view.scrollTop).toBe(500);
});
